"""Личная очередь чтения. Python 3.9+, без внешних зависимостей."""
import getpass
import json
import os
import sqlite3
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


MENU = {"keyboard": [["Вся очередь", "Следующая книга"]], "resize_keyboard": True}
EMPTY = "Очередь пуста. Пришли название книги или список, по одной книге на строку."
PAGE = 6


def connect(path):
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS books (
            id INTEGER PRIMARY KEY, chat INTEGER NOT NULL, title TEXT NOT NULL,
            finished INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS queue ON books(chat, finished, id);
        CREATE TABLE IF NOT EXISTS additions (chat INTEGER, message INTEGER,
            PRIMARY KEY (chat, message));
    """)
    return db


def button(label, action):
    return {"text": label, "callback_data": action}


def listing(db, chat, after=0, single=False):
    rows = db.execute("SELECT id,title FROM books WHERE chat=? AND finished=0 AND id>? "
                      "ORDER BY id LIMIT ?", (chat, after, 1 if single else PAGE + 1)).fetchall()
    if not rows:
        return ("Дальше книг нет." if after else EMPTY), MENU
    if single:
        key, title = rows[0]
        return title, {"inline_keyboard": [[button("Прочитано", f"done:{key}")]]}
    start = db.execute("SELECT count(*) FROM books WHERE chat=? AND finished=0 AND id<=?",
                       (chat, after)).fetchone()[0]
    lines = ["Очередь чтения"]
    keyboard = []
    for number, (key, title) in enumerate(rows[:PAGE], start + 1):
        lines.append(f"{number}. {title}")
        keyboard.append([button(f"№ {number} · Прочитано", f"done:{key}")])
    if len(rows) > PAGE:
        keyboard.append([button("Дальше →", f"page:{rows[PAGE - 1][0]}")])
    return "\n".join(lines), {"inline_keyboard": keyboard}


def route(db, message, action=None):
    chat = message["chat"]["id"]
    if action is not None:
        verb, _, key = action.partition(":")
        if not key.isascii() or not key.isdigit() or len(key) > 18:
            return "Открой очередь ещё раз.", MENU
        if verb == "page":
            return listing(db, chat, int(key))
        if verb == "done":
            row = db.execute("SELECT title,finished FROM books WHERE chat=? AND id=?",
                             (chat, int(key))).fetchone()
            if not row:
                return "Книга не найдена.", MENU
            if row[1]:
                return f"Уже в прочитанных — {row[0]}", MENU
            db.execute("UPDATE books SET finished=1 WHERE chat=? AND id=?", (chat, int(key)))
            return f"Прочитано — {row[0]}", MENU
        return "Открой очередь ещё раз.", MENU
    value = message.get("text", "").strip()
    command = value.split(maxsplit=1)[0].split("@")[0] if value else ""
    if command in ("/start", "/help"):
        return ("Пришли название или несколько книг, по одной на строку. Я добавлю их в конец "
                "очереди. Кнопка «Следующая книга» покажет первую непрочитанную. "
                "Когда закончишь, нажми «Прочитано» под книгой."), MENU
    if command == "/queue" or value == "Вся очередь":
        return listing(db, chat)
    if command == "/next" or value == "Следующая книга":
        return listing(db, chat, single=True)
    if command == "/add":
        parts = value.split(maxsplit=1)
        value = parts[1] if len(parts) > 1 else ""
    elif command.startswith("/"):
        return "Доступные команды — /queue, /next, /add и /help.", MENU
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


def run():
    token = os.getenv("BOOK_BOT_TOKEN") or os.getenv("BOT_TOKEN") or getpass.getpass("Токен книжного бота из BotFather: ")
    if not token.strip():
        raise SystemExit("Нужен токен книжного бота.")
    data_dir = Path(os.getenv("DATA_DIR") or Path(__file__).resolve().parent)
    data_dir.mkdir(parents=True, exist_ok=True)
    db = connect(data_dir / "books.sqlite3")

    def api(method, **params):
        request = Request(f"https://api.telegram.org/bot{token.strip()}/{method}",
                          data=json.dumps(params).encode(), headers={"Content-Type": "application/json"})
        with urlopen(request, timeout=45) as response:
            return json.load(response)["result"]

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
                    with db:
                        reply, markup = route(db, message, callback.get("data"))
                    if callback:
                        try:
                            api("answerCallbackQuery", callback_query_id=callback["id"])
                        except HTTPError as err:
                            if err.code != 400:
                                raise
                    try:
                        api("sendMessage", chat_id=message["chat"]["id"], text=reply, reply_markup=markup)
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
