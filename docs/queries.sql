-- SQL analyses on the ledger database (SQLite, <M2L_DATA_DIR>/db/ledger.sqlite).
--
-- Open the database read-only so nothing can change by accident:
--     sqlite3 "file:data/db/ledger.sqlite?mode=ro" < docs/queries.sql
-- or one query at a time in any SQLite client. Money is integer cents; EUR is the amount actually charged where it
-- was entered, else the ECB conversion of the payment date. Only confirmed payments count, as in the tax export.
-- Each block starts with "-- name:"; tests/test_queries.py runs every block against the demo database.


-- name: net_by_year_and_firm
-- Fees paid, payouts received and the net per tax year and firm, in EUR.
SELECT substr(p.paid_on, 1, 4)                                                    AS year,
       COALESCE(p.counterparty_firm, '(none)')                                    AS firm,
       ROUND(SUM(CASE WHEN p.direction = 'out'
                      THEN COALESCE(p.eur_cents_actual, p.eur_cents_ecb) ELSE 0 END) / 100.0, 2) AS fees_eur,
       ROUND(SUM(CASE WHEN p.direction = 'in'
                      THEN COALESCE(p.eur_cents_actual, p.eur_cents_ecb) ELSE 0 END) / 100.0, 2) AS payouts_eur,
       ROUND(SUM(CASE WHEN p.direction = 'in' THEN 1 ELSE -1 END
                 * COALESCE(p.eur_cents_actual, p.eur_cents_ecb, 0)) / 100.0, 2)  AS net_eur,
       COUNT(*)                                                                   AS payments
FROM payments p
WHERE p.status = 'confirmed'
GROUP BY year, firm
ORDER BY year, net_eur;


-- name: net_by_month
-- The month-by-month EUR net (payouts minus fees), with a running total.
WITH m AS (
    SELECT substr(paid_on, 1, 7) AS month,
           SUM(CASE WHEN direction = 'in' THEN 1 ELSE -1 END
               * COALESCE(eur_cents_actual, eur_cents_ecb, 0)) AS net_cents
    FROM payments
    WHERE status = 'confirmed'
    GROUP BY month
)
SELECT month,
       ROUND(net_cents / 100.0, 2)                                  AS net_eur,
       ROUND(SUM(net_cents) OVER (ORDER BY month) / 100.0, 2)       AS running_eur
FROM m
ORDER BY month;


-- name: chain_result
-- Per purchase: what it cost, what it paid out, and where its newest account stands (USD, as the firms bill).
SELECT pu.id                                                                   AS purchase_id,
       pu.firm_key,
       pu.product_key,
       CAST(pu.size_usd AS INTEGER)                                            AS size_usd,
       pu.ordered_on,
       ROUND(SUM(CASE WHEN l.category IN ('challenge_fee', 'reset_addon', 'other_fee', 'discount')
                      THEN l.usd_cents
                      WHEN l.category = 'refund' THEN -l.usd_cents ELSE 0 END) / 100.0, 2) AS fees_usd,
       ROUND(SUM(CASE WHEN l.category IN ('payout', 'payout_fee', 'other_income')
                      THEN l.usd_cents ELSE 0 END) / 100.0, 2)                 AS payouts_usd,
       (SELECT a.state FROM accounts a WHERE a.purchase_id = pu.id ORDER BY a.id DESC LIMIT 1) AS newest_state
FROM purchases pu
LEFT JOIN accounts acc ON acc.purchase_id = pu.id
LEFT JOIN payment_lines l ON l.purchase_id = pu.id OR l.account_id = acc.id
LEFT JOIN payments p ON p.id = l.payment_id AND p.status = 'confirmed'
WHERE l.id IS NULL OR p.id IS NOT NULL
GROUP BY pu.id
ORDER BY pu.ordered_on, pu.id;


-- name: payout_fee_rate
-- What each firm keeps of a payout: the payout_fee lines against the gross payout lines.
SELECT p.counterparty_firm                                                     AS firm,
       COUNT(DISTINCT p.id)                                                    AS payouts,
       ROUND(SUM(CASE WHEN l.category = 'payout' THEN l.usd_cents ELSE 0 END) / 100.0, 2)      AS gross_usd,
       ROUND(-SUM(CASE WHEN l.category = 'payout_fee' THEN l.usd_cents ELSE 0 END) / 100.0, 2) AS fees_usd,
       ROUND(100.0 * -SUM(CASE WHEN l.category = 'payout_fee' THEN l.usd_cents ELSE 0 END)
             / NULLIF(SUM(CASE WHEN l.category = 'payout' THEN l.usd_cents ELSE 0 END), 0), 2)  AS fee_pct
FROM payments p
JOIN payment_lines l ON l.payment_id = p.id
WHERE p.status = 'confirmed' AND p.direction = 'in'
GROUP BY firm;


-- name: payments_without_receipt
-- Confirmed payments the tax export would list without a receipt.
SELECT p.id, p.paid_on, p.direction, p.amount_orig, p.currency, p.counterparty_firm, p.reference
FROM payments p
WHERE p.status = 'confirmed'
  AND NOT EXISTS (SELECT 1 FROM payment_receipts r WHERE r.payment_id = p.id)
ORDER BY p.paid_on;


-- name: inbox_aging
-- What waits in the inbox, by kind, and for how long.
SELECT kind,
       COUNT(*)                                                                  AS open_cards,
       ROUND(AVG(julianday('now') - julianday(created_at)), 1)                   AS avg_age_days,
       ROUND(MAX(julianday('now') - julianday(created_at)), 1)                   AS oldest_days,
       SUM(json_extract(payload_json, '$.ai.decided_by') IS NOT NULL)            AS from_ai
FROM proposals
WHERE status IN ('open', 'snoozed')
GROUP BY kind
ORDER BY open_cards DESC;


-- name: who_decided
-- How each mail was placed: by the rules, by an AI tier, or sent to review.
SELECT COALESCE(json_extract(pr.payload_json, '$.ai.decided_by'), 'rules') AS decided_by,
       COUNT(*)                                                              AS mails,
       ROUND(100.0 * COUNT(*) / SUM(COUNT(*)) OVER (), 1)                    AS pct
FROM email_messages m
JOIN proposals pr ON pr.source_ref = m.gmail_id AND pr.source = 'email'
GROUP BY decided_by
ORDER BY mails DESC;


-- name: ai_usage_by_day
-- Model calls per day and tier: accepted, rejected, tokens and cost.
SELECT substr(at, 1, 10)            AS day,
       tier,
       model,
       COUNT(*)                     AS calls,
       SUM(ok)                      AS accepted,
       COUNT(*) - SUM(ok)           AS rejected,
       SUM(input_tokens)            AS input_tokens,
       SUM(output_tokens)           AS output_tokens,
       ROUND(SUM(cost_usd), 6)      AS cost_usd
FROM ai_runs
GROUP BY day, tier, model
ORDER BY day, tier;


-- name: ai_rejections
-- Why AI answers were refused by the checks, most common reason first.
SELECT value                         AS problem,
       COUNT(*)                      AS times
FROM ai_runs, json_each(ai_runs.problems_json)
WHERE ai_runs.ok = 0
GROUP BY value
ORDER BY times DESC;


-- name: webhook_traffic
-- What arrived through the webhook inbox, per day and outcome.
SELECT substr(at, 1, 10) AS day, content_type, result, COUNT(*) AS posts, SUM(bytes) AS bytes
FROM webhook_events
GROUP BY day, content_type, result
ORDER BY day;


-- name: audit_trail
-- The last 50 changes anyone (the operator, the app, the AI) made, newest first.
SELECT at, actor, tbl, row_id, action
FROM audit_log
ORDER BY id DESC
LIMIT 50;
