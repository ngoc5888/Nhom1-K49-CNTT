"""Migration 002: P2/P3 enhancements (RAG embeddings, AI rubric drafts, email queue, SSO, LTI 1.3, interactive materials & live attendance)."""


def _column_exists(cursor, table_name, column_name):
    cols = [row[1] for row in cursor.execute(f"PRAGMA table_info({table_name})").fetchall()]
    return column_name in cols


def upgrade(cursor):
    # 1. P2 #7: Vector embedding column on RAG document chunks
    if not _column_exists(cursor, "ai_document_chunks", "embedding_json"):
        cursor.execute("ALTER TABLE ai_document_chunks ADD COLUMN embedding_json TEXT DEFAULT NULL;")

    # 2. P2 #8: AI draft rubric proposals (remain in 'draft' until teacher approves)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS ai_rubric_drafts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            rubric_id INTEGER NOT NULL,
            submission_id INTEGER NOT NULL,
            teacher_id INTEGER NOT NULL,
            proposals_json TEXT NOT NULL,
            suggested_total REAL NOT NULL,
            overall_comment TEXT DEFAULT '',
            model_used TEXT DEFAULT 'heuristic-fallback',
            status TEXT NOT NULL DEFAULT 'draft' CHECK(status IN ('draft', 'approved', 'rejected')),
            reviewed_by INTEGER DEFAULT NULL,
            reviewed_at TIMESTAMP DEFAULT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (rubric_id) REFERENCES rubrics (id) ON DELETE CASCADE,
            FOREIGN KEY (submission_id) REFERENCES submissions (id) ON DELETE CASCADE,
            FOREIGN KEY (teacher_id) REFERENCES users (id) ON DELETE CASCADE
        );
    """)

    # 3. P2 #10: ML risk score & advisor outcome accuracy tracking on student_interventions
    if not _column_exists(cursor, "student_interventions", "ml_risk_score"):
        cursor.execute("ALTER TABLE student_interventions ADD COLUMN ml_risk_score REAL DEFAULT NULL;")
    if not _column_exists(cursor, "student_interventions", "outcome_accurate"):
        cursor.execute("ALTER TABLE student_interventions ADD COLUMN outcome_accurate INTEGER DEFAULT NULL;")
    if not _column_exists(cursor, "student_interventions", "advisor_closed_at"):
        cursor.execute("ALTER TABLE student_interventions ADD COLUMN advisor_closed_at TIMESTAMP DEFAULT NULL;")

    # 4. P2 #11: Background task email notification queue
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS email_queue (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            to_email TEXT NOT NULL,
            subject TEXT NOT NULL,
            body_text TEXT NOT NULL,
            category TEXT NOT NULL DEFAULT 'general',
            dedup_key TEXT UNIQUE DEFAULT NULL,
            status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'sent', 'failed')),
            attempts INTEGER NOT NULL DEFAULT 0,
            last_error TEXT DEFAULT '',
            sent_at TIMESTAMP DEFAULT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
    """)

    # 5. P2 #12: Optional school SSO provider linkage on users
    if not _column_exists(cursor, "users", "sso_provider"):
        cursor.execute("ALTER TABLE users ADD COLUMN sso_provider TEXT DEFAULT NULL;")
    if not _column_exists(cursor, "users", "sso_subject"):
        cursor.execute("ALTER TABLE users ADD COLUMN sso_subject TEXT DEFAULT NULL;")

    # 6. P3 #13: LTI 1.3 tool registry & anti-replay nonces
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS lti_tools (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            course_id INTEGER DEFAULT NULL,
            name TEXT NOT NULL,
            client_id TEXT NOT NULL,
            deployment_id TEXT NOT NULL,
            oidc_auth_url TEXT NOT NULL,
            target_link_uri TEXT NOT NULL,
            jwks_url TEXT DEFAULT '',
            created_by INTEGER DEFAULT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (course_id) REFERENCES courses (id) ON DELETE CASCADE
        );
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS lti_nonces (
            nonce TEXT PRIMARY KEY,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
    """)

    # 7. P3 #15: Interactive learning (H5P / Video progress) & Live sessions / auto attendance
    if not _column_exists(cursor, "materials", "content_type"):
        cursor.execute("ALTER TABLE materials ADD COLUMN content_type TEXT DEFAULT 'file';")
    if not _column_exists(cursor, "materials", "h5p_embed_url"):
        cursor.execute("ALTER TABLE materials ADD COLUMN h5p_embed_url TEXT DEFAULT '';")
    if not _column_exists(cursor, "materials", "duration_seconds"):
        cursor.execute("ALTER TABLE materials ADD COLUMN duration_seconds INTEGER DEFAULT 0;")

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS material_progress (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            material_id INTEGER NOT NULL,
            student_id INTEGER NOT NULL,
            progress_pct REAL NOT NULL DEFAULT 0.0,
            video_position_sec INTEGER NOT NULL DEFAULT 0,
            h5p_score REAL DEFAULT NULL,
            h5p_max_score REAL DEFAULT NULL,
            completed INTEGER NOT NULL DEFAULT 0,
            last_accessed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(material_id, student_id),
            FOREIGN KEY (material_id) REFERENCES materials (id) ON DELETE CASCADE,
            FOREIGN KEY (student_id) REFERENCES users (id) ON DELETE CASCADE
        );
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS live_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            course_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            provider TEXT NOT NULL DEFAULT 'jitsi' CHECK(provider IN ('jitsi', 'bigbluebutton')),
            room_name TEXT NOT NULL,
            meeting_url TEXT NOT NULL,
            scheduled_at TEXT NOT NULL,
            duration_minutes INTEGER NOT NULL DEFAULT 90,
            created_by INTEGER NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (course_id) REFERENCES courses (id) ON DELETE CASCADE,
            FOREIGN KEY (created_by) REFERENCES users (id) ON DELETE CASCADE
        );
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS live_attendance (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id INTEGER NOT NULL,
            student_id INTEGER NOT NULL,
            joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            last_ping_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            duration_seconds INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'present' CHECK(status IN ('present', 'late', 'absent')),
            UNIQUE(session_id, student_id),
            FOREIGN KEY (session_id) REFERENCES live_sessions (id) ON DELETE CASCADE,
            FOREIGN KEY (student_id) REFERENCES users (id) ON DELETE CASCADE
        );
    """)


def downgrade(cursor):
    cursor.execute("DROP TABLE IF EXISTS live_attendance;")
    cursor.execute("DROP TABLE IF EXISTS live_sessions;")
    cursor.execute("DROP TABLE IF EXISTS material_progress;")
    cursor.execute("DROP TABLE IF EXISTS lti_nonces;")
    cursor.execute("DROP TABLE IF EXISTS lti_tools;")
    cursor.execute("DROP TABLE IF EXISTS email_queue;")
    cursor.execute("DROP TABLE IF EXISTS ai_rubric_drafts;")
