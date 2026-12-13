import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import App from "../App";
import { token } from "../api";
import { passwordProblem } from "../pages/ResetPassword";
import { mockApi } from "./helpers";

const SENT = { detail: "If that address belongs to an active account, a reset link is on its way" };
const ME = { id: 4, email: "ann@acme.com", role: "sales", company: "Acme", permissions: ["sales.read"] };
const openAt = (hash: string) => { window.location.hash = hash; return render(<App />); };
const typeNew = async (password: string, again = password) => {
  await userEvent.type(screen.getByLabelText("New password"), password);
  await userEvent.type(screen.getByLabelText("New password again"), again);
  await userEvent.click(screen.getByRole("button", { name: "Change password" }));
};

describe("forgot password", () => {
  it("is linked from the sign-in screen and gives the same answer for any address", async () => {
    const calls = mockApi({ "POST /auth/password-reset/request": () => ({ status: 202, body: SENT }) });
    openAt("#/");
    await userEvent.click(await screen.findByRole("link", { name: "Forgot password?" }));
    expect(screen.getByRole("heading", { name: "Forgot password" })).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Email"), " ann@acme.com ");
    await userEvent.click(screen.getByRole("button", { name: "Send reset link" }));
    expect(await screen.findByRole("status")).toHaveTextContent("If ann@acme.com belongs to an active account, we have sent it a link");
    const asked = calls.filter((c) => c.url.startsWith("/auth/password-reset/"));   // the page load also tried /auth/refresh
    expect(asked).toHaveLength(1);
    expect(asked[0]).toMatchObject({ method: "POST", url: "/auth/password-reset/request", body: { email: "ann@acme.com" } });
    await userEvent.click(screen.getByRole("link", { name: "Back to sign in" }));
    expect(screen.getByRole("heading", { name: "Sign in" })).toBeInTheDocument();
  });

  it.each([
    [429, "Too many reset requests; try again later", "Too many password reset attempts. Please wait an hour"],
    [503, "Password reset by email is not configured; ask an administrator", "not set up for this system. Please ask an administrator"],
  ])("explains a %i in plain words", async (status, detail, shown) => {
    mockApi({ "POST /auth/password-reset/request": () => ({ status, body: { detail } }) });
    openAt("#/forgot-password");
    await userEvent.type(await screen.findByLabelText("Email"), "ann@acme.com");
    await userEvent.click(screen.getByRole("button", { name: "Send reset link" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(shown);
    expect(screen.queryByRole("status")).toBeNull();
  });
});

describe("reset password from the emailed link", () => {
  it("sets the new password, ends the session on this device and leads back to sign in", async () => {
    const calls = mockApi({ "POST /auth/refresh": { access_token: "old-session" }, "GET /me": ME, "POST /auth/logout": () => ({ status: 204 }),
                            "POST /auth/password-reset/confirm": () => ({ body: { detail: "Password changed; sign in with the new password" } }) });
    openAt("#/reset-password?token=abc_DEF-123");
    await typeNew("brand-new-password-1");
    expect(await screen.findByRole("status")).toHaveTextContent("Your password has been changed");
    expect(calls.find((c) => c.url === "/auth/password-reset/confirm")).toMatchObject({
      method: "POST", body: { token: "abc_DEF-123", password: "brand-new-password-1" } });
    expect(token.get()).toBeNull();
    expect(calls.map((c) => c.url)).toContain("/auth/logout");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
  });

  it("stops a short or mistyped password before it can spend the link", async () => {
    const calls = mockApi({});
    openAt("#/reset-password?token=abc");
    await typeNew("short");
    expect(screen.getByRole("alert")).toHaveTextContent("Use at least 10 characters.");
    await userEvent.clear(screen.getByLabelText("New password")); await userEvent.clear(screen.getByLabelText("New password again"));
    await typeNew("brand-new-password-1", "brand-new-password-2");
    expect(screen.getByRole("alert")).toHaveTextContent("The two passwords are not the same.");
    expect(calls.filter((c) => c.url.startsWith("/auth/password-reset/"))).toHaveLength(0);
  });

  it("explains an expired or used link and offers a new one", async () => {
    mockApi({ "POST /auth/password-reset/confirm": () => ({ status: 400, body: { detail: "This reset link is invalid or has expired" } }) });
    openAt("#/reset-password?token=spent");
    await typeNew("brand-new-password-1");
    expect(await screen.findByRole("alert")).toHaveTextContent("This link has expired or was already used. Ask for a new one below.");
    await userEvent.click(screen.getByRole("link", { name: "Ask for a new link" }));
    expect(screen.getByRole("heading", { name: "Forgot password" })).toBeInTheDocument();
  });

  it("says so when the link has no token", async () => {
    mockApi({});
    openAt("#/reset-password");
    expect(screen.getByRole("alert")).toHaveTextContent("This link is incomplete");
    expect(screen.queryByLabelText("New password")).toBeNull();
  });
});

describe("password rules", () => {
  it("follows the server: at least 10 characters, at most 72 bytes, typed twice", () => {
    expect(passwordProblem("a".repeat(10), "a".repeat(10))).toBeNull();
    expect(passwordProblem("a".repeat(9), "a".repeat(9))).toMatch(/at least 10/);
    expect(passwordProblem("a".repeat(72), "a".repeat(72))).toBeNull();
    expect(passwordProblem("é".repeat(37), "é".repeat(37))).toMatch(/too long/);   // 74 bytes, 37 characters
    expect(passwordProblem("a".repeat(10), "b".repeat(10))).toMatch(/not the same/);
  });
});
