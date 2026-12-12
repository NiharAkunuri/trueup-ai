# TrueUp AI — Gemini port setup & run guide

Porting the CFO Pulse / `bolna_cfo_agent` build to **Google Gemini** for the Build-with-Gemini
hackathon (PS 02). Prototype due **Sun 13 Dec**.

The spine you already had — Tally read/write, the `Dr == Cr` safety gate, the SQLite store, the
multilingual "Asha" script — is unchanged. The port swaps the **voice layer** from Bolna to
**Gemini Live**, and the **post-call extraction** to **Gemini**.

---

## 1. One-time Google Cloud setup (uses the $100 credits)

1. Redeem the credits (link is in the hackathon email; single-use — don't share it).
2. Create or pick a project, then from a terminal:
   ```bash
   gcloud config set project YOUR_PROJECT_ID
   gcloud services enable aiplatform.googleapis.com
   gcloud auth application-default login
   ```
3. Copy `.env.example` → `.env` and fill:
   - `GOOGLE_CLOUD_PROJECT=YOUR_PROJECT_ID`
   - `GOOGLE_CLOUD_LOCATION=us-central1` (or a region where the Live model is available)
   - Confirm `GEMINI_LIVE_MODEL` / `GEMINI_TEXT_MODEL` against Vertex Model Garden.

`.env` is git-ignored — keys never get committed.

## 2. Python env

```bash
cd ~/Documents/bolna_cfo_agent
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```
> If a dependency has no wheel for your Python version, use Python 3.11–3.12 for the venv.

## 3. Tally over Tailscale (do this first — biggest unknown)

On the **Windows** laptop: open TallyPrime, load a **throwaway** company, enable the HTTP server
(default port 9000). Confirm `http://localhost:9000` says the server is running.

On the **Mac**, set `.env`:
```
TALLY_HOST=<the Windows machine's Tailscale IP, e.g. 100.x.y.z>
TALLY_PORT=9000
SELLER_COMPANY=<exact throwaway company name>
```
Then verify the Mac can read Tally across the tailnet:
```bash
source .venv/bin/activate
python sweep_report.py --from 2026-04-01 --to 2026-10-24    # should print the A/R + suspense report
python view_tally.py                                        # quick ledger dump
```
Seed the throwaway company from `Tally_AR_Reconciliation_194Q_with_Tally_Setup.xlsx` so the Kaveri
₹2,36,000 / ₹1,00,000-suspense / 194Q scenario is present.

No Tally yet? Everything except the live write still works against mock data:
```bash
python sweep_report.py --demo
```

## 4. Run the Gemini Live voice demo

```bash
source .venv/bin/activate
uvicorn gemini_live:app --reload --port 8000
# open http://localhost:8000
```
- Pick a playbook → **Load demo case** → **Start call**.
- Speak as the counterparty (English / Hindi / Hinglish / Kannada — Gemini switches languages live).
- End the call → **Extract dispute terms** turns the transcript into the structured 19-field JSON.

Quick extraction smoke test (no mic, needs GCP auth):
```bash
python extract.py --demo          # AR sample
python extract.py --gst --demo    # GST sample
```

---

## 5. What's done in this port

- `config.py` / `.env.example` — Gemini (Vertex) + GST settings; Tally host pointed at Tailscale.
- `prompts.py` — the "Asha" persona ported to a Gemini system instruction, **AR + GSTR-2B** variants.
- `extract.py` — Gemini structured extraction (transcript → dispute terms), AR + GST schemas.
- `gemini_live.py` + `static/call.html` — browser ↔ Gemini Live audio bridge with live transcript.
- `requirements.txt`, `.gitignore` (protects `.env`), git initialised, baseline committed.

## 6. What's left (next, to hit the demo)

1. **Wire the store + approvals** (`store.py` already has the schema): on call end, write the call +
   extraction, then create an `approvals` row holding the **proposed balanced voucher**
   (`tally.voucher_xml(...)`). The dashboard **Approve** button calls `tally.post_import(confirm=True)`
   → writes to Tally → reads it back. This is the "read-write **safety gate**" the judge named.
2. **GSTR-2B detector** in `sweep_report.py`: diff purchase invoices against a (seeded) GSTR-2B list
   → `playbook="gstr2b"` cases → GST voice variant → confirm filing date OR record a payout hold.
3. **Streamlit dashboard** (`app.py`) over `cfo_pulse.db`: Overview / Investigations / Approvals /
   Calls / Audit, with a button to launch the live call for a case.
4. **Rehearse** the Kaveri end-to-end scenario and record the demo video.

## 7. Separate, and highest-scoring: the deck

The idea scored a **zero only because the official template wasn't used**. Reformat the TrueUp deck
into `…/Google Hackathon/[PUB] Built With Gemini | Idea Submission Template.pptx` (on the external
drive). That's independent of the code and is the single biggest scoring fix.
