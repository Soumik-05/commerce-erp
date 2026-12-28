import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import Home from "../pages/Home";
import NewSO from "../pages/NewSO";
import SODetail from "../pages/SODetail";
import SOList from "../pages/SOList";
import { ShipForm, ShipList } from "../pages/Ship";
import { CUSTOMERS, ITEMS, ME, mockApi, partners, renderAt, session, SHIPMENT, SO, WAREHOUSES, WIDGET } from "./helpers";

const master = { "GET /items": [...ITEMS, WIDGET], "GET /warehouses": WAREHOUSES, "GET /partners": partners };
const detail = { "/sales/:id": <SODetail />, "/sales/:id/ship": <ShipForm />, "/sales": <p>list</p>, "/ship": <p>orders to ship</p> };
const none = { "GET /sales-orders/9/payments": [], "GET /sales-orders/9/shipments": [], "GET /sales-orders/9/invoices": [],
               "GET /sales-orders/9/returns": [] };

describe("sales orders", () => {
  it("creates an order at the item's sale price, with an idempotency key, then opens it", async () => {
    const calls = mockApi({ ...session(ME.sales), ...master, "POST /sales-orders": () => ({ status: 201, body: SO }),
                            "GET /sales-orders/9": SO, ...none });
    renderAt("/sales/new", { "/sales/new": <NewSO />, ...detail });
    await screen.findByRole("option", { name: "BuyerCo" });                        // the customers have loaded
    await userEvent.selectOptions(screen.getByLabelText("Customer"), "2");
    expect(await screen.findByLabelText("Ship from")).toHaveValue("3");          // the only warehouse
    await userEvent.selectOptions(screen.getByLabelText("Item"), "8");
    expect(screen.getByLabelText("Price per unit (₹)")).toHaveValue("500.00");
    await userEvent.type(screen.getByLabelText("Quantity"), "2");
    expect(screen.getByText("₹ 1,000.00")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Create sales order" }));
    expect(await screen.findByRole("heading", { name: "SO-00009" })).toBeInTheDocument();
    const post = calls.find((c) => c.method === "POST" && c.url === "/sales-orders")!;
    expect(post.body).toEqual({ customer_id: 2, warehouse_id: 3, lines: [{ item_id: 8, qty: "2", unit_price: "500.00" }] });
    expect(post.headers["Idempotency-Key"]).toBeTruthy();
  });

  it("confirms, ships on the Ship screen, invoices and takes the payment, each step with its own key", async () => {
    let so = { ...SO }, shipments: object[] = [];
    const to = (status: string, extra = {}) => () => { so = { ...so, status, ...extra }; return { body: so }; };
    const calls = mockApi({ ...session(ME.admin), ...master, "GET /sales-orders/9": () => ({ body: so }),
      "GET /sales-orders/9/payments": () => ({ body: so.status === "paid" ? [{ id: 40, posting_date: "2026-12-14", amount: "1180.00", reversed: false }] : [] }),
      "GET /sales-orders/9/shipments": () => ({ body: shipments }), "GET /sales-orders/9/invoices": [],
      "POST /sales-orders/9/confirm": to("confirmed"),
      "POST /sales-orders/9/shipments": () => {
        so = { ...so, status: "shipped", lines: [{ ...SO.lines[0], shipped_qty: "2.0000", to_ship: "0.0000" }] };
        shipments = [SHIPMENT];
        return { status: 201, body: { ...SHIPMENT, order: so } };
      },
      "POST /sales-orders/9/invoice": to("invoiced", { payable: "1180.00" }),
      "POST /sales-orders/9/payments": to("paid", { paid: "1180.00", due: "0.00", payable: "0.00" }) });
    renderAt("/sales/9", detail);
    await userEvent.click(await screen.findByRole("button", { name: "Confirm order" }));
    await userEvent.click(await screen.findByRole("link", { name: "Ship…" }));
    expect(await screen.findByRole("heading", { name: "Ship SO-00009" })).toBeInTheDocument();
    expect(await screen.findByLabelText("Ship now")).toHaveValue("2");            // what is still to ship
    await userEvent.click(screen.getByRole("button", { name: "Ship" }));
    expect(await screen.findByRole("status")).toHaveTextContent("SH-2026-27-00001 posted: SO-00009 is fully shipped.");
    await userEvent.click(screen.getByRole("link", { name: "Open SO-00009" }));
    await userEvent.click(await screen.findByRole("button", { name: "Create invoice" }));
    expect(await screen.findByLabelText("Payment received (₹)")).toHaveValue("1180.00");   // what is due
    await userEvent.click(screen.getByRole("button", { name: "Record payment" }));
    expect(await screen.findByText("Paid")).toBeInTheDocument();
    expect(within(await screen.findByRole("table", { name: "Payments" })).getByText("₹ 1,180.00")).toBeInTheDocument();
    expect(within(screen.getByRole("table", { name: "Shipments" })).getByText("SH-2026-27-00001")).toBeInTheDocument();
    const posts = calls.filter((c) => c.method === "POST" && c.url.startsWith("/sales-orders/9"));
    expect(posts.map((c) => c.url)).toEqual(["/sales-orders/9/confirm", "/sales-orders/9/shipments", "/sales-orders/9/invoice", "/sales-orders/9/payments"]);
    expect(posts[1].body).toEqual({ lines: [{ line_id: 21, qty: "2" }] });
    expect(posts[3].body).toEqual({ amount: "1180.00" });
    expect(new Set(posts.map((c) => c.headers["Idempotency-Key"])).size).toBe(4);
  });

  it("says which item is short when shipping fails, and the retry re-uses the same key", async () => {
    let attempt = 0;
    const calls = mockApi({ ...session(ME.sales), ...master, "GET /sales-orders/9": { ...SO, status: "confirmed" }, ...none,
      "POST /sales-orders/9/shipments": () => {
        if (++attempt === 1) return { status: 409, body: { error: "Insufficient stock", detail: { item_id: 8, required: "2.0000", available: "0.5000" } } };
        return { status: 201, body: { ...SHIPMENT, order: { ...SO, status: "shipped" } } };
      } });
    renderAt("/sales/9/ship", detail);
    await userEvent.click(await screen.findByRole("button", { name: "Ship" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Not enough Widget in stock: 2 needed, 0.5 available.");
    await userEvent.click(screen.getByRole("button", { name: "Ship" }));
    expect(await screen.findByRole("status")).toHaveTextContent("is fully shipped");
    const keys = calls.filter((c) => c.url === "/sales-orders/9/shipments" && c.method === "POST").map((c) => c.headers["Idempotency-Key"]);
    expect(keys).toHaveLength(2); expect(keys[0]).toBe(keys[1]);
  });

  it("ships part of an order: each line pre-filled with what is left, never more", async () => {
    const order = { ...SO, status: "partially_shipped",
      lines: [{ ...SO.lines[0], qty: "5.0000", shipped_qty: "2.0000", to_ship: "3.0000" },
              { id: 22, item_id: 5, qty: "1.0000", unit_price: "10.00", shipped_qty: "1.0000", to_ship: "0.0000" }] };
    const calls = mockApi({ ...session(ME.sales), ...master, "GET /sales-orders/9": order, ...none,
      "POST /sales-orders/9/shipments": () => ({ status: 201, body: { ...SHIPMENT, number: "SH-2026-27-00002", order } }) });
    renderAt("/sales/9/ship", detail);
    expect(await screen.findByText("Ordered 5 · Already shipped 2 · To ship 3")).toBeInTheDocument();
    expect(screen.getByText("Ordered 1 · Already shipped 1 · To ship 0")).toBeInTheDocument();
    expect(screen.getAllByLabelText("Ship now")).toHaveLength(1);                 // the shipped line takes no quantity
    expect(screen.getByText("Fully shipped.")).toBeInTheDocument();
    expect(screen.getByText(/ships from MAIN/)).toBeInTheDocument();
    const field = screen.getByLabelText("Ship now"), ship = screen.getByRole("button", { name: "Ship" });
    expect(field).toHaveValue("3");
    for (const bad of ["4", "abc", "0", "1.00001"]) {
      await userEvent.clear(field); await userEvent.type(field, bad);
      expect(ship).toBeDisabled();
    }
    expect(field).toHaveAttribute("aria-invalid", "true");
    await userEvent.clear(field); await userEvent.type(field, "4");
    expect(screen.getByText("Enter a number up to 3.")).toBeInTheDocument();
    await userEvent.clear(field); await userEvent.type(field, "1.5");
    expect(ship).toBeEnabled();
    await userEvent.click(ship);
    expect(await screen.findByRole("status")).toHaveTextContent(
      "SH-2026-27-00002 posted: SO-00009 is partly shipped, the rest is still to ship.");
    expect(calls.find((c) => c.method === "POST" && c.url === "/sales-orders/9/shipments")!.body).toEqual({ lines: [{ line_id: 21, qty: "1.5" }] });
    expect(screen.getByRole("link", { name: "Back to orders to ship" })).toHaveAttribute("href", "/ship");
  });

  it("explains a shipment refused for more than is left to ship", async () => {
    mockApi({ ...session(ME.sales), ...master, "GET /sales-orders/9": { ...SO, status: "confirmed" }, ...none,
      "POST /sales-orders/9/shipments": () => ({ status: 409, body: { error: "Shipment exceeds the quantity left to ship",
        detail: { line_id: 21, ordered: "2.0000", shipped: "1.0000", to_ship: "1.0000" } } }) });
    renderAt("/sales/9/ship", detail);
    await userEvent.click(await screen.findByRole("button", { name: "Ship" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Someone has shipped part of this order meanwhile. Reload the page to see what is still to ship.");
  });

  it("has nothing to ship on an order that is not confirmed or partly shipped", async () => {
    mockApi({ ...session(ME.sales), ...master, "GET /sales-orders/9": { ...SO, status: "shipped" }, ...none });
    renderAt("/sales/9/ship", detail);
    expect(await screen.findByText("Nothing is left to ship on this order.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Ship" })).toBeNull();
    expect(screen.getByRole("link", { name: "Open SO-00009" })).toHaveAttribute("href", "/sales/9");
  });

  it("shows what has shipped and what is left, and each shipment, on a partly shipped order", async () => {
    const order = { ...SO, status: "partially_shipped", can_cancel: true, lines: [{ ...SO.lines[0], qty: "5.0000", shipped_qty: "2.0000", to_ship: "3.0000" }] };
    mockApi({ ...session(ME.sales), ...master, "GET /sales-orders/9": order, "GET /sales-orders/9/payments": [],
      "GET /sales-orders/9/invoices": [], "GET /sales-orders/9/shipments": [SHIPMENT, { ...SHIPMENT, id: 32, number: "SH-2026-27-00002", status: "reversed",
        lines: [{ ...SHIPMENT.lines[0], qty: "1.0000" }] }] });
    renderAt("/sales/9", detail);
    expect(await screen.findByText("Partly shipped, to ship the rest")).toBeInTheDocument();
    const lines = screen.getByRole("table", { name: "Lines" });
    expect(within(lines).getAllByRole("columnheader").map((c) => c.textContent)).toEqual(["Item", "Ordered", "Shipped", "To ship", "Price"]);
    expect([...within(lines).getAllByRole("row")[1].querySelectorAll("td")].map((c) => c.textContent)).toEqual(["Widget", "5", "2", "3", "₹ 500.00"]);
    const shipped = await screen.findByRole("table", { name: "Shipments" });
    expect(within(shipped).getAllByRole("row").slice(1).map((r) => [...r.querySelectorAll("td")].map((c) => c.textContent))).toEqual([
      ["SH-2026-27-00001", "16-12-2026", "MAIN", "Widget 2", "Posted", "Invoice"],
      ["SH-2026-27-00002", "16-12-2026", "MAIN", "Widget 1", "Reversed", ""]]);
    expect(screen.getByRole("link", { name: "Ship…" })).toHaveAttribute("href", "/sales/9/ship");
    expect(screen.queryByRole("button", { name: "Create invoice" })).toBeNull();
    expect(screen.getByText("Invoice each shipment below as it leaves; the order is invoiced once nothing is left to ship.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Cancel the rest…" })).toBeInTheDocument();
  });

  it("lists the orders waiting to be shipped, partly shipped first", async () => {
    mockApi({ ...session(ME.sales), ...master, "GET /sales-orders": (_init: RequestInit, url: string) => ({ body:
      url.includes("status=confirmed") ? [{ ...SO, status: "confirmed" }]
        : url.includes("status=partially_shipped") ? [{ ...SO, id: 10, number: "SO-00010", status: "partially_shipped" }] : [] }) });
    renderAt("/ship", { "/ship": <ShipList /> });
    const cards = await screen.findAllByRole("link", { name: /SO-0001?\d/ });
    expect(cards.map((c) => c.getAttribute("href"))).toEqual(["/sales/10/ship", "/sales/9/ship"]);
    expect(cards[0]).toHaveTextContent("Partly shipped, to ship the rest");
    expect(cards[1]).toHaveTextContent("BuyerCo");
  });

  it("says when no order is waiting to be shipped", async () => {
    mockApi({ ...session(ME.sales), ...master, "GET /sales-orders": [] });
    renderAt("/ship", { "/ship": <ShipList /> });
    expect(await screen.findByText("No order is waiting to be shipped.")).toBeInTheDocument();
  });

  it("explains a refused payment in plain language", async () => {
    const calls = mockApi({ ...session(ME.accountant), ...master, "GET /sales-orders/9": { ...SO, status: "invoiced", payable: "1180.00" }, ...none,
      "POST /sales-orders/9/payments": () => ({ status: 409, body: { error: "Payment must be positive and not exceed the amount due", detail: { due: "1180.00" } } }) });
    renderAt("/sales/9", detail);
    const amount = await screen.findByLabelText("Payment received (₹)");
    await userEvent.clear(amount); await userEvent.type(amount, "2000");
    await userEvent.click(screen.getByRole("button", { name: "Record payment" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("no more than the amount due");
    expect(calls.find((c) => c.url === "/sales-orders/9/payments" && c.method === "POST")!.body).toEqual({ amount: "2000" });
  });

  it("offers each step only to whom may take it", async () => {
    mockApi({ ...session(ME.sales), ...master, "GET /sales-orders/9": { ...SO, status: "invoiced", payable: "1180.00" }, ...none });
    const { unmount } = renderAt("/sales/9", detail);
    expect(await screen.findByText(/Accounts records the customer's payment/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Record payment" })).toBeNull();
    unmount();
    mockApi({ ...session(ME.accountant), ...master, "GET /sales-orders/9": { ...SO, status: "confirmed" }, ...none });
    renderAt("/sales/9", detail);
    expect(await screen.findByText("Confirmed, to ship")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Ship…" })).toBeNull();
  });

  it("shows a cancelled order with no step to take, for sales or anyone else", async () => {
    for (const me of [ME.sales, ME.accountant]) {
      mockApi({ ...session(me), ...master, "GET /sales-orders/9": { ...SO, status: "cancelled" }, ...none });
      const { unmount } = renderAt("/sales/9", detail);
      expect(await screen.findByText("Cancelled")).toBeInTheDocument();
      expect(screen.queryAllByRole("button")).toHaveLength(0);
      expect(screen.queryByRole("link", { name: "Ship…" })).toBeNull();
      expect(screen.queryByText(/next step/)).toBeNull();
      unmount();
    }
  });

  it("lists orders by status with their customer and total", async () => {
    const calls = mockApi({ ...session(ME.sales), ...master, "GET /sales-orders": [{ ...SO, status: "invoiced" }] });
    renderAt("/sales", { "/sales": <SOList /> });
    expect(await screen.findByText("SO-00009")).toBeInTheDocument();
    expect(await screen.findByText(CUSTOMERS[0].name)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Invoiced, awaiting payment" }));
    expect(calls.some((c) => c.url === "/sales-orders?status=invoiced")).toBe(true);
    await userEvent.click(screen.getByRole("button", { name: "Partly shipped, to ship the rest" }));
    expect(calls.some((c) => c.url === "/sales-orders?status=partially_shipped")).toBe(true);
    await userEvent.click(screen.getByRole("button", { name: "Cancelled" }));
    expect(calls.some((c) => c.url === "/sales-orders?status=cancelled")).toBe(true);
    expect(screen.getByRole("link", { name: "+ New sales order" })).toBeInTheDocument();
  });

  it("gives the sales role its tiles", async () => {
    mockApi({ ...session(ME.sales), ...master });
    renderAt("/", { "/": <Home /> });
    expect(await screen.findByText("Sales orders")).toBeInTheDocument();
    expect(screen.getByText("New sales order")).toBeInTheDocument();
    expect(screen.queryByText(/no screens in this version/)).toBeNull();
  });
});
