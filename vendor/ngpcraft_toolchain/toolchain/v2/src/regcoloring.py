#!/usr/bin/env python3
from __future__ import annotations

import os
from ordset import OrderedSet
import sys
from dataclasses import dataclass, field

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

R8_NAMES = [
    "A",     "W",     "QWA_L", "QWA_H",
    "C",     "B",     "QBC_L", "QBC_H",
    "E",     "D",     "QDE_L", "QDE_H",
    "L",     "H",     "QHL_L", "QHL_H",
    "IXL",   "IXH",   "QIXL",  "QIXH",
    "IYL",   "IYH",   "QIYL",  "QIYH",
    "IZL",   "IZH",   "QIZL",  "QIZH",
    "SPL",   "SPH",   "QSPL",  "QSPH",
]
assert len(R8_NAMES) == 32

R16_NAMES = [
    "WA", "QWA", "BC", "QBC", "DE", "QDE", "HL", "QHL",
    "IX", "QIX", "IY", "QIY", "IZ", "QIZ", "SP", "QSP",
]
assert len(R16_NAMES) == 16

R32_NAMES = [
    "XWA", "XBC", "XDE", "XHL", "XIX", "XIY", "XIZ", "XSP",
]
assert len(R32_NAMES) == 8

def phys_reg_name(phys_id: int) -> str:
    if 0x00 <= phys_id < 0x20:
        return R8_NAMES[phys_id]
    if 0x20 <= phys_id < 0x30:
        return R16_NAMES[phys_id - 0x20]
    if 0x30 <= phys_id < 0x38:
        return R32_NAMES[phys_id - 0x30]
    raise ValueError(f"phys reg ID invalide : 0x{phys_id:02x}")

PHYS_ID_OF = {name: i for i, name in enumerate(R8_NAMES)}
PHYS_ID_OF.update({name: 0x20 + i for i, name in enumerate(R16_NAMES)})
PHYS_ID_OF.update({name: 0x30 + i for i, name in enumerate(R32_NAMES)})

def phys_reg_to_mask(phys_id: int) -> int:
    if phys_id < 0x20:
        return 1 << phys_id
    if phys_id < 0x30:
        return 3 << ((phys_id * 2) & 0x1F)
    return 0xF << (((phys_id * 4) + 0x40) & 0x1F)

def size_of_phys_id(phys_id: int) -> int:
    nibble = phys_id >> 4
    if nibble == 0:
        return 1
    if nibble == 1:
        return 1
    if nibble == 2:
        return 2
    if nibble == 3:
        return 4
    raise ValueError(f"phys reg ID hors bornes : 0x{phys_id:02x}")

_R8_LOOPS_NORMAL = [
    (0, 13, 4),
    (1, 14, 4),
    (3, 16, 4),
    (2, 15, 4),
    (0x10, 0x19, 4),
    (0x11, 0x1A, 4),
    (0x12, 0x1B, 4),
    (0x13, 0x1C, 4),
]

_R8_IDS_IZ_FIRST = [0x1A, 0x1B, 0x18, 0x19]

ISEL_SAFE_R8 = [0x18, 0x14, 0x10, 0x00, 0x04, 0x08, 0x0C]
ISEL_SAFE_R16 = [0x20, 0x22, 0x24, 0x26, 0x28, 0x2A, 0x2C]
ISEL_SAFE_R32 = [0x30, 0x31, 0x32, 0x33, 0x34, 0x35, 0x36]

def choose_color(forbidden_mask: int, size_class: int,
                  weight_flags: int) -> int:
    sz = size_class & 3
    iz_first = (weight_flags & 0x40) != 0
    u_var3 = 0x18 if iz_first else 0

    while True:
        bVar1 = False
        local_c = forbidden_mask
        if (weight_flags & 0x1000) != 0:
            weight_flags &= ~0x1000
            if sz == 1:
                local_c |= 0xFFFFCCCC
            elif sz == 2:
                local_c |= 0xFCCCCCCC
            bVar1 = True
        if (weight_flags & 0x2000) != 0:
            weight_flags &= ~0x2000
            local_c |= 0xFFFFFFF0
            bVar1 = True

        if sz == 1:
            if u_var3 == 0x18:
                for phys_id in _R8_IDS_IZ_FIRST:
                    if (local_c & (1 << phys_id)) == 0:
                        return phys_id
            else:
                for start, stop, step in _R8_LOOPS_NORMAL:
                    phys_id = start
                    while phys_id < stop:
                        if (local_c & (1 << phys_id)) == 0:
                            return phys_id
                        phys_id += step
        elif sz == 2:
            local_8 = u_var3
            while local_8 < 0x20:
                if (local_c & (3 << local_8)) == 0:
                    return (local_8 // 2) + 0x20
                local_8 += 4
            local_8 = u_var3
            while local_8 < 0x20:
                if (local_c & (0xC << local_8)) == 0:
                    return (local_8 // 2) + 0x21
                local_8 += 4
        else:
            local_8 = u_var3
            while local_8 < 0x20:
                if (local_c & (0xF << local_8)) == 0:
                    return (local_8 // 4) + 0x30
                local_8 += 4

        if not bVar1:
            return -1

def size_class_for(size_bytes: int) -> int:
    if size_bytes == 1:
        return 1
    if size_bytes == 2:
        return 2
    return 4

CALLER_SAVED_MASK = 0x0000FFFF

PHYS_A   = 0x00
PHYS_W   = 0x01
PHYS_L   = 0x0C
PHYS_H   = 0x0D
PHYS_WA  = 0x20
PHYS_BC  = 0x22
PHYS_DE  = 0x24
PHYS_HL  = 0x26
PHYS_XWA = 0x30
PHYS_XBC = 0x31
PHYS_XDE = 0x32
PHYS_XHL = 0x33

@dataclass
class VregInfo:
    raw: str
    size: int
    clobber_mask: int = 0
    allowed_mask: int = 0xFFFFFFFF
    interferes_with: set[str] = field(default_factory=set)
    color: int = -1
    flags: int = 0

    @property
    def size_class(self) -> int:
        return self.size if self.size in (1, 2, 4) else 4

def _vreg_size(fn, raw: str, mod) -> int:
    from interference import _vreg_size as _impl
    sz = _impl(fn, raw, mod)
    return sz if sz else 2

def build_interference_graph(fn, fl=None, mod=None) -> dict[str, VregInfo]:
    from liveness import compute_liveness, quad_use_def, _vreg_name
    from tac_parser import (
        Quad, Branch, CallArg, Call, OperandKind,
    )

    if fl is None:
        fl = compute_liveness(fn)

    vregs: dict[str, VregInfo] = {}

    def ensure(raw: str) -> VregInfo:
        if raw not in vregs:
            vregs[raw] = VregInfo(raw=raw, size=_vreg_size(fn, raw, mod))
        return vregs[raw]

    for bb in fl.cfg.blocks:
        for it in bb.items:
            u, d = quad_use_def(it)
            for v in u | d:
                if v.startswith("P"):
                    continue
                ensure(v)

    for bb in fl.cfg.blocks:
        n = len(bb.items)
        live_after = set(fl.live_out[bb.bid])
        live_before: list[set[str]] = [set() for _ in range(n)]
        apres: list[set[str]] = [set() for _ in range(n)]
        _ud = [tuple(map(set, quad_use_def(x))) for x in bb.items]
        for off in range(n - 1, -1, -1):
            u, d = _ud[off]
            apres[off] = set(live_after)
            live_before[off] = (live_after - d) | u
            live_after = live_before[off]

        for off in range(n):
            it = bb.items[off]
            u, d = _ud[off]
            occupied = live_before[off] | d

            copie = None
            if isinstance(it, Quad):
                if it.op == "=" \
                        and it.a1.kind in (OperandKind.TEMP,
                                           OperandKind.LOCAL) \
                        and it.a2.kind in (OperandKind.TEMP,
                                           OperandKind.LOCAL,
                                           OperandKind.DEREF):
                    v_src = _vreg_name(it.a2)
                    if v_src and v_src not in apres[off]:
                        copie = (it.a1.raw, v_src)
                elif it.op != "=" and _vreg_name(it.re) \
                        and _vreg_name(it.a2) is None:
                    v_src = _vreg_name(it.a1)
                    if v_src and v_src not in apres[off]:
                        copie = (_vreg_name(it.re), v_src)

            for va in occupied:
                autres = occupied - {va}
                if copie is not None and va in copie:
                    autres = autres - set(copie)
                ensure(va).interferes_with |= autres

            if isinstance(it, Call):
                for v in live_before[off]:
                    ensure(v).clobber_mask |= CALLER_SAVED_MASK

    for _p in [k for k in vregs if k.startswith("P")]:
        del vregs[_p]
    for _v in vregs.values():
        _v.interferes_with = {n for n in _v.interferes_with
                              if not n.startswith("P")}

    return vregs

K_DEGREE = {1: 16, 2: 8, 4: 4}

def color_graph(vregs: dict[str, VregInfo]) -> bool:
    pushed: list[str] = []
    remaining = dict(vregs)
    deg: dict[str, int] = {raw: len(v.interferes_with)
                            for raw, v in remaining.items()}
    while remaining:
        chosen = min(remaining, key=lambda r: (deg[r], r))
        pushed.append(chosen)
        for nb in remaining[chosen].interferes_with:
            if nb in deg:
                deg[nb] -= 1
        del remaining[chosen]

    all_success = True
    for raw in reversed(pushed):
        v = vregs[raw]
        forbidden = v.clobber_mask
        for nb in v.interferes_with:
            nb_v = vregs[nb]
            if nb_v.color >= 0:
                forbidden |= phys_reg_to_mask(nb_v.color)
        if v.allowed_mask != 0xFFFFFFFF:
            forbidden |= (~v.allowed_mask) & 0xFFFFFFFF

        color = choose_color(forbidden, v.size_class, v.flags)
        if color < 0:
            color = choose_color(forbidden, v.size_class, v.flags | 0x3000)
        if color < 0:
            all_success = False
            v.color = -1
            continue
        v.color = color
        new_mask = phys_reg_to_mask(color)
        for nb in v.interferes_with:
            vregs[nb].clobber_mask |= new_mask

    return all_success

def assignments(vregs: dict[str, VregInfo]) -> dict[str, str]:
    return {raw: phys_reg_name(v.color)
            for raw, v in vregs.items() if v.color >= 0}

ABI_PARAM_REGS_BY_SIZE = {
    1: [PHYS_A,   PHYS_BC & ~1, PHYS_DE & ~1],
    2: [PHYS_WA,  PHYS_BC, PHYS_DE],
    4: [PHYS_XWA, PHYS_XBC, PHYS_XDE],
}
ABI_PARAM_REGS_BY_SIZE = {
    1: [0x00, 0x04, 0x08],
    2: [0x20, 0x22, 0x24],
    4: [0x30, 0x31, 0x32],
}

def _returned_vregs(fn) -> set[str]:
    from tac_parser import Quad, OperandKind
    from liveness import _vreg_name
    direct: set[str] = set()
    for bb in [None]:
        pass
    for bb in getattr(fn, 'body', []) or []:
        pass
    return direct

def precolor_returned_vregs(vregs: dict[str, VregInfo], fn, fl) -> None:
    from tac_parser import Quad, OperandKind
    from liveness import _vreg_name

    returned = OrderedSet()
    for bb in fl.cfg.blocks:
        for it in bb.items:
            if isinstance(it, Quad) and it.op == "=" \
                    and it.a1.kind == OperandKind.RETREG \
                    and it.a2.kind in (OperandKind.TEMP, OperandKind.LOCAL):
                returned.add(it.a2.raw)
    changed = True
    while changed:
        changed = False
        for bb in fl.cfg.blocks:
            for it in bb.items:
                if isinstance(it, Quad) and it.op == "=" \
                        and it.a1.kind == OperandKind.TEMP \
                        and it.a1.raw in returned \
                        and it.a2.kind in (OperandKind.TEMP, OperandKind.LOCAL) \
                        and it.a2.raw not in returned:
                    returned.add(it.a2.raw)
                    changed = True

    for raw in returned:
        if raw not in vregs:
            continue
        v = vregs[raw]
        sz = v.size
        if sz == 1:
            phys_id = PHYS_L
        elif sz == 2:
            phys_id = PHYS_HL
        else:
            phys_id = PHYS_XHL
        mask = phys_reg_to_mask(phys_id)
        if v.allowed_mask == 0xFFFFFFFF and not (v.clobber_mask & mask):
            v.allowed_mask = mask

def precolor_abi(vregs: dict[str, VregInfo], fn) -> None:
    for i, param in enumerate(fn.params[:3]):
        raw = f"P{i + 1}"
        if raw not in vregs:
            continue
        v = vregs[raw]
        regs_for_size = ABI_PARAM_REGS_BY_SIZE.get(v.size)
        if regs_for_size is None or i >= len(regs_for_size):
            continue
        phys_id = regs_for_size[i]
        abi_mask = phys_reg_to_mask(phys_id)
        if v.clobber_mask & abi_mask:
            v.flags |= 0x40
        else:
            v.allowed_mask = abi_mask
            v.flags |= 0x40

def _mask_famille(mask: int) -> int:
    out = 0
    for g in range(8):
        if mask & (0xF << (g * 4)):
            out |= 0xF << (g * 4)
    return out

def coalesce_copy_chains(vregs: dict[str, VregInfo], fn, fl) -> None:
    from tac_parser import Quad, OperandKind
    from liveness import _vreg_name

    copies: dict[str, str] = {}
    for bb in fl.cfg.blocks:
        for it in bb.items:
            if not isinstance(it, Quad):
                continue
            if it.op != "=":
                v_re = _vreg_name(it.re)
                v_a1 = _vreg_name(it.a1)
                if v_re and v_a1 and _vreg_name(it.a2) is None:
                    copies.setdefault(v_re, v_a1)
                continue
            if it.a1.kind not in (OperandKind.TEMP, OperandKind.LOCAL) \
                    or it.a2.kind not in (OperandKind.TEMP,
                                          OperandKind.PARAM,
                                          OperandKind.LOCAL):
                continue
            copies[it.a1.raw] = it.a2.raw

    for dst, src in copies.items():
        if dst not in vregs or src not in vregs:
            continue
        v_dst = vregs[dst]
        v_src = vregs[src]
        if src in v_dst.interferes_with:
            continue
        src_constrained = (v_src.flags & 0x40) \
            or (v_src.allowed_mask != 0xFFFFFFFF)
        if src_constrained:
            m_src = v_src.allowed_mask
            if v_src.size != v_dst.size:
                m_src = _mask_famille(m_src)
            v_dst.allowed_mask &= m_src
            if v_src.flags & 0x40:
                v_dst.flags |= 0x40

def apply_to_allocation(vregs: dict[str, VregInfo], alloc) -> int:
    R8_TO_R16_PARENT = {
        0: "WA", 1: "WA", 2: "WA", 3: "WA",
        4: "BC", 5: "BC", 6: "BC", 7: "BC",
        8: "DE", 9: "DE", 10: "DE", 11: "DE",
        12: "HL", 13: "HL", 14: "HL", 15: "HL",
        16: "IX", 17: "IX", 18: "IX", 19: "IX",
        20: "IY", 21: "IY", 22: "IY", 23: "IY",
        24: "IZ", 25: "IZ", 26: "IZ", 27: "IZ",
    }
    R16_KEEP = {"WA", "BC", "DE", "HL", "IX", "IY", "IZ"}
    R32_KEEP = {"XWA", "XBC", "XDE", "XHL", "XIX", "XIY", "XIZ"}

    SAFE_R16 = {"WA", "BC", "DE", "HL", "IX", "IY", "IZ"}
    SAFE_R32 = {"XWA", "XBC", "XDE", "XHL", "XIX", "XIY", "XIZ"}

    def is_safe(cid: int) -> bool:
        if cid < 0:
            return False
        if cid < 0x20:
            return cid in ISEL_SAFE_R8
        if cid < 0x30:
            return cid in ISEL_SAFE_R16
        return cid in ISEL_SAFE_R32

    def name_of(cid: int) -> str:
        return (R8_TO_R16_PARENT[cid] if cid < 0x20 else phys_reg_name(cid))

    final: dict[str, int] = {raw: v.color for raw, v in vregs.items()
                             if is_safe(v.color)}
    a_recolorier = [raw for raw, v in vregs.items()
                    if raw in alloc.mapping or v.color >= 0]
    spill: set[str] = set()
    for raw in sorted(a_recolorier):
        if raw in final:
            continue
        v = vregs.get(raw)
        if v is None:
            continue
        pris = 0
        for nb in v.interferes_with:
            cid = final.get(nb, -1)
            if cid >= 0:
                pris |= phys_reg_to_mask(cid)
        pris |= v.clobber_mask
        sz = v.size_class & 3
        cands = (ISEL_SAFE_R8 if sz == 1
                 else ISEL_SAFE_R16 if sz == 2 else ISEL_SAFE_R32)
        choisi = next((c for c in cands
                       if (pris & phys_reg_to_mask(c)) == 0), None)
        if choisi is None:
            spill.add(raw)
        else:
            final[raw] = choisi

    _pris_total = 0
    for _cid in final.values():
        _pris_total |= phys_reg_to_mask(_cid)

    for raw in list(alloc.mapping):
        if raw not in final:
            if raw in getattr(alloc, 'promoted_params', {}):
                _reg = alloc.mapping[raw]
                _cid = PHYS_ID_OF.get(_reg, -1)
                if _cid >= 0 and (phys_reg_to_mask(_cid) & _pris_total) == 0:
                    continue
            alloc.mapping.pop(raw, None)
            spill.add(raw)
    for raw, cid in final.items():
        alloc.mapping[raw] = name_of(cid)
        alloc.spilled.discard(raw)
    alloc.spilled |= {r for r in spill if r not in final}
    return len(final)

def precolor_call_results(vregs: dict[str, VregInfo], fn) -> None:
    from tac_parser import Call, OperandKind
    for it in fn.body:
        if isinstance(it, Call) and it.result is not None \
                and it.result.kind == OperandKind.TEMP \
                and it.result.raw in vregs:
            v = vregs[it.result.raw]
            if v.size == 1:
                phys_id = PHYS_L
            elif v.size == 2:
                phys_id = PHYS_HL
            else:
                phys_id = PHYS_XHL
            mask = phys_reg_to_mask(phys_id)
            if v.allowed_mask == 0xFFFFFFFF and not (v.clobber_mask & mask):
                v.allowed_mask = mask

def precolor_helper_results(vregs, fn) -> None:
    from tac_parser import Quad, OperandKind
    for it in fn.body:
        if not isinstance(it, Quad) or it.op not in ("*", "/", "%"):
            continue
        if it.re is None or it.re.kind != OperandKind.TEMP:
            continue
        v = vregs.get(it.re.raw)
        if v is None or v.size != 4:
            continue
        mask = phys_reg_to_mask(PHYS_XHL)
        if v.allowed_mask == 0xFFFFFFFF and not (v.clobber_mask & mask):
            v.allowed_mask = mask

def graph_color_function(fn, fl=None, mod=None,
                         reserves=None) -> dict[str, VregInfo]:
    if fl is None:
        from liveness import compute_liveness
        fl = compute_liveness(fn)
    vregs = build_interference_graph(fn, fl, mod)
    if reserves:
        interdits = 0
        for nom in reserves:
            for alias in (nom, "X" + nom, nom.lstrip("X")):
                cid = PHYS_ID_OF.get(alias, -1)
                if cid >= 0:
                    interdits |= phys_reg_to_mask(cid)
        if interdits:
            for v in vregs.values():
                v.clobber_mask |= interdits
    precolor_abi(vregs, fn)
    precolor_returned_vregs(vregs, fn, fl)
    precolor_call_results(vregs, fn)
    precolor_helper_results(vregs, fn)
    coalesce_copy_chains(vregs, fn, fl)
    color_graph(vregs)
    return vregs

def graph_summary(vregs: dict[str, VregInfo]) -> str:
    lines = []
    for raw in sorted(vregs):
        v = vregs[raw]
        nb = ", ".join(sorted(v.interferes_with)) if v.interferes_with else "-"
        clob = f"0x{v.clobber_mask:08x}" if v.clobber_mask else "-"
        col = phys_reg_name(v.color) if v.color >= 0 else "?"
        lines.append(
            f"  {raw:5} sz={v.size}  clob={clob:10}  "
            f"deg={len(v.interferes_with)}  color={col:6}  -- {nb}"
        )
    return "\n".join(lines)

if __name__ == "__main__":
    print("=== choose_color : ordre de préférence avec mask vierge ===")
    print()
    print("R8 (size_class=1, flags=0) — ordre attendu W,A,QWA_H,QWA_L,B,C,...")
    seen: list[int] = []
    mask = 0
    for _ in range(20):
        cid = choose_color(mask, 1, 0)
        if cid < 0:
            break
        seen.append(cid)
        mask |= (1 << cid)
    print("  IDs :", [f"0x{i:02x}" for i in seen])
    print("  Noms :", [phys_reg_name(i) for i in seen])
    print()
    print("R8 avec & 0x40 (iz_first) :")
    seen = []
    mask = 0
    for _ in range(6):
        cid = choose_color(mask, 1, 0x40)
        if cid < 0:
            break
        seen.append(cid)
        mask |= (1 << cid)
    print("  IDs :", [f"0x{i:02x}" for i in seen])
    print("  Noms :", [phys_reg_name(i) for i in seen])
    print()
    print("R16 (size_class=2) :")
    seen = []
    mask = 0
    for _ in range(20):
        cid = choose_color(mask, 2, 0)
        if cid < 0:
            break
        seen.append(cid)
        mask |= phys_reg_to_mask(cid)
    print("  IDs :", [f"0x{i:02x}" for i in seen])
    print("  Noms :", [phys_reg_name(i) for i in seen])
    print()
    print("R32 (size_class=4) :")
    seen = []
    mask = 0
    for _ in range(10):
        cid = choose_color(mask, 4, 0)
        if cid < 0:
            break
        seen.append(cid)
        mask |= phys_reg_to_mask(cid)
    print("  IDs :", [f"0x{i:02x}" for i in seen])
    print("  Noms :", [phys_reg_name(i) for i in seen])

    if len(sys.argv) >= 2:
        print()
        print(f"=== build_interference_graph({sys.argv[1]}) ===")
        from tac_parser import parse_tac_file
        mod = parse_tac_file(sys.argv[1])
        want = sys.argv[2] if len(sys.argv) > 2 else None
        for f in mod.functions:
            if want is not None and f.name != want:
                continue
            vregs = build_interference_graph(f, mod=mod)
            ok = color_graph(vregs)
            status = "OK" if ok else "FAIL (spill)"
            print()
            print(f"--- {f.name} ({len(vregs)} vregs, color {status}) ---")
            print(graph_summary(vregs))
