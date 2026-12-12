# TrueUp AI — Google Cloud + TallyPrime + Tailscale setup

Do the parts in order. Part 1 and Part 3-Mac steps run on the **Mac**; Part 2 and the Windows steps of
Part 3 run on the **Windows laptop**. Every command is copy-paste.

```
Mac (this app, Gemini via Vertex AI)  ──Tailscale 100.x.y.z:9000──▶  Windows laptop (TallyPrime HTTP server)
```

> Never paste the GCP coupon code, API keys or `.env` contents into chat, git, or screenshots.

---

## Part 1 — Google Cloud (Vertex AI / Gemini) funded by the $100 credits

### 1.1 Redeem the credits
1. Find the credit email in your Gmail and copy the code from it.
2. Open <https://console.cloud.google.com/billing/redeem> (signed in as the Google account you want to own the project), paste the code, and redeem.
3. The code is **single-use and personal** — don't share it or post it anywhere.
4. Confirm: <https://console.cloud.google.com/billing> → your billing account → **Credits** shows the $100 balance and an expiry date.

### 1.2 Create/select a project and attach the billing account
1. <https://console.cloud.google.com/projectcreate> → name it e.g. `trueup-ai` → **Create**. Note the **Project ID** (e.g. `trueup-ai-123456`) — it's not always the same as the name.
2. <https://console.cloud.google.com/billing/linkedaccount> → pick your project → **Change billing** → choose the billing account that holds the credits. (Vertex AI calls fail with "billing not enabled" without this.)

### 1.3 Install and initialise the gcloud CLI (Mac)
```bash
brew install --cask gcloud-cli
```
(If brew says the cask doesn't exist, use the older name: `brew install --cask google-cloud-sdk`.) Then open a **new** terminal tab and run:
```bash
gcloud init
```
Sign in in the browser, and when asked, pick your project. Then set things explicitly (replace `YOUR_PROJECT_ID`):
```bash
gcloud config set project YOUR_PROJECT_ID
gcloud services enable aiplatform.googleapis.com
gcloud auth application-default login
gcloud auth application-default set-quota-project YOUR_PROJECT_ID
```
- `gcloud auth application-default login` creates **Application Default Credentials (ADC)** — a credential file stored under `~/.config/gcloud/` that the `google-genai` SDK finds automatically. **No API key or service-account JSON file is needed**, and nothing goes in the repo.
- Check billing is attached: `gcloud billing projects describe YOUR_PROJECT_ID` → should print `billingEnabled: true`.

### 1.4 Fill `.env`
Your existing `.env` is the old Bolna-era one (it has no Gemini lines), so back it up and start from the new template:
```bash
cd ~/Documents/bolna_cfo_agent
cp .env .env.bak-bolna
cp .env.example .env
open -e .env
```
Set these (leave the rest as is). Don't leave duplicate keys — the loader keeps the **first** occurrence:
```
GOOGLE_GENAI_USE_VERTEXAI=true
GOOGLE_CLOUD_PROJECT=YOUR_PROJECT_ID
GOOGLE_CLOUD_LOCATION=us-central1
GEMINI_LIVE_MODEL=gemini-live-2.5-flash
GEMINI_TEXT_MODEL=gemini-2.5-flash
GEMINI_VOICE=Aoede
```
(The Tally lines are done in Part 3. Bolna keys are optional — copy from `.env.bak-bolna` only if you want phone mode.)

**Gotcha:** variables already exported in your shell win over `.env`. If something looks ignored, run `env | grep -E 'GOOGLE|TALLY'` and `unset` stale ones.

**Verify the model ids exist** in the region: open <https://console.cloud.google.com/vertex-ai/model-garden> (make sure the project and region `us-central1` are selected), search "Gemini", and confirm:
- `gemini-2.5-flash` (text/extraction) is available;
- the **Live** model id. Live/native-audio ids change between releases. If `gemini-live-2.5-flash` isn't listed or fails in 1.5 below, look for the current "Live API" / "native audio" Gemini model on the Model Garden page (e.g. a `…-native-audio` variant) and put that exact id in `GEMINI_LIVE_MODEL`.

### 1.5 Verify auth + project + model
```bash
cd ~/Documents/bolna_cfo_agent
source .venv/bin/activate
python -c "import config; from google import genai; c = genai.Client(); print(c.models.generate_content(model=config.GEMINI_TEXT_MODEL, contents='Reply with the single word: OK').text)"
```
Expected: `OK`. Then the app's own extraction smoke test:
```bash
python extract.py --demo
python extract.py --gst --demo
```
Expected: structured JSON of dispute terms for each. (This doesn't need Tally.)

> The venv is Python 3.14. If `pip install -r requirements.txt` ever fails with a missing wheel, recreate it with 3.11/3.12: `rm -rf .venv && python3.12 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt`.

---

## Part 2 — TallyPrime HTTP server (Windows laptop)

### 2.1 Create and load a THROWAWAY company
Writes from the app will land in whatever company is loaded, so never use real books.
1. Open TallyPrime → **Create Company** (Alt+K → Create, or from the Gateway of Tally start screen).
2. Name it something obvious, e.g. `TrueUp Demo Co`. Note the name **exactly** (spaces, capitals, punctuation) — you'll put it in `.env`.
3. Set the financial year to cover your test dates (the repo's report defaults to 2026-04-01 → 2026-10-24, so use FY starting 1-Apr-2026), and accept.
4. Leave the company **loaded and open** (it must be visible in Gateway of Tally). The HTTP server serves the currently loaded company.
5. Optional but recommended: seed it from `Tally_AR_Reconciliation_194Q_with_Tally_Setup.xlsx` in the repo (Kaveri ₹2,36,000 / ₹1,00,000 suspense / 194Q scenario).

### 2.2 Enable the HTTP/XML server (default port 9000)
Wording differs slightly by version:
- **TallyPrime 3.x/4.x:** `F1 (Help)` → **Settings** → **Connectivity** → **Client/Server configuration**.
- **TallyPrime 1.x/2.x:** `F12 (Configure)` → **Advanced Configuration**.

Set:
- **TallyPrime acts as:** `Both` (or `Server`)
- **Port:** `9000`
- **Enable ODBC / Allow remote access** type options: leave defaults unless your version has a specific "Allow connections from other computers" style toggle — if it does, turn it on.

Accept/save. If you changed the port, update `TALLY_PORT` later.

### 2.3 Verify locally (on the Windows laptop)
Open a browser on the Windows laptop and go to:
```
http://localhost:9000
```
You should see **"TallyPrime Server is Running"**. In PowerShell you can also confirm what it's listening on:
```powershell
netstat -an | findstr :9000
```
`0.0.0.0:9000  LISTENING` = reachable from other machines (good). `127.0.0.1:9000` only = localhost-only (see Troubleshooting).

### 2.4 Educational-mode date restriction
If TallyPrime is the free **Educational Mode** (trial), vouchers can only be dated on the **1st, 2nd or last day of the month**. Reads work for any date, but test writes dated e.g. 15-Oct will be rejected. For writes, date vouchers on those days (e.g. 2026-10-01, 2026-10-02, 2026-10-31) — or use a licensed/Silver/Gold copy.

---

## Part 3 — Tailscale link (Windows ⇄ Mac)

### 3.1 Install on both machines, same tailnet
1. **Windows:** install from <https://tailscale.com/download/windows>, run it, and sign in.
2. **Mac:** install from <https://tailscale.com/download/mac> (or `brew install --cask tailscale`), open it, and sign in.
3. Sign in with the **same account/identity** on both so they join the same tailnet. Verify at <https://login.tailscale.com/admin/machines> — both machines listed and **Connected**.

### 3.2 Get the Windows machine's tailnet IP (PowerShell on Windows)
```powershell
tailscale ip -4
```
→ prints a `100.x.y.z` address. Write it down.

### 3.3 Allow inbound TCP 9000 from the tailnet (Windows Firewall)
Open **PowerShell as Administrator** (Start → type "PowerShell" → right-click → Run as administrator):
```powershell
New-NetFirewallRule -DisplayName "TallyPrime 9000 (Tailscale)" -Direction Inbound -Protocol TCP -LocalPort 9000 -RemoteAddress 100.64.0.0/10 -Action Allow -Profile Any
```
- `100.64.0.0/10` is Tailscale's address range, so the port stays closed to your normal LAN/internet.
- `-Profile Any` matters: Windows often files the Tailscale adapter under **Public**, where inbound rules for Private-only profiles don't apply.
- GUI alternative: Windows Defender Firewall with Advanced Security → Inbound Rules → New Rule → Port → TCP 9000 → Allow → all profiles → name it.
- Also, the first time Tally starts a server Windows may pop up "Allow TallyPrime through firewall?" — allow it.
- Confirm Tally listens on all interfaces: the `netstat` output in 2.3 should show `0.0.0.0:9000`.

### 3.4 Verify from the Mac
```bash
tailscale status 2>/dev/null || /Applications/Tailscale.app/Contents/MacOS/Tailscale status
curl -m 5 http://100.x.y.z:9000
```
(Replace `100.x.y.z`.) Expected: text including **"TallyPrime Server is Running"**. If `tailscale` isn't on your PATH, the long path above works.

Also confirm the exact company name Tally exposes:
```bash
curl -s -m 10 -X POST http://100.x.y.z:9000 -H "Content-Type: text/xml" -d '<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE><ID>List of Companies</ID></HEADER><BODY><DESC><STATICVARIABLES><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT></STATICVARIABLES></DESC></BODY></ENVELOPE>'
```
Your throwaway company's name should appear in the XML — copy it character-for-character.

### 3.5 Point the app at Tally (Mac)
```bash
cd ~/Documents/bolna_cfo_agent
open -e .env
```
Set (no quotes, no spaces around `=`):
```
TALLY_HOST=100.x.y.z
TALLY_PORT=9000
SELLER_COMPANY=TrueUp Demo Co
```
(`SELLER_COMPANY` must be the exact company name from 3.4.)

### 3.6 Read Tally from the app
```bash
source .venv/bin/activate
python sweep_report.py --from 2026-04-01 --to 2026-10-24
```
Expected: the A/R + bank-suspense report built from live Tally data. (An empty company will print an empty report — seed it per 2.1 step 5 to see rows. `python sweep_report.py --demo` shows what a full report looks like offline.) Optional ledger dump: `python view_tally.py`.

---

## Part 4 — Final end-to-end check

From the Mac, in `~/Documents/bolna_cfo_agent`:
```bash
cd ~/Documents/bolna_cfo_agent
source .venv/bin/activate
```
```bash
python sweep_report.py
```
```bash
python extract.py --demo
```
```bash
uvicorn gemini_live:app --port 8000
```
Open <http://localhost:8000> in Chrome (allow microphone). Pick a playbook → **Load demo case** → **Start call**, speak, end the call → **Extract dispute terms**. Ctrl+C in the terminal stops the server.

Checklist: ☐ Gemini text call prints OK ☐ `extract.py --demo` returns JSON ☐ `curl` to the Tailscale IP says server running ☐ `sweep_report.py` prints A/R + suspense from Tally ☐ call page loads and Gemini Live answers.

---

## Troubleshooting

| Symptom | Likely cause → fix |
|---|---|
| `DefaultCredentialsError` / "Your default credentials were not found" | Run `gcloud auth application-default login` again (it's separate from `gcloud auth login`). |
| `403 PERMISSION_DENIED` / "Vertex AI API has not been used" | `gcloud services enable aiplatform.googleapis.com`, wait ~1 min. Confirm `GOOGLE_CLOUD_PROJECT` is the Project **ID**, not the name. |
| "billing account … not enabled" / `FAILED_PRECONDITION` | Project isn't linked to the billing account holding the credits (step 1.2). Check `gcloud billing projects describe YOUR_PROJECT_ID`. |
| Quota-project / "user project" warnings | `gcloud auth application-default set-quota-project YOUR_PROJECT_ID`. |
| `404 NOT_FOUND … publisher model … not found` | Model id wrong, or not available in that region. Re-check Model Garden; try `GOOGLE_CLOUD_LOCATION=us-central1`; for Live, use the exact current Live/native-audio id. Restart the process after editing `.env`. |
| Env changes ignored | Stale `export` in your shell overrides `.env`; `unset` it, or open a fresh terminal. Duplicate keys in `.env` — first one wins. |
| `curl` to 100.x.y.z: **Connection refused** | Tally server not enabled/Company not loaded (redo 2.2–2.3), or Tally bound to localhost only (`netstat` shows `127.0.0.1:9000`) — in Tally set *acts as: Both/Server*, restart Tally. |
| `curl` **times out** | Firewall (redo 3.3, with `-Profile Any`), or Tailscale not connected on one side. Check `tailscale status` on both, then `tailscale ping 100.x.y.z` from the Mac. Make sure the Windows laptop isn't asleep. |
| Works on `localhost:9000` on Windows, not from Mac | Same as above — it's almost always the firewall rule or localhost-only binding. |
| Mac can't find `tailscale` command | Use `/Applications/Tailscale.app/Contents/MacOS/Tailscale`, or just check the menu-bar app shows Connected. |
| Report empty / "company not found" | `SELLER_COMPANY` doesn't match exactly, wrong company loaded in Tally, or date range outside the FY. |
| Tally write rejected on a date | Educational Mode: use 1st, 2nd or last day of the month (2.4). |
| Port 8000 already in use | `uvicorn gemini_live:app --port 8001` and open `:8001`. |
| Mic doesn't work on the call page | Use `http://localhost:8000` (not an IP) in Chrome and allow mic access. |
