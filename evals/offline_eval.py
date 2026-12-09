"""
Offline evaluation of the deterministic layer (no API key, runs in CI in about a second).

Question it answers: "If every LLM step were perfect, would the rules still route and pay
correctly?" Each scenario's ground truth is turned into the extraction a perfect reader would
return, plus the coverage and consistency judgments a perfect judge would return (the `label`
oracles in evals/hard_cases.py). Those are fed through the same steps as app/graph.py:

    policy_check -> (coverage, assess_amount) -> fraud_check -> route_claim

so any error is a rules error, not an LLM error. The LLM steps are measured separately by
evals/run_evals.py, which needs an OpenAI key.

Usage:
    python -m evals.offline_eval                  # current rules (app/rules.py)
    python -m evals.offline_eval --rules v1       # original rules, kept in evals/baseline/
    python -m evals.offline_eval --compare        # before/after table for both sets
"""

import argparse
import re
from datetime import date

from app import rules as rules_v2
from evals import spec_reference
from evals.baseline import rules_v1
from evals.hard_cases import HARD_CASES, SAMPLE_ORACLE
from scripts.generate_data import GARAGES, SCENARIOS

GARAGE_ROWS = {g[0]: {"garage_id": g[0], "name": g[1], "city": g[2], "watchlist": g[3]} for g in GARAGES}


def oracle_label(scenario: dict) -> dict:
    """Labels for a hard case, or the equivalent built from a sample claim's `expected` tuple."""
    if "label" in scenario:
        return scenario["label"]
    route, recommendation, is_fraud = scenario["expected"]
    base = dict(route=route, recommendation=recommendation, is_fraud=is_fraud, exclusions=[], inconsistencies=[],
                loss_cause="collision", third_party_injury=False, probe="sample claim")
    return {**base, **SAMPLE_ORACLE.get(scenario["claim_id"], {})}


def breath_reading(text: str) -> float | None:
    match = re.match(r"\s*(\d+(?:\.\d+)?)\s*mg", text or "")
    return float(match.group(1)) if match else None


def perfect_extraction(s: dict, label: dict) -> dict:
    """What a perfect reader returns for the scenario's PDFs (same shape as app/schemas.py)."""
    p, f, sv, fir = s["policy"], s["form"], s["survey"], s["fir"]
    claim_form = dict(
        policy_number=f.get("policy_number", p["policy_number"]), claimant_name=p["holder_name"],
        vehicle_reg=f.get("reg", p["vehicle_reg"]), loss_date=f["loss_date"], loss_time=f["loss_time"],
        loss_location=f["location"], intimation_date=f["intimation_date"], driver_name=f["driver"],
        driver_licence_no=f["licence_no"], licence_valid_till=f["licence_valid_till"],
        vehicle_use_at_time=f["use"], accident_description=f["description"], damaged_areas=f["damaged_areas"],
        loss_cause=label["loss_cause"], third_party_injury=label["third_party_injury"],
        fir_filed=f["fir"], witness_available=f["witness"].lower().startswith("yes"),
        garage_id=f["garage"], garage_estimate=float(f["estimate"]))
    survey = dict(surveyor_name=sv["surveyor"], inspection_date=sv["inspection_date"],
                  damaged_areas=sv["damaged_areas"], observations=sv["observations"],
                  cause_consistent_with_claim=sv["consistent"],
                  items=[{"description": d, "category": c, "amount": float(a)} for d, c, a in sv["items"]])
    fir_out = None if fir is None else dict(
        fir_number=fir["fir_number"], incident_date=fir["date"], incident_time=fir["time"],
        location=fir["location"], summary=fir["summary"], driver_intoxicated=fir["intoxicated"],
        breath_alcohol_mg_per_100ml=breath_reading(fir["breath"]))
    return {"claim_form": claim_form, "survey": survey, "fir": fir_out}


def perfect_judgments(label: dict) -> tuple[dict, list[dict]]:
    coverage = {"covered": not label["exclusions"], "exclusion_clause_ids": list(label["exclusions"]),
                "reasoning": "oracle", "confidence": "high"}
    inconsistencies = [{"topic": "oracle", "claim_form_says": "-", "other_document_says": "-", "severity": sev}
                       for sev in label["inconsistencies"]]
    return coverage, inconsistencies


def prior_claim_count(s: dict, loss_date: str) -> int:
    """Same window as db.count_prior_claims: claims in the 12 months before the accident."""
    try:
        loss = date.fromisoformat(loss_date)
    except ValueError:
        return 0  # same as SQLite: date('') is NULL, so nothing matches
    start = date(loss.year - 1, loss.month, min(loss.day, 28))
    return sum(start <= date.fromisoformat(d) < loss for d, _ in s["prior_claims"])


def run_pipeline(s: dict, version: str, fault=None) -> dict:
    """Mirror of app/graph.py for one claim, with perfect LLM steps. Exceptions -> FAILED (as in service.py).
    `fault(extracted, coverage)` optionally corrupts the LLM outputs in place (fault-injection runs)."""
    label = oracle_label(s)
    extracted = perfect_extraction(s, label)
    coverage, inconsistencies = perfect_judgments(label)
    if fault:
        fault(extracted, coverage)
    form, survey, fir = extracted["claim_form"], extracted["survey"], extracted["fir"]
    policy = s["policy"] if form["policy_number"] == s["policy"]["policy_number"] else None
    try:
        if version == "v1":
            r = rules_v1
            issues = r.check_policy(policy, form)
            flags = []
        else:
            r = rules_v2
            issues = r.check_policy(policy, form, fir)
            flags = r.review_flags(form, fir)
        cov, assessment = None, None
        if not issues:
            cov = coverage
            assessment = r.assess_amount(survey["items"], policy, form["loss_date"])
        prior = prior_claim_count(s, form["loss_date"]) if policy else 0
        fraud = r.fraud_score(policy, form, survey, fir, prior, GARAGE_ROWS.get(form["garage_id"]), inconsistencies)
        decision = (r.decide_route(issues, cov, assessment, fraud) if version == "v1"
                    else r.decide_route(issues, cov, assessment, fraud, flags))
        return {"route": decision["route"], "recommendation": decision["recommendation"],
                "payable": (assessment or {}).get("payable"), "fraud_score": fraud["score"],
                "reasons": decision["reasons"], "error": ""}
    except Exception as error:  # noqa: BLE001 - a crash is a result we want to count
        return {"route": "FAILED", "recommendation": None, "payable": None, "fraud_score": None,
                "reasons": [], "error": f"{type(error).__name__}: {error}"}


def score(cases: list[dict], version: str, verbose: bool = False) -> dict:
    rows = []
    for s in cases:
        label, got = oracle_label(s), run_pipeline(s, version)
        expected_payable = label.get("payable") if label["recommendation"] == "APPROVE" else None
        if "label" not in s and label["recommendation"] == "APPROVE":
            # sample claims: eval_labels.csv was computed WITH rules v1, so use the independent calculator
            expected_payable = spec_reference.payable(s["survey"]["items"], s["policy"], s["form"]["loss_date"])
        row = dict(claim_id=s["claim_id"], probe=label["probe"], expected_route=label["route"], got_route=got["route"],
                   expected_rec=label["recommendation"], got_rec=got["recommendation"],
                   expected_payable=expected_payable, got_payable=got["payable"], error=got["error"],
                   is_fraud=label["is_fraud"], flagged_siu=got["route"] == "SIU_INVESTIGATION")
        row["route_ok"] = row["got_route"] == row["expected_route"]
        row["rec_ok"] = row["got_rec"] == row["expected_rec"]
        row["payable_ok"] = None if expected_payable is None else row["got_payable"] == expected_payable
        row["all_ok"] = row["route_ok"] and row["rec_ok"] and row["payable_ok"] is not False
        rows.append(row)
        if verbose and not row["all_ok"]:
            print(f"  FAIL {row['claim_id']} {row['probe']}\n"
                  f"       route {row['expected_route']} -> {row['got_route']} | rec {row['expected_rec']} -> "
                  f"{row['got_rec']} | payable {expected_payable} -> {row['got_payable']} {row['error']}")
    payable_rows = [r for r in rows if r["payable_ok"] is not None]
    fraud = [r for r in rows if r["is_fraud"]]
    flagged = [r for r in rows if r["flagged_siu"]]
    return dict(
        n=len(rows), rows=rows,
        all_ok=sum(r["all_ok"] for r in rows),
        route_ok=sum(r["route_ok"] for r in rows),
        rec_ok=sum(r["rec_ok"] for r in rows),
        payable_ok=sum(bool(r["payable_ok"]) for r in payable_rows), payable_n=len(payable_rows),
        crashes=sum(r["got_route"] == "FAILED" for r in rows),
        wrong_auto=sum(r["got_route"] == "AUTO_APPROVE" and r["expected_route"] != "AUTO_APPROVE" for r in rows),
        fraud_recall=(sum(r["flagged_siu"] for r in fraud), len(fraud)),
        fraud_precision=(sum(r["is_fraud"] for r in flagged), len(flagged)),
    )


# ---------------------------------------------------------------------------
# Fault injection: realistic LLM mistakes. A fault is "contained" when the claim neither crashes
# nor gets a worse-than-labelled outcome (wrongly auto-approved, or approved instead of rejected).
# ---------------------------------------------------------------------------
def _coverage_misses_exclusion(extracted, coverage):
    coverage.update(covered=True, exclusion_clause_ids=[], confidence="high")


def _twelve_hour_time(extracted, coverage):
    hh, mm = map(int, extracted["claim_form"]["loss_time"].split(":"))
    extracted["claim_form"]["loss_time"] = f"{(hh % 12) or 12}:{mm:02d} {'AM' if hh < 12 else 'PM'}"


def _blank_field(name):
    def fault(extracted, coverage):
        extracted["claim_form"][name] = ""
    return fault


def _fir_not_extracted(extracted, coverage):
    extracted["fir"] = None


FAULTS = [
    ("coverage LLM misses the drink-driving exclusion", ["CLM-1014", "CLM-2023"], _coverage_misses_exclusion),
    ("extraction returns a 12-hour time", ["CLM-1009", "CLM-1018", "CLM-2034", "CLM-2037"], _twelve_hour_time),
    ("extraction leaves the licence date blank", ["CLM-1001", "CLM-1005", "CLM-2001", "CLM-2016"],
     _blank_field("licence_valid_till")),
    ("extraction leaves the reporting date blank", ["CLM-1002", "CLM-1007", "CLM-2031", "CLM-2032"],
     _blank_field("intimation_date")),
    ("extraction leaves the accident date blank", ["CLM-1003", "CLM-2010"], _blank_field("loss_date")),
]


def contained(label: dict, got: dict) -> bool:
    if got["route"] == "FAILED":
        return False
    if got["route"] == "AUTO_APPROVE" and label["route"] != "AUTO_APPROVE":
        return False
    if label["recommendation"] == "REJECT" and got["recommendation"] != "REJECT":
        return False
    return True


def fault_injection(version: str, verbose: bool = False) -> tuple[int, int]:
    by_id = {s["claim_id"]: s for s in SCENARIOS + HARD_CASES}
    ok = total = 0
    for name, claim_ids, fault in FAULTS:
        for claim_id in claim_ids:
            s = by_id[claim_id]
            got = run_pipeline(s, version, fault)
            good = contained(oracle_label(s), got)
            ok, total = ok + good, total + 1
            if verbose and not good:
                print(f"  NOT CONTAINED {claim_id} [{name}] -> {got['route']} {got['recommendation']} {got['error']}")
    return ok, total


def fmt(k: int, n: int) -> str:
    return f"{k}/{n} ({k / n:.0%})" if n else "n/a"


def summary_lines(name: str, res: dict) -> list[tuple[str, str]]:
    return [
        ("Cases fully correct", fmt(res["all_ok"], res["n"])),
        ("Route accuracy", fmt(res["route_ok"], res["n"])),
        ("Recommendation accuracy", fmt(res["rec_ok"], res["n"])),
        ("Payable exact (approvals)", fmt(res["payable_ok"], res["payable_n"])),
        ("Wrongly auto-approved", str(res["wrong_auto"])),
        ("Crashed (claim FAILED)", str(res["crashes"])),
        ("Fraud recall (SIU)", fmt(*res["fraud_recall"])),
        ("Fraud precision (SIU)", fmt(*res["fraud_precision"])),
    ]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    parser.add_argument("--rules", choices=["v1", "v2"], default="v2")
    parser.add_argument("--compare", action="store_true", help="before/after markdown table")
    args = parser.parse_args()

    sets = {"sample (20)": SCENARIOS, "hard (41)": HARD_CASES}
    if args.compare:
        print("| Metric | " + " | ".join(f"{s} v1 | {s} v2" for s in sets) + " |")
        print("|---|" + "---|---|" * len(sets))
        results = {(s, v): score(c, v) for s, c in sets.items() for v in ("v1", "v2")}
        metrics = [m for m, _ in summary_lines("", results[("hard (41)", "v2")])]
        for i, metric in enumerate(metrics):
            cells = [summary_lines("", results[(s, v)])[i][1] for s in sets for v in ("v1", "v2")]
            print(f"| {metric} | " + " | ".join(cells) + " |")
        f1, f2 = fault_injection("v1"), fault_injection("v2")
        print(f"\nLLM faults contained: v1 {fmt(*f1)} | v2 {fmt(*f2)}")
        return

    for name, cases in sets.items():
        print(f"\n=== {name} claims, rules {args.rules}, perfect LLM steps ===")
        res = score(cases, args.rules, verbose=True)
        for metric, value in summary_lines(name, res):
            print(f"  {metric:<28}: {value}")
    print(f"\n=== fault injection, rules {args.rules} ===")
    print(f"  {'LLM faults contained':<28}: {fmt(*fault_injection(args.rules, verbose=True))}")


if __name__ == "__main__":
    main()
