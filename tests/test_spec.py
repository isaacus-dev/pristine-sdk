"""Tests of loading the OpenAPI spec and config, and of what both targets make of a spec."""

import os
import re
import ast
import sys
import tomllib
import subprocess

from typing import cast
from pathlib import Path

from pristine_sdk import python, typescript
from pristine_sdk.spec import (
    _Api,
    _load,
    _Namer,
    _Casing,
    _MockBody,
    _SpecError,
    _Diagnostic,
    _ecma_pattern,
    _resolved_uri,
    _python_pattern,
    _python_rejects,
    _MockUnknownError,
    _PYTHON_CLIENT_MEMBERS,
    _TYPESCRIPT_CLIENT_MEMBERS,
)

import orjson
import pytest

# region ### Loading the spec and config ###
# region === Settings, names, and servers ===
FIXTURE = Path(__file__).parent / "fixtures" / "features"
"""An OpenAPI spec and config that use the extensions and settings that change what each language has."""

BOOK = "#/components/schemas/Book"
"""The JSON pointer of the fixture's book schema."""


def feature_api(language: str, *, config: bytes | None = None) -> _Api:
    """Return the feature fixture loaded for a language, with another config where one is provided."""

    return _Api(
        (FIXTURE / "spec.yaml").read_bytes(), config or (FIXTURE / "config.yaml").read_bytes(), language=language
    )


def test_parses_plain_values_by_yaml_1_2() -> None:
    loaded = _load(b"a: [yes, no, on, off]\nb: 012\nc: 0o17\nd: 0x1F\ne: 1_000\nf: 2026-11-22\ng: .inf\n200: ok\n")

    assert loaded["a"] == ["yes", "no", "on", "off"]
    assert (loaded["b"], loaded["c"], loaded["d"]) == (12, 15, 31)
    assert (loaded["e"], loaded["f"]) == ("1_000", "2026-11-22")
    assert loaded["g"] == float("inf")
    assert loaded["200"] == "ok"


def test_refuses_a_mapping_that_has_a_key_twice_but_lets_a_key_replace_a_merged_one() -> None:
    for repeated in (b"a: 1\na: 2\n", b"l: [{k: 1, k: 2}]\n", b'{"a": 1, "a": 2}', b'200: x\n"200": y\n'):
        with pytest.raises(_SpecError, match="twice"):
            _load(repeated)

    assert _load(b"base: &b {x: 1, y: 2}\nuse: {<<: *b, x: 9}\n")["use"] == {"x": 9, "y": 2}


def test_custom_casings_provide_irregular_singulars() -> None:
    namer = _Namer({"person": _Casing(singular=_Casing(snake="person"), plural=_Casing(snake="people"))})

    assert namer.singular("people") == "person"
    assert namer.singular("staff_people") == "staff_person"
    assert namer.singular("boxes") == "box"
    assert namer.singular("memory_caches") == "memory_cache"
    assert namer.singular("statuses") == "status"
    assert namer.singular("cookies") == "cookie"
    assert namer.singular("shelves") == "shelf"


def test_skip_and_model_extensions_choose_each_language_models() -> None:
    python_models = {entry.name for entry in feature_api("python").models.values() if entry.path == ("books",)}
    typescript_models = {entry.name for entry in feature_api("typescript").models.values() if entry.path == ("books",)}

    assert python_models == {"book", "python_only"}
    assert typescript_models == {"book", "edition"}


def test_skipped_schema_leaves_the_language_properties_and_required() -> None:
    api = feature_api("python")
    properties, required = api.properties(api.spec.node({"$ref": BOOK}, BOOK))

    assert "edition" not in dict(properties)
    assert required == {"id", "tier"}


def test_const_and_use_default_send_a_value_the_call_leaves_out() -> None:
    api = feature_api("python")
    body = next(endpoint for endpoint in api.endpoints if endpoint.name == "create").body

    assert body is not None

    properties = dict(api.properties(body.node)[0])

    assert api.default_value(properties["kind"]) == (True, "book")
    assert api.default_value(properties["copies"]) == (True, 3)
    assert api.default_value(properties["title"]) == (False, None)


def test_param_extension_names_or_hides_the_parameters_type() -> None:
    api = feature_api("python")
    settings = {
        endpoint.name: api.params_setting(endpoint) for endpoint in api.endpoints if endpoint.path != ("nodes",)
    }

    assert settings == {"create": "BookMakeParams", "shelve": False, "list": None}


def test_warns_of_settings_without_behavior() -> None:
    assert [
        diagnostic for diagnostic in feature_api("python").diagnostics if diagnostic.code == "Config/NoBehavior"
    ] == [
        _Diagnostic(
            code="Config/NoBehavior",
            level="warning",
            message="`client_settings.response_headers` has no defined behavior, so Pristine SDK ignores it.",
            location="client_settings.response_headers",
        )
    ]


_UNCONFIGURED_SPEC = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /books: {get: {responses: {'200': {description: ok}}}}
  /shelves: {get: {responses: {'200': {description: ok}}}}
  /status: {get: {responses: {'200': {description: ok}}}}
"""
"""An OpenAPI document with two operations for which the config of `noted` names no method."""


def noted(config: bytes, language: str) -> list[str]:
    """Return the locations of the notes of operations without a method, under a config."""

    return [
        diagnostic.location
        for diagnostic in _Api(_UNCONFIGURED_SPEC, config, language=language).diagnostics
        if diagnostic.code == "Endpoint/NotConfigured" and diagnostic.level == "note"
    ]


def test_diagnostics_ignore_the_warning_of_an_operation_without_a_method() -> None:
    config = b"organization: {name: shelf}\nresources: {status: {methods: {retrieve: get /status}}}\n"
    ignore = b"diagnostics:\n  ignored:\n    Endpoint/NotConfigured: %s\n"

    assert noted(config, "python") == ["get /books", "get /shelves"]
    assert noted(config + ignore % b"true", "python") == []

    # An entry that is a location, or has one, ignores that operation, and one with a target ignores every operation for that language.
    located = config + ignore % b"[{location: GET /books, reason: internal}]"
    as_list = config + ignore % b"['get  /shelves']"
    targeted = config + ignore % b"[{target: node, reason: browser only}]"

    assert noted(located, "typescript") == ["get /shelves"]
    assert noted(as_list, "python") == ["get /books"]
    assert noted(targeted, "typescript") == []
    assert noted(targeted, "python") == ["get /books", "get /shelves"]


def test_rejects_an_unknown_multipart_array_format_and_a_constant_that_is_not_a_name() -> None:
    base = (FIXTURE / "config.yaml").read_bytes()

    with pytest.raises(ValueError, match="array_format"):
        feature_api(
            "python", config=base.replace(b"array_format: repeat", b"array_format: pipes")
        ).multipart_array_format()

    with pytest.raises(ValueError, match="not a name"):
        feature_api("python", config=base.replace(b"DEFAULT_SHELF:", b"default-shelf:")).package_constants()

    # A word that Python or JavaScript keeps for itself is not a name either.
    for word in (b"default", b"lambda"):
        with pytest.raises(ValueError, match="not a name"):
            feature_api("python", config=base.replace(b"DEFAULT_SHELF:", word + b":")).package_constants()


def test_rejects_names_that_the_produced_code_cannot_use() -> None:
    spec = (FIXTURE / "spec.yaml").read_bytes()
    base = (FIXTURE / "config.yaml").read_bytes()
    python_target = b"package_name: shelf\n  typescript"
    python_cases = [
        (b"package_name: my shelf\n  typescript", "not a name Python can import"),
        (b"package_name: class\n  typescript", "not a name Python can import"),
        (b"package_name: shelf\n    project_name: my shelf\n  typescript", "not a name PyPI allows"),
        (
            b"package_name: shelf\n    options: {websockets_extra_name: live feed}\n  typescript",
            "not the name of an extra",
        ),
    ]

    for new, message in python_cases:
        with pytest.raises(ValueError, match=message):
            python._generate(spec, base.replace(python_target, new, 1))

    # The example client's name and the parameter that asks a method to stream are checked for both languages.
    shared_cases = [
        (b"client_settings:\n", b"client_settings:\n  default_client_example_name: my client\n", "not a variable name"),
        (b"client_settings:\n", b"client_settings:\n  default_client_example_name: new\n", "not a variable name"),
        (
            b"create: post /books\n",
            b"create: {endpoint: post /books, streaming: {param_discriminator: stream}}\n",
            "neither a parameter of post /books nor a property of its request body",
        ),
        (
            b"create: post /books\n",
            b"create: {endpoint: post /books, docs: {response_property: true}}\n",
            "the name of a property or `false`",
        ),
    ]

    for generate in (python._generate, typescript._generate):
        for old, new, message in shared_cases:
            with pytest.raises(ValueError, match=message):
                generate(spec, base.replace(old, new, 1))


def test_python_refuses_resource_and_method_names_its_classes_and_client_module_cannot_use() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /x:
    get:
      responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {v: {type: string}}}}}}}
"""
    config = b"organization: {name: shelf}\nresources:\n  %s: {methods: {%s: get /x, retrieve: get /x}}\n"

    # A keyword, a decorator of the SDK's classes, or a name the client's module imports would break the Python SDK, but not the TypeScript one.
    for resource, message in (
        (b"import", "Python keyword or of a decorator"),
        (b"cached_property", "Python keyword or of a decorator"),
        (b"os", "names of what the Python client's module imports"),
        (b"to_raw_response_wrapper", "names of what the Python client's module imports"),
    ):
        with pytest.raises(ValueError, match=message):
            python._generate(spec, config % (resource, b"list"))

        typescript._generate(spec, config % (resource, b"list"))

    # A method named `omit` would replace the default of the methods after it.
    for method in (b"overload", b"omit", b"typing_extensions"):
        output = python._generate(spec, config % (b"books", method))
        resource = output.files["src/shelf/resources/books.py"]

        assert f"def {method.decode()}(" not in resource
        assert "def retrieve(" in resource
        assert any(diagnostic.code == "Method/NameNotValid" for diagnostic in output.diagnostics)

    # The client's class uses `property` and `override`, which a resource's class does not, so only a resource's method may have those names.
    for method in (b"override", b"property"):
        resource = python._generate(spec, config % (b"books", method)).files["src/shelf/resources/books.py"]
        client = python._generate(spec, config % (b"$client", method))

        assert f"    def {method.decode()}(" in resource
        assert not any(f"    def {method.decode()}(" in text for text in client.files.values())
        assert any(diagnostic.code == "Method/NameNotValid" for diagnostic in client.diagnostics)

        with pytest.raises(ValueError, match="Python keyword or of a decorator"):
            python._generate(spec, config % (method, b"list"))

    # The response views take a resource named `self` under another name.
    resource = python._generate(spec, config % (b"self", b"list")).files["src/shelf/resources/self.py"]

    assert "    def __init__(self, self_: SelfResource) -> None:\n        self._self_ = self_\n" in resource


def test_examples_print_the_response_property_a_method_names() -> None:
    spec = (FIXTURE / "spec.yaml").read_bytes()
    base = (FIXTURE / "config.yaml").read_bytes()

    cases = [
        (python._generate, b"tier", "print(volume.tier)\n"),
        (typescript._generate, b"tier", "console.log(tome.tier);"),
        (python._generate, b"false", "print(volume)\n"),
        (typescript._generate, b"false", "console.log(tome);"),
    ]

    for generate, setting, shown in cases:
        config = base.replace(
            b"create: post /books\n", b"create: {endpoint: post /books, docs: {response_property: %s}}\n" % setting, 1
        )

        assert shown in generate(spec, config).files["README.md"]

    # A property the response does not have is reported, and the examples print the first property instead.
    unknown = base.replace(
        b"create: post /books\n", b"create: {endpoint: post /books, docs: {response_property: title}}\n", 1
    )
    api = _Api(spec, unknown, language="python")

    assert "ReadmeExample/UnknownResponseProperty" in {diagnostic.code for diagnostic in api.diagnostics}
    assert "print(volume.id)" in python._generate(spec, unknown).files["README.md"]

    event = b"post: {requestBody: {content: {application/json: {schema: {type: object, properties: {%s: {type: string}}}}}}, responses: {'200': {description: ok}}}"
    head = b"openapi: 3.1.0\ninfo: {title: Shelf, version: 1.0.0}\npaths: {/ping: {get: {responses: {'200': {description: ok}}}}}\nwebhooks:\n"
    spec = head + b"  book.deleted: {" + event % b"id" + b"}\n  book_deleted: {" + event % b"x" + b"}\n"
    config = b"organization: {name: shelf}\nresources:\n  hooks:\n    methods:\n      unwrap: {type: webhook_unwrap}\n"

    with pytest.raises(ValueError, match="same type name as the event book.deleted"):
        _Api(spec, config, language="python")

    # Two top-level resources keep their Python types in one folder, so their events may not share a type name either.
    apart = b"organization: {name: shelf}\nresources:\n  $client: {methods: {ping: get /ping}}\n  a:\n    methods:\n      unwrap: {type: webhook_unwrap, event_types: {book.deleted: book.deleted}}\n  b:\n    methods:\n      unwrap: {type: webhook_unwrap, event_types: {book_deleted: book_deleted}}\n"

    with pytest.raises(ValueError, match="same type name as another webhook method's event"):
        python._generate(spec, apart)


def test_resolves_a_relative_server_url_to_one_the_sdks_can_send_to() -> None:
    config = b"organization: {name: shelf}\nresources: {a: {methods: {list: get /a, other: get /b}}}\n"
    cases = {
        "/api": ("http://localhost/api", "Environment/RelativeURL"),
        "//shelf.test/api": ("https://shelf.test/api", "Environment/ProtocolRelativeURL"),
        "{scheme}://shelf.test": ("{scheme}://shelf.test", None),
    }
    specs = {
        url: (
            "openapi: 3.1.0\ninfo: {title: Shelf, version: 1.0.0}\n"
            f"servers: [{{url: '{url}', variables: {{scheme: {{default: https}}}}}}]\n"
            "paths:\n  /a: {get: {responses: {'204': {description: none}}}}\n"
            "  /b: {get: {servers: [{url: '//cdn.shelf.test/x'}], responses: {'204': {description: none}}}}\n"
        ).encode()
        for url in cases
    }

    for url, (resolved, code) in cases.items():
        spec = specs[url]
        api = _Api(spec, config, language="python")

        # The first server is the client's environment, taken as a URL the SDKs can send to, and an operation's protocol-relative server is taken as HTTPS.
        assert api.config.environments == {"production": resolved}
        assert [diagnostic.code for diagnostic in api.diagnostics if diagnostic.code.startswith("Environment/")] == (
            [code] if code else []
        )
        assert '"https://cdn.shelf.test/x/b"' in python._generate(spec, config).files["src/shelf/resources/a.py"]

    # An operation's own server is sent to only where the client chose its base URL, so that a base URL the caller passes reaches every method, and a copy of the client chooses again.
    spec = specs["{scheme}://shelf.test"]
    files = python._generate(spec, config).files
    resource_ts = typescript._generate(spec, config).files["src/resources/a.ts"]

    assert (
        '("https://cdn.shelf.test/x/b" if self._client._base_url_chosen else "/b"),'
        in files["src/shelf/resources/a.py"]
    )
    assert (
        'self._base_url_chosen = base_url is None and os.environ.get("SHELF_BASE_URL") is None'
        in files["src/shelf/_client.py"]
    )
    assert "base_url=base_url or (None if self._base_url_chosen else self.base_url)," in files["src/shelf/_client.py"]
    assert "defaultBaseURL: 'https://cdn.shelf.test/x'," in resource_ts


def test_typescript_unwraps_a_signed_webhook_from_its_headers_passed_apart_or_with_its_key() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths: {/a: {get: {responses: {'204': {description: none}}}}}
webhooks: {book.created: {post: {requestBody: {content: {application/json: {schema: {type: object}}}}, responses: {'200': {description: ok}}}}}
"""
    config = b"organization: {name: shelf}\nclient_settings: {opts: {webhook_key: {type: string, nullable: true}}}\nresources: {hooks: {methods: {list: get /a, unwrap: {type: webhook_unwrap, webhook_key_opt: webhook_key}}}}\n"
    resource = typescript._generate(spec, config).files["src/resources/hooks.ts"]

    # A call may pass the headers and the key apart, or together as `{ headers, key }`, which is told from headers by its `headers` property containing headers, where the values of a header named `headers` are strings.
    assert (
        "  unwrap(\n    body: string,\n    options: { headers: HeadersLike; key?: string | Uint8Array | null },\n  ): UnwrapWebhookEvent;\n"
        in resource
    )
    assert (
        "  unwrap(body: string, headers: HeadersLike, key?: string | Uint8Array | null): UnwrapWebhookEvent;\n"
        in resource
    )
    assert "      !(Array.isArray(inner) && inner.every((value) => typeof value === 'string'));\n" in resource
    assert "    const secret = (both ? passed?.key : key) ?? this._client.webhookKey;\n" in resource
    assert resource.count("Verifies that a webhook payload was signed with the webhook key, then parses it.") == 2


def test_both_targets_type_a_union_that_contains_itself_and_refuse_names_that_clash() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Json:
      anyOf:
        - type: string
        - type: array
          items: {$ref: "#/components/schemas/Json"}
    Ping:
      oneOf:
        - {type: object, required: [type], properties: {type: {type: string, const: session.update}}}
        - {type: object, required: [type], properties: {type: {type: string, const: session.update.done}}}
      discriminator: {propertyName: type}
    Node: {type: object, required: [role], properties: {role: {type: string}, children: {type: array, items: {$ref: "#/components/schemas/Node"}}, links: {type: object, additionalProperties: {$ref: "#/components/schemas/Node"}}, either: {oneOf: [{$ref: "#/components/schemas/Node"}, {type: string}]}}}
paths:
  /json: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {$ref: "#/components/schemas/Json"}}}}}}}
  /tree: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {tree: {allOf: [{$ref: "#/components/schemas/Node"}, {type: object}]}}}}}}}}}
  /document: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {text: {type: string}}}}}}}}}
  /documents: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {texts: {type: string}}}}}}}}}
"""
    config = (
        b"organization: {name: shelf}\nresources:\n  json:\n    methods:\n      get: get /json\n      tree: get /tree\n"
    )

    # A union that contains itself without being a model is typed `object` or `unknown` where it recurs, as a Python type alias cannot name itself as its module loads.
    python_files = python._generate(spec, config).files
    typescript_files = typescript._generate(spec, config).files

    assert (
        "JsonGetResponse: TypeAlias = Union[str, List[object]]" in python_files["src/shelf/types/json_get_response.py"]
    )
    assert "export type JsonGetResponse = string | Array<unknown>;" in typescript_files["src/resources/json.ts"]

    # An array, map, or union that contains an object that contains it again names that object's class there, also where an object outside it met the array first. A later class of the same schema, such as `TreeLinks`, names the first class, `TreeChild`, inside it.
    tree = python_files["src/shelf/types/json_tree_response.py"]

    assert "class TreeChild(BaseModel):\n    role: str\n\n    children: Optional[List[TreeChild]] = None\n" in tree
    assert (
        "class TreeLinks(BaseModel):\n    role: str\n\n    children: Optional[List[TreeChild]] = None\n\n    either: Union[TreeChild, str, None] = None\n\n    links: Optional[Dict[str, TreeChild]] = None\n"
        in tree
    )
    assert "    either: Optional[TreeEither] = None\n" in tree
    assert "TreeEither: TypeAlias = Union[TreeEitherNode, str]\n" in tree
    assert "object" not in tree.replace("BaseModel", "")

    assert "    children?: Array<Tree.Child>;\n\n" in typescript_files["src/resources/json.ts"]
    assert "      children?: Array<Child>;\n" in typescript_files["src/resources/json.ts"]
    tree_types = typescript_files["src/resources/json.ts"].split("export interface JsonTreeResponse", 1)[1]

    assert "unknown" not in tree_types

    # Webhook methods of one name in resources whose types the client keeps apart are sound, and ones the OpenAPI document has no `webhooks` for are reported and left out.
    hooks = b"  a: {subresources: {x: {methods: {unwrap: {type: webhook_unwrap}}}}}\n  b: {subresources: {y: {methods: {unwrap: {type: webhook_unwrap}}}}}\n"
    event = b"webhooks: {book.created: {post: {requestBody: {content: {application/json: {schema: {type: object}}}}, responses: {'200': {description: ok}}}}}\n"
    sound = python._generate(spec + event, config + hooks).files
    sound_ts = typescript._generate(spec + event, config + hooks).files
    missing = python._generate(spec, config + hooks)

    assert "src/shelf/types/a/unwrap_webhook_event.py" in sound
    assert "src/shelf/types/b/unwrap_webhook_event.py" in sound
    assert "src/resources/b/y.ts" in sound_ts
    assert "src/shelf/types/a/unwrap_webhook_event.py" not in missing.files
    assert "Webhook/OASWebhooksMissing" in {diagnostic.code for diagnostic in missing.diagnostics}

    # Two responses whose types would share a name, two websocket helpers of one name, a header without a value, and a resource named like the one it is under are refused.
    clashes = {
        "Two types would be generated|both export a type named DocumentGetResponse": b"  document: {methods: {get: get /document}}\n  documents: {methods: {get: get /documents}}\n",
        "two helpers named update": b"  feed:\n    methods:\n      connect: {type: websocket, path: /feed, client_event_schema_uri: '#/components/schemas/Ping', server_event_schema_uri: '#/components/schemas/Ping', event_name_separator: .}\n",
        "header value None": b"    default_request_options: {headers: {X-Flag: null}}\n",
        "the name of the resource it is under": b"  users: {subresources: {users: {methods: {list: get /document}}}}\n",
        "a file the TypeScript SDK keeps for itself, `index.ts`": b"  search: {subresources: {index: {methods: {list: get /document}}}}\n",
        "a file the TypeScript SDK keeps for itself, `shared.ts`": b"  shared: {methods: {list: get /document}}\n",
    }

    for message, extra in clashes.items():
        for target in (python, typescript):
            with pytest.raises(ValueError, match=message):
                target._generate(spec, config + extra)

    # The client's own methods name their types as they are, so one named like something `client.ts` binds is refused.
    with pytest.raises(ValueError, match="The client's own type Errors"):
        typescript._generate(spec, config + b"  $client: {models: {errors: '#/components/schemas/Json'}}\n")


def _union_chain(depth: int, *, properties: str = "{value: {$ref: '#/components/schemas/U0'}}") -> bytes:
    """Return a spec whose body has a chain of unions, each a list or a map of the next, ending in an object."""

    schemas = "".join(
        f"    U{level}: {{oneOf: [{{type: array, items: {{$ref: '#/components/schemas/U{level + 1}'}}}}, {{type: object, additionalProperties: {{$ref: '#/components/schemas/U{level + 1}'}}}}]}}\n"
        for level in range(depth)
    )

    return f"""openapi: 3.1.0
info: {{title: Shelf, version: 1.0.0}}
components:
  schemas:
{schemas}    U{depth}: {{type: object, properties: {{id: {{type: string}}}}}}
paths:
  /things: {{post: {{requestBody: {{content: {{application/json: {{schema: {{type: object, properties: {properties}}}}}}}}}, responses: {{'204': {{description: none}}}}}}}}
""".encode()


def test_both_targets_alias_a_union_a_type_would_contain_more_than_once_where_it_contains_another_union() -> None:
    config = b"organization: {name: shelf}\nresources:\n  things:\n    methods:\n      create: post /things\n"

    # `U1` would appear twice inside the type of `value`, and contains `U2`, so it is an alias named after its first place. `U2` contains no union, so it stays in place twice inside the alias.
    python_params = python._generate(_union_chain(3), config).files["src/shelf/types/thing_create_params.py"]
    typescript_things = typescript._generate(_union_chain(3), config).files["src/resources/things.ts"]

    assert "    value: Union[Iterable[ValueUnionMember0], Dict[str, ValueUnionMember0]]\n" in python_params
    assert python_params.count(": TypeAlias = ") == 1
    assert (
        "ValueUnionMember0: TypeAlias = Union[\n    Iterable[\n        Union[Iterable[ValueUnionMember0UnionMember0UnionMember0]"
        in python_params
    )
    assert (
        "  value?: Array<ThingCreateParams.UnionMember0> | { [key: string]: ThingCreateParams.UnionMember0 };\n"
        in typescript_things
    )
    assert typescript_things.count("export type ") == 1
    assert "  export type UnionMember0 =\n    | Array<Array<ThingCreateParams.UnionMember02>" in typescript_things

    # A union that would appear twice but contains no union, and one that two properties each contain once, stay in place.
    in_place = {
        "a union containing no union": _union_chain(2),
        "a union in two properties": _union_chain(
            3,
            properties="{first: {$ref: '#/components/schemas/U1'}, second: {$ref: '#/components/schemas/U1'}}",
        ),
    }

    for spec in in_place.values():
        assert ": TypeAlias = " not in python._generate(spec, config).files["src/shelf/types/thing_create_params.py"]
        assert "export type " not in typescript._generate(spec, config).files["src/resources/things.ts"]

    # A longer chain is written once per union, so its types grow with the chain, not twice with each union in it.
    for target, path in ((python, "src/shelf/types/thing_create_params.py"), (typescript, "src/resources/things.ts")):
        short = len(target._generate(_union_chain(10), config).files[path])
        long = len(target._generate(_union_chain(20), config).files[path])

        assert long < 4 * short


def test_the_earlier_normalizer_documents_a_reference_by_the_schema_it_reaches() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Leaf: {type: object, description: Generic leaf., properties: {x: {type: string}}}
paths:
  /a:
    get:
      responses:
        '200': {description: ok, content: {application/json: {schema: {type: object, properties: {leaf: {$ref: '#/components/schemas/Leaf', description: Specific leaf.}}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {list: get /a}}}\n"

    # The earlier normalizer is the default before the 2026-05-06 edition, and `settings.normalizer` chooses either.
    for extra, text in [
        (b"", "Generic leaf."),
        (b"edition: 2026-05-06\n", "Specific leaf."),
        (b"edition: 2026-05-06\nsettings: {normalizer: v1}\n", "Generic leaf."),
        (b"settings: {normalizer: v2}\n", "Specific leaf."),
    ]:
        python_types = python._generate(spec, config + extra).files["src/shelf/types/thing_list_response.py"]
        typescript_types = typescript._generate(spec, config + extra).files["src/resources/things.ts"]

        other_text = "Specific leaf." if text == "Generic leaf." else "Generic leaf."

        assert text in python_types, extra
        assert text in typescript_types, extra
        assert other_text not in python_types, extra
        assert other_text not in typescript_types, extra

    with pytest.raises(ValueError, match="normalizer"):
        python._generate(spec, config + b"settings: {normalizer: v3}\n")


def test_the_spec_is_kept_where_the_config_uploads_it_and_publishing_follows_publish_packages(tmp_path: Path) -> None:
    spec = b"openapi: 3.1.0\ninfo: {title: Shelf, version: 1.0.0}\npaths: {/a: {get: {responses: {'204': {description: none}}}}}\n"
    config = b"organization: {name: shelf}\nresources: {things: {methods: {list: get /a}}}\n"

    # The SDK keeps the OpenAPI document unless the config keeps it private, whether or not it runs the mock tests.
    for target in (python, typescript):
        without_mock_tests = target._generate(spec, config + b"settings: {disable_mock_tests: true}\n").files
        private = target._generate(spec, config.replace(b"{name: shelf}", b"{name: shelf, upload_spec: false}")).files

        assert "openapi.yaml" in without_mock_tests
        assert "openapi.yaml" not in private

    # Without `publish_packages`, a release publishes nothing, and the publish workflow runs only when it is run by hand.
    for target, workflow in ((python, "publish-pypi"), (typescript, "publish-npm")):
        for flag, triggers in ((b"true", {"workflow_dispatch", "release"}), (b"false", {"workflow_dispatch"})):
            files = target._generate(spec, config + b"codeflow: {publish_packages: %s}\n" % flag).files
            publish = _load(files[f".github/workflows/{workflow}.yml"].encode())
            release = cast("dict[str, dict[str, object]]", _load(files[".github/workflows/release.yml"].encode()))

            assert set(cast("dict[str, object]", publish["on"])) == triggers
            assert set(release["jobs"]) == {"release"}
            assert "token: ${{ secrets.SDK_WRITE_TOKEN }}" in files[".github/workflows/release.yml"]

    # The npm workflow passes the publish script JSON that it parses, for any path.
    files = typescript._generate(spec, config).files
    jobs = cast(
        "dict[str, dict[str, list[dict[str, str]]]]", _load(files[".github/workflows/publish-npm.yml"].encode())["jobs"]
    )
    run = next(step["run"] for step in jobs["publish"]["steps"] if step.get("name") == "Publish to NPM")
    stand_in = "node -e 'console.log(JSON.parse(JSON.parse(process.argv[1]).paths_released)[0])'"

    for path, expected in (
        ("", "."),
        (".", "."),
        ("packages/extra", "packages/extra"),
        ('it\'s "x"\\y', 'it\'s "x"\\y'),
    ):
        stdout = subprocess.run(
            ["bash", "-c", run.replace("yarn tsn scripts/publish-packages.ts", stand_in)],
            env={"PATH": os.environ["PATH"], "INPUT_PATH": path},
            capture_output=True,
            text=True,
            check=True,
        ).stdout

        assert stdout == expected + "\n"

    # A reviewer, release asset, or release branch is the text the config provides, whatever it contains, though YAML treats some characters as line breaks.
    config += b'codeflow: {reviewers: ["o\'brien #x", "a\\nb\\Lc"]}\n'
    config = config.replace(
        b"organization: {name: shelf}\n",
        b'organization: {name: shelf}\ntargets: {python: {publish: {release: {branch: "yes: \\L#"}, github: {release_assets: [{path: "dist/it\'s #1.tgz", name: a b}]}}}}\n',
    )
    files = python._generate(spec, config).files
    release = cast(
        "dict[str, dict[str, dict[str, list[dict[str, dict[str, str]]]]]]",
        _load(files[".github/workflows/release.yml"].encode()),
    )

    assert release["jobs"]["release"]["steps"][0]["with"]["target-branch"] == "yes: \N{LINE SEPARATOR}#"

    gh = tmp_path / "gh"
    gh.write_text('#!/bin/sh\nfor a in "$@"; do printf "[%s]" "$a"; done\n')
    gh.chmod(0o755)

    for workflow, name, expected in (
        (
            "release",
            "Request reviews of the release pull request",
            "[pr][edit][3][--repo][o/r][--add-reviewer][o'brien #x][--add-reviewer][a\nb\N{LINE SEPARATOR}c]",
        ),
        ("publish-pypi", "Upload release assets", "[release][upload][v1][dist/it's #1.tgz#a b][--clobber]"),
    ):
        jobs = cast(
            "dict[str, dict[str, list[dict[str, str]]]]",
            _load(files[f".github/workflows/{workflow}.yml"].encode())["jobs"],
        )
        run = next(step["run"] for job in jobs.values() for step in job.get("steps", []) if step.get("name") == name)
        stdout = subprocess.run(
            ["bash", "-c", run],
            env={"PATH": f"{tmp_path}:{os.environ['PATH']}", "TAG": "v1", "NUMBER": "3", "GITHUB_REPOSITORY": "o/r"},
            capture_output=True,
            text=True,
            check=True,
        ).stdout

        assert stdout == expected

    # No command argument can contain a NUL character, so a reviewer with one is refused.
    with pytest.raises(ValueError, match="NUL character"):
        python._generate(spec, config.replace(b"a\\nb\\Lc", b"a\\0b"))


def test_secret_names_and_package_metadata_follow_their_own_rules_for_any_config_text() -> None:
    spec = b"openapi: 3.1.0\ninfo: {title: Shelf, version: 1.0.0}\npaths: {/a: {get: {responses: {'204': {description: none}}}}}\n"
    base = b"organization: {name: shelf}\nresources: {things: {methods: {list: get /a}}}\n"

    # A secret's name cannot start with a digit, so where the prefix of the environment variables does, the workflows use the secret without it.
    for target, workflow, token in ((python, "publish-pypi", "PYPI_TOKEN"), (typescript, "publish-npm", "NPM_TOKEN")):
        for extra, expected in (
            (b"", f"{token}: ${{{{ secrets.SHELF_{token} || secrets.{token} }}}}"),
            (b"client_settings: {default_env_prefix: 3shelf}\n", f"{token}: ${{{{ secrets.{token} }}}}"),
        ):
            files = target._generate(spec, base + extra).files

            for name in (workflow, "release-doctor"):
                assert expected in files[f".github/workflows/{name}.yml"], (name, extra)

    # The package metadata has the contact, license, and classifier as the config sets them.
    contact, license_name, classifier = 'o"b\\r\x7fien\t@x.test', 'LicenseRef-"Q\\\x7f', 'License :: "Other" \\ x'
    quoted = [orjson.dumps(text).replace(b"\x7f", b"\\x7f") for text in (contact, license_name, classifier)]
    metadata = (
        b"organization: {name: shelf, contact: %s}\n" % quoted[0]
        + b"settings: {license: {name: %s, contents: text}, python: {license_classifier: %s}}\n"
        % (quoted[1], quoted[2])
        + b"resources: {things: {methods: {list: get /a}}}\n"
    )
    project = tomllib.loads(python._generate(spec, metadata).files["pyproject.toml"])["project"]
    package = orjson.loads(typescript._generate(spec, metadata).files["package.json"])

    assert project["license"] == license_name
    assert project["authors"][0]["email"] == contact
    assert classifier in project["classifiers"]
    assert package["license"] == license_name
    assert package["author"] == f"Shelf <{contact}>"


# endregion


# region === Headers and streams ===
def test_both_targets_send_header_arguments_in_the_default_header_style() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /tags:
    get:
      parameters:
        - {name: shelf_id, in: query, required: true, schema: {type: string, default: s0, x-pristine-sdk-useDefault: true}}
        - {name: X-Tags, in: header, schema: {type: array, items: {type: string}}}
        - {name: X-Labels, in: header, schema: {type: object, additionalProperties: {type: string}}}
        - {name: X-Since, in: header, schema: {type: string, format: date-time}}
        - {name: X-Flag, in: header, required: true, schema: {type: boolean}}
        - {name: X-Note, in: header, schema: {type: [string, 'null']}}
        - {name: X-When, in: header, schema: {oneOf: [{type: string, format: date-time}, {type: integer}]}}
        - {name: X-Owner, in: header, schema: {type: object, properties: {max-age: {type: integer}}}}
      responses: {'200': {description: ok}}
  /ping:
    get:
      parameters: [{name: X-Count, in: header, required: true, schema: {type: integer}}]
      responses: {'200': {description: ok}}
"""
    config = b"""organization: {name: shelf}
client_settings:
  opts:
    shelf_id: {type: string, nullable: true, send_as_query_param: shelf_id}
resources:
  $client:
    methods:
      ping: get /ping
  documents:
    methods:
      tags: {endpoint: get /tags, positional_params: [shelf_id]}
"""
    files = python._generate(spec, config).files
    methods = files["src/shelf/resources/documents.py"]
    sources = typescript._generate(spec, config).files
    resource = sources["src/resources/documents.ts"]

    # A header that is not a string is serialized by each SDK's own function, which a resource and the client import, and one the call leaves out is not sent. A header that may be null is optional instead, as null would send an empty header.
    assert "from .._base_client import header_text, make_request_options" in methods
    assert "    header_text,\n" in files["src/shelf/_client.py"]
    assert "def header_text(value: object, *, explode: bool = False) -> str:" in files["src/shelf/_base_client.py"]
    assert "import { buildHeaders, headerText } from '../internal/headers';" in resource
    assert "buildHeaders, headerText } from './internal/headers';" in sources["src/client.ts"]
    assert "export const headerText" in sources["src/internal/headers.ts"]

    for header in ("tags", "labels", "since", "when", "owner"):
        assert f'"X-{header.capitalize()}": header_text(maybe_transform(x_{header}, ' in methods

    for header in ("Tags", "Labels", "When", "Owner", "Flag"):
        assert f"'X-{header}': x{header} != null ? headerText(x{header}) : undefined," in resource

    assert '"X-Flag": header_text(x_flag),' in methods
    assert '"X-Note": x_note if is_given(x_note) else not_given,' in methods
    assert "x_note: str | Omit = omit," in methods
    assert "'X-Note': xNote," in resource
    assert "'X-Note'?: string;" in resource
    assert "'X-Since': xSince," in resource
    assert '"X-Count": header_text(x_count),' in files["src/shelf/_client.py"]
    assert "{ 'X-Count': xCount != null ? headerText(xCount) : undefined }," in sources["src/client.ts"]

    # An object's properties are sent by their API names, to which Python's transform renames them and which TypeScript's keys already are.
    assert '"X-Owner": header_text(maybe_transform(x_owner, document_tags_params.XOwner))' in methods
    assert 'max_age: Annotated[int, PropertyInfo(alias="max-age")]' in files["src/shelf/types/document_tags_params.py"]
    assert "'max-age'?: number;" in resource

    # A positional parameter a client option fills is filled in both targets, else sent as its default, and Python's docstring says so.
    assert 'shelf_id = self._client.shelf_id if self._client.shelf_id is not None else "s0"' in methods
    assert "shelf_id: Where the call leaves it out or passes `None`, the client's `shelf_id` is sent," in methods
    assert "shelf_id = this._client.shelfID ?? 's0'," in resource

    # A resource written by hand is not produced, so a header of its own does not bring in either function.
    spec = spec.replace(b"required: true, schema: {type: integer}}]", b"required: true, schema: {type: string}}]")
    config = config.replace(b"  documents:\n", b"  documents:\n    custom: true\n")
    files = python._generate(spec, config).files
    sources = typescript._generate(spec, config).files

    assert "def header_text" not in files["src/shelf/_base_client.py"]
    assert "headerText" not in sources["src/internal/headers.ts"]
    assert "headerText" not in sources["src/client.ts"]


def test_both_targets_serialize_a_header_value_as_the_same_text(tmp_path: Path) -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /ping:
    get:
      parameters: [{name: X-Count, in: header, required: true, schema: {type: integer}}]
      responses: {'200': {description: ok}}
"""
    config = b"organization: {name: shelf}\nresources: {$client: {methods: {ping: get /ping}}}\n"

    # Each value is shown in Python, in JavaScript, and as the text both functions must return.
    cases = [
        ("None", "null", ""),
        ("True", "true", "true"),
        ("7", "7", "7"),
        ("123.0", "123.0", "123"),
        ("1.5", "1.5", "1.5"),
        ("1e-6", "1e-6", "0.000001"),
        ("1e-7", "1e-7", "1e-7"),
        ("1e20", "1e20", "100000000000000000000"),
        ("1e21", "1e21", "1e+21"),
        ("float('nan')", "NaN", "NaN"),
        ("float('-inf')", "-Infinity", "-Infinity"),
        ("-0.0", "-0", "0"),
        ("'a,b'", "'a,b'", "a,b"),
        ("[1, [2, 'x']]", "[1, [2, 'x']]", "1,2,x"),
        ("{'a': 1, 'b': False}", "{a: 1, b: false}", "a,1,b,false"),
        ("b'\\xef\\xbb\\xbfhi'", "new Uint8Array([0xef, 0xbb, 0xbf, 0x68, 0x69])", "hi"),
    ]

    # Each function runs on its own in a script, so that neither needs its SDK's dependencies.
    source = python._generate(spec, config).files["src/shelf/_base_client.py"]
    function = next(
        node for node in ast.parse(source).body if isinstance(node, ast.FunctionDef) and node.name == "header_text"
    )
    script = tmp_path / "header.py"
    script.write_text(
        "from typing import cast\nfrom collections.abc import Iterable, Mapping\n\nimport orjson\n\n"
        + f"{ast.get_source_segment(source, function)}\n\n"
        + f"print(orjson.dumps([header_text(value) for value in [{', '.join(code for code, _, _ in cases)}]]).decode())\n"
    )
    stdout = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, check=True).stdout

    assert orjson.loads(stdout) == [text for _, _, text in cases]

    # NOTE(gotcha): Node strips the TypeScript function's types, so the test needs Node 22.6 or later.
    headers = typescript._generate(spec, config).files["src/internal/headers.ts"]
    start = headers.index("export const headerText")
    script = tmp_path / "header.mts"
    script.write_text(
        headers[start + len("export ") : headers.index("\n};\n", start) + 3]
        + f"console.log(JSON.stringify([{', '.join(code for _, code, _ in cases)}].map((value) => headerText(value))));\n"
    )
    stdout = subprocess.run(
        ["node", "--experimental-strip-types", str(script)], capture_output=True, text=True, check=True
    ).stdout

    assert orjson.loads(stdout) == [text for _, _, text in cases]


def test_python_sends_a_header_once_whatever_the_case_of_the_names_that_set_it(tmp_path: Path) -> None:
    spec = b"openapi: 3.1.0\ninfo: {title: Shelf, version: 1.0.0}\npaths: {/a: {get: {responses: {'204': {description: none}}}}}\n"
    source = python._generate(
        spec, b"organization: {name: shelf}\nresources: {things: {methods: {list: get /a}}}\n"
    ).files["src/shelf/_base_client.py"]
    function = next(
        node for node in ast.parse(source).body if isinstance(node, ast.FunctionDef) and node.name == "merge_headers"
    )

    # The client's headers, then a method's own, then the call's, replace one another whatever the case of their names, and the name is sent as the last spells it.
    cases = [
        ({"Accept": "application/json"}, {"Accept": "*/*", "accept": "text/csv"}),
        ({"Accept": "application/json", "accept": "text/xml"}, {"ACCEPT": "a"}),
    ]
    script = tmp_path / "merge.py"
    script.write_text(
        "from typing import Dict, Mapping, TypeVar\n\nimport orjson\n\n_T = TypeVar('_T')\n\n\n"
        + f"{ast.get_source_segment(source, function)}\n\n"
        + f"print(orjson.dumps([merge_headers(*case) for case in {cases!r}]).decode())\n"
    )
    stdout = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, check=True).stdout

    assert "merged = merge_headers(self.default_headers, custom_headers)" in source
    assert orjson.loads(stdout) == [{"accept": "text/csv"}, {"ACCEPT": "a"}]


def test_both_targets_split_a_stream_into_lines_wherever_its_chunks_break(tmp_path: Path) -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /events:
    get:
      responses: {'200': {description: ok, content: {text/event-stream: {schema: {type: object}}}}}
  /logs:
    get:
      responses: {'200': {description: ok, content: {application/x-ndjson: {schema: {type: object}}}}}
"""
    config = b"""organization: {name: shelf}
resources:
  events: {methods: {watch: {endpoint: get /events, type: http, streaming: {param_discriminator: null}}}}
  logs: {methods: {tail: get /logs}}
"""

    # A `\r\n` split between chunks, a long line in many chunks, a character split between chunks, and a line separator inside a JSON string.
    long_line = "y" * 100_000
    events = "event: a\r\ndata: 1\r\n\r\n" + f"data: {long_line}\n\n"
    separated = chr(0x2028) + chr(0xE9)
    lines = f'{{"t": "{separated}"}}\n{{"n": 1}}\r\n{{"long": "{long_line}"}}'
    chunks = [
        events[:9],
        events[9:20],
        events[20:21],
        *(events[start : start + 7] for start in range(21, len(events), 7)),
    ]

    # Each function runs on its own in a script, so that neither needs its SDK's dependencies.
    source = python._generate(spec, config).files["src/shelf/_streaming.py"]
    parts = [
        ast.get_source_segment(source, node)
        for node in ast.parse(source).body
        if isinstance(node, (ast.ClassDef, ast.FunctionDef))
        and node.name in ("ServerSentEvent", "_ends_event", "SSEDecoder", "_json_lines")
    ]
    script = tmp_path / "streams.py"
    script.write_text(
        "from __future__ import annotations\n\nimport json\nimport sys\n\nimport orjson\n\n\ndef override(function):\n    return function\n\n\n"
        + "\n\n\n".join(str(part) for part in parts)
        + "\n\n\nchunks, text = orjson.loads(sys.stdin.buffer.read())\n"
        + "body = text.encode()\n"
        + "events = [[sse.event, sse.data] for sse in SSEDecoder().iter_bytes(chunk.encode() for chunk in chunks)]\n"
        + "line = bytearray()\n"
        + "lines = [part.decode() for start in range(0, len(body), 3) for part in _json_lines(body[start : start + 3], line)]\n"
        + "print(orjson.dumps([events, [*lines, line.decode()]]).decode())\n"
    )
    stdin = orjson.dumps([chunks, lines])
    stdout = subprocess.run([sys.executable, str(script)], input=stdin, capture_output=True, check=True).stdout

    assert orjson.loads(stdout) == [
        [["a", "1"], [None, long_line]],
        [f'{{"t": "{separated}"}}', '{"n": 1}\r', f'{{"long": "{long_line}"}}'],
    ]

    # NOTE(gotcha): Node strips the TypeScript class's types, so the test needs Node 22.6 or later.
    decoder = typescript._generate(spec, config).files["src/internal/decoders/line.ts"]
    script = tmp_path / "lines.mts"
    script.write_text(
        "import { readFileSync } from 'node:fs';\n\n"
        + decoder[decoder.index("export class LineDecoder") + len("export ") :]
        + "\nconst [chunks, text] = JSON.parse(readFileSync(0, 'utf8'));\n"
        + "const body = new TextEncoder().encode(text);\n"
        + "const events = new LineDecoder();\n"
        + "const lines = new LineDecoder();\n"
        + "const split = [[], []];\n"
        + "for (const chunk of chunks) split[0].push(...events.decode(new TextEncoder().encode(chunk)));\n"
        + "for (let start = 0; start < body.length; start += 3) split[1].push(...lines.decode(body.subarray(start, start + 3)));\n"
        + "split[0].push(...events.flush());\n"
        + "split[1].push(...lines.flush());\n"
        + "console.log(JSON.stringify(split));\n"
    )
    stdout = subprocess.run(
        ["node", "--experimental-strip-types", str(script)], input=stdin, capture_output=True, check=True
    ).stdout

    assert orjson.loads(stdout) == [
        ["event: a", "data: 1", "", f"data: {long_line}", ""],
        [f'{{"t": "{separated}"}}', '{"n": 1}', f'{{"long": "{long_line}"}}'],
    ]


# endregion


# region === Pages and READMEs ===
def test_both_targets_page_backwards_and_take_what_a_response_leaves_out_from_the_request() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Items: {type: array, items: {type: object, properties: {id: {type: string}}}}
paths:
  /books:
    get:
      parameters: [{name: after, in: query, schema: {type: string}}, {name: before, in: query, schema: {type: string}}]
      responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {data: {$ref: '#/components/schemas/Items'}}}}}}}
  /shelves:
    get:
      parameters: [{name: cursor, in: query, schema: {type: string}}, {name: previous, in: query, schema: {type: string}}]
      responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {data: {$ref: '#/components/schemas/Items'}, next: {type: string}, prev: {type: string}}}}}}}
  /rooms:
    get:
      parameters: [{name: offset, in: query, schema: {type: integer}}]
      responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {data: {$ref: '#/components/schemas/Items'}, total: {type: integer}, start: {type: integer}}}}}}}
"""
    config = b"""organization: {name: shelf}
pagination:
  - name: id_page
    type: cursor_id
    request:
      after: {type: string, x-stainless-pagination-property: {purpose: next_cursor_id_param}}
      before: {type: string, x-stainless-pagination-property: {purpose: previous_cursor_id_param}}
    response:
      data: {type: array, items: {type: object, properties: {id: {type: string, x-stainless-pagination-property: {purpose: cursor_item_id}}}}}
  - name: two_way_page
    type: cursor
    request:
      cursor: {type: string, x-stainless-pagination-property: {purpose: next_cursor_param}}
      previous: {type: string, x-stainless-pagination-property: {purpose: previous_cursor_param}}
    response:
      data: {type: array, items: {}}
      next: {type: string, x-stainless-pagination-property: {purpose: next_cursor_field}}
      prev: {type: string, x-stainless-pagination-property: {purpose: previous_cursor_field}}
  - name: offset_page
    type: offset
    request:
      offset: {type: integer, x-stainless-pagination-property: {purpose: offset_count_param}}
    response:
      data: {type: array, items: {}}
      total: {type: integer, x-stainless-pagination-property: {purpose: offset_total_count_field}}
      start: {type: integer, x-stainless-pagination-property: {purpose: offset_count_start_field}}
resources:
  books: {methods: {list: {endpoint: get /books, paginated: id_page}}}
  shelves: {methods: {list: {endpoint: get /shelves, paginated: two_way_page}}}
  rooms: {methods: {list: {endpoint: get /rooms, paginated: offset_page}}}
"""
    output = python._generate(spec, config)
    pages = output.files["src/shelf/pagination.py"]

    # A list that began with the previous parameter goes on with it, and the next page starts where the response says, or after this page's items where it does not.
    assert not [diagnostic.code for diagnostic in output.diagnostics if diagnostic.code.startswith("Pagination/")]
    assert (
        'backwards = cast(Mapping[str, Any], self._options.params or {}).get("before") is not None\n        item = cast(Any, items[0] if backwards else items[-1])'
        in pages
    )
    assert 'if backwards:\n            return PageInfo(params={"before": item_id})' in pages
    assert (
        'previous_cursor = self.prev\n            if not previous_cursor:\n                return None\n\n            return PageInfo(params={"previous": previous_cursor})'
        in pages
    )
    assert 'offset = cast(Mapping[str, Any], self._options.params or {}).get("offset")' in pages
    assert (
        "next_offset = self.start\n        if next_offset is None:\n            next_offset = offset + len(self._get_page_items())"
        in pages
    )
    assert "if total is not None and next_offset >= total:\n            return None" in pages
    assert "if next_offset == offset:\n            return None" in pages

    pages = typescript._generate(spec, config).files["src/core/pagination.ts"]

    assert "const id = (items[backwards ? 0 : items.length - 1] as any)?.id;" in pages
    assert (
        "      return {\n        ...this.options,\n        query: {\n          ...maybeObj(this.options.query),\n          before: id,\n        },\n      };"
        in pages
    )
    assert (
        "      return {\n        ...this.options,\n        query: {\n          ...maybeObj(this.options.query),\n          previous: previous,\n        },\n      };"
        in pages
    )
    assert "const next = Number((this as any).start ?? offset + this.getPaginatedItems().length);" in pages
    assert "if (next === offset) {\n      return null;\n    }" in pages


def test_both_targets_parse_every_pagination_value_a_header_has_as_the_type_its_purpose_needs() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /rooms:
    get:
      parameters: [{name: offset, in: query, schema: {type: integer}}]
      responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {data: {type: array, items: {type: string}}}}}}}}
  /books:
    get:
      parameters: [{name: cursor, in: query, schema: {type: string}}]
      responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {data: {type: array, items: {type: string}}, next: {type: string}}}}}}}
"""
    config = b"""organization: {name: shelf}
pagination:
  - name: offset_page
    type: offset
    request:
      offset: {type: integer, x-stainless-pagination-property: {purpose: offset_count_param}}
    response:
      data: {type: array, items: {}}
      meta:
        type: object
        properties:
          total: {type: integer, x-stainless-pagination-property: {purpose: offset_total_count_field, from_header: X-Total-Count}}
          more: {type: boolean, x-stainless-pagination-property: {purpose: has_next_page, from_header: X-More}}
  - name: cursor_page
    type: cursor
    request:
      cursor: {type: string, x-stainless-pagination-property: {purpose: next_cursor_param}}
    response:
      data: {type: array, items: {}}
      next: {type: string, x-stainless-pagination-property: {purpose: next_cursor_field}}
      more: {type: boolean, x-stainless-pagination-property: {purpose: has_next_page, from_header: X-More}}
resources:
  rooms: {methods: {list: {endpoint: get /rooms, paginated: offset_page}}}
  books: {methods: {list: {endpoint: get /books, paginated: cursor_page}}}
"""
    pages = python._generate(spec, config).files["src/shelf/pagination.py"]
    ast.parse(pages)

    # A nested value from a header is kept under its purpose, apart from the page's own `has_next_page`, and parsed as a number or a Boolean.
    assert "    offset_total_count_field: Optional[int] = None\n    has_next_page_: Optional[bool] = None\n" in pages
    assert '"offset_total_count_field": _header_int(response.headers.get("X-Total-Count")),' in pages
    assert '"has_next_page_": _header_bool(response.headers.get("X-More")),' in pages
    assert "        has_next = self.has_next_page_\n" in pages
    assert (
        "        total = self.offset_total_count_field\n        if total is not None and next_offset >= total:" in pages
    )

    # A value from a header at the top of the page is kept under its property's name.
    assert "    more: Optional[bool] = None\n" in pages
    assert '"more": _header_bool(response.headers.get("X-More")),' in pages
    assert "        has_next = self.more\n" in pages

    pages = typescript._generate(spec, config).files["src/core/pagination.ts"]

    assert "  #total: number | null;\n  #hasNext: boolean | null;\n" in pages
    assert "    this.#total = headerNumber(response.headers.get('X-Total-Count'));\n" in pages
    assert "    this.#hasNext = headerFlag(response.headers.get('X-More'));\n" in pages
    assert "    if (this.#hasNext === false) {\n" in pages
    assert "    const total = this.#total;\n    if (total != null && next >= total) {\n" in pages


def test_paginates_by_default_a_method_named_list_or_starting_with_list_() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /a:
    get:
      parameters: [{name: cursor, in: query, schema: {type: string}}]
      responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {data: {type: array, items: {type: string}}, next: {type: string}}}}}}}
"""
    config = b"""organization: {name: shelf}
pagination:
  - name: cursor_page
    type: cursor
    request: {cursor: {type: string, x-stainless-pagination-property: {purpose: next_cursor_param}}}
    response:
      data: {type: array, items: {}, x-stainless-pagination-property: {purpose: items}}
      next: {type: string, x-stainless-pagination-property: {purpose: next_cursor_field}}
  - name: offset_page
    type: offset
    request: {offset: {type: integer, x-stainless-pagination-property: {purpose: offset_count_param}}}
    response: {rows: {type: array, items: {}, x-stainless-pagination-property: {purpose: items}}}
resources:
  t:
    methods:
      list: get /a
      list_more: get /a
      listings: get /a
      named: {endpoint: get /a, paginated: offset_page}
"""
    output = python._generate(spec, config)
    resource = output.files["src/shelf/resources/t.py"]
    codes = [(diagnostic.code, diagnostic.level) for diagnostic in output.diagnostics]

    # `listings` matches the scheme, but only `list` and names starting with `list_` are paginated without `paginated`.
    assert resource.count("-> SyncCursorPage[") == 2
    assert "    def listings(\n" in resource
    assert ("Method/ExpectedNoPagination", "warning") in codes

    # A method that names a scheme its request and response do not match is an error.
    assert ("Method/ExpectedMatchPaginationScheme", "error") in codes


def test_readme_sections_limits_tests_and_iterables_follow_the_config() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /books:
    post:
      requestBody:
        required: true
        content:
          application/json:
            schema:
              type: object
              required: [items]
              properties:
                items: {type: array, items: {type: object, properties: {page-count: {type: integer}}}}
      responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {id: {type: string}}}}}}}
  /shelves:
    get:
      responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {name: {type: string}}}}}}}
"""
    config = b"""organization: {name: shelf}
settings: {disable_tests: true, normalizer: v1}
client_settings:
  python:
    default_http_limits: {max_connections: 7, keepalive_expiry: 12.5}
targets:
  python:
    options: {use_eager_iterables: true}
readme:
  example_requests:
    default: {type: request, endpoint: post /books, params: {items: []}}
    errors: {type: request, endpoint: get /shelves, params: {}, example_properties: {error: Rate limit exceeded., request_id: req_123}}
    retries: {type: request, endpoint: get /shelves, params: {}}
    timeouts: {type: request, endpoint: get /shelves, params: {}}
    raw_response: {type: request, endpoint: get /shelves, params: {}}
    python:
      raw_streaming_response: {type: request, endpoint: post /books, params: {items: [{page-count: 3}]}}
resources:
  books:
    methods:
      create: post /books
  shelves:
    methods:
      list: get /shelves
"""
    made = python._generate(spec, config)
    built = typescript._generate(spec, config)
    readme = made.files["README.md"]
    ts_readme = built.files["README.md"]
    tests = made.files["tests/api_resources/test_books.py"]
    warning = "`settings.normalizer: v1` asks for the earlier normalizer. Pristine SDK takes each description and example from the schema a `$ref` reaches before those beside the `$ref`, as that normalizer does, but does not reproduce its other faults, such as types duplicated by inlined models or dropped `allOf` parts."

    # Each README section shows the example the config sets for it, and the errors example shows the error's body.
    assert "try:\n    client.shelves.list()\nexcept" in readme
    assert "    print(e.body)  # {'error': 'Rate limit exceeded.', 'request_id': 'req_123'}\n" in readme
    assert "client.with_options(max_retries=5).shelves.list()" in readme
    assert "client.with_options(timeout=5.0).shelves.list()" in readme
    assert "response = client.shelves.with_raw_response.list()\n" in readme
    assert "with client.books.with_streaming_response.create(\n" in readme

    assert "console.log(err.error); // { error: 'Rate limit exceeded.', request_id: 'req_123' }" in ts_readme
    assert "await client.shelves.list({\n  maxRetries: 5,\n});" in ts_readme
    assert "await client.shelves.list().asResponse();" in ts_readme

    # The older name of `disable_mock_tests` turns the mock tests off, and the older normalizer is warned of.
    assert '@pytest.mark.skip(reason="Mock server tests are disabled")' in tests
    assert "test.skip(" in built.files["tests/api-resources/books.test.ts"]
    assert warning in [diagnostic.message for diagnostic in made.diagnostics]
    assert warning in [diagnostic.message for diagnostic in built.diagnostics]

    # The idle connection limit is set, and lists in parameters are consumed eagerly.
    assert "max_keepalive_connections=20, keepalive_expiry=12.5)" in made.files["src/shelf/_constants.py"]
    assert "items: Required[EagerIterable[Item]]" in made.files["src/shelf/types/book_create_params.py"]
    assert "class EagerIterable:" in made.files["src/shelf/_types.py"]


def test_readme_shows_the_http_agent_example_and_settings_can_suggest_every_model() -> None:
    spec = _spec_with(
        "a: {$ref: '#/components/schemas/Shelf'}", schemas="{Shelf: {type: object, properties: {n: {type: integer}}}}"
    )
    config = _BOOKS_CONFIG + b"readme: {example_requests: {http_agent: {type: request, endpoint: get /books}}}\n"

    python_readme = python._generate(spec, config).files["README.md"]
    typescript_readme = typescript._generate(spec, config).files["README.md"]

    # The `http_agent` example is the request each README shows with HTTP client options of its own.
    assert "client.with_options(http_client=DefaultHttpxClient(...)).books.retrieve()\n" in python_readme
    assert "// Or, for a single request:\nawait client.books.retrieve({\n  fetchOptions: {\n" in typescript_readme

    # A shared object schema used in one place is suggested as a model only where the settings ask for every one.
    assert "Model/Recommended" not in _codes(spec)
    assert "Model/Recommended" in _codes(spec, _BOOKS_CONFIG + b"settings: {suggest_all_potential_models: true}\n")


def test_typescript_readme_passes_a_body_the_method_takes_whole_as_it_is() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /csv:
    post:
      requestBody: {required: true, content: {text/csv: {schema: {type: string, format: binary}}}}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {csv: post /csv}}}\n"
    text = typescript._generate(spec, config).files["README.md"]

    # The usage, types, and retries examples pass the file as the method's argument, as the method's own example does.
    assert "await client.things.csv(fs.createReadStream('path/to/file'));" in text
    assert "const params: Shelf.ThingCsvParams = fs.createReadStream('path/to/file');" in text
    assert "await client.things.csv(fs.createReadStream('path/to/file'), {\n  maxRetries: 5,\n});" in text
    assert "body: fs.createReadStream" not in text


def test_typescript_readme_passes_request_options_after_the_parameters_they_follow() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /items:
    get:
      parameters: [{name: limit, in: query, schema: {type: integer}}]
      responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {a: {type: string}}}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {list: get /items}}}\n"
    text = typescript._generate(spec, config).files["README.md"]

    # A method whose parameters may all be left out is called without them, and with an empty object before request options, which would otherwise be sent as its parameters.
    assert "await client.things.list();" in text
    assert "await client.things.list({}, {\n  maxRetries: 5,\n});" in text
    assert "await client.things.list({}, {\n  timeout: 5 * 1000,\n});" in text
    assert "list({})" not in text


def test_python_readme_shows_what_a_page_or_a_stream_has() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /items: {get: {parameters: [{name: offset, in: query, schema: {type: integer}}], responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {data: {type: array, items: {type: object, properties: {a: {type: string}}}}}}}}}}}}
  /events: {get: {responses: {'200': {description: ok, content: {text/event-stream: {schema: {type: object, properties: {a: {type: string}}}}}}}}}
"""
    pages = b"pagination:\n  - {name: page, type: offset, request: {offset: {type: integer, x-stainless-pagination-property: {purpose: offset_count_param}}}, response: {data: {type: array, items: {}, x-stainless-pagination-property: {purpose: items}}}}\n"
    paged = (
        b"organization: {name: shelf}\n"
        + pages
        + b"resources: {things: {methods: {list: {endpoint: get /items, paginated: page}}}}\n"
    )
    streamed = b"organization: {name: shelf}\nresources: {things: {methods: {watch: {endpoint: get /events, streaming: {param_discriminator: null}}}}}\n"

    paged_readme = python._generate(spec, paged).files["README.md"]
    streamed_readme = python._generate(spec, streamed).files["README.md"]

    # A page shows its items and a stream itself, as neither has the properties of what it contains.
    assert "print(thing.data)\n" in paged_readme
    assert "print(thing)\n" in streamed_readme
    assert ".a)" not in paged_readme + streamed_readme


def test_api_reference_shows_each_method_as_it_is_called_and_links_only_to_files_it_has() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /things/{id}: {get: {parameters: [{name: id, in: path, required: true, schema: {type: string}}], responses: {'200': {description: ok, content: {text/plain: {schema: {type: string}}}}}}}
  /things: {delete: {responses: {'204': {description: none}}}}
  /csv: {post: {requestBody: {required: true, content: {text/csv: {schema: {type: string, format: binary}}}}, responses: {'200': {description: ok, content: {application/octet-stream: {schema: {type: string, format: binary}}}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {text: 'get /things/{id}', clear: delete /things, csv: post /csv}}}\n"
    python_files = python._generate(spec, config).files
    typescript_files = typescript._generate(spec, config).files

    # Each method shows its positional arguments, its parameters only where it has a module of them, and what it returns.
    assert 'things.py">text</a>(id) -> str</code>' in python_files["api.md"]
    assert 'things.py">clear</a>() -> None</code>' in python_files["api.md"]
    assert (
        'things.py">csv</a>(\\*\\*<a href="src/shelf/types/thing_csv_params.py">params</a>) -> BinaryAPIResponse</code>'
        in python_files["api.md"]
    )
    assert 'things.ts">csv</a>(body) -> Response</code>' in typescript_files["api.md"]

    for files in (python_files, typescript_files):
        links = re.findall(r'href="\.?/?([^"]+)"', files["api.md"])

        assert links
        assert all(link in files for link in links), [link for link in links if link not in files]


def test_both_targets_end_a_single_page_without_a_next_one_and_type_and_order_pages_as_the_config_does() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Book: {type: object, properties: {token: {type: string}}}
    Shelf: {type: object, properties: {token: {type: string}, size: {type: integer}}}
paths:
  /books:
    get:
      parameters: [{name: starting_after, in: query, schema: {type: string}}]
      responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {data: {type: array, items: {oneOf: [{$ref: '#/components/schemas/Book'}, {$ref: '#/components/schemas/Shelf'}]}}, has_more: {type: boolean}}}}}}}
  /rooms:
    get:
      responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {data: {type: array, items: {type: string}}, page_info: {type: object, properties: {after: {type: string}}}}}}}}}
"""
    config = b"""organization: {name: shelf}
pagination:
  - name: single_page
    type: fake_page
    request: {}
    response:
      data: {type: array, items: {}}
      page_info: {type: object, properties: {after: {type: string}}}
  - name: cursor_page
    type: cursor_id
    request:
      starting_after: {type: string, x-stainless-pagination-property: {purpose: next_cursor_id_param}}
    response:
      data: {type: array, items: {type: object, properties: {token: {type: string, x-stainless-pagination-property: {purpose: cursor_item_id}}}}}
      has_more: {type: boolean, x-stainless-pagination-property: {purpose: has_next_page}}
resources:
  books: {methods: {list: {endpoint: get /books, paginated: cursor_page}}}
  rooms: {methods: {list: {endpoint: get /rooms, paginated: single_page}}}
"""
    output = python._generate(spec, config)
    pages = output.files["src/shelf/pagination.py"]

    # Items that are a union of objects provide each one's ID, a single page has no next one, and the pages and the models of their fields come in the order of the config.
    assert not [diagnostic.code for diagnostic in output.diagnostics if diagnostic.code.startswith("Pagination/")]
    assert (
        '__all__ = ["SinglePagePageInfo", "SyncSinglePage", "AsyncSinglePage", "SyncCursorPage", "AsyncCursorPage"]'
        in pages
    )
    assert "_BaseModelT" not in pages
    single = pages[pages.index("class SyncSinglePage") : pages.index("class AsyncSinglePage")]

    assert "    def next_page_info(self) -> Optional[PageInfo]:\n        return None\n" in single

    output = typescript._generate(spec, config)
    pages = output.files["src/core/pagination.ts"]

    # A field that is an object with properties is an interface in the namespace of the page's response, and no field of a page is nullable.
    assert not [diagnostic.code for diagnostic in output.diagnostics if diagnostic.code.startswith("Pagination/")]
    assert pages.index("export class SinglePage<Item>") < pages.index("export class CursorPage<Item>")
    assert (
        "export interface SinglePageResponse<Item> {\n  data: Array<Item>;\n\n  page_info: SinglePageResponse.PageInfo;\n}\n\nexport namespace SinglePageResponse {\n  export interface PageInfo {\n    after?: string;\n  }\n}"
        in pages
    )
    assert "    this.page_info = body?.page_info || {};\n" in pages
    assert "  has_more: boolean;\n" in pages
    assert "    return this.data ?? [];\n" in pages
    single = pages[pages.index("export class SinglePage<Item>") : pages.index("export interface CursorPageResponse")]

    assert "  nextPageRequestOptions(): PageRequestOptions | null {\n    return null;\n  }" in single


def test_both_targets_page_a_response_whose_items_field_two_merged_parts_define() -> None:
    spec = b"""openapi: 3.0.3
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Collection:
      type: object
      properties:
        result: {type: array, items: {type: object}, nullable: true}
        result_info: {type: object, properties: {page: {type: number}, per_page: {type: number}}}
    Filter: {type: object, properties: {id: {type: string}}}
paths:
  /filters:
    get:
      parameters:
        - {name: page, in: query, schema: {type: number}}
        - {name: per_page, in: query, schema: {type: number}}
      responses:
        '200':
          description: ok
          content:
            application/json:
              schema:
                allOf:
                  - $ref: '#/components/schemas/Collection'
                  - {type: object, properties: {result: {type: array, items: {$ref: '#/components/schemas/Filter'}}}}
"""
    config = b"""organization: {name: shelf}
pagination:
  - name: page_array
    type: page_number
    request:
      page: {type: integer, x-stainless-pagination-property: {purpose: page_number_param}}
    response:
      result: {type: array, items: {}, x-stainless-pagination-property: {purpose: items}}
resources: {filters: {models: {Filter: '#/components/schemas/Filter'}, methods: {list: {endpoint: get /filters, paginated: page_array}}}}
"""
    made = python._generate(spec, config)
    resource = typescript._generate(spec, config).files["src/resources/filters.ts"]

    # The items are those of the part the field's type is taken from, the method's own, as the field of a page that is not merged would be.
    assert "Method/ExpectedMatchPaginationScheme" not in {diagnostic.code for diagnostic in made.diagnostics}
    assert ") -> SyncPageArray[Filter]:" in made.files["src/shelf/resources/filters.py"]
    assert "): PagePromise<FiltersPageArray, Filter> {" in resource


# endregion


# endregion


# region ### Credentials ###
def test_oauth_schemes_send_the_credentials_their_flows_need() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  securitySchemes:
    Login: {type: oauth2, flows: {authorizationCode: {authorizationUrl: /authorize, tokenUrl: /token, scopes: {}}}}
    Machine: {type: oauth2, flows: {clientCredentials: {tokenUrl: /token, scopes: {}}}}
    Basic: {type: http, scheme: basic}
    Session: {type: apiKey, in: cookie, name: session}
    Certificate: {type: mutualTLS}
    Hoba: {type: http, scheme: HOBA}
paths:
  /document: {get: {responses: {'200': {description: ok}}}}
security: [{Login: []}]
"""
    config = b"organization: {name: shelf}\nresources:\n  documents:\n    methods:\n      get: get /document\n"
    option = b"client_settings:\n  opts:\n    token: {type: string, nullable: true, auth: {security_scheme: %s}}\n"

    # A scheme without a client credentials flow takes its access token as a bearer token.
    python_client = python._generate(spec, config + option % b"Login").files["src/shelf/_client.py"]
    typescript_client = typescript._generate(spec, config + option % b"Login").files["src/client.ts"]

    assert "Bearer {token}" in python_client
    assert "ClientCredentialsAuth" not in python_client
    assert "Bearer ${this.token}" in typescript_client
    assert "#accessToken" not in typescript_client

    # A client credentials scheme whose option is a `value` takes it as the access token.
    python_client = python._generate(spec, config + option % b"Machine").files["src/shelf/_client.py"]
    typescript_client = typescript._generate(spec, config + option % b"Machine").files["src/client.ts"]

    assert "Bearer {token}" in python_client
    assert "ClientCredentialsAuth" not in python_client
    assert "Bearer ${this.token}" in typescript_client
    assert "#accessToken" not in typescript_client

    # The generated tests check the header such a scheme sends.
    required = b"client_settings:\n  opts:\n    token: {type: string, auth: {security_scheme: Machine}}\n"

    tests = python._generate(spec, config + required).files["tests/test_client.py"]

    assert '"Authorization") == f"Bearer {token}"' in tests

    # So do they for any other scheme sent as a bearer token, under its keyword.
    openid = spec.replace(
        b"Login: {type: oauth2,", b"Login: {type: openIdConnect, x-pristine-sdk-auth: {scheme_keyword: Token},"
    )
    tests = python._generate(openid, config + required.replace(b"Machine", b"Login")).files["tests/test_client.py"]

    assert '"Authorization") == f"Token {token}"' in tests

    # A basic credential may be a username alone, or one whose password is not set, with an empty password. An empty keyword is the default one.
    password = b"    password: {type: string, nullable: true, auth: {security_scheme: Basic, role: password}}\n"
    alone = config + option % b"'Basic', role: username"
    paired = alone + password
    empty = spec.replace(b"scheme: basic}", b"scheme: basic, x-pristine-sdk-auth: {scheme_keyword: ''}}")

    python_client = python._generate(spec, paired).files["src/shelf/_client.py"]
    typescript_client = typescript._generate(spec, paired).files["src/client.ts"]

    assert 'credentials = f"{self.token}:"' in python._generate(spec, alone).files["src/shelf/_client.py"]
    assert "toBase64(`${this.token}:`)" in typescript._generate(spec, alone).files["src/client.ts"]
    assert "if self.token is not None:" in python_client
    assert "credentials = f\"{self.token}:{self.password or ''}\"" in python_client
    assert "toBase64(`${this.token}:${this.password ?? ''}`)" in typescript_client
    assert 'f"Basic {base64' in python._generate(empty, alone).files["src/shelf/_client.py"]
    assert "Authorization: `Basic ${toBase64(" in typescript._generate(empty, alone).files["src/client.ts"]

    # The TypeScript client imports `toBase64` only where a basic credential is encoded, and a keyword's backtick is escaped there.
    plain = spec.replace(b"scheme: basic}", b"scheme: basic, x-pristine-sdk-auth: {disable_base64: true}}")
    backtick = spec.replace(b"scheme: basic}", b"scheme: basic, x-pristine-sdk-auth: {scheme_keyword: 'A`B'}}")
    plain_backtick = plain.replace(b"disable_base64: true", b"disable_base64: true, scheme_keyword: 'A`B'")
    importing = "import { toBase64 } from './internal/utils/base64';"

    assert importing in typescript._generate(spec, alone).files["src/client.ts"]
    assert importing not in typescript._generate(plain, alone).files["src/client.ts"]
    assert "Authorization: `A\\`B ${this.token}:`" in typescript._generate(plain_backtick, alone).files["src/client.ts"]
    assert "Authorization: `A\\`B ${toBase64(" in typescript._generate(backtick, alone).files["src/client.ts"]

    # A keyword that is not an HTTP authentication scheme name is refused.
    spaced = spec.replace(b"scheme: basic}", b"scheme: basic, x-pristine-sdk-auth: {scheme_keyword: 'A B'}}")

    for target in (python, typescript):
        with pytest.raises(ValueError, match="'A B', which is not an HTTP authentication scheme name"):
            target._generate(spaced, alone)

    # An API key in a cookie is sent in the `Cookie` header, percent-encoded as a cookie parameter is.
    python_client = python._generate(spec, config + option % b"Session").files["src/shelf/_client.py"]
    typescript_client = typescript._generate(spec, config + option % b"Session").files["src/client.ts"]

    assert 'headers["Cookie"] = f"session={_encode(token)}"' in python_client
    assert "from ._qs import Querystring, _encode\n" in python_client
    assert "{ Cookie: `session=${encodeQueryText(this.token)}` }" in typescript_client
    assert "import { encodeQueryText, formText, stringifyQuery } from './internal/utils/query';" in typescript_client

    # A scheme whose client options lack a role its kind takes, assign it another role, or repeat a role, is refused.
    other = b"    key: {type: string, nullable: true, auth: {security_scheme: Login%s}}\n"
    refusals = {
        "needs client options with the roles `value`": option % b"'Login', role: client_id",
        "needs client options with the roles `client_id`, which": option % b"'Machine', role: client_secret",
        "needs client options with the roles `username`": option % b"'Basic', role: password",
        "takes only the roles `value`, not `client_id`, `client_secret`": option % b"'Machine', role: client_id"
        + b"    secret: {type: string, auth: {security_scheme: Machine, role: client_secret}}\n"
        + b"    key: {type: string, auth: {security_scheme: Machine}}\n",
        "takes only the roles `value`, not `secrt`": option % b"Login" + other % b", role: secrt",
        "The client option key has the role `value`, which another option has": option % b"Login" + other % b"",
        "the security scheme Logon, which neither": option % b"Logon",
        "provides credentials, but names no security scheme": b"client_settings:\n  opts:\n    token: {type: string, auth: {role: value}}\n",
        r"of a kind the SDKs cannot send \(mutualTLS\)": option % b"Certificate",
        r"of a kind the SDKs cannot send \(http HOBA\)": option % b"Hoba",
    }

    for message, settings in refusals.items():
        for target in (python, typescript):
            with pytest.raises(ValueError, match=message):
                target._generate(spec, config + settings)

    # Each target keeps the token of every OAuth client credentials scheme, and a request goes through the first that it allows whose options are set.
    second = spec.replace(
        b"    Basic:",
        b"    Robot: {type: oauth2, flows: {clientCredentials: {tokenUrl: /robot, scopes: {}}}}\n    Basic:",
    )
    machines = b"client_settings:\n  opts:\n" + b"".join(
        b"    %s_%s: {type: string, auth: {security_scheme: %s, role: client_%s}}\n" % (name.lower(), role, name, role)
        for name in (b"Machine", b"Robot")
        for role in (b"id", b"secret")
    )

    assert "ClientCredentialsAuth" in python._generate(second, config + machines).files["src/shelf/_client.py"]

    machine_client = typescript._generate(second, config + machines).files["src/client.ts"]

    assert "this.machineID != null && this.machineSecret != null) {\n      return 'Machine';" in machine_client
    assert "this.robotID != null && this.robotSecret != null) {\n      return 'Robot';" in machine_client
    assert "this.robotSecret!,\n            '/robot'," in machine_client

    # Each target keeps the challenge of every digest scheme, answered by the scheme the request went through.
    digests = spec.replace(
        b"    Basic:", b"    Plain: {type: http, scheme: digest}\n    Hashed: {type: http, scheme: digest}\n    Basic:"
    )
    users = b"client_settings:\n  opts:\n" + b"".join(
        b"    %s_%s: {type: string, auth: {security_scheme: %s, role: %s}}\n" % (name.lower(), role, name, role)
        for name in (b"Plain", b"Hashed")
        for role in (b"username", b"password")
    )

    assert "httpx.DigestAuth" in python._generate(digests, config + users).files["src/shelf/_client.py"]

    digest_client = typescript._generate(digests, config + users).files["src/client.ts"]

    assert "!['Plain', 'Hashed'].includes(scheme)" in digest_client
    assert "return this.#digestHeaders('Hashed', this.hashedUsername!, this.hashedPassword!, opts);" in digest_client


# endregion


# region ### Mock server credential checks ###
def _skipped(api: _Api) -> dict[str, bool]:
    """Return whether the tests of each method are skipped, by route, where the test with only the required arguments passes the parameters the OpenAPI document requires that have no default and no client option to fill them."""

    return {
        endpoint.route: api.skip_reason(
            endpoint,
            passed={
                (param.where, param.name)
                for param in endpoint.params
                if param.required
                and not api.default_value(param.node)[0]
                and not api.filled_by_client(param.where, param.name)
            },
        )
        is not None
        for endpoint in api.endpoints
    }


def test_warns_of_each_scheme_a_security_requirement_names_whose_credentials_the_sdks_cannot_send() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  securitySchemes:
    Key: {type: apiKey, in: header, name: X-Key}
    Bearer: {type: http, scheme: bearer}
    Certificate: {type: mutualTLS}
security: [{}, {Key: []}]
paths:
  /tokens: {get: {security: [{Bearer: []}, {Missing: []}], responses: {'200': {description: ok}}}}
  /certified: {get: {security: [{Certificate: []}], responses: {'200': {description: ok}}}}
"""
    config = b"""organization: {name: shelf}
settings: {per_endpoint_security: true}
client_settings:
  opts:
    key: {type: string, nullable: true, auth: {security_scheme: Key}}
resources:
  documents:
    methods: {tokens: get /tokens, certified: get /certified}
"""
    token = config.replace(
        b"resources:", b"    token: {type: string, nullable: true, auth: {security_scheme: Bearer}}\nresources:"
    )

    assert token != config

    # A scheme no client option provides credentials for, and a scheme nothing defines, are reported. A TLS client certificate is not part of a request, so no option could provide it.
    for language in ("python", "typescript"):
        reported = [
            (diagnostic.code, diagnostic.level)
            for diagnostic in _Api(spec, config, language=language).diagnostics
            if diagnostic.code.startswith("Security/")
        ]
        sent = [
            diagnostic.code
            for diagnostic in _Api(spec, token, language=language).diagnostics
            if diagnostic.code.startswith("Security/")
        ]

        assert reported == [("Security/MissingClientOption", "warning"), ("Security/SchemeNotFound", "warning")]
        assert sent == ["Security/SchemeNotFound"]


def test_warns_of_each_operation_whose_own_security_the_sdks_do_not_follow() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  securitySchemes:
    Key: {type: apiKey, in: header, name: X-Key}
security: [{Key: []}]
paths:
  /open: {get: {security: [], responses: {'204': {description: none}}}}
  /same: {get: {security: [{Key: []}], responses: {'204': {description: none}}}}
  /plain: {get: {responses: {'204': {description: none}}}}
"""
    config = b"""organization: {name: shelf}
client_settings:
  opts:
    key: {type: string, auth: {security_scheme: Key}}
resources:
  documents:
    methods: {open: get /open, same: get /same, plain: get /plain}
"""

    # Without per-method security, an operation whose own requirements differ from the top-level ones still gets every credential, so it is reported.
    for settings, expected in ((b"", ["get /open"]), (b"settings: {per_endpoint_security: true}\n", [])):
        locations = [
            diagnostic.location
            for diagnostic in _Api(spec, config + settings, language="python").diagnostics
            if diagnostic.code == "Security/OperationSecurityIgnored"
        ]

        assert locations == expected


def test_mock_meets_the_requirements_its_document_states() -> None:
    # A method's test runs where the mock server finds no requirement, where the request meets one requirement in full, or where the first scheme of the first requirement that it does not meet is one the mock server has no check for. The mock server applies the document's requirements, not the config's, has no check for a TLS certificate, and meets an empty requirement only without an `Authorization` header.
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  securitySchemes:
    Key: {type: apiKey, in: header, name: X-Key}
    Unset: {type: apiKey, in: header, name: X-Unset}
    Certificate: {type: mutualTLS}
    Bearer: {type: http, scheme: bearer}
    Basic: {type: http, scheme: basic}
security: [{Certificate: []}]
paths:
  /open: {get: {security: [{}, {Certificate: []}], responses: {'200': {description: ok}}}}
  /paired: {get: {security: [{Key: [], Certificate: []}], responses: {'200': {description: ok}}}}
  /either: {get: {security: [{Certificate: []}, {Key: []}], responses: {'200': {description: ok}}}}
  /unset: {get: {security: [{Unset: []}], responses: {'200': {description: ok}}}}
  /bearer: {get: {security: [{Bearer: []}], responses: {'200': {description: ok}}}}
  /basic: {get: {security: [{Basic: []}], responses: {'200': {description: ok}}}}
  /anonymous: {get: {security: [], responses: {'200': {description: ok}}}}
  /inherited: {get: {responses: {'200': {description: ok}}}}
"""
    config = b"""organization: {name: shelf}
security: [{Key: []}]
client_settings:
  opts:
    key: {type: string, auth: {security_scheme: Key}}
    token: {type: string, auth: {security_scheme: Bearer}}
    user: {type: string, auth: {security_scheme: Basic, role: username}}
resources:
  documents:
    methods:
      open: get /open
      paired: get /paired
      either: get /either
      unset: {endpoint: get /unset, skip_test_reason: {typescript: Not in TypeScript.}}
      bearer: get /bearer
      basic: get /basic
      anonymous: get /anonymous
      inherited: get /inherited
"""
    skipped = _skipped(_Api(spec, config, language="python"))

    # The basic credential, the later of the two that set `Authorization`, replaces the bearer token.
    assert skipped == {
        "/open": True,
        "/paired": False,
        "/either": False,
        "/unset": True,
        "/bearer": True,
        "/basic": False,
        "/anonymous": False,
        "/inherited": False,
    }


def test_mock_counts_the_credential_each_header_ends_with() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  securitySchemes:
    Bearer: {type: http, scheme: bearer}
    Upper: {type: apiKey, in: header, name: authorization}
    Digest: {type: http, scheme: digest}
    Query: {type: apiKey, in: query, name: key}
    Session: {type: apiKey, in: cookie, name: session}
    Raw: {type: apiKey, in: header, name: Cookie}
    Described: {type: apiKey, in: header, name: X-Described}
    Renamed: {type: apiKey, in: header, name: X-Old}
paths:
  /bearer: {get: {security: [{Bearer: []}], responses: {'200': {description: ok}}}}
  /upper: {get: {security: [{Upper: [], Query: []}], responses: {'200': {description: ok}}}}
  /digest: {get: {security: [{Digest: []}], responses: {'200': {description: ok}}}}
  /session: {get: {security: [{Session: []}], responses: {'200': {description: ok}}}}
  /raw: {get: {security: [{Raw: []}], responses: {'200': {description: ok}}}}
  /described: {get: {security: [{Described: []}], responses: {'200': {description: ok}}}}
  /renamed: {get: {security: [{Renamed: []}], responses: {'200': {description: ok}}}}
"""
    config = b"""organization: {name: shelf}
security_schemes:
  Described: {type: apiKey, in: header, name: X-Described, description: The key of a shelf.}
  Renamed: {type: apiKey, in: header, name: X-New}
client_settings:
  opts:
    token: {type: string, auth: {security_scheme: Bearer}}
    upper: {type: string, auth: {security_scheme: Upper}}
    user: {type: string, auth: {security_scheme: Digest, role: username}}
    password: {type: string, auth: {security_scheme: Digest, role: password}}
    query: {type: string, auth: {security_scheme: Query}}
    session: {type: string, auth: {security_scheme: Session}}
    raw: {type: string, auth: {security_scheme: Raw}}
    described: {type: string, auth: {security_scheme: Described}}
    renamed: {type: string, auth: {security_scheme: Renamed}}
resources:
  documents:
    methods:
      bearer: get /bearer
      upper: {endpoint: get /upper, skip_test_reason: {python: '', default: Not here.}}
      digest: get /digest
      session: get /session
      raw: get /raw
      described: get /described
      renamed: get /renamed
"""
    narrowing = b"settings: {per_endpoint_security: true}\n"
    apis = {
        "python": _Api(spec, config, language="python"),
        "typescript": _Api(spec, config, language="typescript"),
        "narrowed": _Api(spec, config + narrowing, language="python"),
    }
    skipped = {name: _skipped(api) for name, api in apis.items()}

    # An API key in the `authorization` or `Cookie` header replaces the bearer token or cookie before it, whatever the case of its name. A query parameter or a digest credential replaces nothing. The mock server takes the scheme as the document defines it, so a redefinition that changes only its description counts and one that renames its header does not. An empty skip reason for the language runs the test.
    assert skipped["python"] == {
        "/bearer": True,
        "/upper": False,
        "/digest": True,
        "/session": True,
        "/raw": False,
        "/described": False,
        "/renamed": True,
    }
    assert skipped["typescript"]["/upper"]

    # Where each method sends only the credentials its requirements name, nothing later replaces them.
    assert not skipped["narrowed"]["/bearer"]
    assert not skipped["narrowed"]["/session"]

    # The Python client spells a header as its first credential does, so the later key replaces the bearer token.
    client = python._generate(spec, config).files["src/shelf/_client.py"]

    assert 'headers["Authorization"] = f"{upper}"' in client
    assert 'headers["authorization"]' not in client


def test_mock_checks_credentials_as_its_document_names_them() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  securitySchemes:
    Session: {type: apiKey, in: cookie, name: Session}
    Key: {type: apiKey, in: query, name: Key}
    First: {type: apiKey, in: header, name: X-Key}
    Second: {type: apiKey, in: header, name: X-Key}
    One: {type: apiKey, in: query, name: shelf}
    Two: {type: apiKey, in: query, name: shelf}
    Login: {type: http, scheme: bearer}
    Capital: {type: http, scheme: Bearer}
    Odd: {type: OAuth2, flows: {}}
    Certificate: {type: mutualTLS}
    Preset: {type: apiKey, in: header, name: X-Preset}
    Resource: {type: apiKey, in: header, name: X-Resource}
    Filled: {type: apiKey, in: query, name: shelf_id}
security: [{Session: []}]
paths:
  /session: {get: {security: [{Session: []}], responses: {'200': {description: ok}}}}
  /key: {get: {security: [{Key: []}], responses: {'200': {description: ok}}}}
  /headers: {get: {security: [{First: [], Second: []}], responses: {'200': {description: ok}}}}
  /queries: {get: {security: [{One: [], Two: []}], responses: {'200': {description: ok}}}}
  /login: {get: {security: [{Login: []}], responses: {'200': {description: ok}}}}
  /capital: {get: {security: [{Capital: []}], responses: {'200': {description: ok}}}}
  /odd: {get: {security: [{Odd: []}, {Missing: []}], responses: {'200': {description: ok}}}}
  /certificate: {get: {security: [{Certificate: []}, {Session: []}], responses: {'200': {description: ok}}}}
  /unsaved: {get: {security: [{Session: []}, {Certificate: []}], responses: {'200': {description: ok}}}}
  /preset: {get: {security: [{Preset: []}], responses: {'200': {description: ok}}}}
  /anonymous: {get: {security: [], responses: {'200': {description: ok}}}}
  /unlisted: {get: {security: null, responses: {'200': {description: ok}}}}
  /resource: {get: {security: [{Resource: []}], responses: {'200': {description: ok}}}}
  /param:
    get:
      security: [{Login: []}]
      parameters: [{name: Authorization, in: header, required: true, schema: {type: string}, example: Token x}]
      responses: {'200': {description: ok}}
  /optional:
    get:
      security: [{Login: []}]
      parameters: [{name: Authorization, in: header, schema: {type: string}, example: Token x}]
      responses: {'200': {description: ok}}
  /defaulted:
    get:
      security: [{Login: []}]
      parameters:
        - name: Authorization
          in: header
          required: true
          schema: {type: string, default: Token abc, x-pristine-sdk-useDefault: true}
          example: Bearer abc
      responses: {'200': {description: ok}}
  /query:
    get:
      security: [{Key: []}]
      parameters: [{name: Key, in: query, required: true, schema: {type: string}, example: k}]
      responses: {'200': {description: ok}}
  /inner:
    get:
      security: [{Resource: []}]
      parameters: [{name: X-RESOURCE, in: header, schema: {type: string}, example: r}]
      responses: {'200': {description: ok}}
  /filled:
    get:
      security: [{Filled: []}]
      parameters: [{name: shelf_id, in: query, schema: {type: string, default: s0, x-pristine-sdk-useDefault: true}, example: s}]
      responses: {'200': {description: ok}}
"""
    config = b"""organization: {name: shelf}
security_schemes:
  Session: {type: apiKey, in: cookie, name: session}
  Key: {type: apiKey, in: query, name: key}
  Login: {type: oauth2, flows: {authorizationCode: {authorizationUrl: /authorize, tokenUrl: /token, scopes: {}}}%s}
client_settings:
  default_headers: {X-Preset: preset, authorization: Preset}
  opts:
    session: {type: string, auth: {security_scheme: Session}}
    key: {type: string, auth: {security_scheme: Key}}
    first: {type: string, auth: {security_scheme: First}}
    second: {type: string, auth: {security_scheme: Second}}
    one: {type: string, auth: {security_scheme: One}}
    two: {type: string, auth: {security_scheme: Two}}
    login: {type: string, auth: {security_scheme: Login}}
    shelf_id: {type: string, send_as_query_param: shelf_id}
resources:
  documents:
    default_request_options: {headers: {X-Resource: shelf}}
    methods:
      session: get /session
      key: get /key
      headers: get /headers
      queries: get /queries
      login: get /login
      capital: get /capital
      odd: get /odd
      certificate: get /certificate
      unsaved: get /unsaved
      preset: get /preset
      anonymous: get /anonymous
      unlisted: get /unlisted
      resource: get /resource
      param: get /param
      optional: get /optional
      defaulted: get /defaulted
      query: get /query
      filled: get /filled
    subresources:
      shelves:
        default_request_options: {headers: {x-resource: inner}}
        methods:
          inner: get /inner
"""
    apis = {
        keyword: _Api(spec, config % keyword, language="python")
        for keyword in (b"", b", x-pristine-sdk-auth: {scheme_keyword: bearer}")
    }

    # A method without its own list of requirements follows the document's. A resource's default header and the method's header and query parameters replace credentials. The test with every argument sends the optional parameters, and the test with only the required arguments sends the defaults, or client options' values, of those it leaves out.
    skipped = {keyword: _skipped(api) for keyword, api in apis.items()}

    # Cookie and query names are compared exactly. An API key need only be set, so two of one name, or one a default header sets, are met. An OAuth token needs `Bearer`, and an HTTP scheme name is compared in lowercase. A scheme of an unknown type, or one undefined, is left out, so an empty requirement remains, unmet with an `Authorization` header. A TLS certificate is not checked, which saves a request where it is the first requirement.
    assert skipped[b""] == {
        "/session": True,
        "/key": True,
        "/headers": False,
        "/queries": False,
        "/login": False,
        "/capital": False,
        "/odd": True,
        "/certificate": False,
        "/unsaved": True,
        "/preset": False,
        "/anonymous": False,
        "/unlisted": True,
        "/resource": False,
        # An `Authorization` header parameter is ignored, as OpenAPI has it, so the client's credential is sent instead.
        "/param": False,
        "/optional": False,
        "/defaulted": False,
        "/query": False,
        "/inner": False,
        "/filled": False,
    }
    assert skipped[b", x-pristine-sdk-auth: {scheme_keyword: bearer}"]["/login"]

    # A resource's default header replaces one of the same name, whatever its case, of a resource above it.
    assert apis[b""].resource_headers(("documents", "shelves")) == [("x-resource", "inner")]

    # The client's default headers come first, then the credentials, then the headers passed to the client, merged without regard to the case of their names. The package has its `types` package, though there are no models.
    files = python._generate(spec, config % b"").files
    client = files["src/shelf/_client.py"]
    sources = typescript._generate(spec, config % b"").files
    scripts = sources["tests/api-resources/documents/documents.test.ts"]
    skip = 'credentials")\n    @parametrize\n    def test_method_'

    # The generated tests skip a method as the api does with the arguments each SDK's tests pass.
    assert skip + "session(" in files["tests/api_resources/test_documents.py"]
    assert skip + "defaulted(" not in files["tests/api_resources/test_documents.py"]
    assert "test.skip('session'" in scripts
    assert "  test('defaulted'" in scripts

    # A client option fills a parameter the call leaves out, and its default applies where the option is not set.
    documents = files["src/shelf/resources/documents/documents.py"]

    assert 'shelf_id = self._client.shelf_id if self._client.shelf_id is not None else "s0"' in documents
    assert "shelf_id = this._client.shelfID ?? 's0'" in sources["src/resources/documents/documents.ts"]

    # A header argument the call leaves out leaves the method's own header of that name: TypeScript puts the arguments in an object after the method's headers, and Python sends nothing for one left out.
    assert "{ 'X-RESOURCE': xResource }" in sources["src/resources/documents/shelves.ts"]
    assert (
        '"X-RESOURCE": x_resource if is_given(x_resource) else not_given'
        in files["src/shelf/resources/documents/shelves.py"]
    )
    assert "src/shelf/types/__init__.py" in files

    # Each client adds its own default headers, the sync client's first, then the async client's, and the headers every client sends, those, the credentials, and the headers passed to the client are merged in that order.
    first = client.index("def _added_default_headers")

    for start in (first, client.index("def _added_default_headers", first + 1)):
        assert '"X-Preset": "preset"' in client[start : client.index("def copy", start)]

    base = files["src/shelf/_base_client.py"]
    headers = base[base.index("def default_headers") : base.index("def default_query")]

    assert (
        headers.index("**self._added_default_headers()")
        < headers.index("self.auth_headers,")
        < headers.index("self._custom_headers")
    )
    assert "merge_headers(" in headers

    # A token the SDK fetches from the mock server makes the test's result unknown, so the test is skipped, even for a method without requirements.
    fetched = spec.replace(
        b"    Capital:",
        b"    Machine: {type: oauth2, flows: {clientCredentials: {tokenUrl: /token, scopes: {}}}}\n    Capital:",
    )
    machine = b"    id: {type: string, auth: {security_scheme: Machine, role: client_id}}\n    secret: {type: string, auth: {security_scheme: Machine, role: client_secret}}\nresources:"
    fetching = (config % b"").replace(b"\nresources:", b"\n" + machine)

    assert all(_skipped(_Api(fetched, fetching, language="python")).values())

    # Where each method sends only the credentials its requirements name, a method that does not name the token's scheme runs.
    narrowing = b"settings: {per_endpoint_security: true}\n"

    assert not _skipped(_Api(fetched, fetching + narrowing, language="python"))["/preset"]


# endregion


# region ### Diagnostics ###
def _at(document: object, *path: str | int) -> object:
    """Return the value at a path of keys and indexes inside a JSON document."""

    value = document

    for key in path:
        if isinstance(value, dict) and isinstance(key, str):
            value = cast("dict[str, object]", value)[key]

        elif isinstance(value, list) and isinstance(key, int):
            value = cast("list[object]", value)[key]

        else:
            raise KeyError(key)

    return value


def _spec_with(properties: str, *, schemas: str = "{}") -> bytes:
    """Return an OpenAPI document with one operation, `get /books`, whose response is an object of the provided properties, and the provided component schemas. Further paths can be added at its end."""

    return f"""openapi: 3.1.0
info: {{title: Shelf, version: 1.0.0}}
security: [{{Key: []}}]
components:
  securitySchemes: {{Key: {{type: apiKey, in: header, name: X-Key}}}}
  schemas: {schemas}
paths:
  /books:
    get:
      responses:
        '200':
          description: ok
          content:
            application/json:
              schema: {{type: object, properties: {{{properties}}}}}
""".encode()


_BOOKS_CONFIG = b"organization: {name: shelf}\npagination: {name: page, type: offset}\nresources: {books: {methods: {retrieve: get /books}}}\n"
"""A config that names a method for `get /books`."""


def _codes(spec: bytes, config: bytes = _BOOKS_CONFIG) -> dict[str, str]:
    """Return the level of each diagnostic type that loading an OpenAPI document and config for Python reports."""

    return {diagnostic.code: diagnostic.level for diagnostic in _Api(spec, config, language="python").diagnostics}


def test_reports_each_schema_the_sdks_cannot_interpret_as_it_says() -> None:
    cases = {
        "a: {enum: [null]}": ("Schema/EnumIsAmbiguous", "warning"),
        "a: {type: string, enum: []}": ("Schema/EnumIsEmpty", "warning"),
        "a: {type: str}": ("Schema/TypeNotValid", "error"),
        "a: {description: x}": ("Schema/IsAmbiguous", "note"),
        "a: {minimum: 1, properties: {b: {type: string}}}": ("Schema/TypeMissing", "warning"),
        "a: {properties: {b: {type: string}}}": ("Schema/TypeInferred", "note"),
        "a: {items: {type: string}}": ("Schema/TypeInferred", "note"),
        "a: {type: object}": ("Schema/ObjectHasNoProperties", "note"),
        "a: {type: array}": ("Schema/ArrayMissingItems", "note"),
        "a: {type: string, format: email}": ("Schema/StringFormatNotSupported", "note"),
        "a: {type: string, pattern: '([a-z'}": ("Schema/PatternNotValid", "warning"),
        "a: {type: string, x-pristine-sdk-deprecation-message: old}": (
            "Schema/DeprecationMessageWithoutDeprecation",
            "warning",
        ),
        "a: {type: string, deprecated: true}": ("Schema/DeprecatedWithoutMessage", "note"),
        "a: {type: string, enum: [a, 1]}": ("Schema/InconsistentEnumMembers", "error"),
        "a: {enum: [a, 1]}": ("Schema/MultipleEnumMemberTypes", "note"),
        "a: {type: string, enum: [a, b, a]}": ("Schema/EnumDuplicateMembers", "note"),
        "a: {type: string, enum: [a]}": ("Schema/EnumHasOneMember", "note"),
        "a: {type: string, enum: [a, b], x-pristine-sdk-const: true}": (
            "Schema/ConstEnumHasMultipleMembers",
            "warning",
        ),
        "a: {type: string, enum: [a, b], const: c}": ("Schema/ConstAndEnumMismatch", "warning"),
        "a: {type: string, enum: [a, b], x-enum-descriptions: [x]}": ("Schema/EnumDescriptionNotValid", "warning"),
        "a: {type: object, properties: {b: {type: string}}, required: [c]}": (
            "Schema/RequiredPropertyNotDefined",
            "note",
        ),
        "a: {oneOf: [{type: object, title: Cat, properties: {kind: {type: string}}}, {type: object, title: Dog}], discriminator: {propertyName: kind}}": (
            "Schema/DiscriminatedUnionVariantMissingProperty",
            "warning",
        ),
        "a: {oneOf: [{type: object, properties: {x: {type: string}, z: {type: string}}}, {type: object, properties: {y: {type: string}, z: {type: string}}}]}": (
            "Schema/CannotInferUnionVariantName",
            "warning",
        ),
        "a: {type: integer, example: hi}": ("OAS/InvalidExample", "note"),
        "a: {anyOf: [{type: integer}, {type: boolean}], examples: [hi]}": ("OAS/InvalidUnionExample", "note"),
        "a: {type: integer, default: hi}": ("OAS/InvalidDefault", "note"),
    }

    for properties, (code, level) in cases.items():
        assert _codes(_spec_with(properties)).get(code) == level, properties

    # A pattern is interpreted as an ECMAScript regular expression, whose named groups and Unicode properties Python spells differently.
    for pattern in (r"(?<y>\d{4})-\k<y>", r"[\p{Lu}]+\cJ", r"(?<=a)b", r"\\\\p", r"a\\Z", r"(?:a)(?!b)(?=c)"):
        codes = _codes(_spec_with(f"a: {{type: string, pattern: '{pattern}'}}"))

        assert "Schema/PatternNotValid" not in codes, pattern
        assert "Schema/PatternNotEcmaScript" not in codes, pattern

    # Python's anchors, inline flags, and groups are not ECMAScript syntax, which the warning says.
    for pattern in (r"^a\Z", r"\Aa", r"(?i)abc", r"(?P<y>a)(?P=y)", r"(?#note)a", r"(?>a)", r"(a)?(?(1)b|c)"):
        assert (
            _codes(_spec_with(f"a: {{type: string, pattern: '{pattern}'}}")).get("Schema/PatternNotEcmaScript")
            == "warning"
        ), pattern

    # `true` and `1` are different values, while `1` and `1.0` are the same one.
    assert "Schema/ConstAndEnumMismatch" in _codes(_spec_with("a: {enum: [true, false], const: 1}"))
    assert "OAS/InvalidExample" in _codes(_spec_with("a: {enum: [true, false], example: 1}"))
    assert "Schema/EnumDuplicateMembers" in _codes(_spec_with("a: {type: number, enum: [1, 1.0]}"))
    assert "Schema/EnumDescriptionNotValid" not in _codes(
        _spec_with("a: {type: boolean, enum: [true, false], x-enum-descriptions: {true: 'Yes', 'false': 'No'}}")
    )

    # A value that an explicit YAML tag assigns a type JSON lacks matches no JSON type.
    tagged = "a: {type: object, properties: {b: {type: string}}, example: !!timestamp 2026-11-23}, c: {enum: [!!binary aGk=, x]}"

    assert "OAS/InvalidExample" in _codes(_spec_with(tagged))

    # Each value of an array is checked against the items' required properties.
    required = (
        "a: {type: array, items: {type: object, properties: {b: {type: string}}, required: [b]}, example: EXAMPLE}"
    )

    assert "OAS/InvalidExample" in _codes(_spec_with(required.replace("EXAMPLE", "[{b: x}, {}]")))
    assert "OAS/InvalidExample" not in _codes(_spec_with(required.replace("EXAMPLE", "[{b: x}, {b: y}]")))

    # A combination that lists itself is reported, and both targets generate from `allOf` parts that reach each other.
    looped = "{SA: {allOf: [{type: object, properties: {x: {type: string}}}, {$ref: '#/components/schemas/SA'}]}}"
    cycle = "{CA: {allOf: [{$ref: '#/components/schemas/CB'}]}, CB: {allOf: [{type: object}, {$ref: '#/components/schemas/CA'}]}}"
    reaching = _spec_with("a: {$ref: '#/components/schemas/CA'}", schemas=cycle)

    looped_codes = _codes(_spec_with("a: {$ref: '#/components/schemas/SA'}", schemas=looped))

    assert looped_codes["Schema/DirectlyReferencesSelf"] == "error"
    assert "src/shelf/types/book_retrieve_response.py" in python._generate(reaching, _BOOKS_CONFIG).files
    assert "src/resources/books.ts" in typescript._generate(reaching, _BOOKS_CONFIG).files


def test_a_pattern_is_interpreted_as_ecmascript_interprets_it_in_its_unicode_mode_and_outside_it() -> None:
    # Each string is matched as Node.js matches it: in the Unicode mode where that mode accepts the pattern, and otherwise outside it.
    cases = [
        (r"^abc$", "abc\n", False),
        (r"^\d$", chr(0x663), False),
        (r"^\w$", chr(0xE9), False),
        (r"^.$", "\r", False),
        (r"^.$", chr(0x2028), False),
        (r"^\s$", chr(0xFEFF), True),
        (r"^\s$", "\x1c", False),
        (r"^\cA$", "\x01", True),
        (r"^[\cA-\cZ]+$", "\x01\x1a", True),
        (r"^[^]$", "\n", True),
        (r"[]", "a", False),
        ("^\\u{1F600}$", chr(0x1F600), True),
        ("^\\uD83D\\uDE00$", chr(0x1F600), True),
        (r"^(?<y>\d{4})$", "2026", True),
        (r"^a{$", "a{", True),
        (r"^\-$", "-", True),
        ("^\\-\\u{2}$", "-uu", True),
        (r"^[\w-z]$", "-", True),
        (r"^[^\S\n]$", " ", True),
        (r"^[^\S\n]$", "\n", False),
        (r"^[^\S\n]?a$", "a", True),
        (r"^\01$", "\x01", True),
        (r"^(?=a)*a$", "a", True),
    ]

    for pattern, text, matches in cases:
        compiled = _python_pattern(pattern)

        assert compiled is not None, pattern
        assert (compiled.search(text) is not None) == matches, (pattern, text)

    # Python's `re` has no Unicode property, no reference that matches a group which matched nothing, and no modifier.
    for pattern in (r"\p{L}", r"(a)?\1", r"(?i:a)"):
        assert _python_pattern(pattern) is None, pattern

    # The mock server's validator uses only the Unicode mode, so a pattern that mode refuses is also spelled in its syntax with the same meaning.
    forms = {
        "a{": r"a\{",
        r"\-": "-",
        r"[\w-z]": r"[\w\-z]",
        r"\cA": r"\cA",
        "(?=a)*a": "(?:(?=a))*a",
        "^[a-z]+$": "^[a-z]+$",
    }

    for pattern, form in forms.items():
        assert _ecma_pattern(pattern)[1] == form, pattern

    # A pattern that neither mode accepts is not a regular expression, and one in Python's syntax has no ECMAScript form.
    for pattern in ("(", "a**", "x{2,1}", "[z-a]", r"\k<n>(?<m>a)", "(?<=a)*"):
        with pytest.raises(re.error):
            _ecma_pattern(pattern)

        assert "Schema/PatternNotValid" in _codes(_spec_with(f"a: {{type: string, pattern: '{pattern}'}}")), pattern

    assert _ecma_pattern(r"^a\Z")[1] is None

    # An example is checked as ECMAScript interprets the pattern, where `$` matches no line feed before the end, and a pattern of its syntax that Python lacks is accepted.
    assert (
        _codes(_spec_with("a: {type: string, pattern: '^abc$', example: \"abc\\n\"}")).get("OAS/InvalidExample")
        == "note"
    )

    for pattern in (r"^[\cA-\cZ]$", "[^]", "^\\u{41}$", "(?<=a+)b"):
        assert "Schema/PatternNotValid" not in _codes(_spec_with(f"a: {{type: string, pattern: '{pattern}'}}")), pattern

    # A pattern Python cannot express, such as one with a Unicode property, refuses no example.
    assert "OAS/InvalidExample" not in _codes(
        _spec_with(f"a: {{type: string, pattern: '^\\p{{L}}+$', example: {chr(0xE9)}}}")
    )


def test_reports_a_discriminator_whose_schemas_the_sdks_do_not_follow() -> None:
    parent = "{type: object, properties: {kind: {type: string}}, discriminator: {propertyName: kind}}"
    variant = "{type: object, properties: {kind: {const: a}}}"
    union = f"{{allOf: [{{oneOf: [{variant}]}}], discriminator: {{propertyName: kind}}}}"

    # A discriminator on a parent that other schemas extend by `allOf` is reported, and one on a union, even inside an `allOf`, is not.
    assert _codes(_spec_with(f"pet: {parent}")).get("Schema/DiscriminatorWithoutUnion") == "warning"
    assert "Schema/DiscriminatorWithoutUnion" not in _codes(_spec_with(f"pet: {union}"))


def test_a_default_its_schema_does_not_allow_is_not_sent() -> None:
    spec = _spec_with("a: {type: string}").replace(
        b"    get:\n",
        b"    get:\n      parameters: [{name: n, in: query, schema: {type: integer, default: hi, x-pristine-sdk-useDefault: true}}]\n",
    )
    api = _Api(spec, _BOOKS_CONFIG, language="python")

    assert api.default_value(api.endpoints[0].params[0].node) == (False, None)
    assert "OAS/InvalidDefault" in _codes(spec)


def test_reports_methods_examples_and_pages_the_sdks_cannot_follow() -> None:
    spec = _spec_with("data: {type: array, items: {type: string}}, more: {type: string}").replace(
        b"    get:\n", b"    get:\n      parameters: [{name: after, in: query, schema: {type: string}}]\n"
    )
    spec += b"""  /pic: {get: {responses: {'200': {description: ok, content: {image/png: {schema: {type: string, format: binary}}}}}}}
  /txt: {get: {responses: {'200': {description: ok, content: {text/plain: {schema: {type: integer}}}}}}}
"""
    config = b"""organization: {name: shelf}
security: [{Key: []}, {}]
client_settings: {opts: {key: {type: string, auth: {security_scheme: Key}}}}
pagination:
  - {name: page, type: cursor_id, request: {after: {type: string, x-pristine-sdk-pagination-property: {purpose: next_cursor_id_param}}}, response: {data: {type: array, x-pristine-sdk-pagination-property: {purpose: items}}, more: {type: string, x-pristine-sdk-pagination-property: {purpose: has_next_page}}}}
  - {name: page, type: offset}
  - {name: odd, type: cursor, request: {c: {type: string, x-pristine-sdk-pagination-property: {purpose: bogus}}}}
streaming: {on_event: [{kind: fallthrough, handle: yield}, {kind: fallthrough, handle: done}]}
readme:
  example_requests:
    default: {type: request, endpoint: get /nope}
    headline: {type: request, endpoint: get /pic, params: {colour: red}}
    pagination: {type: request, endpoint: get /txt}
resources:
  books:
    methods:
      list: get /books
      pic: get /pic
      txt: get /txt
      stub_one: {type: stub}
      nothing: {type: http}
      both: {endpoint: get /pic, skip: [go], only: [python]}
"""

    # The handlers of stream events are collected as the SDK's files are made, and contradictory ones are left out.
    api = _Api(spec, config, language="python")
    handlers = api.event_handlers()
    levels = {diagnostic.code: diagnostic.level for diagnostic in api.diagnostics}

    assert handlers == []
    assert levels == levels | {
        "Pagination/ExpectedItemsToBeObject": "error",
        "Pagination/ExpectedHasNextPageToBeBoolean": "error",
        "Pagination/DuplicateName": "warning",
        "Pagination/UnusedPurposeConfig": "error",
        "Unsupported/StubMethod": "note",
        "Endpoint/NotHttp": "error",
        "Unsupported/SkipAndOnly": "warning",
        "Response/UnsupportedContentType": "note",
        "Response/SchemaTypeNotValidForText": "note",
        "Resource/NotFound": "error",
        "ReadmeExample/UnknownProperty": "note",
        "ReadmeExample/MethodNotPaginated": "warning",
        "ClientOpt/UnnecessarilyRequired": "warning",
        "Streaming/DuplicateFallthroughEvents": "warning",
    }

    # Only `skip` applies where both are set, so the method is in every language `skip` does not name.
    assert [endpoint.name for endpoint in _Api(spec, config, language="typescript").endpoints].count("both") == 1

    # An SDK with no method stops.
    with pytest.raises(ValueError, match="needs at least one"):
        _Api(spec, b"organization: {name: shelf}\n", language="python")


def test_both_targets_send_the_http_query_method_only_where_a_method_uses_it() -> None:
    spec = _spec_with("text: {type: string}").replace(
        b"    get:\n",
        b"    query:\n      requestBody: {required: true, content: {application/json: {schema: {type: object, properties: {text: {type: string}}}}}}\n      responses: {'200': {description: ok}}\n    get:\n",
    )
    config = (
        b"organization: {name: shelf}\nresources: {books: {methods: {retrieve: get /books, search: query /books}}}\n"
    )
    files = python._generate(spec, config).files
    sources = typescript._generate(spec, config).files
    plain = python._generate(spec, _BOOKS_CONFIG).files

    assert "return self._query(\n" in files["src/shelf/resources/books.py"]
    assert "    def query(\n" in files["src/shelf/_base_client.py"]
    assert "self._query = client.query" in files["src/shelf/_resource.py"]

    assert "this._client.query('/books'" in sources["src/resources/books.ts"]
    assert "| 'query';" in sources["src/internal/types.ts"]
    assert "  query<Rsp>(" in sources["src/client.ts"]
    assert (
        '@pytest.mark.skip(reason="The mock server does not accept the HTTP method QUERY")'
        in files["tests/api_resources/test_books.py"]
    )

    assert "def query(" not in plain["src/shelf/_base_client.py"]
    assert "_query" not in plain["src/shelf/_resource.py"]


def test_a_method_test_is_skipped_where_the_mock_server_cannot_match_its_route() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /a/{item.id}: {get: {parameters: [{name: item.id, in: path, required: true, schema: {type: string}}], responses: {'204': {description: none}}}}
  /b/{item-id}/{2nd}:
    get:
      parameters:
        - {name: item-id, in: path, required: true, schema: {type: string}}
        - {name: 2nd, in: path, required: true, schema: {type: string}}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {dotted: 'get /a/{item.id}', plain: 'get /b/{item-id}/{2nd}'}}}\n"

    # The mock server makes a regular expression of each route, in which a variable named with a character it escapes is never a capture.
    assert _skipped(_Api(spec, config, language="python")) == {"/a/{item.id}": True, "/b/{item-id}/{2nd}": False}


def test_a_method_test_is_skipped_where_it_sends_no_item_of_an_exploded_delimited_array() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /left: {get: {parameters: [{name: a, in: query, style: spaceDelimited, explode: true, schema: {type: array, items: {type: string}}}], responses: {'204': {description: none}}}}
  /sent: {get: {parameters: [{name: a, in: query, required: true, style: pipeDelimited, explode: true, schema: {type: array, items: {type: string}}}], responses: {'204': {description: none}}}}
  /empty: {get: {parameters: [{name: a, in: query, required: true, style: pipeDelimited, explode: true, schema: {type: array, items: {}, maxItems: 0}}], responses: {'204': {description: none}}}}
  /any: {get: {parameters: [{name: a, in: query, style: spaceDelimited, explode: true, schema: {type: array, items: {}}}], responses: {'204': {description: none}}}}
  /joined: {get: {parameters: [{name: a, in: query, style: spaceDelimited, schema: {type: array, items: {type: string}}}], responses: {'204': {description: none}}}}
"""
    methods = "left: get /left, sent: get /sent, empty: get /empty, any: get /any, joined: get /joined"
    config = f"organization: {{name: shelf}}\nresources: {{things: {{methods: {{{methods}}}}}}}\n".encode()

    # The mock server treats such an array that a request has no item of as one item with no value, which only a schema that allows any item and one item takes.
    assert _skipped(_Api(spec, config, language="python")) == {
        "/left": True,
        "/sent": False,
        "/empty": True,
        "/any": False,
        "/joined": False,
    }

    # The test with all the arguments sends an item, so only the test with the required arguments is skipped.
    tests = python._generate(spec, config).files["tests/api_resources/test_things.py"]
    skip = 'with no value, which its schema does not allow"\n    )\n    @parametrize\n'

    assert "test_method_left_with_all_params(" in tests
    assert f"{skip}    def test_method_left(" in tests
    assert f"{skip}    def test_method_left_with_all_params(" not in tests


def test_only_a_test_that_sends_a_parameter_is_skipped_for_how_the_mock_server_parses_its_value() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /optional: {get: {parameters: [{name: X-A, in: header, schema: {anyOf: [{type: array, items: {type: integer}}, {type: integer}], example: [1, 2]}}], responses: {'204': {description: none}}}}
  /required: {get: {parameters: [{name: X-A, in: header, required: true, schema: {anyOf: [{type: array, items: {type: integer}}, {type: integer}], example: [1, 2]}}], responses: {'204': {description: none}}}}
  /header: {get: {parameters: [{name: X-A, in: header, required: true, schema: {anyOf: [{type: object, properties: {r: {type: integer}}}, {type: string}], example: {r: 1}}}], responses: {'204': {description: none}}}}
  /text: {get: {parameters: [{name: a, in: query, required: true, schema: {anyOf: [{type: array, items: {type: string}}, {type: string}], example: [x]}}], responses: {'204': {description: none}}}}
  /repeated: {get: {parameters: [{name: a, in: query, required: true, schema: {anyOf: [{type: array, items: {type: integer}}, {type: integer}], example: [1, 2]}}], responses: {'204': {description: none}}}}
  /exploded: {get: {parameters: [{name: a, in: query, required: true, schema: {anyOf: [{type: object, properties: {r: {type: integer}}}, {type: integer}], example: {r: 1}}}], responses: {'204': {description: none}}}}
  /one: {get: {parameters: [{name: a, in: query, required: true, schema: {anyOf: [{type: array, items: {type: integer}}, {type: integer}], example: [1]}}], responses: {'204': {description: none}}}}
  /path/{a}: {get: {parameters: [{name: a, in: path, required: true, schema: {anyOf: [{type: object, properties: {r: {type: integer}}}, {type: integer}], example: {r: 1}}}], responses: {'204': {description: none}}}}
  /numbers/{a}: {get: {parameters: [{name: a, in: path, required: true, schema: {anyOf: [{type: array, items: {type: integer}}, {type: integer}], example: [1, 2]}}], responses: {'204': {description: none}}}}
  /words/{a}: {get: {parameters: [{name: a, in: path, required: true, schema: {anyOf: [{type: array, items: {type: string}}, {type: string}], example: [x, y]}}], responses: {'204': {description: none}}}}
"""
    names = ["optional", "required", "header", "text", "repeated", "exploded", "one"]
    routes = ", path: 'get /path/{a}', numbers: 'get /numbers/{a}', words: 'get /words/{a}'"
    methods = ", ".join(f"{name}: get /{name}" for name in names) + routes
    config = f"organization: {{name: shelf}}\nresources: {{things: {{methods: {{{methods}}}}}}}\n".encode()
    reason = "The mock server cannot parse the header parameter X-A in its style"

    # The mock server parses an array or object through a union from text, which matters only to a request that has the value. It parses a parameter that a query repeats, and a path parameter with commas, as an array, a text that spells a number as one, and finds no value of an object exploded into a query.
    assert _skipped(_Api(spec, config, language="python")) == {
        "/optional": False,
        "/required": True,
        "/header": False,
        "/text": False,
        "/repeated": False,
        "/exploded": True,
        "/one": False,
        "/path/{a}": True,
        "/numbers/{a}": False,
        "/words/{a}": False,
    }

    tests = python._generate(spec, config).files["tests/api_resources/test_things.py"]
    typescript_tests = typescript._generate(spec, config).files["tests/api-resources/things.test.ts"]
    skip = f'@pytest.mark.skip(reason="{reason}")\n    @parametrize\n'

    assert f"{skip}    def test_method_optional(" not in tests
    assert f"{skip}    def test_method_optional_with_all_params(" in tests
    assert f"{skip}    def test_method_required(" in tests
    assert (
        f"  // skipped: {reason}\n  test.skip('optional: request options and params are passed correctly'"
        in typescript_tests
    )
    assert "\n  test('optional', async () => {" in typescript_tests


def test_a_test_is_skipped_only_for_what_the_mock_server_does_with_the_request_it_sends() -> None:
    spec = b"""openapi: 3.0.3
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Flag: {type: boolean}
    Ro: {type: object, required: [id, name], properties: {id: {type: string, readOnly: true}, name: {type: string}}}
paths:
  /header: {get: {parameters: [{name: X-A, in: header, schema: {type: array, items: {type: string}}}], responses: {'204': {description: none}}}}
  /header-sent: {get: {parameters: [{name: X-A, in: header, required: true, schema: {type: array, items: {type: string}}}], responses: {'204': {description: none}}}}
  /deep: {get: {parameters: [{name: m, in: query, style: deepObject, explode: true, schema: {anyOf: [{type: object, additionalProperties: {type: string}}, {type: string}], example: {k: v}}}], responses: {'204': {description: none}}}}
  /deep-required: {get: {parameters: [{name: m, in: query, required: true, style: deepObject, explode: true, schema: {anyOf: [{type: object, additionalProperties: {type: string}}, {type: string}], example: {k: v}}}], responses: {'204': {description: none}}}}
  /flag: {get: {parameters: [{name: a, in: query, required: true, schema: {oneOf: [{$ref: '#/components/schemas/Flag'}]}}], responses: {'204': {description: none}}}}
  /either: {get: {parameters: [{name: a, in: query, required: true, schema: {oneOf: [{type: boolean}, {type: string}], example: false}}], responses: {'204': {description: none}}}}
  /typeless: {get: {parameters: [{name: a, in: query, required: true, schema: {enum: [1, 2]}}], responses: {'204': {description: none}}}}
  /part:
    post:
      requestBody: {required: true, content: {application/json: {schema: {allOf: [{$ref: '#/components/schemas/Ro'}]}}}}
      responses: {'204': {description: none}}
  /variant:
    post:
      requestBody: {required: true, content: {application/json: {schema: {type: object, properties: {o: {oneOf: [{$ref: '#/components/schemas/Ro'}]}}}}}}
      responses: {'204': {description: none}}
  /fields:
    post:
      requestBody: {required: true, content: {multipart/form-data: {schema: {type: object, properties: {name: {type: string}, tags: {type: array, items: {type: string}}}}}}}
      responses: {'204': {description: none}}
  /styled:
    post:
      requestBody:
        required: true
        content:
          application/x-www-form-urlencoded:
            schema: {type: object, required: [address], properties: {address: {type: object, required: [city], properties: {city: {type: string}}}}}
            encoding: {address: {style: deepObject, explode: true}}
      responses: {'204': {description: none}}
  /hollow:
    post:
      requestBody:
        required: true
        content:
          application/x-www-form-urlencoded:
            schema: {type: object, required: [address], properties: {address: {type: object, properties: {city: {type: string}}}}}
            encoding: {address: {style: deepObject, explode: true}}
      responses: {'204': {description: none}}
  /xml:
    post:
      requestBody: {required: true, content: {application/xml: {schema: {type: object, properties: {name: {type: string}}}}}}
      responses: {'200': {description: ok, content: {application/octet-stream: {schema: {type: string, format: binary}}}}}
  /text-stream: {get: {responses: {'200': {description: ok, content: {application/x-ndjson: {schema: {type: string}}}}}}}
  /object-stream: {get: {responses: {'200': {description: ok, content: {text/event-stream: {schema: {type: object, properties: {a: {type: string}}}}}}}}}
  /header-only: {get: {responses: {'204': {description: none}}}}
  /header-only?beta=true: {get: {parameters: [{name: X-A, in: header, schema: {type: array, items: {type: string}}}], responses: {'204': {description: none}}}}
  /alone?beta=true: {get: {responses: {'204': {description: none}}}}
"""
    names = ["header", "header-sent", "deep", "deep-required", "flag", "either", "typeless", "variant", "header-only"]
    verbs = {"part": "post", "variant": "post", "fields": "post", "styled": "post", "hollow": "post", "xml": "post"}
    routes = names + [
        "part",
        "fields",
        "styled",
        "hollow",
        "xml",
        "text-stream",
        "object-stream",
        "header-only?beta=true",
        "alone?beta=true",
    ]
    methods = ", ".join(f"m{index}: '{verbs.get(route, 'get')} /{route}'" for index, route in enumerate(routes))
    config = f"organization: {{name: shelf}}\nresources: {{things: {{methods: {{{methods}}}}}}}\n"
    api = _Api(spec, config.encode(), language="typescript")

    # The test with only the required arguments passes what the document requires, and the test with all of them passes every parameter and property too.
    required = _skipped(api)
    everything = {
        endpoint.route: api.skip_reason(
            endpoint,
            passed={(param.where, param.name) for param in endpoint.params}
            | {("body", name) for name in ("o", "tags", "address", "name")},
        )
        is not None
        for endpoint in api.endpoints
    }

    # The mock server stops on a header array that a request leaves out and parses one it sends, finds no value of an object in the `deepObject` style through a union, and converts text to a type that any part names. It requires a read-only property in a variant of a union, but not in a part of an `allOf`, and parses a URL-encoded field in its style, where an empty object is not a field at all.
    assert required == {
        "/header": True,
        "/header-sent": False,
        "/deep": False,
        "/deep-required": True,
        "/flag": False,
        "/either": True,
        "/typeless": True,
        "/part": False,
        "/variant": False,
        "/fields": False,
        "/styled": False,
        "/hollow": True,
        "/xml": True,
        "/text-stream": False,
        "/object-stream": False,
        "/header-only": False,
        "/header-only?beta=true": False,
        "/alone?beta=true": True,
    }
    assert {route for route, skipped in everything.items() if skipped} == {
        "/deep-required",
        "/either",
        "/typeless",
        "/variant",
        "/fields",
        "/hollow",
        "/xml",
        "/alone?beta=true",
    }

    # The Python tests of a binary response mock the server themselves, and the mock server sends a streamed response only from a string.
    assert _skipped(_Api(spec, config.encode(), language="python"))["/xml"] is False
    assert {endpoint.route: api.mock_streams(endpoint) for endpoint in api.endpoints if "stream" in endpoint.route} == {
        "/text-stream": True,
        "/object-stream": False,
    }


def test_both_targets_send_head_and_options_and_expect_no_content_from_head() -> None:
    spec = _spec_with("text: {type: string}").replace(
        b"    get:\n",
        b"    head:\n      responses: {'200': {description: ok, content: {application/json: {schema: {type: object}}}}}\n    options:\n      responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {allow: {type: string}}}}}}}\n    get:\n",
    )
    config = b"organization: {name: shelf}\nresources: {books: {methods: {retrieve: get /books, exists: head /books, allowed: options /books, echo: trace /books}}}\n"
    made = python._generate(spec, config)
    files = made.files
    sources = typescript._generate(spec, config).files
    resource = files["src/shelf/resources/books.py"]

    # A response to HEAD never has content, whatever the operation's responses say, and the client gains a method for each new HTTP method in the order it defines them.
    returns = {
        part.split("(", 1)[0]: part.split(") -> ", 1)[1].split(":", 1)[0] for part in resource.split(" def ")[1:]
    }

    assert returns["exists"] == "None"
    assert returns["allowed"] == "BookAllowedResponse"
    assert resource.count("return self._head(\n") == 1
    assert resource.count("return self._options(\n") == 1
    assert files["src/shelf/_base_client.py"].count('method="head"') == 2
    assert (
        files["src/shelf/_resource.py"].count("self._head = client.head\n        self._options = client.options\n") == 2
    )

    assert "| 'head' | 'options';" in sources["src/internal/types.ts"]
    assert "  head<Rsp>(" in sources["src/client.ts"]
    assert "  options<Rsp>(" in sources["src/client.ts"]
    assert (
        "exists(options?: RequestOptions): APIPromise<void> {\n    return this._client.head('/books', {\n"
        in sources["src/resources/books.ts"]
    )

    # TRACE, which the Fetch standard forbids, is not sent.
    assert [diagnostic.location for diagnostic in made.diagnostics if diagnostic.code == "Endpoint/NotHttp"] == [
        "trace /books"
    ]


def test_both_targets_describe_enum_values_and_python_names_clashing_names_apart() -> None:
    spec = _spec_with(
        "a: {type: string, enum: [a, b], x-enum-descriptions: [Alpha, Beta]}, d: {type: boolean, enum: [true, false], x-enum-descriptions: {true: 'Yes'}}, c: {oneOf: [{const: x, description: Ex}, {const: y, description: Why}]}, foo-bar: {type: string}, foo_bar: {type: integer}"
    ).replace(b"    get:\n", b"    get:\n      parameters: [{name: timeout, in: query, schema: {type: integer}}]\n")
    made = python._generate(spec, _BOOKS_CONFIG)
    types = made.files["src/shelf/types/book_retrieve_response.py"]
    resource = made.files["src/shelf/resources/books.py"]
    interface = typescript._generate(spec, _BOOKS_CONFIG).files["src/resources/books.ts"]

    assert '"""`a`: Alpha\n\n    `b`: Beta\n    """' in types
    assert '"""`x`: Ex\n\n    `y`: Why\n    """' in types
    assert "   * `a`: Alpha\n   *\n   * `b`: Beta\n" in interface
    assert "   * `true`: Yes\n" in interface
    assert 'foo_bar_: Optional[str] = FieldInfo(alias="foo-bar", default=None)' in types
    assert "api_timeout: int | Omit = omit," in resource
    assert '"api_timeout": api_timeout' in resource
    assert {"Schema/PropertyNameCollision", "Python/RequestParamShadowsDefault"} <= {
        diagnostic.code for diagnostic in made.diagnostics
    }


def test_typescript_marks_each_deprecated_model_property_and_parameter_and_python_only_describes_them() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Legacy: {type: object, deprecated: true, x-pristine-sdk-deprecation-message: Use New instead., properties: {v: {type: string}}}
    Code: {type: string, deprecated: true}
paths:
  /d:
    post:
      parameters: [{name: q, in: query, deprecated: true, description: Old query., schema: {type: string}}]
      requestBody: {required: true, content: {application/json: {schema: {type: object, properties: {a: {type: string, deprecated: true}, c: {$ref: '#/components/schemas/Code'}}}}}}
      responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Legacy'}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {models: {legacy: Legacy, code: Code}, methods: {make: post /d}}}\n"
    made = python._generate(spec, config).files
    typed = typescript._generate(spec, config).files["src/resources/things.ts"]

    # A deprecated model says so where TypeScript declares it, and a deprecated property or parameter starts its comment with `@deprecated` though it has no reason.
    assert "/**\n * @deprecated Use New instead.\n */\nexport interface Legacy {" in typed
    assert "/**\n * @deprecated\n */\nexport type Code = string;" in typed
    assert "  /**\n   * @deprecated Query param: Old query.\n   */\n  q?: string;\n" in typed
    assert "  /**\n   * @deprecated Body param\n   */\n  a?: string;\n" in typed

    # Python's docstrings describe a deprecated model, property, or parameter as they would any other.
    assert "class Legacy(BaseModel):\n    v: Optional[str] = None\n" in made["src/shelf/types/legacy.py"]
    assert made["src/shelf/types/code.py"].endswith("Code: TypeAlias = str\n")
    assert "          q: Old query.\n\n          extra_headers:" in made["src/shelf/resources/things.py"]


def test_typescript_describes_a_nullable_reference_by_its_variant() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Retention: {type: string, enum: [a, b], description: Of the retention.}
    Meta: {anyOf: [{type: object, additionalProperties: {type: string}, description: Of the meta variant.}, {type: 'null'}]}
paths:
  /d:
    post:
      requestBody: {content: {application/json: {schema: {type: object, properties: {retention: {anyOf: [{$ref: '#/components/schemas/Retention', deprecated: true}, {type: 'null'}]}, meta: {$ref: '#/components/schemas/Meta'}}}}}}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {models: {meta: Meta}, methods: {make: post /d}}}\n"
    typed = typescript._generate(spec, config).files["src/resources/things.ts"]

    # A property that is one schema or `null` is deprecated where that schema is, and is described by it where the property says nothing, though it is a model.
    assert "  /**\n   * @deprecated Of the retention.\n   */\n  retention?: 'a' | 'b' | null;\n" in typed
    assert "  /**\n   * Of the meta variant.\n   */\n  meta?: Meta | null;\n" in typed


# endregion


# region ### Requests and responses ###
# region === Parameters and forms ===
def test_typescript_says_where_each_parameter_goes_where_they_go_to_more_than_one_place() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /a:
    post:
      parameters: [{name: q, in: query, description: The query., schema: {type: string}}]
      requestBody: {content: {application/json: {schema: {type: object, properties: {b: {type: string, description: The body.}, c: {oneOf: [{type: string, description: Of the text.}, {type: integer, description: Of the number.}]}, d: {type: string}}}}}}
      responses: {'204': {description: none}}
  /e:
    post:
      requestBody: {content: {application/json: {schema: {type: object, properties: {f: {type: string, description: Only the body.}}}}}}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\ntargets:\n  python: {package_name: shelf}\nresources: {things: {methods: {make: post /a, other: post /e}}}\n"
    typed = typescript._generate(spec, config).files["src/resources/things.ts"]
    params = python._generate(spec, config).files["src/shelf/types/thing_make_params.py"]

    # Each parameter names its place where they go to the query and the body, a parameter that says nothing names only its place, and a union that says nothing is described by its first variant.
    assert "  /**\n   * Query param: The query.\n   */\n  q?: string;\n" in typed
    assert "  /**\n   * Body param: The body.\n   */\n  b?: string;\n" in typed
    assert "  /**\n   * Body param: Of the text.\n   */\n  c?: string | number;\n" in typed
    assert "  /**\n   * Body param\n   */\n  d?: string;\n" in typed
    assert "  /**\n   * Only the body.\n   */\n  f?: string;\n" in typed
    assert '    c: Union[str, int]\n    """Of the text."""\n' in params


def test_a_body_that_is_a_union_of_objects_is_one_parameters_type_and_python_overload_for_each() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /accounts/{account_id}/reports:
    post:
      parameters:
        - {name: account_id, in: path, required: true, schema: {type: string}, description: The account.}
        - {name: dry_run, in: query, schema: {type: boolean}}
      requestBody: {required: true, content: {application/json: {schema: {oneOf: [{$ref: '#/components/schemas/Copyright'}, {type: object, description: Any other., properties: {act: {const: other}, note: {type: string}}, required: [act]}]}}}}
      responses: {'204': {description: none}}
components:
  schemas:
    Copyright:
      type: object
      required: [act, work]
      properties: {act: {const: copyright}, work: {type: string}, holder: {type: object, properties: {name: {type: string}}}}
"""
    config = b"organization: {name: shelf}\ntargets:\n  python: {package_name: shelf}\nresources: {reports: {models: {copyright: '#/components/schemas/Copyright'}, methods: {create: 'post /accounts/{account_id}/reports'}}}\n"
    made = python._generate(spec, config).files
    params = made["src/shelf/types/report_create_params.py"]
    methods = made["src/shelf/resources/reports.py"]
    tests = made["tests/api_resources/test_reports.py"]
    typed = typescript._generate(spec, config).files["src/resources/reports.ts"]

    # Each variant is a parameters type named after its model, else its index, with the types nested in it, and the method takes any of them.
    assert "ReportCreateParams: TypeAlias = Union[Copyright, Variant1]\n" in params
    assert "class CopyrightHolder(TypedDict, total=False):\n" in params
    assert "export type ReportCreateParams = ReportCreateParams.Copyright | ReportCreateParams.Variant1;\n" in typed
    assert "export declare namespace ReportCreateParams {\n  export interface Copyright {\n" in typed
    assert "    holder?: Copyright.Holder;\n" in typed
    assert "  /**\n   * Any other.\n   */\n  export interface Variant1 {\n" in typed
    assert "    /**\n     * Query param\n     */\n    dry_run?: boolean;\n" in typed

    # The method takes the path and query out of the parameters and sends the rest as the body.
    assert "create(accountID: string, params: ReportCreateParams, options?: RequestOptions)" in typed
    assert "const { dry_run, ...body } = params;\n" in typed
    assert "query: { dry_run },\n      body,\n" in typed

    # Python has an overload for each variant, and its implementation takes any argument of any of them, requiring one of each variant's sets.
    assert methods.count("    @overload\n    def create(\n") == 2
    assert '    @required_args(["act", "work"], ["act"])\n    def create(\n' in methods
    assert '        act: Literal["copyright"] | Literal["other"],\n        work: str | Omit = omit,\n' in methods
    assert "def test_method_create_overload_2(self, client: Shelf) -> None:\n" in tests


def test_a_union_body_takes_the_variants_of_the_unions_in_it_and_no_file_in_json() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /runs:
    post:
      requestBody:
        required: true
        content:
          application/json:
            schema:
              oneOf:
                - {$ref: '#/components/schemas/Copyright'}
                - {title: Speech, oneOf: [{type: string, format: binary}, {type: object, required: [audio], properties: {audio: {type: array, items: {type: number}}}}]}
                - oneOf:
                    - {type: object, title: Prompt, required: [prompt], properties: {prompt: {type: string}}}
                    - {type: object, required: [image], properties: {image: {type: string}}}
                    - {type: object, required: [video], properties: {video: {type: string}}}
      responses: {'204': {description: none}}
  /voices:
    post:
      requestBody:
        required: true
        content:
          multipart/form-data:
            schema:
              oneOf:
                - {type: object, title: Consent, required: [name, sample], properties: {name: {type: string}, sample: {type: string, format: binary}}}
                - {type: object, title: Prompt, required: [name, prompt], properties: {name: {type: string}, prompt: {type: string}}}
      responses: {'204': {description: none}}
components:
  schemas:
    Copyright: {type: object, required: [work], properties: {work: {type: string}}}
"""
    config = b"organization: {name: shelf}\ntargets:\n  python: {package_name: shelf}\nresources: {runs: {models: {copyright: '#/components/schemas/Copyright'}, methods: {create: post /runs, voice: post /voices}}}\n"
    made = python._generate(spec, config).files
    methods = made["src/shelf/resources/runs.py"]
    typed = typescript._generate(spec, config).files["src/resources/runs.ts"]

    # The variants of a union in the body take its place, a file is left out of a JSON body, and the one object left of a union takes its name. The others are named by their place.
    assert (
        '__all__ = ["RunCreateParams", "Copyright", "Speech", "Prompt", "Variant3", "Variant4"]\n'
        in made["src/shelf/types/run_create_params.py"]
    )
    assert "  | RunCreateParams.Variant3\n  | RunCreateParams.Variant4;\n" in typed
    assert '@required_args(["work"], ["audio"], ["prompt"], ["image"], ["video"])\n' in methods

    # A model that is a variant keeps its parameter version, and a call passes the parameters where each variant requires an argument.
    assert "class CopyrightParam(TypedDict, total=False):\n" in made["src/shelf/types/copyright_param.py"]
    assert "  create(body: RunCreateParams, options?: RequestOptions): APIPromise<void> {\n" in typed

    # A multipart body that is a union is one overload for each variant in Python, and taken whole in TypeScript.
    assert '@required_args(["name", "sample"], ["name", "prompt"])\n' in methods
    assert "export type RunVoiceParams = RunVoiceParams.Consent | RunVoiceParams.Prompt;\n" in typed
    assert "multipartFormRequestOptions(\n        {\n          body,\n          ...options,\n" in typed


def test_a_paginated_method_takes_a_union_body_and_returns_union_items_and_nested_page_types() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Cert: {type: object, required: [id], properties: {id: {type: string}}}
    Text: {type: object, required: [text], properties: {text: {type: string}}}
    Key: {type: object, required: [key], properties: {key: {type: integer}}}
paths:
  /query:
    post:
      parameters: [{name: offset, in: query, schema: {type: integer}}]
      requestBody: {required: true, content: {application/json: {schema: {oneOf: [{type: object, title: Single, required: [sql], properties: {sql: {type: string}}}, {type: object, title: Batch, required: [batch], properties: {batch: {type: array, items: {type: string}}}}]}}}}
      responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {data: {type: array, items: {type: object, properties: {rows: {type: integer}}}}}}}}}}
  /secrets:
    get:
      parameters: [{name: offset, in: query, schema: {type: integer}}]
      responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {data: {type: array, items: {oneOf: [{$ref: '#/components/schemas/Text'}, {$ref: '#/components/schemas/Key'}]}}}}}}}}
  /zones:
    get:
      parameters: [{name: offset, in: query, schema: {type: integer}}]
      responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {data: {type: array, items: {$ref: '#/components/schemas/Cert'}}}}}}}}
  /zones/certs:
    get:
      parameters: [{name: offset, in: query, schema: {type: integer}}]
      responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {data: {type: array, items: {$ref: '#/components/schemas/Cert'}}}}}}}}
"""
    config = b"""organization: {name: shelf}
targets:
  python: {package_name: shelf}
pagination:
  - name: offset_page
    type: offset
    request:
      offset: {type: integer, x-stainless-pagination-property: {purpose: offset_count_param}}
    response:
      data: {type: array, items: {}}
resources:
  things:
    methods: {query: {endpoint: post /query, paginated: offset_page}, secrets: {endpoint: get /secrets, paginated: offset_page}}
  zones:
    methods: {list: get /zones}
    subresources:
      certs:
        models: {cert: '#/components/schemas/Cert'}
        methods: {list: get /zones/certs}
"""
    made = python._generate(spec, config).files
    methods = made["src/shelf/resources/things.py"]
    typed = typescript._generate(spec, config).files

    # Each variant of a union body extends the page's parameters, and pyright matches no overload of an async method that pages to the awaitable function its wrappers take.
    assert "  export interface Single extends OffsetPageParams {\n" in typed["src/resources/things.ts"]
    assert (
        "        self.query = async_to_raw_response_wrapper(\n            things.query,  # pyright: ignore[reportArgumentType]\n"
        in methods
    )
    assert "        self.query = to_raw_response_wrapper(\n            things.query,\n        )\n" in methods

    # A union of items is not a class, so it is passed through `cast`.
    assert "            model=cast(Any, ThingSecretsResponse),\n" in methods

    # A page type that a nested resource declares is imported by its own name, as the method that returns it names it.
    zones = typed["src/resources/zones/zones.ts"]

    assert "import { Cert, CertListParams, Certs, CertsOffsetPage } from './certs';\n" in zones
    assert "  ): PagePromise<CertsOffsetPage, CertsAPI.Cert> {\n" in zones


def test_both_targets_serialize_parameters_in_their_openapi_styles() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /colors/{ids}:
    get:
      parameters:
        - {name: ids, in: path, required: true, style: label, explode: true, schema: {type: array, items: {type: string}}}
        - {name: a, in: query, style: form, explode: false, schema: {type: array, items: {type: string}}}
        - {name: b, in: query, schema: {type: array, items: {type: string}}}
        - {name: d, in: query, style: deepObject, explode: true, schema: {type: object, properties: {R: {type: integer}}}}
        - {name: f, in: query, style: pipeDelimited, explode: false, schema: {type: array, items: {type: string}}}
        - {name: X-Exp, in: header, explode: true, schema: {type: object, properties: {R: {type: integer}}}}
        - {name: Accept, in: header, schema: {type: string}}
        - {name: session, in: cookie, schema: {type: string}}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {colors: {methods: {list: 'get /colors/{ids}'}}}\n"
    made = python._generate(spec, config)
    methods = made.files["src/shelf/resources/colors.py"]
    resource = typescript._generate(spec, config).files["src/resources/colors.ts"]

    # Without `query_settings`, an array without a style is in the `form` style, exploded, as OpenAPI's default is.
    assert '"a": ("form", False, False),\n' in methods
    assert '"b": ("form", True, False),\n' in methods
    assert '"d": ("deepObject", True, False),\n' in methods
    assert '"f": ("pipeDelimited", False, False),\n' in methods
    assert "a: ['form', false, false],\n" in resource
    assert "b: ['form', true, false],\n" in resource
    assert "d: ['deepObject', true, false],\n" in resource
    assert "f: ['pipeDelimited', false, false],\n" in resource

    # A path, header, and cookie parameter are each serialized in their own style.
    assert 'ids=path_value("ids", maybe_transform(ids, SequenceNotStr[str]), style="label", explode=True)' in methods
    assert "pathValue('ids', ids, 'label', true)" in resource
    assert '"X-Exp": header_text(maybe_transform(x_exp, color_list_params.XExp), explode=True)' in methods
    assert "'X-Exp': xExp != null ? headerText(xExp, true) : undefined," in resource
    assert '"Cookie": cookie_text({"session": session}, {"session": ("form", True)}),' in methods
    assert "Cookie: cookieText({ session }, { session: ['form', true, false] })," in resource

    # A header parameter named `Accept`, `Content-Type`, or `Authorization` is ignored, as OpenAPI says, and reported.
    list_signature = methods.lower().split("def list(", 1)[1].split('"""', 1)[0]

    assert "accept" not in list_signature
    assert "accept?:" not in resource.lower()
    assert "'accept'" not in resource.lower()
    assert "Parameter/HeaderIgnored" in {diagnostic.code for diagnostic in made.diagnostics}


def test_both_targets_leave_out_a_header_the_client_sends_as_the_idempotency_key() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  parameters:
    key: {name: idempotency-key, in: header, schema: {type: string}}
paths:
  /colors:
    get:
      parameters: [{$ref: '#/components/parameters/key'}]
      responses: {'204': {description: none}}
    post:
      parameters: [{$ref: '#/components/parameters/key'}]
      responses: {'204': {description: none}}
"""
    config = b"""organization: {name: shelf}
client_settings: {idempotency: {header: Idempotency-Key}}
resources: {colors: {methods: {list: get /colors, create: post /colors}}}
"""
    made = python._generate(spec, config)
    methods = made.files["src/shelf/resources/colors.py"]
    resource = typescript._generate(spec, config).files["src/resources/colors.ts"]

    create_signature = methods.split("    def create(", 1)[1].split('"""', 1)[0]

    # The client sends its idempotency key in that header, of any case, so no method has a parameter for it, and a `GET`, which HTTP makes idempotent, sends none.
    assert "api_idempotency_key" not in methods
    assert "Python/RequestParamShadowsDefault" not in {diagnostic.code for diagnostic in made.diagnostics}
    assert "idempotency_key: str | None = None," in create_signature
    assert "create(options?: RequestOptions): APIPromise<void> {" in resource
    assert "list(options?: RequestOptions): APIPromise<void> {" in resource
    assert [diagnostic.location for diagnostic in made.diagnostics if diagnostic.code == "Parameter/HeaderIgnored"] == [
        "#/components/parameters/key"
    ]


def test_both_targets_name_a_bracketed_query_array_without_its_brackets_where_the_brackets_format_serializes_it() -> (
    None
):
    spec = b"""openapi: 3.0.3
info: {title: Shelf, version: 1.0.0}
paths:
  /books:
    get:
      parameters:
        - {name: 'tags[]', in: query, schema: {type: array, items: {type: string}}}
        - {name: 'id[]', in: query, style: form, explode: true, allowReserved: true, schema: {type: array, items: {type: string}}}
        - {name: 'pipe[]', in: query, style: pipeDelimited, explode: false, schema: {type: array, items: {type: string}}}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nquery_settings: {array_format: brackets}\nresources: {books: {methods: {list: get /books}}}\n"
    python_files = python._generate(spec, config).files
    params = python_files["src/shelf/types/book_list_params.py"]
    resource = typescript._generate(spec, config).files["src/resources/books.ts"]

    # The brackets format sends `tags` and an exploded `form` array as `id[]=a&id[]=b`, as their own style does, so both lose the brackets and their style; a pipe-delimited array keeps its name and style.
    assert "    tags: SequenceNotStr[str]\n" in params
    assert "    id: SequenceNotStr[str]\n" in params
    assert '    pipe: Annotated[SequenceNotStr[str], PropertyInfo(alias="pipe[]")]\n' in params
    assert '{"pipe[]": ("pipeDelimited", False, False)}' in python_files["src/shelf/resources/books.py"]
    assert "  id?: Array<string>;\n" in resource
    assert "  tags?: Array<string>;\n" in resource
    assert "  'pipe[]'?: Array<string>;\n" in resource

    # Without the brackets format, the exploded `form` array's own style serializes it under its own name.
    config = b"organization: {name: shelf}\nquery_settings: {array_format: comma}\nresources: {books: {methods: {list: get /books}}}\n"
    params = python._generate(spec, config).files["src/shelf/types/book_list_params.py"]

    assert '    id: Annotated[SequenceNotStr[str], PropertyInfo(alias="id[]")]\n' in params


def test_typescript_fills_each_place_of_a_path_variable() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /a/{id}/b/{id}:
    get:
      parameters: [{name: id, in: path, required: true, schema: {type: string}}]
      responses: {'204': {description: none}}
"""
    files = typescript._generate(
        spec, b"organization: {name: shelf}\nresources: {things: {methods: {get: 'get /a/{id}/b/{id}'}}}\n"
    ).files

    # A variable named twice in the route is filled at each place it is.
    assert "path`/a/${id}/b/${id}`" in files["src/resources/things.ts"]


def test_both_targets_refuse_an_empty_string_for_a_path_parameter_that_takes_one() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /k/{plain}/{choice}/{day}/{n}/{arr}:
    get:
      parameters:
        - {name: plain, in: path, required: true, schema: {type: string}}
        - {name: choice, in: path, required: true, schema: {type: string, enum: [a, b]}}
        - {name: day, in: path, required: true, schema: {type: string, format: date}}
        - {name: n, in: path, required: true, schema: {type: integer}}
        - {name: arr, in: path, required: true, schema: {type: array, items: {type: string}}}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {get: 'get /k/{plain}/{choice}/{day}/{n}/{arr}'}}}\n"
    methods = python._generate(spec, config).files["src/shelf/resources/things.py"]
    resource = typescript._generate(spec, config).files["src/resources/things.ts"]

    # An empty string would leave its segment of the path empty, so a parameter whose type takes a string refuses one, a date's too, and an enum, a number, and a list do not.
    for name in ("plain", "day"):
        assert f"Expected a non-empty value for `{name}`" in methods
        assert f"throw new Error(`Expected a non-empty value for \\`{name}\\`" in resource

    for name in ("choice", "n", "arr"):
        assert f"non-empty value for `{name}`" not in methods
        assert f"non-empty value for \\`{name}\\`" not in resource


def test_both_targets_serialize_form_and_multipart_bodies_as_their_encoding_says() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Address: {type: object, properties: {street: {type: string}}}
paths:
  /form:
    post:
      requestBody:
        required: true
        content:
          application/x-www-form-urlencoded:
            schema: {type: object, properties: {tags: {type: array, items: {type: string}}, address: {$ref: '#/components/schemas/Address'}, id: {type: string}}}
            encoding:
              tags: {style: form, explode: false}
              address: {style: deepObject, explode: true}
              id: {contentType: application/json}
      responses: {'204': {description: none}}
  /parts:
    post:
      requestBody:
        required: true
        content:
          multipart/form-data:
            schema: {type: object, required: [image], properties: {image: {type: string, format: binary}, doc: {$ref: '#/components/schemas/Address'}}}
            encoding:
              image: {contentType: image/png, headers: {X-Size: {schema: {type: integer}}}}
              doc: {contentType: application/xml}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {form: post /form, parts: post /parts}}}\n"
    made = python._generate(spec, config)
    methods = made.files["src/shelf/resources/things.py"]
    resource = typescript._generate(spec, config).files["src/resources/things.ts"]

    # A form body is serialized property by property as its encoding says, rather than as JSON.
    assert (
        '{"tags": ("form", False, False), "address": ("deepObject", True, False), "id": ("json", False, False)},'
        in methods
    )
    assert "body: formText(body, {\n        tags: ['form', false, false],\n" in resource

    # A multipart part takes the content type its encoding sets; one the SDKs cannot serialize in, and part headers, are reported.
    assert 'body=FormBody(body, {"image": ("text", False, False)}, {"image": "image/png"}),' in methods
    assert "{ image: ['text', false, false] },\n        { image: 'image/png' }," in resource
    assert {"Body/EncodingNotSupported", "Body/PartHeadersIgnored"} <= {
        diagnostic.code for diagnostic in made.diagnostics
    }


def test_both_targets_serialize_form_and_cookie_text_alike(tmp_path: Path) -> None:
    made = python._generate(_spec_with("a: {type: string}"), _BOOKS_CONFIG).files
    package = tmp_path / "shelf"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "_qs.py").write_text(made["src/shelf/_qs.py"])

    # The module is run on its own, with the names it imports from the SDK, so that the test needs none of the SDK's dependencies.
    (package / "_types.py").write_text(
        "from typing import Literal\n\nNotGiven = type(None)\nnot_given = None\nOmit = type(Ellipsis)\nArrayFormat = Literal['comma', 'repeat', 'indices', 'brackets']\nNestedFormat = Literal['dots', 'brackets']\n"
    )
    (package / "_utils").mkdir()
    (package / "_utils" / "__init__.py").write_text(
        "def flatten(items):\n    return [item for group in items for item in group]\n"
    )
    (package / "_utils" / "_json.py").write_text(
        "import json\n\n\ndef openapi_dumps(value):\n    return json.dumps(value, separators=(',', ':')).encode()\n"
    )

    # Each case is a form body and its encodings, or cookies and their styles, with the text both functions must return: RFC 1866 encoding for a form, with `+` for a space, and RFC 6570 encoding for a style.
    form = '{"id": "a b", "tags": ["x", "y"], "address": {"street": "1 Main"}, "flag": True, "none": None}'
    styled = '{"tags": ["x", "y"], "address": {"street": "1"}}'
    encodings = '{"tags": ("form", False, False), "address": ("deepObject", True, False)}'
    cookies = '{"sid": "a b;c", "tags": ["x", "y"]}'
    expected = [
        "id=a+b&tags=x&tags=y&address=%7B%22street%22%3A%221+Main%22%7D&flag=true&none=",
        "tags=x,y&address%5Bstreet%5D=1",
        "sid=a%20b%3Bc; tags=x; tags=y",
    ]
    script = (
        "import json\nfrom shelf._qs import form_text, cookie_text\n"
        f"print(json.dumps([form_text({form}, {{}}), form_text({styled}, {encodings}), cookie_text({cookies}, {{'sid': ('form', True), 'tags': ('form', True)}})]))\n"
    )
    stdout = subprocess.run(
        [sys.executable, "-c", script], cwd=tmp_path, capture_output=True, text=True, check=True
    ).stdout

    assert orjson.loads(stdout) == expected

    # NOTE(gotcha): Node transforms the TypeScript module, whose class has a parameter property, so the test needs Node 22.7 or later.
    query = typescript._generate(_spec_with("a: {type: string}"), _BOOKS_CONFIG).files["src/internal/utils/query.ts"]
    script = tmp_path / "query.mts"
    script.write_text(
        query.replace("import { ShelfError } from '../../core/error';", "class ShelfError extends Error {}")
        + "console.log(JSON.stringify([\n"
        + "  formText({ id: 'a b', tags: ['x', 'y'], address: { street: '1 Main' }, flag: true, none: null }),\n"
        + "  formText({ tags: ['x', 'y'], address: { street: '1' } }, { tags: ['form', false, false], address: ['deepObject', true, false] }),\n"
        + "  cookieText({ sid: 'a b;c', tags: ['x', 'y'] }, { sid: ['form', true, false], tags: ['form', true, false] }),\n"
        + "]));\n"
    )
    stdout = subprocess.run(
        ["node", "--experimental-transform-types", str(script)], capture_output=True, text=True, check=True
    ).stdout

    assert orjson.loads(stdout) == expected


def test_both_targets_serialize_a_query_parameter_whose_constant_is_an_array_in_its_style() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /t:
    get:
      parameters: [{in: query, name: pair, required: true, schema: {const: [1, 2]}}]
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {list: get /t}}}\n"
    model = python._generate(spec, config).files
    typed = typescript._generate(spec, config).files
    reason = "The mock server cannot parse the query parameter pair as its value, an array or object"

    # The constant is an array, so it is serialized in the form style rather than as one value, which the mock server cannot parse back.
    assert "query: styleQuery(query, { pair: ['form', true, false] })," in typed["src/resources/things.ts"]
    assert "query=style_query(" in model["src/shelf/resources/things.py"]
    assert f'@pytest.mark.skip(reason="{reason}")' in model["tests/api_resources/test_things.py"]
    assert f"// skipped: {reason}" in typed["tests/api-resources/things.test.ts"]


def test_both_targets_treat_an_all_of_of_strings_as_the_part_that_constrains_it() -> None:
    spec = b"""openapi: 3.0.3
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Timestamp: {type: string, format: date-time}
    Since:
      allOf:
        - {type: string, description: The start of the interval.}
        - $ref: '#/components/schemas/Timestamp'
paths:
  /events:
    get:
      parameters: [{name: since, in: query, schema: {$ref: '#/components/schemas/Since'}}]
      responses:
        '200': {description: ok, content: {application/json: {schema: {type: object, properties: {at: {$ref: '#/components/schemas/Since'}}}}}}
    post:
      requestBody: {content: {application/json: {schema: {type: object, properties: {starts: {type: array, items: {$ref: '#/components/schemas/Since'}}}}}}}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {events: {methods: {list: get /events, mark: post /events}}}\n"
    files = python._generate(spec, config).files
    resource = typescript._generate(spec, config).files["src/resources/events.ts"]

    # A part that sets only the type adds nothing to the other part's, so the value is a date and time and a single value the query serializes as it is. A request takes a list of such strings as a sequence other than a string.
    assert (
        '    since: Annotated[Union[str, datetime], PropertyInfo(format="iso8601")]\n'
        in files["src/shelf/types/event_list_params.py"]
    )
    assert "    at: Optional[datetime] = None\n" in files["src/shelf/types/event_list_response.py"]
    assert "style_query" not in files["src/shelf/resources/events.py"]
    assert "styleQuery" not in resource
    assert (
        '    starts: SequenceNotStr[Annotated[Union[str, datetime], PropertyInfo(format="iso8601")]]\n'
        in files["src/shelf/types/event_mark_params.py"]
    )


def test_both_targets_serialize_a_form_taken_whole_as_its_encoding_says() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /k:
    post:
      requestBody:
        required: true
        content:
          application/x-www-form-urlencoded:
            schema: {oneOf: [{type: object, required: [tags], properties: {tags: {type: array, items: {type: string}}}}, {type: object, required: [y], properties: {y: {type: integer}}}]}
            encoding: {tags: {style: pipeDelimited, explode: false}}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {tag: post /k}}}\n"
    resource = python._generate(spec, config).files["src/shelf/resources/things.py"]
    typed = typescript._generate(spec, config).files["src/resources/things.ts"]

    # A union of objects is a Python overload for each variant, and the body TypeScript takes whole, so the style its `encoding` sets for a property is passed with the form.
    assert '    @required_args(["tags"], ["y"])\n    def tag(\n' in resource
    assert (
        '                {"tags": ("pipeDelimited", False, False)},\n                {},\n            ),\n' in resource
    )
    assert "body: formText(body, { tags: ['pipeDelimited', false, false] })," in typed


# endregion


# region === Bodies, responses, and media types ===
def test_both_targets_return_no_value_for_a_successful_response_without_a_body() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /later:
    get:
      responses:
        '200': {description: none}
        '201': {description: made, content: {application/json: {schema: {type: object, properties: {id: {type: string}}}}}}
  /file:
    get:
      responses:
        '200': {description: ok, content: {application/octet-stream: {schema: {type: string, format: binary}}}}
        '204': {description: none}
  /note:
    get:
      responses:
        '200': {description: ok, content: {text/plain: {schema: {type: string}}}}
        '205': {description: none}
  /mixed:
    get:
      responses:
        '200': {description: ok, content: {application/json: {schema: {type: integer}}}}
        '201': {description: made, content: {text/plain: {schema: {type: string}}}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {later: get /later, file: get /file, note: get /note, mixed: get /mixed}}}\n"
    made = python._generate(spec, config)
    resource = made.files["src/shelf/resources/things.py"]
    typed = typescript._generate(spec, config).files["src/resources/things.ts"]

    # A body on a later status is the one parsed, and a status that declares none other than 204 or 205 is named to the runtime, which returns no value for it.
    assert ") -> Optional[ThingLaterResponse]:" in resource
    assert "empty_statuses=[200]," in resource
    assert "cast_to=cast(Any, Optional[ThingLaterResponse])," in resource
    assert "empty_statuses: List[int] = []" in made.files["src/shelf/_models.py"]
    assert "later(options?: RequestOptions): APIPromise<ThingLaterResponse | null> {" in typed
    assert "__emptyStatuses: [200]" in typed

    # A binary or text method returns no value for a response without a body, and is cast to its own type.
    assert ") -> Optional[BinaryAPIResponse]:" in resource
    assert ") -> Optional[AsyncBinaryAPIResponse]:" in resource
    assert "cast_to=BinaryAPIResponse," in resource

    assert ") -> Optional[str]:" in resource
    assert "text_response=True" in resource
    assert "cast_to=str," in resource
    assert "text_response: bool = False" in made.files["src/shelf/_models.py"]
    assert "file(options?: RequestOptions): APIPromise<Response | null> {" in typed
    assert "note(options?: RequestOptions): APIPromise<string | null> {" in typed

    # A body of a type the method does not parse is not in its return type, and is reported.
    assert ") -> ThingMixedResponse:" in resource
    assert "Response/MediaTypesDiffer" in {diagnostic.code for diagnostic in made.diagnostics}


def test_both_targets_return_every_successful_response_of_an_operation() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    A: {type: object, required: [a], properties: {a: {type: integer}}}
    B: {type: object, required: [b], properties: {b: {type: string}}}
    Wrapped: {type: object, required: [data], properties: {data: {$ref: '#/components/schemas/A'}}}
    Pair:
      type: object
      properties:
        pair: {type: array, prefixItems: [{type: string}, {type: integer}], items: false}
        full: {type: array, prefixItems: [{type: string}, {type: [integer, 'null']}], items: false, minItems: 2}
        short: {type: array, prefixItems: [{type: string}, {type: integer}, {type: boolean}], items: false, minItems: 1, maxItems: 2}
paths:
  /multi:
    get:
      responses:
        '200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/A'}}}}
        '201': {description: made, content: {application/json: {schema: {$ref: '#/components/schemas/B'}}}}
  /maybe:
    get:
      responses:
        '200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Wrapped'}}}}
        '204': {description: none}
  /same:
    get:
      responses:
        '200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Pair'}}}}
        '201': {description: made, content: {application/json: {schema: {$ref: '#/components/schemas/Pair'}}}}
"""
    config = b"organization: {name: shelf}\nsettings: {unwrap_response_fields: [data]}\nresources: {things: {methods: {multi: get /multi, maybe: get /maybe, same: get /same}}}\n"
    made = python._generate(spec, config)
    files = made.files
    resource = typescript._generate(spec, config).files["src/resources/things.ts"]

    # A method returns a union of the bodies of its successful responses where they differ, and `None` for one that has none, and the envelope of a body is unwrapped.
    assert "ThingMultiResponse: TypeAlias = Union[A, B]\n" in files["src/shelf/types/thing_multi_response.py"]
    assert "class B(BaseModel):\n    b: str\n" in files["src/shelf/types/thing_multi_response.py"]
    assert "class ThingMaybeResponse(BaseModel):\n    a: int\n" in files["src/shelf/types/thing_maybe_response.py"]
    assert "class ThingSameResponse(BaseModel):" in files["src/shelf/types/thing_same_response.py"]
    assert "cast_to=cast(Any, ThingMultiResponse)," in files["src/shelf/resources/things.py"]
    assert ") -> Optional[ThingMaybeResponse]:" in files["src/shelf/resources/things.py"]
    assert "post_parser=DataWrapper[Optional[ThingMaybeResponse]]._unwrapper," in files["src/shelf/resources/things.py"]
    assert ") -> ThingSameResponse:" in files["src/shelf/resources/things.py"]

    assert "export type ThingMultiResponse = ThingMultiResponse.A | ThingMultiResponse.B;" in resource
    assert "export interface ThingMaybeResponse {\n  a: number;\n}" in resource
    assert "maybe(options?: RequestOptions): APIPromise<ThingMaybeResponse | null> {" in resource
    assert (
        ".get<{ data: ThingMaybeResponse } | null>('/maybe', options)\n      ._thenUnwrap((obj) => obj && obj.data);"
        in resource
    )
    assert "same(options?: RequestOptions): APIPromise<ThingSameResponse> {" in resource
    assert "Method/EnvelopeNotInEveryResponse" not in {diagnostic.code for diagnostic in made.diagnostics}

    # An array whose `prefixItems` set each item's type, and that allows no other items, is a tuple of each length from its `minItems`, none by default, to its `maxItems`.
    pair = files["src/shelf/types/thing_same_response.py"]

    assert "pair: Union[Tuple[()], Tuple[str], Tuple[str, int], None] = None" in pair
    assert "full: Optional[Tuple[str, Optional[int]]] = None" in pair
    assert "short: Union[Tuple[str], Tuple[str, int], None] = None" in pair
    assert "pair?: [string?, number?];" in resource
    assert "full?: [string, number | null];" in resource
    assert "short?: [string, number?];" in resource


def test_both_targets_treat_a_response_that_offers_a_stream_beside_bytes_as_the_bytes() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Event: {type: object, required: [delta], properties: {delta: {type: string}}}
paths:
  /speech:
    post:
      responses:
        '200':
          description: ok
          content:
            text/event-stream: {schema: {$ref: '#/components/schemas/Event'}}
            application/octet-stream: {schema: {type: string, format: binary}}
  /events:
    get:
      responses:
        '200': {description: ok, content: {text/event-stream: {schema: {$ref: '#/components/schemas/Event'}}}}
"""
    config = (
        b"organization: {name: shelf}\nresources: {things: {methods: {speak: post /speech, events: get /events}}}\n"
    )
    module = python._generate(spec, config).files["src/shelf/resources/things.py"]
    resource = typescript._generate(spec, config).files["src/resources/things.ts"]

    # A response that offers a stream beside bytes returns the bytes, in whatever order the two are listed, and asks for them.
    speak = module[module.index("    def speak(") : module.index("class AsyncThingsResource")]

    assert ") -> BinaryAPIResponse:" in speak
    assert '"Accept": "application/octet-stream"' in speak
    assert "stream=True" not in speak
    assert "speak(options?: RequestOptions): APIPromise<Response> {" in resource
    assert "buildHeaders([{ Accept: 'application/octet-stream' }, options?.headers])" in resource

    # A response that is only a stream streams.
    assert ") -> Stream[ThingEventsResponse]:" in module
    assert "events(options?: RequestOptions): APIPromise<Stream<ThingEventsResponse>> {" in resource


def test_a_response_unwrapped_from_a_property_it_need_not_have_may_be_missing() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Item: {type: object, required: [id], properties: {id: {type: string}}}
paths:
  /opt:
    get:
      responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {data: {$ref: '#/components/schemas/Item'}}}}}}}
  /req:
    get:
      responses: {'200': {description: ok, content: {application/json: {schema: {type: object, required: [data], properties: {data: {$ref: '#/components/schemas/Item'}}}}}}}
"""
    config = b"organization: {name: shelf}\nsettings: {unwrap_response_fields: [data]}\nresources: {things: {models: {item: Item}, methods: {opt: get /opt, req: get /req}}}\n"
    made = python._generate(spec, config).files
    module = made["src/shelf/resources/things.py"]
    resource = typescript._generate(spec, config).files["src/resources/things.ts"]
    opt_method, req_method = module.split("def req(", 1)
    req_method = req_method.split("class AsyncThingsResource", 1)[0]

    assert "    ) -> Optional[Item]:\n" in opt_method
    assert "cast_to=cast(Type[Optional[Item]], DataWrapper[Optional[Item]])" in module
    assert "    ) -> Item:\n" in req_method
    assert "opt(options?: RequestOptions): APIPromise<Item | undefined> {" in resource
    assert "this._client.get<{ data?: Item }>('/opt', options)._thenUnwrap((obj) => obj.data)" in resource
    assert "req(options?: RequestOptions): APIPromise<Item> {" in resource

    # The example of a value that may be missing shows the value, not one of its properties.
    assert "print(item)\n" in made["README.md"]


def test_both_targets_send_each_body_in_its_media_type_and_leave_out_an_optional_one(tmp_path: Path) -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /xml:
    post:
      requestBody: {required: true, content: {application/xml: {schema: {type: object, properties: {a: {type: string}}}}}}
      responses: {'204': {description: none}}
  /lines:
    post:
      requestBody: {required: true, content: {application/x-ndjson: {schema: {type: array, items: {type: object}}}}}
      responses: {'204': {description: none}}
  /vendor:
    post:
      requestBody: {required: true, content: {application/vnd.shelf+json: {schema: {type: object, properties: {a: {type: string}}}}}}
      responses: {'204': {description: none}}
  /maybe:
    post:
      requestBody: {content: {application/json: {schema: {type: object, required: [a], properties: {a: {type: string}}}}}}
      responses: {'204': {description: none}}
  /any:
    put:
      requestBody: {required: true, content: {'*/*': {schema: {type: string, format: binary}}}}
      responses: {'204': {description: none}}
  /sent:
    post:
      requestBody: {content: {application/json: {schema: {type: object, required: [b], properties: {b: {type: string}, kind: {type: string, enum: [note], x-pristine-sdk-const: true}}}}}}
      responses: {'204': {description: none}}
  /upload:
    post:
      requestBody: {content: {multipart/form-data: {schema: {type: object, required: [file], properties: {file: {type: string, format: binary}}}}}}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {xml: post /xml, lines: post /lines, vendor: post /vendor, maybe: post /maybe, any: put /any, sent: post /sent, upload: post /upload}}}\n"
    made = python._generate(spec, config)
    methods = made.files["src/shelf/resources/things.py"]
    typescript_files = typescript._generate(spec, config).files
    resource = typescript_files["src/resources/things.ts"]

    # A structured body in a media type the SDKs cannot serialize, such as XML or JSON Lines, is the content the caller provides, and is reported.
    assert [diagnostic.code for diagnostic in made.diagnostics].count("Body/MediaTypeNotWritten") == 2
    assert methods.count("content=read_file_content(body) if isinstance(body, os.PathLike) else body,") == 3
    assert "export type ThingXmlParams = Uploadable;" in resource
    assert "export type ThingLinesParams = Uploadable;" in resource

    # A JSON body in a media type of its own is sent under that media type, and a body under a media range under the generic type of the range.
    assert '"Content-Type": "application/vnd.shelf+json"' in methods
    assert "'Content-Type': 'application/vnd.shelf+json'" in resource
    assert '"Content-Type": "application/octet-stream"' in methods
    assert "'Content-Type': 'application/octet-stream'" in resource
    any_method = methods.split("def any(", 1)[1].split("def ", 1)[0]

    assert '"Content-Type": "*/*"' not in any_method

    # A body the operation does not require is left out where the call passes none of its properties. Python takes each property by name, so none is required. TypeScript's parameters, which are only the body's properties, may be left out whole, so the property the body requires stays required.
    assert "        a: str | Omit = omit,\n" in methods
    assert '            body=maybe_transform({"a": a}, thing_maybe_params.ThingMaybeParams) or None,\n' in methods
    assert "  maybe(body?: ThingMaybeParams | null, options?: RequestOptions): APIPromise<void> {" in resource
    assert "export interface ThingMaybeParams {\n  a: string;\n}" in resource
    assert "{ body, __optionalBody: true, ...options," in resource.replace("\n      ", " ")

    # A multipart body the operation does not require is left out where the call passes none of its properties, and the form made of the others is sent, though it is not an object of properties.
    uploads = typescript_files["src/internal/uploads.ts"]

    assert methods.count("body=None if not (body or extracted_files) else body,") == 2
    assert "if not files and json_data is not None:" in made.files["src/shelf/_base_client.py"]
    assert (
        "multipartFormRequestOptions(\n        {\n          body,\n          __optionalBody: true,\n          ...options,"
        in resource
    )
    assert (
        "  if (opts.__optionalBody && Object.values(opts.body ?? {}).every((value) => value === undefined)) {\n    return { ...opts, body: undefined };\n  }"
        in uploads
    )
    assert "    __optionalBody: false,\n" in uploads

    # A request that sends no body has no content type, as Python leaves it out too.
    assert "    if (!body) reqHeaders.delete('content-type');\n" in typescript_files["src/client.ts"]

    # A body with a property the SDK always sends is always sent, so its required properties stay required.
    sent = methods.split("    def sent(", 1)[1].split("    def ", 1)[0]

    assert "        b: str,\n" in sent
    assert "or None" not in sent
    assert "export interface ThingSentParams {\n  b: string;" in resource

    # A response is parsed as JSON where its subtype is JSON, in any case, and not where it is one JSON value a line. Each test runs on its own in a script, so that neither needs its SDK's dependencies.
    media = [
        "application/json",
        "Application/Problem+JSON; charset=utf-8",
        "text/x-json",
        "application/x-ndjson",
        "application/json-seq",
        "text/plain",
    ]
    source = made.files["src/shelf/_utils/_json.py"]
    function = next(
        node for node in ast.parse(source).body if isinstance(node, ast.FunctionDef) and node.name == "is_json_media"
    )
    script = tmp_path / "media.py"
    script.write_text(
        f"{ast.get_source_segment(source, function)}\n\nprint([is_json_media(media) for media in {media!r}])\n"
    )
    stdout = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, check=True).stdout

    assert stdout.strip() == "[True, True, True, False, False, False]"

    parse = typescript._generate(spec, config).files["src/internal/parse.ts"]
    start = parse.index("    const subtype")
    script = tmp_path / "media.mjs"
    script.write_text(
        f"console.log(JSON.stringify({orjson.dumps(media).decode()}.map((contentType) => {{\n    const mediaType = contentType.split(';')[0].trim();\n"
        + parse[start : parse.index("\n", parse.index("const isJSON", start))]
        + "\n    return isJSON;\n  })));\n"
    )
    stdout = subprocess.run(["node", str(script)], capture_output=True, text=True, check=True).stdout

    assert orjson.loads(stdout) == [True, True, True, False, False, False]


def test_both_targets_recognize_a_media_type_in_any_case() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /up:
    post:
      requestBody: {required: true, content: {Multipart/Form-Data: {schema: {type: object, required: [file], properties: {file: {type: string, format: binary}}}}}}
      responses: {'200': {description: ok, content: {Application/JSON: {schema: {type: object, properties: {ok: {type: boolean}}}}}}}
  /bin:
    post:
      requestBody: {required: true, content: {Application/Octet-Stream: {schema: {type: string, format: binary}}}}
      responses: {'204': {description: none}}
  /events:
    get:
      responses: {'200': {description: ok, content: {Text/Event-Stream: {schema: {type: object, properties: {v: {type: integer}}}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {up: post /up, bin: post /bin, events: get /events}}}\nstreaming: {}\n"
    made = python._generate(spec, config)
    methods = made.files["src/shelf/resources/things.py"]
    resource = typescript._generate(spec, config).files["src/resources/things.ts"]

    # A multipart body, a body of bytes, and a stream of events are each recognized as one, whatever the case of their media type.
    assert methods.count('extra_headers = {"Content-Type": "multipart/form-data", **(extra_headers or {})}') == 2

    # Another multipart media type is sent as itself, with the parts named as in `multipart/form-data`.
    mixed = spec.replace(b"Multipart/Form-Data", b"multipart/mixed")
    mixed_methods = python._generate(mixed, config).files["src/shelf/resources/things.py"]
    mixed_resource = typescript._generate(mixed, config).files["src/resources/things.ts"]

    assert mixed_methods.count('extra_headers = {"Content-Type": "multipart/mixed", **(extra_headers or {})}') == 2
    assert (
        "multipartFormRequestOptions({ body, ...options }, this._client, {}, {}, 'multipart/mixed')" in mixed_resource
    )
    assert methods.count('extra_headers = {"Content-Type": "application/octet-stream", **(extra_headers or {})}') == 2
    assert ") -> Stream[ThingEventsResponse]:" in methods
    assert "multipartFormRequestOptions({ body, ...options }, this._client)" in resource
    assert "'Content-Type': 'application/octet-stream'" in resource
    assert "events(options?: RequestOptions): APIPromise<Stream<ThingEventsResponse>>" in resource
    assert not [diagnostic for diagnostic in made.diagnostics if diagnostic.level == "error"]


def test_both_targets_send_a_body_and_parse_a_response_of_a_media_range_as_a_type_that_has_its_schema() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /any:
    post:
      requestBody: {required: true, content: {'*/*': {schema: {type: object, properties: {v: {type: integer}}}}}}
      responses: {'200': {description: ok, content: {'*/*': {schema: {type: object, properties: {ok: {type: boolean}}}}}}}
  /app:
    post:
      requestBody: {required: true, content: {'application/*': {schema: {type: array, items: {type: integer}}}}}
      responses: {'200': {description: ok, content: {'*/*': {schema: {type: string}}}}}
  /image:
    post:
      requestBody: {required: true, content: {'image/*': {schema: {type: object}}}}
      responses: {'200': {description: ok, content: {'image/*': {schema: {type: string, format: binary}}}}}
  /words:
    post:
      requestBody: {required: true, content: {'*/*': {schema: {type: string}}}}
      responses: {'200': {description: ok, content: {text/plain: {schema: {type: string}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {any: post /any, app: post /app, image: post /image, words: post /words}}}\n"
    methods = python._generate(spec, config).files["src/shelf/resources/things.py"]
    resource = typescript._generate(spec, config).files["src/resources/things.ts"]

    # A structured value in a range that allows JSON is sent and parsed as JSON, and text as text.
    assert methods.count(") -> ThingAnyResponse:") == 2
    assert "this._client.post('/any', { body, ...options });" in resource
    assert methods.count("maybe_transform(body, Iterable[int]),") == 2
    assert methods.count('extra_headers = {"Accept": "*/*", **(extra_headers or {})}') == 2

    # A method that returns text asks for its media type.
    assert methods.count("cast_to=str,") == 4
    assert "buildHeaders([{ Accept: '*/*' }, options?.headers])" in resource
    assert methods.count('extra_headers = {"Accept": "text/plain", **(extra_headers or {})}') == 2
    assert methods.count('extra_headers = {"Content-Type": "text/plain", **(extra_headers or {})}') == 2
    assert "buildHeaders([{ Accept: 'text/plain', 'Content-Type': 'text/plain' }, options?.headers])" in resource

    # Any other value in a range of another type is bytes the caller provides.
    assert methods.count("body: FileContent,") == 2
    assert methods.count(") -> BinaryAPIResponse:") == 1
    assert "{ Accept: 'image/*', 'Content-Type': 'application/octet-stream' }" in resource


def test_both_targets_recognize_a_media_type_by_its_type_and_send_its_parameters() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /events:
    get:
      responses: {'200': {description: ok, content: {'Text/Event-Stream; charset=utf-8': {schema: {type: object, properties: {v: {type: integer}}}}}}}
  /lines:
    get:
      responses: {'200': {description: ok, content: {'application/x-ndjson; charset=utf-8': {schema: {type: object, properties: {v: {type: integer}}}}}}}
  /words:
    post:
      requestBody: {required: true, content: {'text/plain; charset=UTF-8': {schema: {type: string}}}}
      responses: {'200': {description: ok, content: {'application/json; charset=utf-8': {schema: {type: object, properties: {ok: {type: boolean}}}}}}}
  /form:
    post:
      requestBody: {required: true, content: {'application/x-www-form-urlencoded; charset=utf-8': {schema: {type: object, properties: {a: {type: string}}}}}}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {events: get /events, lines: get /lines, words: post /words, form: post /form}}}\nstreaming: {}\n"
    methods = python._generate(spec, config).files["src/shelf/resources/things.py"]
    resource = typescript._generate(spec, config).files["src/resources/things.ts"]

    # A stream, JSON lines, JSON, and a form are each recognized as one whatever their parameters, which are sent as declared.
    assert ") -> Stream[ThingEventsResponse]:" in methods
    assert ") -> JSONLStream[ThingLinesResponse]:" in methods
    assert "events(options?: RequestOptions): APIPromise<Stream<ThingEventsResponse>>" in resource
    assert "lines(options?: RequestOptions): APIPromise<Stream<ThingLinesResponse>>" in resource

    # A body is sent with its parameters in their own case.
    assert methods.count(") -> ThingWordsResponse:") == 2
    assert methods.count('extra_headers = {"Content-Type": "text/plain; charset=UTF-8", **(extra_headers or {})}') == 2
    assert "'Content-Type': 'text/plain; charset=UTF-8'" in resource
    assert methods.count('"Content-Type": "application/x-www-form-urlencoded; charset=utf-8"') == 2
    assert "'Content-Type': 'application/x-www-form-urlencoded; charset=utf-8'" in resource


def test_both_targets_send_the_properties_of_a_body_that_is_a_union_of_one_object_or_none_of_them() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /t:
    post:
      requestBody: {content: {application/json: {schema: {anyOf: [{type: object, properties: {from: {type: string}}}]}}}}
      responses: {'204': {description: none}}
  /u:
    post:
      requestBody: {required: true, content: {multipart/form-data: {schema: {type: object, properties: {id: {type: string, readOnly: true}}}}}}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {create: post /t, upload: post /u}}}\n"
    model = python._generate(spec, config)
    resource = typescript._generate(spec, config).files["src/resources/things.ts"]

    # The one object of the union provides the arguments, and its tests pass them by its properties.
    assert (
        '    from_: Annotated[str, PropertyInfo(alias="from")]\n'
        in model.files["src/shelf/types/thing_create_params.py"]
    )
    assert '            from_="from",\n' in model.files["tests/api_resources/test_things.py"]
    assert "  from?: string;" in resource

    # A body the operation requires is sent though a call can pass none of its properties.
    assert "multipartFormRequestOptions(\n        {\n          body: {},\n          ...options," in resource
    assert (
        "            maybe_transform({}, thing_upload_params.ThingUploadParams),\n"
        in model.files["src/shelf/resources/things.py"]
    )


def test_both_targets_send_a_whole_multipart_body_and_take_one_that_is_not_an_object_as_bytes() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /d:
    post:
      requestBody: {required: true, content: {multipart/form-data: {schema: {type: object, additionalProperties: {type: string, format: binary}}}}}
      responses: {'204': {description: none}}
  /f:
    post:
      requestBody: {required: true, content: {multipart/form-data: {schema: {oneOf: [{type: object, required: [file], properties: {file: {type: string, format: binary}}}, {type: object, required: [name], properties: {name: {type: string}}}]}}}}
      responses: {'204': {description: none}}
  /h:
    post:
      requestBody: {required: true, content: {multipart/form-data: {schema: {type: array, items: {type: integer}}}}}
      responses: {'204': {description: none}}
"""
    config = (
        b"organization: {name: shelf}\nresources: {things: {methods: {maps: post /d, either: post /f, raw: post /h}}}\n"
    )
    model = python._generate(spec, config).files
    resource = model["src/shelf/resources/things.py"]
    typed = typescript._generate(spec, config).files

    # A map the method takes whole is sent as the form, with the path to each of its values. A union of objects is a Python overload for each variant, sent with the paths to each variant's files, and a body TypeScript takes whole.
    assert "        body: Dict[str, FileTypes],\n" in resource
    assert (
        '        form = deepcopy_with_paths(\n            maybe_transform(body, Dict[str, FileTypes]),\n            [["<dict>"]],\n        )'
        in resource
    )
    assert '    @required_args(["file"], ["name"])\n    def either(\n' in resource
    assert 'extracted_files = extract_files(cast(Mapping[str, object], body), paths=[["file", "<or>"]])\n' in resource
    assert "  either(body: ThingEitherParams, options?: RequestOptions)" in typed["src/resources/things.ts"]
    assert "export interface Variant0 {\n    file: Uploadable;\n  }" in typed["src/resources/things.ts"]

    # A multipart body that is not an object has no names for its parts, so it is bytes the caller provides, sent as they are.
    assert _codes(spec, config)["Body/FormNotObject"] == "warning"
    assert (
        '            "/h",\n            content=read_file_content(body) if isinstance(body, os.PathLike) else body,'
        in resource
    )
    assert (
        "    return this._client.post('/h', {\n      body,\n      ...options,\n      headers: buildHeaders([{ Accept: '*/*', 'Content-Type': 'multipart/form-data' }, options?.headers]),"
        in typed["src/resources/things.ts"]
    )
    assert "which the mock server parses as a form" in model["tests/api_resources/test_things.py"]


# endregion


# region === Files and whole bodies ===
def test_python_marks_each_file_path_that_may_lead_to_another_value() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /m:
    post:
      requestBody:
        required: true
        content:
          multipart/form-data:
            schema:
              type: object
              required: [f]
              properties:
                f: {type: string, format: binary}
                u: {oneOf: [{type: string, format: binary}, {type: string}]}
                n: {type: [string, 'null'], format: binary}
                l: {type: array, items: {type: string, format: binary}}
                ul: {type: array, items: {anyOf: [{type: string, format: binary}, {type: string}]}}
                d: {type: object, properties: {f: {type: string, format: binary}}}
                t: {type: array, items: false, prefixItems: [{type: string}, {type: string, format: binary}]}
              additionalProperties: {type: string, format: binary}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {upload: post /m}}}\n"
    resource = python._generate(spec, config).files["src/shelf/resources/things.py"]

    # A value that only a file may be is refused where it is another, and one that a union, null, an item of `prefixItems`, or a named property beside the map's files may be stays a field.
    assert (
        '            [\n                ["f"],\n                ["d", "f"],\n                ["l"],\n                ["n", "<or>"],\n                ["t", "<array>", "<or>"],\n                ["u", "<or>"],\n                ["ul", "<array>", "<or>"],\n                ["<dict>", "<or>"],\n            ],\n'
        in resource
    )


def test_both_targets_send_a_body_taken_as_json_or_multipart_as_json_where_the_call_passes_no_file() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /u:
    post:
      requestBody:
        required: true
        content:
          application/json: {schema: {type: object, required: [name], properties: {name: {type: string}, file: {type: string, format: binary}}}}
          multipart/form-data: {schema: {type: object, required: [name], properties: {name: {type: string}, file: {type: string, format: binary}}}}
      responses: {'204': {description: none}}
  /j:
    post:
      requestBody: {required: true, content: {application/json: {schema: {type: object, properties: {name: {type: string}}}}}}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {upload: post /u, plain: post /j}}}\n"
    resource = python._generate(spec, config).files["src/shelf/resources/things.py"]
    typed = typescript._generate(spec, config).files

    # The multipart body may contain the file that JSON cannot, so it is the one taken, and it is sent as multipart only where the call passes a file.
    upload = resource.split("    def upload(", 1)[1].split("class AsyncThingsResource", 1)[0]

    assert "        file: FileTypes | Omit = omit,\n" in upload
    assert (
        '        if extracted_files:\n            extra_headers = {"Content-Type": "multipart/form-data", **(extra_headers or {})}\n'
        in upload
    )
    assert upload.count('"Content-Type": "multipart/form-data"') == 1
    assert "      uploadRequestOptions({\n        body,\n" in typed["src/resources/things.ts"]
    assert (
        "hasUploadableValue(opts.body) ? multipartFormRequestOptions(opts, undefined, encodings, partTypes) : opts;"
        in typed["src/internal/uploads.ts"]
    )

    # A JSON type of its own keeps its body, as the SDKs would send the call that passes no file as `application/json`.
    vendor = python._generate(
        spec.replace(b"          application/json: {schema", b"          application/vnd.shelf+json: {schema", 1),
        config,
    )

    assert '"Content-Type": "application/vnd.shelf+json"' in vendor.files["src/shelf/resources/things.py"]
    assert "extracted_files" not in vendor.files["src/shelf/resources/things.py"]

    # An SDK with no such operation has no such helper.
    alone = typescript._generate(
        spec.split(b"  /j:", 1)[0], b"organization: {name: shelf}\nresources: {things: {methods: {upload: post /u}}}\n"
    )
    json_only = typescript._generate(
        b"openapi: 3.1.0\ninfo: {title: Shelf, version: 1.0.0}\npaths:\n  /j:" + spec.split(b"  /j:", 1)[1],
        b"organization: {name: shelf}\nresources: {things: {methods: {plain: post /j}}}\n",
    )

    assert "uploadRequestOptions" in alone.files["src/internal/uploads.ts"]
    assert "uploadRequestOptions" not in json_only.files["src/internal/uploads.ts"]


def test_python_imports_a_model_of_a_resource_into_its_subresource() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components: {schemas: {B: {type: object, properties: {n: {type: integer}}}}}
paths:
  /things/{id}/parts:
    post:
      parameters: [{in: path, name: id, required: true, schema: {type: string}}]
      requestBody: {content: {application/json: {schema: {type: object, properties: {r: {$ref: '#/components/schemas/B'}}}}}}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {models: {b: B}, subresources: {parts: {methods: {make: 'post /things/{id}/parts'}}}}}\n"
    files = python._generate(spec, config).files

    # The parameter version of the model is in the `types` package itself, one folder above the subresource's parameters.
    assert "src/shelf/types/b_param.py" in files
    assert "from ...types.b_param import BParam\n" in files["src/shelf/resources/things/parts.py"]


def test_both_targets_take_a_json_body_of_raw_binary_as_a_string() -> None:
    spec = b"""openapi: 3.0.3
info: {title: Shelf, version: 1.0.0}
paths:
  /a:
    post:
      requestBody: {required: true, content: {application/json: {schema: {type: string, format: binary}}}}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {send: post /a}}}\n"
    resource = python._generate(spec, config).files["src/shelf/resources/things.py"]
    typed = typescript._generate(spec, config).files["src/resources/things.ts"]

    # JSON cannot contain raw bytes, so the body is a string, sent as JSON, rather than bytes sent as they are.
    assert "        body: str,\n" in resource
    assert "content=read_file_content" not in resource
    assert "export type ThingSendParams = string;" in typed


def test_both_targets_take_content_that_its_media_type_alone_describes() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /bytes:
    post:
      requestBody: {required: true, content: {application/octet-stream: {}}}
      responses: {'204': {description: none}}
  /string:
    post:
      requestBody: {required: true, content: {application/octet-stream: {schema: {type: string}}}}
      responses: {'204': {description: none}}
  /image:
    post:
      requestBody: {required: true, content: {image/png: {}}}
      responses: {'200': {description: ok, content: {text/plain: {}}}}
  /text:
    post:
      requestBody: {required: true, content: {text/plain: {}}}
      responses: {'204': {description: none}}
  /json:
    post:
      requestBody: {required: true, content: {application/json: {schema: {type: string, contentMediaType: image/png}}}}
      responses: {'204': {description: none}}
  /download:
    get:
      responses: {'200': {description: ok, content: {application/octet-stream: {}}}}
  /png:
    post:
      requestBody: {required: true, content: {image/png: {schema: {type: string}}}}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {bytes: post /bytes, string: post /string, image: post /image, text: post /text, json: post /json, download: get /download, png: post /png}}}\n"
    made = python._generate(spec, config)
    resource = made.files["src/shelf/resources/things.py"]
    generated = typescript._generate(spec, config).files
    typed = generated["src/resources/things.ts"]

    # The mock server cannot produce bytes of no schema, which the Python tests of a binary response mock themselves.
    assert (
        "  // skipped: The mock server cannot produce a response of application/octet-stream that has no schema\n  test.skip('download',"
        in generated["tests/api-resources/things.test.ts"]
    )
    download_test = made.files["tests/api_resources/test_things.py"].split("def test_method_download")[1][:300]

    assert "skip" not in download_test

    # Content of no schema is a file, or text where its media type is text, and JSON cannot contain raw bytes.
    assert not [diagnostic for diagnostic in made.diagnostics if diagnostic.level == "error"]
    assert resource.count("        body: FileContent,\n") == 8
    assert resource.count("        body: str,\n") == 4
    assert "    ) -> str:\n" in resource

    assert "export type ThingBytesParams = Uploadable;" in typed
    assert "export type ThingStringParams = Uploadable;" in typed
    assert "export type ThingImageParams = Uploadable;" in typed
    assert "export type ThingTextParams = string;" in typed
    assert "export type ThingJsonParams = string;" in typed
    assert "export type ThingPngParams = Uploadable;" in typed
    assert "image(body: ThingImageParams, options?: RequestOptions): APIPromise<string>" in typed


def test_both_targets_send_a_body_files_or_a_stream_with_any_http_method() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /a:
    get:
      requestBody: {required: true, content: {application/json: {schema: {type: object, required: [x], properties: {x: {type: string}}}}}}
      responses: {'200': {description: ok, content: {application/json: {schema: {type: string}}}}}
  /c:
    delete:
      requestBody: {required: true, content: {multipart/form-data: {schema: {type: object, required: [f], properties: {f: {type: string, format: binary}}}}}}
      responses: {'204': {description: none}}
  /e:
    patch:
      responses: {'200': {description: ok, content: {text/event-stream: {schema: {type: object, properties: {v: {type: string}}}}}}}
  /p:
    post:
      parameters: [{in: query, name: offset, schema: {type: integer}}]
      requestBody: {required: true, content: {multipart/form-data: {schema: {type: object, required: [f], properties: {f: {type: string, format: binary}}}}}}
      responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {data: {type: array, items: {type: string}}}}}}}}
"""
    pages = b"pagination:\n  - {name: page, type: offset, request: {offset: {type: integer, x-stainless-pagination-property: {purpose: offset_count_param}}}, response: {data: {type: array, items: {}, x-stainless-pagination-property: {purpose: items}}}}\n"
    config = (
        b"organization: {name: shelf}\n"
        + pages
        + b"resources: {things: {methods: {find: get /a, drop: delete /c, watch: patch /e, upload: {endpoint: post /p, paginated: page}}}}\n"
    )
    files = python._generate(spec, config).files
    resource = files["src/shelf/resources/things.py"]
    base = files["src/shelf/_base_client.py"]
    client = typescript._generate(spec, config).files["src/client.ts"]

    # The client's methods for GET, DELETE, and PATCH take no body, files, or stream respectively, so these methods send through `_send`, and a GET request sends the body it has.
    assert (
        '        return self._send(\n            "get",\n            "/a",\n            body=maybe_transform('
        in resource
    )
    assert (
        '        return self._send(\n            "delete",\n            "/c",\n            body=body,\n            files=extracted_files,'
        in resource
    )
    assert '        return self._send(\n            "patch",\n            "/e",' in resource
    assert "        self._send = client._send\n" in files["src/shelf/_resource.py"]
    assert "    def _send(\n        self,\n        method: str,\n" in base
    assert "    async def _send(\n        self,\n        method: str,\n" in base
    assert '            options.method.lower() != "get"\n            or options.content is not None\n' in base

    # A paginated method's files are sent with every page it requests.
    assert (
        '        files: RequestFiles | None = None,\n        options: RequestOptions = {},\n        method: str = "get",\n    ) -> SyncPageT:'
        in base
    )
    assert "    opts?: PromiseOrValue<RequestOptions>,\n  ): Pagination.PagePromise<PageClass, Item> {" in client


def test_both_targets_take_an_optional_file_a_null_body_and_the_extra_properties_of_a_parameter() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /file:
    post:
      requestBody: {content: {image/png: {schema: {type: string, format: binary}}}}
      responses: {'204': {description: none}}
  /null:
    post:
      requestBody: {required: true, content: {application/json: {schema: {type: [object, 'null'], properties: {a: {type: string}}}}}}
      responses: {'204': {description: none}}
  /nulls:
    post:
      requestBody: {required: true, content: {application/json: {schema: {type: [array, 'null'], items: {type: string}}}}}
      responses: {'204': {description: none}}
  /extra:
    post:
      requestBody:
        required: true
        content:
          application/json:
            schema:
              type: object
              properties:
                meta: {type: object, properties: {k: {type: string}}, additionalProperties: {type: integer}}
                open: {type: object, properties: {k: {type: string}}, additionalProperties: true}
                closed: {type: object, properties: {k: {type: string}}}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {file: post /file, nulled: post /null, nulls: post /nulls, extra: post /extra}}}\n"
    python_files = python._generate(spec, config).files
    resource = python_files["src/shelf/resources/things.py"]
    params = python_files["src/shelf/types/thing_extra_params.py"]

    typed = typescript._generate(spec, config).files["src/resources/things.ts"]

    # A file body the operation does not require may be left out, and then no content is sent.
    assert "        body: FileContent | Omit = omit,\n" in resource
    assert "content=None\n            if isinstance(body, Omit)\n            else read_file_content(body)\n" in resource
    assert "  file(body?: ThingFileParams | null, options?: RequestOptions)" in typed

    # An object body that may be `null` takes its properties as the arguments, and another body that may be is taken whole in Python, so that a call can send `null`.
    assert 'body=maybe_transform({"a": a}, thing_nulled_params.ThingNulledParams),' in resource
    assert "        body: Optional[SequenceNotStr[str]],\n" in resource
    assert "body=json_null if body is None else maybe_transform(body, SequenceNotStr[str])" in resource

    # A parameter that allows properties it does not name takes them as its extra items, and may be any mapping too, as type checkers refuse extra items; one that does not takes neither.
    assert "    meta: Union[Meta, Mapping[str, object]]\n" in params
    assert "    open: Union[Open, Mapping[str, object]]\n" in params
    assert "    closed: Closed\n" in params
    assert "class Meta(  # type: ignore[call-arg]\n    TypedDict,\n    total=False,\n    extra_items=object," in params
    assert "class Open(  # type: ignore[call-arg]\n" in params
    assert "class Closed(TypedDict, total=False):\n" in params


# endregion


# region === Names of types and fields ===
def test_both_targets_name_a_property_apart_from_what_the_language_or_every_object_has() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Odd: {type: object, properties: {model_config: {type: string}, to_dict: {type: string}, validate: {type: string}, __hidden: {type: string}}}
paths:
  /odd:
    post:
      parameters:
        - {name: constructor, in: query, schema: {type: string}}
        - {name: __secret, in: query, schema: {type: string}}
      requestBody: {required: true, content: {application/json: {schema: {$ref: '#/components/schemas/Odd'}}}}
      responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Odd'}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {models: {odd: Odd}, methods: {echo: post /odd}}}\n"
    files = python._generate(spec, config).files
    resource = typescript._generate(spec, config).files["src/resources/things.ts"]
    model = files["src/shelf/types/odd.py"]

    # A Python model field named as an attribute of every model gets a trailing underscore, and a name Python would rename inside a class keeps one leading underscore.
    assert 'model_config_: Optional[str] = FieldInfo(alias="model_config", default=None)' in model
    assert 'to_dict_: Optional[str] = FieldInfo(alias="to_dict", default=None)' in model
    assert 'validate_: Optional[str] = FieldInfo(alias="validate", default=None)' in model
    assert "        _secret: str | Omit = omit,\n" in files["src/shelf/resources/things.py"]

    # A TypeScript parameter named as a member of every object allows the member, and is taken from the call's own properties.
    assert "  constructor?: string | globalThis.Object['constructor'];\n" in resource
    assert "= Object.assign(Object.create(null), params) as {" in resource


def test_a_client_method_or_top_level_resource_never_replaces_a_member_of_the_client() -> None:
    spec = b"openapi: 3.1.0\ninfo: {title: Shelf, version: 1.0.0}\npaths: {/a: {get: {responses: {'204': {description: none}}}}}\n"
    config = b"organization: {name: shelf}\nclient_settings: {opts: {api_key: {type: string, nullable: true}}}\nresources: {$client: {methods: {get: get /a, copy: get /a, build_url: get /a, api_key: get /a, things: get /a, fine: get /a}}, things: {methods: {list: get /a}}}\n"
    made = python._generate(spec, config)

    # Each method that would replace a member or option of either client, or a resource, is left out, and the rest are kept.
    left_out = [diagnostic.location for diagnostic in made.diagnostics if diagnostic.code == "Method/NameNotValid"]

    assert left_out == ["get", "copy", "build_url", "api_key", "things"]
    assert "    def fine(\n" in made.files["src/shelf/_client.py"]

    with pytest.raises(ValueError, match="The resource timeout has the name of a member or option of the client"):
        python._generate(spec, b"organization: {name: shelf}\nresources: {timeout: {methods: {list: get /a}}}\n")

    # Every public member each client defines, with every feature the features fixture turns on, is among those a name is checked against.
    features = Path(__file__).parent / "fixtures" / "features"
    spec, config = (features / "spec.yaml").read_bytes(), (features / "config.yaml").read_bytes()
    files = python._generate(spec, config).files
    package = next(path.split("/")[1] for path in files if path.endswith("/_client.py"))
    settings = _load(config)
    resources = set(cast(dict[str, object], settings["resources"]))
    options = set(cast(dict[str, dict[str, object]], settings.get("client_settings", {})).get("opts", {}))
    members: set[str] = set()

    for path in (f"src/{package}/_base_client.py", f"src/{package}/_client.py"):
        for class_def in ast.parse(files[path]).body:
            if isinstance(class_def, ast.ClassDef) and class_def.name in (
                "BaseClient",
                "SyncAPIClient",
                "AsyncAPIClient",
                "Shelf",
                "AsyncShelf",
            ):
                members |= {
                    node.name for node in class_def.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                }
                members |= {
                    node.attr
                    for node in ast.walk(class_def)
                    if isinstance(node, ast.Attribute)
                    and isinstance(node.value, ast.Name)
                    and node.value.id == "self"
                    and isinstance(node.ctx, ast.Store)
                }

    public = {name for name in members if not name.startswith("_")} - resources - options

    assert public <= _PYTHON_CLIENT_MEMBERS, public - _PYTHON_CLIENT_MEMBERS

    client = typescript._generate(spec, config).files["src/client.ts"]
    body = client[client.index("export class Shelf ") :]
    declared = set(
        re.findall(
            r"^  (?:(?:protected|private|public|readonly|async|override)\s+)*([A-Za-z$][\w$]*)\s*[(<:=?!;]", body, re.M
        )
    )
    camel = {re.sub(r"_(\w)", lambda match: match[1].upper(), name) for name in resources | options}

    assert declared - camel <= _TYPESCRIPT_CLIENT_MEMBERS, declared - camel - _TYPESCRIPT_CLIENT_MEMBERS

    # Every member of each client, every parameter of its constructor and `copy`, every outer name their bodies use, and every variable `copy` binds is among those a client option is named apart from.
    scope: set[str] = set()

    for class_def in ast.parse(files[f"src/{package}/_client.py"]).body:
        if isinstance(class_def, ast.ClassDef) and class_def.name in ("Shelf", "AsyncShelf"):
            for function in class_def.body:
                if isinstance(function, ast.FunctionDef) and function.name in ("__init__", "copy"):
                    arguments = function.args
                    taken = {arg.arg for arg in [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs]}

                    nodes = [node for statement in function.body for node in ast.walk(statement)]
                    bound = {
                        node.id for node in nodes if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)
                    }
                    bound |= {node.name for node in nodes if isinstance(node, ast.ExceptHandler) and node.name}

                    loaded = {
                        node.id for node in nodes if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
                    }
                    scope |= taken | (loaded - bound - taken)

                    if function.name == "copy":
                        scope |= bound

    own_names = {python._identifier(name) for name in options} | resources | {"ShelfError"}

    assert (members | scope) - own_names <= python._CLIENT_NAMES, (members | scope) - own_names - python._CLIENT_NAMES

    # The TypeScript client's constructor and `withOptions` bind the same names in their own scope, and use the same outer names, whatever the options.
    start = body.index("  constructor(")
    code = body[start : body.index("\n  }\n", body.index("  withOptions("))]
    code = "\n".join(line for line in code.splitlines() if not line.lstrip().startswith(("*", "/*")))
    code = re.sub(r"'(?:[^'\\\n]|\\.)*'|\"(?:[^\"\\\n]|\\.)*\"|`[^`]*`", "''", code)
    code = re.sub(r"/\*.*?\*/|//[^\n]*", "", code)

    destructured = code[code.index("constructor({") : code.index("}: ClientOptions")]
    bound_names = set(re.findall(r"^    (?:\.\.\.)?([A-Za-z_$][\w$]*)\s*(?:=|,|$)", destructured, re.M))
    bound_names |= set(re.findall(r"^    (?:const|let) ([A-Za-z_$][\w$]*)", code, re.M))

    imported = {
        name.strip().removeprefix("type ").split(" as ")[-1].strip()
        for import_list in re.findall(r"import (?:type )?\{([^}]*)\}", client)
        for name in import_list.split(",")
        if name.strip()
    }
    imported |= set(re.findall(r"import \* as (\w+)", client))

    script = "console.log(JSON.stringify(Object.getOwnPropertyNames(globalThis)))"
    node_globals = orjson.loads(subprocess.run(["node", "-e", script], capture_output=True, check=True).stdout)
    outer = imported | set(node_globals)
    outer_used = set(re.findall(r"(?<![\w$.#])[A-Za-z_$][\w$]*", code)) & outer

    used = {name for name in bound_names | outer_used if not name[:1].isupper()}

    assert used - camel <= typescript._CLIENT_NAMES, used - camel - typescript._CLIENT_NAMES


def test_both_targets_name_a_field_of_a_page_apart_from_the_members_every_page_has() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    B: {type: object, properties: {'@id': {type: string}, _json: {type: string}}}
paths:
  /items:
    get:
      parameters: [{name: page-token, in: query, schema: {type: string}}]
      responses:
        '200':
          description: ok
          content:
            application/json:
              schema:
                type: object
                properties: {class: {type: array, items: {type: string}}, next-token: {type: string}, has_next_page: {type: boolean}, hasNextPage: {type: boolean}, json: {type: integer}, object: {type: string}, meta: {}}
  /ids:
    get:
      parameters: [{name: starting_after, in: query, schema: {type: string}}]
      responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {data: {type: array, items: {$ref: '#/components/schemas/B'}}}}}}}}
"""
    config = b"""organization: {name: shelf}
pagination:
  - name: token_page
    type: cursor
    request: {page-token: {type: string, x-stainless-pagination-property: {purpose: next_cursor_param}}}
    response:
      class: {type: array, items: {}, x-stainless-pagination-property: {purpose: items}}
      next-token: {type: string, x-stainless-pagination-property: {purpose: next_cursor_field}}
      has_next_page: {type: boolean, x-stainless-pagination-property: {purpose: has_next_page}}
      hasNextPage: {type: boolean}
      json: {type: integer}
      object: {type: string}
      meta: {}
  - name: id_page
    type: cursor_id
    request: {starting_after: {type: string, x-stainless-pagination-property: {purpose: next_cursor_id_param}}}
    response:
      data:
        type: array
        items: {type: object, properties: {'@id': {type: string, x-stainless-pagination-property: {purpose: cursor_item_id}}}}
        x-stainless-pagination-property: {purpose: items}
resources:
  things:
    models: {b: B}
    methods:
      list: {endpoint: get /items, paginated: true, pagination: token_page}
      ids: {endpoint: get /ids, paginated: true, pagination: id_page}
"""
    made = python._generate(spec, config).files
    pages = made["src/shelf/pagination.py"]
    ast.parse(pages)

    # Python names a field for its property by the alias, apart from what every page and every model has, and gets it by that name.
    assert '    class_: List[_T] = FieldInfo(alias="class")\n' in pages
    assert '    next_token: Optional[str] = FieldInfo(alias="next-token", default=None)\n' in pages
    assert '    has_next_page_: Optional[bool] = FieldInfo(alias="has_next_page", default=None)\n' in pages
    assert '    json_: Optional[int] = FieldInfo(alias="json", default=None)\n' in pages

    # A field named `object` binds the name before the types after it are evaluated, so they name the type by an alias.
    assert "from builtins import object as _object\n" in pages
    assert "    object: Optional[str] = None\n    meta: Optional[_object] = None\n" in pages
    assert "        has_next = self.has_next_page_\n" in pages
    assert '        return PageInfo(params={"page-token": next_cursor})\n' in pages

    # An item's identifier is taken by its property from a mapping and by its field from a model, which drops the `@`.
    assert 'item_id = item.get("@id") if is_mapping(item) else getattr(item, "id", None)' in pages
    assert '    api_json: Optional[str] = FieldInfo(alias="_json", default=None)\n' in made["src/shelf/types/b.py"]

    # TypeScript renames only what would replace a member of every page, and the page leaves that name out of the body type it implements.
    pages = typescript._generate(spec, config).files["src/core/pagination.ts"]

    assert "  hasNextPage_: boolean;\n" in pages
    assert "    this.hasNextPage_ = body?.hasNextPage;\n" in pages
    assert "  has_next_page: boolean;\n" in pages
    assert "implements Omit<TokenPageResponse<Item>, 'hasNextPage'>" in pages


def test_both_targets_keep_a_markdown_list_order_a_token_after_an_id_and_keep_digits_with_their_word() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Event: {type: object, properties: {name: {type: string}, token: {type: string}, kind: {type: string}, id: {type: string}, amount: {type: integer}}, required: [kind, token, amount]}
    conditional-3ds-action-parameters:
      type: object
      properties:
        state:
          type: string
          description: "Account state:\\n  * `ACTIVE` - Account is able to transact and create new cards, and to do a great many other things.\\n  * `PAUSED` - Paused.\\n    - nested\\n\\n1. first\\n2. second"
        method: {type: string, description: "The method chosen.\\n\\nEmail = \\"EMAIL\\""}
paths:
  /events:
    get:
      parameters: [{name: q, in: query, schema: {type: string}}]
      responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Event'}}}}}
  /params: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/conditional-3ds-action-parameters'}}}}}}}
"""
    config = b"""organization: {name: shelf}
resources:
  v2:
    models: {event: '#/components/schemas/Event', conditional_3ds_action_parameters: '#/components/schemas/conditional-3ds-action-parameters'}
    methods: {list_events: get /events, params: get /params}
"""
    files = python._generate(spec, config).files
    model = files["src/shelf/types/conditional_3ds_action_parameters.py"]

    # A Markdown list keeps its items, each with its later lines and the items nested in it indented under its text, and a quote before a line break is not escaped.
    assert (
        '    """Account state:\n\n    - `ACTIVE` - Account is able to transact and create new cards, and to do a great\n      many other things.\n    - `PAUSED` - Paused.\n      - nested\n\n    1. first\n    2. second\n    """'
        in model
    )
    assert '    """The method chosen.\n\n    Email = "EMAIL"\n    """' in model

    # An `id` comes first and a `token` first among the required properties, and the digits of `v2` and `3ds` stay with their words.
    assert (
        "    id: Optional[str] = None\n\n    token: str\n\n    amount: int\n\n    kind: str\n\n    name: Optional[str] = None\n"
        in files["src/shelf/types/event.py"]
    )
    assert "class Conditional3DSActionParameters(BaseModel):" in model
    assert "class V2ListEventsParams(TypedDict, total=False):" in files["src/shelf/types/v2_list_events_params.py"]

    resource = typescript._generate(spec, config).files["src/resources/v2.ts"]

    assert (
        "   * Account state:\n   *\n   * - `ACTIVE` - Account is able to transact and create new cards, and to do a great\n   *   many other things.\n   * - `PAUSED` - Paused.\n   *   - nested\n   *\n   * 1. first\n   * 2. second\n   */"
        in resource
    )
    assert (
        "export interface Event {\n  id?: string;\n\n  token: string;\n\n  amount: number;\n\n  kind: string;\n\n  name?: string;\n}"
        in resource
    )
    assert "export interface Conditional3DSActionParameters {" in resource


def test_both_targets_extend_a_model_a_part_narrows_or_a_schema_only_wraps() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Base: {type: object, properties: {id: {type: string}, type: {type: string}}, required: [id, type]}
    payment-created: {title: Payment created, allOf: [{$ref: '#/components/schemas/Base'}], examples: [{id: a, type: b}]}
    Narrow:
      allOf:
        - $ref: '#/components/schemas/Base'
        - {type: object, properties: {type: {type: string, const: file.deleted}, data: {type: object, properties: {fileId: {type: string}}}}, required: [type]}
    Loose:
      allOf:
        - $ref: '#/components/schemas/Base'
        - {type: object, properties: {type: {type: string, const: file.deleted}}}
    Wrapped:
      allOf:
        - {type: object, properties: {event_type: {type: string, const: payment.created}}, required: [event_type]}
        - $ref: '#/components/schemas/payment-created'
paths:
  /narrow: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Narrow'}}}}}}}
  /loose: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Loose'}}}}}}}
  /wrapped: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Wrapped'}}}}}}}
"""
    config = b"""organization: {name: shelf}
resources:
  events:
    models: {base: '#/components/schemas/Base', narrow: '#/components/schemas/Narrow', loose: '#/components/schemas/Loose', wrapped: '#/components/schemas/Wrapped'}
    methods: {narrow: get /narrow, loose: get /loose, wrapped: get /wrapped}
"""
    files = python._generate(spec, config).files

    # A part that narrows a property of the model to a single value redefines it, which a type checker reports, and a schema that is only an `allOf` of a model with a title and examples is that model.
    assert (
        'class NarrowData(BaseModel):\n    file_id: Optional[str] = FieldInfo(alias="fileId", default=None)\n\n\nclass Narrow(Base):\n    type: Literal["file.deleted"]  # type: ignore\n'
        in files["src/shelf/types/narrow.py"]
    )
    assert 'class Wrapped(Base):\n    event_type: Literal["payment.created"]\n' in files["src/shelf/types/wrapped.py"]

    # A part that leaves out a property the model requires cannot narrow it, so its class has every property.
    assert "class Loose(BaseModel):" in files["src/shelf/types/loose.py"]

    resource = typescript._generate(spec, config).files["src/resources/events.ts"]

    assert "export interface Narrow extends Base {\n  type: 'file.deleted';\n" in resource
    assert "export interface Wrapped extends Base {\n  event_type: 'payment.created';\n}" in resource
    assert "export interface Loose {" in resource


def test_both_targets_name_a_type_apart_from_the_classes_and_globals_the_sdk_uses() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    List: {type: object, properties: {a: {type: string}}}
    Response: {type: object, properties: {a: {type: string}}}
    Error: {type: object, properties: {a: {type: string}}}
    Date: {type: object, properties: {a: {type: string}}}
    APIPromise: {type: object, properties: {a: {type: string}}}
    URL: {type: object, properties: {a: {type: string}}}
    Webhook: {type: object, properties: {a: {type: string}}}
    Thing:
      type: object
      properties:
        list: {$ref: '#/components/schemas/List'}
        response: {$ref: '#/components/schemas/Response'}
        error: {$ref: '#/components/schemas/Error'}
        date: {$ref: '#/components/schemas/Date'}
        promise: {$ref: '#/components/schemas/APIPromise'}
        url: {$ref: '#/components/schemas/URL'}
        webhook: {$ref: '#/components/schemas/Webhook'}
paths:
  /things: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Thing'}}}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {models: {List: List, Response: Response, Error: Error, Date: Date, APIPromise: APIPromise, URL: URL, Webhook: Webhook}, methods: {retrieve: get /things}}}\n"

    # Python's types import `List`, so it is named apart; the rest keep their names, as only the pagination module and the client's machinery name `Response`, only the runtime's own modules import `URL`, and a webhook method reaches `standardwebhooks.Webhook` through its module.
    made = python._generate(spec, config)
    module = made.files["src/shelf/types/thing_retrieve_response.py"]

    assert "    list: Optional[ListModel] = None\n" in module
    assert "    response: Optional[Response] = None\n" in module
    assert "    error: Optional[Error] = None\n" in module
    assert "    promise: Optional[APIPromise] = None\n" in module
    assert "    url: Optional[URL] = None\n" in module
    assert "    webhook: Optional[Webhook] = None\n" in module

    renamed = [diagnostic.location for diagnostic in made.diagnostics if diagnostic.code == "Model/NameNotAllowed"]

    assert renamed == ["#/components/schemas/List"]

    # A resource's file imports `APIPromise`, and uses `Error` only as a value, which a type does not hide; `Response` is a type of a file only where a method responds with bytes, and only the client uses `Date`, which it imports under another name.
    made = typescript._generate(spec, config)
    resource = made.files["src/resources/things.ts"]

    assert all(
        f"export interface {name} {{" in resource
        for name in ("List", "Date", "Response", "Error", "URL", "Webhook", "APIPromiseModel")
    )
    assert "type DateAPI as Date" in made.files["src/client.ts"]

    # Every class the Python SDK's own code imports beside the types, with every feature the features fixture turns on, is among those a type is named apart from.
    spec, config = (FIXTURE / "spec.yaml").read_bytes(), (FIXTURE / "config.yaml").read_bytes()
    imported: set[str] = set()

    for path, text in python._generate(spec, config).files.items():
        if path.endswith(".py") and ("/types/" in path or "/resources/" in path or path.endswith("/_client.py")):
            for node in ast.walk(ast.parse(text)):
                if isinstance(node, ast.ImportFrom) and (node.level == 0 or (node.module or "").startswith("_")):
                    imported |= {alias.asname or alias.name for alias in node.names}

    # A type's name is in Pascal case, which a constant such as `PYDANTIC_V1` and a function never are.
    classes = {name for name in imported if name[:1].isupper() and "_" not in name and not name.isupper()}

    assert classes - {"ShelfError"} <= python._SDK_NAMES, classes - python._SDK_NAMES


def test_typescript_names_a_resource_class_apart_from_a_model_of_its_name_in_its_file() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Credit: {type: object, properties: {a: {type: string}}}
    Ledger: {type: object, properties: {b: {type: string}}}
paths:
  /credit: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Credit'}}}}}}}
  /three-ds: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Ledger'}}}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {credit: {models: {credit: Credit, three_ds: Ledger}, methods: {retrieve: get /credit}}, three_ds: {methods: {retrieve: get /three-ds}}}\n"
    made = typescript._generate(spec, config)
    resource = made.files["src/resources/credit.ts"]

    # The model in the resource's own file keeps the resource's name, and the class has `Resource` after it, which the client and the index name too; the API reference is headed by the resource's name.
    assert "export class CreditResource extends APIResource {" in resource
    assert "export interface Credit {" in resource
    assert "export declare namespace CreditResource {" in resource
    assert "  credit: API.CreditResource = new API.CreditResource(this);\n" in made.files["src/client.ts"]
    assert "export { CreditResource, type Credit" in made.files["src/resources/index.ts"]
    assert made.files["api.md"].startswith("# Credit\n")

    # A model of another resource's name, in a file that is not that resource's, is still named apart from its class, and `ds` is an initialism.
    assert "export interface ThreeDSModel {" in resource
    assert "export class ThreeDS extends APIResource {" in made.files["src/resources/three-ds.ts"]


def test_typescript_reaches_a_nested_resource_named_as_a_model_of_its_parent_only_through_its_parent() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Metadata: {type: object, properties: {a: {type: string}}}
paths:
  /files: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Metadata'}}}}}}}
  /files/metadata:
    get:
      parameters: [{name: url, in: query, schema: {type: string}}]
      responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Metadata'}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {files: {models: {metadata: Metadata}, methods: {get: get /files}, subresources: {metadata: {methods: {get_from_url: get /files/metadata}}}}}\n"
    made = typescript._generate(spec, config)
    parent = made.files["src/resources/files/files.ts"]

    # The model keeps its name, and the parent's field names the class through the import of its file, which neither the namespace, the statics, nor the index export.
    assert "export interface Metadata {" in parent
    assert "  metadata: MetadataAPI.Metadata = new MetadataAPI.Metadata(this._client);\n" in parent
    assert "Files.Metadata = " not in parent
    assert "Metadata as Metadata, type" not in parent
    assert "export { type MetadataGetFromURLParams as MetadataGetFromURLParams };" in parent
    assert "export class Metadata extends APIResource {" in made.files["src/resources/files/metadata.ts"]
    assert made.files["src/resources/files/index.ts"].endswith(
        "} from './files';\nexport { type MetadataGetFromURLParams } from './metadata';\n"
    )


def test_both_targets_name_a_nested_type_apart_from_the_names_its_module_or_namespace_uses() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Other: {type: object, properties: {z: {type: string}}}
    Thing:
      type: object
      properties:
        list: {type: array, items: {type: object, properties: {k: {type: string}}}}
        array: {type: object, properties: {xs: {type: array, items: {type: string}}}}
        other: {type: object, properties: {o: {$ref: '#/components/schemas/Other'}}}
paths:
  /things: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Thing'}}}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {models: {thing: Thing, other: Other}, methods: {retrieve: get /things}}}\n"

    # The items of `list` would hide the `List` Python's annotations use, so their class is named apart.
    module = python._generate(spec, config).files["src/shelf/types/thing.py"]

    assert "class ListModel(BaseModel):" in module
    assert "    list: Optional[List[ListModel]] = None\n" in module

    # Inside a namespace, a nested type named `Array` would hide the global, and one named `Other` would hide the model its own property names.
    resource = typescript._generate(spec, config).files["src/resources/things.ts"]

    assert "export interface ArrayModel {\n    xs?: Array<string>;" in resource
    assert "export interface OtherModel {\n    o?: Other;" in resource


def test_both_targets_type_a_reference_with_annotations_as_its_model_and_assign_extra_properties_a_type() -> None:
    spec = b"""openapi: 3.0.3
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Base: {type: object, properties: {id: {type: string}}}
    Thing:
      type: object
      properties:
        base: {allOf: [{$ref: '#/components/schemas/Base'}], nullable: true, description: The base.}
        open: {type: object, properties: {a: {type: string}}, additionalProperties: true}
        counts: {type: object, required: [total], properties: {total: {type: integer}}, additionalProperties: {type: string, nullable: true}}
paths:
  /things: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Thing'}}}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {models: {thing: Thing, base: Base}, methods: {retrieve: get /things}}}\n"

    module = python._generate(spec, config).files["src/shelf/types/thing.py"]
    resource = typescript._generate(spec, config).files["src/resources/things.ts"]

    # A reference made nullable and described by an `allOf` of it alone, as OpenAPI 3.0 expresses one, is the model itself.
    assert '    base: Optional[Base] = None\n    """The base."""' in module
    assert "class Base" not in module
    assert "   * The base.\n   */\n  base?: Base | null;" in resource

    # An object that allows other properties has an index signature, which allows its own properties' types too.
    assert "    a?: string;\n\n    [k: string]: unknown;" in resource
    assert "    total: number;\n\n    [k: string]: string | null | number;" in resource


def test_a_python_resource_imports_a_shared_model_and_its_parameter_version_apart() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Money: {type: object, properties: {amount: {type: integer}}}
paths:
  /books:
    post:
      requestBody: {content: {application/json: {schema: {type: object, properties: {price: {$ref: '#/components/schemas/Money'}}}}}}
      responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Money'}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {$shared: {models: {money: Money}}, books: {methods: {create: post /books}}}\n"

    # The method returns the shared model and takes its parameter version, which has the same name, so the parameter version is imported under the names of its folders.
    resource = python._generate(spec, config).files["src/shelf/resources/books.py"]

    assert "from ..types.shared.money import Money\n" in resource
    assert "from ..types.shared_params.money import Money as SharedParamsMoney\n" in resource
    assert "price: SharedParamsMoney | Omit = omit," in resource


def test_a_python_field_named_as_a_type_leaves_the_type_to_the_annotations() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Thing:
      type: object
      required: [kind]
      properties:
        kind: {type: string}
        object: {type: string}
        date: {type: string, format: date}
        meta: {}
        due: {type: string, format: date}
        x-y: {type: string}
paths:
  /things: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Thing'}}}}}}}
"""
    config = (
        b"organization: {name: shelf}\nresources: {things: {models: {thing: Thing}, methods: {list: get /things}}}\n"
    )
    module = python._generate(spec, config).files["src/shelf/types/thing.py"]

    # A field with a default binds its name before the annotations after it are evaluated, so those name `object` and `date` by an alias; `str` and `Optional` are bound by no field and keep their names.
    assert "from builtins import object as _object\n" in module
    assert "from datetime import date as _date\n" in module
    assert "    kind: str\n" in module
    assert "    date: Optional[_date] = None\n" in module
    assert "    meta: Optional[_object] = None\n" in module
    assert "    due: Optional[_date] = None\n" in module
    assert '    x_y: Optional[str] = FieldInfo(alias="x-y", default=None)\n' in module


def test_a_python_module_imports_two_models_of_one_name_apart() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    ThingItem: {type: object, properties: {t: {type: string}}}
    PartItem: {type: object, properties: {p: {type: string}}}
    Both: {type: object, properties: {thing: {$ref: '#/components/schemas/ThingItem'}, part: {$ref: '#/components/schemas/PartItem'}}}
paths:
  /things: {post: {requestBody: {content: {application/json: {schema: {$ref: '#/components/schemas/Both'}}}}, responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Both'}}}}}}}
  /parts: {post: {responses: {'204': {description: none}}}}
"""
    config = b"organization: {name: shelf}\nresources:\n  things:\n    models: {item: ThingItem}\n    methods: {make: post /things}\n    subresources: {parts: {models: {item: PartItem}, methods: {make: post /parts}}}\n"
    files = python._generate(spec, config).files

    # The model of a nested resource keeps its own name in its module, and a module that uses both models imports the one its fields name later under the name with a number after it.
    params = files["src/shelf/types/thing_make_params.py"]
    response = files["src/shelf/types/thing_make_response.py"]

    assert "from .things.item_param import ItemParam\n" in params
    assert "from .item_param import ItemParam as ItemParam2\n" in params
    assert "    part: ItemParam\n" in params
    assert "    thing: ItemParam2\n" in params
    assert "from .item import Item as Item2\n" in response
    assert "    thing: Optional[Item2] = None\n" in response


# endregion


# region === Arguments, examples, and tests ===
def test_both_targets_name_a_parameter_as_its_param_extension_says_and_send_it_by_its_own_name() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /things:
    get:
      parameters:
      - {name: openai-beta, in: header, schema: {type: array, items: {type: string}, x-stainless-param: betas}, style: simple}
      - {name: page_size, in: query, x-stainless-param: size, schema: {type: integer}}
      responses: {'204': {description: done}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {list: get /things}}}\n"
    files = python._generate(spec, config).files
    resource = files["src/shelf/resources/things.py"]

    # The extension renames a parameter on the parameter or on its schema, and the request still names it as the API does.
    assert "        size: int | Omit = omit,\n        betas: SequenceNotStr[str] | Omit = omit,\n" in resource
    assert '"openai-beta": header_text(' in resource
    assert (
        '    size: Annotated[int, PropertyInfo(alias="page_size")]\n' in files["src/shelf/types/thing_list_params.py"]
    )

    typed = typescript._generate(spec, config).files["src/resources/things.ts"]

    assert "  size?: number;\n" in typed
    assert "  betas?: Array<string>;\n" in typed
    assert "query: { ...query, page_size: size }," in typed
    assert "{ 'openai-beta': betas != null ? headerText(betas) : undefined }," in typed


def test_both_targets_order_arguments_by_place_and_names_by_collation() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Answer: {type: object, properties: {a: {type: string}}}
paths:
  /zones/{zone_id}/rooms/{room_id}/rules/{rule_id}:
    put:
      parameters:
      - {name: rule_id, in: path, required: true, schema: {type: string}}
      - {name: If-None-Match, in: header, schema: {type: string}}
      - {name: If-Match, in: header, schema: {type: string}}
      - {name: room_id, in: path, required: true, schema: {type: string}}
      - {name: zone_id, in: path, required: true, schema: {type: string}}
      - {name: verbose, in: query, schema: {type: boolean}}
      - {name: If-Modified-Since, in: header, schema: {type: string}}
      requestBody:
        required: true
        content:
          application/json:
            schema:
              type: object
              required: [name]
              properties: {dns64_enabled: {type: boolean}, customHeaders: {type: string}, name: {type: string}, dns_destination_ips_id: {type: string}, customagent: {type: string}}
      responses: {'204': {description: done}}
  /ask:
    post:
      requestBody: {required: true, content: {application/json: {schema: {type: object, required: [q], properties: {q: {type: string}, context: {type: string}, stream: {type: boolean}}}}}}
      responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Answer'}}, text/event-stream: {schema: {$ref: '#/components/schemas/Answer'}}}}}
  /chat:
    post:
      requestBody: {required: true, content: {application/json: {schema: {type: object, properties: {q: {type: string}, stream: {type: boolean}}}}}}
      responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Answer'}}, text/event-stream: {schema: {$ref: '#/components/schemas/Answer'}}}}}
"""
    config = b"""organization: {name: shelf}
streaming: {}
resources:
  rules:
    models: {answer: '#/components/schemas/Answer'}
    methods:
      update: put /zones/{zone_id}/rooms/{room_id}/rules/{rule_id}
      ask: {endpoint: post /ask, streaming: {param_discriminator: stream}}
      chat: {endpoint: post /chat, streaming: {param_discriminator: stream}}
"""
    files = python._generate(spec, config).files
    resource = files["src/shelf/resources/rules.py"]
    tests = files["tests/api_resources/test_rules.py"]
    signature = resource[resource.index("    def update(") : resource.index("        extra_headers:")]

    # The last path parameter is passed by position, before the rest.
    assert signature.startswith("    def update(\n        self,\n        rule_id: str,\n        *,\n")

    # The keyword arguments a call must pass come first, and each come path parameters in the order of the path, then query parameters, the body, and headers. The names of properties, query parameters, and headers are sorted as `localeCompare` sorts them, `_` before digits and case aside.
    assert re.findall(r"^        (\w+):", signature.split("*,\n")[1], re.MULTILINE) == [
        "zone_id",
        "room_id",
        "name",
        "verbose",
        "customagent",
        "custom_headers",
        "dns_destination_ips_id",
        "dns64_enabled",
        "if_match",
        "if_modified_since",
        "if_none_match",
    ]

    # A call that asks for the stream passes the flag too, which an overload that requires it takes after the other required arguments, and a method that requires no argument checks none.
    assert '    @required_args(["q"], ["q", "stream"])\n    def ask(\n' in resource
    assert (
        "        *,\n        q: str,\n        context: str | Omit = omit,\n        stream: Literal[False] | Omit = omit,\n"
        in resource
    )
    assert (
        "        *,\n        q: str,\n        stream: Literal[True],\n        context: str | Omit = omit,\n" in resource
    )
    assert "required_args([]" not in resource
    assert "    def chat(\n" in resource

    # The tests of a method that streams when asked are those of its first and second overloads.
    assert "    def test_method_ask_overload_1(self, client: Shelf) -> None:\n" in tests
    assert "    def test_streaming_response_ask_overload_2(self, client: Shelf) -> None:\n" in tests
    assert "_ask_streaming" not in tests

    params = typescript._generate(spec, config).files["src/resources/rules.ts"]
    interface = params[params.index("export interface RuleUpdateParams {") :]
    interface = interface[: interface.index("\n}")]

    assert re.findall(r"^  ([\w'-]+)\??:", interface, re.MULTILINE) == [
        "zone_id",
        "room_id",
        "name",
        "verbose",
        "customagent",
        "customHeaders",
        "dns_destination_ips_id",
        "dns64_enabled",
        "'If-Match'",
        "'If-Modified-Since'",
        "'If-None-Match'",
    ]


def test_both_targets_serve_and_test_an_integer_wider_than_64_bits() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /books:
    post:
      requestBody: {required: true, content: {application/json: {schema: {type: object, required: [seed], properties: {seed: {type: integer, minimum: -9223372036854776000, example: 98765432109876543210}}}}}}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {books: {methods: {create: post /books}}}\n"

    # JSON allows any integer, so the served document keeps the minimum as it is, and the tests pass the example.
    for target, tests_path in (
        (python, "tests/api_resources/test_books.py"),
        (typescript, "tests/api-resources/books.test.ts"),
    ):
        files = target._generate(spec, config).files

        assert '"minimum": -9223372036854776000' in files["openapi.yaml"]
        assert "98765432109876543210" in files[tests_path]


def test_typescript_names_an_example_response_by_its_model_its_resource_or_as_a_response() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    URLEndpoint: {type: object, properties: {a: {type: string}}}
    Message: {type: object, properties: {b: {type: string}}}
    Loose: {type: object, properties: {c: {type: string}}}
paths:
  /entries: {post: {responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Loose'}}}}}}, get: {responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {d: {type: string}}}}}}}}}
  /entries/move: {post: {responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Loose'}}}}}}}
  /entries/seen: {post: {responses: {'200': {description: ok, content: {application/json: {schema: {type: array, items: {allOf: [{$ref: '#/components/schemas/Message'}], example: {b: x}}}}}}}}}
  /entries/url: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/URLEndpoint'}}}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {entries: {models: {url_endpoint: URLEndpoint, message: Message}, methods: {create: post /entries, list: get /entries, move: post /entries/move, mark_seen: post /entries/seen, url: get /entries/url}}}\n"
    resource = typescript._generate(spec, config).files["src/resources/entries.ts"]

    # A model's name is in camel case, initialisms included, and an array of a model, even inside an `allOf`, is its plural. A type of the method's own is its resource, in the plural for a list, where the method creates, retrieves, gets, updates, deletes, or lists, and is `response` otherwise.
    assert "const urlEndpoint = await client.entries.url();" in resource
    assert "const messages = await client.entries.markSeen();" in resource
    assert "const entry = await client.entries.create();" in resource
    assert "const entries = await client.entries.list();" in resource
    assert "const response = await client.entries.move();" in resource


def test_a_python_argument_never_replaces_a_name_its_method_uses() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /a:
    get:
      parameters:
        - {name: cast, in: query, schema: {type: string}}
        - {name: object, in: query, schema: {type: string}}
        - {name: a_list_params, in: query, schema: {type: string}}
        - {name: max_retries, in: query, schema: {type: integer}}
      responses: {'200': {description: ok, content: {application/json: {schema: {type: [string, integer]}}}}}
  /b:
    get:
      parameters:
        - {name: cast, in: query, schema: {type: string}}
        - {name: max_retries, in: query, schema: {type: integer}}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {a: {methods: {list: {endpoint: get /a, default_request_options: {max_retries: 4}}, other: get /b}}}\n"
    resource = python._generate(spec, config).files["src/shelf/resources/a.py"]
    list_method = resource[resource.index("    def list(") : resource.index("    def other(")]
    other_method = resource[resource.index("    def other(") : resource.index("class AsyncAResource")]

    # A method that casts its response, keeps a number of retries, and sends its parameters through their module names the arguments of those names apart, and one that does none of that keeps them.
    assert "        cast_: str | Omit = omit,\n" in list_method
    assert "        a_list_params_: str | Omit = omit,\n" in list_method
    assert "        max_retries_: int | Omit = omit,\n" in list_method
    assert "        object: str | Omit = omit,\n" in list_method
    assert '"max_retries_": max_retries_,' in list_method
    assert "        cast: str | Omit = omit,\n" in other_method
    assert "        max_retries: int | Omit = omit,\n" in other_method

    # Every global and every name of its own that the TypeScript SDK's code uses beside the types is among those a type is named apart from.
    script = "console.log(JSON.stringify(Object.getOwnPropertyNames(globalThis)))"
    node_globals = orjson.loads(subprocess.run(["node", "-e", script], capture_output=True, check=True).stdout)
    known = set(node_globals)
    known |= {"Partial", "Required", "Readonly", "Record", "Pick", "Omit", "Exclude", "Extract", "NonNullable"}
    known |= {"Parameters", "ConstructorParameters", "ReturnType", "InstanceType", "Awaited", "PromiseLike"}
    known |= {"AsyncIterable", "AsyncIterator", "AsyncGenerator", "Iterable", "Iterator", "Generator", "ArrayLike"}
    files = typescript._generate(spec, config).files

    for path, text in files.items():
        if path.startswith("src/resources/") or path == "src/client.ts":
            code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith(("*", "/*", "//")))
            code = re.sub(r"'(?:[^'\\\n]|\\.)*'|\"(?:[^\"\\\n]|\\.)*\"|`[^`]*`", "''", code)
            used = set(re.findall(r"(?<![\w$.])[A-Z][\w$]*", code)) & known

            # The client imports each type under a name its file does not bind, so only a resource's imports of the SDK's own names matter.
            outside = {
                name.strip().removeprefix("type ").split(" as ")[-1].strip()
                for import_list, module in re.findall(r"import (?:type )?\{([^}]*)\} from '([^']*)'", text)
                if path != "src/client.ts" and ("/core/" in module or "/internal/" in module)
                if not module.endswith("/core/pagination")
                for name in import_list.split(",")
                if name.strip()[:1].isupper()
            }
            allowed = typescript._SDK_NAMES | (typescript._CLIENT_GLOBALS if path == "src/client.ts" else frozenset())

            assert used | outside <= allowed, (path, (used | outside) - allowed)


def test_python_examples_name_the_properties_of_nested_objects_as_python_does() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /things:
    post:
      requestBody:
        required: true
        content:
          application/json:
            schema:
              type: object
              required: [items]
              properties:
                items:
                  type: array
                  example: [{kind: org, legal-name: Acme, tags-by-key: {a: [{tag-name: t}]}}]
                  items:
                    oneOf:
                      - type: object
                        required: [kind, first-name]
                        properties: {kind: {type: string, const: person}, first-name: {type: string}}
                      - type: object
                        required: [kind, legal-name]
                        properties:
                          kind: {type: string, const: org}
                          legal-name: {type: string}
                          tags-by-key: {type: object, additionalProperties: {type: array, items: {type: object, properties: {tag-name: {type: string}}}}}
                meta-data:
                  example: {created-at: x}
                  anyOf: [{type: object, properties: {created-at: {type: string}}}, {type: string}]
      responses: {'204': {description: none}}
"""
    files = python._generate(
        spec, b"organization: {name: shelf}\nresources: {things: {methods: {create: post /things}}}\n"
    ).files
    tests = re.sub(r"\s+", "", files["tests/api_resources/test_things.py"])

    # The variant an example fits by its constant names its properties, and so do the objects of its maps and lists and the object a union of an object and a string takes.
    assert '{"kind":"org","legal_name":"Acme","tags_by_key":{"a":[{"tag_name":"t"}]},}' in tests
    assert 'meta_data={"created_at":"x"},' in tests
    assert "-name" not in tests


def test_both_targets_pass_each_argument_of_an_example_where_the_method_takes_it() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /same/{id}:
    post:
      parameters: [{name: id, in: path, required: true, schema: {type: string}}]
      requestBody:
        required: true
        content: {application/json: {schema: {type: object, required: [id], properties: {id: {type: integer}, note: {type: string}}}}}
      responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {ok: {type: boolean}}}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {same: 'post /same/{id}'}}}\n"

    # The path's `id` is passed by position and the body's `id` by its own name, rather than one value for both.
    readme = python._generate(spec, config).files["README.md"]

    assert 'client.things.same(\n    "id",\n    id_body=0,\n)' in readme

    # A name the config sets is the first argument of that name, passed by position where that argument is, and a required argument it leaves out gets its example.
    config += b'readme: {example_requests: {default: {type: request, endpoint: "post /same/{id}", params: {id: x, note: n}}}}\n'
    readme = python._generate(spec, config).files["README.md"]
    typescript_readme = typescript._generate(spec, config).files["README.md"]

    assert 'client.things.same(\n    "x",\n    note="n",\n    id_body=0,\n)' in readme
    assert "client.things.same('x', {\n  note: 'n',\n  id: 0,\n});" in typescript_readme


def test_both_targets_describe_a_method_as_its_config_says_and_report_what_has_nothing_to_act_on() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /things: {get: {summary: From the spec., responses: {'204': {description: none}}}}
  /health: {get: {responses: {'204': {description: none}}}}
"""
    config = b"organization: {name: shelf}\nresources:\n  $client: {description: The client., methods: {health: get /health}}\n  $shared: {deprecated: Old.}\n  things: {methods: {list: {endpoint: get /things, summary: From the config.}}}\n"

    python_resource = python._generate(spec, config).files["src/shelf/resources/things.py"]
    typescript_resource = typescript._generate(spec, config).files["src/resources/things.ts"]

    # The method's summary in the config replaces its operation's.
    assert "From the config." in python_resource
    assert "From the config." in typescript_resource
    assert "From the spec." not in typescript_resource

    # The client's methods and the shared models have no resource class to describe, and the shared models have no methods to deprecate.
    noted = [
        diagnostic.location
        for diagnostic in _Api(spec, config, language="python").diagnostics
        if diagnostic.code == "Config/NoBehavior"
    ]

    assert noted == ["resources.$client.description", "resources.$shared.deprecated"]

    # Neither names types after itself, and the shared models have no methods to document or send.
    named = config.replace(b"$client: {", b"$client: {standalone_api: true, ").replace(
        b"$shared: {",
        b"$shared: {use_namespace_in_type_names: false, document: false, default_request_options: {headers: {X-A: '1'}}, ",
    )
    noted = [
        diagnostic.location
        for diagnostic in _Api(spec, named, language="python").diagnostics
        if diagnostic.code == "Config/NoBehavior"
    ]

    assert noted == [
        "resources.$client.description",
        "resources.$client.standalone_api",
        "resources.$shared.use_namespace_in_type_names",
        "resources.$shared.deprecated",
        "resources.$shared.document",
        "resources.$shared.default_request_options",
    ]

    # The client's own methods send the headers `$client` sets.
    headed = config.replace(b"$client: {", b"$client: {default_request_options: {headers: {X-C: '1'}}, ")

    assert '"X-C": "1"' in python._generate(spec, headed).files["src/shelf/_client.py"]
    assert "'X-C': '1'" in typescript._generate(spec, headed).files["src/client.ts"]


def test_both_targets_pass_the_parameter_last_in_the_path_by_position_and_return_a_response_without_a_schema() -> None:
    spec = b"""openapi: 3.0.0
info: {title: Shelf, version: 1.0.0}
paths:
  /{shelf}/{book}:
    get:
      parameters:
        - {name: book, in: path, required: true, schema: {type: string}}
        - {name: shelf, in: path, required: true, schema: {type: string}}
      responses: {'200': {description: ok, content: {application/json: {}}}}
"""
    config = b"organization: {name: shelf}\nresources: {books: {methods: {retrieve: 'get /{shelf}/{book}'}}}\n"

    # The variable last in the path is passed by position, whatever order the parameters are listed in, and a JSON response with no schema may be any value.
    resource = python._generate(spec, config).files["src/shelf/resources/books.py"]
    typed = typescript._generate(spec, config).files["src/resources/books.ts"]

    assert "        self,\n        book: str,\n        *,\n        shelf: str," in resource
    assert "    ) -> object:" in resource
    assert "cast_to=object," in resource
    assert "retrieve(book: string, params: BookRetrieveParams, options?: RequestOptions): APIPromise<unknown>" in typed


def test_both_targets_declare_the_object_type_of_an_argument_passed_by_position_and_send_a_null_body() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /colors/{color}:
    get:
      parameters: [{name: color, in: path, required: true, schema: {type: object, properties: {r: {type: integer}}}}]
      responses: {'204': {description: ok}}
  /notes:
    post:
      requestBody: {required: true, content: {application/json: {schema: {type: [string, 'null']}}}}
      responses: {'204': {description: ok}}
"""
    config = b"organization: {name: shelf}\nresources: {colors: {methods: {retrieve: 'get /colors/{color}'}}, notes: {methods: {create: post /notes}}}\n"

    # The only argument is passed by position, so there is no parameters type, but its object type is declared where the method names it.
    files = python._generate(spec, config).files
    typed_files = typescript._generate(spec, config).files

    assert "class Color(TypedDict, total=False):" in files["src/shelf/types/color_retrieve_params.py"]
    assert "from ..types import color_retrieve_params" in files["src/shelf/resources/colors.py"]
    assert (
        "export namespace ColorRetrieveParams {\n  export interface Color {" in typed_files["src/resources/colors.ts"]
    )
    assert "export interface ColorRetrieveParams" not in typed_files["src/resources/colors.ts"]

    # A body of `None` or `null` is not a body, so a body whose schema allows `null` is marked to be sent as JSON `null`.
    assert "body=json_null if body is None else maybe_transform(body, str)," in files["src/shelf/resources/notes.py"]
    assert "__nullBody: true" in typed_files["src/resources/notes.ts"]


def test_both_targets_test_what_a_method_returns_and_skip_what_the_mock_server_cannot_answer() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /note: {get: {responses: {'200': {description: ok, content: {text/plain: {schema: {type: string}}}}}}}
  /count: {get: {responses: {'200': {description: ok, content: {text/plain: {schema: {type: integer}}}}}}}
  /any: {get: {responses: {'200': {description: ok, content: {application/json: {}}}}}}
  /none: {get: {}}
"""
    config = b"organization: {name: shelf}\nresources: {shelf: {methods: {note: get /note, count: get /count, any: get /any, none: get /none}}}\n"

    # A method returning text returns a string, and one returning JSON with no schema returns any value.
    tests = python._generate(spec, config).files["tests/api_resources/test_shelf.py"]
    typed = typescript._generate(spec, config)
    typed_tests = typed.files["tests/api-resources/shelf.test.ts"]

    assert 'assert_matches_type(str, shelf, path=["response"])' in tests
    assert 'assert_matches_type(object, shelf, path=["response"])' in tests

    # The mock server answers only with a response the operation defines, and sends text only from a string.
    assert '@pytest.mark.skip(reason="The mock server cannot answer an operation that defines no responses")' in tests
    assert "// skipped: The mock server cannot send text that is not a string\n  test.skip('count'" in typed_tests
    assert "// skipped: The mock server cannot answer an operation that defines no responses" in typed_tests

    # The resource has the client's name, which a static of the client's class has.
    assert "Shelf.ShelfResource = ShelfAPI;" in typed.files["src/client.ts"]
    assert [diagnostic.location for diagnostic in typed.diagnostics if diagnostic.code == "Name/Collision"] == [
        "resources.shelf"
    ]


def test_both_targets_skip_a_test_whose_request_or_response_the_mock_server_mishandles() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Tree: {type: object, required: [label], properties: {label: {type: string}, children: {type: array, items: {$ref: '#/components/schemas/Tree'}}}}
    Loose: {type: object, properties: {children: {type: array, items: {$ref: '#/components/schemas/Loose'}}}}
    Json: {anyOf: [{type: string}, {type: array, items: {$ref: '#/components/schemas/Json'}}]}
    Ro: {type: object, required: [id, name], properties: {id: {type: string, readOnly: true}, name: {type: string}}}
paths:
  /tree: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Tree'}}}}}}}
  /shown: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Tree'}, example: {label: a}}}}}}}
  /loose: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Loose'}}}}}}}
  /json: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Json'}}}}}}}
  /listed:
    post:
      requestBody: {required: true, content: {application/json: {schema: {type: object, required: [ro], properties: {ro: {type: array, items: {$ref: '#/components/schemas/Ro'}}}}}}}
      responses: {'204': {description: none}}
  /either:
    post:
      requestBody: {required: true, content: {application/json: {schema: {type: object, required: [ro], properties: {ro: {oneOf: [{$ref: '#/components/schemas/Ro'}, {type: string}]}}}}}}
      responses: {'204': {description: none}}
  /query:
    get:
      parameters: [{name: q, in: query, required: true, style: deepObject, explode: true, schema: {$ref: '#/components/schemas/Ro'}}]
      responses: {'204': {description: none}}
  /chosen:
    post:
      requestBody: {required: true, content: {application/json: {schema: {oneOf: [{type: object, required: [roles], properties: {roles: {type: array, items: {type: string}}}}, {type: object, required: [policies], properties: {policies: {type: array, items: {$ref: '#/components/schemas/Ro'}}}}]}}}}
      responses: {'204': {description: none}}
  /parted:
    post:
      requestBody: {required: true, content: {application/json: {schema: {allOf: [{$ref: '#/components/schemas/Ro'}, {type: object, properties: {rules: {type: array, items: {oneOf: [{$ref: '#/components/schemas/Ro'}]}}}}]}}}}
      responses: {'204': {description: none}}
  /some:
    post:
      requestBody: {required: true, content: {application/json: {schema: {type: object, required: [ro], properties: {ro: {anyOf: [{$ref: '#/components/schemas/Ro'}, {type: object, required: [name], properties: {name: {type: string}}}]}}}}}}
      responses: {'204': {description: none}}
  /one:
    post:
      requestBody: {required: true, content: {application/json: {schema: {type: object, required: [ro], properties: {ro: {oneOf: [{$ref: '#/components/schemas/Ro'}, {type: object, required: [name], properties: {name: {type: string}}}]}}}}}}
      responses: {'204': {description: none}}
"""
    methods = ("tree", "shown", "loose", "json", "listed", "either", "query", "chosen", "parted", "some", "one")
    posted = ("listed", "either", "chosen", "parted", "some", "one")
    config = (
        "organization: {name: shelf}\nresources: {shelf: {methods: {"
        + ", ".join(f"{name}: {'post' if name in posted else 'get'} /{name}" for name in methods)
        + "}}}\n"
    ).encode()

    # The test of each method with only its required arguments is skipped with a reason in each target, or runs.
    python_tests = python._generate(spec, config).files["tests/api_resources/test_shelf.py"]
    typescript_tests = typescript._generate(spec, config).files["tests/api-resources/shelf.test.ts"]
    skipped = {
        name: (
            re.search(
                rf'@pytest.mark.skip\(reason="([^"]+)"\)\n    @parametrize\n    def test_method_{name}\(', python_tests
            ),
            re.search(rf"// skipped: ([^\n]+)\n  test.skip\('{name}[':]", typescript_tests),
        )
        for name in methods
    }
    reasons = {name: tuple(match[1] if match else None for match in pair) for name, pair in skipped.items()}
    request = "The mock server requires the read-only property id, which a request leaves out"

    # The Python tests, which check responses strictly, reject a response the mock server makes from a schema that contains itself and requires more than it provides. They accept a response with an example, one that requires nothing more, and one whose first variant ends the schema.
    assert reasons["tree"] == ("The mock server may answer with a body that the response's schema does not allow", None)
    assert reasons["shown"] == reasons["loose"] == reasons["json"] == (None, None)

    # The mock server requires a read-only property in a body only past what is not a property or the items of an array, and in a parameter. It requires one only where a test sends a value: in a property the test sends, of the body or of a part of its `allOf`, and in the variant of a union that the test sends.
    assert reasons["listed"] == reasons["chosen"] == reasons["parted"] == (None, None)

    # A union passes where another variant matches the value without the property, and a `oneOf` only where one does.
    assert reasons["some"] == reasons["one"] == (None, None)
    assert reasons["either"] == reasons["query"] == (request, request)


def test_python_tests_mock_the_path_a_styled_path_parameter_sends() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /shelves{id}/{tags}:
    get:
      parameters:
        - {name: id, in: path, required: true, style: matrix, schema: {type: boolean}}
        - {name: tags, in: path, required: true, style: label, explode: true, schema: {type: array, items: {type: string}, example: [a, b]}}
      responses: {'200': {description: ok, content: {application/octet-stream: {schema: {type: string, format: binary}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {shelves: {methods: {retrieve: 'get /shelves{id}/{tags}'}}}\n"

    # The mocked route is the path the SDK sends, with each value in its parameter's style.
    files = python._generate(spec, config).files

    assert 'respx_mock.get("/shelves;id=true/.a.b").mock(' in files["tests/api_resources/test_shelves.py"]
    assert 'respx_mock.get("/shelves;id=true/.a.b").mock(' in files["tests/test_client.py"]


def test_both_targets_run_the_tests_without_the_api_tests_where_the_spec_is_not_kept() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /things: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {ok: {type: boolean}}}}}}}}}
"""
    config = b"organization: {name: shelf, upload_spec: false}\nresources: {things: {methods: {list: get /things}}}\n"

    # CI still runs the tests, and the script leaves out only the API tests, which have no mock server to answer them.
    for module, skipped in (
        (python, "--ignore=tests/api_resources"),
        (typescript, "--testPathIgnorePatterns=tests/api-resources"),
    ):
        files = module._generate(spec, config).files

        assert "openapi.yaml" not in files
        assert "\n  test:\n" in files[".github/workflows/ci.yml"]
        assert skipped in files["scripts/test"]
        assert "./scripts/mock --daemon" not in files["scripts/test"]

    # Jest leaves out only the folder of scripts at the root, so a test whose path names `scripts` elsewhere still runs.
    files = typescript._generate(spec, config).files

    assert "testPathIgnorePatterns: ['<rootDir>/scripts/', '<rootDir>/src/']" in files["jest.config.ts"]
    assert "'--testPathIgnorePatterns=<rootDir>/scripts/'" in files["scripts/test"]


# endregion


# region === Ignored files and control characters ===
def test_the_record_of_the_last_run_is_neither_checked_by_prettier_nor_packaged() -> None:
    spec = b"openapi: 3.1.0\ninfo: {title: Shelf, version: 1.0.0}\npaths:\n  /things: {get: {responses: {'204': {description: none}}}}\n"
    config = b"organization: {name: shelf}\nresources: {things: {methods: {list: get /things}}}\n"
    project = tomllib.loads(python._generate(spec, config).files["pyproject.toml"])

    assert "/.pristine-sdk.json" in typescript._generate(spec, config).files[".prettierignore"].splitlines()
    assert project["tool"]["hatch"]["build"]["targets"]["sdist"]["exclude"] == ["/.pristine-sdk.json"]


def test_no_file_of_a_resource_is_ignored_by_git_prettier_mypy_or_jest_whatever_the_resource_is_named(
    tmp_path: Path,
) -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /contests/{id}/entries: {get: {parameters: [{name: id, in: path, required: true, schema: {type: string}}], responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {a: {type: string}}}}}}}}}
  /dist/{id}/parts: {get: {parameters: [{name: id, in: path, required: true, schema: {type: string}}], responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {a: {type: string}}}}}}}}}
  /scripts: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {a: {type: string}}}}}}}}}
"""
    config = b"""organization: {name: shelf}
resources:
  contests: {subresources: {entries: {methods: {list: 'get /contests/{id}/entries'}}}}
  dist: {subresources: {parts: {methods: {list: 'get /dist/{id}/parts'}}}}
  scripts: {methods: {list: 'get /scripts'}}
"""
    sdks = {"py": python._generate(spec, config).files, "ts": typescript._generate(spec, config).files}

    # Git and prettier ignore only the folders that a build writes at the root, so they ignore none of the files the SDKs are made of.
    for name, ignore, built in (
        ("py", ".gitignore", ["dist/shelf.whl"]),
        ("ts", ".gitignore", ["dist/index.js", "dist-bundle/index.js"]),
        ("ts", ".prettierignore", ["dist/index.js"]),
    ):
        root = tmp_path / f"{name}{ignore}"
        root.mkdir()
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        (root / ".gitignore").write_text(sdks[name][ignore])
        paths = [path for path in sdks[name] if "/dist/" in path or "/contests/" in path]
        checked = subprocess.run(
            ["git", "-C", str(root), "check-ignore", "--no-index", "--stdin"],
            input="\n".join([*paths, *built]),
            capture_output=True,
            text=True,
        )

        assert len(paths) > 4
        assert checked.stdout.split() == built, ignore

    # mypy leaves out only the tests and the module it cannot check, and Jest only the scripts and the sources.
    excluded = tomllib.loads(sdks["py"]["pyproject.toml"])["tool"]["mypy"]["exclude"]
    left_out = {
        path for path in sdks["py"] if path.endswith(".py") and any(re.search(pattern, path) for pattern in excluded)
    }

    assert left_out == {path for path in sdks["py"] if path.startswith("tests/") and path.endswith(".py")} | {
        "src/shelf/_files.py"
    }

    ignored = ["^scripts/", "^src/"]
    tests = [path for path in sdks["ts"] if path.endswith(".test.ts")]

    assert "testPathIgnorePatterns: ['<rootDir>/scripts/', '<rootDir>/src/']" in sdks["ts"]["jest.config.ts"]
    assert {"tests/api-resources/scripts.test.ts", "tests/api-resources/contests/entries.test.ts"} <= set(tests)
    assert not [path for path in tests if any(re.search(pattern, path) for pattern in ignored)]


def test_both_targets_parse_a_json_document_yaml_cannot_and_keep_its_control_characters_as_escapes() -> None:
    odd = "a\x00b\x1bc\x7fd\r\ne"
    document = {
        "openapi": "3.1.0",
        "info": {"title": "Shelf", "version": "1.0.0"},
        "paths": {
            "/things": {
                "post": {
                    "description": f"Makes {odd}",
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "required": ["name"],
                                    "properties": {"name": {"type": "string", "description": odd, "example": odd}},
                                }
                            }
                        },
                    },
                    "responses": {"204": {"description": "none"}},
                }
            }
        },
    }
    spec = orjson.dumps(document)
    config = b"organization: {name: shelf}\nresources: {things: {methods: {make: post /things}}}\n"

    python_files = python._generate(spec, config).files
    typescript_files = typescript._generate(spec, config).files

    # JSON serializes DEL as it is, which YAML does not allow, so the document is parsed as JSON, which still allows no key twice.
    assert b"\x7f" in spec

    with pytest.raises(_SpecError, match="not valid YAML or JSON"):
        _load(b'{"a": "\x7f", "a": 1}')

    # No file contains a control character but a tab or a line feed, and a docstring keeps each one as its escape, with a carriage return as a line feed, which wrapping joins into a space.
    for name, files in (("python", python_files), ("typescript", typescript_files)):
        for path, text in files.items():
            assert not [char for char in text if char < " " and char not in "\t\n"], (name, path)

    tree = ast.parse(python_files["src/shelf/resources/things.py"])
    docs = [ast.get_docstring(node, clean=False) or "" for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)]

    assert any("Makes a\x00b\x1bc\x7fd e\n" in doc for doc in docs)
    assert "name: 'a\\x00b\\x1bc\\x7fd\\r\\ne'," in typescript_files["tests/api-resources/things.test.ts"]
    assert " * Makes a\\x00b\\x1bc\\x7fd e\n" in typescript_files["src/resources/things.ts"]


# endregion


# region === Deep examples and websockets ===
def test_both_targets_take_the_example_of_a_media_type_over_that_of_its_schema() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /things/{id}:
    post:
      parameters:
        - {name: id, in: path, required: true, schema: {type: string, example: schema}, example: param}
        - name: filter
          in: query
          content: {application/json: {schema: {type: object, properties: {q: {type: string}}}, examples: {one: {value: {q: content}}}}}
      requestBody:
        required: true
        content:
          application/json:
            schema: {type: object, required: [name], properties: {name: {type: string}, id: {type: string, readOnly: true}}, example: {name: schema}}
            example: {name: media, id: read}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {create: 'post /things/{id}'}}}\n"
    tests = re.sub(r"\s+", "", python._generate(spec, config).files["tests/api_resources/test_things.py"])
    typescript_tests = re.sub(
        r"\s+", "", typescript._generate(spec, config).files["tests/api-resources/things.test.ts"]
    )

    # A parameter's example and the example of a body's media type each replace their schema's, a query parameter takes a made value rather than its examples, and a call never passes the read-only property an example has.
    assert 'create(id="param",name="media",filter={"q":"q"},)' in tests
    assert "create('param',{name:'media',filter:{q:'q',},})" in typescript_tests


def test_both_targets_test_with_values_of_deep_schemas_and_examples_their_types_allow() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Tree:
      type: object
      required: [name, children]
      properties: {name: {type: string}, children: {type: array, items: {$ref: '#/components/schemas/Tree'}}}
    Level: {type: object, required: [next], properties: {next: {type: object, required: [next], properties: {next: {type: object, required: [next], properties: {next: {type: object, required: [next], properties: {next: {type: object, required: [next], properties: {next: {type: object, required: [next], properties: {next: {type: object, required: [next], properties: {next: {type: object, required: [next], properties: {next: {type: object, required: [next], properties: {next: {type: object, required: [text], properties: {text: {type: string}}}}}}}}}}}}}}}}}}}}}
    Person: {type: object, required: [kind, name], properties: {kind: {const: person}, name: {type: string}}}
    Pet: {type: object, required: [kind, name, legs], properties: {kind: {const: pet}, name: {type: string}, legs: {type: integer}}}
paths:
  /things:
    post:
      requestBody:
        required: true
        content:
          application/json:
            schema:
              type: object
              required: [tree, level]
              properties: {tree: {$ref: '#/components/schemas/Tree'}, level: {$ref: '#/components/schemas/Level'}}
      responses: {'204': {description: none}}
  /owners:
    post:
      requestBody:
        required: true
        content:
          application/json:
            schema:
              type: object
              required: [owner, friend]
              properties:
                owner: {type: object, required: [name], properties: {name: {type: string}}}
                friend: {oneOf: [{$ref: '#/components/schemas/Person'}, {$ref: '#/components/schemas/Pet'}]}
                pet: {allOf: [{oneOf: [{$ref: '#/components/schemas/Person'}, {$ref: '#/components/schemas/Pet'}]}]}
            example: {owner: {name: Ann, age: 40}, friend: {kind: pet, name: Rex, legs: 4, colour: brown}, pet: {kind: pet, name: Ace, legs: 3}}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {create: post /things}}, owners: {methods: {create: post /owners}}}\n"
    files = python._generate(spec, config).files
    things = re.sub(r"\s+", "", files["tests/api_resources/test_things.py"])
    owners = re.sub(r"\s+", "", files["tests/api_resources/test_owners.py"])
    owners_ts = re.sub(r"\s+", "", typescript._generate(spec, config).files["tests/api-resources/owners.test.ts"])

    # A schema more than eight levels deep that does not contain itself has a value made all the way down, and one that contains itself through its items ends with an empty array.
    assert 'level={"next":' + '{"next":' * 8 + '{"text":"text"}' + "}" * 9 + ",tree=" in things
    assert '"children":[{"children":[],"name":"name",}]' in things

    # An example's properties its schema does not name are not passed, as the SDKs type no such property, and a union's example is taken as the variant that names the most of its properties. Its properties are passed in the order of their names.
    assert 'friend={"kind":"pet","legs":4,"name":"Rex",},owner={"name":"Ann"},' in owners
    assert "friend:{kind:'pet',legs:4,name:'Rex',},owner:{name:'Ann',}," in owners_ts

    # An `allOf` of a union is treated as that union, as the SDKs type it.
    assert 'pet={"kind":"pet","legs":3,"name":"Ace",},' in owners
    assert "pet:{kind:'pet',legs:3,name:'Ace',}," in owners_ts


def test_both_targets_name_a_websockets_arguments_apart_from_each_other_and_its_own_names() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths: {/a: {get: {responses: {'204': {description: none}}}}}
components:
  schemas:
    Client:
      oneOf:
        - type: object
          required: [type]
          properties: {type: {type: string, const: room.say}, is_given: {type: string}, x-y: {type: string}, x_y: {type: string}}
        - type: object
          required: [type]
          properties: {type: {type: string, const: ping}}
      discriminator: {propertyName: type}
    Server: {type: object, required: [type], properties: {type: {type: string, const: pong}}}
    Query: {type: object, properties: {room: {type: string}, max_retries: {type: string}, a-b: {type: string}, a_b: {type: string}}}
"""
    config = b"""organization: {name: shelf}
resources:
  things:
    methods:
      list: get /a
      connect: {type: websocket, path: "/feed/{room}/{query}", client_event_schema_uri: "#/components/schemas/Client", server_event_schema_uri: Server, query_params_schema_uri: Query, event_name_separator: "."}
"""
    files = python._generate(spec, config).files
    resource = files["src/shelf/resources/things.py"]
    params = files["src/shelf/types/thing_connect_params.py"]

    # The path parameter named as a query parameter, and the query parameters named as the method's own settings and variables or as each other, are named apart, and each is sent under its own name.
    assert (
        "        room_path: str,\n        query_: str,\n        a_b: str | Omit = omit,\n        a_b_: str | Omit = omit,\n        max_retries_: str | Omit = omit,\n        room: str | Omit = omit,\n"
        in resource
    )
    assert 'path_template("/feed/{room_path}/{query_}", room_path=room_path, query_=query_)' in resource
    assert 'max_retries_: Annotated[str, PropertyInfo(alias="max_retries")]' in params
    assert 'a_b_: Annotated[str, PropertyInfo(alias="a-b")]' in params

    # A field of an event is named apart from the names its helper uses, and from the other fields.
    assert (
        "        is_given_: str | Omit = omit,\n        x_y: str | Omit = omit,\n        x_y_: str | Omit = omit,\n"
        in resource
    )
    assert '"is_given": is_given_,' in resource

    # The TypeScript SDK sends the rest of the parameters as the query, so the path parameter is the one renamed.
    typed = typescript._generate(spec, config).files["src/resources/things.ts"]

    assert "const { room_path: room, query: query_, ...query } = params;" in typed
    assert "  room_path: string;\n" in typed


def test_a_websockets_shared_parameter_type_is_imported_apart_from_a_shared_model_of_its_name() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths: {/rooms: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Room'}}}}}}}}
components:
  schemas:
    Room: {type: object, properties: {name: {type: string}}}
    Server: {type: object, required: [type], properties: {type: {type: string, const: pong}}}
    Client: {type: object, required: [type], properties: {type: {type: string, const: ping}}}
    Query: {type: object, properties: {room: {$ref: '#/components/schemas/Room'}}}
"""
    config = b"""organization: {name: shelf}
resources:
  $shared: {models: {room: Room}}
  things:
    methods:
      get: get /rooms
      connect: {type: websocket, path: /feed, client_event_schema_uri: Client, server_event_schema_uri: Server, query_params_schema_uri: Query}
"""
    resource = python._generate(spec, config).files["src/shelf/resources/things.py"]

    assert "from ..types.shared.room import Room\n" in resource
    assert "from ..types.shared_params.room import Room as SharedParamsRoom\n" in resource
    assert "        room: SharedParamsRoom | Omit = omit,\n" in resource


# endregion


# region === Editions, client options, and resources ===
def test_reports_each_config_key_pristine_sdk_does_not_recognize_with_the_setting_it_misspells() -> None:
    config = _BOOKS_CONFIG.replace(
        b"organization: {name: shelf}",
        b"organization: {name: shelf}\nsetings: {}\nclient_settings: {default_retires: 7, omit_stainles_headers: true}\ntargets: {python: {pakage_name: a, gem_name: b}}",
    )
    warned = {
        diagnostic.location: diagnostic.message
        for diagnostic in _Api(_spec_with("a: {}"), config, language="python").diagnostics
        if diagnostic.code == "Config/UnknownKey"
    }

    # A key spelled nearly as a setting names it, never by its earlier name, and one of another meaning names none.
    assert sorted(warned) == [
        "client_settings.default_retires",
        "client_settings.omit_stainles_headers",
        "setings",
        "targets.python.gem_name",
        "targets.python.pakage_name",
    ]
    assert warned["client_settings.default_retires"].endswith("; `default_retries` is one.")
    assert warned["client_settings.omit_stainles_headers"].endswith("; `omit_pristine_sdk_headers` is one.")
    assert warned["targets.python.pakage_name"].endswith("; `package_name` is one.")
    assert (
        warned["targets.python.gem_name"]
        == "`targets.python.gem_name` is not a setting Pristine SDK recognizes, so it changes nothing."
    )


def test_reports_an_unknown_edition_of_every_target_the_config_documents() -> None:
    config = (
        (FIXTURE / "config.yaml")
        .read_bytes()
        .replace(
            b"targets:\n",
            b"targets:\n  openapi: {edition: openapi.1999-01-01}\n  node: {package_name: shelf, edition: node.2025-10-08}\n",
            1,
        )
    )
    unknown = [
        diagnostic.location
        for diagnostic in feature_api("python", config=config).diagnostics
        if diagnostic.code == "Config/UnknownEdition"
    ]

    assert unknown == ["targets.openapi.edition"]


def test_reports_the_readme_and_repository_settings_of_the_openapi_target_as_doing_nothing() -> None:
    config = (
        (FIXTURE / "config.yaml")
        .read_bytes()
        .replace(
            b"targets:\n",
            b"targets:\n  openapi: {readme_title: Shelf, screencast: 'https://shelf.example/a.mp4', production_repo: shelf/openapi}\n",
            1,
        )
    )
    noted = [
        diagnostic.location
        for diagnostic in feature_api("python", config=config).diagnostics
        if diagnostic.code == "Config/NoBehavior"
    ]

    assert [place for place in noted if place.startswith("targets.")] == [
        "targets.openapi.readme_title",
        "targets.openapi.screencast",
        "targets.openapi.production_repo",
    ]


def test_both_targets_name_a_client_option_apart_from_the_clients_own_names() -> None:
    spec = b"openapi: 3.1.0\ninfo: {title: Shelf, version: 1.0.0}\npaths: {/a: {get: {responses: {'204': {description: none}}}}}\n"
    config = b"""organization: {name: shelf}
client_settings:
  opts:
    timeout: {type: string, nullable: true, send_in_header: X-A}
    opts: {type: string, nullable: true, send_in_header: X-B}
    api-key: {type: string, nullable: true, send_in_header: X-C}
    api_key: {type: string, nullable: true, send_in_header: X-D}
    2fa: {type: string, nullable: true, send_in_header: X-E}
resources: {a: {methods: {list: get /a}}}
"""
    made = python._generate(spec, config)
    client = made.files["src/shelf/_client.py"]

    # An option named as a setting of the client, or as another option, gains a trailing underscore, and is sent from its own attribute.
    assert (
        "        timeout_: str | None = None,\n        opts: str | None = None,\n        api_key: str | None = None,\n        api_key_: str | None = None,\n        _2fa: str | None = None,\n"
        in client
    )
    assert '**({"X-A": str(self.timeout_)} if self.timeout_ is not None else {}),' in client
    assert '**({"X-D": str(self.api_key_)} if self.api_key_ is not None else {}),' in client
    assert [diagnostic.location for diagnostic in made.diagnostics if diagnostic.code == "Python/NameNotAllowed"] == [
        "client_settings.opts.api_key"
    ]

    made = typescript._generate(spec, config)
    client = made.files["src/client.ts"]

    assert "  timeout_?: string | null | undefined;\n" in client
    assert "  opts_?: string | null | undefined;\n" in client
    assert "  apiKey_?: string | null | undefined;\n" in client
    assert "  _2fa?: string | null | undefined;\n" in client
    assert "'X-A': this.timeout_ ?? undefined," in client
    assert "'X-D': this.apiKey_ ?? undefined," in client


def test_both_targets_provide_a_helper_for_the_one_event_of_a_union_of_one() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths: {/a: {get: {responses: {'204': {description: none}}}}}
components:
  schemas:
    One:
      oneOf: [{type: object, required: [type], properties: {type: {type: string, const: room.say}, text: {type: string}}}]
      discriminator: {propertyName: type}
    Server: {type: object, required: [type], properties: {type: {type: string, const: pong}}}
"""
    config = b"""organization: {name: shelf}
resources:
  things:
    methods:
      list: get /a
      connect: {type: websocket, path: /feed, client_event_schema_uri: "#/components/schemas/One", server_event_schema_uri: Server, event_name_separator: "."}
"""
    assert "    def say(\n" in python._generate(spec, config).files["src/shelf/resources/things.py"]
    assert "  say(params: " in typescript._generate(spec, config).files["src/resources/things.ts"]


def test_both_targets_deprecate_the_methods_of_a_deprecated_resource() -> None:
    spec = b"openapi: 3.1.0\ninfo: {title: Shelf, version: 1.0.0}\npaths: {/a: {get: {responses: {'204': {description: none}}}}, /b: {get: {responses: {'204': {description: none}}}}, /c: {get: {responses: {'204': {description: none}}}}}\n"
    config = b"""organization: {name: shelf}
resources:
  old:
    deprecated: Use `new` instead.
    methods: {list: get /a, own: {endpoint: get /b, deprecated: Use `new.own` instead.}}
    subresources: {inner: {methods: {list: get /c}}}
"""
    files = python._generate(spec, config).files
    old = files["src/shelf/resources/old/old.py"]
    inner = files["src/shelf/resources/old/inner.py"]
    old_ts = typescript._generate(spec, config).files["src/resources/old/old.ts"]

    # A method without a deprecation of its own takes its resource's, and one beneath a deprecated resource takes the nearest.
    assert '    @typing_extensions.deprecated("Use `new` instead.")\n    def list(' in old
    assert '    @typing_extensions.deprecated("Use `new.own` instead.")\n    def own(' in old
    assert '    @typing_extensions.deprecated("Use `new` instead.")\n    def list(' in inner
    assert "   * @deprecated Use `new` instead.\n" in old_ts


def test_a_migration_guide_or_model_that_lacks_what_it_names_is_refused() -> None:
    spec = b"openapi: 3.1.0\ninfo: {title: Shelf, version: 1.0.0}\npaths: {/a: {get: {responses: {'204': {description: none}}}}}\n"
    config = b"organization: {name: shelf}\nresources: {a: {methods: {list: get /a}}}\n"

    with pytest.raises(ValueError, match="needs both `previous_version` and `migrated_version`"):
        typescript._generate(
            spec, config + b"targets: {typescript: {options: {node_migration: {previous_version: '1.0.0'}}}}\n"
        )

    with pytest.raises(ValueError, match="A model names no schema"):
        python._generate(spec, config.replace(b"{methods:", b"{models: {thing: {deduplicate: [Other]}}, methods:"))


def test_a_resource_whose_name_is_not_an_identifier_is_refused() -> None:
    spec = b"openapi: 3.1.0\ninfo: {title: Shelf, version: 1.0.0}\npaths: {/a: {get: {responses: {'204': {description: none}}}}}\n"

    for name in ("_client", "2d"):
        with pytest.raises(ValueError, match=f"The resource {name} has an invalid name"):
            python._generate(
                spec, b"organization: {name: shelf}\nresources: {'%s': {methods: {list: get /a}}}\n" % name.encode()
            )


def test_both_targets_number_apart_the_classes_of_resources_whose_names_would_be_the_same() -> None:
    spec = b"openapi: 3.1.0\ninfo: {title: Shelf, version: 1.0.0}\npaths: {/a: {get: {responses: {'204': {description: none}}}}}\n"
    config = b"""organization: {name: shelf}
targets: {typescript: {options: {enable_treeshaking: true}}}
resources:
  rates: {methods: {list: get /a}, subresources: {async_rates: {methods: {list: get /a}}, base_rates: {methods: {list: get /a}}}}
  async_rates: {methods: {list: get /a}}
  base_rates: {methods: {list: get /a}}
"""
    python_files = python._generate(spec, config).files
    typescript_files = typescript._generate(spec, config).files

    # A Python resource `async_rates` would have the names of the async classes of a resource `rates` beside it or above it.
    assert "class AsyncRatesResource(AsyncAPIResource):" in python_files["src/shelf/resources/rates/rates.py"]
    assert "class AsyncRates2Resource(SyncAPIResource):" in python_files["src/shelf/resources/async_rates.py"]
    assert "class AsyncRates2Resource(SyncAPIResource):" in python_files["src/shelf/resources/rates/async_rates.py"]

    # A TypeScript resource `base_rates` would have the name of the base class of a resource `rates` beside it or above it.
    assert "export class RatesBase extends APIResource {" in typescript_files["src/resources/rates/rates.ts"]
    assert "export class BaseBaseRates extends APIResource {" in typescript_files["src/resources/base-rates.ts"]
    assert "export { Rates, RatesBase" in typescript_files["src/resources/index.ts"]

    for index in ("src/resources/index.ts", "src/resources/rates/index.ts"):
        names = re.findall(r"(?<=[{,] )(?:type )?(\w+)", typescript_files[index])

        assert len(names) == len(set(names)), index


def test_python_package_exports_the_environments_and_the_webhook_error_where_the_sdk_has_them() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths: {/a: {get: {responses: {'204': {description: none}}}}}
webhooks: {book.created: {post: {requestBody: {content: {application/json: {schema: {type: object}}}}, responses: {'200': {description: ok}}}}}
"""
    config = b"organization: {name: shelf}\nenvironments: {production: 'https://shelf.test', sandbox: 'https://sandbox.shelf.test'}\nclient_settings: {opts: {webhook_key: {type: string, nullable: true}}}\nresources: {hooks: {methods: {list: get /a, unwrap: {type: webhook_unwrap, webhook_key_opt: webhook_key}}}}\n"
    files = python._generate(spec, config).files
    package = files["src/shelf/__init__.py"]
    plain_config = b"organization: {name: shelf}\nresources: {hooks: {methods: {list: get /a}}}\n"
    plain = python._generate(spec, plain_config).files

    # The client's environments and the error of a webhook that fails verification are names of the package, where the SDK has them.
    assert "    ENVIRONMENTS,\n" in package
    assert '    "ENVIRONMENTS",\n' in package
    assert "    APIWebhookValidationError,\n" in package
    assert '    "APIWebhookValidationError",\n' in package
    assert (
        "        self.status_code = response.status_code\n\n\nclass APIWebhookValidationError(APIError):\n    pass\n\n\nclass APIStatusError(APIError):"
        in files["src/shelf/_exceptions.py"]
    )
    assert "ENVIRONMENTS" not in plain["src/shelf/__init__.py"]
    assert "APIWebhookValidationError" not in plain["src/shelf/__init__.py"] + plain["src/shelf/_exceptions.py"]


# endregion


# region === Schemas ===
# region --- Models, unions, and keywords ---
def test_typescript_writes_every_model_its_config_declares_and_python_a_scalar_model_a_request_reaches() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Unused: {type: object, properties: {a: {type: string}}}
    Code: {type: string, minLength: 1}
    Wrapped: {allOf: [{type: string}, {maxLength: 5}]}
paths:
  /a:
    post:
      requestBody: {required: true, content: {application/json: {schema: {type: object, properties: {code: {$ref: '#/components/schemas/Code'}, wrapped: {$ref: '#/components/schemas/Wrapped'}}}}}}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {a: {models: {unused: Unused, code: Code, wrapped: Wrapped}, methods: {make: post /a}}}\n"
    files = python._generate(spec, config).files
    resource = typescript._generate(spec, config).files["src/resources/a.ts"]

    # TypeScript declares a model no method uses, which code beside the SDK may import, and Python leaves it out.
    assert "export interface Unused {\n  a?: string;\n}" in resource
    assert "type Unused as Unused," in resource
    assert "src/shelf/types/unused.py" not in files

    # A model of a type that has no parameters version, such as a string, even through an `allOf`, is typed as the model where only a request reaches it.
    assert "Code: TypeAlias = str\n" in files["src/shelf/types/code.py"]
    assert "Wrapped: TypeAlias = str\n" in files["src/shelf/types/wrapped.py"]
    assert "src/shelf/types/code_param.py" not in files
    assert "src/shelf/types/wrapped_param.py" not in files
    assert "export type Code = string;" in resource
    assert "export type Wrapped = string;" in resource


def test_python_writes_out_a_union_alias_in_a_cycle_with_the_class_that_uses_it() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Branch: {type: object, properties: {child: {$ref: '#/components/schemas/Node'}}}
    Node: {oneOf: [{type: string}, {$ref: '#/components/schemas/Branch'}]}
paths:
  /n:
    post:
      requestBody: {required: true, content: {application/json: {schema: {$ref: '#/components/schemas/Branch'}}}}
      responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Node'}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {models: {branch: Branch, node: Node}, methods: {make: post /n}}}\n"
    files = python._generate(spec, config).files

    # The alias is evaluated as its module loads, so it imports the class at the top, and the class writes out the alias's type rather than importing it, so that each module loads first.
    assert "from .branch import Branch\n" in files["src/shelf/types/node.py"]
    assert "Node: TypeAlias = Union[str, Branch]" in files["src/shelf/types/node.py"]
    assert "    child: Union[str, Branch, None] = None\n" in files["src/shelf/types/branch.py"]
    assert "node import" not in files["src/shelf/types/branch.py"]
    assert "from .branch_param import BranchParam\n" in files["src/shelf/types/node_param.py"]
    assert "node_param import" not in files["src/shelf/types/branch_param.py"]


def test_both_targets_make_a_value_for_an_all_of_of_an_all_of_and_check_each_prefix_item() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /a:
    post:
      requestBody: {required: true, content: {application/json: {schema: {type: object, required: [p], properties: {p: {allOf: [{allOf: [{type: string}]}]}}}}}}
      responses: {'204': {description: none}}
  /b:
    post:
      requestBody: {required: true, content: {application/json: {schema: {type: array, items: false, prefixItems: [{const: k}, {allOf: [{allOf: [{type: [string, 'null']}]}]}]}}}}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {text: post /a, pair: post /b}}}\n"
    tests = python._generate(spec, config).files["tests/api_resources/test_things.py"]
    typed = typescript._generate(spec, config).files["tests/api-resources/things.test.ts"]

    # An `allOf` whose one part is an `allOf` of a string is a string, not an empty object, and each item `prefixItems` describes has a value its schema allows.
    assert '            p="p",' in tests
    assert "      p: 'p'," in typed
    assert '            body=("k", "string"),' in tests

    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /c:
    post:
      requestBody: {required: true, content: {application/json: {schema: {type: object, required: [m], properties: {m: {type: array, prefixItems: [{type: string}, {type: array, items: false, prefixItems: [{type: string}, {type: integer}]}], items: {type: object}}}}}}}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {mixed: post /c}}}\n"
    tests = python._generate(spec, config).files["tests/api_resources/test_things.py"]

    # An item that `prefixItems` describes is passed as the schema of its place types it, though `items` has a schema too.
    assert '            m=["string", ("string", 0)],' in tests

    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Attachment: {type: object, properties: {name: {type: string}, blob: {type: string, format: binary}, gone: {$ref: '#/components/schemas/Nowhere'}}}
    Note: {type: object, properties: {raw: {type: string, format: binary}}}
paths:
  /json:
    post:
      requestBody: {required: true, content: {application/json: {schema: {type: object, properties: {att: {$ref: '#/components/schemas/Attachment'}, note: {$ref: '#/components/schemas/Note'}}}}}}
      responses: {'204': {description: none}}
  /multi:
    post:
      requestBody: {required: true, content: {multipart/form-data: {schema: {type: object, properties: {att: {$ref: '#/components/schemas/Attachment'}, raw: {type: string, format: binary}}}}}}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {models: {attachment: Attachment, note: Note}, methods: {json: post /json, multi: post /multi}}}\n"
    made = python._generate(spec, config)
    types = typescript._generate(spec, config).files["src/resources/things.ts"]

    # Raw binary is a file in a multipart body, text in a JSON body, and either in a model both reach. A reference that points nowhere is reported, and the rest is still typed.
    assert "    blob: Union[FileTypes, str]\n" in made.files["src/shelf/types/attachment_param.py"]
    assert "    raw: str\n" in made.files["src/shelf/types/note_param.py"]
    assert "  raw?: Uploadable;\n" in types
    assert "  blob?: string | Uploadable;\n" in types
    assert "  raw?: string;\n" in types
    assert [diagnostic.code for diagnostic in made.diagnostics if diagnostic.level == "error"] == [
        "OAS/ReferenceNotFound"
    ]


def test_both_targets_resolve_anchors_identifiers_conditional_properties_and_an_enum_of_any_values() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Node: {$anchor: node, type: object, properties: {v: {type: integer}}}
    Place: {$id: 'https://shelf.test/schemas/place', type: object, properties: {name: {type: string}}}
    Doc:
      $id: 'https://shelf.test/schemas/doc'
      type: object
      properties:
        anchored: {$ref: '#node'}
        where: {$ref: place}
        packed: {type: string, contentMediaType: application/json}
        listed: {$ref: '#/$defs/List'}
        shape: {type: object, properties: {kind: {type: string}}, if: {properties: {kind: {const: circle}}}, then: {properties: {r: {type: number}}}, else: {properties: {s: {type: number}}}}
        card: {type: string}
        mixed: {enum: [1, a, 1.5, null]}
        own: {$ref: '#/$defs/Mine'}
        hidden: {$ref: secret}
        tags: {type: array, items: {$ref: '#tag'}}
      dependentSchemas: {card: {properties: {cvv: {type: string}}}}
      $defs: {Mine: {type: boolean}}
    Secret: {$id: 'https://shelf.test/schemas/secret', x-pristine-sdk-skip: true, type: object}
    Tag: {$anchor: tag, x-pristine-sdk-skip: true, type: object}
$defs:
  List: {type: array, items: {$dynamicRef: '#item'}, $defs: {Item: {$dynamicAnchor: item, type: string}}}
paths:
  /docs:
    post:
      requestBody: {required: true, content: {application/json: {schema: {$ref: '#/components/schemas/Doc'}}}}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {docs: {methods: {create: post /docs}}}\n"
    made = python._generate(spec, config)
    params = made.files["src/shelf/types/doc_create_params.py"]
    resource = typescript._generate(spec, config).files["src/resources/docs.ts"]

    # A reference to an anchor, a dynamic anchor, or a URI resolved against the `$id` of the schema containing it reaches its schema.
    assert "class Anchored(TypedDict, total=False):\n    v: int" in params
    assert "class Where(TypedDict, total=False):\n    name: str" in params
    assert "    listed: SequenceNotStr[str]\n" in params
    assert "listed?: Array<string>;" in resource
    assert not {"OAS/ReferenceNotFound", "Schema/ExternalReference"} & {
        diagnostic.code for diagnostic in made.diagnostics
    }

    # Inside a schema with an `$id`, a fragment points into that schema, and where nothing is there, into the document, as `listed` does.
    assert "    own: bool\n" in params
    assert "own?: boolean;" in resource

    # A property whose schema is skipped is left out, whether it reaches the schema through an `$id` or an anchor, and the items of a skipped schema allow any value.
    assert "hidden" not in params
    assert "hidden" not in resource
    assert "    tags: Iterable[object]\n" in params

    # A string of another media type's content is text in a JSON body, which cannot contain a file.
    assert "    packed: str\n" in params
    assert "packed?: string;" in resource

    # The properties that `then`, `else`, and `dependentSchemas` may add are optional properties of the object.
    assert "    r: float\n" in params
    assert "    s: float\n" in params
    assert "    cvv: str\n" in params
    assert "r?: number;\n" in resource
    assert "s?: number;\n" in resource
    assert "cvv?: string;\n" in resource

    # An enum of values that are not all strings or integers keeps those as literals and types the others.
    assert 'mixed: Union[Literal[1, "a"], float, None]' in params
    assert "mixed?: 1 | 'a' | 1.5 | null;" in resource


def test_python_models_find_a_variant_by_its_discriminator_mapping() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Cat: {type: object, properties: {kind: {type: string}}}
    Dog: {type: object, properties: {kind: {type: string}}}
    Bird: {type: object, properties: {kind: {type: string}}}
    Pet:
      oneOf: [{$ref: '#/components/schemas/Cat'}, {$ref: '#/components/schemas/Dog'}, {$ref: '#/components/schemas/Bird'}]
      discriminator: {propertyName: kind, mapping: {c: Cat, d: '#/components/schemas/Dog'}}
paths:
  /pets:
    get:
      responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Pet'}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {pets: {models: {cat: Cat, dog: Dog, bird: Bird, pet: Pet}, methods: {get: get /pets}}}\n"
    pet = python._generate(spec, config).files["src/shelf/types/pet.py"]

    # A value the mapping names, by a schema's name or a reference, and the name of each schema it leaves out, name the variant's class.
    assert 'PropertyInfo(discriminator="kind", mapping={"c": "Cat", "d": "Dog", "Bird": "Bird"})' in pet

    # A variant that is itself a union has no class to name, so only the other variants are mapped.
    grouped = spec.replace(
        b"    Pet:\n      oneOf: [{$ref: '#/components/schemas/Cat'}, {$ref: '#/components/schemas/Dog'}, {$ref: '#/components/schemas/Bird'}]",
        b"    Group: {oneOf: [{$ref: '#/components/schemas/Cat'}, {$ref: '#/components/schemas/Bird'}]}\n    Pet:\n      oneOf: [{$ref: '#/components/schemas/Group'}, {$ref: '#/components/schemas/Dog'}]",
    )
    pet = python._generate(grouped, config.replace(b"pet: Pet", b"pet: Pet, group: Group")).files[
        "src/shelf/types/pet.py"
    ]

    assert 'PropertyInfo(discriminator="kind", mapping={"d": "Dog"})' in pet


def test_a_discriminator_mapping_value_that_is_not_a_schema_name_is_a_uri_reference() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Cat: {$id: 'https://example.com/cat', type: object, required: [kind], properties: {kind: {type: string}}}
    Dog: {type: object, required: [kind], properties: {kind: {type: string}}}
    Pet:
      $id: 'https://example.com/pet'
      $defs:
        Bird: {title: Bird, type: object, required: [kind], properties: {kind: {type: string}}}
      oneOf: [{$ref: 'https://example.com/cat'}, {$ref: '#/components/schemas/Dog'}, {$ref: '#/$defs/Bird'}]
      discriminator: {propertyName: kind, mapping: {c: 'https://example.com/cat', d: Dog, b: '#/$defs/Bird'}}
paths:
  /pets:
    get:
      responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Pet'}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {pets: {models: {cat: Cat, dog: Dog, pet: Pet}, methods: {get: get /pets}}}\n"

    # A URI with no fragment, and a fragment that the union's own `$id` resolves, are references, and a value made only of the characters of a schema name is a name.
    for target in (python, typescript):
        output = target._generate(spec, config)

        assert "OAS/ReferenceNotFound" not in [diagnostic.code for diagnostic in output.diagnostics]

        if target is python:
            assert 'mapping={"c": "Cat", "d": "Dog", "b": "Bird"}' in output.files["src/shelf/types/pet.py"]

    # So are the references of a discriminated union resolved outside its schema resource, here as the items its `contains` evaluates.
    moved = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    R:
      $id: 'https://example.com/r'
      $defs:
        B: {title: Bee, type: object, required: [kind], properties: {kind: {type: string}}}
        W: {title: Wasp, type: object, required: [kind], properties: {kind: {type: string}}}
      type: array
      contains: {oneOf: [{$ref: '#/$defs/B'}, {$ref: '#/$defs/W'}], discriminator: {propertyName: kind, mapping: {b: '#/$defs/B', w: '#/$defs/W'}}}
    Hive: {type: object, properties: {bugs: {allOf: [{$ref: 'https://example.com/r'}], unevaluatedItems: false}}}
paths:
  /h:
    get:
      responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Hive'}}}}}
"""
    output = python._generate(
        moved, b"organization: {name: shelf}\nresources: {hives: {models: {hive: Hive}, methods: {get: get /h}}}\n"
    )

    assert "OAS/ReferenceNotFound" not in [diagnostic.code for diagnostic in output.diagnostics]
    assert 'mapping={"b": "BugBee", "w": "BugWasp"}' in output.files["src/shelf/types/hive.py"]


def test_both_targets_leave_read_only_properties_out_of_a_request_and_send_write_only_ones() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Inner:
      type: object
      required: [id, secret, name]
      properties: {id: {type: string, readOnly: true}, secret: {type: string, writeOnly: true}, name: {type: string}}
    InnerParam: {type: object, properties: {clash: {type: string}}}
    Plain: {type: object, properties: {deep: {$ref: '#/components/schemas/Inner'}}}
    Tree:
      type: object
      properties: {created: {type: string, readOnly: true}, children: {type: array, items: {$ref: '#/components/schemas/Tree'}}}
    Untouched: {type: object, properties: {a: {type: string}}}
    Outer:
      type: object
      properties:
        plain: {$ref: '#/components/schemas/Plain'}
        tree: {$ref: '#/components/schemas/Tree'}
        clash: {$ref: '#/components/schemas/InnerParam'}
        untouched: {$ref: '#/components/schemas/Untouched'}
paths:
  /o:
    post:
      requestBody: {required: true, content: {application/json: {schema: {$ref: '#/components/schemas/Outer'}}}}
      responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Outer'}}}}}
"""
    config = b"""organization: {name: shelf}
resources:
  $shared: {models: {inner: Inner}}
  o: {models: {outer: Outer, plain: Plain, tree: Tree, untouched: Untouched, inner_param: InnerParam}, methods: {create: post /o}}
"""
    files = python._generate(spec, config).files

    assert "class Inner(BaseModel):\n    id: str\n\n    name: str\n" in files["src/shelf/types/shared/inner.py"]
    assert "    name: Required[str]\n\n    secret: Required[str]\n" in files["src/shelf/types/shared_params/inner.py"]

    # A model that has such a property, or reaches one, is sent as a parameter version beside it, named apart from every other type the client exports; a model that reaches none is sent as itself.
    files = typescript._generate(spec, config).files
    shared = files["src/resources/shared.ts"]
    o = files["src/resources/o.ts"]

    assert "export interface Inner {\n  id: string;\n\n  name: string;\n}" in shared
    assert "export interface InnerParam2 {\n  name: string;\n\n  secret: string;\n}" in shared
    assert "export interface PlainParam {\n  deep?: Shared.InnerParam2;\n}" in o
    assert "export interface TreeParam {\n  children?: Array<TreeParam>;\n}" in o
    assert "clash?: InnerParam;\n\n  plain?: PlainParam;\n\n  tree?: TreeParam;\n\n  untouched?: Untouched;\n}" in o
    assert "UntouchedParam" not in o


def test_both_targets_declare_a_schema_that_is_not_a_model_once_for_each_property_that_refers_to_it() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Permission: {type: object, required: [enabled], properties: {enabled: {type: boolean}}}
    Permissions:
      type: object
      required: [read, write]
      properties:
        read: {$ref: '#/components/schemas/Permission'}
        write: {$ref: '#/components/schemas/Permission'}
paths:
  /permissions:
    get:
      responses:
        '200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Permissions'}}}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {permissions: get /permissions}}}\n"
    module = python._generate(spec, config).files["src/shelf/types/thing_permissions_response.py"]
    resource = typescript._generate(spec, config).files["src/resources/things.ts"]

    # Each property is typed by a type of its own name, in both targets.
    assert "class Read(BaseModel):" in module
    assert "class Write(BaseModel):" in module
    assert "    read: Read\n" in module
    assert "    write: Write\n" in module
    assert "  read: ThingPermissionsResponse.Read;\n" in resource
    assert "  write: ThingPermissionsResponse.Write;\n" in resource
    assert "  export interface Read {\n    enabled: boolean;\n  }" in resource
    assert "  export interface Write {\n    enabled: boolean;\n  }" in resource


def test_both_targets_name_a_model_in_pascal_case_from_its_config_name() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    a: {type: object, properties: {x: {type: string}}}
    b: {type: object, properties: {y: {type: string}}}
paths:
  /a: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {a: {$ref: '#/components/schemas/a'}, b: {$ref: '#/components/schemas/b'}}}}}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {zones: {models: {MinTLSVersion: a, payment_method: b}, methods: {get: get /a}}}\n"
    files = python._generate(spec, config).files
    resource = typescript._generate(spec, config).files["src/resources/zones.ts"]

    # A name in Pascal case keeps its capitals, though `tls` is not an initialism, and a name in snake case is converted to Pascal case.
    assert "class MinTLSVersion(BaseModel):" in files["src/shelf/types/min_tls_version.py"]
    assert "class PaymentMethod(BaseModel):" in files["src/shelf/types/payment_method.py"]
    assert "export interface MinTLSVersion {" in resource
    assert "export interface PaymentMethod {" in resource


# endregion


# region --- References and evaluation ---
def test_both_targets_resolve_dynamic_references_anchors_and_keywords_beside_a_reference_as_json_schema_does() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    List:
      $id: https://shelf.test/list
      type: array
      items: {$dynamicRef: '#item'}
      $defs: {item: {$dynamicAnchor: item}}
    Strings:
      $id: https://shelf.test/strings
      $ref: list
      $defs: {item: {$dynamicAnchor: item, type: string}}
    Tree:
      $id: https://shelf.test/tree
      $dynamicAnchor: node
      type: object
      properties: {label: {type: string}, children: {type: array, items: {$dynamicRef: '#node'}}}
    Strict:
      $id: https://shelf.test/strict
      $dynamicAnchor: node
      $ref: tree
      required: [label]
    Local:
      $id: https://shelf.test/local
      type: object
      properties: {x: {$ref: '#item'}}
      $defs: {i: {$anchor: item, type: integer}}
paths:
  /strings: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Strings'}}}}}}}
  /strict: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Strict'}}}}}}}
  /local: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Local'}}}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {d: {models: {strict: Strict, local: Local}, methods: {strings: get /strings, strict: get /strict, local: get /local}}}\n"
    files = python._generate(spec, config).files
    resource = typescript._generate(spec, config).files["src/resources/d.ts"]

    # A dynamic reference resolves to the outermost anchor of its scope, a keyword beside a reference constrains the value too, and an anchor is looked up in its own schema resource.
    assert "DStringsResponse: TypeAlias = List[str]" in files["src/shelf/types/d_strings_response.py"]
    assert "export type DStringsResponse = Array<string>;" in resource
    assert "    label: str\n\n    children: Optional[List[Strict]] = None\n" in files["src/shelf/types/strict.py"]
    assert "export interface Strict {\n  label: string;\n\n  children?: Array<Strict>;\n}" in resource
    assert "    x: Optional[int] = None\n" in files["src/shelf/types/local.py"]

    # OpenAPI 3.0 ignores the keywords beside a reference.
    openapi_3_0 = b"openapi: 3.0.3\ninfo: {title: Shelf, version: 1.0.0}\ncomponents: {schemas: {Base: {type: object, properties: {label: {type: string}}}, Strict: {$ref: '#/components/schemas/Base', required: [label]}}}\npaths: {/strict: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Strict'}}}}}}}}\n"
    output = python._generate(
        openapi_3_0,
        b"organization: {name: shelf}\nresources: {d: {models: {base: Base}, methods: {strict: get /strict}}}\n",
    )

    assert "    label: Optional[str] = None\n" in output.files["src/shelf/types/base.py"]


def test_a_reference_resolves_against_an_identifier_of_any_uri_scheme_as_rfc_3986_has_it() -> None:
    # The examples of RFC 3986 section 5.4, each a reference resolved against `http://a/b/c/d;p?q`.
    examples = {
        "g:h": "g:h",
        "g": "http://a/b/c/g",
        "./g": "http://a/b/c/g",
        "g/": "http://a/b/c/g/",
        "/g": "http://a/g",
        "//g": "http://g",
        "?y": "http://a/b/c/d;p?y",
        "g?y": "http://a/b/c/g?y",
        "#s": "http://a/b/c/d;p?q#s",
        "g#s": "http://a/b/c/g#s",
        ";x": "http://a/b/c/;x",
        "": "http://a/b/c/d;p?q",
        ".": "http://a/b/c/",
        "..": "http://a/b/",
        "../../g": "http://a/g",
        "../../../g": "http://a/g",
        "/./g": "http://a/g",
        "g.": "http://a/b/c/g.",
        "..g": "http://a/b/c/..g",
        "./g/.": "http://a/b/c/g/",
        "g;x=1/../y": "http://a/b/c/y",
        "g?y/../x": "http://a/b/c/g?y/../x",
        "g#s/../x": "http://a/b/c/g#s/../x",
        "http:g": "http:g",
    }

    assert {ref: _resolved_uri("http://a/b/c/d;p?q", ref) for ref in examples} == examples
    assert _resolved_uri("urn:uuid:deadbeef-1234-ffff-ffff-4321feebdaed", "#/$defs/a") == (
        "urn:uuid:deadbeef-1234-ffff-ffff-4321feebdaed#/$defs/a"
    )

    # A schema whose `$id` is a URN or a tag URI is found by a reference to that identifier.
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Node:
      $id: 'urn:uuid:deadbeef-1234-ffff-ffff-4321feebdaed'
      type: object
      properties: {next: {$ref: 'urn:uuid:deadbeef-1234-ffff-ffff-4321feebdaed'}, leaf: {$ref: '#/$defs/leaf'}}
      $defs: {leaf: {type: integer}}
    Tagged:
      $id: 'tag:shelf.test,2026:tagged'
      type: object
      properties: {label: {$ref: 'tag:shelf.test,2026:tagged#/$defs/label'}}
      $defs: {label: {type: string}}
paths:
  /n: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Node'}}}}}}}
  /t: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Tagged'}}}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {d: {models: {node: Node, tagged: Tagged}, methods: {node: get /n, tagged: get /t}}}\n"
    files = python._generate(spec, config).files

    assert "    leaf: Optional[int] = None\n\n    next: Optional[Node] = None\n" in files["src/shelf/types/node.py"]
    assert "    label: Optional[str] = None\n" in files["src/shelf/types/tagged.py"]


def test_unevaluated_items_and_properties_type_what_nothing_else_evaluates() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /a:
    post:
      requestBody:
        required: true
        content:
          application/json:
            schema:
              type: object
              properties:
                pair: {type: array, prefixItems: [{type: string}, {type: integer}], unevaluatedItems: false}
                rest: {type: array, prefixItems: [{type: string}], unevaluatedItems: {type: boolean}}
                counts: {type: object, properties: {a: {type: string}}, unevaluatedProperties: {type: integer}}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {make: post /a}}}\n"
    plain = spec.replace(b"unevaluatedItems", b"items").replace(b"unevaluatedProperties", b"additionalProperties")

    # Without another keyword that evaluates them, the keywords apply to the same values as `items` and `additionalProperties`.
    for target, path in ((python, "src/shelf/types/thing_make_params.py"), (typescript, "src/resources/things.ts")):
        assert target._generate(spec, config).files[path] == target._generate(plain, config).files[path]

    params = python._generate(spec, config).files["src/shelf/types/thing_make_params.py"]

    assert "    pair: Union[Tuple[()], Tuple[str], Tuple[str, int]]\n" in params

    # Beside an `allOf`, `unevaluatedProperties` describes the properties that no part names.
    parts = b"{allOf: [{type: object, properties: {a: {type: string}}}], unevaluatedProperties: {type: integer}}"
    merged = b"{type: object, properties: {a: {type: string}}, additionalProperties: {type: integer}}"
    counts = b"{type: object, properties: {a: {type: string}}, unevaluatedProperties: {type: integer}}"

    for target, path in ((python, "src/shelf/types/thing_make_params.py"), (typescript, "src/resources/things.ts")):
        assert (
            target._generate(spec.replace(counts, parts), config).files[path]
            == target._generate(spec.replace(counts, merged), config).files[path]
        )

    # Beside a union, it describes the properties that neither the union nor the variant names.
    union = b"{type: object, properties: {a: {type: string}}, oneOf: [{properties: {b: {type: string}}, required: [b]}, {properties: {c: {type: boolean}}}], unevaluatedProperties: {type: integer}}"
    expanded = b"{oneOf: [{type: object, properties: {a: {type: string}, b: {type: string}}, required: [b], additionalProperties: {type: integer}}, {type: object, properties: {a: {type: string}, c: {type: boolean}}, additionalProperties: {type: integer}}]}"

    for target, path in ((python, "src/shelf/types/thing_make_params.py"), (typescript, "src/resources/things.ts")):
        assert (
            target._generate(spec.replace(counts, union), config).files[path]
            == target._generate(spec.replace(counts, expanded), config).files[path]
        )

    # `unevaluatedItems` beside an `allOf` of arrays, or beside a union, describes the items after the `prefixItems` of each.
    rest = b"{type: array, prefixItems: [{type: string}], unevaluatedItems: {type: boolean}}"

    for schema_text, plain_form in (
        (
            b"{allOf: [{type: array, prefixItems: [{type: string}]}], unevaluatedItems: {type: boolean}}",
            b"{type: array, prefixItems: [{type: string}], items: {type: boolean}}",
        ),
        (
            b"{anyOf: [{type: array, prefixItems: [{type: string}]}, {type: string}], unevaluatedItems: {type: boolean}}",
            b"{anyOf: [{type: array, prefixItems: [{type: string}], items: {type: boolean}}, {type: string}]}",
        ),
        # An item a variant of a union evaluates in place is one of those, and in an `anyOf` so is one that any variant evaluates.
        (
            b"{oneOf: [{type: array, if: {}, then: {items: {type: string}}}, {type: boolean}], unevaluatedItems: {type: integer}}",
            b"{oneOf: [{type: array, if: {}, then: {items: {type: string}}, items: {anyOf: [{type: string}, {type: integer}]}}, {type: boolean}]}",
        ),
        (
            b"{anyOf: [{type: array, prefixItems: [{type: string}]}, {type: array, contains: {type: integer}}], unevaluatedItems: {type: boolean}}",
            b"{anyOf: [{type: array, prefixItems: [{type: string}], items: {anyOf: [{type: string}, {type: integer}, {type: boolean}]}}, {type: array, contains: {type: integer}, items: {anyOf: [{type: string}, {type: integer}, {type: boolean}]}}]}",
        ),
        (
            b"{type: [array, 'null'], minItems: 1, allOf: [{type: array, prefixItems: [{type: string}], minItems: 2, maxItems: 3}, {maxItems: 2, uniqueItems: true}], unevaluatedItems: {type: boolean}}",
            b"{type: array, prefixItems: [{type: string}], minItems: 2, maxItems: 2, uniqueItems: true, items: {type: boolean}}",
        ),
        (
            b"{allOf: [{allOf: [{type: array, prefixItems: [{type: string}]}]}], unevaluatedItems: {type: boolean}}",
            b"{type: array, prefixItems: [{type: string}], items: {type: boolean}}",
        ),
        # An item at a place meets each schema the array and its parts assign to that place.
        (
            b"{type: array, prefixItems: [{type: string}, {type: integer}], allOf: [{prefixItems: [{type: string}]}], unevaluatedItems: {type: boolean}}",
            b"{type: array, prefixItems: [{allOf: [{type: string}, {type: string}]}, {type: integer}], items: {type: boolean}}",
        ),
        (
            b"{allOf: [{type: array, prefixItems: [{type: string}]}, {contains: {type: integer}}], unevaluatedItems: {type: boolean}}",
            b"{type: array, prefixItems: [{type: string}], contains: {type: integer}, items: {anyOf: [{type: integer}, {type: boolean}]}}",
        ),
        # Parts with a `contains` each are not merged, and each part's `contains` evaluates items.
        (
            b"{allOf: [{type: array, contains: {type: string}}, {contains: {type: integer}}], unevaluatedItems: false}",
            b"{allOf: [{type: array, contains: {type: string}}, {contains: {type: integer}}], items: {anyOf: [{type: string}, {type: integer}]}}",
        ),
        # An item that `contains`, or a branch of `if`, evaluates is one of those; any other is one `unevaluatedItems` describes.
        (
            b"{type: array, contains: {type: string}, unevaluatedItems: {type: integer}}",
            b"{type: array, contains: {type: string}, items: {anyOf: [{type: string}, {type: integer}]}}",
        ),
        (
            b"{type: array, contains: {type: string}, unevaluatedItems: false}",
            b"{type: array, contains: {type: string}, items: {type: string}}",
        ),
        (
            b"{type: array, if: {prefixItems: [{const: a}]}, then: {items: {type: string}}, else: {items: {type: boolean}}, unevaluatedItems: {type: integer}}",
            b"{type: array, if: {prefixItems: [{const: a}]}, then: {items: {type: string}}, else: {items: {type: boolean}}, items: {anyOf: [{const: a}, {type: string}, {type: boolean}, {type: integer}]}}",
        ),
        # So does a schema that a branch applies in place, and a branch that is the schema itself adds no item of its own.
        (
            b"{type: array, if: {type: array}, then: {allOf: [{items: {type: string}}]}, unevaluatedItems: {type: integer}}",
            b"{type: array, if: {type: array}, then: {allOf: [{items: {type: string}}]}, items: {anyOf: [{type: string}, {type: integer}]}}",
        ),
    ):
        # Every file but the copied OpenAPI document is compared, as the generated tests send samples of the size the merged bounds allow.
        for target in (python, typescript):
            files = target._generate(spec.replace(rest, schema_text), config).files
            plain_files = target._generate(spec.replace(rest, plain_form), config).files
            assert files.keys() == plain_files.keys()
            assert all(files[path] == plain_files[path] for path in files if path != "openapi.yaml")


def test_a_schema_that_applies_itself_in_place_is_typed_without_those_parts() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Loop: {allOf: [{$ref: '#/components/schemas/Loop'}], type: array, items: {type: string}}
    Ping: {anyOf: [{$ref: '#/components/schemas/Pong'}, {type: integer}]}
    Pong: {oneOf: [{$ref: '#/components/schemas/Ping'}, {type: boolean}]}
    Then: {type: array, then: {$ref: '#/components/schemas/Then'}, unevaluatedItems: {type: integer}}
paths:
  /a:
    post:
      requestBody:
        required: true
        content:
          application/json:
            schema:
              type: object
              properties:
                loop: {$ref: '#/components/schemas/Loop'}
                ping: {$ref: '#/components/schemas/Ping'}
                then: {$ref: '#/components/schemas/Then'}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {make: post /a}}}\n"

    # JSON Schema leaves such a cycle undefined, so it is reported, an entry that is its own schema as such, and each schema is typed by its other keywords and parts.
    for target, path in ((python, "src/shelf/types/thing_make_params.py"), (typescript, "src/resources/things.ts")):
        output = target._generate(spec, config)
        reported = [(diagnostic.code, diagnostic.location) for diagnostic in output.diagnostics]

        assert ("Schema/AppliesItself", "#/components/schemas/Ping") in reported
        assert ("Schema/DirectlyReferencesSelf", "#/components/schemas/Loop") in reported
        assert [code for code, _ in reported].count("Schema/AppliesItself") == 1
        assert ("SequenceNotStr[str]" if target is python else "Array<string>") in output.files[path]
        assert ("Union[int, bool]" if target is python else "number | boolean") in output.files[path]
        assert ("Iterable[int]" if target is python else "Array<number>") in output.files[path]


def test_a_schema_evaluated_at_another_place_resolves_its_references_where_it_is() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Tagged: {$id: 'https://example.com/tagged', $defs: {S: {type: string}}, type: array, prefixItems: [{$ref: '#/$defs/S'}], contains: {$ref: '#/$defs/S'}}
    Named: {$id: 'https://example.com/named', $defs: {S: {type: string}}, type: object, properties: {p: {$ref: '#/$defs/S'}}, additionalProperties: {$ref: '#/$defs/S'}}
    Listed: {$id: 'https://example.com/listed', $defs: {S: {type: string}}, type: array, items: {$ref: '#/$defs/S'}}
    Open: {$id: 'https://example.com/open', $defs: {S: {type: string}}, type: object, properties: {q: {$ref: '#/$defs/S'}}, unevaluatedProperties: {$ref: '#/$defs/S'}, anyOf: [{type: object, properties: {r: {type: integer}}}, {type: object}]}
paths:
  /a:
    post:
      requestBody:
        required: true
        content:
          application/json:
            schema:
              type: object
              properties:
                evaluated: {type: array, allOf: [{$ref: 'https://example.com/tagged'}], unevaluatedItems: {type: integer}}
                variant: {anyOf: [{$ref: 'https://example.com/tagged'}, {type: boolean}], unevaluatedItems: {type: integer}}
                merged: {allOf: [{$ref: 'https://example.com/named'}, {type: object, properties: {z: {type: integer}}}]}
                constrained: {allOf: [{$ref: 'https://example.com/listed'}, {maxItems: 3}], maxItems: 2}
                open: {$ref: 'https://example.com/open'}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {make: post /a}}}\n"

    # The same schemas without an `$id`, and with the schemas their references reach in place of the references.
    inline = spec.replace(b"{$ref: '#/$defs/S'}", b"{type: string}").replace(b"$id: ", b"x-id: ")

    for name in (b"tagged", b"named", b"listed", b"open"):
        inline = inline.replace(
            b"'https://example.com/" + name + b"'", b"'#/components/schemas/" + name.capitalize() + b"'"
        )

    # Items that a schema of another resource evaluates, its properties merged into an `allOf`, its keywords beside those of an `allOf`, and the properties and `unevaluatedProperties` beside a union are each resolved with the references of the schema they are in.
    for target in (python, typescript):
        output = target._generate(spec, config)
        plain = target._generate(inline, config)

        assert "OAS/ReferenceNotFound" not in [diagnostic.code for diagnostic in output.diagnostics]
        assert output.files.keys() == plain.files.keys()
        assert all(output.files[path] == plain.files[path] for path in output.files if path != "openapi.yaml")


def test_the_properties_beside_a_union_belong_to_each_of_its_variants() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Cat: {type: object, required: [kind, meow], properties: {kind: {type: string, const: cat}, meow: {type: boolean}}}
    Dog: {type: object, required: [kind, bark], properties: {kind: {type: string, const: dog}, bark: {type: integer}}}
    Pet:
      type: object
      required: [name]
      properties: {name: {type: string}}
      discriminator: {propertyName: kind, mapping: {cat: '#/components/schemas/Cat', dog: '#/components/schemas/Dog'}}
      oneOf: [{$ref: '#/components/schemas/Cat'}, {$ref: '#/components/schemas/Dog'}]
paths:
  /a:
    post:
      requestBody:
        required: true
        content:
          application/json:
            schema:
              type: object
              properties:
                one: {type: object, required: [a], properties: {a: {type: string}}, oneOf: [{title: WithB, properties: {b: {type: string}}}, {title: WithC, properties: {c: {type: boolean}}}]}
      responses:
        '200': {description: ok, content: {application/json: {schema: {type: object, properties: {pet: {$ref: '#/components/schemas/Pet'}, cat: {$ref: '#/components/schemas/Cat'}}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {models: {pet: Pet, cat: Cat, dog: Dog}, methods: {make: post /a}}}\n"
    files = python._generate(spec, config).files
    resource = typescript._generate(spec, config).files["src/resources/things.ts"]
    pet = files["src/shelf/types/pet.py"]

    # An inline variant has the union's properties, required where the union requires them.
    assert (
        "class OneWithB(TypedDict, total=False):\n    a: Required[str]\n\n    b: str\n"
        in files["src/shelf/types/thing_make_params.py"]
    )
    assert "export interface WithB {\n    a: string;\n\n    b?: string;\n  }" in resource

    # A variant that refers to a component is a type of its own that extends the component, which the discriminator picks, and the component keeps its own.
    assert 'mapping={"cat": "Cat", "dog": "Dog"}' in pet
    assert "from .dog import Dog as Dog2\n" in pet
    assert "class Dog(Dog2):\n    name: str\n" in pet
    assert "name" not in files["src/shelf/types/cat.py"].split("class Cat(BaseModel):")[1]


# endregion


# endregion


# region === Test values and examples ===
def test_both_targets_test_with_items_of_an_arrays_type_and_not_with_an_example_its_schema_does_not_allow() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /v:
    get:
      parameters:
        - {in: query, name: tags, schema: {type: array, uniqueItems: true, items: {type: string}}, example: [a, a]}
      responses: {'204': {description: none}}
  /w:
    get:
      parameters:
        - {in: query, name: q, required: true, schema: {type: array, items: {type: integer}, contains: {const: x}}}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {list: get /v, find: get /w}}}\n"
    output = python._generate(spec, config)
    tests = typescript._generate(spec, config).files["tests/api-resources/things.test.ts"]
    messages = [(diagnostic.code, diagnostic.message) for diagnostic in output.diagnostics]

    # The example has an item twice, so the test's value is made from the schema.
    assert '            tags=["string"],\n' in output.files["tests/api_resources/test_things.py"]
    assert "      tags: ['string'],\n" in tests
    assert any(code == "OAS/InvalidExample" and "more than once" in message for code, message in messages)

    # No integer is the item `contains` needs, so the made array has none, and the method has no tests.
    assert any(code == "Schema/NoValueMade" and "contains" in message for code, message in messages)
    assert "test_method_find" not in output.files["tests/api_resources/test_things.py"]
    assert "client.things.find(" not in tests


def test_both_targets_show_readme_calls_with_their_positional_arguments_and_bodies_of_text() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /things/{id}:
    post:
      parameters: [{in: path, name: id, required: true, schema: {type: string}}]
      requestBody: {required: true, content: {multipart/form-data: {schema: {type: object, required: [doc], properties: {doc: {type: string, format: binary}, b: {type: string}}}}}}
      responses: {'204': {description: none}}
  /blobs:
    post:
      requestBody: {required: true, content: {application/json: {schema: {type: array, prefixItems: [{type: string, format: binary}], items: false}}}}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {make: 'post /things/{id}'}}, blobs: {methods: {create: post /blobs}}}\n"
    python_files = python._generate(spec, config).files
    readme = typescript._generate(spec, config).files["README.md"]

    # A file is passed after the arguments passed by position.
    assert 'client.things.make(\n    "id",\n    doc=Path("/path/to/file"),\n' in python_files["README.md"]
    assert "await client.things.make('id', {\n  doc: fs.createReadStream('/path/to/file'),\n});" in readme
    assert "client.things.make('id', {\n  // ...\n  // @ts-expect-error baz is not yet public" in readme

    # Raw binary in a JSON body is text.
    assert '            body=("string",),\n' in python_files["tests/api_resources/test_blobs.py"]


def test_both_targets_test_with_example_values_that_meet_their_schemas_constraints() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Id: {type: string}
paths:
  /things:
    post:
      requestBody:
        required: true
        content:
          application/json:
            schema:
              type: object
              required: [count, step, code, short, tags, marks, host, id]
              properties:
                count: {type: integer, minimum: 3}
                step: {type: number, exclusiveMinimum: 0, exclusiveMaximum: 1}
                code: {type: string, pattern: '^[A-Z]{2}-\\d{3}$'}
                short: {type: string, minLength: 6}
                tags: {type: array, minItems: 2, items: {type: string}}
                marks: {type: array, minItems: 2, uniqueItems: true, items: {type: string, minLength: 1}}
                host: {type: string, format: ipv4}
                id: {$ref: '#/components/schemas/Id', maxLength: 3}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {create: post /things}}}\n"
    tests = python._generate(spec, config).files["tests/api_resources/test_things.py"]
    typescript_tests = typescript._generate(spec, config).files["tests/api-resources/things.test.ts"]

    # Each example value is one the schema allows, so that the mock server accepts the request. A string with a minimum length, and neither a format nor a pattern, is that many `x`s.
    for value in (
        "count=3",
        "step=0.0625",
        'code="AA-000"',
        'short="xxxxxx"',
        'tags=["string", "string"]',
        'marks=["x", "x1"]',
        'host="127.0.0.1"',
        'id="id"',
    ):
        assert value in tests

    assert "count: 3," in typescript_tests
    assert "code: 'AA-000'," in typescript_tests


def test_both_targets_test_with_arrays_and_objects_that_meet_their_schemas_constraints() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /things:
    post:
      requestBody:
        required: true
        content:
          application/json:
            schema:
              type: object
              minProperties: 1
              dependentRequired: {billing: [card]}
              properties:
                card: {type: string}
                billing: {type: string}
                tags: {type: array, uniqueItems: true, minItems: 3, items: {type: string}}
                nums: {type: array, uniqueItems: true, minItems: 2, items: {type: integer, multipleOf: 1.5, minimum: 1}}
                grid: {type: array, uniqueItems: true, minItems: 3, items: {type: array, uniqueItems: true, minItems: 3, items: {type: integer, minimum: 0, maximum: 2}}}
                steps: {type: array, uniqueItems: true, minItems: 3, items: {type: number, exclusiveMinimum: 0.9, multipleOf: 0.3, maximum: 1.8}}
                near: {type: array, uniqueItems: true, minItems: 3, items: {type: number, exclusiveMinimum: -3, exclusiveMaximum: -1}}
                ids: {type: array, uniqueItems: true, minItems: 2, items: {type: string, format: uuid}}
                main: {type: array, contains: {const: main}, items: {type: string}}
                inner: {type: object, minProperties: 2, properties: {a: {type: string}, b: {type: integer}}}
                names: {type: object, propertyNames: {pattern: '^[a-z]+$'}, additionalProperties: {type: integer}, minProperties: 2}
                empty: {type: object, additionalProperties: {type: integer}, maxProperties: 0}
                nothing: {type: 'null'}
                shape:
                  type: object
                  properties: {kind: {type: string}, r: {type: number}, s: {type: number}}
                  if: {properties: {kind: {const: circle}}}
                  then: {required: [r]}
                  else: {required: [s]}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {create: post /things}}}\n"
    tests = python._generate(spec, config).files["tests/api_resources/test_things.py"]
    typescript_tests = typescript._generate(spec, config).files["tests/api-resources/things.test.ts"]

    # The call with only the required arguments sends the first optional property, as `minProperties` needs, and the one it depends on.
    assert 'create(\n            billing="billing",\n            card="card",\n        )' in tests
    assert "create({\n      billing: 'billing',\n      card: 'card',\n    })" in typescript_tests

    # Unique items differ, and numbers keep within their bounds and on their steps as far as the bounds allow. An array has what its `contains` needs, an object and a map have as many properties as `minProperties` needs under names `propertyNames` allows and no more than `maxProperties` allows, a null is null, and a conditional subschema's required property is there.
    for value in (
        'tags=["string", "string1", "string2"]',
        "nums=[3, 6]",
        "grid=[[0, 1, 2], [1, 2, 0], [2, 0, 1]]",
        "steps=[1.2, 1.5, 1.8]",
        "near=[-2.875, -2.75, -2.625]",
        'ids=["182bd5e5-6e1a-4fe4-a799-aa6d9a6ab26e", "182bd5e5-6e1a-4fe4-a799-aa6d9a6ab26f"]',
        'main=["main"]',
        'inner={\n                "a": "a",\n                "b": 0,\n            }',
        'names={\n                "foo": 0,\n                "aa": 1,\n            }',
        "empty={}",
        "nothing=None",
        'shape={\n                "kind": "kind",\n                "r": 0,\n                "s": 0,\n            }',
    ):
        assert value in tests

    assert "tags: ['string', 'string1', 'string2']," in typescript_tests
    assert "nothing: null," in typescript_tests

    # The type `null` already allows `null`, so it appears once.
    resource = typescript._generate(spec, config).files["src/resources/things.ts"]

    assert "  nothing?: null;\n" in resource


def test_values_made_for_schemas_of_any_type_and_of_parts_meet_their_keywords() -> None:
    schemas = {
        "Bounded": {"allOf": [{"maximum": 30}, {"minimum": 20}]},
        "First": {"allOf": [{}, {"type": "number"}]},
        "Short": {"type": "string", "anyOf": [{"maxLength": 2}, {"minLength": 4}]},
        "Flags": {"additionalProperties": {"type": "boolean"}},
        "Nameless": {"type": "object", "propertyNames": False},
        "Closed": {"type": "array", "prefixItems": [True, False]},
        "Unequal": {"oneOf": [{"type": "number"}, {}]},
        "Chosen": {"if": {"const": 1}, "else": False},
        "Merged": {
            "allOf": [
                {"type": "object", "properties": {"a": {"type": "string"}}},
                {
                    "oneOf": [
                        {"type": "object", "required": ["x"], "properties": {"x": {"type": "integer"}}},
                        {"type": "object", "required": ["y"], "properties": {"y": {"type": "integer"}}},
                    ]
                },
            ]
        },
        "Required": {"type": "object", "oneOf": [{"required": ["foo", "bar"]}, {"required": ["foo", "baz"]}]},
        "Joined": {"allOf": [{"multipleOf": 2}], "anyOf": [{"multipleOf": 3}], "oneOf": [{"multipleOf": 5}]},
        "Contained": {
            "if": {"contains": {"const": "a"}},
            "then": {"if": {"contains": {"const": "b"}}},
            "unevaluatedItems": False,
        },
        "Counted": {
            "allOf": [{"contains": {"multipleOf": 2}}, {"contains": {"multipleOf": 3}}],
            "unevaluatedItems": {"multipleOf": 5},
        },
        "Excluded": {"not": {"anyOf": [True, {"properties": {"foo": True}}], "unevaluatedProperties": False}},
        "Lettered": {"type": "string", "pattern": "^\\p{Letter}+$"},
    }
    spec = {
        "openapi": "3.1.0",
        "info": {"title": "S", "version": "1"},
        "paths": {"/x": {"get": {"responses": {"200": {"description": "ok"}}}}},
        "components": {"schemas": schemas},
    }
    api = _Api(
        orjson.dumps(spec),
        b"organization: {name: shelf}\nresources: {t: {methods: {get: get /x}}}\n",
        language="python",
    )
    made = {
        name: [
            api.sample(api.spec.node({"$ref": f"#/components/schemas/{name}"}, "#"), "s", variant=variant)
            for variant in (0, 1)
        ]
        for name in schemas
    }

    # Each value meets the bounds of each part, the type of a later part, a union's own `type`, and the values of a map.
    assert made["Bounded"] == [20, 20.625]
    assert made["First"] == [0, 1]
    assert made["Short"] == ["s", "s1"]
    assert made["Flags"] == [{"foo": True}, {"foo": False}]

    # A `false` item or name allows none, a `oneOf` has a value one variant alone allows, and an `if` has the value of its branch.
    assert made["Nameless"] == [{}, {}]
    assert made["Closed"] == [[{}], [{"foo": 1}]]
    assert made["Unequal"] == [{}, {"foo": 1}]
    assert made["Chosen"] == [1, 1]
    assert made["Merged"] == [{"x": 0}, {"x": 1}]

    # A map has the names a variant requires, and a union's value meets its own keywords and its other union. A later value the schema does not allow gives way to the first, so `if` and `unevaluatedItems` are met.
    assert made["Required"] == [{"foo": "bar", "bar": "bar1"}, {"foo": "bar1", "bar": "bar2"}]
    assert made["Joined"] == [0, 0]
    assert made["Contained"] == [["a"], ["a"]]
    assert made["Counted"] == [[0], [0]]

    # A value that a `not` excludes is passed over, as is one whose properties are all evaluated where `unevaluatedProperties` is false.
    assert made["Excluded"] == [{"bar": 0}, {"bar": 1}]

    # A pattern's Unicode property escape, which Python lacks, is met by ASCII characters that have the property.
    assert made["Lettered"] == ["s", "AA"]


def test_examples_are_checked_against_what_json_schema_allows() -> None:
    urn = "urn:uuid:deadbeef-1234-ffff-ffff-4321feebdaed"
    named = f"{{U: {{$id: '{urn}', minimum: 30, properties: {{foo: {{$ref: '{urn}'}}}}, example: EXAMPLE}}}}"
    checked = {
        # `unevaluatedProperties` allows the properties that the branch of `if` that applies, and `dependentSchemas`, name.
        "a: {type: object, properties: {p: {type: integer}}, if: {properties: {p: {const: 1}}}, then: {properties: {q: {type: string}}}, unevaluatedProperties: false, example: {p: 1, q: x}}": False,
        "a: {type: object, properties: {p: {type: integer}}, if: {properties: {p: {const: 1}}}, then: {properties: {q: {type: string}}}, unevaluatedProperties: false, example: {p: 2, q: x}}": True,
        "a: {type: object, properties: {p: {}}, dependentSchemas: {p: {properties: {r: {}}}}, unevaluatedProperties: false, example: {p: 1, r: 2}}": False,
        "a: {type: object, properties: {p: {}}, dependentSchemas: {p: {properties: {r: {}}}}, unevaluatedProperties: false, example: {r: 2}}": True,
        # `unevaluatedItems` allows the items that the `contains` of an `if` that matches evaluates.
        "a: {type: array, if: {contains: {const: a}}, unevaluatedItems: false, example: [a]}": False,
        "a: {type: array, if: {contains: {const: a}}, unevaluatedItems: false, example: [b]}": True,
        # A union's value meets its own keywords and one variant at least of each union.
        "a: {type: integer, allOf: [{multipleOf: 2}], oneOf: [{multipleOf: 5}], example: 10}": False,
        "a: {type: integer, allOf: [{multipleOf: 2}], oneOf: [{multipleOf: 5}], example: 5}": True,
        "a: {type: object, oneOf: [{required: [x]}, {required: [y]}], example: {x: 1}}": False,
        "a: {type: object, oneOf: [{required: [x]}, {required: [y]}], example: {z: 1}}": True,
        # A union in a union allows `null` where its variant does, an array of `0.0` is an array of `0`, and an email may quote its local part.
        "a: {type: object, properties: {b: {anyOf: [{anyOf: [{type: 'null'}, {type: string}]}]}}, example: {b: null}}": False,
        "a: {enum: [[0]], example: [0.0]}": False,
        "a: {type: string, format: email, example: '\"joe bloggs\"@example.com'}": False,
        # An object of no properties is still an object.
        "a: {type: object, example: accounts}": True,
        "a: {type: object, example: {b: 1}}": False,
        # A number with no fraction is an integer, even as `2.0`.
        "a: {type: integer, example: 2.0}": False,
        "a: {type: integer, example: 2.5}": True,
        "a: {type: [integer, 'null'], items: {type: string}, example: 3.0}": False,
    }

    # The example of a union is reported by a code of its own.
    for properties, invalid in checked.items():
        codes = _codes(_spec_with(properties)).keys() & {"OAS/InvalidExample", "OAS/InvalidUnionExample"}

        assert bool(codes) is invalid, properties

    # A schema that refers to itself by an `$id` of any scheme is resolved to itself where it is reached again, not as the object its `properties` make of it.
    for example, invalid in (("{foo: 37}", False), ("{foo: 12}", True)):
        spec = _spec_with("a: {$ref: '#/components/schemas/U'}", schemas=named.replace("EXAMPLE", example))

        assert ("OAS/InvalidExample" in _codes(spec)) is invalid, example


def test_python_passes_a_number_with_no_fraction_as_an_integer() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /things:
    post:
      parameters: [{name: limit, in: query, required: true, schema: {type: integer, example: 5.0}}]
      requestBody: {required: true, content: {application/json: {schema: {type: object, required: [n], properties: {n: {type: integer, example: 2.0}, r: {type: number, example: 2.5}}}}}}
      responses: {"204": {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {create: post /things}}}\n"
    output = python._generate(spec, config)
    tests = output.files["tests/api_resources/test_things.py"]

    # The examples are integers, so the test passes them, as `int` takes them, and a number with a fraction keeps it.
    assert "            limit=5,\n            n=2,\n            r=2.5,\n" in tests
    assert not [diagnostic for diagnostic in output.diagnostics if diagnostic.code == "OAS/InvalidExample"]


def test_reports_a_response_example_that_its_schema_does_not_allow() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Doc: {type: object, maxProperties: 2, properties: {ones: {type: array, items: {type: integer}, contains: {const: 1}, maxContains: 2}}}
paths:
  /many:
    get:
      responses: {"200": {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Doc'}, example: {ones: [1, 1, 1]}}}}}
  /wide:
    get:
      responses: {"200": {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Doc'}, examples: {wide: {value: {ones: [1], a: 1, b: 2}}}}}}}
  /fits:
    get:
      responses: {"200": {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Doc'}, example: {ones: [1, 2]}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {docs: {methods: {many: get /many, wide: get /wide, fits: get /fits}}}\n"
    diagnostics = _Api(spec, config, language="python").diagnostics
    invalid = [diagnostic for diagnostic in diagnostics if diagnostic.code == "OAS/InvalidExample"]

    # The example of a response is checked against its schema, by `maxContains` and `maxProperties` too.
    assert sorted(diagnostic.location for diagnostic in invalid) == ["get /many", "get /wide"]
    assert "has 3 items that its `contains` allows" in invalid[0].message + invalid[1].message


def test_a_value_fits_a_schema_unless_it_surely_breaks_a_one_of_or_a_not() -> None:
    cases = [
        # A union's value matches a variant that allows it, whatever a variant that allows nothing says.
        ("{anyOf: [{}, {not: {}}]}", 1, True),
        ("{oneOf: [{}, {not: {}}, {not: {}}]}", 1, True),
        # A `not` refuses only a value that surely matches its schema, which a list of types or another `not` is not sure of.
        ("{not: {type: [integer, boolean]}}", "foo", True),
        ("{not: {not: {}}}", 1, True),
        ("{type: object, not: {required: [a, b]}}", {"a": 1, "b": 2}, False),
        ("{type: object, not: {required: [a, b]}}", {"a": 1}, True),
        # A `oneOf` refuses a value that surely matches two of its variants.
        ("{oneOf: [{type: string}, {type: string, pattern: '^a'}]}", "ab", False),
        ("{oneOf: [{type: string}, {type: string, pattern: '^a'}]}", "b", True),
        # A variant surely matches a value of a union inside it where the value surely matches one variant of that union and each other variant surely refuses it.
        (_TWO_SERVICES, {"type": "http", "host": {"name": "a"}}, False),
        (_TWO_SERVICES, {"type": "http", "host": {"name": "a"}, "proto": "udp"}, True),
        ("{oneOf: [{anyOf: [{type: string}, {type: integer}]}, {type: string}]}", "a", False),
        ("{oneOf: [{anyOf: [{type: string}, {not: {}}]}, {type: integer}]}", "a", True),
        # A type that JSON Schema does not name, such as `unknown`, to which an override assigns a schema of any value, allows any value, as the SDKs type it, alone, in a list of types, and inside an `allOf`. Swagger 2's `file` is a string.
        ("{type: dict}", {}, True),
        ("{type: dict}", "a", True),
        ("{type: unknown}", "a", True),
        ("{type: [dict, string]}", 1, True),
        ("{allOf: [{type: dict}]}", "a", True),
        ("{allOf: [{type: unknown}]}", "a", True),
        ("{allOf: [{type: file}]}", "a", True),
        ("{allOf: [{type: file}]}", 1, False),
    ]

    for schema, value, allowed in cases:
        api = _Api(_spec_with("a: {}", schemas=f"{{S: {schema}}}"), _BOOKS_CONFIG, language="python")
        node = api.spec.node(_at(api.spec.document, "components", "schemas", "S"), "#/components/schemas/S")

        assert api.fits(node, value) is allowed, (schema, value)


def test_a_call_passes_a_value_of_a_union_as_the_variant_whose_constants_it_has_and_that_names_most_of_it() -> None:
    schema = "{oneOf: [{type: object, properties: {k: {const: true}, a: {type: string}, b: {type: string}}}, {type: object, properties: {k: {const: 1}, b: {type: string}}}, {type: array, items: {}}]}"
    api = _Api(_spec_with("a: {}", schemas=f"{{S: {schema}}}"), _BOOKS_CONFIG, language="python")
    raw_variants = cast("list[object]", _at(api.spec.document, "components", "schemas", "S", "oneOf"))
    variants = [
        api.spec.node(raw_variant, f"#/components/schemas/S/oneOf/{index}")
        for index, raw_variant in enumerate(raw_variants)
    ]
    union = api.spec.node(_at(api.spec.document, "components", "schemas", "S"), "#/components/schemas/S")

    # A constant is compared as JSON compares values, so a value whose `k` is `1` is not of the variant whose `k` is `true`, however many of its properties that variant names.
    assert api.passed_variant(union, variants, {"k": 1, "a": "x", "b": "y"}) is variants[1]
    assert api.passed_variant(union, variants, {"k": True, "b": "y"}) is variants[0]
    assert api.passed_variant(union, variants, {"a": "x"}) is variants[0]
    assert api.passed_variant(union, variants, [1]) is variants[2]
    assert api.passed_variant(union, variants, "s") is None


# endregion


# region === Mock server tests ===
def test_the_mock_body_of_a_schema_inside_itself_makes_it_once_more_as_the_document_has_it() -> None:
    spec = b"""openapi: 3.0.3
info: {title: Shelf, version: 1.0.0}
paths:
  /tree: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Node'}}}}}}}
  /json: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {v: {$ref: '#/components/schemas/JSONValue'}, w: {type: array, items: {$ref: '#/components/schemas/JSONValue'}}}}}}}}}}
  /mutual: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/A'}}}}}}}
  /map: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {type: object, additionalProperties: {$ref: '#/components/schemas/M'}}}}}}}}
  /ex: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/E'}}}}}}}
  /nul: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Z'}}}}}}}
  /sub: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/S'}}}}}}}
components:
  schemas:
    Node: {type: object, required: [name], properties: {name: {type: string}, children: {type: array, items: {$ref: '#/components/schemas/Node'}}, parent: {$ref: '#/components/schemas/Node'}}}
    JSONValue: {anyOf: [{additionalProperties: {$ref: '#/components/schemas/JSONValue'}, nullable: true, type: object}, {items: {$ref: '#/components/schemas/JSONValue'}, type: array}, {type: string}]}
    A: {type: object, properties: {b: {$ref: '#/components/schemas/B'}, n: {type: integer, format: int32}}}
    B: {type: object, properties: {a: {$ref: '#/components/schemas/A'}, s: {type: string, example: raw, default: conv}}}
    M: {type: object, allOf: [{type: object, properties: {m: {type: integer}}}], oneOf: [{type: object, properties: {more: {$ref: '#/components/schemas/M'}}}]}
    E: {type: object, properties: {e: {$ref: '#/components/schemas/E'}, x: {type: string, example: ex, x-example: xx}}}
    Z: {type: object, properties: {z: {type: array, items: {$ref: '#/components/schemas/Y'}}}}
    Y: {properties: {z: {$ref: '#/components/schemas/Z'}, y: {type: integer, nullable: true, example: 4}}}
    S: {type: object, properties: {inner: {type: object, properties: {deep: {type: string}, back: {$ref: '#/components/schemas/S/properties/inner'}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {tree: get /tree, json: get /json, mutual: get /mutual, map: get /map, ex: get /ex, nul: get /nul, sub: get /sub}}}\n"
    api = _Api(spec, config, language="python")
    answers = {
        endpoint.route: _MockBody(api.spec, api.transformed).answer(endpoint.reply.at or "")
        for endpoint in api.endpoints
    }

    # Each body is the one the mock server makes. Below the first `$ref` back to a schema around it, the mock server takes the schema as the document has it, so `s` is its `example` and `n` has no bound of its format, and at the next it makes an empty object.
    assert answers["/mutual"] == {"b": {"a": {"b": {"a": {}, "s": "raw"}, "n": 0}, "s": "conv"}, "n": -2147483648}
    assert answers["/ex"] == {"e": {"e": {}, "x": "ex"}, "x": "ex"}
    assert answers["/nul"] == {"z": [{"z": {"z": [{"z": {}, "y": 4}]}, "y": 4}]}
    assert answers["/sub"] == {"inner": {"deep": "string", "back": {"deep": "string", "back": {}}}}
    assert answers["/json"] == {"v": {"property1": {}, "property2": {}}, "w": [{"property1": {}, "property2": {}}]}

    # The mock server still keeps the first variant it made below the `allOf` of the first extra property, so it makes an empty object for it in the second.
    assert answers["/map"] == {"property1": {"more": {"more": {}, "m": 0}, "m": 0}, "property2": {"m": 0}}

    # The SDK requires the `name` that the empty object of `/tree` leaves out, and allows each of the others.
    tests = python._generate(spec, config).files["tests/api_resources/test_things.py"]
    skip = '    @pytest.mark.skip(reason="The mock server may answer with a body that the response\'s schema does not allow")\n    @parametrize\n'

    assert f"{skip}    def test_method_tree(" in tests

    for name in ("json", "mutual", "map", "ex", "nul", "sub"):
        assert f"    def test_method_{name}(" in tests
        assert f"{skip}    def test_method_{name}(" not in tests


def test_the_mock_body_merges_arrays_and_objects_and_stops_deep_inside_as_the_mock_server_does() -> None:
    deep: dict[str, object] = {"type": "string"}

    for _ in range(17):
        deep = {"type": "object", "properties": {"d": deep, "n": {"type": "array", "items": {"type": "integer"}}}}

    spec = f"""openapi: 3.0.3
info: {{title: Shelf, version: 1.0.0}}
paths:
  /mixed: {{get: {{responses: {{'200': {{description: ok, content: {{application/json: {{schema: {{$ref: '#/components/schemas/Mixed'}}}}}}}}}}}}}}
  /rev: {{get: {{responses: {{'200': {{description: ok, content: {{application/json: {{schema: {{$ref: '#/components/schemas/Rev'}}}}}}}}}}}}}}
  /deep: {{get: {{responses: {{'200': {{description: ok, content: {{application/json: {{schema: {orjson.dumps(deep).decode()}}}}}}}}}}}}}
  /has: {{get: {{responses: {{'200': {{description: ok, content: {{application/json: {{schema: {{type: object, properties: {{tags: {{type: array, minItems: 2, contains: {{type: string, example: raw, format: date-time}}}}}}}}}}}}}}}}}}}}
  /text: {{get: {{responses: {{'200': {{description: ok, content: {{application/json: {{schema: {{type: object, properties: {{p: {{type: string, allOf: [{{type: object, properties: {{a: {{type: string}}}}}}]}}}}}}}}}}}}}}}}}}
components:
  schemas:
    Mixed: {{allOf: [{{type: object, properties: {{r: {{type: object, properties: {{a: {{type: string}}}}}}}}}}, {{type: object, properties: {{r: {{type: array, items: {{type: integer}}}}}}}}]}}
    Rev: {{allOf: [{{type: object, properties: {{r: {{type: array, items: {{type: integer}}}}}}}}, {{type: object, properties: {{r: {{type: object, properties: {{a: {{type: string}}}}}}}}}}]}}
""".encode()
    config = b"organization: {name: shelf}\nresources: {things: {methods: {mixed: get /mixed, rev: get /rev, deep: get /deep, has: get /has, text: get /text}}}\n"
    api = _Api(spec, config, language="python")
    answers = {
        endpoint.route: _MockBody(api.spec, api.transformed).answer(endpoint.reply.at or "")
        for endpoint in api.endpoints
    }

    # An object merged into an array sets a key that JSON leaves out, and an array merged into an object sets the keys of its indices.
    assert answers["/mixed"] == {"r": [0]}
    assert answers["/rev"] == {"r": {"0": 0, "a": "string"}}

    # An object merged into text sets the index of each of its characters.
    assert answers["/text"] == {"p": {"0": "s", "1": "t", "2": "r", "3": "i", "4": "n", "5": "g", "a": "string"}}

    # Deeper than fifteen objects and arrays, the mock server makes an empty object or array, or nothing, which is null in an array.
    expected: dict[str, object] = {"d": {}, "n": []}
    expected = {"d": expected, "n": [None]}

    for _ in range(13):
        expected = {"d": expected, "n": [0]}

    assert answers["/deep"] == expected

    # Where there is no `items`, it makes each item by `contains` as the document has it, so it takes its `example`.
    assert answers["/has"] == {"tags": ["raw", "raw"]}


def test_the_mock_body_of_a_boolean_schema_a_condition_and_a_reference_inside_its_own_schema() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /cond: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {if: {properties: {k: {const: x}}}, then: {type: object, required: [k], properties: {k: {type: string}}}}}}}}}}
  /num: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {n: {if: {type: integer}, then: {minimum: 5}, default: 7}}}}}}}}}
  /bools: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {t: true, f: false, r: {$ref: '#/components/schemas/F'}}}}}}}}}
  /none: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {type: array, items: {$ref: '#/components/schemas/F'}, minItems: 3}}}}}}}
  /own: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {p: {$ref: '#/components/schemas/A'}, q: {$ref: '#/components/schemas/C'}, r: {$ref: '#/components/schemas/A/$defs/X'}, s: {$ref: '#/components/schemas/Named'}}}}}}}}}
  /items: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {type: array, items: {$ref: '#/components/schemas/A'}}}}}}}}
  /beside: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {p: {$ref: '#/components/schemas/A', type: object}}}}}}}}}
  /whole: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/C'}}}}}}}
  /both: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {p: {$ref: '#/components/schemas/C', type: string}}}}}}}}}
  /through: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {a: {$ref: '#/components/schemas/Alias/properties/a'}}}}}}}}}
components:
  schemas:
    F: false
    A: {$defs: {X: {type: integer}}, $ref: '#/components/schemas/A/$defs/X'}
    C: {type: object, $defs: {X: {type: object, properties: {a: {type: string}}}}, $ref: '#/components/schemas/C/$defs/X'}
    Named: {$id: 'https://shelf.test/named', $defs: {X: {$anchor: x, type: integer}}, $ref: '#x'}
    Alias: {$ref: '#/components/schemas/Real'}
    Real: {type: object, properties: {a: {type: integer, example: 7}}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {cond: get /cond, num: get /num, bools: get /bools, none: get /none, own: get /own, items: get /items, beside: get /beside, whole: get /whole, both: get /both, through: get /through}}}\n"
    api = _Api(spec, config, language="python")
    endpoints = {endpoint.route: endpoint for endpoint in api.endpoints}
    answers: dict[str, object] = {}

    for route, endpoint in endpoints.items():
        try:
            answers[route] = _MockBody(api.spec, api.served_document).answer(endpoint.reply.at or "")

        except _MockUnknownError:
            answers[route] = None

    # The mock server makes an `if` with a `then` as their merge, before the `default` beside them.
    assert answers["/cond"] == {"k": "x"}
    assert answers["/num"] == {"n": 5}

    # It makes no value for a Boolean schema, which is null in an object, and no items of an array whose items are `false`.
    assert answers["/bools"] == {"t": None, "f": None, "r": None}
    assert answers["/none"] == []

    # The mock server treats a schema with a `$ref` that another `$ref` points inside as an `allOf` of that `$ref`, so it reaches the place the other `$ref` points to, even through an anchor, and makes what JSON Schema allows.
    assert _at(api.served_document, "components", "schemas", "C", "allOf") == [
        {"$ref": "#/components/schemas/C/$defs/X"}
    ]
    assert "$ref" not in cast("dict[str, object]", _at(api.served_document, "components", "schemas", "C"))
    assert answers["/own"] == {"p": 0, "q": {"a": "string"}, "r": 0, "s": 0}
    assert answers["/items"] == [0]
    assert answers["/beside"] == {"p": 0}
    assert answers["/whole"] == {"a": "string"}

    # On its way to a place, the mock server follows the `$ref` of each object it passes, so a `$ref` into a schema that is a `$ref` reaches the place in the schema it leads to.
    assert answers["/through"] == {"a": 7}

    # A keyword beside a `$ref` that the schema it points to also has is served as Pristine SDK parses it, an `allOf`, so the mock server merges the string into the object, as text merges by its characters. The SDK parses the object as its model, which keeps other keys, so the test of the method runs.
    both = _at(
        api.served_document, "paths", "/both", "get", "responses", "200", "content", "application/json", "schema"
    )

    assert _at(both, "properties", "p") == {"type": "string", "allOf": [{"$ref": "#/components/schemas/C"}]}
    assert answers["/both"] == {"p": {"0": "s", "1": "t", "2": "r", "3": "i", "4": "n", "5": "g", "a": "string"}}
    assert not api.mock_answers_invalid(endpoints["/both"])


def test_python_checks_a_mock_array_of_prefix_items_against_its_sdk_type() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /tail:
    get:
      responses: {"200": {description: ok, content: {application/json: {schema: {type: object, properties: {t: {type: array, prefixItems: [{type: string}], items: {type: integer}, default: [a, 1]}}}}}}}
  /tuple:
    get:
      responses: {"200": {description: ok, content: {application/json: {schema: {type: object, properties: {t: {type: array, prefixItems: [{type: string}, {type: integer}], items: false, default: [a, 1]}}}}}}}
  /short:
    get:
      responses: {"200": {description: ok, content: {application/json: {schema: {type: object, properties: {t: {type: array, prefixItems: [{type: string}, {type: integer}], items: false, minItems: 2, default: [a]}}}}}}}
  /swapped:
    get:
      responses: {"200": {description: ok, content: {application/json: {schema: {type: object, properties: {t: {type: array, prefixItems: [{type: string}, {type: integer}], items: false, default: [1, a]}}}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {tail: get /tail, tuple: get /tuple, short: get /short, swapped: get /swapped}}}\n"
    tests = python._generate(spec, config).files["tests/api_resources/test_things.py"]
    skip = '    @pytest.mark.skip(reason="The mock server may answer with a body that the response\'s schema does not allow")\n    @parametrize\n'

    # The SDK types `/tail` as a list of strings and integers, and `/tuple` as a tuple of a string and an integer, which allow the mock server's answers.
    for name in ("tail", "tuple"):
        assert f"    def test_method_{name}(" in tests
        assert f"{skip}    def test_method_{name}(" not in tests

    # A tuple of fewer items than it needs, or of its items in another order, is not one.
    for name in ("short", "swapped"):
        assert f"{skip}    def test_method_{name}(" in tests


_TWO_SERVICES = "{oneOf: [{allOf: [{$ref: '#/components/schemas/Common'}, {properties: {port: {type: integer}}}]}, {allOf: [{$ref: '#/components/schemas/Common'}, {properties: {proto: {enum: [tcp]}}}]}]}, Common: {type: object, required: [type, host], properties: {type: {enum: [http, tcp]}, host: {oneOf: [{type: object, required: [name], properties: {name: {type: string}}}, {type: object, required: [ip], properties: {ip: {type: string}}}]}}}"
"""A `oneOf` of two schemas that allow the same values where the value's `host` matches one variant of its own `oneOf`."""


def test_both_targets_ask_for_a_response_by_its_media_type() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /suffix:
    get:
      responses: {'200': {description: ok, content: {application/vnd.shelf+json: {schema: {type: object, properties: {a: {type: string}}}}}}}
  /plain:
    get:
      responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {a: {type: string}}}}}}}
  /any:
    get:
      responses: {'200': {description: ok, content: {'*/*': {schema: {type: object, properties: {a: {type: string}}}}}}}
  /none:
    delete:
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {suffix: get /suffix, plain: get /plain, any: get /any, gone: delete /none}}}\n"
    resource = python._generate(spec, config).files["src/shelf/resources/things.py"]
    typescript_resource = typescript._generate(spec, config).files["src/resources/things.ts"]

    # A JSON response of another media type is asked for by that type, a JSON response of a media range as `application/json`, which the client sends unless a method sets another, and a method without a response body accepts any type.
    assert resource.count('extra_headers = {"Accept": "application/vnd.shelf+json", **(extra_headers or {})}') == 2
    assert resource.count('extra_headers = {"Accept": "*/*", **(extra_headers or {})}') == 2
    assert resource.count('"Accept"') == 4
    assert typescript_resource.count("buildHeaders([{ Accept: 'application/vnd.shelf+json' }, options?.headers])") == 1
    assert typescript_resource.count("buildHeaders([{ Accept: '*/*' }, options?.headers])") == 1
    assert typescript_resource.count("Accept:") == 2


def test_both_targets_skip_a_test_whose_request_the_mock_server_cannot_accept() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
servers: [{url: https://shelf.test}]
components:
  schemas:
    Broken: {type: object, properties: {a: {$ref: '#nowhere'}}}
paths:
  /xml:
    post:
      requestBody: {required: true, content: {application/xml: {schema: {type: object, properties: {a: {type: string}}}}}}
      responses: {'204': {description: none}}
  /form:
    post:
      requestBody: {required: true, content: {application/x-www-form-urlencoded: {schema: {type: object, required: [tags], properties: {tags: {type: array, items: {type: string}}}}}}}
      responses: {'204': {description: none}}
  /styled:
    post:
      requestBody:
        required: true
        content:
          application/x-www-form-urlencoded:
            schema: {type: object, required: [tags], properties: {tags: {type: array, items: {type: string}}}}
            encoding: {tags: {style: form, explode: true}}
      responses: {'204': {description: none}}
  /empty:
    post:
      requestBody: {required: true, content: {application/x-www-form-urlencoded: {schema: {type: object, properties: {a: {type: string}}}}}}
      responses: {'204': {description: none}}
  /image:
    put:
      requestBody: {required: true, content: {'image/*': {schema: {}}}}
      responses: {'204': {description: none}}
  /any:
    get:
      responses: {'200': {description: ok, content: {'*/*': {schema: {type: object, properties: {a: {type: string}}}}}}}
  /broken:
    post:
      requestBody: {required: true, content: {application/json: {schema: {$ref: '#/components/schemas/Broken'}}}}
      responses: {'204': {description: none}}
  /pair:
    post:
      requestBody: {required: true, content: {application/json: {schema: {type: object, required: [pair], properties: {pair: {type: array, prefixItems: [{type: string}, {type: integer}], items: false}}}}}}
      responses: {'204': {description: none}}
  /zero:
    put:
      requestBody: {required: true, content: {application/json: {schema: {type: integer}}}}
      responses: {'204': {description: none}}
  /moved:
    get:
      servers: [{url: /v2}]
      responses: {'204': {description: none}}
  /short:
    post:
      requestBody: {required: true, content: {application/json: {schema: {type: object, minProperties: 2, properties: {a: {type: string}}}}}}
      responses: {'204': {description: none}}
  /parts:
    post:
      requestBody: {required: true, content: {application/json: {schema: {allOf: [{type: object, minProperties: 2, properties: {a: {type: string}}}]}}}}
      responses: {'204': {description: none}}
  /mixed:
    post:
      requestBody: {required: true, content: {multipart/mixed: {schema: {type: object, required: [a], properties: {a: {type: string}}}}}}
      responses: {'204': {description: none}}
  /counted:
    post:
      requestBody: {required: true, content: {application/json: {schema: {type: object, minProperties: 1, required: [id], properties: {id: {type: string, readOnly: true}, name: {type: string}}}}}}
      responses: {'204': {description: none}}
  /anymeta:
    post:
      requestBody: {required: true, content: {multipart/form-data: {schema: {type: object, required: [meta], properties: {meta: {allOf: [{type: object, x-pristine-sdk-override-schema: {type: unknown}}], example: {k: v}}}}}}}
      responses: {'204': {description: none}}
"""
    routes = {
        "xml": "post /xml",
        "form": "post /form",
        "styled": "post /styled",
        "empty": "post /empty",
        "image": "put /image",
        "any": "get /any",
        "broken": "post /broken",
        "pair": "post /pair",
        "zero": "put /zero",
        "moved": "get /moved",
        "short": "post /short",
        "parts": "post /parts",
        "mixed": "post /mixed",
        "counted": "post /counted",
        "anymeta": "post /anymeta",
    }
    methods = ", ".join(f"{name}: {route}" for name, route in routes.items())
    config = f"organization: {{name: shelf}}\nresources: {{things: {{methods: {{{methods}}}}}}}\n".encode()
    tests = python._generate(spec, config).files["tests/api_resources/test_things.py"]
    typescript_tests = typescript._generate(spec, config).files["tests/api-resources/things.test.ts"]
    reasons = {
        "xml": "The mock server parses a body of application/xml as text, which the body's schema does not allow",
        "form": "The mock server parses each field of a form as text, so it rejects the field tags, which is a list or an object",
        "empty": "The mock server takes an empty form for no body, which the operation requires",
        "image": "The method sends its body as application/octet-stream, which the mock server does not take for image/*",
        "any": "The mock server does not answer a request for application/json with a response of the media range */*",
        "broken": "The mock server cannot load a schema of the method, which has a reference that points nowhere",
        "pair": "The mock server applies `items: false` to the items that `prefixItems` describes, so it rejects any item of them",
        "zero": "The mock server takes a body of zero, false, null, or empty text for no body, which the operation requires",
        "moved": "The method sends its requests under its own server's path /v2, which the mock server does not serve",
        "parts": "The SDKs type an object of the body by its named properties, which are fewer than its `minProperties`",
        "mixed": "The mock server parses a body of multipart/mixed as text, which the body's schema does not allow",
    }

    # Each test the mock server would fail is skipped with the reason, and a form that sets an array field's style is tested. A read-only property counts toward no `minProperties`, so the object's other property is sent, and an object in a field that allows any value is sent as its text.
    assert "test('anymeta: only required params'" in typescript_tests
    assert "def test_method_anymeta(self, client: Shelf)" in tests

    for reason in reasons.values():
        assert f'reason="{reason}"' in tests
        assert f"// skipped: {reason}\n" in typescript_tests

    assert typescript_tests.count("// skipped:") == sum(
        typescript_tests.count(f"// skipped: {reason}\n") for reason in reasons.values()
    )
    assert "test('styled: only required params'" in typescript_tests
    assert (
        "test('counted: only required params', async () => {\n    const responsePromise = client.things.counted({\n      name: 'name',"
        in typescript_tests
    )
    assert (
        '    def test_method_counted(self, client: Shelf) -> None:\n        thing = client.things.counted(\n            name="name",'
        in tests
    )
    assert (
        "// skipped: The mock server parses each field of a form as text, so it rejects the field tags, which is a list or an object\n  test('styled"
        not in typescript_tests
    )

    # The test with all the arguments sends a form of the optional field, so only the test with none of them sends an empty form.
    empty = f'reason="{reasons["empty"]}")\n'

    assert f"{empty}    @parametrize\n    def test_method_empty(" in tests
    assert "\n    @parametrize\n    def test_method_empty_with_all_params(" in tests
    assert f"{empty}    @parametrize\n    def test_method_empty_with_all_params(" not in tests
    assert f"// skipped: {reasons['empty']}\n  test.skip('empty: request options" not in typescript_tests
    assert (
        "\n  test('empty: request options and params are passed correctly', async () => {\n    // The request options reach the request, as their unknown path makes it fail.\n    await expect(\n      client.things.empty(\n        {\n          a: "
        in typescript_tests
    )

    # An object that needs more properties than it names, which are all the SDKs type, has no value that Pristine SDK makes, so its method has no tests.
    assert "test_method_short" not in tests
    assert "client.things.short(" not in typescript_tests


def test_python_retry_tests_mock_the_route_of_a_method_under_its_server() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
servers: [{url: https://shelf.test}]
paths:
  /far: {get: {servers: [{url: 'https://other.test/x'}], responses: {'204': {description: none}}}}
  /near: {get: {servers: [{url: /v2}], responses: {'204': {description: none}}}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {far: get /far, near: get /near}}}\n"
    far = b"organization: {name: shelf}\nresources: {things: {methods: {far: get /far}}}\n"

    # The retry tests mock the route a method requests under the base URL, and are left out where every method has a server of its own outside it.
    tests = python._generate(spec, config).files["tests/test_client.py"]
    alone = python._generate(spec, far).files["tests/test_client.py"]

    assert 'respx_mock.get("/v2/near").mock(' in tests
    assert "test_retries_taken" in tests
    assert "test_retries_taken" not in alone
    assert "test_retrying_timeout_errors_doesnt_leak" not in alone


def test_both_targets_test_with_values_the_whole_schema_allows_and_leave_out_methods_that_allow_none() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Loop: {type: object, required: [next], properties: {next: {$ref: '#/components/schemas/Loop'}}}
paths:
  /a:
    post:
      requestBody: {required: true, content: {application/json: {schema: {type: object, required: [n, when, part], properties: {n: {type: integer, minimum: 3, example: 1}, when: {type: string, format: date, example: soon}, part: {allOf: [{type: object, properties: {k: {type: string}, r: {type: string}}, if: {properties: {k: {const: a}}}, then: {required: [r]}}]}}}}}}
      responses: {'200': {description: ok, content: {application/json: {schema: {allOf: [{type: object}, {type: number}]}}}}}
  /b:
    post:
      requestBody: {required: true, content: {application/json: {schema: {$ref: '#/components/schemas/Loop'}}}}
      responses: {'204': {description: none}}
  /c:
    get:
      parameters: [{in: query, name: pair, schema: {allOf: [{type: array, prefixItems: [{type: string}, {type: integer}], items: false}]}}]
      responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {secret: {type: string, writeOnly: true}, id: {type: string}}}}}}}
"""
    config = (
        b"organization: {name: shelf}\nresources: {things: {methods: {check: post /a, loop: post /b, pairs: get /c}}}\n"
    )
    tests = python._generate(spec, config).files["tests/api_resources/test_things.py"]
    typescript_tests = typescript._generate(spec, config).files["tests/api-resources/things.test.ts"]
    codes = _codes(spec, config)

    # An example outside its schema's bounds or format is replaced, and the conditions of an `allOf` part are met, as `k` is absent and so meets the `if`.
    assert codes["OAS/InvalidExample"] == "note"
    assert '            n=3,\n            part={"r": "r"},\n            when=parse_date("2019-12-27"),' in tests
    assert "      n: 3,\n      part: {\n        r: 'r',\n      },\n      when: '2019-12-27'," in typescript_tests

    # A response whose types contradict is reported, and its method's tests are skipped.
    assert codes["Schema/TypesContradict"] == "warning"
    assert '@pytest.mark.skip(reason="The types in the schema of the response contradict each other")' in tests

    # A body that requires a value of itself allows no value that a test can pass, so its method has no tests.
    assert codes["Schema/NoValueMade"] == "warning"
    assert "test_method_loop" not in tests
    assert "client.things.loop(" not in typescript_tests

    # Python passes a tuple where it types the closed array of an `allOf` part as a tuple.
    assert '            pair=("string", 0),' in tests

    # The README shows a response property that a response has, not one that is write-only.
    shown = config + b"readme: {example_requests: {default: {type: request, endpoint: get /c}}}\n"
    python_readme = python._generate(spec, shown).files["README.md"]
    typescript_readme = typescript._generate(spec, shown).files["README.md"]

    assert "print(thing.id)" in python_readme
    assert "console.log(response.id);" in typescript_readme


def test_both_targets_skip_a_test_whose_parameters_the_mock_server_parses_otherwise() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components: {schemas: {A: {type: object, required: [n], properties: {n: {type: integer}}}}}
paths:
  /u:
    get:
      parameters: [{in: query, name: ids, required: true, schema: {oneOf: [{type: array, items: {type: integer}}]}}]
      responses: {'204': {description: none}}
  /p/{ids}:
    get:
      parameters: [{in: path, name: ids, required: true, schema: {type: array, items: {type: integer}, minItems: 2}}]
      responses: {'204': {description: none}}
  /m:
    get:
      parameters: [{in: query, name: tags, required: true, schema: {type: object, additionalProperties: {type: string}, minProperties: 1}}]
      responses: {'204': {description: none}}
  /n:
    get:
      parameters: [{in: query, name: pairs, required: true, schema: {type: object, additionalProperties: {type: string}}}]
      responses: {'204': {description: none}}
  /x:
    get:
      parameters: [{in: query, name: odd, required: true, schema: {allOf: [{$ref: '#/components/schemas/A'}, {type: string}]}}]
      responses: {'204': {description: none}}
  /l:
    get:
      parameters: [{in: query, name: level, required: true, schema: {enum: [true, 1, high]}}]
      responses: {'204': {description: none}}
  /o:
    get:
      parameters: [{in: query, name: filter, schema: {$ref: '#/components/schemas/A'}}]
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {union: get /u, path: 'get /p/{ids}', tags: get /m, pairs: get /n, odd: get /x, level: get /l, filter: get /o}}}\n"
    tests = python._generate(spec, config).files["tests/api_resources/test_things.py"]
    typescript_tests = typescript._generate(spec, config).files["tests/api-resources/things.test.ts"]

    # The mock server parses an array only through a schema whose own type is an array, stops on a path array of two items, and parses a query object by its named properties alone.
    assert (
        "The mock server parses the query parameter ids as an array or object only where the type of its own schema is that alone"
        in tests
    )
    assert '@pytest.mark.skip(reason="The mock server cannot parse the path parameter ids in its style")' in tests
    assert (
        "The mock server parses the query parameter tags by its named properties alone, which do not match its schema"
        in typescript_tests
    )
    assert "def test_method_pairs(" in tests
    assert "the query parameter pairs" not in tests

    # It compares the text of a value whose schema names no type with each value as it is, and treats a query object that a test leaves out as an empty one.
    assert "The mock server parses the query parameter level as text, which its schema does not allow" in tests
    assert (
        "The mock server treats the query parameter filter, which a test leaves out, as an empty object"
        in typescript_tests
    )

    # An `allOf` of an object and a string allows no value, so the method has no tests, rather than tests with a value its types reject.
    assert _codes(spec, config)["Schema/NoValueMade"] == "warning"
    assert "test_method_odd" not in tests
    assert "client.things.odd(" not in typescript_tests


def test_python_retries_in_the_client_tests_only_a_method_it_can_send() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /n:
    get:
      parameters: [{in: query, name: grid, required: true, schema: {type: object, additionalProperties: {type: array, items: {type: integer}}, minProperties: 1}}]
      responses: {'200': {description: ok, content: {application/json: {schema: {type: string}}}}}
"""
    nested = b"organization: {name: shelf}\nresources: {things: {methods: {grid: get /n}}}\n"
    client_tests = python._generate(spec, nested).files["tests/test_client.py"]

    # The only method nests an array in an object, which its style cannot serialize, so the retry tests and what only they use are left out.
    assert "with_raw_response.grid(" not in client_tests
    assert "def _low_retry_timeout(" not in client_tests
    assert "from typing_extensions import AsyncIterator, override\n" in client_tests
    assert "APITimeoutError" not in client_tests

    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /old: {get: {deprecated: true, responses: {'204': {description: none}}}}
  /new: {get: {responses: {'204': {description: none}}}}
"""
    both = b"organization: {name: shelf}\nresources: {things: {methods: {old: get /old, new: get /new}}}\n"
    only_old = b"organization: {name: shelf}\nresources: {things: {methods: {old: get /old}}}\n"

    # A method that is not deprecated is called first, and the tests of a deprecated one ignore the warning it raises, as the warning fails a test, and the type checker's report of the call.
    client_tests = python._generate(spec, both).files["tests/test_client.py"]

    assert "with_raw_response.new(" in client_tests
    assert "with_raw_response.old(" not in client_tests
    assert "ignore::DeprecationWarning" not in client_tests
    assert "reportDeprecated" not in client_tests

    client_tests = python._generate(spec, only_old).files["tests/test_client.py"]

    assert (
        client_tests.count('    @pytest.mark.filterwarnings("ignore::DeprecationWarning")\n    @pytest.mark.respx')
        == 10
    )
    assert client_tests.count(".old(  # pyright: ignore[reportDeprecated]\n") == 10


def test_both_targets_skip_a_test_that_needs_a_header_openapi_ignores_and_import_a_file_in_a_tuple() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /h:
    get:
      parameters: [{name: Authorization, in: header, required: true, schema: {type: string}}]
      responses: {'204': {description: none}}
  /a:
    get:
      parameters: [{name: Accept, in: header, required: true, schema: {type: string}}]
      responses: {'204': {description: none}}
  /m:
    post:
      requestBody: {required: true, content: {multipart/form-data: {schema: {type: object, required: [t], properties: {t: {type: array, items: false, prefixItems: [{type: string}, {type: string, format: binary}]}}}}}}
      responses: {'204': {description: none}}
"""
    config = (
        b"organization: {name: shelf}\nresources: {things: {methods: {auth: get /h, accept: get /a, pair: post /m}}}\n"
    )
    tests = python._generate(spec, config).files["tests/api_resources/test_things.py"]
    typescript_tests = typescript._generate(spec, config).files["tests/api-resources/things.test.ts"]

    # The mock server requires the header, which the SDKs do not send, but not `Accept`, which they always send, and a file among `prefixItems` is made with `toFile`.
    assert tests.count("The mock server requires the header Authorization, which OpenAPI ignores as a parameter") == 6
    assert tests.count("The mock server requires the header") == 6
    assert (
        "  // skipped: The mock server requires the header Authorization, which OpenAPI ignores as a parameter\n"
        in typescript_tests
    )
    assert typescript_tests.count("The mock server requires the header") == 1
    assert "import Shelf, { toFile } from 'shelf';" in typescript_tests


# endregion


# region === Schema names and references ===
# region --- Names and references ---
def test_both_targets_name_an_object_whose_property_name_is_not_a_type_name() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /t:
    post:
      requestBody: {required: true, content: {application/json: {schema: {type: object, properties: {2nd: {type: object, properties: {a: {type: string}}}, none: {type: object, properties: {b: {type: string}}}, '+': {type: object, properties: {c: {type: string}}}}}}}}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {create: post /t}}}\n"
    params = python._generate(spec, config).files["src/shelf/types/thing_create_params.py"]
    resource = typescript._generate(spec, config).files["src/resources/things.ts"]

    # A name that starts with a digit takes a word before it, a Python keyword one after it, and a name without any word is `Model` or `Item`.
    assert re.findall(r"^class (\w+)", params, re.M) == ["ThingCreateParams", "Model", "Model2nd", "NoneModel"]
    assert re.findall(r"^export interface (\w+)", resource, re.M) == ["ThingCreateParams"]
    assert re.findall(r"^  export interface (\w+)", resource, re.M) == ["Item", "Model2nd", "None"]

    # A model the config names is a class and a module, so its name starts with a letter.
    models = b"organization: {name: shelf}\nresources: {things: {models: {3d: Thing}, methods: {create: post /t}}}\n"
    shared = spec.replace(b"paths:", b"components: {schemas: {Thing: {type: object}}}\npaths:")

    for target in (python, typescript):
        with pytest.raises(ValueError, match="The model things.3d has an invalid name"):
            target._generate(shared, models)


def test_both_targets_type_a_reference_to_its_own_schema_with_keywords_beside_it() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    A: {type: object, properties: {name: {type: string}, b: {$ref: '#/components/schemas/A', properties: {z: {type: string}}}}}
paths:
  /t:
    post:
      requestBody: {required: true, content: {application/json: {schema: {$ref: '#/components/schemas/A'}}}}
      responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/A'}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {models: {a: A}, methods: {create: post /t}}}\n"
    model = python._generate(spec, config).files["src/shelf/types/a.py"]
    resource = typescript._generate(spec, config).files["src/resources/things.ts"]

    # The property is the schema and its own keywords together, whose property of the same name is the same type again. TypeScript extends the model, and Python spells out its fields, as a class cannot extend the class still being defined around it.
    assert (
        "class B(BaseModel):\n    b: Optional[B] = None\n\n    name: Optional[str] = None\n\n    z: Optional[str] = None\n"
        in model
    )
    assert model.index("class B(BaseModel):") < model.index("class A(BaseModel):")
    assert "  export interface B extends A {\n    z?: string;\n  }" in resource


def test_both_targets_serve_the_mock_server_references_as_json_pointers() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Event:
      $id: https://shelf.test/schemas/event
      type: object
      properties:
        where: {$ref: place}
        node: {$ref: '#node'}
        percent: {$ref: '#/$defs/percent%25field'}
        slash: {$ref: '#/$defs/a~1b'}
      $defs: {'percent%field': {type: string}, a/b: {type: integer}}
      example: {$id: kept}
    Place:
      $id: https://shelf.test/schemas/place
      type: object
      properties: {name: {type: string}, $id: {type: string}}
    Node: {$anchor: node, type: object, properties: {v: {type: integer}}}
    Doc: {type: object, properties: {d: {type: object, default: {$ref: '#/nowhere'}}, e: {enum: [{$ref: '#x'}]}, content: {type: object, default: {$ref: '#/nowhere'}}}, x-note: {$ref: other.json}}
    default: {type: object, properties: {n: {$ref: '#/components/schemas/Node'}}}
  responses: {x-named: {description: named, content: {application/json: {schema: {$ref: '#/components/schemas/Node'}}}}}
  links: {Again: {operationId: list, requestBody: {$ref: '#/nowhere'}, parameters: {p: {$ref: '#/nowhere'}}}}
  x-note: {$ref: '#/nowhere'}
paths:
  x-note: {$ref: '#/nowhere'}
  /events:
    post:
      requestBody: {required: true, content: {application/json: {schema: {$ref: '#/components/schemas/Event'}}}}
      responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Event'}}}}}
  /docs:
    get:
      responses:
        x-note: {$ref: '#/nowhere'}
        '200': {description: ok, links: {Next: {operationId: list, requestBody: {$ref: '#/nowhere'}}}, content: {application/json: {schema: {$ref: '#/components/schemas/Doc'}, example: {d: {$ref: '#/components/schemas/Doc'}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {events: {methods: {create: post /events}}, docs: {methods: {list: get /docs}}}\n"

    # The references resolve as JSON pointers into the document, as URI fragments that percent-encode a `%`, the identifiers and anchors are left out, and an example and a property named `$id` are kept.
    for target in (python, typescript):
        served = orjson.loads(target._generate(spec, config).files["openapi.yaml"])
        schemas = served["components"]["schemas"]

        assert schemas["Event"]["properties"] == {
            "where": {"$ref": "#/components/schemas/Place"},
            "node": {"$ref": "#/components/schemas/Node"},
            "percent": {"$ref": "#/components/schemas/Event/$defs/percent%25field"},
            "slash": {"$ref": "#/components/schemas/Event/$defs/a~1b"},
        }
        assert "$id" not in schemas["Event"]
        assert "$id" not in schemas["Place"]
        assert "$anchor" not in schemas["Node"]
        assert schemas["Event"]["example"] == {"$id": "kept"}
        assert schemas["Place"]["properties"]["$id"] == {"type": "string"}

        # A value with an object inside that the mock server treats as a reference, to a JSON pointer or to another document, is left out, and one with an anchor is kept. A property or a schema whose name is a keyword is taken as a name.
        assert schemas["Doc"] == {
            "type": "object",
            "properties": {"d": {"type": "object"}, "e": {"enum": [{"$ref": "#x"}]}, "content": {"type": "object"}},
        }
        assert schemas["default"]["properties"] == {"n": {"$ref": "#/components/schemas/Node"}}
        assert "x-note" not in served["components"]
        assert "example" not in served["paths"]["/docs"]["get"]["responses"]["200"]["content"]["application/json"]

        # An extension of the Paths or Responses Object and the values a link sends are data too, and a component named like an extension is not.
        assert "x-note" not in served["paths"]
        assert "x-note" not in served["paths"]["/docs"]["get"]["responses"]
        assert served["components"]["links"] == {"Again": {"operationId": "list"}}
        assert served["paths"]["/docs"]["get"]["responses"]["200"]["links"] == {"Next": {"operationId": "list"}}
        assert served["components"]["responses"]["x-named"]["content"]["application/json"]["schema"] == {
            "$ref": "#/components/schemas/Node"
        }

    # The mock server answers otherwise than with an example it ignores, so the test of the method is skipped.
    tests = python._generate(spec, config).files["tests/api_resources/test_docs.py"]
    skip = '    @pytest.mark.skip(reason="The mock server may answer with a body that the response\'s schema does not allow")\n    @parametrize\n'

    assert f"{skip}    def test_method_list(" in tests


def test_a_reference_inside_data_is_a_value_that_is_neither_followed_nor_rewritten() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    List: {$id: https://shelf.test/list, type: array, items: {$dynamicRef: '#item'}, default: [{$ref: '#item'}], $defs: {item: {$dynamicAnchor: item}}}
    Strings: {$id: https://shelf.test/strings, $ref: list, $defs: {item: {$dynamicAnchor: item, type: string}}}
    Blob: {type: object, properties: {raw: {type: string, format: binary}}}
paths:
  /strings: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Strings'}}}}}}}
  /blob: {post: {requestBody: {required: true, content: {application/json: {schema: {$ref: '#/components/schemas/Blob'}}}}, responses: {'200': {description: ok}}}}
  /upload: {post: {requestBody: {required: true, content: {multipart/form-data: {schema: {type: object, properties: {f: {type: string, format: binary}}, example: {f: {$ref: '#/components/schemas/Blob'}}}}}}, responses: {'200': {description: ok}}}}
"""
    config = b"organization: {name: shelf}\nresources: {d: {models: {blob: Blob}, methods: {strings: get /strings, blob: post /blob, upload: post /upload}}}\n"
    api = _Api(spec, config, language="python")
    multipart, other = api.sent_in

    # The copy that binds a dynamic reference keeps the default as it is, and an example of a multipart body reaches no schema, so the raw binary of `Blob` is text.
    assert _at(api.spec.document, "x-pristine-sdk-bound", 0, "default") == [{"$ref": "#item"}]
    assert "#/components/schemas/Blob" not in multipart
    assert "#/components/schemas/Blob" in other


def test_the_mock_server_is_served_no_response_header_whose_schema_is_an_array_or_an_object() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  headers:
    Listed: {schema: {type: array, items: {type: string}}}
  responses:
    Shared: {description: ok, headers: {X-Shared: {schema: {type: object}}, X-Kept: {schema: {type: string}}}}
paths:
  /a:
    get:
      responses:
        '200':
          description: ok
          headers:
            X-List: {$ref: '#/components/headers/Listed'}
            X-Object: {schema: {properties: {a: {type: string}}}}
            X-Count: {schema: {type: integer}}
            X-Json: {content: {application/json: {schema: {type: object}}}}
        '404': {$ref: '#/components/responses/Shared'}
"""
    api = _Api(spec, b"organization: {name: shelf}\nresources: {things: {methods: {get: get /a}}}\n", language="python")
    served = api.served_document

    # The mock server stops once it sends such a header, so it is left out wherever the response is, and a header of a scalar or of `content` is kept.
    assert sorted(cast("dict[str, object]", _at(served, "paths", "/a", "get", "responses", "200", "headers"))) == [
        "X-Count",
        "X-Json",
    ]
    assert sorted(cast("dict[str, object]", _at(served, "components", "responses", "Shared", "headers"))) == ["X-Kept"]


def test_the_mock_server_is_served_each_schema_in_a_form_its_validator_compiles() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Empty: {type: string, enum: []}
    Twice: {enum: [a, 1, a, 1.0, true]}
    Needs: {type: object, required: [a, a, b], properties: {a: {type: string}, b: {type: string}}}
    Either: {anyOf: [true, false]}
    One: {oneOf: [false]}
    Mixed: {anyOf: [true, {type: string}]}
    Every: {allOf: [true, false]}
    Brace: {type: string, pattern: 'a{'}
    Pythonic: {type: string, pattern: '^a\\Z'}
    Broken: {type: string, pattern: '([a-z'}
paths:
  /a: {get: {responses: {'204': {description: none}}}}
"""
    api = _Api(spec, b"organization: {name: shelf}\nresources: {things: {methods: {get: get /a}}}\n", language="python")
    schemas = cast("dict[str, object]", _at(api.served_document, "components", "schemas"))

    # Its validator refuses an empty `enum`, an item listed twice, and a union of Boolean schemas alone, and then checks no request against the schema, so they are served in forms of the same meaning, but for the empty `enum`, which Pristine SDK ignores.
    assert schemas["Empty"] == {"type": "string"}
    assert schemas["Twice"] == {"enum": ["a", 1, True]}
    assert _at(schemas, "Needs", "required") == ["a", "b"]
    assert schemas["Either"] == {"anyOf": [{}, {"not": {}}]}
    assert schemas["One"] == {"oneOf": [{"not": {}}]}
    assert schemas["Mixed"] == {"anyOf": [True, {"type": "string"}]}
    assert schemas["Every"] == {"allOf": [True, False]}

    # Nor a pattern its validator, which accepts only ECMAScript's Unicode mode, cannot compile, so a pattern is served in that mode's syntax, or without it where it has none.
    assert schemas["Brace"] == {"type": "string", "pattern": r"a\{"}
    assert schemas["Pythonic"] == {"type": "string"}
    assert schemas["Broken"] == {"type": "string"}

    # Nor `nullable` without a `type`, so a schema that allows `null` is a union of itself and `null`, where each reference into it follows it, and one that does not leaves `nullable` out.
    spec = b"""openapi: 3.0.3
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Base: {type: object, properties: {a: {type: string}}}
    Wrap: {nullable: true, allOf: [{$ref: '#/components/schemas/Base'}], properties: {inner: {nullable: true, properties: {z: {type: integer}}}}}
    Inner: {$ref: '#/components/schemas/Wrap/properties/inner/properties/z'}
    Off: {nullable: false, allOf: [{$ref: '#/components/schemas/Base'}]}
    Typed: {type: string, nullable: true}
    Bounded: {type: integer, minimum: 0, exclusiveMinimum: true, maximum: 9, exclusiveMaximum: false}
    Kinds: {type: string, enum: [a, null], nullable: true}
    OnlyNull: {type: string, enum: [null], nullable: true}
  securitySchemes:
    enum: {type: http, scheme: bearer}
    required: {type: oauth2, flows: {clientCredentials: {tokenUrl: 'https://a.test/t', scopes: {read: r}}}}
security: [{enum: [], required: [read, read]}]
paths:
  /a: {get: {responses: {'204': {description: none}}}}
"""
    api = _Api(spec, b"organization: {name: shelf}\nresources: {things: {methods: {get: get /a}}}\n", language="python")
    served = api.served_document
    schemas = cast("dict[str, object]", _at(served, "components", "schemas"))

    # Only schemas are served in another form, so a security requirement whose schemes are named as keywords keeps its scopes.
    assert served["security"] == [{"enum": [], "required": ["read", "read"]}]

    assert schemas["Wrap"] == {
        "anyOf": [
            {
                "allOf": [{"$ref": "#/components/schemas/Base"}],
                "properties": {"inner": {"anyOf": [{"properties": {"z": {"type": "integer"}}}, {"type": "null"}]}},
            },
            {"type": "null"},
        ]
    }
    assert schemas["Inner"] == {"$ref": "#/components/schemas/Wrap/anyOf/0/properties/inner/anyOf/0/properties/z"}
    assert schemas["Off"] == {"allOf": [{"$ref": "#/components/schemas/Base"}]}
    assert schemas["Typed"] == {"type": "string", "nullable": True}

    # It adds `null` to the `enum` of a nullable schema, so the served `enum` has it only where nothing else does.
    assert schemas["Kinds"] == {"type": "string", "enum": ["a"], "nullable": True}
    assert schemas["OnlyNull"] == {"enum": [None]}

    # Its validator refuses a Boolean bound in a schema met again inside itself, so a bound is served as the number in its place.
    assert schemas["Bounded"] == {"type": "integer", "exclusiveMinimum": 0, "maximum": 9}


def test_the_mock_server_treats_a_reference_with_keywords_beside_it_as_pristine_sdk_does() -> None:
    schemas = """components:
  schemas:
    S: {type: string}
    O: {type: object, required: [a], properties: {a: {type: string}}}
    F: false
    T: {$ref: '#/components/schemas/S', description: t, default: tt}
    Tree: {type: object, properties: {label: {type: string}, children: {type: array, items: {$ref: '#/components/schemas/Tree', readOnly: true}}}}
    B: {type: object, properties: {c: {type: object, properties: {back: {$ref: '#/components/schemas/B/properties/c'}}}}}
    Doc:
      type: object
      properties:
        short: {$ref: '#/components/schemas/S', minLength: 5, description: d}
        noted: {$ref: '#/components/schemas/O', description: n, readOnly: true}
        never: {$ref: '#/components/schemas/F', description: f, x-note: n}
        chained: {$ref: '#/components/schemas/T', title: c}
        deep: {$ref: '#/components/schemas/B', description: b}
  parameters:
    P: {name: p, in: query, schema: {type: string}}
  requestBodies:
    R: {content: {application/json: {schema: {$ref: '#/components/schemas/O'}}}}
paths:
  /docs:
    get:
      parameters: [{$ref: '#/components/parameters/P', description: q, required: true, schema: {$ref: '#/nowhere'}}]
      responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Doc'}}}}}
    post:
      requestBody: {$ref: '#/components/requestBodies/R', required: true}
      responses: {'204': {description: ok}}
  /tree: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Tree'}}}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {docs: {methods: {list: get /docs, create: post /docs, tree: get /tree}}}\n"
    older = _Api(
        f"openapi: 3.0.3\ninfo: {{title: Shelf, version: 1.0.0}}\n{schemas}".encode(), config, language="python"
    )
    newer = _Api(
        f"openapi: 3.1.0\ninfo: {{title: Shelf, version: 1.0.0}}\n{schemas}".encode(), config, language="python"
    )

    for api in (older, newer):
        served = api.served_document
        properties = cast("dict[str, object]", _at(served, "components", "schemas", "Doc", "properties"))
        operations = cast("dict[str, dict[str, object]]", _at(served, "paths", "/docs"))

        # OpenAPI 3.0 ignores a keyword beside a `$ref` that constrains the value, and from OpenAPI 3.1 the two make an `allOf`, as Pristine SDK parses them, so the mock server checks a request as the SDK sends it. A keyword that only documents is left out.
        assert properties["short"] == (
            {"$ref": "#/components/schemas/S"}
            if api is older
            else {"minLength": 5, "allOf": [{"$ref": "#/components/schemas/S"}]}
        )

        # A keyword that describes the value makes an `allOf` too, so a schema inside itself through the `$ref` is not merged into itself. Each `$ref` on the way keeps its own.
        assert properties["noted"] == {"readOnly": True, "allOf": [{"$ref": "#/components/schemas/O"}]}
        assert properties["never"] == {"$ref": "#/components/schemas/F"}
        assert properties["chained"] == {"$ref": "#/components/schemas/T"}
        assert _at(served, "components", "schemas", "T") == {
            "default": "tt",
            "allOf": [{"$ref": "#/components/schemas/S"}],
        }

        # Beside a `$ref` that is not a schema, OpenAPI ignores every keyword, as Pristine SDK does, so the mock server requires no parameter or body that the SDK may leave out. A reference that points nowhere inside such a keyword is not served, so no method is skipped for it.
        assert operations["get"]["parameters"] == [{"$ref": "#/components/parameters/P"}]
        assert operations["post"]["requestBody"] == {"$ref": "#/components/requestBodies/R"}
        assert not api.mock_marks["dangling"]

        # No `$ref` is left with keywords beside it, so no order in which the mock server walks the document changes what it resolves, and the body it makes is known.
        stack: list[object] = [served]

        while stack:
            value = stack.pop()

            if isinstance(value, list):
                stack += value

            elif isinstance(value, dict):
                assert not ("$ref" in value and len(value) > 1)

                stack += value.values()

        assert _MockBody(api.spec, served).answer(
            "#/paths/~1docs/get/responses/200/content/application~1json/schema"
        ) == {
            "short": "string",
            "noted": {"a": "string"},
            "never": None,
            "chained": "string",
            "deep": {"c": {"back": {"back": {}}}},
        }
        assert _MockBody(api.spec, served).answer(
            "#/paths/~1tree/get/responses/200/content/application~1json/schema"
        ) == {"label": "string", "children": [{"label": "string", "children": [{}]}]}

    # Steady is served the same document.
    steady = _Api(
        f"openapi: 3.1.0\ninfo: {{title: Shelf, version: 1.0.0}}\n{schemas}".encode(),
        config + b"settings: {mock_server: steady}\n",
        language="python",
    )

    assert steady.served_document == newer.served_document

    # A reference that points nowhere, inside a keyword OpenAPI 3.0 ignores, is not served, so the method is not skipped for it.
    ignored = _Api(
        b"openapi: 3.0.3\ninfo: {title: Shelf, version: 1.0.0}\ncomponents: {schemas: {S: {type: array, items: {type: string}}}}\npaths:\n  /docs: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/S', items: {$ref: '#/nowhere'}}}}}}}}\n",
        config,
        language="python",
    )

    content = _at(ignored.served_document, "paths", "/docs", "get", "responses", "200", "content")

    assert _at(content, "application/json", "schema") == {"$ref": "#/components/schemas/S"}
    assert not ignored.mock_marks["dangling"]


def test_both_targets_type_the_values_of_keys_that_match_patterns() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Leaf: {type: object, properties: {n: {type: integer}}}
    Shape:
      type: object
      properties:
        labels: {type: object, patternProperties: {'^x-': {type: string}}, additionalProperties: false}
        mixed: {type: object, patternProperties: {'^n-': {type: integer}}, additionalProperties: {type: string}}
        named: {type: object, properties: {id: {type: string}}, patternProperties: {'^x-': {type: integer}}, additionalProperties: false}
        leaves: {type: object, patternProperties: {'^b': {$ref: '#/components/schemas/Leaf'}}, additionalProperties: false}
paths:
  /t:
    post:
      requestBody: {required: true, content: {application/json: {schema: {$ref: '#/components/schemas/Shape'}}}}
      responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Shape'}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {models: {leaf: Leaf, shape: Shape}, methods: {create: post /t}}}\n"
    model = python._generate(spec, config).files["src/shelf/types/shape.py"]
    resource = typescript._generate(spec, config).files["src/resources/things.ts"]

    # A key that matches a pattern has the value that pattern defines, and any other key the value `additionalProperties` defines.
    assert "    labels: Optional[Dict[str, str]] = None\n" in model
    assert "    mixed: Optional[Dict[str, Union[int, str]]] = None\n" in model
    assert "    leaves: Optional[Dict[str, Leaf]] = None\n" in model
    assert "  labels?: { [key: string]: string };" in resource
    assert "  mixed?: { [key: string]: number | string };" in resource
    assert "  leaves?: { [key: string]: Leaf };" in resource
    assert "    id?: string;\n\n    [k: string]: number | string | undefined;\n" in resource


def test_typescript_lists_each_member_of_a_union_once() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Shape:
      type: object
      properties:
        tuple: {type: array, prefixItems: [{type: string}], items: {anyOf: [{type: string}, {type: number}]}}
        nested: {anyOf: [{anyOf: [{type: string}, {type: number}]}, {type: string}]}
        quoted: {anyOf: [{enum: ['a | b', "c'|d"]}, {type: string}, {enum: ['a | b']}]}
        open: {type: object, properties: {id: {anyOf: [{type: string}, {type: number}]}}, additionalProperties: {anyOf: [{type: number}, {type: boolean}]}}
paths:
  /t:
    post:
      requestBody: {required: true, content: {application/json: {schema: {$ref: '#/components/schemas/Shape'}}}}
      responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Shape'}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {models: {shape: Shape}, methods: {create: post /t}}}\n"
    resource = typescript._generate(spec, config).files["src/resources/things.ts"]

    # A union inside a union, or beside the types of `prefixItems` or an index signature, is flattened into its members, and a bar inside a literal is part of it.
    assert "  tuple?: Array<string | number>;" in resource
    assert "  nested?: string | number;" in resource
    assert "  quoted?: 'a | b' | \"c'|d\" | (string & {});" in resource
    assert "    [k: string]: number | boolean | string | undefined;" in resource


def test_both_targets_name_a_union_variant_in_pascal_case_once() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    kyb-kyc-patch-response: {type: object, properties: {token: {type: string}}}
    iam_member: {type: object, properties: {email: {type: string}}}
    shelf: {type: object, properties: {entry: {oneOf: [{title: Eval Grader, type: object, properties: {a: {type: string}}}, {$ref: '#/components/schemas/iam_member'}]}}}
paths:
  /t:
    get:
      responses: {'200': {description: ok, content: {application/json: {schema: {oneOf: [{$ref: '#/components/schemas/kyb-kyc-patch-response'}, {$ref: '#/components/schemas/iam_member'}]}}}}}
  /u:
    get:
      responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/shelf'}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {retrieve: get /t, list: get /u}}}\n"
    files = python._generate(spec, config).files
    resource = typescript._generate(spec, config).files["src/resources/things.ts"]

    # Initialisms side by side stay apart, as a second pass would take `KYBKYC` as one word, and a title is cased as the names around it are.
    assert (
        "ThingRetrieveResponse: TypeAlias = Union[KYBKYCPatchResponse, IAMMember]\n"
        in files["src/shelf/types/thing_retrieve_response.py"]
    )
    assert (
        "Entry: TypeAlias = Union[EntryEvalGrader, EntryIAMMember]\n" in files["src/shelf/types/thing_list_response.py"]
    )
    assert "  | ThingRetrieveResponse.KYBKYCPatchResponse\n  | ThingRetrieveResponse.IAMMember;" in resource
    assert "  entry?: ThingListResponse.EvalGrader | ThingListResponse.IAMMember;" in resource

    # A variant with no name is named by the value of the discriminator property it allows, or else by its one property.
    unnamed = spec.replace(
        b"    shelf: {type: object, properties: {entry:",
        b"""    shelf:
      type: object
      properties:
        action: {discriminator: {propertyName: type}, oneOf: [{type: object, required: [type], properties: {type: {type: string, enum: [MOVE]}, to: {type: string}}}, {type: object, required: [type], properties: {type: {type: string, enum: [RELEASE]}}}]}
        position: {oneOf: [{type: object, required: [index], properties: {index: {type: integer}}}, {type: object, properties: {a: {type: string}, b: {type: string}}}]}
        wordless: {oneOf: [{type: object, properties: {'+': {type: string}}}, {title: '!!', type: object, properties: {a: {type: string}, b: {type: string}}}]}
    other: {type: object, properties: {entry:""",
    )
    list_response = python._generate(unnamed, config).files["src/shelf/types/thing_list_response.py"]
    resource = typescript._generate(unnamed, config).files["src/resources/things.ts"]

    assert (
        'Action: TypeAlias = Annotated[Union[ActionMove, ActionRelease], PropertyInfo(discriminator="type")]\n'
        in list_response
    )
    assert "Position: TypeAlias = Union[PositionIndex, PositionUnionMember1]\n" in list_response

    # A name with no word, which would leave the variant with the union's own name, gives way to the next.
    assert "Wordless: TypeAlias = Union[WordlessUnionMember0, WordlessUnionMember1]\n" in list_response
    assert "  action?: ThingListResponse.Move | ThingListResponse.Release;" in resource
    assert "  position?: ThingListResponse.Index | ThingListResponse.UnionMember1;" in resource


# endregion


# region --- allOf and unions ---
def test_both_targets_type_an_object_whose_union_only_requires_properties_as_the_object() -> None:
    spec = b"""openapi: 3.0.0
info: {title: Shelf, version: 1.0.0}
paths:
  /a:
    post:
      requestBody: {required: true, content: {application/json: {schema: {type: object, properties: {fs: {type: object, properties: {ids: {type: array, items: {type: string}}, stores: {type: array, items: {type: string}}}, oneOf: [{required: [ids]}, {required: [stores]}]}}}}}}
      responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {fs: {type: object, properties: {ids: {type: string}}, anyOf: [{required: [ids], type: object}, {required: [other]}]}}}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {create: post /a}}}\n"
    files = python._generate(spec, config).files
    resource = typescript._generate(spec, config).files["src/resources/things.ts"]

    # A `oneOf` or `anyOf` that only requires one property or another adds no shape, even where a variant says it is an object, so each property is an optional field.
    assert (
        "class Fs(TypedDict, total=False):\n    ids: SequenceNotStr[str]\n\n    stores: SequenceNotStr[str]\n"
        in files["src/shelf/types/thing_create_params.py"]
    )
    assert "class Fs(BaseModel):\n    ids: Optional[str] = None\n" in files["src/shelf/types/thing_create_response.py"]
    assert "  export interface Fs {\n    ids?: Array<string>;\n\n    stores?: Array<string>;\n  }" in resource


def test_both_targets_type_an_all_of_of_a_part_that_is_not_an_object_as_that_part() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    B: {allOf: [{enum: [b, null, 1]}]}
paths:
  /t:
    post:
      requestBody: {required: true, content: {application/json: {schema: {type: object, properties: {b: {$ref: '#/components/schemas/B'}}}}}}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {models: {b: B}, methods: {create: post /t}}}\n"
    model = python._generate(spec, config).files["src/shelf/types/b.py"]
    resource = typescript._generate(spec, config).files["src/resources/things.ts"]

    # The enum is not merged as an object, so its values are the type.
    assert 'B: TypeAlias = Optional[Literal["b", 1]]\n' in model
    assert "export type B = 'b' | 1 | null;" in resource


def test_both_targets_leave_out_the_tests_of_a_method_whose_one_of_has_no_value_made_of_one_variant_alone() -> None:
    spec = b"""openapi: 3.0.3
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Order: {type: object, required: [amount], properties: {amount: {type: integer}}}
    Expected: {type: object, properties: {amount: {type: integer}}}
    Pick: {type: object, required: [kind], properties: {kind: {type: string, enum: [a]}}}
    Other: {type: object, required: [kind], properties: {kind: {type: string, enum: [b]}}}
paths:
  /bulk:
    post:
      requestBody:
        required: true
        content:
          application/json:
            schema:
              type: object
              required: [resources]
              properties: {resources: {type: array, items: {oneOf: [{$ref: '#/components/schemas/Order'}, {$ref: '#/components/schemas/Expected'}, {type: object, properties: {id: {type: string}}}]}}}
      responses: {'204': {description: none}}
  /picks:
    post:
      requestBody:
        required: true
        content:
          application/json:
            schema: {type: object, required: [pick], properties: {pick: {oneOf: [{$ref: '#/components/schemas/Pick'}, {$ref: '#/components/schemas/Other'}]}}}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {bulk: {methods: {create: post /bulk}}, picks: {methods: {create: post /picks}}}\n"

    # Each value made for the items matches more than one variant, which the mock server refuses for a `oneOf`, so the method has no tests. A `oneOf` whose value matches one variant alone keeps them.
    for output, folder in (
        (python._generate(spec, config), "tests/api_resources/test_"),
        (typescript._generate(spec, config), "tests/api-resources/"),
    ):
        unmade = [diagnostic.location for diagnostic in output.diagnostics if diagnostic.code == "Schema/NoValueMade"]

        assert unmade == ["post /bulk"]
        assert not any(path.startswith(folder + "bulk") for path in output.files)
        assert any(path.startswith(folder + "picks") for path in output.files)


def test_both_targets_merge_a_property_that_parts_of_a_part_of_an_all_of_name() -> None:
    spec = b"""openapi: 3.0.3
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Base: {type: object, properties: {success: {type: boolean}}}
    Meeting: {type: object, properties: {id: {type: string}}}
    Wrapped:
      allOf:
        - $ref: '#/components/schemas/Base'
        - allOf:
            - {type: object, properties: {data: {$ref: '#/components/schemas/Meeting'}}}
            - {type: object, properties: {data: {type: object, properties: {title: {type: string}}}}}
          type: object
    Single:
      allOf:
        - $ref: '#/components/schemas/Wrapped'
        - {type: object, properties: {data: {type: object, properties: {size: {type: integer}}}}}
paths:
  /meetings:
    get:
      responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Single'}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {meetings: {methods: {get: get /meetings}}}\n"
    output = python._generate(spec, config)
    output_ts = typescript._generate(spec, config)
    model = output.files["src/shelf/types/meeting_get_response.py"]

    # A property that the parts of a part name is merged from each of them, without a reference to the part's merged schema, which is at no place of the document.
    diagnostics = [*output.diagnostics, *output_ts.diagnostics]

    assert not [diagnostic for diagnostic in diagnostics if diagnostic.level == "error"]
    assert (
        "class Data(BaseModel):\n    id: Optional[str] = None\n\n    size: Optional[int] = None\n\n    title: Optional[str] = None\n"
        in model
    )


def test_both_targets_merge_the_properties_beside_unions_inside_a_union_into_each_variant() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    A: {type: object, required: [type], properties: {type: {type: string, const: a}}}
    B: {type: object, required: [type], properties: {type: {type: string, const: b}}}
    C: {type: object, required: [type], properties: {type: {type: string, const: c}}}
    Plain: {oneOf: [{$ref: '#/components/schemas/A'}, {$ref: '#/components/schemas/B'}]}
    Rich: {oneOf: [{$ref: '#/components/schemas/C'}]}
    Record:
      allOf:
        - anyOf: [{$ref: '#/components/schemas/Plain'}, {$ref: '#/components/schemas/Rich'}]
        - {type: object, required: [id], properties: {id: {type: string}}}
paths:
  /records: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Record'}}}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {records: {methods: {get: get /records}}}\n"
    model = python._generate(spec, config).files["src/shelf/types/record_get_response.py"]
    resource = typescript._generate(spec, config).files["src/resources/records.ts"]

    # A union among the variants of a union that an `allOf` merges, here of two variants and of one, contributes its own variants, each with the properties beside the union.
    assert 'class C(BaseModel):\n    id: str\n\n    type: Literal["c"]\n' in model
    assert "RecordGetResponse: TypeAlias = Union[A, B, C]\n" in model
    assert (
        "export type RecordGetResponse = RecordGetResponse.A | RecordGetResponse.B | RecordGetResponse.C;" in resource
    )
    assert "  export interface A {\n    id: string;\n\n    type: 'a';\n  }" in resource

    # A variant that is a model extends it with only the properties beside the union.
    config = config.replace(b"{methods:", b"{models: {a: '#/components/schemas/A'}, methods:")
    model = python._generate(spec, config).files["src/shelf/types/record_get_response.py"]
    resource = typescript._generate(spec, config).files["src/resources/records.ts"]

    assert "class A(A2):\n    id: str\n\n\nclass B(BaseModel):\n" in model
    assert "  export interface AModel extends A {\n    id: string;\n  }\n" in resource


# endregion


# region --- Test values of unions ---
def test_both_targets_test_with_values_that_match_exactly_one_variant_and_every_rule_of_the_body() -> None:
    spec = b"""openapi: 3.0.3
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Id: {type: string, example: xxxxxxxx-xxxx}
    Name: {type: string, example: my-database, pattern: '^[a-zA-Z0-9][a-zA-Z0-9_-]*$'}
    File: {type: object, required: [path, os], properties: {path: {type: string}, os: {type: string, enum: [linux, mac]}}}
    Loose: {type: object, properties: {thumbprint: {type: string}}}
    Input: {type: object, example: {os: linux, path: /bin/cat}, oneOf: [{$ref: '#/components/schemas/File'}, {$ref: '#/components/schemas/Loose'}]}
    Ip: {type: object, properties: {kind: {type: string, enum: [ip]}, name: {type: string, example: Devops}}, required: [name, ips]}
    Identity: {type: object, properties: {kind: {type: string, enum: [identity]}, name: {type: string, example: Devops}}, required: [kind, name]}
    Entry:
      allOf:
        - oneOf:
            - {type: object, required: [name, type], properties: {name: {type: string}, type: {type: string, enum: [custom]}}}
            - {type: object, required: [type], properties: {type: {type: string, enum: [predefined]}}}
        - {type: object, required: [enabled], properties: {enabled: {type: boolean}}}
  responses:
    Ok: {description: ok, content: {application/json: {schema: {type: object, properties: {ok: {type: boolean}}}}}}
paths:
  /dbs/{database_id}:
    get:
      parameters: [{name: database_id, in: path, required: true, schema: {oneOf: [{$ref: '#/components/schemas/Id'}, {$ref: '#/components/schemas/Name'}]}}]
      responses: {"200": {$ref: '#/components/responses/Ok'}}
  /inputs:
    post:
      requestBody: {required: true, content: {application/json: {schema: {type: object, required: [input], properties: {input: {$ref: '#/components/schemas/Input'}}}}}}
      responses: {"200": {$ref: '#/components/responses/Ok'}}
  /rules:
    patch:
      requestBody:
        required: true
        content:
          application/json:
            schema:
              type: object
              required: [action]
              properties:
                action: {type: string, enum: [bypass]}
                position: {type: object, oneOf: [{type: object, properties: {index: {type: integer}}}, {type: object, properties: {before: {type: string}}}]}
      responses: {"200": {$ref: '#/components/responses/Ok'}}
  /accounts:
    post:
      requestBody:
        required: true
        content:
          application/json:
            schema:
              type: object
              required: [name]
              properties: {name: {type: string}, standalone: {type: boolean, enum: [true]}, unit: {type: object, properties: {id: {type: string}}}}
              not: {type: object, required: [unit, standalone]}
      responses: {"200": {$ref: '#/components/responses/Ok'}}
  /objects/{key}:
    put:
      parameters:
        - {name: key, in: path, required: true, schema: {type: string}}
        - {name: Content-Length, in: header, schema: {type: integer}}
      requestBody: {required: true, content: {application/octet-stream: {schema: {type: string, format: binary}}}}
      responses: {"200": {$ref: '#/components/responses/Ok'}}
  /sized:
    put:
      parameters: [{name: Content-Length, in: header, required: true, schema: {type: integer}}]
      requestBody: {required: true, content: {application/octet-stream: {schema: {type: string, format: binary}}}}
      responses: {"200": {$ref: '#/components/responses/Ok'}}
  /old:
    get:
      responses: {"410": {description: gone, content: {application/json: {schema: {type: object, properties: {message: {type: string}}}}}}}
  /proxies:
    post:
      requestBody:
        required: true
        content:
          application/json:
            schema:
              properties: {kind: {type: string, default: ip, enum: [ip, identity]}}
              oneOf: [{$ref: '#/components/schemas/Ip'}, {$ref: '#/components/schemas/Identity'}]
      responses: {"200": {$ref: '#/components/responses/Ok'}}
  /entries/{entry_id}:
    put:
      parameters: [{name: entry_id, in: path, required: true, schema: {type: string}}]
      requestBody: {required: true, content: {application/json: {schema: {$ref: '#/components/schemas/Entry'}}}}
      responses: {"200": {$ref: '#/components/responses/Ok'}}
"""
    config = b"""organization: {name: shelf}
resources:
  things:
    methods:
      get_db: "get /dbs/{database_id}"
      create_input: post /inputs
      edit_rule: patch /rules
      create_account: post /accounts
      put_object: "put /objects/{key}"
      put_sized: put /sized
      get_old: get /old
      create_proxy: post /proxies
      update_entry: "put /entries/{entry_id}"
"""
    output = python._generate(spec, config)
    tests = output.files["tests/api_resources/test_things.py"]
    tests_ts = typescript._generate(spec, config).files["tests/api-resources/things.test.ts"]
    resource = output.files["src/shelf/resources/things.py"]
    unmade = [diagnostic.message for diagnostic in output.diagnostics if diagnostic.code == "Schema/NoValueMade"]

    # A path parameter whose every value matches both variants of its `oneOf` leaves the method without tests. An example that matches two variants is passed over for a value that matches one.
    assert unmade == [
        "The value made for database_id: it matches 2 of the variants of the `oneOf` at #/paths/~1dbs~1{database_id}/get/parameters/0/schema, not exactly one, so its schema may allow no value; the method has no tests."
    ]
    assert "def test_method_get_db" not in tests
    assert "getDB" not in tests_ts
    assert "getDb" not in tests_ts
    assert "create_input(\n            input={},\n        )" in tests
    assert "createInput({\n      input: {},\n    });" in tests_ts

    # The test of every argument leaves out an optional one that no value of fits, every optional one of a body that they break a rule of together, and `Content-Length`, which the HTTP client sets; one that requires it is not tested.
    assert "def test_method_edit_rule_with_all_params" not in tests
    assert "position" not in tests + tests_ts

    assert "def test_method_create_account_with_all_params" not in tests
    assert tests_ts.count("createAccount: required and optional params") == 1
    assert "unit=" not in tests
    assert "unit:" not in tests_ts

    assert "def test_method_put_object_with_all_params" not in tests
    assert (
        "test('putObject: required and optional params', async () => {\n    const response = await client.things.putObject('key', {\n      body: await toFile(Buffer.from('Example data'), 'README.md'),\n    });\n  });"
        in tests_ts
    )
    assert (
        '"A test cannot pass the length of the body as the required header Content-Length, which the HTTP client sets"'
        in tests
    )
    assert "test.skip('putSized: only required params'" in tests_ts

    # An operation that answers only with an error is not tested against the mock server, which answers with it.
    assert '"The mock server answers with an error the operation defines, as it defines no success response"' in tests
    assert "test.skip('getOld'" in tests_ts

    # JSON Schema requires a property that a variant names in `required` without defining it, so the overload of that variant has no tests, and the TypeScript tests take the variant that does not. The union's own property meets the variant's.
    assert "def test_method_create_proxy_overload_1" not in tests
    assert (
        'def test_method_create_proxy_overload_2(self, client: Shelf) -> None:\n        thing = client.things.create_proxy(\n            kind="identity",\n            name="Devops",\n        )'
        in tests
    )
    assert "createProxy({\n      kind: 'identity',\n      name: 'Devops',\n    });" in tests_ts

    # A body whose `allOf` merges into a union is that union, of each variant with the other parts, so each overload takes the properties of both.
    update_entry_params = output.files["src/shelf/types/thing_update_entry_params.py"]

    assert '    @required_args(["enabled", "name", "type"], ["enabled", "type"])\n' in resource
    assert "ThingUpdateEntryParams: TypeAlias = Union[Variant0, Variant1]\n" in update_entry_params
    assert (
        'update_entry(\n            entry_id="entry_id",\n            enabled=True,\n            type="predefined",\n        )'
        in tests
    )


def test_python_skips_a_test_only_where_the_sdk_rejects_the_mock_servers_answer() -> None:
    spec = b"""openapi: 3.0.3
info: {title: Shelf, version: 1.0.0}
paths:
  /flags/{flag_id}:
    get:
      parameters: [{name: flag_id, in: path, required: true, schema: {type: string}}]
      responses: {"200": {description: ok, content: {application/json: {schema: {type: object, properties: {on: {type: array, items: {type: boolean, nullable: true, example: "false"}}, code: {type: string, pattern: '^[a-z]+$', example: ABC}, when: {type: string, format: date-time, example: "2021-03-09 00:58:59Z"}}}}}}}
  /counts/{count_id}:
    get:
      parameters: [{name: count_id, in: path, required: true, schema: {type: string}}]
      responses: {"200": {description: ok, content: {application/json: {schema: {type: object, properties: {total: {type: integer, example: abc}}}}}}}
  /states/{state_id}:
    get:
      parameters: [{name: state_id, in: path, required: true, schema: {type: string}}]
      responses: {"200": {description: ok, content: {application/json: {schema: {type: object, properties: {on: {type: boolean, nullable: true, example: "false"}}}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {get_flag: 'get /flags/{flag_id}', get_count: 'get /counts/{count_id}', get_state: 'get /states/{state_id}'}}}\n"
    tests = python._generate(spec, config).files["tests/api_resources/test_things.py"]
    skip = '    @pytest.mark.skip(reason="The mock server may answer with a body that the response\'s schema does not allow")\n    @parametrize\n'

    # Pydantic parses `"false"` as a Boolean inside a `Union`, such as the `Optional` of an item that may be null, parses a date and a time from its text, and checks no `pattern`. The client that does not validate responses keeps `"false"` in a field, which Pydantic 1 types without its `Optional`, and keeps the integer `abc`.
    assert f"{skip}    def test_method_get_count(" in tests
    assert f"{skip}    def test_method_get_state(" in tests
    assert f"{skip}    def test_method_get_flag(" not in tests

    # A test of an empty path parameter raises before any request, so the mock server's answer does not skip it.
    assert "    def test_path_params_get_count(" in tests
    assert f"{skip}    def test_path_params_get_count(" not in tests


def test_python_parses_a_response_value_as_its_models_do() -> None:
    # Pydantic 1.10 and 2.12 outside strict mode, and the SDK's own parser where it does not validate, measured: what all of them parse as a `datetime`, and as a `date`.
    times = {
        "2021-03-09T00:58:59.045655": True,
        "2021-03-09 00:58:59": True,
        "2021-03-09T00:58": True,
        "2021-03-09T00:58:59+0100": True,
        "2021-03-09T00:58:59.111111111111Z": True,
        "1700000000.5": True,
        "2021-03-09t00:58:59z": False,
        "2021-03-09T00:58:59,5": False,
        "2021-03-09T00:58:59.1111111111111Z": False,
        "2021-03-09": False,
        "2021-3-09T00:58:59": False,
        "1e5": False,
        "2021-03-09T00": False,
        "2021-03-09T00:58:59+01": False,
        "2021-03-09T24:00:00": False,
        "2021-03-09T23:59:60": False,
        "2021-02-30": False,
        "0000-01-01": False,
        " 2021-03-09T00:58:59": False,
        "2021-03-09T00:58:59.Z": False,
        "2021-03-09T00:58:59+24:00": False,
    }
    dates = {"2021-03-09": True, "2021-03-09T00:58": False, "20210309": False}
    cases = [("{type: string, format: date-time}", text, not parsed) for text, parsed in times.items()]
    cases += [("{type: string, format: date}", text, not parsed) for text, parsed in dates.items()]
    cases += [
        # A model checks no `format` of a plain string, needs each required property, and allows `null` for one that is not required.
        ("{type: object, properties: {id: {type: string, format: uuid}}}", {"id": "e8133a15"}, False),
        ("{type: object, required: [id], properties: {id: {type: string}}}", {}, True),
        (
            "{type: object, required: [id], properties: {id: {type: string}, at: {type: string}}}",
            {"id": "a", "at": None},
            False,
        ),
        ("{type: object, required: [id], properties: {id: {type: string}}}", {"id": None}, True),
        ("{type: object, properties: {id: {type: string}}}", ["a"], True),
        # An array and a map are checked by their items and values, and a union refuses only what each variant refuses.
        ("{type: array, items: {type: integer, nullable: true}}", ["12", 3], False),
        ("{type: array, items: {type: integer, nullable: true}}", ["a"], True),
        ("{type: object, additionalProperties: {type: boolean, nullable: true}}", {"a": "yes"}, False),
        # Where the SDK does not validate a response, it converts a value only inside a `Union`, and Pydantic 1 types a field without its `Optional`. It converts an integer to a number, and a date and a time, anywhere.
        ("{type: array, items: {type: integer}}", ["12"], True),
        ("{type: object, additionalProperties: {type: boolean}}", {"a": "yes"}, True),
        ("{type: object, properties: {on: {type: boolean, nullable: true}}}", {"on": "yes"}, True),
        ("{type: object, properties: {on: {anyOf: [{type: boolean}, {type: integer}]}}}", {"on": "yes"}, False),
        ("{type: object, properties: {n: {type: number}, i: {type: integer}}}", {"n": 3, "i": True}, False),
        ("{type: object, properties: {i: {type: integer}}}", {"i": 3.5}, True),
        ("{type: object, properties: {at: {type: string, format: date-time}}}", {"at": 1577836800}, False),
        # Both Pydantic 1 and 2 accept only these, measured: no whitespace around a Boolean, no fraction in the text of an integer, and no digit outside ASCII.
        ("{type: array, items: {type: boolean, nullable: true}}", [" true"], True),
        ("{type: array, items: {type: boolean, nullable: true}}", ["TRUE", 1.0, 0], False),
        ("{type: array, items: {type: integer, nullable: true}}", ["3.0"], True),
        ("{type: array, items: {type: integer, nullable: true}}", [" 3 ", "-3", 3.0], False),
        ("{type: array, items: {type: integer, nullable: true}}", ["١٢"], True),
        ("{type: array, items: {type: number, nullable: true}}", ["١٢"], True),
        # A union of JSON types is a `Union` of their scalar types, and of `object` for any other. Items after `prefixItems` are of a `Union` where their types differ or one may be null, and a tuple of more than one length is a `Union` of tuples.
        ("{type: [boolean, integer]}", "yes", False),
        ("{type: [boolean, integer]}", "x", True),
        ("{type: [string, array]}", 5, False),
        ("{type: array, prefixItems: [{type: integer}], items: {type: integer}}", ["3"], True),
        ("{type: array, prefixItems: [{type: integer}], items: {type: string}}", ["3"], False),
        ("{type: array, prefixItems: [{type: integer}], items: {type: integer, nullable: true}}", ["3"], False),
        ("{type: array, prefixItems: [{allOf: [{type: integer}]}], items: {type: integer}}", ["3"], True),
        ("{type: array, prefixItems: [{type: integer}, {type: integer}], items: false, minItems: 1}", ["3"], False),
        ("{type: array, prefixItems: [{type: integer}, {type: integer}], items: false, minItems: 2}", ["3", 4], True),
        # A number of seconds, or of milliseconds above 2e10, is a time from the year 1 to the year 9999, and a date at midnight.
        ("{type: string, format: date-time}", 253402300799999, False),
        ("{type: string, format: date-time}", 253402300800000, True),
        ("{type: string, format: date-time}", -62135596801000, True),
        ("{type: string, format: date}", 1577836800000, False),
        ("{type: string, format: date}", 1577836800001, True),
        ("{type: string, format: date}", "86400", False),
        ("{type: string, format: date}", -1, True),
        ("{anyOf: [{type: integer}, {type: string, format: date}]}", "2021-03-09", False),
        ("{anyOf: [{type: integer}, {type: string, format: date}]}", "soon", True),
        # A schema its `any` extension marks is typed `object`, which takes any value, also inside an object.
        ("{type: object, x-pristine-sdk-any: true}", "example", False),
        (
            "{type: object, required: [json], properties: {json: {type: object, x-pristine-sdk-any: true}}}",
            {"json": "example"},
            False,
        ),
        ("{type: object, properties: {json: {type: object}}}", {"json": "example"}, True),
        # An `allOf` whose parts do not merge into one object is checked as its first part, which the SDK types it by.
        (
            "{allOf: [{type: array, items: {type: object, properties: {json: {type: object, x-pristine-sdk-any: true}}}}, {description: d}]}",
            [{"json": "example"}],
            False,
        ),
        ("{allOf: [{type: string, format: date-time}, {type: string, readOnly: true}]}", "string", True),
        ("{allOf: [{type: string, format: date-time}, {type: string, readOnly: true}]}", "2021-03-09T00:58Z", False),
    ]

    for schema, value, rejected in cases:
        api = _Api(_spec_with("a: {}", schemas=f"{{S: {schema}}}"), _BOOKS_CONFIG, language="python")
        node = api.spec.node(_at(api.spec.document, "components", "schemas", "S"), "#/components/schemas/S")

        assert _python_rejects(api.spec, node, value) is rejected, (schema, value)


def test_python_skips_a_test_by_the_value_the_mock_server_takes_from_a_schema() -> None:
    spec = b"""openapi: 3.0.3
info: {title: Shelf, version: 1.0.0}
paths:
  /durations:
    get:
      responses: {"200": {description: ok, content: {application/json: {schema: {type: object, properties: {d: {type: string, example: 300s, default: 1m, enum: [1m, 5m]}}}}}}}
  /listed:
    get:
      responses: {"200": {description: ok, content: {application/json: {schema: {type: object, properties: {e: {type: string, example: ex, enum: [e1]}}}}}}}
  /defaults:
    get:
      responses: {"200": {description: ok, content: {application/json: {schema: {type: object, properties: {n: {type: integer, example: 5, default: abc}}}}}}}
  /unions:
    get:
      responses: {"200": {description: ok, content: {application/json: {schema: {type: object, properties: {u: {oneOf: [{type: string}, {type: integer}], example: [1, 2]}}}}}}}
  /parts:
    get:
      responses: {"200": {description: ok, content: {application/json: {schema: {type: object, properties: {p: {allOf: [{type: string}], example: 5}}}}}}}
  /nulls:
    get:
      responses: {"200": {description: ok, content: {application/json: {schema: {type: object, required: [c], properties: {c: {nullable: true, anyOf: [{type: object, required: [id], properties: {id: {type: string}}, default: null}, {type: string}]}}}}}}}
  /nonnull:
    get:
      responses: {"200": {description: ok, content: {application/json: {schema: {type: object, required: [c], properties: {c: {anyOf: [{type: object, required: [id], properties: {id: {type: string}}, default: null}, {type: string}]}}}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {durations: get /durations, listed: get /listed, defaults: get /defaults, unions: get /unions, parts: get /parts, nulls: get /nulls, nonnull: get /nonnull}}}\n"
    tests = python._generate(spec, config).files["tests/api_resources/test_things.py"]
    skip = '    @pytest.mark.skip(reason="The mock server may answer with a body that the response\'s schema does not allow")\n    @parametrize\n'

    # The mock server takes a schema's default, then its first enum value, then its example, so it answers `d: "1m"`, `e: "e1"`, and `n: "abc"`, which the SDK refuses.
    assert f"{skip}    def test_method_defaults(" in tests

    # The SDK checks the `null` that a union's first variant makes against the whole union, which allows it at `/nulls` and not at `/nonnull`.
    assert f"{skip}    def test_method_nonnull(" in tests

    # It makes a union's value from its first variant, and an `allOf`'s from its parts, whatever their example, so it answers `u` and `p` with `"string"`.
    for name in ("durations", "listed", "unions", "parts", "nulls"):
        assert f"    def test_method_{name}(" in tests
        assert f"{skip}    def test_method_{name}(" not in tests


def test_python_skips_a_test_where_a_later_part_replaces_a_value_an_earlier_part_allows() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /parts:
    get:
      responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Out'}}}}}
  /items:
    get:
      responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {rules: {type: array, items: {$ref: '#/components/schemas/Out'}}}}}}}}
  /own:
    get:
      responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {a: {type: string, enum: [x]}}, allOf: [{properties: {a: {type: string}}}]}}}}}
  /rev:
    get:
      responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {a: {type: string}}, allOf: [{properties: {a: {type: string, enum: [x]}}}]}}}}}
components:
  schemas:
    Base: {type: object, properties: {kind: {type: string, pattern: '^[a-z]+$'}}}
    Variants: {oneOf: [{allOf: [{$ref: '#/components/schemas/Base'}, {properties: {kind: {type: string, enum: [block]}}}]}, {allOf: [{$ref: '#/components/schemas/Base'}, {properties: {kind: {type: string, enum: [log]}}}]}]}
    Out: {allOf: [{$ref: '#/components/schemas/Variants'}, {type: object, properties: {kind: {type: string}}, required: [kind]}]}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {parts: get /parts, items: get /items, own: get /own, rev: get /rev}}}\n"
    tests = python._generate(spec, config).files["tests/api_resources/test_things.py"]
    skip = '    @pytest.mark.skip(reason="The mock server may answer with a body that the response\'s schema does not allow")\n    @parametrize\n'

    # The mock server makes an object's own properties, then those of each part in turn, and a later value replaces an earlier one. It answers `/parts` and `/items` with `kind: "string"`, which the SDK refuses, as it types `kind` by the first variant's `block`.
    assert f"{skip}    def test_method_parts(" in tests
    assert f"{skip}    def test_method_items(" in tests

    # It answers `/own` with `a: "string"`, which the SDK refuses, as it types `a` by the object's own `x`. It answers `/rev` with `a: "x"`, which the SDK's `str` allows.
    assert f"{skip}    def test_method_own(" in tests
    assert "    def test_method_rev(" in tests
    assert f"{skip}    def test_method_rev(" not in tests


def test_python_skips_a_test_by_the_whole_body_the_mock_server_makes() -> None:
    spec = b"""openapi: 3.0.3
info: {title: Shelf, version: 1.0.0}
paths:
  /either:
    get:
      responses: {"200": {description: ok, content: {application/json: {schema: {type: object, properties: {result: {type: array, items: {oneOf: [{$ref: '#/components/schemas/Full'}, {$ref: '#/components/schemas/Basic'}]}}}}}}}}
  /full:
    get:
      responses: {"200": {description: ok, content: {application/json: {schema: {type: object, properties: {result: {type: array, items: {$ref: '#/components/schemas/Full'}}}}}}}}
  /optional:
    get:
      responses: {"200": {description: ok, content: {application/json: {schema: {type: object, properties: {p: {type: string, default: null}}}}}}}
  /required:
    get:
      responses: {"200": {description: ok, content: {application/json: {schema: {type: object, required: [p], properties: {p: {type: string, default: null}}}}}}}
  /extension:
    get:
      responses: {"200": {description: ok, content: {application/json: {schema: {type: object, properties: {n: {type: integer, x-example: abc}}}}}}}
  /nullable:
    get:
      responses: {"200": {description: ok, content: {application/json: {schema: {type: object, required: [s], properties: {s: {type: string, nullable: true, enum: []}}}}}}}
  /based:
    get:
      responses: {"200": {description: ok, content: {application/json: {schema: {allOf: [{$ref: '#/components/schemas/Base'}, {type: object, properties: {id: {type: string}}}]}}}}}
  /map:
    get:
      responses: {"200": {description: ok, content: {application/json: {schema: {type: object, properties: {m: {type: object, additionalProperties: {}}}}}}}}
  /strings:
    get:
      responses: {"200": {description: ok, content: {application/json: {schema: {type: object, properties: {m: {type: object, additionalProperties: {type: string, default: null}}}}}}}}
components:
  schemas:
    Full: {type: object, required: [last_updated], properties: {last_updated: {allOf: [{type: string, format: date-time}, {type: string, description: When}]}}}
    Basic: {type: object, properties: {last_updated: {type: string}}}
    Base: {required: [a], properties: {a: {type: string}}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {either: get /either, full: get /full, optional: get /optional, required: get /required, extension: get /extension, nullable: get /nullable, based: get /based, map: get /map, strings: get /strings}}}\n"
    tests = python._generate(spec, config).files["tests/api_resources/test_things.py"]
    skip = '    @pytest.mark.skip(reason="The mock server may answer with a body that the response\'s schema does not allow")\n    @parametrize\n'

    # The mock server answers `last_updated: "string"`, from the last part, which the first variant refuses as it is not a date and time. The SDK parses the item of `/either` as the second variant, which allows it, and has no other variant for `/full`.
    assert f"{skip}    def test_method_full(" in tests

    # A property the body need not have is null where its default is null, which the SDK allows, but not where the body requires it.
    assert f"{skip}    def test_method_required(" in tests

    # The mock server takes `x-example` as an example, so it answers `n: "abc"`, which the SDK refuses.
    assert f"{skip}    def test_method_extension(" in tests

    # A part of an `allOf` without a type takes the null type of the schema made before it, so `Base` makes nothing, and the mock server answers `/based` without the `a` the SDK requires.
    assert f"{skip}    def test_method_based(" in tests

    # The extra properties of `/map` and `/strings` are null, which the SDK's `object` allows and its `str` does not.
    assert f"{skip}    def test_method_strings(" in tests

    # It adds null to the enum of a nullable schema, so it answers `s: null`, which the SDK allows.
    for name in ("either", "optional", "nullable", "map"):
        assert f"    def test_method_{name}(" in tests
        assert f"{skip}    def test_method_{name}(" not in tests


def test_python_skips_no_test_whose_body_the_sdk_models_take() -> None:
    spec = b"""openapi: 3.0.3
info: {title: Shelf, version: 1.0.0}
paths:
  /arr:
    get:
      responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Arr'}}}}}
  /req:
    get:
      responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {number: {type: number}}, required: [account_id]}}}}}
  /nul:
    get:
      responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Nul'}}}}}
  /flt:
    get:
      responses: {'200': {description: ok, content: {application/json: {schema: {type: object, required: [v], properties: {v: {type: number, enum: [1.5], default: 2.5}}}}}}}
  /obj:
    get:
      responses: {'200': {description: ok, content: {application/json: {schema: {type: object, required: [v], properties: {v: {type: object, enum: [{a: 1}], default: {b: 2}}}}}}}}
  /bad:
    get:
      responses: {'200': {description: ok, content: {application/json: {schema: {type: object, required: [v], properties: {v: {type: string, enum: [x, y], default: z}}}}}}}
components:
  schemas:
    Msg: {type: object, required: [message], properties: {code: {type: integer, example: 7}, message: {type: string, example: bad}}}
    Base: {type: object, required: [errors], properties: {errors: {type: array, items: {$ref: '#/components/schemas/Msg'}}}}
    Arr: {allOf: [{$ref: '#/components/schemas/Base'}, {type: object, properties: {errors: {type: array, items: {$ref: '#/components/schemas/Msg'}, enum: [[]]}}}]}
    Common: {type: object, required: [result], properties: {result: {anyOf: [{type: object}, {type: string}]}}}
    Nul: {allOf: [{$ref: '#/components/schemas/Common'}, {type: object, properties: {result: {type: object, enum: [null], nullable: true}}}]}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {arr: get /arr, req: get /req, nul: get /nul, flt: get /flt, obj: get /obj, bad: get /bad}}}\n"
    tests = python._generate(spec, config).files["tests/api_resources/test_things.py"]
    skip = '    @pytest.mark.skip(reason="The mock server may answer with a body that the response\'s schema does not allow")\n    @parametrize\n'

    # The mock server answers `/bad` with `v: "z"`, its default, which the SDK's `Literal["x", "y"]` refuses.
    assert f"{skip}    def test_method_bad(" in tests

    # It answers `/arr` with an error that the enum of `[]` does not allow, `/req` without `account_id`, `/nul` with `result: null`, and `/flt` and `/obj` with their defaults. The SDK types an enum of an array, an object, or a number with a fraction as `List[object]`, `object`, and `float`, has a field for each property only, and types `result` by the part that allows null, so it takes each of them.
    for name in ("arr", "req", "nul", "flt", "obj"):
        assert f"    def test_method_{name}(" in tests
        assert f"{skip}    def test_method_{name}(" not in tests


def test_both_targets_test_a_body_with_the_properties_each_union_of_its_parts_requires() -> None:
    spec = b"""openapi: 3.0.3
info: {title: Shelf, version: 1.0.0}
paths:
  /send:
    post:
      requestBody:
        required: true
        content:
          application/json:
            schema:
              type: object
              additionalProperties: false
              required: [from, subject]
              EXAMPLE
              properties:
                from: {type: string, example: a@example.com}
                subject: {type: string}
                to: {type: string}
                cc: {type: string}
                text: {type: string}
                html: {type: string}
              allOf:
                - anyOf: [{type: object, required: [to]}, {type: object, required: [cc]}]
                - anyOf: [{type: object, required: [text]}, {type: object, required: [html]}]
      responses: {"204": {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {mail: {methods: {send: post /send}}}\n"

    # With and without an example of the body, the test of the required arguments passes those the first variant of each union requires.
    for example in (b"", b'example: {from: a@example.com, subject: subject, to: to, html: "<p>x</p>", text: text}'):
        with_example = spec.replace(b"EXAMPLE", example)
        tests = python._generate(with_example, config).files["tests/api_resources/test_mail.py"]
        tests_ts = typescript._generate(with_example, config).files["tests/api-resources/mail.test.ts"]

        assert (
            'mail = client.mail.send(\n            from_="a@example.com",\n            subject="subject",\n            text="text",\n            to="to",\n        )'
            in tests
        )
        assert (
            "client.mail.send({\n      from: 'a@example.com',\n      subject: 'subject',\n      text: 'text',\n      to: 'to',\n    });"
            in tests_ts
        )


# endregion


# region --- Merged unions ---
def test_both_targets_type_a_union_that_several_parts_of_an_all_of_reach_once() -> None:
    spec = b"""openapi: 3.0.3
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Base: {type: object, properties: {result: {$ref: '#/components/schemas/App'}}}
    App: {anyOf: [{$ref: '#/components/schemas/Web'}, {$ref: '#/components/schemas/Ssh'}, {$ref: '#/components/schemas/Rdp'}]}
    Web: {type: object, title: Web, required: [domain], properties: {domain: {type: string}}}
    Ssh: {type: object, title: Ssh, required: [port], properties: {port: {type: integer}}}
    Rdp: {type: object, title: Rdp, required: [host], properties: {host: {type: string}}}
paths:
  /apps:
    get:
      responses:
        "200": {description: ok, content: {application/json: {schema: {allOf: [{$ref: '#/components/schemas/Base'}, {type: object, properties: {result: {$ref: '#/components/schemas/App'}}}]}}}}
    post:
      requestBody: {required: true, content: {application/json: {schema: {allOf: [{$ref: '#/components/schemas/App'}, {$ref: '#/components/schemas/App'}]}}}}
      responses: {"204": {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {list: get /apps, create: post /apps}}}\n"
    files = python._generate(spec, config).files
    resource_ts = typescript._generate(spec, config).files["src/resources/things.ts"]

    # A property that two parts define with the same union, and a union that two parts are, have its variants once each rather than every pair of them.
    assert (
        "Result: TypeAlias = Union[ResultWeb, ResultSSH, ResultRdp]\n"
        in files["src/shelf/types/thing_list_response.py"]
    )
    assert "    result: Optional[Result] = None\n" in files["src/shelf/types/thing_list_response.py"]
    assert "ThingCreateParams: TypeAlias = Union[Web, SSH, Rdp]\n" in files["src/shelf/types/thing_create_params.py"]
    assert '    @required_args(["domain"], ["port"], ["host"])\n' in files["src/shelf/resources/things.py"]
    assert "  result?: ThingListResponse.Web | ThingListResponse.SSH | ThingListResponse.Rdp;\n" in resource_ts
    assert (
        "export type ThingCreateParams = ThingCreateParams.Web | ThingCreateParams.SSH | ThingCreateParams.Rdp;\n"
        in resource_ts
    )


def test_both_targets_type_a_property_that_an_object_and_an_all_of_of_unions_define_as_the_object() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Envelope:
      type: object
      allOf:
        - {type: object, properties: {result: {anyOf: [{type: object}, {type: array, items: {type: object}}, {type: string}]}}}
        - {type: object, properties: {result: {anyOf: [{type: [object, 'null']}, {type: [string, 'null']}]}}}
    Single: {allOf: [{$ref: '#/components/schemas/Envelope'}, {properties: {result: {type: object, properties: {zipcode: {type: string}}}}}]}
    Any: {type: object, properties: {result: {oneOf: [{type: [object, 'null']}, {type: array, items: {type: object}}, {type: string}, {type: number}]}}}
    Ruleset: {type: object, title: Ruleset, properties: {name: {type: string}}}
    DryRun: {allOf: [{$ref: '#/components/schemas/Any'}, {type: object, properties: {result: {oneOf: [{allOf: [{$ref: '#/components/schemas/Ruleset'}]}, {type: 'null'}]}}}]}
    Rule: {type: object, properties: {id: {type: string}}}
    RuleSingle: {allOf: [{type: object, properties: {result: {$ref: '#/components/schemas/Rule'}}}, {$ref: '#/components/schemas/Envelope'}]}
    Ramp: {type: object, required: [id], properties: {id: {type: string}, gre: {type: string}, ipsec: {type: string}}, oneOf: [{type: object, required: [gre]}, {type: object, required: [ipsec]}]}
    RampSingle: {allOf: [{$ref: '#/components/schemas/Envelope'}, {type: object, properties: {result: {$ref: '#/components/schemas/Ramp'}}}]}
    Named: {type: object, properties: {region: {type: string}}}
    Tunnel: {allOf: [{$ref: '#/components/schemas/Named'}], patternProperties: {'^x_': {type: integer}}, oneOf: [{type: object, properties: {gre: {type: string}}}]}
    TunnelSingle: {allOf: [{$ref: '#/components/schemas/Envelope'}, {type: object, properties: {result: {$ref: '#/components/schemas/Tunnel'}}}]}
paths:
  /ramp:
    get:
      responses: {"200": {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/RampSingle'}}}}}
  /tunnel:
    get:
      responses: {"200": {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/TunnelSingle'}}}}}
  /rule:
    get:
      responses: {"200": {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/RuleSingle'}}}}}
  /profile:
    get:
      responses: {"200": {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Single'}}}}}
  /dry:
    delete:
      responses: {"200": {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/DryRun'}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {get: get /profile, dry: delete /dry, rule: get /rule, ramp: get /ramp, tunnel: get /tunnel}}}\n"
    files = python._generate(spec, config).files
    response = files["src/shelf/types/thing_get_response.py"]
    resource_ts = typescript._generate(spec, config).files["src/resources/things.ts"]

    # The envelope's two unions merge as an `allOf` that is not an object, and only the object of the last part allows a value of every part.
    assert "    result: Optional[Result] = None\n" in response
    assert "    zipcode: Optional[str] = None\n" in response
    assert "  result?: ThingGetResponse.Result;\n" in resource_ts

    # Of a union that another part allows only objects or `null` beside, the variants of other types match no value, so the object variant alone is merged.
    assert "    name: Optional[str] = None\n" in files["src/shelf/types/thing_dry_response.py"]
    assert "  result?: ThingDryResponse.Result | null;\n" in resource_ts

    # Where the object part comes first and the envelope's unions after it, inside the envelope's own `allOf`, all three still meet as one merge.
    assert "    id: Optional[str] = None\n" in files["src/shelf/types/thing_rule_response.py"]
    assert "  result?: ThingRuleResponse.Result;\n" in resource_ts

    # Each variant of a union merged with the envelope keeps the properties, patterns, and `allOf` beside the union, as it does in the union alone.
    ramp = files["src/shelf/types/thing_ramp_response.py"]

    assert "Result: TypeAlias = Union[ResultUnionMember0, ResultUnionMember1]\n" in ramp
    assert (
        "class ResultUnionMember0(BaseModel):\n    id: str\n\n    gre: str\n\n    ipsec: Optional[str] = None\n" in ramp
    )
    assert (
        "  export interface UnionMember1 {\n    id: string;\n\n    ipsec: string;\n\n    gre?: string;\n  }\n"
        in resource_ts
    )
    assert "    region: Optional[str] = None\n" in files["src/shelf/types/thing_tunnel_response.py"]
    assert "    gre?: string;\n\n    region?: string;\n\n    [k: string]: unknown;\n" in resource_ts

    # From the 2026-02-23 edition, a variant with no other name is a `UnionVariant`.
    edition = python._generate(spec, b"edition: 2026-02-23\n" + config).files["src/shelf/types/thing_ramp_response.py"]

    assert "Result: TypeAlias = Union[ResultUnionVariant0, ResultUnionVariant1]\n" in edition


def test_both_targets_leave_out_a_variant_no_value_matches_and_name_an_interface_inside_itself() -> None:
    spec = b"""openapi: 3.0.3
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Leaf: {type: object, required: [key], properties: {key: {type: string}, kind: {type: string, enum: [filter]}}}
    Node:
      type: object
      anyOf:
        - {type: object, required: [kind, filters], properties: {kind: {type: string, enum: [group]}, filters: {type: array, items: {$ref: '#/components/schemas/Node'}}}}
        - {$ref: '#/components/schemas/Leaf'}
paths:
  /keys:
    post:
      requestBody:
        content:
          application/json:
            schema:
              type: object
              properties:
                filters:
                  type: array
                  items:
                    allOf:
                      - $ref: '#/components/schemas/Node'
                      - anyOf:
                          - {type: object, required: [kind, filters], properties: {kind: {type: string, enum: [group]}, filters: {type: array, items: {$ref: '#/components/schemas/Node'}}}}
                          - {$ref: '#/components/schemas/Leaf'}
      responses: {'200': {description: ok}}
"""
    config = b"organization: {name: shelf}\nresources: {keys: {methods: {list: post /keys}}}\n"
    params = python._generate(spec, config).files["src/shelf/types/key_list_params.py"]
    resource = typescript._generate(spec, config).files["src/resources/keys.ts"]

    # A group and a leaf need `kind` to be both `group` and `filter`, so of the four ways the two unions meet, only a group with a group and a leaf with a leaf are variants.
    assert "    filters: Iterable[Filter]\n" in params
    assert "Filter: TypeAlias = Union[FilterUnionMember0, FilterLeaf]\n" in params
    assert (
        'class FilterLeaf(TypedDict, total=False):\n    key: Required[str]\n\n    kind: Literal["filter"]\n' in params
    )
    assert "  export interface Leaf {\n    key: string;\n\n    kind?: 'filter';\n  }\n" in resource

    # An interface inside one of its own name is named apart from it, and refers to itself by its own name, which the namespace it is in declares.
    assert "    export interface UnionMember0Model {\n" in resource
    assert "      filters: Array<UnionMember0Model | UnionMember0Model.Leaf>;\n" in resource


def test_both_targets_resolve_the_variants_of_unions_inside_a_union_where_they_are() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    S:
      $id: https://shelf.test/schemas/s
      $defs:
        one: {oneOf: [{$ref: '#/$defs/two'}, {properties: {b: true}, required: [b]}]}
        two: {oneOf: [{properties: {c: true}, required: [c]}, {properties: {d: true}, required: [d]}]}
      oneOf: [{$ref: '#/$defs/one'}, {properties: {a: true}, required: [a]}]
      unevaluatedProperties: false
paths:
  /s:
    get:
      responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/S'}, example: {c: 1}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {get: get /s}}}\n"

    # The variants of a union that a variant refers to are at their places in the document, not under the union that applies its `unevaluatedProperties` to them.
    for target in (python, typescript):
        diagnostics = target._generate(spec, config).diagnostics

        assert not [diagnostic for diagnostic in diagnostics if diagnostic.code == "OAS/ReferenceNotFound"]


def test_both_targets_apply_the_properties_beside_a_union_to_the_variants_of_a_union_inside_it() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    ARecord: {type: object, required: [type], properties: {type: {type: string, enum: [A]}, content: {type: string}}}
    MxRecord: {type: object, required: [type], properties: {type: {type: string, enum: [MX]}, priority: {type: integer}}}
    TxtRecord: {type: object, required: [type], properties: {type: {type: string, enum: [TXT]}, data: {type: string}}}
    Without: {type: object, oneOf: [{$ref: '#/components/schemas/ARecord'}, {$ref: '#/components/schemas/MxRecord'}]}
    With: {type: object, oneOf: [{$ref: '#/components/schemas/TxtRecord'}]}
    Mixed: {oneOf: [{$ref: '#/components/schemas/ARecord'}, {type: string}]}
    Record: {type: object, anyOf: [{$ref: '#/components/schemas/Without'}, {$ref: '#/components/schemas/With'}]}
    Patch: {type: object, required: [id], properties: {id: {type: string}}, allOf: [{$ref: '#/components/schemas/Record'}]}
    Loose: {properties: {id: {type: string}}, anyOf: [{$ref: '#/components/schemas/Mixed'}]}
paths:
  /batch:
    post:
      requestBody: {required: true, content: {application/json: {schema: {type: object, properties: {patches: {type: array, items: {$ref: '#/components/schemas/Patch'}}, loose: {$ref: '#/components/schemas/Loose'}}}}}}
      responses: {'200': {description: ok}}
"""
    config = b"organization: {name: shelf}\nresources: {records: {methods: {batch: post /batch}}}\n"
    output = python._generate(spec, config)
    output_ts = typescript._generate(spec, config)
    params = output.files["src/shelf/types/record_batch_params.py"]
    resource = output_ts.files["src/resources/records.ts"]

    # JSON Schema applies the properties beside a union to its value whichever variant it is, also where the variant is itself a union of objects, whose own variants take its place, and each variant keeps the name of its schema.
    diagnostics = [*output.diagnostics, *output_ts.diagnostics]

    assert not [diagnostic for diagnostic in diagnostics if diagnostic.level == "error"]
    assert "patches: Iterable[Patch]" in params
    assert "Patch: TypeAlias = Union[PatchARecord, PatchMxRecord, PatchTxtRecord]\n" in params
    assert (
        'class PatchMxRecord(TypedDict, total=False):\n    id: Required[str]\n\n    type: Required[Literal["MX"]]\n\n    priority: int\n'
        in params
    )
    assert (
        "patches?: Array<RecordBatchParams.ARecord2 | RecordBatchParams.MxRecord | RecordBatchParams.TxtRecord>;"
        in resource
    )
    assert (
        "  export interface TxtRecord {\n    id: string;\n\n    type: 'TXT';\n\n    data?: string;\n  }\n" in resource
    )

    # A variant of another type, such as a string, takes none, while an object variant beside it does.
    assert "    loose: Loose\n" in params
    assert "Loose: TypeAlias = Union[LooseARecord, str]\n" in params
    assert (
        'class LooseARecord(TypedDict, total=False):\n    id: str\n\n    type: Required[Literal["A"]]\n\n    content: str\n'
        in params
    )
    assert "  loose?: RecordBatchParams.ARecord | string;\n" in resource

    # The tests send a patch as a variant the SDKs type, with the property that each variant requires.
    python_tests = output.files["tests/api_resources/test_records.py"]
    typescript_tests = output_ts.files["tests/api-resources/records.test.ts"]

    assert (
        '            patches=[\n                {\n                    "id": "id",\n                    "type": "A",\n'
        in python_tests
    )
    assert (
        "          patches: [\n            {\n              id: 'id',\n              type: 'A',\n" in typescript_tests
    )
    assert (
        "  export interface ARecord {\n    id?: string;\n\n    type: 'A';\n\n    content?: string;\n  }\n" in resource
    )


def test_both_targets_test_a_file_with_a_file_where_the_document_has_text_as_its_example() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Folder: {type: object, properties: {shelf: {$ref: '#/components/schemas/Rack'}, cover: {type: string, format: binary}}}
    Rack: {type: object, properties: {folder: {$ref: '#/components/schemas/Folder'}}}
    Plain: {type: object, properties: {plain: {$ref: '#/components/schemas/Plain'}, name: {type: string}}}
paths:
  /vectors:
    post:
      requestBody: {required: true, content: {application/x-ndjson: {schema: {type: string, format: binary, example: '@vectors.ndjson'}}}}
      responses: {'200': {description: ok}}
  /load:
    post:
      requestBody: {required: true, content: {application/x-ndjson: {schema: {type: string, format: binary}, example: '@vectors.ndjson'}}}
      responses: {'200': {description: ok}}
  /upload:
    post:
      requestBody:
        required: true
        content:
          multipart/form-data:
            schema: {type: object, required: [file, purpose], properties: {file: {type: string, format: binary}, purpose: {type: string}}}
            example: {file: '@report.pdf', purpose: archive}
      responses: {'200': {description: ok}}
  /attach:
    post:
      requestBody:
        required: true
        content:
          multipart/form-data:
            schema:
              type: object
              required: [files, note]
              properties: {files: {type: array, items: {type: string, format: binary}, example: [a.pdf]}, note: {type: string, example: hello}}
      responses: {'200': {description: ok}}
"""
    config = b"organization: {name: shelf}\nresources: {vectors: {methods: {upsert: post /vectors, load: post /load, upload: post /upload, attach: post /attach}}}\n"
    tests = python._generate(spec, config).files["tests/api_resources/test_vectors.py"]
    tests_ts = typescript._generate(spec, config).files["tests/api-resources/vectors.test.ts"]

    # A whole body, a part, or an item of raw binary is passed a file, and the text the document has as its example is not used, while the other parts keep theirs.
    assert 'upsert(\n            body=b"raw file contents",\n' in tests
    assert 'load(\n            body=b"raw file contents",\n' in tests
    assert 'upload(\n            file=b"raw file contents",\n            purpose="archive",\n' in tests
    assert 'attach(\n            files=[b"raw file contents"],\n            note="hello",\n' in tests
    assert "vectors.upsert(await toFile(Buffer.from('Example data'), 'README.md'))" in tests_ts
    assert "files: [await toFile(Buffer.from('Example data'), 'README.md')],\n      note: 'hello',\n" in tests_ts
    assert "@vectors.ndjson" not in tests + tests_ts

    # A schema that leads back to itself contains a file where one schema on the way to itself does, whichever of them is asked about first.
    for names in (("Folder", "Rack", "Plain"), ("Rack", "Folder", "Plain"), ("Plain", "Folder", "Rack")):
        api = _Api(spec, config, language="python")
        has_file = {
            name: api.contains_file(
                api.spec.node({"$ref": f"#/components/schemas/{name}"}, f"#/components/schemas/{name}")
            )
            for name in names
        }

        assert has_file == {"Folder": True, "Rack": True, "Plain": False}


def test_both_targets_type_the_values_json_schema_allows_beside_and_in_parts_of_an_all_of() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Base: {type: object, properties: {id: {type: string}, inner: {type: object, properties: {a: {type: string}}}}}
    Shape:
      type: object
      properties:
        bounded: {allOf: [{maximum: 30}, {minimum: 20}]}
        named: {type: string, allOf: [{minLength: 1}]}
        mixed: {minimum: 30, properties: {foo: {type: string}}}
        tested: {type: object, if: {properties: {kind: {const: a}}, required: [kind]}, then: {properties: {a: {type: string}}}, unevaluatedProperties: false}
        based: {allOf: [{$ref: '#/components/schemas/Base'}], oneOf: [{title: WithB, properties: {b: {type: string}}}, {title: WithC, properties: {c: {type: boolean}}}]}
        twice: {allOf: [{$ref: '#/components/schemas/Base'}, {properties: {inner: {type: object, properties: {b: {type: integer}}}}}]}
        nested: {allOf: [{$ref: '#/components/schemas/Base'}, {if: {properties: {id: {const: x}}}, then: {properties: {extra: {type: number}}}}]}
        either: {type: [array, object]}
        patterned: {type: object, properties: {foo: {type: string}}, allOf: [{patternProperties: {'^bar': {type: string}}}], unevaluatedProperties: false}
        grouped: {type: object, patternProperties: {'^bar': {type: string}}, oneOf: [{title: WithD, properties: {d: {type: string}}}, {title: WithE, properties: {e: {type: integer}}}]}
paths:
  /t:
    post:
      requestBody: {required: true, content: {application/json: {schema: {$ref: '#/components/schemas/Shape'}}}}
      responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Shape'}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {models: {shape: Shape, base: Base}, methods: {create: post /t}}}\n"
    model = python._generate(spec, config).files["src/shelf/types/shape.py"]
    resource = typescript._generate(spec, config).files["src/resources/things.ts"]

    # Parts that describe no type, and keywords of more than one type, allow any value, and a `type` beside a part is the type.
    assert "    bounded: Optional[object] = None\n" in model
    assert "    mixed: Optional[object] = None\n" in model
    assert "    named: Optional[str] = None\n" in model
    assert "  bounded?: unknown;\n\n  either?: unknown;\n" in resource
    assert "  mixed?: unknown;\n\n  named?: string;\n" in resource

    # A property that `if` names may be sent, and the properties of an `allOf` beside a union belong to each variant.
    assert 'class Tested(BaseModel):\n    a: Optional[str] = None\n\n    kind: Optional[Literal["a"]] = None\n' in model
    assert (
        "class BasedWithC(BaseModel):\n    id: Optional[str] = None\n\n    c: Optional[bool] = None\n\n    inner: Optional[BasedWithCInner] = None\n"
        in model
    )
    assert (
        "  export interface WithB {\n    id?: string;\n\n    b?: string;\n\n    inner?: WithB.Inner;\n  }" in resource
    )

    # An object property that two parts name meets both, and a property that a part's conditional subschema names may be sent.
    assert "class TwiceInner(BaseModel):\n    a: Optional[str] = None\n\n    b: Optional[int] = None\n" in model
    assert "    export interface Inner {\n      a?: string;\n\n      b?: number;\n    }" in resource
    assert "    extra: Optional[float] = None\n" in model
    assert "  nested?: Shape.Nested;\n" in resource
    assert "    extra?: number;\n" in resource

    # A union of JSON types that Python types alike names that type once.
    assert "    either: Optional[object] = None\n" in model
    assert "  either?: unknown;\n" in resource

    # The patterns of `patternProperties` that a part of an `allOf` has, or a union has beside its variants, allow the properties whose names match them.
    assert "  export interface Patterned {\n    foo?: string;\n\n    [k: string]: string | undefined;\n  }" in resource
    assert "  export interface WithD {\n    d?: string;\n\n    [k: string]: unknown;\n  }" in resource


def test_both_targets_type_a_map_whose_values_have_read_only_properties_and_a_tuple_of_nullable_items() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    B: {type: object, additionalProperties: false, patternProperties: {'^x-': {type: object, required: [id, n], properties: {id: {type: string, readOnly: true}, n: {type: integer}}}}}
paths:
  /t:
    post:
      parameters:
        - {in: query, name: q, schema: {type: array, prefixItems: [{type: string}], items: {type: [string, 'null']}}}
      requestBody: {required: true, content: {application/json: {schema: {type: object, properties: {b: {$ref: '#/components/schemas/B'}}}}}}
      responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/B'}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {models: {b: B}, methods: {create: post /t}}}\n"
    params = python._generate(spec, config).files["src/shelf/types/thing_create_params.py"]
    resource = typescript._generate(spec, config).files["src/resources/things.ts"]

    # The items after `prefixItems` may be null, which needs `Optional`, and its items may be text, so it is not a string.
    assert any(line.startswith("from typing import") and "Optional" in line for line in params.splitlines())
    assert "    q: SequenceNotStr[Union[str, Optional[str]]]\n" in params

    # A request sends the map's values without their read-only properties.
    assert "export type BParam = { [key: string]: BParam.Item };" in resource
    assert "  b?: BParam;" in resource


def test_both_targets_merge_a_part_that_may_be_null_and_name_a_part_that_is_a_model() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    A: {type: object, properties: {a: {type: string}}}
    S: {type: string, minLength: 1}
    T: {allOf: [{$ref: '#/components/schemas/A'}, {type: [object, 'null'], properties: {b: {type: integer}}}]}
    X: {allOf: [{$ref: '#/components/schemas/S'}, {maxLength: 5}]}
    Z: {anyOf: [{$ref: '#/components/schemas/S'}, {type: 'null'}]}
    Q: {oneOf: [{$ref: '#/components/schemas/A'}]}
paths:
  /t:
    post:
      requestBody: {required: true, content: {application/json: {schema: {$ref: '#/components/schemas/A'}}}}
      responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {t: {$ref: '#/components/schemas/T'}, x: {$ref: '#/components/schemas/X'}, z: {$ref: '#/components/schemas/Z'}, q: {$ref: '#/components/schemas/Q'}}}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {models: {a: A, s: S, t: T, x: X, z: Z, q: Q}, methods: {create: post /t}}}\n"
    files = python._generate(spec, config).files
    resource = typescript._generate(spec, config).files["src/resources/things.ts"]

    # A part whose types are an object and `null` merges as an object, which extends the model of the other part.
    assert "class T(A):\n    b: Optional[int] = None\n" in files["src/shelf/types/t.py"]
    assert "export interface T extends A {\n  b?: number;\n}" in resource

    # A part or variant that is another model is named in both languages.
    assert "X: TypeAlias = S\n" in files["src/shelf/types/x.py"]
    assert "Z: TypeAlias = Optional[S]\n" in files["src/shelf/types/z.py"]
    assert "Q: TypeAlias = A\n" in files["src/shelf/types/q.py"]
    assert "export type X = S;" in resource
    assert "export type Z = S | null;" in resource
    assert "export type Q = A;" in resource


def test_python_names_a_class_of_the_parameters_as_their_module_does() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    A: {type: object, properties: {id: {type: string}}}
paths:
  /t:
    post:
      requestBody: {required: true, content: {application/json: {schema: {type: object, properties: {a: {type: object, properties: {b: {type: string}}}}}}}}
      responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/A'}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {models: {a: A}, methods: {create: post /t}}}\n"
    files = python._generate(spec, config).files

    # The resource refers to the class of the property `a` through the module that defines it, so the class takes the name `A` there although the resource imports the model `A`.
    assert "        a: thing_create_params.A | Omit = omit,\n" in files["src/shelf/resources/things.py"]
    assert "class A(TypedDict, total=False):\n" in files["src/shelf/types/thing_create_params.py"]


# endregion


# endregion


# endregion
