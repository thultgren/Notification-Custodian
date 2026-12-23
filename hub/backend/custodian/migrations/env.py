import asyncio

from alembic import context

from custodian.config import Settings
from custodian.db import Base, UtcDateTime, make_engine


def render_item(kind, item, _):
    return "sa.DateTime()" if kind == "type" and isinstance(item, UtcDateTime) else False


def run(connection):
    context.configure(
        connection=connection, target_metadata=Base.metadata, render_as_batch=True, render_item=render_item
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_with_new_engine():
    engine = make_engine(Settings().db_url)
    async with engine.connect() as connection:
        await connection.run_sync(run)
        await connection.commit()
    await engine.dispose()


if (existing := context.config.attributes.get("connection")) is not None:
    run(existing)
else:
    asyncio.run(run_with_new_engine())
