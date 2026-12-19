"""Per-database Beanie initialization and the narrow service IO helpers."""

from dataclasses import dataclass
from datetime import date, datetime

from beanie import Document, init_beanie
from pymongo import WriteConcern
from pymongo.results import InsertOneResult

from app.models.documents import make_document_family


@dataclass
class _OdmBinding:
    database: object
    documents: dict[str, type[Document]]


_registry: dict[tuple[int, str], _OdmBinding] = {}


def _key(database) -> tuple[int, str]:
    return id(database.client), database.name


async def initialize_odm(database) -> None:
    """Bind a generated Document family to one database without creating indexes."""
    key = _key(database)
    if key in _registry:
        return
    documents = make_document_family(f"{database.name}_{id(database):x}")
    try:
        await init_beanie(
            database=database,
            document_models=list(documents.values()),
            skip_indexes=True,
        )
        majority = WriteConcern("majority")
        for collection, model in documents.items():
            model.set_collection(
                database[collection].with_options(write_concern=majority)
            )
    except BaseException:
        _registry.pop(key, None)
        raise
    _registry[key] = _OdmBinding(database, documents)


def release_odm(database) -> None:
    """Drop this database's process-local generated class binding."""
    _registry.pop(_key(database), None)


def _documents(database) -> dict[str, type[Document]]:
    binding = _registry.get(_key(database))
    if binding is None:
        raise RuntimeError("Beanie is not initialized for this database")
    return binding.documents


def _export_document(document) -> dict:
    exported = document.model_dump(
        by_alias=True, mode="python", exclude_unset=True, exclude={"revision_id"}
    )

    def preserve_storage_types(value):
        if isinstance(value, datetime):
            return value
        if isinstance(value, date):
            return value.isoformat()
        if isinstance(value, dict):
            return {key: preserve_storage_types(item) for key, item in value.items()}
        if isinstance(value, list):
            return [preserve_storage_types(item) for item in value]
        return value

    return preserve_storage_types(exported)


async def insert_one(database, collection_name: str, data: dict, *, session=None):
    """Validate and insert a document, returning PyMongo's InsertOneResult."""
    model = _documents(database)[collection_name]
    document = model.model_validate(data)
    await document.insert(session=session)
    return InsertOneResult(document.id, acknowledged=True)


async def find_one(database, collection_name: str, filter: dict, *, session=None):
    """Find one typed document and export only fields present in storage."""
    model = _documents(database)[collection_name]
    document = await model.find_one(filter, session=session)
    if document is None:
        return None
    return _export_document(document)


async def find_many(
    database,
    collection_name: str,
    filter: dict,
    *,
    sort=None,
    limit: int,
    session=None,
) -> list[dict]:
    """Return typed query results while keeping absent stored fields absent."""
    if type(limit) is not int or limit < 1:
        raise ValueError("A positive bounded query limit is required")
    query = _documents(database)[collection_name].find(filter, session=session)
    if sort is not None:
        query = query.sort(sort)
    query = query.limit(limit)
    records = await query.to_list()
    return [_export_document(record) for record in records]
