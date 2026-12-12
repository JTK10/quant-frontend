export default function Loading() {
  return (
    <div style={{ padding: "20px", color: "#94a3b8", fontFamily: "Inter, sans-serif" }}>
      <div style={{ height: 26, width: 210, background: "#1e293b", borderRadius: 6, marginBottom: 14 }} />
      <div style={{ display: "grid", gridTemplateColumns: "repeat(2, minmax(0, 1fr))", gap: 14 }}>
        <div style={{ height: 420, background: "#0f172a", border: "1px solid #1e293b", borderRadius: 10 }} />
        <div style={{ height: 420, background: "#0f172a", border: "1px solid #1e293b", borderRadius: 10 }} />
      </div>
    </div>
  );
}

