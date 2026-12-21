"""Tests of the Python target."""

import ast
import sys
import subprocess

from pathlib import Path

from pristine_sdk.python import (
    _closed,
    _escaped,
    _generate,
    _format_files,
    _ruff_version,
    _parse_duration,
    _python_versions,
)

import orjson
import pytest

# region ### Whole SDKs ###
FIXTURE = Path(__file__).parent / "fixtures" / "python-0.22.0"
"""The Isaacus OpenAPI spec and config, with the files Pristine SDK makes from them."""

FEATURES = Path(__file__).parent / "fixtures" / "features"
"""An OpenAPI spec and config that use the extensions and settings that change what each language has."""


def test_output_for_the_isaacus_spec_is_unchanged() -> None:
    # NOTE(design): The expected files are Pristine SDK's own output for the Isaacus spec and config, at version 0.22.1, so that any change to the output is seen. They show that the output is unchanged, not that it is correct; a change that is meant is made by storing the new output.
    expected = orjson.loads((FIXTURE / "expected.json").read_bytes())
    output = _generate(
        (FIXTURE / "spec.yaml").read_bytes(), (FIXTURE / "config.yaml").read_bytes(), version="0.22.1"
    ).files

    assert sorted(output) == sorted(expected)

    for path, text in expected.items():
        assert output[path] == text, path


def test_features_change_the_python_sdk() -> None:
    output = _generate((FEATURES / "spec.yaml").read_bytes(), (FEATURES / "config.yaml").read_bytes())
    files = output.files
    volume = files["src/shelf/types/volume.py"]
    books = files["src/shelf/resources/books.py"]

    # The `naming` extension names the model, `skip` leaves out the edition, and `model-skip` and `model-only` decide which schemas are models.
    assert "class Volume(BaseModel):" in volume
    assert "edition" not in volume
    assert "class Internal(BaseModel):" in volume
    assert "summary: Optional[PythonOnly] = None" in volume

    # Deprecated enum values reach the docstrings, and a deprecated property's message does not, as Python has no mark for it.
    assert '"""`legacy` is deprecated: Use \'pro\' instead."""' in volume
    assert "    isbn: Optional[str] = None\n\n" in volume

    # A `const` enum and a `useDefault` default are sent when the call leaves them out.
    assert 'kind: Literal["book"] = "book",' in books
    assert "copies: int = 3," in books

    # The `param` extension names the parameters class, or keeps it out of the types package.
    assert "class BookMakeParams(TypedDict, total=False):" in files["src/shelf/types/book_make_params.py"]
    assert "BookShelveParams" not in files["src/shelf/types/__init__.py"]

    # A custom resource is written by hand, and kept.
    assert "src/shelf/resources/tools.py" not in files
    assert "src/shelf/resources/tools.py" in output.keep_files

    # The package's constants, the multipart array format, the security policy, and an unpublished OpenAPI spec.
    assert 'DEFAULT_SHELF = "main"' in files["src/shelf/__init__.py"]
    assert 'array_format="repeat"' in files["src/shelf/_base_client.py"]
    assert "Shelf's security policy is at https://shelf.example/security." in files["SECURITY.md"]
    assert "Reports are covered by the shelf terms." in files["SECURITY.md"]
    assert "openapi.yaml" not in files
    assert "\n  test:" in files[".github/workflows/ci.yml"]
    assert "set -- --ignore=tests/api_resources" in files["scripts/test"]


# endregion


# region ### Queries, clients, and generated code ###
def _query_module(tmp_path: Path) -> None:
    """Write the feature fixture's query module as the package `shelf` in a folder, with the names it imports from the SDK, so that it runs without the SDK's dependencies."""

    config = (FEATURES / "config.yaml").read_bytes() + b"query_settings: {array_format: comma}\n"
    package = tmp_path / "shelf"
    package.mkdir()
    (package / "__init__.py").write_text("")
    query_module = _generate((FEATURES / "spec.yaml").read_bytes(), config).files["src/shelf/_qs.py"]
    (package / "_qs.py").write_text(query_module)

    # The names the module imports from the SDK.
    (package / "_types.py").write_text(
        "from typing import Literal\n\nNotGiven = type(None)\nnot_given = None\nOmit = type(Ellipsis)\nArrayFormat = Literal['comma', 'repeat', 'indices', 'brackets']\nNestedFormat = Literal['dots', 'brackets']\n"
    )
    (package / "_utils").mkdir()
    (package / "_utils" / "__init__.py").write_text(
        "def flatten(items):\n    return [item for group in items for item in group]\n"
    )
    (package / "_utils" / "_json.py").write_text("from json import dumps as openapi_dumps\n")


def test_comma_separated_queries_refuse_a_list_or_mapping_inside(tmp_path: Path) -> None:
    _query_module(tmp_path)
    script = (
        "from shelf._qs import Querystring\n"
        "stringify = Querystring(array_format='comma').stringify\n"
        "print(stringify({'tags': ['a', None, 'b'], 'flag': True}))\n"
        "for value in ([1, [2]], [{'x': 1}]):\n"
        "    try:\n"
        "        stringify({'ids': value})\n"
        "    except TypeError as error:\n"
        "        print(error)\n"
    )
    output = subprocess.run(
        [sys.executable, "-c", script], cwd=tmp_path, capture_output=True, text=True, check=True
    ).stdout

    assert output.splitlines() == [
        "tags=a,b&flag=true",
        "The query parameter ids is comma-separated, so it cannot contain a list or a mapping.",
        "The query parameter ids is comma-separated, so it cannot contain a list or a mapping.",
    ]


def test_a_query_encodes_a_space_as_plus_except_in_an_openapi_style(tmp_path: Path) -> None:
    _query_module(tmp_path)
    script = (
        "from shelf._qs import Querystring, Styled\n"
        "qs = Querystring(array_format='comma')\n"
        "query = {'key': 'My API Key', 'q': 'a+b c', 'tags': ['x y', 'z+'], 'styled': Styled('styled', ['x y', 'z'], style='spaceDelimited', explode=False)}\n"
        "print(qs.stringify(query))\n"
        "print(qs.stringify_items(query))\n"
    )
    output = subprocess.run(
        [sys.executable, "-c", script], cwd=tmp_path, capture_output=True, text=True, check=True
    ).stdout

    assert output.splitlines() == [
        "key=My+API+Key&q=a%2Bb+c&tags=x+y,z%2B&styled=x%20y%20z",
        "[('key', 'My API Key'), ('q', 'a+b c'), ('tags', 'x y,z+'), ('styled', 'x y z')]",
    ]


def test_python_models_that_import_each_other_across_folders_import_in_any_order(tmp_path: Path) -> None:
    spec = b"""openapi: 3.1.0
info: {title: Cyc, version: '1'}
components:
  schemas:
    Tool:
      oneOf:
        - $ref: '#/components/schemas/FunctionTool'
        - {type: object, required: [type], properties: {type: {type: string, const: other}}}
    FunctionTool: {type: object, required: [type, name], properties: {type: {type: string, const: function}, name: {type: string}}}
    Item: {type: object, required: [tools], properties: {tools: {type: array, items: {$ref: '#/components/schemas/Tool'}}}}
paths:
  /tools: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Tool'}}}}}}}
  /beta/items: {get: {responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Item'}}}}}}}
"""
    config = b"""organization: {name: cyc}
resources:
  tools: {models: {tool: Tool}, methods: {retrieve: get /tools}}
  beta: {subresources: {realtime: {models: {function_tool: FunctionTool, item: Item}, methods: {item: get /beta/items}}}}
"""
    files = _generate(spec, config).files

    # `types/tool.py` imports from `types/beta/`, whose `item.py` imports `types/tool.py` back. The types are written with a stand-in for the SDK's `BaseModel`, so that they run without its dependencies.
    for path, text in files.items():
        if path.startswith("src/cyc/types/"):
            target = tmp_path / path.removeprefix("src/")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)

    (tmp_path / "cyc" / "__init__.py").write_text("")
    (tmp_path / "cyc" / "_models.py").write_text("class BaseModel: ...\n")

    # Each module is imported first in a process of its own, as a program that uses the SDK can import any of them first.
    for module in ("cyc.types", "cyc.types.tool", "cyc.types.beta", "cyc.types.beta.item"):
        imported = subprocess.run(
            [sys.executable, "-c", f"import {module}"], cwd=tmp_path, capture_output=True, text=True
        )

        assert imported.returncode == 0, (module, imported.stderr)


def test_python_model_of_an_all_of_with_no_type_of_its_own_extends_its_parent() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: '1'}
components:
  schemas:
    Run: {type: object, required: [id], properties: {id: {type: string}}}
    Detail:
      description: A run with its events.
      allOf:
        - $ref: '#/components/schemas/Run'
        - {type: object, required: [events], properties: {events: {type: array, items: {type: string}}}}
paths:
  /runs/{id}: {get: {parameters: [{name: id, in: path, required: true, schema: {type: string}}], responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Detail'}}}}}}}
"""
    config = b"organization: {name: shelf}\nresources: {runs: {models: {detail: Detail, run: Run}, methods: {retrieve: 'get /runs/{id}'}}}\n"
    detail = _generate(spec, config).files["src/shelf/types/detail.py"]

    # The kind of the merged schema is decided once it is whole, so it is the object the parts make, not a schema of no type.
    assert "class Detail(Run):" in detail
    assert "TypeAlias" not in detail


def test_python_imports_a_resource_only_when_it_is_first_used(tmp_path: Path) -> None:
    files = _generate(
        (FIXTURE / "spec.yaml").read_bytes(), (FIXTURE / "config.yaml").read_bytes(), version="0.22.1"
    ).files
    resources = {
        path: text for path, text in files.items() if path.startswith("src/isaacus/resources/") and path.endswith(".py")
    }

    # Outside `if TYPE_CHECKING:`, a resource's package and module import nothing from the resources beside or beneath them.
    for path, text in resources.items():
        assert not [node for node in ast.parse(text).body if isinstance(node, ast.ImportFrom) and node.level == 1], path

    # Each resource module is replaced by one that records that it was imported, with its classes and its imports of the resources beneath it, so that the packages run without the SDK's dependencies.
    for path, text in resources.items():
        target = tmp_path / path.removeprefix("src/")
        target.parent.mkdir(parents=True, exist_ok=True)
        body = ast.parse(text).body
        classes = [node.name for node in body if isinstance(node, ast.ClassDef)]
        nested = [ast.unparse(node) for node in body if isinstance(node, ast.If)]
        stand_in = text

        if not path.endswith("__init__.py"):
            stand_in = (
                "import builtins\nfrom typing import TYPE_CHECKING\n\nbuiltins.loaded.append(__name__)\n"
                + "".join(f"class {name}: ...\n" for name in classes)
                + "".join(f"{block}\n" for block in nested)
            )

        target.write_text(stand_in)

    (tmp_path / "isaacus" / "__init__.py").write_text("")
    script = (
        "import builtins\n"
        "builtins.loaded = []\n"
        "import isaacus.resources\n"
        "print(builtins.loaded)\n"
        "from isaacus.resources import AsyncClassificationsResourceWithRawResponse\n"
        "print(builtins.loaded)\n"
        "from isaacus.resources.classifications.classifications import UniversalResource\n"
        "print(builtins.loaded)\n"
        "print(AsyncClassificationsResourceWithRawResponse.__qualname__, UniversalResource.__module__)\n"
        "print(hasattr(isaacus.resources, 'MissingResource'))\n"
        "print(hasattr(isaacus.resources.classifications.classifications, 'MissingResource'))\n"
    )
    output = subprocess.run(
        [sys.executable, "-c", script], cwd=tmp_path, capture_output=True, text=True, check=True
    ).stdout

    # A nested resource's names are imported from the module of the resource above it only when they are first used.
    assert output.splitlines() == [
        "[]",
        "['isaacus.resources.classifications.classifications']",
        "['isaacus.resources.classifications.classifications', 'isaacus.resources.classifications.universal.universal']",
        "AsyncClassificationsResourceWithRawResponse isaacus.resources.classifications.universal.universal",
        "False",
        "False",
    ]


def test_a_timeout_is_milliseconds_or_an_iso_8601_duration_of_some_time() -> None:
    assert [_parse_duration(value) for value in (60000, "1500", "PT60S", "pt1.5m", "PT1,5S", "P1DT2H")] == [
        60.0,
        1.5,
        60.0,
        90.0,
        1.5,
        93600.0,
    ]

    # A duration with nothing in it, of years or months, or of no time at all is refused.
    for value in ("P", "PT", "P1DT", "P1Y", "P1M", "PT-5S", "1 minute", 0, -5, "PT0S", True):
        with pytest.raises(ValueError, match="timeout"):
            _parse_duration(value)


def test_a_number_of_retries_below_zero_is_refused() -> None:
    spec = b"openapi: 3.1.0\ninfo: {title: Shelf, version: 1.0.0}\npaths: {/books: {get: {responses: {'204': {description: none}}}}}\n"
    config = b"organization: {name: shelf}\nresources: {books: {methods: {list: %s}}}\n"

    retries = (
        b"client_settings: {default_retries: {max_retries: -1, initial_delay_seconds: 0.5, max_delay_seconds: 8}}\n"
    )

    with pytest.raises(ValueError, match="`client_settings.default_retries` sets `max_retries` to -1"):
        _generate(spec, config % b"get /books" + retries)

    with pytest.raises(ValueError, match="`books.list` sets `max_retries` to -2"):
        _generate(spec, config % b"{endpoint: get /books, default_request_options: {max_retries: -2}}")


def test_a_file_or_block_ruff_cannot_parse_is_reported_with_its_fault() -> None:
    with pytest.raises(ValueError, match="Failed to parse"):
        _format_files({"x.py": "x = (\n"}, produced=set(), pyproject="", version=_ruff_version())

    with pytest.raises(ValueError, match="(?s)could not format a Python block.*x = \\("):
        _format_files({"x.md": "```python\nx = (\n```\n"}, produced=set(), pyproject="", version=_ruff_version())


def test_ruff_formats_more_files_than_one_command_can_name() -> None:
    # The paths together are longer than the 2 MB Linux allows all the arguments of a command.
    files = {f"src/shelf/{'nested/' * 30}module_{index:05}.py": "a = {'b':1}\n" for index in range(10_000)}
    formatted = _format_files(files, produced=set(files), pyproject="[tool.ruff]\n", version=_ruff_version())

    assert sum(len(path.encode()) + 1 for path in files) > 2 * 1024 * 1024
    assert set(formatted.values()) == {'a = {"b": 1}\n'}


def test_a_method_that_takes_no_argument_documents_no_request_option() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /a: {get: {summary: config, responses: {'204': {description: none}}}}
  /b: {get: {description: 'Says "hi"', responses: {'204': {description: none}}}}
  /c: {get: {responses: {'204': {description: none}}}}
  /d/{id}: {get: {summary: one, parameters: [{name: id, in: path, required: true, schema: {type: string}}], responses: {'204': {description: none}}}}
"""
    config = b"organization: {name: shelf}\nresources: {things: {methods: {a: get /a, b: get /b, c: get /c, d: 'get /d/{id}'}}}\n"
    resource = _generate(spec, config).files["src/shelf/resources/things.py"]
    docs = {
        node.name: ast.get_docstring(node, clean=False)
        for node in ast.walk(ast.parse(resource))
        if isinstance(node, ast.FunctionDef) and node.name in "abcd"
    }

    # A docstring of one line sits on one line, and a method with no description has none. A method that takes a path parameter documents the options, though the parameter has no description. The formatter puts a space between a final quote and the closing quotes.
    assert '        """config"""\n' in resource
    assert (docs["b"] or "").rstrip() == 'Says "hi"'
    assert docs["c"] is None
    assert "extra_headers: Send extra headers" in (docs["d"] or "")


def test_api_tests_pass_made_values_by_keyword_and_check_a_deprecation_warning() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  parameters:
    Token: {name: token, in: path, required: true, schema: {type: string}, examples: {one: {value: tok-1}}}
  schemas:
    Long: {type: object, properties: {id: {type: string}}}
paths:
  /objects/{token}:
    post:
      deprecated: true
      parameters:
        - $ref: '#/components/parameters/Token'
        - {name: limit, in: query, schema: {type: integer, default: 5, minimum: 1}, example: 9}
        - {name: since, in: query, schema: {type: string, format: date}}
      requestBody:
        content:
          application/json:
            schema:
              type: object
              properties:
                options: {type: object, required: [deep], properties: {deep: {type: boolean}}}
                at: {type: string, format: date-time}
                pair: {type: object, required: [a, b], properties: {a: {type: string}, b: {type: string}}}
      responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Long'}}}}}
"""
    long_name = "object_with_a_name_long_enough_that_its_import_is_longer_than_a_test_line_may_be_now"
    config = f"organization: {{name: shelf}}\nresources: {{objects: {{models: {{{long_name}: '#/components/schemas/Long'}}, methods: {{create: 'post /objects/{{token}}'}}}}}}\n"
    files = _generate(spec, config.encode()).files
    tests = files["tests/api_resources/test_objects.py"]
    resource = files["src/shelf/resources/objects.py"]

    # An import longer than a test's line is spread over lines, and a file that tests a deprecated method turns off the type checker's report of its calls.
    assert (
        "from shelf.types import (\n    ObjectWithANameLongEnoughThatItsImportIsLongerThanATestLineMayBeNow,\n)\n"
        in tests
    )
    assert "from shelf._utils import parse_date, parse_datetime\n\n# pyright: reportDeprecated=false\n" in tests

    # The path parameter is passed by keyword beside the others, and with a made value, as a parameter's named examples are not its example. A query parameter takes neither its example nor its default, a date is parsed, and a dictionary of several keys has a key to a line. A variable named for the builtin `object` and a property named `options` keep to Python's names for them.
    assert (
        "        with pytest.warns(DeprecationWarning):\n"
        "            object_ = client.objects.create(\n"
        '                token="token",\n'
        "                limit=1,\n"
        '                since=parse_date("2019-12-27"),\n'
        '                at=parse_datetime("2019-12-27T18:11:19.117Z"),\n'
        '                options={"deep": True},\n'
        "                pair={\n"
        '                    "a": "a",\n'
        '                    "b": "b",\n'
        "                },\n"
        "            )\n\n"
        "        assert_matches_type("
    ) in tests
    assert (
        "            with pytest.raises(ValueError, match=r\"Expected a non-empty value for `token` but received ''\"):\n"
        in tests
    )
    assert "filterwarnings" not in tests
    assert "ignore[reportDeprecated]" not in tests
    assert "        options: object_create_params.Options | Omit = omit,\n" in resource


def test_api_tests_pass_the_required_properties_of_each_object_or_every_property() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Address:
      type: object
      required: [line1, city]
      properties:
        line1: {type: string}
        line2: {type: string, example: Unit 25A}
        city: {type: string}
        zip: {type: string, example: '10001'}
    Node:
      type: object
      required: [name]
      properties:
        name: {type: string}
        children: {type: array, items: {$ref: '#/components/schemas/Node'}}
paths:
  /shelves:
    post:
      parameters:
        - {name: since, in: query, schema: {anyOf: [{type: string, format: date-time}, {type: 'null'}]}}
      requestBody:
        required: true
        content:
          application/json:
            schema:
              type: object
              required: [address]
              properties:
                address: {$ref: '#/components/schemas/Address'}
                tree: {$ref: '#/components/schemas/Node'}
                extra: {type: object}
                labels: {type: object, additionalProperties: {type: string}}
            example:
              address: {line1: 5 Broad Street, line2: Unit 5A, city: New York}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {shelves: {methods: {create: post /shelves}}}\n"
    tests = _generate(spec, config).files["tests/api_resources/test_shelves.py"]

    # The test with only the required arguments passes only the required properties of the example's object.
    assert (
        "        shelf = client.shelves.create(\n"
        "            address={\n"
        '                "city": "New York",\n'
        '                "line1": "5 Broad Street",\n'
        "            },\n"
        "        )\n"
    ) in tests

    # The test with all of them passes every property, the required ones first, each in the order of their names: the example's value where it has one, and else the property's own example or a made value. A date of a union is parsed, an array of the object it is inside is empty, an object with no properties is empty, and a map of strings has a made string.
    assert (
        "        shelf = client.shelves.create(\n"
        "            address={\n"
        '                "city": "New York",\n'
        '                "line1": "5 Broad Street",\n'
        '                "line2": "Unit 5A",\n'
        '                "zip": "10001",\n'
        "            },\n"
        '            since=parse_datetime("2019-12-27T18:11:19.117Z"),\n'
        "            extra={},\n"
        '            labels={"foo": "string"},\n'
        "            tree={\n"
        '                "name": "name",\n'
        '                "children": [],\n'
        "            },\n"
        "        )\n"
    ) in tests


def _tests_size(num_models: int) -> int:
    """Return the size of the API tests of `num_models` models that each lead to every other, each the body of its own method."""

    names = ["Customer", "Invoice", "Subscription", "Charge", "Refund", "Payout", "Account", "Dispute"][:num_models]
    schemas = {
        name: {
            "type": "object",
            "properties": {"id": {"type": "string"}}
            | {other.lower(): {"$ref": f"#/components/schemas/{other}"} for other in names if other != name},
        }
        for name in names
    }
    paths = {
        f"/{name.lower()}s": {
            "post": {
                "requestBody": {"content": {"application/json": {"schema": {"$ref": f"#/components/schemas/{name}"}}}},
                "responses": {"204": {"description": "none"}},
            }
        }
        for name in names
    }
    document = {
        "openapi": "3.1.0",
        "info": {"title": "S", "version": "1"},
        "paths": paths,
        "components": {"schemas": schemas},
    }
    resources = {
        f"{name.lower()}s": {"methods": {"create": f"post /{name.lower()}s"}, "models": {name.lower(): name}}
        for name in names
    }
    files = _generate(
        orjson.dumps(document), orjson.dumps({"organization": {"name": "s"}, "resources": resources})
    ).files

    return sum(len(text) for path, text in files.items() if path.startswith("tests/api_resources/"))


def test_api_tests_fill_schemas_that_lead_to_each_other_once_as_they_grow() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shop, version: 1.0.0}
components:
  schemas:
    Geo: {type: object, properties: {lat: {type: number}}}
    Address:
      type: object
      required: [line1]
      properties: {line1: {type: string}, geo: {$ref: '#/components/schemas/Geo'}}
    Customer:
      type: object
      properties:
        name: {type: string}
        invoice: {$ref: '#/components/schemas/Invoice'}
        order: {$ref: '#/components/schemas/Order'}
    Invoice:
      type: object
      properties:
        total: {type: integer}
        customer: {$ref: '#/components/schemas/Customer'}
        order: {$ref: '#/components/schemas/Order'}
    Order:
      type: object
      properties:
        billing: {$ref: '#/components/schemas/Address'}
        shipping: {$ref: '#/components/schemas/Address'}
        customer: {$ref: '#/components/schemas/Customer'}
        invoice: {$ref: '#/components/schemas/Invoice'}
paths:
  /orders:
    post:
      requestBody: {content: {application/json: {schema: {$ref: '#/components/schemas/Order'}}}}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shop}\nresources: {orders: {methods: {create: post /orders}}}\n"
    tests = _generate(spec, config).files["tests/api_resources/test_orders.py"]

    # An object of a schema the call met before, in the same argument or an earlier one, has only the properties it must have and those whose values contain no object, such as the `invoice` argument's `total` and the customer's empty `order`. No property of an address can contain an object, as its `geo` contains only a number, so an address has every property each time.
    assert (
        "            billing={\n"
        '                "line1": "line1",\n'
        '                "geo": {"lat": 0},\n'
        "            },\n"
        "            customer={\n"
        '                "invoice": {\n'
        '                    "order": {\n'
        '                        "billing": {\n'
        '                            "line1": "line1",\n'
        '                            "geo": {"lat": 0},\n'
        "                        },\n"
        '                        "shipping": {\n'
        '                            "line1": "line1",\n'
        '                            "geo": {"lat": 0},\n'
        "                        },\n"
        "                    },\n"
        '                    "total": 0,\n'
        "                },\n"
        '                "name": "name",\n'
        '                "order": {},\n'
        "            },\n"
        '            invoice={"total": 0},\n'
        "            shipping={\n"
        '                "line1": "line1",\n'
        '                "geo": {"lat": 0},\n'
        "            },\n"
        "        )\n"
    ) in tests

    # Each of a group of models leads to every other, so the schemas grow as the square of the number of models, and the tests grow no faster.
    assert _tests_size(num_models=8) < 4 * _tests_size(num_models=4)


def test_readme_shows_nested_params_by_an_object_of_the_body_of_the_default_examples_method() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shop, version: 1.0.0}
paths:
  /orders:
    get:
      responses: {'204': {description: none}}
    post:
      requestBody:
        content:
          application/json:
            schema:
              type: object
              required: [name]
              properties:
                name: {type: string}
                data: {type: object, additionalProperties: {type: string}}
                shipping: {type: object, properties: {line1: {type: string}, city: {type: string}}}
      responses: {'204': {description: none}}
"""
    config = "organization: {name: shop}\nresources: {orders: {methods: {create: post /orders, list: get /orders}}}\n"
    shown = "readme: {example_requests: {default: {type: request, endpoint: post /orders}}}\n"
    readme = _generate(spec, (config + shown).encode()).files["README.md"]

    # The first property of the body that is an object of fixed properties has every property, and a map is not shown.
    assert (
        "order = client.orders.create(\n"
        "    shipping={\n"
        '        "city": "city",\n'
        '        "line1": "line1",\n'
        "    },\n"
        '    name="name",\n'
        ")\n"
    ) in readme

    # The default example of a method with no body has no nested parameters to show.
    unshown = "readme: {example_requests: {default: {type: request, endpoint: get /orders}}}\n"
    unshown_readme = _generate(spec, (config + unshown).encode()).files["README.md"]

    assert "## Nested params" not in unshown_readme


def test_changelog_that_release_please_writes_is_never_deleted() -> None:
    output = _generate((FEATURES / "spec.yaml").read_bytes(), (FEATURES / "config.yaml").read_bytes())

    assert "CHANGELOG.md" in output.keep_files
    assert "CHANGELOG.md" not in output.files


@pytest.mark.parametrize("text", ['say "hi"', "C:\\", 'ends \\"', 'x"""y', '"""', 'q\\\\"', 'z"', "plain"])
def test_a_docstring_keeps_any_text_unchanged(text: str) -> None:
    assert ast.literal_eval(f'"""{_closed(_escaped(text))}"""') == text
    assert ast.literal_eval(f'"""{_escaped(text)}\n"""') == text + "\n"


def test_an_example_of_a_closed_tuple_is_a_tuple() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /pairs:
    post:
      requestBody:
        required: true
        content:
          application/json:
            schema:
              type: object
              required: [pair, one]
              properties:
                pair: {type: array, prefixItems: [{type: string}, {type: integer}], items: false, example: [a, 1]}
                one: {type: array, prefixItems: [{type: string}], items: false}
                pairs: {type: array, items: {type: array, prefixItems: [{type: string}], items: false}}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shelf}\nresources: {pairs: {methods: {make: post /pairs}}}\n"
    tests = _generate(spec, config).files["tests/api_resources/test_pairs.py"]

    # The example the document has and the sample of each type are both tuples, and a tuple of one item keeps its comma.
    assert '            pair=("a", 1),\n' in tests
    assert '            one=("string",),\n' in tests
    assert '            pairs=[("string",)],\n' in tests


def test_a_client_checks_only_credentials_that_may_be_none_and_types_name_what_fields_shadow() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
security: [{basic: [], token: [], key: []}]
components:
  securitySchemes:
    basic: {type: http, scheme: basic}
    token: {type: apiKey, in: header, name: X-Token}
    key: {type: apiKey, in: query, name: key}
  schemas:
    Event:
      type: object
      required: [object, Label]
      properties:
        object: {type: string}
        data: {type: object, additionalProperties: {}}
        Tag: {type: object, properties: {name: {type: string}}}
        Label: {type: object, required: [name], properties: {name: {type: string}}}
paths:
  /events:
    post:
      requestBody:
        required: true
        content:
          application/json:
            schema: {type: object, required: [object], properties: {object: {type: string}, data: {type: object, additionalProperties: {}}}}
      responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Event'}}}}}
"""
    config = b"""organization: {name: shelf}
client_settings:
  opts:
    username: {type: string, auth: {security_scheme: basic, role: username}}
    password: {type: string, nullable: true, auth: {security_scheme: basic, role: password}}
    token: {type: string, auth: {security_scheme: token}}
    key: {type: string, nullable: true, auth: {security_scheme: key}}
    region: {type: string, send_in_header: X-Region}
resources: {events: {models: {event: Event}, methods: {create: post /events}}}
"""
    files = _generate(spec, config).files
    client = files["src/shelf/_client.py"]
    auth_headers = client[client.index("def auth_headers") : client.index("def default_query")]

    # A credential whose option cannot be `None` is sent without a check, which a type checker reports as always true, and one whose option can be is sent where it is set.
    assert "is not None:" not in auth_headers
    assert "        credentials = f\"{self.username}:{self.password or ''}\"\n" in client
    assert '        token = self.token\n        headers["X-Token"] = f"{token}"\n' in client
    assert '            **({"key": self.key} if self.key is not None else {}),\n' in client
    assert '            "X-Region": str(self.region),\n' in client

    # A model's field without a value still names its type for a type checker, so the types after it name `object` by another name, and a field takes the snake-case form of its property's name, which no class's name has.
    event = files["src/shelf/types/event.py"]

    assert "from builtins import object as _object\n" in event
    assert "    data: Optional[Dict[str, _object]] = None\n" in event
    assert '    tag: Optional[Tag] = FieldInfo(alias="Tag", default=None)\n' in event
    assert '    label: Label = FieldInfo(alias="Label")\n' in event


def test_python_versions_are_those_the_range_allows_a_release_of() -> None:
    assert _python_versions(">=3.10,<3.14") == ["3.10", "3.11", "3.12", "3.13"]
    assert _python_versions(">3.10") == ["3.10", "3.11", "3.12", "3.13", "3.14"]
    assert _python_versions("<3.10.5") == ["3.9", "3.10"]
    assert _python_versions("<3.10.0") == ["3.9"]
    assert _python_versions("!=3.11") == ["3.9", "3.10", "3.11", "3.12", "3.13", "3.14"]
    assert _python_versions("!=3.11.*") == ["3.9", "3.10", "3.12", "3.13", "3.14"]
    assert _python_versions("~=3.10.2") == ["3.10"]

    # `~=3.12` is 3.12 or a later 3, `<3` matches below 3.0 whatever else the range says, and `===` compares the release's text.
    assert _python_versions("~=3.12") == ["3.12", "3.13", "3.14"]
    assert _python_versions(">=3.9,<3") == []
    assert _python_versions("===3.12.6") == ["3.12"]

    # A range whose clauses no release meets together allows none: `==3.12` is 3.12.0 alone, and `~=2.7` is 2.7 or a later 2.
    for empty in ("==3.12,!=3.12", ">=3.12.6,<3.12.5", "<3", "~=2.7"):
        assert _python_versions(empty) == []

    for malformed in ("3.10", ">=3.10,", ">=3.*", "~=3", ">=three"):
        with pytest.raises(ValueError, match="is not a list of version specifiers"):
            _python_versions(malformed)

    # The SDK is developed and type-checked on the oldest Python the range allows.
    config = (
        (FEATURES / "config.yaml")
        .read_bytes()
        .replace(
            b"  python:\n    package_name: shelf\n",
            b"  python:\n    package_name: shelf\n    options: {python_version_range: '>=3.11'}\n",
        )
    )
    files = _generate((FEATURES / "spec.yaml").read_bytes(), config).files

    assert config != (FEATURES / "config.yaml").read_bytes()
    assert files[".python-version"] == "3.11\n"
    assert 'pythonVersion = "3.11"' in files["pyproject.toml"]
    assert 'ARG VARIANT="3.11"' in files[".devcontainer/Dockerfile"]
    assert '"Programming Language :: Python :: 3.10"' not in files["pyproject.toml"]

    default_files = _generate((FEATURES / "spec.yaml").read_bytes(), (FEATURES / "config.yaml").read_bytes()).files

    assert default_files[".python-version"] == "3.9.18\n"


# endregion


# region ### Types, tests, and streams ###
def test_python_sdk_handles_awkward_schemas_and_names() -> None:
    files = _generate((FEATURES / "spec.yaml").read_bytes(), (FEATURES / "config.yaml").read_bytes()).files
    node = files["src/shelf/types/node.py"]
    alpha = files["src/shelf/types/alpha.py"]
    nodes = files["src/shelf/resources/nodes.py"]

    # A model that refers to itself names itself, and its docstring keeps a backslash and a closing quote.
    assert "children: Optional[List[Node]] = None" in node
    assert '"""A node of a tree, whose key matches `\\\\d+` and whose kind is "leaf\\" """' in node

    # A field whose name starts with an underscore drops it, and is sent under the API's name.
    assert 'id: str = FieldInfo(alias="_id")' in node

    # Modules whose models refer to each other import each other after their classes, then rebuild them, leaving a model of a cycle that is still loading to rebuild when it is first used.
    assert alpha.index("class Alpha(BaseModel):") < alpha.index("from .beta import Beta")
    assert "    Alpha.model_rebuild(raise_errors=False)" in alpha

    # A query parameter and a header of one name are told apart by where they go, and the body and query are keyed by Python names.
    assert "limit_header: str | Omit = omit," in nodes
    assert '"limit": limit_header if is_given(limit_header) else not_given,' in nodes
    assert 'body=maybe_transform({"from_": from_}, node_note_params.NodeNoteParams),' in nodes

    # The files of a multipart body are found inside its objects, and a parameter named `files` is not overwritten.
    assert 'paths=[["files"], ["cover", "image"]], array_format="repeat"' in nodes
    assert "files=extracted_files," in nodes

    # A websocket's query is sent through its parameters class, a Boolean header option as text, and a page's nested cursor from its header.
    assert '"since": since,\n            },\n            NodeConnectParams,\n        )' in nodes
    assert '**({"X-Beta": str(self.beta).lower()} if self.beta is not None else {}),' in files["src/shelf/_client.py"]
    assert '"next_cursor_field": response.headers.get("X-Next-Cursor"),' in files["src/shelf/pagination.py"]
    assert "class HeaderPageMeta(BaseModel):\n    pass" in files["src/shelf/pagination.py"]

    # The README uploads a list of files where that is the method's only file argument.
    assert '    files=[Path("/path/to/file")],' in files["README.md"]


def test_python_types_mean_the_same_under_pydantic_1_and_mypy() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    A: {type: object, required: [a], properties: {a: {type: string}}}
    B: {type: object, required: [b], properties: {b: {type: integer}}}
    AB: {oneOf: [{$ref: '#/components/schemas/A'}, {$ref: '#/components/schemas/B'}]}
    Ask: {type: object, required: [q], properties: {q: {type: string}, stream: {type: boolean}}}
paths:
  /rows:
    get:
      parameters: [{name: after, in: query, schema: {type: string}}]
      responses:
        '200':
          description: ok
          content:
            application/json:
              schema:
                type: object
                properties:
                  result: {type: object, properties: {rows: {type: array, items: {type: object, properties: {key: {type: string}}}}}}
  /nulls:
    get:
      responses:
        '200':
          description: ok
          content:
            application/json:
              schema:
                type: object
                properties:
                  nulls: {type: array, items: {type: 'null'}}
                  nullable: {type: object, additionalProperties: {type: ['null']}}
  /events:
    get:
      responses: {'200': {description: ok, content: {text/event-stream: {schema: {$ref: '#/components/schemas/AB'}}}}}
  /ask:
    post:
      requestBody: {required: true, content: {application/json: {schema: {$ref: '#/components/schemas/Ask'}}}}
      responses:
        '200':
          description: ok
          content:
            application/json: {schema: {$ref: '#/components/schemas/AB'}}
            text/event-stream: {schema: {$ref: '#/components/schemas/AB'}}
"""
    config = b"""organization: {name: shelf}
streaming: {}
pagination:
- name: nested_page
  type: cursor_id
  request: {after: {type: string, x-stainless-pagination-property: {purpose: next_cursor_id_param}}}
  response:
    result:
      type: object
      properties:
        rows:
          type: array
          items: {type: object, properties: {key: {type: string, x-stainless-pagination-property: {purpose: cursor_item_id}}}}
          x-stainless-pagination-property: {purpose: items}
resources:
  shelves:
    methods:
      rows: {endpoint: get /rows, paginated: nested_page}
      nulls: get /nulls
      events: get /events
      ask: {endpoint: post /ask, streaming: {param_discriminator: stream}}
"""
    files = _generate(spec, config).files
    pagination = files["src/shelf/pagination.py"]
    nulls = files["src/shelf/types/shelf_nulls_response.py"]
    resource = files["src/shelf/resources/shelves.py"]

    # Pydantic 1 makes a class of a model parameterized by a type only where the model is a `GenericModel`.
    assert "class NestedPageResult(GenericModel, Generic[_T]):" in pagination
    assert "from ._models import GenericModel\n" in pagination

    # Pydantic 1 refuses `null` for an optional list or map whose items are of type `None`.
    assert "    nulls: Optional[List[Optional[Literal[None]]]] = None\n" in nulls
    assert "    nullable: Optional[Dict[str, Optional[Literal[None]]]] = None\n" in nulls

    # mypy takes a union as the type to cast to only through `cast`, for a method that streams as for any other.
    assert "            cast_to=cast(Any, ShelfEventsResponse),\n" in resource
    assert "                cast_to=cast(Any, ShelfAskResponse),\n" in resource
    assert '        return cast(\n            "ShelfAskResponse | Stream[ShelfAskEvent]",\n' in resource


def test_casts_an_allof_of_a_union_and_a_literal_in_an_envelope_through_any() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Book: {type: object, properties: {title: {type: string}}}
    Film: {type: object, properties: {name: {type: string}}}
    Item:
      allOf:
        - oneOf: [{$ref: '#/components/schemas/Book'}, {$ref: '#/components/schemas/Film'}]
        - {type: object, properties: {status: {type: string}}}
paths:
  /items:
    get:
      responses:
        '200':
          description: ok
          content:
            application/json:
              schema: {type: object, properties: {result: {type: array, items: {$ref: '#/components/schemas/Item'}}}}
  /mode:
    get:
      responses:
        '200':
          description: ok
          content: {application/json: {schema: {type: object, properties: {result: {type: string, enum: [fast, slow]}}}}}
"""
    config = b"""organization: {name: shelf}
settings: {unwrap_response_fields: [result]}
pagination:
- name: single_page
  type: fake_page
  request: {}
  response: {result: {type: array, items: {}, x-stainless-pagination-property: {purpose: items}}}
resources:
  shelves:
    methods:
      items: {endpoint: get /items, paginated: single_page}
      mode: get /mode
"""
    resource = _generate(spec, config).files["src/shelf/resources/shelves.py"]

    # mypy takes neither an `allOf` that merges into a union nor a literal of several values as a class, so each is passed through `cast`, the literal inside its envelope and cast back to the type the method returns.
    assert "            model=cast(Any, ShelfItemsResponse),\n" in resource
    assert "        return cast(\n            Optional[ShelfModeResponse],\n            self._get(\n" in resource
    assert (
        "                cast_to=cast(Any, ResultWrapper[Optional[ShelfModeResponse]]),\n            ),\n        )\n"
        in resource
    )


def test_api_tests_name_the_properties_of_an_allof_of_one_reference_as_its_class_does() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shop, version: 1.0.0}
components:
  schemas:
    Age:
      type: object
      required: [maxAge]
      properties: {maxAge: {type: integer}}
paths:
  /rules:
    post:
      requestBody:
        content:
          application/json:
            schema:
              type: object
              properties:
                abort:
                  type: object
                  properties:
                    condition: {allOf: [{$ref: '#/components/schemas/Age'}], description: The condition.}
      responses: {'204': {description: none}}
"""
    config = b"organization: {name: shop}\nresources: {rules: {methods: {create: post /rules}}}\n"
    files = _generate(spec, config).files
    params = files["src/shop/types/rule_create_params.py"]
    tests = files["tests/api_resources/test_rules.py"]

    # The `allOf` is typed as the class of its one part, whose field `max_age` the example names.
    assert '    max_age: Required[Annotated[int, PropertyInfo(alias="maxAge")]]\n' in params
    assert 'abort={"condition": {"max_age": 0}},\n' in tests


def test_a_python_model_that_a_schema_types_only_by_its_keywords_keeps_a_value_of_any_other_type() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
components:
  schemas:
    Loose: {properties: {kind: {type: string}, a: {type: string}}}
    Typed: {type: object, properties: {kind: {type: string}, b: {type: integer}}}
    Both: {allOf: [{$ref: '#/components/schemas/Loose'}, {properties: {c: {type: boolean}}}]}
    Mixed: {allOf: [{$ref: '#/components/schemas/Typed'}, {properties: {c: {type: boolean}}}]}
    Pick:
      oneOf: [{$ref: '#/components/schemas/Loose'}, {$ref: '#/components/schemas/Typed'}]
      discriminator: {propertyName: kind, mapping: {l: '#/components/schemas/Loose', t: '#/components/schemas/Typed'}}
    NullOnly: {type: 'null', properties: {a: {type: string}}}
paths:
  /x:
    get:
      responses:
        '200':
          description: ok
          content:
            application/json:
              schema:
                type: object
                properties:
                  loose: {$ref: '#/components/schemas/Loose'}
                  typed: {$ref: '#/components/schemas/Typed'}
                  both: {$ref: '#/components/schemas/Both'}
                  mixed: {$ref: '#/components/schemas/Mixed'}
                  pick: {$ref: '#/components/schemas/Pick'}
                  null_only: {$ref: '#/components/schemas/NullOnly'}
                  list: {items: {type: integer}}
                  map: {properties: {}, additionalProperties: {type: string}}
                  typed_union: {type: object, oneOf: [{title: InA, properties: {a: {type: string}}}, {$ref: '#/components/schemas/Loose'}]}
                  based_union: {allOf: [{$ref: '#/components/schemas/Typed'}], anyOf: [{title: InB, properties: {b: {type: string}}}]}
                  loose_union: {oneOf: [{title: InC, properties: {c: {type: string}}}, {title: InD, properties: {d: {type: integer}}}]}
                  nested: {allOf: [{type: object}, {oneOf: [{title: InE, properties: {e: {type: string}}}, {title: InF, properties: {f: {type: string}}}]}]}
  /list:
    get:
      responses: {'200': {description: ok, content: {application/json: {schema: {items: {type: integer}}}}}}
"""
    config = b"""organization: {name: shelf}
resources:
  t:
    models: {loose: Loose, typed: Typed, both: Both, mixed: Mixed, pick: Pick}
    methods: {read: get /x, list: get /list}
"""
    files = _generate(spec, config).files
    read_response = files["src/shelf/types/t_read_response.py"]

    # JSON Schema allows a value of any type where a schema has no `type`, so a model, array, or map inferred from `properties` or `items` alone keeps one, and a schema that names its type does not. A model that extends another through `allOf` inherits whether it keeps one.
    assert "class Loose(InferredModel):" in files["src/shelf/types/loose.py"]
    assert "class Both(Loose):" in files["src/shelf/types/both.py"]
    assert "class Typed(BaseModel):" in files["src/shelf/types/typed.py"]
    assert "class Mixed(Typed):" in files["src/shelf/types/mixed.py"]

    # A field marks such a type, so that the value it keeps is serialized back as it is.
    assert "    loose: Optional[Inferred[Loose]] = None\n" in read_response
    assert "    typed: Optional[Typed] = None\n" in read_response
    assert "    both: Optional[Inferred[Both]] = None\n" in read_response
    assert "    mixed: Optional[Mixed] = None\n" in read_response
    assert "    list: Optional[Inferred[List[int]]] = None\n" in read_response
    assert "    map: Optional[Inferred[Dict[str, str]]] = None\n" in read_response
    assert "TListResponse: TypeAlias = Inferred[List[int]]\n" in files["src/shelf/types/t_list_response.py"]

    # The discriminator still names each variant by its class.
    assert (
        'Union[Inferred[Loose], Typed], PropertyInfo(discriminator="kind", mapping={"l": "Loose", "t": "Typed"})'
        in files["src/shelf/types/pick.py"]
    )

    # A variant must also meet its union, so one whose union, or a schema that contains it, names a type keeps no value of another type, whether it is declared in place or a `$ref` reaches it.
    assert "    typed_union: Optional[TypedUnion] = None\n" in read_response
    assert "TypedUnion: TypeAlias = Union[TypedUnionInA, Loose]\n" in read_response
    assert "class TypedUnionInA(BaseModel):" in read_response
    assert "class BasedUnion(BaseModel):" in read_response

    assert "    nested: Optional[Nested] = None\n" in read_response
    assert "Nested: TypeAlias = Union[NestedInE, NestedInF]\n" in read_response
    assert "class NestedInE(BaseModel):" in read_response
    assert "    loose_union: Union[Inferred[LooseUnionInC], Inferred[LooseUnionInD], None] = None\n" in read_response
    assert "class LooseUnionInC(InferredModel):" in read_response

    # A schema whose only type is `null` allows only `null`, whatever its other keywords.
    assert "    null_only: Optional[None] = None\n" in read_response


def test_python_tests_check_each_item_of_a_list_in_a_response() -> None:
    utils = _generate((FEATURES / "spec.yaml").read_bytes(), (FEATURES / "config.yaml").read_bytes()).files[
        "tests/utils.py"
    ]

    # `assert_type` checks nothing when it runs, so each item of a list or a sequence is checked as any other value of a response is.
    assert "assert_type" not in utils
    assert utils.count("assert_matches_type(inner_type, entry, path=[*path, str(index)])") == 2


def test_a_python_stream_parses_server_sent_events_as_the_html_standard_does(tmp_path: Path) -> None:
    source = _generate((FEATURES / "spec.yaml").read_bytes(), (FEATURES / "config.yaml").read_bytes()).files[
        "src/shelf/_streaming.py"
    ]
    wanted = ("ServerSentEvent", "_ends_event", "SSEDecoder")
    definitions = [node for node in ast.parse(source).body if getattr(node, "name", None) in wanted]
    header = "import json\nfrom typing import Any, Iterator, AsyncIterator\nfrom typing_extensions import override\n\n"

    # The decoder is run on its own, without the rest of the SDK, on chunks it reads one at a time, and each event is output with how many chunks had been read when it came.
    driver = (
        "import sys\n"
        "from ast import literal_eval\n"
        "for chunks in literal_eval(sys.stdin.read()):\n"
        "    num_read = [0]\n"
        "    def feed(chunks=chunks):\n"
        "        for chunk in chunks:\n"
        "            num_read[0] += 1\n"
        "            yield chunk\n"
        "    print([(event.event, event.data, num_read[0]) for event in SSEDecoder().iter_bytes(feed())])\n"
    )
    (tmp_path / "decoder.py").write_text(
        header + "\n\n".join(ast.unparse(node) for node in definitions) + "\n\n" + driver
    )
    streams = [
        # An event ends at its blank line, whatever line breaks end it and the line before it, so it is decoded before the next chunk.
        [b"data: a\n\r\n", b"data: b\n\n"],
        [b"data: a\r\r\n", b"data: b\r\r"],
        [b"data: a\r", b"\n\r", b"\n", b"data: b\n\n"],
        # A byte order mark that starts the stream is dropped, and a byte that is not UTF-8 is decoded as U+FFFD.
        [b"\xef\xbb\xbfdata: a\n\n"],
        [b"data: \xff\n\n"],
        # The id of an event is kept for the events after it, and does not make each blank line after it an event.
        [b"id: 1\ndata: a\n\n\n\n"],
    ]
    output = subprocess.run(
        [sys.executable, "decoder.py"], cwd=tmp_path, input=repr(streams), capture_output=True, text=True, check=True
    ).stdout

    assert [ast.literal_eval(line) for line in output.splitlines()] == [
        [(None, "a", 1), (None, "b", 2)],
        [(None, "a", 1), (None, "b", 2)],
        [(None, "a", 2), (None, "b", 4)],
        [(None, "a", 1)],
        [(None, "\ufffd", 1)],
        [(None, "a", 1)],
    ]


def test_a_request_names_an_enum_model_and_a_shared_one_has_a_copy_among_the_shared_parameters() -> None:
    spec = b"""
openapi: 3.1.0
info: {title: Shelf, version: '1'}
paths:
  /paints:
    post:
      requestBody: {content: {application/json: {schema: {type: object, properties: {color: {$ref: '#/components/schemas/Color'}, finish: {$ref: '#/components/schemas/Finish'}}}}}}
      responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {color: {$ref: '#/components/schemas/Color'}}}}}}}
components:
  schemas:
    Color: {type: string, enum: [red, blue]}
    Finish: {type: string, enum: [matte, gloss]}
"""
    config = b"""organization: {name: shelf}
targets:
  python: {package_name: shelf}
resources:
  $shared:
    models: {color: '#/components/schemas/Color'}
  paints:
    models: {finish: '#/components/schemas/Finish'}
    methods: {create: 'post /paints'}
"""
    files = _generate(spec, config).files
    params = files["src/shelf/types/paint_create_params.py"]

    assert "from .finish import Finish\nfrom .shared.color import Color\n" in params
    assert "    color: Color\n\n    finish: Finish\n" in params
    assert 'Color: TypeAlias = Literal["red", "blue"]' in files["src/shelf/types/shared_params/color.py"]
    assert "src/shelf/types/finish_param.py" not in files

    # The shared folders only name their modules' types, without the future import every other folder of `types` has.
    assert files["src/shelf/types/shared_params/__init__.py"].endswith("\n\nfrom .color import Color as Color\n")
    assert "__future__" not in files["src/shelf/types/shared/__init__.py"]
    assert "from __future__ import annotations" in files["src/shelf/types/__init__.py"]


def test_a_model_with_the_name_of_a_folder_of_types_beside_it_is_a_module_inside_that_folder(tmp_path: Path) -> None:
    spec = b"""
openapi: 3.1.0
info: {title: Shelf, version: '1'}
paths:
  /zones/dnssec:
    get:
      responses: {'200': {description: ok, content: {application/json: {schema: {$ref: '#/components/schemas/Dnssec'}}}}}
  /zones/dnssec/keys:
    get:
      responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {id: {type: string}}}}}}}
components:
  schemas:
    Dnssec: {type: object, properties: {status: {type: string}}}
"""
    config = b"""organization: {name: shelf}
targets:
  python: {package_name: shelf}
resources:
  zones:
    subresources:
      dnssec:
        models: {dnssec: '#/components/schemas/Dnssec'}
        methods: {get: 'get /zones/dnssec'}
        subresources:
          keys:
            methods: {list: 'get /zones/dnssec/keys'}
"""
    files = _generate(spec, config).files
    types = {path: text for path, text in files.items() if path.startswith("src/shelf/types/")}

    # The types of `zones.dnssec.keys` are a package named `dnssec`, so the model of that name is a module inside it.
    assert "src/shelf/types/zones/dnssec.py" not in types
    assert "class Dnssec(BaseModel):" in types["src/shelf/types/zones/dnssec/dnssec.py"]
    assert "from .dnssec import Dnssec as Dnssec\n" in types["src/shelf/types/zones/dnssec/__init__.py"]
    assert "from .dnssec import Dnssec as Dnssec\n" in types["src/shelf/types/zones/__init__.py"]

    # Each module of `types` is replaced by one that defines its classes, so that the packages import without the SDK's dependencies.
    for path, text in types.items():
        target = tmp_path / path.removeprefix("src/")
        target.parent.mkdir(parents=True, exist_ok=True)
        classes = [node.name for node in ast.parse(text).body if isinstance(node, ast.ClassDef)]
        stand_in = text

        if not path.endswith("__init__.py"):
            stand_in = "".join(f"class {name}: ...\n" for name in classes)

        target.write_text(stand_in)

    (tmp_path / "shelf" / "__init__.py").write_text("")
    script = (
        "from shelf.types.zones import Dnssec\n"
        "from shelf.types.zones.dnssec import Dnssec as Nested\n"
        "print(Dnssec is Nested, Dnssec.__module__)\n"
    )
    output = subprocess.run(
        [sys.executable, "-c", script], cwd=tmp_path, capture_output=True, text=True, check=True
    ).stdout

    assert output.splitlines() == ["True shelf.types.zones.dnssec.dnssec"]


def test_a_property_that_starts_with_a_digit_is_a_field_pydantic_does_not_take_as_private() -> None:
    spec = b"""
openapi: 3.1.0
info: {title: Shelf, version: '1'}
paths:
  /codes:
    post:
      requestBody: {content: {application/json: {schema: {type: object, properties: {'1000': {type: string}}}}}}
      responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {'1': {type: string}, 24h: {type: string}}}}}}}
"""
    config = b"""organization: {name: shelf}
targets:
  python: {package_name: shelf}
resources:
  codes:
    methods: {create: 'post /codes'}
"""
    files = _generate(spec, config).files
    response = files["src/shelf/types/code_create_response.py"]

    # Pydantic takes a field whose name starts with an underscore as private, which a parameters dictionary does not.
    assert '    api_1: Optional[str] = FieldInfo(alias="1", default=None)\n' in response
    assert '    api_24h: Optional[str] = FieldInfo(alias="24h", default=None)\n' in response
    assert '    _1000: Annotated[str, PropertyInfo(alias="1000")]\n' in files["src/shelf/types/code_create_params.py"]


# endregion
