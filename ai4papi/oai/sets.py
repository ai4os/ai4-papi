"""Common OAI sets and the identifier-type association they use.

Every module belongs to `modules` and every tool to `tools`; the
association is shared by ListSets discovery and GetRecord headers. The
static demonstration listings still advertise `default` until
ListIdentifiers and ListRecords are migrated to the real catalogs.
"""

# identifier type: (setSpec, setName)
COMMON_SETS = {"module": ("modules", "AI modules"), "tool": ("tools", "Tools")}


def set_specs_for(kind):
    """Return the setSpecs for an identifier type resolved from an identifier."""
    return [COMMON_SETS[kind][0]]

