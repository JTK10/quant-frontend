import { getInternalApiUrl, fetchInternalApi } from "@/utils/internalApi";
import H29SwingClient, { type H29SwingPayload } from "./H29SwingClient";

export const dynamic = "force-dynamic";
export const metadata = { title: "H29 Swing Trade | Quant Radar" };

async function getInitialSnapshot(): Promise<H29SwingPayload | null> {
  try {
    const url = await getInternalApiUrl("/api/h29-swing");
    const r = await fetchInternalApi(url, { cache: "no-store" });
    if (!r.ok) return null;
    return (await r.json()) as H29SwingPayload;
  } catch {
    return null;
  }
}

export default async function H29SwingPage() {
  const initial = await getInitialSnapshot();
  return <H29SwingClient initialData={initial} />;
}
