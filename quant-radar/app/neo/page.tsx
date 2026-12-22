import NeoClient from "./NeoClient";

export const dynamic = "force-dynamic";
export const metadata = { title: "Neo | Quant Radar" };

function todayIstIso(): string {
  const now = new Date();
  const ist = new Date(now.getTime() + 5.5 * 3600 * 1000);
  return ist.toISOString().slice(0, 10);
}

export default function NeoPage() {
  return <NeoClient initialDate={todayIstIso()} />;
}
