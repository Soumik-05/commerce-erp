import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { api, restoreSession, setUnauthorizedHandler, token } from "./api";
import type { Me } from "./types";

interface AuthCtx { me: Me | null; loading: boolean; signIn: (e: string, p: string) => Promise<void>; signOut: () => void; can: (perm: string) => boolean }
const Ctx = createContext<AuthCtx>(null as unknown as AuthCtx);
export const useAuth = () => useContext(Ctx);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [me, setMe] = useState<Me | null>(null);
  const [loading, setLoading] = useState(true);
  const ended = useCallback(() => { token.clear(); setMe(null); }, []);  // the server has ended the session
  // Signing out ends this device's session on the server too, so the refresh cookie cannot bring it back.
  const signOut = useCallback(() => { ended(); api.logout().catch(() => undefined); }, [ended]);
  useEffect(() => { setUnauthorizedHandler(ended); }, [ended]);
  useEffect(() => {   // a new page: the refresh cookie brings back the session, if there is one
    let live = true;
    restoreSession().then((m) => { if (live) { setMe(m); setLoading(false); } });
    return () => { live = false; };
  }, []);
  const signIn = async (email: string, password: string) => { await api.login(email.trim(), password); setMe(await api.me()); };
  const can = (perm: string) => !!me && (me.permissions.includes("*") || me.permissions.includes(perm));
  return <Ctx.Provider value={{ me, loading, signIn, signOut, can }}>{children}</Ctx.Provider>;
}
