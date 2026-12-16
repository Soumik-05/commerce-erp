import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import App from "../App";
import { token } from "../api";
import { BillList } from "../pages/Bills";
import { Items, Partners, Warehouses } from "../pages/Master";
import { CUSTOMERS, ITEMS, ME, mockApi, partners, renderAt, session, STATES, VENDORS, WAREHOUSES } from "./helpers";

afterEach(() => { token.clear(); window.location.hash = ""; });

describe("items, warehouses, suppliers and customers", () => {
  it("lists items for people who may only read them, without the add form", async () => {
    mockApi({ ...session(ME.sales), "GET /items": [{ ...ITEMS[0], reorder_level: "25.0000", sale_price: "1500.00" }] });
    renderAt("/items", { "/items": <Items /> });
    const row = await screen.findByRole("row", { name: /Steel rod/ });
    expect([...row.querySelectorAll("td")].map((c) => c.textContent)).toEqual(
      [ITEMS[0].sku, "Steel rod", ITEMS[0].kind === "raw" ? "Raw material" : "Finished product", ITEMS[0].uom, "7214", "18%", "25", "₹ 1,500.00"]);
    expect(screen.queryByRole("button", { name: /Change/ })).toBeNull();
    expect(screen.queryByRole("form", { name: "Add an item" })).toBeNull();
    expect(screen.queryByText(/Import from Excel/)).toBeNull();
  });

  it("says what to do when there are none, to someone who may add them", async () => {
    mockApi({ ...session(ME.admin), "GET /warehouses": [] });
    renderAt("/warehouses", { "/warehouses": <Warehouses /> });
    expect(await screen.findByText("No warehouses yet. Add the first one above.")).toBeInTheDocument();
    expect(screen.getByRole("form", { name: "Add a warehouse" })).toBeInTheDocument();
  });

  it("shows suppliers and customers on their own pages, and adds each of its own kind", async () => {
    const calls = mockApi({ ...session(ME.admin), "GET /partners": partners, "POST /partners": { id: 30 }, "GET /gst/states": STATES });
    renderAt("/partners?kind=customer", { "/partners": <Partners /> });
    expect(await screen.findByRole("heading", { name: "Customers" })).toBeInTheDocument();
    const table = await screen.findByRole("table", { name: "Customers" });
    expect(within(table).getAllByRole("row")).toHaveLength(CUSTOMERS.length + 1);
    expect(within(table).queryByText(VENDORS[0].name)).toBeNull();
    await userEvent.type(screen.getByLabelText("Name"), "  NewBuyer ");
    expect(screen.getByRole("button", { name: "Add customer" })).toBeDisabled();       // a state or a GSTIN is needed
    await userEvent.selectOptions(await screen.findByLabelText("State"), "27");
    await userEvent.click(screen.getByRole("button", { name: "Add customer" }));
    await screen.findByLabelText("Name");
    expect(calls.find((c) => c.method === "POST" && c.url === "/partners")!.body).toEqual(
      { kind: "customer", name: "NewBuyer", gstin: null, state_code: "27" });
    expect(calls.some((c) => c.url === "/partners?kind=customer")).toBe(true);
  });

  it("sends the old master page to items, and a partners link without a kind to suppliers", async () => {
    mockApi({ ...session(ME.admin), "GET /items": ITEMS, "GET /partners": partners, "GET /warehouses": WAREHOUSES, "GET /gst/states": STATES });
    window.location.hash = "#/master";
    const { unmount } = render(<App />);
    expect(await screen.findByRole("heading", { name: "Items" })).toBeInTheDocument();
    expect(window.location.hash).toBe("#/items");
    unmount();
    window.location.hash = "#/partners";
    render(<App />);
    expect(await screen.findByRole("heading", { name: "Suppliers" })).toBeInTheDocument();
    expect(window.location.hash).toBe("#/partners?kind=vendor");
    expect(screen.getByRole("link", { name: "Suppliers" })).toHaveAttribute("aria-current", "page");
  });
});

describe("GST on items and partners (roadmap 1.4)", () => {
  it("adds an item only with a GST rate from 0 to 40, and an optional 4, 6 or 8 digit HSN code", async () => {
    const calls = mockApi({ ...session(ME.admin), "GET /items": [], "POST /items": { id: 9, sku: "CHIPS" } });
    renderAt("/items", { "/items": <Items /> });
    await userEvent.type(await screen.findByLabelText("SKU"), "CHIPS");
    await userEvent.type(screen.getByLabelText("Name"), "Potato chips");
    const add = screen.getByRole("button", { name: "Add item" }), rate = screen.getByLabelText("GST rate (%)"), hsn = screen.getByLabelText("HSN code");
    expect(rate).toHaveValue("");                                               // no default rate
    expect(rate).toHaveAccessibleDescription("A percentage from 0 to 40, for example 0, 5, 18 or 40.");
    expect(add).toBeDisabled();
    for (const bad of ["40.01", "12.345", "-1", "abc"]) {
      await userEvent.clear(rate); await userEvent.type(rate, bad);
      expect(rate).toHaveAttribute("aria-invalid", "true"); expect(add).toBeDisabled();
    }
    await userEvent.clear(rate); await userEvent.type(rate, "5");
    for (const bad of ["123", "12345", "19O5"]) {
      await userEvent.clear(hsn); await userEvent.type(hsn, bad);
      expect(hsn).toHaveAttribute("aria-invalid", "true"); expect(add).toBeDisabled();
    }
    await userEvent.clear(hsn); await userEvent.type(hsn, "20052000");
    await userEvent.click(add);
    await screen.findByLabelText("SKU");
    expect(calls.find((c) => c.method === "POST" && c.url === "/items")!.body).toEqual({ sku: "CHIPS", name: "Potato chips", kind: "raw",
      uom: "pcs", reorder_level: "0", sale_price: "0", gst_rate: "5", hsn_code: "20052000" });
  });

  it("changes an item's GST rate and HSN code, sending only what changed", async () => {
    const calls = mockApi({ ...session(ME.admin), "GET /items": ITEMS, "PATCH /items/5": { ...ITEMS[0], gst_rate: "5.00" } });
    renderAt("/items", { "/items": <Items /> });
    await userEvent.click(await screen.findByRole("button", { name: "Change Steel rod" }));
    const form = screen.getByRole("form", { name: "Change Steel rod" });
    expect(within(form).getByText("Orders and bills already made keep the rate and HSN code they were made with.")).toBeInTheDocument();
    const rate = within(form).getByLabelText("GST rate (%)");
    expect(rate).toHaveValue("18.00");
    await userEvent.clear(rate); await userEvent.type(rate, "5");
    await userEvent.click(within(form).getByRole("button", { name: "Save" }));
    await screen.findByRole("table", { name: "Items" });
    expect(calls.find((c) => c.method === "PATCH")!.body).toEqual({ gst_rate: "5" });
    expect(screen.queryByRole("form", { name: "Change Steel rod" })).toBeNull();
  });

  it("adds a supplier by GSTIN, its state coming from it", async () => {
    const calls = mockApi({ ...session(ME.admin), "GET /partners": partners, "POST /partners": { id: 31 }, "GET /gst/states": STATES });
    renderAt("/partners?kind=vendor", { "/partners": <Partners /> });
    const row = await screen.findByRole("row", { name: /SteelCo/ });
    expect([...row.querySelectorAll("td")].map((c) => c.textContent).slice(0, 3)).toEqual(["SteelCo", "19ABCDE1234F1ZX", "West Bengal (19)"]);
    await userEvent.type(screen.getByLabelText("Name"), "Spice Co");
    await userEvent.type(screen.getByLabelText("GSTIN (optional)"), " 27aapfu0939f1zv");
    expect(screen.getByLabelText("State")).toHaveAccessibleDescription("With a GSTIN the state comes from it.");
    await userEvent.click(screen.getByRole("button", { name: "Add supplier" }));
    await screen.findByRole("table", { name: "Suppliers" });
    expect(calls.find((c) => c.method === "POST" && c.url === "/partners")!.body).toEqual(
      { kind: "vendor", name: "Spice Co", gstin: "27AAPFU0939F1ZV", state_code: null });
  });

  it("changes a customer's GSTIN and explains a GSTIN with a typing mistake", async () => {
    const calls = mockApi({ ...session(ME.admin), "GET /partners": partners, "GET /gst/states": STATES,
      "PATCH /partners/2": () => ({ status: 422, body: { error: "This GSTIN's check character is wrong", detail: null } }) });
    renderAt("/partners?kind=customer", { "/partners": <Partners /> });
    const row = await screen.findByRole("row", { name: /BuyerCo/ });
    expect([...row.querySelectorAll("td")].map((c) => c.textContent).slice(0, 4)).toEqual(["BuyerCo", "", "Maharashtra (27)", "Consumer (B2C)"]);
    await userEvent.click(await screen.findByRole("button", { name: "Change BuyerCo" }));
    const form = screen.getByRole("form", { name: "Change BuyerCo" });
    await userEvent.type(within(form).getByLabelText("GSTIN"), "27AAPFU0939F1ZW");
    await userEvent.click(within(form).getByRole("button", { name: "Save" }));
    expect(await within(form).findByRole("alert")).toHaveTextContent(
      "This GSTIN has a typing mistake: its last character does not match the rest. Check it against the registration certificate.");
    expect(calls.find((c) => c.method === "PATCH")!.body).toEqual({ gstin: "27AAPFU0939F1ZW" });
  });
});

describe("addresses (roadmap 1.5: printed on tax invoices)", () => {
  it("adds a customer with an address, and changes it", async () => {
    const calls = mockApi({ ...session(ME.admin), "GET /partners": partners, "POST /partners": { id: 31 }, "GET /gst/states": STATES,
      "PATCH /partners/2": { ...CUSTOMERS[0], address: "Shop 4, Linking Road" } });
    renderAt("/partners?kind=customer", { "/partners": <Partners /> });
    await userEvent.type(await screen.findByLabelText("Name"), "Mumbai Mart");
    await userEvent.selectOptions(await screen.findByLabelText("State"), "27");
    await userEvent.type(screen.getByLabelText("Address (optional)"), "Plot 12, MIDC{enter}Pune 411026");
    await userEvent.click(screen.getByRole("button", { name: "Add customer" }));
    await screen.findByRole("table", { name: "Customers" });
    expect(calls.find((c) => c.method === "POST" && c.url === "/partners")!.body).toEqual(
      { kind: "customer", name: "Mumbai Mart", gstin: null, state_code: "27", address: "Plot 12, MIDC\nPune 411026" });
    await userEvent.click(screen.getByRole("button", { name: "Change BuyerCo" }));
    const form = screen.getByRole("form", { name: "Change BuyerCo" });
    await userEvent.type(within(form).getByLabelText("Address"), "Shop 4, Linking Road");
    await userEvent.click(within(form).getByRole("button", { name: "Save" }));
    await screen.findByRole("table", { name: "Customers" });
    expect(calls.find((c) => c.method === "PATCH")!.body).toEqual({ address: "Shop 4, Linking Road" });
  });
});

describe("supplier bills", () => {
  const BILL = { id: 4, number: "BILL-00004", po_id: 7, po_number: "PO-00007", vendor_id: 1, vendor: "SteelCo", vendor_ref: "INV-77",
    bill_date: "2026-12-13", due_date: "2027-01-12", status: "posted", value: "120000.00", variance: "0.00", posting_date: "2026-12-13",
    created_by: 5, approved_by: null, lines: [] };
  const bills = (held: object[], all: object[]) => (_: RequestInit, url: string) => ({ body: url.includes("status=held") ? held : all });

  it("lists every bill with its order, dates in dd-mm-yyyy and the value, and filters by status", async () => {
    const calls = mockApi({ ...session(ME.accountant), "GET /supplier-bills": bills([], [BILL]) });
    renderAt("/bills", { "/bills": <BillList /> });
    const row = await screen.findByRole("row", { name: /BILL-00004/ });
    expect([...row.querySelectorAll("td")].map((c) => c.textContent)).toEqual(
      ["BILL-00004", "PO-00007", "SteelCo", "INV-77", "13-12-2026", "12-01-2027", "₹ 1,20,000.00", "Posted"]);
    expect(within(row).getByRole("link", { name: "PO-00007" })).toHaveAttribute("href", "/purchase/7");
    expect(within(row).getByText("Posted")).toHaveClass("tone-done");
    expect(screen.queryByRole("note")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Rejected" }));
    expect(calls.some((c) => c.url === "/supplier-bills?status=rejected&limit=200")).toBe(true);
  });

  it("points out bills held for approval first: approvers go to decide, others see them", async () => {
    const held = { ...BILL, id: 5, number: "BILL-00005", status: "held" };
    mockApi({ ...session(ME.approver), "GET /supplier-bills": bills([held], [held, BILL]) });
    const { unmount } = renderAt("/bills", { "/bills": <BillList /> });
    expect(await screen.findByRole("note")).toHaveTextContent("1 bill is held for approval. Decide on them");
    expect(screen.getByRole("link", { name: "Decide on them" })).toHaveAttribute("href", "/bills/held");
    expect(within(screen.getByRole("row", { name: /BILL-00005/ })).getByText("Held for approval")).toHaveClass("tone-due");
    unmount();
    const calls = mockApi({ ...session(ME.accountant), "GET /supplier-bills": bills([held], [held, BILL]) });
    renderAt("/bills", { "/bills": <BillList /> });
    await userEvent.click(await screen.findByRole("button", { name: "Show them" }));
    expect(calls.some((c) => c.url === "/supplier-bills?status=held&limit=200" && c.method === "GET")).toBe(true);
    expect(screen.getByRole("button", { name: "Held for approval" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.queryByRole("note")).toBeNull();
  });

  it("says where bills come from when there are none", async () => {
    mockApi({ ...session(ME.accountant), "GET /supplier-bills": [] });
    renderAt("/bills", { "/bills": <BillList /> });
    expect(await screen.findByText(/No supplier bills here/)).toHaveTextContent("Bills are entered against received goods: see Goods to bill.");
  });
});
