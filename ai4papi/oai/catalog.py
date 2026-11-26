"""Resolve OAI identifiers to PAPI catalogs without additional caches."""

from oaipmh import error


class CatalogUnavailable(Exception):
    """A catalog operation could not be completed temporarily."""


def validate_item_name(name):
    """Apply the same catalog name rules to requests and generated headers."""
    if (
        not isinstance(name, str)
        or not name
        or any(c.isspace() or c in ":/" for c in name)
    ):
        raise ValueError("Invalid catalog item name")


def resolve_identifier(identifier):
    parts = identifier.split(":", 3)
    if (
        len(parts) != 4
        or parts[:2] != ["oai", "ai4eosc.eu"]
        or parts[2] not in {"module", "tool"}
    ):
        raise error.IdDoesNotExistError(identifier)
    try:
        validate_item_name(parts[3])
    except ValueError as exc:
        raise error.IdDoesNotExistError(identifier) from exc
    from ai4papi.routers.v1.catalog.modules import Modules
    from ai4papi.routers.v1.catalog.tools import Tools

    return parts[2], {"module": Modules, "tool": Tools}[parts[2]], parts[3]


def require_existing_identifier(identifier):
    _, catalog, name = resolve_identifier(identifier)
    try:
        items = catalog.get_items()
        exists = name in items
    except Exception as exc:
        raise CatalogUnavailable("Catalog items could not be retrieved") from exc
    if not exists:
        raise error.IdDoesNotExistError(identifier)
