"""Личная очередь чтения. Python 3.9+, без внешних зависимостей."""
import getpass
import json
import os
import sqlite3
import time
import uuid
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from book_catalog import BookPhoto, MAX_ARCHIVE, bind_catalog, import_catalog


MENU = {"keyboard": [["Вся очередь", "Следующая книга"], ["Прочитанные"]], "resize_keyboard": True}
EMPTY = "Очередь пуста. Пришли название книги или список, по одной книге на строку."
PAGE = 6


def connect(path):
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS books (
            id INTEGER PRIMARY KEY, chat INTEGER NOT NULL, title TEXT NOT NULL,
            finished INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS book_cards (
            book_id INTEGER PRIMARY KEY REFERENCES books(id), sort_order INTEGER,
            caption TEXT NOT NULL, photo BLOB NOT NULL
        );
        CREATE TABLE IF NOT EXISTS book_ratings (
            book_id INTEGER PRIMARY KEY REFERENCES books(id),
            score INTEGER NOT NULL CHECK(score IN (1,2,3,4,5))
        );
        CREATE TABLE IF NOT EXISTS owner_catalogs (
            username TEXT PRIMARY KEY COLLATE NOCASE, archive BLOB, bound_chat INTEGER,
            CHECK ((archive IS NULL) != (bound_chat IS NULL))
        );
        CREATE INDEX IF NOT EXISTS queue ON books(chat, finished, id);
        CREATE TABLE IF NOT EXISTS additions (chat INTEGER, message INTEGER,
            PRIMARY KEY (chat, message));
    """)
    return db


def button(label, action):
    return {"text": label, "callback_data": action}


def listing(db, chat, after=0, single=False):
    cursor = None
    if after:
        cursor = db.execute("SELECT COALESCE(c.sort_order,b.id) FROM books b "
                            "LEFT JOIN book_cards c ON c.book_id=b.id WHERE b.chat=? AND b.id=?",
                            (chat, after)).fetchone()
        if cursor is None:
            return "Открой очередь ещё раз.", MENU
    source = (" FROM books b LEFT JOIN book_cards c ON c.book_id=b.id "
              "WHERE b.chat=? AND b.finished=0")
    ordering = "COALESCE(c.sort_order,b.id)"
    where = " AND " + ordering + ">?" if cursor else ""
    args = (chat, cursor[0]) if cursor else (chat,)
    rows = db.execute("SELECT b.id,b.title" + source + where + " ORDER BY " + ordering + " LIMIT ?",
                      (*args, 1 if single else PAGE + 1)).fetchall()
    if not rows:
        return ("Дальше книг нет." if after else EMPTY), MENU
    if single:
        key, title = rows[0]
        card = db.execute("SELECT caption,photo FROM book_cards WHERE book_id=?", (key,)).fetchone()
        return (BookPhoto(*card) if card else title), {"inline_keyboard": [[button("Прочитано", f"done:{key}")]]}
    start = (db.execute("SELECT count(*)" + source + " AND " + ordering + "<=?", args).fetchone()[0]
             if cursor else 0)
    lines = ["Очередь чтения"]
    keyboard = []
    for number, (key, title) in enumerate(rows[:PAGE], start + 1):
        lines.append(f"{number}. {title}")
        keyboard.append([button(f"№ {number} · Прочитано", f"done:{key}"),
                         button("Фото", f"photo:{key}")])
    if len(rows) > PAGE:
        keyboard.append([button("Дальше →", f"page:{rows[PAGE - 1][0]}")])
    return "\n".join(lines), {"inline_keyboard": keyboard}


def read_books(db, chat, before=0):
    rows = db.execute(
        "SELECT b.id,b.title,r.score FROM books b LEFT JOIN book_ratings r ON r.book_id=b.id "
        "WHERE b.chat=? AND b.finished=1 AND (?=0 OR b.id<?) ORDER BY b.id DESC LIMIT ?",
        (chat, before, before, PAGE + 1),
    ).fetchall()
    if not rows:
        return "Пока нет отмеченных томов." if not before else "Конец списка прочитанных.", MENU
    lines = ["Прочитанные книги"]
    buttons = []
    for number, (key, title, score) in enumerate(rows[:PAGE], 1):
        label = f"{score}/5" if score is not None else "без оценки"
        lines.append(f"{number}. {title} — {label}")
        buttons.append([button(f"№ {number} · Оценить", f"done:{key}"),
                        button("Фото", f"photo:{key}")])
    if len(rows) > PAGE:
        buttons.append([button("Дальше →", f"history:{rows[PAGE - 1][0]}")])
    return "\n".join(lines), {"inline_keyboard": buttons}


def route(db, message, action=None):
    chat = message["chat"]["id"]
    if action is not None:
        verb, _, key = action.partition(":")
        score = None
        if verb == "rate":
            key, _, choice = key.partition(":")
            if choice not in ("1", "2", "3", "4", "5"):
                return "Выбери оценку от 1 до 5.", MENU
            score = int(choice)
        if not key.isascii() or not key.isdigit() or len(key) > 18:
            return "Открой очередь ещё раз.", MENU
        if verb == "history":
            return read_books(db, chat, int(key))
        if verb == "page":
            return listing(db, chat, int(key))
        if verb == "photo":
            row = db.execute("SELECT b.title,c.photo FROM books b LEFT JOIN book_cards c "
                             "ON c.book_id=b.id WHERE b.chat=? AND b.id=?", (chat, int(key))).fetchone()
            if row is None:
                return "Книга не найдена.", MENU
            if row[1] is None:
                return f"Для книги «{row[0]}» пока нет фотографии обложки.", MENU
            return BookPhoto(row[0], row[1]), MENU
        if verb in ("done", "rate"):
            row = db.execute("SELECT b.title,b.finished,r.score FROM books b "
                             "LEFT JOIN book_ratings r ON r.book_id=b.id WHERE b.chat=? AND b.id=?",
                             (chat, int(key))).fetchone()
            if row is None:
                return "Книга не найдена.", MENU
            title, finished, previous = row
            if verb == "rate":
                if not finished:
                    return "Сначала отметь книгу как прочитанную.", MENU
                db.execute("INSERT INTO book_ratings(book_id,score) VALUES (?,?) "
                           "ON CONFLICT(book_id) DO UPDATE SET score=excluded.score", (int(key), score))
                return f"«{title}» — твоя оценка {score}/5.", MENU
            if not finished:
                db.execute("UPDATE books SET finished=1 WHERE chat=? AND id=?", (chat, int(key)))
            prompt = "Как тебе книга? 1 — не понравилась, 5 — очень понравилась."
            if previous is not None:
                prompt = f"Твоя оценка {previous}/5. Можно выбрать другую."
            choices = [button(str(n), f"rate:{key}:{n}") for n in range(1, 6)]
            return f"Прочитано — {title}\n{prompt}", {"inline_keyboard": [choices]}
        return "Открой очередь ещё раз.", MENU
    value = message.get("text", "").strip()
    command = value.split(maxsplit=1)[0].split("@")[0] if value else ""
    if command in ("/start", "/help"):
        return ("Пришли название или несколько книг, по одной на строку. Я добавлю их в конец "
                "очереди. Кнопка «Следующая книга» покажет первую непрочитанную. "
                "Для импорта с обложками пришли ZIP с queue.json и фотографиями. "
                "Отмеченные книги и оценки — в разделе «Прочитанные» (/history)."), MENU
    if command == "/history" or value == "Прочитанные":
        return read_books(db, chat)
    if command == "/queue" or value == "Вся очередь":
        return listing(db, chat)
    if command == "/next" or value == "Следующая книга":
        return listing(db, chat, single=True)
    if command == "/add":
        parts = value.split(maxsplit=1)
        value = parts[1] if len(parts) > 1 else ""
    elif command.startswith("/"):
        return "Доступные команды — /queue, /next, /history, /add и /help.", MENU
    titles = [s.strip() for s in value.splitlines() if s.strip()]
    if not titles:
        return "Пришли название книги текстом.", MENU
    if any(len(s) > 280 for s in titles):
        return "Сократи каждое название до 280 символов и пришли список ещё раз.", MENU
    new = db.execute("INSERT OR IGNORE INTO additions VALUES (?,?)",
                     (chat, message["message_id"])).rowcount
    if new:
        db.executemany("INSERT INTO books(chat,title) VALUES (?,?)", [(chat, t) for t in titles])
    return (f"В очереди — {titles[0]}" if len(titles) == 1 else
            f"Добавлено книг — {len(titles)}. Порядок сохранён."), MENU


def telegram_body(params, jpeg=None):
    if jpeg is None:
        return json.dumps(params).encode(), "application/json"
    boundary = uuid.uuid4().hex
    parts = []
    for key, value in params.items():
        text = json.dumps(value, ensure_ascii=False) if isinstance(value, dict) else str(value)
        parts.extend([f"--{boundary}".encode(), f'Content-Disposition: form-data; name="{key}"'.encode(),
                      b"", text.encode()])
    parts.extend([f"--{boundary}".encode(), b'Content-Disposition: form-data; name="photo"; filename="cover.jpg"',
                  b"Content-Type: image/jpeg", b"", jpeg, f"--{boundary}--".encode(), b""])
    return b"\r\n".join(parts), f"multipart/form-data; boundary={boundary}"


def import_document(db, chat, document, download):
    if not document.get("file_name", "").lower().endswith(".zip"):
        return "Для импорта очереди пришли ZIP с queue.json и обложками.", MENU
    try:
        if document.get("file_size", 0) > MAX_ARCHIVE:
            raise ValueError("Размер ZIP должен быть до 8 МБ.")
        return import_catalog(db, chat, download(document["file_id"])), MENU
    except HTTPError as err:
        if err.code != 400:
            raise
        return "Telegram не отдал файл. Отправь архив ещё раз.", MENU
    except ValueError as err:
        return str(err), MENU


def send_reply(api, chat, reply, markup):
    if isinstance(reply, BookPhoto):
        try:
            api("sendPhoto", jpeg=reply.jpeg, chat_id=chat, caption=reply.caption, reply_markup=markup)
            return
        except HTTPError as err:
            if err.code != 400:
                raise
        reply = reply.caption + "\n\nTelegram не принял обложку."
    api("sendMessage", chat_id=chat, text=reply, reply_markup=markup)


def run():
    token = os.getenv("BOOK_BOT_TOKEN") or os.getenv("BOT_TOKEN") or getpass.getpass("Токен книжного бота из BotFather: ")
    if not token.strip():
        raise SystemExit("Нужен токен книжного бота.")
    data_dir = Path(os.getenv("DATA_DIR") or Path(__file__).resolve().parent)
    data_dir.mkdir(parents=True, exist_ok=True)
    db = connect(data_dir / "books.sqlite3")

    def api(method, jpeg=None, **params):
        body, content_type = telegram_body(params, jpeg)
        request = Request(f"https://api.telegram.org/bot{token.strip()}/{method}",
                          data=body, headers={"Content-Type": content_type})
        with urlopen(request, timeout=45) as response:
            return json.load(response)["result"]

    def download(file_id):
        info = api("getFile", file_id=file_id)
        url = f"https://api.telegram.org/file/bot{token.strip()}/{info['file_path']}"
        with urlopen(url, timeout=45) as response:
            return response.read(MAX_ARCHIVE + 1)

    offset = None
    ready = False
    while True:
        try:
            updates = api("getUpdates", timeout=25 if ready else 0, offset=offset,
                          allowed_updates=["message", "callback_query"])
            if not ready:
                print("Telegram подключён. Отправь боту /start. Оставь терминал открытым.", flush=True)
                if os.getenv("BOOK_BOT_READY_FILE"):
                    Path(os.environ["BOOK_BOT_READY_FILE"]).touch()
                ready = True
            for update in updates:
                callback = update.get("callback_query", {})
                message = callback.get("message") or update.get("message", {})
                if message.get("chat", {}).get("type") == "private":
                    sender = (callback or message).get("from", {})
                    bind_catalog(db, message["chat"], sender)
                    if "document" in message and not callback:
                        reply, markup = import_document(db, message["chat"]["id"], message["document"], download)
                    else:
                        with db:
                            reply, markup = route(db, message, callback.get("data"))
                    if callback:
                        try:
                            api("answerCallbackQuery", callback_query_id=callback["id"])
                        except HTTPError as err:
                            if err.code != 400:
                                raise
                    try:
                        send_reply(api, message["chat"]["id"], reply, markup)
                    except HTTPError as err:
                        if err.code != 403:
                            raise
                offset = update["update_id"] + 1
        except HTTPError as err:
            if err.code in (401, 404, 409):
                print(f"Telegram вернул {err.code}. Проверь токен и что запущена одна копия бота.")
                raise SystemExit(err.code)
            delay = 5
            if err.code == 429:
                delay = json.load(err).get("parameters", {}).get("retry_after", 5)
            print(f"Telegram вернул {err.code}. Повтор через {delay} с.", flush=True)
            time.sleep(delay)
        except (URLError, TimeoutError, ConnectionError):
            time.sleep(5)


if __name__ == "__main__":
    run()
