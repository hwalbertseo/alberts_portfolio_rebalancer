import { useEffect, useMemo, useState } from "react";
import type { CSSProperties, FormEvent, ReactNode } from "react";

const API_BASE = import.meta.env.VITE_API_BASE_URL ?? "";
const ASSETS = ["QQQ", "VXUS", "GOVT", "GLDM"];

type TargetWeights = Record<string, number>;

type RebalancerConfig = {
  bot_enabled: boolean;
  trading_enabled: boolean;
  dry_run: boolean;
  phase: "phase0" | "build" | "steady";
  phase0_mode: "monitor" | "light_derisk" | "hold";
  target_weights: TargetWeights;
  play_target: number;
  cash_floor: number;
  abs_band: number;
  rel_band: number;
  qqq_upper_trigger: number;
  qqq_upper_destination: number;
  rebalance_cadence: string;
  settled_cash_only: boolean;
  phase0_derisk_sell_dollars: number;
  phase0_derisk_split: TargetWeights;
  min_order_dollars: number;
  min_cash_buffer_dollars: number;
  evaluation_interval_minutes: number;
  scheduled_only_first_trading_day: boolean;
  enforce_market_order_window: boolean;
  allow_fractional_quantities: boolean;
  portfolio_change_triggers_rebalance: boolean;
  portfolio_change_min_dollars: number;
  portfolio_change_min_pct: number;
  suppress_change_trigger_while_orders_pending: boolean;
  block_new_rebalance_while_workflow_pending: boolean;
  reconcile_broker_orders_on_startup: boolean;
  order_tag_prefix: string;
  use_tradier_calendar_for_settlement: boolean;
  pending_sell_timeout_minutes: number;
  sell_fill_poll_seconds: number;
  sell_fill_poll_interval_seconds: number;
  gamma: number;
  warn_on_loss_sells: boolean;
  loss_warning_threshold_dollars: number;
  trade_cost_bps: number;
  min_net_trade_benefit_dollars: number;
};

type AllocationRow = {
  symbol: string;
  quantity?: number;
  price?: number;
  market_value: number;
  weight: number;
  target_weight?: number;
  lower_trigger?: number;
  upper_trigger?: number;
  drift_weight?: number;
  drift_dollars?: number;
  cost_basis?: number;
  avg_cost?: number;
  unrealized_pl?: number;
};

type TargetDerivation = {
  target_weights?: TargetWeights;
  notes?: string[];
  updated_at?: string;
};

type Snapshot = {
  timestamp: string;
  config?: { target_derivation?: TargetDerivation };
  total_account_value: number;
  positions_value: number;
  cash_floor_dollars: number;
  cash_above_floor: number;
  core_value: number;
  play_value: number;
  core_fraction_actual?: number;
  play_fraction_actual?: number;
  cash_fraction_actual?: number;
  target_derivation?: TargetDerivation;
  balances: {
    total_cash: number;
    settled_cash: number;
    unsettled_or_unavailable_cash: number;
    unsettled_funds_reported?: number;
    source_fields?: Record<string, string | null>;
    warnings?: string[];
  };
  core: AllocationRow[];
  play: AllocationRow[];
};

type EquityPoint = {
  timestamp: string;
  total_account_value: number;
  pnl_dollars: number;
  pnl_pct: number;
  core_value?: number;
  play_value?: number;
  total_cash?: number;
};

type EquityCurve = {
  baseline?: { timestamp: string; total_account_value: number } | null;
  points: EquityPoint[];
  latest?: EquityPoint | null;
};

type BotRun = {
  run_id: string;
  trigger: string;
  dry_run: boolean;
  status: string;
  message?: string;
  started_at: string;
  finished_at: string;
  snapshot?: Snapshot;
  plan?: {
    sell_orders?: OrderRow[];
    buy_orders?: OrderRow[];
    pending_buy_orders?: OrderRow[];
    skipped_orders?: OrderRow[];
    trigger_reasons?: string[];
    notes?: string[];
    trade_gate?: Record<string, number | boolean>;
    loss_warnings?: LossWarning[];
  };
  execution?: {
    submitted_orders?: OrderRow[];
    errors?: string[];
  };
};

type LossWarning = {
  symbol?: string;
  avg_cost?: number;
  price?: number;
  quantity?: number;
  sell_dollars?: number;
  estimated_loss_dollars?: number;
  unrealized_loss_pct?: number;
  message?: string;
};

type OrderRow = {
  symbol?: string;
  side?: string;
  dollars?: number;
  quantity?: number;
  reason?: string;
  pending_id?: number;
  loss_warning?: LossWarning;
};

type StatusResponse = {
  running: boolean;
  started_at?: string | null;
  last_loop_error?: string | null;
  config: RebalancerConfig;
  latest_run?: BotRun | null;
  pending_buys?: Array<Record<string, unknown>>;
  pending_sells?: Array<Record<string, unknown>>;
  snapshot?: Snapshot;
  snapshot_error?: string;
  state?: Record<string, unknown>;
  equity_curve?: EquityCurve;
};

const DEFAULT_CONFIG: RebalancerConfig = {
  bot_enabled: true,
  trading_enabled: false,
  dry_run: true,
  phase: "phase0",
  phase0_mode: "monitor",
  target_weights: { QQQ: 0.30, VXUS: 0.14, GOVT: 0.14, GLDM: 0.17 },
  play_target: 0.15,
  cash_floor: 0.1,
  abs_band: 0.05,
  rel_band: 0.25,
  qqq_upper_trigger: 0.4,
  qqq_upper_destination: 0.35,
  rebalance_cadence: "monthly",
  settled_cash_only: true,
  phase0_derisk_sell_dollars: 1250,
  phase0_derisk_split: { GOVT: 0.5, GLDM: 0.5 },
  min_order_dollars: 5,
  min_cash_buffer_dollars: 2,
  evaluation_interval_minutes: 15,
  scheduled_only_first_trading_day: true,
  enforce_market_order_window: false,
  allow_fractional_quantities: true,
  portfolio_change_triggers_rebalance: true,
  portfolio_change_min_dollars: 25,
  portfolio_change_min_pct: 0.0025,
  suppress_change_trigger_while_orders_pending: true,
  block_new_rebalance_while_workflow_pending: true,
  reconcile_broker_orders_on_startup: true,
  order_tag_prefix: "stonks-rebalancer",
  use_tradier_calendar_for_settlement: true,
  pending_sell_timeout_minutes: 60,
  sell_fill_poll_seconds: 20,
  sell_fill_poll_interval_seconds: 2,
  gamma: 0.7,
  warn_on_loss_sells: true,
  loss_warning_threshold_dollars: 0,
  trade_cost_bps: 2,
  min_net_trade_benefit_dollars: 0,
};

async function getJson<T>(path: string): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`);
  const data = await response.json().catch(() => null);
  if (!response.ok) throw new Error(data?.detail || data?.message || `HTTP ${response.status}`);
  return data as T;
}

async function postJson<T>(path: string, body: unknown = {}): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = await response.json().catch(() => null);
  if (!response.ok) throw new Error(data?.detail || data?.message || `HTTP ${response.status}`);
  return data as T;
}

export default function RebalancerPage() {
  const [status, setStatus] = useState<StatusResponse | null>(null);
  const [config, setConfig] = useState<RebalancerConfig>(DEFAULT_CONFIG);
  const [runs, setRuns] = useState<BotRun[]>([]);
  const [runResult, setRunResult] = useState<BotRun | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [runningAction, setRunningAction] = useState(false);
  const [liveConfirm, setLiveConfirm] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const snapshot = status?.snapshot ?? status?.latest_run?.snapshot ?? null;
  const shownRun = runResult ?? status?.latest_run ?? null;
  const derivation = snapshot?.target_derivation ?? snapshot?.config?.target_derivation ?? null;
  const equity = status?.equity_curve;
  const latestEquity = equity?.latest ?? (equity?.points?.length ? equity.points[equity.points.length - 1] : null);
  const pendingCount = (status?.pending_buys || []).length + (status?.pending_sells || []).length;

  const effectiveTargets = useMemo(() => {
    return snapshot?.core?.reduce((acc, row) => ({ ...acc, [row.symbol]: row.target_weight || 0 }), {} as TargetWeights) || derivation?.target_weights || config.target_weights;
  }, [derivation, snapshot, config.target_weights]);

  const load = async () => {
    setLoading(true);
    setError(null);
    try {
      const [nextStatus, nextRuns] = await Promise.all([
        getJson<StatusResponse>("/api/rebalancer/status"),
        getJson<{ runs: BotRun[] }>("/api/rebalancer/runs?limit=25"),
      ]);
      setStatus(nextStatus);
      setConfig({ ...DEFAULT_CONFIG, ...(nextStatus.config || {}) });
      setRuns(nextRuns.runs || []);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load rebalancer status.");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    load();
    const timer = window.setInterval(load, 60_000);
    return () => window.clearInterval(timer);
  }, []);

  const updateConfig = <K extends keyof RebalancerConfig>(key: K, value: RebalancerConfig[K]) => {
    setConfig((prev) => ({ ...prev, [key]: value }));
  };

  const updatePercent = (key: keyof RebalancerConfig, raw: string) => {
    const value = Number(raw);
    setConfig((prev) => ({ ...prev, [key]: Number.isFinite(value) ? value / 100 : 0 }));
  };

  const updateNumber = (key: keyof RebalancerConfig, raw: string) => {
    const value = Number(raw);
    setConfig((prev) => ({ ...prev, [key]: Number.isFinite(value) ? value : 0 }));
  };

  const updateTarget = (symbol: string, rawPercent: string) => {
    const value = Number(rawPercent);
    setConfig((prev) => ({
      ...prev,
      target_weights: {
        ...prev.target_weights,
        [symbol]: Number.isFinite(value) ? value / 100 : 0,
      },
    }));
  };


  const save = async (event?: FormEvent) => {
    event?.preventDefault();
    setSaving(true);
    setMessage(null);
    setError(null);
    try {
      const saved = await postJson<RebalancerConfig>("/api/rebalancer/config", config);
      setConfig({ ...DEFAULT_CONFIG, ...saved });
      setMessage("Rebalancer configuration saved.");
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to save configuration.");
    } finally {
      setSaving(false);
    }
  };

  const saveGamma = async () => save();

  const runDry = async () => {
    setRunningAction(true);
    setError(null);
    setMessage(null);
    try {
      const result = await postJson<BotRun>("/api/rebalancer/run", { dry_run: true, force: true, allow_live: false });
      setRunResult(result);
      setMessage("Dry-run completed. No orders were sent.");
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Dry-run failed.");
    } finally {
      setRunningAction(false);
    }
  };

  const runLive = async () => {
    setRunningAction(true);
    setError(null);
    setMessage(null);
    try {
      const result = await postJson<BotRun>("/api/rebalancer/run", { dry_run: false, force: true, allow_live: true });
      setRunResult(result);
      setMessage("Manual live run submitted. Check Tradier before doing anything else.");
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Live run failed.");
    } finally {
      setRunningAction(false);
    }
  };

  const setService = async (action: "start" | "stop") => {
    setRunningAction(true);
    setError(null);
    setMessage(null);
    try {
      const next = await postJson<StatusResponse>(`/api/rebalancer/service/${action}`, {});
      setStatus(next);
      setMessage(action === "start" ? "Background rebalancer started." : "Background rebalancer stopped.");
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : `Failed to ${action} service.`);
    } finally {
      setRunningAction(false);
    }
  };

  const resetMonthlyDue = async () => {
    setRunningAction(true);
    setError(null);
    setMessage(null);
    try {
      await postJson<{ ok: boolean; state: Record<string, unknown> }>("/api/rebalancer/reset-monthly-due", {});
      setMessage("Monthly due flag cleared. The background scheduler can evaluate this month again.");
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to clear monthly due flag.");
    } finally {
      setRunningAction(false);
    }
  };

  return (
    <div style={styles.page}>
      <section style={styles.hero}>
        <p style={styles.eyebrow}>Tradier cash-account bot</p>
        <h1 style={styles.title}>Rebalancing bot</h1>
        <p style={styles.subtitle}>Simple view: is the bot running, what is it targeting, what changed since bot start, and what would it trade? The backend is rule-based with fixed target weights; γ is the net-of-cost friction gate, not a hidden optimizer.</p>
      </section>

      {loading && <div style={styles.info}>Loading latest Tradier snapshot...</div>}
      {error && <div style={styles.error}>{error}</div>}
      {message && <div style={styles.success}>{message}</div>}
      {status?.snapshot_error && <div style={styles.error}>{status.snapshot_error}</div>}
      {status?.last_loop_error && <div style={styles.error}>Background loop error: {status.last_loop_error}</div>}

      <section style={styles.grid5}>
        <Metric title="Total account value" value={currency(snapshot?.total_account_value)} detail="Positions + cash" />
        <Metric title="P&L from bot start" value={currency(latestEquity?.pnl_dollars)} detail={percent(latestEquity?.pnl_pct)} emphasis={latestEquity && latestEquity.pnl_dollars >= 0 ? "good" : "bad"} />
        <Metric title="Cost-gate γ" value={formatNumber(config.gamma, 2)} detail={gammaLabel(config.gamma)} />
        <Metric title="Bot mode" value={status?.running ? "Running" : "Stopped"} detail={`${config.dry_run ? "dry-run" : "live-ready"} · ${config.phase} · ${config.enforce_market_order_window ? "RTH guard on" : "RTH guard off"}`} />
        <Metric title="Pending workflow" value={String(pendingCount)} detail={`${(status?.pending_sells || []).length} sells · ${(status?.pending_buys || []).length} buys`} />
      </section>

      <section style={styles.grid2Wide}>
        <section style={styles.panel}>
          <div style={styles.sectionHeader}>
            <div>
              <h2 style={styles.sectionTitle}>P&L since bot start</h2>
              <p style={styles.helpText}>Baseline: {equity?.baseline ? `${currency(equity.baseline.total_account_value)} on ${formatDate(equity.baseline.timestamp)}` : "first recorded bot snapshot"}</p>
            </div>
            <button type="button" onClick={load} disabled={loading} style={styles.secondaryButton}>Refresh</button>
          </div>
          <EquityChart points={equity?.points || []} />
        </section>

        <form onSubmit={save} style={styles.panel}>
          <div style={styles.sectionHeader}>
            <div>
              <h2 style={styles.sectionTitle}>Cost-gate gamma</h2>
              <p style={styles.helpText}>γ controls how much estimated trading friction a rebalance must clear. Lower = more willing to trade small drifts; higher = fewer tiny corrective trades.</p>
            </div>
            <button type="submit" disabled={saving} style={styles.button}>{saving ? "Saving..." : "Save"}</button>
          </div>

          <div style={styles.gammaBox}>
            <span style={styles.gammaValue}>γ = {formatNumber(config.gamma, 2)}</span>
            <input type="range" min={0.5} max={4} step={0.1} value={config.gamma} onChange={(event) => updateNumber("gamma", event.target.value)} style={styles.range} />
            <div style={styles.rowButtons}>
              {[0.5, 1, 2, 3, 4].map((g) => (
                <button key={g} type="button" onClick={() => updateConfig("gamma", g)} style={config.gamma === g ? styles.button : styles.secondaryButton}>{g}</button>
              ))}
            </div>
            <p style={styles.helpText}>{gammaExplainer(config.gamma)} Estimated cost uses {formatNumber(config.trade_cost_bps, 2)} bps.</p>
            <button type="button" onClick={saveGamma} disabled={saving} style={styles.button}>Save gamma</button>
          </div>
        </form>
      </section>

      <section style={styles.grid2}>
        <section style={styles.panel}>
          <h2 style={styles.sectionTitle}>Fixed target allocation</h2>
          <p style={styles.helpText}>These are the rule-based core targets from backend config. Buys/sells only happen when bands are breached and settled cash rules allow it.</p>
          <div style={styles.targetBars}>
            {ASSETS.map((symbol) => (
              <TargetBar key={symbol} symbol={symbol} target={effectiveTargets[symbol] || 0} current={(snapshot?.core || []).find((r) => r.symbol === symbol)?.weight || 0} />
            ))}
          </div>
          <div style={styles.miniPanel}>
            <span>Core target total: <strong>{percent(Object.values(config.target_weights).reduce((sum, weight) => sum + (Number(weight) || 0), 0))}</strong></span>
            <span>Play sleeve target: <strong>{percent(config.play_target)}</strong></span>
            <span>Cash floor: <strong>{percent(config.cash_floor)}</strong></span>
            <span>Settled cash source: <strong>{snapshot?.balances?.source_fields?.settled_cash || "—"}</strong></span>
            {(snapshot?.balances?.warnings || []).map((warning, index) => <span key={index} style={{ color: "#92400e" }}>{warning}</span>)}
          </div>
        </section>

        <section style={styles.panel}>
          <h2 style={styles.sectionTitle}>Bot controls</h2>
          <p style={styles.helpText}>Dry-run is safe. Live runs require trading enabled in Advanced and explicit confirmation.</p>
          <div style={styles.controlStack}>
            <button type="button" onClick={runDry} disabled={runningAction} style={styles.button}>Run dry-check now</button>
            <div style={styles.rowButtons}>
              <button type="button" onClick={() => setService("start")} disabled={runningAction || status?.running} style={styles.secondaryButton}>Start background</button>
              <button type="button" onClick={() => setService("stop")} disabled={runningAction || !status?.running} style={styles.secondaryButton}>Stop background</button>
              <button type="button" onClick={resetMonthlyDue} disabled={runningAction} style={styles.secondaryButton}>Clear monthly due flag</button>
            </div>
          </div>
          <details style={styles.dangerDetails}>
            <summary style={styles.summary}>Live trading</summary>
            <label style={styles.liveConfirm}>
              <input type="checkbox" checked={liveConfirm} onChange={(event) => setLiveConfirm(event.target.checked)} />
              I understand this can submit Tradier market orders.
            </label>
            <button type="button" onClick={runLive} disabled={runningAction || !liveConfirm || !config.trading_enabled || config.dry_run} style={{ ...styles.dangerButton, opacity: runningAction || !liveConfirm || !config.trading_enabled || config.dry_run ? 0.55 : 1 }}>Submit manual live run</button>
          </details>
        </section>
      </section>

      <section style={styles.panel}>
        <div style={styles.sectionHeader}>
          <div>
            <h2 style={styles.sectionTitle}>Current portfolio vs target</h2>
            <p style={styles.helpText}>Core ETFs are tradable. Play holdings are included in TAV, but never traded by this bot.</p>
          </div>
        </div>
        <div style={styles.tableWrap}>
          <table style={styles.table}>
            <thead>
              <tr><Th>Symbol</Th><Th>Value</Th><Th>Now</Th><Th>Target</Th><Th>Avg cost / UPL</Th><Th>Band</Th><Th>Drift</Th><Th>Status</Th></tr>
            </thead>
            <tbody>
              {(snapshot?.core || []).map((row) => (
                <tr key={row.symbol}>
                  <Td strong>{row.symbol}</Td>
                  <Td>{currency(row.market_value)}</Td>
                  <Td>{percent(row.weight)}</Td>
                  <Td>{percent(row.target_weight)}</Td>
                  <Td>{row.avg_cost ? `${currency(row.avg_cost)} / ${currency(row.unrealized_pl)}` : "—"}</Td>
                  <Td>{percent(row.lower_trigger)}–{percent(row.upper_trigger)}</Td>
                  <Td>{percent(row.drift_weight)} / {currency(row.drift_dollars)}</Td>
                  <Td><BandBadge row={row} /></Td>
                </tr>
              ))}
              <tr>
                <Td strong>Cash</Td>
                <Td>{currency(snapshot?.balances?.total_cash)}</Td>
                <Td>{percent((snapshot?.balances?.total_cash || 0) / Math.max(snapshot?.total_account_value || 0, 1))}</Td>
                <Td>{percent(config.cash_floor)}</Td>
                <Td>reserved</Td><Td>floor</Td><Td>{currency(snapshot?.cash_above_floor)}</Td>
                <Td><span style={badge(snapshot && snapshot.cash_above_floor >= 0 ? "ok" : "bad")}>{snapshot && snapshot.cash_above_floor >= 0 ? "OK" : "Below floor"}</span></Td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <details style={styles.advancedPanel}>
        <summary style={styles.advancedSummary}>Advanced controls</summary>
        <form onSubmit={save} style={styles.advancedInner}>
          <div style={styles.sectionHeader}>
            <div>
              <h2 style={styles.sectionTitle}>Advanced strategy + broker settings</h2>
              <p style={styles.helpText}>Only change these when you are intentionally changing the strategy spec or broker safety behavior.</p>
            </div>
            <button type="submit" disabled={saving} style={styles.button}>{saving ? "Saving..." : "Save advanced"}</button>
          </div>

          <h3 style={styles.subheading}>Strategy mechanics</h3>
          <div style={styles.formGrid}>
            <SelectField label="Phase" value={config.phase} onChange={(value) => updateConfig("phase", value as RebalancerConfig["phase"])} options={["phase0", "build", "steady"]} />
            <SelectField label="Phase 0 mode" value={config.phase0_mode} onChange={(value) => updateConfig("phase0_mode", value as RebalancerConfig["phase0_mode"])} options={["monitor", "hold", "light_derisk"]} />
            <NumberField label="Cash floor %" value={toPct(config.cash_floor)} onChange={(value) => updatePercent("cash_floor", value)} />
            <NumberField label="Abs band %pts" value={toPct(config.abs_band)} onChange={(value) => updatePercent("abs_band", value)} />
            <NumberField label="Relative band %" value={toPct(config.rel_band)} onChange={(value) => updatePercent("rel_band", value)} />
            <NumberField label="QQQ upper trigger %" value={toPct(config.qqq_upper_trigger)} onChange={(value) => updatePercent("qqq_upper_trigger", value)} />
            <NumberField label="QQQ trim destination %" value={toPct(config.qqq_upper_destination)} onChange={(value) => updatePercent("qqq_upper_destination", value)} />
            <NumberField label="Play/cash change trigger $" value={config.portfolio_change_min_dollars} onChange={(value) => updateNumber("portfolio_change_min_dollars", value)} />
            <NumberField label="Play/cash change trigger % TAV" value={toPct(config.portfolio_change_min_pct)} onChange={(value) => updatePercent("portfolio_change_min_pct", value)} />
          </div>
          <div style={styles.checkGrid}>
            <CheckField label="Background bot enabled" checked={config.bot_enabled} onChange={(value) => updateConfig("bot_enabled", value)} />
            <CheckField label="Dry-run by default" checked={config.dry_run} onChange={(value) => updateConfig("dry_run", value)} />
            <CheckField label="Trading enabled" checked={config.trading_enabled} onChange={(value) => updateConfig("trading_enabled", value)} />
            <CheckField label="Rebalance on play/cash changes" checked={config.portfolio_change_triggers_rebalance} onChange={(value) => updateConfig("portfolio_change_triggers_rebalance", value)} />
            <CheckField label="Only first trading day" checked={config.scheduled_only_first_trading_day} onChange={(value) => updateConfig("scheduled_only_first_trading_day", value)} />
            <CheckField label="Block live orders outside regular market window" checked={config.enforce_market_order_window} onChange={(value) => updateConfig("enforce_market_order_window", value)} />
          </div>

          <h3 style={styles.subheading}>Core target weights</h3>
          <p style={styles.helpText}>Defaults now match the final fixed recommendation: QQQ 30%, VXUS 14%, GOVT 14%, GLDM 17% = 75% core, leaving 15% play and 10% cash.</p>
          <div style={styles.targetGrid}>{ASSETS.map((symbol) => <NumberField key={symbol} label={`${symbol} % TAV`} value={toPct(config.target_weights[symbol])} onChange={(value) => updateTarget(symbol, value)} />)}</div>

          <h3 style={styles.subheading}>Cost gate / disposition-effect visibility</h3>
          <div style={styles.formGrid}>
            <NumberField label="Gamma cost gate" value={config.gamma} onChange={(value) => updateNumber("gamma", value)} />
            <NumberField label="Loss warning threshold $" value={config.loss_warning_threshold_dollars} onChange={(value) => updateNumber("loss_warning_threshold_dollars", value)} />
          </div>
          <div style={styles.checkGrid}>
            <CheckField label="Warn when planned sells are below avg cost" checked={config.warn_on_loss_sells} onChange={(value) => updateConfig("warn_on_loss_sells", value)} />
          </div>

          <h3 style={styles.subheading}>Cost gate</h3>
          <div style={styles.formGrid}>
            <NumberField label="Min order $" value={config.min_order_dollars} onChange={(value) => updateNumber("min_order_dollars", value)} />
            <NumberField label="Trade cost fallback bps" value={config.trade_cost_bps} onChange={(value) => updateNumber("trade_cost_bps", value)} />
            <NumberField label="Min net benefit $" value={config.min_net_trade_benefit_dollars} onChange={(value) => updateNumber("min_net_trade_benefit_dollars", value)} />
          </div>

          <h3 style={styles.subheading}>Broker guardrails / recovery</h3>
          <div style={styles.formGrid}>
            <NumberField label="Cash buffer $" value={config.min_cash_buffer_dollars} onChange={(value) => updateNumber("min_cash_buffer_dollars", value)} />
            <NumberField label="Check interval minutes" value={config.evaluation_interval_minutes} onChange={(value) => updateNumber("evaluation_interval_minutes", value)} />
            <NumberField label="Sell fill poll seconds" value={config.sell_fill_poll_seconds} onChange={(value) => updateNumber("sell_fill_poll_seconds", value)} />
            <NumberField label="Sell poll interval seconds" value={config.sell_fill_poll_interval_seconds} onChange={(value) => updateNumber("sell_fill_poll_interval_seconds", value)} />
            <NumberField label="Stale sell timeout minutes" value={config.pending_sell_timeout_minutes} onChange={(value) => updateNumber("pending_sell_timeout_minutes", value)} />
          </div>
          <div style={styles.checkGrid}>
            <CheckField label="Settled-cash-only guard" checked={config.settled_cash_only} onChange={(value) => updateConfig("settled_cash_only", value)} />
            <CheckField label="Suppress change trigger while orders pending" checked={config.suppress_change_trigger_while_orders_pending} onChange={(value) => updateConfig("suppress_change_trigger_while_orders_pending", value)} />
            <CheckField label="Hard-lock new rebalances while workflow pending" checked={config.block_new_rebalance_while_workflow_pending} onChange={(value) => updateConfig("block_new_rebalance_while_workflow_pending", value)} />
            <CheckField label="Startup broker order reconciliation" checked={config.reconcile_broker_orders_on_startup} onChange={(value) => updateConfig("reconcile_broker_orders_on_startup", value)} />
            <CheckField label="Use Tradier settlement calendar" checked={config.use_tradier_calendar_for_settlement} onChange={(value) => updateConfig("use_tradier_calendar_for_settlement", value)} />
            <CheckField label="Fractional quantities" checked={config.allow_fractional_quantities} onChange={(value) => updateConfig("allow_fractional_quantities", value)} />
          </div>
        </form>
      </details>

      <section style={styles.grid2}>
        <section style={styles.panel}>
          <h2 style={styles.sectionTitle}>Latest dry/live run</h2>
          {shownRun ? <RunSummary run={shownRun} /> : <p style={styles.helpText}>No runs yet.</p>}
        </section>
        <section style={styles.panel}>
          <h2 style={styles.sectionTitle}>Play sleeve</h2>
          <p style={styles.helpText}>Read-only. These positions affect TAV, but the bot never trades them.</p>
          <div style={styles.playGrid}>
            {(snapshot?.play || []).length === 0 && <p style={styles.helpText}>No play holdings detected.</p>}
            {(snapshot?.play || []).map((row) => (
              <div key={row.symbol} style={styles.playCard}>
                <strong>{row.symbol}</strong><span>{currency(row.market_value)}</span><span>{percent(row.weight)} of TAV</span>
              </div>
            ))}
          </div>
        </section>
      </section>

      <section style={styles.panel}>
        <h2 style={styles.sectionTitle}>Recent runs</h2>
        <div style={styles.stack}>
          {runs.length === 0 && <p style={styles.helpText}>No run history yet.</p>}
          {runs.map((run) => (
            <div key={run.run_id} style={styles.logItem}>
              <div style={styles.logHeader}><strong>{run.status}</strong><span>{formatDate(run.finished_at)}</span></div>
              <span>{run.message || "—"}</span>
            </div>
          ))}
        </div>
      </section>
    </div>
  );
}

function Metric({ title, value, detail, emphasis }: { title: string; value: string; detail?: string; emphasis?: "good" | "bad" }) {
  return <div style={styles.metricCard}><span style={styles.metricTitle}>{title}</span><strong style={{ ...styles.metricValue, color: emphasis === "good" ? "#166534" : emphasis === "bad" ? "#991b1b" : "#0f172a" }}>{value}</strong>{detail && <span style={styles.metricDetail}>{detail}</span>}</div>;
}

function TargetBar({ symbol, target, current }: { symbol: string; target: number; current: number }) {
  const width = Math.max(0, Math.min(100, target * 100));
  const currentLeft = Math.max(0, Math.min(100, current * 100));
  return (
    <div style={styles.targetBarRow}>
      <div style={styles.targetBarHeader}><strong>{symbol}</strong><span>{percent(current)} → {percent(target)}</span></div>
      <div style={styles.barTrack}><div style={{ ...styles.barFill, width: `${width}%` }} /><div style={{ ...styles.barMarker, left: `${currentLeft}%` }} /></div>
    </div>
  );
}

function EquityChart({ points }: { points: EquityPoint[] }) {
  if (!points.length) return <div style={styles.emptyChart}>No P&L snapshots yet. Refresh once the backend can read Tradier.</div>;
  const w = 720, h = 230, pad = 28;
  const vals = points.map((p) => p.total_account_value);
  const min = Math.min(...vals), max = Math.max(...vals);
  const span = Math.max(max - min, Math.max(max, 1) * 0.002);
  const coords = points.map((p, i) => {
    const x = pad + (points.length === 1 ? 0 : (i / (points.length - 1)) * (w - 2 * pad));
    const y = h - pad - ((p.total_account_value - min) / span) * (h - 2 * pad);
    return `${x},${y}`;
  }).join(" ");
  const latest = points[points.length - 1];
  return (
    <div>
      <svg viewBox={`0 0 ${w} ${h}`} style={styles.chart} role="img" aria-label="Portfolio value chart">
        <line x1={pad} y1={h - pad} x2={w - pad} y2={h - pad} stroke="#e2e8f0" />
        <line x1={pad} y1={pad} x2={pad} y2={h - pad} stroke="#e2e8f0" />
        <polyline fill="none" stroke="#16a34a" strokeWidth="3" points={coords} />
        {coords.split(" ").map((pt, i) => {
          const [x, y] = pt.split(",").map(Number);
          return <circle key={i} cx={x} cy={y} r={i === points.length - 1 ? 4 : 2} fill="#16a34a" />;
        })}
      </svg>
      <div style={styles.chartLegend}><span>{formatDate(points[0]?.timestamp)}</span><strong>{currency(latest.total_account_value)} · {currency(latest.pnl_dollars)} ({percent(latest.pnl_pct)})</strong><span>{formatDate(latest.timestamp)}</span></div>
    </div>
  );
}

function BandBadge({ row }: { row: AllocationRow }) {
  const weight = row.weight ?? 0;
  if (row.lower_trigger !== undefined && weight < row.lower_trigger) return <span style={badge("low")}>Below band</span>;
  if (row.upper_trigger !== undefined && weight > row.upper_trigger) return <span style={badge("high")}>Above band</span>;
  return <span style={badge("ok")}>Inside</span>;
}

function RunSummary({ run }: { run: BotRun }) {
  const plan = run.plan || {};
  return (
    <div style={styles.stack}>
      <div style={styles.runStatus}><span style={badge(run.status === "error" ? "bad" : run.status === "no_action" || run.status === "monitor" ? "ok" : "high")}>{run.status}</span><span>{run.dry_run ? "Dry-run" : "Live"}</span><span>{formatDate(run.finished_at)}</span></div>
      <p style={styles.helpText}>{run.message || "—"}</p>
      {(plan.trigger_reasons || []).length > 0 && <div style={styles.miniPanel}><strong>Triggers</strong>{(plan.trigger_reasons || []).map((reason, index) => <span key={index}>{reason}</span>)}</div>}
      {plan.trade_gate && <div style={styles.miniPanel}><strong>Cost gate</strong><span>Benefit {currency(Number(plan.trade_gate.benefit_dollars))} vs required {currency(Number(plan.trade_gate.required_benefit_dollars))}</span></div>}
      <Orders title="Sell orders" orders={plan.sell_orders || []} />
      <Orders title="Immediate buy orders" orders={plan.buy_orders || []} />
      <Orders title="Sell-funded buy intent" orders={plan.pending_buy_orders || []} />
      <Orders title="Skipped orders" orders={plan.skipped_orders || []} />
      <Orders title="Submitted broker orders" orders={run.execution?.submitted_orders || []} />
      {(run.execution?.errors || []).length > 0 && <div style={styles.error}>{(run.execution?.errors || []).join("\n")}</div>}
      {(plan.notes || []).length > 0 && <div style={styles.miniPanel}><strong>Notes</strong>{(plan.notes || []).map((note, index) => <span key={index}>{note}</span>)}</div>}
    </div>
  );
}

function Orders({ title, orders }: { title: string; orders: OrderRow[] }) {
  if (!orders.length) return null;
  return <div style={styles.miniPanel}><strong>{title}</strong>{orders.map((order, index) => <div key={`${order.symbol}-${order.side}-${index}`} style={styles.orderLine}><span>{String(order.side || "").toUpperCase()} {order.symbol}</span><span>{currency(order.dollars)} / {formatNumber(order.quantity)} sh</span><span>{order.reason}{order.loss_warning && <><br /><strong style={{ color: "#92400e" }}>Loss warning: {currency(order.loss_warning.estimated_loss_dollars)} est. below avg cost</strong></>}</span></div>)}</div>;
}

function NumberField({ label, value, onChange }: { label: string; value: string | number; onChange: (value: string) => void }) {
  return <label style={styles.field}><span style={styles.label}>{label}</span><input type="number" step="any" value={value} onChange={(event) => onChange(event.target.value)} style={styles.input} /></label>;
}

function SelectField({ label, value, onChange, options }: { label: string; value: string; onChange: (value: string) => void; options: string[] }) {
  return <label style={styles.field}><span style={styles.label}>{label}</span><select value={value} onChange={(event) => onChange(event.target.value)} style={styles.input}>{options.map((option) => <option key={option} value={option}>{option}</option>)}</select></label>;
}

function CheckField({ label, checked, onChange }: { label: string; checked: boolean; onChange: (value: boolean) => void }) {
  return <label style={styles.checkField}><input type="checkbox" checked={checked} onChange={(event) => onChange(event.target.checked)} /><span>{label}</span></label>;
}

function Th({ children }: { children: ReactNode }) { return <th style={styles.th}>{children}</th>; }
function Td({ children, strong = false }: { children: ReactNode; strong?: boolean }) { return <td style={{ ...styles.td, fontWeight: strong ? 900 : 500 }}>{children}</td>; }

function currency(value?: number) {
  if (value === undefined || value === null || Number.isNaN(value)) return "—";
  return new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 2 }).format(value);
}
function percent(value?: number) { if (value === undefined || value === null || Number.isNaN(value)) return "—"; return `${(value * 100).toFixed(2)}%`; }
function toPct(value?: number) { if (value === undefined || value === null || Number.isNaN(value)) return 0; return Number((value * 100).toFixed(4)); }
function formatNumber(value?: number, digits = 6) { if (value === undefined || value === null || Number.isNaN(value)) return "—"; return value.toLocaleString(undefined, { maximumFractionDigits: digits }); }
function formatDate(value?: string) { if (!value) return "—"; const date = new Date(value); return Number.isNaN(date.getTime()) ? value : date.toLocaleString(); }
function gammaLabel(gamma?: number) { const g = gamma ?? 0.7; if (g <= 0.25) return "almost no friction filter"; if (g <= 0.75) return "final default"; if (g <= 1.5) return "moderate filter"; return "strict small-trade filter"; }
function gammaExplainer(gamma?: number) { const g = gamma ?? 0.7; if (g <= 0.25) return "Very small rebalance corrections can pass if they beat the hard minimum order/benefit checks."; if (g <= 0.75) return "Final default: avoids dust trades while still letting meaningful band corrections through."; if (g <= 1.5) return "Requires the drift correction to clear more estimated trading cost before an order is planned."; return "Strict mode: many small corrective trades will be skipped until drift is larger."; }

function badge(kind: "ok" | "low" | "high" | "bad"): CSSProperties {
  if (kind === "bad") return { ...styles.badge, background: "#fee2e2", color: "#991b1b", borderColor: "#fecaca" };
  if (kind === "low") return { ...styles.badge, background: "#dbeafe", color: "#1e40af", borderColor: "#bfdbfe" };
  if (kind === "high") return { ...styles.badge, background: "#fef3c7", color: "#92400e", borderColor: "#fde68a" };
  return { ...styles.badge, background: "#dcfce7", color: "#166534", borderColor: "#bbf7d0" };
}

const styles: Record<string, CSSProperties> = {
  page: { display: "flex", flexDirection: "column", gap: 18, maxWidth: 1280, margin: "0 auto" },
  hero: { background: "linear-gradient(135deg, #0f172a, #14532d)", color: "white", borderRadius: 24, padding: 28, boxShadow: "0 20px 50px rgba(15,23,42,.18)" },
  eyebrow: { margin: 0, color: "#86efac", fontSize: 12, textTransform: "uppercase", letterSpacing: 1.6, fontWeight: 900 },
  title: { margin: "8px 0", fontSize: 36 },
  subtitle: { margin: 0, color: "#dcfce7", lineHeight: 1.55, maxWidth: 920 },
  grid5: { display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(190px, 1fr))", gap: 14 },
  grid2: { display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(360px, 1fr))", gap: 18, alignItems: "start" },
  grid2Wide: { display: "grid", gridTemplateColumns: "minmax(420px, 1.3fr) minmax(320px, .7fr)", gap: 18, alignItems: "stretch" },
  metricCard: { background: "white", border: "1px solid #e2e8f0", borderRadius: 18, padding: 18, display: "grid", gap: 8, boxShadow: "0 10px 28px rgba(15,23,42,.06)" },
  metricTitle: { color: "#64748b", fontSize: 12, textTransform: "uppercase", letterSpacing: 1, fontWeight: 900 },
  metricValue: { fontSize: 25 },
  metricDetail: { color: "#64748b", fontSize: 13 },
  panel: { background: "white", border: "1px solid #e2e8f0", borderRadius: 18, padding: 18, boxShadow: "0 10px 28px rgba(15,23,42,.06)" },
  advancedPanel: { background: "white", border: "1px solid #cbd5e1", borderRadius: 18, padding: 18, boxShadow: "0 10px 28px rgba(15,23,42,.06)" },
  advancedSummary: { cursor: "pointer", fontWeight: 900, color: "#0f172a", fontSize: 18 },
  advancedInner: { display: "grid", gap: 12, marginTop: 16 },
  sectionHeader: { display: "flex", alignItems: "flex-start", justifyContent: "space-between", gap: 12, marginBottom: 14 },
  sectionTitle: { margin: 0, fontSize: 21, color: "#0f172a" },
  subheading: { margin: "16px 0 10px", fontSize: 15, color: "#0f172a" },
  helpText: { color: "#64748b", margin: "4px 0", lineHeight: 1.5 },
  info: { background: "#dbeafe", color: "#1e3a8a", padding: 12, borderRadius: 12, border: "1px solid #bfdbfe" },
  success: { background: "#dcfce7", color: "#166534", padding: 12, borderRadius: 12, border: "1px solid #bbf7d0" },
  error: { whiteSpace: "pre-wrap", background: "#fee2e2", color: "#991b1b", padding: 12, borderRadius: 12, border: "1px solid #fecaca" },
  button: { border: 0, borderRadius: 12, padding: "10px 14px", background: "#16a34a", color: "white", fontWeight: 900, cursor: "pointer" },
  secondaryButton: { border: "1px solid #cbd5e1", borderRadius: 12, padding: "10px 14px", background: "white", color: "#334155", fontWeight: 900, cursor: "pointer" },
  dangerButton: { border: 0, borderRadius: 12, padding: "10px 14px", background: "#dc2626", color: "white", fontWeight: 900, cursor: "pointer", marginTop: 10 },
  tableWrap: { overflowX: "auto" },
  table: { width: "100%", borderCollapse: "collapse", minWidth: 960 },
  th: { textAlign: "left", color: "#475569", fontSize: 12, textTransform: "uppercase", letterSpacing: 0.7, borderBottom: "1px solid #e2e8f0", padding: "10px 8px" },
  td: { borderBottom: "1px solid #f1f5f9", padding: "10px 8px", color: "#334155", verticalAlign: "top" },
  badge: { display: "inline-block", padding: "4px 9px", borderRadius: 999, border: "1px solid", fontSize: 12, fontWeight: 900, whiteSpace: "nowrap" },
  formGrid: { display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(170px, 1fr))", gap: 12 },
  targetGrid: { display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(135px, 1fr))", gap: 12, marginBottom: 8 },
  field: { display: "grid", gap: 6 },
  label: { color: "#475569", fontSize: 12, fontWeight: 900 },
  input: { border: "1px solid #cbd5e1", borderRadius: 10, padding: "10px 12px", fontSize: 14, minWidth: 0, background: "white" },
  checkGrid: { display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))", gap: 8, marginTop: 10 },
  checkField: { display: "flex", alignItems: "center", gap: 8, color: "#334155", fontWeight: 700 },
  controlStack: { display: "grid", gap: 12 },
  rowButtons: { display: "flex", gap: 10, flexWrap: "wrap" },
  liveConfirm: { display: "flex", alignItems: "center", gap: 8, color: "#7f1d1d", fontWeight: 800, background: "#fef2f2", border: "1px solid #fecaca", padding: 10, borderRadius: 12, marginTop: 12 },
  dangerDetails: { marginTop: 16, border: "1px solid #fecaca", borderRadius: 12, padding: 12, background: "#fff7f7" },
  summary: { cursor: "pointer", fontWeight: 800, color: "#374151" },
  miniPanel: { display: "grid", gap: 7, background: "#f8fafc", border: "1px solid #e2e8f0", borderRadius: 14, padding: 12, color: "#334155", marginTop: 12 },
  stack: { display: "grid", gap: 10 },
  logItem: { display: "grid", gap: 4, border: "1px solid #e2e8f0", borderRadius: 12, padding: 12, background: "#f8fafc", color: "#334155" },
  logHeader: { display: "flex", justifyContent: "space-between", gap: 12, color: "#0f172a" },
  runStatus: { display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" },
  orderLine: { display: "grid", gridTemplateColumns: "130px 170px 1fr", gap: 10, borderTop: "1px solid #e2e8f0", paddingTop: 7 },
  playGrid: { display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(160px, 1fr))", gap: 10 },
  playCard: { display: "grid", gap: 5, border: "1px solid #e2e8f0", borderRadius: 12, padding: 12, background: "#f8fafc" },
  gammaBox: { display: "grid", gap: 14 },
  gammaValue: { fontSize: 38, fontWeight: 900, color: "#14532d" },
  range: { width: "100%" },
  targetBars: { display: "grid", gap: 12 },
  targetBarRow: { display: "grid", gap: 6 },
  targetBarHeader: { display: "flex", justifyContent: "space-between", gap: 10, color: "#334155" },
  barTrack: { position: "relative", height: 14, background: "#e2e8f0", borderRadius: 999, overflow: "hidden" },
  barFill: { position: "absolute", top: 0, left: 0, bottom: 0, background: "#86efac", borderRadius: 999 },
  barMarker: { position: "absolute", top: -3, width: 3, height: 20, background: "#0f172a" },
  chart: { width: "100%", height: 260, background: "#f8fafc", border: "1px solid #e2e8f0", borderRadius: 14 },
  chartLegend: { display: "flex", justifyContent: "space-between", gap: 12, color: "#475569", marginTop: 8, flexWrap: "wrap" },
  emptyChart: { display: "grid", placeItems: "center", minHeight: 230, color: "#64748b", background: "#f8fafc", border: "1px solid #e2e8f0", borderRadius: 14 },
};
