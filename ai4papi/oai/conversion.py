"""Prepare catalog metadata for the OAI Dublin Core converter."""

from copy import deepcopy
import xml.etree.ElementTree as ET

MODULE = "dogs-breed-detector"
IDENTIFIER = f"oai:ai4eosc.eu:module:{MODULE}"
OAI_DC = "http://www.openarchives.org/OAI/2.0/oai_dc/"


def convert_metadata(metadata, identifier=IDENTIFIER):
    """Return the exact mapper input and XML without changing cached metadata."""
    from fastapi.encoders import jsonable_encoder

    try:
        from ai4_metadata.mapping.profiles import oaidc
    except ImportError as exc:
        raise RuntimeError(
            "Install the ai4-metadata development commit documented in docs/oai-pmh.md"
        ) from exc

    if not isinstance(metadata, dict) or "invalid metadata" in metadata.get("tags", []):
        raise ValueError("PAPI did not return valid catalog metadata")
    prepared = jsonable_encoder(deepcopy(metadata))
    prepared["identifier"] = identifier
    xml = oaidc.generate_mapping(from_metadata=prepared)
    if ET.fromstring(xml).tag != f"{{{OAI_DC}}}dc":
        raise ValueError("The converter did not return an oai_dc:dc document")
    return prepared, xml
