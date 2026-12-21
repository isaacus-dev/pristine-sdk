"""The TypeScript target, which produces every file of a TypeScript SDK from the OpenAPI spec and the config."""

from __future__ import annotations

import re
import math
import tempfile
import functools
import posixpath
import subprocess

from typing import cast, Literal
from urllib import parse
from pathlib import Path
from collections import Counter
from collections.abc import Callable

from pristine_sdk.spec import (
    _Api,
    _ext,
    _FILE,
    _kind,
    _Node,
    _text,
    _array,
    _Socket,
    _Target,
    _is_json,
    _mapping,
    _Retries,
    _strings,
    _Endpoint,
    _mappings,
    _Resource,
    _variants,
    _json_text,
    _sole_part,
    _SpecError,
    _Streaming,
    _map_values,
    _set_header,
    _enum_values,
    _is_nullable,
    _scheme_kind,
    _header_value,
    _merge_all_of,
    _pointer_join,
    _keyword_order,
    _literal_union,
    _tuple_lengths,
    _constrained_part,
    _deprecation_message,
    _JAVASCRIPT_RESERVED,
    _refuse_helper_clashes,
    _TYPESCRIPT_CLIENT_MEMBERS,
)
from pristine_sdk.merge import _is_safe_path
from pristine_sdk.python import (
    _number,
    _Output,
    _CONTROL,
    _page_role,
    _TEMPLATES as _PYTHON_TEMPLATES,
    _yaml_text,
    _page_field,
    _page_items,
    _paragraphs,
    _shell_word,
    _page_header,
    _parse_duration,
    _default_timeout,
)

import jinja2
import orjson
import msgspec

# region ### Names ###
_HEADER = "// File generated from our OpenAPI spec by Pristine SDK. See CONTRIBUTING.md for details.\n"
"""The first line of every TypeScript file the target produces."""

_SCALARS = {"string": "string", "integer": "number", "number": "number", "boolean": "boolean", "null": "null"}
"""The TypeScript type of each scalar JSON type."""


def _js(value: object) -> str:
    """Return a value as a JSON literal, which is also a valid JavaScript literal."""

    return msgspec.json.encode(value).decode()


_TEMPLATES = jinja2.Environment(
    loader=jinja2.FileSystemLoader(Path(__file__).parent / "templates" / "typescript"),
    keep_trailing_newline=True,
    trim_blocks=True,
    lstrip_blocks=True,
    undefined=jinja2.StrictUndefined,
    autoescape=False,
)
"""The templates of the files made from `openapi.yaml` and the config."""

_TEMPLATES.filters["js"] = _js
_TEMPLATES.filters["key"] = lambda name: _key(name)
_TEMPLATES.filters["chain"] = lambda path, optional=False: _chain(tuple(path), optional=optional)

_FILES = jinja2.Environment(
    loader=jinja2.FileSystemLoader(Path(__file__).parent / "templates" / "typescript" / "files"),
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
"""The templates of the files that contain the SDK's own machinery, which use `@{ }@` so that the `{{ }}` of workflows and the `${ }` of code stay literal."""

_FILES.filters["sh"] = _shell_word
_FILES.filters["yaml"] = _yaml_text
_FILES.filters["json"] = lambda value: _js(str(value))

_IDENTIFIER = re.compile(r"^[A-Za-z_$][\w$]*$")
"""A valid JavaScript identifier."""

_OBJECT_MEMBERS = frozenset(
    {"constructor", "hasOwnProperty", "isPrototypeOf", "propertyIsEnumerable", "toLocaleString", "toString", "valueOf"}
)
"""The members TypeScript assigns every object, which an object a call passes has whether or not it sets them."""

_INHERITED = _OBJECT_MEMBERS | {
    "__proto__",
    "__defineGetter__",
    "__defineSetter__",
    "__lookupGetter__",
    "__lookupSetter__",
}
"""The members every JavaScript object inherits."""

_PAGE_MEMBERS = _INHERITED | {
    "body",
    "options",
    "response",
    "getNextPage",
    "getPaginatedItems",
    "hasNextPage",
    "iterPages",
    "nextPageRequestOptions",
}
"""The members every page has, which a field of the same name would replace."""

_SDK_NAMES = frozenset(
    {
        "APIPromise",
        "APIResource",
        "Array",
        "Exclude",
        "Function",
        "HeadersLike",
        "JSON",
        "PagePromise",
        "Promise",
        "RequestOptions",
        "Uint8Array",
        "Uploadable",
        "WebSocketConnection",
        "WebSocketOptions",
    }
)
"""The global names and the SDK's own names that the file of a resource uses as types, which a type declared there would hide. A type hides no value, so a type named `Error` leaves `new Error(...)` as it is."""

_CLIENT_NAMES = _TYPESCRIPT_CLIENT_MEMBERS | frozenset(
    {
        "_makeAbort",
        "_options",
        "chosen",
        "client",
        "console",
        "customHeadersEnv",
        "defaultHeaders",
        "defaultLogLevel",
        "environment",
        "environments",
        "opts",
        "parseLogLevel",
        "readEnv",
        "toFile",
        "undefined",
    }
)
"""The members of the client class and the names its options interface has; the names its constructor and `withOptions` bind in their own scope; and the outer names they use. A client option of one of these names would replace it."""

_CLIENT_GLOBALS = frozenset(
    {
        "AbortController",
        "ArrayBuffer",
        "AsyncIterable",
        "Boolean",
        "ConstructorParameters",
        "DataView",
        "Date",
        "Error",
        "FormData",
        "Headers",
        "Map",
        "Math",
        "Number",
        "Object",
        "Partial",
        "Record",
        "Response",
        "Set",
        "Stream",
        "String",
        "Symbol",
        "URL",
        "URLSearchParams",
    }
)
"""The names `client.ts` uses besides those the file of a resource uses as types, which it imports no type under: globals, and the SDK's `Stream`."""


def _quote(text: str) -> str:
    """Return a string as a JavaScript literal, in single quotes unless double quotes need fewer escapes, as prettier formats it. Each control character becomes its escape, so that the file stays text."""

    double = text.count('"') < text.count("'")
    mark = '"' if double else "'"
    escaped = (
        text.replace("\\", "\\\\")
        .replace(mark, "\\" + mark)
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )

    return mark + _CONTROL.sub(lambda match: f"\\x{ord(match[0]):02x}", escaped) + mark


def _key(name: str) -> str:
    """Return a property name as it appears in an object or interface."""

    return name if _IDENTIFIER.match(name) else _quote(name)


def _chain(path: tuple[str, ...], *, optional: bool = False) -> str:
    """Return the property accesses that read a path of names from a value, each after the first optional, such as `.meta?.next` or `?.['next-cursor']` where the first is optional too."""

    parts = []

    for index, name in enumerate(path):
        mark = "?." if optional or index else ""
        parts.append(f"{mark or '.'}{name}" if _IDENTIFIER.match(name) else f"{mark}[{_quote(name)}]")

    return "".join(parts)


def _pair(name: str, local: str) -> str:
    """Return the entry of an object literal that sends a variable under a property name, shortened where the two are the same."""

    return name if name == local else f"{_key(name)}: {local}"


def _style(style: tuple[str, bool, bool]) -> str:
    """Return a parameter's style as the array `styleQuery`, `cookieText`, and the like take: the style, whether it explodes, and whether it keeps reserved characters."""

    return f"[{_quote(style[0])}, {str(style[1]).lower()}, {str(style[2]).lower()}]"


def _imported(name: str, local: str) -> str:
    """Return the entry of an import statement that binds an exported name as `local`."""

    return name if name == local else f"{name} as {local}"


_METHOD_BOUND = frozenset(
    {
        "path",
        "options",
        "params",
        "body",
        "query",
        "extraQuery",
        "extraHeaders",
        "buildHeaders",
        "multipartFormRequestOptions",
        "uploadRequestOptions",
        "headerText",
        "pathValue",
        "styleQuery",
        "cookieText",
        "formText",
        "verifyWebhook",
        "APIPromise",
        "PagePromise",
        "Stream",
        "WebSocketConnection",
    }
)
"""The names a method of a resource binds for itself, as its parameters, its locals, or the helpers its file imports."""

_BOUND = re.compile(
    r"^import \* as (\w+)|^import (?:type )?\{([^}]*)\}|^(?:export )?(?:declare )?(?:abstract )?(?:class|interface|type|const|function|namespace) (\w+)",
    re.MULTILINE,
)
"""An import or declaration at the top level of a TypeScript file, with the names it binds."""


def _bound_names(source: str) -> set[str]:
    """Return the names the top level of a TypeScript file or template binds by its imports and declarations."""

    bound: set[str] = set()

    for namespace_alias, braced, declared in _BOUND.findall(source):
        bound |= {namespace_alias, declared} - {""}
        bound |= {
            entry.strip().removeprefix("type ").split(" as ")[-1].strip()
            for entry in braced.split(",")
            if entry.strip()
        }

    return bound


_EXAMPLE_NAMES = frozenset(
    {"client", "page", "params", "console", "main", "fs", "fetch", "process", "toFile", "Buffer"}
)
"""The names that the README and doc-comment examples use themselves, which a variable they keep a response in must not shadow."""


_LAST_WORD = re.compile(r"(?:[A-Z]+(?![a-z])|[A-Z]?[a-z0-9]+)$")
"""The last word of a name in PascalCase or camelCase, such as `Activity` in `WorkflowActivity`, or an initialism such as `ID`."""

_UNCOUNTABLE = frozenset({"data", "metadata", "information", "equipment", "feedback", "news", "series", "species"})
"""The words whose plural is the word itself."""

_IRREGULAR = {
    "person": "people",
    "child": "children",
    "man": "men",
    "woman": "women",
    "foot": "feet",
    "tooth": "teeth",
    "mouse": "mice",
    "goose": "geese",
    "index": "indices",
    "matrix": "matrices",
    "vertex": "vertices",
    "criterion": "criteria",
    "datum": "data",
}
"""The plurals of the words English does not make by adding `s` or `es`."""


def _plural(name: str) -> str:
    """Return a name in PascalCase or camelCase with its last word in the plural, such as `WorkflowActivities` for `WorkflowActivity`, keeping the case of each letter it keeps. A word ending in `s` but not in `ss`, `us`, or `is` is plural already, as `contents` is."""

    last = _LAST_WORD.search(name)
    head, word = (name[: last.start()], last.group()) if last else ("", name)
    lower = word.lower()

    # An initialism, such as `ID`, takes a lowercase `s`.
    if word.isupper() and len(word) > 1:
        return f"{name}s"

    if lower in _UNCOUNTABLE:
        return name

    if lower in _IRREGULAR:
        plural = _IRREGULAR[lower]

        return head + (plural[:1].upper() + plural[1:] if word[:1].isupper() else plural)

    if lower.endswith("y") and lower[-2:-1] not in ("a", "e", "i", "o", "u", ""):
        return name[:-1] + "ies"

    if (lower.endswith("fe") and not lower.endswith("ffe")) or lower.endswith(("lf", "rf")):
        return name.removesuffix("e")[:-1] + "ves"

    if lower.endswith("is"):
        return name[:-2] + "es"

    if lower.endswith(("ss", "us", "x", "z", "ch", "sh", "buffalo", "tomato", "potato", "echo", "hero", "veto")):
        return name + "es"

    if lower.endswith("s"):
        return name

    return name + "s"


def _example_variable(type_name: str, *, client: str) -> str:
    """Return the variable an example assigns a response to: the name of its type with its first letter in lowercase, such as `embeddingResponse`. Where that is not an identifier, is a reserved word, or names a client or something else the example uses, it is `response`."""

    name = type_name[:1].lower() + type_name[1:]
    free = (
        _IDENTIFIER.match(name) and name not in _JAVASCRIPT_RESERVED and name != client and name not in _EXAMPLE_NAMES
    )

    return name if free else "response"


def _file_path(path: tuple[str, ...]) -> str:
    """Return the path of the files of a resource beneath `src/resources`, from the names of the resources above it and its own, each in kebab case, as `bulk_operations` is `bulk-operations`."""

    return "/".join(name.replace("_", "-") for name in path)


def _relative(source: str, target: str) -> str:
    """Return the import path of a TypeScript file from another, such as `./v1/v1`."""

    relative = posixpath.relpath(target.removesuffix(".ts"), posixpath.dirname(source))

    return relative if relative.startswith(".") else "./" + relative


# endregion


# region ### Literals and comments ###
def _literal(
    value: object, indent: str = "", *, file: str = "await toFile(Buffer.from('Example data'), 'README.md')"
) -> str:
    """Return a JSON value as a JavaScript expression, with an object spread over lines indented from `indent` and a file shown as `file`."""

    if isinstance(value, bytes):
        return file

    if isinstance(value, dict):
        if not value:
            return "{}"

        inner = "".join(
            f"{indent}  {_key(str(name))}: {_literal(item, indent + '  ', file=file)},\n"
            for name, item in value.items()
        )

        return "{\n" + inner + indent + "}"

    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_literal(item, indent, file=file) for item in cast(list[object], value)) + "]"

    if isinstance(value, str):
        return _quote(value)

    if value is None:
        return "null"

    if isinstance(value, bool):
        return "true" if value else "false"

    # YAML can produce a number that is infinite or not a number, which JavaScript has names for rather than digits.
    if isinstance(value, float) and math.isnan(value):
        return "NaN"

    if isinstance(value, float) and math.isinf(value):
        return "Infinity" if value > 0 else "-Infinity"

    return repr(value)


def _has_file(value: object) -> bool:
    """Return whether an example value contains a file."""

    if isinstance(value, dict):
        return any(_has_file(item) for item in value.values())

    if isinstance(value, (list, tuple)):
        return any(_has_file(item) for item in cast(list[object], value))

    return value is _FILE


def _importing_fs(program: str) -> str:
    """Return a program with an import of Node's `fs` before it where it reads a file with `fs`."""

    return f"import fs from 'fs';\n{program}" if "fs.createReadStream(" in program else program


def _compact(value: object) -> str:
    """Return a JSON value as a JavaScript expression on one line."""

    if isinstance(value, dict):
        return (
            "{ " + ", ".join(f"{_key(str(name))}: {_compact(item)}" for name, item in value.items()) + " }"
            if value
            else "{}"
        )

    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_compact(item) for item in cast(list[object], value)) + "]"

    return _literal(value, file="fs.createReadStream('path/to/file')")


def _api_call(args: list[_Arg]) -> str:
    """Return the arguments a method is shown with in `api.md`: its positional ones, then its body by name where it takes the body whole as its only other argument, or else `{ ...params }`."""

    positional = [arg.name for arg in args if arg.positional]
    by_name = [arg for arg in args if not arg.positional]

    if len(by_name) == 1 and by_name[0].where == "whole":
        positional.append(by_name[0].name)

    elif by_name:
        positional.append("{ ...params }")

    return ", ".join(positional)


def _inline_args(example: dict[str, object]) -> str:
    """Return the arguments of a README example followed by `, `, with its parameters object laid out one property to a line, or nothing where it has no arguments, so that a request options object can follow.

    A method that takes parameters is passed an empty object for them where the example has none, as the options are the argument after them."""

    params = _mapping(example["params"])
    parts = _strings(example["positional"])

    if example["whole"]:
        parts = [*parts, _compact(next(iter(params.values())))]

    elif params:
        lines = "".join(f"  {_key(str(name))}: {_compact(value)},\n" for name, value in params.items())
        parts = [*parts, "{\n" + lines + "}"]

    elif example["has_params"]:
        parts = [*parts, "{}"]

    return ", ".join(parts) + ", " if parts else ""


def _jsdoc(text: str | None, tags: list[str] | None = None, *, wrap: bool = True) -> list[str]:
    """Return the lines of a doc comment, without indentation, with the paragraphs of `text`, wrapped unless `wrap` is false, and `tags` after them; empty when there is nothing to say. A carriage return in `text` is a line feed, and each other control character but a tab becomes its escape."""

    # A comment cannot escape a character, so a control character becomes the escape a string would use for it, which keeps the file text.
    text = text and _CONTROL.sub(
        lambda match: f"\\x{ord(match[0]):02x}", text.replace("\r\n", "\n").replace("\r", "\n")
    )
    body: list[str] = []
    blocks: list[list[str]] = []

    if text and wrap:
        blocks = _paragraphs(text)

    elif text:
        blocks = [[paragraph] for paragraph in text.strip().split("\n\n")]

    for block in blocks:
        if body:
            body.append("")

        body += block

    for tag in tags or []:
        if body:
            body.append("")

        body += tag.split("\n")

    if not body:
        return []

    escaped = [line.replace("*/", "*\\/") for line in body]

    return ["/**", *(f" * {line}".rstrip() if line else " *" for line in escaped), " */"]


def _property_doc(text: str | None, *, deprecated: bool | str, place: str | None = None) -> list[str]:
    """Return the lines of the doc comment of a property: its description, after `place` and a colon where `place` is provided, as `Body param: ...`. A deprecated property's comment starts with `@deprecated`, followed by the reason where it has one, and by the description otherwise."""

    if isinstance(deprecated, str):
        return _jsdoc(f"@deprecated {deprecated}")

    if place is not None:
        text = f"{place}: {text}" if text else place

    if deprecated:
        text = f"@deprecated {text}" if text else "@deprecated"

    return _jsdoc(text)


def _indent(lines: list[str], prefix: str) -> str:
    """Return lines joined, each but the empty ones indented with `prefix`."""

    return "\n".join(prefix + line if line else line for line in lines)


# endregion


# region ### Generation ###
class _Place(msgspec.Struct):
    """Where a type is declared."""

    file: str
    """The path of the TypeScript file that declares it."""

    name: str
    """The name of the interface or type alias."""


class _Decl(msgspec.Struct):
    """An interface or type alias being produced, with the declarations nested in its namespace."""

    name: str
    """The name of the interface or type alias."""

    doc: str | None
    """The description of the type."""

    props: list[list[str]] | None = None
    """The lines of each property of an interface, or `None` for a type alias."""

    alias: str = ""
    """The type a type alias stands for."""

    extends: str = ""
    """The interface an interface extends, if any."""

    children: list[_Decl] = []
    """The declarations of the types nested in the namespace of this one."""

    declared: bool = False
    """Whether its namespace is `export declare namespace`, as the namespace of a union of parameter types is."""

    taken: dict[str, int] = {}
    """The names `unique` has returned, each with the number it tries next for a type that wants that name."""

    qualified: str = ""
    """The name of the type from the top of its file, such as `ProjectCreateParams.DeploymentConfigs`, or nothing for a type at the top."""

    def render(self, prefix: str = "") -> str:
        """Return the source of the declaration and its namespace, indented with `prefix`."""

        lines = _jsdoc(self.doc)

        heading = f"export interface {self.name}" + (f" extends {self.extends}" if self.extends else "")

        namespace = f"export {'declare ' if self.declared else ''}namespace {self.name}"

        inner = "\n\n".join(child.render(prefix + "  ") for child in self.children)

        # A declaration that is neither an interface nor an alias is only the namespace of the types nested in it.
        if self.props is None and not self.alias:
            return f"{prefix}{namespace} {{\n{inner}\n{prefix}}}"

        if self.props is None:
            lines.append(f"export type {self.name} = {self.alias};")

        elif not self.props:
            lines.append(f"{heading} {{}}")

        else:
            lines.append(f"{heading} {{")

            for index, prop in enumerate(self.props):
                if index:
                    lines.append("")

                lines += ["  " + line for line in prop]

            lines.append("}")

        source = _indent(lines, prefix)

        if self.children:
            source += f"\n\n{prefix}{namespace} {{\n{inner}\n{prefix}}}"

        return source

    def unique(self, name: str) -> str:
        """Return a name for a nested type that no other nested type of this declaration has, and keep it from the types after it."""

        count = self.taken.get(name, 1)
        candidate = name if count == 1 else f"{name}{count}"

        while candidate in self.taken:
            count += 1
            candidate = f"{name}{count}"

        self.taken.setdefault(candidate, 1)
        self.taken[name] = count + 1

        return candidate


class _Source:
    """A TypeScript file being produced, which collects the modules and helpers it imports."""

    def __init__(self, path: str) -> None:
        self.path = path
        """The path of the file in the SDK."""

        self.namespaces: dict[str, str] = {}
        """The alias each file whose types this file names is imported under, by the file's path."""

        self.helpers: set[str] = set()
        """The helpers the file uses, such as `promise` for `APIPromise`, and `page:<class>` for each page class."""

        self.page_types: dict[str, str] = {}
        """The file that declares each type of the pages of a method that this file imports and exports again, such as `MessagesItemsCursor`, by the type's name."""

        self.interfaces: dict[tuple[str, str], str] = {}
        """The qualified name of the first interface the file declares for each object schema that is not a model inside each type at the top of the file, by the name of that type and the JSON pointer of the schema."""

    def module(self, path: str) -> str:
        """Return the import path of another file from this one."""

        return _relative(self.path, path)

    def imports(
        self, *, subresources: list[tuple[str, str, list[str]]], skip: frozenset[str] = frozenset()
    ) -> list[str]:
        """Return the import statements of the file, from the modules and names of its nested resources, leaving out the helpers in `skip`."""

        lines = [f"import {{ APIResource }} from '{self.module('src/core/resource.ts')}';"]

        for alias, module, names in subresources:
            lines.append(f"import * as {alias} from '{module}';")
            lines.append(f"import {{ {', '.join(sorted(names))} }} from '{module}';")

        page_types_by_file: dict[str, list[str]] = {}

        for name, file in self.page_types.items():
            page_types_by_file.setdefault(file, []).append(name)

        # A file whose page types this file names is imported for them by name, after its import as a namespace.
        for path in sorted(self.namespaces.keys() | page_types_by_file.keys()):
            if path in self.namespaces:
                lines.append(f"import * as {self.namespaces[path]} from '{self.module(path)}';")

            if path in page_types_by_file:
                lines.append(f"import {{ {', '.join(sorted(page_types_by_file[path]))} }} from '{self.module(path)}';")

        modules = {
            "promise": ("APIPromise", "src/core/api-promise.ts"),
            "stream": ("Stream", "src/core/streaming.ts"),
            "uploadable": ("type Uploadable", "src/core/uploads.ts"),
            "headers": (
                "buildHeaders, headerText" if "header_text" in self.helpers else "buildHeaders",
                "src/internal/headers.ts",
            ),
            "options": ("RequestOptions", "src/internal/request-options.ts"),
            "multipart": (
                ", ".join(
                    name
                    for helper, name in (
                        ("multipart", "multipartFormRequestOptions"),
                        ("upload", "uploadRequestOptions"),
                    )
                    if helper in self.helpers
                ),
                "src/internal/uploads.ts",
            ),
            "path": ("path, pathValue" if "path_value" in self.helpers else "path", "src/internal/utils/path.ts"),
            "query": (
                ", ".join(
                    name
                    for helper, name in (
                        ("cookie_text", "cookieText"),
                        ("form_text", "formText"),
                        ("style_query", "styleQuery"),
                    )
                    if helper in self.helpers
                ),
                "src/internal/utils/query.ts",
            ),
            "webhook": ("verifyWebhook, type HeadersLike", "src/internal/webhooks.ts"),
            "socket": ("WebSocketConnection, type WebSocketOptions", "src/core/websocket.ts"),
        }
        pages = sorted(helper.removeprefix("page:") for helper in self.helpers if helper.startswith("page:"))
        pages += [
            f"type {helper.removeprefix('page_params:')}Params"
            for helper in self.helpers
            if helper.startswith("page_params:")
        ]

        for name in (
            "promise",
            "page",
            "stream",
            "uploadable",
            "headers",
            "options",
            "multipart",
            "path",
            "query",
            "webhook",
            "socket",
        ):
            if name in skip:
                continue

            # A file that declares the type of a method's pages imports its page class, and one with a paginated method `PagePromise` too.
            if name == "page" and pages:
                named = sorted(
                    [*pages, "PagePromise"] if "page_promise" in self.helpers else pages,
                    key=lambda entry: entry.removeprefix("type "),
                )
                lines.append(f"import {{ {', '.join(named)} }} from '{self.module('src/core/pagination.ts')}';")

            elif name in ("query", "multipart") and modules[name][0]:
                lines.append(f"import {{ {modules[name][0]} }} from '{self.module(modules[name][1])}';")

            elif name in self.helpers:
                names, path = modules[name]
                lines.append(f"import {{ {names} }} from '{self.module(path)}';")

        return lines


class _Arg(msgspec.Struct):
    """An argument of a method."""

    name: str
    """The name of the argument as a variable where it is passed by position, and its property of the parameters type otherwise."""

    api: str
    """The name the API uses."""

    where: str
    """Where the argument goes: `path`, `query`, `header`, `body` for a property of the body, or `whole` for the whole body."""

    type: str
    """The TypeScript type of the argument, without `null`."""

    required: bool
    """Whether the argument must be passed."""

    nullable: bool
    """Whether the argument may be `null`."""

    description: str | None
    """The description of the argument."""

    positional: bool = False
    """Whether the argument is passed by position."""

    deprecated: bool | str = False
    """Whether the argument is deprecated, or the reason it is."""

    default: str | None = None
    """The JavaScript value the method sends where the call leaves the argument out, or `None` where it sends nothing."""

    style: tuple[str, bool, bool] | None = None
    """How a parameter is serialized, where the client's own format does not serialize it so: its OpenAPI style, whether it explodes, and whether it keeps reserved characters."""


_PLACES = {
    "path": "Path param",
    "query": "Query param",
    "header": "Header param",
    "cookie": "Cookie param",
    "body": "Body param",
    "whole": "Body param",
}
"""What the doc comment of a parameter says of where it goes, by where the argument goes."""


class _Generator:
    """Produces every file of the TypeScript SDK from the OpenAPI spec and the config."""

    def __init__(self, api: _Api) -> None:
        self.api = api
        """The resources, methods, and models of the SDK, taken from the config and the OpenAPI spec."""

        self.names = api.names
        """The casing and plural forms of names, as `api` has them."""

        config = api.config
        self.target = config.targets.get("typescript") or config.targets.get("node") or _Target()
        """The config's settings for the TypeScript target, or for the older `node` target where the config names only that."""

        self.package = self.target.package_name or self.names.snake(config.organization.name).replace("_", "-")
        """The name of the SDK's package on npm."""

        # npm takes a lowercase name of at most 214 characters, with an optional `@scope/`, of the characters a URL keeps as they are, and no `~` after the scope.
        if len(self.package) > 214 or not re.fullmatch(
            r"(@[a-z0-9~-][a-z0-9._~-]*/)?[a-z0-9-][a-z0-9._-]*", self.package
        ):
            scope, _, name = self.package.lower().rpartition("/")
            scope = re.sub(r"[^a-z0-9._~-]", "-", scope.lstrip("@")).lstrip("._")
            name = re.sub(r"[^a-z0-9._-]", "-", name).lstrip("._") or "sdk"
            valid = (f"@{scope}/{name}" if scope else name)[:214]
            api.diagnose(
                "TypeScript/NpmPackageNameNotValid",
                "error",
                f"The package name {self.package} is not a valid npm name, so it is {valid}; set `targets.typescript.package_name`.",
                location="targets.typescript.package_name",
            )
            self.package = valid

        npm = self.target.publish.get("npm")

        if npm and not (isinstance(npm, dict) and npm.get("auth_method") == "oidc"):
            api.diagnose(
                "TypeScript/PublishingWithoutOIDC",
                "warning",
                "The SDK publishes to npm with a long-lived token rather than trusted publishing; set `targets.typescript.publish.npm.auth_method` to `oidc`.",
                location="targets.typescript.publish.npm",
            )

        self.client = api.client_name()
        """The name of the SDK's client class."""

        self.env = api.env_prefix()
        """The prefix of the environment variables the client reads."""

        repo = (
            self.target.production_repo
            or f"{config.organization.github_org or config.organization.name}/{self.package.lstrip('@').replace('/', '-')}-typescript"
        )
        self.repo = repo.split("#")[0]
        """The SDK's GitHub repository, as `owner/name`."""

        self.files: dict[str, str] = {}
        """The text of each file produced so far, by its path in the SDK."""

        self.modes: dict[str, str] = {}
        """The file mode of each file that is not an ordinary file, such as `100755` for a script, by its path in the SDK."""

        self.snippets: dict[str, tuple[str, int]] = {}
        """The code of each example in the documentation that prettier formats, with the width it is formatted to, by the name that stands for it in a file until then."""

        self.exports: dict[tuple[str, ...], list[str]] = {}
        """The types each resource's file exports, by the resource's path."""

        self.page_types: dict[str, dict[str, tuple[str, str]]] = {}
        """The types of the pages of methods each file declares, such as `MessagesItemsCursor` for `ItemsCursor<Message>`, as the page class and the type of its items, by the file's path and the type's name."""

        self.endpoints = api.endpoints
        """The HTTP methods of the SDK, as `api` orders them."""

        self.client_methods: list[str] = []
        """The methods and method aliases of the client itself."""

        self.client_source = _Source("src/resources/top-level.ts")
        """The file that declares the types of the client's own methods."""

        self.header_text = False
        """Whether a method of a resource file produced so far, other than a file written by hand, sends a header argument that is not a string, which `headerText` in `src/internal/headers.ts` converts to text."""

        self.present: set[tuple[str, ...]] = set()
        """The paths of the resources that have a method, model, alias, webhook, or websocket, and of every resource above one."""

        self.open: dict[tuple[str, bool], str] = {}
        """The interface being produced for each object schema, by its pointer and whether it is a parameter, which a schema that refers to itself names."""

        self.uploads = True
        """Whether a schema of raw binary is a file where it is being translated. Only a multipart part can be a file, so a method's parameters and the properties of a body of another media type take one as a string."""

        self.files_or_text = False
        """Whether a schema of raw binary is text or a file where it is being translated, as in a model a multipart body reaches."""

        self.expanding: set[tuple[str, bool]] = set()
        """The unions, arrays, and maps being translated, by pointer and whether they are parameters, which a schema that refers to itself through them meets again."""

        self.repeated: dict[str, str | None] | None = None
        """The unions that the type being written would otherwise contain more than once and that contain another union, by their JSON pointers, each with how its type alias is named once it has one, or `None` where no type is being written."""

        for endpoint in api.endpoints:
            for depth in range(1, len(endpoint.path) + 1):
                self.present.add(endpoint.path[:depth])

        for entry in [*api.models.values(), *api.model_aliases, *api.webhooks, *api.sockets]:
            if entry.path != ("$shared",):
                for depth in range(1, len(entry.path) + 1):
                    self.present.add(entry.path[:depth])

        # A resource whose own file declares a model of the resource's name has a class named with `Resource` after it, so that the model keeps its name.
        model_names = {(entry.path, self.names.model(api.model_name(entry))) for entry in api.models.values()}
        self.suffixed = {path for path in api.resources if path and (path, self.names.pascal(path[-1])) in model_names}
        """The resources whose classes have `Resource` after their names."""

        # A nested resource whose class has the name of a model of its parent's file is reached only through its parent, so that the model keeps its name.
        self.hidden = {
            path
            for path in api.resources
            if len(path) > 1 and path not in self.suffixed and (path[:-1], self.names.pascal(path[-1])) in model_names
        }
        """The nested resources whose classes neither their parents nor the indexes export."""

        # A type named as a class or global its file uses as a type, such as `Promise`, would hide it, and so would one of the client's own types named as a global the client uses.
        self.reserved = (
            _SDK_NAMES
            | {self.client}
            | {self.cls(path) for path in api.resources if path and path not in self.hidden}
            | {self.names.pascal(path[-1]) + "API" for path in api.resources if path}
            | {self.names.pascal(name) + suffix for name in api.pages for suffix in ("", "Params", "Response")}
        )
        """The names of the classes and globals a type of the same name would hide."""

        # A file whose methods respond with bytes names the global `Response`, and one whose methods stream names the SDK's `Stream`.
        used_globals: dict[str, set[str]] = {}

        for endpoint in api.endpoints:
            file_globals = used_globals.setdefault(self.class_file(endpoint.path), set())

            if api.response_kind(endpoint) == "binary":
                file_globals.add("Response")

            if api.streaming(endpoint) is not None or api.response_kind(endpoint) == "stream":
                file_globals.add("Stream")

        self.places = {
            pointer: _Place(
                file=self.class_file(entry.path),
                name=self.allowed_name(
                    self.names.model(api.model_name(entry)),
                    reserved=self.reserved
                    | used_globals.get(self.class_file(entry.path), set())
                    | (_CLIENT_GLOBALS if entry.path == () else frozenset()),
                    location=pointer,
                ),
            )
            for pointer, entry in api.models.items()
        }
        """Where each model is declared, by the JSON pointer of its schema."""

        self.page_files = {self.class_file(path) for path in self.present if path in api.resources} | {
            "src/resources/shared.ts"
        }
        """The files that may declare the types of methods' pages: those of the resources and of the shared types."""

        self.declared_names: dict[str, set[str]] = {}
        """The names of the models each file declares, by the file's path."""

        for place in self.places.values():
            self.declared_names.setdefault(place.file, set()).add(place.name)

        # A webhook event that is not a model is declared in the file of the first webhook method that has it, and the files of the others import it.
        self.event_places: dict[str, _Place] = {}
        """Where each webhook event that is not a model is declared, by the JSON pointer of its schema."""

        for webhook in api.webhooks:
            for event, node in webhook.events:
                if node.pointer not in self.places:
                    self.event_places.setdefault(
                        node.pointer,
                        _Place(
                            file=self.class_file(webhook.path),
                            name=self.names.pascal(self.names.snake(event)) + "WebhookEvent",
                        ),
                    )

        # A file is imported under the name of its resource, or under the names of its resource and its parents where another file's would be the same, with a number after a name that is still taken.
        files = {self.class_file(path): path for path in sorted(self.present) if path in api.resources}
        short_aliases = {file: self.names.pascal(path[-1]) + "API" for file, path in files.items()}
        alias_counts = Counter([*short_aliases.values(), "TopLevelAPI"])
        self.aliases = {"src/resources/shared.ts": "Shared", "src/resources/top-level.ts": "TopLevelAPI"}
        """The name each resource file is imported under by another file that names its types, by the file's path."""

        taken = set(self.aliases.values())
        numbers: dict[str, int] = {}

        for file, alias in short_aliases.items():
            chosen = (
                alias if alias_counts[alias] == 1 else "".join(self.names.pascal(part) for part in files[file]) + "API"
            )
            base = chosen
            number = numbers.get(base, 1)

            while chosen in taken:
                number += 1
                chosen = f"{base}{number}"

            numbers[base] = number
            taken.add(chosen)
            self.aliases[file] = chosen

        self.everywhere = frozenset({"Array", "Uploadable", *self.aliases.values()})
        """The names a type in any file can use without qualifying them: the globals and SDK types a type can name, and the import aliases."""

        self.unqualified: dict[str, set[str]] = {}
        """The names a type in each file can use without qualifying them, by the file's path: those of `everywhere` and the types the file declares. A nested type of one of these names would hide it inside its namespace."""

        for place in [*self.places.values(), *self.event_places.values()]:
            self.unqualified.setdefault(place.file, set(self.everywhere)).add(place.name)

        # A model that differs in a request, where its config names no other model for one, has a parameter version beside it. Its name is the model's with `Param` after it, and a number where a type of any file has that name, since the client's namespace exports every file's types together.
        self.param_places: dict[str, _Place] = {}
        """Where the parameter version of each model that differs in a request is declared, by the JSON pointer of the model's schema."""

        taken = (
            set(self.reserved)
            | {place.name for place in [*self.places.values(), *self.event_places.values()]}
            | {self.names.pascal(alias.name) for alias in api.model_aliases}
        )

        for pointer in sorted(self.one_way() - set(api.param_models)):
            place = self.places[pointer]
            name = place.name + "Param"
            number = 1

            while name in taken:
                number += 1
                name = f"{place.name}Param{number}"

            taken.add(name)
            self.unqualified[place.file].add(name)
            self.param_places[pointer] = _Place(file=place.file, name=name)

        self.unnamed_params = {
            (endpoint.path, self.params_name(endpoint))
            for endpoint in self.endpoints
            if api.params_setting(endpoint) is False
        }
        """The resource and name of each parameters type whose body schema's `param` extension is false, which the SDK's namespaces do not export."""

    # region === Files and names ===
    def one_way(self) -> set[str]:
        """Return the JSON pointers of the models that differ in a request, which leaves out read-only properties and has write-only ones: each model with such a property, and each model that reaches such a schema."""

        spec = self.api.spec
        parents: dict[str, list[str]] = {}
        marked: list[str] = []
        seen: set[str] = set()
        stack = [spec.node({"$ref": pointer}, pointer) for pointer in self.api.models]

        # Each schema is walked once, noting the schemas that contain it, so that those reaching a marked schema are found by walking back from it.
        while stack:
            node = stack.pop()

            if node.pointer in seen:
                continue

            seen.add(node.pointer)
            schema = node.schema
            props = [prop for _, prop in self.api.properties(node)[0]]

            if any(prop.schema.get("readOnly") or prop.schema.get("writeOnly") for prop in props):
                marked.append(node.pointer)

            children = props + [
                spec.node(schema[key], _pointer_join(node.pointer, key))
                for key in ("items", "additionalProperties")
                if isinstance(schema.get(key), dict)
            ]
            children += [
                spec.node(child, _pointer_join(node.pointer, "patternProperties", pattern))
                for pattern, child in _mapping(schema.get("patternProperties")).items()
            ]
            children += [
                spec.node(child, _pointer_join(node.pointer, key, index))
                for key in ("oneOf", "anyOf", "allOf", "prefixItems")
                for index, child in enumerate(_array(schema.get(key)))
            ]

            for child in children:
                parents.setdefault(child.pointer, []).append(node.pointer)

            stack += children

        reached = set(marked)

        while marked:
            for parent in parents.get(marked.pop(), []):
                if parent not in reached:
                    reached.add(parent)
                    marked.append(parent)

        return reached & set(self.api.models)

    def foldered(self, path: tuple[str, ...]) -> bool:
        """Return whether a resource has a folder of its own, which it does when it has nested resources or an API reference of its own."""

        return bool(self.api.resources[path].standalone_api) or self.nests(path)

    def nests(self, path: tuple[str, ...]) -> bool:
        """Return whether a resource has nested resources that the SDK has."""

        return any((*path, sub) in self.present for sub in self.api.resources[path].subresources)

    def allowed_name(self, name: str, *, reserved: frozenset[str] | set[str], location: str) -> str:
        """Return the name of a type named `name`: the name itself, or the name with `Model` after it where it is one of `reserved`."""

        chosen = name

        while chosen in reserved:
            chosen += "Model"

        if chosen != name:
            self.api.diagnose(
                "Model/NameNotAllowed",
                "warning",
                f"The type {name} has the name of a class or global the TypeScript SDK uses, so it is named {chosen}; rename it in the config to choose another name.",
                location=location,
            )

        return chosen

    def class_file(self, path: tuple[str, ...]) -> str:
        """Return the path of the file that declares a resource's class and types."""

        if path == ("$shared",):
            return "src/resources/shared.ts"

        if not path:
            return "src/resources/top-level.ts"

        joined = _file_path(path)

        return (
            f"src/resources/{joined}/{_file_path(path[-1:])}.ts"
            if self.foldered(path)
            else f"src/resources/{joined}.ts"
        )

    def tests_path(self, path: tuple[str, ...]) -> str:
        """Return the path of the file of a resource's API tests, beneath `tests/api-resources`: in a folder of the resource's own where it has nested resources, as its class's file is."""

        if not path:
            return "tests/api-resources/top-level.test.ts"

        joined = _file_path(path)

        return (
            f"tests/api-resources/{joined}/{_file_path(path[-1:])}.test.ts"
            if self.nests(path)
            else f"tests/api-resources/{joined}.test.ts"
        )

    def cls(self, path: tuple[str, ...]) -> str:
        """Return the name of a resource's class: the resource's name, with `Resource` after it where its file declares a model of that name."""

        return self.names.pascal(path[-1]) + ("Resource" if path in self.suffixed else "")

    def base_cls(self, path: tuple[str, ...]) -> str:
        """Return the name of a resource's base class with tree-shaking: `Base` and the class's name, unless an index that exports the class exports that name for another resource, as the class of a resource `base_rates` is that of a resource `rates`. Then it is the class's name and `Base`, numbered apart from those names.

        An index exports a resource with those beside it, and a resource with nested resources with them, so each of those resources' classes, and their base classes as `Base` and their names, are avoided."""

        cls = self.cls(path)
        indexes = [index for index in (path[:-1], path) if index in self.index_names]
        taken = sum((self.index_names[index] for index in indexes), Counter[str]())
        taken -= Counter({cls: len(indexes), f"Base{cls}": len(indexes)})
        base = f"Base{cls}"
        number = 1

        while taken[base]:
            base = f"{cls}Base" + (str(number) if number > 1 else "")
            number += 1

        return base

    @functools.cached_property
    def index_names(self) -> dict[tuple[str, ...], Counter[str]]:
        """Return how many resources each index exports each class name and `Base` and a class name for, by the path of the resource whose nested resources the index exports with it, or `()` for the index of the resources at the top."""

        counts: dict[tuple[str, ...], Counter[str]] = {}

        for path in self.api.resources:
            if path and not path[0].startswith("$"):
                counts.setdefault(path[:-1], Counter()).update((self.cls(path), f"Base{self.cls(path)}"))

        for path in [index for index in counts if index]:
            counts[path].update((self.cls(path), f"Base{self.cls(path)}"))

        return counts

    def alias(self, file: str) -> str:
        """Return the name a file is imported under by another file that names its types."""

        return self.aliases[file]

    def access(self, path: tuple[str, ...]) -> str:
        """Return how a resource is reached from the client, such as `classifications.universal`."""

        return ".".join(self.member(part) for part in path)

    def member(self, name: str) -> str:
        """Return the property that reaches a resource: its name in camel case."""

        return self.names.camel(name)

    def prefix(self, endpoint: _Endpoint) -> str:
        """Return the Pascal-case name the parameter and response types of a method start with."""

        if not endpoint.path:
            return "Client"

        resource = self.api.resources.get(endpoint.path)
        parts = endpoint.path if resource is not None and resource.use_namespace_in_type_names else endpoint.path[-1:]

        return "".join(self.names.pascal(self.names.singular(part)) for part in parts)

    def params_name(self, endpoint: _Endpoint) -> str:
        """Return the name of a method's parameters type, as its body schema's `param` extension sets it where it does."""

        named = self.api.params_setting(endpoint)

        return (
            self.names.pascal(named)
            if isinstance(named, str)
            else self.prefix(endpoint) + self.names.pascal(endpoint.name) + "Params"
        )

    def response_name(self, endpoint: _Endpoint) -> str:
        """Return the name of the type a method responds with when the response is not a model."""

        return self.prefix(endpoint) + self.names.pascal(endpoint.name) + "Response"

    # endregion

    # region === Types ===
    def reference(self, pointer: str, source: _Source, *, params: bool = False) -> str:
        """Return how a file names a model, or its parameter version where `params` is true and it has one, importing the file that declares it."""

        place = (self.param_places.get(pointer) if params else None) or self.places[pointer]

        if place.file == source.path:
            return place.name

        alias = self.alias(place.file)
        source.namespaces[place.file] = alias

        return f"{alias}.{place.name}"

    def part_names(self, part: _Node, *, node: _Node, owner: _Decl, names: tuple[str, ...]) -> tuple[str, ...]:
        """Return the names to translate a variant or part of a schema with: the schema's own, or, where the schema is being declared and so has none, the declaration's name where the part is another model. The part is then named rather than declared again."""

        return names or ((owner.name,) if part.pointer in self.places and part.pointer != node.pointer else ())

    def translate(
        self, node: _Node, source: _Source, *, owner: _Decl, names: tuple[str, ...], params: bool
    ) -> tuple[str, bool, str | None]:
        """Return the TypeScript type of a schema, whether it is nullable, and the description that replaces the property's; nested object types join the namespace of `owner`."""

        spec = self.api.spec
        nullable = _is_nullable(spec, node)
        kind = _kind(spec, node)

        # A model is named, except where it is itself being declared, and is sent as the model its config names as its parameter version, or else as its own parameter version.
        if node.pointer in self.places and names:
            pointer = self.api.param_models.get(node.pointer, node.pointer) if params else node.pointer

            return self.reference(pointer, source, params=params), nullable, None

        if kind == "single":
            (variant,) = _variants(spec, node)
            translated, inner_nullable, _ = self.translate(
                variant,
                source,
                owner=owner,
                names=self.part_names(variant, node=node, owner=owner, names=names),
                params=params,
            )

            return (
                translated,
                nullable or inner_nullable,
                _text(variant.schema.get("description")) or _text(node.schema.get("description")),
            )

        # An `allOf` that extends models is an interface that extends theirs.
        if kind == "allof" and self.api.bases(node) is not None:
            kind = "object"

        if kind == "allof":
            sole = _sole_part(spec, node) if node.pointer not in self.places else None
            merged = _merge_all_of(spec, node) if sole is None else node

            # A schema that is its one part with annotations, as a reference made nullable in OpenAPI 3.0 is, is that part, so that a model stays its own type. A schema whose parts cannot be merged is typed as its first part with its own keywords.
            if sole is not None or merged is node:
                part = sole or _constrained_part(spec, node, named=self.places)
                translated, inner_nullable, description = self.translate(
                    part,
                    source,
                    owner=owner,
                    names=self.part_names(part, node=node, owner=owner, names=names),
                    params=params,
                )

                return translated, nullable or inner_nullable, _text(node.schema.get("description")) or description

            return self.translate(merged, source, owner=owner, names=names, params=params)

        if kind == "literal":
            values = _enum_values(node.schema)
            values = values if values is not None else _literal_union(spec, node)
            members = [_literal(value) for value in values or [] if value is not None]

            return " | ".join(members) or "never", nullable, None

        # A union, array, or map met again inside itself, with no object between them to name it, cannot be expanded again, so it is `unknown` there.
        if kind in ("union", "array", "map"):
            key = (node.pointer, params)

            if key in self.expanding:
                return "unknown", nullable, None

            # The outermost union, array, or map of a type finds the unions inside it that need an alias, and keeps them until the type is written.
            outermost = self.repeated is None

            if self.repeated is None:
                self.repeated = dict.fromkeys(self.api.repeated_unions(node, named=self.places))

            repeated = self.repeated
            self.expanding.add(key)

            try:
                if node.pointer in repeated:
                    return (
                        self.repeated_alias(node, source, owner=owner, names=names, params=params, repeated=repeated),
                        nullable,
                        None,
                    )

                return self.compound(node, kind, source, owner=owner, names=names, params=params), nullable, None

            finally:
                self.expanding.discard(key)

                if outermost:
                    self.repeated = None

        # An object schema that names no properties and leaves `additionalProperties` out is typed as any value, so that it takes any object, such as an interface's, which an index signature refuses. One whose `additionalProperties` is true is a map.
        if kind == "unknown_object":
            return "unknown", nullable, None

        # An object schema met again inside its own interface is named, rather than declared again without end.
        if kind == "object" and (node.pointer, params) in self.open:
            return self.open[node.pointer, params], nullable, None

        # An object schema that is not a model is declared in each place it is met, named for that place, so that a schema two properties refer to has an interface for each. Where the type at the top of the file that it is in has declared it already with interfaces inside it, the interface extends that first one, so that the interfaces inside it are declared once.
        if kind == "object":
            name = self.nested_name(node, source, owner=owner, names=names)
            doc = _text(node.schema.get("description"))
            qualified = f"{owner.qualified or owner.name}.{name}"
            key = (qualified.split(".", 1)[0], node.pointer)
            first = source.interfaces.get(key)

            if first is None:
                child = self.interface(name, node, source, doc=doc, params=params, qualified=qualified)

            else:
                child = _Decl(name=name, doc=doc, props=[], extends=first, qualified=qualified)

            # Only an interface with interfaces inside it is extended, as one without them is declared again at no more cost.
            if child.children:
                source.interfaces.setdefault(key, qualified)

            owner.children.append(child)

            return f"{owner.name}.{child.name}", nullable, None

        if kind == "file":
            if self.files_or_text:
                source.helpers.add("uploadable")

                return "string | Uploadable", nullable, None

            if not params or not self.uploads:
                return "string", nullable, None

            source.helpers.add("uploadable")

            return "Uploadable", nullable, None

        # The type `null` is nullable already, so no `| null` is added to it.
        if kind in _SCALARS:
            return _SCALARS[kind], nullable and kind != "null", None

        return "unknown", nullable, None

    def nested_name(self, node: _Node, source: _Source, *, owner: _Decl, names: tuple[str, ...]) -> str:
        """Return the name of a type declared in the namespace of `owner` for a schema: the name its `naming` extension sets, or else the last name of its path, with a number where the namespace has the name already."""

        base_name = self.names.pascal(self.api.type_name(node) or (names[-1] if names else "Item")) or "Item"

        # A name that starts with a digit, as one made from a property `2nd` does, is not a type name until a word comes before it.
        if not base_name.isidentifier():
            base_name = f"Model{base_name}"

        hidden = self.unqualified.get(source.path, self.everywhere)
        open_names = set(self.open.values())

        # An interface refers to itself by its name from inside itself, so no type inside it takes that name, also with the number that tells apart nested types of one name.
        while base_name in hidden or base_name in open_names:
            base_name += "Model"

        name = owner.unique(base_name)

        while name in open_names:
            base_name += "Model"
            name = owner.unique(base_name)

        return name

    def compound(
        self, node: _Node, kind: str, source: _Source, *, owner: _Decl, names: tuple[str, ...], params: bool
    ) -> str:
        """Return the TypeScript type of a union, an array, or a map, as `kind` says the schema is."""

        spec = self.api.spec

        if kind == "union":
            return self.union(node, source, owner=owner, names=names, params=params)

        if kind == "array":
            items_schema = node.schema.get("items", {})
            items = spec.node(
                items_schema if isinstance(items_schema, dict) else {}, _pointer_join(node.pointer, "items")
            )

            # An item whose schema has the `typescript-use-array-suffix` extension is named after its array with `Item` appended, rather than after its singular.
            if names and _ext(items.schema, "typescript-use-array-suffix") is True:
                item_names = (*names[:-1], names[-1] + "_item")

            else:
                item_names = (*names[:-1], self.names.singular(names[-1])) if names else (owner.name + "Item",)

            # JSON Schema's `prefixItems` set the type of each item in turn, and `items` the type of any after them, or `false` where there may be none, which makes the array a tuple.
            prefix = node.schema.get("prefixItems")
            prefix_types: list[str] = []

            # Where the items after them may be anything, an item may be of any type, so the types of the `prefixItems`, and what they import, are not needed.
            if items_schema is not False and _kind(spec, items) == "unknown":
                prefix = None

            if isinstance(prefix, list):
                for index, prefix_schema in enumerate(prefix):
                    prefix_type, prefix_nullable, _ = self.translate(
                        spec.node(prefix_schema, _pointer_join(node.pointer, "prefixItems", str(index))),
                        source,
                        owner=owner,
                        names=item_names,
                        params=params,
                    )
                    prefix_types.append(f"{prefix_type}{' | null' if prefix_nullable else ''}")

            # Such an array has at least `minItems` of its items, none by default, and at most `maxItems`, so each item after the fewest is optional.
            if prefix_types and items_schema is False:
                least, most = _tuple_lengths(node.schema, len(prefix_types))
                places: list[str] = []

                for index, place in enumerate(prefix_types[:most]):
                    if index < least:
                        places.append(place)

                    elif " " in place:
                        places.append(f"({place})?")

                    else:
                        places.append(f"{place}?")

                return f"[{', '.join(places)}]"

            item, item_nullable, _ = self.translate(items, source, owner=owner, names=item_names, params=params)
            item = f"{item}{' | null' if item_nullable else ''}"

            # An array with `prefixItems` and more items after them may have an item of any of their types.
            if prefix_types:
                choices = list(
                    dict.fromkeys(
                        member for member_type in [*prefix_types, item] for member in _union_members(member_type)
                    )
                )
                item = "unknown" if "unknown" in choices else " | ".join(choices)

            return f"Array<{item}>"

        value, value_nullable, _ = self.translate(
            _map_values(spec, node), source, owner=owner, names=names, params=params
        )

        return f"{{ [key: string]: {value}{' | null' if value_nullable else ''} }}"

    def union(self, node: _Node, source: _Source, *, owner: _Decl, names: tuple[str, ...], params: bool) -> str:
        """Return the TypeScript type of a union, naming each object variant after its variant name."""

        spec = self.api.spec
        variants = _variants(spec, node)

        if not variants:
            # A union of JSON types, such as `type: [string, integer]`.
            scalar_types = [
                _SCALARS.get(part, "unknown") for part in _strings(node.schema.get("type")) if part != "null"
            ]

            return " | ".join(dict.fromkeys(scalar_types))

        # The variants in order, each once.
        rendered: dict[str, None] = {}

        for index, variant in enumerate(variants):
            translated, variant_nullable, _ = self.translate(
                variant,
                source,
                owner=owner,
                names=(*names, self.api.variant_name(variant, index, union=node)),
                params=params,
            )

            # A union inside a union is taken as its members, so that each appears once.
            rendered |= dict.fromkeys(_union_members(translated))

            if variant_nullable:
                rendered["null"] = None

        # `string` beside string literals would absorb them, so it becomes `string & {}`, which allows the same values while keeping the literals as suggestions.
        if "string" in rendered and any(member[:1] in ("'", '"') for member in rendered):
            return " | ".join("(string & {})" if member == "string" else member for member in rendered)

        return " | ".join(rendered)

    def repeated_alias(
        self,
        node: _Node,
        source: _Source,
        *,
        owner: _Decl,
        names: tuple[str, ...],
        params: bool,
        repeated: dict[str, str | None],
    ) -> str:
        """Return the TypeScript type of a union that the type being written would otherwise contain more than once, and that contains another union: a type alias in the namespace of `owner`, so that it is written once. The alias is named after the place where the type first meets the union, and each later place names it too. `repeated` has how such unions' aliases are named, which this adds to."""

        known = repeated[node.pointer]

        if known is not None:
            return known

        name = self.nested_name(node, source, owner=owner, names=names)
        alias = _Decl(name=name, doc=None, alias=self.union(node, source, owner=owner, names=names, params=params))
        owner.children.append(alias)
        reference = repeated[node.pointer] = f"{owner.name}.{name}"

        return reference

    # endregion

    # region === Descriptions and declarations ===
    def deprecated(self, node: _Node) -> bool | str:
        """Return whether a property is deprecated, or why it is where its schema says. A union of one variant besides `null`, as a nullable reference is, is deprecated where that variant is."""

        schema = node.schema

        if schema.get("deprecated") is not True and _kind(self.api.spec, node) == "single":
            schema = _variants(self.api.spec, node)[0].schema

        return (_deprecation_message(schema) or True) if schema.get("deprecated") is True else False

    def interface(
        self, name: str, node: _Node, source: _Source, *, doc: str | None, params: bool, qualified: str = ""
    ) -> _Decl:
        """Return the interface of an object schema, with the interfaces of the objects it contains in its namespace. It refers to itself from inside itself by its name, which the namespace it is in declares. `qualified` is its name from the top of its file, where it is nested."""

        lines: list[list[str]] = []
        decl = _Decl(name=name, doc=doc, props=lines, qualified=qualified)
        props, required = self.api.properties(node)
        bases = self.api.bases(node) if "allOf" in node.schema else None

        # An interface of an `allOf` that extends models extends theirs, with only the properties it adds.
        if bases is not None:
            props, required = self.api.properties(bases[1])
            decl.extends = ", ".join(
                self.reference(
                    self.api.param_models.get(parent.pointer, parent.pointer) if params else parent.pointer,
                    source,
                    params=params,
                )
                for parent in bases[0]
            )

        key = (node.pointer, params)
        self.open[key] = name

        # A union, array, or map met again inside the interface can name the interface, so only those met inside it are `unknown` where they recur. Each property's type is a type of its own.
        outer, self.expanding = self.expanding, set()
        outer_repeated, self.repeated = self.repeated, None
        merged = _merge_all_of(self.api.spec, node) if "allOf" in node.schema else node
        additional = merged.schema.get("additionalProperties")
        member_types: dict[str, None] = {}

        for prop_name, prop in props:
            if (prop.schema.get("readOnly") and params) or (prop.schema.get("writeOnly") and not params):
                continue

            translated, nullable, replaced = self.translate(prop, source, owner=decl, names=(prop_name,), params=params)
            comment = self.api.describe(prop, replaced)

            # An object a call passes always has the members every object has, such as `constructor`, so a parameter of such a name also allows the member.
            if params and prop_name in _OBJECT_MEMBERS:
                translated += f" | globalThis.Object[{_quote(prop_name)}]"

            deprecated = self.deprecated(prop)
            optional = "" if prop_name in required else "?"
            lines.append(
                [
                    *_property_doc(comment, deprecated=deprecated),
                    f"{_key(prop_name)}{optional}: {translated}{' | null' if nullable else ''};",
                ]
            )
            member_types |= dict.fromkeys(
                [*_union_members(translated), *(["null"] if nullable else []), *(["undefined"] if optional else [])]
            )

        # An object that allows properties besides its own, as `additionalProperties` says, has an index signature, whose type TypeScript requires to allow the type of each of its own properties too.
        if additional is True or additional == {}:
            lines.append(["[k: string]: unknown;"])

        elif isinstance(additional, dict) or (
            additional in (None, False) and _mapping(merged.schema.get("patternProperties"))
        ):
            value, value_nullable, _ = self.translate(
                _map_values(self.api.spec, merged),
                source,
                owner=decl,
                names=("additional_properties",),
                params=params,
            )
            allowed: list[str] = [*_union_members(value), *(["null"] if value_nullable else []), *member_types]
            choices = list(dict.fromkeys(allowed))
            lines.append([f"[k: string]: {'unknown' if 'unknown' in choices else ' | '.join(choices)};"])

        del self.open[key]
        self.expanding = outer
        self.repeated = outer_repeated

        return decl

    def model_decls(self, pointers: list[str], source: _Source) -> list[_Decl]:
        """Return the declarations of models, each followed by its parameter version where it has one."""

        decls: list[_Decl] = []

        for pointer in pointers:
            node = self.api.spec.node({"$ref": pointer}, pointer)
            doc = _text(node.schema.get("description"))
            decls.append(self.declare(self.places[pointer].name, node, source, doc=doc, params=False))

            if pointer not in self.param_places:
                continue

            # The parameter version takes raw binary as a file where a multipart body reaches the model, as text where only another body or a parameter does, and as either where both do.
            uploads, files_or_text = self.uploads, self.files_or_text
            multipart = pointer in self.api.sent_in[0]
            self.uploads = multipart
            self.files_or_text = multipart and pointer in self.api.sent_in[1]

            try:
                decls.append(self.declare(self.param_places[pointer].name, node, source, doc=doc, params=True))

            finally:
                self.uploads, self.files_or_text = uploads, files_or_text

        return decls

    def declare(self, name: str, node: _Node, source: _Source, *, doc: str | None, params: bool) -> _Decl:
        """Return the declaration of a named type: an interface for an object schema, a type alias otherwise."""

        kind = _kind(self.api.spec, node)

        # A deprecated schema's type is marked deprecated, with the reason where the schema provides one.
        if node.schema.get("deprecated") is True:
            message = _deprecation_message(node.schema)
            tag = f"@deprecated {message}" if message else "@deprecated"
            doc = f"{doc}\n\n{tag}" if doc else tag

        # A model is also the type of the parameters that use it, so where a multipart body reaches it, its raw binary may be a file there as well as the text it is elsewhere.
        outer_files_or_text = self.files_or_text
        self.files_or_text = outer_files_or_text or (not params and node.pointer in self.api.sent_in[0])

        try:
            # An `allOf` gets an interface only where its parts merge into one object, not where it distributes into a union.
            if kind == "object" or (
                kind == "allof" and _kind(self.api.spec, _merge_all_of(self.api.spec, node)) == "object"
            ):
                return self.interface(name, node, source, doc=doc, params=params)

            decl = _Decl(name=name, doc=doc)
            translated, nullable, _ = self.translate(node, source, owner=decl, names=(), params=params)
            decl.alias = translated + (" | null" if nullable else "")

            return decl

        finally:
            self.files_or_text = outer_files_or_text

    # endregion

    # region === Method arguments and types ===
    def variable(self, name: str) -> str:
        """Return the JavaScript variable for a name, in camel case where the name is not an identifier, and with an underscore after a reserved word or a name the method binds itself, such as `xTrace` for `X-Trace`, `class_` for `class`, and `path_` for `path`."""

        local = name if _IDENTIFIER.match(name) else self.names.camel(name)

        if not _IDENTIFIER.match(local):
            local = "_" + re.sub(r"[^\w$]", "_", local)

        return local + "_" if local in _JAVASCRIPT_RESERVED or local in _METHOD_BOUND else local

    def option_name(self, name: str) -> str:
        """Return the name of a client option in TypeScript."""

        return self.option_names[name]

    @functools.cached_property
    def option_names(self) -> dict[str, str]:
        """The TypeScript name of each client option, by its name in the config: its name in camel case, with an underscore before it where it starts with a digit, such as `_2fa` for `2fa`, as the client binds it as a variable. A reserved word, a name the client or its constructor uses, such as `timeout`, or another option's name gains trailing underscores."""

        client_methods = [self.names.camel(endpoint.name) for endpoint in self.endpoints if not endpoint.path]
        taken = set(_CLIENT_NAMES | _JAVASCRIPT_RESERVED) | {
            *client_methods,
            *(self.member(name) for name in self.api.config.resources),
        }
        names: dict[str, str] = {}

        for name in self.api.config.client_settings.opts:
            camel = self.names.camel(name)

            if not _IDENTIFIER.match(camel):
                camel = "_" + re.sub(r"[^\w$]", "_", camel)

            chosen = camel

            while chosen in taken:
                chosen += "_"

            if chosen != camel and camel not in _JAVASCRIPT_RESERVED:
                self.api.diagnose(
                    "TypeScript/NameNotAllowed",
                    "warning",
                    f"The client option {name} has the name of a setting, member, or variable of the client, or of another option, so it is named {chosen}.",
                    location=f"client_settings.opts.{name}",
                )

            taken.add(chosen)
            names[name] = chosen

        return names

    def arguments(
        self, endpoint: _Endpoint, source: _Source, owner: _Decl, *, variant: _Node | None = None
    ) -> list[_Arg]:
        """Return the arguments of a method, positional ones first, adding the types they contain to the namespace of `owner`. For a body that is a union of objects, they are those of the parameters type of `variant`. By default it is the first variant for which a value the body allows can be made, else the first, which the tests and examples pass."""

        spec = self.api.spec

        if variant is None:
            variant = self.tested_variant(endpoint)

        path_params = [param for param in endpoint.params if param.where == "path"]

        # A parameter that a client option fills is a property of the parameters, which the call may leave out.
        places: dict[str, str] = {}

        for param in endpoint.params:
            places.setdefault(param.name, param.where)

        places |= {param.name: "path" for param in path_params}
        chosen = self.api.positional(endpoint, path_params)
        positional = [name for name in chosen if not self.api.filled_by_client(places.get(name, "body"), name)]
        args: list[_Arg] = []

        # A name passed by position is the path parameter of that name, else the first parameter of that name, else a property of the body, so a query parameter or body property named like a path parameter is not passed by position too.
        taken_by_path = {param.name for param in path_params if param.name in positional}
        claimed: set[str] = set()
        self.uploads = False

        for param in endpoint.params:
            translated, nullable, _ = self.translate(param.node, source, owner=owner, names=(param.name,), params=True)
            by_position = (
                param.name in positional
                and param.name not in claimed
                and (param.where == "path" or param.name not in taken_by_path)
            )
            api_name = param.renamed or param.name
            name = self.variable(self.names.camel(api_name)) if by_position else api_name
            defaulted, value = self.api.default_value(param.node)

            if by_position:
                claimed.add(param.name)

            args.append(
                _Arg(
                    name=name,
                    api=param.name,
                    where=param.where,
                    type=translated,
                    required=param.required and not defaulted,
                    nullable=nullable and param.where not in ("path", "header", "cookie"),
                    description=self.api.describe(param.node, param.description),
                    positional=by_position,
                    deprecated=_deprecation_message(param.node.schema) or param.deprecated,
                    default=_literal(value) if defaulted else None,
                    style=self.api.param_style(param),
                )
            )

        body = endpoint.body

        if body is not None:
            node = body.node
            kind = _kind(spec, node)
            body_object = variant or self.api.body_object(body)
            self.uploads = body.content_type.startswith("multipart/")

            if body_object is not None:
                props, required = self.api.properties(body_object)

                # A call may leave out a body the operation does not require. Where the parameters are only the body's properties, each passed by name, the parameters may be left out whole, so the properties the body requires stay required; otherwise every property is optional.
                omittable = self.api.omittable_body(endpoint) and not (
                    all(arg.positional for arg in args) and not any(name in positional for name, _ in props)
                )

                for name, prop in props:
                    if prop.schema.get("readOnly"):
                        continue

                    translated, nullable, replaced = self.translate(
                        prop, source, owner=owner, names=(name,), params=True
                    )
                    defaulted, value = self.api.default_value(prop)
                    by_position = name in positional and name not in claimed and name not in taken_by_path

                    if by_position:
                        claimed.add(name)

                    args.append(
                        _Arg(
                            name=self.variable(self.names.camel(name)) if by_position else name,
                            api=name,
                            where="body",
                            type=translated,
                            required=not omittable and name in required and not defaulted,
                            nullable=nullable,
                            description=self.api.describe(prop, replaced),
                            positional=by_position,
                            deprecated=self.deprecated(prop),
                            default=_literal(value) if defaulted else None,
                        )
                    )

            else:
                name = endpoint.config.body_param_name or "body"
                translated, nullable, _ = self.translate(node, source, owner=owner, names=(name,), params=True)

                if body.content_type == "application/octet-stream" or kind == "file":
                    source.helpers.add("uploadable")
                    translated = "Uploadable"

                args.append(
                    _Arg(
                        name=name,
                        api=name,
                        where="whole",
                        type=translated,
                        required=body.required,
                        nullable=nullable,
                        description=body.description,
                    )
                )

        # Parameters of one name that go to different places, such as a query parameter and a header both called `limit`, are told apart by where they go.
        taken: set[str] = set()

        for arg in args:
            if arg.positional:
                continue

            name = arg.name
            number = 1

            while name in taken:
                name = f"{arg.name}_{arg.where}" + (str(number) if number > 1 else "")
                number += 1

            arg.name = name
            taken.add(name)

        position_of = {name: index for index, name in enumerate(dict.fromkeys(positional))}
        args.sort(key=lambda arg: (not arg.positional, position_of[arg.api] if arg.positional else 0))

        for arg in args:
            if self.api.filled_by_client(arg.where, arg.api):
                arg.required = False

        # The properties a call must pass come before those it may leave out, each in the order of where they go.
        args.sort(
            key=lambda arg: (
                not arg.positional,
                (False, 0, 0)
                if arg.positional
                else _keyword_order(endpoint.route, where=arg.where, name=arg.api, required=arg.required),
            )
        )
        self.uploads = True

        return args

    def body_variants(self, endpoint: _Endpoint) -> list[tuple[str, _Node]] | None:
        """Return the name and schema of each variant of a body that is a union of objects, which has a parameters type of its own, or `None` where the method takes the body whole. A method that streams when asked takes it whole, as its parameters type is split by whether it asks."""

        streaming = self.api.streaming(endpoint)

        if streaming is not None and streaming.discriminator is not None:
            return None

        return self.api.body_variants(endpoint)

    def tested_variant(self, endpoint: _Endpoint) -> _Node | None:
        """Return the variant of a union body whose parameters type the tests and examples of a method pass, or `None` where it takes no such union."""

        variants = self.body_variants(endpoint)

        return self.api.example_variant(endpoint, variants)[1] if variants else None

    def params_decl(self, args: list[_Arg], decl: _Decl, *, other: str | None = None) -> _Decl | None:
        """Fill and return the declaration of a method's parameters type, or `None` if every argument is passed by position. Where every argument is passed by position, the declaration is only the namespace of the types nested in their types, if they have any. `other` is the type of the other properties the body allows besides its own, if it allows any."""

        by_name = [arg for arg in args if not arg.positional]

        if not by_name:
            decl.props = None

            return decl if decl.children else None

        if len(by_name) == 1 and by_name[0].where == "whole":
            decl.props = None
            decl.alias = by_name[0].type + (" | null" if by_name[0].nullable else "")

            return decl

        lines = decl.props if decl.props is not None else []
        decl.props = lines
        member_types: dict[str, None] = {}

        # Where the parameters go to more than one place, such as the path and the body, each says where it goes.
        places = {_PLACES[arg.where] for arg in by_name}

        for arg in by_name:
            optional = "" if arg.required else "?"
            inherited = f" | globalThis.Object[{_quote(arg.name)}]" if arg.name in _OBJECT_MEMBERS else ""
            lines.append(
                [
                    *_property_doc(
                        arg.description,
                        deprecated=arg.deprecated,
                        place=_PLACES[arg.where] if len(places) > 1 else None,
                    ),
                    f"{_key(arg.name)}{optional}: {arg.type}{inherited}{' | null' if arg.nullable else ''};",
                ]
            )
            member_types |= dict.fromkeys(
                [*_union_members(arg.type), *(["null"] if arg.nullable else []), *(["undefined"] if optional else [])]
            )

        # A body that allows properties besides its own has an index signature, whose type TypeScript requires to allow the type of each argument too. A call's properties that are not arguments are sent in the body.
        if other is not None:
            choices = list(dict.fromkeys([*_union_members(other), *member_types]))
            lines.append([f"[k: string]: {'unknown' if 'unknown' in choices else ' | '.join(choices)};"])

        return decl

    def other_properties(self, endpoint: _Endpoint, source: _Source, decl: _Decl) -> str | None:
        """Return the type of the properties a method's body allows besides its own, as its `additionalProperties` or `patternProperties` say, or `None` where it allows none or is not an object."""

        node = self.api.body_object(endpoint.body)

        if node is None:
            return None

        merged = _merge_all_of(self.api.spec, node) if _kind(self.api.spec, node) == "allof" else node
        additional = merged.schema.get("additionalProperties")

        if additional is True or additional == {}:
            return "unknown"

        if not isinstance(additional, dict) and not (
            additional in (None, False) and _mapping(merged.schema.get("patternProperties"))
        ):
            return None

        value, value_nullable, _ = self.translate(
            _map_values(self.api.spec, merged), source, owner=decl, names=("additional_properties",), params=True
        )

        return f"{value} | null" if value_nullable else value

    def response_type(self, endpoint: _Endpoint, source: _Source) -> str:
        """Return the TypeScript type a method resolves to, or of each item for a paginated method."""

        response_kind = self.api.response_kind(endpoint)

        if response_kind == "none":
            return "void"

        if response_kind == "binary":
            return "Response"

        if response_kind == "text":
            return "string"

        node = self.api.response_node(endpoint)

        if node is None:
            return "unknown"

        if node.pointer in self.places:
            return self.reference(node.pointer, source)

        return self.response_name(endpoint)

    def page_type(self, endpoint: _Endpoint, source: _Source, *, page: str) -> str | None:
        """Return the name of the type of a paginated method's pages, such as `MessagesItemsCursor` for pages of `Message`, which the file that declares the type of its items declares, recording it there. The name is `None` where that file is not one of a resource or of the shared types, or where it declares a type of that name already."""

        node = self.api.response_node(endpoint)
        place = self.places.get(node.pointer) if node is not None else None
        file, item = (place.file, place.name) if place else (source.path, self.response_name(endpoint))
        name = _plural(item) + page
        declared = self.page_types.get(file, {})

        if (
            file not in self.page_files
            or declared.get(name, (page, item)) != (page, item)
            or name in self.declared_names.get(file, ())
        ):
            return None

        self.page_types.setdefault(file, {})[name] = (page, item)

        if file != source.path:
            source.page_types[name] = file

        return name

    def response_decl(self, endpoint: _Endpoint, source: _Source) -> _Decl | None:
        """Return the declaration of a method's response type when it is not a model."""

        node = self.api.response_node(endpoint)

        if node is None or node.pointer in self.places or self.api.response_kind(endpoint) not in ("json", "stream"):
            return None

        return self.declare(
            self.response_name(endpoint), node, source, doc=_text(node.schema.get("description")), params=False
        )

    # endregion

    # region === Methods ===
    def method(
        self,
        endpoint: _Endpoint,
        source: _Source,
        *,
        params: _Decl | None,
        args: list[_Arg],
        example: list[_Arg],
        on_client: bool,
        requires_params: bool = False,
    ) -> str:
        """Return the source of a method, indented for a class body, whose doc comment calls it with `example`. `requires_params` is whether a call must pass the parameters even where no argument is required, as where each variant of a union body requires one of its own."""

        by_name = [arg for arg in args if not arg.positional]
        signature = [f"{arg.name}: {arg.type}{' | null' if arg.nullable else ''}" for arg in args if arg.positional]
        holder = None
        statements: list[str] = []
        entries: list[str] = []
        locals_ = {arg.api: arg.name for arg in args if arg.positional}
        fields: dict[str, str] = {}

        response_kind = self.api.response_kind(endpoint)
        target = "this" if on_client else "this._client"
        streaming = self.api.streaming(endpoint)
        flag = next((arg for arg in by_name if streaming and arg.api == streaming.discriminator), None)
        holder_at = len(signature)
        required = False
        spread = None

        # The parts of the query and body that the request sends, gathered from the arguments.
        query_parts: list[str] = []
        body_parts: list[str] = []
        whole_body = None

        if by_name and params is not None:
            wheres = {arg.where for arg in by_name}

            # A client option fills an argument the call leaves out, and the argument's default applies where the option is not set.
            filled = {
                arg.name: f"{target}.{self.option_name(option)} ?? {arg.default if arg.default is not None else 'undefined'}"
                for arg in by_name
                if (option := self.api.filled_by_client(arg.where, arg.api))
            }
            filled |= {arg.name: arg.default for arg in by_name if arg.default is not None and arg.name not in filled}

            # Only a GET takes its query parameters as `query`; another method takes them as `params`, each taken out by name.
            if filled:
                holder = "params"

            elif wheres <= {"body", "whole"}:
                holder = "body"

            elif wheres == {"query"} and endpoint.verb == "get":
                holder = "query"

            else:
                holder = "params"

            # A body the operation does not require may be left out whole, even where it has properties it requires.
            optional_body = wheres == {"body"} and self.api.omittable_body(endpoint)
            required = requires_params or (any(arg.required for arg in by_name) and not optional_body)

            # Parameters that may be left out default to an empty object, except a whole body of another type, such as an array or a file, and a body with properties it requires.
            if required:
                signature.append(f"{holder}: {params.name}")

            elif wheres == {"whole"} or any(arg.required for arg in by_name):
                signature.append(f"{holder}?: {params.name} | null")

            else:
                signature.append(f"{holder}: {params.name} | null | undefined = {{}}")

            if holder == "params":
                if "body" in wheres:
                    spread = "body"

                elif "query" in wheres and wheres != {"query"}:
                    spread = "query"

                # A parameter whose property is not the API's name is taken out of the spread, to be sent by that name.
                picked = [arg for arg in by_name if arg.where != spread or arg.name in filled or arg.name != arg.api]
                bindings: list[str] = []
                used_locals = set(locals_.values())

                # A parameter left out of the call takes the value of the client option that fills it, or the value the SDK sends for it.
                for arg in picked:
                    local = self.variable(arg.name)

                    # A variable takes neither the name of an argument passed by position nor that of another variable, as `class` and `class_` would both be `class_`.
                    if local in used_locals:
                        local += self.names.pascal(arg.where)

                    while local in used_locals:
                        local += "_"

                    used_locals.add(local)
                    fields[arg.name] = local

                    if arg.where == "path":
                        locals_[arg.api] = local

                    default = f" = {filled[arg.name]}" if arg.name in filled else ""
                    bindings.append(_pair(arg.name, local) + default)

                if spread:
                    bindings.append(f"...{spread}")

                # A parameter named as a member every object inherits, such as `constructor`, is taken from the call's own properties, as the object itself has the member where the call leaves the parameter out. The values are then never the member, a function.
                if any(arg.name in _INHERITED for arg in picked):
                    own = f"{{ [Key in keyof {params.name}]: Exclude<{params.name}[Key], Function> }}"
                    statements.append(
                        f"const {{ {', '.join(bindings)} }} = Object.assign(Object.create(null), params) as {own};"
                    )

                else:
                    statements.append(f"const {{ {', '.join(bindings)} }} = params{'' if required else ' ?? {}'};")

                if spread == "query":
                    query_parts.append("...query")

                if spread == "body":
                    body_parts.append("...body")

                query_parts += [_pair(arg.api, fields[arg.name]) for arg in picked if arg.where == "query"]
                body_parts += [_pair(arg.api, fields[arg.name]) for arg in picked if arg.where == "body"]
                whole = next((arg for arg in by_name if arg.where == "whole"), None)
                whole_body = fields[whole.name] if whole is not None else None

            elif holder == "query":
                query_parts.append("...query")

            elif wheres == {"whole"}:
                whole_body = "body"

            else:
                body_parts.append("...body")

        # region --- Query, body, and path ---
        # An argument passed by position that is not a path parameter joins the query, the body, or the headers.
        query_parts += [_pair(arg.api, arg.name) for arg in args if arg.positional and arg.where == "query"]
        body_parts += [_pair(arg.api, arg.name) for arg in args if arg.positional and arg.where == "body"]

        # A query parameter with a style of its own is serialized by `styleQuery`.
        query_styles = {arg.api: arg.style for arg in args if arg.where == "query" and arg.style is not None}

        if query_parts and query_styles:
            source.helpers.add("style_query")
            styles = ", ".join(f"{_key(name)}: {_style(style)}" for name, style in query_styles.items())
            value = "query" if query_parts == ["...query"] else "{ " + ", ".join(query_parts) + " }"
            entries.append(f"query: styleQuery({value}, {{ {styles} }})")

        elif query_parts:
            entries.append("query" if query_parts == ["...query"] else "query: { " + ", ".join(query_parts) + " }")

        encodings = ", ".join(
            f"{_key(name)}: {_style(style)}"
            for name, style in (endpoint.body.encodings if endpoint.body else {}).items()
        )

        # A body of an object is sent even where a call can pass none of its properties, as where they are all read-only, so that a body the operation requires is there.
        sends_object = bool(body_parts) or (whole_body is None and self.api.body_object(endpoint.body) is not None)

        if body_parts == ["...body"]:
            body_value = "body"

        elif body_parts:
            body_value = "{ " + ", ".join(body_parts) + " }"

        else:
            body_value = "{}"

        # A form body is serialized by `formText`, with its `encoding` for the properties it names.
        if sends_object and endpoint.body is not None and "x-www-form-urlencoded" in endpoint.body.content_type:
            source.helpers.add("form_text")
            entries.append(f"body: formText({body_value}{f', {{ {encodings} }}' if encodings else ''})")

        # A form taken whole is serialized as its `encoding` says, which `formText` does, and otherwise as the client serializes any form.
        elif (
            whole_body is not None
            and encodings
            and endpoint.body is not None
            and "x-www-form-urlencoded" in endpoint.body.content_type
            and not self.api.null_body(endpoint)
        ):
            source.helpers.add("form_text")
            entries.append(f"body: formText({whole_body}, {{ {encodings} }})")

        elif whole_body is not None:
            entries.append("body" if whole_body == "body" else f"body: {whole_body}")

        elif sends_object:
            entries.append("body" if body_value == "body" else f"body: {body_value}")

            if self.api.omittable_body(endpoint):
                entries.append("__optionalBody: true")

        if (whole_body is not None or sends_object) and self.api.null_body(endpoint):
            entries.append("__nullBody: true")

        signature.append("options?: RequestOptions")
        source.helpers.add("options")

        # An operation with a server of its own is sent there where the client's base URL is the SDK's, and to the base URL the caller set otherwise, such as a proxy or a mock of the API.
        absolute = "//" in endpoint.server
        route = endpoint.route if absolute else endpoint.server + endpoint.route

        path_styles = {arg.api: arg.style for arg in args if arg.where == "path" and arg.style is not None}

        fills: dict[str, str] = {}

        # A path parameter with a style of its own is serialized by `pathValue`, which the `path` tag sends as it is.
        for name in re.findall(r"\{([^}]+)\}", route):
            local = locals_.get(name, self.names.camel(name))

            if name in path_styles:
                source.helpers.add("path_value")
                style = path_styles[name]
                local = f"pathValue({_quote(name)}, {local}, {_quote(style[0])}, {str(style[1]).lower()})"

            fills[name] = local

        # An empty string would leave its segment of the path empty, so that the request reaches another route, so a string that may not be null is refused, as the Python SDK refuses it.
        for arg in args:
            if arg.where == "path" and arg.type == "string" and not arg.nullable and arg.api in fills:
                local = locals_.get(arg.api, self.names.camel(arg.api))
                statements.append(
                    f"if (!{local}) throw new Error(`Expected a non-empty value for \\`{local}\\` but received ${{JSON.stringify({local})}}`);"
                )

        # Each variable of the route is filled in one pass, at each place it is, so that one named twice is not filled inside its own filling.
        route = re.sub(r"\{([^}]+)\}", lambda match: "${" + fills[match[1]] + "}", route)

        if "${" in route:
            source.helpers.add("path")
            path_expr = f"path`{route}`"

        else:
            path_expr = _quote(route)

        defaults = endpoint.config.default_request_options
        timeout = defaults.get("timeout")
        retries = defaults.get("max_retries")

        if timeout is not None:
            entries.insert(0, f"timeout: {_number(_parse_duration(timeout) * 1000)}")

        if retries is not None:
            entries.insert(0, f"maxRetries: {retries}")

        if absolute:
            entries.append(f"defaultBaseURL: {_quote(endpoint.server)}")

        entries.append("...options")
        security = self.api.endpoint_security(endpoint)

        if security is not None:
            entries.append(f"__security: [{', '.join(_quote(name) for name in security)}]")

        # endregion

        # region --- Request options ---
        # A method that streams says so after the caller's options, and how its stream is sent where that is not as server-sent events of the data alone.
        if response_kind == "stream":
            entries.append("stream: true")

        elif flag is not None:
            entries.append(
                f"stream: {self.flag_value(flag, location=holder, required=required, spread=spread, fields=fields)} ?? false"
            )

        if streaming is not None and (response_kind == "stream" or flag is not None):
            if streaming.protocol == "jsonl":
                entries.append("__streamFormat: 'jsonl'")

            elif streaming.synthesize:
                entries.append("__streamFormat: 'events'")

        headers: dict[str, str] = {name: _quote(str(value)) for name, value in self.api.resource_headers(endpoint.path)}
        stream_media = self.api.stream_media(endpoint) if response_kind == "stream" else None

        if response_kind == "none":
            _set_header(headers, "Accept", _quote("*/*"), replace=False)

        # A response that is not `application/json`, such as text or `application/vnd.shelf+json`, is asked for by its own media type, as the client otherwise asks for `application/json`. A JSON response of a media range, such as `*/*`, is asked for as `application/json`.
        elif (
            (
                response_kind in ("binary", "text")
                or response_kind == "json"
                and _is_json(endpoint.reply.content_type or "")
            )
            and endpoint.reply.content_type
            and endpoint.reply.content_type != "application/json"
        ):
            _set_header(headers, "Accept", _quote(endpoint.reply.content_type), replace=False)

        elif stream_media is not None:
            _set_header(headers, "Accept", _quote(stream_media[0]), replace=False)

        media = endpoint.body.content_type if endpoint.body else None

        # A multipart body of bytes the caller provides is sent as it is, with the media type as its content type.
        multipart = bool(
            media
            and endpoint.body
            and media.startswith("multipart/")
            and _kind(self.api.spec, endpoint.body.node) != "file"
        )

        # A media type is sent with its parameters, such as its `charset`.
        if media and endpoint.body and (media != "application/json" or endpoint.body.parameters) and not multipart:
            parameters = endpoint.body.parameters
            _set_header(
                headers, "Content-Type", _quote(f"{media}; {parameters}" if parameters else media), replace=True
            )

        # The header arguments come after the method's own headers, in an object of their own, as `buildHeaders` keeps a header that a later object sets to `undefined`. One set to null is sent as `undefined` too, as `buildHeaders` removes every header of a name set to null, a credential included.
        header_args: dict[str, str] = {}

        for arg in args:
            if arg.where == "header":
                local = arg.name if arg.positional else fields[arg.name]

                # A header whose `content` is JSON is sent as JSON, and any other value that is not a string is serialized by `headerText`, in OpenAPI's `simple` style for headers.
                if arg.style is not None and arg.style[0] == "json":
                    header_args[arg.api] = f"{local} != null ? JSON.stringify({local}) : undefined"

                elif arg.type != "string":
                    source.helpers.add("header_text")
                    explode = ", true" if arg.style is not None and arg.style[1] else ""
                    header_args[arg.api] = f"{local} != null ? headerText({local}{explode}) : undefined"

                elif arg.nullable:
                    header_args[arg.api] = f"{local} ?? undefined"

                else:
                    header_args[arg.api] = local

        cookies = [arg for arg in args if arg.where == "cookie"]

        # The cookie parameters are sent together in the `Cookie` header, which the call's own `Cookie` header replaces.
        if cookies:
            source.helpers.add("cookie_text")
            values = ", ".join(_pair(arg.api, arg.name if arg.positional else fields[arg.name]) for arg in cookies)
            styles = ", ".join(f"{_key(arg.api)}: {_style(arg.style or ('form', True, False))}" for arg in cookies)
            header_args["Cookie"] = f"cookieText({{ {values} }}, {{ {styles} }})"

        objects = [
            "{ " + ", ".join(f"{_key(name)}: {value}" for name, value in group.items()) + " }"
            for group in (headers, header_args)
            if group
        ]

        if objects:
            source.helpers.add("headers")
            entries.append(f"headers: buildHeaders([{', '.join(objects)}, options?.headers])")

        if response_kind == "binary":
            entries.append("__binaryResponse: true")

        elif response_kind == "text":
            entries.append("__textResponse: true")

        elif response_kind == "none":
            entries.append("__emptyResponse: true")

        if empty_statuses := self.api.empty_statuses(endpoint):
            entries.append(f"__emptyStatuses: [{', '.join(map(str, empty_statuses))}]")

        if endpoint.page and endpoint.verb != "get":
            entries.insert(0, f"method: {_quote(endpoint.verb)}")

        options_expr = "options" if entries == ["...options"] else "{ " + ", ".join(entries) + " }"

        # A body the operation also takes as JSON is sent as JSON where the call passes no file.
        if multipart and endpoint.body and endpoint.body.json_without_files:
            source.helpers.add("upload")
            part_types = ", ".join(f"{_key(name)}: {_quote(value)}" for name, value in endpoint.body.part_types.items())
            extra = f", {{ {encodings} }}" if encodings or part_types else ""
            extra += f", {{ {part_types} }}" if part_types else ""
            options_expr = (
                f"uploadRequestOptions({options_expr if options_expr != 'options' else '{ ...options }'}{extra})"
            )

        elif multipart:
            source.helpers.add("multipart")
            part_types = (
                ", ".join(f"{_key(name)}: {_quote(value)}" for name, value in endpoint.body.part_types.items())
                if endpoint.body
                else ""
            )

            # Another multipart media type than `multipart/form-data`, such as `multipart/mixed`, is passed after the encodings and part types, which are then passed even where empty.
            custom_multipart = media != "multipart/form-data"
            extra = f", {{ {encodings} }}" if encodings or part_types or custom_multipart else ""
            extra += f", {{ {part_types} }}" if part_types or custom_multipart else ""
            extra += f", {_quote(media or '')}" if custom_multipart else ""
            options_expr = f"multipartFormRequestOptions({options_expr if options_expr != 'options' else '{ ...options }'}, this._client{extra})"

        item = self.response_type(endpoint, source)
        returns, call = self.request_call(endpoint, source, item=item, target=target, path=path_expr, opts=options_expr)

        # endregion

        # region --- Overloads and implementation ---
        # A method that streams only when asked has an overload for each way it is called, then the implementation.
        overloads: list[str] = []

        if streaming is not None and flag is not None and params is not None:
            source.helpers.add("stream")
            event = f"Stream<{self.event_type(endpoint, streaming, source)}>"
            base_type, off_type, on_type = self.stream_params_names(streaming, params.name)
            optional = "" if required else "?"
            holder_name = signature[holder_at].split(":", 1)[0]

            empty = " | null" if endpoint.reply.bodiless else ""
            forms = [
                (f"{holder_name}{optional}: {off_type}", f"APIPromise<{item}{empty}>"),
                (f"{holder_name}: {on_type}", f"APIPromise<{event}>"),
                (f"{holder_name}{optional}: {base_type}", f"APIPromise<{event} | {item}{empty}>"),
            ]
            overloads = [
                f"{self.names.camel(endpoint.name)}({', '.join([*signature[:holder_at], form, *signature[holder_at + 1 :]])}): {return_type};"
                for form, return_type in forms
            ]
            returns = f"APIPromise<{item}> | APIPromise<{event}>"
            call = f"{call} as {returns}"

        operation = endpoint.operation
        description = str(
            endpoint.config.description
            or operation.get("description")
            or endpoint.config.summary
            or operation.get("summary")
            or ""
        )
        deprecated = self.api.deprecation(endpoint)
        snippet = self.example_snippet(endpoint, example, item, on_client=on_client)

        tags: list[str] = []

        if deprecated:
            tags.append(f"@deprecated {deprecated}" if deprecated != "deprecated" else "@deprecated")

        tags.append(f"@example\n```ts\n\x00{snippet}\x00\n```")

        name = self.names.camel(endpoint.name)
        body_lines = [*statements, f"return {call};"]
        lines = [
            *_jsdoc(description, tags),
            *overloads,
            f"{name}({', '.join(signature)}): {returns} {{",
            *("  " + line for line in body_lines),
            "}",
        ]

        # endregion

        return _indent(lines, "  ")

    # endregion

    # region === Calls of the client ===
    def request_call(
        self, endpoint: _Endpoint, source: _Source, *, item: str, target: str, path: str, opts: str
    ) -> tuple[str, str]:
        """Return the type a method returns and the call of the client that sends its request, with `opts` as its request options: a page of `item`, the unwrapped property, a stream, or the response itself."""

        unwrap = self.api.unwrap_field(endpoint)

        if endpoint.page:
            page = self.api.page_class(endpoint)
            source.helpers |= {f"page:{page}", "page_promise"}
            page_type = self.page_type(endpoint, source, page=page)

            return (
                f"PagePromise<{page_type or f'{page}<{item}>'}, {item}>",
                f"{target}.getAPIList({path}, {page}<{item}>, {opts})",
            )

        # A method resolves to `null` for a successful response that has no body.
        empty = " | null" if endpoint.reply.bodiless else ""

        if unwrap is not None:
            source.helpers.add("promise")

            # A response that need not have the envelope property resolves to `undefined` where it lacks it. A response with no body has no envelope to unwrap.
            optional = self.api.unwrap_optional(endpoint)
            request = f"{target}.{endpoint.verb}<{{ {_key(unwrap)}{'?' if optional else ''}: {item} }}{empty}>({path}, {opts})"
            field = f".{unwrap}" if _IDENTIFIER.match(unwrap) else f"[{_quote(unwrap)}]"

            return (
                f"APIPromise<{item}{' | undefined' if optional else ''}{empty}>",
                f"{request}._thenUnwrap((obj) => {'obj && ' if empty else ''}obj{field})",
            )

        if self.api.response_kind(endpoint) == "stream":
            source.helpers |= {"promise", "stream"}
            returns = f"APIPromise<Stream<{item}>>"

            return returns, f"{target}.{endpoint.verb}({path}, {opts}) as {returns}"

        source.helpers.add("promise")

        return f"APIPromise<{item}{empty}>", f"{target}.{endpoint.verb}({path}, {opts})"

    # endregion

    # region === Methods that stream when asked ===
    def flag_value(
        self, flag: _Arg, *, location: str | None, required: bool, spread: str | None, fields: dict[str, str]
    ) -> str:
        """Return the expression of the argument that asks a method for a stream, where `fields` names the variable of each property taken out of the parameters."""

        if flag.name in fields:
            return fields[flag.name]

        owner = location if location in ("body", "query") else spread or "params"
        access = f".{flag.name}" if _IDENTIFIER.match(flag.name) else f"[{_quote(flag.name)}]"

        return f"{owner}{'' if required or owner == spread else '?'}{access}"

    def stream_params_names(self, streaming: _Streaming, name: str) -> tuple[str, str, str]:
        """Return the names of the parameter types of a method that streams only when asked: their shared base, the one that does not ask, and the one that does."""

        base = self.names.pascal(streaming.params_type_name) if streaming.params_type_name else name

        return f"{base}Base", f"{base}NonStreaming", f"{base}Streaming"

    def event_type(self, endpoint: _Endpoint, streaming: _Streaming, source: _Source) -> str:
        """Return the TypeScript type of each event of a method that streams only when asked."""

        if streaming.event is None:
            return "unknown"

        if streaming.event.pointer in self.places:
            return self.reference(streaming.event.pointer, source)

        return self.prefix(endpoint) + self.names.pascal(endpoint.name) + "Event"

    # endregion

    # region === Examples ===
    def response_variable(self, endpoint: _Endpoint, item: str) -> str:
        """Return the variable an example assigns a method's response, or each item of its pages, to, in camel case. A model, and an item of a page, is named by its type, and an array of a model, or of an `allOf` of only a model, by the plural of its name. A type that a method to create, retrieve, get, update, delete, or list names for itself is named after its resource, in the plural for an array or a list. Any other response is `response`."""

        if item in ("void", "string", "unknown", "Response"):
            return "response"

        node = self.api.response_node(endpoint)
        items = (
            self.api.spec.node(node.schema["items"], _pointer_join(node.pointer, "items"))
            if node is not None and _kind(self.api.spec, node) == "array" and isinstance(node.schema.get("items"), dict)
            else None
        )
        model = (_sole_part(self.api.spec, items) or items) if items is not None else None

        if endpoint.page or node is not None and node.pointer in self.places:
            name = self.names.camel(self.names.snake(item.rsplit(".", 1)[-1]))

        elif model is not None and model.pointer in self.places:
            name = _plural(self.names.camel(self.names.snake(self.places[model.pointer].name)))

        elif endpoint.path and endpoint.name in ("create", "retrieve", "get", "update", "delete", "list"):
            singular = self.names.camel(self.names.singular(endpoint.path[-1]))
            name = _plural(singular) if items is not None or endpoint.name == "list" else singular

        else:
            name = "response"

        return _example_variable(name, client=self.api.config.client_settings.default_client_example_name)

    def example_snippet(self, endpoint: _Endpoint, args: list[_Arg], item: str, *, on_client: bool) -> str:
        """Register the example of a method's doc comment for formatting, and return its key."""

        call = self.example_call(
            endpoint,
            args,
            file="fs.createReadStream('path/to/file')",
            on_client=on_client,
            variable=self.api.config.client_settings.default_client_example_name,
        )
        response_kind = self.api.response_kind(endpoint)
        variable = self.response_variable(endpoint, item)

        if endpoint.page:
            code = f"// Automatically fetches more pages as needed.\nfor await (const {variable} of {call}) {{\n  // ...\n}}"

        elif response_kind == "none":
            code = f"await {call};"

        elif response_kind == "binary":
            code = f"const response = await {call};\n\nconst content = await response.blob();\nconsole.log(content);"

        elif response_kind == "stream":
            code = f"const stream = await {call};\n\nfor await (const {variable} of stream) {{\n  console.log({variable});\n}}"

        else:
            code = f"const {variable} = await {call};"

        snippet = f"doc{len(self.snippets)}"
        self.snippets[snippet] = (code, 60)

        return snippet

    def example_call(
        self,
        endpoint: _Endpoint,
        args: list[_Arg],
        *,
        file: str,
        on_client: bool,
        everything: bool = False,
        variable: str = "client",
        options: str | None = None,
        fill: Literal["provided", "required", "every"] = "provided",
    ) -> str:
        """Return a call of a method, on the client named `variable`, with example values for its required arguments, or for all of them, and the request options `options` after them where provided. `fill` decides which properties of the objects of each value are filled, as in `fill_example`."""

        variant = self.tested_variant(endpoint)

        # The arguments of one call share the schemas their objects have met, so that a model met again in a later argument has only the properties it must have.
        reached: set[str] = set()
        values = [
            _literal(
                self.api.example(endpoint, arg.where, arg.api, variant=variant, fill=fill, reached=reached), file=file
            )
            for arg in args
            if arg.positional
        ]
        passed = {
            arg.name: self.api.example(endpoint, arg.where, arg.api, variant=variant, fill=fill, reached=reached)
            for arg in self.called(endpoint, args, everything=everything)
            if not arg.positional
        }
        whole = next((arg for arg in args if arg.where == "whole" and not arg.positional), None)
        streaming = self.api.streaming(endpoint)
        flag = next((arg for arg in args if streaming and arg.api == streaming.discriminator), None)

        # A call with every argument leaves off the stream that a method returns only when asked.
        if fill == "every" and flag is not None and flag.name in passed:
            passed[flag.name] = False

        if whole is not None and whole.name in passed and len([arg for arg in args if not arg.positional]) == 1:
            values.append(_literal(passed[whole.name], file=file))

        elif passed:
            values.append(_literal(passed, file=file))

        if options is not None:
            values.append(options)

        access = variable if on_client else f"{variable}.{self.access(endpoint.path)}"

        return f"{access}.{self.names.camel(endpoint.name)}({', '.join(values)})"

    def called(self, endpoint: _Endpoint, args: list[_Arg], *, everything: bool) -> list[_Arg]:
        """Return the arguments that an example call of a method passes: its required ones, or all those it can pass together."""

        # The optional body properties that the body's `minProperties` needs are passed with the required arguments.
        variant = self.tested_variant(endpoint)
        filled = self.api.filled(
            endpoint, [arg.api for arg in args if arg.where == "body" and not arg.required], variant=variant
        )
        needed = {
            arg.name for arg in args if arg.required or arg.positional or arg.where == "body" and arg.api in filled
        }
        chosen = (
            self.api.passable(endpoint, [(arg.where, arg.api, arg.name in needed) for arg in args], variant=variant)
            if everything
            else set()
        )

        return [arg for arg in args if arg.name in needed or (arg.where, arg.api) in chosen]

    # endregion

    # region === Resources ===
    def resources(self) -> None:
        """Produce the file of each resource, the files that export them, and the API tests."""

        # The type of each method's pages is declared in the file of the type of its items, which may be produced before the method's own file.
        for endpoint in self.endpoints:
            if endpoint.page:
                self.page_type(endpoint, _Source(self.class_file(endpoint.path)), page=self.api.page_class(endpoint))

        self.resource_level(self.api.config.resources, ())

        if any(not entry.path for entry in [*self.endpoints, *self.api.models.values(), *self.api.model_aliases]):
            self.top_level()

        shared_models = [pointer for pointer, entry in self.api.models.items() if entry.path == ("$shared",)]

        if shared_models or any(alias.path == ("$shared",) for alias in self.api.model_aliases):
            source = _Source("src/resources/shared.ts")
            decls = self.model_decls(sorted(shared_models, key=lambda pointer: self.places[pointer].name), source)
            decls += self.alias_decls(("$shared",), source)

            pages = self.page_types.get(source.path, {})
            source.helpers |= {f"page:{page}" for page, _ in pages.values()}
            imports = [line for line in source.imports(subresources=[]) if "APIResource" not in line]
            self.files[source.path] = (
                _HEADER
                + ("\n" + "\n".join(imports) + "\n" if imports else "")
                + "\n"
                + "\n\n".join(
                    [
                        *(decl.render() for decl in decls),
                        *(f"export type {name} = {page}<{item}>;" for name, (page, item) in pages.items()),
                    ]
                )
                + "\n"
            )
            self.exports[("$shared",)] = [decl.name for decl in decls] + list(pages)

        entries = []

        for name in self.api.config.resources:
            path = (name,)

            if name in ("$client", "$shared") or path not in self.present:
                continue

            module = _relative("src/resources/index.ts", self.class_file(path))
            types = [] if self.api.resources[path].standalone_api else [f"type {name}" for name in self.exports[path]]
            bases = [self.base_cls(path)] if self.target.options.get("enable_treeshaking") else []
            entries.append(
                (self.cls(path), f"export {{ {', '.join([self.cls(path), *bases, *types])} }} from '{module}';")
            )

        if ("$shared",) in self.exports:
            entries.append(
                (
                    "Shared",
                    f"export {{ {', '.join('type ' + name for name in self.exports[('$shared',)])} }} from './shared';",
                )
            )

        if () in self.exports:
            entries.append(
                (
                    "TopLevel",
                    f"export {{ {', '.join('type ' + name for name in self.exports[()])} }} from './top-level';",
                )
            )

        self.files["src/resources/index.ts"] = _HEADER + "\n" + "\n".join(line for _, line in sorted(entries)) + "\n"

    def resource_level(self, resources: dict[str, _Resource], path: tuple[str, ...]) -> None:
        """Produce the files of every resource beneath a level of resources, the nested ones first."""

        for name, resource in resources.items():
            resource_path = (*path, name)

            if name in ("$client", "$shared") or resource_path not in self.present:
                continue

            self.resource_level(resource.subresources, resource_path)
            self.resource_file(resource_path)

    def resource_file(self, path: tuple[str, ...]) -> None:
        """Produce the file of a resource, the files that export it, and its API tests."""

        resource = self.api.resources[path]
        file = self.class_file(path)
        source = _Source(file)
        cls = self.cls(path)

        models = sorted((self.places[entry.pointer].name, entry.pointer) for entry in self.api.models_at.get(path, []))
        decls: list[_Decl] = self.model_decls([pointer for _, pointer in models], source)
        decls += self.alias_decls(path, source)

        methods, responses, params_decls = self.methods(path, source, on_client=False)
        webhook_methods, webhook_decls = self.webhook_members(path, source)
        socket_methods, socket_decls, connections = self.socket_members(path, source)
        methods += webhook_methods + socket_methods + self.method_alias_fields(path)
        num_before_params = len(decls) + len(responses)
        decls += responses + params_decls + webhook_decls + socket_decls

        # The file declares the types of the pages of its items, after its responses, and its methods' pages of others' items are imported and exported again.
        pages = self.page_types.get(file, {})
        source.helpers |= {f"page:{page}" for page, _ in pages.values()}
        names = [decl.name for decl in decls]
        names[num_before_params:num_before_params] = list(pages)
        exported = [name for name in names if (path, name) not in self.unnamed_params]
        self.exports[path] = exported

        # A file written by hand replaces this one, so its methods' use of `headerText` does not count.
        self.header_text |= "header_text" in source.helpers and not resource.custom

        subs = [sub for sub in resource.subresources if (*path, sub) in self.present]
        sub_imports = []
        fields = []
        statics = []
        namespace = [f"export {{ {', '.join(f'type {name} as {name}' for name in exported)} }};"] if exported else []

        # A page type a nested resource declares is imported with its other types, and its namespace exports it, so it is not imported on its own too, nor does that import take its name.
        nested_exports = {name for sub in subs for name in self.exports[(*path, sub)]}

        for name in [name for name in source.page_types if name in nested_exports]:
            del source.page_types[name]

        # The resource's namespace exports its own types and those of its nested resources, each name once, and a nested name that the file's other imports bind, such as `Stream`, is imported under another.
        exported_by = {name: ".".join(path) for name in exported}
        taken = _bound_names("\n".join([*source.imports(subresources=[]), *connections])) | {
            cls,
            *(decl.name for decl in decls),
        }

        for sub in subs:
            sub_path = (*path, sub)
            sub_cls = self.cls(sub_path)
            sub_file = self.class_file(sub_path)
            sub_alias = self.alias(sub_file)
            hidden = sub_path in self.hidden
            import_names: dict[str, str] = {}

            for name in [*([] if hidden else [sub_cls]), *self.exports[sub_path]]:
                if name in exported_by:
                    raise _SpecError(
                        "Model/GeneratedNameClash",
                        f"The resources {exported_by[name]} and {'.'.join(sub_path)} both export a type named {name}; rename a resource, method, model, or webhook event in the config, or use the `naming` or `param` extension, so that they differ.",
                    )

                exported_by[name] = ".".join(sub_path)
                import_names[name] = name

                while import_names[name] in taken:
                    import_names[name] += "_"

                taken.add(import_names[name])

            sub_imports.append(
                (sub_alias, source.module(sub_file), [_imported(name, chosen) for name, chosen in import_names.items()])
            )

            # The nested resource's import also names its types, so the file does not import it a second time.
            source.namespaces.pop(sub_file, None)
            fields.append(f"  {self.member(sub)}: {sub_alias}.{sub_cls} = new {sub_alias}.{sub_cls}(this._client);")
            sub_types = [f"type {import_names[name]} as {name}" for name in self.exports[sub_path]]

            if hidden:
                if sub_types:
                    namespace.append(f"export {{ {', '.join(sub_types)} }};")

                continue

            statics.append((sub_cls, import_names[sub_cls], sub_alias))

            # With tree-shaking, the class's static getter is the nested resource, so the namespace names only its type, as an alias, since an export of the same name would be circular.
            if self.target.options.get("enable_treeshaking"):
                namespace.append(
                    f"export type {sub_cls} = {sub_alias}.{sub_cls};"
                    + (f"\n  export {{ {', '.join(sub_types)} }};" if sub_types else "")
                )

            else:
                namespace.append(f"export {{ {', '.join([f'{import_names[sub_cls]} as {sub_cls}', *sub_types])} }};")

        doc = self.api.resource_doc(path)
        parts = ["\n".join(source.imports(subresources=sub_imports))]

        # With tree-shaking, a base class has the methods alone, and the class extends it with the nested resources, which it names in static getters rather than in statements after it, so that a bundler leaves them out where only the base class is used.
        if self.target.options.get("enable_treeshaking"):
            methods_cls = self.base_cls(path)

            if methods_cls in taken or methods_cls in exported_by:
                raise _SpecError(
                    "Model/GeneratedNameClash",
                    f"The resource {'.'.join(path)} has the base class {methods_cls}, which its file already binds; rename the resource or the type.",
                )

            # A static field would be compiled to an assignment after the class, which a bundler keeps, so each nested resource is a static getter.
            getters = [
                f"  static get {sub_cls}(): typeof {alias}.{sub_cls} {{\n    return {name};\n  }}\n"
                for sub_cls, name, alias in statics
            ] + fields
            methods_body = "\n\n".join(methods)
            parts.append(
                "\n".join(
                    [
                        f"/**\n * The methods of {cls} without its nested resources.\n */",
                        f"export class {methods_cls} extends APIResource {{\n{methods_body}\n}}"
                        if methods_body
                        else f"export class {methods_cls} extends APIResource {{}}",
                    ]
                )
            )
            parts.append(
                "\n".join(
                    [
                        *_jsdoc(doc),
                        f"export class {cls} extends {methods_cls} {{\n" + "\n".join(getters) + "\n}"
                        if getters
                        else f"export class {cls} extends {methods_cls} {{}}",
                    ]
                )
            )

        else:
            members = "\n".join(fields) + ("\n\n" if fields and methods else "") + "\n\n".join(methods)
            body = (
                f"export class {cls} extends APIResource {{\n{members}\n}}"
                if members
                else f"export class {cls} extends APIResource {{}}"
            )
            parts.append("\n".join([*_jsdoc(doc), body]))

            if statics:
                parts.append("\n".join(f"{cls}.{sub_cls} = {name};" for sub_cls, name, _ in statics))

        parts += [f"export type {name} = {page}<{item}>;" for name, (page, item) in pages.items()]
        parts += connections
        parts += [decl.render() for decl in decls]

        if namespace:
            parts.append(
                f"export declare namespace {cls} {{\n" + "\n\n".join("  " + block for block in namespace) + "\n}"
            )

        if source.page_types:
            parts.append(f"export {{ {', '.join(f'type {name}' for name in sorted(source.page_types))} }};")

        self.files[file] = _HEADER + "\n" + "\n\n".join(parts) + "\n"

        if self.foldered(path):
            joined = _file_path(path)
            leaf = _file_path(path[-1:])
            self.files[f"src/resources/{joined}.ts"] = f"{_HEADER}\nexport * from './{leaf}/index';\n"

            # With tree-shaking, each resource's base class is exported beside it.
            use_treeshaking = bool(self.target.options.get("enable_treeshaking"))
            own_names = [
                cls,
                *([self.base_cls(path)] if use_treeshaking else []),
                *([] if resource.standalone_api else [f"type {name}" for name in exported]),
            ]

            # The lines are in the order of the classes they export, and a line of types alone, of a nested resource its parent alone reaches, comes after them.
            entries = [((False, cls), f"export {{ {', '.join(own_names)} }} from './{leaf}';")]

            for sub in subs:
                sub_path = (*path, sub)
                sub_cls = self.cls(sub_path)
                sub_resource = self.api.resources[sub_path]
                types = [] if sub_resource.standalone_api else [f"type {name}" for name in self.exports[sub_path]]
                classes = (
                    []
                    if sub_path in self.hidden
                    else [sub_cls, *([self.base_cls(sub_path)] if use_treeshaking else [])]
                )

                if classes or types:
                    entries.append(
                        (
                            (not classes, sub_cls),
                            f"export {{ {', '.join([*classes, *types])} }} from './{_file_path((sub,))}';",
                        )
                    )

            self.files[f"src/resources/{joined}/index.ts"] = (
                _HEADER + "\n" + "\n".join(line for _, line in sorted(entries)) + "\n"
            )

        if resource.standalone_api:
            self.files[f"src/resources/{_file_path(path)}/api.md"] = self.reference_md([path], heading=1)

        if path in self.api.endpoints_at:
            self.test_file(path)

    # endregion

    # region === Methods of a resource ===
    def methods(
        self, path: tuple[str, ...], source: _Source, *, on_client: bool
    ) -> tuple[list[str], list[_Decl], list[_Decl]]:
        """Return the methods of a resource, and the declarations of their responses and parameters."""

        methods: list[str] = []
        responses: list[_Decl] = []
        params_decls: list[_Decl] = []

        for endpoint in self.api.endpoints_at.get(path, []):
            decl = _Decl(name=self.params_name(endpoint), doc=None, props=[])
            variants = self.body_variants(endpoint)
            streaming = self.api.streaming(endpoint)

            # A page's own query parameters are those of its parameters type, which the method's parameters type extends.
            page_query = set(_mappings(endpoint.page.get("request"))) if endpoint.page else set()

            # A body that is a union of objects makes the parameters type a union of a parameters type for each, nested in its namespace, each extending the page's parameters type where it has the page's query parameters. The method takes any argument of any of them.
            if variants:
                children = [
                    _Decl(
                        name=name,
                        doc=_text(node.schema.get("description")),
                        props=[],
                        qualified=f"{decl.name}.{name}",
                    )
                    for name, node in variants
                ]
                variant_args = [
                    self.arguments(endpoint, source, child, variant=node)
                    for child, (_, node) in zip(children, variants, strict=True)
                ]

                # A variant whose every argument is passed by position is an empty interface, so that the union names a type for it.
                for child, child_args in zip(children, variant_args, strict=True):
                    child_own_args = [
                        arg for arg in child_args if arg.positional or arg.where != "query" or arg.api not in page_query
                    ]
                    self.params_decl(child_own_args, child)

                    if child.props is None and not child.alias:
                        child.props = []

                    if len(child_own_args) < len(child_args):
                        child.extends = f"{self.api.page_class(endpoint)}Params"
                        source.helpers.add(f"page_params:{self.api.page_class(endpoint)}")

                # The example calls the method as its tests do.
                args = _merged(variant_args)
                tested = self.api.example_variant(endpoint, variants)[1]
                example = next(
                    candidate for candidate, (_, node) in zip(variant_args, variants, strict=True) if node is tested
                )
                requires_params = all(
                    any(arg.required and not arg.positional for arg in candidate) for candidate in variant_args
                )

                own_args = args
                decl.props = None
                decl.alias = " | ".join(f"{decl.name}.{child.name}" for child in children)
                decl.children = children
                decl.declared = True
                params = decl

            else:
                args = self.arguments(endpoint, source, decl)
                example = args
                requires_params = False
                own_args = [arg for arg in args if arg.positional or arg.where != "query" or arg.api not in page_query]
                params = self.params_decl(own_args, decl, other=self.other_properties(endpoint, source, decl))

            if len(own_args) < len(args):
                page = self.api.page_class(endpoint)
                params = decl
                decl.props = decl.props if decl.props is not None else []
                decl.extends = f"{page}Params"
                source.helpers.add(f"page_params:{page}")

            response = self.response_decl(endpoint, source)
            flag = next(
                (arg for arg in args if streaming and arg.api == streaming.discriminator and not arg.positional), None
            )

            if response is not None:
                responses.append(response)

            if params is not None:
                params_decls.append(params)

            # A method that streams only when asked takes either of two parameter types, which share every argument but the one that asks.
            if streaming is not None and flag is not None and params is not None and params.props is not None:
                base_type, off_type, on_type = self.stream_params_names(streaming, params.name)
                params_decls += [
                    _Decl(name=base_type, doc=None, props=params.props),
                    _Decl(
                        name=off_type,
                        doc=None,
                        props=[
                            [
                                *_jsdoc(flag.description),
                                f"{_key(flag.name)}?: false{' | null' if flag.nullable else ''};",
                            ]
                        ],
                        extends=base_type,
                    ),
                    _Decl(
                        name=on_type,
                        doc=None,
                        props=[[*_jsdoc(flag.description), f"{_key(flag.name)}: true;"]],
                        extends=base_type,
                    ),
                ]
                params.props = None
                params.alias = f"{off_type} | {on_type}"

                if streaming.event is not None and streaming.event.pointer not in self.places:
                    name = self.event_type(endpoint, streaming, source)
                    responses.append(
                        self.declare(
                            name,
                            streaming.event,
                            source,
                            doc=_text(streaming.event.schema.get("description")),
                            params=False,
                        )
                    )

            methods.append(
                self.method(
                    endpoint,
                    source,
                    params=params,
                    args=args,
                    example=example,
                    on_client=on_client,
                    requires_params=requires_params,
                )
            )

        return methods, responses, params_decls

    def alias_decls(self, path: tuple[str, ...], source: _Source) -> list[_Decl]:
        """Return the type aliases that provide the models of a resource under other names."""

        return [
            _Decl(
                name=self.names.pascal(alias.name),
                doc=f"@deprecated {alias.deprecated}" if alias.deprecated else None,
                alias=self.reference(alias.to, source),
            )
            for alias in self.api.model_aliases_at.get(path, [])
        ]

    def method_alias_fields(self, path: tuple[str, ...]) -> list[str]:
        """Return the fields that provide the methods of a resource under other names, each deprecated where the alias or its method is."""

        by_name = {endpoint.name: endpoint for endpoint in self.api.endpoints_at.get(path, [])}
        fields: list[str] = []

        for alias in self.api.method_aliases_at.get(path, []):
            if alias.to not in by_name:
                raise ValueError(
                    f"The alias {alias.name} points to {alias.to}, which is not an HTTP method of its resource."
                )

            target = self.names.camel(alias.to)
            deprecated = alias.deprecated or self.api.deprecation(by_name[alias.to])
            tags: list[str] = []

            if deprecated:
                tags.append(f"@deprecated {deprecated}" if deprecated != "deprecated" else "@deprecated")

            lines = [*_jsdoc(f"Another name of `{target}`.", tags), f"{self.names.camel(alias.name)} = this.{target};"]
            fields.append(_indent(lines, "  "))

        return fields

    # endregion

    # region === Webhooks, websockets, and top-level methods ===
    def webhook_members(self, path: tuple[str, ...], source: _Source) -> tuple[list[str], list[_Decl]]:
        """Return the webhook methods of a resource and the declarations of the types they return: a union of the events, with an interface for each event that is not a model."""

        methods: list[str] = []
        decls: list[_Decl] = []
        declared: set[str] = set()

        for webhook in self.api.webhooks_at.get(path, []):
            members: list[str] = []

            for event, node in webhook.events:
                if node.pointer in self.places:
                    members.append(self.reference(node.pointer, source))

                    continue

                place = self.event_places[node.pointer]

                if place.file != source.path:
                    alias = self.alias(place.file)
                    source.namespaces[place.file] = alias
                    members.append(f"{alias}.{place.name}")

                    continue

                # An event that two webhook methods of the resource share is declared once.
                if place.name not in declared:
                    declared.add(place.name)
                    decls.append(
                        self.declare(place.name, node, source, doc=_text(node.schema.get("description")), params=False)
                    )

                members.append(place.name)

            union = self.names.pascal(webhook.name) + "WebhookEvent"
            decls.append(_Decl(name=union, doc=None, alias=" | ".join(dict.fromkeys(members)) or "unknown"))
            option = webhook.key_option

            if option is not None and option not in self.api.config.client_settings.opts:
                raise _SpecError(
                    "ClientOpt/NotFound",
                    f"The webhook method {webhook.name} names the client option {option}, which the config lacks.",
                )

            description = webhook.config.description or webhook.config.summary
            deprecated = self.api.language_text(webhook.config.deprecated)
            tags = [f"@deprecated {deprecated}"] if deprecated else []
            name = self.names.camel(webhook.name)
            lead = f"{description}\n\n" if description else ""

            if option is not None:
                source.helpers.add("webhook")
                field = self.option_name(option)
                summary = lead + "Verifies that a webhook payload was signed with the webhook key, then parses it."
                body_tag = "@param body The body of the webhook request, exactly as received"
                key_tag = f"The signing key, which defaults to the client's `{field}`"
                together = "{ headers: HeadersLike; key?: string | Uint8Array | null }"

                # The headers and the key may be passed apart or together in an object, as `{ headers, key }`. The object is told from headers by its `headers` property containing headers, an object or an array of pairs, where the values of one header named `headers` are strings.
                lines = [
                    *_jsdoc(
                        summary,
                        [body_tag, "@param options The headers of the webhook request, and the signing key", *tags],
                    ),
                    f"{name}(body: string, options: {together}): {union};",
                    *_jsdoc(
                        summary,
                        [body_tag, "@param headers The headers of the webhook request", f"@param key {key_tag}", *tags],
                    ),
                    f"{name}(body: string, headers: HeadersLike, key?: string | Uint8Array | null): {union};",
                    f"{name}(body: string, headers: HeadersLike | {together}, key?: string | Uint8Array | null): {union} {{",
                    "  const passed = headers as { headers?: unknown; key?: string | Uint8Array | null } | null | undefined;",
                    "  const inner = passed?.headers;",
                    "  const both = typeof inner === 'object' && inner !== null && !(Array.isArray(inner) && inner.every((value) => typeof value === 'string'));",
                    f"  const secret = (both ? passed?.key : key) ?? this._client.{field};",
                    "",
                    "  if (secret == null) {",
                    f'    throw new Error("Cannot verify a webhook without a key on either the client\'s {field} or passed in as an argument");',
                    "  }",
                    "",
                    f"  verifyWebhook(body, (both ? passed?.headers : headers) as HeadersLike, secret, {_quote(webhook.key_encoding)});",
                    "",
                    f"  return JSON.parse(body) as {union};",
                    "}",
                ]

            else:
                lines = [
                    *_jsdoc(
                        lead + "Parses a webhook payload without verifying its signature.",
                        ["@param body The body of the webhook request", *tags],
                    ),
                    f"{name}(body: string): {union} {{",
                    f"  return JSON.parse(body) as {union};",
                    "}",
                ]

            methods.append(_indent(lines, "  "))

        return methods, decls

    def event_type_of(self, node: _Node, name: str, *, source: _Source, decls: list[_Decl], params: bool) -> str:
        """Return the type of a websocket's events: the model, or a type declared under `name` and added to `decls`."""

        if node.pointer in self.places:
            return self.reference(node.pointer, source, params=params)

        decls.append(self.declare(name, node, source, doc=_text(node.schema.get("description")), params=params))

        return name

    def socket_members(self, path: tuple[str, ...], source: _Source) -> tuple[list[str], list[_Decl], list[str]]:
        """Return the websocket methods of a resource, the declarations of their event and parameter types, and the classes of their connections."""

        methods: list[str] = []
        decls: list[_Decl] = []
        connections: list[str] = []
        header_auth = self.authentication()["header_auth"]

        for socket in self.api.sockets_at.get(path, []):
            stem, connection = self.api.socket_names(socket)
            prefix = self.names.pascal(stem)
            server = self.event_type_of(
                socket.server_event, prefix + "ServerEvent", source=source, decls=decls, params=False
            )
            client = self.event_type_of(
                socket.client_event, prefix + "ClientEvent", source=source, decls=decls, params=True
            )

            params_name = self.names.pascal(self.names.singular(path[-1])) + self.names.pascal(socket.name) + "Params"
            path_names: list[str] = list(dict.fromkeys(re.findall(r"\{([^}]+)\}", socket.route)))

            # The query is sent as the rest of the parameters, so a path parameter named as a query parameter is named with `_path` after it.
            query_names = (
                {name for name, _ in self.api.properties(socket.query)[0]} if socket.query is not None else set()
            )
            keys: dict[str, str] = {}

            for name in path_names:
                key = name + "_path" if name in query_names else name

                while key in query_names or key in keys.values():
                    key += "_"

                keys[name] = key

            lines = [[f"{_key(keys[name])}: string;"] for name in path_names]
            params = _Decl(name=params_name, doc=None, props=lines)
            required = bool(path_names)

            if socket.query is not None:
                query = self.interface(params_name, socket.query, source, doc=None, params=True)
                lines += query.props or []
                params.children = query.children
                params.taken = query.taken
                required = required or bool(self.api.properties(socket.query)[1])

            locals_ = {name: self.variable(self.names.camel(name)) for name in path_names}
            route = socket.route

            # Each variable is filled in one pass, so that a local's own `{...}` is not filled again.
            route = re.sub(
                r"\{([^}]+)\}",
                lambda match: "${" + locals_[match[1]] + "}" if match[1] in locals_ else match[0],
                route,
            )

            if "${" in route:
                source.helpers.add("path")
                path_expr = f"path`{route}`"

            else:
                path_expr = _quote(route)

            source.helpers.add("socket")
            cls = self.names.pascal(connection) + "Connection"
            discriminator = str(_mapping(socket.server_event.schema.get("discriminator")).get("propertyName") or "type")
            signature: list[str] = []
            statements: list[str] = []

            if params.props:
                decls.append(params)
                signature.append(f"params: {params_name}" if required else f"params: {params_name} = {{}}")
                picked = ", ".join(_pair(keys[name], local) for name, local in locals_.items())
                statements.append(f"const {{ {picked}, ...query }} = params;" if picked else "const query = params;")

            signature.append("options?: WebSocketOptions")
            description = socket.config.description or socket.config.summary
            deprecated = self.api.language_text(socket.config.deprecated)
            lead = f"{description}\n\n" if description else ""
            body_lines = [
                *statements,
                f"return new {cls}(",
                "  (extraQuery, extraHeaders) =>",
                f"    this._client.buildWebSocketRequest({{ method: 'get', path: {path_expr}, query: {'{ ...query, ...extraQuery }' if params.props else 'extraQuery'}, headers: extraHeaders }}),",
                f"  {{ discriminator: {_quote(discriminator)}, headerAuth: {'true' if header_auth else 'false'} }},",
                "  options,",
                ").open();",
            ]
            lines = [
                *_jsdoc(
                    lead + "Opens a websocket connection, which sends client events and receives server events.",
                    [f"@deprecated {deprecated}"] if deprecated else [],
                ),
                f"{self.names.camel(socket.name)}({', '.join(signature)}): Promise<{cls}> {{",
                *("  " + line for line in body_lines),
                "}",
            ]
            methods.append(_indent(lines, "  "))
            connections += self.connection_classes(
                socket, cls=cls, client=client, server=server, discriminator=discriminator
            )

        return methods, decls, connections

    def connection_classes(
        self, socket: _Socket, *, cls: str, client: str, server: str, discriminator: str
    ) -> list[str]:
        """Return the classes of a websocket connection: the connection, then one for each namespace of the client events' names, with a method that sends each event."""

        spec = self.api.spec
        separator = socket.config.event_name_separator
        node = socket.client_event
        variants = _variants(spec, node) if _kind(spec, node) in ("union", "single") else [node]
        client_discriminator = str(_mapping(node.schema.get("discriminator")).get("propertyName") or "type")
        taken = {"send", "recv", "open", "close", "on", "url"}
        tree: dict[tuple[str, ...], list[tuple[str, str]]] = {(): []}

        # The namespaces directly inside each namespace, in the order they are met.
        nested: dict[tuple[str, ...], list[tuple[str, ...]]] = {(): []}

        # Without a separator, the events' names have no namespaces, so every event is sent with `send`.
        if not separator:
            variants = []

        for variant in variants:
            props, required = self.api.properties(variant)
            props_by_name = dict(props)
            values = (
                _enum_values(props_by_name[client_discriminator].schema)
                if client_discriminator in props_by_name
                else None
            )

            if not values:
                continue

            *namespace, event = str(values[0]).split(separator)
            namespace = [self.names.camel(part) for part in namespace]
            method = self.names.camel(event)

            # An event whose helper would take the name of a member of its class, such as `close` or any class's `constructor`, has no helper, and is sent with `send`.
            if (
                (not namespace and method in taken)
                or (namespace and namespace[0] in taken)
                or "constructor" in (*namespace, method)
            ):
                continue

            for depth in range(1, len(namespace) + 1):
                inner = tuple(namespace[:depth])

                if inner not in tree:
                    tree[inner] = []
                    nested[inner] = []
                    nested[inner[:-1]].append(inner)

            optional = all(name not in required for name, _ in props if name != client_discriminator)
            params_type = f"Omit<Extract<{client}, {{ {_key(client_discriminator)}: {_literal(values[0])} }}>, {_quote(client_discriminator)}>"
            description = variant.schema.get("description")
            target = "this.#connection" if namespace else "this"
            lines = [
                *_jsdoc(
                    f"Sends the `{values[0]}` event." + (f" {description}" if isinstance(description, str) else "")
                ),
                f"{method}(params: {params_type}{' = {}' if optional else ''}): void {{",
                f"  {target}.send({{ {_key(client_discriminator)}: {_literal(values[0])}, ...params }});",
                "}",
            ]
            tree[tuple(namespace)].append((method, _indent(lines, "  ")))

        classes: list[str] = []
        named: dict[str, tuple[str, ...]] = {}

        for namespace, helpers in sorted(tree.items(), key=lambda entry: (len(entry[0]), entry[0])):
            name = cls + "".join(self.names.pascal(part) for part in namespace)
            _refuse_helper_clashes(
                socket.name,
                namespace,
                [*(method for method, _ in helpers), *(child[-1] for child in nested[namespace])],
                cls=name,
                named=named,
            )
            members: list[str] = []
            connection = "this.#connection" if namespace else "this"

            if namespace:
                members.append(
                    f"  #connection: {cls};\n\n  constructor(connection: {cls}) {{\n    this.#connection = connection;\n  }}"
                )

            for child in nested[namespace]:
                child_cls = cls + "".join(self.names.pascal(part) for part in child)
                members.append(f"  get {child[-1]}(): {child_cls} {{\n    return new {child_cls}({connection});\n  }}")

            members += [lines for _, lines in helpers]
            heading = (
                f"export class {name} extends WebSocketConnection<{client}, {server}, {_quote(discriminator)}>"
                if not namespace
                else f"export class {name}"
            )
            doc = (
                f"A connection opened by `{self.names.camel(socket.name)}`, which sends client events and receives server events."
                if not namespace
                else "Helpers that send client events."
            )
            body = "\n\n".join(members)
            classes.append("\n".join([*_jsdoc(doc), f"{heading} {{\n{body}\n}}" if body else f"{heading} {{}}"]))

        return classes

    def top_level(self) -> None:
        """Produce `top-level.ts`, which declares the types of the client's own methods."""

        source = self.client_source
        models = sorted(
            ((self.places[pointer].name, pointer) for pointer, entry in self.api.models.items() if entry.path == ())
        )
        decls = self.model_decls([pointer for _, pointer in models], source)
        decls += self.alias_decls((), source)

        self.client_methods, responses, params_decls = self.methods((), source, on_client=True)
        self.client_methods += self.method_alias_fields(())
        decls += responses + params_decls
        self.exports[()] = [decl.name for decl in decls if ((), decl.name) not in self.unnamed_params]
        rendered = "\n\n".join(decl.render() for decl in decls)

        # The client's methods share this file's imports but go in `client.ts`, so only the files the declarations use are imported.
        used_aliases = set(re.findall(r"\b([A-Za-z_]\w*)\.", rendered))
        imports = [
            line
            for line in source.imports(subresources=[])
            if line.startswith("import * as") and line.split()[3] in used_aliases
        ]
        self.files[source.path] = (
            _HEADER + ("\n" + "\n".join(imports) + "\n" if imports else "") + "\n" + rendered + "\n"
        )
        self.test_file(())

    # endregion

    # region === Tests ===
    def test_file(self, path: tuple[str, ...]) -> None:
        """Produce the API tests of a resource's methods, or of the client's own methods for an empty path."""

        tests = []
        disabled = self.api.config.settings.disable_mock_tests
        uses_file = False

        # A method for which no value of a parameter or the body can be made has no test that type-checks, so it has none.
        for endpoint in self.api.endpoints_at.get(path, []):
            if self.api.unmade(endpoint) is not None:
                continue

            args = self.arguments(endpoint, _Source("tests/scratch.ts"), _Decl(name="Scratch", doc=None, props=[]))
            variant = self.tested_variant(endpoint)
            uses_file = uses_file or any(
                _has_file(self.api.example(endpoint, arg.where, arg.api, variant=variant)) for arg in args
            )
            node = endpoint.reply.node
            schema = node.schema if node is not None else {}

            # The mock server sends a text response only from a string, so it cannot answer one whose schema allows another value. The Python SDK's tests of a binary response do not reach the mock server.
            unsendable_text = (
                (endpoint.reply.content_type or "").startswith("text/")
                and node is not None
                and (
                    _kind(self.api.spec, node)
                    in ("integer", "number", "boolean", "object", "array", "map", "unknown_object", "allof")
                    or any(
                        not isinstance(value, str) for value in _array(schema.get("enum", [schema.get("const", "")]))
                    )
                )
            )
            unanswered = None

            if self.api.response_kind(endpoint) == "stream" and not self.api.mock_streams(endpoint):
                unanswered = (
                    "The mock server sends a streamed response only from a string, which its schema does not provide"
                )

            elif unsendable_text:
                unanswered = "The mock server cannot send text that is not a string"

            # The test with only the required arguments and the test with all of them send different requests, so each has its own reason to be skipped.
            prefixes = []

            for with_all in (False, True):
                passed = {(arg.where, arg.api) for arg in self.called(endpoint, args, everything=with_all)}
                reason = self.api.skip_reason(endpoint, passed=passed) or unanswered
                comment = ""

                if reason:
                    comment = f"  // skipped: {reason}\n"

                elif disabled:
                    comment = "  // Mock server tests are disabled\n"

                prefixes.append((comment, "test.skip" if comment else "test"))

            (comment, test), (all_comment, all_test) = prefixes

            name = self.names.camel(endpoint.name)

            # The test with only the required arguments passes only the required properties of each object, and the test with all of them passes every property.
            required_call = self.example_call(
                endpoint,
                args,
                file="await toFile(Buffer.from('Example data'), 'README.md')",
                on_client=not path,
                fill="required",
            )
            full_call = self.example_call(
                endpoint,
                args,
                file="await toFile(Buffer.from('Example data'), 'README.md')",
                on_client=not path,
                everything=True,
                fill="every",
            )

            # A title says `only required params` where the call with only the required arguments passes any besides the path parameters it passes by position.
            has_required = any(
                not (arg.positional and arg.where == "path") for arg in self.called(endpoint, args, everything=False)
            )
            title = f"{name}: only required params" if has_required else name

            if self.api.response_kind(endpoint) == "binary":
                tests.append(
                    f"{comment}  {test}({_quote(title)}, async () => {{\n    const response = await {required_call};\n    expect(response).toBeInstanceOf(Response);\n  }});"
                )

            else:
                tests.append(
                    f"{comment}  {test}({_quote(title)}, async () => {{\n"
                    f"    const responsePromise = {required_call};\n"
                    "    const rawResponse = await responsePromise.asResponse();\n"
                    "    expect(rawResponse).toBeInstanceOf(Response);\n"
                    "    const response = await responsePromise;\n"
                    "    expect(response).not.toBeInstanceOf(Response);\n"
                    "    const dataAndResponse = await responsePromise.withResponse();\n"
                    "    expect(dataAndResponse.data).toBe(response);\n"
                    "    expect(dataAndResponse.response).toBe(rawResponse);\n"
                    "  });"
                )

            # A method whose parameters may all be left out is passed request options with them, whose unknown path the mock server answers with a 404.
            unknown = "{ path: '/_unknown_path' }"
            checks: list[tuple[bool, str]] = []

            if not has_required and full_call != required_call:
                checks.append((True, f"{name}: request options and params are passed correctly"))

            # A method with required parameters is tested with all of them too, even where it has no others.
            if has_required:
                tests.append(
                    f"{all_comment}  {all_test}({_quote(f'{name}: required and optional params')}, async () => {{\n    const response = await {full_call};\n  }});"
                )

            for with_all, title in checks:
                call = self.example_call(
                    endpoint,
                    args,
                    file="await toFile(Buffer.from('Example data'), 'README.md')",
                    on_client=not path,
                    everything=with_all,
                    options=unknown,
                    fill="every" if with_all else "required",
                )
                tests.append(
                    f"{all_comment if with_all else comment}  {all_test if with_all else test}({_quote(title)}, async () => {{\n"
                    "    // The request options reach the request, as their unknown path makes it fail.\n"
                    f"    await expect({call}).rejects.toThrow({self.client}.NotFoundError);\n"
                    "  });"
                )

        # A test file without tests fails the test runner.
        if not tests:
            return

        values = self.test_values()
        imports = (
            f"import {self.client}, {{ toFile }} from '{self.package}';"
            if uses_file
            else f"import {self.client} from '{self.package}';"
        )

        options = "".join(f"  {line}\n" for line in _strings(values["client_lines"]))
        setup = f"const client = new {self.client}({{\n{options}  baseURL: process.env['TEST_API_BASE_URL'] ?? 'http://127.0.0.1:4010',\n}});"
        describe = (
            f"describe({_quote('resource ' + self.member(path[-1]) if path else 'top level methods')}, () => {{\n"
            + "\n\n".join(tests)
            + "\n});"
        )
        file = self.tests_path(path)
        self.files[file] = f"{_HEADER}\n{imports}\n\n{setup}\n\n{describe}\n"

    def test_values(self) -> dict[str, object]:
        """Return what the client's tests need: the options every client is made with, and the option read from the environment."""

        options = [(self.option_name(name), value) for name, value in self.api.test_options()]

        args = [f"{name}: {_literal(value)}" for name, value in options]
        passed = dict(options)
        env_option = None

        for name, option_config in self.api.config.client_settings.opts.items():
            camel = self.option_name(name)

            # The client made from the environment gets the other options every test client is made with, as it may require them.
            if option_config.read_env and option_config.type == "string" and camel in passed:
                value = passed[camel]
                env_option = {
                    "name": camel,
                    "env": _quote(option_config.read_env),
                    "value": _literal(value),
                    "other": _literal(f"another {value}"),
                    "rest": ", ".join(arg for (option, _), arg in zip(options, args, strict=True) if option != camel),
                }

                break

        # A credential sent in the query appears in the URL of every request, and of every built URL when no endpoint has its own security.
        queries = cast("list[tuple[str, str, str]]", self.authentication()["auth_query"])
        query_sent = "&".join(
            f"{parse.quote(param, safe='')}={parse.quote(str(passed[value.removeprefix('this.')]), safe='')}"
            for param, value, _ in queries
            if value.removeprefix("this.") in passed
        )

        return {
            "query_sent": query_sent,
            "query_default": "" if self.api.per_endpoint_security() else query_sent,
            "client_lines": [f"{arg}," for arg in args],
            "client_args": ", ".join(args),
            "client_args_after": "".join(f", {arg}" for arg in args),
            "client_args_before": "".join(f"{arg}, " for arg in args),
            "env_option": env_option,
        }

    # endregion

    # region === Client ===
    def import_names(
        self, resource: str, names: list[str], *, local: dict[str, str], taken: set[str], exported: dict[str, str]
    ) -> None:
        """Choose the name `client.ts` imports each name a resource exports under, which is the name itself unless the file already binds it, and refuse a name another resource exports too, since the client's namespace contains each name once."""

        for name in names:
            if name in exported:
                raise _SpecError(
                    "Model/GeneratedNameClash",
                    f"The resources {exported[name]} and {resource} both export a type named {name}; rename a resource, method, model, or webhook event in the config, or use the `naming` or `param` extension, so that they differ.",
                )

            exported[name] = resource
            chosen = name
            number = 1

            while chosen in taken:
                number += 1
                chosen = name + "API" + (str(number - 1) if number > 2 else "")

            taken.add(chosen)
            local[name] = chosen

    def client_file(self) -> None:
        """Produce `client.ts`, with the client's options, authentication, environments, and resources."""

        resources = []
        imports = []
        namespace = []

        # The client's own methods use the helpers and types their file of types does, which `client.ts` imports from its own place.
        own_imports: list[str] = []

        if self.client_methods:
            client_source = _Source("src/client.ts")
            client_source.helpers = self.client_source.helpers
            client_source.namespaces = self.client_source.namespaces
            own_imports = client_source.imports(subresources=[], skip=frozenset({"promise", "options", "headers"}))[1:]

        page_names = sorted(
            f"{self.names.pascal(name)}{suffix}" for name in self.api.pages for suffix in ("Params", "Response")
        )

        # A name of a resource that the client's own file also binds, such as `Uploads`, is imported under another.
        template = (Path(__file__).parent / "templates" / "typescript" / "client.ts.jinja").read_text()
        taken = (
            _bound_names(template + "\n" + "\n".join(own_imports))
            | {self.client, "Base" + self.client, *page_names}
            | _SDK_NAMES
            | _CLIENT_GLOBALS
        )
        local: dict[str, str] = {}
        exported: dict[str, str] = {}

        # The client's own methods name the types of `top-level.ts` as they are, so those are imported under their own names, before any resource's.
        for name in self.exports.get((), []):
            if name in taken:
                raise _SpecError(
                    "Model/GeneratedNameClash",
                    f"The client's own type {name} has the name of something `client.ts` binds; rename its method or model in the config.",
                )

            taken.add(name)
            local[name] = name
            exported[name] = "$client"

        # A resource is attached to the client's class, whose statics, such as the class itself and its errors, keep their names, so a resource named as one is attached with `Resource` after its name.
        statics = {
            name.replace("{{ cls }}", self.client).replace("{{ client }}", self.client)
            for name in re.findall(r"^  static ([^=]+?) = ", template, flags=re.MULTILINE)
        }
        members: set[str] = set()

        for name in self.api.config.resources:
            path = (name,)

            if name in ("$client", "$shared") or path not in self.present:
                continue

            cls = self.cls(path)
            doc = self.api.resource_doc(path)
            types = self.exports[path]
            self.import_names(name, [cls, *types], local=local, taken=taken, exported=exported)
            member = cls

            while member in statics or member in members:
                member += "Resource"

            members.add(member)

            if member != cls:
                self.api.diagnose(
                    "Name/Collision",
                    "warning",
                    f"The resource {name} has the name {cls}, which the client's class has a static of, so it is attached to the client as {member}; rename it in the config to choose another name.",
                    location=f"resources.{name}",
                )

            resources.append(
                {
                    "cls": cls,
                    "member": member,
                    "local": local[cls],
                    "field": self.member(name),
                    "module": _file_path((name,)),
                    "doc": _indent(_jsdoc(doc), "  ") if doc else None,
                }
            )
            module = _relative("src/client.ts", self.class_file(path))
            imports.append(
                (
                    (self.foldered(path), name),
                    f"import {{ {', '.join(sorted(_imported(type_name, local[type_name]) for type_name in [cls, *types]))} }} from '{module}';",
                )
            )
            namespace.append(
                f"export {{ {', '.join([f'{local[cls]} as {member}', *(f'type {local[type_name]} as {type_name}' for type_name in types)])} }};"
            )

        # The types the client's own methods may name, by the line that imports them.
        method_types: list[tuple[str, list[str]]] = []

        for types_path, module in ((("$shared",), "./resources/shared"), ((), "./resources/top-level")):
            if self.exports.get(types_path):
                types = self.exports[types_path]

                if types_path:
                    self.import_names(types_path[0], types, local=local, taken=taken, exported=exported)

                line = f"import {{ {', '.join(sorted(_imported(type_name, local[type_name]) for type_name in types))} }} from '{module}';"
                imports.append(((True, module), line))
                method_types.append((line, [local[type_name] for type_name in types]))
                namespace.append(
                    f"export {{ {', '.join(f'type {local[type_name]} as {type_name}' for type_name in types)} }};"
                )

        imports += [((False, line), line) for line in own_imports]

        if self.api.pages:
            line = f"import {{ {', '.join(page_names)} }} from './core/pagination';"
            imports.append(((False, "pagination"), line))
            method_types.append((line, [name.removeprefix("type ") for name in page_names]))
            namespace.append(
                f"export {{ {', '.join(f'type {self.names.pascal(name)}Params as {self.names.pascal(name)}Params, type {self.names.pascal(name)}Response as {self.names.pascal(name)}Response' for name in sorted(self.api.pages))} }};"
            )

        settings = self.client_settings()
        values = {
            "client": self.client,
            "env": self.env,
            "header": self.client,
            "retry_prefix": self.package.lstrip("@").replace("/", "-"),
            "methods": self.client_methods,
            "header_text": "header_text" in self.client_source.helpers,
            "pages": bool(self.api.pages),
            "sockets": bool(self.api.sockets),
            "extra_methods": self.api.extra_methods,
            **settings,
        }

        # With tree-shaking, the client's machinery is a base class that no resource is imported by, which `client.ts` extends with every resource. The base class has the client's own methods, so it imports the types they name.
        if self.target.options.get("enable_treeshaking"):
            own_lines = set(own_imports)
            resource_imports = [line for _, line in sorted(imports) if line not in own_lines]
            methods_source = "\n".join(self.client_methods)

            needed = [
                line
                for line, names in method_types
                if any(re.search(rf"(?<![\w$.]){re.escape(name)}(?![\w$])", methods_source) for name in names)
            ]
            self.files["src/base-client.ts"] = _TEMPLATES.get_template("client.ts.jinja").render(
                cls="Base" + self.client, imports=[*own_imports, *needed], resources=[], namespace=[], **values
            )
            self.files["src/client.ts"] = _TEMPLATES.get_template("client-resources.ts.jinja").render(
                imports=resource_imports, resources=resources, namespace=namespace, header=_HEADER, client=self.client
            )
            example_resource = (
                resources[0] if resources else {"cls": "Resource", "field": "resource", "module": "resource"}
            )
            self.files["src/tree-shakable.ts"] = _TEMPLATES.get_template("tree-shakable.ts.jinja").render(
                header=_HEADER,
                client=self.client,
                package=self.package,
                example_cls=example_resource["cls"],
                example_field=example_resource["field"],
                example_module=example_resource["module"],
            )

        else:
            self.files["src/client.ts"] = _TEMPLATES.get_template("client.ts.jinja").render(
                cls=self.client,
                imports=[line for _, line in sorted(imports)],
                resources=resources,
                namespace=namespace,
                **values,
            )

        if settings["digest"]:
            self.files["src/internal/digest.ts"] = _TEMPLATES.get_template("digest.ts.jinja").render(header=_HEADER)

        if any(webhook.key_option for webhook in self.api.webhooks):
            self.files["src/internal/webhooks.ts"] = _TEMPLATES.get_template("webhooks.ts.jinja").render(
                header=_HEADER, client=self.client
            )

        if self.api.sockets:
            self.files["src/core/websocket.ts"] = _TEMPLATES.get_template("websocket.ts.jinja").render(
                header=_HEADER, client=self.client
            )

        # An SDK that replaces an earlier one says how to move to it.
        migration = _mapping(self.target.options.get("node_migration"))

        if migration and not {"previous_version", "migrated_version"} <= migration.keys():
            raise ValueError(
                "`targets.typescript.options.node_migration` needs both `previous_version` and `migrated_version`."
            )

        if migration:
            self.files["MIGRATION.md"] = _TEMPLATES.get_template("MIGRATION.md.jinja").render(
                package=self.package,
                client=self.client,
                previous=str(migration["previous_version"]),
                migrated=str(migration["migrated_version"]),
                example_module=resources[0]["module"] if resources else "index",
            )

    # endregion

    # region === Client settings and credentials ===
    def client_settings(self) -> dict[str, object]:
        """Return what the client template needs about options, authentication, environments, and defaults."""

        config = self.api.config
        settings = config.client_settings
        options = []

        for name, opt in settings.opts.items():
            camel = self.option_name(name)
            ts_type = {"string": "string", "boolean": "boolean", "number": "number", "integer": "number"}[opt.type]
            env = _quote(opt.read_env) if opt.read_env else None
            env_value = f"readEnv({env})" if env else None

            if env and ts_type == "boolean":
                env_value = f"(readEnv({env}) === undefined ? undefined : readEnv({env}) === 'true')"

            elif env and ts_type == "number":
                env_value = f"(readEnv({env}) === undefined ? undefined : Number(readEnv({env})))"

            fallback = None

            if opt.default is not None:
                fallback = _literal(opt.default)

            elif opt.nullable:
                fallback = "null"

            value = " ?? ".join(part for part in (env_value, fallback) if part)
            required = not opt.nullable and opt.default is None

            if opt.type == "string":
                example = _literal(f"My {self.names.capital(name)}")

            elif opt.example is not None:
                example = _literal(opt.example)

            else:
                example = _literal({"boolean": True, "number": 1, "integer": 1}[opt.type])

            if opt.read_env:
                missing = f"The {opt.read_env} environment variable is missing or empty; either provide it, or instantiate the {self.client} client with an {camel} option, like new {self.client}({{ {camel}: {example} }})."

            else:
                missing = f"Missing required client option {camel}; you need to instantiate the {self.client} client with an {camel} option, like new {self.client}({{ {camel}: {example} }})."

            # The default appears in a doc comment, which a `*/` would end.
            default_text = (
                f"process.env[{_quote(opt.read_env)}] ?? {fallback or 'undefined'}"
                if opt.read_env
                else (fallback or "undefined")
            ).replace("*/", "*\\/")
            options.append(
                {
                    "name": camel,
                    "type": ts_type,
                    "nullable": opt.nullable,
                    "doc": _indent(_jsdoc(opt.description, wrap=False), "  "),
                    "destructure": f"{camel} = {value}" if value else camel,
                    "required": required,
                    "missing": missing,
                    "param_default": default_text,
                    "param_doc": None,
                }
            )

        environments = dict(config.environments)
        retries = settings.default_retries or _Retries()
        timeout = _default_timeout(self.api)
        extra_headers = [(name, _quote(str(value))) for name, value in settings.default_headers.items()]

        # A header option that is not a string is sent as its text, such as `false` for a Boolean.
        extra_headers += [
            (
                opt.send_in_header,
                f"this.{self.option_name(name)} ?? undefined"
                if opt.type == "string"
                else f"this.{self.option_name(name)} != null ? String(this.{self.option_name(name)}) : undefined",
            )
            for name, opt in settings.opts.items()
            if opt.send_in_header and not opt.auth
        ]

        # A variable that an option fills stays a placeholder in each environment's URL, which the option's value replaces when the client picks it.
        fills = self.api.server_options()
        base_url = next(iter(environments.values()), "http://localhost")

        return {
            "options": options,
            "environments": {
                name: self.api.server_url(url, lambda option: "{" + option + "}") for name, url in environments.items()
            },
            "server_fill": "".join(
                f".replace({_quote('{' + option + '}')}, {self.option_name(option)})" for option in fills.values()
            ),
            "server_fill_this": "".join(
                f".replace({_quote('{' + option + '}')}, this.{self.option_name(option)})" for option in fills.values()
            ),
            "base_url": self.api.server_url(base_url, lambda option: "${" + self.option_name(option) + "}"),
            "base_url_this": self.api.server_url(base_url, lambda option: "${this." + self.option_name(option) + "}"),
            "default_url": self.api.default_url(base_url),
            "omit_headers": self.api.config.client_settings.omit_pristine_sdk_headers,
            "timeout_ms": _number(timeout * 1000),
            "timeout_words": _timeout_words(timeout),
            "max_retries": retries.max_retries,
            "initial_retry_delay": _number(float(retries.initial_delay_seconds)),
            "max_retry_delay": repr(float(retries.max_delay_seconds)),
            "idempotency_header": (settings.idempotency or {}).get("header"),
            **self.authentication(),
            "extra_headers": extra_headers,
            "browser": self.browser(),
        }

    def browser(self) -> dict[str, object]:
        """Return whether the client runs in a browser, the error it throws where it does not, and the headers it adds there."""

        browser = _mapping(self.target.options.get("browser"))
        state = str(browser.get("state") or "allow")

        if state not in ("allow", "disallow", "dangerous_allow"):
            raise ValueError(f"The browser state {state} is not allow, disallow, or dangerous_allow.")

        headers = _mapping(browser.get("headers"))
        default_message = (
            "It looks like you're running in a browser-like environment.\n\nThis is disabled by default, as it risks exposing your secret API credentials to attackers.\nIf you understand the risks and have appropriate mitigations in place,\nyou can set the `dangerouslyAllowBrowser` option to `true`, e.g.,\n\n"
            f"new {self.client}({{ dangerouslyAllowBrowser: true }});"
            if state == "dangerous_allow"
            else f"The {self.client} client cannot be used in a browser."
        )

        return {
            "state": state,
            "message": str(browser.get("message") or default_message),
            "headers": [(name, _quote(_header_value(value))) for name, value in headers.items()],
            "check": state != "allow" or bool(headers),
        }

    def auth_roles(self) -> dict[str, dict[str, tuple[str, bool]]]:
        """Return the client options that provide credentials, by security scheme and role."""

        roles: dict[str, dict[str, tuple[str, bool]]] = {}

        for name, opt in self.api.config.client_settings.opts.items():
            if opt.auth:
                roles.setdefault(str(opt.auth["security_scheme"]), {})[opt.auth.get("role", "value")] = (
                    self.option_name(name),
                    opt.nullable,
                )

        return roles

    def authentication(self) -> dict[str, object]:
        """Return what the client template needs to send credentials: the body of `authHeaders`, whether any credential goes in a header, the query parameters that send credentials, and the flows: the OAuth client credentials grants and digest challenges, in the order a request tries them. Where each method names its schemes, every credential is sent only for a scheme the request allows."""

        schemes = self.api.security_schemes()
        per_endpoint = self.api.per_endpoint_security()
        parts: list[str] = []
        query: list[tuple[str, str, str]] = []
        flows: list[dict[str, str]] = []
        basic = False

        for scheme_name, roles in self.auth_roles().items():
            # The config's own check makes sure every scheme is defined and its options have the roles its kind takes.
            scheme = schemes[scheme_name]
            options = {**scheme, **_mapping(_ext(scheme, "auth"))}
            scheme_type, http_scheme = _scheme_kind(scheme)
            allows = (
                f"(opts.__security == null || opts.__security.includes({_quote(scheme_name)})) && "
                if per_endpoint
                else ""
            )

            if scheme_type == "apikey" and scheme.get("in") == "query":
                query.append((str(scheme.get("name")), f"this.{roles['value'][0]}", scheme_name))

                continue

            token_url = self.api.token_url(scheme_name)

            # An OAuth scheme that fetches no access token, such as one whose token a person gets by signing in, takes its access token as a bearer token. The schemes whose credentials take more than one request, an OAuth client credentials grant or a digest challenge, are flows, and a request goes through the first flow it allows whose options are set, as in the Python SDK. Their place among the other credentials is the first flow's.
            if token_url is not None or (scheme_type == "http" and http_scheme == "digest"):
                first, second = ("client_id", "client_secret") if token_url is not None else ("username", "password")
                flows.append(
                    {
                        "kind": "oauth" if token_url is not None else "digest",
                        "scheme": scheme_name,
                        "first": roles[first][0],
                        "second": roles[second][0],
                        "token_url": token_url or "",
                        "allows": allows.removesuffix(" && "),
                    }
                )

                if len(flows) == 1:
                    parts.append("await this.#flowHeaders(opts)")

                continue

            # A basic credential without a password, as when there is no password option or it is not set, is the username alone, with an empty password. It is encoded as UTF-8 before base64, as the Python SDK encodes it.
            if scheme_type == "http" and http_scheme == "basic":
                username = roles["username"][0]
                password = f"${{this.{roles['password'][0]} ?? ''}}" if "password" in roles else ""
                keyword = str(options.get("scheme_keyword") or "Basic").replace("`", "\\`")
                pair = f"${{this.{username}}}:{password}"
                encoded = pair if options.get("disable_base64") else f"${{toBase64(`{pair}`)}}"
                basic = basic or not options.get("disable_base64")
                parts.append(
                    f"{allows}this.{username} != null ? {{ Authorization: `{keyword} {encoded}` }} : undefined"
                )

                continue

            value, nullable = roles["value"]
            header = str(scheme.get("name")) if scheme_type == "apikey" else "Authorization"
            template = (
                f"${{this.{value}}}"
                if scheme_type == "apikey"
                else f"{str(options.get('scheme_keyword') or 'Bearer').replace('`', '\\`')} ${{this.{value}}}"
            )

            # An API key in a cookie is sent in the `Cookie` header, as the client sends no other cookie.
            if scheme_type == "apikey" and scheme.get("in") == "cookie":
                cookie = re.sub(r"([\\`$])", r"\\\1", str(scheme.get("name")))
                header, template = "Cookie", f"{cookie}=${{encodeQueryText(this.{value})}}"

            entry = f"{{ {_key(header)}: `{template}` }}"
            parts.append(f"{allows}this.{value} != null ? {entry} : undefined" if nullable or allows else entry)

        return {
            "auth": f"    return buildHeaders([{', '.join(parts)}]);" if parts else "    return undefined;",
            "header_auth": bool(parts),
            "auth_query": query,
            "flows": flows,
            "oauth": any(flow["kind"] == "oauth" for flow in flows),
            "digest": any(flow["kind"] == "digest" for flow in flows),
            "basic": basic,
            "security_options": per_endpoint,
        }

    # endregion

    # region === API reference ===
    def reference_md(self, paths: list[tuple[str, ...]], *, heading: int) -> str:
        """Return the API reference of resources, each under a heading of the provided level, with their nested resources beneath."""

        sections = []

        for path in paths:
            resource = self.api.resources[path]

            # A resource with resources beneath it links to its class's file, and any other to the file of its name.
            has_nested = any((*path, sub) in self.present for sub in resource.subresources)
            href = f"./{self.class_file(path)}" if has_nested else f"./src/resources/{_file_path(path)}.ts"
            lines = [f"{'#' * heading} {self.names.pascal(path[-1])}"]
            types = self.exports.get(path, [])

            # The parameters types of the resource's methods and websockets are left out of its types.
            params_names = {self.params_name(endpoint) for endpoint in self.api.endpoints_at.get(path, [])}
            params_names |= {
                name
                for endpoint in self.api.endpoints_at.get(path, [])
                if (streaming := self.api.streaming(endpoint)) is not None
                for name in self.stream_params_names(streaming, self.params_name(endpoint))
            }
            params_names |= {
                self.names.pascal(self.names.singular(path[-1])) + self.names.pascal(socket.name) + "Params"
                for socket in self.api.sockets_at.get(path, [])
            }
            shown = [name for name in types if name not in params_names]

            if shown:
                lines += ["", "Types:", ""] + [f'- <code><a href="{href}">{name}</a></code>' for name in shown]

            methods = []

            for endpoint in self.api.endpoints_at.get(path, []):
                args = self.arguments(endpoint, _Source("api.md"), _Decl(name="Scratch", doc=None, props=[]))
                item = self.response_type(endpoint, _Source(self.class_file(path))).rsplit(".", 1)[-1]
                response = (
                    f"{self.api.page_class(endpoint)}<{item}>"
                    if endpoint.page
                    else f"{item} | null"
                    if endpoint.reply.bodiless and self.api.response_kind(endpoint) != "stream"
                    else item
                )
                methods.append(
                    f'- <code title="{endpoint.verb} {endpoint.route}">client.{self.access(path)}.<a href="{href}">{self.names.camel(endpoint.name)}</a>({_api_call(args)}) -> {response}</code>'
                )

            for webhook in self.api.webhooks_at.get(path, []):
                call = "body, headers" if webhook.key_option else "body"
                methods.append(
                    f'- <code>client.{self.access(path)}.<a href="{href}">{self.names.camel(webhook.name)}</a>({call}) -> {self.names.pascal(webhook.name)}WebhookEvent</code>'
                )

            for socket in self.api.sockets_at.get(path, []):
                methods.append(
                    f'- <code title="websocket {socket.route}">client.{self.access(path)}.<a href="{href}">{self.names.camel(socket.name)}</a>({"{ ...params }" if "{" in socket.route or socket.query is not None else ""}) -> {self.names.pascal(self.api.socket_names(socket)[1])}Connection</code>'
                )

            if methods:
                lines += ["", "Methods:", ""] + methods

            for sub, sub_resource in resource.subresources.items():
                sub_path = (*path, sub)

                if sub_path not in self.present:
                    continue

                if sub_resource.standalone_api:
                    lines += [
                        "",
                        f"{'#' * (heading + 1)} [{self.names.pascal(sub_path[-1])}](src/resources/{_file_path(sub_path)}/api.md)",
                    ]

                else:
                    lines += ["", self.reference_md([sub_path], heading=heading + 1).rstrip("\n")]

            sections.append("\n".join(lines))

        return "\n\n".join(sections) + "\n"

    def api_file(self) -> None:
        """Produce `api.md`, the API reference of every resource."""

        paths = [
            (name,)
            for name in self.api.config.resources
            if name not in ("$client", "$shared") and (name,) in self.present
        ]
        parts = []

        if ("$shared",) in self.exports:
            parts.append(
                "# Shared\n\nTypes:\n\n"
                + "\n".join(
                    f'- <code><a href="./src/resources/shared.ts">{name}</a></code>'
                    for name in self.exports[("$shared",)]
                )
                + "\n"
            )

        if () in self.exports:
            methods = []

            for endpoint in self.endpoints:
                if not endpoint.path:
                    args = self.arguments(endpoint, _Source("api.md"), _Decl(name="Scratch", doc=None, props=[]))
                    methods.append(
                        f'- <code title="{endpoint.verb} {endpoint.route}">client.<a href="./src/client.ts">{self.names.camel(endpoint.name)}</a>({_api_call(args)}) -> {self.response_type(endpoint, _Source("src/resources/top-level.ts"))}</code>'
                    )

            parts.append(f"# {self.client}\n\nMethods:\n\n" + "\n".join(methods) + "\n")

        # A resource with an API reference of its own is a link to it.
        for path in paths:
            if self.api.resources[path].standalone_api:
                parts.append(f"# [{self.names.pascal(path[-1])}](src/resources/{_file_path(path)}/api.md)\n")

            else:
                parts.append(self.reference_md([path], heading=1))

        self.files["api.md"] = "\n".join(parts)

    # endregion

    # region === README and code samples ===
    def readme_example(self, key: str) -> dict[str, object] | None:
        """Return what the README needs to show an example request, or `None` if the config has none and no method fits."""

        if (example := self.api.example_request(key)) is None:
            return None

        return self.example_of(*example, key=key)

    def example_of(self, endpoint: _Endpoint, raw: dict[str, object], *, key: str = "default") -> dict[str, object]:
        """Return what an example needs to call a method, with the parameters `raw` names or example values of the required ones."""

        args = self.arguments(endpoint, _Source("README.md"), _Decl(name="Scratch", doc=None, props=[]))

        # A name the config provides is the API's, and stands for the first argument of that name, as a path parameter `id` comes before a property `id` of the body; the value of a positional argument is passed by position.
        by_api: dict[str, _Arg] = {}

        for arg in args:
            by_api.setdefault(arg.api, arg)

        configured = _mapping(raw.get("params"))
        params: dict[str, object] = {}

        for name, value in configured.items():
            arg = by_api.get(name)

            if arg is None or not arg.positional:
                params[arg.name if arg is not None else name] = value

        # A required argument the config leaves out is passed its example value, so that the call is one the method takes, as are the optional ones the body's `minProperties` needs.
        variant = self.tested_variant(endpoint)
        filled = self.api.filled(
            endpoint, [arg.api for arg in args if arg.where == "body" and not arg.required], variant=variant
        )

        for arg in args:
            if (
                (arg.required or arg.where == "body" and arg.api in filled)
                and not arg.positional
                and arg.name not in params
            ):
                params[arg.name] = self.api.example(endpoint, arg.where, arg.api, variant=variant)

        streaming = self.api.streaming(endpoint) if key == "streaming" else None

        # The streaming example of a method that streams only when asked asks for the stream.
        if streaming is not None and streaming.discriminator:
            flag = next(
                (arg.name for arg in args if arg.api == streaming.discriminator and not arg.positional),
                streaming.discriminator,
            )
            params.setdefault(flag, True)

        positional = [
            _literal(
                configured[arg.api]
                if arg.api in configured and by_api[arg.api] is arg
                else self.api.example(endpoint, arg.where, arg.api, variant=variant),
                file="fs.createReadStream('path/to/file')",
            )
            for arg in args
            if arg.positional
        ]

        # The example uploads a file through the first argument that is one, or else the first that is a list of them.
        file_arg = next((arg for arg in args if arg.type == "Uploadable"), None) or next(
            (arg for arg in args if arg.type == "Array<Uploadable>"), None
        )
        file_api = _text(raw.get("file_param"))
        file_param = None

        if file_api:
            file_param = by_api[file_api].name if file_api in by_api else file_api

        elif file_arg is not None:
            file_param = file_arg.name

        file_list = file_arg is not None and file_arg.name == file_param and file_arg.type != "Uploadable"

        node = self.api.response_node(endpoint)

        props: list[tuple[str, _Node]] = []

        # A write-only property is never in a response, so its type does not have one.
        if node is not None and _kind(self.api.spec, node) in ("object", "allof"):
            props = [(name, prop) for name, prop in self.api.properties(node)[0] if not prop.schema.get("writeOnly")]

        shown = self.api.shown_property(endpoint, raw, [name for name, _ in props])

        item = self.response_type(endpoint, _Source(self.class_file(endpoint.path)))
        type_name = item.rsplit(".", 1)[-1]
        variable = str(raw.get("assign_to") or self.response_variable(endpoint, item))
        access = f"client.{self.access(endpoint.path)}" if endpoint.path else "client"
        by_name = [arg for arg in args if not arg.positional]
        has_params = bool(by_name)

        # A body the method takes whole, as its only argument besides the positional ones, is passed as it is, not inside an object of parameters.
        whole = len(by_name) == 1 and by_name[0].where == "whole" and set(params) == {by_name[0].name}
        value = _literal(params[by_name[0].name] if whole else params, file="fs.createReadStream('path/to/file')")
        exported = (endpoint.path, self.params_name(endpoint)) not in self.unnamed_params
        qualified = ".".join(
            [self.client, *(self.cls(endpoint.path[:depth]) for depth in range(1, len(endpoint.path)))]
        )

        return {
            "endpoint": endpoint,
            "call": f"{access}.{self.names.camel(endpoint.name)}",
            "args": ", ".join([*positional, value] if params else positional),
            "positional": positional,
            "params": params,
            "has_params": has_params,
            "whole": whole,
            "value": value,
            "variable": variable,
            "shown": f"{variable}.{shown}" if shown and _key(str(shown)) == shown else variable,
            "params_type": f"{qualified}.{self.params_name(endpoint)}" if has_params and params and exported else None,
            "response_type": f"{qualified}.{type_name}"
            if item not in ("void", "string", "unknown", "Response") and "." not in item
            else None,
            "kind": self.api.response_kind(endpoint),
            "page": bool(endpoint.page),
            "file_param": file_param,
            "file_list": file_list,
            "file_path": raw.get("file_path") or "/path/to/file",
        }

    def construction(self) -> str:
        """Return the statement that makes the client in an example, with each credential the environment provides."""

        secrets = [
            (self.option_name(name), opt.read_env)
            for name, opt in self.api.config.client_settings.opts.items()
            if opt.auth and opt.read_env
        ]

        if not secrets:
            return f"const client = new {self.client}();"

        lines = "".join(
            f"  {name}: process.env[{_quote(str(env))}], // This is the default and can be omitted\n"
            for name, env in secrets
        )

        return f"const client = new {self.client}({{\n{lines}}});"

    def code_samples(self) -> dict[tuple[str, str], str]:
        """Return a program that calls each method, formatted, by the method's HTTP verb and route."""

        head = f"import {self.client} from '{self.package}';\n\n{self.construction()}\n\n"
        programs: dict[str, str] = {}

        for index, endpoint in enumerate(self.endpoints):
            example = self.example_of(endpoint, {})
            call = f"{example['call']}({example['args']})"
            response_kind = self.api.response_kind(endpoint)

            if endpoint.page:
                body = f"for await (const item of {call}) {{\n  console.log(item);\n}}"

            elif response_kind == "none":
                body = f"await {call};"

            elif response_kind == "stream":
                body = (
                    f"const stream = await {call};\n\nfor await (const event of stream) {{\n  console.log(event);\n}}"
                )

            elif response_kind == "binary":
                body = (
                    f"const response = await {call};\n\nconst content = await response.blob();\nconsole.log(content);"
                )

            else:
                body = f"const {example['variable']} = await {call};\n\nconsole.log({example['shown']});"

            programs[f"sample{index}.ts"] = self.api.with_example_name(_importing_fs(head + body)) + "\n"

        config = (Path(__file__).parent / "templates" / "typescript" / "files" / ".prettierrc.json.jinja").read_text()
        formatted = _prettier(programs, version=_prettier_version(), config=config, ignore="", width=100)

        return {
            (endpoint.verb, endpoint.route): formatted[f"sample{index}.ts"].rstrip("\n")
            for index, endpoint in enumerate(self.endpoints)
        }

    def snippet(self, code: str, width: int) -> str:
        """Register code to be formatted by prettier at a width, and return the placeholder that stands for it."""

        name = f"readme{len(self.snippets)}"
        self.snippets[name] = (self.api.with_example_name(code), width)

        return f"\x00{name}\x00"

    def readme(self) -> None:
        """Produce the README, whose examples come from the config."""

        config = self.api.config
        docs = config.organization.docs
        default_example = self.readme_example("default")
        headline = self.readme_example("headline") or default_example

        construct = self.construction()
        timeout = _default_timeout(self.api)
        retries = (config.client_settings.default_retries or _Retries()).max_retries
        values: dict[str, object] = {
            "usage": "",
            "types": "",
            "errors": "",
            "retries": "",
            "timeouts": "",
            "http_agent": "",
            "raw": "",
            "undocumented": "",
            "uploads": None,
            "pagination": None,
            "single_page": None,
            "streaming": None,
            "treeshaking": None,
            "treeshaking_cls": None,
        }
        streaming_example = self.readme_example("streaming")

        if streaming_example is not None:
            values["streaming"] = self.snippet(
                _importing_fs(
                    f"import {self.client} from '{self.package}';\n\nconst client = new {self.client}();\n\n"
                    f"const stream = await {streaming_example['call']}({streaming_example['args']});\nfor await (const event of stream) {{\n  console.log(event);\n}}"
                ),
                100,
            )

        if headline is not None and default_example is not None:
            show_line = (
                f"\n\nconsole.log({headline['shown']});" if headline["kind"] == "json" and not headline["page"] else ""
            )
            values["usage"] = self.snippet(
                _importing_fs(
                    f"import {self.client} from '{self.package}';\n\n{construct}\n\nconst {headline['variable']} = await {headline['call']}({headline['args']});{show_line}"
                ),
                100,
            )

            if headline["params_type"]:
                response = f": {headline['response_type']}" if headline["response_type"] else ""
                positional = "".join(f"{value}, " for value in _strings(headline["positional"]))
                values["types"] = self.snippet(
                    _importing_fs(
                        f"import {self.client} from '{self.package}';\n\n{construct}\n\nconst params: {headline['params_type']} = {headline['value']};\nconst {headline['variable']}{response} = await {headline['call']}({positional}params);"
                    ),
                    100,
                )

            # Each of these sections shows its own configured example, or else the default one, and the errors example may show the body of an error.
            errors_example = self.readme_example("errors") or default_example
            errors_request = self.api.example_request("errors")
            error_body = _mapping(errors_request[1].get("example_properties")) if errors_request is not None else {}
            body_line = f"    console.log(err.error); // {_compact(error_body)}\n" if error_body else ""
            retries_example = self.readme_example("retries") or default_example
            timeouts_example = self.readme_example("timeouts") or default_example
            raw_example = self.readme_example("raw_response") or default_example

            values["errors"] = self.snippet(
                f"const {errors_example['variable']} = await {errors_example['call']}({errors_example['args']}).catch(async (err) => {{\n  if (err instanceof {self.client}.APIError) {{\n    console.log(err.status); // 400\n    console.log(err.name); // BadRequestError\n    console.log(err.headers); // {{server: 'nginx', ...}}\n{body_line}  }} else {{\n    throw err;\n  }}\n}});",
                100,
            )
            values["retries"] = (
                f"await {retries_example['call']}({_inline_args(retries_example)}{{\n  maxRetries: 5,\n}});"
            )
            values["timeouts"] = (
                f"await {timeouts_example['call']}({_inline_args(timeouts_example)}{{\n  timeout: 5 * 1000,\n}});"
            )

            # A configured `http_agent` example shows a request with its own `fetch` options.
            agent_example = self.readme_example("http_agent")
            values["http_agent"] = (
                f"await {agent_example['call']}({_inline_args(agent_example)}{{\n  fetchOptions: {{\n    // `RequestInit` options\n  }},\n}});"
                if agent_example is not None
                else ""
            )

            # The example binds `response` and `raw` itself, so a response that would be kept under either name is kept as `data`.
            variable = str(raw_example["variable"])
            data_name = "data" if variable in ("response", "raw") else variable
            shown = data_name + str(raw_example["shown"]).removeprefix(variable)
            raw_call = f"{raw_example['call']}({raw_example['args']})"
            raw_code = f"const client = new {self.client}();\n\nconst response = await {raw_call}.asResponse();\nconsole.log(response.headers.get('X-My-Header'));\nconsole.log(response.statusText); // access the underlying Response object\n\nconst {{ data: {data_name}, response: raw }} = await {raw_call}.withResponse();\nconsole.log(raw.headers.get('X-My-Header'));\nconsole.log({shown});"
            values["raw"] = self.snippet(raw_code, 100)

            # A method that takes arguments by position is passed them before its parameters. One that takes no object of parameters, as it has none or takes its body whole, is sent the parameter in the query.
            leading = "".join(f"{value}, " for value in _strings(default_example["positional"]))
            endpoint = cast(_Endpoint, default_example["endpoint"])
            takes_object = (
                endpoint.body is None or self.api.body_object(endpoint.body) is not None or self.body_variants(endpoint)
            )

            if default_example["has_params"] and takes_object:
                values["undocumented"] = (
                    f"{default_example['call']}({leading}{{\n  // ...\n  // @ts-expect-error baz is not yet public\n  baz: 'undocumented option',\n}});"
                )

            else:
                values["undocumented"] = (
                    f"{default_example['call']}({_inline_args(default_example)}{{\n  query: {{ baz: 'undocumented option' }},\n}});"
                )

        uploads = self.readme_example("file_uploads")

        # The section shows a file passed as an argument of its own, so a method whose files are all inside other arguments has none.
        if uploads is not None and uploads["file_param"]:
            file_param = str(uploads["file_param"])
            other_params = {name: value for name, value in _mapping(uploads["params"]).items() if name != file_param}
            file_template = "[{}]" if uploads["file_list"] else "{}"

            # A method that takes arguments by position is passed them before its parameters.
            leading = "".join(f"{value}, " for value in _strings(uploads["positional"]))

            def upload(value: str) -> str:  # noqa: ISA502 - it produces the upload call of this README's own example
                return f"await {uploads['call']}({leading}{_literal({file_param: '\x01', **other_params}).replace(_quote(chr(1)), file_template.format(value))});"

            values["uploads"] = (
                f"import fs from 'fs';\nimport {self.client}, {{ toFile }} from '{self.package}';\n\nconst client = new {self.client}();\n\n"
                f"// If you have access to Node `fs` we recommend using `fs.createReadStream()`:\n{upload(f'fs.createReadStream({_quote(str(uploads["file_path"]))})')}\n\n"
                f"// Or if you have the web `File` API you can pass a `File` instance:\n{upload(f'new File([{_quote("my bytes")}], {_quote("file")})')}\n\n"
                f"// You can also pass a `fetch` `Response`:\n{upload(f'await fetch({_quote("https://somesite/file")})')}\n\n"
                f"// Finally, if none of the above are convenient, you can use our `toFile` helper:\n{upload(f'await toFile(Buffer.from({_quote("my bytes")}), {_quote("file")})')}\n{upload(f'await toFile(new Uint8Array([0, 1, 2]), {_quote("file")})')}"
            )

        # With tree-shaking, the section makes a client with the first resource alone.
        first_resource = next(
            (name for name in config.resources if name not in ("$client", "$shared") and (name,) in self.present), None
        )

        if self.target.options.get("enable_treeshaking") and first_resource is not None:
            first_cls = self.cls((first_resource,))
            values["treeshaking"] = (
                f"import {{ createClient }} from '{self.package}/tree-shakable';\nimport {{ {first_cls} }} from '{self.package}/resources/{first_resource}';\n\n"
                f"const client = createClient().withResources({{\n  {self.member(first_resource)}: {first_cls},\n}});"
            )
            values["treeshaking_cls"] = first_cls

        pagination = self.readme_example("pagination")

        if pagination is not None:
            endpoint = pagination["endpoint"]

            if not isinstance(endpoint, _Endpoint):
                raise TypeError("The pagination example names no method.")

            items = ".".join(_page_items(endpoint.page or {}))
            singular = _example_variable(
                self.names.camel(self.names.singular(endpoint.path[-1]) if endpoint.path else "item"),
                client=self.api.config.client_settings.default_client_example_name,
            )
            plural = self.names.pascal(endpoint.path[-1] if endpoint.path else "items")
            values["pagination"] = (
                f"async function fetchAll{plural}() {{\n  const all{plural} = [];\n  // Automatically fetches more pages as needed.\n  for await (const {singular} of {pagination['call']}({pagination['args']})) {{\n    all{plural}.push({singular});\n  }}\n  return all{plural};\n}}"
            )
            values["single_page"] = (
                f"let page = await {pagination['call']}({pagination['args']});\nfor (const {singular} of page.{items}) {{\n  console.log({singular});\n}}\n\n// Convenience methods are provided for manually paginating:\nwhile (page.hasNextPage()) {{\n  page = await page.getNextPage();\n  // ...\n}}"
            )

        jsr = self.target.publish.get("jsr")
        jsr_name = None

        if jsr:
            jsr_name = str((jsr if isinstance(jsr, dict) else {}).get("package_name") or self.package)

        self.files["README.md"] = _TEMPLATES.get_template("README.md.jinja").render(
            jsr_name=jsr_name,
            title=self.target.readme_title or f"{self.client} TypeScript",
            screencast=self.target.screencast,
            package=self.package,
            client=self.client,
            env=self.env,
            docs=docs,
            docs_host=re.sub(r"^https?://", "", docs or "").rstrip("/"),
            repo=self.repo,
            headline=headline or {"params_type": None},
            max_retries=retries,
            retry_words={0: "zero times", 1: "once", 2: "twice"}.get(retries, f"{retries} times"),
            timeout_words=_timeout_words(timeout),
            **values,
        )

    # endregion

    # region === Statistics, pagination, and machinery ===
    def stats(self) -> None:
        """Produce `.stats.yml`, which counts the endpoints."""

        self.files[".stats.yml"] = f"configured_endpoints: {len(self.endpoints)}\n"

    def streaming(self) -> None:
        """Produce `core/streaming.ts`, which parses streamed responses with the event handlers of the config, the line decoder it uses, and the `streaming.ts` that exports it."""

        if not any(self.api.streaming(endpoint) is not None for endpoint in self.endpoints):
            return

        handlers = [f"[{', '.join(_js(part) for part in handler)}]" for handler in self.api.event_handlers()]
        self.files["src/core/streaming.ts"] = _TEMPLATES.get_template("streaming.ts.jinja").render(
            header=_HEADER, client=self.client, on_event=handlers
        )
        self.files["src/internal/decoders/line.ts"] = _TEMPLATES.get_template("line.ts.jinja").render(header=_HEADER)
        self.files["src/streaming.ts"] = (
            f"{_HEADER}\n/** @deprecated Import from ./core/streaming instead */\nexport * from './core/streaming';\n"
        )

    def pagination(self) -> None:
        """Produce `core/pagination.ts`, with a page class for each pagination scheme a method uses, and the `pagination.ts` that exports it."""

        if not self.api.pages:
            return

        # The page classes come in the order the config lists their schemes.
        schemes = self.api.config.pagination
        position_of = {
            str(scheme.get("name")): index
            for index, scheme in enumerate([schemes] if isinstance(schemes, dict) else schemes)
        }
        classes = [
            _page_class(self.names.pascal(name), scheme, pascal=self.names.pascal)
            for name, scheme in sorted(self.api.pages.items(), key=lambda entry: position_of[entry[0]])
        ]
        self.files["src/core/pagination.ts"] = _TEMPLATES.get_template("pagination.ts.jinja").render(
            header=_HEADER, client=self.client, pages=classes
        )
        self.files["src/pagination.ts"] = (
            f"{_HEADER}\n/** @deprecated Import from ./core/pagination instead */\nexport * from './core/pagination';\n"
        )

    def machinery(self, version: str) -> None:
        """Produce the files that contain the SDK's own machinery, from templates that do not depend on the OpenAPI spec."""

        organization = self.api.config.organization
        root = Path(__file__).parent / "templates" / "typescript" / "files"
        query = self.api.config.query_settings
        separator = "." if query.nested_format == "dots" else "["
        closer = "" if query.nested_format == "dots" else "]"
        array_pairs = {
            "comma": ["a=x,y"],
            "repeat": ["a=x", "a=y"],
            "indices": ["a[0]=x", "a[1]=y"],
            "brackets": ["a[]=x", "a[]=y"],
        }[query.array_format]

        # A query parameter of a method or a websocket needs the nested query format where its schema, or a member of a union or `allOf` in it, is an array or object rather than a single value. Each schema is checked once.
        structural = {"properties", "items", "prefixItems", "additionalProperties", "patternProperties"}
        pending: list[object] = [
            param.node.schema for endpoint in self.endpoints for param in endpoint.params if param.where == "query"
        ]
        pending += [
            prop.schema
            for socket in self.api.sockets
            if socket.query is not None
            for _, prop in self.api.properties(socket.query)[0]
        ]
        seen: set[int] = set()
        nested_query = False

        while pending and not nested_query:
            candidate = pending.pop()

            if not isinstance(candidate, dict):
                continue

            schema = self.api.spec.resolve(candidate)

            if id(schema) in seen:
                continue

            seen.add(id(schema))

            # A type may be a list, such as `[array, "null"]` in OpenAPI 3.1.
            type_value = schema.get("type")
            types = _array(type_value) if isinstance(type_value, list) else [type_value]

            # A constant or enum may be an array or object without a `type` saying so.
            constants = [schema.get("const"), *_array(schema.get("enum"))]
            nested_query = (
                "array" in types
                or "object" in types
                or bool(structural & schema.keys())
                or any(isinstance(value, (list, dict)) for value in constants)
            )
            pending += [*_array(schema.get("anyOf")), *_array(schema.get("oneOf")), *_array(schema.get("allOf"))]

        values = {
            "version": version,
            "package": self.package,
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
            "base_url": _js(self.client_settings()["default_url"]),
            "license": self.api.license(self.client)[0],
            "mock_tests": not self.api.config.settings.disable_mock_tests,
            "mock": "stdy" if self.api.config.settings.mock_server == "steady" else "prism",
            "pages": bool(self.api.pages),
            "sockets": bool(self.api.sockets),
            "streams": any(self.api.streaming(endpoint) is not None for endpoint in self.endpoints),
            "uploads_or_json": any(endpoint.body and endpoint.body.json_without_files for endpoint in self.endpoints),
            "security_options": self.api.per_endpoint_security(),
            "omit_headers": self.api.config.client_settings.omit_pristine_sdk_headers,
            "nested_query": nested_query,
            "array_format": query.array_format,
            "nested_format": query.nested_format,
            "nested_example": f"a{separator}b{closer}=c",
            "array_example": "&".join(array_pairs),
            "nested_test": f"{_encode(f'a{separator}b{closer}')}=c&{_encode(f'a{separator}d{closer}{separator}e{closer}')}=1",
            # The commas between the items of a comma-separated array are sent as they are, and only those inside an item are encoded.
            "array_test": "&".join(
                f"{_encode(pair.split('=')[0])}={','.join(_encode(item) for item in pair.split('=')[1].split(','))}"
                for pair in array_pairs
            ),
            **self.test_values(),
        }

        # The typescript.2025-10-10 edition manages the project with pnpm rather than yarn, unless `package_manager` says otherwise.
        manager = self.target.options.get("package_manager") or (
            "pnpm" if (self.target.edition or "typescript.2025-10-08") >= "typescript.2025-10-10" else "yarn"
        )

        if manager not in ("pnpm", "yarn"):
            raise ValueError(f"The package manager {manager} is neither pnpm nor yarn.")

        values["pm"] = manager

        # An SDK publishes to npm, to JSR, or to both, from the one publish workflow.
        release = self.api.release_settings(self.target, registry="npm")
        jsr = self.target.publish.get("jsr")
        jsr_options = cast("dict[str, object]", jsr) if isinstance(jsr, dict) else {}
        jsr_name = str(jsr_options.get("package_name") or self.package)

        if jsr and not jsr_name.startswith("@"):
            raise ValueError(f"The JSR package name {jsr_name} has no scope, such as @scope/name.")

        values["npm"] = release["publish"]
        values["jsr"] = {"token": bool(jsr_options.get("use_access_token"))} if jsr else None
        values["jsr_name"] = jsr_name

        # The publish workflow runs where either registry is published to, in the environment of either.
        release["publish"] = bool(release["publish"] or jsr)
        release["environment"] = release["environment"] or jsr_options.get("release_environment")
        values["release"] = release
        values["treeshaking"] = bool(self.target.options.get("enable_treeshaking"))

        values["header_text"] = self.header_text or "header_text" in self.client_source.helpers
        values["pnpm"] = manager == "pnpm"
        values["prettier"] = _prettier_version()
        values["extra_methods"] = self.api.extra_methods

        # The API tests run against a mock server made from `openapi.yaml`. The SDK keeps that document unless the config keeps it private, whether or not it has the tests.
        if values["mock_tests"]:
            self.files["scripts/mock"] = _PYTHON_TEMPLATES.get_template("mock.jinja").render(**self.api.mock_settings())
            self.modes["scripts/mock"] = "100755"

        if values["upload_spec"]:
            self.files["openapi.yaml"] = _json_text(self.api.served_document, indent=True) + "\n"

        for template in sorted(root.rglob("*.jinja")):
            relative_path = str(template.relative_to(root))
            self.files[relative_path.removesuffix(".jinja")] = _FILES.get_template(relative_path).render(**values)

        _, license_file, license_text = self.api.license(self.client)

        if license_text is not None:
            del self.files["LICENSE"]
            self.files[license_file] = license_text

        # With tree-shaking, the machinery names the base client, which every resource can be made with.
        if values["treeshaking"]:
            pattern = re.compile(
                r"import (?:type )?\{ (?:type )?" + re.escape(self.client) + r" \} from '((?:\.\./)+)client';"
            )

            for path, text in self.files.items():
                if path.startswith("src/") and path.count("/") > 1:
                    self.files[path] = pattern.sub(
                        lambda match: (
                            f"import type {{ Base{self.client} as {self.client} }} from '{match[1]}base-client';"
                        ),
                        text,
                    )

        # An SDK that publishes nowhere has no publish workflow, nor checks for one; one without code owners has no CODEOWNERS; JSR needs the Deno build.
        unused: list[str] = []

        if not release["publish"]:
            unused += [
                ".github/workflows/publish-npm.yml",
                "bin/publish-npm",
                "scripts/publish-packages.ts",
                ".github/workflows/release-doctor.yml",
                "bin/check-release-environment",
            ]

        if not release["code_owners"]:
            unused.append(".github/CODEOWNERS")

        if not jsr:
            unused += ["scripts/build-deno", "scripts/utils/make-deno.cjs"]

        # The `qs` library's query encoder, which hand-written code may call with options of its own, and its tests come only with a query that nests.
        if not values["nested_query"]:
            unused += [f"src/internal/qs/{name}.ts" for name in ("formats", "types", "utils", "stringify", "index")] + [
                "tests/qs.test.ts"
            ]

        for path in unused:
            del self.files[path]

        if jsr:
            self.modes["scripts/build-deno"] = "100755"

        # pnpm resolves the project itself where the repository has no lock of its own, so the yarn lock is left out.
        if values["pnpm"]:
            del self.files["yarn.lock"]

        modes: dict[str, str] = msgspec.json.decode((root.parent / "modes.json").read_bytes())
        self.modes |= modes

    # endregion


# region === Helpers of the generator ===
def _merged(overload_args: list[list[_Arg]]) -> list[_Arg]:
    """Return the arguments a method takes whose parameters type is a union of others: each argument of any of them, in the order they first take it, typed as any of the types they declare for it. An argument is required where every one requires it, and sent with a default only where every one takes it with that default."""

    merged: dict[tuple[str, str], _Arg] = {}
    types: dict[tuple[str, str], dict[str, None]] = {}
    defaults: dict[tuple[str, str], dict[str | None, None]] = {}
    num_requiring: Counter[tuple[str, str]] = Counter()
    num_taking: Counter[tuple[str, str]] = Counter()

    for args in overload_args:
        for arg in args:
            key = (arg.where, arg.api)
            merged_arg = merged.setdefault(key, msgspec.structs.replace(arg))
            types.setdefault(key, {})[arg.type] = None
            defaults.setdefault(key, {})[arg.default] = None
            num_requiring[key] += arg.required
            num_taking[key] += 1

            merged_arg.nullable |= arg.nullable

    for key, arg in merged.items():
        arg.required = num_requiring[key] == len(overload_args)
        arg.type = " | ".join(dict.fromkeys(member for arg_type in types[key] for member in _union_members(arg_type)))

        if num_taking[key] < len(overload_args) or len(defaults[key]) > 1:
            arg.default = None

    return list(merged.values())


def _union_members(annotation: str) -> list[str]:
    """Return the types a TypeScript type joins with `|` outside any brackets, or the type alone where it joins none. A bar or bracket inside a quoted string, as a literal type may have, is part of the type it is in."""

    members: list[str] = []
    depth = 0
    quote = ""
    start = 0
    escaped = False

    for index, char in enumerate(annotation):
        if escaped:
            escaped = False

        elif quote:
            escaped = char == "\\"
            quote = "" if char == quote else quote

        elif char in "\"'`":
            quote = char

        elif char in "<([{":
            depth += 1

        elif char in ">)]}":
            depth -= 1

        elif char == "|" and depth == 0:
            members.append(annotation[start:index].strip())
            start = index + 1

    return [*members, annotation[start:].strip()]


def _encode(text: str) -> str:
    """Return text escaped as JavaScript's `encodeURIComponent` escapes it."""

    return parse.quote(text, safe="-_.!~*'()")


def _timeout_words(seconds: float) -> str:
    """Return a timeout as words, such as `1 minute`."""

    if seconds == 60:
        return "1 minute"

    return f"{_number(seconds / 60)} minutes" if seconds % 60 == 0 else f"{_number(seconds)} seconds"


_PAGE_SCALARS = {"integer": "number", "number": "number", "boolean": "boolean", "string": "string"}
"""The TypeScript types of the scalar properties of a page's request and response."""


def _page_type(
    prop: dict[str, object],
    *,
    names: tuple[str, ...],
    interfaces: dict[tuple[str, ...], list[tuple[str, bool, str]]],
    response: str,
    pascal: Callable[[str], str],
) -> str:
    """Return the TypeScript type of a property of a page's response at the path `names`, adding to `interfaces` the members of each object with properties, which is an interface in the namespace of the page's response named after the path, such as `EntriesCursorResponse.PageInfo`."""

    properties = _mappings(prop.get("properties"))

    if prop.get("type") == "object" and properties:
        required = set(cast(list[str], prop.get("required") or []))
        interfaces[names] = [
            (
                name,
                name not in required,
                _page_type(inner, names=(*names, name), interfaces=interfaces, response=response, pascal=pascal),
            )
            for name, inner in properties.items()
        ]

        return ".".join((response, *(pascal(name) for name in names)))

    if prop.get("type") == "array":
        element = _mapping(prop.get("items"))

        return f"Array<{_PAGE_SCALARS.get(str(element.get('type')), 'unknown')}>"

    return _PAGE_SCALARS.get(str(prop.get("type")), "unknown")


def _page_namespace(
    interfaces: dict[tuple[str, ...], list[tuple[str, bool, str]]],
    *,
    prefix: tuple[str, ...],
    pascal: Callable[[str], str],
    indent: str,
) -> str:
    """Return the interfaces of the objects at `prefix` and below in a page's response, each object that contains another also being a namespace of the interface of that one."""

    children: dict[tuple[str, ...], list[tuple[str, ...]]] = {}

    for names in interfaces:
        children.setdefault(names[:-1], []).append(names)

    def render(parent: tuple[str, ...], parent_indent: str) -> str:  # noqa: ISA502 - it walks the objects of this response by their parents
        blocks: list[str] = []

        for names in children.get(parent, []):
            body = "\n\n".join(
                f"{parent_indent}  {_key(name)}{'?' if optional else ''}: {member_type};"
                for name, optional, member_type in interfaces[names]
            )
            blocks.append(f"{parent_indent}export interface {pascal(names[-1])} {{\n{body}\n{parent_indent}}}")

            if names in children:
                nested = render(names, parent_indent + "  ")
                blocks.append(f"{parent_indent}export namespace {pascal(names[-1])} {{\n{nested}\n{parent_indent}}}")

        return "\n\n".join(blocks)

    return render(prefix, indent)


def _page_class(cls: str, scheme: dict[str, object], *, pascal: Callable[[str], str]) -> dict[str, object]:
    """Return what the pagination template needs to render the page class of a scheme."""

    request = _mappings(scheme.get("request"))
    response = _mappings(scheme.get("response"))
    scheme_type = str(scheme.get("type"))
    items = _page_items(scheme)
    top_level = any(_page_role(prop).get("is_top_level_array") for prop in response.values())

    def request_name(purpose: str) -> str | None:  # noqa: ISA502 - it searches this scheme's request parameters
        return next((name for name, prop in request.items() if _page_role(prop).get("purpose") == purpose), None)

    def response_path(purpose: str) -> tuple[str, ...] | None:  # noqa: ISA502 - it searches this scheme's response fields
        return _page_field(response, purpose)

    purposes = {
        "next_cursor": ("next_cursor_field", "nextCursor"),
        "previous_cursor": ("previous_cursor_field", "previousCursor"),
        "total": ("offset_total_count_field", "total"),
        "offset_start": ("offset_count_start_field", "offsetStart"),
        "current_page": ("current_page_number_field", "currentPage"),
        "total_pages": ("total_page_count_field", "totalPages"),
        "cursor_url": ("cursor_url_field", "cursorUrl"),
        "has_next": ("has_next_page", "hasNext"),
    }
    headers = {key: header for key, (purpose, _) in purposes.items() if (header := _page_header(response, purpose))}

    # Without roles, a scheme's first request parameter and first other response field play the part its type needs.
    first_request = next(iter(request), None)
    first_field = next(((name,) for name in response if (name,) != items), None)
    names = {
        "cursor_param": request_name("next_cursor_param") or (first_request if scheme_type == "cursor" else None),
        "previous_cursor_param": request_name("previous_cursor_param"),
        "cursor_id_param": request_name("next_cursor_id_param")
        or (first_request if scheme_type == "cursor_id" else None),
        "previous_cursor_id_param": request_name("previous_cursor_id_param"),
        "offset_param": request_name("offset_count_param") or (first_request if scheme_type == "offset" else None),
        "page_param": request_name("page_number_param") or (first_request if scheme_type == "page_number" else None),
    }
    item_id = _page_field(response, "cursor_item_id")
    paths = {key: response_path(purpose) for key, (purpose, _) in purposes.items()}

    for key, cursor_type in (("next_cursor", "cursor"), ("cursor_url", "cursor_url")):
        if scheme_type == cursor_type and paths[key] is None and key not in headers:
            paths[key] = first_field

    renamed: dict[str, str] = {}

    # A field named as a member of every page, such as `hasNextPage` or `options`, would replace it, so the field gets a trailing underscore.
    for name in response:
        if name in _PAGE_MEMBERS:
            field = name + "_"

            while field in response or field in renamed.values():
                field += "_"

            renamed[name] = field

    paths = {key: (renamed.get(path[0], path[0]), *path[1:]) if path else path for key, path in paths.items()}

    # The page reads each response field by its path, or from a private field that keeps the header it comes from, parsed as the type its property needs.
    reads = {key: f"(this as any){_chain(path)}" for key, path in paths.items() if path and key not in headers}
    header_fields = []
    types = {"bool": "boolean", "int": "number"}

    for key, (header, header_type) in headers.items():
        private = purposes[key][1]
        value = f"response.headers.get({_quote(header)})"
        link = key == "cursor_url" and header.lower() == "link"
        reader = {"bool": f"headerFlag({value})", "int": f"headerNumber({value})"}.get(header_type, value)
        header_fields.append((private, types.get(header_type, "string"), f"nextLink({value})" if link else reader))
        reads[key] = f"this.#{private}"

    fields = []
    interfaces: dict[tuple[str, ...], list[tuple[str, bool, str]]] = {}

    # Each field is set to what the response contains, the items to an empty array and an object to an empty one where it has none. An object that contains the items would need the item type, so it stays `unknown`.
    for name, prop in response.items():
        if _page_role(prop).get("from_header"):
            continue

        if (name,) == items:
            field_type, default = "Array<Item>", "[]"

        elif items[:1] == (name,):
            field_type, default = "unknown", None

        else:
            field_type = _page_type(
                prop, names=(name,), interfaces=interfaces, response=f"{cls}Response", pascal=pascal
            )
            default = "{}" if (name,) in interfaces else None

        fields.append((name, renamed.get(name, name), field_type, default))

    params = [(name, _PAGE_SCALARS.get(str(prop.get("type")), "unknown")) for name, prop in request.items()]

    return {
        "cls": cls,
        "kind": scheme_type,
        "items_path": (renamed.get(items[0], items[0]), *items[1:]) if items else items,
        "renamed": list(renamed),
        "top_level": top_level,
        "fields": [] if top_level else fields,
        "namespace": "" if top_level else _page_namespace(interfaces, prefix=(), pascal=pascal, indent="  "),
        "params": params,
        "names": names,
        "item_id": item_id[len(items) :] if item_id and item_id[: len(items)] == items else ("id",),
        "reads": reads,
        "header_fields": header_fields,
        "link": any(reader.startswith("nextLink(") for _, _, reader in header_fields),
        "parses_int": any(header_type == "int" for _, header_type in headers.values()),
        "parses_bool": any(header_type == "bool" for _, header_type in headers.values()),
        "location": "body" if scheme.get("param_location") == "body" else "query",
        # A query parameter with a dot in its name is a property of an object parameter, as the SDK sends it.
        "dotted": scheme.get("param_location") != "body" and any("." in str(name) for name in request),
        "continue_on_empty": bool(scheme.get("continue_on_empty_items")),
    }


# endregion

# endregion


# region ### Formatting ###
_PRETTIER_PIN = re.compile(r'^prettier@[^\n]*:\n  version "([^"]+)"$', re.MULTILINE)
"""The entry of the SDK's `yarn.lock` that pins prettier."""

_EXAMPLE_PRETTIER = "3.0.1"
"""The version of prettier that formats the examples in doc comments and the README, which no formatting of the SDK's files reaches. From 3.1, prettier breaks a call with one short argument after its `=` rather than inside its brackets."""

_SNIPPET = re.compile(r"^(?P<prefix>.*?)\x00(?P<name>\w+)\x00$", re.MULTILINE)
"""A line that stands for a formatted example, after the prefix each of its lines takes."""


def _prettier_version() -> str:
    """Return the version of prettier an SDK formats itself with, which the template of its `yarn.lock` pins."""

    lock = (Path(__file__).parent / "templates" / "typescript" / "files" / "yarn.lock.jinja").read_text()
    match = _PRETTIER_PIN.search(lock)

    if match is None:
        raise ValueError("The SDK's yarn.lock does not pin prettier.")

    return match[1]


def _prettier(
    files: dict[str, str], *, version: str, config: str, ignore: str, width: int | None = None
) -> dict[str, str]:
    """Return files formatted by prettier at the provided version and settings, at `width` if provided."""

    if not files:
        return {}

    # NOTE(design): prettier runs through `npx` at a pinned version, because another version can format the same code differently.
    with tempfile.TemporaryDirectory() as scratch:
        root = Path(scratch)
        (root / ".prettierrc.json").write_text(config, encoding="utf-8")
        (root / ".prettierignore").write_text(ignore, encoding="utf-8")

        for path, text in files.items():
            if not _is_safe_path(path):
                raise RuntimeError(f"{path!r} is not a relative path inside the SDK repository.")

            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text(text, encoding="utf-8")

        # NOTE(gotcha): npx passes the command to a shell as one argument, which Linux limits to 131,072 bytes, so the paths are passed in batches well below that.
        batches: list[list[str]] = [[]]
        length = 0

        for path in sorted(files):
            if batches[-1] and length + len(path.encode()) > 100_000:
                batches.append([])
                length = 0

            batches[-1].append(path)
            length += len(path.encode()) + 1

        for batch in batches:
            command = [
                "npx",
                "--yes",
                f"prettier@{version}",
                "--write",
                "--log-level",
                "warn",
                *(["--print-width", str(width)] if width else []),
                "--",
                *batch,
            ]
            completed = subprocess.run(command, cwd=root, capture_output=True, text=True, check=False)

            # A file prettier cannot parse is produced wrongly, so its message names the file and the fault.
            if completed.returncode:
                raise _SpecError(
                    "FormatterCommandError",
                    f"prettier could not format the produced files:\n{completed.stderr or f'It exited with code {completed.returncode}.'}",
                    level="fatal",
                )

        return {path: (root / path).read_text(encoding="utf-8") for path in files}


def _format_files(files: dict[str, str], snippets: dict[str, tuple[str, int]]) -> dict[str, str]:
    """Format the examples, put each in its place, and format every file prettier formats."""

    version = _prettier_version()
    config = files[".prettierrc.json"]
    ignore = files[".prettierignore"]
    formatted: dict[str, str] = {}

    # The examples' prettier predates `experimentalTernaries`, which it would warn of.
    settings = orjson.loads(config)
    settings.pop("experimentalTernaries", None)
    example_config = orjson.dumps(settings).decode()

    for width in sorted({width for _, width in snippets.values()}):
        batch = {
            f"{name}.ts": code + "\n" for name, (code, snippet_width) in snippets.items() if snippet_width == width
        }
        formatted |= {
            path.removesuffix(".ts"): text.rstrip("\n")
            for path, text in _prettier(
                batch, version=_EXAMPLE_PRETTIER, config=example_config, ignore="", width=width
            ).items()
        }

    def place(match: re.Match[str]) -> str:  # noqa: ISA502 - the substitution callback reads the formatted examples
        prefix = match["prefix"]
        lines = formatted[match["name"]].split("\n")

        # An example inside a doc comment cannot close it, as a value such as `*/*` would.
        if prefix.strip().startswith("*"):
            lines = [line.replace("*/", "*\\/") for line in lines]

        return "\n".join((prefix + line).rstrip() for line in lines)

    files = {path: _SNIPPET.sub(place, text) if "\x00" in text else text for path, text in files.items()}

    # The `openapi.yaml` the mock server loads is JSON in a YAML file, which prettier would rewrite as YAML.
    targets = {
        path: text
        for path, text in files.items()
        if path.endswith((".ts", ".md", ".json", ".yml", ".mjs", ".cjs")) and path != "openapi.yaml"
    }

    return files | _prettier(targets, version=version, config=config, ignore=ignore)


# endregion


# region ### Entry point ###
def _generate(spec: bytes, config: bytes, *, version: str = "0.0.1") -> _Output:
    """Return every file of the TypeScript SDK.

    Args:
        spec (bytes): The OpenAPI spec, as YAML or JSON.

        config (bytes): The config, as YAML.

        version (str, optional): The version of the SDK, which its releases set. Defaults to "0.0.1".

    Returns:
        The text of each file by its path in the SDK repository, the mode of each executable file, the files a run never deletes, and the problems the run found in the OpenAPI spec and config."""

    generator = _Generator(_Api(spec, config, language="typescript"))

    generator.resources()
    generator.client_file()
    generator.api_file()
    generator.readme()
    generator.stats()
    generator.pagination()
    generator.streaming()
    generator.machinery(version)

    for path in ("README.md", "api.md"):
        generator.files[path] = generator.api.with_example_names(generator.files[path])

    # A resource whose config sets `custom` has a file and API tests written by hand, which Pristine SDK neither produces nor deletes.
    custom = [
        file
        for path, resource in generator.api.resources.items()
        if path and path != ("$shared",) and resource.custom
        for file in (generator.class_file(path), generator.tests_path(path))
    ]

    for file in custom:
        generator.files.pop(file, None)

    files = generator.api.with_file_header(
        _format_files(generator.files, generator.snippets), marker=_HEADER.rstrip("\n"), comment="//"
    )

    # Release Please, which the release workflow runs, writes `CHANGELOG.md`, so it is kept though Pristine SDK does not produce it.
    return _Output(
        files=files,
        modes=generator.modes,
        keep_files=["CHANGELOG.md", *generator.target.keep_files, *custom],
        diagnostics=generator.api.diagnostics,
    )


# endregion
