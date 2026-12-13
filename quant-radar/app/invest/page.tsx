import { getInvestSnapshotCached } from "@/utils/investFeed";
import { investVaultConfigured, isInvestVaultUnlocked } from "@/utils/investVault";
import InvestClient, { type InvestSnapshot } from "./InvestClient";
import InvestLockScreen from "./InvestLockScreen";

export const dynamic = "force-dynamic";

export default async function InvestPage() {
  if (!(await isInvestVaultUnlocked())) {
    return <InvestLockScreen configured={investVaultConfigured()} />;
  }

  let initial: InvestSnapshot | null = null;
  let initialError: string | null = null;
  try {
    initial = (await getInvestSnapshotCached()) as InvestSnapshot | null;
  } catch (err) {
    initialError = err instanceof Error ? err.message : "Failed to load Invest AI snapshot";
  }
  return <InvestClient initialData={initial} initialError={initialError} />;
}
