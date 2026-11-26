"""Build identical catalog headers for record retrieval and identifier lists."""

from datetime import datetime
import re

from oaipmh.common import Header

from ai4papi.oai.sets import set_specs_for


def make_header(kind, name, metadata):
    if (
        not isinstance(name, str)
        or not name
        or any(c.isspace() or c in ":/" for c in name)
    ):
        raise ValueError("Invalid catalog item name")
    stamp = metadata["dates"]["updated"]
    if not isinstance(stamp, str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}", stamp
    ):
        raise ValueError(f"Invalid dates.updated for {kind}:{name}")
    # PAPI supplies repository dates with daily precision; oaipmh uses naive UTC.
    stamp = datetime.strptime(stamp, "%Y-%m-%d")
    return Header(
        None, f"oai:ai4eosc.eu:{kind}:{name}", stamp, set_specs_for(kind), False
    )
