"""Tool registry.

A tool module exports either
  SCHEMA + run(input) + TIER                       (one tool), or
  SCHEMAS + run(name, input) + TIERS {name: tier}  (a group).
Optional: UNTRUSTED (bool, or a set of names) for tools whose output carries outside
content (email, web, ...), and describe(name, input) -> "send an email to Dana"
for the spoken confirm question. Tiers are explained in brain/safety.py; a tool with
no tier is treated as confirm. Every run returns a string.
"""
from dataclasses import dataclass
from typing import Callable

from ..safety import TIERS
from . import clock, memory_tools


@dataclass
class Tool:
    schema: dict
    run: Callable[[dict], str]
    tier: str = "confirm"
    untrusted: bool = False
    describe: Callable[[dict], str] | None = None


_TOOLS: dict[str, Tool] = {}


def register(schema: dict, run: Callable[[dict], str], tier: str | None = None,
             untrusted: bool = False, describe: Callable[[dict], str] | None = None) -> None:
    tier = tier or "confirm"                     # fail safe: undeclared = needs a yes
    if tier not in TIERS:
        raise ValueError(f"{schema['name']}: tier must be one of {TIERS}")
    _TOOLS[schema["name"]] = Tool(schema, run, tier, untrusted, describe)


for _m in (clock,):
    register(_m.SCHEMA, _m.run, getattr(_m, "TIER", None), bool(getattr(_m, "UNTRUSTED", False)),
             getattr(_m, "describe", None))
for _m in (memory_tools,):
    _untrusted = getattr(_m, "UNTRUSTED", set())
    _describe = getattr(_m, "describe", None)
    for _s in _m.SCHEMAS:
        _n = _s["name"]
        register(_s, lambda inp, _n=_n, _r=_m.run: _r(_n, inp), getattr(_m, "TIERS", {}).get(_n),
                 _n in _untrusted, (lambda inp, _n=_n, _d=_describe: _d(_n, inp)) if _describe else None)


def get_tool(name: str) -> Tool | None:
    return _TOOLS.get(name)


def tool_schemas() -> list[dict]:
    return [t.schema for t in _TOOLS.values()]


def run_tool(name: str, tool_input: dict) -> str:
    """Run a tool with no safety checks: the agent decides *whether* to call this."""
    if name not in _TOOLS:
        return f"error: unknown tool {name}"
    try:
        return _TOOLS[name].run(tool_input)
    except Exception as e:  # a broken tool must not kill the loop
        return f"error: {e}"
