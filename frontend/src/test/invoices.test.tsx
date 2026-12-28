import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { vi } from "vitest";
import { InvoiceList, InvoicePrint } from "../pages/Invoices";
import SODetail from "../pages/SODetail";
import SOList from "../pages/SOList";
import { NAV } from "../nav";
import { ITEMS, ME, mockApi, partners, renderAt, session, SHIPMENT, SO, STATES, WAREHOUSES, WIDGET } from "./helpers";

const master = { "GET /items": [...ITEMS, WIDGET], "GET /warehouses": WAREHOUSES, "GET /partners": partners, "GET /gst/states": STATES };
const pages = { "/sales/:id": <SODetail />, "/sales/:id/ship": <p>ship</p>, "/invoices": <InvoiceList />,
                "/invoices/:id": <InvoicePrint />, "/sales": <SOList /> };

/** An invoice of SO 9's first shipment (roadmap 1.5): 1 widget at 500, 5 % within Maharashtra. */
const INVOICE = {
  id: 50, number: "INV-26-27-000001", so_id: 9, so_number: "SO-00009", customer_id: 2, invoice_date: "2026-12-16",
  due_date: "2027-01-15", tax_mode: "line", place_of_supply: "27", supply: "intra", b2b: false, net_total: "500.00",
  cgst_total: "12.50", sgst_total: "12.50", igst_total: "0.00", tax_total: "25.00", total: "525.00",
  seller: { name: "Acme Mfg", address: "Plot 12, MIDC\nPune 411001", gstin: "27AAPFU0939F1ZV", state: "27" },
  buyer: { name: "BuyerCo", address: null, gstin: null, state: "27" }, created_by: 4,
  paid: "0.00", balance: "525.00", payment_status: "unpaid",
  lines: [{ id: 51, so_line_id: 21, shipment_line_id: 31, item_id: 8, description: "Widget", uom: "pcs", hsn_code: "19059010",
            gst_rate: "5.00", qty: "1.0000", unit_price: "500.00", taxable_value: "500.00", cgst: "12.50", sgst: "12.50",
            igst: "0.00", tax: "25.00", total: "525.00" }],
};
/** SO 9, 2 widgets: 1 shipped (SHIPMENT 30, uninvoiced) and 1 to ship. */
const PART = { ...SO, status: "partially_shipped", ordered_total: "1050.00", invoiced_total: "0.00", payable: "0.00",
               lines: [{ ...SO.lines[0], shipped_qty: "1.0000", to_ship: "1.0000", cancelled_qty: "0.0000", invoiced_qty: "0.0000" }] };
const SHIP1 = { ...SHIPMENT, lines: [{ ...SHIPMENT.lines[0], qty: "1.0000" }], invoice_id: null, invoice_number: null };

describe("invoices on the order page", () => {
  it("invoices one shipment with its own key, then lists the invoice and links it from the shipment", async () => {
    let order: object = PART, shipments: object[] = [SHIP1], invoices: object[] = [];
    const calls = mockApi({ ...session(ME.sales), ...master, "GET /sales-orders/9": () => ({ body: order }),
      "GET /sales-orders/9/payments": [], "GET /sales-orders/9/shipments": () => ({ body: shipments }),
      "GET /sales-orders/9/invoices": () => ({ body: invoices }),
      "POST /sales-orders/9/shipments/30/invoice": () => {
        order = { ...PART, invoiced_total: "525.00", payable: "525.00", lines: [{ ...PART.lines[0], invoiced_qty: "1.0000" }] };
        shipments = [{ ...SHIP1, invoice_id: 50, invoice_number: INVOICE.number }];
        invoices = [INVOICE];
        return { status: 201, body: { ...INVOICE, order } };
      } });
    renderAt("/sales/9", pages);
    await userEvent.click(await screen.findByRole("button", { name: "Invoice SH-2026-27-00001" }));
    const listed = await screen.findByRole("table", { name: "Invoices" });
    expect([...within(listed).getAllByRole("row")[1].querySelectorAll("td")].map((c) => c.textContent)).toEqual(
      ["INV-26-27-000001", "16-12-2026", "15-01-2027", "₹ 525.00"]);
    expect(within(listed).getByRole("link", { name: "INV-26-27-000001" })).toHaveAttribute("href", "/invoices/50");
    const shipped = screen.getByRole("table", { name: "Shipments" });
    expect(await within(shipped).findByRole("link", { name: "INV-26-27-000001" })).toHaveAttribute("href", "/invoices/50");
    expect(within(shipped).queryByRole("button")).toBeNull();
    const lines = screen.getByRole("table", { name: "Lines" });
    expect(within(lines).getAllByRole("columnheader").map((c) => c.textContent)).toEqual(
      ["Item", "Ordered", "Shipped", "To ship", "Invoiced", "Price"]);
    expect(screen.getByText(/Invoiced/, { selector: "p.total" })).toHaveTextContent("Total ₹ 1,050.00 · Invoiced ₹ 525.00");
    const post = calls.find((c) => c.method === "POST" && c.url.startsWith("/sales-orders"))!;
    expect([post.url, post.body, !!post.headers["Idempotency-Key"]]).toEqual(["/sales-orders/9/shipments/30/invoice", undefined, true]);
  });

  it("takes a payment on what the invoices so far leave due, for accounts", async () => {
    const order = { ...PART, invoiced_total: "525.00", payable: "525.00", lines: [{ ...PART.lines[0], invoiced_qty: "1.0000" }] };
    const calls = mockApi({ ...session(ME.accountant), ...master, "GET /sales-orders/9": order, "GET /sales-orders/9/payments": [],
      "GET /sales-orders/9/shipments": [{ ...SHIP1, invoice_id: 50, invoice_number: INVOICE.number }],
      "GET /sales-orders/9/invoices": [INVOICE], "POST /sales-orders/9/payments": () => ({ body: { ...order, paid: "525.00", payable: "0.00" } }) });
    renderAt("/sales/9", pages);
    expect(await screen.findByLabelText("Payment received (₹)")).toHaveValue("525.00");
    expect(screen.getByText("₹ 525.00 is still to be paid on the invoices so far.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Record payment" }));
    expect(calls.find((c) => c.method === "POST" && c.url.startsWith("/sales-orders"))!.body).toEqual({ amount: "525.00" });
  });

  it("takes no payment before the first invoice", async () => {
    mockApi({ ...session(ME.accountant), ...master, "GET /sales-orders/9": PART, "GET /sales-orders/9/payments": [],
      "GET /sales-orders/9/shipments": [SHIP1], "GET /sales-orders/9/invoices": [] });
    renderAt("/sales/9", pages);
    expect(await screen.findByText("Partly shipped, to ship the rest")).toBeInTheDocument();
    expect(screen.queryByLabelText("Payment received (₹)")).toBeNull();
    expect(screen.queryByRole("button", { name: /Invoice/ })).toBeNull();               // accounts does not invoice
  });
});

describe("cancelling a sales order", () => {
  it("cancels only the unshipped rest of a partly shipped order, and says so", async () => {
    let order: object = { ...PART, can_cancel: true };                       // the server's answer for sales
    const calls = mockApi({ ...session(ME.sales), ...master, "GET /sales-orders/9": () => ({ body: order }),
      "GET /sales-orders/9/payments": [], "GET /sales-orders/9/shipments": [SHIP1], "GET /sales-orders/9/invoices": [],
      "POST /sales-orders/9/cancel": () => {
        order = { ...PART, status: "shipped", net_total: "500.00", tax_total: "25.00", total: "525.00", ordered_total: "525.00",
                  lines: [{ ...PART.lines[0], cancelled_qty: "1.0000", to_ship: "0.0000" }] };
        return { body: order };
      } });
    renderAt("/sales/9", pages);
    await userEvent.click(await screen.findByRole("button", { name: "Cancel the rest…" }));
    const form = screen.getByRole("form", { name: "Cancel the rest" });
    expect(form).toHaveTextContent("Only what is left to ship is cancelled: Widget 1. What has shipped stays on the order and is invoiced.");
    const confirm = within(form).getByRole("button", { name: "Cancel what is left to ship" });
    expect(confirm).toBeDisabled();                                                     // a reason first
    await userEvent.type(within(form).getByLabelText(/Reason/), "customer needs no more");
    await userEvent.click(confirm);
    expect(await screen.findByRole("status")).toHaveTextContent(
      "The unshipped rest of SO-00009 is cancelled (Widget 1); what has shipped stays on the order.");
    expect(await screen.findByText("Shipped, to invoice")).toBeInTheDocument();
    expect(within(screen.getByRole("table", { name: "Lines" })).getAllByRole("columnheader").map((c) => c.textContent)).toEqual(
      ["Item", "Ordered", "Cancelled", "Shipped", "To ship", "Price"]);
    const post = calls.find((c) => c.method === "POST" && c.url.startsWith("/sales-orders"))!;
    expect([post.url, post.body, !!post.headers["Idempotency-Key"]]).toEqual(["/sales-orders/9/cancel", { reason: "customer needs no more" }, true]);
  });

  it("cancels a confirmed order whole, and says so", async () => {
    let order: object = { ...SO, status: "confirmed", can_cancel: true };
    mockApi({ ...session(ME.sales), ...master, "GET /sales-orders/9": () => ({ body: order }),
      "GET /sales-orders/9/payments": [], "GET /sales-orders/9/shipments": [], "GET /sales-orders/9/invoices": [],
      "POST /sales-orders/9/cancel": () => { order = { ...SO, status: "cancelled" }; return { body: order }; } });
    renderAt("/sales/9", pages);
    await userEvent.click(await screen.findByRole("button", { name: "Cancel this order…" }));
    expect(screen.getByRole("form", { name: "Cancel this order" })).toHaveTextContent("The whole order is cancelled and its reserved stock is released.");
    await userEvent.type(screen.getByLabelText(/Reason/), "duplicate order");
    await userEvent.click(screen.getByRole("button", { name: "Cancel the whole order" }));
    expect(await screen.findByRole("status")).toHaveTextContent("SO-00009 is cancelled.");
    expect(await screen.findByText("Cancelled")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Cancel/ })).toBeNull();
  });

  it("is offered to sales only, and never on a shipped or invoiced order", async () => {
    for (const [me, status] of [[ME.accountant, "confirmed"], [ME.sales, "shipped"], [ME.sales, "invoiced"]] as const) {
      mockApi({ ...session(me), ...master, "GET /sales-orders/9": { ...SO, status, can_cancel: false }, "GET /sales-orders/9/payments": [],
        "GET /sales-orders/9/shipments": [], "GET /sales-orders/9/invoices": [] });
      const { unmount } = renderAt("/sales/9", pages);
      expect(await screen.findByRole("heading", { name: "SO-00009" })).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: /^Cancel/ })).toBeNull();
      unmount();
    }
  });
});

describe("the invoice list", () => {
  it("lists the company's invoices newest first with their order and customer, from the Sales menu", async () => {
    mockApi({ ...session(ME.sales), ...master, "GET /invoices": [{ ...INVOICE, id: 52, number: "INV-26-27-000002" }, INVOICE] });
    renderAt("/invoices", pages);
    const table = await screen.findByRole("table", { name: "Invoices" });
    expect(within(table).getAllByRole("row").slice(1).map((r) => [...r.querySelectorAll("td")].map((c) => c.textContent))).toEqual([
      ["INV-26-27-000002", "16-12-2026", "SO-00009", "BuyerCo", "15-01-2027", "₹ 525.00", "₹ 525.00", "Unpaid"],
      ["INV-26-27-000001", "16-12-2026", "SO-00009", "BuyerCo", "15-01-2027", "₹ 525.00", "₹ 525.00", "Unpaid"]]);
    expect(within(table).getByRole("link", { name: "INV-26-27-000002" })).toHaveAttribute("href", "/invoices/52");
    const entry = NAV.find((g) => g.label === "Sales")!.items.find((i) => i.to === "/invoices")!;
    expect([entry.label, entry.show((p) => p === "sales.read"), entry.show(() => false)]).toEqual(["Invoices", true, false]);
  });

  it("says when there is no invoice yet", async () => {
    mockApi({ ...session(ME.sales), ...master, "GET /invoices": [] });
    renderAt("/invoices", pages);
    expect(await screen.findByText("No invoices yet. A shipment is invoiced from its sales order.")).toBeInTheDocument();
  });
});

describe("the printable tax invoice", () => {
  it("shows everything rule 46 asks for: seller, buyer, number, dates, place of supply, lines with HSN and CGST + SGST", async () => {
    mockApi({ ...session(ME.sales), ...master, "GET /invoices/50": INVOICE });
    renderAt("/invoices/50", pages);
    const sheet = await screen.findByRole("article", { name: "Tax invoice" });
    expect(within(sheet).getByRole("heading", { name: "Tax invoice" })).toBeInTheDocument();
    expect(sheet).toHaveTextContent("Invoice numberINV-26-27-000001Invoice date16-12-2026Due date15-01-2027OrderSO-00009");
    expect(sheet).toHaveTextContent("Place of supplyMaharashtra (27)Reverse chargeNo");
    expect(sheet).toHaveTextContent("Acme MfgPlot 12, MIDC Pune 411001GSTIN: 27AAPFU0939F1ZVState: Maharashtra (27)");
    expect(sheet).toHaveTextContent("BuyerCoAddress missingGSTIN: Unregistered (consumer)");
    const lines = within(sheet).getByRole("table", { name: "Invoice lines" });
    expect(within(lines).getAllByRole("columnheader").map((c) => c.textContent).slice(0, 12)).toEqual(
      ["#", "Description", "HSN", "Qty", "Unit", "Rate", "Taxable value", "GST rate", "CGST", "SGST", "Total", "Total"]);
    expect([...within(lines).getAllByRole("row")[1].querySelectorAll("td")].map((c) => c.textContent)).toEqual(
      ["1", "Widget", "19059010", "1", "pcs", "₹ 500.00", "₹ 500.00", "5%", "₹ 12.50", "₹ 12.50", "₹ 525.00"]);
    expect(sheet).toHaveTextContent("Taxable value₹ 500.00CGST₹ 12.50SGST₹ 12.50Invoice total₹ 525.00");
    expect(sheet).toHaveTextContent("For Acme MfgAuthorised signatory");
  });

  it("shows IGST between states, a business buyer's GSTIN, and prints on the Print button", async () => {
    const print = vi.spyOn(window, "print").mockImplementation(() => {});
    mockApi({ ...session(ME.sales), ...master, "GET /invoices/50": { ...INVOICE, supply: "inter", place_of_supply: "29", b2b: true,
      cgst_total: "0.00", sgst_total: "0.00", igst_total: "25.00",
      buyer: { name: "Bengaluru Foods", address: "MG Road, Bengaluru", gstin: "29ABCDE1234F1Z5", state: "29" },
      lines: [{ ...INVOICE.lines[0], cgst: "0.00", sgst: "0.00", igst: "25.00" }] } });
    renderAt("/invoices/50", pages);
    const sheet = await screen.findByRole("article", { name: "Tax invoice" });
    expect(sheet).toHaveTextContent("Place of supplyKarnataka (29)");
    expect(sheet).toHaveTextContent("Bengaluru FoodsMG Road, BengaluruGSTIN: 29ABCDE1234F1Z5State: Karnataka (29)");
    const heads = within(within(sheet).getByRole("table", { name: "Invoice lines" })).getAllByRole("columnheader").map((c) => c.textContent);
    expect(heads).toContain("IGST");
    expect(heads).not.toContain("CGST");
    await userEvent.click(screen.getByRole("button", { name: "Print" }));
    expect(print).toHaveBeenCalledOnce();
    print.mockRestore();
  });

  it("shows a flat invoice from before GST per item with one GST column", async () => {
    mockApi({ ...session(ME.sales), ...master, "GET /invoices/50": { ...INVOICE, tax_mode: "flat", supply: null, place_of_supply: null,
      cgst_total: "0.00", sgst_total: "0.00", lines: [{ ...INVOICE.lines[0], hsn_code: null, gst_rate: null, cgst: null, sgst: null, igst: null }] } });
    renderAt("/invoices/50", pages);
    const sheet = await screen.findByRole("article", { name: "Tax invoice" });
    const heads = within(within(sheet).getByRole("table", { name: "Invoice lines" })).getAllByRole("columnheader").map((c) => c.textContent);
    expect(heads.slice(0, 9)).toEqual(["#", "Description", "HSN", "Qty", "Unit", "Rate", "Taxable value", "GST", "Total"]);
    expect(sheet).toHaveTextContent("Place of supply—");
  });

  it("answers an unknown or another company's invoice plainly", async () => {
    mockApi({ ...session(ME.sales), ...master, "GET /invoices/77": () => ({ status: 404, body: { error: "Invoice not found", detail: null } }) });
    renderAt("/invoices/77", pages);
    expect(await screen.findByRole("alert")).toHaveTextContent("That invoice wasn't found.");
  });
});
