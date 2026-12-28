import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactElement } from "react";
import Home from "../pages/Home";
import { Grni, Journals, Payables, Receivables } from "../pages/Ledgers";
import Reports, { ProfitAndLoss, StockValuation, TrialBalance } from "../pages/Reports";
import { ITEMS, ME, mockApi, renderAt, session } from "./helpers";

const TB = {
  accounts: [
    { code: "1000", name: "Cash", type: "asset", debit: "0.00", credit: "100.00", balance: "-100.00" },
    { code: "1200", name: "Inventory", type: "asset", debit: "0.30", credit: "0.00", balance: "0.30" },
    { code: "2000", name: "Accounts Payable", type: "liability", debit: "100.00", credit: "0.30", balance: "99.70" },
  ], total_debit: "100.30", total_credit: "100.30",
};
const at = (path: string, el: ReactElement) => renderAt(path, { "/reports": <p>hub</p>, [path.split("?")[0]]: el });

describe("finance reports", () => {
  it("shows each person only the reports their role may read", async () => {
    mockApi({ ...session(ME.accountant) });
    const { unmount } = at("/reports", <Reports />);
    for (const name of ["Trial balance", "Profit and loss", "Journals", "Stock valuation", "Receivables", "Payables", "Goods received, not billed"])
      expect(await screen.findByRole("link", { name: new RegExp(name) })).toBeInTheDocument();
    unmount();
    mockApi({ ...session(ME.warehouse) });
    at("/reports", <Reports />);
    expect(await screen.findByRole("link", { name: /Stock valuation/ })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /Trial balance/ })).toBeNull();
  });

  it("gives finance and stores a Reports tile, and nobody else", async () => {
    mockApi({ ...session(ME.accountant), "GET /purchase-orders": [] });
    const { unmount } = renderAt("/", { "/": <Home /> });
    expect(await screen.findByText("Reports")).toBeInTheDocument();
    unmount();
    mockApi({ ...session(ME.sales) });
    renderAt("/", { "/": <Home /> });
    expect(await screen.findByText("Sales orders")).toBeInTheDocument();
    expect(screen.queryByText("Reports")).toBeNull();
  });

  it("trial balance: every account, the totals, and as of a date", async () => {
    const calls = mockApi({ ...session(ME.accountant), "GET /reports/trial-balance": TB });
    at("/reports/trial-balance", <TrialBalance />);
    const table = await screen.findByRole("table", { name: "Trial balance" });
    expect(within(table).getByText("Accounts Payable")).toBeInTheDocument();
    expect(within(table).getAllByText("₹ 100.30")).toHaveLength(2);
    expect(within(table).getByRole("row", { name: /Cash/ })).toHaveTextContent("₹ 100.00 Cr");     // a credit balance
    expect(within(table).getByRole("row", { name: /Inventory/ })).toHaveTextContent("₹ 0.30 Dr");
    expect(screen.getByText("Debits equal credits.")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("As of (leave empty for all)"), "30-11-2026");     // typed dd-mm-yyyy, sent ISO
    expect(calls.some((c) => c.url === "/reports/trial-balance?as_of=2026-11-30")).toBe(true);
  });

  it("profit and loss as of a date", async () => {
    const calls = mockApi({ ...session(ME.accountant), "GET /reports/profit-and-loss": { income: "1000.00", expense: "620.00", net_profit: "380.00" } });
    at("/reports/profit-and-loss", <ProfitAndLoss />);
    expect(await screen.findByText("₹ 380.00")).toBeInTheDocument();
    expect(screen.getByText("₹ 620.00")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("As of (leave empty for all)"), "30-11-2026");
    expect(calls.some((c) => c.url === "/reports/profit-and-loss?as_of=2026-11-30")).toBe(true);
  });

  it("stock valuation adds up exactly, is checked against the inventory account and shows what is reserved", async () => {
    mockApi({ ...session(ME.accountant), "GET /reports/trial-balance": TB, "GET /reports/stock": [
      { item_id: 5, sku: "STEEL", name: "Steel rod", reorder_level: "50.0000", qty: "1.0000", reserved: "0.0000", available: "1.0000", value: "0.10", below_reorder: true },
      { item_id: 6, sku: "BOLT", name: "Bolt", reorder_level: "0.0000", qty: "2.0000", reserved: "1.5000", available: "0.5000", value: "0.20", below_reorder: false }] });
    at("/reports/stock", <StockValuation />);
    expect(await screen.findByText("₹ 0.30")).toBeInTheDocument();          // 0.1 + 0.2 is 0.30000000000000004 in floats
    expect(await screen.findByText("Equals the inventory account (1200): ₹ 0.30 Dr.")).toBeInTheDocument();
    expect(screen.getByText("Below reorder level")).toBeInTheDocument();
    const table = screen.getByRole("table", { name: "Stock" });
    expect(within(table).getAllByRole("columnheader").map((h) => h.textContent)).toEqual(
      ["SKU", "Item", "On hand", "Reserved", "Available", "Value", ""]);
    expect(within(table).getByRole("row", { name: /Bolt/ })).toHaveTextContent(/^BOLTBolt21.50.5₹ 0.20$/);
  });

  it("journals: entries with their lines, author and reversal; by date and kind; older pages", async () => {
    const entry = (id: number, extra = {}) => ({ id, posting_date: "2026-12-12", ref_type: "SUPPLIER_PAYMENT", ref_id: 7,
      memo: "Supplier payment PO-00007", posted_by: "acct@x.com", reverses_id: null, reversed_by_id: null,
      lines: [{ account: "2000", name: "Accounts Payable", debit: "40.00", credit: "0.00" },
              { account: "1000", name: "Cash", debit: "0.00", credit: "40.00" }], ...extra });
    const calls = mockApi({ ...session(ME.accountant), "GET /reports/journals": (_i: RequestInit, url: string) => ({
      body: url.includes("offset=50") ? [entry(1)] : Array.from({ length: 50 }, (_, i) => entry(100 - i, i === 0 ? { reversed_by_id: 101 } : {})) }) });
    at("/reports/journals", <Journals />);
    expect((await screen.findAllByText("Supplier payment PO-00007")).length).toBe(50);
    expect(screen.getByText("Reversed by entry 101")).toBeInTheDocument();
    expect(screen.getAllByText(/by acct@x.com/).length).toBe(50);
    expect(screen.getAllByText("12-12-2026").length).toBe(50);                                  // dd-mm-yyyy
    const lines = screen.getByRole("table", { name: "Entry 100" });
    expect(within(lines).getByRole("row", { name: /Accounts Payable/ })).toHaveTextContent(/^2000 Accounts Payable₹ 40.00$/);  // no 0.00 beside it
    await userEvent.click(screen.getByRole("button", { name: "Older entries" }));
    expect(calls.some((c) => c.url === "/reports/journals?limit=50&offset=50")).toBe(true);
    await userEvent.type(screen.getByLabelText("From"), "01-12-2026");
    await userEvent.type(screen.getByLabelText("To"), "12-12-2026");
    await userEvent.selectOptions(screen.getByLabelText("Kind"), "SUPPLIER_BILL");
    expect(calls.some((c) => c.url === "/reports/journals?from=2026-12-01&to=2026-12-12&ref_type=SUPPLIER_BILL&limit=50&offset=0")).toBe(true);
  });

  it("journals: a zero-value posting (an entry with no lines) says so instead of showing an empty table", async () => {
    mockApi({ ...session(ME.accountant), "GET /reports/journals": [{ id: 7, posting_date: "2026-12-12", ref_type: "PO_RECEIPT",
      ref_id: 3, memo: "Goods received PO-00003", posted_by: "acct@x.com", reverses_id: null, reversed_by_id: null, lines: [] }] });
    at("/reports/journals", <Journals />);
    expect(await screen.findByText("Goods received PO-00003")).toBeInTheDocument();
    expect(screen.getByText("Zero value: nothing was posted to the accounts.")).toBeInTheDocument();
    expect(screen.queryByRole("table", { name: "Entry 7" })).toBeNull();                       // R10
  });

  it("receivables: open invoices, days overdue, and the total checked against the account", async () => {
    mockApi({ ...session(ME.accountant), "GET /reports/receivables": { lines: [
      { so_id: 9, so_number: "SO-00009", customer_id: 2, customer: "BuyerCo", invoice_date: "2026-11-01", due_date: "2026-12-01",
        days_overdue: 12, total: "1180.00", paid: "200.00", open: "980.00" }], total: "980.00", account_balance: "980.00",
      advances: "0.00", net: "980.00" } });
    at("/reports/receivables", <Receivables />);
    expect(await screen.findByRole("link", { name: "SO-00009" })).toHaveAttribute("href", "/sales/9");
    expect(screen.getByText("12 days overdue")).toBeInTheDocument();
    expect(screen.getByText("Equals the receivables account (1100).")).toBeInTheDocument();
  });

  it("payables: bills and receipts from before bills, and a warning if the total is off the account", async () => {
    mockApi({ ...session(ME.accountant), "GET /reports/payables": { lines: [
      { vendor_id: 1, vendor: "SteelCo", po_id: 7, po_number: "PO-00007", kind: "received_before_bills", bill_id: null, number: null,
        vendor_ref: null, date: "2026-12-13", due_date: "2027-01-12", days_overdue: 0, amount: "600.00", paid: "100.00", open: "500.00" },
      { vendor_id: 1, vendor: "SteelCo", po_id: 8, po_number: "PO-00008", kind: "bill", bill_id: 3, number: "BILL-00003",
        vendor_ref: "INV-77", date: "2026-12-05", due_date: "2026-12-10", days_overdue: 3, amount: "400.00", paid: "0.00", open: "400.00" }],
      total: "900.00", account_balance: "950.00" } });
    at("/reports/payables", <Payables />);
    expect(await screen.findByText("Received before supplier bills")).toBeInTheDocument();
    expect(screen.getByText("BILL-00003 (INV-77)")).toBeInTheDocument();
    expect(screen.getByText("3 days overdue")).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("does not equal the payables account (2000): ₹ 950.00");
  });

  it("GRNI: what is received and not billed, by item", async () => {
    mockApi({ ...session(ME.accountant), "GET /items": ITEMS, "GET /reports/grni": { lines: [
      { vendor_id: 1, vendor: "SteelCo", po_id: 7, po_number: "PO-00007", po_line_id: 11, item_id: 5, qty: "20.0000", value: "200.00" }],
      total: "200.00", account_balance: "200.00" } });
    at("/reports/grni", <Grni />);
    expect(await screen.findByText("Steel rod")).toBeInTheDocument();
    expect(screen.getByText("Equals the GRNI account (2200).")).toBeInTheDocument();
  });

  it("says so in plain language when the role may not read a report", async () => {
    mockApi({ ...session(ME.accountant), "GET /reports/receivables": () => ({ status: 403, body: { detail: "Missing permission: reports.read" } }) });
    at("/reports/receivables", <Receivables />);
    expect(await screen.findByRole("alert")).toHaveTextContent("You don't have permission to do this.");
  });
});

describe("money sums", () => {
  it("adds money exactly", async () => {
    const { sumMoney } = await import("../decimal");
    expect(sumMoney(["0.10", "0.20"])).toBe("0.30"); expect(sumMoney([])).toBe("0.00"); expect(sumMoney(["-5.25", "10"])).toBe("4.75");
    expect(sumMoney(["1", "x"])).toBeNull();
  });
});
