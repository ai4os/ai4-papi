"""Ensure the local validator checks both OAI headers and Dublin Core content."""

import unittest

from lxml import etree

from oai_xml import LocalSchemas, validated_xml

RESPONSE = b"""<OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/">
  <responseDate>2025-07-08T00:00:00Z</responseDate>
  <request verb="GetRecord" metadataPrefix="oai_dc"
    identifier="oai:ai4eosc.eu:module:example">http://test/oai</request>
  <GetRecord><record>
    <header>
      <identifier>oai:ai4eosc.eu:module:example</identifier>
      <datestamp>2025-07-08T00:00:00Z</datestamp><setSpec>modules</setSpec>
    </header>
    <metadata><oai_dc:dc
      xmlns:oai_dc="http://www.openarchives.org/OAI/2.0/oai_dc/"
      xmlns:dc="http://purl.org/dc/elements/1.1/">
      <dc:title>Example</dc:title>
    </oai_dc:dc></metadata>
  </record></GetRecord>
</OAI-PMH>"""


class OAIValidationTests(unittest.TestCase):
    def test_valid_document_and_xml_language_attribute(self):
        validated_xml(RESPONSE)
        validated_xml(RESPONSE.replace(b"<dc:title>", b'<dc:title xml:lang="en">'))

    def test_invalid_dublin_core_fails_full_document_validation(self):
        for content in (
            RESPONSE.replace(b"dc:title", b"dc:unsupported"),
            RESPONSE.replace(b"Example</dc:title>", b"<dc:creator/></dc:title>"),
            RESPONSE.replace(
                b"http://www.openarchives.org/OAI/2.0/oai_dc/", b"urn:wrong"
            ),
        ):
            with (
                self.subTest(content=content),
                self.assertRaises(etree.DocumentInvalid),
            ):
                validated_xml(content)

    def test_invalid_oai_header_fails_full_document_validation(self):
        content = RESPONSE.replace(b"<datestamp>2025-07-08T00:00:00Z</datestamp>", b"")
        with self.assertRaises(etree.DocumentInvalid):
            validated_xml(content)

    def test_unregistered_schema_import_cannot_fall_back_to_network(self):
        parser = etree.XMLParser(no_network=True)
        resolver = LocalSchemas()
        parser.resolvers.add(resolver)
        with self.assertRaisesRegex(OSError, "local fixture registry"):
            resolver.resolve("https://example.org/not-vendored.xsd", None, None)
        document = etree.fromstring(
            b"""
          <xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema">
            <xs:import namespace="urn:unknown"
              schemaLocation="https://example.org/not-vendored.xsd"/>
          </xs:schema>
        """,
            parser,
        )
        # libxml2 wraps resolver errors while compiling an imported schema.
        with self.assertRaises(etree.XMLSchemaParseError):
            etree.XMLSchema(document)
