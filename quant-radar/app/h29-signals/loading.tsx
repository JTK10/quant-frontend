export default function Loading() {
  return (
    <div style={{ padding: "24px", color: "#94a3b8", fontFamily: "Inter, sans-serif" }}>
      <div style={{ height: 28, width: 220, background: "#1e293b", borderRadius: 6, marginBottom: 16 }} />
      <div style={{ display: "grid", gridTemplateColumns: "repeat(4, minmax(0, 1fr))", gap: 12, marginBottom: 18 }}>
        {[0, 1, 2, 3].map((i) => (
          <div key={i} style={{ height: 68, background: "#0f172a", border: "1px solid #1e293b", borderRadius: 10 }} />
        ))}
      </div>
      <div style={{ height: 340, background: "#0f172a", border: "1px solid #1e293b", borderRadius: 10 }} />
    </div>
  );
}

