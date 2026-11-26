from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Optional

FIRST_PERM_ID = 64
FIRST_TEMP_ID = 40000

@dataclass
class TypeNode:
    kind: Optional[str]
    child: Optional["TypeNode"] = None
    record: Optional[object] = None
    builtin: bool = False
    builtin_id: Optional[int] = None
    id: Optional[int] = None
    deps: list["TypeNode"] = field(default_factory=list)
    _resolved: bool = field(default=False, repr=False)
    _emitted: bool = field(default=False, repr=False)

class TypeWorklist:

    def __init__(self, first_id: int = FIRST_PERM_ID):
        self._next_id = first_id
        self.out: list[str] = []
        self._pending: list[TypeNode] = []
        self._deferred_anchors: list[TypeNode] = []
        self._deferred_emit: list[TypeNode] = []

    def _alloc_id(self) -> int:
        i = self._next_id
        self._next_id += 1
        return i

    def resolve(self, node: TypeNode) -> int:
        if node.builtin:
            return node.builtin_id if node.builtin_id is not None else 0
        if node._resolved:
            assert node.id is not None
            return node.id
        if node.child is not None:
            self.resolve(node.child)
        for d in node.deps:
            self.resolve(d)
        node.id = self._alloc_id()
        node._resolved = True
        self._emit(node)
        return node.id

    @staticmethod
    def _dep_ready(d: "TypeNode") -> bool:
        return d.builtin or d._resolved

    def _deps_ready(self, node: TypeNode) -> bool:
        if node.child is not None and not self._dep_ready(node.child):
            return False
        return all(self._dep_ready(d) for d in node.deps)

    def create(self, node: TypeNode) -> None:
        if self._deps_ready(node):
            self.resolve(node)
        else:
            self._pending.append(node)

    def reserve(self, node: TypeNode) -> int:
        if node.builtin:
            return node.builtin_id if node.builtin_id is not None else 0
        if node.id is None:
            node.id = self._alloc_id()
        if node.kind == "x":
            if node not in self._deferred_emit:
                self._deferred_emit.append(node)
            return node.id
        if self._emit_ready(node):
            self._emit_node(node)
        else:
            self._pending.append(node)
        return node.id

    def _emit_ready(self, node: TypeNode) -> bool:
        def ok(d: TypeNode) -> bool:
            if d.builtin or d._emitted:
                return True
            if d.kind == "x" and d.id is not None:
                return True
            return False
        if node.child is not None and not ok(node.child):
            return False
        return all(ok(d) for d in node.deps)

    def _emit_node(self, node: TypeNode) -> None:
        if node.builtin or node._emitted:
            return
        if node.child is not None and not node.child.builtin:
            self._emit_node(node.child)
        for d in node.deps:
            if not d.builtin:
                self._emit_node(d)
        node._emitted = True
        node._resolved = True
        if node in self._deferred_emit:
            self._deferred_emit.remove(node)
        self._emit(node)

    def flush_deferred_emit(self) -> None:
        for a in list(self._deferred_emit):
            self._emit_node(a)

    def emit_fn_signature(self, ret_id: int,
                          param_ptr_type_ids: list[int],
                          reserve: bool, kind: str = "c") -> "TypeNode":
        anchor = TypeNode(kind="x", record=f'x,"",{kind},{ret_id},-1')

        def make_anchor() -> None:
            self.reserve(anchor)

        def make_wrappers() -> None:
            for tid in param_ptr_type_ids:
                self.reserve(TypeNode(kind="p", record=f"p,{tid},1"))

        if reserve:
            make_anchor()
            make_wrappers()
        else:
            make_wrappers()
            make_anchor()
        self.reserve(TypeNode(kind="p", child=anchor,
                              record=lambda idof, a=anchor: f"p,{idof(a)},1"))
        return anchor

    def defer_anchor(self, node: TypeNode) -> None:
        self._deferred_anchors.append(node)

    def flush_anchors(self) -> None:
        pending = self._deferred_anchors
        self._deferred_anchors = []
        for a in pending:
            self.resolve(a)
        self._propagate()

    def resolve_defined(self, node: TypeNode) -> int:
        rid = self.resolve(node)
        self._propagate()
        return rid

    def _propagate(self) -> None:
        changed = True
        while changed:
            changed = False
            still_pending: list[TypeNode] = []
            for t in self._pending:
                if self._deps_ready(t):
                    self.resolve(t)
                    changed = True
                else:
                    still_pending.append(t)
            self._pending = still_pending

    def _emit(self, node: TypeNode) -> None:
        rec = node.record
        if callable(rec):
            rec = rec(self._id_of)
        if rec is not None:
            self.out.append(f"\t{node.id},{rec}")

    def _id_of(self, node: TypeNode) -> int:
        if node.builtin:
            return node.builtin_id or 0
        assert node.id is not None, "child must be resolved before parent"
        return node.id

class TypeGraphBuilder:

    def __init__(self, wl: "TypeWorklist",
                 builtin_id_of: Callable[[object], Optional[int]],
                 key_of: Callable[[object], object],
                 struct_layout_of: Optional[Callable[[object], object]] = None):
        self.wl = wl
        self._builtin_id_of = builtin_id_of
        self._key_of = key_of
        self._struct_layout_of = struct_layout_of
        self._cache: dict[object, TypeNode] = {}

    def node_for(self, t) -> TypeNode:
        bid = self._builtin_id_of(t)
        if bid is not None:
            return TypeNode(kind=None, builtin=True, builtin_id=bid)
        key = self._key_of(t)
        if key in self._cache:
            return self._cache[key]
        node = self._build(t)
        self._cache[key] = node
        self.wl.create(node)
        return node

    def _build(self, t) -> TypeNode:
        from .ast_nodes import FunctionType, StructType, UnionType
        if isinstance(t, (StructType, UnionType)) and self._struct_layout_of:
            return self._build_record(t)
        if isinstance(t, FunctionType):
            return self._build_fn(t)
        kind, child_ast = self._decompose(t)
        if child_ast is None:
            return TypeNode(kind=kind, record=getattr(t, "_wl_record", None))
        child = self.node_for(child_ast)
        suffix = ",1" if kind == "p" else ""
        node = TypeNode(
            kind=kind, child=child,
            record=lambda idof, k=kind, c=child, s=suffix: f"{k},{idof(c)}{s}",
        )
        return node

    def _build_record(self, t) -> TypeNode:
        from .ast_nodes import UnionType
        size, fields = self._struct_layout_of(t)
        rec_kind = "u" if isinstance(t, UnionType) else "s"
        deps: list[TypeNode] = []
        specs: list[tuple[str, TypeNode, int]] = []
        for (name, ftype, offset) in fields:
            fnode = self.node_for(ftype)
            if not fnode.builtin:
                deps.append(fnode)
            specs.append((name, fnode, offset))
        tag = getattr(t, "tag", "") or ""

        def rec(idof, tag=tag, size=size, specs=specs, rk=rec_kind):
            lines = [f'{rk},"{tag}",{size},{len(specs)}']
            for (name, fnode, offset) in specs:
                lines.append(f'\t,"{name}",{idof(fnode)},{offset}')
            return "\n".join(lines)

        return TypeNode(kind=rec_kind, deps=deps, record=rec)

    def _build_fn(self, t) -> TypeNode:
        ret = self.node_for(t.return_type)
        kind_char = "i" if "__interrupt" in getattr(t, "attributes", []) else "c"
        deps = [] if ret.builtin else [ret]
        return TypeNode(
            kind="x", deps=deps,
            record=lambda idof, kc=kind_char, r=ret: f'x,"",{kc},{idof(r)},-1',
        )

    @staticmethod
    def _decompose(t):
        from .ast_nodes import IntType, PtrType, VoidType
        if isinstance(t, PtrType):
            return "p", t.target
        quals = getattr(t, "qualifiers", frozenset())
        if isinstance(t, (IntType, VoidType)) and quals:
            import copy as _copy
            base = _copy.copy(t)
            base.qualifiers = frozenset()
            ch = "c" if "const" in quals else "v"
            return ch, base
        return None, None
