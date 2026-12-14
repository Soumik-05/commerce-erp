import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import App from "../App";
import { token } from "../api";
import Home from "../pages/Home";
import Security from "../pages/Security";
import Users from "../pages/Users";
import { ME, mockApi, renderAt, session } from "./helpers";

const USERS = [
  { id: 1, email: "admin@x.com", role: "admin", active: true, mfa: true, invite_pending: false, invited_at: null },
  { id: 3, email: "approver@x.com", role: "approver", active: true, mfa: true, invite_pending: false, invited_at: null },
  { id: 7, email: "cat@x.com", role: "warehouse", active: true, mfa: false, invite_pending: true, invited_at: "2026-12-13T10:00:00Z" },
  { id: 8, email: "old@x.com", role: "accountant", active: false, mfa: false, invite_pending: false, invited_at: null },
  { id: 4, email: "sales@x.com", role: "sales", active: true, mfa: false, invite_pending: false, invited_at: null },
];
const row = (email: string) => screen.getByRole("row", { name: new RegExp(email) });
const admin = (routes: object = {}) => {
  const calls = mockApi({ ...session(ME.admin), "GET /users": USERS, ...routes });
  renderAt("/users", { "/users": <Users /> });
  return calls;
};
const gets = (calls: { method: string; url: string }[], url: string) => calls.filter((c) => c.method === "GET" && c.url === url).length;

afterEach(() => { token.clear(); window.location.hash = ""; });

describe("user admin", () => {
  it("lists the company's users, with what can be done to each, and nothing on one's own row", async () => {
    admin();
    await screen.findByRole("table", { name: "Users" });
    expect(within(row("admin@x.com")).getByText("(you)")).toBeInTheDocument();
    expect(within(row("admin@x.com")).queryAllByRole("button")).toHaveLength(0);
    expect(within(row("cat@x.com")).getByText("Invitation pending")).toBeInTheDocument();
    expect(within(row("old@x.com")).getByText("Deactivated")).toBeInTheDocument();
    expect(within(row("old@x.com")).queryAllByRole("button")).toHaveLength(0);
    expect(within(row("sales@x.com")).getByText("Sales")).toBeInTheDocument();
    expect(within(row("sales@x.com")).getByText("Off")).toBeInTheDocument();
    const names = (email: string) => within(row(email)).getAllByRole("button").map((b) => b.textContent);
    expect(names("sales@x.com")).toEqual(["Change role…", "Deactivate…"]);
    expect(names("approver@x.com")).toEqual(["Change role…", "Deactivate…", "Reset two-factor…"]);
    expect(names("cat@x.com")).toEqual(["Change role…", "Deactivate…", "Send invitation again"]);
  });

  it("invites by email with a role, and the list shows them", async () => {
    const calls = admin({ "POST /users/invite": () => ({ status: 201, body: { id: 9, email: "new@x.com", role: "warehouse", active: true,
      mfa: false, invite_pending: true, invited_at: "2026-12-14T10:00:00Z", email_sent: true } }) });
    await userEvent.type(await screen.findByLabelText("Email"), " New@x.com ");
    await userEvent.selectOptions(screen.getByLabelText("Role"), "Stores");
    await userEvent.click(screen.getByRole("button", { name: "Send invitation" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Invitation sent to new@x.com. The link works once, for 72 hours.");
    expect(calls.find((c) => c.url === "/users/invite")!.body).toEqual({ email: "new@x.com", role: "warehouse" });
    expect(gets(calls, "/users")).toBe(2);
    expect(screen.getByLabelText("Email")).toHaveValue("");
  });

  it("says plainly when the email could not be sent, when email is off and when the address is taken", async () => {
    let n = 0;
    admin({ "POST /users/invite": () => [
      { status: 201, body: { id: 9, email: "new@x.com", role: "sales", active: true, mfa: false, invite_pending: true, invited_at: null, email_sent: false } },
      { status: 503, body: { detail: "Email is not set up, so invitations cannot be sent; add the user with a password instead" } },
      { status: 409, body: { error: "Email already registered", detail: null } }][n++] });
    const send = async (email: string) => {
      await userEvent.clear(screen.getByLabelText("Email")); await userEvent.type(screen.getByLabelText("Email"), email);
      await userEvent.click(screen.getByRole("button", { name: "Send invitation" }));
    };
    await screen.findByLabelText("Email");
    await send("new@x.com");
    expect(await screen.findByRole("alert")).toHaveTextContent("new@x.com was added, but the email could not be sent. Send the invitation again from the list.");
    await send("other@x.com");
    expect(await screen.findByText(/Email isn't set up on this system, so invitations can't be sent/)).toBeInTheDocument();
    await send("sales@x.com");
    expect(await screen.findByText("This email address already has an account.")).toBeInTheDocument();
  });

  it("changes a role after saying it signs them out", async () => {
    let changed = false;
    const calls = admin({ "GET /users": () => ({ body: changed ? USERS.map((u) => (u.id === 4 ? { ...u, role: "accountant" } : u)) : USERS }),
      "PATCH /users/4": () => { changed = true; return { body: { id: 4, email: "sales@x.com", role: "accountant", active: true } }; } });
    await screen.findByRole("table", { name: "Users" });
    await userEvent.click(within(row("sales@x.com")).getByRole("button", { name: "Change role…" }));
    expect(screen.getByText(/sales@x.com is signed out on every device/)).toBeInTheDocument();
    await userEvent.selectOptions(screen.getByLabelText("New role for sales@x.com"), "Accounts");
    await userEvent.click(screen.getByRole("button", { name: "Change role" }));
    expect(await within(row("sales@x.com")).findByText("Accounts")).toBeInTheDocument();
    expect(calls.find((c) => c.method === "PATCH")!.body).toEqual({ role: "accountant" });
  });

  it("explains that the company must keep an active administrator", async () => {
    admin({ "PATCH /users/3": () => ({ status: 409, body: { error: "A company needs at least one active admin", detail: null } }) });
    await screen.findByRole("table", { name: "Users" });
    await userEvent.click(within(row("approver@x.com")).getByRole("button", { name: "Change role…" }));
    await userEvent.selectOptions(screen.getByLabelText("New role for approver@x.com"), "Sales");
    await userEvent.click(screen.getByRole("button", { name: "Change role" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The company must keep at least one active administrator. Make someone else an administrator first.");
  });

  it("deactivates, resets two-factor and sends an invitation again, each after a confirmation", async () => {
    const calls = admin({ "POST /users/4/deactivate": { id: 4, active: false }, "POST /users/3/mfa/reset": { id: 3, mfa: false },
                          "POST /users/7/resend-invite": { id: 7, email_sent: true } });
    await screen.findByRole("table", { name: "Users" });
    await userEvent.click(within(row("sales@x.com")).getByRole("button", { name: "Deactivate…" }));
    await userEvent.click(screen.getByRole("button", { name: "Deactivate sales@x.com" }));
    await userEvent.click(await within(row("approver@x.com")).findByRole("button", { name: "Reset two-factor…" }));
    expect(screen.getByText(/approver@x.com sets it up again at their next sign-in/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Reset two-factor for approver@x.com" }));
    await userEvent.click(await within(row("cat@x.com")).findByRole("button", { name: "Send invitation again" }));
    expect(await screen.findByText("Invitation sent again to cat@x.com. The earlier link no longer works.")).toBeInTheDocument();
    expect(calls.filter((c) => c.method === "POST" && c.url.startsWith("/users/")).map((c) => c.url)).toEqual(
      ["/users/4/deactivate", "/users/3/mfa/reset", "/users/7/resend-invite"]);
    expect(gets(calls, "/users")).toBe(4);
  });

  it("is on the home page for admins only", async () => {
    mockApi({ ...session(ME.admin), "GET /purchase-orders": [], "GET /supplier-bills": [] });
    const { unmount } = renderAt("/", { "/": <Home /> });
    expect(await screen.findByRole("link", { name: /Users/ })).toHaveAttribute("href", "/users");
    unmount();
    mockApi({ ...session(ME.accountant), "GET /purchase-orders": [] });
    renderAt("/", { "/": <Home /> });
    expect(await screen.findByText("Reports")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /Users/ })).toBeNull();
  });
});

describe("security page", () => {
  const SECRET = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP";
  const CODES = Array.from({ length: 10 }, (_, i) => `abcd-efgh-jkmn-pq${i}r`);
  const at = (me: object, routes: object) => { const calls = mockApi({ ...session(me), ...routes }); renderAt("/security", { "/security": <Security /> }); return calls; };

  it("shows two-factor on, and that the role requires it", async () => {
    at(ME.approver, { "GET /auth/mfa": { enabled: true, required: true, backup_codes_left: 8 } });
    expect(await screen.findByText("Two-factor authentication is on.")).toBeInTheDocument();
    expect(screen.getByText("8 backup codes left.")).toBeInTheDocument();
    expect(screen.getByText("Your role requires it, so it can't be turned off.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Turn off" })).toBeNull();
  });

  it("sets it up: a QR code, a code from the app, then the backup codes once", async () => {
    let on = false;
    const calls = at(ME.sales, { "GET /auth/mfa": () => ({ body: { enabled: on, required: false, backup_codes_left: on ? 10 : 0 } }),
      "POST /auth/mfa/setup": { secret: SECRET, otpauth_uri: `otpauth://totp/Acme:sales@x.com?secret=${SECRET}&issuer=Acme` },
      "POST /auth/mfa/confirm": () => { on = true; return { body: { backup_codes: CODES } }; } });
    await userEvent.click(await screen.findByRole("button", { name: "Set up two-factor" }));
    expect(await screen.findByRole("img", { name: "QR code to scan with your authenticator app" })).toBeInTheDocument();
    expect(screen.getByLabelText("Setup key")).toHaveTextContent("JBSW Y3DP");
    await userEvent.type(screen.getByLabelText("Code"), " 123456 ");
    await userEvent.click(screen.getByRole("button", { name: "Turn on" }));
    expect(within(await screen.findByRole("list", { name: "Backup codes" })).getAllByRole("listitem")).toHaveLength(10);
    expect(calls.find((c) => c.url === "/auth/mfa/confirm")!.body).toEqual({ code: "123456" });
    expect(screen.getByRole("button", { name: "Done" })).toBeDisabled();
    await userEvent.click(screen.getByLabelText("I have saved these codes"));
    await userEvent.click(screen.getByRole("button", { name: "Done" }));
    expect(await screen.findByText("Two-factor authentication is on.")).toBeInTheDocument();
    expect(screen.queryByText(CODES[0])).toBeNull();                                  // shown once
  });

  it("says plainly when a code is wrong, without signing out or sending it twice", async () => {
    const calls = at(ME.sales, { "GET /auth/mfa": { enabled: false, required: false, backup_codes_left: 0 },
      "POST /auth/mfa/setup": { secret: SECRET, otpauth_uri: `otpauth://totp/Acme:sales@x.com?secret=${SECRET}` },
      "POST /auth/mfa/confirm": () => ({ status: 401, body: { detail: "Incorrect code" } }) });
    await userEvent.click(await screen.findByRole("button", { name: "Set up two-factor" }));
    await userEvent.type(await screen.findByLabelText("Code"), "000000");
    await userEvent.click(screen.getByRole("button", { name: "Turn on" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("That code isn't right.");
    expect(calls.filter((c) => c.url === "/auth/mfa/confirm")).toHaveLength(1);
    expect(calls.filter((c) => c.url === "/auth/refresh")).toHaveLength(1);           // the page load's only
    expect(token.get()).toBe("t");                                                    // still signed in
  });

  it("turns it off with a code, for a role that does not require it", async () => {
    let on = true;
    const calls = at(ME.sales, { "GET /auth/mfa": () => ({ body: { enabled: on, required: false, backup_codes_left: 9 } }),
      "POST /auth/mfa/disable": () => { on = false; return { status: 204 }; } });
    await userEvent.type(await screen.findByLabelText("Code from your app, or a backup code"), "123456");
    await userEvent.click(screen.getByRole("button", { name: "Turn off" }));
    expect(await screen.findByRole("button", { name: "Set up two-factor" })).toBeInTheDocument();
    expect(calls.find((c) => c.url === "/auth/mfa/disable")!.body).toEqual({ code: "123456" });
  });

  it("signs out on every device, then shows the sign-in screen", async () => {
    const calls = mockApi({ "POST /auth/refresh": { access_token: "t", token_type: "bearer", expires_in: 900 }, "GET /me": ME.sales,
      "GET /auth/mfa": { enabled: false, required: false, backup_codes_left: 0 },
      "POST /auth/logout-all": () => ({ status: 204 }), "POST /auth/logout": () => ({ status: 204 }) });
    window.location.hash = "#/security";
    render(<App />);
    expect(await screen.findByRole("link", { name: "Security" })).toHaveAttribute("href", "#/security");
    await userEvent.click(await screen.findByRole("button", { name: "Sign out on every device…" }));
    await userEvent.click(screen.getByRole("button", { name: "Yes, sign out everywhere" }));
    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
    expect(calls.map((c) => c.url)).toContain("/auth/logout-all");
    expect(token.get()).toBeNull();
  });
});

describe("choosing a password from an invitation", () => {
  it("uses the invitation's wording, then leads to sign in", async () => {
    const calls = mockApi({ "POST /auth/refresh": () => ({ status: 401, body: { detail: "Session ended; sign in again" } }),
      "POST /auth/logout": () => ({ status: 204 }),
      "POST /auth/password-reset/confirm": { detail: "Password changed; sign in with the new password" } });
    window.location.hash = "#/reset-password?token=abc_DEF-123&invite=1";
    render(<App />);
    expect(await screen.findByRole("heading", { name: "Choose your password" })).toBeInTheDocument();
    expect(screen.getByText(/If this link has expired, ask your administrator to send the invitation again/)).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Ask for a new link" })).toBeNull();
    await userEvent.type(screen.getByLabelText("New password"), "brand-new-password-1");
    await userEvent.type(screen.getByLabelText("New password again"), "brand-new-password-1");
    await userEvent.click(screen.getByRole("button", { name: "Set password" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Your password is set. Sign in with your email and this password.");
    expect(calls.find((c) => c.url === "/auth/password-reset/confirm")!.body).toEqual({ token: "abc_DEF-123", password: "brand-new-password-1" });
  });
});
