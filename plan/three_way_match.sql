-- Three-way match (order, goods receipt, invoice) for one PO.
-- Rules: docs/TOOL_CONTRACT.md 1.5
--   no_po          decided by the caller BEFORE this query: no po_number, PO missing, or the
--                  PO's vendor / company code / currency differ from the invoice's. Not judged here.
--   no_receipt     the PO has no goods receipt
--   price_variance net invoiced on the PO so far (not cancelled, up to and including this invoice) > value received + tolerance
--   matched        otherwise
--   tolerance    = max(0.5% of the PO total_amount, 25.00)
--
-- Input (all from the invoice being checked):
--   :po            PO number (required; the caller has already confirmed the PO exists and agrees with the invoice)
--   :vendor_id     invoice vendor
--   :company_code  invoice company code
--   :currency      invoice currency
--   :amount        invoice gross amount (optional: leave unset to judge only the invoices already posted)
--   :tax           invoice tax amount (optional, default 0)
-- Output: one row per non-cancelled invoice already posted on the PO, plus a 'NEW' row (checked last) when :amount is set.
--   With no invoices and no :amount, one row with empty invoice columns. No rows if the PO does not exist.
--
-- Run (posted invoices only):
--   sqlite3 -header -column data/erp/arvenza_erp.sqlite -cmd ".parameter set :po '4500104605'" < plan/three_way_match.sql
-- Run (check a new invoice, e.g. MSG-70030):
--   sqlite3 -header -column data/erp/arvenza_erp.sqlite \
--     -cmd ".parameter set :po '4500104605'" \
--     -cmd ".parameter set :vendor_id 'V100558'" -cmd ".parameter set :company_code 'IN01'" -cmd ".parameter set :currency 'INR'" \
--     -cmd ".parameter set :amount 950829.37" -cmd ".parameter set :tax 145041.77" \
--     < plan/three_way_match.sql

WITH po AS (
  SELECT po_number, company_code, vendor_id, currency, total_amount, status
  FROM purchase_orders
  WHERE po_number = CAST(:po AS TEXT)
),
received AS (
  SELECT COUNT(*)                                          AS gr_count,
         COALESCE(SUM(gr.qty_received * pl.unit_price), 0) AS value_received
  FROM goods_receipts gr
  JOIN po_lines pl
    ON pl.po_number = gr.po_number
   AND pl.line_no   = gr.line_no
  WHERE gr.po_number = CAST(:po AS TEXT)
),
all_inv AS (
  SELECT i.invoice_id, i.invoice_number, i.invoice_date, i.vendor_id, i.company_code, i.currency,
         i.amount, i.tax_amount, i.status, i.match_status,
         CAST(i.invoice_id AS INTEGER) AS seq
  FROM invoices i
  WHERE i.po_number = CAST(:po AS TEXT)
    AND i.status <> 'cancelled'
  UNION ALL
  -- the new invoice (only when :amount is set), checked after all posted ones
  SELECT 'NEW', NULL, NULL, :vendor_id, :company_code, :currency,
         :amount, COALESCE(:tax, 0), 'pending', NULL,
         9223372036854775807
  WHERE :amount IS NOT NULL
),
inv AS (
  SELECT a.*,
         a.amount - COALESCE(a.tax_amount, 0) AS net,
         SUM(a.amount - COALESCE(a.tax_amount, 0))
           OVER (ORDER BY a.seq ROWS UNBOUNDED PRECEDING) AS cum_net
  FROM all_inv a
),
calc AS (
  SELECT po.*, r.gr_count, r.value_received,
         MAX(0.005 * po.total_amount, 25.0) AS tolerance,
         inv.invoice_id, inv.invoice_number, inv.invoice_date,
         inv.vendor_id    AS inv_vendor,
         inv.company_code AS inv_company,
         inv.currency     AS inv_currency,
         inv.amount, inv.tax_amount, inv.net, inv.cum_net,
         inv.status       AS inv_status,
         inv.match_status AS erp_match_status
  FROM po
  CROSS JOIN received r
  LEFT JOIN inv ON 1 = 1
)
SELECT po_number,
       vendor_id                                            AS po_vendor,
       company_code                                         AS po_company,
       currency                                             AS po_currency,
       ROUND(total_amount, 2)                               AS po_total,
       status                                               AS po_status,
       gr_count,          
       ROUND(value_received, 2)                             AS value_received,
       ROUND(tolerance, 2)                                  AS tolerance,
       ROUND(value_received + tolerance, 2)                 AS allowed_net,
       invoice_id,
       invoice_number,
       invoice_date,
       inv_vendor, inv_company, inv_currency,
       ROUND(amount, 2)                                     AS inv_gross,
       ROUND(tax_amount, 2)                                 AS inv_tax,
       ROUND(net, 2)                                        AS inv_net,
       ROUND(COALESCE(cum_net, 0), 2)                       AS net_invoiced_to_date,
       ROUND(COALESCE(cum_net, 0) - value_received, 2)      AS variance,
       inv_status,
       erp_match_status,
       CASE
         WHEN gr_count = 0 THEN 'no_receipt'
         WHEN ROUND(COALESCE(cum_net, 0), 2) > ROUND(value_received + tolerance, 2)
                           THEN 'price_variance'
         ELSE 'matched'
       END                                                  AS decision
FROM calc;
