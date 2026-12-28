import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { CustomerAdvances, NewReceipt, ReceiptDetail, ReceiptList } from "../pages/Receipts";
import { Receivables } from "../pages/Ledgers";
import { NAV } from "../nav";
import { oldestFirst } from "../receipts";
import { ME, mockApi, partners, renderAt, session } from "./helpers";

const pages = { "/receipts": <ReceiptList />, "/receipts/new": <NewReceipt />, "/receipts/:id": <ReceiptDetail />,
                "/reports/customer-advances": <CustomerAdvances />, "/reports/receivables": <Receivables /> };
const PERIODS = { timezone: "Asia/Kolkata", today: "2026-12-28", closed_through: null };
const invoice = (id: number, number: string, invoice_date: string, total: string, balance: string) => ({
  id, number, so_id: 9, so_number: "SO-00009", customer_id: 2, invoice_date, due_date: invoice_date, total, balance,
  paid: "0.00", payment_status: "unpaid" });
/** BuyerCo's two open invoices, oldest first: 118.00 (18.00 of it paid) and 236.00. */
const OPEN = [invoice(50, "INV-26-27-000001", "2026-12-01", "136.00", "118.00"), invoice(51, "INV-26-27-000002", "2026-12-10", "236.00", "236.00")];
/** RC-26-27-000001: 500 by bank from BuyerCo, 354 applied, 146 kept as an advance; 20 taken off and applied again. */
const RECEIPT = {
  id: 70, number: "RC-26-27-000001", customer_id: 2, receipt_date: "2026-12-20", amount: "500.00", allocated: "354.00",
  unallocated: "146.00", method: "bank", reference: "UTR 4471", status: "posted", created_by: 5,
  allocations: [
    { id: 1, invoice_id: 50, invoice_number: "INV-26-27-000001", so_id: 9, amount: "118.00", kind: "allocation", allocation_date: "2026-12-20", reverses_id: null, standing: true },
    { id: 2, invoice_id: 51, invoice_number: "INV-26-27-000002", so_id: 9, amount: "20.00", kind: "allocation", allocation_date: "2026-12-20", reverses_id: null, standing: false },
    { id: 3, invoice_id: 51, invoice_number: "INV-26-27-000002", so_id: 9, amount: "-20.00", kind: "unallocation", allocation_date: "2026-12-21", reverses_id: 2, standing: false },
    { id: 4, invoice_id: 51, invoice_number: "INV-26-27-000002", so_id: 9, amount: "236.00", kind: "allocation", allocation_date: "2026-12-22", reverses_id: null, standing: true }],
};
const cells = (row: HTMLElement) => [...row.querySelectorAll("td")].map((c) => c.textContent);

describe("spreading a receipt oldest first", () => {
  it("fills each invoice up to what it leaves open, exactly, and leaves the rest", () => {
    const two = [{ id: 1, balance: "118.00" }, { id: 2, balance: "236.00" }];
    expect(oldestFirst("150", two)).toEqual({ 1: "118.00", 2: "32.00" });
    expect(oldestFirst("0.10", [{ id: 1, balance: "0.07" }, { id: 2, balance: "0.20" }])).toEqual({ 1: "0.07", 2: "0.03" });
    expect(oldestFirst("500", two)).toEqual({ 1: "118.00", 2: "236.00" });
    expect(oldestFirst("100", two)).toEqual({ 1: "100.00", 2: "" });
    expect(oldestFirst("", two)).toEqual({ 1: "", 2: "" });
  });
});

describe("customer receipts", () => {
  it("are in the Sales menu for those who read the books", () => {
    const sales = NAV.find((g) => g.label === "Sales")!.items.find((i) => i.to === "/receipts")!;
    expect(sales.label).toBe("Customer receipts");
    expect([ME.accountant, ME.sales].map((me) => sales.show((p) => me.permissions.includes(p) || me.permissions.includes("*"))))
      .toEqual([true, false]);
  });

  it("lists receipts with what each applied and kept as an advance", async () => {
    mockApi({ ...session(ME.accountant), "GET /partners": partners, "GET /receipts": [RECEIPT] });
    renderAt("/receipts", pages);
    const table = await screen.findByRole("table", { name: "Customer receipts" });
    expect(cells(within(table).getAllByRole("row")[1])).toEqual(
      ["RC-26-27-000001", "20-12-2026", "BuyerCo", "Bank transfer", "UTR 4471", "₹ 500.00", "₹ 354.00", "₹ 146.00", "Posted"]);
    expect(screen.getByRole("link", { name: "New receipt" })).toHaveAttribute("href", "/receipts/new");
  });

  it("fills the open invoices oldest first, keeps the rest as an advance and sends one key", async () => {
    const calls = mockApi({ ...session(ME.accountant), "GET /partners": partners, "GET /periods": PERIODS,
      "GET /customers/2/open-invoices": OPEN, "POST /receipts": () => ({ status: 201, body: RECEIPT }), "GET /receipts/70": RECEIPT });
    renderAt("/receipts/new", pages);
    await screen.findByRole("option", { name: "BuyerCo" });
    await userEvent.selectOptions(screen.getByLabelText("Customer"), "2");
    await screen.findByRole("table", { name: "Open invoices" });
    await userEvent.type(screen.getByLabelText("Amount received"), "500");
    expect(screen.getByLabelText("Apply to INV-26-27-000001")).toHaveValue("118.00");
    expect(screen.getByLabelText("Apply to INV-26-27-000002")).toHaveValue("236.00");
    expect(screen.getByRole("status")).toHaveTextContent("Applied ₹ 354.00; kept as an advance ₹ 146.00");
    await userEvent.selectOptions(screen.getByLabelText("Method"), "upi");
    await userEvent.type(screen.getByLabelText("Reference (optional)"), "UTR 4471");
    await userEvent.click(screen.getByRole("button", { name: "Record receipt" }));
    const post = calls.find((c) => c.method === "POST" && c.url === "/receipts")!;
    expect(post.body).toEqual({ customer_id: 2, amount: "500", method: "upi", reference: "UTR 4471", allocations: [
      { invoice_id: 50, amount: "118.00" }, { invoice_id: 51, amount: "236.00" }] });
    expect(post.headers["Idempotency-Key"]).toBeTruthy();
    expect(await screen.findByRole("heading", { name: "RC-26-27-000001" })).toBeInTheDocument();
  });

  it("refuses more on an invoice than it leaves open, or more than the receipt", async () => {
    mockApi({ ...session(ME.accountant), "GET /partners": partners, "GET /periods": PERIODS, "GET /customers/2/open-invoices": OPEN });
    renderAt("/receipts/new", pages);
    await screen.findByRole("option", { name: "BuyerCo" });
    await userEvent.selectOptions(screen.getByLabelText("Customer"), "2");
    await screen.findByRole("table", { name: "Open invoices" });
    await userEvent.type(screen.getByLabelText("Amount received"), "100");
    const first = screen.getByLabelText("Apply to INV-26-27-000001");
    await userEvent.clear(first);
    await userEvent.type(first, "119");
    expect(screen.getByText("INV-26-27-000001 has only ₹ 118.00 open.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Record receipt" })).toBeDisabled();
    await userEvent.clear(first);
    await userEvent.type(first, "60");
    await userEvent.type(screen.getByLabelText("Apply to INV-26-27-000002"), "50");
    expect(screen.getByText("The amounts applied come to more than the receipt.")).toBeInTheDocument();
  });

  it("shows a receipt's history and allocates its advance oldest first", async () => {
    const calls = mockApi({ ...session(ME.accountant), "GET /partners": partners, "GET /receipts/70": RECEIPT,
      "POST /receipts/70/allocations": () => ({ body: { ...RECEIPT, allocated: "500.00", unallocated: "0.00" } }) });
    renderAt("/receipts/70", pages);
    const table = await screen.findByRole("table", { name: "Allocations" });
    expect(within(table).getAllByRole("row").slice(1).map(cells)).toEqual([
      ["20-12-2026", "INV-26-27-000001", "Order", "Applied", "₹ 118.00"],
      ["20-12-2026", "INV-26-27-000002", "Order", "Applied (undone)", "₹ 20.00"],
      ["21-12-2026", "INV-26-27-000002", "Order", "Taken off", "(₹ 20.00)"],
      ["22-12-2026", "INV-26-27-000002", "Order", "Applied", "₹ 236.00"]]);
    await userEvent.click(screen.getByRole("button", { name: "Allocate the advance" }));
    const post = calls.find((c) => c.method === "POST" && c.url.startsWith("/receipts"))!;
    expect([post.url, post.body, !!post.headers["Idempotency-Key"]]).toEqual(["/receipts/70/allocations", undefined, true]);
  });

  it("offers no allocation to those who do not keep the books, nor on a reversed receipt", async () => {
    mockApi({ ...session(ME.admin), "GET /partners": partners, "GET /receipts/70": { ...RECEIPT, status: "reversed", unallocated: "0.00" } });
    renderAt("/receipts/70", pages);
    expect(await screen.findByText("Reversed")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Allocate the advance" })).toBeNull();
  });

  it("reports customer advances against 2300, and receivables net of them", async () => {
    mockApi({ ...session(ME.accountant), "GET /reports/customer-advances": { customers: [{ customer_id: 2, customer: "BuyerCo",
      unallocated: "146.00", receipts: [{ id: 70, number: RECEIPT.number, receipt_date: "2026-12-20", amount: "500.00", unallocated: "146.00" }] }],
      total: "146.00", account_balance: "146.00" },
      "GET /reports/receivables": { lines: [], total: "0.00", account_balance: "0.00", advances: "146.00", net: "-146.00" } });
    renderAt("/reports/customer-advances", pages);
    const table = await screen.findByRole("table", { name: "Customer advances" });
    expect(cells(within(table).getAllByRole("row")[1])).toEqual(["BuyerCo", "RC-26-27-000001", "20-12-2026", "₹ 500.00", "₹ 146.00"]);
    expect(screen.getByRole("status")).toHaveTextContent("Equals the customer advances account (2300).");
  });

  it("shows receivables less the customers' advances", async () => {
    mockApi({ ...session(ME.accountant),
      "GET /reports/receivables": { lines: [], total: "0.00", account_balance: "0.00", advances: "146.00", net: "-146.00" } });
    renderAt("/reports/receivables", pages);
    expect(await screen.findByText(/Less customer advances/)).toHaveTextContent("Less customer advances ₹ 146.00");
    expect(screen.getByText(/Net owed/)).toHaveTextContent("Net owed (₹ 146.00)");
  });
});
