import { Link } from "react-router-dom";
import { useEffect, useState } from "react";
import type { CSSProperties, ReactNode } from "react";

const API_BASE = import.meta.env.VITE_API_BASE_URL ?? "";

type Profile = {
  name?: string;
  account_number?: string;
  classification?: string;
  status?: string;
  type?: string;
  account?: Record<string, unknown>;
};

type Balances = {
  total_equity?: number;
  market_value?: number;
  long_market_value?: number;
  short_market_value?: number;
  total_cash?: number;
  cash?: { cash_available?: number };
  cash_available?: number;
  open_pl?: number;
};

type PortfolioItem = { ticker: string; note: string };

type PositionReview = {
  status?: "hold" | "watch" | "sell";
  rule_status?: "hold" | "watch" | "sell";
  ai_status?: "hold" | "watch" | "sell";
  confidence?: "low" | "medium" | "high";
  summary?: string;
  reasons?: string[];
  watch_items?: string[];
  sell_triggers?: string[];
  reviewed_at?: string;
  pl_pct?: number;
};

type Position = {
  symbol: string;
  quantity: number;
  cost_basis: number;
  avg_cost: number;
  current_price: number;
  market_value: number;
  unrealized_pl: number;
  date_acquired?: string;
  review?: PositionReview | null;
};

function money(value?: number) {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  return new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" }).format(value);
}

function percent(value?: number) {
  if (value === undefined || value === null || Number.isNaN(value)) return "—";
  return `${(value * 100).toFixed(2)}%`;
}

async function fetchJson(path: string) {
  const response = await fetch(`${API_BASE}${path}`);
  if (!response.ok) {
    const text = await response.text().catch(() => "");
    throw new Error(`${path} failed: HTTP ${response.status} ${text.slice(0, 160)}`);
  }
  return response.json();
}

export default function PortfolioPage() {
  const [profile, setProfile] = useState<Profile | null>(null);
  const [balances, setBalances] = useState<Balances | null>(null);
  const [positions, setPositions] = useState<Position[]>([]);
  const [items, setWatchlist] = useState<PortfolioItem[]>([
    { ticker: "AAPL", note: "Watchlist only" },
    { ticker: "SPY", note: "Benchmark reference" },
  ]);
  const [newTicker, setNewTicker] = useState("");
  const [loading, setLoading] = useState(true);
  const [reviewRefreshing, setReviewRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadAccountData = async () => {
    const [profileData, balancesData, positionsData] = await Promise.all([
      fetchJson("/api/profile"),
      fetchJson("/api/balances"),
      fetchJson("/api/positions/enriched"),
    ]);

    const p = profileData.profile ?? profileData;
    const rawAccount = p.account ?? {};
    const account = Array.isArray(rawAccount) ? (rawAccount[0] ?? {}) : rawAccount;
    setProfile({
      name: p.name,
      account_number: account.account_number,
      classification: account.classification,
      status: account.status,
      type: account.type,
      account,
    });

    const b = balancesData.balances ?? balancesData;
    setBalances({
      total_equity: Number(b.total_equity ?? 0),
      market_value: Number(b.market_value ?? 0),
      long_market_value: Number(b.long_market_value ?? 0),
      short_market_value: Number(b.short_market_value ?? 0),
      total_cash: Number(b.total_cash ?? 0),
      cash_available: Number(b.cash?.cash_available ?? b.cash_available ?? 0),
      open_pl: Number(b.open_pl ?? 0),
    });

    setPositions(positionsData.positions ?? []);
  };

  const refreshPortfolioReviews = async () => {
    try {
      setReviewRefreshing(true);
      setError(null);
      const response = await fetch(`${API_BASE}/api/portfolio/reviews/run?force=true`, { method: "POST" });
      if (!response.ok) throw new Error(`Review refresh failed: ${response.status}`);
      await loadAccountData();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Review refresh failed");
    } finally {
      setReviewRefreshing(false);
    }
  };

  useEffect(() => {
    async function load() {
      try {
        setLoading(true);
        setError(null);
        await loadAccountData();
      } catch (err) {
        setError(err instanceof Error ? err.message : "Something went wrong");
      } finally {
        setLoading(false);
      }
    }
    load();
  }, []);

  const addTicker = () => {
    const trimmed = newTicker.trim().toUpperCase();
    if (!trimmed) return;
    setWatchlist((prev) => (prev.some((item) => item.ticker === trimmed) ? prev : [...prev, { ticker: trimmed, note: "" }]));
    setNewTicker("");
  };

  const removeTicker = () => {
    const trimmed = newTicker.trim().toUpperCase();
    if (!trimmed) return;
    setWatchlist((prev) => prev.filter((item) => item.ticker !== trimmed));
    setNewTicker("");
  };

  return (
    <div style={styles.page}>
      <section style={styles.hero}>
        <p style={styles.eyebrow}>Tradier account</p>
        <h1 style={styles.title}>Portfolio / Watchlist</h1>
        <p style={styles.subtitle}>The scanner review layer is gone. This page now loads account profile, balances, positions, quotes, and a simple local watchlist.</p>
      </section>

      {loading && <div style={styles.panel}>Loading account data...</div>}
      {error && <div style={styles.error}>{error}</div>}

      {!loading && !error && profile && (
        <section style={styles.grid}>
          <Card title="Profile">
            <Row label="Name" value={profile.name ?? "—"} />
            <Row label="Account #" value={profile.account_number ?? "—"} />
            <Row label="Classification" value={profile.classification ?? "—"} />
            <Row label="Status" value={profile.status ?? "—"} />
            <Row label="Type" value={profile.type ?? "—"} />
          </Card>

          <Card title="Balances">
            <Row label="Total Equity" value={money(balances?.total_equity)} />
            <Row label="Market Value" value={money(balances?.market_value)} />
            <Row label="Long Market Value" value={money(balances?.long_market_value)} />
            <Row label="Short Market Value" value={money(balances?.short_market_value)} />
            <Row label="Total Cash" value={money(balances?.total_cash)} />
            <Row label="Cash Available" value={money(balances?.cash_available)} />
            <Row label="Open P/L" value={money(balances?.open_pl)} />
          </Card>
        </section>
      )}

      {!loading && !error && (
        <section style={styles.panel}>
          <div style={styles.sectionHeader}>
            <div>
              <h2 style={styles.sectionTitle}>Positions</h2>
              <p style={styles.helpText}>Reviews are intentionally disabled until a separate portfolio-review module is rebuilt.</p>
            </div>
            <button onClick={refreshPortfolioReviews} disabled={reviewRefreshing} style={styles.button}>
              {reviewRefreshing ? "Refreshing..." : "Refresh positions"}
            </button>
          </div>

          {positions.length === 0 ? (
            <p style={styles.helpText}>No positions.</p>
          ) : (
            <div style={styles.positionGrid}>
              {positions.map((pos) => (
                <div key={pos.symbol} style={styles.positionCard}>
                  <div style={styles.positionHeader}>
                    <Link to={`/stock/${pos.symbol}`} style={styles.symbol}>{pos.symbol}</Link>
                    {pos.review?.status && <span style={{ ...styles.badge, ...badgeStyle(pos.review.status) }}>{pos.review.status.toUpperCase()}</span>}
                  </div>
                  <Row label="Quantity" value={String(pos.quantity)} />
                  <Row label="Avg Cost" value={money(pos.avg_cost)} />
                  <Row label="Current Price" value={money(pos.current_price)} />
                  <Row label="Market Value" value={money(pos.market_value)} />
                  <Row label="Unrealized P/L" value={money(pos.unrealized_pl)} />
                  {pos.review && (
                    <div style={styles.reviewBox}>
                      <Row label="Summary" value={pos.review.summary || "No summary"} />
                      <Row label="AI" value={pos.review.ai_status ?? "—"} />
                      <Row label="Rules" value={pos.review.rule_status ?? "—"} />
                      <Row label="Confidence" value={pos.review.confidence ?? "—"} />
                      <Row label="P/L %" value={percent(pos.review.pl_pct)} />
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
        </section>
      )}

      <section style={styles.panel}>
        <h2 style={styles.sectionTitle}>Watchlist</h2>
        <div style={styles.watchControls}>
          <input value={newTicker} onChange={(e) => setNewTicker(e.target.value)} placeholder="Ticker" style={styles.input} />
          <button onClick={addTicker} style={styles.button}>Add</button>
          <button onClick={removeTicker} style={styles.secondaryButton}>Remove</button>
        </div>
        <div style={styles.watchlist}>
          {items.map((item) => (
            <Link key={item.ticker} to={`/stock/${item.ticker}`} style={styles.watchItem}>
              <strong>{item.ticker}</strong>
              <span>{item.note || "No note yet"}</span>
            </Link>
          ))}
        </div>
      </section>
    </div>
  );
}

function Card({ title, children }: { title: string; children: ReactNode }) {
  return <section style={styles.panel}><h2 style={styles.sectionTitle}>{title}</h2>{children}</section>;
}

function Row({ label, value }: { label: string; value: string }) {
  return <div style={styles.row}><span>{label}</span><strong>{value}</strong></div>;
}

function badgeStyle(status?: string): CSSProperties {
  if (status === "sell") return { background: "#fee2e2", color: "#991b1b", borderColor: "#fecaca" };
  if (status === "watch") return { background: "#fef3c7", color: "#92400e", borderColor: "#fcd34d" };
  return { background: "#dcfce7", color: "#166534", borderColor: "#86efac" };
}

const styles: Record<string, CSSProperties> = {
  page: { display: "flex", flexDirection: "column", gap: 18, maxWidth: 1180, margin: "0 auto" },
  hero: { background: "linear-gradient(135deg, #0f172a, #1e3a8a)", color: "white", borderRadius: 24, padding: 28 },
  eyebrow: { margin: 0, color: "#93c5fd", fontSize: 12, textTransform: "uppercase", letterSpacing: 1 },
  title: { margin: "8px 0", fontSize: 34 },
  subtitle: { margin: 0, color: "#dbeafe", lineHeight: 1.55, maxWidth: 880 },
  grid: { display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(320px, 1fr))", gap: 18 },
  panel: { background: "white", border: "1px solid #e2e8f0", borderRadius: 18, padding: 18, boxShadow: "0 10px 28px rgba(15,23,42,.06)" },
  sectionHeader: { display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, marginBottom: 12 },
  sectionTitle: { margin: "0 0 12px", fontSize: 20, color: "#0f172a" },
  helpText: { color: "#64748b", margin: "4px 0 0", lineHeight: 1.5 },
  row: { display: "flex", justifyContent: "space-between", gap: 16, borderBottom: "1px solid #e2e8f0", padding: "9px 0", color: "#475569" },
  button: { border: 0, borderRadius: 12, padding: "10px 14px", background: "#2563eb", color: "white", fontWeight: 900, cursor: "pointer" },
  secondaryButton: { border: "1px solid #cbd5e1", borderRadius: 12, padding: "10px 14px", background: "white", color: "#334155", fontWeight: 800, cursor: "pointer" },
  error: { background: "#fee2e2", color: "#991b1b", padding: 14, borderRadius: 14, border: "1px solid #fecaca" },
  positionGrid: { display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(260px, 1fr))", gap: 12 },
  positionCard: { border: "1px solid #e2e8f0", borderRadius: 14, padding: 14, background: "#f8fafc" },
  positionHeader: { display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 8 },
  symbol: { fontWeight: 900, fontSize: 18, color: "#1d4ed8", textDecoration: "none" },
  badge: { display: "inline-block", padding: "4px 10px", borderRadius: 999, fontWeight: 800, fontSize: 12, border: "1px solid" },
  reviewBox: { marginTop: 10, paddingTop: 10, borderTop: "1px solid #e2e8f0" },
  watchControls: { display: "flex", gap: 8, marginBottom: 14, flexWrap: "wrap" },
  input: { border: "1px solid #cbd5e1", borderRadius: 10, padding: "10px 12px", fontSize: 14 },
  watchlist: { display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(180px, 1fr))", gap: 10 },
  watchItem: { display: "flex", flexDirection: "column", gap: 4, border: "1px solid #e2e8f0", borderRadius: 12, padding: 12, color: "#0f172a", textDecoration: "none", background: "#f8fafc" },
};
