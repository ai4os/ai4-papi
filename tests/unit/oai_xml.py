"""Validate complete OAI-PMH/DC documents using only vendored official schemas."""

from functools import lru_cache
from pathlib import Path

from lxml import etree

FIXTURES = Path(__file__).parents[1] / "fixtures/oai"
OAI = "http://www.openarchives.org/OAI/2.0/"
OAI_DC = OAI + "oai_dc/"


class LocalSchemas(etree.Resolver):
    def resolve(self, url, public_id, context):
        sources = {
            OAI + "OAI-PMH.xsd": "OAI-PMH.xsd",
            OAI + "oai_dc.xsd": "oai_dc.xsd",
            "http://dublincore.org/schemas/xmls/simpledc20021212.xsd": "simpledc20021212.xsd",
            "http://www.w3.org/2001/03/xml.xsd": "xml.xsd",
        }
        if url not in sources:
            raise OSError(f"Schema is not in the local fixture registry: {url}")
        # Return bytes so the parser never needs to resolve a local path or DTD.
        return self.resolve_string((FIXTURES / sources[url]).read_bytes(), context)


@lru_cache(maxsize=1)
def oai_schema():
    parser = etree.XMLParser(load_dtd=False, resolve_entities=False, no_network=True)
    parser.resolvers.add(LocalSchemas())
    schema = etree.fromstring(
        f'''
        <xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema">
          <xs:import namespace="{OAI}" schemaLocation="{OAI}OAI-PMH.xsd"/>
          <xs:import namespace="{OAI_DC}" schemaLocation="{OAI}oai_dc.xsd"/>
        </xs:schema>
    '''.encode(),
        parser,
    )
    return etree.XMLSchema(schema)


def validated_xml(content):
    parser = etree.XMLParser(load_dtd=False, resolve_entities=False, no_network=True)
    root = etree.fromstring(content, parser)
    oai_schema().assertValid(root)
    return root
