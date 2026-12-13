import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { token } from "../api";
import { AuthProvider } from "../auth";
import Login from "../pages/Login";
import { ReceiveForm } from "../pages/Receive";
import { ITEMS, mockApi, PO, WAREHOUSES } from "./helpers";

const receiveScreen = () => render(
  <MemoryRouter initialEntries={["/receive/7"]}><Routes>
    <Route path="/receive/:id" element={<ReceiveForm />} /><Route path="/receive" element={<p>list</p>} />
  </Routes></MemoryRouter>);
const base = { "GET /purchase-orders/7": PO, "GET /items": ITEMS, "GET /warehouses": WAREHOUSES };

describe("login", () => {
  it("shows a plain-language message for a wrong password and sends the form encoded", async () => {
    const calls = mockApi({ "POST /auth/login": () => ({ status: 401, body: { detail: "Incorrect email or password" } }) });
    render(<MemoryRouter><AuthProvider><Login /></AuthProvider></MemoryRouter>);   // the screen links to "forgot password"
    await userEvent.type(screen.getByLabelText("Email"), "a@b.com");
    await userEvent.type(screen.getByLabelText("Password"), "wrongpass");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Email or password is wrong");
    expect(String(calls.find((c) => c.url === "/auth/login")!.body)).toContain("username=a%40b.com");
    expect(token.get()).toBeNull();
  });
});

describe("stores goods receipt", () => {
  it("pre-fills what is still due and posts exactly that with an idempotency key", async () => {
    const calls = mockApi({ ...base, "POST /purchase-orders/7/receive": { ...PO, status: "received" } });
    receiveScreen();
    expect(await screen.findByText(/Still due 6/)).toBeInTheDocument();
    const inputs = screen.getAllByLabelText("Received now") as HTMLInputElement[];
    expect(inputs.map((i) => i.value)).toEqual(["6", "3"]);
    await userEvent.click(screen.getByRole("button", { name: "Confirm receipt" }));
    expect(await screen.findByRole("status")).toHaveTextContent("PO-00007 is fully received");
    const post = calls.find((c) => c.method === "POST")!;
    expect(post.body).toEqual({ warehouse_id: 3, lines: [{ line_id: 11, qty: "6" }, { line_id: 12, qty: "3" }] });
    expect(post.headers["Idempotency-Key"]).toBeTruthy();
  });

  it("blocks receiving more than is due, before calling the server", async () => {
    const calls = mockApi(base);
    receiveScreen();
    const [first] = (await screen.findAllByLabelText("Received now")) as HTMLInputElement[];
    await userEvent.clear(first); await userEvent.type(first, "7");
    expect(screen.getByText(/Enter a number up to 6/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Confirm receipt" })).toBeDisabled();
    expect(calls.some((c) => c.method === "POST")).toBe(false);
  });

  it("a retry after a network failure re-uses the same idempotency key (no double posting)", async () => {
    let attempt = 0;
    const calls = mockApi({ ...base, "POST /purchase-orders/7/receive": () => {
      if (++attempt === 1) throw new TypeError("network down");
      return { body: { ...PO, status: "partially_received" } };
    } });
    receiveScreen();
    await screen.findByText(/Still due 6/);
    await userEvent.click(screen.getByRole("button", { name: "Confirm receipt" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Can't reach the server");
    await userEvent.click(screen.getByRole("button", { name: "Confirm receipt" }));
    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("partly received"));
    const keys = calls.filter((c) => c.method === "POST").map((c) => c.headers["Idempotency-Key"]);
    expect(keys).toHaveLength(2); expect(keys[0]).toBe(keys[1]);
  });

  it("shows the backend's refusal in plain words", async () => {
    mockApi({ ...base, "POST /purchase-orders/7/receive": () => ({ status: 409, body: { error: "Receipt exceeds ordered quantity", detail: { line_id: 11 } } }) });
    receiveScreen();
    await screen.findByText(/Still due 6/);
    await userEvent.click(screen.getByRole("button", { name: "Confirm receipt" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("You can't receive more than was ordered");
  });
});
