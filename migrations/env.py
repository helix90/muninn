"""
Alembic migration environment for Muninn
"""

from logging.config import fileConfig
from sqlalchemy import engine_from_config
from sqlalchemy import pool
from alembic import context
from flask import current_app

# Import your models here to ensure they are registered with SQLAlchemy
from app.models import User, Job, JobRun, JobChain

# this is the Alembic Config object, which provides
# access to the values within the .ini file in use.
config = context.config

# Interpret the config file for Python logging.
# This line sets up loggers basically.
if config.config_file_name is not None:
    try:
        fileConfig(config.config_file_name)
    except Exception:
        # If logging config fails, set up basic logging
        import logging
        logging.basicConfig(level=logging.INFO)

# add your model's MetaData object here
# for 'autogenerate' support
target_metadata = current_app.extensions['migrate'].db.metadata

# other values from the config, defined by the needs of env.py,
# can be acquired:
# my_important_option = config.get_main_option("my_important_option")
# ... etc.


# Tables that live in the database but are deliberately not modelled:
#  - apscheduler_jobs: owned and managed by APScheduler's SQLAlchemyJobStore
#  - job_dependencies, job_logs: legacy tables from migration 001, unused
# Without this filter, `flask db revision --autogenerate` would emit DROP TABLE
# for each of them.
UNMANAGED_TABLES = {'apscheduler_jobs', 'job_dependencies', 'job_logs'}


def include_object(obj, name, type_, reflected, compare_to):
    """Keep autogenerate away from tables the models don't own."""
    table = obj if type_ == 'table' else getattr(obj, 'table', None)
    return getattr(table, 'name', name) not in UNMANAGED_TABLES


def get_url():
    """Get database URL from Flask app config."""
    return current_app.config.get("SQLALCHEMY_DATABASE_URI")


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode.

    This configures the context with just a URL
    and not an Engine, though an Engine is acceptable
    here as well.  By skipping the Engine creation
    we don't even need a DBAPI to be available.

    Calls to context.execute() here emit the given string to the
    script output.

    """
    url = get_url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        include_object=include_object,
        compare_type=True,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode.

    In this scenario we need to create an Engine
    and associate a connection with the context.

    """
    # Override the alembic.ini sqlalchemy.url with Flask app config
    configuration = config.get_section(config.config_ini_section)
    configuration["sqlalchemy.url"] = get_url()
    
    connectable = engine_from_config(
        configuration,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            include_object=include_object,
            compare_type=True,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online() 