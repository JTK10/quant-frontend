"""Notifications only: fresh H29 Signals, Kairos H29 Entry, Nifty H29 Sniper Signal, and RVOL Surge A+.

Reads VM2 local atomic state files written by ocelot.service (kairos_h29_data,
nifty_h29_data, and rvol_surge_data). Zero broker calls, zero ORDS polling, idempotent persist-before-send.
Legacy Pallas, Kairos 2.0, and Rusty CE OI Sharp Drop alerts are disabled.
"""
import argparse
import json
import math
import os
import re
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

IST = ZoneInfo('Asia/Kolkata')
ROOT = Path(os.environ.get('TELEGRAM_RELAY_ROOT', '/home/ubuntu/telegram-signals'))
KAIROS_H29_DIR = Path(os.environ.get('KAIROS_H29_DATA_DIR', '/home/ubuntu/ocelot/kairos_h29_data'))
KAIROS_R29_DIR = Path(os.environ.get('KAIROS_R29_DATA_DIR', '/home/ubuntu/ocelot/kairos_r29_data'))
NIFTY_H29_DIR = Path(os.environ.get('NIFTY_H29_DATA_DIR', '/home/ubuntu/ocelot/nifty_h29_data'))
RVOL_SURGE_DIR = Path(os.environ.get('RVOL_SURGE_DATA_DIR', '/home/ubuntu/ocelot/rvol_surge_data'))
INTRADAY_BLAST_DIR = Path(os.environ.get('INTRADAY_BLAST_DATA_DIR', '/home/ubuntu/ocelot/intraday_blast_data'))
SCOUT_V2_DIR = Path(os.environ.get('SCOUT_V2_DATA_DIR', '/home/ubuntu/ocelot/scout_v2_data'))
NEO_DIR = Path(os.environ.get('NEO_DATA_DIR', '/home/ubuntu/ocelot/neo_data'))
MAX_AGE = 900  # 15-minute freshness window (allows 5m cut + polling jitter, blocks stale replays)
HM_RE = re.compile(r'^(?:09|1[0-5]):[0-5][0-9]$')


def is_num(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def day(now):
    return datetime.fromtimestamp(now, IST).date().isoformat()


def cut_epoch(day_iso, hm_str):
    hm = str(hm_str or '').strip()[:5]
    if not HM_RE.fullmatch(hm):
        return None
    return datetime.fromisoformat(f'{day_iso}T{hm}:00').replace(tzinfo=IST).timestamp()


def save(path, data):
    temp = path.with_suffix('.tmp')
    with temp.open('w', encoding='utf-8') as f:
        os.chmod(temp, 0o600)
        json.dump(data, f, allow_nan=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp, path)


def bounded_json(req):
    with urllib.request.urlopen(req, timeout=10) as response:
        data = response.read(2_000_001)
        if len(data) > 2_000_000:
            raise ValueError('Response exceeds size bound')
        return json.loads(data)


def read_state_file(path, limit=500_000):
    if not path.exists():
        return None
    if path.stat().st_size > limit:
        raise ValueError(f'State file exceeds size bound: {path.name}')
    return json.loads(path.read_text(encoding='utf-8'))


def h29_signals_alerts(state_doc, now, enabled_at):
    """Alert once per passing H29 Signals stock/side on today's session."""
    if not isinstance(state_doc, dict):
        return []
    today = day(now)
    if state_doc.get('date') != today:
        return []
    signals = state_doc.get('signals')
    if not isinstance(signals, list):
        return []

    alerts = []
    for sig in signals[:100]:
        if not isinstance(sig, dict):
            continue
        sym = str(sig.get('sym') or '').strip().upper()
        side = str(sig.get('side') or '').strip().upper()
        cut = str(sig.get('cut') or '').strip()[:5]
        if not sym or side not in ('BULL', 'BEAR'):
            continue
        issued = cut_epoch(today, cut)
        if issued is None or not (enabled_at <= issued <= now + 60) or (now - issued) > MAX_AGE:
            continue

        pb_num = sig.get('pb_num')
        pb_tag = f'PB{int(pb_num)}' if is_num(pb_num) else 'PB'
        spot = sig.get('signal_spot')
        rfac = sig.get('rfac')
        rk = sig.get('rfac_rank')
        score = sig.get('h29_score')
        ow = sig.get('oi_wall_pct')
        of = sig.get('oi_flow')
        strike = sig.get('strike')
        opt_ltp = sig.get('opt_ltp')
        leg = 'CE' if side == 'BULL' else 'PE'

        line1 = f"H29 SIGNAL · {side} ({pb_tag})"
        line2 = f"{sym} · {cut} IST" + (f" · Spot ₹{float(spot):,.2f}" if is_num(spot) else "")
        parts3 = []
        if is_num(rfac):
            parts3.append(f"R.Fac {float(rfac):.2f}" + (f" (#{int(rk)})" if is_num(rk) else ""))
        if is_num(score):
            parts3.append(f"Score {float(score):.2f}")
        if is_num(ow):
            parts3.append(f"OI Wall {float(ow):.2f}%")
        if is_num(of):
            parts3.append(f"Flow {float(of):+.1f}")
        lines = [line1, line2]
        if parts3:
            lines.append(" · ".join(parts3))
        if is_num(strike):
            k_str = str(int(strike)) if float(strike).is_integer() else f"{float(strike):g}"
            opt_line = f"Option {k_str} {leg}" + (f" · LTP ₹{float(opt_ltp):.2f}" if is_num(opt_ltp) else "")
            lines.append(opt_line)
        lines.append("https://quant-radar-ai.vercel.app/h29-signals")
        alerts.append({'id': f'h29sig|{today}|{sym}|{side}', 'issued': issued, 'text': "\n".join(lines)})
    return alerts


def kairos_h29_entry_alerts(state_doc, now, enabled_at):
    """Alert once per Kairos H29 option ENTRY (auto or manual); no EXIT/SKIP/MTM alerts."""
    if not isinstance(state_doc, dict):
        return []
    today = day(now)
    if state_doc.get('date') != today:
        return []
    positions = state_doc.get('positions')
    if not isinstance(positions, list):
        return []

    alerts = []
    for pos in positions[:50]:
        if not isinstance(pos, dict):
            continue
        sig_id = str(pos.get('signal_id') or '').strip()
        sym = str(pos.get('symbol') or '').strip().upper()
        side = str(pos.get('side') or '').strip().upper()
        entry_cut = str(pos.get('entry_cut') or '').strip()[:5]
        if not sig_id or not sym or side not in ('BULL', 'BEAR'):
            continue
        issued = cut_epoch(today, entry_cut)
        if issued is None or not (enabled_at <= issued <= now + 60) or (now - issued) > MAX_AGE:
            continue

        origin = str(pos.get('origin') or 'auto').upper()
        contract = str(pos.get('contract_name') or f"{sym} {pos.get('strike', '')} {pos.get('leg', '')}").strip()
        stype = str(pos.get('strike_type') or 'ATM').upper()
        fill = pos.get('entry_fill')
        qty = pos.get('quantity')
        lots = pos.get('lots')
        cap = pos.get('capital_used')
        spot = pos.get('entry_spot')
        score = pos.get('h29_score')
        rfac = pos.get('rfac')
        rk = pos.get('rfac_rank')

        lines = [
            f"KAIROS H29 · ENTRY ({origin})",
            f"{contract} ({stype}) · {entry_cut} IST",
        ]
        fill_parts = []
        if is_num(fill):
            fill_parts.append(f"Fill ₹{float(fill):.2f}")
        if is_num(qty) and is_num(lots):
            fill_parts.append(f"Qty {int(qty)} ({int(lots)} lot{'s' if int(lots) != 1 else ''})")
        if is_num(cap):
            fill_parts.append(f"Cap ₹{float(cap):,.0f}")
        if fill_parts:
            lines.append(" · ".join(fill_parts))
        meta_parts = []
        if is_num(spot):
            meta_parts.append(f"Spot ₹{float(spot):,.2f}")
        if is_num(score):
            meta_parts.append(f"Score {float(score):.2f}")
        if is_num(rfac):
            meta_parts.append(f"R.Fac {float(rfac):.2f}" + (f" (#{int(rk)})" if is_num(rk) else ""))
        if meta_parts:
            lines.append(" · ".join(meta_parts))
        lines.append("https://quant-radar-ai.vercel.app/kairos")
        alerts.append({'id': f'h29entry|{today}|{sig_id}', 'issued': issued, 'text': "\n".join(lines)})
    return alerts


def nifty_h29_alerts(state_doc, now, enabled_at):
    """Alert once per Nifty H29 Sniper signal on today's session."""
    if not isinstance(state_doc, dict):
        return []
    today = day(now)
    if state_doc.get('date') != today:
        return []
    signals = state_doc.get('signals')
    if not isinstance(signals, list):
        return []

    alerts = []
    for sig in signals[:50]:
        if not isinstance(sig, dict):
            continue
        side = str(sig.get('side') or '').strip().upper()
        entry_hm = str(sig.get('entry_time') or sig.get('time') or '').strip()[:5]
        if side not in ('BULL', 'BEAR'):
            continue
        issued = cut_epoch(today, entry_hm)
        if issued is None or not (enabled_at <= issued <= now + 60) or (now - issued) > MAX_AGE:
            continue

        entry = sig.get('entry')
        target = sig.get('target')
        stop = sig.get('stop')
        lead = sig.get('lead')
        n50_ret = sig.get('n50_ret')
        breadth = sig.get('breadth')

        lines = [
            f"NIFTY H29 SNIPER · {side}",
            f"{entry_hm} IST" + (f" · Entry {float(entry):,.2f}" if is_num(entry) else ""),
        ]
        lvl_parts = []
        if is_num(target):
            lvl_parts.append(f"Target {float(target):,.2f} (+0.20%)")
        if is_num(stop):
            lvl_parts.append(f"Close SL {float(stop):,.2f} (-0.25%)")
        if lvl_parts:
            lines.append(" · ".join(lvl_parts))
        ctx_parts = []
        if is_num(lead):
            ctx_parts.append(f"BNF Lead {float(lead):+.2f}%")
        if is_num(n50_ret):
            ctx_parts.append(f"N50 {float(n50_ret):+.2f}%")
        if is_num(breadth):
            ctx_parts.append(f"Breadth {float(breadth):.0f}%")
        if ctx_parts:
            lines.append(" · ".join(ctx_parts))
        lines.append("https://quant-radar-ai.vercel.app/nifty-signals")
        alerts.append({'id': f'niftyh29|{today}|{entry_hm}|{side}', 'issued': issued, 'text': "\n".join(lines)})
    return alerts


def rvol_surge_alerts(state_doc, now, enabled_at):
    """Alert once per confirmed A+ Dynamic RVOL Surge signal (strictly 0-OB Clear Sky)."""
    if not isinstance(state_doc, dict):
        return []
    today = day(now)
    if state_doc.get('date') != today:
        return []
    confirmed = state_doc.get('confirmed')
    if not isinstance(confirmed, list):
        return []

    alerts = []
    for sig in confirmed[:60]:
        if not isinstance(sig, dict):
            continue
        if not sig.get('a_plus') or sig.get('ob_cnt') != 0:
            continue
        bar_hm_chk = str(sig.get('bar_hm') or '').strip()[:5]
        # After 12:30 IST (PM BONUS), only ping Telegram for strict PRIME Rs 10Cr+ setups
        if bar_hm_chk > '12:30' and not sig.get('prime_10cr'):
            continue
        sym = str(sig.get('sym') or '').strip().upper()
        side = str(sig.get('side') or '').strip().upper()
        bar_hm = str(sig.get('bar_hm') or '').strip()[:5]
        cut = str(sig.get('cut') or bar_hm).strip()[:5]
        if not sym or side not in ('BULL', 'BEAR'):
            continue
        issued = cut_epoch(today, cut)
        if issued is None or not (enabled_at <= issued <= now + 60) or (now - issued) > MAX_AGE:
            continue

        entry = sig.get('entry')
        rvol = sig.get('rvol')
        p97 = sig.get('p97')
        z = sig.get('z')
        surge = sig.get('surge')
        rfac = sig.get('rfac')
        rk = sig.get('rfac_rank')
        body = sig.get('body')
        ob_cnt = sig.get('ob_cnt')
        sl_px = sig.get('sl_px')
        t1_px = sig.get('t1_px')
        t2_px = sig.get('t2_px')

        tags = []
        if ob_cnt == 0:
            tags.append('0-OB Clear Sky')
        if sig.get('pd_broken') is True:
            tags.append('PDH/PDL✓')
        if sig.get('gc_in') is True:
            tags.append('Green Ch✓')
        if is_num(z) and float(z) >= 3.0:
            tags.append(f'Z {float(z):.2f}')
        if is_num(rk) and int(rk) <= 10:
            tags.append(f'Top {int(rk)} R.Fac')

        is_prime = bool(sig.get('prime_10cr'))
        is_aplus10 = bool(sig.get('aplus_10cr'))
        if is_prime:
            tier_hdr = "★ R29 PRIME " + ("Dyn P80" if "turn_p80_floor" in sig else "₹10Cr+")
        elif is_aplus10:
            tier_hdr = "⚡ R29 A+ FRESH " + ("Dyn P80" if "turn_p80_floor" in sig else "₹10Cr+")
        else:
            tier_hdr = "⚡ RVOL SURGE SUPER A+" if (ob_cnt == 0 and is_num(z) and float(z) >= 3.0) else "⚡ RVOL SURGE A+"

        lines = [
            f"{tier_hdr} · {sym} ({side})",
            f"Bar {bar_hm} (Confirmed {cut} IST)" + (f" · Entry ₹{float(entry):,.2f}" if is_num(entry) else ""),
        ]
        rv_parts = []
        if is_num(rvol):
            rv_parts.append(f"RVOL {float(rvol):.1f}x")
        if is_num(p97):
            rv_parts.append(f"Live P97 {float(p97):.1f}x")
        if is_num(z):
            rv_parts.append(f"Z {float(z):.2f}")
        if is_num(surge):
            rv_parts.append(f"{float(surge):.1f}x base")
        if is_num(sig.get('turn_cr')):
            rv_parts.append(f"₹{float(sig['turn_cr']):.1f}Cr/5m")
        if rv_parts:
            lines.append(" · ".join(rv_parts))
        ctx_parts = []
        if is_num(rfac):
            ctx_parts.append(f"R.Fac {float(rfac):.2f}" + (f" (#{int(rk)})" if is_num(rk) else ""))
        if is_num(body):
            ctx_parts.append(f"Body {float(body):.2f}")
        if sig.get('sec_name') and is_num(sig.get('sec_score')):
            ctx_parts.append(f"{sig['sec_name']} {float(sig['sec_score']):+.2f}")
        if is_num(sig.get('atm_spread_pct')):
            ctx_parts.append(f"ATM Sp {float(sig['atm_spread_pct']):.1f}%")
        if is_num(sig.get('oi_flow')):
            ctx_parts.append(f"OI {float(sig['oi_flow']):+.1f}")
        if tags:
            ctx_parts.append(" · ".join(tags))
        if ctx_parts:
            lines.append(" · ".join(ctx_parts))
        if is_num(sl_px) and is_num(t1_px) and is_num(t2_px):
            lines.append(f"Ref SL(-0.75%) ₹{float(sl_px):,.2f} · T1(+1.0%) ₹{float(t1_px):,.2f} · T2(+2.0%) ₹{float(t2_px):,.2f}")
        lines.append("https://quant-radar-ai.vercel.app/r29-signals" if (is_prime or is_aplus10) else "https://quant-radar-ai.vercel.app/intraday-boost")
        alerts.append({'id': f'rvolsurge|{today}|{sym}|{side}', 'issued': issued, 'text': "\n".join(lines)})
    return alerts


def kairos_r29_entry_alerts(state_doc, now, enabled_at):
    """Alert once per Kairos R29 option ENTRY (auto PRIME Rs 10Cr+ or manual)."""
    if not isinstance(state_doc, dict):
        return []
    today = day(now)
    if state_doc.get('date') != today:
        return []
    positions = state_doc.get('positions')
    if not isinstance(positions, list):
        return []

    alerts = []
    for pos in positions[:50]:
        if not isinstance(pos, dict):
            continue
        sig_id = str(pos.get('signal_id') or '').strip()
        sym = str(pos.get('symbol') or '').strip().upper()
        side = str(pos.get('side') or '').strip().upper()
        entry_cut = str(pos.get('entry_cut') or '').strip()[:5]
        if not sig_id or not sym or side not in ('BULL', 'BEAR'):
            continue
        issued = cut_epoch(today, entry_cut)
        if issued is None or not (enabled_at <= issued <= now + 60) or (now - issued) > MAX_AGE:
            continue

        origin = str(pos.get('origin') or 'auto').upper()
        contract = str(pos.get('contract_name') or f"{sym} {pos.get('strike', '')} {pos.get('leg', '')}").strip()
        stype = str(pos.get('strike_type') or 'ATM').upper()
        fill = pos.get('entry_fill')
        qty = pos.get('quantity')
        lots = pos.get('lots')
        cap = pos.get('capital_used')
        spot = pos.get('entry_spot')
        turn_cr = pos.get('turn_cr')
        rvol = pos.get('rvol')
        rfac = pos.get('rfac')

        lines = [
            f"★ KAIROS R29 · ENTRY ({origin})",
            f"{contract} ({stype}) · {entry_cut} IST",
        ]
        fill_parts = []
        if is_num(fill):
            fill_parts.append(f"Fill ₹{float(fill):.2f}")
        if is_num(qty) and is_num(lots):
            fill_parts.append(f"Qty {int(qty)} ({int(lots)} lot{'s' if int(lots) != 1 else ''})")
        if is_num(cap):
            fill_parts.append(f"Cap ₹{float(cap):,.0f}")
        if fill_parts:
            lines.append(" · ".join(fill_parts))
        meta_parts = []
        if is_num(spot):
            meta_parts.append(f"Spot ₹{float(spot):,.2f}")
        if is_num(turn_cr):
            meta_parts.append(f"₹{float(turn_cr):.1f}Cr/5m")
        if is_num(rvol):
            meta_parts.append(f"RVOL {float(rvol):.1f}x")
        if is_num(rfac):
            meta_parts.append(f"R.Fac {float(rfac):.2f}")
        if meta_parts:
            lines.append(" · ".join(meta_parts))
        lines.append("https://quant-radar-ai.vercel.app/kairos?engine=kairos_r29")
        alerts.append({'id': f'r29entry|{today}|{sig_id}', 'issued': issued, 'text': "\n".join(lines)})
    return alerts


def intraday_blast_alerts(state_doc, now, enabled_at):
    """Alert once per ★ PURE ORB-BOX (Tier 3 + OI Trap + Dynamic ADR-Coil) Intraday Blast signal."""
    if not isinstance(state_doc, dict):
        return []
    today = day(now)
    if state_doc.get('date') != today:
        return []
    confirmed = state_doc.get('confirmed')
    if not isinstance(confirmed, list):
        return []

    alerts = []
    for sig in confirmed[:50]:
        if not isinstance(sig, dict):
            continue
        if not sig.get('is_pure_orb'):
            continue
        sym = str(sig.get('sym') or '').strip().upper()
        side = str(sig.get('side') or '').strip().upper()
        hm = str(sig.get('hm') or '').strip()[:5]
        line = str(sig.get('line') or '').strip().upper()
        if not sym or side not in ('BULL', 'BEAR') or not hm:
            continue
        issued = cut_epoch(today, hm)
        if issued is None or issued < enabled_at or now - issued > MAX_AGE:
            continue
        arrow = '🟢' if side == 'BULL' else '🔴'
        entry = sig.get('entry')
        oi_lv = sig.get('oi_level')
        t1_px = sig.get('t1_px')
        sl_px = sig.get('sl_px')
        opp = sig.get('opp_ratio')
        coil_adr = sig.get('coil_adr_pct')
        rvol = sig.get('rvol')
        surge = sig.get('surge3')
        turn = sig.get('turn_cr')
        lines = [
            "💥 INTRADAY BLAST · ★ " + ("MORNING BLAST" if sig.get("tier") == "MORNING_BLAST" else "PURE ORB-BOX"),
            f"{arrow} {sym} {side} @ {hm} IST · Broke {line} ₹{float(oi_lv):,.2f}" if is_num(oi_lv) else f"{arrow} {sym} {side} @ {hm} IST · {line}",
        ]
        px_parts = []
        if is_num(entry):
            px_parts.append(f"Entry ₹{float(entry):,.2f}")
        if is_num(t1_px):
            px_parts.append(f"T1 ₹{float(t1_px):,.2f} (+1%)")
        if is_num(sl_px):
            px_parts.append(f"SL ₹{float(sl_px):,.2f} (-0.75%)")
        if px_parts:
            lines.append(" · ".join(px_parts))
        meta = []
        if is_num(opp):
            meta.append(f"OI Trap {float(opp):.2f}x")
        if is_num(coil_adr):
            meta.append(f"Coil {float(coil_adr):.0f}% ADR")
        if is_num(rvol) and is_num(surge):
            meta.append(f"RVOL {float(rvol):.1f}x ({float(surge):.1f}x srg)")
        if is_num(turn):
            meta.append(f"₹{float(turn):.1f}Cr")
        if meta:
            lines.append(" · ".join(meta))
        lines.append(f"https://quant-radar-ai.vercel.app/intraday-blast?date={today}")
        alerts.append({
            'id': f'iblast|{today}|{sym}|{line}|{side}',
            'issued': issued,
            'text': "\n".join(lines),
        })
    return alerts


def scout_v2_alerts(state_doc, now, enabled_at):
    """Alert once per confirmed Scout V2 Final (Unified Top-6 + Adaptive OI) signal."""
    if not isinstance(state_doc, dict):
        return []
    today = day(now)
    if state_doc.get('date') != today:
        return []
    signals = state_doc.get('signals')
    if not isinstance(signals, list):
        return []

    alerts = []
    for sig in signals[:15]:
        if not isinstance(sig, dict):
            continue
        sym = str(sig.get('sym') or '').strip().upper()
        side = str(sig.get('side') or '').strip().upper()
        entry_bar = str(sig.get('entry_bar') or '').strip()[:5]
        if not sym or side not in ('BULL', 'BEAR') or not entry_bar:
            continue
        issued = cut_epoch(today, entry_bar)
        if issued is None or not (enabled_at <= issued <= now + 60) or (now - issued) > MAX_AGE:
            continue

        u_rk = sig.get('u_rank')
        u_rf = sig.get('u_rfac')
        entry = sig.get('entry')
        trigger = sig.get('trigger')
        sl_px = sig.get('sl_px')
        t1_px = sig.get('t1_px')
        t2_px = sig.get('t2_px')
        lvl = sig.get('level')
        wall_st = sig.get('wall_st')
        nw_dist = sig.get('next_wall_dist')
        nw_mult = sig.get('nw_mult')
        pcr_sh = sig.get('dir_pcr_shift')
        arrow = '🟢' if side == 'BULL' else '🔴'

        hdr = "◈ SCOUT V2"
        if is_num(u_rk):
            hdr += f" · #{int(u_rk)} UNIFIED"
        if is_num(u_rf):
            hdr += f" (R.Fac {float(u_rf):.2f})"
        lines = [hdr, f"{arrow} {sym} · {side} · {entry_bar} IST"]
        px_parts = []
        if is_num(entry):
            px_parts.append(f"Entry ₹{float(entry):,.2f}")
        if is_num(trigger):
            px_parts.append(f"Trigger ₹{float(trigger):,.2f}")
        if is_num(sl_px):
            px_parts.append(f"SL 0.75% ₹{float(sl_px):,.2f}")
        if px_parts:
            lines.append(" | ".join(px_parts))
        tgt_parts = []
        if is_num(t1_px):
            tgt_parts.append(f"+1% ₹{float(t1_px):,.2f}")
        if is_num(t2_px):
            tgt_parts.append(f"+2% ₹{float(t2_px):,.2f}")
        if tgt_parts:
            lines.append("Targets: " + " | ".join(tgt_parts))
        if side == 'BULL' and is_num(nw_dist) and is_num(nw_mult):
            oi_line = f"OI: CE Runway +{float(nw_dist):.2f}% ({float(nw_mult):.2f}×)"
            if is_num(wall_st):
                oi_line += f" · #1 CE ₹{float(wall_st):,.0f}"
            lines.append(oi_line)
        elif side == 'BEAR' and is_num(pcr_sh):
            oi_line = f"OI: CE/PE +{float(pcr_sh):.0f}%"
            if is_num(wall_st):
                oi_line += f" · #1 PE ₹{float(wall_st):,.0f}"
            lines.append(oi_line)
        lvl_lbl = 'PDH' if side == 'BULL' else 'PDL'
        lines.append((f"{lvl_lbl} ₹{float(lvl):,.2f} · " if is_num(lvl) else "") + "VWAP ✓ · 0 OB(2%)")
        lines.append(f"https://quant-radar-ai.vercel.app/scout-v2?date={today}")
        alerts.append({
            'id': f'scout_v2|{today}|{sym}|{side}',
            'issued': issued,
            'text': "\n".join(lines),
        })
    return alerts


def neo_alerts(state_doc, now, enabled_at):
    """Alert once per confirmed Neo Strike-Flip signal (from neo_data/YYYY-MM-DD.json)."""
    today = day(now)
    if not isinstance(state_doc, dict) or str(state_doc.get('date') or '') != today:
        return []
    signals = state_doc.get('signals')
    if not isinstance(signals, list):
        return []

    alerts = []
    for sig in signals[:30]:
        if not isinstance(sig, dict):
            continue
        sym = str(sig.get('sym') or '').strip().upper()
        side = str(sig.get('side') or '').strip().upper()
        hm = str(sig.get('hm') or '').strip()[:5]
        if not sym or side not in ('BULL', 'BEAR') or not hm:
            continue
        issued = cut_epoch(today, hm)
        if issued is None or not (enabled_at <= issued <= now + 60) or (now - issued) > MAX_AGE:
            continue

        entry = sig.get('entry')
        rvol = sig.get('rvol')
        slot_rf = sig.get('slot_rf')
        slot_rk = sig.get('slot_rf_rank')
        turn_cr = sig.get('turn_cr')
        arrow = '🟢' if side == 'BULL' else '🔴'

        hdr = "⚡ NEO · STRIKE-FLIP"
        rf_meta = []
        if is_num(slot_rk):
            rf_meta.append(f"#{int(slot_rk)}")
        if is_num(slot_rf):
            rf_meta.append(f"Slot-RF {float(slot_rf):.2f}")
        if rf_meta:
            hdr += f" ({' '.join(rf_meta)})"

        lines = [hdr, f"{arrow} {sym} · {side} · {hm} IST"]
        parts = []
        if is_num(entry):
            parts.append(f"Entry ₹{float(entry):,.2f}")
        if is_num(rvol):
            parts.append(f"RVOL {float(rvol):.1f}x")
        if is_num(turn_cr):
            parts.append(f"Turn ₹{float(turn_cr):.1f}Cr")
        if parts:
            lines.append(" | ".join(parts))
        lines.append(f"https://quant-radar-ai.vercel.app/neo?date={today}")
        alerts.append({
            'id': f'neo|{today}|{sym}|{side}',
            'issued': issued,
            'text': "\n".join(lines),
        })
    return alerts


class Relay:
    def __init__(self, persist=True, root=ROOT, kairos_dir=KAIROS_H29_DIR, nifty_dir=NIFTY_H29_DIR, rvol_surge_dir=RVOL_SURGE_DIR, kairos_r29_dir=KAIROS_R29_DIR, intraday_blast_dir=INTRADAY_BLAST_DIR, scout_v2_dir=SCOUT_V2_DIR, neo_dir=NEO_DIR):
        self.root = Path(root)
        self.kairos_dir = Path(kairos_dir)
        self.kairos_r29_dir = Path(kairos_r29_dir)
        self.nifty_dir = Path(nifty_dir)
        self.rvol_surge_dir = Path(rvol_surge_dir)
        self.intraday_blast_dir = Path(intraday_blast_dir)
        self.scout_v2_dir = Path(scout_v2_dir)
        self.neo_dir = Path(neo_dir)
        if persist:
            self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / 'state.json'
        now = time.time()
        self.state = (
            json.loads(self.path.read_text(encoding='utf-8'))
            if self.path.exists()
            else {'enabled_at': now, 'date': day(now), 'seen': {}}
        )
        self.state.setdefault('h29_enabled_at', now)
        if persist:
            save(self.path, self.state)

    def send(self, alert):
        identifier = alert['id']
        if identifier in self.state['seen'] and self.state['seen'][identifier]['status'] != 'retry':
            return
        previous = self.state['seen'].get(identifier, {})
        if time.time() < previous.get('retry_at', 0):
            return
        # Persist before transmission so ambiguous outcomes are never replayed.
        self.state['seen'][identifier] = {'status': 'sending', 'issued': alert['issued']}
        save(self.path, self.state)
        payload = json.dumps({
            'chat_id': os.environ['TELEGRAM_CHAT_ID'],
            'text': alert['text'],
            'disable_web_page_preview': True,
        }).encode('utf-8')
        req = urllib.request.Request(
            'https://api.telegram.org/bot' + os.environ['TELEGRAM_BOT_TOKEN'] + '/sendMessage',
            data=payload,
            headers={'Content-Type': 'application/json'},
        )
        try:
            result = bounded_json(req)
            self.state['seen'][identifier]['status'] = 'sent' if result.get('ok') else 'rejected'
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                retry_after = 60
                try:
                    body = json.loads(exc.read(16000))
                    retry_after = max(1, min(300, int(body.get('parameters', {}).get('retry_after', 60))))
                except (TypeError, ValueError):
                    pass
                self.state['seen'][identifier].update(status='retry', retry_at=time.time() + retry_after)
            else:
                self.state['seen'][identifier]['status'] = 'rejected' if 400 <= exc.code < 500 else 'uncertain'
            print('Telegram HTTP status:', exc.code, flush=True)
        except Exception as exc:
            self.state['seen'][identifier]['status'] = 'uncertain'
            print('Telegram delivery uncertain:', type(exc).__name__, flush=True)
        save(self.path, self.state)

    def poll(self, now=None):
        now = time.time() if now is None else float(now)
        today = day(now)
        if self.state.get('date') != today:
            self.state.update(date=today, seen={})
        cutoff = float(self.state.get('h29_enabled_at', self.state.get('enabled_at', now)))
        alerts = []
        errors = {}

        # 1. H29 Signals + Kairos H29 Entry (from local kairos_h29_data/state_YYYY-MM-DD.json)
        try:
            k_state = read_state_file(self.kairos_dir / f'state_{today}.json')
            if k_state:
                alerts.extend(h29_signals_alerts(k_state, now, cutoff))
                alerts.extend(kairos_h29_entry_alerts(k_state, now, cutoff))
        except Exception as exc:
            errors['kairos_h29'] = type(exc).__name__

        # 2. Nifty H29 Sniper Signal (from local nifty_h29_data/state_YYYY-MM-DD.json)
        try:
            n_state = read_state_file(self.nifty_dir / f'state_{today}.json')
            if n_state:
                alerts.extend(nifty_h29_alerts(n_state, now, cutoff))
        except Exception as exc:
            errors['nifty_h29'] = type(exc).__name__

        # 3. Dynamic RVOL Surge / R29 Signals Confirmed (from local rvol_surge_data/YYYY-MM-DD.json)
        try:
            rs_state = read_state_file(self.rvol_surge_dir / f'{today}.json')
            if rs_state:
                alerts.extend(rvol_surge_alerts(rs_state, now, cutoff))
        except Exception as exc:
            errors['rvol_surge'] = type(exc).__name__

        # 4. Kairos R29 Entry (from local kairos_r29_data/state_YYYY-MM-DD.json)
        try:
            kr29_state = read_state_file(self.kairos_r29_dir / f'state_{today}.json')
            if kr29_state:
                alerts.extend(kairos_r29_entry_alerts(kr29_state, now, cutoff))
        except Exception as exc:
            errors['kairos_r29'] = type(exc).__name__

        # 5. Intraday Blast ★ PURE ORB-BOX (from local intraday_blast_data/YYYY-MM-DD.json)
        try:
            ib_state = read_state_file(self.intraday_blast_dir / f'{today}.json')
            if ib_state:
                alerts.extend(intraday_blast_alerts(ib_state, now, cutoff))
        except Exception as exc:
            errors['intraday_blast'] = type(exc).__name__

        # 6. Scout V2 Final Unified Top-6 (from local scout_v2_data/YYYY-MM-DD.json)
        try:
            sv2_state = read_state_file(self.scout_v2_dir / f'{today}.json', limit=1_000_000)
            if sv2_state:
                alerts.extend(scout_v2_alerts(sv2_state, now, cutoff))
        except Exception as exc:
            errors['scout_v2'] = type(exc).__name__

        # 7. Neo Strike-Flip (from local neo_data/YYYY-MM-DD.json)
        try:
            neo_state = read_state_file(self.neo_dir / f'{today}.json', limit=1_000_000)
            if neo_state:
                alerts.extend(neo_alerts(neo_state, now, cutoff))
        except Exception as exc:
            errors['neo'] = type(exc).__name__

        for alert in sorted(alerts, key=lambda a: (a['issued'], a['id'])):
            self.send(alert)

        save(self.path, self.state)
        save(self.root / 'health.json', {
            'date': today,
            'checked_at': datetime.fromtimestamp(now, IST).isoformat(),
            'status': 'READY' if not errors else 'READ_ERROR',
            'policy': 'ONLY H29 Signals, Kairos H29 Entry, Nifty H29 Signal, R29 Signals A+/PRIME, Kairos R29 Entry',
            'errors': errors or None,
            'seen': len(self.state['seen']),
            'delivery_statuses': {
                s: sum(x['status'] == s for x in self.state['seen'].values())
                for s in ('sent', 'uncertain', 'rejected', 'retry', 'sending')
            },
        })


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--probe', action='store_true')
    args = parser.parse_args()
    if not os.environ.get('TELEGRAM_BOT_TOKEN') or not os.environ.get('TELEGRAM_CHAT_ID'):
        raise RuntimeError('Telegram credentials unavailable')
    relay = Relay(persist=not args.probe)
    if args.probe:
        result = bounded_json(urllib.request.Request('https://api.telegram.org/bot' + os.environ['TELEGRAM_BOT_TOKEN'] + '/getMe'))
        if not result.get('ok'):
            raise RuntimeError('Telegram bot unavailable')
        if not relay.kairos_dir.exists() or not relay.nifty_dir.exists():
            raise RuntimeError(f'Missing H29 data dirs: kairos={relay.kairos_dir.exists()} nifty={relay.nifty_dir.exists()}')
        print('Telegram bot and H29 local state directories verified (ONLY H29 Signals, Kairos H29 Entry, Nifty H29 Signal); no messages sent.')
        return
    import fcntl
    with (relay.root / 'service.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        while True:
            current = datetime.now(IST)
            if current.weekday() < 5 and '09:15' <= current.strftime('%H:%M') <= '15:40':
                try:
                    relay.poll()
                except Exception as exc:
                    print('Relay error:', type(exc).__name__, flush=True)
                time.sleep(15)
            else:
                save(relay.root / 'health.json', {
                    'date': day(time.time()),
                    'checked_at': current.isoformat(),
                    'status': 'STANDBY',
                    'policy': 'ONLY H29 Signals, Kairos H29 Entry, Nifty H29 Signal, RVOL Surge A+',
                })
                time.sleep(30)


if __name__ == '__main__':
    main()
