#!/usr/bin/env python3
from __future__ import annotations

import os
from ordset import OrderedSet
import sys
from dataclasses import dataclass, field

sys.path.insert(0, os.path.dirname(__file__))

from tac_parser import (
    Function, Quad, Branch, CallArg, Call, FuncEnd, Operand, OperandKind,
)
from cfg import CFG, build_cfg

CALLER_SAVED_HINT = {"WA", "HL", "BC", "DE"}

def _vreg_name(op: Operand) -> str | None:
    if op is None:
        return None
    if op.kind in (OperandKind.TEMP, OperandKind.LOCAL, OperandKind.PARAM):
        return op.raw
    if op.kind == OperandKind.DEREF and op.base is not None:
        return _vreg_name(op.base)
    return None

def quad_use_def(item) -> tuple[OrderedSet, OrderedSet]:
    uses = OrderedSet()
    defs = OrderedSet()

    if isinstance(item, Quad):
        op = item.op
        if op == "=":
            v_src = _vreg_name(item.a2)
            if v_src:
                uses.add(v_src)
            if item.a1.kind == OperandKind.DEREF:
                v_ptr = _vreg_name(item.a1)
                if v_ptr:
                    uses.add(v_ptr)
            else:
                v_dst = _vreg_name(item.a1)
                if v_dst:
                    defs.add(v_dst)
        else:
            for a in (item.a1, item.a2):
                v = _vreg_name(a)
                if v:
                    uses.add(v)
            v_re = _vreg_name(item.re)
            if v_re:
                defs.add(v_re)
    elif isinstance(item, Branch):
        v = _vreg_name(item.cond) if item.cond is not None else None
        if v:
            uses.add(v)
    elif isinstance(item, CallArg):
        v = _vreg_name(item.arg)
        if v:
            uses.add(v)
    elif isinstance(item, Call):
        cal = getattr(item, "callee", None)
        if cal is not None:
            v_c = _vreg_name(cal)
            if v_c:
                uses.add(v_c)
            if getattr(cal, "base", None) is not None:
                v_b = _vreg_name(cal.base)
                if v_b:
                    uses.add(v_b)
        v_re = _vreg_name(item.result)
        if v_re:
            defs.add(v_re)
    return uses, defs

@dataclass
class LiveInterval:
    vreg: str
    start: int
    end: int
    crosses_call: bool = False
    forbidden: set = field(default_factory=set)

@dataclass
class FunctionLiveness:
    fn_name: str
    cfg: CFG
    live_in: dict[int, set[str]] = field(default_factory=dict)
    live_out: dict[int, set[str]] = field(default_factory=dict)
    intervals: dict[str, LiveInterval] = field(default_factory=dict)
    op_count: int = 0

def item_clobbers(it, size_of=None) -> set:
    if not isinstance(it, Quad):
        return set()
    if size_of is not None and it.op in (
            "+", "-", "&", "|", "^", "<<", ">>", "UMINUS"):
        tailles = [size_of(o) for o in (it.a1, it.a2, it.re) if o is not None]
        if any(t == 4 for t in tailles if t):
            return {"HL!byte", "WA!byte"}
    if size_of is not None and it.op in ("==", "!=", "<", ">", "<=", ">="):
        tailles = [size_of(o) for o in (it.a1, it.a2) if o is not None]
        if any(t == 4 for t in tailles if t):
            return {"WA"}
    if size_of is not None and it.op == "=" and it.a1 is not None \
            and it.a2 is not None:
        _td, _ts = size_of(it.a1), size_of(it.a2)
        if _td == 1 and _ts == 2:
            return {"WA"}
    if it.op in ("/", "%"):
        return {"WA", "HL"}
    if it.op == "*":
        if it.a2 is not None and it.a2.kind in (
                OperandKind.IMM_U, OperandKind.IMM_LU, OperandKind.IMM_RAW):
            n = it.a2.index or 0
            if n > 0 and (n & (n - 1)) == 0:
                if size_of is not None:
                    tailles = [size_of(o) for o in (it.a1, it.a2, it.re)
                               if o is not None]
                    if any(t == 4 for t in tailles if t):
                        return {"HL"}
                return set()
        return {"WA", "HL"}
    if it.op == "ADDR":
        return {"BC", "WA"}
    if (it.op == "=" and (
            (it.a1 is not None and it.a1.kind == OperandKind.DEREF)
            or (it.a2 is not None and it.a2.kind == OperandKind.DEREF))):
        return {"BC", "WA"}
    return set()

def _size_resolver(fn: Function, mod=None):
    if mod is None:
        return None
    from tac_parser import type_size

    def taille_type(tid):
        vus = set()
        while tid is not None and tid not in vus:
            vus.add(tid)
            if tid in getattr(mod, "ptr_types", ()):
                return 4
            if tid in getattr(mod, "typedefs", ()):
                tid = mod.typedefs[tid]
                continue
            if tid in getattr(mod, "qualified_types", ()):
                tid = mod.qualified_types[tid]
                continue
            return type_size(tid)
        return None

    par_kind = {
        OperandKind.PARAM: {i + 1: p.type_ for i, p in enumerate(fn.params)},
        OperandKind.TEMP: dict(fn.temps),
        OperandKind.LOCAL: {l.index: l.type_ for l in fn.locals},
    }

    def size_of(op):
        m = par_kind.get(op.kind)
        if m is None:
            return None
        return taille_type(m.get(op.index))

    return size_of

def compute_liveness(fn: Function, cfg: CFG | None = None,
                     mod=None) -> FunctionLiveness:
    if cfg is None:
        cfg = build_cfg(fn)
    fl = FunctionLiveness(fn_name=fn.name, cfg=cfg)
    size_of = _size_resolver(fn, mod)

    def vreg_size(raw: str):
        if size_of is None or not raw:
            return None
        kind = {"T": OperandKind.TEMP, "I": OperandKind.LOCAL,
                "P": OperandKind.PARAM}.get(raw[0])
        if kind is None:
            return None
        try:
            idx = int(raw[1:])
        except ValueError:
            return None
        return size_of(Operand(kind=kind, raw=raw, index=idx))

    vreg_size = vreg_size if size_of is not None else None

    blk_use: dict[int, set[str]] = {}
    blk_def: dict[int, set[str]] = {}
    for bb in cfg.blocks:
        use = OrderedSet()
        defed = OrderedSet()
        for it in bb.items:
            u, d = quad_use_def(it)
            use |= (u - defed)
            defed |= d
        blk_use[bb.bid] = use
        blk_def[bb.bid] = defed
        fl.live_in[bb.bid] = OrderedSet()
        fl.live_out[bb.bid] = OrderedSet()

    changed = True
    while changed:
        changed = False
        for bb in reversed(cfg.blocks):
            out = OrderedSet()
            for s in bb.succ:
                out |= fl.live_in[s]
            in_ = blk_use[bb.bid] | (out - blk_def[bb.bid])
            if out != fl.live_out[bb.bid] or in_ != fl.live_in[bb.bid]:
                fl.live_out[bb.bid] = out
                fl.live_in[bb.bid] = in_
                changed = True

    pos = 0
    block_start: dict[int, int] = {}
    for bb in cfg.blocks:
        block_start[bb.bid] = pos
        pos += len(bb.items)
    fl.op_count = pos

    occupied_at: list[set[str]] = [set() for _ in range(pos)]
    live_before_at: list[set[str]] = [set() for _ in range(pos)]
    live_after_at: list[set[str]] = [set() for _ in range(pos)]
    defs_at: list[set[str]] = [set() for _ in range(pos)]
    clobbers_at: list[set[str]] = [set() for _ in range(pos)]
    store_value_at: list[str | None] = [None for _ in range(pos)]
    cmp_a1_at: dict = {}
    call_positions: set[int] = set()

    for bb in cfg.blocks:
        n_items = len(bb.items)
        live = OrderedSet(fl.live_out[bb.bid])
        live_before_local = [OrderedSet() for _ in range(n_items)]
        for off in range(n_items - 1, -1, -1):
            u, d = quad_use_def(bb.items[off])
            live = u | (live - d)
            live_before_local[off] = OrderedSet(live)
        for off in range(n_items):
            it = bb.items[off]
            u, d = quad_use_def(it)
            p = block_start[bb.bid] + off
            occupied_at[p] = live_before_local[off] | d
            live_before_at[p] = live_before_local[off]
            live_after_at[p] = (live_before_local[off + 1] if off + 1 < n_items
                                else OrderedSet(fl.live_out[bb.bid]))
            defs_at[p] = d
            clobbers_at[p] = item_clobbers(it, size_of)
            if isinstance(it, Quad) and it.op in ("==", "!=", "<", ">", "<=", ">=") \
                    and clobbers_at[p] == {"WA"} and it.a1 is not None \
                    and getattr(it.a1, "raw", None) \
                    and not __import__("os").environ.get("V2_NO_CMP32_OPERANDE_WA"):
                cmp_a1_at[p] = it.a1.raw
            if isinstance(it, Quad) and it.op == "=" and it.a1 is not None \
                    and it.a1.kind == OperandKind.DEREF and it.a2 is not None \
                    and it.a2.kind in (OperandKind.TEMP, OperandKind.LOCAL):
                store_value_at[p] = it.a2.raw
            if isinstance(it, Call):
                call_positions.add(p)

    first: dict[str, int] = {}
    last: dict[str, int] = {}
    for p in range(pos):
        for v in occupied_at[p]:
            if v not in first:
                first[v] = p
            last[v] = p

    for v in first:
        s, e = first[v], last[v]
        crosses = any(v in live_before_at[cp] for cp in call_positions)
        v_est_octet = (vreg_size(v) == 1) if vreg_size is not None else False

        def filtrer(cl: set) -> set:
            out = set()
            for r in cl:
                if r.endswith("!byte"):
                    if v_est_octet:
                        out.add(r[:-5])
                else:
                    out.add(r)
            return out

        forbid: set[str] = set()
        for p2 in range(pos):
            if not clobbers_at[p2]:
                continue
            if v in live_after_at[p2] and v not in defs_at[p2]:
                if cmp_a1_at.get(p2) == v:
                    continue
                forbid |= filtrer(clobbers_at[p2])
            elif store_value_at[p2] == v:
                forbid |= filtrer(clobbers_at[p2])
        fl.intervals[v] = LiveInterval(vreg=v, start=s, end=e,
                                       crosses_call=crosses, forbidden=forbid)
    return fl

def _dump(fl: FunctionLiveness) -> None:
    print(f"=== liveness {fl.fn_name} (op_count={fl.op_count}) ===")
    for bb in fl.cfg.blocks:
        print(f"  BB{bb.bid}: in={sorted(fl.live_in[bb.bid])} "
              f"out={sorted(fl.live_out[bb.bid])}")
    print("  intervals:")
    for v, iv in sorted(fl.intervals.items()):
        x = " (crosses call)" if iv.crosses_call else ""
        print(f"    {v}: [{iv.start}..{iv.end}]{x}")

if __name__ == "__main__":
    from tac_parser import parse_tac_file
    if len(sys.argv) < 2:
        print("usage: liveness.py <file.tac> [fn_name]")
        sys.exit(1)
    mod = parse_tac_file(sys.argv[1])
    want = sys.argv[2] if len(sys.argv) > 2 else None
    for fn in mod.functions:
        if want and fn.name != want:
            continue
        _dump(compute_liveness(fn))
        print()
