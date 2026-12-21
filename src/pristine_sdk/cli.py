"""The command-line program: `pristine-sdk <target> --spec <path> --config <path> --sdk <path>`, where the target is `python`, `typescript`, or `openapi`."""

import sys
import argparse

from pathlib import Path

import orjson

from . import python, openapi, typescript
from .spec import _load, _LEVELS, _mapping, _SpecError
from .merge import _apply


def main(argv: list[str] | None = None) -> int:
    """Produce every file of an SDK and merge them into its repository.

    Args:
        argv (list[str] | None, optional): The command-line arguments, or `None` for those the program was started with. Defaults to None.

    Returns:
        The exit code: `0` where every file merged cleanly or the config skips the target, which writes nothing, and `1` otherwise. The run fails where an input cannot be read, the release manifest has no version, or where a problem in the OpenAPI spec or the config stopped the run or is as serious as `--fail-on`. It fails too where a conflict from the last run is unresolved, git cannot make a merge, or a hand edit collided with a change from the OpenAPI spec."""

    parser = argparse.ArgumentParser(
        prog="pristine-sdk",
        description="Produce every file of an SDK and merge them into its repository.",
    )
    parser.add_argument(
        "target",
        choices=["python", "typescript", "openapi"],
        help="The SDK language, or `openapi` for the spec with code samples.",
    )
    parser.add_argument("--spec", type=Path, required=True, help="The OpenAPI spec, `openapi.yaml`.")
    parser.add_argument("--config", type=Path, required=True, help="The config, `pristine-sdk.yml`.")
    parser.add_argument(
        "--sdk", type=Path, required=True, help="The root of the SDK repository, or of the OpenAPI repository."
    )
    parser.add_argument(
        "--base-ref",
        help="A git ref of the SDK repository whose files are all the last output, such as the previous generator's `generated` branch, used only where the repository has no record of Pristine SDK's last run yet. Its files that Pristine SDK does not produce are deleted unless edited by hand.",
    )
    parser.add_argument(
        "--fail-on",
        choices=["never", *_LEVELS],
        default="error",
        help="The least serious problem in the OpenAPI spec or the config that makes the run exit with an error, once the files are written, or `never`. Defaults to `error`.",
    )
    arguments = parser.parse_args(argv)

    # The SDK's version is set by its releases, which record it in the release manifest.
    manifest = arguments.sdk / ".release-please-manifest.json"

    try:
        versions = orjson.loads(manifest.read_bytes()) if manifest.exists() else {".": "0.0.1"}
        spec = arguments.spec.read_bytes()
        config = arguments.config.read_bytes()

    except OSError as error:
        print(error, file=sys.stderr)

        return 1

    except orjson.JSONDecodeError as error:
        print(f"{manifest} is not valid JSON: {error}", file=sys.stderr)

        return 1

    if not isinstance(versions, dict) or not isinstance(versions.get("."), str):
        print(f"{manifest} has no version for the package at `.`.", file=sys.stderr)

        return 1

    generate = {"python": python._generate, "typescript": typescript._generate, "openapi": openapi._generate}[
        arguments.target
    ]

    # A problem that stops the run is reported with its type, and any other refusal as `UserGeneratedFatalError`, a spec or config the run cannot generate from.
    try:
        targets = _mapping(_load(config, code="UserGeneratedFatalError").get("targets"))
        names = ("typescript", "node") if arguments.target == "typescript" else (arguments.target,)

        # A config that skips the target has no SDK of it, so the run writes nothing.
        if any(_mapping(targets.get(name)).get("skip") is True for name in names):
            print(f"The config skips the {arguments.target} target, so nothing is written.", file=sys.stderr)

            return 0

        output = generate(spec, config, version=versions["."])

    except _SpecError as error:
        print(f"{error.level} {error.code}: {error}", file=sys.stderr)

        return 1

    except ValueError as error:
        print(f"fatal UserGeneratedFatalError: {error}", file=sys.stderr)

        return 1

    # Schemas nested deeper than Python's recursion limit allows, often hundreds of `allOf` levels, cannot be loaded.
    except RecursionError:
        print(
            "fatal Schema/TooDeep: The OpenAPI spec nests its schemas too deeply for Pristine SDK to load.",
            file=sys.stderr,
        )

        return 1

    # The formatters run as `uvx ruff` and `npx prettier`, so a run where uv or Node.js is not installed stops here.
    except OSError as error:
        print(
            f"fatal Formatter/NotRun: A formatter could not be run, as uv and Node.js are needed: {error}",
            file=sys.stderr,
        )

        return 1

    try:
        outcome = _apply(
            output.files, sdk=arguments.sdk, base_ref=arguments.base_ref, keep=frozenset(output.keep_files)
        )

    # A conflict left from the last run, or a merge git cannot make, stops the run before it writes anything. A file that cannot be written, or git missing, ends the run with that error.
    except (RuntimeError, OSError) as error:
        print(error, file=sys.stderr)

        return 1

    for path, mode in output.modes.items():
        target = arguments.sdk / path
        folders = [arguments.sdk.joinpath(*Path(path).parts[:depth]) for depth in range(1, len(Path(path).parts))]

        if not target.is_symlink() and not any(folder.is_symlink() for folder in folders) and target.is_file():
            target.chmod(int(mode[-3:], 8))

    for path in outcome.kept:
        print(f"kept hand edits: {path}")

    for diagnostic in output.diagnostics:
        where = f" at {diagnostic.location}" if diagnostic.location else ""
        print(f"{diagnostic.level} {diagnostic.code}{where}: {diagnostic.message}", file=sys.stderr)

    for message in outcome.messages:
        print(message, file=sys.stderr)

    if outcome.collisions:
        print(
            f"Hand edits collided with changes from the OpenAPI spec in {len(outcome.collisions)} files. Resolve them and run Pristine SDK again:",
            file=sys.stderr,
        )

        for path in outcome.collisions:
            print(f"  {path}", file=sys.stderr)

        return 1

    # The files are written whatever problems the run found, and the exit code says whether one is as serious as `--fail-on`.
    worst = max((_LEVELS.index(diagnostic.level) for diagnostic in output.diagnostics), default=-1)

    return int(arguments.fail_on != "never" and worst >= _LEVELS.index(arguments.fail_on))


if __name__ == "__main__":
    sys.exit(main())
