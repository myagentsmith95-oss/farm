"""Provenance store: accounts and installs searchable in sqlite (C150)."""

import sqlite3


def _db(path):
    from tools.provenance import init_db

    return init_db(path)


def test_init_creates_tables(tmp_path):
    db = _db(tmp_path / "p.db")
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"accounts", "installs"} <= tables
    db.close()


def test_log_and_search_account_by_login(tmp_path):
    from tools.provenance import log_account, search_accounts

    db = _db(tmp_path / "p.db")
    log_account(
        db,
        provider="google",
        login="someone@example.com",
        password="s3cret",
        seat="seat2",
        created="2026-12-09",
        public_ip="1.2.3.4",
    )
    rows = search_accounts(db, login="someone")
    assert len(rows) == 1
    assert rows[0]["login"] == "someone@example.com"
    assert rows[0]["public_ip_at_creation"] == "1.2.3.4"
    db.close()


def test_password_never_in_display_rows(tmp_path):
    from tools.provenance import log_account, search_accounts

    db = _db(tmp_path / "p.db")
    log_account(
        db,
        provider="google",
        login="someone@example.com",
        password="s3cret",
        seat="seat2",
        created="2026-12-09",
        public_ip=None,
    )
    row = search_accounts(db, login="someone")[0]
    assert "password" not in row
    assert "s3cret" not in str(row)
    db.close()


def test_password_retrievable_explicitly(tmp_path):
    from tools.provenance import get_password, log_account

    db = _db(tmp_path / "p.db")
    log_account(
        db,
        provider="google",
        login="someone@example.com",
        password="s3cret",
        seat="seat2",
        created="2026-12-09",
        public_ip=None,
    )
    assert get_password(db, "someone@example.com") == "s3cret"
    db.close()


def test_log_and_search_install_by_app(tmp_path):
    from tools.provenance import log_install, search_installs

    db = _db(tmp_path / "p.db")
    log_install(
        db,
        app="reddit",
        via="google play",
        seat="seat2",
        date="2026-12-10",
        account_login="someone@example.com",
        public_ip=None,
    )
    rows = search_installs(db, app="red")
    assert len(rows) == 1
    assert rows[0]["account_login"] == "someone@example.com"
    db.close()


def test_duplicate_login_rejected(tmp_path):
    import pytest

    from tools.provenance import log_account

    db = _db(tmp_path / "p.db")
    kw = dict(
        provider="google",
        login="dup@example.com",
        password="x",
        seat="seat2",
        created="2026-12-09",
        public_ip=None,
    )
    log_account(db, **kw)
    with pytest.raises(sqlite3.IntegrityError):
        log_account(db, **kw)
    db.close()


def test_migrate_from_json_shape(tmp_path):
    from tools.provenance import migrate_from_json, search_accounts, search_installs

    src = tmp_path / "farm-accounts.json"
    src.write_text(
        '{"accounts": [{"provider": "google", "handle": "m@example.com",'
        ' "password": "pw", "seat": "seat2", "created": "2026-12-09",'
        ' "status": "verified-on-device",'
        ' "persona": {"first": "A", "last": "B", "dob": "2000-01-01", "gender": "F"},'
        ' "public_ip_at_creation": null}],'
        ' "installs": [{"app": "reddit", "via": "google play", "seat": "seat2",'
        ' "date": "2026-12-10", "account_login": "m@example.com",'
        ' "public_ip_at_install": null}]}'
    )
    db = _db(tmp_path / "p.db")
    counts = migrate_from_json(db, src)
    assert counts == {"accounts": 1, "installs": 1}
    assert search_accounts(db, login="m@")[0]["login"] == "m@example.com"
    assert search_installs(db, app="reddit")[0]["app"] == "reddit"
    db.close()
