"""Tests of the JSONPath and JMESPath queries."""

from pristine_sdk.jsonpath import _query, _jmes_call, _jmes_query

import pytest


def test_jsonpath_parses_an_escaped_surrogate_pair_as_one_character() -> None:
    document = {"\U0001d11e": "A", "x": 1}

    assert [pointer for _, _, pointer in _query(document, '$["\\uD834\\uDD1E"]')] == ["#/\U0001d11e"]
    assert [pointer for _, _, pointer in _query(document, "$['\\uD834\\uDD1E']")] == ["#/\U0001d11e"]


def test_jsonpath_matches_each_place_once_in_the_order_the_query_reaches_it() -> None:
    document = {"items": [{"name": "a"}, {"name": "b", "tag": "x"}]}

    assert [pointer for _, _, pointer in _query(document, "$.items[1,0,1]")] == ["#/items/1", "#/items/0"]
    assert [pointer for _, _, pointer in _query(document, '$..[?(@.tag == "x")]')] == ["#/items/1"]


def test_jmespath_selects_places_and_refuses_a_function_without_its_arguments() -> None:
    document = {"paths": {"/a": {"get": {"x": 1}}, "/b": {"post": {"x": 2}}}}

    assert _jmes_query(document, "paths.*.get") == ["#/paths/~1a/get"]
    assert _jmes_query(document, 'paths."/b".post.x') == ["#/paths/~1b/post/x"]

    with pytest.raises(ValueError, match="not_null cannot take no arguments"):
        _jmes_call("not_null", [])
