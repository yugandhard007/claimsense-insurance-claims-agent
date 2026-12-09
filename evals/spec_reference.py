"""
Independent reference calculator for the payable amount, written straight from the policy wording
(data/policy_wording.md: OD-2, OD-3, DEP-1, DED-1, ADD-ZD) and deliberately NOT importing app.rules.

It exists so the eval labels do not depend on the code under test. tests/test_hard_set.py checks
that the hand-written payable in every hard case agrees with this calculator.
"""

from datetime import date


def add_months(d: date, months: int) -> date:
    """Same day-of-month `months` later (clamped to the month's last day)."""
    y, m = divmod(d.month - 1 + months, 12)
    year, month = d.year + y, m + 1
    for day in (d.day, 30, 29, 28):
        try:
            return date(year, month, day)
        except ValueError:
            continue
    raise ValueError(d)


# DEP-1 metal schedule: (age limit in months, rate). "Not exceeding N" means loss_date <= reg + N months.
METAL_STEPS = [(6, 0.0), (12, 0.05), (24, 0.10), (36, 0.15), (48, 0.25), (60, 0.35), (120, 0.40)]
OTHER = {"plastic_rubber": 0.50, "fibre_glass": 0.30, "glass": 0.0, "labour": 0.0}


def metal_rate(registration: date, loss: date) -> float:
    for months, rate in METAL_STEPS:
        if loss <= add_months(registration, months):
            return rate
    return 0.50


def payable(items: list[tuple[str, str, float]], policy: dict, loss_date: str) -> int:
    loss = date.fromisoformat(loss_date)
    reg = date.fromisoformat(policy["registration_date"])
    gross = sum(amount for _, _, amount in items)
    deductible = 1000 if policy["engine_cc"] <= 1500 else 2000
    idv = policy["idv"]
    if gross > idv * 3 / 4:                       # OD-3, exact fraction (no float 0.75 * idv)
        return round(idv - deductible)
    dep = 0.0
    if not policy["zero_dep"]:
        for _, category, amount in items:
            dep += amount * (metal_rate(reg, loss) if category == "metal" else OTHER[category])
    return round(min(max(gross - dep - deductible, 0), idv))
