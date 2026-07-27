import { useEffect, useState } from "react";
import type { CSSProperties, FormEvent } from "react";

const API_BASE = import.meta.env.VITE_API_BASE_URL ?? "";

type Settings = {
  defaultSymbols?: string;
  defaultBenchmark?: string;
  defaultStrategy?: string;
  defaultInitialCapital?: number;
  defaultRebalanceFrequency?: string;
  defaultCommissionPerOrder?: number;
  defaultSlippageBps?: number;
  defaultSpreadBps?: number;
  defaultCallsPerMinute?: number;
};

export default function SettingsPage() {
  const [settings, setSettings] = useState<Settings>({});
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    fetch(`${API_BASE}/api/settings`)
      .then((r) => r.json())
      .then(setSettings)
      .catch((err) => setError(err instanceof Error ? err.message : "Failed to load settings"));
  }, []);

  const update = (key: keyof Settings, value: string) => {
    const numeric = [
      "defaultInitialCapital",
      "defaultCommissionPerOrder",
      "defaultSlippageBps",
      "defaultSpreadBps",
      "defaultCallsPerMinute",
    ];
    setSettings((prev) => ({
      ...prev,
      [key]: numeric.includes(key) ? Number(value) : value,
    }));
  };

  const save = async (event: FormEvent) => {
    event.preventDefault();
    setSaving(true);
    setMessage(null);
    setError(null);
    try {
      const response = await fetch(`${API_BASE}/api/settings`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(settings),
      });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      setSettings(await response.json());
      setMessage("Settings saved.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to save settings");
    } finally {
      setSaving(false);
    }
  };

  return (
    <form onSubmit={save} style={styles.page}>
      <section style={styles.hero}>
        <p style={styles.eyebrow}>Research settings</p>
        <h1 style={styles.title}>Backtester defaults</h1>
        <p style={styles.subtitle}>
          These are UI defaults only. Each run still records the exact request, strategy parameters,
          costs, validation split, and data audit.
        </p>
      </section>

      {error && <div style={styles.error}>{error}</div>}
      {message && <div style={styles.success}>{message}</div>}

      <section style={styles.grid}>
        <Field label="Default symbols" value={settings.defaultSymbols ?? ""} onChange={(v) => update("defaultSymbols", v)} />
        <Field label="Default benchmark" value={settings.defaultBenchmark ?? ""} onChange={(v) => update("defaultBenchmark", v)} />
        <Field label="Default strategy" value={settings.defaultStrategy ?? ""} onChange={(v) => update("defaultStrategy", v)} />
        <Field label="Initial capital" type="number" value={settings.defaultInitialCapital ?? 100000} onChange={(v) => update("defaultInitialCapital", v)} />
        <Field label="Rebalance frequency" value={settings.defaultRebalanceFrequency ?? "monthly"} onChange={(v) => update("defaultRebalanceFrequency", v)} />
        <Field label="Calls per minute" type="number" value={settings.defaultCallsPerMinute ?? 120} onChange={(v) => update("defaultCallsPerMinute", v)} />
        <Field label="Commission / order" type="number" value={settings.defaultCommissionPerOrder ?? 0} onChange={(v) => update("defaultCommissionPerOrder", v)} />
        <Field label="Slippage bps" type="number" value={settings.defaultSlippageBps ?? 2} onChange={(v) => update("defaultSlippageBps", v)} />
        <Field label="Spread bps" type="number" value={settings.defaultSpreadBps ?? 1} onChange={(v) => update("defaultSpreadBps", v)} />
      </section>

      <button type="submit" disabled={saving} style={styles.button}>
        {saving ? "Saving..." : "Save settings"}
      </button>
    </form>
  );
}

function Field({ label, value, onChange, type = "text" }: { label: string; value: string | number; onChange: (value: string) => void; type?: string }) {
  return (
    <label style={styles.field}>
      <span style={styles.label}>{label}</span>
      <input type={type} value={value} onChange={(event) => onChange(event.target.value)} style={styles.input} />
    </label>
  );
}

const styles: Record<string, CSSProperties> = {
  page: { display: "flex", flexDirection: "column", gap: 18 },
  hero: { background: "#0f172a", color: "white", borderRadius: 20, padding: 28 },
  eyebrow: { margin: 0, color: "#93c5fd", fontSize: 12, textTransform: "uppercase", letterSpacing: 1 },
  title: { margin: "8px 0", fontSize: 34 },
  subtitle: { margin: 0, color: "#cbd5e1", maxWidth: 860, lineHeight: 1.6 },
  grid: { display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))", gap: 14, background: "white", border: "1px solid #e2e8f0", borderRadius: 18, padding: 18 },
  field: { display: "flex", flexDirection: "column", gap: 6 },
  label: { fontSize: 12, color: "#475569", fontWeight: 800 },
  input: { border: "1px solid #cbd5e1", borderRadius: 10, padding: "10px 12px", fontSize: 14 },
  button: { alignSelf: "flex-start", border: 0, borderRadius: 12, padding: "12px 16px", background: "#2563eb", color: "white", fontWeight: 900, cursor: "pointer" },
  error: { background: "#fee2e2", color: "#991b1b", padding: 12, borderRadius: 12, border: "1px solid #fecaca" },
  success: { background: "#dcfce7", color: "#166534", padding: 12, borderRadius: 12, border: "1px solid #bbf7d0" },
};
