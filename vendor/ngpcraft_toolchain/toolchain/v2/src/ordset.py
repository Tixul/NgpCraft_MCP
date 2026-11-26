from __future__ import annotations

from typing import Iterable, Iterator

class OrderedSet(dict):

    __slots__ = ()

    def __init__(self, items: Iterable | None = None) -> None:
        if items:
            dict.__init__(self, dict.fromkeys(items))
        else:
            dict.__init__(self)

    def add(self, x) -> None:
        self[x] = None

    def discard(self, x) -> None:
        dict.pop(self, x, None)

    def update(self, items: Iterable) -> None:
        dict.update(self, dict.fromkeys(items))

    def __ior__(self, other: Iterable) -> "OrderedSet":
        self.update(other)
        return self

    def __or__(self, other: Iterable) -> "OrderedSet":
        r = OrderedSet(self)
        r.update(other)
        return r

    def __ror__(self, other: Iterable) -> "OrderedSet":
        r = OrderedSet(other)
        r.update(self)
        return r

    def __sub__(self, other) -> "OrderedSet":
        r = OrderedSet()
        dict.update(r, {x: None for x in self if x not in other})
        return r

    def __rsub__(self, other) -> "OrderedSet":
        r = OrderedSet()
        dict.update(r, {x: None for x in other if x not in self})
        return r

    def __and__(self, other) -> "OrderedSet":
        r = OrderedSet()
        dict.update(r, {x: None for x in self if x in other})
        return r

    def __rand__(self, other) -> "OrderedSet":
        r = OrderedSet()
        dict.update(r, {x: None for x in other if x in self})
        return r

    def __repr__(self) -> str:
        return f"OrderedSet({list(self)!r})"

    def __eq__(self, other) -> bool:
        if isinstance(other, OrderedSet):
            return self.keys() == other.keys()
        if isinstance(other, (set, frozenset)):
            return set(self) == other
        return NotImplemented

    def __ne__(self, other) -> bool:
        r = self.__eq__(other)
        return r if r is NotImplemented else not r

    def __hash__(self):
        raise TypeError("OrderedSet n'est pas hachable")
