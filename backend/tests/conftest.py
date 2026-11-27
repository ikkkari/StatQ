import os
import sys
import pathlib
import sqlite3
import tempfile
import warnings
import pytest
from fastapi.testclient import TestClient

# ---------------------------------------------------------------------------
# 1. Fail-Safe SQLite Online Backup Test Database Initialization
# ---------------------------------------------------------------------------
_SRC_DB_PATH = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app", "statq.db"))

if not os.path.exists(_SRC_DB_PATH):
    raise FileNotFoundError(
        f"Original database not found at {_SRC_DB_PATH}. "
        "Pytest run aborted to prevent unseeded or corrupted test execution."
    )

_test_dir = tempfile.mkdtemp(prefix="statq_test_")
_test_db_path = os.path.join(_test_dir, "test_statq.db")

# Strict read-only URI for source database to prevent WAL/SHM modification or lock contention
_src_uri = pathlib.Path(_SRC_DB_PATH).resolve().as_uri() + "?mode=ro"

_src_conn = None
_dest_conn = None
_backup_exc = None

try:
    _src_conn = sqlite3.connect(_src_uri, uri=True, timeout=30)
    _dest_conn = sqlite3.connect(_test_db_path, timeout=30)
    _src_conn.backup(_dest_conn)
except Exception as exc:
    _backup_exc = exc
finally:
    _close_errors = []
    if _dest_conn is not None:
        try:
            _dest_conn.close()
        except Exception as e:
            _close_errors.append(f"dest_conn: {e}")
    if _src_conn is not None:
        try:
            _src_conn.close()
        except Exception as e:
            _close_errors.append(f"src_conn: {e}")

    if _backup_exc is not None:
        if _close_errors:
            # Preservation requirement: Do not delete files if connections failed to close
            raise RuntimeError(
                f"SQLite backup failed ({_backup_exc}) and connection closure failed: {', '.join(_close_errors)}. "
                f"Partial test database preserved at {_test_db_path}"
            ) from _backup_exc
        else:
            # Clean up partial destination files safely
            _cleanup_errors = []
            try:
                if os.path.exists(_test_db_path):
                    os.remove(_test_db_path)
                if os.path.exists(_test_dir):
                    os.rmdir(_test_dir)
            except Exception as rm_err:
                _cleanup_errors.append(str(rm_err))
            if _cleanup_errors:
                raise RuntimeError(
                    f"SQLite backup failed ({_backup_exc}) and partial file cleanup failed: {', '.join(_cleanup_errors)}. "
                    f"Directory preserved at {_test_dir}"
                ) from _backup_exc
            raise _backup_exc
    else:
        if _close_errors:
            raise RuntimeError(
                f"SQLite backup succeeded but connection closure failed: {', '.join(_close_errors)}. "
                f"Test database preserved at {_test_db_path}"
            )

# Point DATABASE_URL to isolated temporary database before importing backend modules
os.environ["DATABASE_URL"] = f"sqlite:///{_test_db_path.replace(os.sep, '/')}"

# ---------------------------------------------------------------------------
# 2. Imports from backend (now safely bound to isolated test database)
# ---------------------------------------------------------------------------
from backend.app.main import app, seed_initial_data
from backend.app.database import engine, Base, SessionLocal
from backend.app.models.models import User
from backend.app.services.auth_service import create_user, create_session
from backend.app.core.config import settings


# ---------------------------------------------------------------------------
# 3. Cleanup Routine
# ---------------------------------------------------------------------------
def _cleanup_test_resources():
    """
    Safely disposes all active SQLAlchemy engines and removes the temporary database.
    Does NOT import backend.app.database if not already loaded in sys.modules.
    Preserves files without deletion if engine disposal fails.
    """
    import gc

    if "backend.app.database" in sys.modules:
        db_mod = sys.modules["backend.app.database"]
        dispose_func = getattr(db_mod, "dispose_all_engines", None)
        if callable(dispose_func):
            try:
                dispose_func()
            except Exception as e:
                warnings.warn(
                    f"CRITICAL: Failed to dispose engines during test cleanup: {e}. "
                    f"Temporary test database preserved at {_test_db_path} to prevent Windows lock conflicts.",
                    stacklevel=2
                )
                return

    gc.collect()

    # Delete temporary database files safely
    for fname in [_test_db_path, f"{_test_db_path}-wal", f"{_test_db_path}-shm"]:
        if os.path.exists(fname):
            try:
                os.remove(fname)
            except Exception as e:
                warnings.warn(f"Failed to remove test artifact {fname}: {e}", stacklevel=2)

    if os.path.exists(_test_dir):
        try:
            os.rmdir(_test_dir)
        except Exception as e:
            warnings.warn(f"Failed to remove test directory {_test_dir}: {e}", stacklevel=2)


def pytest_sessionfinish(session, exitstatus):
    """Pytest hook triggered after all tests finish."""
    _cleanup_test_resources()


# ---------------------------------------------------------------------------
# 4. Session Fixtures
# ---------------------------------------------------------------------------
@pytest.fixture(scope="session", autouse=True)
def setup_test_environment():
    """
    Validates complete database isolation, verifies Alembic migration head,
    and initializes baseline application state.
    """
    # Strict isolation assertion
    active_db = os.path.normcase(os.path.abspath(str(engine.url.database)))
    orig_db = os.path.normcase(os.path.abspath(_SRC_DB_PATH))
    assert active_db != orig_db, (
        f"CRITICAL SAFETY VIOLATION: Tests are connected to the development database '{_SRC_DB_PATH}'!"
    )
    assert active_db == os.path.normcase(os.path.abspath(_test_db_path)), (
        f"Database engine is not connected to temporary database '{_test_db_path}'."
    )

    # Dynamic Alembic migration head verification
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    alembic_ini_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "alembic.ini"))
    alembic_cfg = Config(alembic_ini_path)
    script_dir = ScriptDirectory.from_config(alembic_cfg)
    heads = script_dir.get_heads()
    assert len(heads) == 1, f"Multiple migration heads detected: {heads}. Expected single linear chain."
    expected_head = heads[0]

    check_conn = sqlite3.connect(_test_db_path)
    try:
        cursor = check_conn.cursor()
        cursor.execute("SELECT version_num FROM alembic_version;")
        row = cursor.fetchone()
        current_version = row[0] if row else None
        assert current_version == expected_head, (
            f"Test database revision '{current_version}' does not match Alembic migration head '{expected_head}'."
        )
    finally:
        check_conn.close()

    # Seed baseline state & in-memory DSA structures
    seed_initial_data()
    yield


@pytest.fixture(scope="session")
def admin_user():
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.username == "test_admin").first()
        if not user:
            user = create_user(
                db=db,
                username="test_admin",
                email="admin@test.statq.internal",
                password="AdminPassword123!",
                full_name="Test Administrator",
                role="ADMIN",
                status="APPROVED",
                department="Emergency Department"
            )
        return user
    finally:
        db.close()


@pytest.fixture(scope="session")
def nurse_user():
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.username == "test_nurse").first()
        if not user:
            user = create_user(
                db=db,
                username="test_nurse",
                email="nurse@test.statq.internal",
                password="NursePassword123!",
                full_name="Test Nurse",
                role="NURSE",
                status="APPROVED",
                department="Emergency Department"
            )
        return user
    finally:
        db.close()


@pytest.fixture(scope="session")
def front_desk_user():
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.username == "test_frontdesk").first()
        if not user:
            user = create_user(
                db=db,
                username="test_frontdesk",
                email="frontdesk@test.statq.internal",
                password="FrontDeskPassword123!",
                full_name="Test Front Desk",
                role="FRONT_DESK",
                status="APPROVED",
                department="Emergency Department"
            )
        return user
    finally:
        db.close()


def get_auth_tokens(user_id: str):
    db = SessionLocal()
    try:
        raw_token, csrf_token, _ = create_session(db, user_id=user_id)
        return raw_token, csrf_token
    finally:
        db.close()


@pytest.fixture
def auth_client(admin_user):
    """
    TestClient authenticated as an approved ADMIN with session cookie and CSRF header.
    """
    raw_token, csrf_token = get_auth_tokens(admin_user.id)
    with TestClient(app) as client:
        client.cookies.set(settings.COOKIE_NAME, raw_token)
        client.headers[settings.CSRF_HEADER_NAME] = csrf_token
        yield client


@pytest.fixture
def nurse_client(nurse_user):
    """
    TestClient authenticated as an approved NURSE with session cookie and CSRF header.
    """
    raw_token, csrf_token = get_auth_tokens(nurse_user.id)
    with TestClient(app) as client:
        client.cookies.set(settings.COOKIE_NAME, raw_token)
        client.headers[settings.CSRF_HEADER_NAME] = csrf_token
        yield client


@pytest.fixture
def front_desk_client(front_desk_user):
    """
    TestClient authenticated as an approved FRONT_DESK with session cookie and CSRF header.
    """
    raw_token, csrf_token = get_auth_tokens(front_desk_user.id)
    with TestClient(app) as client:
        client.cookies.set(settings.COOKIE_NAME, raw_token)
        client.headers[settings.CSRF_HEADER_NAME] = csrf_token
        yield client
