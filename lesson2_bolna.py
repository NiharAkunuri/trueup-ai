"""
LESSON 2 - Trigger a Bolna call and read the result.

    python lesson2_bolna.py                      # DRY RUN: shows the request, costs nothing, calls nobody
    python lesson2_bolna.py --live               # places a REAL call (uses wallet credits) to your tester's phone
    python lesson2_bolna.py --fetch EXECUTION_ID # fetch the transcript of an earlier call

Before --live you need, in the Bolna dashboard:
  1. An agent whose prompt contains the variables used below, written like {{customer_name}}.
  2. BOLNA_API_KEY and BOLNA_AGENT_ID in your .env file.
  3. The tester's number in ALLOWED_NUMBERS (the code refuses to dial anything else).
"""
import argparse
import json

import config
from bolna import BolnaClient, BolnaError


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--phone", default=(config.ALLOWED_NUMBERS or [""])[0])
    ap.add_argument("--fetch")
    a = ap.parse_args()

    b = BolnaClient(config.BOLNA_API_KEY, config.BOLNA_AGENT_ID, config.ALLOWED_NUMBERS)

    if a.fetch:
        ex = b.get_execution(a.fetch)
        print(json.dumps({k: ex.get(k) for k in ("status", "conversation_duration", "total_cost", "transcript", "extracted_data")}, indent=2, ensure_ascii=False))
        return

    # These keys become {{variables}} in your Bolna agent prompt. Fake company, fake numbers.
    user_data = {
        "caller_company": "Peenya Precision Parts",
        "customer_company": "Kaveri Auto Distributors",
        "invoice_no": "INV-1042",
        "invoice_amount": "2,36,000",
        "due_date": "16 October",
        "unmatched_receipt": "1,00,000 received on 18 October by NEFT from a different bank account",
    }

    result = b.start_call(a.phone, user_data, dry_run=not a.live)
    if not result["sent"]:
        print("DRY RUN - this is what would be sent to https://api.bolna.ai/call:\n")
        print(json.dumps(result["payload"], indent=2, ensure_ascii=False))
        print("\nRun with --live to place the call.")
        return

    exec_id = result["execution_id"]
    print("Call queued. execution_id =", exec_id, "\nWaiting for it to finish (this can take a few minutes)...")
    ex = b.wait_for_result(exec_id)
    print("Status:", ex["status"], "| duration (s):", ex.get("conversation_duration"), "| cost:", ex.get("total_cost"))
    print("\nTRANSCRIPT:\n", ex.get("transcript"))
    print("\nEXTRACTED DATA:\n", json.dumps(ex.get("extracted_data"), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except BolnaError as e:
        print("BOLNA ERROR:", e)
