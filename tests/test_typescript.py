"""Tests of the TypeScript target."""

import subprocess

from pathlib import Path

from pristine_sdk.typescript import _generate, _prettier, _prettier_version

import orjson

FIXTURES = Path(__file__).parent / "fixtures"
"""The fixtures. The TypeScript output is made from the same OpenAPI spec and config as the Python output."""


def test_output_for_the_isaacus_spec_is_unchanged() -> None:
    # NOTE(design): The expected files are Pristine SDK's own output for the Isaacus spec and config, at version 0.23.3, so that any change to the output is seen. They show that the output is unchanged, not that it is correct; a change that is meant is made by storing the new output.
    # NOTE(gotcha): The test formats with prettier through `npx`, so it needs Node and prettier's package, from npm's cache or the network.
    source = FIXTURES / "python-0.22.0"
    expected = orjson.loads((FIXTURES / "typescript-0.23.3" / "expected.json").read_bytes())
    output = _generate(
        (source / "spec.yaml").read_bytes(), (source / "config.yaml").read_bytes(), version="0.23.3"
    ).files

    assert sorted(output) == sorted(expected)

    for path, text in expected.items():
        assert output[path] == text, path


def test_prettier_formats_more_files_than_one_shell_argument_can_name() -> None:
    # The paths together are longer than the 131,072 bytes Linux allows the one argument by which npx passes them to a shell.
    files = {f"src/resources/{'nested/' * 6}module_{index:05}.ts": "export const a = {b:1}\n" for index in range(2500)}
    formatted = _prettier(files, version=_prettier_version(), config='{"singleQuote": true}', ignore="")

    assert sum(len(path.encode()) + 1 for path in files) > 131_072
    assert set(formatted.values()) == {"export const a = { b: 1 };\n"}


def test_features_change_the_typescript_sdk() -> None:
    features = FIXTURES / "features"
    output = _generate((features / "spec.yaml").read_bytes(), (features / "config.yaml").read_bytes())
    files = output.files
    books = files["src/resources/books.ts"]

    # Release Please writes `CHANGELOG.md`, which Pristine SDK never deletes.
    assert "CHANGELOG.md" in output.keep_files
    assert "CHANGELOG.md" not in files

    # The `naming` extension names the model, the edition is kept for TypeScript, and a schema that is not a model here is typed in place.
    assert "export interface Tome {" in books
    assert "edition: Edition;" in books
    assert "summary?: Tome.Summary;" in books

    # An item with the `typescript-use-array-suffix` extension is named after its array.
    assert "tags?: Array<Tome.TagsItem>;" in books

    # Deprecated enum values and deprecation messages reach the doc comments.
    assert "`legacy` is deprecated: Use 'pro' instead." in books
    assert "@deprecated Use `id` instead." in books

    # A `const` enum and a `useDefault` default are sent when the call leaves them out.
    assert "const { kind = 'book', copies = 3, ...body } = params;" in books

    # The `param` extension keeps the shelving parameters out of the namespace's exports.
    assert "type BookMakeParams as BookMakeParams" in books
    assert "type BookShelveParams as BookShelveParams" not in books

    # A custom resource is written by hand, and kept.
    assert "src/resources/tools.ts" not in files
    assert "src/resources/tools.ts" in output.keep_files

    # The package's constants, the multipart array format, the security policy, and an unpublished OpenAPI spec.
    assert "export const DEFAULT_SHELF = 'main';" in files["src/index.ts"]
    assert (
        "for (const entry of value) {\n      await addParts(parts, name, entry, encoding, type, false);"
        in files["src/internal/uploads.ts"]
    )
    assert "Shelf's security policy is at https://shelf.example/security." in files["SECURITY.md"]
    assert "openapi.yaml" not in files
    assert "\n  test:" in files[".github/workflows/ci.yml"]
    assert "--testPathIgnorePatterns=tests/api-resources" in files["scripts/test"]


def test_tree_shaking_makes_a_client_to_which_resources_are_added() -> None:
    features = FIXTURES / "features"
    config = (features / "config.yaml").read_bytes()
    shaking = config.replace(
        b"  typescript:\n    package_name: shelf\n",
        b"  typescript:\n    package_name: shelf\n    options:\n      enable_treeshaking: true\n",
    )
    files = _generate((features / "spec.yaml").read_bytes(), shaking).files

    assert shaking != config
    assert "export function createClient(options?: ClientOptions): TreeShakableShelf {" in files["src/tree-shakable.ts"]
    assert "withResources<const R extends Resources>(\n    resources: R,\n  )" in files["src/tree-shakable.ts"]
    assert not any("from '../client'" in text for path, text in files.items() if path.startswith("src/resources/"))
    assert (
        "import { createClient } from 'shelf/tree-shakable';\nimport { Books } from 'shelf/resources/books';\n\nconst client = createClient().withResources({\n  books: Books,\n});"
        in files["README.md"]
    )
    unshaken = _generate((features / "spec.yaml").read_bytes(), config).files["README.md"]

    assert "### Tree shaking" not in unshaken

    # Each resource has a base class with its methods alone, and a nested resource is a static getter, which a bundler can leave out with the class.
    assert "export class BaseBooks extends APIResource {" in files["src/resources/books.ts"]
    assert "export class Books extends BaseBooks {}" in files["src/resources/books.ts"]
    assert "Books, BaseBooks, type" in files["src/resources/index.ts"]
    assert "such as `BaseBooks`, with its methods but not its nested resources" in files["README.md"]

    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /shelves:
    get:
      responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {id: {type: string}}}}}}}
  /shelves/contents:
    get:
      responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {count: {type: integer}}}}}}}
"""
    nested = b"""organization: {name: shelf}
targets: {typescript: {package_name: shelf, options: {enable_treeshaking: true}}}
resources:
  shelves:
    methods: {retrieve: get /shelves}
    subresources: {contents: {methods: {retrieve: get /shelves/contents}}}
"""
    shelves = _generate(spec, nested).files["src/resources/shelves/shelves.ts"]

    assert (
        "export class Shelves extends BaseShelves {\n  static get Contents(): typeof ContentsAPI.Contents {\n    return Contents;\n  }\n\n  contents: ContentsAPI.Contents = new ContentsAPI.Contents(this._client);\n}"
        in shelves
    )
    assert "Shelves.Contents = Contents;" not in shelves
    assert "  export type Contents = ContentsAPI.Contents;" in shelves

    # The client's own methods are on the base client, which imports the types they name, but not those they name through a namespace.
    with_client = nested.replace(b"resources:\n", b"resources:\n  $client:\n    methods: {ping: get /shelves}\n")
    base = _generate(spec, with_client).files["src/base-client.ts"]
    base_without = _generate(spec, nested).files["src/base-client.ts"]

    assert "  ping(options?: RequestOptions): APIPromise<ClientPingResponse> {" in base
    assert "import { ClientPingResponse } from './resources/top-level';" in base
    assert "import { ClientPingResponse }" not in base_without


def test_readme_installs_from_jsr_where_the_sdk_publishes_there() -> None:
    features = FIXTURES / "features"
    config = (features / "config.yaml").read_bytes()
    published = config.replace(
        b"  typescript:\n    package_name: shelf\n",
        b"  typescript:\n    package_name: shelf\n    publish:\n      jsr:\n        package_name: '@shelf/sdk'\n",
    )
    readme = _generate((features / "spec.yaml").read_bytes(), published).files["README.md"]

    assert published != config
    assert "It is also published to [JSR](https://jsr.io/@shelf/sdk)" in readme
    assert "```sh\ndeno add jsr:@shelf/sdk\n```" in readme
    unpublished = _generate((features / "spec.yaml").read_bytes(), config).files["README.md"]

    assert "deno add" not in unpublished

    # A JSR package without a name of its own is published under the npm name.
    unnamed = config.replace(
        b"  typescript:\n    package_name: shelf\n",
        b"  typescript:\n    package_name: '@shelf/sdk'\n    publish:\n      jsr: true\n",
    )
    unnamed_readme = _generate((features / "spec.yaml").read_bytes(), unnamed).files["README.md"]

    assert "deno add jsr:@shelf/sdk\n" in unnamed_readme


def test_typescript_sdk_handles_awkward_schemas_and_names() -> None:
    features = FIXTURES / "features"
    files = _generate((features / "spec.yaml").read_bytes(), (features / "config.yaml").read_bytes()).files
    nodes = files["src/resources/nodes.ts"]

    # A model that refers to itself names itself, and its doc comment keeps a backslash as it is.
    assert "children?: Array<Node>;" in nodes
    assert ' * A node of a tree, whose key matches `\\d+` and whose kind is "leaf"' in nodes

    # A query parameter and a header of one name are told apart by where they go, and each is sent under the API's name.
    assert "limit_header?: string;" in nodes
    assert "const { limit, limit_header, 'X-Trace': xTrace, ...body } = params;" in nodes
    assert "limit: limit_header," in nodes

    # A Boolean header option is sent as text, a page's nested cursor from its header, and the README uploads a list of files.
    assert "'X-Beta': this.beta != null ? String(this.beta) : undefined," in files["src/client.ts"]
    assert "this.#nextCursor = response.headers.get('X-Next-Cursor');" in files["src/core/pagination.ts"]
    assert "  files: [fs.createReadStream('/path/to/file')]," in files["README.md"]


def test_a_config_naming_the_node_target_alone_produces_the_sdk_a_config_naming_the_typescript_target_does() -> None:
    spec = b"""
openapi: 3.1.0
info: {title: Shelf, version: '1'}
paths:
  /w/{workspace_id}/s/{session_id}/stop-ids:
    get:
      parameters:
        - {name: workspace_id, in: path, required: true, schema: {type: string}}
        - {name: session_id, in: path, required: true, schema: {type: string}}
        - {name: query, in: query, schema: {type: string}}
        - {name: limit, in: query, schema: {type: integer}}
      responses: {'200': {description: ok, content: {application/json: {schema: {type: object}}}}}
"""
    config = b"organization: {name: shelf}\nresources:\n  stop_ids:\n    methods:\n      list: get /w/{workspace_id}/s/{session_id}/stop-ids\n"
    older = _generate(spec, config + b"targets:\n  node: {package_name: shelf}\n")
    current = _generate(spec, config + b"targets:\n  typescript: {package_name: shelf}\n").files

    assert older.files == current
    assert all(
        path not in current for path in ("src/core.ts", "src/shims/web.ts", "src/shims/node.ts", "src/_shims/index.ts")
    )
    assert "      headers: reqHeaders,\n" in current["src/client.ts"]
    assert "body: JSON.stringify(body)," in current["src/internal/request-options.ts"]
    assert "node-fetch" not in current["package.json"] + current["src/internal/shims.ts"]
    assert "httpAgent" not in current["src/client.ts"]
    assert "Object.fromEntries(fetchOptions" not in current["src/client.ts"]

    assert "stopIDs: API.StopIDs" in current["src/client.ts"]
    assert "isRequestOptions" not in current["src/resources/stop-ids.ts"]
    assert "  list(\n    sessionID: string,\n    params: StopIDListParams,\n" in current["src/resources/stop-ids.ts"]


def test_typescript_sdk_reads_a_file_or_stream_body_into_bytes_for_a_fetch_that_cannot_send_it(tmp_path: Path) -> None:
    source = FIXTURES / "python-0.22.0"
    uploads = _generate((source / "spec.yaml").read_bytes(), (source / "config.yaml").read_bytes()).files[
        "src/internal/uploads.ts"
    ]
    start = uploads.index("const readsWebBodies")
    end = uploads.index("\n}\n", uploads.index("export async function sendableBody", start)) + 3
    script = tmp_path / "bodies.mts"

    # The first `fetch` stands for `node-fetch` 2, whose `Response` turns a body it cannot read into text. The second exposes the standard `Response`, and the third, like the standard `fetch`, exposes none.
    script.write_text(
        uploads[start:end].replace("export async function", "async function")
        + """
class Stringifying {
  constructor(body) { this.body = body; }
  async text() { return String(this.body); }
}
const legacyFetch = Object.assign(async () => new Response(), { Response: Stringifying });
const standard = Object.assign(async () => new Response(), { Response });
const plain = async () => new Response();
const stream = () => new ReadableStream({ start(controller) { controller.enqueue(new Uint8Array([7, 8])); controller.close(); } });
const results = [];
for (const fetch of [legacyFetch, standard, plain]) {
  for (const body of [new Blob([new Uint8Array([1, 2])]), stream(), 'text']) {
    const sent = await sendableBody(fetch, body);
    results.push(sent instanceof Uint8Array ? [...sent] : sent.constructor.name);
  }
}
console.log(JSON.stringify(results));
"""
    )
    output = subprocess.run(
        ["node", "--experimental-strip-types", str(script)], capture_output=True, text=True, check=True
    ).stdout

    assert orjson.loads(output) == [
        [1, 2],
        [7, 8],
        "String",
        "Blob",
        "ReadableStream",
        "String",
        "Blob",
        "ReadableStream",
        "String",
    ]


def test_the_api_tests_of_a_resource_with_nested_resources_are_in_its_folder() -> None:
    spec = b"""
openapi: 3.1.0
info: {title: Shelf, version: '1'}
paths:
  /paints:
    get:
      parameters: [{name: tags, in: query, schema: {type: array, items: {type: string}}}]
      responses: {'200': {description: ok, content: {application/json: {schema: {type: object}}}}}
  /paints/{paint_id}/coats:
    get:
      parameters: [{name: paint_id, in: path, required: true, schema: {type: string}}]
      responses: {'200': {description: ok, content: {application/json: {schema: {type: object}}}}}
  /brushes:
    get:
      responses: {'200': {description: ok, content: {application/json: {schema: {type: object}}}}}
"""
    config = b"""organization: {name: shelf}
targets:
  typescript: {package_name: shelf}
resources:
  paints:
    methods: {list: 'get /paints'}
    subresources:
      coats:
        methods: {list: 'get /paints/{paint_id}/coats'}
  brushes:
    standalone_api: true
    methods: {list: 'get /brushes'}
"""
    files = _generate(spec, config).files
    tests = sorted(path for path in files if path.startswith("tests/api-resources/"))

    # A resource with an API reference of its own has a folder for its class's file, but not for its tests.
    assert "src/resources/brushes/brushes.ts" in files
    assert tests == [
        "tests/api-resources/brushes.test.ts",
        "tests/api-resources/paints/coats.test.ts",
        "tests/api-resources/paints/paints.test.ts",
    ]

    # A query that takes an array brings the `qs` encoder, and its tests.
    assert "tests/qs.test.ts" in files
    assert "src/internal/qs/index.ts" in files


def test_a_type_keeps_the_name_of_a_global_or_sdk_type_its_file_does_not_use_as_a_type() -> None:
    spec = b"""
openapi: 3.1.0
info: {title: Shelf, version: '1'}
paths:
  /things:
    post:
      requestBody: {content: {application/json: {schema: {type: object, properties: {constructor: {type: string}}}}}}
      responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Object'}}}}}
  /things/download:
    get:
      responses: {'200': {description: ok, content: {application/octet-stream: {schema: {type: string, format: binary}}}}}
  /files:
    get:
      responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Response'}}}}}
components:
  schemas:
    Object: {type: object, properties: {id: {type: string}}}
    Error: {type: object, properties: {code: {type: string}}}
    Response: {type: object, properties: {ok: {type: boolean}}}
    Stream: {type: object, properties: {live: {type: boolean}}}
    Download: {type: object, properties: {url: {type: string}}}
"""
    config = b"""organization: {name: shelf}
targets:
  typescript: {package_name: shelf}
resources:
  things:
    models: {object: '#/components/schemas/Object', error: '#/components/schemas/Error', stream: '#/components/schemas/Stream', response: '#/components/schemas/Download'}
    methods: {create: 'post /things', download: 'get /things/download'}
  files:
    models: {response: '#/components/schemas/Response'}
    methods: {list: 'get /files'}
"""
    files = _generate(spec, config).files
    things, client = files["src/resources/things.ts"], files["src/client.ts"]

    # A type hides no value, so `Error` and `Object` keep their names beside `new Error(...)`, and the type of every object is reached through `globalThis`. No method of the file streams, so `Stream` keeps its name too.
    assert all(f"export interface {name} {{" in things for name in ("Error", "Object", "Stream"))
    assert "  constructor?: string | globalThis.Object['constructor'];\n" in things
    assert "type ObjectAPI as Object," in client
    assert "type ErrorAPI as Error," in client

    # A file whose method responds with bytes names the global `Response`, so its own type of that name is named apart; another file's keeps it.
    assert "download(options?: RequestOptions): APIPromise<Response> {" in things
    assert "export interface ResponseModel {" in things
    assert "export interface Response {" in files["src/resources/files.ts"]


def test_api_tests_name_a_resource_by_its_property_and_pass_request_options_beside_parameters_that_may_be_left_out() -> (
    None
):
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /book-shelves: {get: {parameters: [{name: limit, in: query, schema: {type: integer}}], responses: {'204': {description: none}}}}
  /book-shelves/{id}: {get: {parameters: [{name: id, in: path, required: true, schema: {type: string}}], responses: {'204': {description: none}}}}
  /book-shelves/{id}/move: {post: {parameters: [{name: id, in: path, required: true, schema: {type: string}}, {name: to, in: query, required: true, schema: {type: string}}], responses: {'204': {description: none}}}}
"""
    config = b"organization: {name: shelf}\nresources:\n  book_shelves: {methods: {list: get /book-shelves, retrieve: 'get /book-shelves/{id}', move: 'post /book-shelves/{id}/move'}}\n"
    current = _generate(spec, config).files["tests/api-resources/book-shelves.test.ts"]

    # A resource is named by the client's property, and a path parameter is not a parameter the title counts. A method whose parameters may all be left out is passed request options with them, whose unknown path fails the request, and one with required parameters is tested with all of them even where it has no others.
    assert "describe('resource bookShelves', () => {\n  test('retrieve', async () => {" in current
    assert "  test('list: request options and params are passed correctly', async () => {" in current
    assert "        { path: '/_unknown_path' },\n      ),\n    ).rejects.toThrow(Shelf.NotFoundError);" in current
    assert "test('move: only required params'" in current
    assert "test('move: required and optional params'" in current
    assert "instead of params" not in current
    assert "retrieve: request options" not in current


def test_a_body_that_may_be_left_out_keeps_the_properties_it_requires() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /files/copy:
    post:
      requestBody:
        content:
          application/json:
            schema: {type: object, required: [from, to], properties: {from: {type: string}, to: {type: string}, all: {type: boolean}}}
      responses: {'204': {description: none}}
  /files/move:
    post:
      parameters: [{name: dry, in: query, schema: {type: boolean}}]
      requestBody:
        content:
          application/json:
            schema: {type: object, required: [to], properties: {to: {type: string}}}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {files: {methods: {copy: post /files/copy, move: post /files/move}}}\n"
    files = _generate(spec, config).files
    resource = files["src/resources/files.ts"]
    tests = files["tests/api-resources/files.test.ts"]

    # The parameters, which are only the body's properties, may be left out whole, and the properties the body requires stay required.
    assert "  copy(body?: FileCopyParams | null, options?: RequestOptions): APIPromise<void> {" in resource
    assert "  from: string;\n" in resource
    assert "  all?: boolean;\n" in resource
    assert "test('copy: only required params'" in tests
    assert "client.files.copy({\n      from: 'from',\n      to: 'to',\n    });" in tests

    # Parameters that include a query parameter too may each be left out, as a call may send the query alone.
    assert "  move(params: FileMoveParams | null | undefined = {}, options?: RequestOptions)" in resource
    assert "  to?: string;\n" in resource
