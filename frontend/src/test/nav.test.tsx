import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import App from "../App";
import { token } from "../api";
import { placeOf } from "../nav";
import { ITEMS, ME, mockApi, partners, PO, session, SO, WAREHOUSES } from "./helpers";

afterEach(() => { token.clear(); window.location.hash = ""; localStorage.clear(); });

const HOME = { "GET /purchase-orders": [], "GET /supplier-bills": [] };
const PO_PAGE = { "GET /purchase-orders/7": PO, "GET /purchase-orders/7/bills": [], "GET /purchase-orders/7/returns": [], "GET /items": ITEMS, "GET /partners": partners,
                  "GET /periods": { timezone: "Asia/Kolkata", today: "2026-12-13", closed_through: null } };
const openAt = async (hash: string, me: object, routes: object = {}) => {
  mockApi({ ...session(me), ...HOME, ...PO_PAGE, ...routes });
  window.location.hash = hash;
  const { unmount } = render(<App />);
  return { nav: await screen.findByRole("navigation", { name: "Main" }), unmount };
};
/** The menu as [group, entries] pairs, in order. */
const menuOf = (nav: HTMLElement) => within(nav).getAllByRole("group").map((g) => [
  g.getAttribute("aria-labelledby")?.replace("nav-", ""), within(g).getAllByRole("link").map((a) => a.textContent)]);

describe("the menu", () => {
  it.each([
    ["admin", ME.admin, [["home", ["Home"]],
      ["purchasing", ["Purchase orders", "Receive goods", "Supplier bills", "Bills to approve", "Debit notes", "Supplier payments", "Goods to bill", "Suppliers"]],
      ["sales", ["Sales orders", "Ship orders", "Invoices", "Credit notes", "Customer receipts", "Customers"]], ["production", ["Production orders"]],
      ["inventory", ["Items", "Warehouses", "Stock"]], ["finance", ["Reports", "AR aging", "Periods"]],
      ["admin", ["Users", "Import from Excel", "Company settings"]]]],
    ["accountant", ME.accountant, [["home", ["Home"]],
      ["purchasing", ["Purchase orders", "Supplier bills", "Debit notes", "Supplier payments", "Goods to bill", "Suppliers"]],
      ["sales", ["Sales orders", "Invoices", "Credit notes", "Customer receipts", "Customers"]],
      ["production", ["Production orders"]], ["inventory", ["Items", "Warehouses", "Stock"]], ["finance", ["Reports", "AR aging", "Periods"]]]],
    ["approver", ME.approver, [["home", ["Home"]],
      ["purchasing", ["Purchase orders", "Supplier bills", "Bills to approve", "Debit notes", "Suppliers"]], ["inventory", ["Items", "Warehouses"]]]],
    ["warehouse", ME.warehouse, [["home", ["Home"]], ["purchasing", ["Purchase orders", "Receive goods", "Supplier bills", "Debit notes", "Suppliers"]],
      ["production", ["Production orders"]], ["inventory", ["Items", "Warehouses", "Stock"]]]],
    ["sales", ME.sales, [["home", ["Home"]], ["sales", ["Sales orders", "Ship orders", "Invoices", "Credit notes", "Customers"]], ["inventory", ["Items", "Warehouses", "Stock"]]]],
  ])("shows %s only what the role may use", async (_name, me, expected) => {
    expect(menuOf((await openAt("#/", me)).nav)).toEqual(expected);
  });

  it("marks the current page, and a detail page marks its list", async () => {
    const { nav } = await openAt("#/purchase/7", ME.accountant);
    expect(await screen.findByRole("heading", { name: "PO-00007" })).toBeInTheDocument();
    const current = within(nav).getAllByRole("link").filter((a) => a.getAttribute("aria-current") === "page");
    expect(current.map((a) => a.textContent)).toEqual(["Purchase orders"]);
    await userEvent.click(within(nav).getByRole("link", { name: "Goods to bill" }));
    expect(within(nav).getByRole("link", { name: "Goods to bill" })).toHaveAttribute("aria-current", "page");
    expect(within(nav).getByRole("link", { name: "Purchase orders" })).not.toHaveAttribute("aria-current");
  });

  it("puts breadcrumbs on detail pages, not on a menu entry's own page", async () => {
    await openAt("#/purchase/7/bill", ME.accountant);
    await screen.findByRole("heading", { name: "Supplier bill for PO-00007" });           // loaded: the PO's number is known
    const crumbs = screen.getByRole("navigation", { name: "Breadcrumb" });
    expect(within(crumbs).getAllByRole("listitem").map((li) => li.textContent))
      .toEqual(["Purchasing", "Purchase orders", "PO-00007", "Supplier bill for PO-00007"]);
    expect(within(crumbs).getByRole("link", { name: "Purchase orders" })).toHaveAttribute("href", "#/purchase");
    expect(within(crumbs).getByRole("link", { name: "PO-00007" })).toHaveAttribute("href", "#/purchase/7");
    expect(within(crumbs).getByText("Supplier bill for PO-00007")).toHaveAttribute("aria-current", "page");
    expect(screen.queryByRole("link", { name: /Back/ })).toBeNull();
    await userEvent.click(within(crumbs).getByRole("link", { name: "Purchase orders" }));
    expect(await screen.findByRole("heading", { name: "Purchase orders" })).toBeInTheDocument();
    expect(screen.queryByRole("navigation", { name: "Breadcrumb" })).toBeNull();
  });

  it("puts the Ship screen under its order (roadmap 1.3)", async () => {
    const { nav } = await openAt("#/sales/9/ship", ME.sales, { "GET /sales-orders/9": { ...SO, status: "confirmed" }, "GET /warehouses": WAREHOUSES });
    await screen.findByRole("heading", { name: "Ship SO-00009" });
    const crumbs = screen.getByRole("navigation", { name: "Breadcrumb" });
    expect(within(crumbs).getAllByRole("listitem").map((li) => li.textContent)).toEqual(["Sales", "Sales orders", "SO-00009", "Ship SO-00009"]);
    expect(within(crumbs).getByRole("link", { name: "SO-00009" })).toHaveAttribute("href", "#/sales/9");
    await userEvent.click(within(nav).getByRole("link", { name: "Ship orders" }));
    expect(await screen.findByRole("heading", { name: "Ship orders" })).toBeInTheDocument();
  });

  it("takes you Home from the company name", async () => {
    await openAt("#/purchase/7", ME.accountant);
    const brand = await screen.findByRole("link", { name: "Acme" });
    expect(brand).toHaveAttribute("href", "#/");
    await userEvent.click(brand);
    expect(await screen.findByRole("heading", { name: /Hello/ })).toBeInTheDocument();
    expect(screen.getByText("acct@x.com · Accounts")).toBeInTheDocument();
  });

  it("opens and closes as a panel on a narrow screen, by button, by choosing a page, or with Escape", async () => {
    await openAt("#/", ME.accountant);
    const button = screen.getByRole("button", { name: "Menu" });
    expect(button).toHaveAttribute("aria-expanded", "false");
    expect(button).toHaveAttribute("aria-controls", "main-nav");
    await userEvent.click(button);
    expect(button).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("navigation", { name: "Main" })).toHaveClass("open");
    await userEvent.click(screen.getByRole("link", { name: "Sales orders" }));
    expect(button).toHaveAttribute("aria-expanded", "false");
    await userEvent.click(button);
    await userEvent.keyboard("{Escape}");
    expect(button).toHaveAttribute("aria-expanded", "false");
    expect(button).toHaveFocus();
  });

  it("can be hidden on a wide screen, and stays hidden next time", async () => {
    const { unmount } = await openAt("#/", ME.accountant);
    await userEvent.click(screen.getByRole("button", { name: "Hide menu" }));
    expect(screen.getByRole("button", { name: "Show menu" })).toHaveAttribute("aria-expanded", "false");
    expect(localStorage.getItem("erp.menu")).toBe("hidden");
    unmount();
    await openAt("#/", ME.accountant);
    await userEvent.click(await screen.findByRole("button", { name: "Show menu" }));
    expect(screen.getByRole("button", { name: "Hide menu" })).toHaveAttribute("aria-expanded", "true");
    expect(localStorage.length).toBe(0);                                  // nothing stored unless it is hidden
  });
});

describe("where a page belongs in the menu", () => {
  it("is the longest menu path the page is at or under", () => {
    expect(placeOf("/")?.item.label).toBe("Home");
    expect(placeOf("/purchase/7/bill")?.item.label).toBe("Purchase orders");
    expect(placeOf("/reports/trial-balance")?.item.label).toBe("Reports");
    expect(placeOf("/reports/grni")?.item.label).toBe("Goods to bill");
    expect(placeOf("/reports/stock")).toMatchObject({ group: "Inventory", item: { label: "Stock" } });
    expect(placeOf("/receive/7")?.item.label).toBe("Receive goods");
    expect(placeOf("/bills/held")?.item.label).toBe("Bills to approve");
    expect(placeOf("/partners", "?kind=customer")).toMatchObject({ group: "Sales", item: { label: "Customers" } });
    expect(placeOf("/partners", "?kind=vendor")).toMatchObject({ group: "Purchasing", item: { label: "Suppliers" } });
    expect(placeOf("/partners")).toBeNull();
    expect(placeOf("/purchases")).toBeNull();                             // a prefix of the name is not a path under it
    expect(placeOf("/security")).toBeNull();
  });
});
