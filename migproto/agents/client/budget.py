"""Shared model-call budget for one migration review."""

from dataclasses import asdict, dataclass, field
import math
import threading
import time
from typing import Literal

# Parallel calls share a review budget and can reuse unused reservations.
_CALLS = threading.Condition()


def usage_details(usage: dict) -> tuple[int | None, int | None]:
    """(cached prompt tokens, reasoning tokens) from an OpenAI-style usage object; None when
    the server did not report the field, which is not the same as zero."""
    def pick(group: str, key: str) -> int | None:
        details = usage.get(group)
        value = details.get(key) if isinstance(details, dict) else None
        return int(value) if isinstance(value, (int, float)) else None

    return (pick("prompt_tokens_details", "cached_tokens"),
            pick("completion_tokens_details", "reasoning_tokens"))


class BudgetExceeded(RuntimeError):
    """Raised before an over-budget model result can influence a review."""


class PreDispatchBudgetRefusal(BudgetExceeded):
    """A call or token limit refused a request before generation started."""

    def __init__(self, reason: str, limit: Literal["model_calls", "tokens"]):
        super().__init__(reason)
        self.limit = limit


@dataclass
class ReviewBudget:
    max_revisions: int = 1
    max_model_calls: int = 10
    max_total_tokens: int = 40_000
    max_wall_seconds: float = 600
    started: float = field(default_factory=time.monotonic, repr=False)
    model_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    reserved_tokens: int = 0
    unmetered_reserved_tokens: int = 0
    # Parts of the totals above, summed over calls whose server reported them.
    cached_prompt_tokens: int = 0
    reasoning_tokens: int = 0
    cached_reported_calls: int = 0
    reasoning_reported_calls: int = 0
    # Calls that returned no usage (timeout, connection or HTTP error). The server may have
    # generated tokens for them, so with any of these the token totals are a lower bound.
    unmetered_calls: int = 0
    unmetered_seconds: float = 0.0
    model_seconds: float = 0.0
    valid_proposals: int = 0
    exhausted_reason: str | None = None

    @classmethod
    def from_dict(cls, raw: dict | None) -> "ReviewBudget":
        raw = raw or {}
        defaults = cls()
        values = {}
        for name in ("max_revisions", "max_model_calls", "max_total_tokens",
                     "max_wall_seconds"):
            value = raw.get(name)
            values[name] = getattr(defaults, name) if value is None else value
        budget = cls(**values)
        if any(not isinstance(getattr(budget, name), int) or getattr(budget, name) < 0
               for name in ("max_revisions", "max_model_calls", "max_total_tokens")):
            raise ValueError("revision, call and token budgets must be non-negative integers")
        if not isinstance(budget.max_wall_seconds, (int, float)) \
                or not 0 < budget.max_wall_seconds < math.inf:   # also refuses NaN
            raise ValueError("max_wall_seconds must be a positive, finite number")
        return budget

    @property
    def elapsed(self) -> float:
        return time.monotonic() - self.started

    def _exhaust(self, reason: str, *, before_dispatch: Literal["model_calls", "tokens"] | None = None) -> None:
        self.exhausted_reason = reason
        if before_dispatch:
            raise PreDispatchBudgetRefusal(reason, before_dispatch)
        raise BudgetExceeded(reason)

    def remaining_wall(self) -> float:
        return max(0.0, self.max_wall_seconds - self.elapsed)

    def check_wall(self) -> None:
        if self.elapsed >= self.max_wall_seconds:
            self._exhaust(f"wall-time budget exhausted ({self.max_wall_seconds}s)")

    def remaining_tokens(self) -> int:
        return max(0, self.max_total_tokens - self.total_tokens
                   - self.reserved_tokens - self.unmetered_reserved_tokens)

    def check_call(self) -> None:
        with _CALLS:
            self.check_wall()
            if self.exhausted_reason:
                raise BudgetExceeded(self.exhausted_reason)
            if self.model_calls >= self.max_model_calls:
                self._exhaust(f"model-call budget exhausted ({self.max_model_calls})",
                              before_dispatch="model_calls")
            if self.total_tokens + self.unmetered_reserved_tokens >= self.max_total_tokens:
                self._exhaust(f"token budget exhausted (limit {self.max_total_tokens})",
                              before_dispatch="tokens")

    def begin_call(self, prompt: int = 0, max_completion: int | None = None) -> int:
        """Reserve the entire prompt plus an output allowance before dispatch."""
        with _CALLS:
            self.check_call()
            reserved = 0
            if max_completion is not None:
                # Wait for actual usage before shortening a concurrent request.
                while self.reserved_tokens and self.remaining_tokens() < prompt + max_completion:
                    _CALLS.wait(self.remaining_wall())
                    self.check_call()
                reserved = min(prompt + max_completion, self.remaining_tokens())
                if reserved <= prompt:
                    self._exhaust(f"token budget exhausted ({prompt} prompt tokens, "
                                  f"{self.remaining_tokens()} remaining)", before_dispatch="tokens")
                self.reserved_tokens += reserved
            self.model_calls += 1
            return reserved

    def finish_call(self, usage: dict | None, seconds: float, valid: bool = False,
                    reserved: int = 0) -> None:
        with _CALLS:
            self.reserved_tokens -= reserved
            if reserved:
                _CALLS.notify_all()
            self._finish_call(usage, seconds, valid, reserved)

    def _finish_call(self, usage: dict | None, seconds: float, valid: bool, reserved: int) -> None:
        self.model_seconds += seconds
        if reserved and usage and not usage.get("total_tokens"):
            if not usage.get("prompt_tokens") or usage.get("completion_tokens") is None:
                usage = None
        if not usage:
            # A timeout can leave generation running. Keep its worst-case cost
            # separate from measured usage and unavailable for retries.
            self.unmetered_reserved_tokens += reserved
            self.unmetered_calls += 1
            self.unmetered_seconds += seconds
        usage = usage or {}
        cached, reasoning = usage_details(usage)
        if cached is not None:
            self.cached_prompt_tokens += cached
            self.cached_reported_calls += 1
        if reasoning is not None:
            self.reasoning_tokens += reasoning
            self.reasoning_reported_calls += 1
        prompt = int(usage.get("prompt_tokens") or 0)
        completion = int(usage.get("completion_tokens") or 0)
        total = int(usage.get("total_tokens") or prompt + completion)
        self.prompt_tokens += prompt
        self.completion_tokens += completion
        self.total_tokens += total
        if valid:
            self.valid_proposals += 1
        if reserved and total > reserved:
            self._exhaust(f"server exceeded token reservation ({total}/{reserved})")
        if self.total_tokens + self.unmetered_reserved_tokens > self.max_total_tokens:
            self._exhaust(
                f"token budget exhausted ({self.total_tokens}/{self.max_total_tokens})"
            )
        self.check_wall()

    def snapshot(self) -> dict:
        data = asdict(self)
        data.pop("started", None)
        data["wall_seconds"] = round(self.elapsed, 3)
        data["model_seconds"] = round(self.model_seconds, 3)
        data["unmetered_seconds"] = round(self.unmetered_seconds, 3)
        # Over all model calls, so failed calls and context lookups (valid replies, but not
        # proposals) lower it. evals.py counts the lookups separately.
        data["valid_proposal_rate"] = (
            round(self.valid_proposals / self.model_calls, 3) if self.model_calls else None
        )
        data["remaining"] = {
            "model_calls": max(0, self.max_model_calls - self.model_calls),
            "tokens": self.remaining_tokens(),
            "wall_seconds": max(0, round(self.max_wall_seconds - self.elapsed, 3)),
        }
        return data
