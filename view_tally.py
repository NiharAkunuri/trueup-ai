"""
view_tally.py - read from Tally and open the result as a normal web page.

    python view_tally.py                      # uses your .env settings
    python view_tally.py --port 9100          # practise against mock_tally.py
    python view_tally.py --from 2026-10-01 --to 2026-10-31

It writes tally_view.html next to this file and opens it in your browser:
  - a table of ledgers
  - a table of vouchers
  - the raw XML for each request, neatly indented, in click-to-open sections
If Tally returns an error, the page shows it instead of crashing.
"""
import argparse
import html
import webbrowser
from pathlib import Path
from xml.dom import minidom
from xml.etree import ElementTree as ET

import config
from tally import TallyClient, TallyError

LEDGER_FETCH = "Name, Parent, OpeningBalance, ClosingBalance"
VOUCHER_FETCH = "Date, VoucherTypeName, VoucherNumber, PartyLedgerName, Amount, Narration"


def pretty(xml_text: str) -> str:
    try:
        return minidom.parseString(xml_text.encode("utf-8")).toprettyxml(indent="  ")
    except Exception:
        return xml_text  # not valid XML: show exactly what came back


def rows_from(xml_text: str, tag: str) -> list[dict]:
    try:
        return TallyClient._rows(xml_text, tag)
    except ET.ParseError:
        return []


def table(rows: list[dict]) -> str:
    if not rows:
        return "<p class='warn'>No rows found. Open the raw XML below: the tag names or the company name may differ.</p>"
    cols = []
    for r in rows:
        for k in r:
            if k not in cols:
                cols.append(k)
    head = "".join(f"<th>{html.escape(c)}</th>" for c in cols)
    body = "".join(
        "<tr>" + "".join(f"<td>{html.escape(r.get(c, ''))}</td>" for c in cols) + "</tr>" for r in rows
    )
    return f"<table><tr>{head}</tr>{body}</table>"


def section(title: str, rows: list[dict], raw: str, req: str) -> str:
    return f"""
<h2>{html.escape(title)} <span class="count">{len(rows)} rows</span></h2>
{table(rows)}
<details><summary>Raw XML reply from Tally</summary><pre>{html.escape(pretty(raw))}</pre></details>
<details><summary>XML request we sent</summary><pre>{html.escape(pretty(req))}</pre></details>
"""


def run(company, host, port, d_from="2026-10-01", d_to="2026-10-31", open_browser=True):
    """Build tally_view.html and (optionally) open it. Also used by `lesson1_tally.py --web`."""
    t = TallyClient(company, host, port)
    parts, status = [], ""
    try:
        status = t.ping()
    except TallyError as e:
        parts.append(f"<p class='bad'>{html.escape(str(e))}</p>")

    if not parts:
        for title, name, obj, fetch, tag, dates in [
            ("Ledgers", "AgentLedgers", "Ledger", LEDGER_FETCH, "LEDGER", (None, None)),
            ("Vouchers", "AgentVouchers", "Voucher", VOUCHER_FETCH, "VOUCHER", (d_from, d_to)),
        ]:
            req = t._collection_request(name, obj, fetch, *dates)
            try:
                raw = t.post_xml(req)
                parts.append(section(title, rows_from(raw, tag), raw, req))
            except TallyError as e:
                parts.append(f"<h2>{title}</h2><p class='bad'>{html.escape(str(e))}</p>")

    page = f"""<!doctype html><html><head><meta charset="utf-8"><title>Tally view</title>
<style>
 body{{font-family:-apple-system,Segoe UI,Arial,sans-serif;margin:24px;max-width:1100px;color:#1a1a1a}}
 h1{{margin-bottom:0}} .sub{{color:#666;margin-top:4px}}
 table{{border-collapse:collapse;width:100%;margin:8px 0 12px;font-size:14px}}
 th,td{{border:1px solid #ddd;padding:6px 10px;text-align:left}}
 th{{background:#f3f4f6}} tr:nth-child(even) td{{background:#fafafa}}
 .count{{font-size:13px;color:#666;font-weight:normal;margin-left:8px}}
 pre{{background:#111;color:#e6e6e6;padding:12px;overflow:auto;font-size:12px;border-radius:6px;max-height:420px}}
 summary{{cursor:pointer;color:#0b5fff;margin:6px 0}}
 .bad{{background:#fde8e8;color:#9b1c1c;padding:10px;border-radius:6px}}
 .warn{{background:#fff7e0;color:#7a5b00;padding:10px;border-radius:6px}}
</style></head><body>
<h1>Tally view</h1>
<p class="sub">Company: <b>{html.escape(company)}</b> &middot; {html.escape(t.url)} &middot; {html.escape(status)}</p>
{''.join(parts)}
</body></html>"""

    out = Path(__file__).with_name("tally_view.html")
    out.write_text(page, encoding="utf-8")
    print("Wrote", out)
    if open_browser:
        webbrowser.open(out.as_uri())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--company", default=config.SELLER_COMPANY)
    ap.add_argument("--host", default=config.TALLY_HOST)
    ap.add_argument("--port", type=int, default=config.TALLY_PORT)
    ap.add_argument("--from", dest="d_from", default="2026-10-01")
    ap.add_argument("--to", dest="d_to", default="2026-10-31")
    ap.add_argument("--no-open", action="store_true")
    a = ap.parse_args()
    run(a.company, a.host, a.port, a.d_from, a.d_to, open_browser=not a.no_open)


if __name__ == "__main__":
    main()
