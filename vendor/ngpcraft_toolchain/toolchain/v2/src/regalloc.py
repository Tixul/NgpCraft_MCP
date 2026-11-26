#!/usr/bin/env python3
from __future__ import annotations

import os as _os_genv
if _os_genv.name == "nt":
    _GENV_DATA = _os_genv.environ._data

    def _genv(cle, defaut=None):
        return _GENV_DATA.get(cle, defaut)
else:
    _genv = _os_genv.environ.get

import collections
import os
import sys
from dataclasses import dataclass, field

sys.path.insert(0, os.path.dirname(__file__))

from tac_parser import (
    Function, Quad, Branch, Call, CallArg, OperandKind, type_size,
)
from ordset import OrderedSet
from liveness import (
    FunctionLiveness, compute_liveness, LiveInterval, quad_use_def,
)

_VREGK = (OperandKind.TEMP, OperandKind.LOCAL)

def _hoisted_read_params(fn: Function, fl: FunctionLiveness) -> set[str]:
    written: set[str] = set()
    counts: dict[str, int] = {}
    benefit: set[str] = set()
    for bb in fl.cfg.blocks:
        for it in bb.items:
            u, d = quad_use_def(it)
            for v in d:
                if v.startswith("P"):
                    written.add(v)
            if isinstance(it, Quad) \
                    and it.op in ("+=", "-=", "&=", "|=", "^=",
                                  "<<=", ">>=") \
                    and it.a1.kind == OperandKind.PARAM:
                written.add(it.a1.raw)
            for v in u:
                if v.startswith("P"):
                    counts[v] = counts.get(v, 0) + 1
            if (isinstance(it, Quad) and it.op == "="
                    and it.a1.kind == OperandKind.RETREG
                    and it.a2.kind == OperandKind.PARAM):
                benefit.add(it.a2.raw)
            if isinstance(it, CallArg) and it.arg.kind == OperandKind.PARAM:
                benefit.add(it.arg.raw)
    out = OrderedSet()
    for v, c in counts.items():
        if v in written or v not in benefit:
            continue
        idx = int(v[1:]) - 1
        if 0 <= idx < len(fn.params):
            try:
                p = fn.params[idx]
                if type_size(p.type_) == 4:
                    continue
            except Exception:
                pass
        iv = fl.intervals.get(v)
        if c >= 2 and iv is not None and not iv.crosses_call:
            out.add(v)
    return out

def _returned_params(fn: Function) -> set[str]:
    out: set[str] = set()
    for it in fn.body:
        if (isinstance(it, Quad) and it.op == "="
                and it.a1.kind == OperandKind.RETREG
                and it.a2.kind == OperandKind.PARAM):
            out.add(it.a2.raw)
    return out

def _returned_vregs(fn: Function) -> set[str]:
    out: set[str] = set()
    for it in fn.body:
        if (isinstance(it, Quad) and it.op == "="
                and it.a1.kind == OperandKind.RETREG
                and it.a2.kind in (OperandKind.PARAM, OperandKind.LOCAL,
                                   OperandKind.TEMP)):
            out.add(it.a2.raw)
    return out

def _push_bound_vregs(fn: Function, fl: FunctionLiveness) -> set[str]:
    pb: set[str] = set()
    for bb in fl.cfg.blocks:
        for it in bb.items:
            if isinstance(it, CallArg) and it.arg.kind in _VREGK:
                pb.add(it.arg.raw)
    changed = True
    while changed:
        changed = False
        for bb in fl.cfg.blocks:
            for it in bb.items:
                if not isinstance(it, Quad):
                    continue
                if it.op in ("+", "-", "&", "|", "^") \
                        and it.re.kind in _VREGK and it.re.raw in pb \
                        and it.a1.kind in _VREGK and it.a1.raw not in pb:
                    pb.add(it.a1.raw)
                    changed = True
                elif it.op == "=" and it.a1.kind in _VREGK \
                        and it.a1.raw in pb \
                        and it.a2.kind in _VREGK and it.a2.raw not in pb:
                    pb.add(it.a2.raw)
                    changed = True
    return pb

CALLER_SAVED = ["HL", "WA", "BC", "DE", "IX", "IY"]
CALLEE_SAVED = ["IZ"]
ALLOCATABLE = CALLER_SAVED + CALLEE_SAVED

def _octets_ix_iy() -> bool:
    return bool(_genv("V2_OCTETS_IX_IY"))

@dataclass
class Allocation:
    fn_name: str
    mapping: dict[str, str] = field(default_factory=dict)
    spilled: OrderedSet = field(default_factory=OrderedSet)
    callee_saved_used: list[str] = field(default_factory=list)
    promoted_params: dict[str, str] = field(default_factory=dict)
    graph_coloring_hint: dict[str, str] = field(default_factory=dict)
    coalesce_leader: dict[str, str] = field(default_factory=dict)

    def reg(self, vreg: str) -> str | None:
        return self.mapping.get(vreg)

def compute_preferences(fn: Function, fl: FunctionLiveness,
                        mod=None) -> dict[str, list[str]]:
    pref: dict[str, list[str]] = {}

    def add_pref(v: str, regs: list[str]):
        cur = pref.setdefault(v, [])
        for r in regs:
            if r not in cur:
                cur.append(r)

    import os as _os
    if not _genv("V2_NO_PARAM32_ORDRE_THC2"):
        _pl = sorted(((int(l.name[3:]), f"I{l.index}") for l in getattr(fn, "locals", [])
                      if str(getattr(l, "name", "")).startswith("__p")
                      and str(l.name[3:]).isdigit()), reverse=True)
        for _r, (_k, _v) in zip(("WA", "BC", "DE", "IX"), _pl):
            add_pref(_v, [_r])
    hoisted = _hoisted_read_params(fn, fl)
    returned = _returned_params(fn)
    for v in hoisted:
        add_pref(v, ["HL"] if v in returned else ["BC"])
    for v in _returned_vregs(fn):
        add_pref(v, ["HL"])
    push_bound = _push_bound_vregs(fn, fl)
    for v, iv in fl.intervals.items():
        if iv.crosses_call:
            add_pref(v, CALLEE_SAVED)
    for v in push_bound:
        iv = fl.intervals.get(v)
        if iv is not None and not iv.crosses_call:
            add_pref(v, ["WA"])
    for v in _call_result_vregs(fn):
        if not (fl.intervals.get(v) and fl.intervals[v].crosses_call):
            add_pref(v, ["HL"])

    quads_all = [it for bb in fl.cfg.blocks for it in bb.items
                 if isinstance(it, Quad)]
    returned_temps = {it.a2.raw for it in quads_all
                      if it.op == "=" and it.a1.kind == OperandKind.RETREG
                      and it.a2.kind in (OperandKind.TEMP, OperandKind.LOCAL)}
    for it in quads_all:
        if it.op == "=" and it.a1.kind == OperandKind.TEMP \
                and it.a1.raw in returned_temps \
                and it.a2.kind in (OperandKind.TEMP, OperandKind.LOCAL):
            returned_temps.add(it.a2.raw)
    far_ptr_deref_return = any(
        it.op == "+" and it.re is not None and it.re.raw in returned_temps
        and (it.a1.kind == OperandKind.DEREF or it.a2.kind == OperandKind.DEREF)
        for it in quads_all)
    _CMP_OPS = {"==", "!=", "<", "<=", ">", ">="}
    for it in quads_all:
        if it.op in _CMP_OPS and it.re is not None \
                and it.re.kind == OperandKind.TEMP \
                and it.re.raw in returned_temps:
            add_pref(it.re.raw, ["HL"])
    for it in quads_all:
        if it.op not in ("*", "/"):
            continue
        if it.a2.kind not in (OperandKind.IMM_U, OperandKind.IMM_RAW):
            continue
        n = (it.a2.index & 0xFFFF) if it.a2.index is not None else 0
        is_inplace = False
        if it.op == "/" and n >= 2 and (n & (n - 1)) == 0:
            is_inplace = True
        if it.op == "*" and n >= 4 and (n & (n - 1)) == 0:
            is_inplace = True
        if not is_inplace:
            continue
        if it.re is None or it.re.kind != OperandKind.TEMP \
                or it.re.raw not in returned_temps:
            continue
        if it.a1.kind != OperandKind.TEMP:
            continue
        add_pref(it.a1.raw, ["HL"])
        add_pref(it.re.raw, ["HL"])
    deref_loaded = {it.a1.raw for it in quads_all
                    if it.op == "=" and it.a1.kind == OperandKind.TEMP
                    and it.a2.kind == OperandKind.DEREF}
    has_deref_loaded_shift = any(
        it.op in ("<<", ">>") and it.a1.raw in deref_loaded
        and it.a2.kind not in (OperandKind.IMM_U, OperandKind.IMM_RAW)
        for it in quads_all)

    def _resolve_type(t):
        if t is None:
            return t
        seen: set[int] = set()
        while mod is not None and t in getattr(mod, "typedefs", {}) \
                and t not in seen:
            seen.add(t)
            t = mod.typedefs[t]
        return t

    def _vreg_size(v: str) -> int | None:
        if v.startswith("T"):
            t = fn.temps.get(int(v[1:]))
        elif v.startswith("I"):
            t = next((l.type_ for l in fn.locals
                      if l.index == int(v[1:])), None)
        elif v.startswith("P"):
            t = next((p.type_ for i, p in enumerate(fn.params)
                      if i + 1 == int(v[1:])), None)
        else:
            return None
        rt = _resolve_type(t)
        if mod is not None:
            if rt in getattr(mod, "ptr_types", {}):
                return 4
            for s in getattr(mod, "structs", []):
                if s.sid == rt:
                    return s.size
            if rt in getattr(mod, "array_types", {}):
                elem, count = mod.array_types[rt]
                esz = type_size(_resolve_type(elem)) or 1
                return esz * count
        return type_size(rt)

    incremented = {it.a1.raw for it in quads_all
                   if it.op in ("+=", "-=") and it.a1.kind == OperandKind.LOCAL
                   and it.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW)
                   and (it.a2.index & 0xFFFF) <= 8}
    used_as_index = {it.a2.raw for it in quads_all
                     if it.op == "=" and it.a1.kind == OperandKind.TEMP
                     and it.a2.kind == OperandKind.LOCAL}
    loop_vars = incremented & used_as_index
    feeders: dict[str, list[str]] = {}
    for it in quads_all:
        if it.op == "=" and it.a1.kind in _VREGK \
                and it.a2.kind in _VREGK:
            feeders.setdefault(it.a1.raw, []).append(it.a2.raw)
        elif it.op in ("+", "-", "*") and it.re is not None \
                and it.re.kind in _VREGK:
            for o in (it.a1, it.a2):
                if o.kind in _VREGK:
                    feeders.setdefault(it.re.raw, []).append(o.raw)

    def _group_of(start: str) -> set[str]:
        seen = {start}
        stack = [start]
        while stack:
            cur = stack.pop()
            for src in feeders.get(cur, []):
                if src not in seen:
                    seen.add(src)
                    stack.append(src)
        return seen

    xhl_conflict_loops: set[str] = set()
    for it in quads_all:
        if it.op != "+" or it.re is None or it.re.kind not in _VREGK:
            continue
        group = _group_of(it.re.raw)
        if not any(v.startswith("I") and _vreg_size(v) == 4 for v in group):
            continue
        xhl_conflict_loops |= (group & loop_vars)

    no_call = not any(isinstance(it, (Call, CallArg))
                      for bb in fl.cfg.blocks for it in bb.items)
    if no_call:
        for v in loop_vars:
            add_pref(v, ["BC"] if v in xhl_conflict_loops else ["HL"])

    iz_byte_present = False
    for v, iv in fl.intervals.items():
        if iv.crosses_call:
            if v.startswith("T"):
                t = fn.temps.get(int(v[1:]))
                seen: set[int] = set()
                while mod is not None and t in getattr(mod, "typedefs", {}) and t not in seen:
                    seen.add(t); t = mod.typedefs[t]
                if type_size(t) == 1:
                    iz_byte_present = True; break
            elif v.startswith("I"):
                lt = next((l.type_ for l in fn.locals if l.index == int(v[1:])), None)
                seen2: set[int] = set()
                while mod is not None and lt in getattr(mod, "typedefs", {}) and lt not in seen2:
                    seen2.add(lt); lt = mod.typedefs[lt]
                if type_size(lt) == 1:
                    iz_byte_present = True; break
    if iz_byte_present:
        shift_assigned_locals: list[int] = []
        shift_temps: set[str] = {it.re.raw for it in quads_all
                                  if it.op in (">>", "<<") and it.re is not None
                                  and it.re.kind == OperandKind.TEMP}
        copy_chain: dict[str, str] = {}
        for it in quads_all:
            if it.op == "=" and it.a1.kind in (OperandKind.TEMP,
                                                OperandKind.LOCAL) \
                    and it.a2.kind in (OperandKind.TEMP, OperandKind.LOCAL):
                copy_chain[it.a1.raw] = it.a2.raw
        def _root(v):
            seen: set[str] = set()
            while v in copy_chain and v not in seen:
                seen.add(v); v = copy_chain[v]
            return v
        for l in fn.locals:
            sz = type_size(l.type_)
            if sz is None and mod is not None:
                tt = l.type_; seen3: set[int] = set()
                while tt in getattr(mod, "typedefs", {}) and tt not in seen3:
                    seen3.add(tt); tt = mod.typedefs[tt]
                sz = type_size(tt)
            if sz != 2:
                continue
            incremented = any(
                it.op in ("+=", "-=") and it.a1.kind == OperandKind.LOCAL
                and it.a1.index == l.index for it in quads_all)
            if incremented:
                continue
            assigned_from_shift = False
            for it in quads_all:
                if it.op == "=" and it.a1.kind == OperandKind.LOCAL \
                        and it.a1.index == l.index \
                        and it.a2.kind in (OperandKind.TEMP, OperandKind.LOCAL):
                    if _root(it.a2.raw) in shift_temps \
                            or it.a2.raw in shift_temps:
                        assigned_from_shift = True; break
            if not assigned_from_shift:
                continue
            cmp_count = sum(
                1 for it in quads_all if it.op in ("<=", ">=", "<", ">", "==", "!=")
                and ((it.a1.kind == OperandKind.LOCAL and it.a1.index == l.index)
                     or (it.a2.kind == OperandKind.LOCAL
                         and it.a2.index == l.index)))
            if cmp_count < 1:
                continue
            shift_assigned_locals.append(l.index)
        ixiy = ["IY", "IX"]
        for i, idx in enumerate(shift_assigned_locals[:2]):
            target = ixiy[i]
            lo = f"I{idx}"
            chain: set[str] = {lo}
            frontier = [lo]
            while frontier:
                cur = frontier.pop()
                src = copy_chain.get(cur)
                if src is not None and src not in chain:
                    chain.add(src); frontier.append(src)
            for it in quads_all:
                if it.op in (">>", "<<") and it.re is not None \
                        and it.re.raw in chain and it.a1.kind in (
                            OperandKind.TEMP, OperandKind.LOCAL):
                    chain.add(it.a1.raw)
                if it.op == "=" and it.a1.kind in (OperandKind.TEMP,
                                                    OperandKind.LOCAL) \
                        and it.a1.raw in chain and it.a2.kind in (
                            OperandKind.TEMP, OperandKind.LOCAL):
                    chain.add(it.a2.raw)
            for v in chain:
                cur = pref.setdefault(v, [])
                if target in cur:
                    cur.remove(target)
                cur.insert(0, target)

    has_ccall = any(isinstance(it, (Call, CallArg))
                    for bb in fl.cfg.blocks for it in bb.items)
    if has_ccall:
        u8_locals = {l.index for l in fn.locals
                     if type_size(l.type_) == 1
                     or (mod is not None
                         and type_size(
                             {t: mod.typedefs.get(t, t)
                              for t in [l.type_]}[l.type_]) == 1)}
        local_ok: dict[int, bool] = {idx: True for idx in u8_locals}
        local_seen: dict[int, bool] = {idx: False for idx in u8_locals}
        for it in quads_all:
            for o in (it.a1, it.a2):
                if o is None or o.kind != OperandKind.LOCAL:
                    continue
                if o.index not in u8_locals:
                    continue
                local_seen[o.index] = True
                if it.op == "=" and it.a1.kind == OperandKind.LOCAL \
                        and it.a1.index == o.index \
                        and it.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW):
                    continue
                if it.op in ("==", "!=") \
                        and it.a1.kind == OperandKind.LOCAL \
                        and it.a1.index == o.index \
                        and it.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW):
                    continue
                local_ok[o.index] = False
        for idx, ok in local_ok.items():
            if ok and local_seen.get(idx):
                add_pref(f"I{idx}", ["DE"])

    def _res(t):
        return _resolve_type(t)
    for it in quads_all:
        if it.op == "=" and it.a1.kind == OperandKind.TEMP \
                and it.a2.kind == OperandKind.DEREF and it.a2.base is not None:
            base_op = it.a2.base
            base_t = (fn.temps.get(base_op.index)
                      if base_op.kind == OperandKind.TEMP else None)
            pt = _res(base_t)
            if pt is not None and mod is not None \
                    and pt in getattr(mod, "ptr_types", {}):
                pointee = _res(mod.ptr_types[pt])
                dst_t = fn.temps.get(it.a1.index)
                if type_size(pointee) == 1 \
                        and type_size(_res(dst_t)) in (2, 4):
                    add_pref(it.a1.raw, ["WA"])

    for bb in fl.cfg.blocks:
        for it in bb.items:
            if not isinstance(it, Quad):
                continue
            if it.op == "=" and it.a1.kind == OperandKind.RETREG:
                if it.a2.kind in (OperandKind.TEMP, OperandKind.LOCAL,
                                  OperandKind.PARAM):
                    add_pref(it.a2.raw, ["HL"])
            elif it.op in ("+", "-", "&", "|", "^"):
                if it.op in ("&", "|", "^") and far_ptr_deref_return:
                    acc = ["BC"]
                elif it.re.raw in push_bound or it.a1.raw in push_bound:
                    acc = ["WA"]
                elif iz_byte_present:
                    acc = ["BC"]
                else:
                    acc = ["HL"]
                if it.op in ("&", "|", "^") \
                        and it.a1.kind in (OperandKind.SYMBOL,
                                            OperandKind.DEREF) \
                        and it.re is not None \
                        and it.re.kind in (OperandKind.TEMP, OperandKind.LOCAL):
                    re_t = fn.temps.get(it.re.index) \
                        if it.re.kind == OperandKind.TEMP else None
                    seen3: set[int] = set()
                    while mod is not None and re_t in getattr(mod, "typedefs", {}) and re_t not in seen3:
                        seen3.add(re_t); re_t = mod.typedefs[re_t]
                    if type_size(re_t) == 1:
                        acc = ["WA"]
                if it.a1.kind in (OperandKind.TEMP, OperandKind.LOCAL):
                    add_pref(it.a1.raw, acc)
                if it.re.kind in (OperandKind.TEMP, OperandKind.LOCAL):
                    add_pref(it.re.raw, acc)
                if it.a2.kind in (OperandKind.TEMP, OperandKind.LOCAL):
                    a2_pref = ["WA"]
                    if it.a2.raw in deref_loaded:
                        a2_pref = ["BC"]
                    add_pref(it.a2.raw, a2_pref)
            elif it.op in ("*", "/", "%"):
                if it.a1.kind in (OperandKind.TEMP, OperandKind.LOCAL):
                    add_pref(it.a1.raw, ["WA"])
                if it.a2.kind in (OperandKind.TEMP, OperandKind.LOCAL):
                    add_pref(it.a2.raw, ["BC"])
            elif it.op in ("<<", ">>"):
                var_shift = it.a2.kind not in (OperandKind.IMM_U,
                                               OperandKind.IMM_RAW)
                if it.a1.raw in deref_loaded and var_shift:
                    if it.a1.kind in (OperandKind.TEMP, OperandKind.LOCAL):
                        add_pref(it.a1.raw, ["WA"])
                    if it.re.kind in (OperandKind.TEMP, OperandKind.LOCAL):
                        add_pref(it.re.raw, ["BC"])
                else:
                    if it.a1.kind in (OperandKind.TEMP, OperandKind.LOCAL):
                        add_pref(it.a1.raw, ["HL"])
                    if it.re.kind in (OperandKind.TEMP, OperandKind.LOCAL):
                        if var_shift and has_deref_loaded_shift:
                            re_pref = ["BC"]
                        elif var_shift:
                            re_pref = ["HL", "BC"]
                        else:
                            re_pref = ["HL"]
                        add_pref(it.re.raw, re_pref)
                if it.a2.kind in (OperandKind.TEMP, OperandKind.LOCAL):
                    add_pref(it.a2.raw, ["WA"])
            elif it.op in ("==", "!=", "<", "<=", ">", ">="):
                if it.a1.kind in (OperandKind.TEMP, OperandKind.LOCAL):
                    add_pref(it.a1.raw, ["WA"])
            elif it.op in ("~", "COMPL"):
                if it.a1.kind in (OperandKind.TEMP, OperandKind.LOCAL):
                    add_pref(it.a1.raw, ["WA"])
                if it.re.kind in (OperandKind.TEMP, OperandKind.LOCAL):
                    add_pref(it.re.raw,
                             ["WA"] if has_deref_loaded_shift else ["HL"])

    if iz_byte_present:
        for it in quads_all:
            if it.op == "=" and it.a1.kind == OperandKind.TEMP \
                    and it.a2.kind == OperandKind.DEREF and it.a2.base is not None:
                base_op = it.a2.base
                base_t = (fn.temps.get(base_op.index)
                          if base_op.kind == OperandKind.TEMP else None)
                pt = _res(base_t)
                if pt is not None and mod is not None \
                        and pt in getattr(mod, "ptr_types", {}):
                    pointee = _res(mod.ptr_types[pt])
                    dst_t = fn.temps.get(it.a1.index)
                    if type_size(pointee) != 1 \
                            and type_size(_res(dst_t)) == 2:
                        is_shift_value = (it.a1.raw in deref_loaded
                                          and any(q.op in ("<<", ">>")
                                                  and q.a1.raw == it.a1.raw
                                                  and q.a2.kind not in (
                                                      OperandKind.IMM_U,
                                                      OperandKind.IMM_RAW)
                                                  for q in quads_all))
                        cur = pref.setdefault(it.a1.raw, [])
                        already_iy_ix = cur and cur[0] in ("IY", "IX")
                        if not is_shift_value and not already_iy_ix:
                            if "BC" in cur:
                                cur.remove("BC")
                            cur.insert(0, "BC")
                            if "HL" in cur:
                                cur.remove("HL")

    for v in xhl_conflict_loops:
        iv = fl.intervals.get(v)
        if iv is not None and iv.crosses_call:
            continue
        cur = pref.setdefault(v, [])
        if "BC" in cur:
            cur.remove("BC")
        cur.insert(0, "BC")
        if "HL" in cur:
            cur.remove("HL")

    def _is_u8_vreg(v):
        if v.startswith("T"):
            t = fn.temps.get(int(v[1:]))
        elif v.startswith("I"):
            t = next((l.type_ for l in fn.locals
                      if l.index == int(v[1:])), None)
        elif v.startswith("P"):
            t = next((p.type_ for i, p in enumerate(fn.params)
                      if i + 1 == int(v[1:])), None)
        else:
            return False
        if mod is not None:
            seen: set[int] = set()
            while t in getattr(mod, "typedefs", {}) and t not in seen:
                seen.add(t); t = mod.typedefs[t]
        return type_size(t) == 1
    for v in fl.intervals:
        if _is_u8_vreg(v) and not _octets_ix_iy():
            add_pref(v, [r for r in (CALLER_SAVED + CALLEE_SAVED)
                         if r not in ("IX", "IY")])
        else:
            add_pref(v, CALLER_SAVED + CALLEE_SAVED)
    return pref

def _overlaps(a: LiveInterval, b: LiveInterval) -> bool:
    return not (a.end < b.start or b.end < a.start)

def _call_result_vregs(fn: Function) -> set[str]:
    out: set[str] = set()
    for it in fn.body:
        if isinstance(it, Call) and it.result is not None \
                and it.result.kind == OperandKind.TEMP:
            out.add(it.result.raw)
    return out

def _coalesce_groups(fn: Function, fl: FunctionLiveness,
                     register_params: set[str] | None = None,
                     mod=None) -> dict[str, str]:
    if register_params is None:
        register_params = set()
    _lo_reads_total = None
    call_results = _call_result_vregs(fn)
    bc_hoisted = _hoisted_read_params(fn, fl) - _returned_params(fn)
    no_coalesce_src = call_results | bc_hoisted
    binop_uses: set[str] = set()
    for bb in fl.cfg.blocks:
        for it in bb.items:
            if isinstance(it, Quad) and it.op in (
                    "+", "-", "&", "|", "^", "<<", ">>", "UMINUS",
                    "*", "/", "%"):
                for o in (it.a1, it.a2, it.re):
                    if o is not None and o.kind in (
                            OperandKind.TEMP, OperandKind.LOCAL):
                        binop_uses.add(o.raw)
    deref_loaded = {it.a1.raw for bb in fl.cfg.blocks for it in bb.items
                    if isinstance(it, Quad) and it.op == "="
                    and it.a1.kind == OperandKind.TEMP
                    and it.a2.kind == OperandKind.DEREF}
    _pos: dict[int, int] = {}
    _p = 0
    for _bb in fl.cfg.blocks:
        for _it in _bb.items:
            _pos[id(_it)] = _p
            _p += 1

    def dies_here(v: str, it) -> bool:
        iv = fl.intervals.get(v)
        p = _pos.get(id(it))
        return iv is not None and p is not None and iv.end <= p

    parent: dict[str, str] = {}

    def find(x: str) -> str:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    membres: dict[str, list[str]] = {}

    def _interfere(x: str, y: str) -> bool:
        ix, iy = fl.intervals.get(x), fl.intervals.get(y)
        if ix is None or iy is None:
            return False
        return ix.start < iy.end and iy.start < ix.end

    def union(a: str, b: str):
        ra, rb = find(a), find(b)
        if ra == rb:
            return
        ma = membres.setdefault(ra, [ra])
        mb = membres.setdefault(rb, [rb])
        for x in ma:
            for y in mb:
                if not _interfere(x, y):
                    continue
                if x.startswith("P") and y.startswith("P"):
                    return
                if (x[0] in "PI") and (y[0] in "PI"):
                    return
                if not _genv("V2_NO_COALESCE_DEF_VIVANT") \
                        and (_def_pendant_vie(x, y) or _def_pendant_vie(y, x)):
                    return
        parent[rb] = ra
        membres[ra] = ma + mb
        membres.pop(rb, None)

    def _mort_apres(m: str, bb, idx: int) -> bool:
        if m in fl.live_out.get(bb.bid, ()):
            return False
        for suiv in bb.items[idx + 1:]:
            u, _d = quad_use_def(suiv)
            if m in u:
                return False
        return True

    _defs: dict[str, list] = {}
    _p = 0
    for _bb in fl.cfg.blocks:
        for _i, _it in enumerate(_bb.items):
            if isinstance(_it, Quad):
                _u, _d = quad_use_def(_it)
                for _v in _d:
                    _defs.setdefault(_v, []).append((_bb, _i, _it, _p))
            _p += 1

    def _def_pendant_vie(x: str, y: str) -> bool:
        iy = fl.intervals.get(y)
        if iy is None:
            return False
        for bb, idx, it, p in _defs.get(x, ()):
            if it.op == "=" and it.a2 is not None and it.a2.raw == y:
                continue
            if iy.start < p and _relu_avant_redef(y, bb, idx):
                return True
        return False

    def _relu_avant_redef(y: str, bb, idx: int) -> bool:
        for suiv in bb.items[idx + 1:]:
            u, d = quad_use_def(suiv)
            if y in u:
                return True
            if y in d:
                return False
        return y in fl.live_out.get(bb.bid, ())

    def groupe_meurt_ici(a1: str, it, bb, idx: int) -> bool:
        return all(dies_here(m, it) or _mort_apres(m, bb, idx)
                   for m in membres.get(find(a1), [find(a1)]))

    for v in fl.intervals:
        find(v)
    for bb in fl.cfg.blocks:
        for _idx, it in enumerate(bb.items):
            if not isinstance(it, Quad):
                continue
            vregs = (OperandKind.TEMP, OperandKind.LOCAL, OperandKind.PARAM)
            if (it.op in ("+", "-", "&", "|", "^", "UMINUS", "<<", ">>")
                    and it.a1.kind in vregs and it.re.kind in vregs):
                if it.op in ("<<", ">>") and it.a1.raw in deref_loaded \
                        and it.a2.kind not in (OperandKind.IMM_U,
                                               OperandKind.IMM_RAW):
                    pass
                elif not groupe_meurt_ici(it.a1.raw, it, bb, _idx):
                    pass
                else:
                    union(it.a1.raw, it.re.raw)
            elif (it.op in ("*", "/")
                    and it.a1.kind in vregs and it.re.kind in vregs
                    and it.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW)):
                n = (it.a2.index & 0xFFFF) if it.a2.index is not None else 0
                inplace = False
                if it.op == "/" and n >= 2 and (n & (n - 1)) == 0:
                    inplace = True
                if it.op == "*" and n >= 4 and (n & (n - 1)) == 0:
                    inplace = True
                if inplace and groupe_meurt_ici(it.a1.raw, it, bb, _idx):
                    union(it.a1.raw, it.re.raw)
            elif it.op == "=" and it.a1.kind in vregs \
                    and it.a2.kind in vregs:
                stack_param_copy = (it.a2.kind == OperandKind.PARAM
                                    and it.a2.raw not in register_params)
                _local_types = {l.index: l.type_ for l in fn.locals}
                _param_types = {i + 1: p.type_
                                for i, p in enumerate(fn.params)}
                def _resolve(t):
                    if mod is None or t is None:
                        return t
                    seen: set[int] = set()
                    while t in getattr(mod, "typedefs", {}) and t not in seen:
                        seen.add(t)
                        t = mod.typedefs[t]
                    return t
                def _vreg_size(o):
                    if o.kind == OperandKind.TEMP:
                        return type_size(_resolve(fn.temps.get(o.index)))
                    if o.kind == OperandKind.LOCAL:
                        return type_size(_resolve(_local_types.get(o.index)))
                    if o.kind == OperandKind.PARAM:
                        return type_size(_resolve(_param_types.get(o.index)))
                    return None
                s1 = _vreg_size(it.a1)
                s2 = _vreg_size(it.a2)
                size_mismatch = (s1 is not None and s2 is not None
                                 and s1 != s2
                                 and not (s2 == 4 and s1 == 2))
                local_corrupt = False
                if it.a2.kind == OperandKind.LOCAL \
                        and it.a1.kind == OperandKind.TEMP \
                        and it.a1.raw in binop_uses:
                    if _lo_reads_total is None or _genv("V2_NO_LO_READS_CACHE"):
                        _lo_reads_total = collections.Counter()
                        for it2 in (qq for bb in fl.cfg.blocks for qq in bb.items
                                    if isinstance(qq, Quad)):
                            for o in (it2.a1, it2.a2):
                                if o is not None and o.kind == OperandKind.LOCAL:
                                    _lo_reads_total[o.index] += 1
                    lo_reads = _lo_reads_total[it.a2.index] - 1
                    if lo_reads >= 2:
                        local_corrupt = True
                src_redef = False
                _pc = _pos.get(id(it))
                _ivd = fl.intervals.get(it.a1.raw)
                if _pc is not None and _ivd is not None:
                    for _bb2 in fl.cfg.blocks:
                        for _it2 in _bb2.items:
                            _p2 = _pos.get(id(_it2))
                            if _p2 is None or _p2 <= _pc or _p2 >= _ivd.end:
                                continue
                            if not isinstance(_it2, Quad):
                                continue
                            _d = set()
                            if _it2.re is not None and _it2.re.kind in vregs:
                                _d.add(_it2.re.raw)
                            if _it2.op.endswith("=") and _it2.op != "==" \
                                    and _it2.a1 is not None \
                                    and _it2.a1.kind in vregs:
                                _d.add(_it2.a1.raw)
                            if it.a2.raw in _d:
                                src_redef = True
                                break
                        if src_redef:
                            break
                blocked = it.a2.raw in no_coalesce_src \
                    or it.a1.raw in getattr(fl, "rematerializable", set()) \
                    or stack_param_copy \
                    or size_mismatch \
                    or local_corrupt \
                    or src_redef
                if blocked and it.a2.raw in call_results \
                        and it.a1.raw not in binop_uses \
                        and it.a2.raw not in binop_uses:
                    blocked = False
                if not blocked:
                    union(it.a1.raw, it.a2.raw)
    return {v: find(v) for v in fl.intervals}

@dataclass
class ScaledChain:
    base_add: object
    skip: set
    idx_op: object
    size: int
    offset: int
    base_param: object
    ptr_local: str | None
    chain_temps: set
    field_temps: set

def find_scaled_addr_chains(cfg) -> list[ScaledChain]:
    quads = [it for bb in cfg.blocks for it in bb.items if isinstance(it, Quad)]

    def dest(q):
        return q.a1 if q.op == "=" else q.re

    producers: dict[str, Quad] = {}
    for q in quads:
        d = dest(q)
        if d is not None and d.kind == OperandKind.TEMP:
            producers[d.raw] = q

    imm = (OperandKind.IMM_U, OperandKind.IMM_LU, OperandKind.IMM_RAW)
    chains: list[ScaledChain] = []
    for q in quads:
        if q.op != "+" or q.re is None or q.re.kind != OperandKind.TEMP:
            continue
        for base, other in ((q.a1, q.a2), (q.a2, q.a1)):
            if base.kind not in (OperandKind.PARAM, OperandKind.LOCAL)                     or other.kind != OperandKind.TEMP:
                continue
            skip = {id(q)}
            chain_temps = {q.re.raw, other.raw}
            offset = 0
            p = producers.get(other.raw)
            if p is None:
                continue
            if p.op == "+" and p.a2.kind in imm \
                    and p.a1.kind == OperandKind.TEMP:
                offset = p.a2.index & 0xFFFFFFFF
                skip.add(id(p))
                chain_temps.add(p.a1.raw)
                p = producers.get(p.a1.raw)
                if p is None:
                    break
            if p.op == "*" and p.a2.kind in imm \
                    and p.a1.kind == OperandKind.TEMP:
                size = p.a2.index & 0xFFFFFFFF
                skip.add(id(p))
                chain_temps.add(p.a1.raw)
                idx_op = p.a1
                pi = producers.get(p.a1.raw)
                if pi is not None and pi.op == "=" \
                        and pi.a1.raw == p.a1.raw:
                    idx_op = pi.a2
                    skip.add(id(pi))
            else:
                size = 1
                idx_op = other
                if p.op == "=" and p.a1.raw == other.raw:
                    idx_op = p.a2
                    skip.add(id(p))
            ptr_local = None
            for c in quads:
                if c.op == "=" and c.a2.kind == OperandKind.TEMP \
                        and c.a2.raw == q.re.raw \
                        and c.a1.kind in (OperandKind.LOCAL, OperandKind.TEMP):
                    ptr_local = c.a1.raw
                    skip.add(id(c))
                    break
            field_temps: set = set()
            if ptr_local is not None:
                for c in quads:
                    if c.op == "+" and c.re is not None \
                            and c.re.kind == OperandKind.TEMP \
                            and c.a2.kind in imm \
                            and c.a1.kind in (OperandKind.LOCAL,
                                              OperandKind.TEMP) \
                            and c.a1.raw == ptr_local:
                        field_temps.add(c.re.raw)
            if size == 1 and (ptr_local is None or ptr_local != base.raw):
                break
            if not _genv("V2_NO_ECHELLE_LECTEUR_EXT"):
                _inter = chain_temps - {q.re.raw}
                if any(v in _inter
                       for bb in cfg.blocks for it in bb.items
                       if id(it) not in skip
                       for v in quad_use_def(it)[0]):
                    break
            chains.append(ScaledChain(
                base_add=q, skip=skip, idx_op=idx_op, size=size,
                offset=offset, base_param=base, ptr_local=ptr_local,
                chain_temps=chain_temps, field_temps=field_temps))
            break
    return chains

def _call_crossing_arg_params(fn: Function, fl: FunctionLiveness, mod) -> set:
    if mod is None:
        return set()
    written: set[str] = set()
    counts: dict[str, int] = {}
    arg_count: dict[str, int] = {}
    for bb in fl.cfg.blocks:
        for it in bb.items:
            u, d = quad_use_def(it)
            for v in d:
                if v.startswith("P"):
                    written.add(v)
            for v in u:
                if v.startswith("P"):
                    counts[v] = counts.get(v, 0) + 1
            if isinstance(it, CallArg) and it.arg.kind == OperandKind.PARAM:
                arg_count[it.arg.raw] = arg_count.get(it.arg.raw, 0) + 1
    out = OrderedSet()
    for v, c in counts.items():
        if v in written or arg_count.get(v, 0) < 2:
            continue
        iv = fl.intervals.get(v)
        if not (c >= 2 and iv is not None and iv.crosses_call):
            continue
        try:
            t = fn.params[int(v[1:]) - 1].type_
        except (ValueError, IndexError):
            continue
        seen: set[int] = set()
        while t in getattr(mod, "typedefs", {}) and t not in seen:
            seen.add(t)
            t = mod.typedefs[t]
        if t in getattr(mod, "ptr_types", {}):
            continue
        if type_size(t) == 2:
            out.add(v)
    return out

def allocate(fn: Function, fl: FunctionLiveness | None = None,
             mod=None, use_graph_coloring: bool = False,
             reserved: set | None = None) -> Allocation:
    if fl is None:
        fl = compute_liveness(fn)

    graph_coloring_hint: dict[str, str] = {}
    if use_graph_coloring:
        try:
            from regcoloring import graph_color_function, assignments
            vregs = graph_color_function(fn, fl, mod)
            graph_coloring_hint = assignments(vregs)
        except Exception as e:
            import sys
            print(f"[regalloc] graph_coloring échoué pour {fn.name}: {e}",
                  file=sys.stderr)
    rematerializable: set[str] = set()
    quads_for_pos = []
    block_start: dict[int, int] = {}
    p = 0
    for bb in fl.cfg.blocks:
        block_start[bb.bid] = p
        for off, it in enumerate(bb.items):
            quads_for_pos.append((p, it))
            p += 1
    _defs: dict[str, list] = {}
    _uses: dict[str, list] = {}
    _pas_que_cmp: set[str] = set()
    _cmp_count: dict[str, int] = {}
    for pos, it in quads_for_pos:
        if not isinstance(it, Quad):
            continue
        _vus = []
        if it.a1.kind == OperandKind.TEMP:
            _vus.append(it.a1.raw)
        if it.a2.kind == OperandKind.TEMP and it.a2.raw not in _vus:
            _vus.append(it.a2.raw)
        for v in _vus:
            if it.re is not None and it.re.kind == OperandKind.TEMP and it.re.raw == v:
                continue
            if it.op == "=" and it.a1.kind == OperandKind.TEMP \
                    and it.a1.raw == v and it.a2.kind == OperandKind.PARAM:
                _defs.setdefault(v, []).append((pos, it.a2.raw))
                continue
            ref_a1 = it.a1.kind == OperandKind.TEMP and it.a1.raw == v
            _uses.setdefault(v, []).append(pos)
            if it.op in ("==", "!=") and ref_a1 \
                    and it.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW):
                _cmp_count[v] = _cmp_count.get(v, 0) + 1
            else:
                _pas_que_cmp.add(v)
    for v, iv in list(fl.intervals.items()):
        if not v.startswith("T"):
            continue
        defs = _defs.get(v, [])
        uses = _uses.get(v, [])
        only_cmp = v not in _pas_que_cmp
        cmp_count = _cmp_count.get(v, 0)
        if (len(defs) == 1 and uses and only_cmp and cmp_count >= 2
                and uses[0] > defs[0][0]):
            iv.start = uses[0]
            iv.end = max(iv.end, uses[-1])
            rematerializable.add(v)
    fl.rematerializable = rematerializable
    pref = compute_preferences(fn, fl, mod=mod)
    alloc = Allocation(fn_name=fn.name,
                       graph_coloring_hint=graph_coloring_hint)

    void_temps = {f"T{i}" for i, t in fn.temps.items() if t == 1}

    cond_temps: set[str] = set()
    operand_temps: set[str] = set()
    for bb in fl.cfg.blocks:
        for it in bb.items:
            if isinstance(it, Branch) and it.cond is not None \
                    and it.cond.kind == OperandKind.TEMP:
                cond_temps.add(it.cond.raw)
            if isinstance(it, Quad):
                for o in (it.a1, it.a2):
                    if o is None:
                        continue
                    if o.kind == OperandKind.TEMP:
                        operand_temps.add(o.raw)
                    elif o.kind == OperandKind.DEREF and o.base is not None \
                            and o.base.kind == OperandKind.TEMP:
                        operand_temps.add(o.base.raw)
    branch_flag_temps = cond_temps - operand_temps
    void_temps |= branch_flag_temps

    addr_temps: set[str] = set()
    for bb in fl.cfg.blocks:
        for it in bb.items:
            _cal = getattr(it, "callee", None) if isinstance(it, Call) else None
            if _cal is not None and _cal.kind == OperandKind.DEREF \
                    and _cal.base is not None \
                    and _cal.base.kind == OperandKind.TEMP:
                addr_temps.add(_cal.base.raw)
            if not isinstance(it, Quad):
                continue
            if it.op == "ADDR" and it.re is not None \
                    and it.re.kind == OperandKind.TEMP:
                addr_temps.add(it.re.raw)
            for o in (it.a1, it.a2):
                if o is not None and o.kind == OperandKind.DEREF \
                        and o.base is not None \
                        and o.base.kind == OperandKind.TEMP:
                    addr_temps.add(o.base.raw)
    for ch in find_scaled_addr_chains(fl.cfg):
        addr_temps |= ch.chain_temps
        if ch.ptr_local is not None:
            addr_temps.add(ch.ptr_local)
    def _temp_sz(o):
        if o is not None and o.kind == OperandKind.TEMP:
            t = fn.temps.get(o.index)
            return type_size(t) if t is not None else None
        return None
    for bb in fl.cfg.blocks:
        for it in bb.items:
            if not (isinstance(it, Quad) and it.op == "+" and it.re is not None
                    and it.re.kind == OperandKind.TEMP
                    and (it.a1.kind == OperandKind.DEREF
                         or it.a2.kind == OperandKind.DEREF)):
                continue
            if any(_temp_sz(o) == 4 for o in (it.a1, it.a2)):
                addr_temps.add(it.re.raw)
                for o in (it.a1, it.a2):
                    if _temp_sz(o) == 4:
                        addr_temps.add(o.raw)
    void_temps |= addr_temps

    promoted = OrderedSet()
    quads_all = [it for bb in fl.cfg.blocks for it in bb.items
                 if isinstance(it, Quad)]
    copy_src: dict[str, str] = {}
    def_of: dict[str, Quad] = {}
    for it in quads_all:
        if it.re is not None and it.re.kind == OperandKind.TEMP:
            def_of[it.re.raw] = it
        if it.op == "=" and it.a1.kind == OperandKind.TEMP \
                and it.a2.kind in (OperandKind.TEMP, OperandKind.PARAM):
            copy_src[it.a1.raw] = it.a2.raw

    def _resolve_copy_root(raw: str) -> str:
        seen: set[str] = set()
        cur = raw
        while cur in copy_src and cur not in seen:
            seen.add(cur)
            cur = copy_src[cur]
        return cur

    def _is_small_loop_update(dst_param: str, src) -> bool:
        imm_kinds = (OperandKind.IMM_U, OperandKind.IMM_RAW)
        if src.kind == OperandKind.TEMP:
            q = def_of.get(src.raw)
            if q is None or q.op not in ("+", "-"):
                return False
            for a, b in ((q.a1, q.a2), (q.a2, q.a1)):
                if a.kind == OperandKind.TEMP \
                        and _resolve_copy_root(a.raw) == dst_param \
                        and b.kind in imm_kinds \
                        and (b.index & 0xFFFF) <= 8:
                    return True
        return False

    for bb in fl.cfg.blocks:
        for it in bb.items:
            if not isinstance(it, Quad):
                continue
            if it.a1.kind != OperandKind.PARAM:
                continue
            if it.op in ("+=", "-=") \
                    and it.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW) \
                    and (it.a2.index & 0xFFFF) <= 8:
                promoted.add(it.a1.raw)
            elif it.op == "=" and _is_small_loop_update(it.a1.raw, it.a2):
                promoted.add(it.a1.raw)
    promoted |= _hoisted_read_params(fn, fl)
    promoted |= _call_crossing_arg_params(fn, fl, mod)
    if not _genv("V2_NO_PARAM_4_HORS_R16"):
        def _param_4(v):
            try:
                t = fn.params[int(v[1:]) - 1].type_
            except (ValueError, IndexError):
                return False
            seen = set()
            while mod is not None and t in getattr(mod, "typedefs", {})                     and t not in seen:
                seen.add(t)
                t = mod.typedefs[t]
            return (isinstance(t, int) and 17 <= t <= 25)                 or (mod is not None and t in getattr(mod, "ptr_types", {}))                 or type_size(t) == 4
        promoted = OrderedSet(v for v in promoted if not _param_4(v))
    if not _genv("V2_NO_PARAM_ADRESSE"):
        _p_adr = {it.a1.raw for it in quads_all
                  if it.op == "ADDR" and it.a1 is not None
                  and it.a1.kind == OperandKind.PARAM}
        promoted = OrderedSet(v for v in promoted if v not in _p_adr)

    leader = _coalesce_groups(fn, fl, register_params=promoted, mod=mod)
    alloc.coalesce_leader = dict(leader)
    def _resolve_sz(tid):
        seen = set()
        while tid is not None and tid not in seen:
            seen.add(tid)
            if mod is not None and tid in getattr(mod, "ptr_types", ()):
                return 4
            if mod is not None and tid in getattr(mod, "typedefs", ()):
                tid = mod.typedefs[tid]
                continue
            if mod is not None and tid in getattr(mod, "qualified_types", ()):
                tid = mod.qualified_types[tid]
                continue
            return type_size(tid)
        return None
    _local_sz = {f"I{l.index}": (_resolve_sz(l.type_) or 0) for l in fn.locals}
    _addr_taken = {
        it.a1.raw
        for bb in fl.cfg.blocks for it in bb.items
        if isinstance(it, Quad) and it.op == "ADDR"
        and it.a1 is not None and it.a1.kind == OperandKind.LOCAL
    }
    _addr_taken = {v for v in _addr_taken
                   if v in fl.intervals and 0 < _local_sz.get(v, 0) <= 2}
    for _v in _addr_taken:
        alloc.spilled.add(_v)
    import os as _os_ag
    _agregats: set = set()
    if mod is not None and not _os_ag.environ.get("V2_NO_AGREGAT_HORS_ALLOC"):
        _sids = {s.sid for s in getattr(mod, "structs", ())}
        _arr = getattr(mod, "array_types", {}) or {}
        for l in fn.locals:
            tid, vus = l.type_, set()
            while tid is not None and tid not in vus:
                vus.add(tid)
                if tid in getattr(mod, "typedefs", ()):
                    tid = mod.typedefs[tid]
                elif tid in getattr(mod, "qualified_types", ()):
                    tid = mod.qualified_types[tid]
                else:
                    break
            if tid in _arr or tid in _sids:
                _agregats.add(f"I{l.index}")
    group_iv: dict[str, LiveInterval] = {}
    group_members: dict[str, list[str]] = {}
    for v, iv in fl.intervals.items():
        if v in _agregats:
            continue
        is_promoted_param = v in promoted or (
            v.startswith("P") and leader.get(v) in
            {leader.get(p) for p in promoted})
        if not (v.startswith("T") or v.startswith("I") or is_promoted_param):
            continue
        if v in void_temps:
            continue
        if v in _addr_taken:
            continue
        lead = leader[v]
        group_members.setdefault(lead, []).append(v)
        if lead in group_iv:
            g = group_iv[lead]
            g.start = min(g.start, iv.start)
            g.end = max(g.end, iv.end)
            g.crosses_call = g.crosses_call or iv.crosses_call
        else:
            group_iv[lead] = LiveInterval(
                vreg=lead, start=iv.start, end=iv.end,
                crosses_call=iv.crosses_call)

    to_alloc = list(group_iv.values())
    to_alloc.sort(key=lambda iv: (iv.start, iv.end))

    active: list[LiveInterval] = []
    reg_of: dict[str, str] = {}
    free: set[str] = set(ALLOCATABLE) - set(reserved or ())

    def expire(point: int):
        nonlocal active
        survivors = []
        for iv in active:
            if iv.end < point:
                free.add(reg_of[iv.vreg])
            else:
                survivors.append(iv)
        active = survivors

    def _vreg_size_for_pref(v):
        if v.startswith("T"):
            t = fn.temps.get(int(v[1:]))
        elif v.startswith("I"):
            t = next((l.type_ for l in fn.locals
                      if l.index == int(v[1:])), None)
        elif v.startswith("P"):
            t = next((p.type_ for i, p in enumerate(fn.params)
                      if i + 1 == int(v[1:])), None)
        else:
            return None
        if mod is not None:
            seen: set[int] = set()
            while t in getattr(mod, "typedefs", {}) and t not in seen:
                seen.add(t); t = mod.typedefs[t]
            if t is not None and t in getattr(mod, "ptr_types", {}):
                return 4
        return type_size(t)

    call_results_4b = {v for v in _call_result_vregs(fn)
                       if _vreg_size_for_pref(v) == 4}

    def group_pref(lead: str) -> list[str]:
        out: list[str] = []
        members = group_members.get(lead, [lead])
        has_u8 = any(_vreg_size_for_pref(m) == 1 for m in members)             and not _octets_ix_iy()
        crosses = any(fl.intervals.get(m) is not None
                      and fl.intervals[m].crosses_call for m in members)
        forbid: set = set()
        for m in members:
            iv = fl.intervals.get(m)
            if iv is not None:
                forbid |= getattr(iv, "forbidden", set())
        if any(m in call_results_4b for m in members):
            import os as _os
            _seules = _genv("V2_RESULTAT_APPEL_TRAVERSANT", "")
            if crosses and not _genv("V2_NO_RESULTAT_APPEL_TRAVERSANT") \
                    and not (_seules and fn.name not in _seules.split(",")):
                return []
            return ["HL"]
        if crosses:
            return [r for r in CALLEE_SAVED
                    if r not in forbid and not (has_u8 and r in ("IX", "IY"))]
        for m in members:
            for r in pref.get(m, []):
                if r in forbid or (has_u8 and r in ("IX", "IY")):
                    continue
                if r not in out:
                    out.append(r)
        pool = [r for r in ALLOCATABLE
                if r not in forbid and not (has_u8 and r in ("IX", "IY"))]
        for r in pool:
            if r not in out:
                out.append(r)
        return out

    for iv in to_alloc:
        expire(iv.start)
        chosen = None
        _prefs = group_pref(iv.vreg)
        for r in _prefs:
            if r in free:
                chosen = r
                break
        if chosen is None:
            for m in group_members.get(iv.vreg, [iv.vreg]):
                alloc.spilled.add(m)
            continue
        reg_of[iv.vreg] = chosen
        free.discard(chosen)
        active.append(iv)
        active.sort(key=lambda x: x.end)
        for m in group_members.get(iv.vreg, [iv.vreg]):
            alloc.mapping[m] = chosen
        if chosen in CALLEE_SAVED and chosen not in alloc.callee_saved_used:
            alloc.callee_saved_used.append(chosen)

    for p in promoted:
        if p in alloc.mapping:
            alloc.promoted_params[p] = alloc.mapping[p]

    if use_graph_coloring and graph_coloring_hint:
        try:
            from regcoloring import (graph_color_function, apply_to_allocation)
            vregs_gc = graph_color_function(fn, fl, mod,
                                            reserves=reserved)
            apply_to_allocation(vregs_gc, alloc)
            new_callee = []
            for v, r in alloc.mapping.items():
                if r in CALLEE_SAVED and r not in new_callee:
                    new_callee.append(r)
            alloc.callee_saved_used = new_callee
            alloc.promoted_params = {p: alloc.mapping[p]
                                      for p in promoted if p in alloc.mapping}
        except Exception:
            pass

    return alloc

def _dump(fn: Function) -> None:
    fl = compute_liveness(fn)
    alloc = allocate(fn, fl)
    print(f"=== regalloc {fn.name} ===")
    for v, r in sorted(alloc.mapping.items()):
        iv = fl.intervals[v]
        x = " (cc)" if iv.crosses_call else ""
        print(f"    {v} -> {r}  [{iv.start}..{iv.end}]{x}")
    if alloc.spilled:
        print(f"    spilled: {sorted(alloc.spilled)}")
    if alloc.callee_saved_used:
        print(f"    callee-saved à sauver: {alloc.callee_saved_used}")

if __name__ == "__main__":
    from tac_parser import parse_tac_file
    if len(sys.argv) < 2:
        print("usage: regalloc.py <file.tac> [fn_name]")
        sys.exit(1)
    mod = parse_tac_file(sys.argv[1])
    want = sys.argv[2] if len(sys.argv) > 2 else None
    for fn in mod.functions:
        if want and fn.name != want:
            continue
        _dump(fn)
        print()
