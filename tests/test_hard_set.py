"""The hard eval set: labels are consistent, v2 rules pass all of it, v1 failures are documented."""

import pytest

from evals import offline_eval, spec_reference
from evals.hard_cases import HARD_CASES
from scripts.generate_data import SCENARIOS


@pytest.mark.parametrize("case", [c for c in HARD_CASES if c["label"]["payable"] is not None],
                         ids=lambda c: c["claim_id"])
def test_hand_labelled_payable_matches_independent_calculator(case):
    assert case["label"]["payable"] == spec_reference.payable(case["survey"]["items"], case["policy"],
                                                              case["form"]["loss_date"])


def test_claim_ids_are_unique():
    ids = [c["claim_id"] for c in HARD_CASES + SCENARIOS]
    assert len(ids) == len(set(ids))


@pytest.mark.parametrize("cases", [SCENARIOS, HARD_CASES], ids=["sample", "hard"])
def test_v2_rules_fully_correct_with_perfect_llm_steps(cases):
    res = offline_eval.score(cases, "v2")
    assert res["all_ok"] == res["n"], [r["claim_id"] for r in res["rows"] if not r["all_ok"]]


def test_v1_baseline_failures_are_the_documented_ones():
    res = offline_eval.score(HARD_CASES, "v1")
    failed = sorted(r["claim_id"] for r in res["rows"] if not r["all_ok"])
    assert failed == ["CLM-2002", "CLM-2003", "CLM-2006", "CLM-2029", "CLM-2030", "CLM-2032", "CLM-2033",
                      "CLM-2037", "CLM-2040"]


def test_v2_contains_every_injected_llm_fault():
    ok, total = offline_eval.fault_injection("v2")
    assert ok == total
