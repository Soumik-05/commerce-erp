export interface Me { id: number; email: string; role: string; company: string; permissions: string[] }
/** gst_rate: what new documents charge (0 to 40 %); hsn_code: 4, 6 or 8 digits or null (roadmap 1.4). */
export interface Item {
  id: number; sku: string; name: string; kind: "raw" | "finished"; uom: string; reorder_level?: string; sale_price?: string;
  gst_rate: string; hsn_code: string | null;
}
/** state_code: the GST state (a customer's place of supply); b2b: it has a GSTIN (roadmap 1.4). */
export interface Partner {
  id: number; kind: "vendor" | "customer"; name: string; gstin: string | null; state_code: string | null; b2b: boolean;
  payment_terms_days?: number; address?: string | null;   // postal address, printed on tax invoices (roadmap 1.5)
}
export interface GstState { code: string; name: string }
/** sellable (roadmap 1.7): false for a warehouse whose stock is not for sale (a returns quarantine): no order
 *  reserves, confirms or ships from it. */
export interface Warehouse { id: number; code: string; name: string; sellable: boolean }
/** returned_qty: sent back to the supplier (roadmap 1.9); debited_qty: of what was billed, taken off by debit notes. */
export interface POLine {
  id: number; item_id: number; qty: string; unit_price: string; received_qty: string; billed_qty: string;
  returned_qty: string; debited_qty: string;
}
export type POStatus = "draft" | "approved" | "partially_received" | "received" | "rejected" | "cancelled";
/** Where an order is from ordering to paying: derived by the API (roadmap 0.2.8b), shown as it is. */
export type POCycle = "ordered" | "approved" | "partly_received" | "received" | "partly_billed" | "billed" | "partly_paid"
  | "paid" | "rejected" | "cancelled";
export interface PO {
  id: number; number: string; vendor_id: number; status: POStatus; cycle: POCycle; total: string; billed: string; paid: string;
  debited: string; advanced: string;   // what debit notes took off what is owed, and beyond it (owed back, roadmap 1.9)
  created_by: number; approved_by: number | null; approved_at: string | null; lines: POLine[];
}
export interface ImportReport {
  ok: boolean; committed: boolean; errors: { sheet: string; row: number; message: string }[]; errors_truncated: boolean;
  sheets: Record<string, { rows: number; create: number; unchanged: number }>; opening_stock_value: string;
  reconciliation?: { stock_value: string; gl_inventory: string; matches: boolean;
    by_warehouse: { warehouse: string; items: number; qty: string; value: string }[] };
}
export type SOStatus = "draft" | "confirmed" | "partially_shipped" | "shipped" | "invoiced" | "paid" | "cancelled";
/** shipped_qty: what posted shipments hold; cancelled_qty: the unshipped rest once cancelled; invoiced_qty: what its
 *  invoices bill; to_ship = qty - cancelled_qty - shipped_qty (all from the API, roadmaps 1.3 and 1.5). */
export type Supply = "intra" | "inter";
/** GST frozen on the line when the order was made (roadmap 1.4); null on a flat order's lines (before 1.4). */
export interface SOLine {
  id: number; item_id: number; qty: string; unit_price: string; shipped_qty: string; to_ship: string;
  cancelled_qty?: string; invoiced_qty?: string; returned_qty?: string;   // returned_qty: roadmap 1.7
  hsn_code?: string | null; gst_rate?: string | null; taxable_value?: string | null; cgst?: string | null;
  sgst?: string | null; igst?: string | null; line_total?: string | null;
}
/** total: net plus GST (what is invoiced once it has invoices); due: total less paid; ordered_total, invoiced_total and
 *  payable (what a payment can take now) from roadmap 1.5. GST (roadmap 1.4): place of supply, intra (CGST + SGST) or inter (IGST),
 *  the customer's GSTIN on the order (B2B) and the totals per type; tax_mode flat for orders from before 1.4. */
export interface SO {
  /** Whether you may cancel it, whole or its unshipped rest (roadmap 1.11): the server's answer on GET. */
  can_cancel?: boolean;
  id: number; number: string; customer_id: number; warehouse_id: number; status: SOStatus; net_total: string;
  tax_total: string; total: string; paid: string; due: string; lines: SOLine[];
  ordered_total?: string; invoiced_total?: string; payable?: string;
  credited?: string;                                       // what its credit notes gave back (roadmap 1.7)
  place_of_supply?: string | null; supply?: Supply | null; tax_mode?: "flat" | "line"; customer_gstin?: string | null;
  b2b?: boolean | null; cgst_total?: string | null; sgst_total?: string | null; igst_total?: string | null;
}
/** A shipment of a sales order (roadmap 1.3): its number, business date, warehouse, cost of goods sold (value) and the
 *  quantity it shipped of each order line; reversed once undone. */
export interface Shipment {
  /** Whether you may reverse it (roadmap 1.11): the server's answer, in the lists the screens read. */
  can_reverse?: boolean;
  id: number; number: string; so_id: number; warehouse_id: number; posting_date: string; value: string;
  status: "posted" | "reversed"; created_by: number;
  invoice_id?: number | null; invoice_number?: string | null;     // its invoice (roadmap 1.5); null while not invoiced
  lines: { id: number; so_line_id: number; item_id: number; qty: string; value: string; returned_qty?: string }[];
}
/** Goods back from a customer (roadmap 1.7), SR-26-27-000001: against one invoiced shipment, into a warehouse of the
 *  company (a non-sellable one keeps them out of sale), at the cost they left with; its credit note, once issued. */
export interface SalesReturn {
  /** Whether you may reverse it (roadmap 1.11): the server's answer, in the lists the screens read. */
  can_reverse?: boolean;
  id: number; number: string; so_id: number; so_number: string | null; shipment_id: number; shipment_number: string | null;
  warehouse_id: number; posting_date: string; value: string; status: "posted" | "reversed"; reason: string;
  created_by: number; credit_note_id: number | null; credit_note_number: string | null;
  lines: { id: number; shipment_line_id: number; so_line_id: number; item_id: number; qty: string; value: string }[];
}
/** A credit note (roadmap 1.7), CN-26-27-000001: one per return, the invoice's amounts in proportion to what came back. */
export interface CreditNote {
  id: number; number: string; so_id: number; so_number: string | null; invoice_id: number; invoice_number: string | null;
  invoice_date: string | null; return_id: number; customer_id: number; note_date: string; reason: string;
  tax_mode: "flat" | "line"; place_of_supply: string | null; supply: Supply | null; b2b: boolean;
  net_total: string; cgst_total: string; sgst_total: string; igst_total: string; tax_total: string; total: string;
  seller: InvoiceParty; buyer: InvoiceParty; created_by: number;
  lines: { id: number; invoice_line_id: number; return_line_id: number; item_id: number; description: string; uom: string;
           hsn_code: string | null; gst_rate: string | null; qty: string; unit_price: string; taxable_value: string;
           cgst: string | null; sgst: string | null; igst: string | null; tax: string; total: string }[];
}
/** The seller or the buyer as an invoice froze them. */
export interface InvoiceParty { name: string; address: string | null; gstin: string | null; state: string | null }
/** A tax invoice (roadmap 1.5): one per shipment, numbered INV-26-27-000001, append-only; its lines with HSN, rate and
 *  the GST split (null on a flat invoice, from before GST per item). */
export interface Invoice {
  id: number; number: string; so_id: number; so_number: string | null; customer_id: number; invoice_date: string;
  due_date: string; tax_mode: "flat" | "line"; place_of_supply: string | null; supply: Supply | null; b2b: boolean;
  net_total: string; cgst_total: string; sgst_total: string; igst_total: string; tax_total: string; total: string;
  seller: InvoiceParty; buyer: InvoiceParty; created_by: number | null;
  paid: string; balance: string; payment_status: PaymentStatus;     // what receipts applied to it (roadmap 1.6)
  credited?: string; credit_notes?: { id: number; number: string; note_date: string; total: string }[];   // roadmap 1.7
  lines: { id: number; so_line_id: number; shipment_line_id: number; item_id: number; description: string; uom: string;
           hsn_code: string | null; gst_rate: string | null; qty: string; unit_price: string; taxable_value: string;
           cgst: string | null; sgst: string | null; igst: string | null; tax: string; total: string }[];
}
/** A customer or supplier payment: its journal entry id, business date, amount and whether it was reversed; a customer
 *  payment is a receipt (roadmap 1.6), amount being what it applied to the order. */
export interface Payment {
  id: number; posting_date: string; amount: string; reversed: boolean; receipt_id?: number; number?: string;
  payment_id?: number;     // a supplier payment's document (roadmap 1.10)
}
export type PaymentStatus = "unpaid" | "partly_paid" | "paid" | "credited";
export type ReceiptMethod = "cash" | "bank" | "upi" | "cheque" | "card" | "other";
export type ReceiptStatus = "posted" | "reversed";
/** One line of a receipt's history: an amount applied to an invoice, or the undoing of one (negative). */
export interface Allocation {
  id: number; invoice_id: number; invoice_number: string | null; so_id: number | null; amount: string;
  kind: "allocation" | "unallocation" | "receipt_reversal" | "credit_note"; allocation_date: string; reverses_id: number | null; standing: boolean;
  /** Whether you may take it off again (roadmap 1.11): the server's answer. */
  can_take_off?: boolean;
}
/** Money from a customer (roadmap 1.6), RC-26-27-000001: allocated to invoices, the rest (unallocated) their advance. */
export interface Receipt {
  /** Whether you may reverse it (roadmap 1.11): the server's answer, in the lists the screens read. */
  can_reverse?: boolean;
  id: number; number: string; customer_id: number; receipt_date: string; amount: string; allocated: string;
  unallocated: string; method: ReceiptMethod; reference: string | null; status: ReceiptStatus; created_by: number | null;
  allocations: Allocation[];
  refunded?: string; refunds?: Refund[];                         // advances given back (roadmap 1.7)
}
/** Money given back out of a receipt's advance (roadmap 1.7), RF-26-27-000001. */
export interface Refund {
  id: number; number: string; refund_date: string; amount: string; method: ReceiptMethod; reference: string | null;
  reason: string; created_by: number;
}
export interface ReceiptIn {
  customer_id: number; amount: string; method: ReceiptMethod; reference?: string; receipt_date?: string;
  allocations?: { invoice_id: number; amount: string }[];
}
/** GET /reports/customer-advances: total should equal account_balance (2300, a credit shown positive). */
export interface CustomerAdvances {
  customers: { customer_id: number; customer: string | null; unallocated: string;
               receipts: { id: number; number: string; receipt_date: string; amount: string; unallocated: string }[] }[];
  total: string; account_balance: string;
}
export interface TrialBalance {
  accounts: { code: string; name: string; type: string; debit: string; credit: string; balance: string }[];
  total_debit: string; total_credit: string;
}
export interface ProfitAndLoss { income: string; expense: string; net_profit: string }
/** qty is on hand; available = on hand - reserved for confirmed sales orders. */
export interface StockRow { item_id: number; sku: string; name: string; reorder_level: string; qty: string; reserved: string; available: string; value: string; below_reorder: boolean }
export interface JournalEntry {
  id: number; posting_date: string; ref_type: string; ref_id: number; memo: string; posted_by: string | null;
  reverses_id: number | null; reversed_by_id: number | null;
  lines: { account: string; name: string; debit: string; credit: string }[];
}
/** A list whose total the server has checked against a ledger account: total should equal account_balance. */
export interface Ledger<T> { lines: T[]; total: string; account_balance: string }
/** Receivables also give what customers hold as advances (2300) and the net owed (roadmap 1.6). */
export type ReceivablesLedger = Ledger<Receivable> & { advances: string; net: string }
export interface Receivable {
  so_id: number; so_number: string; customer_id: number; customer: string | null; invoice_date: string | null;
  due_date: string | null; days_overdue: number; total: string; paid: string; open: string;
}
/** AR aging (roadmap 1.8): open invoices by days past their due date, as of a day. */
export type AgingBucket = "not_due" | "0_30" | "31_60" | "61_90" | "over_90";
export type AgingSums = Record<AgingBucket, string> & { total: string; advances: string; net: string };
export interface AgingInvoice {
  invoice_id: number; number: string; so_id: number; so_number: string; invoice_date: string; due_date: string;
  days_past_due: number; bucket: AgingBucket; total: string; paid: string; credited: string; open: string;
}
export type AgingCustomer = AgingSums & { customer_id: number; customer: string | null; invoices: AgingInvoice[] };
export interface Aging {
  as_of: string; buckets: AgingBucket[]; customer_id: number | null; customers: AgingCustomer[]; totals: AgingSums;
  account_balance?: string; advances_balance?: string; matches?: boolean;
}
export interface Payable {
  vendor_id: number; vendor: string | null; po_id: number; po_number: string; kind: "bill" | "received_before_bills";
  bill_id: number | null; number: string | null; vendor_ref: string | null; date: string | null; due_date: string | null;
  days_overdue: number; amount: string; debited: string; paid: string; open: string;
  payment_status: SupplierPaymentStatus;      // the document's own (roadmap 1.10)
}
export interface GrniRow { vendor_id: number; vendor: string | null; po_id: number; po_number: string; po_line_id: number; item_id: number; qty: string; value: string }
export type BillStatus = "held" | "posted" | "rejected" | "reversed";
export interface BillLine {
  po_line_id: number; item_id: number; qty: string; unit_price: string; value: string; grni_value: string | null;
  held_for: string[];   // why a held bill's line is outside the limits: price_pct, price_amount
  hsn_code?: string | null; gst_rate?: string | null; cgst?: string | null; sgst?: string | null; igst?: string | null;
}
/** The GST amounts of a bill or its preview (roadmap 1.4): value = net_total + tax_total, what is owed. */
export interface BillTax {
  net_total?: string; tax_total?: string; supply?: Supply | null; cgst_total?: string; sgst_total?: string; igst_total?: string;
}
/** POST .../bills/preview: the bill the lines would make, writing nothing. */
export interface BillPreview extends BillTax { lines: BillLine[]; value: string; held: boolean }
export interface Bill extends BillTax {
  /** Whether you may reverse it (roadmap 1.11): the server's answer, in the lists the screens read. */
  can_reverse?: boolean;
  id: number; number: string; po_id: number; vendor_id: number; vendor_ref: string; bill_date: string; due_date: string;
  status: BillStatus; value: string; variance: string | null; posting_date: string | null; created_by: number;
  approved_by: number | null; lines: BillLine[];
  po_number?: string; vendor?: string | null;   // in GET /supplier-bills
  // the bill's own balance (roadmap 1.10): null while held or rejected
  paid?: string | null; debited?: string | null; balance?: string | null; payment_status?: SupplierPaymentStatus | null;
}
export type BillLineIn = { line_id: number; qty: string; unit_price: string; gst_rate?: string };
export interface BillIn { vendor_ref: string; bill_date: string; due_date?: string; lines: BillLineIn[] }
/** GET /reports/gst (roadmap 1.4): amounts per rate and type, the net per type, and each total against its account. */
export interface GstAmounts { taxable: string; cgst: string; sgst: string; igst: string }
export interface GstSummary {
  from: string; to: string;
  output: { rows: (GstAmounts & { rate: string; supply: Supply; kind: "B2B" | "B2C" })[]; totals: GstAmounts; flat: { taxable: string; tax: string } };
  credit_notes: { rows: (GstAmounts & { rate: string; supply: Supply; kind: "B2B" | "B2C" })[]; totals: GstAmounts; flat: { taxable: string; tax: string } };
  output_net: GstAmounts;
  input: { rows: (GstAmounts & { rate: string; supply: Supply })[]; totals: GstAmounts };
  debit_notes: { rows: (GstAmounts & { rate: string; supply: Supply })[]; totals: GstAmounts };   // roadmap 1.9
  input_net: GstAmounts;
  net: { cgst: string; sgst: string; igst: string }; accounts: Record<string, string>; matches: boolean;
}
export interface Periods { timezone: string; today: string; closed_through: string | null }
export type CloseCheckName = "trial_balance_balances" | "gl_inventory_equals_stock_valuation" | "stock_ledger_reconciles_to_balances";
export interface CloseCheckRow { check: CloseCheckName; ok: boolean; detail: Record<string, unknown> }
/** GET /periods/close-check, and the detail of a refused close. */
export interface CloseCheck { through: string; as_of: string; ok: boolean; checks: CloseCheckRow[] }
export interface CompanySettings {
  po_approval_threshold: string; bill_price_tolerance_pct: string; bill_price_tolerance_amount: string;
  gstin: string | null; gst_state_code: string | null;   // the GST registration (roadmap 1.4)
  address?: string | null;                               // printed on tax invoices (roadmap 1.5)
}
export interface UserRow {
  id: number; email: string; role: string; active: boolean; mfa: boolean; invite_pending: boolean; invited_at: string | null;
}
export interface MfaStatus { enabled: boolean; required: boolean; backup_codes_left: number }
export type MOStatus = "draft" | "released" | "completed";
export interface MO {
  id: number; number: string; item_id: number; warehouse_id: number; qty: string; status: MOStatus; cost: string;
  /** Whether you may reverse its completion (roadmap 1.11): the server's answer on GET. */
  can_reverse?: boolean;
}
export interface Requirement { item_id: number; required: string; on_hand: string; reserved: string; available: string; shortage: string }
/** GET /purchase-orders/{id}/receipts: a goods receipt with its lines (returned_qty: sent back since, roadmap 1.9). */
export interface GoodsReceipt {
  /** Whether you may reverse it (roadmap 1.11): the server's answer, in the lists the screens read. */
  can_reverse?: boolean;
  id: number; number: string; warehouse_id: number; posting_date: string; value: string; status: "posted" | "reversed";
  created_by: number; payable_at_receipt: boolean;
  lines: { id: number; po_line_id: number; item_id: number; qty: string; value: string; returned_qty: string }[];
}
/** A supplier debit note (roadmap 1.9), DN-26-27-000001: raised by a return of goods already billed, at the bill price
 *  with its input GST in proportion (none on value-only lines: gst_reversed false, gst_note says why). ap_amount: taken
 *  off what the PO owes; advance_amount: beyond it, owed back by the supplier (1500). */
export interface DebitNote {
  id: number; number: string; po_id: number; vendor_id: number; return_id: number; note_date: string;
  net_total: string; cgst_total: string; sgst_total: string; igst_total: string; tax_total: string; total: string;
  cost: string; variance: string; ap_amount: string; advance_amount: string; supplier_credit_ref: string | null;
  gst_reversed: boolean; gst_note: string | null; created_by: number;
  return_number?: string; po_number?: string;                                  // GET /debit-notes and /debit-notes/{id}
  supplier?: NoteParty; company?: NoteParty;
  lines: { id: number; return_line_id: number; bill_id: number; bill_line_id: number; po_line_id: number; item_id: number;
           qty: string; unit_price: string; value: string; cost: string; gst_rate: string | null; supply: Supply | null;
           cgst: string; sgst: string; igst: string; gst_reversed: boolean;
           bill_number?: string; vendor_ref?: string; bill_date?: string }[];
}
export interface NoteParty { name: string; gstin: string | null; state_code: string | null; address: string | null }
/** A return to vendor (roadmap 1.9), RV-26-27-000001, with its debit note when part of it was billed. */
export interface VendorReturn {
  /** Whether you may reverse it (roadmap 1.11): the server's answer, in the lists the screens read. */
  can_reverse?: boolean;
  id: number; number: string; po_id: number; po_number?: string; vendor_id: number; warehouse_id: number; posting_date: string;
  value: string; grni_value: string; status: "posted" | "reversed"; reason: string; created_by: number;
  lines: { id: number; receipt_line_id: number; po_line_id: number; item_id: number; qty: string; value: string;
           unbilled_qty: string; grni_value: string }[];
  debit_note: DebitNote | null;
}
export interface VendorReturnIn { lines: { receipt_line_id: number; qty: string }[]; reason: string; warehouse_id?: number; posting_date?: string }
/** GET /reports/supplier-advances (roadmap 1.10): what supplier payments keep unallocated, per supplier with their
 *  payments (debit notes on paid bills add to it); total equals 1500 (matches). */
export interface SupplierAdvances {
  vendors: { vendor_id: number; vendor: string | null; unallocated: string;
             payments: { id: number; number: string; payment_date: string; amount: string; unallocated: string }[] }[];
  total: string; account_balance: string; matches: boolean;
}
/** A supplier bill's (or receipts-before-bills document's) payment state (roadmap 1.10); debited: its debit notes took
 *  all of it off. */
export type SupplierPaymentStatus = "unpaid" | "partly_paid" | "paid" | "debited";
/** One line of a supplier payment's history: an amount applied to a document, or the undoing of one (negative). */
export interface SupplierAllocation {
  id: number; balance_id: number; kind: "allocation" | "unallocation" | "payment_reversal" | "debit_note";
  bill_id: number | null; number: string | null; vendor_ref: string | null; po_id: number; po_number: string | null;
  amount: string; allocation_date: string; reverses_id: number | null; standing: boolean;
  /** Whether you may take it off again (roadmap 1.11): the server's answer. */
  can_take_off?: boolean;
}
/** Money paid to a supplier (roadmap 1.10), PV-26-27-000001: allocated to bills, the rest (unallocated) their advance. */
export interface SupplierPayment {
  /** Whether you may reverse it (roadmap 1.11): the server's answer, in the lists the screens read. */
  can_reverse?: boolean;
  id: number; number: string; vendor_id: number; payment_date: string; amount: string; allocated: string;
  unallocated: string; method: ReceiptMethod; reference: string | null; status: ReceiptStatus; created_by: number | null;
  allocations: SupplierAllocation[];
}
export interface SupplierPaymentIn {
  vendor_id: number; amount: string; method: ReceiptMethod; reference?: string; payment_date?: string;
  allocations?: { bill_id: number; amount: string }[];
}
/** A supplier's document with something open (GET /vendors/{id}/open-bills): a bill, or what a PO's receipts from
 *  before bills left payable (no bill). */
export interface OpenDocument {
  balance_id: number; kind: "bill" | "received_before_bills"; bill_id: number | null; number: string | null;
  vendor_ref: string | null; po_id: number; po_number: string; date: string; posting_date: string; due_date: string;
  amount: string; paid: string; debited: string; balance: string; payment_status: SupplierPaymentStatus;
}
/** What a reversal, a cancel or a take-off sends (roadmap 1.11): why (kept in the audit trail) and, when the dialog
 *  asks for one, the business date (left out: the company's today). */
export interface ReverseBody { reason: string; posting_date?: string }
