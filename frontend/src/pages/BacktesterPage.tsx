import { useEffect, useMemo, useState } from "react";
import type { CSSProperties, FormEvent, MouseEvent as ReactMouseEvent } from "react";

const API_BASE = import.meta.env.VITE_API_BASE_URL ?? "";

type StrategyInfo = {
  name: string;
  description: string;
  defaultParams: Record<string, unknown>;
};

type EquityPoint = { date: string; equity: number; cash?: number; grossExposure?: number };

type OrderRow = {
  date: string;
  signalDate?: string;
  symbol: string;
  price: number;
  deltaShares: number;
  notional: number;
  cost: number;
  targetWeight?: number;
  boundary?: string;
};

type EventStudySummaryRow = Record<string, string | number | null | undefined>;

type EventStudy = {
  hypothesis?: string;
  events?: EventStudySummaryRow[];
  skippedEvents?: EventStudySummaryRow[];
  bestWindowStats?: EventStudySummaryRow[];
  selectionWindowStats?: EventStudySummaryRow[];
  intensityWindowStats?: EventStudySummaryRow[];
  eventTypeStats?: EventStudySummaryRow[];
  bucketStats?: EventStudySummaryRow[];
  bucketByTypeStats?: EventStudySummaryRow[];
  spikeSummary?: EventStudySummaryRow[];
  bestSpikeByEvent?: EventStudySummaryRow[];
  sampleTrades?: EventStudySummaryRow[];
  paramsUsed?: EventStudySummaryRow;
};

type BacktestResult = {
  runId: string;
  createdAt: string;
  status: string;
  strategy: { name: string; description?: string; params?: Record<string, unknown> };
  request: Record<string, unknown>;
  audit?: {
    symbols_requested?: string[];
    symbols_loaded?: string[];
    missing_symbols?: string[];
    source?: string;
    api_calls?: number;
    cache_hits?: number;
    pointInTimeBoundary?: string;
    knownPrototypeLimits?: string[];
  };
  metrics?: Record<string, number | string | null>;
  validation?: {
    protocol?: Record<string, unknown>;
    trainStats?: Record<string, number | string | null> | null;
    holdoutStats?: Record<string, number | string | null> | null;
  };
  equityCurve?: EquityPoint[];
  benchmarkCurve?: EquityPoint[];
  monthlyReturns?: Array<{ month: string; returnPct: number }>;
  orders?: OrderRow[];
  weightsLog?: Array<{ date: string; signalDate?: string; weights: Record<string, number>; turnover?: number }>;
  eventStudy?: EventStudy;
  warnings?: string[];
};

type RunEnvelope = {
  run?: {
    run_id: string;
    created_at: string;
    strategy_name: string;
    status: string;
    request?: Record<string, unknown>;
    result?: BacktestResult | null;
    error?: string | null;
  } | null;
};

type RunListItem = {
  run_id: string;
  created_at: string;
  strategy_name: string;
  status: string;
  error?: string | null;
};

type AiReview = {
  ok?: boolean;
  review?: string;
  model?: string;
  error?: string;
  detail?: string;
};

type Theme = {
  dark: boolean;
  bg: string;
  panel: string;
  panel2: string;
  border: string;
  text: string;
  muted: string;
  soft: string;
  input: string;
  accent: string;
  accent2: string;
  good: string;
  bad: string;
  warnBg: string;
  warnText: string;
  shadow: string;
};

const DEFAULT_INLINE_CODE = `def generate_weights(data, params):
    """Return {symbol: target_weight} using only data visible at signal date.

    Available:
    - data.history(n): adjusted-close DataFrame through signal date
    - data.latest_prices(): dict of latest visible prices
    - pd, np, math
    """
    lookback = int(params.get("lookback_days", 126))
    top_n = int(params.get("top_n", 3))
    min_price = float(params.get("min_price", 1.0))

    prices = data.history(lookback + 1).ffill()
    if len(prices) < lookback + 1:
        return {}

    latest = prices.iloc[-1]
    start = prices.iloc[-1 - lookback]
    momentum = (latest / start - 1.0).replace([float("inf"), float("-inf")], pd.NA).dropna()
    momentum = momentum[latest[momentum.index] >= min_price]

    selected = list(momentum.sort_values(ascending=False).head(top_n).index)
    if not selected:
        return {}

    return {symbol: 1.0 / len(selected) for symbol in selected}
`;

const DEFAULT_MEGA_RELEASE_PARAMS = {
  events: [
    { symbol: "TTWO", eventName: "Grand Theft Auto V release", eventType: "release", eventDate: "2013-09-17", knownDate: "2013-01-31", materialityScore: 95 },
    { symbol: "TTWO", eventName: "Red Dead Redemption 2 trailer 1", eventType: "trailer_initial", eventDate: "2016-10-20", knownDate: "2016-10-18", materialityScore: 80 },
    { symbol: "TTWO", eventName: "Red Dead Redemption 2 release", eventType: "release", eventDate: "2018-10-26", knownDate: "2018-02-01", materialityScore: 90 },
    { symbol: "TTWO", eventName: "Grand Theft Auto VI trailer 1", eventType: "trailer_initial", eventDate: "2023-12-05", knownDate: "2023-11-08", materialityScore: 95 },
    { symbol: "EA", eventName: "Battlefield 2042 reveal trailer", eventType: "trailer_initial", eventDate: "2021-06-09", knownDate: "2021-06-01", materialityScore: 65 },
    { symbol: "EA", eventName: "Battlefield 2042 release", eventType: "release", eventDate: "2021-11-19", knownDate: "2021-06-09", materialityScore: 65 },
    { symbol: "EA", eventName: "Star Wars Jedi: Survivor release", eventType: "release", eventDate: "2023-04-28", knownDate: "2022-12-08", materialityScore: 55 },
    { symbol: "EA", eventName: "EA Sports FC 24 release", eventType: "release", eventDate: "2023-09-29", knownDate: "2023-07-13", materialityScore: 70 },
  ],
  pre_event_windows: [1, 2, 3, 5, 10, 20, 30, 45, 60, 90],
  post_event_windows: [1, 2, 3, 5, 10, 20, 30],
  entry_offsets: [-120, -90, -60, -45, -30, -20, -14, -10, -7, -5, -3, -2, -1],
  exit_offsets: [-30, -20, -14, -10, -7, -5, -3, -2, -1, 0, 1, 2, 3, 5, 10, 20, 30],
  spike_horizons: [1, 3, 5, 10],
  scan_days_before: 120,
  min_events_per_window: 2,
  event_date_mode: "on_or_after",
  require_known_date_before_entry: true,
  known_date_execution_lag_days: 1,
};


const DEFAULT_MISTAKEN_TICKER_EVENTS = [
  { symbol: "SIGL", eventName: "Signal app / Signal Advance ticker confusion", eventType: "ticker_confusion", eventDate: "2021-01-07", knownDate: "2021-01-07", materialityScore: 90 },
  { symbol: "ZOOM", eventName: "Zoom Video IPO / Zoom Technologies ticker confusion", eventType: "ticker_confusion", eventDate: "2019-04-18", knownDate: "2019-03-22", materialityScore: 85 },
  { symbol: "TWTRQ", eventName: "Twitter IPO / Tweeter Home Entertainment ticker confusion", eventType: "ticker_confusion", eventDate: "2013-10-04", knownDate: "2013-09-12", materialityScore: 80 },
  { symbol: "CMGR", eventName: "Clubhouse app / Clubhouse Media ticker confusion", eventType: "ticker_confusion", eventDate: "2021-02-01", knownDate: "2021-01-24", materialityScore: 70 },
];

const DEFAULT_MISTAKEN_TICKER_PARAMS = {
  events: DEFAULT_MISTAKEN_TICKER_EVENTS,
  entry_offset: -1,
  exit_offset: 1,
  allocation_pct: 1.0,
  require_known_date_before_entry: false,
  event_date_mode: "on_or_after",
  min_materiality_score: 0,
  min_order_value: 25,
};

const DEFAULT_MEGA_RELEASE_ACCUMULATE_PARAMS = {
  events: DEFAULT_MEGA_RELEASE_PARAMS.events,
  initial_entry_offset: -120,
  exit_offset: -45,
  stop_new_buys_offset: -60,
  auto_select_exit_offset: false,
  candidate_exit_offsets: [-70, -60, -55, -50, -45, -40, -35, -30, -25, -20],
  selection_metric: "avgExcessReturnPct",
  min_events_per_window: 2,
  buy_amount: 10000,
  buy_pct_of_equity: 0.10,
  max_event_cap: 30000,
  max_event_cap_pct_of_equity: 0.30,
  dip_trigger_pct: 5.0,
  min_days_between_buys: 5,
  max_buys_per_event: 3,
  max_drawdown_from_first_buy_pct: 20.0,
  max_underperformance_vs_benchmark_pct: 12.0,
  take_profit_pct: 15.0,
  stop_loss_pct: 25.0,
  require_known_date_before_entry: true,
  known_date_execution_lag_days: 1,
  event_date_mode: "on_or_after",
  min_materiality_score: 0,
  min_order_value: 25,
};

const FALLBACK_STRATEGIES: StrategyInfo[] = [
  {
    name: "equal_weight",
    description: "Equal-weight all symbols with available prices. Useful as a sanity baseline.",
    defaultParams: { max_positions: 50 },
  },
  {
    name: "momentum_top_n",
    description: "Rank by trailing momentum using only prices visible at the signal date, then equal-weight top N.",
    defaultParams: { lookback_days: 126, skip_recent_days: 5, top_n: 5, min_price: 1.0 },
  },
  {
    name: "sma_trend_filter",
    description: "Own symbols only when they are above their moving average. Cash otherwise.",
    defaultParams: { sma_days: 200, max_positions: 50 },
  },
  {
    name: "mega_release_event_window",
    description: "Event-study module that tests where prices spike around trailers, preorders, review embargoes, and release dates.",
    defaultParams: DEFAULT_MEGA_RELEASE_PARAMS,
  },
  {
    name: "mistaken_ticker_day_before_after",
    description: "Ticker-name confusion strategy: buy the mistaken ticker at T-1 close and exit at T+1 close.",
    defaultParams: DEFAULT_MISTAKEN_TICKER_PARAMS,
  },
  {
    name: "mega_release_accumulate_down",
    description: "Tradable mega-release hype-harvest strategy: enter months before release, add only on controlled dips, and exit before launch/review risk.",
    defaultParams: DEFAULT_MEGA_RELEASE_ACCUMULATE_PARAMS,
  },
  {
    name: "custom_inline",
    description: "Write generate_weights(data, params) directly in the right-side IDE. Local research only.",
    defaultParams: {
      code: DEFAULT_INLINE_CODE,
      params: { lookback_days: 126, top_n: 3, min_price: 1.0 },
      warmup_days: 260,
    },
  },
];

function todayIso() {
  return new Date().toISOString().slice(0, 10);
}

function splitSymbols(value: string) {
  return value
    .split(/[\s,]+/)
    .map((x) => x.trim().toUpperCase())
    .filter(Boolean);
}

const EVENT_STRATEGY_NAMES = new Set(["mega_release_event_window", "mega_release_accumulate_down", "mistaken_ticker_day_before_after"]);

function isEventStrategyName(name: string) {
  return EVENT_STRATEGY_NAMES.has(name);
}

function deriveSymbolsFromEvents(params: Record<string, unknown>) {
  const events = Array.isArray(params.events) ? params.events : [];
  const seen = new Set<string>();
  const out: string[] = [];
  for (const event of events) {
    if (!event || typeof event !== "object") continue;
    const symbol = String((event as Record<string, unknown>).symbol ?? "").trim().toUpperCase();
    if (!symbol || seen.has(symbol)) continue;
    seen.add(symbol);
    out.push(symbol);
  }
  return out;
}

function withFallbackEvents(name: string, params: Record<string, unknown>, strategy?: StrategyInfo | null) {
  if (!isEventStrategyName(name)) return params;
  if (Array.isArray(params.events) && params.events.length > 0) return params;
  const fallbackEvents = strategy?.defaultParams?.events;
  if (Array.isArray(fallbackEvents) && fallbackEvents.length > 0) {
    return { ...params, events: fallbackEvents };
  }
  return params;
}

function defaultSplit(startDate: string, endDate: string) {
  const start = new Date(`${startDate}T00:00:00Z`).getTime();
  const end = new Date(`${endDate}T00:00:00Z`).getTime();
  if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) {
    return { trainStart: startDate, trainEnd: "", testStart: "", testEnd: endDate };
  }
  const jan2020 = new Date("2020-01-01T00:00:00Z").getTime();
  if (start < jan2020 && end > jan2020) {
    return { trainStart: startDate, trainEnd: "2019-12-31", testStart: "2020-01-01", testEnd: endDate };
  }
  const midpoint = new Date(Math.floor(start + (end - start) * 0.65)).toISOString().slice(0, 10);
  const nextDay = new Date(new Date(`${midpoint}T00:00:00Z`).getTime() + 86400000).toISOString().slice(0, 10);
  return { trainStart: startDate, trainEnd: midpoint, testStart: nextDay, testEnd: endDate };
}

function fmt(value: unknown, digits = 2) {
  if (value === null || value === undefined || value === "") return "—";
  if (typeof value === "number" && Number.isFinite(value)) return value.toFixed(digits);
  return String(value);
}

function fmtPct(value: unknown, digits = 2) {
  if (typeof value !== "number" || !Number.isFinite(value)) return "—";
  const sign = value > 0 ? "+" : "";
  return `${sign}${value.toFixed(digits)}%`;
}

function normalizeBackendError(data: unknown, fallback: string) {
  if (!data || typeof data !== "object") return fallback;
  const obj = data as { detail?: unknown; error?: unknown; message?: unknown };
  const candidate = obj.detail ?? obj.error ?? obj.message;
  if (typeof candidate === "string") return candidate;
  if (candidate !== undefined) return JSON.stringify(candidate).slice(0, 700);
  return fallback;
}

async function apiFetch(path: string, init?: RequestInit): Promise<Response> {
  const candidates = path.startsWith("/api/")
    ? [path, path.replace(/^\/api/, "")]
    : [`/api${path.startsWith("/") ? path : `/${path}`}`, path.startsWith("/") ? path : `/${path}`];

  let last: Response | null = null;
  for (const candidate of candidates) {
    const response = await fetch(`${API_BASE}${candidate}`, init);
    last = response;
    if (response.status !== 404) return response;
  }
  return last as Response;
}

async function apiJson<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await apiFetch(path, init);
  const text = await response.text();
  let data: unknown = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    throw new Error(`Backend returned non-JSON. HTTP ${response.status}: ${text.slice(0, 500)}`);
  }

  if (!response.ok) {
    throw new Error(normalizeBackendError(data, `HTTP ${response.status}`));
  }

  return data as T;
}

function extractDefaultCode(strategy?: StrategyInfo | null) {
  const code = strategy?.defaultParams?.code;
  return typeof code === "string" && code.trim() ? code : DEFAULT_INLINE_CODE;
}

function extractDefaultInlineParams(strategy?: StrategyInfo | null) {
  const params = strategy?.defaultParams?.params;
  return params && typeof params === "object" ? params : { lookback_days: 126, top_n: 3, min_price: 1.0 };
}

function makeTheme(dark: boolean): Theme {
  return dark
    ? {
        dark,
        bg: "#020617",
        panel: "#0f172a",
        panel2: "#111827",
        border: "#1e293b",
        text: "#e5e7eb",
        muted: "#94a3b8",
        soft: "#172033",
        input: "#0b1220",
        accent: "#60a5fa",
        accent2: "#818cf8",
        good: "#34d399",
        bad: "#fb7185",
        warnBg: "#422006",
        warnText: "#fde68a",
        shadow: "0 18px 48px rgba(0,0,0,.35)",
      }
    : {
        dark,
        bg: "#f8fafc",
        panel: "#ffffff",
        panel2: "#f8fafc",
        border: "#e2e8f0",
        text: "#0f172a",
        muted: "#64748b",
        soft: "#eff6ff",
        input: "#ffffff",
        accent: "#2563eb",
        accent2: "#4f46e5",
        good: "#047857",
        bad: "#b91c1c",
        warnBg: "#fffbeb",
        warnText: "#92400e",
        shadow: "0 10px 28px rgba(15, 23, 42, 0.06)",
      };
}

function makeStyles(t: Theme): Record<string, CSSProperties> {
  return {
    page: {
      display: "flex",
      flexDirection: "column",
      gap: 18,
      minHeight: "100vh",
      background: t.bg,
      color: t.text,
      transition: "background .15s ease, color .15s ease",
    },
    hero: {
      display: "flex",
      justifyContent: "space-between",
      gap: 18,
      alignItems: "flex-start",
      background: t.dark ? "linear-gradient(135deg, #020617, #172554)" : "linear-gradient(135deg, #0f172a, #1e3a8a)",
      color: "white",
      borderRadius: 24,
      padding: 28,
      boxShadow: t.shadow,
    },
    eyebrow: { margin: 0, color: "#93c5fd", fontSize: 12, textTransform: "uppercase", letterSpacing: 1 },
    title: { margin: "8px 0", fontSize: 38, lineHeight: 1.05 },
    subtitle: { margin: 0, color: "#dbeafe", lineHeight: 1.65, maxWidth: 900 },
    heroBadge: {
      display: "flex",
      flexDirection: "column",
      gap: 4,
      background: "rgba(255,255,255,.12)",
      border: "1px solid rgba(255,255,255,.22)",
      borderRadius: 16,
      padding: 14,
      minWidth: 210,
    },
    heroActions: { display: "flex", gap: 10, flexWrap: "wrap", justifyContent: "flex-end" },
    mainGrid: { display: "grid", gridTemplateColumns: "minmax(0, 1.35fr) minmax(360px, .65fr)", gap: 18, alignItems: "start" },
    fullGrid: { display: "grid", gridTemplateColumns: "minmax(0, 1fr)", gap: 18 },
    panel: { background: t.panel, border: `1px solid ${t.border}`, borderRadius: 20, padding: 18, boxShadow: t.shadow },
    sectionHeader: { display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12, marginBottom: 12 },
    sectionTitle: { margin: 0, fontSize: 20, color: t.text },
    grid: { display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(180px, 1fr))", gap: 12 },
    gridTwo: { display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(145px, 1fr))", gap: 12 },
    field: { display: "flex", flexDirection: "column", gap: 6 },
    label: { color: t.muted, fontSize: 12, fontWeight: 800 },
    input: {
      border: `1px solid ${t.border}`,
      borderRadius: 10,
      padding: "10px 12px",
      fontSize: 14,
      background: t.input,
      color: t.text,
      outlineColor: t.accent,
    },
    textarea: {
      width: "100%",
      boxSizing: "border-box",
      border: `1px solid ${t.border}`,
      borderRadius: 12,
      padding: 12,
      fontFamily: "ui-monospace, SFMono-Regular, Menlo, monospace",
      fontSize: 13,
      background: t.input,
      color: t.text,
      outlineColor: t.accent,
    },
    strategyBox: { marginTop: 14, background: t.panel2, border: `1px solid ${t.border}`, borderRadius: 16, padding: 14 },
    helpText: { color: t.muted, lineHeight: 1.55, marginTop: 8 },
    primaryButton: { border: 0, borderRadius: 12, padding: "11px 16px", background: t.accent, color: "white", fontWeight: 900, cursor: "pointer" },
    secondaryButton: { border: `1px solid ${t.border}`, borderRadius: 12, padding: "10px 14px", background: t.panel, color: t.text, fontWeight: 800, cursor: "pointer" },
    ghostButton: { border: `1px solid ${t.border}`, borderRadius: 12, padding: "10px 14px", background: "transparent", color: t.text, fontWeight: 800, cursor: "pointer" },
    error: { background: t.dark ? "#450a0a" : "#fee2e2", color: t.dark ? "#fecaca" : "#991b1b", padding: 14, borderRadius: 14, border: `1px solid ${t.dark ? "#7f1d1d" : "#fecaca"}` },
    review: { background: t.soft, border: `1px solid ${t.border}`, color: t.text, padding: 16, borderRadius: 16, whiteSpace: "pre-wrap", lineHeight: 1.65 },
    metricsGrid: { display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(150px, 1fr))", gap: 12 },
    metricCard: { background: t.panel, border: `1px solid ${t.border}`, borderRadius: 16, padding: 14 },
    metricLabel: { display: "block", color: t.muted, fontSize: 12, fontWeight: 800, marginBottom: 6 },
    metricValue: { fontSize: 24, color: t.text },
    positive: { color: t.good },
    negative: { color: t.bad },
    muted: { color: t.muted },
    svg: { width: "100%", height: "auto", background: t.panel2, borderRadius: 14, border: `1px solid ${t.border}` },
    emptyChart: { height: 220, display: "grid", placeItems: "center", background: t.panel2, color: t.muted, borderRadius: 14, border: `1px dashed ${t.border}` },
    chartLegend: { color: t.muted, fontSize: 13 },
    twoColumns: { display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(320px, 1fr))", gap: 18 },
    auditRow: { display: "flex", justifyContent: "space-between", gap: 16, borderBottom: `1px solid ${t.border}`, padding: "10px 0", color: t.muted },
    warningList: { color: t.warnText, background: t.warnBg, border: `1px solid ${t.dark ? "#713f12" : "#fde68a"}`, borderRadius: 12, padding: "12px 18px", lineHeight: 1.5 },
    statsBlock: { borderTop: `1px solid ${t.border}`, paddingTop: 10, marginTop: 10 },
    statsGrid: { display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(110px, 1fr))", gap: 10 },
    tableWrap: { overflowX: "auto" },
    table: { width: "100%", borderCollapse: "collapse", fontSize: 13, color: t.text },
    emptyCell: { textAlign: "center", color: t.muted, padding: 20 },
    runList: { display: "flex", flexDirection: "column", gap: 8 },
    runButton: { display: "flex", justifyContent: "space-between", gap: 12, width: "100%", border: `1px solid ${t.border}`, background: t.panel2, color: t.text, borderRadius: 12, padding: 12, cursor: "pointer", textAlign: "left" },
    ideDock: {
      position: "fixed",
      top: 0,
      right: 0,
      bottom: 0,
      zIndex: 50,
      background: t.dark ? "#020617" : "#ffffff",
      borderLeft: `1px solid ${t.border}`,
      boxShadow: "-18px 0 42px rgba(15, 23, 42, .22)",
      display: "flex",
      flexDirection: "column",
      color: t.text,
    },
    ideHandle: {
      position: "absolute",
      left: -7,
      top: 0,
      bottom: 0,
      width: 14,
      cursor: "col-resize",
      background: "transparent",
    },
    ideHeader: { display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, padding: 14, borderBottom: `1px solid ${t.border}` },
    ideBody: { display: "flex", flexDirection: "column", gap: 12, padding: 14, minHeight: 0, flex: 1 },
    codeEditor: {
      flex: 1,
      minHeight: 420,
      resize: "none",
      border: `1px solid ${t.border}`,
      borderRadius: 12,
      padding: 14,
      background: t.dark ? "#020617" : "#0b1220",
      color: "#d1fae5",
      fontFamily: "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace",
      fontSize: 13,
      lineHeight: 1.55,
      tabSize: 4,
      outlineColor: t.accent,
    },
  };
}

export default function BacktesterPage() {
  const [dark, setDark] = useState(() => localStorage.getItem("stonksBacktesterTheme") === "dark");
  const t = useMemo(() => makeTheme(dark), [dark]);
  const styles = useMemo(() => makeStyles(t), [t]);

  const [strategies, setStrategies] = useState<StrategyInfo[]>(FALLBACK_STRATEGIES);
  const [runs, setRuns] = useState<RunListItem[]>([]);
  const [result, setResult] = useState<BacktestResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [aiLoading, setAiLoading] = useState(false);
  const [aiReview, setAiReview] = useState<string>("");

  const [symbols, setSymbols] = useState("TTWO, EA");
  const [strategyName, setStrategyName] = useState("mega_release_accumulate_down");
  const [paramsJson, setParamsJson] = useState(JSON.stringify(DEFAULT_MEGA_RELEASE_ACCUMULATE_PARAMS, null, 2));
  const [startDate, setStartDate] = useState("2013-01-01");
  const [endDate, setEndDate] = useState(todayIso());
  const [benchmarkSymbol, setBenchmarkSymbol] = useState("SPY");
  const [initialCapital, setInitialCapital] = useState(100000);
  const [rebalanceFrequency, setRebalanceFrequency] = useState("monthly");
  const [maxGrossExposure, setMaxGrossExposure] = useState(1);
  const [warmupDays, setWarmupDays] = useState(360);
  const [callsPerMinute, setCallsPerMinute] = useState(120);
  const [commission, setCommission] = useState(0);
  const [slippageBps, setSlippageBps] = useState(2);
  const [spreadBps, setSpreadBps] = useState(1);
  const [trainStart, setTrainStart] = useState("");
  const [trainEnd, setTrainEnd] = useState("");
  const [testStart, setTestStart] = useState("");
  const [testEnd, setTestEnd] = useState("");

  const [ideOpen, setIdeOpen] = useState(false);
  const [ideWidth, setIdeWidth] = useState(520);
  const [inlineCode, setInlineCode] = useState(DEFAULT_INLINE_CODE);
  const [inlineParamsJson, setInlineParamsJson] = useState(JSON.stringify({ lookback_days: 126, top_n: 3, min_price: 1.0 }, null, 2));

  const selectedStrategy = useMemo(
    () => strategies.find((strategy) => strategy.name === strategyName) ?? FALLBACK_STRATEGIES.find((x) => x.name === strategyName),
    [strategies, strategyName]
  );

  useEffect(() => {
    localStorage.setItem("stonksBacktesterTheme", dark ? "dark" : "light");
  }, [dark]);

  useEffect(() => {
    apiJson<{ strategies: StrategyInfo[] }>("/api/backtester/strategies")
      .then((data) => {
        const loaded = Array.isArray(data.strategies) && data.strategies.length > 0 ? data.strategies : FALLBACK_STRATEGIES;
        setStrategies(loaded);
        const current = loaded.find((x) => x.name === strategyName) ?? loaded[0];
        if (current && strategyName !== "custom_inline") setParamsJson(JSON.stringify(current.defaultParams ?? {}, null, 2));
        const inline = loaded.find((x) => x.name === "custom_inline");
        if (inline) {
          setInlineCode(extractDefaultCode(inline));
          setInlineParamsJson(JSON.stringify(extractDefaultInlineParams(inline), null, 2));
        }
      })
      .catch(() => {
        setStrategies(FALLBACK_STRATEGIES);
        setError("Could not load strategies from backend, so the UI is showing built-in fallback options. Check the /backtester/strategies route aliases.");
      });

    loadLatest();
    loadRuns();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const onStrategyChange = (name: string) => {
    setStrategyName(name);
    const strategy = strategies.find((x) => x.name === name) ?? FALLBACK_STRATEGIES.find((x) => x.name === name);
    if (name === "custom_inline") {
      setIdeOpen(true);
      setInlineCode((prev) => prev || extractDefaultCode(strategy));
      setInlineParamsJson(JSON.stringify(extractDefaultInlineParams(strategy), null, 2));
      return;
    }
    if (name === "mega_release_event_window" || name === "mega_release_accumulate_down") {
      setSymbols((prev) => prev.trim() ? prev : "TTWO, EA");
      setStartDate((prev) => prev && prev < "2014-01-01" ? prev : "2013-01-01");
      setWarmupDays((prev) => Math.max(Number(prev) || 0, 360));
    }
    if (name === "mistaken_ticker_day_before_after") {
      setSymbols((prev) => prev.trim() ? prev : "SIGL, ZOOM, TWTRQ, CMGR");
      setStartDate((prev) => prev && prev < "2013-01-01" ? prev : "2013-01-01");
      setWarmupDays((prev) => Math.max(Number(prev) || 0, 30));
    }
    setParamsJson(JSON.stringify(strategy?.defaultParams ?? {}, null, 2));
  };

  const openIde = () => {
    setStrategyName("custom_inline");
    setIdeOpen(true);
    const inline = strategies.find((x) => x.name === "custom_inline") ?? FALLBACK_STRATEGIES.find((x) => x.name === "custom_inline");
    if (!inlineCode.trim()) setInlineCode(extractDefaultCode(inline));
  };

  const startResize = (event: ReactMouseEvent<HTMLDivElement>) => {
    event.preventDefault();
    const onMove = (move: MouseEvent) => {
      const maxWidth = Math.floor(window.innerWidth * 0.82);
      const nextWidth = Math.min(maxWidth, Math.max(360, window.innerWidth - move.clientX));
      setIdeWidth(nextWidth);
    };
    const onUp = () => {
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
    };
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
  };

  const loadRuns = async () => {
    try {
      const data = await apiJson<{ runs: RunListItem[] }>("/api/backtester/runs?limit=20");
      setRuns(data.runs ?? []);
    } catch {
      // not fatal
    }
  };

  const loadLatest = async () => {
    try {
      const data = await apiJson<RunEnvelope>("/api/backtester/runs/latest");
      if (data.run?.result) setResult(data.run.result);
      if (data.run?.error) setError(data.run.error);
    } catch {
      // not fatal
    }
  };

  const loadRun = async (runId: string) => {
    setError(null);
    try {
      const data = await apiJson<RunEnvelope>(`/api/backtester/runs/${runId}`);
      if (data.run?.result) setResult(data.run.result);
      if (data.run?.error) setError(data.run.error);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load run");
    }
  };

  const buildStrategyParams = () => {
    if (strategyName === "custom_inline") {
      let inlineParams: Record<string, unknown> = {};
      try {
        inlineParams = inlineParamsJson.trim() ? JSON.parse(inlineParamsJson) : {};
      } catch {
        throw new Error("Inline strategy params must be valid JSON.");
      }
      return {
        code: inlineCode,
        params: inlineParams,
        warmup_days: Number(warmupDays) || 260,
      };
    }

    try {
      const parsed = paramsJson.trim() ? JSON.parse(paramsJson) : {};
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
        throw new Error("Strategy params JSON must be an object.");
      }
      return withFallbackEvents(strategyName, parsed as Record<string, unknown>, selectedStrategy);
    } catch (err) {
      if (err instanceof Error && err.message.includes("Strategy params JSON must")) throw err;
      throw new Error("Strategy params must be valid JSON.");
    }
  };

  const applyDefaultSplit = () => {
    const split = defaultSplit(startDate, endDate);
    setTrainStart(split.trainStart);
    setTrainEnd(split.trainEnd);
    setTestStart(split.testStart);
    setTestEnd(split.testEnd);
  };

  const runBacktest = async (event: FormEvent) => {
    event.preventDefault();
    setLoading(true);
    setError(null);
    setAiReview("");

    try {
      const strategyParams = buildStrategyParams();
      const eventSymbols = isEventStrategyName(strategyName) ? deriveSymbolsFromEvents(strategyParams) : [];
      const payload = {
        symbols: eventSymbols.length > 0 ? eventSymbols : splitSymbols(symbols),
        strategy_name: strategyName,
        strategy_params: strategyParams,
        start_date: startDate,
        end_date: endDate,
        benchmark_symbol: benchmarkSymbol.toUpperCase().trim() || "SPY",
        initial_capital: Number(initialCapital),
        rebalance_frequency: rebalanceFrequency,
        calls_per_minute: Number(callsPerMinute),
        max_gross_exposure: Number(maxGrossExposure),
        warmup_days: Number(warmupDays) || null,
        cost_model: {
          commission_per_order: Number(commission),
          slippage_bps: Number(slippageBps),
          spread_bps: Number(spreadBps),
        },
        validation: {
          train_start: trainStart || null,
          train_end: trainEnd || null,
          test_start: testStart || null,
          test_end: testEnd || null,
          holdout_locked: true,
        },
      };

      const data = await apiJson<BacktestResult>("/api/backtester/run", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      setResult(data);
      await loadRuns();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Backtest failed");
    } finally {
      setLoading(false);
    }
  };

  const wipeRuns = async () => {
    if (!window.confirm("Delete saved backtest runs? Cached market data remains intact.")) return;
    setError(null);
    try {
      await apiFetch("/api/backtester/runs", { method: "DELETE" });
      setRuns([]);
      setResult(null);
      setAiReview("");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to delete runs");
    }
  };

  const analyzeLatest = async () => {
    setAiLoading(true);
    setError(null);
    setAiReview("");
    try {
      const data = await apiJson<AiReview>("/api/backtester/runs/latest/analyze", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question: "Critique this strategy and result. Focus on leakage, overfitting, robustness, benchmark quality, and the next experiments to run." }),
      });
      setAiReview(data.review || data.error || data.detail || "No review text returned.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "OpenAI review failed");
    } finally {
      setAiLoading(false);
    }
  };

  const metrics = result?.metrics ?? {};
  const validation = result?.validation;

  return (
    <div style={{ ...styles.page, paddingRight: ideOpen ? Math.min(ideWidth, 620) + 18 : 0 }}>
      <section style={styles.hero}>
        <div>
          <p style={styles.eyebrow}>Stonks research core</p>
          <h1 style={styles.title}>Event-dislocation backtester</h1>
          <p style={styles.subtitle}>
            Strategies are plug-ins. The new mega-release study tests whether stocks usually spike before trailers,
            right before launch, after launch, or during earlier hype/fade windows.
          </p>
        </div>
        <div style={styles.heroBadge}>
          <strong>v0 boundary</strong>
          <span>signal close t-1 → execute close t</span>
          <div style={styles.heroActions}>
            <button type="button" onClick={openIde} style={styles.secondaryButton}>Open IDE</button>
            <button type="button" onClick={() => setDark((x) => !x)} style={styles.secondaryButton}>
              {dark ? "Light" : "Dark"}
            </button>
          </div>
        </div>
      </section>

      {error && <div style={styles.error}>{error}</div>}

      <form onSubmit={runBacktest} style={styles.mainGrid}>
        <section style={styles.panel}>
          <div style={styles.sectionHeader}>
            <h2 style={styles.sectionTitle}>Run setup</h2>
            <button type="submit" disabled={loading} style={styles.primaryButton}>
              {loading ? "Running..." : "Run"}
            </button>
          </div>
          <p style={styles.helpText}>The strategy sees data through signal date. Orders execute on the next bar.</p>

          <div style={styles.grid}>
            <Field styles={styles} label="Symbols" value={symbols} onChange={setSymbols} />
            <Select styles={styles} label="Strategy" value={strategyName} onChange={onStrategyChange} options={strategies.map((s) => ({ label: s.name, value: s.name }))} />
            <Field styles={styles} label="Start" type="date" value={startDate} onChange={setStartDate} />
            <Field styles={styles} label="End" type="date" value={endDate} onChange={setEndDate} />
            <Field styles={styles} label="Benchmark" value={benchmarkSymbol} onChange={setBenchmarkSymbol} />
            <Field styles={styles} label="Initial capital" type="number" value={initialCapital} onChange={(v) => setInitialCapital(Number(v))} />
            <Select styles={styles} label="Rebalance" value={rebalanceFrequency} onChange={setRebalanceFrequency} options={["daily", "weekly", "monthly", "quarterly"].map((x) => ({ label: x, value: x }))} />
            <Field styles={styles} label="Max gross exposure" type="number" value={maxGrossExposure} onChange={(v) => setMaxGrossExposure(Number(v))} />
            <Field styles={styles} label="Warmup days" type="number" value={warmupDays} onChange={(v) => setWarmupDays(Number(v))} />
            <Field styles={styles} label="Calls/min" type="number" value={callsPerMinute} onChange={(v) => setCallsPerMinute(Number(v))} />
            <Field styles={styles} label="Commission/order" type="number" value={commission} onChange={(v) => setCommission(Number(v))} />
            <Field styles={styles} label="Slippage bps" type="number" value={slippageBps} onChange={(v) => setSlippageBps(Number(v))} />
            <Field styles={styles} label="Spread bps" type="number" value={spreadBps} onChange={(v) => setSpreadBps(Number(v))} />
          </div>

          <div style={styles.strategyBox}>
            <div style={styles.sectionHeader}>
              <div>
                <strong>{selectedStrategy?.name ?? strategyName}</strong>
                <p style={styles.helpText}>{selectedStrategy?.description}</p>
                {isEventStrategyName(strategyName) && (
                  <p style={styles.helpText}>For event strategies, the backend derives the universe from strategy_params.events. The Symbols box is only a fallback if the events list is empty.</p>
                )}
              </div>
              <button type="button" onClick={openIde} style={styles.ghostButton}>Code strategy</button>
            </div>

            {strategyName !== "custom_inline" ? (
              <>
                <label style={styles.label}>Strategy params JSON</label>
                <textarea value={paramsJson} onChange={(event) => setParamsJson(event.target.value)} style={styles.textarea} rows={8} />
              </>
            ) : (
              <p style={styles.helpText}>Custom inline strategy is active. Edit code and params in the right-side IDE.</p>
            )}
          </div>
        </section>

        <section style={styles.panel}>
          <h2 style={styles.sectionTitle}>Validation protocol</h2>
          <p style={styles.helpText}>
            Decide this before iterating. The run stores the split, so later results are auditable.
          </p>
          <div style={styles.gridTwo}>
            <Field styles={styles} label="Train start" type="date" value={trainStart} onChange={setTrainStart} />
            <Field styles={styles} label="Train end" type="date" value={trainEnd} onChange={setTrainEnd} />
            <Field styles={styles} label="Holdout start" type="date" value={testStart} onChange={setTestStart} />
            <Field styles={styles} label="Holdout end" type="date" value={testEnd} onChange={setTestEnd} />
          </div>

          <div style={{ marginTop: 12, display: "flex", gap: 10, flexWrap: "wrap" }}>
            <button type="button" onClick={applyDefaultSplit} style={styles.ghostButton}>Auto split train/holdout</button>
            <button type="button" onClick={() => { setTrainStart(""); setTrainEnd(""); setTestStart(""); setTestEnd(""); }} style={styles.ghostButton}>Clear split</button>
          </div>

          <div style={{ marginTop: 18, display: "flex", gap: 10, flexWrap: "wrap" }}>
            <button type="button" onClick={analyzeLatest} disabled={aiLoading} style={styles.secondaryButton}>
              {aiLoading ? "Reviewing..." : "OpenAI review"}
            </button>
            <button type="button" onClick={loadLatest} style={styles.secondaryButton}>Reload latest</button>
          </div>
          {aiReview && <div style={{ ...styles.review, marginTop: 14 }}>{aiReview}</div>}
        </section>
      </form>

      <section style={styles.metricsGrid}>
        <Metric styles={styles} label="Total return" value={fmtPct(metrics.totalReturnPct)} color={metricColor(metrics.totalReturnPct, styles)} />
        <Metric styles={styles} label="CAGR" value={fmtPct(metrics.cagrPct)} color={metricColor(metrics.cagrPct, styles)} />
        <Metric styles={styles} label="Sharpe" value={fmt(metrics.sharpe, 2)} />
        <Metric styles={styles} label="Max drawdown" value={fmtPct(metrics.maxDrawdownPct)} color={metricColor(metrics.maxDrawdownPct, styles)} />
        <Metric styles={styles} label="Excess vs benchmark" value={fmtPct(metrics.excessTotalReturnPct)} color={metricColor(metrics.excessTotalReturnPct, styles)} />
        <Metric styles={styles} label="Costs" value={`$${fmt(metrics.totalCosts, 2)}`} />
        <Metric styles={styles} label="Orders" value={fmt(metrics.orders, 0)} />
        <Metric styles={styles} label="Turnover" value={fmt(metrics.turnover, 2)} />
      </section>

      <section style={styles.panel}>
        <div style={styles.sectionHeader}>
          <h2 style={styles.sectionTitle}>Equity curve</h2>
          <span style={styles.chartLegend}>blue=strategy · dashed=benchmark</span>
        </div>
        <MiniLineChart styles={styles} theme={t} data={result?.equityCurve ?? []} benchmark={result?.benchmarkCurve} />
      </section>

      <EventStudyPanel styles={styles} result={result} />

      <section style={styles.twoColumns}>
        <div style={styles.panel}>
          <h2 style={styles.sectionTitle}>Data audit</h2>
          <AuditRow styles={styles} label="Loaded symbols" value={(result?.audit?.symbols_loaded ?? []).join(", ") || "—"} />
          <AuditRow styles={styles} label="Missing symbols" value={(result?.audit?.missing_symbols ?? []).join(", ") || "—"} />
          <AuditRow styles={styles} label="Source" value={result?.audit?.source ?? "—"} />
          <AuditRow styles={styles} label="API calls" value={fmt(result?.audit?.api_calls, 0)} />
          <AuditRow styles={styles} label="Cache hits" value={fmt(result?.audit?.cache_hits, 0)} />
          <AuditRow styles={styles} label="PIT boundary" value={result?.audit?.pointInTimeBoundary ?? "—"} />
          {(result?.warnings ?? []).length > 0 && (
            <ul style={styles.warningList}>
              {(result?.warnings ?? []).map((warning) => <li key={warning}>{warning}</li>)}
            </ul>
          )}
        </div>

        <div style={styles.panel}>
          <h2 style={styles.sectionTitle}>Train / holdout</h2>
          <StatsBlock styles={styles} title="Train" stats={validation?.trainStats} />
          <StatsBlock styles={styles} title="Holdout" stats={validation?.holdoutStats} />
        </div>
      </section>

      <section style={styles.panel}>
        <div style={styles.sectionHeader}>
          <h2 style={styles.sectionTitle}>Recent orders</h2>
          <button type="button" onClick={wipeRuns} style={styles.secondaryButton}>Delete saved runs</button>
        </div>
        <div style={styles.tableWrap}>
          <table style={styles.table}>
            <thead>
              <tr>
                <th>Date</th>
                <th>Signal date</th>
                <th>Symbol</th>
                <th>Notional</th>
                <th>Price</th>
                <th>Cost</th>
                <th>Target weight</th>
              </tr>
            </thead>
            <tbody>
              {(result?.orders ?? []).slice(-80).reverse().map((order, idx) => (
                <tr key={`${order.date}-${order.symbol}-${idx}`}>
                  <td>{order.date}</td>
                  <td>{order.signalDate}</td>
                  <td><strong>{order.symbol}</strong></td>
                  <td style={Number(order.notional) >= 0 ? styles.positive : styles.negative}>{fmt(order.notional, 2)}</td>
                  <td>{fmt(order.price, 2)}</td>
                  <td>{fmt(order.cost, 4)}</td>
                  <td>{fmtPct((order.targetWeight ?? 0) * 100, 2)}</td>
                </tr>
              ))}
              {(!result?.orders || result.orders.length === 0) && (
                <tr><td colSpan={7} style={styles.emptyCell}>No orders yet.</td></tr>
              )}
            </tbody>
          </table>
        </div>
      </section>

      <section style={styles.panel}>
        <h2 style={styles.sectionTitle}>Saved runs</h2>
        <div style={styles.runList}>
          {runs.map((run) => (
            <button key={run.run_id} type="button" onClick={() => loadRun(run.run_id)} style={styles.runButton}>
              <span><strong>{run.strategy_name}</strong> · {run.created_at.slice(0, 19)}</span>
              <span>{run.status}</span>
            </button>
          ))}
          {runs.length === 0 && <p style={styles.helpText}>No saved runs yet.</p>}
        </div>
      </section>

      {ideOpen && (
        <aside style={{ ...styles.ideDock, width: ideWidth }}>
          <div style={styles.ideHandle} onMouseDown={startResize} title="Drag to resize" />
          <div style={styles.ideHeader}>
            <div>
              <strong>Strategy IDE</strong>
              <div style={{ color: t.muted, fontSize: 12 }}>Define generate_weights(data, params)</div>
            </div>
            <div style={{ display: "flex", gap: 8 }}>
              <button type="button" onClick={() => setStrategyName("custom_inline")} style={styles.secondaryButton}>Use this</button>
              <button type="button" onClick={() => setIdeOpen(false)} style={styles.secondaryButton}>Close</button>
            </div>
          </div>
          <div style={styles.ideBody}>
            <label style={styles.field}>
              <span style={styles.label}>Inline params JSON</span>
              <textarea
                value={inlineParamsJson}
                onChange={(event) => setInlineParamsJson(event.target.value)}
                style={{ ...styles.textarea, minHeight: 100 }}
                rows={5}
              />
            </label>
            <label style={{ ...styles.field, flex: 1, minHeight: 0 }}>
              <span style={styles.label}>strategy.py</span>
              <textarea
                value={inlineCode}
                onChange={(event) => setInlineCode(event.target.value)}
                spellCheck={false}
                style={styles.codeEditor}
              />
            </label>
            <p style={{ ...styles.helpText, margin: 0 }}>
              This executes Python on your backend. Keep this private; never expose inline execution to untrusted users.
            </p>
          </div>
        </aside>
      )}
    </div>
  );
}

function metricColor(value: unknown, styles: Record<string, CSSProperties>) {
  if (typeof value !== "number" || !Number.isFinite(value)) return styles.muted;
  if (value > 0) return styles.positive;
  if (value < 0) return styles.negative;
  return styles.muted;
}

function Field({
  styles,
  label,
  value,
  onChange,
  type = "text",
}: {
  styles: Record<string, CSSProperties>;
  label: string;
  value: string | number;
  onChange: (value: string) => void;
  type?: string;
}) {
  return (
    <label style={styles.field}>
      <span style={styles.label}>{label}</span>
      <input type={type} value={value} onChange={(event) => onChange(event.target.value)} style={styles.input} />
    </label>
  );
}

function Select({
  styles,
  label,
  value,
  onChange,
  options,
}: {
  styles: Record<string, CSSProperties>;
  label: string;
  value: string;
  onChange: (value: string) => void;
  options: Array<{ label: string; value: string }>;
}) {
  const safeOptions = options.length > 0 ? options : FALLBACK_STRATEGIES.map((s) => ({ label: s.name, value: s.name }));
  return (
    <label style={styles.field}>
      <span style={styles.label}>{label}</span>
      <select value={value} onChange={(event) => onChange(event.target.value)} style={styles.input}>
        {safeOptions.map((option) => <option key={option.value} value={option.value}>{option.label}</option>)}
      </select>
    </label>
  );
}

function Metric({
  styles,
  label,
  value,
  color,
}: {
  styles: Record<string, CSSProperties>;
  label: string;
  value: string;
  color?: CSSProperties;
}) {
  return (
    <div style={styles.metricCard}>
      <span style={styles.metricLabel}>{label}</span>
      <strong style={{ ...styles.metricValue, ...(color ?? {}) }}>{value}</strong>
    </div>
  );
}

function AuditRow({ styles, label, value }: { styles: Record<string, CSSProperties>; label: string; value: string | number }) {
  return (
    <div style={styles.auditRow}>
      <span>{label}</span>
      <strong>{value}</strong>
    </div>
  );
}

function StatsBlock({
  styles,
  title,
  stats,
}: {
  styles: Record<string, CSSProperties>;
  title: string;
  stats?: Record<string, number | string | null> | null;
}) {
  return (
    <div style={styles.statsBlock}>
      <h3>{title}</h3>
      {!stats ? (
        <p style={styles.helpText}>No split selected or no rows inside this window.</p>
      ) : (
        <div style={styles.statsGrid}>
          <Metric styles={styles} label="Total" value={fmtPct(stats.totalReturnPct)} color={metricColor(stats.totalReturnPct, styles)} />
          <Metric styles={styles} label="CAGR" value={fmtPct(stats.cagrPct)} color={metricColor(stats.cagrPct, styles)} />
          <Metric styles={styles} label="Sharpe" value={fmt(stats.sharpe, 2)} />
          <Metric styles={styles} label="Drawdown" value={fmtPct(stats.maxDrawdownPct)} color={metricColor(stats.maxDrawdownPct, styles)} />
        </div>
      )}
    </div>
  );
}

function numeric(value: unknown) {
  if (typeof value === "number" && Number.isFinite(value)) return value;
  if (typeof value === "string" && value.trim() !== "") {
    const parsed = Number(value);
    return Number.isFinite(parsed) ? parsed : null;
  }
  return null;
}

function cell(value: unknown) {
  if (value === null || value === undefined || value === "") return "—";
  if (typeof value === "number" && Number.isFinite(value)) return value.toFixed(2);
  return String(value);
}

function pctCell(value: unknown) {
  const n = numeric(value);
  return n === null ? "—" : fmtPct(n, 2);
}

function compactCell(value: unknown) {
  const n = numeric(value);
  if (n !== null) return Number.isInteger(n) ? String(n) : n.toFixed(2);
  return cell(value);
}

type StudyColumn = {
  key: string;
  label: string;
  kind?: "text" | "number" | "pct";
};

function StudyTable({
  styles,
  title,
  rows,
  columns,
  limit = 12,
}: {
  styles: Record<string, CSSProperties>;
  title: string;
  rows?: EventStudySummaryRow[];
  columns: StudyColumn[];
  limit?: number;
}) {
  const visible = (rows ?? []).slice(0, limit);
  return (
    <div style={{ marginTop: 18 }}>
      <h3 style={{ margin: "0 0 10px" }}>{title}</h3>
      <div style={styles.tableWrap}>
        <table style={styles.table}>
          <thead>
            <tr>
              {columns.map((column) => <th key={column.key}>{column.label}</th>)}
            </tr>
          </thead>
          <tbody>
            {visible.map((row, idx) => (
              <tr key={`${title}-${idx}`}>
                {columns.map((column) => {
                  const value = row[column.key];
                  const rendered = column.kind === "pct" ? pctCell(value) : column.kind === "number" ? compactCell(value) : cell(value);
                  return <td key={column.key}>{rendered}</td>;
                })}
              </tr>
            ))}
            {visible.length === 0 && <tr><td colSpan={columns.length} style={styles.emptyCell}>No rows for this section.</td></tr>}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function EventStudyPanel({ styles, result }: { styles: Record<string, CSSProperties>; result: BacktestResult | null }) {
  const study = result?.eventStudy;
  if (!study) return null;

  const strategyName = result?.strategy?.name ?? "";
  const isMistakenTicker = strategyName === "mistaken_ticker_day_before_after";
  const isAccumulation = strategyName === "mega_release_accumulate_down";
  const title = isMistakenTicker
    ? "Mistaken ticker event strategy"
    : isAccumulation
      ? "Mega-release hype-harvest strategy"
      : "Mega-release timing study";
  const description = isMistakenTicker
    ? "This simulates the ticker-name confusion trade: buy the mistaken ticker at T-1 close, then sell at T+1 close."
    : isAccumulation
      ? "This simulates the improved release-cycle idea: enter months before a known event, add only on controlled dips, then harvest the pre-release hype window before launch/review risk."
      : "This is the answer to “where does the price usually spike?” It compares event-relative windows like T-20→T, T-5→T-1, event day, and post-release drift, then summarizes the strongest pre-event spike windows.";

  return (
    <section style={styles.panel}>
      <div style={styles.sectionHeader}>
        <div>
          <h2 style={styles.sectionTitle}>{title}</h2>
          <p style={styles.helpText}>{description}</p>
        </div>
      </div>

      {study.hypothesis && <div style={styles.review}>{study.hypothesis}</div>}

      <section style={styles.metricsGrid}>
        <Metric styles={styles} label="Events analyzed" value={fmt(result?.metrics?.eventsAnalyzed, 0)} />
        <Metric styles={styles} label="Best avg window" value={pctCell(result?.metrics?.bestAvgReturnPct)} color={metricColor(numeric(result?.metrics?.bestAvgReturnPct), styles)} />
        <Metric styles={styles} label="Best median" value={pctCell(result?.metrics?.bestMedianReturnPct)} color={metricColor(numeric(result?.metrics?.bestMedianReturnPct), styles)} />
        <Metric styles={styles} label="Best win rate" value={pctCell(result?.metrics?.bestWinRatePct)} />
        <Metric styles={styles} label="Best window" value={cell(result?.metrics?.bestWindow)} />
        {isAccumulation ? (
          <>
            <Metric styles={styles} label="Avg buys/event" value={cell(result?.metrics?.avgBuysPerEvent)} />
            <Metric styles={styles} label="Selected exit" value={`T${cell(result?.metrics?.selectedExitOffset)}`} />
            <Metric styles={styles} label="Profit exits" value={cell(result?.metrics?.takeProfitExits)} />
          </>
        ) : (
          <Metric styles={styles} label="Avg spike starts" value={`${cell(result?.metrics?.avgBestSpikeDaysBefore)} trading days before`} />
        )}
      </section>

      <div style={styles.twoColumns}>
        <StudyTable
          styles={styles}
          title="Best entry/exit windows"
          rows={study.bestWindowStats}
          columns={[
            { key: "windowType", label: "Type" },
            { key: "windowLabel", label: "Window" },
            { key: "count", label: "N", kind: "number" },
            { key: "avgReturnPct", label: "Avg", kind: "pct" },
            { key: "medianReturnPct", label: "Median", kind: "pct" },
            { key: "winRatePct", label: "Win", kind: "pct" },
            { key: "avgExcessReturnPct", label: "Excess", kind: "pct" },
          ]}
        />

        {(study.selectionWindowStats ?? []).length > 0 && (
          <StudyTable
            styles={styles}
            title="Window selection stats"
            rows={study.selectionWindowStats}
            columns={[
              { key: "windowType", label: "Type" },
              { key: "windowLabel", label: "Window" },
              { key: "count", label: "N", kind: "number" },
              { key: "avgReturnPct", label: "Avg", kind: "pct" },
              { key: "medianReturnPct", label: "Median", kind: "pct" },
              { key: "winRatePct", label: "Win", kind: "pct" },
            ]}
          />
        )}

        <StudyTable
          styles={styles}
          title="Best pre-event spike timing"
          rows={study.spikeSummary}
          columns={[
            { key: "horizonDays", label: "Spike horizon", kind: "number" },
            { key: "count", label: "N", kind: "number" },
            { key: "avgBestSpikeReturnPct", label: "Avg best spike", kind: "pct" },
            { key: "medianBestSpikeReturnPct", label: "Median", kind: "pct" },
            { key: "avgDaysBeforeStart", label: "Avg start T-", kind: "number" },
            { key: "avgDaysBeforeEnd", label: "Avg end T-", kind: "number" },
          ]}
        />
      </div>

      <StudyTable
        styles={styles}
        title="Most intense windows per trading day"
        rows={study.intensityWindowStats}
        columns={[
          { key: "windowType", label: "Type" },
          { key: "windowLabel", label: "Window" },
          { key: "tradingDaysHeld", label: "Days", kind: "number" },
          { key: "count", label: "N", kind: "number" },
          { key: "avgReturnPct", label: "Avg", kind: "pct" },
          { key: "avgReturnPerDayPct", label: "Avg/day", kind: "pct" },
          { key: "winRatePct", label: "Win", kind: "pct" },
        ]}
        limit={14}
      />

      <div style={styles.twoColumns}>
        <StudyTable
          styles={styles}
          title="Calendar buckets around event"
          rows={study.bucketStats}
          columns={[
            { key: "bucket", label: "Bucket" },
            { key: "count", label: "N", kind: "number" },
            { key: "avgReturnPct", label: "Avg", kind: "pct" },
            { key: "medianReturnPct", label: "Median", kind: "pct" },
            { key: "winRatePct", label: "Win", kind: "pct" },
            { key: "avgExcessReturnPct", label: "Excess", kind: "pct" },
          ]}
        />

        <StudyTable
          styles={styles}
          title="Trigger type × window"
          rows={study.eventTypeStats}
          columns={[
            { key: "eventType", label: "Trigger" },
            { key: "windowType", label: "Type" },
            { key: "windowLabel", label: "Window" },
            { key: "count", label: "N", kind: "number" },
            { key: "avgReturnPct", label: "Avg", kind: "pct" },
            { key: "winRatePct", label: "Win", kind: "pct" },
          ]}
        />
      </div>

      <StudyTable
        styles={styles}
        title="Best spike by individual event"
        rows={study.bestSpikeByEvent}
        columns={[
          { key: "symbol", label: "Symbol" },
          { key: "eventType", label: "Trigger" },
          { key: "eventName", label: "Event" },
          { key: "horizonDays", label: "Horizon", kind: "number" },
          { key: "daysBeforeStart", label: "Start T-", kind: "number" },
          { key: "daysBeforeEnd", label: "End T-", kind: "number" },
          { key: "returnPct", label: "Spike", kind: "pct" },
          { key: "startDate", label: "Start" },
          { key: "endDate", label: "End" },
        ]}
        limit={20}
      />

      <StudyTable
        styles={styles}
        title="Simulated event trades"
        rows={study.sampleTrades}
        columns={[
          { key: "symbol", label: "Symbol" },
          { key: "eventType", label: "Trigger" },
          { key: "eventName", label: "Event" },
          { key: "entryDate", label: "Entry" },
          { key: "exitDate", label: "Exit" },
          { key: "exitReason", label: "Exit reason" },
          { key: "buyCount", label: "Buys", kind: "number" },
          { key: "buyNotional", label: "Bought", kind: "number" },
          { key: "entryPrice", label: "Avg entry", kind: "number" },
          { key: "exitPrice", label: "Exit px", kind: "number" },
          { key: "returnPct", label: "Return", kind: "pct" },
          { key: "excessReturnPct", label: "Excess", kind: "pct" },
        ]}
        limit={40}
      />

      <StudyTable
        styles={styles}
        title="Events included"
        rows={study.events}
        columns={[
          { key: "symbol", label: "Symbol" },
          { key: "eventType", label: "Trigger" },
          { key: "eventName", label: "Event" },
          { key: "eventDate", label: "Event date" },
          { key: "tradingDate", label: "Trading date" },
          { key: "knownDate", label: "Known" },
          { key: "knownEligibleDate", label: "Eligible" },
          { key: "entryDate", label: "Entry" },
          { key: "exitDate", label: "Exit" },
          { key: "plannedExitOffset", label: "Exit T", kind: "number" },
          { key: "stopNewBuysOffset", label: "Stop buys T", kind: "number" },
          { key: "eventDayReturnPct", label: "Event day", kind: "pct" },
          { key: "nextDayReturnPct", label: "Next day", kind: "pct" },
          { key: "materialityScore", label: "Materiality", kind: "number" },
        ]}
        limit={40}
      />
    </section>
  );
}

function MiniLineChart({
  styles,
  theme,
  data,
  benchmark,
}: {
  styles: Record<string, CSSProperties>;
  theme: Theme;
  data: EquityPoint[];
  benchmark?: EquityPoint[];
}) {
  const width = 900;
  const height = 260;
  const padding = 28;

  const series = data.map((point, idx) => ({ x: idx, y: point.equity }));
  const benchmarkSeries = (benchmark ?? []).map((point, idx) => ({ x: idx, y: point.equity }));
  const combined = [...series, ...benchmarkSeries];
  if (series.length < 2 || combined.length < 2) {
    return <div style={styles.emptyChart}>Run a backtest to draw the equity curve.</div>;
  }
  const minY = Math.min(...combined.map((p) => p.y));
  const maxY = Math.max(...combined.map((p) => p.y));
  const yRange = maxY - minY || 1;
  const maxX = Math.max(series.length - 1, benchmarkSeries.length - 1, 1);
  const toX = (x: number) => padding + (x / maxX) * (width - padding * 2);
  const toY = (y: number) => height - padding - ((y - minY) / yRange) * (height - padding * 2);
  const path = (points: Array<{ x: number; y: number }>) =>
    points.map((p, idx) => `${idx === 0 ? "M" : "L"}${toX(p.x).toFixed(2)},${toY(p.y).toFixed(2)}`).join(" ");

  return (
    <svg viewBox={`0 0 ${width} ${height}`} style={styles.svg} role="img" aria-label="Equity curve">
      <line x1={padding} y1={height - padding} x2={width - padding} y2={height - padding} stroke={theme.border} />
      <line x1={padding} y1={padding} x2={padding} y2={height - padding} stroke={theme.border} />
      <path d={path(series)} fill="none" stroke={theme.accent} strokeWidth="3" />
      {benchmarkSeries.length > 1 && <path d={path(benchmarkSeries)} fill="none" stroke={theme.muted} strokeWidth="2" strokeDasharray="6 6" />}
      <text x={padding} y={18} fill={theme.muted} fontSize="12">${Math.round(maxY).toLocaleString()}</text>
      <text x={padding} y={height - 8} fill={theme.muted} fontSize="12">${Math.round(minY).toLocaleString()}</text>
      <text x={width - 170} y={18} fill={theme.accent} fontSize="12">Strategy</text>
      <text x={width - 100} y={18} fill={theme.muted} fontSize="12">Benchmark</text>
    </svg>
  );
}
