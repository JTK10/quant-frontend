# Required deployment policy

Before any VM or Vercel deployment, read `DEPLOYMENT_RULES.md` in this repository and `/home/ubuntu/AGENTS.md` plus `/home/ubuntu/DEPLOYMENT_RULES.md` on the target VM. Follow the polling/cache/resource budgets, timestamped backups, isolated restarts and verification requirements. Preserve unrelated work and retired services. Do not regress bandwidth fixes.

---

# Cloud / Remote Operations Guide (Antigravity Remote Agents)

## 1. SSH Access to Production VMs
When running in Antigravity Remote Agents, `.agents/environment.json` runs `scripts/remote-env-setup.sh`, which hydrates `~/.ssh/oci` and `~/.ssh/config` from encrypted project environment variables (`OCI_SSH_KEY_B64`, `VM1_HOST`, `VM2_HOST`):
- **VM1 (`ssh vm1`):** `footprint` (1 GB RAM Ubuntu) — H29 Swing, Chart Stream, Morning Telegram Health Card.
- **VM2 (`ssh vm2`):** `ocelot` (1 GB RAM Ubuntu) — Ocelot capture, Intraday Boost / R.Fac / Pullbacks / OB supply, Kairos H29, H29 Signals, Nifty H29 Sniper, H29 Telegram Relay.
- **1 GB RAM Constraint:** Never install heavy packages, compilers, or background daemons on VM1 or VM2. Keep VM inspection scripts stdlib-only and read-only.

## 2. Active Production Services & Key Paths

### VM1 (`ssh vm1`)
- **H29 Swing Bot:** `/home/ubuntu/h29_swing/h29_swing_bot.py` (synced with `backend/h29_swing/h29_swing_bot.py`)
  - SQLite DB: `/home/ubuntu/h29_swing/data/nse_swing_vm.db` (always open read-only with `file:...?mode=ro`, `uri=True` for audits!)
  - Snapshot: `/home/ubuntu/h29_swing/data/h29_swing_latest.json`
  - Logs: `/home/ubuntu/h29_swing/logs/h29_swing.log`
  - Timers: `h29-swing-{open,mtm,entry,eod}.timer`
- **Live Charts Stream:** `chart-stream.service` (`/home/ubuntu/chart-stream/server.py`, synced with `backend/chart-stream/server.py` — also serves read-only `GET /health` and `GET /active-bars` for live per-tick forming 5m bars), `panther-candles-refresh.timer`, `chart-history-build.timer`
- **Morning Telegram Health Card (09:25 IST):** `/home/ubuntu/caracal/caracal_health.py` (`caracal-health.timer`). Supports `--dry-run`.
- **Personal Trading Journal & Pre-09:15 F&O Brief:** `/home/ubuntu/trading-journal/` (`trading-journal.service` + `trading-journal-brief.timer` @ 08:45 IST Mon–Fri; synced with `backend/trading_journal/`). SQLite DB (`journal.db`), auto-exported `journal.csv`/`journal.md`, pluggable LLM adapter (`LLM_PROVIDER=gemini|openai|openrouter|groq`), ORDS snapshot `source="rk_journal"` + web commands `source="rk_journal_cmd"`, double-locked `/journal` UI (`JOURNAL_LOCK_PASSCODE`).

### VM2 (`ssh vm2`)
- **Ocelot (`ocelot.service`):** `/home/ubuntu/ocelot/` (Python venv: `/home/ubuntu/ocelot/venv/bin/python`, log: `/home/ubuntu/ocelot/logs/ocelot.log`)
  - **Intraday Boost / R.Fac / Clear-Sky / `5m L=15` OB Supply (`ob_r`/`ob_s`):** `rusty_rfac.py` + `rusty_rfac_data/` + `data/bars5.csv.gz`
  - **Pullbacks:** `rusty_pullback.py` + `rusty_pullback_data/v2_YYYY-MM-DD.json` & `seed_v54.json`
  - **Kairos H29 & H29 Signals:** `kairos_h29_live.py` + `test_kairos_h29_live.py` + `kairos_h29_data/state_YYYY-MM-DD.json` (ATM → ITM1 → OTM1 strike selector, spread ≤ 5%, ₹45k 1-lot cap, OI Wall ≥ 1.0%, OI Flow > 0)
  - **Nifty H29 Sniper:** `nifty_h29_live.py` + `nifty_h29_data/state_YYYY-MM-DD.json`
  - **Dynamic RVOL Surge & R29 Signals (`P ≥ 97` + `Z_rvol` + `★ PRIME ₹10Cr+`):** `rvol_surge_live.py` (synced with `backend/rvol_surge/rvol_surge_live.py`) + `rvol_surge_data/YYYY-MM-DD.json` (`confirmed`, `forming`, `on_deck`, `sectors`, `regime`, `debug.p97_rejects`). Publishes ORDS `source="rvol_surge"` (5m confirmed + `PDH/PDL✓`, `Green Channel EMA9±1.25×ATR14`, `Run3 ≤ 0.80%`, `5m Cash Turnover ≥ ₹10Cr`, `Sector Mean ≥ 0.40`, `ATM Spread/OI/IV`, `on_deck`, `sectors`) & `source="rvol_surge_live"` (per-tick forming via VM1 `/active-bars`, `Raw RVOL ≥ 2.5×`). Surfaced on dedicated `/r29-signals` (plus slim strip on `/intraday-boost`).
  - **Kairos R29 (`kairos_r29` / `r29_control`):** `kairos_r29_live.py` + `test_kairos_r29_live.py` (synced with `backend/kairos_r29/`) + `kairos_r29_data/state_YYYY-MM-DD.json`. Auto-trades strictly `★ PRIME ₹10Cr+` (Max 1 Auto/Day FCFS, `09:30–12:30 IST`, `+1.00%` spot target / `-0.75%` 5m SL) + Manual Forward-Test Ticket, with all 4 real-money 15s safeguards (`Exch SL -28%`, `Opt Guard -25%`, `Live Spot Hard SL -1.00%`, `+25% Opt Profit-Lock`, `1 Lot`, `Spread ≤ 2.5%`, `DTE ≥ 5`). Surfaced on `/kairos?engine=kairos_r29`.
  - **Option Chains (read-only safe):** `/home/ubuntu/pallas/input/YYYYMMDD-HHMM.json`
- **H29 / R29 Telegram Signal Relay (`telegram-signals.service`):** `/home/ubuntu/telegram-signals/telegram_signal_relay.py` (synced with `backend/telegram_alerts/telegram_signal_relay.py`) — sends **ONLY** H29 Signals, Kairos H29 Entry, Nifty H29 Signal, R29 Signals (`★ PRIME ₹10Cr+` / `A+ FRESH ₹10Cr+` / 0-OB A+), and Kairos R29 Entry. Supports `--probe`.

## 2b. Live Market Cloud Debug Commands (Dynamic RVOL Surge)
If something looks off during live market (`09:30–12:30 IST`), run these read-only checks from Antigravity Cloud:
- **Check VM1 live tick bar feed:** `ssh vm1 "curl -sS http://127.0.0.1:8765/health && echo '' && curl -sS http://127.0.0.1:8765/active-bars | head -c 300"`
- **Check VM2 live state, `live_p97`, confirmed/forming & exact reject reasons:** `ssh vm2 "cat /home/ubuntu/ocelot/rvol_surge_data/$(TZ=Asia/Kolkata date +%F).json | python3 -m json.tool | head -n 100"`
- **Check VM2 Ocelot RVOL Surge logs:** `ssh vm2 "grep -E 'rvol_surge' /home/ubuntu/ocelot/logs/ocelot.log | tail -n 30"`
- **Check Telegram A+ delivery & health:** `ssh vm2 "cat /home/ubuntu/telegram-signals/health.json && echo '' && cat /home/ubuntu/telegram-signals/state.json"`
- **Check UI API directly:** `/api/rvol-surge?date=YYYY-MM-DD` (surfaced as slim collapsible strip + `⚡ RVOL Surge` pill inside `/intraday-boost`).

## 3. Frontend (`quant-radar/`)
- Next.js 16 app auto-deployed to Vercel on push to `origin/main` (default landing page: `/intraday-boost`).
- Key verification commands:
  - `cd quant-radar && node --experimental-strip-types scripts/test-swing-supply.mjs`
  - `cd quant-radar && npm run build`
- Watch out for snapshot field whitelists when adding new ORDS fields:
  - Intraday Boost / Rusty fields: `quant-radar/utils/rustyHistory.ts` (`projectRustySnapshot`) + `quant-radar/utils/rfacSector.ts`
  - Kairos H29 / H29 Signals fields: `quant-radar/utils/backend.ts` (`normalizePantherSignals`)

## 4. Hard Safety Rules
1. **NEVER open live `/home/ubuntu/ocelot/data/ocelot.duckdb` directly while `ocelot.service` is running.** Use `/home/ubuntu/pallas/input/*.json`, `v2_*.json`, or `data/bars5.csv.gz`.
2. **NEVER print, echo, commit, or upload secrets** (`tokens.json`, `ords.json`, `private.env`, `.panther_env`, `.env.local`, SSH keys, `OCI_SSH_KEY_B64`).
3. **Before any VM edit:** create a timestamped backup (`.bak_YYYYMMDD_<tag>`), run `py_compile` + unit tests, restart **only** the affected service, and verify `ActiveState=active`, `NRestarts=0`, and startup log health.
4. **Communication style:** concise replies, tables over prose, result + key numbers + next action.
