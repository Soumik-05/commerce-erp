import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { NAV } from "../nav";
import { NewSupplierPayment, SupplierPaymentDetail, SupplierPaymentList } from "../pages/SupplierPayments";
import { ME, mockApi, partners, renderAt, session } from "./helpers";

const pages = { "/supplier-payments": <SupplierPaymentList />, "/supplier-payments/new": <NewSupplierPayment />,
                "/supplier-payments/:id": <SupplierPaymentDetail /> };
const PERIODS = { timezone: "Asia/Kolkata", today: "2026-12-28", closed_through: null };
const doc = (balance_id: number, bill_id: number | null, number: string | null, posting_date: string, due_date: string,
             amount: string, balance: string) => ({
  balance_id, kind: bill_id ? "bill" : "received_before_bills", bill_id, number, vendor_ref: bill_id ? `SC/${bill_id}` : null,
  po_id: 7, po_number: "PO-00007", date: posting_date, posting_date, due_date, amount, paid: "0.00", debited: "0.00", balance,
  payment_status: "unpaid" });
/** SteelCo's open bills, oldest due first: 118.00 (18.00 of 136.00 paid) and 236.00. */
const OPEN = [doc(30, 3, "BILL-00003", "2026-12-01", "2026-12-31", "136.00", "118.00"),
              doc(31, 4, "BILL-00004", "2026-12-10", "2027-01-09", "236.00", "236.00")];
/** PV-26-27-000001: 500 by bank to SteelCo, 354 applied, 146 kept as an advance; 30 taken back by a debit note. */
const PAYMENT = {
  id: 60, number: "PV-26-27-000001", vendor_id: 1, payment_date: "2026-12-20", amount: "500.00", allocated: "324.00",
  unallocated: "176.00", method: "bank", reference: "UTR 991", status: "posted", created_by: 5,
  allocations: [
    { id: 1, balance_id: 30, kind: "allocation", bill_id: 3, number: "BILL-00003", vendor_ref: "SC/3", po_id: 7, po_number: "PO-00007",
      amount: "118.00", allocation_date: "2026-12-20", reverses_id: null, standing: true },
    { id: 2, balance_id: 31, kind: "allocation", bill_id: 4, number: "BILL-00004", vendor_ref: "SC/4", po_id: 7, po_number: "PO-00007",
      amount: "236.00", allocation_date: "2026-12-20", reverses_id: null, standing: false },
    { id: 3, balance_id: 31, kind: "debit_note", bill_id: 4, number: "BILL-00004", vendor_ref: "SC/4", po_id: 7, po_number: "PO-00007",
      amount: "-236.00", allocation_date: "2026-12-22", reverses_id: 2, standing: false },
    { id: 4, balance_id: 31, kind: "allocation", bill_id: 4, number: "BILL-00004", vendor_ref: "SC/4", po_id: 7, po_number: "PO-00007",
      amount: "206.00", allocation_date: "2026-12-22", reverses_id: null, standing: true }],
};
const cells = (row: HTMLElement) => [...row.querySelectorAll("td")].map((c) => c.textContent);

describe("supplier payments", () => {
  it("are in the Purchasing menu for those who read the books", () => {
    const item = NAV.flatMap((g) => g.items).find((i) => i.to === "/supplier-payments")!;
    expect(item.label).toBe("Supplier payments");
    expect([ME.accountant, ME.sales].map((me) => item.show((p) => me.permissions.includes(p) || me.permissions.includes("*"))))
      .toEqual([true, false]);
  });

  it("lists payments with what each applied and kept as an advance", async () => {
    mockApi({ ...session(ME.accountant), "GET /partners": partners, "GET /supplier-payments": [PAYMENT] });
    renderAt("/supplier-payments", pages);
    const table = await screen.findByRole("table", { name: "Supplier payments" });
    expect(cells(within(table).getAllByRole("row")[1])).toEqual(
      ["PV-26-27-000001", "20-12-2026", "SteelCo", "Bank transfer", "UTR 991", "₹ 500.00", "₹ 324.00", "₹ 176.00", "Posted"]);
    expect(screen.getByRole("link", { name: "New payment" })).toHaveAttribute("href", "/supplier-payments/new");
  });

  it("fills the open bills oldest due first, keeps the rest as an advance and sends one key", async () => {
    const calls = mockApi({ ...session(ME.accountant), "GET /partners": partners, "GET /periods": PERIODS,
      "GET /vendors/1/open-bills": OPEN, "POST /supplier-payments": () => ({ status: 201, body: PAYMENT }),
      "GET /supplier-payments/60": PAYMENT });
    renderAt("/supplier-payments/new", pages);
    await screen.findByRole("option", { name: "SteelCo" });
    await userEvent.selectOptions(screen.getByLabelText("Supplier"), "1");
    await screen.findByRole("table", { name: "Open bills" });
    await userEvent.type(screen.getByLabelText("Amount paid"), "500");
    expect(screen.getByLabelText("Apply to BILL-00003")).toHaveValue("118.00");
    expect(screen.getByLabelText("Apply to BILL-00004")).toHaveValue("236.00");
    expect(screen.getByRole("status")).toHaveTextContent("Applied ₹ 354.00; kept as an advance ₹ 146.00");
    await userEvent.selectOptions(screen.getByLabelText("Method"), "cheque");
    await userEvent.type(screen.getByLabelText("Reference (optional)"), "CHQ 104");
    await userEvent.click(screen.getByRole("button", { name: "Record payment" }));
    const post = calls.find((c) => c.method === "POST" && c.url === "/supplier-payments")!;
    expect(post.body).toEqual({ vendor_id: 1, amount: "500", method: "cheque", reference: "CHQ 104", allocations: [
      { bill_id: 3, amount: "118.00" }, { bill_id: 4, amount: "236.00" }] });
    expect(post.headers["Idempotency-Key"]).toBeTruthy();
    expect(await screen.findByRole("heading", { name: "PV-26-27-000001" })).toBeInTheDocument();
  });

  it("refuses more on a bill than it leaves open, or more than the payment", async () => {
    mockApi({ ...session(ME.accountant), "GET /partners": partners, "GET /periods": PERIODS, "GET /vendors/1/open-bills": OPEN });
    renderAt("/supplier-payments/new", pages);
    await screen.findByRole("option", { name: "SteelCo" });
    await userEvent.selectOptions(screen.getByLabelText("Supplier"), "1");
    await screen.findByRole("table", { name: "Open bills" });
    await userEvent.type(screen.getByLabelText("Amount paid"), "100");
    const first = screen.getByLabelText("Apply to BILL-00003");
    await userEvent.clear(first);
    await userEvent.type(first, "119");
    expect(screen.getByText("BILL-00003 has only ₹ 118.00 open.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Record payment" })).toBeDisabled();
    await userEvent.clear(first);
    await userEvent.type(first, "60");
    await userEvent.type(screen.getByLabelText("Apply to BILL-00004"), "50");
    expect(screen.getByText("The amounts applied come to more than the payment.")).toBeInTheDocument();
  });

  it("pays what receipts from before bills left payable only oldest first, sending no allocations", async () => {
    const early = doc(29, null, null, "2026-11-20", "2026-12-20", "60.00", "60.00");
    const calls = mockApi({ ...session(ME.accountant), "GET /partners": partners, "GET /periods": PERIODS,
      "GET /vendors/1/open-bills": [early, ...OPEN], "POST /supplier-payments": () => ({ status: 201, body: PAYMENT }),
      "GET /supplier-payments/60": PAYMENT });
    renderAt("/supplier-payments/new", pages);
    await screen.findByRole("option", { name: "SteelCo" });
    await userEvent.selectOptions(screen.getByLabelText("Supplier"), "1");
    await screen.findByRole("table", { name: "Open bills" });
    await userEvent.type(screen.getByLabelText("Amount paid"), "100");
    expect(screen.getByLabelText("Apply to PO-00007: received before bills")).toHaveValue("60.00");
    expect(screen.getByLabelText("Apply to PO-00007: received before bills")).toHaveAttribute("readonly");
    const bill = screen.getByLabelText("Apply to BILL-00003");
    await userEvent.clear(bill);
    await userEvent.type(bill, "10");
    expect(screen.getByText("Receipts from before bills are paid oldest due first only: use Fill oldest first.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Fill oldest first" }));
    await userEvent.click(screen.getByRole("button", { name: "Record payment" }));
    const post = calls.find((c) => c.method === "POST" && c.url === "/supplier-payments")!;
    expect(post.body).toEqual({ vendor_id: 1, amount: "100", method: "bank" });
  });

  it("explains the server's refusal in plain language", async () => {
    mockApi({ ...session(ME.accountant), "GET /partners": partners, "GET /periods": PERIODS, "GET /vendors/1/open-bills": OPEN,
      "POST /supplier-payments": () => ({ status: 409, body: { error: "Allocation exceeds the bill's balance",
                                                               detail: { bill_id: 3, balance: "100.00" } } }) });
    renderAt("/supplier-payments/new", pages);
    await screen.findByRole("option", { name: "SteelCo" });
    await userEvent.selectOptions(screen.getByLabelText("Supplier"), "1");
    await screen.findByRole("table", { name: "Open bills" });
    await userEvent.type(screen.getByLabelText("Amount paid"), "50");
    await userEvent.click(screen.getByRole("button", { name: "Record payment" }));
    expect(await screen.findByText("That is more than the bill still has open. Reload the page to see what is left."))
      .toBeInTheDocument();
  });

  it("shows a payment's history, debit notes included, and allocates its advance oldest due first", async () => {
    const calls = mockApi({ ...session(ME.accountant), "GET /partners": partners, "GET /supplier-payments/60": PAYMENT,
      "POST /supplier-payments/60/allocations": () => ({ body: { ...PAYMENT, allocated: "500.00", unallocated: "0.00" } }) });
    renderAt("/supplier-payments/60", pages);
    const table = await screen.findByRole("table", { name: "Allocations" });
    expect(within(table).getAllByRole("row").slice(1).map(cells)).toEqual([
      ["20-12-2026", "BILL-00003 · SC/3", "PO-00007", "Applied", "₹ 118.00"],
      ["20-12-2026", "BILL-00004 · SC/4", "PO-00007", "Applied (undone)", "₹ 236.00"],
      ["22-12-2026", "BILL-00004 · SC/4", "PO-00007", "Taken back by a debit note", "(₹ 236.00)"],
      ["22-12-2026", "BILL-00004 · SC/4", "PO-00007", "Applied", "₹ 206.00"]]);
    await userEvent.click(screen.getByRole("button", { name: "Allocate the advance" }));
    const post = calls.find((c) => c.method === "POST" && c.url.startsWith("/supplier-payments"))!;
    expect([post.url, post.body, !!post.headers["Idempotency-Key"]]).toEqual(["/supplier-payments/60/allocations", undefined, true]);
  });

  it("offers no allocation to those who do not keep the books, nor on a reversed payment", async () => {
    mockApi({ ...session(ME.admin), "GET /partners": partners,
              "GET /supplier-payments/60": { ...PAYMENT, status: "reversed", unallocated: "0.00" } });
    renderAt("/supplier-payments/60", pages);
    expect(await screen.findByText("Reversed")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Allocate the advance" })).toBeNull();
  });
});
