"""Личная очередь чтения. Python 3.9+, без внешних зависимостей."""
import getpass
import json
import os
import re
import sqlite3
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from book_catalog import BookPhoto, MAX_ARCHIVE, bind_catalog, import_catalog


MENU = {"keyboard": [["Вся очередь", "Следующая книга"], ["Прочитанные", "Рекомендации"], ["Срок очереди"]], "resize_keyboard": True}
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
        CREATE TABLE IF NOT EXISTS reading_durations (
            book_id INTEGER PRIMARY KEY REFERENCES books(id), days INTEGER NOT NULL CHECK(days > 0),
            baseline REAL
        );
        CREATE TABLE IF NOT EXISTS reading_periods (
            book_id INTEGER PRIMARY KEY REFERENCES books(id), started_on TEXT NOT NULL, finished_on TEXT,
            CHECK(finished_on IS NULL OR finished_on >= started_on)
        );
        CREATE TABLE IF NOT EXISTS pending_duration (chat INTEGER PRIMARY KEY, book_id INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS duration_messages (chat INTEGER, message INTEGER, book_id INTEGER,
            PRIMARY KEY(chat,message));
        CREATE TABLE IF NOT EXISTS additions (chat INTEGER, message INTEGER,
            PRIMARY KEY (chat, message));
    """)
    return db


def button(label, action):
    return {"text": label, "callback_data": action}


# Older cards have a range. Catalog imports can also supply a single duration.
TIME_LINE = re.compile(r"^⏱ По часу в день — (?:примерно )?(\d+)(?:–(\d+))? (?:дн|день|дня|дней)\.(.*)$", re.M)


def baseline_days(caption):
    match = TIME_LINE.search(caption)
    if match:
        return (int(match[1]) + int(match[2] or match[1])) / 2
    return None


def day_label(days):
    ending = days % 10
    word = "дней" if 11 <= days % 100 <= 14 else ("день" if ending == 1 else "дня" if 2 <= ending <= 4 else "дней")
    return f"{days} {word}"


RECOMMENDATIONS = (
    ("Зелёная миля", "Стивен Кинг", "Мистика и нравственный выбор. Стоит прочитать до фильма."),
    ("Убийство Роджера Экройда", "Агата Кристи", "Загадка Пуаро. После «Стайлза», до «Восточного экспресса»."),
    ("Бегущий за ветром", "Халед Хоссейни", "Как детская дружба и один поступок меняют две судьбы."),
    ("Таинственная река", "Деннис Лихэйн", "Расследование убийства связывает троих друзей детства."),
    ("Убийства в десятиугольном доме", "Юкито Аяцудзи", "Остров и замкнутый круг подозреваемых. Начало цикла."),
    ("Вторая жизнь Уве", "Фредрик Бакман", "История о том, как соседи возвращают человеку интерес к жизни."),
    ("Тёмная материя", "Блейк Крауч", "Фантастический триллер о цене одного выбора."),
    ("Морской волк", "Джек Лондон", "Книжный человек учится выживать в море и отстаивать убеждения."),
    ("Престиж", "Кристофер Прист", "Соперничество иллюзионистов перерастает в одержимость."),
    ("Книжный вор", "Маркус Зусак", "История взросления и спасительной силы книг во время войны."),
)


def recommendations(db, chat):
    def normalize(title):
        return " " + " ".join(re.findall(r"\w+", title.casefold().replace("ё", "е"))) + " "

    owned = [normalize(t) for t, in db.execute("SELECT title FROM books WHERE chat=?", (chat,))]
    items = [f"{title} — {author}\n{note}" for title, author, note in RECOMMENDATIONS
             if not any(normalize(title) in t for t in owned)]
    if not items:
        return "Все рекомендации уже есть в очереди или прочитаны.", MENU
    return "Рекомендации · вне очереди\n\n" + "\n\n".join(
        f"{i}. {item}" for i, item in enumerate(items, 1)), MENU


def reading_pace(db, chat):
    actual, baseline, typical, count = db.execute(
        "SELECT SUM(CASE WHEN baseline>0 THEN days END), SUM(CASE WHEN baseline>0 THEN baseline END), "
        "AVG(days), COUNT(*) FROM reading_durations JOIN books ON id=book_id "
        "WHERE chat=? AND finished=1 AND days>0", (chat,)
    ).fetchone()
    return (actual / baseline if baseline else (typical or 8) / 8), typical or 8, count


def forecast_days(caption, pace):
    factor, typical, _ = pace
    size = baseline_days(caption or "")
    return max(1, int((size * factor if size else typical) + 0.5))


def queue_summary(db, chat):
    pace = reading_pace(db, chat)
    today = reading_today()
    total = count = 0
    for caption, started in db.execute(
        "SELECT c.caption, p.started_on FROM books b LEFT JOIN book_cards c ON c.book_id=b.id "
        "LEFT JOIN reading_periods p ON p.book_id=b.id WHERE b.chat=? AND b.finished=0", (chat,)
    ):
        elapsed = max(0, (today - date.fromisoformat(started)).days) if started else 0
        total += max(1, forecast_days(caption, pace) - elapsed)
        count += 1
    if not count:
        return "Очередь пуста · 0 дней"
    basis = f"Учтено замеров — {pace[2]}" if pace[2] else "Расчёт по часу в день"
    finish = ""
    if total <= (date.max - today).days:
        finish = (today + timedelta(days=total)).strftime(" · до %d.%m.%Y")
    return f"Книг в очереди — {count}\n⏱ Осталось {day_label(total)}{finish}\n{basis}"


def timed_caption(db, chat, caption):
    line = "⏱ По часу в день — " + day_label(forecast_days(caption, reading_pace(db, chat))) + "."
    if TIME_LINE.search(caption):
        return TIME_LINE.sub(lambda m: line + m[3], caption)
    return caption + "\n\n" + line


def reading_today():
    return datetime.now(timezone(timedelta(hours=3))).date()


def mark_start(db, chat, key, start):
    row = db.execute("SELECT title,finished FROM books WHERE chat=? AND id=?", (chat, key)).fetchone()
    if not row:
        return "Книга не найдена.", MENU
    title, finished = row
    if finished:
        return f"«{title}» уже в прочитанных.", MENU
    if start > reading_today():
        return "Дата начала не может быть в будущем.", MENU
    db.execute("INSERT OR IGNORE INTO reading_periods(book_id,started_on) VALUES (?,?)", (key, start.isoformat()))
    saved = db.execute("SELECT started_on FROM reading_periods WHERE book_id=?", (key,)).fetchone()[0]
    shown = date.fromisoformat(saved).strftime("%d.%m.%Y")
    return (f"«{title}»: начало чтения — {shown}. Когда дочитаешь, нажми «Прочитал».",
            {"inline_keyboard": [[button("Прочитал", f"done:{key}")]]})


def backdate_start(db, chat, value):
    parts = value.split(maxsplit=2)
    if len(parts) != 3 or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", parts[1]):
        return "Формат: /begin ГГГГ-ММ-ДД Название книги", MENU
    try:
        start = date.fromisoformat(parts[1])
    except ValueError:
        return "Проверь дату. Формат: ГГГГ-ММ-ДД.", MENU

    def normalize(text):
        return " ".join(text.casefold().replace("ё", "е").split())

    title = normalize(parts[2])
    names = [(key, normalize(name)) for key, name in db.execute(
        "SELECT id,title FROM books WHERE chat=? AND finished=0", (chat,)
    )]
    keys = [key for key, name in names if name == title] or [key for key, name in names if title in name]
    if len(keys) != 1:
        return "Не нашёл одну книгу с таким названием. Напиши точное название из очереди.", MENU
    return mark_start(db, chat, keys[0], start)


def reading_buttons(db, key):
    started = db.execute("SELECT started_on FROM reading_periods WHERE book_id=?", (key,)).fetchone()
    if started:
        return [button("Прочитал", f"done:{key}")], started[0]
    return [button("Начал читать", f"begin:{key}"), button("Уже прочитал", f"done:{key}")], None


def rating_buttons(key):
    return {"inline_keyboard": [[button(str(n), f"rate:{key}:{n}") for n in range(1, 6)]]}


def days_prompt(key, title):
    return f"За сколько дней ты прочитал «{title}»? Пришли число дней. (Книга №{key})"


def duration_input(db, chat, message, value):
    replied = message.get("reply_to_message") or {}
    reply_text = replied.get("text", "")
    match = re.search(r"\(Книга №(\d+)\)$", reply_text) if replied.get("from", {}).get("is_bot") else None
    pending = db.execute("SELECT book_id FROM pending_duration WHERE chat=?", (chat,)).fetchone()
    if not (match or pending):
        return None
    key = int(match[1]) if match else pending[0]
    row = db.execute("SELECT b.title,c.caption,r.score FROM books b LEFT JOIN book_cards c ON c.book_id=b.id "
                     "LEFT JOIN book_ratings r ON r.book_id=b.id WHERE b.id=? AND b.chat=? AND b.finished=1",
                     (key, chat)).fetchone()
    if row is None:
        return "Книга не найдена в прочитанных.", MENU
    if not re.fullmatch(r"[0-9]{1,6}", value) or int(value) < 1:
        return days_prompt(key, row[0]) + "\nНужно целое число больше нуля. Для новой книги используй /add.", MENU
    if db.execute("SELECT 1 FROM reading_periods WHERE book_id=? AND finished_on IS NOT NULL", (key,)).fetchone():
        return "Срок уже посчитан автоматически.", MENU
    days = int(value)
    db.execute("INSERT INTO reading_durations VALUES (?,?,?) ON CONFLICT(book_id) DO UPDATE SET days=excluded.days",
               (key, days, baseline_days(row[1] or "")))
    db.execute("INSERT INTO duration_messages VALUES (?,?,?)", (chat, message["message_id"], key))
    db.execute("DELETE FROM pending_duration WHERE chat=? AND book_id=?", (chat, key))
    text = f"«{row[0]}» — {day_label(days)}. Срок сохранён.\n" + queue_summary(db, chat)
    return (text, MENU) if row[2] else (text + "\nКак тебе книга? Поставь оценку от 1 до 5.", rating_buttons(key))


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
        actions, started = reading_buttons(db, key)
        caption = timed_caption(db, chat, card[0] if card else title)
        if started:
            caption += "\n📖 Начал: " + date.fromisoformat(started).strftime("%d.%m.%Y")
        return (BookPhoto(caption, card[1]) if card else caption), {"inline_keyboard": [actions]}
    start = (db.execute("SELECT count(*)" + source + " AND " + ordering + "<=?", args).fetchone()[0]
             if cursor else 0)
    lines = ["Очередь чтения"] if after else ["Очередь чтения", queue_summary(db, chat), ""]
    keyboard = []
    for number, (key, title) in enumerate(rows[:PAGE], start + 1):
        actions, started = reading_buttons(db, key)
        lines.append(f"{number}. {title}" + (" 📖" if started else ""))
        actions[0]["text"] = f"№ {number} · " + actions[0]["text"]
        keyboard.append(actions + [button("Фото", f"photo:{key}")])
    if len(rows) > PAGE:
        keyboard.append([button("Дальше →", f"page:{rows[PAGE - 1][0]}")])
    return "\n".join(lines), {"inline_keyboard": keyboard}


def read_books(db, chat, before=0):
    rows = db.execute(
        "SELECT b.id,b.title,r.score,d.days FROM books b LEFT JOIN book_ratings r ON r.book_id=b.id LEFT JOIN reading_durations d ON d.book_id=b.id "
        "WHERE b.chat=? AND b.finished=1 AND (?=0 OR b.id<?) ORDER BY b.id DESC LIMIT ?",
        (chat, before, before, PAGE + 1),
    ).fetchall()
    if not rows:
        return "Пока нет отмеченных томов." if not before else "Конец списка прочитанных.", MENU
    lines = ["Прочитанные книги"]
    buttons = []
    for number, (key, title, score, days) in enumerate(rows[:PAGE], 1):
        label = f"{score}/5" if score is not None else "без оценки"
        if days:
            label += ", " + day_label(days)
        lines.append(f"{number}. {title} — {label}")
        buttons.append([button(f"№ {number} · Оценка и дни", f"done:{key}"),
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
        if verb == "begin":
            return mark_start(db, chat, int(key), reading_today())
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
                text = f"«{title}» — твоя оценка {score}/5."
                if db.execute("SELECT 1 FROM pending_duration WHERE chat=? AND book_id=?", (chat, key)).fetchone():
                    text += "\n" + days_prompt(key, title)
                return text, MENU
            if not finished:
                period = db.execute("SELECT started_on FROM reading_periods WHERE book_id=?", (key,)).fetchone()
                if period:
                    end = reading_today()
                    start = date.fromisoformat(period[0])
                    if end < start:
                        return "Дата окончания раньше начала. Ничего не изменил.", MENU
                    card = db.execute("SELECT caption FROM book_cards WHERE book_id=?", (key,)).fetchone()
                    days = max(1, (end - start).days)
                    db.execute("UPDATE reading_periods SET finished_on=? WHERE book_id=?", (end.isoformat(), key))
                    db.execute("INSERT OR IGNORE INTO reading_durations VALUES (?,?,?)",
                               (int(key), days, baseline_days(card[0] if card else "")))
                    db.execute("DELETE FROM pending_duration WHERE chat=? AND book_id=?", (chat, key))
                db.execute("UPDATE books SET finished=1 WHERE chat=? AND id=?", (chat, int(key)))
            saved = db.execute("SELECT days FROM reading_durations WHERE book_id=?", (key,)).fetchone()
            text = f"Прочитано — {title}."
            if not finished:
                text += "\n" + queue_summary(db, chat) + "\n"
            if saved:
                text += " Записано: " + day_label(saved[0]) + "."
            if previous:
                text += f" Твоя оценка: {previous}/5."
            text += "\nОценка от 1 до 5 — кнопками ниже."
            if not saved:
                db.execute("INSERT OR REPLACE INTO pending_duration VALUES (?,?)", (chat, int(key)))
                text += "\n" + days_prompt(key, title)
            return text, rating_buttons(key)
        return "Открой очередь ещё раз.", MENU
    value = message.get("text", "").strip()
    command = value.split(maxsplit=1)[0].split("@")[0] if value else ""
    if command in ("/start", "/help"):
        return ("Пришли название или несколько книг, по одной на строку. Я добавлю их в конец "
                "очереди. Кнопка «Следующая книга» покажет первую непрочитанную. "
                "Отметь «Начал читать» и «Прочитал» — я посчитаю дни. "
                "Если начал раньше: /begin ГГГГ-ММ-ДД Название книги. "
                "Для импорта с обложками пришли ZIP с queue.json и фотографиями. "
                "Отмеченные книги и оценки — в разделе «Прочитанные» (/history). "
                "Срок очереди — /eta. Рекомендации — /recommendations."), MENU
    if command == "/begin":
        return backdate_start(db, chat, value)
    if command == "/recommendations" or value == "Рекомендации":
        return recommendations(db, chat)
    if command == "/eta" or value == "Срок очереди":
        return queue_summary(db, chat), MENU
    if command == "/history" or value == "Прочитанные":
        return read_books(db, chat)
    if command == "/queue" or value == "Вся очередь":
        return listing(db, chat)
    if command == "/next" or value == "Следующая книга":
        return listing(db, chat, single=True)
    if not command.startswith("/"):
        if db.execute("SELECT 1 FROM duration_messages WHERE chat=? AND message=?", (chat, message["message_id"])).fetchone():
            return "Срок уже сохранён.", MENU
        duration = duration_input(db, chat, message, value)
        if duration is not None:
            return duration
    if command == "/add":
        parts = value.split(maxsplit=1)
        value = parts[1] if len(parts) > 1 else ""
    elif command.startswith("/"):
        return "Доступные команды — /queue, /next, /history, /eta, /recommendations, /begin, /add и /help.", MENU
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
