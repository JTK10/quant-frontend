"""Unit tests for Personal Trading Journal (DB, analytics, CSV/MD export, LLM parser, F&O brief, TG owner lock)."""
import base64
import gzip
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import journal_db as jdb
import llm_adapter
import morning_fno_brief as brief
import journal_bot


class TradingJournalTests(unittest.TestCase):
    def test_db_crud_analytics_export_and_ords_envelope(self):
        with tempfile.TemporaryDirectory() as td:
            db = jdb.JournalDB(Path(td))
            t1 = db.add_trade({
                "trade_date": "2026-12-15", "symbol": "BOSCHLTD", "side": "BULL",
                "instrument": "BOSCHLTD 3000 CE", "qty": 25, "entry_px": 100.0, "exit_px": 128.0,
                "gross_pnl": 700.0, "charges": 60.0, "net_pnl": 640.0,
                "setup_tag": "R29", "emotion_tag": "CALM", "notes": "Clean PRIME 10Cr+ launch",
            })
            t2 = db.add_trade({
                "trade_date": "2026-12-15", "symbol": "UPL", "side": "BEAR",
                "instrument": "UPL 550 PE", "qty": 1300, "gross_pnl": -300.0, "charges": 55.0,
                "setup_tag": "H29", "mistake_tag": "Chased outside GC", "notes": "Entered late",
            })
            self.assertEqual(t1, 1)
            self.assertEqual(t2, 2)
            db.add_note("Stick to PRIME 10Cr+ only", note_date="2026-12-15", title="Rule Check", mood="Disciplined")
            db.save_morning_brief(
                "2026-12-15",
                [{"symbol": "TCS", "purpose": "Q3 Financial Results", "kind": "QUARTERLY_RESULT"}],
                [{"symbol": "RELIANCE", "title": "RELIANCE announces new energy order"}],
                ["HINDCOPPER"],
                "Pre-market summary text",
                provider="gemini:gemini-2.5-flash",
            )

            snap = db.build_snapshot()
            all_st = snap["stats"]["all"]
            self.assertEqual(all_st["trades"], 2)
            self.assertEqual(all_st["wins"], 1)
            self.assertEqual(all_st["losses"], 1)
            self.assertEqual(all_st["net_pnl"], 285.0)  # 640 - 355
            self.assertEqual(all_st["win_rate"], 50.0)
            self.assertGreater(all_st["profit_factor"], 1.7)
            self.assertEqual(len(snap["by_setup"]), 2)
            self.assertEqual(snap["by_mistake"][0]["mistake"], "Chased outside GC")
            self.assertEqual(len(snap["briefs"]), 1)
            self.assertEqual(snap["briefs"][0]["ban_list"], ["HINDCOPPER"])

            # Portable CSV & MD auto-exported
            self.assertTrue(db.csv_path.exists())
            self.assertTrue(db.md_path.exists())
            self.assertIn("BOSCHLTD 3000 CE", db.csv_path.read_text(encoding="utf-8"))
            self.assertIn("Rule Check", db.md_path.read_text(encoding="utf-8"))

            # ORDS envelope decompresses cleanly
            env = jdb.build_ords_envelope(snap)
            self.assertEqual(env["source"], "rk_journal")
            decoded = json.loads(gzip.decompress(base64.b64decode(env["payload"])).decode("utf-8"))
            self.assertEqual(decoded["stats"]["all"]["net_pnl"], 285.0)

    def test_llm_json_parser_and_rss_fno_filter(self):
        raw = '```json\n{"trades": [{"symbol": "SRF", "net_pnl": 4200}], "reply_summary": "Logged SRF"}\n```'
        parsed = llm_adapter.parse_json_block(raw)
        self.assertEqual(parsed["trades"][0]["symbol"], "SRF")

        xml = """<rss><channel>
            <item><title>TCS Q3 results beat street estimates, profit jumps 12%</title><description>IT major TCS reports strong Q3</description></item>
            <item><title>Local cafe opens new branch in Goa</title><description>Hospitality news</description></item>
        </channel></rss>"""
        filtered = brief.filter_rss_for_fno(xml, "ET", {"TCS", "INFY", "RELIANCE"})
        self.assertEqual(len(filtered), 1)
        self.assertEqual(filtered[0]["symbol"], "TCS")
        self.assertTrue(filtered[0]["is_result"])

    def test_telegram_owner_lock_and_commands(self):
        with tempfile.TemporaryDirectory() as td:
            db = jdb.JournalDB(Path(td))
            with patch.object(journal_bot, "publish_snapshot_to_ords", return_value=True):
                # Unauthorized chat_id MUST be ignored
                self.assertIsNone(journal_bot.handle_message(db, {"chat": {"id": "999999"}, "text": "/pnl"}, "12345"))

                # Authorized /add, /note, /pnl, /undo
                r_add = journal_bot.handle_message(db, {"chat": {"id": "12345"}, "text": "/add BOSCHLTD BULL 4250 R29 Prime breakout"}, "12345")
                self.assertIn("Logged #1", r_add)
                self.assertIn("4,250", r_add)

                r_note = journal_bot.handle_message(db, {"chat": {"id": "12345"}, "text": "/note Avoid chasing outside green channel"}, "12345")
                self.assertIn("Saved note #1", r_note)

                r_undo = journal_bot.handle_message(db, {"chat": {"id": "12345"}, "text": "/undo"}, "12345")
                self.assertIn("Removed trade #1", r_undo)
                self.assertEqual(db.build_snapshot()["stats"]["all"]["trades"], 0)


if __name__ == "__main__":
    unittest.main()
