"""Review controller output (structured claims, lineage, request, budgets) is ingested.

Uses tests/memory/fixtures/synthetic-review: SYNTHETIC, generated in the shape of
a controller's review records. Its
directory name differs from the recorded run_id on purpose (like an exported fixture).
"""

import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from migproto.memory import store, query

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "synthetic-review"
RUN = FIXTURE.name
RECORDED = "20261017-160000-agent-loop-llm"


@pytest.fixture(scope="module")
def conn():
    c = store.connect(":memory:")
    store.ingest(c, FIXTURE)
    return c


@pytest.fixture(scope="module")
def detail(conn):
    return query.run_detail(conn, RUN)


def attempt(detail, label):
    return next(a for a in detail["attempts"] if a["attempt"] == label)


def test_structured_claim_with_resolved_and_dangling_evidence(detail):
    check_claim(detail, RUN)


def check_claim(detail, run_id):
    first = attempt(detail, "a1")
    assert first["attempt_id"] == f"{run_id}/a1"
    claims = first["claims"]
    structured = [c for c in claims if c["structured"]]
    assert len(structured) == 1
    claim = structured[0]
    assert claim["claim_id"] == f"{RECORDED}/a1/tester-report/0"
    assert (claim["role"], claim["kind"]) == ("tester", "diagnosis")
    assert len(claim["evidence"]) == 2
    links = {e["observation_id"]: e for e in claim["evidence"]}
    # Recorded prefix rewritten to the directory name because that makes it resolve.
    gate = links[f"{run_id}/a1/retirement_gate#14"]
    assert gate["resolved"] == 1 and gate["check_name"] == "retirement_gate"
    assert gate["status"] == "FAIL"
    # An ID that matches nothing stays as recorded and is marked unresolved.
    dangling = links[f"{RECORDED}/a1/case.never_recorded#999"]
    assert dangling["resolved"] == 0 and dangling["check_name"] is None


@pytest.mark.parametrize("order", [("original", "copy"), ("copy", "original")])
def test_copied_review_keeps_its_own_claims(tmp_path, order):
    with closing(store.connect(":memory:")) as db:
        for name in order:
            store.ingest(db, shutil.copytree(FIXTURE, tmp_path / name))
        for name in order:
            check_claim(query.run_detail(db, name), name)
        before = db.total_changes
        store.ingest(db, tmp_path / order[0])
        assert db.total_changes == before


def test_open_legacy_store_with_mixed_evidence(tmp_path):
    path = tmp_path / "review.sqlite"
    with closing(store.connect(path)) as db:
        for name in ("original", "copy"):
            store.ingest(db, shutil.copytree(FIXTURE, tmp_path / name))
        # Recreate the old collision: one surviving claim, links from both runs.
        db.executescript("""
            CREATE TABLE old_claims AS SELECT * FROM claims WHERE run_id = 'original';
            CREATE TABLE old_links AS SELECT DISTINCT claim_id, observation_id, resolved
                                      FROM claim_evidence;
            DROP TABLE claim_evidence;
            DROP TABLE claims;
            ALTER TABLE old_claims RENAME TO claims;
            ALTER TABLE old_links RENAME TO claim_evidence;
            CREATE UNIQUE INDEX old_claim_key ON claims (claim_id);
            CREATE UNIQUE INDEX old_link_key ON claim_evidence (claim_id, observation_id);
        """)

    with closing(store.connect(path)) as db:
        check_claim(query.run_detail(db, "original"), "original")
        # The discarded copy cannot be reconstructed from the surviving claim.
        assert not attempt(query.run_detail(db, "copy"), "a1")["claims"]
        store.ingest(db, tmp_path / "copy")
    with closing(store.connect(path)) as db:
        for name in ("original", "copy"):
            check_claim(query.run_detail(db, name), name)
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


def test_failed_claim_upgrade_rolls_back_both_renames(tmp_path):
    path = tmp_path / "legacy.sqlite"
    with closing(sqlite3.connect(path)) as db:
        # A name collision makes the second rename fail.
        db.executescript("""
            CREATE TABLE claims (claim_id TEXT PRIMARY KEY);
            INSERT INTO claims VALUES ('keep');
            CREATE TABLE claim_evidence (claim_id TEXT, observation_id TEXT, resolved INTEGER);
            CREATE TABLE legacy_claims (id INTEGER);
        """)
    with pytest.raises(sqlite3.OperationalError, match="legacy_claims"):
        store.connect(path)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT claim_id FROM claims").fetchone() == ("keep",)
        assert db.execute("SELECT * FROM claim_evidence").fetchall() == []
    path.rename(tmp_path / "recovered.sqlite")  # no open handle left on Windows


def test_free_text_duplicate_dropped_only_where_structured(detail):
    a1_roles = [(c["role"], c["structured"]) for c in attempt(detail, "a1")["claims"]]
    assert ("tester-report", 0) not in a1_roles
    a2_roles = [(c["role"], c["structured"]) for c in attempt(detail, "a2")["claims"]]
    assert ("tester-report", 0) in a2_roles   # no structured claim for a2 -> free text kept


def test_plan_lineage(detail):
    a2_plan = attempt(detail, "a2")["plans"][0]
    assert a2_plan["parent_plan_id"] == "a1-rename-note-001"
    assert a2_plan["solution_origin"] == "generated"
    assert attempt(detail, "a1")["plans"][0]["parent_plan_id"] is None


def test_request_and_meta(detail):
    meta = detail["meta"]
    assert meta["request"]["change"]["new_column"] == "customer_note"
    assert meta["scenario"].startswith("Rename Django field User.note")
    assert meta["topology"] == "roles"
    assert meta["checkpoint_revision"] == "bee7596271d1495f6992ae224aefde4410e816b8"
    assert meta["serving_version"] == "0.27.1" and meta["dev_only_model"] is False
    # The agent_claim event is v1, but the runner's checks are v0: the run is v0.
    assert meta["contract_version"] == "migproto.events/v0"


def test_results_prefer_agent_totals(detail):
    r = detail["results"]
    assert (r["model_call_count"], r["total_tokens"], r["model_seconds"]) == (8, 21000, 31.2)
    assert r["valid_proposal_rate"] == 1.0
    assert r["budget"]["max_total_tokens"] == 40000
    assert r["budget_remaining"]["tokens"] == 19000
    assert r["sampling"]["temperature"] == 1.0


def test_incomplete_verdict_passes_through(tmp_path):
    run = tmp_path / "incomplete-run"
    shutil.copytree(FIXTURE, run)
    summary = json.loads((run / "summary.json").read_text())
    summary.update(verdict="INCOMPLETE", ok=False, reason="token budget exhausted")
    (run / "summary.json").write_text(json.dumps(summary))
    c = store.connect(":memory:")
    store.ingest(c, run)
    d = query.run_detail(c, "incomplete-run")
    assert d["meta"]["verdict"] == "INCOMPLETE"
    assert d["results"]["reason"] == "token budget exhausted"


def test_in_progress_run_is_not_ingested(tmp_path):
    runs = tmp_path / "runs"
    shutil.copytree(FIXTURE, runs / "finished")
    shutil.copytree(FIXTURE, runs / "still-running")
    (runs / "still-running" / "summary.json").unlink()
    c = store.connect(":memory:")
    assert store.ingest_all(c, sources=(runs,)) == ["finished"]
