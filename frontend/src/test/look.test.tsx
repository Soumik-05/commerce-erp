/** The look (roadmap 0.2.8b): status colours by meaning, tables in scroll boxes, empty states that offer the next step
 *  only to people who may take it, the account links in the narrow-screen menu. */
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import App from "../App";
import { token } from "../api";
import NewPO from "../pages/NewPO";
import POList from "../pages/POList";
import { MOList } from "../pages/Production";
import SOList from "../pages/SOList";
import { Badge, MOBadge, SOBadge } from "../ui";
import { ITEMS, ME, mockApi, partners, renderAt, session, SO } from "./helpers";

afterEach(() => { token.clear(); window.location.hash = ""; });

describe("status colours", () => {
  it.each([
    ["Waiting for approval", <Badge status="draft" />, "tone-waiting"],
    ["Approved, goods awaited", <Badge status="approved" />, "tone-due"],          // the stores have goods to receive
    ["Partly received", <Badge status="partially_received" />, "tone-progress"],
    ["Fully received", <Badge status="received" />, "tone-done"],
    ["Cancelled", <Badge status="cancelled" />, "tone-refused"],
    ["Draft, to confirm", <SOBadge status="draft" />, "tone-waiting"],
    ["Partly shipped, to ship the rest", <SOBadge status="partially_shipped" />, "tone-progress"],
    ["Shipped, to invoice", <SOBadge status="shipped" />, "tone-due"],
    ["Paid", <SOBadge status="paid" />, "tone-done"],
    ["Released, to complete", <MOBadge status="released" />, "tone-progress"],
    ["Completed", <MOBadge status="completed" />, "tone-done"],
  ])("%s", (label, badge, tone) => {
    render(badge);
    expect(screen.getByText(label)).toHaveClass("badge", tone);
  });
});

describe("tables", () => {
  it("every table on a page sits in a scroll box", () => {
    const dir = join(process.cwd(), "src", "pages");
    for (const f of readdirSync(dir)) {
      const src = readFileSync(join(dir, f), "utf-8");
      const tables = src.split("<table").length - 1, wrapped = src.split('<div className="table-wrap"><table').length - 1;
      expect([f, wrapped]).toEqual([f, tables]);
    }
  });

  it("shows sales orders as a table, with what is still to be paid on invoiced ones", async () => {
    mockApi({ ...session(ME.sales), "GET /partners": partners,
      "GET /sales-orders": [{ ...SO, status: "invoiced", total: "118000.00", due: "18000.00", payable: "18000.00" },
                            { ...SO, id: 10, number: "SO-00010", payable: "0.00" }] });
    renderAt("/sales", { "/sales": <SOList /> });
    const row = await screen.findByRole("row", { name: /SO-00009/ });
    expect([...row.querySelectorAll("td")].map((c) => c.textContent)).toEqual(
      ["SO-00009", "BuyerCo", "Invoiced, awaiting payment", "₹ 1,18,000.00", "₹ 18,000.00"]);
    expect(within(screen.getByRole("row", { name: /SO-00010/ })).getAllByRole("cell").at(-1)).toHaveTextContent(/^$/);
  });
});

describe("empty states", () => {
  it("offer a first purchase order only to someone who may create one", async () => {
    mockApi({ ...session(ME.admin), "GET /partners": partners, "GET /purchase-orders": [] });
    const { unmount } = renderAt("/purchase", { "/purchase": <POList /> });
    expect(await screen.findByText(/No purchase orders yet/)).toHaveTextContent("No purchase orders yet. Create the first one.");
    expect(screen.getByRole("link", { name: "Create the first one" })).toHaveAttribute("href", "/purchase/new");
    unmount();
    mockApi({ ...session(ME.approver), "GET /partners": partners, "GET /purchase-orders": [] });
    renderAt("/purchase", { "/purchase": <POList /> });
    expect(await screen.findByText(/No purchase orders yet/)).toHaveTextContent(/^No purchase orders yet\.$/);
  });

  it("offer to show everything when a filter finds nothing", async () => {
    const calls = mockApi({ ...session(ME.warehouse), "GET /items": ITEMS, "GET /warehouses": [], "GET /production-orders": [] });
    renderAt("/production?status=completed", { "/production": <MOList /> });
    expect(await screen.findByText(/No production orders with this status/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Show all" }));
    expect(await screen.findByText(/No production orders yet/)).toHaveTextContent("No production orders yet. Plan the first one.");
    expect(calls.at(-1)!.url).toBe("/production-orders");
  });

  it("send an admin to add a missing supplier, and tell a purchaser who can", async () => {
    mockApi({ ...session(ME.admin), "GET /partners": [], "GET /items": ITEMS });
    const { unmount } = renderAt("/purchase/new", { "/purchase/new": <NewPO /> });
    expect(await screen.findByRole("link", { name: "Add one" })).toHaveAttribute("href", "/partners?kind=vendor");
    unmount();
    mockApi({ ...session({ ...ME.admin, role: "purchaser", permissions: ["master.read", "purchase.read", "purchase.write", "inventory.read"] }),
              "GET /partners": [], "GET /items": ITEMS });
    renderAt("/purchase/new", { "/purchase/new": <NewPO /> });
    expect(await screen.findByText(/No suppliers yet/)).toHaveTextContent("No suppliers yet. An administrator needs to add one first.");
    expect(screen.queryByRole("link", { name: "Add one" })).toBeNull();
  });
});

describe("the narrow-screen menu", () => {
  it("carries the account: who is signed in, Security and Sign out", async () => {
    const calls = mockApi({ ...session(ME.accountant), "GET /purchase-orders": [], "GET /supplier-bills": [],
                            "POST /auth/logout": () => ({ status: 204 }) });
    window.location.hash = "#/";
    render(<App />);
    const nav = await screen.findByRole("navigation", { name: "Main" });
    expect(within(nav).queryByRole("group", { name: "Account" })).toBeNull();      // the header has them on a wide screen
    await userEvent.click(screen.getByRole("button", { name: "Menu" }));
    const account = within(nav).getByRole("group", { name: "Account" });
    expect(within(account).getByText("acct@x.com · Accounts")).toBeInTheDocument();
    expect(within(account).getByRole("link", { name: "Security" })).toHaveAttribute("href", "#/security");
    await userEvent.click(within(account).getByRole("button", { name: "Sign out" }));
    expect(await screen.findByLabelText(/Email/)).toBeInTheDocument();
    expect(calls.some((c) => c.method === "POST" && c.url === "/auth/logout")).toBe(true);
  });
});
