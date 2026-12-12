import { getH29SwingPayloadJson } from "@/utils/h29SwingFeed";
import H29SwingClient, { type H29SwingPayload } from "./H29SwingClient";

export const dynamic = "force-dynamic";
export const metadata = { title: "H29 Swing Trade | Quant Radar" };

async function getInitialSnapshot(): Promise<H29SwingPayload | null> {
  try {
    const raw = await getH29SwingPayloadJson(false);
    if (!raw) return { available: false, brand: "H29 SWING TRADE" };
    return JSON.parse(raw) as H29SwingPayload;
  } catch {
    return null;
  }
}

export default async function H29SwingPage() {
  const initial = await getInitialSnapshot();
  return <H29SwingClient initialData={initial} />;
}
