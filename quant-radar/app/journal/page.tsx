import { isJournalUnlocked, journalLockConfigured } from "@/utils/journalLock";
import JournalClient from "./JournalClient";

export const dynamic = "force-dynamic";
export const metadata = { title: "Personal Journal | Quant Radar" };

export default async function JournalPage() {
  const configured = journalLockConfigured();
  const unlocked = configured ? await isJournalUnlocked() : false;
  return <JournalClient initialConfigured={configured} initialUnlocked={unlocked} />;
}
