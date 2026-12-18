"""
Regression tests for security fixes (input handling that must never reach a shell,
a Nomad job spec or other interpreters unescaped).
"""

import subprocess

import pytest
from fastapi import HTTPException

from ai4papi import utils


# --- rclone obscure must never use a shell ---------------------------------------


def test_rclone_obscure_does_not_use_shell(monkeypatch):
    calls = []

    def fake_run(args, **kwargs):
        calls.append((args, kwargs))
        return subprocess.CompletedProcess(args, 0, stdout="obscured\n", stderr="")

    monkeypatch.setattr(utils.subprocess, "run", fake_run)

    payload = "x; touch /tmp/pwned $(id) `id`"
    assert utils.rclone_obscure(payload) == "obscured"

    args, kwargs = calls[0]
    assert args == ["rclone", "obscure", "--", payload]
    assert not kwargs.get("shell", False)


def test_rclone_obscure_failure_raises(monkeypatch):
    monkeypatch.setattr(
        utils.subprocess,
        "run",
        lambda args, **kw: subprocess.CompletedProcess(args, 1, stdout="", stderr="x"),
    )
    with pytest.raises(HTTPException):
        utils.rclone_obscure("password")


def test_rclone_obscure_rejects_non_strings():
    with pytest.raises(HTTPException):
        utils.rclone_obscure(["not", "a", "string"])


# --- storage endpoints: no shell, no path traversal -------------------------------


@pytest.fixture
def storage_env(monkeypatch):
    from ai4papi.routers.v1 import storage

    calls = []

    def fake_run(args, **kwargs):
        calls.append((args, kwargs))
        return subprocess.CompletedProcess(args, 0, stdout="[]", stderr="")

    monkeypatch.setattr(storage.subprocess, "run", fake_run)
    monkeypatch.setattr(utils, "rclone_obscure", lambda pw: f"obscured({pw})")
    monkeypatch.setattr(storage.auth, "get_user_info", lambda token: {"id": "u"})
    monkeypatch.setattr(storage.auth, "check_authorization", lambda *a, **k: None)
    monkeypatch.setattr(
        storage.ai4secrets,
        "get_secrets",
        lambda **kw: {
            "/services/storage/s1": {
                "vendor": "nextcloud",
                "server": "https://share.example.org",
                "loginName": "u; touch /tmp/pwned",
                "appPassword": "p$(id)",
            }
        },
    )

    class Auth:
        credentials = "token"

    return storage, calls, Auth()


@pytest.mark.parametrize(
    "subpath, expected",
    [
        ("", "."),
        ("/", "."),
        ("./", "."),
        ("a/b/", "a/b"),
        ("folder with spaces", "folder with spaces"),
        ("x;id${IFS}>/tmp/pwned", "x;id${IFS}>/tmp/pwned"),  # literal, no shell
    ],
)
def test_sanitize_subpath(subpath, expected):
    from ai4papi.routers.v1 import storage

    assert storage.sanitize_subpath(subpath) == expected


@pytest.mark.parametrize("subpath", ["../x", "a/../../b", "a\nb", "a\x00b"])
def test_sanitize_subpath_rejects(subpath):
    from ai4papi.routers.v1 import storage

    with pytest.raises(HTTPException):
        storage.sanitize_subpath(subpath)


def test_storage_ls_runs_without_shell(storage_env):
    storage, calls, auth = storage_env
    storage.storage_ls(vo="vo", storage_name="s1", subpath="x;id", authorization=auth)
    args, kwargs = calls[0]
    assert args == ["rclone", "lsjson", "--", "rshare:/x;id"]
    assert not kwargs.get("shell", False)
    env = kwargs["env"]
    assert env["RCLONE_CONFIG_RSHARE_USER"] == "u; touch /tmp/pwned"
    assert env["RCLONE_CONFIG_RSHARE_PASS"] == "obscured(p$(id))"
    assert env["RCLONE_CONFIG_RSHARE_URL"].startswith("https://share.example.org/")


@pytest.mark.parametrize("subpath", ["/", "./", ".", " "])
def test_storage_rm_refuses_root(storage_env, subpath):
    storage, calls, auth = storage_env
    with pytest.raises(HTTPException):
        storage.storage_rm(
            vo="vo", storage_name="s1", subpath=subpath, authorization=auth
        )
    assert calls == []


def test_storage_unknown_name(storage_env):
    storage, calls, auth = storage_env
    with pytest.raises(HTTPException) as e:
        storage.storage_ls(vo="vo", storage_name="nope", authorization=auth)
    assert e.value.status_code == 401


# --- snapshots: user-controlled values never reach the job template --------------


def test_snapshot_template_has_no_user_placeholders():
    import ai4papi.conf as papiconf

    template = papiconf.SNAPSHOTS["nomad"].template
    for name in ["TITLE", "DESCRIPTION", "OWNER_NAME", "OWNER_EMAIL"]:
        assert "${" + name + "}" not in template


@pytest.mark.parametrize(
    "value, expected",
    [
        ("plain title", "plain title"),
        ("O'Brien", "O'Brien"),
        ('a"b', 'a\\"b'),
        ("a\\b", "a\\\\b"),
        ("$HOME", "\\$HOME"),
        ("line1\nline2\r\x00", "line1line2"),
        (None, ""),
    ],
)
def test_dockerfile_label_escape(value, expected):
    from ai4papi.routers.v1.snapshots import dockerfile_label_escape

    assert dockerfile_label_escape(value) == expected


# --- Nomad job templates: user values cannot alter the job structure -------------

HCL_TEMPLATE = """
job "module-${JOB_UUID}" {
  # comment with ${COMMENT}
  meta {
    title = "${TITLE}"
    runtime = "${meta.domain}-${BASE}"  # Nomad runtime variable, untouched
  }
  task "main" {
    config {
      image = "${IMAGE}:${TAG}"
      args  = ${ARGS}
      shm   = ${RAM}
    }
    template {
      data = <<-EOF
      user=${USER} price=$$5
      EOF
    }
  }
}
"""

BENIGN = {
    "JOB_UUID": "u1",
    "COMMENT": "c",
    "TITLE": "t",
    "BASE": "b",
    "IMAGE": "ai4oshub/x",
    "TAG": "latest",
    "ARGS": '["--a"]',
    "RAM": 100,
    "USER": "bob",
}


def _render(**values):
    from string import Template

    from ai4papi import nomad_utils

    base = BENIGN | {"ARGS": nomad_utils.Raw(BENIGN["ARGS"])}
    return nomad_utils.render_job(Template(HCL_TEMPLATE), base | values)


def test_render_job_matches_safe_substitute_for_benign_values():
    from string import Template

    out = _render()
    assert out == Template(HCL_TEMPLATE).safe_substitute(BENIGN)
    assert '"${meta.domain}-b"' in out
    assert "price=$5" in out


def test_render_job_escapes_quoted_strings():
    evil = 'latest"\n privileged = true\n x = "${upper("a")}%{ if 1 }\\'
    out = _render(TAG=evil)
    line = [ln for ln in out.splitlines() if "image =" in ln][0]
    assert "privileged" not in out.replace(line, "")
    assert "\\n privileged = true" in line
    assert '\\"' in line
    assert "$${upper(" in line
    assert "%%{ if 1 }" in line
    assert line.endswith('\\\\"')  # trailing backslash escaped, string closed


@pytest.mark.parametrize("name", ["USER", "COMMENT"])
def test_render_job_rejects_newlines_in_heredocs_and_comments(name):
    with pytest.raises(HTTPException):
        _render(**{name: 'x\nEOF\n}\ntask "evil" {'})


def test_render_job_escapes_interpolation_in_heredocs():
    out = _render(USER="${env}%{x}")
    assert "user=$${env}%%{x}" in out


@pytest.mark.parametrize(
    "value", ["100\n privileged = true", "100", True, float("nan"), float("inf")]
)
def test_render_job_unquoted_values_must_be_numbers(value):
    with pytest.raises(HTTPException):
        _render(RAM=value)


def test_render_job_all_templates_unchanged_for_benign_values():
    """Rendering every job template gives the same output as before."""
    from pathlib import Path
    from string import Template

    from ai4papi import nomad_utils

    numeric = {"DISK", "SHARED_MEMORY", "RAM", "CPU_NUM", "GPU_NUM", "SIZE_LIMIT_GB"}
    raw = {"VLLM_ARGS", "NVFL_SERVER1", "API_ENDPOINT"}
    etc = Path(__file__).parents[2] / "etc"
    templates = sorted(etc.rglob("nomad.hcl"))
    assert templates
    for path in templates:
        template = Template(path.read_text())
        names = {
            m.group("named") or m.group("braced")
            for m in Template.pattern.finditer(template.template)
        } - {None}
        values = {}
        for n in names:
            if n in numeric:
                values[n] = 4
            elif n in raw:
                values[n] = nomad_utils.Raw("r${meta.domain}")
            else:
                values[n] = f"value-{n.lower()}"
        expected = template.safe_substitute({k: str(v) for k, v in values.items()})
        assert nomad_utils.render_job(template, values) == expected, path


# --- user conf type validation ----------------------------------------------------


def _reference():
    return {
        "general": {"title": "", "co2": False, "mu": 1},
        "hardware": {"cpu_num": 4, "ram": 8000},
        "storage": {"datasets": []},
    }


@pytest.mark.parametrize(
    "conf",
    [
        {"general": {"title": 5}},
        {"general": {"co2": "true"}},
        {"general": {"mu": True}},
        {"hardware": {"cpu_num": "4"}},
        {"hardware": {"cpu_num": 4.5}},
        {"hardware": {"ram": float("nan")}},
        {"storage": {"datasets": "x"}},
        {"general": "not-a-dict"},
        ["not-a-dict"],
    ],
)
def test_update_values_conf_rejects_wrong_types(conf):
    with pytest.raises(HTTPException):
        utils.update_values_conf(submitted=conf, reference=_reference())


def test_update_values_conf_accepts_and_normalizes():
    out = utils.update_values_conf(
        submitted={
            "general": {"title": "t", "co2": True, "mu": 0.01},
            "hardware": {"cpu_num": 4.0},
        },
        reference=_reference(),
    )
    assert out["general"] == {"title": "t", "co2": True, "mu": 0.01}
    assert out["hardware"]["cpu_num"] == 4
    assert isinstance(out["hardware"]["cpu_num"], int)


@pytest.mark.parametrize(
    "datasets", [["10.5281/zenodo.1"], [{"doi": 5, "force_pull": True}], [{}]]
)
def test_validate_conf_rejects_malformed_datasets(datasets):
    with pytest.raises(HTTPException):
        utils.validate_conf({"storage": {"datasets": datasets}})


# --- batch scripts are not rendered as templates ----------------------------------


def test_batch_script_template_uses_unguessable_delimiters():
    from ai4papi.routers.v1 import batch

    script = 'echo "{{ range nomadServices }}{{ .Name }}{{ end }}"\n'
    t1 = batch.user_script_template(script)
    t2 = batch.user_script_template(script)

    assert t1["EmbeddedTmpl"] == script
    assert t1["DestPath"] == "local/batch.sh"
    for t in (t1, t2):
        assert t["LeftDelim"] not in script and t["RightDelim"] not in script
        assert t["LeftDelim"] != "{{" and len(t["LeftDelim"]) >= 32
    assert t1["LeftDelim"] != t2["LeftDelim"]  # random per job


# --- OSCAR service definitions ----------------------------------------------------


def _oscar_conf(**general):
    from copy import deepcopy

    import ai4papi.conf as papiconf

    conf = deepcopy(papiconf.MODULES["user"]["values"])
    conf["name"] = "ai4papi-abc"
    conf["allowed_users"] = ["user@egi.eu"]
    conf["hardware"].update(cpu_num=2, ram=3000)
    conf["general"].update(general)
    return conf


def test_oscar_definition_is_not_yaml_injectable():
    from ai4papi.routers.v1.inference import oscar

    evil = "ai4oshub/x\nimage: docker.io/library/alpine\nvo: other"
    service = oscar.make_service_definition(
        _oscar_conf(docker_image=evil, title="t: {a: b}\n- x"), "vo.ai4eosc.eu"
    )
    assert service["image"] == evil
    assert service["vo"] == "vo.ai4eosc.eu"
    assert service["allowed_users"] == ["user@egi.eu"]
    assert service["cpu"] == "2" and service["memory"] == "3000Mi"
    assert service["environment"]["Variables"]["PAPI_TITLE"] == "t: {a: b}\n- x"
    assert service["input"][0]["path"] == "ai4papi-abc/inputs"
    assert service["output"][0]["path"] == "ai4papi-abc/outputs"
    assert service["script"]


@pytest.mark.parametrize(
    "hardware",
    [{"cpu_num": 64}, {"cpu_num": 0}, {"ram": 512000}, {"ram": 10}],
)
def test_oscar_hardware_limits(hardware):
    from ai4papi.routers.v1.inference import oscar

    conf = _oscar_conf()
    conf["hardware"].update(hardware)
    with pytest.raises(HTTPException):
        oscar.check_service_conf(conf, "vo.ai4eosc.eu")


def test_oscar_image_origin_is_validated():
    from ai4papi.routers.v1.inference import oscar

    with pytest.raises(HTTPException):
        oscar.check_service_conf(
            _oscar_conf(docker_image="evil/image"), "vo.ai4eosc.eu"
        )
    oscar.check_service_conf(_oscar_conf(), "vo.ai4eosc.eu")


# --- authorization ----------------------------------------------------------------


def test_check_authorization_without_levels_is_401():
    from ai4papi import auth

    with pytest.raises(HTTPException) as e:
        auth.check_authorization({"groups": {}}, access_level="ap-a")
    assert e.value.status_code == 401


@pytest.mark.parametrize("endpoint", ["get", "create", "delete"])
def test_llm_keys_require_platform_access(monkeypatch, endpoint):
    from ai4papi.routers.v1.llm import keys

    called = []
    monkeypatch.setattr(keys.session, "request", lambda *a, **k: called.append(a))
    monkeypatch.setattr(
        keys.auth,
        "get_user_info",
        lambda token: {"id": "u", "email": "u@x", "groups": {}},
    )

    class Auth:
        credentials = "token"

    with pytest.raises(HTTPException) as e:
        if endpoint == "get":
            keys.get_api_keys(authorization=Auth())
        elif endpoint == "create":
            keys.create_api_key(key_name="k", authorization=Auth())
        else:
            keys.delete_api_key(key_name="k", authorization=Auth())
    assert e.value.status_code == 401
    assert called == []  # LiteLLM was never contacted


# --- Zenodo proxy -----------------------------------------------------------------


@pytest.mark.parametrize(
    "route",
    [
        "communities",
        "communities/imagine-project/records",
        "communities/imagine-project/record",
        "records/11195949",
        "records/11195949/versions",
        "records/11195949/files/my data.csv/content",
    ],
)
def test_zenodo_allowed_routes(route):
    from ai4papi.routers.v1.proxies import zenodo

    assert zenodo.is_allowed_route(route)


@pytest.mark.parametrize(
    "route",
    [
        "records/1/../../deposit/depositions",
        "communities/../me",
        "communities/./x",
        "records/1//x",
        "records/1/%2e%2e/%2e%2e/deposit/depositions",
        "records/1\\..\\..\\deposit",
        "records/1?x=1",
        "records/1#x",
        "records/1/\nx",
        "deposit/depositions",
        "records/abc",
        "user/records",
        "communitiesX/../../deposit",
    ],
)
def test_zenodo_rejected_routes(route):
    from ai4papi.routers.v1.proxies import zenodo

    assert not zenodo.is_allowed_route(route)
    with pytest.raises(HTTPException):
        zenodo._zenodo_proxy.__wrapped__(route, frozenset())


# --- Vault secret paths -----------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "",
        "/services",
        "/services/storage/",
        "/services/litellm/ai4os-dev_env",
        "deployments/0b2f-uuid/federated/default",
    ],
)
def test_secret_paths_allowed(path):
    from ai4papi.routers.v1 import secrets

    secrets.validate_path(path)


@pytest.mark.parametrize(
    "path",
    [
        "../other-user/vo/x",
        "/services/../../x",
        "a/./b",
        "a\\..\\..\\b",
        "%2e%2e/x",
        "a\nb",
    ],
)
def test_secret_paths_rejected(path):
    from ai4papi.routers.v1 import secrets

    with pytest.raises(HTTPException):
        secrets.validate_path(path)


@pytest.mark.parametrize("func", ["get", "create", "delete"])
def test_secrets_endpoints_validate_before_contacting_vault(monkeypatch, func):
    from ai4papi.routers.v1 import secrets

    monkeypatch.setattr(secrets.auth, "get_user_info", lambda token: {"id": "u"})
    monkeypatch.setattr(secrets.auth, "check_authorization", lambda *a, **k: None)

    def no_vault(*a, **k):
        raise AssertionError("Vault should not be contacted")

    monkeypatch.setattr(secrets, "vault_client", no_vault)

    class Auth:
        credentials = "token"

    with pytest.raises(HTTPException):
        if func == "get":
            secrets.get_secrets(vo="vo", subpath="../../x", authorization=Auth())
        elif func == "create":
            secrets.create_secret(
                vo="vo", secret_path="../x", secret_data={}, authorization=Auth()
            )
        else:
            secrets.delete_secret(vo="vo", secret_path="../x", authorization=Auth())
