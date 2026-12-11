"""Build identical catalog headers for record retrieval and identifier lists."""

from datetime import datetime
import re

from oaipmh.common import Header

from ai4papi.oai.catalog import validate_item_name
from ai4papi.oai.sets import set_specs_for


def make_header(kind, name, metadata):
    validate_item_name(name)
    stamp = metadata["dates"]["updated"]
    if not isinstance(stamp, str) or not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}", stamp, flags=re.ASCII
    ):
        raise ValueError(f"Invalid dates.updated for {kind}:{name}")
    # PAPI supplies repository dates with daily precision; oaipmh uses naive UTC.
    stamp = datetime.strptime(stamp, "%Y-%m-%d")
    return Header(
        None, f"oai:ai4eosc.eu:{kind}:{name}", stamp, set_specs_for(kind), False
    )
