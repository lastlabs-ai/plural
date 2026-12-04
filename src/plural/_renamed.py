"""Errors for renamed and moved names: each old name fails, naming its replacement.

Nothing here makes an old name work. The tables exist only to say what to use
instead.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, NoReturn


def renamed(old: str, new: str) -> str:
    """The message for a renamed or moved name.

    Returns:
        ``"<old> is now <new>"``.
    """
    return f"{old} is now {new}"


def refuse_renamed_keys(value: Any, renames: Mapping[str, str], owner: str) -> Any:
    """Refuse a mapping that uses an old key.

    Returns:
        ``value`` unchanged.

    Raises:
        ValueError: Naming the first old key and its replacement.
    """
    if isinstance(value, Mapping):
        for old, new in renames.items():
            if old in value:
                raise ValueError(renamed(f"{owner}.{old}", f"{owner}.{new}"))
    return value


def renamed_attribute(old: str, new: str) -> Any:
    """A property under ``old`` that fails, naming ``new``.

    Returns:
        A property for the class body.
    """

    def get(self: Any) -> NoReturn:
        owner = type(self).__name__
        raise AttributeError(renamed(f"{owner}.{old}", f"{owner}.{new}"))

    return property(get, doc=f"Renamed: use ``{new}``.")


def removed_attribute(old: str, instead: str) -> Any:
    """A property under ``old``, which was removed, that fails saying what to use instead.

    Returns:
        A property for the class body.
    """

    def get(self: Any) -> NoReturn:
        raise AttributeError(f"{type(self).__name__}.{old} was removed; {instead}")

    return property(get, doc=f"Removed: {instead}.")


def module_getattr(module: str, renames: Mapping[str, str]) -> Callable[[str], NoReturn]:
    """A module ``__getattr__`` that names the replacement of each old name.

    Args:
        module: The module's import name, for messages.
        renames: Old name to where its replacement now lives, such as
            ``"plural.hosted.Client"``.

    Returns:
        The ``__getattr__`` function to assign in the module.
    """

    def __getattr__(name: str) -> NoReturn:
        new = renames.get(name)
        if new is None:
            raise AttributeError(f"module {module!r} has no attribute {name!r}")
        raise AttributeError(renamed(f"{module}.{name}", new))

    return __getattr__


__all__ = [
    "module_getattr",
    "refuse_renamed_keys",
    "removed_attribute",
    "renamed",
    "renamed_attribute",
]
