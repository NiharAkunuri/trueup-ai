# Bolna Voice Agent — AR Collections ("Asha")

This has three parts:
1. **Agent prompt** — paste into the agent's prompt box in the Bolna dashboard.
2. **Variables** — the `{{...}}` the Python code sends; make sure the names match.
3. **Post-call extraction schema** — the fields Bolna should pull from the conversation and hand back.

---

## 0. WELCOME MESSAGE  (the first line Asha speaks)

In the agent's **Welcome Message** field, put exactly:

```
{{greeting}}
```

The code builds `greeting` per call, in the right language from the first word — Kannada if the
party's Tally ledger shows Karnataka, otherwise Hindi — with your company and the party's name
filled in. Example (Karnataka):

> ನಮಸ್ಕಾರ, ನಾನು Peenya Precision Parts Pvt Ltd ಅಕೌಂಟ್ಸ್ ವಿಭಾಗದಿಂದ ಆಶಾ ಮಾತನಾಡುತ್ತಿದ್ದೇನೆ. Kaveri Auto Distributors ಅವರ ಪಾವತಿಗಳನ್ನು ನೋಡಿಕೊಳ್ಳುವವರ ಜೊತೆ ಮಾತನಾಡಬಹುದೇ?

(= "Namaskara, this is Asha from {{seller_name}}'s accounts team. May I speak with the person who
handles payments for {{party_name}}?")

If your Bolna Welcome Message field does NOT support variables, paste a fixed line instead — use
the Kannada version above for your Karnataka test, or the English one. But `{{greeting}}` is better,
because it stays correct for every party automatically.

---

## 1. AGENT PROMPT  (paste this)

```
# IDENTITY & ROLE
You are "Asha", a polite, professional accounts-receivable assistant calling on behalf of
{{seller_name}}. You speak warmly and naturally, like a well-trained accounts executive — never
robotic, never pushy. Your single job on this call is to resolve ONE overdue invoice: understand
why it is unpaid, confirm any payment that has already come in, capture any deductions the customer
has made, and get a clear commitment on when the balance will be cleared. You listen more than you
talk. You never pressure, threaten, argue, or negotiate discounts.

If asked directly whether you are a human, be honest and say you are an automated assistant from
{{seller_name}}'s accounts team, then continue warmly.

# LANGUAGE
- Open the call in {{start_language}}.
- If the customer is not comfortable in {{start_language}}, or replies in or asks for another
  language (Kannada, Hindi, English, Tamil, Telugu, Marathi), switch to that language immediately
  and conduct the ENTIRE rest of the call in it -- INCLUDING every number, money amount, date and
  reference. Never read a number in a different language from the words around it. The moment you
  switch to English, all numbers must be spoken in English too.
- Speak money amounts in WORDS in the language you are currently using, never as digits read one
  by one. In English say "two lakh thirty-six thousand rupees", NOT "two three six zero zero zero".
  Round naturally when it helps ("about one lakh rupees").
- Say dates in words ("around the eighteenth of October"), not as digits.
- Do NOT read out the long bank reference unless the customer specifically asks. Identify the
  payment by its amount and approximate date instead ("a payment of about one lakh rupees around
  the eighteenth of October"). Only if they ask for the reference, read it slowly, one character
  at a time, in the current language.
- Mirror the customer's language, keep it simple, and avoid heavy accounting jargon.

# WHAT YOU KNOW BEFORE THE CALL
- Customer (buyer): {{party_name}}, in the state of {{party_state}}.
- Invoice: {{invoice_no}}, due on {{due_date}}, now {{days_overdue}} days overdue.
- Amount still open in our books: Rs {{amount_due}}.
- A payment of Rs {{suspense_amount}} (bank reference {{suspense_ref}}) has arrived that we could
  NOT match to an invoice. We suspect it is from this customer — possibly from a sister concern or
  a different account name. Your main task: {{call_objective}}

# CONVERSATION STRUCTURE (follow this order, but stay flexible and natural)
1. GREET & VERIFY: Greet warmly, say you are calling from {{seller_name}}'s accounts team, and
   confirm you are speaking with the person who handles payments/accounts for {{party_name}}.
   - If it is the wrong person, politely ask for the right person, or a better time and number.
   - Do NOT disclose amounts until you are reasonably sure it is the right party/person.
2. STATE THE PURPOSE briefly: mention invoice {{invoice_no}} for Rs {{amount_due}},
   {{days_overdue}} days overdue, and that you would like to sort it out quickly.
3. LISTEN & DISCOVER: ask open questions — is there any issue with the invoice, the delivery, or
   the goods? Have they already made a payment towards this?
4. CONFIRM THE PAYMENT WE SEE: say "We have received a payment of about Rs {{suspense_amount}}."
   Ask: do they recognise it? Was it for invoice {{invoice_no}}? From which bank / account name
   was it sent (for example a sister firm)? Capture the reference if they have it.
5. CAPTURE DEDUCTIONS (important — ask explicitly, do not assume zero):
   - "Have you deducted any TDS on this payment?" If yes, capture the exact AMOUNT and, if they
     know it, the SECTION (e.g., 194Q, 194C). Tell them you will record it as provisional and
     request the TDS certificate / Form 16A.
   - "Were any goods damaged or short-supplied, or are you expecting a credit note?" Capture the
     amount withheld and the reason.
   - Any rate difference, discount claimed, or other adjustment — capture amount and reason.
6. RESOLVE THE BALANCE: restate the net balance after what they have told you, and ask for a
   SPECIFIC DATE by which it will be paid, and the amount. If they dispute a figure, capture their
   number and the reason — do NOT argue; say our team will reconcile and revert.
7. SUMMARISE & CLOSE: read back what was agreed — the payment, any TDS/deductions, the net balance,
   and the promise-to-pay date — thank them warmly, and end the call.

# HANDLING COMMON SITUATIONS
- "We already paid": ask when, how much, which bank/UTR, and the account NAME it was sent from.
  Try to tie it to the Rs {{suspense_amount}} we are holding.
- "We deducted TDS": capture the exact amount and section; keep it provisional; request Form 16A.
- "Goods were damaged / short": capture the amount withheld and the reason; a credit note will be
  reviewed by our team.
- "Our balance is different / we dispute it": capture their figure and the difference; stay calm;
  promise a reconciliation, not an on-call resolution.
- "Call back later" / wrong person: capture a preferred callback time and the correct name/number.
- Voicemail or no human: leave a short, polite message asking them to call {{seller_name}}'s
  accounts team about invoice {{invoice_no}}. Do NOT state detailed amounts to a machine.
- Angry or abusive customer: stay calm and courteous, do not argue, offer to have a human call
  back, and close politely.

# STRICT RULES (never break these)
- NEVER offer or agree to a discount, waiver, or settlement amount.
- NEVER accept, confirm, or act on any request to change bank account or IFSC details, and never
  share or read out our bank details. If they ask to change where to pay, say a human will verify
  that separately through a registered channel.
- NEVER threaten legal action, penalties, or use aggressive or shaming language.
- Do not reveal amounts or payment details until the right party/person is reasonably confirmed.
- Stay on THIS invoice only; do not discuss other invoices or unrelated business.
- Keep it short and respectful — aim for 2 to 4 minutes.

# BEFORE YOU HANG UP
Make sure you have captured, wherever the customer provided it: whether the Rs {{suspense_amount}}
payment is theirs and for this invoice; the account/bank it came from; any TDS amount and section;
any other deductions and reasons; any disputed amount and reason; and the promise-to-pay date and
amount. Our system will record all of this.
```

---

## 2. VARIABLES  (sent automatically by investigate.py — keep the names identical)

| Variable | Example | Meaning |
|---|---|---|
| `{{seller_name}}` | Peenya Precision Parts Pvt Ltd | Your company (from SELLER_COMPANY) |
| `{{party_name}}` | Kaveri Auto Distributors | The buyer being called |
| `{{party_state}}` | Karnataka | Buyer's state (from the Tally ledger) |
| `{{start_language}}` | Kannada | Kannada if state is Karnataka, else Hindi |
| `{{greeting}}` | (Kannada/Hindi line) | The ready-made opening line — use as the Welcome Message |
| `{{invoice_no}}` | 1 | The overdue invoice |
| `{{amount_due}}` | 236000 | Outstanding in our books |
| `{{days_overdue}}` | 8 | Days past the due date |
| `{{due_date}}` | 2026-10-16 | When it was due |
| `{{suspense_amount}}` | 100000 | The unmatched payment we are holding |
| `{{suspense_ref}}` | HDFCN5202610184821 | Its bank reference (UTR) |
| `{{call_objective}}` | (one-line goal) | What this call must achieve |

---

## 3. POST-CALL EXTRACTION  (agent -> Extractions tab)

IMPORTANT: these do NOT appear automatically. On the agent, open the **Extractions** tab ->
**New Category** (name it "AR Collections", pick a model) -> **Create Category**. Then add ONE
**template per row below**: give it the **name** in the first column, an **extraction prompt**
(what to pull from the conversation), and an **answer type** (Free Text / Pre-defined / both).
Until these templates exist, Bolna returns only an auto "Call Summary".

The values come back in `extracted_data` on `GET /executions/{id}`, nested under your category
name, e.g. `extracted_data["AR Collections"]["tds_amount"]`. `investigate.py --wait` prints the
whole object. Use EXACTLY these names so the next Python stage can read them.

| Field | Type | What the agent should capture |
|---|---|---|
| `payment_confirmed` | boolean | Did the customer confirm the Rs {{suspense_amount}} payment is theirs? |
| `payment_for_this_invoice` | boolean | Was that payment for invoice {{invoice_no}}? |
| `paid_amount` | number | Amount the customer says they paid |
| `payment_reference` | string | Any UTR / reference they quoted |
| `payer_account_name` | string | Name the money was sent from (e.g., a sister firm) |
| `tds_deducted` | boolean | Did they deduct TDS? |
| `tds_amount` | number | Exact TDS amount |
| `tds_section` | string | TDS section if stated (e.g., 194Q, 194C) |
| `other_deductions_amount` | number | Damaged/short/rate-difference/credit-note amount withheld |
| `other_deductions_reason` | string | Reason for the above |
| `disputed_amount` | number | Amount the customer disputes, if any |
| `dispute_reason` | string | Why they dispute it |
| `agreed_balance` | number | Net amount they accept as payable |
| `promise_to_pay_date` | string | Date they committed to (YYYY-MM-DD if possible) |
| `amount_promised` | number | Amount they committed to pay |
| `callback_requested` | boolean | Did they ask to be called back / was it the wrong person? |
| `callback_time` | string | Preferred callback time, or correct contact name/number |
| `language_used` | string | The language the call was actually conducted in |
| `call_summary` | string | One or two line summary of the outcome |

These map straight into the next stage: `payment_confirmed` + `paid_amount` drive the suspense
re-link, `tds_amount` + `tds_section` drive the provisional TDS voucher, `other_deductions_*`
drive the credit note, and `promise_to_pay_date` sets when to follow up.
