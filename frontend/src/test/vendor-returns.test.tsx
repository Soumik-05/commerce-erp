import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Payables } from "../pages/Ledgers";
import PODetail from "../pages/PODetail";
import Reports from "../pages/Reports";
import { SupplierAdvancesReport } from "../pages/SupplierPayments";
import { DebitNoteList, DebitNotePrint, VendorReturnForm } from "../pages/VendorReturns";
import { ITEMS, ME, mockApi, partners, PO, renderAt, session, STATES } from "./helpers";

/** A purchaser (purchase.write): records returns to suppliers (roadmap 1.9). */
const PURCHASER = { id: 7, email: "buyer@x.com", role: "purchaser", company: "Acme",
                    permissions: ["inventory.read", "master.read", "purchase.read", "purchase.write"] };
const WAREHOUSES = [{ id: 3, code: "MAIN", name: "Main", sellable: true }, { id: 4, code: "QUAR", name: "Returns quarantine", sellable: false }];
const PERIODS = { timezone: "Asia/Kolkata", today: "2026-12-28", closed_through: null };
/** PO 7: 10 steel rods received in two receipts (6 and 4), 6 billed at 10.00, 1 already sent back from the first. */
const RECEIVED = { ...PO, status: "received", cycle: "partly_billed", billed: "70.80", paid: "0.00", debited: "0.00", advanced: "0.00",
  lines: [{ id: 11, item_id: 5, qty: "10.0000", unit_price: "10.00", received_qty: "10.0000", billed_qty: "6.0000",
            returned_qty: "1.0000", debited_qty: "0.0000" }] };
const RECEIPTS = [
  { id: 40, number: "GR-00040", warehouse_id: 3, posting_date: "2026-12-10", value: "60.00", status: "posted", created_by: 6,
    payable_at_receipt: false, lines: [{ id: 41, po_line_id: 11, item_id: 5, qty: "6.0000", value: "60.00", returned_qty: "1.0000" }] },
  { id: 42, number: "GR-00042", warehouse_id: 3, posting_date: "2026-12-12", value: "40.00", status: "posted", created_by: 6,
    payable_at_receipt: false, lines: [{ id: 43, po_line_id: 11, item_id: 5, qty: "4.0000", value: "40.00", returned_qty: "0.0000" }] },
];
const NOTE = {
  id: 90, number: "DN-26-27-000001", po_id: 7, vendor_id: 1, return_id: 80, note_date: "2026-12-20", net_total: "20.00",
  cgst_total: "0.00", sgst_total: "0.00", igst_total: "3.60", tax_total: "3.60", total: "23.60", cost: "19.50", variance: "-0.50",
  ap_amount: "23.60", advance_amount: "0.00", supplier_credit_ref: null, gst_reversed: true, gst_note: null, created_by: 7,
  return_number: "RV-26-27-000001", po_number: "PO-00007",
  supplier: { name: "SteelCo", gstin: "19ABCDE1234F1ZX", state_code: "19", address: "Howrah" },
  company: { name: "Acme Mfg", gstin: "27AAPFU0939F1ZV", state_code: "27", address: "Plot 12, MIDC\nPune 411001" },
  lines: [{ id: 91, return_line_id: 81, bill_id: 3, bill_line_id: 31, po_line_id: 11, item_id: 5, qty: "2.0000", unit_price: "10.00",
            value: "20.00", cost: "19.50", gst_rate: "18.00", supply: "inter", cgst: "0.00", sgst: "0.00", igst: "3.60",
            gst_reversed: true, bill_number: "BILL-00003", vendor_ref: "SC/991", bill_date: "2026-12-14" }],
};
const RETURN = {
  id: 80, number: "RV-26-27-000001", po_id: 7, po_number: "PO-00007", vendor_id: 1, warehouse_id: 4, posting_date: "2026-12-20",
  value: "29.25", grni_value: "10.00", status: "posted", reason: "rusted rods", created_by: 7,
  lines: [{ id: 81, receipt_line_id: 41, po_line_id: 11, item_id: 5, qty: "3.0000", value: "29.25", unbilled_qty: "1.0000", grni_value: "10.00" }],
  debit_note: NOTE,
};
const master = { "GET /items": ITEMS, "GET /warehouses": WAREHOUSES, "GET /partners": partners, "GET /gst/states": STATES, "GET /periods": PERIODS };
const poPage = (returns: unknown) => ({ ...master, "GET /purchase-orders/7": RECEIVED, "GET /purchase-orders/7/bills": [],
                                        "GET /purchase-orders/7/receipts": RECEIPTS, "GET /purchase-orders/7/returns": returns });
const pages = { "/purchase/:id": <PODetail />, "/purchase/:id/return": <VendorReturnForm />, "/debit-notes": <DebitNoteList />,
                "/debit-notes/:id": <DebitNotePrint />, "/reports/supplier-advances": <SupplierAdvancesReport /> };
const cells = (row: HTMLElement) => [...row.querySelectorAll("td")].map((c) => c.textContent);
const posts = (calls: { method: string; url: string }[], end: string) => calls.filter((c) => c.method === "POST" && c.url.endsWith(end));

describe("returns to the supplier", () => {
  it("are recorded from the PO's receipts, up to what each brought in less returns, with one key", async () => {
    const calls = mockApi({ ...session(PURCHASER), ...poPage([]),
      "POST /purchase-orders/7/returns": () => ({ status: 201, body: { ...RETURN, po: RECEIVED } }) });
    renderAt("/purchase/7", pages);
    await userEvent.click(await screen.findByRole("link", { name: "Return goods to the supplier" }));
    expect(await screen.findByText(/Can go back 5$/)).toBeInTheDocument();
    expect(screen.getByText(/Received 4 · Already sent back 0 · Can go back 4/)).toBeInTheDocument();
    const from = screen.getByLabelText("From warehouse");
    expect(from).toHaveValue("3");                                                  // where the goods were received
    const record = screen.getByRole("button", { name: "Record the return" });
    const [first] = screen.getAllByLabelText("Send back");
    await userEvent.type(first, "6");
    expect(screen.getByText("Enter a number up to 5.")).toBeInTheDocument();
    expect(record).toBeDisabled();
    await userEvent.clear(first);
    await userEvent.type(first, "3");
    await userEvent.selectOptions(from, "4");
    await userEvent.type(screen.getByLabelText(/Reason/), "rusted rods");
    await userEvent.click(record);
    const [post] = posts(calls, "/purchase-orders/7/returns") as unknown as { body: unknown; headers: Record<string, string> }[];
    expect(post.body).toEqual({ lines: [{ receipt_line_id: 41, qty: "3" }], reason: "rusted rods", warehouse_id: 4 });
    expect(post.headers["Idempotency-Key"]).toBeTruthy();
    expect(await screen.findByRole("status")).toHaveTextContent(
      "RV-26-27-000001 posted: goods worth ₹ 29.25 left stock. Debit note DN-26-27-000001 takes ₹ 23.60 off what is owed to the supplier.");
    expect(screen.getByRole("link", { name: "Open DN-26-27-000001" })).toHaveAttribute("href", "/debit-notes/90");
  });

  it("explain a shortage in plain words and keep the same key when tried again", async () => {
    let n = 0;
    const calls = mockApi({ ...session(PURCHASER), ...poPage([]),
      "POST /purchase-orders/7/returns": () => (++n === 1
        ? { status: 409, body: { error: "Insufficient stock", detail: { item_id: 5, required: "2.0000", available: "1.0000" } } }
        : { status: 201, body: { ...RETURN, debit_note: null, po: RECEIVED } }) });
    renderAt("/purchase/7/return", pages);
    await userEvent.type((await screen.findAllByLabelText("Send back"))[1], "2");
    await userEvent.type(screen.getByLabelText(/Reason/), "wrong grade");
    await userEvent.click(screen.getByRole("button", { name: "Record the return" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Not enough Steel rod in stock: 2 needed, 1 available.");
    await userEvent.click(screen.getByRole("button", { name: "Record the return" }));
    expect(await screen.findByRole("status")).toHaveTextContent("RV-26-27-000001 posted: goods worth ₹ 29.25 left stock.");
    const keys = posts(calls, "/returns").map((c) => (c as unknown as { headers: Record<string, string> }).headers["Idempotency-Key"]);
    expect(keys).toHaveLength(2);
    expect(keys[0]).toBe(keys[1]);
  });

  it("say why value-only lines reverse no GST, and what the supplier owes back", async () => {
    const VALUE_ONLY = "Input GST is not reversed on value-only lines: their bill's last day for a GST credit note (30 November after its financial year, CGST Act section 34(2)) has passed, so this debit note takes only their net amount off what is owed";
    mockApi({ ...session(PURCHASER), ...poPage([]), "POST /purchase-orders/7/returns": () => ({ status: 201, body: {
      ...RETURN, po: RECEIVED, debit_note: { ...NOTE, gst_note: VALUE_ONLY, gst_reversed: false, ap_amount: "15.00", advance_amount: "5.00",
                                             total: "20.00" } } }) });
    renderAt("/purchase/7/return", pages);
    await userEvent.type((await screen.findAllByLabelText("Send back"))[0], "1");
    await userEvent.type(screen.getByLabelText(/Reason/), "late claim");
    await userEvent.click(screen.getByRole("button", { name: "Record the return" }));
    expect(await screen.findByText(`${VALUE_ONLY}.`)).toBeInTheDocument();
    expect(screen.getByText("₹ 5.00 of it is more than this order still owes: the supplier owes it back.")).toBeInTheDocument();
  });

  it("are not offered to people who do not buy, and send receipts from before bills to a reversal", async () => {
    mockApi({ ...session(ME.accountant), ...poPage([]) });
    const page = renderAt("/purchase/7", pages);
    await screen.findByRole("link", { name: "Enter supplier bill" });
    expect(screen.queryByRole("link", { name: "Return goods to the supplier" })).toBeNull();
    page.unmount();
    mockApi({ ...session(PURCHASER), ...poPage([]),
      "GET /purchase-orders/7/receipts": RECEIPTS.map((g) => ({ ...g, payable_at_receipt: true })) });
    renderAt("/purchase/7/return", pages);
    expect(await screen.findByText(/received before supplier bills were recorded: reverse the receipt instead/)).toBeInTheDocument();
  });

  it("are listed on the PO with their debit notes; one without may be reversed by accounts, never by its author", async () => {
    const plain = { ...RETURN, id: 82, number: "RV-26-27-000002", debit_note: null, created_by: 7, can_reverse: true };
    let n = 0;
    const calls = mockApi({ ...session(ME.accountant), ...poPage([RETURN, plain]),
      "POST /purchase-orders/7/returns/82/reverse": () => (++n === 1
        ? { status: 409, body: { error: "Insufficient stock", detail: { item_id: 5, required: "3.0000", available: "0.0000" } } }
        : { body: RECEIVED }) });
    const first = renderAt("/purchase/7", pages);
    const table = await screen.findByRole("table", { name: "Returns to the supplier" });
    const rows = within(table).getAllByRole("row");
    expect(cells(rows[1])).toEqual(["RV-26-27-000001", "20-12-2026", "QUAR", "Steel rod 3", "₹ 29.25", "Posted", "DN-26-27-000001"]);
    expect(within(rows[1]).queryByRole("button")).toBeNull();                  // a debit note: it stands
    await userEvent.click(within(rows[2]).getByRole("button", { name: "Reverse RV-26-27-000002" }));
    await userEvent.type(screen.getByLabelText(/Reason/), "keyed twice");
    await userEvent.click(screen.getByRole("button", { name: "Reverse the return" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Not enough Steel rod in stock: 3 needed, 0 available.");
    await userEvent.click(screen.getByRole("button", { name: "Reverse the return" }));
    await screen.findByRole("table", { name: "Returns to the supplier" });
    const sent = posts(calls, "/returns/82/reverse") as unknown as { body: unknown; headers: Record<string, string> }[];
    expect(sent).toHaveLength(2);
    expect(sent[0].body).toEqual({ reason: "keyed twice" });
    expect(sent[0].headers["Idempotency-Key"]).toBe(sent[1].headers["Idempotency-Key"]);
    first.unmount();

    mockApi({ ...session({ ...ME.accountant, id: 7 }), ...poPage([{ ...plain, can_reverse: false }]) });  // its author: the server says no
    renderAt("/purchase/7", pages);
    const own = await screen.findByRole("table", { name: "Returns to the supplier" });
    expect(within(own).queryByRole("button")).toBeNull();
  });

  it("show on the PO's totals: what debit notes took off, and what the supplier owes back", async () => {
    mockApi({ ...session(ME.accountant), ...poPage([]),
      "GET /purchase-orders/7": { ...RECEIVED, billed: "70.80", debited: "23.60", advanced: "5.00", paid: "40.00" } });
    renderAt("/purchase/7", pages);
    expect((await screen.findByText(/· Paid/)).closest("p")).toHaveTextContent(
      "Total ₹ 100.00 · Billed ₹ 70.80 · Debit notes ₹ 23.60 · Paid ₹ 40.00 · Due ₹ 7.20");
    expect(screen.getByText(/Debit notes took/).closest("p")).toHaveTextContent("Debit notes took ₹ 5.00 more than this order owed: the supplier owes it back");
  });
});

describe("debit notes", () => {
  it("print the bills, both parties, the lines with the GST reversed, and take the supplier's credit note once", async () => {
    let note: object = NOTE;
    const calls = mockApi({ ...session(ME.accountant), ...master, "GET /debit-notes/90": () => ({ body: note }),
      "GET /vendor-returns/80": RETURN,
      "POST /debit-notes/90/supplier-credit-note": () => { note = { ...NOTE, supplier_credit_ref: "SC/CN/17" }; return { body: note }; } });
    renderAt("/debit-notes/90", pages);
    const doc = await screen.findByRole("article", { name: "Debit note" });
    expect(within(doc).getByText("BILL-00003 (SC/991) of 14-12-2026")).toBeInTheDocument();
    expect(await within(doc).findByText("rusted rods")).toBeInTheDocument();
    expect(within(doc).getByText("SteelCo")).toBeInTheDocument();
    expect(within(doc).getByText("State: West Bengal (19)")).toBeInTheDocument();
    const line = within(within(doc).getByRole("table", { name: "Debit note lines" })).getAllByRole("row")[1];
    expect(cells(line)).toEqual(["1", "Steel rod", "BILL-00003", "2", "₹ 10.00", "₹ 20.00", "18%", "₹ 3.60"]);
    expect(within(doc).getByLabelText("Totals")).toHaveTextContent("Debit note total₹ 23.60Taken off what we owe₹ 23.60");
    await userEvent.type(screen.getByLabelText(/The supplier's credit note number/), "SC/CN/17");
    await userEvent.click(screen.getByRole("button", { name: "Record it" }));
    expect(await within(doc).findByText("SC/CN/17")).toBeInTheDocument();
    expect(screen.queryByRole("form", { name: "The supplier's credit note" })).toBeNull();
    const [post] = posts(calls, "/supplier-credit-note") as unknown as { body: unknown; headers: Record<string, string> }[];
    expect(post.body).toEqual({ ref: "SC/CN/17" });
    expect(post.headers["Idempotency-Key"]).toBeTruthy();
  });

  it("mark value-only lines and leave the supplier's credit note to accounts", async () => {
    mockApi({ ...session(PURCHASER), ...master, "GET /vendor-returns/80": RETURN, "GET /debit-notes/90": { ...NOTE, gst_reversed: false,
      gst_note: "Input GST is not reversed on value-only lines", igst_total: "0.00", tax_total: "0.00", total: "20.00",
      lines: [{ ...NOTE.lines[0], igst: "0.00", gst_reversed: false }] } });
    renderAt("/debit-notes/90", pages);
    expect(await screen.findByRole("note")).toHaveTextContent("Input GST is not reversed on value-only lines.");
    expect(screen.getByRole("cell", { name: "18%, not reversed" })).toBeInTheDocument();
    expect(screen.queryByRole("form", { name: "The supplier's credit note" })).toBeNull();
    expect(screen.getByText("The supplier's own credit note is awaited. Accounts records its number.")).toBeInTheDocument();
  });

  it("are listed newest first, each with the supplier's credit note or that it is awaited", async () => {
    mockApi({ ...session(PURCHASER), "GET /debit-notes": [NOTE, { ...NOTE, id: 89, number: "DN-26-27-000000", supplier_credit_ref: "SC/CN/1" }] });
    renderAt("/debit-notes", pages);
    const rows = within(await screen.findByRole("table", { name: "Debit notes" })).getAllByRole("row");
    expect(cells(rows[1])).toEqual(["DN-26-27-000001", "20-12-2026", "PO-00007", "SteelCo", "BILL-00003 (SC/991) of 14-12-2026", "₹ 23.60", "Awaited"]);
    expect(cells(rows[2])[6]).toBe("SC/CN/1");
  });
});

describe("supplier advances and payables", () => {
  it("list what suppliers owe back, per payment (roadmap 1.10), equal to the account", async () => {
    mockApi({ ...session(ME.accountant), "GET /reports/supplier-advances": { vendors: [{ vendor_id: 1, vendor: "SteelCo",
      unallocated: "5.00", payments: [{ id: 60, number: "PV-26-27-000001", payment_date: "2026-12-20", amount: "80.00",
                                        unallocated: "5.00" }] }],
      total: "5.00", account_balance: "5.00", matches: true } });
    renderAt("/reports/supplier-advances", pages);
    const row = within(await screen.findByRole("table", { name: "Supplier advances" })).getAllByRole("row")[1];
    expect(cells(row)).toEqual(["SteelCo", "PV-26-27-000001", "20-12-2026", "₹ 80.00", "₹ 5.00"]);
    expect(within(row).getByRole("link", { name: "PV-26-27-000001" })).toHaveAttribute("href", "/supplier-payments/60");
    expect(screen.getByRole("status")).toHaveTextContent("Equals the supplier advances account (1500).");
  });

  it("are on the reports page, and payables show what debit notes took off each bill", async () => {
    mockApi({ ...session(ME.accountant), "GET /reports/payables": { lines: [{ vendor_id: 1, vendor: "SteelCo", po_id: 7, po_number: "PO-00007",
      kind: "bill", bill_id: 3, number: "BILL-00003", vendor_ref: "SC/991", date: "2026-12-14", due_date: "2027-01-13", days_overdue: 0,
      amount: "70.80", debited: "23.60", paid: "0.00", open: "47.20", payment_status: "unpaid" }], total: "47.20", account_balance: "47.20" } });
    renderAt("/reports/payables", { "/reports/payables": <Payables /> });
    const row = within(await screen.findByRole("table", { name: "Payables" })).getAllByRole("row")[1];
    expect(cells(row).slice(-5)).toEqual(["₹ 70.80", "₹ 23.60", "₹ 0.00", "₹ 47.20", "Unpaid"]);
    mockApi({ ...session(ME.accountant) });
    renderAt("/reports", { "/reports": <Reports /> });
    expect(await screen.findByRole("link", { name: /Supplier advances/ })).toHaveAttribute("href", "/reports/supplier-advances");
  });
});
