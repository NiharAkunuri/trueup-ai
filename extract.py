"""
extract.py - turn a finished call transcript into STRUCTURED dispute terms with Gemini.

Field names match Asha_AR_Agent_Prompt.md, so the
next stage (the deterministic voucher builder in tally.py) reads them unchanged.

    from extract import extract_ar, extract_gst
    data = extract_ar(transcript_text)   # -> dict of the 19 AR fields
    data = extract_gst(transcript_text)  # -> dict of the GST fields

Arithmetic and the Tally write are NEVER done here — Gemini only reports what the counterparty said.
The numbers it returns are checked in Python (Dr == Cr) before anything reaches Tally.

CLI (needs GCP auth + GOOGLE_CLOUD_PROJECT set):
    python extract.py --demo            # extract from a built-in sample AR transcript
    python extract.py --gst --demo      # sample GST transcript
    python extract.py --file call.txt   # extract from a transcript file
"""
from __future__ import annotations

import argparse
import json
from typing import Optional

from pydantic import BaseModel, Field

import config


# ---------------------------------------------------------------------------
# Schemas — exactly the fields the voucher stage expects (see the prompt doc).
# ---------------------------------------------------------------------------
class ARExtraction(BaseModel):
    payment_confirmed: Optional[bool] = Field(None, description="Did the customer confirm the suspense payment is theirs?")
    payment_for_this_invoice: Optional[bool] = Field(None, description="Was that payment for this invoice?")
    paid_amount: Optional[float] = Field(None, description="Amount the customer says they paid")
    payment_reference: Optional[str] = Field(None, description="Any UTR / reference they quoted")
    payer_account_name: Optional[str] = Field(None, description="Name the money was sent from (e.g. a sister firm)")
    tds_deducted: Optional[bool] = Field(None, description="Did they deduct TDS?")
    tds_amount: Optional[float] = Field(None, description="Exact TDS amount")
    tds_section: Optional[str] = Field(None, description="TDS section if stated, e.g. 194Q, 194C")
    other_deductions_amount: Optional[float] = Field(None, description="Damaged/short/rate-difference/credit-note amount withheld")
    other_deductions_reason: Optional[str] = Field(None, description="Reason for the above")
    disputed_amount: Optional[float] = Field(None, description="Amount the customer disputes, if any")
    dispute_reason: Optional[str] = Field(None, description="Why they dispute it")
    agreed_balance: Optional[float] = Field(None, description="Net amount they accept as payable")
    promise_to_pay_date: Optional[str] = Field(None, description="Date committed to (YYYY-MM-DD if possible)")
    amount_promised: Optional[float] = Field(None, description="Amount they committed to pay")
    callback_requested: Optional[bool] = Field(None, description="Did they ask to be called back / wrong person?")
    callback_time: Optional[str] = Field(None, description="Preferred callback time, or correct contact name/number")
    language_used: Optional[str] = Field(None, description="The language the call was actually conducted in")
    call_summary: Optional[str] = Field(None, description="One or two line summary of the outcome")


class GSTExtraction(BaseModel):
    gstr1_filed: Optional[bool] = Field(None, description="Have they filed GSTR-1 for the period?")
    invoice_included: Optional[bool] = Field(None, description="Was this invoice included in their upload?")
    mismatch_reason: Optional[str] = Field(None, description="GSTIN mismatch / rate mismatch / amendment pending / other")
    will_file: Optional[bool] = Field(None, description="Did they commit to file or amend so it appears in our 2B?")
    filing_commitment_date: Optional[str] = Field(None, description="Date they will file/amend (YYYY-MM-DD if possible)")
    disputed: Optional[bool] = Field(None, description="Do they dispute that the invoice is theirs/valid?")
    dispute_reason: Optional[str] = Field(None, description="Why, if disputed")
    callback_requested: Optional[bool] = Field(None, description="Wrong person / asked to be called back?")
    callback_time: Optional[str] = Field(None, description="Preferred callback time or correct contact")
    language_used: Optional[str] = Field(None, description="Language the call was conducted in")
    call_summary: Optional[str] = Field(None, description="One or two line summary of the outcome")


_INSTRUCTION = (
    "You are a precise extraction engine for an accounts team. Read the call transcript between "
    "our agent 'Asha' and a counterparty, and fill the structured fields with ONLY what the "
    "counterparty actually said or agreed. Do not infer amounts that were not stated. Leave a field "
    "null if it was not discussed. Do not do any arithmetic; report figures exactly as spoken."
)


def _client():
    """Build a google-genai client for Vertex AI. Raises a clear error if not configured."""
    try:
        from google import genai  # noqa: F401
    except ImportError as e:
        raise RuntimeError(
            "google-genai is not installed. Activate the venv and run: pip install -r requirements.txt"
        ) from e
    from google import genai
    if config.GOOGLE_GENAI_USE_VERTEXAI and not config.GOOGLE_CLOUD_PROJECT:
        raise RuntimeError(
            "GOOGLE_CLOUD_PROJECT is not set. Put it in .env after redeeming the GCP credits, "
            "and run `gcloud auth application-default login`."
        )
    if config.GOOGLE_GENAI_USE_VERTEXAI:
        # Text models are served from GEMINI_TEXT_LOCATION (default "global"); the Live call
        # in gemini_live.py keeps using GOOGLE_CLOUD_LOCATION (us-central1).
        return genai.Client(vertexai=True, project=config.GOOGLE_CLOUD_PROJECT,
                            location=config.GEMINI_TEXT_LOCATION)
    return genai.Client()


def _extract(transcript: str, schema: type[BaseModel]) -> dict:
    from google.genai import types
    client = _client()
    resp = client.models.generate_content(
        model=config.GEMINI_TEXT_MODEL,
        contents=[_INSTRUCTION
                  + f"\n\nToday's date is {config.demo_today().isoformat()}. Resolve relative or year-less "
                    "dates (e.g. '25 October', 'next Friday') to the NEXT such date on or after today, "
                    "as YYYY-MM-DD.",
                  "TRANSCRIPT:\n" + (transcript or "")],
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=schema,
            temperature=0,
        ),
    )
    if getattr(resp, "parsed", None) is not None:
        parsed = resp.parsed
        return parsed.model_dump() if hasattr(parsed, "model_dump") else dict(parsed)
    return json.loads(resp.text)


def extract_ar(transcript: str) -> dict:
    """Transcript -> the 19 AR dispute fields (as a dict)."""
    return _extract(transcript, ARExtraction)


def extract_gst(transcript: str) -> dict:
    """Transcript -> the GSTR-2B rescue fields (as a dict)."""
    return _extract(transcript, GSTExtraction)


_DEMO_AR = """
Asha: Namaste, main Peenya Precision Parts ki accounts team se Asha bol rahi hoon. Kya baat ho
      sakti hai jo Kaveri Auto ke payments dekhte hain?
Them: Haan boliye.
Asha: Invoice number one, two lakh thirty-six thousand rupees, kuch din overdue hai. Koi dikkat?
Them: Humne ek lakh rupaye bhej diye the, HDFC se, humari sister firm Kaveri Enterprises ke account se.
Asha: Theek hai. Aur koi TDS kaata?
Them: Haan, 194Q ke under two hundred rupees kaata hai. Aur ek carton damaged tha, four thousand
      seven hundred twenty rupaye ka credit note chahiye.
Asha: Baaki balance kab tak clear hoga?
Them: Pacchees October tak baaki ek lakh thirty-one thousand aur eighty rupaye de denge.
Asha: Dhanyavaad.
""".strip()

_DEMO_GST = """
Asha: Hello, this is Asha from Peenya Precision Parts' tax team. Invoice number seven for about
      one lakh rupees is not showing in our GSTR-2B, so our input tax credit is blocked.
Them: Oh, we filed GSTR-1 but that invoice may have missed — there was a GSTIN typo.
Asha: Could you amend it so it reflects in our 2B? By when?
Them: We will amend it in the next filing, by the eleventh of next month.
Asha: Thank you, I'll note the eleventh.
""".strip()


def main():
    ap = argparse.ArgumentParser(description="Gemini structured extraction from a call transcript")
    ap.add_argument("--gst", action="store_true", help="use the GST schema instead of AR")
    ap.add_argument("--demo", action="store_true", help="use a built-in sample transcript")
    ap.add_argument("--file", help="path to a transcript text file")
    a = ap.parse_args()

    if a.file:
        transcript = open(a.file, encoding="utf-8").read()
    elif a.demo:
        transcript = _DEMO_GST if a.gst else _DEMO_AR
    else:
        ap.error("give --demo or --file")

    data = extract_gst(transcript) if a.gst else extract_ar(transcript)
    print(json.dumps(data, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
