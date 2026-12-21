export default function IntradayBoost2Loading() {
  return (
    <div style={{ maxWidth: 1520, margin: "0 auto", padding: "20px 22px 48px", color: "#94a3b8" }}>
      <div style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: 18 }}>
        <div style={{ width: 220, height: 26, borderRadius: 8, background: "#0e1526" }} />
        <div style={{ width: 110, height: 22, borderRadius: 999, background: "#131d36" }} />
      </div>
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(190px,1fr))", gap: 10, marginBottom: 14 }}>
        {[0, 1, 2, 3, 4].map((i) => (
          <div key={i} style={{ height: 78, borderRadius: 12, background: "#0e1526", border: "1px solid #1e2d4d" }} />
        ))}
      </div>
      <div style={{ height: 96, borderRadius: 12, background: "#0e1526", border: "1px solid #1e2d4d", marginBottom: 14 }} />
      <div style={{ height: 420, borderRadius: 12, background: "#0e1526", border: "1px solid #1e2d4d" }} />
    </div>
  );
}
