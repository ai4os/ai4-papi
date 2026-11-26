"""Resolve OAI identifiers to PAPI catalogs without additional caches."""

from oaipmh import error


class CatalogUnavailable(Exception):
    """A catalog operation could not be completed temporarily."""


def resolve_identifier(identifier):
    parts = identifier.split(":", 3)
    if (
        len(parts) != 4
        or parts[:2] != ["oai", "ai4eosc.eu"]
        or parts[2] not in {"module", "tool"}
        or not parts[3]
        or any(c in parts[3] for c in ":/")
    ):
        raise error.IdDoesNotExistError(identifier)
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
