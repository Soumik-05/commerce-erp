import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ArAging } from "../pages/Aging";
import { NAV } from "../nav";
import { CUSTOMERS, ME, mockApi, renderAt, session } from "./helpers";

const PERIODS = { timezone: "Asia/Kolkata", today: "2026-12-28", closed_through: null };
const sums = (o: Partial<Record<string, string>>) => ({ not_due: "0.00", "0_30": "0.00", "31_60": "0.00", "61_90": "0.00",
                                                         over_90: "0.00", advances: "0.00", ...o });
/** BuyerCo owes two invoices on 28 December: one 40 days late (31-60), one not due yet; it keeps a 100.00 advance. */
const AGING = {
  as_of: "2026-12-28", buckets: ["not_due", "0_30", "31_60", "61_90", "over_90"], customer_id: null,
  customers: [{ customer_id: 2, customer: "BuyerCo", ...sums({ not_due: "590.00", "31_60": "1180.00", advances: "100.00" }),
                total: "1770.00", net: "1670.00", invoices: [
    { invoice_id: 50, number: "INV-26-27-000001", so_id: 9, so_number: "SO-00009", invoice_date: "2026-10-19",
      due_date: "2026-11-18", days_past_due: 40, bucket: "31_60", total: "1180.00", paid: "0.00", credited: "0.00", open: "1180.00" },
    { invoice_id: 51, number: "INV-26-27-000002", so_id: 10, so_number: "SO-00010", invoice_date: "2026-12-20",
      due_date: "2027-01-19", days_past_due: -22, bucket: "not_due", total: "590.00", paid: "0.00", credited: "0.00", open: "590.00" }] }],
  totals: { ...sums({ not_due: "590.00", "31_60": "1180.00", advances: "100.00" }), total: "1770.00", net: "1670.00" },
  account_balance: "1770.00", advances_balance: "100.00", matches: true,
};
const routes = (aging: unknown = AGING) => ({ ...session(ME.accountant), "GET /periods": PERIODS, "GET /partners": CUSTOMERS,
                                              "GET /reports/ar-aging": aging });
const pages = { "/reports/ar-aging": <ArAging /> };
const cells = (row: HTMLElement) => [...row.querySelectorAll("td, th")].map((c) => c.textContent);

describe("AR aging", () => {
  it("shows each customer's buckets, total, advances and net, and opens a customer's invoices", async () => {
    mockApi(routes());
    renderAt("/reports/ar-aging", pages);
    const table = await screen.findByRole("table", { name: "AR aging by customer" });
    expect(cells(within(table).getAllByRole("row")[0])).toEqual(
      ["Customer", "Not due", "0-30", "31-60", "61-90", "Over 90", "Total", "Advances", "Net"]);
    const [, buyer, total] = within(table).getAllByRole("row");
    expect(cells(buyer)).toEqual(["BuyerCo (2 invoices)", "₹ 590.00", "-", "₹ 1,180.00", "-", "-", "₹ 1,770.00", "₹ 100.00", "₹ 1,670.00"]);
    expect(cells(total)[0]).toBe("Total");
    await userEvent.click(screen.getByRole("button", { name: "BuyerCo" }));
    expect(screen.getByRole("button", { name: "BuyerCo" })).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("link", { name: "INV-26-27-000001" })).toHaveAttribute("href", "/invoices/50");
    expect(screen.getByText("40 days past due")).toBeInTheDocument();
    expect(screen.getByText("Due in 22 days")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("Equals Receivables (1100) and Customer advances (2300)");
    expect(screen.getByText(/Less customer advances/)).toHaveTextContent("Less customer advances ₹ 100.00; net owed ₹ 1,670.00");
  });

  it("lists invoices one per row by invoice", async () => {
    mockApi(routes());
    renderAt("/reports/ar-aging", pages);
    await screen.findByRole("table", { name: "AR aging by customer" });
    await userEvent.click(screen.getByLabelText("By invoice"));
    const rows = within(screen.getByRole("table", { name: "AR aging by invoice" })).getAllByRole("row");
    expect(cells(rows[1])).toEqual(["BuyerCo", "INV-26-27-000001", "SO-00009", "19-10-2026", "18-11-2026", "40 days past due",
                                    "31-60", "₹ 1,180.00", "₹ 0.00", "₹ 0.00", "₹ 1,180.00"]);
    expect(cells(rows[2])[6]).toBe("Not due");
    expect(cells(rows[3])).toEqual(["Total", "₹ 1,770.00"]);
  });

  it("asks for a past day and one customer", async () => {
    const calls = mockApi(routes());
    renderAt("/reports/ar-aging", pages);
    await screen.findByRole("table", { name: "AR aging by customer" });
    await userEvent.selectOptions(screen.getByLabelText("Customer"), "2");
    await userEvent.type(screen.getByLabelText(/As of/), "30/11/2026");
    await userEvent.tab();
    const asked = calls.filter((c) => c.url.startsWith("/reports/ar-aging")).map((c) => c.url);
    expect(asked).toContain("/reports/ar-aging?customer_id=2");
    expect(asked.at(-1)).toBe("/reports/ar-aging?as_of=2026-11-30&customer_id=2");
  });

  it("says so when the totals do not equal the accounts, and when nobody owes anything", async () => {
    mockApi(routes({ ...AGING, matches: false, account_balance: "1800.00" }));
    renderAt("/reports/ar-aging", pages);
    expect(await screen.findByRole("status")).toHaveTextContent("Does not equal the accounts: 1100 ₹ 1,800.00, 2300 ₹ 100.00");
  });

  it("explains a day after today in plain words", async () => {
    mockApi(routes(() => ({ status: 422, body: { error: "as_of cannot be in the future", detail: { today: "2026-12-28" } } })));
    renderAt("/reports/ar-aging", pages);
    expect(await screen.findByRole("alert")).toHaveTextContent("The aging can't be as of a day after today.");
  });

  it("shows an empty day", async () => {
    mockApi(routes({ ...AGING, customers: [], totals: { ...sums({}), total: "0.00", net: "0.00" }, account_balance: "0.00",
                     advances_balance: "0.00" }));
    renderAt("/reports/ar-aging", pages);
    expect(await screen.findByText("No customer owed anything on this day.")).toBeInTheDocument();
  });

  it("downloads the CSV the server makes, named for its day", async () => {
    const calls = mockApi({ ...routes(), "GET /reports/ar-aging": (_i: RequestInit, url: string) => url.includes("format=csv")
      ? { body: "\ufeffkind,customer\r\ninvoice,'=HYPERLINK(1)\r\n", type: "text/csv; charset=utf-8" } : { body: AGING } });
    const made: Blob[] = [];
    URL.createObjectURL = vi.fn((b: Blob) => { made.push(b); return "blob:aging"; });
    URL.revokeObjectURL = vi.fn();
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
      expect(this.download).toBe("ar-aging-2026-12-28.csv");
    });
    renderAt("/reports/ar-aging", pages);
    await screen.findByRole("table", { name: "AR aging by customer" });
    await userEvent.click(screen.getByRole("button", { name: "Download CSV" }));
    expect(click).toHaveBeenCalledOnce();
    expect(calls.at(-1)!.url).toBe("/reports/ar-aging?format=csv");
    expect(await made[0].text()).toContain("'=HYPERLINK(1)");
    click.mockRestore();
  });

  it("is in the menu for who reads reports only", () => {
    const entry = NAV.flatMap((g) => g.items).find((i) => i.to === "/reports/ar-aging")!;
    expect(entry.label).toBe("AR aging");
    expect(entry.show((p) => ME.accountant.permissions.includes(p))).toBe(true);
    expect(entry.show((p) => ME.sales.permissions.includes(p))).toBe(false);
  });
});
