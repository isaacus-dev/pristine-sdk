"""The Python target, which produces every file of a Python SDK from the OpenAPI spec and the config."""

from __future__ import annotations

import re
import ast
import math
import heapq
import shlex
import keyword
import builtins
import tempfile
import functools
import itertools
import subprocess

from typing import cast, TypedDict
from urllib import parse
from pathlib import Path
from collections import Counter

from pristine_sdk.spec import (
    _Api,
    _ext,
    _Date,
    _kind,
    _Node,
    _Spec,
    _text,
    _array,
    _cycles,
    _Socket,
    _Target,
    _is_json,
    _mapping,
    _Retries,
    _strings,
    _Webhook,
    _DateTime,
    _Endpoint,
    _mappings,
    _Resource,
    _types_of,
    _variants,
    _json_text,
    _sole_part,
    _SpecError,
    _Streaming,
    _Diagnostic,
    _map_values,
    _names_type,
    _set_header,
    _enum_values,
    _is_nullable,
    _scheme_kind,
    _merge_all_of,
    _pointer_join,
    _keyword_order,
    _literal_union,
    _tuple_lengths,
    _type_inferred,
    _document_schema,
    _constrained_part,
    _discriminator_mapping,
    _PYTHON_CLIENT_MEMBERS,
    _refuse_helper_clashes,
)
from pristine_sdk.merge import _is_safe_path

import jinja2
import orjson
import msgspec

# region ### Names ###
_HEADER = "# File generated from our OpenAPI spec by Pristine SDK. See CONTRIBUTING.md for details.\n"
"""The first line of every Python file the target produces."""

_SCALARS = {"string": "str", "integer": "int", "number": "float", "boolean": "bool", "null": "None"}
"""The Python type of each scalar JSON type."""

_TEMPLATES = jinja2.Environment(
    loader=jinja2.FileSystemLoader(Path(__file__).parent / "templates" / "python"),
    keep_trailing_newline=True,
    trim_blocks=True,
    lstrip_blocks=True,
    undefined=jinja2.StrictUndefined,
    autoescape=False,
)
"""The templates of the files that depend on the OpenAPI document."""

_FILES = jinja2.Environment(
    loader=jinja2.FileSystemLoader(Path(__file__).parent / "templates" / "python" / "files"),
    keep_trailing_newline=True,
    undefined=jinja2.StrictUndefined,
    autoescape=False,
    variable_start_string="@{",
    variable_end_string="}@",
    block_start_string="@%",
    block_end_string="%@",
    comment_start_string="@#",
    comment_end_string="#@",
)
"""The templates of the files that contain the SDK's own machinery, which use `@{ }@` so that the `{{ }}` of workflows and code stays literal."""

_KEYWORDS = frozenset(keyword.kwlist)
"""The keywords of Python, which no name can be."""

_RESERVED = _KEYWORDS | {
    "self",
    "cls",
    "extra_headers",
    "extra_query",
    "extra_body",
    "timeout",
    "body",
    "client",
}
"""Names an argument or property cannot have unchanged, which gain a trailing underscore."""

_MODEL_ATTRIBUTES = frozenset(
    {
        "Config",
        "construct",
        "copy",
        "dict",
        "from_orm",
        "json",
        "model_computed_fields",
        "model_config",
        "model_construct",
        "model_copy",
        "model_dump",
        "model_dump_json",
        "model_extra",
        "model_fields",
        "model_fields_set",
        "model_json_schema",
        "model_parametrized_name",
        "model_post_init",
        "model_rebuild",
        "model_validate",
        "model_validate_json",
        "model_validate_strings",
        "parse_file",
        "parse_obj",
        "parse_raw",
        "schema",
        "schema_json",
        "to_dict",
        "to_json",
        "update_forward_refs",
        "validate",
    }
)
"""The attributes every model has, from Pydantic 1 and 2 and the SDK's own `BaseModel`, which a field of the same name would hide."""

_TYPES_NAMES = frozenset(
    {
        "Annotated",
        "Any",
        "BaseModel",
        "Dict",
        "EagerIterable",
        "False",
        "FieldInfo",
        "FileTypes",
        "Inferred",
        "InferredModel",
        "Iterable",
        "List",
        "Literal",
        "Mapping",
        "None",
        "Optional",
        "PropertyInfo",
        "Required",
        "SequenceNotStr",
        "True",
        "TypeAlias",
        "TypedDict",
        "Union",
    }
)
"""The names a module of the `types` package binds besides its own types, which a class of the same name would hide."""

_PAGE_ATTRIBUTES = _MODEL_ATTRIBUTES | {"build", "get_next_page", "has_next_page", "iter_pages", "next_page_info"}
"""The attributes every page has, those of every model and the methods of a page, which a field of the same name would hide."""

_SDK_NAMES = frozenset(
    {
        "Annotated",
        "Any",
        "AnyMapping",
        "APIConnectionError",
        "APIError",
        "APIResponse",
        "APIResponseValidationError",
        "APIStatusError",
        "APITimeoutError",
        "AsyncAPIClient",
        "AsyncAPIResource",
        "AsyncAPIResponse",
        "AsyncBinaryAPIResponse",
        "AsyncBinaryTypes",
        "AsyncIterator",
        "AsyncJSONLStream",
        "AsyncPaginator",
        "AsyncReconnectingHandler",
        "AsyncStream",
        "AsyncStreamedBinaryAPIResponse",
        "AsyncWebSocketConnection",
        "BaseAPIResponse",
        "BaseAsyncPage",
        "BaseModel",
        "BasePage",
        "BaseSyncPage",
        "BinaryAPIResponse",
        "BinaryTypes",
        "Body",
        "Decimal",
        "Dict",
        "EagerIterable",
        "Encoding",
        "FieldInfo",
        "FileContent",
        "FileTypes",
        "FinalRequestOptions",
        "FormBody",
        "Generator",
        "Generic",
        "GenericModel",
        "Headers",
        "HeadersLike",
        "HttpxRequestFiles",
        "HttpxSendArgs",
        "Iterable",
        "Iterator",
        "JSONLStream",
        "List",
        "Literal",
        "Mapping",
        "ModelBuilderProtocol",
        "NoneType",
        "NotGiven",
        "Omit",
        "Optional",
        "PageInfo",
        "PostParser",
        "PrivateAttr",
        "PropertyInfo",
        "ProxiesTypes",
        "Query",
        "Querystring",
        "ReconnectingHandler",
        "RequestFiles",
        "RequestOptions",
        "Required",
        "Response",
        "ResponseT",
        "SSEBytesDecoder",
        "SSEDecoder",
        "Self",
        "Sequence",
        "SequenceNotStr",
        "Stream",
        "StreamedBinaryAPIResponse",
        "SyncAPIClient",
        "SyncAPIResource",
        "Timeout",
        "TracebackType",
        "Transport",
        "Tuple",
        "Type",
        "TypeAlias",
        "TypeVar",
        "TypedDict",
        "Union",
        "WebSocketConnection",
    }
)
"""The classes and types the SDK's own code imports into the modules of types and resources and the client's module, which a model of the same name would hide."""

_ARGUMENT = "__argument"
"""The start of the name each argument has while a method is written to learn the names it uses besides its arguments. No name of the API becomes a name that starts with two underscores and does not end with two."""

_CLIENT_NAMES = _PYTHON_CLIENT_MEMBERS | frozenset(
    {
        "ValueError",
        "ENVIRONMENTS",
        "NotGiven",
        "__aenter__",
        "__aexit__",
        "__class__",
        "__enter__",
        "__exit__",
        "__init__",
        "__version__",
        "_added_default_headers",
        "_auth_headers",
        "_auth_query",
        "_base_url",
        "_build_headers",
        "_build_request",
        "_calculate_retry_timeout",
        "_client",
        "_custom_auth",
        "_custom_headers",
        "_custom_query",
        "_default_stream_cls",
        "_enforce_trailing_slash",
        "_environment",
        "_extra_kwargs",
        "_idempotency_header",
        "_idempotency_key",
        "_make_sse_decoder",
        "_make_status_error",
        "_make_status_error_from_response",
        "_maybe_override_cast_to",
        "_parse_retry_after_header",
        "_platform",
        "_prepare_options",
        "_prepare_request",
        "_prepare_url",
        "_prepared_urls",
        "_process_response",
        "_process_response_data",
        "_request_api_list",
        "_serialize_multipartform",
        "_should_retry",
        "_should_stream_response_body",
        "_sleep_for_retry",
        "_strict_response_validation",
        "_validate_headers",
        "_version",
        "async_to_raw_response_wrapper",
        "async_to_streamed_response_wrapper",
        "cast",
        "client",
        "dict",
        "environment",
        "headers",
        "http_client",
        "is_given",
        "is_mapping_t",
        "isinstance",
        "os",
        "params",
        "self",
        "set_default_headers",
        "set_default_query",
        "str",
        "super",
        "to_raw_response_wrapper",
        "to_streamed_response_wrapper",
    }
)
"""The members of the client's classes and their bases; the parameters of the client's constructor and `copy`, and the outer names their bodies use; and the variables `copy` binds before it passes the options on. A client option of one of these names would replace it."""

_REQUEST_OPTIONS = ("extra_headers", "extra_query", "extra_body", "timeout", "idempotency_key")
"""The options every method takes besides its arguments."""

_HELPER_ARGUMENTS = {
    "get": frozenset({"stream"}),
    "post": frozenset({"body", "content", "files", "stream"}),
    "patch": frozenset({"body", "content", "files"}),
    "put": frozenset({"body", "content", "files"}),
    "delete": frozenset({"body", "content"}),
    "query": frozenset({"body", "content", "stream"}),
}
"""What the base client's method for each HTTP method takes besides a path, request options, and a type to cast to. A method for HEAD or OPTIONS takes what the method for QUERY takes."""


def _numbered(base: str, module: _Module) -> str:
    """Return a name for a class or type alias of a module from the name its path forms. It is the name itself, or the name with its next number where the module has the name or imports a type of it, as two paths such as `foo_bar` and `foo.bar` can join to the same name."""

    number = module.taken.get(base, 1)
    name = base if number == 1 else f"{base}{number}"

    while name in module.taken or (name in module.imported and name not in module.outside):
        number += 1
        name = f"{base}{number}"

    if base in module.taken:
        module.taken[base] = number + 1

    return name


def _signature_type(annotation: str) -> str:
    """Return the type of a parameter as a method's signature takes it, with a date's annotation for serializing left out."""

    return re.sub(
        r"Annotated\[(Union\[str, (?:date|datetime)\]), PropertyInfo\(format=\"iso8601\"\)\]", r"\1", annotation
    )


def _identifier(name: str, *, reserved: frozenset[str] = _RESERVED) -> str:
    """Return a Python identifier for a name of the API, such as `from_` for `from`, `foo_bar` for `foo-bar`, `type` for `@type`, and `ids` for `ids[]`, with a trailing underscore where it is one of `reserved`."""

    cleaned = re.sub(r"\W+", "_", re.sub(r"^\W+|\W+$", "", name)) or "_"

    if cleaned[:1].isdigit():
        cleaned = "_" + cleaned

    # Python renames a name with two leading underscores and no two trailing ones inside a class, as `__secret` becomes `_Things__secret`, so the name keeps one.
    if cleaned.startswith("__") and not cleaned.endswith("__"):
        cleaned = "_" + cleaned.lstrip("_")

    return cleaned + "_" if cleaned in reserved else cleaned


_FROM_IMPORT = re.compile(r"^from (\S+) import (.+)$")
"""An import statement of names from a module."""

_TYPE_NAME = re.compile(r"\"(?:[^\"\\]|\\.)*\"|'(?:[^'\\]|\\.)*'|(?<![\w.])[A-Za-z_]\w*(?!\w)(?!\s*=)")
"""A name in a Python type, or a string, which contains no name; a keyword argument's name, such as `alias` in `PropertyInfo(alias=...)`, is not matched."""


_LEARN_METHOD = _TEMPLATES.from_string(
    '{% import "macros.jinja" as macros %}class _Method:\n{% for sync in [true, false] %}{% for on_client in [false, true] %}{{ macros.define(m, sync, on_client=on_client) }}\n{% endfor %}{% endfor %}'
)
"""The methods of an endpoint on its resource and on the client, sync and async, in a class of their own."""


@functools.cache
def _socket_names() -> tuple[frozenset[str], frozenset[str]]:
    """Return the names a websocket method, and a helper that sends a client event, take, bind, or use in their bodies besides their arguments, learned by writing each with every part it may have."""

    path, query = f"{_ARGUMENT}0", f"{_ARGUMENT}1"
    socket = {
        "name": "connect",
        "cls": "Connection",
        "route": "/{" + path + "}",
        "path_args": [path],
        "query": [query],
        "params": "Params",
        "signature": [f"{path}: str,", f"{query}: str | Omit = omit,"],
        "docs": [],
        "server": "Server",
        "client_event": "ClientEvent",
        "discriminator": "type",
        "auth_headers": "{}",
        "auth_query": "{}",
        "auth_flow": "None",
        "doc": None,
    }
    helper = {
        "name": "send_event",
        "value": '"event"',
        "discriminator": "type",
        "signature": [f"{query}: str | Omit = omit,"],
        "fields": [("field", query)],
        "doc": None,
    }
    learn = '{% import "macros.jinja" as macros %}class _Methods:\n{% for sync in [true, false] %}'
    connect = _TEMPLATES.from_string(learn + "{{ macros.connect(s, sync) }}\n{% endfor %}").render(s=socket)
    send = _TEMPLATES.from_string(
        learn + "{{ macros.send(helper, sync, true) }}\n{{ macros.send(helper, sync, false) }}\n{% endfor %}"
    ).render(helper=helper)

    return frozenset(_names_used(connect)), frozenset(_names_used(send))


def _names_used(source: str) -> set[str]:
    """Return the names the functions of the Python `source` take, bind, or use in their bodies, besides those of the arguments a method is written with to learn them. Annotations and defaults are left out, as Python evaluates them outside the function."""

    names: set[str] = set()

    for function in ast.walk(ast.parse(source)):
        if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            arguments = function.args
            names |= {arg.arg for arg in [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs]}
            names |= {
                node.id for statement in function.body for node in ast.walk(statement) if isinstance(node, ast.Name)
            }

    return {name for name in names if not name.startswith(_ARGUMENT)}


def _named_apart(names: list[str], taken: set[str]) -> list[str]:
    """Return the names with a trailing underscore added to each until it is none of `taken` and no name before it."""

    named: list[str] = []

    for name in names:
        while name in taken:
            name += "_"

        taken.add(name)
        named.append(name)

    return named


def _unbound(source: str, bound: set[str], renamed: set[str]) -> str:
    """Return a type or default of a field with each name of `bound`, the names the fields of its class bind, with an underscore put before it, and add each such name to `renamed`."""

    parts: list[str] = []
    end = 0

    for match in _TYPE_NAME.finditer(source):
        if match[0] in bound:
            parts.append(source[end : match.start()] + "_" + match[0])
            end = match.end()
            renamed.add(match[0])

    return "".join(parts) + source[end:]


def _page_declarations(fields: list[tuple[str, str, str]], renamed: set[str]) -> list[str]:
    """Return the declaration of each field of a page or of an object inside one, from its name, its property, and its type, naming by an alias each type that a field binds, and adding that type to `renamed`."""

    declared: list[tuple[str, str, str]] = []

    for field, name, annotation in fields:
        optional = annotation.startswith("Optional[")
        value = " = None" if optional else ""

        if field != name:
            value = f" = FieldInfo(alias={_literal(name)}{', default=None' if optional else ''})"

        declared.append((field, annotation, value))

    # A field binds its name for the types that come after it, as a model's does.
    bound = {field for field, _, _ in declared}

    return [
        f"{field}: {_unbound(annotation, bound, renamed)}{_unbound(value, bound, renamed)}"
        for field, annotation, value in declared
    ]


def _alias_import(name: str, imports: set[str], *, cls: str) -> str:
    """Return the statement that imports a type or builtin under its name with an underscore before it, from where `imports` import it."""

    if name in dir(builtins):
        return f"from builtins import {name} as _{name}"

    for line in sorted(imports):
        match = _FROM_IMPORT.match(line)

        if match is None:
            continue

        for entry in match[2].split(","):
            original, _, alias = entry.strip().partition(" as ")

            if (alias or original) == name:
                return f"from {match[1]} import {original} as _{name}"

    raise _SpecError(
        "Model/GeneratedNameClash",
        f"The class {cls} has a field named {name}, the name of a class of its own module that it uses; rename the property with the `naming` extension.",
    )


def _clashing_import(imports: set[str], *, own: list[str]) -> str | None:
    """Return a name that two import statements, or an import statement and one of `own`, the classes of the module, bind to different things, or `None` where there is none."""

    bound = dict.fromkeys(own, "")

    for line in sorted(imports):
        match = _FROM_IMPORT.match(line)

        if match is None:
            continue

        for entry in match[2].split(","):
            original, _, alias = entry.strip().partition(" as ")

            if bound.setdefault(alias or original, f"{match[1]}.{original}") != f"{match[1]}.{original}":
                return alias or original

    return None


_LOWER_THEN_UPPER = re.compile(r"([a-z\d])([A-Z])")
"""A lowercase letter or digit before a capital, where a word of a camel-case name ends."""

_INITIALISM_THEN_WORD = re.compile(r"([A-Z]+)([A-Z][a-z])")
"""An initialism before a capitalized word, as `HTTPStatus` has."""


def _property_name(name: str, *, model: bool = False) -> str:
    """Return the Python name of a property or parameter of the API: an identifier in snake case, with each digit kept with the word before it, as `s3_force_path_style` for `s3ForcePathStyle`. A name with leading underscores, which Pydantic would take as private and Python may mangle, starts with `api_` in a model and with one underscore elsewhere, as `api_typename` and `_typename` for `__typename`. So does a name that starts with a digit, as `api_1000` and `_1000` for `1000`."""

    snake = _LOWER_THEN_UPPER.sub(r"\1_\2", _INITIALISM_THEN_WORD.sub(r"\1_\2", name.strip("_"))).lower()

    # A field of a model is an attribute, not an argument, so it may be named as an argument of a method is not, as `body` and `self` are.
    reserved = _KEYWORDS if model else _RESERVED

    if (name.startswith("_") or snake[:1].isdigit()) and snake:
        return _identifier(("api_" if model else "_") + snake, reserved=reserved)

    return _identifier(snake or name, reserved=reserved)


def _field_name(name: str, *, hidden: frozenset[str] = _MODEL_ATTRIBUTES) -> str:
    """Return the name of the field of a model for a property: its Python name, which Pydantic takes as a field. A name that is one of `hidden`, the attributes of the model, which the field would hide, gets a trailing underscore, as `json_` for `json`."""

    python = _property_name(name, model=True)

    return python + "_" if python in hidden else python


_EXAMPLE_NAMES = frozenset(
    {
        "client",
        "async_client",
        "response",
        "respx_mock",
        "os",
        "cast",
        "httpx",
        "pytest",
        "base_url",
        "assert_matches_type",
        "asyncio",
        "main",
        "print",
        "page",
        "first_page",
    }
)
"""The names that the README and test templates use themselves, which a variable they keep a response in must not shadow."""


def _example_variable(name: str, *, client: str) -> str:
    """Return the variable an example or test keeps a response in, named after its type or resource, such as `class_` for `class`, and `object_` and `list_` for the types `object` and `list`, which the tests may name. Where that names a client or something else the example uses, it is `result`."""

    variable = _identifier(name, reserved=_RESERVED | {"object", "list"})

    return "result" if variable == client or variable in _EXAMPLE_NAMES else variable


# endregion


# region ### Docstrings and literals ###
_WORD = re.compile(r"(?:\[[^\]\n]*\]\([^)\s]*\)|\S)+")
"""A word of a paragraph, keeping a Markdown link whole."""

_MARKER = re.compile(r">|(?:[*+-]|#{1,6}|\d+[).])$")
"""A word that would turn a line into a quotation, list item, or heading if it started one."""


_ITEM = re.compile(r"( *)([*+-]|(\d{1,9})[.)])( +)(?=\S)")
"""The start of a line that begins an item of a Markdown list: its indent, its marker, the number of an ordered item, and the spaces before its text."""


def _fill(paragraph: str, width: int = 80) -> list[str]:
    """Wrap a paragraph at `width` characters, never splitting a link and never starting a line with a list or heading marker."""

    units: list[str] = []

    for match in _WORD.finditer(paragraph):
        word = match.group()

        if units and _MARKER.match(word):
            units[-1] += " " + word

        else:
            units.append(word)

    lines: list[str] = []

    for unit in units:
        if lines and len(lines[-1]) + 1 + len(unit) <= width:
            lines[-1] += " " + unit

        else:
            lines.append(unit)

    return lines


_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
"""A control character other than a tab or a line feed, which documentation shows as its escape."""


def _escaped(text: str) -> str:
    """Return text as it can appear inside a docstring: with each backslash doubled, each carriage return a line feed, each other control character but a tab its escape, and each run of three quotes escaped, which would end the docstring early."""

    # A carriage return ends a line, as CommonMark has it, and Python source cannot contain a null byte, so the docstring keeps each other control character as its escape.
    text = text.strip().replace("\r\n", "\n").replace("\r", "\n").replace("\\", "\\\\").replace('"""', '\\"\\"\\"')

    return _CONTROL.sub(lambda match: f"\\x{ord(match[0]):02x}", text)


def _closed(text: str) -> str:
    """Return escaped text with its final quote escaped, which would join the closing quotes of a docstring that directly follows it."""

    before = text[:-1]

    # A final quote is escaped already where an odd number of backslashes comes before it.
    if text.endswith('"') and (len(before) - len(before.rstrip("\\"))) % 2 == 0:
        return before + '\\"'

    return text


_SENTENCE_END = re.compile(r"[.!?](?= +[^\sa-z])")
"""The end of a sentence that more text follows, which does not go on in lowercase as an abbreviation would."""


def _summary(paragraph: str) -> tuple[str, str] | None:
    """Return the first sentence of a paragraph and the rest of it, where the sentence ends on the first line the paragraph wraps to and more text follows it, or `None` otherwise."""

    # A sentence of a list is part of its item.
    if _list_start(paragraph.split("\n")) is not None:
        return None

    end = _SENTENCE_END.search(paragraph)
    lines = _fill(paragraph)

    if end is None or not lines or len(" ".join(paragraph[: end.end()].split())) > len(lines[0]):
        return None

    return paragraph[: end.end()].strip(), paragraph[end.end() :].strip()


def _admits_text(spec: _Spec, node: _Node) -> bool:
    """Return whether a schema allows a string other than an enum's, directly or as a variant of a union."""

    seen: set[str] = set()
    stack = [node]

    # A union may name itself among its variants, so each one is looked at once.
    while stack:
        current = stack.pop()

        if current.pointer in seen:
            continue

        seen.add(current.pointer)
        kind = _kind(spec, current)

        # An `allOf` counts as the schema it is typed by.
        if kind == "allof":
            merged = _merge_all_of(spec, current)
            current = _sole_part(spec, current) or (
                merged if merged is not current else _constrained_part(spec, current)
            )
            kind = _kind(spec, current)

        if kind == "string":
            return True

        if kind in ("union", "single"):
            if "oneOf" in current.schema or "anyOf" in current.schema:
                stack += _variants(spec, current)

            elif "string" in _types_of(current.schema):
                return True

    return False


def _list_start(lines: list[str]) -> int | None:
    """Return the index of the line of a paragraph where a Markdown list begins, as CommonMark defines one, or `None` where none does. Its first item is indented at most three spaces, and an ordered one that interrupts text is numbered 1."""

    for index, line in enumerate(lines):
        match = _ITEM.match(line)

        if match and len(match[1]) <= 3 and (index == 0 or match[3] is None or int(match[3]) == 1):
            return index

    return None


def _list(lines: list[str]) -> list[str]:
    """Return the lines of a Markdown list, wrapped. Each item starts with a hyphen for a bullet or with its number, its later lines indented under its text, and each item nested in another indented under the text of that one. A line that begins no item goes on the item before it."""

    items: list[tuple[int, str, str]] = []
    columns: list[int] = []

    # An item is nested in each open item whose text it begins at or past.
    for line in lines:
        match = _ITEM.match(line)

        if match is None:
            depth, marker, text = items[-1]
            items[-1] = (depth, marker, f"{text} {line.strip()}")
            continue

        indent = len(match[1])

        while columns and indent < columns[-1]:
            columns.pop()

        spaces = len(match[4]) if len(match[4]) <= 4 else 1
        items.append((len(columns), match[2] if match[3] else "-", line[match.end() :]))
        columns.append(indent + len(match[2]) + spaces)

    wrapped: list[str] = []
    starts = [0]

    for depth, marker, text in items:
        del starts[depth + 1 :]
        indent = starts[depth]
        starts.append(indent + len(marker) + 1)
        filled = _fill(text, width=80 - starts[-1])
        wrapped += [" " * indent + marker + " " + filled[0], *(" " * starts[-1] + rest for rest in filled[1:])]

    return wrapped


def _paragraphs(text: str) -> list[list[str]]:
    """Split text into paragraphs, and wrap each one. A Markdown list is a paragraph of its own, apart from the text before it."""

    blocks: list[list[str]] = []

    for paragraph in text.strip().split("\n\n"):
        lines = paragraph.split("\n")
        start = _list_start(lines)

        if start is None:
            blocks.append(_fill(paragraph))
            continue

        if start:
            blocks.append(_fill("\n".join(lines[:start])))

        blocks.append(_list(lines[start:]))

    return blocks


def _arg_doc(name: str, description: str) -> str:
    """Return the entry of an argument in the `Args:` section of a method's docstring, with its later lines indented under its name."""

    blocks = _paragraphs(_escaped(description))
    blocks[0][0] = f"{name}: {blocks[0][0]}"

    return "\n\n".join(
        "\n".join(
            ("          " if index == 0 and block is blocks[0] else "              ") + text
            for index, text in enumerate(block)
        )
        for block in blocks
    )


def _docstring(text: str, indent: str, *, wrap: bool = True) -> str:
    """Return a docstring with the provided indent, wrapping its paragraphs unless `wrap` is false. A docstring of several lines whose first sentence ends on its first line has that sentence as a paragraph of its own."""

    escaped = _escaped(text)
    wrapped = _paragraphs(escaped)

    if len(wrapped) == 1 and len(wrapped[0]) == 1 and len(wrapped[0][0]) < 80:
        return f'{indent}"""{_closed(wrapped[0][0])}"""'

    first, rest = escaped.split("\n\n", 1) if "\n\n" in escaped else (escaped, "")

    if (split := _summary(first)) is not None:
        escaped = "\n\n".join(part for part in (*split, rest) if part)
        wrapped = _paragraphs(escaped)

    blocks = wrapped if wrap else [paragraph.split("\n") for paragraph in escaped.split("\n\n")]
    body = "\n\n".join("\n".join(indent + line for line in block) for block in blocks)

    if len(wrapped) > 1 and len(wrapped[0]) == 1:
        return f'{indent}"""{body.lstrip()}\n{indent}"""'

    return f'{indent}"""\n{body}\n{indent}"""'


def _closing_bracket(text: str, start: int) -> int:
    """Return the index of the bracket that closes the one at `start` in a type, skipping the text of string literals, or -1 where none does."""

    depth = 0
    quote = ""

    for index in range(start, len(text)):
        char = text[index]

        if quote:
            quote = "" if char == quote and text[index - 1] != "\\" else quote

        elif char in "\"'":
            quote = char

        elif char == "[":
            depth += 1

        elif char == "]":
            depth -= 1

            if not depth:
                return index

    return -1


def _has_param_version(spec: _Spec, node: _Node) -> bool:
    """Return whether a model has a parameters version, as one whose values contain others has: an object, a union, a map, an array, or an `allOf` that merges into one of them. A request sends such a value as dictionaries and lists, where a response returns it as models. An `allOf` whose parts cannot be merged is typed as its first part, so it has one where that part does."""

    kind = _kind(spec, node)

    if kind != "allof":
        return kind in ("object", "union", "map", "array")

    merged = _merge_all_of(spec, node)
    parts = _array(node.schema.get("allOf"))

    if merged is node and parts:
        return _has_param_version(spec, spec.node(parts[0], _pointer_join(node.pointer, "allOf", "0")))

    return _kind(spec, merged) in ("object", "allof", "union", "map", "array")


def _optional(annotation: str) -> str:
    """Return a type that also allows `None`: a union, or an annotated union, with `None` as its last member, such as `Union[str, datetime, None]`, and `Optional[...]` of any other type."""

    for prefix in ("Union[", "Annotated[Union["):
        if annotation.startswith(prefix):
            end = _closing_bracket(annotation, len(prefix) - 1)

            if end != -1 and (prefix == "Annotated[Union[" or end == len(annotation) - 1):
                return f"{annotation[:end]}, None{annotation[end:]}"

    return f"Optional[{annotation}]"


def _present(*options: tuple[str, bool]) -> str:
    """Return the condition that the client's options are set, from each option's attribute and whether it can be `None`. An option that cannot be `None` is left out, as a type checker reports its check as always true, so the condition is an empty string where none can be."""

    return " and ".join(f"self.{attribute} is not None" for attribute, nullable in options if nullable)


def _fstring_text(text: str) -> str:
    """Return text as it appears inside the quotes of an f-string, with its quotes, backslashes, and control characters escaped and its braces doubled."""

    return msgspec.json.encode(text).decode()[1:-1].replace("{", "{{").replace("}", "}}")


def _literal(value: object, *, dates: bool = False) -> str:
    """Return a JSON value as a Python expression for the formatter to lay out, with each date or date and time parsed from its text where `dates` is true. A dictionary of several keys has a key to a line, with the trailing comma that keeps it so, and other values are on one line, which the formatter spreads where it is too long."""

    if isinstance(value, dict):
        items = [
            f"{msgspec.json.encode(str(key)).decode()}: {_literal(item, dates=dates)}" for key, item in value.items()
        ]

        return "{" + "".join(items) + "}" if len(items) < 2 else "{\n" + "".join(f"{item},\n" for item in items) + "}"

    if isinstance(value, list):
        return "[" + ", ".join(_literal(item, dates=dates) for item in value) + "]"

    # A tuple of one item needs a comma after it, or the brackets only group the item.
    if isinstance(value, tuple):
        items = [_literal(item, dates=dates) for item in cast(tuple[object, ...], value)]

        return "(" + ", ".join(items) + ("," if len(items) == 1 else "") + ")"

    if dates and isinstance(value, _Date | _DateTime):
        parser = "parse_datetime" if isinstance(value, _DateTime) else "parse_date"

        return f"{parser}({msgspec.json.encode(str(value)).decode()})"

    if isinstance(value, str):
        return msgspec.json.encode(value).decode()

    # YAML can have a number that is infinite or not a number, whose `repr` is not a Python expression.
    if isinstance(value, float) and not math.isfinite(value):
        return f'float("{value}")'

    # A number with no fraction is an integer in JSON, so it is output as one, which a parameter typed `int` takes.
    if isinstance(value, float) and value.is_integer() and abs(value) < 2**53:
        return repr(int(value))

    return repr(value)


_TEMPLATES.filters["py"] = lambda value: _literal(str(value))
_TEMPLATES.filters["doc"] = _escaped
_TEMPLATES.filters["closed"] = _closed
_FILES.filters["py"] = lambda value: _literal(str(value))

_YAML_UNSAFE = r"\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u2028\u2029\ufeff\ufffe\uffff"
"""The characters that YAML forbids in a document, treats as a line break, or treats as a byte order mark, as the body of a regular expression's character class."""


def _shell_word(value: object) -> str:
    """Return a value's text as one word of a bash command in a YAML block scalar. Text without a tab, a line break, or a character YAML cannot contain is quoted by `shlex.quote`. Other text is quoted as `$'...'`, with each byte of such a character, and each `\\` and `'`, escaped, since a block scalar has no escapes of its own.

    Raises:
        ValueError: If the text has a NUL character, which no command argument can contain."""

    text = str(value)

    if "\0" in text:
        raise ValueError(f"The text {text!r} has a NUL character, which no command argument can contain.")

    if not re.search(rf"[\t\n\r{_YAML_UNSAFE}]", text):
        return shlex.quote(text)

    escaped = re.sub(
        rf"[\\'\t\n\r{_YAML_UNSAFE}]", lambda match: "".join(f"\\x{byte:02x}" for byte in match.group().encode()), text
    )

    return f"$'{escaped}'"


def _yaml_text(value: object) -> str:
    """Return a value's text as a YAML scalar. A name of letters, digits, `_`, `.`, `/`, and `-` that starts with a letter or `_` stays as it is, unless some YAML version takes it as a Boolean or `null`. Any other text is quoted as JSON, which YAML accepts too, with each character YAML cannot contain escaped as `\\u`."""

    text = str(value)
    plain = re.fullmatch(r"[A-Za-z_][\w./-]*", text, flags=re.ASCII) is not None
    keyword = text.lower() in ("true", "false", "yes", "no", "on", "off", "y", "n", "null")

    if plain and not keyword:
        return text

    return re.sub(f"[{_YAML_UNSAFE}]", lambda match: f"\\u{ord(match.group()):04x}", orjson.dumps(text).decode())


_FILES.filters["sh"] = _shell_word
_FILES.filters["yaml"] = _yaml_text

# A TOML basic string accepts JSON's escapes, but not a raw DEL.
_FILES.filters["toml"] = lambda value: msgspec.json.encode(str(value)).decode().replace("\x7f", "\\u007f")


# endregion


# region ### Generation ###
def _merged(overload_args: list[list[_Arg]]) -> list[_Arg]:
    """Return the arguments of the implementation of a method with overloads: each argument an overload takes, in the order the overloads first take them, typed as any of the types they assign it. An argument is required where every overload requires it, and sent with a default only where every overload takes it with that default."""

    merged: dict[tuple[str, str], _Arg] = {}
    kinds: dict[tuple[str, str], dict[str, None]] = {}
    defaults: dict[tuple[str, str], dict[str | None, None]] = {}
    requiring: Counter[tuple[str, str]] = Counter()
    taking: Counter[tuple[str, str]] = Counter()

    for args in overload_args:
        for arg in args:
            key = (arg.where, arg.api)
            first = merged.setdefault(key, msgspec.structs.replace(arg))
            kinds.setdefault(key, {})[arg.signature_type] = None
            defaults.setdefault(key, {})[arg.default] = None
            requiring[key] += arg.required
            taking[key] += 1

            first.nullable |= arg.nullable

    for key, arg in merged.items():
        arg.required = requiring[key] == len(overload_args)

        if len(kinds[key]) > 1:
            arg.signature_type = arg.item = " | ".join(kinds[key])

        if taking[key] < len(overload_args) or len(defaults[key]) > 1:
            arg.default = None

    return list(merged.values())


def _or_other(path: list[str]) -> list[str]:
    """Return a path to a file in a multipart body that ends in `<or>`, which marks that the value there may be another value than a file."""

    return path if path[-1:] == ["<or>"] else [*path, "<or>"]


def _union_members(annotation: str) -> list[str]:
    """Return the types a Python annotation of `Union[...]` joins, or the annotation alone where it is not such a union. A comma or bracket inside a quoted string, as a `Literal` value may have, is part of the type it is in."""

    if not annotation.startswith("Union[") or not annotation.endswith("]"):
        return [annotation]

    members: list[str] = []
    depth = 0
    quote = ""
    start = len("Union[")
    escaped = False

    for index in range(start, len(annotation) - 1):
        char = annotation[index]

        if escaped:
            escaped = False

        elif quote:
            escaped = char == "\\"
            quote = "" if char == quote else quote

        elif char in "\"'":
            quote = char

        elif char == "[":
            depth += 1

        elif char == "]":
            depth -= 1

            # The first bracket closes before the end, so the annotation is not a single union.
            if depth < 0:
                return [annotation]

        elif char == "," and depth == 0:
            members.append(annotation[start:index].strip())
            start = index + 1

    return [*members, annotation[start:-1].strip()]


def _pydantic_v1_none(item: str, module: _Module) -> str:
    """Return the annotation of the items of a list or the values of a map in a model, as `item` returns them, in the form Pydantic 1 needs. Pydantic 1 refuses `null` for an optional list or map whose items are of type `None`, though it takes `null` for one whose items are `Optional[Literal[None]]`, which allows the same values."""

    if item not in ("None", "Optional[None]") or not module.is_model:
        return item

    module.imports |= {"from typing import Optional", "from typing_extensions import Literal"}

    return "Optional[Literal[None]]"


class _Place(msgspec.Struct):
    """Where a type lives in the `types` package."""

    folder: tuple[str, ...]
    """The folders under `types`."""

    module: str
    """The name of the module."""

    cls: str
    """The name of the class or type alias."""


class _Module(msgspec.Struct):
    """A module of the `types` package being produced."""

    folder: tuple[str, ...]
    """The folders under `types`."""

    name: str
    """The name of the module."""

    is_model: bool
    """Whether the module contains response models, rather than request parameters."""

    imports: set[str] = set()
    """The import statements of the module."""

    classes: list[tuple[str, str]] = []
    """The name and source of each class, in the order they were finished."""

    order: list[str] = []
    """The names of the classes, in the order they were first met."""

    aliased: set[str] = set()
    """The names of the classes that a field of a class of the module has, which the module also binds with an underscore before them, after the class."""

    taken: dict[str, int] = {}
    """The names in `order`, each with the next number to try for a class named after it, so that a new class is numbered apart from them without trying each number again."""

    links: set[tuple[tuple[str, ...], str, str]] = set()
    """The folders and name of each module of the `types` package this module imports from, with the import statement."""

    imported: dict[str, tuple[tuple[str, ...], str, str]] = {}
    """The folders, module, and name of each type the module imports, by the name the module knows it by."""

    outside: set[str] = set()
    """The names in `imported` that only the resource module using this module's classes binds, which a class of this module may still have, as the resource refers to the class through its module."""

    open: dict[str, str] = {}
    """The name of each class still being written, by the JSON pointer of its schema."""

    property_types: dict[str, dict[str, tuple[str, bool, str | None]]] = {}
    """The type, nullability, and replacing description of each property of each object schema the module has finished a class for, from the first such class, by the JSON pointer of the schema and the name of the property."""

    refers_ahead: bool = False
    """Whether a class of the module refers to a class of the module that is not yet defined where the reference is, as a schema that contains itself does."""

    finished_first: bool = False
    """Whether the classes of a module of parameters come in the order they were finished, as a model's do, rather than met."""

    def relative(self, folder: tuple[str, ...], module: str) -> str:
        """Return the relative import path of a module in the `types` package, from this module."""

        num_common = 0

        while num_common < min(len(self.folder), len(folder)) and self.folder[num_common] == folder[num_common]:
            num_common += 1

        return "." * (len(self.folder) - num_common + 1) + ".".join((*folder[num_common:], module))

    def add_classes(self, names: list[str], *, first: bool = False) -> None:
        """Add the names of classes to `order`, after the others or, where `first` is true, before them."""

        if first:
            self.order[:0] = names

        else:
            self.order += names

        for name in names:
            self.taken.setdefault(name, 2)

    def root(self, module: str) -> str:
        """Return the relative import path of a module at the package root, from this module."""

        return "." * (len(self.folder) + 2) + module


class _Arg(msgspec.Struct):
    """An argument of a method."""

    name: str
    """The Python name of the argument."""

    api: str
    """The name the API uses."""

    where: str
    """Where the argument goes: `path`, `query`, `header`, `body` for a property of the body, or `whole` for the whole body."""

    signature_type: str
    """The type of the argument in the method's signature."""

    item: str
    """The type of the argument in the parameters class."""

    required: bool
    """Whether the argument must be passed."""

    nullable: bool
    """Whether the argument may be `None`."""

    description: str | None
    """The description of the argument."""

    positional: bool = False
    """Whether the argument is passed by position."""

    deprecated: bool = False
    """Whether the argument is deprecated."""

    default: str | None = None
    """The Python value the method sends where the call leaves the argument out, or `None` where it sends nothing."""

    style: tuple[str, bool, bool] | None = None
    """How a parameter is serialized, where the client's own format does not serialize it so: its OpenAPI style, whether it explodes, and whether it keeps reserved characters."""


class _Authentication(TypedDict):  # noqa: ISA511 - the client template's values spread it with `**`, which a struct does not support.
    """What the client template needs to send credentials."""

    auth_headers: str | None
    """The body of the method that returns the credential headers, or `None` where no credential is sent in a header."""

    auth_query: list[tuple[str, str, str, str]]
    """The query parameters that send credentials: each parameter's name, the client attribute that fills it, its security scheme, and the condition under which it is sent, or an empty string where it is always sent."""

    auth_flows: list[tuple[str, str, str, str]]
    """The schemes that need a flow of requests: each scheme, the client attribute that keeps its `httpx.Auth`, the condition under which it applies, or an empty string where it always applies, and the expression that makes it."""

    security_options: bool
    """Whether each method names the security schemes it sends credentials for."""


class _Generator:
    """Produces every file of the Python SDK from the OpenAPI spec and the config."""

    def __init__(self, api: _Api) -> None:
        self.api = api
        """The resources, methods, and models of the SDK, read from the config and the OpenAPI spec."""

        self.names = api.names
        """The casing and plural forms of names, as `api` has them."""

        config = api.config
        self.target = config.targets.get("python") or _Target()
        """The config's settings for the Python target."""

        self.package = self.target.package_name or self.names.snake(config.organization.name)
        """The import name of the SDK's package."""

        # Python cannot import a name with `-`, `@`, or `/`, so each becomes `_`.
        if re.search(r"[-@/]", self.package):
            allowed = re.sub(r"[-@/]", "_", self.package)
            api.diagnose(
                "Python/PackageNameNotAllowed",
                "error",
                f"The package name {self.package} has a character Python cannot import, so it is {allowed}; set `targets.python.package_name`.",
                location="targets.python.package_name",
            )
            self.package = allowed

        if not self.package.isidentifier() or keyword.iskeyword(self.package):
            raise ValueError(f"The package name {self.package!r} is not a name Python can import.")

        # The project is named as PyPI knows it, which may differ from the package's import name.
        pypi = self.target.publish.get("pypi")
        registry = pypi.get("package_name") if isinstance(pypi, dict) else None
        self.project = str(registry or self.target.project_name or self.package.replace("_", "-"))
        """The name of the SDK's distribution on PyPI."""

        # PEP 508 limits the name of a distribution to letters, digits, and `.`, `_`, or `-` between them.
        if not re.fullmatch(r"[A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?", self.project):
            raise ValueError(
                f"The project name {self.project!r} is not a name PyPI allows; set `targets.python.project_name`."
            )

        if registry is not None:
            api.diagnose(
                "Python/PyPiPackageNameDeprecated",
                "warning",
                "`targets.python.publish.pypi.package_name` is the earlier name of `targets.python.project_name`.",
                location="targets.python.publish.pypi.package_name",
            )

        if pypi and not (isinstance(pypi, dict) and pypi.get("auth_method") == "oidc"):
            api.diagnose(
                "Python/PublishingWithoutOIDC",
                "warning",
                "The SDK publishes to PyPI with a long-lived token rather than trusted publishing; set `targets.python.publish.pypi.auth_method` to `oidc`.",
                location="targets.python.publish.pypi",
            )

        self.client = api.client_name()
        """The name of the SDK's client class."""

        self.env = api.env_prefix()
        """The prefix of the environment variables the client reads."""

        resources = set(self.resource_classes.values())

        # `PageInfo` and `Response` are named only by the pagination module and the client's machinery, which import no types.
        self.reserved = (
            _SDK_NAMES - {"PageInfo", "Response"}
            | {"None", "True", "False"}
            | {self.client, f"Async{self.client}", f"{self.client}Error"}
            | {
                f"{prefix}{resource}Resource{suffix}"
                for resource in resources
                for prefix in ("", "Async")
                for suffix in ("", "WithRawResponse", "WithStreamingResponse")
            }
            | {f"{prefix}{self.names.pascal(name)}" for name in api.pages for prefix in ("Sync", "Async")}
        )
        """The names of classes the SDK has besides those of the types, which a type of the same name would hide, and the keywords a class name made in Pascal case can be."""

        repo = (
            self.target.production_repo
            or f"{config.organization.github_org or config.organization.name}/{self.project}-python"
        )
        self.repo = repo.split("#")[0]
        """The SDK's GitHub repository, as `owner/name`."""

        self.repository = f"https://www.github.com/{self.repo}"
        """The URL of the SDK's GitHub repository."""

        self.files: dict[str, str] = {}
        """The text of each file produced so far, by its path in the SDK."""

        self.modes: dict[str, str] = {}
        """The file mode of each file that is not an ordinary file, such as `100755` for a script, by its path in the SDK."""

        self.places: dict[str, _Place] = {}
        """Where each model's type lives in the `types` package, by the JSON pointer of its schema."""

        self.param_wanted: set[str] = set()
        """The JSON pointers of the models whose parameter versions are wanted."""

        self.param_queue: list[str] = []
        """The models whose parameter versions are wanted and not yet written, as a heap."""

        self.modules: dict[tuple[tuple[str, ...], str], tuple[_Module, str]] = {}
        """Each module of the `types` package written so far, with its main class, by its folders and name."""

        self.wrappers: dict[str, str] = {}
        """The class of each envelope property a response is unwrapped from, by the property's name."""

        self.uploads = True
        """Whether a schema of raw binary is a file where it is being translated. Only a multipart part can be a file, so a method's parameters and the properties of a body of another media type take one as a string."""

        self.texts = False
        """Whether a schema of raw binary that is a file may also be text where it is being translated, as in a model both a multipart body and another body reach."""

        self.header_text = False
        """Whether a method written so far sends a header argument that is not a string, which the base client's `header_text` converts."""

        self.sends = False
        """Whether a method written so far sends its request through the base client's `_send`, as the client's method for its HTTP method does not take all it passes."""

        self.paged_uploads = False
        """Whether a paginated method written so far sends files or bytes, which the base client's `get_api_list` then takes."""

        self.inlining: set[str] = set()
        """The JSON pointers of the type aliases whose types are being written out in place of their names, as `translate` does in a cycle of references."""

        self.writing_out: str | None = None
        """The JSON pointer of the type alias that the next call of `translate` writes out rather than names."""

        self.param_fields: dict[str, dict[str, str]] = {}
        """The Python name of each property of each object written as a parameters class, by the object's JSON pointer and the property's name in the API."""

        self.returned: dict[tuple[str, ...], dict[str, tuple[tuple[str, ...], str, str]]] = {}
        """The types the methods of each resource return or stream, by the resource's path, as `returned_types` lists them."""

        self.method_names: dict[int, set[str]] = {}
        """The names each method takes, binds, or uses besides its arguments, by the identity of its endpoint."""

        self.learning: set[int] = set()
        """The endpoints whose methods are being written with stand-ins for their arguments' names, to learn the other names they use."""

        self.runtime: set[str] = set()
        """The paths of the files produced from templates that do not depend on the OpenAPI spec."""

        self.expanding: set[str] = set()
        """The unions, arrays, and maps being translated, by their JSON pointers, so that one that contains itself without being a model is typed `object` where it recurs."""

        self.repeated: dict[str, str | None] | None = None
        """The unions that the type being written would otherwise contain more than once and that contain another union, by their JSON pointers, each with its type alias once it has one, or `None` where no type is being written."""

        self.alias_root: str | None = None
        """The JSON pointer of the schema a type alias of a module's main type is being written for, whose union's variants are named by themselves alone."""

        self.endpoints = api.endpoints
        """The HTTP methods of the SDK, as `api` orders them."""

        self.callable: set[tuple[str, ...]] = set()
        """The paths of the resources that have a method of any kind, and of every resource above one."""

        self.custom_files: list[str] = []
        """The modules of the resources whose config sets `custom`, which are written by hand."""

        self.overload_args: dict[tuple[int, int, str], tuple[_Module, list[_Arg]]] = {}
        """The arguments of each overload of a method whose body is a union of objects, with the module they were translated in, so that a variant's classes are added to a module once. They are kept by the `id` of that module, the `id` of the method, and the variant's pointer."""

        for entry in api.models.values():
            name = api.model_name(entry)

            # A config key that is already a lowercase Python name is the module's name, and any other, such as `Cat`, is written in snake case, as a module's name is.
            self.places[entry.pointer] = _Place(
                folder=self.types_folder(entry.path),
                module=(
                    entry.name
                    if name == entry.name and entry.name.isidentifier() and entry.name == entry.name.lower()
                    else self.names.snake(name)
                ),
                cls=self.allowed_name(self.names.model(name), location=entry.pointer),
            )

        # A resource with a method of any kind has a module, and so does every resource above it.
        for path in [
            *(endpoint.path for endpoint in api.endpoints),
            *(webhook.path for webhook in api.webhooks),
            *(socket.path for socket in api.sockets),
        ]:
            for depth in range(1, len(path) + 1):
                self.callable.add(path[:depth])

        # A module and a package of one name cannot both be imported. So a model whose module has the name of a folder of types beside it, such as `dnssec` beside the folder of the types of `dns.dnssec.zsk`, is written inside that folder, whose package exports it.
        folders = {self.types_folder(entry.path) for entry in api.models.values()} | {
            self.types_folder(path) for path in self.callable
        }
        packages = {folder[:depth] for folder in folders for depth in range(1, len(folder) + 1)}
        self.nested: set[str] = set()
        """The models written inside the folder of their module's name, by their JSON pointers."""

        for pointer, place in self.places.items():
            if (*place.folder, place.module) in packages:
                self.places[pointer] = _Place(folder=(*place.folder, place.module), module=place.module, cls=place.cls)
                self.nested.add(pointer)

    # region === Places ===
    def allowed_name(self, name: str, *, location: str) -> str:
        """Return the name of the class of a type named `name`: the name itself, or the name with `Model` after it where the SDK has a class or type of that name."""

        chosen = name

        while chosen in self.reserved:
            chosen += "Model"

        if chosen != name:
            self.api.diagnose(
                "Model/NameNotAllowed",
                "warning",
                f"The type {name} has the name of a class or type the Python SDK has itself, so its class is named {chosen}; rename it in the config to choose another name.",
                location=location,
            )

        return chosen

    def types_folder(self, path: tuple[str, ...]) -> tuple[str, ...]:
        """Return the folder under `types` of a resource's types."""

        if path == ("$shared",):
            return ("shared",)

        if len(path) <= 1:
            return ()

        resource = self.api.resources.get(path)

        return path if resource is not None and resource.standalone_api else path[:-1]

    def prefix(self, endpoint: _Endpoint) -> str:
        """Return the snake-case name the parameter and response types of a method start with."""

        if not endpoint.path:
            return "client"

        resource = self.api.resources.get(endpoint.path)
        namespaced = resource.use_namespace_in_type_names if resource else None
        parts = endpoint.path if namespaced else endpoint.path[-1:]

        return "_".join(self.names.singular(part) for part in parts)

    def params_place(self, endpoint: _Endpoint) -> _Place:
        """Return the place of a method's parameters class, named by its body schema's `param` extension where that sets a name."""

        prefix = self.prefix(endpoint)
        named = self.api.params_setting(endpoint)

        if isinstance(named, str):
            return _Place(
                folder=self.types_folder(endpoint.path),
                module=self.names.snake(named),
                cls=self.allowed_name(
                    self.names.pascal(named), location=endpoint.body.node.pointer if endpoint.body else ""
                ),
            )

        return _Place(
            folder=self.types_folder(endpoint.path),
            module=f"{prefix}_{endpoint.name}_params",
            cls=self.names.pascal(prefix) + self.names.pascal(endpoint.name) + "Params",
        )

    def response_place(self, endpoint: _Endpoint) -> _Place:
        """Return the place of the type a method responds with when the response is not a model."""

        prefix = self.prefix(endpoint)

        return _Place(
            folder=self.types_folder(endpoint.path),
            module=f"{prefix}_{endpoint.name}_response",
            cls=self.names.pascal(prefix) + self.names.pascal(endpoint.name) + "Response",
        )

    def event_place(self, endpoint: _Endpoint) -> _Place:
        """Return the place of the type of each event of a method that streams only when asked, when that type is not a model."""

        prefix = self.prefix(endpoint)

        return _Place(
            folder=self.types_folder(endpoint.path),
            module=f"{prefix}_{endpoint.name}_event",
            cls=self.names.pascal(prefix) + self.names.pascal(endpoint.name) + "Event",
        )

    def param_place(self, pointer: str) -> _Place:
        """Return the place of the parameter version of a model."""

        place = self.places[pointer]

        if place.folder == ("shared",):
            return _Place(folder=("shared_params",), module=place.module, cls=place.cls)

        return _Place(folder=place.folder, module=f"{place.module}_param", cls=f"{place.cls}Param")

    def want_param(self, pointer: str) -> None:
        """Record that a model needs a parameter version, which `types` writes."""

        if pointer not in self.param_wanted:
            self.param_wanted.add(pointer)
            heapq.heappush(self.param_queue, pointer)

    # endregion

    # region === Imports of types ===
    def import_from(self, module: _Module, place: _Place) -> str:
        """Add the import of a type to a module, unless the module defines it, and return the name the module knows the type by.

        That is the type's own name, or, where the module already binds that name to another type, an alias that adds the names of the type's folders, such as `PartsItemParam`, or else a number."""

        if (place.folder, place.module) == (module.folder, module.name):
            return place.cls

        target = (place.folder, place.module, place.cls)
        prefixed = [
            "".join(self.names.pascal(part) for part in place.folder[-depth:])
            for depth in range(1, len(place.folder) + 1)
        ]
        candidates = [place.cls, *(prefix + place.cls for prefix in prefixed)]
        local = next(
            (name for name in candidates if module.imported.get(name, target) == target and name not in module.taken),
            None,
        )
        number = 2

        while local is None:
            name = f"{place.cls}{number}"
            local = name if module.imported.get(name, target) == target and name not in module.taken else None
            number += 1

        module.imported[local] = target
        module.outside.discard(local)
        line = f"from {module.relative(place.folder, place.module)} import {place.cls}" + (
            f" as {local}" if local != place.cls else ""
        )
        module.imports.add(line)
        module.links.add((place.folder, place.module, line))

        return local

    # endregion

    # region === Cycles of references ===
    @functools.cached_property
    def schema_cycles(self) -> dict[str, frozenset[str]]:
        """Return the JSON pointers of the schemas in each cycle of references, such as a model and a union that refer to each other, by the pointer of each schema in the cycle."""

        spec = self.api.spec
        targets: set[str] = set(self.places)
        referenced: dict[str, str] = {}

        # The document is walked once to find what each reference points to.
        stack: list[tuple[object, str]] = [(spec.document, "#")]

        while stack:
            item, at = stack.pop()

            if isinstance(item, list):
                stack += [(value, _pointer_join(at, index)) for index, value in enumerate(item)]

                continue

            if not isinstance(item, dict):
                continue

            ref = item.get("$ref", item.get("$dynamicRef"))

            if isinstance(ref, str):
                try:
                    referenced[at] = spec.referenced(ref, at)
                    targets.add(referenced[at])

                except _SpecError:
                    pass

            stack += [(value, _pointer_join(at, key)) for key, value in item.items() if isinstance(value, (dict, list))]

        # It is walked again with the nearest schema around each part that a reference points to, from which each reference, and each such schema inside it, is an edge.
        edges: dict[str, list[str]] = {target: [] for target in targets}
        walk: list[tuple[object, str, str | None]] = [(spec.document, "#", None)]

        while walk:
            item, at, owner = walk.pop()

            if at in targets:
                if owner is not None:
                    edges[owner].append(at)

                owner = at

            if owner is not None and at in referenced:
                edges[owner].append(referenced[at])

            children = enumerate(item) if isinstance(item, list) else item.items() if isinstance(item, dict) else ()
            walk += [
                (value, _pointer_join(at, key), owner) for key, value in children if isinstance(value, (dict, list))
            ]

        return {member: cycle for cycle in _cycles(edges) for member in cycle}

    # endregion

    # region === Translating schemas ===
    def translate(self, node: _Node, module: _Module, names: tuple[str, ...]) -> tuple[str, bool, str | None]:
        """Translate a schema into a Python type, whether it is nullable, and the description that replaces the property's."""

        translated, nullable, description = self.translate_kind(node, module, names)

        # An object, array, or map that names no type, and is typed only by keywords of its type such as `properties`, keeps a value of any other type in a model, which JSON Schema allows there. A merged `allOf` is marked once, where its parts are merged.
        if (
            module.is_model
            and translated != "object"
            and not translated.startswith("Inferred[")
            and _type_inferred(self.api.spec, node)
        ):
            module.imports.add(f"from {module.root('_models')} import Inferred")
            translated = f"Inferred[{translated}]"

        return translated, nullable, description

    def translate_kind(self, node: _Node, module: _Module, names: tuple[str, ...]) -> tuple[str, bool, str | None]:
        """Translate a schema into a Python type by its kind, whether it is nullable, and the description that replaces the property's."""

        spec = self.api.spec
        nullable = _is_nullable(spec, node)
        kind = _kind(spec, node)
        written_out = self.writing_out == node.pointer
        self.writing_out = None

        # A schema that contains itself refers to the class still being written for it.
        if node.pointer in module.open:
            module.refers_ahead = True

            return module.open[node.pointer], nullable, None

        # A class does not import a type alias in a cycle of references with it, as the alias is evaluated as its module loads, which needs the class first; the alias's type is written out instead, once in each chain of aliases.
        cycle = self.schema_cycles.get(node.pointer, frozenset())
        alias = (
            kind not in ("object", "allof") or kind == "allof" and _kind(spec, _merge_all_of(spec, node)) != "object"
        )

        if alias and node.pointer not in self.inlining and any(pointer in cycle for pointer in module.open):
            self.inlining.add(node.pointer)
            self.writing_out = node.pointer

            try:
                return self.translate_kind(node, module, names)

            finally:
                self.inlining.discard(node.pointer)

        # A model refers to its class, except in the module that defines it.
        if (
            not written_out
            and node.pointer in self.places
            and names
            and (module.folder, module.name)
            not in (
                (self.places[node.pointer].folder, self.places[node.pointer].module),
                (self.param_place(node.pointer).folder, self.param_place(node.pointer).module),
            )
        ):
            if module.is_model:
                return self.import_from(module, self.places[node.pointer]), nullable, None

            if _has_param_version(spec, node):
                # A model whose config names its parameter version is sent as that model's parameters.
                pointer = self.api.param_models.get(node.pointer, node.pointer)
                self.want_param(pointer)
                place = self.param_place(pointer)

                return self.import_from(module, place), nullable, None

            # An enum model is the same type in a request, so a request names the model. A shared one also has a copy among the shared parameters, which their package exports.
            if kind == "literal":
                if self.places[node.pointer].folder == ("shared",):
                    self.want_param(node.pointer)

                return self.import_from(module, self.places[node.pointer]), nullable, None

        if kind == "single":
            (variant,) = _variants(spec, node)
            translated, inner_nullable, _ = self.translate(variant, module, names)

            return (
                translated,
                nullable or inner_nullable,
                _text(variant.schema.get("description")) or _text(node.schema.get("description")),
            )

        # An `allOf` that extends models is a class that extends theirs.
        if kind == "allof" and self.inherited(node, module) is not None:
            kind = "object"

        if kind == "allof":
            sole = _sole_part(spec, node) if node.pointer not in self.places else None
            merged = _merge_all_of(spec, node) if sole is None else node

            # A schema that is its one part with annotations, as a reference made nullable in OpenAPI 3.0 is, is that part, so that a model stays its own class. A schema whose parts cannot be merged is typed as its first part with its own keywords.
            if sole is not None or merged is node:
                part = sole or _constrained_part(spec, node, named=self.places)
                translated, inner_nullable, description = self.translate(part, module, names)

                # An example passes the schema's value as the `allOf` it merges into, at the schema's pointer, so its properties take the names of its part's class there too, which the class may name later.
                if not module.is_model:
                    self.param_fields.setdefault(node.pointer, self.param_fields.setdefault(part.pointer, {}))

                return translated, nullable or inner_nullable, _text(node.schema.get("description")) or description

            return self.translate(merged, module, names)

        if kind == "literal":
            values = _enum_values(node.schema)
            values = values if values is not None else _literal_union(spec, node)
            rendered = ", ".join(
                msgspec.json.encode(value).decode() if isinstance(value, str) else repr(value)
                for value in values or []
                if isinstance(value, (str, int))
            )

            # `Literal` allows only strings, integers, and Booleans, so any other constant, such as a number with a fraction, an object, or an array, is typed by its JSON type.
            typed = {float: "float", dict: "Dict[str, object]", list: "List[object]"}
            others = sorted({typed[type(value)] for value in values or [] if type(value) in typed})
            parts = ([f"Literal[{rendered}]"] if rendered else []) + others
            module.imports |= {f"from typing import {part.split('[')[0]}" for part in others if "[" in part}
            module.imports |= {"from typing_extensions import Literal"} if rendered else set()
            module.imports |= {"from typing import Union"} if len(parts) > 1 else set()

            # An enum of `null` alone allows only `None`.
            if not parts:
                return "None", nullable, None

            return (parts[0] if len(parts) == 1 else f"Union[{', '.join(parts)}]"), nullable, None

        if kind in ("union", "array", "map"):
            if node.pointer in self.expanding:
                return "object", nullable, None

            # The outermost union, array, or map of a type finds the unions inside it that need an alias, and keeps them until the type is written.
            outermost = self.repeated is None

            if self.repeated is None:
                self.repeated = dict.fromkeys(self.api.repeated_unions(node, named=self.places))

            repeated = self.repeated
            self.expanding.add(node.pointer)

            try:
                if node.pointer in repeated:
                    return self.repeated_alias(node, module, names, repeated=repeated), nullable, None

                return self.compound(node, kind, module=module, names=names), nullable, None

            finally:
                self.expanding.discard(node.pointer)

                if outermost:
                    self.repeated = None

        # An object schema that names no properties and leaves `additionalProperties` out is typed as any value, so that it takes any object, such as a `TypedDict`, which `Dict` refuses. One whose `additionalProperties` is true is a map.
        if kind == "unknown_object":
            return "object", nullable, None

        if kind == "object":
            cls = _numbered(self.type_base(node, names), module)
            self.emit_class(cls, node, module, names)
            extra = node.schema.get("additionalProperties")

            # A parameter that allows properties besides those it names, by `additionalProperties` or `patternProperties`, may also be any mapping, as pyright and mypy refuse the extra items of PEP 728.
            if not module.is_model and (
                extra is True or isinstance(extra, dict) or not extra and _mapping(node.schema.get("patternProperties"))
            ):
                module.imports |= {"from typing import Union", "from typing import Mapping"}

                return f"Union[{cls}, Mapping[str, object]]", nullable, None

            return cls, nullable, None

        if kind == "file":
            if module.is_model or not self.uploads:
                return "str", nullable, None

            module.imports.add(f"from {module.root('_types')} import FileTypes")

            # A model that a multipart body and another body or a parameter both reach takes a file in the one and text in the other.
            if self.texts:
                module.imports.add("from typing import Union")

                return "Union[FileTypes, str]", nullable, None

            return "FileTypes", nullable, None

        if kind == "string" and node.schema.get("format") in ("date", "date-time"):
            name = "datetime" if node.schema["format"] == "date-time" else "date"
            module.imports.add(f"from datetime import {name}")

            if module.is_model:
                return name, nullable, None

            module.imports.add("from typing import Union")
            module.imports.add("from typing_extensions import Annotated")
            module.imports.add(f"from {module.root('_utils')} import PropertyInfo")

            return f'Annotated[Union[str, {name}], PropertyInfo(format="iso8601")]', nullable, None

        if kind in _SCALARS:
            return _SCALARS[kind], nullable, None

        return "object", nullable, None

    def type_base(self, node: _Node, names: tuple[str, ...]) -> str:
        """Return the name of a type a module adds for a schema, before any number that tells it apart: the name its `naming` extension sets, or else its path in Pascal case."""

        named = self.api.type_name(node)
        base = self.names.pascal(named) if named else "".join(self.names.pascal(name) for name in names) or "Model"

        # A name that starts with a digit, as one made from a property `2nd` does, is not a class name until a word comes before it.
        if not base.isidentifier():
            base = f"Model{base}"

        # A nested type named as a name its module uses, such as the items of a property `list`, would hide that name there.
        while base in _TYPES_NAMES:
            base += "Model"

        return base

    def compound(self, node: _Node, kind: str, *, module: _Module, names: tuple[str, ...]) -> str:
        """Translate a union, array, or map, as `kind` says, into a Python type."""

        spec = self.api.spec

        if kind == "union":
            return self.union(node, module, names)

        if kind == "map":
            # The values of a type alias's map are named as its items, as `InlineChannelDataItem` for the values of `InlineChannelData`.
            value_names = (*names, "item") if node.pointer == self.alias_root else names
            value, value_nullable, _ = self.translate(_map_values(spec, node), module, value_names)
            module.imports.add("from typing import Dict")

            if value_nullable:
                module.imports.add("from typing import Optional")
                value = _optional(value)

            return f"Dict[str, {_pydantic_v1_none(value, module)}]"

        item_names = (*names[:-1], self.names.singular(names[-1])) if names else ("item",)
        prefix = node.schema.get("prefixItems")
        rest = node.schema.get("items", {})
        prefix_types: list[str] = []
        firsts = [
            spec.node(each, _pointer_join(node.pointer, "prefixItems", str(index)))
            for index, each in enumerate(prefix if isinstance(prefix, list) else [])
        ]

        # JSON Schema's `prefixItems` set the type of each item in turn, and `items` the type of any after them, or `false` where there may be none, which makes the array a tuple.
        for each in firsts:
            prefix_type, prefix_nullable, _ = self.translate(each, module, item_names)
            prefix_types.append(_optional(prefix_type) if prefix_nullable else prefix_type)

            if prefix_nullable:
                module.imports.add("from typing import Optional")

        # Such an array has at least `minItems` of its items, none by default, and at most `maxItems`, so it is a tuple of each length it may have.
        if prefix_types and rest is False:
            module.imports.add("from typing import Tuple")
            least, most = _tuple_lengths(node.schema, len(prefix_types))
            tuples = [f"Tuple[{', '.join(prefix_types[:length]) or '()'}]" for length in range(least, most + 1)]

            if len(tuples) == 1:
                return tuples[0]

            module.imports.add("from typing import Union")

            return f"Union[{', '.join(tuples)}]"

        items = spec.node(rest if isinstance(rest, dict) else {}, _pointer_join(node.pointer, "items"))
        item, item_nullable, _ = self.translate(items, module, item_names)

        # An array with `prefixItems` and more items after them may have an item of any of their types, a union's types each in its own right.
        if prefix_types:
            item_types = [*prefix_types, _optional(item) if item_nullable else item]
            choices = list(dict.fromkeys(member for each in item_types for member in _union_members(each)))

            if item_nullable:
                module.imports.add("from typing import Optional")

            item_nullable = False

            if len(choices) == 1:
                item = choices[0]

            elif "object" in choices:
                item = "object"

            else:
                module.imports.add("from typing import Union")
                item = f"Union[{', '.join(choices)}]"

        if item_nullable:
            module.imports.add("from typing import Optional")
            item = _optional(item)

        if module.is_model:
            module.imports.add("from typing import List")

            return f"List[{_pydantic_v1_none(item, module)}]"

        # A request takes a list of an enum's values, and a sequence other than a string where its items may be strings, as a string is a sequence of strings itself.
        if _kind(spec, items) == "literal":
            module.imports.add("from typing import List")

            return f"List[{item}]"

        if any(_admits_text(spec, each) for each in [*firsts, items]):
            module.imports.add(f"from {module.root('_types')} import SequenceNotStr")

            return f"SequenceNotStr[{item}]"

        if self.target.options.get("use_eager_iterables"):
            module.imports.add(f"from {module.root('_types')} import EagerIterable")

            return f"EagerIterable[{item}]"

        module.imports.add("from typing import Iterable")

        return f"Iterable[{item}]"

    # region --- Unions ---
    def union(self, node: _Node, module: _Module, names: tuple[str, ...]) -> str:
        """Translate a union into a Python type, naming each object variant after the union. A union inside a type that has a class among its members is a type alias of the module, named by its path, as `Categories` for the values of a property `categories`. The union of a type alias of the module's main type names its variants by themselves."""

        spec = self.api.spec
        variants = _variants(spec, node)

        if not variants:
            # A union of JSON types, such as `type: [string, integer]`, names each Python type once.
            python_types = list(
                dict.fromkeys(
                    _SCALARS.get(part, "object") for part in _strings(node.schema.get("type")) if part != "null"
                )
            )

            if len(python_types) == 1:
                return python_types[0]

            module.imports.add("from typing import Union")

            return f"Union[{', '.join(python_types)}]"

        rendered: dict[str, None] = {}
        pointers: dict[str, str] = {}

        # A variant must also meet its union, so where the union names a type, a variant that a `$ref` reaches keeps no value of another type.
        translate = self.translate_kind if _names_type(spec, _document_schema(spec, node)) else self.translate
        root = node.pointer == self.alias_root

        for index, variant in enumerate(variants):
            translated, _, _ = translate(
                variant, module, (*(() if root else names), self.api.variant_name(variant, index, union=node))
            )
            kept = translated.startswith("Inferred[")

            # The runtime finds a variant by its class's name, which `Inferred[...]` marks.
            pointers.setdefault(
                variant.pointer, translated.removeprefix("Inferred[").removesuffix("]") if kept else translated
            )

            # Python flattens a union inside a union into its members, so they are written once each.
            rendered |= dict.fromkeys(_union_members(translated))

        if len(rendered) == 1:
            return next(iter(rendered))

        module.imports.add("from typing import Union")
        union = f"Union[{', '.join(rendered)}]"
        discriminator = node.schema.get("discriminator")

        if module.is_model and isinstance(discriminator, dict) and discriminator.get("propertyName"):
            module.imports.add("from typing_extensions import Annotated")
            module.imports.add(f"from {module.root('_utils')} import PropertyInfo")
            classes = {variant.pointer for variant in variants if _kind(spec, variant) in ("object", "allof")}

            # The runtime finds each variant by its class's name, as Python flattens a variant that is itself a union, which would shift any position. A variant that is not a class, such as a union or a subscripted type, is left out, so its values are those its discriminator property allows.
            mapping = {
                value: pointers[pointer].rsplit(".", 1)[-1]
                for value, pointer in _discriminator_mapping(spec, node).items()
                if pointer in classes and re.fullmatch(r"[\w.]+", pointers[pointer])
            }
            entries = ", ".join(
                f"{msgspec.json.encode(value).decode()}: {msgspec.json.encode(name).decode()}"
                for value, name in mapping.items()
            )
            mapped = f", mapping={{{entries}}}" if mapping else ""

            union = f"Annotated[{union}, PropertyInfo(discriminator={_literal(str(discriminator['propertyName']))}{mapped})]"

        # An alias of the module is evaluated as the module loads. So a union stays in place where it names a class still being written, which the alias would come before. It also stays where it is written out in place of a type alias in a cycle, whose classes are imported after the alias.
        if (
            root
            or not names
            or self.inlining
            or not any(re.fullmatch(r"[A-Z]\w*", member) for member in rendered)
            or set(rendered) & set(module.open.values())
        ):
            return union

        # The alias allows `null` where the union does, as a field of it is also `Optional`.
        alias = _numbered("".join(self.names.pascal(name) for name in names), module)
        module.add_classes([alias])
        module.imports.add("from typing_extensions import TypeAlias")
        module.classes.append(
            (alias, f"{alias}: TypeAlias = {_optional(union) if _is_nullable(spec, node) else union}")
        )

        return alias

    def repeated_alias(
        self, node: _Node, module: _Module, names: tuple[str, ...], *, repeated: dict[str, str | None]
    ) -> str:
        """Translate a union that the type being written would otherwise contain more than once, and that contains another union, into a type alias of the module, so that it is written once. The alias is named after the place where the type first meets the union, and each later place names it too. `repeated` has the aliases of such unions, which this adds to."""

        known = repeated[node.pointer]

        if known is not None:
            return known

        union = self.compound(node, "union", module=module, names=names)

        # A union that is an alias already is named as it is.
        if re.fullmatch(r"[A-Z]\w*", union):
            repeated[node.pointer] = union

            return union

        # An alias of the module is evaluated as the module loads. So a union stays in place where it names a class still being written, which the alias would come before, or where it is written out in place of a type alias in a cycle.
        if not names or self.inlining or set(re.findall(r"\w+", union)) & set(module.open.values()):
            return union

        # The alias allows `null` where the union does, as a field of it is also `Optional`.
        alias = _numbered(self.type_base(node, names), module)
        module.add_classes([alias])
        module.imports.add("from typing_extensions import TypeAlias")
        module.classes.append(
            (alias, f"{alias}: TypeAlias = {_optional(union) if _is_nullable(self.api.spec, node) else union}")
        )
        repeated[node.pointer] = alias

        return alias

    # endregion

    # endregion

    # region === Classes and modules of types ===
    def inherited(self, node: _Node, module: _Module) -> tuple[list[_Node], _Node] | None:
        """Return the models the class of an `allOf` schema extends, with the schema of the properties it adds, as `bases` does, or `None` where it extends none. A model that is a class the module is writing, or refers back to one, is not extended, as a class must be defined before a class that extends it, and the module imports its parent before its own classes are defined."""

        bases = self.api.bases(node) if "allOf" in node.schema else None

        if bases is None or any(
            parent.pointer in module.open or self.schema_cycles.get(parent.pointer, frozenset()) & module.open.keys()
            for parent in bases[0]
        ):
            return None

        return bases

    def parent_class(self, parent: _Node, module: _Module) -> str:
        """Return the name a module knows the class of a model a class extends by: the model, or in parameters its parameters version."""

        if module.is_model:
            return self.import_from(module, self.places[parent.pointer])

        pointer = self.api.param_models.get(parent.pointer, parent.pointer)
        self.want_param(pointer)

        return self.import_from(module, self.param_place(pointer))

    def emit_class(self, cls: str, node: _Node, module: _Module, names: tuple[str, ...]) -> None:
        """Add a class for an object schema to a module, with a class for each object it contains."""

        module.add_classes([cls])
        module.open[node.pointer] = cls

        # A union, array, or map met again inside the class can name the class, so only those met inside it are written as `object` where they recur. Each property's type is a type of its own.
        outer, self.expanding = self.expanding, set()
        outer_repeated, self.repeated = self.repeated, None

        props, required = self.api.properties(node)
        inherits = self.inherited(node, module)

        # A class that extends models has only the properties it adds, and its classes are named after it, as `AgencyResponseData` for a property `data`. A property it narrows is redefined, which a type checker reports.
        narrowed: set[str] = set()

        if inherits is not None:
            props, required = self.api.properties(inherits[1])
            names = (cls,)
            narrowed = {name for parent in inherits[0] for name, _ in self.api.properties(parent)[0]}

            if not module.is_model:
                for parent in inherits[0]:
                    for name, _ in self.api.properties(parent)[0]:
                        self.param_fields.setdefault(node.pointer, {}).setdefault(name, _property_name(name))

        # A model of a schema that is an object only by its keywords keeps a value of any other type, which JSON Schema allows there.
        base = (
            ("InferredModel" if _type_inferred(self.api.spec, node) else "BaseModel")
            if module.is_model
            else "TypedDict, total=False"
        )
        extra = node.schema.get("additionalProperties")

        # A parameter that allows properties besides those it names, by `additionalProperties` or `patternProperties`, takes them as the extra items of PEP 728, which mypy does not know yet.
        if not module.is_model and (
            extra is True or isinstance(extra, dict) or not extra and _mapping(node.schema.get("patternProperties"))
        ):
            lines = [
                f"class {cls}(  # type: ignore[call-arg]",
                "    TypedDict,",
                "    total=False,",
                "    extra_items=object,  # pyright: ignore[reportGeneralTypeIssues]",
                "):",
            ]

        elif inherits is not None:
            parents = ", ".join(self.parent_class(parent, module) for parent in inherits[0])
            lines = [f"class {cls}({parents}{'' if module.is_model else ', total=False'}):"]

        else:
            lines = [f"class {cls}({base}):"]

        text = node.schema.get("description")
        description = text if isinstance(text, str) and text.strip() else ""
        taken = {_property_name(name, model=module.is_model) for name, _ in props}
        fields: dict[str, str] = {}
        annotated: list[tuple[int, str, str, str]] = []
        ignored: list[int] = []

        # A schema met again in the module has a class of its own, named by its path, whose properties have the types of its first class, so that the classes inside it are written once.
        first = module.property_types.get(node.pointer, {})
        translations: dict[str, tuple[str, bool, str | None]] = {}

        if description.strip():
            lines.append(_docstring(description, "    ", wrap=False))
            lines.append("")

        for name, prop in props:
            if (prop.schema.get("readOnly") and not module.is_model) or (
                prop.schema.get("writeOnly") and module.is_model
            ):
                continue

            translations[name] = first.get(name) or self.translate(prop, module, (*names, name))
            field_type, nullable, replaced = translations[name]
            text = self.api.describe(prop, replaced)
            field = _field_name(name) if module.is_model else _property_name(name)

            # A field renamed for Pydantic, as `json` to `json_`, can meet the name of another property, so it gains a trailing underscore.
            if field != _property_name(name, model=module.is_model):
                while field in taken:
                    field += "_"

                taken.add(field)

            if field == name + "_":
                self.api.diagnose(
                    "Python/NameNotAllowed",
                    "note",
                    f"The property {name} has a name that Python or the SDK keeps for itself, so its field is named {field}.",
                    location=node.pointer,
                )

            # Two names of the API, such as `foo-bar` and `foo_bar`, can become one Python name, so the later field gets a trailing underscore.
            if field in fields:
                shared = field

                while field in taken or field in fields:
                    field += "_"

                self.api.diagnose(
                    "Schema/PropertyNameCollision",
                    "error",
                    f"The properties {fields[shared]} and {name} would both be the Python field {shared}, so {name} is named {field}.",
                    location=node.pointer,
                )

            fields[field] = name

            if not module.is_model:
                self.param_fields.setdefault(node.pointer, {})[name] = field

            if module.is_model:
                if field != name:
                    module.imports.add("from pydantic import Field as FieldInfo")

                if nullable or name not in required:
                    module.imports.add("from typing import Optional")
                    default = f" = FieldInfo(alias={_literal(name)}, default=None)" if field != name else " = None"
                    annotated.append((len(lines), field, _optional(field_type), default))

                else:
                    alias = f" = FieldInfo(alias={_literal(name)})" if field != name else ""
                    annotated.append((len(lines), field, field_type, alias))

                lines.append(f"    {annotated[-1][1]}: {annotated[-1][2]}{annotated[-1][3]}")

            else:
                if nullable:
                    module.imports.add("from typing import Optional")
                    field_type = _optional(field_type)

                if field != name:
                    module.imports.add("from typing_extensions import Annotated")
                    module.imports.add(f"from {module.root('_utils')} import PropertyInfo")
                    field_type = f"Annotated[{field_type}, PropertyInfo(alias={_literal(name)})]"

                if name in required:
                    module.imports.add("from typing_extensions import Required")
                    field_type = f"Required[{field_type}]"

                annotated.append((len(lines), field, field_type, ""))
                lines.append(f"    {field}: {field_type}")

            if name in narrowed:
                ignored.append(annotated[-1][0])

            if text and text.strip():
                lines.append(_docstring(text, "    "))

            lines.append("")

        # A field binds its name in the class, so where it has the name of a type, such as `date` or `object`, the annotations name that type by another. A type checker takes the name as the field in the annotations after it, and Python does so in its own annotation too where the field has a value. A class of the module is named by an alias the module binds after it.
        bound = {field for _, field, _, _ in annotated}
        renamed: set[str] = set()

        for index, field, annotation, value in annotated:
            lines[index] = f"    {field}: {_unbound(annotation, bound, renamed)}{_unbound(value, bound, renamed)}"

        for index in ignored:
            lines[index] += "  # type: ignore"

        for name in sorted(renamed):
            if name in module.taken:
                module.aliased.add(name)

            else:
                module.imports.add(_alias_import(name, module.imports, cls=cls))

        # A class whose every property is left out, as read-only properties are from parameters, still needs a body.
        if not props or len(lines) == 1:
            lines.append("    pass")

        module.open.pop(node.pointer, None)
        module.property_types.setdefault(node.pointer, translations)
        self.expanding = outer
        self.repeated = outer_repeated
        module.classes.append((cls, "\n".join(lines).rstrip("\n")))

    def emit_alias(self, cls: str, node: _Node, module: _Module) -> None:
        """Add a type alias for a schema that is not an object, such as a union or a list."""

        # NOTE(gotcha): An alias's value is evaluated as the module loads, so an alias cannot name itself; a union, array, or map that contains itself is typed `object` where it recurs.
        module.add_classes([cls])
        outer, self.alias_root = self.alias_root, node.pointer

        try:
            translated, nullable, _ = self.translate(node, module, (cls,))

        finally:
            self.alias_root = outer

        if nullable:
            module.imports.add("from typing import Optional")
            translated = _optional(translated)

        module.imports.add("from typing_extensions import TypeAlias")
        module.classes.append((cls, f"{cls}: TypeAlias = {translated}"))

    def emit(self, cls: str, node: _Node, module: _Module) -> None:
        """Add the main type of a module: a class for an object schema, a type alias otherwise."""

        kind = _kind(self.api.spec, node)

        # An `allOf` gets a class only where its parts merge into one object, not where it distributes into a union.
        if kind == "object" or (
            kind == "allof" and _kind(self.api.spec, _merge_all_of(self.api.spec, node)) == "object"
        ):
            self.emit_class(cls, node, module, ())

        else:
            self.emit_alias(cls, node, module)

    def write_module(
        self, module: _Module, main: str, *, cycle: frozenset[tuple[tuple[str, ...], str]] = frozenset()
    ) -> None:
        """Add the source of a module of the `types` package to the files, and record the module. `cycle` names the other modules of an import cycle the module is part of, whose imports come after its classes so that each module of the cycle can load."""

        bases = {
            name: base
            for name, source in module.classes
            for base in ("BaseModel", "InferredModel")
            if f"{name}({base}):" in source.split("\n", 1)[0]
        }

        # A class that extends a model is a model too.
        models = [name for name, source in module.classes if source.startswith(f"class {name}(")]

        if module.is_model:
            module.imports |= {f"from {module.root('_models')} import {base}" for base in set(bases.values())}

        if not module.is_model and any("TypedDict" in source for _, source in module.classes):
            module.imports.add("from typing_extensions import TypedDict")

        # A model module whose classes refer to classes not yet defined resolves the references once the module has loaded.
        late = {line for folder, name, line in module.links if (folder, name) in cycle}
        ahead = module.refers_ahead or bool(late)
        tail = "\n\n" + "\n".join(sorted(late)) + "\n" if late else ""

        if module.is_model and ahead and models:
            module.imports.add(f"from {module.root('_compat')} import PYDANTIC_V1")
            tail += "\nif PYDANTIC_V1:\n" + "".join(
                f"    {name}.update_forward_refs()  # pyright: ignore[reportDeprecated]\n" for name in models
            )
            tail += "else:\n" + "".join(f"    {name}.model_rebuild(raise_errors=False)\n" for name in models)

        if module.is_model:
            classes = [
                source + (f"\n\n\n_{name} = {name}" if name in module.aliased else "")
                for name, source in module.classes
            ]
            future = "from __future__ import annotations\n\n" if ahead else ""

        else:
            # Classes come in the order they were met, or finished where the module says so, and type aliases last, as an alias is evaluated when the module loads.
            by_name = dict(module.classes)
            ordered = (
                [source for _, source in module.classes]
                if module.finished_first
                else [by_name[name] for name in module.order if name in by_name]
            )
            classes = [source for source in ordered if ": TypeAlias = " not in source.split("\n", 1)[0]] + [
                source for source in ordered if ": TypeAlias = " in source.split("\n", 1)[0]
            ]
            future = "from __future__ import annotations\n\n"

        names = ", ".join(f'"{name}"' for name in [main, *[name for name in module.order if name != main]])
        blocks = [f"__all__ = [{names}]", *classes]
        body = blocks[0]

        # Two statements that are not classes, such as `__all__` and a type alias, have a blank line between them, and a class two around it.
        for before, after in itertools.pairwise(blocks):
            plain = not before.startswith(("class ", "@")) and not after.startswith(("class ", "@"))
            body += ("\n\n" if plain else "\n\n\n") + after

        source = f"{_HEADER}\n{future}" + "\n".join(sorted(module.imports - late)) + f"\n\n{body}\n" + tail
        key = (module.folder, module.name)
        path = f"src/{self.package}/types/{'/'.join((*module.folder, module.name))}.py"
        clash = _clashing_import(module.imports, own=module.order)

        if clash is not None:
            raise _SpecError(
                "Model/GeneratedNameClash",
                f"The module {'.'.join((*key[0], key[1]))} would have two types named {clash}; rename a model in the config, or use the `naming` extension, so that they differ.",
            )

        # Two types whose names join to the same module, such as the responses of `document.get` and `documents.get`, would overwrite each other. Two methods that share a parameters type write the same module, which is sound.
        if key in self.modules and self.modules[key][0] is not module and self.files[path] != source:
            raise _SpecError(
                "Python/DuplicateDeclaration",
                f"Two types would be generated in the module {'.'.join(key[0] + (key[1],))}; rename a resource, method, model, or webhook event in the config, or use the `naming` or `param` extension, so that they differ.",
            )

        self.modules[key] = (module, main)
        self.files[path] = source

    def break_cycles(self) -> None:
        """Write again each module of the `types` package that is part of an import cycle, such as two models that refer to each other, with its imports from the cycle after its classes."""

        edges = {
            key: sorted({(folder, name) for folder, name, _ in module.links if (folder, name) in self.modules})
            for key, (module, _) in self.modules.items()
        }

        for cycle in _cycles(edges):
            for key in sorted(cycle):
                module, main = self.modules[key]
                self.write_module(module, main, cycle=cycle - {key})

    # endregion

    # region === Modules of types ===
    def types(self) -> None:
        """Produce a module for each model, each method's parameters and unnamed response, and the `__init__.py` of each folder."""

        exported: dict[tuple[str, ...], list[str]] = {}

        # A model that no response or event reaches is written only as the parameters version that a request reaches, unless it has none, as a string does not.
        for pointer, place in self.places.items():
            if pointer not in self.api.received and _has_param_version(
                self.api.spec, self.api.spec.node({"$ref": pointer}, pointer)
            ):
                if self.api.models[pointer].config.force_params_generation:
                    self.want_param(pointer)

                continue

            module = _Module(folder=place.folder, name=place.module, is_model=True)
            self.emit(place.cls, self.api.spec.node({"$ref": pointer}, pointer), module)

            if pointer in self.api.param_models:
                self.add_to_param(module, place.cls, self.api.param_models[pointer])

            self.write_module(module, place.cls)
            exported.setdefault(place.folder, []).append(f"from .{place.module} import {place.cls} as {place.cls}")

            if pointer in self.nested:
                exported.setdefault(place.folder[:-1], []).append(
                    f"from .{place.module} import {place.cls} as {place.cls}"
                )

            if self.api.models[pointer].config.force_params_generation:
                self.want_param(pointer)

        # A method whose body schema's `param` extension is false has a parameters class that the types package does not name.
        for endpoint in self.endpoints:
            unnamed = self.params_place(endpoint) if self.api.params_setting(endpoint) is False else None

            for place in self.endpoint_types(endpoint):
                if place != unnamed:
                    exported.setdefault(place.folder, []).append(
                        f"from .{place.module} import {place.cls} as {place.cls}"
                    )

        for place in [*self.webhook_types(), *self.socket_types()]:
            exported.setdefault(place.folder, []).append(f"from .{place.module} import {place.cls} as {place.cls}")

        # A model used in parameters gains a parameter version, which may in turn need others. Its raw binary is a file where a multipart body reaches it.
        multipart, other = self.api.sent_in

        while self.param_queue:
            pointer = heapq.heappop(self.param_queue)
            place = self.param_place(pointer)
            module = _Module(folder=place.folder, name=place.module, is_model=False, finished_first=True)

            self.uploads = pointer in multipart
            self.texts = pointer in other
            self.emit(place.cls, self.api.spec.node({"$ref": pointer}, pointer), module)
            self.write_module(module, place.cls)
            exported.setdefault(place.folder, []).append(f"from .{place.module} import {place.cls} as {place.cls}")

            if pointer in self.nested and place.folder != ("shared_params",):
                exported.setdefault(place.folder[:-1], []).append(
                    f"from .{place.folder[-1]} import {place.cls} as {place.cls}"
                )

        self.uploads, self.texts = True, False

        # An alias of a model is a module of its own that names the model, and its parameter version where there is one.
        for alias in self.api.model_aliases:
            target = self.places[alias.to]
            versions = ([(target, False)] if alias.to in self.api.received else []) + (
                [(self.param_place(alias.to), True)] if alias.to in self.param_wanted else []
            )

            for place, params in versions:
                name = self.names.pascal(alias.name) + (
                    "Param" if params and place.folder != ("shared_params",) else ""
                )
                folder = (
                    self.types_folder(alias.path) if not params or place.folder != ("shared_params",) else place.folder
                )
                module = _Module(folder=folder, name=self.names.snake(name), is_model=not params)
                local = self.import_from(module, place)
                module.imports.add("from typing_extensions import TypeAlias")

                note = f'\n"""Deprecated: {_closed(_escaped(alias.deprecated))}"""' if alias.deprecated else ""
                module.add_classes([name])
                module.classes.append((name, f"{name}: TypeAlias = {local}{note}"))
                self.write_module(module, name)
                exported.setdefault(folder, []).append(f"from .{module.name} import {name} as {name}")

        self.break_cycles()

        # The package imports its `types` package, so it exists even where there are no models.
        exported.setdefault((), [])

        for folder in list(exported):
            for depth in range(len(folder)):
                exported.setdefault(folder[:depth], [])

        # The shared models are also exported from the top of the `types` package; their parameter versions are not, as they have the same names.
        if ("shared",) in exported:
            names = sorted(line.rsplit(" as ", 1)[1] for line in exported[("shared",)])
            exported[()].insert(0, "from .shared import " + ", ".join(f"{name} as {name}" for name in names))

        # A module that imports from a folder beneath its own runs that folder's `__init__.py` first, and where a module in that folder imports a module beside the first, it finds the first not yet loaded. So each such `__init__.py` imports the folder before its own modules, and the folder loads whole before them.
        beneath: set[tuple[tuple[str, ...], str]] = set()
        back: set[tuple[tuple[str, ...], str]] = set()

        for (folder, _), (module, _) in self.modules.items():
            for target, _, _ in module.links:
                if len(target) > len(folder) and target[: len(folder)] == folder:
                    beneath.add((folder, target[len(folder)]))

                if len(folder) > len(target) and folder[: len(target)] == target:
                    back.add((target, folder[len(target)]))

        for folder, child in sorted(beneath & back, reverse=True):
            exported.setdefault(folder, []).insert(0, f"from . import {child} as {child}")

        # Each `__init__.py` of `types` has the future import, except those of the shared models and their parameters.
        for folder, lines in exported.items():
            body = "\n" + "\n".join(lines) + "\n" if lines else ""
            future = "" if folder in (("shared",), ("shared_params",)) else "\nfrom __future__ import annotations\n"
            self.files[f"src/{self.package}/types/{'/'.join((*folder, '__init__.py'))}"] = f"{_HEADER}{future}{body}"

    def endpoint_types(self, endpoint: _Endpoint) -> list[_Place]:
        """Produce the parameters module and any unnamed response module of a method, and return their places."""

        produced: list[_Place] = []
        place = self.params_place(endpoint)
        module = _Module(folder=place.folder, name=place.module, is_model=False)
        args = [arg for arg in self.arguments(endpoint, module) if not (arg.positional and arg.where == "path")]
        streaming = self.api.streaming(endpoint)
        flag = next((arg for arg in args if streaming and arg.api == streaming.discriminator), None)

        # A method that streams only when asked takes either of two parameter classes, which share every argument but the one that asks.
        if streaming is not None and flag is not None:
            base = self.names.pascal(streaming.params_type_name) if streaming.params_type_name else place.cls
            flag_off = msgspec.structs.replace(flag, item="Literal[False]", required=False)
            flag_on = msgspec.structs.replace(flag, item="Literal[True]", required=True, nullable=False)
            rest = [arg for arg in args if arg is not flag]

            module.add_classes([f"{base}Base", f"{base}NonStreaming", f"{base}Streaming", place.cls], first=True)
            module.classes += [
                (
                    f"{base}Base",
                    self.params_class(f"{base}Base", bases="TypedDict, total=False", args=rest, module=module),
                ),
                (
                    f"{base}NonStreaming",
                    self.params_class(
                        f"{base}NonStreaming", bases=f"{base}Base, total=False", args=[flag_off], module=module
                    ),
                ),
                (
                    f"{base}Streaming",
                    self.params_class(f"{base}Streaming", bases=f"{base}Base", args=[flag_on], module=module),
                ),
                (place.cls, f"{place.cls}: TypeAlias = Union[{base}NonStreaming, {base}Streaming]"),
            ]
            module.imports |= {"from typing import Union", "from typing_extensions import Literal, TypeAlias"}

            self.write_module(module, place.cls)
            produced.append(place)

        # A method whose body is a union of objects takes the parameters of any of its overloads, a class for each.
        elif variants := self.api.body_variants(endpoint):
            module.add_classes([place.cls, *(name for name, _ in variants)], first=True)

            # A variant that is a model keeps the parameter version that the body's union would name.
            for name, node in variants:
                if node.pointer in self.api.models:
                    self.want_param(node.pointer)

                variant_args = self.arguments(endpoint, module, variant=node, names=(name,))
                own = [arg for arg in variant_args if not (arg.positional and arg.where == "path")]
                module.classes.append(
                    (name, self.params_class(name, bases="TypedDict, total=False", args=own, module=module))
                )

            module.classes.append(
                (place.cls, f"{place.cls}: TypeAlias = Union[{', '.join(name for name, _ in variants)}]")
            )
            module.imports |= {"from typing import Union", "from typing_extensions import TypeAlias"}
            self.write_module(module, place.cls)
            produced.append(place)

        # A method whose only arguments are in its path has no parameters class, as nothing is sent but the path.
        elif any(arg.where != "path" for arg in args):
            module.add_classes([place.cls], first=True)
            module.classes.append(
                (place.cls, self.params_class(place.cls, bases="TypedDict, total=False", args=args, module=module))
            )
            self.write_module(module, place.cls)
            produced.append(place)

        # A method whose only arguments are passed by position has no parameters class, but the module contains the types of those arguments that are objects.
        elif module.classes:
            self.write_module(module, module.classes[0][0])

        node = self.response_node(endpoint)

        if (
            node is not None
            and node.pointer not in self.places
            and self.api.response_kind(endpoint) in ("json", "stream")
        ):
            response = self.response_place(endpoint)
            module = _Module(folder=response.folder, name=response.module, is_model=True)
            self.emit(response.cls, node, module)
            self.write_module(module, response.cls)
            produced.append(response)

        event = streaming.event if streaming is not None and flag is not None else None

        if event is not None and event.pointer not in self.places:
            place = self.event_place(endpoint)
            module = _Module(folder=place.folder, name=place.module, is_model=True)
            self.emit(place.cls, event, module)
            self.write_module(module, place.cls)
            produced.append(place)

        return produced

    def add_to_param(self, module: _Module, cls: str, pointer: str) -> None:
        """Give a model's class a `to_param` method that returns it as the parameters of the model its config names as its parameter version."""

        self.want_param(pointer)
        place = self.param_place(pointer)
        local = self.import_from(module, place)
        module.imports.add("from typing import cast")
        index = next(position for position, (name, _) in enumerate(module.classes) if name == cls)
        source = module.classes[index][1].removesuffix("    pass")
        method = (
            f"    def to_param(self) -> {local}:\n"
            f'        """Return the model as `{place.cls}`, to pass where a method takes it."""\n'
            f"        return cast({local}, self.to_dict(use_api_names=False))"
        )
        module.classes[index] = (cls, source.rstrip("\n") + "\n\n" + method)

    # endregion

    # region === Types of webhooks and websockets ===
    def webhook_place(self, path: tuple[str, ...], name: str) -> _Place:
        """Return the place of the type a webhook method returns."""

        return _Place(
            folder=self.types_folder(path), module=f"{name}_webhook_event", cls=self.names.pascal(name) + "WebhookEvent"
        )

    def webhook_types(self) -> list[_Place]:
        """Produce the type each webhook method returns, a union of its events, with a module for each event that is not a model."""

        produced: list[_Place] = []

        # Every top-level resource keeps its types in one folder, so the events of two of them can share one module, which only the same event may share.
        events: dict[str, str] = {}

        for webhook in self.api.webhooks:
            place = self.webhook_place(webhook.path, webhook.name)
            module = _Module(folder=place.folder, name=place.module, is_model=True)
            members: list[str] = []

            for event, node in webhook.events:
                if node.pointer in self.places:
                    members.append(self.import_from(module, self.places[node.pointer]))

                    continue

                event_place = self.webhook_place(webhook.path, self.names.snake(event))
                path = f"src/{self.package}/types/{'/'.join((*event_place.folder, event_place.module))}.py"

                known = events.get(path)

                if known is not None and known != node.pointer:
                    raise _SpecError(
                        "Model/GeneratedNameClash",
                        f"The event {event} of the webhook method {'.'.join((*webhook.path, webhook.name))} would have the same type name as another webhook method's event; name the events apart in the method's `event_types`.",
                    )

                # An event met for the first time is written, and `write_module` refuses it where another type, such as a webhook method's union, already has its module.
                if known is None:
                    events[path] = node.pointer
                    event_module = _Module(folder=event_place.folder, name=event_place.module, is_model=True)
                    self.emit(event_place.cls, node, event_module)
                    self.write_module(event_module, event_place.cls)
                    produced.append(event_place)

                members.append(self.import_from(module, event_place))

            # A method whose events the OpenAPI document does not list returns any value.
            union = "object" if not members else members[0] if len(members) == 1 else f"Union[{', '.join(members)}]"

            if len(members) > 1:
                module.imports.add("from typing import Union")

            if webhook.discriminator and len(members) > 1:
                module.imports |= {
                    "from typing_extensions import Annotated",
                    f"from {module.root('_utils')} import PropertyInfo",
                }
                union = f"Annotated[{union}, PropertyInfo(discriminator={webhook.discriminator!r})]"

            module.imports.add("from typing_extensions import TypeAlias")
            module.add_classes([place.cls])
            module.classes.append((place.cls, f"{place.cls}: TypeAlias = {union}"))
            self.write_module(module, place.cls)
            produced.append(place)

        return produced

    def socket_places(self, socket: _Socket) -> tuple[_Place, _Place, _Place]:
        """Return the places of the types of a websocket's server events, of its client events as parameters, and of its query parameters."""

        prefix, _ = self.api.socket_names(socket)
        folder = self.types_folder(socket.path)
        server = (
            self.places[socket.server_event.pointer]
            if socket.server_event.pointer in self.places
            else _Place(folder=folder, module=f"{prefix}_server_event", cls=self.names.pascal(prefix) + "ServerEvent")
        )
        client = (
            self.param_place(socket.client_event.pointer)
            if socket.client_event.pointer in self.places
            else _Place(
                folder=folder, module=f"{prefix}_client_event_param", cls=self.names.pascal(prefix) + "ClientEventParam"
            )
        )
        resource = self.names.singular(socket.path[-1]) if socket.path else "client"
        query = _Place(
            folder=folder,
            module=f"{resource}_{socket.name}_params",
            cls=self.names.pascal(resource) + self.names.pascal(socket.name) + "Params",
        )

        return server, client, query

    def socket_types(self) -> list[_Place]:
        """Produce the types of each websocket's events that are not models."""

        produced: list[_Place] = []

        for socket in self.api.sockets:
            server, client, query = self.socket_places(socket)

            if socket.server_event.pointer not in self.places:
                module = _Module(folder=server.folder, name=server.module, is_model=True)
                self.emit(server.cls, socket.server_event, module)
                self.write_module(module, server.cls)
                produced.append(server)

            # The query is sent through a parameters class, which formats its dates and names its keys as the API does.
            if socket.query is not None:
                module = _Module(folder=query.folder, name=query.module, is_model=False)
                args = self.socket_args(socket, module)[1]
                module.add_classes([query.cls], first=True)
                module.classes.append(
                    (query.cls, self.params_class(query.cls, bases="TypedDict, total=False", args=args, module=module))
                )
                self.write_module(module, query.cls)
                produced.append(query)

            if socket.client_event.pointer in self.places:
                self.want_param(socket.client_event.pointer)

            else:
                module = _Module(folder=client.folder, name=client.module, is_model=False)
                self.emit(client.cls, socket.client_event, module)
                self.write_module(module, client.cls)
                produced.append(client)

        return produced

    # endregion

    # region === Parameters classes ===
    def params_class(self, name: str, *, bases: str, args: list[_Arg], module: _Module) -> str:
        """Return the source of a parameters class with the arguments as its keys."""

        lines = [f"class {name}({bases}):"]

        # A key binds its name in the class as a model's field does, so a type it names is written by an alias.
        bound = {arg.name for arg in args}
        renamed: set[str] = set()

        for arg in args:
            lines.append(f"    {arg.name}: {_unbound(self.param_annotation(arg, module), bound, renamed)}")

            if arg.description and arg.description.strip():
                lines.append(_docstring(arg.description, "    "))

            lines.append("")

        for bound_name in sorted(renamed):
            if bound_name in module.taken:
                module.aliased.add(bound_name)

            else:
                module.imports.add(_alias_import(bound_name, module.imports, cls=name))

        return "\n".join(lines).rstrip("\n")

    def param_annotation(self, arg: _Arg, module: _Module) -> str:
        """Return the annotation of an argument in a parameters class."""

        annotation = arg.item

        if arg.nullable:
            module.imports.add("from typing import Optional")
            annotation = _optional(annotation)

        if arg.name != arg.api:
            module.imports.add("from typing_extensions import Annotated")
            module.imports.add(f"from {module.root('_utils')} import PropertyInfo")
            annotation = f"Annotated[{annotation}, PropertyInfo(alias={_literal(arg.api)})]"

        if arg.required:
            module.imports.add("from typing_extensions import Required")
            annotation = f"Required[{annotation}]"

        return annotation

    # endregion

    # region === Returns ===
    def response_node(self, endpoint: _Endpoint) -> _Node | None:
        """Return the schema a method returns, as the API's `response_node` does, or `None` where a JSON response that is not a page or a stream allows any value, which the method returns as `object`."""

        node = self.api.response_node(endpoint)

        if (
            node is not None
            and node.pointer not in self.places
            and endpoint.page_items is None
            and self.api.streaming(endpoint) is None
            and _kind(self.api.spec, node) == "unknown"
        ):
            return None

        return node

    def response_type(self, endpoint: _Endpoint, imports: set[str], root: str) -> str:
        """Return the Python type a method's response is cast to, adding its import."""

        node = self.response_node(endpoint)

        # A response with no schema may be any JSON value.
        if node is None:
            return "object"

        place = self.places[node.pointer] if node.pointer in self.places else self.response_place(endpoint)
        imports.add(f"from {root}types{''.join('.' + part for part in place.folder)}.{place.module} import {place.cls}")

        return place.cls

    def returned_types(self, path: tuple[str, ...]) -> dict[str, tuple[tuple[str, ...], str, str]]:
        """Return the folders, module, and name of each type the methods of a resource return or stream, by its name, which the resource's module imports beside the types of the methods' arguments."""

        if path not in self.returned:
            types: dict[str, tuple[tuple[str, ...], str, str]] = {}

            for endpoint in self.api.endpoints_at.get(path, []):
                node = self.response_node(endpoint)
                streaming = self.api.streaming(endpoint)
                places: list[_Place] = []

                if node is not None and self.api.response_kind(endpoint) in ("json", "stream"):
                    places.append(self.places.get(node.pointer) or self.response_place(endpoint))

                if streaming is not None and streaming.event is not None:
                    places.append(self.places.get(streaming.event.pointer) or self.event_place(endpoint))

                for place in places:
                    types.setdefault(place.cls, (place.folder, place.module, place.cls))

            self.returned[path] = types

        return self.returned[path]

    def event_type(self, endpoint: _Endpoint, streaming: _Streaming, *, imports: set[str], root: str) -> str:
        """Return the Python type of each event of a method that streams only when asked, adding its import."""

        if streaming.event is None:
            return "object"

        place = (
            self.places[streaming.event.pointer]
            if streaming.event.pointer in self.places
            else self.event_place(endpoint)
        )
        imports.add(f"from {root}types{''.join('.' + part for part in place.folder)}.{place.module} import {place.cls}")

        return place.cls

    # endregion

    # region === Arguments ===
    def arguments(
        self, endpoint: _Endpoint, module: _Module, *, variant: _Node | None = None, names: tuple[str, ...] = ()
    ) -> list[_Arg]:
        """Return the arguments of a method, positional ones first, adding the classes they need to the parameters module. For a body that is a union of objects, they are those of the overload that takes `variant`, whose classes' names start with `names`. Without `variant`, they are those the method's implementation takes, which `_merged` returns."""

        variants = self.api.body_variants(endpoint) if variant is None else None

        if variants:
            return _merged([self.arguments(endpoint, module, variant=node, names=(name,)) for name, node in variants])

        key = (id(module), id(endpoint), variant.pointer) if variant is not None else None
        cached = self.overload_args.get(key) if key is not None else None

        if cached is not None and cached[0] is module:
            return [msgspec.structs.replace(arg) for arg in cached[1]]

        args = self.method_arguments(endpoint, module, variant=variant, names=names)

        if key is not None:
            self.overload_args[key] = (module, [msgspec.structs.replace(arg) for arg in args])

        return args

    def method_arguments(
        self, endpoint: _Endpoint, module: _Module, *, variant: _Node | None, names: tuple[str, ...]
    ) -> list[_Arg]:
        """Return the arguments of a method, or of the overload that takes `variant`, as `arguments` does, translating their types anew."""

        spec = self.api.spec
        path_params = [param for param in endpoint.params if param.where == "path"]
        positional = self.api.positional(endpoint, path_params)
        args: list[_Arg] = []

        # A name passed by position is the path parameter of that name, else the first parameter of that name, so a query parameter or body property named like a path parameter is not passed by position too.
        taken_by_path = {param.name for param in path_params if param.name in positional}
        claimed: set[str] = set()
        self.uploads = False

        for param in endpoint.params:
            item, nullable, _ = self.translate(param.node, module, (param.name,))

            # A path parameter is described by its schema alone.
            param_description = None if param.where == "path" else param.description
            description = self.api.describe(param.node, param_description)
            defaulted, value = self.api.default_value(param.node)
            by_position = (
                param.name in positional
                and param.name not in claimed
                and (param.where == "path" or param.name not in taken_by_path)
            )

            if by_position:
                claimed.add(param.name)

            args.append(
                _Arg(
                    name=_property_name(param.renamed)
                    if param.renamed
                    else _identifier(param.name.lower())
                    if param.where == "header"
                    else _property_name(param.name),
                    api=param.name,
                    where=param.where,
                    signature_type=item,
                    item=item,
                    required=param.required and not defaulted,
                    nullable=nullable and param.where not in ("path", "header", "cookie"),
                    description=description,
                    positional=by_position,
                    deprecated=param.deprecated,
                    default=_literal(value) if defaulted else None,
                    style=self.api.param_style(param),
                )
            )

        body = endpoint.body

        if body is not None:
            node = body.node
            kind = _kind(spec, node)

            # A body that is an object or `null` is taken as the object's properties, so a call that passes none of them sends an empty object.
            flat = variant or self.api.body_object(body)
            self.uploads = body.content_type.startswith("multipart/")

            if flat is not None:
                props, required = self.api.properties(flat)
                omittable = self.api.omittable_body(endpoint)

                for name, prop in props:
                    if prop.schema.get("readOnly"):
                        continue

                    item, nullable, replaced = self.translate(prop, module, (*names, name))
                    defaulted, value = self.api.default_value(prop)
                    by_position = name in positional and name not in claimed and name not in taken_by_path

                    if by_position:
                        claimed.add(name)

                    args.append(
                        _Arg(
                            name=_property_name(name),
                            api=name,
                            where="body",
                            signature_type=item,
                            item=item,
                            required=not omittable and name in required and not defaulted,
                            nullable=nullable,
                            description=self.api.describe(prop, replaced),
                            positional=by_position,
                            deprecated=bool(prop.schema.get("deprecated")),
                            default=_literal(value) if defaulted else None,
                        )
                    )

            else:
                name = endpoint.config.body_param_name or "body"
                item, nullable, _ = self.translate(node, module, (name,))

                # A whole body of bytes is sent as it is, so it is the content of a file, without the name and content type a multipart file may have.
                if body.content_type == "application/octet-stream" or kind == "file":
                    module.imports.add(f"from {module.root('_types')} import FileContent")
                    item = "FileContent"

                args.append(
                    _Arg(
                        name=name if name == "body" else _identifier(name),
                        api=name,
                        where="whole",
                        signature_type=item,
                        item=item,
                        required=body.required,
                        nullable=nullable,
                        description=body.description,
                    )
                )

        # The method is written once with stand-ins for its arguments' names, to learn the helpers, builtins, and variables its body uses, which an argument of the same name would replace.
        if id(endpoint) in self.learning:
            used: set[str] = set()

            for index, arg in enumerate(args):
                arg.name = f"{_ARGUMENT}{index}"

        else:
            used = self.names_used(endpoint)

        # Parameters whose names become the same Python name, such as the header `X-Foo` and the query parameter `x-foo`, are told apart by where they go.
        taken: set[str] = set()

        for arg in args:
            # Every method takes the request options, so an argument of the same name is named `api_` and the option's name.
            if arg.name.removesuffix("_") in _REQUEST_OPTIONS:
                arg.name = "api_" + arg.name.removesuffix("_")
                self.api.diagnose(
                    "Python/RequestParamShadowsDefault",
                    "error",
                    f"The {arg.where} parameter {arg.api} of {endpoint.verb} {endpoint.route} has the name of a request option, so it is named {arg.name}; name it otherwise with the `param` extension.",
                    location=f"{endpoint.verb} {endpoint.route}",
                )

            # An argument named as a helper, builtin, module, or variable the method uses, such as `cast` where it casts its response, gets a trailing underscore.
            elif arg.name in used:
                arg.name = _named_apart([arg.name], set(used))[0]
                self.api.diagnose(
                    "Python/NameNotAllowed",
                    "note",
                    f"The {arg.where} parameter {arg.api} of {endpoint.verb} {endpoint.route} has the name of a helper, builtin, or variable the method uses, so it is named {arg.name}.",
                    location=f"{endpoint.verb} {endpoint.route}",
                )

            elif arg.name == arg.api + "_":
                self.api.diagnose(
                    "Python/NameNotAllowed",
                    "note",
                    f"The {arg.where} parameter {arg.api} of {endpoint.verb} {endpoint.route} has a name that Python or the SDK keeps for itself, so it is named {arg.name}.",
                    location=f"{endpoint.verb} {endpoint.route}",
                )

            name = arg.name
            number = 1

            while name in taken:
                name = f"{arg.name}_{arg.where}" + (str(number) if number > 1 else "")
                number += 1

            if name != arg.name:
                self.api.diagnose(
                    "Parameter/DuplicateNames",
                    "warning",
                    f"The {arg.where} parameter {arg.api} of {endpoint.verb} {endpoint.route} has the Python name of another, so it is named {name}; name it apart with the `param` extension.",
                    location=f"{endpoint.verb} {endpoint.route}",
                )

            arg.name = name
            taken.add(name)

        # Positional arguments come first, in the order the config lists them.
        order = {name: number for number, name in enumerate(dict.fromkeys(positional))}
        args.sort(key=lambda arg: (not arg.positional, order[arg.api] if arg.positional else 0))

        # A parameter that a client option fills may be left out of the call.
        for arg in args:
            if self.api.filled_by_client(arg.where, arg.api):
                arg.required = False

        # A positional argument the call may leave out cannot come before one it must pass, so it is passed by keyword instead.
        later_required = False

        for arg in reversed(args):
            if arg.positional and arg.required:
                later_required = True

            elif arg.positional and later_required:
                arg.positional = False

        # The keyword arguments a call must pass come before those it may leave out, each in the order of where they go.
        args.sort(
            key=lambda arg: (
                not arg.positional,
                (False, 0, 0)
                if arg.positional
                else _keyword_order(endpoint.route, where=arg.where, name=arg.api, required=arg.required),
            )
        )

        # The signature names the classes of the parameters module through that module, and takes dates without their annotation for serializing.
        classes = {name for name, _ in module.classes}

        for arg in args:
            arg.signature_type = re.sub(
                r"(?<![\w.])[A-Za-z_]\w*",
                lambda match: f"{module.name}.{match.group()}" if match.group() in classes else match.group(),
                arg.signature_type,
            )
            arg.signature_type = _signature_type(arg.signature_type)

        self.uploads = True

        return args

    def names_used(self, endpoint: _Endpoint) -> set[str]:
        """Return the names the methods of an endpoint, on its resource and on the client, take, bind, or use in their bodies besides their arguments."""

        if id(endpoint) not in self.method_names:
            self.learning.add(id(endpoint))
            state = (self.header_text, dict(self.wrappers))

            # Writing the method records what the real one records, so that is put back, and what it reports under the stand-in names is dropped.
            try:
                method = self.method(endpoint, root=".")

            finally:
                self.learning.discard(id(endpoint))
                self.header_text, self.wrappers = state
                self.api.diagnostics[:] = [
                    diagnostic for diagnostic in self.api.diagnostics if _ARGUMENT not in diagnostic.message
                ]
                self.api.reported = {reported for reported in self.api.reported if _ARGUMENT not in reported[2]}

            self.method_names[id(endpoint)] = _names_used(_LEARN_METHOD.render(m=method))

        return self.method_names[id(endpoint)]

    def file_paths(self, node: _Node, *, top: bool, memo: dict[tuple[str, bool], list[list[str]]]) -> list[list[str]]:
        """Return the path to each file in a value of a multipart body, by the names of the properties to it, with `<array>` for each array of objects and `<dict>` for each map on the way. A path ends in `<or>` where the value there may be another value than a file. A file, or an array of files, is the empty path.

        `top` is true for the body itself. The paths of each schema are found once and kept in `memo`, and a schema that contains itself is not followed into itself."""

        spec = self.api.spec
        kind = _kind(spec, node)
        key = (node.pointer, top)

        if key in memo:
            return memo[key]

        memo[key] = []

        # A file that may be null may be another value than a file, which `<or>` at the end of its path marks.
        if kind == "file":
            paths: list[list[str]] = [["<or>"] if _is_nullable(spec, node) else []]

        elif kind == "single":
            paths = [path or ["<or>"] for path in self.file_paths(_variants(spec, node)[0], top=top, memo=memo)]

        # A value of a union may be of any of its variants, so each path to a file in one of them is followed, and may lead to another value than a file; a path the value does not have is passed over.
        elif kind == "union":
            marked = [
                _or_other(path)
                for variant in _variants(spec, node)
                for path in self.file_paths(variant, top=top, memo=memo)
            ]
            paths = list({tuple(path): path for path in marked}.values())

        # Each value of a map is followed by its own key.
        elif kind == "map":
            paths = [["<dict>", *path] for path in self.file_paths(_map_values(spec, node), top=False, memo=memo)]

        # The items that `prefixItems` describes each have a schema of their place, so a file among them is one of the array's items, beside items that may be other values.
        elif kind == "array":
            rest = node.schema.get("items", {})
            items = spec.node(rest if isinstance(rest, dict) else {}, _pointer_join(node.pointer, "items"))
            inner = self.file_paths(items, top=False, memo=memo) if rest is not False else []
            prefix = node.schema.get("prefixItems")
            placed = [
                path
                for index, each in enumerate(prefix if isinstance(prefix, list) else [])
                for path in self.file_paths(
                    spec.node(each, _pointer_join(node.pointer, "prefixItems", str(index))), top=False, memo=memo
                )
            ]

            if placed:
                marked = [_or_other(["<array>", *path]) for path in [*placed, *inner]]
                paths = list({tuple(path): path for path in marked}.values())

            else:
                paths = [[]] if inner == [[]] else [["<array>", *path] for path in inner]

        # The body's own properties are sent by the names the API uses, and those of an object inside it by their names in its parameters class.
        elif kind in ("object", "allof"):
            paths = [
                [name if top else _property_name(name), *path]
                for name, prop in self.api.properties(node)[0]
                for path in self.file_paths(prop, top=False, memo=memo)
            ]

            # The other properties an object allows, by `additionalProperties` or `patternProperties`, are followed as a map's values are, which passes over a named property that has no file, as `<or>` marks.
            if kind == "object" and (
                isinstance(node.schema.get("additionalProperties"), dict)
                or _mapping(node.schema.get("patternProperties"))
            ):
                paths += [
                    _or_other(["<dict>", *path])
                    for path in self.file_paths(_map_values(spec, node), top=False, memo=memo)
                ]

        else:
            paths = []

        memo[key] = paths

        return paths

    # endregion

    # region === HTTP methods ===
    def method(self, endpoint: _Endpoint, *, root: str) -> dict[str, object]:
        """Return what the resource template needs to render a method."""

        imports: set[str] = set()
        params = self.params_place(endpoint)

        # The arguments are translated with a throwaway module, which collects the imports the signature needs. It knows the types the resource's methods return, so that a parameter type of the same name, such as a shared model's parameter version, is imported under another name.
        probe = _Module(folder=params.folder, name=params.module, is_model=False)
        probe.imported |= self.returned_types(endpoint.path)
        probe.outside |= set(probe.imported)
        args = self.arguments(endpoint, probe)
        response_kind = self.api.response_kind(endpoint)
        response = (
            self.response_type(endpoint, imports, root)
            if response_kind in ("json", "stream")
            else {"none": "None", "binary": "BinaryAPIResponse", "text": "str"}[response_kind]
        )

        # A response that need not have the envelope property it is unwrapped from returns `None` where it lacks it, as does a method that does not page for a successful response that has no body.
        optional = bool(endpoint.reply.bodiless) and response_kind in ("json", "text", "binary") and not endpoint.page
        unwrapped = response_kind == "json" and self.api.unwrap_field(endpoint) is not None

        if (response_kind == "json" and self.api.unwrap_optional(endpoint)) or (optional and response_kind != "binary"):
            response = f"Optional[{response}]"

        if response.startswith("Optional[") or optional:
            imports.add("from typing import Optional")

        imports |= self.signature_imports(probe, root)
        returned = self.response_node(endpoint) if response_kind in ("json", "stream") else None

        # A union, a literal, or a type that may be null is not a class, so the type system takes it as the type to cast to only through `cast`. An `allOf` is the kind it merges into, as an `allOf` of a union is a union. For a method that always streams, it is the type of each event.
        returned_kind = _kind(self.api.spec, returned) if returned is not None else None

        if returned is not None and returned_kind == "allof":
            returned_kind = _kind(self.api.spec, _merge_all_of(self.api.spec, returned))

        union = (
            returned is not None
            and (returned_kind in ("union", "literal", "single") or _is_nullable(self.api.spec, returned))
        ) or (optional and response_kind == "json" and not unwrapped)

        streaming = self.api.streaming(endpoint)
        flag = next(
            (arg for arg in args if streaming and arg.api == streaming.discriminator and not arg.positional), None
        )
        signature, positional, docs, flag_at = self.signature(args, imports, flag=flag)
        overloads: list[dict[str, object]] = []
        required_args: dict[tuple[str, ...], None] = {}

        # A method whose body is a union of objects has an overload for each, which takes that object's properties, and checks that a call passes the required arguments of one of them.
        body_variants = (self.api.body_variants(endpoint) or []) if flag is None else []

        for name, node in body_variants:
            variant_args = self.arguments(endpoint, probe, variant=node, names=(name,))
            lines, _, documented, _ = self.signature(variant_args, imports, flag=None)
            overloads.append({"signature": lines, "mode": None, "args": "\n\n".join(documented)})
            required_args[tuple(arg.name for arg in variant_args if arg.required and not arg.positional)] = None

        path_args = [arg for arg in args if arg.where == "path"]
        route = endpoint.server + endpoint.route

        # An operation with a server of its own is sent there where the client's base URL is the SDK's, and to the base URL the caller set otherwise, such as a proxy or a mock of the API.
        local = endpoint.route if "//" in endpoint.server else None

        for arg in path_args:
            route = route.replace("{" + arg.api + "}", "{" + arg.name + "}")
            local = local.replace("{" + arg.api + "}", "{" + arg.name + "}") if local is not None else None

        operation = endpoint.operation
        description = str(
            endpoint.config.description
            or operation.get("description")
            or endpoint.config.summary
            or operation.get("summary")
            or ""
        )
        blocks = _paragraphs(_escaped(description)) if description else []
        summary = ""

        # A first sentence that ends on the first line of the wrapped description opens the docstring, and the rest of that line follows it as it was wrapped.
        if blocks and (split := _summary(blocks[0][0])) is not None:
            summary, blocks[0][0] = split

        deprecated = self.api.deprecation(endpoint)
        media = endpoint.body.content_type if endpoint.body else None
        headers = dict(self.api.resource_headers(endpoint.path))

        # A method without a response body accepts any type, as the client otherwise asks for `application/json`.
        if response_kind == "none":
            _set_header(headers, "Accept", "*/*", replace=False)

        # A response that is not `application/json`, such as text or `application/vnd.shelf+json`, is asked for by its own media type, as the client otherwise asks for `application/json`. A JSON response of a media range, such as `*/*`, is asked for as `application/json`.
        if (
            (
                response_kind in ("binary", "text")
                or response_kind == "json"
                and _is_json(endpoint.reply.content_type or "")
            )
            and endpoint.reply.content_type
            and endpoint.reply.content_type != "application/json"
        ):
            _set_header(headers, "Accept", endpoint.reply.content_type, replace=False)

        # A method that always streams asks for the stream, as the client otherwise asks for JSON.
        stream_media = self.api.stream_media(endpoint) if response_kind == "stream" else None

        if stream_media is not None:
            _set_header(headers, "Accept", stream_media[0], replace=False)

        # A body sent as JSON where the call passes no file has its multipart type in the method, where the call passes one.
        sent_as = None if endpoint.body and endpoint.body.json_without_files else media

        # A multipart body of bytes the caller provides is sent as it is, with the media type as its content type.
        if (
            sent_as
            and sent_as.startswith("multipart/")
            and endpoint.body
            and _kind(self.api.spec, endpoint.body.node) != "file"
        ):
            _set_header(headers, "Content-Type", sent_as, replace=True)

        # A media type is sent with its parameters, such as its `charset`.
        elif sent_as and endpoint.body and (sent_as != "application/json" or endpoint.body.parameters):
            parameters = endpoint.body.parameters
            _set_header(headers, "Content-Type", f"{sent_as}; {parameters}" if parameters else sent_as, replace=True)

        timeout = endpoint.config.default_request_options.get("timeout")
        whole = next((arg for arg in args if arg.where == "whole"), None)
        unwrap = self.api.unwrap_field(endpoint)

        if unwrap is not None:
            self.wrappers[unwrap] = self.names.pascal(unwrap) + "Wrapper"

        stream_cls = "Stream"
        event = None
        params_expr = f"{params.module}.{params.cls}"

        if streaming is not None:
            stream_cls = (
                "EventStream" if streaming.synthesize else "JSONLStream" if streaming.protocol == "jsonl" else "Stream"
            )

            if stream_cls != "Stream":
                imports.add(f"from {root}_streaming import {stream_cls}, Async{stream_cls}")

        # A method that streams only when asked has an overload for each value of the parameter that asks.
        if streaming is not None and flag is not None:
            event = self.event_type(endpoint, streaming, imports=imports, root=root)
            base = self.names.pascal(streaming.params_type_name) if streaming.params_type_name else params.cls
            params_expr = f"{params.module}.{base}Streaming if {flag.name} else {params.module}.{base}NonStreaming"
            off_type = "Optional[Literal[False]]" if flag.nullable else "Literal[False]"

            # An overload that requires the flag takes it after the other arguments a call must pass, and documents it there.
            others = [arg for arg in args if arg is not flag]
            at = next(
                (index for index, arg in enumerate(others) if not arg.positional and not arg.required), len(others)
            )
            asking, _, asking_docs, asking_at = self.signature([*others[:at], flag, *others[at:]], imports, flag=flag)
            variants = [
                (f"{flag.name}: {off_type} | Omit = omit,", "json", signature, flag_at, docs),
                (f"{flag.name}: Literal[True],", "stream", asking, asking_at, asking_docs),
                (f"{flag.name}: bool,", "either", asking, asking_at, asking_docs),
            ]
            overloads = [
                {"signature": [*lines[:place], line, *lines[place:]], "mode": mode, "args": "\n\n".join(texts)}
                for line, mode, lines, place, texts in variants
            ]
            signature = [
                *signature[:flag_at],
                f"{flag.name}: {off_type} | Literal[True] | Omit = omit,",
                *signature[flag_at:],
            ]

            # A call that asks for the stream passes the flag as well as the arguments every call must pass.
            needed = tuple(arg.name for arg in args if arg.required and not arg.positional and arg is not flag)
            required_args = {needed: None, (*needed, flag.name): None}

        # A call meets an overload that requires no argument whatever it passes, so nothing is checked.
        if () in required_args:
            required_args = {}

        header_text = any(arg.where == "header" and arg.item != "str" for arg in args)
        self.header_text |= header_text
        query_styles = {arg.api: arg.style for arg in args if arg.where == "query" and arg.style is not None}
        cookies = [arg for arg in args if arg.where == "cookie"]
        header_lines = [f"{_literal(arg.api)}: {self.header_value(arg)}," for arg in args if arg.where == "header"]

        # The cookie parameters are sent together in the `Cookie` header, which the call's own `Cookie` header replaces.
        if cookies:
            imports.add(f"from {root}_qs import cookie_text")
            values = ", ".join(f"{_literal(arg.api)}: {self.transformed(arg)}" for arg in cookies)
            styles = ", ".join(
                f"{_literal(arg.api)}: {repr(arg.style[:2]) if arg.style else repr(('form', True))}" for arg in cookies
            )
            header_lines.append(f'"Cookie": cookie_text({{{values}}}, {{{styles}}}),')

        if query_styles:
            imports.add(f"from {root}_qs import style_query")

        # A form or multipart body whose `encoding` names a property says how to serialize it.
        form_body = None

        if endpoint.body is not None and (endpoint.body.encodings or endpoint.body.part_types):
            imports.add(f"from {root}_qs import FormBody")
            form_body = f"{endpoint.body.encodings!r}, {endpoint.body.part_types!r}"

        if any(arg.where == "header" and arg.style and arg.style[0] == "json" for arg in args):
            imports.add(f"from {root}_utils._json import openapi_dumps")

        path_values = {arg.name: self.path_expression(arg) for arg in path_args}

        if any(value != arg for arg, value in path_values.items()):
            imports.add(f"from {root}_utils import path_value")

        # A method that passes what the client's method for its HTTP method does not take, such as a body with GET or a stream with PATCH, sends its request through the client's `_send`.
        whole_binary = bool(whole and whole.item == "FileContent")
        multipart = bool(media and media.startswith("multipart/")) and not whole_binary

        passes = {"files"} if multipart else set()
        passes |= (
            {"body"} if multipart or any(arg.where == "body" for arg in args) or whole and not whole_binary else set()
        )
        passes |= {"content"} if whole_binary else set()
        passes |= {"stream"} if response_kind == "stream" or flag is not None else set()

        send = endpoint.page is None and not passes <= _HELPER_ARGUMENTS.get(endpoint.verb, _HELPER_ARGUMENTS["query"])
        self.sends |= send
        self.paged_uploads |= endpoint.page is not None and bool(passes & {"files", "content"})

        return {
            "name": endpoint.name,
            "verb": endpoint.verb,
            "route": route,
            "local_route": local,
            # A path parameter that takes a string, such as one of `Union[str, date]`, refuses an empty one, which would leave its segment of the path empty.
            "path_args": [
                (arg.name, "str" in _union_members(arg.signature_type) and not arg.nullable, path_values[arg.name])
                for arg in path_args
            ],
            # A client option fills an argument the call leaves out, and the argument's default applies where the option is not set.
            "fills": [
                (arg.name, self.option_names[option], arg.positional, arg.default)
                for arg in args
                if (option := self.api.filled_by_client(arg.where, arg.api))
            ],
            "security": repr(security) if (security := self.api.endpoint_security(endpoint)) is not None else None,
            "imports": sorted(imports),
            "params_module": params.module,
            "params": params.cls,
            "has_params": bool(probe.classes) or any(arg.where != "path" for arg in args),
            "response": response,
            "response_kind": response_kind,
            "empty_statuses": self.api.empty_statuses(endpoint),
            "optional": optional,
            "union": union,
            "literal": returned_kind == "literal",
            "positional": positional,
            "signature": signature,
            "args": "\n\n".join(docs),
            "takes_arguments": bool(args),
            # The body and query are keyed by Python names, which the parameters class turns into the API's names as it formats each value.
            "body": [f'"{arg.name}": {arg.name}' for arg in args if arg.where == "body"],
            "optional_body": self.api.omittable_body(endpoint),
            # A body the operation requires is sent though it has no property the call can pass, such as an object of no properties.
            "empty_body": endpoint.body is not None
            and endpoint.body.required
            and whole is None
            and not any(arg.where == "body" for arg in args),
            "whole": whole.name if whole else None,
            "whole_type": whole.signature_type if whole else None,
            "whole_null": bool(whole and self.api.null_body(endpoint)),
            "whole_binary": whole_binary,
            "whole_optional": bool(whole and not whole.required),
            "query": [f'"{arg.name}": {arg.name}' for arg in args if arg.where == "query"],
            "query_styles": repr(query_styles) if query_styles else None,
            "headers": header_lines,
            "header_text": header_text,
            "static_headers": list(headers.items()),
            "files": [
                orjson.dumps(path).decode()
                for path in (
                    self.file_paths(endpoint.body.node, top=True, memo={}) if endpoint.body and multipart else []
                )
                if path not in ([], ["<or>"])
            ],
            "array_format": self.api.multipart_array_format(),
            # A multipart body of bytes the caller provides is sent as it is.
            "multipart": multipart,
            "json_without_files": bool(endpoint.body and endpoint.body.json_without_files),
            "send": send,
            "form_body": form_body,
            "page": self.api.page_class(endpoint) if endpoint.page else None,
            "unwrap": self.wrappers.get(unwrap) if unwrap else None,
            "deprecated": _literal(deprecated) if deprecated else None,
            "timeout": _number(_parse_duration(timeout)) if timeout is not None else None,
            "max_retries": endpoint.config.default_request_options.get("max_retries"),
            "idempotency": bool(self.api.config.client_settings.idempotency)
            and endpoint.verb not in ("get", "head", "options"),
            "method_summary": summary,
            "method_doc": "\n\n".join("\n".join("        " + line for line in block) for block in blocks if block),
            "stream_cls": stream_cls,
            "event": event,
            "flag": flag.name if flag else None,
            "overloads": overloads,
            "impl_signature": signature,
            "impl_mode": "either" if flag is not None else None,
            "required_args": [list(names) for names in required_args],
            "params_expr": params_expr,
        }

    # endregion

    # region === Signatures ===
    def signature(
        self, args: list[_Arg], imports: set[str], *, flag: _Arg | None
    ) -> tuple[list[str], list[str], list[str], int]:
        """Return the lines of a method's signature after `*` and before it, the documentation of each argument, and where after `*` the streaming flag `flag` goes, adding the imports the signature needs."""

        signature: list[str] = []
        positional: list[str] = []
        docs: list[str] = []
        flag_at = 0

        for arg in args:
            arg_type = _optional(arg.signature_type) if arg.nullable else arg.signature_type
            filler = self.api.filled_by_client(arg.where, arg.api)

            if arg.nullable:
                imports.add("from typing import Optional")

            if arg is flag:
                flag_at = len(signature)

            elif arg.positional and filler:
                positional.append(f"{arg.name}: {arg_type} | None = None,")

            elif arg.default is not None and not arg.positional and not filler:
                signature.append(f"{arg.name}: {arg_type} = {arg.default},")

            else:
                line = (
                    f"{arg.name}: {arg_type},"
                    if arg.required or arg.positional
                    else f"{arg.name}: {arg_type} | Omit = omit,"
                )
                (positional if arg.positional else signature).append(line)

            arg_text = (arg.description or "").strip()
            left_out = "leaves it out or passes `None`" if arg.positional else "leaves it out"

            # The signature of an argument a client option fills cannot show its default, so its description does.
            if filler and arg.default is not None:
                arg_text += f"\n\nWhere the call {left_out}, the client's `{_identifier(filler)}` is sent, else `{arg.default}`."

            if arg_text.strip():
                docs.append(_arg_doc(arg.name, arg_text.strip()))

        return signature, positional, docs, flag_at

    def signature_imports(self, probe: _Module, root: str) -> set[str]:
        """Return the imports a resource module needs for the types of a signature translated in a module of the `types` package, `root` being the relative path from the resource module to the package."""

        imports: set[str] = set()
        local = probe.root("")

        for line in probe.imports:
            if any(word in line for word in ("Required", "TypedDict", "PropertyInfo", "Annotated")):
                continue

            if line.startswith(f"from {local}"):
                imports.add(line.replace(f"from {local}", f"from {root}", 1))

            # An import within the `types` package goes up one folder for each dot after the first, as from a module of `types/things` to `types/b_param`.
            elif line.startswith("from ."):
                path = line.removeprefix("from ")
                dots = len(path) - len(path.lstrip("."))
                folder = probe.folder[: len(probe.folder) + 1 - dots]
                imports.add(f"from {root}types{''.join('.' + part for part in folder)}.{path[dots:]}")

            else:
                imports.add(line)

        return imports

    def keyword_args(self, props: list[tuple[str, _Node]], required: set[str], probe: _Module) -> list[_Arg]:
        """Return the keyword arguments that pass the properties of an object schema, translated in `probe`. A property whose type is an object declared only inside the schema is taken as a mapping."""

        args: list[_Arg] = []

        for name, prop in props:
            num_declared = len(probe.classes)
            prop_type, nullable, replaced = self.translate(prop, probe, (name,))

            if len(probe.classes) > num_declared:
                del probe.classes[num_declared:]
                probe.imports.add("from typing import Dict")
                prop_type = "Dict[str, object]"

            args.append(
                _Arg(
                    name=_property_name(name),
                    api=name,
                    where="body",
                    signature_type=_signature_type(prop_type),
                    item=prop_type,
                    required=name in required,
                    nullable=nullable,
                    description=self.api.describe(prop, replaced),
                )
            )

        return args

    # endregion

    # region === Webhook and websocket methods ===
    def webhook_method(self, webhook: _Webhook, *, root: str) -> dict[str, object]:
        """Return what the resource template needs to render a webhook method."""

        place = self.webhook_place(webhook.path, webhook.name)
        option = webhook.key_option

        if option is not None and option not in self.api.config.client_settings.opts:
            raise _SpecError(
                "ClientOpt/NotFound",
                f"The webhook method {webhook.name} names the client option {option}, which the config lacks.",
            )

        description = webhook.config.description or webhook.config.summary
        deprecated = self.api.language_text(webhook.config.deprecated)

        return {
            "name": webhook.name,
            "type": place.cls,
            "import": f"from {root}types{''.join('.' + part for part in place.folder)}.{place.module} import {place.cls}",
            "key": self.option_names[option] if option else None,
            "utf8": webhook.key_encoding == "utf-8",
            "doc": "\n\n".join(
                "\n".join("        " + line for line in block) for block in _paragraphs(_escaped(description))
            )
            if description
            else None,
            "deprecated": _literal(deprecated) if deprecated else None,
        }

    def socket_method(self, socket: _Socket, *, root: str) -> dict[str, object]:
        """Return what the resource template needs to render a websocket method and the classes of its connection."""

        server, client, params = self.socket_places(socket)
        imports = {
            f"from {root}types{''.join('.' + part for part in server.folder)}.{server.module} import {server.cls}",
            f"from {root}types{''.join('.' + part for part in client.folder)}.{client.module} import {client.cls}",
        }

        if socket.query is not None:
            imports.add(
                f"from {root}types{''.join('.' + part for part in params.folder)}.{params.module} import {params.cls}"
            )

        # The probe knows the types the resource's methods return, so that a parameter type of the same name is imported under another name.
        probe = _Module(folder=client.folder, name=client.module, is_model=False)
        probe.imported |= self.returned_types(socket.path)
        probe.outside |= set(probe.imported)
        named, query = self.socket_args(socket, probe)
        path_args = list(named.values())
        route = socket.route

        for name, python_name in named.items():
            route = route.replace("{" + name + "}", "{" + python_name + "}")

        cls = self.names.pascal(self.api.socket_names(socket)[1]) + "Connection"
        discriminator = str(_mapping(socket.server_event.schema.get("discriminator")).get("propertyName") or "type")
        namespaces = self.socket_helpers(socket, probe, cls)
        imports |= self.signature_imports(probe, root)
        description = socket.config.description or socket.config.summary
        per_endpoint = self.api.per_endpoint_security()

        return {
            "name": socket.name,
            "cls": cls,
            "route": route,
            "path_args": path_args,
            "query": [arg.name for arg in query],
            "params": params.cls if socket.query is not None else None,
            "signature": [
                *(f"{name}: str," for name in path_args),
                *(
                    f"{arg.name}: {f'Optional[{arg.signature_type}]' if arg.nullable else arg.signature_type},"
                    if arg.required
                    else f"{arg.name}: {f'Optional[{arg.signature_type}]' if arg.nullable else arg.signature_type} | Omit = omit,"
                    for arg in query
                ),
            ],
            "docs": [
                _arg_doc(arg.name, arg.description) for arg in query if arg.description and arg.description.strip()
            ],
            "server": server.cls,
            "client_event": client.cls,
            "discriminator": discriminator,
            "auth_headers": "self._client._auth_headers(None)" if per_endpoint else "self._client.auth_headers",
            "auth_query": "self._client._auth_query(None)" if per_endpoint else None,
            "auth_flow": "self._client._custom_auth(None)" if per_endpoint else "self._client.custom_auth",
            "namespaces": namespaces,
            "imports": sorted(imports),
            "doc": "\n\n".join(
                "\n".join("        " + line for line in block) for block in _paragraphs(_escaped(description))
            )
            if description
            else None,
        }

    def socket_args(self, socket: _Socket, probe: _Module) -> tuple[dict[str, str], list[_Arg]]:
        """Return the Python names of a websocket method's path parameters, by their names in its path, and the arguments of its query, translated in `probe`. Each is named apart from the others and from the names the method uses, and a path parameter named as a query parameter is named with `_path` after it."""

        query = self.keyword_args(*self.api.properties(socket.query), probe) if socket.query is not None else []
        path = list(dict.fromkeys(re.findall(r"\{([^}]+)\}", socket.route)))
        queried = {arg.name for arg in query}
        wanted = [_identifier(name) + ("_path" if _identifier(name) in queried else "") for name in path]
        named = _named_apart([*wanted, *(arg.name for arg in query)], set(_socket_names()[0]))

        for arg, name in zip(query, named[len(path) :], strict=True):
            if name != arg.name:
                self.api.diagnose(
                    "Parameter/DuplicateNames",
                    "warning",
                    f"The query parameter {arg.api} of the websocket {socket.route} has the Python name of another parameter, or of a name the method uses, so it is named {name}.",
                    location=f"websocket {socket.route}",
                )
                arg.name = name

        return dict(zip(path, named[: len(path)], strict=True)), query

    def socket_helpers(self, socket: _Socket, probe: _Module, cls: str) -> list[dict[str, object]]:
        """Return the classes of a websocket connection's event helpers: one for the connection itself, then one for each namespace of the client events' names, with a method for each event."""

        spec = self.api.spec
        separator = socket.config.event_name_separator
        node = socket.client_event
        variants = _variants(spec, node) if _kind(spec, node) in ("union", "single") else [node]
        discriminator = str(_mapping(node.schema.get("discriminator")).get("propertyName") or "type")
        taken = {"send", "recv", "open", "close", "on", "url", "dispatch_events"}
        tree: dict[tuple[str, ...], list[dict[str, object]]] = {(): []}

        # A helper is named by the parts of its event's name, so without a separator no event has one.
        if not separator:
            variants = []

        for variant in variants:
            props, required = self.api.properties(variant)
            values = _enum_values(dict(props)[discriminator].schema) if discriminator in dict(props) else None

            if not values:
                continue

            *namespace, method = str(values[0]).split(separator)
            helpers = [_identifier(part) for part in [*namespace, method]]

            # An event whose helper would take the name of a member of its class, such as `close`, or a private name, such as `_parse` or `__init__`, has no helper, and is sent with `send`. A name that starts with a digit, such as `3d`, keeps its helper, `_3d`.
            private = any(
                helper.startswith("_") and not part[:1].isdigit()
                for helper, part in zip(helpers, [*namespace, method], strict=True)
            )

            if helpers[0] in taken or private:
                continue

            for depth in range(len(namespace) + 1):
                tree.setdefault(tuple(namespace[:depth]), [])

            args = self.keyword_args([(name, prop) for name, prop in props if name != discriminator], required, probe)

            # A field is named apart from the other fields and from the names the helper uses, such as `is_given`.
            for arg, name in zip(args, _named_apart([arg.name for arg in args], set(_socket_names()[1])), strict=True):
                arg.name = name

            description = variant.schema.get("description")
            tree[tuple(namespace)].append(
                {
                    "name": _identifier(method),
                    "value": _literal(values[0]),
                    "discriminator": discriminator,
                    "signature": [
                        f"{arg.name}: {f'Optional[{arg.signature_type}]' if arg.nullable else arg.signature_type},"
                        if arg.required
                        else f"{arg.name}: {f'Optional[{arg.signature_type}]' if arg.nullable else arg.signature_type} | Omit = omit,"
                        for arg in args
                    ],
                    "fields": [(arg.api, arg.name) for arg in args],
                    "doc": _closed(_escaped(description)) if isinstance(description, str) else None,
                }
            )

        children: dict[tuple[str, ...], list[tuple[str, ...]]] = {}

        for namespace in tree:
            if namespace:
                children.setdefault(namespace[:-1], []).append(namespace)

        named: dict[str, tuple[str, ...]] = {}

        for namespace, methods in tree.items():
            _refuse_helper_clashes(
                socket.name,
                namespace,
                [
                    *(str(method["name"]) for method in methods),
                    *(_identifier(child[-1]) for child in children.get(namespace, [])),
                ],
                cls=cls + "".join(self.names.pascal(part) for part in namespace),
                named=named,
            )

        return [
            {
                "cls": cls + "".join(self.names.pascal(part) for part in namespace),
                "root": not namespace,
                "methods": methods,
                "children": [
                    (_identifier(child[-1]), cls + "".join(self.names.pascal(part) for part in child))
                    for child in children.get(namespace, [])
                ],
            }
            for namespace, methods in sorted(tree.items(), key=lambda item: (len(item[0]), item[0]))
        ]

    def header_value(self, arg: _Arg) -> str:
        """Return the expression that sends a header argument as a string: a string as it is, and any other value through the base client's `header_text`, which serializes it in OpenAPI's default style for headers. A value that may contain objects goes first through `maybe_transform`, which renames a mapping's keys to the API's property names and dumps a model as it does in a query or body. Async methods use it too, as only its reading of files, which no header has, differs in `async_maybe_transform`."""

        name = arg.name
        explode = ", explode=True" if arg.style is not None and arg.style[1] else ""

        if arg.style is not None and arg.style[0] == "json":
            text = f"openapi_dumps({self.transformed(arg)}).decode()"

        elif arg.item == "str":
            text = name

        elif arg.item in ("bool", "int", "float"):
            text = f"header_text({name})"

        else:
            text = f"header_text({self.transformed(arg)}{explode})"

        # A header the call leaves out is not sent, and leaves a header of that name, as `omit` would remove it.
        if not arg.required:
            return f"{text} if is_given({name}) else not_given"

        return text

    def transformed(self, arg: _Arg) -> str:
        """Return the expression of an argument whose value may contain objects, through `maybe_transform`, which renames a mapping's keys to the API's property names and serializes dates as ISO 8601, or the argument itself where it is a single value."""

        return (
            arg.name
            if arg.item in ("str", "bool", "int", "float")
            else f"maybe_transform({arg.name}, {arg.signature_type})"
        )

    def path_expression(self, arg: _Arg) -> str:
        """Return the value a path argument is sent as: the argument itself where it is a single value in the `simple` style, which `path_template` encodes, else its text in its style from `path_value`."""

        if arg.style is None:
            return arg.name

        return (
            f'path_value({_literal(arg.api)}, {self.transformed(arg)}, style="{arg.style[0]}", explode={arg.style[1]})'
        )

    # endregion

    # region === Resources ===
    def is_package(self, path: tuple[str, ...]) -> bool:
        """Return whether a resource is a package, as one with an API reference of its own or with resources beneath it that have methods is, rather than a module beside the resources it is with."""

        resource = self.api.resources[path]

        return resource.standalone_api or any((*path, sub) in self.callable for sub in resource.subresources)

    def module_file(self, path: tuple[str, ...]) -> str:
        """Return the path of a resource's module."""

        if self.is_package(path):
            return f"src/{self.package}/resources/{'/'.join(path)}/{path[-1]}.py"

        return f"src/{self.package}/resources/{'/'.join(path)}.py"

    @functools.cached_property
    def resource_classes(self) -> dict[tuple[str, ...], str]:
        """Return the name each resource's classes start from, as `Rates` becomes `RatesResource` and `AsyncRatesResource`, by the resource's path.

        The name is the resource's name in Pascal case. A module that imports one resource's classes imports those of the resources beside it, or of the resource above it and the resources beside that. So a name is numbered apart where one of those resources has its classes' names, as a resource `async_rates` has those of the async classes of a resource `rates`. The resources nearer the top are named first, then those whose names do not start with `Async`, then the rest in the config's order."""

        paths = [path for path in self.api.resources if path and not path[0].startswith("$")]
        ordered = sorted(paths, key=lambda path: (len(path), self.names.pascal(path[-1]).startswith("Async")))
        used: dict[tuple[str, ...], set[str]] = {}
        names: dict[tuple[str, ...], str] = {}

        # A resource is among those beside it in the module that imports them, and is above those nested in it in its own.
        for path in ordered:
            pascal = self.names.pascal(path[-1])
            indexes = (path[:-1], path)
            name = pascal
            number = 1

            while any(taken in used.get(index, ()) for index in indexes for taken in (name, f"Async{name}")):
                number += 1
                name = f"{pascal}{number}"

            for index in indexes:
                used.setdefault(index, set()).update((name, f"Async{name}"))

            names[path] = name

        return names

    def resources(self) -> None:
        """Produce a module for each resource and the package files of the `resources` folder."""

        # A resource whose config sets `custom` has a module written by hand, which Pristine SDK neither produces nor deletes.
        for path, resource in self.api.resources.items():
            if path and path != ("$shared",) and path in self.callable and resource.custom:
                self.custom_files.append(self.module_file(path))

            elif path and path != ("$shared",) and path in self.callable:
                self.resource_module(path)

        self.packages(self.api.config.resources, ())
        top = [name for name in self.api.config.resources if (name,) in self.callable]
        self.files[f"src/{self.package}/resources/__init__.py"] = _TEMPLATES.get_template(
            "resources_init.py.jinja"
        ).render(header=_HEADER, modules=[(f".{name}", self.resource_classes[(name,)]) for name in top])
        self.files["tests/api_resources/__init__.py"] = _HEADER

    def resource_module(self, path: tuple[str, ...]) -> None:
        """Produce the module of a resource with methods, nested resources, or both."""

        file = self.module_file(path)
        root = "." * (file.count("/") - 1)
        methods = [self.method(endpoint, root=root) for endpoint in self.api.endpoints_at.get(path, [])]
        webhooks = [self.webhook_method(webhook, root=root) for webhook in self.api.webhooks_at.get(path, [])]
        sockets = [self.socket_method(socket, root=root) for socket in self.api.sockets_at.get(path, [])]

        subs = [
            (
                sub,
                self.resource_classes[(*path, sub)],
                _docstring(doc, "        ", wrap=False) if (doc := self.api.resource_doc((*path, sub))) else None,
                f".{sub}.{sub}" if self.is_package((*path, sub)) else f".{sub}",
            )
            for sub in self.api.resources[path].subresources
            if (*path, sub) in self.callable
        ]
        imports = sorted(
            {line for method in methods for line in _strings(method["imports"])}
            | {str(webhook["import"]) for webhook in webhooks}
            | {line for socket in sockets for line in _strings(socket["imports"])}
        )
        clash = _clashing_import(set(imports), own=[])

        if clash is not None:
            raise _SpecError(
                "Model/GeneratedNameClash",
                f"The resource {'.'.join(path)} would use two types named {clash}; rename a model in the config, or use the `naming` extension, so that they differ.",
            )

        doc = self.api.resource_doc(path)
        self.files[file] = _TEMPLATES.get_template("resource.py.jinja").render(
            header=_HEADER,
            repository=self.repository,
            client=self.client,
            project=self.project,
            webhooks_extra=self.extra_name("standardwebhooks"),
            cls=self.resource_classes[path],
            # The response views take the resource under its name, which gains a trailing underscore where it would hide `self` or a wrapper their methods call.
            attr=f"{path[-1]}_" if path[-1] == "self" or path[-1].endswith("_response_wrapper") else path[-1],
            root=root,
            types="".join(f".{part}" for part in self.types_folder(path)),
            methods=methods,
            aliases=self.method_aliases(path, methods),
            webhooks=webhooks,
            sockets=sockets,
            header_text=any(method["header_text"] for method in methods),
            imports=imports,
            subs=subs,
            class_doc=_docstring(doc, "    ", wrap=False) if doc and doc.strip() else None,
            pages=sorted({str(method["page"]) for method in methods if method["page"]}),
            modules=sorted({str(method["params_module"]) for method in methods if method["has_params"]}),
            wrappers=sorted({str(method["unwrap"]) for method in methods if method["unwrap"]}),
        )

    def method_aliases(self, path: tuple[str, ...], methods: list[dict[str, object]]) -> list[dict[str, object]]:
        """Return what the templates need to render the method aliases of a resource: each is its method under another name, deprecated where the alias or its method is."""

        by_name = {method["name"]: method for method in methods}
        aliases: list[dict[str, object]] = []

        for alias in self.api.method_aliases_at.get(path, []):
            if alias.to not in by_name:
                raise ValueError(
                    f"The alias {alias.name} points to {alias.to}, which is not an HTTP method of its resource."
                )

            target = by_name[alias.to]
            aliases.append(
                target
                | {
                    "name": alias.name,
                    "to": alias.to,
                    "own_deprecation": _literal(alias.deprecated) if alias.deprecated else None,
                    "deprecated": _literal(alias.deprecated) if alias.deprecated else target["deprecated"],
                }
            )

        return aliases

    def extra_name(self, package: str) -> str:
        """Return the name of the optional dependency group that installs `standardwebhooks` or `websockets`."""

        option = "standardwebhooks_extra_name" if package == "standardwebhooks" else "websockets_extra_name"
        name = str(self.target.options.get(option) or ("webhooks" if package == "standardwebhooks" else "websockets"))

        # An extra's name is a name of a distribution, which PEP 508 limits to letters, digits, and `.`, `_`, or `-` between them.
        if not re.fullmatch(r"[A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?", name):
            raise ValueError(f"`targets.python.options.{option}` is {name!r}, which is not the name of an extra.")

        return name

    def packages(self, resources: dict[str, _Resource], path: tuple[str, ...]) -> None:
        """Produce the `__init__.py` files beneath a level of resources."""

        for name, resource in resources.items():
            here = (*path, name)

            if name in ("$client", "$shared") or here not in self.api.resources:
                continue

            folder = "/".join(here)
            is_package = self.is_package(here)

            # A resource that is a package has a test folder.
            if is_package:
                self.files[f"tests/api_resources/{folder}/__init__.py"] = _HEADER

            # A resource without methods has a folder only for its API reference of its own.
            if here not in self.callable:
                if resource.standalone_api:
                    self.files[f"src/{self.package}/resources/{folder}/__init__.py"] = _HEADER

            elif is_package:
                # A nested resource with an API reference of its own is not exported from the package of the resource above it.
                modules = [
                    (f".{sub}", self.resource_classes[(*here, sub)])
                    for sub, child in resource.subresources.items()
                    if (*here, sub) in self.callable and not child.standalone_api
                ]
                modules.append((f".{name}", self.resource_classes[here]))
                self.files[f"src/{self.package}/resources/{folder}/__init__.py"] = _TEMPLATES.get_template(
                    "resources_init.py.jinja"
                ).render(header=_HEADER, modules=modules)

            self.packages(resource.subresources, here)

    # endregion

    # region === API tests ===
    def tests(self) -> None:
        """Produce the API tests of each resource's methods."""

        by_path: dict[tuple[str, ...], list[_Endpoint]] = {}

        for endpoint in self.endpoints:
            by_path.setdefault(endpoint.path, []).append(endpoint)

        for path, endpoints in by_path.items():
            name = path[-1] if path else "client"
            file = f"tests/api_resources/{'/'.join((*path[:-1], f'test_{name}.py'))}"

            # The API tests of a resource written by hand are written by hand too.
            if path in self.api.resources and self.api.resources[path].custom:
                self.custom_files.append(file)

                continue

            # A method for which no value of a parameter or the body can be made has no test that type-checks, so it has none.
            imports: dict[str, set[str]] = {}
            methods = [
                case
                for endpoint in endpoints
                if self.api.unmade(endpoint) is None
                for case in self.test_method(endpoint, imports)
            ]

            if not methods:
                continue

            self.files[file] = _TEMPLATES.get_template("test_resource.py.jinja").render(
                header=_HEADER,
                package=self.package,
                client=self.client,
                cls=self.names.pascal(name),
                access=".".join(path),
                # A method of the client cannot keep its result in `client`, which names the client.
                variable=_example_variable(self.names.singular(name), client="client") if path else "result",
                methods=methods,
                imports=[(module, sorted(names)) for module, names in sorted(imports.items())],
                disabled=self.api.config.settings.disable_mock_tests,
                omit_headers=self.api.config.client_settings.omit_pristine_sdk_headers,
            )

    def test_method(
        self, endpoint: _Endpoint, imports: dict[str, set[str]], *, overload: tuple[int, str, _Node] | None = None
    ) -> list[dict[str, object]]:
        """Return what the test template needs to render the tests of a method, adding the imports they need. A method that streams only when asked is tested both ways, and one whose body is a union of objects is tested with each overload. `overload` is the number of the overload being tested, the name of its parameters type, and the variant of the body it takes."""

        variants = self.api.body_variants(endpoint) if overload is None else None

        # An overload for whose variant no value can be made that the body allows has no tests.
        if variants:
            return [
                case
                for number, (name, node) in enumerate(variants, 1)
                if self.api.unmade(endpoint, variant=node) is None
                for case in self.test_method(endpoint, imports, overload=(number, name, node))
            ]

        params = self.params_place(endpoint)
        module = _Module(folder=params.folder, name=params.module, is_model=False)
        variant = overload[2] if overload is not None else None
        args = self.arguments(endpoint, module, variant=variant, names=overload[1:2] if overload is not None else ())

        # The test with only the required arguments passes only the required properties of each object, and the test with all of them passes every property. The arguments of one call share the schemas their objects have met, so that a model met again in a later argument has only the properties it must have.
        calls: list[dict[str, object]] = []

        for fill in ("required", "every"):
            reached: set[str] = set()
            calls.append(
                {
                    arg.name: self.api.example(
                        endpoint,
                        arg.where,
                        arg.api,
                        names=self.param_fields,
                        variant=variant,
                        dates=True,
                        fill=fill,
                        reached=reached,
                    )
                    for arg in args
                }
            )

        values, every = calls
        response_kind = self.api.response_kind(endpoint)
        node = self.response_node(endpoint)
        response = None

        # pytest collects a class of a test module whose name starts with `Test`, so a type of that name is imported by another.
        if response_kind in ("json", "stream") and node is not None:
            place = self.places[node.pointer] if node.pointer in self.places else self.response_place(endpoint)
            response = f"_{place.cls}" if place.cls.startswith("Test") else place.cls
            imported = f"{place.cls} as {response}" if response != place.cls else place.cls
            imports.setdefault(".".join((self.package, "types", *place.folder)), set()).add(imported)

        # A method returns text as a string, and a JSON response with no schema as whatever value it contains.
        elif response_kind in ("text", "json"):
            response = "str" if response_kind == "text" else "object"

        page = self.api.page_class(endpoint) if endpoint.page else None

        if page is not None:
            imports.setdefault(f"{self.package}.pagination", set()).update({f"Sync{page}", f"Async{page}"})

        filled = self.api.filled(
            endpoint, [arg.api for arg in args if arg.where == "body" and not arg.required], variant=variant
        )
        required = [arg for arg in args if arg.required or arg.positional or arg.where == "body" and arg.api in filled]
        needed = {arg.name for arg in required}
        passable = self.api.passable(
            endpoint, [(arg.where, arg.api, arg.name in needed) for arg in args], variant=variant
        )
        kept = [arg for arg in args if arg.name in needed or (arg.where, arg.api) in passable]
        parsers = _date_parsers([*(values[arg.name] for arg in required), *(every[arg.name] for arg in kept)])

        # A test passes each date or date and time as one, parsed from its text.
        if parsers:
            imports.setdefault(f"{self.package}._utils", set()).update(parsers)

        path_args = [
            arg
            for arg in args
            if arg.where == "path" and "str" in _union_members(arg.signature_type) and not arg.nullable
        ]
        route = endpoint.route

        # A test passes a positional argument by keyword where the method takes another, so that the call names what each value is.
        by_keyword = len(args) > 1

        for arg in args:
            if arg.where == "path":
                route = route.replace("{" + arg.api + "}", _path_example(arg.api, values[arg.name], arg.style))

        streaming = self.api.streaming(endpoint)
        flag = next(
            (arg for arg in args if streaming and arg.api == streaming.discriminator and not arg.positional), None
        )

        # The test with only the required arguments leaves out the streaming flag, which the streamed test passes. The test with all the arguments passes the flag in both cases.
        passed = {(arg.where, arg.api) for arg in required if arg is not flag}
        passed_by_all = {(arg.where, arg.api) for arg in kept}
        cannot_stream = (
            "The mock server sends a streamed response only from a string, which its schema does not provide"
            if response_kind == "stream" and not self.api.mock_streams(endpoint)
            else None
        )

        # The tests that check responses strictly would reject a body the mock server makes that the response's schema does not allow.
        answers_invalid = (
            "The mock server may answer with a body that the response's schema does not allow"
            if self.api.mock_answers_invalid(endpoint)
            else None
        )
        case: dict[str, object] = {
            "name": endpoint.name,
            "test_name": endpoint.name,
            "suffix": f"_overload_{overload[0]}" if overload is not None else "",
            "verb": endpoint.verb,
            "mock_route": route,
            "required": [_test_argument(arg, values[arg.name], use_keyword=by_keyword) for arg in required],
            "everything": [_test_argument(arg, every[arg.name], use_keyword=by_keyword) for arg in kept],
            "optional": any(not arg.required and not arg.positional for arg in kept),
            "response": response,
            "response_kind": response_kind,
            "page": page,
            "path_args": [arg.name for arg in path_args],
            "path_calls": {
                tested.name: [
                    (arg.name, _test_argument(arg, "" if arg is tested else values[arg.name], use_keyword=by_keyword))
                    for arg in required
                ]
                for tested in path_args
            },
            "skip": self.api.skip_reason(endpoint, passed=passed) or answers_invalid or cannot_stream,
            "skip_all": self.api.skip_reason(endpoint, passed=passed_by_all) or answers_invalid or cannot_stream,
            "deprecated": self.api.deprecation(endpoint) is not None,
        }

        if flag is None:
            return [case]

        # The first case, of the first overload, leaves the stream off, and the second turns it on. The flag takes its place among the other arguments: where it is optional in the first, and after the required ones in the second, which requires it.
        rest = [arg for arg in kept if arg is not flag]
        plain = case | {
            "suffix": "_overload_1",
            "required": [
                _test_argument(arg, values[arg.name], use_keyword=by_keyword) for arg in required if arg is not flag
            ],
            "everything": [
                f"{flag.name}=False," if arg is flag else _test_argument(arg, every[arg.name], use_keyword=by_keyword)
                for arg in kept
            ],
            "path_calls": {
                tested.name: [
                    (arg.name, _test_argument(arg, "" if arg is tested else values[arg.name], use_keyword=by_keyword))
                    for arg in required
                    if arg is not flag
                ]
                for tested in path_args
            },
        }
        streamed = case | {
            "suffix": "_overload_2",
            "required": [
                *(_test_argument(arg, values[arg.name], use_keyword=by_keyword) for arg in required if arg is not flag),
                f"{flag.name}=True,",
            ],
            "everything": [
                *(_test_argument(arg, every[arg.name], use_keyword=by_keyword) for arg in rest if arg in required),
                f"{flag.name}=True,",
                *(_test_argument(arg, every[arg.name], use_keyword=by_keyword) for arg in rest if arg not in required),
            ],
            "optional": any(not arg.required and not arg.positional for arg in rest),
            "response_kind": "stream",
            "path_calls": {
                tested.name: [
                    *(
                        (
                            arg.name,
                            _test_argument(arg, "" if arg is tested else values[arg.name], use_keyword=by_keyword),
                        )
                        for arg in required
                        if arg is not flag
                    ),
                    (flag.name, f"{flag.name}=True,"),
                ]
                for tested in path_args
            },
            "skip": self.api.skip_reason(endpoint, passed=passed | {(flag.where, flag.api)}) or cannot_stream,
            "skip_all": self.api.skip_reason(endpoint, passed=passed_by_all) or cannot_stream,
        }

        return [plain, streamed]

    # endregion

    # region === Client ===
    def client_file(self) -> None:
        """Produce `_client.py`, with the client's options, authentication, environments, and resources."""

        resources = []

        for name, resource in self.api.config.resources.items():
            if name in ("$client", "$shared") or (name,) not in self.callable:
                continue

            module = self.module_file((name,)).removeprefix(f"src/{self.package}").removesuffix(".py").replace("/", ".")
            doc = self.api.resource_doc((name,))
            resources.append(
                {
                    "name": name,
                    "cls": self.resource_classes[(name,)],
                    "module": module,
                    "doc": _docstring(doc, "        ", wrap=False) if doc and doc.strip() else None,
                }
            )

        client_methods = [self.method(endpoint, root=".") for endpoint in self.endpoints if not endpoint.path]
        query = self.api.config.query_settings
        self.files[f"src/{self.package}/_client.py"] = _TEMPLATES.get_template("client.py.jinja").render(
            header=_HEADER,
            package=self.package,
            client=self.client,
            env=self.env,
            resources=resources,
            methods=client_methods,
            aliases=self.method_aliases((), client_methods),
            imports=sorted({line for method in client_methods for line in _strings(method["imports"])}),
            pages=sorted({str(method["page"]) for method in client_methods if method["page"]}),
            modules=sorted({str(method["params_module"]) for method in client_methods if method["has_params"]}),
            wrappers=sorted({str(method["unwrap"]) for method in client_methods if method["unwrap"]}),
            querystring=f'array_format="{query.array_format}"'
            + (f', nested_format="{query.nested_format}"' if query.nested_format != "brackets" else ""),
            **self.client_settings,
        )

    @functools.cached_property
    def option_names(self) -> dict[str, str]:
        """The Python name of each client option, by its name in the config. A name the client's classes or constructors use, such as `timeout`, or another option's name gains a trailing underscore."""

        settings = self.api.config.client_settings
        root = [endpoint.name for endpoint in self.endpoints if not endpoint.path]
        taken = _CLIENT_NAMES | {
            self.client + "Error",
            *root,
            *(name for name in self.api.config.resources if (name,) in self.callable),
        }
        names = _named_apart([_identifier(name) for name in settings.opts], set(taken))

        for name, python_name in zip(settings.opts, names, strict=True):
            if python_name != _identifier(name):
                self.api.diagnose(
                    "Python/NameNotAllowed",
                    "warning",
                    f"The client option {name} has the name of a setting, attribute, or method of the client, or of another option, so it is named {python_name}.",
                    location=f"client_settings.opts.{name}",
                )

        return dict(zip(settings.opts, names, strict=True))

    @functools.cached_property
    def client_settings(self) -> dict[str, object]:
        """What the client template needs about options, authentication, environments, and defaults."""

        config = self.api.config
        settings = config.client_settings
        options = []
        coerce = {"bool": "maybe_coerce_boolean", "int": "maybe_coerce_integer", "float": "maybe_coerce_float"}

        for name, opt in settings.opts.items():
            python_name = self.option_names[name]
            option_type = {"string": "str", "boolean": "bool", "number": "float", "integer": "int"}[opt.type]
            env_value = f"os.environ.get({_literal(opt.read_env)})"
            options.append(
                {
                    "name": python_name,
                    "type": option_type,
                    "annotation": f"{option_type} | None" if opt.nullable else option_type,
                    "nullable": opt.nullable,
                    "env": opt.read_env,
                    "read_env": f"{coerce[option_type]}({env_value})" if option_type in coerce else env_value,
                    "default": _literal(opt.default) if opt.default is not None else None,
                    "description": opt.description,
                }
            )

        environments = dict(config.environments)
        auth = self.authentication

        # A variable that an option fills stays a placeholder in each environment's URL, which the option's value replaces when the client picks it.
        fills = self.api.server_options()

        return {
            "options": options,
            "env_options": [option for option in options if option["env"]],
            "environments": {
                name: self.api.server_url(url, lambda option: "{" + option + "}") for name, url in environments.items()
            },
            "server_fill": "".join(
                f'.replace("{{{option}}}", {self.option_names[option]})' for option in fills.values()
            ),
            # A method whose operation has a server of its own sends its request there only where the client chose its base URL, which a copy then chooses again.
            "base_url_chosen": bool(fills) or any("//" in endpoint.server for endpoint in self.endpoints),
            "base_url": self.api.server_url(
                next(iter(environments.values()), "http://localhost"),
                lambda option: "{" + self.option_names[option] + "}",
            ),
            "default_headers": list(settings.default_headers.items()),
            "omit_headers": settings.omit_pristine_sdk_headers,
            # A Boolean option is sent as `true` or `false`, as a method's Boolean header argument is. One that can be `None` is sent where it is set.
            "header_options": [
                (
                    opt.send_in_header,
                    _present((self.option_names[name], opt.nullable)),
                    f"str(self.{self.option_names[name]}).lower()"
                    if opt.type == "boolean"
                    else f"str(self.{self.option_names[name]})",
                )
                for name, opt in settings.opts.items()
                if opt.send_in_header and not opt.auth
            ],
            **auth,
            "idempotency_header": (settings.idempotency or {}).get("header"),
            "timeout": _default_timeout(self.api),
        }

    @functools.cached_property
    def authentication(self) -> _Authentication:
        """What the client template needs to send credentials. That is the body of `auth_headers`, or of `_auth_headers` where each method names its schemes; the query parameters that send credentials; and the `httpx.Auth` of each scheme that needs a flow of requests, such as OAuth client credentials or digest."""

        config = self.api.config
        schemes = self.api.security_schemes()
        per_endpoint = self.api.per_endpoint_security()
        by_scheme: dict[str, dict[str, tuple[str, bool]]] = {}

        for name, opt in config.client_settings.opts.items():
            if opt.auth:
                by_scheme.setdefault(str(opt.auth["security_scheme"]), {})[opt.auth.get("role", "value")] = (
                    self.option_names[name],
                    opt.nullable,
                )

        blocks: list[tuple[str, list[str]]] = []
        query: list[tuple[str, str, str, str]] = []
        flows: list[tuple[str, str, str, str]] = []
        compact: str | None = None
        spelling = {"authorization": "Authorization"}

        for scheme_name, roles in by_scheme.items():
            # The config's own check makes sure every scheme is defined and its options have the roles its kind takes.
            scheme = schemes[scheme_name]
            options = {**scheme, **_mapping(_ext(scheme, "auth"))}
            scheme_type, http = _scheme_kind(scheme)
            attribute = f"_{self.names.snake(scheme_name).removesuffix('_auth')}_auth"

            token_url = self.api.token_url(scheme_name)

            # An OAuth scheme with a client credentials flow fetches its access token. One that fetches none, such as one whose token a person gets by signing in, takes its access token as a bearer token, below.
            if token_url is not None:
                client_id, client_secret = roles["client_id"][0], roles["client_secret"][0]
                flows.append(
                    (
                        scheme_name,
                        attribute,
                        _present(roles["client_id"], roles["client_secret"]),
                        f"ClientCredentialsAuth(token_url={token_url!r}, base_url=lambda: self.base_url, client_id=self.{client_id}, client_secret=self.{client_secret})",
                    )
                )

                continue

            if scheme_type == "http" and http == "digest":
                username, password = roles["username"][0], roles["password"][0]
                flows.append(
                    (
                        scheme_name,
                        attribute,
                        _present(roles["username"], roles["password"]),
                        f"httpx.DigestAuth(self.{username}, self.{password})",
                    )
                )

                continue

            if scheme_type == "apikey" and scheme.get("in") == "query":
                query.append(
                    (str(scheme.get("name")), f"self.{roles['value'][0]}", scheme_name, _present(roles["value"]))
                )

                continue

            # A basic credential without a password, as when there is no password option or it is not set, is the username alone, with an empty password.
            if scheme_type == "http" and http == "basic":
                username = roles["username"][0]
                condition = _present(roles["username"])
                password = ""

                if "password" in roles:
                    secret, optional = roles["password"]
                    password = f"{{self.{secret} or ''}}" if optional else f"{{self.{secret}}}"

                scheme_keyword = _fstring_text(str(options.get("scheme_keyword") or "Basic"))
                encoded = (
                    "{credentials}"
                    if options.get("disable_base64")
                    else "{base64.b64encode(credentials.encode()).decode('ascii')}"
                )
                pair = f"{{self.{username}}}:{password}"
                sent = [f'credentials = f"{pair}"', f'headers["Authorization"] = f"{scheme_keyword} {encoded}"']
                blocks.append(
                    (scheme_name, [f"if {condition}:", *("    " + line for line in sent)] if condition else sent)
                )

                continue

            value, nullable = roles["value"]

            # An API key in a cookie is sent in the `Cookie` header, as the client sends no other cookie.
            if scheme_type == "apikey" and scheme.get("in") == "cookie":
                header, template = "Cookie", f"{_fstring_text(str(scheme.get('name')))}={{_encode({value})}}"

            elif scheme_type == "apikey":
                header, template = str(scheme.get("name")), f"{{{value}}}"

            else:
                scheme_keyword = _fstring_text(str(options.get("scheme_keyword") or "Bearer"))
                header, template = "Authorization", f"{scheme_keyword} {{{value}}}"

            # Header names are compared without regard to case, as HTTP and the TypeScript client compare them, so a later credential replaces an earlier one of the same header whatever its case.
            header = spelling.setdefault(header.lower(), header)

            if len(by_scheme) == 1 and not nullable and not per_endpoint:
                compact = f'        {value} = self.{value}\n        return {{{_literal(header)}: f"{template}"}}'

            sent = [f"{value} = self.{value}", f'headers[{_literal(header)}] = f"{template}"']
            blocks.append(
                (
                    scheme_name,
                    [f"if self.{value} is not None:", *("    " + line for line in sent)] if nullable else sent,
                )
            )

        # Where each method names its schemes, every block runs only for a scheme the request allows.
        if per_endpoint:
            blocks = [
                (name, [f"if security is None or {name!r} in security:", *("    " + line for line in block_lines)])
                for name, block_lines in blocks
            ]

        lines = [line for _, block_lines in blocks for line in block_lines]
        body = compact or (
            "\n".join("        " + line for line in ["headers: dict[str, str] = {}", *lines, "return headers"])
            if lines
            else None
        )

        return {
            "auth_headers": body,
            "auth_query": query,
            "auth_flows": flows,
            "security_options": per_endpoint,
        }

    # endregion

    # region === API reference ===
    def reference(self, path: tuple[str, ...]) -> dict[str, object]:
        """Return what the API reference templates need to render a resource."""

        folder = self.types_folder(path)
        methods = []

        for endpoint in self.api.endpoints_at.get(path, []):
            params = self.params_place(endpoint)
            node = self.response_node(endpoint)
            response_kind = self.api.response_kind(endpoint)

            # A method is shown with its positional arguments, and its parameters where it has a module of them, returning what it is annotated to return.
            returns = {"none": "None", "binary": "BinaryAPIResponse", "text": "str"}.get(response_kind, "object")

            if node is not None and response_kind in ("json", "stream"):
                place = self.places[node.pointer] if node.pointer in self.places else self.response_place(endpoint)
                link = (
                    f'<a href="./src/{self.package}/types/{"/".join((*place.folder, place.module))}.py">{place.cls}</a>'
                )
                page = (
                    f"Sync{self.api.page_class(endpoint)}"
                    if endpoint.page
                    else "Stream"
                    if response_kind == "stream"
                    else None
                )
                returns = f"{page}[{link}]" if page else link

            # A method that a successful response without a body may answer returns `None` for it, and a page of no items where it pages.
            if endpoint.reply.bodiless and response_kind in ("json", "text", "binary") and not endpoint.page:
                returns = f"Optional[{returns}]"

            args = self.arguments(endpoint, _Module(folder=params.folder, name=params.module, is_model=False))
            params_file = f"src/{self.package}/types/{'/'.join((*folder, params.module))}.py"
            keywords = [arg.name for arg in args if arg.where == "path" and not arg.positional]
            call = [arg.name for arg in args if arg.positional] + (["\\*", *keywords] if keywords else [])
            call += (
                [f'\\*\\*<a href="{params_file}">params</a>']
                if params_file in self.files and any(arg.where != "path" for arg in args)
                else []
            )
            methods.append(
                {
                    "line": f'- <code title="{endpoint.verb} {endpoint.route}">client.{".".join(path)}.<a href="./{self.module_file(path)}">{endpoint.name}</a>({", ".join(call)}) -> {returns}</code>'
                }
            )

        models = {self.places[entry.pointer].cls for entry in self.api.models_at.get(path, [])}
        models |= {self.names.pascal(alias.name) for alias in self.api.model_aliases_at.get(path, [])}
        resource_file = self.module_file(path) if path in self.callable and path != ("$shared",) else ""

        # A webhook or websocket method has a line of its own, as it takes no parameters type.
        for webhook in self.api.webhooks_at.get(path, []):
            place = self.webhook_place(path, webhook.name)
            file = f"src/{self.package}/types/{'/'.join((*place.folder, place.module))}.py"
            call = "payload, headers" if webhook.key_option else "payload"
            methods.append(
                {
                    "line": f'- <code>client.{".".join(path)}.<a href="./{resource_file}">{webhook.name}</a>({call}) -> <a href="./{file}">{place.cls}</a></code>'
                }
            )
            models.add(place.cls)
            models |= {
                self.webhook_place(path, self.names.snake(event)).cls
                for event, node in webhook.events
                if node.pointer not in self.places
            }

        for socket in self.api.sockets_at.get(path, []):
            server, _, _ = self.socket_places(socket)
            cls = self.names.pascal(self.api.socket_names(socket)[1]) + "Connection"
            methods.append(
                {
                    "line": f'- <code title="websocket {socket.route}">client.{".".join(path)}.<a href="./{resource_file}">{socket.name}</a>({"\\*\\*params" if "{" in socket.route or socket.query is not None else ""}) -> {cls}</code>'
                }
            )
            models.add(server.cls)

        for endpoint in self.api.endpoints_at.get(path, []):
            node = self.response_node(endpoint)

            if node is not None and node.pointer not in self.places and self.api.response_kind(endpoint) == "json":
                models.add(self.response_place(endpoint).cls)

        # NOTE(design): A heading of the API reference is the resource's class name, so that a config's `v1: {pascal: v1}` produces `# v1`.
        return {
            "title": self.resource_classes[path],
            "types_module": ".".join((self.package, "types", *folder)),
            "types": sorted(models),
            "methods": methods,
        }

    def reference_md(self, resource: _Resource, path: tuple[str, ...], *, level: int) -> str:
        """Return the API reference of a resource under a heading of the provided level, with each resource beneath it under the next level: as a link where it has an API reference of its own, and in full otherwise."""

        text = (
            _TEMPLATES.get_template("api.md.jinja")
            .render(section=self.reference(path), level=level, package=self.package)
            .rstrip("\n")
        )

        for sub, child in resource.subresources.items():
            here = (*path, sub)

            if here not in self.api.resources:
                continue

            if child.standalone_api:
                text += f"\n\n{'#' * (level + 1)} [{self.resource_classes[here]}](src/{self.package}/resources/{'/'.join(here)}/api.md)"

            else:
                text += "\n\n" + self.reference_md(child, here, level=level + 1)

        return text

    def api_files(self) -> None:
        """Produce `api.md` and the `api.md` of each resource that has one of its own."""

        resources = {
            name: resource
            for name, resource in self.api.config.resources.items()
            if name not in ("$client", "$shared") and (name,) in self.api.resources
        }
        shared = sorted(
            place.cls for pointer, place in self.places.items() if self.api.models[pointer].path == ("$shared",)
        )
        parts = (
            [f"# Shared Types\n\n```python\nfrom {self.package}.types import {', '.join(shared)}\n```"]
            if shared
            else []
        )

        # A resource with an API reference of its own is a link to it.
        for name, resource in resources.items():
            if resource.standalone_api:
                parts.append(f"# [{self.resource_classes[(name,)]}](src/{self.package}/resources/{name}/api.md)")

            else:
                parts.append(self.reference_md(resource, (name,), level=1))

        self.files["api.md"] = "\n\n".join(parts) + "\n"
        self.standalone(resources, ())

    def standalone(self, resources: dict[str, _Resource], path: tuple[str, ...]) -> None:
        """Produce the `api.md` of each resource beneath a level of resources that has one of its own."""

        for name, resource in resources.items():
            here = (*path, name)

            if here not in self.api.resources:
                continue

            if resource.standalone_api:
                self.files[f"src/{self.package}/resources/{'/'.join(here)}/api.md"] = (
                    self.reference_md(resource, here, level=1) + "\n"
                )

            self.standalone(resource.subresources, here)

    # endregion

    # region === README, code samples, and statistics ===
    def readme_example(self, key: str, *, fallback: dict[str, object] | None = None) -> dict[str, object] | None:
        """Return what the README template needs to show an example request, or `fallback` if the config has none."""

        if (example := self.api.example_request(key)) is None:
            return fallback

        return self.example_of(*example, key=key)

    def example_of(self, endpoint: _Endpoint, raw: dict[str, object], *, key: str = "default") -> dict[str, object]:
        """Return what an example needs to call a method, with the parameters `raw` names or example values of the required ones."""

        node = self.response_node(endpoint)

        # A write-only property is never in a response, so its model does not have one.
        props = [
            (name, prop)
            for name, prop in (
                self.api.properties(node)[0]
                if node is not None and _kind(self.api.spec, node) in ("object", "allof")
                else []
            )
            if not prop.schema.get("writeOnly")
        ]
        place = self.params_place(endpoint)
        module = _Module(folder=place.folder, name=place.module, is_model=False)
        variants = self.api.body_variants(endpoint)

        # A body that is a union of objects is passed as one of its variants, as an overload takes it.
        chosen = self.api.example_variant(endpoint, variants) if variants else None
        variant = chosen[1] if chosen else None
        args = (
            self.arguments(endpoint, module, variant=chosen[1], names=(chosen[0],))
            if chosen
            else self.arguments(endpoint, module)
        )

        # The example's arguments are kept by their Python names, as two arguments may have one name in the API, such as a path parameter `id` and a property `id` of the body. A name the config sets is the API's, and stands for the first argument of that name.
        by_api: dict[str, _Arg] = {}

        for arg in args:
            by_api.setdefault(arg.api, arg)

        # The parameters the config names are passed as a call passes them, each by the schema of its argument: of its property of the body, the whole body, or its parameter.
        if raw.get("params"):
            body = endpoint.body
            nodes = {(param.where, param.name): param.node for param in endpoint.params}
            flat = variant or self.api.body_object(body)
            nodes |= {("body", name): prop for name, prop in self.api.properties(flat)[0]} if flat else {}
            nodes |= {("whole", arg.api): body.node for arg in args if arg.where == "whole" and body}
            params = {
                by_api[name].name if name in by_api else name: self.api.passed(
                    nodes.get((by_api[name].where, name)) if name in by_api else None, value, names=self.param_fields
                )
                for name, value in _mapping(raw["params"]).items()
            }

        else:
            params = {}

        # A required argument the config leaves out is passed its example value, so that the call is one the method takes, as are the optional ones the body's `minProperties` needs.
        filled = self.api.filled(
            endpoint, [arg.api for arg in args if arg.where == "body" and not arg.required], variant=variant
        )

        for arg in args:
            if (arg.required or arg.positional or arg.where == "body" and arg.api in filled) and arg.name not in params:
                params[arg.name] = self.api.example(
                    endpoint, arg.where, arg.api, names=self.param_fields, variant=variant
                )

        # The example uploads a file through the first argument that is one, or else the first that is a list of them.
        file_arg = next((arg for arg in args if arg.item == "FileTypes"), None) or next(
            (arg for arg in args if arg.item.endswith("[FileTypes]")), None
        )
        file_api = _text(raw.get("file_param")) or (file_arg.api if file_arg is not None else None)
        file_param = by_api[file_api].name if file_api in by_api else file_api
        file_list = file_arg is not None and file_arg.name == file_param and file_arg.item != "FileTypes"

        if key == "file_uploads" and file_param is not None:
            params.pop(file_param, None)

        streaming = self.api.streaming(endpoint) if key == "streaming" else None

        # The streaming example of a method that streams only when asked asks for the stream.
        if streaming is not None and streaming.discriminator:
            discriminator = by_api.get(streaming.discriminator)
            params.setdefault(discriminator.name if discriminator else streaming.discriminator, True)

        positional = [params.pop(arg.name) for arg in args if arg.positional and arg.name in params]
        variable = str(
            raw.get("assign_to")
            or _example_variable(
                self.places[node.pointer].module
                if node is not None and node.pointer in self.places
                else self.names.singular(endpoint.path[-1] if endpoint.path else endpoint.name),
                client=self.api.config.client_settings.default_client_example_name,
            )
        )
        named = _example_variable(
            self.names.singular(endpoint.path[-1]) if endpoint.path else endpoint.name,
            client=self.api.config.client_settings.default_client_example_name,
        )

        shown = self.api.shown_property(endpoint, raw, [name for name, _ in props])
        shown = _field_name(shown) if shown else None
        page = _mappings(endpoint.page.get("response")) if endpoint.page else {}
        items = _page_items(endpoint.page) if endpoint.page else ()
        items_field = _page_fields("", page, items=items)[2].get(items, items) if endpoint.page else None

        # A method that pages returns a page, which shows its items rather than a property of one, and a method that always streams returns a stream, which has no property.
        if endpoint.page:
            shown = ".".join(items_field) if items_field else None

        elif self.api.response_kind(endpoint) == "stream":
            shown = None

        return {
            "access": ".".join(endpoint.path),
            "prefix": "".join(f"{part}." for part in endpoint.path),
            "method": endpoint.name,
            "variable": variable,
            "singular": named,
            "plural": endpoint.path[-1] if endpoint.path else f"{named}s",
            "shown": f"{variable}.{shown}" if shown else variable,
            "singular_shown": f"{named}.{shown}" if shown else named,
            "property": shown,
            "items_field": ".".join(items_field) if items_field else None,
            "kwargs_4": _example_arguments(positional, params, "    "),
            "kwargs_8": _example_arguments(positional, params, "        "),
            "kwargs_12": _example_arguments(positional, params, "            "),
            "page": self.api.page_class(endpoint) if endpoint.page else None,
            "file_param": file_param,
            # The file is passed by its name, after the arguments passed by position and before the other names.
            "upload_args": "\n".join(
                part
                for part in (
                    _example_arguments(positional, {}, "    "),
                    f"    {file_param}={'[' if file_list else ''}Path({_literal(raw.get('file_path') or '/path/to/file')}){']' if file_list else ''},",
                    _example_arguments([], params, "    "),
                )
                if part
            ),
        }

    def readme(self) -> None:
        """Produce the README, whose examples come from the config."""

        config = self.api.config
        docs = config.organization.docs
        secrets = [opt for name, opt in config.client_settings.opts.items() if opt.auth and opt.read_env]
        env_secrets = [
            {"name": self.option_names[name], "env": opt.read_env}
            for name, opt in config.client_settings.opts.items()
            if opt.auth and opt.read_env
        ]

        # Each section of the README shows its own configured example, or else the default one, and the errors example may show the body of an error.
        default = self.readme_example("default")
        raw = self.readme_example("raw_response") or default
        errors = self.api.example_request("errors")
        error_body = _mapping(errors[1].get("example_properties")) if errors is not None else {}
        secret = None

        if secrets:
            name = next(name for name, opt in config.client_settings.opts.items() if opt is secrets[0])
            secret = {
                "name": self.option_names[name],
                "env": secrets[0].read_env,
                "value": f"My {self.names.capital(name)}",
                "words": self.names.capital(name),
            }

        self.files["README.md"] = _TEMPLATES.get_template("README.md.jinja").render(
            package=self.package,
            project=self.project,
            client=self.client,
            env=self.env,
            title=self.target.readme_title or f"{self.client} Python",
            screencast=self.target.screencast,
            docs=docs,
            docs_host=re.sub(r"^https?://", "", docs or "").rstrip("/"),
            repo=self.repo,
            secret=secret,
            env_secrets=env_secrets,
            headline=self.readme_example("headline", fallback=default),
            default=default,
            errors=self.readme_example("errors", fallback=default),
            error_body=repr(error_body) if error_body else None,
            retries=self.readme_example("retries", fallback=default),
            timeouts=self.readme_example("timeouts", fallback=default),
            raw=raw,
            raw_streaming=self.readme_example("raw_streaming_response", fallback=raw),
            nested=self.readme_example("nested_params"),
            pagination=self.readme_example("pagination"),
            http_agent=self.readme_example("http_agent"),
            uploads=self.readme_example("file_uploads"),
            streaming=self.readme_example("streaming"),
        )

    def code_samples(self) -> dict[tuple[str, str], str]:
        """Return a program that calls each method, formatted, by the method's HTTP verb and route."""

        config = self.api.config
        secrets = [
            f"    {self.option_names[name]}=os.environ.get({_literal(opt.read_env)}),  # This is the default and can be omitted\n"
            for name, opt in config.client_settings.opts.items()
            if opt.auth and opt.read_env
        ]
        construct = f"client = {self.client}(\n{''.join(secrets)})" if secrets else f"client = {self.client}()"
        head = ("import os\n" if secrets else "") + f"from {self.package} import {self.client}\n\n{construct}\n"
        blocks: list[str] = []

        for endpoint in self.endpoints:
            example = self.example_of(endpoint, {})
            call = f"client.{example['prefix']}{example['method']}(\n{example['kwargs_4']}\n)"
            response_kind = self.api.response_kind(endpoint)

            if endpoint.page:
                body = f"page = {call}\nfor item in page:\n    print(item)"

            elif response_kind == "none":
                body = call

            elif response_kind == "stream":
                body = f"stream = {call}\nfor event in stream:\n    print(event)"

            elif response_kind == "binary":
                body = f"response = {call}\ncontent = response.read()\nprint(content)"

            elif response_kind == "text":
                body = f"response = {call}\nprint(response)"

            else:
                body = f"{example['variable']} = {call}\nprint({example['shown']})"

            blocks.append(f"{head}{body}\n")

        # Each sample is formatted as its own Python file at 100 characters, the width documentation examples use, so triple backticks inside an example string cannot corrupt splitting.
        sample_files = {f"sample_{index}.py": block for index, block in enumerate(blocks)}
        formatted = _format_files(
            sample_files,
            produced=set(),
            pyproject="[tool.ruff]\nline-length = 100\n",
            version=_ruff_version(),
        )
        programs = [formatted[f"sample_{index}.py"].rstrip("\n") for index in range(len(blocks))]

        return {
            (endpoint.verb, endpoint.route): self.api.with_example_name(program)
            for endpoint, program in zip(self.endpoints, programs, strict=True)
        }

    def stats(self) -> None:
        """Produce `.stats.yml`, which counts the endpoints."""

        self.files[".stats.yml"] = f"configured_endpoints: {len(self.endpoints)}\n"

    # endregion

    # region === Pagination and machinery ===
    def pagination(self) -> None:
        """Produce `pagination.py`, with a sync and an async page class for each pagination scheme a method uses."""

        if self.api.pages:
            # The page classes come in the order the config lists their schemes.
            schemes = self.api.config.pagination
            order = [str(scheme.get("name")) for scheme in ([schemes] if isinstance(schemes, dict) else schemes)]
            pages = [
                _page_spec(self.names.pascal(name), scheme)
                for name, scheme in sorted(self.api.pages.items(), key=lambda item: order.index(item[0]))
            ]
            imports = {
                "from typing import Any, List, Type, Generic, Mapping, TypeVar, Optional, cast",
                "from pydantic import Field as FieldInfo",
            }
            aliases = sorted(
                {
                    _alias_import(name, imports, cls=str(page["cls"]))
                    for page in pages
                    for name in cast(set[str], page["renamed"])
                }
            )
            self.files[f"src/{self.package}/pagination.py"] = _TEMPLATES.get_template("pagination.py.jinja").render(
                header=_HEADER, pages=pages, aliases=aliases
            )

    def test_values(self) -> dict[str, object]:
        """Return what the client's tests need: the options every client is made with, the authentication to check, and a method to retry."""

        config = self.api.config
        options = [(self.option_names[name], value) for name, value in self.api.test_options()]

        first = next(({"name": name, "value": value} for name, value in options if isinstance(value, str)), None)
        auth: dict[str, object] | None = None
        auth_options = [(name, opt) for name, opt in config.client_settings.opts.items() if opt.auth]

        # The header check is written for a client authenticated by one option sent in a header.
        if len(auth_options) == 1 and not auth_options[0][1].nullable:
            name, opt = auth_options[0]
            python_name = self.option_names[name]
            scheme = self.api.security_schemes()[str((opt.auth or {})["security_scheme"])]
            scheme_type, http = _scheme_kind(scheme)

            if scheme_type == "apikey" and scheme.get("in") == "header":
                auth = {"header": scheme.get("name"), "template": f"{{{python_name}}}"}

            # Every other scheme with one option but basic is sent as a bearer token, as `auth_headers` sends it.
            elif scheme_type != "apikey" and not (scheme_type == "http" and http == "basic"):
                scheme_keyword = {**scheme, **_mapping(_ext(scheme, "auth"))}.get("scheme_keyword") or "Bearer"
                auth = {"header": "Authorization", "template": f"{scheme_keyword} {{{python_name}}}"}

            if auth is not None:
                auth["env"] = opt.read_env
                auth["unset_args"] = "".join(
                    f"{option}=None, " if option == python_name else f"{option}={option}, " for option, _ in options
                )

        # The client's retry tests mock a route under the base URL, so they call a method with no server of its own, or else one whose server is a path under the base URL. The method's made values are ones the SDK can send, and the tests are left out where there is none. A method that is not deprecated comes first, and the tests of a deprecated one ignore its warning and the type checker's report of its call.
        default = self.readme_example("default")
        candidates = [candidate for candidate in self.endpoints if not candidate.server] or [
            candidate
            for candidate in self.endpoints
            if candidate.server.startswith("/") and not candidate.server.startswith("//")
        ]
        candidates = sorted(
            (candidate for candidate in candidates if self.api.sendable(candidate)),
            key=lambda candidate: self.api.deprecation(candidate) is not None,
        )
        endpoint = next(
            (
                endpoint
                for endpoint in candidates
                if default
                and endpoint.name == default["method"]
                and ".".join(endpoint.path) == default["access"]
                and self.api.deprecation(endpoint) is None
            ),
            candidates[0] if candidates else None,
        )
        retry = {"verb": "get", "route": "/", "access": "", "method": "", "args": "", "warnings": "", "ignore": ""}

        if endpoint is not None:
            method = self.test_method(endpoint, {})[0]
            deprecated = self.api.deprecation(endpoint) is not None
            retry = {
                "verb": endpoint.verb,
                "route": endpoint.server + str(method["mock_route"]),
                "access": "".join(f"{part}." for part in endpoint.path),
                "method": endpoint.name,
                "args": " ".join(_strings(method["required"])),
                "warnings": '    @pytest.mark.filterwarnings("ignore::DeprecationWarning")\n' if deprecated else "",
                "ignore": "  # pyright: ignore[reportDeprecated]" if deprecated else "",
            }

        # A credential sent in the query appears in every request the client tests build.
        passed = dict(options)
        sent = {
            param: str(passed[attribute.removeprefix("self.")])
            for param, attribute, _, _ in self.authentication["auth_query"]
            if attribute.removeprefix("self.") in passed
        }
        credentials = ", ".join(f"{_literal(param)}: {_literal(value)}" for param, value in sent.items())

        return {
            "query_prefix": f"{credentials}, " if credentials else "",
            "query_raw": f"{parse.urlencode(sent, safe='')}&" if sent else "",
            "option_values": "\n".join(f"{name} = {_literal(value)}" for name, value in options),
            "client_args": "".join(f"{name}={name}, " for name, _ in options),
            "client_args_line": " ".join(f"{name}={name}," for name, _ in options),
            "first_option": first,
            "auth": auth,
            "retry": retry,
        }

    def wrappers_file(self) -> None:
        """Produce `_wrappers.py`, with a class for each envelope property a response is unwrapped from."""

        if self.wrappers:
            wrappers = [(field, _field_name(field), cls) for field, cls in sorted(self.wrappers.items())]
            self.files[f"src/{self.package}/_wrappers.py"] = _TEMPLATES.get_template("wrappers.py.jinja").render(
                header=_HEADER, wrappers=wrappers, aliased=any(field != name for field, name, _ in wrappers)
            )

    def machinery(self, version: str) -> None:
        """Produce the files that contain the SDK's own machinery, from templates that do not depend on the OpenAPI spec."""

        config = self.api.config
        organization = config.organization
        retries = config.client_settings.default_retries or _Retries()
        limits = _mapping(config.client_settings.python.get("default_http_limits"))
        timeout = _default_timeout(self.api)
        root = Path(__file__).parent / "templates" / "python" / "files"
        supported = str(self.target.options.get("python_version_range") or ">= 3.9")

        # The SDK is developed and type-checked on the oldest Python it supports, which may be newer than any it is classified for.
        lowest = _python_versions(supported, newest=99)

        if not lowest:
            raise ValueError(f"The Python version range {supported!r} allows no Python 3 version.")

        values = {
            "version": version,
            "timeout": _number(timeout),
            "timeout_words": "1 minute"
            if timeout == 60
            else (f"{_number(timeout / 60)} minutes" if timeout % 60 == 0 else f"{_number(timeout)} seconds"),
            "max_retries": retries.max_retries,
            "initial_retry_delay": repr(float(retries.initial_delay_seconds)),
            "max_retry_delay": repr(float(retries.max_delay_seconds)),
            "max_connections": limits.get("max_connections", 100),
            "max_keepalive_connections": limits.get("max_keepalive_connections", 20),
            "keepalive_expiry": limits.get("keepalive_expiry"),
            "package": self.package,
            "project": self.project,
            "client": self.client,
            "env": self.env,
            "header": self.client,
            "repository": self.repo,
            "contact": organization.contact or "",
            "security_contact": organization.security_contact or organization.contact or "",
            "constants": [(name, _literal(value)) for name, value in self.api.package_constants().items()],
            "multipart_array_format": self.api.multipart_array_format(),
            "security_policy_url": organization.security_policy_url,
            "security_policy_terms": organization.security_policy_terms,
            "upload_spec": organization.upload_spec,
            "base_url": self.client_settings["base_url"],
            "license": self.api.license(self.client)[0],
            "license_classifier": self.api.license_classifier(),
            "python_range": supported,
            "python_versions": _python_versions(supported),
            "python_lowest": lowest[0],
            "eager_iterables": bool(self.target.options.get("use_eager_iterables")),
        }

        values |= self.test_values()
        values["mock_tests"] = not config.settings.disable_mock_tests
        values["mock"] = "stdy" if config.settings.mock_server == "steady" else "prism"

        # The python.2025-11-20 edition manages the project with uv rather than Rye, unless `use_uv` says otherwise.
        use_uv = self.target.options.get("use_uv")
        values["use_uv"] = (
            bool(use_uv) if use_uv is not None else (self.target.edition or "python.2025-10-08") >= "python.2025-11-20"
        )
        values["run"] = "uv run " if values["use_uv"] else "rye run "
        release = self.api.release_settings(self.target, registry="pypi")
        values["release"] = release
        values["ruff"] = _ruff_version()

        # The stream classes handle events as the config says, and gain the kinds of stream that some method uses.
        streams = [streaming for endpoint in self.endpoints if (streaming := self.api.streaming(endpoint)) is not None]
        values["on_event"] = [
            f"({', '.join(_literal(part) for part in handler)})" for handler in self.api.event_handlers()
        ]
        values["synthesize"] = any(streaming.synthesize for streaming in streams)
        values["jsonl"] = any(streaming.protocol == "jsonl" for streaming in streams)
        values["security_options"] = self.api.per_endpoint_security()
        values["header_text"] = self.header_text

        values["omit_headers"] = self.api.config.client_settings.omit_pristine_sdk_headers
        values["method_retries"] = any(
            "max_retries" in endpoint.config.default_request_options for endpoint in self.endpoints
        )
        values["empty_statuses"] = any(self.api.empty_statuses(endpoint) for endpoint in self.endpoints)
        values["text_responses"] = any(self.api.response_kind(endpoint) == "text" for endpoint in self.endpoints)

        values["query_credentials"] = bool(self.authentication["auth_query"])
        values["named_environments"] = len(cast(dict[str, str], self.client_settings["environments"])) > 1
        values["webhooks"] = bool(self.api.webhooks)
        values["extra_methods"] = self.api.extra_methods
        values["sends"] = self.sends
        values["paged_uploads"] = self.paged_uploads

        # Verifying webhooks and opening websockets need packages that only those who use them install, unless the config makes websockets required.
        extras: list[tuple[str, str]] = []
        required_sockets = bool(config.settings.require_websocket_dependencies)

        if any(webhook.key_option for webhook in self.api.webhooks):
            extras.append((self.extra_name("standardwebhooks"), '"standardwebhooks >= 1.0.1, < 2"'))

        if self.api.sockets and not required_sockets:
            extras.append((self.extra_name("websockets"), '"websockets >= 13, < 16"'))

        values["extras"] = extras
        values["required_websockets"] = bool(self.api.sockets) and required_sockets

        if self.api.sockets:
            self.files[f"src/{self.package}/_websockets.py"] = _TEMPLATES.get_template("websockets.py.jinja").render(
                header=_HEADER, client=self.client, project=self.project, extra=self.extra_name("websockets")
            )

        # OAuth client credentials need a flow that fetches and caches the access token.
        if any("ClientCredentialsAuth(" in flow[3] for flow in self.authentication["auth_flows"]):
            self.files[f"src/{self.package}/_auth.py"] = _TEMPLATES.get_template("auth.py.jinja").render(
                header=_HEADER, client=self.client
            )
            self.runtime.add(f"src/{self.package}/_auth.py")

        # The API tests run against a mock server made from the OpenAPI document. The SDK keeps that document unless the config keeps it private, whether or not it has the tests.
        if values["mock_tests"]:
            self.files["scripts/mock"] = _TEMPLATES.get_template("mock.jinja").render(**self.api.mock_settings())
            self.modes["scripts/mock"] = "100755"

        if organization.upload_spec:
            self.files["openapi.yaml"] = _json_text(self.api.served_document, indent=True) + "\n"

        for template in sorted(root.rglob("*.jinja")):
            relative = str(template.relative_to(root))
            path = relative.removesuffix(".jinja").replace("src/PACKAGE/", f"src/{self.package}/")
            self.files[path] = _FILES.get_template(relative).render(**values)
            self.runtime.add(path)

        _, license_file, license_text = self.api.license(self.client)

        if license_text is not None:
            del self.files["LICENSE"]
            self.files[license_file] = license_text

        # The locks pin the packages of the optional dependency groups, at versions that install on every Python version the SDK supports.
        pins = {"standardwebhooks": "1.1.0", "websockets": "15.0.1"}
        wanted = {name: pins[name] for name in pins if any(f'"{name}' in packages for _, packages in extras)}

        if values["required_websockets"]:
            wanted["websockets"] = pins["websockets"]

        # An SDK that does not publish to PyPI has no workflow that does, nor checks for one; one without code owners has no CODEOWNERS.
        if not release["publish"]:
            for path in (
                ".github/workflows/publish-pypi.yml",
                "bin/publish-pypi",
                ".github/workflows/release-doctor.yml",
                "bin/check-release-environment",
            ):
                del self.files[path]
                self.runtime.discard(path)

        if not release["code_owners"]:
            del self.files[".github/CODEOWNERS"]
            self.runtime.discard(".github/CODEOWNERS")

        # uv resolves the project itself, so the Rye locks are left out.
        for lock in ("requirements.lock", "requirements-dev.lock"):
            if values["use_uv"]:
                del self.files[lock]
                self.runtime.discard(lock)

            else:
                self.files[lock] = _with_pins(self.files[lock], wanted, via=self.package)

        modes: dict[str, str] = msgspec.json.decode((root.parent / "modes.json").read_bytes())
        self.modes |= {path.replace("src/PACKAGE/", f"src/{self.package}/"): mode for path, mode in modes.items()}

    # endregion


# region === Helpers of the generator ===
def _with_pins(lock: str, pins: dict[str, str], *, via: str) -> str:
    """Return a lock with a pinned package added for each of `pins`, in the lock's alphabetical order, as a dependency of `via`."""

    lines = lock.splitlines(keepends=True)

    for name, version in sorted(pins.items()):
        entry = [f"{name}=={version}\n", f"    # via {via}\n"]
        index = next(
            (
                position
                for position, line in enumerate(lines)
                if re.match(r"[A-Za-z0-9]", line) and not line.startswith("-e") and line.lower() > name.lower()
            ),
            len(lines),
        )
        lines[index:index] = entry

    return "".join(lines)


def _path_item(item: object) -> str:
    """Return a single value of a path parameter as the SDK's `path_value` serializes it, before percent-encoding: a Boolean in lowercase, `None` as nothing, and anything else as `str()` returns it."""

    return "true" if item is True else "false" if item is False else "" if item is None else str(item)


def _path_example(name: str, value: object, style: tuple[str, bool, bool] | None) -> str:
    """Return the example value of a path parameter as it appears in the decoded path of its request, which the SDK's `path_value` serializes in the parameter's OpenAPI style."""

    style_name, explode = (style[0], style[1]) if style is not None else ("simple", False)

    if style_name == "json":
        return _json_text(value)

    prefix = {"label": ".", "matrix": ";"}.get(style_name, "")

    if isinstance(value, dict):
        entries = [(str(key), each) for key, each in cast(dict[object, object], value).items() if each is not None]

        if explode:
            joiner = {"label": ".", "matrix": ";"}.get(style_name, ",")
            return prefix + joiner.join(f"{key}={_path_item(each)}" for key, each in entries)

        joined = ",".join(part for key, each in entries for part in (key, _path_item(each)))
        return f";{name}={joined}" if style_name == "matrix" else prefix + joined

    if isinstance(value, (list, tuple)):
        items = [_path_item(item) for item in cast(list[object], value) if item is not None]

        if style_name == "matrix":
            return "".join(f";{name}={item}" for item in items) if explode else f";{name}={','.join(items)}"

        return prefix + ("." if explode and style_name == "label" else ",").join(items)

    if style_name == "matrix":
        return f";{name}={_path_item(value)}" if _path_item(value) else f";{name}"

    return prefix + _path_item(value)


def _test_argument(arg: _Arg, value: object, *, use_keyword: bool) -> str:
    """Return an argument of a method as passed in an API test, with its trailing comma, by keyword where `use_keyword` is true or the argument is not positional."""

    rendered = _literal(value, dates=True)

    return f"{rendered}," if arg.positional and not use_keyword else f"{arg.name}={rendered},"


def _date_parsers(value: object) -> set[str]:
    """Return the names of the functions that parse each date, and each date and time, of an example value from its text."""

    if isinstance(value, dict):
        return set().union(*map(_date_parsers, cast(dict[object, object], value).values()))

    if isinstance(value, list | tuple):
        return set().union(*map(_date_parsers, cast(list[object] | tuple[object, ...], value)))

    return {"parse_datetime"} if isinstance(value, _DateTime) else {"parse_date"} if isinstance(value, _Date) else set()


def _example_arguments(positional: list[object], params: dict[str, object], indent: str) -> str:
    """Return the arguments of a README example's call, one to a line at an indent."""

    lines = [f"{indent}{_literal(value)}," for value in positional]
    lines += [f"{indent}{name}={_literal(value)}," for name, value in params.items()]

    return "\n".join(lines)


def _number(value: float) -> str:
    """Return a number as Python source, without a fraction where it is whole."""

    return str(int(value)) if value == int(value) else repr(value)


def _parse_duration(value: object) -> float:
    """Return a timeout in seconds, from milliseconds or an ISO 8601 duration such as `PT60S`.

    A duration is of weeks, days, hours, minutes, and seconds, each of which may have a fraction after a point or a comma, and has at least one of them. Years and months, whose lengths vary, are refused."""

    text = str(value).strip()

    if isinstance(value, bool):
        raise ValueError(f"The timeout {value} is neither milliseconds nor an ISO 8601 duration.")

    if isinstance(value, (int, float)) or re.fullmatch(r"\d+(?:\.\d+)?", text):
        seconds = float(text) / 1000

    else:
        number = r"(\d+(?:[.,]\d+)?)"
        match = re.fullmatch(
            rf"P(?=\d|T\d)(?:{number}W)?(?:{number}D)?(?:T(?=\d)(?:{number}H)?(?:{number}M)?(?:{number}S)?)?",
            text.upper(),
        )

        if match is None:
            raise ValueError(f"The timeout {value} is neither milliseconds nor an ISO 8601 duration.")

        weeks, days, hours, minutes, seconds = (
            float(part.replace(",", ".")) if part else 0.0 for part in match.groups()
        )
        seconds += weeks * 604800 + days * 86400 + hours * 3600 + minutes * 60

    # A timeout of no time ends every request before it is sent.
    if not seconds > 0:
        raise ValueError(f"The timeout {value} is not more than zero.")

    return seconds


def _default_timeout(api: _Api) -> float:
    """Return the client's default timeout in seconds."""

    default = api.config.client_settings.default_timeout

    return _parse_duration(default) if default is not None else 60.0


def _python_versions(supported: str, *, newest: int = 14) -> list[str]:
    """Return the Python versions, of 3.9 to 3.`newest`, of which a version range such as `>=3.10,<3.14` allows some release, by the version specifiers of PEP 440. A release of Python has three numbers, such as 3.12.6."""

    clauses: list[tuple[str, tuple[int, ...], str, bool]] = []

    for clause in supported.split(","):
        match = re.fullmatch(r"\s*(~=|===|==|!=|<=|>=|<|>)\s*(\S+?)(\.\*)?\s*", clause)
        operator, text, wildcard = (match[1], match[2], bool(match[3])) if match else ("", "", False)

        if operator == "===":
            text, wildcard = text + (match[3] if match and match[3] else ""), False

        numbered = re.fullmatch(r"\d+(?:\.\d+)*", text) is not None

        # Arbitrary equality, `===`, compares a release's text with any text. Every other operator needs a version, `.*` goes only with `==` and `!=`, and `~=` needs two numbers.
        if operator != "===" and (
            not numbered or wildcard and operator not in ("==", "!=") or operator == "~=" and "." not in text
        ):
            raise ValueError(
                f"The Python version range {supported!r} is not a list of version specifiers, such as `>=3.10,<3.14`."
            )

        clauses.append((operator, tuple(int(part) for part in text.split(".")) if numbered else (), text, wildcard))

    # Each release that a clause's version can start or end a run of allowed releases at is tried, with the first and a last release of each version.
    versions: list[str] = []

    for minor in range(9, newest + 1):
        named = {bound[2] for _, bound, _, _ in clauses if bound[:2] == (3, minor) and len(bound) > 2}
        patches = {0, 10**9} | {patch + step for patch in named for step in (-1, 0, 1) if patch + step >= 0}

        if any(all(_allows(clause, (3, minor, patch)) for clause in clauses) for patch in patches):
            versions.append(f"3.{minor}")

    return versions


def _allows(clause: tuple[str, tuple[int, ...], str, bool], release: tuple[int, ...]) -> bool:
    """Return whether a version specifier of PEP 440 allows a release. The specifier is its operator, its version as numbers and as text, and whether the version ends in `.*`. Versions are compared with zero padding, so that 3.12 is 3.12.0."""

    operator, bound, text, wildcard = clause
    width = max(len(bound), len(release))
    padded, limit = release + (0,) * (width - len(release)), bound + (0,) * (width - len(bound))
    stem = bound[:-1] if operator == "~=" else bound
    prefix = padded[: len(stem)] == stem

    return {
        "==": prefix if wildcard else padded == limit,
        "!=": not prefix if wildcard else padded != limit,
        "<=": padded <= limit,
        ">=": padded >= limit,
        "<": padded < limit,
        ">": padded > limit,
        "~=": padded >= limit and prefix,
        "===": ".".join(map(str, release)) == text,
    }[operator]


def _page_role(prop: dict[str, object]) -> dict[str, object]:
    """Return the pagination role of a property of a pagination scheme."""

    return _mapping(_ext(prop, "pagination-property"))


def _page_field(
    table: dict[str, dict[str, object]], purpose: str, prefix: tuple[str, ...] = ()
) -> tuple[str, ...] | None:
    """Return the path of the property of a pagination scheme with a purpose, searching nested objects and the properties of an array's items."""

    for name, prop in table.items():
        if _page_role(prop).get("purpose") == purpose:
            return (*prefix, name)

        element = prop.get("items")
        nested = element.get("properties") if prop.get("type") == "array" and isinstance(element, dict) else None
        inner = _page_field(_mappings(nested or prop.get("properties")), purpose, (*prefix, name))

        if inner is not None:
            return inner

    return None


def _page_header(table: dict[str, dict[str, object]], purpose: str) -> tuple[str, str] | None:
    """Return the response header that the property of a pagination scheme with a purpose comes from, and the Python type its value is parsed as, or `None` if it comes from the body."""

    prop: dict[str, object] = {}

    for name in _page_field(table, purpose) or ():
        prop = table[name]
        element = prop.get("items")
        nested = element.get("properties") if prop.get("type") == "array" and isinstance(element, dict) else None
        table = _mappings(nested or prop.get("properties"))

    header = _page_role(prop).get("from_header")

    return (str(header), _header_kind(prop)) if header else None


def _header_kind(prop: dict[str, object]) -> str:
    """Return the Python type that the value of a pagination property from a header is parsed as: `bool` for whether there is a next page, `int` for a count, an offset, a page number, or another integer, and otherwise `str`."""

    purpose = _page_role(prop).get("purpose")

    if purpose == "has_next_page":
        return "bool"

    numeric = (
        "offset_total_count_field",
        "offset_count_start_field",
        "current_page_number_field",
        "total_page_count_field",
    )

    return "int" if purpose in numeric or prop.get("type") == "integer" else "str"


def _page_items(scheme: dict[str, object]) -> tuple[str, ...]:
    """Return the path of the property of a page that contains its items."""

    response = _mappings(scheme.get("response"))

    return _page_field(response, "items") or next(
        ((name,) for name, prop in response.items() if prop.get("type") == "array"), ("data",)
    )


def _page_spec(cls: str, scheme: dict[str, object]) -> dict[str, object]:
    """Return what the pagination template needs to render the page classes of a scheme."""

    request = _mappings(scheme.get("request"))
    response = _mappings(scheme.get("response"))
    scheme_type = str(scheme.get("type"))
    items = _page_items(scheme)

    top_level = any(_page_role(prop).get("is_top_level_array") for prop in response.values())
    request_names = {
        purpose: next((name for name, prop in request.items() if _page_role(prop).get("purpose") == purpose), None)
        for purpose in (
            "next_cursor_param",
            "previous_cursor_param",
            "next_cursor_id_param",
            "previous_cursor_id_param",
            "offset_count_param",
            "page_number_param",
            "max_per_page",
        )
    }
    response_paths = {
        purpose: _page_field(response, purpose)
        for purpose in (
            "next_cursor_field",
            "previous_cursor_field",
            "cursor_item_id",
            "offset_total_count_field",
            "offset_count_start_field",
            "current_page_number_field",
            "total_page_count_field",
            "cursor_url_field",
            "has_next_page",
        )
    }
    headers: dict[str, tuple[str, str]] = {}

    # A field that comes from a header is kept on the page under its property's name, or under its purpose where the property is nested.
    for purpose, path in response_paths.items():
        header = _page_header(response, purpose) if purpose != "cursor_item_id" else None

        if header is None:
            continue

        headers[purpose] = header

        if path is not None and len(path) > 1:
            response_paths[purpose] = None

    fields, models, field_names = _page_fields(cls, response, items=items)

    # Without roles, a scheme's first request parameter and first other response field play the part its type needs.
    first_request = next(iter(request), None)
    first_field = next(((name,) for name in response if (name,) != items), None)
    defaults = {
        "cursor": ("next_cursor_param", "next_cursor_field"),
        "cursor_id": ("next_cursor_id_param", None),
        "offset": ("offset_count_param", None),
        "page_number": ("page_number_param", None),
        "cursor_url": (None, "cursor_url_field"),
    }
    request_role, response_role = defaults.get(scheme_type, (None, None))

    if request_role and request_names[request_role] is None:
        request_names[request_role] = first_request

    if response_role and response_paths[response_role] is None and response_role not in headers:
        response_paths[response_role] = first_field

    # Each response field is read by its path, or by its purpose when it comes from a header and is nested.
    nested = {
        purpose: _field_name(purpose, hidden=_PAGE_ATTRIBUTES) for purpose in headers if response_paths[purpose] is None
    }
    field = {
        purpose: response_paths[purpose] or ((nested[purpose],) if purpose in nested else None)
        for purpose in response_paths
    }

    # The page parses each header as the type its property needs, and takes a `Link` header's URL of the next page.
    header_fields = []

    for purpose, (header, parsed_as) in headers.items():
        value = f"response.headers.get({_literal(header)})"
        reader = {"bool": f"_header_bool({value})", "int": f"_header_int({value})"}.get(parsed_as, value)
        link = purpose == "cursor_url_field" and header.lower() == "link"
        header_fields.append((".".join(field[purpose] or ()), "_next_link(response)" if link else reader))

    location = "json" if scheme.get("param_location") == "body" else "params"
    sent = (
        "cast(Mapping[str, Any], self._options.json_data or {})"
        if location == "json"
        else "cast(Mapping[str, Any], self._options.params or {})"
    )
    item_id = response_paths["cursor_item_id"]
    item_path = item_id[len(items) :] if item_id and item_id[: len(items)] == items else ("id",)
    variables = {
        "has_next": "has_next_page",
        "next_cursor": "next_cursor_field",
        "previous_cursor": "previous_cursor_field",
        "url": "cursor_url_field",
        "total": "offset_total_count_field",
        "last_page": "total_page_count_field",
        "next_offset": "offset_count_start_field",
        "current_page": "current_page_number_field",
    }
    reads = {
        variable: _page_read(field_names.get(path, path), variable)
        for variable, purpose in variables.items()
        if (path := field[purpose])
    }
    reads["items"] = _page_read(field_names.get(items, items), "items")

    # An item is a mapping, or a model whose field for each property on the path is named as every model names it.
    reads["item_id"] = "\n".join(
        f"        item_id = {source}.get({_literal(key)}) if is_mapping({source}) else getattr({source}, {_literal(_field_name(key))}, None)"
        for source, key in zip(("item", *["item_id"] * (len(item_path) - 1)), item_path, strict=True)
    )

    # Where the response does not say the offset or the page number, or leaves it out, the page reads it from its request.
    for variable, purpose in (("offset", "offset_count_param"), ("current_page", "page_number_param")):
        name = request_names[purpose]

        if name is None:
            continue

        if variable in reads:
            reads[variable] += (
                f"\n        if {variable} is None:\n            {variable} = {sent}.get({_literal(name)})"
            )

        else:
            reads[variable] = f"        {variable} = {sent}.get({_literal(name)})"

    renamed: set[str] = set()

    if (scheme_type == "offset" and "offset" not in reads) or (
        scheme_type == "page_number" and "current_page" not in reads
    ):
        raise _SpecError(
            "Pagination/MissingProperty",
            f"The {scheme_type} pagination scheme of {cls} has no request parameter for the {'offset' if scheme_type == 'offset' else 'page number'}.",
        )

    return {
        "cls": cls,
        "kind": scheme_type,
        "items": items,
        "top_level": top_level,
        "fields": _page_declarations(fields, renamed),
        "models": [(model, generic, _page_declarations(inner, renamed)) for model, generic, inner in models],
        "generic": any(generic for _, generic, _ in models),
        "renamed": renamed,
        "aliased": any(
            field_name != name for field_name, name, _ in [*fields, *(line for model in models for line in model[2])]
        ),
        "request": request_names,
        "response": response_paths,
        "header_fields": header_fields,
        "nested_headers": [(nested[purpose], headers[purpose][1]) for purpose in nested],
        "parses_int": any(parsed_as == "int" for _, parsed_as in headers.values()),
        "parses_bool": any(parsed_as == "bool" for _, parsed_as in headers.values()),
        "location_arg": location,
        "sent": sent,
        "reads": reads,
        "has_next": field["has_next_page"],
        "total": field["offset_total_count_field"],
        "total_pages": field["total_page_count_field"],
        "build": top_level or bool(headers),
        "link": any(reader == "_next_link(response)" for _, reader in header_fields),
        "continue_on_empty": bool(scheme.get("continue_on_empty_items")),
    }


def _page_fields(
    cls: str, table: dict[str, dict[str, object]], *, items: tuple[str, ...], prefix: tuple[str, ...] = ()
) -> tuple[
    list[tuple[str, str, str]],
    list[tuple[str, bool, list[tuple[str, str, str]]]],
    dict[tuple[str, ...], tuple[str, ...]],
]:
    """Return the fields of a page, or of an object inside one, each as its name, its property, and its type; the model of each object with properties, innermost first; and the names of the fields on the path to each property. A model is generic where the items are inside it."""

    fields: list[tuple[str, str, str]] = []
    models: list[tuple[str, bool, list[tuple[str, str, str]]]] = []
    paths: dict[tuple[str, ...], tuple[str, ...]] = {}
    taken: set[str] = set()

    for name, prop in table.items():
        path = (*prefix, name)
        field = _field_name(name, hidden=_MODEL_ATTRIBUTES if prefix else _PAGE_ATTRIBUTES)

        # Two properties, such as `foo-bar` and `foo_bar`, can have one name in Python, so the later field gains a trailing underscore.
        while field in taken:
            field += "_"

        taken.add(field)
        paths[path] = (field,)
        inner = _mappings(prop.get("properties"))

        # The page reads a field that comes from a header from its response, which it can do for its own fields only.
        if _page_role(prop).get("from_header"):
            if not prefix:
                fields.append((field, name, f"Optional[{_header_kind(prop)}]"))

            continue

        if inner:
            model = cls + "".join(part[:1].upper() + part[1:] for part in re.split(r"[_\W]+", "_".join(path)) if part)
            generic = items[: len(path)] == path
            inner_fields, inner_models, inner_paths = _page_fields(cls, inner, items=items, prefix=path)
            models += [*inner_models, (model, generic, inner_fields)]
            fields.append((field, name, f"Optional[{model}[_T]]" if generic else f"Optional[{model}]"))
            paths |= {key: (field, *value) for key, value in inner_paths.items()}

            continue

        annotation = {
            "array": "List[object]",
            "integer": "Optional[int]",
            "number": "Optional[float]",
            "boolean": "Optional[bool]",
            "string": "Optional[str]",
        }.get(str(prop.get("type")), "Optional[object]")

        # The items are a list of the page's items, whatever type the scheme assigns them.
        fields.append((field, name, "List[_T]" if path == items else annotation))

    return fields, models, paths


def _page_read(path: tuple[str, ...], variable: str) -> str:
    """Return the source, indented for a method body, that reads a field of a page into a variable, checking each object on its path."""

    lines = [f"{variable} = None"] if len(path) > 1 else []

    for depth in range(1, len(path)):
        lines.append("    " * (depth - 1) + f"if self.{'.'.join(path[:depth])} is not None:")

    lines.append("    " * (len(path) - 1) + f"{variable} = self.{'.'.join(path)}")

    return "\n".join("        " + line for line in lines)


# endregion


# endregion


# region ### Formatting ###
_PYTHON_BLOCK = re.compile(
    r"(?P<before>^(?P<indent> *)```\s*python\n)(?P<code>.*?)(?P<after>^(?P=indent)```\s*$)", re.DOTALL | re.MULTILINE
)
"""A Python code block of a Markdown file."""

_RUFF_PIN = re.compile(r"^ruff==(\S+)$", re.MULTILINE)
"""The line of the SDK's `requirements-dev.lock` that pins ruff."""


def _ruff_version() -> str:
    """Return the version of ruff an SDK formats and checks itself with, which the template of its `requirements-dev.lock` pins."""

    lock = (Path(__file__).parent / "templates" / "python" / "files" / "requirements-dev.lock.jinja").read_text()
    match = _RUFF_PIN.search(lock)

    if match is None:
        raise ValueError("The SDK's requirements-dev.lock does not pin ruff.")

    return match[1]


def _format_files(files: dict[str, str], *, produced: set[str], pyproject: str, version: str) -> dict[str, str]:
    """Format the Python files and the Python code blocks of the Markdown files with ruff, under the SDK's own ruff version and settings.

    Unused imports are removed only from `produced`, the files whose templates import more than a file may need. The files of the SDK's machinery keep theirs, which may be there for their users."""

    # NOTE(design): ruff runs through `uvx` at the SDK's own version, because another version can format the same code differently, and Pristine SDK's own ruff is the house style's.
    ruff = ["uvx", f"ruff@{version}"]

    with tempfile.TemporaryDirectory() as scratch:
        root = Path(scratch)
        (root / "pyproject.toml").write_text(pyproject, encoding="utf-8")
        python_paths = [path for path in files if path.endswith(".py")]

        for path in python_paths:
            if not _is_safe_path(path):
                raise RuntimeError(f"{path!r} is not a relative path inside the SDK repository.")

            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text(files[path], encoding="utf-8")

        # Unused imports are removed, then imports are sorted, before formatting, as `ruff check` may leave lines that `ruff format` then joins. Sorting first would split a long import with a trailing comma, which keeps it split once the import is short.
        steps = [
            (["check", "--quiet", "--no-cache", "--select", "F401", "--fix", "--exit-zero"], sorted(produced)),
            (["check", "--quiet", "--no-cache", "--select", "I", "--fix", "--exit-zero"], python_paths),
            (["format", "--no-cache"], python_paths),
        ]

        for arguments, paths in steps:
            if not paths:
                continue

            # NOTE(gotcha): Linux limits the arguments of a command to about 2 MB in all, so the paths are passed in batches well below that.
            batches: list[list[str]] = [[]]
            length = 0

            for path in paths:
                if batches[-1] and length + len(path.encode()) > 100_000:
                    batches.append([])
                    length = 0

                batches[-1].append(path)
                length += len(path.encode()) + 1

            for batch in batches:
                try:
                    subprocess.run([*ruff, *arguments, "--", *batch], cwd=root, check=True, capture_output=True)

                except subprocess.CalledProcessError as error:
                    raise _SpecError(
                        "FormatterCommandError",
                        f"ruff could not format the produced files:\n{error.stderr.decode(errors='replace')}",
                        level="fatal",
                    ) from error

        formatted = {path: (root / path).read_text(encoding="utf-8") for path in python_paths}
        markdown_paths = [path for path in files if path.endswith(".md")]

        if markdown_paths:
            blocks: list[tuple[str, str]] = []

            for path in markdown_paths:
                for match in _PYTHON_BLOCK.finditer(files[path]):
                    indent = match["indent"]
                    code = "\n".join(line.removeprefix(indent) for line in match["code"].split("\n"))
                    blocks.append((indent, code))

            if blocks:
                block_dir = root / "_doc_blocks"
                block_dir.mkdir()
                block_paths: list[str] = []

                for index, (_, code) in enumerate(blocks):
                    rel = f"_doc_blocks/{index}.py"
                    (root / rel).write_text(code, encoding="utf-8")
                    block_paths.append(rel)

                block_batches: list[list[str]] = [[]]
                block_length = 0

                for rel in block_paths:
                    if block_batches[-1] and block_length + len(rel.encode()) > 100_000:
                        block_batches.append([])
                        block_length = 0

                    block_batches[-1].append(rel)
                    block_length += len(rel.encode()) + 1

                for batch in block_batches:
                    try:
                        subprocess.run(
                            [*ruff, "format", "--no-cache", "--line-length=100", "--", *batch],
                            cwd=root,
                            check=True,
                            capture_output=True,
                        )

                    except subprocess.CalledProcessError:
                        # Fall back to formatting each block individually so the error names the exact failing block.
                        for path in markdown_paths:
                            _PYTHON_BLOCK.sub(functools.partial(_format_block, ruff=ruff, root=root), files[path])

                        raise

                formatted_blocks = iter(
                    "\n".join(
                        indent + line if line else line for line in (root / rel).read_text(encoding="utf-8").split("\n")
                    )
                    for rel, (indent, _) in zip(block_paths, blocks, strict=True)
                )

                for path in markdown_paths:
                    formatted[path] = _PYTHON_BLOCK.sub(
                        lambda match: f"{match['before']}{next(formatted_blocks)}{match['after']}", files[path]
                    )

            else:
                for path in markdown_paths:
                    formatted[path] = files[path]

        for path, source in files.items():
            if path not in formatted:
                formatted[path] = source

    return formatted


def _format_block(match: re.Match[str], *, ruff: list[str], root: Path) -> str:
    """Return a Python code block of a Markdown file formatted with ruff at 100 characters, the width the SDK formats its documentation at."""

    indent = match["indent"]
    code = "\n".join(line.removeprefix(indent) for line in match["code"].split("\n"))
    formatted = subprocess.run(
        [*ruff, "format", "--no-cache", "--stdin-filename=script.py", "--line-length=100", "-"],
        cwd=root,
        input=code,
        capture_output=True,
        text=True,
        check=False,
    )

    # A block ruff cannot parse is produced wrongly, so the message names the block and the fault.
    if formatted.returncode:
        raise _SpecError(
            "FormatterCommandError",
            f"ruff could not format a Python block of the documentation:\n{formatted.stderr}\n{code}",
            level="fatal",
        )

    code = "\n".join(indent + line if line else line for line in formatted.stdout.split("\n"))

    return f"{match['before']}{code}{match['after']}"


# endregion


# region ### Entry point ###
class _Output(msgspec.Struct):
    """The files of an SDK that Pristine SDK produces."""

    files: dict[str, str]
    """The text of each file, by its path relative to the root of the SDK repository."""

    modes: dict[str, str]
    """The mode of each file that is not `100644`, such as `100755` for a script, by its path."""

    keep_files: list[str] = []
    """The paths, relative to the root of the SDK repository, of files never deleted even where Pristine SDK no longer produces them."""

    diagnostics: list[_Diagnostic] = []
    """The problems the run found in the OpenAPI spec or the config but did not stop for, such as an operation no method covers."""


def _generate(spec: bytes, config: bytes, *, version: str = "0.0.1") -> _Output:
    """Return every file of the Python SDK.

    Args:
        spec (bytes): The OpenAPI spec, as YAML or JSON.

        config (bytes): The config, as YAML.

        version (str, optional): The version of the SDK, which its releases set. Defaults to "0.0.1".

    Returns:
        The text of each file by its path in the SDK repository, the mode of each executable file, the files a run never deletes, and the problems the run found in the OpenAPI spec and config."""

    generator = _Generator(_Api(spec, config, language="python"))

    generator.types()
    generator.resources()
    generator.tests()
    generator.client_file()
    generator.api_files()

    generator.readme()
    generator.stats()
    generator.pagination()
    generator.wrappers_file()
    generator.machinery(version)

    files = generator.files
    produced = {path for path in files if path.endswith(".py")} - generator.runtime

    for path in ("README.md", "api.md"):
        files[path] = generator.api.with_example_names(files[path])

    formatted = _format_files(
        files,
        produced=produced,
        pyproject=files["pyproject.toml"],
        version=_ruff_version(),
    )

    # The client's module imports each top-level resource for its types, which would replace a name the module imports or defines.
    tree = ast.parse(formatted[f"src/{generator.package}/_client.py"])
    bound = {
        alias.asname or alias.name.split(".")[0]
        for node in tree.body
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for alias in node.names
    } | {node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.ClassDef))}
    resources = {
        path.split("/")[3].removesuffix(".py")
        for path in formatted
        if path.startswith(f"src/{generator.package}/resources/")
    }
    clashing = sorted(bound & resources)

    if clashing:
        raise _SpecError(
            "Resource/HasConflict",
            f"The resources {', '.join(clashing)} have the names of what the Python client's module imports, which they would replace; rename them.",
        )

    # Release Please, which the release workflow runs, writes `CHANGELOG.md`, so it is kept though Pristine SDK does not produce it.
    return _Output(
        files=generator.api.with_file_header(formatted, marker=_HEADER.rstrip("\n"), comment="#"),
        modes=generator.modes,
        keep_files=["CHANGELOG.md", *generator.target.keep_files, *generator.custom_files],
        diagnostics=generator.api.diagnostics,
    )


# endregion
