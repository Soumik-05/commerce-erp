/** GST on the screens (roadmap 1.4): each order line's tax as the API froze it, the place of supply of a new order,
 *  GST on bill entry with the server's preview, and the GST summary. The screens never compute tax themselves. */
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { NewBill } from "../pages/Bills";
import GstSummary from "../pages/Gst";
import NewSO from "../pages/NewSO";
import Reports from "../pages/Reports";
import SODetail from "../pages/SODetail";
import { CUSTOMERS, ITEMS, ME, mockApi, partners, PO, renderAt, session, SO, STATES, VENDORS, WAREHOUSES, WIDGET } from "./helpers";

const master = { "GET /items": [...ITEMS, WIDGET], "GET /warehouses": WAREHOUSES, "GET /partners": partners, "GET /gst/states": STATES };
const none = { "GET /sales-orders/9/payments": [], "GET /sales-orders/9/shipments": [] };
const line = { ...SO.lines[0], hsn_code: "19059010", gst_rate: "18.00", taxable_value: "1000.00", line_total: "1180.00" };
const INTRA = { ...SO, status: "confirmed", place_of_supply: "27", supply: "intra", tax_mode: "line", customer_gstin: null, b2b: false,
  cgst_total: "90.00", sgst_total: "90.00", igst_total: "0.00", lines: [{ ...line, cgst: "90.00", sgst: "90.00", igst: "0.00" }] };
const INTER = { ...INTRA, place_of_supply: "29", supply: "inter", customer_gstin: "29ABCDE1234F1ZW", b2b: true,
  cgst_total: "0.00", sgst_total: "0.00", igst_total: "180.00", lines: [{ ...line, cgst: "0.00", sgst: "0.00", igst: "180.00" }] };
const cells = (row: HTMLElement) => [...row.querySelectorAll("td, th")].map((c) => c.textContent);

describe("GST on a sales order", () => {
  it("shows each line's HSN, rate, taxable value, CGST and SGST within the state, and the totals", async () => {
    mockApi({ ...session(ME.sales), ...master, "GET /sales-orders/9": INTRA, ...none });
    renderAt("/sales/9", { "/sales/:id": <SODetail /> });
    const table = await screen.findByRole("table", { name: "GST" });
    const rows = within(table).getAllByRole("row");
    expect(cells(rows[0])).toEqual(["Item", "HSN", "GST rate", "Taxable value", "CGST", "SGST", "Total"]);
    expect(cells(rows[1])).toEqual(["Widget", "19059010", "18%", "₹ 1,000.00", "₹ 90.00", "₹ 90.00", "₹ 1,180.00"]);
    expect(cells(rows[2])).toEqual(["Total", "₹ 1,000.00", "₹ 90.00", "₹ 90.00", "₹ 1,180.00"]);
    expect(await screen.findByText(/Place of supply Maharashtra \(27\)/)).toHaveTextContent("within the state: CGST and SGST · consumer (no GSTIN)");
    expect(screen.getByText(/Before GST/)).toHaveTextContent("Before GST ₹ 1,000.00 · CGST ₹ 90.00 · SGST ₹ 90.00 · Total ₹ 1,180.00");
  });

  it("shows IGST between states, and the business customer's GSTIN", async () => {
    mockApi({ ...session(ME.sales), ...master, "GET /sales-orders/9": INTER, ...none });
    renderAt("/sales/9", { "/sales/:id": <SODetail /> });
    const table = await screen.findByRole("table", { name: "GST" });
    expect(cells(within(table).getAllByRole("row")[1])).toEqual(["Widget", "19059010", "18%", "₹ 1,000.00", "₹ 180.00", "₹ 1,180.00"]);
    expect(await screen.findByText(/Place of supply Karnataka \(29\)/)).toHaveTextContent("between states: IGST · business customer, GSTIN 29ABCDE1234F1ZW");
    expect(screen.getByText(/Before GST/)).toHaveTextContent("IGST ₹ 180.00");
  });

  it("shows an order from before GST per item with its flat GST and no per-line table", async () => {
    mockApi({ ...session(ME.sales), ...master, "GET /sales-orders/9": { ...SO, tax_mode: "flat" }, ...none });
    renderAt("/sales/9", { "/sales/:id": <SODetail /> });
    expect(await screen.findByText("GST at the company's former flat rate (an order from before GST per item).")).toBeInTheDocument();
    expect(screen.queryByRole("table", { name: "GST" })).toBeNull();
    expect(screen.getByText(/Before GST/)).toHaveTextContent("GST ₹ 180.00");
  });
});

describe("the place of supply of a new order", () => {
  it("is the customer's state unless another is chosen, and then it is sent", async () => {
    const calls = mockApi({ ...session(ME.sales), ...master, "POST /sales-orders": () => ({ status: 201, body: SO }), "GET /sales-orders/9": SO, ...none });
    renderAt("/sales/new", { "/sales/new": <NewSO />, "/sales/:id": <p>order page</p> });
    await screen.findByRole("option", { name: "BuyerCo" });
    await userEvent.selectOptions(screen.getByLabelText("Customer"), "2");
    const place = screen.getByLabelText("Place of supply");
    expect(within(place).getAllByRole("option")[0]).toHaveTextContent("The customer's state, Maharashtra (27)");
    await userEvent.selectOptions(place, "29");
    await userEvent.selectOptions(screen.getByLabelText("Item"), "8");
    await userEvent.type(screen.getByLabelText("Quantity"), "2");
    await userEvent.click(screen.getByRole("button", { name: "Create sales order" }));
    expect(await screen.findByText("order page")).toBeInTheDocument();
    expect(calls.find((c) => c.method === "POST" && c.url === "/sales-orders")!.body).toEqual(
      { customer_id: 2, warehouse_id: 3, lines: [{ item_id: 8, qty: "2", unit_price: "500.00" }], place_of_supply: "29" });
  });

  it("must be chosen for a customer who has no GST state yet", async () => {
    mockApi({ ...session(ME.sales), ...master, "GET /partners": [{ ...CUSTOMERS[0], state_code: null }] });
    renderAt("/sales/new", { "/sales/new": <NewSO /> });
    await screen.findByRole("option", { name: "BuyerCo" });
    await userEvent.selectOptions(screen.getByLabelText("Customer"), "2");
    expect(screen.getByText("This customer has no GST state yet: choose the place of supply.")).toBeInTheDocument();
    await userEvent.selectOptions(screen.getByLabelText("Item"), "8");
    await userEvent.type(screen.getByLabelText("Quantity"), "2");
    expect(screen.getByRole("button", { name: "Create sales order" })).toBeDisabled();
    await userEvent.selectOptions(screen.getByLabelText("Place of supply"), "27");
    expect(screen.getByRole("button", { name: "Create sales order" })).toBeEnabled();
  });
});

describe("GST on a supplier bill", () => {
  const RECEIVED = { ...PO, status: "received", lines: [{ id: 11, item_id: 5, qty: "10.0000", unit_price: "10.00", received_qty: "10.0000", billed_qty: "0.0000" }] };
  const PERIODS = { timezone: "Asia/Kolkata", today: "2026-12-13", closed_through: null };
  const PREVIEW = { supply: "inter", held: false, net_total: "100.00", tax_total: "5.00", value: "105.00", cgst_total: "0.00",
    sgst_total: "0.00", igst_total: "5.00", lines: [{ po_line_id: 11, item_id: 5, qty: "10.0000", unit_price: "10.00", value: "100.00",
      grni_value: null, held_for: [], hsn_code: "7214", gst_rate: "5.00", cgst: "0.00", sgst: "0.00", igst: "5.00" }] };
  const entering = (routes: object) => {
    const calls = mockApi({ ...session(ME.accountant), "GET /purchase-orders/7": RECEIVED, "GET /items": ITEMS, "GET /partners": partners,
      "GET /periods": PERIODS, ...routes });
    renderAt("/purchase/7/bill", { "/purchase/:id/bill": <NewBill />, "/purchase/:id": <p>order page</p> });
    return calls;
  };

  it("takes the item's rate from a registered supplier, sends a changed one, and checks the GST before saving", async () => {
    const calls = entering({ "POST /purchase-orders/7/bills/preview": PREVIEW,
      "POST /purchase-orders/7/bills": () => ({ status: 201, body: { id: 3, number: "BILL-00003", status: "posted", tax_total: "5.00", value: "105.00", lines: [] } }) });
    const rate = await screen.findByLabelText("GST rate of Steel rod (%)");
    await screen.findByText(VENDORS[0].name);
    expect(rate).toHaveValue("18.00");                                          // the item's rate
    await userEvent.type(screen.getByLabelText("Supplier's invoice number"), "INV-9");
    await userEvent.clear(rate); await userEvent.type(rate, "5");
    await userEvent.click(screen.getByRole("button", { name: "Check GST" }));
    const table = await screen.findByRole("table", { name: "GST on this bill" });
    expect(cells(within(table).getAllByRole("row")[1])).toEqual(["Steel rod", "5%", "₹ 100.00", "₹ 5.00"]);
    expect(screen.getByText(/Total to pay/)).toHaveTextContent("GST ₹ 5.00 · Total to pay ₹ 105.00");
    const preview = calls.find((c) => c.url === "/purchase-orders/7/bills/preview")!;
    expect(preview.body).toEqual({ lines: [{ line_id: 11, qty: "10", unit_price: "10.00", gst_rate: "5" }] });
    expect(preview.headers["Idempotency-Key"]).toBeUndefined();                // it writes nothing
    await userEvent.clear(rate); await userEvent.type(rate, "18");
    expect(screen.queryByRole("table", { name: "GST on this bill" })).toBeNull(); // a changed bill needs a new check
    await userEvent.clear(rate); await userEvent.type(rate, "5");
    await userEvent.click(screen.getByRole("button", { name: "Record bill" }));
    expect(await screen.findByText("Bill BILL-00003 is posted.")).toBeInTheDocument();
    expect(screen.getByText("GST ₹ 5.00 is input tax credit; ₹ 105.00 is owed to the supplier.")).toBeInTheDocument();
    expect(calls.find((c) => c.method === "POST" && c.url === "/purchase-orders/7/bills")!.body).toMatchObject(
      { lines: [{ line_id: 11, qty: "10", unit_price: "10.00", gst_rate: "5" }] });
  });

  it("offers no GST rate for a supplier without a GSTIN", async () => {
    entering({ "GET /partners": [{ ...VENDORS[0], gstin: null, state_code: "27", b2b: false }] });
    expect(await screen.findByText("SteelCo has no GSTIN, so its bills carry no GST.")).toBeInTheDocument();
    expect(screen.queryByLabelText("GST rate of Steel rod (%)")).toBeNull();
  });

  it("explains a refused rate for an unregistered supplier plainly", async () => {
    entering({ "POST /purchase-orders/7/bills/preview": () => ({ status: 422, body: { error: "An unregistered supplier charges no GST", detail: { line_id: 11 } } }) });
    await userEvent.type(await screen.findByLabelText("Supplier's invoice number"), "INV-9");
    await screen.findByLabelText("GST rate of Steel rod (%)");
    await userEvent.click(screen.getByRole("button", { name: "Check GST" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("This supplier has no GSTIN, so its bill carries no GST.");
  });
});

describe("the GST summary", () => {
  const SUMMARY = {
    from: "2026-12-01", to: "2026-12-13",
    output: { rows: [{ rate: "18.00", supply: "intra", kind: "B2B", taxable: "100.00", cgst: "9.00", sgst: "9.00", igst: "0.00" },
                     { rate: "5.00", supply: "inter", kind: "B2C", taxable: "100.00", cgst: "0.00", sgst: "0.00", igst: "5.00" }],
              totals: { taxable: "200.00", cgst: "9.00", sgst: "9.00", igst: "5.00" }, flat: { taxable: "100.00", tax: "18.00" } },
    input: { rows: [{ rate: "40.00", supply: "intra", taxable: "100.00", cgst: "20.00", sgst: "20.00", igst: "0.00" }],
             totals: { taxable: "100.00", cgst: "20.00", sgst: "20.00", igst: "0.00" } },
    credit_notes: { rows: [], totals: { taxable: "0.00", cgst: "0.00", sgst: "0.00", igst: "0.00" }, flat: { taxable: "0.00", tax: "0.00" } },
    output_net: { taxable: "200.00", cgst: "9.00", sgst: "9.00", igst: "5.00" },
    debit_notes: { rows: [], totals: { taxable: "0.00", cgst: "0.00", sgst: "0.00", igst: "0.00" } },
    input_net: { taxable: "100.00", cgst: "20.00", sgst: "20.00", igst: "0.00" },
    net: { cgst: "-11.00", sgst: "-11.00", igst: "5.00" }, accounts: {}, matches: true,
  };
  const PERIODS = { timezone: "Asia/Kolkata", today: "2026-12-13", closed_through: null };

  it("shows output and input tax by rate, the net, and that every total matches its account, for this month by default", async () => {
    const calls = mockApi({ ...session(ME.accountant), "GET /periods": PERIODS, "GET /reports/gst": SUMMARY });
    renderAt("/reports/gst", { "/reports/gst": <GstSummary /> });
    const out = await screen.findByRole("table", { name: "Output tax" });
    expect(cells(within(out).getAllByRole("row")[1])).toEqual(["18%", "Within the state", "Businesses (B2B)", "₹ 100.00", "₹ 9.00", "₹ 9.00", "₹ 0.00"]);
    expect(cells(within(out).getAllByRole("row")[3])).toEqual(["Total", "₹ 200.00", "₹ 9.00", "₹ 9.00", "₹ 5.00"]);
    expect(screen.getByText(/Orders from before GST per item/)).toHaveTextContent("₹ 100.00 at the former flat rate, GST ₹ 18.00 (not split)");
    expect(cells(within(screen.getByRole("table", { name: "Input tax" })).getAllByRole("row")[1])).toEqual(
      ["40%", "Within the state", "₹ 100.00", "₹ 20.00", "₹ 20.00", "₹ 0.00"]);
    const net = within(screen.getByRole("table", { name: "Net GST" })).getAllByRole("cell");
    expect(net.map((c) => c.textContent)).toEqual(["(₹ 11.00)", "(₹ 11.00)", "₹ 5.00"]);
    expect(screen.getByRole("status")).toHaveTextContent("Every total matches its GST account.");
    expect(calls.some((c) => c.url === "/reports/gst?from=2026-12-01&to=2026-12-13")).toBe(true);
  });

  it("takes credit notes off output tax and debit notes off input tax (roadmaps 1.7, 1.9)", async () => {
    const amounts = (taxable: string, cgst: string) => ({ taxable, cgst, sgst: cgst, igst: "0.00" });
    mockApi({ ...session(ME.accountant), "GET /periods": PERIODS, "GET /reports/gst": { ...SUMMARY,
      credit_notes: { rows: [{ rate: "18.00", supply: "intra", kind: "B2B", ...amounts("50.00", "4.50") }], totals: amounts("50.00", "4.50"),
                      flat: { taxable: "0.00", tax: "0.00" } },
      output_net: { ...amounts("150.00", "4.50"), igst: "5.00" },
      debit_notes: { rows: [{ rate: "40.00", supply: "intra", ...amounts("25.00", "5.00") }], totals: amounts("25.00", "5.00") },
      input_net: amounts("75.00", "15.00"), net: { cgst: "-10.50", sgst: "-10.50", igst: "5.00" } } });
    renderAt("/reports/gst", { "/reports/gst": <GstSummary /> });
    const credits = await screen.findByRole("table", { name: "Credit notes" });
    expect(cells(within(credits).getAllByRole("row")[1])).toEqual(["18%", "Within the state", "Businesses (B2B)", "₹ 50.00", "₹ 4.50", "₹ 4.50", "₹ 0.00"]);
    expect(cells(within(credits).getAllByRole("row")[3])).toEqual(["Output tax less credit notes", "₹ 150.00", "₹ 4.50", "₹ 4.50", "₹ 5.00"]);
    const debits = screen.getByRole("table", { name: "Debit notes" });
    expect(cells(within(debits).getAllByRole("row")[1])).toEqual(["40%", "Within the state", "₹ 25.00", "₹ 5.00", "₹ 5.00", "₹ 0.00"]);
    expect(cells(within(debits).getAllByRole("row")[3])).toEqual(["Input tax less debit notes", "₹ 75.00", "₹ 15.00", "₹ 15.00", "₹ 0.00"]);
    expect(screen.getByText(/Value-only debit notes/)).toBeInTheDocument();
    expect(within(screen.getByRole("table", { name: "Net GST" })).getAllByRole("cell").map((c) => c.textContent))
      .toEqual(["(₹ 10.50)", "(₹ 10.50)", "₹ 5.00"]);
  });

  it("warns when a total is off its account", async () => {
    mockApi({ ...session(ME.accountant), "GET /periods": PERIODS, "GET /reports/gst": { ...SUMMARY, matches: false } });
    renderAt("/reports/gst", { "/reports/gst": <GstSummary /> });
    expect(await screen.findByRole("alert")).toHaveTextContent("A total differs from its GST account. Tell your administrator.");
  });

  it("is on the reports page for those who read reports", async () => {
    mockApi({ ...session(ME.accountant) });
    renderAt("/reports", { "/reports": <Reports /> });
    expect(await screen.findByRole("link", { name: /GST summary/ })).toHaveAttribute("href", "/reports/gst");
  });
});
