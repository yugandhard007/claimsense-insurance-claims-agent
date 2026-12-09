"""
End-to-end run of the real LangGraph pipeline (SQLite checkpoints, interrupt/resume, audit log)
with the three LLM touch-points replaced by the oracle answers. Proves the wiring, not the LLM.
"""

import pytest

from app import config, db, graph
from evals import offline_eval
from evals.hard_cases import HARD_CASES

BY_ID = {c["claim_id"]: c for c in HARD_CASES}
USAGE = {"step": "fake", "model": "fake", "input_tokens": 0, "output_tokens": 0, "cost_inr": 0.0}


@pytest.fixture()
def fake_app(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "claims.db")
    monkeypatch.setattr(config, "CHECKPOINT_DB_PATH", tmp_path / "checkpoints.db")
    db.init_db()
    with db.connect() as conn:
        conn.execute("INSERT INTO garages VALUES ('G01', 'Test Garage', 'Bengaluru', 0)")
        for c in HARD_CASES:
            p = c["policy"]
            conn.execute(f"INSERT INTO policies ({', '.join(p)}) VALUES ({', '.join('?' * len(p))})", tuple(p.values()))

    def claim_of(docs_dir):
        return BY_ID[str(docs_dir).rsplit("/", 1)[-1]]

    def extract(docs_dir):
        c = claim_of(docs_dir)
        return offline_eval.perfect_extraction(c, c["label"]), [USAGE]

    def coverage(extracted):
        c = next(c for c in HARD_CASES if c["policy"]["vehicle_reg"] == extracted["claim_form"]["vehicle_reg"]
                 or c["form"].get("reg") == extracted["claim_form"]["vehicle_reg"])
        cov, _ = offline_eval.perfect_judgments(c["label"])
        return cov, [], [USAGE]

    monkeypatch.setattr(graph, "extract_documents", extract)
    monkeypatch.setattr(graph, "check_coverage", coverage)
    monkeypatch.setattr(graph, "check_consistency", lambda extracted: ([], USAGE))
    monkeypatch.setattr(graph, "write_letter", lambda state, decision, amount: (f"{decision} {amount}", USAGE))
    graph.get_app.cache_clear()
    yield
    graph.get_app.cache_clear()


def test_clean_claim_is_auto_approved_end_to_end(fake_app):
    from app.service import process_claim
    claim = process_claim("CLM-2001", "hard/CLM-2001")
    assert (claim["status"], claim["final_amount"]) == ("APPROVED", 16000)


def test_theft_without_fir_pauses_for_adjuster_then_resumes(fake_app):
    from app.schemas import ReviewDecision
    from app.service import process_claim, review_claim
    claim = process_claim("CLM-2029", "hard/CLM-2029")
    assert (claim["status"], claim["route"], claim["payable_amount"]) == ("PENDING_ADJUSTER", "ADJUSTER_REVIEW", 35000)
    done = review_claim("CLM-2029", ReviewDecision(decision="APPROVE", approved_amount=35000, reviewer="Test Adjuster",
                                                   notes="FIR copy received"))
    assert (done["status"], done["final_amount"]) == ("APPROVED", 35000)
    assert [a["step"] for a in db.get_audit("CLM-2029")][-2:] == ["human_review", "finalize"]


def test_blank_licence_date_does_not_fail_the_claim(fake_app):
    from app.service import process_claim
    claim = process_claim("CLM-2040", "hard/CLM-2040")
    assert claim["status"] == "PENDING_ADJUSTER" and not claim["error"]
