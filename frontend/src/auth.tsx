import { createContext, useContext, useEffect, useState, type ReactNode } from "react";
import { api, getToken, setToken } from "./api";
import type { User } from "./types";

interface AuthCtx { user: User | null; loading: boolean; login: (u: string, p: string) => Promise<void>; logout: () => void; }
const Ctx = createContext<AuthCtx>({ user: null, loading: true, login: async () => {}, logout: () => {} });

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    if (!getToken()) { setLoading(false); return; }
    api.get<User>("/api/auth/me").then(setUser).catch(() => setToken(null)).finally(() => setLoading(false));
  }, []);
  async function login(username: string, password: string) {
    const body = new URLSearchParams({ username, password });
    const r = await api.post<{ access_token: string; user: User }>("/api/auth/login", body);
    setToken(r.access_token);
    setUser(r.user);
  }
  function logout() { setToken(null); setUser(null); }
  return <Ctx.Provider value={{ user, loading, login, logout }}>{children}</Ctx.Provider>;
}

export const useAuth = () => useContext(Ctx);
export const isAdmin = (u: User | null) => u?.role === "admin";
export const canReview = (u: User | null) => u?.role === "admin" || u?.role === "reviewer";
