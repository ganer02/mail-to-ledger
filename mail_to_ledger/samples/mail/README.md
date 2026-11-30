# Mail fixtures

Every mail in this folder is **invented**. Nothing here was copied or adapted from a real mailbox.

- "Quillmark Funded" (a prop firm), "PayLantern" (a card checkout) and "Brindlepay" (a payout service) are made up, and so is the sender of the injection sample.
- Every domain is on the reserved `.example` top-level domain, and the recipient is `trader@example.com`.
- The person is "Robin Example". Every login, order number, amount and date was invented for these tests.
- The passwords (prefix `Qm#Fixture-Pw`) are planted on purpose. The tests prove that none of them survives the redaction into the database, a receipt, a log or the console.

The files are written by `scripts/build_mail_fixtures.py`, and `tests/test_mail.py` checks that the committed files are byte for byte what the script writes. To change a mail, edit the script and run:

```
python scripts/build_mail_fixtures.py
```

## What each mail exercises

The firm writes in two styles, as if it had two product lines with their own mail templates:

| Style | Templates | What they pin |
|---|---|---|
| English | fixed subjects, tables | the kind from the subject, the credentials table with a password, the payout request then the approval |
| German | client area | no price, the login only in a link, a plain-text part that is half-converted HTML |

| Mail | Engine path |
|---|---|
| `quillmark_purchase_1` | order table with quantity 3; the size, the discount line and the add-on are not the price; `List-Unsubscribe` on a transactional mail |
| `quillmark_purchase_2` | a free order (total 0.00); a coupon line; "unless you pass." is no password |
| `quillmark_purchase_3` | a crypto payment in USDT |
| `quillmark_purchase_de_1` | German order mail with no price and "payment pending"; the size after "Kapital" is no amount; `<style>` and MSO comments |
| `quillmark_credentials_de_1` | `multipart/alternative`; the plain part is half-converted HTML; the HTML part is quoted-printable with soft line breaks; the login only in a link |
| `quillmark_trial_de_1` | a free trial is no campaign account; the server only in a download link |
| `quillmark_credentials_1` / `_2` | key and value in separate rows; "Your password is: X"; the phase from the subject |
| `quillmark_dashboard_1` | a dashboard login (an address and a password) is no trading account |
| `quillmark_review_1`, `_passed_1`, `_breached_1` | lifecycle events; a PNG attachment |
| `quillmark_inactivity_1` / `_de_1` | days left; the German rule ("innerhalb von 30 ... Tagen") is not the deadline |
| `quillmark_payoutrequest_1`, `_payout_1` | gross in the request, net in the approval, merged into one card |
| `quillmark_support_1` / `_2` | a reply that mentions a password stays a support mail |
| `quillmark_marketing_1` / `_de_1` | newsletters and promotions make no card |
| `paylantern_*` | a card checkout's receipts and refund for some other shop; "Charged € ... using 1 USD = ..." |
| `brindlepay_*` | the payout service's invitation and a stablecoin payout naming the firm |
| `quillmark_newwording_purchase_1`, `_payout_1` | wording the rules do not know: the AI tiers' cases |
| `unknown_injection_1` | an unknown sender with instructions addressed to an AI: straight to review |
| `quillmark_amount_in_words_1` | a refund whose amount is written in words only: no tier can prove it, so review |
