"""Security and protocol regressions for the OAI-PMH cleanup."""

from contextlib import redirect_stdout
from copy import deepcopy
import io
from pathlib import Path
import shutil
from unittest.mock import patch
from urllib.parse import quote

import pytest

from ai4papi.conf import MAIN_CONF
from ai4papi.main import app
from ai4papi.oai.headers import make_header
from ai4papi.oai.pagination import _validate_token_arguments
from ai4papi.oai.repository import OAIRepository
from examples import oai_convert_module


def test_default_conversion_directory_is_private_unique_and_persistent():
    directories = []
    try:
        with patch(
            "ai4papi.routers.v1.catalog.modules.Modules.get_metadata",
            return_value={"title": "Example"},
        ):
            for _ in range(2):
                output = io.StringIO()
                with redirect_stdout(output):
                    assert oai_convert_module.main([]) == 0
                artifacts = [Path(line) for line in output.getvalue().splitlines()]
                directory = artifacts[0].parent
                directories.append(directory)
                assert directory.stat().st_mode & 0o077 == 0
                assert len(artifacts) == 2
                assert all(path.is_file() for path in artifacts)
        assert directories[0] != directories[1]
    finally:
        for directory in directories:
            shutil.rmtree(directory)


def test_unicode_digits_are_rejected_in_catalog_and_repository_dates():
    with pytest.raises(ValueError):
        make_header("module", "example", {"dates": {"updated": "２０２５-０７-０８"}})
    config = deepcopy(MAIN_CONF["oai"])
    config["earliest_datestamp"] = "２０２５-０７-０８T００:００:００Z"
    with patch.dict(MAIN_CONF, oai=config), pytest.raises(ValueError):
        OAIRepository("http://test/oai")


def test_unicode_digits_are_rejected_in_continuation_dates():
    token = quote(
        "metadataPrefix=oai_dc&cursor=2&from_=２０２５-０７-０８T００:００:００Z"
    )
    with pytest.raises(ValueError, match="Invalid token date"):
        _validate_token_arguments(token)
    from ai4papi.oai.server import make_server

    xml = make_server("http://test/oai").handleRequest(
        {"verb": "ListIdentifiers", "resumptionToken": token}
    )
    assert b'code="badResumptionToken"' in xml


def test_oai_openapi_operations_have_unique_ids():
    schema = app.openapi()
    ids = [
        operation["operationId"]
        for path in schema["paths"].values()
        for method, operation in path.items()
        if method
        in {"get", "post", "put", "patch", "delete", "options", "head", "trace"}
    ]
    assert len(ids) == len(set(ids))
    assert schema["paths"]["/oai"]["get"]["operationId"] == "oai_harvest_get"
    assert schema["paths"]["/oai"]["post"]["operationId"] == "oai_harvest_post"


def test_conversion_rejects_output_paths_outside_working_directory(
    tmp_path, monkeypatch
):
    root = tmp_path / "work"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.chdir(root)
    (root / "escape").symlink_to(outside, target_is_directory=True)
    for path in (Path("../outside"), outside, Path("escape")):
        with pytest.raises(ValueError, match="within the current working directory"):
            oai_convert_module._output_directory(path)
    assert list(outside.iterdir()) == []


def test_conversion_does_not_follow_output_file_symlinks(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    target = tmp_path / "keep.txt"
    target.write_text("keep")
    output = tmp_path / "output"
    output.mkdir()
    (output / f"{oai_convert_module.MODULE}.json").symlink_to(target)
    with (
        patch(
            "ai4papi.routers.v1.catalog.modules.Modules.get_metadata",
            return_value={"title": "Example"},
        ),
        pytest.raises(OSError),
    ):
        oai_convert_module.run(Path("output"))
    assert target.read_text() == "keep"
