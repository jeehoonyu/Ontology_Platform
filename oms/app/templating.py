"""Fill a user-written `{name}` template without letting the template reach into Python.

Logic blocks, action mutations, Slate `format` steps, Notepad templates and eval graders let a
user write a template that is filled with `str.format`. That is more than substitution:
`{value.__class__.__mro__}` walks from a value into Python's object graph and prints what it
finds, and `{value:>999999999}` asks for a string a billion characters wide in the request
thread. `fill` keeps what templates are for -- a name, a `[key]` into a dict or `[index]` into a list, a
conversion and an ordinary format spec such as `{price:.2f}` -- and refuses the rest with the
same exceptions a bad template already raised, so each caller's existing handling still applies.
"""
import re
import string
from typing import Any, Mapping

MAX_WIDTH = 1000
_NUMBERS = re.compile(r"\d+")


class _SafeFormatter(string.Formatter):
    def get_field(self, field_name: str, args: Any, kwargs: Mapping[str, Any]):
        first, rest = _field_split(field_name)
        value = self.get_value(first, args, kwargs)
        for is_attribute, key in rest:
            # An attribute is how a template walks out of the data: `.__class__`, or `.metadata`
            # on a database row. Only a key into a dict, or an index into a list, is followed.
            if is_attribute:
                raise ValueError(f"template field '{field_name}' is not allowed")
            if isinstance(value, Mapping) or (isinstance(value, (list, tuple)) and isinstance(key, int)):
                value = value[key]
            else:
                raise ValueError(f"template field '{field_name}' is not allowed")
        return value, first

    def format_field(self, value: Any, format_spec: str) -> Any:
        if any(int(number) > MAX_WIDTH for number in _NUMBERS.findall(format_spec or "")):
            raise ValueError(f"template format '{format_spec}' is wider than {MAX_WIDTH}")
        return super().format_field(value, format_spec)


def _field_split(field_name: str):
    import _string
    return _string.formatter_field_name_split(field_name)


_FORMATTER = _SafeFormatter()


def fill(template: Any, values: Mapping[str, Any]) -> str:
    """`str(template).format(**values)`, without attribute access or oversized widths."""
    return _FORMATTER.vformat(str(template), (), dict(values))
