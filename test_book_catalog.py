import io
import json
import sqlite3
import tempfile
import unittest
import zipfile
from email import message_from_bytes
from email.policy import default
from pathlib import Path

from bot import BookPhoto, connect, import_document, route, send_reply, telegram_body
from book_catalog import import_catalog


def archive(titles):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        rows = []
        for position, title in enumerate(titles, 1):
            cover = f"covers/{position}.jpg"
            bundle.writestr(cover, b"\xff\xd8\xff" + bytes([position]) + b"\xff\xd9")
            rows.append(dict(title=title, cover=cover, position=position, reading_note="Пометка"))
        bundle.writestr("queue.json", json.dumps(rows))
    return buffer.getvalue()


def message(text):
    return {"chat": {"id": 7}, "message_id": 1, "text": text}


class CatalogTests(unittest.TestCase):
    def test_legacy_queue_import_read_restart_and_pagination(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "old.sqlite3"
            old = sqlite3.connect(path)
            old.execute("CREATE TABLE books(id INTEGER PRIMARY KEY,chat INTEGER NOT NULL,title TEXT NOT NULL,"
                        "finished INTEGER NOT NULL DEFAULT 0)")
            old.executemany("INSERT INTO books(chat,title,finished) VALUES(?,?,?)",
                            [(7, "Старая", 0), (7, "Том 7", 0), (7, "ТОМ 3", 1), (8, "Чужая", 0)])
            old.commit()
            old.close()
            bundle = archive([f"Том {n}" for n in range(1, 10)])
            db = connect(path)
            try:
                import_document(db, 7, {"file_name": "books.zip", "file_id": "local"}, lambda _: bundle)
                page, keys = route(db, message("/queue"))
                self.assertIn("6. Том 7", page)
                self.assertNotIn("ТОМ 3", page)
                after = keys["inline_keyboard"][-1][0]["callback_data"]
                page2, _ = route(db, message(""), after)
                self.assertEqual(page2.splitlines()[1:], ["7. Том 8", "8. Том 9", "9. Старая"])
                photo, keys = route(db, message("Следующая книга"))
                self.assertIsInstance(photo, BookPhoto)
                self.assertEqual(photo.caption, "Том 1\n\nПометка\n\n⏱ По часу в день — 8 дней.")
                with db:
                    flow = keys["inline_keyboard"][0]
                    _, started = route(db, message(""), next(x["callback_data"] for x in flow if x["callback_data"].startswith("begin:")))
                    route(db, message(""), started["inline_keyboard"][0][0]["callback_data"])
                self.assertIn("новых — 0", import_catalog(db, 7, bundle))
                self.assertEqual(db.execute("SELECT count(*) FROM books WHERE chat=7").fetchone(), (10,))
            finally:
                db.close()
            db = connect(path)
            try:
                photo, _ = route(db, message("/next"))
                self.assertEqual(photo.caption.splitlines()[0], "Том 2")
                self.assertEqual(db.execute("SELECT count(*) FROM books WHERE chat=7 AND finished=1").fetchone(), (2,))
                self.assertEqual(route(db, {"chat": {"id": 8}, "text": "/next"})[0], "Чужая\n\n⏱ По часу в день — 8 дней.")
            finally:
                db.close()

    def test_bad_zip_leaves_database_untouched(self):
        db = connect(":memory:")
        self.addCleanup(db.close)
        import_catalog(db, 7, archive(["Книга"]))
        before = list(db.iterdump())
        status, _ = import_document(db, 7, {"file_name": "books.zip", "file_id": "x"},
                                    lambda _: archive(["Один", "один"]))
        self.assertIn("дубли", status)
        self.assertEqual(list(db.iterdump()), before)

    def test_photo_and_button_share_one_telegram_request(self):
        received = []
        def api(method, jpeg=None, **params):
            body, content_type = telegram_body(params, jpeg)
            msg = message_from_bytes(f"Content-Type: {content_type}\r\n\r\n".encode() + body, policy=default)
            parts = {part.get_param("name", header="Content-Disposition"): part.get_payload(decode=True)
                     for part in msg.iter_parts()}
            received.append((method, parts))

        markup = {"inline_keyboard": [[{"text": "Прочитано", "callback_data": "done:1"}]]}
        send_reply(api, 7, BookPhoto("Книга", b"\xff\xd8\xff\xd9"), markup)
        self.assertEqual(len(received), 1)
        method, parts = received[0]
        self.assertEqual(method, "sendPhoto")
        self.assertEqual(parts["caption"].decode(), "Книга")
        self.assertEqual(parts["photo"], b"\xff\xd8\xff\xd9")
        self.assertEqual(json.loads(parts["reply_markup"]), markup)


class ServerCatalogTests(unittest.TestCase):
    def test_preloaded_catalog_only_binds_authenticated_private_owner_once(self):
        from book_catalog import bind_catalog
        db = connect(":memory:")
        self.addCleanup(db.close)
        with db:
            db.execute("INSERT INTO owner_catalogs(username,archive) VALUES (?,?)", ("reader",archive(["Первая","Вторая"])))
        for chat, sender in [({"id":5,"type":"group"},{"id":5,"username":"reader"}),
                             ({"id":5,"type":"private"},{"id":4,"username":"reader"}),
                             ({"id":6,"type":"private"},{"id":6,"username":"another"})]:
            bind_catalog(db, chat, sender)
        self.assertEqual(db.execute("SELECT count(*) FROM books").fetchone(), (0,))
        owner = {"id":7,"type":"private"}
        bind_catalog(db, owner, {"id":7,"username":"Reader"})
        self.assertEqual(route(db, message("/next"))[0].caption.splitlines()[0], "Первая")
        with db:
            db.execute("UPDATE books SET finished=1 WHERE title='Первая' AND chat=7")
        bind_catalog(db, owner, {"id":7,"username":"reader"})
        bind_catalog(db, {"id":8,"type":"private"}, {"id":8,"username":"reader"})
        self.assertEqual(route(db, message("/next"))[0].caption.splitlines()[0], "Вторая")
        self.assertEqual(db.execute("SELECT bound_chat,archive FROM owner_catalogs").fetchone(),(7,None))
        self.assertEqual(db.execute("SELECT count(*) FROM books WHERE chat=8").fetchone(), (0,))
