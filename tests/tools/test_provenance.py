"""Provenance store: SQLite single source for accounts, credentials, installs, events."""

import json


def _db(path):
    from tools.provenance import init_db

    return init_db(path)


def test_init_creates_schema_and_version(tmp_path):
    db = _db(tmp_path / "p.db")
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"accounts", "installs", "credentials", "events", "meta"} <= tables
    version = db.execute("PRAGMA user_version").fetchone()[0]
    assert version == 2
    db.close()


def test_log_and_search_account_with_timestamp_ip_and_persona(tmp_path):
    from tools.provenance import log_account, search_accounts

    db = _db(tmp_path / "p.db")
    log_account(
        db,
        provider="google",
        login="someone@example.com",
        username="someone",
        password="s3cret",
        seat="seat2",
        created_at="2026-12-20T14:35:00Z",
        public_ip="1.2.3.4",
        ip_source="api.ipify.org",
        via="google-sso",
        first="A",
        last="B",
        dob="2000-01-01",
        gender="F",
        status="verified",
        persona={"first": "A", "last": "B", "town": "Tredegar"},
        extra={"photo": "k.jpg"},
    )
    rows = search_accounts(db, login="someone")
    assert len(rows) == 1
    row = rows[0]
    assert row["login"] == "someone@example.com"
    assert row["username"] == "someone"
    assert row["created"] == "2026-12-20"
    assert row["created_at"] == "2026-12-20T14:35:00Z"
    assert row["public_ip_at_creation"] == "1.2.3.4"
    assert row["ip_source"] == "api.ipify.org"
    assert row["persona"] == {"first": "A", "last": "B", "town": "Tredegar"}
    assert row["extra"] == {"photo": "k.jpg"}
    assert row["has_password"] is True
    assert row["password_ref"] is None
    assert "password" not in row
    assert "s3cret" not in str(row)
    db.close()


def test_sso_account_without_password_uses_ref(tmp_path):
    from tools.provenance import get_password, log_account, search_accounts

    db = _db(tmp_path / "p.db")
    log_account(
        db,
        provider="reddit",
        login="someone@example.com",
        username="Icy-Recognition7611",
        password=None,
        password_ref="Google SSO via accounts[0]",
        via="google-sso",
        seat="seat2",
        created_at="2026-12-20T14:35:00Z",
        public_ip="89.235.255.7",
    )
    row = search_accounts(db, provider="reddit")[0]
    assert row["has_password"] is False
    assert row["password_ref"] == "Google SSO via accounts[0]"
    assert get_password(db, "someone@example.com", provider="reddit") is None
    db.close()


def test_same_login_allowed_for_different_providers(tmp_path):
    from tools.provenance import get_password, log_account, search_accounts

    db = _db(tmp_path / "p.db")
    for provider, password in (("google", "g-pw"), ("facebook", "f-pw")):
        log_account(
            db,
            provider=provider,
            login="same@example.com",
            password=password,
            seat="seat2",
            created="2026-12-09",
            public_ip=None,
        )
    rows = search_accounts(db, login="same@")
    assert {r["provider"] for r in rows} == {"google", "facebook"}
    assert get_password(db, "same@example.com", provider="google") == "g-pw"
    assert get_password(db, "same@example.com", provider="facebook") == "f-pw"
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


def test_duplicate_same_provider_login_rejected(tmp_path):
    import sqlite3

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


def test_log_account_appends_event_with_ip_and_no_secret(tmp_path):
    from tools.provenance import log_account, search_events

    db = _db(tmp_path / "p.db")
    log_account(
        db,
        provider="reddit",
        login="someone@example.com",
        password="very-secret-pw",
        password_ref="Google SSO",
        username="Icy-Recognition7611",
        via="google-sso",
        seat="seat2",
        created_at="2026-12-20T14:35:00Z",
        public_ip="89.235.255.7",
        ip_source="api.ipify.org",
        status="confirmed-active-on-device",
    )
    events = search_events(db, provider="reddit")
    assert len(events) == 1
    event = events[0]
    assert event["kind"] == "account_created"
    assert event["ts"] == "2026-12-20T14:35:00Z"
    assert event["public_ip"] == "89.235.255.7"
    assert event["ip_source"] == "api.ipify.org"
    assert event["details"]["via"] == "google-sso"
    assert "very-secret-pw" not in str(event)
    db.close()


def test_log_install_appends_event(tmp_path):
    from tools.provenance import log_install, search_events, search_installs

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
    events = search_events(db, kind="install")
    assert len(events) == 1
    assert events[0]["details"]["app"] == "reddit"
    db.close()


def test_migrate_from_json_new_shape_and_idempotent(tmp_path):
    from tools.provenance import (
        get_password,
        init_db,
        migrate_from_json,
        search_accounts,
        search_events,
        search_installs,
    )

    src = tmp_path / "farm-accounts.json"
    src.write_text(
        json.dumps(
            {
                "accounts": [
                    {
                        "provider": "google",
                        "handle": "m@example.com",
                        "password": "pw",
                        "seat": "seat2",
                        "created": "2026-12-09",
                        "status": "verified-on-device",
                        "persona": {
                            "first": "A",
                            "last": "B",
                            "dob": "2000-01-01",
                            "gender": "F",
                            "town": "Tredegar",
                        },
                        "public_ip_at_creation": None,
                    },
                    {
                        "provider": "reddit",
                        "handle": "m@example.com",
                        "username": "Icy-Recognition7611",
                        "password": None,
                        "password_ref": "Google SSO via accounts[0]",
                        "via": "google-sso",
                        "seat": "seat2",
                        "created": "2026-12-20",
                        "confirmed": "2026-12-20",
                        "status": "confirmed-active-on-device",
                        "persona": {"first": "A", "last": "B"},
                        "public_ip_at_creation": "89.235.255.7",
                    },
                ],
                "installs": [
                    {
                        "app": "reddit",
                        "via": "google play",
                        "seat": "seat2",
                        "date": "2026-12-10",
                        "account_login": "m@example.com",
                        "public_ip_at_install": None,
                    }
                ],
                "rule": "captured at the time",
                "public_ip_verified": {"ip": "1.2.3.4", "at": "2026-12-13"},
            }
        )
    )
    db = init_db(tmp_path / "p.db")
    counts = migrate_from_json(db, src)
    assert counts == {"accounts": 2, "installs": 1}
    assert migrate_from_json(db, src) == {"accounts": 0, "installs": 0}
    accounts = search_accounts(db, login="m@")
    assert {r["provider"] for r in accounts} == {"google", "reddit"}
    reddit = next(r for r in accounts if r["provider"] == "reddit")
    assert reddit["username"] == "Icy-Recognition7611"
    assert reddit["via"] == "google-sso"
    assert reddit["confirmed_at"] == "2026-12-20"
    assert get_password(db, "m@example.com", provider="google") == "pw"
    assert get_password(db, "m@example.com", provider="reddit") is None
    assert search_installs(db, app="reddit")[0]["app"] == "reddit"
    assert len(search_events(db, kind="account_created")) == 2
    assert len(search_events(db, kind="install")) == 1
    rule = db.execute("SELECT value FROM meta WHERE key='rule'").fetchone()[0]
    assert rule == "captured at the time"
    verified = json.loads(
        db.execute("SELECT value FROM meta WHERE key='public_ip_verified'").fetchone()[0]
    )
    assert verified["ip"] == "1.2.3.4"
    db.close()


def _make_legacy_db(path):
    import sqlite3

    db = sqlite3.connect(path)
    db.executescript(
        """
        CREATE TABLE accounts (
            id INTEGER PRIMARY KEY,
            provider TEXT NOT NULL,
            login TEXT NOT NULL UNIQUE,
            password TEXT NOT NULL,
            first TEXT, last TEXT, dob TEXT, gender TEXT,
            seat TEXT, created TEXT, status TEXT,
            public_ip_at_creation TEXT,
            notes TEXT
        );
        CREATE TABLE installs (
            id INTEGER PRIMARY KEY,
            app TEXT NOT NULL,
            via TEXT NOT NULL,
            seat TEXT,
            date TEXT,
            account_login TEXT,
            public_ip_at_install TEXT
        );
        INSERT INTO accounts (provider, login, password, first, last, dob, gender,
            seat, created, status, public_ip_at_creation, notes)
        VALUES ('google', 'legacy@example.com', 'legacy-pw', 'Kellie', 'Rosenbaum',
            '1982-02-06', 'F', 'seat2', '2026-12-09',
            'verified-on-device+linkedin-onboarded', NULL, 'linkedin sso note');
        INSERT INTO installs (app, via, seat, date, account_login, public_ip_at_install)
        VALUES ('reddit', 'google play', 'seat2', '2026-12-10', 'legacy@example.com', NULL),
               ('facebook', 'google play update', 'seat2', '2026-12-13', 'legacy@example.com', '84.52.5.142');
        """
    )
    db.commit()
    db.close()


def test_legacy_schema_upgrade_preserves_notes_and_data(tmp_path):
    from tools.provenance import get_password, init_db, search_accounts, search_installs

    path = tmp_path / "old.db"
    _make_legacy_db(path)
    db = init_db(path)
    assert db.execute("PRAGMA user_version").fetchone()[0] == 2
    acc = search_accounts(db, login="legacy@")[0]
    assert acc["status"] == "verified-on-device+linkedin-onboarded"
    assert acc["notes"] == "linkedin sso note"
    assert acc["created_at"] == "2026-12-09"
    assert get_password(db, "legacy@example.com", provider="google") == "legacy-pw"
    assert len(search_installs(db)) == 2
    db.close()


def test_migrate_update_existing_merges_json_into_legacy_db(tmp_path):
    from tools.provenance import (
        init_db,
        migrate_from_json,
        search_accounts,
        search_installs,
    )

    path = tmp_path / "old.db"
    _make_legacy_db(path)
    src = tmp_path / "farm-accounts.json"
    src.write_text(
        json.dumps(
            {
                "accounts": [
                    {
                        "provider": "google",
                        "handle": "legacy@example.com",
                        "password": "legacy-pw",
                        "seat": "seat2",
                        "created": "2026-12-09",
                        "status": "verified-on-device",
                        "persona": {"first": "Kellie", "last": "Rosenbaum", "town": "Tredegar"},
                        "public_ip_at_creation": None,
                    },
                    {
                        "provider": "reddit",
                        "handle": "legacy@example.com",
                        "username": "Icy-Recognition7611",
                        "password": None,
                        "password_ref": "Google SSO via accounts[0]",
                        "via": "google-sso",
                        "seat": "seat2",
                        "created": "2026-12-20",
                        "status": "confirmed-active-on-device",
                        "persona": {"first": "Kellie", "last": "Rosenbaum"},
                        "public_ip_at_creation": "89.235.255.7",
                    },
                ],
                "installs": [
                    {
                        "app": "reddit",
                        "via": "google play",
                        "seat": "seat2",
                        "date": "2026-12-10",
                        "account_login": "legacy@example.com",
                        "public_ip_at_install": None,
                    }
                ],
            }
        )
    )
    db = init_db(path)
    counts = migrate_from_json(db, src, update_existing=True)
    assert counts == {"accounts": 1, "installs": 0}
    accounts = search_accounts(db, login="legacy@")
    assert {r["provider"] for r in accounts} == {"google", "reddit"}
    google = next(r for r in accounts if r["provider"] == "google")
    assert google["status"] == "verified-on-device+linkedin-onboarded"
    assert google["notes"] == "linkedin sso note"
    assert google["persona"]["town"] == "Tredegar"
    assert len(search_installs(db)) == 2
    db.close()


def test_export_json_roundtrip(tmp_path):
    from tools.provenance import (
        export_json,
        log_account,
        log_install,
        migrate_from_json,
    )

    db = _db(tmp_path / "p.db")
    log_account(
        db,
        provider="reddit",
        login="r@example.com",
        username="Icy-Recognition7611",
        password=None,
        password_ref="Google SSO via accounts[0]",
        via="google-sso",
        seat="seat2",
        created_at="2026-12-20T14:35:00Z",
        public_ip="89.235.255.7",
        status="confirmed-active-on-device",
        persona={"first": "A", "last": "B"},
        extra={"photo": "k.jpg"},
    )
    log_install(
        db,
        app="reddit",
        via="google play",
        seat="seat2",
        date="2026-12-10",
        account_login="r@example.com",
        public_ip=None,
    )
    doc = export_json(db)
    assert doc["accounts"][0]["username"] == "Icy-Recognition7611"
    assert doc["accounts"][0]["handle"] == "r@example.com"
    assert doc["accounts"][0]["password"] is None
    assert doc["accounts"][0]["password_ref"] == "Google SSO via accounts[0]"
    assert doc["accounts"][0]["photo"] == "k.jpg"
    assert doc["accounts"][0]["created_at"] == "2026-12-20T14:35:00Z"
    out = tmp_path / "export.json"
    out.write_text(json.dumps(doc))
    db2 = _db(tmp_path / "p2.db")
    assert migrate_from_json(db2, out) == {"accounts": 1, "installs": 1}
    db.close()
    db2.close()
