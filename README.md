# TrueUp AI — voice-native AR & GST reconciliation agent (Gemini)

Built for **Build with Google Gemini** (PS 02: Voice-Driven Agentic Workflow Automation).

Asha, a multilingual voice agent on the **Gemini Live API (Vertex AI)**, phones a counterparty about an
unmatched payment or a missing GSTR-2B invoice. **During the call she uses tools**: she looks up the invoice,
checks the suspense payment, records what was agreed (and any correction), reads it back, and proposes **one balanced
Tally voucher**. TallyPrime is written **only after a human clicks Approve**.

```
TallyPrime (Windows) ──Tailscale──▶ tally.py ─▶ sweep_report.py ─▶ case + call brief ─▶ gemini_live.py ⇄ Gemini Live
                                                                                          │  ▲ tool calls / results
                                                                                          ▼  │
                                                                                     agent_tools.py ─▶ SQLite (case, call, steps, approvals)
                                                                                                           │ pending voucher (Dr = Cr)
     TallyPrime ◀─ tally.py ◀─ Approve (app.py) ◀──────────────────────────────────────────────────────────┘
```
Open `ARCHITECTURE.html` for the animated walkthrough. For non-accountants, read `docs/guide.pdf` (two pages).

## Quickstart (demo in 5 minutes)

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env                      # fill GOOGLE_CLOUD_PROJECT etc.
gcloud auth application-default login     # Vertex AI auth, no key file

.venv/bin/uvicorn gemini_live:app --port 8000     # terminal 1 -> call page  http://localhost:8000
.venv/bin/streamlit run app.py                    # terminal 2 -> dashboard   http://localhost:8501
```
Use headphones. Run the call, then open the dashboard's **Approvals** tab and click **Approve**.
No Tally handy? Set `DATA_SOURCE=demo` and `TALLY_WRITE_MODE=mock` and everything runs offline except Gemini.

### Environment flags

Set in `.env` (read by `config.py`). Defaults shown.

| Flag | Default | Meaning |
|---|---|---|
| `LIVE_TOOLS_ENABLED` | `1` | `1` = Asha can call tools during the call. `0` = plain voice call, extraction after the call only |
| `DEMO_TODAY` | `2026-12-12` | "Today" for ageing and due dates, so the demo is repeatable. Empty = real date |
| `TALLY_EDU_DATES` | `1` | `1` = obey the Educational-Tally date rule (below) when dating vouchers. Set `0` for licensed Tally |
| `DATA_SOURCE` | `auto` | `auto` = try Tally read-only, fall back to built-in demo data; `tally` = Tally only; `demo` = built-in data only |
| `TALLY_WRITE_MODE` | `live` | `live` = Approve writes to Tally; `mock` = Approve returns success **without touching Tally** (for rehearsal) |
| `GEMINI_LIVE_MODEL` | `gemini-live-2.5-flash-native-audio` | Voice model for the call (regional, e.g. `us-central1`). Confirm the id in Vertex Model Garden |
| `GEMINI_TEXT_LOCATION` | `global` | Vertex location for the text/extraction model (`GEMINI_TEXT_MODEL`), which is served from the global endpoint |

Others: `GOOGLE_CLOUD_PROJECT`, `GOOGLE_CLOUD_LOCATION` (Live region), `GEMINI_VOICE`, `TALLY_HOST`/`TALLY_PORT`,
`SELLER_COMPANY` (must equal the Tally company name exactly), `DB_PATH`, `TALLY_TIMEOUT_S`, `GSTR2B_FILE`, `DASHBOARD_URL`.

### Educational TallyPrime date rule

Educational TallyPrime only accepts voucher dates on the **1st or 2nd of a month**. With `TALLY_EDU_DATES=1`,
`tally_dates.voucher_date()` picks the latest allowed day on or before "today", so **12 Dec 2026 becomes 2 Dec 2026**.
All seeded demo vouchers use allowed dates too (see `demo_scenario.py`).

### Seed the throwaway Tally company

Create a **new** company named exactly `Peenya Precision Parts Pvt Ltd` (FY from 1-Apr-2026, Karnataka, bill-wise ON), then:

```bash
.venv/bin/python seed_tally.py                        # dry run: shows the plan, sends nothing
.venv/bin/python seed_tally.py --post                 # creates 13 ledgers + 7 vouchers (asks you to type SEED)
.venv/bin/python verify_tally.py --expect pre         # Kaveri Dr 2,36,000 / Bank Suspense Cr 1,25,000
# ... run the call, click Approve in the dashboard ...
.venv/bin/python verify_tally.py --expect post        # Kaveri Dr 1,31,080 / Bank Suspense Cr 25,000
```

## In-call tools (what Asha can do mid-conversation)

Defined in `agent_tools.py`; each call is timed and logged, and shown live on the call page.

| Tool | What it does |
|---|---|
| `lookup_invoice` | Invoice party, dates, days overdue, GST, total, outstanding |
| `check_suspense_payment` | Finds the unmatched bank receipt that fits the amount / payer name |
| `record_dispute_terms` | Saves paid amount, TDS, other deductions, promise date. **Idempotent: a correction overwrites** earlier terms. Warns if TDS is not 0.1% under 194Q. Returns the spoken read-back text |
| `propose_settlement_voucher` | Only with `customer_confirmed=true` and the latest `terms_version`. Queues ONE balanced voucher as **pending human approval**. Never touches Tally |
| `schedule_followup` | Sets the promised payment date and checks it equals the remaining balance |
| `request_human_review` | Exception path: bank-account changes, disputes, unrecognised payments. Asha tells the caller a human will follow up |
| `get_approval_status` | Whether the human has approved and whether Tally was written |
| `lookup_gstr2b_gap` | (GST call) supplier invoice missing from GSTR-2B, tax credit at risk, days to filing cut-off |
| `record_gst_commitment` | (GST call) supplier's filing promise; flags a human if no promise or after the cut-off |

## Safety gates

1. **Spoken read-back** before any voucher is queued; the customer must say yes.
2. **Human approval**: the dashboard's Approve button is the only code path that writes to Tally (`confirm=True`).
3. **Balanced entries**: all money is computed with `Decimal`; `tally.py` refuses a voucher where Dr is not equal to Cr.
4. **Bank-detail changes** are never accepted on a call: `request_human_review` queues it for the finance team.
5. **Read-back from Tally** after a live write, to confirm the books show the entry.
6. **Append-only audit trail**: every tool step, latency and state change is logged; the database refuses edits and deletes.
7. `TALLY_WRITE_MODE=mock` and the dry-run default of `tally.py` keep rehearsals away from Tally. Use a throwaway company.

## Files

| File | Role |
|---|---|
| `tally.py` | Tally HTTP-XML client: reads ledgers/vouchers, builds vouchers, **refuses Dr ≠ Cr**, writes are a dry run unless `confirm=True` |
| `tally_dates.py`, `demo_scenario.py` | Educational date rule; single source of truth for the demo numbers |
| `seed_tally.py`, `verify_tally.py` | Seed the throwaway company; read-only check of the expected closing balances |
| `sweep_report.py` | Detectors: A/R ageing, bank-suspense matching, GSTR-2B input-tax-credit gaps |
| `investigate.py`, `prompts.py` | Call brief per case and Asha's system instruction (AR and GST playbooks) |
| `gemini_live.py`, `static/call.html` | Live voice call: browser mic/speaker ⇄ Gemini Live, tool calling, live transcript and action cards |
| `agent_tools.py` | The in-call tools above (declarations + dispatcher) |
| `extract.py` | Transcript → structured JSON with Gemini (post-call fallback) |
| `pipeline.py`, `store.py` | Case → voucher proposal → approval → Tally write + read-back; SQLite with an append-only audit trail |
| `app.py` | Streamlit dashboard: Overview, Cases, Approvals, Calls, Audit |
| `mock_tally.py` | Fake Tally for practising without TallyPrime |
| `data/gstr2b_demo.json` | Seeded stand-in for the GSTN GSTR-2B download |

Other docs: `docs/guide.pdf` (team leader guide, rebuild with `bash docs/build_pdfs.sh`), `docs/CONTRACTS.md`,
`ARCHITECTURE.html`, `GCP_TALLY_TAILSCALE_SETUP.md` (Google Cloud, TallyPrime and Tailscale walkthrough).

## Build journey

It started as an idea: a voice agent that chases unmatched payments and GST gaps so an accountant does not have to. We
first prototyped it on **Bolna** (a hosted voice-calling platform), then **ported the call to the Gemini Live API on
Vertex AI** for native multilingual audio (Hindi, Kannada, English, Hinglish) and interruption handling. The last step was
**in-call tool calling**: Asha now looks things up, records corrections, reads the deal back for confirmation, and queues
one balanced voucher for human approval, with every step logged. Still planned: counterparty memory fed back into the prompt.

## Tests

```bash
.venv/bin/python -m unittest discover tests -v    # offline: scratch DB, mock Tally
```
See `tests/README.md`; `tests/live_script_test.py` is a manual, low-cost real Gemini Live check.
