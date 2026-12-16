import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import Periods from "../pages/Periods";
import Settings from "../pages/Settings";
import { ME, mockApi, renderAt, session } from "./helpers";

const status = (closed: string | null) => ({ timezone: "Asia/Kolkata", today: "2026-12-14", closed_through: closed });
const CHECKS = (ok: boolean) => ({ through: "2026-11", as_of: "2026-11-30", ok, checks: [
  { check: "trial_balance_balances", ok: true, detail: { total_debit: "120000.00", total_credit: "120000.00" } },
  { check: "gl_inventory_equals_stock_valuation", ok, detail: { gl_inventory: "300.00", stock_valuation: ok ? "300.00" : "250.00" } },
  { check: "stock_ledger_reconciles_to_balances", ok: true, detail: { count: 0, mismatches: [] } }] });
const periods = () => renderAt("/periods", { "/periods": <Periods /> });
const options = (label: string) => within(screen.getByLabelText(label)).getAllByRole("option").map((o) => o.textContent);

describe("the periods screen", () => {
  it("tells an accountant the books' date and how far they are closed, without the admin's controls", async () => {
    mockApi({ ...session(ME.accountant), "GET /periods": status("2026-10-31") });
    periods();
    expect(await screen.findByText(/Today for the books is/)).toHaveTextContent("Today for the books is Monday 14 December 2026 (Asia/Kolkata).");
    expect(screen.getByText(/The books are closed through/)).toHaveTextContent("The books are closed through 31-10-2026: nothing dated");
    expect(screen.getByText("Only an administrator can close or reopen months.")).toBeInTheDocument();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("closes a month once its checks pass, with an idempotency key", async () => {
    let closed = "2026-10-31";
    const calls = mockApi({ ...session(ME.admin), "GET /periods": () => ({ body: status(closed) }),
      "GET /periods/close-check": CHECKS(true),
      "POST /periods/2026-11/close": () => { closed = "2026-11-30"; return { body: { through: "2026-11", closed_through: "2026-11-30", checks: [] } }; } });
    periods();
    expect(await screen.findByLabelText("Month")).toHaveValue("2026-11");
    expect(options("Month")).toEqual(["November 2026"]);                   // the current month has not ended
    const close = screen.getByRole("button", { name: "Close the books through November 2026" });
    expect(close).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Run the checks" }));
    const list = await screen.findByRole("list", { name: "Checks as of 30-11-2026" });
    expect(within(list).getAllByRole("listitem").map((li) => li.textContent)).toEqual([
      "Passed Debits equal credits Debits ₹ 1,20,000.00, credits ₹ 1,20,000.00",
      "Passed The inventory account (1200) equals the stock valuation Account ₹ 300.00 Dr, stock ₹ 300.00",
      "Passed Stock movements add up to the stock on hand Every item at every warehouse adds up"]);
    expect(calls.some((c) => c.url === "/periods/close-check?through=2026-11")).toBe(true);
    await userEvent.click(close);
    expect(await screen.findByRole("status")).toHaveTextContent("The books are closed through 30-11-2026.");
    expect(calls.find((c) => c.method === "POST" && c.url === "/periods/2026-11/close")!.headers["Idempotency-Key"]).toBeTruthy();
    expect(await screen.findByText("Every month that has ended is closed.")).toBeInTheDocument();
    expect(options("Reopen from")[0]).toBe("November 2026");
  });

  it("keeps the close button off while a check fails, and shows the checks when a close is refused", async () => {
    let ok = false;
    mockApi({ ...session(ME.admin), "GET /periods": status(null), "GET /periods/close-check": () => ({ body: CHECKS(ok) }),
      "POST /periods/2026-11/close": () => ({ status: 409, body: { error: "Pre-close checks failed", detail: { ...CHECKS(false), failed: ["gl_inventory_equals_stock_valuation"] } } }) });
    periods();
    expect(await screen.findByText("No month is closed yet.")).toBeInTheDocument();
    const months = options("Month");
    expect([months.length, months[0], months.at(-1)]).toEqual([24, "November 2026", "December 2024"]);
    await userEvent.click(screen.getByRole("button", { name: "Run the checks" }));
    expect(await screen.findByText("Failed")).toHaveClass("tone-refused");
    expect(screen.getByText("Account ₹ 300.00 Dr, stock ₹ 250.00")).toBeInTheDocument();
    expect(screen.getByText("Fix what failed, then run the checks again.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Close the books through November 2026" })).toBeDisabled();
    ok = true;                                                             // fixed, but something posts before the close
    await userEvent.click(screen.getByRole("button", { name: "Run the checks" }));
    await screen.findByText("Account ₹ 300.00 Dr, stock ₹ 300.00");                 // the new checks, all passing
    await userEvent.click(screen.getByRole("button", { name: "Close the books through November 2026" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The checks did not pass, so nothing was closed. See what failed below.");
    expect(screen.getByText("Failed")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Close the books through November 2026" })).toBeDisabled();
  });

  it("reopens from a month with a reason, and explains a refusal", async () => {
    let closed: string | null = "2026-11-30";
    const calls = mockApi({ ...session(ME.admin), "GET /periods": () => ({ body: status(closed) }),
      "POST /periods/2026-10/reopen": () => ({ status: 409, body: { error: "That month is not closed", detail: { closed_through: null } } }),
      "POST /periods/2026-11/reopen": () => { closed = "2026-10-31"; return { body: { reopened_from: "2026-11", closed_through: "2026-10-31" } }; } });
    periods();
    expect(await screen.findByText("Every month that has ended is closed.")).toBeInTheDocument();
    const reopen = screen.getByRole("button", { name: "Reopen from November 2026" });
    await userEvent.type(screen.getByLabelText("Reason (kept in the audit log)"), "ab");
    expect(reopen).toBeDisabled();                                         // at least 3 characters
    await userEvent.type(screen.getByLabelText("Reason (kept in the audit log)"), "c late bill");
    await userEvent.selectOptions(screen.getByLabelText("Reopen from"), "October 2026");
    await userEvent.click(screen.getByRole("button", { name: "Reopen from October 2026" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("That month isn't closed, so there is nothing to reopen.");
    await userEvent.selectOptions(screen.getByLabelText("Reopen from"), "November 2026");
    await userEvent.click(screen.getByRole("button", { name: "Reopen from November 2026" }));
    expect(await screen.findByRole("status")).toHaveTextContent(
      "November 2026 and later months are open again. The books are closed through 31-10-2026.");
    expect(calls.find((c) => c.url === "/periods/2026-11/reopen")!.body).toEqual({ reason: "abc late bill" });
    expect(await screen.findByLabelText("Month")).toHaveValue("2026-11");
  });
});

describe("the company settings screen", () => {
  const SAVED = { po_approval_threshold: "50000.00", bill_price_tolerance_pct: "2.00", bill_price_tolerance_amount: "500.00",
                  gstin: "27AAPFU0939F1ZV", gst_state_code: "27" };
  const open = (routes: object = {}) => {
    const calls = mockApi({ ...session(ME.admin), "GET /company/settings": SAVED, ...routes });
    renderAt("/settings", { "/settings": <Settings /> });
    return calls;
  };

  it("explains each setting and sends only what changed", async () => {
    const calls = open({ "PATCH /company/settings": { ...SAVED, bill_price_tolerance_pct: "5.00" } });
    const pct = await screen.findByLabelText("Supplier bill price limit (%)");
    expect(pct).toHaveValue("2.00");
    expect(pct).toHaveAccessibleDescription("A bill line priced more than 2.00% away from the order price, up or down, holds the bill for approval.");
    expect(screen.getByLabelText("Purchase order approval limit (₹)")).toHaveAccessibleDescription(
      "An approver may approve a supplier's orders up to ₹ 50,000.00 in any 24 hours; above that an administrator must.");
    const save = screen.getByRole("button", { name: "Save changes" });
    expect(save).toBeDisabled();
    const amount = screen.getByLabelText("Supplier bill price limit per line (₹)");
    await userEvent.clear(amount); await userEvent.type(amount, "500");
    expect(save).toBeDisabled();                                           // 500 is the 500.00 already saved
    await userEvent.clear(pct); await userEvent.type(pct, "5");
    await userEvent.click(save);
    expect(await screen.findByRole("status")).toHaveTextContent("Saved. Each change is kept in the audit log.");
    const patch = calls.find((c) => c.method === "PATCH")!;
    expect(patch.body).toEqual({ bill_price_tolerance_pct: "5" });
    expect(patch.headers["Idempotency-Key"]).toBeTruthy();
  });

  it("refuses a percentage above 100 and money with more than 2 decimals", async () => {
    open();
    const pct = await screen.findByLabelText("Supplier bill price limit (%)");
    await userEvent.clear(pct); await userEvent.type(pct, "150");
    expect(pct).toHaveAttribute("aria-invalid", "true");
    expect(pct).toHaveAccessibleDescription("Enter a percentage from 0 to 100, with at most 2 decimals.");
    expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();
    await userEvent.clear(pct); await userEvent.type(pct, "100");
    const limit = screen.getByLabelText("Purchase order approval limit (₹)");
    await userEvent.clear(limit); await userEvent.type(limit, "12.345");
    expect(limit).toHaveAccessibleDescription("Enter an amount in rupees, with at most 2 decimals.");
    expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();
    await userEvent.clear(limit); await userEvent.type(limit, "1234567890123");
    expect(limit).toHaveAttribute("aria-invalid", "true");                 // more than the API takes
  });

  it("changes the company's GSTIN, upper case without spaces, and names its state (roadmap 1.4)", async () => {
    const calls = open({ "PATCH /company/settings": { ...SAVED, gstin: "29ABCDE1234F1ZW", gst_state_code: "29" } });
    const g = await screen.findByLabelText("GSTIN");
    expect(g).toHaveValue("27AAPFU0939F1ZV");
    expect(g).toHaveAccessibleDescription("Registered in state 27. Sales and bills compare it with each customer's and supplier's state.");
    await userEvent.clear(g); await userEvent.type(g, "29abcde 1234f1zw");
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Saved.");
    expect(calls.find((c) => c.method === "PATCH")!.body).toEqual({ gstin: "29ABCDE1234F1ZW" });
  });

  it("does not let the GSTIN be emptied", async () => {
    open();
    const g = await screen.findByLabelText("GSTIN");
    await userEvent.clear(g);
    expect(g).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();
  });

  it("changes the company's address, printed on its invoices (roadmap 1.5)", async () => {
    const calls = open({ "PATCH /company/settings": { ...SAVED, address: "Plot 12, MIDC, Pune" } });
    const a = await screen.findByLabelText("Address");
    expect(a).toHaveAccessibleDescription("Printed on your tax invoices, with the GSTIN.");
    await userEvent.type(a, "Plot 12, MIDC, Pune");
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Saved.");
    expect(calls.find((c) => c.method === "PATCH")!.body).toEqual({ address: "Plot 12, MIDC, Pune" });
  });
});
