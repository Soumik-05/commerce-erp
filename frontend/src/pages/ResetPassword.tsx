import { useState, type FormEvent } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { api } from "../api";
import { useAuth } from "../auth";
import { ErrorBox, msg } from "../ui";

/** The server's own rules (10 characters, at most 72 bytes), checked first so a typo never spends the link. */
export function passwordProblem(password: string, again: string): string | null {
  if (password.length < 10) return "Use at least 10 characters.";
  if (new TextEncoder().encode(password).length > 72) return "That password is too long. Use at most 72 bytes (fewer characters if it has accents or symbols).";
  if (password !== again) return "The two passwords are not the same.";
  return null;
}

/** Opened from the reset email (#/reset-password?token=...), signed in or not. The token is in the URL fragment,
 *  which the browser never sends to the server. A reset ends every session, this one included. */
export default function ResetPassword() {
  const [params] = useSearchParams();
  const token = params.get("token") ?? "", invite = params.get("invite") === "1";   // from an invitation email
  const { signOut } = useAuth();
  const navigate = useNavigate();
  const [password, setPassword] = useState(""), [again, setAgain] = useState("");
  const [done, setDone] = useState(false), [busy, setBusy] = useState(false), [error, setError] = useState<string | null>(null);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const problem = passwordProblem(password, again);
    if (problem) { setError(problem); return; }
    setBusy(true); setError(null);
    try { await api.confirmPasswordReset(token, password); signOut(); setDone(true); }
    catch (err) { setError(msg(err)); } finally { setBusy(false); }
  };
  return (
    <main className="login">
      <h1>{invite ? "Choose your password" : "Choose a new password"}</h1>
      {!token ? (
        <div role="alert" className="error">This link is incomplete. Open it again from the email, or ask for a new one.</div>
      ) : done ? (
        <>
          <p role="status" className="success">{invite ? "Your password is set. Sign in with your email and this password."
            : "Your password has been changed, and every session with the old one has been signed out. Sign in with the new password."}</p>
          <button className="primary" onClick={() => navigate("/", { replace: true })}>Sign in</button>
        </>
      ) : (
        <form onSubmit={submit}>
          <label>New password<input type="password" autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} required /></label>
          <label>New password again<input type="password" autoComplete="new-password" value={again} onChange={(e) => setAgain(e.target.value)} required /></label>
          <ErrorBox error={error} />
          <button className="primary" disabled={busy}>{busy ? "Saving…" : invite ? "Set password" : "Change password"}</button>
        </form>
      )}
      {!done && (invite ? <p className="muted">If this link has expired, ask your administrator to send the invitation again.</p>
                        : <p><Link to="/forgot-password">Ask for a new link</Link></p>)}
    </main>
  );
}
