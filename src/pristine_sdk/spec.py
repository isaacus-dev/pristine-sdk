"""The config and the OpenAPI spec, parsed into the resources, methods, models, and schemas every target generates from."""

from __future__ import annotations

import re
import copy
import json
import math
import base64
import bisect
import difflib
import keyword
import datetime
import fractions
import functools
import importlib
import urllib.parse

from typing import cast, Literal, Protocol
from decimal import Decimal
from collections import Counter
from collections.abc import Sized, Callable, Iterable, Container

from pristine_sdk import jsonpath

import yaml
import orjson
import msgspec


# region ### Config ###
# NOTE(design): The config has the layout of the previous vendor's config, so that an existing config works after renaming the file. A setting Pristine SDK knows is typed, so that a value of the wrong type fails to load; a setting it does not know, such as one for a language it does not produce, is ignored rather than rejected.
class _ClientOpt(msgspec.Struct):
    """An argument of the client constructor, such as an API key."""

    type: Literal["boolean", "number", "string", "integer"] = "string"
    """The type of the value."""

    description: str | None = None
    """The description of the argument."""

    example: object = None
    """An example value, used in tests and examples."""

    default: object = None
    """The value used when none is passed."""

    nullable: bool = False
    """Whether the argument may be left out."""

    read_env: str | None = None
    """The environment variable the value is read from when it is not passed."""

    auth: dict[str, str] | None = None
    """The security scheme the value is a credential for, as `security_scheme` and `role`."""

    server_variable: str | None = None
    """The variable of the environment URL the value fills."""

    send_in_header: str | None = None
    """The header the value is sent in on every request."""

    send_as_query_param: str | None = None
    """The query parameter the value fills."""

    send_as_body_param: str | None = None
    """The body parameter the value fills."""

    send_as_path_param: str | None = None
    """The path parameter the value fills."""

    required_in_tests: bool = False
    """Whether the tests pass the argument."""


class _Retries(msgspec.Struct):
    """The default retry settings."""

    max_retries: int = 2
    """The number of times a request is retried."""

    initial_delay_seconds: float = 0.5
    """The wait before the first retry."""

    max_delay_seconds: float = 8.0
    """The longest wait between retries."""


class _ClientSettings(msgspec.Struct):
    """How the client behaves."""

    opts: dict[str, _ClientOpt] = {}
    """The extra arguments of the client constructor."""

    default_client_example_name: str = "client"
    """The variable name of the client in examples."""

    default_client_name: str | None = None
    """The name of the client class, which defaults to the organization name."""

    default_env_prefix: str | None = None
    """The prefix of the environment variables Pristine SDK names, which defaults to the organization name."""

    idempotency: dict[str, str] | None = None
    """The header an idempotency key is sent in, as `header`."""

    omit_pristine_sdk_headers: bool = False
    """Whether to leave out the platform headers."""

    omit_stainless_headers: bool = False
    """The earlier name of `omit_pristine_sdk_headers`."""

    default_headers: dict[str, str] = {}
    """Headers sent with every request."""

    default_timeout: int | float | str | None = None
    """The default timeout, in milliseconds or as an ISO 8601 duration."""

    default_retries: _Retries | None = None
    """The default retry settings."""

    response_headers: dict[str, str] = {}
    """Response headers exposed on responses."""

    python: dict[str, object] = {}
    """Python-specific settings."""

    def __post_init__(self) -> None:
        """Treat the earlier `omit_stainless_headers` as `omit_pristine_sdk_headers`."""

        self.omit_pristine_sdk_headers = self.omit_pristine_sdk_headers or self.omit_stainless_headers


class _Method(msgspec.Struct, forbid_unknown_fields=False):
    """A method of a resource."""

    endpoint: str | None = None
    """The HTTP method and path, such as `get /accounts/{account_id}`."""

    type: Literal["http", "webhook_unwrap", "websocket", "alias", "stub"] = "http"
    """The kind of method: `http`, `webhook_unwrap`, `websocket`, `alias`, or `stub`, which Pristine SDK leaves out."""

    unwrap_response: str | bool | None = None
    """The property of the response to return instead of the whole response, or `False` to return it whole."""

    paginated: bool | str | None = None
    """Whether the method is paginated, or the name of its page."""

    skip_test_reason: str | dict[str, str] | None = None
    """Why the method's test is skipped."""

    body_param_name: str | None = None
    """The name of the argument for a body that is not an object."""

    positional_params: list[str] | None = None
    """The parameters passed by position, in order."""

    streaming: dict[str, object] | None = None
    """How the method streams its response."""

    default_request_options: dict[str, object] = {}
    """The default timeout and retries of the method."""

    docs: dict[str, object] = {}
    """Documentation settings, such as the response property examples show."""

    skip: bool | list[str] = False
    """Whether to skip the method, in every language or in the ones listed."""

    only: list[str] | None = None
    """The only languages that have the method."""

    deprecated: str | dict[str, str] | None = None
    """The deprecation message of the method."""

    document: bool = True
    """Whether examples show the method."""

    to: str | None = None
    """The method an alias points to."""

    event_types: dict[str, str] = {}
    """The webhook event types."""

    webhook_key_opt: object = None
    """The client option that provides the webhook signing key."""

    discriminator: object = None
    """The field that tells webhook payloads apart."""

    description: str | None = None
    """The description of the method, which replaces its operation's."""

    summary: str | None = None
    """The summary of the method, which replaces its operation's."""

    path: str | None = None
    """The path of a websocket method's handshake endpoint."""

    client_event_schema_uri: str | None = None
    """The schema of the messages the client sends over a websocket."""

    server_event_schema_uri: str | None = None
    """The schema of the messages the server sends over a websocket."""

    query_params_schema_uri: str | None = None
    """The schema of the query parameters of a websocket's handshake."""

    event_name_separator: str | None = None
    """The separator of the parts of a websocket client event's name, which provides the connection with a helper method for each event."""


class _Model(msgspec.Struct, forbid_unknown_fields=False):
    """A named type of a resource."""

    openapi_uri: str | None = None
    """The schema of the model, as a name in `#/components/schemas`, a JSON pointer, a JSONPath query, or a JMESPath query."""

    type: str = "model"
    """The kind of model: `model` or `alias`."""

    deduplicate: list[str] = []
    """Schemas to render as this model."""

    force_generation: bool = False
    """Whether to generate the model even if no method uses it."""

    force_params_generation: bool = False
    """Whether to generate the model's parameter version even if no method uses it."""

    param_model: str | None = None
    """The model that is this model's parameter version."""

    skip: bool | list[str] = False
    """Whether to skip the model."""

    only: list[str] | None = None
    """The only languages that have the model."""

    to: str | None = None
    """The model an alias points to."""

    deprecated: str | dict[str, str] | None = None
    """The deprecation message of an alias."""


_HUMP = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
"""The start of a word inside a name in camel or Pascal case, such as before `Details` in `tripDetails`."""


def _snake_name(name: str) -> str:
    """Return a name of a resource or a method of a config in snake case, as the SDKs spell it: each hyphen taken as an underscore, as in `trip-details`, and an underscore before each word inside a name in camel case, as in `tripDetails`."""

    return _HUMP.sub("_", name.replace("-", "_")).lower()


_COLLATION = {
    character: weight
    for weight, character in enumerate(" _-,;:!?.'\"()[]{}@*/\\&#%`^+<=>|~$0123456789abcdefghijklmnopqrstuvwxyz")
}
"""The printable ASCII characters in the order of the root collation of Unicode, which ignores their case."""


def _collation_key(name: str) -> tuple[tuple[int, ...], tuple[bool, ...]]:
    """Return a key that sorts names in the root collation of Unicode, as `localeCompare` in JavaScript does, where `_` comes before digits and letters. Case tells apart only names that are otherwise the same, lowercase first. A character that is not printable ASCII comes after those that are, by its code point."""

    return (
        tuple(_COLLATION.get(character.lower(), len(_COLLATION) + ord(character)) for character in name),
        tuple(character.isupper() for character in name),
    )


def _keyword_order(route: str, *, where: str, name: str, required: bool) -> tuple[bool, int, int]:
    """Return a key that orders the keyword arguments of a method: those a call must pass first, and within each, path parameters in the order of the path, then query parameters, the body, and headers and cookies."""

    place = {"path": 0, "query": 1, "body": 2, "whole": 2}.get(where, 3)
    position = route.find(f"{{{name}}}") if where == "path" else 0

    return not required, place, position


def _underscored[T](named: dict[str, T], section: str, *, snake: bool = True) -> dict[str, T]:
    """Return the resources, methods, or models of a config by name, each name of a resource or method in snake case as `_snake_name` converts it, and each name of a model with each hyphen taken as an underscore. A config may name a resource `trip-details` or `tripDetails` for `trip_details`.

    Raises:
        ValueError: Two names are the same once converted."""

    renamed: dict[str, T] = {}

    for name, value in named.items():
        key = _snake_name(name) if snake else name.replace("-", "_")

        if key in renamed:
            form = "in snake case" if snake else "once each hyphen is taken as an underscore"
            raise ValueError(f"two {section} are both named `{key}` {form}")

        renamed[key] = value

    return renamed


class _Resource(msgspec.Struct, forbid_unknown_fields=False):
    """A resource of the SDK, as the config names it."""

    models: dict[str, str | _Model] = {}
    """The models of the resource, by name."""

    methods: dict[str, str | _Method] = {}
    """The methods of the resource, by name."""

    subresources: dict[str, _Resource] = {}
    """The resources nested under this one."""

    description: str | None = None
    """The docstring of the resource."""

    standalone_api: bool = False
    """Whether the resource has an API reference of its own, and its type names have no prefix of its parents."""

    use_namespace_in_type_names: bool | None = None
    """Whether parameter and unnamed response type names include the names of the resources above."""

    deprecated: str | dict[str, str] | None = None
    """The deprecation message of the resource."""

    default_request_options: dict[str, object] = {}
    """The default request options of the resource, such as headers."""

    skip: bool | list[str] = False
    """Whether to skip the resource."""

    only: list[str] | None = None
    """The only languages that have the resource."""

    custom: bool = False
    """Whether the resource is written by hand."""

    document: bool = True
    """Whether examples show the resource."""

    def __post_init__(self) -> None:
        """Convert the name of each method and resource beneath to snake case, and each hyphen in the name of each model to an underscore."""

        self.models = _underscored(self.models, "models", snake=False)
        self.methods = _underscored(self.methods, "methods")
        self.subresources = _underscored(self.subresources, "resources")


class _Casing(msgspec.Struct, forbid_unknown_fields=False):
    """How a word is cased in names."""

    initialism: bool | None = None
    """Whether the word is an initialism, such as `API`."""

    snake: str | None = None
    """The word in snake case."""

    pascal: str | None = None
    """The word in Pascal case."""

    camel: str | None = None
    """The word in camel case."""

    capital: str | None = None
    """The word in capital case, as in headings."""

    singular: _Casing | None = None
    """How the singular of the word is cased, where its plural and singular are not related by the usual English rules."""

    plural: _Casing | None = None
    """How the plural of the word is cased, where its plural and singular are not related by the usual English rules."""


class _ExampleRequest(msgspec.Struct, forbid_unknown_fields=False):
    """A request shown as an example in the README."""

    type: str = "request"
    """The kind of example."""

    endpoint: str | None = None
    """The HTTP method and path of the request."""

    params: dict[str, object] = {}
    """The parameters of the request."""

    response_property: str | None = None
    """The property of the response the example prints."""

    assign_to: str | None = None
    """The variable the example assigns the response to."""

    file_param: str | None = None
    """The parameter for the file, in a file upload example."""

    file_path: str | None = None
    """The path of the file, in a file upload example."""

    example_properties: dict[str, object] = {}
    """The properties shown in an error example."""


class _Readme(msgspec.Struct, forbid_unknown_fields=False):
    """The README settings."""

    example_requests: dict[str, object] = {}
    """The example requests, by the part of the README that shows them, with overrides by language."""

    example_types: dict[str, object] = {}
    """The example types, by kind."""


class _Organization(msgspec.Struct, forbid_unknown_fields=False):
    """The organization behind the API."""

    name: str
    """The organization's name, in lowercase."""

    docs: str | None = None
    """The address of the API documentation."""

    contact: str | None = None
    """The support email address."""

    security_contact: str | None = None
    """The email address for security reports, which defaults to the contact."""

    security_policy_url: str | None = None
    """The address of the security policy."""

    security_policy_terms: str | None = None
    """Terms added to the security policy."""

    github_org: str | None = None
    """The GitHub organization of the SDK repositories."""

    upload_spec: bool = True
    """Whether the OpenAPI document is published with the SDK, so that its API tests run against a mock server in CI."""


class _Target(msgspec.Struct, forbid_unknown_fields=False):
    """The settings of an SDK language."""

    package_name: str | None = None
    """The name of the package."""

    project_name: str | None = None
    """The name of the Python project on PyPI."""

    readme_title: str | None = None
    """The title of the README."""

    production_repo: str | None = None
    """The GitHub repository, as `owner/name`."""

    screencast: str | None = None
    """The address of a screencast shown in the README."""

    skip: bool = False
    """Whether to skip the language."""

    keep_files: list[str] = []
    """Files the run never deletes."""

    edition: str | None = None
    """The edition of the language."""

    publish: dict[str, object] = {}
    """The publishing settings."""

    options: dict[str, object] = {}
    """The language's options."""


class _Settings(msgspec.Struct, forbid_unknown_fields=False):
    """General settings."""

    license: str | dict[str, str] = "Apache-2.0"
    """The license of the SDKs."""

    per_endpoint_security: bool | None = None
    """Whether a method sends only the credentials its operation's security allows."""

    file_header: str | None = None
    """A header added as comments at the top of every generated file, before the line saying that the file is generated."""

    disable_mock_tests: bool = False
    """Whether the tests that call the mock server are skipped."""

    disable_tests: bool = False
    """The earlier name of `disable_mock_tests`, which turns them off too."""

    unwrap_response_fields: list[str] = []
    """Response envelopes that are unwrapped, such as `data`."""

    positional_params: bool | None = None
    """`False` turns off positional parameters everywhere."""

    unwrap_multiproperty_response_fields: bool = False
    """Whether an envelope is unwrapped when the response has other properties too."""

    suggest_all_potential_models: bool = False
    """Whether every shared object schema that is not a model is suggested as one, rather than only those used in several places."""

    require_websocket_dependencies: bool = False
    """Whether the packages websocket methods need are required dependencies, rather than an optional group."""

    python: dict[str, object] = {}
    """Python-specific settings."""

    sort_schema_properties: bool = True
    """Whether properties are sorted: an `id` first, then the required properties, then the rest, each with a `token` first and then by name."""

    normalizer: Literal["v1", "v2"] | None = None
    """The normalizer version, or `None` for the edition's default."""

    mock_server: Literal["steady"] | None = None
    """The mock server the API tests run against, or `None` for Prism."""

    def __post_init__(self) -> None:
        """Treat the earlier `disable_tests` as `disable_mock_tests`."""

        self.disable_mock_tests = self.disable_mock_tests or self.disable_tests


class _QuerySettings(msgspec.Struct, forbid_unknown_fields=False):
    """How query parameters are serialized."""

    nested_format: Literal["dots", "brackets"] = "brackets"
    """How nested objects are serialized."""

    array_format: Literal["comma", "repeat", "indices", "brackets"] = "comma"
    """How arrays are serialized."""


class _Config(msgspec.Struct, forbid_unknown_fields=False):
    """The config of an SDK."""

    organization: _Organization
    """The organization behind the API."""

    resources: dict[str, _Resource] = {}
    """The resources, including `$client` and `$shared`."""

    targets: dict[str, _Target] = {}
    """The settings of each language."""

    environments: dict[str, str] = {}
    """The base URL of each environment, the first being the default."""

    client_settings: _ClientSettings = msgspec.field(default_factory=_ClientSettings)
    """How the client behaves."""

    readme: _Readme = msgspec.field(default_factory=_Readme)
    """The README settings."""

    settings: _Settings = msgspec.field(default_factory=_Settings)
    """General settings."""

    query_settings: _QuerySettings = msgspec.field(default_factory=_QuerySettings)
    """How query parameters are serialized."""

    multipart_settings: dict[str, str] = {}
    """How multipart arrays are serialized."""

    security: list[dict[str, list[str]]] | None = None
    """The security requirements, overriding the OpenAPI spec's."""

    security_schemes: dict[str, dict[str, object]] = {}
    """The security schemes, overriding the OpenAPI spec's."""

    pagination: list[dict[str, object]] | dict[str, object] = []
    """The pagination schemes."""

    unspecified_endpoints: list[str] = []
    """Endpoints deliberately left out of the SDK."""

    custom_casings: dict[str, _Casing] = {}
    """How particular words are cased."""

    openapi: dict[str, object] = {}
    """Changes to the OpenAPI spec, and the code sample settings."""

    streaming: dict[str, object] = {}
    """How streamed events are handled."""

    constants: dict[str, dict[str, object]] = {}
    """Constants exported from the package."""

    edition: str | None = None
    """The top-level edition."""

    prefer_title_over_refnames: bool | None = None
    """Whether union variant names prefer a schema's title."""

    codeflow: dict[str, object] = {}
    """Release automation settings: the code owners, reviewers, release environment, whether packages are published, and whether breaking changes are detected."""

    diagnostics: dict[str, object] = {}
    """Diagnostics settings, whose `ignored` turns off a warning by its diagnostic type, everywhere where it is `true`, or else at each `location` or for each `target` it lists."""

    def __post_init__(self) -> None:
        """Convert the name of each top-level resource to snake case."""

        self.resources = _underscored(self.resources, "resources")


_MIT_LICENSE = """MIT License

Copyright (c) {year} {holder}

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""
"""The text of the MIT license, with the year and the copyright holder to fill in."""


# endregion


# region ### Names ###
_DEFAULT_INITIALISMS = frozenset(
    "3ds ach acl ai api ats cpu crm db dns ds e2e eeoc gb gpu hd hris html http https iam id ip iso jsonl kb kyb kyc lfs mb mp3 mp4 nft pci saml sdk sku sms ss ssh sso url".split()
)
"""The words cased as initialisms unless the config says otherwise."""

_JAVASCRIPT_RESERVED = frozenset(
    "break case catch class const continue debugger default delete do else enum export extends false finally for function if import in instanceof new null return super switch this throw true try typeof var void while with yield let static implements interface package private protected public await eval arguments".split()
)
"""Words a JavaScript variable cannot be named."""

_PYTHON_RESERVED = frozenset(keyword.kwlist) | {"cached_property", "overload", "typing_extensions", "omit", "not_given"}
"""Names a resource or a method of the Python SDK cannot have: Python's keywords, and the decorators and default values a resource's class uses, which a class attribute of the same name would hide."""

_PYTHON_CLIENT_RESERVED = _PYTHON_RESERVED | {"property", "override"}
"""Names a top-level resource or a method of the client cannot have in Python: those of `_PYTHON_RESERVED`, and the decorators the client's class uses besides."""

_SPLIT = re.compile(
    r"[A-Z]+\d*(?=[A-Z][a-z])|\d*[A-Z]?[a-z]+(?:\d+(?![A-Z](?![a-z]))(?:[a-z][a-z\d]*)?)?|\d+[A-Z]+(?![a-z])|[A-Z]+\d*|\d+"
)
"""A word of a name in any casing. The digits after a word are part of it, as in `v2`, `ipv4`, `e2e`, and `s3` in `s3Force`, except before an initialism, which they begin, as `3DS` does in `Conditional3DSAction`."""


def _words(name: str) -> list[str]:
    """Return the lowercase words of a name in any casing, such as `["account", "id"]` for `accountID`."""

    return [word.lower() for word in _SPLIT.findall(name.replace("-", "_").replace(" ", "_").replace(".", "_"))]


_IRREGULAR_SINGULARS = {
    "people": "person",
    "children": "child",
    "men": "man",
    "women": "woman",
    "feet": "foot",
    "teeth": "tooth",
    "mice": "mouse",
    "geese": "goose",
    "indices": "index",
    "matrices": "matrix",
    "vertices": "vertex",
    "appendices": "appendix",
    "analyses": "analysis",
    "bases": "base",
    "crises": "crisis",
    "theses": "thesis",
    "criteria": "criterion",
    "phenomena": "phenomenon",
    "lives": "life",
    "knives": "knife",
    "wives": "wife",
    "halves": "half",
    "leaves": "leaf",
    "shelves": "shelf",
    "selves": "self",
    "heroes": "hero",
    "echoes": "echo",
    "potatoes": "potato",
    "vetoes": "veto",
    "quizzes": "quiz",
    "movies": "movie",
    "cookies": "cookie",
    "zombies": "zombie",
    "rookies": "rookie",
    "calories": "calorie",
    "ties": "tie",
    "lies": "lie",
    "pies": "pie",
    "aliases": "alias",
    "biases": "bias",
    "atlases": "atlas",
    "canvases": "canvas",
    "gases": "gas",
    "statuses": "status",
    "bonuses": "bonus",
    "focuses": "focus",
    "campuses": "campus",
    "viruses": "virus",
    "buses": "bus",
    "censuses": "census",
    "consensuses": "consensus",
    "syllabuses": "syllabus",
    "prospectuses": "prospectus",
    "apparatuses": "apparatus",
    "caches": "cache",
    "niches": "niche",
    "headaches": "headache",
    "avalanches": "avalanche",
    "cliches": "cliche",
    "psyches": "psyche",
    "mustaches": "mustache",
    "moustaches": "moustache",
    "creches": "creche",
    "selfies": "selfie",
    "goalies": "goalie",
    "brownies": "brownie",
    "pixies": "pixie",
    "genies": "genie",
    "sorties": "sortie",
    "prairies": "prairie",
    "smoothies": "smoothie",
    "hippies": "hippie",
    "birdies": "birdie",
    "tomatoes": "tomato",
    "volcanoes": "volcano",
    "dominoes": "domino",
    "torpedoes": "torpedo",
    "embargoes": "embargo",
    "mosquitoes": "mosquito",
    "tornadoes": "tornado",
    "cargoes": "cargo",
    "hoodies": "hoodie",
    "newbies": "newbie",
    "freebies": "freebie",
    "goodies": "goodie",
    "veggies": "veggie",
    "groupies": "groupie",
    "junkies": "junkie",
    "bookies": "bookie",
    "magpies": "magpie",
    "neckties": "necktie",
    "potpies": "potpie",
    "rotisseries": "rotisserie",
    "menageries": "menagerie",
    "reveries": "reverie",
    "coteries": "coterie",
    "sweeties": "sweetie",
    "oldies": "oldie",
    "quickies": "quickie",
    "backaches": "backache",
    "earaches": "earache",
    "toothaches": "toothache",
    "stomachaches": "stomachache",
    "heartaches": "heartache",
    "quiches": "quiche",
    "pastiches": "pastiche",
    "microfiches": "microfiche",
    "geocaches": "geocache",
    "impasses": "impasse",
    "crevasses": "crevasse",
    "finesses": "finesse",
    "mousses": "mousse",
    "posses": "posse",
    "nexuses": "nexus",
    "sinuses": "sinus",
    "plexuses": "plexus",
    "hiatuses": "hiatus",
    "octopuses": "octopus",
    "cactuses": "cactus",
    "fetuses": "fetus",
    "walruses": "walrus",
    "choruses": "chorus",
    "circuses": "circus",
    "geniuses": "genius",
    "surpluses": "surplus",
    "minuses": "minus",
    "pluses": "plus",
    "citruses": "citrus",
    "abacuses": "abacus",
    "wolves": "wolf",
    "calves": "calf",
    "elves": "elf",
    "scarves": "scarf",
    "wharves": "wharf",
    "dwarves": "dwarf",
    "loaves": "loaf",
    "sheaves": "sheaf",
    "bookshelves": "bookshelf",
    "midwives": "midwife",
    "housewives": "housewife",
    "penknives": "penknife",
    "jackknives": "jackknife",
    "pocketknives": "pocketknife",
    "werewolves": "werewolf",
    "waltzes": "waltz",
    "blitzes": "blitz",
    "quartzes": "quartz",
    "topazes": "topaz",
    "chintzes": "chintz",
    "spritzes": "spritz",
}
"""The plurals of English words whose singular the usual rules get wrong, with their singulars."""

_INVARIANT_PLURALS = frozenset(
    {"series", "species", "news", "data", "metadata", "media", "info", "information", "analytics"}
)
"""English words that are spelled the same in the singular and the plural."""


def _singular(name: str) -> str:
    """Return the singular of an English plural, such as `embedding` for `embeddings` and `payment_method` for `payment_methods`."""

    head, _, word = name.rpartition("_")
    head = head + "_" if head else ""

    if word in _INVARIANT_PLURALS:
        return name

    if word in _IRREGULAR_SINGULARS:
        return head + _IRREGULAR_SINGULARS[word]

    if word.endswith("ies") and len(word) > 4:
        return head + word[:-3] + "y"

    if word.endswith(("sses", "xes", "zzes", "ches", "shes")):
        return head + word[:-2]

    if word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return head + word[:-1]

    return name


class _Namer:
    """Converts names to each casing, applying the config's custom casings."""

    def __init__(self, casings: dict[str, _Casing]) -> None:
        # A phrase with its own singular and plural is cased by those casings in whichever form a name uses.
        forms = {
            form.snake: form
            for casing in casings.values()
            for form in (casing.singular, casing.plural)
            if form is not None and form.snake
        }
        self.casings = {**forms, **casings}
        """The custom casing of each word or phrase in snake case, including the singular and plural forms the config names."""

        self.singulars = {
            casing.plural.snake: casing.singular.snake
            for casing in casings.values()
            if casing.singular and casing.plural and casing.singular.snake and casing.plural.snake
        }
        """The singular of each plural for which the config names both forms, both in snake case."""

        self.initialisms = {
            word for word in _DEFAULT_INITIALISMS if casings.get(word, _Casing()).initialism is not False
        }
        """The words cased as initialisms: the default ones the config does not turn off, and those it marks as initialisms."""

        self.initialisms |= {word for word, casing in casings.items() if casing.initialism}

    def singular(self, name: str) -> str:
        """Return the singular of a plural in snake case, such as `person` for `people`, using the config's own singulars first."""

        head, _, word = name.rpartition("_")

        if name in self.singulars:
            return self.singulars[name]

        if word in self.singulars:
            return f"{head}_{self.singulars[word]}" if head else self.singulars[word]

        return _singular(name)

    def phrase(self, name: str) -> tuple[str | None, list[str]]:
        """Return the custom casing key that covers the whole name, if any, and the name's words."""

        parts = _words(name)
        key = "_".join(parts)

        # A config key such as `v1` names the whole word, which the split into words breaks at the digit.
        if name in self.casings:
            return name, parts

        return (key if key in self.casings else None), parts

    def word_pascal(self, word: str) -> str:
        """Return a word as it appears in a class name."""

        casing = self.casings.get(word)

        if casing and casing.pascal:
            return casing.pascal

        if word in self.initialisms:
            return word.upper()

        # The plural of an initialism keeps its `s` in lower case, as `ids` is `IDs`.
        if word.endswith("s") and word[:-1] in self.initialisms:
            return word[:-1].upper() + "s"

        return word[:1].upper() + word[1:]

    def pascal(self, name: str) -> str:
        """Return a name in Pascal case, such as `IDNumber` for `id_number`."""

        key, parts = self.phrase(name)

        if key and self.casings[key].pascal:
            return self.casings[key].pascal or ""

        return "".join(self.word_pascal(part) for part in parts)

    def model(self, name: str) -> str:
        """Return the name of a model's type: a name already in Pascal case as it is, such as `MinTLSVersion`, and any other in Pascal case, such as `Account` for `account`."""

        return name if name[:1].isupper() and name.isidentifier() else self.pascal(name)

    def camel(self, name: str) -> str:
        """Return a name in camel case, such as `idNumber` for `id_number`."""

        key, parts = self.phrase(name)

        if key and self.casings[key].camel:
            return self.casings[key].camel or ""

        if not parts:
            return name

        first = self.casings.get(parts[0])
        head = first.camel if first and first.camel else parts[0]

        return head + "".join(self.word_pascal(part) for part in parts[1:])

    def snake(self, name: str) -> str:
        """Return a name in snake case."""

        key, parts = self.phrase(name)

        if key and self.casings[key].snake:
            return self.casings[key].snake or ""

        return "_".join(parts)

    def capital(self, name: str) -> str:
        """Return a name as a heading, such as `QA` for `qa`."""

        key, parts = self.phrase(name)

        if key and (self.casings[key].capital or self.casings[key].pascal):
            return self.casings[key].capital or self.casings[key].pascal or ""

        words: list[str] = []

        for part in parts:
            casing = self.casings.get(part)
            words.append((casing.capital if casing else None) or self.word_pascal(part))

        return " ".join(words)

    def screaming(self, name: str) -> str:
        """Return a name in upper snake case, as for environment variables."""

        return "_".join(_words(name)).upper()


# endregion


# region ### OpenAPI spec ###
# region === Constants ===
_HTTP_METHODS = ("get", "put", "post", "delete", "options", "head", "patch", "trace", "query")
"""The HTTP methods an OpenAPI path item can have."""

_PYTHON_CLIENT_MEMBERS = frozenset(
    {
        "auth_headers",
        "base_url",
        "close",
        "copy",
        "custom_auth",
        "default_headers",
        "default_query",
        "delete",
        "get",
        "get_api_list",
        "head",
        "is_closed",
        "max_retries",
        "options",
        "patch",
        "platform_headers",
        "post",
        "put",
        "qs",
        "query",
        "request",
        "timeout",
        "user_agent",
        "with_options",
        "with_raw_response",
        "with_streaming_response",
    }
)
"""The public members of the Python clients, which a client method or top-level resource of the same name would replace."""

_TYPESCRIPT_CLIENT_MEMBERS = frozenset(
    {
        "authHeaders",
        "baseURL",
        "buildBody",
        "buildHeaders",
        "buildRequest",
        "buildURL",
        "buildWebSocketRequest",
        "calculateDefaultRetryTimeoutMillis",
        "constructor",
        "defaultIdempotencyKey",
        "defaultQuery",
        "delete",
        "fetch",
        "fetchOptions",
        "fetchWithTimeout",
        "get",
        "getAPIList",
        "getUserAgent",
        "head",
        "idempotencyHeader",
        "logLevel",
        "logger",
        "makeRequest",
        "makeStatusError",
        "maxRetries",
        "methodRequest",
        "options",
        "patch",
        "post",
        "prepareOptions",
        "prepareRequest",
        "put",
        "query",
        "request",
        "requestAPIList",
        "retryDelay",
        "retryRequest",
        "shouldRetry",
        "stringifyQuery",
        "timeout",
        "validateHeaders",
        "withOptions",
    }
)
"""The members of the TypeScript client's instances, which a client method or top-level resource of the same name would replace."""

_SENT_METHODS = ("get", "post", "put", "patch", "delete", "query", "head", "options")
"""The HTTP methods the SDKs send. TRACE is not among them, as the Fetch standard forbids it."""

_EDITIONS = ("2025-10-08", "2025-10-10", "2026-01-30", "2026-02-23", "2026-05-06")
"""The top-level editions of the config."""

_EDITIONS_OF = {
    "python": ("python.2025-10-08", "python.2025-11-20"),
    "typescript": ("typescript.2025-10-08", "typescript.2025-10-10"),
    "node": ("node.2025-10-08",),
    "openapi": ("openapi.2025-10-08",),
}
"""The editions of each language's settings."""

_ANNOTATIONS = (
    "description",
    "title",
    "deprecated",
    "readOnly",
    "writeOnly",
    "example",
    "examples",
    "default",
    "nullable",
    "x-pristine-sdk-useDefault",
    "x-pristine-sdk-empty-object",
)
"""The keywords that describe a schema without changing what it allows, which a `$ref` can have beside it, and the extensions a parameter passes to its schema, which are placed beside the schema's `$ref`."""

_DOCUMENTING = ("description", "example", "examples")
"""The annotations that only document a schema, which the earlier normalizer takes from the schema a `$ref` reaches before those beside the `$ref`."""

_NOT_CONSTRAINING = (
    *_ANNOTATIONS,
    "$ref",
    "$dynamicRef",
    "$id",
    "$schema",
    "$anchor",
    "$dynamicAnchor",
    "$defs",
    "definitions",
    "$comment",
    "$vocabulary",
    "discriminator",
    "xml",
    "externalDocs",
)
"""The keywords beside a `$ref` that do not constrain the value: the annotations, the identifiers and definitions of JSON Schema, and the OpenAPI keywords that only describe."""

_NAME_MAPS = frozenset(
    (
        "paths",
        "webhooks",
        "schemas",
        "responses",
        "parameters",
        "examples",
        "requestBodies",
        "headers",
        "securitySchemes",
        "links",
        "callbacks",
        "pathItems",
        "content",
        "encoding",
        "variables",
        "properties",
        "patternProperties",
        "dependentSchemas",
        "$defs",
        "definitions",
    )
)
"""The keys of an OpenAPI document whose values map names, in which any key is a name rather than a keyword."""

_SCHEMA_KEYS = frozenset(
    (
        "schema",
        "items",
        "additionalItems",
        "additionalProperties",
        "propertyNames",
        "contains",
        "not",
        "if",
        "then",
        "else",
        "unevaluatedItems",
        "unevaluatedProperties",
        "contentSchema",
    )
)
"""The keys whose value is a single schema: the keywords of a schema that apply one, and the `schema` of a parameter, a header, or a media type."""

_EXTENSION = "x-stainless-"
"""The prefix of the previous vendor's OpenAPI extensions, which real specs use and Pristine SDK honors."""


# endregion


# region === Values and references ===
def _canonical(value: object) -> str:
    """Return a value as JSON with its keys sorted, which is the same text for two values that are equal."""

    return json.dumps(value, sort_keys=True, default=str)


def _json_text(value: object, *, indent: bool = False, default: Callable[[object], object] | None = None) -> str:
    """Return a value as JSON, compact or indented by two spaces. A JSON number may be an integer wider than 64 bits, which `orjson` refuses, so a value that has one is encoded by `json` in the same layout."""

    try:
        return orjson.dumps(value, default=default, option=orjson.OPT_INDENT_2 if indent else 0).decode()

    except orjson.JSONEncodeError:
        return json.dumps(
            value,
            default=default,
            indent=2 if indent else None,
            separators=(",", ": ") if indent else (",", ":"),
            ensure_ascii=False,
        )


def _ext(node: dict[str, object], name: str, default: object = None) -> object:
    """Return an OpenAPI extension of a node, looked up under Pristine SDK's own prefix, or else the previous vendor's."""

    return node.get("x-pristine-sdk-" + name, node.get(_EXTENSION + name, default))


def _deprecation_message(schema: dict[str, object]) -> str | None:
    """Return why a deprecated schema is deprecated, from its `deprecation-message` extension, if it says."""

    return _text(_ext(schema, "deprecation-message")) if schema.get("deprecated") is True else None


def _enum_deprecations(schema: dict[str, object]) -> list[str]:
    """Return a sentence for each deprecated value of an enum schema, from its `enum-deprecations` extension, which lists whether each value of `enum` is deprecated or the reason it is."""

    flags = _ext(schema, "enum-deprecations")
    values = schema.get("enum")

    if not isinstance(flags, list) or not isinstance(values, list):
        return []

    return [
        f"`{value}` is deprecated" + (f": {flag}" if isinstance(flag, str) else ".")
        for value, flag in zip(values, flags, strict=False)
        if flag
    ]


class _Loader(yaml.CSafeLoader):
    """A YAML loader that parses plain values by the YAML 1.2 core schema and keeps the key of every mapping as its text, as JSON has it.

    Design notes:
    - The library parses YAML 1.1, where `yes`, `no`, `on`, and `off` are Booleans, `012` is an octal number, `1_000` is a number, and `2026-11-22` is a date. Under YAML 1.2, which OpenAPI 3.1 names, each of those is text, so `enum: [yes, no]` keeps its two strings.
    - A key such as `200:` or `on:` is the text `"200"` or `"on"`, as an OpenAPI document means it."""

    yaml_implicit_resolvers: dict[str, list[tuple[str, re.Pattern[str]]]] = {}
    """The loader's own implicit resolvers, which start empty so that the library's YAML 1.1 ones do not apply."""


_YAML_INT = re.compile(r"[-+]?[0-9]+\Z|0o[0-7]+\Z|0x[0-9a-fA-F]+\Z")
"""A plain YAML value that is an integer under the YAML 1.2 core schema."""

_YAML_FLOAT = re.compile(
    r"[-+]?(?:\.[0-9]+|[0-9]+(?:\.[0-9]*)?)(?:[eE][-+]?[0-9]+)?\Z|[-+]?\.(?:inf|Inf|INF)\Z|\.(?:nan|NaN|NAN)\Z"
)
"""A plain YAML value that is a floating-point number under the YAML 1.2 core schema."""

_Loader.add_implicit_resolver(
    "tag:yaml.org,2002:bool", re.compile(r"true\Z|True\Z|TRUE\Z|false\Z|False\Z|FALSE\Z"), list("tTfF")
)
_Loader.add_implicit_resolver("tag:yaml.org,2002:null", re.compile(r"null\Z|Null\Z|NULL\Z|~\Z|\Z"), ["n", "N", "~", ""])
_Loader.add_implicit_resolver("tag:yaml.org,2002:int", _YAML_INT, list("-+0123456789"))
_Loader.add_implicit_resolver("tag:yaml.org,2002:float", _YAML_FLOAT, list("-+.0123456789"))
_Loader.add_implicit_resolver("tag:yaml.org,2002:merge", re.compile(r"<<\Z"), ["<"])


def _construct_int(loader: _Loader, node: yaml.ScalarNode) -> int:
    """Build an integer of a YAML document by the YAML 1.2 core schema, where `012` is twelve."""

    text = str(loader.construct_scalar(node))

    if text.startswith("0o"):
        return int(text[2:], 8)

    if text.startswith("0x"):
        return int(text[2:], 16)

    return int(text)


def _construct_float(loader: _Loader, node: yaml.ScalarNode) -> float:
    """Build a floating-point number of a YAML document by the YAML 1.2 core schema."""

    text = str(loader.construct_scalar(node)).lower()

    if text.endswith(".inf"):
        return float(text.replace(".inf", "inf"))

    if text == ".nan":
        return float("nan")

    return float(text)


def _construct_mapping(loader: _Loader, node: yaml.MappingNode) -> dict[object, object]:
    """Build a mapping of a YAML document with each scalar key as its text. A mapping that has a key twice is an error, as YAML and JSON documents of OpenAPI need unique keys, though a key the mapping sets itself replaces one a `<<` merges in."""

    seen: set[str] = set()

    for key, _ in node.value:
        if isinstance(key, yaml.ScalarNode) and key.tag != "tag:yaml.org,2002:merge":
            if key.value in seen:
                raise yaml.constructor.ConstructorError(
                    "while parsing a mapping", node.start_mark, f"found the key {key.value!r} twice", key.start_mark
                )

            seen.add(key.value)

    loader.flatten_mapping(node)

    return {
        key.value if isinstance(key, yaml.ScalarNode) else loader.construct_object(key): loader.construct_object(value)
        for key, value in node.value
    }


def _json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Build an object of a JSON document, which is an error where it has a key twice."""

    built = dict(pairs)

    if len(built) < len(pairs):
        raise ValueError("A JSON object has a key twice.")

    return built


def _json_constant(name: str) -> float:
    """Refuse `NaN`, `Infinity`, and `-Infinity`, which JSON does not have."""

    raise ValueError(f"JSON has no value {name}.")


_Loader.add_constructor("tag:yaml.org,2002:map", _construct_mapping)
_Loader.add_constructor("tag:yaml.org,2002:int", _construct_int)
_Loader.add_constructor("tag:yaml.org,2002:float", _construct_float)


def _load(data: bytes, *, code: str = "OpenAPISpecFatalError") -> dict[str, object]:
    """Parse an OpenAPI spec or config, in YAML or JSON, and stop the run with the type `code` where it cannot be parsed as a mapping."""

    try:
        loaded = yaml.load(data, Loader=_Loader)

    except yaml.YAMLError as error:
        # JSON allows characters in a string that YAML does not, such as DEL and the C1 controls, so a document YAML cannot parse is parsed as JSON, where a key that appears twice is an error too.
        try:
            loaded = json.loads(data, object_pairs_hook=_json_object, parse_constant=_json_constant)

        except ValueError:
            raise _SpecError(code, f"The document is not valid YAML or JSON: {error}", level="fatal") from error

    if not isinstance(loaded, dict):
        raise _SpecError(code, "The document is not a mapping.", level="fatal")

    return loaded


def _scheme_kind(scheme: dict[str, object]) -> tuple[str, str]:
    """Return the type and the HTTP scheme name of a security scheme, in lowercase, as `http` and `bearer` where it has none or they are empty. A scheme of another type gets `bearer` too, as its scheme name has meaning only for an `http` scheme."""

    return str(scheme.get("type") or "http").lower(), str(scheme.get("scheme") or "bearer").lower()


def _is_sent(scheme: dict[str, object]) -> bool:
    """Return whether the SDKs can send a security scheme's credentials: API keys, OAuth and OpenID Connect tokens, and HTTP bearer, basic, and digest credentials. A TLS client certificate is not part of a request, and another HTTP scheme has no form they know."""

    scheme_type, http_scheme = _scheme_kind(scheme)

    return scheme_type in ("apikey", "oauth2", "openidconnect") or (
        scheme_type == "http" and http_scheme in ("bearer", "basic", "digest")
    )


def _media_type(media: str) -> str:
    """Return a media type in lowercase and without its parameters, as `text/event-stream` for `Text/Event-Stream; charset=utf-8`, as a type and subtype are the same in any case."""

    return media.split(";")[0].strip().lower()


def _is_json(media: str) -> bool:
    """Return whether a media type is JSON: one whose subtype is `json` or `x-json`, or ends in `+json`, as `application/problem+json` does. A type of one JSON value a line, such as `application/x-ndjson`, is not JSON."""

    subtype = _media_type(media).rpartition("/")[2]

    return subtype in ("json", "x-json") or subtype.endswith("+json")


def _parsed_media_key(content: dict[str, object]) -> str:
    """Return the key of the media type a method parses of a response's content."""

    # A media type is compared without its parameters and in lowercase, and the document's own key finds its entry. A stream comes last, as a method streams only where its response is only a stream or its config says so. `application/json` comes first, then another JSON type, then any other type that is not a stream, as a false key sorts before a true one.
    return min(
        content,
        key=lambda key: (
            _media_type(key) != "application/json",
            not _is_json(key),
            _media_type(key) == "text/event-stream" or _media_type(key) in _JSONL_MEDIA,
        ),
    )


def _mapping(value: object) -> dict[str, object]:
    """Return a value parsed from a YAML or JSON document as a mapping, or an empty mapping where the value is absent. A value of another type is an error."""

    if value is None:
        return {}

    if not isinstance(value, dict):
        raise ValueError(f"The OpenAPI document or config has {value!r:.80} where it needs a mapping.")

    return value


def _array(value: object) -> list[object]:
    """Return a value parsed from a YAML or JSON document as a list, or an empty list where the value is absent. A value of another type is an error."""

    if value is None:
        return []

    if not isinstance(value, list):
        raise ValueError(f"The OpenAPI document or config has {value!r:.80} where it needs a list.")

    return value


def _mappings(value: object) -> dict[str, dict[str, object]]:
    """Return a value parsed from a YAML or JSON document as a mapping of mappings, such as a schema's `properties`. A Boolean schema becomes the mapping it stands for: `true` the empty schema, and `false` the schema `{"not": {}}`."""

    mappings: dict[str, dict[str, object]] = {}

    for key, item in _mapping(value).items():
        if item is True:
            mappings[str(key)] = {}

        elif item is False:
            mappings[str(key)] = {"not": {}}

        else:
            mappings[str(key)] = _mapping(item)

    return mappings


def _strings(value: object) -> list[str]:
    """Return a value parsed from a YAML or JSON document as a list of strings, such as a schema's `required`, or an empty list where the value is absent. A value of another type is an error."""

    items = _array(value)

    if not all(isinstance(item, str) for item in items):
        raise ValueError(f"The OpenAPI document or config has {value!r:.80} where it needs a list of strings.")

    return [str(item) for item in items]


def _text(value: object) -> str | None:
    """Return a value parsed from a YAML or JSON document as a string, or `None` where the value is absent. A value of another type is an error."""

    if value is not None and not isinstance(value, str):
        raise ValueError(f"The OpenAPI document or config has {value!r:.80} where it needs a string.")

    return value


def _header_value(value: object) -> str:
    """Return the value of a header that the config provides, with a Boolean as `true` or `false`, as YAML and JSON spell it. A value that is not text, a number, or a Boolean, such as `null`, is an error."""

    if not isinstance(value, str | int | float):
        raise ValueError(f"The config has the header value {value!r:.80}, where it needs text.")

    return str(value).lower() if isinstance(value, bool) else str(value)


def _sent_text(value: object) -> str:
    """Return the text the SDKs send for a value of a header parameter, as their `header_text` and `headerText` produce it.

    `None` is empty, a Boolean is in lowercase, an integer is in full, as Python formats it and as TypeScript's `String` does below 10 to the 21, and a float is as JavaScript formats it. The items of a list, and the keys and values of a mapping, are joined by commas. For a query parameter it is used only to check whether it is empty, which is all the mock server checks of one."""

    if value is None:
        return ""

    if isinstance(value, bool):
        return str(value).lower()

    # The shortest text that parses back as the number, without an exponent from 1e-6 to 1e21, and JavaScript's names for the numbers that have them.
    if isinstance(value, float):
        named = {"nan": "NaN", "inf": "Infinity", "-inf": "-Infinity", "0.0": "0", "-0.0": "0"}
        text = repr(value)

        if text in named:
            return named[text]

        if "e" in text and 1e-6 <= abs(value) < 1e21:
            text = f"{Decimal(text):f}"

        return text.removesuffix(".0").replace("e-0", "e-").replace("e+0", "e+")

    if isinstance(value, (list, tuple)):
        return ",".join(_sent_text(item) for item in cast(list[object], value))

    if isinstance(value, dict):
        return ",".join(f"{_sent_text(key)},{_sent_text(item)}" for key, item in value.items())

    return str(value)


def _set_header(headers: dict[str, str], name: str, value: str, *, replace: bool) -> None:
    """Set a header in a mapping of headers whose names are compared without regard to case: in place of any of the same name where `replace` is true, and otherwise only where there is none. A header of the same spelling keeps its place."""

    same = [key for key in headers if key.lower() == name.lower()]

    if same and not replace:
        return

    for key in same:
        if key != name:
            del headers[key]

    headers[name] = value


def _refuse_helper_clashes(
    socket: str, namespace: tuple[str, ...], members: list[str], *, cls: str, named: dict[str, tuple[str, ...]]
) -> None:
    """Refuse a namespace of a websocket's client events whose helper class has the name of another namespace's, or whose events and inner namespaces share a name. `named` has the classes named so far, and gains this one."""

    where = ".".join(namespace) or "the top level"

    if named.setdefault(cls, namespace) != namespace:
        raise _SpecError(
            "Model/GeneratedNameClash",
            f"The client events of the websocket {socket} under {'.'.join(named[cls]) or 'the top level'} and {where} would have the same helper class {cls}.",
        )

    seen: set[str] = set()

    for member in members:
        if member in seen:
            raise _SpecError(
                "Model/GeneratedNameClash",
                f"The client events of the websocket {socket} under {where} would have two helpers named {member}.",
            )

        seen.add(member)


def _pointer_get(document: object, pointer: str) -> object:
    """Return the node a JSON pointer such as `#/components/schemas/Account` points to."""

    node = document

    for part in pointer.removeprefix("#").split("/")[1:]:
        part = part.replace("~1", "/").replace("~0", "~")

        if isinstance(node, list) and part.isdigit() and int(part) < len(node):
            node = node[int(part)]

        elif isinstance(node, dict) and part in node:
            node = node[part]

        else:
            raise _SpecError("OAS/ReferenceNotFound", f"The OpenAPI document has nothing at {pointer}.")

    return node


def _reference(document: object, item: dict[str, object]) -> str:
    """Return the JSON pointer of a `$ref`, which must point within the OpenAPI document. A reference may percent-encode its characters, as a URI does, which is undone where the reference as it is points nowhere."""

    ref = str(item["$ref"])

    if not ref.startswith("#"):
        raise _SpecError(
            "Schema/ExternalReference",
            f"The reference {ref} points outside the OpenAPI document, which Pristine SDK loads alone; bundle the document first.",
        )

    if "%" not in ref:
        return ref

    try:
        _pointer_get(document, ref)

    except ValueError:
        return urllib.parse.unquote(ref)

    return ref


_URI = re.compile(r"(?:([^:/?#]+):)?(?://([^/?#]*))?([^?#]*)(?:\?([^#]*))?(?:#(.*))?", re.DOTALL)
"""The parts of a URI reference: its scheme, authority, path, query, and fragment, as RFC 3986 parses one."""


def _resolved_uri(base: str, ref: str) -> str:
    """Return a URI reference resolved against a base URI, as RFC 3986 resolves it, for a base of any scheme, such as `urn:`."""

    scheme, authority, path, query, fragment = cast(re.Match[str], _URI.fullmatch(ref)).groups()
    base_scheme, base_authority, base_path, base_query, _ = cast(re.Match[str], _URI.fullmatch(base)).groups()

    if scheme is not None or authority is not None:
        path = _without_dot_segments(path)

    elif not path:
        path = base_path
        query = query if query is not None else base_query

    elif path.startswith("/"):
        path = _without_dot_segments(path)

    else:
        # A relative path replaces the last segment of the base's path, and is under the root where the base has an authority and no path.
        merged = (
            "/" + path if base_authority is not None and not base_path else base_path[: base_path.rfind("/") + 1] + path
        )
        path = _without_dot_segments(merged)

    if scheme is None:
        scheme = base_scheme
        authority = authority if authority is not None else base_authority

    return (
        (f"{scheme}:" if scheme is not None else "")
        + (f"//{authority}" if authority is not None else "")
        + path
        + (f"?{query}" if query is not None else "")
        + (f"#{fragment}" if fragment is not None else "")
    )


def _without_dot_segments(path: str) -> str:
    """Return a URI's path without its `.` and `..` segments, as RFC 3986 removes them: a `..` removes the segment before it, and either one last leaves the path ending in `/`."""

    absolute = path.startswith("/")
    segments = path.split("/")[1:] if absolute else path.split("/")
    kept: list[str] = []

    for index, segment in enumerate(segments):
        if segment == "..":
            if kept:
                kept.pop()

        elif segment != ".":
            kept.append(segment)

        if segment in (".", "..") and index == len(segments) - 1:
            kept.append("")

    return ("/" if absolute else "") + "/".join(kept)


def _pointer_join(pointer: str, *parts: str | int) -> str:
    """Return a JSON pointer extended by the provided parts, escaping each."""

    return pointer + "".join("/" + str(part).replace("~", "~0").replace("/", "~1") for part in parts)


def _pointer_uri(pointer: str) -> str:
    """Return a JSON pointer such as `#/components/schemas/Account` as a URI fragment, as RFC 3986 has one, with each `%` and each character a fragment does not allow percent-encoded."""

    return "#" + urllib.parse.quote(pointer.removeprefix("#"), safe="/?:@!$&'()*+,;=")


def _reaches(spec: _Spec, schema: object, *, pointer: str, targets: set[str]) -> bool:
    """Return whether a schema, found at a JSON pointer, is one of the schemas at `targets` or reaches one through its `$ref`s or `$dynamicRef`s. A reference that points nowhere reaches none, as it is reported where the schema is parsed."""

    num_hops = 0

    while pointer not in targets:
        if not isinstance(schema, dict) or not ("$ref" in schema or "$dynamicRef" in schema) or num_hops > 64:
            return False

        try:
            pointer = spec.referenced(str(schema.get("$ref", schema.get("$dynamicRef"))), pointer)
            schema = _pointer_get(spec.document, pointer)

        except _SpecError:
            return False

        num_hops += 1

    return True


# endregion


# region === Mock server and example values ===
# NOTE(assume): `re` parses regular expressions with `re._parser`, which has no type stubs, so it is imported by name. Python 3.12 to 3.14 have it.
_regex = importlib.import_module("re._parser")


# region --- Mock server values ---
def _cyclic(edges: dict[str, list[_Node]]) -> set[str]:
    """Return the JSON pointers of the schemas that reach themselves, where `edges` names the schemas each schema leads to."""

    # Tarjan's algorithm, with an explicit stack of each schema and the index of the next schema it leads to.
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    open_: list[str] = []
    opened: set[str] = set()
    cyclic: set[str] = set()

    for root in edges:
        if root in index:
            continue

        work = [(root, 0)]

        while work:
            pointer, child = work.pop()
            targets = edges.get(pointer, [])

            if child == 0:
                index[pointer] = low[pointer] = len(index)
                open_.append(pointer)
                opened.add(pointer)

            if child < len(targets):
                work.append((pointer, child + 1))
                target = targets[child].pointer

                if target not in index:
                    work.append((target, 0))

                elif target in opened:
                    low[pointer] = min(low[pointer], index[target])

                continue

            if low[pointer] == index[pointer]:
                component: list[str] = []

                while not component or component[-1] != pointer:
                    component.append(open_.pop())
                    opened.discard(component[-1])

                if len(component) > 1 or any(target.pointer == pointer for target in targets):
                    cyclic.update(component)

            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[pointer])

    return cyclic


def _stub_invalid(schema: dict[str, object]) -> bool:
    """Return whether a schema may disallow what the mock server puts where it meets the schema inside itself: an empty object for an object schema, an empty array for an array schema, and nothing for any other schema."""

    types = schema.get("type")
    json_type = types

    if isinstance(types, list):
        json_type = types[0] if types else None

    # A schema without a type has the type its keywords imply, in the mock server's order.
    if json_type is None:
        json_type = next((name for keys, name in _MOCK_IMPLIED if any(key in schema for key in keys)), None)

    if json_type == "object":
        return (
            bool(_array(schema.get("required")))
            or _positive(schema.get("minProperties"))
            or any(key in schema for key in ("allOf", "oneOf", "anyOf"))
        )

    if json_type == "array":
        return _positive(schema.get("minItems")) or any(key in schema for key in ("allOf", "oneOf", "anyOf"))

    return True


_MOCK_STRINGS = {
    "email": "user@example.com",
    "idn-email": "пользователь@пример.ру",
    "date-time": "2019-08-24T14:15:22Z",
    "date": "2019-08-24",
    "time": "14:15:22Z",
    "ipv4": "192.168.0.1",
    "ipv6": "2001:0db8:85a3:0000:0000:8a2e:0370:7334",
    "hostname": "example.com",
    "idn-hostname": "пример.ру",
    "iri": "http://пример.ру",
    "iri-reference": "../словарь",
    "uri": "http://example.com",
    "uri-reference": "../dictionary",
    "uri-template": "http://example.com/{endpoint}",
    "uuid": "00000000-0000-4000-8000-000000000000",
    "json-pointer": "/json/pointer",
    "relative-json-pointer": "1/relative/json/pointer",
    "regex": "/regex/",
}
"""The string the mock server makes for a schema of each format whose string does not depend on its length. For a UUID, which the mock server makes from the name of its property, it is one UUID."""


def _mock_taken(schema: dict[str, object]) -> list[object]:
    """Return, in a list, the value the mock server takes from a schema that has no `allOf`, `oneOf`, or `anyOf`, or an empty list where it makes one from the schema's type. It takes the schema's default, constant, first enum value, example, `x-example`, or first of its `examples`, in that order."""

    values = [schema[key] for key in ("default", "const") if key in schema]

    if _array(schema.get("enum")):
        values.append(cast(list[object], schema["enum"])[0])

    values += [schema[key] for key in ("example", "x-example") if key in schema]

    if _array(schema.get("examples")):
        values.append(cast(list[object], schema["examples"])[0])

    return values[:1]


def _mock_scalar(spec: _Spec, node: _Node, *, depth: int = 0) -> object:
    """Return the value the mock server makes for a schema of values that are neither objects nor arrays, or `None` where it makes none or the schema goes too deep.

    For an `allOf`, the value is that of the last part that makes one, each part taking the type of those before it, after the value of the schema's other keywords. For a `oneOf` or `anyOf`, it is the value of the first variant. Otherwise it is the value `_mock_taken` returns, or else a value of its type."""

    schema = node.schema
    types = schema.get("type")
    kind = types

    if isinstance(types, list):
        kind = types[0] if types else None

    if depth > 32:
        return None

    if _array(schema.get("allOf")):
        value = _mock_scalar(
            spec,
            _Node(schema={key: item for key, item in schema.items() if key != "allOf"}, pointer=node.pointer),
            depth=depth + 1,
        )

        for index, part in enumerate(_array(schema["allOf"])):
            child = spec.node(part, _pointer_join(node.pointer, "allOf", index))
            typed = child.schema if "type" in child.schema or kind is None else {"type": kind} | child.schema
            made = _mock_scalar(spec, _Node(schema=typed, pointer=child.pointer), depth=depth + 1)
            value = made if made is not None else value
            kind = kind or typed.get("type")

        return value

    first = next((_array(schema[key])[0] for key in ("oneOf", "anyOf") if _array(schema.get(key))), None)

    if first is not None:
        return _mock_scalar(
            spec,
            spec.node(first, _pointer_join(node.pointer, "oneOf" if "oneOf" in schema else "anyOf", 0)),
            depth=depth + 1,
        )

    taken = _mock_taken(schema)

    if taken:
        return taken[0]

    if kind == "string":
        return _mock_string(schema)

    # A bound of OpenAPI 3.0 that is `true` is taken as the number 1, as JavaScript adds it.
    if kind in ("integer", "number"):
        low, high = schema.get("exclusiveMinimum"), schema.get("exclusiveMaximum")

        if isinstance(schema.get("minimum"), (int, float)):
            return schema["minimum"]

        if isinstance(low, (int, float)):
            return (low + 1 + high - 1) / 2 if isinstance(high, (int, float)) and low + 1 == high else low + 1

        if isinstance(high, (int, float)):
            return high - 1

        return schema["maximum"] if isinstance(schema.get("maximum"), (int, float)) else 0

    return True if kind == "boolean" else None


def _mock_string(schema: dict[str, object]) -> str:
    """Return the string the mock server makes for a schema of strings: the string of its `format`, or `pa$$word` for a password, or else `string`. A password or `string` is lengthened to `minLength`, and `string` is cut to `maxLength`."""

    string_format = schema.get("format")
    min_length = schema.get("minLength")
    least = int(min_length) if isinstance(min_length, (int, float)) and math.isfinite(min_length) else 0
    most = schema.get("maxLength")

    if isinstance(string_format, str) and string_format in _MOCK_STRINGS:
        return _MOCK_STRINGS[string_format]

    # A longer password has an underscore and then as many of the characters of a password as it needs.
    if string_format == "password" and least > 8:
        symbols = "qwerty!@#$%^123456"
        filler = (symbols * ((least - 9) // len(symbols) + 1))[: least - 9]

        return f"pa$$word_{filler}"

    if string_format == "password":
        return "pa$$word"

    text = ("string" * (least // 6 + 1))[:least] if least > 6 else "string"

    return text[: max(int(most), 0)] if isinstance(most, (int, float)) and most and len(text) > most else text


def _mock_fields(spec: _Spec, node: _Node, *, depth: int = 0) -> dict[str, tuple[list[_Node], _Node]]:
    """Return, for each property the mock server makes for an object schema, the schemas that provide it in the order the mock server makes them, and the schema the SDKs type it by. A value the last makes replaces those before it where it is neither an object nor an array.

    A schema with an `allOf` provides its other keywords' properties, then those of each part in turn, and a `oneOf` or `anyOf` those of its first variant. Any other schema provides its own `properties`, or none where the mock server takes whole a value that `_mock_taken` returns.

    The SDKs type a property by the last schema to provide it, except where `_merge_all_of` distributes a union part over the other parts of an `allOf`, as the union's variant then provides its schema last."""

    schema = node.schema

    if depth > 32:
        return {}

    if _array(schema.get("allOf")):
        fields = _mock_fields(
            spec,
            _Node(schema={key: item for key, item in schema.items() if key != "allOf"}, pointer=node.pointer),
            depth=depth + 1,
        )
        parts = [
            spec.node(part, _pointer_join(node.pointer, "allOf", index))
            for index, part in enumerate(_array(schema["allOf"]))
        ]
        distributed = _merge_all_of(spec, node) is not node
        lifted: set[str] = set()

        # Each union part that is distributed provides its variant after the other parts, in turn.
        for part in parts:
            union = distributed and ("oneOf" in part.schema or "anyOf" in part.schema)

            for name, (places, typed) in _mock_fields(spec, part, depth=depth + 1).items():
                known, kept = fields.get(name, ([], typed))
                fields[name] = (known + places, typed if union or name not in lifted else kept)

                if union:
                    lifted.add(name)

        return fields

    first = next((key for key in ("oneOf", "anyOf") if _array(schema.get(key))), None)

    if first is not None:
        return _mock_fields(
            spec, spec.node(_array(schema[first])[0], _pointer_join(node.pointer, first, 0)), depth=depth + 1
        )

    if _mock_taken(schema):
        return {}

    places = {
        name: spec.node(prop, _pointer_join(node.pointer, "properties", name))
        for name, prop in _mapping(schema.get("properties")).items()
        if isinstance(prop, dict)
    }

    return {name: ([place], place) for name, place in places.items()}


# endregion


# region --- Mock server bodies ---
class _MockUnknownError(Exception):
    """The mock server makes a body that `_MockBody` does not know, such as one with a `$dynamicRef`."""


class _MockEntry(msgspec.Struct):
    """Where the mock server first met a schema, on the way to the schema it is making."""

    place: str
    """The JSON pointer of the place below the schema of the response where it met the schema."""

    target: str
    """The JSON pointer of the schema in the document."""

    path: dict[str, _MockEntry]
    """Where it first met each schema around that place, by the JSON pointer of the schema."""


_MOCK_NOTHING = object()
"""What the mock server makes for a schema it makes no value for, which JSON leaves out of an object and encodes as null in an array."""


class _MockBody:
    """The body the mock server makes from the schema of a response, made in the steps the mock server takes.

    The mock server loads the document with each `$ref` replaced by what it points to, and reaches a place through the `$ref` of each object on the way to it. In the document `served_document` makes, no `$ref` has keywords beside it. It takes each schema as `_mock_converted` rewrites it, except in a document that names its JSON Schema dialect, where it takes an `example` before anything else.

    Of an `allOf`, it merges the objects that the other keywords and then each part make, and otherwise keeps the last value a part makes. Of a `oneOf` or `anyOf`, it makes the first variant, without the keywords beside it, and of an `if` with a `then`, it makes their merge, without the keywords beside them.

    Otherwise it takes the schema's `default`, `const`, first of its `enum`, or first of its `examples`, or makes a value of its first type, or of the type its keywords imply. An object has each of its properties and two extra properties, and an array has its least number of items, and at least one.

    Implementation notes:
    - The mock server loads the document with each schema inside itself replaced by a `$ref` to the place it first met that schema, on the way from the top of the document. Where it meets such a `$ref`, it makes the schema at that place once more, as the document has it, without the converter's changes, and makes the `$ref` met again inside it as it makes a schema it meets again.
    - The mock server pushes each schema it starts to make onto a stack. It makes a schema it meets again while that schema is on the stack as an empty object for an object schema, an empty array for an array schema, and as nothing otherwise. It pops the schema it pushed last as it finishes each schema inside an object or an array, and no other, so that a schema it has finished can stay on the stack.
    - Deeper than fifteen objects and arrays, it makes a schema as it makes a schema it meets again.
    - Nothing leaves a property out of an object, is null in an array, and is passed over by an `allOf`."""

    def __init__(self, spec: _Spec, document: dict[str, object]) -> None:
        self.spec = spec
        """The parsed document, which says where each `$ref` points."""

        self.document = document
        """The document the mock server loads."""

        self.converts = not isinstance(document.get("jsonSchemaDialect"), str)
        """Whether the mock server takes each schema of the response as `_mock_converted` rewrites it."""

        self.raw = False
        """Whether the mock server is making a schema again, as the document has it."""

        self.order: list[object] = []
        """The schemas on the mock server's stack, in the order it pushed them: the place of each, or a new object for one it makes anew."""

        self.num_pushed: Counter[object] = Counter()
        """How many times each schema of `order` is on the mock server's stack."""

        self.path: dict[str, _MockEntry] = {}
        """Where the mock server first met each schema around the schema being made, by the JSON pointer of the schema."""

        self.again: set[str] = set()
        """The places of the schemas the mock server is making once more."""

        self.num_remaining = 2500
        """How many more schemas the mock server makes, and one more, before it fails."""

    # region ~~~ Making a schema ~~~
    def answer(self, at: str) -> object:
        """Return the body the mock server makes for the schema at the JSON pointer `at`, before any `$ref` there is followed, as the SDK receives it, or raise `_MockUnknownError`."""

        try:
            at, raw = self.located(at)
            made = self.make(raw, at, depth=None, place="")[0]

        except _SpecError as error:
            raise _MockUnknownError from error

        if made is _MOCK_NOTHING:
            raise _MockUnknownError

        return _mock_json(made)

    def make(
        self, raw: object, at: str, *, depth: int | None, place: str, fresh: bool = False
    ) -> tuple[object, str | None]:
        """Return the value the mock server makes for a schema found at the JSON pointer `at`, and the type it makes it as, or `None` where it names none.

        `depth` is how deep inside objects and arrays the mock server counts the schema, or `None` where it does not count it. `place` is where the mock server finds the schema, as the JSON pointer of its place below the schema of the response. `fresh` says that the mock server makes the schema anew, as resolved and converted already, rather than taking it from the document."""

        self.num_remaining -= 1

        if not self.num_remaining or not isinstance(raw, (dict, bool)):
            raise _MockUnknownError

        if fresh and isinstance(raw, dict):
            self.push(object())

            return self.made(raw, at, depth=depth, place=place)

        schema, target = self.dereferenced(raw, at)

        # The mock server pushes a Boolean schema by its value, so that every `true` is the same schema, and so is every `false`. It makes no value of a type for one.
        if isinstance(schema, bool):
            if self.num_pushed["boolean", schema]:
                return _MOCK_NOTHING, None

            self.push(("boolean", schema))
            self.pop(depth)

            return None, None

        first = self.path.get(target)

        # The converter copies the schema of the response, and the schemas inside it, except in a document that names its dialect.
        token = ("raw" if self.raw or not self.converts and place else "converted", place)

        if self.num_pushed[token]:
            return _mock_stub({} if first is not None else self.effective(schema)), None

        self.push(token)

        if first is not None:
            made = self.repeated(first, depth=depth)
            self.pop(depth)

            return made

        self.path[target] = _MockEntry(place=place, target=target, path=dict(self.path))
        made = self.made(self.effective(schema), target, depth=depth, place=place)
        del self.path[target]

        return made

    def effective(self, schema: dict[str, object]) -> dict[str, object]:
        """Return the schema the mock server works from: the schema as `_mock_converted` rewrites it, except where it takes the document as it is."""

        return _mock_converted(schema) if self.converts and not self.raw else schema

    def push(self, token: object) -> None:
        """Push a schema the mock server starts to make onto its stack."""

        self.order.append(token)
        self.num_pushed[token] += 1

    def repeated(self, first: _MockEntry, *, depth: int | None) -> tuple[object, str | None]:
        """Return the value and type the mock server makes for a `$ref` to a schema it first met at a place around it. It makes the schema once more, as the document has it. Where it is making that schema once more already, it makes an empty object or array, or nothing, with no type."""

        # Deep inside objects and arrays, the mock server makes an empty object or array, or nothing, by the `$ref` there, which makes nothing.
        if depth is not None and depth > 15:
            return _MOCK_NOTHING, None

        raw = _pointer_get(self.document, first.target)

        if first.place in self.again:
            return _mock_stub(cast("dict[str, object]", raw)), None

        saved = self.path, self.raw
        self.path, self.raw = dict(first.path), True
        self.again.add(first.place)
        made = self.make(raw, first.target, depth=depth, place=first.place)
        self.again.discard(first.place)
        self.path, self.raw = saved

        return made

    def located(self, at: str) -> tuple[str, object]:
        """Return the place the JSON pointer `at` reaches as the mock server reaches it, through the `$ref` of each object on the way: its JSON pointer with no `$ref` on the way, and the value there."""

        parts = at.removeprefix("#").split("/")[1:]
        pointer, node, index, num_hops = "#", cast(object, self.document), 0, 0

        while index < len(parts):
            ref = node.get("$ref") if isinstance(node, dict) else None

            # The place a `$ref` on the way points to takes the place of the parts that led to it.
            if isinstance(ref, str):
                num_hops += 1

                if num_hops > 64:
                    raise _MockUnknownError

                parts = self.spec.referenced(ref, pointer).removeprefix("#").split("/")[1:] + parts[index:]
                pointer, node, index = "#", self.document, 0

                continue

            pointer = f"{pointer}/{parts[index]}"
            node = _pointer_get(node, "#/" + parts[index])
            index += 1

        return pointer, node

    def followed(self, raw: object, at: str) -> tuple[str, object]:
        """Return the value that the `$ref`s of a value, found at the JSON pointer `at`, lead to, and its JSON pointer, or the value and `at` where it has no `$ref`."""

        seen: set[str] = set()

        while isinstance(raw, dict) and ("$ref" in raw or "$dynamicRef" in raw):
            ref = raw.get("$ref")

            # `served_document` leaves no `$ref` with keywords beside it, which the mock server would resolve by the order it loads the document in.
            if "$dynamicRef" in raw or not isinstance(ref, str) or len(raw) > 1:
                raise _MockUnknownError

            at, raw = self.located(self.spec.referenced(ref, at))

            # A `$ref` that leads back to itself through other `$ref`s points to nothing.
            if at in seen:
                raise _MockUnknownError

            seen.add(at)

        return at, raw

    def dereferenced(self, raw: object, at: str) -> tuple[dict[str, object] | bool, str]:
        """Return a schema found at the JSON pointer `at` as the mock server resolves it: the schema its `$ref`s lead to, and the JSON pointer of that schema."""

        if isinstance(raw, bool):
            return raw, at

        # A schema made from a merge, such as of an `if` and a `then`, and those inside it, are at no place of the document, so their pointers are kept as they are.
        try:
            at = self.located(at)[0]

        except _SpecError:
            pass

        target, schema = self.followed(raw, at)

        if isinstance(schema, bool):
            return schema, target

        if not isinstance(schema, dict):
            raise _MockUnknownError

        return cast("dict[str, object]", schema), target

    def reached(self, raw: object, at: str) -> object:
        """Return a value found at the JSON pointer `at` as the mock server resolves it: the value its `$ref`s lead to, or the value itself where it has none."""

        return self.followed(raw, at)[1]

    def aligned(self, first: object, second: object, at: str, *, depth: int = 0) -> tuple[object, object]:
        """Return two values of the document as the mock server merges them, with each `$ref` replaced by what it points to wherever `_mock_merged` merges a value of the one into a value of the other."""

        first, second = self.reached(first, at), self.reached(second, at)

        if depth > 32:
            raise _MockUnknownError

        if not isinstance(first, (dict, list)) or not isinstance(second, (dict, list)):
            return first, second

        # An array's keys are its indices.
        keys = [str(index) for index in range(len(first))] if isinstance(first, list) else list(first)
        first_entries = dict(zip(keys, first, strict=True)) if isinstance(first, list) else dict(first)
        other = {str(index): item for index, item in enumerate(second)} if isinstance(second, list) else dict(second)

        for key in first_entries.keys() & other.keys():
            first_entries[key], other[key] = self.aligned(first_entries[key], other[key], at, depth=depth + 1)

        return (
            list(first_entries.values()) if isinstance(first, list) else first_entries,
            list(other.values()) if isinstance(second, list) else other,
        )

    def made(self, schema: dict[str, object], at: str, *, depth: int | None, place: str) -> tuple[object, str | None]:
        """Return the value and type the mock server makes for a schema it has resolved, found at the JSON pointer `at` and at `place` below the schema of the response."""

        # Deep inside objects and arrays, the mock server makes an empty object or array, or nothing.
        if depth is not None and depth > 15:
            self.pop(depth)

            return _mock_stub(schema), None

        if not (self.converts and not self.raw) and "example" in schema:
            self.pop(depth)

            if "type" not in schema:
                raise _MockUnknownError

            return schema["example"], _mock_kind(schema["type"])

        if "allOf" in schema:
            return self.merged(schema, at, depth=depth, place=place)

        for key in ("oneOf", "anyOf"):
            variants = schema.get(key, [])

            if not isinstance(variants, list):
                raise _MockUnknownError

            if variants:
                self.pop(depth)

                return self.make(
                    variants[0], _pointer_join(at, key, 0), depth=depth, place=_pointer_join(place, key, 0)
                )

        # The mock server makes the merge of `if` and `then`, which the converter leaves as the document has them, in place of the schema with them, which stays on its stack. It takes each as true or false as JavaScript does.
        condition, then = self.reached(schema.get("if"), at), self.reached(schema.get("then"), at)

        if _js_true(condition) and _js_true(then):
            if not isinstance(condition, (dict, bool)) or not isinstance(then, (dict, bool)):
                raise _MockUnknownError

            # A Boolean schema has no keys to merge.
            condition, then = self.aligned(
                condition if isinstance(condition, dict) else {}, then if isinstance(then, dict) else {}, at
            )
            saved, self.raw = self.raw, True
            made = self.make(
                _mock_merged(cast("list[dict[str, object] | list[object]]", [condition, then])),
                at,
                depth=depth,
                place=_pointer_join(place, "if"),
                fresh=True,
            )
            self.raw = saved

            return made

        if any(key in schema and not isinstance(schema[key], list) for key in ("enum", "examples")):
            raise _MockUnknownError

        taken = [schema[key] for key in ("default", "const") if key in schema]
        taken += [cast("list[object]", schema[key])[0] for key in ("enum", "examples") if schema.get(key)]

        if taken:
            self.pop(depth)

            return taken[0], None

        types = schema.get("type")
        kind = _mock_kind(types[0] if isinstance(types, list) and types else types)

        if "type" not in schema:
            kind = next((name for keys, name in _MOCK_IMPLIED if any(key in schema for key in keys)), None)

        if kind == "object":
            value: object = self.object(schema, at, depth=(depth or 1) + 1, place=place)

        elif kind == "array":
            value = self.array(schema, at, depth=(depth or 1) + 1, place=place)

        elif kind in ("integer", "number") and any(
            key in schema and not isinstance(schema[key], (int, float))
            for key in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum")
        ):
            raise _MockUnknownError

        else:
            value = (
                _mock_scalar(self.spec, _Node(schema=schema | {"type": kind}, pointer=at))
                if kind in ("string", "integer", "number", "boolean")
                else None
            )

        self.pop(depth)

        return value, kind

    def pop(self, depth: int | None) -> None:
        """Pop the schema the mock server pushed last, where it counts the depth of the schema it finishes."""

        if depth is not None:
            self.num_pushed[self.order.pop()] -= 1

    # endregion

    # region ~~~ Merges, objects, and arrays ~~~
    def merged(self, schema: dict[str, object], at: str, *, depth: int | None, place: str) -> tuple[object, str | None]:
        """Return the value and type the mock server makes for a schema with an `allOf`. Each part, as resolved, takes the type made before it where it names none, even where that is null, and the last type a part makes is the type of the whole."""

        parts = schema["allOf"]

        if not isinstance(parts, list):
            raise _MockUnknownError

        self.pop(depth)
        value, kind = self.make(
            {key: item for key, item in schema.items() if key != "allOf"}, at, depth=None, place=place, fresh=True
        )
        made: list[object] = []

        for index, raw in enumerate(cast("list[object]", parts)):
            part_schema, target = self.dereferenced(raw, _pointer_join(at, "allOf", index))

            # The mock server spreads each part over the type made before it, and a Boolean part spreads no keyword.
            first = self.path.get(target) if isinstance(part_schema, dict) else None

            # A part that is a `$ref` to a schema around it is made as that schema made once more.
            if first is not None:
                self.num_remaining -= 1

                if not self.num_remaining:
                    raise _MockUnknownError

                self.push(object())
                part_value, part_kind = self.repeated(first, depth=depth)
                self.pop(depth)

            else:
                part = self.effective(part_schema) if isinstance(part_schema, dict) else {}
                self.path[target] = _MockEntry(
                    place=_pointer_join(place, "allOf", index), target=target, path=dict(self.path)
                )
                part_value, part_kind = self.make(
                    part if "type" in part else {"type": kind} | part,
                    target,
                    depth=depth,
                    place=_pointer_join(place, "allOf", index),
                    fresh=True,
                )
                del self.path[target]

            kind = part_kind if part_kind is not None else kind

            if part_value is not None and part_value is not _MOCK_NOTHING:
                made.append(part_value)

        if kind != "object":
            return (made[-1] if made else value), kind

        # The objects and arrays are merged into the value of the other keywords, or into an empty object where that value is empty or has no keys, as a number or a Boolean has none. The keys of text are the indices of its UTF-16 code units, as JavaScript has them, and each value is a code unit.
        merged = value if (isinstance(value, (dict, list)) or value) and value is not _MOCK_NOTHING else {}

        if isinstance(merged, str):
            units = merged.encode("utf-16-le", "surrogatepass")
            merged = {
                str(index // 2): chr(int.from_bytes(units[index : index + 2], "little"))
                for index in range(0, len(units), 2)
            }

        start = merged if isinstance(merged, (dict, list)) else {}
        objects = [item for item in made if isinstance(item, (dict, list))]

        return _mock_merged([cast("dict[str, object] | list[object]", start), *objects]), kind

    def object(self, schema: dict[str, object], at: str, *, depth: int, place: str) -> dict[str, object]:
        """Return the object the mock server makes for a schema of objects: each of its properties, in the order JavaScript lists the keys of an object, then two extra properties where it allows them by a schema."""

        properties = schema.get("properties", {})
        extra = schema.get("additionalProperties", False)

        if not isinstance(properties, dict) or extra is None or isinstance(extra, list):
            raise _MockUnknownError

        # A value set on `__proto__` sets no property.
        names = [name for name in _js_keys(cast("dict[str, object]", properties)) if name != "__proto__"]
        made = {
            name: self.make(
                properties[name],
                _pointer_join(at, "properties", name),
                depth=depth,
                place=_pointer_join(place, "properties", name),
            )[0]
            for name in names
        }

        if isinstance(extra, dict):
            for name in ("property1", "property2"):
                made[name] = self.make(
                    extra,
                    _pointer_join(at, "additionalProperties"),
                    depth=depth,
                    place=_pointer_join(place, "additionalProperties"),
                )[0]

        return made

    def array(self, schema: dict[str, object], at: str, *, depth: int, place: str) -> list[object]:
        """Return the array the mock server makes for a schema of arrays: its least number of items, and at least one, and at least one for each schema of its tuple."""

        most = schema.get("maxItems", math.inf)
        least = schema.get("minItems") or 1
        items = schema.get("items")

        if not isinstance(most, (int, float)) or not isinstance(least, (int, float)):
            raise _MockUnknownError

        # The mock server makes each item by `contains` where there is no `items`, as the document has it, since its converter does not rewrite it. It takes each, with its `$ref` replaced, as true or false as JavaScript does.
        key = "items" if _js_true(self.reached(items, at)) else "contains"
        items = schema.get(key)
        reached = self.reached(items, at)

        if not _js_true(reached):
            return []

        if not isinstance(reached, (dict, bool)) and (key == "contains" or not isinstance(items, list)):
            raise _MockUnknownError

        count = max(min(most, least), len(items) if isinstance(items, list) else 0)

        if not math.isfinite(count) or count != int(count):
            raise _MockUnknownError

        made: list[object] = []

        for index in range(int(count)):
            if not isinstance(items, list):
                saved = self.raw
                self.raw = self.raw or key == "contains"
                made.append(self.make(items, _pointer_join(at, key), depth=depth, place=_pointer_join(place, key))[0])
                self.raw = saved

            elif index < len(items) and _js_true(self.reached(items[index], at)):
                made.append(
                    self.make(
                        items[index],
                        _pointer_join(at, "items", index),
                        depth=depth,
                        place=_pointer_join(place, "items", index),
                    )[0]
                )

            else:
                made.append(self.make({}, at, depth=depth, place=place, fresh=True)[0])

        return made

    # endregion


# endregion


# region --- Mock server values ---
_MOCK_IMPLIED = (
    (("multipleOf", "maximum", "exclusiveMaximum", "minimum", "exclusiveMinimum"), "number"),
    (("maxLength", "minLength", "pattern"), "string"),
    (("items", "maxItems", "minItems", "uniqueItems", "additionalItems"), "array"),
    (
        (
            "maxProperties",
            "minProperties",
            "required",
            "additionalProperties",
            "properties",
            "patternProperties",
            "dependencies",
        ),
        "object",
    ),
)
"""The type the mock server makes for a schema without one, by the first keyword it has, in the mock server's order."""

_MOCK_RANGES: dict[str, tuple[float, float]] = {
    "int32": (-(2**31), 2**31 - 1),
    "int64": (-(2**53 - 1), 2**53 - 1),
    "float": (-(2.0**128), 2.0**128 - 1),
    "double": (-1.7976931348623157e308, 1.7976931348623157e308),
}
"""The least and greatest number of each format that the mock server's converter sets as the bounds of a schema."""


def _mock_kind(declared: object) -> str | None:
    """Return a type the mock server makes a value of, where it is text or `None`, and otherwise raise `_MockUnknownError`."""

    if declared is not None and not isinstance(declared, str):
        raise _MockUnknownError

    return declared


def _names_key(at: str, *, member: str | None) -> str | None:
    """Return the key of an object of the document, found at the JSON pointer `at`, where the object is a map of names, such as `properties`, and otherwise `None`. `member` is the key of the map of names the object is a value of, if any, and such a value is never a map of names itself."""

    key = at.rpartition("/")[2]

    return key if member is None and key in _NAME_MAPS else None


def _schema_place(at: str, *, member: str | None) -> bool:
    """Return whether an object of the document, found at the JSON pointer `at`, is a schema by its place: a value of a map of schemas, a part of a list of them, or the value of a key in `_SCHEMA_KEYS`. `member` is the key of the map of names the object is a value of, if any."""

    head, _, key = at.rpartition("/")

    if member is not None:
        return member in ("schemas", "properties", "patternProperties", "dependentSchemas", "$defs", "definitions")

    # An index is a place in a list, as no key of an object that is not a map of names is one.
    if key.isdigit():
        return head.rpartition("/")[2] in ("allOf", "anyOf", "oneOf", "prefixItems", "items", "x-pristine-sdk-bound")

    return key in _SCHEMA_KEYS


def _name_null_types(document: dict[str, object]) -> None:
    """Rewrite each `type` list of the document that has a null, as YAML parses `type: [string, null]`, to name the type `null` there, as such a list means. Data, such as an `example`, is left as it is."""

    stack: list[tuple[object, bool]] = [(document, False)]

    while stack:
        item, names = stack.pop()

        if isinstance(item, list):
            stack += [(value, False) for value in cast(list[object], item)]
            continue

        if not isinstance(item, dict):
            continue

        type_value = item.get("type")

        if not names and isinstance(type_value, list) and None in type_value:
            item["type"] = ["null" if part is None else part for part in cast(list[object], type_value)]

        stack += [
            (value, not names and key in _NAME_MAPS)
            for key, value in item.items()
            if names or not (key in ("enum", "const", "example", "examples", "default") or key.startswith("x-"))
        ]


def _ignored_beside(item: dict[str, object], at: str, *, member: str | None, siblings_apply: bool) -> list[str]:
    """Return the keys beside the `$ref` of an object of the document, found at the JSON pointer `at`, that Pristine SDK does not use, and those that only document. `member` is the key of the map of names the object is a value of, if any.

    As OpenAPI has it, Pristine SDK uses no key beside a `$ref` to an object other than a schema. Beside a `$ref` in place of a schema, it uses none that constrains the value where `siblings_apply` is false, as in OpenAPI 3.0."""

    if not isinstance(item.get("$ref"), str):
        return []

    schema = _schema_place(at, member=member)

    return [
        key
        for key in item
        if key != "$ref"
        and (
            not schema
            or key in ("description", "summary", "title", "$comment", "externalDocs")
            or key.startswith("x-")
            or key not in _NOT_CONSTRAINING
            and not siblings_apply
        )
    ]


def _data_keys(item: dict[str, object], at: str, *, member: str | None) -> set[str]:
    """Return the keys of an object of the document, found at the JSON pointer `at`, whose values are data rather than parts of the document: examples, defaults, constants, enums, the request body and parameters of a link, and extensions other than the copies `bind_dynamic_references` keeps. `member` is the key of the map of names the object is a value of, if any. No key of a map of names is data, except an extension of the Paths Object or of an operation's Responses Object, which OpenAPI allows beside the names."""

    names = _names_key(at, member=member)

    if names is not None:
        extended = at == "#/paths" or names == "responses" and at != "#/components/responses"

        return {key for key in item if key.startswith("x-")} if extended else set()

    return {
        key
        for key, value in item.items()
        if key in ("example", "default", "const", "enum")
        or key.startswith("x-")
        and (at, key) != ("#", "x-pristine-sdk-bound")
        or key == "examples"
        and isinstance(value, list)
        or key == "value"
        and member == "examples"
        or key in ("requestBody", "parameters")
        and member == "links"
    }


def _renamed_extensions(document: dict[str, object]) -> dict[str, object]:
    """Return a copy of an OpenAPI document in which each extension with the previous vendor's prefix has Pristine SDK's, which Pristine SDK looks up first, so that the copy does not name the vendor. Where an object has an extension under both prefixes, Pristine SDK's is kept. Data, such as an example, and the names of a map of names, such as `properties`, are left as they are."""

    renamed = copy.deepcopy(document)
    stack: list[tuple[object, str, str | None]] = [(renamed, "#", None)]

    while stack:
        item, at, member = stack.pop()

        if isinstance(item, list):
            stack += [(value, _pointer_join(at, index), None) for index, value in enumerate(item)]
            continue

        if not isinstance(item, dict):
            continue

        data = _data_keys(item, at, member=member)

        # The extensions are renamed in the order the object has them, so that the document is the same on each run.
        for key in [key for key in item if key in data and key.startswith(_EXTENSION)]:
            value = item.pop(key)
            item.setdefault("x-pristine-sdk-" + key.removeprefix(_EXTENSION), value)

        within = _names_key(at, member=member)
        stack += [(value, _pointer_join(at, key), within) for key, value in item.items() if key not in data]

    return renamed


def _leads_to(spec: _Spec, node: _Node) -> _Node | None:
    """Return the schema of the objects that a value of a schema contains: the schema itself where it is of an object, a union, or a map, that of its items where it is of an array of such values, and otherwise `None`."""

    kind = _kind(spec, node)
    items = node.schema.get("items")

    if kind in ("object", "allof", "union", "single", "map"):
        return node

    if kind == "array" and isinstance(items, dict):
        return _leads_to(spec, spec.node(items, _pointer_join(node.pointer, "items")))

    return None


def _mock_follows(value: object) -> bool:
    """Return whether a value of the document has an object inside it that the mock server treats as a reference: one with a `$ref` to a JSON pointer, or to another document."""

    stack = [value]

    while stack:
        item = stack.pop()

        if isinstance(item, list):
            stack += item

        elif isinstance(item, dict):
            ref = item.get("$ref")

            if isinstance(ref, str) and (ref == "#" or ref.startswith("#/") or not ref.startswith("#")):
                return True

            stack += item.values()

    return False


def _mock_stub(schema: dict[str, object]) -> object:
    """Return what the mock server makes for a schema it meets again while that schema is on its stack. It makes an empty object for a schema of objects, an empty array for a schema of arrays, and nothing for any other, by its first type, or else the type its keywords imply."""

    if "type" in schema:
        types = schema["type"]

    else:
        types = next((name for keys, name in _MOCK_IMPLIED if any(key in schema for key in keys)), None)

    json_type = types

    if isinstance(types, list):
        json_type = types[0] if types else None

    if json_type == "object":
        return {}

    if json_type == "array":
        return []

    return _MOCK_NOTHING


def _mock_converted(schema: dict[str, object]) -> dict[str, object]:
    """Return a schema as the mock server's converter rewrites it from OpenAPI to JSON Schema.

    An `x-example`, and then an `example`, becomes the only item of `examples`. A number `format` sets `minimum` and `maximum` within the numbers of the format, and `byte` sets a `pattern`. `nullable` or `x-nullable` that is `true` adds null to a single type and to the `enum`, and is left out with any other value. A Boolean `exclusiveMinimum` or `exclusiveMaximum` that is `true` takes the number of `minimum` or `maximum` in its place, and is otherwise left out."""

    converted = dict(schema)

    for key in ("x-example", "example"):
        if key in converted:
            converted["examples"] = [converted.pop(key)]

    schema_format = converted.get("format")

    # A bound that is not a number is taken as JavaScript converts it to a number: none as no bound, null as zero, and a Boolean as zero or one.
    if isinstance(schema_format, str) and schema_format in _MOCK_RANGES:
        low, high = _MOCK_RANGES[schema_format]

        for key, pick, edge in (("minimum", max, low), ("maximum", min, high)):
            limit = converted.get(key, edge)
            number = limit

            if limit is None:
                number = 0

            elif isinstance(limit, bool):
                number = int(limit)

            if not isinstance(number, (int, float)):
                raise _MockUnknownError

            converted[key] = pick(number, edge)

    elif schema_format == "byte":
        converted["pattern"] = r"^[\w\d+\/=]*$"

    elif schema_format in ("base64", "binary"):
        del converted["format"]

    for key in ("x-nullable", "nullable"):
        json_type = converted.get("type")

        if key in converted and json_type in ("string", "number", "integer", "boolean", "object", "array", "null"):
            if converted.pop(key) is True:
                converted["type"] = [json_type, "null"]

                if isinstance(converted.get("enum"), list):
                    converted["enum"] = [*cast("list[object]", converted["enum"]), None]

    for key, bound in (("exclusiveMinimum", "minimum"), ("exclusiveMaximum", "maximum")):
        value = converted.get(key)

        if key not in converted or isinstance(value, (int, float)) and not isinstance(value, bool):
            continue

        if value is True and isinstance(converted.get(bound), (int, float)) and not isinstance(converted[bound], bool):
            converted[key] = converted.pop(bound)

        else:
            del converted[key]

    return converted


def _mock_merged(values: list[dict[str, object] | list[object]]) -> dict[str, object] | list[object]:
    """Return the object or array the mock server makes by merging objects and arrays in turn: an array where the last of them is one, and otherwise an object.

    It takes each key of each in turn, in the order JavaScript lists the keys, with the index of each item of an array as its key, followed by any keys set on the array that are not indices. Where it has a value at the key already and both are objects or arrays, it merges them the same way, and otherwise it takes the later value."""

    merged: dict[str, object] | _MockArray = _MockArray() if isinstance(values[-1], list) else {}

    for value in values:
        if isinstance(value, _MockArray):
            pairs = [(str(index), item) for index, item in enumerate(value)] + list(value.others.items())

        elif isinstance(value, list):
            pairs = [(str(index), item) for index, item in enumerate(value)]

        else:
            pairs = [(key, value[key]) for key in _js_keys(value)]

        for key, item in pairs:
            index = int(key) if re.fullmatch(r"0|[1-9][0-9]{0,9}", key) and int(key) < 2**32 - 1 else None

            # An index past the end of an array leaves a gap, and a value set on `__proto__` sets no property.
            if (
                isinstance(merged, list)
                and index is not None
                and index > len(merged)
                or isinstance(merged, dict)
                and key == "__proto__"
            ):
                raise _MockUnknownError

            if isinstance(merged, dict):
                before = merged.get(key)

            elif index is None:
                before = merged.others.get(key)

            else:
                before = merged[index] if index < len(merged) else None

            if isinstance(before, (dict, list)) and isinstance(item, (dict, list)):
                item = _mock_merged([before, item])

            if isinstance(merged, dict):
                merged[key] = item

            elif index is None:
                merged.others[key] = item

            elif index == len(merged):
                merged.append(item)

            else:
                merged[index] = item

    return merged


class _MockArray(list[object]):
    """An array the mock server makes by merging, with the keys set on it that are not indices, which JSON leaves out."""

    def __init__(self) -> None:
        super().__init__()

        self.others: dict[str, object] = {}
        """The values of the keys set on the array that are not indices, in the order they were set."""


def _js_true(value: object) -> bool:
    """Return whether JavaScript treats a JSON value as true: any value but null, `false`, zero, and the empty string."""

    return not (value is None or value is False or value == "" or isinstance(value, (int, float)) and value == 0)


def _js_keys(value: dict[str, object]) -> list[str]:
    """Return the keys of an object in the order JavaScript lists them: each key that is an array index first, in the order of its number, then the others in the order they were set."""

    indices = {key for key in value if re.fullmatch(r"0|[1-9][0-9]{0,9}", key) and int(key) < 2**32 - 1}

    return [*sorted(indices, key=int), *(key for key in value if key not in indices)]


def _mock_json(value: object) -> object:
    """Return a value as JavaScript sends it as JSON: a number of integers below `1e21` as an integer, any other number as a floating-point number, and a number that is not finite as null."""

    # A value of the document with a `__proto__` key may not be one the mock server keeps whole.
    if isinstance(value, dict):
        if "__proto__" in value:
            raise _MockUnknownError

        return {key: _mock_json(item) for key, item in value.items() if item is not _MOCK_NOTHING}

    if isinstance(value, list):
        return [None if item is _MOCK_NOTHING else _mock_json(item) for item in value]

    if isinstance(value, bool) or value is None or isinstance(value, str):
        return value

    if isinstance(value, (int, float)):
        if not math.isfinite(value):
            return None

        return int(value) if abs(value) < 1e21 and value == int(value) else float(value)

    raise _MockUnknownError


# endregion


# region --- Python SDK checks ---
_PYDANTIC_BOOLEANS = frozenset({"0", "off", "f", "false", "n", "no", "1", "on", "t", "true", "y", "yes"})
"""The strings that Pydantic parses as a Boolean outside its strict mode."""


_PYDANTIC_TIME = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})(?:[T ]([0-9]{2}):([0-9]{2})(?::([0-9]{2})(?:\.[0-9]{1,12})?)?(?:Z|[+-]([0-9]{2}):?([0-9]{2}))?)?"
)
"""A date, and a time of day after it, as both Pydantic 1 and Pydantic 2 parse the text of a `date` or a `datetime`."""


def _pydantic_time(value: str | int | float, *, date: bool) -> bool:
    """Return whether both Pydantic 1 and Pydantic 2 parse a value as a `date`, or else as a `datetime`, outside their strict modes.

    A `datetime` is a date with a time of day, or a number of seconds since 1970 from the year 1 to the year 9999, or of milliseconds where the number is above 2e10. A `date` is a date alone, or such a number at midnight."""

    number = value if not isinstance(value, str) or re.fullmatch(r"[+-]?[0-9]+(\.[0-9]+)?", value) else None

    if number is not None:
        seconds = fractions.Fraction(number)
        seconds = seconds if abs(seconds) <= 2 * 10**10 else seconds / 1000

        return -62_135_596_800 <= seconds < 253_402_300_800 and (not date or seconds % 86_400 == 0)

    match = _PYDANTIC_TIME.fullmatch(cast("str", value))

    if match is None or (match.group(4) is not None) == date:
        return False

    year, month, day, hour, minute, second, zone_hour, zone_minute = (int(part or 0) for part in match.groups())

    try:
        datetime.date(year, month, day)

    except ValueError:
        return False

    return hour < 24 and minute < 60 and second < 60 and zone_hour < 24 and zone_minute < 60


def _python_rejects(spec: _Spec, node: _Node, value: object, *, depth: int = 0, converts: bool = False) -> bool:
    """Return whether the Python SDK's check of a response rejects a value of a schema, whether or not its client validates responses.

    An object needs each required property it names and allows `null` for any other. An array, a map, a union, and an `allOf` are checked as the SDK types them.

    A scalar is checked as Pydantic 1 and 2 both parse it outside strict mode, without bounds, `pattern`, or any `format` but that of a date or a time. Any other value is checked as `_mismatch` checks it.

    A client that does not validate converts a date, a time, and an integer for a number anywhere, and other values only inside a `Union`, as `converts` says. Pydantic 1 types a field without its `Optional`, so such a field is not a union."""

    schema = node.schema
    schema_kind = _kind(spec, node) if depth <= 32 else None
    inner: list[tuple[_Node, object, bool, bool]] | None = None

    if schema_kind == "allof":
        merged = _merge_all_of(spec, node)
        typed = _sole_part(spec, node) or (merged if merged is not node else _constrained_part(spec, node))

        return _python_rejects(spec, typed, value, depth=depth + 1, converts=converts)

    # The SDK types a union of one variant as that variant, and any other union as a `Union`. A union of JSON types is a `Union` of their scalar types, without their formats, and of `object` for any other type, which takes any value.
    if schema_kind in ("union", "single") and value is not None:
        types = [json_type for json_type in _types_of(schema) if json_type != "null"]
        variants = _variants(spec, node) or [
            _Node(schema={"type": json_type}, pointer=node.pointer) for json_type in types
        ]

        if not _variants(spec, node) and not set(types) <= {"string", "integer", "number", "boolean"}:
            return False

        return all(
            _python_rejects(spec, variant, value, depth=depth + 1, converts=converts or schema_kind == "union")
            for variant in variants
        )

    # The SDK types a schema of no kind it knows, such as one its `any` extension marks, as `object`, which takes any value.
    if schema_kind == "unknown" or schema_kind == "unknown_object" and isinstance(value, dict):
        return False

    if schema_kind == "object" and isinstance(value, dict):
        props = _mapping(schema.get("properties"))

        # The SDK's models have a field for each property only, so a required name that no property has is not checked.
        required = [name for name in _strings(schema.get("required")) if name in props]

        if any(name not in value for name in required):
            return True

        inner = [
            (spec.node(props[name], _pointer_join(node.pointer, "properties", name)), item, name in required, converts)
            for name, item in value.items()
            if name in props
        ]

    elif schema_kind == "map" and isinstance(value, dict):
        # An item or a value that may be null is typed `Optional`, which is a `Union`.
        values = _map_values(spec, node)
        inner = [(values, item, True, converts or _python_takes_null(spec, values)) for item in value.values()]

    elif schema_kind == "array" and isinstance(value, list):
        items = schema.get("items")
        child = spec.node(items, _pointer_join(node.pointer, "items")) if isinstance(items, dict) else None
        prefix = [
            spec.node(prefix_schema, _pointer_join(node.pointer, "prefixItems", index))
            for index, prefix_schema in enumerate(_array(schema.get("prefixItems")))
        ]
        inner = (
            [(child, item, True, converts or _python_takes_null(spec, child)) for item in value]
            if child is not None
            else []
        )

        # The SDK types an array of `prefixItems` that no item may follow as a tuple of each length it may have, and one that items may follow as a list whose items may be of any of their types or of `items`.
        if prefix and items is False:
            least, most = _tuple_lengths(schema, len(prefix))

            if not least <= len(value) <= most:
                return True

            # A tuple of more than one length is a `Union` of them.
            inner = [
                (place, item, True, converts or most > least or _python_takes_null(spec, place))
                for place, item in zip(prefix, value, strict=False)
            ]

        elif prefix:
            choices = [*prefix, child or spec.node({}, _pointer_join(node.pointer, "items"))]

            # The items are of a `Union` where their types differ, or where one is itself a union or may be null.
            within = (
                converts
                or len({_python_member(spec, place) for place in choices}) > 1
                or any(_kind(spec, place) == "union" or _python_takes_null(spec, place) for place in choices)
            )

            return any(
                all(
                    _python_rejects(spec, place, item, depth=depth + 1, converts=within)
                    if item is not None
                    else not _python_takes_null(spec, place)
                    for place in choices
                )
                for item in value
            )

    if inner is not None:
        return any(
            _python_rejects(spec, child, item, depth=depth + 1, converts=within)
            if item is not None
            else needed and not _python_takes_null(spec, child)
            for child, item, needed, within in inner
        )

    # `Literal` allows only strings, integers, and Booleans, so the SDK types any other constant by its JSON type: a number with a fraction as `float`, an object as `Dict[str, object]`, and an array as `List[object]`.
    constants = (_enum_values(schema) or _literal_union(spec, node) or []) if schema_kind == "literal" else []
    typed = {type(constant) for constant in constants} & {float, dict, list}
    number_node = _Node(schema={"type": "number"}, pointer=node.pointer)

    if value is not None and (
        (dict in typed and isinstance(value, dict))
        or (list in typed and isinstance(value, list))
        or (float in typed and not _python_rejects(spec, number_node, value, depth=depth + 1, converts=converts))
    ):
        return False

    types = [json_type for json_type in _types_of(schema) if json_type != "null"]
    json_type = types[0] if len(types) == 1 else None
    is_number = isinstance(value, (int, float))
    text = value.strip() if isinstance(value, str) else None

    if (
        json_type not in ("string", "boolean", "integer", "number")
        or value is None
        or not {"enum", "const", "allOf", "oneOf", "anyOf"}.isdisjoint(schema)
    ):
        return _mismatch(spec, node, [value], shapes={}) is not None

    # Inside a union, a value is converted as both versions convert it: Pydantic 1 parses no integer with a fraction from text, Pydantic 2 no digit outside ASCII, and neither a Boolean with whitespace around it.
    if json_type == "boolean" and converts:
        return not (value in (0, 1) if is_number else isinstance(value, str) and value.lower() in _PYDANTIC_BOOLEANS)

    if json_type == "integer" and converts:
        return not (float(value).is_integer() if is_number else text is not None and re.fullmatch(r"[+-]?[0-9]+", text))

    if json_type == "number" and converts:
        return not (
            is_number or (text is not None and re.fullmatch(r"[+-]?([0-9]+\.?[0-9]*|\.[0-9]+)([eE][+-]?[0-9]+)?", text))
        )

    # Outside a union, a value is kept as it is, except that an integer that a floating-point number represents exactly becomes one.
    if json_type == "boolean":
        return not isinstance(value, bool)

    if json_type == "integer":
        return not isinstance(value, int)

    if json_type == "number":
        return not (
            isinstance(value, float) or isinstance(value, int) and abs(value) < 2**1023 and float(value) == value
        )

    # A date and a time are parsed from their text or from a number of seconds, as `_pydantic_time` says.
    string_format = schema.get("format")

    if string_format in ("date-time", "date") and (isinstance(value, str) or is_number and not isinstance(value, bool)):
        return not _pydantic_time(cast("str | int | float", value), date=string_format == "date")

    return not isinstance(value, str)


def _python_member(spec: _Spec, node: _Node, *, depth: int = 0) -> object:
    """Return a key for the Python type of a schema, the same for schemas that the SDK types alike. A scalar is keyed by its type and the format of a date or a time, and a literal by its constants. A union of one variant and an `allOf` are keyed as the schema the SDK types them as, and any other schema by its JSON pointer."""

    kind = _kind(spec, node) if depth <= 32 else None
    schema = node.schema

    if kind == "single":
        return _python_member(spec, _variants(spec, node)[0], depth=depth + 1)

    if kind == "allof":
        merged = _merge_all_of(spec, node)
        typed = _sole_part(spec, node) or (merged if merged is not node else _constrained_part(spec, node))

        return _python_member(spec, typed, depth=depth + 1) if typed is not node else node.pointer

    if kind == "string" and schema.get("format") in ("date", "date-time"):
        return (kind, schema["format"])

    if kind in ("string", "integer", "number", "boolean"):
        return kind

    if kind == "literal":
        return ("literal", repr(_enum_values(schema) or _literal_union(spec, node)))

    return node.pointer


def _python_takes_null(spec: _Spec, node: _Node, *, depth: int = 0) -> bool:
    """Return whether the Python SDK's check of a response takes `null` for a schema. It takes it for a schema that allows it, for one the SDK types as `object`, and for a union of one variant or an `allOf` that the SDK types as a variant or part that takes it."""

    kind = _kind(spec, node) if depth <= 32 else None

    if kind == "allof":
        sole = _sole_part(spec, node)
        merged = _merge_all_of(spec, node)

        if sole is None and merged is not node:
            return _python_takes_null(spec, merged, depth=depth + 1)

        part = sole or _constrained_part(spec, node)

        return _is_nullable(spec, node) or _python_takes_null(spec, part, depth=depth + 1)

    if _is_nullable(spec, node) or kind == "unknown":
        return True

    return kind == "single" and any(
        _python_takes_null(spec, variant, depth=depth + 1) for variant in _variants(spec, node)
    )


# endregion


# region --- Example values ---
def _positive(value: object) -> bool:
    """Return whether a value is a number above zero."""

    return isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0


def _number_example(schema: dict[str, object], *, integer: bool, variant: int = 0) -> int | float:
    """Return an example number a schema allows: the least multiple its lower bound allows, or else the multiple nearest zero within its bounds. The multiples are of its `multipleOf`, of one, or, for a number with no `multipleOf` whose bounds are less than sixteen apart, of a sixteenth of the distance between them. A `variant` above zero moves the value that many multiples: up to the upper bound, then down from the first value, and round again where both bounds stop it."""

    # The numbers are taken as the decimals the document has, so that a bound such as 0.9 is a multiple of a step such as 0.3.
    numbers = {
        key: fractions.Fraction(str(value))
        for key, value in schema.items()
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    }
    step = max(numbers.get("multipleOf", fractions.Fraction(0)), fractions.Fraction(0))

    # The integers that are multiples of a step such as 1.5 are the multiples of the step's numerator in lowest terms, 3.
    if integer and step:
        step = fractions.Fraction(step.numerator)

    # OpenAPI 3.0 makes `minimum` or `maximum` exclusive with a Boolean beside it, and JSON Schema has an exclusive bound as a number of its own. Each bound is its value and whether it is exclusive, and of two on one side the tighter is kept.
    lows: list[tuple[fractions.Fraction, bool]] = []
    highs: list[tuple[fractions.Fraction, bool]] = []

    if "minimum" in numbers:
        lows.append((numbers["minimum"], schema.get("exclusiveMinimum") is True))

    if "exclusiveMinimum" in numbers:
        lows.append((numbers["exclusiveMinimum"], True))

    if "maximum" in numbers:
        highs.append((numbers["maximum"], schema.get("exclusiveMaximum") is True))

    if "exclusiveMaximum" in numbers:
        highs.append((numbers["exclusiveMaximum"], True))

    low = max(lows, default=None)
    high = min(highs, key=lambda bound: (bound[0], not bound[1]), default=None)

    # A number between close bounds takes values between whole numbers, so that the variants of a short range still differ.
    grid = step or fractions.Fraction(1)

    if not integer and not step and low is not None and high is not None and 0 < high[0] - low[0] < 16:
        grid = (high[0] - low[0]) / 16

    least = None
    most = None

    # An exclusive bound keeps out its own multiple.
    if low is not None:
        least = math.floor(low[0] / grid) + 1 if low[1] else math.ceil(low[0] / grid)

    if high is not None:
        most = math.ceil(high[0] / grid) - 1 if high[1] else math.floor(high[0] / grid)

    # Bounds that allow no multiple leave the value halfway between them.
    if low is not None and high is not None and least is not None and most is not None and least > most:
        return float((low[0] + high[0]) / 2)

    multiple = 0 if least is None else least
    multiple = multiple if most is None else min(multiple, most)

    # The variants take the values up to the upper bound, then those below the first value, then those again, so that consecutive variants differ wherever the bounds allow as many values.
    up = math.inf if most is None else most - multiple
    down = math.inf if least is None else multiple - least
    steps = variant % int(up + down + 1) if up + down < math.inf else variant
    multiple = multiple + steps if steps <= up else multiple - (steps - int(up))
    value = multiple * grid

    return int(value) if value.denominator == 1 else float(value)


def _properties_sent(
    schemas: list[dict[str, object]], required: list[str], optional: list[str], *, read_only: Container[str]
) -> list[str]:
    """Return the properties that an example of an object has, where each of `schemas` applies to it.

    They are the `required` ones, the first of the `optional` ones as the largest `minProperties` needs, and each that one of them depends on under a `dependentRequired` or an OpenAPI 3.0 `dependencies` list. A `read_only` property counts towards no `minProperties`, as a request does not send it."""

    least = max(
        [
            count
            for schema in schemas
            if isinstance(count := schema.get("minProperties"), int) and not isinstance(count, bool)
        ],
        default=0,
    )
    depends: dict[str, list[str]] = {}

    for schema in schemas:
        for key in ("dependencies", "dependentRequired"):
            for prop, needed in _mapping(schema.get(key)).items():
                if isinstance(needed, list):
                    depends.setdefault(prop, []).extend(str(name) for name in cast(list[object], needed))

    chosen = [*required, *optional[: max(0, least - sum(prop not in read_only for prop in required))]]
    picked = set(chosen)
    pending = list(chosen)

    while pending:
        for needed in depends.get(pending.pop(), []):
            if needed not in picked:
                picked.add(needed)
                chosen.append(needed)
                pending.append(needed)

    return chosen


def _meets(schema: dict[str, object], value: object) -> bool:
    """Return whether a value meets the keywords of a schema that an example uses, `const`, `enum`, `type`, `required`, and `properties`, taking any other keyword as met."""

    if "const" in schema and schema["const"] != value:
        return False

    if isinstance(schema.get("enum"), list) and value not in cast(list[object], schema["enum"]):
        return False

    declared = schema.get("type")
    types = None

    if isinstance(declared, str):
        types = [declared]

    elif isinstance(declared, list):
        types = declared

    # A Boolean is an `int` in Python, so it is tested first.
    json_type = "object"

    for python_type, name in (
        (type(None), "null"),
        (bool, "boolean"),
        (int, "integer"),
        (float, "number"),
        (str, "string"),
        ((list, tuple), "array"),
    ):
        if isinstance(value, python_type):
            json_type = name
            break

    if types is not None and json_type not in types and not (json_type == "integer" and "number" in types):
        return False

    if not isinstance(value, dict):
        return True

    if any(name not in value for name in _array(schema.get("required"))):
        return False

    return all(
        _meets(child, value[name])
        for name, child in _mapping(schema.get("properties")).items()
        if name in value and isinstance(child, dict)
    )


def _format_example(string_format: str, variant: int) -> str | None:
    """Return an example string of a format, or `None` for a format without one. A `variant` above zero returns another string of the format."""

    day = (datetime.date(2019, 12, 27) + datetime.timedelta(days=variant)).isoformat()
    place = f"/{variant}" if variant else ""
    examples = {
        "date": day,
        "date-time": f"{day}T18:11:19.117Z",
        "time": f"18:{11 + variant % 48:02d}:19.117Z",
        "duration": f"P{1 + variant}D",
        "uuid": f"182bd5e5-6e1a-4fe4-a799-{0xAA6D9A6AB26E + variant:012x}",
        "email": f"dev{variant or ''}@example.com",
        "idn-email": f"dev{variant or ''}@example.com",
        "uri": f"https://example.com{place}",
        "uri-reference": f"https://example.com{place}",
        "iri": f"https://example.com{place}",
        "iri-reference": f"https://example.com{place}",
        "url": f"https://example.com{place}",
        "uri-template": f"https://example.com{place}/{{id}}",
        "hostname": f"example{variant or ''}.com",
        "idn-hostname": f"example{variant or ''}.com",
        "ipv4": f"127.0.0.{1 + variant % 254}",
        "ipv6": f"::{1 + variant:x}",
        "byte": base64.b64encode(f"string{variant or ''}".encode()).decode(),
        "regex": ".*" if not variant else f".{{{variant}}}",
        "json-pointer": f"/a{variant or ''}",
        "relative-json-pointer": str(variant),
    }

    return examples.get(string_format)


def _string_example(schema: dict[str, object], text: str, *, variant: int = 0) -> str:
    """Return an example string a schema allows: `text`, or else one its `pattern`, `minLength`, and `maxLength` allow, where one is found. A `variant` above zero first tries the pattern with its repeated parts repeated that many more times. A string is made from the pattern as `_sample_pattern` converts it, where it can be, and then from the pattern's Python form, and is checked against the pattern, or against that sample where `_python_pattern` cannot convert the pattern."""

    pattern = schema.get("pattern")
    least = schema.get("minLength")
    most = schema.get("maxLength")
    least = least if isinstance(least, int) and not isinstance(least, bool) else 0
    most = most if isinstance(most, int) and not isinstance(most, bool) else None
    source = pattern if isinstance(pattern, str) else None
    sample = (_sample_pattern(source) or source) if source is not None else None
    check = _python_pattern(source) if source is not None else None

    # Where `_python_pattern` cannot convert the pattern, a string is checked against the sample, whose strings the pattern matches too.
    if check is None and sample is not None:
        try:
            check = re.compile(sample)

        except re.error:
            check = None

    if _string_fits(text, pattern=check, least=least, most=most):
        return text

    # A string without a pattern is lengthened with `x` or shortened to fit, and one with a pattern is made from the pattern, repeating what it repeats more each time until it is long enough.
    if sample is None:
        lengthened = (text + "x" * least)[: max(least, len(text))]

        return lengthened[:most] if most is not None else lengthened

    # A string is made from the sample, and then from the pattern's Python form, which matches as the pattern does where the sample does not.
    for source_pattern in dict.fromkeys([sample] if check is None else [sample, check.pattern]):
        stretches = [variant] if variant else []

        # A later variant first tries the pattern repeated that much more, which differs from the others where the pattern repeats anything.
        for stretch in [*stretches, *range(16)]:
            made = _pattern_example(source_pattern, stretch=stretch)

            if made is not None and _string_fits(made, pattern=check, least=least, most=most):
                return made

    return text


def _string_fits(text: str, *, pattern: re.Pattern[str] | None, least: int, most: int | None) -> bool:
    """Return whether a string has a length between `least` and `most` and matches `pattern`, where one is provided."""

    if len(text) < least or (most is not None and len(text) > most):
        return False

    return pattern is None or pattern.search(text) is not None


def _pattern_example(pattern: str, *, stretch: int) -> str | None:
    """Return a string a regular expression matches, with each repeated part repeated as few times as it allows and `stretch` more where it allows them, or `None` where Python cannot parse the expression."""

    try:
        parsed = list(_regex.parse(pattern))

    except (re.error, RecursionError):
        return None

    groups: dict[int, str] = {}
    parts: list[str] = []
    stack: list[tuple[object, object]] = [(opcode, value) for opcode, value in reversed(parsed)]
    categories = {
        _regex.CATEGORY_DIGIT: "0",
        _regex.CATEGORY_NOT_DIGIT: "a",
        _regex.CATEGORY_WORD: "a",
        _regex.CATEGORY_NOT_WORD: "-",
        _regex.CATEGORY_SPACE: " ",
        _regex.CATEGORY_NOT_SPACE: "a",
    }

    # Each item is an operation of the parsed expression, or a marker that ends a group and records what the group matched.
    while stack:
        opcode, value = stack.pop()

        if opcode == "end":
            start, group = cast(tuple[int, int], value)
            groups[group] = "".join(parts[start:])

        elif opcode is _regex.LITERAL:
            parts.append(chr(cast(int, value)))

        elif opcode is _regex.NOT_LITERAL:
            parts.append("b" if value == ord("a") else "a")

        elif opcode is _regex.ANY:
            parts.append("a")

        elif opcode is _regex.IN:
            parts.append(_class_example(cast(list[tuple[object, object]], value), categories))

        elif opcode is _regex.CATEGORY:
            parts.append(categories.get(value, "a"))

        elif opcode in (_regex.MAX_REPEAT, _regex.MIN_REPEAT, _regex.POSSESSIVE_REPEAT):
            low, high, inner = cast(tuple[int, int, list[tuple[object, object]]], value)
            stack += list(reversed(list(inner))) * min(high, low + stretch)

        elif opcode is _regex.SUBPATTERN:
            group, _, _, inner = cast(tuple[int | None, int, int, list[tuple[object, object]]], value)

            if group is not None:
                stack.append(("end", (len(parts), group)))

            stack += [(child_opcode, child_value) for child_opcode, child_value in reversed(list(inner))]

        elif opcode is _regex.BRANCH:
            _, branches = cast(tuple[None, list[list[tuple[object, object]]]], value)
            stack += [(child_opcode, child_value) for child_opcode, child_value in reversed(list(branches[0]))]

        elif opcode is _regex.GROUPREF:
            parts.append(groups.get(cast(int, value), ""))

    return "".join(parts)


def _class_example(items: list[tuple[object, object]], categories: dict[object, str]) -> str:
    """Return a character a character class of a parsed regular expression matches."""

    negated = bool(items) and items[0][0] is _regex.NEGATE

    if not negated:
        opcode, value = items[0] if items else (_regex.LITERAL, ord("a"))

        if opcode is _regex.RANGE:
            return chr(cast(tuple[int, int], value)[0])

        if opcode is _regex.CATEGORY:
            return categories.get(value, "a")

        return chr(cast(int, value)) if opcode is _regex.LITERAL else "a"

    # A negated class matches the first of some common characters that none of its items match.
    pattern = "[^" + "".join(_class_text(opcode, value) for opcode, value in items[1:]) + "]"

    return next((char for char in "aA0_- x.~" if re.fullmatch(pattern, char)), "a")


def _class_text(opcode: object, value: object) -> str:
    """Return an item of a parsed character class as the text of a regular expression."""

    if opcode is _regex.RANGE:
        low, high = cast(tuple[int, int], value)

        return f"{re.escape(chr(low))}-{re.escape(chr(high))}"

    if opcode is _regex.CATEGORY:
        return {
            _regex.CATEGORY_DIGIT: r"\d",
            _regex.CATEGORY_NOT_DIGIT: r"\D",
            _regex.CATEGORY_WORD: r"\w",
            _regex.CATEGORY_NOT_WORD: r"\W",
            _regex.CATEGORY_SPACE: r"\s",
            _regex.CATEGORY_NOT_SPACE: r"\S",
        }.get(value, "")

    return re.escape(chr(cast(int, value))) if opcode is _regex.LITERAL else ""


# endregion


# endregion


# region === Document ===
class _Diagnose(Protocol):
    """Reports a problem the run does not stop for."""

    def __call__(self, code: str, level: _Level, message: str, *, location: str = "") -> None:
        """Report the problem.

        Args:
            code (str): The type of the problem, such as `Endpoint/NotConfigured`.

            level (_Level): How serious the problem is.

            message (str): What the problem is and how to resolve it.

            location (str, optional): Where the problem is, or empty where it has no one place. Defaults to ""."""


class _Node(msgspec.Struct, dict=True):
    """A schema of the OpenAPI spec, with the JSON pointer it was reached at after following references."""

    schema: dict[str, object]
    """The schema."""

    pointer: str
    """The JSON pointer of the schema in the OpenAPI document, after following `$ref`."""


class _Spec:
    """An OpenAPI spec, with references resolved on demand."""

    def __init__(
        self,
        document: dict[str, object],
        transforms: list[dict[str, object]],
        *,
        diagnose: _Diagnose,
        generic_documentation: bool = False,
    ) -> None:
        self.document = copy.deepcopy(document)
        """The OpenAPI document, with the transforms of the config applied."""

        self.diagnose = diagnose
        """Reports a problem the run does not stop for, as `_Api.diagnose` does."""

        self.generic_documentation = generic_documentation
        """Whether a schema's description and examples come from the schema a `$ref` reaches before those beside the `$ref`, as the earlier normalizer has them."""

        for index, transform in enumerate(transforms):
            where = f"openapi.transforms.{index}"

            try:
                changed = jsonpath._apply(self.document, transform)

            except ValueError as error:
                raise _SpecError("Transform/Failed", f"The transform {where} failed: {error}") from error

            if not changed:
                self.diagnose(
                    "Transform/Useless",
                    "note",
                    f"The {transform.get('command')} transform {where} matches nothing, so it changes nothing and can be removed.",
                    location=where,
                )

        _name_null_types(self.document)
        self.paths = _mapping(self.document.get("paths"))
        """The path items of the document, by their route."""

        self.siblings_apply = not str(self.document.get("openapi", "")).startswith(("2.", "3.0"))
        """Whether the keywords beside a `$ref` constrain the value too, as they do from OpenAPI 3.1, where OpenAPI 3.0 ignores them."""

        self.redirects: dict[str, str] = {}
        """The schema each deduplicated schema is resolved to, by the deduplicated schema's JSON pointer."""

        self.kinds: dict[tuple[str, int], tuple[dict[str, object], str]] = {}
        """The kind `_kind` found of each schema, with the schema, by its pointer and the schema's identity."""

        self.variant_lists: dict[tuple[str, int], tuple[dict[str, object], tuple[_Node, ...]]] = {}
        """The variants `_variants` found of each union, with the union's schema, by its pointer and the schema's identity."""

        self.merged: dict[tuple[str, int], tuple[dict[str, object], _Node | None]] = {}
        """The schema `_merge_all_of` made of each schema, or `None` where it merged nothing, with the schema, by its pointer and the schema's identity."""

        self.allowed: dict[tuple[str, int], tuple[dict[str, object], frozenset[str] | None]] = {}
        """The JSON types `_allowed_types` found that each schema allows, with the schema, by its pointer and the schema's identity."""

        self.objectless: dict[tuple[str, int], tuple[dict[str, object], bool]] = {}
        """Whether no property of each object's schema contains an object, as `contains_no_object` found, with the schema, by its pointer and the schema's identity."""

        self.branch_lists: dict[tuple[str, int, str, bool], tuple[dict[str, object], tuple[_Node, ...]]] = {}
        """The schemas `_branches` found in each union's `oneOf` or `anyOf`, with the union's schema, by its pointer, its schema's identity, the keyword, and whether every schema was asked for."""

        self.discriminants: dict[
            tuple[str, int, tuple[int, ...]],
            tuple[dict[str, object], tuple[dict[str, object], ...], str | None, dict[str, int]],
        ] = {}
        """The property `_candidates` found to tell the variants of each union apart, if any, with the union's and the variants' schemas and the place of the variant each of its values names, by the union's pointer and the identities of those schemas."""

        self.anchors: dict[tuple[str, str], str] = {}
        """The JSON pointer of the schema each `$anchor` or `$dynamicAnchor` names, by the URI of the schema resource it is in and its name, the first where a resource has a name twice. A schema resource is a schema with an `$id` and what it contains outside other such schemas, and the document's own has the empty URI."""

        self.named: dict[str, str] = {}
        """The JSON pointer of the first schema each `$anchor` or `$dynamicAnchor` names in any schema resource, by its name."""

        self.dynamic: dict[str, dict[str, str]] = {}
        """The JSON pointer of the schema each `$dynamicAnchor` names, by its name, in each schema resource, by the resource's URI."""

        self.outer: dict[str, str] = {}
        """The URI of the schema resource that contains each schema resource, by its URI."""

        self.dynamic_refs: list[str] = []
        """The JSON pointer of each object with a `$dynamicRef`."""

        self.ids: dict[str, str] = {}
        """The JSON pointer of the schema each `$id` names, by its URI, which is resolved against the `$id` of the schema that contains it."""

        self.bases: dict[str, str] = {}
        """The URI a reference in each object inside a schema with an `$id` is resolved against, the `$id` of the nearest such schema, by the object's JSON pointer."""

        self.portables: dict[str, tuple[object, object]] = {}
        """Each object `portable` has replaced the references of, with what it was replaced by, by its JSON pointer."""

        stack: list[tuple[object, str, str]] = [(self.document, "#", "")]

        while stack:
            item, at, base = stack.pop()

            if isinstance(item, dict):
                # A schema's own `$id` begins the schema resource its anchors are in.
                if isinstance(item.get("$id"), str):
                    inner = urllib.parse.urldefrag(_resolved_uri(base, str(item["$id"]))).url
                    self.ids.setdefault(inner, at)
                    self.outer.setdefault(inner, base)
                    base = inner

                for key in ("$anchor", "$dynamicAnchor"):
                    if isinstance(item.get(key), str):
                        self.anchors.setdefault((base, str(item[key])), at)
                        self.named.setdefault(str(item[key]), at)

                if isinstance(item.get("$dynamicAnchor"), str):
                    self.dynamic.setdefault(base, {}).setdefault(str(item["$dynamicAnchor"]), at)

                if isinstance(item.get("$dynamicRef"), str):
                    self.dynamic_refs.append(at)

                if base:
                    self.bases[at] = base

                stack += [(value, _pointer_join(at, key), base) for key, value in item.items()]

            elif isinstance(item, list):
                stack += [(value, _pointer_join(at, index), base) for index, value in enumerate(item)]

    # region --- Schemas and references ---
    def node(self, schema: object, pointer: str) -> _Node:
        """Return a schema as a node, following `$ref`, any deduplication, and any override until the schema is concrete. The annotations beside a `$ref`, such as its `description`, win over those of the schema it reaches, as OpenAPI 3.1 has it, except where `generic_documentation` takes the description and examples of the schema reached. In OpenAPI 3.1, where other keywords beside a `$ref` also constrain the value, the schema is treated as an `allOf` of what the `$ref` reaches and those keywords."""

        num_hops = 0
        annotations: dict[str, object] = {}

        while True:
            override = _ext(schema, "override-schema") if isinstance(schema, dict) else None
            ref = schema.get("$ref", schema.get("$dynamicRef")) if isinstance(schema, dict) else None
            constraining = (
                [key for key in schema if key not in _NOT_CONSTRAINING and not key.startswith("x-")]
                if isinstance(schema, dict) and isinstance(ref, str) and self.siblings_apply
                else []
            )

            if isinstance(schema, dict) and constraining:
                try:
                    reached = self.referenced(str(ref), pointer)

                except _SpecError as error:
                    self.diagnose(
                        error.code, error.level, f"{error} It is treated as allowing any value.", location=pointer
                    )
                    reached = None

                rest = {key: value for key, value in schema.items() if key not in ("$ref", "$dynamicRef", "allOf")}
                schema = rest | {"allOf": [*_array(schema.get("allOf")), *([{"$ref": reached}] if reached else [])]}

                break

            if isinstance(schema, dict) and ("$ref" in schema or "$dynamicRef" in schema):
                beside = {key: schema[key] for key in _ANNOTATIONS if key in schema}
                annotations = beside | annotations

                if self.generic_documentation:
                    annotations |= {key: beside[key] for key in _DOCUMENTING if key in beside}

                schema, pointer = self.follow(schema, pointer)

            elif self.redirects.get(pointer, pointer) != pointer:
                pointer = self.redirects[pointer]
                schema = _pointer_get(self.document, pointer)

            elif isinstance(override, dict):
                schema = override

            else:
                break

            num_hops += 1

            if num_hops > 64:
                self.diagnose(
                    "Schema/DirectlyReferencesSelf",
                    "error",
                    f"The schema at {pointer} only refers to itself through `$ref`, so it is treated as allowing any value.",
                    location=pointer,
                )
                schema = {}

                break

        # A schema of `true`, or none at all, allows any value, and `false` allows none.
        if not isinstance(schema, (dict, bool)) and schema is not None:
            self.diagnose(
                "Reference/NotASchema",
                "error",
                f"The schema at {pointer} is {schema!r:.80}, which is neither a mapping nor a Boolean, so it is treated as allowing any value.",
                location=pointer,
            )
            schema = {}

        concrete: dict[str, object] = {}

        if isinstance(schema, dict):
            concrete = schema

        elif schema is False:
            concrete = {"not": {}}

        if self.generic_documentation:
            annotations = {
                key: value for key, value in annotations.items() if key not in _DOCUMENTING or key not in concrete
            }

        # A part that leads back to the schema through parts and references alone is left out. A variant that does is replaced by the variants the other unions of the cycle have outside it, which are what the union allows by way of that variant.
        cycle = (
            self.in_place_cycles.get(pointer)
            if "allOf" in concrete or "anyOf" in concrete or "oneOf" in concrete
            else None
        )

        if cycle is not None:
            for key in ("allOf", "anyOf", "oneOf"):
                entries = concrete.get(key)

                if isinstance(entries, list):
                    kept = [
                        entry
                        for index, entry in enumerate(entries)
                        if not self._loops(entry, cycle, pointer, key=key, index=index)
                    ]

                    if key != "allOf" and len(kept) < len(entries):
                        kept += self._cycle_variants(cycle, pointer)

                    concrete = {name: value for name, value in concrete.items() if name != key} | (
                        {key: kept} if kept else {}
                    )

        # An `allOf` of parts that only describe arrays, beside `unevaluatedItems`, is one array whose items after the parts' `prefixItems` are those `unevaluatedItems` describes. A part that is itself such an `allOf` is taken as its parts.
        if "unevaluatedItems" in concrete and isinstance(concrete.get("allOf"), list) and "items" not in concrete:
            parts = _array_parts(self, _Node(schema=concrete, pointer=pointer))
            sources = [_Node(schema=concrete, pointer=pointer), *(parts or [])]

            # A merged array has one `contains`, so parts that have more than one are not merged.
            if parts is not None and sum("contains" in source.schema for source in sources) <= 1:
                merged = {key: value for key, value in concrete.items() if key not in ("allOf", "prefixItems")}
                places: list[list[object]] = []

                # An item at a place meets each schema the schema and its parts set for that place.
                for source in sources:
                    for index, item in enumerate(_array(source.schema.get("prefixItems"))):
                        if index == len(places):
                            places.append([])

                        places[index].append(
                            self.portable(item, _pointer_join(pointer, "prefixItems", index))
                            if source is sources[0]
                            else {"$ref": _pointer_join(source.pointer, "prefixItems", index)}
                        )

                if places:
                    merged["prefixItems"] = [group[0] if len(group) == 1 else {"allOf": group} for group in places]

                # An array meets every part, so it has the types all of them allow, the largest of each lower bound such as `minItems`, the smallest of each upper bound such as `maxItems`, and unique items where any of them says so.
                for part in parts:
                    for key, value in part.schema.items():
                        if key == "prefixItems":
                            continue

                        if key not in merged or key in _ANNOTATIONS:
                            merged.setdefault(
                                key,
                                self.portable(value, _pointer_join(part.pointer, key)) if key == "contains" else value,
                            )

                        elif key == "type":
                            allowed = _types_of(part.schema)
                            types = [json_type for json_type in _types_of(merged) if json_type in allowed]
                            merged[key] = types[0] if len(types) == 1 else types

                        elif key == "uniqueItems":
                            merged[key] = merged[key] is True or value is True

                        elif (
                            isinstance(bound := merged[key], int)
                            and isinstance(value, int)
                            and not isinstance(bound, bool)
                            and not isinstance(value, bool)
                        ):
                            merged[key] = max(bound, value) if key.startswith("min") else min(bound, value)

                concrete = merged

        # `unevaluatedItems` applies to the items after the `prefixItems` that `items` would, other than those another keyword evaluates, such as a part of an `allOf` the merge above leaves. A union is handled where its variants are.
        if (
            "unevaluatedItems" in concrete
            and "items" not in concrete
            and "anyOf" not in concrete
            and "oneOf" not in concrete
        ):
            items = self._unevaluated_items(concrete, pointer)

            if items is not None:
                concrete = concrete | {"items": items}

        # Where no other keyword of the schema evaluates properties, `unevaluatedProperties` applies to those `additionalProperties` would. The properties that `then`, `else`, and `dependentSchemas` name are properties of the object too.
        if not any(key in concrete for key in ("allOf", "anyOf", "oneOf")):
            if "unevaluatedProperties" in concrete and "additionalProperties" not in concrete:
                concrete = concrete | {
                    "additionalProperties": self.portable(
                        concrete["unevaluatedProperties"], _pointer_join(pointer, "unevaluatedProperties")
                    )
                }

        return _Node(schema={**concrete, **annotations} if annotations else concrete, pointer=pointer)

    def resolve(self, item: object) -> dict[str, object]:
        """Return an object that may be a `$ref`, such as a parameter or response, with the reference followed."""

        return self.located(item, "#")[0]

    def located(self, item: object, pointer: str) -> tuple[dict[str, object], str]:
        """Return an object that may be a `$ref`, found at `pointer`, with the reference followed, and the JSON pointer of where it ends up."""

        num_hops = 0

        while isinstance(item, dict) and "$ref" in item and num_hops <= 64:
            item, pointer = self.follow(item, pointer)
            num_hops += 1

        if num_hops > 64:
            self.diagnose(
                "Schema/DirectlyReferencesSelf",
                "error",
                f"The object at {pointer} only refers to itself through `$ref`, so it is treated as empty.",
                location=pointer,
            )

        return (item if isinstance(item, dict) and "$ref" not in item else {}), pointer

    def follow(self, item: dict[str, object], at: str) -> tuple[object, str]:
        """Return what a `$ref`, found at the JSON pointer `at`, points to, and the JSON pointer of that, or, where it points outside the OpenAPI document or to nothing, report it and return an empty schema at `at`."""

        ref = str(item.get("$ref", item.get("$dynamicRef")))

        try:
            pointer = self.referenced(ref, at)

            return _pointer_get(self.document, pointer), pointer

        except _SpecError as error:
            self.diagnose(error.code, error.level, f"{error} It is treated as allowing any value.", location=at)

            return {}, at

    def referenced(self, ref: str, at: str) -> str:
        """Return the JSON pointer of what a `$ref` or `$dynamicRef`, found at the JSON pointer `at`, points to. A reference outside the OpenAPI document, or to an anchor it lacks, raises `_SpecError`. The pointer may point to nothing, which following it reports."""

        # A fragment that is a plain name, such as `#node`, names the schema whose `$anchor` or `$dynamicAnchor` it is in the schema resource of the reference, as JSON Schema has it. A `$dynamicRef` that its dynamic scope resolves otherwise is rewritten as a `$ref` before it is resolved, by `bind_dynamic_references`.
        if ref.startswith("#") and ref != "#" and not ref.startswith("#/"):
            return self.anchor(self.bases.get(at, ""), ref[1:])

        # Inside a schema with an `$id`, a reference resolves against that `$id`, as JSON Schema has it, so that `#/properties/a` points into that schema. A fragment that points to nothing there points into the document, as OpenAPI documents often mean it.
        if at in self.bases:
            pointer = self.identified(ref, at)

            if ref.startswith("#"):
                try:
                    _pointer_get(self.document, pointer)

                except _SpecError:
                    return _reference(self.document, {"$ref": ref})

            return pointer

        if not ref.startswith("#") and self.ids:
            return self.identified(ref, at)

        return _reference(self.document, {"$ref": ref})

    def identified(self, ref: str, at: str) -> str:
        """Return the JSON pointer of what a `$ref`, found at the JSON pointer `at`, points to among the schemas of the document that have an `$id`, as JSON Schema resolves it against the `$id` of the nearest schema containing it. A reference to none of them points outside the document."""

        uri, fragment = urllib.parse.urldefrag(_resolved_uri(self.bases.get(at, ""), ref))

        if uri not in self.ids:
            return _reference(self.document, {"$ref": ref})

        if fragment and not fragment.startswith("/"):
            return self.anchor(uri, fragment)

        return self.ids[uri] + urllib.parse.unquote(fragment)

    def anchor(self, resource: str, name: str) -> str:
        """Return the JSON pointer of the schema an anchor names in a schema resource, or, where the resource has no anchor of that name, the first schema with that anchor in any resource, as a document that names each anchor once may mean. An anchor no resource has raises `_SpecError`."""

        anchored = self.anchors.get((resource, name), self.named.get(name))

        if anchored is None:
            raise _SpecError("OAS/ReferenceNotFound", f"The OpenAPI document has no schema with the anchor #{name}.")

        return anchored

    @functools.cached_property
    def id_scoped(self) -> frozenset[str]:
        """Return the JSON pointers of the objects inside a schema with an `$id`, and of those that contain one."""

        ids: set[str] = set()

        # Each pointer's containers are added until one already is, so each object is added once.
        for pointer in self.bases:
            while pointer not in ids:
                ids.add(pointer)

                if pointer == "#":
                    break

                pointer = pointer.rsplit("/", 1)[0]

        return frozenset(ids)

    def portable[T](self, schema: T, pointer: str) -> T:
        """Return a schema found at the JSON pointer `pointer`, to be used at another place, with each `$ref` in it that resolves replaced by the JSON pointer it resolves to there. A schema with no `$id` around or inside it resolves its references the same anywhere, so it is returned as it is."""

        if pointer not in self.id_scoped:
            return schema

        # A list stays a list, an object an object, and any other value is kept.
        return cast(T, self._portable(schema, pointer, names=False))

    def _portable(self, value: object, pointer: str, *, names: bool) -> object:
        """Return the part of a schema at `pointer` with its references replaced as `portable` replaces them. Each key of an object of names, such as `properties`, names a schema, and the values of `enum`, `const`, the examples, `default`, and extensions are data, so they are kept as they are."""

        if not isinstance(value, (dict, list)):
            return value

        # Each object is replaced once however often it is copied, as the object kept beside the result is the very one asked for.
        kept = self.portables.get(pointer)

        if kept is not None and kept[0] is value:
            return kept[1]

        if isinstance(value, list):
            items = [
                self._portable(item, _pointer_join(pointer, index), names=False) for index, item in enumerate(value)
            ]
            self.portables[pointer] = (value, items)

            return items

        portable: dict[str, object] = {}

        for key, item in value.items():
            at = _pointer_join(pointer, key)

            if names:
                portable[key] = self._portable(item, at, names=False)

            elif key == "$ref" and isinstance(item, str):
                portable[key] = self._resolved(item, pointer)

            # A value of a discriminator's `mapping` that is not the name of a schema in `components` is a reference.
            elif key == "discriminator" and isinstance(item, dict) and isinstance(item.get("mapping"), dict):
                mapping = {
                    discriminant: target
                    if _is_component_name(target) or not isinstance(target, str)
                    else self._resolved(target, pointer)
                    for discriminant, target in item["mapping"].items()
                }
                portable[key] = item | {"mapping": mapping}

            elif key in ("enum", "const", "example", "examples", "default") or key.startswith("x-"):
                portable[key] = item

            else:
                portable[key] = self._portable(item, at, names=key in _NAME_MAPS)

        self.portables[pointer] = (value, portable)

        return portable

    def _resolved(self, ref: str, pointer: str) -> str:
        """Return the JSON pointer a reference found in the object at `pointer` points to, or the reference as it is where it points outside the document or names an anchor that no schema has."""

        try:
            return self.referenced(ref, pointer)

        except _SpecError:
            return ref

    # endregion

    # region --- Schemas applied in place ---
    @functools.cached_property
    def in_place_cycles(self) -> dict[str, frozenset[str]]:
        """Return the JSON pointers of the schemas in each cycle that applies a schema to the very value it applies to, through `allOf`, `anyOf`, `oneOf`, and references alone, by the pointer of each schema in it. Each such cycle is reported once, as what it allows is undefined and resolving it never ends."""

        # NOTE(assume): `node` first asks for this after `bind_dynamic_references` has rewritten the document, so the cycles are those of the document as it is resolved.
        edges: dict[str, list[str]] = {}
        stack: list[tuple[object, str]] = [(self.document, "#")]

        # The document is walked once, and a reference and each entry of an `allOf`, `anyOf`, or `oneOf` are edges from the object they are in.
        while stack:
            item, at = stack.pop()

            if isinstance(item, list):
                stack += [(value, _pointer_join(at, index)) for index, value in enumerate(item)]

                continue

            if not isinstance(item, dict):
                continue

            targets = edges.setdefault(at, [])
            ref = item.get("$ref", item.get("$dynamicRef"))

            if isinstance(ref, str):
                try:
                    targets.append(self.referenced(ref, at))

                except _SpecError:
                    pass

            for key in ("allOf", "anyOf", "oneOf"):
                entries = item.get(key)

                if isinstance(entries, list):
                    targets += [_pointer_join(at, key, index) for index in range(len(entries))]

            stack += [(value, _pointer_join(at, key)) for key, value in item.items() if isinstance(value, (dict, list))]

        for target in [target for targets in edges.values() for target in targets]:
            edges.setdefault(target, [])

        # A cycle of references alone is reported where it is followed, and an entry that is its own schema where the schema's unions are checked, so only a longer cycle through an entry is reported here.
        cycles = _cycles(edges)

        for cycle in cycles:
            entries = [
                member
                for member in cycle
                if member.rsplit("/", 2)[-2:-1] in (["allOf"], ["anyOf"], ["oneOf"])
                and member.rsplit("/", 1)[-1].isdigit()
            ]

            entry = _pointer_get(self.document, entries[0]) if entries else None
            direct = (
                len(cycle) == 2
                and isinstance(entry, dict)
                and "$ref" in entry
                and not (
                    self.siblings_apply
                    and any(key not in _NOT_CONSTRAINING and not key.startswith("x-") for key in entry)
                )
            )

            if entries and not direct:
                self.diagnose(
                    "Schema/AppliesItself",
                    "error",
                    f"The schemas at {', '.join(sorted(cycle))} apply one another to the same value through `allOf`, `anyOf`, or `oneOf`, which JSON Schema leaves undefined, so each is treated without the parts that lead back into the cycle, and a union also allows what the other unions of the cycle allow outside it.",
                    location=min(cycle),
                )

        return {member: cycle for cycle in cycles for member in cycle}

    def _loops(self, entry: object, cycle: frozenset[str], pointer: str, *, key: str, index: int) -> bool:
        """Return whether an entry of the `allOf`, `anyOf`, or `oneOf` of the schema at `pointer` is in a cycle of schemas that apply one another in place. The entry may be in the document, or be the `$ref` that a reference with keywords beside it is treated as."""

        return _pointer_join(pointer, key, index) in cycle or self._target(entry, pointer) in cycle

    def _cycle_variants(self, cycle: frozenset[str], pointer: str) -> list[object]:
        """Return, as references, the variants of the unions of a cycle of schemas that apply one another in place, other than the schema at `pointer`, that do not lead back into the cycle."""

        variants: list[object] = []

        for member in sorted(cycle - {pointer}):
            schema = _pointer_get(self.document, member)

            for key in ("anyOf", "oneOf"):
                entries = schema.get(key) if isinstance(schema, dict) else None

                if isinstance(entries, list):
                    variants += [
                        {"$ref": _pointer_join(member, key, index)}
                        for index, entry in enumerate(entries)
                        if not self._loops(entry, cycle, member, key=key, index=index)
                    ]

        return variants

    def _target(self, entry: object, pointer: str) -> str | None:
        """Return the JSON pointer an entry that is only a `$ref` points to, or `None` where the entry is something else or its reference cannot be followed."""

        if not isinstance(entry, dict) or set(entry) != {"$ref"} or not isinstance(entry["$ref"], str):
            return None

        try:
            return self.referenced(entry["$ref"], pointer)

        except _SpecError:
            return None

    def _unevaluated_items(self, schema: dict[str, object], pointer: str) -> object | None:
        """Return the schema of the items after the `prefixItems` of an array with `unevaluatedItems` and no `items`, or `None` where a dynamic reference leaves them unknown.

        An item there is one that `contains`, or a schema applied in place to the array, evaluates, or else one that `unevaluatedItems` describes, so it is any of those. A dynamic reference is not followed, and `None` leaves the items any value."""

        evaluated = self._evaluated_items(schema, pointer, seen=set(), own=False)

        if evaluated is None:
            return None

        contains = (
            [self.portable(schema["contains"], _pointer_join(pointer, "contains"))] if "contains" in schema else []
        )
        unevaluated = self.portable(schema["unevaluatedItems"], _pointer_join(pointer, "unevaluatedItems"))

        return _any_of_items([*contains, *evaluated, unevaluated])

    def _evaluated_items(self, raw: object, pointer: str, *, seen: set[str], own: bool = True) -> list[object] | None:
        """Return the schemas that a schema, and those it applies in place to the same array, evaluate the array's items with, at any place in it.

        These are the `prefixItems`, `items`, `contains`, `unevaluatedItems`, and `additionalItems` of each, leaving out the schema's own where `own` is false. The schemas a schema applies in place are those of its `allOf`, `anyOf`, `oneOf`, `if`, `then`, `else`, and `$ref`. A schema already in `seen` evaluates no other items, so it adds none. Return `None` where one is a dynamic reference, which is not followed."""

        if not isinstance(raw, dict) or pointer in seen:
            return []

        if "$dynamicRef" in raw:
            return None

        seen.add(pointer)
        items: list[object] = []

        # In OpenAPI 3.0 the keywords beside a `$ref` are ignored.
        siblings = "$ref" not in raw or self.siblings_apply

        if own and siblings:
            for name in ("prefixItems", "items", "contains", "unevaluatedItems", "additionalItems"):
                value = raw.get(name)

                if isinstance(value, list):
                    items += [
                        self.portable(item, _pointer_join(pointer, name, index)) for index, item in enumerate(value)
                    ]

                elif value is not None:
                    items.append(self.portable(value, _pointer_join(pointer, name)))

        applied: list[tuple[object, str]] = [self.follow(raw, pointer)] if "$ref" in raw else []

        if siblings:
            for key in ("allOf", "anyOf", "oneOf"):
                entries = raw.get(key)
                applied += [(entry, _pointer_join(pointer, key, index)) for index, entry in enumerate(_array(entries))]

            applied += [(raw[key], _pointer_join(pointer, key)) for key in ("if", "then", "else") if key in raw]

        for schema, at in applied:
            inner = self._evaluated_items(schema, at, seen=seen)

            if inner is None:
                return None

            items += inner

        return items

    # endregion

    # region --- Dynamic references ---
    def bind_dynamic_references(self) -> None:
        """Rewrite each `$dynamicRef` that resolves in its dynamic scope, as JSON Schema has it, as a `$ref` to the schema it resolves to.

        Such a `$dynamicRef` first reaches a schema whose `$dynamicAnchor` is its fragment. It resolves instead to the schema of that `$dynamicAnchor` in the outermost schema resource of its dynamic scope that has one. The scope of a schema reached through the document is the resources that contain it.

        Where a `$ref` into another resource reaches the schema with a scope that resolves it otherwise, the `$ref` points instead to a copy of what it reaches. The copy has the `$dynamicRef` so resolved and every other reference made a JSON pointer into the document. The copies are kept under the document's `x-pristine-sdk-bound`, one for each schema and resolution."""

        bound: dict[str, tuple[str, str]] = {}

        for at in self.dynamic_refs:
            ref = str(cast(dict[str, object], _pointer_get(self.document, at))["$dynamicRef"])
            name = urllib.parse.urldefrag(ref).fragment

            try:
                first = self.referenced(ref, at)
                target = _pointer_get(self.document, first)

            except _SpecError:
                continue

            if name[:1] not in ("", "/") and isinstance(target, dict) and target.get("$dynamicAnchor") == name:
                bound[at] = (name, first)

        if not bound:
            return

        order = sorted(bound)
        copies: list[object] = []
        made: dict[tuple[str, frozenset[tuple[str, str]]], str] = {}
        stack: list[tuple[object, str, str, dict[str, str]]] = [(self.document, "#", "", self.scope(""))]

        while stack:
            item, at, resource, scope = stack.pop()

            if isinstance(item, list):
                stack += [(value, _pointer_join(at, index), resource, scope) for index, value in enumerate(item)]

                continue

            if not isinstance(item, dict):
                continue

            # The dynamic anchors of a schema resource it enters join its scope, behind those of the resources outside it.
            if isinstance(item.get("$id"), str):
                resource = urllib.parse.urldefrag(_resolved_uri(resource, str(item["$id"]))).url
                scope = self.dynamic.get(resource, {}) | scope

            if at in bound:
                name, first = bound[at]
                item["$ref"] = scope.get(name, first)
                del item["$dynamicRef"]

            elif isinstance(item.get("$ref"), str):
                try:
                    target = self.referenced(str(item["$ref"]), at)

                except _SpecError:
                    target = at

                entered = self.bases.get(target, "")
                reached = self.dynamic.get(entered, {}) | scope
                inside = [
                    pointer
                    for pointer in order[
                        bisect.bisect_left(order, target) : bisect.bisect_right(order, target + "/\U0010ffff")
                    ]
                    if pointer == target or pointer.startswith(target + "/")
                ]

                # A reference into another resource needs a copy where its scope resolves one of the `$dynamicRef`s it reaches to another schema than the document's scope does.
                if entered != resource and any(
                    reached.get(bound[pointer][0], bound[pointer][1]) != self.bound_to(pointer, bound)
                    for pointer in inside
                ):
                    names = {bound[pointer][0] for pointer in inside}
                    key = (target, frozenset((name, reached[name]) for name in names if name in reached))

                    if key not in made:
                        made[key] = f"#/x-pristine-sdk-bound/{len(copies)}"
                        copied = self.bound_copy(target, reached=reached, bound=bound)
                        copies.append(copied)
                        stack.append((copied, made[key], entered, reached))

                    item["$ref"] = made[key]

            stack += [(value, _pointer_join(at, key), resource, scope) for key, value in item.items()]

        self.document["x-pristine-sdk-bound"] = copies

    def scope(self, resource: str) -> dict[str, str]:
        """Return the JSON pointer of the schema each dynamic anchor resolves to in a schema resource reached through the document: that of the outermost resource containing it that has the anchor."""

        scope: dict[str, str] = {}

        while True:
            scope |= self.dynamic.get(resource, {})

            if not resource:
                return scope

            resource = self.outer.get(resource, "")

    def bound_to(self, pointer: str, bound: dict[str, tuple[str, str]]) -> str:
        """Return the JSON pointer of the schema a `$dynamicRef` of `bound` resolves to where the document reaches it."""

        name, first = bound[pointer]

        return self.scope(self.bases.get(pointer, "")).get(name, first)

    def bound_copy(self, pointer: str, *, reached: dict[str, str], bound: dict[str, tuple[str, str]]) -> object:
        """Return a copy of the schema at a JSON pointer, with each `$dynamicRef` of `bound` resolved by the dynamic anchors `reached` and every other reference made a JSON pointer into the document."""

        root = copy.deepcopy(_pointer_get(self.document, pointer))

        # A schema is never a map of names, so its parent's key is passed as the key of the map of names it is a value of, which it is where its own key is a name, as in `properties`.
        stack: list[tuple[object, str, str | None]] = [(root, pointer, pointer.rpartition("/")[0].rpartition("/")[2])]

        while stack:
            item, at, member = stack.pop()

            if isinstance(item, list):
                stack += [(value, _pointer_join(at, index), None) for index, value in enumerate(item)]

                continue

            if not isinstance(item, dict):
                continue

            ref = item.get("$ref", item.get("$dynamicRef"))

            if at in bound:
                name, first = bound[at]
                item["$ref"] = reached.get(name, first)

            elif isinstance(ref, str):
                try:
                    item["$ref"] = self.referenced(ref, at)

                except _SpecError:
                    pass

            item.pop("$dynamicRef", None)

            # The references in data, such as examples and defaults, are values, so they are copied as they are.
            data = _data_keys(item, at, member=member)
            within = _names_key(at, member=member)
            stack += [(value, _pointer_join(at, key), within) for key, value in item.items() if key not in data]

        return root

    # endregion

    def operation(self, verb: str, route: str) -> dict[str, object]:
        """Return the operation of an endpoint."""

        item = self.resolve(self.paths.get(route))

        if verb not in item:
            raise _SpecError("Endpoint/NotFound", f"The OpenAPI document has no operation {verb} {route}.")

        return _mapping(item[verb])


# endregion


# endregion


# region ### Schemas ###
# region === Kinds ===
def _types_of(schema: dict[str, object]) -> list[str]:
    """Return the JSON types a schema names, as a list."""

    type_value = schema.get("type")

    if isinstance(type_value, list):
        return [str(part) for part in type_value]

    return [str(type_value)] if type_value is not None else []


def _tuple_lengths(schema: dict[str, object], places: int) -> tuple[int, int]:
    """Return the fewest and the most items an array of `prefixItems` with no other items may have, of its `places`: at least its `minItems`, none by default, and at most its `maxItems`."""

    least = schema.get("minItems")
    most = schema.get("maxItems")
    most = min(most, places) if isinstance(most, int) and not isinstance(most, bool) and most >= 0 else places
    least = min(least, most) if isinstance(least, int) and not isinstance(least, bool) and least >= 0 else 0

    return least, most


def _is_nullable(spec: _Spec, node: _Node, *, known: dict[str, bool] | None = None) -> bool:
    """Return whether a schema allows `null`, in OpenAPI 3.0 or 3.1 style. What each schema checked allows is kept in `known` by its JSON pointer, so that each is checked once, and a schema that contains itself is taken not to allow `null` where it is reached again."""

    schema = node.schema

    if schema.get("nullable") is True or "null" in _types_of(schema) or None in _array(schema.get("enum")):
        return True

    known = {} if known is None else known

    if node.pointer in known:
        return known[node.pointer]

    known[node.pointer] = False

    variants = [
        spec.node(variant, _pointer_join(node.pointer, key, index))
        for key in ("oneOf", "anyOf")
        for index, variant in enumerate(_array(schema.get(key)))
    ]
    parts = [
        spec.node(part, _pointer_join(node.pointer, "allOf", index))
        for index, part in enumerate(_array(schema.get("allOf")))
    ]

    # A variant that allows `null`, or any value, such as `{}`, makes the union allow it.
    nullable = any(
        _is_null(child.schema) or not set(child.schema) - {*_NOT_CONSTRAINING} or _is_nullable(spec, child, known=known)
        for child in variants
    )

    # The parts of an `allOf` without a `type` of its own allow `null` where one of them does and each other allows any value. A part that combines others is checked after the rest, which usually settle it, so that a part that refers back to a union is not checked through it.
    if not nullable and parts and not _types_of(schema):
        ordered = sorted(parts, key=lambda part: not {"allOf", "anyOf", "oneOf"}.isdisjoint(part.schema))
        num_allowing = 0

        for part in ordered:
            if _is_nullable(spec, part, known=known):
                num_allowing += 1

            elif set(part.schema) - {*_NOT_CONSTRAINING}:
                num_allowing = 0
                break

        nullable = num_allowing > 0

    known[node.pointer] = nullable

    return nullable


_TYPE_KEYWORDS = {
    "object": frozenset(
        {
            "properties",
            "required",
            "additionalProperties",
            "patternProperties",
            "propertyNames",
            "minProperties",
            "maxProperties",
            "dependentRequired",
            "dependentSchemas",
            "unevaluatedProperties",
        }
    ),
    "array": frozenset(
        {
            "items",
            "prefixItems",
            "minItems",
            "maxItems",
            "uniqueItems",
            "contains",
            "minContains",
            "maxContains",
            "unevaluatedItems",
        }
    ),
    "number": frozenset({"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf"}),
    "string": frozenset({"minLength", "maxLength", "pattern"}),
}
"""The keywords that describe only values of one JSON type, by that type."""


def _is_null(schema: dict[str, object]) -> bool:
    """Return whether a schema allows only `null`."""

    return (
        _types_of(schema) == ["null"]
        or schema.get("const", 0) is None
        and "const" in schema
        or schema.get("enum") == [None]
    )


def _kind(spec: _Spec, node: _Node) -> str:
    """Return the kind of a schema: `union`, `single` for a union of one variant besides `null`, `allof`, `literal`, `array`, `map`, `object`, `unknown_object` for an object that allows any properties, `file`, a scalar type, `null`, or `unknown`."""

    # NOTE(perf): The kind of a schema is asked many times, as by each variant of a union it is in, so it is kept by the schema and its pointer. The schema itself is kept beside it, so that another schema made later at the same address is not taken for it.
    key = (node.pointer, id(node.schema))
    kept = spec.kinds.get(key)

    if kept is not None and kept[0] is node.schema:
        return kept[1]

    kind = _uncached_kind(spec, node)
    spec.kinds[key] = (node.schema, kind)

    return kind


def _uncached_kind(spec: _Spec, node: _Node) -> str:
    """Return the kind of a schema, as `_kind` does, without the kinds already found."""

    schema = node.schema

    if _ext(schema, "any") is True:
        return "unknown"

    # A `oneOf` or `anyOf` beside properties whose variants only require properties, as `oneOf: [{required: [a]}, {required: [b]}]` does, adds no shape to the schema's own. A variant may also say that it is an object, as the properties already do.
    variants = [*_array(schema.get("oneOf")), *_array(schema.get("anyOf"))]
    requires_only = bool(_mapping(schema.get("properties")) and variants) and all(
        isinstance(variant, dict)
        and set(variant) <= {"required", "title", "description", "type"}
        and _types_of(variant) in ([], ["object"])
        for variant in variants
    )

    if ("oneOf" in schema or "anyOf" in schema) and not requires_only:
        remaining = _variants(spec, node)

        if not remaining:
            return "null"

        if len(remaining) == 1:
            return "single"

        return "literal" if _literal_union(spec, node) else "union"

    if "allOf" in schema:
        return "allof"

    if _enum_values(schema) is not None:
        return "literal"

    present = [part for part in _types_of(schema) if part != "null"]

    if len(present) > 1:
        return "union"

    kind = present[0] if present else None

    if kind is None:
        # A schema whose only type is `null` allows only `null`, whatever keywords of other types it has.
        if _types_of(schema):
            return "null"

        # A schema without a `type` whose keywords describe values of more than one type, such as `minimum` beside `properties`, allows each of them.
        if sum(bool(keys & schema.keys()) for keys in _TYPE_KEYWORDS.values()) > 1:
            return "unknown"

        if "properties" in schema:
            kind = "object"

        elif "items" in schema:
            kind = "array"

        elif _is_null(schema):
            return "null"

        else:
            return "unknown"

    # OpenAPI 3.0 marks a file with `format: binary`, and 3.1 with a `contentMediaType` and no `contentEncoding`.
    if kind == "string" and (
        schema.get("format") == "binary" or ("contentMediaType" in schema and "contentEncoding" not in schema)
    ):
        return "file"

    if kind == "object":
        properties = schema.get("properties") or {}
        additional = schema.get("additionalProperties")

        # An object whose other properties are only those whose keys match patterns of `patternProperties` maps the keys to the values those patterns describe.
        if not properties and (
            (isinstance(additional, dict) and additional != {})
            or (additional is False and _mapping(schema.get("patternProperties")))
        ):
            return "map"

        if not properties and additional in (None, True, {}) and _ext(schema, "empty-object") is not True:
            return "map" if additional is not None else "unknown_object"

        return "object"

    return kind


def _type_inferred(spec: _Spec, node: _Node) -> bool:
    """Return whether a schema is treated as an object or an array only from keywords of that type, as one with `properties` or `items` is. That is where no type is named by it, a part of its `allOf`, or a schema it is a variant or part of. JSON Schema allows a value of any other type there as well."""

    in_document = _document_schema(spec, node)

    if _names_type(spec, in_document, unions=True):
        return False

    # A part of a `oneOf`, `anyOf`, or `allOf` must also meet the schema it is a part of, so a type that schema names is its type.
    tokens = node.pointer.split("/")

    while len(tokens) > 2 and tokens[-2] in ("oneOf", "anyOf", "allOf") and tokens[-1].isdigit():
        tokens = tokens[:-2]

        if _names_type(spec, _document_schema(spec, spec.node({}, "/".join(tokens)))):
            return False

    kind = _kind(spec, in_document)
    kind = _kind(spec, _merge_all_of(spec, in_document)) if kind == "allof" else kind

    return kind in ("object", "array", "map", "unknown_object")


def _document_schema(spec: _Spec, node: _Node) -> _Node:
    """Return the schema the document has at a node's place, or the node itself where its place is not in the document. A schema merged from the parts of its `allOf` is an object by its merging, so the schema the document has there is the one that says whether a type is named."""

    try:
        return spec.node(_pointer_get(spec.document, node.pointer), node.pointer)

    except _SpecError:
        return node


def _names_type(spec: _Spec, node: _Node, *, unions: bool = False) -> bool:
    """Return whether a schema or a part of its `allOf` names a type, or, where `unions` is true, has a `oneOf` or `anyOf`, whose variants decide its type."""

    stack = [node]
    seen: set[str] = set()

    while stack:
        part = stack.pop()

        if part.pointer in seen:
            continue

        seen.add(part.pointer)

        if _types_of(part.schema) or unions and ("oneOf" in part.schema or "anyOf" in part.schema):
            return True

        stack += [
            spec.node(part_schema, _pointer_join(part.pointer, "allOf", index))
            for index, part_schema in enumerate(_array(part.schema.get("allOf")))
        ]

    return False


def _parts(spec: _Spec, node: _Node) -> list[_Node]:
    """Return a schema and each schema it is made of through `allOf`, `oneOf`, and `anyOf`, at any depth."""

    parts: list[_Node] = []
    stack = [node]
    seen: set[str] = set()

    while stack:
        part = stack.pop()

        if part.pointer in seen:
            continue

        seen.add(part.pointer)
        parts.append(part)
        stack += [
            spec.node(part_schema, _pointer_join(part.pointer, key, index))
            for key in ("allOf", "oneOf", "anyOf")
            for index, part_schema in enumerate(_array(part.schema.get(key)))
        ]

    return parts


# endregion


# region === Parts ===
def _merge_all_of(spec: _Spec, node: _Node, *, within: frozenset[str] = frozenset()) -> _Node:
    """Return a schema with its `allOf` parts merged into one object, or else the schema as it is. They are merged where every part is an object or describes no type, and the schema or a part is an object.

    A part that is a union of objects, or of such unions, is distributed, so that `allOf: [Base, oneOf: [A, B]]` becomes the union of `Base` with `A` and `Base` with `B`. A variant of no type another part allows is left out, and so is a union whose other variants each allow any object.

    A property or a pattern of `patternProperties` that several parts have meets each of their schemas. The merged schema allows `null` only where every part does. A part that `within` names, as the schema itself or one being merged around it, is left out, and a schema several parts reach is met once."""

    # NOTE(perf): A schema merged with nothing merged around it is kept, as `_kind` keeps kinds, so that a chain of `allOf` is merged once rather than once for each schema that reaches it. One that merges nothing is kept as `None`, and the node provided is returned.
    if within:
        return _uncached_merge(spec, node, within=within)

    key = (node.pointer, id(node.schema))
    kept = spec.merged.get(key)

    if kept is None or kept[0] is not node.schema:
        merged = _uncached_merge(spec, node, within=within)
        kept = (node.schema, None if merged is node else merged)
        spec.merged[key] = kept

    return node if kept[1] is None else kept[1]


def _uncached_merge(spec: _Spec, node: _Node, *, within: frozenset[str]) -> _Node:
    """Return a schema with its `allOf` parts merged, as `_merge_all_of` does, without the schemas already merged."""

    raw = _array(node.schema.get("allOf"))
    within |= {node.pointer}
    stack = [spec.node(part, _pointer_join(node.pointer, "allOf", index)) for index, part in enumerate(raw)][::-1]
    unique: dict[str, _Node] = {}

    while stack:
        part = stack.pop()

        if part.pointer in within or part.pointer in unique:
            continue

        # A part with no keyword but its own `allOf` applies each of its parts, which are taken in its place.
        if set(part.schema) == {"allOf"}:
            within |= {part.pointer}
            stack += [
                spec.node(part_schema, _pointer_join(part.pointer, "allOf", index))
                for index, part_schema in enumerate(_array(part.schema["allOf"]))
            ][::-1]

            continue

        unique[part.pointer] = part

    parts = list(unique.values())
    absorbed: list[_Node] = []
    possible: list[_Node] = []

    # Each union is checked against the types every other part allows. The parts of an `allOf` allow few distinct sets of types, so each set is counted once, without `null`, as the merged schema allows `null` only where every part does.
    allowed = {part.pointer: _allowed_types(spec, part) for part in parts}
    limit_counts = Counter(types - {"null"} for types in allowed.values() if types is not None)
    start = 0

    # The parts before a union that was found are not unions, so each search for the next union starts where the last one stopped.
    while (
        union := next(
            (
                index
                for index in range(start, len(parts))
                if "oneOf" in parts[index].schema or "anyOf" in parts[index].schema
            ),
            None,
        )
    ) is not None:
        own_types = allowed[parts[union].pointer]
        limits = limit_counts - Counter([own_types - {"null"}]) if own_types is not None else limit_counts

        # A variant that is itself a union of objects is taken as its variants, so that `anyOf: [oneOf: [A, B], oneOf: [C]]` yields `A`, `B`, and `C`, each once.
        leaves: list[_Node] = []
        pending = _variants(spec, parts[union])[::-1]
        seen: set[str] = set()

        while pending:
            variant = pending.pop()

            if variant.pointer in seen:
                continue

            seen.add(variant.pointer)
            inner = _variants(spec, variant) if _kind(spec, variant) in ("union", "single") else []

            if inner and all(_kind(spec, child) in ("object", "allof", "union", "single") for child in inner):
                pending += inner[::-1]

            else:
                leaves.append(variant)

        # A variant of no type that another part allows matches no value but `null`, which the merged schema allows only where every part does, so it is left out.
        possible = [
            variant
            for variant in leaves
            if (types := _allowed_types(spec, variant)) is None or all(types & limit for limit in limits)
        ]

        # A union whose variants that may match each allow any object adds only that the value is an object, so the other parts are merged without it.
        if not possible or not all(
            _kind(spec, variant) == "unknown_object"
            and all(key in ("type", "nullable", *_NOT_CONSTRAINING) or key.startswith("x-") for key in variant.schema)
            for variant in possible
        ):
            break

        absorbed.append(parts.pop(union))
        start = union

    if union is not None:
        rest = [_part_ref(spec, part) for index, part in enumerate(parts) if index != union]

        if not all(_kind(spec, variant) in ("object", "allof") for variant in possible):
            return node

        # Each variant, with the properties beside the union that `_variants` assigns it, keeps the name of the schema it is, as it would in the union alone. A variant that no value matches together with the other parts is left out.
        variants = [
            {"allOf": [*rest, _part_ref(spec, variant)]}
            | ({"title": title} if (title := variant.schema.get("title") or _component_name(variant.pointer)) else {})
            for index, variant in enumerate(possible)
            if not _contradicts(
                spec,
                _Node(
                    schema={"allOf": [*rest, _part_ref(spec, variant)]},
                    pointer=_pointer_join(node.pointer, "oneOf", index),
                ),
            )
        ]

        if not variants:
            return node

        others = {key: value for key, value in node.schema.items() if key != "allOf"}
        nullable = all(_is_nullable(spec, part) for part in (*parts, *absorbed))

        return _Node(
            schema={**others, "oneOf": variants, **({"nullable": True} if nullable else {})}, pointer=node.pointer
        )

    merged: dict[str, object] = {key: value for key, value in node.schema.items() if key != "allOf"}
    places: dict[str, list[tuple[object, str]]] = {}
    patterns = {
        pattern: [spec.portable(rule, _pointer_join(node.pointer, "patternProperties", pattern))]
        for pattern, rule in _mapping(merged.get("patternProperties")).items()
    }
    conditional: dict[str, object] = {}
    required: dict[str, None] = {}
    merged_types = [json_type for json_type in _types_of(merged) if json_type != "null"]

    # The parts are merged as one object only where the schema or one of them is an object, as a schema of another type is not one.
    if merged_types and "object" not in merged_types:
        return node

    # The kind of `merged` is found afresh, not kept, as the parts are merged into it after.
    objects = (
        bool(merged_types)
        or bool(absorbed)
        or _uncached_kind(spec, _Node(schema=merged, pointer=node.pointer))
        in (
            "object",
            "map",
            "unknown_object",
        )
    )

    for part in parts:
        inner = _merge_all_of(spec, part, within=within) if "allOf" in part.schema else part
        schema = inner.schema

        # A part whose own `allOf` cannot be merged, such as one of a string, is not an object either.
        if "allOf" in schema:
            return node

        # A part of another kind, such as an enum without a `type`, is not merged as an object. A part whose types are `object` and `null` is an object that may be null.
        declared = schema.get("type")
        types = {declared} if isinstance(declared, str) else set(_strings(declared))

        if (types - {"object", "null"} and not schema.get("properties")) or _kind(spec, inner) not in (
            "object",
            "allof",
            "map",
            "unknown_object",
            "unknown",
        ):
            return node

        objects = objects or _kind(spec, inner) != "unknown"
        own_properties = _mapping(part.schema.get("properties"))

        # A part merged from its own `allOf` has properties at no place of the document, which are already references to where they are. Only those the part names itself are where `at` points.
        for name, prop in _mapping(schema.get("properties")).items():
            at = _pointer_join(inner.pointer, "properties", name)
            places.setdefault(name, []).append(
                (_property_ref(spec, prop, at) if own_properties.get(name) is prop else prop, at)
            )

        # A property that only a conditional subschema of a part names may be sent too.
        for branch_schema, branch_at in _conditional_branches(schema, inner.pointer):
            branch = spec.node(branch_schema, branch_at)

            for name, prop in _mapping(branch.schema.get("properties")).items():
                conditional.setdefault(
                    name, _property_ref(spec, prop, _pointer_join(branch.pointer, "properties", name))
                )

        required |= dict.fromkeys(_strings(schema.get("required")))

        for key in ("description", "title"):
            if key in schema and key not in merged:
                merged[key] = schema[key]

        if "additionalProperties" in schema and "additionalProperties" not in merged:
            merged["additionalProperties"] = spec.portable(
                schema["additionalProperties"], _pointer_join(inner.pointer, "additionalProperties")
            )

        for pattern, rule in _mapping(schema.get("patternProperties")).items():
            patterns.setdefault(pattern, []).append(
                spec.portable(rule, _pointer_join(inner.pointer, "patternProperties", pattern))
            )

    if not objects:
        return node

    # A property whose name matches a pattern that the schema or a part has meets the schema of each that has it.
    if patterns:
        merged["patternProperties"] = {
            pattern: schemas[0] if len(schemas) == 1 else {"allOf": schemas} for pattern, schemas in patterns.items()
        }

    # A property the schema names as well as a part is a reference to where it is, so that it can be merged with the part's.
    for name, prop in _mapping(merged.get("properties")).items():
        at = _pointer_join(node.pointer, "properties", name)
        places[name] = [*places[name], (_property_ref(spec, prop, at), at)] if name in places else [(prop, at)]

    properties = {name: _same_property(spec, entries) for name, entries in places.items()}
    properties |= {name: prop for name, prop in conditional.items() if name not in properties}

    # Where no part sets `additionalProperties`, the properties that no part names are those `unevaluatedProperties` describes.
    if "unevaluatedProperties" in merged and "additionalProperties" not in merged:
        merged["additionalProperties"] = spec.portable(
            merged["unevaluatedProperties"], _pointer_join(node.pointer, "unevaluatedProperties")
        )

    required |= dict.fromkeys(_strings(merged.get("required")))
    merged["type"] = "object"
    merged["properties"] = properties
    merged["required"] = list(required)

    if parts and all(_is_nullable(spec, part) for part in (*parts, *absorbed)):
        merged["nullable"] = True

    return _Node(schema=merged, pointer=node.pointer)


def _part_ref(spec: _Spec, part: _Node) -> object:
    """Return a reference to a part of an `allOf` at its pointer, or the part itself where the document has another schema or none there, as for one merged or distributed from parts."""

    try:
        reached = spec.node(_pointer_get(spec.document, part.pointer), part.pointer).schema

    except _SpecError:
        reached = None

    return {"$ref": part.pointer} if reached == part.schema else spec.portable(part.schema, part.pointer)


def _contradicts(spec: _Spec, node: _Node) -> bool:
    """Return whether no value matches a schema whose `allOf` parts merge into one object, as where the parts limit a property it requires to values or types of which none is in all of them."""

    merged = _merge_all_of(spec, node)

    if merged is node or _kind(spec, merged) != "object":
        return False

    properties = _mapping(merged.schema.get("properties"))

    # A property that several parts name meets each of their schemas, which are the parts of its `allOf`.
    for name in _strings(merged.schema.get("required")):
        if name not in properties:
            continue

        at = _pointer_join(merged.pointer, "properties", name)
        prop = spec.node(properties[name], at)
        places = [
            spec.node(part_schema, _pointer_join(prop.pointer, "allOf", index))
            for index, part_schema in enumerate(_array(prop.schema.get("allOf")))
        ]
        enum_sets = [
            set(values)
            for place in places
            if (values := _enum_values(place.schema)) is not None
            and all(isinstance(value, (str, int, float)) for value in values)
        ]
        types = [allowed for place in places if (allowed := _allowed_types(spec, place)) is not None]
        nullable = bool(places) and all(_is_nullable(spec, place) for place in places)

        if (enum_sets and not set.intersection(*enum_sets) and not nullable) or (
            types and not frozenset.intersection(*types)
        ):
            return True

    return False


def _property_ref(spec: _Spec, prop: object, at: str) -> object:
    """Return the schema of a property at a JSON pointer as a reference. It is the property's own `$ref` where nothing beside it constrains the value, so that a model it refers to is still recognized. Otherwise it is a reference to the property where it is, which has one pointer however often the schema is merged, or the property itself where the document has it at no such place, as in a schema merged from parts."""

    if isinstance(prop, dict) and "$ref" in prop and not set(prop) - {"$ref", *_NOT_CONSTRAINING}:
        return spec.portable(prop, at)

    try:
        located = _pointer_get(spec.document, at) is prop

    except _SpecError:
        located = False

    return {"$ref": at} if located else prop


def _same_property(spec: _Spec, places: list[tuple[object, str]]) -> object:
    """Return the schema of a property that one or more schemas of an object name, each with its pointer: an `allOf` of them where there are several, as the value meets each, or else the one. A schema that several of them reach is met once, so that a union they share is not merged with itself. Where they are not all objects, whose properties merge in order, the last is first, as the targets type such an `allOf` by its first part."""

    reached: dict[str, tuple[object, str]] = {}

    for prop, at in places:
        reached.setdefault(spec.node(prop, at).pointer, (prop, at))

    places = list(reached.values())

    if len(places) == 1:
        return places[0][0]

    nodes = [spec.node(prop, at) for prop, at in places]

    # An `allOf` is an object where its parts merge into one.
    objects = all(
        _kind(spec, prop_node) in ("object", "unknown_object")
        or (_kind(spec, prop_node) == "allof" and _merge_all_of(spec, prop_node) is not prop_node)
        for prop_node in nodes
    )

    return {"allOf": [prop for prop, _ in (places if objects else reversed(places))]}


def _conditional_branches(schema: dict[str, object], pointer: str) -> list[tuple[object, str]]:
    """Return the subschemas of a schema at a JSON pointer that apply to a value only in some cases, under `if`, `then`, `else`, or `dependentSchemas`, each with its pointer."""

    return [(schema[key], _pointer_join(pointer, key)) for key in ("if", "then", "else") if key in schema] + [
        (branch_schema, _pointer_join(pointer, "dependentSchemas", name))
        for name, branch_schema in _mapping(schema.get("dependentSchemas")).items()
    ]


def _cycles[K](edges: dict[K, list[K]]) -> list[frozenset[K]]:
    """Return each set of two or more nodes of a graph that all reach one another, `edges` listing the nodes that each node points to. Every node a node points to is a key of `edges` too."""

    # Tarjan's algorithm finds the strongly connected nodes in one pass over the edges, without recursion.
    index: dict[K, int] = {}
    low: dict[K, int] = {}
    stack: list[K] = []
    on_stack: set[K] = set()
    cycles: list[frozenset[K]] = []

    for start in edges:
        if start in index:
            continue

        work = [(start, 0)]

        while work:
            key, position = work.pop()

            if position == 0:
                index[key] = low[key] = len(index)
                stack.append(key)
                on_stack.add(key)

            if position < len(edges[key]):
                work.append((key, position + 1))
                target = edges[key][position]

                if target not in index:
                    work.append((target, 0))

                elif target in on_stack:
                    low[key] = min(low[key], index[target])

                continue

            if low[key] == index[key]:
                members: set[K] = set()

                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    members.add(member)

                    if member == key:
                        break

                if len(members) > 1:
                    cycles.append(frozenset(members))

            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[key])

    return cycles


def _any_of_items(schemas: list[object]) -> object:
    """Return a schema of an item that any of some schemas allows: `false` where none allows one, any value where one allows any, or else the one schema or an `anyOf` of them."""

    allowing = [item for item in schemas if item is not False]

    if not allowing:
        return False

    if any(item is True or item == {} for item in allowing):
        return {}

    return allowing[0] if len(allowing) == 1 else {"anyOf": allowing}


_ARRAY_KEYS = frozenset(
    {
        "type",
        "prefixItems",
        "minItems",
        "maxItems",
        "uniqueItems",
        "contains",
        "minContains",
        "maxContains",
        *_ANNOTATIONS,
    }
)
"""The keywords of a part of an `allOf` that only describes arrays, which the parts of an array beside `unevaluatedItems` are merged by."""


def _array_parts(spec: _Spec, node: _Node, *, within: frozenset[str] = frozenset()) -> list[_Node] | None:
    """Return the parts of a schema's `allOf`, each of which only describes arrays. A part that is itself an `allOf` beside keywords that only describe arrays becomes those keywords and its own parts. Return `None` where a part describes something else, or is a schema being expanded, which `within` names."""

    within |= {node.pointer}
    parts: list[_Node] = []

    for index, raw in enumerate(_array(node.schema.get("allOf"))):
        part = spec.node(raw, _pointer_join(node.pointer, "allOf", index))
        own = {key: value for key, value in part.schema.items() if key != "allOf"}

        if part.pointer in within or not set(own) <= _ARRAY_KEYS:
            return None

        parts.append(_Node(schema=own, pointer=part.pointer))

        if "allOf" in part.schema:
            inner = _array_parts(spec, part, within=within)

            if inner is None:
                return None

            parts += inner

    return parts


def _applied(spec: _Spec, node: _Node, *, within: frozenset[str] = frozenset()) -> list[dict[str, object]]:
    """Return the parts of a schema's `allOf`, and the parts of theirs, each of which applies to every value of the schema. A part that is a schema being followed, which `within` names, is left out."""

    within |= {node.pointer}
    applied: list[dict[str, object]] = []

    for index, part in enumerate(_array(node.schema.get("allOf"))):
        child = spec.node(part, _pointer_join(node.pointer, "allOf", index))

        if child.pointer not in within:
            applied += [child.schema, *_applied(spec, child, within=within)]

    return applied


_SHAPING_KEYS = frozenset(
    {
        "properties",
        "required",
        "additionalProperties",
        "patternProperties",
        "items",
        "prefixItems",
        "oneOf",
        "anyOf",
        "enum",
        "const",
        "if",
        "then",
        "else",
        "dependentSchemas",
        "dependentRequired",
        "unevaluatedProperties",
    }
)
"""The keywords beside an `allOf` that change the shape of what its parts allow, so that the schema is not one of its parts with annotations."""


def _sole_part(spec: _Spec, node: _Node) -> _Node | None:
    """Return the one part of a schema's `allOf` where the schema adds nothing to its shape, as `allOf: [$ref]` beside `nullable` or a description does, or `None` where it is not such a schema. A `type` beside a part that describes no type, such as `type: string` beside `minLength`, adds the type."""

    parts = _array(node.schema.get("allOf"))

    if len(parts) != 1 or _SHAPING_KEYS & node.schema.keys():
        return None

    part = spec.node(parts[0], _pointer_join(node.pointer, "allOf", 0))

    return None if _types_of(node.schema) and _kind(spec, part) == "unknown" else part


def _constrained_part(spec: _Spec, node: _Node, *, named: Container[str] = ()) -> _Node:
    """Return the first part of a schema's `allOf` whose parts do not merge into one object, with the schema's own keywords, which constrain it too, at the schema's pointer. A first part that names only a type is passed over for the next part of that type, such as `type: string` beside a reference to a `date-time` string. A part that is a type of its own, which `named` names, is returned as it is, so that it keeps its name."""

    parts = [
        spec.node(part, _pointer_join(node.pointer, "allOf", index))
        for index, part in enumerate(_array(node.schema.get("allOf")))
    ]
    first = parts[0]
    types = set(_types_of(first.schema))

    # A part that says only its type constrains no more than another part of that type does.
    if types and all(key == "type" or key in _NOT_CONSTRAINING or key.startswith("x-") for key in first.schema):
        first = next(
            (part for part in parts[1:] if _types_of(part.schema) and set(_types_of(part.schema)) <= types), first
        )

    if first.pointer in named:
        return first

    own = {key: value for key, value in node.schema.items() if key != "allOf"}

    return _Node(schema=spec.portable(first.schema, first.pointer) | own, pointer=node.pointer)


# endregion


# region === Unions, maps, and enums ===
def _component_name(pointer: str) -> str | None:
    """Return the name of the schema at a JSON pointer where it is one of `#/components/schemas`, not one inside it, or `None` where it is not."""

    named = re.fullmatch(r"#/components/schemas/([^/]+)", pointer)

    return named[1].replace("~1", "/").replace("~0", "~") if named else None


def _only_nullable(schema: dict[str, object]) -> bool:
    """Return whether a schema says only `nullable: true` besides annotations. OpenAPI 3.0 has no `null` type, so such a variant of a union allows `null` beside the others, though `nullable` without a `type` allows any value by the letter of the specification."""

    return schema.get("nullable") is True and all(
        word in _NOT_CONSTRAINING or word == "nullable" or word.startswith("x-") for word in schema
    )


def _objects(spec: _Spec, node: _Node, seen: frozenset[str] = frozenset()) -> bool:
    """Return whether a schema is an object, or a union whose every variant is one, at any depth, a union that refers back to itself being none."""

    kind = _kind(spec, node)

    if kind in ("union", "single"):
        return node.pointer not in seen and all(
            _objects(spec, variant, seen | {node.pointer}) for variant in _variants(spec, node)
        )

    return kind in ("object", "allof")


def _variants(spec: _Spec, node: _Node) -> list[_Node]:
    """Return the variants of a union, as `_uncached_variants` does, kept as `_kind` keeps kinds."""

    key = (node.pointer, id(node.schema))
    kept = spec.variant_lists.get(key)

    if kept is not None and kept[0] is node.schema:
        return list(kept[1])

    variants = _uncached_variants(spec, node)
    spec.variant_lists[key] = (node.schema, tuple(variants))

    return variants


def _branches(spec: _Spec, node: _Node, key: str, *, every: bool = False) -> list[_Node]:
    """Return the schemas a union's `oneOf` or `anyOf` lists, each at its place and in the order of the list, kept as `_kind` keeps kinds. Only the schemas that are objects are returned, unless `every` is true."""

    cache_key = (node.pointer, id(node.schema), key, every)
    kept = spec.branch_lists.get(cache_key)

    if kept is None or kept[0] is not node.schema:
        branches = [
            spec.node(child, _pointer_join(node.pointer, key, index))
            for index, child in enumerate(_array(node.schema.get(key)))
            if every or isinstance(child, dict)
        ]
        kept = (node.schema, tuple(branches))
        spec.branch_lists[cache_key] = kept

    return list(kept[1])


def _candidates(spec: _Spec, node: _Node, *, variants: list[_Node], value: object) -> list[_Node]:
    """Return the variants of a union that a value may match: where every variant other than `null` requires a property whose constant string tells it from the others, the one variant the value's property names, or none, and otherwise every variant.

    Args:
        spec (_Spec): The OpenAPI spec.

        node (_Node): The union.

        variants (list[_Node]): The variants of the union, in their order.

        value (object): The value.

    Returns:
        The variants that may match the value, in their order."""

    # NOTE(perf): Each value of a union is matched against its variants, and a test makes a value of each variant, so a union whose variants a constant tells apart would be checked once for each pair of variants. What tells them apart is found once for each union and its list of variants, which are kept beside it as `_kind` keeps the schema.
    schemas = tuple(variant.schema for variant in variants)
    key = (node.pointer, id(node.schema), tuple(map(id, schemas)))
    kept = spec.discriminants.get(key)

    if kept is None or kept[0] is not node.schema or any(a is not b for a, b in zip(kept[1], schemas, strict=True)):
        constants: dict[int, dict[str, str]] = {}

        for place, variant in enumerate(variants):
            if _only_nullable(variant.schema):
                continue

            required = set(_strings(variant.schema.get("required")))
            props = _mappings(variant.schema.get("properties"))
            constants[place] = {}

            # A required property whose `const`, or `enum` of one value, is a string names the variant.
            for name in required & props.keys():
                allowed = [props[name]["const"]] if "const" in props[name] else _array(props[name].get("enum"))

                if len(allowed) == 1 and isinstance(allowed[0], str):
                    constants[place][name] = allowed[0]

        names = (
            sorted(set.intersection(*(set(variant_constants) for variant_constants in constants.values())))
            if constants
            else []
        )
        tells = next(
            (
                name
                for name in names
                if len({variant_constants[name] for variant_constants in constants.values()}) == len(constants)
            ),
            None,
        )
        places = (
            {variant_constants[tells]: place for place, variant_constants in constants.items()}
            if tells is not None
            else {}
        )
        kept = (node.schema, schemas, tells, places)
        spec.discriminants[key] = kept

    _, _, tells, places = kept

    if tells is None or not isinstance(value, dict) or not isinstance(value.get(tells), str):
        return variants

    place = places.get(value[tells])

    return [variants[place]] if place is not None else []


def _uncached_variants(spec: _Spec, node: _Node) -> list[_Node]:
    """Return the variants of a union other than `null` and the union itself, with the pointer of each.

    Where the union names properties of its own, or patterns of `patternProperties`, beside its `oneOf` or `anyOf`, each object variant has them too, as JSON Schema applies both, and so does each variant that is itself a union, for its own object variants. Such a variant is at its place in the union, so that a schema it refers to keeps its own type, and takes the name of that schema as its title where it has none.

    The union's `unevaluatedProperties` describes the properties that neither names, where the variant has no `additionalProperties`, and its `unevaluatedItems` the items of an array variant with no `items` that nothing else evaluates."""

    key = "oneOf" if "oneOf" in node.schema else "anyOf"
    own = _mapping(node.schema.get("properties"))
    shared = {
        name: _property_ref(spec, prop, _pointer_join(node.pointer, "properties", name)) for name, prop in own.items()
    }
    required = _strings(node.schema.get("required"))
    patterns = {
        pattern: spec.portable(rule, _pointer_join(node.pointer, "patternProperties", pattern))
        for pattern, rule in _mapping(node.schema.get("patternProperties")).items()
    }

    # An `allOf` beside the union applies to each variant too, so where its parts merge as one object, the properties they name are beside the union's own.
    if "allOf" in node.schema:
        base = _merge_all_of(
            spec,
            _Node(
                schema={name: value for name, value in node.schema.items() if name not in ("oneOf", "anyOf")},
                pointer=node.pointer,
            ),
        )

        if not {"allOf", "oneOf"} & base.schema.keys():
            shared = {
                name: shared[name] if prop is own.get(name) else prop
                for name, prop in _mapping(base.schema.get("properties")).items()
            }
            required = _strings(base.schema.get("required"))

    unevaluated: dict[str, object] = {}

    if "unevaluatedProperties" in node.schema:
        unevaluated = {
            "unevaluatedProperties": spec.portable(
                node.schema["unevaluatedProperties"], _pointer_join(node.pointer, "unevaluatedProperties")
            )
        }

    variants = []

    # An `anyOf` keeps what each variant that matches evaluates, and a `oneOf` only what the one that matches does. Each list is `None` where it has a dynamic reference.
    beside: list[list[object] | None] = []

    if "unevaluatedItems" in node.schema:
        own_keywords = {name: value for name, value in node.schema.items() if name not in (key, "unevaluatedItems")}
        beside.append(spec._evaluated_items(own_keywords, node.pointer, seen=set()))

        if key == "anyOf":
            beside += [
                spec._evaluated_items(entry, _pointer_join(node.pointer, key, index), seen=set())
                for index, entry in enumerate(_array(node.schema.get(key)))
            ]

    for index, variant in enumerate(_array(node.schema.get(key))):
        at = _pointer_join(node.pointer, key, index)
        child = spec.node(variant, at)

        if _is_null(child.schema) or _only_nullable(child.schema) or child.pointer == node.pointer:
            continue

        kind = _kind(spec, child)
        nested = kind in ("union", "single")

        if (shared or required or unevaluated or patterns) and (
            nested or kind in ("object", "allof", "unknown_object")
        ):
            properties = dict(shared)

            # A variant at its place in the union gains the properties beside its own, and a property both name meets both schemas. So does a variant that is a union, which is not made an object, as it passes them only to its own object variants. Another variant that refers elsewhere is an `allOf` of what it refers to, merged as one object under the name of that schema.
            if child.pointer == at or nested:
                where = child.pointer
                title = None if where == at else child.schema.get("title") or _component_name(where)

                for name, raw in _mapping(child.schema.get("properties")).items():
                    prop = _property_ref(spec, raw, _pointer_join(where, "properties", name))
                    properties[name] = (
                        _same_property(spec, [(properties[name], where), (prop, where)]) if name in properties else prop
                    )

                schema = dict(child.schema if where == at else spec.portable(child.schema, where))

                if not nested:
                    schema["type"] = "object"

                schema["properties"] = properties
                schema["required"] = list(dict.fromkeys([*required, *_strings(child.schema.get("required"))]))

                if title:
                    schema["title"] = title

                # The properties that neither names are those the union's `unevaluatedProperties` describes, which a variant that is a union passes to each of its own.
                if unevaluated and nested and "unevaluatedProperties" not in child.schema:
                    schema |= unevaluated

                elif unevaluated and not nested and "additionalProperties" not in child.schema:
                    schema["additionalProperties"] = unevaluated["unevaluatedProperties"]

                # A pattern that both name meets both schemas.
                if patterns:
                    schema["patternProperties"] = patterns | {
                        pattern: {
                            "allOf": [
                                patterns[pattern],
                                spec.portable(rule, _pointer_join(where, "patternProperties", pattern)),
                            ]
                        }
                        if pattern in patterns
                        else rule
                        for pattern, rule in _mapping(child.schema.get("patternProperties")).items()
                    }

            else:
                title = child.schema.get("title") or _component_name(child.pointer)
                schema = {
                    "allOf": [{"$ref": child.pointer}],
                    "type": "object",
                    "properties": properties,
                    "required": required,
                    **unevaluated,
                }

                if patterns:
                    schema["patternProperties"] = patterns

                if title:
                    schema["title"] = title

            child = _Node(schema=schema, pointer=at)

        # An item after the `prefixItems` of an array variant with no `items` is one that the variant, the union's own keywords, or, in an `anyOf`, any variant evaluates, or else one the union's `unevaluatedItems` describes. The variant is at its place in the union, as an object variant that takes the union's properties is.
        elif "unevaluatedItems" in node.schema and _kind(spec, child) == "array" and "items" not in child.schema:
            contains: list[object] = []

            if "contains" in child.schema:
                contains = [spec.portable(child.schema["contains"], _pointer_join(child.pointer, "contains"))]

            evaluated = [*beside, contains, spec._evaluated_items(child.schema, child.pointer, seen=set(), own=False)]
            items = None

            if all(entry is not None for entry in evaluated):
                described = spec.portable(
                    node.schema["unevaluatedItems"], _pointer_join(node.pointer, "unevaluatedItems")
                )
                items = _any_of_items([item for entry in evaluated for item in entry or []] + [described])

            prefix = [
                _property_ref(spec, item, _pointer_join(child.pointer, "prefixItems", index))
                for index, item in enumerate(_array(child.schema.get("prefixItems")))
            ]
            title = child.schema.get("title") or _component_name(child.pointer)

            # The variant is taken at its place in the union, which may be in another schema resource, so its references are resolved where it is.
            schema = dict(spec.portable(child.schema, child.pointer))

            if items is not None:
                schema["items"] = items

            if prefix:
                schema["prefixItems"] = prefix

            if title:
                schema["title"] = title

            child = _Node(schema=schema, pointer=at)

        variants.append(child)

    return variants


def _map_values(spec: _Spec, node: _Node) -> _Node:
    """Return the schema of the values of an object's properties besides those it names: the schema of its `additionalProperties`, or, where its `patternProperties` has schemas for the keys that match patterns, a union of those schemas and of its `additionalProperties` where that is not false."""

    additional = node.schema.get("additionalProperties")
    patterns = _mapping(node.schema.get("patternProperties"))

    if not patterns:
        return spec.node(additional, _pointer_join(node.pointer, "additionalProperties"))

    sources = [
        (child, _pointer_join(node.pointer, "patternProperties", pattern)) for pattern, child in patterns.items()
    ]

    if additional is not False:
        sources.append((additional, _pointer_join(node.pointer, "additionalProperties")))

    if len(sources) == 1:
        return spec.node(*sources[0])

    # A schema found where its pointer points is referred to there, so that it keeps its pointer, as a model defined on it needs. A schema merged from elsewhere, as the parts of an `allOf` are, is kept as it is.
    variants: list[object] = []

    for child, pointer in sources:
        try:
            in_place = _pointer_get(spec.document, pointer) is child

        except _SpecError:
            in_place = False

        if in_place:
            variants.append({"$ref": pointer})

        elif child is None or child is True:
            variants.append({})

        else:
            variants.append(child)

    return _Node(schema={"anyOf": variants}, pointer=_pointer_join(node.pointer, "patternProperties"))


def _is_component_name(target: object) -> bool:
    """Return whether a value of a discriminator's `mapping` is the name of a schema in `components`, made only of the characters OpenAPI allows in such a name, rather than a URI reference. A value that could be either is a name, as OpenAPI recommends."""

    return isinstance(target, str) and re.fullmatch(r"[a-zA-Z0-9.\-_]+", target) is not None


def _discriminator_mapping(spec: _Spec, node: _Node) -> dict[str, str]:
    """Return the variant of a union each value of its discriminator names, by the variant's JSON pointer. The values are those its `mapping` names, by a schema's name or a reference, and the name of the schema of `components` that each other variant refers to, as OpenAPI has it."""

    by_value: dict[str, str] = {}

    for value, target in _mapping(_mapping(node.schema.get("discriminator")).get("mapping")).items():
        ref = f"#/components/schemas/{target}" if _is_component_name(target) else str(target)
        by_value[str(value)] = spec.node({"$ref": ref}, node.pointer).pointer

    mapped = set(by_value.values())
    key = "oneOf" if "oneOf" in node.schema else "anyOf"

    for index, item in enumerate(_array(node.schema.get(key))):
        ref = item.get("$ref") if isinstance(item, dict) else None

        if isinstance(ref, str) and ref.startswith("#/components/schemas/"):
            pointer = spec.node(item, _pointer_join(node.pointer, key, index)).pointer

            if pointer not in mapped:
                by_value.setdefault(ref.removeprefix("#/components/schemas/"), pointer)

    # A variant that gains the union's own properties is at its place in the union, as `_variants` returns it.
    if (
        _mapping(node.schema.get("properties"))
        or _strings(node.schema.get("required"))
        or "unevaluatedProperties" in node.schema
    ):
        placed = {}

        for index, item in enumerate(_array(node.schema.get(key))):
            child = spec.node(item, _pointer_join(node.pointer, key, index))

            if _kind(spec, child) in ("object", "allof", "unknown_object"):
                placed.setdefault(child.pointer, _pointer_join(node.pointer, key, index))

        by_value = {value: placed.get(pointer, pointer) for value, pointer in by_value.items()}

    return by_value


def _enum_values(schema: dict[str, object]) -> list[object] | None:
    """Return the values of an enum or const schema, without `null`, or `None` if the schema is neither."""

    if "const" in schema and schema["const"] is not None:
        return [schema["const"]]

    enum = schema.get("enum")

    # An enum of `null` alone allows only `null`, so it is not an enum.
    if isinstance(enum, list) and any(value is not None for value in enum):
        return [value for value in enum if value is not None]

    return None


def _literal_union(spec: _Spec, node: _Node) -> list[object] | None:
    """Return the values of a union whose every variant is an enum or const, or `None`."""

    literals: dict[tuple[str, object], object] = {}

    for variant in _variants(spec, node):
        values = _enum_values(variant.schema)

        if values is None or variant.schema.get("properties"):
            return None

        literals |= {_value_key(value): value for value in values}

    return list(literals.values())


def _enum_key(value: object) -> str:
    """Return the text by which a mapping, whose keys are always text, names an enum value: a string itself, and any other value its JSON text, such as `true` for a Boolean."""

    return value if isinstance(value, str) else msgspec.json.encode(value).decode()


def _enum_descriptions(spec: _Spec, node: _Node) -> list[str]:
    """Return a sentence describing each value of an enum that has a description: from its `x-enum-descriptions` extension, a list beside `enum` or a mapping from each value, or from the description of each variant of a union of single values."""

    described = node.schema.get("x-enum-descriptions")
    values = _array(node.schema.get("enum"))
    pairs: list[tuple[object, object]] = []

    if isinstance(described, list) and len(described) == len(values):
        pairs = list(zip(values, described, strict=True))

    elif isinstance(described, dict):
        by_key = {_enum_key(key): text for key, text in described.items()}
        pairs = [(value, by_key.get(_enum_key(value))) for value in values]

    elif described is None and _literal_union(spec, node):
        for variant in _variants(spec, node):
            single = _enum_values(variant.schema) or []

            if len(single) == 1:
                pairs.append((single[0], variant.schema.get("description")))

    return [f"`{_enum_key(value)}`: {text.strip()}" for value, text in pairs if isinstance(text, str) and text.strip()]


# endregion


# region === Patterns ===
_ECMA_ESCAPES = {
    True: r"\\(?:c[A-Za-z]|x[0-9A-Fa-f]{2}|u[dD][89abAB][0-9A-Fa-f]{2}\\u[dD][c-fC-F][0-9A-Fa-f]{2}|u[0-9A-Fa-f]{4}|u\{[0-9A-Fa-f]+\}|[pP]\{[^}]*\}|[0-9]+|.)?",
    False: r"\\(?:c[A-Za-z]|x[0-9A-Fa-f]{2}|u[0-9A-Fa-f]{4}|[0-9]+|.)?",
}
"""An escape of an ECMAScript regular expression, by whether it is in the Unicode mode."""

_ECMA_TOKENS = {
    unicode: re.compile(
        r"\\k<[^>]*>|"
        + escape
        + r"|\(\?(?:<(?![=!])[^>]*>|<?[=!]|[ims]*(?:-[ims]*)?:)?|\{[0-9]+(?:,[0-9]*)?\}|\[\^?|.",
        re.DOTALL,
    )
    for unicode, escape in _ECMA_ESCAPES.items()
}
"""A token of an ECMAScript regular expression outside a character class, by whether it is in the Unicode mode: an escape, the start of a group, a counted quantifier, the start of a character class, or any other character."""

_ECMA_CLASS_TOKENS = {
    unicode: re.compile(escape.replace("c[A-Za-z]", "c[A-Za-z]" if unicode else "c[0-9_A-Za-z]") + "|.", re.DOTALL)
    for unicode, escape in _ECMA_ESCAPES.items()
}
"""A token inside a character class of an ECMAScript regular expression, by whether it is in the Unicode mode: an escape or any other character."""

_ECMA_SPACE = "\t\n\v\f\r \xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
"""The characters ECMAScript's `\\s` matches, as the inside of a Python character class."""

_ECMA_ESCAPED = frozenset("^$\\.*+?()[]{}|/")
"""The characters ECMAScript's Unicode mode escapes to match them, which, with `-` in a character class, are all it allows escaped."""


@functools.cache
def _ecma_pattern(pattern: str) -> tuple[re.Pattern[str] | None, str | None]:
    """Return an ECMAScript regular expression from a schema's `pattern` as a Python one that matches the same strings, and as one that ECMAScript's Unicode mode interprets the same, each `None` where it has no such form.

    The pattern is parsed in ECMAScript's Unicode mode, as JSON Schema's validators parse it, and is its own form in that mode. Where that mode refuses it, it is parsed as ECMAScript parses it outside that mode, with Annex B of ECMA-262. A pattern in Python's syntax, which `_PYTHON_ONLY` matches, is parsed as Python parses it, and has no ECMAScript form.

    Raises:
        re.error: Where the pattern is not a regular expression."""

    if any(match[0] != match[1] for match in _PYTHON_ONLY.finditer(pattern)):
        return re.compile(pattern), None

    try:
        compiled, unicode_form = _ecma_parse(pattern, unicode=True)

    # NOTE(gotcha): Outside its Unicode mode, ECMAScript treats a string as UTF-16 code units, so the Python form, which matches code points, can differ from it on a character beyond the Basic Multilingual Plane.
    except re.error:
        return _ecma_parse(pattern, unicode=False)

    return compiled, pattern if unicode_form is not None else None


def _python_pattern(pattern: str) -> re.Pattern[str] | None:
    """Return a schema's `pattern` as a Python regular expression that matches the same strings, or `None` where it has no such form or is not a regular expression."""

    try:
        return _ecma_pattern(pattern)[0]

    except re.error:
        return None


def _ecma_parse(pattern: str, *, unicode: bool) -> tuple[re.Pattern[str] | None, str | None]:
    """Return an ECMAScript regular expression, parsed in its Unicode mode or outside it as `unicode` says, as `_ecma_pattern` returns it.

    Raises:
        re.error: Where the pattern is not a regular expression in that mode."""

    tokens: list[str | tuple[bool, list[str]]] = []
    at = 0

    # A character class is one token of the tokens inside it, up to the `]` that ends it, which ends an empty class straight after its start.
    while at < len(pattern):
        matched = cast(re.Match[str], _ECMA_TOKENS[unicode].match(pattern, at))
        at = matched.end()

        if not matched[0].startswith("["):
            tokens.append(matched[0])
            continue

        inside: list[str] = []

        while at < len(pattern) and pattern[at] != "]":
            item = cast(re.Match[str], _ECMA_CLASS_TOKENS[unicode].match(pattern, at))
            inside.append(item[0])
            at = item.end()

        if at == len(pattern):
            raise re.error("unterminated character set")

        at += 1
        tokens.append((matched[0] == "[^", inside))

    starts = [token for token in tokens if isinstance(token, str) and token.startswith("(")]
    names = [token[3:-1] for token in starts if token.startswith("(?<") and token[3] not in "=!"]
    group_names = frozenset(names)
    groups = len(names) + starts.count("(")

    # The pattern is rebuilt in Python's syntax and in the Unicode mode's as it is parsed, and either form is dropped once a token has none.
    python: list[str] = []
    ecma: list[str] = []
    python_possible = ecma_possible = True
    opened: list[tuple[str, int]] = []
    last: str | None = None
    looked = 0
    index = 0

    # `last` is what a quantifier after the token would repeat: `None` where it may repeat nothing, and otherwise an atom or a lookahead, whose group starts at `looked` in `ecma`.
    while index < len(tokens):
        token = tokens[index]
        index += 1
        python_part: str | None
        ecma_part: str | None

        if isinstance(token, tuple):
            python_part, ecma_part = _ecma_class(token[1], negated=token[0], unicode=unicode, named=bool(names))
            last = "atom"

        elif _ecma_quantifier(token):
            if last is None or (unicode and last == "lookahead"):
                raise re.error("nothing to repeat")

            bounds = [int(bound) for bound in token[1:-1].split(",") if bound] if token.startswith("{") else []

            if len(bounds) == 2 and bounds[0] > bounds[1]:
                raise re.error("min repeat greater than max repeat")

            lazy = index < len(tokens) and tokens[index] == "?"
            index += lazy
            python_part = ecma_part = token + "?" * lazy

            if index < len(tokens) and _ecma_quantifier(tokens[index]):
                raise re.error("multiple repeat")

            # The Unicode mode repeats no lookahead, which outside it is repeated as a group of it.
            if last == "lookahead":
                ecma[looked] = "(?:" + ecma[looked]
                ecma_part = ")" + ecma_part

            last = None

        elif token.startswith("\\"):
            python_part, ecma_part, last = _ecma_escape(token, unicode=unicode, groups=groups, names=group_names)

        elif token.startswith("(?"):
            extension = token[2:]
            named = extension.startswith("<") and extension[1] not in "=!"

            if not extension or (named and not re.fullmatch(r"(?!\d)[$\w]+", extension[1:-1])):
                raise re.error("unknown extension")

            if extension in ("=", "!"):
                opened.append(("lookahead", len(ecma)))

            elif extension in ("<=", "<!"):
                opened.append(("lookbehind", len(ecma)))

            else:
                opened.append(("atom", len(ecma)))

            python_part, ecma_part, last = (f"(?P{extension}" if named else token), token, None

            # A modifier changes how the group matches case, lines, and `.`, which the Python form does not follow, and Python allows a group only a name in its own syntax.
            if (extension.endswith(":") and extension != ":") or (named and not extension[1:-1].isidentifier()):
                python_part = None

        elif token == "(":
            opened.append(("atom", len(ecma)))
            python_part, ecma_part, last = token, token, None

        elif token == ")":
            if not opened:
                raise re.error("unbalanced parenthesis")

            # A lookbehind is repeated in neither mode.
            group_type, looked = opened.pop()
            python_part, ecma_part, last = token, token, None if group_type == "lookbehind" else group_type

        elif token in ("|", "^", "$"):
            python_part, ecma_part, last = {"|": "|", "^": "^", "$": r"\Z"}[token], token, None

        elif token == ".":
            python_part, ecma_part, last = "[^\n\r\u2028\u2029]", token, "atom"

        else:
            # A brace or `]` that starts no quantifier or class is the character, which the Unicode mode refuses.
            if unicode and token in "{}]":
                raise re.error(f"lone {token}")

            python_part, ecma_part, last = re.escape(token), _ecma_character(token, inside=False), "atom"

        python_possible &= python_part is not None
        ecma_possible &= ecma_part is not None
        python.append(python_part or "")
        ecma.append(ecma_part or "")

    if opened:
        raise re.error("missing ), unterminated subpattern")

    # ECMAScript names a group twice only in separate alternatives, which Pristine SDK does not tell apart, and Python never does, so such a pattern has neither form.
    if len(set(names)) < len(names):
        return None, None

    unicode_form = "".join(ecma) if ecma_possible else None

    # Python accepts a lookbehind only of fixed width, where ECMAScript accepts any, so such a pattern that Python cannot compile has no Python form.
    try:
        return (re.compile("".join(python), re.ASCII) if python_possible else None), unicode_form

    except re.error:
        if not any(token in ("(?<=", "(?<!") for token in starts):
            raise

    return None, unicode_form


def _ecma_quantifier(token: str | tuple[bool, list[str]]) -> bool:
    """Return whether a token of an ECMAScript regular expression is a quantifier, but for a `?` that makes one lazy."""

    return isinstance(token, str) and (token in ("*", "+", "?") or token.startswith("{") and len(token) > 1)


def _ecma_character(character: str, *, inside: bool) -> str:
    """Return a character as the Unicode mode of an ECMAScript pattern matches it, in a character class or outside one as `inside` says."""

    if character in _ECMA_ESCAPED or inside and character == "-":
        return "\\" + character

    return character if character.isprintable() else f"\\u{{{ord(character):x}}}"


def _ecma_escape(
    token: str, *, unicode: bool, groups: int, names: frozenset[str]
) -> tuple[str | None, str | None, str | None]:
    """Return an escape outside a character class in Python's syntax, in the Unicode mode's syntax, and what a quantifier after it repeats, as `_ecma_parse` names it. `groups` is the number of groups of the pattern, and `names` their names."""

    escape_code = token[1:]

    if escape_code in ("b", "B"):
        return token, token, None

    # A reference to a group that has matched nothing matches the empty string in ECMAScript, where Python's fails, so it has no Python form.
    if escape_code.startswith("k") and (unicode or names):
        if escape_code[1:2] != "<" or escape_code[2:-1] not in names:
            raise re.error("unknown group name")

        return None, token, "atom"

    if escape_code[:1].isdigit() and escape_code[0] != "0" and (unicode or int(escape_code) <= groups):
        if int(escape_code) > groups:
            raise re.error("invalid group reference")

        return None, token, "atom"

    escaped = _ecma_escaped(token, unicode=unicode, inside=False, named=bool(names))

    if isinstance(escaped, tuple):
        return *escaped, "atom"

    unicode_form = "".join(_ecma_character(character, inside=False) for character in escaped)

    return "".join(map(re.escape, escaped)), unicode_form, "atom"


def _ecma_escaped(token: str, *, unicode: bool, inside: bool, named: bool) -> str | tuple[str | None, str]:
    """Return what an escape that matches characters stands for, in a character class or outside one as `inside` says: the characters it is, or a set of them in Python's syntax and in the Unicode mode's syntax. `named` says whether the pattern names a group."""

    escape_code = token[1:]

    if not escape_code:
        raise re.error("bad escape (end of pattern)")

    if escape_code in ("d", "D", "w", "W"):
        return token, token

    if escape_code in ("s", "S"):
        return f"[{'^' * (escape_code == 'S')}{_ECMA_SPACE}]", token

    if escape_code[:2] in ("p{", "P{"):
        return None, token

    if escape_code.startswith("u{"):
        point = int(escape_code[2:-1], 16)

        if point > 0x10FFFF:
            raise re.error(f"bad escape {token}")

        return chr(point)

    # A pair of surrogates is the character they encode, as the Unicode mode treats them.
    if escape_code.startswith("u") and len(escape_code) == 11:
        return chr(0x10000 + ((int(escape_code[1:5], 16) - 0xD800) << 10) + (int(escape_code[7:], 16) - 0xDC00))

    if escape_code[0] in ("u", "x") and len(escape_code) > 1:
        return chr(int(escape_code[1:], 16))

    if escape_code[0] == "c" and len(escape_code) == 2:
        return chr(ord(escape_code[1]) % 32)

    if inside and escape_code == "b":
        return "\b"

    # The Unicode mode accepts digits only as `\0` not followed by a digit. Outside it, an escape of digits is the octal number of up to three of them, and the digits after it.
    if escape_code.isdigit():
        if unicode and escape_code != "0":
            raise re.error(f"bad escape {token}")

        octal = re.match(r"[0-3][0-7]{0,2}|[4-7][0-7]?", escape_code)

        return chr(int(octal[0], 8)) + escape_code[octal.end() :] if octal else escape_code

    control = {"f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v"}.get(escape_code)

    if control is not None:
        return control

    # Any other character escaped is that character. The Unicode mode allows only those it escapes, and outside it any but a `k` where the pattern names a group, and a `c`, which is then a backslash before it.
    if (unicode and not (escape_code in _ECMA_ESCAPED or (inside and escape_code == "-"))) or (
        not unicode and named and escape_code[0] == "k"
    ):
        raise re.error(f"bad escape {token}")

    return "\\c" if escape_code == "c" else escape_code


def _ecma_class(inside: list[str], *, negated: bool, unicode: bool, named: bool) -> tuple[str | None, str]:
    """Return a character class, from the tokens inside it and whether it is negated, in Python's syntax and in the Unicode mode's syntax. `named` says whether the pattern names a group."""

    # Each item is a character, or a set of them in Python's syntax and in the Unicode mode's. `dashes` are the places of a `-` that is not escaped, which may join two characters.
    items: list[str | tuple[str | None, str]] = []
    dashes: set[int] = set()

    for token in inside:
        if token.startswith("\\"):
            escaped = _ecma_escaped(token, unicode=unicode, inside=True, named=named)

            if isinstance(escaped, tuple):
                items.append(escaped)

            else:
                items.extend(escaped)

            continue

        if token == "-":
            dashes.add(len(items))

        items.append(token)

    python_parts: list[str] = []
    ecma_parts: list[str] = []
    spaces = False
    python_possible = True
    index = 0

    while index < len(items):
        item = items[index]
        joined = index + 2 < len(items) and index + 1 in dashes

        # A `-` between two characters makes the range of them, and beside a set of them is itself, which the Unicode mode allows only first or last.
        if joined and isinstance(item, str) and isinstance(end := items[index + 2], str):
            if ord(end) < ord(item):
                raise re.error(f"bad character range {item}-{end}")

            python_parts.append(f"{re.escape(item)}-{re.escape(end)}")
            ecma_parts.append(f"{_ecma_character(item, inside=True)}-{_ecma_character(end, inside=True)}")
            index += 3
            continue

        if unicode and joined:
            raise re.error("bad character range")

        # Outside the Unicode mode, a set joined to an item by a `-` is the set, the `-`, and the item.
        atoms = items[index : index + 3] if joined else [item]
        index += len(atoms)

        for atom in atoms:
            if isinstance(atom, str):
                python_parts.append(re.escape(atom))
                ecma_parts.append(_ecma_character(atom, inside=True))
                continue

            python_possible &= atom[0] is not None
            spaces |= atom[1] == "\\S"
            ecma_parts.append(atom[1])

            if atom[0] is not None and atom[1] != "\\S":
                python_parts.append(atom[0][1:-1] if atom[1] == "\\s" else atom[0])

    unicode_form = f"[{'^' * negated}{''.join(ecma_parts)}]"
    python_inside = "".join(python_parts)

    if not python_possible:
        return None, unicode_form

    # A class with `\S` is the union of its other items and every character that is not a space, which Python cannot express as one class.
    if spaces:
        if negated:
            return (f"(?:(?![{python_inside}])[{_ECMA_SPACE}])" if python_inside else f"[{_ECMA_SPACE}]"), unicode_form

        return (f"(?:[{python_inside}]|[^{_ECMA_SPACE}])" if python_inside else f"[^{_ECMA_SPACE}]"), unicode_form

    if not python_inside:
        return ("(?s:.)" if negated else "(?!)"), unicode_form

    return f"[{'^' * negated}{python_inside}]", unicode_form


# endregion


# region === Values a schema allows ===
_JSON_TYPES = ("string", "number", "integer", "boolean", "array", "object", "null")
"""The JSON types a schema's `type` may name."""

_STRING_FORMATS = ("binary", "byte", "date", "date-time", "time", "uri", "uuid")
"""The string formats the SDKs parse."""

_ECMA_SYNTAX = re.compile(r"\\k<(\w+)>|\(\?<(?![=!])|\\[pP]\{[^}]*\}|\\.", re.DOTALL)
"""The syntax of an ECMAScript regular expression that has another syntax in Python: a named reference, a named group, and a Unicode property escape. Any other escape is matched too, so that an escaped backslash is never taken as the start of one."""


_PYTHON_ONLY = re.compile(r"(\\[^AZz])|\\[AZz]|\(\?(?:P[<=>]|[#>(]|[aiLmsux]+\))", re.DOTALL)
"""The syntax of a Python regular expression that ECMAScript lacks: the anchors `\\A`, `\\Z`, and `\\z`, a global inline flag, and a named group, comment, atomic group, or conditional in Python's syntax. Any other escape is matched as its first group, so that an escaped backslash is never taken as the start of one."""


def _python_syntax(match: re.Match[str]) -> str:
    """Return a match of `_ECMA_SYNTAX` in Python's syntax, with a Unicode property or control escape, which Python lacks, as a word character escape."""

    text = match.group()

    if match.group(1) is not None:
        return f"(?P={match.group(1)})"

    if text == "(?<":
        return "(?P<"

    return r"\w" if text[1] in "pPc" else text


_PROPERTY_CHARACTERS: dict[str, tuple[str, str]] = {
    **dict.fromkeys(["L", "Letter", "Alphabetic", "Alpha", "Script=Latin", "sc=Latin"], ("A-Za-z", "0-9")),
    **dict.fromkeys(["Lu", "Uppercase_Letter", "Uppercase", "Upper"], ("A-Z", "a-z0-9")),
    **dict.fromkeys(["Ll", "Lowercase_Letter", "Lowercase", "Lower"], ("a-z", "A-Z0-9")),
    **dict.fromkeys(["N", "Number", "Nd", "Decimal_Number", "digit"], ("0-9", "A-Za-z")),
    **dict.fromkeys(["ASCII", "Any"], ("A-Za-z0-9", "")),
}
"""ASCII characters that have a Unicode property that a pattern's `\\p{...}` escape names, and ones that lack it, by the name of the property."""


def _sample_pattern(pattern: str) -> str | None:
    """Return an ECMAScript regular expression in Python's syntax, for making strings it matches, or `None` where it has no such form.

    Each Unicode property escape is ASCII characters that have the property, or for `\\P`, that lack it, and each control escape is its character, so that a string the result matches the pattern matches too. A property that `_PROPERTY_CHARACTERS` lacks, or an escape in a negated character class, has no such form."""

    parts: list[str] = []
    negated: bool | None = None
    last = 0

    # A character class is open from its `[` to its `]`, and `negated` says whether it starts with `^`, or is `None` outside one.
    for match in re.finditer(
        r"\\[pP]\{([^}]*)\}|\\c([A-Za-z])|\\k<\w+>|\(\?<(?![=!])|\\.|\[\^?|\]", pattern, re.DOTALL
    ):
        parts.append(pattern[last : match.start()])
        last = match.end()
        text = match.group()

        # A `[` opens a character class, except inside one, where it is one of its characters.
        if text.startswith("["):
            inside = negated is not None
            negated = negated if inside else text == "[^"
            parts.append(re.escape(text) if inside else text)

        elif text == "]":
            negated = None
            parts.append(text)

        elif match.group(1) is not None:
            property_characters = _PROPERTY_CHARACTERS.get(match.group(1))
            characters = property_characters[text[1] == "P"] if property_characters is not None else ""

            if not characters or negated:
                return None

            parts.append(characters if negated is not None else f"[{characters}]")

        elif match.group(2) is not None:
            parts.append(re.escape(chr(ord(match.group(2)) % 32)))

        else:
            parts.append(_ECMA_SYNTAX.sub(_python_syntax, text))

    return "".join(parts) + pattern[last:]


def _json_types(value: object) -> tuple[str, ...]:
    """Return the JSON types of a value: integer and number for a floating-point number with no fraction, as JSON Schema treats `1.0`, and otherwise its one type."""

    if isinstance(value, float) and value.is_integer():
        return ("integer", "number")

    return (_json_type(value),)


def _json_type(value: object) -> str:
    """Return the JSON type of a value parsed from the OpenAPI document, or the name of its Python type where an explicit YAML tag, such as `!!timestamp`, gave it a type JSON lacks."""

    if value is None:
        return "null"

    if isinstance(value, bool):
        return "boolean"

    if isinstance(value, int):
        return "integer"

    if isinstance(value, float):
        return "number"

    if isinstance(value, str):
        return "string"

    if isinstance(value, (list, tuple)):
        return "array"

    return "object" if isinstance(value, dict) else type(value).__name__


_NEEDED_TYPES = {
    "string": ("string",),
    "file": ("string",),
    "integer": ("integer",),
    "number": ("integer", "number"),
    "boolean": ("boolean",),
    "array": ("array",),
    "object": ("object",),
    "map": ("object",),
    "null": ("null",),
}
"""The JSON types a value may have for each kind of schema, as `_kind` returns it, that needs one."""


def _allowed_types(spec: _Spec, node: _Node, *, within: frozenset[str] = frozenset()) -> frozenset[str] | None:
    """Return the JSON types of the values a schema allows, as its `type`, `enum`, `const`, and its parts under `allOf`, `oneOf`, and `anyOf` say, or `None` where they allow any type. An integer is a number too. A type of `file`, as Swagger 2 names one, is treated as a string, and any other type that JSON Schema does not name as any type, as the SDKs type it. A schema being followed, which `within` names, allows any type.

    The types of a schema found with nothing being followed are kept as `_kind` keeps kinds."""

    if within:
        return _uncached_allowed_types(spec, node, within=within)

    key = (node.pointer, id(node.schema))
    kept = spec.allowed.get(key)

    if kept is None or kept[0] is not node.schema:
        kept = (node.schema, _uncached_allowed_types(spec, node, within=within))
        spec.allowed[key] = kept

    return kept[1]


def _uncached_allowed_types(spec: _Spec, node: _Node, *, within: frozenset[str]) -> frozenset[str] | None:
    """Return the JSON types of the values a schema allows, as `_allowed_types` does, without the types already found."""

    if node.pointer in within:
        return None

    within |= {node.pointer}
    schema = node.schema
    allowed: frozenset[str] | None = None
    type_names = ["string" if part == "file" else part for part in _types_of(schema)]

    if type_names and all(part in _JSON_TYPES for part in type_names):
        allowed = frozenset(type_names)

        if "number" in type_names:
            allowed |= {"integer"}

        if schema.get("nullable") is True:
            allowed |= {"null"}

    if "const" in schema or isinstance(schema.get("enum"), list):
        values = [schema["const"]] if "const" in schema else cast(list[object], schema["enum"])
        value_types: set[str] = set()

        # A whole number is an integer and a number alike, as JSON compares them.
        for value in values:
            if isinstance(value, (int, float)) and not isinstance(value, bool) and float(value).is_integer():
                value_types |= {"integer", "number"}

            else:
                value_types.add(_json_type(value))

        allowed = frozenset(value_types) if allowed is None else allowed & value_types

    for index, part in enumerate(_array(schema.get("allOf"))):
        part_types = _allowed_types(spec, spec.node(part, _pointer_join(node.pointer, "allOf", index)), within=within)

        if allowed is None:
            allowed = part_types

        elif part_types is not None:
            allowed &= part_types

    for key in ("oneOf", "anyOf"):
        variants = [
            _allowed_types(spec, spec.node(variant, _pointer_join(node.pointer, key, index)), within=within)
            for index, variant in enumerate(_array(schema.get(key)))
        ]

        if variants and None not in variants:
            union = frozenset().union(*cast(list[frozenset[str]], variants))
            allowed = union if allowed is None else allowed & union

    return allowed


def _fits(kind: str, value: object) -> bool:
    """Return whether a value has the JSON type that a schema of a kind, as `_kind` returns it, needs, where the kind needs one."""

    needed = _NEEDED_TYPES.get(kind)

    return needed is None or not set(_json_types(value)).isdisjoint(needed)


_FORMATS: dict[str, Callable[[str], object]] = {
    "date": lambda text: re.fullmatch(r"\d{4}-\d\d-\d\d", text) and datetime.date.fromisoformat(text),
    "date-time": lambda text: (
        re.fullmatch(r"\d{4}-\d\d-\d\d[Tt]\d\d:\d\d:\d\d(\.\d+)?([Zz]|[+-]\d\d:\d\d)", text)
        and datetime.datetime.fromisoformat(text.upper().replace("Z", "+00:00"))
    ),
    "time": lambda text: re.fullmatch(r"\d\d:\d\d:\d\d(\.\d+)?([Zz]|[+-]\d\d:\d\d)", text),
    "uuid": lambda text: re.fullmatch(
        r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", text
    ),
    "email": lambda text: re.fullmatch(r'(?:"[^"\\]*(?:\\.[^"\\]*)*"|[^@\s"]+)@[^@\s]+', text),
    "uri": lambda text: re.match(r"[A-Za-z][A-Za-z0-9+.-]*:", text),
    "ipv4": lambda text: re.fullmatch(
        r"((25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)", text
    ),
}
"""A test of whether a string has a format, by the format's name: a function that returns a false value or raises `ValueError` for a string that does not."""


def _short(schema: dict[str, object]) -> bool:
    """Return whether an object schema's `minProperties` is more than the properties it names that a request can send, which are those that are not read-only."""

    least = schema.get("minProperties")
    properties = schema.get("properties")

    return (
        isinstance(properties, dict)
        and isinstance(least, int)
        and not isinstance(least, bool)
        and least > sum(not _mapping(prop).get("readOnly") for prop in properties.values() if isinstance(prop, dict))
    )


def _spelled(text: str | list[str]) -> object:
    """Return a text, or each text of a list, as the number or Boolean it spells, and as itself where it spells neither."""

    if isinstance(text, list):
        return [_spelled(item) for item in text]

    if text in ("true", "false"):
        return text == "true"

    if re.fullmatch(r"-?\d+", text):
        return int(text)

    if re.fullmatch(r"-?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?", text):
        return float(text)

    return text


def _parsed_from_text(spec: _Spec, node: _Node, value: object) -> object:
    """Return a parameter's value as a server parses it back from its text by the types its schemas name. A Boolean or number is text where neither its schema nor a schema it is made of names a type, and each property of an object and item of an array is parsed by its own schema."""

    if isinstance(value, dict):
        merged = _merge_all_of(spec, node)
        properties = _mapping(merged.schema.get("properties"))
        parsed: dict[str, object] = {}

        for key, item in cast(dict[str, object], value).items():
            if key in properties:
                prop = spec.node(properties[key], _pointer_join(merged.pointer, "properties", key))
                item = _parsed_from_text(spec, prop, item)

            parsed[key] = item

        return parsed

    items = node.schema.get("items")

    if isinstance(value, (list, tuple)) and isinstance(items, dict):
        inner = spec.node(items, _pointer_join(node.pointer, "items"))

        return [_parsed_from_text(spec, inner, item) for item in cast(Iterable[object], value)]

    if isinstance(value, (bool, int, float)) and not any(_types_of(part.schema) for part in _parts(spec, node)):
        return str(value).lower() if isinstance(value, bool) else str(value)

    # A null property or item is sent as an empty value, which is treated as empty text.
    return "" if value is None else value


def _breaks(schema: dict[str, object], value: object) -> str | None:
    """Return why a value of the schema's type breaks one of the schema's bounds on it, or `None` where it breaks none.

    The bounds are those of a number and its `multipleOf`, the length, `pattern`, and `format` of a string, the number of items of an array, and the number and names of the properties of an object."""

    bound = functools.partial(_number_keyword, schema)

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        low, high, step = bound("minimum"), bound("maximum"), bound("multipleOf")
        floor, ceiling = bound("exclusiveMinimum"), bound("exclusiveMaximum")
        below = low is not None and (value <= low if schema.get("exclusiveMinimum") is True else value < low)
        above = high is not None and (value >= high if schema.get("exclusiveMaximum") is True else value > high)
        below |= floor is not None and value <= floor
        above |= ceiling is not None and value >= ceiling

        if below or above:
            return "is outside the bounds of its schema"

        # A multiple is compared as a fraction, as a float such as 0.1 is not exactly a multiple of itself times three.
        if step and fractions.Fraction(str(value)) % fractions.Fraction(str(step)):
            return f"is not a multiple of {step}"

    elif isinstance(value, str):
        least, most = bound("minLength"), bound("maxLength")
        pattern = schema.get("pattern")

        if not _string_fits(
            value,
            pattern=_python_pattern(pattern) if isinstance(pattern, str) else None,
            least=int(least or 0),
            most=None if most is None else int(most),
        ):
            return "has a length or pattern its schema does not allow"

        test = _FORMATS.get(str(schema.get("format")))

        try:
            if test is not None and not test(value):
                return f"is not of the format {schema['format']}"

        except ValueError:
            return f"is not of the format {schema['format']}"

    elif isinstance(value, (list, tuple)):
        least, most = bound("minItems"), bound("maxItems")

        if (least is not None and len(value) < least) or (most is not None and len(value) > most):
            return "has a number of items its schema does not allow"

    elif isinstance(value, dict):
        least, most = bound("minProperties"), bound("maxProperties")

        if (least is not None and len(value) < least) or (most is not None and len(value) > most):
            return "has a number of properties its schema does not allow"

        # A schema that allows no other properties allows only those it names and those whose names match its patterns.
        properties = _mapping(schema.get("properties"))
        patterns = [
            compiled for pattern in _mapping(schema.get("patternProperties")) if (compiled := _python_pattern(pattern))
        ]
        extra = next(
            (
                key
                for key in value
                if key not in properties and not any(pattern.search(str(key)) for pattern in patterns)
            ),
            None,
        )

        if schema.get("additionalProperties") is False and extra is not None:
            return f"has the property {extra}, which its schema does not allow"

        # A name that matches a pattern whose schema is `false` allows no value.
        closed = [
            compiled
            for pattern, child in _mapping(schema.get("patternProperties")).items()
            if child is False and (compiled := _python_pattern(pattern))
        ]
        barred = next((key for key in value for pattern in closed if pattern.search(str(key))), None)

        if barred is not None:
            return f"has the property {barred}, which a pattern of `false` does not allow"

        # Each name of a property meets `propertyNames`, which `false` makes none.
        property_names = schema.get("propertyNames")

        if property_names is False and value:
            return "has a property, which its `propertyNames` of `false` does not allow"

        if isinstance(property_names, dict):
            for key in value:
                if (reason := _breaks(cast(dict[str, object], property_names), key)) is not None:
                    return f"has the property {key!r:.40}, whose name {reason}"

    return None


def _joined_keyword(key: str, first: object, second: object) -> object:
    """Return the value of a keyword that two schemas a value meets both have: the larger of two lower bounds, such as `minimum`, the smaller of two upper bounds, the least common multiple of two `multipleOf`, or else the second."""

    numbers = [value for value in (first, second) if isinstance(value, (int, float)) and not isinstance(value, bool)]

    if len(numbers) < 2:
        return second

    if key in ("minimum", "exclusiveMinimum", "minLength", "minItems", "minProperties", "minContains"):
        return max(numbers)

    if key in ("maximum", "exclusiveMaximum", "maxLength", "maxItems", "maxProperties", "maxContains"):
        return min(numbers)

    if key == "multipleOf":
        first_fraction, second_fraction = (fractions.Fraction(str(number)) for number in numbers)
        multiple = fractions.Fraction(
            math.lcm(
                first_fraction.numerator * second_fraction.denominator,
                second_fraction.numerator * first_fraction.denominator,
            ),
            first_fraction.denominator * second_fraction.denominator,
        )

        return int(multiple) if multiple.denominator == 1 else float(multiple)

    return second


def _inferable(value: object, *, inside: bool = False) -> bool:
    """Return whether a JSON value has no empty array or object inside an array or object, whose type Python's type checkers cannot infer from its text alone. `inside` says whether the value is itself inside one."""

    if isinstance(value, dict):
        items = list(cast(dict[str, object], value).values())

    elif isinstance(value, (list, tuple)):
        items = list(cast(list[object], value))

    else:
        return True

    return not (inside and not items) and all(_inferable(item, inside=True) for item in items)


def _count(schema: dict[str, object], key: str) -> int | None:
    """Return the count a schema sets for a keyword such as `minItems`, which may be a number with a zero fraction, such as `2.0`, or `None` where it sets none."""

    number = _number_keyword(schema, key)

    return int(number) if number is not None and float(number).is_integer() and number >= 0 else None


def _number_keyword(schema: dict[str, object], key: str) -> int | float | None:
    """Return the number a schema sets for a keyword, or `None` where it sets none."""

    number = schema.get(key)

    return number if isinstance(number, (int, float)) and not isinstance(number, bool) else None


def _value_key(value: object) -> tuple[str, object]:
    """Return a key by which two values parsed from the OpenAPI document are equal where they are the same JSON value, so that `true` and `1` differ and `1` and `1.0` do not. An array or object is compared by its JSON text with its keys sorted and its whole numbers as integers, and a value of a type JSON lacks by its `repr()`."""

    json_type = _json_type(value)

    if json_type in ("array", "object"):
        return json_type, msgspec.json.encode(_whole(value), order="sorted")

    if json_type not in _JSON_TYPES:
        return json_type, repr(value)

    return ("number" if json_type == "integer" else json_type), value


def _whole(value: object) -> object:
    """Return a value parsed from the OpenAPI document with each float in it that is a whole number made an integer, as JSON does not tell `1.0` from `1`."""

    if isinstance(value, float) and value.is_integer():
        return int(value)

    if isinstance(value, dict):
        return {key: _whole(item) for key, item in cast(dict[object, object], value).items()}

    if isinstance(value, (list, tuple)):
        return [_whole(item) for item in cast(list[object], value)]

    return value


# endregion


# region === Matching values to schemas ===
# region --- Shapes ---
class _Shape(msgspec.Struct):
    """What a schema allows of a value, as far as its kind, literal values, union types, and required properties say."""

    node: _Node
    """The schema, with the parts of an `allOf` merged."""

    kind: str
    """The kind of the schema, as `_kind` returns it."""

    values: frozenset[tuple[str, object]]
    """The values a literal allows, by `_value_key`, or no values for any other kind."""

    types: frozenset[str] | None
    """The JSON types the variants of a union allow, or `None` where a variant allows any type or the schema is not a union."""

    required: frozenset[str]
    """The names of the properties an object requires, whether or not it defines them."""


def _shape(spec: _Spec, node: _Node) -> _Shape:
    """Return what a schema allows of a value, as far as its kind, literal values, union types, and required properties say."""

    kind = _kind(spec, node)

    if kind == "allof":
        node = _merge_all_of(spec, node)
        kind = _kind(spec, node)

    literal_values: list[object] = []
    needs: list[tuple[str, ...] | None] = []

    if kind == "literal":
        literal_values = _enum_values(node.schema) or _literal_union(spec, node) or []

    if kind in ("union", "single"):
        needs = [_NEEDED_TYPES.get(_kind(spec, variant)) for variant in _variants(spec, node)]

    types = frozenset(part for need in needs if need is not None for part in need)

    return _Shape(
        node=node,
        kind=kind,
        values=frozenset(map(_value_key, literal_values)),
        types=None if not needs or None in needs else types,
        required=frozenset(_strings(node.schema.get("required"))) if kind in ("object", "map") else frozenset(),
    )


def _mismatch(
    spec: _Spec,
    node: _Node,
    values: list[object],
    *,
    shapes: dict[str, _Shape],
    depth: int = 0,
    whole: bool = True,
) -> str | None:
    """Return why one of some values does not match a schema, as far as its types, enums, required properties, items, entries, and the properties and items it leaves unevaluated say, or `None` where they all match. A union is matched by the type of each variant, its own keywords, and one variant at least of each of its `oneOf` and `anyOf`.

    Where `whole` is false, neither the variants of a union nor `unevaluatedProperties` and `unevaluatedItems` are checked at any depth. The variants of a union, and the schemas checked to find what a schema evaluates, are checked with `whole` false, so that a union whose variants refer back to it is checked once for each value."""

    if not values or depth > 32:
        return None

    # `unevaluatedProperties` and `unevaluatedItems` are checked on the schema as it is, before the parts of an `allOf` are merged.
    if (
        whole
        and not {"unevaluatedProperties", "unevaluatedItems"}.isdisjoint(node.schema)
        and (reason := _unevaluated_mismatch(spec, node, values, shapes=shapes, depth=depth)) is not None
    ):
        return reason

    # NOTE(perf): The values that each part of a schema checks are checked together, and the shape of each schema is kept in `shapes` by its JSON pointer and the names of its keywords, so that each part of the values and each schema is checked once.
    # NOTE(gotcha): A schema made from another, such as one with a `type` added, has the other's pointer, so the names of the keywords keep their shapes apart where the one refers to the other.
    cached = "\x00".join([node.pointer, *node.schema])

    if cached not in shapes:
        shapes[cached] = _shape(spec, node)

    shape = shapes[cached]
    node = shape.node
    present = [value for value in values if value is not None]

    # The `additionalProperties` made from `unevaluatedProperties` to type the schema is not what JSON Schema applies, so the properties it would bound are left to the check of what the schema leaves unevaluated.
    made = _rewritten(spec, node) & {"additionalProperties"}
    bounds = {key: value for key, value in node.schema.items() if key not in made} if made else node.schema

    # A schema that allows values of any type still bounds those of each type, requires the properties it names of an object, and has its conditional subschemas, which apply to `null` too.
    if shape.kind in ("unknown", "unknown_object"):
        allowed = _allowed_types(spec, node)

        for value in values:
            container_type = None

            if isinstance(value, (list, tuple)):
                container_type = "array"

            elif isinstance(value, dict):
                container_type = "object"

            # A schema that names its types, such as `type: object` without properties, allows no value of another.
            if value is not None and allowed is not None and allowed.isdisjoint(_json_types(value)):
                return f"{value!r:.60} is not of the types {sorted(allowed)}"

            # An array or object is checked against the schema with that type, so that the keywords of its items and properties apply. Its shape is kept apart from the schema's.
            if container_type is not None and shape.kind == "unknown" and "type" not in node.schema:
                typed = _Node(schema=node.schema | {"type": container_type}, pointer=node.pointer)

                if (reason := _mismatch(spec, typed, [value], shapes={}, depth=depth + 1, whole=whole)) is not None:
                    return reason

            if (reason := _breaks(bounds, value)) is not None:
                return f"{value!r:.60} {reason}"

            lacking = next(
                (
                    name
                    for name in _strings(node.schema.get("required"))
                    if isinstance(value, dict) and name not in value
                ),
                None,
            )

            if lacking is not None:
                return f"it lacks the required property {lacking}"

            if (reason := _branch_mismatch(spec, node, value, shapes=shapes, depth=depth, whole=whole)) is not None:
                return reason

        return None

    if len(present) < len(values) and shape.kind != "null" and not _is_nullable(spec, node):
        return "it is null, which the schema does not allow"

    # An `allOf` that cannot be merged into one schema is matched by the types it allows, its own keywords, and each of its parts.
    if shape.kind == "allof":
        allowed = _allowed_types(spec, node)
        misfit = next(
            (value for value in present if allowed is not None and allowed.isdisjoint(_json_types(value))), None
        )

        if misfit is not None:
            return f"{misfit!r:.60} has a type that the parts of its `allOf` do not all allow"

        # The schema's own keywords are a schema of their own, whose `items` without `prefixItems` applies to every item. They are at the schema's pointer, so their shape is kept apart from the schema's. What the schema leaves unevaluated was checked above, with its parts.
        own = _Node(
            schema={
                key: value
                for key, value in node.schema.items()
                if key not in ("allOf", "unevaluatedProperties", "unevaluatedItems")
            },
            pointer=node.pointer,
        )

        if (reason := _mismatch(spec, own, present, shapes={}, depth=depth + 1, whole=whole)) is not None:
            return reason

        for index, part in enumerate(_array(node.schema.get("allOf"))):
            child = spec.node(part, _pointer_join(node.pointer, "allOf", index))

            if (reason := _mismatch(spec, child, values, shapes=shapes, depth=depth + 1, whole=whole)) is not None:
                return reason

        return None

    if shape.kind == "literal":
        misfit = next((value for value in present if _value_key(value) not in shape.values), None)

        if misfit is None:
            return None

        literal_values = _enum_values(node.schema) or _literal_union(spec, node) or []

        return f"{misfit!r:.60} is none of the values {literal_values!r:.80}"

    if shape.kind in ("union", "single"):
        types = shape.types
        misfit = next((value for value in present if types is not None and types.isdisjoint(_json_types(value))), None)

        if misfit is not None:
            return f"{misfit!r:.60} has the type of none of the variants"

        # The schema's own keywords are a schema of their own, which JSON Schema applies beside the union. They are at the schema's pointer, so their shape is kept apart from the schema's. What the schema leaves unevaluated was checked above, with the union.
        own = _Node(
            schema={
                key: value
                for key, value in node.schema.items()
                if key not in ("oneOf", "anyOf", "unevaluatedProperties", "unevaluatedItems")
            },
            pointer=node.pointer,
        )

        if (reason := _mismatch(spec, own, present, shapes={}, depth=depth + 1, whole=whole)) is not None:
            return reason

        # Each value matches one variant at least of each union, as each variant checks it alone. A value here is never `null`, so it matches no variant that allows only `null`.
        if whole:
            for key in ("oneOf", "anyOf"):
                variants = _branches(spec, node, key, every=True)

                if not variants:
                    continue

                unmatched = next(
                    (
                        value
                        for value in present
                        if all(
                            _only_nullable(variant.schema)
                            or _mismatch(spec, variant, [value], shapes=shapes, depth=depth + 1, whole=False)
                            is not None
                            for variant in _candidates(spec, node, variants=variants, value=value)
                        )
                    ),
                    None,
                )

                if unmatched is not None:
                    return f"{unmatched!r:.60} matches none of the variants of its `{key}`"

        return None

    misfit = next((value for value in present if not _fits(shape.kind, value)), None)

    if misfit is not None:
        return f"{misfit!r:.60} is not of the type {shape.kind}"

    for value in present:
        if (reason := _breaks(bounds, value)) is not None:
            return f"{value!r:.60} {reason}"

    # An array whose items are unique has no item twice, as JSON compares values.
    if shape.kind == "array" and node.schema.get("uniqueItems") is True:
        for value in present:
            keys = [_value_key(item) for item in cast(list[object], value)] if isinstance(value, (list, tuple)) else []

            if len(set(keys)) < len(keys):
                return f"{value!r:.60} has an item more than once, which `uniqueItems` does not allow"

    # An array with `contains` has between `minContains`, or one, and `maxContains` items that its schema allows, which is every item for `true` and none for `false`.
    if shape.kind == "array" and isinstance(node.schema.get("contains"), (dict, bool)):
        rule = node.schema["contains"]
        contains = spec.node(rule, _pointer_join(node.pointer, "contains")) if isinstance(rule, dict) else None
        fewest = _number_keyword(node.schema, "minContains")
        most = _number_keyword(node.schema, "maxContains")

        for value in present:
            items = cast(list[object], value) if isinstance(value, (list, tuple)) else []

            if contains is None:
                count = len(items) if rule is True else 0

            else:
                count = sum(
                    _mismatch(spec, contains, [item], shapes=shapes, depth=depth + 1, whole=whole) is None
                    for item in items
                )

            if count < (1 if fewest is None else fewest) or (most is not None and count > most):
                return f"{value!r:.60} has {count} items that its `contains` allows"

    # The items that `prefixItems` describes each match the schema at their place, and `items` describes those after them.
    prefix = _array(node.schema.get("prefixItems")) if shape.kind == "array" else []
    arrays = [value for value in present if isinstance(value, (list, tuple))]

    for index, schema in enumerate(prefix):
        at = [value[index] for value in arrays if len(value) > index]

        if schema is False and at:
            return f"it has an item at place {index}, where its `prefixItems` allow none"

        reason = _mismatch(
            spec,
            spec.node(schema, _pointer_join(node.pointer, "prefixItems", index)),
            at,
            shapes=shapes,
            depth=depth + 1,
            whole=whole,
        )

        if reason is not None:
            return reason

    if prefix and node.schema.get("items") is False and any(len(value) > len(prefix) for value in arrays):
        return "it has more items than its `prefixItems` describe, which `items: false` does not allow"

    if shape.kind == "array" and isinstance(node.schema.get("items"), dict):
        items = spec.node(node.schema["items"], _pointer_join(node.pointer, "items"))
        inner = [item for value in arrays for item in value[len(prefix) :]]

        return _mismatch(spec, items, inner, shapes=shapes, depth=depth + 1, whole=whole)

    if shape.kind == "map" and not made:
        entries = _map_values(spec, node)
        inner = [item for value in present if isinstance(value, dict) for item in value.values()]
        missing = next(
            (
                name
                for value in present
                if isinstance(value, dict)
                for name in sorted(shape.required)
                if name not in value
            ),
            None,
        )

        if missing is not None:
            return f"it lacks the required property {missing}"

        return _mismatch(spec, entries, inner, shapes=shapes, depth=depth + 1, whole=whole)

    if shape.kind != "object":
        return None

    properties = _mapping(node.schema.get("properties"))
    groups: dict[str, list[object]] = {}
    num_required = 0

    for value in present:
        for key, item in cast(dict[str, object], value).items():
            num_required += key in shape.required

            if key in properties:
                groups.setdefault(key, []).append(item)

    # A value has each name at most once, so some value lacks a required name exactly where fewer were found than one of each for every value. JSON Schema requires a name whether or not the schema defines it.
    if num_required < len(shape.required) * len(present):
        missing = next(
            name for value in present for name in sorted(shape.required) if name not in cast(dict[str, object], value)
        )

        return f"it lacks the required property {missing}"

    for key, inner in groups.items():
        reason = _mismatch(
            spec,
            spec.node(properties[key], _pointer_join(node.pointer, "properties", key)),
            inner,
            shapes=shapes,
            depth=depth + 1,
            whole=whole,
        )

        if reason is not None:
            return reason

    # A property that `dependentRequired` names needs the properties it lists.
    needs = {key: _strings(names) for key, names in _mapping(node.schema.get("dependentRequired")).items()}

    for value in present:
        keys = cast(dict[str, object], value).keys()
        missing = next((name for key in keys & needs.keys() for name in needs[key] if name not in keys), None)

        if missing is not None:
            return f"it lacks the property {missing}, which `dependentRequired` needs"

        if (reason := _branch_mismatch(spec, node, value, shapes=shapes, depth=depth, whole=whole)) is not None:
            return reason

    return None


# endregion


# region --- Unions, conditions, and unevaluated values ---
def _strict_mismatch(
    spec: _Spec,
    node: _Node,
    value: object,
    *,
    shapes: dict[str, _Shape],
    depth: int = 0,
    checked: dict[tuple[int, int], str | None] | None = None,
) -> str | None:
    """Return why a value that its schema allows as far as `_mismatch` checks it does not match the schema, by a `oneOf` that it surely matches more than one variant of, or a `not` that it surely matches, or else `None`.

    Each part of the value is checked against the schema of its place: the variants of a union that `_mismatch` allows it, one of which must match, the parts of an `allOf`, and the properties, extra properties, and items of an object or array. `null` is not checked. `checked` keeps the answer for each schema and part of the value already checked."""

    # NOTE(design): `_mismatch` checks neither keyword, and it refuses a value only where it is sure that the schema does not allow it. So a value may match it and not the schema, and a refusal here rests on `_surely_matches`, which says a value matches only where it is sure. Such a refusal leaves out a value the SDKs' tests would send.
    if value is None or depth > 32:
        return None

    checked = {} if checked is None else checked
    key = (id(node.schema), id(value))

    if key in checked:
        return checked[key]

    schema = node.schema
    kind = _kind(spec, node)
    inner: list[tuple[_Node, object]] = []
    rule = schema.get("not")
    checked[key] = None

    if rule is True or (
        isinstance(rule, dict)
        and _surely_matches(spec, spec.node(rule, _pointer_join(node.pointer, "not")), value=value, shapes=shapes)
    ):
        checked[key] = f"it matches the `not` at {node.pointer}"

        return checked[key]

    if kind in ("union", "single"):
        variants = _candidates(spec, node, variants=_variants(spec, node), value=value)
        sure = 0

        if "oneOf" in schema:
            sure = sum(_surely_matches(spec, variant, value=value, shapes=shapes) for variant in variants)

        if sure > 1:
            checked[key] = f"it matches {sure} of the variants of the `oneOf` at {node.pointer}, not exactly one"

            return checked[key]

        # The value matches the union where one variant that `_mismatch` allows it has no refusal here.
        reasons = [
            _strict_mismatch(spec, variant, value, shapes=shapes, depth=depth + 1, checked=checked)
            for variant in variants
            if _mismatch(spec, variant, [value], shapes=shapes) is None
        ]
        checked[key] = reasons[0] if reasons and None not in reasons else None

        return checked[key]

    if kind == "allof":
        merged = _merge_all_of(spec, node)
        parts = [
            spec.node(part, _pointer_join(node.pointer, "allOf", index))
            for index, part in enumerate(_array(schema.get("allOf")))
        ]
        inner = [(merged, value)] if merged is not node else [(part, value) for part in parts]

    elif isinstance(value, dict) and kind in ("object", "map", "unknown_object"):
        props = _mapping(schema.get("properties"))
        rule = schema.get("additionalProperties")
        extra = None

        if kind == "map":
            extra = _map_values(spec, node)

        elif isinstance(rule, dict):
            extra = spec.node(rule, _pointer_join(node.pointer, "additionalProperties"))

        for key, item in value.items():
            if key in props:
                inner.append((spec.node(props[key], _pointer_join(node.pointer, "properties", key)), item))

            elif extra is not None:
                inner.append((extra, item))

    elif isinstance(value, (list, tuple)) and kind == "array":
        prefix = _array(schema.get("prefixItems"))
        items_schema = schema.get("items")
        places = [
            spec.node(item_schema, _pointer_join(node.pointer, "prefixItems", index))
            for index, item_schema in enumerate(prefix)
        ]
        after = (
            spec.node(items_schema, _pointer_join(node.pointer, "items")) if isinstance(items_schema, dict) else None
        )

        for index, item in enumerate(value):
            if index < len(places):
                inner.append((places[index], item))

            elif after is not None:
                inner.append((after, item))

    checked[key] = next(
        (
            mismatch
            for child, item in inner
            if (mismatch := _strict_mismatch(spec, child, item, shapes=shapes, depth=depth + 1, checked=checked))
            is not None
        ),
        None,
    )

    return checked[key]


_SURE_KEYWORDS = frozenset(
    {
        "type",
        "nullable",
        "enum",
        "const",
        "required",
        "properties",
        "items",
        "allOf",
        "oneOf",
        "anyOf",
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
        "minLength",
        "maxLength",
        "pattern",
        "format",
        "minItems",
        "maxItems",
        "minProperties",
        "maxProperties",
        "additionalProperties",
    }
)
"""The keywords that `_surely_matches` checks exactly."""


def _surely_matches(
    spec: _Spec,
    node: _Node,
    value: object,
    *,
    shapes: dict[str, _Shape],
    depth: int = 0,
    checked: dict[tuple[int, int], bool] | None = None,
) -> bool:
    """Return whether a value surely matches a schema: whether the schema uses only the keywords of `_SURE_KEYWORDS` beside annotations, and the value meets each of them. A schema with any other keyword, such as `not`, is not sure to be met, nor is a `pattern` that has no Python form.

    A value surely matches an `anyOf` where it surely matches one of its schemas, and a `oneOf` where it surely matches one of its schemas and `_mismatch` refuses it each other one. `checked` keeps the answer for each schema and part of the value already checked."""

    schema = node.schema
    checked = {} if checked is None else checked
    place = (id(schema), id(value))

    if place in checked:
        return checked[place]

    checked[place] = False

    if depth > 32 or any(
        key not in _SURE_KEYWORDS and key not in _NOT_CONSTRAINING and not key.startswith("x-") for key in schema
    ):
        return False

    json_type = _json_type(value)
    types = _types_of(schema)
    whole = isinstance(value, float) and value.is_integer()

    # JSON Schema treats an integer as a number, and a number with no fraction as an integer.
    if types and not (
        json_type in types
        or (json_type == "integer" and "number" in types)
        or (whole and "integer" in types)
        or (value is None and schema.get("nullable") is True)
    ):
        return False

    allowed_values = None
    pattern = schema.get("pattern")

    if "const" in schema:
        allowed_values = [schema["const"]]

    elif "enum" in schema:
        allowed_values = _array(schema.get("enum"))

    if allowed_values is not None and _value_key(value) not in {_value_key(allowed) for allowed in allowed_values}:
        return False

    if (isinstance(pattern, str) and _python_pattern(pattern) is None) or _breaks(schema, value) is not None:
        return False

    if isinstance(value, dict) and any(name not in value for name in _strings(schema.get("required"))):
        return False

    properties = _mapping(schema.get("properties")) if isinstance(value, dict) else {}
    items = schema.get("items") if isinstance(value, (list, tuple)) else None
    inner = [
        (prop, _pointer_join(node.pointer, "properties", name), cast(dict[str, object], value)[name])
        for name, prop in properties.items()
        if name in cast(dict[str, object], value)
    ]

    if items is not None:
        inner += [(items, _pointer_join(node.pointer, "items"), item) for item in cast(list[object], value)]

    inner += [
        (part, _pointer_join(node.pointer, "allOf", index), value)
        for index, part in enumerate(_array(schema.get("allOf")))
    ]

    # A property the schema does not name meets its `additionalProperties`, which `false` meets with nothing.
    extra = schema.get("additionalProperties") if isinstance(value, dict) else None
    others = [name for name in cast(dict[str, object], value) if name not in properties] if extra is not None else []
    inner += [
        (extra, _pointer_join(node.pointer, "additionalProperties"), cast(dict[str, object], value)[name])
        for name in others
    ]

    if not all(
        child is True
        or (
            isinstance(child, dict)
            and _surely_matches(spec, spec.node(child, at), value=item, shapes=shapes, depth=depth + 1, checked=checked)
        )
        for child, at, item in inner
    ):
        return False

    for union in ("anyOf", "oneOf"):
        if union not in schema:
            continue

        options = [
            spec.node(variant, _pointer_join(node.pointer, union, index)) if isinstance(variant, dict) else variant
            for index, variant in enumerate(_array(schema.get(union)))
        ]
        sure = [
            option is True
            or (
                isinstance(option, _Node)
                and _surely_matches(spec, option, value=value, shapes=shapes, depth=depth + 1, checked=checked)
            )
            for option in options
        ]

        if not any(sure):
            return False

        # Every variant of a `oneOf` but the one matched must surely refuse the value, and `_mismatch` refuses a value only where it is sure.
        if union == "oneOf" and (
            sum(sure) > 1
            or not all(
                matched
                or option is False
                or (isinstance(option, _Node) and _mismatch(spec, option, [value], shapes=shapes) is not None)
                for option, matched in zip(options, sure, strict=True)
            )
        ):
            return False

    checked[place] = True

    return True


def _branch_mismatch(
    spec: _Spec, node: _Node, value: object, *, shapes: dict[str, _Shape], depth: int, whole: bool
) -> str | None:
    """Return why a value does not match the branch of a schema's `if` that applies to it, as `_mismatch` checks them with `whole`, or `None` where it matches that branch or the schema has no `if`. The branch is `then` where the value matches `if`, and `else` where it does not. A branch of `true` allows any value and one of `false` none."""

    branches = {
        key: node.schema[key] for key in ("if", "then", "else") if isinstance(node.schema.get(key), (dict, bool))
    }

    if "if" not in branches:
        return None

    test = branches["if"]
    matches_if = test

    if not isinstance(test, bool):
        test_node = spec.node(test, _pointer_join(node.pointer, "if"))
        matches_if = _mismatch(spec, test_node, [value], shapes=shapes, depth=depth + 1, whole=whole) is None

    branch = "then" if matches_if else "else"

    if isinstance(branches.get(branch), bool):
        return None if branches[branch] else f"its `{branch}` is false, which allows no value"

    # A branch's `required` names properties of an object that its own `properties` need not name.
    lacking = next(
        (
            name
            for name in _strings(_mapping(branches.get(branch)).get("required"))
            if isinstance(value, dict) and name not in value
        ),
        None,
    )

    if lacking is not None:
        return f"it lacks the property {lacking}, which its `{branch}` requires"

    if branch not in branches:
        return None

    return _mismatch(
        spec,
        spec.node(branches[branch], _pointer_join(node.pointer, branch)),
        [value],
        shapes=shapes,
        depth=depth + 1,
        whole=whole,
    )


def _unevaluated_mismatch(
    spec: _Spec, node: _Node, values: list[object], *, shapes: dict[str, _Shape], depth: int
) -> str | None:
    """Return why one of some values has a property or an item that the schema's `unevaluatedProperties` or `unevaluatedItems` does not allow, or `None` where none has. These describe the properties of an object, and the items of an array, that nothing else in the schema evaluates, as `_evaluated` returns them."""

    for key in ("unevaluatedProperties", "unevaluatedItems"):
        rule = node.schema.get(key)

        if rule is True or not isinstance(rule, (dict, bool)):
            continue

        container_types = (dict,) if key == "unevaluatedProperties" else (list, tuple)
        unevaluated: list[object] = []

        for value in values:
            if isinstance(value, container_types):
                evaluated = _evaluated(spec, node, value, shapes=shapes, depth=depth, own=False)
                entries = (
                    cast(dict[str, object], value).items()
                    if isinstance(value, dict)
                    else enumerate(cast(list[object], value))
                )
                unevaluated += [item for place, item in entries if place not in evaluated]

        if rule is False and unevaluated:
            return f"it has {'a property' if key == 'unevaluatedProperties' else 'an item'} that its `{key}` of `false` does not allow"

        if isinstance(rule, dict):
            child = spec.node(rule, _pointer_join(node.pointer, key))

            if (reason := _mismatch(spec, child, unevaluated, shapes=shapes, depth=depth + 1)) is not None:
                return reason

    return None


def _evaluated(
    spec: _Spec,
    node: _Node,
    value: object,
    *,
    shapes: dict[str, _Shape],
    depth: int,
    own: bool = True,
    seen: set[str] | None = None,
) -> set[str | int]:
    """Return the names of the properties of an object, or the places of the items of an array, that a schema evaluates, as `unevaluatedProperties` and `unevaluatedItems` treat them.

    The schema evaluates those its own keywords do, and those that each schema it applies in place evaluates where the value matches that schema, as far as `_mismatch` checks it without `whole`. Those are the parts of its `allOf`, the variants of its `anyOf` and `oneOf`, its `if` with its `then` or else its `else`, and the schemas of its `dependentSchemas` whose property the object has.

    Where `own` is false, the schema's own `unevaluatedProperties` and `unevaluatedItems` are left out. The keywords that `_rewritten` returns are not the schema's own, so they evaluate nothing. A pattern that has no Python form and a dynamic reference evaluate every one. A schema already in `seen`, by its pointer, is not checked again."""

    # NOTE(impl): Each schema applies to the same value, so a schema checked a second time adds nothing that its first check has not.
    seen = set() if seen is None else seen

    if node.pointer in seen:
        return set()

    seen.add(node.pointer)
    made = _rewritten(spec, node)
    schema = {key: value for key, value in node.schema.items() if key not in made} if made else node.schema
    places: list[str | int] = []

    if isinstance(value, dict):
        places = list(cast(dict[str, object], value))

    elif isinstance(value, (list, tuple)):
        places = list(range(len(cast(list[object], value))))

    everything = set(places)
    evaluated: set[str | int] = set()

    if depth > 32 or "$dynamicRef" in schema or "$recursiveRef" in schema:
        return everything

    # An object's properties are evaluated by the names and patterns its `properties` and `patternProperties` have, and every one by `additionalProperties` and an `unevaluatedProperties` of its own.
    if isinstance(value, dict):
        patterns = [_python_pattern(pattern) for pattern in _mapping(schema.get("patternProperties"))]
        properties = _mapping(schema.get("properties"))

        if "additionalProperties" in schema or (own and "unevaluatedProperties" in schema) or None in patterns:
            return everything

        evaluated |= {
            place
            for place in places
            if place in properties or any(pattern.search(str(place)) for pattern in patterns if pattern is not None)
        }

    # An array's items are evaluated at the places its `prefixItems`, or the list of its `items`, cover, and every one by `items`, `additionalItems`, and an `unevaluatedItems` of its own. `contains` evaluates those its schema allows.
    elif isinstance(value, (list, tuple)):
        items_schema = schema.get("items")
        rule = schema.get("contains")

        if (
            isinstance(items_schema, (dict, bool))
            or "additionalItems" in schema
            or (own and "unevaluatedItems" in schema)
            or rule is True
        ):
            return everything

        num_listed = len(_array(schema.get("prefixItems"))) + len(_array(items_schema))
        evaluated |= set(range(min(len(places), num_listed)))

        if isinstance(rule, dict):
            contains = spec.node(rule, _pointer_join(node.pointer, "contains"))
            evaluated |= {
                place
                for place, item in enumerate(cast(list[object], value))
                if _mismatch(spec, contains, [item], shapes=shapes, depth=depth + 1, whole=False) is None
            }

    else:
        return evaluated

    test = schema.get("if")
    matches_if = test if isinstance(test, bool) else False

    if isinstance(test, dict):
        test_node = spec.node(test, _pointer_join(node.pointer, "if"))
        matches_if = _mismatch(spec, test_node, [value], shapes=shapes, depth=depth + 1, whole=False) is None

    branches: list[str] = []

    if "if" in schema:
        applying = ("if", "then") if matches_if else ("else",)
        branches = [key for key in applying if key in schema]

    # The parts of an `allOf` apply what they evaluate, as the value matches each where it matches the schema, and so do the branch of `if` that applies and the schema of `dependentSchemas` for each property the object has. A variant of an `anyOf` or a `oneOf` applies what it evaluates only where the value matches it.
    applied = [
        *[
            (part, _pointer_join(node.pointer, "allOf", index), False)
            for index, part in enumerate(_array(schema.get("allOf")))
        ],
        *[
            (part, _pointer_join(node.pointer, key, index), True)
            for key in ("anyOf", "oneOf")
            for index, part in enumerate(_array(schema.get(key)))
        ],
        *[(schema[key], _pointer_join(node.pointer, key), False) for key in branches],
        *[
            (part, _pointer_join(node.pointer, "dependentSchemas", name), False)
            for name, part in _mapping(schema.get("dependentSchemas")).items()
            if name in everything
        ],
    ]

    for part, pointer, conditional in applied:
        if not isinstance(part, dict):
            continue

        child = spec.node(part, pointer)

        if conditional and _mismatch(spec, child, [value], shapes=shapes, depth=depth + 1, whole=False) is not None:
            continue

        evaluated |= _evaluated(spec, child, value, shapes=shapes, depth=depth + 1, seen=seen)

    return evaluated


def _rewritten(spec: _Spec, node: _Node) -> frozenset[str]:
    """Return the keywords of a schema that `_Spec.node` made from its `unevaluatedProperties` and `unevaluatedItems` to type it: an `additionalProperties`, and an `items`, the same as those it makes. A schema that has one of them itself, the same as `_Spec.node` would make it, is treated as though it did not, which allows the properties or items that its `if`, `then`, `else`, and `dependentSchemas` evaluate too."""

    schema = node.schema
    rewritten: set[str] = set()

    if (
        "unevaluatedProperties" in schema
        and "additionalProperties" in schema
        and {"allOf", "anyOf", "oneOf"}.isdisjoint(schema)
        and schema["additionalProperties"]
        == spec.portable(schema["unevaluatedProperties"], _pointer_join(node.pointer, "unevaluatedProperties"))
    ):
        rewritten.add("additionalProperties")

    if (
        "unevaluatedItems" in schema
        and "items" in schema
        and {"anyOf", "oneOf"}.isdisjoint(schema)
        and schema["items"]
        == spec._unevaluated_items({key: value for key, value in schema.items() if key != "items"}, node.pointer)
    ):
        rewritten.add("items")

    return frozenset(rewritten)


# endregion


# endregion


# endregion


# region ### Resources ###
_FILE = b"raw file contents"
"""The example value of a file, which each target renders in its own way."""


class _Date(str):
    """The example value of a date, as text, which a target with a type of dates may render as one."""


class _DateTime(str):
    """The example value of a date and time, as text, which a target with a type of them may render as one."""


def _files_as_text(value: object) -> object:
    """Return an example value with each file in it, `_FILE`, replaced by a string, for a place that cannot contain a file."""

    if value is _FILE:
        return "string"

    if isinstance(value, dict):
        return {key: _files_as_text(item) for key, item in value.items()}

    if isinstance(value, list):
        return [_files_as_text(item) for item in value]

    if isinstance(value, tuple):
        return tuple(_files_as_text(item) for item in cast(tuple[object, ...], value))

    return value


_JSONL_MEDIA = frozenset(
    {
        "application/x-ndjson",
        "application/jsonl",
        "application/x-jsonl",
        "application/jsonlines",
        "application/x-jsonlines",
    }
)
"""The media types of a response that sends one JSON value a line."""


class _Param(msgspec.Struct, dict=True):
    """A path, query, header, or cookie parameter of an operation."""

    name: str
    """The name the API uses."""

    where: str
    """Where the parameter goes: `path`, `query`, `header`, or `cookie`."""

    required: bool
    """Whether the parameter is required."""

    node: _Node
    """The schema of the parameter."""

    description: str | None
    """The description of the parameter."""

    deprecated: bool = False
    """Whether the parameter is deprecated."""

    explode: bool | None = None
    """Whether an array or object is exploded into separate values."""

    style: str | None = None
    """How the parameter is serialized."""

    example: object = None
    """An example value."""

    media: str | None = None
    """The media type of the parameter's `content`, where its `content` rather than its schema says how it is serialized."""

    reserved: bool = False
    """Whether a query parameter sends reserved characters as they are, as `allowReserved` says."""

    dotted: tuple[str, ...] = ()
    """The names of the query parameters with dots, such as `inserted_at.gt`, that an object parameter has as its properties."""

    renamed: str | None = None
    """The name the SDKs use for the parameter, where the `param` extension of the parameter or its schema names it."""


class _Body(msgspec.Struct, dict=True):
    """The body of a request."""

    content_type: str
    """The media type, such as `application/json`, in lowercase and without its parameters."""

    node: _Node
    """The schema of the body."""

    required: bool
    """Whether the body is required."""

    description: str | None
    """The description of the body."""

    parameters: str = ""
    """The parameters of the media type in their own case, such as `charset=utf-8`, sent with it in the `Content-Type` header, or empty where it has none."""

    encodings: dict[str, tuple[str, bool, bool]] = {}
    """How each property of a form or multipart body that its `encoding` names is serialized: in an OpenAPI style, described by the style, whether it explodes, and whether it keeps reserved characters, or as `json` or `text` by its content type."""

    part_types: dict[str, str] = {}
    """The content type of each part of a multipart body that its `encoding` names."""

    example: object = None
    """The example its media type has, or `None` where it has none."""

    declared: _Node | None = None
    """The schema the document has for the body, which differs from `node` where the SDKs send the body as the caller's bytes, or `None` where it is not known."""

    declared_types: tuple[str, ...] = ()
    """The media types the document lists for the body, in lowercase and without their parameters."""

    json_without_files: bool = False
    """Whether a multipart body is sent as JSON where the call passes no file, as an operation that takes the body as either allows."""


class _Reply(msgspec.Struct, dict=True):
    """The successful response of an operation."""

    status: str
    """The status code, such as `200`."""

    content_type: str | None
    """The media type, in lowercase and without its parameters, or `None` for an empty response."""

    node: _Node | None
    """The schema of the body, or `None` for an empty or untyped response."""

    description: str | None
    """The description of the response."""

    has_example: bool = False
    """Whether the media type of the body has an example of its own."""

    example: object = None
    """The example of the media type of the body, as `listed_example` returns it, or `None` where it has none."""

    at: str | None = None
    """The JSON pointer of the schema of the body, before any `$ref` there is followed, or `None` where there is none."""

    bodiless: tuple[str, ...] = ()
    """The statuses of the other successful responses, which declare no body, where this response has one."""


class _Endpoint(msgspec.Struct, dict=True):
    """A method of the SDK, with its operation."""

    path: tuple[str, ...]
    """The names of the resource and every resource above it, from the top; empty for a method of the client itself."""

    name: str
    """The name of the method."""

    config: _Method
    """The method's settings."""

    verb: str
    """The HTTP method, in lowercase."""

    route: str
    """The path of the endpoint, such as `/accounts/{account_id}`."""

    operation: dict[str, object]
    """The OpenAPI operation."""

    params: list[_Param]
    """The path, query, header, and cookie parameters, in the order the operation lists them."""

    body: _Body | None
    """The request body."""

    reply: _Reply
    """The successful response."""

    page: dict[str, object] | None = None
    """The pagination scheme the method matches."""

    page_items: _Node | None = None
    """The schema of each item of a page."""

    server: str = ""
    """The URL of the operation's own server, which its requests go to in place of the client's base URL, or empty where it has none."""


class _Streaming(msgspec.Struct, dict=True):
    """How a method streams its response."""

    protocol: Literal["sse", "jsonl"]
    """How the events are framed: `sse` for server-sent events, or `jsonl` for one JSON value a line."""

    discriminator: str | None
    """The parameter that asks for a stream, or `None` if the method always streams."""

    event: _Node | None
    """The schema of each event, or `None` if the OpenAPI spec leaves it untyped."""

    params_type_name: str | None
    """The base name of the parameter types of a method that streams only when asked."""

    synthesize: bool
    """Whether each event is delivered as an object of its SSE event type and its parsed data."""


class _Pathed(Protocol):
    """An item that belongs to a resource, named by its path."""

    @property
    def path(self) -> tuple[str, ...]:
        """The names of the resource and every resource above it, from the top."""

        ...


def _grouped[T: _Pathed](items: Iterable[T]) -> dict[tuple[str, ...], list[T]]:
    """Return items grouped by the path of the resource each belongs to, each group in the items' order."""

    groups: dict[tuple[str, ...], list[T]] = {}

    for item in items:
        groups.setdefault(item.path, []).append(item)

    return groups


class _ModelEntry(msgspec.Struct, dict=True):
    """A model of the config."""

    path: tuple[str, ...]
    """The names of the resource and every resource above it; `("$shared",)` for a shared model."""

    name: str
    """The name of the model, in snake case."""

    pointer: str
    """The JSON pointer of the model's schema."""

    config: _Model
    """The model's settings."""


class _Alias(msgspec.Struct, dict=True):
    """Another name of a method or model, kept so that code using the old name keeps working."""

    path: tuple[str, ...]
    """The names of the resource the alias is declared in and every resource above it."""

    name: str
    """The alias, in snake case."""

    to: str
    """The method the alias stands for, in the same resource, or the JSON pointer of the model it stands for."""

    deprecated: str | None
    """The deprecation message of the alias in this language, or `None` if it is not deprecated."""


class _Webhook(msgspec.Struct, dict=True):
    """A method that verifies and parses the payload of a webhook."""

    path: tuple[str, ...]
    """The names of the resource and every resource above it."""

    name: str
    """The name of the method."""

    config: _Method
    """The method's settings."""

    events: list[tuple[str, _Node]]
    """The name and payload schema of each webhook event, in the order of the OpenAPI document."""

    discriminator: str | None
    """The property that tells the payloads apart, if any."""

    key_option: str | None
    """The client option that provides the signing key, or `None` if the method does not verify payloads."""

    key_encoding: Literal["base64", "utf-8"]
    """How the signing key is encoded."""


class _Socket(msgspec.Struct, dict=True):
    """A websocket method, which opens a connection that sends and receives events."""

    path: tuple[str, ...]
    """The names of the resource and every resource above it."""

    name: str
    """The name of the method."""

    config: _Method
    """The method's settings."""

    route: str
    """The path of the handshake endpoint, such as `/feed/{channel_id}`."""

    client_event: _Node
    """The schema of the events the client sends."""

    server_event: _Node
    """The schema of the events the server sends."""

    query: _Node | None
    """The schema of the query parameters of the handshake, if any."""


type _Level = Literal["fatal", "error", "warning", "note"]
"""How serious a problem in the OpenAPI spec or the config is: `fatal` stops the run, `error` leaves the SDK wrong or missing a part, `warning` may, and `note` is a possible improvement."""

_LEVELS: tuple[_Level, ...] = ("note", "warning", "error", "fatal")
"""The levels of a problem, from the least serious to the most."""


class _Diagnostic(msgspec.Struct):
    """A problem in the OpenAPI spec or the config that the run reports and does not stop for."""

    code: str
    """The type of the problem, such as `Endpoint/NotConfigured`, by which `diagnostics.ignored` turns it off."""

    level: _Level
    """How serious the problem is."""

    message: str
    """What the problem is and how to resolve it."""

    location: str = ""
    """Where the problem is: an operation, such as `get /books`, a JSON pointer into the OpenAPI spec, or a path in the config, or empty where it has no one place."""


class _SpecError(ValueError):
    """A problem in the OpenAPI spec or the config that stops the run, with its type and level."""

    def __init__(self, code: str, message: str, *, level: _Level = "error") -> None:
        """Make the refusal.

        Args:
            code (str): The type of the problem, such as `Security/SchemeNotFound`.

            message (str): What the problem is and how to resolve it.

            level (_Level, optional): How serious the problem is. Defaults to "error"."""

        super().__init__(message)
        self.code = code
        """The type of the problem."""

        self.level: _Level = level
        """How serious the problem is."""


_PAGE_PURPOSES = frozenset(
    {
        "items",
        "next_cursor_param",
        "previous_cursor_param",
        "next_cursor_id_param",
        "previous_cursor_id_param",
        "offset_count_param",
        "page_number_param",
        "max_per_page",
        "next_cursor_field",
        "previous_cursor_field",
        "cursor_item_id",
        "offset_total_count_field",
        "offset_count_start_field",
        "current_page_number_field",
        "total_page_count_field",
        "cursor_url_field",
        "has_next_page",
    }
)
"""The purposes the properties of a pagination scheme can have."""


def _page_purposes(table: dict[str, dict[str, object]]) -> list[str]:
    """Return the purpose of each property of a pagination scheme that has one, searching nested objects and the properties of an array's items."""

    purposes: list[str] = []

    for prop in table.values():
        purpose = _mapping(_ext(prop, "pagination-property")).get("purpose")
        element = prop.get("items")
        nested = element.get("properties") if prop.get("type") == "array" and isinstance(element, dict) else None

        if purpose:
            purposes.append(str(purpose))

        purposes += _page_purposes(_mappings(nested or prop.get("properties")))

    return purposes


def _unknown_keys(config: object) -> list[tuple[str, list[str]]]:
    """Return the path of each key of a config that no setting names, with the names of the settings beside it, found by walking the config beside the types its settings are parsed as."""

    unknown: list[tuple[str, list[str]]] = []
    stack: list[tuple[object, msgspec.inspect.Type, str]] = [(config, msgspec.inspect.type_info(_Config), "")]

    while stack:
        value, setting_type, where = stack.pop()

        # A value of a union is checked against the member of the union that it is.
        if isinstance(setting_type, msgspec.inspect.UnionType):
            setting_type = next(
                (
                    member
                    for member in setting_type.types
                    if (
                        isinstance(value, dict)
                        and isinstance(member, (msgspec.inspect.StructType, msgspec.inspect.DictType))
                    )
                    or (isinstance(value, list) and isinstance(member, msgspec.inspect.ListType))
                ),
                setting_type,
            )

        if isinstance(setting_type, msgspec.inspect.StructType) and isinstance(value, dict):
            fields = {field.encode_name: field.type for field in setting_type.fields}

            for key, item in value.items():
                at = f"{where}.{key}" if where else str(key)

                if key in fields:
                    stack.append((item, fields[key], at))

                else:
                    unknown.append((at, sorted(fields)))

        elif isinstance(setting_type, msgspec.inspect.DictType) and isinstance(value, dict):
            stack += [
                (item, setting_type.value_type, f"{where}.{key}" if where else str(key)) for key, item in value.items()
            ]

        elif isinstance(setting_type, msgspec.inspect.ListType) and isinstance(value, list):
            stack += [(item, setting_type.item_type, f"{where}.{index}") for index, item in enumerate(value)]

    return sorted(unknown)


def _location_key(location: str) -> str:
    """Return a location as `diagnostics.ignored` compares it: an operation with its method in lowercase and single spaces, and anything else as it is, without surrounding space."""

    verb, _, route = location.strip().partition(" ")

    return f"{verb.lower()} {route.strip()}" if route and verb.lower() in _HTTP_METHODS else location.strip()


class _Api:
    """The resources, methods, and models of an SDK, parsed from the config and the OpenAPI spec."""

    def __init__(self, spec_data: bytes, config_data: bytes, *, language: str) -> None:
        self.language = language
        """The language the SDK is built for: `python`, `typescript`, or `openapi`."""

        raw_config = _load(config_data, code="UserGeneratedFatalError")

        try:
            self.config = msgspec.convert(raw_config, type=_Config, strict=False)

        except msgspec.ValidationError as error:
            raise _SpecError("UserGeneratedFatalError", f"The config is not valid: {error}.", level="fatal") from error

        self.unknown_keys = _unknown_keys(raw_config)
        """The path of each key of the config that Pristine SDK does not recognize, with the names it recognizes there."""

        self.query_formats_set = bool(_mapping(_mapping(raw_config).get("query_settings")))
        """Whether the config sets `query_settings`, whose formats then serialize each query parameter that names no style of its own."""

        self.diagnostics: list[_Diagnostic] = []
        """The problems the run has reported, in the order it found them."""

        self.reported: set[tuple[str, str, str]] = set()
        """The type, location, and message of each problem the run has reported."""

        self.ignored: dict[str, tuple[bool, set[str]]] = {}
        """Whether `diagnostics.ignored` turns each type of problem it names off everywhere, and the locations where it turns it off."""

        self.ignored_headers: dict[int, list[str]] = {}
        """The required header parameters that OpenAPI ignores, by the `id` of each operation that lists them."""

        aliases = {self.language, "node"} if self.language == "typescript" else {self.language}

        # A type is off everywhere where it is `true` or an entry names this language, and an entry that is a string or names a location turns it off there.
        for code, ignored in _mapping(self.config.diagnostics.get("ignored")).items():
            entries = ignored if isinstance(ignored, list) else []
            everywhere = ignored is True or any(
                isinstance(entry, dict) and entry.get("target") in aliases for entry in entries
            )
            places = {
                _location_key(str(entry["location"] if isinstance(entry, dict) else entry))
                for entry in entries
                if not isinstance(entry, dict) or "location" in entry
            }
            self.ignored[code] = (everywhere, places)

        # The earlier normalizer is the default before the 2026-05-06 edition, and `settings.normalizer` chooses either.
        transforms = self.config.openapi.get("transforms") or self.config.openapi.get("transformations")
        normalizer = self.config.settings.normalizer or (
            "v2" if (self.config.edition or "2025-10-08") >= "2026-05-06" else "v1"
        )
        self.spec = _Spec(
            _load(spec_data),
            [_mapping(transform) for transform in _array(transforms)],
            diagnose=self.diagnose,
            generic_documentation=normalizer == "v1",
        )
        """The OpenAPI spec, with the config's transforms applied."""

        self.names = _Namer(self.config.custom_casings)
        """The casing and plural forms of names, with the config's custom casings."""

        self.client_fills: dict[tuple[str, str], str] = {}
        """The client option that fills each parameter where the call leaves it out, by the parameter's place and name: the first option, in the config's order, that names it."""

        for option, opt in self.config.client_settings.opts.items():
            for where, name in (
                ("path", opt.send_as_path_param),
                ("query", opt.send_as_query_param),
                ("body", opt.send_as_body_param),
            ):
                if name:
                    self.client_fills.setdefault((where, name), option)

        schemes = _mapping(_mapping(self.spec.document.get("components")).get("securitySchemes"))
        self.scheme_map = {
            name: self.spec.resolve(scheme) for name, scheme in schemes.items()
        } | self.config.security_schemes
        """The security schemes of the OpenAPI document, with the config's in place of any of the same name."""

        # The SDKs send a scheme's credentials from the client options with the roles its kind takes, one option to a role. A scheme whose options lack one of them has nothing to send, and an option with another role, or a role another option has, is never sent. An OAuth scheme without a client credentials flow, or whose option is a `value` rather than a client ID, takes its access token as a bearer token.
        by_scheme: dict[str, set[str]] = {}

        for opt_name, opt in self.config.client_settings.opts.items():
            if opt.auth:
                security_scheme = opt.auth.get("security_scheme")

                if not security_scheme:
                    raise _SpecError(
                        "Security/SchemeNotValid",
                        f"The client option {opt_name} provides credentials, but names no security scheme.",
                    )

                scheme_name = str(security_scheme)

                if scheme_name not in self.scheme_map:
                    raise _SpecError(
                        "Security/SchemeNotFound",
                        f"The client option {opt_name} provides credentials for the security scheme {scheme_name}, which neither the OpenAPI document nor the config defines.",
                    )

                roles = by_scheme.setdefault(scheme_name, set())
                role = opt.auth.get("role", "value")

                if role in roles:
                    raise _SpecError(
                        "Security/InvalidSchemeRole",
                        f"The client option {opt_name} has the role `{role}`, which another option has.",
                    )

                roles.add(role)

        self.scheme_roles = by_scheme
        """The roles of the client options of each security scheme that has them."""

        for scheme_name, roles in by_scheme.items():
            scheme = self.scheme_map[scheme_name]
            kind, http = _scheme_kind(scheme)
            needed = allowed = {"value"}

            if not _is_sent(scheme):
                stated = scheme.get("type") if kind != "http" else f"http {scheme.get('scheme')}"

                raise _SpecError(
                    "Security/SchemeNotValid",
                    f"The client options of the security scheme {scheme_name} provide credentials of a kind the SDKs cannot send ({stated}). They send API keys, OAuth and OpenID Connect tokens, and HTTP bearer, basic, and digest credentials.",
                )

            if self.token_url(scheme_name) is not None:
                needed = allowed = {"client_id", "client_secret"}

            elif kind == "http" and http == "digest":
                needed = allowed = {"username", "password"}

            # A basic credential may be a username alone, such as an API key sent as the username.
            elif kind == "http" and http == "basic":
                needed, allowed = {"username"}, {"username", "password"}

            if not needed <= roles:
                raise _SpecError(
                    "Security/SchemeNotValid",
                    f"The security scheme {scheme_name} needs client options with the roles {', '.join(f'`{role}`' for role in sorted(needed - roles))}, which no option has.",
                )

            if roles - allowed:
                raise _SpecError(
                    "Security/InvalidSchemeRole",
                    f"The security scheme {scheme_name} takes only the roles {', '.join(f'`{role}`' for role in sorted(allowed))}, not {', '.join(f'`{role}`' for role in sorted(roles - allowed))}.",
                )

            # A keyword is the name of an HTTP authentication scheme, which RFC 7235 makes a token. It is sent by basic credentials and bearer tokens, and not by an API key, a token fetch, or digest.
            keyword = {**scheme, **_mapping(_ext(scheme, "auth"))}.get("scheme_keyword")
            sent = (
                kind != "apikey"
                and needed != {"client_id", "client_secret"}
                and not (kind == "http" and http == "digest")
            )

            if sent and keyword and not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", str(keyword)):
                raise _SpecError(
                    "Security/SchemeNotValid",
                    f"The security scheme {scheme_name} has the keyword {keyword!r}, which is not an HTTP authentication scheme name. A name has only letters, digits, and the characters !#$%&'*+-.^_`|~.",
                )

        self.models: dict[str, _ModelEntry] = {}
        """The models of the config, by the JSON pointer of each model's schema."""

        self.used: dict[str, _Node] = {}
        """Every schema that a method, an event, or a model whose config forces it reaches, by its JSON pointer."""

        self.received: frozenset[str] = frozenset()
        """The JSON pointers of the schemas that a response, an event, or a model whose config forces it reaches."""

        self.uses: Counter[str] = Counter()
        """How many times `reachable` reached each schema in its last walk, by its JSON pointer."""

        self.query_arrays: dict[bool, list[str]] = {True: [], False: []}
        """The places of the query arrays that the query settings serialize, under whether each name ends with `[]`."""

        self.endpoints: list[_Endpoint] = []
        """The HTTP methods of the SDK, by resource in the config's order, and within a resource in the order `create`, `retrieve`, `update`, `list`, `delete`, then by name."""

        self.files_contained: dict[str, bool] = {}
        """Whether a value of each schema may contain a file, by its JSON pointer, as `contains_file` finds it."""

        self.resources: dict[tuple[str, ...], _Resource] = {}
        """The resources of the config, by path."""

        self.method_aliases: list[_Alias] = []
        """The other names the config has for methods."""

        self.model_aliases: list[_Alias] = []
        """The other names the config has for models."""

        self.webhooks: list[_Webhook] = []
        """The webhook methods of the config."""

        self.sockets: list[_Socket] = []
        """The websocket methods of the config."""

        self.param_models: dict[str, str] = {}
        """The JSON pointer of the model that is the parameter version of a model, by that model's pointer."""

        self.transformed = copy.deepcopy(self.spec.document) if language != "openapi" else self.spec.document
        """The OpenAPI document with the config's transforms, before this language's handling of its extensions rewrites it."""

        if language != "openapi":
            self.spec.bind_dynamic_references()

        served = _mapping(self.transformed.get("components")).get("securitySchemes")
        self.mock_schemes = (
            {name: self.spec.resolve(_mapping(scheme)) for name, scheme in _mapping(served).items()}
            if served is not None
            else None
        )
        """The security schemes the mock server checks, as the SDK's `openapi.yaml` defines them, or `None` where it has none, so that the mock server checks no requirement."""

        settings = self.config.client_settings
        self.mock_options = dict(self.test_options())
        """The client options the SDK's tests make every client with, and their values, as `test_options` returns them."""

        option_headers: dict[str, str] = {}

        for name, value in self.mock_options.items():
            opt = settings.opts[name]

            if opt.send_in_header and not opt.auth:
                option_headers[str(opt.send_in_header).lower()] = (
                    str(value).lower() if opt.type == "boolean" else str(value)
                )

        self.mock_headers = {name.lower(): value for name, value in settings.default_headers.items()} | option_headers
        """The headers, by lowercase name, of a request of the SDK's tests before its credentials, which replace them: the config's default headers, then the options sent in a header."""

        self.mock_credentials = self.test_credentials()
        """What the credential of each security scheme with client options adds to a request of the SDK's tests, as `test_credentials` returns it."""

        self.mock_request = self.test_request(list(self.mock_credentials))
        """The credentials of a request of the SDK's tests where a method may send every credential, as `test_request` returns them."""

        self.lower_extensions()
        self.extension_methods()
        self.deduplicate(self.config.resources)
        self.walk(self.config.resources, ())

        tags = {
            tag.get("name"): _text(tag.get("description"))
            for tag in map(_mapping, _array(self.spec.document.get("tags")))
        }
        self.tag_docs: dict[tuple[str, ...], str | None] = {}
        """The description of the last tag with one of the first method the config lists for each resource, by the resource's path."""

        # A method's later tags are the more specific, as in `Users` then `Bulk operations`, so the last one with a description describes its resource.
        for endpoint in self.endpoints:
            described = [tag_entry for tag in _strings(endpoint.operation.get("tags")) if (tag_entry := tags.get(tag))]
            self.tag_docs.setdefault(endpoint.path, described[-1] if described else None)

        # The methods of a resource come in the order `create`, `retrieve`, `update`, `list`, `delete`, and then by name, and the resources in the config's order.
        resources = {
            path: index for index, path in enumerate(dict.fromkeys(endpoint.path for endpoint in self.endpoints))
        }
        standard = ("create", "retrieve", "update", "list", "delete")
        self.endpoints.sort(
            key=lambda endpoint: (
                resources[endpoint.path],
                standard.index(endpoint.name) if endpoint.name in standard else len(standard),
                endpoint.name,
            )
        )
        self.link_models()
        self.schemes = self.pagination_schemes()
        """The pagination schemes of the config, each name once, as `pagination_schemes` returns them."""

        self.pages: dict[str, dict[str, object]] = {}
        """The pagination schemes that a method uses, by name."""

        for endpoint in self.endpoints:
            self.match_page(endpoint)

        self.drop_unused_models()

        self.body_properties: dict[str, dict[str, _Node]] = {}
        """The properties of each request body whose examples have been checked, by the body schema's pointer."""

        self.params_by_name: dict[int, dict[tuple[str, str], _Param]] = {}
        """The parameters of each method whose examples have been checked, by their place and name, by the `id` of the method, which `endpoints` keeps."""

        self.variants_by_endpoint: dict[int, list[tuple[str, _Node]] | None] = {}
        """The variants of the body of each method, as `body_variants` returns them, by the `id` of the method, which `endpoints` keeps."""

        self.endpoints_at = _grouped(self.endpoints)
        """The methods of each resource, by its path, in the order of `endpoints`."""

        self.webhooks_at = _grouped(self.webhooks)
        """The webhook methods of each resource, by its path."""

        # The type of a webhook method is named after the method, and the type of each of its events that is not a model after the event, so a name two of them in one resource would share is an error. Each target refuses types of one name that its resources' files or namespaces would share.
        for hooks in self.webhooks_at.values():
            type_names: dict[str, tuple[str | None, str]] = {}

            for webhook in hooks:
                key = self.names.snake(webhook.name)
                where = ".".join((*webhook.path, webhook.name))

                if key in type_names:
                    raise _SpecError(
                        "Model/GeneratedNameClash",
                        f"The webhook methods {type_names[key][1]} and {where} would have the same type name.",
                    )

                type_names[key] = (None, where)

            for webhook in hooks:
                for event, node in webhook.events:
                    if node.pointer in self.models:
                        continue

                    pointer, owner = type_names.setdefault(
                        self.names.snake(event), (node.pointer, f"the event {event}")
                    )

                    if pointer != node.pointer:
                        raise _SpecError(
                            "Model/GeneratedNameClash",
                            f"The event {event} of the webhook method {webhook.name} would have the same type name as {owner}; name the events apart in the method's `event_types`.",
                        )

        self.sockets_at = _grouped(self.sockets)
        """The websocket methods of each resource, by its path."""

        self.models_at = _grouped(self.models.values())
        """The models of each resource, by its path."""

        self.method_aliases_at = _grouped(self.method_aliases)
        """The method aliases of each resource, by its path."""

        self.model_aliases_at = _grouped(self.model_aliases)
        """The model aliases of each resource, by its path."""

        self.bad_defaults: set[str] = set()
        """The JSON pointers of the schemas whose default the schema does not allow, which is not used."""

        self.shapes: dict[str, _Shape] = {}
        """What each schema checked against an example, default, or README parameter allows, by its JSON pointer."""

        self.sampling: dict[str, int] = {}
        """The least depth at which `sample` is making a value of each schema, by its JSON pointer."""

        self.load_environments()
        self.check_config()
        self.check_schemas()
        self.check_methods()

    # region === Config ===
    def wanted(self, *, skip: bool | list[str], only: list[str] | None, where: str = "") -> bool:
        """Return whether a resource, method, or model is generated for this language. Where `where`, the dotted path of an entry of the config, sets both `skip` and `only`, only `skip` applies."""

        aliases = {self.language, "node"} if self.language == "typescript" else {self.language}

        if where and skip and only is not None:
            self.diagnose(
                "Unsupported/SkipAndOnly",
                "warning",
                f"{where} sets both `skip` and `only`, so only `skip` applies.",
                location=where,
            )
            only = None

        if skip is True or (isinstance(skip, list) and aliases & set(skip)):
            return False

        return only is None or bool(aliases & set(only))

    def lower_extensions(self) -> None:
        """Rewrite the OpenAPI document for this language: drop every use of a schema whose `skip` extension skips it, and copy each parameter's own `useDefault` and `empty-object` extensions onto its schema."""

        # NOTE(design): The OpenAPI target outputs the document it parses, so the document is left as it is.
        if self.language == "openapi":
            return

        document = self.spec.document
        skipped: set[str] = set()
        stack: list[tuple[object, str]] = [(document, "#")]

        while stack:
            node, pointer = stack.pop()

            if isinstance(node, list):
                stack += [(item, _pointer_join(pointer, index)) for index, item in enumerate(node)]

                continue

            if not isinstance(node, dict):
                continue

            stack += [(value, _pointer_join(pointer, key)) for key, value in node.items()]
            skip = _ext(node, "skip")

            if isinstance(skip, (bool, list)) and not self.wanted(skip=skip, only=None):
                skipped.add(pointer)

            schema = node.get("schema")

            if isinstance(node.get("in"), str) and isinstance(schema, dict):
                for name in ("useDefault", "empty-object"):
                    if _ext(node, name) is not None:
                        schema["x-pristine-sdk-" + name] = _ext(node, name)

        if not skipped:
            return

        stack = [(document, "#")]

        while stack:
            node, pointer = stack.pop()

            if isinstance(node, list):
                stack += [(item, _pointer_join(pointer, index)) for index, item in enumerate(node)]

                continue

            if not isinstance(node, dict) or pointer in skipped:
                continue

            properties = node.get("properties")

            if isinstance(properties, dict) and node.get("type") in ("object", None):
                dropped = {
                    name
                    for name, prop in properties.items()
                    if _reaches(self.spec, prop, pointer=_pointer_join(pointer, "properties", name), targets=skipped)
                }
                node["properties"] = {name: prop for name, prop in properties.items() if name not in dropped}

                if isinstance(node.get("required"), list) and dropped:
                    node["required"] = [name for name in _array(node["required"]) if name not in dropped]

            for key in ("oneOf", "anyOf", "allOf"):
                if isinstance(node.get(key), list):
                    node[key] = [
                        part
                        for index, part in enumerate(_array(node[key]))
                        if not _reaches(self.spec, part, pointer=_pointer_join(pointer, key, index), targets=skipped)
                    ]

            # NOTE(design): A skipped schema as the items or values of a collection becomes a schema that allows any value, as the collection itself is still wanted.
            for key in ("items", "additionalProperties", "unevaluatedItems", "unevaluatedProperties"):
                if key in node and _reaches(self.spec, node[key], pointer=_pointer_join(pointer, key), targets=skipped):
                    node[key] = {}

            patterns = node.get("patternProperties")
            patterns = patterns if isinstance(patterns, dict) else {}

            for pattern, child in list(patterns.items()):
                if _reaches(
                    self.spec, child, pointer=_pointer_join(pointer, "patternProperties", pattern), targets=skipped
                ):
                    patterns[pattern] = {}

            stack += [(value, _pointer_join(pointer, key)) for key, value in node.items()]

    def model_wanted(self, pointer: str) -> bool:
        """Return whether the schema at a JSON pointer may be a model in this language, unless its `skip` or `model-skip` extension skips it or its `model-only` extension names only other languages."""

        schema = _mapping(_pointer_get(self.spec.document, pointer))
        skip = _ext(schema, "skip")
        model_skip = _ext(schema, "model-skip")
        only = _ext(schema, "model-only")

        return (
            self.wanted(skip=skip if isinstance(skip, (bool, list)) else False, only=None)
            and self.wanted(skip=model_skip if isinstance(model_skip, (bool, list)) else False, only=None)
            and self.wanted(skip=False, only=_strings(only) if only is not None else None)
        )

    def type_name(self, node: _Node) -> str | None:
        """Return the name a schema's `naming` extension sets for its type in this language, if any."""

        naming = _mapping(_ext(node.schema, "naming"))
        names = _mapping(naming.get(self.language) or (naming.get("node") if self.language == "typescript" else None))

        return _text(names.get("type_name"))

    def multipart_array_format(self) -> str:
        """Return how the config's `multipart_settings` serialize an array or object of a multipart body that its `encoding` does not name, `brackets` where the config sets none.

        The formats are `brackets` as `items[]=a&items[]=b`, `repeat` as `items=a&items=b`, `indices` as `items[0]=a&items[1]=b`, and `comma` as `items=a,b`, each with an object's properties as `object[property]`."""

        array_format = self.config.multipart_settings.get("array_format")

        if array_format is not None and array_format not in ("brackets", "repeat", "indices", "comma"):
            raise ValueError(
                f"`multipart_settings.array_format` is {array_format!r}, not `brackets`, `repeat`, `indices`, or `comma`."
            )

        return array_format or "brackets"

    def package_constants(self) -> dict[str, object]:
        """Return the constants the config's `constants.package` has the root package of each SDK export, by name."""

        constants = _mapping(self.config.constants.get("package"))

        for name in constants:
            if (
                not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name)
                or keyword.iskeyword(name)
                or name in _JAVASCRIPT_RESERVED
            ):
                raise ValueError(
                    f"The constant {name!r} of `constants.package` is not a name both Python and TypeScript allow."
                )

        return constants

    def params_setting(self, endpoint: _Endpoint) -> str | bool | None:
        """Return the `param` extension of a method's request body schema: the name of the method's parameters type, false where the type is not part of the SDK's named types, or `None` where the schema does not say."""

        setting = _ext(endpoint.body.node.schema, "param") if endpoint.body is not None else None

        return setting if isinstance(setting, (str, bool)) else None

    def model_name(self, entry: _ModelEntry) -> str:
        """Return the name of a model's type in this language: the name its schema's `naming` extension sets, else its name in the config, which the config's other settings refer to it by."""

        return (
            self.type_name(self.spec.node(_pointer_get(self.spec.document, entry.pointer), entry.pointer)) or entry.name
        )

    def default_value(self, node: _Node) -> tuple[bool, object]:
        """Return whether the SDK sends a value for an argument the call leaves out, and the value: the single value of an enum its `const` extension says never grows, or the default its `useDefault` extension says to use. Only a string, number, or Boolean is sent this way, as a method's signature cannot share a list or mapping between calls."""

        values = _enum_values(node.schema)
        default: tuple[bool, object] = (False, None)

        if _ext(node.schema, "const") is True and values is not None and len(values) == 1:
            default = (True, values[0])

        elif _ext(node.schema, "const") is True and "const" in node.schema:
            default = (True, node.schema["const"])

        elif (
            _ext(node.schema, "useDefault") is True
            and "default" in node.schema
            and node.pointer not in self.bad_defaults
        ):
            default = (True, node.schema["default"])

        return default if isinstance(default[1], (str, int, float, bool)) else (False, None)

    def documented(self, endpoint: _Endpoint) -> bool:
        """Return whether a method has code samples in the API documentation: unless it, or a resource above it, sets `document` to false."""

        # A method of the client itself belongs to the `$client` resource, at the empty path.
        paths = [endpoint.path[:depth] for depth in range(1, len(endpoint.path) + 1)] or [()]
        resources = (self.resources.get(path) for path in paths)

        return endpoint.config.document and all(resource is None or resource.document for resource in resources)

    def diagnose(self, code: str, level: _Level, message: str, *, location: str = "") -> None:
        """Report a problem the run does not stop for, unless `diagnostics.ignored` turns its type off everywhere, for this language, or at its location."""

        everywhere, places = self.ignored.get(code, (False, set()))

        # A problem found again, as when a method's response is checked for each file that names it, is reported once.
        if not everywhere and _location_key(location) not in places and (code, location, message) not in self.reported:
            self.reported.add((code, location, message))
            self.diagnostics.append(_Diagnostic(code=code, level=level, message=message, location=location))

    def load_environments(self) -> None:
        """Take the first server of the OpenAPI document as the environment of a config that names none, and check each environment's URL.

        A protocol-relative URL is taken as HTTPS, and another relative one as relative to `http://localhost/`, and each is reported. A URL that has no scheme and host, with each variable at its default, or that has a variable that neither a server nor a client option fills, is reported."""

        variables = set(self.server_options())
        servers = [_mapping(server) for server in _array(self.spec.document.get("servers"))]
        served = not self.config.environments and bool(servers)

        for server in servers:
            variables |= set(_mappings(server.get("variables")))

        if served:
            self.config.environments["production"] = str(servers[0].get("url") or "/")

        for name, url in self.config.environments.items():
            where, subject = (
                ("#/servers/0", "the server") if served else (f"environments.{name}", f"the environment {name}")
            )

            if url.startswith("//"):
                self.config.environments[name] = f"https:{url}"
                self.diagnose(
                    "Environment/ProtocolRelativeURL",
                    "note",
                    f"The URL of {subject}, `{url}`, has no scheme, so it is taken as `https:{url}`.",
                    location=where,
                )

            # A relative URL is relative to where the OpenAPI document is served, which the SDKs cannot know, so it is resolved against the base URL of a document that names no server.
            elif not urllib.parse.urlsplit(re.sub(r"\{[^{}]+\}", "x", self.default_url(url))).scheme:
                self.config.environments[name] = urllib.parse.urljoin("http://localhost/", url)
                self.diagnose(
                    "Environment/RelativeURL",
                    "warning",
                    f"The URL of {subject}, `{url}`, is relative to where the OpenAPI document is served, which the SDKs cannot know, so it is taken as `{self.config.environments[name]}`; add a scheme and a host to it.",
                    location=where,
                )

            template = self.config.environments[name]
            parts = urllib.parse.urlsplit(re.sub(r"\{[^{}]+\}", "x", self.default_url(template)))
            unfilled = [variable for variable in re.findall(r"\{([^{}]+)\}", template) if variable not in variables]

            if parts.scheme not in ("http", "https") or not parts.netloc or unfilled:
                self.diagnose(
                    "Environment/InvalidURL",
                    "error",
                    f"The URL of {subject}, `{template}`, is not a URL with a scheme, such as `https://`, and a host, whose variables a server or a client option fills.",
                    location=where,
                )

    # region --- Checking the config ---
    def check_config(self) -> None:
        """Report each operation of the OpenAPI document that the config leaves out, an endpoint both named and left out, an unknown edition, a setting known by an earlier name, and a setting that has no defined behavior. Reject a setting whose value the SDKs cannot use."""

        unspecified = {_location_key(endpoint) for endpoint in self.config.unspecified_endpoints}
        specified: set[str] = set()
        stack = list(self.config.resources.values())

        while stack:
            resource = stack.pop()
            stack += resource.subresources.values()
            specified |= {
                _location_key(method if isinstance(method, str) else method.endpoint or "")
                for method in resource.methods.values()
            }

        for endpoint in sorted(specified & unspecified):
            self.diagnose(
                "Endpoint/BothSpecifiedAndUnspecified",
                "error",
                f"`{endpoint}` is in `unspecified_endpoints` and has a method in `resources`, so the method is still generated; remove it from one of them.",
                location=endpoint,
            )

        for route, item in self.spec.paths.items():
            for verb in _HTTP_METHODS:
                endpoint = f"{verb} {route}"

                if verb not in self.spec.resolve(item) or endpoint in specified:
                    continue

                if endpoint in unspecified:
                    self.diagnose(
                        "Endpoint/IsIgnored",
                        "note",
                        f"`{endpoint}` is in `unspecified_endpoints`, so the SDK has no method for it; if that is not intended, remove it from there and add a method for it to `resources`.",
                        location=endpoint,
                    )

                else:
                    self.diagnose(
                        "Endpoint/NotConfigured",
                        "note",
                        f"The OpenAPI operation {endpoint} has no method in the config, so the SDK has none; name one, or list it in `unspecified_endpoints`.",
                        location=endpoint,
                    )

        # The editions are those the config's specification documents, each the date its changes start from.
        editions = [("edition", self.config.edition, _EDITIONS)]
        editions += [
            (f"targets.{language}.edition", target.edition, _EDITIONS_OF.get(language, ()))
            for language, target in self.config.targets.items()
            if language in _EDITIONS_OF
        ]

        for where, edition, known in editions:
            if edition is not None and edition not in known:
                self.diagnose(
                    "Config/UnknownEdition",
                    "error",
                    f"`{where}` is the unknown edition {edition!r}; the known editions are {', '.join(known)}.",
                    location=where,
                )

        # Some settings have earlier names, which are treated as the later ones.
        renamed = [
            ("settings.disable_tests", "settings.disable_mock_tests", self.config.settings.disable_tests),
            ("openapi.transformations", "openapi.transforms", "transformations" in self.config.openapi),
            ("targets.node", "targets.typescript", "node" in self.config.targets),
            (
                "client_settings.omit_stainless_headers",
                "client_settings.omit_pristine_sdk_headers",
                self.config.client_settings.omit_stainless_headers,
            ),
        ]

        for old, new, used in renamed:
            if used:
                self.diagnose(
                    "Config/Deprecated",
                    "note",
                    f"`{old}` has been renamed `{new}`; Pristine SDK treats it as `{new}` where that is not set.",
                    location=old,
                )

        # A key Pristine SDK does not recognize changes nothing, which a misspelled setting would otherwise do without a word. A setting is named only where it is spelled nearly as the key is, as a key of another meaning, such as `gem_name`, is not a misspelling of `package_name`, and never by an earlier name.
        earlier = {old.rsplit(".", 1)[-1] for old, _, _ in renamed}

        for where, names in self.unknown_keys:
            near = difflib.get_close_matches(where.rsplit(".", 1)[-1], sorted(set(names) - earlier), n=1, cutoff=0.8)
            self.diagnose(
                "Config/UnknownKey",
                "warning",
                f"`{where}` is not a setting Pristine SDK recognizes, so it changes nothing{f'; `{near[0]}` is one' if near else ''}.",
                location=where,
            )

        # A number of retries is a whole number, at least zero. Below zero, the TypeScript client would retry without end and the Python client would send nothing.
        retries = [
            ("client_settings.default_retries", (self.config.client_settings.default_retries or _Retries()).max_retries)
        ]
        retries += [
            (".".join((*endpoint.path, endpoint.name)), endpoint.config.default_request_options["max_retries"])
            for endpoint in self.endpoints
            if "max_retries" in endpoint.config.default_request_options
        ]

        for where, count in retries:
            if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                raise ValueError(
                    f"`{where}` sets `max_retries` to {count!r}, where it needs a whole number of 0 or more."
                )

        # The examples name their client variable by `default_client_example_name`, which is a variable name in both languages.
        example = self.config.client_settings.default_client_example_name

        if (
            not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", example)
            or keyword.iskeyword(example)
            or example in _JAVASCRIPT_RESERVED
        ):
            raise ValueError(
                f"`client_settings.default_client_example_name` is {example!r}, which is not a variable name in Python and TypeScript."
            )

        # A method streams when asked by the parameter that `param_discriminator` names, so the method needs that parameter.
        for endpoint in self.endpoints:
            flag = _mapping(endpoint.config.streaming).get("param_discriminator")
            body = endpoint.body.node if endpoint.body is not None else None
            names = {param.name for param in endpoint.params}

            if body is not None:
                names |= {name for name, _ in self.properties(body)[0]}

            if flag and flag not in names:
                raise ValueError(
                    f"`{'.'.join((*endpoint.path, endpoint.name))}.streaming.param_discriminator` is {flag!r}, which is neither a parameter of {endpoint.verb} {endpoint.route} nor a property of its request body."
                )

        # The property a method's examples show is one its response has, or `false` for the whole response.
        for endpoint in self.endpoints:
            where = ".".join((*endpoint.path, endpoint.name, "docs", "response_property"))
            configured = endpoint.config.docs.get("response_property", False)
            response = self.response_node(endpoint)

            if configured is not False and not isinstance(configured, str):
                raise ValueError(f"`{where}` is {configured!r}, where it needs the name of a property or `false`.")

            if (
                isinstance(configured, str)
                and response is not None
                and _kind(self.spec, response) in ("object", "allof")
                and configured
                not in {name for name, child in self.properties(response)[0] if not child.schema.get("writeOnly")}
            ):
                self.diagnose(
                    "ReadmeExample/UnknownResponseProperty",
                    "note",
                    f"The response of {endpoint.verb} {endpoint.route} has no property {configured} that is not write-only, so its examples show the first property.",
                    location=where,
                )

        # The config's specification defines `response_headers` with a type but no meaning, so nothing is made of it.
        if self.config.client_settings.response_headers:
            self.diagnose(
                "Config/NoBehavior",
                "warning",
                "`client_settings.response_headers` has no defined behavior, so Pristine SDK ignores it.",
                location="client_settings.response_headers",
            )

        # The client's own methods are in the client's module, which every SDK needs. The shared models have no resource class and no methods. So neither has a resource to write by hand or describe, or a name its types are named after, and the shared models have nothing to deprecate, document, or send.
        for special in ("$client", "$shared"):
            resource = self.config.resources.get(special)

            if resource is None:
                continue

            settings = [
                ("custom", resource.custom),
                ("description", resource.description),
                ("standalone_api", resource.standalone_api),
                ("use_namespace_in_type_names", resource.use_namespace_in_type_names is not None),
            ]

            if special == "$shared":
                settings += [
                    ("deprecated", resource.deprecated),
                    ("document", not resource.document),
                    ("default_request_options", resource.default_request_options),
                ]

            for setting, configured in settings:
                if configured:
                    self.diagnose(
                        "Config/NoBehavior",
                        "warning",
                        f"`resources.{special}.{setting}` has nothing to act on there, so Pristine SDK ignores it.",
                        location=f"resources.{special}.{setting}",
                    )

        # The OpenAPI target outputs the OpenAPI document and its variants alone, with no README to title or show a screencast in, and the workflow that runs Pristine SDK decides where they are pushed.
        documents = self.config.targets.get("openapi")
        unused = []

        if documents is not None:
            unused = [
                ("readme_title", documents.readme_title),
                ("screencast", documents.screencast),
                ("production_repo", documents.production_repo),
            ]

        for setting, configured in unused:
            if configured:
                self.diagnose(
                    "Config/NoBehavior",
                    "warning",
                    f"`targets.openapi.{setting}` has nothing to act on in the OpenAPI target, so Pristine SDK ignores it.",
                    location=f"targets.openapi.{setting}",
                )

        # The earlier normalizer is documented by the bugs the later one fixed. Of those, only its preference for the description of the schema a reference reaches is a rule Pristine SDK can follow.
        if self.config.settings.normalizer == "v1":
            self.diagnose(
                "Config/NoBehavior",
                "warning",
                "`settings.normalizer: v1` asks for the earlier normalizer. Pristine SDK takes each description and example from the schema a `$ref` reaches before those beside the `$ref`, as that normalizer does, but does not reproduce its other faults, such as types duplicated by inlined models or dropped `allOf` parts.",
                location="settings.normalizer",
            )

    # endregion

    # endregion

    # region === Resources and methods ===
    def positional(self, endpoint: _Endpoint, path_params: list[_Param]) -> list[str]:
        """Return the names of the parameters of a method passed by position."""

        if self.config.settings.positional_params is False:
            return []

        if endpoint.config.positional_params is not None:
            return list(endpoint.config.positional_params)

        if not path_params:
            return []

        # The last path parameter is the one whose variable comes last in the path, as OpenAPI attaches no meaning to the order of an operation's parameters.
        return [max(path_params, key=lambda param: endpoint.route.rfind(f"{{{param.name}}}")).name]

    def extension_methods(self) -> None:
        """Add the methods and models the OpenAPI spec names with extensions to the config's resources, and report and skip an extension that is not a dotted path with valid settings, names a method the config has, or names a method another operation's extension named."""

        claimed: dict[str, str] = {}

        for route, item in self.spec.paths.items():
            item = self.spec.resolve(item)

            for verb in _HTTP_METHODS:
                operation = item.get(verb)
                extension = _ext(operation, "method") if isinstance(operation, dict) else None
                endpoint = f"{verb} {route}"
                entry = self.extension_entry(extension, kind="method", where=endpoint, extra={"endpoint": endpoint})

                if entry is None:
                    continue

                dotted, method = entry
                *parents, name = dotted.split(".")
                resource = self.ensure(parents)

                if dotted in claimed:
                    self.diagnose(
                        "Method/ExtensionDuplicate",
                        "warning",
                        f"The method extension of {endpoint} names `{dotted}`, which the extension of {claimed[dotted]} named, so it is skipped; each extension names its own method.",
                        location=endpoint,
                    )

                elif name in resource.methods:
                    self.diagnose(
                        "Method/ExtensionAlreadyConfigured",
                        "warning",
                        f"The method extension of {endpoint} names `{dotted}`, which the config already has, so it is ignored; remove the extension or the method.",
                        location=endpoint,
                    )

                else:
                    claimed[dotted] = endpoint
                    resource.methods[name] = msgspec.convert(method, type=_Method, strict=False)

        for name, schema in _mapping(_mapping(self.spec.document.get("components")).get("schemas")).items():
            extension = _ext(schema, "model") if isinstance(schema, dict) else None
            pointer = f"#/components/schemas/{name}"
            entry = self.extension_entry(extension, kind="model", where=pointer, extra={"openapi_uri": pointer})

            if entry is not None:
                dotted, model = entry
                *parents, model_name = dotted.split(".")
                self.ensure(parents).models.setdefault(model_name, msgspec.convert(model, type=_Model, strict=False))

    def extension_entry(
        self, value: object, *, kind: Literal["method", "model"], where: str, extra: dict[str, str]
    ) -> tuple[str, dict[str, object]] | None:
        """Return the dotted path and the settings, with `extra`, of a method or model extension, or `None` where there is none or it is reported as invalid."""

        if value is None:
            return None

        options: dict[str, object] | None = None
        dotted: object = None

        if isinstance(value, str):
            options, dotted = {}, value

        elif isinstance(value, dict):
            options = dict(_mapping(value))
            dotted = options.pop("path", None)

        code = "Method" if kind == "method" else "Model"

        # A path names a resource and the method or model under it, as `cards.list`.
        if not isinstance(dotted, str) or not re.fullmatch(r"[^.\s]+(\.[^.\s]+)+", dotted):
            self.diagnose(
                f"{code}/ExtensionInvalidSyntax",
                "warning",
                f"The {kind} extension at {where} is {value!r:.80}, not a dotted path such as `cards.{'list' if kind == 'method' else 'card'}` or a mapping with one as its `path`, so it is ignored.",
                location=where,
            )

            return None

        try:
            msgspec.convert({**(options or {}), **extra}, type=_Method if kind == "method" else _Model, strict=False)

        except msgspec.ValidationError as error:
            self.diagnose(
                f"{code}/ExtensionInvalid",
                "error",
                f"The {kind} extension at {where} has invalid settings, so it is ignored: {error}.",
                location=where,
            )

            return None

        # A hyphen in a name is an underscore, as in the config.
        return dotted.replace("-", "_"), {**(options or {}), **extra}

    def ensure(self, parents: list[str]) -> _Resource:
        """Return the resource at a path of one or more names, creating any that the config lacks."""

        resource = self.config.resources.setdefault(parents[0], _Resource())

        for part in parents[1:]:
            resource = resource.subresources.setdefault(part, _Resource())

        return resource

    def client_member(self, name: str) -> bool:
        """Return whether a client method or top-level resource of a name would replace a member or an option of the client in either language."""

        options = self.config.client_settings.opts
        python_members = _PYTHON_CLIENT_MEMBERS | {self.names.snake(option) for option in options}
        typescript_members = _TYPESCRIPT_CLIENT_MEMBERS | {self.names.camel(option) for option in options}

        return self.names.snake(name) in python_members or self.names.camel(name) in typescript_members

    # endregion

    # region === Collecting the resources ===
    def walk(self, resources: dict[str, _Resource], path: tuple[str, ...]) -> None:
        """Record the models and methods of the resources and everything beneath them."""

        # Resources whose names differ only in casing would share a file and an attribute.
        spellings = Counter(self.names.snake(name) for name in resources if name.strip() and not name.startswith("$"))
        clashing = [name for name in resources if spellings.get(self.names.snake(name), 0) > 1]

        if clashing:
            raise _SpecError(
                "Resource/HasConflict",
                f"The resources {', '.join(clashing)} under {'.'.join(path) or 'the top level'} have the same name in the SDKs; merge or rename them.",
            )

        for configured_name, resource in resources.items():
            if not self.wanted(skip=resource.skip, only=resource.only, where=".".join((*path, configured_name))):
                continue

            name = configured_name.strip() or "resource"

            if name != configured_name:
                self.diagnose(
                    "Resource/HasEmptyName",
                    "error",
                    f"A resource under {'.'.join(path) or 'the top level'} has an empty name, so it is named `resource`.",
                    location=".".join(path),
                )

            resource_path = () if name == "$client" and not path else (*path, name)

            # A resource is an attribute, a module, and a folder in the SDKs, so its name is one Python and TypeScript can use for all three.
            if name not in ("$client", "$shared") and not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", name):
                raise _SpecError(
                    "Resource/NameNotValid",
                    f"The resource {'.'.join(resource_path)} has an invalid name, as it is not a name of letters, digits, and underscores that starts with a letter; rename it.",
                )

            # A top-level resource is an attribute of the client's class, and one beneath it an attribute of its parent's.
            if self.language == "python" and name in (_PYTHON_RESERVED if path else _PYTHON_CLIENT_RESERVED):
                raise _SpecError(
                    "Resource/NameNotValid",
                    f"The resource {'.'.join(resource_path)} has the name of a Python keyword or of a decorator or default value the Python SDK's classes use, which Python cannot use as the resource's name; rename it.",
                )

            # A resource with resources beneath it is kept in a folder with a file of its own name, which the file of a resource beneath it of the same name would replace.
            if path and name == path[-1]:
                raise _SpecError(
                    "Resource/HasConflict",
                    f"The resource {'.'.join(resource_path)} has the name of the resource it is under, which the SDKs keep in a file of that name; rename one of them.",
                )

            # The TypeScript SDK keeps the exports of each folder of resources in `index.ts`, and the shared models and the client's own methods in `shared.ts` and `top-level.ts` beside the top-level resources.
            if name == "index" or (name in ("shared", "top-level") and not path):
                raise _SpecError(
                    "Resource/HasConflict",
                    f"The resource {'.'.join(resource_path)} has the name of a file the TypeScript SDK keeps for itself, `{name}.ts`; rename it.",
                )

            # A top-level resource is an attribute of the client, which would replace a member of the client of the same name.
            if not path and name != "$client" and self.client_member(name):
                raise _SpecError(
                    "Resource/HasConflict",
                    f"The resource {name} has the name of a member or option of the client, which it would replace; rename it.",
                )

            # The names of resources and methods are taken in snake case, and those of models are kept as the config has them.
            for configured in resource.models:
                if not configured.startswith("$") and configured != self.names.snake(configured):
                    self.diagnose(
                        "Name/NotSnakeCase",
                        "note",
                        f"The model name {configured} is not in snake case; consider {self.names.snake(configured)}.",
                        location=".".join((*resource_path, configured)),
                    )

            self.resources[resource_path] = resource

            for model_name, model in resource.models.items():
                entry = _Model(openapi_uri=model) if isinstance(model, str) else model

                if not self.wanted(skip=entry.skip, only=entry.only, where=".".join((*resource_path, model_name))):
                    continue

                # A model is a class or type and a module in the SDKs, so its name is one Python and TypeScript can use for both, as a resource's is.
                if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", model_name):
                    raise _SpecError(
                        "Model/NameNotValid",
                        f"The model {'.'.join((*resource_path, model_name))} has an invalid name, as it is not a name of letters, digits, and underscores that starts with a letter; rename it.",
                    )

                # An alias names its model by its path in the config, which is resolved once every model is known.
                if entry.type == "alias":
                    self.model_aliases.append(
                        _Alias(
                            path=resource_path,
                            name=model_name,
                            to=str(entry.to),
                            deprecated=self.language_text(entry.deprecated),
                        )
                    )

                    continue

                dotted = ".".join((*resource_path, model_name))
                pointer = self.model_reference(entry.openapi_uri or "", where=dotted)

                if pointer is None or not self.model_wanted(pointer):
                    continue

                if pointer in self.models:
                    other = self.models[pointer]
                    self.diagnose(
                        "Model/DuplicateDefinition",
                        "warning",
                        f"The model {dotted} is the schema {pointer}, which is already the model {'.'.join((*other.path, other.name))}, so it is ignored; one schema can be one model.",
                        location=dotted,
                    )

                    continue

                constant = _enum_values(self.spec.node({"$ref": pointer}, pointer).schema)

                if constant is not None and len(constant) == 1:
                    self.diagnose(
                        "Model/IsConstant",
                        "note",
                        f"The model {dotted} has the one value {constant[0]!r}, which, as a model, the SDKs do not fill in by default; leave it out of the models if it will keep one value.",
                        location=dotted,
                    )

                self.models[pointer] = _ModelEntry(path=resource_path, name=model_name, pointer=pointer, config=entry)

            for method_name, method in resource.methods.items():
                entry = _Method(endpoint=method) if isinstance(method, str) else method

                if not self.wanted(skip=entry.skip, only=entry.only, where=".".join((*resource_path, method_name))):
                    continue

                # A method is an attribute of its resource, beside the resources under it and the raw and streaming response views.
                reserved = _PYTHON_RESERVED if resource_path else _PYTHON_CLIENT_RESERVED
                clash = None

                if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", method_name):
                    clash = "it is not a name of letters, digits, and underscores that starts with a letter"

                elif self.language == "python" and self.names.snake(method_name) in reserved:
                    clash = "it is a Python keyword or a decorator or default value the Python SDK's classes use, which Python cannot use as the name of a method"

                elif method_name in resource.subresources:
                    clash = "a resource under the same resource has that name"

                elif self.names.snake(method_name) in ("with_raw_response", "with_streaming_response"):
                    clash = "the SDKs keep that name for a view of the resource's responses"

                elif not resource_path and self.client_member(method_name):
                    clash = "the client has a member or option of that name, which the method would replace"

                elif not resource_path and method_name in self.config.resources:
                    clash = "a top-level resource has that name"

                if clash is not None:
                    self.diagnose(
                        "Method/NameNotValid",
                        "error",
                        f"The method {'.'.join((*resource_path, method_name))} has an invalid name, as {clash}, so it is left out; rename it.",
                        location=".".join((*resource_path, method_name)),
                    )

                    continue

                if entry.type == "alias":
                    self.method_aliases.append(
                        _Alias(
                            path=resource_path,
                            name=method_name,
                            to=_snake_name(str(entry.to)),
                            deprecated=self.language_text(entry.deprecated),
                        )
                    )

                elif entry.type in ("webhook_unwrap", "websocket") and not resource_path:
                    raise ValueError(
                        f"The {entry.type} method {method_name} must belong to a resource, not to $client."
                    )

                elif entry.type == "webhook_unwrap":
                    webhook = self.webhook(resource_path, method_name, entry)

                    if webhook is not None:
                        self.webhooks.append(webhook)

                elif entry.type == "websocket":
                    self.sockets.append(self.socket(resource_path, method_name, entry))

                elif entry.type == "stub":
                    self.diagnose(
                        "Unsupported/StubMethod",
                        "note",
                        f"The stub method {'.'.join((*resource_path, method_name))} is left out, as the SDKs have no stub methods.",
                        location=".".join((*resource_path, method_name)),
                    )

                elif entry.endpoint is None:
                    self.diagnose(
                        "Endpoint/NotHttp",
                        "error",
                        f"The method {'.'.join((*resource_path, method_name))} has no `endpoint`, so it is left out.",
                        location=".".join((*resource_path, method_name)),
                    )

                elif self.has_operation(entry.endpoint):
                    self.endpoints.append(self.endpoint(resource_path, method_name, entry))

            self.walk(resource.subresources, resource_path)

    def has_operation(self, endpoint: str) -> bool:
        """Return whether a method's endpoint is an operation of the OpenAPI document, and report why where it is not, as the method is then left out."""

        verb, space, route = endpoint.partition(" ")

        # An endpoint is an HTTP method the SDKs send, one space, and a path without wildcards.
        if not space or verb.lower() not in _SENT_METHODS or " " in route or "*" in route:
            self.diagnose(
                "Endpoint/NotHttp",
                "error",
                f"The endpoint `{endpoint}` is not one of the HTTP methods {', '.join(_SENT_METHODS)}, one space, and a path, such as `get /books`, so its method is left out.",
                location=endpoint,
            )

            return False

        if not route.startswith("/"):
            self.diagnose(
                "Method/PathNotValid",
                "warning",
                f"The path `{route}` of the endpoint `{endpoint}` does not start with `/`, so its method is left out.",
                location=endpoint,
            )

            return False

        if verb.lower() not in self.spec.resolve(self.spec.paths.get(route)):
            self.diagnose(
                "Endpoint/NotFound",
                "error",
                f"The OpenAPI spec has no operation `{endpoint}`, so its method is left out; correct the endpoint in the config, or add the operation to the spec.",
                location=endpoint,
            )

            return False

        return True

    def language_text(self, text: str | dict[str, str] | None) -> str | None:
        """Return a message of the config in this language: the message itself, or its entry for the language, else its `default`. An entry for the language, even an empty one, takes the place of the `default`."""

        if isinstance(text, dict):
            keys = (self.language, "node", "default") if self.language == "typescript" else (self.language, "default")

            return next((text[key] for key in keys if key in text), None)

        return text

    def deduplicate(self, resources: dict[str, _Resource]) -> None:
        """Treat every schema a model's `deduplicate` lists as the model, in this level of resources and every one beneath it."""

        for resource in resources.values():
            for model in resource.models.values():
                if isinstance(model, _Model) and model.deduplicate and model.type != "alias":
                    target = self.model_pointer(model.openapi_uri or "")

                    for uri in model.deduplicate:
                        self.spec.redirects[self.model_pointer(uri, follow=False)] = target

            self.deduplicate(resource.subresources)

        # A schema treated as another may have another kind and other variants than were found before.
        spec = self.spec

        for kept in (
            spec.kinds,
            spec.variant_lists,
            spec.discriminants,
            spec.branch_lists,
            spec.allowed,
            spec.merged,
            spec.objectless,
        ):
            kept.clear()

    # endregion

    # region === Models, webhooks, and websockets ===
    def model_at(self, dotted: str) -> str:
        """Return the JSON pointer of the model at a path of the config, such as `cards.card`, `$shared.address`, or `$client.status`."""

        if dotted not in self.model_paths:
            raise _SpecError("Model/NotFound", f"The config has no model {dotted}.")

        return self.model_paths[dotted]

    def link_models(self) -> None:
        """Index the models by their path in the config, then resolve the models that aliases and `param_model` name by it. A model of the client itself has the path `$client.<name>`, or its name alone."""

        self.model_paths = {".".join((*entry.path, entry.name)): entry.pointer for entry in self.models.values()}
        self.model_paths |= {f"$client.{entry.name}": entry.pointer for entry in self.models.values() if not entry.path}
        aliases = self.model_aliases
        self.model_aliases = []

        # A path in the config that names no model is reported, and the alias or parameter model is left out.
        for alias in aliases:
            if self.has_model(alias.to, where=".".join((*alias.path, alias.name))):
                self.model_aliases.append(msgspec.structs.replace(alias, to=self.model_paths[alias.to]))

        for entry in self.models.values():
            if entry.config.param_model and self.has_model(
                entry.config.param_model, where=".".join((*entry.path, entry.name))
            ):
                self.param_models[entry.pointer] = self.model_paths[entry.config.param_model]

    def has_model(self, dotted: str, *, where: str) -> bool:
        """Return whether the config has a model at a path, reporting at `where` that it has none."""

        if dotted not in self.model_paths:
            self.diagnose(
                "Model/NotFound",
                "error",
                f"{where} names the model {dotted}, which the config does not have, so it is ignored; add the model or correct the path.",
                location=where,
            )

        return dotted in self.model_paths

    def webhook(self, path: tuple[str, ...], name: str, method: _Method) -> _Webhook | None:
        """Collect the webhook events of a `webhook_unwrap` method from the OpenAPI document's `webhooks`, or report and return `None` where the document has none. An event whose webhook the document lacks, or whose payload is not JSON, is reported and left out."""

        # OpenAPI 3.1 has `webhooks`, and an OpenAPI 3.0 document can have them as `x-webhooks`.
        key = "webhooks" if self.spec.document.get("webhooks") else "x-webhooks"
        webhooks = _mapping(self.spec.document.get(key))
        wanted = method.event_types or {event: event for event in webhooks}
        events: list[tuple[str, _Node]] = []
        where = ".".join((*path, name))

        if not webhooks:
            self.diagnose(
                "Webhook/OASWebhooksMissing",
                "error",
                f"The webhook method {where} is left out, as the OpenAPI spec has no `webhooks`.",
                location=where,
            )

            return None

        for event, reference in wanted.items():
            # An event names its webhook, optionally after the HTTP method, such as `post card.created`.
            parts = str(reference).split(" ", 1)
            verb, webhook = None, reference

            if len(parts) == 2 and parts[0].lower() in _HTTP_METHODS:
                verb, webhook = parts[0].lower(), parts[1]

            item, item_pointer = (
                self.spec.located(webhooks[webhook], _pointer_join(f"#/{key}", webhook))
                if webhook in webhooks
                else ({}, "")
            )
            verb = verb or next((candidate for candidate in _HTTP_METHODS if candidate in item), None)

            if verb is None or verb not in item:
                self.diagnose(
                    "Webhook/OperationNotFound",
                    "error",
                    f"The event {event} of the webhook method {where} is left out, as the OpenAPI spec's webhooks have no operation {reference}.",
                    location=where,
                )

                continue

            body = self.body(_mapping(item[verb]), _pointer_join(item_pointer, verb))

            if body is None or not _is_json(body.content_type):
                self.diagnose(
                    "Webhook/UnsupportedContentType",
                    "error",
                    f"The event {event} of the webhook method {where} is left out, as its webhook {webhook} has no JSON request body.",
                    location=where,
                )

                continue

            events.append((event, body.node))

        discriminator = method.discriminator

        if isinstance(discriminator, dict) and "propertyName" not in discriminator:
            raise ValueError(f"The discriminator of the webhook method {name} has no `propertyName`.")

        option = method.webhook_key_opt
        encoding = option.get("encoding", "base64") if isinstance(option, dict) else "base64"

        if encoding not in ("base64", "utf-8"):
            raise ValueError(
                f"The webhook method {name} has the key encoding {encoding}, which is not base64 or utf-8."
            )

        return _Webhook(
            path=path,
            name=name,
            config=method,
            events=events,
            discriminator=str(discriminator["propertyName"])
            if isinstance(discriminator, dict)
            else _text(discriminator),
            key_option=str(option["name"]) if isinstance(option, dict) else _text(option),
            key_encoding=encoding,
        )

    def socket_names(self, socket: _Socket) -> tuple[str, str]:
        """Return the snake-case names a websocket's event types and its connection class start with: the singular of its resource and the resource, each followed by the method's name where the resource has more than one websocket."""

        stem = self.names.singular(socket.path[-1])
        connection = socket.path[-1]

        if len(self.sockets_at.get(socket.path, [])) > 1:
            suffix = "_" + self.names.snake(socket.name)

            return stem + suffix, connection + suffix

        return stem, connection

    def socket(self, path: tuple[str, ...], name: str, method: _Method) -> _Socket:
        """Collect the event schemas of a websocket method."""

        client_event = self.schema_at(method.client_event_schema_uri)
        server_event = self.schema_at(method.server_event_schema_uri)

        if method.path is None or client_event is None or server_event is None:
            raise ValueError(
                f"The websocket method {name} needs a path and the schemas of its client and server events."
            )

        return _Socket(
            path=path,
            name=name,
            config=method,
            route=method.path,
            client_event=client_event,
            server_event=server_event,
            query=self.schema_at(method.query_params_schema_uri),
        )

    # endregion

    # region === Models and used schemas ===
    def schema_at(self, uri: str | None) -> _Node | None:
        """Return the schema an `openapi_uri` names, or `None` for no URI."""

        if uri is None:
            return None

        pointer = self.model_pointer(uri)

        return self.spec.node(_pointer_get(self.spec.document, pointer), pointer)

    def reachable(self, starts: list[_Node]) -> dict[str, _Node]:
        """Return every schema reachable from the provided schemas, by its JSON pointer, and count in `uses` how many times each is reached, from a provided schema or from another schema."""

        seen: dict[str, _Node] = {}
        stack = list(starts)

        while stack:
            node = stack.pop()
            self.uses[node.pointer] += 1

            if node.pointer in seen:
                continue

            seen[node.pointer] = node
            schema = node.schema

            for key in ("properties", "patternProperties"):
                for name, child in _mapping(schema.get(key)).items():
                    stack.append(self.spec.node(child, _pointer_join(node.pointer, key, name)))

            for key in ("items", "additionalProperties", "not"):
                if isinstance(schema.get(key), dict):
                    stack.append(self.spec.node(schema[key], _pointer_join(node.pointer, key)))

            for key in ("oneOf", "anyOf", "allOf", "prefixItems"):
                for index, child in enumerate(_array(schema.get(key))):
                    stack.append(self.spec.node(child, _pointer_join(node.pointer, key, index)))

        return seen

    def drop_unused_models(self) -> None:
        """Leave out every model that no method, webhook, websocket, or alias uses, unless its config forces it or the language is TypeScript."""

        sent: list[_Node] = []
        received: list[_Node] = []

        for endpoint in self.endpoints:
            sent += [param.node for param in endpoint.params]
            streaming = self.streaming(endpoint)

            if endpoint.body:
                sent.append(endpoint.body.node)

            if endpoint.reply.node is not None:
                received.append(endpoint.reply.node)

            if streaming is not None and streaming.event is not None:
                received.append(streaming.event)

        for webhook in self.webhooks:
            received += [node for _, node in webhook.events]

        for socket in self.sockets:
            received += [socket.client_event, socket.server_event]

            if socket.query:
                sent.append(socket.query)

        # TypeScript outputs every model its config declares, which hand-written code beside the SDK may import, and the other languages only those a method uses or the config forces.
        document = self.spec.document
        kept = [
            self.spec.node(_pointer_get(document, pointer), pointer)
            for pointer, entry in self.models.items()
            if entry.config.force_generation or self.language == "typescript"
        ]

        forced = {pointer for pointer, entry in self.models.items() if entry.config.force_params_generation}
        forced |= {alias.to for alias in self.model_aliases} | set(self.param_models.values())
        starts = (
            sent + received + kept + [self.spec.node(_pointer_get(document, pointer), pointer) for pointer in forced]
        )
        used = self.reachable(starts)
        self.uses.clear()

        # A model that only requests reach is sent as its parameters version alone, except a shared model, which the types package exports as a model too, so the walk for it is counted apart from the uses of each schema.
        shared = [
            used[pointer] for pointer, entry in self.models.items() if entry.path == ("$shared",) and pointer in used
        ]
        self.received = frozenset(self.reachable(received + kept + shared))
        self.uses.clear()

        self.used = self.reachable(starts)
        self.models = {pointer: entry for pointer, entry in self.models.items() if pointer in self.used}

    def model_reference(self, uri: str, *, where: str) -> str | None:
        """Return the JSON pointer of the schema of a model, as `model_pointer` does, or report and return `None` where the `openapi_uri` reaches nothing or no schema, and report one that is only a `$ref` to another schema."""

        try:
            pointer = self.model_pointer(uri, follow=False)
            referenced = _pointer_get(self.spec.document, pointer)

        except ValueError as error:
            self.diagnose(
                "Reference/NotFound",
                "error",
                f"The `openapi_uri` of the model {where}, {uri}, reaches nothing, so the model is left out: {error}",
                location=where,
            )

            return None

        if not isinstance(referenced, (dict, bool)):
            self.diagnose(
                "Reference/NotASchema",
                "error",
                f"The `openapi_uri` of the model {where}, {uri}, reaches {referenced!r:.80}, which is not a schema, so the model is left out.",
                location=where,
            )

            return None

        if isinstance(referenced, dict) and set(referenced) == {"$ref"}:
            self.diagnose(
                "Model/IsIndirect",
                "note",
                f"The model {where} is the schema {pointer}, which is only `$ref: {referenced['$ref']}`; name that schema directly unless this is for its name.",
                location=where,
            )

        return self.model_pointer(uri)

    def model_pointer(self, uri: str, *, follow: bool = True) -> str:
        """Return the JSON pointer of a schema from an `openapi_uri`: a JSON pointer, a name in `#/components/schemas`, a JSONPath query, or a JMESPath query. Unless `follow` is false, a schema that is itself a reference is identified by the schema the reference reaches."""

        schemas = _mapping(_mapping(self.spec.document.get("components")).get("schemas"))

        if not uri.strip():
            raise ValueError("A model names no schema; set its `openapi_uri`.")

        if uri.startswith("#/"):
            pointer = uri

        elif uri in schemas:
            pointer = f"#/components/schemas/{uri}"

        else:
            matches = (
                jsonpath._pointers(self.spec.document, uri)
                if uri.startswith("$")
                else jsonpath._jmes_query(self.spec.document, uri)
            )

            if len(matches) != 1:
                raise ValueError(f"The model query {uri} matches {len(matches)} schemas, not one.")

            pointer = matches[0]

        if not follow:
            return pointer

        return self.spec.node(_pointer_get(self.spec.document, pointer), pointer).pointer

    # endregion

    # region === Operations ===
    def endpoint(self, path: tuple[str, ...], name: str, method: _Method) -> _Endpoint:
        """Return the endpoint of a method of the config, with its operation."""

        verb, route = str(method.endpoint).split(" ", 1)
        verb = verb.lower()
        operation = self.spec.operation(verb, route)
        item, item_pointer = self.spec.located(self.spec.paths.get(route), _pointer_join("#/paths", route))
        base = _pointer_join(item_pointer, verb)
        where = f"{verb} {route}"

        params = self.params(operation, item=item, item_pointer=item_pointer, base=base, route=route)
        body = self.body(operation, base)
        variables = Counter(re.findall(r"\{([^{}]+)\}", route))
        segments = Counter(segment for segment in route.split("/") if segment and not segment.startswith("{"))
        path_names = {param.name for param in params if param.where == "path"}

        # A variable of the path without a parameter is treated as a required string, so that the method can fill it.
        for variable in variables:
            if variable not in path_names:
                self.diagnose(
                    "Operation/PathTemplateVariableMissingParameter",
                    "warning",
                    f"The operation {where} has no path parameter for the variable `{{{variable}}}`, so it is treated as a required string; define a parameter named `{variable}`.",
                    location=where,
                )
                params.append(
                    _Param(
                        name=variable,
                        where="path",
                        required=True,
                        node=self.spec.node({"type": "string"}, base),
                        description=None,
                        deprecated=False,
                        explode=None,
                        style=None,
                        example=None,
                    )
                )

        for variable in sorted(variable for variable, count in variables.items() if count > 1):
            self.diagnose(
                "Path/RepeatedTemplateVariable",
                "note",
                f"The path {route} has the variable `{{{variable}}}` more than once, which is likely not intended.",
                location=where,
            )

        for segment in sorted(segment for segment, count in segments.items() if count > 1):
            self.diagnose(
                "Method/PathHasRepeatedComponent",
                "note",
                f"The path {route} has the part `{segment}` more than once, which may not be intended.",
                location=where,
            )

        if verb in ("get", "head") and body is not None:
            self.diagnose(
                "Method/RequestBodyNotSupported",
                "warning",
                f"The {verb.upper()} operation {where} has a request body, which some JavaScript runtimes cannot send; remove the body from the spec, or change the method.",
                location=where,
            )

        body_object = self.body_object(body)

        if body is not None and method.body_param_name is None and body_object is None:
            self.diagnose(
                "Method/BodyRootParamUnnamed",
                "note",
                f"The request body of {where} is not an object, so its argument is named `body`; set another name with the method's `body_param_name` if `body` does not suit it.",
                location=where,
            )

        known = {param.name for param in params}

        if body_object is not None:
            known |= {name for name, _ in self.properties(body_object)[0]}

        for unknown in [name for name in method.positional_params or [] if name not in known]:
            self.diagnose(
                "Parameter/NotFound",
                "warning",
                f"The method {where} lists `{unknown}` in `positional_params`, which is none of its parameters, so it is ignored.",
                location=where,
            )

        # An operation's own server, or its path item's, takes the place of the client's base URL, with each variable at its default. A protocol-relative one is taken as HTTPS, as an environment's is, and a path is resolved against the client's base URL.
        servers = [_mapping(server) for server in _array(operation.get("servers") or item.get("servers"))]
        server = ""

        if servers:
            variables = _mappings(servers[0].get("variables"))
            server = re.sub(
                r"\{([^{}]+)\}",
                lambda match: str(variables.get(match[1], {}).get("default", match[0])),
                str(servers[0].get("url") or ""),
            ).rstrip("/")
            server = f"https:{server}" if server.startswith("//") else server

        if server and len(self.config.environments) > 1:
            self.diagnose(
                "Method/DefinesBaseURLWithMultipleEnvironments",
                "note",
                f"The operation {where} has its own server, {server}, so its requests go there whatever the client's environment.",
                location=where,
            )

        # The query parameters, and the header parameters, are sorted as properties are, each keeping the place of one of its kind.
        if self.config.settings.sort_schema_properties:
            for place in ("query", "header"):
                ordered = iter(
                    sorted(
                        (param for param in params if param.where == place),
                        key=lambda param: (
                            param.name != "id",
                            not param.required,
                            param.name != "token",
                            _collation_key(param.name),
                        ),
                    )
                )
                params = [next(ordered) if param.where == place else param for param in params]

        reply = self.reply(operation, base)

        # A response to HEAD never has content, whatever the operation's responses say, so the method returns nothing, and its raw response has the headers.
        if verb == "head":
            reply = _Reply(status=reply.status, content_type=None, node=None, description=reply.description)

        return _Endpoint(
            path=path,
            name=name,
            config=method,
            verb=verb,
            route=route,
            operation=operation,
            params=params,
            body=body,
            reply=reply,
            server=server,
        )

    # endregion

    # region === Parameters ===
    def params(
        self, operation: dict[str, object], *, item: dict[str, object], item_pointer: str, base: str, route: str
    ) -> list[_Param]:
        """Return the parameters of an operation: those of its path item, then its own, which replace any of the same name and place.

        A parameter without a name or with an unknown place is reported and skipped, and one its list repeats is reported and the first kept. A header named as the config's idempotency header is skipped, as the client sends it.

        A query parameter named with a trailing `[]` that the query settings serialize, as they serialize an exploded `form` array where their format is `brackets`, is named without it and has no style of its own, and replaces one of that name. A path parameter is always required and, like a header, never null, and one the path does not name is skipped."""

        params: dict[tuple[str, str], _Param] = {}
        variables = set(re.findall(r"\{([^{}]+)\}", route))
        bracketed: set[str] = set()
        idempotency = str((self.config.client_settings.idempotency or {}).get("header", "")).lower()

        for parameters, pointer in ((item.get("parameters"), item_pointer), (operation.get("parameters"), base)):
            seen: set[tuple[str, str]] = set()

            for index, raw in enumerate(_array(parameters)):
                param, place = self.spec.located(raw, _pointer_join(pointer, "parameters", index))
                name, where = param.get("name"), param.get("in")

                if not isinstance(name, str) or not name:
                    self.diagnose(
                        "Parameter/MissingName",
                        "warning",
                        "A parameter has no `name`, so it is ignored.",
                        location=place,
                    )

                    continue

                if where not in ("path", "query", "header", "cookie"):
                    self.diagnose(
                        "Parameter/InvalidLocation",
                        "warning",
                        f"The parameter {name} is in {where!r}, not `path`, `query`, `header`, or `cookie`, so it is ignored.",
                        location=place,
                    )

                    continue

                if (name, where) in seen:
                    self.diagnose(
                        "Parameter/Duplicate",
                        "warning",
                        f"The {where} parameter {name} is listed more than once, so only the first is used.",
                        location=place,
                    )

                    continue

                seen.add((name, where))

                # OpenAPI ignores a header parameter named `Accept`, `Content-Type`, or `Authorization`, as the media types and security schemes set those headers.
                if where == "header" and name.lower() in ("accept", "content-type", "authorization"):
                    self.diagnose(
                        "Parameter/HeaderIgnored",
                        "note",
                        f"The header parameter {name} is ignored, as OpenAPI ignores a header parameter named `Accept`, `Content-Type`, or `Authorization`.",
                        location=place,
                    )

                    if param.get("required") is True:
                        self.ignored_headers.setdefault(id(operation), []).append(name)

                    continue

                # The client sends a key in the idempotency header with every request that is not a `GET`, `HEAD`, or `OPTIONS`, which HTTP makes idempotent, and the idempotency request option sets it.
                if where == "header" and idempotency and name.lower() == idempotency:
                    self.diagnose(
                        "Parameter/HeaderIgnored",
                        "note",
                        f"The header parameter {name} is ignored, as the client sends it as the idempotency key.",
                        location=place,
                    )

                    continue

                # A parameter's named examples show requests to make, not a value of the parameter for every call, so only its `example` is its example.
                media = None
                example = param.get("example")

                if "schema" in param:
                    node = self.spec.node(param["schema"], _pointer_join(place, "schema"))

                elif param.get("content"):
                    media, first = next(iter(_mapping(param.get("content")).items()))
                    node = self.spec.node(
                        _mapping(first).get("schema", {}), _pointer_join(place, "content", media, "schema")
                    )

                    if example is None:
                        example = self.listed_example(_mapping(first))

                else:
                    self.diagnose(
                        "Parameter/MissingSchema",
                        "warning",
                        f"The {where} parameter {name} has no schema, so it is treated as a string.",
                        location=place,
                    )
                    node = self.spec.node({"type": "string"}, place)

                if where == "path" and not self.path_param_valid(
                    param, node, name=name, place=place, variables=variables
                ):
                    continue

                if where == "header" and _is_nullable(self.spec, node):
                    self.diagnose(
                        "Parameter/HeaderIsNullable",
                        "note",
                        f"The header parameter {name} may be null, which OpenAPI 3.1 sends as an empty header, so it is not treated as one that may be; make it optional instead.",
                        location=place,
                    )

                # The query settings serialize a query array that names no style of its own. They also serialize an exploded `form` array named with `[]` where their format is `brackets`, which sends it as that style does, percent-encoding what `allowReserved` would allow left as it is.
                own = any(key in param for key in ("style", "explode", "allowReserved", "content"))
                settings_serialize = not own or (
                    name.endswith("[]")
                    and self.config.query_settings.array_format == "brackets"
                    and "content" not in param
                    and param.get("style", "form") == "form"
                    and param.get("explode", True) is True
                )

                # A trailing `[]` marks a query array sent in the brackets format of the query settings, which adds it again. Without query settings, or where the parameter's own style serializes it, it keeps its name.
                if where == "query" and name.endswith("[]") and self.query_formats_set and settings_serialize:
                    name = name.removesuffix("[]")

                    if (name, where) in params and name not in bracketed:
                        self.diagnose(
                            "Parameter/ShadowedName",
                            "warning",
                            f"The query parameter {name} is ignored, as the parameter {name}[] takes its name; change its type to the array's, or remove it.",
                            location=place,
                        )

                    bracketed.add(name)
                    self.diagnose(
                        "Parameter/NameHasBrackets",
                        "note",
                        f"The query parameter {name}[] is named {name} in the SDKs.",
                        location=place,
                    )

                    if self.config.query_settings.array_format != "brackets":
                        self.diagnose(
                            "Parameter/BracketsFormatNotSet",
                            "warning",
                            f"The query parameter {name}[] ends with `[]`, but `query_settings.array_format` is not `brackets`, so it is sent as {name}; set the format to `brackets`.",
                            location=place,
                        )

                elif where == "query" and name in bracketed:
                    self.diagnose(
                        "Parameter/ShadowedName",
                        "warning",
                        f"The query parameter {name} is ignored, as the parameter {name}[] takes its name; change its type to the array's, or remove it.",
                        location=place,
                    )

                    continue

                # Only an array that the query settings serialize takes their format.
                if (
                    where == "query"
                    and self.query_formats_set
                    and _kind(self.spec, node) == "array"
                    and settings_serialize
                ):
                    self.query_arrays[name in bracketed].append(place)

                # A parameter the query settings serialize in the place of its own style has none.
                style_replaced = where == "query" and self.query_formats_set and own and settings_serialize
                explode = None if style_replaced else param.get("explode")
                renamed = _ext(param, "param", _ext(node.schema, "param"))
                params[(name, where)] = _Param(
                    name=name,
                    where=where,
                    required=bool(param.get("required")) or where == "path" or _ext(param, "soft-required") is True,
                    node=node,
                    description=_text(param.get("description")),
                    deprecated=bool(param.get("deprecated")),
                    explode=explode if isinstance(explode, bool) else None,
                    style=None if style_replaced else _text(param.get("style")),
                    example=example,
                    media=str(media) if media is not None else None,
                    reserved=where == "query" and param.get("allowReserved") is True and not style_replaced,
                    renamed=renamed if isinstance(renamed, str) and renamed else None,
                )

        return self.grouped(list(params.values()), base=base)

    def grouped(self, params: list[_Param], *, base: str) -> list[_Param]:
        """Return the parameters of an operation with the query parameters whose names have a dot, such as `inserted_at.gt`, made into the properties of one object parameter in the place of the first of them. The parameter is named by what comes before the first dot, and the query settings' nested format serializes it.

        Parameters of a prefix stay as they are where another query parameter has the prefix as its name, or where the name of one is the prefix of another's before a dot. They also stay where one of them has a style, an `explode`, `allowReserved`, or a `content` of its own."""

        groups: dict[str, list[_Param]] = {}
        names = {param.name for param in params if param.where == "query"}

        for param in params:
            prefix, dot, key = param.name.partition(".")

            if param.where == "query" and prefix and dot and key:
                groups.setdefault(prefix, []).append(param)

        by_name: dict[str, _Param] = {}

        for prefix, members in groups.items():
            keys = {member.name.partition(".")[2] for member in members}
            prefixes = {key.rsplit(".", count)[0] for key in keys for count in range(1, key.count(".") + 1)}

            if (
                prefix in names
                or keys & prefixes
                or any("" in key.split(".") for key in keys)
                or any(
                    member.style or member.explode is not None or member.reserved or member.media for member in members
                )
            ):
                continue

            pointer = _pointer_join(base, "x-dotted", prefix)
            examples = [member for member in members if member.example is not None]
            example: dict[str, object] | None = {} if examples else None

            for member in examples:
                *outer, last = member.name.partition(".")[2].split(".")
                place = cast(dict[str, object], example)

                for part in outer:
                    place = cast(dict[str, object], place.setdefault(part, {}))

                place[last] = member.example

            by_name[members[0].name] = _Param(
                name=prefix,
                where="query",
                required=any(member.required for member in members),
                node=self.spec.node(self.dotted_schema(members), pointer),
                description=None,
                example=example,
                dotted=tuple(member.name for member in members),
            )

        grouped = {member.name for members in groups.values() for member in members if members[0].name in by_name}

        return [
            by_name.get(param.name, param) for param in params if param.name in by_name or param.name not in grouped
        ]

    def dotted_schema(self, members: list[_Param]) -> dict[str, object]:
        """Return the schema of an object whose properties are the parameters with dots in their names, each by what follows the first dot, with an object for each further dot. A property refers to its parameter's schema where the document has it, and has the parameter's description and deprecation beside it."""

        schema: dict[str, object] = {"type": "object", "properties": {}}

        for member in members:
            *outer, last = member.name.partition(".")[2].split(".")
            place = schema

            for part in outer:
                required = cast(list[str], place.setdefault("required", []))

                if member.required and part not in required:
                    required.append(part)

                place = cast(
                    dict[str, object],
                    cast(dict[str, object], place["properties"]).setdefault(part, {"type": "object", "properties": {}}),
                )

            try:
                in_document = _pointer_get(self.spec.document, member.node.pointer) is not None

            except _SpecError:
                in_document = False

            prop: dict[str, object] = (
                {"$ref": _pointer_uri(member.node.pointer)} if in_document else dict(member.node.schema)
            )

            if member.description is not None:
                prop["description"] = member.description

            if member.deprecated:
                prop["deprecated"] = True

            cast(dict[str, object], place["properties"])[last] = prop

            if member.required:
                cast(list[str], place.setdefault("required", [])).append(last)

        return schema

    def path_param_valid(
        self, param: dict[str, object], node: _Node, *, name: str, place: str, variables: set[str]
    ) -> bool:
        """Return whether a path parameter is kept, as one the path names, and report a path parameter the path does not name, that is optional or may be null, which it is not treated as, or that is a file."""

        if name not in variables:
            self.diagnose(
                "Parameter/PathTemplateVariableMissing",
                "note",
                f"The path parameter {name} has no `{{{name}}}` in the path, so it is ignored.",
                location=place,
            )

            return False

        if param.get("required") is False:
            self.diagnose(
                "Parameter/PathIsOptional",
                "note",
                f"The path parameter {name} has `required: false`, but a path parameter is always required.",
                location=place,
            )

        if _is_nullable(self.spec, node):
            self.diagnose(
                "Parameter/PathIsNullable",
                "note",
                f"The path parameter {name} may be null, but a path parameter never is, so it is not treated as one that may.",
                location=place,
            )

        # An array or object is serialized in the parameter's style, but a file cannot be part of a path.
        if _kind(self.spec, node) == "file":
            self.diagnose(
                "Parameter/SchemaTypeNotValid",
                "error",
                f"The path parameter {name} is a file, which cannot be part of a path.",
                location=place,
            )

        return True

    # endregion

    # region === Bodies and responses ===
    def body(self, operation: dict[str, object], base: str) -> _Body | None:
        """Return the request body of an operation, preferring JSON, then multipart, then a form, then any other media type. An operation that takes JSON or a multipart body that may contain a file has the multipart body, sent as JSON where the call passes no file."""

        request_body = operation.get("requestBody")

        if request_body is None:
            return None

        request, pointer = self.spec.located(request_body, _pointer_join(base, "requestBody"))
        content = {
            key: value
            for key, value in _mapping(request.get("content")).items()
            if not isinstance(value, dict)
            or _ext(value, "only") is None
            or self.wanted(skip=False, only=_strings(_ext(value, "only")))
        }

        if not content:
            return None

        # A media type is compared without its parameters and in lowercase, and the document's own key finds its entry. The parameters, which may be case-sensitive, are sent as declared. JSON comes first, then multipart, then a form, as a false key sorts before a true one.
        ranked = sorted(
            content,
            key=lambda key: (
                not _is_json(key),
                not _media_type(key).startswith("multipart/"),
                _media_type(key) != "application/x-www-form-urlencoded",
            ),
        )
        key = ranked[0]
        upload = next((media_key for media_key in ranked if _media_type(media_key) == "multipart/form-data"), None)
        both = False

        # JSON cannot contain a file, so an operation that also takes a multipart body that may contain one has that body, which the SDKs send as JSON where the call passes no file. They send it as `application/json`, so a JSON type of its own keeps its body.
        if (
            _media_type(key) == "application/json"
            and upload is not None
            and self.contains_file(
                self.spec.node(
                    _mapping(content[upload]).get("schema", {}), _pointer_join(pointer, "content", upload, "schema")
                )
            )
        ):
            key = upload
            both = True

        media = _media_type(key)
        parameters = key.partition(";")[2].strip()
        node = self.spec.node(
            _mapping(content[key]).get("schema", {}), _pointer_join(pointer, "content", key, "schema")
        )
        declared = node
        required = bool(request.get("required"))

        # A media range, such as `*/*` or `image/*`, is not a type a request can be sent as. The body is sent as a type within the range that suits its schema: JSON for a value other than text or bytes where the range allows JSON, text for text, a form for a multipart range, and bytes otherwise. The caller may replace the type through the request's headers.
        if media.endswith("/*"):
            kind = _kind(self.spec, node)
            parameters = ""

            if media == "multipart/*":
                media = "multipart/form-data"

            elif media == "text/*" or (media == "*/*" and kind == "string"):
                media = "text/plain"

            elif media in ("*/*", "application/*") and kind not in ("string", "file"):
                media = "application/json"

            # Any value in a range of other types, such as an image, is bytes the caller provides.
            else:
                media = "application/octet-stream"
                node = self.spec.node(
                    {"type": "string", "format": "binary"}, _pointer_join(pointer, "content", key, "schema")
                )

        form = media.startswith("multipart/") or media == "application/x-www-form-urlencoded"

        # A JSON body is a JSON value, which cannot contain raw bytes, so a schema of raw binary there is of a string, as OpenAPI has binary data in JSON encoded as text.
        if _is_json(media) and _kind(self.spec, node) == "file":
            node = self.spec.node(
                {key: value for key, value in node.schema.items() if key not in ("format", "contentMediaType")},
                _pointer_join(pointer, "content", key, "schema"),
            )

        # OpenAPI 3.1 describes content by its media type alone, with no schema or a schema of `{}`, so such a body is text where the type is text, and a file where it is another type than JSON or a form. A body of bytes, an image, audio, video, or a font whose schema is a string is a file too, as those types are binary.
        schema_kind = _kind(self.spec, node)
        binary = media == "application/octet-stream" or media.startswith(("image/", "audio/", "video/", "font/"))

        if not _is_json(media) and not form and schema_kind in ("unknown", "string"):
            if media.startswith("text/") and schema_kind == "unknown":
                node = self.spec.node({"type": "string"}, _pointer_join(pointer, "content", key, "schema"))

            elif not media.startswith("text/") and (schema_kind == "unknown" or binary):
                node = self.spec.node(
                    {"type": "string", "format": "binary"}, _pointer_join(pointer, "content", key, "schema")
                )

        # The SDKs serialize a structured value only as JSON or a form, so a body of one in another media type, such as XML, is content the caller provides, as a file upload is.
        if (
            not _is_json(media)
            and not form
            and _kind(self.spec, node) not in ("string", "file", "integer", "number", "boolean", "literal", "unknown")
        ):
            self.diagnose(
                "Body/MediaTypeNotWritten",
                "warning",
                f"The request body is {media}, in which the SDKs cannot serialize a value of its schema, so the method takes the body's content as bytes or a file.",
                location=pointer,
            )
            node = self.spec.node(
                {"type": "string", "format": "binary"}, _pointer_join(pointer, "content", key, "schema")
            )

        # A form names each of its fields, and a multipart body each of its parts, by a property of an object, so a body of any other value is content the caller provides.
        objects = ("object", "allof", "map", "unknown_object", "unknown")
        schema_kind = _kind(self.spec, node)

        if (
            form
            and schema_kind not in objects
            and not (
                schema_kind in ("union", "single")
                and all(_kind(self.spec, variant) in objects for variant in _variants(self.spec, node))
            )
        ):
            self.diagnose(
                "Body/FormNotObject",
                "warning",
                f"The request body is {media}, which names each of its parts by a property of an object, but its schema is not of an object, so the method takes the body's content as bytes or a file{', and the caller provides the Content-Type header with the boundary the content uses' if media.startswith('multipart/') else ''}.",
                location=pointer,
            )
            node = self.spec.node(
                {"type": "string", "format": "binary"}, _pointer_join(pointer, "content", key, "schema")
            )

        # A body of bytes is a file upload, which always sends a file.
        if media == "application/octet-stream" and _kind(self.spec, node) != "file":
            self.diagnose(
                "Method/InvalidBinaryUpload",
                "error",
                "A request body of the media type application/octet-stream is a file upload, so its schema must have `type: string` and `format: binary`.",
                location=pointer,
            )

        encodings: dict[str, tuple[str, bool, bool]] = {}
        part_types: dict[str, str] = {}

        if form:
            encodings, part_types = self.body_encodings(
                _mapping(content[key]), node, media=media, pointer=_pointer_join(pointer, "content", key)
            )

        return _Body(
            content_type=media,
            parameters=parameters,
            node=node,
            required=required,
            description=_text(request.get("description")),
            encodings=encodings,
            part_types=part_types,
            example=self.listed_example(_mapping(content[key])),
            declared=declared,
            declared_types=tuple(_media_type(media_key) for media_key in content),
            json_without_files=both,
        )

    def body_encodings(
        self, content: dict[str, object], node: _Node, *, media: str, pointer: str
    ) -> tuple[dict[str, tuple[str, bool, bool]], dict[str, str]]:
        """Return how each property of a form or multipart body that its `encoding` names is serialized, and the content type of each multipart part it names.

        A property with `style`, `explode`, or `allowReserved` is serialized in that style, as a query parameter is. Otherwise its `contentType` decides: JSON is `json`, and anything else is `text`, which a multipart part sends with that content type. A content type the SDKs cannot serialize a property in, and the headers of a part, which they do not send, are reported."""

        multipart = media.startswith("multipart/")
        encodings: dict[str, tuple[str, bool, bool]] = {}
        value_kinds: dict[str, str] = {}

        # The content type of an array applies to each of its items.
        for name, prop in self.properties(node)[0]:
            kind = _kind(self.spec, prop)
            items = prop.schema.get("items")
            value_kinds[name] = (
                _kind(self.spec, self.spec.node(items, _pointer_join(prop.pointer, "items")))
                if kind == "array" and isinstance(items, dict)
                else kind
            )

        part_types: dict[str, str] = {}

        for name, encoding_entry in _mapping(content.get("encoding")).items():
            encoding = _mapping(encoding_entry)
            place = _pointer_join(pointer, "encoding", name)

            if multipart and _mapping(encoding.get("headers")):
                self.diagnose(
                    "Body/PartHeadersIgnored",
                    "warning",
                    f"The encoding of {name} names headers for its part, which the SDKs do not send.",
                    location=place,
                )

            if any(key in encoding for key in ("style", "explode", "allowReserved")):
                style = _text(encoding.get("style")) or "form"

                if style not in ("form", "spaceDelimited", "pipeDelimited", "deepObject"):
                    self.diagnose(
                        "Body/StyleNotValid",
                        "warning",
                        f"The encoding of {name} has the style {style!r}, which a form property cannot have, so it is serialized in the style 'form'.",
                        location=place,
                    )
                    style = "form"

                explode = encoding.get("explode")
                encodings[name] = (
                    style,
                    explode if isinstance(explode, bool) else style == "form",
                    encoding.get("allowReserved") is True,
                )

                continue

            # A content type may list several media types, such as `image/png, image/jpeg`, of which the first is sent.
            content_type = (_text(encoding.get("contentType")) or "").split(",")[0].strip()
            base = content_type.split(";")[0].strip().lower()

            if not base:
                continue

            if _is_json(base):
                encodings[name] = ("json", False, False)

            elif value_kinds.get(name) not in (
                "string",
                "file",
                "literal",
                "integer",
                "number",
                "boolean",
                "null",
                "unknown",
                None,
            ):
                self.diagnose(
                    "Body/EncodingNotSupported",
                    "warning",
                    f"The encoding of {name} has the content type {content_type}, in which the SDKs cannot serialize it, so it is serialized as JSON.",
                    location=place,
                )

                continue

            else:
                encodings[name] = ("text", False, False)

            if multipart and "*" not in base:
                part_types[name] = content_type

        return encodings, part_types

    def reply(self, operation: dict[str, object], base: str) -> _Reply:
        """Return the successful response of an operation: of its successful responses that have a body, its `200` response, or else the first by status; else the first of its successful responses; else its `default` response. Where the other successful responses with a body declare different JSON bodies, the schema of the body is a union of them all."""

        # YAML parses an unquoted status such as `200` as a number.
        responses = {str(status): response for status, response in _mapping(operation.get("responses")).items()}
        statuses = sorted(
            (status for status in responses if status.startswith("2")),
            key=lambda status: (status != "200", status),
        )

        if not statuses:
            statuses = [status for status in responses if status == "default"]

        if not statuses:
            return _Reply(status="200", content_type=None, node=None, description=None)

        # A 204 or 205 response has no content, as RFC 9110 has it, whatever the operation says.
        located: list[tuple[str, dict[str, object], str, dict[str, object]]] = []

        for status in statuses:
            response, pointer = self.spec.located(responses[status], _pointer_join(base, "responses", status))
            content = {} if status in ("204", "205") else _mapping(response.get("content"))
            located.append((status, response, pointer, content))

        bodied = [entry for entry in located if entry[3]]

        if not bodied:
            status, response = located[0][:2]

            return _Reply(status=status, content_type=None, node=None, description=_text(response.get("description")))

        status, response, pointer, content = bodied[0]
        key = _parsed_media_key(content)
        media = _media_type(key)
        schema = _mapping(content[key]).get("schema")
        node = self.spec.node(schema, _pointer_join(pointer, "content", key, "schema")) if schema is not None else None

        # The other bodies are those of the type the method parses, JSON, as a method returns any other type as it arrives. A body of no schema allows any value, and so does the union. A body is the same as one before it where its schema is at the same place or the same.
        variants = [node] if node is not None else []
        seen = {key for variant in variants for key in (variant.pointer, _canonical(variant.schema))}

        for other_status, _, other_pointer, other_content in bodied[1:] if _is_json(media) else []:
            other_key = _parsed_media_key(other_content)

            if not _is_json(other_key):
                self.diagnose(
                    "Response/MediaTypesDiffer",
                    "warning",
                    f"The {other_status} response of {base} is {_media_type(other_key)}, but the method parses its {status} response as JSON, so its return type does not cover the {other_status} response.",
                    location=base,
                )

                continue

            other_schema = _mapping(other_content[other_key]).get("schema")
            other = (
                self.spec.node(other_schema, _pointer_join(other_pointer, "content", other_key, "schema"))
                if other_schema is not None
                else None
            )

            if other is None:
                variants = []

                break

            if variants and other.pointer not in seen and _canonical(other.schema) not in seen:
                variants.append(other)
                seen |= {other.pointer, _canonical(other.schema)}

        # NOTE(impl): The union is no schema of the document, so it is placed at the operation's responses, which no schema is placed at.
        if len(variants) > 1:
            node = self.spec.node(
                {"anyOf": [{"$ref": variant.pointer} for variant in variants]}, _pointer_join(base, "responses")
            )

        elif not variants:
            node = None

        return _Reply(
            status=status,
            content_type=media,
            node=node,
            description=_text(response.get("description")),
            has_example="example" in _mapping(content[key]) or bool(_mapping(_mapping(content[key]).get("examples"))),
            example=self.listed_example(_mapping(content[key])),
            at=_pointer_join(pointer, "content", key, "schema") if schema is not None else None,
            bodiless=tuple(entry[0] for entry in located if not entry[3]),
        )

    # endregion

    # region === Schema checks ===
    def check_schemas(self) -> None:
        """Report each schema the SDKs use that they cannot follow as it says or that looks mistaken, and each example and default that its schema does not allow."""

        for node in self.used.values():
            self.check_types(node)
            self.check_enum(node)
            self.check_object(node)
            self.check_union(node)
            self.check_values(node)

            # A shared object schema that is not a model gets a type of its own at each place that uses it. `suggest_all_potential_models` suggests one used in a single place too.
            uses = self.uses[node.pointer]

            if (
                node.pointer.startswith("#/components/schemas/")
                and (uses > 1 or self.config.settings.suggest_all_potential_models)
                and node.pointer not in self.models
                and _kind(self.spec, node) in ("object", "allof")
            ):
                self.diagnose(
                    "Model/Recommended",
                    "note",
                    f"The schema {node.pointer} is used in {uses} places, each of which gets a type of its own, as it is not a model; make it a model to share one type."
                    if uses > 1
                    else f"The schema {node.pointer} is not a model, so its type is named after the place that uses it; make it a model so that it has its own name.",
                    location=node.pointer,
                )

    def check_types(self, node: _Node) -> None:
        """Report a schema's types, formats, patterns, and deprecation where the SDKs cannot follow them or they look mistaken."""

        schema = node.schema
        at = node.pointer
        unknown = [part for part in _types_of(schema) if part not in _JSON_TYPES]
        kind = _kind(self.spec, node)

        if unknown:
            # The SDKs treat Swagger 2's `file` as a string of binary data, and any other such type as allowing any value.
            treatment = "a string of binary data, as in Swagger 2" if unknown[0] == "file" else "allowing any value"

            self.diagnose(
                "Schema/TypeNotValid",
                "error",
                f"The type {unknown[0]} is none of {', '.join(_JSON_TYPES)}, so it is treated as {treatment}.",
                location=at,
            )

        described = [value_type for value_type, keys in _TYPE_KEYWORDS.items() if keys & schema.keys()]

        # A schema without a `type` whose keywords describe values of more than one type has no type to infer.
        if kind == "unknown" and "type" not in schema and len(described) > 1:
            self.diagnose(
                "Schema/TypeMissing",
                "warning",
                f"The schema has no `type` and has keywords of {' and '.join(described)} values, so no type can be inferred and it is treated as allowing any value; set its `type`.",
                location=at,
            )

        elif kind == "unknown" and _ext(schema, "any") is not True:
            self.diagnose(
                "Schema/IsAmbiguous",
                "note",
                "The schema has no type, so it is treated as allowing any value; set its `type`, or its `any` extension to true where it does allow any value.",
                location=at,
            )

        elif kind == "unknown_object":
            self.diagnose(
                "Schema/ObjectHasNoProperties",
                "note",
                "The object has no `properties` or `additionalProperties`, so it is treated as allowing any properties.",
                location=at,
            )

        # A type inferred from `properties` or `items` narrows what JSON Schema allows, which is a value of any type where `type` is missing. An `items` made from `unevaluatedItems` is named as that.
        inferred = {"properties": "an object", "items": "an array", "unevaluatedItems": "an array"}
        keyword = next((key for key in ("properties", "items") if key in schema), None)
        keyword = "unevaluatedItems" if keyword == "items" and "items" in _rewritten(self.spec, node) else keyword

        if not _types_of(schema) and kind in ("object", "array") and keyword is not None:
            self.diagnose(
                "Schema/TypeInferred",
                "note",
                f"The schema has no `type`, so it is typed as {inferred[keyword]} from its `{keyword}`. JSON Schema allows a value of any other type there too, which the SDKs return as it is but their types do not name. Set its `type`.",
                location=at,
            )

        elif kind == "array" and "items" not in schema:
            self.diagnose(
                "Schema/ArrayMissingItems",
                "note",
                "The array has no `items`, so its items are treated as allowing any value.",
                location=at,
            )

        string_format = schema.get("format")

        if "string" in _types_of(schema) and isinstance(string_format, str) and string_format not in _STRING_FORMATS:
            self.diagnose(
                "Schema/StringFormatNotSupported",
                "note",
                f"The string format {string_format} is none of {', '.join(_STRING_FORMATS)}, so it is ignored.",
                location=at,
            )

        pattern = schema.get("pattern")

        # OpenAPI's patterns are ECMAScript regular expressions, so the syntax that differs in Python is rewritten before Python compiles them.
        if isinstance(pattern, str):
            try:
                _ecma_pattern(pattern)

            except re.error as error:
                self.diagnose(
                    "Schema/PatternNotValid",
                    "warning",
                    f"The pattern {pattern!r:.80} is not a regular expression ({error}), so it is ignored.",
                    location=at,
                )

            else:
                # Python's anchors, inline flags, and kinds of group are not ECMAScript syntax, which JavaScript, and so the mock server, cannot parse.
                python_only = next((match[0] for match in _PYTHON_ONLY.finditer(pattern) if match[0] != match[1]), None)

                if python_only is not None:
                    self.diagnose(
                        "Schema/PatternNotEcmaScript",
                        "warning",
                        f"The pattern {pattern!r:.80} has `{python_only}`, which is Python's syntax and not ECMAScript's, the dialect of OpenAPI's patterns; Pristine SDK parses it as Python does.",
                        location=at,
                    )

        message = _ext(schema, "deprecation-message")

        if message is not None and schema.get("deprecated") is not True:
            self.diagnose(
                "Schema/DeprecationMessageWithoutDeprecation",
                "warning",
                "The schema has a deprecation message but is not `deprecated`, so the message is not shown.",
                location=at,
            )

        elif message is None and schema.get("deprecated") is True:
            self.diagnose(
                "Schema/DeprecatedWithoutMessage",
                "note",
                "The schema is `deprecated` without a deprecation message to say what to use instead.",
                location=at,
            )

    def check_enum(self, node: _Node) -> None:
        """Report an enum whose values do not fit its type or one another, repeat, or disagree with its `const` and extensions."""

        schema = node.schema
        at = node.pointer
        enum = schema.get("enum")

        if not isinstance(enum, list):
            return

        members = [value for value in enum if value is not None]

        if not enum:
            self.diagnose(
                "Schema/EnumIsEmpty",
                "warning",
                "The enum has no value, so it allows none; it is ignored, and the schema is treated without it.",
                location=at,
            )

            return

        if not members:
            self.diagnose(
                "Schema/EnumIsAmbiguous",
                "warning",
                "The enum has no value but `null`, so it is treated as allowing only `null`.",
                location=at,
            )

            return

        declared = [part for part in _types_of(schema) if part != "null"]
        misfits = [value for value in members if declared and not any(_fits(part, value) for part in declared)]
        types = {"number" if _json_type(value) == "integer" else _json_type(value) for value in members}

        keyed = [_value_key(value) for value in members]
        counts = Counter(keyed)
        repeated = [value for value, key in zip(members, keyed, strict=True) if counts[key] > 1]
        constant = _ext(schema, "const") is True

        if any(isinstance(value, (list, dict)) for value in members):
            self.diagnose(
                "Schema/EnumMemberTypeNotValid",
                "note",
                "The enum has a value that is an array or object, which a union describes better than an enum.",
                location=at,
            )

        if misfits:
            self.diagnose(
                "Schema/InconsistentEnumMembers",
                "error",
                f"The enum value {misfits[0]!r:.60} is not of the schema's type {declared[0]}.",
                location=at,
            )

        elif len(types) > 1:
            self.diagnose(
                "Schema/MultipleEnumMemberTypes",
                "note",
                f"The enum has values of the types {' and '.join(sorted(types))}, which a union describes better.",
                location=at,
            )

        if repeated:
            self.diagnose(
                "Schema/EnumDuplicateMembers", "note", f"The enum has the value {repeated[0]!r:.60} twice.", location=at
            )

        if len(members) == 1 and not constant:
            self.diagnose(
                "Schema/EnumHasOneMember",
                "note",
                "The enum has one value; where it will never have another, use `const`, which the SDKs send for the call.",
                location=at,
            )

        if constant and len(members) > 1:
            self.diagnose(
                "Schema/ConstEnumHasMultipleMembers",
                "warning",
                "The enum's `const` extension is true, but it has more than one value, so the extension is ignored.",
                location=at,
            )

        if "const" in schema and _value_key(schema["const"]) not in counts:
            self.diagnose(
                "Schema/ConstAndEnumMismatch",
                "warning",
                "The schema's `const` is none of its `enum` values, so its `const` is used.",
                location=at,
            )

        described = schema.get("x-enum-descriptions")
        keys = set(map(_enum_key, members))

        if described is not None and not (
            (isinstance(described, list) and len(described) == len(enum))
            or (isinstance(described, dict) and set(map(_enum_key, described)) <= keys)
        ):
            self.diagnose(
                "Schema/EnumDescriptionNotValid",
                "warning",
                "The enum's `x-enum-descriptions` extension is neither a list as long as `enum` nor a mapping from its values, so it is ignored.",
                location=at,
            )

    def check_object(self, node: _Node) -> None:
        """Report the names an object schema marks as required but does not define."""

        schema = node.schema
        properties = _mapping(schema.get("properties"))

        # The parts of an `allOf` or the variants of a union can define what the schema itself requires.
        if not properties or any(key in schema for key in ("allOf", "oneOf", "anyOf")):
            return

        missing = [name for name in _strings(schema.get("required")) if name not in properties]

        if missing:
            self.diagnose(
                "Schema/RequiredPropertyNotDefined",
                "note",
                f"The schema marks {', '.join(missing)} as required but does not define {'it' if len(missing) == 1 else 'them'} in `properties`, so the mark is ignored.",
                location=node.pointer,
            )

    def check_union(self, node: _Node) -> None:
        """Report a combination that lists itself, a discriminator without a union, a variant without the union's discriminator, and a variant the SDKs can name only with a placeholder."""

        schema = node.schema
        at = node.pointer

        # OpenAPI lets the schemas that extend a parent by `allOf` stand in for the parent its discriminator is on, which the SDKs do not follow.
        merged = _merge_all_of(self.spec, node).schema if "allOf" in schema else schema

        if (
            "discriminator" in schema
            and not {"oneOf", "anyOf"} & merged.keys()
            and not {"oneOf", "anyOf"} & schema.keys()
        ):
            self.diagnose(
                "Schema/DiscriminatorWithoutUnion",
                "warning",
                "The schema has a discriminator but no `oneOf` or `anyOf`, so the SDKs treat a value of it as the schema itself, not as a schema that extends it; list those schemas in a `oneOf` with the discriminator to have them used.",
                location=at,
            )

        # The entries are those the document has, as the loaded schema leaves out one that leads back to it. A schema Pristine SDK made, as from `unevaluatedItems`, is not in the document.
        try:
            in_document = _pointer_get(self.spec.document, at)

        except _SpecError:
            in_document = None

        entries = in_document if isinstance(in_document, dict) else schema

        for key in ("oneOf", "anyOf", "allOf"):
            for index, item in enumerate(_array(entries.get(key))):
                if self.spec.node(item, _pointer_join(at, key, index)).pointer == at:
                    self.diagnose(
                        "Schema/DirectlyReferencesSelf",
                        "error",
                        f"Entry {index} of `{key}` is the schema itself, so it is ignored.",
                        location=at,
                    )

        if _kind(self.spec, node) != "union":
            return

        discriminator = _mapping(schema.get("discriminator")).get("propertyName")

        for index, variant in enumerate(_variants(self.spec, node)):
            kind = _kind(self.spec, variant)

            if kind not in ("object", "allof", "unknown_object"):
                continue

            if isinstance(discriminator, str) and discriminator not in dict(self.properties(variant)[0]):
                self.diagnose(
                    "Schema/DiscriminatedUnionVariantMissingProperty",
                    "warning",
                    f"The variant at {variant.pointer} does not define the union's discriminator {discriminator}.",
                    location=at,
                )

            # An object that names no properties is typed as any value, which needs no name.
            generic = self.generic_variant_name(index)

            if (
                kind != "unknown_object"
                and variant.pointer not in self.models
                and self.variant_name(variant, index, union=node) == generic
            ):
                self.diagnose(
                    "Schema/CannotInferUnionVariantName",
                    "warning",
                    f"The variant at {variant.pointer} has no title, component name, or `variantName` extension, so the name of its type ends in {generic}.",
                    location=at,
                )

    def check_values(self, node: _Node) -> None:
        """Report each example and default of a schema that the schema does not allow. A default it does not allow is not used."""

        schema = node.schema
        examples: list[object] = []

        if "example" in schema:
            examples.append(schema["example"])

        if isinstance(schema.get("examples"), list):
            examples += _array(schema.get("examples"))

        union = _kind(self.spec, node) in ("union", "single")

        for value in examples:
            reason = _mismatch(self.spec, node, [value], shapes=self.shapes)

            if reason is not None and union:
                self.diagnose(
                    "OAS/InvalidUnionExample",
                    "note",
                    f"The example {value!r:.80} matches none of the variants of its union.",
                    location=node.pointer,
                )

            elif reason is not None:
                self.diagnose(
                    "OAS/InvalidExample",
                    "note",
                    f"The example does not match its schema: {reason}.",
                    location=node.pointer,
                )

        reason = _mismatch(self.spec, node, [schema["default"]], shapes=self.shapes) if "default" in schema else None

        if reason is not None:
            self.bad_defaults.add(node.pointer)
            self.diagnose(
                "OAS/InvalidDefault",
                "note",
                f"The default does not match its schema, as {reason}, so it is not used.",
                location=node.pointer,
            )

    # endregion

    # region === Method checks ===
    def check_methods(self) -> None:
        """Stop where the SDK has no method, and report what its responses, streams, query arrays, websockets, README examples, and security say that the SDKs cannot follow or that looks mistaken."""

        if not self.endpoints:
            raise _SpecError(
                "NoHTTPMethodFound",
                "The config names no HTTP method of the OpenAPI document, and an SDK needs at least one.",
                level="fatal",
            )

        for endpoint in self.endpoints:
            self.check_response(endpoint)
            self.check_stream(endpoint)
            examples = [(param.node, param.example) for param in endpoint.params]

            if endpoint.body is not None:
                examples.append((endpoint.body.node, endpoint.body.example))

            # The example of a parameter or a request body that its schema does not allow is replaced in the tests and README by a value made from the schema.
            for node, value in examples:
                reason = None if value is None else _mismatch(self.spec, node, [value], shapes=self.shapes)

                if reason is not None:
                    self.diagnose(
                        "OAS/InvalidExample",
                        "note",
                        f"The example does not match its schema: {reason}, so the tests and README use a value made from the schema instead.",
                        location=f"{endpoint.verb} {endpoint.route}",
                    )

            # The mock server answers the tests with the example of the response, which its schema may not allow.
            reply = endpoint.reply
            reason = (
                _mismatch(self.spec, reply.node, [reply.example], shapes=self.shapes)
                if reply.has_example and reply.node is not None and _is_json(reply.content_type or "")
                else None
            )

            if reason is not None:
                self.diagnose(
                    "OAS/InvalidExample",
                    "note",
                    f"The example of the response does not match its schema: {reason}.",
                    location=f"{endpoint.verb} {endpoint.route}",
                )

            # A schema whose keywords contradict each other, or that requires a value of itself, allows no value that a test can pass, so the method has no tests.
            if (reason := self.unmade(endpoint)) is not None:
                self.diagnose(
                    "Schema/NoValueMade",
                    "warning",
                    f"The value made for {reason}, so its schema may allow no value; the method has no tests.",
                    location=f"{endpoint.verb} {endpoint.route}",
                )

            for param in endpoint.params:
                if self.unserializable(endpoint, param):
                    self.diagnose(
                        "Parameter/StyleCannotNest",
                        "warning",
                        f"The {param.where} parameter {param.name} may contain an array or object inside another, which its style cannot serialize, so both SDKs refuse such a value; the method's tests are skipped.",
                        location=f"{endpoint.verb} {endpoint.route}",
                    )

            # A contradiction in the schema of a parameter or the body is reported above, as no value made for it matches.
            if reason is None and (label := self.contradicted(endpoint)) is not None:
                self.diagnose(
                    "Schema/TypesContradict",
                    "warning",
                    f"The types in the schema of the {label} contradict each other, as in an `allOf` of an object and a number, so it allows no value; the method's tests are skipped.",
                    location=f"{endpoint.verb} {endpoint.route}",
                )

        # The brackets format adds `[]` to every query array, so one named without them is sent with them.
        if self.query_arrays[True]:
            for place in self.query_arrays[False]:
                self.diagnose(
                    "Parameter/MissingBrackets",
                    "error",
                    "The query array's name does not end with `[]`, while other query arrays' names do, so the SDKs send it in the format of the others; name every query array alike.",
                    location=place,
                )

        if self.config.settings.require_websocket_dependencies and not self.sockets:
            self.diagnose(
                "WebSocket/DependenciesRequiredButNoEndpoints",
                "warning",
                "`settings.require_websocket_dependencies` is true, but the SDK has no websocket method.",
                location="settings.require_websocket_dependencies",
            )

        for socket in self.sockets:
            self.check_socket_events(socket, socket.client_event)
            self.check_socket_events(socket, socket.server_event)

        for webhook in self.webhooks:
            self.diagnose(
                "Unsupported/WebhookUnwrap",
                "note",
                f"The webhook method {'.'.join((*webhook.path, webhook.name))} has no test, as the SDKs' tests cover HTTP methods only.",
                location=".".join((*webhook.path, webhook.name)),
            )

        self.check_readme()
        self.check_security()

    def check_response(self, endpoint: _Endpoint) -> None:
        """Report a successful response of a media type the SDKs do not parse, which they return as binary data."""

        media = endpoint.reply.content_type
        node = endpoint.reply.node
        where = f"{endpoint.verb} {endpoint.route}"

        if media is None or _is_json(media) or media in ("application/octet-stream", "text/event-stream"):
            return

        if not media.startswith("text/") and media not in _JSONL_MEDIA:
            self.diagnose(
                "Response/UnsupportedContentType",
                "note",
                f"The response of {where} is {media}, which is not JSON, text, or a stream, so the SDKs return it as binary data.",
                location=where,
            )

        elif media.startswith("text/") and node is not None and self.response_kind(endpoint) == "binary":
            self.diagnose(
                "Response/SchemaTypeNotValidForText",
                "note",
                f"The response of {where} is {media}, but its schema is not a string, so the SDKs return it as binary data.",
                location=where,
            )

    def check_stream(self, endpoint: _Endpoint) -> None:
        """Report a method that streams only when asked whose request body is a union, and one whose parameter types get a default name."""

        streaming = self.streaming(endpoint)
        where = f"{endpoint.verb} {endpoint.route}"

        if streaming is None or streaming.discriminator is None or endpoint.body is None:
            return

        body = endpoint.body.node

        if _kind(self.spec, body) in ("union", "single"):
            self.diagnose(
                "Streaming/UnsupportedParamsStructure",
                "error",
                f"The method {where} streams when asked, but its request body is a union, which the SDKs cannot split into streaming and other parameters.",
                location=where,
            )

        elif (
            streaming.params_type_name is None
            and body.pointer not in self.models
            and not body.pointer.startswith("#/components/schemas/")
        ):
            self.diagnose(
                "Streaming/CannotInferParamsName",
                "note",
                f"The request body of {where} is neither a model nor a named schema, and its `streaming.params_type_name` is not set, so its parameter types are named after the method.",
                location=where,
            )

    def check_socket_events(self, socket: _Socket, node: _Node) -> None:
        """Report each event of a websocket's union of events that is not an object, or whose discriminator is missing, not an enum, or not a string."""

        if _kind(self.spec, node) != "union":
            return

        where = ".".join((*socket.path, socket.name))
        discriminator = str(_mapping(node.schema.get("discriminator")).get("propertyName") or "type")

        for variant in _variants(self.spec, node):
            if _kind(self.spec, variant) not in ("object", "allof", "unknown_object"):
                self.diagnose(
                    "Unsupported/WebSocketEventVariantIsNotAnObject",
                    "warning",
                    f"The event {variant.pointer} of the websocket {where} is not an object, so the SDKs cannot tell it apart from the others.",
                    location=where,
                )

                continue

            props = dict(self.properties(variant)[0])
            values = _enum_values(props[discriminator].schema) if discriminator in props else None

            if discriminator not in props:
                self.diagnose(
                    "WebSocket/EventMissingDiscriminator",
                    "warning",
                    f"The event {variant.pointer} of the websocket {where} has no property {discriminator}, so it has no helper method and the SDKs cannot tell it apart from the others.",
                    location=where,
                )

            elif values is None:
                self.diagnose(
                    "WebSocket/EventDiscriminatorNotAnEnum",
                    "warning",
                    f"The property {discriminator} of the event {variant.pointer} of the websocket {where} is not an enum, so the event has no helper method.",
                    location=where,
                )

            elif not isinstance(values[0], str):
                self.diagnose(
                    "Unsupported/WebSocketEventDiscriminatorValue",
                    "warning",
                    f"The property {discriminator} of the event {variant.pointer} of the websocket {where} is {values[0]!r}, not a string.",
                    location=where,
                )

    # endregion

    # region === README and security checks ===
    def check_readme(self) -> None:
        """Report each README example of the config that names no method, a method of the wrong kind, or parameters and properties its method lacks, and a README that shows pagination or streaming without a configured example of it."""

        examples = self.config.readme.example_requests
        configured = {**examples, **_mapping(examples.get(self.language))}
        methods = {f"{endpoint.verb} {endpoint.route}": endpoint for endpoint in self.endpoints}

        for key, example in configured.items():
            if isinstance(example, dict) and "endpoint" in example:
                verb, _, route = str(example["endpoint"]).partition(" ")
                self.check_example(key, cast("dict[str, object]", example), methods.get(f"{verb.lower()} {route}"))

        if "streaming" not in configured and any(self.streaming(endpoint) is not None for endpoint in self.endpoints):
            self.diagnose(
                "Readme/MissingStreamingSnippet",
                "warning",
                "The SDK streams, but `readme.example_requests.streaming` is not set, so the README shows the first method that streams.",
                location="readme.example_requests",
            )

        if "pagination" not in configured and any(endpoint.page is not None for endpoint in self.endpoints):
            self.diagnose(
                "Readme/MissingPaginationSnippet",
                "warning",
                "The SDK paginates, but `readme.example_requests.pagination` is not set, so the README shows the first paginated method.",
                location="readme.example_requests",
            )

    def check_example(self, key: str, entry: dict[str, object], endpoint: _Endpoint | None) -> None:
        """Report a README example that names no method, a method of the wrong kind, parameters its method lacks, does not fit, or must not send, a required parameter it leaves out, or a response property its method lacks. `endpoint` is the method the example names, or `None` where the SDK has none."""

        at = f"readme.example_requests.{key}"

        if endpoint is None:
            self.diagnose(
                "Resource/NotFound",
                "error",
                f"The README example {key} names {entry['endpoint']}, which is not a method of the SDK, so it is ignored.",
                location=at,
            )

            return

        if key == "pagination" and endpoint.page is None:
            self.diagnose(
                "ReadmeExample/MethodNotPaginated",
                "warning",
                f"The method {entry['endpoint']} is not paginated, so the README has no pagination example.",
                location=at,
            )

        if key == "streaming" and self.streaming(endpoint) is None:
            self.diagnose(
                "ReadmeExample/MethodNotStreaming",
                "warning",
                f"The method {entry['endpoint']} does not stream, so the README has no streaming example.",
                location=at,
            )

        nodes = {param.name: param.node for param in endpoint.params}
        required = {
            param.name
            for param in endpoint.params
            if param.required and self.filled_by_client(param.where, param.name) is None
        }

        body_object = self.body_object(endpoint.body)

        if body_object is not None:
            props, needed = self.properties(body_object)
            nodes |= dict(props)

            if not self.omittable_body(endpoint):
                required |= {name for name in needed if self.filled_by_client("body", name) is None}

        params = _mapping(entry.get("params"))
        self.check_example_params(params, nodes, at=at)

        if params:
            for name in sorted(required - params.keys()):
                self.diagnose(
                    "ReadmeExample/MissingParam",
                    "note",
                    f"The example leaves out the required parameter {name}.",
                    location=at,
                )

        if key == "nested_params" and not any(isinstance(value, dict) for value in params.values()):
            self.diagnose(
                "ReadmeExample/MissingNestedParam",
                "warning",
                "The example of nested parameters has no parameter that is an object.",
                location=at,
            )

        prop = entry.get("response_property")
        response = self.response_node(endpoint)

        if (
            isinstance(prop, str)
            and response is not None
            and _kind(self.spec, response) in ("object", "allof")
            and prop not in {name for name, child in self.properties(response)[0] if not child.schema.get("writeOnly")}
        ):
            self.diagnose(
                "ReadmeExample/UnknownResponseProperty",
                "note",
                f"The response of {entry['endpoint']} has no property {prop} that is not write-only, so the example shows its first property.",
                location=at,
            )

    def check_example_params(self, params: dict[str, object], nodes: dict[str, _Node], *, at: str) -> None:
        """Report each parameter of a README example that its method lacks, that is read-only, or whose value its schema does not allow."""

        for name, value in params.items():
            node = nodes.get(name)

            if node is None:
                self.diagnose(
                    "ReadmeExample/UnknownProperty", "note", f"The method has no parameter {name}.", location=at
                )

                continue

            reason = _mismatch(self.spec, node, [value], shapes=self.shapes)

            if node.schema.get("readOnly") is True:
                self.diagnose(
                    "ReadmeExample/ReadOnlyProperty",
                    "note",
                    f"The parameter {name} is read-only, so requests do not send it.",
                    location=at,
                )

            if reason is not None:
                self.diagnose(
                    "ReadmeExample/InvalidParameter",
                    "note",
                    f"The value of the parameter {name} does not match its schema, as {reason}.",
                    location=at,
                )

    def check_security(self) -> None:
        """Report an SDK whose config and OpenAPI document state no security requirements, each security scheme a requirement names that no client option provides credentials for, and each credential the client requires though some requirements do not use it."""

        stated = self.config.security if self.config.security is not None else self.spec.document.get("security")
        options = [set(_mapping(requirement)) for requirement in _array(stated)]
        required_schemes = {scheme for option in options for scheme in option} | {
            scheme
            for endpoint in self.endpoints
            for requirement in self.security_requirements(endpoint) or []
            for scheme in requirement
        }

        # The SDKs send a scheme's credentials only from the client options that name it in their `auth`, and only for the kinds of scheme they can send.
        for scheme in sorted(required_schemes - self.scheme_roles.keys()):
            definition = self.scheme_map.get(scheme)

            if definition is None:
                self.diagnose(
                    "Security/SchemeNotFound",
                    "warning",
                    f"The security requirements name the scheme {scheme}, which neither the OpenAPI document nor the config defines, so the SDKs send no credentials for it.",
                    location="security",
                )

            elif _is_sent(definition):
                self.diagnose(
                    "Security/MissingClientOption",
                    "warning",
                    f"The security requirements name the scheme {scheme}, but no client option provides its credentials, so the SDKs never send them; add a client option whose `auth` names the scheme.",
                    location="client_settings.opts",
                )

        # Without per-method security, a method sends every credential the client has, even where its operation's own requirements allow fewer or none.
        if self.scheme_roles and not self.per_endpoint_security():
            stated_sets = sorted(sorted(option) for option in options)

            for endpoint in self.endpoints:
                own = endpoint.operation.get("security")

                if (
                    isinstance(own, list)
                    and sorted(sorted(_mapping(requirement)) for requirement in own) != stated_sets
                ):
                    self.diagnose(
                        "Security/OperationSecurityIgnored",
                        "warning",
                        f"The operation {endpoint.verb} {endpoint.route} has security requirements of its own, which the SDKs do not follow, as `per_endpoint_security` is off: they send every credential the client has. Set `per_endpoint_security` to true.",
                        location=f"{endpoint.verb} {endpoint.route}",
                    )

        if not options:
            self.diagnose(
                "Security/MissingConfiguration",
                "note",
                "Neither the config nor the OpenAPI document has top-level `security`, so the client sends no credentials but those its options send as headers or parameters.",
                location="security",
            )

            return

        everywhere = set.intersection(*options)

        for name, option in self.config.client_settings.opts.items():
            scheme = (option.auth or {}).get("security_scheme")

            if scheme is not None and not option.nullable and scheme not in everywhere:
                self.diagnose(
                    "ClientOpt/UnnecessarilyRequired",
                    "warning",
                    f"The client option {name} is required, but some security requirements do not use its scheme {scheme}; set its `nullable` to true, or use the scheme in every requirement.",
                    location=f"client_settings.opts.{name}",
                )

    # endregion

    # region === Security and client options ===
    def security_schemes(self) -> dict[str, dict[str, object]]:
        """Return the security schemes of the OpenAPI document, with the config's in place of any of the same name. A `$ref` to a scheme is followed."""

        return self.scheme_map

    def token_url(self, scheme_name: str) -> str | None:
        """Return the URL from which a security scheme's client ID and secret fetch an access token, or `None` where the scheme sends its credentials as they are. An OAuth scheme with a client credentials flow whose client option has the role `value` sends that value as its access token."""

        scheme = self.scheme_map.get(scheme_name, {})
        url = _mapping(_mapping(scheme.get("flows")).get("clientCredentials")).get("tokenUrl")

        if _scheme_kind(scheme)[0] != "oauth2" or not url:
            return None

        return None if "value" in self.scheme_roles.get(scheme_name, set()) else str(url)

    def per_endpoint_security(self) -> bool:
        """Return whether a method sends only the credentials its own security requirements name."""

        setting = self.config.settings.per_endpoint_security

        return setting if setting is not None else (self.config.edition or "2025-10-08") >= "2026-01-30"

    def endpoint_security(self, endpoint: _Endpoint) -> list[str] | None:
        """Return the security schemes a method may send credentials for, or `None` where it sends every credential the client has."""

        return self.required_security(endpoint) if self.per_endpoint_security() else None

    def required_security(self, endpoint: _Endpoint) -> list[str] | None:
        """Return every security scheme an operation's requirements name, whether alone or with others: its own requirements, or else the top-level ones of the config or the OpenAPI document. Return `None` where none are stated."""

        requirements = self.security_requirements(endpoint)

        if requirements is None:
            return None

        return list(dict.fromkeys(name for requirement in requirements for name in requirement))

    def security_requirements(self, endpoint: _Endpoint) -> list[list[str]] | None:
        """Return the alternative sets of security schemes an operation accepts, any one of which is enough, or `None` where none are stated."""

        # An operation's own requirements count only where they are a list, the type OpenAPI defines for `security`.
        own = endpoint.operation.get("security")
        requirements = self.spec.document.get("security")

        if isinstance(own, list):
            requirements = own

        elif self.config.security is not None:
            requirements = self.config.security

        return None if requirements is None else [list(_mapping(requirement)) for requirement in _array(requirements)]

    def filled_by_client(self, where: str, name: str) -> str | None:
        """Return the name of the client option that fills a method's parameter where the call leaves it out, if any."""

        return self.client_fills.get((where, name))

    @functools.cached_property
    def extra_methods(self) -> list[str]:
        """Return the HTTP methods the SDKs' methods send that the client has no method for unless one sends it, in the order the client defines them."""

        verbs = {endpoint.verb for endpoint in self.endpoints}

        return [verb for verb in ("query", "head", "options") if verb in verbs]

    @functools.cached_property
    def sent_in(self) -> tuple[frozenset[str], frozenset[str]]:
        """Return the JSON pointers of the schemas a multipart body reaches, and of those another body or a parameter reaches, through `$ref` and `$dynamicRef`, directly or through other schemas. Raw binary in a schema of the first is a file, and in one of the second, text."""

        reached: tuple[set[str], set[str]] = (set(), set())

        for endpoint in self.endpoints:
            roots = [(param.node, False) for param in endpoint.params]

            if endpoint.body is not None:
                roots.append((endpoint.body.node, endpoint.body.content_type.startswith("multipart/")))

            for root, multipart in roots:
                sent = reached[0] if multipart else reached[1]

                if root.pointer in sent:
                    continue

                # A schema is never a map of names, so its parent's key is passed as the key of the map of names it is a value of, which it is where its own key is a name, as in `properties`.
                stack: list[tuple[object, str, str | None]] = [
                    (root.schema, root.pointer, root.pointer.rpartition("/")[0].rpartition("/")[2])
                ]
                sent.add(root.pointer)

                # Each schema is walked once for each set, as a reference to one already found is not followed again. The references in data, such as examples and defaults, are values, so they are not followed.
                while stack:
                    item, at, member = stack.pop()

                    if isinstance(item, list):
                        stack += [(value, _pointer_join(at, index), None) for index, value in enumerate(item)]

                        continue

                    if not isinstance(item, dict):
                        continue

                    if "$ref" in item or "$dynamicRef" in item:
                        try:
                            pointer = self.spec.referenced(str(item.get("$ref", item.get("$dynamicRef"))), at)
                            reached_item = (
                                _pointer_get(self.spec.document, pointer),
                                pointer,
                                pointer.rpartition("/")[0].rpartition("/")[2],
                            )

                        except _SpecError:
                            reached_item = None

                        if reached_item is not None and reached_item[1] not in sent:
                            sent.add(reached_item[1])
                            stack.append(reached_item)

                    data = _data_keys(item, at, member=member)
                    within = _names_key(at, member=member)
                    stack += [
                        (value, _pointer_join(at, key), within)
                        for key, value in item.items()
                        if isinstance(value, (dict, list)) and key not in data
                    ]

        return frozenset(reached[0]), frozenset(reached[1])

    def omittable_body(self, endpoint: _Endpoint) -> bool:
        """Return whether a call may leave out a method's whole body, which makes every property of the body optional. It may where the operation does not require the body, an object body has a property it requires or `minProperties`, and no property of it is always sent. A property is always sent where a client option fills it or the SDK sends a value for it where the call leaves it out."""

        body = endpoint.body

        if body is None or body.required:
            return False

        node = body.node

        if _kind(self.spec, node) == "single":
            node = _variants(self.spec, node)[0]

        props, needed = self.properties(node) if _kind(self.spec, node) in ("object", "allof") else ([], set())
        sent = {name for name, prop in props if not prop.schema.get("readOnly")}

        # An object body that requires no property allows an empty object, which the SDKs send where the call passes no property, so such a body is never left out.
        if props and not sent & set(needed) and not node.schema.get("minProperties"):
            return False

        return not any(
            self.filled_by_client("body", name) is not None or self.default_value(prop)[0]
            for name, prop in props
            if not prop.schema.get("readOnly")
        )

    def null_body(self, endpoint: _Endpoint) -> bool:
        """Return whether a method's JSON body may be `null`, which the SDKs send as JSON rather than as no body."""

        body = endpoint.body

        return body is not None and _is_json(body.content_type) and _is_nullable(self.spec, body.node)

    def param_style(self, param: _Param) -> tuple[str, bool, bool] | None:
        """Return how a parameter is serialized where it is not as a single value in the client's own query format: its OpenAPI style, whether it explodes, and whether it keeps reserved characters, or `json` where its `content` is JSON.

        A style that OpenAPI does not allow where the parameter goes is reported, and the default style of that place is used. A query parameter that names neither a style nor `explode` follows `query_settings` where the config sets it. A query parameter that is a single value with neither JSON content nor `allowReserved`, and a path parameter that is a single value in the `simple` style, need no style, as the client serializes them the same way."""

        if param.media is not None:
            return ("json", False, param.reserved) if _is_json(param.media) else None

        allowed = {
            "query": ("form", "spaceDelimited", "pipeDelimited", "deepObject"),
            "path": ("simple", "label", "matrix"),
            "header": ("simple",),
            "cookie": ("form",),
        }[param.where]
        style = param.style or allowed[0]

        if style not in allowed:
            self.diagnose(
                "Parameter/StyleNotValid",
                "warning",
                f"The {param.where} parameter {param.name} has the style {style!r}, which a {param.where} parameter cannot have, so it is serialized in the style {allowed[0]!r}.",
                location=param.node.pointer.rsplit("/", 1)[0],
            )
            style = allowed[0]

        explode = param.explode if param.explode is not None else style == "form"
        node = param.node
        kind = _kind(self.spec, node)

        # An `allOf` is treated as the schema the SDKs type it by, so that one of strings is a single value.
        if kind == "allof":
            merged = _merge_all_of(self.spec, node)
            typed_by = merged if merged is not node else _constrained_part(self.spec, node)
            node = _sole_part(self.spec, node) or typed_by
            kind = _kind(self.spec, node)

        # A constant or enum is a single value where none of its values is an array or object.
        values = (_enum_values(node.schema) or _literal_union(self.spec, node) or []) if kind == "literal" else []
        single = kind in ("string", "integer", "number", "boolean", "null") or (
            kind == "literal" and not any(isinstance(value, (list, dict)) for value in values)
        )

        if param.where == "path" and style == "simple" and single:
            return None

        if param.where == "query" and (
            (single and not param.reserved)
            or (self.query_formats_set and param.style is None and param.explode is None and not param.reserved)
        ):
            return None

        return style, explode, param.reserved

    # endregion

    # region === Pagination ===
    def pagination_schemes(self) -> list[dict[str, object]]:
        """Return the pagination schemes of the config as a list, and report a config without one. A scheme with the name of an earlier one is reported and left out, and each purpose a scheme's properties name more than once, or that pagination has no use for, is reported."""

        schemes = self.config.pagination
        scheme_list = [schemes] if isinstance(schemes, dict) else list(schemes)
        by_name: dict[str, dict[str, object]] = {}

        if not scheme_list:
            self.diagnose(
                "Pagination/NotConfigured",
                "note",
                "The config has no pagination schemes, so no method is paginated; add one where the API returns results in pages.",
                location="pagination",
            )

        for index, scheme in enumerate(scheme_list):
            name = str(scheme.get("name"))

            if name in by_name:
                self.diagnose(
                    "Pagination/DuplicateName",
                    "warning",
                    f"The pagination scheme {index} has the name {name} of an earlier one, so it is ignored.",
                    location=f"pagination.{index}",
                )

                continue

            by_name[name] = scheme
            purposes = Counter(
                _page_purposes(_mappings(scheme.get("request"))) + _page_purposes(_mappings(scheme.get("response")))
            )

            for purpose, count in purposes.items():
                if purpose not in _PAGE_PURPOSES:
                    self.diagnose(
                        "Pagination/UnusedPurposeConfig",
                        "error",
                        f"The pagination scheme {name} names the purpose {purpose}, which pagination has no use for, so it is ignored.",
                        location=f"pagination.{index}",
                    )

                elif count > 1:
                    self.diagnose(
                        "Pagination/DuplicatePurpose",
                        "error",
                        f"The pagination scheme {name} names the purpose {purpose} {count} times, so only the first is used.",
                        location=f"pagination.{index}",
                    )

        return list(by_name.values())

    def page_class(self, endpoint: _Endpoint) -> str:
        """Return the name of the page class of a paginated method, without a language's prefix such as `Sync`."""

        return self.names.pascal(str((endpoint.page or {})["name"]))

    def match_page(self, endpoint: _Endpoint) -> None:
        """Record the pagination scheme an endpoint matches, if any, and the schema of its items.

        A method is paginated where its config sets `paginated` to true or to a scheme's name, or, where it does not set it, where its name is `list` or starts with `list_`. A paginated method that matches no scheme, or another method that matches one, is not paginated, and both are reported."""

        wanted = endpoint.config.paginated
        where = f"{endpoint.verb} {endpoint.route}"
        expected = (
            bool(wanted) if wanted is not None else (endpoint.name == "list" or endpoint.name.startswith("list_"))
        )
        schemes = [scheme for scheme in self.schemes if not isinstance(wanted, str) or scheme.get("name") == wanted]
        matched: list[tuple[dict[str, object], _Node]] = []

        if wanted is not False and endpoint.reply.node is not None:
            matched = [
                (scheme, items) for scheme in schemes if (items := self.page_items(endpoint, scheme)) is not None
            ]

        if not matched:
            if isinstance(wanted, str):
                self.diagnose(
                    "Method/ExpectedMatchPaginationScheme",
                    "error",
                    f"The method {where} names the pagination scheme {wanted}, which its request and response do not match, so it is not paginated.",
                    location=where,
                )

            elif expected and (wanted or self.schemes):
                self.diagnose(
                    "Method/PaginatedWithoutMatchingScheme",
                    "warning",
                    f"The method {where} is paginated, as {'its `paginated` is true' if wanted else 'its name is `list` or starts with `list_`'}, but matches no pagination scheme, so it is not paginated; add a scheme it matches, or set its `paginated` to false.",
                    location=where,
                )

            return

        if not expected:
            self.diagnose(
                "Method/ExpectedNoPagination",
                "warning",
                f"The method {where} matches the pagination scheme {matched[0][0].get('name')}, but its name is not `list` and does not start with `list_`, so it is not paginated; set its `paginated` to true if it is.",
                location=where,
            )

            return

        if len(matched) > 1 and not isinstance(wanted, str):
            self.diagnose(
                "Method/MatchedMultiplePages",
                "warning",
                f"The method {where} matches the pagination schemes {', '.join(str(scheme.get('name')) for scheme, _ in matched)}, so it takes the first; set its `paginated` to one of them.",
                location=where,
            )

        scheme, items = matched[0]
        endpoint.page = scheme
        endpoint.page_items = items
        self.pages[str(scheme["name"])] = scheme
        self.check_page(endpoint, scheme, items)

    def check_page(self, endpoint: _Endpoint, scheme: dict[str, object], items: _Node) -> None:
        """Report a paginated method whose items a cursor of item IDs cannot take an ID from, or whose response says whether there is a next page with a value that is not a Boolean."""

        where = f"{endpoint.verb} {endpoint.route}"
        response = _mappings(scheme.get("response"))
        node = endpoint.reply.node

        if scheme.get("type") == "cursor_id" and not _objects(self.spec, items):
            self.diagnose(
                "Pagination/ExpectedItemsToBeObject",
                "error",
                f"The items of {where} are not objects or unions of objects, so its pages cannot take the ID of the last item to ask for the next page.",
                location=where,
            )

        for name, prop in response.items():
            role = _mapping(_ext(prop, "pagination-property"))
            field = self.child(node, name) if node is not None and not role.get("from_header") else None

            if role.get("purpose") == "has_next_page" and field is not None and _kind(self.spec, field) != "boolean":
                self.diagnose(
                    "Pagination/ExpectedHasNextPageToBeBoolean",
                    "error",
                    f"The field {name} of the response of {where} says whether there is a next page, but it is not a Boolean.",
                    location=where,
                )

    def page_items(self, endpoint: _Endpoint, scheme: dict[str, object]) -> _Node | None:
        """Return the schema of the items of an endpoint's pages under a scheme, or `None` if the endpoint does not match it."""

        location = scheme.get("param_location", "query")
        request = _mappings(scheme.get("request"))
        response = _mappings(scheme.get("response"))

        if location == "query":
            names = {
                name for param in endpoint.params if param.where == "query" for name in (param.name, *param.dotted)
            }

        else:
            body_object = self.body_object(endpoint.body)
            names = {name for name, _ in self.properties(body_object)[0]} if body_object is not None else set()

        for name, prop in request.items():
            purpose = _mapping(_ext(prop, "pagination-property")).get("purpose")

            # Every request parameter with a pagination role must exist on the endpoint; others are optional.
            if purpose and name not in names:
                return None

        node = endpoint.reply.node

        if node is None:
            return None

        if _kind(self.spec, node) == "allof":
            node = _merge_all_of(self.spec, node)

        for name, prop in response.items():
            role = _mapping(_ext(prop, "pagination-property"))

            if role.get("is_top_level_array"):
                return (
                    self.spec.node(node.schema["items"], _pointer_join(node.pointer, "items"))
                    if "items" in node.schema
                    else None
                )

        field = self.items_field(node, response)

        if field is None:
            return None

        # Every other field of the scheme with a role must be present, unless it comes from a header.
        for name, prop in response.items():
            role = _mapping(_ext(prop, "pagination-property"))

            if role.get("from_header") or role.get("purpose") in (None, "items"):
                continue

            if not self.has_path(node, name, prop):
                return None

        return field

    def items_field(self, node: _Node, response: dict[str, dict[str, object]]) -> _Node | None:
        """Return the item schema of the field a scheme marks as the items, or of its one array field."""

        for name, prop in response.items():
            role = _mapping(_ext(prop, "pagination-property"))

            if role.get("purpose") == "items" or (prop.get("type") == "array" and not role):
                field = self.child(node, name)

                # A field that several merged parts name is an `allOf` of their schemas, whose items are taken from the part its type is taken from.
                if field is not None and "items" not in field.schema and "allOf" in field.schema:
                    field = _sole_part(self.spec, field) or _constrained_part(self.spec, field, named=self.models)

                if field is None or "items" not in field.schema:
                    return None

                return self.spec.node(field.schema["items"], _pointer_join(field.pointer, "items"))

            if prop.get("type") == "object":
                inner = self.child(node, name)

                if inner is not None:
                    inner_field = self.items_field(inner, _mappings(prop.get("properties")))

                    if inner_field is not None:
                        return inner_field

        return None

    def child(self, node: _Node, name: str) -> _Node | None:
        """Return the schema of a property of an object schema."""

        if "allOf" in node.schema:
            node = _merge_all_of(self.spec, node)

        properties = _mapping(node.schema.get("properties"))

        if name not in properties:
            return None

        return self.spec.node(properties[name], _pointer_join(node.pointer, "properties", name))

    def has_path(self, node: _Node, name: str, prop: dict[str, object]) -> bool:
        """Return whether an object schema has a property, and the nested properties a scheme lists under it."""

        field = self.child(node, name)

        if field is None:
            return False

        for inner, inner_prop in _mappings(prop.get("properties")).items():
            if _mapping(_ext(inner_prop, "pagination-property")).get("purpose") and not self.has_path(
                field, inner, inner_prop
            ):
                return False

        return True

    # endregion

    # region === Shapes ===
    def describe(self, node: _Node, replaced: str | None) -> str | None:
        """Return the description of a property or parameter, or `replaced` where it replaces the schema's own, followed by what each of its enum values means and which of them are deprecated, where its schema says. A union that has no description of its own, nor of its values, is described by its first variant besides `null`."""

        notes = [*_enum_descriptions(self.spec, node), *_enum_deprecations(node.schema)]
        text = replaced or _text(node.schema.get("description"))

        unions = "oneOf" in node.schema or "anyOf" in node.schema
        variants = _variants(self.spec, node) if text is None and unions and not notes else []

        if variants:
            text = _text(variants[0].schema.get("description"))

        return "\n\n".join([text, *notes] if text else notes) or None

    def variant_name(self, node: _Node, index: int, *, union: _Node | None = None) -> str:
        """Return the name of a union variant before it is put in Pascal case, which happens once, with the names around it. The name is the variant's variant name, else its title or component name, else a generic name. Before the generic name, an object variant of `union`, a union inside a type rather than a request body, is named by the one value of the union's discriminator property it allows, or else by its one property."""

        explicit = _ext(node.schema, "variantName")

        if isinstance(explicit, str):
            return explicit

        component = _component_name(node.pointer)
        title = node.schema.get("title")
        title = title if isinstance(title, str) else None
        prefer_title = self.config.prefer_title_over_refnames

        if prefer_title is None:
            prefer_title = (self.config.edition or "2025-10-08") >= "2026-02-23"

        preferred = (title, component) if prefer_title else (component, title)

        for name in preferred:
            if name and self.names.pascal(name):
                return name

        if union is None or _kind(self.spec, node) not in ("object", "allof"):
            return self.generic_variant_name(index)

        props = dict(self.properties(node)[0])
        discriminator = _mapping(union.schema.get("discriminator")).get("propertyName")

        # An object with no name of its own is named by the value that tells it apart, or else by what it alone has, where that has a word to name it by.
        if isinstance(discriminator, str) and discriminator in props:
            values = _enum_values(props[discriminator].schema)

            if values is not None and len(values) == 1 and self.names.pascal(str(values[0])):
                return str(values[0])

        if len(props) == 1 and self.names.pascal(only := next(iter(props))):
            return only

        return self.generic_variant_name(index)

    def generic_variant_name(self, index: int) -> str:
        """Return the name of the variant at an index of a union that has no other name: `UnionMember` and the index, or `UnionVariant` and the index from the 2026-02-23 edition."""

        return f"{'UnionVariant' if (self.config.edition or '2025-10-08') >= '2026-02-23' else 'UnionMember'}{index}"

    def properties(self, node: _Node) -> tuple[list[tuple[str, _Node]], set[str]]:
        """Return the properties of an object schema with their nodes, and the names of the required ones."""

        if "allOf" in node.schema:
            node = _merge_all_of(self.spec, node)

        declared = _mapping(node.schema.get("properties"))
        properties = [
            (name, self.spec.node(prop, _pointer_join(node.pointer, "properties", name)))
            for name, prop in declared.items()
        ]
        names = set(declared)

        # A property that only a conditional subschema names may be sent too, so it is an optional property of the object.
        for schema, at in _conditional_branches(node.schema, node.pointer):
            branch = self.spec.node(schema, at)

            for name, prop in _mapping(branch.schema.get("properties")).items():
                if name not in names:
                    names.add(name)
                    properties.append((name, self.spec.node(prop, _pointer_join(branch.pointer, "properties", name))))

        required = set(_strings(node.schema.get("required")))

        # Sorted, an `id` comes first, then the required properties, then the rest, each with a `token` first and then in the collation order of their names.
        if self.config.settings.sort_schema_properties:
            properties.sort(
                key=lambda pair: (pair[0] != "id", pair[0] not in required, pair[0] != "token", _collation_key(pair[0]))
            )

        return properties, required

    def bases(self, node: _Node) -> tuple[list[_Node], _Node] | None:
        """Return the models an `allOf` schema extends, with a schema of the properties it adds, or `None` where it extends none.

        It extends the models among its parts where each is an object, and it has at most one other part, an object that is not a reference, or else properties of its own. No two of the models name one property, and what it adds names none of theirs, except to narrow one to a single value of its type, as a `type` of `const: file.deleted` narrows a string. Neither it nor they allow other properties."""

        parts = [
            self.spec.node(part, _pointer_join(node.pointer, "allOf", index))
            for index, part in enumerate(_array(node.schema.get("allOf")))
        ]
        reached = [(part, self.model_reached(part)) for part in parts]
        models = [model for _, model in reached if model is not None and model.pointer != node.pointer]
        others = [part for part, model in reached if model is None or model.pointer == node.pointer]
        own = {key: value for key, value in node.schema.items() if key != "allOf"}
        adds = "properties" in own or "required" in own

        if not models or len(others) > 1 or (others and adds):
            return None

        # The properties it adds are those of its other part, or its own beside `allOf`. A variant that an `allOf` around a union produces adds the parts beside the union, which are parts of that `allOf`.
        added = others[0] if others else self.spec.node(own, node.pointer)
        distributed = node.pointer.rsplit("/oneOf/", 1)[0] + "/allOf/"

        if others and not added.pointer.startswith((node.pointer + "/", distributed)):
            return None

        added_props, required = self.properties(added)
        inherited: dict[str, tuple[_Node, bool]] = {}

        for part in [*models, added]:
            kind = _kind(self.spec, part)

            if kind == "allof":
                kind = _kind(self.spec, _merge_all_of(self.spec, part))

            if kind != "object" or "oneOf" in part.schema or "anyOf" in part.schema:
                return None

            extra = part.schema.get("additionalProperties")

            if extra is True or isinstance(extra, dict) or _mapping(part.schema.get("patternProperties")):
                return None

        # Two models that share a property could disagree on its type, which TypeScript does not allow of two interfaces one extends.
        for model in models:
            props, needed = self.properties(model)

            if inherited.keys() & {name for name, _ in props}:
                return None

            inherited |= {name: (prop, name in needed) for name, prop in props}

        if not required <= {name for name, _ in added_props}:
            return None

        # A property it adds that a model has narrows the model's, which the class redefines.
        for name, prop in added_props:
            if name in inherited and not self.narrows(
                prop, inherited[name][0], base_required=inherited[name][1], required=name in required
            ):
                return None

        return models, added

    def repeated_unions(self, root: _Node, *, named: Container[str]) -> set[str]:
        """Return the JSON pointers of the unions that the type of a union, an array, or a map would contain more than once if written out in full, each of which contains another union. The type is written out through its variants, items, and values. It stops at an object, which has a type of its own, at a schema that `named` names, which is referred to by its name, and at a schema met again inside itself."""

        spec = self.spec
        kinds = {root.pointer: _kind(spec, root)}
        parts: dict[str, list[str]] = {}
        finished: list[str] = []
        walking = {root.pointer}
        stack = [(root.pointer, iter(self.written_parts(root, named=named)))]

        # NOTE(perf): Each schema is walked once, so the time grows with the schemas the type reaches, not with the type written out, which can double with each union inside it.
        while stack:
            pointer, pending = stack[-1]
            part = next(pending, None)

            if part is None:
                stack.pop()
                walking.discard(pointer)
                finished.append(pointer)
                continue

            if part.pointer in walking:
                continue

            parts.setdefault(pointer, []).append(part.pointer)

            if part.pointer not in kinds:
                kinds[part.pointer] = _kind(spec, part)
                walking.add(part.pointer)
                stack.append((part.pointer, iter(self.written_parts(part, named=named))))

        # The walk finishes each schema after the schemas inside it, so in reverse it meets each schema after those it is inside, and counts the times it would be written, up to two.
        times = dict.fromkeys(kinds, 0)
        times[root.pointer] = 1

        for pointer in reversed(finished):
            for part in parts.get(pointer, []):
                times[part] = min(2, times[part] + times[pointer])

        contains: dict[str, bool] = {}

        for pointer in finished:
            contains[pointer] = any(kinds[part] == "union" or contains[part] for part in parts.get(pointer, []))

        return {
            pointer for pointer, kind in kinds.items() if kind == "union" and times[pointer] > 1 and contains[pointer]
        }

    def written_parts(self, node: _Node, *, named: Container[str]) -> list[_Node]:
        """Return the schemas whose types the type of a union, an array, or a map is written with: its variants, its items, or its values, each as `written_as` takes it. One that `named` names is left out, as it is referred to by its name."""

        spec = self.spec
        kind = _kind(spec, node)

        if kind == "union":
            found = _variants(spec, node)

        elif kind == "array":
            prefix = node.schema.get("prefixItems")
            items = node.schema.get("items", {})
            found = [
                spec.node(each, _pointer_join(node.pointer, "prefixItems", str(index)))
                for index, each in enumerate(prefix if isinstance(prefix, list) else [])
            ]
            found.append(spec.node(items if isinstance(items, dict) else {}, _pointer_join(node.pointer, "items")))

        elif kind == "map":
            found = [_map_values(spec, node)]

        else:
            return []

        return [part for part in (self.written_as(each, named=named) for each in found) if part.pointer not in named]

    def written_as(self, node: _Node, *, named: Container[str]) -> _Node:
        """Return the schema whose type a schema is written as: the variant of a union of one variant besides `null`, or the part or the merged schema of an `allOf` that extends no models, in turn. A schema that `named` names is itself."""

        spec = self.spec
        seen: set[str] = set()

        while node.pointer not in named and node.pointer not in seen:
            seen.add(node.pointer)
            kind = _kind(spec, node)

            if kind == "single":
                node = _variants(spec, node)[0]

            elif kind == "allof" and self.bases(node) is None:
                sole = _sole_part(spec, node)
                merged = _merge_all_of(spec, node) if sole is None else node

                if merged is not node:
                    return merged

                node = sole or _constrained_part(spec, node, named=named)

            else:
                return node

        return node

    def model_reached(self, node: _Node) -> _Node | None:
        """Return the model a schema is, directly or as an `allOf` of the one schema beside only a title, a description, examples, or a deprecation, as a schema of a webhook's payload often is of its model, or `None` where it is none."""

        seen: set[str] = set()
        documenting = {"title", "description", "deprecated", "example", "examples", "externalDocs"}

        while node.pointer not in self.models:
            parts = _array(node.schema.get("allOf"))

            if len(parts) != 1 or node.pointer in seen or not set(node.schema) - {"allOf"} <= documenting:
                return None

            seen.add(node.pointer)
            node = self.spec.node(parts[0], _pointer_join(node.pointer, "allOf", 0))

        return node

    def narrows(self, prop: _Node, base: _Node, *, base_required: bool, required: bool) -> bool:
        """Return whether a property narrows a property of a model it extends to a single value of its type: a string, number, or Boolean the model's property allows, which it requires where the model does and which is not `null`."""

        values = _enum_values(prop.schema)
        allowed = _enum_values(base.schema)
        kind = _kind(self.spec, base)
        expected = {"string": (str,), "boolean": (bool,), "integer": (int,), "number": (int, float)}.get(kind, ())

        if values is None or len(values) != 1 or (base_required and not required):
            return False

        # A property that also allows `null` is not a single value.
        if None in _array(prop.schema.get("enum")) or prop.schema.get("nullable") or "null" in _types_of(prop.schema):
            return False

        value = values[0]

        return (
            isinstance(value, expected)
            and (kind == "boolean" or not isinstance(value, bool))
            and (allowed is None or value in allowed)
        )

    # endregion

    # region === Responses ===
    def shown_property(self, endpoint: _Endpoint, entry: dict[str, object], names: list[str]) -> str | None:
        """Return the property of a method's response that its example shows, from the properties the response has: the example's own `response_property`, else the method's `docs.response_property`, else the first property. It is `None` where the method's `docs.response_property` is `false`, the response has no property, or the response may be missing, as an unwrapped property the envelope need not have is."""

        if self.unwrap_optional(endpoint):
            return None

        configured = endpoint.config.docs.get("response_property")

        if entry.get("response_property") in names:
            return str(entry["response_property"])

        if configured is False:
            return None

        return configured if isinstance(configured, str) and configured in names else next(iter(names), None)

    def response_node(self, endpoint: _Endpoint) -> _Node | None:
        """Return the schema a method returns, after unwrapping any envelope; for a method that always streams, the schema of each event."""

        streaming = self.streaming(endpoint)

        if streaming is not None and streaming.discriminator is None:
            return streaming.event

        node = endpoint.reply.node

        if node is None:
            return None

        if endpoint.page_items is not None:
            return endpoint.page_items

        field = self.unwrap_field(endpoint)

        if field is not None:
            return dict(self.properties(node)[0])[field]

        sole = _sole_part(self.spec, node) if "allOf" in node.schema else None

        # A response that is a model with only annotations beside it, as `allOf` of one reference with an example is, is that model.
        if sole is not None and sole.pointer in self.models and node.schema.get("nullable") is not True:
            return sole

        # A response that is a union of one model, which does not allow `null`, is that model.
        if _kind(self.spec, node) == "single" and not _is_nullable(self.spec, node):
            (variant,) = _variants(self.spec, node)

            if variant.pointer in self.models:
                return variant

        return node

    def unwrap_field(self, endpoint: _Endpoint) -> str | None:
        """Return the envelope property a method's response is unwrapped from, if any. A property the method names that the response lacks, or a response with several properties `unwrap_response_fields` names, is reported and not unwrapped."""

        configured = endpoint.config.unwrap_response
        node = endpoint.reply.node
        where = f"{endpoint.verb} {endpoint.route}"

        if configured is False or node is None or endpoint.page:
            return None

        if _kind(self.spec, node) not in ("object", "allof"):
            if isinstance(configured, str):
                self.diagnose(
                    "Response/TypeNotObjectForEnvelope",
                    "error",
                    f"The method {where} unwraps its response from `{configured}`, but the response is not an object, so it is not unwrapped.",
                    location=where,
                )

            return None

        names = [name for name, _ in self.properties(node)[0]]

        if isinstance(configured, str) and configured not in names:
            self.diagnose(
                "Method/MissingEnvelopeUnwrap",
                "warning",
                f"The method {where} unwraps its response from `{configured}`, which the response lacks (it has {', '.join(f'`{name}`' for name in names) or 'no properties'}), so it is not unwrapped; set its `unwrap_response` to false if it has no envelope.",
                location=where,
            )

            return None

        fields = [configured] if isinstance(configured, str) else []

        if not isinstance(configured, str):
            single_or_allowed = len(names) == 1 or self.config.settings.unwrap_multiproperty_response_fields
            fields = [
                field for field in self.config.settings.unwrap_response_fields if field in names and single_or_allowed
            ]

        if len(fields) > 1:
            self.diagnose(
                "Method/AmbiguousEnvelopeUnwrap",
                "warning",
                f"The response of the method {where} has the properties {', '.join(f'`{field}`' for field in fields)} of `unwrap_response_fields`, so it is not unwrapped; set the method's `unwrap_response` to one of them.",
                location=where,
            )

            return None

        return fields[0] if fields else None

    def unwrap_optional(self, endpoint: _Endpoint) -> bool:
        """Return whether a method's response may lack the envelope property it is unwrapped from, which it may where the response does not require the property."""

        field = self.unwrap_field(endpoint)
        node = endpoint.reply.node

        return field is not None and node is not None and field not in self.properties(node)[1]

    def empty_statuses(self, endpoint: _Endpoint) -> list[int]:
        """Return the successful statuses, besides 204 and 205, that a method declares no body for while it declares one for another. A range such as `2XX` is left out."""

        return [int(status) for status in endpoint.reply.bodiless if status.isdigit() and status not in ("204", "205")]

    def response_kind(self, endpoint: _Endpoint) -> str:
        """Return how a method's response is parsed: `json`, `binary`, `text`, `none`, or `stream`. A method that streams only when asked is parsed as its other response."""

        streaming = self.streaming(endpoint)

        if streaming is not None and streaming.discriminator is None:
            return "stream"

        media = endpoint.reply.content_type

        if media is None or endpoint.reply.status == "204":
            return "none"

        if _is_json(media):
            return "json"

        node = endpoint.reply.node
        kind = _kind(self.spec, node) if node is not None else None

        # A range that admits JSON, such as `*/*`, is parsed as JSON where its schema is a value other than text, bytes, or anything at all.
        if media in ("*/*", "application/*") and kind not in (None, "string", "file", "unknown"):
            return "json"

        # Text of no schema, or of `{}`, is text, as OpenAPI 3.1 describes content by its media type alone.
        if media.startswith("text/") and kind in (None, "unknown"):
            return "text"

        if (
            (media.startswith("text/") or media == "*/*")
            and node is not None
            and kind == "string"
            and node.schema.get("format") != "binary"
        ):
            return "text"

        return "binary"

    def streaming(self, endpoint: _Endpoint) -> _Streaming | None:
        """Return how a method streams its response, or `None` if it does not stream in this language.

        A method streams where its config says so, or where its successful response is only a stream."""

        media = self.stream_media(endpoint)
        settings = endpoint.config.streaming

        if settings is None:
            if media is None or media[0] != endpoint.reply.content_type:
                return None

            return _Streaming(
                protocol="jsonl" if media[0] in _JSONL_MEDIA else "sse",
                discriminator=None,
                event=media[1],
                params_type_name=None,
                synthesize=False,
            )

        skip = settings.get("skip") or False

        if not self.wanted(skip=skip if isinstance(skip, (bool, list)) else False, only=None):
            return None

        model = settings.get("stream_event_model")
        event = endpoint.reply.node

        if model:
            event = self.model_node(str(model))

        elif media:
            event = media[1]

        protocol = settings.get("type") or ("jsonl" if media and media[0] in _JSONL_MEDIA else "sse")
        discriminator = settings.get("param_discriminator")
        params_type_name = settings.get("params_type_name")

        if protocol not in ("sse", "jsonl"):
            raise ValueError(f"The streaming type {protocol} of {endpoint.config.endpoint} is neither sse nor jsonl.")

        return _Streaming(
            protocol=protocol,
            discriminator=str(discriminator) if discriminator else None,
            event=event,
            params_type_name=str(params_type_name) if params_type_name else None,
            synthesize=bool(settings.get("synthesize_event_and_data_properties")),
        )

    def event_handlers(self) -> list[tuple[str, object, str, str | None]]:
        """Return the stream event handlers of the config, in the order they are checked: the kind of match, what it matches, what the stream does, and the property of an event's data that contains an error."""

        handlers: list[tuple[str, object, str, str | None]] = []

        for handler in map(_mapping, _array(self.config.streaming.get("on_event"))):
            match_type = str(handler.get("kind") or ("data" if "data_starts_with" in handler else "event"))
            match = None

            if match_type == "data":
                match = handler.get("data_starts_with")

            elif match_type == "event":
                match = handler.get("event_type")

            error_property = handler.get("error_property")
            handlers.append(
                (match_type, match, str(handler["handle"]), str(error_property) if error_property else None)
            )

        # Two handlers of one event type, or two that take every other event, contradict each other, so each such group is left out.
        counts = Counter(
            (match_type, str(match)) for match_type, match, _, _ in handlers if match_type in ("event", "fallthrough")
        )

        for (match_type, match), count in counts.items():
            if count > 1 and match_type == "fallthrough":
                self.diagnose(
                    "Streaming/DuplicateFallthroughEvents",
                    "warning",
                    f"`streaming.on_event` has {count} handlers of the kind fallthrough, so all of them are ignored.",
                    location="streaming.on_event",
                )

            elif count > 1:
                self.diagnose(
                    "Streaming/ConflictingEventTypeHandling",
                    "warning",
                    f"`streaming.on_event` has {count} handlers of the event type {match}, so all of them are ignored.",
                    location="streaming.on_event",
                )

        return [handler for handler in handlers if counts.get((handler[0], str(handler[1])), 1) == 1]

    def stream_media(self, endpoint: _Endpoint) -> tuple[str, _Node | None] | None:
        """Return the stream media type of a method's successful response and the schema of its events, if the response offers a stream."""

        # A response to HEAD has no content to stream.
        if endpoint.verb == "head":
            return None

        # YAML parses an unquoted status such as `200` as a number.
        responses = {
            str(status): response for status, response in _mapping(endpoint.operation.get("responses")).items()
        }
        status = endpoint.reply.status
        response = responses.get(status)
        content = _mapping(self.spec.resolve(response).get("content"))
        pointer = (
            str(response["$ref"])
            if isinstance(response, dict) and "$ref" in response
            else _pointer_join("#/paths", endpoint.route, endpoint.verb, "responses", status)
        )

        for key, entry in content.items():
            media = _media_type(key)

            if media == "text/event-stream" or media in _JSONL_MEDIA:
                schema = entry.get("schema") if isinstance(entry, dict) else None
                event = None

                if schema is not None:
                    event = self.spec.node(schema, _pointer_join(pointer, "content", key, "schema"))

                return media, event

        return None

    def model_node(self, path: str) -> _Node:
        """Return the schema of the model at a path of the config, such as `chat.completions.chunk`."""

        pointer = self.model_at(path)

        return self.spec.node(_pointer_get(self.spec.document, pointer), pointer)

    # endregion

    # region === Deprecations and skipped tests ===
    def deprecation(self, endpoint: _Endpoint) -> str | None:
        """Return the deprecation message of a method in this language, or `None` if it is not deprecated."""

        message = self.language_text(endpoint.config.deprecated)

        if message is None and endpoint.operation.get("deprecated"):
            message = str(_ext(endpoint.operation, "deprecation-message") or "deprecated")

        # A method that is not deprecated itself is deprecated with the nearest resource above it that is, and a method of the client with the client's resource.
        for path in [endpoint.path[:depth] for depth in range(len(endpoint.path), 0, -1)] or [()]:
            resource = self.resources.get(path)

            if message is None and resource is not None and resource.deprecated is not None:
                message = self.language_text(resource.deprecated)

        return message or None

    def skip_reason(self, endpoint: _Endpoint, *, passed: set[tuple[str, str]]) -> str | None:
        """Return why a test of a method is skipped in this language, if it is. `passed` names, by location and name, the parameters and body properties that the test passes."""

        reason = self.language_text(endpoint.config.skip_test_reason)

        if reason:
            return reason

        # A request to the operation's own server, rather than one under the base URL, does not reach the mock server, which serves the operation's path alone and not under the path of a server of its own.
        if urllib.parse.urlsplit(endpoint.server).scheme:
            return "The method sends its requests to its own server, not the mock server"

        if endpoint.server:
            return f"The method sends its requests under its own server's path {endpoint.server}, which the mock server does not serve"

        # The Python tests of a binary response mock the server themselves, so only a call that the SDK refuses skips one.
        if self.language == "python" and self.response_kind(endpoint) == "binary":
            refused = next(
                (
                    param
                    for param in endpoint.params
                    if self.sends(param, passed) and self.unserializable(endpoint, param)
                ),
                None,
            )

            if refused is None:
                return None

            return f"The {refused.where} parameter {refused.name} contains an array or object inside another, which its style cannot serialize"

        # The mock server matches a route by its path alone, so it treats a request to a route with a query part as one to the operation at that path.
        if "?" in endpoint.route:
            path = endpoint.route.split("?", 1)[0]
            served = next(
                (other for other in self.endpoints if other.route == path and other.verb == endpoint.verb), None
            )

            if served is None:
                return f"The mock server treats a request to {endpoint.route} as one to {endpoint.verb.upper()} {path}, which no method calls"

            missing = next((param for param in served.params if param.required and not self.sends(param, passed)), None)

            if missing is not None:
                return f"The mock server treats a request to {endpoint.route} as one to {path}, which requires the {missing.where} parameter {missing.name}"

            if served.body is not None and served.body.required and not self.body_sent(endpoint, passed):
                return f"The mock server treats a request to {endpoint.route} as one to {path}, which requires a body"

            endpoint = served

        if endpoint.verb == "query":
            return "The mock server does not accept the HTTP method QUERY"

        # The mock server matches a route by a regular expression made from it, and a variable whose name has a character that the expression escapes, such as `.`, is not made a capture, so no request matches the route.
        if any(re.search(r"[.*+?^$()|[\]\\]", name) for name in re.findall(r"\{([^}]*)\}", endpoint.route)):
            return f"The mock server cannot match the route {endpoint.route}, as a variable's name has a character that a regular expression escapes"

        if self.language == "typescript" and endpoint.verb in ("get", "head") and endpoint.body is not None:
            return f"The fetch of Node.js does not send a body with the HTTP method {endpoint.verb.upper()}"

        # The mock server answers with a response the operation defines, and OpenAPI 3.1 lets an operation define none.
        if not _mapping(endpoint.operation.get("responses")):
            return "The mock server cannot answer an operation that defines no responses"

        # An operation that defines a redirect and no success response is answered by the mock server with the redirect, which leads nowhere it serves, though a client follows a real one.
        codes = [str(code) for code in _mapping(endpoint.operation.get("responses"))]

        if not any(code.startswith("2") for code in codes) and any(code.startswith("3") for code in codes):
            return "The mock server answers with a redirect the operation defines, which leads nowhere it serves"

        # One that defines only errors, and no default response, is answered with one of them, which the SDK raises.
        if not any(code.startswith("2") or code == "default" for code in codes):
            return "The mock server answers with an error the operation defines, as it defines no success response"

        # The mock server requires a header parameter that OpenAPI ignores. Both SDKs send `Accept`, `Content-Type` with a body, and `Authorization` only with a credential.
        credentials = self.credentials_request(endpoint)
        sent_headers = {"accept"} | set(credentials[0] if credentials is not None else ())

        if endpoint.body is not None and endpoint.body.required:
            sent_headers.add("content-type")

        for name in self.ignored_headers.get(id(endpoint.operation), []):
            if name.lower() not in sent_headers:
                return f"The mock server requires the header {name}, which OpenAPI ignores as a parameter"

        # A test passes the example value of a required `Content-Length`, which is not the length of the body the HTTP client sends.
        if any(
            param.where == "header" and param.name.lower() == "content-length" and param.required
            for param in endpoint.params
        ):
            return "A test cannot pass the length of the body as the required header Content-Length, which the HTTP client sets"

        # The mock server stops on a path parameter that is an object and a space- or pipe-delimited query parameter that is not an array, which fails every test after it.
        for param in endpoint.params:
            kind = _kind(self.spec, param.node)
            sent = self.sends(param, passed)

            if (param.where == "path" and kind in ("object", "map", "unknown_object")) or (
                param.where == "query" and param.style in ("spaceDelimited", "pipeDelimited") and kind != "array"
            ):
                return f"The mock server cannot parse the {param.where} parameter {param.name} in its style"

            # It stops on a header parameter that is an array or an object where a request leaves it out, though it parses one that a request sends.
            if param.where == "header" and kind in ("array", "object", "map", "unknown_object") and not sent:
                return f"The mock server stops on the header parameter {param.name}, which a test leaves out, as it is an array or an object"

            value = self.example(endpoint, param.where, param.name)
            own_type = param.node.schema.get("type")
            own_type = own_type[0] if isinstance(own_type, list) and len(own_type) == 1 else own_type
            nullable = param.node.schema.get("nullable") is True

            # The mock server treats a query object in the exploded `form` or the `deepObject` style that a call leaves out as an empty object.
            if (
                param.where == "query"
                and param.media is None
                and (param.where, param.name) not in passed
                and (param.style == "deepObject" or ((param.style or "form") == "form" and param.explode is not False))
                and own_type == "object"
                and _mismatch(self.spec, param.node, [{}], shapes=self.shapes) is not None
            ):
                return f"The mock server treats the query parameter {param.name}, which a test leaves out, as an empty object, which its schema does not allow"

            # The mock server treats a query array exploded in the `spaceDelimited` or `pipeDelimited` style that a request has no item of as an array of one item with no value. A schema of its items or a `maxItems` of zero does not allow that.
            items = param.node.schema.get("items")

            if (
                param.where == "query"
                and param.media is None
                and param.style in ("spaceDelimited", "pipeDelimited")
                and param.explode is True
                and kind == "array"
                and ((param.where, param.name) not in passed or value in ([], ()))
                and (items not in (None, True, {}) or param.node.schema.get("maxItems") == 0)
            ):
                return f"The mock server treats the query parameter {param.name}, where a test sends no item of it, as an array of one item with no value, which its schema does not allow"

            # The mock server parses no value of a parameter that a test does not send, which is all that the checks below concern.
            if not sent:
                continue

            # The brackets and indices formats of the query settings send a query array as `ids[]` or `ids[0]`, which Prism does not parse as `ids`, and steady has no indices format.
            array_format = self.config.query_settings.array_format

            if (
                param.where == "query"
                and kind == "array"
                and param.style is None
                and param.explode is None
                and param.media is None
                and self.query_formats_set
                and (
                    array_format == "indices"
                    or (array_format == "brackets" and self.config.settings.mock_server != "steady")
                )
            ):
                return f"The mock server cannot parse the query array {param.name} in the {array_format} format of the query settings"

            # The mock server parses the text of a parameter as its type, so it never parses back a constant or enum value that is an array or object.
            values = (
                (_enum_values(param.node.schema) or _literal_union(self.spec, param.node) or [])
                if kind == "literal"
                else []
            )

            if any(isinstance(value, (list, dict)) for value in values):
                return f"The mock server cannot parse the {param.where} parameter {param.name} as its value, an array or object"

            if self.unserializable(endpoint, param):
                return f"The {param.where} parameter {param.name} contains an array or object inside another, which its style cannot serialize"

            # A parameter reaches the schemas that the mock server mishandles in a body too.
            if param.node.pointer in self.mock_marks["tuples"]:
                return f"The mock server applies `items: false` to the items that `prefixItems` describes, so it rejects any item of the {param.where} parameter {param.name}"

            if param.node.pointer in self.mock_marks["short"]:
                return f"The SDKs type an object of the {param.where} parameter {param.name} by its named properties, which are fewer than its `minProperties`"

            # The mock server stops on a path array of more than one item, or of any item in the `label` or `matrix` style. It parses a path or header parameter that is an array or object through a union as text, and a header array or object of its own type as that type.
            if (
                param.where == "path"
                and isinstance(value, (list, tuple))
                and (len(cast(Sized, value)) > 1 or param.style not in (None, "simple"))
                and (kind == "array" or self.refused_as_text(param, value))
            ) or (
                param.where == "header"
                and isinstance(value, (list, tuple, dict))
                and (
                    param.media is not None
                    or (kind not in ("array", "object", "map", "unknown_object") and self.refused_as_text(param, value))
                )
            ):
                return f"The mock server cannot parse the {param.where} parameter {param.name} in its style"

            # The mock server parses a parameter as an array or object only where the type of its own schema is that alone, not one reached through a union or `allOf`, and not one that may be null. It parses any other as text.
            if (
                param.where in ("query", "path")
                and param.media is None
                and isinstance(value, (list, tuple, dict))
                and (own_type != ("object" if isinstance(value, dict) else "array") or nullable)
                and self.refused_as_text(param, value)
            ):
                return f"The mock server parses the {param.where} parameter {param.name} as an array or object only where the type of its own schema is that alone"

            # The mock server compares the text of a value whose schema names no type, such as an enum of mixed types or a constant property, with each allowed value as it is, so it never matches a Boolean or a number.
            if param.where == "query" and param.media is None and param.required and value is None:
                return f"The mock server treats the empty value of the query parameter {param.name}, which stands for null, as no value"

            parsed = value

            if param.media is None and value is not None:
                parsed = _parsed_from_text(self.spec, param.node, value)

            if parsed != value and _mismatch(self.spec, param.node, [parsed], shapes=self.shapes) is not None:
                return f"The mock server parses the {param.where} parameter {param.name} as text, which its schema does not allow"

            # It converts the text of a Boolean or number to the type each variant of a `oneOf` names, so one variant may take the value and another its text.
            forms: list[object] = []
            choices: list[list[_Node]] = []

            if isinstance(value, (bool, int, float)) and param.media is None:
                forms = [value, _sent_text(value)]
                choices = [
                    [
                        self.spec.node(variant_schema, _pointer_join(part.pointer, "oneOf", index))
                        for index, variant_schema in enumerate(_array(part.schema.get("oneOf")))
                    ]
                    for part in _parts(self.spec, param.node)
                ]

            if any(
                sum(
                    any(_mismatch(self.spec, variant, [form], shapes=self.shapes) is None for form in forms)
                    for variant in variants
                )
                > 1
                for variants in choices
            ):
                return f"The mock server parses the {param.where} parameter {param.name} as text, which more than one variant of its `oneOf` takes"

            # The mock server parses an object exploded into a query in the `form` style by its named properties alone, so the object it parses back may break the schema where the test's value has other properties.
            declared = _mapping(_merge_all_of(self.spec, param.node).schema.get("properties"))

            if (
                param.where == "query"
                and param.media is None
                and (param.style or "form") == "form"
                and param.explode is not False
                and isinstance(value, dict)
                and any(key not in declared for key in value)
                and _mismatch(
                    self.spec, param.node, [{key: value[key] for key in value if key in declared}], shapes=self.shapes
                )
                is not None
            ):
                return f"The mock server parses the query parameter {param.name} by its named properties alone, which do not match its schema"

        if (reason := self.mock_rejects_body(endpoint, passed=passed)) is not None:
            return reason

        if (label := self.contradicted(endpoint)) is not None:
            return f"The types in the schema of the {label} contradict each other"

        # The mock server finds a response of a media range, such as `*/*`, only for a request that accepts that range, and a method that parses JSON accepts `application/json`.
        reply_type = endpoint.reply.content_type or ""

        if "*" in reply_type and self.response_kind(endpoint) == "json":
            return f"The mock server does not answer a request for application/json with a response of the media range {reply_type}"

        # The mock server has no way to produce bytes of a media type that has no schema, such as `application/octet-stream: {}`. The Python tests of a binary response mock it themselves.
        if (
            self.language == "typescript"
            and self.response_kind(endpoint) == "binary"
            and (endpoint.reply.node is None or _kind(self.spec, endpoint.reply.node) == "unknown")
        ):
            return f"The mock server cannot produce a response of {reply_type} that has no schema"

        # A reference that points nowhere stops the mock server when it loads the schema.
        schemas = [param.node for param in endpoint.params] + [endpoint.reply.node]

        if endpoint.body is not None:
            schemas.append(endpoint.body.declared or endpoint.body.node)

        if any(node is not None and node.pointer in self.mock_marks["dangling"] for node in schemas):
            return "The mock server cannot load a schema of the method, which has a reference that points nowhere"

        if (name := self.mock_requires_read_only(endpoint, passed=passed)) is not None:
            return f"The mock server requires the read-only property {name}, which a request leaves out"

        return None if self.mock_accepts(endpoint, passed=passed) else "The mock server cannot accept these credentials"

    # endregion

    # region === Bodies and what is sent ===
    def body_object(self, body: _Body | None) -> _Node | None:
        """Return the object schema whose properties a method takes as its arguments: the schema of its body, or the one variant of a union of one variant besides `null`. It is `None` where the method has no body, sends its body as raw bytes, or has a body that is not an object, such as an `allOf` that merges into a union."""

        if body is None or body.content_type == "application/octet-stream":
            return None

        node = body.node

        if _kind(self.spec, node) == "single" and _kind(self.spec, _variants(self.spec, node)[0]) in (
            "object",
            "allof",
        ):
            node = _variants(self.spec, node)[0]

        kind = _kind(self.spec, node)

        if kind == "allof" and "oneOf" in _merge_all_of(self.spec, node).schema:
            return None

        return node if kind in ("object", "allof") else None

    def body_variants(self, endpoint: _Endpoint) -> list[tuple[str, _Node]] | None:
        """Return the variants of a method's body that is a union of objects, each with the name of its parameters type, as a call passes the properties of one of them. It is `None` for any other body, for raw bytes, and where the config names the body as one argument.

        An `allOf` that merges into a union is that union, of each variant merged with the other parts. A variant that is itself a union contributes its own variants in its place. A file cannot be sent in a JSON body, so a variant of a file is left out of one. A variant is named after its model, its own name, the name of the union it alone is left in, or `Variant` and its place."""

        if id(endpoint) not in self.variants_by_endpoint:
            self.variants_by_endpoint[id(endpoint)] = self.union_variants(endpoint)

        return self.variants_by_endpoint[id(endpoint)]

    def union_variants(self, endpoint: _Endpoint) -> list[tuple[str, _Node]] | None:
        """Return the variants of a method's body as `body_variants` returns them, without keeping them."""

        body = endpoint.body

        if (
            body is None
            or body.content_type == "application/octet-stream"
            or endpoint.config.body_param_name is not None
        ):
            return None

        root = _merge_all_of(self.spec, body.node) if _kind(self.spec, body.node) == "allof" else body.node

        if _kind(self.spec, root) != "union":
            return None

        json = _is_json(body.content_type)
        leaves: list[tuple[_Node, str | None]] = []
        stack: list[tuple[_Node, str | None]] = [(root, None)]
        seen: set[str] = set()

        # The unions are followed depth first, so that the variants keep the order of the OpenAPI document. A union that contains itself is not followed into itself.
        while stack:
            node, alone = stack.pop()
            kind = _kind(self.spec, node)

            if kind == "union" and node.pointer not in seen:
                seen.add(node.pointer)
                inner = [
                    variant
                    for variant in _variants(self.spec, node)
                    if not (json and _kind(self.spec, variant) == "file")
                ]
                name = self.own_variant_name(node) if node is not root else None
                stack += [(variant, name if len(inner) == 1 else None) for variant in reversed(inner)]

            elif not (json and kind == "file"):
                leaves.append((node, alone))

        if not leaves or not all(
            _kind(self.spec, variant) == "object"
            or (_kind(self.spec, variant) == "allof" and "oneOf" not in _merge_all_of(self.spec, variant).schema)
            for variant, _ in leaves
        ):
            return None

        named_variants: list[tuple[str, _Node]] = []
        taken: set[str] = set()

        for index, (variant, alone) in enumerate(leaves):
            name = self.own_variant_name(variant) or alone or f"Variant{index}"

            # Two variants of one name, such as two that refer to one schema, are told apart by their index.
            name = name if name not in taken else f"{name}{index}"
            taken.add(name)
            named_variants.append((name, variant))

        return named_variants

    def example_variant(self, endpoint: _Endpoint, variants: list[tuple[str, _Node]]) -> tuple[str, _Node]:
        """Return the variant of a union body, of `variants`, that a test or example of a single call passes: the first for which a value the body allows can be made, or else the first."""

        return next(
            ((name, node) for name, node in variants if self.unmade(endpoint, variant=node) is None), variants[0]
        )

    def own_variant_name(self, node: _Node) -> str | None:
        """Return the name of a variant of a body that is a union: the name of its model, or else its variant name, title, or component name, or `None` where it has none of them."""

        entry = self.models.get(node.pointer)

        if entry is not None:
            return self.names.model(self.model_name(entry))

        name = self.variant_name(node, 0)
        cased = self.names.pascal(name)

        return cased if cased and name != self.generic_variant_name(0) else None

    def filled(self, endpoint: _Endpoint, optional: list[str], *, variant: _Node | None = None) -> list[str]:
        """Return the method's optional body properties, of those `optional` names, that a call with only its required arguments sends too: those the example of the body has, as its `minProperties`, `dependentRequired`, and conditional subschemas need. `variant` is the variant of a union body the call passes."""

        node = variant or self.body_object(endpoint.body)

        if node is None:
            return []

        example = self.sample_object(node, depth=0, variant=0)

        return [prop for prop in optional if prop in example]

    def sends(self, param: _Param, passed: set[tuple[str, str]]) -> bool:
        """Return whether a test that passes the parameters `passed` names sends a value of a parameter: one it passes, or one that a client option or the parameter's default fills."""

        return (
            (param.where, param.name) in passed
            or self.filled_by_client(param.where, param.name) is not None
            or self.default_value(param.node)[0]
        )

    def body_sent(self, endpoint: _Endpoint, passed: set[tuple[str, str]]) -> bool:
        """Return whether a test that passes what `passed` names sends a body: where the operation requires one, or the test passes the body or a property of it."""

        body = endpoint.body

        return body is not None and (body.required or any(where in ("body", "whole") for where, _ in passed))

    def sent_fields(self, endpoint: _Endpoint, passed: set[tuple[str, str]]) -> list[str]:
        """Return the properties of a method's object body that a test that passes what `passed` names sends: the required ones that are not read-only, the optional ones that `filled` adds, and those it passes."""

        if endpoint.body is None or not self.body_sent(endpoint, passed):
            return []

        props, required = self.properties(self.body_object(endpoint.body) or endpoint.body.node)
        optional = [name for name, _ in props if name not in required]
        added = set(self.filled(endpoint, optional))

        return [
            name
            for name, child in props
            if (name in required and not child.schema.get("readOnly")) or name in added or ("body", name) in passed
        ]

    # endregion

    # region === Untestable values ===
    # region --- Values not made or sent ---
    def unmade(self, endpoint: _Endpoint, *, variant: _Node | None = None) -> str | None:
        """Return why a value made for a parameter or the body of a method, as its tests and README pass one, does not match its schema, where one does not, as the schema allows no value that Pristine SDK makes. With `variant`, a variant of a union body, the body's value is made from that variant, as a test of its overload passes it, and still matches the whole body, as a `oneOf` needs."""

        candidates = [
            (param.node, self.allowed(param.node, param.example), param.name, param.node) for param in endpoint.params
        ]
        body = endpoint.body

        if body is not None:
            candidates.append(
                (body.node, self.allowed(variant or body.node, body.example), "body", variant or body.node)
            )

        # A file is checked as the string that a schema of raw binary types.
        for node, value, name, made_from in candidates:
            sampled = self.sample(made_from, name) if value is None else value
            made = _files_as_text(sampled)
            reason = _mismatch(self.spec, node, [made], shapes=self.shapes) or _strict_mismatch(
                self.spec, node, made, shapes=self.shapes
            )

            if reason is not None:
                return f"{name}: {reason}"

        return None

    def unserializable(self, endpoint: _Endpoint, param: _Param) -> bool:
        """Return whether the value made for a parameter contains an array or object inside another, which its style, unlike `deepObject` or JSON content, cannot serialize, so that both SDKs refuse the call."""

        style = self.param_style(param)

        if style is None or style[0] in ("deepObject", "json"):
            return False

        value = self.example(endpoint, param.where, param.name)
        inner: Iterable[object] = ()

        if isinstance(value, dict):
            inner = cast(dict[str, object], value).values()

        elif isinstance(value, (list, tuple)):
            inner = cast(list[object], value)

        return any(isinstance(item, (dict, list, tuple)) for item in inner)

    def sendable(self, endpoint: _Endpoint) -> bool:
        """Return whether a call of a method with the values made for it matches its schemas and is one the SDKs can send."""

        return self.unmade(endpoint) is None and not any(
            self.unserializable(endpoint, param) for param in endpoint.params
        )

    def contradicted(self, endpoint: _Endpoint) -> str | None:
        """Return which of a method's response, body, and parameters has a schema whose types contradict each other, as in an `allOf` of an object and a number, so that it allows no value, where one does."""

        nodes = [("response", endpoint.reply.node), ("body", endpoint.body.node if endpoint.body else None)]
        nodes += [(f"parameter {param.name}", param.node) for param in endpoint.params]

        for label, node in nodes:
            if node is not None and _allowed_types(self.spec, node) == frozenset():
                return label

        return None

    # endregion

    # region --- Mock server refusals ---
    def refused_as_text(self, param: _Param, value: list[object] | tuple[object, ...] | dict[str, object]) -> bool:
        """Return whether the mock server refuses an array or object value of a parameter that it parses from text, as it does where the parameter's own schema does not name that type alone.

        It parses a query parameter that a request repeats as an array of its texts, a path parameter whose text has a comma as an array of the texts between commas, and any other as one text. It parses a text as the number or Boolean the text spells where the schema allows that instead."""

        style = param.style or ("form" if param.where in ("query", "cookie") else "simple")

        # The mock server finds no value of an object in the `deepObject` style that its own schema does not type, which matters only where the parameter is required.
        if style == "deepObject":
            return param.required

        # It parses a parameter in another style by the type its schema names, which is not the value's.
        if style not in ("form", "simple"):
            return True

        explode = param.explode if param.explode is not None else style == "form"

        # The SDKs join the items of an array, and the keys and values of an object, by commas, and an exploded object's key and value by `=`.
        if isinstance(value, dict):
            parts = (
                [f"{key}={_sent_text(item)}" for key, item in value.items()]
                if explode
                else [text for key, item in value.items() for text in (key, _sent_text(item))]
            )

        else:
            parts = [_sent_text(item) for item in value]

        # An exploded query has a pair for each item, and one named after each property of an object, so the mock server finds no value of the parameter for an object or an empty array.
        if param.where == "query" and explode and (isinstance(value, dict) or not parts):
            return param.required

        text = ",".join(parts)

        if param.where == "query" and explode and len(parts) > 1:
            parsed: str | list[str] = parts

        elif param.where == "path" and "," in text:
            parsed = text.split(",")

        else:
            parsed = text

        return all(
            _mismatch(self.spec, param.node, [candidate], shapes=self.shapes) is not None
            for candidate in (parsed, _spelled(parsed))
        )

    def mock_rejects_body(self, endpoint: _Endpoint, *, passed: set[tuple[str, str]]) -> str | None:
        """Return why the mock server rejects the body that a test of a method sends, if it does. `passed` names, by location and name, the parameters and body properties that the test passes.

        The mock server takes a body only of a media type the operation lists. It parses a body as JSON only where it is sent as `application/json` or a type ending in `+json`, as a form only as `multipart/form-data` or `application/x-www-form-urlencoded`, and else as text. It takes a body JavaScript treats as false, such as `0`, for no body.

        It parses each field of a form as text unless a URL-encoded form sets the field's style. So it rejects a list or object whose JSON text the field's schema does not allow. It takes an empty URL-encoded form for no body, and applies `items` to every item of an array, even one that `prefixItems` describes."""

        body = endpoint.body

        if body is None or not self.body_sent(endpoint, passed):
            return None

        sent = body.content_type
        declared = body.declared or body.node
        kind = _kind(self.spec, declared)
        form = sent in ("multipart/form-data", "application/x-www-form-urlencoded")
        sent_type, _, sent_subtype = sent.partition("/")

        if body.declared_types and not any(
            declared_type.partition("/")[0] in ("*", sent_type)
            and declared_type.partition("/")[2] in ("*", sent_subtype)
            for declared_type in body.declared_types
        ):
            return f"The method sends its body as {sent}, which the mock server does not take for {', '.join(body.declared_types)}"

        values = None

        if kind == "literal":
            values = _enum_values(declared.schema)

            if values is None:
                values = _literal_union(self.spec, declared)

        textual = kind in ("string", "file", "unknown") or (
            bool(values) and all(isinstance(value, str) for value in values or [])
        )
        as_json = sent == "application/json" or (sent.startswith("application/") and sent.endswith("+json"))

        if not as_json and not form and not textual:
            return f"The mock server parses a body of {sent} as text, which the body's schema does not allow"

        # A form whose schema is not an object is content the caller provides, which a test does not send as a form.
        if form and _kind(self.spec, body.node) == "file":
            return f"The method takes a body of {sent} as bytes the caller provides, which the mock server parses as a form"

        # The mock server takes a body of a value JavaScript treats as false, such as `0`, for no body.
        value = body.example if body.example is not None else self.sample(body.node, "body")

        if body.required and (value is None or value == "" or (isinstance(value, (int, float)) and not value)):
            return "The mock server takes a body of zero, false, null, or empty text for no body, which the operation requires"

        # An object body has only the properties that the test sends, so only those can reach a schema the mock server mishandles or the SDKs cannot fill.
        node = self.body_object(body)
        props, _ = self.properties(node or body.node)
        fields = self.sent_fields(endpoint, passed)
        reached = [child.pointer for name, child in props if name in fields] if node is not None else [declared.pointer]

        # The SDKs type an object by the properties its schema names, so a body cannot have the others that the `minProperties` of an object, or of a part of its `allOf`, needs.
        applied = [node.schema, *_applied(self.spec, node)] if node is not None else []
        counts = [_count(schema, "minProperties") for schema in applied]
        sendable = sum(not child.schema.get("readOnly") for _, child in props)

        if max((count or 0 for count in counts), default=0) > sendable or any(
            at in self.mock_marks["short"] for at in reached
        ):
            return (
                "The SDKs type an object of the body by its named properties, which are fewer than its `minProperties`"
            )

        if any(at in self.mock_marks["tuples"] for at in reached):
            return "The mock server applies `items: false` to the items that `prefixItems` describes, so it rejects any item of them"

        if not form:
            return None

        # A URL-encoded form serializes a field in its style where it has one, which the mock server parses back where the field contains no array or object inside it. An empty array or object serialized in the `deepObject` style or exploded is not a pair at all.
        paired = []
        children = dict(props)

        for name in fields:
            value = self.example(endpoint, "body", name)
            style, explode, _ = body.encodings.get(name, ("text", False, False))
            styled = sent == "application/x-www-form-urlencoded" and style not in ("json", "text")
            inner: Iterable[object] = ()

            if isinstance(value, dict):
                inner = cast(dict[str, object], value).values()

            elif isinstance(value, (list, tuple)):
                inner = cast(list[object], value)

            is_flat = not any(isinstance(item, (list, tuple, dict)) for item in inner)
            text = msgspec.json.encode(value, enc_hook=repr).decode()

            if (
                isinstance(value, (list, tuple, dict))
                and not (styled and is_flat)
                and _mismatch(self.spec, children[name], [text], shapes={}) is not None
            ):
                return f"The mock server parses each field of a form as text, so it rejects the field {name}, which is a list or an object"

            if not (styled and (style == "deepObject" or explode) and value in ({}, [], ())):
                paired.append(name)

        if sent == "application/x-www-form-urlencoded" and body.required and not paired:
            return "The mock server takes an empty form for no body, which the operation requires"

        return None

    @functools.cached_property
    def mock_marks(self) -> dict[str, set[str]]:
        """The JSON pointers of the objects in the document that reach marked schemas, through what they contain and what their references point to. Under `dangling` are those that reach a reference that points nowhere. Under `tuples` are those that reach an array schema that closes with `items: false` after its `prefixItems`. Under `short` are those that reach an object schema whose `minProperties` is more than the properties it names that a request can send."""

        document = self.spec.document
        parents: dict[str, list[str]] = {}
        marked: dict[str, list[str]] = {"dangling": [], "tuples": [], "short": []}
        stack: list[tuple[object, str, str | None]] = [(document, "#", None)]

        while stack:
            item, at, member = stack.pop()

            if isinstance(item, list):
                children = [(_pointer_join(at, index), value, None) for index, value in enumerate(item)]

            # Data, such as examples and defaults, is not a schema, and the document the mock server loads leaves out each value of data with a reference inside it, so nothing inside data is marked.
            elif isinstance(item, dict):
                # The keywords beside a `$ref` that Pristine SDK does not recognize are left out of that document, so nothing inside them is marked.
                ignored = _ignored_beside(item, at, member=member, siblings_apply=self.spec.siblings_apply)
                item = {key: value for key, value in item.items() if key not in ignored}

                ref = item.get("$ref")
                data = _data_keys(item, at, member=member)
                within = _names_key(at, member=member)
                children = [(_pointer_join(at, key), value, within) for key, value in item.items() if key not in data]

                if isinstance(ref, str):
                    try:
                        target = self.spec.referenced(ref, at)
                        _pointer_get(document, target)

                    except _SpecError:
                        marked["dangling"].append(at)

                    else:
                        parents.setdefault(target, []).append(at)

                if isinstance(item.get("prefixItems"), list) and item.get("items") is False:
                    marked["tuples"].append(at)

                if _short(item):
                    marked["short"].append(at)

            else:
                continue

            for child, value, within in children:
                if isinstance(value, (dict, list)):
                    parents.setdefault(child, []).append(at)
                    stack.append((value, child, within))

        reached: dict[str, set[str]] = {}

        for name, starts in marked.items():
            marks = set(starts)
            pending = list(starts)

            while pending:
                for parent in parents.get(pending.pop(), []):
                    if parent not in marks:
                        marks.add(parent)
                        pending.append(parent)

            reached[name] = marks

        return reached

    def mock_requires_read_only(self, endpoint: _Endpoint, *, passed: set[tuple[str, str]]) -> str | None:
        """Return the name of a required read-only property that the mock server requires of the request a test of a method sends, if there is one. `passed` names, by location and name, the parameters and body properties that the test passes.

        A test sends the values `example` makes, which leave out every read-only property. The mock server stops requiring such properties only in the body, in the properties of the body and of the objects in them, and in the items of an array that is the body or one of those properties. It stops in the parts of an `allOf` of any of them too.

        A value of a `oneOf` or `anyOf` that no variant matches, or that more than one variant of a `oneOf` matches, is checked against the variant that `passed_variant` returns, where there is one, and else against each variant."""

        # Each schema is walked with the value the test sends there, at most once for each level and value, so the values are kept until the walk ends. The level is 2 where the mock server leaves out its read-only properties and those of its items, 1 where it leaves out only its own, as for the items of an array, and 0 where it leaves out none.
        body = endpoint.body
        sent: list[tuple[_Node, int, object]] = [
            (param.node, 0, self.example(endpoint, param.where, param.name))
            for param in endpoint.params
            if self.sends(param, passed)
        ]

        if body is not None and self.body_sent(endpoint, passed):
            value = (
                self.example(endpoint, "whole", "body")
                if self.body_object(body) is None
                else {name: self.example(endpoint, "body", name) for name in self.sent_fields(endpoint, passed)}
            )
            sent.append((body.node, 2, value))

        stack = list(sent)
        seen: set[tuple[str, int, int]] = set()

        while stack:
            node, level, value = stack.pop()

            if (node.pointer, level, id(value)) in seen:
                continue

            seen.add((node.pointer, level, id(value)))
            schema = node.schema
            provided = cast(dict[str, object], value) if isinstance(value, dict) else {}
            props, required = self.properties(node) if provided else ([], set[str]())

            if level == 0:
                for name, prop in props:
                    if name in required and prop.schema.get("readOnly") is True and name not in provided:
                        return name

            prop_names = {name for name, _ in props}
            stack += [(prop, 2 if level else 0, provided[name]) for name, prop in props if name in provided]

            # A property the schema does not name has the schema of each pattern its name matches, or else that of `additionalProperties`.
            patterns = _mapping(schema.get("patternProperties"))
            additional = schema.get("additionalProperties")

            for name, item in provided.items():
                if name in prop_names:
                    continue

                matched = [
                    (child, _pointer_join(node.pointer, "patternProperties", pattern))
                    for pattern, child in patterns.items()
                    if (compiled := _python_pattern(pattern)) is None or compiled.search(name)
                ]
                matched = matched or [(additional, _pointer_join(node.pointer, "additionalProperties"))]
                stack += [(self.spec.node(child, at), 0, item) for child, at in matched if isinstance(child, dict)]

            # Each item has the schema of its place in `prefixItems`, or in a list that an earlier draft of JSON Schema has as `items`, and the mock server applies a schema of `items` to every item.
            items = schema.get("items")
            value_items = (
                list(cast(list[object] | tuple[object, ...], value)) if isinstance(value, (list, tuple)) else []
            )
            place = "items" if isinstance(items, list) else "prefixItems"
            prefix = _array(schema.get(place))
            stack += [
                (self.spec.node(child, _pointer_join(node.pointer, place, index)), 0, item)
                for index, (child, item) in enumerate(zip(prefix, value_items, strict=False))
                if isinstance(child, dict)
            ]

            if isinstance(items, dict):
                at = _pointer_join(node.pointer, "items")
                stack += [(self.spec.node(items, at), 1 if level == 2 else 0, item) for item in value_items]

            # A part of an `allOf` is treated as the schema it is a part of.
            stack += [
                (self.spec.node(child, _pointer_join(node.pointer, "allOf", index)), level, value)
                for index, child in enumerate(_array(schema.get("allOf")))
                if isinstance(child, dict)
            ]

            # The mock server checks a value of a `oneOf` or `anyOf` against each variant whole, so the value passes where a variant matches it, and for a `oneOf` only one. A value that does not pass is checked against the variant a call passes it as, or else against each variant.
            for key in ("oneOf", "anyOf"):
                variants = _branches(self.spec, node, key)
                matched = sum(
                    _mismatch(self.spec, variant, [value], shapes={}) is None
                    for variant in _candidates(self.spec, node, variants=variants, value=value)
                )

                if matched == 1 or (key == "anyOf" and matched):
                    continue

                chosen = self.passed_variant(node, variants, value)
                followed = [chosen] if chosen is not None else variants
                stack += [(variant, 0, value) for variant in followed]

        return None

    # endregion

    # region --- Mock server answers ---
    def mock_streams(self, endpoint: _Endpoint) -> bool:
        """Return whether the mock server can answer a method whose response streams. It sends such a response as text, which it makes only from a string."""

        node = endpoint.reply.node

        if node is None:
            return True

        kind = _kind(self.spec, node)
        values = (_enum_values(node.schema) or _literal_union(self.spec, node) or []) if kind == "literal" else []

        return kind in ("string", "file") or (bool(values) and all(isinstance(value, str) for value in values))

    def mock_answers_invalid(self, endpoint: _Endpoint) -> bool:
        """Return whether the mock server may answer a method with a body that its schema does not allow.

        It answers with the example of the response where it has one and the document it loads keeps it, and otherwise makes the body from the schema, as `_MockBody` makes it.

        Where that body is not known, it is judged by what the mock server may make. It takes the values the document has in the schema, which the schema may not allow. Where it meets a schema inside itself, it puts an empty object, an empty array, or nothing there, which such a schema may not allow. Where a `$ref` has keywords beside it that change the schema, it interprets them otherwise than OpenAPI does."""

        reply = endpoint.reply

        if reply.node is None or not _is_json(reply.content_type or ""):
            return False

        # The document the mock server loads leaves out an example with an object inside that it treats as a reference, so it answers otherwise.
        if reply.has_example and _mock_follows(reply.example):
            return True

        # An example with a value that JSON does not have is not one the SDK can receive.
        try:
            answer = (
                _mock_json(reply.example)
                if reply.has_example
                else _MockBody(self.spec, self.served_document).answer(reply.at or reply.node.pointer)
            )

        except _MockUnknownError:
            if reply.has_example:
                return True

        else:
            return _python_rejects(self.spec, reply.node, answer)

        # The mock server follows every part of a schema's `allOf` and the first variant of its `oneOf` or `anyOf`, or else takes the value `_mock_taken` returns. Where it takes none, it follows every property, the extra properties, and the items.
        edges: dict[str, list[_Node]] = {}
        nodes: dict[str, _Node] = {}
        stack = [reply.node]
        values = {reply.node.pointer: reply.node}

        # The SDK parses the value the mock server puts for a union by the whole union, so the value of its first variant is parsed by the outermost union that variant is first in.
        unions: dict[str, _Node] = {}

        while stack:
            node = stack.pop()

            if node.pointer in nodes:
                continue

            nodes[node.pointer] = node
            schema = node.schema
            answers: list[tuple[object, str]] = []

            composite = any(_array(schema.get(key)) for key in ("allOf", "oneOf", "anyOf"))
            taken = [] if composite else _mock_taken(schema)

            if taken and _python_rejects(self.spec, unions.get(node.pointer, node), taken[0]):
                return True

            # Of an `allOf` of values that are neither objects nor arrays, it keeps the value of the last part, which the whole may not allow, such as a string without the format of an earlier part. The SDK checks it by the one type the parts allow, and by the first `format` they name.
            allowed = _allowed_types(self.spec, node) if not taken and _array(schema.get("allOf")) else None

            if allowed is not None and not allowed & {"object", "array"}:
                made = _mock_scalar(self.spec, node)
                parts = _applied(self.spec, node)
                string_format = next((part["format"] for part in (schema, *parts) if "format" in part), None)
                json_types = sorted(allowed - {"null", "integer"} if "number" in allowed else allowed - {"null"})
                has_literal = any("enum" in part or "const" in part for part in (schema, *parts))
                typed = None

                # A part's enum or constant is a literal type in the SDK, which takes no other value.
                if len(json_types) == 1 and not has_literal:
                    typed_schema: dict[str, object] = {"type": json_types[0]}

                    if string_format is not None:
                        typed_schema["format"] = string_format

                    typed = _Node(schema=typed_schema, pointer=node.pointer)

                if made is not None:
                    if typed is not None:
                        rejected = _python_rejects(self.spec, typed, made)

                    else:
                        rejected = _mismatch(self.spec, node, [made], shapes=self.shapes) is not None

                    if rejected:
                        return True

            sampled = not taken

            if sampled:
                answers += [
                    (child, _pointer_join(node.pointer, "allOf", index))
                    for index, child in enumerate(_array(schema.get("allOf")))
                ]
                first = next((key for key in ("oneOf", "anyOf") if _array(schema.get(key))), None)

                if first is not None:
                    answers.append((_array(schema[first])[0], _pointer_join(node.pointer, first, 0)))
                    variant = self.spec.node(_array(schema[first])[0], _pointer_join(node.pointer, first, 0))
                    unions.setdefault(variant.pointer, unions.get(node.pointer, node))

                    # The mock server leaves out the properties beside the union, so it breaks a union that requires one its first variant does not name.
                    if set(_strings(schema.get("required"))) - {name for name, _ in self.properties(variant)[0]}:
                        return True

                else:
                    filled = [
                        (child, _pointer_join(node.pointer, "properties", name))
                        for name, child in _mapping(schema.get("properties")).items()
                    ]
                    filled += [
                        (schema[key], _pointer_join(node.pointer, key))
                        for key in ("additionalProperties", "items", "contains")
                        if isinstance(schema.get(key), dict)
                    ]

                    # An earlier draft of JSON Schema has the items of a tuple as a list.
                    if isinstance(schema.get("items"), list):
                        filled += [
                            (child, _pointer_join(node.pointer, "items", index))
                            for index, child in enumerate(cast(list[object], schema["items"]))
                        ]

                    answers += filled
                    values |= {
                        child_node.pointer: child_node
                        for child_node in (self.spec.node(child, at) for child, at in filled if isinstance(child, dict))
                    }

            # The mock server treats the keywords beside a `$ref` as replacing those of the schema it points to, where OpenAPI 3.1 applies both and OpenAPI 3.0 ignores them.
            for child, at in answers:
                child_schema = cast("dict[str, object]", child) if isinstance(child, dict) else {}
                ref = child_schema.get("$ref")
                beside = set(child_schema) - {"$ref"} - set(_NOT_CONSTRAINING)

                if beside and isinstance(ref, str):
                    try:
                        target = _pointer_get(self.spec.document, self.spec.referenced(ref, at))

                    except _SpecError:
                        continue

                    if not self.spec.siblings_apply or (isinstance(target, dict) and beside & set(target)):
                        return True

            edges[node.pointer] = [self.spec.node(child, at) for child, at in answers if isinstance(child, dict)]
            stack += edges[node.pointer]

        # A property that several parts of an object name keeps the value the last of them makes, which the schema the SDK types it by may not allow, such as a string where a variant allows one constant.
        # NOTE(perf): Each place the mock server puts a value is visited once, through the parts and first variants it makes there, so the work grows with the answer it makes.
        for place in values.values():
            for places, typed in _mock_fields(self.spec, place).values():
                made = _mock_scalar(self.spec, places[-1]) if len(places) > 1 else None

                if made is not None and not isinstance(made, (dict, list)) and _python_rejects(self.spec, typed, made):
                    return True

        return any(_stub_invalid(nodes[pointer].schema) for pointer in _cyclic(edges))

    # endregion

    # endregion

    # region === Mock server credential checks ===
    def credentials_request(self, endpoint: _Endpoint) -> tuple[dict[str, str], dict[str, str]] | None:
        """Return the headers, by their names in lowercase, and the query that the credentials of the SDK's test client add to a request of a method, or `None` where the client fetches a token from the mock server, which makes them unknown."""

        # The SDK sends the credentials of the schemes the method may send, in the order the SDKs add them.
        allowed = self.endpoint_security(endpoint)

        if allowed is None:
            return self.mock_request

        return self.test_request(
            sorted(
                (name for name in allowed if name in self.mock_credentials),
                key=lambda name: self.mock_credentials[name][0],
            )
        )

    def mock_accepts(self, endpoint: _Endpoint, *, passed: set[tuple[str, str]]) -> bool:
        """Return whether the mock server accepts the credentials the SDK's test client sends to a method. `passed` names, by location and name, the parameters that a test of the method passes."""

        # A token the SDK fetches from the mock server makes the result unknown, whatever the method's requirements.
        request = self.credentials_request(endpoint)

        if request is None:
            return False

        # The mock server loads the SDK's `openapi.yaml`, the document with the config's transforms: its requirements and schemes, not the config's. It applies an operation's own requirements only where they are a list, and checks nothing where there is no requirement.
        own = endpoint.operation.get("security")
        stated = own if isinstance(own, list) else self.transformed.get("security")
        requirements = [list(_mapping(requirement)) for requirement in _array(stated)] if stated is not None else []

        if not requirements or self.mock_schemes is None:
            return True

        # The mock server leaves out of a requirement each scheme its document does not define, or defines with a type it does not know, so that a requirement may become empty.
        schemes = self.mock_schemes
        known = ("apiKey", "http", "oauth2", "openIdConnect", "mutualTLS")
        requirements = [
            [schemes[name] for name in requirement if name in schemes and schemes[name].get("type") in known]
            for requirement in requirements
        ]

        # The method's resources' default headers, then its header and query parameters, replace the credentials. One test passes the parameters `passed` names, with their examples, and for one it leaves out the SDK sends the value of the client option that fills it, else its default. Another test passes every parameter.
        static = {name.lower(): value for name, value in self.resource_headers(endpoint.path)}
        calls: tuple[list[tuple[str, str, object]], list[tuple[str, str, object]]] = ([], [])

        for param in endpoint.params:
            if param.where not in ("header", "query"):
                continue

            example = self.example(endpoint, param.where, param.name)
            calls[1].append((param.where, param.name, example))

            if (param.where, param.name) in passed:
                calls[0].append((param.where, param.name, example))

            elif (option := self.filled_by_client(param.where, param.name)) is not None:
                calls[0].append((param.where, param.name, self.mock_options[option]))

            elif (default := self.default_value(param.node))[0]:
                calls[0].append((param.where, param.name, default[1]))

        for call in calls:
            # The SDKs leave out a parameter whose value is null.
            sent = [(where, name, _sent_text(value)) for where, name, value in call if value is not None]
            headers = request[0] | static | {name.lower(): value for where, name, value in sent if where == "header"}
            query = request[1] | {name: value for where, name, value in sent if where == "query"}

            # An empty requirement is met by a request without an `Authorization` header.
            outcomes = [
                [self.mock_outcome(scheme, (headers, query)) for scheme in requirement]
                or ["fail" if "authorization" in headers else "pass"]
                for requirement in requirements
            ]

            # The mock server accepts a request that meets one requirement in full. Otherwise it judges the request by the first scheme of the first requirement that the request does not meet, and a scheme it has no check for produces only a warning, which it accepts.
            met = any(all(outcome == "pass" for outcome in requirement) for requirement in outcomes)

            if not met and next(outcome for outcome in outcomes[0] if outcome != "pass") != "unchecked":
                return False

        return True

    def test_credentials(self) -> dict[str, tuple[int, tuple[str, str, str]]]:
        """Return what the credential of each security scheme with client options adds to a request of the SDK's tests, in the order the SDKs add credentials. That is its place in that order, and where it goes (`header`, `query`, `none`, or `token` for a token the SDK fetches), its name, in lowercase for a header, and its value."""

        values: dict[str, dict[str, str]] = {}

        for opt_name, value in self.mock_options.items():
            auth = self.config.client_settings.opts[opt_name].auth

            if auth:
                values.setdefault(str(auth["security_scheme"]), {})[auth.get("role", "value")] = str(value)

        credentials: dict[str, tuple[int, tuple[str, str, str]]] = {}

        # A digest credential adds nothing until the server's challenge, as does a scheme whose options the tests leave out. The SDKs add the rest as `authentication` does in each of them.
        for name in self.scheme_roles:
            scheme = self.scheme_map[name]
            options = {**scheme, **_mapping(_ext(scheme, "auth"))}
            kind, http = _scheme_kind(scheme)
            key = str(scheme.get("name"))
            passed = values.get(name, {})

            if self.token_url(name) is not None:
                adds = ("token" if {"client_id", "client_secret"} <= passed.keys() else "none", "", "")

            elif (kind == "http" and http == "digest") or not passed.keys() & {"value", "username"}:
                adds = ("none", "", "")

            elif kind == "apikey" and scheme.get("in") == "query":
                adds = ("query", key, passed["value"])

            elif kind == "apikey" and scheme.get("in") == "cookie":
                adds = ("header", "cookie", f"{key}={passed['value']}")

            elif kind == "apikey":
                adds = ("header", key.lower(), passed["value"])

            elif kind == "http" and http == "basic":
                pair = f"{passed['username']}:{passed.get('password', '')}"
                encoded = pair if options.get("disable_base64") else base64.b64encode(pair.encode()).decode("ascii")
                adds = ("header", "authorization", f"{options.get('scheme_keyword') or 'Basic'} {encoded}")

            else:
                adds = ("header", "authorization", f"{options.get('scheme_keyword') or 'Bearer'} {passed['value']}")

            credentials[name] = (len(credentials), adds)

        return credentials

    def test_request(self, names: list[str]) -> tuple[dict[str, str], dict[str, str]] | None:
        """Return the headers, by lowercase name, and the query parameters that the credentials of the security schemes named add to a request of the SDK's tests, applied in the order provided, so that a later one replaces an earlier one of the same name. Return `None` where one of them is a token the SDK fetches, as what the mock server serves at the token URL is unknown."""

        headers = dict(self.mock_headers)
        query: dict[str, str] = {}

        for name in names:
            where, key, value = self.mock_credentials[name][1]

            if where == "token":
                return None

            if where == "header":
                headers[key] = value

            elif where == "query":
                query[key] = value

        return headers, query

    def mock_outcome(self, scheme: dict[str, object], request: tuple[dict[str, str], dict[str, str]]) -> str:
        """Return what the mock server makes of the credentials of a request, as `test_request` returns them, for a security scheme: `pass`, `fail`, or `unchecked` where it has no check for the scheme."""

        # NOTE(assume): The mock server is Prism 5.15, which looks up its check by the type and API key place exactly as the document has them, and by the HTTP scheme in lowercase. It checks that an API key's header or query parameter is set, and that the `Cookie` header has the cookie's name followed by `=` and a value.
        # NOTE(assume): Prism accepts a bearer token only after `Bearer` and a space, and basic credentials only after `basic`, in any case, as base64 of text with one colon. It cannot be sent digest credentials, as the SDKs send them only after a challenge.
        headers, query = request
        kind, where, key = (str(scheme.get(field)) for field in ("type", "in", "name"))
        http = str(scheme.get("scheme")).lower()
        authorization = headers.get("authorization", "")

        if kind == "apiKey" and where == "header":
            passed = bool(headers.get(key.lower()))

        elif kind == "apiKey" and where == "query":
            passed = bool(query.get(key))

        elif kind == "apiKey" and where == "cookie":
            passed = re.search(f"{re.escape(key)}=.", headers.get("cookie", "")) is not None

        elif kind in ("oauth2", "openIdConnect") or (kind == "http" and http == "bearer"):
            passed = re.fullmatch(r"Bearer\s.+", authorization) is not None

        elif kind == "http" and http == "basic":
            parts = authorization.split(" ")

            # Node decodes base64 up to the first `=`, skipping characters outside the alphabet, treating `-` and `_` as `+` and `/`, and dropping a last character that makes no byte.
            token = re.sub(r"[^A-Za-z0-9+/_-]", "", parts[1].split("=")[0] if len(parts) > 1 else "")
            token = token.translate(str.maketrans("-_", "+/"))[: len(token) - (len(token) % 4 == 1)]
            pair = base64.b64decode(token + "=" * (-len(token) % 4)).decode("utf-8", "replace")
            passed = parts[0].lower() == "basic" and pair.count(":") == 1

        elif kind == "http" and http == "digest":
            passed = False

        else:
            return "unchecked"

        return "pass" if passed else "fail"

    def test_options(self) -> list[tuple[str, object]]:
        """Return the client options the SDK's tests make every client with, by their names in the config, with their values: each one's example, or else a value of its type."""

        options: list[tuple[str, object]] = []

        for name, opt in self.config.client_settings.opts.items():
            # The tests pass every credential but an OAuth client's, every option that fills a parameter or is required in tests, and every other option that may not be left out and has no default.
            credential = opt.auth is not None and opt.auth.get("role") not in ("client_id", "client_secret")
            fills = bool(opt.send_as_path_param or opt.send_as_query_param or opt.send_as_body_param)

            if (opt.nullable or opt.default is not None) and not opt.required_in_tests and not credential and not fills:
                continue

            number_placeholder = 1.0 if self.language == "python" else 1
            placeholder = (
                f"My {self.names.capital(name)}"
                if opt.type == "string"
                else {"boolean": True, "number": number_placeholder, "integer": 1}[opt.type]
            )
            options.append((name, opt.example if opt.example is not None else placeholder))

        return options

    # endregion

    # region === Descriptions, examples, and settings ===
    def resource_headers(self, path: tuple[str, ...]) -> list[tuple[str, str]]:
        """Return the default headers of a resource and every resource above it. A resource's header replaces one of the same name, whatever its case, of a resource above it. The client's own methods, at `()`, have those of `$client`, which no other resource is beneath."""

        by_lower: dict[str, tuple[str, str]] = {}
        depths = range(1, len(path) + 1) if path else [0]

        for depth in depths:
            resource = self.resources.get(path[:depth])

            if resource is not None:
                headers = _mapping(resource.default_request_options.get("headers"))
                by_lower |= {name.lower(): (name, _header_value(value)) for name, value in headers.items()}

        return list(by_lower.values())

    def resource_doc(self, path: tuple[str, ...]) -> str | None:
        """Return the description of a resource: its configured description, or the last tag with a description of its first method."""

        resource = self.resources.get(path)

        if resource is not None and resource.description:
            return resource.description

        return self.tag_docs.get(path)

    # endregion

    # region === Example values ===
    def example(
        self,
        endpoint: _Endpoint,
        where: str,
        name: str,
        *,
        names: dict[str, dict[str, str]] | None = None,
        variant: _Node | None = None,
        dates: bool = False,
        fill: Literal["provided", "required", "every"] = "provided",
        reached: set[str] | None = None,
    ) -> object:
        """Return an example value of a method's argument as a call passes it, from the OpenAPI document where it has one, except for a query parameter, and where the argument may contain a file it uploads, as the example of a file is text. `where` is `body` for a property of the body, `whole` for the whole body, or the parameter's location, `names` names properties as `passed` does, `variant` is the variant of a union body whose property it is, and `dates` marks dates as `passed` does.

        `fill` sets which properties the objects of the value have, and `reached` contains the pointers of the schemas of the objects the other arguments of the call have met, as `fill_example` uses them."""

        names = names or {}

        if where == "body" and endpoint.body is not None:
            schema = endpoint.body.node.schema
            schema_examples = schema.get("examples")

            # The example of the media type replaces that of its schema. A schema's `examples` is a list, but some OpenAPI 3.0 documents have a mapping of named examples there, which is ignored.
            examples = [] if isinstance(schema_examples, dict) else _array(schema_examples)

            if not examples and "example" in schema:
                examples = [schema["example"]]

            first = endpoint.body.example

            if first is None and examples:
                first = examples[0]

            first = self.allowed(variant or endpoint.body.node, first)
            node = self.body_property(endpoint, name, variant=variant)

            if node is None:
                raise KeyError(name)

            multipart = endpoint.body.content_type.startswith("multipart/")

            # The example of a file is text, so a part that may contain a file takes a value made for it.
            if isinstance(first, dict) and name in first and not (multipart and self.contains_file(node)):
                return self.passed(
                    node, self.fill_example(node, first[name], fill=fill, reached=reached), names=names, dates=dates
                )

            sampled = self.fill_example(node, self.sample(node, name), fill=fill, reached=reached)

            # Only a multipart part can be a file, so a property of a body of another media type takes text where its schema is of raw binary.
            return self.passed(node, sampled if multipart else _files_as_text(sampled), names=names, dates=dates)

        # A method's parameters differ in place or name, as they are looked up by both.
        if id(endpoint) not in self.params_by_name:
            self.params_by_name[id(endpoint)] = {(param.where, param.name): param for param in endpoint.params}

        param = self.params_by_name[id(endpoint)].get((where, name))

        # A query parameter takes a made value, so that its example, often of a real record, is not sent as a filter.
        if param is not None:
            allowed = self.allowed(param.node, param.example) if param.where != "query" else None
            sampled = self.fill_example(
                param.node,
                self.sample(param.node, param.name) if allowed is None else allowed,
                fill=fill,
                reached=reached,
            )

            # An object of no properties is nothing in the form style, so a required parameter would be missing, and `.` in the label style, which a path cannot contain. A made object therefore has an example of every property, and a made value of any type is text.
            if sampled == {} and (allowed is None or param.where == "path"):
                sampled = (
                    "string"
                    if _kind(self.spec, param.node) == "unknown"
                    else {prop: self.sample(child, prop, 1) for prop, child in self.properties(param.node)[0]}
                )

            # A style serializes no object or array inside another, so a made property or item of any type is text too.
            if allowed is None and isinstance(sampled, dict):
                props = dict(self.properties(param.node)[0])
                sampled = {
                    key: "string"
                    if value == {} and key in props and _kind(self.spec, props[key]) == "unknown"
                    else value
                    for key, value in sampled.items()
                }

            elif allowed is None and isinstance(sampled, list):
                items = self.spec.node(param.node.schema.get("items", {}), _pointer_join(param.node.pointer, "items"))
                sampled = [
                    "string" if item == {} and _kind(self.spec, items) == "unknown" else item for item in sampled
                ]

            return self.passed(
                param.node, sampled if allowed is not None else _files_as_text(sampled), names=names, dates=dates
            )

        if endpoint.body is not None and endpoint.body.content_type == "application/octet-stream":
            return _FILE

        if endpoint.body is None:
            return "string"

        allowed = self.allowed(endpoint.body.node, endpoint.body.example)
        files = endpoint.body.content_type.startswith("multipart/") or _kind(self.spec, endpoint.body.node) == "file"

        # The example of a file is text, so a body that may contain a file takes a value made for it.
        if allowed is not None and not (files and self.contains_file(endpoint.body.node)):
            return self.passed(
                endpoint.body.node,
                self.fill_example(endpoint.body.node, allowed, fill=fill, reached=reached),
                names=names,
                dates=dates,
            )

        sampled = self.fill_example(
            endpoint.body.node, self.sample(endpoint.body.node, name), fill=fill, reached=reached
        )

        # A whole body of raw binary is a file, as is a multipart part, so raw binary elsewhere in a whole body is text.
        return self.passed(endpoint.body.node, sampled if files else _files_as_text(sampled), names=names, dates=dates)

    def body_property(self, endpoint: _Endpoint, name: str, *, variant: _Node | None = None) -> _Node | None:
        """Return the schema of a property of a method's body, or `None` where it has none of that name. Of a body that is a union of objects, it is the property of `variant`, or else of the first variant that has it."""

        body = endpoint.body

        if body is None:
            return None

        variants = [node for _, node in self.body_variants(endpoint) or []]
        targets = [variant] if variant is not None else variants or [self.body_object(body) or body.node]

        for target in targets:
            if target.pointer not in self.body_properties:
                self.body_properties[target.pointer] = dict(self.properties(target)[0])

            if name in self.body_properties[target.pointer]:
                return self.body_properties[target.pointer][name]

        return None

    def unfit(self, endpoint: _Endpoint, where: str, name: str, *, variant: _Node | None = None) -> bool:
        """Return whether the example value of a method's argument, as `example` makes it, is one its schema does not allow, as `fits` checks it, such as one of a `oneOf` whose variants all allow every object. A file is treated as the text that a schema of raw binary types. `variant` is the variant of a union body whose property it is."""

        value = _files_as_text(self.example(endpoint, where, name, variant=variant))
        body = endpoint.body

        # `example` keeps the parameters of the method where it looks them up.
        if where == "body" and body is not None:
            node = self.body_property(endpoint, name, variant=variant)

        elif where == "whole" and body is not None:
            node = body.node

        else:
            param = self.params_by_name.get(id(endpoint), {}).get((where, name))
            node = param.node if param is not None else None

        return node is not None and not self.fits(node, value)

    def passable(
        self, endpoint: _Endpoint, args: list[tuple[str, str, bool]], *, variant: _Node | None = None
    ) -> set[tuple[str, str]]:
        """Return, by location and name, the optional arguments that a test of every argument of a method passes. `args` lists each argument by its location, its name, and whether the test passes it anyway, and `variant` is the variant of a union body whose properties they are.

        An optional argument is passed where its example value fits its schema, as `unfit` checks it. Where the body of those arguments does not fit the body's schema, as `fits` checks it, as a schema may bound its properties together, such as by `not` or `oneOf`, no optional argument of the body is passed."""

        # The HTTP client sets `Content-Length` to the length of the body it sends, which an example value does not know.
        passed = {
            (where, name)
            for where, name, needed in args
            if not needed
            and not (where == "header" and name.lower() == "content-length")
            and not self.unfit(endpoint, where, name, variant=variant)
        }
        body = endpoint.body
        sent = {
            name: _files_as_text(self.example(endpoint, where, name, variant=variant))
            for where, name, needed in args
            if where == "body" and (needed or (where, name) in passed)
        }

        # NOTE(perf): The body is checked once with every argument, rather than once for each argument, so that the work grows with the size of the body alone.
        if body is None or self.fits(body.node, sent):
            return passed

        return {(where, name) for where, name in passed if where != "body"}

    def allowed(self, node: _Node, value: object) -> object:
        """Return an example the OpenAPI document has where its schema allows it, as `fits` checks the schema, or else `None`, so that a value made from the schema replaces it."""

        return value if value is None or self.fits(node, value) else None

    def fits(self, node: _Node, value: object) -> bool:
        """Return whether a schema allows a value as far as `_mismatch` checks it, and as `_strict_mismatch` checks each `oneOf` and `not` it reaches."""

        return (
            _mismatch(self.spec, node, [value], shapes=self.shapes) is None
            and _strict_mismatch(self.spec, node, value, shapes=self.shapes) is None
        )

    def listed_example(self, media_type: dict[str, object]) -> object:
        """Return the example a media type has: its `example`, else the value of the first of its named `examples`, or `None` where it has neither."""

        examples = media_type.get("examples")

        if media_type.get("example") is not None or not isinstance(examples, dict) or not examples:
            return media_type.get("example")

        return self.spec.resolve(next(iter(examples.values()))).get("value")

    # endregion

    # region === Example values as passed ===
    def passed(
        self,
        node: _Node | None,
        value: object,
        *,
        names: dict[str, dict[str, str]],
        dates: bool = False,
        depth: int = 0,
    ) -> object:
        """Return an example value of a schema as a call passes it. The read-only properties of its objects are left out, and so are those the objects do not name, which the SDKs do not type. Each other property takes the name `names` sets for it under the pointer of its object. Where `dates` is true, a date or a date and time is a `_Date` or `_DateTime`. An array the schema closes after its `prefixItems` is a tuple, as a language with tuples types it.

        The value of a union is passed as the variant that `passed_variant` returns, or as it is where there is none, and a text of a union as its first variant of a date, or of a date and time, that allows it."""

        spec = self.spec

        # A schema that contains itself nests without end, so a value is passed only as deep as a real one goes.
        if node is None or depth > 64:
            return value

        schema = node.schema
        kind = _kind(spec, node)

        # An `allOf` is passed as the SDKs type it: as the union it merges into where a part is a union, and as its first part where its parts do not merge into an object.
        if kind == "allof":
            merged = _merge_all_of(spec, node)

            if "oneOf" in merged.schema:
                return self.passed(merged, value, names=names, dates=dates, depth=depth + 1)

            if merged is node:
                return self.passed(_constrained_part(spec, node), value, names=names, dates=dates, depth=depth + 1)

        if kind in ("union", "single") and isinstance(value, (dict, list)):
            variant = self.passed_variant(node, _variants(spec, node), value)

            return value if variant is None else self.passed(variant, value, names=names, dates=dates, depth=depth + 1)

        # A text of a union is passed as its first variant of a date, or of a date and time, that allows the text, as the SDKs type the union with it.
        if dates and kind in ("union", "single") and isinstance(value, str):
            variant = next(
                (
                    candidate
                    for candidate in _variants(spec, node)
                    if _kind(spec, candidate) == "string"
                    and candidate.schema.get("format") in ("date", "date-time")
                    and self.fits(candidate, value)
                ),
                None,
            )

            return value if variant is None else self.passed(variant, value, names=names, dates=dates, depth=depth + 1)

        if kind in ("object", "allof") and isinstance(value, dict):
            props = dict(self.properties(node)[0])
            renamed = names.get(node.pointer, {})

            return {
                renamed.get(name, name): self.passed(props[name], item, names=names, dates=dates, depth=depth + 1)
                for name, item in value.items()
                if name in props and not props[name].schema.get("readOnly")
            }

        if kind == "map" and isinstance(value, dict):
            values = _map_values(spec, node)

            return {
                name: self.passed(values, item, names=names, dates=dates, depth=depth + 1)
                for name, item in value.items()
            }

        if dates and isinstance(value, str) and kind == "string" and schema.get("format") in ("date", "date-time"):
            return _DateTime(value) if schema["format"] == "date-time" else _Date(value)

        prefix = _array(schema.get("prefixItems"))
        items_schema = schema.get("items")

        if not isinstance(value, list):
            return value

        # Each item is passed by the schema of its place: one of the `prefixItems`, or `items` after them.
        places = [
            spec.node(item_schema, _pointer_join(node.pointer, "prefixItems", str(index)))
            for index, item_schema in enumerate(prefix)
        ]
        after = (
            spec.node(items_schema, _pointer_join(node.pointer, "items")) if isinstance(items_schema, dict) else None
        )
        items = [
            self.passed(
                places[index] if index < len(places) else after, item, names=names, dates=dates, depth=depth + 1
            )
            for index, item in enumerate(value)
        ]

        return tuple(items) if prefix and items_schema is False else items

    def passed_variant(self, union: _Node, variants: list[_Node], value: object) -> _Node | None:
        """Return the variant, of those of a union, that a call passes a value of the union as, or `None` where there is none.

        It is, for an object, the object variant that names the most of its properties, the first of them where several do, among those whose constants it has the values of, or else the first map variant. It is, for a list, the first array variant. Only the variants that allow the value, as `fits` checks them, are considered, or all of them where none does, as variants may name the same properties and differ in the values they allow."""

        spec = self.spec
        variants = [
            variant for variant in _candidates(spec, union, variants=variants, value=value) if self.fits(variant, value)
        ] or variants

        if isinstance(value, list):
            return next((variant for variant in variants if _kind(spec, variant) == "array"), None)

        if not isinstance(value, dict):
            return None

        matching: list[tuple[int, _Node]] = []

        for variant in variants:
            if _kind(spec, variant) not in ("object", "allof"):
                continue

            props = dict(self.properties(variant)[0])

            # A constant is compared as JSON compares values, so `true` is not `1`.
            constants = {
                name: _value_key(values[0])
                for name, prop in props.items()
                if (values := _enum_values(prop.schema)) is not None and len(values) == 1
            }

            if all(_value_key(value[name]) == constant for name, constant in constants.items() if name in value):
                matching.append((len(value.keys() & props.keys()), variant))

        if matching:
            return max(matching, key=lambda entry: entry[0])[1]

        return next((variant for variant in variants if _kind(spec, variant) == "map"), None)

    def fill_example(
        self,
        node: _Node,
        value: object,
        *,
        fill: Literal["provided", "required", "every"],
        reached: set[str] | None = None,
    ) -> object:
        """Return an example value of a schema whose objects have the properties `with_properties` adds to them, the required ones only for a `fill` of `required` and all of them for `every`. The value is returned as it is for a `fill` of `provided`, where the schema may contain a file, whose example is text, and where the schema would not allow the value made, as `fits` checks it.

        `reached` contains the pointers of the schemas of the objects that other values of the same example have met, as `with_properties` uses it, and gains those of this value where it is made."""

        if fill == "provided" or self.contains_file(node):
            return value

        met: set[str] = set()
        made = self.with_properties(
            node, value, every=fill == "every", reached=met, earlier=frozenset() if reached is None else reached
        )

        if not self.fits(node, made):
            return value

        if reached is not None:
            reached |= met

        return made

    def with_properties(
        self,
        node: _Node | None,
        value: object,
        *,
        every: bool,
        seen: frozenset[str] = frozenset(),
        depth: int = 0,
        reached: set[str] | None = None,
        earlier: set[str] | frozenset[str] = frozenset(),
    ) -> object:
        """Return an example value of a schema whose objects have the properties `_properties_sent` chooses and those a condition or variant may require, and, where `every` is true, every other property a request sends, in the order `properties` returns. A property the value has keeps its value, and one it lacks is made by `sample`. Unions, `allOf` schemas, maps, and arrays are handled as `passed` handles them.

        `seen` contains the pointers of the schemas of the objects the value is inside, so that a schema that contains itself ends. `reached` contains those of every object the value has met, so that the value grows with its schemas and not with the paths through them, and `earlier` those that other values of the same example have met."""

        spec = self.spec
        reached = set() if reached is None else reached

        if node is None or depth > 64:
            return value

        kind = _kind(spec, node)

        if kind == "allof":
            merged = _merge_all_of(spec, node)

            if "oneOf" in merged.schema:
                return self.with_properties(
                    merged, value, every=every, seen=seen, depth=depth + 1, reached=reached, earlier=earlier
                )

            if merged is node:
                part = _constrained_part(spec, node)

                return self.with_properties(
                    part, value, every=every, seen=seen, depth=depth + 1, reached=reached, earlier=earlier
                )

        if kind in ("union", "single") and isinstance(value, (dict, list)):
            variant = self.passed_variant(node, _variants(spec, node), value)

            return (
                value
                if variant is None
                else self.with_properties(
                    variant, value, every=every, seen=seen, depth=depth + 1, reached=reached, earlier=earlier
                )
            )

        if kind in ("object", "allof") and isinstance(value, dict):
            props, required = self.properties(node)
            children = dict(props)
            merged_schema = _merge_all_of(spec, node).schema if "allOf" in node.schema else node.schema
            read_only = {prop for prop, child in props if child.schema.get("readOnly")}
            optional = [prop for prop, _ in props if prop not in required and prop not in read_only]
            applied = [merged_schema, *_applied(spec, node)]

            chosen = _properties_sent(
                applied, [prop for prop, _ in props if prop in required], optional, read_only=read_only
            )

            # A property that a condition, a `dependentSchemas` entry, or a variant of the object may require is kept where the value has it, as `fits` cannot always tell whether it applies.
            branches = [
                *(schema.get(key) for schema in applied for key in ("then", "else")),
                *(branch for schema in applied for branch in _mapping(schema.get("dependentSchemas")).values()),
                *(
                    spec.node(item, "#").schema
                    for schema in applied
                    for key in ("oneOf", "anyOf")
                    for item in _array(schema.get(key))
                    if isinstance(item, dict)
                ),
            ]
            conditional = {
                prop for branch in branches if isinstance(branch, dict) for prop in _strings(branch.get("required"))
            }

            # An object outermost of its schema gains every property; one inside another of its schema keeps those it has. One of a schema the example has reached before gains only those that a condition or variant may require and those whose values cannot contain an object. One none of whose properties can contain an object gains every property, as no other schema changes its size.
            adds = node.pointer not in seen
            first = (node.pointer not in reached and node.pointer not in earlier) or self.contains_no_object(node)
            reached.add(node.pointer)
            added = [
                prop
                for prop in optional
                if prop not in chosen
                and (
                    prop in value
                    or (every and adds and (first or prop in conditional or self.fixed_size(children[prop], prop)))
                )
                and (every or prop in conditional)
            ]
            inner = seen | {node.pointer}
            made: dict[str, object] = {}

            for prop in [*chosen, *added]:
                child = children.get(prop)

                if child is None:
                    continue

                # A property added that leads back to an object the value is inside is an empty array where it is an array of that object, and is left out where it is that object, so that a schema that contains itself ends.
                if prop not in value and prop not in chosen:
                    items = child.schema.get("items")
                    item = spec.node(items, _pointer_join(child.pointer, "items")) if isinstance(items, dict) else None

                    if child.pointer in inner:
                        continue

                    if _kind(spec, child) == "array" and item is not None and item.pointer in inner:
                        made[prop] = []
                        continue

                child_value = value[prop] if prop in value else self.sample(child, prop)
                made[prop] = self.with_properties(
                    child, child_value, every=every, seen=inner, depth=depth + 1, reached=reached, earlier=earlier
                )

            return made

        if kind == "map" and isinstance(value, dict):
            values = _map_values(spec, node)

            return {
                name: self.with_properties(
                    values, item, every=every, seen=seen, depth=depth + 1, reached=reached, earlier=earlier
                )
                for name, item in value.items()
            }

        if not isinstance(value, list):
            return value

        prefix = _array(node.schema.get("prefixItems"))
        items_schema = node.schema.get("items")
        places = [
            spec.node(item_schema, _pointer_join(node.pointer, "prefixItems", str(index)))
            for index, item_schema in enumerate(prefix)
        ]
        after = (
            spec.node(items_schema, _pointer_join(node.pointer, "items")) if isinstance(items_schema, dict) else None
        )

        return [
            self.with_properties(
                places[index] if index < len(places) else after,
                item,
                every=every,
                seen=seen,
                depth=depth + 1,
                reached=reached,
                earlier=earlier,
            )
            for index, item in enumerate(value)
        ]

    # endregion

    # region === Values made from schemas ===
    def contains_no_object(self, node: _Node) -> bool:
        """Return whether no property of an object's schema contains an object, so that an example of it is of a size that does not depend on any other schema."""

        # NOTE(perf): An example asks this of a schema for each object of it and each property that leads to it, so the answer is kept by the schema and its pointer, as `_kind` keeps a kind.
        key = (node.pointer, id(node.schema))
        kept = self.spec.objectless.get(key)

        if kept is None or kept[0] is not node.schema:
            kept = (node.schema, all(_leads_to(self.spec, child) is None for _, child in self.properties(node)[0]))
            self.spec.objectless[key] = kept

        return kept[1]

    def fixed_size(self, node: _Node, name: str) -> bool:
        """Return whether the example of a property, named `name`, is of a size that does not depend on any other schema: it contains no object, or only objects of a schema that `contains_no_object` allows. The example of a union or a map is made to tell, as its value may contain no object."""

        target = _leads_to(self.spec, node)

        if target is None:
            return True

        if _kind(self.spec, target) in ("object", "allof"):
            return self.contains_no_object(target)

        made = self.sample(node, name)

        return not isinstance(made, dict) and not (
            isinstance(made, list) and any(isinstance(item, (dict, list)) for item in made)
        )

    def sample(self, node: _Node, name: str, depth: int = 0, *, variant: int = 0) -> object:
        """Return an example value of a schema: its own example, else a value of its type, with `_FILE` standing for a file. A schema that may contain a file is made from its types. A `variant` above zero makes a value that differs from the first where the schema allows, as the items of an array of unique items must."""

        spec = self.spec
        schema = node.schema
        schema_examples = schema.get("examples")
        kind = _kind(spec, node)

        if kind == "file":
            return _FILE

        has_file = self.contains_file(node)

        # A mapping of named examples, which some OpenAPI 3.0 documents have here, is ignored. A later variant takes a later example, and is made from the schema where there is none. An example the schema does not allow is passed over, as `fits` checks it. So is that of a schema that may contain a file, as the example of a file is text, such as a path, which neither SDK takes as a file.
        examples = _array(schema_examples) if not isinstance(schema_examples, dict) and not has_file else []

        if variant < len(examples) and self.fits(node, examples[variant]):
            return examples[variant]

        if "const" in schema:
            return schema["const"]

        if not variant and not has_file and not examples and "example" in schema and self.fits(node, schema["example"]):
            return schema["example"]

        if kind == "null":
            return None

        if kind == "literal":
            values = _enum_values(schema)
            values = (values if values is not None else _literal_union(spec, node)) or ["string"]

            return values[variant % len(values)]

        if kind in ("integer", "number"):
            return _number_example(schema, integer=kind == "integer", variant=variant)

        if kind == "boolean":
            return variant % 2 == 0

        if kind == "string":
            text = _format_example(str(schema.get("format")), variant)
            least = schema.get("minLength")

            # A string with a least length, and neither a format nor a pattern, is that many `x`s rather than its name.
            if text is None and "pattern" not in schema and type(least) is int and least > 0:
                text = "x" * least + (str(variant) if variant else "")

            text = text if text is not None else (name or "string") + (str(variant) if variant else "")

            return _string_example(schema, text, variant=variant)

        # A schema that contains itself nests without end, so where it recurs inside a value of its own more than eight levels deep, it is made no further. An array or map ends before then, as from eight levels deep it has only the items it needs. A schema made again one level down, as a union is made as each of its types, does not recur. A value nests only so deep whatever it contains.
        outer = self.sampling.get(node.pointer)
        recurs = outer is not None and outer < depth - 1

        if depth > 64 or (depth > 8 and recurs and kind not in ("array", "map")):
            return None

        if outer is None:
            self.sampling[node.pointer] = depth

        try:
            return self.sample_nested(node, name, kind, depth=depth, variant=variant)

        finally:
            if outer is None:
                del self.sampling[node.pointer]

    def contains_file(self, node: _Node) -> bool:
        """Return whether a value of a schema may contain a file: whether it is one, or one of its variants, items, entries, or properties may contain one."""

        if node.pointer not in self.files_contained:
            self.record_files_contained(node, order={}, partial={}, stack=[])

        return self.files_contained[node.pointer]

    def record_files_contained(
        self, node: _Node, *, order: dict[str, int], partial: dict[str, bool], stack: list[str]
    ) -> int:
        """Keep in `files_contained` whether a value of a schema, and of each schema inside it, may contain a file, and return the least place in `order` of a schema that the schema leads back to and whose answer is not yet kept.

        `order` has the place of each schema in the order they are reached, `partial` whether each schema not yet kept is a file or leads to one already kept that contains one, and `stack` the schemas not yet kept, in that order."""

        # NOTE(impl): Schemas that lead to each other, as one that contains itself does, contain a file together or not at all, so the answer of each such group is kept once all of it is visited. This is Tarjan's algorithm for strongly connected components, so each schema is visited once.
        spec = self.spec
        pointer = node.pointer
        kind = _kind(spec, node)
        order[pointer] = low = len(order)
        partial[pointer] = kind == "file"
        stack.append(pointer)

        if kind in ("union", "single"):
            inner = _variants(spec, node)

        elif kind == "map":
            inner = [_map_values(spec, node)]

        elif kind == "array":
            items_schema = node.schema.get("items")
            prefix = _array(node.schema.get("prefixItems"))
            inner = [
                spec.node(item_schema, _pointer_join(node.pointer, "prefixItems", str(index)))
                for index, item_schema in enumerate(prefix)
            ]

            if isinstance(items_schema, dict):
                inner.append(spec.node(items_schema, _pointer_join(node.pointer, "items")))

        elif kind in ("object", "allof"):
            inner = [prop for _, prop in self.properties(node)[0]]

        else:
            inner = []

        for child in inner:
            if child.pointer not in order and child.pointer not in self.files_contained:
                low = min(low, self.record_files_contained(child, order=order, partial=partial, stack=stack))

            if child.pointer in self.files_contained:
                partial[pointer] = partial[pointer] or self.files_contained[child.pointer]

            else:
                low = min(low, order[child.pointer])

        # A schema that leads back to none visited before it closes its group, which is every schema above it on the stack.
        if low == order[pointer]:
            group = []

            while not group or group[-1] != pointer:
                group.append(stack.pop())

            contains = any(partial[member] for member in group)
            self.files_contained |= dict.fromkeys(group, contains)

        return low

    def sample_nested(self, node: _Node, name: str, kind: str, *, depth: int, variant: int) -> object:
        """Return an example value of a schema of the kind `kind` whose values contain others, such as an object or a union, made as `sample` makes one."""

        spec = self.spec

        if kind in ("single", "union"):
            return self.sample_union(node, name, depth=depth, variant=variant)

        merged = _merge_all_of(spec, node) if kind == "allof" else node

        if kind == "allof" and merged is node:
            return self.sample_parts(node, name, depth=depth, variant=variant)

        # An `allOf` of a union is the union of what each of its variants merges into.
        if kind == "allof" and "oneOf" in merged.schema:
            return self.sample(merged, name, depth + 1, variant=variant)

        if kind in ("object", "allof", "array", "map", "unknown_object"):
            made: object

            if kind in ("object", "allof"):
                made = self.sample_object(node, depth=depth, variant=variant)

            elif kind == "array":
                made = self.sample_array(node, depth=depth, variant=variant)

            else:
                made = self.sample_map(node, depth=depth, variant=variant)

            # A later variant whose value the schema does not allow, as `_mismatch` checks it, is replaced by the first, as conditions such as those of `if` and `unevaluatedItems` can allow the first value alone. The schema is checked as it is, so its shape is kept apart from those kept.
            if variant and _mismatch(spec, node, [made], shapes={}) is not None:
                return self.sample(node, name, depth, variant=0)

            return made

        return self.sample_any(node, name, depth=depth, variant=variant)

    def sample_union(self, node: _Node, name: str, *, depth: int, variant: int) -> object:
        """Return an example value of a union, made as `sample` makes one.

        It is a value of the first variant that, in a `oneOf`, no other variant allows, as far as `_mismatch` checks them, or else of the first variant. The values of the `variant` are tried before the first value of each. A variant that allows values of any type has the union's own keywords of a type too, such as its `type`. A variant's `prefixItems` meet the union's own. A union of JSON types is a value of its first type."""

        spec = self.spec
        options = _variants(spec, node)

        # A union of JSON types takes a value of the first type whose value Python can infer the types of, as the SDKs type an array or object there as any value.
        if not options:
            json_types = [json_type for json_type in _types_of(node.schema) if json_type != "null"]
            values = [
                self.sample(
                    _Node(schema=node.schema | {"type": json_type}, pointer=node.pointer),
                    name,
                    depth + 1,
                    variant=variant,
                )
                for json_type in json_types
            ]

            return next((value for value in values if _inferable(value)), values[0]) if values else "string"

        typing = {
            key: value
            for key, value in node.schema.items()
            if key in ("type", "format") or any(key in keys for keys in _TYPE_KEYWORDS.values())
        }
        typing = spec.portable(typing, node.pointer)
        prefix = _array(node.schema.get("prefixItems"))
        shapes: dict[str, _Shape] = {}
        first: object = None
        made: list[_Node] = []

        for option in options:
            option_kind = _kind(spec, option)
            chosen = option

            if typing and option_kind == "unknown":
                chosen = _Node(schema=typing | option.schema, pointer=option.pointer)

            # The item at each place of a variant's `prefixItems` meets the union's `prefixItems` too.
            if prefix and option_kind in ("array", "unknown") and "prefixItems" in option.schema:
                own = [
                    spec.portable(item_schema, _pointer_join(option.pointer, "prefixItems", index))
                    for index, item_schema in enumerate(_array(option.schema["prefixItems"]))
                ]
                places = [
                    {"allOf": [{"$ref": _pointer_join(node.pointer, "prefixItems", index)}, *own[index : index + 1]]}
                    for index in range(len(prefix))
                ]
                chosen = _Node(
                    schema=chosen.schema | {"prefixItems": places + own[len(prefix) :]}, pointer=option.pointer
                )

            made.append(chosen)

        # A value matches the whole schema, and a value of a `oneOf` exactly one of its variants. The whole schema is checked at its pointer as it is, so its shape is kept apart from those of the variants made above.
        for tried in dict.fromkeys((variant, 0)):
            for index, option in enumerate(made):
                value = self.sample(option, name, depth + 1, variant=tried)

                if index == 0 and tried == variant:
                    first = value

                if _mismatch(spec, node, [value], shapes={}) is None and (
                    "oneOf" not in node.schema
                    or all(
                        _mismatch(spec, other, [value], shapes=shapes) is not None
                        for other in _candidates(spec, node, variants=options, value=value)
                        if other is not options[index]
                    )
                ):
                    return value

        return first

    def sample_parts(self, node: _Node, name: str, *, depth: int, variant: int) -> object:
        """Return an example value of an `allOf` whose parts do not merge into one object, made as `sample` makes one.

        It is the first value that matches the schema as far as `_mismatch` checks it, and that the SDK takes as `_python_rejects` checks it. The values tried are one of the keywords of every part and of the schema together, one of the schema's own keywords, and one of each part, those of the `variant` before the first of each. Where none matches, it is one of the first part with the schema's own keywords."""

        spec = self.spec
        parts = [
            spec.node(part, _pointer_join(node.pointer, "allOf", index))
            for index, part in enumerate(_array(node.schema.get("allOf")))
        ]
        own = {key: value for key, value in node.schema.items() if key != "allOf"}
        joined: dict[str, object] = {}

        # Bounds and multiples that several parts set are joined, and a later part's other keyword replaces an earlier one's, so the value is checked against every part.
        for part in parts:
            for key, value in spec.portable(part.schema, part.pointer).items():
                if key not in ("$id", "$anchor", "$dynamicAnchor", "$defs", "definitions"):
                    joined[key] = _joined_keyword(key, joined[key], value) if key in joined else value

        together = [_Node(schema=joined | own, pointer=node.pointer)] if "allOf" not in joined else []
        objects = own.get("type") == "object" or isinstance(own.get("properties"), dict)
        matching: list[object] = []

        # A matching value whose types Python can infer comes first, as the SDKs may type such a schema as any value. The values of the `variant` are tried before the first value of each. An object is tried first as `sample_object` makes it, which meets each union of the parts, where the joined keywords keep only the last.
        for tried in dict.fromkeys((variant, 0)):
            made = [self.sample_object(node, depth=depth, variant=tried)] if objects else []
            candidates = [*together, _Node(schema=own, pointer=node.pointer), *parts]

            # A value also has the properties each variant of a union inside a union requires, which `_mismatch` does not check but the SDK types, as `_python_rejects` does.
            for value in [*made, *(self.sample(candidate, name, depth + 1, variant=tried) for candidate in candidates)]:
                if _mismatch(spec, node, [value], shapes={}) is None and not _python_rejects(spec, node, value):
                    if _inferable(value):
                        return value

                    matching.append(value)

            if matching:
                break

        return matching[0] if matching else self.sample(_constrained_part(spec, node), name, depth + 1, variant=variant)

    def sample_any(self, node: _Node, name: str, *, depth: int, variant: int) -> object:
        """Return an example value of a schema that allows values of any type, made as `sample` makes one.

        It is the first value that matches the schema and not its `not`, as far as `_mismatch` checks them, or else the first value tried. The values tried are one of each type its keywords describe, numbers and strings before arrays and objects, and one of its `then`, of its `else`, and of its `if`. After them come an empty object, or one with a property `foo` for a later `variant`, a string, a number, `true`, `null`, and an object with a property `bar`."""

        spec = self.spec
        schema = node.schema
        shapes: dict[str, _Shape] = {}

        typed = [
            _Node(schema=schema | {"type": json_type}, pointer=node.pointer)
            for json_type in ("number", "string", "array", "object")
            if _TYPE_KEYWORDS[json_type] & schema.keys()
        ]
        branches = [
            spec.node(schema[key], _pointer_join(node.pointer, key))
            for key in ("then", "else", "if")
            if isinstance(schema.get(key), dict)
        ]
        rule = schema.get("not")
        excluded = spec.node(rule, _pointer_join(node.pointer, "not")) if isinstance(rule, dict) else None
        tried: list[object] = []
        matching: list[object] = []

        # Each value is made only where the ones before it do not match, so that a schema is made once in the usual case. The SDKs type such a schema as any value, so a matching value whose types Python can infer comes first.
        for made in [*typed, *branches, None]:
            if made is not None:
                values = [self.sample(made, name, depth + 1, variant=variant)]

            else:
                values = [{"foo": variant} if variant else {}, name or "string", variant, True, None, {"bar": variant}]

            for value in values:
                tried.append(value)

                if _mismatch(spec, node, [value], shapes=shapes) is None and (
                    excluded is None or _mismatch(spec, excluded, [value], shapes=shapes) is not None
                ):
                    if _inferable(value):
                        return value

                    matching.append(value)

        return (matching or tried)[0]

    # endregion

    # region === Map, object, and array values ===
    def sample_map(self, node: _Node, *, depth: int, variant: int) -> dict[str, object]:
        """Return an example value of a map schema, made as `sample` makes one: the entries it requires, and others after them as its `minProperties` needs. It has one at least, unless it is eight levels deep or more, its `maxProperties` is zero, or it has no `additionalProperties` or `patternProperties`. An entry it requires has a value of the schema of the first pattern of `patternProperties` its key matches, or else of `additionalProperties`. Each other entry is of the type its `additionalProperties` describes, under a key its `propertyNames` allow."""

        spec = self.spec
        schema = node.schema
        additional = schema.get("additionalProperties")
        property_names = schema.get("propertyNames")
        patterns = _mapping(schema.get("patternProperties"))
        required = _strings(schema.get("required"))

        least = _count(schema, "minProperties")
        most = _count(schema, "maxProperties")

        # An object that names neither its properties nor its other values, which the SDKs type as any object, has only the entries it needs.
        free = "additionalProperties" not in schema and not patterns
        count = max(0 if depth >= 8 or free else 1, least or 0)
        count = min(count, most) if most is not None else count
        count = max(count - len(required), 0)

        # A `propertyNames` of `false` allows no property.
        if property_names is False:
            count = 0

        # A key that matches a pattern of `patternProperties` takes a value of that pattern's schema, so the keys are made from the first pattern that allows a value where there is one.
        allowing = [(pattern, child) for pattern, child in patterns.items() if child is not False]

        if allowing:
            pattern, child = allowing[0]
            values = spec.node(
                child if isinstance(child, dict) else {}, _pointer_join(node.pointer, "patternProperties", pattern)
            )
            keys = [_string_example({"pattern": pattern}, "foo", variant=index) for index in range(count)]

        else:
            values = spec.node(
                additional if isinstance(additional, dict) else {}, _pointer_join(node.pointer, "additionalProperties")
            )
            keys = [f"foo{index or ''}" for index in range(count)]

        if isinstance(property_names, dict):
            keys = [_string_example(property_names, key, variant=index) for index, key in enumerate(keys)]

        extra = spec.node(
            additional if isinstance(additional, dict) else {}, _pointer_join(node.pointer, "additionalProperties")
        )
        chosen = {
            key: next(
                (
                    spec.node(
                        child if isinstance(child, dict) else {},
                        _pointer_join(node.pointer, "patternProperties", pattern),
                    )
                    for pattern, child in patterns.items()
                    if (compiled := _python_pattern(pattern)) and compiled.search(key)
                ),
                extra,
            )
            for key in required
        }
        chosen |= {key: values for key in keys if key not in chosen}
        made: dict[str, object] = {}

        # A value of any type is `bar`, and a value of a type is made with no name, as an entry's key names no property.
        for index, (key, child) in enumerate(chosen.items()):
            if child.schema:
                made[key] = self.sample(child, "", depth + 1, variant=variant + index)

            else:
                made[key] = f"bar{variant + index or ''}"

        return made

    def sample_object(self, node: _Node, *, depth: int, variant: int) -> dict[str, object]:
        """Return an example value of an object schema, made as `sample` makes one: its required properties, the properties they depend on, and optional ones after them as its `minProperties` needs. It has only the properties the schema names, as the SDKs type the object."""

        spec = self.spec
        props, required = self.properties(node)
        merged = _merge_all_of(spec, node).schema if "allOf" in node.schema else node.schema

        # The schema and each part of its `allOf` apply to the value, so the counts, dependencies, and conditions of each are met.
        applied = [merged, *_applied(spec, node)]
        optional = [prop for prop, child in props if prop not in required and not child.schema.get("readOnly")]
        read_only = {prop for prop, child in props if child.schema.get("readOnly")}
        chosen = _properties_sent(
            applied, [prop for prop, _ in props if prop in required], optional, read_only=read_only
        )
        children = dict(props)
        value = {
            prop: self.sample(children[prop], prop, depth + 1, variant=variant) for prop in chosen if prop in children
        }

        # A conditional subschema adds the properties it requires: those under `then` where its `if` matches the value and those under `else` where it does not, and those under `dependentSchemas` for a property the value has.
        for schema in applied:
            condition = schema.get("if")
            branches: list[object] = []

            if isinstance(condition, dict):
                branches.append(schema.get("then" if _meets(condition, value) else "else"))

            branches += [_mapping(schema.get("dependentSchemas")).get(prop) for prop in list(value)]

            for branch in branches:
                if not isinstance(branch, dict):
                    continue

                for prop in _array(branch.get("required")):
                    if isinstance(prop, str) and prop in children and prop not in value:
                        value[prop] = self.sample(children[prop], prop, depth + 1, variant=variant)

        # A `oneOf` or `anyOf` of the schema or of a part, whose variants require properties and none of which the value meets, adds the properties of the first variant whose required properties the object names.
        for schema in applied:
            for key in ("oneOf", "anyOf"):
                options = [spec.node(item, "#").schema for item in _array(schema.get(key)) if isinstance(item, dict)]
                needing = [
                    names
                    for option in options
                    if (names := _strings(option.get("required"))) and all(name in children for name in names)
                ]

                if not needing or any(_meets(option, value) for option in options):
                    continue

                for prop in needing[0]:
                    if prop not in value:
                        value[prop] = self.sample(children[prop], prop, depth + 1, variant=variant)

        return value

    def sample_array(self, node: _Node, *, depth: int, variant: int) -> list[object]:
        """Return an example value of an array schema, made as `sample` makes one: an item of each of its `prefixItems`, the items its `contains` and `minContains` need, and items of its `items` after them as its `minItems` needs. It has one item at least, unless it is eight levels deep or more, so that a schema that contains itself through its items ends, and none where its `maxItems` is zero or its `items` is `false` without `prefixItems`. The items differ where the array's items are unique."""

        spec = self.spec
        schema = node.schema
        prefix = schema.get("prefixItems")
        items = schema.get("items")
        place = "items"

        # An earlier draft of JSON Schema has the items of a tuple as a list, and the items after them as `additionalItems`.
        if isinstance(items, list):
            prefix, items, place = items, schema.get("additionalItems"), "additionalItems"

        prefix = cast(list[object], prefix) if isinstance(prefix, list) else []

        contains = schema.get("contains")
        least = _count(schema, "minItems") or 0
        most = _count(schema, "maxItems")
        fewest = _count(schema, "minContains")
        wanted = 0

        if isinstance(contains, dict):
            wanted = 1 if fewest is None else fewest

        count = max(len(prefix), least, len(prefix) + wanted, 0 if prefix or depth >= 8 else 1)
        count = min(count, most) if most is not None else count

        # An array whose `items` is `false` has no items after those its `prefixItems` describes, and none from the first of them that is `false`.
        if items is False:
            count = min(count, len(prefix))

        closed = next((index for index, item_schema in enumerate(prefix) if item_schema is False), None)

        if closed is not None:
            count = min(count, closed)

        items_node = spec.node(items if isinstance(items, dict) else {}, _pointer_join(node.pointer, place))
        contained = (
            spec.node(contains, _pointer_join(node.pointer, "contains")) if isinstance(contains, dict) else items_node
        )
        nodes = [
            spec.node(
                item_schema, _pointer_join(node.pointer, "prefixItems" if place == "items" else "items", str(index))
            )
            for index, item_schema in enumerate(prefix)
        ]
        nodes += [contained] * wanted + [items_node] * max(0, count - len(nodes) - wanted)
        unique = schema.get("uniqueItems") is True
        values: list[object] = []

        # An item is made without the array's name, so that a string item is `string`.
        for index, item_node in enumerate(nodes[:count]):
            item_variant = variant + index if unique else variant
            value = self.sample(item_node, "", depth + 1, variant=item_variant)

            # An item that `contains` describes comes after the `prefixItems`, so `items` describes its type too. Where the two disagree, the item is made from both, or else from `items`, by which the SDKs type it.
            if (
                item_node is contained
                and item_node is not items_node
                and _mismatch(spec, items_node, [value], shapes=self.shapes) is not None
            ):
                both = _Node(
                    schema={"allOf": [{"$ref": items_node.pointer}, {"$ref": contained.pointer}]},
                    pointer=contained.pointer,
                )
                value = self.sample(both, "", depth + 1, variant=item_variant)

                if _mismatch(spec, both, [value], shapes={}) is not None:
                    value = self.sample(items_node, "", depth + 1, variant=item_variant)

            values.append(value)

        return values

    # endregion

    # region === README examples and settings ===
    def example_request(self, key: str) -> tuple[_Endpoint, dict[str, object]] | None:
        """Return the method and settings of a README example in this language, or `None` if the config has none and none fits.

        Without a configured example, the `default`, `pagination`, `file_uploads`, and `streaming` examples take the first method that fits them, and the `nested_params` example the first property that is an object of the body of the `default` or `headline` example's method. A configured `pagination` or `streaming` example of a method that does not paginate or stream returns none."""

        examples = self.config.readme.example_requests
        overrides = _mapping(examples.get(self.language))
        configured = overrides.get(key) or examples.get(key)
        fits = {
            "default": lambda _: True,
            "pagination": lambda candidate: candidate.page is not None,
            "file_uploads": lambda candidate: bool(
                candidate.body and candidate.body.content_type.startswith("multipart/")
            ),
            "streaming": lambda candidate: self.streaming(candidate) is not None,
        }

        if isinstance(configured, dict) and "endpoint" in configured:
            verb, route = str(configured["endpoint"]).split(" ", 1)
            endpoint = next(
                (endpoint for endpoint in self.endpoints if (endpoint.verb, endpoint.route) == (verb.lower(), route)),
                None,
            )

            if endpoint is not None and key in ("pagination", "streaming") and not fits[key](endpoint):
                return None

            if endpoint is not None:
                return endpoint, configured

        # Without a configured example, nested parameters are shown by the first property of the body that is an object with named properties, not a map, in the method of the `default` example or else of the `headline` one, with every property it has.
        if key == "nested_params":
            shown = [
                example[0] for name in ("default", "headline") if (example := self.example_request(name)) is not None
            ]

            for endpoint in shown:
                body_object = self.body_object(endpoint.body)
                props = self.properties(body_object)[0] if body_object is not None else []
                nested = [
                    (name, child)
                    for name, child in props
                    if _kind(self.spec, child) == "object" and not child.schema.get("readOnly")
                ]

                if nested and self.sendable(endpoint):
                    name, child = nested[0]
                    made = self.fill_example(child, self.sample(child, name), fill="every")

                    return endpoint, {"params": {name: made}}

            return None

        if key not in fits:
            return None

        # A method whose made values the SDKs can send is shown before one whose values they cannot.
        fitting = [endpoint for endpoint in self.endpoints if fits[key](endpoint)]
        endpoint = next(
            (candidate for candidate in fitting if self.sendable(candidate)), fitting[0] if fitting else None
        )

        return (endpoint, {}) if endpoint is not None else None

    def release_settings(self, target: _Target, *, registry: str) -> dict[str, object]:
        """Return how an SDK is released: whether and how it publishes to `registry`, the environments its publish and release workflows run in, its release branch, the files attached to its releases, and the review settings of its release pull requests."""

        entry = target.publish.get(registry, True)
        options = cast("dict[str, object]", entry) if isinstance(entry, dict) else {}
        release = cast("dict[str, object]", target.publish.get("release") or {})
        github = cast("dict[str, object]", target.publish.get("github") or {})
        codeflow = self.config.codeflow
        repo = target.production_repo or ""
        assets = [
            (str(asset.get("name") or asset["path"]), str(asset["path"]))
            if isinstance(asset, dict)
            else (str(asset), str(asset))
            for asset in cast("list[object]", github.get("release_assets") or [])
        ]
        owners = cast("dict[str, list[str]]", codeflow.get("code_owners") or {})

        return {
            "publish": bool(entry),
            "oidc": options.get("auth_method") == "oidc",
            "environment": options.get("release_environment") or codeflow.get("release_environment"),
            "release_environment": codeflow.get("release_environment"),
            "registry_name": options.get("package_name"),
            "assets": assets,
            "branch": str(release.get("branch") or (repo.split("#", 1)[1] if "#" in repo else "main")),
            "prerelease": bool(release.get("prerelease", True)),
            "publish_packages": bool(codeflow.get("publish_packages", True)),
            "reviewers": [str(name) for name in cast("list[object]", codeflow.get("reviewers") or [])],
            "code_owners": [(pattern, " ".join(names)) for pattern, names in owners.items()],
            "breaking": bool(codeflow.get("detect_breaking_changes")),
        }

    @functools.cached_property
    def served_document(self) -> dict[str, object]:
        """The OpenAPI document the SDK keeps for its mock server: the document with the config's transforms, as the mock server can load it. Each reference and `$dynamicRef` is the URI fragment of the JSON pointer it resolves to, through an `$id`, an anchor, or its dynamic scope, and the `$id`s and anchors are left out. Extensions take Pristine SDK's prefix.

        A value of data with an object inside that the mock server treats as a reference is left out. A `$ref` with keywords beside it is served as Pristine SDK treats it. In place of a schema, the keywords that describe the value, and from OpenAPI 3.1 those that constrain it, make an `allOf` whose last part is the `$ref`. The other keywords beside a `$ref`, and those that only document, are left out. So is a response header whose schema is an array or an object."""

        served = _renamed_extensions(self.transformed)
        stack: list[tuple[object, str, str | None]] = [(served, "#", None)]
        copies = self.spec.document.get("x-pristine-sdk-bound")
        nullable: list[str] = []

        # The copies that `bind_dynamic_references` keeps, so that a `$dynamicRef` resolves in its dynamic scope, are served too.
        if isinstance(copies, list) and copies:
            served["x-pristine-sdk-bound"] = copy.deepcopy(copies)

        while stack:
            item, at, member = stack.pop()

            if isinstance(item, list):
                stack += [(value, _pointer_join(at, index), None) for index, value in enumerate(item)]
                continue

            if not isinstance(item, dict):
                continue

            # A reference that `bind_dynamic_references` rewrote, from a `$dynamicRef` or to one of its copies, takes the JSON pointer it was rewritten to.
            try:
                bound = _pointer_get(self.spec.document, at) if "$ref" in item or "$dynamicRef" in item else None

            except _SpecError:
                bound = None

            rewritten = bound.get("$ref") if isinstance(bound, dict) else None
            rebound = isinstance(rewritten, str) and (
                "$dynamicRef" in item or rewritten.startswith("#/x-pristine-sdk-bound/")
            )

            if rebound:
                item["$ref"] = _pointer_uri(cast(str, rewritten))
                item.pop("$dynamicRef", None)

            # Each reference is the URI fragment of its JSON pointer, which the mock server percent-decodes.
            for key in ("$ref", "$dynamicRef"):
                ref = item.get(key)

                if not rebound and isinstance(ref, str):
                    # A reference that points nowhere is left as it is, which the mock server reports.
                    try:
                        item["$ref"] = _pointer_uri(self.spec.referenced(ref, at))

                    except _SpecError:
                        continue

                    item.pop("$dynamicRef", None)

            for key in ("$id", "$anchor", "$dynamicAnchor"):
                if isinstance(item.get(key), str):
                    del item[key]

            schema = _schema_place(at, member=member)

            # The mock server checks no request against a body or a group of parameters whose schema has an empty `enum`, or an `enum` or `required` that has an item twice, as its validator refuses them. So each item of a schema is served once, and an empty `enum`, which Pristine SDK ignores, is left out.
            if schema:
                for key in ("enum", "required"):
                    entries = item.get(key)

                    if isinstance(entries, list):
                        item[key] = list({_value_key(value): value for value in cast(list[object], entries)}.values())

                        if key == "enum" and not entries:
                            del item[key]

            # It adds `null` to the `enum` of a schema with `nullable` or `x-nullable` that is true, which would have it twice, so such an `enum` is served without it. An `enum` of `null` alone is served as it is, without what makes it nullable or its `type`, which allow nothing more.
            enum = item.get("enum")

            nulled = item.get("nullable") is True or item.get("x-nullable") is True

            if schema and nulled and isinstance(enum, list) and None in enum:
                values = [value for value in cast(list[object], enum) if value is not None]
                item["enum"] = values or [None]

                if not values:
                    for key in ("nullable", "x-nullable", "type"):
                        item.pop(key, None)

            # It treats a Boolean `exclusiveMinimum` or `exclusiveMaximum`, as OpenAPI 3.0 has them, as it would a number in their place, except in a schema it meets again inside itself, where its validator refuses them. So a bound that is true is served as the number in its place, and one that is false, which does nothing, is left out.
            if schema:
                for key, bound_key in (("exclusiveMinimum", "minimum"), ("exclusiveMaximum", "maximum")):
                    if isinstance(item.get(key), bool):
                        exclusive = item.pop(key)
                        limit = item.get(bound_key)

                        if exclusive and isinstance(limit, (int, float)) and not isinstance(limit, bool):
                            item[key] = item.pop(bound_key)

            # Nor where a pattern is one its validator, which uses ECMAScript's Unicode mode, cannot compile. So a pattern is served in that mode's syntax, and is left out where it has none, as where Pristine SDK ignores it.
            pattern = item.get("pattern")

            if schema and isinstance(pattern, str):
                try:
                    unicode_form = _ecma_pattern(pattern)[1]

                except re.error:
                    unicode_form = None

                if unicode_form is None:
                    del item["pattern"]

                else:
                    item["pattern"] = unicode_form

            # Nor a value of a variant of a union whose type the `type` beside the union leaves out, such as a Boolean beside `type: object`, which the SDKs send as the variant allows. So such a union is served without that `type`.
            declared_type = item.get("type")

            if schema and declared_type is not None and ("oneOf" in item or "anyOf" in item):
                try:
                    original = _pointer_get(self.spec.document, at)

                except _SpecError:
                    original = None

                beside = _allowed_types(self.spec, _Node(schema={"type": declared_type}, pointer=at))
                variants = (
                    [
                        _allowed_types(self.spec, variant)
                        for variant in _variants(self.spec, _Node(schema=original, pointer=at))
                    ]
                    if isinstance(original, dict)
                    else []
                )

                if beside is not None and any(types is not None and types - beside - {"null"} for types in variants):
                    del item["type"]

            # Nor where `nullable` is in a schema without a `type`, so such a schema is noted and served below as Pristine SDK treats it.
            if schema and isinstance(item.get("nullable"), bool) and "type" not in item:
                nullable.append(at)

            # It checks none either where an `anyOf` or a `oneOf` has only Boolean schemas, which are served as the schemas they stand for.
            if schema:
                for key in ("anyOf", "oneOf"):
                    parts = item.get(key)

                    if isinstance(parts, list) and parts and all(isinstance(part, bool) for part in parts):
                        item[key] = [{} if part else {"not": {}} for part in parts]

            # The mock server treats an object inside a value as a reference where it has a `$ref` that `_mock_follows` names, so such a value is left out.
            data = _data_keys(item, at, member=member)
            within = _names_key(at, member=member)

            for key in data:
                if _mock_follows(item[key]):
                    del item[key]

            # Wherever a `$ref` is, the mock server merges the object it leads to into the keywords beside it, so those that Pristine SDK does not recognize are left out.
            for key in _ignored_beside(item, at, member=member, siblings_apply=self.spec.siblings_apply):
                del item[key]

            stack += [(value, _pointer_join(at, key), within) for key, value in item.items() if key not in data]

            # The keywords left make an `allOf` whose last part is the `$ref`, so that the parts before it keep their pointers, and so that a schema inside itself through the `$ref` is not merged into itself. That part is walked no more, as its reference is served already.
            if isinstance(item.get("$ref"), str) and len(item) > 1:
                item["allOf"] = [*_array(item.get("allOf")), {"$ref": item.pop("$ref")}]

        self.serve_nullable(served, nullable)

        # The mock server stops answering any request once it sends a response header whose schema is an array or an object, as it cannot parse back the value it sent, so such a header is left out. The tests check no response header.
        for headers_at, name in self.structured_response_headers():
            try:
                _mapping(_pointer_get(served, headers_at)).pop(name, None)

            except _SpecError:
                continue

        return served

    @staticmethod
    def serve_nullable(served: dict[str, object], nullable: list[str]) -> None:
        """Rewrite each schema of the served document at the JSON pointers `nullable`, which has `nullable` and no `type`, as the mock server's validator can compile it. A `nullable: false` is left out, as it does nothing, and a schema with `nullable: true` becomes an `anyOf` of itself and `null`, which Pristine SDK treats it as, with each reference into it following it to its new place. A variant of a union that has only `nullable: true` becomes `null`."""

        # The places of the rewritten schemas are a tree of the parts of their URI fragments, where `None` marks one that ends there.
        rewritten_places: dict[str | None, object] = {}

        # The deepest schemas are rewritten first, so that the pointer of each is still where it was.
        for at in sorted(nullable, key=lambda pointer: pointer.count("/"), reverse=True):
            item = _mapping(_pointer_get(served, at))
            variant = re.search(r"/(?:oneOf|anyOf)/\d+$", at) is not None

            # A variant of a union that says only `nullable: true` is `null`, as `_variants` treats it.
            if variant and _only_nullable(item):
                item.clear()
                item["type"] = "null"

            elif item.pop("nullable") is True:
                inner = dict(item)
                item.clear()
                item["anyOf"] = [inner, {"type": "null"}]
                branch = rewritten_places

                for part in _pointer_uri(at).split("/"):
                    branch = cast("dict[str | None, object]", branch.setdefault(part, {}))

                branch[None] = True

        if not rewritten_places:
            return

        stack: list[object] = [served]

        # A reference into a rewritten schema takes `anyOf/0` after the schema's place, wherever a prefix of it is one.
        while stack:
            item = stack.pop()

            if isinstance(item, list):
                stack += item
                continue

            if not isinstance(item, dict):
                continue

            ref = item.get("$ref")

            if isinstance(ref, str) and ref.startswith("#/"):
                parts = ref.split("/")
                rewritten = []
                place: dict[str | None, object] | None = rewritten_places

                for index, part in enumerate(parts):
                    rewritten.append(part)
                    place = cast("dict[str | None, object] | None", place.get(part)) if place is not None else None

                    if place is not None and None in place and index < len(parts) - 1:
                        rewritten += ["anyOf", "0"]

                item["$ref"] = "/".join(rewritten)

            stack += item.values()

    def structured_response_headers(self) -> list[tuple[str, str]]:
        """Return the JSON pointer of the `headers` of each response of a path that has a header whose schema is an array or an object, with the header's name. A reference that points nowhere is passed over."""

        headers: list[tuple[str, str]] = []

        for route, path_item in _mapping(self.spec.document.get("paths")).items():
            try:
                path_item, item_at = self.spec.located(path_item, _pointer_join("#/paths", route))

            except _SpecError:
                continue

            replies = [
                (reply, _pointer_join(item_at, verb, "responses", code))
                for verb in _HTTP_METHODS
                for code, reply in _mapping(_mapping(path_item.get(verb)).get("responses")).items()
            ]

            for reply, at in replies:
                try:
                    reply, reply_at = self.spec.located(reply, at)
                    headers_at = _pointer_join(reply_at, "headers")

                    for name, header in _mapping(reply.get("headers")).items():
                        header, header_at = self.spec.located(header, _pointer_join(headers_at, name))

                        # A header with `content` instead of a schema is serialized as text, which the mock server parses back.
                        if "schema" not in header:
                            continue

                        kind = _kind(self.spec, self.spec.node(header["schema"], _pointer_join(header_at, "schema")))

                        if kind in ("array", "object", "map", "unknown_object", "allof"):
                            headers.append((headers_at, name))

                except _SpecError:
                    continue

        return headers

    def mock_settings(self) -> dict[str, object]:
        """Return the mock server the API tests run against, and the flags that make it parse query strings as the SDKs serialize them."""

        query = self.config.query_settings
        flags = []

        # Where the config sets the query settings, the SDKs serialize each query parameter that names no style by them, which steady parses only with these flags. It has no format for indexed arrays. Otherwise steady follows each parameter's `style` and `explode`, as the SDKs do.
        if self.query_formats_set and query.array_format != "indices":
            flags.append(f"--validator-query-array-format={query.array_format}")

        if self.query_formats_set:
            flags.append(f"--validator-query-object-format={query.nested_format}")

        return {"steady": self.config.settings.mock_server == "steady", "flags": " ".join(flags)}

    # endregion

    # region === Names ===
    def client_name(self) -> str:
        """Return the name of the client class."""

        return self.names.pascal(self.config.client_settings.default_client_name or self.config.organization.name)

    def env_prefix(self) -> str:
        """Return the prefix of the environment variables Pristine SDK names."""

        return self.names.screaming(self.config.client_settings.default_env_prefix or self.config.organization.name)

    def server_options(self) -> dict[str, str]:
        """Return the client option that fills each server variable, by the variable's name."""

        return {
            opt.server_variable: name for name, opt in self.config.client_settings.opts.items() if opt.server_variable
        }

    def server_url(self, url: str, fill: Callable[[str], str | None]) -> str:
        """Return a server URL with each variable that a client option fills replaced by `fill` of the option's name, and every other variable, or one whose `fill` is `None`, replaced by its default from the OpenAPI document."""

        options = self.server_options()
        defaults: dict[str, str] = {}

        for server in map(_mapping, _array(self.spec.document.get("servers"))):
            for name, variable in _mappings(server.get("variables")).items():
                defaults.setdefault(name, str(variable.get("default", "")))

        for name, option in options.items():
            filled = fill(option)

            if filled is not None:
                defaults[name] = filled

        return re.sub(r"\{([^{}]+)\}", lambda match: defaults.get(match[1], match[0]), url)

    def default_url(self, url: str) -> str:
        """Return a server URL with each variable replaced by the default of the client option that fills it, else by its default from the OpenAPI document."""

        opts = self.config.client_settings.opts

        return self.server_url(url, lambda option: None if opts[option].default is None else str(opts[option].default))

    def license(self, holder: str) -> tuple[str, str, str | None]:
        """Return the SPDX identifier of the SDKs' license, the name of its file, and its text, or `None` for Apache-2.0, whose text each target's template has."""

        chosen = self.config.settings.license

        if isinstance(chosen, dict) and not {"name", "contents"} <= chosen.keys():
            raise ValueError("A custom license needs its `name` and `contents`.")

        if isinstance(chosen, dict):
            raw_extension = chosen.get("extension", "")

            if not isinstance(raw_extension, str):
                raise ValueError("`settings.license.extension` must be a string.")

            extension = raw_extension.lstrip(".")

            if extension and (not re.fullmatch(r"[A-Za-z0-9._-]+", extension) or ".." in extension):
                raise ValueError(f"Invalid license extension: {raw_extension!r}.")

            return chosen["name"], f"LICENSE.{extension}" if extension else "LICENSE", chosen["contents"]

        if chosen == "MIT":
            return "MIT", "LICENSE", _MIT_LICENSE.format(holder=holder, year=datetime.date.today().year)

        if chosen != "Apache-2.0":
            raise ValueError(
                f"The license {chosen} is not Apache-2.0 or MIT; set another license as `name` and `contents`."
            )

        return chosen, "LICENSE", None

    def license_classifier(self) -> str | None:
        """Return the license classifier of the Python package metadata: the config's, else the one for the license, if it has one."""

        classifier = self.config.settings.python.get("license_classifier")
        name = self.license("")[0]

        if classifier is not None:
            return str(classifier)

        return {
            "Apache-2.0": "License :: OSI Approved :: Apache Software License",
            "MIT": "License :: OSI Approved :: MIT License",
        }.get(name)

    def with_example_name(self, code: str) -> str:
        """Return example code with its client variable named as the config's example client."""

        name = self.config.client_settings.default_client_example_name

        return code if name == "client" else re.sub(r"(?<![\w.$/-])client(?![\w$-])", name, code)

    def with_example_names(self, markdown: str) -> str:
        """Return Markdown whose code names the client variable as the config's example client."""

        code = re.compile(r"```.*?```|`[^`\n]+`|<code\b[^>]*>.*?</code>", re.DOTALL)

        return code.sub(lambda match: self.with_example_name(match[0]), markdown)

    def with_file_header(self, files: dict[str, str], *, marker: str, comment: str) -> dict[str, str]:
        """Return the files with the config's file header, as comments, before the line `marker` in each file that has it."""

        header = self.config.settings.file_header

        if not header:
            return files

        block = "".join(f"{comment} {line}".rstrip() + "\n" for line in header.rstrip("\n").splitlines())
        line = re.compile(f"^{re.escape(marker)}$", re.MULTILINE)

        return {path: line.sub(lambda match: block + match[0], text, count=1) for path, text in files.items()}

    def model_of(self, node: _Node) -> _ModelEntry | None:
        """Return the model a schema is, if it is one."""

        return self.models.get(node.pointer)

    # endregion


# endregion
