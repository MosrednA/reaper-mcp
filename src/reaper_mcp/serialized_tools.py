"""One ordered REAPER command stream per server; reapy's socket is not multiplexed."""
from collections.abc import Callable
from functools import wraps
from threading import RLock
from typing import ParamSpec, TypeVar

from reaper_mcp.undo import EDIT_TOOLS, batched, undoable

P = ParamSpec("P")
T = TypeVar("T")
_lock = RLock()


def serialized(function: Callable[P, T]) -> Callable[P, T]:
    @wraps(function)
    def call(*args: P.args, **kwargs: P.kwargs) -> T:
        with _lock:
            return function(*args, **kwargs)
    return call


class SerializedTools:
    def __init__(self, server):
        self.server = server

    def tool(self, **options):
        def register(function):
            if function.__name__ in EDIT_TOOLS:
                function = undoable(function)
            elif function.__name__.startswith(("get_", "list_")):
                function = batched(function)
            return self.server.tool(**options)(serialized(function))
        return register
