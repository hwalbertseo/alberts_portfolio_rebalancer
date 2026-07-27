import { useEffect, useMemo, useState } from "react";
import type { CSSProperties, FormEvent, ReactNode } from "react";
import { Routes, Route } from "react-router-dom";
import Navbar from "./components/Navbar";
import PortfolioPage from "./pages/PortfolioPage";
import SettingsPage from "./pages/SettingsPage";
import StockDetailPage from "./pages/StockDetailPage";
import BacktesterPage from "./pages/BacktesterPage";
import RebalancingBotPage from "./pages/RebalancingBotPage";

const API_BASE = import.meta.env.VITE_API_BASE_URL ?? "";
const TOKEN_KEY = "stonks.auth.token";
const USERNAME_KEY = "stonks.auth.username";

let authFetchInstalled = false;

function getStoredToken() {
  try {
    return localStorage.getItem(TOKEN_KEY) || "";
  } catch {
    return "";
  }
}

function getStoredUsername() {
  try {
    return localStorage.getItem(USERNAME_KEY) || "";
  } catch {
    return "";
  }
}

function removeStoredAuth() {
  try {
    localStorage.removeItem(TOKEN_KEY);
    localStorage.removeItem(USERNAME_KEY);
  } catch {
    // ignore storage errors
  }
}

function saveStoredAuth(username: string, token: string) {
  try {
    localStorage.setItem(TOKEN_KEY, token);
    localStorage.setItem(USERNAME_KEY, username);
  } catch {
    // ignore storage errors
  }
}

function isAuthEndpoint(url: string) {
  return url.includes("/auth/login") || url.includes("/auth/me");
}

function requestUrlToString(input: Request | string | URL) {
  if (typeof input === "string") return input;
  if (input instanceof URL) return input.toString();
  return input.url;
}

function shouldAttachToken(input: Request | string | URL) {
  const raw = requestUrlToString(input);

  if (isAuthEndpoint(raw)) return false;

  if (raw.startsWith("/")) return true;

  try {
    const url = new URL(raw, window.location.origin);

    if (url.origin === window.location.origin) return true;

    if (API_BASE) {
      const apiUrl = new URL(API_BASE, window.location.origin);
      return url.origin === apiUrl.origin;
    }

    return false;
  } catch {
    return false;
  }
}

function installAuthFetch() {
  if (typeof window === "undefined" || authFetchInstalled) return;

  authFetchInstalled = true;

  const originalFetch = window.fetch.bind(window);

  window.fetch = async (input: Request | string | URL, init?: RequestInit) => {
    const token = getStoredToken();
    const nextInit: RequestInit = { ...(init || {}) };

    if (token && shouldAttachToken(input)) {
      const headers = new Headers(
        nextInit.headers || (input instanceof Request ? input.headers : undefined)
      );
      headers.set("Authorization", `Bearer ${token}`);
      nextInit.headers = headers;
    }

    const response = await originalFetch(input, nextInit);

    const raw = requestUrlToString(input);
    if (response.status === 401 && !isAuthEndpoint(raw)) {
      removeStoredAuth();
      window.dispatchEvent(new Event("stonks-auth-expired"));
    }

    return response;
  };
}

installAuthFetch();

async function postJsonWithFallback(paths: string[], body: unknown) {
  let lastError: Error | null = null;

  for (const path of paths) {
    try {
      const response = await fetch(`${API_BASE}${path}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });

      const data = await response.json().catch(() => null);

      if (response.ok) return data;

      lastError = new Error(data?.detail || data?.message || `HTTP ${response.status}`);

      if (response.status !== 404) break;
    } catch (err) {
      lastError = err instanceof Error ? err : new Error("Request failed");
    }
  }

  throw lastError || new Error("Request failed");
}

async function getJsonWithFallback(paths: string[]) {
  let lastError: Error | null = null;

  for (const path of paths) {
    try {
      const response = await fetch(`${API_BASE}${path}`);
      const data = await response.json().catch(() => null);

      if (response.ok) return data;

      lastError = new Error(data?.detail || data?.message || `HTTP ${response.status}`);

      if (response.status !== 404) break;
    } catch (err) {
      lastError = err instanceof Error ? err : new Error("Request failed");
    }
  }

  throw lastError || new Error("Request failed");
}

function LoginScreen({
  onLogin,
}: {
  onLogin: (username: string, token: string) => void;
}) {
  const [username, setUsername] = useState(() => getStoredUsername() || "admin");
  const [password, setPassword] = useState("");
  const [loading, setLoading] = useState(false);
  const [checkingServer, setCheckingServer] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const canSubmit = useMemo(
    () => username.trim().length > 0 && password.length > 0,
    [username, password]
  );

  useEffect(() => {
    let cancelled = false;

    async function checkExistingSession() {
      const token = getStoredToken();
      if (!token) return;

      setCheckingServer(true);

      try {
        const data = await getJsonWithFallback(["/api/auth/me", "/auth/me"]);
        if (cancelled) return;

        if (data?.authenticated) {
          onLogin(data?.username || getStoredUsername() || "admin", token);
        }
      } catch {
        if (!cancelled) removeStoredAuth();
      } finally {
        if (!cancelled) setCheckingServer(false);
      }
    }

    checkExistingSession();

    return () => {
      cancelled = true;
    };
  }, [onLogin]);

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();

    if (!canSubmit) return;

    setLoading(true);
    setError(null);

    try {
      const cleanUsername = username.trim();

      const data = await postJsonWithFallback(["/api/auth/login", "/auth/login"], {
        username: cleanUsername,
        password,
      });

      const token = data?.access_token || data?.token;

      if (!token) {
        throw new Error("Login response did not include an access token.");
      }

      saveStoredAuth(cleanUsername, token);
      onLogin(cleanUsername, token);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Login failed.");
    } finally {
      setLoading(false);
    }
  };

  return (
    <div style={loginStyles.page}>
      <form onSubmit={submit} style={loginStyles.card}>
        <p style={loginStyles.eyebrow}>Stonks Research Core</p>
        <h1 style={loginStyles.title}>Log in</h1>
        <p style={loginStyles.subtitle}>
          Private backtester access. Your session token is stored locally in this browser.
        </p>

        {checkingServer && (
          <div style={loginStyles.info}>Checking existing session...</div>
        )}

        {error && <div style={loginStyles.error}>{error}</div>}

        <label style={loginStyles.label}>
          Username
          <input
            value={username}
            onChange={(event) => setUsername(event.target.value)}
            style={loginStyles.input}
            autoComplete="username"
          />
        </label>

        <label style={loginStyles.label}>
          Password
          <input
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            style={loginStyles.input}
            type="password"
            autoComplete="current-password"
            autoFocus
          />
        </label>

        <button
          type="submit"
          disabled={!canSubmit || loading}
          style={{
            ...loginStyles.button,
            ...(!canSubmit || loading ? loginStyles.buttonDisabled : {}),
          }}
        >
          {loading ? "Logging in..." : "Log in"}
        </button>

        <p style={loginStyles.hint}>
          Set the real username/password in <code>backend/backtester/config.json</code>{" "}
          or with <code>STONKS_AUTH_*</code> env vars.
        </p>
      </form>
    </div>
  );
}

function AuthGate({ children }: { children: ReactNode }) {
  const [token, setToken] = useState(() => getStoredToken());
  const [username, setUsername] = useState(() => getStoredUsername());

  useEffect(() => {
    const onExpired = () => {
      setToken("");
      setUsername("");
    };

    window.addEventListener("stonks-auth-expired", onExpired);

    return () => {
      window.removeEventListener("stonks-auth-expired", onExpired);
    };
  }, []);

  if (!token) {
    return (
      <LoginScreen
        onLogin={(nextUsername, nextToken) => {
          setUsername(nextUsername);
          setToken(nextToken);
        }}
      />
    );
  }

  return (
    <>
      <div style={loginStyles.sessionBar}>
        <span>Logged in{username ? ` as ${username}` : ""}</span>
        <button
          type="button"
          onClick={() => {
            removeStoredAuth();
            setToken("");
            setUsername("");
          }}
          style={loginStyles.logoutButton}
        >
          Log out
        </button>
      </div>

      {children}
    </>
  );
}

export default function App() {
  return (
    <AuthGate>
      <div style={styles.appShell}>
        <Navbar />

        <main style={styles.main}>
          <Routes>
            <Route path="/portfolio" element={<PortfolioPage />} />
            <Route path="/rebalancing-bot" element={<RebalancingBotPage />} />
            <Route path="/backtester" element={<BacktesterPage />} />
            <Route path="/stock/:ticker" element={<StockDetailPage />} />
            <Route path="/settings" element={<SettingsPage />} />
          </Routes>
        </main>
      </div>
    </AuthGate>
  );
}

const styles: Record<string, CSSProperties> = {
  appShell: {
    minHeight: "100vh",
    background: "#f8fafc",
  },
  main: {
    padding: 24,
  },
};

const loginStyles: Record<string, CSSProperties> = {
  page: {
    minHeight: "100vh",
    display: "flex",
    alignItems: "center",
    justifyContent: "center",
    background: "linear-gradient(135deg, #0f172a 0%, #1e3a8a 100%)",
    padding: 24,
  },
  card: {
    width: "100%",
    maxWidth: 420,
    background: "rgba(255,255,255,0.96)",
    borderRadius: 24,
    padding: 28,
    boxShadow: "0 24px 80px rgba(15, 23, 42, 0.35)",
    border: "1px solid rgba(255,255,255,0.45)",
  },
  eyebrow: {
    margin: 0,
    textTransform: "uppercase",
    letterSpacing: 2,
    color: "#2563eb",
    fontSize: 12,
    fontWeight: 700,
  },
  title: {
    margin: "8px 0 4px",
    fontSize: 34,
    color: "#0f172a",
  },
  subtitle: {
    margin: "0 0 22px",
    color: "#64748b",
    lineHeight: 1.5,
  },
  label: {
    display: "grid",
    gap: 8,
    marginBottom: 14,
    color: "#334155",
    fontSize: 13,
    fontWeight: 700,
  },
  input: {
    height: 42,
    borderRadius: 12,
    border: "1px solid #cbd5e1",
    padding: "0 12px",
    fontSize: 14,
    background: "#f8fafc",
    color: "#0f172a",
    outline: "none",
  },
  button: {
    width: "100%",
    height: 44,
    border: 0,
    borderRadius: 12,
    background: "#2563eb",
    color: "white",
    fontWeight: 800,
    cursor: "pointer",
    marginTop: 6,
  },
  buttonDisabled: {
    opacity: 0.55,
    cursor: "not-allowed",
  },
  error: {
    background: "#fee2e2",
    border: "1px solid #fecaca",
    color: "#991b1b",
    padding: 12,
    borderRadius: 12,
    marginBottom: 14,
  },
  info: {
    background: "#dbeafe",
    border: "1px solid #bfdbfe",
    color: "#1e3a8a",
    padding: 12,
    borderRadius: 12,
    marginBottom: 14,
  },
  hint: {
    color: "#64748b",
    fontSize: 12,
    lineHeight: 1.5,
    marginBottom: 0,
  },
  sessionBar: {
    display: "flex",
    alignItems: "center",
    justifyContent: "flex-end",
    gap: 12,
    padding: "8px 24px",
    background: "#0f172a",
    color: "#e2e8f0",
    fontSize: 12,
  },
  logoutButton: {
    border: "1px solid rgba(255,255,255,0.25)",
    borderRadius: 999,
    background: "transparent",
    color: "#fff",
    padding: "4px 10px",
    cursor: "pointer",
  },
};