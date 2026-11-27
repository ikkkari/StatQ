from logging.config import fileConfig
import os
import sys

# Ensure root directory is in sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from alembic import context
from backend.app.database import (
    engine,
    SQLALCHEMY_DATABASE_URL,
    normalize_database_url,
    create_app_engine,
    dispose_engine
)
from backend.app.models.models import Base

# this is the Alembic Config object, which provides
# access to the values within the .ini file in use.
try:
    config = context.config
except AttributeError:
    config = None

# Interpret the config file for Python logging.
if config is not None and config.config_file_name is not None:
    fileConfig(config.config_file_name)

# Set target metadata for autogenerate
target_metadata = Base.metadata


def get_migration_url(cfg=None) -> str:
    """
    Resolves the migration target database URL with unambiguous precedence:
    1. Explicit CLI argument: alembic -x url=<url>
    2. Explicit programmatic override: config.attributes["override_url"]
    3. Environment variable: DATABASE_URL (production Render / PostgreSQL)
    4. Fallback: Local application database URL (statq.db)
    """
    # 1. Explicit CLI override (-x url=...)
    try:
        x_args = context.get_x_argument(as_dictionary=True)
    except (AttributeError, NameError):
        x_args = {}
    if "url" in x_args and x_args["url"]:
        return normalize_database_url(x_args["url"])

    # 2. Explicit programmatic override (attached via config.attributes["override_url"])
    active_cfg = cfg or config
    if active_cfg and hasattr(active_cfg, "attributes") and active_cfg.attributes.get("override_url"):
        return normalize_database_url(active_cfg.attributes["override_url"])

    # 3. Environment variable (Production PostgreSQL on Render)
    env_url = os.getenv("DATABASE_URL")
    if env_url:
        return normalize_database_url(env_url)

    # 4. Fallback to local development database
    return SQLALCHEMY_DATABASE_URL


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode."""
    url = get_migration_url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode using the project's SQLAlchemy engine or dedicated migration engine."""
    target_url = get_migration_url()

    # Reuse existing application engine if URL matches; otherwise create via factory
    if str(engine.url) == target_url:
        migration_engine = engine
        should_dispose = False
    else:
        migration_engine = create_app_engine(target_url, is_migration=True)
        should_dispose = True

    try:
        with migration_engine.connect() as connection:
            context.configure(
                connection=connection,
                target_metadata=target_metadata,
                render_as_batch=True,
            )
            with context.begin_transaction():
                context.run_migrations()
    finally:
        if should_dispose:
            dispose_engine(migration_engine)


if config is not None:
    if context.is_offline_mode():
        run_migrations_offline()
    else:
        run_migrations_online()
