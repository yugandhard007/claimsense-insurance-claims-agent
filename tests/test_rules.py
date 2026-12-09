"""Unit tests for the deterministic layer (app/rules.py). No API key needed."""

from datetime import date

import pytest

from app import rules

POLICY = dict(policy_number="P1", vehicle_reg="KA-01-AB-1234", engine_cc=1197, registration_date="2024-01-15",
              policy_type="COMPREHENSIVE", start_date="2026-04-01", end_date="2027-03-31", idv=600000, zero_dep=0)
FORM = dict(policy_number="P1", vehicle_reg="KA-01-AB-1234", loss_date="2026-10-15", loss_time="14:30",
            intimation_date="2026-10-16", licence_valid_till="2034-01-01", fir_filed=False, witness_available=True,
            loss_cause="collision", third_party_injury=False, garage_id="G01", garage_estimate=22000)
SURVEY = dict(cause_consistent_with_claim=True, items=[{"description": "Bumper", "category": "plastic_rubber", "amount": 6000},
                                                       {"description": "Bonnet", "category": "metal", "amount": 10000},
                                                       {"description": "Labour", "category": "labour", "amount": 4000}])


@pytest.mark.parametrize("reg, rate", [
    ("2026-04-15", 0.0),    # exactly 6 months: "not exceeding 6 months" -> Nil
    ("2026-04-14", 0.05),   # 6 months + 1 day
    ("2025-10-15", 0.05),   # exactly 1 year
    ("2025-10-14", 0.10),   # 1 year + 1 day
    ("2021-10-15", 0.35),   # exactly 5 years
    ("2021-10-12", 0.40),   # 5 years + 3 days
    ("2016-10-15", 0.40),   # exactly 10 years
    ("2016-10-14", 0.50),   # 10 years + 1 day
])
def test_metal_depreciation_boundaries(reg, rate):
    assert rules.metal_depreciation_rate(date.fromisoformat(reg), date(2026, 10, 15)) == rate


def test_add_months_clamps_month_end():
    assert rules.add_months(date(2026, 1, 31), 1) == date(2026, 2, 28)
    assert rules.add_months(date(2024, 8, 31), 6) == date(2025, 2, 28)


@pytest.mark.parametrize("text, hour", [("23:15", 23), ("9:05", 9), ("11:45 PM", 23), ("12:10 AM", 0),
                                        ("12:30 pm", 12), ("", None), ("noon", None), ("25:00", None)])
def test_parse_hour(text, hour):
    assert rules.parse_hour(text) == hour


def test_base_payable():
    a = rules.assess_amount(SURVEY["items"], POLICY, "2026-10-15")
    assert (a["gross_assessed"], a["total_depreciation"], a["deductible"], a["payable"]) == (20000, 4500, 1000, 14500)


def test_total_loss_boundary_is_exact():
    policy = {**POLICY, "idv": 400000}
    at = [{"description": "x", "category": "labour", "amount": 300000}]
    above = [{"description": "x", "category": "labour", "amount": 300000.01}]
    assert rules.assess_amount(at, policy, "2026-10-15")["total_loss"] is False
    assert rules.assess_amount(above, policy, "2026-10-15")["total_loss"] is True


def test_estimate_exactly_140_percent_is_not_inflated():
    survey = {**SURVEY, "items": [{"description": "x", "category": "labour", "amount": 10250}]}
    exactly = rules.fraud_score(POLICY, {**FORM, "garage_estimate": 14350}, survey, None, 0, None, [])
    above = rules.fraud_score(POLICY, {**FORM, "garage_estimate": 14351}, survey, None, 0, None, [])
    assert "ESTIMATE_INFLATED" not in [s["code"] for s in exactly["signals"]]
    assert "ESTIMATE_INFLATED" in [s["code"] for s in above["signals"]]


def test_breath_reading_above_limit_is_rejected_in_code():
    fir = {"incident_date": "2026-10-15", "breath_alcohol_mg_per_100ml": 31.0, "driver_intoxicated": True}
    codes = [i["code"] for i in rules.check_policy(POLICY, FORM, fir)]
    assert codes == ["DRIVER_INTOXICATED"]
    assert rules.check_policy(POLICY, FORM, {**fir, "breath_alcohol_mg_per_100ml": 30.0}) == []


def test_licence_valid_on_the_day_of_expiry():
    assert rules.check_policy(POLICY, {**FORM, "licence_valid_till": "2026-10-15"}) == []
    assert rules.check_policy(POLICY, {**FORM, "licence_valid_till": "2026-10-14"})[0]["code"] == "LICENCE_EXPIRED"


@pytest.mark.parametrize("changes, code", [
    ({"intimation_date": "2026-10-23"}, "LATE_INTIMATION_REVIEW"),
    ({"intimation_date": "2026-10-12"}, "DATES_INCONSISTENT"),
    ({"loss_cause": "theft"}, "FIR_REQUIRED"),
    ({"third_party_injury": True}, "FIR_REQUIRED"),
    ({"licence_valid_till": ""}, "MISSING_OR_UNREADABLE_DATA"),
    ({"loss_time": "around evening"}, "MISSING_OR_UNREADABLE_DATA"),
])
def test_review_flags(changes, code):
    assert code in [f["code"] for f in rules.review_flags({**FORM, **changes}, None)]


def test_no_review_flags_for_clean_claim_and_fir_satisfies_cond4():
    assert rules.review_flags(FORM, None) == []
    assert rules.review_flags({**FORM, "loss_cause": "theft", "fir_filed": True}, {"incident_date": "2026-10-15"}) == []


def test_review_flag_routes_to_adjuster_even_with_zero_fraud_score():
    a = rules.assess_amount(SURVEY["items"], POLICY, "2026-10-15")
    clean = rules.decide_route([], {"covered": True, "confidence": "high", "exclusion_clause_ids": []}, a,
                               {"score": 0, "signals": []})
    flagged = rules.decide_route([], {"covered": True, "confidence": "high", "exclusion_clause_ids": []}, a,
                                 {"score": 0, "signals": []}, [{"code": "FIR_REQUIRED", "detail": "x"}])
    assert clean["route"] == "AUTO_APPROVE"
    assert flagged["route"] == "ADJUSTER_REVIEW"
