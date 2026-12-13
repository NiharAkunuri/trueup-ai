# TrueUp AI sprint — shared contracts (law for every implementer)

Foundation files already created by the lead (do NOT edit): `config.py` (new flags: LIVE_TOOLS_ENABLED, DB_PATH, DEMO_TODAY=2026-12-12, demo_today(), TALLY_EDU_DATES, DATA_SOURCE auto|tally|demo, TALLY_WRITE_MODE live|mock, TALLY_TIMEOUT_S, GSTR2B_FILE, DASHBOARD_URL), `tally_dates.py` (is_edu_allowed, latest_allowed_on_or_before, voucher_date -> 2026-12-02), `demo_scenario.py` (all demo numbers/dates/ledgers/purchases), `data/gstr2b_demo.json`.

## 1. case_service.py (owned by Stream C; Stream A calls it)
Every function opens its own `store.connect(config.DB_PATH)` (thread-safe; callers use `asyncio.to_thread`).
```python
def load_snapshot(playbook:str) -> dict
  # {"source":"tally"|"demo","as_of":"2026-12-12","handoff":{...sweep handoff...},
  #  "invoice":{...}, "suspense":[{utr,amount,date,narration,_confidence,_score,_why}], "gst":{...json file + computed gap}}
  # DATA_SOURCE=auto: try Tally read-only (TALLY_TIMEOUT_S) else sweep_report.demo_data(); cache per process 60s.
def start_demo_case(playbook:str) -> dict
  # {"case_id":int,"playbook":"ar"|"gstr2b","handoff":{},"variables":{...investigate.build_call_variables + "memory_notes":str},"source":str}
  # uses pipeline.open_case_from_handoff(as_of=demo_scenario.AS_OF); idempotent by fingerprint
def start_call(case_id:int, playbook:str, model:str) -> int     # store.request_call(status="in_progress", execution_id="live-<uuid>")
def log_step(case_id:int, call_id:int|None, kind:str, tool:str|None, args:dict|None, result:dict|None, latency_ms:int|None) -> int
  # store.add_agent_step; result_json={"result":..,"latency_ms":..,"call_id":..}
def get_case(case_id:int) -> dict
def save_dispute_terms(case_id:int, terms:dict) -> int        # overwrite facts.dispute_terms, append facts.dispute_terms_history, return version 1,2,...
def get_dispute_terms(case_id:int) -> tuple[dict|None,int]
def queue_voucher(case_id:int, terms:dict) -> tuple[int,dict] # pipeline.propose_voucher(..., supersede=True); returns (approval_id, payload)
def queue_review(case_id:int, reason_code:str, summary:str, urgency:str) -> int   # approval kind="review"; event actor "guardrail"
def get_approval(approval_id:int) -> dict|None
def set_followup(case_id:int, date:str, amount:float, channel:str, note:str) -> None  # wait_until=date, waiting_reason="counterparty"
def save_gst_commitment(case_id:int, data:dict) -> None
def remember(counterparty:str, key:str, value:str, case_id:int) -> None
def recall(counterparty:str) -> dict
def finish_call(call_id:int, transcript:str, extracted:dict|None, duration_s:int, status:str="completed") -> None
def call_actions(call_id:int) -> list[dict]
```
store.py additions (C): `add_agent_step(conn, investigation_id, kind, tool, args, result, cost_usd=0)->int`, `list_agent_steps(conn, investigation_id)->list[dict]`, `upsert_memory(conn, counterparty, key, value, source_investigation)`, `get_memory(conn, counterparty)->dict`.
pipeline.py changes (C): `build_ar_voucher(..., when=None)` defaults to `tally_dates.voucher_date().isoformat()`; `propose_voucher(conn, case_id, party, invoice_no, extraction, supersede=True)` marks older pending voucher approvals for the case `superseded`; `approve_and_post`: if `TALLY_WRITE_MODE=mock` return `{"ok":True,"mock":True,...}` WITHOUT touching Tally; when live and ok call `readback_after_post(payload) -> {"found":bool,"party_closing":float,"suspense_closing":float}` and store it in the result; add `ack_review(conn, approval_id, by)` -> status `resolved`.

## 2. agent_tools.py (owned by Stream A)
```python
@dataclass
class CallContext: case_id:int; call_id:int|None; playbook:str; snapshot:dict
def declarations(playbook:str) -> list[dict]   # [{"function_declarations":[...]}] Vertex Schema dicts, UPPERCASE types (OBJECT, STRING, NUMBER, INTEGER, BOOLEAN)
def dispatch(ctx:CallContext, name:str, args:dict) -> dict
  # -> {"response":dict, "ui":{"title":str,"summary":str,"severity":"info|success|warn|human"}, "events":[ws_event,...]}
  # NEVER raises; on error response={"ok":False,"error":str}. All money computed with Decimal in Python.
```
Every `response` includes `"ok"`.

| Tool | Params (* = required) | Response (beyond ok) |
|---|---|---|
| `lookup_invoice` | `invoice_no` | `invoice_no, party, invoice_date, due_date, days_overdue, taxable, gst, invoice_total, outstanding` |
| `check_suspense_payment` | `amount`, `payer_hint` | `matches:[{utr, amount, date, narration, confidence, why}], best` |
| `record_dispute_terms` | `paid_amount*`, `tds_amount*`, `other_deductions_amount*`, `tds_section`, `other_deductions_reason`, `payment_reference`, `payer_account_name`, `promise_to_pay_date`, `amount_promised`, `correction_note` | `version, terms, computed:{invoice_total, settled, balance_after}, warnings[], readback_text, changed_fields:{field:{from,to}}` |
| `propose_settlement_voucher` | `customer_confirmed*`(BOOLEAN), `terms_version*`(INTEGER) | `approval_id, voucher_number, date, lines:[{ledger, side, amount}], dr_total, cr_total, balance_after, status:"PENDING_HUMAN_APPROVAL", posted_to_tally:false, confirmation_text` |
| `schedule_followup` | `date*`, `amount*`, `channel`(call/whatsapp), `note` | `date, amount, matches_balance:bool` |
| `request_human_review` | `reason_code*`, `summary*`, `urgency` | `review_id, spoken_ack` |
| `get_approval_status` | `approval_id*` | `status, posted, tally_result_summary` |
| `lookup_gstr2b_gap` | `invoice_no` | `supplier, gstin, invoice_no, invoice_date, value, itc_at_risk, in_books, in_gstr2b:false, return_period, filing_cutoff, days_to_cutoff` |
| `record_gst_commitment` | `will_file*`, `filing_commitment_date`, `mismatch_reason`, `gstr1_filed` | `within_cutoff, needs_human, recommended_next` |

Enums: `reason_code`: bank_account_change, amount_dispute, unrecognised_payment, tds_certificate, gst_no_commitment, other. `urgency`: normal, high.
Rules: `record_dispute_terms` field names equal `extract.ARExtraction` names so `pipeline.build_ar_voucher` works unchanged; it is an idempotent overwrite (corrections replace earlier terms); warns if TDS != 0.1% of taxable under 194Q; warns if `amount_promised` != `balance_after`; when `payer_account_name` is seen calls `remember(party,"pays_via",...)`. `propose_settlement_voucher` refuses if `customer_confirmed` is false or `terms_version` is not the latest; NEVER touches Tally; emits a `readback` event. `request_human_review` emits a `human_review` event; its `spoken_ack`: "I can't change bank details on a call; our finance team will verify through your registered contact. Please don't pay to any new account until then." `record_gst_commitment` returns needs_human=True when will_file is false or the date is after the cutoff.
`readback_text` template: "Let me confirm: payment of Rs 1,00,000 from KAVERI Enterprises-HUBLI against invoice 1; TDS under 194Q Rs 200; credit note Rs 4,720 for 20 rusted shafts. That settles Rs 1,04,920 of Rs 2,36,000, leaving Rs 1,31,080, to be paid by 18 December 2026. Is that correct?"

## 3. WebSocket schema (browser <-> gemini_live.py /ws)
Browser -> server: binary frames = PCM16 mono 16 kHz. Text frames: `{"type":"hello","playbook":"ar"|"gstr2b","case_id":int|null,"variables":{}}` (first text frame; server trusts case_id, if null calls start_demo_case) and `{"type":"end"}`.
Server -> browser:
```
{"type":"case","case_id","call_id","playbook","model","source":"tally"|"demo","tools":bool,"dashboard_url"}
{"type":"status","text"} | {"type":"error","text"}
{"type":"transcript","who":"them"|"asha","text","t_ms"}
{"type":"action","id","phase":"started"|"done"|"error","tool","args","title","summary","severity","ms","result"}
{"type":"readback","approval_id","voucher_number","date","lines":[{"ledger","side","amount"}],"dr_total","cr_total","text","status":"PENDING_HUMAN_APPROVAL"}
{"type":"human_review","review_id","reason_code","summary"}
{"type":"approval_update","approval_id","status"}
{"type":"latency","ms","kind":"turn"|"tool","basis":"last user transcript -> first agent audio"}
{"type":"interrupted"} | {"type":"turn_complete"}
{"type":"call_saved","call_id","case_id","dashboard_url"}
```
Turn latency (server side): set `t_user = monotonic()` on each `input_transcription` chunk and `awaiting=True`; on the first audio chunk while `awaiting`, emit `latency` and set `awaiting=False`.

## 4. Tally seed spec (Stream D builds it; user runs --post)
Ledgers and vouchers: see `demo_scenario.py` (LEDGERS, INVOICE, WATCH_DEBTOR, NEFT, IMPS, PURCHASES). Voucher list: V1 Sales no.1 2-Nov-2026 Kaveri Dr 2,36,000 (New Ref "1") / Cr Sales 2,00,000, Output CGST 18,000, Output SGST 18,000. V2 Sales no.2 01-Dec-2026 Malnad Dr 1,41,600 (New Ref "2") / Cr Sales 1,20,000, CGST 10,800, SGST 10,800. V3 Receipt no.1 01-Dec-2026 Dr HDFC Bank A/c 1,00,000 / Cr Bank Suspense A/c 1,00,000, narration "NEFT-KAVERI Enterprises-HUBLI; UTR/Ref - HDFCN5202612014821". V4 Receipt no.2 1-Dec-2026 Dr HDFC 25,000 / Cr Bank Suspense 25,000, narration "IMPS UNKNOWN REF - 517790948102". V5/V6/V7 Purchase P-5001 (1-Nov, Surya 1,18,000), P-5002 (2-Nov, Ganga 96,000), P-5003 (2-Nov, Zenith 61,000): Dr Purchases / Cr supplier (New Ref = invoice no). V8 (NOT seeded; created only by dashboard Approve): Journal TAU-1 dated 2-Dec-2026: Dr Bank Suspense 1,00,000 + Dr TDS Receivable 200 + Dr Sales Returns 4,720 / Cr Kaveri 1,04,920 (Agst Ref "1"). Every seeded narration ends with a tag `[TRUEUP-SEED:Vn]` for idempotent re-runs. Expected: before Approve Kaveri closing Dr 2,36,000, Bank Suspense Cr 1,25,000; after Approve Kaveri Dr 1,31,080, Suspense Cr 25,000. Sweep on this data: Kaveri CALL (high confidence), the 25,000 orphan CALL, Malnad WATCH.
