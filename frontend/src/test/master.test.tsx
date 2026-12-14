import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import App from "../App";
import { token } from "../api";
import { BillList } from "../pages/Bills";
import { Items, Partners, Warehouses } from "../pages/Master";
import { CUSTOMERS, ITEMS, ME, mockApi, partners, renderAt, session, VENDORS, WAREHOUSES } from "./helpers";

afterEach(() => { token.clear(); window.location.hash = ""; });

describe("items, warehouses, suppliers and customers", () => {
  it("lists items for people who may only read them, without the add form", async () => {
    mockApi({ ...session(ME.sales), "GET /items": [{ ...ITEMS[0], reorder_level: "25.0000", sale_price: "1500.00" }] });
    renderAt("/items", { "/items": <Items /> });
    const row = await screen.findByRole("row", { name: /Steel rod/ });
    expect([...row.querySelectorAll("td")].map((c) => c.textContent)).toEqual(
      [ITEMS[0].sku, "Steel rod", ITEMS[0].kind === "raw" ? "Raw material" : "Finished product", ITEMS[0].uom, "25", "₹ 1,500.00"]);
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
    const calls = mockApi({ ...session(ME.admin), "GET /partners": partners, "POST /partners": { id: 30 } });
    renderAt("/partners?kind=customer", { "/partners": <Partners /> });
    expect(await screen.findByRole("heading", { name: "Customers" })).toBeInTheDocument();
    const table = await screen.findByRole("table", { name: "Customers" });
    expect(within(table).getAllByRole("row")).toHaveLength(CUSTOMERS.length + 1);
    expect(within(table).queryByText(VENDORS[0].name)).toBeNull();
    await userEvent.type(screen.getByLabelText("Name"), "  NewBuyer ");
    await userEvent.click(screen.getByRole("button", { name: "Add customer" }));
    await screen.findByLabelText("Name");
    expect(calls.find((c) => c.method === "POST" && c.url === "/partners")!.body).toEqual({ kind: "customer", name: "NewBuyer", gstin: null });
    expect(calls.some((c) => c.url === "/partners?kind=customer")).toBe(true);
  });

  it("sends the old master page to items, and a partners link without a kind to suppliers", async () => {
    mockApi({ ...session(ME.admin), "GET /items": ITEMS, "GET /partners": partners, "GET /warehouses": WAREHOUSES });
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
