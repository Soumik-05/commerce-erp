import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Warehouses } from "../pages/Master";
import { ReceiptDetail } from "../pages/Receipts";
import { CreditNoteList, CreditNotePrint, ReturnForm } from "../pages/Returns";
import SODetail from "../pages/SODetail";
import { NAV } from "../nav";
import { ITEMS, ME, mockApi, partners, renderAt, session, SHIPMENT, SO, STATES, WIDGET } from "./helpers";

/** MAIN, where orders ship from, and QUAR, a returns quarantine whose stock is not for sale (roadmap 1.7). */
const WAREHOUSES = [{ id: 3, code: "MAIN", name: "Main", sellable: true }, { id: 4, code: "QUAR", name: "Returns quarantine", sellable: false }];
const master = { "GET /items": [...ITEMS, WIDGET], "GET /warehouses": WAREHOUSES, "GET /partners": partners, "GET /gst/states": STATES,
                 "GET /periods": { timezone: "Asia/Kolkata", today: "2026-12-28", closed_through: null } };
const pages = { "/sales/:id": <SODetail />, "/sales/:id/shipments/:shipment/return": <ReturnForm />,
                "/credit-notes": <CreditNoteList />, "/credit-notes/:id": <CreditNotePrint />, "/receipts/:id": <ReceiptDetail />,
                "/warehouses": <Warehouses /> };
/** SO 9: 2 widgets shipped by SHIPMENT 30, invoiced by INV-26-27-000001 (1050.00), half of one already back. */
const SHIPPED = { ...SO, status: "invoiced", ordered_total: "1050.00", invoiced_total: "1050.00", payable: "1050.00",
                  credited: "0.00", lines: [{ ...SO.lines[0], shipped_qty: "2.0000", to_ship: "0.0000", invoiced_qty: "2.0000" }] };
const SHIP = { ...SHIPMENT, invoice_id: 50, invoice_number: "INV-26-27-000001",
               lines: [{ ...SHIPMENT.lines[0], returned_qty: "0.5000" }] };
const RETURN = {
  id: 60, number: "SR-26-27-000001", so_id: 9, so_number: "SO-00009", shipment_id: 30, shipment_number: SHIP.number,
  warehouse_id: 4, posting_date: "2026-12-20", value: "50.00", status: "posted", reason: "crushed packets", created_by: 4,
  credit_note_id: null, credit_note_number: null,
  lines: [{ id: 61, shipment_line_id: 31, so_line_id: 21, item_id: 8, qty: "0.5000", value: "50.00" }],
};
const NOTE = {
  id: 70, number: "CN-26-27-000001", so_id: 9, so_number: "SO-00009", invoice_id: 50, invoice_number: "INV-26-27-000001",
  invoice_date: "2026-12-16", return_id: 60, customer_id: 2, note_date: "2026-12-21", reason: "crushed packets",
  tax_mode: "line", place_of_supply: "27", supply: "intra", b2b: false, net_total: "250.00", cgst_total: "6.25",
  sgst_total: "6.25", igst_total: "0.00", tax_total: "12.50", total: "262.50",
  seller: { name: "Acme Mfg", address: "Plot 12, MIDC\nPune 411001", gstin: "27AAPFU0939F1ZV", state: "27" },
  buyer: { name: "BuyerCo", address: "Shop 4, Pune", gstin: null, state: "27" }, created_by: 4,
  lines: [{ id: 71, invoice_line_id: 51, return_line_id: 61, item_id: 8, description: "Widget", uom: "pcs", hsn_code: "19059010",
            gst_rate: "5.00", qty: "0.5000", unit_price: "500.00", taxable_value: "250.00", cgst: "6.25", sgst: "6.25",
            igst: "0.00", tax: "12.50", total: "262.50" }],
};
const order = (returns: unknown[]) => ({ ...master, "GET /sales-orders/9": SHIPPED, "GET /sales-orders/9/payments": [],
  "GET /sales-orders/9/shipments": [SHIP], "GET /sales-orders/9/invoices": [], "GET /sales-orders/9/returns": returns });
const cells = (row: HTMLElement) => [...row.querySelectorAll("td")].map((c) => c.textContent);

describe("sales returns", () => {
  it("are recorded from an invoiced shipment, into the shipment's warehouse or a quarantine, with one key", async () => {
    const calls = mockApi({ ...session(ME.sales), ...order([]),
      "POST /sales-orders/9/shipments/30/returns": () => ({ status: 201, body: { ...RETURN, order: SHIPPED } }) });
    renderAt("/sales/9", pages);
    await userEvent.click(await screen.findByRole("link", { name: `Return goods of ${SHIP.number}` }));
    await screen.findByText(/Can come back 1.5/);
    const into = screen.getByLabelText("Into warehouse");
    expect(into).toHaveValue("3");                                                          // the shipment's warehouse
    expect(within(into).getByRole("option", { name: "QUAR — Returns quarantine (not for sale)" })).toBeInTheDocument();
    const record = screen.getByRole("button", { name: "Record the return" });
    await userEvent.type(screen.getByLabelText("Came back"), "2");
    expect(screen.getByText("Enter a number up to 1.5.")).toBeInTheDocument();
    expect(record).toBeDisabled();
    await userEvent.clear(screen.getByLabelText("Came back"));
    await userEvent.type(screen.getByLabelText("Came back"), "0.5");
    await userEvent.selectOptions(into, "4");
    expect(screen.getByText("Stock in QUAR is not for sale: no order takes it from there.")).toBeInTheDocument();
    expect(record).toBeDisabled();                                                          // a reason first
    await userEvent.type(screen.getByLabelText(/Reason/), "crushed packets");
    await userEvent.click(record);
    const post = calls.find((c) => c.method === "POST" && c.url.endsWith("/returns"))!;
    expect(post.body).toEqual({ lines: [{ line_id: 31, qty: "0.5" }], reason: "crushed packets", warehouse_id: 4 });
    expect(post.headers["Idempotency-Key"]).toBeTruthy();
    expect(await screen.findByRole("status")).toHaveTextContent("SR-26-27-000001 posted: the goods are back in stock at ₹ 50.00.");
  });

  it("are listed on the order: sales issues the credit note, accounts may reverse one without it", async () => {
    let returns: object[] = [{ ...RETURN, can_reverse: true }];             // the server's answer for an admin
    const calls = mockApi({ ...session(ME.admin), ...order([]), "GET /sales-orders/9/returns": () => ({ body: returns }),
      "POST /sales-orders/9/returns/60/credit-note": () => {
        returns = [{ ...RETURN, credit_note_id: 70, credit_note_number: NOTE.number }];
        return { status: 201, body: { ...NOTE, order: SHIPPED } };
      } });
    renderAt("/sales/9", pages);
    const table = await screen.findByRole("table", { name: "Returns" });
    expect(cells(within(table).getAllByRole("row")[1]).slice(0, 6)).toEqual(
      ["SR-26-27-000001", "20-12-2026", "QUAR", "Widget 0.5", "₹ 50.00", "Posted"]);
    expect(within(table).getByRole("button", { name: "Reverse SR-26-27-000001" })).toBeInTheDocument();
    await userEvent.click(within(table).getByRole("button", { name: "Credit note for SR-26-27-000001" }));
    expect(await within(table).findByRole("link", { name: NOTE.number })).toHaveAttribute("href", "/credit-notes/70");
    expect(within(table).queryByRole("button", { name: "Reverse SR-26-27-000001" })).not.toBeInTheDocument();   // it stands
    expect(calls.filter((c) => c.url.endsWith("/credit-note"))[0].headers["Idempotency-Key"]).toBeTruthy();
  });

  it("show sales no reverse button", async () => {
    mockApi({ ...session(ME.sales), ...order([RETURN]) });
    renderAt("/sales/9", pages);
    const table = await screen.findByRole("table", { name: "Returns" });
    expect(within(table).getByRole("button", { name: "Credit note for SR-26-27-000001" })).toBeInTheDocument();
    expect(within(table).queryByRole("button", { name: /Reverse/ })).not.toBeInTheDocument();
  });

  it("show accounts no credit note button, and reverse with a reason", async () => {
    const calls = mockApi({ ...session(ME.accountant), ...order([{ ...RETURN, can_reverse: true }]),
      "POST /sales-orders/9/returns/60/reverse": { ...RETURN, status: "reversed" } });
    renderAt("/sales/9", pages);
    const table = await screen.findByRole("table", { name: "Returns" });
    expect(within(table).queryByRole("button", { name: /Credit note/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /Return goods/ })).not.toBeInTheDocument();       // sales records returns
    await userEvent.click(within(table).getByRole("button", { name: "Reverse SR-26-27-000001" }));
    const form = screen.getByRole("form", { name: "Reverse SR-26-27-000001" });
    await userEvent.type(within(form).getByLabelText(/Reason/), "keyed twice");
    await userEvent.click(within(form).getByRole("button", { name: "Reverse the return" }));
    expect(calls.find((c) => c.url.endsWith("/reverse"))!.body).toEqual({ reason: "keyed twice" });
  });
});

describe("credit notes", () => {
  it("are in the Sales menu for those who read sales", () => {
    const item = NAV.find((g) => g.label === "Sales")!.items.find((i) => i.to === "/credit-notes")!;
    expect(item.label).toBe("Credit notes");
    expect([ME.sales, ME.accountant].map((me) => item.show((p) => me.permissions.includes(p)))).toEqual([true, true]);
  });

  it("list newest first and print with the original invoice and the GST split", async () => {
    mockApi({ ...session(ME.accountant), ...master, "GET /credit-notes": [NOTE], "GET /credit-notes/70": NOTE });
    renderAt("/credit-notes", pages);
    const table = await screen.findByRole("table", { name: "Credit notes" });
    expect(cells(within(table).getAllByRole("row")[1])).toEqual(
      ["CN-26-27-000001", "21-12-2026", "INV-26-27-000001", "SO-00009", "BuyerCo", "₹ 262.50"]);
    await userEvent.click(within(table).getByRole("link", { name: NOTE.number }));
    const note = await screen.findByRole("article", { name: "Credit note" });
    expect(within(note).getByText("INV-26-27-000001 of 16-12-2026")).toBeInTheDocument();
    expect(within(note).getByText("crushed packets")).toBeInTheDocument();
    const lines = within(note).getByRole("table", { name: "Credit note lines" });
    expect(cells(within(lines).getAllByRole("row")[1])).toEqual(
      ["1", "Widget", "19059010", "0.5", "pcs", "₹ 500.00", "₹ 250.00", "5%", "₹ 6.25", "₹ 6.25", "₹ 262.50"]);
  });
});

describe("refunds", () => {
  const RECEIPT = { id: 80, number: "RC-26-27-000001", customer_id: 2, receipt_date: "2026-12-20", amount: "500.00",
    allocated: "0.00", unallocated: "500.00", refunded: "0.00", method: "bank", reference: null, status: "posted",
    created_by: 1, allocations: [], refunds: [] };
  it("give back part of an advance, never more than it", async () => {
    let receipt: object = RECEIPT;
    const calls = mockApi({ ...session(ME.accountant), ...master, "GET /receipts/80": () => ({ body: receipt }),
      "POST /receipts/80/refunds": () => {
        receipt = { ...RECEIPT, unallocated: "300.00", refunded: "200.00", refunds: [
          { id: 1, number: "RF-26-27-000001", refund_date: "2026-12-28", amount: "200.00", method: "upi", reference: null,
            reason: "order cancelled", created_by: 5 }] };
        return { status: 201, body: receipt };
      } });
    renderAt("/receipts/80", pages);
    await userEvent.click(await screen.findByRole("button", { name: "Refund…" }));
    const form = screen.getByRole("form", { name: "Refund the advance" });
    await userEvent.type(within(form).getByLabelText("Amount given back"), "600");
    expect(within(form).getByText("The advance is only ₹ 500.00.")).toBeInTheDocument();
    await userEvent.clear(within(form).getByLabelText("Amount given back"));
    await userEvent.type(within(form).getByLabelText("Amount given back"), "200");
    expect(within(form).queryByRole("option", { name: "Other" })).not.toBeInTheDocument();
    await userEvent.selectOptions(within(form).getByLabelText("Method"), "upi");
    await userEvent.type(within(form).getByLabelText(/Reason/), "order cancelled");
    await userEvent.click(within(form).getByRole("button", { name: "Give the money back" }));
    const post = calls.find((c) => c.method === "POST" && c.url === "/receipts/80/refunds")!;
    expect(post.body).toEqual({ amount: "200", method: "upi", reason: "order cancelled" });
    expect(post.headers["Idempotency-Key"]).toBeTruthy();
    const refunds = await screen.findByRole("table", { name: "Refunds" });
    expect(cells(within(refunds).getAllByRole("row")[1])).toEqual(["RF-26-27-000001", "28-12-2026", "UPI", "order cancelled", "₹ 200.00"]);
  });
});

describe("warehouses for sale", () => {
  it("are marked and an admin stops selling from one", async () => {
    const calls = mockApi({ ...session(ME.admin), ...master, "PATCH /warehouses/3": { ...WAREHOUSES[0], sellable: false } });
    renderAt("/warehouses", pages);
    const table = await screen.findByRole("table", { name: "Warehouses" });
    expect(cells(within(table).getAllByRole("row")[2]).slice(0, 3)).toEqual(["QUAR", "Returns quarantine", "Not for sale"]);
    await userEvent.click(within(table).getByRole("button", { name: "Stop selling from MAIN" }));
    expect(calls.find((c) => c.method === "PATCH")!.body).toEqual({ sellable: false });
  });

  it("are added not for sale when the box is cleared", async () => {
    const calls = mockApi({ ...session(ME.admin), ...master, "POST /warehouses": { id: 5 } });
    renderAt("/warehouses", pages);
    await userEvent.type(await screen.findByLabelText(/Code/), "quar");
    await userEvent.type(screen.getByLabelText("Name"), "Returns quarantine");
    await userEvent.click(screen.getByLabelText("Stock here is for sale"));
    await userEvent.click(screen.getByRole("button", { name: "Add warehouse" }));
    expect(calls.find((c) => c.method === "POST" && c.url === "/warehouses")!.body)
      .toEqual({ code: "QUAR", name: "Returns quarantine", sellable: false });
  });

  it("show sales no toggle", async () => {
    mockApi({ ...session(ME.sales), ...master });
    renderAt("/warehouses", pages);
    const table = await screen.findByRole("table", { name: "Warehouses" });
    expect(within(table).queryByRole("button")).not.toBeInTheDocument();
  });
});
