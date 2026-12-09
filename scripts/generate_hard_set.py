"""
ClaimSense — hard evaluation set generator
Author : Yugandhar Dhande
Purpose: Renders the 41 edge-case claims in evals/hard_cases.py to PDFs (same document layouts as
         the sample claims), adds their policies / prior claims to data/claims.db and writes
         data/hard_eval_labels.csv, so the full LLM pipeline can be evaluated on them:

    python -m scripts.generate_data        # base data first (creates the DB)
    python -m scripts.generate_hard_set
    python -m evals.run_evals --set hard   # needs OPENAI_API_KEY
"""

import csv
import shutil

from app import config, db
from evals.hard_cases import HARD_CASES
from scripts import generate_data as gd

_ddmmyyyy = gd.ddmmyyyy
gd.ddmmyyyy = lambda iso: _ddmmyyyy(iso) if iso else "Not provided"   # CLM-2040 has a blank licence date


def main() -> None:
    if not config.DB_PATH.exists():
        raise SystemExit("Run `python -m scripts.generate_data` first.")
    shutil.rmtree(config.HARD_CLAIMS_DIR, ignore_errors=True)
    config.HARD_CLAIMS_DIR.mkdir(parents=True)

    with db.connect() as conn:
        conn.execute("DELETE FROM policies WHERE policy_number LIKE 'NS-MOT-26H%'")
        conn.execute("DELETE FROM prior_claims WHERE policy_number LIKE 'NS-MOT-26H%'")
        for s in HARD_CASES:
            p = s["policy"]
            conn.execute(f"INSERT INTO policies ({', '.join(p)}) VALUES ({', '.join('?' * len(p))})", tuple(p.values()))
            for claim_date, amount in s["prior_claims"]:
                conn.execute("INSERT INTO prior_claims (policy_number, claim_date, amount) VALUES (?, ?, ?)",
                             (p["policy_number"], claim_date, amount))

    rows = []
    for s in HARD_CASES:
        folder = config.HARD_CLAIMS_DIR / s["claim_id"]
        folder.mkdir()
        f = s["form"]
        # The claim form shows what the claimant wrote (it may differ from the policy record).
        as_written = {**s, "policy": {**s["policy"], "policy_number": f.get("policy_number", s["policy"]["policy_number"]),
                                      "vehicle_reg": f.get("reg", s["policy"]["vehicle_reg"])}}
        gd.make_claim_form(as_written, folder)
        gd.make_survey_report(s, folder)
        if s["fir"]:
            gd.make_fir(s, folder)
        lab = s["label"]
        rows.append({"claim_id": s["claim_id"], "expected_route": lab["route"],
                     "expected_recommendation": lab["recommendation"], "is_fraud": lab["is_fraud"],
                     "expected_payable": "" if lab["payable"] is None else lab["payable"], "probe": lab["probe"]})

    with open(config.HARD_EVAL_LABELS_PATH, "w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    print(f"Created {len(rows)} hard claims in {config.HARD_CLAIMS_DIR.relative_to(config.ROOT_DIR)} "
          f"and labels in {config.HARD_EVAL_LABELS_PATH.relative_to(config.ROOT_DIR)}")


if __name__ == "__main__":
    main()
