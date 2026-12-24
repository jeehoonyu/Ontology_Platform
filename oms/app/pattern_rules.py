"""One way to read a property's pattern and its flags (I28).

A property's `pattern` is searched for in a string value. SHACL lets a shape add
`sh:flags`, the flags of XPath's `fn:matches` (XPath and XQuery Functions 3.1, 5.6.2):
`i` (case-insensitive), `m` (multi-line), `s` (dot matches newline), `q` (the
pattern is literal text) and `x` (whitespace in the pattern is ignored). The first
four mean here what they mean there and are kept as `pattern_flags`. `x` is not
carried: Python's verbose mode also reads `#` as the start of a comment, which XPath
does not, so the same pattern could match different text.

Every reader of a pattern (a write, the health run, package validation) compiles it
here, so a flag means the same thing everywhere.
"""
from __future__ import annotations

import re
from typing import Any, Optional

FLAGS = {"i": re.IGNORECASE, "m": re.MULTILINE, "s": re.DOTALL}
SUPPORTED = frozenset(FLAGS) | {"q"}


def unsupported_flags(flags: Any) -> str:
    """The characters of `flags` this platform does not carry, in order; "" when all are."""
    return "".join(character for character in str(flags or "") if character not in SUPPORTED)


def compile_pattern(pattern: Any, flags: Optional[Any] = None) -> "re.Pattern[str]":
    """The compiled pattern. Raises `re.error` for a pattern Python cannot run, and
    `ValueError` for a flag it does not carry."""
    text, flag_text = str(pattern), str(flags or "")
    bad = unsupported_flags(flag_text)
    if bad:
        raise ValueError(f"pattern flags {bad!r} are not supported (use i, m, s or q)")
    if "q" in flag_text:
        text = re.escape(text)
    value = 0
    for character in flag_text:
        value |= FLAGS.get(character, 0)
    return re.compile(text, value)
