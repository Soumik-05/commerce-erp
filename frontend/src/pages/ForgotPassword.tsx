import { useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";
import { ErrorBox, msg } from "../ui";

/** Asks for a reset link. The answer is the same whether or not the address has an account. */
export default function ForgotPassword() {
  const [email, setEmail] = useState(""), [sentTo, setSentTo] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null), [busy, setBusy] = useState(false);
  const submit = async (e: FormEvent) => {
    e.preventDefault(); setBusy(true); setError(null);
    try { await api.requestPasswordReset(email.trim()); setSentTo(email.trim()); } catch (err) { setError(msg(err)); } finally { setBusy(false); }
  };
  return (
    <main className="login">
      <h1>Forgot password</h1>
      {sentTo ? (
        <p role="status" className="success">
          If {sentTo} belongs to an active account, we have sent it a link to choose a new password. The link works
          once, within 30 minutes. If nothing arrives, check the spam folder.
        </p>
      ) : (
        <form onSubmit={submit}>
          <p>Enter the email you sign in with, and we will send you a link to choose a new password.</p>
          <label>Email<input type="email" autoComplete="username" value={email} onChange={(e) => setEmail(e.target.value)} required /></label>
          <ErrorBox error={error} />
          <button className="primary" disabled={busy}>{busy ? "Sending…" : "Send reset link"}</button>
        </form>
      )}
      <p><Link to="/">Back to sign in</Link></p>
    </main>
  );
}
