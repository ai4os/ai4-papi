"""Map AI4OS metadata to OAI Dublin Core XML.

Adapted from ai4os/ai4-metadata, commit
29e835829136262455d0fef136bee6c7e65ec221 (Apache-2.0).
Kept locally because ai4-metadata 2.5.0rc1 does not ship this profile.
"""

from typing import Optional
import xml.etree.ElementTree as ET

from ai4_metadata import exceptions

OAI_DC = "http://www.openarchives.org/OAI/2.0/oai_dc/"
DC = "http://purl.org/dc/elements/1.1/"
XSI = "http://www.w3.org/2001/XMLSchema-instance"
SCHEMA_LOCATION = f"{OAI_DC} http://www.openarchives.org/OAI/2.0/oai_dc.xsd"


def _text(value: object, path: str) -> Optional[str]:
    """Read optional text without normalizing its content."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise exceptions.InvalidMappingError(f"{path}: expected a string")
    if not value.strip():
        return None
    if any(
        not (
            char in "\t\n\r"
            or 0x20 <= ord(char) <= 0xD7FF
            or 0xE000 <= ord(char) <= 0xFFFD
            or 0x10000 <= ord(char) <= 0x10FFFF
        )
        for char in value
    ):
        raise exceptions.InvalidMappingError(f"{path}: invalid XML 1.0 character")
    return value


def _object(value: object, path: str) -> dict:
    """Read an optional object."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise exceptions.InvalidMappingError(f"{path}: expected an object")
    return value


def _text_list(values, field):
    if values is None:
        return []
    if not isinstance(values, list):
        raise exceptions.InvalidMappingError(f"{field}: expected a list of strings")
    return [_text(value, f"{field}[{index}]") for index, value in enumerate(values)]


def _descriptions(metadata):
    seen = set()
    for field in ("summary", "description"):
        value = _text(metadata.get(field), field)
        if value is not None and value not in seen:
            seen.add(value)
            yield value


def generate_mapping(from_metadata: dict) -> str:
    """Generate standalone OAI Dublin Core XML from the mapped fields only."""
    if not isinstance(from_metadata, dict):
        raise exceptions.InvalidMappingError("metadata: expected an object")

    title = _text(from_metadata.get("title"), "title")
    if title is None:
        raise exceptions.InvalidMappingError("title: a nonblank string is required")

    ET.register_namespace("oai_dc", OAI_DC)
    ET.register_namespace("dc", DC)
    ET.register_namespace("xsi", XSI)
    root = ET.Element(f"{{{OAI_DC}}}dc", {f"{{{XSI}}}schemaLocation": SCHEMA_LOCATION})

    def add(name: str, value: Optional[str]) -> None:
        if value is not None:
            ET.SubElement(root, f"{{{DC}}}{name}").text = value

    add("title", title)
    for author in _text_list(from_metadata.get("author"), "author"):
        add("creator", author)

    for description in _descriptions(from_metadata):
        add("description", description)

    for field in ("tags", "tasks", "categories"):
        for value in _text_list(from_metadata.get(field), field):
            add("subject", value)

    add("identifier", _text(from_metadata.get("identifier"), "identifier"))
    links = _object(from_metadata.get("links"), "links")
    add("identifier", _text(links.get("zenodo_doi"), "links.zenodo_doi"))
    for key, value in links.items():
        if key != "zenodo_doi":
            add("relation", _text(value, f"links.{key}"))

    dates = _object(from_metadata.get("dates"), "dates")
    add("date", _text(dates.get("created"), "dates.created"))
    add("type", "Software")
    return ET.tostring(root, encoding="utf-8", xml_declaration=True).decode("utf-8")
