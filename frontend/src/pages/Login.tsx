import { useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { api, type SignIn } from "../api";
import { useAuth } from "../auth";
import { ApiError } from "../errors";
import { QrCode } from "../QrCode";
import { ErrorBox, msg } from "../ui";

/** The steps of a sign-in. With two-factor on, the password is followed by a code; an admin or approver who has not
 *  set it up does that first (QR code, a code to confirm), then sees the backup codes once. The mfa_token of the
 *  steps after the password lives in this component's state only. */
type Step =
  | { kind: "password" }
  | { kind: "code"; ticket: string }
  | { kind: "enrol"; ticket: string; secret: string; uri: string }
  | { kind: "backup"; codes: string[] };

// These answers mean the sign-in must start again from the password.
const START_AGAIN = new Set(["Sign-in expired; enter your password again", "Setup expired; start again",
                             "Two-factor authentication is already on"]);
const startAgain = (err: unknown) =>
  err instanceof ApiError && START_AGAIN.has(String((err.raw as { detail?: unknown } | undefined)?.detail));
const grouped = (secret: string) => secret.match(/.{1,4}/g)?.join(" ") ?? secret;

export default function Login() {
  const { signIn, finishSignIn } = useAuth();
  const [step, setStep] = useState<Step>({ kind: "password" });
  const [email, setEmail] = useState(""), [password, setPassword] = useState(""), [code, setCode] = useState("");
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState<string | null>(null), [busy, setBusy] = useState(false);

  const restart = (message: string | null) => {
    setStep({ kind: "password" }); setPassword(""); setCode(""); setSaved(false); setError(message);
  };
  const run = async (e: FormEvent | null, action: () => Promise<void>) => {
    e?.preventDefault(); setBusy(true); setError(null);
    try { await action(); }
    catch (err) { if (startAgain(err)) restart(msg(err)); else setError(msg(err)); }
    finally { setBusy(false); }
  };
  const next = async (r: SignIn) => {
    setCode("");
    if (r.kind === "code") setStep({ kind: "code", ticket: r.ticket });
    else if (r.kind === "enrol") {
      const s = await api.enrolStart(r.ticket);
      setStep({ kind: "enrol", ticket: r.ticket, secret: s.secret, uri: s.otpauth_uri });
    }
  };
  const codeField = (
    <label>Code<input autoComplete="one-time-code" inputMode="text" maxLength={40} autoFocus value={code}
      onChange={(e) => setCode(e.target.value)} required /></label>
  );
  const another = <p><button type="button" className="link" onClick={() => restart(null)}>Sign in as someone else</button></p>;

  if (step.kind === "code") return (
    <main className="login">
      <h1>Enter your code</h1>
      <p>Open your authenticator app and enter the 6-digit code it shows for this account. Lost your phone? Enter one of
        your backup codes instead.</p>
      <form onSubmit={(e) => run(e, async () => {
        const r = await api.loginCode(step.ticket, code.trim());
        if (r.kind === "done") await finishSignIn();
      })}>
        {codeField}
        <ErrorBox error={error} />
        <button className="primary" disabled={busy}>{busy ? "Checking…" : "Verify"}</button>
      </form>
      {another}
    </main>
  );

  if (step.kind === "enrol") return (
    <main className="login">
      <h1>Set up two-factor authentication</h1>
      <p>Your role needs a code from an authenticator app (such as Google Authenticator or Microsoft Authenticator) every
        time you sign in. Scan this QR code with the app:</p>
      <QrCode text={step.uri} label="QR code to scan with your authenticator app" />
      <p>Or type this key into the app: <code aria-label="Setup key">{grouped(step.secret)}</code>.
        On a phone with the app, <a href={step.uri}>open it in the app</a>.</p>
      <form onSubmit={(e) => run(e, async () => {
        const r = await api.enrolConfirm(step.ticket, code.trim());
        if (r.kind === "done") { setCode(""); setStep({ kind: "backup", codes: r.backupCodes ?? [] }); }
      })}>
        <p>Then enter the 6-digit code the app shows, to check it works.</p>
        {codeField}
        <ErrorBox error={error} />
        <button className="primary" disabled={busy}>{busy ? "Checking…" : "Turn on"}</button>
      </form>
      {another}
    </main>
  );

  if (step.kind === "backup") return (
    <main className="login">
      <h1>Save your backup codes</h1>
      <p>If you lose your phone, sign in with one of these codes instead of a code from the app. Each works once. Keep
        them somewhere safe: they are not shown again.</p>
      <ol aria-label="Backup codes" className="backup-codes">{step.codes.map((c) => <li key={c}><code>{c}</code></li>)}</ol>
      <label className="check"><input type="checkbox" checked={saved} onChange={(e) => setSaved(e.target.checked)} />
        I have saved these codes</label>
      <ErrorBox error={error} />
      <button className="primary" disabled={!saved || busy} onClick={() => run(null, finishSignIn)}>Continue</button>
    </main>
  );

  return (
    <main className="login">
      <h1>Sign in</h1>
      <form onSubmit={(e) => run(e, async () => next(await signIn(email, password)))}>
        <label>Email<input type="email" autoComplete="username" value={email} onChange={(e) => setEmail(e.target.value)} required /></label>
        <label>Password<input type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required /></label>
        <ErrorBox error={error} />
        <button className="primary" disabled={busy}>{busy ? "Signing in…" : "Sign in"}</button>
      </form>
      <p><Link to="/forgot-password">Forgot password?</Link></p>
    </main>
  );
}
