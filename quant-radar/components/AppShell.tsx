"use client";
import { usePathname } from "next/navigation";
import { useEffect, useState, type ReactNode } from "react";
import { ChartsNavigationContext } from "./ChartsNavigation";
import NavSidebar from "./NavSidebar";
import StockHoverMiniChart from "./StockHoverMiniChart";
import Link from "next/link";
export default function AppShell({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const [navigationHidden, setNavigationHidden] = useState(false);
  const [boostHidden, setBoostHidden] = useState(false);
  const boost = pathname === "/intraday-boost" || pathname === "/intraday-boost-2" || pathname === "/neo" || pathname === "/neo-carbon";
  useEffect(() => {
    try { setBoostHidden(localStorage.getItem("boost-nav-folded") === "1"); } catch { }
  }, []);
  const toggleBoost = () => {
    try { localStorage.setItem("boost-nav-folded", boostHidden ? "0" : "1"); } catch { }
    setBoostHidden(!boostHidden);
  };
  if (pathname === "/login") return <>{children}</>;
  return <ChartsNavigationContext.Provider value={boost ? { hidden: boostHidden, toggle: toggleBoost } : { hidden: navigationHidden, toggle: () => setNavigationHidden(v => !v) }}><div className="min-h-screen lg:flex" data-chart-navigation-hidden={pathname === "/charts" && navigationHidden ? "true" : undefined}><NavSidebar hidden={boost ? boostHidden : pathname === "/charts" && navigationHidden} /><main className="min-w-0 flex-1">{children}</main><StockHoverMiniChart /><div className="fixed right-4 bottom-4 z-50 flex gap-2"><Link href="/settings/password" className="rounded-lg border border-border2 bg-surface px-3 py-2 text-xs text-muted2 hover:text-text2">Change password</Link><form action="/api/auth/logout" method="post"><button className="rounded-lg border border-border2 bg-surface px-3 py-2 text-xs text-muted2 hover:text-text2">Sign out</button></form></div></div></ChartsNavigationContext.Provider>;
}
