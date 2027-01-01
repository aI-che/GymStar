"""Defence in depth for NFR-06: mask inline SQL string literals before storage.

All raw SQL must be parameterised (docs/01 §5); any literal that slips into a template is
still replaced by '?'. Standard, E'' (backslash escapes) and dollar-quoted strings are
masked; quoted identifiers and comments are kept, `%s` placeholders are untouched.
"""

import re

_TOKEN = re.compile(
    r"""
      (?P<ident>"(?:[^"]|"")*")                          # quoted identifier: keep
    | (?P<line>--[^\n\r]*)                                # line comment (ends at \n or \r): keep
    | (?P<block>/\*.*?\*/)                                # block comment: keep
    | (?<![A-Za-z0-9_$])[Ee]'(?:[^'\\]|\\.|'')*(?:'|\Z)   # E'' string (also unterminated)
    | \$(?P<tag>[A-Za-z_][A-Za-z0-9_]*|)\$.*?\$(?P=tag)\$ # dollar-quoted string
    | '(?:[^']|'')*(?:'|\Z)                              # standard string (also unterminated)
    """,
    re.DOTALL | re.VERBOSE,
)


def _replace(match: re.Match[str]) -> str:
    if match.group("ident") or match.group("line") or match.group("block"):
        return match.group(0)
    return "'?'"


def mask_literals(sql: str) -> str:
    return _TOKEN.sub(_replace, sql)
