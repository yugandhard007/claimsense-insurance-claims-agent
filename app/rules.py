"""
ClaimSense — Agentic Motor Insurance Claims Processor
File   : app/rules.py
Purpose: Deterministic business rules. NO LLM in this file.

Original design: Shivank Agrawal (the LLM reads documents, Python decides every number).
v2 changes (Yugandhar Dhande), each found by the hard eval set in evals/hard_cases.py:
  * DEP-1 vehicle age is compared by date ("exceeding 6 months" = after reg date + 6 months),
    not by whole months, which under-depreciated cars a few days past a step (CLM-2002/2003/2006).
  * Money thresholds use exact integer arithmetic (the 140% estimate check flagged an estimate of
    exactly 140% as inflated because 1.4 * 10250 = 14349.999... in floating point, CLM-2037).
  * EXC-4 is enforced in code when the police FIR records a breath reading above 30 mg/100 ml,
    instead of relying only on the LLM coverage judgment.
  * review_flags(): conditions the wording states but v1 never checked: COND-1 (late intimation is
    reviewed by a claims officer), COND-4 (theft / third-party injury needs an FIR), dates that
    contradict each other, and missing or unreadable fields. Each one sends the claim to a human.
  * Missing or malformed fields (empty licence date, 12-hour times) no longer crash the claim.
"""

import re
from datetime import date

from app import config

# Depreciation rates for non-metal parts (policy clause DEP-1). Labour is never depreciated (OD-2).
CATEGORY_DEPRECIATION = {"plastic_rubber": 0.50, "fibre_glass": 0.30, "glass": 0.0, "labour": 0.0}

# DEP-1 metal schedule: (age in months it must NOT exceed, rate). Older than 120 months -> 50%.
METAL_SCHEDULE = [(6, 0.0), (12, 0.05), (24, 0.10), (36, 0.15), (48, 0.25), (60, 0.35), (120, 0.40)]

# Points added to the fraud score for each signal. Tuned by the fraud team, not by the LLM.
FRAUD_POINTS = {
    "EARLY_CLAIM": 25,                 # accident within 30 days of buying the policy
    "WATCHLIST_GARAGE": 25,            # garage has a history of inflated / staged claims
    "FIR_DATE_MISMATCH": 25,           # police report date differs from claim form date
    "REPEAT_CLAIMANT": 20,             # 2 or more claims on this policy in the last 12 months
    "SURVEYOR_DOUBTS_CAUSE": 20,       # surveyor says damage does not match the story
    "LATE_INTIMATION": 15,             # reported more than 7 days after the accident
    "ESTIMATE_INFLATED": 15,           # garage estimate far above surveyor's assessment
    "UNWITNESSED_NIGHT_ACCIDENT": 10,  # 10 pm - 5 am, no FIR, no witness
}
INCONSISTENCY_POINTS = {"high": 25, "medium": 10, "low": 0}  # from the LLM consistency check

# COND-4: losses that need a police FIR before the claim can be settled.
FIR_REQUIRED_CAUSES = {"theft", "malicious_damage"}
ALCOHOL_LIMIT_MG_PER_100ML = 30   # EXC-4


# ---------------------------------------------------------------------------
# Small helpers (tolerant of messy extracted values)
# ---------------------------------------------------------------------------
def to_date(value) -> date | None:
    """'YYYY-MM-DD' -> date. Empty or malformed values return None instead of raising."""
    try:
        return date.fromisoformat(str(value).strip())
    except (TypeError, ValueError):
        return None


def parse_hour(value) -> int | None:
    """'23:15', '9:05', '11:45 PM' -> hour 0-23. Unreadable -> None."""
    match = re.match(r"^\s*(\d{1,2})(?::(\d{2}))?\s*([AaPp][Mm])?\s*$", str(value or ""))
    if not match:
        return None
    hour = int(match.group(1))
    meridiem = (match.group(3) or "").upper()
    if meridiem == "PM" and hour < 12:
        hour += 12
    if meridiem == "AM" and hour == 12:
        hour = 0
    return hour if 0 <= hour < 24 else None


def normalise_reg(reg: str) -> str:
    """'ka-01 ab 1234' and 'KA-01-AB-1234' should be treated as the same car."""
    return re.sub(r"[^A-Z0-9]", "", str(reg or "").upper())


def add_months(start: date, months: int) -> date:
    """Same day-of-month `months` later, clamped to the end of a shorter month."""
    years, month_index = divmod(start.month - 1 + months, 12)
    year, month = start.year + years, month_index + 1
    for day in (start.day, 30, 29, 28):
        try:
            return date(year, month, day)
        except ValueError:
            continue
    raise ValueError(start)


def months_between(start: date, end: date) -> int:
    """Whole months from start to end (shown to the adjuster; not used for the rate)."""
    months = (end.year - start.year) * 12 + (end.month - start.month)
    if end.day < start.day:
        months -= 1
    return max(months, 0)


def metal_depreciation_rate(registration_date: date, loss_date: date) -> float:
    """Clause DEP-1: 'exceeding 6 months but not exceeding 1 year: 5%' etc., compared by date."""
    for months, rate in METAL_SCHEDULE:
        if loss_date <= add_months(registration_date, months):
            return rate
    return 0.50


def issue(code: str, clause: str | None, detail: str) -> dict:
    return {"code": code, "clause": clause, "detail": detail}


# ---------------------------------------------------------------------------
# Step 1: Hard policy checks (crisp facts -> no LLM needed)
# ---------------------------------------------------------------------------
def check_policy(policy: dict | None, form: dict, fir: dict | None = None) -> list[dict]:
    """
    Returns a list of issues that make the claim a REJECT recommendation.
    Facts that are missing or unreadable are NOT issues here; review_flags() sends them to a human.
    """
    if policy is None:
        return [issue("POLICY_NOT_FOUND", None, f"No policy found with number {form.get('policy_number')}")]

    issues = []
    loss_date = to_date(form.get("loss_date"))

    if normalise_reg(form.get("vehicle_reg")) != normalise_reg(policy["vehicle_reg"]):
        issues.append(issue("VEHICLE_MISMATCH", None,
                            f"Claim is for {form.get('vehicle_reg')} but policy covers {policy['vehicle_reg']}"))

    if loss_date and not (to_date(policy["start_date"]) <= loss_date <= to_date(policy["end_date"])):
        issues.append(issue("POLICY_NOT_ACTIVE", None, f"Accident on {loss_date} is outside policy period "
                                                       f"{policy['start_date']} to {policy['end_date']}"))

    if policy["policy_type"] == "THIRD_PARTY":
        issues.append(issue("NO_OWN_DAMAGE_COVER", "TP-1",
                            "Liability-only policy: damage to the insured's own car is not covered"))

    licence_till = to_date(form.get("licence_valid_till"))
    if licence_till and loss_date and licence_till < loss_date:
        issues.append(issue("LICENCE_EXPIRED", "EXC-5", f"Driver's licence expired on {licence_till}, "
                                                        f"before the accident on {loss_date}"))

    if fir:
        reading = fir.get("breath_alcohol_mg_per_100ml")
        if reading is not None and reading > ALCOHOL_LIMIT_MG_PER_100ML:
            issues.append(issue("DRIVER_INTOXICATED", "EXC-4", f"Police breath analyser reading {reading:g} mg/100 ml "
                                                               f"is above the {ALCOHOL_LIMIT_MG_PER_100ML} mg limit"))
    return issues


# ---------------------------------------------------------------------------
# Step 1b: Conditions that need a human, but are not grounds to reject
# ---------------------------------------------------------------------------
def review_flags(form: dict, fir: dict | None) -> list[dict]:
    flags = []
    loss_date, intimation = to_date(form.get("loss_date")), to_date(form.get("intimation_date"))

    missing = [name for name in ("loss_date", "intimation_date", "licence_valid_till")
               if to_date(form.get(name)) is None]
    if parse_hour(form.get("loss_time")) is None:
        missing.append("loss_time")
    if missing:
        flags.append(issue("MISSING_OR_UNREADABLE_DATA", None, f"Could not read: {', '.join(missing)}"))

    if loss_date and intimation:
        delay = (intimation - loss_date).days
        if delay < 0:
            flags.append(issue("DATES_INCONSISTENT", None,
                               f"Claim reported on {intimation}, before the accident date {loss_date}"))
        elif delay > config.INTIMATION_DAYS_LIMIT:
            flags.append(issue("LATE_INTIMATION_REVIEW", "COND-1",
                               f"Reported {delay} days after the accident; a claims officer decides whether "
                               f"to condone the delay"))

    cause = form.get("loss_cause", "")
    if fir is None and not form.get("fir_filed") and (cause in FIR_REQUIRED_CAUSES or form.get("third_party_injury")):
        reason = "third-party injury" if form.get("third_party_injury") else cause.replace("_", " ")
        flags.append(issue("FIR_REQUIRED", "COND-4", f"Police FIR is required for a {reason} claim and none was provided"))
    return flags


# ---------------------------------------------------------------------------
# Step 2: How much do we pay? (clauses OD-2, OD-3, DEP-1, DED-1, ADD-ZD)
# ---------------------------------------------------------------------------
def assess_amount(items: list[dict], policy: dict, loss_date_str: str) -> dict | None:
    """
    items  = surveyor's assessment lines [{"description", "category", "amount"}]
    Returns a full breakdown so the adjuster (and the claimant's letter) can show every rupee.
    Returns None when the accident date is unreadable (a human will assess it).
    """
    loss_date = to_date(loss_date_str)
    if loss_date is None:
        return None
    registration = to_date(policy["registration_date"])
    zero_dep = bool(policy["zero_dep"])
    metal_rate = metal_depreciation_rate(registration, loss_date)

    lines = []
    for item in items:
        if zero_dep:
            rate = 0.0  # ADD-ZD: no depreciation on parts
        elif item["category"] == "metal":
            rate = metal_rate
        else:
            rate = CATEGORY_DEPRECIATION[item["category"]]
        depreciation = round(item["amount"] * rate, 2)
        lines.append({**item, "dep_rate": rate, "depreciation": depreciation,
                      "net": round(item["amount"] - depreciation, 2)})

    gross = round(sum(line["amount"] for line in lines), 2)
    total_depreciation = round(sum(line["depreciation"] for line in lines), 2)
    deductible = 2000 if policy["engine_cc"] > 1500 else 1000   # DED-1
    idv = float(policy["idv"])

    # OD-3: repair cost above 75% of IDV -> constructive total loss. Compared in whole paise
    # so the boundary (exactly 75%) is never decided by floating-point rounding.
    total_loss = round(gross * 100) * 100 > round(config.TOTAL_LOSS_RATIO * 100) * round(idv * 100)
    if total_loss:
        payable = idv - deductible
    else:
        payable = min(max(gross - total_depreciation - deductible, 0), idv)

    return {
        "vehicle_age_months": months_between(registration, loss_date),
        "metal_dep_rate": metal_rate,
        "zero_dep": zero_dep,
        "lines": lines,
        "gross_assessed": gross,
        "total_depreciation": total_depreciation,
        "deductible": deductible,
        "idv": idv,
        "total_loss": total_loss,
        "payable": round(payable),  # pay in whole rupees
    }


# ---------------------------------------------------------------------------
# Step 3: Fraud score (rules + LLM-found inconsistencies)
# ---------------------------------------------------------------------------
def fraud_score(policy: dict | None, form: dict, survey: dict, fir: dict | None,
                prior_claims_12m: int, garage: dict | None, inconsistencies: list[dict]) -> dict:
    """Adds up points for every red flag. Returns {"score", "signals"} where signals explain the score."""
    signals = []

    def flag(code: str, detail: str, points: int | None = None):
        signals.append({"code": code, "points": points if points is not None else FRAUD_POINTS[code],
                        "detail": detail})

    loss_date = to_date(form.get("loss_date"))

    if policy and loss_date:
        days_since_start = (loss_date - to_date(policy["start_date"])).days
        if 0 <= days_since_start < config.EARLY_CLAIM_DAYS:
            flag("EARLY_CLAIM", f"Accident {days_since_start} days after policy start")

    if garage and garage["watchlist"]:
        flag("WATCHLIST_GARAGE", f"Garage {garage['garage_id']} ({garage['name']}) is on the fraud watchlist")

    if fir and loss_date and to_date(fir.get("incident_date")) not in (None, loss_date):
        flag("FIR_DATE_MISMATCH", f"FIR says {fir['incident_date']}, claim form says {form['loss_date']}")

    if prior_claims_12m >= 2:
        flag("REPEAT_CLAIMANT", f"{prior_claims_12m} claims on this policy in the last 12 months")

    if not survey["cause_consistent_with_claim"]:
        flag("SURVEYOR_DOUBTS_CAUSE", "Surveyor reports damage is not consistent with the claimed cause")

    intimation = to_date(form.get("intimation_date"))
    if loss_date and intimation and (intimation - loss_date).days > config.INTIMATION_DAYS_LIMIT:
        delay = (intimation - loss_date).days
        flag("LATE_INTIMATION", f"Reported {delay} days after the accident (limit {config.INTIMATION_DAYS_LIMIT})")

    surveyor_total = sum(item["amount"] for item in survey["items"])
    estimate = float(form.get("garage_estimate") or 0)
    ratio_pct = round(config.ESTIMATE_INFLATION_RATIO * 100)
    if surveyor_total > 0 and round(estimate * 100) > ratio_pct * round(surveyor_total):  # exact: no 1.4 * x float
        flag("ESTIMATE_INFLATED", f"Garage estimate Rs.{estimate:,.0f} is "
                                  f"{estimate / surveyor_total:.0%} of surveyor's Rs.{surveyor_total:,.0f}")

    hour = parse_hour(form.get("loss_time"))
    if hour is not None and (hour >= 22 or hour < 5) and not form.get("fir_filed") and not form.get("witness_available"):
        flag("UNWITNESSED_NIGHT_ACCIDENT", f"Accident at {form['loss_time']} with no FIR and no witness")

    for item in inconsistencies:
        points = INCONSISTENCY_POINTS[item["severity"]]
        if points:
            flag("DOCUMENT_INCONSISTENCY",
                 f"{item['topic']}: claim form says '{item['claim_form_says']}', "
                 f"other document says '{item['other_document_says']}'", points)

    return {"score": min(sum(s["points"] for s in signals), 100), "signals": signals}


# ---------------------------------------------------------------------------
# Step 4: Routing — who handles this claim next?
# ---------------------------------------------------------------------------
def decide_route(policy_issues: list[dict], coverage: dict | None, assessment: dict | None,
                 fraud: dict, flags: list[dict] | None = None) -> dict:
    """
    Returns {"route", "recommendation", "reasons"}.
      route          : AUTO_APPROVE | ADJUSTER_REVIEW | SIU_INVESTIGATION
      recommendation : APPROVE | REJECT  (the AI's suggestion; a human makes the final call
                       on anything that is not auto-approved)
    The AI may auto-APPROVE small clean claims, but it never auto-REJECTS.
    """
    reasons = []
    flags = flags or []

    if policy_issues:
        recommendation = "REJECT"
        reasons += [f"{i['code']}: {i['detail']}" for i in policy_issues]
    elif coverage and not coverage["covered"]:
        recommendation = "REJECT"
        reasons.append(f"Excluded by {', '.join(coverage['exclusion_clause_ids'])}: {coverage['reasoning']}")
    else:
        recommendation = "APPROVE"

    if fraud["score"] >= config.FRAUD_SIU_THRESHOLD:
        route = "SIU_INVESTIGATION"
        reasons.append(f"Fraud score {fraud['score']} >= {config.FRAUD_SIU_THRESHOLD}")
    elif recommendation == "REJECT":
        route = "ADJUSTER_REVIEW"
        reasons.append("Rejections always need human sign-off")
    elif flags:
        route = "ADJUSTER_REVIEW"
        reasons += [f"{f['code']}: {f['detail']}" for f in flags]
    elif fraud["score"] >= config.FRAUD_REVIEW_THRESHOLD:
        route = "ADJUSTER_REVIEW"
        reasons.append(f"Fraud score {fraud['score']} needs a second look")
    elif assessment is None:
        route = "ADJUSTER_REVIEW"
        reasons.append("Amount could not be assessed automatically")
    elif assessment["total_loss"]:
        route = "ADJUSTER_REVIEW"
        reasons.append("Constructive total loss (repair cost > 75% of IDV)")
    elif assessment["payable"] > config.AUTO_APPROVE_LIMIT_INR:
        route = "ADJUSTER_REVIEW"
        reasons.append(f"Payable Rs.{assessment['payable']:,} is above the auto-approve limit "
                       f"Rs.{config.AUTO_APPROVE_LIMIT_INR:,}")
    elif coverage and coverage["confidence"] != "high":
        route = "ADJUSTER_REVIEW"
        reasons.append(f"Coverage decision confidence is {coverage['confidence']}")
    else:
        route = "AUTO_APPROVE"
        reasons.append("Covered, low fraud risk, amount within auto-approve limit")

    return {"route": route, "recommendation": recommendation, "reasons": reasons}
