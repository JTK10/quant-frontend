import { investVaultConfigured, isInvestVaultUnlocked } from "@/utils/investVault";
import JournalClient from "./JournalClient";

export const dynamic = "force-dynamic";
export const metadata = { title: "Personal Journal | Quant Radar" };

export default async function JournalPage() {
  const configured = investVaultConfigured();
  const unlocked = configured ? await isInvestVaultUnlocked() : false;
  return <JournalClient initialConfigured={configured} initialUnlocked={unlocked} />;
}
