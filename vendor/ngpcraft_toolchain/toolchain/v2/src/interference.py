#!/usr/bin/env python3
from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from tac_parser import (
    Function, Module, Quad, OperandKind, type_size,
)
from liveness import FunctionLiveness, compute_liveness, quad_use_def

def resolve_size(mod: Module | None, typecode: int | None) -> int | None:
    if typecode is None:
        return None
    if mod is not None:
        seen: set[int] = set()
        t = typecode
        while mod is not None and t in getattr(mod, "qualified_types", {}) \
                and t not in seen:
            seen.add(t)
            t = mod.qualified_types[t]
        if t in getattr(mod, "ptr_types", {}):
            return 4
        seen.clear()
        while t in getattr(mod, "typedefs", {}) and t not in seen:
            seen.add(t)
            t = mod.typedefs[t]
        if t in getattr(mod, "ptr_types", {}):
            return 4
        return type_size(t)
    return type_size(typecode)

R32 = ["XWA", "XBC", "XDE", "XHL"]
R16_OF = {"XWA": "WA", "XBC": "BC", "XDE": "DE", "XHL": "HL"}
R8_OF = {"XWA": "A", "XBC": "C", "XDE": "E", "XHL": "L"}
CALLEE32 = ["XIZ", "XIX", "XIY"]

def reg_class(sz: int | None) -> str:
    if sz is None:
        return "r16"
    if sz >= 4:
        return "r32"
    if sz >= 2:
        return "r16"
    return "r8"

@dataclass
class InterferenceGraph:
    adj: dict[str, set[str]] = field(default_factory=dict)
    vreg_class: dict[str, str] = field(default_factory=dict)

    def add_node(self, v: str, cls: str) -> None:
        self.adj.setdefault(v, set())
        order = {"r8": 1, "r16": 2, "r32": 3}
        if v not in self.vreg_class or order[cls] > order[self.vreg_class[v]]:
            self.vreg_class[v] = cls

    def add_edge(self, a: str, b: str) -> None:
        if a == b:
            return
        self.adj.setdefault(a, set()).add(b)
        self.adj.setdefault(b, set()).add(a)

    def degree(self, v: str) -> int:
        return len(self.adj.get(v, ()))

def _vreg_size(fn: Function, raw: str, mod: Module | None = None) -> int | None:
    if raw.startswith("T"):
        try:
            t = fn.temps.get(int(raw[1:]))
        except ValueError:
            return None
        return resolve_size(mod, t)
    if raw.startswith("P"):
        try:
            p = fn.params[int(raw[1:]) - 1]
        except (ValueError, IndexError):
            return None
        return resolve_size(mod, p.type_)
    return None

def build_interference_graph(fn: Function,
                             fl: FunctionLiveness | None = None,
                             mod: Module | None = None
                             ) -> InterferenceGraph:
    if fl is None:
        fl = compute_liveness(fn)
    g = InterferenceGraph()

    block_start: dict[int, int] = {}
    pos = 0
    for bb in fl.cfg.blocks:
        block_start[bb.bid] = pos
        pos += len(bb.items)

    for bb in fl.cfg.blocks:
        n = len(bb.items)
        live = set(fl.live_out[bb.bid])
        live_before_local = [set() for _ in range(n)]
        for off in range(n - 1, -1, -1):
            u, d = quad_use_def(bb.items[off])
            live = u | (live - d)
            live_before_local[off] = set(live)
        for off in range(n):
            u, d = quad_use_def(bb.items[off])
            occupied = live_before_local[off] | d
            for v in occupied:
                g.add_node(v, reg_class(_vreg_size(fn, v, mod)))
            occ = sorted(occupied)
            for i in range(len(occ)):
                for j in range(i + 1, len(occ)):
                    g.add_edge(occ[i], occ[j])
    return g

_ALIAS = {
    "XWA": {"XWA", "WA", "A"}, "WA": {"XWA", "WA", "A"}, "A": {"XWA", "WA", "A"},
    "XBC": {"XBC", "BC", "C"}, "BC": {"XBC", "BC", "C"}, "C": {"XBC", "BC", "C"},
    "XDE": {"XDE", "DE", "E"}, "DE": {"XDE", "DE", "E"}, "E": {"XDE", "DE", "E"},
    "XHL": {"XHL", "HL", "L"}, "HL": {"XHL", "HL", "L"}, "L": {"XHL", "HL", "L"},
}
_CANDIDATES = {
    "r32": ["XWA", "XBC", "XDE", "XHL"],
    "r16": ["WA", "BC", "DE", "HL"],
    "r8":  ["A", "C", "E", "L"],
}

def color_graph(g: InterferenceGraph,
                pref: dict[str, list[str]] | None = None
                ) -> dict[str, str]:
    pref = pref or {}
    order = sorted(g.adj, key=lambda v: (g.degree(v), v))
    color: dict[str, str] = {}
    for v in reversed(order):
        used_slots: set[str] = set()
        for nb in g.adj[v]:
            if nb in color:
                used_slots |= _ALIAS[color[nb]]
        cls = g.vreg_class.get(v, "r16")
        cands = pref.get(v) or _CANDIDATES[cls]
        for r in cands:
            if not (_ALIAS[r] & used_slots):
                color[v] = r
                break
    return color

def _dump(fn: Function, mod: Module | None = None) -> None:
    fl = compute_liveness(fn)
    g = build_interference_graph(fn, fl, mod)
    print(f"=== interférence {fn.name} ({len(g.adj)} vregs) ===")
    for v in sorted(g.adj):
        cls = g.vreg_class.get(v, "?")
        nb = ", ".join(sorted(g.adj[v]))
        print(f"  {v:5} [{cls}] deg={g.degree(v)}  -- {nb}")

if __name__ == "__main__":
    from tac_parser import parse_tac_file
    if len(sys.argv) < 2:
        print("usage: interference.py <file.tac> [fn_name]")
        sys.exit(1)
    mod = parse_tac_file(sys.argv[1])
    want = sys.argv[2] if len(sys.argv) > 2 else None
    for f in mod.functions:
        if want is None or f.name == want:
            _dump(f, mod)
