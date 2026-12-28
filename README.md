# Manufacturing ERP (production-style core)

Multi-tenant ERP for a small manufacturer: **buy -> make -> sell -> books**.
FastAPI + SQLAlchemy 2 + PostgreSQL. The full test suite runs on PostgreSQL, with every trigger and constraint live
(locally and in CI); SQLite runs a quick local subset without triggers.

## What the ERP does (Phase 1)
- **Purchasing**: purchase orders with approval (never one's own); goods receipts into a warehouse; supplier bills
  matched to the order and the receipts (three-way match), held for approval beyond the company's price limits; goods
  received not billed (GRNI) and payables reports that equal their accounts.
- **Paying suppliers**: supplier payments (`PV-26-27-000001`) applied to chosen bills or oldest due first, the rest
  kept as the supplier's advance; returns to vendor (`RV-...`) with their debit notes (`DN-...`), which take the bill
  price and its input GST off what is owed.
- **Making**: bills of materials and production orders that take the materials out at their moving-average cost and
  put the output in at what they cost; stock per item and warehouse, with reservations for confirmed sales orders and non-sellable (quarantine)
  warehouses.
- **Order to cash**: sales orders shipped in one or more shipments; one tax invoice per shipment (`INV-26-27-000001`,
  numbered per company and financial year); customer receipts (`RC-...`) applied to invoices, the rest kept as the
  customer's advance and refundable (`RF-...`); sales returns (`SR-...`) with their credit notes (`CN-...`).
- **GST**: an HSN code and rate per item; CGST and SGST, or IGST, by place of supply, frozen on every order, bill,
  invoice and note line; input and output tax accounts and a GST summary that checks each total against its account.
- **Receivables**: AR aging as of any date, per customer and per invoice, also as CSV, equal to receivables and
  customer advances in the books.
- **Books you can trust**: double entry checked by the database; append-only stock ledger, journal and audit log;
  every correction a reversing document, never an edit; business dates in the company's time zone; month-end close
  after checks; idempotency keys on every posting.
- **Reversals in the screens**: a reason, an optional date and one button per document, shown only to someone who
  may reverse it (never their own posting unless an admin), with every refusal explained in plain language.
- **Access**: separate companies on one installation, roles, two-factor sign-in for admins and approvers, rate limits.

## Flow
PO (draft -> approved -> received) -> stock ledger + `Dr Inventory / Cr GRNI`; supplier bill against received lines
`Dr GRNI / Cr AP` (price difference to Purchase Price Variance); supplier payment `Dr AP / Cr Cash`.
Production order (draft -> released -> completed): BOM explosion, shortage check, consume at
weighted-average cost, output finished goods at rolled-up cost.
Sales order (draft -> confirmed -> partially_shipped -> shipped -> invoiced -> paid): confirming reserves each line's
stock at the order's warehouse (409 "Insufficient stock" when what is available, on hand less reserved, is short); each
shipment consumes its lines' quantities from the reservation, `Dr COGS / Cr Inventory`; then `Dr AR / Cr Sales + GST`
(see "GST"), `Dr Cash / Cr AR`. `GET /reports/stock` shows
each item's on hand (`qty`), `reserved` and `available`; production, receipt reversals and every other movement that
takes stock out use only what is available (409). `POST /sales-orders/{id}/cancel` with a `reason` (audited,
`Idempotency-Key`) cancels a draft or confirmed order and releases its reservation, or the unshipped rest of a
partially shipped one (see "Sales invoices"); a shipped order is not cancelled (409): its goods come back by a return.

### Shipments (roadmap 1.3)
- `POST /sales-orders/{id}/shipments` (`sales.write`, `Idempotency-Key`): `{"lines": [{"line_id", "qty"}],
  "warehouse_id"?, "posting_date"?}` ships those quantities of the order's lines (their ids are in the order's `lines`,
  with `shipped_qty` and `to_ship`). 201 with the shipment and the order as it now stands. The order is
  `partially_shipped` until every line is shipped, then `shipped`. 409 "Shipment exceeds the quantity left to ship"
  (`detail`: line, ordered, shipped, to ship); 422 a line not on the order or listed twice. It ships from the warehouse
  the stock is reserved at, today the order's (another one: 409 "This order's stock is reserved at another
  warehouse", `wrong_warehouse`). Exactly its quantities leave the reservation; the rest stays reserved for the order.
- In the UI: "Ship orders" (`sales.write`) lists confirmed and partly shipped orders; the Ship screen
  (`/sales/{id}/ship`) shows each line's ordered, already shipped and to-ship quantities, pre-fills what is left and
  ships from the order's warehouse. The order page shows the same per line and each shipment (posted or reversed).
- `POST /sales-orders/{id}/ship` ships everything still to ship as one shipment (the whole order, or the rest of a
  partially shipped one), as before.
- Each shipment is invoiced on its own (roadmap 1.5, "Sales invoices"); `POST /sales-orders/{id}/invoice` waits for
  the last one (409 "Order is partially_shipped, expected shipped").
- Cost of goods sold, per shipment: each line leaves stock at the item's moving-average cost at that moment, valued to
  the paisa (the last units at a warehouse take all its remaining value). Rule: two partial shipments equal one full
  shipment in stock and GL; their COGS may differ by at most 0.01 per line per extra shipment when the average cost is
  not a whole paisa (4 units worth 0.10: shipping 1 then 2 costs 0.02 + 0.05, shipping 3 at once 0.08), and COGS +
  stock left always equals the value received. GL inventory equals the stock valuation after every shipment.

## GST (roadmap 1.4)
- Tax is per line, in one module (`app/core/gst.py`): taxable value = qty x price to the paisa; when the company's state
  and the place of supply are the same, CGST and SGST (UTGST in a union territory without a legislature) are each
  round(taxable x rate / 200), so always equal; otherwise IGST = round(taxable x rate / 100). Every amount rounds half
  up to the paisa (as a printed invoice and a hand calculation do). A document's amounts are the sums of its lines'.
  Rates are data on the item (0 to 40 %, at most 2 decimals; GST 2.0 from 22 Sep 2025 has 0, 5, 18 and 40 % and
  special rates such as 0.25 and 3 %), never a hard-coded slab list. Prices are exclusive of GST.
- A sales order computes its tax when it is made and freezes it on each line with the item's rate and HSN code then
  (`gst_rate`, `hsn_code`, `taxable_value`, `cgst`, `sgst`, `igst`, `line_total`; the order's `cgst_total`,
  `sgst_total`, `igst_total`, `tax_total`), so a later change to an item never alters it. Its `place_of_supply` is the
  request's (the ship-to state) or the customer's state (422 without either); `supply` is `intra` or `inter`. 409
  "Set the company's GSTIN in company settings first" while the company has none.
- The invoice posts `Dr 1100` the total, `Cr 4000` the net, `Cr 2101 Output CGST`, `2102 Output SGST/UTGST`, `2103
  Output IGST`. Every company has 1401-1403 (Input CGST, SGST/UTGST, IGST) and 2101-2103.
- Orders made before 1.4 (`tax_mode` `flat`) keep the tax computed then at the company's flat rate on the total, with
  no per-line tax, and their invoice posts it to 2100 GST Payable as before.
- A sales order keeps its customer's GSTIN as it was when made (`customer_gstin`; `b2b` true with one): B2B or B2C is
  what the order said, whatever the customer record says later.
- `GET /reports/gst?from=YYYY-MM-DD&to=YYYY-MM-DD` (`reports.read`, both dates included): output tax of the invoices
  posted in the range, per rate, `intra`/`inter` and B2B/B2C (taxable value, CGST, SGST, IGST), with flat-rate orders
  apart (`flat`: taxable and tax, unsplit); input tax of the supplier bills posted in it, less those reversed in it,
  per rate and `intra`/`inter` (bills of unregistered suppliers carry none); `net` per type (output less input: the
  order in which input tax is set off is out of scope); `accounts`, each GST account's movement in the range, and
  `matches`, true when every total equals its account's movement. Its code lives in `app/modules/taxes`, which owns no
  tables and reads through the sales, procurement and finance services.

## Sales invoices (roadmap 1.5)
- A tax invoice is a document: one per shipment, numbered `INV-26-27-000001` per company and Indian financial year
  (16 characters, rule 46; up to 999 999 a year; no gaps: the counter is taken in the posting's transaction), dated
  its posting date, due that date plus the customer's payment terms then. Its lines bill exactly its shipment's lines,
  at the order line's price, with the order line's frozen HSN code and GST rate: each line's tax is
  `app/core/gst.py` on the shipped quantity, and the invoice that completes an order line takes what is left of the
  line's frozen tax, so a line's invoices add up to it exactly. Orders from before 1.4 (flat) are invoiced at their
  own rate, the last invoice taking what is left of the order's net and tax (posted to 2100).
- It keeps the seller (the company's name, address, GSTIN, state) and the buyer (the customer's name, address, GSTIN on
  the order, state) as they were when it was made. It posts its own entry: `Dr 1100` its total, `Cr 4000` its net,
  `Cr 2101 / 2102 / 2103` its CGST, SGST, IGST; its total equals the entry.
- Append-only: the database refuses any UPDATE or DELETE of `invoices` and `invoice_lines`, even for the owner, and
  the app's role has no UPDATE on them; a credit note corrects an invoice (1.7). The database also refuses an invoice
  line that does not bill exactly its posted shipment line of its own order line, a shipment line billed twice, and
  reversing a shipment whose lines are invoiced.
- `POST /sales-orders/{id}/shipments/{shipment_id}/invoice` (`sales.write`, `Idempotency-Key`, optional
  `posting_date`): one posted shipment's invoice, 201 with the invoice and the order as it now stands. 409 "This
  shipment is already invoiced" (`detail`: its `invoice_id` and `number`) or "This shipment is reversed"; another
  order's shipment 404 "Shipment not found". `GET /sales-orders/{id}/shipments` gives each shipment's `invoice_id` and
  `invoice_number` (null while not invoiced).
- `POST /sales-orders/{id}/invoice` invoices a fully shipped order: one invoice per posted shipment not invoiced yet.
- Statuses: an order stays `partially_shipped` (or `shipped`) while some shipments are invoiced and others wait; it is
  `invoiced` once nothing is left to ship and every posted shipment is invoiced, and `paid` once invoiced with nothing
  due (an order at price 0 at once: R25). The order gives `ordered_total` (net plus GST), `invoiced_total` (its
  invoices), `total` (what is invoiced once it has invoices, the ordered total before), `due` (total less paid) and
  `payable` (what a payment can take now: what its invoices leave due, 0 before any); each line `cancelled_qty` and
  `invoiced_qty`. Payments (receipts since roadmap 1.6, below) are taken once an order has
  invoices, up to what they leave due (409 "Payment must be positive and not exceed the amount due"); the database
  holds `paid <= invoiced` and, per line, invoiced <= shipped and shipped + cancelled <= ordered.
- Cancel the rest: `POST /sales-orders/{id}/cancel` on a partially shipped order cancels what is left to ship of each
  line (`cancelled_qty`), releases its reservation and prices the order for what it ships in the end (a line all
  invoiced at what its invoices took, any other on its final quantity, which its last invoice completes), so its
  invoices add up to it. The audit entry gives `scope` ("whole order" or "unshipped rest"), the lines and the amounts
  before and after. The order is then `shipped`, or `invoiced` / `paid` when every shipment is invoiced.
- `GET /reports/receivables` lists every order whose invoices are not fully paid, also while other shipments wait: its
  total is what is invoiced, its invoice date the first invoice's, its due date that of the oldest invoice payments
  have not covered (paid oldest first). `GET
  /sales-orders/{id}/invoices`, `GET /invoices` (`customer_id`, `from`, `to`, paging) and `GET /invoices/{id}`
  (`sales.read`): everything a printed invoice needs. No route changes or deletes an invoice.
- Existing data: every order invoiced before 1.5 got one invoice for its invoice entry, a line per shipment line by
  the rule above, numbered in date order; invoiced orders with nothing due became paid.

## Customer receipts (roadmap 1.6)
- A receipt is money from a customer: numbered `RC-26-27-000001` per company and Indian financial year, dated, with a
  method (`cash`, `bank`, `upi`, `cheque`, `card`, `other`) and an optional reference (UTR, cheque number), applied to
  the customer's invoices by allocations. What no invoice takes is the customer's advance, a liability in `2300
  Customer Advances`. It posts its own entry (`RECEIPT`, ref the receipt): `Dr 1000` its amount, `Cr 1100` what it
  allocates, `Cr 2300` the rest. So `1100` is always what the invoices leave open and `2300` what the receipts leave
  unallocated.
- `POST /receipts` (`finance.write`, `Idempotency-Key`): `{customer_id, amount, method, reference?, receipt_date?,
  allocations?: [{invoice_id, amount}]}`, 201 with the receipt. Without `allocations` it pays the customer's open
  invoices oldest first (due date, then invoice date), only those dated on or before it; `[]` keeps it all as an
  advance. An allocation never takes more than its invoice leaves open (409 "Allocation exceeds the invoice's
  balance", `detail.balance`), the allocations never more than the amount (422), an invoice once per receipt (422),
  and only the customer's own invoices (404 "Invoice not found"; another company's customer 404 "Customer not found").
  A receipt is never dated before an invoice it pays (409 "This receipt is dated before an invoice it pays"), in the
  future or in a closed month, nor before the last posting of an order it pays (409 "This document already has a later
  posting": an order's shipments, invoices and receipts stay in date order, as its payments did).
- What is paid on each invoice is its `invoice_balances` row (invoices never change), locked by whatever allocates to
  it, and the database refuses more than its total; an order's `paid` is what is allocated to its invoices, so its
  status follows (paid = invoiced with nothing due). Receipts of one customer wait for each other (the customer row is
  locked first), so two at once never take the same balance.
- `GET /receipts` (`reports.read`; `customer_id`, `from`, `to`, `status`, paging), `GET /receipts/{id}`: each with
  `allocated`, `unallocated` and its allocations (invoice, order, amount, `kind`, date, `standing`).
- `POST /receipts/{id}/allocations` (`finance.write`, `Idempotency-Key`, optional `{allocations, posting_date}`): applies
  what the receipt keeps as an advance to the customer's invoices, those listed or, without a list, their open invoices
  oldest first; one entry `Dr 2300 / Cr 1100`. 409 "This receipt has nothing left to allocate", "The allocations come to
  more than the receipt has left" (`detail.unallocated`), "Allocation exceeds the invoice's balance", "No open invoice
  of this customer is dated on or before this day", "This receipt is reversed".
- `POST /receipts/{id}/allocations/{allocation_id}/reverse` (`posting.reverse`, a reason, optional `posting_date`):
  takes one allocation off its invoice, back to the receipt's advance (one keyed against the wrong invoice): a new row,
  the exact opposite, once (409 "Already reversed"; an undoing is 404 "Allocation not found"), `Dr 1100 / Cr 2300`;
  never by who made the allocation unless admin. The invoice owes it again and its order follows.
- Invoices (`GET /invoices`, `/invoices/{id}`, `/sales-orders/{id}/invoices`) give `paid`, `balance` and
  `payment_status` (`unpaid`, `partly_paid`, `paid`); `GET /invoices?payment_status=` filters by it (`open`: not fully
  paid). `GET /customers/{id}/open-invoices` (`finance.write`): the customer's invoices not fully paid, oldest first.
- `GET /reports/customer-advances` (`reports.read`): per customer, the posted receipts with something unallocated;
  `total` equals the 2300 balance (`account_balance`, a credit shown positive). `GET /reports/receivables` gives
  `advances` (the same total) and `net` (what is owed less the advances).
- `POST /receipts/{id}/reverse` (`posting.reverse`, a reason, optional `posting_date`): the whole receipt (a bounced
  cheque). Each of its entries is reversed, each standing allocation undone (`receipt_reversal`, the exact opposite),
  so its invoices owe again and its advance is gone; never one's own unless admin, never dated before its last
  posting; 409 "Already reversed". What credit notes gave back to its advance (1.7) moved from 1100 to 2300 in their
  own entries: one more RECEIPT entry, dated with the reversal, moves it back (Dr 2300 / Cr 1100), so 1100 still
  equals what the invoices leave open and 2300 the receipts' advances (R30).
- The order page's payment, `POST /sales-orders/{id}/payments`, is a receipt of the order's customer (method `other`)
  applied to that order's open invoices oldest first, with the same answers as before. `GET /sales-orders/{id}/payments`
  lists the receipts applied to the order (`id`: the receipt's journal entry, as before; `amount`: what it applied to
  this order; `receipt_id`, `number`), and `POST /sales-orders/{id}/payments/{payment_id}/reverse` reverses one that
  pays only this order (409 "This receipt pays other invoices too: reverse it as a receipt").
- The database: `receipt_allocations` is append-only (an undoing is a new row, once, the exact opposite of an
  allocation, of the same receipt and invoice), an allocation applies a receipt to its own customer's invoice dated on
  or before it, a receipt changes only its status (posted to reversed) and what is left unallocated, and a receipt is
  never committed without its journal entry.
- Existing data: every customer payment became a receipt dated and posted by its own `PAYMENT` entry (kept as it is),
  method `other`, numbered in date order, applied to its order's invoices oldest first; a reversed payment is a
  reversed receipt. Out of scope (R28): TDS and TCS deducted by customers and marketplaces, and writing off small
  differences (refunds of advances since 1.7, below).

## Sales returns and sellable warehouses (roadmap 1.7)
- A warehouse is `sellable` (default true; `POST /warehouses` takes it, `PATCH /warehouses/{id}` `{name?, sellable?}`
  changes it, `master.write`, audited). Stock in a warehouse that is not for sale (a returns quarantine: packaged food
  that came back and cannot be resold) is never reserved, confirmed or shipped: creating, confirming or shipping an
  order from it answers 409 "This warehouse's stock is not for sale". A warehouse where orders hold stock cannot be made
  non-sellable (409 "Orders hold stock in this warehouse", `detail.so_ids`). Writing quarantined stock off comes later
  (R29).
- `POST /sales-orders/{id}/shipments/{shipment_id}/returns` (`sales.write`, `Idempotency-Key`): `{lines: [{line_id,
  qty}], reason, warehouse_id?, posting_date?}`, 201 with the return (`SR-26-27-000001`) and the order. Only an invoiced,
  posted shipment of the order (409 "Only an invoiced shipment is returned: reverse a shipment not invoiced yet", "This
  shipment is reversed"); never more than a line shipped less earlier returns (409 "Return exceeds what was shipped",
  `detail` with `shipped`, `returned`, `returnable`). The goods go into `warehouse_id` (default the shipment's; any of
  the company's, sellable or not) at the cost they left with: each line `shipment line value * qty / shipment qty`,
  half up to the paisa, the return that completes a shipment line taking the rest, so a full return brings back
  exactly what left. One entry `Dr 1200 / Cr 5000` (`SO_RETURN`, ref the order), one stock movement per line.
- `GET /sales-orders/{id}/returns`, `GET /sales-returns` (`from`, `to`, `status`, paging), `GET /sales-returns/{id}`;
  order lines and shipment lines give `returned_qty`.
- `POST /sales-orders/{id}/returns/{return_id}/reverse` (`posting.reverse`, a reason, optional `posting_date`): the
  exact opposite movements and entry (a return keyed by mistake); never one's own unless admin; 409 "Already
  reversed".
- The database: `sales_return_lines` is append-only; a trigger checks each line against its posted, invoiced shipment
  (never more than shipped less earlier returns) and its stock movement (into the return's warehouse, the same qty
  and value); a return changes only its status, posted to reversed.

## Credit notes and refunds (roadmap 1.7)
- `POST /sales-orders/{id}/returns/{return_id}/credit-note` (`sales.write`, `Idempotency-Key`, optional `{reason,
  posting_date}`): the return's credit note (`CN-26-27-000001`), one per return (409 "This return already has a credit
  note", `detail` with its id and number; "This return is reversed"), 201 with the order. Each line takes its invoice
  line's taxable value and CGST, SGST and IGST in proportion to the quantity back, half up to the paisa, never more than
  the invoice line has left; the credit note that completes an invoice line takes the rest, so an invoice's credit
  notes add up to it exactly. Seller and buyer as on the invoice. Refused after 30 November following the invoice's
  financial year (CGST Act section 34(2): 409 "Too late for a GST credit note on this invoice", `detail.last_day`).
- One entry (`CREDIT_NOTE`, ref the order): `Dr 4100 Sales Returns` the net, `Dr 2101 / 2102 / 2103` the GST (`2100`
  on a flat invoice); `Cr 1100` what the invoice leaves open, first; the rest is money the customer paid: the invoice's
  allocations are taken off, newest first (kind `credit_note`), back to their receipts' advances (`Cr 2300`), the part
  not needed applied again. The invoice gives `credited`, `balance` = total - paid - credited, `credit_notes`, and
  `payment_status` `credited` once its credit notes give back all of it; the order gives `credited`, and `due` and
  `payable` net of it. A return with a credit note is never reversed (409 "This return has a credit note: it stands").
- `GET /sales-orders/{id}/credit-notes`, `GET /credit-notes` (`customer_id`, `from`, `to`, paging),
  `GET /credit-notes/{id}` (`sales.read`): with the original invoice's number and date, for print.
- `GET /reports/gst` lists credit notes apart (`credit_notes`: rows by rate, supply and B2B/B2C, totals, flat), with
  `output_net` (output less them) and `net` after them; `matches` still checks every total against its account.
- `POST /receipts/{id}/refunds` (`finance.write`, `Idempotency-Key`): `{amount, method, reference?, reason,
  posting_date?}`, gives back part or all of what the receipt keeps as an advance (`RF-26-27-000001`, `Dr 2300 / Cr
  1000`, `REFUND`, ref the receipt): 409 "The refund exceeds the receipt's advance" (`detail.unallocated`), "This
  receipt is reversed"; never by the receipt's own author (403) unless an admin. The receipt gives `refunded` and
  `refunds`; a receipt with refunds is not reversed (409 "This receipt has refunds"). Part of R28; TDS, write-offs and
  marketplace settlements stay open there.
- The database: `credit_notes`, `credit_note_lines` and `customer_refunds` are append-only; triggers check a credit
  note against its own order's invoice and posted return, each line against its invoice line (never more than it has
  left), and a refund against a posted receipt of its customer; CHECKs keep `allocated + credited <= total` per
  invoice, `paid + credited <= invoiced` per order and `unallocated + refunded <= amount` per receipt.

## AR aging (roadmap 1.8)
- `GET /reports/ar-aging` (`reports.read`: admin, accountant), `as_of=YYYY-MM-DD` (default the company's today; a later
  day is 422 "as_of cannot be in the future", `detail.today`), `customer_id` (one customer of the company, otherwise 404
  "Customer not found"), `format=json|csv`. Per customer, sorted by name: their open invoices in buckets of days past
  the due date frozen on the invoice (`not_due` before it, `0_30` from the due date itself to 30 days late, `31_60`,
  `61_90`, `over_90`), `total`, `advances` (what their receipts keep unallocated, beside the buckets, never in one) and
  `net` = total - advances; each invoice with its order, dates, `days_past_due` (negative before its due date),
  `bucket`, `total`, `paid`, `credited` and `open`, oldest due date first. `totals` adds them up; without a customer
  filter, `account_balance` (1100 as of as_of), `advances_balance` (2300) and `matches`: the bucket totals equal 1100
  and the advances 2300.
- As of any past day, from dated append-only rows only (invoices, allocations with their undoings, credit notes,
  receipts, refunds, reversal entries), no snapshot: postings are never dated before a document's last posting or in a
  closed period, so a past day gives what the report said on it. The same few grouped queries whatever the number of
  invoices.
- `format=csv`: `text/csv; charset=utf-8` with a byte order mark, `Content-Disposition: attachment;
  filename="ar-aging-<as_of>.csv"`. Columns `kind` (invoice, advance, total), `customer`, `invoice`, `order`, dates,
  `days_past_due`, `bucket`, one column per bucket (the invoice's open amount in its bucket's), `open`, `advances`.
  Money is plain decimals. Text cells that start with `=`, `+`, `-`, `@`, a tab or a carriage return get a leading
  apostrophe, so a customer named `=HYPERLINK(...)` shows as text in a spreadsheet and never runs (CSV formula
  injection).
- Short payments, TDS and marketplace commissions age as open until write-offs exist (R28). Credit limits and stopping
  supply to customers far past due are not part of it.

## Returns to vendor and debit notes (roadmap 1.9)
- `POST /purchase-orders/{id}/returns` (purchase.write, Idempotency-Key):
  `{lines: [{receipt_line_id, qty}], reason, warehouse_id?, posting_date?}` sends goods back to the supplier against
  the PO's posted goods receipt lines, numbered `RV-26-27-000001` per company and financial year. A line never takes
  more than its receipt line less earlier returns (409, also a database trigger); receipts from before supplier bills
  (payable at receipt) are refused.
- **Stock** leaves from `warehouse_id` (default the receipts' own; any warehouse of the company, a non-sellable
  quarantine too) at that warehouse's moving-average cost, only from available stock (never reserved: 409
  "Insufficient stock").
- **Not billed yet** (each line's quantity is first the PO line's unbilled part): Dr 2200 GRNI at the receipt price
  (the line's share of what is open in GRNI) / Cr 1200 at cost, the difference to 5100 Purchase Price Variance
  (`VENDOR_RETURN`, ref the PO). What may be billed becomes received - returned - (billed - debited).
- **Billed**: the return raises its debit note `DN-26-27-000001` in the same transaction, against the PO's posted bill
  lines newest bill first (409 while the quantity is still on a held bill): Dr 2000 at the bill price plus the input
  GST in proportion (the note completing a bill line takes what is left of it), and beyond what the PO still owes Dr
  1500 Supplier Advances (money the supplier owes back; roadmap 1.10 allocates it) / Cr 1200 at cost / Cr 1401-1403 in
  the bill's CGST/SGST/IGST split, the difference to 5100 (`DEBIT_NOTE`, ref the PO). After 30 November following the
  bill's financial year a line is value-only: it takes only the net amount off and reverses no GST (`gst_reversed`
  false, and the note's `gst_note` says why).
- A supplier is paid at most billed - debited - paid; the payables list shows each bill's `debited`;
  `GET /reports/supplier-advances` lists what suppliers owe back and equals 1500 (`matches`); the GST summary lists
  debit notes (`debit_notes`, `input_net`) and still checks every total against its account.
- Debit notes stand: a return with one, and a bill with one, are not reversed (409). A return without one is reversed
  whole (`POST .../returns/{rid}/reverse`, posting.reverse, never one's own unless admin): its stock comes back at the
  value it left with and GRNI is open again. A receipt with returns is not reversed (409).
- `GET /purchase-orders/{id}/returns`, `GET /vendor-returns/{id}`, `GET /debit-notes`, `GET /debit-notes/{id}` (as
  printed: supplier, company, bills) and `POST /debit-notes/{id}/supplier-credit-note` `{ref}` (finance.write: the
  supplier's own credit note number, recorded once; R31).

## Supplier payments (roadmap 1.10)
- `POST /supplier-payments` (finance.write, Idempotency-Key): `{vendor_id, amount, method, reference?, payment_date?,
  allocations?: [{bill_id, amount}]}`, money paid to a supplier, numbered `PV-26-27-000001` per company and financial
  year. Methods: cash, bank, upi, cheque, card, other. With `allocations` it pays those posted bills of that supplier
  (each up to what it leaves open, in all up to the amount; 409 "Allocation exceeds the bill's balance", a bill not
  posted, or one dated after the payment; 404 another supplier's or company's bill; 422 a bill listed
  twice or allocations over the amount); without, it pays the supplier's open documents oldest due first; `[]` keeps it
  all as an advance. Posts Dr 2000 what it applies / Dr 1500 Supplier Advances the rest / Cr 1000 (`VENDOR_PAYMENT`).
- Each posted bill has its own balance (`bill_balances`: total, paid by allocations, taken off by debit notes); what a
  PO's receipts from before supplier bills (0.2.7) left payable is one more document of that PO. Bills answer `paid`,
  `debited`, `balance` and `payment_status` (unpaid, partly_paid, paid, debited); `GET /reports/payables` lists each
  document's own balance and status, and its total equals 2000.
- `POST /supplier-payments/{id}/allocations` `{allocations?, posting_date?}` applies the advance later (Dr 2000 / Cr
  1500); `POST /supplier-payments/{id}/allocations/{aid}/reverse` takes one allocation off again (Dr 1500 / Cr 2000);
  `POST /supplier-payments/{id}/reverse` reverses a whole payment (a bounced cheque): its bills owe again, its advance
  is gone. Both posting.reverse, never one's own posting unless admin. Allocations are append-only rows.
- A debit note (1.9) takes its share off each bill it debits; where the bill was already paid, what it takes beyond
  what is open goes back from the payments on that bill (newest allocation first) to their advances (1500). A payment
  reversed after that also moves that part back (Dr 2000 / Cr 1500), so 1500 always equals the payments' advances.
- `POST /purchase-orders/{id}/payments` still pays a PO from its page: it is now a payment document of the PO's
  supplier applied to that PO's documents oldest due first; `GET /purchase-orders/{id}/payments` gives each payment's
  `payment_id` and `number`; reversing it there is refused (409) when the payment also pays other documents.
- `GET /supplier-payments` (`?vendor_id=&from=&to=&status=`), `GET /supplier-payments/{id}`,
  `GET /vendors/{id}/open-bills` (finance.write: the New payment screen) and `GET /reports/supplier-advances` (per
  supplier and payment, equal to 1500). TDS on supplier payments and cash refunds of advances: not yet (R32).
- The migration turns every earlier per-PO payment into a payment document applied oldest due first (reversed ones
  reversed on their date) and refuses, changing nothing, data it cannot place.

## Reversals in the screens (roadmap 1.11)
- Every reversible document a screen reads says whether the user reading it may reverse it: `can_reverse` on goods
  receipts (`GET /purchase-orders/{id}/receipts`), supplier bills (`GET /purchase-orders/{id}/bills`), returns to
  vendor (`GET /purchase-orders/{id}/returns`, `GET /vendor-returns/{id}`), supplier payments, customer receipts,
  shipments (`GET /sales-orders/{id}/shipments`), sales returns and production orders (`GET /production-orders`,
  `GET /production-orders/{id}`); `can_take_off` on each allocation of a supplier payment or customer receipt;
  `can_cancel` on `GET /sales-orders/{id}`. The server computes them from the same rules the reversal applies:
  posting.reverse (cancel: sales.write), the document's state (posted, not reversed; no debit or credit note on a
  return or bill; a shipment not invoiced; an order not yet shipped whole) and `identity.may_reverse` (never one's own
  posting unless an admin; a posting with no recorded author only by an admin), which `ensure_may_reverse` also uses.
  What the flag does not foresee (stock used since, a bill or payment on the document) stays the endpoint's 409.
- The screens show a "Reverse…", "Take off…" or "Cancel…" button only when the flag is true. One dialog asks for a
  reason (3 to 500 characters) and an optional date (not for a cancel, which posts nothing), keeps one Idempotency-Key
  per document, reason and date until the server says yes (a retry or double click never reverses twice), reloads the
  page after, and shows every refusal in plain language with the server's own words under it.
- `tests/core/test_reversal_messages.py` collects every 403, 409 and 422 message the reversal, cancel and take-off
  paths raise and fails unless `frontend/src/errors.ts` has a sentence for it.

## Business dates
Every journal entry and stock movement has a business date, `entry_date`: the company's own date when it was posted,
in its time zone (`finance_settings.timezone`, `Asia/Kolkata` unless changed; no endpoint changes it yet), kept apart
from the UTC timestamp `created_at`. A posting at 00:30 on 1 December in India is dated 1 December, though it is still
30 November in UTC. The migration dated existing rows the same way, from their `created_at`, without changing a row
(the append-only triggers stay on). `GET /reports/trial-balance?as_of=YYYY-MM-DD` and
`GET /reports/profit-and-loss?as_of=...` count only the entries dated on or before that day; without `as_of`, all.
No business date comes from the machine's clock or time zone (servers and CI run on UTC): code takes it from
`finance.today` or `finance.posting_date`, a client from `GET /periods` (`today`), and a test
(`tests/core/test_business_date_guard.py`) refuses `date.today()`, a naive `datetime.now()` and the like (R24).

A posting can be dated: PO receive and supplier payment, sales order ship, invoice and payment, and production
complete take an optional `posting_date` (ship, invoice and complete take it as their only body field). Without
it, the posting is dated the company's today. Rules, so that the books as of any date are a real point in their
history (they balance, GL inventory equals the stock value, no stock is negative):
- never after the company's today: 422 "Posting date cannot be in the future" (`detail.today`);
- a document's postings stay in date order (a PO's receipts and payments; a sales order's shipment, invoice and
  payments): 409 "This document already has a later posting" (`detail.last_posting_date`);
- an item's movements at a warehouse stay in date order, whatever the document: 409 "This item already moved at
  this warehouse on a later date" (`detail.item_id`, `warehouse_id`, `last_movement_date`).

The same day is always fine. A refused posting writes nothing. The date is part of the request an
`Idempotency-Key` is bound to. The Excel import's opening stock is dated the day it is loaded.

## Period close
An admin (permission `period.close`) closes the books through a month that has ended:
`POST /periods/{YYYY-MM}/close` closes that month and every earlier one (`closed_through` becomes its last day). It first
runs the pre-close checks as of that day, and refuses with 409 "Pre-close checks failed" (`detail.failed`, and every
check's result in `detail.checks`) unless all pass:
- `trial_balance_balances`: debits equal credits, over the entries dated up to that day;
- `gl_inventory_equals_stock_valuation`: GL inventory (1200) equals the value of the stock movements dated up to that day;
- `stock_ledger_reconciles_to_balances`: the stock balances equal the whole stock ledger (balances keep no history, so
  this one is not as of the day).

The results come back with the close and are stored with it in the audit log. `GET /periods/close-check?through=YYYY-MM`
runs the checks without closing. `POST /periods/{YYYY-MM}/reopen` with `{"reason": ...}` reopens that month and every
later one (the books stay closed through the day before it), the reason kept in the audit log. Closing a month that has
not ended, one already closed, or reopening one that is not closed is a 409. `GET /periods` (`reports.read`) shows the
time zone, the company's today and `closed_through` (null: nothing closed).

No posting may be dated on or before `closed_through`: every kind of posting (receipts, payments, shipments, invoices,
production, the opening stock import) answers 409 "This date is in a closed period" (`detail.closed_through`) and
writes nothing, and database triggers refuse such journal entries and stock movements whatever writes them. A close
waits for the postings in progress, and postings wait for a close in progress (they share a row lock on the company's
`finance_settings`), so none can slip in between; `close-check` holds the same lock while it runs.

## Reversals
A posting made by mistake is undone by a reversal: new stock movements and a new journal entry, each the exact
opposite of one it reverses and linked to it (`reverses_id`), never a change to the posting. Stock, its value and the
books end where they were before it.
- `POST /purchase-orders/{id}/receipts/{receipt_id}/reverse`: one goods receipt. Every `POST .../receive` records one
  (`GET /purchase-orders/{id}/receipts`: number `GRN-00001`, warehouse, posting_date, value, status `posted` or
  `reversed`, who received it, and per line the PO line, item, qty and value). Its stock goes back out at the value it
  came in with, its entry is reversed (`Dr GRNI / Cr Inventory`), its quantities count as not received and the PO
  is approved or partially received again. Only if none of a received item has left that warehouse since, except by
  movements since reversed: then stock, its value and the average cost end exactly as if the receipt had never been
  posted. Otherwise 409 "Stock from this posting may already have been used" (`detail`: item and warehouse); a return
  to the vendor (roadmap 1.9) will correct that. 409 "Reverse the supplier bills first" if a line would keep more
  billed than received. A receipt from before supplier bills (`payable_at_receipt`, it credited AP) reverses
  `Dr Payables / Cr Inventory`: 409 "Reverse the supplier payments first" if the PO would be paid more than it then
  owes. Receipts made before these records existed are not listed and not reversed.
- `POST /purchase-orders/{id}/bills/{bill_id}/reverse`: one posted supplier bill, with the exact opposite entry
  (`Dr AP`, `Cr GRNI`, the price variance back); its quantities can be billed again and its invoice number is free.
  Neither who entered nor who approved it may reverse it (unless an admin). 409 "Reverse the supplier payments first"
  if the PO would then be paid more than it owes; 409 for a held or rejected bill.
- `POST /sales-orders/{id}/shipments/{shipment_id}/reverse`: one shipment. Its stock comes back at the cost it left
  with, its COGS entry is reversed and its quantities are reserved again and count as not shipped; the order is
  `partially_shipped`, or `confirmed` when no shipment stays posted, and can ship again. Only a shipment not invoiced:
  an invoiced one needs a credit note (roadmap 1.7), 409 "This shipment is invoiced: it needs a credit note (roadmap
  1.7)" (an order invoiced in full: "Order is invoiced, expected shipped"). Any other id is 404
  "Shipment not found", a reversed one 409 "Already reversed". `POST /sales-orders/{id}/shipment/reverse` reverses the
  order's one shipment; with more than one, 409 "This order has more than one shipment: reverse each one by its id"
  (`detail.shipment_ids`). Every shipment is recorded (roadmap 1.3;
  `GET /sales-orders/{id}/shipments`: number, warehouse, posting_date, value (its cost of goods sold), status `posted`
  or `reversed`, who posted it, and per line the order line, item, qty and value); shipments posted before these
  records existed were recorded by the migration. Shipment numbers run per company and Indian financial year (April
  to March): `SH-2026-27-00001`, at most 16 characters, without gaps (a refused posting uses no number).
- `POST /production-orders/{id}/completion/reverse`: the components come back at the cost they left with, the finished
  goods go back out at the cost they came in with (same rule as a receipt: none of them may have left that warehouse
  since, else 409), and the order is `released` again and can be completed again.
- `POST /sales-orders/{id}/payments/{payment_id}/reverse` and `POST /purchase-orders/{id}/payments/{payment_id}/reverse`:
  one customer or supplier payment (`Dr Receivables / Cr Cash`, or `Dr Cash / Cr Payables`); the amount is owed again
  and a paid order is invoiced again. `GET /sales-orders/{id}/payments` and `GET /purchase-orders/{id}/payments` list
  them (id, posting_date, amount, reversed); any other id is 404 "Payment not found", a reversed one 409 "Already
  reversed". A journal entry records who posted it since 0.2.6; a payment from before that only an admin reverses.
  A customer payment is a receipt since 1.6: reversing it reverses the receipt (`POST /receipts/{id}/reverse`).

Body `{"reason": ..., "posting_date"?: ...}`; the reason is kept in the audit log with the value and the date. A
reversal is dated like a posting: never in the future (422), never in a closed period (409; a posting in a closed month
is reversed in an open one, the original stays where it is), never before the document's last posting (409), and in
date order per item and warehouse. Only an admin or an accountant reverses (`posting.reverse`), and only an admin
reverses a posting they made themselves: anyone else gets 403 "You cannot reverse your own posting". `Idempotency-Key`
as for postings. Nothing is reversed twice and a reversal is never reversed (post again instead): the services refuse
it (409), and the database refuses a second reversal (unique `reverses_id`) and any reversal that is not the exact
opposite of what it reverses, is dated before it or reverses a reversal (triggers; a journal entry with its lines when
the transaction commits).

## Supplier bills (three-way match: PO, receipt, bill)
A receipt owes the supplier through GRNI (`Dr Inventory / Cr 2200 Goods Received Not Invoiced`, at the PO price); a
supplier bill against the PO's received lines moves it to payables, and only billed, unpaid amounts are paid.
- `POST /purchase-orders/{id}/bills` (`finance.write`: admin, accountant; `Idempotency-Key`):
  `{vendor_ref, bill_date, due_date?, lines: [{line_id, qty, unit_price}], posting_date?}`, answers 201 with the bill
  (`BILL-00001`). `GET /purchase-orders/{id}/bills` (`purchase.read`) lists them with their lines.
- GST (roadmap 1.4): each line may give `gst_rate`, the rate on the supplier's invoice (default the item's; a supplier
  without a GSTIN charges none: 0 by default, another rate is a 422 "An unregistered supplier charges no GST"). The
  line's `value` is net; its `cgst`, `sgst` (same state as the company) or `igst` (another state) and the bill's
  `net_total`, `tax_total`, totals per type and `supply` come from `app/core/gst.py`. The bill's `value` is what is owed:
  net + tax. Posting: `Dr 2200 GRNI` (the received value), `Dr/Cr 5100` the variance (net amounts only), `Dr 1401 Input
  CGST`, `1402 Input SGST/UTGST`, `1403 Input IGST`, `Cr 2000 AP` net + tax. Receipts, GRNI and inventory stay net.
  `POST /purchase-orders/{id}/bills/preview` (`finance.write`; the same lines) answers the bill as it would be, its tax
  and whether it would be held, writing nothing: to match the supplier's printed total before saving (a supplier that
  rounds tax on its total can differ by a paisa: R27). Bills from before 1.4 carry no GST.
- Quantity: a line takes at most its PO line's received, unbilled quantity, held bills included; more is a 409 "Bill
  exceeds received, unbilled quantity" (`detail`: line and billable quantity), never held.
- Price: a line's unit price may differ from the PO price by at most `bill_price_tolerance_pct` (default 2%) and the
  line's difference (price difference times quantity) by at most `bill_price_tolerance_amount` (default 500.00), up or
  down (`/company/settings`). Within both on every line, the bill posts at once: `Dr GRNI` at the received value being
  billed (a line's share of what is open in GRNI; the bill that takes a line's last open quantity clears all of it),
  `Cr AP` at the bill amount, the difference `Dr` or `Cr 5100 Purchase Price Variance`. Inventory keeps the PO price,
  so GL inventory still equals the stock value. Beyond either limit on any line, the whole bill is `held` (each line
  says why in `held_for`: `price_pct`, `price_amount`); it posts nothing and its quantities are taken meanwhile.
- A held bill is decided by `purchase.approve` (admin, approver), never on one's own bill unless admin (403 "You
  cannot approve your own bill"): `POST /purchase-orders/{id}/bills/{bill_id}/approve` (optional `{posting_date}`)
  posts it as above, the whole difference to Purchase Price Variance; `.../reject` (`{reason}`, audited) posts nothing
  and frees its quantities and invoice number for a corrected bill. Only a held bill is approved or rejected (409).
  A posted bill is corrected by reversing it (see Reversals) and entering it again.
- `vendor_ref` is the supplier's invoice number as entered (1-50 characters); it is compared upper case without
  spaces, dashes, dots and slashes, and a supplier has one live (held or posted) bill per number: 409 "This supplier
  bill is already recorded" (`detail`: that bill). `bill_date` is the supplier's invoice date (not after the
  company's today); `due_date` defaults to it plus the supplier's `payment_terms_days`, and is never before it.
- Payments: `POST /purchase-orders/{id}/payments` up to `billed - paid` (the PO's `billed`: posted bills, and receipts
  from before bills). Receipts posted before bills existed credited AP: the migration counted them as billed at their
  received value, so they stay payable as before and their quantity is not billed again.
- `GET /reports/grni` (`reports.read`): goods received and not yet billed by a posted bill, per vendor, PO and line
  (open quantity and value), with `total` and `account_balance` (the 2200 balance, owed: credit minus debit); the two
  are equal.
- `GET /reports/payables` (`reports.read`): what is owed to suppliers per document: posted bills, and per PO what its
  receipts from before bills still owe (`kind` `received_before_bills`, dated by its first receipt, due that plus the
  supplier's payment terms), with date, due date, days overdue (as of the company's today), amount, paid and open,
  most overdue first. Payments are recorded per PO, so they are applied to its oldest-due documents first (choosing
  the bill: roadmap 1.10). `total` equals `account_balance` (the 2000 balance, owed).
- `GET /supplier-bills` (`purchase.read`; `status` held, posted, rejected or reversed; `limit`/`offset`): bills of every
  PO, newest first, with the PO's number and vendor's name; `?status=held` is the approvers' queue.

## Guarantees (each has a test)
- Append-only `stock_ledger`; `stock_balances` must reconcile to it (`/reports/stock-ledger/reconcile`).
- Stock can never go negative (409 + full rollback, plus a DB CHECK constraint).
- Reserved stock (append-only `stock_reservations`) stays between 0 and what is on hand (a DB CHECK, and a trigger
  for each order line); confirming two orders for the last unit at once gives one 200 and one 409.
- Journal entries must balance or the transaction fails; trial balance totals match.
- `Idempotency-Key` header on posting endpoints: retries do not double-post.
- Tenant isolation on every query; RBAC; approval threshold; no self-approval of POs.
- Audit log of every state change.
- Nothing is posted into a closed period (409; database triggers refuse such rows too), and a month closes only when
  its books balance, GL inventory equals the stock valuation and the stock ledger reconciles.
- A reversal restores stock, value and books exactly; nothing is reversed twice; nobody but an admin reverses their own
  posting (database triggers check every reversal row and entry too).

## Security hardening (red-teamed: 61 attacks, all blocked; see redteam_probe.py)
- `python redteam_probe.py` (CI runs it; it must end "SUMMARY: 0 of 41 probes succeeded as attacks") signs up its own
  companies on a throwaway SQLite database in production mode. Attacks 37-41 (roadmap 1.4): GST rates of -1, 41 or 3
  decimals, a GSTIN with a wrong check character, changing another company's item or partner, changing an item's rate
  without `master.write`, and reading another company's GST summary are all refused.
- Every referenced item/warehouse/vendor/customer is checked against the caller's tenant.
- App refuses to start with a missing/default/short `SECRET_KEY` (any environment).
- Login: bcrypt check always runs (no timing leak), lockout per email from one IP (`RATE_LOGIN_EMAIL_IP`, 5 per
  15 min) so a stranger cannot lock the owner out, plus per-IP (`RATE_LOGIN_IP`, 20) and a higher per-email ceiling
  across all IPs (`RATE_LOGIN_EMAIL`, 50); limits are shared by every worker through Redis (`RATE_LIMIT_BACKEND`,
  see "Rate limits"; 503, never unlimited, when it is down). An attempt is checked and counted in one atomic step
  against all its limits, so a burst of parallel guesses gets no more than the limit (R22). 72-byte password cap,
  case-insensitive emails; self-service signup is off unless `ALLOW_SIGNUP=true` (any `ENV`) and rate limited.
- Idempotency keys are bound to user + request body. Document rows are locked (`FOR UPDATE`) and
  re-read before every state change. PO approval limit is cumulative per vendor over 24h.
- Supplier bills: entered only by finance (`finance.write`), never above the received, unbilled quantity; a price
  beyond the company's limits holds the bill for an approver, who may not approve a bill they entered; a supplier's
  invoice number is recorded once (compared without case, spaces or punctuation); suppliers are paid only what they
  billed.
- Stock value is kept at 2 dp, so the GL inventory account always equals the stock valuation.
- Size limits on lines, zero-price control, security headers (a strict Content-Security-Policy among them: the UI
  runs only its own script and style files, R14), API docs off in production.
- Request bodies: at most `MAX_BODY_BYTES` (default 1 MiB; 6 MiB under `/imports/`), refused with 413 before they
  are read. A request without a valid token gets 401 before its body is read or parsed.
- Password reset by email (`POST /auth/password-reset/request`, then `/confirm` with the token and the new password):
  the request always gets the same 202, given before any lookup, and the link is made and emailed after it (a
  background task), so neither the answer nor its timing shows whether an address has an account. The link
  (`PUBLIC_URL/app/#/reset-password?token=...`, the token in the fragment, which browsers never send to a server)
  works once, for 30 minutes, for an active user; only a SHA-256 of the token is stored. Every bad link gets the
  same 400. Limits per hour: 5 requests per address from all IPs (`RATE_RESET_EMAIL`), 20 per IP
  (`RATE_RESET_IP`, also the cap on failed confirms from one IP). A reset ends every session that began before it
  (tokens carry their issue time; `users.password_changed_at`), lifts the login lockout from that IP, and is in the
  audit log with the request. With `EMAIL_BACKEND=disabled` the request answers 503.
- Sessions: each login starts one (`login_sessions`), at most `SESSION_MAX_DAYS` long (7). Every access token
  (`TOKEN_MINUTES`, 15) names its session and works only while it is active, checked on every request, so ending a
  session takes effect at once. `POST /auth/logout-all` ends all of the caller's sessions; deactivating a user or
  resetting a password ends theirs. The role always comes from the user row, never from the token.
- Refresh tokens: login also sets `erp_refresh`, an httpOnly, `SameSite=Strict` cookie sent only to `/auth/*`
  (`Secure` in production) and never put in a response body; only its SHA-256 is stored. `POST /auth/refresh` swaps
  it for a new access token and a new refresh token, and it is used up. An unused one lasts `REFRESH_IDLE_HOURS` (12),
  never past its session. A used one presented again within `REFRESH_REUSE_GRACE_SECONDS` (10, at most 60) of its
  rotation gets the same pair back (a lost response, two tabs at once): the successor is an HMAC of it under a key
  from `SECRET_KEY`, so nothing reversible is stored. Any other reuse is theft: the whole session ends, and it is in
  the audit log. `POST /auth/logout` ends this device's session. Refresh and logout need an `X-Requested-With`
  header (CSRF); with `CORS_ORIGINS` set, credentials are allowed for those origins only (`*` refuses to start).
- Two-factor authentication (TOTP, any authenticator app): see "Two-factor authentication". The secret is stored
  encrypted (AES-256-GCM under `MFA_ENCRYPTION_KEY`), backup codes as SHA-256 only; a code works once, and failed
  codes are rate limited per user and per IP.

## Database (PostgreSQL 16 in production; SQLite only for fast tests/dev)
Verified on real PostgreSQL 16: the whole suite runs there (CI too), incl. an 8-thread double-ship race and a
concurrent-approval race:
- **Tenant-safe keys:** every reference is a composite FK `(tenant_id, id)`, so the database itself refuses
  a row that points at another tenant's data.
- **Append-only tables** (stock ledger, stock reservations, journal, audit log): triggers reject UPDATE/DELETE/TRUNCATE, even for the owner.
- **Balanced books enforced in the DB:** a deferred trigger rejects any journal entry where debits != credits.
- **Indexes** on all child-table keys and the hot status/vendor/audit filters; JSONB for audit/idempotency payloads.
- **Least-privilege runtime role** (`db/roles.sql`): the API cannot DELETE, TRUNCATE, alter schema, or UPDATE append-only tables.
  In production the API refuses to start if its role is a superuser, owns the tables or is a member of their owner.
- **Backups:** `scripts/backup.sh` (pg_dump + checksum + retention) and `scripts/restore_test.sh`, which restores
  into a scratch DB and checks journals balance, balances == ledger, no negative stock, GL == stock value.
  A tampered or silently corrupted backup fails verification. Both stop before doing anything if `pg_dump` or
  `pg_restore` is newer than the server (newer tools write what an older server cannot load): put the server's own
  client tools first on `PATH` (Debian/Ubuntu: `/usr/lib/postgresql/16/bin`).
- **Migrations:** `alembic upgrade head` (PostgreSQL). The hardening migration back-fills tenant ids and REFUSES to run
  (rolling back fully) if existing data already crosses tenants. `alembic check` confirms models == migrations.
- Housekeeping (`python -m app.maintenance`, as the DB owner): see Operations.

## Run
    pip install -r requirements-dev.txt                          # pinned; requirements.txt is runtime only
    export ENV=dev                                               # default is production (docs off)
    # On PostgreSQL, in every mode, the API starts only on a database at the Alembic head (`alembic upgrade head` as
    # the owner first); it never builds tables itself. SQLite (quick local runs) is built at startup in dev.
    export ALLOW_SIGNUP=true                                     # only to sign companies up from the UI/API locally
    pytest -q -n auto                                            # SQLite (fast); Postgres tests skip
    TEST_DATABASE_URL=postgresql+psycopg2://u:p@localhost/erp_test pytest -q -n auto   # full suite on PostgreSQL
    # add TEST_REDIS_URL=redis://:<password>@127.0.0.1:<port>/0 for the Redis rate limiter's tests (they skip without
    # it); a throwaway server: see "Rate limits"
    export SECRET_KEY=$(openssl rand -hex 32) POSTGRES_PASSWORD=$(openssl rand -hex 16) APP_DB_PASSWORD=$(openssl rand -hex 16)
    export MFA_ENCRYPTION_KEY=$(openssl rand -hex 32)            # back it up: see "Two-factor authentication"
    export EMAIL_BACKEND=disabled                                # or smtp with its settings: see "Email"
    export REDIS_PASSWORD=$(openssl rand -hex 32)                # the rate limits' Valkey: see "Rate limits"
    export TLS_CERT_FILE=/path/fullchain.pem TLS_KEY_FILE=/path/privkey.pem   # required: see "Behind the proxy" below
    docker compose up --build    # migrate: alembic as the owner; roles: db/roles.sql as the owner; then the API as erp_app,
                                 # reached only through the proxy on https://<host> (HTTPS_PORT, default 443)
    docker compose exec api python -m app.bootstrap "Company" admin@example.com 'long-password' <GSTIN>   # first admin
    # (they set up two-factor at their first sign-in; see "Two-factor authentication")
    # Without compose: as the owner run `alembic upgrade head` and
    #   psql -X -v ON_ERROR_STOP=1 -v app_password="$APP_DB_PASSWORD" -f db/roles.sql -d "$OWNER_URL"
    # then start the API with DATABASE_URL=postgresql+psycopg2://erp_app:...; it refuses to start as the owner.
    # post-deploy smoke test over HTTP, standard library only (it also runs inside the API image): an admin of a company
    # kept for it, with two-factor on under SMOKE_TOTP_SECRET (create it once with app.bootstrap and
    # BOOTSTRAP_TOTP_SECRET: see "Two-factor authentication"); every run adds its own items and documents there
    API_URL=https://... SMOKE_EMAIL=... SMOKE_PASSWORD=... SMOKE_TOTP_SECRET=... python scripts/smoke_e2e.py
    PG_URL=... ./scripts/backup.sh && PG_ADMIN_URL=... ./scripts/restore_test.sh <dump>   # nightly + verify
    ./scripts/ci_docker.sh       # the whole stack built and checked end to end, as CI's docker job (see below)

### Behind the proxy (`deploy/nginx.conf.template`)
Compose publishes only the proxy (nginx, unprivileged image); the API, PostgreSQL and Valkey have no published port.
- TLS: the proxy serves `TLS_CERT_FILE` (the full chain) and `TLS_KEY_FILE`, PEM, mounted read-only; compose will not
  start without them. The key must be readable by the proxy's user (uid 101), e.g. `chmod 640` with group 101 or a copy
  made for it. TLS 1.2 and 1.3 only. `HTTPS_PORT` (default 443) and `HTTP_PORT` (default 80) are the host ports.
- HTTP only redirects to HTTPS (301, same path and query). The proxy adds `Strict-Transport-Security: max-age=31536000`
  (a year; not `includeSubDomains` or preload, which would bind other hosts of the domain) and passes the API's own
  security headers through unchanged (nosniff, `X-Frame-Options: DENY`, `no-store`, `no-referrer`, the
  Content-Security-Policy); its own 413 and 503 answers carry the same.
- Request bodies: the same limits as the app (R2), refused by the proxy before the API sees the request, with the app's
  answer `413 {"detail": "Request body is too large"}`: `MAX_BODY_BYTES` (default 1 MiB; compose gives the same value
  to the proxy and the API) and 6 MiB under `/imports/` (the 5 MB Excel file plus form overhead). Bodies are read whole
  by the proxy first, declared or chunked.
- Client IPs (per-IP rate limits): the proxy sends the connecting address as `X-Forwarded-For`, replacing any value the
  client sent, and the API trusts that header only from the proxy's fixed address (`FORWARDED_ALLOW_IPS`, set by
  compose; the `edge` network gives other containers addresses from a range that excludes it). PostgreSQL and Valkey
  are on an internal network the proxy cannot reach.
- Each request gets the proxy's `X-Request-ID`, logged as `rid=` by the proxy and the API. While the API is down or
  restarting, the proxy answers `503 {"detail": "Temporarily unavailable; try again shortly"}`, within 5 seconds (its
  connect timeout to the API).
- `./scripts/ci_docker.sh` (CI's docker job; locally with Docker and bash, Git Bash on Windows) builds the image, starts
  the stack as a throwaway compose project with secrets and a self-signed certificate made for that run, checks all of
  the above (non-root API and proxy, `SELECT current_user` is `erp_app`, nothing but the proxy published, redirect,
  HSTS, TLS 1.1 refused, oversized bodies never reaching the API, a client's `X-Forwarded-For` ignored), runs the smoke
  test through the proxy and the rate-limit checks, and removes the project, its volumes and images. Not while another
  stack from this compose file is up (the `edge` network's subnet is fixed); ports `HTTPS_PORT`/`HTTP_PORT`, default
  18443/18080.

### Try it locally on Windows (PowerShell)
A demo company on your own PostgreSQL, with the API serving the built UI (port 8001 here, as 8000 is often taken; the
invitation links use `PUBLIC_URL`). Once, in the repository folder:

    pip install -r requirements-dev.txt
    cd frontend; npm ci; npm run build; cd ..
    psql -c "CREATE DATABASE erp_demo" -d "postgresql://postgres:YOUR_PG_PASSWORD@localhost:5432/postgres"

Then, in one PowerShell window (the settings last as long as the window):

    $env:ENV = "dev"
    $env:DATABASE_URL = "postgresql+psycopg2://postgres:YOUR_PG_PASSWORD@localhost:5432/erp_demo"
    $env:SECRET_KEY = python -c "import secrets; print(secrets.token_hex(32))"
    $env:MFA_ENCRYPTION_KEY = python -c "import secrets; print(secrets.token_hex(32))"
    $env:EMAIL_BACKEND = "outbox"; $env:RATE_LIMIT_BACKEND = "memory"; $env:PUBLIC_URL = "http://localhost:8001"
    python -m alembic upgrade head
    python -m app.bootstrap "Demo Foods" admin@example.com "demo-password-1" 27AAPFU0939F1ZV   # a sample GSTIN
    python scripts/make_sample_import.py "$env:TEMP\sample_import.xlsx"
    python -m uvicorn app.main:app --port 8001

Open http://localhost:8001/app/ and sign in as `admin@example.com` / `demo-password-1`: an admin sets up two-factor
first (scan the QR code with an authenticator app, enter its code, keep the backup codes). Then Home -> Import: choose
`%TEMP%\sample_import.xlsx`, check, import: three items (steel, bolts, a widget with its bill of materials), a vendor, a
customer, the Main godown and opening stock worth 1200.00. From there: a purchase order (approve, receive, bill, pay),
a production order (widgets from steel and bolts), a sales order (confirm, ship, invoice, get paid), the reports.
- Without a phone app: before `app.bootstrap`, set
  `$env:BOOTSTRAP_TOTP_SECRET = python -c "import base64, secrets; print(base64.b32encode(secrets.token_bytes(20)).decode())"`;
  the admin starts with two-factor on, and in that window
  `python -c "import os, sys, time; sys.path.insert(0, 'scripts'); import smoke_e2e as s; print(s.totp(os.environ['BOOTSTRAP_TOTP_SECRET'], time.time()))"`
  prints the current code.
- Other roles: invite them on the Users page. With `EMAIL_BACKEND=outbox` the email is kept in the database:
  `psql -t -c "SELECT to_address, body FROM email_outbox ORDER BY id DESC LIMIT 1" -d "postgresql://postgres:YOUR_PG_PASSWORD@localhost:5432/erp_demo"`,
  then open its link in a private window (one browser profile holds one sign-in) and choose a password.
- To restart the API later, set the same `SECRET_KEY` and `MFA_ENCRYPTION_KEY` again (print them with `$env:SECRET_KEY`
  in the first window, and keep them private): under new keys the two-factor secrets cannot be read. To start over:
  `psql -c "DROP DATABASE erp_demo WITH (FORCE)" -d "postgresql://postgres:YOUR_PG_PASSWORD@localhost:5432/postgres"`.

Tests run in parallel with `-n auto` (pytest-xdist, one worker per CPU; plain `pytest` runs them in one process).
Each worker has its own databases, cloned per test from its own migrated template. A test that measures time is
marked `@pytest.mark.alone`: it waits for the running tests to end and no other test starts until it is done.
Tests that change something shared by the whole server (the `erp_app` role) share an `xdist_group`, so they run on
one worker, one after another.

## Rate limits
Sign-in, two-factor codes, signup and password reset are rate limited (limits in "Security hardening"). An attempt
is checked and counted in one atomic step against all its limits, so a burst of parallel requests gets no more
than the limit (R22); only failures count, except signup and reset requests. Where the counts are kept is chosen
by `RATE_LIMIT_BACKEND`, checked when the API starts (it refuses to start with settings that do not add up):
- `memory`, the default outside production: in the API process. Right for one worker only: N workers or instances
  allow N times the attempts, and a restart forgets them. Allowed in production only when set explicitly, and then
  logged at startup ("run a single worker").
- `redis`: in Redis or Valkey at `REDIS_URL` (`redis://` or `rediss://`; it carries the password, so it lives in
  `.env` and never appears in logs or the settings' repr), shared by every worker and instance: one combined limit.
  Each counter is a key that holds at most its limit of attempts and expires with its window; key names are HMACs
  of the counter names (no email or IP address in Redis), under `RATE_LIMIT_PREFIX` (default `erp:rl:`, so two
  deployments can share one Redis). Every call has 0.5 s and is not retried. **If Redis cannot be reached, the
  limited endpoints answer 503** "Temporarily unavailable; try again shortly" (never unlimited); everything else,
  signed-in work and session renewal included, goes on. The API starts while Redis is down and says so in its log.
  It logs a warning, without any key, when Redis memory use passes 80% of `maxmemory` (checked at most once a
  minute), so a flood of keys shows before Redis has to evict counters.

In production `RATE_LIMIT_BACKEND` must be set. Compose runs `redis`: Valkey 9.2 (`valkey/valkey:9.2-alpine`, the
BSD-licensed fork of Redis, same protocol and client), with `REDIS_PASSWORD` (required), no published port, no
persistence (counters only: a restart forgets them), and `maxmemory 128mb` with `allkeys-lru`, so past it the least
recently used counters go, as the in-process limiter drops its oldest keys past its cap; the API's warning at 80%
comes first. The API waits for it to be healthy. Its tests run against a real server when `TEST_REDIS_URL` is set
(CI runs a Valkey service); locally, a throwaway one:

    docker run -d --rm --name erp-test-valkey -p 127.0.0.1:6390:6379 \
      -e VALKEY_EXTRA_FLAGS="--requirepass <password> --save '' --maxmemory 128mb --maxmemory-policy allkeys-lru" \
      valkey/valkey:9.2-alpine
    TEST_REDIS_URL=redis://:<password>@127.0.0.1:6390/0 TEST_DATABASE_URL=... pytest -q -n auto
    docker stop erp-test-valkey

## Email
Code sends email through one sender (`app/core/mail.py`), chosen by `EMAIL_BACKEND`:
- `outbox`, the default outside production: emails are saved in the `email_outbox` table and never sent. An admin
  reads their own company's at `GET /dev/outbox` (`?to=`, `?limit=`). Not allowed in production, where the route does
  not exist either.
- `smtp`: sent through `SMTP_HOST`, as `SMTP_FROM` (e.g. `ERP <no-reply@example.com>`), encrypted with `SMTP_TLS=starttls`
  (default, port 587) or `ssl` (port 465), or `SMTP_PORT`; there is no plain-text mode, and the server's certificate is
  checked. `SMTP_USERNAME` and `SMTP_PASSWORD` log in, when set (both or neither). Links in emails start with
  `PUBLIC_URL`, where users open the UI (https in production).
- `disabled`: nothing is sent, features that need email answer 503, and the API logs a warning at startup.

Emails sent: password reset links (30 minutes) and invitations (72 hours); both are links that work once, with only a
SHA-256 of the token in the database and the token in the URL fragment (never sent to a server).

In production `EMAIL_BACKEND` must be set: the API refuses to start without it, with `outbox`, or with `smtp` and a
missing or invalid setting. Keep the values in `.env` next to `docker-compose.yml` (git-ignored, and `.dockerignore`
keeps every `.env` out of the image); compose passes them to the API.

## Two-factor authentication
Codes from any authenticator app (TOTP, RFC 6238: SHA-1, 6 digits, 30 seconds), plus 10 backup codes. Required for
the `admin` and `approver` roles; optional for the others.
- An admin or approver without it gets no session: `POST /auth/login` answers `{"mfa": "enrol", "mfa_token": ...}`,
  `POST /auth/login/enrol` with that `mfa_token` answers a new secret and its `otpauth://` URI, and
  `POST /auth/login/enrol/confirm` with a code from the app turns it on and starts the session; its answer carries
  the 10 backup codes, shown this once. Every request also checks that an admin's or approver's session was opened
  with a code (`login_sessions.mfa`): one opened before two-factor was required, or of a user whose role became
  admin, answers 401 "Two-factor authentication required; sign in again", and its refresh token ends it. They cannot
  turn two-factor off (403).
- Lost phone and backup codes: an admin resets the user's two-factor (`POST /users/{id}/mfa/reset`, not their own;
  in the audit log). The user's sessions end and they set it up again (at their next sign-in, for admins and
  approvers). With no other admin, or after losing `MFA_ENCRYPTION_KEY`, the DB owner runs
  `docker compose run --rm migrate python -m app.maintenance reset-mfa <email>` (audited, "by": "app.maintenance").
- Turning it on, signed in: `POST /auth/mfa/setup` answers a new secret and its `otpauth://` URI (for a QR code);
  `POST /auth/mfa/confirm` with a code from the app turns it on and answers the 10 backup codes, shown this once. A
  setup not confirmed within 15 minutes must start again. `GET /auth/mfa` says whether it is on and how many backup
  codes are left; `POST /auth/mfa/disable` with a code turns it off.
- Signing in with it on takes two steps: `POST /auth/login` with the password answers
  `{"mfa": "code", "mfa_token": ..., "expires_in": 600}` and no session; `POST /auth/login/code` with that
  `mfa_token` and a code (from the app, or a backup code) starts the session. The `mfa_token` lasts 10 minutes, is
  signed with a key of its own (it never passes as an access token), and stops working after a password change or a
  deactivation. A password reset leaves two-factor on.
- A code works once: one for the same or an earlier 30-second step than the last one accepted is refused, and each
  backup code works once (its use is in the audit log, with how many are left). Codes from the previous and next
  step are accepted (clock drift). Failed codes per 15 minutes: 5 per user from anywhere (`RATE_MFA_USER`), 20 per
  IP (`RATE_MFA_IP`); a right code does not reset them. Turning it on or off is in the audit log.
- `MFA_ENCRYPTION_KEY` (64 hex characters: `openssl rand -hex 32`) encrypts the secrets: required in every
  environment (the API, the migrate service and app.maintenance refuse to start without it, or with the
  `SECRET_KEY` value). Keep it in `.env` and back it up apart from the database dumps: without it no stored secret
  can be read. Each secret is stored as `v1:<key id>:...`, the key id being 8 hex characters derived from the key.
- Rotating the key: put the new key in `MFA_ENCRYPTION_KEY` and the previous one in `MFA_ENCRYPTION_KEYS_OLD`
  (comma-separated if several; these only decrypt), restart, then run
  `docker compose run --rm migrate python -m app.maintenance rotate-mfa-key`. It re-encrypts every secret with the
  current key and prints how many; it exits 1 and names the users whose secret no configured key opens. Once it
  reports none, remove the old keys from `MFA_ENCRYPTION_KEYS_OLD`. Backup codes are plain hashes and need no key.
- The smoke test's admin (`scripts/smoke_e2e.py`) signs in with codes it computes from `SMOKE_TOTP_SECRET`, its
  base32 TOTP secret. The value is never committed: locally it is only in `.env` (git-ignored); CI's docker job
  (`scripts/ci_docker.sh`) generates it in each run, with every other secret of that run, so CI needs no repository
  secret. A code works once, so
  a run within the same 30 seconds as the previous one waits for the next code. `SMOKE_TOTP_SECRET` and
  `BOOTSTRAP_TOTP_SECRET` are read the same way: whitespace anywhere (spaces between groups, a line break left by an
  editor), lowercase and missing `=` padding are fine; a value that is not base32 of at least 20 bytes is refused
  with its decoded length and character count, never the value.
  - Generate a value (20 random bytes, base32):
    `python -c "import base64, secrets; print(base64.b32encode(secrets.token_bytes(20)).decode())"`
  - Locally: add `SMOKE_TOTP_SECRET=<value>` to `.env`, load it into the shell (`set -a; . ./.env; set +a`), and
    create the smoke admin with that secret: `docker compose exec -e BOOTSTRAP_TOTP_SECRET="$SMOKE_TOTP_SECRET" api
    python -m app.bootstrap "Smoke Co" smoke@example.com '<password>' <GSTIN>` (it prints the backup codes once; the secret
    is read from the environment, never from the command line). For an admin that already exists, set
    `SMOKE_TOTP_SECRET` to the secret its enrolment screen shows instead.
  - CI: nothing to set. The docker job creates a smoke admin in its throwaway stack under a secret made for that run
    (until 0.2.9 it read a `SMOKE_TOTP_SECRET` repository secret, no longer used), so it also runs for pull requests
    from forks, which get no secrets.

## Code layout
A modular monolith (`docs/refactor_plan.md`):

    app/main.py            app, middleware, error handler, /health, UI mount; includes every router
    app/registry.py        imports every models.py (for main.py and alembic/env.py)
    app/core/              config, db, security (hashing, JWT), deps, errors, ratelimit, types, audit,
                           idempotency, numbering, mail (email senders, outbox), http helpers, shared schemas,
                           GET /reports/audit, GET /dev/outbox (not in production)
    app/modules/<module>/  models.py, schemas.py, service.py, router.py for identity, catalog, partners,
                           inventory, procurement, production, sales, finance and imports
    tests/<module>/        tests by module; tests/flows: end to end; tests/db: migrations, triggers, roles, backups

Each module owns its tables and uses another module only through its service functions: only finance writes
journal entries, only inventory writes stock balances and the stock ledger. `tests/core/test_module_boundaries.py`
fails the suite if code crosses these lines.

## API additions
- `GET /purchase-orders|sales-orders|production-orders` (filter `status`, paging `limit`/`offset`) and `GET .../{id}`.
- `POST /purchase-orders/{id}/reject` (draft only) and `/cancel` (draft/approved, nothing received; creator or admin). Reason required, kept in the audit log.
- Roles: `admin`, `purchaser` (creates POs), `approver` (approves or rejects other users' POs; reads POs and master data),
  `warehouse`, `sales`, `accountant`. Approve and reject need `purchase.approve` (admin and approver only); nobody approves
  their own PO, and non-admin approvals are capped per vendor over 24h (above it: admin). Reversals need
  `posting.reverse` (admin and accountant only); nobody but an admin reverses their own posting.
- User admin (admin only, `users.write`):
  - `GET /users`: the company's users with role, active, two-factor on and whether an invitation is pending.
  - `POST /users/invite {email, role}`: a new user with no password anyone knows, emailed a link to choose one (works
    once, within 72 hours; the password reset's handling). `email_sent: false` when the email could not be sent (send it
    again); 503 when email is off (add the user with `POST /users` and a password instead). At most
    `RATE_INVITE_COMPANY` (default 20) invitation emails an hour per company, re-sends included.
  - `POST /users/{id}/resend-invite`: a new link while the user has not chosen a password; the earlier one stops working.
  - `PATCH /users/{id} {role}`: another user's role (never one's own: 409); their sessions end, so the role applies at
    once (and admin or approver sets up two-factor at the next sign-in); audited with the old and new role.
  - A company keeps at least one active admin: a role change or deactivation that would leave none is a 409. User
    changes lock the company row, then the user, so two admins removing each other at the same moment cannot both
    succeed; a request whose own admin was removed while it waited is a 403.
- `GET` and `PATCH /company/settings` (admin only): the PO approval limit and the supplier bill price limits
  (`bill_price_tolerance_pct`, default 2.00, 0-100; `bill_price_tolerance_amount`, default 500.00). A PATCH changes the
  settings it names (unknown or empty ones are a 422), takes an `Idempotency-Key`, and every change is audited with
  its old and new values.
- Partners have `payment_terms_days` (whole days, 0-365, default 30; `POST /partners`, listed by `GET /partners`):
  a supplier bill is due its bill date plus its supplier's terms unless the bill gives a due date. The Excel import
  leaves the default.
- GST master data (roadmap 1.4):
  - The company's GSTIN: required at signup (`gstin`) and by `python -m app.bootstrap` (its last argument); `GET` and
    `PATCH /company/settings` give and change it (`gstin`; its `gst_state_code` follows: the first two digits). It is
    never removed. A GSTIN is checked by format, state code and check character (422 naming what is wrong) and stored
    upper case without spaces.
  - Items: `gst_rate` is required (a percentage from 0 to 40 with at most 2 decimals; no default and no slab list:
    GST 2.0 has 0, 5, 18 and 40 % and special rates such as 0.25 and 3 %), `hsn_code` optional (4, 6 or 8 digits).
    `PATCH /items/{id}` (`master.write`) changes `name`, `hsn_code`, `gst_rate`, `sale_price` and `reorder_level`,
    audited; documents already made keep the rate and HSN they were computed with.
  - Partners: `state_code` (the GST state: a customer's place of supply, the state a supplier charges from) and an
    optional `gstin`; with a GSTIN the state comes from it and must agree when both are given. `b2b` is true for a
    partner with a GSTIN. `PATCH /partners/{id}` (`master.write`) changes `name`, `gstin`, `state_code` and
    `payment_terms_days`, audited. `GET /gst/states`: the valid state codes with their names (25 and 28, retired, and
    99 are not among them).
  - Existing data: the migration gave every item its company's former flat rate and no HSN, normalised partners'
    GSTINs and gave those with a valid one its state; it stops, changing nothing, on a GSTIN it cannot read.
- Addresses (roadmap 1.5, for tax invoices, rule 46): the company (`address` in `GET`/`PATCH /company/settings`) and
  each partner (`address` on `POST`/`PATCH /partners`, and an optional `address` column in the Excel import's Partners
  sheet) have an optional postal address, at most 500 characters, kept as typed with its ends trimmed (blank or null:
  none), audited when it changes. Invoices freeze it.
- `GET /reports/journals` (`reports.read`; `from`, `to` as YYYY-MM-DD, both included; `ref_type`; `limit`/`offset`):
  journal entries, newest first, each with its lines (account code and name, debit, credit), who posted it
  (`posted_by`, an email; null before 0.2.6), and `reverses_id` / `reversed_by_id`.
- `GET /reports/receivables` (`reports.read`): sales orders whose invoices are not fully paid, with the invoice date,
  due date (the oldest open invoice's: its date plus the customer's payment terms then), days overdue, total
  (invoiced), paid and open, most overdue first; `total` equals `account_balance` (the 1100 balance).
- A PO also gives `cycle`, where it is from ordering to paying: `ordered`, `approved`, `partly_received`, `received`,
  `partly_billed`, `billed`, `partly_paid`, `paid` (everything received, billed and paid), `rejected`, `cancelled`.
  Derived on every answer from the status, line quantities and amounts (no column); billed counts posted bills, not
  held ones. `GET /purchase-orders?cycle=...` filters on it (with `status`, both apply).
- A sales order also gives `warehouse_id`, `total` (net plus GST; once it has invoices, what they total: roadmap
  1.5) and `due` (total less paid); a production order gives
  `warehouse_id`. Creating and releasing a production order take an `Idempotency-Key`, like the other order actions.
- Numbers are bounded (qty 4 dp, money 2 dp, document total) so bad input is a 422, never a 500.
- Compose sets `FORWARDED_ALLOW_IPS` to its proxy's fixed address ("Behind the proxy"). Without compose, set it to your
  proxy's address (and have the proxy replace `X-Forwarded-For`), otherwise every user shares one IP for login limits.
  `CORS_ORIGINS` only if the UI is on another origin.

## Excel import (admin only)
`GET /imports/template` (blank workbook), `POST /imports/preview` (validate only), `POST /imports/commit`. Sheets: Items, Partners, Warehouses,
BOMs, OpeningStock. **All-or-nothing**: one bad row saves nothing and every problem is listed with its row. **Re-importing the same file changes nothing.**
Opening stock goes through the stock ledger (`Dr Inventory / Cr 3000 Opening Balance Equity`), is refused for any item that already has other
stock movements (checked again under the stock row locks, so a receipt that lands mid-import makes it a 409 and nothing is saved), and the
commit returns a reconciliation (stock value vs the books, per warehouse). Commits of one company run one at a time (PostgreSQL advisory
lock), so the same file committed twice at once loads once. Limits: .xlsx only, 5 MB, 5000 rows per sheet.
Items need `gst_rate` (0 to 40) and may give `hsn_code`; Partners need `state_code` or a `gstin` (roadmap 1.4). Type an HSN
code with leading zeros as text, or Excel drops them.
`python scripts/make_sample_import.py out.xlsx` writes a valid sample (fake data). Not done: updating existing records from a file (existing ones are left as they are).

## Frontend (`frontend/`, React + TypeScript + Vite)
Role-based home, **stores goods receipt** (tablet-sized controls, quantities pre-filled with what is still due), PO list/create/detail,
approve/reject/cancel with reasons, supplier bills (entered from the PO for what is received and not billed, prefilled at
the PO price and dated the company's today; posted, or held with each line's reason; listed on the PO, and approved or
rejected there or from the approvers' "Bills to approve" queue), supplier payment, sales orders (list by status, create at each item's sale price,
confirm, ship, invoice, record the customer's payment), customer receipts (the list; a new receipt applied to the
customer's open invoices, filled oldest first and changeable, the rest kept as an advance; a receipt's history and
"Allocate the advance"; invoices with what is paid on each), reports for finance (trial balance and profit and loss as of a
date, journals by date and kind, stock valuation checked against the inventory account, receivables and payables with
days overdue, receivables less the customers' advances, customer advances, goods received not billed; each list's total is checked against its account and a difference is shown as
an error), stock on hand for the stores, plain-language errors (a failed shipment names the item that is short). Money and quantities are handled as strings (never floats): exact helpers in `src/decimal.ts`, ids through
`src/ids.ts`, and a test fails on `Number()`, `parseFloat`, `parseInt`, `toFixed` or rounding anywhere else.
Every posting action carries an idempotency key that is re-used on retry, so a double-tap or flaky Wi-Fi cannot double-post.
- Navigation (`src/nav.tsx`): a sidebar grouped as Home, Purchasing, Sales, Production, Inventory, Finance and Admin,
  each entry only for roles that may use its page (one list of entries and permissions); the current page's entry
  marked (a detail page marks its list); breadcrumbs on every other page; the company name goes Home. "Hide menu"
  folds it away (remembered in localStorage, the only thing stored); below 1024px a Menu button opens it as a panel
  under the header, with Security and Sign out.
- Formats (`src/format.ts`, `src/dates.ts`), display only: money as `₹ 1,20,000.00` (Indian grouping, always 2
  decimals), account balances as Dr/Cr, other negatives in red brackets; quantities trimmed (`10`, `2.5`); dates as
  dd-mm-yyyy, and date fields are the app's own (`src/DateInput.tsx`: typed or from a keyboard-usable calendar) so they
  do not follow the browser's language; the API still gets ISO dates. Numbers are right-aligned in tables.
- Look: tables in scroll boxes with a sticky header row and zebra rows; status colours by meaning (grey waiting, blue
  in progress, amber someone has a step to take, green done, red refused or cancelled); empty lists say what to do
  next, offered only to people who may. A PO shows its cycle from the API (ordered ... paid); the PO list filters on it.
- Dev: `alembic upgrade head` (on PostgreSQL), `ENV=dev uvicorn app.main:app` and `cd frontend && npm ci && npm run
  dev` (proxies API calls to :8000; a test checks that every path the API client calls is proxied).
- Build: `cd frontend && npm run build`; the backend then serves it at `/app` (same origin, no CORS). The Dockerfile builds it.
- Tests: `npm run typecheck && npm test` (220 unit/screen tests); `LIVE_API=http://127.0.0.1:8000 npx vitest run src/test/live.test.ts` runs the UI's
  API client against a real backend (CI does this on PostgreSQL), enrolling its admin with codes it computes.
- Invoices (Sales, roadmap 1.5): a sales order lists its invoices and gives each posted shipment an "Invoice" button,
  or the invoice it has; "Cancel the rest..." on a partly shipped order (a reason required) says that only the unshipped
  rest goes, "Cancel this order..." before anything ships that the whole order goes, and the answer says which. The
  Invoices list links each invoice's printable tax invoice (`#/invoices/:id`: seller and buyer with GSTIN and address,
  place of supply, lines with HSN, rate, taxable value and CGST + SGST or IGST, totals, reverse charge No, authorised
  signatory); Print prints only the invoice, on A4.
- Items, Warehouses, Suppliers and Customers: lists for everyone who works with them, add forms for admins
  (`master.write`). Supplier bills: every PO's bills by status, the held ones pointed out first.
- Periods (Finance): the books' today and how far they are closed; admins run a month's pre-close checks, close it, or
  reopen from a month with a reason. Company settings (admins): the PO approval limit and the supplier bill price limits.
- Admin screens: the Excel import wizard (check file, fix listed problems, import, reconciliation).
- Password reset: "Forgot password?" on the sign-in screen asks for a link (same answer for any address); the link from the email opens
  `#/reset-password`, signed in or not, which checks the new password like the server does (10 characters, at most 72 bytes, typed twice)
  before it can spend the link, then signs this device out too.
- Sessions: the access token is kept in memory only, never in storage (R14). On page load, and when it runs out,
  the UI gets a new one with the refresh cookie and sends the failed request again with the same idempotency key.
  Calls that fail at once share one renewal, and a Web Lock queues tabs. "Sign out" ends this device's session on the
  server; if the session has ended (logout elsewhere, a reused token, a password reset) the sign-in screen shows.
- Two-factor sign-in: after the password, a "Code" step takes the code from the authenticator app or a backup code.
  An admin or approver without two-factor sets it up there first: a QR code drawn in the page (`qrcode-generator`,
  pinned; the secret never goes to another service), the key to type in by hand, and an `otpauth:` link for a phone;
  then a code to confirm it, and the 10 backup codes, shown once, before the app opens ("I have saved these codes").
  The `mfa_token` between the steps is kept in the sign-in screen's memory only. A sign-in that took too long goes back
  to the password.
- Security page (everyone, from the header): two-factor on or off (set up with the same QR code, a code, then the
  backup codes shown once; off with a code, only for roles that do not require it) and "Sign out on every device". A
  wrong code there is answered as such, never taken for an expired session (which would send the code again).
- Production orders (the stores; finance reads them): list by status, new order (a finished item, the warehouse, how
  many), and the order with its materials needed against what is on hand, Release and Complete; a completion short of
  materials names each one ("Steel rod: 20 needed, 12 on hand (8 short)").
- Users (admins): invite by email with a role (the link opens "Choose your password"), send an invitation again,
  change a role, deactivate, reset two-factor; each after saying what it does (a role change signs the person out).
  Nothing is offered on one's own row.
- Not built yet: reversals (API only: roadmap 1.11), editing existing records, Bengali/Hindi labels.
  The screens have been tested with a component test runner and a live API contract test (buy, bill, make, sell, get
  paid, the reports reconciling; user admin). A person tried the 0.2.8 screens in Chrome on Windows; the 0.2.8b
  changes were checked in headless Chrome at desktop and tablet widths, **not yet by a person on a real tablet or
  phone** (to run it: "Try it locally on Windows").

## Operations
- **Housekeeping**, run as the DB owner (the app role cannot delete); with compose, in the `migrate` service:
  `docker compose run --rm migrate python -m app.maintenance <command>`. Safe to run while the API is up; schedule
  both daily, e.g. from cron.
  - `purge-idempotency 7`: idempotency keys older than 7 days (default 7), past any client retry; `[days]` is 0 or
    more.
  - `purge-sessions 30`: login sessions that ended (logout, logout-all, a reused refresh token, a password reset,
    deactivation) or expired more than 30 days ago, with their refresh tokens; `<days>` is required, 0 or more.
    Active sessions are never touched, nor the used refresh tokens of active sessions (a replay of one must still
    end the session). Prints how many sessions and refresh tokens it deleted.
- **Two-factor**, as the DB owner: `rotate-mfa-key` and `reset-mfa <email>` (see "Two-factor authentication").
- **Rate limits** (see "Rate limits"): while the `redis` service is down, sign-in, signup and password reset answer
  503 (the API logs "Rate limiter unavailable", at most once a minute); `docker compose start redis` brings them
  back, with the counters empty. "Redis memory use is N% of maxmemory" in the API log means a flood of new
  counters (many addresses or IPs): look for its source at the reverse proxy; past 100% the oldest counters go.
- **Point-in-time recovery:** `db/postgresql.archiving.conf` (WAL archiving) and `scripts/pitr_drill.sh`, which archives WAL, takes a
  base backup, deletes data, restores to just before the delete and verifies. Passed on local PostgreSQL 16; CI runs it in a `postgres:16` container.
  Use UTC for `recovery_target_time` (a `TZH` timestamp silently drops the minutes of offsets such as +05:30).
- Every response carries `X-Request-ID` (a valid one from the proxy is kept); one access-log line per request; 500s return that id.
- CI also builds and runs the real compose stack (db -> migrate -> roles, redis -> api as `erp_app`), checks that a
  new admin must set up two-factor before getting a session, runs the HTTP smoke test (with a code) from inside the
  API container, and checks the rate limits: the lockout holds across an API restart (the counts are in Redis), and
  with Redis stopped sign-in answers 503 while `/health` stays up.

## Known gaps (still not a finished product)
- Supplier payments: no TDS deducted at payment and no cash refund of a supplier advance (R32); customer receipts: no
  TDS receivable or short-payment write-off (R28).
- Dependency pins match what was tested (Python 3.13); the Dockerfile uses the same version. Base images are pinned
  by exact version and digest, and Dependabot proposes updates weekly (`.github/dependabot.yml`; minor and patch
  grouped per ecosystem). It proposes no major upgrade, nor a minor one of Python (a new language release) or of the
  nginx proxy (odd minors are its mainline branch): those are done on purpose, as steps of their own. The compose stack behind its proxy is checked end to end by `scripts/ci_docker.sh` in CI on
  every push (passed from a clean clone on the dev machine, 2026-12-14), with a self-signed certificate: getting and
  renewing a real one (and the key's permissions for uid 101) is the operator's job. CI's own test databases
  (`postgres:16` in the `test`, `pitr` and `ui` jobs) are not pinned. Use
  `psycopg2` (the `psycopg` v3 driver failed in the build sandbox).
- No connection pooler or replica. Backups are nightly logical dumps plus WAL archiving for point-in-time recovery
  ("Operations": `db/postgresql.archiving.conf`, drilled by `scripts/pitr_drill.sh`, which CI runs).
- No SSO.
- No value-only credit or debit notes, stock write-offs (R29), stock transfers between warehouses, multi-currency;
  GST: no compensation cess, reverse charge, e-invoicing (IRN), e-way bills, GSTR filing, marketplace TCS, exports
  or SEZ supplies, input tax set-off or several GSTINs per company; prices are exclusive of GST (roadmap 1.4).
- No AI layer yet. No monitoring beyond health check and logs. No load testing.
