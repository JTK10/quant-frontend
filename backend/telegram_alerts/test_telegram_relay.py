import json
import tempfile
import unittest
import urllib.error
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from telegram_signal_relay import (
    Relay,
    h29_signals_alerts,
    kairos_h29_entry_alerts,
    kairos_r29_entry_alerts,
    nifty_h29_alerts,
    rvol_surge_alerts,
)

IST = ZoneInfo('Asia/Kolkata')


def ts(iso):
    return datetime.fromisoformat(iso).replace(tzinfo=IST).timestamp()


class H29RelayTests(unittest.TestCase):
    def setUp(self):
        self.day = '2026-12-08'
        self.now = ts('2026-12-08T09:56:00')
        self.enabled = ts('2026-12-08T09:00:00')

    def test_h29_signals_alert_and_freshness(self):
        doc = {
            'date': self.day,
            'signals': [
                {
                    'sym': 'SONACOMS', 'side': 'BULL', 'cut': '09:50', 'pb_num': 2,
                    'rfac': 1.94, 'rfac_rank': 4, 'h29_score': 8.25,
                    'oi_wall_pct': 1.93, 'oi_flow': 13.5, 'signal_spot': 981.05,
                    'strike': 980.0, 'opt_ltp': 34.5,
                },
                # Too old (>15m before 09:56 -> 09:35 is 21m old)
                {'sym': 'OLDSTOCK', 'side': 'BULL', 'cut': '09:35', 'pb_num': 1},
            ],
        }
        alerts = h29_signals_alerts(doc, self.now, self.enabled)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]['id'], 'h29sig|2026-12-08|SONACOMS|BULL')
        self.assertIn('H29 SIGNAL · BULL (PB2)', alerts[0]['text'])
        self.assertIn('SONACOMS', alerts[0]['text'])
        self.assertIn('/h29-signals', alerts[0]['text'])
        # Wrong date is ignored
        self.assertEqual(h29_signals_alerts(dict(doc, date='2026-12-07'), self.now, self.enabled), [])

    def test_kairos_h29_entry_only(self):
        doc = {
            'date': self.day,
            'positions': [
                {
                    'signal_id': 'h29-2026-12-08-BPCL-BEAR-auto-1',
                    'origin': 'auto',
                    'symbol': 'BPCL',
                    'side': 'BEAR',
                    'leg': 'PE',
                    'strike': 295.0,
                    'strike_type': 'ATM',
                    'contract_name': 'BPCL 295 PE',
                    'entry_cut': '09:55',
                    'entry_spot': 294.4,
                    'entry_fill': 9.1,
                    'lots': 1,
                    'quantity': 1975,
                    'capital_used': 17972.5,
                    'h29_score': 7.14,
                    'rfac': 1.28,
                    'rfac_rank': 4,
                    'closed': False,
                }
            ],
        }
        alerts = kairos_h29_entry_alerts(doc, self.now, self.enabled)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]['id'], 'h29entry|2026-12-08|h29-2026-12-08-BPCL-BEAR-auto-1')
        self.assertIn('KAIROS H29 · ENTRY (AUTO)', alerts[0]['text'])
        self.assertIn('BPCL 295 PE (ATM)', alerts[0]['text'])
        self.assertIn('/kairos', alerts[0]['text'])

    def test_nifty_h29_signal_alert(self):
        doc = {
            'date': self.day,
            'signals': [
                {
                    'date': self.day, 'time': '09:45', 'entry_time': '09:50',
                    'side': 'BULL', 'strategy': 'nifty_h29_sniper',
                    'entry': 25120.0, 'stop': 25057.2, 'target': 25170.24,
                    'outcome': 'OPEN', 'lead': 0.32, 'n50_ret': 0.21, 'breadth': 68.0,
                }
            ],
        }
        alerts = nifty_h29_alerts(doc, self.now, self.enabled)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]['id'], 'niftyh29|2026-12-08|09:50|BULL')
        self.assertIn('NIFTY H29 SNIPER · BULL', alerts[0]['text'])
        self.assertIn('25,120.00', alerts[0]['text'])
        self.assertIn('/nifty-signals', alerts[0]['text'])

    def test_rvol_surge_a_plus_only_alert(self):
        doc = {
            'date': self.day,
            'confirmed': [
                {
                    'sym': 'SRF', 'side': 'BULL', 'bar_hm': '09:50', 'cut': '09:55',
                    'entry': 2702.0, 'rvol': 11.5, 'p97': 5.6, 'z': 3.06, 'surge': 2.7,
                    'rfac': 1.24, 'rfac_rank': 26, 'body': 1.0, 'ob_cnt': 0, 'a_plus': True,
                    'sl_px': 2681.74, 't1_px': 2742.53, 't2_px': 2756.04,
                },
                {
                    'sym': 'KEI', 'side': 'BULL', 'bar_hm': '09:50', 'cut': '09:55',
                    'entry': 3884.0, 'rvol': 7.6, 'p97': 7.6, 'z': 2.39, 'surge': 3.8,
                    'rfac': 1.57, 'rfac_rank': 24, 'body': 0.94, 'ob_cnt': 1, 'a_plus': False,
                },
                {
                    # High Z>=3.0 WITH overhead OB must NOT ping Telegram
                    'sym': 'BAJAJFINSV', 'side': 'BULL', 'bar_hm': '09:50', 'cut': '09:55',
                    'entry': 1827.5, 'rvol': 19.4, 'p97': 8.0, 'z': 3.41, 'surge': 10.1,
                    'rfac': 1.35, 'rfac_rank': 27, 'body': 1.0, 'ob_cnt': 8, 'a_plus': True,
                },
            ],
        }
        alerts = rvol_surge_alerts(doc, self.now, self.enabled)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]['id'], 'rvolsurge|2026-12-08|SRF|BULL')
        self.assertIn('RVOL SURGE SUPER A+ · SRF (BULL)', alerts[0]['text'])
        self.assertIn('0-OB Clear Sky', alerts[0]['text'])
        self.assertIn('/intraday-boost', alerts[0]['text'])

    def test_r29_prime_and_kairos_r29_entry_alerts(self):
        r29_doc = {
            'date': self.day,
            'confirmed': [{
                'sym': 'BOSCHLTD', 'side': 'BULL', 'bar_hm': '09:50', 'cut': '09:55',
                'entry': 3000.0, 'rvol': 11.2, 'p97': 5.8, 'z': 3.2, 'surge': 4.0,
                'rfac': 1.55, 'rfac_rank': 3, 'body': 0.95, 'ob_cnt': 0, 'a_plus': True,
                'prime_10cr': True, 'aplus_10cr': True, 'turn_cr': 16.4, 'pd_broken': True, 'gc_in': True,
                'sec_name': 'AUTO', 'sec_score': 0.72, 'atm_spread_pct': 0.8, 'oi_flow': 12.5,
                'sl_px': 2977.5, 't1_px': 3030.0, 't2_px': 3060.0,
            }],
        }
        alerts = rvol_surge_alerts(r29_doc, self.now, self.enabled)
        self.assertEqual(len(alerts), 1)
        self.assertIn('★ R29 PRIME ₹10Cr+ · BOSCHLTD (BULL)', alerts[0]['text'])
        self.assertIn('/r29-signals', alerts[0]['text'])

        kr_doc = {
            'date': self.day,
            'positions': [{
                'signal_id': 'r29-2026-12-08-BOSCHLTD-BULL-auto-1', 'origin': 'auto',
                'symbol': 'BOSCHLTD', 'side': 'BULL', 'leg': 'CE', 'strike': 3000.0, 'strike_type': 'ATM',
                'contract_name': 'BOSCHLTD 3000 CE', 'entry_cut': '09:55', 'entry_spot': 3000.0,
                'entry_fill': 101.0, 'lots': 1, 'quantity': 25, 'capital_used': 2525.0,
                'turn_cr': 16.4, 'rvol': 11.2, 'rfac': 1.55,
            }],
        }
        e_alerts = kairos_r29_entry_alerts(kr_doc, self.now, self.enabled)
        self.assertEqual(len(e_alerts), 1)
        self.assertIn('★ KAIROS R29 · ENTRY (AUTO)', e_alerts[0]['text'])
        self.assertIn('/kairos?engine=kairos_r29', e_alerts[0]['text'])

    def test_poll_reads_only_three_h29_streams_and_deduplicates(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / 'relay'
            kdir = Path(td) / 'kairos'
            ndir = Path(td) / 'nifty'
            rdir = Path(td) / 'rvol_surge'
            kdir.mkdir()
            ndir.mkdir()
            rdir.mkdir()
            (kdir / f'state_{self.day}.json').write_text(json.dumps({
                'date': self.day,
                'signals': [{'sym': 'SONACOMS', 'side': 'BULL', 'cut': '09:50', 'pb_num': 2, 'signal_spot': 981.0}],
                'positions': [{
                    'signal_id': 'h29-1', 'origin': 'auto', 'symbol': 'SONACOMS', 'side': 'BULL',
                    'leg': 'CE', 'strike': 980.0, 'strike_type': 'ATM', 'contract_name': 'SONACOMS 980 CE',
                    'entry_cut': '09:50', 'entry_spot': 981.0, 'entry_fill': 35.0, 'lots': 1, 'quantity': 1225, 'capital_used': 42875.0,
                }],
            }), encoding='utf-8')
            (ndir / f'state_{self.day}.json').write_text(json.dumps({
                'date': self.day,
                'signals': [{'date': self.day, 'entry_time': '09:55', 'side': 'BULL', 'entry': 25100.0, 'target': 25150.2, 'stop': 25037.25}],
            }), encoding='utf-8')

            (rdir / f'{self.day}.json').write_text(json.dumps({
                'date': self.day,
                'confirmed': [{
                    'sym': 'SRF', 'side': 'BULL', 'bar_hm': '09:50', 'cut': '09:55',
                    'entry': 2702.0, 'rvol': 11.5, 'p97': 5.6, 'z': 3.06, 'surge': 2.7,
                    'rfac': 1.24, 'rfac_rank': 26, 'body': 1.0, 'ob_cnt': 0, 'a_plus': True,
                    'sl_px': 2681.74, 't1_px': 2742.53, 't2_px': 2756.04,
                }],
            }), encoding='utf-8')

            relay = Relay(persist=True, root=root, kairos_dir=kdir, nifty_dir=ndir, rvol_surge_dir=rdir)
            relay.state['h29_enabled_at'] = self.enabled
            relay.state['date'] = self.day

            sent = []
            def fake_send(req):
                sent.append(json.loads(req.data.decode('utf-8'))['text'])
                return {'ok': True}

            with patch.dict('os.environ', {'TELEGRAM_BOT_TOKEN': 'tok', 'TELEGRAM_CHAT_ID': 'chat'}), \
                 patch('telegram_signal_relay.bounded_json', side_effect=fake_send):
                relay.poll(now=self.now)
                relay.poll(now=self.now + 20)

            self.assertEqual(len(sent), 4, f'Expected exactly 4 alerts (H29 Signal + Kairos H29 Entry + Nifty H29 + RVOL Surge A+), got {len(sent)}')
            self.assertTrue(any('H29 SIGNAL' in m for m in sent))
            self.assertTrue(any('KAIROS H29 · ENTRY' in m for m in sent))
            self.assertTrue(any('NIFTY H29 SNIPER' in m for m in sent))
            self.assertTrue(any('RVOL SURGE SUPER A+' in m for m in sent))

    def test_429_retries_only_after_cooldown(self):
        with tempfile.TemporaryDirectory() as folder:
            relay = Relay.__new__(Relay)
            relay.root = Path(folder)
            relay.path = relay.root / 'state.json'
            relay.state = {'seen': {}}
            alert = {'id': 'entry', 'issued': self.now, 'text': 'TEST ONLY'}
            error = urllib.error.HTTPError('https://example.invalid', 429, 'limited', {}, None)
            with patch.dict('os.environ', {'TELEGRAM_BOT_TOKEN': 'test', 'TELEGRAM_CHAT_ID': 'test'}), \
                 patch('telegram_signal_relay.bounded_json', side_effect=[error, {'ok': True}]) as send:
                relay.send(alert)
                relay.send(alert)
                self.assertEqual(send.call_count, 1)
                relay.state['seen']['entry']['retry_at'] = 0
                relay.send(alert)
                self.assertEqual(send.call_count, 2)
                self.assertEqual(relay.state['seen']['entry']['status'], 'sent')


if __name__ == '__main__':
    unittest.main()
