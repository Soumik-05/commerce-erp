import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { api, setUnauthorizedHandler, token } from "./api";
import type { Me } from "./types";

interface AuthCtx { me: Me | null; loading: boolean; signIn: (e: string, p: string) => Promise<void>; signOut: () => void; can: (perm: string) => boolean }
const Ctx = createContext<AuthCtx>(null as unknown as AuthCtx);
export const useAuth = () => useContext(Ctx);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [me, setMe] = useState<Me | null>(null);
  const [loading, setLoading] = useState(!!token.get());
  const signOut = useCallback(() => { token.clear(); setMe(null); }, []);
  useEffect(() => { setUnauthorizedHandler(signOut); }, [signOut]);
  useEffect(() => {
    if (!token.get()) return;
    api.me().then(setMe).catch(() => token.clear()).finally(() => setLoading(false));
  }, []);
  const signIn = async (email: string, password: string) => { await api.login(email.trim(), password); setMe(await api.me()); };
  const can = (perm: string) => !!me && (me.permissions.includes("*") || me.permissions.includes(perm));
  return <Ctx.Provider value={{ me, loading, signIn, signOut, can }}>{children}</Ctx.Provider>;
}
