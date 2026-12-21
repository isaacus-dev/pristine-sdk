"""Tests of the OpenAPI target."""

from pristine_sdk import python
from pristine_sdk.openapi import _generate

import yaml
import orjson
import pytest

SPEC = orjson.dumps(
    {
        "openapi": "3.1.0",
        "info": {"title": "Shelf API", "version": "1.0.0"},
        "servers": [{"url": "https://api.shelf.example"}],
        "components": {
            "securitySchemes": {"BearerAuth": {"type": "http", "scheme": "bearer"}},
            "schemas": {
                "Book": {
                    "type": "object",
                    "properties": {"id": {"type": "string"}, "title": {"type": "string"}},
                    "required": ["id", "title"],
                }
            },
        },
        "security": [{"BearerAuth": []}],
        "paths": {
            "/books": {
                "post": {
                    "operationId": "createBook",
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "properties": {"title": {"type": "string", "example": "Dune"}},
                                    "required": ["title"],
                                }
                            }
                        },
                    },
                    "responses": {
                        "200": {
                            "description": "The book.",
                            "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Book"}}},
                        }
                    },
                }
            }
        },
    }
)
"""An OpenAPI spec, in JSON, with one method."""


def config(code_samples: object) -> bytes:
    """Return a config of `SPEC` with both SDKs, a transform, and the code samples provider."""

    return yaml.dump(
        {
            "organization": {"name": "shelf"},
            "targets": {"python": {"package_name": "shelf"}, "typescript": {"package_name": "shelf"}},
            "environments": {"production": "https://api.shelf.example"},
            "client_settings": {
                "opts": {
                    "api_key": {
                        "type": "string",
                        "read_env": "SHELF_API_KEY",
                        "auth": {"security_scheme": "BearerAuth"},
                    }
                }
            },
            "resources": {"books": {"models": {"book": "Book"}, "methods": {"create": "post /books"}}},
            "openapi": {
                "transforms": [{"command": "update", "args": {"target": "$.info.title", "value": "Shelf"}}],
                "code_samples": code_samples,
            },
        }
    ).encode()


def test_produces_each_spec_with_code_samples() -> None:
    # NOTE(gotcha): The code samples are formatted with ruff through `uvx` and prettier through `npx`, so the test needs both, from their caches or the network.
    files = _generate(SPEC, config("mintlify")).files

    assert sorted(files) == ["openapi.json", "openapi.with-code-samples.yml", "openapi.with-transforms.yml"]
    assert files["openapi.json"] == SPEC.decode()
    assert yaml.safe_load(files["openapi.with-transforms.yml"])["info"]["title"] == "Shelf"

    operation = yaml.safe_load(files["openapi.with-code-samples.yml"])["paths"]["/books"]["post"]
    samples = {sample["lang"]: sample for sample in operation["x-codeSamples"]}

    # The TypeScript sample comes first, then the Python one.
    assert list(samples) == ["JavaScript", "Python"]
    assert samples["Python"]["label"] == "Python"
    assert "client.books.create(" in samples["Python"]["source"]
    assert samples["JavaScript"]["label"] == "TypeScript"
    assert "client.books.create(" in samples["JavaScript"]["source"]


def test_places_readme_code_samples_under_its_extension() -> None:
    files = _generate(SPEC, config("readme")).files
    operation = yaml.safe_load(files["openapi.with-code-samples.yml"])["paths"]["/books"]["post"]

    assert "x-codeSamples" not in operation
    assert [sample["language"] for sample in operation["x-readme"]["code-samples"]] == ["javascript", "python"]


def test_rejects_an_unknown_provider() -> None:
    with pytest.raises(ValueError, match="does not write code samples for unknown"):
        _generate(SPEC, config("unknown"))


def test_produced_specs_name_the_previous_vendors_extensions_with_pristine_sdks_prefix() -> None:
    document = orjson.loads(SPEC)
    operation = document["paths"]["/books"]["post"]
    operation["x-stainless-note"] = ["one"]
    operation["x-pristine-sdk-label"] = "kept"
    operation["x-stainless-label"] = "dropped"

    # A property may have a name with the vendor's prefix, and an example may have such a key.
    body = operation["requestBody"]["content"]["application/json"]["schema"]
    body["properties"]["x-stainless-tag"] = {"type": "string"}
    body["example"] = {"title": "Dune", "x-stainless-tag": "data"}

    spec = orjson.dumps(document)
    files = _generate(spec, config("mintlify")).files
    produced = {
        "openapi.json": orjson.loads(files["openapi.json"]),
        "openapi.with-transforms.yml": yaml.safe_load(files["openapi.with-transforms.yml"]),
        "openapi.with-code-samples.yml": yaml.safe_load(files["openapi.with-code-samples.yml"]),
        "python openapi.yaml": orjson.loads(python._generate(spec, config("mintlify")).files["openapi.yaml"]),
    }

    # The OpenAPI document as provided keeps its own text only where it has no extension with the vendor's prefix.
    assert _generate(SPEC, config("mintlify")).files["openapi.json"] == SPEC.decode()
    assert files["openapi.json"] != spec.decode()

    # An extension has Pristine SDK's prefix, and where both prefixes are given Pristine SDK's is kept. A property's name and an example are data, which keep the vendor's prefix.
    for name, served in produced.items():
        post = served["paths"]["/books"]["post"]
        schema = post["requestBody"]["content"]["application/json"]["schema"]

        assert post["x-pristine-sdk-note"] == ["one"], name
        assert post["x-pristine-sdk-label"] == "kept", name
        assert not [key for key in post if key.startswith("x-stainless-")], name
        assert "x-stainless-tag" in schema["properties"], name
        assert schema["example"]["x-stainless-tag"] == "data", name


def test_produced_specs_keep_the_order_of_the_extensions_they_rename() -> None:
    document = orjson.loads(SPEC)
    operation = document["paths"]["/books"]["post"]
    names = ["note", "label", "group", "rank", "badge", "tier"]

    for name in names:
        operation[f"x-stainless-{name}"] = name

    spec = orjson.dumps(document)
    served = orjson.loads(python._generate(spec, config("mintlify")).files["openapi.yaml"])
    renamed = [key for key in served["paths"]["/books"]["post"] if key.startswith("x-pristine-sdk-")]

    # The extensions keep the order the document has them in, so that each run makes the same file.
    assert renamed == [f"x-pristine-sdk-{name}" for name in names]


def test_reports_a_spec_to_have_code_samples_without_a_format_to_write_them_in() -> None:
    settings = yaml.safe_load(config(None))
    settings["targets"]["openapi"] = {"options": {"files": {"openapi.documented.yml": {"with": ["code-samples"]}}}}
    output = _generate(SPEC, yaml.dump(settings).encode())

    assert "x-codeSamples" not in yaml.safe_load(output.files["openapi.documented.yml"])["paths"]["/books"]["post"]
    assert [diagnostic.code for diagnostic in output.diagnostics if diagnostic.level == "warning"] == [
        "Config/NoCodeSampleFormat"
    ]


def test_samples_import_what_they_read_a_file_with_and_read_a_binary_response() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
paths:
  /blob:
    get:
      responses: {'200': {description: ok, content: {application/pdf: {schema: {type: string, format: binary}}}}}
  /upload:
    post:
      requestBody: {required: true, content: {multipart/form-data: {schema: {type: object, required: [file], properties: {file: {type: string, format: binary}}}}}}
      responses: {'200': {description: ok, content: {application/json: {schema: {type: object, properties: {id: {type: string}}}}}}}
"""
    config = b"""organization: {name: shelf}
openapi: {code_samples: mintlify}
targets: {python: {package_name: shelf}, typescript: {package_name: shelf}}
resources:
  notes: {methods: {blob: get /blob, upload: post /upload}}
"""
    paths = yaml.safe_load(_generate(spec, config).files["openapi.with-code-samples.yml"])["paths"]
    samples = {
        (route, sample["lang"]): sample["source"]
        for route, operations in paths.items()
        for sample in operations[next(iter(operations))]["x-codeSamples"]
    }

    assert samples["/blob", "Python"].endswith(
        "response = client.notes.blob()\ncontent = response.read()\nprint(content)"
    )
    assert samples["/upload", "JavaScript"].startswith("import fs from 'fs';\nimport Shelf from 'shelf';\n")
    assert "fs.createReadStream('path/to/file')" in samples["/upload", "JavaScript"]


REQUESTS = orjson.dumps(
    {
        "openapi": "3.1.0",
        "info": {"title": "Shelf API", "version": "1.0.0"},
        "components": {
            "securitySchemes": {
                "Key": {"type": "apiKey", "in": "query", "name": "key"},
                "Basic": {"type": "http", "scheme": "basic"},
            }
        },
        "security": [{"Key": []}],
        "paths": {
            "/books/{id}": {
                "get": {
                    "parameters": [
                        {"name": "id", "in": "path", "required": True, "schema": {"type": "string", "example": "a/b"}},
                        {
                            "name": "tags",
                            "in": "query",
                            "required": True,
                            "schema": {"type": "array", "items": {"type": "string"}, "example": ["x", "y"]},
                        },
                        {
                            "name": "X-Shelf",
                            "in": "header",
                            "required": True,
                            "schema": {"type": "string", "example": 'a"$'},
                        },
                    ],
                    "x-readme": {"explorer-enabled": False},
                    "x-stainless-snippets": {"curl": "curl hand-written"},
                    "x-stainless-examples": {"title": "By shelf", "request": {"curl": "curl by shelf"}},
                    "responses": {"200": {"description": "The book."}},
                }
            },
            "/books": {
                "post": {
                    "security": [{"Basic": []}],
                    "requestBody": {
                        "required": True,
                        "content": {
                            "multipart/form-data": {
                                "schema": {
                                    "type": "object",
                                    "properties": {
                                        "cover": {"type": "string", "format": "binary"},
                                        "title": {"type": "string", "example": "It's"},
                                    },
                                    "required": ["cover", "title"],
                                }
                            }
                        },
                    },
                    "responses": {"200": {"description": "The book."}},
                },
                "delete": {"responses": {"204": {"description": "Gone."}}},
            },
        },
    }
)
"""An OpenAPI spec whose methods cover the ways a request sends its parameters, credentials, and body."""


def request_samples(code_samples: object) -> tuple[dict[str, list[dict[str, str]]], dict[str, dict[str, object]]]:
    """Return the code samples and the ReadMe settings of the operations of `REQUESTS` that have them, with code samples in curl and PowerShell only, by HTTP verb and route."""

    config = {
        "organization": {"name": "shelf"},
        "environments": {"production": "https://api.shelf.example"},
        "client_settings": {
            "opts": {
                "key": {"type": "string", "read_env": "SHELF_KEY", "auth": {"security_scheme": "Key"}},
                "user": {
                    "type": "string",
                    "read_env": "SHELF_USER",
                    "auth": {"security_scheme": "Basic", "role": "username"},
                },
                "password": {
                    "type": "string",
                    "read_env": "SHELF_PASSWORD",
                    "auth": {"security_scheme": "Basic", "role": "password"},
                },
            }
        },
        "query_settings": {"array_format": "repeat"},
        "resources": {
            "books": {
                "methods": {
                    "get": "get /books/{id}",
                    "create": "post /books",
                    "delete": {"endpoint": "delete /books", "document": False},
                }
            }
        },
        "openapi": {"code_samples": code_samples, "code_sample_languages": {"curl": True, "powershell": True}},
    }
    files = _generate(REQUESTS, yaml.dump(config).encode()).files
    paths = yaml.safe_load(files["openapi.with-code-samples.yml"])["paths"]

    operations = {f"{verb} {route}": operation for route, item in paths.items() for verb, operation in item.items()}
    samples: dict[str, list[dict[str, str]]] = {
        name: operation["x-codeSamples"] for name, operation in operations.items() if "x-codeSamples" in operation
    }
    readme: dict[str, dict[str, object]] = {
        name: operation["x-readme"] for name, operation in operations.items() if "x-readme" in operation
    }

    return samples, readme


def test_writes_requests_with_their_parameters_credentials_and_forms() -> None:
    samples, readme = request_samples({"mintlify": True, "readme": True})
    create_samples = samples["post /books"]

    assert create_samples[0]["source"] == (
        'curl "https://api.shelf.example/books" \\\n'
        '  -u "${SHELF_USER}:${SHELF_PASSWORD}" \\\n'
        "  -F 'cover=@path/to/file' \\\n"
        "  --form-string 'title=It'\\''s'"
    )
    assert "$form = @{ 'cover' = (Get-Item -Path 'path/to/file'); 'title' = 'It''s' }" in create_samples[1]["source"]
    assert len({sample["source"].split("\n", 1)[0] for sample in create_samples}) == 2

    # A hand-written snippet takes the place of the produced request, and an example follows it.
    get_samples = samples["get /books/{id}"]

    assert [(sample["label"], sample["source"]) for sample in get_samples][0::2] == [
        ("cURL", "curl hand-written"),
        ("By shelf", "curl by shelf"),
    ]
    assert get_samples[1]["source"] == (
        '$headers = @{ \'X-Shelf\' = "a`"`$" }\n'
        'Invoke-RestMethod -Uri "https://api.shelf.example/books/a%2Fb?tags=x&tags=y&key=${env:SHELF_KEY}" '
        "-Method Get -Headers $headers"
    )

    # ReadMe's samples join the operation's own ReadMe settings, and a method set not to be documented has none.
    assert readme["get /books/{id}"]["explorer-enabled"] is False
    assert readme["get /books/{id}"]["samples-languages"] == ["shell", "powershell"]
    assert "delete /books" not in samples


def test_serializes_each_parameter_in_its_openapi_style() -> None:
    spec = b"""openapi: 3.1.0
info: {title: Shelf, version: 1.0.0}
servers: [{url: https://api.shelf.example}]
paths:
  /books/{ids}/{m}:
    post:
      parameters:
        - {name: ids, in: path, required: true, style: label, explode: true, schema: {type: array, items: {type: string}}, example: [a, b]}
        - {name: m, in: path, required: true, style: matrix, schema: {type: object, properties: {x: {type: integer}}}, example: {x: 1}}
        - {name: tags, in: query, required: true, schema: {type: array, items: {enum: [x, y]}, minItems: 2, uniqueItems: true}}
        - {name: pipes, in: query, required: true, style: pipeDelimited, explode: false, schema: {type: array, items: {enum: [p, q]}, minItems: 2, uniqueItems: true}}
        - {name: deep, in: query, required: true, style: deepObject, explode: true, schema: {type: object, properties: {r: {type: integer, minimum: 2}}}}
        - {name: X-List, in: header, required: true, schema: {type: array, items: {type: string}}, example: [h, i]}
        - {name: X-Map, in: header, required: true, explode: true, schema: {type: object, properties: {k: {type: string}}}, example: {k: v}}
        - {name: sid, in: cookie, required: true, schema: {type: string}, example: a b}
      requestBody:
        required: true
        content:
          multipart/form-data:
            schema: {type: object, required: [names, meta], properties: {names: {type: array, items: {type: string}, example: [n1, n2]}, meta: {type: object, properties: {a: {type: integer}}, example: {a: 1}}}}
      responses: {'204': {description: none}}
"""
    config = {
        "organization": {"name": "shelf"},
        "environments": {"production": "https://api.shelf.example"},
        "resources": {"books": {"methods": {"put": "post /books/{ids}/{m}"}}},
        "openapi": {"code_samples": {"mintlify": True}, "code_sample_languages": {"curl": True}},
    }
    files = _generate(spec, yaml.dump(config).encode()).files
    paths = yaml.safe_load(files["openapi.with-code-samples.yml"])["paths"]

    # Without `query_settings` or `multipart_settings`, each parameter is in its OpenAPI style, or the default style of where it goes, and a form's array and object are serialized with brackets, as the SDKs send them. The query parameters and the form's fields are sorted by name, as properties are.
    assert paths["/books/{ids}/{m}"]["post"]["x-codeSamples"][0]["source"] == (
        'curl "https://api.shelf.example/books/.a.b/;m=x,1?deep[r]=2&pipes=p%7Cq&tags=x&tags=y" \\\n'
        '  -H "X-List: h,i" \\\n'
        '  -H "X-Map: k=v" \\\n'
        '  -H "Cookie: sid=a%20b" \\\n'
        "  --form-string 'meta[a]=1' \\\n"
        "  --form-string 'names[]=n1' \\\n"
        "  --form-string 'names[]=n2'"
    )


def test_writes_requests_that_fetch_a_token_or_answer_a_digest_challenge() -> None:
    spec = orjson.dumps(
        {
            "openapi": "3.1.0",
            "info": {"title": "Shelf API", "version": "1.0.0"},
            "components": {
                "securitySchemes": {
                    "Machine": {"type": "oauth2", "flows": {"clientCredentials": {"tokenUrl": "oauth/token"}}},
                    "Digest": {"type": "HTTP", "scheme": "digest"},
                }
            },
            "paths": {
                "/books": {
                    "get": {"security": [{"Machine": []}], "responses": {"200": {"description": "The books."}}},
                    "delete": {"security": [{"Digest": []}], "responses": {"204": {"description": "Gone."}}},
                }
            },
        }
    )
    opts = {
        name: {"type": "string", "read_env": env, "auth": {"security_scheme": scheme, "role": role}}
        for name, env, scheme, role in (
            ("client_id", "SHELF_ID", "Machine", "client_id"),
            ("client_secret", "SHELF_SECRET", "Machine", "client_secret"),
            ("user", "SHELF_USER", "Digest", "username"),
            ("password", "SHELF_PASSWORD", "Digest", "password"),
        )
    }
    config = {
        "organization": {"name": "shelf"},
        "environments": {"production": "https://api.shelf.example/v1"},
        "client_settings": {"opts": opts},
        "resources": {"books": {"methods": {"list": "get /books", "delete": "delete /books"}}},
        "openapi": {"code_samples": {"mintlify": True}, "code_sample_languages": {"curl": True, "powershell": True}},
    }
    files = _generate(spec, yaml.dump(config).encode()).files
    paths = yaml.safe_load(files["openapi.with-code-samples.yml"])["paths"]
    list_samples, delete_samples = paths["/books"]["get"]["x-codeSamples"], paths["/books"]["delete"]["x-codeSamples"]

    # The access token is fetched first, from the token URL under the base URL, with the client ID and secret percent-encoded.
    assert list_samples[0]["source"] == (
        'access_token=$(curl -s -u "$(printf \'%s\' "${SHELF_ID}" | jq -sRr @uri):$(printf \'%s\' "${SHELF_SECRET}" | jq -sRr @uri)" '
        "-d grant_type=client_credentials 'https://api.shelf.example/v1/oauth/token' | jq -r .access_token)\n"
        'curl "https://api.shelf.example/v1/books" \\\n'
        '  -H "Authorization: Bearer ${access_token}"'
    )
    assert (
        '[uri]::EscapeDataString("${env:SHELF_ID}") + \':\' + [uri]::EscapeDataString("${env:SHELF_SECRET}")'
        in list_samples[1]["source"]
    )
    assert "-Body @{ 'grant_type' = 'client_credentials' }).access_token" in list_samples[1]["source"]
    assert "'Authorization' = \"Bearer ${accessToken}\"" in list_samples[1]["source"]

    # A digest credential answers the challenge.
    assert '--digest \\\n  -u "${SHELF_USER}:${SHELF_PASSWORD}"' in delete_samples[0]["source"]
    assert delete_samples[1]["source"].endswith("-Method Delete -Headers $headers -Credential $digestCredential")

    # PowerShell sends a digest credential over plain HTTP only when told to.
    config["environments"] = {"production": "http://localhost:4010"}
    files = _generate(spec, yaml.dump(config).encode()).files
    delete_samples = yaml.safe_load(files["openapi.with-code-samples.yml"])["paths"]["/books"]["delete"][
        "x-codeSamples"
    ]

    assert delete_samples[1]["source"].endswith("-Credential $digestCredential -AllowUnencryptedAuthentication")


def test_writes_requests_with_credentials_of_options_without_environment_variables() -> None:
    spec = orjson.dumps(
        {
            "openapi": "3.1.0",
            "info": {"title": "Shelf API", "version": "1.0.0"},
            "components": {
                "securitySchemes": {
                    "Machine": {"type": "oauth2", "flows": {"clientCredentials": {"tokenUrl": "oauth/token"}}},
                    "Basic": {"type": "http", "scheme": "basic"},
                    "Digest": {
                        "type": "http",
                        "scheme": "digest",
                        "x-pristine-sdk-auth": {"scheme_keyword": "Digest auth"},
                    },
                    "Key": {"type": "apiKey", "in": "header", "name": "AUTHORIZATION"},
                    "Coded": {"type": "http", "scheme": "basic", "x-pristine-sdk-auth": {"scheme_keyword": "Code"}},
                }
            },
            "paths": {
                "/books": {
                    "get": {
                        "security": [{"Machine": []}],
                        "parameters": [
                            {"name": "authorization", "in": "header", "required": True, "schema": {"type": "string"}}
                        ],
                        "responses": {"200": {"description": "The books."}},
                    },
                    "delete": {
                        "security": [{"Basic": []}],
                        "parameters": [
                            {"name": "Authorization", "in": "header", "required": True, "schema": {"type": "string"}}
                        ],
                        "responses": {"204": {"description": "Gone."}},
                    },
                    "put": {"security": [{"Basic": [], "Digest": []}], "responses": {"204": {"description": "Kept."}}},
                    "patch": {"security": [{"Digest": [], "Key": []}], "responses": {"204": {"description": "Kept."}}},
                    "post": {"security": [{"Coded": [], "Key": []}], "responses": {"204": {"description": "Kept."}}},
                }
            },
        }
    )
    config = {
        "organization": {"name": "3rd shelf"},
        "environments": {"production": "https://api.shelf.example"},
        "client_settings": {
            "opts": {
                "token": {"type": "string", "auth": {"security_scheme": "Machine"}},
                "user": {"type": "string", "auth": {"security_scheme": "Basic", "role": "username"}},
                "digest_user": {"type": "string", "auth": {"security_scheme": "Digest", "role": "username"}},
                "digest_password": {"type": "string", "auth": {"security_scheme": "Digest", "role": "password"}},
                "key": {"type": "string", "read_env": "_3RD_SHELF_TOKEN", "auth": {"security_scheme": "Key"}},
                "project": {"type": "string", "read_env": "_3rd_Shelf_Token_2"},
                "coded_user": {"type": "string", "auth": {"security_scheme": "Coded", "role": "username"}},
            }
        },
        "resources": {
            "books": {
                "methods": {
                    "list": "get /books",
                    "delete": "delete /books",
                    "update": "put /books",
                    "edit": "patch /books",
                    "create": "post /books",
                }
            }
        },
        "openapi": {"code_samples": {"mintlify": True}, "code_sample_languages": {"curl": True, "powershell": True}},
    }
    files = _generate(spec, yaml.dump(config).encode()).files
    paths = yaml.safe_load(files["openapi.with-code-samples.yml"])["paths"]
    samples = {verb: paths["/books"][verb]["x-codeSamples"] for verb in ("get", "delete", "put", "patch", "post")}

    # An option without an environment variable is shown with one named for the organization and the option, which a shell accepts, numbered past every name another option's variable has, whatever its case. A client credentials scheme whose option is a `value` sends it as a bearer token, in place of a header parameter of the same name.
    assert samples["get"][0]["source"] == (
        'curl "https://api.shelf.example/books" \\\n  -H "Authorization: Bearer ${_3RD_SHELF_TOKEN_3}"'
    )

    # A basic credential without a password option is the username alone, and it takes the place of a header parameter of the same name, in both shells.
    assert samples["delete"][0]["source"] == (
        'curl "https://api.shelf.example/books" \\\n  -X DELETE \\\n  -u "${_3RD_SHELF_USER}:"'
    )
    assert "$headers = @{ 'Authorization' = \"Basic ${credential}\" }" in samples["delete"][1]["source"]

    # Where two credentials set `Authorization`, the last is sent, in both shells, whether it is answered with `-u` and `-Credential` or sent in the header. A digest scheme's keyword is never sent, so it need not be a scheme name.
    assert samples["put"][0]["source"] == (
        'curl "https://api.shelf.example/books" \\\n'
        "  -X PUT \\\n"
        "  --digest \\\n"
        '  -u "${_3RD_SHELF_DIGEST_USER}:${_3RD_SHELF_DIGEST_PASSWORD}"'
    )
    assert "'Authorization'" not in samples["put"][1]["source"]
    assert samples["put"][1]["source"].endswith("-Method Put -Headers $headers -Credential $digestCredential")
    assert samples["patch"][0]["source"] == (
        'curl "https://api.shelf.example/books" \\\n  -X PATCH \\\n  -H "AUTHORIZATION: ${_3RD_SHELF_TOKEN}"'
    )
    assert samples["patch"][1]["source"].endswith("-Method Patch -Headers $headers")

    # A credential that is not sent leaves nothing in the sample, in either shell.
    assert "$credential" not in samples["put"][1]["source"]
    assert "$digestCredential" not in samples["patch"][1]["source"]
    assert samples["post"][0]["source"] == (
        'curl "https://api.shelf.example/books" \\\n  -X POST \\\n  -H "AUTHORIZATION: ${_3RD_SHELF_TOKEN}"'
    )
    assert "$credential" not in samples["post"][1]["source"]
