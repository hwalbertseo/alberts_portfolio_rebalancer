import { Link } from "react-router-dom";

export default function Navbar() {
  return (
    <nav style={styles.nav}>
      <div style={styles.brand}>Stonks?</div>
      <div style={styles.links}>
        <Link to="/portfolio" style={styles.link}>Portfolio</Link>
        <Link to="/rebalancing-bot" style={styles.link}>Rebalancing Bot</Link>
        <Link to="/backtester" style={styles.link}>Backtester</Link>
        <Link to="/settings" style={styles.link}>Settings</Link>
      </div>
    </nav>
  );
}

const styles: Record<string, React.CSSProperties> = {
  nav: {
    display: "flex",
    justifyContent: "space-between",
    alignItems: "center",
    padding: "16px 24px",
    borderBottom: "1px solid #ddd",
    background: "white",
    position: "sticky",
    top: 0,
    zIndex: 10,
  },
  brand: {
    fontWeight: 800,
    fontSize: 20,
    whiteSpace: "nowrap",
  },
  links: {
    display: "flex",
    gap: 16,
    flexWrap: "wrap",
    justifyContent: "flex-end",
  },
  link: {
    textDecoration: "none",
    color: "#111827",
    fontWeight: 600,
  },
};
