"""Migration 001: Security, integrity, exam timing, grade audit, and late-submission schema."""


def _column_exists(cursor, table_name, column_name):
    cols = [row[1] for row in cursor.execute(f"PRAGMA table_info({table_name})").fetchall()]
    return column_name in cols


def upgrade(cursor):
    # 1. One-time expiring password reset tokens (stored hashed)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS password_reset_tokens (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            token_hash TEXT UNIQUE NOT NULL,
            expires_at TEXT NOT NULL,
            used_at TEXT DEFAULT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
        );
    """)

    # 2. Optional TOTP 2FA secrets (per-user, particularly for Admin)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS user_2fa (
            user_id INTEGER PRIMARY KEY,
            secret TEXT NOT NULL,
            is_enabled INTEGER DEFAULT 0,
            enabled_at TIMESTAMP DEFAULT NULL,
            FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
        );
    """)

    # 3. Grade modification audit log (tracks old & new grades, teacher, timestamp)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS grade_audit (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            grade_id INTEGER DEFAULT NULL,
            course_id INTEGER NOT NULL,
            student_id INTEGER NOT NULL,
            teacher_id INTEGER NOT NULL,
            action TEXT NOT NULL DEFAULT 'UPDATE',
            old_values_json TEXT DEFAULT '{}',
            new_values_json TEXT DEFAULT '{}',
            old_total REAL DEFAULT NULL,
            new_total REAL DEFAULT NULL,
            note TEXT DEFAULT '',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (course_id) REFERENCES courses (id) ON DELETE CASCADE,
            FOREIGN KEY (student_id) REFERENCES users (id) ON DELETE CASCADE,
            FOREIGN KEY (teacher_id) REFERENCES users (id) ON DELETE CASCADE
        );
    """)

    # 4. Server-side exam attempt tracking (start/expiry timestamp + shuffled order per student)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS exam_attempts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            exam_id INTEGER NOT NULL,
            student_id INTEGER NOT NULL,
            started_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            question_order_json TEXT DEFAULT '[]',
            option_order_json TEXT DEFAULT '{}',
            status TEXT NOT NULL DEFAULT 'IN_PROGRESS' CHECK(status IN ('IN_PROGRESS', 'SUBMITTED', 'EXPIRED')),
            submitted_at TEXT DEFAULT NULL,
            UNIQUE(exam_id, student_id),
            FOREIGN KEY (exam_id) REFERENCES exams (id) ON DELETE CASCADE,
            FOREIGN KEY (student_id) REFERENCES users (id) ON DELETE CASCADE
        );
    """)

    # 5. Late submission support columns (non-destructive ALTER TABLE)
    if not _column_exists(cursor, "assignments", "allow_late"):
        cursor.execute("ALTER TABLE assignments ADD COLUMN allow_late INTEGER DEFAULT 0;")

    if not _column_exists(cursor, "submissions", "is_late"):
        cursor.execute("ALTER TABLE submissions ADD COLUMN is_late INTEGER DEFAULT 0;")

    # 6. Prevent duplicate exam_results per student/exam
    dupes = cursor.execute("""
        SELECT exam_id, student_id FROM exam_results
        GROUP BY exam_id, student_id HAVING COUNT(*) > 1
    """).fetchall()
    if not dupes:
        cursor.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS idx_exam_results_unique
            ON exam_results(exam_id, student_id);
        """)


def downgrade(cursor):
    cursor.execute("DROP INDEX IF EXISTS idx_exam_results_unique;")
    cursor.execute("DROP TABLE IF EXISTS exam_attempts;")
    cursor.execute("DROP TABLE IF EXISTS grade_audit;")
    cursor.execute("DROP TABLE IF EXISTS user_2fa;")
    cursor.execute("DROP TABLE IF EXISTS password_reset_tokens;")
