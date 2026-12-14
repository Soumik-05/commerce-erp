import { useState } from "react";
import { api } from "../api";
import { useAuth } from "../auth";
import type { UserRow } from "../types";
import { ErrorBox, MFA_REQUIRED_ROLES, Page, ROLE_LABEL, ROLES, useAction, useLoad } from "../ui";

type Open = { user: UserRow; kind: "role" | "deactivate" | "mfa" };

/** The company's users, for admins: invite by email, change a role, deactivate, reset two-factor. Nothing on one's own
 *  row: nobody changes their own role or deactivates themselves (the server refuses too). */
export default function Users() {
  const { me } = useAuth();
  const list = useLoad(api.users, []);
  const act = useAction();
  const [email, setEmail] = useState(""), [role, setRole] = useState("sales"), [newRole, setNewRole] = useState("");
  const [open, setOpen] = useState<Open | null>(null);
  const [notice, setNotice] = useState<{ ok: boolean; text: string } | null>(null);
  const done = (text: string, ok = true) => { setNotice({ ok, text }); setOpen(null); list.reload(); };
  const start = (o: Open | null) => { setNotice(null); act.setError(null); setOpen(o); if (o) setNewRole(o.user.role); };
  const resend = async (u: UserRow) => {
    start(null);
    const r = await act.run((k) => api.resendInvite(u.id, k), `resend-${u.id}`);
    if (r) done(r.email_sent ? `Invitation sent again to ${u.email}. The earlier link no longer works.`
                             : `The email to ${u.email} could not be sent. Try again in a moment.`, r.email_sent);
  };
  const target = open?.user;

  return (
    <Page title="Users">
      <form className="inline" onSubmit={async (e) => {
        e.preventDefault();
        start(null);
        const address = email.trim().toLowerCase();
        const r = await act.run((k) => api.inviteUser(address, role, k), `invite-${address}-${role}`);
        if (!r) return;
        setEmail("");
        done(r.email_sent ? `Invitation sent to ${r.email}. The link works once, for 72 hours.`
                          : `${r.email} was added, but the email could not be sent. Send the invitation again from the list.`, r.email_sent);
      }}>
        <h2>Invite someone</h2>
        <label>Email<input type="email" value={email} onChange={(e) => setEmail(e.target.value)} maxLength={200} required /></label>
        <label>Role
          <select value={role} onChange={(e) => setRole(e.target.value)}>
            {ROLES.map((r) => <option key={r} value={r}>{ROLE_LABEL[r]}</option>)}
          </select>
        </label>
        <p className="muted">They get an email with a link to choose their password. It works once, for 72 hours.</p>
        <button className="primary" disabled={act.busy}>Send invitation</button>
      </form>

      {notice && (notice.ok ? <p role="status" className="success">{notice.text}</p> : <div role="alert" className="error">{notice.text}</div>)}
      <ErrorBox error={act.error ?? list.error} />

      {target && open.kind === "role" && (
        <form className="inline" onSubmit={async (e) => {
          e.preventDefault();
          if (await act.run((k) => api.changeRole(target.id, newRole, k), `role-${target.id}-${newRole}`)) done(`${target.email} is now ${ROLE_LABEL[newRole]}.`);
        }}>
          <p>{target.email} is signed out on every device, so the new role applies at once.
            {MFA_REQUIRED_ROLES.includes(newRole) && !target.mfa && " This role signs in with two-factor authentication: they set it up at their next sign-in."}</p>
          <label>New role for {target.email}
            <select value={newRole} onChange={(e) => setNewRole(e.target.value)}>
              {ROLES.map((r) => <option key={r} value={r}>{ROLE_LABEL[r]}</option>)}
            </select>
          </label>
          <button className="primary" disabled={act.busy || newRole === target.role}>Change role</button>
          <button type="button" onClick={() => start(null)}>Never mind</button>
        </form>
      )}
      {target && open.kind === "deactivate" && (
        <div className="inline">
          <p>{target.email} can no longer sign in, and is signed out on every device. Their records stay.</p>
          <button className="danger" disabled={act.busy} onClick={async () => {
            if (await act.run((k) => api.deactivateUser(target.id, k), `deactivate-${target.id}`)) done(`${target.email} is deactivated.`);
          }}>Deactivate {target.email}</button>
          <button onClick={() => start(null)}>Never mind</button>
        </div>
      )}
      {target && open.kind === "mfa" && (
        <div className="inline">
          <p>{target.email}'s authenticator app and backup codes stop working, and they are signed out.{" "}
            {MFA_REQUIRED_ROLES.includes(target.role) ? `${target.email} sets it up again at their next sign-in.`
                                                     : `${target.email} can set it up again on their Security page.`}</p>
          <button className="danger" disabled={act.busy} onClick={async () => {
            if (await act.run((k) => api.resetUserMfa(target.id, k), `mfa-reset-${target.id}`)) done(`Two-factor authentication is reset for ${target.email}.`);
          }}>Reset two-factor for {target.email}</button>
          <button onClick={() => start(null)}>Never mind</button>
        </div>
      )}

      {list.loading && !list.data && <p>Loading…</p>}
      {list.data && (
        <div className="table-wrap"><table aria-label="Users">
          <thead><tr><th>Email</th><th>Role</th><th>Status</th><th>Two-factor</th><th /></tr></thead>
          <tbody>{list.data.map((u) => {
            const self = u.id === me?.id;
            return (
              <tr key={u.id}>
                <td>{u.email}{self && <span className="muted"> (you)</span>}</td>
                <td>{ROLE_LABEL[u.role] ?? u.role}</td>
                <td>{!u.active ? "Deactivated" : u.invite_pending ? "Invitation pending" : "Active"}</td>
                <td>{u.mfa ? "On" : "Off"}</td>
                <td>{!self && u.active && (
                  <div className="actions">
                    <button onClick={() => start({ user: u, kind: "role" })}>Change role…</button>
                    <button onClick={() => start({ user: u, kind: "deactivate" })}>Deactivate…</button>
                    {u.mfa && <button onClick={() => start({ user: u, kind: "mfa" })}>Reset two-factor…</button>}
                    {u.invite_pending && <button disabled={act.busy} onClick={() => resend(u)}>Send invitation again</button>}
                  </div>
                )}</td>
              </tr>
            );
          })}</tbody>
        </table></div>
      )}
    </Page>
  );
}
