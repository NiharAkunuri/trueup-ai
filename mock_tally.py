"""
mock_tally.py - a FAKE Tally server so you can practise without Tally open.

Run:  python mock_tally.py            (listens on port 9000, or: python mock_tally.py 9100)

It now REMEMBERS what you write (until you stop it), so read-back checks work:
ledgers you create appear in the ledger list, and journals appear in the voucher list.

WHAT THIS PROVES: that your Python plumbing works (posting XML, parsing replies, building vouchers).
WHAT IT DOES NOT PROVE: that real Tally returns exactly these tags. Always confirm on real TallyPrime.
"""
import re
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

LEDGERS = [
    ("Kaveri Auto Distributors", "Sundry Debtors", "-236000.00"),
    ("Bank Reconciliation Suspense", "Suspense A/c", "100000.00"),
]
VOUCHERS = [
    ("20261001", "Sales", "INV-1042", "Kaveri Auto Distributors", "-236000.00", "1000 gear shafts"),
    ("20261018", "Receipt", "RCPT-77", "Bank Reconciliation Suspense", "100000.00", "NEFT, no reference"),
]


def tag(name, value):
    return f"<{name}>{value}</{name}>"


def ledgers_xml():
    rows = "".join(
        f'<LEDGER NAME="{n}">{tag("NAME", n)}{tag("PARENT", p)}{tag("OPENINGBALANCE", "0")}{tag("CLOSINGBALANCE", b)}</LEDGER>'
        for n, p, b in LEDGERS
    )
    return f"<ENVELOPE><BODY><DATA><COLLECTION>{rows}</COLLECTION></DATA></BODY></ENVELOPE>"


def vouchers_xml():
    rows = "".join(
        "<VOUCHER>" + tag("DATE", d) + tag("VOUCHERTYPENAME", t) + tag("VOUCHERNUMBER", no)
        + tag("PARTYLEDGERNAME", p) + tag("AMOUNT", a) + tag("NARRATION", nar) + "</VOUCHER>"
        for d, t, no, p, a, nar in VOUCHERS
    )
    return f"<ENVELOPE><BODY><DATA><COLLECTION>{rows}</COLLECTION></DATA></BODY></ENVELOPE>"


def reply(created=0, errors=0, ignored=0, line_error=""):
    le = tag("LINEERROR", line_error) if line_error else ""
    return (f"<RESPONSE>{tag('CREATED', created)}{tag('ALTERED', 0)}{tag('IGNORED', ignored)}"
            f"{tag('ERRORS', errors)}{le}</RESPONSE>")


def handle_import(body: str) -> str:
    names = {n for n, _, _ in LEDGERS}
    m = re.search(r'<LEDGER NAME="([^"]+)" ACTION="Create">.*?<PARENT>([^<]*)</PARENT>', body, re.S)
    if m:  # create a ledger
        name, parent = m.group(1), m.group(2)
        if name in names:
            return reply(errors=1, line_error=f"Ledger '{name}' already exists")
        LEDGERS.append((name, parent, "0"))
        return reply(created=1)

    v = re.search(r'<VOUCHER VCHTYPE="([^"]+)"', body)
    if v:  # create a voucher: every ledger it uses must exist, like real Tally
        for led in re.findall(r"<LEDGERNAME>([^<]+)</LEDGERNAME>", body):
            if led not in names:
                return reply(errors=1, line_error=f"Ledger '{led}' does not exist!")
        date = re.search(r"<DATE>(\d+)</DATE>", body).group(1)
        num = (re.search(r"<VOUCHERNUMBER>([^<]*)</VOUCHERNUMBER>", body) or [None, ""])[1]
        nar = (re.search(r"<NARRATION>([^<]*)</NARRATION>", body) or [None, ""])[1]
        VOUCHERS.append((date, v.group(1), num, "", "", nar))
        return reply(created=1)
    return reply(errors=1, line_error="Unknown import (mock)")


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self._send("<RESPONSE>TallyPrime Server is Running (MOCK)</RESPONSE>")

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode("utf-8", "replace")
        if "Import Data" in body:
            self._send(handle_import(body))
        elif 'NAME="AgentLedgers"' in body:
            self._send(ledgers_xml())
        elif 'NAME="AgentVouchers"' in body:
            self._send(vouchers_xml())
        else:
            self._send(reply(errors=1, line_error="Unknown request (mock)"))

    def _send(self, text):
        data = text.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/xml; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 9000
    print(f"Mock Tally listening on http://localhost:{port}  (Ctrl+C to stop)")
    HTTPServer(("localhost", port), Handler).serve_forever()
