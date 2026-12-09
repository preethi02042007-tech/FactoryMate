"""Tests for Task 2 buyer enquiry schema migration (and later Commit 3/4 modules)."""

import hashlib
import shutil
import sqlite3
import pytest

import database


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def test_buyer_enquiries_migration_on_copy_with_verified_pre_backup(tmp_path, monkeypatch):
    """Verify backup creation/validity BEFORE migration, identical row counts, idempotency, and untouched prod DB."""

    real_db = database.BASE_DIR / "assistant.db"
    assert real_db.exists(), "Expected production assistant.db for copy-based migration verification."

    real_hash_before = _sha256(real_db)
    real_size_before = real_db.stat().st_size

    copy_db = tmp_path / "assistant_copy_for_enquiry_migration.db"
    shutil.copy2(real_db, copy_db)

    with sqlite3.connect(copy_db) as conn:
        pre_tables = sorted(
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        )
        assert "buyer_enquiries" not in pre_tables
        pre_counts = {
            tbl: conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
            for tbl in pre_tables
        }

    # Spy on _backup_if_migration_needed / backup_database_file to prove backup existed BEFORE DDL ran
    events = []
    orig_backup_fn = database.backup_database_file

    def tracked_backup(db_path=None, label="before_migration"):
        bpath = orig_backup_fn(db_path=db_path, label=label)
        with sqlite3.connect(f"file:{bpath}?mode=ro", uri=True) as bconn:
            qc = bconn.execute("PRAGMA quick_check").fetchone()[0]
            b_tables = {
                r[0]
                for r in bconn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
            }
        events.append({
            "backup_path": bpath,
            "exists_before_ddl": bpath.exists(),
            "quick_check": qc,
            "had_buyer_enquiries": "buyer_enquiries" in b_tables,
        })
        return bpath

    monkeypatch.setattr(database, "backup_database_file", tracked_backup)
    monkeypatch.setattr(database, "DB_PATH", copy_db)

    # First migration pass on the COPY
    database.initialize_database()

    assert len(events) == 1
    assert events[0]["exists_before_ddl"] is True
    assert events[0]["quick_check"] == "ok"
    assert events[0]["had_buyer_enquiries"] is False
    backup_file = events[0]["backup_path"]

    # Check schema, columns, status constraint, and unchanged existing counts
    expected_cols = {
        "id",
        "owner_telegram_id",
        "raw_text",
        "extracted_json",
        "missing_fields_json",
        "questions_json",
        "status",
        "created_at",
        "updated_at",
        "decided_at",
    }

    with sqlite3.connect(copy_db) as conn:
        post_tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
        assert "buyer_enquiries" in post_tables
        actual_cols = {
            row[1]
            for row in conn.execute("PRAGMA table_info(buyer_enquiries)").fetchall()
        }
        assert expected_cols.issubset(actual_cols)

        post_counts = {
            tbl: conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
            for tbl in pre_tables
        }
        assert post_counts == pre_counts

        # Confirm CHECK constraint rejects invalid statuses while allowing DRAFT/APPROVED/CANCELLED
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO buyer_enquiries (
                    owner_telegram_id, raw_text, extracted_json, missing_fields_json, questions_json, status
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (999001, "test", "{}", "[]", "[]", "SENT"),
            )

    # Second migration pass: idempotent (no errors, no duplicate backup, unchanged counts)
    database.initialize_database()
    assert len(events) == 1
    with sqlite3.connect(copy_db) as conn:
        for tbl, cnt in pre_counts.items():
            assert conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0] == cnt

    # Backup remains valid and readable after migrations
    with sqlite3.connect(f"file:{backup_file}?mode=ro", uri=True) as bconn:
        assert bconn.execute("PRAGMA quick_check").fetchone()[0] == "ok"

    # Real production assistant.db MUST be byte-for-byte untouched
    assert real_db.stat().st_size == real_size_before
    assert _sha256(real_db) == real_hash_before


def test_buyer_enquiries_allowed_statuses_fresh_db(tmp_path, monkeypatch):
    """Ensure buyer_enquiries table on a fresh DB accepts DRAFT, APPROVED, and CANCELLED."""

    fresh_db = tmp_path / "fresh_enquiry.db"
    monkeypatch.setattr(database, "DB_PATH", fresh_db)
    database.initialize_database()

    with sqlite3.connect(fresh_db) as conn:
        for idx, status in enumerate(("DRAFT", "APPROVED", "CANCELLED"), start=1):
            conn.execute(
                """
                INSERT INTO buyer_enquiries (
                    owner_telegram_id, raw_text, extracted_json, missing_fields_json, questions_json, status
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (999001, f"raw {idx}", "{}", "[]", "[]", status),
            )
        conn.commit()
        count = conn.execute("SELECT COUNT(*) FROM buyer_enquiries").fetchone()[0]
        assert count == 3
