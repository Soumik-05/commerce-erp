import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { vi } from "vitest";
import App from "../App";
import { api, newIdempotencyKey, setUnauthorizedHandler, token } from "../api";
import { mockApi } from "./helpers";

// 0.2.2 (R14): the access token is kept in memory only; the refresh token is an httpOnly cookie the browser sends
// to /auth/refresh, so no script in the page can read either from storage.
const ME = { id: 1, email: "ann@acme.com", role: "admin", company: "Acme", permissions: ["*"] };
const granted = (access: string) => ({ body: { access_token: access, token_type: "bearer", expires_in: 900 } });
const SESSION_ENDED = { status: 401, body: { detail: "Session ended; sign in again" } };
const EXPIRED = { status: 401, body: { detail: "Invalid or expired token" } };
const bearer = (init: RequestInit) => (init.headers as Record<string, string>).Authorization;

afterEach(() => { token.clear(); window.location.hash = ""; });

describe("signed-in session", () => {
  it("keeps the tokens out of storage: sign in leaves sessionStorage and localStorage empty", async () => {
    const calls = mockApi({ "POST /auth/refresh": () => SESSION_ENDED, "POST /auth/login": granted("A1").body, "GET /me": ME,
                            "GET /purchase-orders": [] });
    render(<App />);
    await userEvent.type(await screen.findByLabelText("Email"), "ann@acme.com");
    await userEvent.type(screen.getByLabelText("Password"), "supersecret1");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByText("Acme")).toBeInTheDocument();
    expect(token.get()).toBe("A1");
    expect(sessionStorage.length).toBe(0);
    expect(localStorage.length).toBe(0);
    expect(calls.find((c) => c.url === "/me")!.headers.Authorization).toBe("Bearer A1");
  });

  it("comes back after a page reload through the refresh cookie", async () => {
    const calls = mockApi({ "POST /auth/refresh": () => granted("A2"), "GET /me": ME, "GET /purchase-orders": [] });
    render(<App />);
    expect(await screen.findByText("Acme")).toBeInTheDocument();
    const refresh = calls.find((c) => c.url === "/auth/refresh")!;
    expect(refresh.method).toBe("POST");
    expect(refresh.headers["X-Requested-With"]).toBe("XMLHttpRequest");     // the server refuses it otherwise
    expect(calls.find((c) => c.url === "/me")!.headers.Authorization).toBe("Bearer A2");
  });

  it("shows the sign-in screen when there is no session to bring back", async () => {
    mockApi({ "POST /auth/refresh": () => SESSION_ENDED });
    render(<App />);
    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
  });

  it("drops a token an earlier version left in sessionStorage", async () => {
    sessionStorage.setItem("erp_token", "left-over");
    vi.resetModules();
    const fresh = await import("../api");
    expect(sessionStorage.getItem("erp_token")).toBeNull();
    expect(fresh.token.get()).toBeNull();
  });

  it("sign out ends the session on the server and returns to sign in", async () => {
    const calls = mockApi({ "POST /auth/refresh": () => granted("A3"), "GET /me": ME, "GET /purchase-orders": [],
                            "POST /auth/logout": () => ({ status: 204 }) });
    render(<App />);
    await userEvent.click(await screen.findByRole("button", { name: "Sign out" }));
    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
    await waitFor(() => expect(calls.map((c) => c.url)).toContain("/auth/logout"));
    expect(calls.find((c) => c.url === "/auth/logout")!.headers["X-Requested-With"]).toBe("XMLHttpRequest");
    expect(token.get()).toBeNull();
  });
});

describe("an expired access token", () => {
  it("is renewed once and the post is sent again with the same idempotency key", async () => {
    token.set("old");
    const calls = mockApi({
      "POST /purchase-orders/7/receive": (init: RequestInit) => (bearer(init) === "Bearer old" ? EXPIRED : { body: { id: 7, status: "received" } }),
      "POST /auth/refresh": () => granted("new"),
    });
    const key = newIdempotencyKey();
    await expect(api.receivePO(7, 3, [{ line_id: 11, qty: "6" }], key)).resolves.toMatchObject({ status: "received" });
    expect(calls.map((c) => `${c.method} ${c.url} ${c.headers.Authorization ?? ""}`)).toEqual([
      "POST /purchase-orders/7/receive Bearer old", "POST /auth/refresh ", "POST /purchase-orders/7/receive Bearer new"]);
    const posts = calls.filter((c) => c.url === "/purchase-orders/7/receive");
    expect(posts.map((c) => c.headers["Idempotency-Key"])).toEqual([key, key]);
    expect(posts[1].body).toEqual(posts[0].body);
    expect(posts[1].body).toEqual({ warehouse_id: 3, lines: [{ line_id: 11, qty: "6" }] });   // qty stays a string
  });

  it("is renewed once for several calls that fail at the same time", async () => {
    token.set("old");
    const ok = (body: unknown) => (init: RequestInit) => (bearer(init) === "Bearer old" ? EXPIRED : { body });
    const calls = mockApi({ "GET /items": ok([]), "GET /warehouses": ok([]), "GET /purchase-orders": ok([]),
                            "POST /auth/refresh": () => granted("new") });
    await Promise.all([api.items(), api.warehouses(), api.listPOs()]);
    expect(calls.filter((c) => c.url === "/auth/refresh")).toHaveLength(1);
    expect(token.get()).toBe("new");
  });

  it("signs out when the session has ended, and says so plainly", async () => {
    token.set("old");
    const ended = vi.fn();
    setUnauthorizedHandler(ended);
    const calls = mockApi({ "GET /items": () => EXPIRED, "POST /auth/refresh": () => SESSION_ENDED });
    await expect(api.items()).rejects.toMatchObject({ status: 401, message: "Your session has ended. Please sign in again." });
    expect(ended).toHaveBeenCalledTimes(1);
    expect(token.get()).toBeNull();
    expect(calls.filter((c) => c.url === "/items")).toHaveLength(1);     // not sent again without a token
  });

  it("keeps the user signed in when the server cannot be reached to renew it", async () => {
    token.set("old");
    const ended = vi.fn();
    setUnauthorizedHandler(ended);
    mockApi({ "GET /items": () => EXPIRED, "POST /auth/refresh": () => ({ status: 502, body: null }) });
    await expect(api.items()).rejects.toMatchObject({ status: 502 });
    expect(ended).not.toHaveBeenCalled();
    expect(token.get()).toBe("old");
  });

  it("does not try to renew after a wrong password", async () => {
    const calls = mockApi({ "POST /auth/login": () => ({ status: 401, body: { detail: "Incorrect email or password" } }) });
    await expect(api.login("a@b.com", "nope")).rejects.toMatchObject({ status: 401 });
    expect(calls.map((c) => c.url)).toEqual(["/auth/login"]);
  });
});
