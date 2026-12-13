"""
verify_tally.py - READ-ONLY check that the seeded Tally books match the demo scenario.

    python verify_tally.py --expect pre     # right after seeding, BEFORE the dashboard Approve
    python verify_tally.py --expect post    # after Approve posted the settlement journal (TAU-1, 2-Dec-2026)
    --host H --port P                       override TALLY_HOST/TALLY_PORT (e.g. a local mock)

Prints a plain-English PASS/FAIL per check, with a hint on what to fix. Exit code 0 = all passed.
It only ever READS from Tally (ledger + voucher lists); it never sends an import.
"""
from __future__ import annotations

import argparse
import sys
from datetime import date

import config
import demo_scenario as ds
import sweep_report as sw
from seed_tally import TAG_RE, _name
from tally import TallyClient

KAVERI_PRE, SUSPENSE_PRE = 236000, 125000
KAVERI_POST, SUSPENSE_POST = ds.SETTLEMENT["balance"], 25000
JOURNAL_DATE = "20261202"

results: list[bool] = []


def check(ok: bool, what: str, detail: str = "", hint: str = "") -> None:
    results.append(bool(ok))
    print(f"  [{'PASS' if ok else 'FAIL'}] {what}" + (f"  - {detail}" if detail else ""))
    if not ok and hint:
        print(f"         fix: {hint}")


def signed(raw: str) -> float | None:
    """Tally closing balance -> signed number, Dr negative / Cr positive. Accepts '-236000.00' or '236000.00 Dr'."""
    s = (raw or "").replace(",", "").strip()
    if not s:
        return None
    suffix = s[-2:].lower() if s[-2:].lower() in ("dr", "cr") else ""
    try:
        v = float(s[:-2].strip() if suffix else s)
    except ValueError:
        return None
    return -abs(v) if suffix == "dr" else abs(v) if suffix == "cr" else v


def closing(ledgers: list[dict], name: str) -> float | None:
    for r in ledgers:
        if _name(r).lower() == name.lower():
            v = signed(r.get("CLOSINGBALANCE") or r.get("@CLOSINGBALANCE") or "")
            return 0.0 if v is None else v
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description="Read-only verification of the seeded Tally books.")
    ap.add_argument("--expect", choices=["pre", "post"], required=True,
                    help="pre = just seeded; post = after the dashboard Approve posted the journal")
    ap.add_argument("--host")
    ap.add_argument("--port", type=int)
    a = ap.parse_args()
    host, port = a.host or config.TALLY_HOST, a.port or config.TALLY_PORT
    t = TallyClient(config.SELLER_COMPANY, host, port, timeout=30)
    print(f"READ-ONLY verification ({a.expect.upper()}-approve) of '{config.SELLER_COMPANY}' at {host}:{port}\n")

    try:
        ledgers = [r for r in t.list_ledgers() if _name(r)]
        vouchers = t.list_vouchers(ds.FY_FROM, ds.FY_TO)
    except Exception as e:  # noqa: BLE001
        check(False, "Tally is reachable and returns data", str(e),
              "open TallyPrime with the company loaded and its HTTP server on; check Tailscale / TALLY_HOST in .env")
        return 1
    check(bool(ledgers), "company is open and has ledgers", f"{len(ledgers)} ledgers read",
          f"company '{config.SELLER_COMPANY}' must exist and be OPEN in TallyPrime, spelled exactly")
    if not ledgers:
        return 1

    # 1) seeding present
    tags = {m.group(1) for v in vouchers for m in [TAG_RE.search(v.get("NARRATION", ""))] if m}
    want = {f"V{i}" for i in range(1, 8)}
    names = {_name(r).lower() for r in ledgers}
    miss_l = [n for n, _, _ in ds.LEDGERS if n.lower() not in names]
    check(not miss_l, "all 13 demo ledgers exist", f"missing: {miss_l}" if miss_l else "",
          "run `python seed_tally.py --post`")
    check(want <= tags, "all 7 seeded vouchers (V1-V7) exist", f"missing: {sorted(want - tags)}" if want - tags else "",
          "run `python seed_tally.py --post` (it skips what is already there)")

    # 2) balances
    k, s = closing(ledgers, ds.CUSTOMER), closing(ledgers, "Bank Suspense A/c")
    exp_k, exp_s = (KAVERI_PRE, SUSPENSE_PRE) if a.expect == "pre" else (KAVERI_POST, SUSPENSE_POST)
    check(k is not None and abs(-k - exp_k) <= 1, f"Kaveri closing is Dr Rs {sw.inr(exp_k)}",
          f"found {'not found' if k is None else ('Dr ' if k < 0 else 'Cr ') + sw.inr(abs(k))}",
          "pre: Kaveri's invoice 1 (V1) must be there and nothing else against him"
          if a.expect == "pre" else "post: the dashboard Approve must have posted the TAU-1 journal against Kaveri")
    check(s is not None and abs(s - exp_s) <= 1, f"Bank Suspense closing is Cr Rs {sw.inr(exp_s)}",
          f"found {'not found' if s is None else ('Cr ' if s >= 0 else 'Dr ') + sw.inr(abs(s))}",
          "pre: V3 + V4 receipts (1,00,000 + 25,000) must credit Bank Suspense A/c"
          if a.expect == "pre" else "post: the journal must debit Bank Suspense A/c by 1,00,000, leaving the 25,000")

    # 3) journal
    journals = [v for v in vouchers if (v.get("VOUCHERTYPENAME") or "").lower() == "journal"]
    on_date = [v for v in journals if v.get("DATE", "").replace("-", "") == JOURNAL_DATE]
    if a.expect == "post":
        check(bool(on_date), "a Journal dated 2026-12-02 exists",
              f"{len(journals)} journal(s): {[v.get('DATE') for v in journals]}" if not on_date else
              f"voucher no. {on_date[0].get('VOUCHERNUMBER', '?')}",
              "approve the case in the dashboard (it dates the journal 2-Dec-2026 because Educational Tally "
              "only allows the 1st/2nd/last of a month)")
    else:
        check(not journals, "no settlement journal yet (pre-approve state)", f"{len(journals)} journal(s) found" if journals else "",
              "if you already approved, run with --expect post; to re-run the demo delete that journal in Tally")

    # 4) the sweep on live data
    print("\n  Sweep on this data (as of %s, credit days %d):" % (ds.AS_OF, ds.CREDIT_DAYS))
    try:
        as_of = date.fromisoformat(ds.AS_OF)
        dues = sw.read_ar_dues(ledgers)
        susp = sw.read_bank_suspense(vouchers)
        inv_dates = sw.read_invoice_dates(vouchers, ds.CREDIT_DAYS)
        attach, orphans = sw.match_suspense(dues, susp)
        acts = sw.analyse(dues, attach, orphans, inv_dates, as_of)
    except Exception as e:  # noqa: BLE001
        check(False, "sweep ran on the live data", str(e), "check the voucher/ledger reads above")
        return 1
    kav = next((x for x in acts if x.kind == "receivable" and x.counterparty == ds.CUSTOMER), None)
    mal = next((x for x in acts if x.kind == "receivable" and x.counterparty == ds.WATCH_DEBTOR["party"]), None)
    orph = [x for x in acts if x.kind == "orphan_receipt"]
    od = kav.invoice.get("days_overdue") if kav and kav.invoice else None
    if a.expect == "pre":
        check(kav and kav.tag == "call" and kav.confidence == "high",
              "Kaveri = CALL with HIGH confidence (the 1,00,000 in suspense matches him by name)",
              f"found {kav.tag.upper()} / {kav.confidence}" if kav else "Kaveri not in the A/R list",
              "Kaveri must owe Rs 2,36,000 and the V3 receipt narration must contain 'KAVERI'")
    else:
        check(kav and kav.tag == "call", "Kaveri = CALL (balance Rs 1,31,080 still overdue)",
              f"found {kav.tag.upper()} / {kav.confidence}" if kav else "Kaveri not in the A/R list",
              "Kaveri's Sales voucher (V1) must be dated 2-Nov-2026 so he is 25 days overdue")
    check(od == 25, "Kaveri is 25 days overdue (invoice 2-Nov + 15 days = due 17-Nov)", f"found {od}",
          "V1 must be Sales no. 1 dated 2-Nov-2026 for Kaveri Auto Distributors")
    o25 = [x for x in orph if abs(x.amount_at_risk - 25000) <= 1 and x.tag == "call"]
    check(len(o25) == 1 and len(orph) == 1, "the 25,000 receipt is an ORPHAN, CALL",
          f"{len(orph)} orphan(s): {[x.amount_at_risk for x in orph]}",
          "V4 must be a Receipt into Bank Suspense A/c with narration 'IMPS UNKNOWN REF - 517790948102' "
          "(no customer name in it); in `pre`, V3 must contain KAVERI so it is not an orphan")
    check(mal and mal.tag == "watch", "Malnad Agro Spares = WATCH (due 16-Dec, not overdue yet)",
          f"found {mal.tag.upper()}" if mal else "Malnad not in the A/R list",
          "V2 must be Sales no. 2 dated 01-Dec-2026 for Malnad Agro Spares, Rs 1,41,600")

    passed = sum(results)
    print(f"\n{'ALL CHECKS PASSED' if passed == len(results) else 'SOME CHECKS FAILED'}: {passed}/{len(results)} passed.")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
