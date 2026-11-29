"""Импорт очереди и фотографий в личный чат."""
import io
import json
import sqlite3
import zipfile
import zlib
from typing import NamedTuple


MAX_ARCHIVE = 8 * 1024 * 1024
MAX_COVER = 2 * 1024 * 1024
MAX_UNPACKED = 16 * 1024 * 1024


class BookPhoto(NamedTuple):
    caption: str
    jpeg: bytes


def title_key(title):
    return " ".join(title.casefold().replace("ё", "е").split())


def reading_time(pages, slow=30, fast=50):
    if any(type(n) is not int or n <= 0 for n in (pages, slow, fast)) or slow > fast:
        raise ValueError("Проверь объём чтения и диапазон скорости.")
    lower, upper = (pages + fast - 1) // fast, (pages + slow - 1) // slow
    days = str(lower) if lower == upper else f"{lower}–{upper}"
    return f"⏱ По часу в день — примерно {days} дн."


def read_catalog(raw):
    if len(raw) > MAX_ARCHIVE:
        raise ValueError("Размер ZIP должен быть до 8 МБ.")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            files = archive.infolist()
            if (len(files) > 257 or len({item.filename for item in files}) != len(files)
                    or sum(item.file_size for item in files) > MAX_UNPACKED):
                raise ValueError("ZIP слишком большой или содержит повторяющиеся имена.")
            if archive.getinfo("queue.json").file_size > 512 * 1024:
                raise ValueError("Файл очереди слишком большой.")
            rows = json.loads(archive.read("queue.json"))
            if not isinstance(rows, list) or not 1 <= len(rows) <= 256:
                raise ValueError("Нужен список из 1–256 томов.")
            cards = []
            titles = set()
            cover_bytes = 0
            for position, row in enumerate(rows, 1):
                if not isinstance(row, dict) or type(row.get("position")) is not int or row["position"] != position:
                    raise ValueError("Позиции в queue.json должны идти от 1 по порядку.")
                title = row["title"]
                if not isinstance(title, str) or not 1 <= len(title.strip()) <= 280 or title_key(title) in titles:
                    raise ValueError("Проверь названия томов и дубли в queue.json.")
                titles.add(title_key(title))
                fields = [title.strip()] + [row.get(k, "") for k in ("author_and_edition", "reading_note", "cover_note")]
                if not all(isinstance(s, str) for s in fields):
                    raise ValueError("Подписи должны быть текстовыми.")
                if "reading_pages" in row:
                    fields.append(reading_time(row["reading_pages"], row.get("slow_pages_per_hour", 30),
                                               row.get("fast_pages_per_hour", 50)))
                caption = "\n\n".join(s.strip() for s in fields if s.strip())
                if len(caption.encode("utf-16-le")) > 2048:
                    raise ValueError("Подпись к фотографии длиннее 1024 символов.")
                path = row["cover"]
                if not isinstance(path, str) or not path.startswith("covers/") or not path.lower().endswith((".jpg", ".jpeg")):
                    raise ValueError("Нужны фотографии JPEG в папке covers.")
                size = archive.getinfo(path).file_size
                cover_bytes += size
                if cover_bytes > MAX_UNPACKED:
                    raise ValueError("Суммарный размер обложек слишком велик.")
                if size > MAX_COVER:
                    raise ValueError("Обложка больше 2 МБ.")
                photo = archive.read(path)
                if not photo.startswith(b"\xff\xd8\xff") or not photo.endswith(b"\xff\xd9"):
                    raise ValueError("Одна из обложек не является JPEG.")
                cards.append((title.strip(), caption, photo))
            return cards
    except (KeyError, zipfile.BadZipFile, RuntimeError, zlib.error, UnicodeError, json.JSONDecodeError, EOFError, RecursionError) as exc:
        raise ValueError("Проверь ZIP: нужны queue.json и фотографии из него.") from exc


def import_catalog(db, chat, raw):
    cards = read_catalog(raw)
    with db:
        return store_cards(db, chat, cards)


def bind_catalog(db, chat, sender):
    username = sender.get("username")
    if chat.get("type") != "private" or sender.get("id") != chat["id"] or not username:
        return
    row = db.execute("SELECT archive FROM owner_catalogs WHERE username=? AND bound_chat IS NULL",
                     (username,)).fetchone()
    if row is None:
        return
    cards = read_catalog(row[0])
    with db:
        claimed = db.execute("UPDATE owner_catalogs SET bound_chat=?, archive=NULL "
                             "WHERE username=? AND bound_chat IS NULL AND archive=?",
                             (chat["id"], username, row[0])).rowcount
        if claimed:
            store_cards(db, chat["id"], cards)


def store_cards(db, chat, cards):
    # Obtain the write lock before matching titles against the current queue.
    db.execute("UPDATE book_cards SET sort_order=NULL WHERE book_id IN "
               "(SELECT id FROM books WHERE chat=?) AND sort_order IS NOT NULL", (chat,))
    existing = {}
    for key, title in db.execute("SELECT id,title FROM books WHERE chat=? ORDER BY finished DESC,id", (chat,)):
        existing.setdefault(title_key(title), key)
    added = 0
    for position, (title, caption, photo) in enumerate(cards):
        key = existing.get(title_key(title))
        if key is None:
            key = db.execute("INSERT INTO books(chat,title) VALUES (?,?)", (chat, title)).lastrowid
            added += 1
        db.execute("INSERT INTO book_cards(book_id,sort_order,caption,photo) VALUES (?,?,?,?) "
                   "ON CONFLICT(book_id) DO UPDATE SET sort_order=excluded.sort_order, "
                   "caption=excluded.caption,photo=excluded.photo",
                   (key, position - len(cards), caption, sqlite3.Binary(photo)))
    return f"Томов с обложками — {len(cards)}. Добавлено новых — {added}. Отметки о прочтении сохранены."
