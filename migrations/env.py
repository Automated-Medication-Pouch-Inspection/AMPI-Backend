from alembic import context

from app.core.config import Settings
from app.db.connection import create_db_engine, postgres_url
from app.db.models import Base

settings = Settings()
database_url = settings.database_migration_url or settings.database_url
if database_url is None:
    raise SystemExit("Set MEDILUX_DATABASE_URL or MEDILUX_DATABASE_MIGRATION_URL")

if context.is_offline_mode():
    context.configure(
        url=postgres_url(database_url), target_metadata=Base.metadata, literal_binds=True
    )
    with context.begin_transaction():
        context.run_migrations()
else:
    engine = create_db_engine(database_url)
    try:
        with engine.connect() as connection:
            context.configure(connection=connection, target_metadata=Base.metadata)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()
