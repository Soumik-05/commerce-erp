import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactElement } from "react";
import PODetail from "../pages/PODetail";
import { MODetail } from "../pages/Production";
import { ReceiptDetail } from "../pages/Receipts";
import SODetail from "../pages/SODetail";
import { SupplierPaymentDetail } from "../pages/SupplierPayments";
import { ITEMS, ME, mockApi, partners, PO, renderAt, session, SHIPMENT, SO, STATES, WIDGET } from "./helpers";

/** Reversals in the screens (roadmap 1.11): every button, per kind, with its four checks. The server says who may
 *  (can_reverse, can_take_off, can_cancel); the page shows the button only then, asks a reason and an optional date,
 *  sends them with one Idempotency-Key that a retry reuses, reloads after the server's yes, and explains a refusal in
 *  plain language with the server's own words under it. */
const PERIODS = { timezone: "Asia/Kolkata", today: "2026-12-28", closed_through: null };
const master = { "GET /items": [...ITEMS, WIDGET], "GET /warehouses": [{ id: 3, code: "MAIN", name: "Main", sellable: true }],
                 "GET /partners": partners, "GET /gst/states": STATES, "GET /periods": PERIODS };

const RECEIVED = { ...PO, status: "received", cycle: "billed", billed: "40.00", paid: "0.00", debited: "0.00", advanced: "0.00",
  lines: [{ ...PO.lines[0], received_qty: "4.0000", billed_qty: "4.0000", returned_qty: "0.0000", debited_qty: "0.0000" }] };
const GR = { id: 40, number: "GR-00040", warehouse_id: 3, posting_date: "2026-12-10", value: "40.00", status: "posted", created_by: 6,
  payable_at_receipt: false, lines: [{ id: 41, po_line_id: 11, item_id: 5, qty: "4.0000", value: "40.00", returned_qty: "0.0000" }] };
const BILL = { id: 3, number: "BILL-00003", po_id: 7, vendor_id: 1, vendor_ref: "SC/991", bill_date: "2026-12-14",
  due_date: "2027-01-13", status: "posted", value: "40.00", variance: "0.00", posting_date: "2026-12-14", created_by: 2,
  approved_by: null, net_total: "40.00", tax_total: "0.00", cgst_total: "0.00", sgst_total: "0.00", igst_total: "0.00",
  supply: "intra", paid: "0.00", debited: "0.00", balance: "40.00", payment_status: "unpaid", lines: [] };
const poPage = (flag: boolean) => ({ ...master, "GET /purchase-orders/7": RECEIVED, "GET /purchase-orders/7/returns": [],
  "GET /purchase-orders/7/receipts": [{ ...GR, can_reverse: flag }], "GET /purchase-orders/7/bills": [{ ...BILL, can_reverse: flag }] });

const SHIPPED = { ...SO, status: "shipped", lines: [{ ...SO.lines[0], shipped_qty: "2.0000", to_ship: "0.0000" }] };
const soPage = (flag: boolean, order: object = SHIPPED) => ({ ...master, "GET /sales-orders/9": order,
  "GET /sales-orders/9/payments": [], "GET /sales-orders/9/invoices": [], "GET /sales-orders/9/returns": [],
  "GET /sales-orders/9/shipments": [{ ...SHIPMENT, invoice_id: null, invoice_number: null, can_reverse: flag }] });

const allocation = (flag: boolean) => ({ id: 1, invoice_id: 50, invoice_number: "INV-26-27-000001", so_id: 9, amount: "118.00",
  kind: "allocation", allocation_date: "2026-12-20", reverses_id: null, standing: true, can_take_off: flag });
const RC = { id: 70, number: "RC-26-27-000001", customer_id: 2, receipt_date: "2026-12-20", amount: "500.00", allocated: "118.00",
  unallocated: "382.00", method: "bank", reference: null, status: "posted", created_by: 5 };
const rcPage = (flag: boolean) => ({ ...master, "GET /receipts/70": { ...RC, can_reverse: flag, allocations: [allocation(flag)] } });

const PV = { id: 60, number: "PV-26-27-000001", vendor_id: 1, payment_date: "2026-12-20", amount: "500.00", allocated: "40.00",
  unallocated: "460.00", method: "bank", reference: null, status: "posted", created_by: 5 };
const pvAllocation = (flag: boolean) => ({ id: 2, balance_id: 30, kind: "allocation", bill_id: 3, number: "BILL-00003",
  vendor_ref: "SC/991", po_id: 7, po_number: "PO-00007", amount: "40.00", allocation_date: "2026-12-20", reverses_id: null,
  standing: true, can_take_off: flag });
const pvPage = (flag: boolean) => ({ ...master,
  "GET /supplier-payments/60": { ...PV, can_reverse: flag, allocations: [pvAllocation(flag)] } });

const MO = { id: 12, number: "MO-00012", item_id: 8, warehouse_id: 3, qty: "2.0000", status: "completed", cost: "180.00" };
const moPage = (flag: boolean) => ({ ...master, "GET /production-orders/12": { ...MO, can_reverse: flag } });

const SR = { id: 60, number: "SR-26-27-000001", so_id: 9, so_number: "SO-00009", shipment_id: 30, shipment_number: SHIPMENT.number,
  warehouse_id: 3, posting_date: "2026-12-20", value: "50.00", status: "posted", reason: "crushed packets", created_by: 4,
  credit_note_id: null, credit_note_number: null,
  lines: [{ id: 61, shipment_line_id: 31, so_line_id: 21, item_id: 8, qty: "0.5000", value: "50.00" }] };
const srPage = (flag: boolean) => ({ ...soPage(false, { ...SHIPPED, status: "invoiced" }),
  "GET /sales-orders/9/returns": [{ ...SR, can_reverse: flag }] });
const RV = { id: 82, number: "RV-26-27-000002", po_id: 7, po_number: "PO-00007", vendor_id: 1, warehouse_id: 3,
  posting_date: "2026-12-22", value: "9.75", grni_value: "10.00", status: "posted", reason: "short length", created_by: 7,
  lines: [{ id: 83, receipt_line_id: 41, po_line_id: 11, item_id: 5, qty: "1.0000", value: "9.75", unbilled_qty: "1.0000",
            grni_value: "10.00" }], debit_note: null };
const rvPage = (flag: boolean) => ({ ...poPage(false), "GET /purchase-orders/7/returns": [{ ...RV, can_reverse: flag }] });

interface Case {
  name: string; at: string; pages: Record<string, ReactElement>; page: (flag: boolean) => Record<string, unknown>;
  button: string; confirm: string; post: string; withDate?: boolean;
  refusal: { error: string; says: string };
}
const CASES: Case[] = [
  { name: "a goods receipt", at: "/purchase/7", pages: { "/purchase/:id": <PODetail /> }, page: poPage,
    button: "Reverse GR-00040", confirm: "Reverse the goods receipt", post: "/purchase-orders/7/receipts/40/reverse",
    refusal: { error: "Reverse the supplier bills first", says: "Some of this receipt is already billed. Reverse those supplier bills first." } },
  { name: "a supplier bill", at: "/purchase/7", pages: { "/purchase/:id": <PODetail /> }, page: poPage,
    button: "Reverse BILL-00003", confirm: "Reverse the supplier bill", post: "/purchase-orders/7/bills/3/reverse",
    refusal: { error: "Reverse the supplier payments first",
               says: "Payments are applied to this. Reverse those supplier payments (or take their allocations off) first." } },
  { name: "a supplier payment", at: "/supplier-payments/60", pages: { "/supplier-payments/:id": <SupplierPaymentDetail /> },
    page: pvPage, button: "Reverse this payment…", confirm: "Reverse the payment", post: "/supplier-payments/60/reverse",
    refusal: { error: "This date is in a closed period",
               says: "That date is in a month whose books are closed. Choose a later date, or leave it empty to use today." } },
  { name: "a supplier payment's allocation", at: "/supplier-payments/60", pages: { "/supplier-payments/:id": <SupplierPaymentDetail /> },
    page: pvPage, button: "Take off ₹ 40.00 from BILL-00003", confirm: "Take the allocation off",
    post: "/supplier-payments/60/allocations/2/reverse",
    refusal: { error: "Already reversed", says: "This has already been reversed. Reload the page to see it." } },
  { name: "a customer receipt", at: "/receipts/70", pages: { "/receipts/:id": <ReceiptDetail /> }, page: rcPage,
    button: "Reverse this receipt…", confirm: "Reverse the receipt", post: "/receipts/70/reverse",
    refusal: { error: "This receipt has refunds", says: "Money from this receipt was refunded to the customer, so it can't be reversed." } },
  { name: "a customer receipt's allocation", at: "/receipts/70", pages: { "/receipts/:id": <ReceiptDetail /> }, page: rcPage,
    button: "Take off ₹ 118.00 from INV-26-27-000001", confirm: "Take the allocation off", post: "/receipts/70/allocations/1/reverse",
    refusal: { error: "You cannot reverse your own posting",
               says: "You can't reverse something you posted yourself. Ask another accountant or an admin." } },
  { name: "a shipment", at: "/sales/9", pages: { "/sales/:id": <SODetail /> }, page: (f) => soPage(f),
    button: "Reverse SH-2026-27-00001", confirm: "Reverse the shipment", post: "/sales-orders/9/shipments/30/reverse",
    refusal: { error: "This shipment is invoiced: it needs a credit note (roadmap 1.7)",
               says: "This shipment is invoiced, so it can't be reversed. Its goods come back with a return and a credit note." } },
  { name: "a production completion", at: "/production/12", pages: { "/production/:id": <MODetail /> }, page: moPage,
    button: "Reverse the completion…", confirm: "Reverse the completion", post: "/production-orders/12/completion/reverse",
    refusal: { error: "Stock from this posting may already have been used",
               says: "This stock has already been used or moved on, so it can't be taken back out. Use a return document instead." } },
  { name: "a sales return", at: "/sales/9", pages: { "/sales/:id": <SODetail /> }, page: srPage,
    button: "Reverse SR-26-27-000001", confirm: "Reverse the return", post: "/sales-orders/9/returns/60/reverse",
    refusal: { error: "This return has a credit note: it stands", says: "This return has a credit note, so it stands and can't be reversed." } },
  { name: "a return to vendor", at: "/purchase/7", pages: { "/purchase/:id": <PODetail /> }, page: rvPage,
    button: "Reverse RV-26-27-000002", confirm: "Reverse the return", post: "/purchase-orders/7/returns/82/reverse",
    refusal: { error: "This return has a debit note: it stands",
               says: "This return has a debit note, so it stands. The supplier's credit note settles it; it can't be reversed." } },
  { name: "an order (cancel)", at: "/sales/9", pages: { "/sales/:id": <SODetail /> }, withDate: false,
    page: (f) => soPage(false, { ...SO, status: "confirmed", can_cancel: f }),
    button: "Cancel this order…", confirm: "Cancel the whole order", post: "/sales-orders/9/cancel",
    refusal: { error: "Cannot cancel an order in status shipped",
               says: "This order is shipped now, so it can't be cancelled. Goods already shipped come back with a return." } },
];

/** Opens the dialog, gives a reason (and a date where it takes one) and confirms. */
async function reverse(c: Case, reason = "keyed by mistake") {
  await userEvent.click(await screen.findByRole("button", { name: c.button }));
  const form = (await screen.findByRole("button", { name: c.confirm })).closest("form")!;
  await userEvent.type(within(form).getByLabelText(/Reason/), reason);
  if (c.withDate !== false) await userEvent.type(within(form).getByLabelText("Date (optional)"), "21-12-2026");
  await userEvent.click(within(form).getByRole("button", { name: c.confirm }));
}
const sent = (calls: { method: string; url: string; body: unknown; headers: Record<string, string> }[], c: Case) =>
  calls.filter((x) => x.method === "POST" && x.url === c.post);

describe.each(CASES)("reversing $name", (c) => {
  const body = c.withDate === false ? { reason: "keyed by mistake" } : { reason: "keyed by mistake", posting_date: "2026-12-21" };

  it("asks a reason and a date, sends them with a key, and reloads: the button goes", async () => {
    let done = false;
    const calls = mockApi({ ...session(ME.admin), ...c.page(true),
      ...Object.fromEntries(Object.entries(c.page(true)).map(([k, v]) => [k, () => ({ body: done ? reloaded(v) : v })])),
      [`POST ${c.post}`]: () => { done = true; return { body: {} }; } });
    renderAt(c.at, c.pages);
    await reverse(c);
    const [post] = sent(calls, c);
    expect(post.body).toEqual(body);
    expect(post.headers["Idempotency-Key"]).toBeTruthy();
    expect(await screen.findByRole("heading", { level: 1 })).toBeInTheDocument();
    await vi.waitFor(() => expect(screen.queryByRole("button", { name: c.button })).toBeNull());
    expect(screen.queryByRole("button", { name: c.confirm })).toBeNull();                         // the dialog closed
  });

  it("explains a refusal in plain language, with the server's words under it", async () => {
    mockApi({ ...session(ME.admin), ...c.page(true), [`POST ${c.post}`]: () => ({ status: 409, body: { error: c.refusal.error } }) });
    renderAt(c.at, c.pages);
    await reverse(c);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(c.refusal.says);
    expect(alert).toHaveTextContent(`Server said: ${c.refusal.error}`);
  });

  it("sends the same key again when the first answer never came, so it never reverses twice", async () => {
    let n = 0;
    const calls = mockApi({ ...session(ME.admin), ...c.page(true),
      [`POST ${c.post}`]: () => { if (++n === 1) throw new TypeError("Failed to fetch"); return { body: {} }; } });
    renderAt(c.at, c.pages);
    await reverse(c);
    expect(await screen.findByRole("alert")).toHaveTextContent("Can't reach the server.");
    await userEvent.click(screen.getByRole("button", { name: c.confirm }));                       // retry: same reason and date
    await vi.waitFor(() => expect(sent(calls, c)).toHaveLength(2));
    const [first, second] = sent(calls, c);
    expect(second.headers["Idempotency-Key"]).toBe(first.headers["Idempotency-Key"]);
    expect(second.body).toEqual(first.body);
  });

  it("is not offered when the server says this user may not (their own posting)", async () => {
    mockApi({ ...session(ME.accountant), ...c.page(false) });
    renderAt(c.at, c.pages);
    expect(await screen.findByRole("heading", { level: 1 })).toBeInTheDocument();
    await screen.findAllByRole("table").catch(() => null);
    expect(screen.queryByRole("button", { name: c.button })).toBeNull();
  });
});

/** A GET answer as the server gives it after the reversal: nothing left to reverse there. */
function reloaded(v: unknown): unknown {
  if (Array.isArray(v)) return v.map(reloaded);
  if (v && typeof v === "object") {
    const o = v as Record<string, unknown>;
    return Object.fromEntries(Object.entries(o).map(([k, x]) =>
      [k, k === "can_reverse" || k === "can_take_off" || k === "can_cancel" ? false : Array.isArray(x) ? reloaded(x) : x]));
  }
  return v;
}

describe("the reversal dialog", () => {
  it("needs a reason of 3 characters, and Never mind closes it sending nothing", async () => {
    const calls = mockApi({ ...session(ME.admin), ...poPage(true) });
    renderAt("/purchase/7", { "/purchase/:id": <PODetail /> });
    await userEvent.click(await screen.findByRole("button", { name: "Reverse GR-00040" }));
    const form = screen.getByRole("form", { name: "Reverse GR-00040" });
    expect(form).toHaveTextContent("The goods go back out of stock at the value they came in with");
    const confirm = within(form).getByRole("button", { name: "Reverse the goods receipt" });
    expect(confirm).toBeDisabled();
    await userEvent.type(within(form).getByLabelText(/Reason/), "ab");
    expect(confirm).toBeDisabled();
    await userEvent.click(within(form).getByRole("button", { name: "Never mind" }));
    expect(screen.queryByRole("form", { name: "Reverse GR-00040" })).toBeNull();
    expect(calls.filter((x) => x.method === "POST" && x.url.includes("/reverse"))).toEqual([]);
  });
});
