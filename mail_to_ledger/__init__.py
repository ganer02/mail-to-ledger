"""mail-to-ledger: read one Gmail label, classify each mail, and turn it into a booking proposal.

Every mail becomes one inbox card prefilled from what the mail says (a purchase, a payout, a refund, new account
credentials, a pass or a breach). Nothing reaches the register or the books until the operator accepts the card.
Confirmed payments are kept in integer cents, converted to EUR at the ECB reference rate of the payment date, and
exported per tax year as CSV, a crypto sheet, a summary and a zip of the receipts.

The app never sends mail, never moves money and never starts a process. Gmail access is read-only and bound to one
label; Telegram is send-only; the nightly backup to Google Drive is encrypted before it leaves the machine.
"""
