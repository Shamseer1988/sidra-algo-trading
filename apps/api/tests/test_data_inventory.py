"""The Data Hub's inventory: the committed snapshot is whole and the database part reads."""

from app.db.session import SessionLocal
from app.services import data_inventory


def test_the_snapshot_names_what_and_where():
    value = data_inventory.snapshot()
    assert value["as_of"]
    assert all(row["name"] and row["where"] and row["size"] for row in value["research"] + value["files"])


async def test_the_database_part_reads():
    async with SessionLocal() as session:
        value = await data_inventory.database_summary(session)
    assert value["size"] and isinstance(value["candles"], list) and value["tables"]
