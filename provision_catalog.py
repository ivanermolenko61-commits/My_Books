"""Import a private reading list from the bot server, with no Telegram upload."""
import argparse
import hashlib
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from book_catalog import import_catalog, read_catalog
from bot import connect


def provision(database, archive, owner):
    if not database.is_file():
        raise ValueError("Рабочая база не найдена.")
    username = re.fullmatch(r"@([A-Za-z][A-Za-z0-9_]{3,31})", owner)
    if not username and not re.fullmatch(r"[1-9][0-9]{0,17}", owner):
        raise ValueError("Укажи @username или числовой ID личного чата.")
    raw = archive.read_bytes()
    cards = read_catalog(raw)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    backup = database.with_name(f"{database.stem}-before-import-{timestamp}.sqlite3")
    source = sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)
    target = sqlite3.connect(backup)
    try:
        source.backup(target)
        if target.execute("PRAGMA quick_check").fetchone() != ("ok",):
            raise ValueError("Проверка резервной копии не пройдена.")
    finally:
        source.close()
        target.close()
    db = connect(database)
    try:
        if not username:
            return import_catalog(db, int(owner), raw)
        name = username.group(1)
        with db:
            db.execute("INSERT INTO owner_catalogs(username, archive) VALUES (?,?) "
                       "ON CONFLICT(username) DO NOTHING", (name, raw))
            saved, bound = db.execute("SELECT archive,bound_chat FROM owner_catalogs WHERE username=?",
                                      (name,)).fetchone()
            if bound is not None:
                raise ValueError("Имя уже привязано. Для нового каталога укажи подтверждённый ID.")
            if saved != raw:
                raise ValueError("Для имени уже подготовлен другой каталог.")
        return (f"Проверено в рабочей SQLite: {len(cards)} томов с обложками. "
                f"Первая книга: {cards[0][0]}. SHA256: {hashlib.sha256(saved).hexdigest()}.")
    finally:
        db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("archive", type=Path)
    parser.add_argument("owner")
    args = parser.parse_args()
    print(provision(args.database, args.archive, args.owner))
