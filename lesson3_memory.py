"""
LESSON 3 - Memory.   python lesson3_memory.py

Replays the Kaveri story into the database, then shows the text that would be pasted into an LLM prompt.
Run it twice: the second run shows memory persisting (facts accumulate, the audit trail grows).
Delete agent_memory.db to start fresh.
"""
import config
import memory


def main():
    db = memory.connect(config.MEMORY_DB)
    case = "AR-INV-1042"
    party = "Kaveri Auto Distributors"

    # 1. Agent detects the problem from Tally (Lesson 1) -> create the case
    memory.upsert_case(db, case, "ar_collections", party, status="detected",
                       facts={"invoice": "INV-1042", "billed": 236000, "unmatched_receipt": 100000})
    memory.log_event(db, case, "detected", {"overdue_days": 8, "suspense_amount": 100000})

    # 2. LLM proposes a hypothesis (you'll wire this in the next step)
    memory.log_event(db, case, "hypothesis", {"text": "100000 in suspense is probably a part-payment of INV-1042; payer differs", "confidence": 0.6})
    memory.upsert_case(db, case, "ar_collections", party, status="call_pending")

    # 3. The voice call finishes (gemini_live.py) -> store what was learned
    memory.log_event(db, case, "call_done", {"execution_id": "demo-123", "summary": "accountant confirmed sister-firm NEFT; 20 shafts rusted; TDS deducted"})
    memory.upsert_case(db, case, "ar_collections", party, status="awaiting_approval",
                       facts={"rejected_goods": 4720, "tds": 200, "paid_by": "sister firm", "promise_date": "2026-11-05"})

    # 4. Durable lessons about the counterparty - these help on the NEXT invoice
    memory.remember(db, party, "payment_pattern", "Pays via a sister firm's bank account, often without invoice reference", case)
    memory.remember(db, party, "dispute_pattern", "Storekeeper notes damaged goods on the challan only; accounts team is not told", case)

    print(memory.case_context(db, case))


if __name__ == "__main__":
    main()
