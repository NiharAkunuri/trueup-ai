"""
STEP 1 demo - see the store working.      python step1_store.py

Uses a separate file (cfo_pulse_demo.db) and starts it fresh every time,
so it never touches the real cfo_pulse.db.
"""
import os
import sqlite3

import store

DB = "cfo_pulse_demo.db"


def main():
    if os.path.exists(DB):
        os.remove(DB)                       # fresh start each time you run the demo
    conn = store.connect(DB)

    print("1) Settings created with safe defaults:")
    for row in conn.execute("SELECT key, value FROM settings"):
        print(f"     {row['key']:<28} {row['value']}")

    print("\n2) A run starts (the worker would do this every morning)")
    run_id = store.start_run(conn, trigger="manual", as_of="2026-10-24")
    print("     run id:", run_id)

    print("\n3) The sweep finds the Kaveri problem and opens a case")
    case_id, created = store.open_investigation(
        conn, playbook="ar", counterparty="Kaveri Auto Distributors",
        title="INV-1042 overdue; Rs 1,00,000 unmatched receipt",
        fingerprint="ar:Kaveri Auto Distributors:INV-1042",
        amount_at_risk=236000, as_of="2026-10-24",
        facts={"invoice": "INV-1042", "billed": 236000, "suspense_receipt": 100000},
        run_id=run_id,
    )
    print(f"     case id: {case_id}, newly created: {created}")

    print("\n4) Tomorrow's sweep sees the same problem again...")
    again_id, created = store.open_investigation(
        conn, "ar", "Kaveri Auto Distributors", "same problem",
        "ar:Kaveri Auto Distributors:INV-1042", 236000, "2026-10-25",
    )
    print(f"     case id: {again_id}, newly created: {created}   <- no duplicate, thanks to the fingerprint")

    print("\n5) The agent starts work, then pauses waiting for a call")
    store.update_investigation(conn, case_id, status="investigating", run_id=run_id)
    case = store.update_investigation(
        conn, case_id, status="waiting", waiting_reason="call",
        facts={"hypothesis": "Rs 1L is a part-payment of INV-1042 from a sister firm"}, run_id=run_id,
    )
    print("     status:", case["status"], "| waiting for:", case["waiting_reason"])
    print("     facts:", case["facts"])

    store.finish_run(conn, run_id, cases_opened=1, steps_taken=2)

    print("\n6) You flip the kill switch in Settings")
    store.set_setting(conn, "agent_enabled", "0")
    print("     agent_enabled =", store.get_setting(conn, "agent_enabled"))

    print("\n7) The audit trail (every row written automatically):")
    for e in store.events(conn):
        print(f"     #{e['id']} {e['ts'][11:19]} {e['actor']:<7} {e['action']:<15} {e['detail']}")

    print("\n8) Someone tries to delete an audit entry...")
    try:
        conn.execute("DELETE FROM events WHERE id = 1")
        print("     deleted (this should NOT happen)")
    except sqlite3.DatabaseError as err:
        print("     refused by the database:", err)

    print(f"\nDone. Open {DB} in 'DB Browser for SQLite' to look at the tables yourself.")


if __name__ == "__main__":
    main()
