import sqlite3
from migrations import m001_security_and_integrity, m002_p2_p3_enhancements


MIGRATIONS = [
    ("001", "security_and_integrity", m001_security_and_integrity),
    ("002", "p2_p3_enhancements", m002_p2_p3_enhancements),
]


def _ensure_migrations_table(cursor):
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
    """)


def apply_migrations(db_path):
    """Apply all pending numbered SQLite migrations safely with transaction rollback on error."""
    conn = sqlite3.connect(db_path)
    try:
        cursor = conn.cursor()
        cursor.execute("PRAGMA foreign_keys = ON;")
        _ensure_migrations_table(cursor)
        applied = {
            row[0]
            for row in cursor.execute("SELECT version FROM schema_migrations").fetchall()
        }
        for version, name, module in MIGRATIONS:
            if version not in applied:
                module.upgrade(cursor)
                cursor.execute(
                    "INSERT INTO schema_migrations (version, name) VALUES (?, ?)",
                    (version, name),
                )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def rollback_migration(db_path, version):
    """Roll back a specific numbered migration by version identifier."""
    target = next((m for m in MIGRATIONS if m[0] == version), None)
    if not target:
        raise ValueError(f"Unknown migration version: {version}")
    _, _, module = target
    conn = sqlite3.connect(db_path)
    try:
        cursor = conn.cursor()
        _ensure_migrations_table(cursor)
        applied = cursor.execute(
            "SELECT version FROM schema_migrations WHERE version = ?", (version,)
        ).fetchone()
        if applied:
            module.downgrade(cursor)
            cursor.execute("DELETE FROM schema_migrations WHERE version = ?", (version,))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
