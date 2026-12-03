import tempfile
import unittest
from contextlib import closing
from datetime import date
from pathlib import Path
from unittest.mock import patch

import bot


class ReadingTimerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "books.db"
        self.db = bot.connect(self.path)
        self.addCleanup(self.db.close)
        self.msg = {"chat": {"id": 10}, "message_id": 1}
        self.db.executemany("INSERT INTO books(id,chat,title) VALUES (?,?,?)",
                            [(1, 10, "Sample Novel | Edition"), (2, 20, "Sample Novel"), (3, 10, "Novella")])
        self.db.commit()

    def route(self, day, action=None, **extra):
        with patch.object(bot, "reading_today", return_value=date.fromisoformat(day)):
            with self.db:
                return bot.route(self.db, {**self.msg, **extra}, action)

    def test_calendar_days_from_backdated_start(self):
        start, _ = self.route("2026-10-15", text="/begin 2026-10-11 Sample Novel")
        self.assertIn("11.10.2026", start)
        finish, _ = self.route("2026-10-15", "done:1")
        self.assertIn("4 дня", finish)
        self.assertNotIn("Пришли число", finish)
        with closing(bot.connect(self.path)) as reopened:
            self.assertEqual(reopened.execute("SELECT started_on,finished_on FROM reading_periods").fetchone(),
                             ("2026-10-11", "2026-10-15"))
            self.assertIn("4 дня", bot.read_books(reopened, 10)[0])

    def test_repeated_taps_never_reset_dates(self):
        self.route("2026-10-11", "begin:1")
        self.route("2026-10-13", "begin:1")
        self.route("2026-10-14", "done:1")
        self.route("2026-10-16", "done:1")
        self.assertEqual(self.db.execute("SELECT started_on,finished_on FROM reading_periods").fetchone(),
                         ("2026-10-11", "2026-10-14"))
        self.assertEqual(self.db.execute("SELECT days FROM reading_durations").fetchone(), (3,))

    def test_same_day_is_one_day_and_keeps_rating(self):
        self.route("2026-10-11", "begin:3")
        self.assertIn("1 день", self.route("2026-10-11", "done:3")[0])
        self.assertIn("5/5", self.route("2026-10-11", "rate:3:5")[0])

    def test_no_start_keeps_manual_fallback(self):
        self.assertIn("Пришли число", self.route("2026-10-11", "done:3")[0])
        self.assertIn("8 дней", self.route("2026-10-11", text="8")[0])

    def test_future_and_other_chats_rejected(self):
        self.assertIn("будущем", self.route("2026-10-11", text="/begin 2026-10-12 Novella")[0])
        self.assertIn("не найдена", self.route("2026-10-11", "begin:2")[0])
        self.assertEqual(self.db.execute("SELECT count(*) FROM reading_periods").fetchone(), (0,))

    def test_queue_buttons_follow_reading_state(self):
        buttons = bot.listing(self.db, 10, single=True)[1]["inline_keyboard"][0]
        self.assertEqual(buttons[0]["callback_data"], "begin:1")
        self.route("2026-10-11", "begin:1")
        buttons = bot.listing(self.db, 10, single=True)[1]["inline_keyboard"][0]
        self.assertEqual([x["callback_data"] for x in buttons], ["done:1"])

    def test_old_manual_reply_cannot_overwrite_timer(self):
        self.route("2026-10-11", "begin:1")
        self.route("2026-10-14", "done:1")
        self.route("2026-10-14", text="9", reply_to_message={"from": {"is_bot": True}, "text": "Срок? (Книга №1)"})
        self.assertEqual(self.db.execute("SELECT days FROM reading_durations").fetchone(), (3,))


if __name__ == "__main__":
    unittest.main()

