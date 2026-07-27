import { Link, useParams } from "react-router-dom";

export default function StockDetailPage() {
  const { ticker } = useParams();
  return (
    <div style={styles.card}>
      <p style={styles.eyebrow}>Scanner removed</p>
      <h1 style={styles.title}>{ticker?.toUpperCase() || "Stock detail"}</h1>
      <p style={styles.text}>
        The scanner/detail workflow has been removed from this prototype. The app is now centered on
        strategy research and leakage-resistant backtests.
      </p>
      <Link to="/backtester" style={styles.link}>Go to Backtester</Link>
    </div>
  );
}

const styles: Record<string, React.CSSProperties> = {
  card: {
    maxWidth: 760,
    margin: "0 auto",
    background: "white",
    border: "1px solid #e2e8f0",
    borderRadius: 18,
    padding: 28,
    boxShadow: "0 10px 28px rgba(15, 23, 42, 0.08)",
  },
  eyebrow: { margin: 0, color: "#64748b", fontSize: 12, textTransform: "uppercase", letterSpacing: 1 },
  title: { margin: "8px 0", fontSize: 32, color: "#0f172a" },
  text: { color: "#475569", lineHeight: 1.65 },
  link: { color: "#2563eb", fontWeight: 800, textDecoration: "none" },
};
