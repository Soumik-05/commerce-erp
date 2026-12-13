export interface Me { id: number; email: string; role: string; company: string; permissions: string[] }
export interface Item { id: number; sku: string; name: string; kind: "raw" | "finished"; uom: string; reorder_level?: string; sale_price?: string }
export interface Partner { id: number; kind: "vendor" | "customer"; name: string; gstin: string | null; payment_terms_days?: number }
export interface Warehouse { id: number; code: string; name: string }
export interface POLine { id: number; item_id: number; qty: string; unit_price: string; received_qty: string; billed_qty: string }
export type POStatus = "draft" | "approved" | "partially_received" | "received" | "rejected" | "cancelled";
export interface PO {
  id: number; number: string; vendor_id: number; status: POStatus; total: string; billed: string; paid: string;
  created_by: number; approved_by: number | null; approved_at: string | null; lines: POLine[];
}
export interface ImportReport {
  ok: boolean; committed: boolean; errors: { sheet: string; row: number; message: string }[]; errors_truncated: boolean;
  sheets: Record<string, { rows: number; create: number; unchanged: number }>; opening_stock_value: string;
  reconciliation?: { stock_value: string; gl_inventory: string; matches: boolean;
    by_warehouse: { warehouse: string; items: number; qty: string; value: string }[] };
}
export type SOStatus = "draft" | "confirmed" | "shipped" | "invoiced" | "paid";
export interface SOLine { item_id: number; qty: string; unit_price: string }
/** total: net plus GST; due: total less paid. */
export interface SO {
  id: number; number: string; customer_id: number; warehouse_id: number; status: SOStatus; net_total: string;
  tax_total: string; total: string; paid: string; due: string; lines: SOLine[];
}
/** A customer or supplier payment: its journal entry id, business date, amount and whether it was reversed. */
export interface Payment { id: number; posting_date: string; amount: string; reversed: boolean }
