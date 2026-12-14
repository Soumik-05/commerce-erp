import { useState } from "react";
import { api } from "../api";
import { useAuth } from "../auth";
import { QrCode } from "../QrCode";
import { ErrorBox, Page, grouped, useAction, useLoad } from "../ui";

type Step = { kind: "status" } | { kind: "setup"; secret: string; uri: string } | { kind: "codes"; codes: string[] };

/** Everyone's own security: two-factor authentication (set up with a QR code, then the backup codes shown once; off
 *  only for roles that do not require it), and signing out on every device. */
export default function Security() {
  const { signOut } = useAuth();
  const status = useLoad(api.mfaStatus, []);
  const act = useAction();
  const [step, setStep] = useState<Step>({ kind: "status" });
  const [code, setCode] = useState(""), [saved, setSaved] = useState(false), [leaving, setLeaving] = useState(false);
  const s = status.data;
  const codeField = (label: string) => (
    <label>{label}<input autoComplete="one-time-code" maxLength={40} value={code} onChange={(e) => setCode(e.target.value)} required /></label>
  );

  return (
    <Page title="Security" back="/">
      <h2>Two-factor authentication</h2>
      <ErrorBox error={act.error ?? status.error} />
      {step.kind === "setup" ? (
        <>
          <p>Scan this QR code with an authenticator app (such as Google Authenticator or Microsoft Authenticator):</p>
          <QrCode text={step.uri} label="QR code to scan with your authenticator app" />
          <p>Or type this key into the app: <code aria-label="Setup key">{grouped(step.secret)}</code>.
            On a phone with the app, <a href={step.uri}>open it in the app</a>.</p>
          <form onSubmit={async (e) => {
            e.preventDefault();
            const r = await act.run(() => api.mfaConfirm(code.trim()), "mfa-confirm");
            if (r) { setCode(""); setSaved(false); setStep({ kind: "codes", codes: r.backup_codes }); }
          }}>
            <p>Then enter the 6-digit code the app shows, to check it works.</p>
            {codeField("Code")}
            <button className="primary" disabled={act.busy}>Turn on</button>
            <button type="button" onClick={() => { setCode(""); setStep({ kind: "status" }); }}>Never mind</button>
          </form>
        </>
      ) : step.kind === "codes" ? (
        <>
          <p>If you lose your phone, sign in with one of these codes instead of a code from the app. Each works once. Keep
            them somewhere safe: they are not shown again.</p>
          <ol aria-label="Backup codes" className="backup-codes">{step.codes.map((c) => <li key={c}><code>{c}</code></li>)}</ol>
          <label className="check"><input type="checkbox" checked={saved} onChange={(e) => setSaved(e.target.checked)} />
            I have saved these codes</label>
          <button className="primary" disabled={!saved} onClick={() => { setStep({ kind: "status" }); status.reload(); }}>Done</button>
        </>
      ) : s?.enabled ? (
        <>
          <p className="success" role="status">Two-factor authentication is on.</p>
          <p>{s.backup_codes_left === 1 ? "1 backup code left." : `${s.backup_codes_left} backup codes left.`}</p>
          {s.required ? <p className="muted">Your role requires it, so it can't be turned off.</p> : (
            <form className="inline" onSubmit={async (e) => {
              e.preventDefault();
              if ((await act.run(() => api.mfaDisable(code.trim()), "mfa-disable")) !== undefined) { setCode(""); status.reload(); }
            }}>
              {codeField("Code from your app, or a backup code")}
              <button className="danger" disabled={act.busy}>Turn off</button>
            </form>
          )}
        </>
      ) : s ? (
        <>
          <p>Two-factor authentication is off. With it on, signing in also needs a code from an app on your phone, so a
            stolen password is not enough.</p>
          <button className="primary" disabled={act.busy} onClick={async () => {
            const r = await act.run(() => api.mfaSetup(), "mfa-setup");
            if (r) { setCode(""); setStep({ kind: "setup", secret: r.secret, uri: r.otpauth_uri }); }
          }}>Set up two-factor</button>
        </>
      ) : status.loading && <p>Loading…</p>}

      <h2>Sessions</h2>
      <p>Signed in somewhere you no longer use, or lost a device? End every session, this one included.</p>
      {leaving ? (
        <div className="inline">
          <button className="danger" disabled={act.busy} onClick={async () => {
            if ((await act.run(() => api.logoutAll(), "logout-all")) !== undefined) signOut();
          }}>Yes, sign out everywhere</button>
          <button onClick={() => setLeaving(false)}>Never mind</button>
        </div>
      ) : <button onClick={() => setLeaving(true)}>Sign out on every device…</button>}
    </Page>
  );
}
