"""
tally.py - talk to TallyPrime over its built-in HTTP/XML interface.

How it works (the whole idea in 4 lines):
  1. TallyPrime runs a tiny web server on your laptop (default port 9000).
  2. You POST an XML message to it.
  3. Tally answers with XML.
  4. We parse that XML with Python's standard library. No extra packages needed except `requests`.

IMPORTANT: the XML shapes below follow widely used Tally patterns, but Tally versions
differ slightly. Always run `lesson1_tally.py --raw` first and LOOK at what your Tally
returns. If a tag name differs, change it here (the places are marked "ADJUST").
"""
from __future__ import annotations

import re
from decimal import Decimal
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

import requests

# Tally sometimes emits illegal XML characters (e.g. "&#4;"). Python's parser rejects them.
_BAD_REF = re.compile(r"&#(?:[0-8]|1[1-2]|1[4-9]|2[0-9]|3[01]);")
_BAD_CHAR = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _decode(raw: bytes) -> str:
    """Tally may answer in UTF-8 or UTF-16 depending on version/settings."""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("utf-16", errors="replace")


def clean_xml(text: str) -> str:
    return _BAD_CHAR.sub("", _BAD_REF.sub("", text))


def tally_date(d) -> str:
    """Tally wants dates as YYYYMMDD. Accepts a date/datetime or an 'YYYY-MM-DD' string."""
    if isinstance(d, str):
        return d.replace("-", "")
    return d.strftime("%Y%m%d")


class TallyError(Exception):
    pass


class TallyClient:
    def __init__(self, company: str, host: str = "localhost", port: int = 9000, timeout: int = 30):
        self.company = company
        self.url = f"http://{host}:{port}"
        self.timeout = timeout

    # ------------------------------------------------------------------ plumbing
    def ping(self) -> str:
        """A plain GET to the port answers with a short 'server is running' message."""
        try:
            r = requests.get(self.url, timeout=self.timeout)
        except requests.ConnectionError as e:
            raise TallyError(
                f"Cannot reach Tally at {self.url}. Is TallyPrime open, a company loaded, "
                f"and the HTTP server enabled? ({e})"
            ) from e
        return r.text.strip()

    def post_xml(self, xml: str) -> str:
        """Send one XML message, return the cleaned XML text of the reply."""
        try:
            r = requests.post(
                self.url,
                data=xml.encode("utf-8"),
                headers={"Content-Type": "text/xml; charset=utf-8"},
                timeout=self.timeout,
            )
        except requests.ConnectionError as e:
            raise TallyError(f"Cannot reach Tally at {self.url}: {e}") from e
        return clean_xml(_decode(r.content))

    # ------------------------------------------------------------------ reading
    def _collection_request(self, name: str, obj_type: str, fetch: str, from_date=None, to_date=None) -> str:
        dates = ""
        if from_date:
            dates += f"<SVFROMDATE>{tally_date(from_date)}</SVFROMDATE>"
        if to_date:
            dates += f"<SVTODATE>{tally_date(to_date)}</SVTODATE>"
        return f"""<ENVELOPE>
 <HEADER>
  <VERSION>1</VERSION>
  <TALLYREQUEST>Export</TALLYREQUEST>
  <TYPE>Collection</TYPE>
  <ID>{name}</ID>
 </HEADER>
 <BODY>
  <DESC>
   <STATICVARIABLES>
    <SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>
    <SVCURRENTCOMPANY>{escape(self.company)}</SVCURRENTCOMPANY>
    {dates}
   </STATICVARIABLES>
   <TDL>
    <TDLMESSAGE>
     <COLLECTION NAME="{name}" ISMODIFY="No">
      <TYPE>{obj_type}</TYPE>
      <FETCH>{fetch}</FETCH>
     </COLLECTION>
    </TDLMESSAGE>
   </TDL>
  </DESC>
 </BODY>
</ENVELOPE>"""

    @staticmethod
    def _rows(xml_text: str, tag: str) -> list[dict]:
        """Turn every <TAG> element in the reply into a flat {child_tag: text} dict."""
        root = ET.fromstring(xml_text)
        rows = []
        for el in root.iter(tag):
            row = {child.tag: (child.text or "").strip() for child in el if len(child) == 0}
            row.update({f"@{k}": v for k, v in el.attrib.items()})
            rows.append(row)
        return rows

    def list_ledgers(self) -> list[dict]:
        # ADJUST: add/remove names in FETCH to see more fields
        xml = self._collection_request("AgentLedgers", "Ledger", "Name, Parent, OpeningBalance, ClosingBalance")
        return self._rows(self.post_xml(xml), "LEDGER")

    def list_ledger_contacts(self) -> list[dict]:
        """Ledgers with their contact fields - so we can find a party's phone + state from Tally itself."""
        xml = self._collection_request(
            "AgentLedgerContacts", "Ledger",
            "Name, LedgerMobile, LedgerPhone, LedgerContact, Email, LedStateName, StateName",
        )
        return self._rows(self.post_xml(xml), "LEDGER")

    def party_contact(self, party: str) -> dict:
        """
        Look up ONE party's contact details in its Tally ledger master (the book of record).
        Returns {} if the party isn't found. Phone fields are often blank until someone fills
        the 'Mobile' field on the ledger - so always check before relying on it. 'state' is used
        to decide which language the voice agent opens in (Karnataka -> Kannada).
        """
        target = party.strip().lower()
        for row in self.list_ledger_contacts():
            name = row.get("NAME") or row.get("@NAME") or row.get("LANGUAGENAME") or ""
            if name.strip().lower() == target:
                return {
                    "party": name,
                    "mobile": row.get("LEDGERMOBILE") or row.get("MOBILENO") or "",
                    "phone": row.get("LEDGERPHONE") or row.get("PHONENO") or "",
                    "contact_person": row.get("LEDGERCONTACT") or "",
                    "email": row.get("EMAIL") or "",
                    "state": row.get("LEDSTATENAME") or row.get("STATENAME") or row.get("STATE") or "",
                }
        return {}

    def list_vouchers(self, from_date, to_date) -> list[dict]:
        # A voucher's money sits in its LEDGER ENTRIES (one line per ledger it touches),
        # NOT in a top-level Amount field - and for a Receipt the PartyLedgerName is the
        # bank, not the suspense ledger. So we also fetch each leg's ledger name + amount.
        # ADJUST: FETCH names must be valid Tally voucher fields in your version.
        xml = self._collection_request(
            "AgentVouchers",
            "Voucher",
            "Date, VoucherTypeName, VoucherNumber, PartyLedgerName, Narration, "
            "LedgerEntries.LedgerName, LedgerEntries.Amount, "
            "AllLedgerEntries.LedgerName, AllLedgerEntries.Amount",
            from_date,
            to_date,
        )
        return self._voucher_rows(self.post_xml(xml))

    @staticmethod
    def _voucher_rows(xml_text: str) -> list[dict]:
        """
        Like _rows, but also collects each voucher's ledger legs into row['entries'],
        a list of {'ledger': name, 'amount': signed_string}. Tally nests them under
        <LEDGERENTRIES.LIST> (accounting vouchers) or <ALLLEDGERENTRIES.LIST>.
        A leg's amount is negative for a debit, positive for a credit.
        """
        root = ET.fromstring(xml_text)
        out = []
        for v in root.iter("VOUCHER"):
            row = {c.tag: (c.text or "").strip() for c in v if len(c) == 0}
            row.update({f"@{k}": val for k, val in v.attrib.items()})
            entries = []
            for child in v:
                if child.tag in ("LEDGERENTRIES.LIST", "ALLLEDGERENTRIES.LIST"):
                    name = (child.findtext("LEDGERNAME") or "").strip()
                    amount = (child.findtext("AMOUNT") or "").strip()
                    if name:
                        entries.append({"ledger": name, "amount": amount})
            row["entries"] = entries
            out.append(row)
        return out

    # ------------------------------------------------------------------ writing
    def voucher_xml(self, vtype: str, date, number: str, entries: list[dict], party: str = "", narration: str = "") -> str:
        """
        Build an import message for ONE voucher.

        entries: list of dicts like
            {"ledger": "Kaveri Auto Distributors", "side": "Cr", "amount": Decimal("4720"), "bill_ref": "INV-1042"}
        Sign rules Tally uses in XML (this is the part everybody gets wrong):
            Debit  -> <ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE> and NEGATIVE amount
            Credit -> <ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>  and POSITIVE amount
        """
        dr = sum(Decimal(str(e["amount"])) for e in entries if e["side"] == "Dr")
        cr = sum(Decimal(str(e["amount"])) for e in entries if e["side"] == "Cr")
        if dr != cr:  # arithmetic is done by CODE, never by the LLM
            raise TallyError(f"Voucher does not balance: Dr {dr} vs Cr {cr}")

        parts = []
        for e in entries:
            amt = Decimal(str(e["amount"]))
            is_dr = e["side"] == "Dr"
            signed = -amt if is_dr else amt
            bill = ""
            if e.get("bill_ref"):
                bill = (
                    "<BILLALLOCATIONS.LIST>"
                    f"<NAME>{escape(e['bill_ref'])}</NAME>"
                    f"<BILLTYPE>{e.get('bill_type', 'Agst Ref')}</BILLTYPE>"
                    f"<AMOUNT>{signed}</AMOUNT>"
                    "</BILLALLOCATIONS.LIST>"
                )
            parts.append(
                "<ALLLEDGERENTRIES.LIST>"
                f"<LEDGERNAME>{escape(e['ledger'])}</LEDGERNAME>"
                f"<ISDEEMEDPOSITIVE>{'Yes' if is_dr else 'No'}</ISDEEMEDPOSITIVE>"
                f"<AMOUNT>{signed}</AMOUNT>"
                f"{bill}"
                "</ALLLEDGERENTRIES.LIST>"
            )
        party_tag = f"<PARTYLEDGERNAME>{escape(party)}</PARTYLEDGERNAME>" if party else ""
        return f"""<ENVELOPE>
 <HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>
 <BODY>
  <IMPORTDATA>
   <REQUESTDESC>
    <REPORTNAME>Vouchers</REPORTNAME>
    <STATICVARIABLES><SVCURRENTCOMPANY>{escape(self.company)}</SVCURRENTCOMPANY></STATICVARIABLES>
   </REQUESTDESC>
   <REQUESTDATA>
    <TALLYMESSAGE xmlns:UDF="TallyUDF">
     <VOUCHER VCHTYPE="{escape(vtype)}" ACTION="Create" OBJVIEW="Accounting Voucher View">
      <DATE>{tally_date(date)}</DATE>
      <VOUCHERTYPENAME>{escape(vtype)}</VOUCHERTYPENAME>
      <VOUCHERNUMBER>{escape(number)}</VOUCHERNUMBER>
      {party_tag}
      <NARRATION>{escape(narration)}</NARRATION>
      {''.join(parts)}
     </VOUCHER>
    </TALLYMESSAGE>
   </REQUESTDATA>
  </IMPORTDATA>
 </BODY>
</ENVELOPE>"""

    def ledger_xml(self, name: str, parent: str) -> str:
        """Build an import message that creates ONE ledger (a 'master') under an existing group."""
        return f"""<ENVELOPE>
 <HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>
 <BODY>
  <IMPORTDATA>
   <REQUESTDESC>
    <REPORTNAME>All Masters</REPORTNAME>
    <STATICVARIABLES><SVCURRENTCOMPANY>{escape(self.company)}</SVCURRENTCOMPANY></STATICVARIABLES>
   </REQUESTDESC>
   <REQUESTDATA>
    <TALLYMESSAGE xmlns:UDF="TallyUDF">
     <LEDGER NAME="{escape(name)}" ACTION="Create">
      <NAME.LIST><NAME>{escape(name)}</NAME></NAME.LIST>
      <PARENT>{escape(parent)}</PARENT>
     </LEDGER>
    </TALLYMESSAGE>
   </REQUESTDATA>
  </IMPORTDATA>
 </BODY>
</ENVELOPE>"""

    def post_import(self, xml: str, confirm: bool = False) -> dict:
        """
        Send any import message (voucher or ledger).
        Safety valve: unless confirm=True nothing is sent to Tally.
        In the demo, `confirm` becomes True only after the human clicks Approve.
        """
        if not confirm:
            return {"sent": False, "reason": "dry run (confirm=False)", "xml": xml}
        reply = self.post_xml(xml)
        return {"sent": True, **self._parse_import_reply(reply), "raw": reply}

    post_voucher = post_import  # older name, kept so Lesson 1 still works

    @staticmethod
    def _parse_import_reply(text: str) -> dict:
        # ADJUST: Tally replies with counters like <CREATED>1</CREATED> <ERRORS>0</ERRORS>
        # and, on failure, <LINEERROR>some message</LINEERROR>.
        root = ET.fromstring(text)

        def num(tag: str) -> int:
            el = root.find(f".//{tag}")
            return int(el.text) if el is not None and (el.text or "").strip().lstrip("-").isdigit() else 0

        created, altered, errors = num("CREATED"), num("ALTERED"), num("ERRORS")
        ignored = num("IGNORED")
        line_errors = [(e.text or "").strip() for e in root.iter("LINEERROR")]
        return {
            "ok": (created + altered) > 0 and errors == 0 and not line_errors,
            "created": created,
            "altered": altered,
            "ignored": ignored,
            "errors": errors,
            "line_errors": line_errors,
        }
