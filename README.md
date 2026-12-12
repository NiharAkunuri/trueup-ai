# Bolna CFO Agent - starter kit (Lessons 1-3)

Three small modules and three lesson scripts. Do them in order.

| File | What it teaches |
|---|---|
| `tally.py` + `lesson1_tally.py` | Read ledgers/vouchers from Tally, build and post a credit note |
| `bolna.py` + `lesson2_bolna.py` | Start a Bolna call, wait for it, read the transcript |
| `memory.py` + `lesson3_memory.py` | Cases, event log and counterparty memory in SQLite |
| `mock_tally.py` | Fake Tally so you can practise before Tally is set up |

## One-time setup on Windows

1. Install Python 3.11+ from python.org. **Tick "Add python.exe to PATH".**
2. Copy this folder to the laptop, open PowerShell inside it, then:
   ```
   py -m venv .venv
   .venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   copy .env.example .env
   ```
   (If PowerShell blocks the activate script: `Set-ExecutionPolicy -Scope Process Bypass`.)
3. Edit `.env` with Notepad: company names, Bolna key/agent id, tester phone numbers.

## Practise without Tally (2 minutes)

Terminal 1: `python mock_tally.py 9100`
Terminal 2: `python lesson1_tally.py --port 9100 --credit-note`

## Connect to real Tally

1. Open TallyPrime and load the company. Create a THROWAWAY company first for write tests.
2. Switch on the HTTP server: F1 (Help) > Settings > Advanced Configuration (the menu wording differs slightly by version; look for the HTTP/connectivity server option). Default port 9000.
3. Check in a browser: http://localhost:9000 should say TallyPrime Server is Running.
4. `python lesson1_tally.py --raw` and READ the XML. If a tag name differs from what `tally.py` expects, fix the spots marked `ADJUST`.
5. Before `--post`, make sure the ledgers named in the voucher exist in that company (Sales Returns, GST ledger, the party) and that the voucher type "Credit Note" is available.

## Safety rails built in

- Tally writes are a **dry run unless `confirm=True`** (that becomes the Approve button later).
- Bolna calls are a **dry run unless `--live`**, and only numbers in `ALLOWED_NUMBERS` can ever be dialled.
- Voucher totals are checked in Python: unbalanced entries never reach Tally.
- Use made-up companies and amounts only.

## Known unknowns (tested only against the mock)

The mock verifies the Python plumbing, not Tally's real replies. Verify on real TallyPrime: collection field names in `FETCH`, the sign of balances, credit note entry rules, and the import reply tags. Educational mode only accepts voucher dates on the 1st, 2nd and last day of the month, so enter demo data while your trial is active.
