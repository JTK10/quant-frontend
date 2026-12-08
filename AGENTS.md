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
- **Live Charts Stream:** `chart-stream.service`, `panther-candles-refresh.timer`, `chart-history-build.timer`
- **Morning Telegram Health Card (09:25 IST):** `/home/ubuntu/caracal/caracal_health.py` (`caracal-health.timer`). Supports `--dry-run`.

### VM2 (`ssh vm2`)
- **Ocelot (`ocelot.service`):** `/home/ubuntu/ocelot/` (Python venv: `/home/ubuntu/ocelot/venv/bin/python`, log: `/home/ubuntu/ocelot/logs/ocelot.log`)
  - **Intraday Boost / R.Fac / Clear-Sky / `5m L=15` OB Supply (`ob_r`/`ob_s`):** `rusty_rfac.py` + `rusty_rfac_data/` + `data/bars5.csv.gz`
  - **Pullbacks:** `rusty_pullback.py` + `rusty_pullback_data/v2_YYYY-MM-DD.json` & `seed_v54.json`
  - **Kairos H29 & H29 Signals:** `kairos_h29_live.py` + `test_kairos_h29_live.py` + `kairos_h29_data/state_YYYY-MM-DD.json` (ATM → ITM1 → OTM1 strike selector, spread ≤ 5%, ₹45k 1-lot cap, OI Wall ≥ 1.0%, OI Flow > 0)
  - **Nifty H29 Sniper:** `nifty_h29_live.py` + `nifty_h29_data/state_YYYY-MM-DD.json`
  - **Option Chains (read-only safe):** `/home/ubuntu/pallas/input/YYYYMMDD-HHMM.json`
- **H29 Telegram Signal Relay (`telegram-signals.service`):** `/home/ubuntu/telegram-signals/telegram_signal_relay.py` (synced with `backend/telegram_alerts/telegram_signal_relay.py`) — sends **ONLY** H29 Signals, Kairos H29 Entry, and Nifty H29 Signal. Supports `--probe`.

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
