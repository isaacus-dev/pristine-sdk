"""Tests of the command-line program."""

from pathlib import Path

from pristine_sdk.cli import main

import pytest

FIXTURE = Path(__file__).parent / "fixtures" / "features"
"""An OpenAPI spec and config that use the extensions and settings that change what each language has."""


def test_stops_where_the_release_manifest_has_no_version(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / ".release-please-manifest.json").write_text('{"packages/a": "1.0.0"}')
    code = main(
        [
            "python",
            "--spec",
            str(FIXTURE / "spec.yaml"),
            "--config",
            str(FIXTURE / "config.yaml"),
            "--sdk",
            str(tmp_path),
        ]
    )

    assert code == 1
    assert "has no version for the package at `.`." in capsys.readouterr().err
    assert sorted(path.name for path in tmp_path.iterdir()) == [".release-please-manifest.json"]

    # A manifest that is not JSON, and an input that cannot be read, are reported without a traceback.
    (tmp_path / ".release-please-manifest.json").write_text("{")
    arguments = ["python", "--spec", str(FIXTURE / "spec.yaml"), "--config", str(FIXTURE / "config.yaml")]

    assert main([*arguments, "--sdk", str(tmp_path)]) == 1
    assert "release-please-manifest.json is not valid JSON: " in capsys.readouterr().err

    (tmp_path / ".release-please-manifest.json").write_text('{".": "1.0.0"}')

    missing_spec = ["python", "--spec", str(tmp_path / "missing.yaml"), "--config", str(FIXTURE / "config.yaml")]

    assert main([*missing_spec, "--sdk", str(tmp_path)]) == 1
    assert "No such file or directory" in capsys.readouterr().err


def test_writes_the_files_and_fails_where_a_problem_is_as_serious_as_fail_on(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    arguments = ["openapi", "--spec", str(FIXTURE / "spec.yaml"), "--config", str(FIXTURE / "config.yaml")]

    # The features fixture has warnings but no error, so only a threshold of warning or lower fails the run.
    for fail_on, expected in (("error", 0), ("warning", 1), ("note", 1), ("never", 0)):
        sdk = tmp_path / fail_on
        sdk.mkdir()

        assert main([*arguments, "--sdk", str(sdk), "--fail-on", fail_on]) == expected
        assert any(sdk.iterdir())

    assert "warning Config/NoBehavior at client_settings.response_headers:" in capsys.readouterr().err


def test_stops_before_writing_where_a_problem_leaves_nothing_to_generate(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "config.yaml"
    config.write_text("organization: {name: shelf}\n")
    sdk = tmp_path / "sdk"
    sdk.mkdir()

    assert main(["python", "--spec", str(FIXTURE / "spec.yaml"), "--config", str(config), "--sdk", str(sdk)]) == 1
    assert "fatal NoHTTPMethodFound: " in capsys.readouterr().err
    assert not any(sdk.iterdir())


def test_writes_nothing_for_a_target_the_config_skips(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    sdk = tmp_path / "sdk"
    sdk.mkdir()

    # TypeScript is skipped under its earlier name too.
    for target, settings in (("python", "python"), ("typescript", "node")):
        config = tmp_path / "config.yaml"
        config.write_text(f"organization: {{name: shelf}}\ntargets: {{{settings}: {{skip: true}}}}\n")
        arguments = [target, "--spec", str(FIXTURE / "spec.yaml"), "--config", str(config), "--sdk", str(sdk)]

        assert main(arguments) == 0
        assert f"The config skips the {target} target, so nothing is written." in capsys.readouterr().err
        assert not any(sdk.iterdir())
