import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import Home from "../pages/Home";
import { HeldBills, NewBill } from "../pages/Bills";
import PODetail from "../pages/PODetail";
import { ITEMS, ME, mockApi, partners, PO, renderAt, session } from "./helpers";

// Line 11: 4 received, 1 billed, so 3 still to bill at the order price 10.00; line 12: nothing received yet.
const RECEIVED = { ...PO, status: "partially_received", cycle: "partly_billed", billed: "10.00", lines: [
  { id: 11, item_id: 5, qty: "10.0000", unit_price: "10.00", received_qty: "4.0000", billed_qty: "1.0000" },
  { id: 12, item_id: 6, qty: "3.0000", unit_price: "1.00", received_qty: "0.0000", billed_qty: "0.0000" }] };
const PERIODS = { timezone: "Asia/Kolkata", today: "2026-12-13", closed_through: null };
const bill = (extra: object = {}) => ({
  id: 3, number: "BILL-00003", po_id: 7, vendor_id: 1, vendor_ref: "INV-77", bill_date: "2026-12-13", due_date: "2027-01-12",
  status: "posted", value: "30.00", variance: "0.00", posting_date: "2026-12-13", created_by: 5, approved_by: null,
  lines: [{ po_line_id: 11, item_id: 5, qty: "3.0000", unit_price: "10.00", value: "30.00", grni_value: "30.00", held_for: [] }], ...extra });
const HELD = bill({ status: "held", value: "31.50", variance: null, posting_date: null,
  lines: [{ po_line_id: 11, item_id: 5, qty: "3.0000", unit_price: "10.50", value: "31.50", grni_value: null, held_for: ["price_pct"] }] });
const entering = (post: object) => mockApi({ ...session(ME.accountant), "GET /purchase-orders/7": RECEIVED, "GET /items": ITEMS,
  "GET /partners": partners, "GET /periods": PERIODS, "POST /purchase-orders/7/bills": post });
const enterBill = () => renderAt("/purchase/7/bill", { "/purchase/:id/bill": <NewBill />, "/purchase/:id": <p>order page</p> });
const posts = (calls: { method: string; url: string }[], url: string) => calls.filter((c) => c.method === "POST" && c.url === url);

describe("entering a supplier bill", () => {
  it("offers what is received and not billed, at the order price, dated the company's today, and posts it", async () => {
    const calls = entering(() => ({ status: 201, body: bill() }));
    enterBill();
    expect(await screen.findByLabelText("Quantity of Steel rod")).toHaveValue("3");
    expect(screen.getByLabelText("Price per unit of Steel rod (₹)")).toHaveValue("10.00");
    expect(screen.queryByLabelText("Quantity of Bolt")).toBeNull();
    expect(await screen.findByLabelText("Bill date")).toHaveValue("13-12-2026");
    expect(await screen.findByText(/30 days after the bill date/)).toBeInTheDocument();
    expect(screen.getByText("₹ 30.00")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Supplier's invoice number"), "INV-77");
    await userEvent.click(screen.getByRole("button", { name: "Record bill" }));
    expect(await screen.findByText("Bill BILL-00003 is posted.")).toBeInTheDocument();
    const [post] = posts(calls, "/purchase-orders/7/bills") as unknown as { body: unknown; headers: Record<string, string> }[];
    expect(post.body).toEqual({ vendor_ref: "INV-77", bill_date: "2026-12-13", lines: [{ line_id: 11, qty: "3", unit_price: "10.00" }] });
    expect(post.headers["Idempotency-Key"]).toBeTruthy();
    expect(screen.getByRole("link", { name: "Back to PO-00007" })).toHaveAttribute("href", "/purchase/7");
  });

  it("says why a bill beyond the price limits is held", async () => {
    const calls = entering(() => ({ status: 201, body: HELD }));
    enterBill();
    const price = await screen.findByLabelText("Price per unit of Steel rod (₹)");
    await userEvent.clear(price); await userEvent.type(price, "10.50");
    await userEvent.type(screen.getByLabelText("Supplier's invoice number"), "INV-77");
    await userEvent.click(screen.getByRole("button", { name: "Record bill" }));
    expect(await screen.findByText("Bill BILL-00003 is held for approval: a price is outside the company's limits.")).toBeInTheDocument();
    expect(screen.getByText(/Steel rod: 3 at ₹ 10.50, ordered at ₹ 10.00: the price is further from the order price than the allowed percentage/)).toBeInTheDocument();
    expect((posts(calls, "/purchase-orders/7/bills")[0] as unknown as { body: { lines: unknown } }).body.lines).toEqual([{ line_id: 11, qty: "3", unit_price: "10.50" }]);
  });

  it("re-uses its idempotency key on retry and explains a duplicate invoice number plainly", async () => {
    let n = 0;
    const calls = entering(() => (++n === 1 ? { status: 503, body: { detail: "Temporarily unavailable; try again shortly" } }
      : { status: 409, body: { error: "This supplier bill is already recorded", detail: { bill_id: 2, number: "BILL-00002" } } }));
    enterBill();
    await userEvent.type(await screen.findByLabelText("Supplier's invoice number"), "INV-77");
    await userEvent.type(screen.getByLabelText("Due date (optional)"), "31-01-2027");
    await userEvent.click(screen.getByRole("button", { name: "Record bill" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("This can't be done right now. Please try again in a few minutes.");
    await userEvent.click(screen.getByRole("button", { name: "Record bill" }));
    expect(await screen.findByText(/This supplier's invoice number is already recorded/)).toBeInTheDocument();
    const sent = posts(calls, "/purchase-orders/7/bills") as unknown as { body: { due_date: string }; headers: Record<string, string> }[];
    expect(sent).toHaveLength(2);
    expect(sent[1].headers["Idempotency-Key"]).toBe(sent[0].headers["Idempotency-Key"]);
    expect(sent[0].body.due_date).toBe("2027-01-31");
  });

  it("will not send more than is left to bill, a date after today or a due date before the bill date", async () => {
    entering(() => ({ status: 201, body: bill() }));
    enterBill();
    const qty = await screen.findByLabelText("Quantity of Steel rod");
    await userEvent.type(screen.getByLabelText("Supplier's invoice number"), "INV-77");
    await userEvent.clear(qty); await userEvent.type(qty, "3.5");
    expect(screen.getByText("Only 3 received and not billed.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Record bill" })).toBeDisabled();
    await userEvent.clear(qty); await userEvent.type(qty, "3");
    expect(screen.getByRole("button", { name: "Record bill" })).toBeEnabled();
    const billDate = await screen.findByLabelText("Bill date");
    await userEvent.clear(billDate); await userEvent.type(billDate, "14-12-2026");
    expect(screen.getByText("The bill date can't be after today (13-12-2026).")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Record bill" })).toBeDisabled();
    await userEvent.clear(billDate); await userEvent.type(billDate, "10-12-2026");
    await userEvent.type(screen.getByLabelText("Due date (optional)"), "09-12-2026");
    expect(screen.getByText("The due date can't be before the bill date.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Record bill" })).toBeDisabled();
  });
});

describe("bills on the purchase order", () => {
  const onPO = (me: object, bills: () => unknown[], more: object = {}) => mockApi({ ...session(me), "GET /purchase-orders/7": RECEIVED,
    "GET /items": ITEMS, "GET /partners": partners, "GET /purchase-orders/7/bills": () => ({ body: bills() }), "GET /purchase-orders/7/returns": [], "GET /purchase-orders/7/receipts": [], ...more });

  it("lists them, and lets finance enter one for what is received and not billed", async () => {
    onPO(ME.accountant, () => [bill()]);
    renderAt("/purchase/7", { "/purchase/:id": <PODetail /> });
    const table = await screen.findByRole("table", { name: "Supplier bills" });
    expect(within(table).getByText("BILL-00003")).toBeInTheDocument();
    expect(within(table).getByText("INV-77")).toBeInTheDocument();
    expect(within(table).getByText("Posted")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Enter supplier bill" })).toHaveAttribute("href", "/purchase/7/bill");
    expect(screen.queryByRole("button", { name: "Approve bill" })).toBeNull();
  });

  it("lets an approver approve a held bill once, with its reasons in view", async () => {
    let approved = false;
    const calls = onPO(ME.approver, () => [approved ? bill({ approved_by: 3 }) : HELD], {
      "POST /purchase-orders/7/bills/3/approve": () => { approved = true; return { body: bill({ approved_by: 3 }) }; } });
    renderAt("/purchase/7", { "/purchase/:id": <PODetail /> });
    expect(await screen.findByText("Held for approval")).toBeInTheDocument();
    expect(screen.getByText(/Steel rod: 3 at ₹ 10.50, ordered at ₹ 10.00: the price is further/)).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Enter supplier bill" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Approve bill" }));
    expect(await screen.findByText("Posted")).toBeInTheDocument();
    const [post] = posts(calls, "/purchase-orders/7/bills/3/approve") as unknown as { headers: Record<string, string> }[];
    expect(post.headers["Idempotency-Key"]).toBeTruthy();
  });

  it("rejects a held bill with a reason, and says plainly when someone has already decided", async () => {
    let n = 0;
    const calls = onPO(ME.approver, () => [HELD], {
      "POST /purchase-orders/7/bills/3/reject": () => (++n === 1 ? { status: 409, body: { error: "Only a held bill can be rejected (this one is posted)" } }
        : { body: bill({ status: "rejected" }) }) });
    renderAt("/purchase/7", { "/purchase/:id": <PODetail /> });
    await userEvent.click(await screen.findByRole("button", { name: "Reject bill…" }));
    expect(screen.getByRole("button", { name: "Confirm rejection" })).toBeDisabled();
    await userEvent.type(screen.getByLabelText("Reason (kept in the audit trail)"), "wrong price");
    await userEvent.click(screen.getByRole("button", { name: "Confirm rejection" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("This bill has already been dealt with: it is posted now. Reload the page to see it.");
    await userEvent.click(screen.getByRole("button", { name: "Confirm rejection" }));
    const sent = posts(calls, "/purchase-orders/7/bills/3/reject") as unknown as { body: unknown; headers: Record<string, string> }[];
    expect(sent.map((c) => c.body)).toEqual([{ reason: "wrong price" }, { reason: "wrong price" }]);
    expect(sent[1].headers["Idempotency-Key"]).toBe(sent[0].headers["Idempotency-Key"]);
  });

  it("tells someone who entered a held bill that another approver decides", async () => {
    onPO({ ...ME.approver, permissions: [...ME.approver.permissions, "finance.write"] }, () => [bill({ ...HELD, created_by: 3 })]);
    renderAt("/purchase/7", { "/purchase/:id": <PODetail /> });
    expect(await screen.findByText("You entered this bill, so another approver must approve it.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Approve bill" })).toBeNull();
  });
});

describe("the approvers' queue", () => {
  it("counts the held bills on the home page and lists them, each linked to its order", async () => {
    let decided = false;
    const queued = { ...HELD, po_number: "PO-00007", vendor: "SteelCo" };
    const calls = mockApi({ ...session(ME.approver), "GET /purchase-orders": [], "GET /items": ITEMS,
      "GET /supplier-bills": () => ({ body: decided ? [] : [queued] }),
      "POST /purchase-orders/7/bills/3/approve": () => { decided = true; return { body: bill() }; } });
    const { unmount } = renderAt("/", { "/": <Home /> });
    expect(await screen.findByText("1 waiting for a decision", { selector: "a[href='/bills/held'] span" })).toBeInTheDocument();
    unmount();
    renderAt("/bills/held", { "/bills/held": <HeldBills /> });
    expect(await screen.findByRole("link", { name: "PO-00007" })).toHaveAttribute("href", "/purchase/7");
    expect(screen.getByText(/SteelCo · invoice INV-77 of 13-12-2026 · ₹ 31.50/)).toBeInTheDocument();
    expect(screen.getByText(/Steel rod: 3 at ₹ 10.50: the price is further/)).toBeInTheDocument();
    expect(calls.some((c) => c.url === "/supplier-bills?status=held&limit=200")).toBe(true);
    await userEvent.click(screen.getByRole("button", { name: "Approve bill" }));
    expect(await screen.findByText("No bills are waiting for approval.")).toBeInTheDocument();
  });

  it("gives finance a tile for goods awaiting their bill", async () => {
    mockApi({ ...session(ME.accountant), "GET /purchase-orders": [] });
    renderAt("/", { "/": <Home /> });
    expect(await screen.findByRole("link", { name: /Goods to bill/ })).toHaveAttribute("href", "/reports/grni");
    expect(screen.queryByText("Bills to approve")).toBeNull();
  });
});
