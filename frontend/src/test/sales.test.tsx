import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import Home from "../pages/Home";
import NewSO from "../pages/NewSO";
import SODetail from "../pages/SODetail";
import SOList from "../pages/SOList";
import { CUSTOMERS, ITEMS, ME, mockApi, partners, renderAt, session, SO, WAREHOUSES, WIDGET } from "./helpers";

const master = { "GET /items": [...ITEMS, WIDGET], "GET /warehouses": WAREHOUSES, "GET /partners": partners };
const detail = { "/sales/:id": <SODetail />, "/sales": <p>list</p> };

describe("sales orders", () => {
  it("creates an order at the item's sale price, with an idempotency key, then opens it", async () => {
    const calls = mockApi({ ...session(ME.sales), ...master, "POST /sales-orders": () => ({ status: 201, body: SO }),
                            "GET /sales-orders/9": SO, "GET /sales-orders/9/payments": [] });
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

  it("confirms, ships, invoices and takes the payment, each step with its own key", async () => {
    let so = { ...SO };
    const to = (status: string, extra = {}) => () => { so = { ...so, status, ...extra }; return { body: so }; };
    const calls = mockApi({ ...session(ME.admin), ...master, "GET /sales-orders/9": () => ({ body: so }),
      "GET /sales-orders/9/payments": () => ({ body: so.status === "paid" ? [{ id: 40, posting_date: "2026-12-14", amount: "1180.00", reversed: false }] : [] }),
      "POST /sales-orders/9/confirm": to("confirmed"), "POST /sales-orders/9/ship": to("shipped"),
      "POST /sales-orders/9/invoice": to("invoiced"), "POST /sales-orders/9/payments": to("paid", { paid: "1180.00", due: "0.00" }) });
    renderAt("/sales/9", detail);
    await userEvent.click(await screen.findByRole("button", { name: "Confirm order" }));
    await userEvent.click(await screen.findByRole("button", { name: "Ship order" }));
    await userEvent.click(await screen.findByRole("button", { name: "Create invoice" }));
    expect(await screen.findByLabelText("Payment received (₹)")).toHaveValue("1180.00");   // what is due
    await userEvent.click(screen.getByRole("button", { name: "Record payment" }));
    expect(await screen.findByText("Paid")).toBeInTheDocument();
    expect(within(await screen.findByRole("table", { name: "Payments" })).getByText("₹ 1,180.00")).toBeInTheDocument();
    const posts = calls.filter((c) => c.method === "POST" && c.url.startsWith("/sales-orders/9"));
    expect(posts.map((c) => c.url)).toEqual(["/sales-orders/9/confirm", "/sales-orders/9/ship", "/sales-orders/9/invoice", "/sales-orders/9/payments"]);
    expect(posts[3].body).toEqual({ amount: "1180.00" });
    expect(new Set(posts.map((c) => c.headers["Idempotency-Key"])).size).toBe(4);
  });

  it("says which item is short when shipping fails, and the retry re-uses the same key", async () => {
    let attempt = 0, status = "confirmed";
    const calls = mockApi({ ...session(ME.sales), ...master, "GET /sales-orders/9": () => ({ body: { ...SO, status } }),
      "GET /sales-orders/9/payments": [],
      "POST /sales-orders/9/ship": () => {
        if (++attempt === 1) return { status: 409, body: { error: "Insufficient stock", detail: { item_id: 8, required: "2.0000", available: "0.5000" } } };
        status = "shipped";
        return { body: { ...SO, status } };
      } });
    renderAt("/sales/9", detail);
    await userEvent.click(await screen.findByRole("button", { name: "Ship order" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Not enough Widget in stock: 2 needed, 0.5 available.");
    await userEvent.click(screen.getByRole("button", { name: "Ship order" }));
    expect(await screen.findByText("Shipped, to invoice")).toBeInTheDocument();
    const keys = calls.filter((c) => c.url === "/sales-orders/9/ship").map((c) => c.headers["Idempotency-Key"]);
    expect(keys).toHaveLength(2); expect(keys[0]).toBe(keys[1]);
  });

  it("explains a refused payment in plain language", async () => {
    const calls = mockApi({ ...session(ME.accountant), ...master, "GET /sales-orders/9": { ...SO, status: "invoiced" }, "GET /sales-orders/9/payments": [],
      "POST /sales-orders/9/payments": () => ({ status: 409, body: { error: "Payment must be positive and not exceed the amount due", detail: { due: "1180.00" } } }) });
    renderAt("/sales/9", detail);
    const amount = await screen.findByLabelText("Payment received (₹)");
    await userEvent.clear(amount); await userEvent.type(amount, "2000");
    await userEvent.click(screen.getByRole("button", { name: "Record payment" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("no more than the amount due");
    expect(calls.find((c) => c.url === "/sales-orders/9/payments" && c.method === "POST")!.body).toEqual({ amount: "2000" });
  });

  it("offers each step only to whom may take it", async () => {
    mockApi({ ...session(ME.sales), ...master, "GET /sales-orders/9": { ...SO, status: "invoiced" }, "GET /sales-orders/9/payments": [] });
    const { unmount } = renderAt("/sales/9", detail);
    expect(await screen.findByText(/Accounts records the customer's payment/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Record payment" })).toBeNull();
    unmount();
    mockApi({ ...session(ME.accountant), ...master, "GET /sales-orders/9": { ...SO, status: "confirmed" }, "GET /sales-orders/9/payments": [] });
    renderAt("/sales/9", detail);
    expect(await screen.findByText("Confirmed, to ship")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Ship order" })).toBeNull();
  });

  it("shows a cancelled order with no step to take, for sales or anyone else", async () => {
    for (const me of [ME.sales, ME.accountant]) {
      mockApi({ ...session(me), ...master, "GET /sales-orders/9": { ...SO, status: "cancelled" }, "GET /sales-orders/9/payments": [] });
      const { unmount } = renderAt("/sales/9", detail);
      expect(await screen.findByText("Cancelled")).toBeInTheDocument();
      expect(screen.queryAllByRole("button")).toHaveLength(0);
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
