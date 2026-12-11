"""Exercise the actual mapper with isolated catalog retrieval."""

from contextlib import redirect_stderr
from copy import deepcopy
from datetime import date
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from oai_xml import validated_xml

from examples import oai_convert_module as example


class ConversionTests(unittest.TestCase):
    def setUp(self):
        self.metadata = {
            "id": example.MODULE,
            "title": "Detector <perros> & 日本語",
            "author": ["José", "María", "José"],
            "summary": "Resumen",
            "description": "Descripción\ncon detalles",
            "dates": {"created": date(1970, 1, 1), "updated": "1970-01-01"},
            "links": {
                "source_code": "https://github.com/ai4os-hub/dogs-breed-detector"
            },
            "resources": {"inference": {"cpu": 2}},
        }

    def test_input_copy_and_xml_contents(self):
        original = deepcopy(self.metadata)
        prepared, xml = example.convert_metadata(self.metadata)
        expected = deepcopy(original)
        expected["dates"]["created"] = "1970-01-01"
        expected["identifier"] = example.IDENTIFIER
        self.assertEqual(prepared, expected)
        self.assertEqual(self.metadata, original)
        validated_xml(xml.encode("utf-8"))
        root = ET.fromstring(xml)
        ns = {"dc": "http://purl.org/dc/elements/1.1/"}
        self.assertEqual(root.tag, f"{{{example.OAI_DC}}}dc")
        self.assertEqual(root.findtext("dc:title", namespaces=ns), original["title"])
        self.assertEqual(
            [e.text for e in root.findall("dc:creator", ns)], original["author"]
        )
        self.assertEqual(
            [e.text for e in root.findall("dc:description", ns)],
            [original["summary"], original["description"]],
        )
        self.assertEqual(
            root.findtext("dc:identifier", namespaces=ns), example.IDENTIFIER
        )
        self.assertIn("xmlns:oai_dc=", xml)
        self.assertIn("xmlns:dc=", xml)
        self.assertIn("xmlns:xsi=", xml)

    def test_conversion_uses_registered_profile_for_proposed_v3(self):
        from ai4_metadata.mapping import registry
        from ai4_metadata.mapping.profiles import base, oaidc

        profile = registry.get_profile("oai_dc")
        self.assertIs(profile, oaidc.PROFILE)
        self.assertIsInstance(profile, base.Profile)
        self.metadata["metadata_version"] = "3.0.0"
        self.metadata["links"]["zenodo_doi"] = "https://doi.org/10.5281/zenodo.123"
        self.metadata["tags"] = ["repeat"]
        self.metadata["tasks"] = ["repeat"]
        self.metadata["categories"] = ["repeat"]
        original = deepcopy(self.metadata)
        identifier = "oai:ai4eosc.eu:tool:example"
        with (
            patch.object(profile, "to_jsonld", wraps=profile.to_jsonld) as map_fields,
            patch.object(profile, "serialize", wraps=profile.serialize) as serialize,
        ):
            prepared, xml = example.convert_metadata(self.metadata, identifier)
        map_fields.assert_called_once()
        serialize.assert_called_once()
        self.assertIs(map_fields.call_args.args[0], prepared)
        self.assertEqual(prepared["identifier"], identifier)
        self.assertEqual(self.metadata, original)
        root = validated_xml(xml.encode("utf-8"))
        ns = {"dc": "http://purl.org/dc/elements/1.1/"}
        self.assertEqual(
            [e.text for e in root.findall("dc:identifier", ns)],
            [identifier, self.metadata["links"]["zenodo_doi"]],
        )
        self.assertEqual(
            [e.text for e in root.findall("dc:subject", ns)], ["repeat"] * 3
        )
        self.assertIn("&lt;perros&gt; &amp; 日本語", xml)

    def test_identical_descriptions_are_deduplicated(self):
        self.metadata["description"] = self.metadata["summary"]
        _, xml = example.convert_metadata(self.metadata)
        root = validated_xml(xml.encode("utf-8"))
        ns = {"dc": "http://purl.org/dc/elements/1.1/"}
        self.assertEqual(
            [e.text for e in root.findall("dc:description", ns)],
            [self.metadata["summary"]],
        )

    def test_artifacts_are_the_mapper_input_and_output(self):
        from ai4_metadata.mapping.profiles import oaidc as dublin_core

        with (
            tempfile.TemporaryDirectory() as directory,
            patch("pathlib.Path.cwd", return_value=Path(directory)),
        ):
            with patch(
                "ai4papi.routers.v1.catalog.modules.Modules.get_metadata",
                return_value=self.metadata,
            ) as retrieve:
                json_path, xml_path = example.run(Path(directory))
            retrieve.assert_called_once_with(example.MODULE)
            prepared = json.loads(json_path.read_text(encoding="utf-8"))
            self.assertEqual(
                xml_path.read_text(encoding="utf-8"),
                dublin_core.generate_mapping(from_metadata=prepared),
            )

    def test_failures_do_not_write_artifacts(self):
        for problem in (
            RuntimeError("Catalog unavailable"),
            {"title": 123},
            {"tags": ["invalid metadata"]},
        ):
            with (
                self.subTest(problem=problem),
                tempfile.TemporaryDirectory() as directory,
            ):
                kwargs = (
                    {"side_effect": problem}
                    if isinstance(problem, Exception)
                    else {"return_value": problem}
                )
                stderr = io.StringIO()
                with (
                    patch(
                        "ai4papi.routers.v1.catalog.modules.Modules.get_metadata",
                        **kwargs,
                    ),
                    redirect_stderr(stderr),
                ):
                    status = example.main(["--output-dir", directory])
                self.assertEqual(status, 1)
                self.assertIn("Conversion failed:", stderr.getvalue())
                self.assertEqual(list(Path(directory).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
