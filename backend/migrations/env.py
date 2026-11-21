from alembic import context
from sqlalchemy import create_engine, pool

from document_index_schema import IndexJob
from document_settings import DatabaseSettings

database_url = DatabaseSettings().database_url

if context.is_offline_mode():
    context.configure(
        url=database_url, target_metadata=IndexJob.metadata, literal_binds=True
    )
    with context.begin_transaction():
        context.run_migrations()
else:
    engine = create_engine(database_url, poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=IndexJob.metadata)
        with context.begin_transaction():
            context.run_migrations()
