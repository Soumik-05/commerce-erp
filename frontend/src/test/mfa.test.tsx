import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import App from "../App";
import { token } from "../api";
import { mockApi } from "./helpers";

// 0.2.3: two-factor sign-in. After the password, a code from the authenticator app (or a backup code); an admin or
// approver who has not set it up does that first, then sees the backup codes once.
const ME = { id: 1, email: "ann@acme.com", role: "admin", company: "Acme", permissions: ["*"] };
const NO_SESSION = { status: 401, body: { detail: "Session ended; sign in again" } };
const granted = (access: string, extra = {}) => ({ access_token: access, token_type: "bearer", expires_in: 900, ...extra });
const SECRET = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP";
const URI = `otpauth://totp/Acme:ann@acme.com?secret=${SECRET}&issuer=Acme&algorithm=SHA1&digits=6&period=30`;
const CODES = Array.from({ length: 10 }, (_, i) => `abcd-efgh-jkmn-pq${i}r`);

afterEach(() => { token.clear(); window.location.hash = ""; });

async function password() {
  render(<App />);
  await userEvent.type(await screen.findByLabelText("Email"), "ann@acme.com");
  await userEvent.type(screen.getByLabelText("Password"), "supersecret1");
  await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
}

describe("signing in with two-factor on", () => {
  it("asks for a code after the password and signs in with it", async () => {
    const calls = mockApi({
      "POST /auth/refresh": () => NO_SESSION, "GET /me": ME, "GET /purchase-orders": [],
      "POST /auth/login": { mfa: "code", mfa_token: "T1", expires_in: 600 },
      "POST /auth/login/code": () => ({ body: granted("A1") }),
    });
    await password();
    expect(await screen.findByRole("heading", { name: "Enter your code" })).toBeInTheDocument();
    expect(token.get()).toBeNull();                                        // no session before the code
    expect(sessionStorage.length + localStorage.length).toBe(0);          // the mfa_token is kept in memory only
    await userEvent.type(screen.getByLabelText("Code"), " 123456 ");
    await userEvent.click(screen.getByRole("button", { name: "Verify" }));
    expect(await screen.findByText("Acme")).toBeInTheDocument();
    expect(token.get()).toBe("A1");
    expect(calls.find((c) => c.url === "/auth/login/code")!.body).toEqual({ mfa_token: "T1", code: "123456" });
  });

  it("takes a backup code in the same field", async () => {
    const calls = mockApi({
      "POST /auth/refresh": () => NO_SESSION, "GET /me": ME, "GET /purchase-orders": [],
      "POST /auth/login": { mfa: "code", mfa_token: "T1", expires_in: 600 },
      "POST /auth/login/code": () => ({ body: granted("A1") }),
    });
    await password();
    await userEvent.type(await screen.findByLabelText("Code"), "abcd-efgh-jkmn-pqrs");
    await userEvent.click(screen.getByRole("button", { name: "Verify" }));
    expect(await screen.findByText("Acme")).toBeInTheDocument();
    expect(calls.find((c) => c.url === "/auth/login/code")!.body).toEqual({ mfa_token: "T1", code: "abcd-efgh-jkmn-pqrs" });
  });

  it("says so when the code is wrong, stays on the code step and does not try to renew a session", async () => {
    const calls = mockApi({
      "POST /auth/refresh": () => NO_SESSION,
      "POST /auth/login": { mfa: "code", mfa_token: "T1", expires_in: 600 },
      "POST /auth/login/code": () => ({ status: 401, body: { detail: "Incorrect code" } }),
    });
    await password();
    await userEvent.type(await screen.findByLabelText("Code"), "000000");
    await userEvent.click(screen.getByRole("button", { name: "Verify" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("That code isn't right");
    expect(screen.getByRole("heading", { name: "Enter your code" })).toBeInTheDocument();
    expect(calls.filter((c) => c.url === "/auth/refresh")).toHaveLength(1);   // only the one on page load
    expect(calls.map((c) => c.url)).not.toContain("/me");
  });

  it("goes back to the password when the sign-in took too long", async () => {
    mockApi({
      "POST /auth/refresh": () => NO_SESSION,
      "POST /auth/login": { mfa: "code", mfa_token: "T1", expires_in: 600 },
      "POST /auth/login/code": () => ({ status: 401, body: { detail: "Sign-in expired; enter your password again" } }),
    });
    await password();
    await userEvent.type(await screen.findByLabelText("Code"), "123456");
    await userEvent.click(screen.getByRole("button", { name: "Verify" }));
    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("Signing in took too long");
    expect(screen.getByLabelText("Password")).toHaveValue("");
  });

  it("can start again as someone else", async () => {
    mockApi({ "POST /auth/refresh": () => NO_SESSION, "POST /auth/login": { mfa: "code", mfa_token: "T1", expires_in: 600 } });
    await password();
    await userEvent.click(await screen.findByRole("button", { name: "Sign in as someone else" }));
    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
  });
});

describe("an admin or approver without two-factor", () => {
  it("sets it up with the QR code or the key, confirms a code, and sees the backup codes once before the app", async () => {
    const calls = mockApi({
      "POST /auth/refresh": () => NO_SESSION, "GET /me": ME, "GET /purchase-orders": [],
      "POST /auth/login": { mfa: "enrol", mfa_token: "E1", expires_in: 600 },
      "POST /auth/login/enrol": { secret: SECRET, otpauth_uri: URI },
      "POST /auth/login/enrol/confirm": () => ({ body: granted("A9", { backup_codes: CODES }) }),
    });
    await password();
    expect(await screen.findByRole("heading", { name: "Set up two-factor authentication" })).toBeInTheDocument();
    const qr = screen.getByRole("img", { name: "QR code to scan with your authenticator app" });
    expect(qr.tagName.toLowerCase()).toBe("svg");
    expect(qr.querySelector("path")!.getAttribute("d")!.length).toBeGreaterThan(100);   // drawn here, from the URI
    expect(screen.getByLabelText("Setup key")).toHaveTextContent("JBSW Y3DP EHPK 3PXP JBSW Y3DP EHPK 3PXP");
    expect(screen.getByRole("link", { name: "open it in the app" })).toHaveAttribute("href", URI);
    expect(calls.find((c) => c.url === "/auth/login/enrol")!.body).toEqual({ mfa_token: "E1" });

    await userEvent.type(screen.getByLabelText("Code"), "654321");
    await userEvent.click(screen.getByRole("button", { name: "Turn on" }));
    expect(await screen.findByRole("heading", { name: "Save your backup codes" })).toBeInTheDocument();
    expect(calls.find((c) => c.url === "/auth/login/enrol/confirm")!.body).toEqual({ mfa_token: "E1", code: "654321" });
    const list = screen.getByRole("list", { name: "Backup codes" });
    expect(list.querySelectorAll("li")).toHaveLength(10);
    expect(list).toHaveTextContent(CODES[0]);
    expect(calls.map((c) => c.url)).not.toContain("/me");                  // the app waits for the codes to be saved
    const go = screen.getByRole("button", { name: "Continue" });
    expect(go).toBeDisabled();
    await userEvent.click(screen.getByLabelText("I have saved these codes"));
    await userEvent.click(go);
    expect(await screen.findByText("Acme")).toBeInTheDocument();
    expect(token.get()).toBe("A9");
    expect(screen.queryByText(CODES[0])).not.toBeInTheDocument();
  });

  it("starts over when the setup took too long", async () => {
    mockApi({
      "POST /auth/refresh": () => NO_SESSION,
      "POST /auth/login": { mfa: "enrol", mfa_token: "E1", expires_in: 600 },
      "POST /auth/login/enrol": { secret: SECRET, otpauth_uri: URI },
      "POST /auth/login/enrol/confirm": () => ({ status: 400, body: { detail: "Setup expired; start again" } }),
    });
    await password();
    await userEvent.type(await screen.findByLabelText("Code"), "654321");
    await userEvent.click(screen.getByRole("button", { name: "Turn on" }));
    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("Setting up took too long");
  });
});
