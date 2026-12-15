import { createContext, useCallback, useContext, useMemo, useRef, useState } from "react";
import type { ReactNode } from "react";
import { createApiClient } from "../api/client";
import type { ApiClient } from "../api/client";
import type { MeResponse } from "../api/types";

interface AuthContextValue {
  me: MeResponse | null;
  api: ApiClient;
  login(tenantSlug: string, email: string, password: string): Promise<void>;
  logout(): void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  // JWT lives strictly in React memory (never localStorage, sessionStorage, or URL).
  const [token, setToken] = useState<string | null>(null);
  const [me, setMe] = useState<MeResponse | null>(null);
  const tokenRef = useRef<string | null>(null);
  tokenRef.current = token;

  const logout = useCallback(() => {
    tokenRef.current = null;
    setToken(null);
    setMe(null);
  }, []);

  const api = useMemo(
    () => createApiClient(() => tokenRef.current, logout),
    [logout],
  );

  const login = useCallback(
    async (tenantSlug: string, email: string, password: string) => {
      const tok = await api.login({ tenant_slug: tenantSlug, email, password });
      const profile = await api.getMe(tok.access_token);
      tokenRef.current = tok.access_token;
      setToken(tok.access_token);
      setMe(profile);
    },
    [api],
  );

  const value = useMemo<AuthContextValue>(
    () => ({ me, api, login, logout }),
    [me, api, login, logout],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error("useAuth must be used inside AuthProvider");
  }
  return ctx;
}
