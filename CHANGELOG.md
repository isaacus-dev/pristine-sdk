## Changelog 🔄
All notable changes to Pristine SDK will be documented here. This project adheres to [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.2] - 2026-12-23
### Fixed
- Pass `--registry https://registry.npmjs.org` to `npm publish` in generated TypeScript `bin/publish-npm` scripts so Yarn's `npm_config_registry` does not break npm OIDC trusted publishing.
- Bumped `uv` and `uv_build` to `0.14.0` so PyPI source distributions use PAX tar headers.

## [0.1.1] - 2026-12-21
### Added
- Explicit generated-output exception in `LICENSE` confirming generated SDKs are not subject to MITNC-1.0 Sections 1 and 2.

### Fixed
- Hardened path and symlink validation across `merge.py`, `cli.py`, `spec.py`, `python.py`, and `typescript.py` (including `.pristine-sdk.json` `marks`/`conflicts`, `.git` paths, `base_ref`, and `settings.license.extension`).
- Fixed CRLF unresolved-conflict detection in `merge.py`, triple-backtick handling in Python `code_samples()`, and malformed `targets.openapi.options.files` validation.
- Updated `actions/setup-node` to `v7.2.0` in workflows and templates, disabled command tracing around `PYPI_TOKEN` in generated `bin/publish-pypi`, and fixed the TypeScript Quickstart `petId` field name in `README.md`.

## [0.1.0] - 2026-12-21
### Added
- Initial release of Pristine SDK, which generates Python and TypeScript SDKs from an OpenAPI spec and a config in the format of Stainless's `stainless.yml`, keeps hand edits to the generated files by a three-way merge, and writes the OpenAPI spec with code samples for documentation.

[0.1.2]: https://github.com/isaacus-dev/pristine-sdk/releases/tag/v0.1.2
[0.1.1]: https://github.com/isaacus-dev/pristine-sdk/releases/tag/v0.1.1
[0.1.0]: https://github.com/isaacus-dev/pristine-sdk/releases/tag/v0.1.0
