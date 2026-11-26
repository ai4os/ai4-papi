"""Common dynamically generated OAI formats and their XML writers."""

from lxml import etree

from ai4papi.oai.static import write_dc as write_static_dc


def write_dc(element, metadata):
    if isinstance(metadata, str):
        element.append(
            etree.fromstring(
                metadata.encode("utf-8"),
                etree.XMLParser(resolve_entities=False, no_network=True),
            )
        )
    else:
        write_static_dc(element, metadata)


# All existing catalog items offer every format registered here.
# prefix: (schema URL, metadata namespace, writer)
METADATA_FORMATS = {
    "oai_dc": (
        "http://www.openarchives.org/OAI/2.0/oai_dc.xsd",
        "http://www.openarchives.org/OAI/2.0/oai_dc/",
        write_dc,
    ),
}
