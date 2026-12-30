"""Turning saved reviews into Langfuse spans. No network."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "export"))

import export_traces  # noqa: E402
from review_records import solo_run  # noqa: E402

from migproto import evals  # noqa: E402


def attrs(span):
    return {a["key"]: next(iter(a["value"].values())) for a in span["attributes"]}


def test_a_review_becomes_one_tree_with_the_original_times(tmp_path):
    review = evals.read_review(solo_run(tmp_path))
    spans = export_traces.spans(review)
    root, rest = spans[0], spans[1:]
    assert "parentSpanId" not in root
    assert {s["parentSpanId"] for s in rest} == {root["spanId"]}
    assert len({s["spanId"] for s in spans}) == len(spans)
    kinds = [attrs(s)["langfuse.observation.type"] for s in rest]
    assert kinds.count("generation") == 4 and kinds.count("tool") == 5   # 3 dry runs, 2 runs
    call = review["calls"][0]
    first = next(s for s in rest if attrs(s)["langfuse.observation.type"] == "generation")
    assert int(first["startTimeUnixNano"]) == int(call["start"] * 1e9)
    assert attrs(first)["langfuse.observation.metadata.outcome"] == "sql_does_not_parse"
    assert attrs(first)["langfuse.observation.level"] == "WARNING"
    assert json.loads(attrs(first)["langfuse.observation.input"])[0]["content"] == "plan it"


def test_the_same_review_always_gets_the_same_ids(tmp_path):
    review = evals.read_review(solo_run(tmp_path))
    assert export_traces.spans(review) == export_traces.spans(review)
    assert export_traces.scores(review) == export_traces.scores(review)


def test_unknown_scores_are_left_out(tmp_path):
    names = {s["name"] for s in export_traces.scores(evals.read_review(solo_run(tmp_path)))}
    assert "passed" in names
    review = evals.read_review(solo_run(tmp_path / "b")) | {"verdict": None}
    assert "passed" not in {s["name"] for s in export_traces.scores(review)}


def test_local_paths_are_replaced_and_private_words_stop_the_upload():
    text = export_traces.clean(f"File {export_traces.ROOT}/vendor/x.py and {Path.home()}/y")
    assert text == "File <repo>/vendor/x.py and ~/y"
    export_traces.refuse_private(text, ["jane", "sk-secret"])
    with pytest.raises(SystemExit):
        export_traces.refuse_private("signed Jane", ["jane"])


@pytest.fixture
def langfuse(monkeypatch, tmp_path):
    """Uploads go to a list. `upload(*texts)` sends one review per reply text."""
    posts = []

    class Reply:
        def json(self):
            return {"data": [{"id": "project"}]}

        def raise_for_status(self):
            pass

    monkeypatch.setattr(export_traces.requests, "get", lambda *a, **k: Reply())
    monkeypatch.setattr(export_traces.requests, "post",
                        lambda url, json, **k: posts.append(json) or Reply())
    monkeypatch.setattr(export_traces.getpass, "getuser", lambda: "janedoe")
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-fake")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-fake")
    monkeypatch.setenv("LANGFUSE_BASE_URL", "http://langfuse.test")
    ledger = tmp_path / "uploaded.json"

    def upload(*texts):
        reviews = []
        for n, text in enumerate(texts):
            review = evals.read_review(solo_run(tmp_path / f"{len(posts)}-{n}"))
            review["run_id"] = f"run-{n}"
            review["calls"][0]["response"] = text
            reviews.append(review)
        export_traces.upload(reviews, ledger)
    return upload, posts, ledger


@pytest.mark.parametrize("private", ["signed JaneDoe", "key sk-fake"])
def test_one_private_word_stops_the_whole_upload(langfuse, private):
    upload, posts, ledger = langfuse
    with pytest.raises(SystemExit, match="not uploaded"):
        upload("fine", private)
    assert posts == [] and not ledger.exists()   # not even the clean review before it


def test_an_upload_sends_cleaned_text_once(langfuse):
    upload, posts, ledger = langfuse
    upload(f"see {export_traces.ROOT}/vendor/x.py and {Path.home()}/y")
    sent = json.dumps(posts)
    assert "see <repo>/vendor/x.py and ~/y" in sent
    assert str(export_traces.ROOT) not in sent and str(Path.home()) not in sent
    assert list(json.loads(ledger.read_text())) == ["run-0"]
    before = len(posts)
    upload("again")
    assert len(posts) == before


def test_batches_stay_under_the_size_limit():
    spans = [{"n": "x" * 400} for _ in range(10)]
    groups = list(export_traces.batches(spans, limit=1000))
    assert sum(map(len, groups)) == 10 and all(len(g) <= 2 for g in groups)
