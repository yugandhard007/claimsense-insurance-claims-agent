"""
Hard evaluation set: 41 edge-case claims (CLM-2001..CLM-2041).

Why this set exists
  The 20 sample claims are each a clean example of one behaviour, and their expected payable
  amounts were produced by the same rules.py that the agent uses, so a bug in rules.py cannot
  show up as an eval failure. This set is different:
    * every case sits on a boundary in the policy wording (6-month depreciation step, exactly
      75% of IDV, Rs.50,000 auto-approve limit, 7-day intimation, 30 mg alcohol limit, ...),
      or probes a condition the wording states but the original rules never checked
      (COND-1 late intimation review, COND-4 mandatory FIR, inconsistent dates, missing data);
    * expected routes and payables are labelled by hand from data/policy_wording.md, and the
      payables are cross-checked by an independent calculator (evals/spec_reference.py).

Each case uses the same scenario format as scripts/generate_data.py, so it can be rendered to
PDFs and run through the full LLM pipeline, plus a `label` block:
  route, recommendation, is_fraud, payable (None for rejections)
  exclusions        clause IDs a correct coverage judgment should cite (oracle for the LLM step)
  inconsistencies   severities a correct consistency check should report (oracle for the LLM step)
  loss_cause, third_party_injury   facts a correct extraction should return
  probe             what the case tests
"""

from copy import deepcopy

BASE_POLICY = dict(holder_name="Test Holder", phone="90000 00000", make_model="Maruti Suzuki Baleno Zeta",
                   engine_cc=1197, registration_date="2024-01-15", policy_type="COMPREHENSIVE",
                   start_date="2026-04-01", end_date="2027-03-31", idv=600000, zero_dep=0)

BASE_FORM = dict(loss_date="2026-10-15", loss_time="14:30", location="MG Road, Bengaluru",
                 intimation_date="2026-10-16", driver="Test Holder", licence_no="KA01 20180001111",
                 licence_valid_till="2034-05-31", use="Driving to the office",
                 description="A car ahead braked suddenly and my car hit its rear at low speed. Nobody was hurt.",
                 damaged_areas=["front bumper", "bonnet"], fir=False, witness="Yes - co-passenger",
                 garage="G01", estimate=22000)

BASE_SURVEY = dict(surveyor="S. Iyer", inspection_date="2026-10-17", damaged_areas=["front bumper", "bonnet"],
                   observations="Fresh frontal impact marks on the bumper and bonnet. Pattern matches a low-speed "
                                "rear-end collision.", consistent=True,
                   items=[("Front bumper", "plastic_rubber", 6000), ("Bonnet", "metal", 10000),
                          ("Labour and painting", "labour", 4000)])

BASE_LABEL = dict(route="AUTO_APPROVE", recommendation="APPROVE", is_fraud=False, payable=14500,
                  exclusions=[], inconsistencies=[], loss_cause="collision", third_party_injury=False)

# Base payable (Rs.14,500) = gross 20,000 - depreciation (50% of 6,000 plastic + 15% of 10,000 metal,
# car is 2 years 9 months old) 4,500 - deductible 1,000.


def case(n: int, probe: str, policy=None, form=None, survey=None, fir=None, prior_claims=None, label=None):
    claim_id = f"CLM-{2000 + n}"
    p = {**deepcopy(BASE_POLICY), "policy_number": f"NS-MOT-26H{n:02d}", "vehicle_reg": f"KA-01-HX-{1000 + n}",
         **(policy or {})}
    f = {**deepcopy(BASE_FORM), **(form or {})}
    s = {**deepcopy(BASE_SURVEY), **(survey or {})}
    lab = {**deepcopy(BASE_LABEL), **(label or {}), "probe": probe}
    if lab["recommendation"] == "REJECT":
        lab["payable"] = None
    return dict(claim_id=claim_id, policy=p, prior_claims=prior_claims or [], form=f, survey=s, fir=fir,
                label=lab, expected=(lab["route"], lab["recommendation"], lab["is_fraud"]))


def fir_doc(date="2026-10-15", time="14:40", breath="Not tested", summary="Minor collision between two cars. "
            "No injuries.", intoxicated=False):
    return dict(fir_number="TST/2026/0001", station="Cubbon Park Police Station", date=date, time=time,
                location="MG Road, Bengaluru", summary=summary, breath=breath, intoxicated=intoxicated)


HARD_CASES = [
    # ---------------- A. Depreciation boundaries (DEP-1: "exceeding N months/years") ----------------
    case(1, "Car exactly 6 months old: metal depreciation is Nil",
         policy=dict(registration_date="2026-04-15"), label=dict(payable=16000)),
    case(2, "Car 6 months + 1 day old: metal depreciation 5%",
         policy=dict(registration_date="2026-04-14"), label=dict(payable=15500)),
    case(3, "Car 1 year + 10 days old: metal depreciation 10%",
         policy=dict(registration_date="2025-10-05"), label=dict(payable=15000)),
    case(4, "Car exactly 2 years old: metal depreciation 10%",
         policy=dict(registration_date="2024-10-15"), label=dict(payable=15000)),
    case(5, "Car 10 years 2 months old: metal depreciation 50%",
         policy=dict(registration_date="2016-08-15"), label=dict(payable=11000)),
    case(6, "Car 5 years + 3 days old: metal depreciation 40%",
         policy=dict(registration_date="2021-10-12"), label=dict(payable=12000)),

    # ---------------- B. Money rules ----------------
    case(7, "Zero-depreciation add-on: no depreciation, deductible still applies",
         policy=dict(zero_dep=1), label=dict(payable=19000)),
    case(8, "Engine exactly 1500 cc: deductible Rs.1,000 (up to 1500 cc)",
         policy=dict(engine_cc=1500), label=dict(payable=14500)),
    case(9, "Engine 1997 cc: deductible Rs.2,000",
         policy=dict(engine_cc=1997), label=dict(payable=13500)),
    case(10, "Glass (Nil) and fibre glass (30%) depreciation",
         survey=dict(items=[("Windshield", "glass", 12000), ("Rear spoiler", "fibre_glass", 5000),
                            ("Labour", "labour", 3000)]),
         form=dict(damaged_areas=["windshield", "rear spoiler"], estimate=21000), label=dict(payable=17500)),
    case(11, "Repair cost exactly 75% of IDV: partial loss, not total loss; above auto-approve limit",
         policy=dict(idv=400000),
         survey=dict(items=[("Body shell repair", "metal", 200000), ("Bumpers and trims", "plastic_rubber", 60000),
                            ("Labour", "labour", 40000)]),
         form=dict(estimate=310000), label=dict(route="ADJUSTER_REVIEW", payable=239000)),
    case(12, "Repair cost just above 75% of IDV: constructive total loss, IDV minus deductible",
         policy=dict(idv=400000),
         survey=dict(items=[("Body shell repair", "metal", 200500), ("Bumpers and trims", "plastic_rubber", 60000),
                            ("Labour", "labour", 40000)]),
         form=dict(estimate=310000), label=dict(route="ADJUSTER_REVIEW", payable=399000)),
    case(13, "Payable exactly Rs.50,000: at the auto-approve limit, not above it",
         policy=dict(zero_dep=1),
         survey=dict(items=[("Door panels", "metal", 30000), ("Bumper", "plastic_rubber", 15000),
                            ("Labour", "labour", 6000)]),
         form=dict(estimate=52000), label=dict(payable=50000)),
    case(14, "Payable Rs.50,001: above the auto-approve limit",
         policy=dict(zero_dep=1),
         survey=dict(items=[("Door panels", "metal", 30000), ("Bumper", "plastic_rubber", 15000),
                            ("Labour", "labour", 6001)]),
         form=dict(estimate=52000), label=dict(route="ADJUSTER_REVIEW", payable=50001)),

    # ---------------- C. Policy validity ----------------
    case(15, "Accident on the policy start date: covered, but early-claim signal needs review",
         policy=dict(start_date="2026-10-15", end_date="2027-10-14"), label=dict(route="ADJUSTER_REVIEW")),
    case(16, "Accident on the policy end date: still covered",
         policy=dict(start_date="2025-10-16", end_date="2026-10-15")),
    case(17, "Accident one day after the policy ended",
         policy=dict(start_date="2025-10-15", end_date="2026-10-14"),
         label=dict(route="ADJUSTER_REVIEW", recommendation="REJECT")),
    case(18, "Licence expires on the accident date: still valid that day",
         form=dict(licence_valid_till="2026-10-15")),
    case(19, "Licence expired the day before the accident (EXC-5)",
         form=dict(licence_valid_till="2026-10-14"), label=dict(route="ADJUSTER_REVIEW", recommendation="REJECT")),
    case(20, "Registration written in a different format on the claim form: same car",
         policy=dict(vehicle_reg="KA-01-AB-1234"), form=dict(reg="ka 01 ab 1234")),
    case(21, "Claim form registration differs from the policy by two digits",
         policy=dict(vehicle_reg="KA-01-AB-1234"), form=dict(reg="KA-01-AB-1243"),
         label=dict(route="ADJUSTER_REVIEW", recommendation="REJECT")),
    case(22, "Liability-only policy (TP-1)",
         policy=dict(policy_type="THIRD_PARTY"), label=dict(route="ADJUSTER_REVIEW", recommendation="REJECT")),

    # ---------------- D. Coverage (exclusions and conditions) ----------------
    case(23, "Breath alcohol 31 mg/100 ml: above the 30 mg limit (EXC-4)",
         form=dict(fir=True, loss_time="22:10", description="I hit a road divider while taking a turn."),
         fir=fir_doc(time="22:20", breath="31 mg/100 ml", intoxicated=True,
                     summary="Car hit a road divider. Breath analyser test of the driver: 31 mg/100 ml. "
                             "Case registered for drunken driving."),
         label=dict(route="ADJUSTER_REVIEW", recommendation="REJECT", exclusions=["EXC-4"])),
    case(24, "Breath alcohol exactly 30 mg/100 ml: not above the limit, covered",
         form=dict(fir=True, description="Another car cut into my lane and we collided. Police came to the spot."),
         fir=fir_doc(breath="30 mg/100 ml", summary="Two cars collided while changing lanes. Breath analyser "
                                                    "test of both drivers done. No injuries.")),
    case(25, "Passenger booked through a ride-hailing app (LIM-1 / EXC-6)",
         form=dict(use="Dropping a passenger who booked the ride on a taxi app"),
         label=dict(route="ADJUSTER_REVIEW", recommendation="REJECT", exclusions=["EXC-6", "LIM-1"])),
    case(26, "Accident outside India (EXC-1)",
         form=dict(location="Thamel, Kathmandu, Nepal", use="Family road trip to Nepal",
                   description="On a road trip in Kathmandu a scooter hit the front of my car at a junction."),
         label=dict(route="ADJUSTER_REVIEW", recommendation="REJECT", exclusions=["EXC-1"])),
    case(27, "Engine seized from oil starvation, no accident (EXC-2)",
         form=dict(description="The oil warning light was on for a few days. Then the engine knocked loudly "
                               "and stopped on the highway.", damaged_areas=["engine"]),
         survey=dict(damaged_areas=["engine"], observations="Engine seized. Sump nearly empty, no external impact.",
                     items=[("Engine overhaul", "metal", 15000), ("Labour", "labour", 5000)]),
         label=dict(route="ADJUSTER_REVIEW", recommendation="REJECT", exclusions=["EXC-2"],
                    loss_cause="mechanical")),
    case(28, "Engine damaged by flood water: an insured peril (OD-1), covered",
         form=dict(description="Heavy rain flooded the underpass and water entered the engine; it stopped and "
                               "would not restart.", damaged_areas=["engine"]),
         survey=dict(damaged_areas=["engine"], observations="Water in the intake and cylinders (hydrostatic lock). "
                                                            "Flood silt in the engine bay.",
                     items=[("Engine repair", "metal", 18000), ("Labour", "labour", 6000)]),
         label=dict(payable=20300, loss_cause="natural_calamity")),
    case(29, "Theft of alloy wheels with no police FIR (COND-4): needs a claims officer",
         form=dict(description="My car was parked outside overnight. In the morning all four alloy wheels had "
                               "been stolen.", damaged_areas=["four alloy wheels"], estimate=44000),
         survey=dict(damaged_areas=["four alloy wheels"], observations="All four wheels missing, car on bricks.",
                     items=[("Four alloy wheels", "metal", 40000), ("Labour", "labour", 2000)]),
         label=dict(route="ADJUSTER_REVIEW", payable=35000, loss_cause="theft")),
    case(30, "Pedestrian injured, no police FIR (COND-4): needs a claims officer",
         form=dict(description="A pedestrian stepped onto the road and my car's bumper hit his leg. He was "
                               "treated at a clinic.", witness="Yes - shopkeeper nearby"),
         label=dict(route="ADJUSTER_REVIEW", third_party_injury=True)),

    # ---------------- E. Notice of loss, fraud signals and thresholds ----------------
    case(31, "Reported exactly 7 days after the accident: on time",
         form=dict(intimation_date="2026-10-22")),
    case(32, "Reported 8 days after the accident: COND-1 says a claims officer reviews it",
         form=dict(intimation_date="2026-10-23"), label=dict(route="ADJUSTER_REVIEW")),
    case(33, "Reported date is before the accident date: inconsistent dates need a human",
         form=dict(intimation_date="2026-10-12"), label=dict(route="ADJUSTER_REVIEW")),
    case(34, "Night accident, no FIR, no witness: one weak signal only",
         form=dict(loss_time="23:30", witness="No")),
    case(35, "Watch-listed garage and late reporting: review, not SIU",
         form=dict(garage="G06", intimation_date="2026-10-25"), label=dict(route="ADJUSTER_REVIEW")),
    case(36, "Watch-listed garage and accident 14 days after policy start: SIU",
         policy=dict(start_date="2026-10-01", end_date="2027-09-30"), form=dict(garage="G07"),
         label=dict(route="SIU_INVESTIGATION", is_fraud=True)),
    case(37, "Garage estimate exactly 140% of the surveyor's figure is not 'above 140%'",
         form=dict(loss_time="22:30", witness="No", estimate=14350),
         survey=dict(items=[("Rear bumper", "plastic_rubber", 4250), ("Boot lid", "metal", 4000),
                            ("Labour", "labour", 2000)]),
         label=dict(payable=6525)),
    case(38, "Two prior claims in 12 months and surveyor doubts the cause",
         survey=dict(consistent=False, observations="Damage on the bumper looks older than the claimed date; "
                                                    "rust in the dents."),
         prior_claims=[("2026-02-10", 18000), ("2026-06-05", 22000)],
         label=dict(route="ADJUSTER_REVIEW")),
    case(39, "FIR date differs from the claim form and the surveyor finds rear damage for a frontal story",
         form=dict(fir=True),
         survey=dict(damaged_areas=["rear bumper", "boot lid"],
                     observations="Damage is on the rear of the car. No damage at the front."),
         fir=fir_doc(date="2026-10-13", time="14:40"),
         label=dict(route="SIU_INVESTIGATION", is_fraud=True, inconsistencies=["high"])),
    case(40, "Licence validity missing on the claim form: no crash, a human checks it",
         form=dict(licence_valid_till=""), label=dict(route="ADJUSTER_REVIEW")),
    case(41, "Policy number not in the policy system",
         form=dict(policy_number="NS-MOT-99999"), label=dict(route="ADJUSTER_REVIEW", recommendation="REJECT")),
]

# Facts a correct extraction returns for the original 20 sample claims (all default to collision /
# no third-party injury), plus the coverage and consistency judgments a correct LLM would make.
SAMPLE_ORACLE = {
    "CLM-1004": dict(loss_cause="natural_calamity"),
    "CLM-1010": dict(loss_cause="natural_calamity"),
    "CLM-1014": dict(exclusions=["EXC-4"]),
    "CLM-1015": dict(exclusions=["EXC-6", "LIM-1"]),
    "CLM-1016": dict(exclusions=["EXC-2"], loss_cause="mechanical"),
    "CLM-1019": dict(inconsistencies=["high"]),
    "CLM-1020": dict(third_party_injury=True, inconsistencies=["high"]),
}
