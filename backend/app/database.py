import os
import sqlite3
import threading
from typing import Optional
from sqlalchemy import create_engine, event, Engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import declarative_base, sessionmaker

# Database path & connection URL
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "statq.db")

# Strong-reference engine registry
_engines_lock = threading.Lock()
_active_engines = set()

# Thread-safe WAL initialization tracking
_wal_lock = threading.Lock()
_wal_initialized_paths = set()


def register_engine(eng: Engine) -> Engine:
    """Registers an active SQLAlchemy engine for complete disposal tracking."""
    with _engines_lock:
        _active_engines.add(eng)
    return eng


def dispose_engine(eng: Engine) -> None:
    """Disposes an engine and removes it from the registry only upon success."""
    with _engines_lock:
        try:
            eng.dispose()
        except Exception as e:
            raise RuntimeError(f"Failed to dispose engine {eng}: {e}") from e
        _active_engines.discard(eng)


def dispose_all_engines() -> None:
    """Disposes all active registered engines and reports errors without silent failures."""
    errors = []
    with _engines_lock:
        for eng in list(_active_engines):
            try:
                eng.dispose()
                _active_engines.discard(eng)
            except Exception as e:
                errors.append(f"Engine {eng}: {e}")
    if errors:
        raise RuntimeError("Failed to dispose one or more engines:\n" + "\n".join(errors))


def normalize_database_url(url: Optional[str]) -> Optional[str]:
    """
    Normalizes database connection URLs for SQLAlchemy 2.0:
    - postgres://... -> postgresql+psycopg2://...
    - postgresql://... -> postgresql+psycopg2://... (binds installed psycopg2-binary driver)
    - Already-qualified PostgreSQL URLs (e.g. postgresql+psycopg2://, postgresql+asyncpg://) remain unchanged
    - SQLite URLs and None remain unchanged
    """
    if not url:
        return url
    trimmed = url.strip()
    if trimmed.startswith("postgres://"):
        return "postgresql+psycopg2://" + trimmed[len("postgres://"):]
    elif trimmed.startswith("postgresql://") and not trimmed.startswith("postgresql+"):
        return "postgresql+psycopg2://" + trimmed[len("postgresql://"):]
    return trimmed


def is_sqlite_in_memory(url_obj) -> bool:
    """Detects in-memory SQLite URLs according to SQLAlchemy and SQLite specifications."""
    if url_obj.get_backend_name() != "sqlite":
        return False
    db = url_obj.database
    if db is None or db == "" or db == ":memory:":
        return True
    if url_obj.query.get("mode") == "memory":
        return True
    return False


def get_sqlite_file_path(url_obj) -> Optional[str]:
    """Extracts normalized absolute file path from a SQLite URL using SQLAlchemy URL parsing."""
    if url_obj.get_backend_name() != "sqlite" or is_sqlite_in_memory(url_obj):
        return None
    raw_path = url_obj.database
    if not raw_path:
        return None
    return os.path.abspath(raw_path)


def init_sqlite_wal(file_path: str) -> None:
    """
    Synchronized one-time SQLite WAL initialization.
    Checks existing journal_mode first to prevent redundant lock contention.
    """
    if not file_path:
        return
    norm_path = os.path.normcase(os.path.abspath(file_path))
    with _wal_lock:
        if norm_path in _wal_initialized_paths:
            return
        try:
            conn = sqlite3.connect(norm_path, timeout=30)
            try:
                cursor = conn.cursor()
                cursor.execute("PRAGMA journal_mode;")
                row = cursor.fetchone()
                current_mode = row[0].lower() if row else ""
                if current_mode != "wal":
                    cursor.execute("PRAGMA journal_mode=WAL;")
                    new_row = cursor.fetchone()
                    new_mode = new_row[0].lower() if new_row else ""
                    if new_mode != "wal":
                        raise RuntimeError(
                            f"SQLite WAL initialization failed on '{norm_path}'. "
                            f"Expected 'wal', database returned '{new_mode}'."
                        )
            finally:
                conn.close()
            _wal_initialized_paths.add(norm_path)
        except Exception as e:
            raise RuntimeError(
                f"Failed to initialize SQLite WAL mode on '{norm_path}': {e}"
            ) from e


def create_app_engine(url: Optional[str] = None, is_migration: bool = False) -> Engine:
    """
    Creates a configured SQLAlchemy engine with dialect-specific settings:
    - SQLite: check_same_thread=False, busy_timeout=30000, synchronous=NORMAL, foreign_keys=ON
    - PostgreSQL: pool_pre_ping=True, pool_size=10, max_overflow=20
    """
    raw = url or SQLALCHEMY_DATABASE_URL
    normalized = normalize_database_url(raw)
    url_obj = make_url(normalized)

    if url_obj.get_backend_name() == "sqlite":
        # 1. Initialize persistent WAL header once on file if not in-memory
        file_path = get_sqlite_file_path(url_obj)
        if file_path:
            init_sqlite_wal(file_path)

        # 2. Instantiate engine with non-blocking threading and 30s busy timeout
        eng = create_engine(
            normalized,
            connect_args={"check_same_thread": False, "timeout": 30}
        )

        # 3. Non-locking connection pragmas applied per checked-out connection
        @event.listens_for(eng, "connect")
        def set_sqlite_pragma(dbapi_connection, connection_record):
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute("PRAGMA foreign_keys=ON;")
                cursor.execute("PRAGMA busy_timeout=30000;")
                cursor.execute("PRAGMA synchronous=NORMAL;")
            finally:
                cursor.close()

        return register_engine(eng)
    else:
        # PostgreSQL / Production
        eng = create_engine(
            normalized,
            pool_pre_ping=True,
            pool_size=10,
            max_overflow=20
        )
        return register_engine(eng)


raw_db_url = os.getenv("DATABASE_URL")
if raw_db_url:
    SQLALCHEMY_DATABASE_URL = normalize_database_url(raw_db_url)
else:
    SQLALCHEMY_DATABASE_URL = f"sqlite:///{DB_PATH}"

engine = create_app_engine()
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
