"""Provenance store: searchable sqlite for farm accounts and Play installs.

C149 ordered the logging (public IP + login + password ref at the time);
C150 makes it searchable: one sqlite file under var/ (gitignored, 0600)
with two tables, passwords stored but never printed unless explicitly asked.

Tables:
  accounts(provider, login UNIQUE, password, first, last, dob, gender,
           seat, created, status, public_ip_at_creation)
  installs(app, via, seat, date, account_login, public_ip_at_install)

CLI: init | migrate | log-account | log-install | accounts | installs
Run `provenance.py <cmd> --help` for flags. DB defaults to var/provenance.db.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY,
    provider TEXT NOT NULL,
    login TEXT NOT NULL UNIQUE,
    password TEXT NOT NULL,
    first TEXT, last TEXT, dob TEXT, gender TEXT,
    seat TEXT, created TEXT, status TEXT,
    public_ip_at_creation TEXT
);
CREATE TABLE IF NOT EXISTS installs (
    id INTEGER PRIMARY KEY,
    app TEXT NOT NULL,
    via TEXT NOT NULL,
    seat TEXT,
    date TEXT,
    account_login TEXT,
    public_ip_at_install TEXT
);
"""

DEFAULT_DB = Path("var/provenance.db")


def _connect(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    return db


def init_db(path: Path = DEFAULT_DB) -> sqlite3.Connection:
    """Create the file and tables; file is owner-only (0600)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = _connect(path)
    db.executescript(SCHEMA)
    db.commit()
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return db


def log_account(
    db: sqlite3.Connection,
    *,
    provider: str,
    login: str,
    password: str,
    seat: str,
    created: str,
    public_ip: str | None,
    first: str = "",
    last: str = "",
    dob: str = "",
    gender: str = "",
    status: str = "",
) -> int:
    cur = db.execute(
        "INSERT INTO accounts (provider, login, password, first, last, dob,"
        " gender, seat, created, status, public_ip_at_creation)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (provider, login, password, first, last, dob, gender, seat, created, status, public_ip),
    )
    db.commit()
    return cur.lastrowid


def log_install(
    db: sqlite3.Connection,
    *,
    app: str,
    via: str,
    seat: str,
    date: str,
    account_login: str,
    public_ip: str | None,
) -> int:
    cur = db.execute(
        "INSERT INTO installs (app, via, seat, date, account_login, public_ip_at_install)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (app, via, seat, date, account_login, public_ip),
    )
    db.commit()
    return cur.lastrowid


def _like(col: str, val: str | None) -> tuple[str, list]:
    if val is None:
        return "", []
    return f" AND {col} LIKE ?", [f"%{val}%"]


def search_accounts(
    db: sqlite3.Connection, *, login: str | None = None, seat: str | None = None
) -> list[dict]:
    """Display rows: everything except the password (see get_password)."""
    q = "SELECT id, provider, login, first, last, seat, created, status," " public_ip_at_creation FROM accounts WHERE 1=1"
    args: list = []
    for frag, vals in (_like("login", login), _like("seat", seat)):
        q += frag
        args += vals
    return [dict(r) for r in db.execute(q, args).fetchall()]


def get_password(db: sqlite3.Connection, login: str) -> str | None:
    """Explicit secret fetch; never part of a listing row."""
    row = db.execute("SELECT password FROM accounts WHERE login = ?", (login,)).fetchone()
    return row["password"] if row else None


def search_installs(
    db: sqlite3.Connection,
    *,
    app: str | None = None,
    seat: str | None = None,
    account_login: str | None = None,
) -> list[dict]:
    q = "SELECT id, app, via, seat, date, account_login, public_ip_at_install FROM installs WHERE 1=1"
    args: list = []
    for frag, vals in (
        _like("app", app),
        _like("seat", seat),
        _like("account_login", account_login),
    ):
        q += frag
        args += vals
    return [dict(r) for r in db.execute(q, args).fetchall()]


def migrate_from_json(db: sqlite3.Connection, src: Path) -> dict[str, int]:
    """One-way import of the C149 JSON shape; skips logins already present."""
    doc = json.loads(Path(src).read_text())
    n_acc = n_ins = 0
    for a in doc.get("accounts", []):
        persona = a.get("persona", {}) or {}
        try:
            log_account(
                db,
                provider=a.get("provider", ""),
                login=a["handle"],
                password=a.get("password", ""),
                seat=a.get("seat", ""),
                created=a.get("created", ""),
                public_ip=a.get("public_ip_at_creation"),
                first=persona.get("first", ""),
                last=persona.get("last", ""),
                dob=persona.get("dob", ""),
                gender=persona.get("gender", ""),
                status=a.get("status", ""),
            )
            n_acc += 1
        except sqlite3.IntegrityError:
            continue
    for ins in doc.get("installs", []):
        log_install(
            db,
            app=ins.get("app", ""),
            via=ins.get("via", ""),
            seat=ins.get("seat", ""),
            date=ins.get("date", ""),
            account_login=ins.get("account_login", ""),
            public_ip=ins.get("public_ip_at_install"),
        )
        n_ins += 1
    return {"accounts": n_acc, "installs": n_ins}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default=str(DEFAULT_DB), help="sqlite file (var/, gitignored)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", help="create tables (owner-only file)")
    m = sub.add_parser("migrate", help="import var/farm-accounts.json once")
    m.add_argument("--src", default="var/farm-accounts.json")

    la = sub.add_parser("log-account", help="record an account creation (C149)")
    la.add_argument("--provider", required=True)
    la.add_argument("--login", required=True)
    la.add_argument("--password", required=True)
    la.add_argument("--seat", required=True)
    la.add_argument("--created", required=True, help="YYYY-MM-DD")
    la.add_argument("--ip", default=None, help="public IP at the time (null if unknown)")
    la.add_argument("--status", default="")

    li = sub.add_parser("log-install", help="record a Play install (C149)")
    li.add_argument("--app", required=True)
    li.add_argument("--via", default="google play")
    li.add_argument("--seat", required=True)
    li.add_argument("--date", required=True, help="YYYY-MM-DD")
    li.add_argument("--account-login", required=True)
    li.add_argument("--ip", default=None, help="public IP at the time (null if unknown)")

    sa = sub.add_parser("accounts", help="list/search accounts (passwords hidden)")
    sa.add_argument("--login", default=None)
    sa.add_argument("--seat", default=None)
    si = sub.add_parser("installs", help="list/search installs")
    si.add_argument("--app", default=None)
    si.add_argument("--seat", default=None)
    si.add_argument("--account-login", default=None)

    args = ap.parse_args(argv)
    db = init_db(Path(args.db))
    if args.cmd == "init":
        print(f"OK {args.db}")
    elif args.cmd == "migrate":
        print(migrate_from_json(db, Path(args.src)))
    elif args.cmd == "log-account":
        print(log_account(db, provider=args.provider, login=args.login, password=args.password,
                          seat=args.seat, created=args.created, public_ip=args.ip, status=args.status))
    elif args.cmd == "log-install":
        print(log_install(db, app=args.app, via=args.via, seat=args.seat, date=args.date,
                          account_login=args.account_login, public_ip=args.ip))
    elif args.cmd == "accounts":
        for row in search_accounts(db, login=args.login, seat=args.seat):
            print(row)
    elif args.cmd == "installs":
        for row in search_installs(db, app=args.app, seat=args.seat, account_login=args.account_login):
            print(row)
    db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
