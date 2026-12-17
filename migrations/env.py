from alembic import context
from sqlalchemy import create_engine, pool

from app import benefits, business, documents, operations  # noqa: F401
from app.config import Settings
from app.models import Base

url = Settings().database_url.get_secret_value()
if not url:
    raise RuntimeError("THEATER_DATABASE_URL is required")
if context.is_offline_mode():
    context.configure(url=url, target_metadata=Base.metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    engine = create_engine(url, poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=Base.metadata)
        with context.begin_transaction():
            context.run_migrations()
