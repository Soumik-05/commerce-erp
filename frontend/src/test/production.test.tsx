import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import Home from "../pages/Home";
import { MODetail, MOList, NewMO } from "../pages/Production";
import { ITEMS, ME, mockApi, renderAt, session, WAREHOUSES, WIDGET } from "./helpers";

const ALL_ITEMS = [...ITEMS, WIDGET];
const MO = { id: 5, number: "MO-00005", item_id: 8, warehouse_id: 3, qty: "10.0000", status: "draft", cost: "0.00" };
const NEEDS = [{ item_id: 5, required: "20.0000", on_hand: "15.0000", reserved: "3.0000", available: "12.0000", shortage: "8.0000" },
               { item_id: 6, required: "40.0000", on_hand: "400.0000", reserved: "0.0000", available: "400.0000", shortage: "0" }];
const base = (me: object, routes: object = {}) => mockApi({ ...session(me), "GET /items": ALL_ITEMS, "GET /warehouses": WAREHOUSES, ...routes });
const detail = () => renderAt("/production/5", { "/production/:id": <MODetail /> });
const posts = (calls: { method: string; url: string }[], url: string) =>
  calls.filter((c) => c.method === "POST" && c.url === url) as unknown as { body: unknown; headers: Record<string, string> }[];

describe("production orders", () => {
  it("lists orders with what they make, where, and their status", async () => {
    base(ME.warehouse, { "GET /production-orders": [MO, { ...MO, id: 6, number: "MO-00006", status: "completed", cost: "240.00" }] });
    renderAt("/production", { "/production": <MOList /> });
    expect(await screen.findByRole("link", { name: "MO-00005" })).toHaveAttribute("href", "/production/5");
    const row = screen.getByRole("row", { name: /MO-00006/ });
    expect(within(row).getByText("Widget")).toBeInTheDocument();
    expect(within(row).getByText("Completed")).toBeInTheDocument();
    expect(within(row).getByText("₹ 240.00")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "New production order" })).toHaveAttribute("href", "/production/new");
  });

  it("creates an order for a finished item, with an idempotency key, then opens it", async () => {
    const calls = base(ME.warehouse, { "POST /production-orders": () => ({ status: 201, body: MO }), "GET /production-orders/5": MO,
                                       "GET /production-orders/5/requirements": NEEDS });
    renderAt("/production/new", { "/production/new": <NewMO />, "/production/:id": <MODetail /> });
    const item = await screen.findByLabelText("Make");
    await screen.findByRole("option", { name: "Widget" });
    expect(within(item).getAllByRole("option").map((o) => o.textContent)).toEqual(["Choose…", "Widget"]);   // finished items only
    await userEvent.selectOptions(item, "Widget");
    await userEvent.selectOptions(screen.getByLabelText("At warehouse"), "Main");
    await userEvent.type(screen.getByLabelText("Quantity"), "10");
    await userEvent.click(screen.getByRole("button", { name: "Create production order" }));
    expect(await screen.findByRole("heading", { name: "MO-00005" })).toBeInTheDocument();
    const [post] = posts(calls, "/production-orders");
    expect(post.body).toEqual({ item_id: 8, warehouse_id: 3, qty: "10" });
    expect(post.headers["Idempotency-Key"]).toBeTruthy();
  });

  it("shows what an order needs against what is on hand and available, and releases it", async () => {
    let released = false;
    const calls = base(ME.warehouse, { "GET /production-orders/5": () => ({ body: { ...MO, status: released ? "released" : "draft" } }),
      "GET /production-orders/5/requirements": NEEDS, "POST /production-orders/5/release": () => { released = true; return { body: { ...MO, status: "released" } }; } });
    detail();
    const table = await screen.findByRole("table", { name: "Materials" });
    const steel = within(table).getByRole("row", { name: /Steel rod/ });
    expect(within(steel).getByText("8 short")).toBeInTheDocument();
    expect(steel).toHaveTextContent(/^Steel rod2015128 short$/);           // needed, on hand, available (3 reserved)
    expect(within(table).getByRole("row", { name: /Bolt/ })).toHaveTextContent("Enough");
    expect(screen.getByText("Main")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Release" }));
    expect(await screen.findByText("Released, to complete")).toBeInTheDocument();
    expect(posts(calls, "/production-orders/5/release")).toHaveLength(1);
  });

  it("completes a released order, re-using the key on retry, and names what is short", async () => {
    let n = 0;
    const calls = base(ME.warehouse, { "GET /production-orders/5": () => ({ body: n < 2 ? { ...MO, status: "released" } : { ...MO, status: "completed", cost: "240.00" } }),
      "GET /production-orders/5/requirements": NEEDS,
      "POST /production-orders/5/complete": () => (++n === 1
        ? { status: 409, body: { error: "Material shortage", detail: [{ item_id: "5", required: "20.0000", on_hand: "15.0000", reserved: "3.0000", available: "12.0000", shortage: "8.0000" }] } }
        : { body: { ...MO, status: "completed", cost: "240.00" } }) });
    detail();
    await userEvent.click(await screen.findByRole("button", { name: "Complete" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Not enough materials to make this: Steel rod: 20 needed, 12 available (8 short).");
    await userEvent.click(screen.getByRole("button", { name: "Complete" }));
    expect(await screen.findByText("Completed")).toBeInTheDocument();
    expect(screen.getByText("₹ 240.00")).toBeInTheDocument();
    const sent = posts(calls, "/production-orders/5/complete");
    expect(sent).toHaveLength(2);
    expect(sent[1].headers["Idempotency-Key"]).toBe(sent[0].headers["Idempotency-Key"]);
  });

  it("says plainly that an item without a bill of materials cannot be made", async () => {
    base(ME.warehouse, { "GET /production-orders/5": MO,
      "GET /production-orders/5/requirements": () => ({ status: 409, body: { error: "No BOM defined for this item", detail: null } }) });
    detail();
    expect(await screen.findByRole("alert")).toHaveTextContent("This item has no bill of materials yet, so it can't be made. Add one first.");
  });

  it("lets finance read orders and what they need, but not change them", async () => {
    base(ME.accountant, { "GET /production-orders/5": { ...MO, status: "released" }, "GET /production-orders/5/requirements": NEEDS });
    detail();
    const table = await screen.findByRole("table", { name: "Materials" });           // production.read is enough (R15)
    expect(within(table).getByRole("row", { name: /Steel rod/ })).toHaveTextContent("8 short");
    expect(screen.queryByRole("button", { name: "Complete" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Release" })).toBeNull();
  });

  it("gives the stores the production tiles", async () => {
    mockApi({ ...session(ME.warehouse), "GET /purchase-orders": [] });
    renderAt("/", { "/": <Home /> });
    expect(await screen.findByRole("link", { name: /Production orders/ })).toHaveAttribute("href", "/production");
    expect(screen.getByRole("link", { name: /New production order/ })).toHaveAttribute("href", "/production/new");
  });
});
