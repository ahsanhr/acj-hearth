"""Compatibility import for callers of the former index setup routine."""

from app.core.migrations import apply_migrations, verify_database_schema


async def setup_database(database=None):
    """Apply pending versioned database migrations."""
    return await apply_migrations(database)


__all__ = ["setup_database", "verify_database_schema"]
