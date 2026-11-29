"""Tool registry.

A tool module exports either SCHEMA + run(input) (one tool) or
SCHEMAS + run(name, input) (a group). Every run returns a string.
"""
from . import clock, memory_tools

_TOOLS = {}   # name -> (schema, callable(input) -> str)

for _m in (clock,):
    _TOOLS[_m.SCHEMA["name"]] = (_m.SCHEMA, _m.run)
for _m in (memory_tools,):
    for _s in _m.SCHEMAS:
        _TOOLS[_s["name"]] = (_s, lambda inp, _n=_s["name"], _r=_m.run: _r(_n, inp))

TOOL_SCHEMAS = [schema for schema, _ in _TOOLS.values()]


def run_tool(name: str, tool_input: dict) -> str:
    # Tool output is DATA for the model. It never triggers an action by itself.
    if name not in _TOOLS:
        return f"error: unknown tool {name}"
    try:
        return _TOOLS[name][1](tool_input)
    except Exception as e:  # a broken tool must not kill the loop
        return f"error: {e}"
