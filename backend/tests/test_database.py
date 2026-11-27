import pytest
import datetime
import os
import pathlib
import sqlite3
import tempfile
from unittest.mock import patch, MagicMock
from sqlalchemy import create_engine
from backend.app.database import normalize_database_url, SQLALCHEMY_DATABASE_URL, engine, SessionLocal
from backend.app.models.models import User, Notification, ActivityLog, Patient, TreatmentRoom
from backend.app.services.auth_service import create_user


def test_postgresql_url_normalization_postgres_scheme():
    """Verify legacy Heroku/Render 'postgres://' scheme converts to 'postgresql+psycopg2://'."""
    raw = "postgres://er_user:SecretPass123@db.render.internal:5432/statq_production"
    normalized = normalize_database_url(raw)
    assert normalized == "postgresql+psycopg2://er_user:SecretPass123@db.render.internal:5432/statq_production"


def test_postgresql_url_normalization_postgresql_scheme():
    """Verify standard 'postgresql://' converts to 'postgresql+psycopg2://' to bind psycopg2-binary in SQLAlchemy 2.0."""
    raw = "postgresql://er_user:SecretPass123@db.render.internal:5432/statq_production"
    normalized = normalize_database_url(raw)
    assert normalized == "postgresql+psycopg2://er_user:SecretPass123@db.render.internal:5432/statq_production"


def test_already_qualified_postgresql_urls_unchanged():
    """Verify that already-qualified driver URLs are preserved without duplicate prefixes."""
    qualified_psycopg2 = "postgresql+psycopg2://er_user:SecretPass123@db.render.internal:5432/statq_production"
    assert normalize_database_url(qualified_psycopg2) == qualified_psycopg2

    qualified_asyncpg = "postgresql+asyncpg://er_user:SecretPass123@db.render.internal:5432/statq_production"
    assert normalize_database_url(qualified_asyncpg) == qualified_asyncpg


def test_sqlite_urls_and_none_unchanged():
    """Verify SQLite connection URLs and None/empty values are unchanged."""
    sqlite_url = "sqlite:///backend/app/statq.db"
    assert normalize_database_url(sqlite_url) == sqlite_url
    assert normalize_database_url(None) is None
    assert normalize_database_url("") == ""


def test_sqlalchemy_selects_psycopg2_driver():
    """
    Verify SQLAlchemy 2.0 constructs a PostgreSQL engine using the installed psycopg2 driver
    from the normalized URL without connecting or requiring a live PostgreSQL instance.
    """
    raw_postgres_url = "postgres://er_user:SecretPass123@localhost:5432/statq_db"
    normalized_url = normalize_database_url(raw_postgres_url)

    # Engine creation tests driver import and dialect resolution without network I/O
    test_engine = create_engine(normalized_url)
    assert test_engine.dialect.name == "postgresql"
    assert test_engine.dialect.driver == "psycopg2"
    test_engine.dispose()


def test_sqlite_configuration_and_engine():
    """Verify that default local environment resolves to SQLite with valid engine configuration."""
    assert SQLALCHEMY_DATABASE_URL.startswith("sqlite:///")
    assert engine.dialect.name == "sqlite"


def test_notification_model_and_cascade_lifecycle():
    """Verify Notification persistence, fields, and cascade deletion when user is deleted."""
    db = SessionLocal()
    try:
        # Create dedicated test user
        user = create_user(
            db=db,
            username="notif_test_user",
            email="notif_test@test.statq.internal",
            password="TestPassword123!",
            full_name="Notification Test User",
            role="NURSE",
            status="APPROVED"
        )

        # Create notifications with simulated and operational indicators
        notif1 = Notification(
            user_id=user.id,
            title="Operational Alert",
            message="Critical Trauma Bay 1 assigned",
            notification_type="CRITICAL",
            category="ROOMS",
            room_id="TR-101",
            link="/rooms",
            is_read=False,
            is_simulated=False
        )
        notif2 = Notification(
            user_id=user.id,
            title="Simulated Triage Alert",
            message="Simulated priority aging escalated 2 patients",
            notification_type="WARNING",
            category="QUEUE",
            link="/queue",
            is_read=False,
            is_simulated=True
        )
        db.add_all([notif1, notif2])
        db.commit()

        # Query user notifications
        user_notifs = db.query(Notification).filter(Notification.user_id == user.id).all()
        assert len(user_notifs) == 2
        assert any(n.is_simulated is True for n in user_notifs)
        assert any(n.is_simulated is False for n in user_notifs)

        # Mark one as read
        notif1.is_read = True
        notif1.read_at = datetime.datetime.now()
        db.commit()

        unread = db.query(Notification).filter(
            Notification.user_id == user.id,
            Notification.is_read == False
        ).count()
        assert unread == 1

        # Delete user and verify cascade deletion of notifications
        db.delete(user)
        db.commit()

        remaining_notifs = db.query(Notification).filter(Notification.user_id == user.id).all()
        assert len(remaining_notifs) == 0
    finally:
        db.close()


def test_activity_log_category_and_retention_on_user_delete():
    """Verify ActivityLog category field, mapping, and that deleting a user sets user_id to NULL while retaining snapshot."""
    db = SessionLocal()
    try:
        # Create dedicated test user
        user = create_user(
            db=db,
            username="audit_retention_user",
            email="audit_retention@test.statq.internal",
            password="TestPassword123!",
            full_name="Audit Staff Member",
            role="ADMIN",
            status="APPROVED"
        )
        user_id = user.id
        snapshot_name = user.full_name

        # Create activity logs across categories
        log_queue = ActivityLog(
            event_type="QUEUE_PUSH",
            category="QUEUE",
            description="Patient PT-TEST-01 registered",
            patient_id="PT-TEST-01",
            user_id=user_id,
            user_name=snapshot_name
        )
        log_security = ActivityLog(
            event_type="USER_APPROVED",
            category="ADMIN",
            description=f"Staff account {user_id} approved",
            user_id=user_id,
            user_name=snapshot_name
        )
        log_other = ActivityLog(
            event_type="CUSTOM_EXPERIMENT",
            category="OTHER",
            description="Custom unclassified event",
            user_id=user_id,
            user_name=snapshot_name
        )
        db.add_all([log_queue, log_security, log_other])
        db.commit()

        # Delete user
        db.delete(user)
        db.commit()

        # Verify activity logs still exist, user_id is NULL (via SET NULL), but user_name is intact
        for log in [log_queue, log_security, log_other]:
            db.refresh(log)
            assert log.user_id is None
            assert log.user_name == snapshot_name
            assert log.category in ["QUEUE", "ADMIN", "OTHER"]

        # Cleanup test logs
        db.delete(log_queue)
        db.delete(log_security)
        db.delete(log_other)
        db.commit()
    finally:
        db.close()


def test_historical_activity_logs_and_baseline_preservation():
    """Verify all 2,883 historical ActivityLog records are intact with valid categories, and 111 patients and 6 rooms exist."""
    db = SessionLocal()
    try:
        # Check ActivityLog count
        total_logs = db.query(ActivityLog).count()
        assert total_logs >= 2883

        # Check category distribution
        queue_count = db.query(ActivityLog).filter(ActivityLog.category == "QUEUE").count()
        clinical_count = db.query(ActivityLog).filter(ActivityLog.category == "CLINICAL").count()
        rooms_count = db.query(ActivityLog).filter(ActivityLog.category == "ROOMS").count()

        assert queue_count >= 2495
        assert clinical_count >= 160
        assert rooms_count >= 228

        # Ensure no activity log has null category
        null_category_count = db.query(ActivityLog).filter(ActivityLog.category == None).count()
        assert null_category_count == 0

        # Baseline patients (arrival_order 1001 to 1111)
        baseline_patients = db.query(Patient).filter(
            Patient.arrival_order.between(1001, 1111)
        ).count()
        assert baseline_patients == 111

        # Treatment rooms
        rooms = db.query(TreatmentRoom).count()
        assert rooms == 6
    finally:
        db.close()


def test_isolated_test_database_guarantee():
    """
    Verify that tests execute against an isolated temporary database copy
    and that the original development database statq.db is untouched.
    """
    orig_db_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app", "statq.db"))
    active_db = str(engine.url.database)

    assert os.path.normcase(os.path.abspath(active_db)) != os.path.normcase(orig_db_path)
    assert "statq_test_" in active_db or "test_statq.db" in active_db

    # Insert a dummy record in test database
    db = SessionLocal()
    try:
        marker_user = create_user(
            db=db,
            username="isolation_check_user",
            email="isolation@test.statq.internal",
            password="IsolationPass123!",
            full_name="Isolation Check",
            role="ADMIN",
            status="APPROVED"
        )
        assert marker_user.id is not None

        # Verify marker user exists in active test session
        queried = db.query(User).filter(User.username == "isolation_check_user").first()
        assert queried is not None

        # Direct read from original statq.db via read-only connection
        src_uri = pathlib.Path(orig_db_path).resolve().as_uri() + "?mode=ro"
        orig_conn = sqlite3.connect(src_uri, uri=True)
        try:
            cur = orig_conn.cursor()
            cur.execute("SELECT id FROM users WHERE username = 'isolation_check_user';")
            assert cur.fetchone() is None, "Isolation violation: test record leaked into original statq.db!"
        finally:
            orig_conn.close()
    finally:
        db.close()


def test_alembic_url_resolution_precedence():
    """
    Verify strict precedence order in get_migration_url:
    1. CLI argument (-x url=...)
    2. Programmatic override (config.attributes['override_url'])
    3. Environment variable (DATABASE_URL)
    4. Local application database URL fallback
    """
    from backend.alembic.env import get_migration_url

    cli_url = "sqlite:///cli_test.db"
    override_url = "sqlite:///override_test.db"
    env_url = "sqlite:///env_test.db"

    # Precedence 1: CLI override wins over everything
    with patch("backend.alembic.env.context.get_x_argument", return_value={"url": cli_url}):
        mock_cfg = MagicMock()
        mock_cfg.attributes = {"override_url": override_url}
        with patch.dict(os.environ, {"DATABASE_URL": env_url}):
            assert get_migration_url(cfg=mock_cfg) == cli_url

    # Precedence 2: Programmatic override wins over env var and fallback
    with patch("backend.alembic.env.context.get_x_argument", return_value={}):
        mock_cfg = MagicMock()
        mock_cfg.attributes = {"override_url": override_url}
        with patch.dict(os.environ, {"DATABASE_URL": env_url}):
            assert get_migration_url(cfg=mock_cfg) == override_url

    # Precedence 3: Environment variable wins over fallback
    with patch("backend.alembic.env.context.get_x_argument", return_value={}):
        mock_cfg = MagicMock()
        mock_cfg.attributes = {}
        with patch.dict(os.environ, {"DATABASE_URL": env_url}):
            assert get_migration_url(cfg=mock_cfg) == env_url

    # Precedence 4: Fallback to SQLALCHEMY_DATABASE_URL
    with patch("backend.alembic.env.context.get_x_argument", return_value={}):
        mock_cfg = MagicMock()
        mock_cfg.attributes = {}
        with patch.dict(os.environ, {}, clear=True):
            res = get_migration_url(cfg=mock_cfg)
            assert res.startswith("sqlite:///")


def test_sqlite_engine_configuration_consistency():
    """
    Verify that create_app_engine applies WAL mode, non-locking connection pragmas,
    tracks engines in _active_engines, and disposes cleanly.
    """
    from backend.app.database import create_app_engine, dispose_engine, _active_engines

    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp_file:
        tmp_db_path = tmp_file.name

    try:
        norm_tmp_path = tmp_db_path.replace(os.sep, "/")
        tmp_url = f"sqlite:///{norm_tmp_path}"

        test_eng = create_app_engine(tmp_url)
        assert test_eng in _active_engines

        # Connect and check PRAGMA settings applied by event listener
        with test_eng.connect() as conn:
            fk_res = conn.exec_driver_sql("PRAGMA foreign_keys;").scalar()
            timeout_res = conn.exec_driver_sql("PRAGMA busy_timeout;").scalar()
            sync_res = conn.exec_driver_sql("PRAGMA synchronous;").scalar()

            assert fk_res == 1, "foreign_keys pragma must be ON (1)"
            assert timeout_res == 30000, "busy_timeout pragma must be 30000 ms"
            assert sync_res == 1, "synchronous pragma must be NORMAL (1)"

        # Check WAL journal mode was set
        check_conn = sqlite3.connect(tmp_db_path)
        try:
            cur = check_conn.cursor()
            cur.execute("PRAGMA journal_mode;")
            journal_mode = cur.fetchone()[0].lower()
            assert journal_mode == "wal", f"Expected 'wal', got '{journal_mode}'"
        finally:
            check_conn.close()

        # Dispose and verify removed from active engines
        dispose_engine(test_eng)
        assert test_eng not in _active_engines
    finally:
        for suffix in ["", "-wal", "-shm"]:
            f = tmp_db_path + suffix
            if os.path.exists(f):
                try:
                    os.remove(f)
                except OSError:
                    pass
