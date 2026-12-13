# TrueUp AI tests

All unit tests run offline against a scratch DB (`/tmp/trueup_test.db`), `DATA_SOURCE=demo`,
`TALLY_WRITE_MODE=mock` (set in `tests/_env.py` before `config` is imported). Nothing touches a real Tally.
pytest is not installed; these are stdlib `unittest`.

From the repo root:

    .venv/bin/python -m unittest discover tests -v          # all offline tests
    .venv/bin/python -m unittest tests.test_dates -v         # one module

| File | What it covers |
|---|---|
| `test_dates.py` | Educational Tally date rule (1st/2nd); 2026-12-12 -> 2026-12-02 |
| `test_vouchers.py` | `pipeline.build_ar_voucher` (4 legs, Dr == Cr == 104920, Agst Ref "1", date 2026-12-02); unbalanced voucher raises `TallyError` |
| `test_tools.py` | `agent_tools.dispatch` full Kaveri script, supersede, GST tools, robustness to bad args (needs `agent_tools.py` + `case_service.py`; skipped if missing) |
| `live_script_test.py` | MANUAL, costs cents: real Vertex Gemini Live conversation driven by text turns |

## Live script (manual)

    .venv/bin/python tests/live_script_test.py [--model MODEL] [--turn-timeout 60]

Needs `GOOGLE_CLOUD_PROJECT` in `.env` and `gcloud auth application-default login`. Prints the transcript,
tool order, per-tool ms and time-to-first-audio per turn, then a PASS/FAIL summary table. It uses the scratch DB
and mock Tally mode, so it never writes to Tally. Exit code is 1 if any check failed.
