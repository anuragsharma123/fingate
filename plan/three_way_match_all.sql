-- Three-way match (order, goods receipt, invoice) for every invoice in the ERP, grouped by PO.
-- Bulk copy of plan/three_way_match.sql: no parameters, one row per non-cancelled invoice.
-- Rules: docs/TOOL_CONTRACT.md 1.5
--   no_po          no po_number, PO missing, or the PO's vendor / company code / currency differ from the invoice's
--   no_receipt     the PO has no goods receipt
--   price_variance net invoiced on the PO so far (not cancelled, up to and including this invoice) > value received + tolerance
--   matched        otherwise
--   tolerance    = max(0.5% of the PO total_amount, 25.00)
-- Invoices on a PO are judged in invoice_id order (the order the ERP posted them).
--
-- Run:
--   sqlite3 -header -column data/erp/arvenza_erp.sqlite < plan/three_way_match_all.sql
--
-- Output: a count of invoices by status, decision and the ERP's stored match_status.
-- For one row per invoice, replace the final SELECT with:
--   SELECT * FROM three_way_match ORDER BY po_number, CAST(invoice_id AS INTEGER);

WITH received AS (
  SELECT gr.po_number,
         COUNT(*)                             AS gr_count,
         SUM(gr.qty_received * pl.unit_price) AS value_received
  FROM goods_receipts gr
  JOIN po_lines pl
    ON pl.po_number = gr.po_number
   AND pl.line_no   = gr.line_no
  GROUP BY gr.po_number
),
inv AS (
  SELECT i.invoice_id, i.invoice_number, i.invoice_date, i.po_number,
         i.vendor_id, i.company_code, i.currency,
         i.amount, i.tax_amount, i.status, i.match_status,
         i.amount - COALESCE(i.tax_amount, 0) AS net,
         SUM(i.amount - COALESCE(i.tax_amount, 0))
           OVER (PARTITION BY i.po_number
                 ORDER BY CAST(i.invoice_id AS INTEGER)
                 ROWS UNBOUNDED PRECEDING) AS cum_net
  FROM invoices i
  WHERE i.status <> 'cancelled'
),
calc AS (
  SELECT inv.*,
         po.po_number IS NOT NULL            AS po_exists,
         po.vendor_id                        AS po_vendor,
         po.company_code                     AS po_company,
         po.currency                         AS po_currency,
         po.total_amount                     AS po_total,
         po.status                           AS po_status,
         COALESCE(r.gr_count, 0)             AS gr_count,
         COALESCE(r.value_received, 0)       AS value_received,
         MAX(0.005 * po.total_amount, 25.0)  AS tolerance
  FROM inv
  LEFT JOIN purchase_orders po ON po.po_number = inv.po_number
  LEFT JOIN received r         ON r.po_number  = inv.po_number
),
three_way_match AS (
SELECT po_number,
       po_vendor, po_company, po_currency,
       ROUND(po_total, 2)                                   AS po_total,
       po_status,
       gr_count,
       ROUND(value_received, 2)                             AS value_received,
       ROUND(tolerance, 2)                                  AS tolerance,
       ROUND(value_received + tolerance, 2)                 AS allowed_net,
       invoice_id,
       invoice_number,
       invoice_date,
       vendor_id                                            AS inv_vendor,
       company_code                                         AS inv_company,
       currency                                             AS inv_currency,
       ROUND(amount, 2)                                     AS inv_gross,
       ROUND(tax_amount, 2)                                 AS inv_tax,
       ROUND(net, 2)                                        AS inv_net,
       ROUND(cum_net, 2)                                    AS net_invoiced_to_date,
       ROUND(cum_net - value_received, 2)                   AS variance,
       status                                               AS inv_status,
       match_status                                         AS erp_match_status,
       CASE
         WHEN po_number IS NULL OR NOT po_exists THEN 'no_po'
         WHEN vendor_id <> po_vendor OR company_code <> po_company OR currency <> po_currency
                                                 THEN 'no_po'
         WHEN gr_count = 0                       THEN 'no_receipt'
         WHEN ROUND(cum_net, 2) > ROUND(value_received + tolerance, 2)
                                                 THEN 'price_variance'
         ELSE 'matched'
       END                                                  AS decision
FROM calc
)
SELECT inv_status, decision, erp_match_status, COUNT(*) AS invoices
FROM three_way_match
GROUP BY inv_status, decision, erp_match_status
UNION ALL
SELECT 'TOTAL', NULL, NULL, COUNT(*)
FROM three_way_match;
