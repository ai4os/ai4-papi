"""Convert one real PAPI module to JSON and OAI Dublin Core, outside /oai."""

import argparse
import json
from pathlib import Path
import sys
import tempfile

from ai4papi.oai.conversion import (
    IDENTIFIER as IDENTIFIER,
    MODULE,
    OAI_DC as OAI_DC,
    convert_metadata,
)


def run(output_dir):
    from ai4papi.routers.v1.catalog.modules import Modules

    metadata = Modules.get_metadata(MODULE)
    prepared, xml = convert_metadata(metadata)
    # Serialize before writing either artifact, after conversion has succeeded.
    serialized = json.dumps(prepared, ensure_ascii=False, indent=2, allow_nan=False)
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / f"{MODULE}.json"
    xml_path = output_dir / f"{MODULE}.oai_dc.xml"
    json_path.write_text(serialized + "\n", encoding="utf-8")
    xml_path.write_text(xml, encoding="utf-8")
    return json_path, xml_path


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-dir",
        type=Path,
        help="Output directory (default: a new private temporary directory)",
    )
    args = parser.parse_args(argv)
    try:
        output_dir = args.output_dir
        if output_dir is None:
            output_dir = Path(tempfile.mkdtemp(prefix="papi-oai-conversion-"))
        paths = run(output_dir)
    except Exception as exc:
        print(f"Conversion failed: {exc}", file=sys.stderr)
        return 1
    for path in paths:
        print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
