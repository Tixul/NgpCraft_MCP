from __future__ import annotations

from dataclasses import dataclass, field
from enum import IntEnum
from typing import Optional

from .keywords import hash_name

class MacroKind(IntEnum):
    OPERATOR_DEFINED = -8
    MAGIC_LINE = -6
    MAGIC_FILE = -5
    MAGIC_DATE = -4
    MAGIC_TIME = -3
    STATIC_BODY = -2
    USER_CLI = -1
    USER_SOURCE = 0

@dataclass(slots=True)
class Macro:
    name: str
    body: str = ""
    kind: MacroKind = MacroKind.USER_SOURCE
    params: Optional[list[str]] = None
    purgeable_by_dash_u: bool = False
    hash_byte: int = field(default=0, init=False)

    def __post_init__(self) -> None:
        self.hash_byte = hash_name(self.name)

    @property
    def is_function_like(self) -> bool:
        return self.params is not None

    @property
    def is_builtin(self) -> bool:
        return self.kind < MacroKind.USER_SOURCE

class MacroTable:

    NUM_BUCKETS = 32

    def __init__(self) -> None:
        self._buckets: list[list[Macro]] = [[] for _ in range(self.NUM_BUCKETS)]
        self._count = 0

    def _bucket_index(self, name: str) -> int:
        return hash_name(name) % self.NUM_BUCKETS

    def define(self, macro: Macro) -> Optional[Macro]:
        idx = self._bucket_index(macro.name)
        bucket = self._buckets[idx]
        for i, m in enumerate(bucket):
            if m.name == macro.name:
                old = bucket[i]
                bucket[i] = macro
                return old
        bucket.insert(0, macro)
        self._count += 1
        return None

    def undef(self, name: str) -> bool:
        idx = self._bucket_index(name)
        bucket = self._buckets[idx]
        for i, m in enumerate(bucket):
            if m.name == name:
                del bucket[i]
                self._count -= 1
                return True
        return False

    def lookup(self, name: str) -> Optional[Macro]:
        idx = self._bucket_index(name)
        for m in self._buckets[idx]:
            if m.name == name:
                return m
        return None

    def is_defined(self, name: str) -> bool:
        return self.lookup(name) is not None

    def __contains__(self, name: str) -> bool:
        return self.is_defined(name)

    def __len__(self) -> int:
        return self._count

    def purge_by_dash_u(self) -> int:
        removed = 0
        for bucket in self._buckets:
            i = 0
            while i < len(bucket):
                if bucket[i].purgeable_by_dash_u:
                    del bucket[i]
                    removed += 1
                else:
                    i += 1
        self._count -= removed
        return removed

    def all_macros(self) -> list[Macro]:
        return [m for bucket in self._buckets for m in bucket]

def init_builtin_macros(
    table: MacroTable,
    file_name: str = "",
    date_str: Optional[str] = None,
    time_str: Optional[str] = None,
) -> None:
    import datetime

    if date_str is None:
        date_str = datetime.date.today().strftime("%b %d %Y")
    if time_str is None:
        time_str = datetime.datetime.now().strftime("%H:%M:%S")

    builtins = [
        ("__STDC__",    "1", MacroKind.STATIC_BODY, True),
        ("__Xmsdos__",  "1", MacroKind.STATIC_BODY, True),
        ("__TOSHIBA__", "1", MacroKind.STATIC_BODY, False),
        ("__900__",     "1", MacroKind.STATIC_BODY, False),
        ("__DATE__",    f'"{date_str}"', MacroKind.MAGIC_DATE, True),
        ("__TIME__",    f'"{time_str}"', MacroKind.MAGIC_TIME, True),
        ("__LINE__",    "0",  MacroKind.MAGIC_LINE, True),
        ("__FILE__",    f'"{file_name}"', MacroKind.MAGIC_FILE, True),
    ]
    for name, body, kind, purgeable in builtins:
        table.define(Macro(name=name, body=body, kind=kind,
                           purgeable_by_dash_u=purgeable))
