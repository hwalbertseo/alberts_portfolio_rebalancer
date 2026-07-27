export type BacktesterConfig = Record<string, unknown>;

const API_BASE = import.meta.env.VITE_API_BASE_URL ?? "";

async function jsonFetch<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE}${url}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers ?? {}),
    },
  });
  const text = await response.text();
  const data = text ? JSON.parse(text) : null;
  if (!response.ok) {
    const message = data?.detail || data?.error || `HTTP ${response.status}`;
    throw new Error(typeof message === "string" ? message : JSON.stringify(message));
  }
  return data as T;
}

export function loadConfigTemplate() {
  return jsonFetch<BacktesterConfig>("/api/backtester/config-template");
}

export function loadStrategies() {
  return jsonFetch<{ strategies: Array<{ name: string; description: string }> }>("/api/backtester/strategies");
}

export function runBacktest(config: BacktesterConfig) {
  return jsonFetch<Record<string, unknown>>("/api/backtester/run", {
    method: "POST",
    body: JSON.stringify({ config }),
  });
}

export function loadRuns() {
  return jsonFetch<{ runs: Array<Record<string, unknown>> }>("/api/backtester/runs");
}

export function ingestUniverse(name: string, symbols: string[]) {
  return jsonFetch<Record<string, unknown>>("/api/backtester/ingest/universe/manual", {
    method: "POST",
    body: JSON.stringify({ name, symbols }),
  });
}
