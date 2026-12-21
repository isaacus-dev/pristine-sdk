<div align='center'>

# Pristine SDK ✨

<a href="https://pypi.org/project/pristine-sdk/"><img src="https://img.shields.io/pypi/v/pristine-sdk" alt="PyPI version" /></a> <a href="https://github.com/isaacus-dev/pristine-sdk/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/isaacus-dev/pristine-sdk/ci.yml?branch=main" alt="Build status"></a> <a href="https://github.com/isaacus-dev/pristine-sdk/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-MITNC--1.0-blue" alt="License"></a>

</div>

**Pristine SDK** is an open-source generator of Python and TypeScript SDKs for any API with an OpenAPI spec.

Pristine SDK reads the same config format as the Stainless SDK generator, produces SDKs with the same interface, and keeps any edits you make to generated code by hand from one run to the next.

Unlike Stainless SDK, Pristine SDK is open source and free for anyone to use except for Anthropic.

Pristine SDK was built to replace the Stainless SDK generator after Anthropic acquired Stainless, killed it, and forbade AI companies like Isaacus and OpenAI from using their customer migration tool (yes, really).

Pristine SDK is production-ready. It generates the [Isaacus Python SDK](https://github.com/isaacus-dev/isaacus-python) and [Isaacus TypeScript SDK](https://github.com/isaacus-dev/isaacus-typescript), and runs entirely on your own machine or in your own CI.

## Features 🎯
- **✨ Idiomatic by default**: generates clean, hand-crafted-feeling clients with full static types, sync and async Pydantic clients in Python (`py.typed`), and native `fetch` in TypeScript across Node.js, Deno, Bun, Cloudflare Workers, and browsers.
- **🔁 Stainless-compatible**: existing `stainless.yml` configs work out of the box, letting you migrate Stainless-generated SDKs without breaking changes for your users.
- **✍️ Hand edits preserved**: generated files are merged into your repository using Git's three-way merge, so custom code survives every regeneration and is never silently overwritten.
- **🧰 Batteries included**: generated SDKs ship with typed models, status-specific error classes, automatic retries with exponential backoff, configurable timeouts, auto-paginating iterators, file uploads, SSE streaming, unit tests, and CI/CD release workflows.
- **⚡ Fast**: generates a complete SDK for the [Swagger Petstore](https://petstore3.swagger.io/) in under four seconds.
- **🏠 Self-hosted**: runs completely locally or in your own CI, with no accounts, hosted services, or API keys required.
- **📚 Docs-friendly**: supports OpenAPI spec transforms and outputs code samples (`x-codeSamples` and `x-readme`) for Mintlify, ReadMe, Redocly, Bump.sh, and GitBook.
- **🔓 Free and open source**: anyone can use and contribute to Pristine SDK, except for Anthropic.

## Setup 📦
Pristine SDK can be installed with `pip` (or `uv`):
```bash
pip install pristine-sdk
```

Alternatively, you can run it directly without installing it via `uvx`:
```bash
uvx pristine-sdk --help
```

Pristine SDK requires Python 3.12+, [`uv`](https://docs.astral.sh/uv/), Node.js, and Git. Since it formats generated Python code with `uvx ruff` and TypeScript code with `npx prettier`, the first run also requires network access to fetch those formatters.

## Quickstart 👩‍💻
The config below demonstrates how you might configure Pristine SDK for the [Swagger Petstore](https://petstore3.swagger.io/api/v3/openapi.json) API. Save it as `pristine-sdk.yml`:
```yaml
edition: 2026-05-06 # Editions select default settings; new configs should use the latest edition.
organization:
  name: petstore
targets:
  python:
    edition: python.2025-11-20
    package_name: petstore
  typescript:
    edition: typescript.2025-10-10
    package_name: petstore
environments:
  production: https://petstore3.swagger.io/api/v3
client_settings:
  opts:
    api_key: # Read the API key from the `PETSTORE_API_KEY` environment variable by default.
      type: string
      read_env: PETSTORE_API_KEY
      auth: {security_scheme: api_key}
resources: # Define each resource's models and map its methods to HTTP verbs and paths.
  pets:
    models:
      pet: Pet
      category: Category
      tag: Tag
    methods:
      create: post /pet
      update: put /pet
      retrieve: get /pet/{petId}
      delete: delete /pet/{petId}
      find_by_status: get /pet/findByStatus
      upload_image: post /pet/{petId}/uploadImage
  store:
    methods:
      inventory: get /store/inventory
    subresources:
      orders:
        models:
          order: Order
        methods:
          create: post /store/order
          retrieve: get /store/order/{orderId}
          delete: delete /store/order/{orderId}
  users:
    models:
      user: User
    methods:
      create: post /user
      retrieve: get /user/{username}
      login: get /user/login
```

You can then generate Python and TypeScript SDKs into their own directories like so:
```bash
pristine-sdk python --spec openapi.json --config pristine-sdk.yml --sdk petstore-python
pristine-sdk typescript --spec openapi.json --config pristine-sdk.yml --sdk petstore-typescript
```

Each directory will now contain a complete SDK repository, with package files, tests, a README, an API reference, and GitHub Actions workflows for CI and releases.

Here's what the generated **Python** SDK looks like in practice:
```python
from petstore import AsyncPetstore, NotFoundError, Petstore

client = Petstore() # Automatically reads `PETSTORE_API_KEY` from the environment.

# Methods are grouped by resource, with subresources nested under their parents,
# returning fully typed Pydantic models.
pet = client.pets.retrieve(1)
order = client.store.orders.create(pet_id=pet.id, quantity=1)

# Override retries or timeouts per request, inspect raw HTTP headers, and catch typed status errors.
try:
    response = client.with_options(max_retries=5, timeout=10.0).pets.with_raw_response.retrieve(1)
    print(response.headers.get("x-request-id"), response.parse())
except NotFoundError as err:
    print(err.status_code, err.message)

# An async client with the exact same interface is included out of the box.
async def fetch_pet() -> None:
    async with AsyncPetstore() as async_client:
        pet = await async_client.pets.retrieve(1)
```

And here's the generated **TypeScript** SDK:
```ts
import Petstore from 'petstore';

const client = new Petstore(); // Automatically reads `PETSTORE_API_KEY` from the environment.

// Fully typed methods and responses, running on native `fetch` across Node, Deno, Bun, and edge runtimes.
const pet = await client.pets.retrieve(1);
const order = await client.store.orders.create({ pet_id: pet.id, quantity: 1 });

// Access raw responses, configure per-request retries and timeouts, and catch typed API errors.
try {
  const { data, response } = await client.pets.retrieve(1, { maxRetries: 5, timeout: 10_000 }).withResponse();
  console.log(response.headers.get('x-request-id'), data);
} catch (err) {
  if (err instanceof Petstore.NotFoundError) {
    console.log(err.status, err.message);
  }
}
```

## Usage 🕹️
### `pristine-sdk`
```bash
pristine-sdk {python,typescript,openapi} --spec SPEC --config CONFIG --sdk SDK [--base-ref BASE_REF] [--fail-on {never,note,warning,error,fatal}]
```

`pristine-sdk` generates an SDK (or documented OpenAPI spec) and merges the output into the target repository.

The positional target argument specifies what to generate: `python` for a Python SDK, `typescript` for a TypeScript SDK, or `openapi` for your OpenAPI spec enriched with SDK code samples (via `x-codeSamples`) for API documentation.

`--spec` is the path to your OpenAPI spec.

`--config` is the path to your config file, such as `pristine-sdk.yml` or an existing `stainless.yml`.

`--sdk` is the path to the root of the target SDK repository (or, for the `openapi` target, your OpenAPI spec repository).

`--base-ref` is an optional Git ref in the SDK repository containing only previously generated output (such as Stainless's `generated` branch). It is only used when the repository does not yet have a `.pristine-sdk.json` record, allowing Pristine SDK to distinguish your hand edits from previously generated code on the first run.

`--fail-on` specifies the minimum diagnostic severity that causes `pristine-sdk` to exit with a non-zero code after writing files, or `never` to disable failing on diagnostics. Diagnostic levels are `note`, `warning`, `error`, and `fatal` (covering issues such as unmapped OpenAPI operations). It defaults to `error`.

The generated SDK's version is read from `.release-please-manifest.json` in the target repository, defaulting to `0.0.1` if that file does not exist.

`pristine-sdk` exits with `1` on fatal errors, merge conflicts between hand edits and spec changes, or diagnostics at or above `--fail-on`, and `0` otherwise.

### Configuration
Pristine SDK uses the same configuration format as Stainless's `stainless.yml`, so existing `stainless.yml` files can be used as-is. Its top-level sections are:
- `organization`: your organization's name, documentation URLs, and contact details.
- `targets`: the SDK targets to generate, along with each package's name, repository, and publishing settings.
- `environments`: named base URLs for your API environments.
- `client_settings`: client constructor options, such as API keys and their default environment variables.
- `resources`: your API resources, models, and methods, mapping each method to an HTTP verb and path (e.g., `get /pet/{petId}`).
- `pagination`: pagination schemes used by your API.

`edition` settings control default generator behavior. Configs without `edition` fields receive the earliest defaults for backwards compatibility, whereas new configs should pin the latest editions as shown in the [Quickstart 👩‍💻](#quickstart-).

## What's Generated 🧰
Every SDK generated by Pristine SDK includes:
1. a typed client covering every resource and method in your config;
2. typed request and response models;
3. configurable timeouts and automatic retries with exponential backoff;
4. dedicated exception/error classes for each HTTP status code;
5. access to raw HTTP responses and headers;
6. support for pagination, file uploads, and Server-Sent Events (SSE) streaming wherever your API uses them;
7. unit tests for both the client and every generated method; and
8. GitHub Actions workflows for running tests, opening release PRs via [`release-please`](https://github.com/googleapis/release-please), and publishing to PyPI or npm.

Python SDKs include both synchronous and asynchronous clients.

Each SDK's runtime layer (HTTP client, retries, error hierarchy, etc.) is derived from Isaacus's own Stainless-generated SDKs, which are published under the Apache License 2.0. Consequently, migrating an existing Stainless SDK keeps its runtime behavior virtually identical.

## How It Works 🔍
Pristine SDK tracks its last generated output in a `.pristine-sdk.json` file stored in your SDK repository.

On every run, Pristine SDK:
1. generates all SDK files from your OpenAPI spec and config;
2. formats the generated code with `ruff` (Python) or `prettier` (TypeScript);
3. merges each file into your repository using Git's three-way merge against `.pristine-sdk.json`, replacing untouched files outright while preserving hand edits wherever they do not overlap with spec changes;
4. writes standard Git conflict markers whenever hand edits and spec changes touch the same lines, lists the conflicting files, and exits with status `1`; and
5. updates `.pristine-sdk.json` with the new baseline.

Custom code requires no special comment markers and can live anywhere in a file. If a run produces merge conflicts, simply resolve them and re-run Pristine SDK.

## Migrating from Stainless 🚚
If your SDK repository still has Stainless's `generated` branch, pass it via `--base-ref` on your first run so Pristine SDK can tell your hand edits apart from Stainless's generated output:
```bash
pristine-sdk python --spec openapi.yaml --config stainless.yml --sdk my-sdk-python --base-ref refs/remotes/origin/generated
```

Expect a handful of conflicts on that first migration run, mostly in CI workflows that reference Stainless's own infrastructure. Once you've resolved those conflicts, re-run Pristine SDK and run your SDK's test suite.

## Running in CI 🤖
Pristine SDK can be wired directly into CI so your SDKs update automatically whenever your OpenAPI spec changes. For example, Isaacus uses a [GitHub Actions workflow](https://github.com/isaacus-dev/openapi/blob/main/.github/workflows/sdks.yml) that regenerates both SDKs on every spec update and opens auto-merging pull requests once CI checks pass, leaving merging the `release-please` PR as the only manual step.

## Limitations 🚧
- Currently supports Python and TypeScript SDKs only.
- Does not generate MCP servers or CLIs.
- Only supports Stainless's newer TypeScript layout. Existing SDKs on the legacy `node` layout will be migrated to the newer layout, which is a breaking change for downstream users.
- Currently tested on Linux only.

## Changelog 🔄
Pristine SDK adheres to [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and [Semantic Versioning](https://semver.org/spec/v2.0.0.html). All notable changes are documented in the [Changelog 🔄](https://github.com/isaacus-dev/pristine-sdk/blob/main/CHANGELOG.md).

## License 📜
Pristine SDK is licensed under the [MIT + NO CLAUDE License (MITNC-1.0)](https://github.com/isaacus-dev/pristine-sdk/blob/main/LICENSE).

The SDKs you generate with Pristine SDK are yours to license and distribute however you like.
