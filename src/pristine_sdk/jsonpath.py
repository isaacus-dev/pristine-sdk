"""JSONPath and JMESPath queries over the OpenAPI document, and the config's transforms of that document that use them."""

from __future__ import annotations

import re
import copy
import math

from collections.abc import Iterator

import orjson
import msgspec

# region ### Documents ###
_Match = tuple[object, object, str]
"""A match: the parent container, the key or index in it, and the JSON pointer."""

_MISSING = object()
"""The key of a property that is not there."""

_DIGITS = re.compile(r"-?\d+")
"""A name made only of digits, with an optional minus sign, which can be an array index."""


def _escape(part: object) -> str:
    """Return a key or index escaped for a JSON pointer."""

    return str(part).replace("~", "~0").replace("/", "~1")


def _own_key(node: object, name: object) -> object:
    """Return the key or index under which a JSON object or array has a child called `name`, or `_MISSING`. An object's key can be named by a number, and an array's index by its digits, without leading zeros."""

    if isinstance(node, dict):
        key = str(name) if isinstance(name, int) and not isinstance(name, bool) else name

        return key if isinstance(key, str) and key in node else _MISSING

    digits = isinstance(name, str) and _DIGITS.fullmatch(name) is not None and str(int(name)) == name
    index = int(str(name)) if digits else name

    if (
        isinstance(node, list)
        and isinstance(index, int)
        and not isinstance(index, bool)
        and -len(node) <= index < len(node)
    ):
        return index % len(node)

    return _MISSING


def _children(node: object, pointer: str) -> Iterator[_Match]:
    """Yield every child of a node."""

    if isinstance(node, dict):
        for key in list(node):
            yield node, key, f"{pointer}/{_escape(key)}"

    elif isinstance(node, list):
        for index in range(len(node)):
            yield node, index, f"{pointer}/{index}"


def _descendants(node: object, pointer: str) -> Iterator[_Match]:
    """Yield every descendant of a node, depth first, parents before children."""

    for parent, key, child_pointer in _children(node, pointer):
        yield parent, key, child_pointer
        yield from _descendants(_child(parent, key), child_pointer)


def _child(parent: object, key: object) -> object:
    """Return the child of a JSON object or array at a key or index."""

    if isinstance(parent, dict):
        return parent[key]

    if isinstance(parent, list) and isinstance(key, int):
        return parent[key]

    raise ValueError(f"{parent!r} has no child {key!r}.")


def _put(parent: object, key: object, item: object) -> None:
    """Set the child of a JSON object or array at a key or index."""

    if isinstance(parent, dict):
        parent[key] = item

    elif isinstance(parent, list) and isinstance(key, int):
        parent[key] = item

    else:
        raise ValueError("A transform cannot replace the whole OpenAPI document.")


def _drop(parent: object, key: object) -> None:
    """Remove the child of a JSON object or array at a key or index, if it is there."""

    if isinstance(parent, dict):
        parent.pop(key, None)

    elif isinstance(parent, list) and isinstance(key, int):
        del parent[key]


def _value(match: _Match, root: object) -> object:
    """Return the value a match points to."""

    parent, key, _ = match

    return root if parent is None else _child(parent, key)


# endregion


# region ### JavaScript expressions ###
# region === Parsing ===
_UNDEFINED = object()
"""JavaScript's `undefined`: the value of a property that is not there."""

_SCRIPT_TOKEN = re.compile(
    r"""
    \s*(?:
      (?P<number>(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)
      | (?P<string>'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")
      | (?P<name>@?[A-Za-z_$][\w$]*|@)
      | (?P<operator>===|!==|==|!=|<=|>=|&&|\|\||\?\?|\?\.|[-+*/%<>!?:.,()\[\]])
    )
    """,
    re.VERBOSE,
)
"""A token of a JavaScript expression."""

_REGEX_LITERAL = re.compile(r"\s*/((?:\\.|\[(?:\\.|[^\]\\])*\]|[^/\\\n\[])+)/([a-z]*)")
"""A JavaScript regular expression literal, such as `/^get/i`."""

_NAMED_GROUP = re.compile(r"(?<!\\)((?:\\\\)*)\(\?<(?![=!])")
"""The start of a named group of a JavaScript regular expression, `(?<`, which is `(?P<` in Python, where the parenthesis is not escaped."""

_REPLACEMENT = re.compile(r"\$(\$|&|`|'|\d{1,2}|<[^>]*>)")
"""A pattern of a JavaScript replacement string, such as `$1` or `$&`."""

_JS_NUMBER = re.compile(r"[+-]?(?:(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?|Infinity)")
"""A decimal number as JavaScript parses one from a string."""

_JS_RADIX = re.compile(r"0(?:[xX](?P<hex>[0-9a-fA-F]+)|[oO](?P<octal>[0-7]+)|[bB](?P<binary>[01]+))")
"""A hexadecimal, octal, or binary number as JavaScript parses one from a string."""

_BLANK = re.compile(r"\s*\Z")
"""Nothing but white space up to the end of a text."""

_SCRIPT_POWER = {
    "?": 1,
    "??": 2,
    "||": 3,
    "&&": 4,
    "==": 7,
    "!=": 7,
    "===": 7,
    "!==": 7,
    "<": 8,
    "<=": 8,
    ">": 8,
    ">=": 8,
    "in": 8,
    "+": 10,
    "-": 10,
    "*": 11,
    "/": 11,
    "%": 11,
    ".": 15,
    "?.": 15,
    "[": 15,
    "(": 15,
}
"""How tightly each operator of a JavaScript expression binds the operands beside it."""

_SCRIPT_NAMES = ("@", "@property", "@parentProperty", "@parent", "@root", "@path")
"""The names a JSONPath filter or script can use."""

_SCRIPT_LITERALS = {
    "true": True,
    "false": False,
    "null": None,
    "undefined": _UNDEFINED,
    "NaN": math.nan,
    "Infinity": math.inf,
}
"""The JavaScript names that stand for values."""

_STRING_METHODS = frozenset(
    {
        "includes",
        "startsWith",
        "endsWith",
        "indexOf",
        "lastIndexOf",
        "toLowerCase",
        "toUpperCase",
        "trim",
        "trimStart",
        "trimEnd",
        "slice",
        "substring",
        "split",
        "match",
        "search",
        "replace",
        "replaceAll",
        "charAt",
        "at",
        "concat",
        "padStart",
        "padEnd",
        "repeat",
        "toString",
    }
)
"""The methods of a string that a JSONPath expression can call."""

_ARRAY_METHODS = frozenset({"includes", "indexOf", "lastIndexOf", "join", "at", "slice", "concat", "toString"})
"""The methods of an array that a JSONPath expression can call."""


class _Regex(msgspec.Struct):
    """A JavaScript regular expression."""

    pattern: re.Pattern[str]
    """The expression, compiled for Python."""

    source: str
    """The expression as JavaScript has it."""

    flags: str
    """Its flags, such as `gi`."""


class _Bound(msgspec.Struct):
    """A method of a value, taken as a property so that it can then be called."""

    target: object
    """The value the method belongs to."""

    name: str
    """The name of the method."""


class _Script:
    """A parser of the JavaScript expressions in JSONPath filters and scripts, such as `@.in == "query" && !@.deprecated`."""

    def __init__(self, text: str) -> None:
        self.text = text
        """The expression."""

        self.position = 0
        """Where the next token starts in the expression."""

    def token(self) -> tuple[str, str, int]:
        """Return the next token without consuming it: its kind, its text, and where it ends."""

        if _BLANK.match(self.text, self.position):
            return "end", "", len(self.text)

        match = _SCRIPT_TOKEN.match(self.text, self.position)

        if match is None:
            raise ValueError(f"The expression {self.text} cannot be parsed at character {self.position}.")

        kind = str(match.lastgroup)

        return kind, match[kind], match.end()

    def take(self, operator: str) -> None:
        """Consume an operator that must come next."""

        kind, text, end = self.token()

        if kind != "operator" or text != operator:
            raise ValueError(f"The expression {self.text} needs `{operator}` at character {self.position}.")

        self.position = end

    def parse(self) -> tuple[object, ...]:
        """Return the syntax tree of the whole expression."""

        tree = self.expression(0)

        if self.token()[0] != "end":
            raise ValueError(f"The expression {self.text} has more after character {self.position}.")

        return tree

    def expression(self, power: int) -> tuple[object, ...]:
        """Return the syntax tree of the expression that starts here and binds more tightly than `power`."""

        left = self.operand()

        while True:
            kind, text, end = self.token()
            operator = text if kind == "operator" or text == "in" else ""

            if _SCRIPT_POWER.get(operator, 0) <= power:
                return left

            self.position = end

            if operator in (".", "?."):
                kind, text, end = self.token()

                if kind != "name":
                    raise ValueError(f"The expression {self.text} needs a property name at character {self.position}.")

                self.position = end
                left = ("member", left, ("literal", text))

            elif operator == "[":
                left = ("member", left, self.expression(0))
                self.take("]")

            elif operator == "(":
                left = ("call", left, self.arguments(")"))

            elif operator == "?":
                then = self.expression(0)
                self.take(":")
                left = ("choose", left, then, self.expression(0))

            else:
                left = ("binary", operator, left, self.expression(_SCRIPT_POWER[operator]))

    def operand(self) -> tuple[object, ...]:
        """Return the syntax tree of a literal, a name, a parenthesized expression, an array, or a unary operation."""

        start = self.position
        kind, text, end = self.token()
        self.position = end

        if kind == "number":
            number = float(text)

            return "literal", int(number) if number.is_integer() else number

        if kind == "string":
            return "literal", _unescape(text[1:-1])

        if kind == "name" and text in _SCRIPT_LITERALS:
            return "literal", _SCRIPT_LITERALS[text]

        if kind == "name" and text == "typeof":
            return "unary", "typeof", self.expression(13)

        if kind == "name" and text not in _SCRIPT_NAMES:
            raise ValueError(f"The expression {self.text} has {text}, which is not one of {', '.join(_SCRIPT_NAMES)}.")

        if kind == "name":
            return "name", text

        if text == "/":
            literal = _REGEX_LITERAL.match(self.text, start)

            if literal is None:
                raise ValueError(f"The expression {self.text} has an unfinished regular expression.")

            self.position = literal.end()

            return "literal", _regex(literal[1], literal[2])

        if text == "(":
            inner = self.expression(0)
            self.take(")")

            return inner

        if text == "[":
            return "array", self.arguments("]")

        if text in ("!", "-", "+"):
            return "unary", text, self.expression(13)

        raise ValueError(f"The expression {self.text} cannot be parsed at character {start}.")

    def arguments(self, closer: str) -> list[tuple[object, ...]]:
        """Return the syntax trees of the comma-separated expressions up to a closing bracket or parenthesis, which is consumed."""

        items: list[tuple[object, ...]] = []

        while self.token()[1] != closer:
            items.append(self.expression(0))

            if self.token()[1] == ",":
                self.take(",")

        self.take(closer)

        return items


def _regex(source: str, flags: str) -> _Regex:
    """Return a JavaScript regular expression from its source and flags."""

    options = (
        (re.IGNORECASE if "i" in flags else 0)
        | (re.MULTILINE if "m" in flags else 0)
        | (re.DOTALL if "s" in flags else 0)
    )

    return _Regex(pattern=re.compile(_NAMED_GROUP.sub(r"\1(?P<", source), options), source=source, flags=flags)


def _unescape(text: str) -> str:
    """Return the text of a quoted string with each backslash escape replaced by the character it stands for. Two `\\u` escapes of a surrogate pair, as `\\uD834\\uDD1E`, are the one character they encode."""

    escapes = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "v": "\v", "0": "\0"}
    unescaped = re.sub(
        r"\\(u\{[0-9a-fA-F]+\}|u[0-9a-fA-F]{4}|x[0-9a-fA-F]{2}|.)",
        lambda escape: (
            chr(int(escape[1].strip("u{}x"), 16)) if len(escape[1]) > 1 else escapes.get(escape[1], escape[1])
        ),
        text,
    )

    return unescaped.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "surrogatepass")


# endregion


# region === Evaluation ===
def _evaluate(tree: object, scope: dict[str, object]) -> object:
    """Return the value of a JavaScript expression's syntax tree, taking the value of each JSONPath name from `scope`."""

    match tree:
        case ("literal", value):
            return value

        case ("name", str() as name):
            return scope[name]

        case ("array", list() as items):
            return [_evaluate(item, scope) for item in items]

        case ("member", target, key):
            return _member(_evaluate(target, scope), _evaluate(key, scope))

        case ("call", callee, list() as arguments):
            method = _evaluate(callee, scope)

            if not isinstance(method, _Bound):
                raise ValueError(
                    "A JSONPath expression calls something that is not a method of a string, an array, or a regular expression."
                )

            return _call(method, [_evaluate(argument, scope) for argument in arguments])

        case ("unary", "typeof", operand):
            return _typeof(_evaluate(operand, scope))

        case ("unary", "!", operand):
            return not _truthy(_evaluate(operand, scope))

        case ("unary", "-", operand):
            return -_number(_evaluate(operand, scope))

        case ("unary", "+", operand):
            return _number(_evaluate(operand, scope))

        case ("choose", condition, then, otherwise):
            return _evaluate(then if _truthy(_evaluate(condition, scope)) else otherwise, scope)

        case ("binary", "&&", left, right):
            value = _evaluate(left, scope)

            return _evaluate(right, scope) if _truthy(value) else value

        case ("binary", "||", left, right):
            value = _evaluate(left, scope)

            return value if _truthy(value) else _evaluate(right, scope)

        case ("binary", "??", left, right):
            value = _evaluate(left, scope)

            return _evaluate(right, scope) if value is None or value is _UNDEFINED else value

        case ("binary", str() as operator, left, right):
            return _binary(operator, _evaluate(left, scope), _evaluate(right, scope))

    raise ValueError(f"A JSONPath expression has an unknown part {tree!r}.")


def _binary(operator: str, left: object, right: object) -> object:
    """Return the value of a JavaScript comparison or arithmetic operation."""

    if operator in ("===", "!=="):
        return _strict_equal(left, right) == (operator == "===")

    if operator in ("==", "!="):
        return _loose_equal(left, right) == (operator == "==")

    if operator == "in":
        return _own_key(right, _string(left)) is not _MISSING

    first, second = _primitive(left), _primitive(right)

    if operator == "+" and (isinstance(first, str) or isinstance(second, str)):
        return _string(first) + _string(second)

    if operator in ("<", "<=", ">", ">=") and isinstance(first, str) and isinstance(second, str):
        return {"<": first < second, "<=": first <= second, ">": first > second, ">=": first >= second}[operator]

    left_number, right_number = _number(first), _number(second)

    if operator in ("<", "<=", ">", ">="):
        return {
            "<": left_number < right_number,
            "<=": left_number <= right_number,
            ">": left_number > right_number,
            ">=": left_number >= right_number,
        }[operator]

    # JavaScript divides by zero to an infinity, or to `NaN` for zero over zero, rather than failing.
    if operator == "/" and right_number == 0:
        return (
            math.nan
            if left_number == 0 or math.isnan(left_number)
            else math.copysign(math.inf, left_number) * math.copysign(1, right_number)
        )

    if operator == "%":
        return (
            math.nan
            if right_number == 0 or math.isinf(left_number) or math.isnan(left_number) or math.isnan(right_number)
            else math.fmod(left_number, right_number)
        )

    if operator == "/":
        return left_number / right_number

    return {"+": left_number + right_number, "-": left_number - right_number, "*": left_number * right_number}[operator]


def _truthy(value: object) -> bool:
    """Return whether JavaScript treats a value as true: every value but `false`, `0`, `NaN`, `""`, `null`, and `undefined`."""

    if value is None or value is _UNDEFINED or isinstance(value, bool):
        return bool(value) and value is not _UNDEFINED

    if isinstance(value, (int, float)):
        return value != 0 and not math.isnan(value)

    return value != ""


def _number(value: object) -> float:
    """Return a value converted to a number as JavaScript converts it."""

    value = _primitive(value)

    if isinstance(value, bool) or value is None:
        return int(bool(value))

    if isinstance(value, (int, float)):
        return value

    if not isinstance(value, str):
        return math.nan

    text = value.strip()
    radix = _JS_RADIX.fullmatch(text)

    if not text:
        return 0

    if radix is not None:
        base = {"hex": 16, "octal": 8, "binary": 2}[str(radix.lastgroup)]

        return int(radix[str(radix.lastgroup)], base)

    return float(text.replace("Infinity", "inf")) if _JS_NUMBER.fullmatch(text) else math.nan


def _integer(value: object) -> int:
    """Return a value converted to a whole number as JavaScript converts a method's position or count: `NaN` is 0, and an infinity is the largest exact number."""

    number = _number(value)

    if math.isnan(number):
        return 0

    return int(number) if math.isfinite(number) else int(math.copysign(2**53, number))


def _string(value: object) -> str:
    """Return a value converted to a string as JavaScript converts it."""

    if isinstance(value, str):
        return value

    if value is _UNDEFINED:
        return "undefined"

    if value is None or isinstance(value, bool):
        return orjson.dumps(value).decode()

    if isinstance(value, float) and not math.isfinite(value):
        return "NaN" if math.isnan(value) else ("Infinity" if value > 0 else "-Infinity")

    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else repr(value)

    if isinstance(value, int):
        return str(value)

    if isinstance(value, list):
        return ",".join("" if item is None or item is _UNDEFINED else _string(item) for item in value)

    if isinstance(value, _Regex):
        return f"/{value.source}/{value.flags}"

    return "[object Object]"


def _primitive(value: object) -> object:
    """Return an array or object as the string JavaScript compares or adds it as, and any other value as it is."""

    return _string(value) if isinstance(value, (list, dict)) else value


def _typeof(value: object) -> str:
    """Return the JavaScript `typeof` of a value."""

    if value is _UNDEFINED:
        return "undefined"

    if isinstance(value, bool):
        return "boolean"

    if isinstance(value, (int, float)):
        return "number"

    if isinstance(value, str):
        return "string"

    return "function" if isinstance(value, _Bound) else "object"


def _strict_equal(left: object, right: object) -> bool:
    """Return whether JavaScript's `===` is true: two numbers, strings, or Booleans of the same value, or the same array or object."""

    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and left == right

    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return left == right

    if isinstance(left, str) and isinstance(right, str):
        return left == right

    return left is right


def _loose_equal(left: object, right: object) -> bool:
    """Return whether JavaScript's `==` is true, which converts between numbers, strings, and Booleans, and treats `null` and `undefined` as equal."""

    left_missing = left is None or left is _UNDEFINED
    right_missing = right is None or right is _UNDEFINED

    if left_missing or right_missing:
        return left_missing and right_missing

    if isinstance(left, (list, dict)) and isinstance(right, (list, dict)):
        return left is right

    first, second = _primitive(left), _primitive(right)

    if isinstance(first, str) and isinstance(second, str):
        return first == second

    return _number(first) == _number(second)


def _member(target: object, key: object) -> object:
    """Return a property of a value: a child of an object or array, a `length`, or a method; `undefined` where there is none."""

    name = _string(key)

    if isinstance(target, dict):
        own_key = _own_key(target, name)

        return _UNDEFINED if own_key is _MISSING else target[own_key]

    if isinstance(target, (list, str)) and name == "length":
        return len(target)

    if isinstance(target, (list, str)) and re.fullmatch(r"\d+", name):
        return target[int(name)] if int(name) < len(target) else _UNDEFINED

    if (isinstance(target, str) and name in _STRING_METHODS) or (isinstance(target, list) and name in _ARRAY_METHODS):
        return _Bound(target=target, name=name)

    if isinstance(target, _Regex) and name in ("test", "exec", "toString"):
        return _Bound(target=target, name=name)

    if isinstance(target, _Regex) and name in ("source", "flags"):
        return target.source if name == "source" else target.flags

    return _UNDEFINED


# endregion


# region === Methods ===
def _call(method: _Bound, arguments: list[object]) -> object:
    """Return the result of calling a method of a string, an array, or a regular expression."""

    target, name = method.target, method.name
    first = arguments[0] if arguments else _UNDEFINED

    if isinstance(target, _Regex):
        match = target.pattern.search(_string(first))

        if name == "test":
            return match is not None

        if name == "toString":
            return _string(target)

        return (
            None if match is None else [match[0], *(_UNDEFINED if group is None else group for group in match.groups())]
        )

    if isinstance(target, list):
        return _call_array(target, name, arguments)

    return _call_string(str(target), name, arguments)


def _position(arguments: list[object], index: int, default: int) -> int:
    """Return the argument of a method at `index` as a whole number, or `default` where it is left out or `undefined`."""

    value = arguments[index] if index < len(arguments) else _UNDEFINED

    return default if value is _UNDEFINED else _integer(value)


def _call_string(text: str, name: str, arguments: list[object]) -> object:
    """Return the result of calling a method of a string. A position outside the string counts as its nearer end, as in JavaScript."""

    first = arguments[0] if arguments else _UNDEFINED
    second = arguments[1] if len(arguments) > 1 else _UNDEFINED
    size = len(text)

    match name:
        case "includes":
            return _string(first) in text[min(max(_position(arguments, index=1, default=0), 0), size) :]

        case "startsWith":
            return text.startswith(_string(first), min(max(_position(arguments, index=1, default=0), 0), size))

        case "endsWith":
            return text[: min(max(_position(arguments, index=1, default=size), 0), size)].endswith(_string(first))

        case "indexOf":
            return text.find(_string(first), min(max(_position(arguments, index=1, default=0), 0), size))

        case "lastIndexOf":
            search = _string(first)

            # A position that is `NaN` searches the whole string.
            last = (
                size
                if second is not _UNDEFINED and math.isnan(_number(second))
                else _position(arguments, index=1, default=size)
            )

            return text.rfind(search, 0, min(max(last, 0), size) + len(search))

        case "toLowerCase" | "toUpperCase" | "trim" | "trimStart" | "trimEnd" | "toString":
            changes = {
                "toLowerCase": text.lower(),
                "toUpperCase": text.upper(),
                "trim": text.strip(),
                "trimStart": text.lstrip(),
                "trimEnd": text.rstrip(),
                "toString": text,
            }

            return changes[name]

        case "slice":
            return text[_position(arguments, index=0, default=0) : _position(arguments, index=1, default=size)]

        case "substring":
            start, end = _position(arguments, index=0, default=0), _position(arguments, index=1, default=size)
            low, high = sorted((min(max(start, 0), size), min(max(end, 0), size)))

            return text[low:high]

        case "charAt":
            index = _position(arguments, index=0, default=0)

            return text[index] if 0 <= index < size else ""

        case "at":
            index = _position(arguments, index=0, default=0)

            return text[index] if -size <= index < size else _UNDEFINED

        case "split":
            return _split(text, first, second)

        case "match" | "search":
            return _match(text, name, first)

        case "replace" | "replaceAll":
            pattern = (
                first
                if isinstance(first, _Regex)
                else _Regex(
                    pattern=re.compile(re.escape(_string(first))), source="", flags="g" if name == "replaceAll" else ""
                )
            )
            template = _string(second)

            return pattern.pattern.sub(
                lambda occurrence: _REPLACEMENT.sub(lambda token: _fill(token, occurrence), template),
                text,
                count=0 if "g" in pattern.flags else 1,
            )

        case "concat":
            return text + "".join(_string(argument) for argument in arguments)

        case "padStart" | "padEnd":
            fill = " " if second is _UNDEFINED else _string(second)
            missing = max(0, _position(arguments, index=0, default=0) - size)
            padding = (fill * missing)[:missing]

            return padding + text if name == "padStart" else text + padding

        case "repeat":
            return text * _position(arguments, index=0, default=0)

    raise ValueError(f"A JSONPath expression calls {name}, which Pristine SDK does not evaluate.")


def _fill(token: re.Match[str], match: re.Match[str]) -> str:
    """Return what a pattern of a JavaScript replacement string stands for in a match: `$$`, `$&`, `` $` ``, `$'`, a group such as `$1` or `$12`, or a named group such as `$<name>`. A pattern that names no group stands for itself."""

    code = token[1]
    groups = match.re.groups
    named = {"$": "$", "&": match[0], "`": match.string[: match.start()], "'": match.string[match.end() :]}

    if code in named:
        return named[code]

    if code.startswith("<"):
        return (match[code[1:-1]] or "") if code[1:-1] in match.re.groupindex else token[0]

    # A two-digit group that does not exist is taken as one digit and the next character, as JavaScript takes it.
    if len(code) == 2 and not 1 <= int(code) <= groups and 1 <= int(code[0]) <= groups:
        return (match[int(code[0])] or "") + code[1]

    return (match[int(code)] or "") if 1 <= int(code) <= groups else token[0]


def _split(text: str, separator: object, limit: object) -> list[str]:
    """Return a string split as JavaScript's `split` splits it: by a string, a regular expression, or into characters."""

    if isinstance(separator, _Regex):
        parts = separator.pattern.split(text)

    elif separator is _UNDEFINED:
        parts = [text]

    elif separator == "":
        parts = list(text)

    else:
        parts = text.split(_string(separator))

    return parts if limit is _UNDEFINED else parts[: _integer(limit)]


def _match(text: str, name: str, pattern: object) -> object:
    """Return what JavaScript's `match` or `search` returns for a regular expression, or for a string, which it takes as a regular expression: the match and its groups, every match, or a position."""

    regex = pattern if isinstance(pattern, _Regex) else _regex(_string(pattern), "")
    match = regex.pattern.search(text)

    if name == "search":
        return -1 if match is None else match.start()

    if "g" in regex.flags:
        return [each[0] for each in regex.pattern.finditer(text)] or None

    return None if match is None else [match[0], *(_UNDEFINED if group is None else group for group in match.groups())]


def _call_array(items: list[object], name: str, arguments: list[object]) -> object:
    """Return the result of calling a method of an array."""

    first = arguments[0] if arguments else _UNDEFINED

    match name:
        case "includes":
            return any(
                _strict_equal(item, first)
                or (
                    _typeof(item) == _typeof(first) == "number"
                    and math.isnan(_number(item))
                    and math.isnan(_number(first))
                )
                for item in items
            )

        case "indexOf" | "lastIndexOf":
            positions = [index for index, item in enumerate(items) if _strict_equal(item, first)]

            return -1 if not positions else positions[0 if name == "indexOf" else -1]

        case "join":
            glue = "," if first is _UNDEFINED else _string(first)

            return glue.join("" if item is None or item is _UNDEFINED else _string(item) for item in items)

        case "at":
            index = _position(arguments, index=0, default=0)

            return items[index] if -len(items) <= index < len(items) else _UNDEFINED

        case "slice":
            return items[_position(arguments, index=0, default=0) : _position(arguments, index=1, default=len(items))]

        case "concat":
            return [
                *items,
                *(item for argument in arguments for item in (argument if isinstance(argument, list) else [argument])),
            ]

    return _string(items)


# endregion
# endregion


# region ### JSONPath queries ###
_Step = tuple[str, object]
"""A step of a JSONPath query: what it does, such as `name` or `filter`, and what it does it with."""

type _Trail = tuple[object, object, _Trail] | None
"""Where a value is: its key or index, the value it is in, and where that value is; `None` for the root. Each step down adds one link, so no step copies the path above it."""

_Reached = tuple[object, _Trail, bool]
"""What a JSONPath query reaches: the value, where it is, and whether the value is the name of a property rather than its value."""

_SLICE = re.compile(r"(-?\d*):(-?\d*)(?::(\d*))?")
"""A slice of an array, such as `1:` or `0:10:2`."""

_TYPE_STEP = re.compile(r"@(\w+)\(\)")
"""A step that keeps a value of a type, such as `@string()`."""

_TYPES = (
    "null",
    "boolean",
    "number",
    "string",
    "integer",
    "undefined",
    "nonFinite",
    "scalar",
    "array",
    "object",
    "function",
    "other",
)
"""The types a step such as `@string()` can name."""


def _steps(path: str) -> list[_Step]:
    """Return the steps of a JSONPath Plus query, such as `$.paths./users.get.parameters[?(@.in == "query")]`."""

    path = path.strip()

    # A query may leave out the `$` that it starts from.
    if not path.startswith("$"):
        path = "$" + ("" if path[:1] in (".", "[") else ".") + path

    position = 1
    steps: list[_Step] = []

    while position < len(path):
        if path.startswith("..", position):
            steps.append(("deep", None))
            position += 2

            if path[position : position + 1] not in ("[", "."):
                position = _dotted(path, position, steps)

        elif path[position] == ".":
            position = _dotted(path, position + 1, steps)

        elif path[position] == "[":
            end = _closing(path, position)
            steps.append(_bracket(path[position + 1 : end].strip(), path))
            position = end + 1

        elif path[position] in "^~":
            steps.append(("parent" if path[position] == "^" else "names", None))
            position += 1

        elif (typed := _TYPE_STEP.match(path, position)) and typed[1] in _TYPES:
            steps.append(("type", typed[1]))
            position = typed.end()

        else:
            raise ValueError(f"The query {path} cannot be parsed at character {position}.")

    return steps


def _dotted(path: str, position: int, steps: list[_Step]) -> int:
    """Add the step of a property named after a dot, such as `get` or `/users/{id}`, and return where it ends. A name runs to the next `.`, `[`, `^`, `~`, or type step; a backtick before it makes it a literal name."""

    literal = path.startswith("`", position)
    end = position + literal

    while end < len(path) and path[end] not in ".[^~" and not _TYPE_STEP.match(path, end):
        end += 1

    name = path[position + literal : end]

    if not name:
        raise ValueError(f"The query {path} has an empty name at character {position}.")

    if literal:
        steps.append(("name", name))

    elif "," in name:
        steps.append(("union", [_part(part, path) for part in name.split(",")]))

    else:
        steps.append(_part(name, path))

    return end


def _closing(path: str, position: int) -> int:
    """Return where the bracket that opens at `position` closes, skipping brackets and parentheses inside it and anything quoted."""

    depth = 0
    quote = ""
    index = position

    while index < len(path):
        character = path[index]

        if quote and character == "\\":
            index += 1

        elif quote:
            quote = "" if character == quote else quote

        elif character in "'\"":
            quote = character

        elif character in "[(":
            depth += 1

        elif character in "])":
            depth -= 1

        if not quote and depth == 0:
            return index

        index += 1

    raise ValueError(f"The query {path} has a bracket at character {position} that does not close.")


def _bracket(inner: str, path: str) -> _Step:
    """Return the step of what is inside a bracket: a filter, a script, or one or more names, indexes, slices, and wildcards."""

    # A filter or script records whether it uses `@path`, which is built only then.
    if inner.startswith("?"):
        expression = inner[1:].strip()

        if not (expression.startswith("(") and expression.endswith(")")):
            raise ValueError(f"The query {path} has a filter that is not in parentheses.")

        return "filter", (_Script(expression[1:-1]).parse(), "@path" in expression)

    if inner.startswith("(") and inner.endswith(")"):
        return "script", (_Script(inner[1:-1]).parse(), "@path" in inner)

    parts = re.findall(r"""\s*((?:'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*"|[^,'"])+)""", inner)
    steps = [_quoted(part.strip(), path) for part in parts]

    if not steps:
        raise ValueError(f"The query {path} has an empty bracket.")

    return steps[0] if len(steps) == 1 else ("union", steps)


def _quoted(part: str, path: str) -> _Step:
    """Return the step of one part of a bracket: a quoted or backticked name, or what an unquoted part is."""

    if len(part) >= 2 and part[0] == part[-1] and part[0] in "'\"":
        return "name", _unescape(part[1:-1])

    if part.startswith("`"):
        return "name", part[1:]

    return _part(part, path)


def _part(part: str, path: str) -> _Step:
    """Return the step of an unquoted name: `*`, `$`, an index, a slice, or a property."""

    if part == "*":
        return "star", None

    if part == "$":
        return "root", None

    # A name with leading zeros, such as `007`, is a property and never an index.
    if _DIGITS.fullmatch(part) and str(int(part)) == part:
        return "index", int(part)

    if sliced := _SLICE.fullmatch(part):
        start, end, stride = (int(group) if group else None for group in sliced.groups())

        if stride == 0:
            raise ValueError(f"The query {path} has a slice with a step of 0.")

        return "slice", slice(start, end, stride)

    return "name", part


def _is_type(value: object, name: object) -> bool:
    """Return whether a value has a type that a step such as `@string()` keeps."""

    number = isinstance(value, (int, float)) and not isinstance(value, bool)
    checks = {
        "null": value is None,
        "boolean": isinstance(value, bool),
        "number": number,
        "string": isinstance(value, str),
        "integer": number and (isinstance(value, int) or (isinstance(value, float) and value.is_integer())),
        "nonFinite": isinstance(value, float) and not math.isfinite(value),
        "scalar": not isinstance(value, (dict, list)),
        "array": isinstance(value, list),
        "object": isinstance(value, (dict, list)) or value is None,
    }

    return checks.get(str(name), False)


def _keys(trail: _Trail) -> tuple[object, ...]:
    """Return the keys and indexes from the root to a place."""

    keys: list[object] = []

    while trail is not None:
        keys.append(trail[0])
        trail = trail[2]

    return tuple(reversed(keys))


def _path_text(trail: _Trail) -> str:
    """Return where a value is in the form JSONPath Plus uses for `@path`, such as `$['paths']['/users'][0]`."""

    return "$" + "".join(f"[{key}]" if re.fullmatch(r"[0-9*]+", str(key)) else f"['{key}']" for key in _keys(trail))


def _trace(steps: list[_Step], at: int, value: object, *, trail: _Trail, root: object, reached: list[_Reached]) -> None:
    """Follow the steps of a query from `at`, starting from a value, adding everything it reaches to `reached`."""

    if at == len(steps):
        reached.append((value, trail, False))

    else:
        _follow(steps[at], steps, at, value=value, trail=trail, root=root, reached=reached)


def _follow(
    step: _Step, steps: list[_Step], at: int, *, value: object, trail: _Trail, root: object, reached: list[_Reached]
) -> None:
    """Take one step of a query from a value, then follow the steps after it."""

    match step:
        case ("name" | "index", name):
            key = _own_key(value, name)

            if key is not _MISSING:
                _trace(
                    steps, at=at + 1, value=_child(value, key), trail=(key, value, trail), root=root, reached=reached
                )

        case ("star", _):
            for _, key, _ in _children(value, ""):
                _trace(
                    steps, at=at + 1, value=_child(value, key), trail=(key, value, trail), root=root, reached=reached
                )

        case ("deep", _):
            _trace(steps, at=at + 1, value=value, trail=trail, root=root, reached=reached)

            for _, key, _ in _children(value, ""):
                if isinstance(_child(value, key), (dict, list)):
                    _trace(
                        steps, at=at, value=_child(value, key), trail=(key, value, trail), root=root, reached=reached
                    )

        case ("parent", _) if trail is not None:
            _trace(steps, at=at + 1, value=trail[1], trail=trail[2], root=root, reached=reached)

        case ("names", _) if trail is not None:
            reached.append((trail[0], trail, True))

        case ("root", _):
            _trace(steps, at=at + 1, value=root, trail=None, root=root, reached=reached)

        case ("slice", slice() as part) if isinstance(value, list):
            for index in range(len(value))[part]:
                _trace(steps, at=at + 1, value=value[index], trail=(index, value, trail), root=root, reached=reached)

        # As in JSONPath Plus, a filter's `@parent` and `@parentProperty` are the value and key of what contains the array or object being filtered.
        case ("filter", (condition, bool() as uses_path)):
            for _, key, _ in _children(value, ""):
                child = _child(value, key)
                scope = {
                    "@": child,
                    "@property": key,
                    "@parent": trail[1] if trail is not None else None,
                    "@parentProperty": trail[0] if trail is not None else None,
                    "@root": root,
                    "@path": _path_text((key, value, trail)) if uses_path else None,
                }

                if _truthy(_evaluate(condition, scope)):
                    _trace(steps, at=at + 1, value=child, trail=(key, value, trail), root=root, reached=reached)

        # A script's `@property` and `@parentProperty` are both the key of the value it is applied to, as in JSONPath Plus.
        case ("script", (expression, bool() as uses_path)):
            scope = {
                "@": value,
                "@property": trail[0] if trail is not None else None,
                "@parent": trail[1] if trail is not None else None,
                "@parentProperty": trail[0] if trail is not None else None,
                "@root": root,
                "@path": _path_text(trail) if uses_path else None,
            }
            name = _evaluate(expression, scope)
            key = int(name) if isinstance(name, float) and name.is_integer() else name

            # A script returns the index or name of the child to take, such as `(@.length - 1)` for the last element.
            _follow(
                ("name", key if isinstance(key, int) and not isinstance(key, bool) else _string(key)),
                steps,
                at,
                value=value,
                trail=trail,
                root=root,
                reached=reached,
            )

        case ("type", name) if _is_type(value, name):
            _trace(steps, at=at + 1, value=value, trail=trail, root=root, reached=reached)

        case ("union", list() as parts):
            for part in parts:
                _follow(part, steps, at, value=value, trail=trail, root=root, reached=reached)


def _query(root: object, path: str) -> list[_Match]:
    """Return the matches of a JSONPath Plus query, such as `$.paths..parameters[?(@.name == "limit")]`, each once, in the order the query reaches them."""

    traced: list[_Reached] = []
    _trace(_steps(path), at=0, value=root, trail=None, root=root, reached=traced)
    matches: dict[str, _Match] = {}

    for _, trail, is_name in traced:
        if is_name:
            raise ValueError(
                f"The query {path} selects the names of properties with `~`, which are not places in the OpenAPI document."
            )

        pointer = "#" + "".join(f"/{_escape(key)}" for key in _keys(trail))
        matches.setdefault(pointer, (trail[1], trail[0], pointer) if trail is not None else (None, None, "#"))

    return list(matches.values())


def _pointers(root: object, path: str) -> list[str]:
    """Return the JSON pointers of a JSONPath query's matches."""

    return [match[2] for match in _query(root, path)]


# endregion


# region ### JMESPath queries ###
# region === Parsing ===
class _Hit(msgspec.Struct):
    """A value of a JMESPath query, with where it is in the OpenAPI document."""

    value: object
    """The value."""

    pointer: str | None
    """The JSON pointer of the value, or `None` for a value the query computes."""

    items: list[_Hit] | None = None
    """The hits that make up a list the query builds, such as a projection, so that each keeps its place."""


_NOTHING = _Hit(value=None, pointer=None)
"""JMESPath's `null`, which the query computes rather than finds."""

_JMES_TOKEN = re.compile(
    r"""
    \s*(?:
      (?P<number>-?\d+)
      | (?P<name>[A-Za-z_][A-Za-z0-9_]*)
      | (?P<quoted>"(?:[^"\\]|\\.)*")
      | (?P<raw>'(?:[^'\\]|\\.)*')
      | (?P<literal>`(?:[^`\\]|\\.)*`)
      | (?P<operator>\[\?|\[\]|\|\||&&|==|!=|<=|>=|[.*,:{}\[\]()@&|!<>])
    )
    """,
    re.VERBOSE,
)
"""A token of a JMESPath expression."""

_JMES_POWER = {
    "|": 1,
    "||": 2,
    "&&": 3,
    "==": 5,
    "!=": 5,
    "<": 5,
    "<=": 5,
    ">": 5,
    ">=": 5,
    "[]": 9,
    "*": 20,
    "[?": 21,
    ".": 40,
    "!": 45,
    "{": 50,
    "[": 55,
    "(": 60,
}
"""How tightly each JMESPath token binds the expressions beside it."""

_PROJECTION_STOP = 10
"""The binding power below which a token ends the right side of a projection."""

_JMES_FUNCTIONS = frozenset(
    {
        "abs",
        "avg",
        "ceil",
        "contains",
        "ends_with",
        "floor",
        "join",
        "keys",
        "length",
        "map",
        "max",
        "max_by",
        "merge",
        "min",
        "min_by",
        "not_null",
        "reverse",
        "sort",
        "sort_by",
        "starts_with",
        "sum",
        "to_array",
        "to_number",
        "to_string",
        "type",
        "values",
    }
)
"""The functions of JMESPath."""


class _Jmes:
    """A parser of JMESPath expressions, such as `paths."/cards".post.responses."200"` or `components.schemas.*[?type == 'object'] | [0]`."""

    def __init__(self, text: str) -> None:
        self.text = text
        """The expression."""

        self.tokens: list[tuple[str, object]] = []
        """The tokens of the expression, each as its kind and value, ending in an `end` token."""

        self.index = 0
        """The index of the next token."""

        position = 0

        while not _BLANK.match(text, position):
            match = _JMES_TOKEN.match(text, position)

            if match is None:
                raise ValueError(f"The JMESPath query {text} cannot be parsed at character {position}.")

            kind = str(match.lastgroup)
            self.tokens.append(_jmes_token(kind, match[kind]))
            position = match.end()

        self.tokens.append(("end", None))

    def peek(self, ahead: int = 0) -> str:
        """Return the kind of a coming token."""

        return self.tokens[min(self.index + ahead, len(self.tokens) - 1)][0]

    def take(self, kind: str | None = None) -> tuple[str, object]:
        """Consume the next token, which must be of `kind` where one is provided."""

        token = self.tokens[self.index]

        if kind is not None and token[0] != kind:
            raise ValueError(f"The JMESPath query {self.text} needs `{kind}` where it has `{token[0]}`.")

        self.index += 1

        return token

    def parse(self) -> tuple[object, ...]:
        """Return the syntax tree of the whole expression."""

        tree = self.expression(0)
        self.take("end")

        return tree

    def expression(self, power: int) -> tuple[object, ...]:
        """Return the syntax tree of the expression that starts here and binds more tightly than `power`."""

        left = self.prefix(self.take())

        while _JMES_POWER.get(self.peek(), 0) > power:
            left = self.infix(self.take()[0], left)

        return left

    def prefix(self, token: tuple[str, object]) -> tuple[object, ...]:
        """Return the syntax tree of an expression that starts with a token."""

        kind, value = token
        star = _JMES_POWER["*"]

        if kind == "quoted" and self.peek() == "(":
            raise ValueError(f"The JMESPath query {self.text} calls a quoted name as a function.")

        if kind == "[" and self.peek() in ("number", ":"):
            return self.indexed(("current",))

        if kind == "[" and self.peek() == "*" and self.peek(1) == "]":
            self.take("*")
            self.take("]")

            return "project", ("current",), self.projected(star)

        if kind == "(":
            inner = self.expression(0)
            self.take(")")

            return inner

        starts = {
            "literal": lambda: ("literal", value),
            "name": lambda: ("field", value),
            "quoted": lambda: ("field", value),
            "*": lambda: ("values", ("current",), self.projected(star)),
            "[?": lambda: self.filtered(("current",)),
            "{": self.object,
            "[]": lambda: ("project", ("flatten", ("current",)), self.projected(_JMES_POWER["[]"])),
            "!": lambda: ("not", self.expression(_JMES_POWER["!"])),
            "[": self.listed,
            "@": lambda: ("current",),
            "&": lambda: ("reference", self.expression(0)),
        }

        if kind not in starts:
            raise ValueError(f"The JMESPath query {self.text} cannot start an expression with `{kind}`.")

        return starts[kind]()

    def infix(self, kind: str, left: tuple[object, ...]) -> tuple[object, ...]:
        """Return the syntax tree of an operator applied to the expression on its left."""

        if kind == "." and self.peek() == "*":
            self.take("*")

            return "values", left, self.projected(_JMES_POWER["."])

        if kind == ".":
            return "sub", left, self.dotted(_JMES_POWER["."])

        if kind in ("|", "||", "&&"):
            return {"|": "pipe", "||": "or", "&&": "and"}[kind], left, self.expression(_JMES_POWER[kind])

        if kind in ("==", "!=", "<", "<=", ">", ">="):
            return "compare", kind, left, self.expression(_JMES_POWER[kind])

        if kind == "(":
            return self.called(left)

        if kind == "[?":
            return self.filtered(left)

        if kind == "[]":
            return "project", ("flatten", left), self.projected(_JMES_POWER["[]"])

        if kind == "[" and self.peek() in ("number", ":"):
            return self.indexed(left)

        if kind == "[":
            self.take("*")
            self.take("]")

            return "project", left, self.projected(_JMES_POWER["*"])

        raise ValueError(f"The JMESPath query {self.text} cannot continue with `{kind}`.")

    def called(self, left: tuple[object, ...]) -> tuple[object, ...]:
        """Return the syntax tree of a function call, whose `(` has been consumed."""

        if left[0] != "field" or left[1] not in _JMES_FUNCTIONS:
            raise ValueError(
                f"The JMESPath query {self.text} calls {left[1] if left[0] == 'field' else 'something'}, which is not a JMESPath function."
            )

        arguments: list[tuple[object, ...]] = []

        while self.peek() != ")":
            arguments.append(self.expression(0))

            if self.peek() == ",":
                self.take(",")

        self.take(")")

        return "call", left[1], arguments

    def projected(self, power: int) -> tuple[object, ...]:
        """Return the syntax tree of what a projection applies to each of its elements."""

        coming = self.peek()

        if _JMES_POWER.get(coming, 0) < _PROJECTION_STOP:
            return ("current",)

        if coming in ("[", "[?"):
            return self.expression(power)

        if coming == ".":
            self.take(".")

            return self.dotted(power)

        raise ValueError(f"The JMESPath query {self.text} cannot continue a projection with `{coming}`.")

    def dotted(self, power: int) -> tuple[object, ...]:
        """Return the syntax tree of what follows a dot: a name, a wildcard, a multi-select list, or a multi-select object."""

        coming = self.peek()

        if coming in ("name", "quoted", "*"):
            return self.expression(power)

        if coming == "[":
            self.take("[")

            return self.listed()

        if coming == "{":
            self.take("{")

            return self.object()

        raise ValueError(f"The JMESPath query {self.text} cannot follow a dot with `{coming}`.")

    def filtered(self, left: tuple[object, ...]) -> tuple[object, ...]:
        """Return the syntax tree of a filter projection, whose `[?` has been consumed."""

        condition = self.expression(0)
        self.take("]")
        right = ("current",) if self.peek() == "[]" else self.projected(_JMES_POWER["[?"])

        return "filter", left, right, condition

    def indexed(self, left: tuple[object, ...]) -> tuple[object, ...]:
        """Return the syntax tree of an index, or of a slice and the projection it starts, whose `[` has been consumed."""

        if self.peek() == "number" and self.peek(1) == "]":
            number = self.take("number")[1]
            self.take("]")

            return "index", left, number

        parts: list[int | None] = [None, None, None]
        part_index = 0

        while self.peek() != "]":
            if self.peek() == ":" and part_index == 2:
                raise ValueError(f"The JMESPath query {self.text} has a slice with more than three parts.")

            if self.peek() == ":":
                self.take(":")
                part_index += 1

            elif parts[part_index] is not None:
                raise ValueError(f"The JMESPath query {self.text} has two numbers in one part of a slice.")

            else:
                number = self.take("number")[1]
                parts[part_index] = number if isinstance(number, int) else None

        self.take("]")

        if parts[2] == 0:
            raise ValueError(f"The JMESPath query {self.text} has a slice with a step of 0.")

        return "project", ("slice", left, slice(*parts)), self.projected(_JMES_POWER["*"])

    def listed(self) -> tuple[object, ...]:
        """Return the syntax tree of a multi-select list, whose `[` has been consumed."""

        items = [self.expression(0)]

        while self.peek() == ",":
            self.take(",")
            items.append(self.expression(0))

        self.take("]")

        return "list", items

    def object(self) -> tuple[object, ...]:
        """Return the syntax tree of a multi-select object, whose `{` has been consumed."""

        pairs: list[tuple[object, tuple[object, ...]]] = []

        while True:
            kind, key = self.take()

            if kind not in ("name", "quoted"):
                raise ValueError(f"The JMESPath query {self.text} needs a key in a multi-select object.")

            self.take(":")
            pairs.append((key, self.expression(0)))

            if self.peek() == "}":
                self.take("}")

                return "object", pairs

            self.take(",")


def _jmes_token(kind: str, text: str) -> tuple[str, object]:
    """Return a token of a JMESPath expression as its kind and value: an operator is its own kind, and a raw string is a literal."""

    if kind == "operator":
        return text, None

    if kind == "number":
        return "number", int(text)

    if kind == "quoted":
        return "quoted", orjson.loads(text)

    if kind == "raw":
        return "literal", text[1:-1].replace("\\'", "'")

    if kind == "name":
        return "name", text

    # A literal that is not JSON is taken as a string, as JMESPath once allowed.
    literal = text[1:-1].replace("\\`", "`")

    try:
        return "literal", orjson.loads(literal)

    except orjson.JSONDecodeError:
        return "literal", literal.strip()


# endregion


# region === Evaluation ===
def _elements(hit: _Hit) -> list[_Hit]:
    """Return the hits of the elements of a list."""

    if hit.items is not None:
        return hit.items

    if not isinstance(hit.value, list):
        return []

    return [
        _Hit(value=item, pointer=None if hit.pointer is None else f"{hit.pointer}/{index}")
        for index, item in enumerate(hit.value)
    ]


def _built(items: list[_Hit]) -> _Hit:
    """Return a list the query builds from hits, keeping the place of each."""

    return _Hit(value=[item.value for item in items], pointer=None, items=items)


def _jmes_truthy(value: object) -> bool:
    """Return whether JMESPath treats a value as true: every value but `false`, `null`, and an empty string, list, or object."""

    return not (value is None or value is False or (isinstance(value, (str, list, dict)) and not value))


def _jmes_type(value: object) -> str:
    """Return the JMESPath type of a value."""

    if isinstance(value, bool):
        return "boolean"

    if isinstance(value, (int, float)):
        return "number"

    type_names = {str: "string", list: "array", dict: "object"}

    return next((name for python_type, name in type_names.items() if isinstance(value, python_type)), "null")


def _jmes_equal(left: object, right: object) -> bool:
    """Return whether two JSON values are equal, never treating a Boolean as a number."""

    if _jmes_type(left) != _jmes_type(right):
        return False

    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(
            _jmes_equal(left_item, right_item) for left_item, right_item in zip(left, right, strict=True)
        )

    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(_jmes_equal(item, right[key]) for key, item in left.items())

    return left == right


def _jmes_key(value: object) -> tuple[float, str]:
    """Return what a JMESPath sort orders a number or a string by."""

    return (float(value), "") if isinstance(value, (int, float)) else (0.0, str(value))


def _jmes_sortable(values: list[object]) -> bool:
    """Return whether every value is a number, or every value is a string, as a JMESPath sort needs."""

    return {_jmes_type(value) for value in values} in (set(), {"number"}, {"string"})


def _jmes_visit(tree: object, hit: _Hit) -> _Hit:
    """Return the value of a JMESPath syntax tree applied to a hit."""

    match tree:
        case ("current",):
            return hit

        case ("literal", value):
            return _Hit(value=value, pointer=None)

        case ("field", name):
            key = _own_key(hit.value, name) if isinstance(hit.value, dict) else _MISSING

            if key is _MISSING:
                return _NOTHING

            return _Hit(
                value=_child(hit.value, key), pointer=None if hit.pointer is None else f"{hit.pointer}/{_escape(key)}"
            )

        case ("sub", left, right) | ("pipe", left, right):
            return _jmes_visit(right, _jmes_visit(left, hit))

        case ("index", left, int() as number):
            elements = _elements(_jmes_visit(left, hit))

            return elements[number] if -len(elements) <= number < len(elements) else _NOTHING

        case ("slice", left, slice() as part):
            base = _jmes_visit(left, hit)

            return _built(_elements(base)[part]) if isinstance(base.value, list) else _NOTHING

        case ("project", left, right):
            base = _jmes_visit(left, hit)

            return _projection(_elements(base), right) if isinstance(base.value, list) else _NOTHING

        case ("values", left, right):
            base = _jmes_visit(left, hit)

            return _projection(_members(base), right) if isinstance(base.value, dict) else _NOTHING

        case ("filter", left, right, condition):
            base = _jmes_visit(left, hit)
            kept = [element for element in _elements(base) if _jmes_truthy(_jmes_visit(condition, element).value)]

            return _projection(kept, right) if isinstance(base.value, list) else _NOTHING

        case ("flatten", child):
            base = _jmes_visit(child, hit)
            flat = [
                inner
                for element in _elements(base)
                for inner in (_elements(element) if isinstance(element.value, list) else [element])
            ]

            return _built(flat) if isinstance(base.value, list) else _NOTHING

        case ("or", left, right):
            first = _jmes_visit(left, hit)

            return first if _jmes_truthy(first.value) else _jmes_visit(right, hit)

        case ("and", left, right):
            first = _jmes_visit(left, hit)

            return _jmes_visit(right, hit) if _jmes_truthy(first.value) else first

        case ("not", child):
            return _Hit(value=not _jmes_truthy(_jmes_visit(child, hit).value), pointer=None)

        case ("compare", str() as operator, left, right):
            return _Hit(
                value=_jmes_compare(operator, _jmes_visit(left, hit).value, _jmes_visit(right, hit).value), pointer=None
            )

        case ("list", list() as items) if hit.value is not None:
            return _built([_jmes_visit(item, hit) for item in items])

        case ("object", list() as pairs) if hit.value is not None:
            return _Hit(value={key: _jmes_visit(item, hit).value for key, item in pairs}, pointer=None)

        case ("list" | "object", _):
            return _NOTHING

        case ("call", str() as name, list() as arguments):
            return _jmes_call(
                name, [argument if argument[0] == "reference" else _jmes_visit(argument, hit) for argument in arguments]
            )

    raise ValueError(f"A JMESPath expression has an unknown part {tree!r}.")


def _members(hit: _Hit) -> list[_Hit]:
    """Return the hits of the values of an object."""

    if not isinstance(hit.value, dict):
        return []

    return [
        _Hit(value=item, pointer=None if hit.pointer is None else f"{hit.pointer}/{_escape(key)}")
        for key, item in hit.value.items()
    ]


def _projection(elements: list[_Hit], right: object) -> _Hit:
    """Return the list of what a projection's right side returns for each element, leaving out each `null`."""

    results = [_jmes_visit(right, element) for element in elements]

    return _built([result for result in results if result.value is not None])


def _jmes_compare(operator: str, left: object, right: object) -> object:
    """Return a JMESPath comparison: equality of any two values, or the order of two numbers, `null` for any other pair."""

    if operator in ("==", "!="):
        return _jmes_equal(left, right) == (operator == "==")

    if (
        isinstance(left, bool)
        or isinstance(right, bool)
        or not isinstance(left, (int, float))
        or not isinstance(right, (int, float))
    ):
        return None

    return {"<": left < right, "<=": left <= right, ">": left > right, ">=": left >= right}[operator]


# endregion


# region === Functions ===
def _jmes_call(name: str, arguments: list[object]) -> _Hit:
    """Return the value of a JMESPath function on its arguments, each a hit or an expression reference. A function that returns part of its input keeps where that part is."""

    values = [argument.value if isinstance(argument, _Hit) else argument for argument in arguments]
    computed = _jmes_compute(name, values)

    if computed is not _MISSING:
        return _Hit(value=computed, pointer=None)

    match name, arguments:
        case "not_null", [_, *_] as hits:
            return next((hit for hit in hits if isinstance(hit, _Hit) and hit.value is not None), _NOTHING)

        case "to_array", [_Hit() as hit]:
            return hit if isinstance(hit.value, list) else _built([hit])

        case "values", [_Hit(value=dict()) as hit]:
            return _built(_members(hit))

        case "reverse", [_Hit(value=str() as text)]:
            return _Hit(value=text[::-1], pointer=None)

        case "reverse", [_Hit(value=list()) as hit]:
            return _built(_elements(hit)[::-1])

        case "sort", [_Hit(value=list()) as hit] if _jmes_sortable([element.value for element in _elements(hit)]):
            return _built(sorted(_elements(hit), key=lambda element: _jmes_key(element.value)))

        case "map", [("reference", expression), _Hit(value=list()) as hit]:
            return _built([_jmes_visit(expression, element) for element in _elements(hit)])

        case "sort_by" | "max_by" | "min_by", [_Hit(value=list()) as hit, ("reference", expression)]:
            elements = _elements(hit)
            keys = [_jmes_visit(expression, element).value for element in elements]

            if not _jmes_sortable(keys):
                raise ValueError(
                    f"The JMESPath function {name} needs its expression to return all numbers or all strings."
                )

            indexes = range(len(elements))

            if name == "sort_by":
                return _built([elements[index] for index in sorted(indexes, key=lambda index: _jmes_key(keys[index]))])

            # Of elements that tie, the first is returned, as in the JMESPath reference implementation.
            best = (max if name == "max_by" else min)(indexes, key=lambda index: _jmes_key(keys[index]), default=None)

            return _NOTHING if best is None else elements[best]

    types = ", ".join(_jmes_type(value) if not isinstance(value, tuple) else "expression" for value in values)

    raise ValueError(
        f"The JMESPath function {name} cannot take {f'arguments of the types {types}' if values else 'no arguments'}."
    )


def _jmes_compute(name: str, values: list[object]) -> object:
    """Return the value of a JMESPath function that computes a new value, or `_MISSING` for one that returns part of its input or whose arguments do not fit."""

    match name, values:
        case "abs" | "ceil" | "floor", [int() | float() as number] if not isinstance(number, bool):
            return {"abs": abs, "ceil": math.ceil, "floor": math.floor}[name](number)

        case "avg" | "sum", [list() as numbers] if all(_jmes_type(item) == "number" for item in numbers):
            total = sum(item for item in numbers if isinstance(item, (int, float)))

            return total if name == "sum" else (total / len(numbers) if numbers else None)

        case "contains", [str() as subject, search]:
            return isinstance(search, str) and search in subject

        case "contains", [list() as subject, search]:
            return any(_jmes_equal(item, search) for item in subject)

        case "starts_with", [str() as text, str() as prefix]:
            return text.startswith(prefix)

        case "ends_with", [str() as text, str() as suffix]:
            return text.endswith(suffix)

        case "join", [str() as glue, list() as parts] if all(isinstance(part, str) for part in parts):
            return glue.join(str(part) for part in parts)

        case "keys", [dict() as mapping]:
            return list(mapping)

        case "length", [str() | list() | dict() as sized]:
            return len(sized)

        case "max" | "min", [list() as items] if _jmes_sortable(items):
            return (max if name == "max" else min)(items, key=_jmes_key, default=None)

        case "merge", [*objects] if objects and all(isinstance(item, dict) for item in objects):
            return {key: item for mapping in objects if isinstance(mapping, dict) for key, item in mapping.items()}

        case "to_string", [str() as text]:
            return text

        case "to_string", [value] if not isinstance(value, tuple):
            return orjson.dumps(value).decode()

        case "to_number", [value] if not isinstance(value, tuple):
            return _jmes_number(value)

        case "type", [value] if not isinstance(value, tuple):
            return _jmes_type(value)

    return _MISSING


def _jmes_number(value: object) -> object:
    """Return a value as a number, as JMESPath's `to_number` returns it, or `null`."""

    if _jmes_type(value) == "number" or not isinstance(value, str):
        return value if _jmes_type(value) == "number" else None

    try:
        return int(value) if _DIGITS.fullmatch(value) else float(value)

    except ValueError:
        return None


def _jmes_query(root: object, expression: str) -> list[str]:
    """Return the JSON pointers of what a JMESPath query selects: each element of a list it builds, such as a projection, or the one value it returns."""

    selected = _jmes_visit(_Jmes(expression).parse(), _Hit(value=root, pointer="#"))
    pointers: list[str] = []

    for hit in selected.items if selected.items is not None else [selected]:
        if hit.pointer is not None:
            pointers.append(hit.pointer)

        elif hit.value is not None:
            raise ValueError(
                f"The JMESPath query {expression} selects a value it computes, not a place in the OpenAPI document."
            )

    return pointers


# endregion
# endregion


# region ### Transforms ###
def _fingerprint(node: object, prints: dict[int, int]) -> int:
    """Return a hash of a JSON value that equal values share, recording by `id` the hash of it and of every value inside it, so that each value is hashed once."""

    if isinstance(node, dict):
        hashed = hash(("object", frozenset((key, _fingerprint(item, prints)) for key, item in node.items())))

    elif isinstance(node, list):
        hashed = hash(("array", tuple(_fingerprint(item, prints) for item in node)))

    else:
        hashed = hash(("scalar", node))

    prints[id(node)] = hashed

    return hashed


def _targets(root: object, target: object) -> list[_Match]:
    """Return the matches of a transform's target: a query, a list of queries, or the schemas equal to a template."""

    matches: list[_Match] = []

    for item in target if isinstance(target, list) else [target]:
        if isinstance(item, str):
            matches += _query(root, item)

        elif isinstance(item, dict) and "matches_schema" in item:
            templates = _query(root, str(item["matches_schema"]))

            if len(templates) != 1:
                raise ValueError(f"{item['matches_schema']} matches {len(templates)} schemas, not one.")

            template = _value(templates[0], root)
            ignore_paths = item.get("ignore") or []
            ignored = {
                pointer
                for path in ([ignore_paths] if isinstance(ignore_paths, str) else ignore_paths)
                for pointer in _pointers(root, path)
            }
            prints: dict[int, int] = {}
            _fingerprint(root, prints)

            # Only a value with the template's hash can equal it, so the deep comparison, which never takes `true` for 1, runs on those alone.
            matches += [
                match
                for match in _descendants(root, "#")
                if match[2] not in ignored
                and prints[id(_value(match, root))] == prints[id(template)]
                and _jmes_equal(_value(match, root), template)
            ]

        else:
            raise ValueError(
                f"The transform target {item!r} is neither a JSONPath query nor a `matches_schema` template."
            )

    # A place that several items of the target reach is changed once.
    return list({match[2]: match for match in matches}.values())


def _deep_merge(base: object, extra: object) -> object:
    """Return a deep merge of two values, `extra` winning where both are not mappings."""

    if isinstance(base, dict) and isinstance(extra, dict):
        merged = dict(base)

        for key, item in extra.items():
            merged[key] = _deep_merge(base.get(key), item) if key in base else copy.deepcopy(item)

        return merged

    return copy.deepcopy(extra)


def _apply(root: dict[str, object], transform: dict[str, object]) -> bool:
    """Apply a transform of the config to the OpenAPI document, in place, and return whether its target matched anything, as one that matches nothing changes nothing."""

    command = transform.get("command")
    args = transform.get("args") or {}

    if not isinstance(args, dict):
        raise ValueError(f"The arguments of the {command} transform are not a mapping.")

    if command in ("copy", "move"):
        _relocate(root, str(command), args)

        return True

    if command not in ("update", "append", "merge", "remove"):
        raise ValueError(f"Unknown transform command {command}.")

    matches = _targets(root, args.get("target"))
    new = args.get("value")

    if not matches:
        return False

    if command == "update":
        _update(matches, new, template=bool(args.get("template")))

    elif command == "append":
        _append(matches, new)

    elif command == "merge":
        for parent, key, pointer in matches:
            if not isinstance(_value((parent, key, pointer), root), dict) or not isinstance(new, dict):
                raise ValueError(f"The merge target {pointer} and the value merged into it must both be objects.")

            _put(parent, key, _deep_merge(_child(parent, key), new))

    else:
        _remove(root, matches, args.get("keys") or [])

    return True


def _update(matches: list[_Match], new: object, *, template: bool) -> None:
    """Replace the value of each match with a copy of `new`; with `template`, the value is a string whose `{{value}}` stands for each target's current string."""

    if template and (not isinstance(new, str) or "{{value}}" not in new):
        raise ValueError("A templated update needs a string value with `{{value}}` in it.")

    for parent, key, pointer in matches:
        current = _child(parent, key) if parent is not None else None

        if template and not isinstance(current, str):
            raise ValueError(f"The templated update target {pointer} is not a string.")

        _put(parent, key, str(new).replace("{{value}}", str(current)) if template else copy.deepcopy(new))


def _append(matches: list[_Match], new: object) -> None:
    """Add `new` to each matched array, or its properties to each matched object, which must not have them yet."""

    for parent, key, pointer in matches:
        node = _child(parent, key) if parent is not None else None

        if isinstance(node, list):
            node.extend(copy.deepcopy(new) if isinstance(new, list) else [copy.deepcopy(new)])

        elif isinstance(node, dict) and isinstance(new, dict):
            for name, item in new.items():
                if name in node:
                    raise ValueError(
                        f"{pointer} already has {name}, so the OpenAPI document may have been fixed; `merge` overwrites it."
                    )

                node[name] = copy.deepcopy(item)

        else:
            raise ValueError(
                f"The append target {pointer} must be an array, or an object to which an object is appended."
            )


def _remove(root: object, matches: list[_Match], keys: object) -> None:
    """Remove each match, or only the named keys of a match that is an object."""

    names = keys if isinstance(keys, list) else [keys]

    # Matches are removed deepest first and, within an array, highest index first, so that removing one never shifts another's index.
    order = sorted(
        matches, key=lambda match: (match[2].count("/"), match[1] if isinstance(match[1], int) else -1), reverse=True
    )

    for parent, key, pointer in order:
        node = _value((parent, key, pointer), root)

        if names and isinstance(node, dict):
            for name in names:
                node.pop(name, None)

        elif parent is None:
            raise ValueError("A transform cannot remove the whole OpenAPI document.")

        else:
            _drop(parent, key)


def _relocate(root: dict[str, object], command: str, args: dict[str, object]) -> None:
    """Copy the one value that `from` matches to each destination of `to`, and with `move` remove it from where it was."""

    if not isinstance(args.get("from"), str) or args.get("to") is None:
        raise ValueError(f"The {command} transform needs `from` and `to`.")

    sources = _query(root, str(args["from"]))

    if len(sources) != 1:
        raise ValueError(f"{args['from']} matches {len(sources)} values, not one.")

    source = _value(sources[0], root)
    destinations = args["to"]

    for destination in destinations if isinstance(destinations, list) else [destinations]:
        _place(root, destination, source)

    parent, key, _ = sources[0]

    # A move whose destination is the source itself leaves the value there.
    if (
        command == "move"
        and parent is not None
        and _own_key(parent, key) is not _MISSING
        and _child(parent, key) is source
    ):
        _drop(parent, key)


def _place(root: object, destination: object, item: object) -> None:
    """Set a copy of a value at a destination query, creating its last property if its parent exists; a new array index cannot be created, but an object can get a property named by digits, such as a `404` response."""

    if isinstance(destination, dict):
        for parent, key, _ in _targets(root, [destination]):
            _put(parent, key, copy.deepcopy(item))

        return

    path = str(destination)
    matches = _query(root, path)

    for parent, key, _ in matches:
        _put(parent, key, copy.deepcopy(item))

    steps = _steps(path)

    if matches:
        return

    if not steps or steps[-1][0] not in ("name", "index"):
        raise ValueError(f"{path} does not exist, and only a property, not an array index, can be created.")

    parents: list[_Reached] = []
    _trace(steps[:-1], at=0, value=root, trail=None, root=root, reached=parents)

    if not parents:
        raise ValueError(f"The parent of {path} does not exist.")

    for parent, _, _ in parents:
        if not isinstance(parent, dict):
            raise ValueError(f"The parent of {path} is not an object, so {steps[-1][1]} cannot be created in it.")

        parent[str(steps[-1][1])] = copy.deepcopy(item)


# endregion
