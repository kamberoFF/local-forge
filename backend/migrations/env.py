from alembic import context
from sqlalchemy import create_engine, pool

from document_index_schema import IndexJob, Vector
from document_settings import DatabaseSettings


def _compare_vector_dimensions(
    migration_context, inspected_column, metadata_column, inspected_type, metadata_type
) -> bool | None:
    if isinstance(inspected_type, Vector) and isinstance(metadata_type, Vector):
        return inspected_type.dimensions != metadata_type.dimensions
    return None


database_url = DatabaseSettings().database_url

if context.is_offline_mode():
    context.configure(
        url=database_url, target_metadata=IndexJob.metadata, literal_binds=True
    )
    with context.begin_transaction():
        context.run_migrations()
else:
    engine = create_engine(database_url, poolclass=pool.NullPool)
    engine.dialect.ischema_names = {**engine.dialect.ischema_names, "vector": Vector}
    with engine.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=IndexJob.metadata,
            compare_type=_compare_vector_dimensions,
        )
        with context.begin_transaction():
            context.run_migrations()
