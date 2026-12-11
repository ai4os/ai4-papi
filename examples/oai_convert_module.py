"""Convert one real PAPI module to JSON and OAI Dublin Core, outside /oai."""

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

from ai4papi.oai.conversion import (
    IDENTIFIER as IDENTIFIER,
    MODULE,
    OAI_DC as OAI_DC,
    convert_metadata,
)


def _output_directory(output_dir):
    if output_dir is None:
        return Path(tempfile.mkdtemp(prefix="papi-oai-conversion-"))
    root = Path.cwd().resolve()
    directory = (root / output_dir).resolve()
    if not directory.is_relative_to(root):
        raise ValueError(
            "Output directory must be within the current working directory"
        )
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _write_artifact(directory_fd, name, content):
    # Never follow a pre-existing symbolic link to an unrelated file.
    fd = os.open(
        name,
        os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW,
        mode=0o600,
        dir_fd=directory_fd,
    )
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write(content)


def run(output_dir=None):
    from ai4papi.routers.v1.catalog.modules import Modules

    metadata = Modules.get_metadata(MODULE)
    prepared, xml = convert_metadata(metadata)
    # Serialize before writing either artifact, after conversion has succeeded.
    serialized = json.dumps(prepared, ensure_ascii=False, indent=2, allow_nan=False)
    output_dir = _output_directory(output_dir)
    json_path = output_dir / f"{MODULE}.json"
    xml_path = output_dir / f"{MODULE}.oai_dc.xml"
    directory_fd = os.open(output_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _write_artifact(directory_fd, json_path.name, serialized + "\n")
        _write_artifact(directory_fd, xml_path.name, xml)
    finally:
        os.close(directory_fd)
    return json_path, xml_path


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-dir",
        type=Path,
        help="Directory within the working directory (default: a new private temporary directory)",
    )
    args = parser.parse_args(argv)
    try:
        paths = run(args.output_dir)
    except Exception as exc:
        print(f"Conversion failed: {exc}", file=sys.stderr)
        return 1
    for path in paths:
        print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
