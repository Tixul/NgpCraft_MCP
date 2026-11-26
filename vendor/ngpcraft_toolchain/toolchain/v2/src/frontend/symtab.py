from __future__ import annotations

from dataclasses import dataclass, field
from enum import IntEnum
from typing import Optional

from .ast_nodes import Type, VoidType

MAX_BLOCK_DEPTH = 19

class SymbolKind(IntEnum):
    UNDEF = 0
    ENUM_CONST = 1
    OBJECT = 2
    TYPEDEF = 3
    LABEL = 4
    BLOCK_AUTO = 5

@dataclass(slots=True)
class Symbol:
    name: str
    kind: SymbolKind
    type: Optional[Type] = None
    storage: Optional[str] = None
    linkage: Optional[str] = None
    line: int = 0
    col: int = 0
    is_forward: bool = False
    unique_id: int = 0
    attributes: list = field(default_factory=list)
    param_index: int = 0
    tag_type: Optional[Type] = None
    enum_value: Optional[int] = None

class SymbolError(Exception):

    def __init__(self, msg: str, line: int = 0, col: int = 0) -> None:
        super().__init__(f"{line}:{col}: {msg}" if line else msg)
        self.msg = msg
        self.line = line
        self.col = col

@dataclass
class Scope:
    depth: int = 0
    parent: Optional["Scope"] = None
    sym: dict[str, Symbol] = field(default_factory=dict)
    tag: dict[str, Symbol] = field(default_factory=dict)
    label: dict[str, Symbol] = field(default_factory=dict)

class SymbolTable:

    def __init__(self) -> None:
        self._global = Scope(depth=0, parent=None)
        self._stack: list[Scope] = [self._global]
        self._unique_counter = 0
        self._function_scope: Optional[Scope] = None

    @property
    def current(self) -> Scope:
        return self._stack[-1]

    @property
    def depth(self) -> int:
        return self.current.depth

    @property
    def is_global(self) -> bool:
        return len(self._stack) == 1

    def enter_scope(self) -> Scope:
        if len(self._stack) > MAX_BLOCK_DEPTH:
            raise SymbolError(
                f"Compiler limit, too deep nesting of block (max {MAX_BLOCK_DEPTH})"
            )
        new_scope = Scope(depth=self.current.depth + 1, parent=self.current)
        self._stack.append(new_scope)
        if self._function_scope is None and len(self._stack) == 2:
            self._function_scope = new_scope
        return new_scope

    def exit_scope(self) -> Scope:
        if self.is_global:
            raise SymbolError("Cannot exit global scope")
        popped = self._stack.pop()
        if popped is self._function_scope:
            self._function_scope = None
        return popped

    def _next_unique_id(self) -> int:
        self._unique_counter += 1
        return self._unique_counter

    def declare(
        self,
        name: str,
        type: Optional[Type] = None,
        kind: Optional[SymbolKind] = None,
        storage: Optional[str] = None,
        line: int = 0,
        col: int = 0,
        attributes: Optional[list] = None,
        is_forward: bool = False,
        param_index: int = 0,
    ) -> Symbol:
        if not name:
            raise SymbolError("Cannot declare anonymous symbol", line, col)

        if kind is None:
            if storage == "typedef":
                kind = SymbolKind.TYPEDEF
            elif self.is_global:
                kind = SymbolKind.OBJECT
            else:
                kind = SymbolKind.BLOCK_AUTO

        scope = self.current
        existing = scope.sym.get(name)
        if existing is not None:
            if existing.kind != kind:
                raise SymbolError(
                    f"Redeclaration of '{name}' as different kind "
                    f"({existing.kind.name} vs {kind.name})", line, col,
                )
            if existing.is_forward and not is_forward:
                existing.is_forward = False
                existing.type = type or existing.type
                if attributes:
                    existing.attributes = attributes
                return existing
            if existing.is_forward and is_forward:
                return existing
            if storage == "extern" and existing.storage == "extern":
                return existing
            raise SymbolError(f"Redefinition of '{name}'", line, col)

        linkage = self._infer_linkage(storage, kind)

        sym = Symbol(
            name=name,
            kind=kind,
            type=type,
            storage=storage,
            linkage=linkage,
            line=line,
            col=col,
            is_forward=is_forward,
            unique_id=self._next_unique_id(),
            attributes=attributes or [],
            param_index=param_index,
        )
        scope.sym[name] = sym
        return sym

    def declare_tag(
        self,
        name: str,
        type: Optional[Type] = None,
        line: int = 0,
        col: int = 0,
        is_forward: bool = False,
    ) -> Symbol:
        if not name:
            raise SymbolError("Cannot declare anonymous tag", line, col)
        scope = self.current
        existing = scope.tag.get(name)
        if existing is not None:
            if existing.is_forward and not is_forward:
                existing.is_forward = False
                existing.tag_type = type
                return existing
            if is_forward:
                return existing
            raise SymbolError(f"Redefinition of tag '{name}'", line, col)
        sym = Symbol(
            name=name,
            kind=SymbolKind.OBJECT,
            type=type,
            tag_type=type,
            line=line, col=col,
            is_forward=is_forward,
            unique_id=self._next_unique_id(),
        )
        scope.tag[name] = sym
        return sym

    def declare_label(
        self,
        name: str,
        line: int = 0,
        col: int = 0,
    ) -> Symbol:
        target = self._function_scope or self._global
        existing = target.label.get(name)
        if existing is not None:
            raise SymbolError(f"Duplicate label '{name}'", line, col)
        sym = Symbol(
            name=name,
            kind=SymbolKind.LABEL,
            line=line, col=col,
            unique_id=self._next_unique_id(),
        )
        target.label[name] = sym
        return sym

    @staticmethod
    def _infer_linkage(storage: Optional[str], kind: SymbolKind) -> Optional[str]:
        if kind == SymbolKind.TYPEDEF:
            return "none"
        if kind == SymbolKind.BLOCK_AUTO:
            return "none" if storage != "extern" else "external"
        if kind == SymbolKind.OBJECT:
            if storage == "static":
                return "internal"
            return "external"
        if kind == SymbolKind.ENUM_CONST:
            return "none"
        if kind == SymbolKind.LABEL:
            return "none"
        return None

    def lookup(self, name: str) -> Optional[Symbol]:
        scope: Optional[Scope] = self.current
        while scope is not None:
            if name in scope.sym:
                return scope.sym[name]
            scope = scope.parent
        return None

    def lookup_tag(self, name: str) -> Optional[Symbol]:
        scope: Optional[Scope] = self.current
        while scope is not None:
            if name in scope.tag:
                return scope.tag[name]
            scope = scope.parent
        return None

    def lookup_label(self, name: str) -> Optional[Symbol]:
        target = self._function_scope or self._global
        return target.label.get(name)

    def is_typedef(self, name: str) -> bool:
        sym = self.lookup(name)
        return sym is not None and sym.kind == SymbolKind.TYPEDEF

    def all_symbols_in_scope(self) -> dict[str, Symbol]:
        return dict(self.current.sym)

    def all_globals(self) -> dict[str, Symbol]:
        return dict(self._global.sym)

    def __repr__(self) -> str:
        return (
            f"SymbolTable(depth={self.depth}, "
            f"global_syms={len(self._global.sym)}, "
            f"global_tags={len(self._global.tag)})"
        )
