import { screen, within } from "@testing-library/react";
import { Receivables } from "../pages/Ledgers";
import PODetail from "../pages/PODetail";
import { ReceiveForm } from "../pages/Receive";
import { ProfitAndLoss } from "../pages/Reports";
import { ITEMS, ME, mockApi, PO, renderAt, session, VENDORS } from "./helpers";

const BIG = { ...PO, total: "120000.00", billed: "0.00", paid: "0.00",
  lines: [{ id: 11, item_id: 5, qty: "10.0000", unit_price: "12000.00", received_qty: "2.5000", billed_qty: "0.0000" }] };

describe("formats on the screens", () => {
  it("shows a loss in red brackets and zero as 0.00", async () => {
    mockApi({ ...session(ME.accountant), "GET /reports/profit-and-loss": { income: "0", expense: "120000.5", net_profit: "-120000.50" } });
    renderAt("/reports/profit-and-loss", { "/reports/profit-and-loss": <ProfitAndLoss /> });
    const loss = await screen.findByText("(₹ 1,20,000.50)");
    expect(loss).toHaveClass("neg");
    expect(screen.getByText("₹ 0.00")).not.toHaveClass("neg");
  });

  it("trims quantities and groups money the Indian way, right-aligned in tables", async () => {
    mockApi({ ...session(ME.accountant), "GET /purchase-orders/7": BIG, "GET /purchase-orders/7/bills": [], "GET /purchase-orders/7/returns": [], "GET /items": ITEMS,
              "GET /partners": VENDORS });
    renderAt("/purchase/7", { "/purchase/:id": <PODetail /> });
    const row = await screen.findByRole("row", { name: /Steel rod/ });
    expect([...row.querySelectorAll("td")].map((c) => c.textContent)).toEqual(["Steel rod", "10", "2.5", "0", "0", "₹ 12,000.00"]);
    expect([...row.querySelectorAll("td")].slice(1).every((c) => c.classList.contains("num"))).toBe(true);
    expect(screen.getByText("₹ 1,20,000.00")).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/\d\.0000|\d\.5000/);              // full precision stays in the data
  });

  it("shows what is still due on the receiving screen without trailing zeros", async () => {
    mockApi({ ...session(ME.warehouse), "GET /purchase-orders/7": BIG, "GET /items": ITEMS, "GET /warehouses": [{ id: 3, code: "MAIN", name: "Main" }] });
    renderAt("/receive/7", { "/receive/:id": <ReceiveForm /> });
    expect(await screen.findByText("Ordered 10 · Already received 2.5 · Still due 7.5")).toBeInTheDocument();
  });

  it("shows dates as dd-mm-yyyy", async () => {
    mockApi({ ...session(ME.accountant), "GET /reports/receivables": { lines: [
      { so_id: 9, so_number: "SO-00009", customer_id: 2, customer: "BuyerCo", invoice_date: "2026-11-01", due_date: "2026-12-01",
        days_overdue: 12, total: "118000.00", paid: "0.00", open: "118000.00" }], total: "118000.00", account_balance: "118000.00",
      advances: "0.00", net: "118000.00" } });
    renderAt("/reports/receivables", { "/reports/receivables": <Receivables /> });
    const row = await screen.findByRole("row", { name: /SO-00009/ });
    expect(within(row).getByText("01-11-2026")).toBeInTheDocument();
    expect(within(row).getByText("01-12-2026")).toBeInTheDocument();
    expect(within(row).getAllByText("₹ 1,18,000.00")).toHaveLength(2);
    expect(screen.getByText((_, el) => el?.tagName === "P" && el.textContent === "Total ₹ 1,18,000.00")).toBeInTheDocument();
  });
});
