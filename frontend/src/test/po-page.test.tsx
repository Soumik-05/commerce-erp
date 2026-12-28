import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Grni } from "../pages/Ledgers";
import PODetail from "../pages/PODetail";
import POList from "../pages/POList";
import { ITEMS, ME, mockApi, partners, PO, renderAt, session } from "./helpers";

const lines = (received: string, billed: string) => [{ id: 11, item_id: 5, qty: "10.0000", unit_price: "10.00", received_qty: received, billed_qty: billed }];
const at = (po: object, me = ME.accountant) => {
  mockApi({ ...session(me), "GET /purchase-orders/7": { ...PO, ...po }, "GET /purchase-orders/7/bills": [], "GET /purchase-orders/7/returns": [], "GET /items": ITEMS, "GET /partners": partners });
  renderAt("/purchase/7", { "/purchase/:id": <PODetail /> });
};
const follows = (a: Element, b: Element) => (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0;

describe("the purchase order page", () => {
  it("puts the supplier bill entry before the payment box", async () => {
    at({ status: "received", cycle: "partly_billed", total: "100.00", billed: "40.00", paid: "0.00", lines: lines("10.0000", "4.0000") });
    const enter = await screen.findByRole("link", { name: "Enter supplier bill" });
    const pay = screen.getByRole("form", { name: "Pay the supplier" });
    expect(follows(enter, pay)).toBe(true);
    expect(within(pay).getByText("₹ 40.00 is billed and not paid yet: you can pay up to that.")).toBeInTheDocument();
    expect(screen.getByText(/Due/).closest("p")).toHaveTextContent("Total ₹ 100.00 · Billed ₹ 40.00 · Paid ₹ 0.00 · Due ₹ 40.00");
  });

  it("shows Fully paid, and no payment box, once everything is received, billed and paid", async () => {
    at({ status: "received", cycle: "paid", billed: "100.00", paid: "100.00", lines: lines("10.0000", "10.0000") });
    expect(await screen.findByRole("status")).toHaveTextContent("Fully paid");
    expect(screen.queryByLabelText("Pay supplier (₹)")).toBeNull();
    expect(screen.queryByRole("link", { name: "Enter supplier bill" })).toBeNull();
    expect(screen.getByText("Paid", { selector: ".badge" })).toHaveClass("tone-done");
  });

  it("says why there is nothing to pay when nothing is billed, or all that is billed is paid", async () => {
    at({ status: "received", cycle: "received", billed: "0.00", paid: "0.00", lines: lines("10.0000", "0.0000") });
    expect(await screen.findByText("Nothing to pay yet: no supplier bill has been entered.")).toBeInTheDocument();
    expect(screen.queryByLabelText("Pay supplier (₹)")).toBeNull();
    expect(screen.getByText("Received, to bill", { selector: ".badge" })).toHaveClass("tone-due");
  });

  it("says when what is billed so far is paid but more is to come", async () => {
    at({ status: "partially_received", cycle: "partly_paid", billed: "40.00", paid: "40.00", lines: lines("4.0000", "4.0000") });
    expect(await screen.findByText("Everything billed so far is paid.")).toBeInTheDocument();
    expect(screen.queryByRole("status")).toBeNull();
    expect(screen.queryByLabelText("Pay supplier (₹)")).toBeNull();
  });

  it("tells people who do not record payments what is due", async () => {
    at({ status: "received", cycle: "billed", billed: "100.00", paid: "0.00", lines: lines("10.0000", "10.0000") }, ME.approver);
    expect(await screen.findByText("₹ 100.00 is billed and not paid yet. Accounts records the payment.")).toBeInTheDocument();
    expect(screen.queryByLabelText("Pay supplier (₹)")).toBeNull();
  });
});

describe("the purchase order list", () => {
  it("shows each order's cycle from the API and filters on it", async () => {
    const calls = mockApi({ ...session(ME.accountant), "GET /partners": partners, "GET /purchase-orders": [
      { ...PO, id: 7, number: "PO-00007", cycle: "partly_paid" }, { ...PO, id: 8, number: "PO-00008", cycle: "ordered" }] });
    renderAt("/purchase", { "/purchase": <POList /> });
    const row = await screen.findByRole("row", { name: /PO-00007/ });
    expect([...row.querySelectorAll("td")].map((c) => c.textContent)).toEqual(["PO-00007", "SteelCo", "Partly paid", "₹ 100.00", "₹ 0.00", "₹ 0.00"]);
    expect(within(row).getByRole("link", { name: "PO-00007" })).toHaveAttribute("href", "/purchase/7");
    expect(within(row).getByText("Partly paid")).toHaveClass("tone-progress");
    expect(within(screen.getByRole("row", { name: /PO-00008/ })).getByText("Waiting for approval")).toHaveClass("tone-waiting");
    const filters = screen.getByRole("group", { name: "Filter by stage" });
    expect(within(filters).getAllByRole("button").map((b) => b.textContent)).toEqual(["All", "Waiting for approval",
      "Approved, goods awaited", "Partly received", "Received, to bill", "Partly billed", "Billed, to pay", "Partly paid", "Paid",
      "Rejected", "Cancelled"]);
    await userEvent.click(within(filters).getByRole("button", { name: "Billed, to pay" }));
    expect(calls.some((c) => c.url === "/purchase-orders?cycle=billed")).toBe(true);
    expect(within(filters).getByRole("button", { name: "Billed, to pay" })).toHaveAttribute("aria-pressed", "true");
  });

  it("still takes the status links the home page uses", async () => {
    const calls = mockApi({ ...session(ME.approver), "GET /partners": partners, "GET /purchase-orders": [] });
    renderAt("/purchase?status=draft", { "/purchase": <POList /> });
    expect(await screen.findByText(/No purchase orders at this stage/)).toBeInTheDocument();
    expect(calls.some((c) => c.url === "/purchase-orders?status=draft")).toBe(true);
    await userEvent.click(screen.getByRole("button", { name: "Show all" }));
    expect(calls.some((c) => c.url === "/purchase-orders")).toBe(true);
  });
});

describe("goods to bill", () => {
  const GRNI = { lines: [
    { vendor_id: 1, vendor: "SteelCo", po_id: 7, po_number: "PO-00007", po_line_id: 11, item_id: 5, qty: "20.0000", value: "200.00" },
    { vendor_id: 1, vendor: "SteelCo", po_id: 8, po_number: "PO-00008", po_line_id: 21, item_id: 6, qty: "5.0000", value: "5.00" }],
    total: "205.00", account_balance: "205.00" };

  it("has an Enter bill button on each row, for people who enter bills", async () => {
    mockApi({ ...session(ME.accountant), "GET /items": ITEMS, "GET /reports/grni": GRNI });
    renderAt("/reports/grni", { "/reports/grni": <Grni /> });
    for (const [po, id] of [["PO-00007", 7], ["PO-00008", 8]] as const) {
      const row = (await screen.findByRole("link", { name: po })).closest("tr")!;
      expect(within(row).getByRole("link", { name: "Enter bill" })).toHaveAttribute("href", `/purchase/${id}/bill`);
    }
  });

  it("has none for someone who may read it but not enter bills", async () => {
    mockApi({ ...session({ ...ME.accountant, permissions: ["reports.read", "master.read"] }), "GET /items": ITEMS, "GET /reports/grni": GRNI });
    renderAt("/reports/grni", { "/reports/grni": <Grni /> });
    expect(await screen.findByRole("link", { name: "PO-00007" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Enter bill" })).toBeNull();
  });
});
