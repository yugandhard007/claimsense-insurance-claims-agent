# ClaimSense: an agentic motor-insurance claims processor, stress-tested

A LangGraph agent that settles Indian private-car insurance claims end to end. It reads the claim
PDFs, checks the policy, decides coverage by citing policy clauses, calculates the payable amount,
scores fraud risk, and then either auto-approves small clean claims or pauses for a human adjuster
or the Special Investigation Unit (SIU).

**Demo** (real offline evaluation runs, original rules vs fixed rules, about 36 s): [full video with captions](assets/demo.mp4)

![Demo](assets/demo.gif)

This repository adds an **adversarial evaluation layer** to that agent. It includes 41 hand-labelled
edge-case claims, an offline harness that isolates the deterministic rules from the LLM, and LLM
fault injection. Those tests found **9 claims the original rules got wrong**: overpaid amounts,
claims auto-approved that the policy says need an officer, a false fraud signal, and one crash.
All were fixed, and each fix is covered by tests.

## Results

The offline harness feeds every claim through the real rules with *perfect* LLM outputs, so any
error is a rules error. `python -m evals.offline_eval --compare` runs in CI on every push.

| Metric | 20 sample claims, original | 20 sample claims, v2 | 41 hard claims, original | 41 hard claims, v2 |
|---|---|---|---|---|
| Cases fully correct | 20/20 | 20/20 | **32/41 (78%)** | **41/41 (100%)** |
| Route accuracy | 20/20 | 20/20 | 35/41 (85%) | 41/41 |
| Payable exact (approvals) | 14/14 | 14/14 | 28/32 (88%) | 32/32 |
| Wrongly auto-approved | 0 | 0 | **4** | **0** |
| Crashed (claim FAILED) | 0 | 0 | 1 | 0 |
| Fraud recall / precision (SIU) | 4/4, 4/4 | 4/4, 4/4 | 2/2, 2/2 | 2/2, 2/2 |

**LLM faults contained: 3/16 (19%) → 16/16 (100%).** Five realistic LLM mistakes were injected
across 16 claims: the coverage step missing a drink-driving exclusion, a 12-hour time, and blank
licence, reporting or accident dates. A fault counts as contained when the claim neither crashes
nor gets a worse outcome than its label. With the original rules, two drink-driving claims were
auto-approved, a night-time claim was auto-approved, and 10 claims crashed.

The original 20 sample claims pass with both versions. Their labelled payables were computed by
the same `rules.py` under test, so they could not have caught these bugs. The hard set is labelled
by hand from the policy wording, and every payable is cross-checked by an independent calculator
(`evals/spec_reference.py`), which shares no code with `app/rules.py`.

### What the hard set caught

| Claim | Probe | Original behaviour | Policy wording | Fix |
|---|---|---|---|---|
| CLM-2002, 2003, 2006 | Car a few days past a depreciation step (6 months + 1 day, 1 year + 10 days, 5 years + 3 days) | Age counted in whole months, so the lower rate was applied and the claim overpaid by Rs.500 | DEP-1: "exceeding 6 months but not exceeding 1 year: 5%" | Compare dates against registration date + N months |
| CLM-2037 | Garage estimate exactly 140% of the surveyor's figure | `14350 > 1.4 * 10250` is true in floating point (14349.999…), so a false fraud signal sent the claim to review | Signal is for estimates *above* 140% | Integer arithmetic for every money threshold (also OD-3's 75% total-loss boundary) |
| CLM-2032 | Reported 8 days after the accident | 15 fraud points, below the review threshold, so it was auto-approved | COND-1: late intimation "is reviewed by a claims officer" | `review_flags()` routes it to an adjuster |
| CLM-2029, 2030 | Theft of wheels, or a pedestrian injured, with no police FIR | Auto-approved | COND-4: an FIR is required for theft and third-party injury | Extraction now returns `loss_cause` and `third_party_injury`, and a missing FIR routes to an adjuster |
| CLM-2033 | Reporting date earlier than the accident date | Auto-approved | Contradictory dates are a data problem | Routed to an adjuster |
| CLM-2040 | Licence validity missing on the form | `date.fromisoformat('')` raised, so the claim FAILED | A human must check the licence | Tolerant parsing, with missing fields routed to an adjuster |

Defence in depth: EXC-4 (breath alcohol above 30 mg/100 ml) is now also enforced in code from the
FIR reading. It no longer depends only on the LLM coverage judgment.

## Architecture

```mermaid
flowchart LR
    A[Claim PDFs<br/>form, survey, FIR] --> B[intake<br/>LLM, one call per document]
    B --> C[policy_check<br/>Python: validity, licence,<br/>EXC-4 reading, review flags]
    C -->|policy OK| D[coverage_check<br/>clause retrieval + LLM,<br/>citations validated]
    D --> E[assess_amount<br/>Python: DEP-1, DED-1,<br/>OD-3, IDV cap]
    C -->|policy issue| F
    E --> F[fraud_check<br/>LLM consistency + Python score]
    F --> G{route_claim<br/>Python}
    G -->|small, clean| H[finalize<br/>LLM letter]
    G -->|review flag, amount,<br/>fraud 25-49, reject| I[human_review<br/>adjuster]
    G -->|fraud >= 50| J[human_review<br/>SIU]
    I --> H
    J --> H
```

The LLM reads documents and makes judgments. Python decides every number and every route, so
the same facts always give the same payout and every rupee can be explained. LangGraph's
`interrupt()` and SQLite checkpoints let a claim wait days for an adjuster and survive restarts.

| Evaluation layer | What it isolates | Needs an API key |
|---|---|---|
| `tests/test_rules.py` | DEP-1 boundaries, time parsing, thresholds, review flags | No (CI) |
| `evals/offline_eval.py` | Rules with perfect LLM outputs; before vs after; fault injection | No (CI) |
| `tests/test_graph_offline.py` | Real LangGraph run with a fake LLM, including pause and resume | No (CI) |
| `evals/run_evals.py` | Full pipeline with the real LLM on 20 or 41 claims | Yes |

## Run it

Needs Python 3.11+.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt pytest

# No API key needed
python -m pytest -q                         # 70 tests
python -m evals.offline_eval --compare      # the results table above
python -m scripts.generate_data             # DB + 20 sample claim PDFs
python -m scripts.generate_hard_set         # + 41 hard claim PDFs

# Full LLM pipeline (OpenAI key in .env)
cp .env.example .env                        # add OPENAI_API_KEY
python -m evals.run_evals --set hard --limit 5    # smoke run
python -m evals.run_evals --set hard              # all 41
python -m evals.run_evals                         # the 20 sample claims
python -m scripts.process_claim CLM-2029          # watch one claim step by step
```

API and portal: `uvicorn app.api:app --port 8000` and `streamlit run ui/portal.py`, or
`docker compose up --build`. `deploy/` has Terraform for AWS ECS Fargate, which I have not re-run
for this version.

## Project structure

```
app/            graph.py (LangGraph), rules.py (deterministic, v2), intake.py, judgments.py,
                policy_rag.py, llm.py, schemas.py, db.py, service.py, api.py, config.py
evals/          hard_cases.py        41 edge cases with hand labels and LLM oracles
                spec_reference.py    independent payable calculator (no app.rules import)
                offline_eval.py      rules-only eval, before/after, fault injection
                baseline/rules_v1.py original rules, kept so the comparison is reproducible
                run_evals.py         full LLM eval, --set sample|hard
scripts/        generate_data.py, generate_hard_set.py, process_claim.py, review_claim.py
tests/          unit, hard-set and offline end-to-end graph tests
ui/portal.py    Streamlit portal: claimant, adjuster, SIU, dashboard
deploy/         Docker image + Terraform (ECS Fargate)
data/           policy_wording.md (fictional policy), eval_labels.csv
```

## Design decisions

- **Separate rules errors from LLM errors.** End-to-end evals mix extraction mistakes with logic
  mistakes. The oracle harness gives the rules perfect inputs, so a failure points at one file.
- **Labels must not come from the code under test.** Payables are hand-labelled and checked by an
  independent calculator. Otherwise a bug and its label agree, and the eval passes.
- **Probe boundaries, not typical cases.** Every hard case sits on a threshold or condition in the
  policy wording: an age step, 75% of IDV, Rs.50,000, 7 days, 30 mg/100 ml, or 140%.
- **Never auto-reject, and never auto-approve on missing data.** Anything uncertain goes to a human.

## Limitations and next steps

- The full LLM run on the hard set is not recorded here yet (`python -m evals.run_evals --set hard`).
  The numbers to watch are extraction accuracy for `loss_cause` and `third_party_injury`, and
  whether coverage handles the 30 mg vs 31 mg and Nepal cases.
- Coverage retrieves the top 6 of 19 clauses. With a policy this short, passing every exclusion
  clause would remove the risk that the right clause is never retrieved. That is worth an A/B test
  on the hard set.
- Fraud points are hand-set. With labelled history they should be fitted and calibrated.
- All policies, people, garages and documents are fictional.

## Credits

The base agent (LangGraph pipeline, extraction, coverage RAG, API, portal, deployment and the
20 sample claims) is adapted from a reference implementation by Shivank Agrawal. Original file
headers keep that credit. The hard evaluation set, the independent payable calculator, the offline
and fault-injection harness, the rules v2 fixes, the review-flag routing, the new extraction fields,
the tests and CI are by Yugandhar Dhande.
