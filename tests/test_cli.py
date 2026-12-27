"""`python -m injex check module:container` — the CI gate around validate()."""

import json

import pytest

from injex.cli import main


def test_check_valid_container_exits_zero(capsys):
    assert main(["check", "tests._cli_app:container"]) == 0
    out = capsys.readouterr().out
    assert "valid" in out


def test_check_accepts_a_factory(capsys):
    assert main(["check", "tests._cli_app:make_container"]) == 0
    assert "valid" in capsys.readouterr().out


def test_check_broken_container_exits_nonzero(capsys):
    assert main(["check", "tests._cli_app:broken"]) == 1
    err = capsys.readouterr().err
    assert "Missing" in err  # names the missing binding


def test_check_reports_bad_target_spec():
    with pytest.raises(SystemExit) as excinfo:
        main(["check", "no_colon_here"])
    assert "module:attribute" in str(excinfo.value)


def test_check_reports_import_failure():
    with pytest.raises(SystemExit) as excinfo:
        main(["check", "tests._no_such_module_here:container"])
    assert "could not import" in str(excinfo.value)


def test_check_reports_missing_attribute():
    with pytest.raises(SystemExit) as excinfo:
        main(["check", "tests._cli_app:nope"])
    assert "no attribute" in str(excinfo.value)


def test_check_rejects_non_container():
    with pytest.raises(SystemExit) as excinfo:
        main(["check", "tests._cli_app:not_a_container"])
    assert "not a Container" in str(excinfo.value)


def test_check_json_valid_container(capsys):
    assert main(["check", "tests._cli_app:container", "--format", "json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload == {
        "target": "tests._cli_app:container",
        "ok": True,
        "errors": [],
    }


def test_check_json_broken_container(capsys):
    assert main(["check", "tests._cli_app:broken", "--format", "json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["target"] == "tests._cli_app:broken"
    assert payload["ok"] is False
    assert len(payload["errors"]) == 1
    error = payload["errors"][0]
    assert error["code"] == "missing_dependency"
    assert error["service"] == "Broken"
    assert error["name"] is None
    assert error["path"] == ["Broken"]
    assert "Missing" in error["message"]


def test_check_json_captive_dependency(capsys):
    assert main(["check", "tests._cli_app:captive", "--format", "json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["errors"][0]["code"] == "captive_dependency"
    assert payload["errors"][0]["service"] == "SingletonRepo"
    assert payload["errors"][0]["path"] == ["SingletonRepo", "RequestSession"]


def test_check_handles_builder_validation_exception(capsys):
    assert main(["check", "tests._cli_app:assert_valid_builder"]) == 1
    err = capsys.readouterr().err
    assert "FAIL:" in err
    assert "Missing" in err

    assert (
        main(["check", "tests._cli_app:assert_valid_builder", "--format", "json"]) == 1
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["errors"][0]["code"] == "missing_dependency"


def test_check_handles_builder_runtime_error():
    with pytest.raises(SystemExit) as excinfo:
        main(["check", "tests._cli_app:exploding_builder"])
    message = str(excinfo.value)
    assert "failed to build container" in message
    assert "missing DATABASE_URL" in message
