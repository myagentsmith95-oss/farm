"""Provenance store: SQLite single source for accounts, credentials, installs, events.

SQLite under `var/` (gitignored, 0600) is canonical. JSON is import/export only.

Tables:
  accounts(provider, login, username, seat, first, last, dob, gender, persona,
           extra, status, via, created, created_at, confirmed_at,
           public_ip_at_creation, ip_source, notes)  UNIQUE(provider, login)
  credentials(account_id, password, password_ref)  separate from listings/events
  installs(app, via, seat, date, account_login, public_ip_at_install,
           ip_source, logged_at)
  events(ts, kind, account_id, provider, login, public_ip, ip_source, details)
  meta(key, value)

CLI: init | migrate | export | log-account | log-install | log-event |
     accounts | installs | events
Run `provenance.py <cmd> --help` for flags. DB defaults to var/provenance.db.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import sqlite3
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 2
DEFAULT_DB = Path("var/provenance.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY,
    provider TEXT NOT NULL,
    login TEXT NOT NULL,
    username TEXT,
    seat TEXT,
    first TEXT,
    last TEXT,
    dob TEXT,
    gender TEXT,
    persona TEXT,
    extra TEXT,
    status TEXT,
    via TEXT,
    created TEXT,
    created_at TEXT,
    confirmed_at TEXT,
    public_ip_at_creation TEXT,
    ip_source TEXT,
    notes TEXT,
    UNIQUE(provider, login)
);
CREATE TABLE IF NOT EXISTS credentials (
    account_id INTEGER PRIMARY KEY REFERENCES accounts(id) ON DELETE CASCADE,
    password TEXT,
    password_ref TEXT
);
CREATE TABLE IF NOT EXISTS installs (
    id INTEGER PRIMARY KEY,
    app TEXT NOT NULL,
    via TEXT NOT NULL,
    seat TEXT,
    date TEXT,
    account_login TEXT,
    public_ip_at_install TEXT,
    ip_source TEXT,
    logged_at TEXT
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    kind TEXT NOT NULL,
    account_id INTEGER,
    provider TEXT,
    login TEXT,
    public_ip TEXT,
    ip_source TEXT,
    details TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_account ON events(account_id);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);
"""


def now_utc() -> str:
    return (
        _dt.datetime.now(_dt.timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def _connect(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def _tables(db: sqlite3.Connection) -> set[str]:
    return {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _columns(db: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in db.execute(f"PRAGMA table_info({table})")}


def _json_or_none(value: Any) -> str | None:
    return json.dumps(value, sort_keys=True) if value is not None else None


def _parse_json(value: Any) -> Any:
    if value in (None, ""):
        return None
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return value


def _add_event(
    db: sqlite3.Connection,
    *,
    kind: str,
    ts: str | None = None,
    account_id: int | None = None,
    provider: str | None = None,
    login: str | None = None,
    public_ip: str | None = None,
    ip_source: str | None = None,
    details: dict[str, Any] | None = None,
) -> int:
    cur = db.execute(
        "INSERT INTO events (ts, kind, account_id, provider, login, public_ip,"
        " ip_source, details) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            ts or now_utc(),
            kind,
            account_id,
            provider,
            login,
            public_ip,
            ip_source,
            _json_or_none(details),
        ),
    )
    return int(cur.lastrowid or 0)


def _upgrade_legacy_schema(db: sqlite3.Connection) -> None:
    """Upgrade the pre-v2 password/per-login schema to the v2 tables in place."""
    db.commit()
    legacy_accounts = [
        dict(r) for r in db.execute("SELECT * FROM accounts ORDER BY id")
    ]
    legacy_installs: list[dict[str, Any]] = []
    if "installs" in _tables(db):
        legacy_installs = [
            dict(r) for r in db.execute("SELECT * FROM installs ORDER BY id")
        ]
    db.execute("ALTER TABLE accounts RENAME TO _legacy_accounts")
    if "installs" in _tables(db):
        db.execute("ALTER TABLE installs RENAME TO _legacy_installs")
    db.commit()
    db.executescript(SCHEMA)
    db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    for row in legacy_accounts:
        created = row.get("created")
        created_at = created or now_utc()
        cur = db.execute(
            "INSERT INTO accounts (provider, login, seat, first, last, dob, gender,"
            " status, created, created_at, public_ip_at_creation, notes)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                row.get("provider", ""),
                row.get("login", ""),
                row.get("seat"),
                row.get("first"),
                row.get("last"),
                row.get("dob"),
                row.get("gender"),
                row.get("status"),
                created or str(created_at)[:10],
                created_at,
                row.get("public_ip_at_creation"),
                row.get("notes"),
            ),
        )
        account_id = int(cur.lastrowid or 0)
        password = row.get("password")
        if password is not None:
            db.execute(
                "INSERT INTO credentials (account_id, password) VALUES (?, ?)",
                (account_id, password),
            )
        _add_event(
            db,
            kind="account_created",
            ts=created_at,
            account_id=account_id,
            provider=row.get("provider"),
            login=row.get("login"),
            public_ip=row.get("public_ip_at_creation"),
            details={
                "source": "legacy-db-upgrade",
                "status": row.get("status"),
            },
        )
    for row in legacy_installs:
        cur = db.execute(
            "INSERT INTO installs (app, via, seat, date, account_login,"
            " public_ip_at_install, logged_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                row.get("app", ""),
                row.get("via", ""),
                row.get("seat"),
                row.get("date"),
                row.get("account_login"),
                row.get("public_ip_at_install"),
                row.get("date"),
            ),
        )
        install_id = int(cur.lastrowid or 0)
        _add_event(
            db,
            kind="install",
            ts=row.get("date") or now_utc(),
            login=row.get("account_login"),
            public_ip=row.get("public_ip_at_install"),
            details={
                "source": "legacy-db-upgrade",
                "install_id": install_id,
                "app": row.get("app"),
                "via": row.get("via"),
                "seat": row.get("seat"),
                "date": row.get("date"),
            },
        )
    db.execute("DROP TABLE _legacy_accounts")
    if "installs" in _tables(db) and "_legacy_installs" in _tables(db):
        db.execute("DROP TABLE _legacy_installs")
    db.commit()


def init_db(path: Path = DEFAULT_DB) -> sqlite3.Connection:
    """Create/migrate the schema; file is owner-only (0600)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = _connect(path)
    tables = _tables(db)
    if "accounts" in tables:
        cols = _columns(db, "accounts")
        if "created_at" not in cols or "password" in cols:
            _upgrade_legacy_schema(db)
    db.executescript(SCHEMA)
    db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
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
    password: str | None = None,
    password_ref: str | None = None,
    username: str | None = None,
    via: str | None = None,
    seat: str,
    created: str | None = None,
    created_at: str | None = None,
    confirmed_at: str | None = None,
    public_ip: str | None = None,
    ip_source: str | None = None,
    first: str = "",
    last: str = "",
    dob: str = "",
    gender: str = "",
    status: str = "",
    notes: str | None = None,
    persona: dict[str, Any] | None = None,
    extra: dict[str, Any] | None = None,
) -> int:
    if created_at is None:
        if created:
            created_at = created if "T" in created or " " in created else created
        else:
            created_at = now_utc()
    if created is None:
        created = str(created_at)[:10]
    persona_doc = persona
    if persona_doc is None and any((first, last, dob, gender)):
        persona_doc = {
            k: v
            for k, v in (("first", first), ("last", last), ("dob", dob), ("gender", gender))
            if v
        }
    cur = db.execute(
        "INSERT INTO accounts (provider, login, username, seat, first, last, dob,"
        " gender, persona, extra, status, via, created, created_at, confirmed_at,"
        " public_ip_at_creation, ip_source, notes)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            provider,
            login,
            username,
            seat,
            first,
            last,
            dob,
            gender,
            _json_or_none(persona_doc),
            _json_or_none(extra),
            status,
            via,
            created,
            created_at,
            confirmed_at,
            public_ip,
            ip_source,
            notes,
        ),
    )
    account_id = int(cur.lastrowid or 0)
    if password is not None or password_ref is not None:
        db.execute(
            "INSERT INTO credentials (account_id, password, password_ref)"
            " VALUES (?, ?, ?)",
            (account_id, password, password_ref),
        )
    _add_event(
        db,
        kind="account_created",
        ts=created_at,
        account_id=account_id,
        provider=provider,
        login=login,
        public_ip=public_ip,
        ip_source=ip_source,
        details={
            "source": "log_account",
            "via": via,
            "status": status,
            "username": username,
        },
    )
    db.commit()
    return account_id


def get_password(
    db: sqlite3.Connection, login: str, provider: str | None = None
) -> str | None:
    """Explicit secret fetch; never part of a listing row."""
    if provider is not None:
        row = db.execute(
            "SELECT c.password FROM credentials c JOIN accounts a ON a.id = c.account_id"
            " WHERE a.login = ? AND a.provider = ?",
            (login, provider),
        ).fetchone()
    else:
        row = db.execute(
            "SELECT c.password FROM credentials c JOIN accounts a ON a.id = c.account_id"
            " WHERE a.login = ? ORDER BY a.id LIMIT 1",
            (login,),
        ).fetchone()
    return row["password"] if row else None


def search_accounts(
    db: sqlite3.Connection,
    *,
    login: str | None = None,
    seat: str | None = None,
    provider: str | None = None,
) -> list[dict[str, Any]]:
    """Display rows: credentials hidden (has_password/password_ref only)."""
    q = (
        "SELECT a.id, a.provider, a.login, a.username, a.seat, a.first, a.last,"
        " a.dob, a.gender, a.persona, a.extra, a.status, a.via, a.created,"
        " a.created_at, a.confirmed_at, a.public_ip_at_creation, a.ip_source,"
        " a.notes, c.password_ref,"
        " CASE WHEN c.password IS NOT NULL AND c.password != '' THEN 1 ELSE 0 END"
        " AS has_password"
        " FROM accounts a LEFT JOIN credentials c ON c.account_id = a.id WHERE 1=1"
    )
    args: list[Any] = []
    for col, value in (("a.login", login), ("a.seat", seat), ("a.provider", provider)):
        if value is not None:
            q += f" AND {col} LIKE ?"
            args.append(f"%{value}%")
    q += " ORDER BY a.id"
    rows: list[dict[str, Any]] = []
    for r in db.execute(q, args).fetchall():
        row = dict(r)
        row["persona"] = _parse_json(row.get("persona"))
        row["extra"] = _parse_json(row.get("extra"))
        row["has_password"] = bool(row["has_password"])
        rows.append(row)
    return rows


def log_install(
    db: sqlite3.Connection,
    *,
    app: str,
    via: str,
    seat: str,
    date: str,
    account_login: str,
    public_ip: str | None,
    ip_source: str | None = None,
) -> int:
    logged_at = now_utc()
    cur = db.execute(
        "INSERT INTO installs (app, via, seat, date, account_login,"
        " public_ip_at_install, ip_source, logged_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (app, via, seat, date, account_login, public_ip, ip_source, logged_at),
    )
    install_id = int(cur.lastrowid or 0)
    _add_event(
        db,
        kind="install",
        ts=logged_at,
        login=account_login,
        public_ip=public_ip,
        ip_source=ip_source,
        details={
            "source": "log_install",
            "install_id": install_id,
            "app": app,
            "via": via,
            "seat": seat,
            "date": date,
        },
    )
    db.commit()
    return install_id


def search_installs(
    db: sqlite3.Connection,
    *,
    app: str | None = None,
    seat: str | None = None,
    account_login: str | None = None,
) -> list[dict[str, Any]]:
    q = (
        "SELECT id, app, via, seat, date, account_login, public_ip_at_install,"
        " ip_source, logged_at FROM installs WHERE 1=1"
    )
    args: list[Any] = []
    for col, value in (
        ("app", app),
        ("seat", seat),
        ("account_login", account_login),
    ):
        if value is not None:
            q += f" AND {col} LIKE ?"
            args.append(f"%{value}%")
    q += " ORDER BY id"
    return [dict(r) for r in db.execute(q, args).fetchall()]


def log_event(
    db: sqlite3.Connection,
    *,
    kind: str,
    ts: str | None = None,
    account_id: int | None = None,
    provider: str | None = None,
    login: str | None = None,
    public_ip: str | None = None,
    ip_source: str | None = None,
    details: dict[str, Any] | None = None,
) -> int:
    row_id = _add_event(
        db,
        kind=kind,
        ts=ts,
        account_id=account_id,
        provider=provider,
        login=login,
        public_ip=public_ip,
        ip_source=ip_source,
        details=details,
    )
    db.commit()
    return row_id


def search_events(
    db: sqlite3.Connection,
    *,
    kind: str | None = None,
    provider: str | None = None,
    login: str | None = None,
    since: str | None = None,
) -> list[dict[str, Any]]:
    q = (
        "SELECT id, ts, kind, account_id, provider, login, public_ip, ip_source,"
        " details FROM events WHERE 1=1"
    )
    args: list[Any] = []
    for col, value in (
        ("kind", kind),
        ("provider", provider),
        ("login", login),
    ):
        if value is not None:
            q += f" AND {col} LIKE ?"
            args.append(f"%{value}%")
    if since is not None:
        q += " AND ts >= ?"
        args.append(since)
    q += " ORDER BY id"
    rows: list[dict[str, Any]] = []
    for r in db.execute(q, args).fetchall():
        row = dict(r)
        row["details"] = _parse_json(row.get("details"))
        rows.append(row)
    return rows


def _account_from_json(doc: dict[str, Any]) -> dict[str, Any]:
    persona = doc.get("persona") or {}
    known = {
        "provider", "handle", "login", "username", "password", "password_ref",
        "via", "seat", "created", "created_at", "confirmed", "confirmed_at",
        "status", "public_ip_at_creation", "public_ip_source", "ip_source",
        "persona", "notes",
    }
    extra = {k: v for k, v in doc.items() if k not in known}
    created_at = doc.get("created_at") or doc.get("created") or now_utc()
    created = doc.get("created") or str(created_at)[:10]
    return {
        "provider": doc.get("provider", ""),
        "login": doc.get("handle") or doc.get("login") or "",
        "username": doc.get("username"),
        "password": doc.get("password"),
        "password_ref": doc.get("password_ref"),
        "via": doc.get("via"),
        "seat": doc.get("seat"),
        "created": created,
        "created_at": created_at,
        "confirmed_at": doc.get("confirmed_at") or doc.get("confirmed"),
        "public_ip": doc.get("public_ip_at_creation"),
        "ip_source": doc.get("ip_source") or doc.get("public_ip_source"),
        "status": doc.get("status", ""),
        "notes": doc.get("notes"),
        "persona": persona,
        "extra": extra or None,
        "first": persona.get("first", ""),
        "last": persona.get("last", ""),
        "dob": persona.get("dob", ""),
        "gender": persona.get("gender", ""),
    }


def _merge_account_doc(
    db: sqlite3.Connection, account_id: int, incoming: dict[str, Any]
) -> None:
    existing = db.execute(
        "SELECT * FROM accounts WHERE id = ?", (account_id,)
    ).fetchone()
    cred = db.execute(
        "SELECT password, password_ref FROM credentials WHERE account_id = ?",
        (account_id,),
    ).fetchone()
    assert existing is not None
    old_persona = _parse_json(existing["persona"]) or {}
    new_persona = incoming["persona"] or {}
    merged_persona = old_persona if isinstance(old_persona, dict) else {}
    merged_persona = {**merged_persona, **new_persona}
    old_extra = _parse_json(existing["extra"]) or {}
    if not isinstance(old_extra, dict):
        old_extra = {}
    new_extra = incoming["extra"] or {}
    merged_extra = {**new_extra, **old_extra}

    old_status = existing["status"] or ""
    new_status = incoming["status"] or ""
    if old_status and new_status:
        if new_status in old_status or len(old_status) >= len(new_status):
            status = old_status
        else:
            status = new_status
    else:
        status = old_status or new_status
    notes = existing["notes"] if existing["notes"] is not None else incoming["notes"]
    created = existing["created"] or incoming["created"]
    created_at = existing["created_at"] or incoming["created_at"]
    confirmed_at = existing["confirmed_at"] or incoming["confirmed_at"]
    public_ip = existing["public_ip_at_creation"] or incoming["public_ip"]
    ip_source = existing["ip_source"] or incoming["ip_source"]
    via = existing["via"] or incoming["via"]
    username = existing["username"] or incoming["username"]
    first = existing["first"] or incoming["first"]
    last = existing["last"] or incoming["last"]
    dob = existing["dob"] or incoming["dob"]
    gender = existing["gender"] or incoming["gender"]

    db.execute(
        "UPDATE accounts SET username=?, first=?, last=?, dob=?, gender=?,"
        " persona=?, extra=?, status=?, via=?, created=?, created_at=?,"
        " confirmed_at=?, public_ip_at_creation=?, ip_source=?, notes=? WHERE id=?",
        (
            username, first, last, dob, gender,
            _json_or_none(merged_persona or None),
            _json_or_none(merged_extra or None),
            status, via, created, created_at, confirmed_at, public_ip, ip_source,
            notes, account_id,
        ),
    )
    old_password = cred["password"] if cred else None
    old_ref = cred["password_ref"] if cred else None
    password = old_password if old_password not in (None, "") else incoming["password"]
    password_ref = old_ref or incoming["password_ref"]
    if password is not None or password_ref is not None:
        db.execute(
            "INSERT INTO credentials (account_id, password, password_ref)"
            " VALUES (?, ?, ?) ON CONFLICT(account_id) DO UPDATE SET"
            " password=excluded.password, password_ref=excluded.password_ref",
            (account_id, password, password_ref),
        )


def migrate_from_json(
    db: sqlite3.Connection, src: Path, *, update_existing: bool = False
) -> dict[str, int]:
    """Import/merge a farm-accounts JSON export; returns inserted counts."""
    doc = json.loads(Path(src).read_text())
    n_acc = n_ins = 0
    for key in ("rule", "public_ip_verified"):
        if key in doc:
            value = doc[key] if isinstance(doc[key], str) else json.dumps(doc[key])
            db.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?)"
                " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )
    for raw in doc.get("accounts", []):
        if not isinstance(raw, dict):
            continue
        item = _account_from_json(raw)
        if not item["provider"] or not item["login"]:
            continue
        existing = db.execute(
            "SELECT id FROM accounts WHERE provider = ? AND login = ?",
            (item["provider"], item["login"]),
        ).fetchone()
        if existing is not None:
            if update_existing:
                _merge_account_doc(db, int(existing["id"]), item)
            continue
        cur = db.execute(
            "INSERT INTO accounts (provider, login, username, seat, first, last,"
            " dob, gender, persona, extra, status, via, created, created_at,"
            " confirmed_at, public_ip_at_creation, ip_source, notes)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                item["provider"], item["login"], item["username"], item["seat"],
                item["first"], item["last"], item["dob"], item["gender"],
                _json_or_none(item["persona"] or None),
                _json_or_none(item["extra"]),
                item["status"], item["via"], item["created"], item["created_at"],
                item["confirmed_at"], item["public_ip"], item["ip_source"],
                item["notes"],
            ),
        )
        account_id = int(cur.lastrowid or 0)
        if item["password"] is not None or item["password_ref"] is not None:
            db.execute(
                "INSERT INTO credentials (account_id, password, password_ref)"
                " VALUES (?, ?, ?)",
                (account_id, item["password"], item["password_ref"]),
            )
        _add_event(
            db,
            kind="account_created",
            ts=item["created_at"],
            account_id=account_id,
            provider=item["provider"],
            login=item["login"],
            public_ip=item["public_ip"],
            ip_source=item["ip_source"],
            details={
                "source": "json-import",
                "via": item["via"],
                "status": item["status"],
                "username": item["username"],
            },
        )
        n_acc += 1
    existing_installs = search_installs(db)
    for raw in doc.get("installs", []):
        if not isinstance(raw, dict):
            continue
        app = raw.get("app", "")
        via = raw.get("via", "")
        seat = raw.get("seat", "")
        date = raw.get("date", "")
        login = raw.get("account_login", "")
        if any(
            (r["app"], r["via"], r["seat"], r["date"], r["account_login"])
            == (app, via, seat, date, login)
            for r in existing_installs
        ):
            continue
        cur = db.execute(
            "INSERT INTO installs (app, via, seat, date, account_login,"
            " public_ip_at_install, logged_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                app, via, seat, date, login, raw.get("public_ip_at_install"), date,
            ),
        )
        install_id = int(cur.lastrowid or 0)
        _add_event(
            db,
            kind="install",
            ts=date or now_utc(),
            login=login,
            public_ip=raw.get("public_ip_at_install"),
            details={
                "source": "json-import",
                "install_id": install_id,
                "app": app,
                "via": via,
                "seat": seat,
                "date": date,
            },
        )
        existing_installs.append(
            {
                "id": install_id,
                "app": app,
                "via": via,
                "seat": seat,
                "date": date,
                "account_login": login,
            }
        )
        n_ins += 1
    db.commit()
    return {"accounts": n_acc, "installs": n_ins}


def export_json(db: sqlite3.Connection) -> dict[str, Any]:
    """Export the ledger in the legacy JSON shape (for backup/interchange)."""
    doc: dict[str, Any] = {}
    for key in ("rule", "public_ip_verified"):
        row = db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        if row:
            doc[key] = _parse_json(row["value"])
    accounts: list[dict[str, Any]] = []
    for row in search_accounts(db):
        entry: dict[str, Any] = {
            "created": row["created"],
            "provider": row["provider"],
            "handle": row["login"],
            "password": get_password(db, row["login"], provider=row["provider"]),
            "persona": row["persona"] or {},
            "public_ip_at_creation": row["public_ip_at_creation"],
            "seat": row["seat"],
            "status": row["status"],
        }
        for key in (
            "username", "password_ref", "via", "confirmed_at", "ip_source", "notes",
        ):
            if row.get(key) is not None:
                target = "confirmed" if key == "confirmed_at" else key
                entry[target] = row[key]
        if row.get("created_at") and row["created_at"] != row["created"]:
            entry["created_at"] = row["created_at"]
        if isinstance(row.get("extra"), dict):
            entry.update(row["extra"])
        accounts.append(entry)
    installs = [
        {
            "app": row["app"],
            "via": row["via"],
            "seat": row["seat"],
            "date": row["date"],
            "account_login": row["account_login"],
            "public_ip_at_install": row["public_ip_at_install"],
        }
        for row in search_installs(db)
    ]
    doc["accounts"] = accounts
    doc["installs"] = installs
    return doc


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default=str(DEFAULT_DB), help="sqlite file (var/, gitignored)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", help="create/upgrade tables (owner-only file)")
    m = sub.add_parser("migrate", help="import/merge JSON accounts into sqlite")
    m.add_argument("--src", default="var/farm-accounts.json")
    m.add_argument("--update", action="store_true", help="merge into existing providers")

    ex = sub.add_parser("export", help="write legacy-shape JSON backup (0600)")
    ex.add_argument("--out", required=True)

    la = sub.add_parser("log-account", help="record an account creation (C149)")
    la.add_argument("--provider", required=True)
    la.add_argument("--login", required=True)
    la.add_argument("--password", default=None, help="omit for SSO accounts")
    la.add_argument("--password-ref", default=None)
    la.add_argument("--username", default=None)
    la.add_argument("--via", default=None)
    la.add_argument("--seat", required=True)
    la.add_argument("--created", default=None, help="date or ISO-8601 UTC; default now UTC")
    la.add_argument("--ip", default=None, help="public IP at the time (null if unknown)")
    la.add_argument("--ip-source", default=None)
    la.add_argument("--status", default="")
    la.add_argument("--first", default="")
    la.add_argument("--last", default="")
    la.add_argument("--dob", default="")
    la.add_argument("--gender", default="")
    la.add_argument("--notes", default=None)

    li = sub.add_parser("log-install", help="record a Play install (C149)")
    li.add_argument("--app", required=True)
    li.add_argument("--via", default="google play")
    li.add_argument("--seat", required=True)
    li.add_argument("--date", required=True)
    li.add_argument("--account-login", required=True)
    li.add_argument("--ip", default=None, help="public IP at the time (null if unknown)")
    li.add_argument("--ip-source", default=None)

    le = sub.add_parser("log-event", help="append an audit event")
    le.add_argument("--kind", required=True)
    le.add_argument("--ts", default=None)
    le.add_argument("--account-id", type=int, default=None)
    le.add_argument("--provider", default=None)
    le.add_argument("--login", default=None)
    le.add_argument("--ip", default=None)
    le.add_argument("--ip-source", default=None)
    le.add_argument("--details", default=None, help="JSON object")

    sa = sub.add_parser("accounts", help="list/search accounts (passwords hidden)")
    sa.add_argument("--login", default=None)
    sa.add_argument("--seat", default=None)
    sa.add_argument("--provider", default=None)
    si = sub.add_parser("installs", help="list/search installs")
    si.add_argument("--app", default=None)
    si.add_argument("--seat", default=None)
    si.add_argument("--account-login", default=None)
    se = sub.add_parser("events", help="list/search append-only events")
    se.add_argument("--kind", default=None)
    se.add_argument("--provider", default=None)
    se.add_argument("--login", default=None)
    se.add_argument("--since", default=None)

    args = ap.parse_args(argv)
    db = init_db(Path(args.db))
    try:
        if args.cmd == "init":
            print(f"OK {args.db}")
        elif args.cmd == "migrate":
            print(
                migrate_from_json(
                    db, Path(args.src), update_existing=bool(args.update)
                )
            )
        elif args.cmd == "export":
            out = Path(args.out)
            out.write_text(json.dumps(export_json(db), indent=2) + "\n")
            try:
                os.chmod(out, 0o600)
            except OSError:
                pass
            print(f"OK {out}")
        elif args.cmd == "log-account":
            created = args.created
            created_at = None
            if created and ("T" in created or " " in created):
                created_at, created = created, created[:10]
            print(
                log_account(
                    db,
                    provider=args.provider,
                    login=args.login,
                    password=args.password,
                    password_ref=args.password_ref,
                    username=args.username,
                    via=args.via,
                    seat=args.seat,
                    created=created,
                    created_at=created_at,
                    public_ip=args.ip,
                    ip_source=args.ip_source,
                    status=args.status,
                    first=args.first,
                    last=args.last,
                    dob=args.dob,
                    gender=args.gender,
                    notes=args.notes,
                )
            )
        elif args.cmd == "log-install":
            print(
                log_install(
                    db,
                    app=args.app,
                    via=args.via,
                    seat=args.seat,
                    date=args.date,
                    account_login=args.account_login,
                    public_ip=args.ip,
                    ip_source=args.ip_source,
                )
            )
        elif args.cmd == "log-event":
            details = json.loads(args.details) if args.details else None
            print(
                log_event(
                    db,
                    kind=args.kind,
                    ts=args.ts,
                    account_id=args.account_id,
                    provider=args.provider,
                    login=args.login,
                    public_ip=args.ip,
                    ip_source=args.ip_source,
                    details=details,
                )
            )
        elif args.cmd == "accounts":
            for row in search_accounts(
                db, login=args.login, seat=args.seat, provider=args.provider
            ):
                print(row)
        elif args.cmd == "installs":
            for row in search_installs(
                db, app=args.app, seat=args.seat, account_login=args.account_login
            ):
                print(row)
        elif args.cmd == "events":
            for row in search_events(
                db,
                kind=args.kind,
                provider=args.provider,
                login=args.login,
                since=args.since,
            ):
                print(row)
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
