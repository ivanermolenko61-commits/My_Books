import unittest
from datetime import date
from unittest.mock import patch
import bot


class Forecast(unittest.TestCase):
    def setUp(self):
        self.db = bot.connect(':memory:')
        self.addCleanup(self.db.close)
        clock = patch.object(bot, 'reading_today', return_value=date(2026, 12, 10))
        clock.start()
        self.addCleanup(clock.stop)

    def send(self, text='', action=None, chat=1):
        msg = {'chat': {'id': chat}, 'text': text, 'message_id': 12}
        return bot.route(self.db, msg, action)[0]

    def book(self, title, days=None, finished=0, chat=1):
        key = self.db.execute('INSERT INTO books(chat,title,finished) VALUES(?,?,?)',
                              (chat, title, finished)).lastrowid
        if days:
            self.db.execute('INSERT INTO book_cards(book_id,caption,photo) VALUES(?,?,?)',
                            (key, f'{title}\n⏱ По часу в день — {days} дн.', b'x'))
        return key

    def test_empty_and_recs(self):
        self.assertIn('0 дней', self.send('/eta'))
        self.assertIn('10. Книжный вор', self.send('Рекомендации'))
        self.assertEqual(self.db.total_changes, 0)
        self.book('Кинг — Зеленая миля')
        self.book('Тёмная материя', finished=1)
        recs = self.send('/recommendations')
        self.assertNotIn('Зелёная миля', recs)
        self.assertNotIn('Тёмная материя', recs)
        self.assertIn('Зелёная миля', self.send('Рекомендации', chat=2))
        self.assertIn('8 дней', self.send('Срок очереди'))

    def test_manual_and_pending(self):
        self.book('Один', 10)
        self.book('Два', '8–12')
        self.book('Три', finished=1)
        self.book('Другая', 60, 1, 2)
        self.db.execute('INSERT INTO reading_durations VALUES (4,1,60)')
        self.assertIn('20 дней', self.send('Вся очередь'))
        self.send(action='done:1')
        self.assertIn('10 дней', self.send('/eta'))
        self.send('Рекомендации')
        self.assertIn('5 дней', self.send('5'))
        self.assertIn('15.12.2026', self.send('/queue'))
        self.assertIn('5 дней', self.send('/next').caption)
        self.assertIn('0 дней', self.send(action='done:2'))

    def test_all_pages(self):
        for i in range(72):
            self.book(str(i), 10)
        self.assertIn('7. 6', self.send(action='page:6'))
        self.assertIn('720 дней', self.send('Вся очередь'))

    def test_no_caption(self):
        self.book('A', finished=1)
        self.db.execute('INSERT INTO reading_durations VALUES (1,4,NULL)')
        self.book('B')
        self.book('C', 16)
        self.assertIn('12 дней', self.send('/eta'))

    def test_active(self):
        self.book('Первая', 10)
        self.book('Вторая', 10)
        self.send('/begin 2026-12-06 Первая')
        self.assertIn('16 дней', self.send('/eta'))
        self.assertIn('Осталось 4 дня', self.send(action='done:1'))
        self.assertIn('Осталось 4 дня', self.send('/queue'))
