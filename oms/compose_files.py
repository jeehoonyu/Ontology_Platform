"""Read Compose files the way `docker compose -f a -f b` merges them, for the tests that hold them.

`yaml.safe_load` refuses Compose's merge tags (`!reset`, `!override`), and reading through the
tags loses what they mean: a later file's `ports` is appended to an earlier one's unless it is
tagged, so `ports: []` in an overlay changes nothing. `load` keeps the tag on the value it
marks; `merged_ports` and `merged_profiles` apply Compose's rule for those two keys.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

import yaml


class Tagged:
    """A value an overlay marked `!reset` or `!override`. Neither appends: `!override` replaces
    the key with the value, and `!reset` clears the key whatever value it carries."""

    def __init__(self, tag: str, value: Any):
        self.tag = tag
        self.value = value

    def __repr__(self) -> str:
        return f"{self.tag} {self.value!r}"

    def replacement(self) -> List[Any]:
        return [] if self.tag == "!reset" else list(plain(self.value) or [])


class _Loader(yaml.SafeLoader):
    pass


def _tagged(loader: yaml.SafeLoader, suffix: str, node: yaml.Node) -> Tagged:
    if isinstance(node, yaml.MappingNode):
        value: Any = loader.construct_mapping(node, deep=True)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    else:
        value = loader.construct_scalar(node)
    return Tagged("!" + suffix, value)


_Loader.add_multi_constructor("!", _tagged)


def load(path: Path) -> Dict[str, Any]:
    return yaml.load(Path(path).read_text(encoding="utf-8"), Loader=_Loader) or {}


def plain(value: Any) -> Any:
    """The value with the merge tags read through, for checks of one file on its own."""
    if isinstance(value, Tagged):
        return plain(value.value)
    if isinstance(value, dict):
        return {key: plain(item) for key, item in value.items()}
    if isinstance(value, list):
        return [plain(item) for item in value]
    return value


def services(path: Path) -> Dict[str, Any]:
    return plain(load(path).get("services") or {})


def _service_names(files: List[Dict[str, Any]]) -> List[str]:
    names: List[str] = []
    for model in files:
        for name in (model.get("services") or {}):
            if name not in names:
                names.append(name)
    return names


def merged_ports(*paths: Path) -> Dict[str, List[Any]]:
    """Each service's `ports` once every file is applied in order."""
    files = [load(path) for path in paths]
    out: Dict[str, List[Any]] = {}
    for name in _service_names(files):
        ports: List[Any] = []
        for model in files:
            service = (model.get("services") or {}).get(name) or {}
            if "ports" not in service:
                continue
            value = service["ports"]
            if isinstance(value, Tagged):
                ports = value.replacement()
            else:
                ports += list(value or [])
        out[name] = ports
    return out


def merged_profiles(*paths: Path) -> Dict[str, List[str]]:
    files = [load(path) for path in paths]
    out: Dict[str, List[str]] = {}
    for name in _service_names(files):
        profiles: List[str] = []
        for model in files:
            value = ((model.get("services") or {}).get(name) or {}).get("profiles")
            if isinstance(value, Tagged):
                profiles = value.replacement()
            elif value:
                profiles += [item for item in value if item not in profiles]
        out[name] = profiles
    return out
