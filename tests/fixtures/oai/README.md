# Official XML schema fixtures

These unmodified schema documents support offline validation of complete OAI-PMH
responses, including the strict wildcard for Dublin Core metadata.

| File | Source |
| --- | --- |
| OAI-PMH.xsd | https://www.openarchives.org/OAI/2.0/OAI-PMH.xsd |
| oai_dc.xsd | https://www.openarchives.org/OAI/2.0/oai_dc.xsd |
| simpledc20021212.xsd | https://www.dublincore.org/schemas/xmls/simpledc20021212.xsd |
| xml.xsd | https://www.w3.org/2001/03/xml.xsd |

The three DC dependency files were retrieved on 2026-11-26. Original namespace
and import URLs are preserved. `tests/unit/oai_xml.py` resolves those imports
from local bytes with network access, external entities, and DTD loading disabled.
An unregistered import raises an error. The extra DTD referenced by `xml.xsd` is
not needed or loaded. Schema validation runs in tests, not in request handling.
