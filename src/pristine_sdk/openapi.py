"""The OpenAPI target, which produces the OpenAPI spec for API documentation, with the config's transforms, code samples from the SDKs, or both."""

from __future__ import annotations

import re
import copy

from typing import cast, Literal
from urllib import parse

from pristine_sdk import python, typescript
from pristine_sdk.spec import (
    _Api,
    _ext,
    _FILE,
    _load,
    _is_json,
    _mapping,
    _Endpoint,
    _json_text,
    _scheme_kind,
    _HTTP_METHODS,
    _renamed_extensions,
)
from pristine_sdk.python import _Output

import yaml

# region ### Code samples ###
_PROVIDERS = {"redocly", "mintlify", "bump.sh", "gitbook", "x-codeSamples", "stainless"}
"""The documentation providers that take code samples from `x-codeSamples`. The config's `stainless` provider gets them there too, as Pristine SDK names no other generator."""

_LANGUAGES = {
    "typescript": ("JavaScript", "TypeScript"),
    "python": ("Python", "Python"),
    "curl": ("Shell", "cURL"),
    "powershell": ("PowerShell", "PowerShell"),
}
"""The `lang` and `label` of each language's code samples, in the order an operation lists them."""


def _language(name: object) -> str:
    """Return the language a config or OpenAPI extension names, where `node` is TypeScript."""

    return "typescript" if name == "node" else str(name)


def _code_samples(spec: bytes, config: bytes) -> dict[tuple[str, str], list[tuple[str, str, str]]]:
    """Return the code samples of each documented method, by its HTTP verb and route, as each sample's language, program, and label, in the languages the config enables.

    A method's hand-written snippets, from its operation's `snippets` extension, take the place of the programs Pristine SDK writes in their languages, and the requests of its `examples` extension follow them, labelled by their titles."""

    api = _Api(spec, config, language="openapi")
    targets = api.config.targets
    wanted = {name: name in targets and not targets[name].skip for name in ("python", "typescript")}
    wanted |= {"curl": False, "powershell": False}
    languages = api.config.openapi.get("code_sample_languages") or {}

    if not isinstance(languages, dict):
        raise ValueError("`openapi.code_sample_languages` is not a mapping.")

    wanted |= {_language(name): bool(on) for name, on in languages.items()}
    enabled = [name for name in _LANGUAGES if wanted.get(name)]
    programs: dict[tuple[str, str], dict[str, str]] = {}

    for name, module in (("python", python), ("typescript", typescript)):
        if name in enabled:
            generator = module._Generator(_Api(spec, config, language=name))
            documented = {(each.verb, each.route) for each in generator.api.endpoints if generator.api.documented(each)}

            for route, program in generator.code_samples().items():
                if route in documented:
                    programs.setdefault(route, {})[name] = program

    for name in ("curl", "powershell"):
        if name in enabled:
            for endpoint in api.endpoints:
                if api.documented(endpoint):
                    programs.setdefault((endpoint.verb, endpoint.route), {})[name] = _request_sample(
                        api, endpoint, shell=name
                    )

    by_operation: dict[tuple[str, str], list[tuple[str, str, str]]] = {}

    for (verb, route), by_language in programs.items():
        operation = api.spec.operation(verb, route)

        for name, program in _mapping(_ext(operation, "snippets")).items():
            if _language(name) in enabled:
                by_language[_language(name)] = str(program)

        samples = [(name, by_language[name], _LANGUAGES[name][1]) for name in enabled if name in by_language]
        examples = _ext(operation, "examples")

        for example in map(_mapping, examples if isinstance(examples, list) else [examples] if examples else []):
            for name, program in _mapping(example.get("request")).items():
                if _language(name) in enabled:
                    label = str(example.get("title") or _LANGUAGES[_language(name)][1])
                    samples.append((_language(name), str(program), label))

        by_operation[(verb, route)] = samples

    return by_operation


def _query_text(value: object) -> str:
    """Return a value of a query string or form as text, as the SDKs send it."""

    if isinstance(value, bool):
        return "true" if value else "false"

    return "" if value is None else str(value)


def _pairs(name: str, value: object, *, array_format: str, dots: bool) -> list[tuple[str, str]]:
    """Return the names and texts of a value of a query string or form, with arrays and objects serialized as the config's settings say."""

    if isinstance(value, dict):
        return [
            pair
            for key, item in value.items()
            for pair in _pairs(
                f"{name}.{key}" if dots else f"{name}[{key}]", item, array_format=array_format, dots=dots
            )
        ]

    if isinstance(value, list) and array_format == "comma":
        return [(name, ",".join(_query_text(item) for item in value))]

    if isinstance(value, list):
        pairs: list[tuple[str, str]] = []

        for index, item in enumerate(value):
            key = {"repeat": name, "indices": f"{name}[{index}]"}.get(array_format, f"{name}[]")
            pairs += _pairs(key, item, array_format=array_format, dots=dots)

        return pairs

    return [(name, _query_text(value))]


def _styled_pairs(name: str, value: object, style: tuple[str, bool, bool]) -> list[tuple[str, str]]:
    """Return the names and texts of a query or cookie parameter in its OpenAPI style, before percent-encoding, as the SDKs serialize it.

    JSON content is JSON. An exploded `form` array is a pair for each item, and an exploded `form` object a pair for each property. An object in the `deepObject` style is `name[property]` pairs. Any other array or object is one pair of its items, or of its properties and their values, joined by the style's delimiter."""

    kind, explode, _ = style

    if kind == "json":
        return [(name, _json_text(value, default=_json_default))]

    if isinstance(value, dict):
        entries = [(str(key), _query_text(each)) for key, each in value.items() if each is not None]

        if kind == "deepObject":
            return [(f"{name}[{key}]", text) for key, text in entries]

        return entries if explode else [(name, ",".join(part for entry in entries for part in entry))]

    if isinstance(value, list):
        texts = [_query_text(each) for each in value if each is not None]

        if kind == "form" and explode:
            return [(name, text) for text in texts]

        return [(name, {"spaceDelimited": " ", "pipeDelimited": "|"}.get(kind, ",").join(texts))]

    return [(name, _query_text(value))]


def _simple_text(value: object, *, explode: bool) -> str:
    """Return a header parameter in OpenAPI's `simple` style, as the SDKs serialize it: an array's items joined by commas, and an object's properties and values joined by commas, or, where it explodes, as `property=value` joined by commas."""

    if isinstance(value, dict):
        entries = [(str(key), _query_text(each)) for key, each in value.items() if each is not None]

        return ",".join(f"{key}={text}" if explode else f"{key},{text}" for key, text in entries)

    if isinstance(value, list):
        return ",".join(_query_text(each) for each in value if each is not None)

    return _query_text(value)


def _path_text(name: str, value: object, style: tuple[str, bool, bool] | None) -> str:
    """Return a path parameter in its OpenAPI style, percent-encoded, as the SDKs serialize it.

    The style is `simple` by default. The `label` style starts with `.`, and the `matrix` style uses `;name=` pairs. An exploded array's items, or an exploded object's `property=value` pairs, are separated by the style's delimiter."""

    kind, explode, _ = style or ("simple", False, False)

    if kind == "json":
        return parse.quote(_json_text(value, default=_json_default), safe="")

    key = parse.quote(name, safe="")

    if isinstance(value, dict):
        entries = [
            (parse.quote(str(each_key), safe=""), parse.quote(_query_text(each), safe=""))
            for each_key, each in value.items()
            if each is not None
        ]
        items = [f"{each_key}={text}" if explode else f"{each_key},{text}" for each_key, text in entries]

    elif isinstance(value, list):
        items = [parse.quote(_query_text(each), safe="") for each in value if each is not None]

    else:
        items = [parse.quote(_query_text(value), safe="")]

    if kind == "label":
        return "." + ("." if explode else ",").join(items)

    if kind == "matrix" and explode and isinstance(value, list):
        return "".join(f";{key}={item}" for item in items)

    if kind == "matrix" and explode and isinstance(value, dict):
        return "".join(f";{item}" for item in items)

    if kind == "matrix" and not isinstance(value, (dict, list)) and items == [""]:
        return f";{key}"

    if kind == "matrix":
        return f";{key}={','.join(items)}"

    return ",".join(items)


type _Part = tuple[str, Literal["text", "env", "local"]]
"""A part of a string in a shell program: text, the name of an environment variable, or the name of a variable the program sets."""


def _quoted(parts: list[_Part], *, shell: str) -> str:
    """Return a string in double quotes made of text and variables, in which each shell expands only the variables."""

    quoted = ""

    for text, kind in parts:
        if kind == "env" and shell == "powershell":
            quoted += "${env:" + text + "}"

        elif kind != "text":
            quoted += "${" + text + "}"

        elif shell == "curl":
            quoted += re.sub(r'(["$`\\])', r"\\\1", text)

        else:
            quoted += re.sub(r'(["$`])', r"`\1", text)

    return f'"{quoted}"'


def _literal(text: str, *, shell: str) -> str:
    """Return text in single quotes, which neither shell expands."""

    return "'" + text.replace("'", "'\\''" if shell == "curl" else "''") + "'"


def _request_sample(api: _Api, endpoint: _Endpoint, *, shell: str) -> str:
    """Return a request to a method with `curl` or PowerShell's `Invoke-RestMethod`, with its credentials from their environment variables and example values of its required parameters."""

    base = api.default_url(next(iter(api.config.environments.values()), "http://localhost"))
    settings = api.config.query_settings
    route = endpoint.route
    query: list[tuple[str, list[_Part]]] = []
    headers: list[tuple[str, list[_Part]]] = []
    cookies: list[tuple[str, list[_Part]]] = []

    for param in endpoint.params:
        if param.where != "path" and not param.required:
            continue

        value = api.example(endpoint, param.where, param.name)
        style = api.param_style(param)

        # Each parameter is serialized in its OpenAPI style, as the SDKs serialize it, and a query parameter without one in the config's query format.
        if param.where == "path":
            route = route.replace("{" + param.name + "}", _path_text(param.name, value, style))

        elif param.where == "query":
            pairs = (
                _pairs(param.name, value, array_format=settings.array_format, dots=settings.nested_format == "dots")
                if style is None
                else _styled_pairs(param.name, value, style)
            )
            query.extend((key, [(parse.quote(text, safe=","), "text")]) for key, text in pairs)

        elif param.where == "header" and style is not None and style[0] == "json":
            headers.append((param.name, [(_json_text(value, default=_json_default), "text")]))

        elif param.where == "header":
            headers.append((param.name, [(_simple_text(value, explode=bool(style and style[1])), "text")]))

        elif param.where == "cookie":
            cookies.extend(
                (key, [(parse.quote(text, safe=""), "text")])
                for key, text in _styled_pairs(param.name, value, style or ("form", True, False))
            )

    # Each credential is read from its environment variable and sent where its security scheme says.
    roles: dict[str, dict[str, str]] = {}
    setup: list[str] = []
    user: list[_Part] | None = None
    use_digest = False

    # An option without an environment variable is shown with one named for the organization and the option, in the letters, digits, and underscores a shell variable's name allows. A name another option's variable has, compared without regard to case as Windows compares them, gets the next free number, as in `SHELF_KEY_2`.
    prefix = re.sub(r"[^A-Za-z0-9]", "_", api.config.organization.name).upper()
    prefix = "_" + prefix if prefix[:1].isdigit() else prefix
    opts = api.config.client_settings.opts
    taken = {opt.read_env.upper() for opt in opts.values() if opt.read_env}
    numbers: dict[str, int] = {}

    for opt_name, opt in opts.items():
        if not opt.auth:
            continue

        variable = opt.read_env

        if not variable:
            placeholder = variable = f"{prefix}_{re.sub(r'[^A-Za-z0-9]', '_', opt_name).upper()}"

            # NOTE(perf): Each option tries its placeholder once. A numbered name belongs to one placeholder, the text before its last `_`, whose count only rises, so each is tried at most once. The tries over every option are at most the options plus the names taken.
            while variable in taken:
                numbers[placeholder] = numbers.get(placeholder, 1) + 1
                variable = f"{placeholder}_{numbers[placeholder]}"

            taken.add(variable)

        roles.setdefault(str(opt.auth["security_scheme"]), {})[str(opt.auth.get("role", "value"))] = variable

    # The request sends the credentials of the first set of schemes the operation accepts that the client has credentials for, or of the client's first scheme where the operation states none.
    requirements = api.security_requirements(endpoint)
    usable = [requirement for requirement in requirements or [] if all(name in roles for name in requirement)]
    chosen = list(roles)[:1] if requirements is None else next((option for option in usable if option), [])

    # A request has one `Authorization` header, so only the last credential that sets it is sent, in place of any header parameter of that name. Every kind of scheme the config check lets a client option name sets it, but an API key sent elsewhere.
    schemes = api.security_schemes()
    authorizing = [
        name
        for name in chosen
        if _scheme_kind(schemes[name])[0] != "apikey"
        or (
            str(schemes[name].get("in")) not in ("query", "cookie")
            and str(schemes[name].get("name")).lower() == "authorization"
        )
    ]
    dropped = set(authorizing[:-1])

    if authorizing:
        headers = [(name, value) for name, value in headers if name.lower() != "authorization"]

    for scheme_name in chosen:
        if scheme_name in dropped:
            continue

        variables = roles[scheme_name]
        scheme = schemes[scheme_name]
        options = {**scheme, **_mapping(_ext(scheme, "auth"))}
        kind, http = _scheme_kind(scheme)
        token_path = api.token_url(scheme_name)
        variable = variables.get("value") or next(iter(variables.values()))

        if kind == "apikey":
            place = {"query": query, "cookie": cookies}.get(str(scheme.get("in")), headers)
            place.append((str(scheme.get("name")), [(variable, "env")]))

        # An OAuth client credentials scheme fetches an access token first, as the SDKs do, from a token URL resolved against the base URL as a folder. The client ID and secret are percent-encoded before they are joined, which a server decodes as it does the SDKs' form encoding.
        elif token_path is not None:
            token_url = parse.urljoin(base if base.endswith("/") else base + "/", token_path)
            client_id = _quoted([(variables["client_id"], "env")], shell=shell)
            client_secret = _quoted([(variables["client_secret"], "env")], shell=shell)

            if shell == "curl":
                encoded = f"\"$(printf '%s' {client_id} | jq -sRr @uri):$(printf '%s' {client_secret} | jq -sRr @uri)\""
                setup.append(
                    f"access_token=$(curl -s -u {encoded} -d grant_type=client_credentials {_literal(token_url, shell=shell)} | jq -r .access_token)"
                )
                headers.append(("Authorization", [("Bearer ", "text"), ("access_token", "local")]))

            else:
                basic = _quoted([("Basic ", "text"), ("client", "local")], shell=shell)
                credentials = f"[uri]::EscapeDataString({client_id}) + ':' + [uri]::EscapeDataString({client_secret})"
                setup.append(f"$client = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes({credentials}))")
                setup.append(
                    f"$accessToken = (Invoke-RestMethod -Uri {_literal(token_url, shell=shell)} -Method Post -Headers @{{ 'Authorization' = {basic} }} -Body @{{ 'grant_type' = 'client_credentials' }}).access_token"
                )
                headers.append(("Authorization", [("Bearer ", "text"), ("accessToken", "local")]))

        # A digest credential answers the server's challenge, which `curl --digest` and PowerShell's `-Credential` both do.
        elif kind == "http" and http == "digest":
            username: _Part = (variables["username"], "env")
            password: _Part = (variables["password"], "env")
            user = [username, (":", "text"), password]

            if shell == "powershell":
                setup.append(
                    f"$digestCredential = New-Object System.Management.Automation.PSCredential({_quoted([username], shell=shell)}, (ConvertTo-SecureString {_quoted([password], shell=shell)} -AsPlainText -Force))"
                )

            use_digest = True

        # A basic credential without a password option is the username alone, as the SDKs send it.
        elif kind == "http" and http == "basic":
            pair: list[_Part] = [(variables["username"], "env"), (":", "text")]

            if "password" in variables:
                pair.append((variables["password"], "env"))

            keyword = str(options.get("scheme_keyword") or "Basic")

            if options.get("disable_base64"):
                headers.append(("Authorization", [(keyword + " ", "text"), *pair]))

            elif shell == "curl" and keyword == "Basic":
                user = pair

            elif shell == "curl":
                setup.append(f"credential=$(printf '%s' {_quoted(pair, shell=shell)} | base64 | tr -d '\\n')")
                headers.append(("Authorization", [(keyword + " ", "text"), ("credential", "local")]))

            else:
                encode = f"[Text.Encoding]::UTF8.GetBytes({_quoted(pair, shell=shell)})"
                setup.append(f"$credential = [Convert]::ToBase64String({encode})")
                headers.append(("Authorization", [(keyword + " ", "text"), ("credential", "local")]))

        else:
            keyword = str(options.get("scheme_keyword") or "Bearer")
            headers.append(("Authorization", [(keyword + " ", "text"), (variable, "env")]))

    if cookies:
        joined: list[_Part] = []

        for index, (name, value) in enumerate(cookies):
            joined += [(("; " if index else "") + name + "=", "text"), *value]

        headers.append(("Cookie", joined))

    # A header named twice, as by a parameter and a credential, is sent once, with its last value. Header names are compared without regard to case, as HTTP compares them.
    headers = list({name.lower(): (name, value) for name, value in headers}.values())

    url: list[_Part] = [(base.rstrip("/") + route, "text")]

    for index, (name, value) in enumerate(query):
        url += [(("&" if index else "?") + parse.quote(name, safe="[].") + "=", "text"), *value]

    # A form is sent as its fields, a file as its contents, and anything else as JSON.
    body = endpoint.body
    content_type = body.content_type if body is not None else None
    form: list[tuple[str, str | None]] = []
    json_body: str | None = None
    sends_file = False

    if body is not None:
        props, required = api.properties(body.node)
        example = (
            {name: api.example(endpoint, "body", name) for name, _ in props if name in required}
            if props
            else api.example(endpoint, "whole", "body")
        )

        if content_type in ("multipart/form-data", "application/x-www-form-urlencoded") and isinstance(example, dict):
            array_format = api.multipart_array_format()

            for name, item in example.items():
                if item == _FILE:
                    form.append((name, None))

                else:
                    form += _pairs(name, item, array_format=array_format, dots=False)

        elif isinstance(example, bytes):
            sends_file = True

        elif example not in (None, {}, []):
            json_body = _json_text(example, indent=True, default=_json_default)

    media = content_type if content_type and _is_json(content_type) else "application/json"
    has_body = bool(form or json_body or sends_file)

    if shell == "curl":
        lines = ["curl " + _quoted(url, shell=shell)]

        if endpoint.verb == "head":
            lines.append("--head")

        elif endpoint.verb != ("post" if has_body else "get"):
            lines.append(f"-X {endpoint.verb.upper()}")

        lines += [f"-H {_quoted([(name + ': ', 'text'), *value], shell=shell)}" for name, value in headers]
        lines += ["--digest"] if use_digest else []
        lines += [f"-u {_quoted(user, shell=shell)}"] if user else []

        if content_type == "multipart/form-data":
            lines += [
                f"-F {_literal(name + '=@path/to/file', shell=shell)}"
                if item is None
                else f"--form-string {_literal(f'{name}={item}', shell=shell)}"
                for name, item in form
            ]

        elif content_type == "application/x-www-form-urlencoded":
            lines += [f"--data-urlencode {_literal(f'{name}={item}', shell=shell)}" for name, item in form]

        elif sends_file:
            lines += [
                f"-H {_literal('Content-Type: ' + str(content_type), shell=shell)}",
                "--data-binary '@path/to/file'",
            ]

        elif json_body is not None:
            lines += [f"-H {_literal('Content-Type: ' + media, shell=shell)}", f"-d {_literal(json_body, shell=shell)}"]

        return "\n".join([*setup, " \\\n  ".join(lines)])

    entries = "; ".join(f"{_literal(name, shell=shell)} = {_quoted(value, shell=shell)}" for name, value in headers)
    lines = [*setup, f"$headers = @{{ {entries} }}" if entries else "$headers = @{}"]
    call = f"Invoke-RestMethod -Uri {_quoted(url, shell=shell)} -Method {endpoint.verb.capitalize()} -Headers $headers"
    call += " -Credential $digestCredential" if use_digest else ""
    call += " -AllowUnencryptedAuthentication" if use_digest and base.startswith("http://") else ""

    if form:
        grouped: dict[str, list[str]] = {}

        for name, item in form:
            field = "(Get-Item -Path 'path/to/file')" if item is None else _literal(item, shell=shell)
            grouped.setdefault(name, []).append(field)

        fields = "; ".join(
            f"{_literal(name, shell=shell)} = {items[0] if len(items) == 1 else '@(' + ', '.join(items) + ')'}"
            for name, items in grouped.items()
        )
        lines.append(f"$form = @{{ {fields} }}")
        call += (
            " -Form $form"
            if content_type == "multipart/form-data"
            else f" -Body $form -ContentType {_literal(str(content_type), shell=shell)}"
        )

    elif sends_file:
        call += f" -InFile 'path/to/file' -ContentType {_literal(str(content_type), shell=shell)}"

    elif json_body is not None:
        lines.append(f"$body = @'\n{json_body}\n'@")
        call += f" -Body $body -ContentType {_literal(media, shell=shell)}"

    lines.append(call)

    return "\n".join(lines)


def _json_default(value: object) -> str:
    """Return a value that JSON cannot contain, such as a file's example contents, as text."""

    return value.decode() if isinstance(value, bytes) else str(value)


def _with_code_samples(
    document: dict[str, object], samples: dict[tuple[str, str], list[tuple[str, str, str]]], providers: set[str]
) -> dict[str, object]:
    """Return a copy of an OpenAPI document with each operation's code samples where each documentation provider looks for them."""

    copied = copy.deepcopy(document)
    paths = cast("dict[str, dict[str, object]]", copied.get("paths") or {})

    for route, item in paths.items():
        for verb in _HTTP_METHODS:
            operation = item.get(verb)

            if not isinstance(operation, dict) or (verb, route) not in samples:
                continue

            operation_samples = samples[(verb, route)]

            # ReadMe takes its samples from its own extension, which names the language of each sample, beside the operation's other ReadMe settings.
            if "readme" in providers:
                operation["x-readme"] = {
                    **_mapping(operation.get("x-readme")),
                    "code-samples": [
                        {"language": _LANGUAGES[name][0].lower(), "code": program, "name": label}
                        for name, program, label in operation_samples
                    ],
                    "samples-languages": list(
                        dict.fromkeys(_LANGUAGES[name][0].lower() for name, _, _ in operation_samples)
                    ),
                }

            if providers & _PROVIDERS:
                operation["x-codeSamples"] = [
                    {"lang": _LANGUAGES[name][0], "label": label, "source": program}
                    for name, program, label in operation_samples
                ]

    return copied


# endregion


# region ### Entry point ###
def _generate(spec: bytes, config: bytes, *, version: str = "0.0.1") -> _Output:  # noqa: ARG001 - the CLI passes every target the SDK's version, which the OpenAPI spec does not contain.
    """Produce the files of the OpenAPI target: the OpenAPI spec as provided, then with the config's transforms, then with code samples, at the paths and with the changes that the target's `files` option names.

    Args:
        spec (bytes): The OpenAPI spec, in YAML or JSON.

        config (bytes): The config, in YAML or JSON.

        version (str, optional): Unused, as the OpenAPI target has no version of its own. Defaults to "0.0.1".

    Returns:
        The files, their modes, the files the run never deletes, and the problems the run found in the OpenAPI spec and config."""

    api = _Api(spec, config, language="openapi")
    target = api.config.targets.get("openapi")
    options = target.options if target is not None else {}
    settings = api.config.openapi
    transforms = bool(settings.get("transforms") or settings.get("transformations"))

    chosen = settings.get("code_samples")
    providers = {str(name) for name, on in chosen.items() if on} if isinstance(chosen, dict) else set()
    providers |= {str(chosen)} if isinstance(chosen, str) else set()
    unknown = sorted(providers - _PROVIDERS - {"readme"})

    if unknown:
        raise ValueError(f"Pristine SDK does not write code samples for {', '.join(unknown)}.")

    base = "openapi.json" if spec.lstrip().startswith(b"{") else "openapi.yml"
    raw_layout = options.get("files") or {}

    if not isinstance(raw_layout, dict) or not all(
        isinstance(path, str)
        and isinstance(entry, dict)
        and isinstance(entry.get("with"), list)
        and all(isinstance(item, str) for item in entry["with"])
        for path, entry in raw_layout.items()
    ):
        raise ValueError("`targets.openapi.options.files` must map file paths to mappings with a `with` list.")

    layout = cast("dict[str, dict[str, list[str]]]", raw_layout)

    if not layout:
        layout = {base: {"with": []}}
        layout |= {"openapi.with-transforms.yml": {"with": ["transforms"]}} if transforms else {}
        layout |= {"openapi.with-code-samples.yml": {"with": ["code-samples"]}} if providers else {}

    if not providers:
        for path, entry in layout.items():
            if "code-samples" in entry["with"]:
                api.diagnose(
                    "Config/NoCodeSampleFormat",
                    "warning",
                    f"The file {path} is to have code samples, but `openapi.code_samples` names no format to write them in, so it has none.",
                    location=f"targets.openapi.options.files.{path}",
                )

    original = _load(spec)
    samples = (
        _code_samples(spec, config)
        if providers and any("code-samples" in entry["with"] for entry in layout.values())
        else {}
    )
    files: dict[str, str] = {}

    # The code samples are made from the transformed spec, which the SDKs are made from, and placed on each operation by its route.
    for path, entry in layout.items():
        document = api.spec.document if "transforms" in entry["with"] else original
        document = _with_code_samples(document, samples, providers) if "code-samples" in entry["with"] else document
        document = _renamed_extensions(document)

        # The provided OpenAPI document keeps its own text where it has no extension with the previous vendor's prefix, and every other file is JSON or YAML, as its extension says.
        if path == base and not entry["with"] and document == original:
            files[path] = spec.decode()

        elif path.endswith(".json"):
            files[path] = _json_text(document, indent=True) + "\n"

        else:
            files[path] = yaml.dump(document, Dumper=yaml.CSafeDumper, sort_keys=False, allow_unicode=True, width=120)

    return _Output(
        files=files,
        modes={},
        keep_files=target.keep_files if target is not None else [],
        diagnostics=api.diagnostics,
    )


# endregion
