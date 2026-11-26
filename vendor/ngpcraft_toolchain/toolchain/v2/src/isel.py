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
import re
import sys

sys.path.insert(0, os.path.dirname(__file__))

from tac_parser import (
    Function, Module, Quad, Branch, CallArg, Call, FuncEnd, InlineAsm, Operand,
    OperandKind, type_size, Label,
)
from cfg import CFG, build_cfg
from liveness import compute_liveness
from ordset import OrderedSet
from regalloc import (
    allocate, Allocation, find_scaled_addr_chains,
)

TAB = "\t"

_ALU_REG = {"+": "add", "-": "sub", "&": "and", "|": "or", "^": "xor"}
_CMP_FALSE_JUMP = {"==": "ne", "!=": "eq", "<": "uge", "<=": "ugt",
                   ">": "ule", ">=": "ult"}
_CMP_TRUE_JUMP = {"==": "eq", "!=": "ne", "<": "ult", "<=": "ule",
                  ">": "ugt", ">=": "uge"}
_CMP_FALSE_JUMP_S = {"==": "ne", "!=": "eq", "<": "ge", "<=": "gt",
                     ">": "le", ">=": "lt"}
_CMP_TRUE_JUMP_S = {"==": "eq", "!=": "ne", "<": "lt", "<=": "le",
                    ">": "gt", ">=": "ge"}
_SIGNED_TYPES = {2, 4, 6, 8}

_X_TO_LO16 = {"XWA": "WA", "XBC": "BC", "XDE": "DE", "XHL": "HL"}
_LO16_INDEX = {"XIX": "IX", "XIY": "IY", "XIZ": "IZ"}

_G_ALIAS = {}
for _i, _x in enumerate(("XWA", "XBC", "XDE", "XHL",
                         "XIX", "XIY", "XIZ", "XSP")):
    _G_ALIAS["GL%d" % _i] = _x
for _i, _x in enumerate(("WA", "BC", "DE", "HL", "IX", "IY", "IZ", "SP")):
    _G_ALIAS["GW%d" % _i] = _x
for _i, _x in enumerate(("W", "A", "B", "C", "D", "E", "H", "L")):
    _G_ALIAS["GB%d" % _i] = _x

def _largeur_reg(nom: str) -> int:
    n = str(nom)
    if n.startswith("X"):
        return 4
    for _f, _b in _BYTES_DE.items():
        if n in _b:
            return 1
    return 2

_BYTES_DE = {
    "WA": ("A", "W", "QWA_L", "QWA_H"),
    "BC": ("C", "B", "QBC_L", "QBC_H"),
    "DE": ("E", "D", "QDE_L", "QDE_H"),
    "HL": ("L", "H", "QHL_L", "QHL_H"),
    "IX": ("IXL", "IXH"), "IY": ("IYL", "IYH"), "IZ": ("IZL", "IZH"),
}

_ASM_PUBLICS_CACHE: tuple = ("", frozenset())

def _asm_publics() -> frozenset:
    global _ASM_PUBLICS_CACHE
    v = _genv("V2_ASM_PUBLICS", "")
    if v != _ASM_PUBLICS_CACHE[0]:
        _ASM_PUBLICS_CACHE = (v, frozenset(x for x in v.split(",") if x))
    return _ASM_PUBLICS_CACHE[1]

class SelectError(Exception):
    pass

if not _genv("V2_NO_ABI_IXIY_APPELANT"):
    os.environ.setdefault("V2_ABI_IXIY_APPELANT", "1")

class _Point:
    __slots__ = ("start", "end")

    def __init__(self, p):
        self.start = self.end = p

def _abi_ixiy() -> bool:
    return bool(_genv("V2_ABI_IXIY_APPELANT"))

_IXIY_A_SAUVER: dict = {}

class _LigneC(str):
    ligne_c = 0

def _debug_lignes() -> bool:
    return _genv("V2_DEBUG_LIGNES") == "1"

class InstrSelector:
    def __init__(self, fn: Function, mod: Module,
                 use_graph_coloring: bool | None = None,
                 callee_exclus: set | None = None,
                 spill_idiome: bool = True,
                 force_sauve: tuple = ()):
        self.fn = fn
        self.mod = mod
        self._force_sauve = tuple(force_sauve or ())
        self.cfg = build_cfg(fn)
        self.fl = compute_liveness(fn, self.cfg, mod)
        gc_flag = bool(use_graph_coloring) if use_graph_coloring is not None \
            else False
        self._gc_flag = gc_flag
        _reserve = set(self._idiom_reserved_regs(fn) or ())
        _reserve |= set(callee_exclus or ())
        self.alloc = allocate(fn, self.fl, mod, use_graph_coloring=gc_flag,
                              reserved=_reserve)
        self.out: list[str] = []
        self._last_was_ret = False
        self._used = self._compute_used_vregs()
        self._flags_reg: str | None = None
        self.externs: list[str] = []
        self._param_type = {i + 1: p.type_ for i, p in enumerate(fn.params)}
        self._temp_type = dict(fn.temps)
        self._local_type = {l.index: l.type_ for l in fn.locals}
        self._global_type = {g.name: g.type_ for g in mod.globals}
        if not _genv("V2_NO_TYPE_STATIQUE_LOCALE"):
            for _f in mod.functions:
                for _sc in getattr(_f, "static_consts", ()) or ():
                    self._global_type.setdefault(_sc.label, _sc.type_)
        self._def_by_temp = {
            it.re.raw: it
            for bb in self.cfg.blocks
            for it in bb.items
            if isinstance(it, Quad)
            and it.re is not None
            and it.re.kind == OperandKind.TEMP
        }
        static_labels = {sc.label for sc in fn.static_consts}
        self._static_labels = static_labels
        self._static_addr_temps: dict[str, str] = {}
        _cand: dict[str, str] = {}
        for bb in self.cfg.blocks:
            for it in bb.items:
                if isinstance(it, Quad) and it.op == "ADDR" \
                        and it.a1.kind == OperandKind.SYMBOL and it.a1.name \
                        and it.re is not None \
                        and it.re.kind == OperandKind.TEMP:
                    _cand[it.re.raw] = it.a1.name
        if _cand:
            _bad: set = set()
            for bb in self.cfg.blocks:
                for it in bb.items:
                    if isinstance(it, Quad):
                        if it.op == "ADDR" and it.re is not None \
                                and it.re.raw in _cand:
                            continue
                        for o in (it.a1, it.a2):
                            if o is None:
                                continue
                            if o.kind == OperandKind.TEMP and o.raw in _cand:
                                _bad.add(o.raw)
                            if o.kind == OperandKind.DEREF and o.base is not None \
                                    and o.base.raw in _cand:
                                _bad.add(o.base.raw)
            self._static_addr_temps = {t: n for t, n in _cand.items()
                                       if t not in _bad}
        addr_locals = {it.a1.index for bb in self.cfg.blocks for it in bb.items
                       if isinstance(it, Quad) and it.op == "ADDR"
                       and it.a1.kind == OperandKind.LOCAL}
        self._frame_off: dict[int, int] = {}
        self._frame_taille_local: dict[int, int] = {}
        fsz = 0
        for l in fn.locals:
            if l.index in addr_locals                     or (self._aggregate_size(l.type_) or 0) > 4                     or self._est_agregat(l.type_):
                self._frame_off[l.index] = fsz
                self._frame_taille_local[l.index] = self._aggregate_size(l.type_) or 2
                fsz += self._aggregate_size(l.type_) or 2
        self._frame_temp_off: dict[str, int] = {}
        self._frame_taille_temp: dict[str, int] = {}
        _addr_temps = [it.a1.raw for bb in self.cfg.blocks for it in bb.items
                       if isinstance(it, Quad) and it.op == "ADDR"
                       and it.a1.kind == OperandKind.TEMP and it.a1.raw]
        for t in _addr_temps:
            if t in self._frame_temp_off:
                continue
            _tt = self._resolve_type(self._op_type_of_raw(t))
            tsz = self._aggregate_size(_tt)
            if tsz is None or (tsz <= 4 and not self._est_agregat(_tt)):
                continue
            self._frame_temp_off[t] = fsz
            self._frame_taille_temp[t] = tsz
            fsz += tsz
        self._spill_off: dict[str, int] = {}
        _base_agregats = fsz
        _en_bas = not self._coupe("V2_NO_SPILLS_EN_BAS") and fsz > 0x60
        if _en_bas:
            fsz = 0
        slots: list[tuple[int, int, list]] = []
        _adresses_spill: list = []
        def _cle(v):
            iv = self.fl.intervals.get(v)
            return (0, iv.start, iv.end, v) if iv is not None else (1, 0, 0, v)
        _mixte = not self._coupe("V2_NO_CASES_MIXTES")
        _base_mixte = fsz + (fsz & 1)
        for v in sorted((x for x in (getattr(self.alloc, "spilled", ()) or ())),
                        key=_cle):
            if v in self.alloc.mapping:
                continue
            if v in self._frame_temp_off:
                continue
            if v[:1] == "P" and v[1:].isdigit() \
                    and not _genv("V2_NO_PARAM_SANS_SLOT"):
                continue
            if v[:1] == "I" and v[1:].isdigit() \
                    and int(v[1:]) in self._frame_off \
                    and not self._est_agregat(self._resolve_type(
                        self._op_type_of_raw(v))) \
                    and not _genv("V2_NO_SPILL_LOCAL_ADRESSE"):
                self._spill_off[v] = self._frame_off[int(v[1:])]
                _adresses_spill.append(v)
                continue
            sz = 4 if self._spill_slot_size(v) >= 4 else 2
            iv = self.fl.intervals.get(v)
            place = None
            if iv is not None and _mixte:
                o = _base_mixte
                while True:
                    gene = next((s for s in slots for w in s[2]
                                 if not (iv.start > w.end or iv.end < w.start)
                                 and o < s[0] + s[1] and s[0] < o + sz), None)
                    if gene is None:
                        break
                    o = max(o + 2, gene[0] + gene[1] + ((gene[0] + gene[1] - _base_mixte) & 1))
                place = next((s for s in slots if s[0] == o and s[1] == sz), None)
                if place is None:
                    place = (o, sz, [])
                    slots.append(place)
                    fsz = max(fsz, o + sz)
            if iv is not None and place is None and not _mixte:
                for s in slots:
                    if s[1] != sz:
                        continue
                    if all(iv.start > o.end or iv.end < o.start for o in s[2]):
                        place = s
                        break
            if place is None:
                place = (fsz, sz, [])
                slots.append(place)
                fsz += sz
            self._spill_off[v] = place[0]
            if iv is not None:
                place[2].append(iv)
        _pubs = _asm_publics()
        _besoin_rangement = bool(
            (_pubs and not _genv("V2_NO_ASM_ABI_OFFICIELLE") and any(
                isinstance(_it, Call) and getattr(_it, "callee", None) is None
                and _it.target.lstrip("@") in _pubs
                for _bb in self.cfg.blocks for _it in _bb.items))
            or (_abi_ixiy() and _IXIY_A_SAUVER.get(fn.name)))
        self._asm_save_off = None
        _v_ix = _IXIY_A_SAUVER.get(fn.name) if _abi_ixiy() else None
        _pubs_appels = bool(_pubs and not _genv("V2_NO_ASM_ABI_OFFICIELLE") and any(
            isinstance(_it, Call) and getattr(_it, "callee", None) is None
            and _it.target.lstrip("@") in _pubs
            for _bb in self.cfg.blocks for _it in _bb.items))
        self._zone_rangement = 4 if (
            isinstance(_v_ix, dict) and _v_ix and not _pubs_appels
            and all(len(f) <= 1 for f in _v_ix.values())
            and not self._coupe("V2_NO_ZONE_RANGEMENT_4")) else 8
        _zr = self._zone_rangement
        if _mixte and _besoin_rangement and not self._coupe("V2_NO_RANGEMENT_MIXTE"):
            _pts, _p = [], 0
            for _bb in self.cfg.blocks:
                for _it in _bb.items:
                    if isinstance(_it, Call):
                        _pts.append(_Point(_p))
                    _p += 1
            o = _base_mixte
            while True:
                gene = next((s_ for s_ in slots for w in s_[2] for q_ in _pts
                             if not (q_.start > w.end or q_.end < w.start)
                             and o < s_[0] + s_[1] and s_[0] < o + _zr), None)
                if gene is None:
                    break
                o = max(o + 2, gene[0] + gene[1] + ((gene[0] + gene[1] - _base_mixte) & 1))
            slots.append((o, _zr, _pts))
            self._asm_save_off = o
            fsz = max(fsz, o + _zr)
        self._cases_mixtes = (slots, _base_mixte, fsz) if _mixte else None
        if _en_bas and _besoin_rangement and self._asm_save_off is None \
                and not self._coupe("V2_NO_RANGEMENT_EN_BAS"):
            fsz += fsz & 1
            self._asm_save_off = fsz
            fsz += _zr
        if _en_bas:
            _s = fsz + (fsz & 1)
            if _s:
                for k in self._frame_off:
                    self._frame_off[k] += _s
                for k in self._frame_temp_off:
                    self._frame_temp_off[k] += _s
                for v in _adresses_spill:
                    self._spill_off[v] = self._frame_off[int(v[1:])]
            fsz = _s + _base_agregats
        if self._asm_save_off is None and _besoin_rangement:
            self._asm_save_off = fsz
            fsz += _zr
        self._frame_size = fsz
        self._objets_cadre = [(self._frame_off[k], self._frame_taille_local.get(k, 2))
                              for k in self._frame_off]             + [(self._frame_temp_off[t], self._frame_taille_temp.get(t, 2))
               for t in self._frame_temp_off]
        self._frame_addr: dict[str, int] = {}
        self._frame_pending_args = 0
        self._returned_temps = {
            it.a2.raw for bb in self.cfg.blocks for it in bb.items
            if isinstance(it, Quad) and it.op == "=" and it.re is not None
            and it.a1.kind == OperandKind.RETREG
            and it.a2.kind == OperandKind.TEMP}
        self._fusion_retour = bool(_genv("V2_NO_FUSION_RETOUR_UNIQUE")) \
            or sum(1 for bb in self.cfg.blocks for it in bb.items
                   if isinstance(it, Quad) and it.op == "="
                   and it.a1 is not None
                   and it.a1.kind == OperandKind.RETREG) <= 1
        shift = 2 * len(self.alloc.callee_saved_used)
        self.param_off: dict[int, int] = {}
        off = 4 + shift + self._frame_size
        for i, p in enumerate(fn.params):
            self.param_off[i + 1] = off
            off += self._param_slot_size(p.type_)
        self._BYTE_REG = dict(type(self)._BYTE_REG)
        self._iz_holds_byte = self._detect_iz_holds_byte()
        if self._iz_holds_byte:
            self._BYTE_REG["IZ"] = "IZL"
        self._a_param = self._detect_a_param()
        self._c_index = False
        self._c_param = self._detect_c_param()
        self._e_param = self._detect_e_param()
        if gc_flag:
            _familles = set()
            for _r in self.alloc.mapping.values():
                _n = str(_r).lstrip('X')
                for _f in ('WA', 'BC', 'DE', 'HL', 'IX', 'IY', 'IZ'):
                    if _n.startswith(_f) or _n in _BYTES_DE.get(_f, ()):
                        _familles.add(_f)
            for _attr, _fam in (('_a_param', 'WA'), ('_c_param', 'BC'),
                                ('_e_param', 'DE')):
                if getattr(self, _attr, None) is not None \
                        and _fam in _familles:
                    setattr(self, _attr, None)
                    if _attr == '_c_param':
                        self._c_index = False
        elif not _genv("V2_NO_HOIST_CONFLIT"):
            _fin, _p = {}, 0
            for _bb in self.cfg.blocks:
                for _it in _bb.items:
                    for _o in (getattr(_it, "a1", None), getattr(_it, "a2", None),
                               getattr(_it, "re", None)):
                        if _o is not None and _o.kind == OperandKind.PARAM:
                            _fin[_o.raw] = _p
                    _p += 1
            for _attr, _fam in (('_a_param', 'WA'), ('_c_param', 'BC'),
                                ('_e_param', 'DE')):
                _praw = getattr(self, _attr, None)
                if _praw is None:
                    continue
                for _v, _r in self.alloc.mapping.items():
                    _n = str(_r).lstrip('X')
                    if not (_n.startswith(_fam) or _n in _BYTES_DE.get(_fam, ())):
                        continue
                    _iv = self.fl.intervals.get(_v)
                    if _iv is not None and _iv.start <= _fin.get(_praw, -1):
                        setattr(self, _attr, None)
                        if _attr == '_c_param':
                            self._c_index = False
                        break
        self._pos_of_item: dict[int, int] = {}
        _p = 0
        for _bb in self.cfg.blocks:
            for _it in _bb.items:
                self._pos_of_item[id(_it)] = _p
                _p += 1
        self._ptr_reg: dict[str, str] = {}
        self._x_tick = 0
        self._x_ecrit: dict[str, int] = {}
        self._case_rangee: dict[int, tuple] = {}
        self._x_tenu: dict[str, tuple] = {}
        self._pos_cur = None
        self._xregs_reserves: set = set()
        self._pre_copie: set[str] = set()
        self._ptr_spill: dict[str, int] = {}
        self._ptr_offset: dict[str, int] = {}
        self._param_base_reg: dict[str, str] = {}
        self._field_base_param: dict[str, str] = {}
        self._sym_addr: dict[str, tuple[str, int]] = {}
        self._lin_block_start: dict[int, int] = {}
        _p = 0
        for _bb in self.cfg.blocks:
            self._lin_block_start[_bb.bid] = _p
            _p += len(_bb.items)
        self._cur_pos: int = 0
        self._temp_override: dict[str, str] = {}
        self._frame_fold: set = set()
        for _bb in self.cfg.blocks:
            for _it in _bb.items:
                if isinstance(_it, Quad) and _it.op == "=" \
                        and _it.a1.kind == OperandKind.DEREF \
                        and _it.a2.kind == OperandKind.DEREF \
                        and _it.a1.base is not None and _it.a2.base is not None:
                    self._frame_fold.add(_it.a1.base.raw)
                    self._frame_fold.add(_it.a2.base.raw)
        self._spill_idiome = spill_idiome
        self._spill_autorise = spill_idiome
        self._cadre_ouvert = True
        self._spills_idiome: set = set()
        self._ptr_locaux_traversants: set = set()
        self._calculer_adresses_symboliques()
        self._assign_ptr_groups()
        self._assign_addr_groups()
        self._separer_index_chaines()
        self._assign_indexed_addr_groups()
        self._assign_scaled_addr_groups()
        self._assign_const_scaled_addr_groups()
        self._assign_deref_u32_groups()
        self._ptr_regs_copie_bloc()
        self._separer_adresses_simultanees()
        self._separer_indexed_simultanes()
        self._separer_src_de_scaled_index()
        self._separer_base_deref_de_index()
        self._separer_somme_index()
        self._separer_chaines_imbriquees()
        self._resynchroniser_scaled_xreg()
        self._ptr_copy_src: dict[str, str] = {}
        for _bb in self.cfg.blocks:
            for _it in _bb.items:
                if isinstance(_it, Quad) and _it.op == "=" \
                        and _it.a1.kind == OperandKind.TEMP \
                        and _it.a2.kind == OperandKind.TEMP \
                        and self._ptr_reg.get(_it.a1.raw) is not None \
                        and self._ptr_reg.get(_it.a1.raw) \
                        == self._ptr_reg.get(_it.a2.raw):
                    self._ptr_copy_src[_it.a1.raw] = _it.a2.raw
                if isinstance(_it, Quad) and _it.op in ("+", "-") \
                        and _it.re is not None \
                        and _it.re.kind == OperandKind.TEMP \
                        and _it.a1.kind == OperandKind.TEMP \
                        and _it.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_LU,
                                            OperandKind.IMM_RAW) \
                        and _it.a2.index == 0 \
                        and self._ptr_reg.get(_it.re.raw) is not None \
                        and self._ptr_reg.get(_it.re.raw) \
                        == self._ptr_reg.get(_it.a1.raw):
                    self._ptr_copy_src[_it.re.raw] = _it.a1.raw
        self._tailcall_case = self._detect_tailcall_cases()
        self._const_addr: dict[str, int] = {}
        self._compute_const_addr()
        self._assign_byte_rmw_chains()
        self._fold_copy_into_byte_binop()
        self._mul_elargi: dict[int, tuple] = {}
        self._mul_elargi_skip: set[int] = set()
        self._replier_mul_elargi()
        self._has_switch = sum(
            1 for bb in self.cfg.blocks for it in bb.items
            if isinstance(it, Quad) and it.op in ("==", "!=")
            and it.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW)) >= 2
        if _genv("V2_SEPARER_CHAINES"):
            self._separer_chaines_chevauchees()
        self._chaine_traversante_case()
        self._finaliser_registres_sauves()
        self._spill_autorise = False
        self._cadre_ouvert = False

    def _chaine_traversante_case(self) -> None:
        if self._coupe("V2_NO_CHAINE_TRAVERSANTE_CASE") \
                or not getattr(self, "_cadre_ouvert", False):
            return
        from liveness import quad_use_def
        apres = set()
        for bb in self.cfg.blocks:
            live = set(self.fl.live_out.get(bb.bid, ()))
            for it in reversed(bb.items):
                u, d = quad_use_def(it)
                if isinstance(it, Call):
                    apres |= live - set(d)
                live = set(u) | (live - set(d))
        for raw, x in list(self._ptr_reg.items()):
            if raw[:1] != "T" or x not in ("XWA", "XBC", "XDE", "XHL") \
                    or raw in self._spill_off \
                    or self._spill_slot_size(raw) < 4 or raw not in apres:
                continue
            iv = self.fl.intervals.get(raw)
            if iv is None or not iv.crosses_call:
                continue
            self._spiller_vreg(raw)
            self.alloc.mapping[raw] = x

    def _separer_chaines_chevauchees(self) -> None:
        pr = {t: x for t, x in self._ptr_reg.items() if x}
        iv = self.fl.intervals
        if len(pr) < 2:
            return

        def fam(x):
            return self._XLOWS.get(x, x)
        parent = {t: t for t in pr}

        def rac(t):
            while parent[t] != t:
                parent[t] = parent[parent[t]]
                t = parent[t]
            return t
        for bb in self.cfg.blocks:
            for it in bb.items:
                re = getattr(it, "re", None)
                if re is None or re.raw not in pr:
                    continue
                for o in (getattr(it, "a1", None), getattr(it, "a2", None)):
                    if o is None:
                        continue
                    r = o.base.raw if (o.kind == OperandKind.DEREF
                                       and o.base is not None) else o.raw
                    if r in pr and fam(pr[r]) == fam(pr[re.raw]):
                        parent[rac(r)] = rac(re.raw)
        comps: dict = {}
        for t in pr:
            if t in iv:
                comps.setdefault(rac(t), []).append(t)
        if len(comps) < 2:
            return

        def portee(c):
            return (min(iv[t].start for t in comps[c]),
                    max(iv[t].end for t in comps[c]))
        _norm = {}

        def banc(r):
            n = _norm.get(r)
            if n is None:
                n = _norm[r] = self._XLOWS.get(
                    r, self._XLOWS.get(self._SUB_TO_X.get(r, ""), r))
            return n
        _reserves = {self._XLOWS.get(x, x) for x in (
            set(getattr(self, "_param_base_reg", {}).values())
            | set(getattr(self, "_xregs_reserves", set())))}
        ordre = sorted(comps, key=lambda c: portee(c)[0])
        for i, a in enumerate(ordre):
            for b in ordre[i + 1:]:
                if not comps[a] or not comps[b]:
                    continue
                pa, pb = portee(a), portee(b)
                if pb[0] >= pa[1]:
                    break
                fa = fam(pr[comps[a][0]])
                if fa != fam(pr[comps[b][0]]):
                    continue
                if not any(iv[t].start < pa[1] and iv[t].end > pa[0]
                           and any(iv[u].start < iv[t].end and iv[u].end > iv[t].start
                                   for u in comps[a])
                           for t in comps[b]):
                    continue
                court = b if (pb[1] - pb[0]) <= (pa[1] - pa[0]) else a
                s, e = portee(court)
                pris = set(_reserves)
                for w, rw in self.alloc.mapping.items():
                    iw = iv.get(w)
                    if iw is not None and iw.start < e and iw.end > s \
                            and w not in comps[court]:
                        pris.add(banc(rw))
                for w, rw in self._ptr_reg.items():
                    iw = iv.get(w)
                    if rw and iw is not None and iw.start < e and iw.end > s \
                            and w not in comps[court]:
                        pris.add(fam(rw))
                neuf = next((x for x in ("XIX", "XIY", "XIZ", "XDE", "XHL")
                             if fam(x) not in pris), None)
                if neuf is None:
                    if not _genv("V2_SEPARER_PAR_CASE"):
                        continue
                    long_ = a if court is b else b
                    for t in comps[long_]:
                        if t in self._spill_off \
                                and t not in getattr(self, "_frame_temp_off", {}) \
                                and iv[t].start < e and iv[t].end > s:
                            self._ptr_reg.pop(t, None)
                            pr.pop(t, None)
                            self._indexed_addr.pop(t, None)
                    comps[long_] = [t for t in comps[long_] if t in pr]
                    continue
                ancien = pr[comps[court][0]]
                for t in comps[court]:
                    self._ptr_reg[t] = neuf
                    pr[t] = neuf
                    ia = self._indexed_addr.get(t)
                    if ia is not None and ia[0] == ancien:
                        self._indexed_addr[t] = (neuf, ia[1])
        if hasattr(self, "_scaled_xreg_of"):
            self._resynchroniser_scaled_xreg()

    def _conflits_de_bancs(self) -> list:
        parent = {}

        def trouve(x):
            parent.setdefault(x, x)
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x
        _vals = (OperandKind.TEMP, OperandKind.LOCAL, OperandKind.PARAM)
        copie_de = {}
        for bb in self.cfg.blocks:
            for q in bb.items:
                if not isinstance(q, Quad) or q.op not in (
                        "+", "-", "*", "<<", "=", "ADDR"):
                    continue
                if q.op == "=":
                    if q.a1 is not None and q.a2 is not None                             and q.a1.kind == OperandKind.TEMP                             and q.a2.kind in _vals:
                        copie_de[q.a1.raw] = q.a2.raw
                    continue
                if q.op in ("+", "-") and q.re is not None                         and q.re.kind == OperandKind.TEMP and q.a1 is not None                         and q.a1.kind in _vals and q.a2 is not None                         and q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_LU,
                                          OperandKind.IMM_L, OperandKind.IMM_RAW):
                    parent[trouve(q.re.raw)] = trouve(q.a1.raw)
                    continue
                if q.re is None or q.re.raw not in self._ptr_reg:
                    continue
                for o in (q.a1, q.a2):
                    if o is not None and o.kind == OperandKind.TEMP                             and o.raw in self._ptr_reg:
                        parent[trouve(q.re.raw)] = trouve(o.raw)

        def banc(r):
            return self._XLOWS.get(self._SUB_TO_X.get(r) or r, r)
        cadre = set()
        for _l in getattr(self.fn, "locals", ()):
            if _l.index in self._frame_off:
                cadre.add(f"I{_l.index}")
        _imm = (OperandKind.IMM_U, OperandKind.IMM_LU, OperandKind.IMM_L,
                OperandKind.IMM_RAW)
        _change = True
        while _change:
            _change = False
            for bb in self.cfg.blocks:
                for q in bb.items:
                    if not isinstance(q, Quad) or q.re is None                             or q.re.kind != OperandKind.TEMP or q.re.raw in cadre:
                        continue
                    if (q.op == "ADDR" and q.a1 is not None
                            and q.a1.raw in cadre) or (
                            q.op in ("+", "-") and q.a1 is not None
                            and q.a1.raw in cadre and q.a2 is not None
                            and q.a2.kind in _imm):
                        cadre.add(q.re.raw)
                        _change = True
        eff = {}
        for v, r in self.alloc.mapping.items():
            if r and v not in self._spill_off and v not in cadre:
                eff[v] = banc(r)
        for v, r in self._ptr_reg.items():
            if r and v not in self._spill_off and v not in cadre:
                eff[v] = banc(r)
        from liveness import quad_use_def
        vus, out = set(), []
        for bb in self.cfg.blocks:
            vivants = set(self.fl.live_out.get(bb.bid, ()))
            for it in reversed(bb.items):
                u, d = quad_use_def(it)
                for x in d:
                    bx = eff.get(x)
                    if bx is None:
                        continue
                    if x.startswith("T") and x not in self._used:
                        continue
                    for v in vivants:
                        if v == x or eff.get(v) != bx:
                            continue
                        cx, cv = copie_de.get(x), copie_de.get(v)
                        if cx == v or cv == x or (cx is not None and cx == cv):
                            continue
                        if trouve(v) == trouve(x):
                            continue
                        cle = (min(v, x), max(v, x))
                        if cle not in vus:
                            vus.add(cle)
                            out.append((x, v, bx, bb.bid))
                vivants = (vivants - set(d)) | set(u)
        return out

    def _numero_appel(self) -> int:
        self._n_appel = getattr(self, "_n_appel", 0) + 1
        return self._n_appel

    def _ixiy_familles(self, k: int, target: str) -> tuple:
        if not _abi_ixiy() or target.startswith("C9H_"):
            return ()
        v = _IXIY_A_SAUVER.get(self.fn.name)
        if v == "TOUS":
            return ("XIX", "XIY")
        if not v or k not in v:
            return ()
        return tuple("X" + f for f in ("IX", "IY") if f in v[k])

    def _ixiy_a_sauver(self, k: int, target: str) -> bool:
        if not _abi_ixiy() or target.startswith("C9H_"):
            return False
        v = _IXIY_A_SAUVER.get(self.fn.name)
        return v == "TOUS" or (v is not None and k in v)

    def _finaliser_registres_sauves(self) -> None:
        besoins: dict[str, int] = {}

        def note(r: str, w: int) -> None:
            if r in ("IX", "IY", "IZ"):
                besoins[r] = max(besoins.get(r, 0), w)

        for r in self.alloc.mapping.values():
            if not r:
                continue
            if r.startswith("X") and r[1:] in ("IX", "IY", "IZ"):
                note(r[1:], 4)
            else:
                note(self._XLOWS.get(self._SUB_TO_X.get(r, ""), r), 2)
        for bb in self.cfg.blocks:
            for it in bb.items:
                for op in (getattr(it, "a1", None), getattr(it, "a2", None),
                           getattr(it, "re", None)):
                    if op is None or op.kind not in (
                            OperandKind.TEMP, OperandKind.LOCAL,
                            OperandKind.PARAM):
                        continue
                    r = self.alloc.mapping.get(op.raw)
                    if r in ("IX", "IY", "IZ") \
                            and (self._type_size(self._op_type(op)) or 2) >= 4:
                        note(r, 4)
        for _bb in self.cfg.blocks:
            for _it in _bb.items:
                for _op in (getattr(_it, "a1", None), getattr(_it, "a2", None),
                            getattr(_it, "re", None)):
                    if _op is None or _op.kind != OperandKind.SYMBOL \
                            or not _op.name:
                        continue
                    _al = _G_ALIAS.get(_op.name)
                    if _al is None:
                        continue
                    _base = _al[1:] if _al.startswith("X") else _al
                    if _base == "IZ":
                        note(_base, 4 if _al.startswith("X") else 2)

        _exclus = getattr(self, "_copie_bloc_bases", set())
        sources = [_x for _t, _x in self._ptr_reg.items()
                   if _t not in _exclus] \
            + list(self._param_base_reg.values()) \
            + list(getattr(self, "_scaled_xreg_of", {}).values())
        x = getattr(self, "_scaled_xreg", None)
        if x:
            sources.append(x)
        for r in sources:
            if r and r.startswith("X") and r[1:] in ("IX", "IY", "IZ"):
                note(r[1:], 4)
        for r in self._force_sauve:
            note(r, 4)
        _abi = _genv("V2_ABI_IXIY_APPELANT", "")
        if _abi and (_abi == "1" or self.fn.name in _abi.split(",")) \
                and not self.fn.is_interrupt \
                and not self.fn.name.startswith("C9H_"):
            besoins.pop("IX", None)
            besoins.pop("IY", None)
        if not besoins:
            if not _genv("V2_NO_PARAM_OFF_RECALCULE"):
                _w = getattr(self, "_save_width", {}) or {}
                shift = sum(_w.get(r, 2) for r in self.alloc.callee_saved_used)
                self.param_off = {}
                off = 4 + shift + self._frame_size
                for i, p in enumerate(self.fn.params):
                    self.param_off[i + 1] = off
                    off += self._param_slot_size(p.type_)
            return
        anciens = list(self.alloc.callee_saved_used)
        ordre = [r for r in ("IZ", "IY", "IX") if r in besoins]
        self._save_width = {r: besoins[r] for r in ordre}
        for r in anciens:
            if r not in ordre and r.rstrip("XQ") not in ordre:
                ordre.append(r)
                self._save_width[r] = 2
        self.alloc.callee_saved_used = ordre
        shift = sum(self._save_width.get(r, 2) for r in ordre)
        self.param_off = {}
        off = 4 + shift + self._frame_size
        for i, p in enumerate(self.fn.params):
            self.param_off[i + 1] = off
            off += self._param_slot_size(p.type_)

    def _detect_iz_holds_byte(self) -> bool:
        for v, r in self.alloc.mapping.items():
            if r != "IZ":
                continue
            if v.startswith("T"):
                t = self._temp_type.get(int(v[1:]))
            elif v.startswith("I"):
                t = self._local_type.get(int(v[1:]))
            elif v.startswith("P"):
                t = self._param_type.get(int(v[1:]))
            else:
                continue
            t = self._resolve_type(t)
            if self._type_size(t) == 1:
                return True
        return False

    def _detect_tailcall_cases(self) -> dict[int, str]:
        if self._frame_size or self.alloc.callee_saved_used:
            return {}
        out: dict[int, str] = {}
        for bb in self.cfg.blocks:
            if bb.label is None:
                continue
            content = [it for it in bb.items if not isinstance(it, FuncEnd)]
            if len(content) == 2 and isinstance(content[0], Call) \
                    and content[0].arg_bytes == 0 \
                    and content[0].result is not None \
                    and content[0].result.raw not in self._used \
                    and isinstance(content[1], Branch) \
                    and content[1].kind == "jmp" \
                    and self._target_is_void_return(content[1].target):
                tgt = content[0].target.lstrip("@")
                out[bb.label] = tgt if tgt.startswith("_") else f"_{tgt}"
        return out

    def _detect_a_param(self) -> str | None:
        items = [it for bb in self.cfg.blocks for it in bb.items]
        if any(isinstance(it, (Call, CallArg)) for it in items):
            return None
        for i, p in enumerate(self.fn.params):
            praw = f"P{i + 1}"
            if self._resolve_type(p.type_) not in (2, 3):
                continue
            uses, has_cmp, ok = 0, False, True
            for it in items:
                if not isinstance(it, Quad):
                    continue
                refs = [o for o in (it.a1, it.a2)
                        if o.kind == OperandKind.PARAM and o.raw == praw]
                if not refs:
                    continue
                store_val = (it.op == "=" and it.a1.kind == OperandKind.DEREF
                             and it.a2.kind == OperandKind.PARAM
                             and it.a2.raw == praw)
                cmp_scrut = (it.op in _CMP_TRUE_JUMP
                             and it.a1.kind == OperandKind.PARAM
                             and it.a1.raw == praw
                             and it.a2.kind in (OperandKind.IMM_U,
                                                OperandKind.IMM_RAW))
                if store_val or cmp_scrut:
                    uses += 1
                    has_cmp = has_cmp or cmp_scrut
                else:
                    ok = False
                    break
            has_store = False
            for it in items:
                if isinstance(it, Quad) and it.op == "=" \
                        and it.a1.kind == OperandKind.DEREF \
                        and it.a2.kind == OperandKind.PARAM \
                        and it.a2.raw == praw:
                    has_store = True; break
            if ok and uses >= 2 and has_cmp and has_store:
                return praw
        return None

    def _detect_c_param(self) -> str | None:
        items = [it for bb in self.cfg.blocks for it in bb.items]
        if any(isinstance(it, (Call, CallArg)) for it in items):
            return None
        if self._a_param is not None:
            return None
        imm = (OperandKind.IMM_U, OperandKind.IMM_RAW)

        def param_in(it, praw):
            return any(o.kind == OperandKind.PARAM and o.raw == praw
                       for o in (it.a1, it.a2))

        ncmp = sum(1 for it in items if isinstance(it, Quad)
                   and it.op in ("==", "!=") and it.a2.kind in imm)
        if ncmp >= 2:
            for i, p in enumerate(self.fn.params):
                praw = f"P{i + 1}"
                if self._resolve_type(p.type_) not in (2, 3):
                    continue
                uses, ok = 0, True
                for it in items:
                    if not isinstance(it, Quad) or not param_in(it, praw):
                        continue
                    if (it.op == "=" and it.a1.kind == OperandKind.DEREF
                            and it.a2.kind == OperandKind.PARAM
                            and it.a2.raw == praw):
                        uses += 1
                    else:
                        ok = False
                        break
                if ok and uses >= 2:
                    return praw

        for i, p in enumerate(self.fn.params):
            praw = f"P{i + 1}"
            if self._resolve_type(p.type_) not in (2, 3):
                continue
            idx_uses, guard, ok = 0, False, True
            for it in items:
                if not isinstance(it, Quad) or not param_in(it, praw):
                    continue
                if (it.op == "=" and it.a1.kind == OperandKind.TEMP
                        and it.a2.kind == OperandKind.PARAM
                        and it.a2.raw == praw):
                    idx_uses += 1
                elif (it.op in _CMP_TRUE_JUMP and it.a1.kind == OperandKind.PARAM
                        and it.a1.raw == praw and it.a2.kind in imm):
                    guard = True
                else:
                    ok = False
                    break
            if ok and guard and idx_uses >= 3:
                self._c_index = True
                return praw
        return None

    def _detect_e_param(self) -> str | None:
        items = [it for bb in self.cfg.blocks for it in bb.items]
        if any(isinstance(it, (Call, CallArg)) for it in items):
            return None
        if self._a_param is not None or self._c_param is not None:
            return None
        if not any(isinstance(it, Quad) and it.op in ("<<", ">>")
                   and it.a2.kind == OperandKind.PARAM for it in items):
            return None
        imm = (OperandKind.IMM_U, OperandKind.IMM_RAW)
        for i, p in enumerate(self.fn.params):
            praw = f"P{i + 1}"
            if self._resolve_type(p.type_) not in (2, 3):
                continue
            uses, ok = 0, True
            for it in items:
                if not isinstance(it, Quad):
                    continue
                if not any(o.kind == OperandKind.PARAM and o.raw == praw
                           for o in (it.a1, it.a2)):
                    continue
                shift_count = (it.op in ("<<", ">>")
                               and it.a2.kind == OperandKind.PARAM
                               and it.a2.raw == praw)
                cmp_scrut = (it.op in _CMP_TRUE_JUMP
                             and it.a1.kind == OperandKind.PARAM
                             and it.a1.raw == praw)
                if shift_count or cmp_scrut:
                    uses += 1
                else:
                    ok = False
                    break
            if ok and uses >= 2:
                return praw
        return None

    def _compute_const_addr(self) -> None:
        imm = (OperandKind.IMM_U, OperandKind.IMM_LU, OperandKind.IMM_RAW)
        deref_bases: set[str] = set()
        const_assign: dict[str, int] = {}
        for bb in self.cfg.blocks:
            for it in bb.items:
                if not isinstance(it, Quad):
                    continue
                if it.op == "=" and it.a1.kind == OperandKind.TEMP \
                        and it.a2.kind in imm:
                    const_assign[it.a1.raw] = it.a2.index
                for o in (it.a1, it.a2):
                    if o.kind == OperandKind.DEREF and o.base is not None \
                            and o.base.kind == OperandKind.TEMP:
                        deref_bases.add(o.base.raw)
        for t, v in const_assign.items():
            if t in deref_bases:
                self._const_addr[t] = v
                self._ptr_reg.pop(t, None)
        self._arg_depth = 0
        self._cargs_ouverts = 0
        self._pending_arg_cleanup = 0
        self._sortie_pile = {}
        self._defer_call_cleanup = False
        self._tail_call = self._find_tail_call()
        self._used_labels: set[int] = set()
        self._cur_next_bid: int | None = None
        self._cur_invert_to: int | None = None
        self._cur_guard_ret: str | None = None
        self._hl_holds: str | None = None
        self._compute_layout()

    def _compute_layout(self) -> None:
        from collections import deque
        blocks = self.cfg.blocks
        by_bid = {b.bid: b for b in blocks}
        idx_of = {b.bid: i for i, b in enumerate(blocks)}
        lbl2bid = {b.label: b.bid for b in blocks if b.label is not None}

        def last_branch(bb):
            for it in reversed(bb.items):
                if isinstance(it, FuncEnd):
                    continue
                return it if isinstance(it, Branch) else None
            return None

        def is_jmp_only(bb):
            content = [it for it in bb.items if not isinstance(it, FuncEnd)]
            return (len(content) == 1 and isinstance(content[0], Branch)
                    and content[0].kind == "jmp")

        def is_void_return(bb):
            if not bb.items and not _genv("V2_NO_RETOUR_VIDE_VACANT"):
                return False
            return all(isinstance(it, FuncEnd) for it in bb.items)

        def is_value_return_in_l(bb):
            content = [it for it in bb.items
                       if not isinstance(it, FuncEnd)]
            if len(content) != 1:
                return False
            q = content[0]
            if not isinstance(q, Quad) or q.op != "=" \
                    or q.a1.kind != OperandKind.RETREG:
                return False
            if q.a2.kind not in (OperandKind.TEMP, OperandKind.LOCAL,
                                 OperandKind.PARAM):
                return False
            r = self.reg(q.a2)
            return r in ("HL", "L")

        def exit_owned_by_guard(fb_bid, cur_bid):
            for pbid in by_bid[fb_bid].pred:
                if pbid == cur_bid:
                    continue
                pbb = by_bid[pbid]
                plb = last_branch(pbb)
                if plb is not None and plb.kind == "jmp" \
                        and lbl2bid.get(plb.target) == fb_bid:
                    continue
                if pbb.label in self._tailcall_case:
                    continue
                return False
            return True

        def fallthrough_bid(bb):
            if not bb.falls_through:
                return None
            i = idx_of[bb.bid]
            return blocks[i + 1].bid if i + 1 < len(blocks) else None

        def ft_pred_pending(target_bid, cur_bid):
            i = idx_of.get(target_bid, 0)
            if i == 0:
                return False
            prev = blocks[i - 1]
            return (prev.falls_through and prev.bid not in done
                    and prev.bid != cur_bid)

        order: list[int] = []
        done: set[int] = set()
        self._inverted: dict[int, int] = {}
        self._guard_ret: dict[int, str] = {}
        self._guard_ret_taken: set[int] = set()
        self._dead_guard: dict[int, int] = {}
        self._absorbed: set[int] = set()
        no_epi_layout = (not self.alloc.callee_saved_used
                         and not self.fn.is_interrupt and not self._frame_size)

        def leads_to_void_return(start_lbl):
            seen: set[int] = set()
            b = lbl2bid.get(start_lbl)
            while b is not None and b not in seen:
                seen.add(b)
                bb = by_bid[b]
                if is_void_return(bb):
                    return True
                if is_jmp_only(bb):
                    b = lbl2bid.get(last_branch(bb).target)
                else:
                    return False
            return False

        def has_back_edge(start_bid):
            start_idx = idx_of.get(start_bid)
            if start_idx is None:
                return False
            seen: set[int] = set()
            stack = [start_bid]
            while stack:
                b = stack.pop()
                if b in seen:
                    continue
                seen.add(b)
                bb = by_bid.get(b)
                if bb is None:
                    continue
                for it in bb.items:
                    if isinstance(it, Branch):
                        t = lbl2bid.get(it.target)
                        if t is not None:
                            ti = idx_of.get(t)
                            if ti is not None and ti <= start_idx:
                                return True
                            stack.append(t)
                if bb.falls_through:
                    i_pos = idx_of.get(b)
                    if i_pos is not None and i_pos + 1 < len(blocks):
                        nb = blocks[i_pos + 1].bid
                        stack.append(nb)
            return False
        work = [blocks[0].bid] if blocks else []
        while work:
            work = [b for b in work if b not in done]
            if not work:
                break
            bid = min(work, key=lambda b: idx_of.get(b, 0))
            work.remove(bid)
            while bid is not None and bid not in done:
                bb = by_bid[bid]
                done.add(bid)
                order.append(bid)
                lb = last_branch(bb)
                if lb is not None and lb.kind == "jmp":
                    nxt = lbl2bid.get(lb.target)
                    if nxt is not None and ft_pred_pending(nxt, bid):
                        work.append(nxt)
                        nxt = None
                    elif nxt is not None and nxt in work:
                        nxt = None
                elif lb is not None and lb.kind in ("true", "false"):
                    taken = lbl2bid.get(lb.target)
                    fb = fallthrough_bid(bb)
                    if fb is not None and fb in by_bid and taken is not None \
                            and taken in by_bid \
                            and is_void_return(by_bid[fb]) \
                            and is_void_return(by_bid[taken]) \
                            and len(by_bid[fb].pred) == 1:
                        self._dead_guard[bid] = lb.target
                        self._absorbed.add(fb)
                        nxt = taken
                    elif (no_epi_layout and taken is not None
                          and taken in by_bid
                          and not is_void_return(by_bid[taken])
                          and leads_to_void_return(lb.target)
                          and fb is not None and fb in by_bid
                          and fb not in done and not is_void_return(by_bid[fb])
                          and has_back_edge(fb)):
                        self._guard_ret_taken.add(bid)
                        self._used_labels.add(lb.target)
                        nxt = fb
                    elif fb is not None and fb in by_bid \
                            and is_jmp_only(by_bid[fb]) \
                            and taken is not None and taken not in done:
                        jt_lbl = last_branch(by_bid[fb]).target
                        self._inverted[bid] = jt_lbl
                        self._absorbed.add(fb)
                        jt = lbl2bid.get(jt_lbl)
                        if jt is not None:
                            work.append(jt)
                        nxt = taken
                    elif fb is not None and fb in by_bid \
                            and taken is not None and taken not in done \
                            and by_bid[fb].label is not None \
                            and len(by_bid[fb].pred) >= 2 \
                            and by_bid[fb].items \
                            and isinstance(by_bid[fb].items[-1], FuncEnd) \
                            and not is_void_return(by_bid[fb]) \
                            and len(bb.items) >= 2 \
                            and isinstance(bb.items[0], Quad) \
                            and bb.items[0].op == "==" \
                            and bb.items[0].a2.kind in (OperandKind.IMM_U,
                                                        OperandKind.IMM_RAW):
                        jt_lbl = by_bid[fb].label
                        self._inverted[bid] = jt_lbl
                        work.append(fb)
                        nxt = taken
                    elif fb is not None and fb in by_bid \
                            and is_value_return_in_l(by_bid[fb]) \
                            and taken is not None and taken not in done \
                            and len(by_bid[fb].pred) == 1:
                        self._guard_ret[bid] = lb.kind
                        self._absorbed.add(fb)
                        nxt = taken
                    elif fb is not None and fb in by_bid \
                            and is_void_return(by_bid[fb]) \
                            and taken is not None and taken not in done \
                            and (len(by_bid[fb].pred) == 1
                                 or by_bid[taken].label in self._tailcall_case
                                 or exit_owned_by_guard(fb, bid)):
                        self._guard_ret[bid] = lb.kind
                        self._absorbed.add(fb)
                        nxt = taken
                    else:
                        if taken is not None:
                            if by_bid[taken].label in self._tailcall_case:
                                self._absorbed.add(taken)
                            else:
                                work.append(taken)
                        nxt = fb
                else:
                    nxt = fallthrough_bid(bb)
                bid = nxt
        self._layout = [by_bid[b] for b in order if b not in self._absorbed]
        self._exit_label: int | None = None
        self._exit_bid: int | None = None
        self._exit_redirect: dict[int, int] = {}
        _alias_libre = bool(_genv("V2_NO_ALIAS_CHUTE_VRAIE"))
        for i in range(len(self._layout) - 1):
            cur = self._layout[i]
            nxt = self._layout[i + 1]
            if cur.label is not None and not cur.items \
                    and cur.falls_through and nxt.label is not None \
                    and (_alias_libre or nxt.bid == fallthrough_bid(cur)):
                self._exit_redirect[cur.label] = nxt.label
        self._layout = [b for b in self._layout
                        if not (b.label is not None and b.label in self._exit_redirect
                                and not b.items and b.falls_through)]
        _emitted = {b.label for b in self._layout if b.label is not None}
        _blocks = self.cfg.blocks
        for _bi, _blk in enumerate(_blocks):
            if (_blk.label is None or _blk.items or _blk.label in _emitted
                    or _blk.label in self._exit_redirect or not _blk.falls_through):
                continue
            for _nb in _blocks[_bi + 1:]:
                if _nb.label is not None:
                    self._exit_redirect[_blk.label] = _nb.label
                    break
        if self.alloc.callee_saved_used and not self.fn.is_interrupt:
            ret_blocks = [b for b in self._layout
                          if b.items and isinstance(b.items[-1], FuncEnd)]
            if len(ret_blocks) >= 2:
                _last = self._layout[-1]
                if not (_last.items and isinstance(_last.items[-1], FuncEnd)):
                    _last = ret_blocks[-1]
                self._exit_bid = _last.bid
                self._exit_label = self._next_synth_label()
                layout_bids = {b.bid for b in self._layout}
                for b in self._layout:
                    if b.bid == self._exit_bid:
                        continue
                    if b.label is None:
                        continue
                    if not all(isinstance(it, FuncEnd) for it in b.items):
                        continue
                    has_ft_pred = False
                    for p_bid in b.pred:
                        if p_bid not in layout_bids:
                            continue
                        pbb = by_bid.get(p_bid)
                        if pbb is None or not pbb.falls_through:
                            continue
                        try:
                            p_idx = next(i for i, lb in enumerate(self._layout)
                                         if lb.bid == p_bid)
                            b_idx = next(i for i, lb in enumerate(self._layout)
                                         if lb.bid == b.bid)
                            if p_idx + 1 == b_idx:
                                has_ft_pred = True
                                break
                        except StopIteration:
                            pass
                    if has_ft_pred:
                        continue
                    self._exit_redirect[b.label] = self._exit_label
                self._layout = [b for b in self._layout
                                if b.label not in self._exit_redirect]
        _absorbed_lab = [b for b in self.cfg.blocks
                         if b.bid in self._absorbed and b.label is not None
                         and b.label not in self._exit_redirect and b.items]
        _absorbed_ends = [b for b in _absorbed_lab
                          if all(isinstance(it, FuncEnd) for it in b.items)]
        for b in _absorbed_lab:
            _c = [x for x in b.items if not isinstance(x, FuncEnd)]
            if len(_c) == 1 and isinstance(_c[0], Branch) \
                    and _c[0].kind == "jmp" and _c[0].target != b.label:
                self._exit_redirect[b.label] = _c[0].target
        if _absorbed_ends:
            if self._exit_label is None:
                _rets = [b for b in self._layout
                         if b.items and isinstance(b.items[-1], FuncEnd)]
                if _rets:
                    self._exit_bid = _rets[-1].bid
                    self._exit_label = self._next_synth_label()
            if self._exit_label is not None:
                for b in _absorbed_ends:
                    self._exit_redirect[b.label] = self._exit_label
        for _k in list(self._exit_redirect):
            _seen = {_k}
            _v = self._exit_redirect[_k]
            while _v in self._exit_redirect and _v not in _seen:
                _seen.add(_v)
                _v = self._exit_redirect[_v]
            self._exit_redirect[_k] = _v

    def _find_tail_call(self) -> Call | None:
        if self.alloc.callee_saved_used or self.fn.is_interrupt \
                or self._frame_size:
            return None
        last = None
        for bb in self.cfg.blocks:
            for it in bb.items:
                if isinstance(it, FuncEnd):
                    continue
                if isinstance(it, Branch):
                    return None
                last = it
        if isinstance(last, Call) and last.arg_bytes == 0 \
                and last.result is not None \
                and self._op_type(last.result) == 1:
            return last
        return None

    def _compute_used_vregs(self) -> set[str]:
        from liveness import quad_use_def
        used: set[str] = set()
        for bb in self.cfg.blocks:
            for it in bb.items:
                u, _ = quad_use_def(it)
                used |= u
        return used

    def _compute_use_counts(self) -> dict[str, int]:
        from liveness import quad_use_def
        counts: dict[str, int] = {}
        for bb in self.cfg.blocks:
            for it in bb.items:
                u, _ = quad_use_def(it)
                for raw in u:
                    counts[raw] = counts.get(raw, 0) + 1
        return counts

    def _resolve_simple_source(self, op: Operand) -> Operand:
        seen: set[str] = set()
        cur = op
        while cur.kind == OperandKind.TEMP and cur.raw not in seen:
            seen.add(cur.raw)
            q = self._def_by_temp.get(cur.raw)
            if q is None or q.op != "=" or q.a1.kind != OperandKind.TEMP:
                break
            if q.a2.kind == OperandKind.DEREF:
                break
            cur = q.a2
        return cur

    _WA_FAMILY = ("WA", "A", "W", "XWA", "QWA")

    def _fold_copy_into_byte_binop(self) -> None:
        self._copy_fold_skip: set[int] = getattr(self, "_copy_fold_skip", set())
        use_count = self._compute_use_counts()
        _STABLE = (OperandKind.PARAM, OperandKind.LOCAL, OperandKind.SYMBOL,
                   OperandKind.IMM_U, OperandKind.IMM_RAW, OperandKind.IMM_LU)
        for bb in self.cfg.blocks:
            items = bb.items
            for i in range(len(items) - 1):
                cp = items[i]
                nx = items[i + 1]
                if not (isinstance(cp, Quad) and cp.op == "="
                        and cp.a1.kind == OperandKind.TEMP):
                    continue
                tc = cp.a1
                src = cp.a2
                if src.kind not in _STABLE:
                    continue
                if src.kind == OperandKind.SYMBOL and self._src_volatile_sym(src):
                    continue
                if use_count.get(tc.raw, 0) != 1:
                    continue
                if not (isinstance(nx, Quad) and nx.op in ("+", "&", "|", "^")
                        and nx.re is not None and self._is_byte(nx.re)):
                    continue
                if nx.a1.kind == OperandKind.TEMP and nx.a1.raw == tc.raw:
                    other = nx.a2
                elif nx.a2.kind == OperandKind.TEMP and nx.a2.raw == tc.raw:
                    other = nx.a1
                else:
                    continue
                if self.reg(tc) is not None:
                    continue
                if self.reg(other) not in self._WA_FAMILY:
                    continue
                nx.a1 = other
                nx.a2 = src
                self._copy_fold_skip.add(id(cp))

    def _src_volatile_sym(self, s: Operand) -> bool:
        if s.kind != OperandKind.SYMBOL or not s.name or self.mod is None:
            return False
        for g in self.mod.globals:
            gname = g.name if g.name.startswith("_") else f"_{g.name}"
            sname = s.name if s.name.startswith("_") else f"_{s.name}"
            if gname == sname:
                return g.type_ in getattr(self.mod, "qualified_types", {})
        return False

    def _masked_compare_chain(self, op: Operand) -> dict | None:
        if op.kind != OperandKind.TEMP:
            return None
        q = self._def_by_temp.get(op.raw)
        if q is None or q.op != "&" or q.re is None:
            return None
        if q.a2.kind not in (OperandKind.IMM_U, OperandKind.IMM_RAW):
            return None
        if self._is_byte(q.re) or self._is_u32(q.re):
            return None
        src = self._resolve_simple_source(q.a1)
        if src.kind == OperandKind.DEREF:
            return None
        return {"src": src, "mask": q.a2.index & 0xFFFF}

    def _assign_byte_rmw_chains(self) -> None:
        self._byte_rmw_emit: dict[int, dict] = {}
        self._byte_rmw_skip: set[int] = set()
        use_count = self._compute_use_counts()
        imm_kinds = (OperandKind.IMM_U, OperandKind.IMM_RAW)

        def is_byte_binop(q: object) -> bool:
            return isinstance(q, Quad) and q.op in _ALU_REG \
                and q.re is not None and self._is_byte(q.re)

        def same_addr(q_mem: Quad, q_store: Quad) -> bool:
            if q_mem.a1.kind != OperandKind.DEREF or q_mem.a1.base is None:
                return False
            if q_store.a1.kind != OperandKind.DEREF or q_store.a1.base is None:
                return False
            return self._deref_addr(q_mem.a1.base) == self._deref_addr(q_store.a1.base)

        quads = [it for bb in self.cfg.blocks for it in bb.items if isinstance(it, Quad)]
        by_temp = {
            it.re.raw: it for it in quads
            if it.re is not None and it.re.kind == OperandKind.TEMP
        }

        for bb in self.cfg.blocks:
            items = bb.items
            pos = {id(it): idx for idx, it in enumerate(items)}
            block_quads = [it for it in items if isinstance(it, Quad)]
            for q_store in block_quads:
                if not (q_store.op == "=" and q_store.a1.kind == OperandKind.DEREF
                        and q_store.a1.base is not None
                        and q_store.a2.kind == OperandKind.TEMP):
                    continue
                q_merge = by_temp.get(q_store.a2.raw)
                if q_merge is None or not is_byte_binop(q_merge) or id(q_merge) not in pos:
                    continue
                if pos[id(q_merge)] >= pos[id(q_store)]:
                    continue
                if use_count.get(q_merge.re.raw, 0) != 1:
                    continue

                q_mem = None
                other = None
                for mine, oth in ((q_merge.a1, q_merge.a2), (q_merge.a2, q_merge.a1)):
                    if mine.kind != OperandKind.TEMP:
                        continue
                    cand = by_temp.get(mine.raw)
                    if cand is None or not is_byte_binop(cand) or id(cand) not in pos:
                        continue
                    if pos[id(cand)] >= pos[id(q_merge)]:
                        continue
                    if cand.a1.kind != OperandKind.DEREF or cand.a1.base is None:
                        continue
                    if cand.a2.kind not in imm_kinds:
                        continue
                    if not same_addr(cand, q_store):
                        continue
                    if use_count.get(cand.re.raw, 0) != 1:
                        continue
                    q_mem = cand
                    other = oth
                    break
                if q_mem is None or other is None or other.kind == OperandKind.DEREF:
                    continue

                aux = None
                emit_q = q_mem
                if other.kind == OperandKind.TEMP:
                    q_aux = by_temp.get(other.raw)
                    if q_aux is None or not is_byte_binop(q_aux) or id(q_aux) not in pos:
                        continue
                    if pos[id(q_aux)] >= pos[id(q_merge)]:
                        continue
                    if q_aux.a1.kind == OperandKind.DEREF or q_aux.a2.kind == OperandKind.DEREF:
                        continue
                    if q_aux.a2.kind not in imm_kinds:
                        continue
                    if use_count.get(q_aux.re.raw, 0) != 1:
                        continue
                    aux = q_aux
                    if pos[id(q_aux)] < pos[id(emit_q)]:
                        emit_q = q_aux

                chain_quads = [q_mem, q_merge, q_store]
                if aux is not None:
                    chain_quads.append(aux)
                if any(id(q) in self._byte_rmw_skip or id(q) in self._byte_rmw_emit
                       for q in chain_quads):
                    continue

                chain = {
                    "aux": aux,
                    "mem": q_mem,
                    "merge": q_merge,
                    "store": q_store,
                    "other": other,
                }
                self._byte_rmw_emit[id(emit_q)] = chain
                for q in chain_quads:
                    if q is not emit_q:
                        self._byte_rmw_skip.add(id(q))

    def _emit_simple_byte_binop_into(self, dst: str, q: Quad) -> None:
        if q.a1.kind == OperandKind.PARAM:
            off = self.param_off.get(q.a1.index, 4) + self._arg_depth
            self._emit(f"ld{TAB}{dst},(XSP+0x{off:x})")
        elif q.a1.kind == OperandKind.SYMBOL and q.a1.name:
            self._emit(f"ld{TAB}{dst},({q.a1.name})")
        else:
            self._emit(f"ld{TAB}{dst},{self._byte_operand(q.a1)}")
        self._emit(f"{_ALU_REG[q.op]}{TAB}{dst},{self._byte_operand(q.a2)}")

    def _emit_byte_rmw_chain(self, ch: dict) -> None:
        aux = ch["aux"]
        q_mem: Quad = ch["mem"]
        q_merge: Quad = ch["merge"]
        q_store: Quad = ch["store"]
        other: Operand = ch["other"]
        addr = self._deref_addr(q_store.a1.base)

        rhs = None
        if aux is not None:
            self._emit_simple_byte_binop_into("A", aux)
            self._emit(f"ld{TAB}C,A")
            rhs = "C"
        elif other.kind == OperandKind.PARAM:
            off = self.param_off.get(other.index, 4) + self._arg_depth
            rhs = f"(XSP+0x{off:x})"
        else:
            rhs = self._byte_operand(other)

        self._emit(f"ld{TAB}A,{self._deref_addr(q_mem.a1.base)}")
        self._emit(f"{_ALU_REG[q_mem.op]}{TAB}A,{self._byte_operand(q_mem.a2)}")
        self._emit(f"{_ALU_REG[q_merge.op]}{TAB}A,{rhs}")
        self._emit(f"ld{TAB}{addr},A")
        self._flags_reg = None

    def _detect_memx_byte_loop(self) -> str | None:
        body = [it for it in self.fn.body if not isinstance(it, FuncEnd)]
        if len(body) not in (13, 15):
            return None
        if not (isinstance(body[0], Quad) and body[0].op == "="
                and body[0].a1.kind == OperandKind.TEMP
                and body[0].a2.kind == OperandKind.PARAM
                and body[0].a2.index == 3):
            return None
        if not (isinstance(body[1], Quad) and body[1].op == "-="
                and body[1].a1.kind == OperandKind.PARAM
                and body[1].a1.index == 3
                and body[1].a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW)
                and (body[1].a2.index & 0xFFFF) == 1):
            return None
        if not (isinstance(body[2], Quad) and body[2].op == "!="
                and body[2].a1.kind == OperandKind.TEMP
                and body[2].a1.raw == body[0].a1.raw
                and body[2].a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW)
                and (body[2].a2.index & 0xFFFF) == 0):
            return None
        if not (isinstance(body[3], Branch) and body[3].kind == "false"
                and isinstance(body[4], Label)):
            return None
        loop_label = body[4].target
        exit_label = body[3].target

        tail = body[-5:]
        if not (isinstance(tail[0], Quad) and tail[0].op == "="
                and tail[0].a1.kind == OperandKind.TEMP
                and tail[0].a2.kind == OperandKind.PARAM
                and tail[0].a2.index == 3):
            return None
        if not (isinstance(tail[1], Quad) and tail[1].op == "-="
                and tail[1].a1.kind == OperandKind.PARAM
                and tail[1].a1.index == 3
                and tail[1].a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW)
                and (tail[1].a2.index & 0xFFFF) == 1):
            return None
        if not (isinstance(tail[2], Quad) and tail[2].op == "=="
                and tail[2].a1.kind == OperandKind.TEMP
                and tail[2].a1.raw == tail[0].a1.raw
                and tail[2].a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW)
                and (tail[2].a2.index & 0xFFFF) == 0):
            return None
        if not (isinstance(tail[3], Branch) and tail[3].kind == "false"
                and tail[3].target == loop_label):
            return None
        if not (isinstance(tail[4], Label) and tail[4].target == exit_label):
            return None

        mid = body[5:-5]
        if len(mid) == 3:
            if not (isinstance(mid[0], Quad) and mid[0].op == "="
                    and mid[0].a1.kind == OperandKind.TEMP
                    and mid[0].a2.kind == OperandKind.PARAM
                    and mid[0].a2.index == 1):
                return None
            if not (isinstance(mid[1], Quad) and mid[1].op == "+="
                    and mid[1].a1.kind == OperandKind.PARAM
                    and mid[1].a1.index == 1):
                return None
            if not (isinstance(mid[2], Quad) and mid[2].op == "="
                    and mid[2].a1.kind == OperandKind.DEREF
                    and mid[2].a2.kind == OperandKind.PARAM
                    and mid[2].a2.index == 2):
                return None
            return "memset"
        if len(mid) == 5:
            if not (isinstance(mid[0], Quad) and mid[0].op == "="
                    and mid[0].a2.kind == OperandKind.PARAM and mid[0].a2.index == 1):
                return None
            if not (isinstance(mid[1], Quad) and mid[1].op == "+="
                    and mid[1].a1.kind == OperandKind.PARAM and mid[1].a1.index == 1):
                return None
            if not (isinstance(mid[2], Quad) and mid[2].op == "="
                    and mid[2].a2.kind == OperandKind.PARAM and mid[2].a2.index == 2):
                return None
            if not (isinstance(mid[3], Quad) and mid[3].op == "+="
                    and mid[3].a1.kind == OperandKind.PARAM and mid[3].a1.index == 2):
                return None
            if not (isinstance(mid[4], Quad) and mid[4].op == "="
                    and mid[4].a1.kind == OperandKind.DEREF
                    and mid[4].a2.kind == OperandKind.DEREF):
                return None
            return "memcpy"
        return None

    def _emit_memx_byte_loop(self, kind: str) -> None:
        loop_label = next(it.target for it in self.fn.body if isinstance(it, Label))
        exit_label = next(it.target for it in self.fn.body
                          if isinstance(it, Branch) and it.kind == "false")
        off_p1 = self.param_off.get(1, 4)
        off_p2 = self.param_off.get(2, 6)
        off_p3 = self.param_off.get(3, 8)
        counter = "DE" if kind == "memset" else "BC"

        self._emit(f"ld{TAB}{counter},(XSP+0x{off_p3:x})")
        self._emit(f"ld{TAB}WA,{counter}")
        self._emit(f"dec{TAB}0x1,{counter}")
        self._emit(f"cp{TAB}WA,0x0")
        self._emit(f"ret{TAB}eq")
        self.out.append(f"L{loop_label}:  ;1 ")
        self._used_labels.add(loop_label)

        if kind == "memset":
            self._emit(f"ld{TAB}XBC,(XSP+0x{off_p1:x})")
            self._emit(f"ld{TAB}XWA,0x1")
            self._emit(f"add{TAB}(XSP+0x{off_p1:x}),XWA")
            self._emit(f"ld{TAB}A,(XSP+0x{off_p2:x})")
            self._emit(f"ld{TAB}(XBC),A")
        else:
            self._emit(f"ld{TAB}XHL,(XSP+0x{off_p1:x})")
            self._emit(f"ld{TAB}XWA,0x1")
            self._emit(f"add{TAB}(XSP+0x{off_p1:x}),XWA")
            self._emit(f"ld{TAB}XDE,(XSP+0x{off_p2:x})")
            self._emit(f"ld{TAB}XWA,0x1")
            self._emit(f"add{TAB}(XSP+0x{off_p2:x}),XWA")
            self._emit(f"ld{TAB}A,(XDE)")
            self._emit(f"ld{TAB}(XHL),A")

        self._emit(f"ld{TAB}WA,{counter}")
        self._emit(f"dec{TAB}0x1,{counter}")
        self._emit(f"cp{TAB}WA,0x0")
        self._emit(f"j{TAB}ne,L{loop_label}")
        self._used_labels.add(loop_label)
        self.out.append(f"L{exit_label}:  ;1 ")
        self._used_labels.add(exit_label)
        self._emit("ret")

    def _strip_unused_labels(self) -> None:
        pass

    def _emit_local_scratch_wrapper(self) -> bool:
        body = self.fn.body
        if len(body) != 12:
            return False
        if not all(isinstance(body[i], Quad) for i in (0, 1, 7, 8)):
            return False
        if not all(isinstance(body[i], CallArg) for i in (2, 3, 5, 6, 9)):
            return False
        if not all(isinstance(body[i], Call) for i in (4, 10)):
            return False
        if not isinstance(body[11], FuncEnd):
            return False
        q0, q1 = body[0], body[1]
        c0, c1, call1 = body[2], body[3], body[4]
        c2, c3 = body[5], body[6]
        q2, q3 = body[7], body[8]
        c4, call2 = body[9], body[10]
        if not (q0.op == "ADDR" and q2.op == "ADDR"
                and q0.a1.kind == OperandKind.LOCAL
                and q2.a1.kind == OperandKind.LOCAL
                and q0.a1.index == q2.a1.index
                and q1.op == "=" and q3.op == "="
                and q1.a2.kind == OperandKind.TEMP
                and q1.a2.raw == q0.re.raw
                and q3.a2.kind == OperandKind.TEMP
                and q3.a2.raw == q2.re.raw
                and c0.arg.kind == OperandKind.TEMP
                and c0.arg.raw == q1.a1.raw
                and c1.arg.kind == OperandKind.PARAM and c1.arg.index == 1
                and c2.arg.kind == OperandKind.PARAM and c2.arg.index == 2
                and c3.arg.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW)
                and c4.arg.kind == OperandKind.TEMP
                and c4.arg.raw == q3.a1.raw
                and call1.arg_bytes == 8
                and call2.arg_bytes == 8
                and call2.target.lstrip("@") == "_ngpc_gfx_load_tiles_at"
                and self._frame_size
                and q0.a1.index in self._frame_off):
            return False

        frame = self._frame_size
        p1_off = 4 + frame + 4
        self._emit(f"lda{TAB}XSP,XSP-0x{frame:x}")
        self._emit(f"lda{TAB}XWA,XSP")
        self._emit(f"push{TAB}XWA")
        self._emit(f"ld{TAB}XWA,(XSP+0x{p1_off:x})")
        self._emit(f"push{TAB}XWA")
        self._emit(f"cal{TAB}{call1.target.lstrip('@')}")
        self._emit(f"pushw{TAB}(XSP+0x{frame + 0x10:x})")
        self._emit(f"pushw{TAB}0x{c3.arg.index & 0xFFFF:x}")
        self._emit(f"lda{TAB}XWA,XSP+0xc")
        self._emit(f"push{TAB}XWA")
        self._emit(f"cal{TAB}{call2.target.lstrip('@')}")
        self._emit(f"lda{TAB}XSP,XSP+0x{frame + 0x10:x}")
        self._emit("ret")
        return True

    _SUB_TO_X = {
        "A": "XWA", "W": "XWA",
        "C": "XBC", "B": "XBC",
        "E": "XDE", "D": "XDE",
        "L": "XHL", "H": "XHL",
        "IXL": "XIX", "IYL": "XIY", "IZL": "XIZ", "QIZH": "XIZ",
    }
    _MNEM_ECRIT = {
        "ld", "ldb", "ldw", "add", "adc", "sub", "sbc", "and", "or", "xor",
        "inc", "dec", "mul", "muls", "div", "divs", "neg", "cpl", "extz",
        "exts", "sla", "sra", "sll", "srl", "rlc", "rrc", "rl", "rr", "lda",
        "pop",
    }

    def _invalider_base_ecrite(self, instr: str) -> None:
        lb = getattr(self, "_loaded_base", None)
        if not lb:
            return
        parts = instr.replace(TAB, " ").split()
        if not parts:
            return
        mn = parts[0]
        if mn not in self._MNEM_ECRIT:
            return
        ops = " ".join(parts[1:]).split(",")
        dst = ops[-1] if mn in ("inc", "dec", "sla", "sra", "sll", "srl",
                                "rlc", "rrc", "rl", "rr") and len(ops) > 1 \
            else (ops[0] if ops else "")
        dst = dst.strip()
        x = self._SUB_TO_X.get(dst)
        if x is not None and lb.get(x) is not None:
            lb[x] = None
            return
        if dst in self._XLOW16 and lb.get(dst) is not None \
                and not (mn in ("or", "and", "ld") and len(ops) == 2
                         and ops[1].strip() == dst) \
                and not self._coupe("V2_NO_INVALIDE_BASE_X32"):
            lb[dst] = None
            return
        x = self._X_OF.get(dst)
        b = lb.get(x) if x is not None else None
        if b is not None and b[:1] in ("I", "P") \
                and not _genv("V2_NO_INVALIDE_BASE_R16"):
            lb[x] = None
        elif b is not None and b[:1] == "T" and b in getattr(self, "_spill_off", {}) \
                and not self._coupe("V2_NO_INVALIDE_TEMP_CASE_R16"):
            lb[x] = None

    _MNEM_SANS_ECRITURE = {
        "cp", "cpb", "cpw", "push", "pushw", "j", "jp", "jr", "jrl", "ret",
        "reti", "retd", "bit", "nop", "ei", "di", "halt",
    }
    _BANC_X_OCTETS = {"IXL": "XIX", "IXH": "XIX", "IYL": "XIY", "IYH": "XIY",
                      "IZL": "XIZ", "IZH": "XIZ"}

    _SANS_DRAPEAUX = frozenset(("ld", "ldb", "ldw", "ldl", "lda", "push", "pushw", "pop",
                                "extz", "exts", "mul", "muls", "j", "jr", "jrl", "jp", "nop"))

    def _invalider_drapeaux(self, instr: str) -> None:
        p = instr.split(TAB)
        mn = p[0].strip()
        if mn.endswith(":"):
            self._flags_reg = None
            return
        if mn in self._SANS_DRAPEAUX:
            if mn in ("push", "pushw", "j", "jr", "jrl", "jp", "nop"):
                return
            dest = p[1].split(",")[0].strip() if len(p) > 1 else ""
            if dest.startswith("("):
                return
            b = self._banc_x(dest)
            if b is None or b != self._banc_x(self._flags_reg):
                return
        self._flags_reg = None

    def _banc_x(self, r: str):
        r = r.strip()
        if r in self._XLOW16:
            return r
        if r[:1] == "Q" and len(r) > 1:
            r = r[1:]
        return (self._X_OF.get(r) or self._SUB_TO_X.get(r)
                or self._BANC_X_OCTETS.get(r))

    def _suivre_ecritures_x(self, instr: str) -> None:
        self._x_tick += 1
        parts = instr.replace(TAB, " ").split(None, 1)
        if not parts:
            return
        mn = parts[0]
        ops = [o.strip() for o in parts[1].split(",")] if len(parts) > 1 else []
        ecrits = set()
        if mn.startswith("cal") or mn in ("swi", "ldir", "ldirw", "lddr",
                                         "lddrw", "ldi", "ldiw", "ldd",
                                         "lddw", "exx"):
            ecrits = set(self._XLOW16)
            if mn.startswith("cal") and not self._coupe("V2_NO_CAL_PRESERVE_XIZ"):
                ecrits.discard("XIZ")
        else:
            for o in ops:
                if o.startswith("(") and ("+:" in o or "-:" in o):
                    b = self._banc_x(o.strip("()-").split("+")[0].split("-")[0])
                    if b:
                        ecrits.add(b)
            if mn not in self._MNEM_SANS_ECRITURE \
                    and not (ops and ops[0].startswith("(")):
                for o in ops:
                    b = None if o.startswith("(") else self._banc_x(o)
                    if b:
                        ecrits.add(b)
        for b in ecrits:
            self._x_ecrit[b] = self._x_tick
        if mn == "ld" and len(ops) == 2 and ops[0].startswith("(XSP") \
                and ops[1] in self._XLOW16:
            _m = re.match(r"\(XSP(?:\+0x([0-9a-fA-F]+))?\)$", ops[0])
            if _m:
                _off = int(_m.group(1) or "0", 16) - self._arg_depth
                self.__dict__.setdefault("_cases32", {})[_off] = getattr(self, "_pos_cur", None)
        _d = self.__dict__.setdefault("_x_dest_ecrit", {})
        if ecrits and (mn.startswith("cal") or mn in ("swi", "exx")):
            for b in ecrits:
                _d[b] = self._x_tick
        elif ops and mn not in self._MNEM_SANS_ECRITURE \
                and not ops[0].startswith("("):
            b = self._banc_x(ops[0])
            if b:
                _d[b] = self._x_tick
        if mn == "ld" and len(ops) == 2 and ops[0].startswith("(XSP+0x") \
                and ops[0].endswith(")") and ops[1] in self._XLOW16:
            try:
                off = int(ops[0][5:-1], 16) - self._arg_depth
            except ValueError:
                return
            self._case_rangee[off] = (ops[1], self._x_tick, self._pos_cur)

    def _cache_ptr_perime(self, t: str) -> bool:
        x = self._ptr_reg.get(t)
        if x is None or t not in self._spill_off \
                or self.alloc.mapping.get(t) is not None \
                or self._spill_slot_size(t) < 4:
            return False
        rec = self._case_rangee.get(self._spill_off[t])
        iv = self.fl.intervals.get(t)
        if rec is None or iv is None or rec[2] is None or rec[2] < iv.start \
                or rec[0] != x:
            return False
        return self._x_ecrit.get(x, 0) > rec[1]

    def _noter_tenu(self, x: str, t: str) -> None:
        if not self._coupe("V2_NO_ABRI_RESULTAT_U32"):
            self._x_tenu[x] = (t, self._x_ecrit.get(x, 0))

    def _re_lu_apres(self, q) -> bool:
        if q.re is None or q.re.kind != OperandKind.TEMP or q.re.raw not in self._used:
            return False
        if self._coupe("V2_NO_COMPOSE32_RE_LU_APRES"):
            return True
        iv = self.fl.intervals.get(q.re.raw)
        pos = self._pos_of_item.get(id(q))
        return iv is not None and pos is not None and iv.end > pos

    def _noter_resultat_quad(self, q, tick_avant: int) -> None:
        if self._coupe("V2_NO_TENU_TOUT_QUAD") or self._coupe("V2_NO_PTR_REG_PERIME") \
                or not isinstance(q, Quad) or q.re is None \
                or q.re.kind != OperandKind.TEMP:
            return
        x = self._ptr_reg.get(q.re.raw)
        _ecr = self._x_ecrit if self._coupe("V2_NO_TENU_DEST_SEULE") \
            else self.__dict__.get("_x_dest_ecrit", {})
        if x in self._XLOW16 and _ecr.get(x, 0) > tick_avant:
            self._noter_tenu(x, q.re.raw)

    def _abriter_tenu_avant(self, q) -> None:
        if q.re is None or q.re.kind != OperandKind.TEMP \
                or self._coupe("V2_NO_PTR_REG_PERIME") \
                or self._coupe("V2_NO_ABRI_RESULTAT_U32"):
            return
        x = self._ptr_reg.get(q.re.raw)
        tenu = self._x_tenu.get(x) if x else None
        pos = self._pos_of_item.get(id(q))
        if tenu is None or pos is None:
            return
        t, tick = tenu
        lies = {o.raw for o in (q.a1, q.a2, q.re) if o is not None}
        if lies & {t} or "*" + t in lies or self._ptr_reg.get(t) != x \
                or self._x_ecrit.get(x, 0) != tick:
            return
        iv = self.fl.intervals.get(t)
        if iv is None or iv.end <= pos:
            return
        if q.op == "=" and q.a2 is not None \
                and q.a2.kind in (OperandKind.TEMP, OperandKind.LOCAL) \
                and not self._coupe("V2_NO_TENU_TOUT_QUAD"):
            sx = self._ptr_reg.get(q.a2.raw)
            ivs = self.fl.intervals.get(q.a2.raw)
            ivd = self.fl.intervals.get(q.re.raw)
            ok = sx in self._XLOW16 and sx != x and ivs is not None \
                and ivd is not None and ivs.start <= ivd.start
            if ok and ivs.end < ivd.end:
                lo = self._banque_r16(sx)
                ok = ivs.end <= pos and not any(
                    v not in (q.a2.raw, q.re.raw) and r
                    and self._banque_r16(r) == lo
                    and (jv := self.fl.intervals.get(v)) is not None
                    and jv.start <= ivd.end and pos <= jv.end
                    for v, r in list(self.alloc.mapping.items())
                    + list(self._ptr_reg.items()))
            if ok:
                self._ptr_reg[q.re.raw] = sx
                return
        for xn, lo in (("XDE", "DE"), ("XHL", "HL"), ("XBC", "BC"),
                       ("XIX", "IX"), ("XIY", "IY"), ("XIZ", "IZ")):
            if xn == x or lo in (iv.forbidden or ()):
                continue
            if iv.crosses_call and lo in ("DE", "HL", "BC"):
                continue
            if lo in ("IX", "IY", "IZ") and not self.fn.is_interrupt \
                    and lo not in self.alloc.callee_saved_used \
                    and not self._coupe("V2_NO_ABRI_SAUVE"):
                continue
            occupe = False
            for v, r in list(self.alloc.mapping.items()) \
                    + list(self._ptr_reg.items()):
                if v == t or r is None or self._banque_r16(r) != lo:
                    continue
                jv = self.fl.intervals.get(v)
                if jv is None or (jv.start <= iv.end and pos <= jv.end):
                    occupe = True
                    break
            if not occupe:
                self._emit(f"ld{TAB}{xn},{x}")
                self._ptr_reg[t] = xn
                self._x_tenu.pop(x, None)
                self._x_tenu[xn] = (t, self._x_ecrit.get(xn, 0))
                if not self._coupe("V2_NO_ABRI_TIENT"):
                    self._loaded_base[xn] = t
                elif self._loaded_base.get(xn) is not None:
                    self._loaded_base[xn] = None
                return
        self._renvoyer_chaine(q, x, pos)

    def _renvoyer_chaine(self, q, x: str, pos: int) -> None:
        r0 = self.alloc.mapping.get(q.re.raw)
        lo = self._banque_r16(r0) if r0 else None
        xg = self._X_OF.get(lo) if lo else None
        if xg is None or xg == x:
            return
        groupe = {q.re.raw}
        vu = False
        for it in self.fn.body:
            if it is q:
                vu = True
                continue
            if not vu or not isinstance(it, Quad) or it.re is None \
                    or it.re.kind != OperandKind.TEMP \
                    or it.op not in ("=", "*", "<<", "+", "-") \
                    or self._ptr_reg.get(it.re.raw) != x:
                continue
            if any(o is not None and o.kind == OperandKind.TEMP
                   and o.raw in groupe for o in (it.a1, it.a2)):
                groupe.add(it.re.raw)
        ivs = [self.fl.intervals.get(g) for g in groupe]
        if any(i is None or lo in (i.forbidden or ()) or i.crosses_call
               for i in ivs):
            return
        fin = max(i.end for i in ivs)
        lies = {o.raw for o in (q.a1, q.a2) if o is not None
                and o.kind == OperandKind.TEMP}
        for v, r in list(self.alloc.mapping.items()) \
                + list(self._ptr_reg.items()):
            if v in groupe or r is None or self._banque_r16(r) != lo:
                continue
            if v in self._ptr_reg and self._banque_r16(self._ptr_reg[v]) != lo:
                continue
            jv = self.fl.intervals.get(v)
            if jv is None:
                return
            if v in lies and jv.end <= pos:
                continue
            if jv.start <= fin and pos <= jv.end:
                return
        for g in groupe:
            self._ptr_reg[g] = xg

    def _purger_caches_perimes(self) -> None:
        _so = self._spill_off
        if not _so:
            return
        for t in [t for t in self._ptr_reg if t in _so and self._cache_ptr_perime(t)]:
            x = self._ptr_reg.pop(t)
            self._ptr_offset.pop(t, None)
            if self._loaded_base.get(x) == t:
                self._loaded_base[x] = None

    def _emit(self, instr: str, comment: str = "") -> None:
        if "None" in (re.sub(r'"[^"]*"', '""', instr)
                      if '"' in instr and not self._coupe("V2_NO_NONE_HORS_CHAINE")
                      else instr):
            raise SelectError(f"opérande None (RA incomplète): {instr!r}")
        _p = instr.split(TAB)
        if len(_p) == 2 and _p[0] in ("sla", "sll", "sra", "srl", "rl", "rr", "rlc", "rrc") \
                and _p[1].startswith("0x") and "," in _p[1] \
                and not self._coupe("V2_NO_DECALAGE_IMM_DECOUPE"):
            _k_txt, _cible = _p[1].split(",", 1)
            try:
                _k = int(_k_txt, 16)
            except ValueError:
                _k = None
            if _k is not None and 16 < _k < 32 and not _cible.startswith("("):
                self._emit(f"{_p[0]}{TAB}0x0,{_cible}", comment)
                self._emit(f"{_p[0]}{TAB}0x{_k - 16:x},{_cible}")
                return
        _txt = f"{TAB}{instr}{TAB};{TAB}{comment}" if comment else f"{TAB}{instr}"
        if getattr(self, "_ligne_c", 0):
            _txt = _LigneC(_txt)
            _txt.ligne_c = self._ligne_c
        self.out.append(_txt)
        self._last_was_ret = instr.split(TAB)[0] == "ret"
        self._invalider_base_ecrite(instr)
        if not self._coupe("V2_NO_PTR_REG_PERIME"):
            self._suivre_ecritures_x(instr)
        if getattr(self, "_flags_reg", None) is not None \
                and not self._coupe("V2_NO_DRAPEAUX_PERIMES"):
            self._invalider_drapeaux(instr)
        if instr.startswith("cal") and getattr(self, "_maillons_perdus", None) is not None:
            self._maillons_perdus |= self._maillons_rangés()

    def _resolve_type(self, t: int | None) -> int | None:
        seen = set()
        while t not in seen and (t in self.mod.typedefs
                                 or t in self.mod.qualified_types):
            seen.add(t)
            t = self.mod.typedefs.get(t) or self.mod.qualified_types.get(t)
        return t

    def _op_type(self, op: Operand) -> int | None:
        if op.kind == OperandKind.PARAM:
            t = self._param_type.get(op.index)
        elif op.kind == OperandKind.TEMP:
            t = self._temp_type.get(op.index)
        elif op.kind == OperandKind.LOCAL:
            t = self._local_type.get(op.index)
        elif op.kind == OperandKind.SYMBOL and op.name:
            t = self._global_type.get(op.name)
        else:
            return None
        return self._resolve_type(t)

    def _est_agregat(self, t: int | None) -> bool:
        rt = self._resolve_type(t)
        if rt is None:
            return False
        return (any(st.sid == rt for st in self.mod.structs)
                or rt in self.mod.array_types)

    def _pointe_agregat(self, op) -> bool:
        t = self._resolve_type(self._op_type(op)) if op is not None else None
        cible = self.mod.ptr_types.get(t) if t is not None else None
        return cible is not None and self._est_agregat(cible)

    def _adresse_agregat(self, op: Operand) -> "tuple[str, int] | None":
        if op is None:
            return None
        if op.kind == OperandKind.LOCAL and op.index in self._frame_off:
            rt = self._resolve_type(self._op_type(op))
            sz = self._aggregate_size(rt) or 0
            if sz > 0 and (self._est_agregat(rt) or sz > 4):
                off = self._frame_off[op.index] + self._arg_depth
                return (f"XSP+0x{off:x}", sz)
            return None
        if op.kind == OperandKind.PARAM:
            rt = self._resolve_type(self._op_type(op))
            sz = self._aggregate_size(rt) or 0
            if sz > 0 and (self._est_agregat(rt) or sz > 4):
                off = self.param_off.get(op.index, 4) + self._arg_depth
                return (f"XSP+0x{off:x}", sz)
        if op.kind == OperandKind.DEREF and op.base is not None:
            sz = self._deref_value_size(op) or 0
            _t = self._op_type(op.base)
            _pointee = self.mod.ptr_types.get(
                _t, _t - 16 if _t is not None and 17 <= _t <= 25 else _t)
            if sz > 4 or (sz > 0 and self._est_agregat(_pointee)):
                return (self._deref_addr(op.base).strip("()"), sz)
        if op.kind == OperandKind.SYMBOL and op.name:
            rt = self._resolve_type(self._op_type(op))
            sz = self._aggregate_size(rt) or 0
            if sz > 0 and (self._est_agregat(rt) or sz > 4):
                return (op.name, sz)
        return None

    @staticmethod
    def _adr_courte(a: str) -> str:
        return a[:-4] if a.endswith("+0x0") else a

    def _copie_agregat(self, q: Quad) -> bool:
        if q.a1.kind == OperandKind.LOCAL and q.a2.kind == OperandKind.SYMBOL \
                and q.a2.name in getattr(self, "_static_labels", ()):
            d0 = self._adresse_agregat(q.a1)
            if d0 is not None:
                self._emit_bloc_copie(d0[0], q.a2.name, d0[1], q)
                return True
        d = self._adresse_agregat(q.a1)
        s = self._adresse_agregat(q.a2)
        if d is not None and s is None and q.a2.kind == OperandKind.TEMP:
            st = self._resolve_type(self._op_type(q.a2))
            sz2 = self._aggregate_size(st) or 0
            if self._est_agregat(st) and sz2 == d[1] and sz2 <= 4:
                r = self.reg(q.a2) or "HL"
                r = self._X_OF.get(r, r) if sz2 > 2 else r
                self._emit(f"ld{TAB}({self._adr_courte(d[0])}),{r}")
                self._flags_reg = None
                return True
        if d is None or s is None or d[1] != s[1]:
            return False
        if q.a1.kind == OperandKind.DEREF and q.a2.kind == OperandKind.DEREF:
            return False
        self._emit_bloc_copie(d[0], s[0], d[1], q)
        return True

    def _emit_bloc_copie_dst_dabord(self, q, sz: int) -> None:
        sauve = [x for x in ("XIX", "XIY", "XBC")
                 if self._scratch_hosts_live_vreg(self._XLOW16[x], q)]
        for x in sauve:
            self._emit(f"push{TAB}{x}")

        def _charge(reg: str, a: str) -> None:
            if a == reg:
                return
            mn = "ld" if re.fullmatch(r"[A-Za-z_.$][\w.$]*", a) else "lda"
            self._emit(f"{mn}{TAB}{reg},{a}")
        _charge("XIX", self._deref_addr(q.a1.base).strip("()"))
        src_a = self._deref_addr(q.a2.base).strip("()")
        if "XIX" in src_a:
            raise SelectError("bloc-copie dst-d'abord : source en XIX")
        _charge("XIY", src_a)
        if sz % 2 == 0:
            mots = sz // 2
            if mots <= 2:
                for _ in range(mots):
                    self._emit(f"ldiw{TAB}(XIX+),(XIY+)")
            else:
                self._emit(f"ld{TAB}BC,0x{mots:x}")
                self._emit(f"ldirw{TAB}(XIX+),(XIY+)")
        else:
            self._emit(f"ld{TAB}BC,0x{sz:x}")
            self._emit(f"ldir{TAB}(XIX+),(XIY+)")
        for x in reversed(sauve):
            self._emit(f"pop{TAB}{x}")
        self._loaded_base.pop("XIX", None)
        self._loaded_base.pop("XIY", None)
        self._flags_reg = None

    def _emit_bloc_copie(self, dst_a: str, src_a: str, sz: int, q=None) -> None:
        dst_a = self._adr_courte(dst_a)
        src_a = self._adr_courte(src_a)
        if "XIY" in dst_a and "XIX" in src_a:
            raise SelectError("bloc-copie : adresses en conflit XIX/XIY")
        sauve = [x for x in ("XIX", "XIY", "XBC")
                 if self._scratch_hosts_live_vreg(self._XLOW16[x], q)]
        for x in sauve:
            self._emit(f"push{TAB}{x}")
        def _charge(reg: str, a: str) -> None:
            if a == reg:
                return
            mn = "ld" if re.fullmatch(r"[A-Za-z_.$][\w.$]*", a) else "lda"
            self._emit(f"{mn}{TAB}{reg},{a}")
        if "XIY" in dst_a:
            _charge("XIX", dst_a)
            _charge("XIY", src_a)
        else:
            _charge("XIY", src_a)
            _charge("XIX", dst_a)
        if sz % 2 == 0:
            mots = sz // 2
            if mots <= 2:
                for _ in range(mots):
                    self._emit(f"ldiw{TAB}(XIX+),(XIY+)")
            else:
                self._emit(f"ld{TAB}BC,0x{mots:x}")
                self._emit(f"ldirw{TAB}(XIX+),(XIY+)")
        else:
            self._emit(f"ld{TAB}BC,0x{sz:x}")
            self._emit(f"ldir{TAB}(XIX+),(XIY+)")
        for x in reversed(sauve):
            self._emit(f"pop{TAB}{x}")
        self._loaded_base.pop("XIX", None)
        self._loaded_base.pop("XIY", None)
        self._flags_reg = None

    def _op_type_of_raw(self, raw: str) -> int | None:
        if not raw or raw[0] != "T" or not raw[1:].isdigit():
            return None
        return self._resolve_type(self._temp_type.get(int(raw[1:])))

    def _is_u32(self, op: Operand) -> bool:
        return self._op_type(op) in (8, 9)

    def _is_byte(self, op: Operand) -> bool:
        return self._op_type(op) in (2, 3)

    def _operand_is_byte(self, op: Operand) -> bool:
        if op.kind == OperandKind.DEREF and op.base is not None:
            t = self._op_type(op.base)
            if t is None:
                return False
            pointee = self.mod.ptr_types.get(t, t - 16 if 17 <= t <= 25 else t)
            return self._resolve_type(pointee) in (2, 3)
        return self._is_byte(op)

    def _operand_is_u32(self, op: Operand) -> bool:
        if op is None:
            return False
        if op.kind == OperandKind.DEREF and op.base is not None:
            return self._deref_type(op) in (8, 9)
        return self._is_u32(op)

    def _bf_veut_un_conteneur(self, q) -> bool:
        bf = self._champ_de_bits(q.a1)
        if bf is None:
            return False
        pos, masque, bits, _sg = bf
        largeur = masque.bit_length() - pos
        if largeur == bits:
            return False
        if q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_LU,
                         OperandKind.IMM_L, OperandKind.IMM_RAW):
            plein = (1 << largeur) - 1
            v = (q.a2.index or 0) & plein
            return v not in (0, plein)
        return True

    def _champ_de_bits(self, op: Operand):
        if op is None or op.kind != OperandKind.DEREF or op.base is None:
            return None
        t = self._op_type(op.base)
        if t is None:
            return None
        pointee = self.mod.ptr_types.get(
            t, t - 16 if 17 <= t <= 25 else t)
        bf = getattr(self.mod, "bitfield_types", {}).get(
            self._resolve_type(pointee))
        if bf is None:
            return None
        base, ordinal, largeur = bf
        bits = (self._type_size(self._resolve_type(base)) or 2) * 8
        pos = bits - ordinal - largeur
        if pos < 0 or largeur <= 0:
            return None
        masque = ((1 << largeur) - 1) << pos
        signe = self._resolve_type(base) in (2, 4, 6, 8)
        return pos, masque, bits, signe

    def _deref_value_size(self, op: Operand) -> int | None:
        if op.kind != OperandKind.DEREF or op.base is None:
            return None
        t = self._op_type(op.base)
        if t is None:
            return None
        pointee = self.mod.ptr_types.get(t, t - 16 if 17 <= t <= 25 else t)
        return self._aggregate_size(pointee)

    _BYTE_REG = {"HL": "L", "WA": "A", "BC": "C", "DE": "E",
                 "IX": "IXL", "IY": "IYL", "IZ": "IZL",
                 "QWA": "QA", "QBC": "QC", "QDE": "QE", "QHL": "QL"}
    _BYTE_HI_REG = {"HL": "H", "WA": "W", "BC": "B", "DE": "D"}

    _EXT_BYTE_REGS = {"QIZH", "QIZL", "QWA", "QBC", "QDE", "QHL",
                      "IXL", "IXH", "IYL", "IYH", "IZL", "IZH"}

    @classmethod
    def _is_ext_byte(cls, reg: str) -> bool:
        return reg in cls._EXT_BYTE_REGS or reg.startswith("Q")

    _ALU_BYTE = ("add", "adc", "sub", "sbc", "and", "xor", "or", "cp")

    def _fix_ext_byte_forms(self) -> None:
        NL = chr(10)
        out: list[str] = []
        for _idx, line in enumerate(self.out):
            m = re.fullmatch(r"	(\w+)	([^,]+),(.+)", line.rstrip(NL))
            if m is None:
                out.append(line)
                continue
            _protect = None
            mn, d, s2 = m.group(1), m.group(2).strip(), m.group(3).strip()
            d_ext, s_ext = self._is_ext_byte(d), self._is_ext_byte(s2)
            d_mem, s_mem = d.startswith("("), s2.startswith("(")
            base = mn[:-1] if (mn[-1:] == "b" and mn[:-1] in self._ALU_BYTE) else mn
            R8 = ("A", "W", "B", "C", "D", "E", "H", "L")
            EXTV = {"IX": "IXL", "IY": "IYL", "IZ": "IZL"}
            rewrote = False
            if (mn == "ld" or base in self._ALU_BYTE):
                if d in R8 and s2 in EXTV:
                    s2 = EXTV[s2]; s_ext = True; rewrote = True
                elif s2 in R8 and d in EXTV:
                    d = EXTV[d]; d_ext = True; rewrote = True
                elif d_ext and s2 in EXTV:
                    s2 = EXTV[s2]; s_ext = True; rewrote = True
            groupe: list[str] = []

            def E(mnem, x, y):
                groupe.append(chr(9) + mnem + TAB + x + "," + y)

            def flush():
                nonlocal _protect
                if not groupe:
                    return
                if _protect is None:
                    _protect = self._a_vivante_apres(_idx)
                if not _protect:
                    out.extend(groupe)
                    return
                out.append(chr(9) + "push" + TAB + "WA")
                for g in groupe:
                    out.append(re.sub(
                        r"\(XSP\+0x([0-9a-fA-F]+)\)",
                        lambda mo: f"(XSP+0x{int(mo.group(1), 16) + 2:x})", g))
                out.append(chr(9) + "pop" + TAB + "WA")
            _sc = "WA" if _largeur_reg(s2 if s_ext else d) == 2 else "A"
            if mn == "ld" and d_ext and (s_mem or s_ext):
                E("ld", _sc, s2); E("ld", d, _sc)
            elif mn == "ld" and d_mem and s_ext:
                E("ld", _sc, s2); E("ld", d, _sc)
            elif base in self._ALU_BYTE and d_ext and s2 in ("A", "W") \
                    and not _genv("V2_NO_EXT_ALU_SRC_A"):
                out.append(chr(9) + "push" + TAB + "BC")
                out.append(chr(9) + "ld" + TAB + "C," + d)
                out.append(chr(9) + base + TAB + "C," + s2)
                if base != "cp":
                    out.append(chr(9) + "ld" + TAB + d + ",C")
                out.append(chr(9) + "pop" + TAB + "BC")
                continue
            elif base in self._ALU_BYTE and d_ext and s_mem \
                    and re.search(r"\bX?WA\b", s2) \
                    and _largeur_reg(d) != 2 \
                    and not self._coupe("V2_NO_EXT_ALU_MEM_XWA"):
                _r8, _r16 = next((b, w) for b, w in (("C", "BC"), ("E", "DE"),
                                                       ("L", "HL"))
                                 if not re.search(rf"\bX?{w}\b", s2))
                _s2 = re.sub(r"\(XSP\+0x([0-9a-fA-F]+)\)",
                             lambda mo: f"(XSP+0x{int(mo.group(1), 16) + 2:x})", s2)
                if _s2 == s2 and "XSP" in s2:
                    _s2 = s2.replace("(XSP)", "(XSP+0x2)")
                out.append(chr(9) + "push" + TAB + _r16)
                out.append(chr(9) + "ld" + TAB + _r8 + "," + d)
                out.append(chr(9) + base + TAB + _r8 + "," + _s2)
                if base != "cp":
                    out.append(chr(9) + "ld" + TAB + d + "," + _r8)
                out.append(chr(9) + "pop" + TAB + _r16)
                continue
            elif base in self._ALU_BYTE and d_ext and (s_mem or s_ext
                                                       or s2 in R8):
                E("ld", "A", d)
                E(base, "A", s2)
                if base != "cp":
                    E("ld", d, "A")
            elif base in self._ALU_BYTE and d_mem and s_ext \
                    and re.search(r"\bX?WA\b", d) \
                    and not self._coupe("V2_NO_EXT_ALU_DST_XWA"):
                _r8, _r16 = next((b, w) for b, w in (("C", "BC"), ("E", "DE"), ("L", "HL"))
                                 if not re.search(rf"\bX?{w}\b", d))
                _d2 = re.sub(r"\(XSP\+0x([0-9a-fA-F]+)\)",
                             lambda mo: f"(XSP+0x{int(mo.group(1), 16) + 2:x})", d)
                out.append(chr(9) + "push" + TAB + _r16)
                out.append(chr(9) + "ld" + TAB + _r8 + "," + s2)
                out.append(chr(9) + mn + TAB + _d2 + "," + _r8)
                out.append(chr(9) + "pop" + TAB + _r16)
                continue
            elif base in self._ALU_BYTE and d_mem and s_ext:
                E("ld", "A", s2)
                E(mn, d, "A")
            elif rewrote:
                _protect = False
                E(mn, d, s2)
            else:
                out.append(line)
            flush()
        self.out = out

    _FAM_A = ("A", "WA", "XWA")

    def _a_vivante_apres(self, idx: int) -> bool:
        stop = ("j", "jp", "jr", "cal", "call", "ret", "reti", "swi")
        _hors_bloc = not self._coupe("V2_NO_A_VIVANTE_HORS_BLOC")

        def _a_vivante_entree(lab: str) -> bool:
            if not _hors_bloc:
                return False
            m_l = re.fullmatch(r"L(\d+)", lab.strip())
            if m_l is None:
                return False
            n_l = int(m_l.group(1))
            bb = next((b for b in self.cfg.blocks if b.label == n_l), None)
            if bb is None:
                return False
            _vivs = self.fl.live_in.get(bb.bid, ())
            if not self._coupe("V2_NO_A_VIVANTE_CHAINE") and any(
                    self._ptr_reg.get(v) == "XWA" for v in _vivs):
                return True
            return any(self._SUB_TO_X.get(r, r) == "XWA" or r in self._FAM_A
                       for v in _vivs
                       for r in [self.alloc.mapping.get(v)] if r)

        for line in self.out[idx + 1:]:
            if not line.startswith(chr(9)):
                return _a_vivante_entree(line.split(":")[0])
            m = re.fullmatch(r"	(\w+)	?(.*)", line.rstrip(chr(10)))
            if m is None:
                return False
            mn, ops = m.group(1), m.group(2)
            if mn in ("j", "jp", "jr") and _hors_bloc:
                cible = ops.split(",")[-1]
                if _a_vivante_entree(cible):
                    return True
                if "," in ops and ops.split(",")[0].strip() not in ("t", "T"):
                    continue
                return False
            if mn in stop:
                return False
            if mn == "pop" and _hors_bloc and ops.strip() in self._FAM_A:
                return False
            parts = [p.strip() for p in ops.split(",")] if ops else []
            dst = parts[0] if parts else ""
            srcs = parts[1:]
            lus = list(srcs)
            if mn not in ("ld", "lda", "ldb", "ldw") or dst.startswith("("):
                lus.append(dst)
            for tok in re.findall(r"[A-Za-z]\w*", " ".join(lus)):
                if tok in self._FAM_A:
                    return True
            if mn in ("ld", "ldb", "ldw", "lda") and dst in self._FAM_A:
                return False
        return False

    def _byte_operand(self, op: Operand) -> str:
        if op.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW):
            return f"0x{op.index & 0xFF:x}"
        r = self.reg(op)
        if r is not None:
            return self._BYTE_REG.get(r, r)
        if op.kind == OperandKind.PARAM:
            return (f"(XSP+0x{self.param_off.get(op.index, 4) + self._arg_depth:x})")
        if op.kind == OperandKind.SYMBOL and op.name:
            return f"({op.name})"
        if op.kind == OperandKind.DEREF and op.base is not None:
            return self._deref_addr(op.base)
        if op.raw in self._spill_off:
            off = self._spill_off[op.raw] + self._arg_depth
            return f"(XSP+0x{off:x})"
        raise SelectError(f"opérande octet non géré: {op.raw}")

    def _signed_op(self, op) -> bool:
        if op is None:
            return False
        t = self._op_type(op)
        if t is None and op.kind == OperandKind.DEREF:
            t = self._deref_type(op)
        return t in _SIGNED_TYPES

    def _deref_type(self, op: Operand) -> int | None:
        if op.kind == OperandKind.DEREF and op.base is not None:
            t = self._op_type(op.base)
            if t is None:
                return None
            pointee = self.mod.ptr_types.get(t, t - 16 if 17 <= t <= 25 else t)
            return self._resolve_type(pointee)
        return self._op_type(op)

    def _cmp_signed(self, q: Quad) -> bool:
        return (self._deref_type(q.a1) in _SIGNED_TYPES
                or self._deref_type(q.a2) in _SIGNED_TYPES)

    def _is_ptr_type(self, t: int | None) -> bool:
        if t is None:
            return False
        rt = self._resolve_type(t)
        return (t in self.mod.ptr_types or 17 <= t <= 25
                or rt in self.mod.ptr_types
                or (rt is not None and 17 <= rt <= 25))

    def _param_slot_size(self, t: int | None) -> int:
        if t is not None and self._resolve_type(t) in self.mod.array_types:
            return 4
        agg = self._struct_size(t)
        if agg is not None:
            return max((agg + 1) & ~1, 2)
        return max(self._type_size(self._resolve_type(t)) or 2, 2)

    def _struct_size(self, t: int | None) -> int | None:
        if t is None:
            return None
        rt = self._resolve_type(t)
        for s in self.mod.structs:
            if s.sid == rt:
                return s.size
        return None

    def _type_size(self, t: int | None) -> int | None:
        if self._is_ptr_type(t):
            return 4
        return type_size(t) if t is not None else None

    def _aggregate_size(self, t: int | None) -> int | None:
        rt = self._resolve_type(t)
        for s in self.mod.structs:
            if s.sid == rt:
                return s.size
        if rt in self.mod.array_types:
            elem, count = self.mod.array_types[rt]
            return (self._aggregate_size(elem) or 1) * count
        return self._type_size(rt)

    def _assign_ptr_groups(self) -> None:
        quads = [it for bb in self.cfg.blocks for it in bb.items
                 if isinstance(it, Quad)]
        self._auto_avance_locaux = {
            ch.ptr_local for ch in find_scaled_addr_chains(self.cfg)
            if ch.ptr_local is not None and ch.ptr_local == ch.base_param.raw}
        imm = (OperandKind.IMM_U, OperandKind.IMM_LU, OperandKind.IMM_RAW)
        load_bases = OrderedSet()
        store_bases = OrderedSet()
        _store_imm: set = set()
        _store_val: set = set()
        feeders: dict[str, list[str]] = {}
        for bb in self.cfg.blocks:
            for it in bb.items:
                if isinstance(it, CallArg) and it.arg.kind == OperandKind.DEREF \
                        and it.arg.base is not None \
                        and it.arg.base.kind == OperandKind.TEMP:
                    load_bases.add(it.arg.base.raw)
                if isinstance(it, Call):
                    _c = getattr(it, "callee", None)
                    if _c is not None and _c.kind == OperandKind.DEREF \
                            and _c.base is not None \
                            and _c.base.kind == OperandKind.TEMP:
                        load_bases.add(_c.base.raw)
                if not isinstance(it, Quad):
                    continue
                if it.op == "=":
                    if it.a1.kind == OperandKind.DEREF and it.a1.base \
                            and it.a1.base.kind == OperandKind.TEMP:
                        store_bases.add(it.a1.base.raw)
                        if it.a2.kind in imm \
                                and (self._deref_value_size(it.a1) or 0) \
                                in (1, 2) \
                                and not self._bf_veut_un_conteneur(it):
                            _store_imm.add(it.a1.base.raw)
                        else:
                            _store_val.add(it.a1.base.raw)
                    if it.a2.kind == OperandKind.DEREF and it.a2.base \
                            and it.a2.base.kind == OperandKind.TEMP:
                        load_bases.add(it.a2.base.raw)
                    if it.a1.kind == OperandKind.TEMP \
                            and it.a2.kind == OperandKind.TEMP:
                        feeders.setdefault(it.a1.raw, []).append(it.a2.raw)
                elif it.op in ("&=", "|=", "^=", "+=", "-=") \
                        and it.a1.kind == OperandKind.DEREF and it.a1.base \
                        and it.a1.base.kind == OperandKind.TEMP:
                    is_u32_compound = (it.op in ("+=", "-=")
                                       and self._deref_value_size(it.a1) == 4)
                    mem_mem = (it.a2.kind == OperandKind.DEREF
                               and it.a2.base is not None
                               and it.a2.base.kind == OperandKind.TEMP)
                    if is_u32_compound or mem_mem:
                        store_bases.add(it.a1.base.raw)
                    else:
                        load_bases.add(it.a1.base.raw)
                    if mem_mem:
                        load_bases.add(it.a2.base.raw)
                elif it.op in ("&=", "|=", "^=", "+=", "-=") \
                        and it.a2 is not None \
                        and it.a2.kind == OperandKind.DEREF and it.a2.base \
                        and it.a2.base.kind == OperandKind.TEMP \
                        and not _genv("V2_NO_COMPOSE_SOURCE_DEREF"):
                    load_bases.add(it.a2.base.raw)
                elif it.op in ("==", "!=", "<", "<=", ">", ">="):
                    if it.a1.kind == OperandKind.DEREF and it.a1.base \
                            and it.a1.base.kind == OperandKind.TEMP:
                        load_bases.add(it.a1.base.raw)
                    if it.a2.kind == OperandKind.DEREF and it.a2.base \
                            and it.a2.base.kind == OperandKind.TEMP:
                        store_bases.add(it.a2.base.raw)
                elif it.op == "+" and it.re is not None \
                        and it.re.kind == OperandKind.TEMP:
                    other = (it.a2 if it.a1.kind == OperandKind.DEREF
                             else it.a1)
                    for o in (it.a1, it.a2):
                        if o.kind == OperandKind.TEMP:
                            feeders.setdefault(it.re.raw, []).append(o.raw)
                        elif o.kind == OperandKind.DEREF and o.base is not None \
                                and o.base.kind == OperandKind.TEMP:
                            if other.kind in imm:
                                feeders.setdefault(it.re.raw, []).append(
                                    o.base.raw)
                                load_bases.add(o.base.raw)
                            else:
                                load_bases.add(o.base.raw)
                elif it.op in ("&", "|", "^", "<<", ">>", "-", "*"):
                    for o in (it.a1, it.a2):
                        if o.kind == OperandKind.DEREF and o.base is not None \
                                and o.base.kind == OperandKind.TEMP:
                            load_bases.add(o.base.raw)

        def group_of(start: str) -> set[str]:
            seen = {start}
            stack = [start]
            while stack:
                cur = stack.pop()
                for f in feeders.get(cur, []):
                    if f not in seen:
                        seen.add(f)
                        stack.append(f)
            return seen

        if _store_imm and not _store_val and not load_bases:
            for _b in _store_imm:
                store_bases.discard(_b)
                load_bases.add(_b)
        for _b in list(store_bases):
            if _b in self._sym_addr:
                store_bases.discard(_b)
        for _b in list(load_bases):
            if _b in self._sym_addr:
                load_bases.discard(_b)

        grp = OrderedSet()
        for b in list(store_bases) + list(load_bases):
            grp |= group_of(b)
        x_store = self._pick_idiom_xreg(("XBC", "XDE", "XHL", "XIX", "XIY",
                                         "XIZ"), grp, ())
        x_load = self._pick_idiom_xreg(("XWA", "XDE", "XHL", "XIX", "XIY",
                                        "XIZ"), grp, (x_store,))
        if not any(m in self.fl.intervals for m in grp):
            _pris = set(self.alloc.mapping.values())
            _pris |= {self._X_OF.get(r) for r in list(_pris)
                      if r in self._X_OF}

            def _libre(prefs, deja):
                for x in prefs:
                    if x not in deja and x not in _pris \
                            and self._XLOWS.get(x) not in _pris:
                        return x
                return None
            _xs = _libre(("XBC", "XDE", "XHL", "XIX", "XIY", "XIZ"), ())
            if _xs is not None:
                x_store = _xs
            _xl = _libre(("XWA", "XDE", "XHL", "XIX", "XIY", "XIZ"),
                         (x_store,))
            if _xl is not None:
                x_load = _xl
        self._xregs_reserves.update((x_load, x_store))

        for b in store_bases:
            for t in group_of(b):
                self._ptr_reg[t] = x_store
        _last_def: dict[str, int] = {}
        _n = 0
        for _bb in self.cfg.blocks:
            for _it in _bb.items:
                _n += 1
                _re = getattr(_it, "re", None)
                if _re is not None and _re.kind == OperandKind.TEMP:
                    _last_def[_re.raw] = _n
        _excl: set[str] = set()
        for _bb in self.cfg.blocks:
            for _it in _bb.items:
                if getattr(_it, "op", None) != "+":
                    continue
                _re = getattr(_it, "re", None)
                if _re is None or _re.kind != OperandKind.TEMP:
                    continue
                _o1, _o2 = _it.a1, _it.a2
                if _o1 is None or _o2 is None:
                    continue
                if _o1.kind != OperandKind.TEMP or _o2.kind != OperandKind.TEMP:
                    continue
                _s1, _s2 = group_of(_o1.raw), group_of(_o2.raw)
                if _s1 & _s2:
                    continue
                if _o1.raw not in _last_def or _o2.raw not in _last_def:
                    continue
                _tard = _o1 if _last_def.get(_o1.raw, 0) > _last_def.get(
                    _o2.raw, 0) else _o2
                _excl |= (_s1 if _tard is _o1 else _s2)
        _excl -= {t for b in store_bases for t in group_of(b)}
        _x_alt = self._pick_idiom_xreg(("XBC", "XDE", "XHL", "XIX", "XIY",
                                        "XIZ"), grp, (x_store, x_load),
                                       spill_si_exclu=True)             if _excl else None
        _x_alt_de: dict = {}
        if _excl and _x_alt is not None                 and not self._coupe("V2_NO_X_ALT_GROUPE_EXCLU"):
            _par = {t: t for t in _excl}

            def _rac(t):
                while _par[t] != t:
                    _par[t] = _par[_par[t]]
                    t = _par[t]
                return t
            for _q in quads:
                _ts = [o.raw for o in (_q.a1, _q.a2, _q.re)
                       if o is not None and o.raw in _par]
                for _t in _ts[1:]:
                    _par[_rac(_t)] = _rac(_ts[0])
            _comp: dict = {}
            _ordre: dict = {}
            for _q in quads:
                for o in (_q.a1, _q.a2, _q.re):
                    if o is not None and o.raw in _par:
                        _ordre.setdefault(o.raw, len(_ordre))
            for _t in (_excl if self._coupe("V2_NO_EXCL_ORDRE_PROGRAMME")
                       else sorted(_excl, key=lambda t: (
                           _ordre.get(t, len(_ordre)), t))):
                _comp.setdefault(_rac(_t), set()).add(_t)
            _banc = self._XLOWS.get(_x_alt)
            for _c in _comp.values():
                _conflit = any(
                    (self._XLOWS.get(self._X_OF.get(_r) or self._SUB_TO_X.get(_r)
                                     or _r) == _banc)
                    for _v in self._vregs_overlapping(_c)
                    if _v[:1] == "I"
                    and _v not in _c and _v not in self._ptr_reg
                    for _r in [self.alloc.mapping.get(_v)] if _r)
                if not _conflit:
                    continue
                _srcs = {o.raw for _q in quads
                         if _q.re is not None and _q.re.raw in _c
                         for o in (_q.a1, _q.a2)
                         if o is not None and o.raw not in _c}
                _pris = tuple(
                    x for _v in _srcs
                    for _r in [self.alloc.mapping.get(_v)] if _r
                    for x in [self._X_OF.get(_r) or self._SUB_TO_X.get(_r) or _r]
                    if x in ("XWA", "XBC", "XDE", "XHL", "XIX", "XIY", "XIZ"))
                _xc = self._pick_idiom_xreg(
                    ("XBC", "XDE", "XHL", "XIX", "XIY", "XIZ"), _c,
                    (x_store, x_load, _x_alt) + _pris, spill_si_exclu=True)
                for _t in _c:
                    _x_alt_de[_t] = _xc
        _photo: dict[str, str] = {}
        for _bb in self.cfg.blocks:
            for _it in _bb.items:
                if not isinstance(_it, Quad) or _it.op != "=":
                    continue
                _a1, _a2 = _it.a1, _it.a2
                if _a1 is None or _a2 is None:
                    continue
                if _a1.kind == OperandKind.TEMP and _a1.raw in load_bases \
                        and _a2.kind == OperandKind.LOCAL:
                    _photo[_a1.raw] = _a2.raw
        _x_par_base: dict[str, str] = {}
        _servies: list[tuple[str, str]] = []
        for b in load_bases:
            _conflit = tuple(
                x for ob, x in _servies
                if b in _photo and ob in _photo
                and _photo[ob] != _photo[b]
                and self._vies_se_chevauchent(ob, b))
            _xb = x_load
            if _conflit:
                _cand = self._pick_idiom_xreg(
                    ("XWA", "XDE", "XHL", "XIX", "XIY", "XIZ"), group_of(b),
                    (x_store,) + _conflit)
                if _cand not in _conflit and _cand != x_store:
                    _xb = _cand
                    self._evict_conflits_idiome(_xb, group_of(b))
            _bhi = _genv("V2_BASE_HORS_INTERDITS", "")
            if _bhi and (_bhi == "1" or self.fn.name in _bhi.split(",")):
                _interdits = set()
                for t in group_of(b):
                    _iv = self.fl.intervals.get(t)
                    if _iv is not None:
                        _interdits |= set(getattr(_iv, "forbidden", ()))
                _interdits &= {"WA", "BC", "DE", "HL"}
                if self._XLOWS.get(_xb) in _interdits:
                    _traverse = any(
                        getattr(self.fl.intervals.get(t), "crosses_call", False)
                        for t in group_of(b))
                    _prefs = tuple(x for x in (("XDE", "XHL", "XBC", "XIX",
                                                "XIY", "XIZ") if _traverse
                                               else ("XDE", "XHL", "XBC"))
                                   if self._XLOWS.get(x) not in _interdits)
                    if _prefs:
                        _cand = self._xreg_libre_sans_deplacer(
                            group_of(b), _prefs,
                            (x_store,) + tuple(x for _, x in _servies), _interdits)
                        if _cand is not None:
                            _xb = _cand
                            self._evict_conflits_idiome(_xb, group_of(b))
            _x_par_base[b] = _xb
            _servies.append((b, _xb))
        for b in load_bases:
            _xb = _x_par_base.get(b, x_load)
            if _xb == "XIZ" and not self._coupe("V2_NO_XLOAD_HORS_IZ") \
                    and not any(getattr(self.fl.intervals.get(t), "crosses_call", False)
                                for t in group_of(b)):
                _alt = self._xreg_libre_sans_deplacer(
                    group_of(b),
                    tuple(x for x in ("XHL", "XDE", "XBC", "XWA", "XIX", "XIY")
                          if x not in ("XIX", "XIY")
                          or self._ixyz_libre(self._XLOW16[x])),
                    (x_store,) + tuple(x for _b2, x in _servies if _b2 != b))
                if _alt is not None:
                    _xb = _alt
            for t in group_of(b):
                if t in _excl and _x_alt is not None:
                    self._ptr_reg.setdefault(t, _x_alt_de.get(t, _x_alt))
                else:
                    self._ptr_reg.setdefault(t, _xb)
        _store_temps = OrderedSet()
        for b in store_bases:
            _store_temps |= group_of(b)
        _load_temps = OrderedSet()
        for b in load_bases:
            _load_temps |= group_of(b)
        self._evict_conflits_idiome(x_store, _store_temps)
        self._evict_conflits_idiome(x_load, _load_temps)
        self._separer_termes_index_2d(quads)
        param_copy: dict[str, int] = {}
        for bb in self.cfg.blocks:
            for it in bb.items:
                if isinstance(it, Quad) and it.op == "=" \
                        and it.a1.kind == OperandKind.TEMP \
                        and it.a2.kind in (OperandKind.PARAM, OperandKind.SYMBOL):
                    param_copy[it.a1.raw] = param_copy.get(it.a1.raw, 0) + 1
        for bb in self.cfg.blocks:
            for it in bb.items:
                if isinstance(it, CallArg) and it.arg.kind == OperandKind.TEMP \
                        and param_copy.get(it.arg.raw) == 1 \
                        and self._type_size(self._op_type(it.arg)) == 4:
                    self._ptr_reg.setdefault(it.arg.raw, "XWA")
        for bb in self.cfg.blocks:
            for it in bb.items:
                if isinstance(it, Quad) and it.op == "=" \
                        and it.a1.kind == OperandKind.DEREF \
                        and it.a2.kind == OperandKind.TEMP \
                        and param_copy.get(it.a2.raw) == 1 \
                        and self._type_size(self._op_type(it.re)) == 4:
                    self._ptr_reg.setdefault(it.a2.raw, "XWA")
        ptr_local_in_add = OrderedSet()
        for bb in self.cfg.blocks:
            for it in bb.items:
                if isinstance(it, Quad) and it.op in (
                        "+", "-", "&", "|", "^",
                        "+=", "-=", "&=", "|=", "^=", "="):
                    for o in (it.a1, it.a2):
                        if o.kind == OperandKind.LOCAL \
                                and self._type_size(self._op_type(o)) == 4:
                            ptr_local_in_add.add(o.raw)
        for raw in ptr_local_in_add:
            _iv = self.fl.intervals.get(raw)
            _pr = (("XIZ", "XIY", "XIX", "XHL", "XBC", "XDE", "XWA")
                   if (_iv is not None and _iv.crosses_call)
                   else ("XHL", "XBC", "XDE", "XIX", "XIY", "XIZ", "XWA"))
            _chaines = {xr for k, xr in self._ptr_reg.items()
                        if k.startswith("T")
                        and self._vies_se_chevauchent(k, raw)}
            _occupes = {xr for k, xr in self._ptr_reg.items()
                        if k.startswith("I") and k != raw
                        and self._vies_se_chevauchent(k, raw)}
            _ra = self.alloc.mapping.get(raw)
            _xa = self._X_OF.get(_ra) if _ra else None
            if _xa and _xa in _pr and raw.startswith("I") \
                    and not self._coupe("V2_NO_PARAM32_GARDE_ALLOC") \
                    and any(f"I{l.index}" == raw and str(l.name).startswith("__p")
                            for l in getattr(self.fn, "locals", [])):
                _pr = (_xa,) + tuple(xr for xr in _pr if xr != _xa)
            _libres = tuple(xr for xr in _pr
                            if xr not in _chaines and xr not in _occupes)
            if not _libres:
                _libres = tuple(xr for xr in _pr if xr not in _occupes)
            x = self._pick_idiom_xreg(_libres or _pr, {raw}, ())

            chevauchants = self._vregs_overlapping({raw})

            def _n(xr: str, _ch=chevauchants) -> int:
                r16 = self._XLOWS.get(xr)
                return sum(1 for v in _ch
                           if self.alloc.mapping.get(v) == r16)
            if _n(x):
                _cand = [xr for xr in _pr if xr not in _occupes] or list(_pr)
                if not _genv("V2_NO_DEPARTAGE_HORS_CHAINES"):
                    _hors = [xr for xr in _cand if xr not in _chaines]
                    if _hors:
                        _cand = _hors
                x = min(_cand, key=lambda xr: (_n(xr), _pr.index(xr)))
            _pp = getattr(self.alloc, "promoted_params", {}) or {}
            _r16x = self._XLOWS.get(x)
            _xwa_pris = x == "XWA" and _n(x) > 0 \
                and not self._coupe("V2_NO_PROMO_HORS_XWA")
            if _r16x and not self._coupe("V2_NO_PROMO_HORS_PARAM_PROMU") \
                    and (_xwa_pris or any(self.alloc.mapping.get(v) == _r16x and v in _pp
                                          for v in chevauchants)):
                _zero = [xr for xr in _libres if _n(xr) == 0]
                if _zero:
                    x = _zero[0]
                elif raw in self.alloc.spilled or raw in self._spill_off:
                    self.alloc.mapping.pop(raw, None)
                    continue
            _ivx = self.fl.intervals.get(raw)
            if x in ("XWA", "XBC", "XDE", "XHL") and _ivx is not None \
                    and _ivx.crosses_call and raw not in self._spill_off \
                    and getattr(self, "_cadre_ouvert", False) \
                    and not _genv("V2_NO_TRAVERSANT_NON_SPILLE") \
                    and not _genv("V2_NO_PTR_LOCAL_TRAVERSANT"):
                self._spiller_vreg(raw)
            self._ptr_reg.setdefault(raw, x)
            self.alloc.mapping[raw] = x
            _ivp = self.fl.intervals.get(raw)
            if not (x in ("XWA", "XBC", "XDE", "XHL") and _ivp is not None
                    and _ivp.crosses_call and raw in self._spill_off
                    and not _genv("V2_NO_PTR_LOCAL_TRAVERSANT")):
                self._rendre_slot_idiome(raw, self._spill_off.pop(raw, None))
            else:
                self._ptr_locaux_traversants.add(raw)
            self._free_xregs_for_idiom((x,), {raw})
        imm = (OperandKind.IMM_U, OperandKind.IMM_LU, OperandKind.IMM_RAW)
        for bb in self.cfg.blocks:
            for it in bb.items:
                if not (isinstance(it, Quad) and it.op == "+"
                        and it.re is not None
                        and it.re.kind == OperandKind.TEMP):
                    continue
                if it.a1.kind == OperandKind.TEMP and it.a2.kind == OperandKind.LOCAL:
                    scaled_op, base_op = it.a1, it.a2
                elif it.a2.kind == OperandKind.TEMP and it.a1.kind == OperandKind.LOCAL:
                    scaled_op, base_op = it.a2, it.a1
                else:
                    continue
                if base_op.raw not in ptr_local_in_add:
                    continue
                if self._ptr_reg.get(base_op.raw) != "XHL":
                    continue
                mul = self._def_by_temp.get(scaled_op.raw)
                if mul is None or mul.op != "*" or mul.a1.kind != OperandKind.TEMP \
                        or mul.a2.kind not in imm:
                    continue
                if (mul.a2.index & 0xFFFFFFFF) not in (2, 4, 8):
                    continue
                idx_copy = self._def_by_temp.get(mul.a1.raw)
                if idx_copy is None or idx_copy.op != "=" \
                        or idx_copy.a1.kind != OperandKind.TEMP \
                        or idx_copy.a2.kind != OperandKind.LOCAL:
                    continue
                store_imm = next(
                    (q2 for q2 in self._def_by_temp.values()
                     if q2.op == "="
                     and q2.a1.kind == OperandKind.DEREF
                     and q2.a1.base is not None
                     and q2.a1.base.raw == it.re.raw
                     and q2.a2.kind in imm
                     and (self._deref_value_size(q2.a1) or 2) <= 2),
                    None)
                if store_imm is None:
                    continue
                self._ptr_reg[mul.re.raw] = "XWA"
                self._ptr_reg[it.re.raw] = "XWA"
                self.alloc.mapping[idx_copy.a1.raw] = "WA"
        call_result_temps = {
            it.result.raw for bb in self.cfg.blocks for it in bb.items
            if isinstance(it, Call) and it.result is not None
            and it.result.kind == OperandKind.TEMP
        }
        for bb in self.cfg.blocks:
            for it in bb.items:
                if not (isinstance(it, Quad) and it.op == "="
                        and it.a1.kind == OperandKind.LOCAL
                        and it.a2.kind == OperandKind.TEMP):
                    continue
                if it.a1.raw not in ptr_local_in_add:
                    continue
                if it.a2.raw not in call_result_temps:
                    continue
                if self._type_size(self._op_type(it.a1)) != 4 \
                        or self._type_size(self._op_type(it.a2)) != 4:
                    continue
                xreg = self._ptr_reg.get(it.a1.raw, "XHL")
                self._ptr_reg.setdefault(it.a2.raw, xreg)
                self.alloc.mapping[it.a2.raw] = xreg
        ret_temps = OrderedSet(
            it.a2.raw for bb in self.cfg.blocks for it in bb.items
            if isinstance(it, Quad) and it.op == "="
            and it.a1.kind == OperandKind.RETREG
            and it.a2.kind == OperandKind.TEMP
            and self._type_size(self._op_type(it.re)) == 4)
        for t in ret_temps:
            defs = [it for bb in self.cfg.blocks for it in bb.items
                    if isinstance(it, Quad)
                    and it.a1.kind == OperandKind.TEMP and it.a1.raw == t]
            if defs and all(
                    d.op == "=" and d.a2.kind in (OperandKind.IMM_U,
                                                  OperandKind.IMM_LU,
                                                  OperandKind.IMM_RAW)
                    for d in defs):
                self._ptr_reg.setdefault(t, "XHL")
        self._assign_field_base_groups()
        tcopy_src: dict[str, str] = {}
        tcopy_n: dict[str, int] = {}
        for bb in self.cfg.blocks:
            for it in bb.items:
                if isinstance(it, Quad) and it.op == "=" \
                        and it.a1.kind == OperandKind.TEMP \
                        and it.a2.kind == OperandKind.TEMP:
                    tcopy_src[it.a1.raw] = it.a2.raw
                    tcopy_n[it.a1.raw] = tcopy_n.get(it.a1.raw, 0) + 1
        for bb in self.cfg.blocks:
            for it in bb.items:
                if isinstance(it, CallArg) and it.arg.kind == OperandKind.TEMP \
                        and it.arg.raw not in self._ptr_reg \
                        and tcopy_n.get(it.arg.raw) == 1 \
                        and self._type_size(self._op_type(it.arg)) == 4:
                    src = tcopy_src[it.arg.raw]
                    if src in self._ptr_reg:
                        _xh = self._ptr_reg[src]
                        if not _genv("V2_NO_HERITAGE_CARG_LIBRE") and any(
                                k not in (src, it.arg.raw) and xr == _xh
                                and self._vies_se_chevauchent(k, it.arg.raw)
                                for k, xr in list(self._ptr_reg.items())
                                + [(k, self._X_OF.get(r, r))
                                   for k, r in self.alloc.mapping.items() if r]):
                            continue
                        self._ptr_reg[it.arg.raw] = self._ptr_reg[src]

        self._ptr_carg_only: set[str] = set()
        plus_param_imm: dict[str, tuple[str, int]] = {}
        for it in quads:
            if it.op == "+" and it.re is not None \
                    and it.re.kind == OperandKind.TEMP \
                    and it.a1.kind == OperandKind.PARAM \
                    and it.a2.kind in imm:
                plus_param_imm[it.re.raw] = (it.a1.raw,
                                             it.a2.index & 0xFFFFFFFF)
        for bb in self.cfg.blocks:
            for it in bb.items:
                if not (isinstance(it, CallArg)
                        and it.arg.kind == OperandKind.TEMP
                        and self._type_size(self._op_type(it.arg)) == 4):
                    continue
                chain: list[str] = [it.arg.raw]
                cur = it.arg.raw
                while tcopy_n.get(cur) == 1 and cur in tcopy_src:
                    cur = tcopy_src[cur]
                    chain.append(cur)
                if cur not in plus_param_imm:
                    continue
                base_raw, off = plus_param_imm[cur]
                base_xr = self._param_base_reg.get(base_raw)
                if base_xr is None:
                    continue
                self._ptr_reg[cur] = base_xr
                self._ptr_offset[cur] = off
                self._ptr_carg_only.update(chain)

    def _assign_field_base_groups(self) -> None:
        quads = [it for bb in self.cfg.blocks for it in bb.items
                 if isinstance(it, Quad)]
        imm = (OperandKind.IMM_U, OperandKind.IMM_LU, OperandKind.IMM_RAW)
        def _is_derefed(raw: str) -> bool:
            for bb in self.cfg.blocks:
                for it2 in bb.items:
                    if isinstance(it2, Quad):
                        ops = (it2.a1, it2.a2)
                    elif isinstance(it2, CallArg):
                        ops = (it2.arg,)
                    else:
                        continue
                    for o in ops:
                        if o.kind == OperandKind.DEREF and o.base \
                                and o.base.raw == raw:
                            return True
            return False
        groups: dict[str, list[str]] = {}
        for it in quads:
            if it.op == "+" and it.re is not None \
                    and it.re.kind == OperandKind.TEMP \
                    and it.a2.kind in imm and it.a1.kind == OperandKind.PARAM \
                    and _is_derefed(it.re.raw):
                groups.setdefault(it.a1.raw, []).append(it.re.raw)
            elif it.op == "+" and it.re is not None \
                    and it.re.kind == OperandKind.TEMP \
                    and it.a2.kind in imm \
                    and it.a1.kind == OperandKind.LOCAL \
                    and it.a1.raw in self._ptr_reg:
                self._ptr_reg.setdefault(it.re.raw,
                                          self._ptr_reg[it.a1.raw])
            elif it.op == "+" and it.re is not None \
                    and it.re.kind == OperandKind.TEMP \
                    and it.a2.kind == OperandKind.IMM_LU \
                    and it.a1.kind == OperandKind.TEMP \
                    and self._type_size(self._op_type(it.re)) == 4:
                derefed = False
                for it2 in quads:
                    for o in (it2.a1, it2.a2):
                        if o.kind == OperandKind.DEREF and o.base \
                                and o.base.raw == it.re.raw:
                            derefed = True
                            break
                    if derefed:
                        break
                if derefed:
                    self._ptr_reg.setdefault(it.re.raw, "XWA")
        def _is_ptr_or_u32_param(raw):
            if not raw.startswith("P"):
                return False
            try:
                p = self.fn.params[int(raw[1:]) - 1]
            except (ValueError, IndexError):
                return False
            return self._type_size(self._resolve_type(p.type_)) == 4 \
                or (self.mod is not None
                    and p.type_ in getattr(self.mod, "ptr_types", {}))
        groups = {b: ts for b, ts in groups.items() if _is_ptr_or_u32_param(b)}
        if not groups:
            return
        null_tested: set[str] = set()
        for it in quads:
            if it.op in ("==", "!=") and it.a1.kind == OperandKind.PARAM \
                    and it.a2.kind in imm and (it.a2.index & 0xFFFFFFFF) == 0:
                null_tested.add(it.a1.raw)
        members_with_store_val: set[str] = set()
        members_bf_var: set[str] = set()
        for it in quads:
            if it.op == "=" and it.a1.kind == OperandKind.DEREF \
                    and it.a1.base is not None:
                fsz = self._deref_value_size(it.a1) \
                    or self._type_size(self._op_type(it.a2)) or 2
                if it.a2.kind not in imm or fsz >= 4 \
                        or self._bf_veut_un_conteneur(it):
                    members_with_store_val.add(it.a1.base.raw)
                if it.a2.kind not in imm \
                        and self._bf_veut_un_conteneur(it):
                    members_bf_var.add(it.a1.base.raw)
            if it.op in ("+=", "-=") and it.a1.kind == OperandKind.DEREF \
                    and it.a1.base is not None \
                    and self._deref_value_size(it.a1) == 4:
                members_with_store_val.add(it.a1.base.raw)
            if it.op in ("&=", "|=", "^=") and it.a1.kind == OperandKind.DEREF \
                    and it.a1.base is not None \
                    and it.a2.kind == OperandKind.DEREF and it.a2.base is not None:
                members_with_store_val.add(it.a1.base.raw)
                members_with_store_val.add(it.a2.base.raw)
            if it.op in ("==", "!=") and it.a1.kind == OperandKind.DEREF \
                    and it.a1.base is not None \
                    and it.a2.kind in imm and (it.a2.index & 0xFFFFFFFF) == 0 \
                    and self._deref_value_size(it.a1) == 4:
                members_with_store_val.add(it.a1.base.raw)
        self._binop_needs_bc = any(
            it.op in ("^", "&", "|") and it.a1.kind == OperandKind.TEMP
            and it.a2.kind == OperandKind.TEMP
            for it in quads)
        has_call = any(isinstance(it, (Call, CallArg))
                       for bb in self.cfg.blocks for it in bb.items)
        small_imm = (OperandKind.IMM_U, OperandKind.IMM_RAW)
        incr_locals = {it.a1.raw for it in quads
                       if it.op in ("+=", "-=") and it.a1.kind == OperandKind.LOCAL
                       and it.a2.kind in small_imm and (it.a2.index & 0xFFFF) <= 8}
        idx_locals = {it.a2.raw for it in quads
                      if it.op == "=" and it.a1.kind == OperandKind.TEMP
                      and it.a2.kind == OperandKind.LOCAL}
        loop_var_in_hl = (not has_call) and bool(incr_locals & idx_locals)

        def _param_far(raw):
            if raw.startswith("P"):
                try:
                    p = self.fn.params[int(raw[1:]) - 1]
                except (ValueError, IndexError):
                    return False
                return self._type_size(self._resolve_type(p.type_)) == 4 \
                    or (self.mod is not None
                        and p.type_ in getattr(self.mod, "ptr_types", {}))
            return False

        for base, temps in groups.items():
            needs_wa = any(t in members_with_store_val for t in temps)
            multi = len(temps) >= 2 and base in null_tested
            if self._e_param is not None and _param_far(base) and len(temps) >= 2:
                reg = "XHL"
            elif loop_var_in_hl and _param_far(base) and len(temps) >= 2:
                reg = "XDE"
            elif (needs_wa or multi) and self._binop_needs_bc:
                reg = "XDE"
            elif any(t in members_bf_var for t in temps) \
                    or base in members_bf_var:
                reg = "XDE"
            else:
                reg = "XBC" if (needs_wa or multi) else "XWA"
            iv = self.fl.intervals.get(base)
            pris_par_ptr = {
                x for t, x in self._ptr_reg.items()
                if t not in temps
                and self._groupes_se_chevauchent({t}, set(temps))}
            if iv is not None and iv.crosses_call:
                reg = self._pick_idiom_xreg(("XIZ", "XIY", "XIX", reg),
                                            set(temps), tuple(pris_par_ptr))
            else:
                reg = self._pick_idiom_xreg((reg, "XIX", "XIY", "XIZ"),
                                            set(temps), tuple(pris_par_ptr))
            self._free_xregs_for_idiom((reg,), set(temps))
            chevauchants = self._vregs_overlapping(set(temps))

            def _intrus(x: str) -> int:
                r = self._XLOWS.get(x)
                if self._coupe("V2_NO_INTRUS_FORME_X"):
                    return sum(1 for v in chevauchants
                               if self.alloc.mapping.get(v) == r)
                return sum(1 for v in chevauchants
                           if self._XLOWS.get(self.alloc.mapping.get(v) or "",
                                              self.alloc.mapping.get(v)) == r)
            if _intrus(reg):
                cands = [x for x in (("XIZ", "XIY", "XIX")
                                     if (iv is not None and iv.crosses_call)
                                     else ("XBC", "XDE", "XHL", "XWA",
                                           "XIX", "XIY", "XIZ"))
                         if x not in pris_par_ptr] or [reg]
                best = min(cands, key=lambda x: (_intrus(x), cands.index(x)))
                if _intrus(best) and iv is not None and iv.crosses_call \
                        and not self._coupe("V2_NO_BASE_PARAM_RECHARGEE"):
                    _cs = [x for x in ("XHL", "XDE", "XBC")
                           if x not in pris_par_ptr]
                    if _cs:
                        _b2 = min(_cs, key=lambda x: (_intrus(x), _cs.index(x)))
                        if _intrus(_b2) == 0:
                            best = _b2
                if _intrus(best) < _intrus(reg):
                    reg = best
                    self._free_xregs_for_idiom((reg,), set(temps))
            for it2 in quads:
                if it2.op == "+" and it2.a1.kind == OperandKind.PARAM \
                        and it2.a1.raw == base and it2.re is not None \
                        and it2.re.kind == OperandKind.TEMP \
                        and it2.a2.kind in imm:
                    self._ptr_reg[it2.re.raw] = reg
                    self._field_base_param[it2.re.raw] = base
                    self._ptr_offset.setdefault(
                        it2.re.raw, it2.a2.index & 0xFFFFFFFF)
            self._param_base_reg[base] = reg
            for t in temps:
                self._ptr_reg[t] = reg
                self._field_base_param[t] = base

    _XLOWS = {"XWA": "WA", "XBC": "BC", "XDE": "DE", "XHL": "HL",
              "XIX": "IX", "XIY": "IY", "XIZ": "IZ"}
    _norm_reg_libre: dict = {}

    @staticmethod
    def _idiom_reserved_regs(fn) -> set:
        quads = [it for bb in fn.body_blocks for it in bb] \
            if hasattr(fn, "body_blocks") else \
            [it for it in fn.body if isinstance(it, Quad)]
        a_addr = {q.re.raw for q in quads
                  if q.op == "ADDR" and q.re is not None
                  and q.re.kind == OperandKind.TEMP}
        if not a_addr:
            return set()
        from_local = {q.re.raw for q in quads
                      if q.op == "=" and q.re is not None
                      and q.re.kind == OperandKind.TEMP
                      and q.a2.kind == OperandKind.LOCAL}
        for q in quads:
            if (q.op == "*" and q.a1.kind == OperandKind.TEMP
                    and q.a1.raw in from_local
                    and q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_LU,
                                      OperandKind.IMM_RAW)):
                n = q.a2.index
                if n > 0 and (n & (n - 1)) == 0:
                    return set()
        return set()

    def _bancs_params_hoistes(self) -> set:
        if _genv("V2_NO_SCRATCH_PARAM_HOISTE"):
            return set()
        return {b for attr, b in (("_a_param", "WA"), ("_c_param", "BC"),
                                  ("_e_param", "DE"))
                if getattr(self, attr, None) is not None}

    def _scratch_vivant(self, r16: str, q=None) -> bool:
        _hoist = getattr(self, "_bancs_params_hoistes", None)
        if _hoist is not None and self._banque_r16(r16) in _hoist():
            return True
        cibles = {r16, self._X_OF.get(r16, r16)}
        cibles |= {b for b, x in self._SUB_TO_X.items()
                   if x == self._X_OF.get(r16, r16)}
        vivants = set()
        for bb in self.cfg.blocks:
            vivants |= self.fl.live_out.get(bb.bid, set())
        pos = self._pos_of_item.get(id(q)) if q is not None else None
        if pos is not None:
            for v, iv in self.fl.intervals.items():
                if iv.start <= pos <= iv.end:
                    vivants.add(v)
        return any(self.alloc.mapping.get(v) in cibles for v in vivants)

    def _scratch_resultat_spille(self, q) -> str:
        pos = self._pos_of_item.get(id(q))
        if pos is None or _genv("V2_NO_SCRATCH_BINOP_VIVANT"):
            return "WA"
        lus = {o.raw for o in (q.a1, q.a2) if o is not None}
        occupe = False
        for v, r in self.alloc.mapping.items():
            iv = self.fl.intervals.get(v)
            if v == q.re.raw or v in lus or iv is None \
                    or not (iv.start <= pos <= iv.end):
                continue
            if self._XLOWS.get(r, self._XLOWS.get(
                    self._SUB_TO_X.get(r, ""), r)) == "WA":
                occupe = True
                break
        if not occupe and not self._coupe("V2_NO_SCRATCH_BINOP_CHAINE"):
            for v, x in self._ptr_reg.items():
                iv = self.fl.intervals.get(v)
                if x == "XWA" and v != q.re.raw and v not in lus \
                        and iv is not None and iv.start < pos < iv.end:
                    occupe = True
                    break
        if not occupe:
            return "WA"
        ev = tuple(r for r in (self.reg(q.a1) if q.a1 is not None else None,
                               self.reg(q.a2) if q.a2 is not None else None)
                   if r)
        ev = ev + tuple(self._X_OF.get(r, r) for r in ev) \
            + tuple(self._XLOWS.get(r, r) for r in ev)
        autre = self._safe_scratch(evite=ev, q=q)
        if autre and autre != "WA":
            return autre
        if q.re.raw in getattr(self, "_spill_off", {}):
            self._emit(f"push{TAB}XWA")
            self._arg_depth += 4
            self._pop_apres = getattr(self, "_pop_apres", {})
            self._pop_apres[id(q)] = "XWA"
        return "WA"

    def _safe_scratch(self, evite: tuple = (), q=None,
                      resultat_ok: bool = True) -> str:
        evite = tuple(set(evite) | self._bancs_params_hoistes())
        vivants = set()
        for bb in self.cfg.blocks:
            vivants |= self.fl.live_out.get(bb.bid, set())
        pris = {self.alloc.mapping[v] for v in vivants
                if v in self.alloc.mapping} | set(evite)
        pos = self._pos_of_item.get(id(q)) if q is not None else None
        if pos is not None:
            for v, r in self.alloc.mapping.items():
                iv = self.fl.intervals.get(v)
                if iv is None or not (iv.start <= pos <= iv.end):
                    continue
                pris.add(r)
                pris.add(self._XLOWS.get(r, r))
            if not self._coupe("V2_NO_SCRATCH_VOIT_CHAINES"):
                for v, x in self._ptr_reg.items():
                    iv = self.fl.intervals.get(v)
                    if iv is not None and iv.start <= pos <= iv.end:
                        pris.add(self._XLOWS.get(x, x))
        if not _genv("V2_NO_SCRATCH_BANC_OCTET"):
            pris |= {b for b in map(self._banque_r16, list(pris)) if b}
        for r in ("WA", "BC", "DE", "HL"):
            if r not in pris:
                return r
        if pos is not None and q is not None and resultat_ok \
                and not _genv("V2_NO_SCRATCH_RESULTAT"):
            _re = getattr(q, "re", None)
            _re = _re.raw if _re is not None else None
            etrangers = set(evite)
            for v, r in self.alloc.mapping.items():
                iv = self.fl.intervals.get(v)
                if v == _re or iv is None or not (iv.start <= pos <= iv.end):
                    continue
                etrangers.add(r)
                etrangers.add(self._XLOWS.get(r, r))
            for v, x in self._ptr_reg.items():
                iv = self.fl.intervals.get(v)
                if v != _re and iv is not None and iv.start <= pos <= iv.end:
                    etrangers.add(self._XLOWS.get(x, x))
            for x in self._loaded_base:
                etrangers.add(self._XLOWS.get(x, x))
            if not _genv("V2_NO_SCRATCH_BANC_OCTET"):
                etrangers |= {b for b in map(self._banque_r16, list(etrangers)) if b}
            for r in ("WA", "BC", "DE", "HL"):
                if r not in etrangers:
                    return r
        return next((r for r in ("WA", "BC", "DE", "HL") if r not in evite), "WA")

    def _alimente(self, src_raw: str, dst_raw: str) -> bool:
        if src_raw == dst_raw:
            return True
        flot = getattr(self, "_flot_avant_cache", None)
        if flot is None:
            flot = {}
            for _bb in self.cfg.blocks:
                for _it in _bb.items:
                    if getattr(_it, "op", None) != "=" or _it.a2 is None:
                        continue
                    if _it.a2.kind not in (OperandKind.TEMP, OperandKind.LOCAL):
                        continue
                    for _d in (getattr(_it, "re", None), _it.a1):
                        if _d is not None and _d.kind in (OperandKind.TEMP,
                                                          OperandKind.LOCAL):
                            flot.setdefault(_it.a2.raw, set()).add(_d.raw)
            self._flot_avant_cache = flot
        vus, pile = {src_raw}, [src_raw]
        while pile:
            cur = pile.pop()
            for nxt in flot.get(cur, ()):
                if nxt == dst_raw:
                    return True
                if nxt not in vus:
                    vus.add(nxt)
                    pile.append(nxt)
        return False

    def _alias_base_si_entame(self, q, base, xreg, re_derefed):
        if _genv("V2_NO_ALIAS_BASE_ENTAMEE"):
            return None
        if base.kind not in (OperandKind.LOCAL, OperandKind.TEMP) \
                or q.re is None or q.re.kind != OperandKind.TEMP:
            return None
        bx = self._ptr_reg.get(base.raw)
        if not bx or bx == xreg or bx not in self._XLOWS or bx == "XWA":
            return None
        ivr = self.fl.intervals.get(q.re.raw)
        ivb = self.fl.intervals.get(base.raw)
        if ivr is None or ivb is None \
                or not (ivb.start <= ivr.start and ivb.end >= ivr.end):
            return None

        def _entame(x):
            for v, r in self.alloc.mapping.items():
                if v in (q.re.raw, base.raw) or self._ptr_reg.get(v) == x:
                    continue
                iv = self.fl.intervals.get(v)
                if iv is None or not (iv.start < ivr.end and iv.end > ivr.start):
                    continue
                if self._X_OF.get(self._SUB_TO_X.get(r, r), r) == x \
                        or self._SUB_TO_X.get(r, r) == x:
                    return True
            return False
        if _entame(bx):
            return None
        if not _entame(xreg) and (self._coupe("V2_NO_ALIAS_BASE_TOUJOURS")
                                  or not _genv("V2_ALIAS_BASE_TOUJOURS")):
            return None
        for bb in self.cfg.blocks:
            for it in bb.items:
                if isinstance(it, Quad) and it.re is not None \
                        and it.re.raw == base.raw:
                    p = self._pos_of_item.get(id(it))
                    if p is not None and ivr.start < p <= ivr.end:
                        return None
        return bx

    def _x_ecrit_en_dernier(self, x: str) -> bool:
        lo = self._XLOWS.get(x)
        if lo is None:
            return False
        fam = {x, lo, "Q" + lo} | set(self._BYTE_REG.get(lo, "") and [self._BYTE_REG[lo]])
        if lo in ("WA", "BC", "DE", "HL"):
            fam |= {lo[0], lo[1], "Q" + lo[0], "Q" + lo[1]}
        for l in reversed(self.out):
            s = str(l)
            if not s.startswith(TAB):
                return False
            p = s.split(";")[0].strip().split(TAB)
            if not p or not p[0]:
                continue
            mn = p[0]
            if mn in ("cal", "call", "calr", "j", "jp", "jr", "jrl", "ret", "reti", "djnz"):
                return False
            if len(p) < 2:
                continue
            dst = p[1].split(",")[0]
            if mn in ("push", "cp", "bit"):
                continue
            if dst in fam:
                return dst == x and mn in ("exts", "extz", "ld", "lda", "add", "sub",
                                           "and", "or", "xor")
        return False

    _RE_XHL_TOUCHE = re.compile(r"\b(XHL|HL|H|L|QHL|QH|QL)\b")

    def _xhl_porte_retour(self, raw: str) -> bool:
        r = getattr(self, "_retour_xhl", None)
        if r is None or r[0] != raw or _genv("V2_NO_U32_RETOUR_CARG"):
            return False
        return not any(self._RE_XHL_TOUCHE.search(l) for l in self.out[r[1]:])

    def _poser_pop_avant_saut(self, n0: int, reg: str) -> None:
        fam = {reg, reg[1:]} | {self._XLOWS.get(reg, reg)}
        k = None
        for j in range(n0, len(self.out)):
            l = self.out[j]
            if not l.startswith(TAB):
                continue
            mn = l.split(";")[0].split()[0]
            if mn in ("j", "jr", "jp", "jrl", "djnz"):
                k = j
                break
        if k is None:
            self._emit(f"pop{TAB}{reg}")
        else:
            for l in self.out[k + 1:]:
                ops = set(re.findall(r"[A-Z]\w*", l.split(";")[0]))
                ops |= {self._SUB_TO_X.get(o, o) for o in ops}
                if l.startswith(TAB) and (ops & fam or "XSP" in ops):
                    raise SelectError(
                        f"pop d'abri {reg} sans place après la comparaison")
            self.out.insert(k, f"{TAB}pop{TAB}{reg}")
        self._arg_depth -= 4

    def _coupe(self, var: str) -> bool:
        v = os.environ.get(var, "")
        return v == "1" or (bool(v) and self.fn.name in v.split(","))

    def _base_locale_directe(self, q):
        if _genv("V2_NO_BASE_LOCALE_DIRECTE"):
            return None
        if q.a2 is None or q.a2.kind != OperandKind.LOCAL \
                or q.a1.raw in self._spill_off:
            return None
        if (self._type_size(self._op_type(q.a2)) or 0) != 4:
            return None
        r = self.reg(q.a2)
        xl = self._ptr_reg.get(q.a2.raw) or (
            r if r in ("XWA", "XBC", "XDE", "XHL", "XIX", "XIY", "XIZ")
            else self._X_OF.get(r) if r else None)
        if xl is None:
            return None
        t = q.a1.raw
        from liveness import quad_use_def
        for bb in self.cfg.blocks:
            for k, it in enumerate(bb.items):
                if it is not q:
                    continue
                for it2 in bb.items[k + 1:]:
                    if not isinstance(it2, Quad):
                        return None
                    u, d = quad_use_def(it2)
                    if t not in u:
                        if not (it2.op == "=" and it2.a1.kind == OperandKind.TEMP
                                and it2.a2 is not None and it2.a2.kind in (
                                    OperandKind.LOCAL, OperandKind.PARAM)
                                and self._ptr_reg.get(it2.a1.raw) != xl
                                and self._X_OF.get(
                                    self.reg(it2.a1) or "", "") != xl):
                            return None
                        continue
                    ops = [o for o in (it2.a1, it2.a2) if o is not None]
                    if any(o.kind == OperandKind.TEMP and o.raw == t
                           for o in ops + [it2.re]):
                        return None
                    if not any(o.kind == OperandKind.DEREF and o.base is not None
                               and o.base.raw == t for o in ops):
                        return None
                    lect = sum(1 for bb2 in self.cfg.blocks for x in bb2.items
                               if t in quad_use_def(x)[0])
                    return xl if lect == 1 else None
                return None
        return None

    def _resultat_mort_apres(self, q) -> bool:
        re_ = getattr(q, "re", None)
        if re_ is None or re_.kind != OperandKind.TEMP:
            return False
        return self._vivant_apres(q, re_.raw) is False

    def _x_loge_un_local_vivant(self, xr: str, q) -> bool:
        if _genv("V2_NO_U32_ACC_LOCAL_R16"):
            return False
        banc = self._banque_r16(xr)
        if banc is None:
            return False
        for v, r in self.alloc.mapping.items():
            if v[:1] != "I" or v in self._ptr_reg or r is None \
                    or self._banque_r16(r) != banc:
                continue
            if self.reg(self._param_operand(v)) == r \
                    and self._vivant_apres(q, v) is True:
                return True
        return False

    def _permute(self, q):
        n = Quad(q.op, q.a2, q.a1, q.re, q.line)
        if not _genv("V2_NO_PERMUTE_GARDE_POS"):
            orig = self.__dict__.setdefault("_quad_orig", {})
            orig[id(n)] = orig.get(id(q), q)
            if id(q) in self._pos_of_item:
                self._pos_of_item[id(n)] = self._pos_of_item[id(q)]
        return n

    def _vivant_apres(self, q, v: str):
        from liveness import quad_use_def
        q = getattr(self, "_quad_orig", {}).get(id(q), q)
        for bb in self.cfg.blocks:
            for k, it in enumerate(bb.items):
                if it is not q:
                    continue
                for it2 in bb.items[k + 1:]:
                    u, d = quad_use_def(it2)
                    if v in u:
                        return True
                    if v in d:
                        return False
                return v in self.fl.live_out.get(bb.bid, set())
        return None

    def _scratch_hosts_live_vreg(self, w: str, q=None) -> bool:
        pos = self._pos_of_item.get(id(q)) if q is not None else None
        if pos is None:
            return False
        wx = self._X_OF.get(w, "X" + w)
        for v, r in self.alloc.mapping.items():
            iv = self.fl.intervals.get(v)
            if iv is None or not (iv.start <= pos <= iv.end):
                continue
            if r == w or r == wx or self._XLOWS.get(r, r) == w:
                return True
        return False

    def _vregs_overlapping(self, group: set) -> set:
        bornes = [self.fl.intervals[m] for m in group if m in self.fl.intervals]
        if not bornes:
            return set()
        g0 = min(iv.start for iv in bornes)
        g1 = max(iv.end for iv in bornes)
        return OrderedSet(v for v, iv in self.fl.intervals.items()
                          if v not in group and iv.start < g1 and iv.end > g0)

    def _produit16_vers_32(self, raw: str) -> bool:
        if self._coupe("V2_NO_PRODUIT16_ENTIER"):
            return False
        cache = getattr(self, "_cache_produit16", None)
        if cache is None:
            cache = self._cache_produit16 = {}
        if raw in cache:
            return cache[raw]
        defs, copies = {}, {}
        for bb in self.cfg.blocks:
            for q in bb.items:
                if not isinstance(q, Quad) or q.re is None:
                    continue
                if q.re.kind == OperandKind.TEMP:
                    defs.setdefault(q.re.raw, []).append(q)
                if q.op == "=" and q.a1 is not None and q.a2 is not None \
                        and q.a1.kind in (OperandKind.TEMP, OperandKind.SYMBOL) \
                        and q.a2.kind == OperandKind.TEMP:
                    copies.setdefault(q.a2.raw, []).append(q.a1)
        imm = (OperandKind.IMM_U, OperandKind.IMM_RAW)
        d = defs.get(raw, [])
        ok = (len(d) == 1 and d[0].op == "*"
              and (self._type_size(self._op_type(d[0].re)) or 0) == 2
              and all(o is not None and (o.kind in imm or (
                  o.kind in (OperandKind.TEMP, OperandKind.LOCAL, OperandKind.PARAM,
                             OperandKind.SYMBOL)
                  and (self._type_size(self._op_type(o)) or 0) == 2))
                      for o in (d[0].a1, d[0].a2)))
        res = False
        if ok:
            vus, pile = {raw}, [raw]
            while pile and not res:
                t = pile.pop()
                for dop in copies.get(t, []):
                    tsz = self._type_size(self._op_type(dop)) or 0
                    if tsz == 4:
                        if not self._coupe("V2_NO_PRODUIT16_SIGNE_32") \
                                and (self._op_type(dop) in _SIGNED_TYPES) \
                                != (self._op_type(d[0].re) in _SIGNED_TYPES):
                            break
                        res = True
                        break
                    if tsz == 2 and not self._coupe("V2_NO_PRODUIT16_RELAIS_SIGNE") \
                            and (self._op_type(dop) in _SIGNED_TYPES) \
                            != (self._op_type(d[0].re) in _SIGNED_TYPES):
                        continue
                    if tsz == 2 and dop.kind == OperandKind.TEMP and dop.raw not in vus \
                            and len(defs.get(dop.raw, [])) == 1:
                        vus.add(dop.raw)
                        pile.append(dop.raw)
        if res and not self._coupe("V2_NO_PRODUIT16_PUISSANCE2"):
            q0 = defs.get(raw, [None])[0]
            for o in (q0.a1, q0.a2):
                v = self._valeur_constante_simple(o, defs)
                if v is not None and v > 0 and (v & (v - 1)) == 0:
                    res = False
                    break
        cache[raw] = res
        return res

    def _valeur_constante_simple(self, o, defs):
        vus = set()
        while o is not None and o.kind == OperandKind.TEMP and o.raw not in vus:
            vus.add(o.raw)
            d = defs.get(o.raw, [])
            if len(d) != 1 or d[0].op != "=":
                return None
            o = d[0].a2
        if o is None:
            return None
        if o.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW, OperandKind.IMM_LU, OperandKind.IMM_L):
            return o.index
        if o.kind != OperandKind.LOCAL:
            return None
        ecr, val = 0, None
        premier = self.cfg.blocks[0].items if self.cfg.blocks else []
        for bb in self.cfg.blocks:
            for q in bb.items:
                if not isinstance(q, Quad):
                    continue
                if q.op == "ADDR" and q.a1 is not None and q.a1.raw == o.raw:
                    return None
                if q.a1 is not None and q.a1.kind == OperandKind.LOCAL and q.a1.raw == o.raw \
                        and (q.op == "=" or (q.op.endswith("=")
                                             and q.op not in ("==", "!=", "<=", ">="))):
                    ecr += 1
                    if q.op == "=" and q.a2 is not None and q.a2.kind in (
                            OperandKind.IMM_U, OperandKind.IMM_RAW, OperandKind.IMM_LU,
                            OperandKind.IMM_L) and any(q is x for x in premier):
                        val = q.a2.index
        return val if ecr == 1 else None

    def _produit_d_octets(self, raw: str) -> bool:
        cache = getattr(self, "_cache_produits", None)
        if cache is None:
            cache = {}
            defs: dict = {}
            for bb in self.cfg.blocks:
                for q in bb.items:
                    if isinstance(q, Quad) and q.re is not None \
                            and q.re.kind == OperandKind.TEMP:
                        defs.setdefault(q.re.raw, []).append(q)
            imm = (OperandKind.IMM_U, OperandKind.IMM_LU, OperandKind.IMM_L,
                   OperandKind.IMM_RAW)
            _imm_ok = not self._coupe("V2_NO_PRODUIT_OCTET_IMM")

            def _cst_mul(o):
                v = (o.index or 0) & 0xFFFF
                return _imm_ok and o.kind in imm and 2 < v <= 0xFF and (v & (v - 1)) != 0
            _deref_ok = not self._coupe("V2_NO_PRODUIT_OCTET_DEREF")
            _lecteurs: dict = {}
            for _bbl in self.cfg.blocks:
                for _ql in _bbl.items:
                    if isinstance(_ql, Quad):
                        for _ol in (_ql.a1, _ql.a2):
                            if _ol is not None and _ol.kind == OperandKind.TEMP:
                                _lecteurs.setdefault(_ol.raw, []).append(_ql)

            def _lecture_elargie_simple(t):
                ls = _lecteurs.get(t, [])
                if len(ls) != 1 or ls[0].op != "=" or ls[0].a1 is None:
                    return False
                d = ls[0].a1
                return d.kind == OperandKind.TEMP and len(defs.get(d.raw, [])) == 1 \
                    and (self._type_size(self._op_type(d)) or 0) == 2
            for t, qs in defs.items():
                q = qs[0]
                cache[t] = (len(qs) == 1 and q.op == "*"
                            and q.a1 is not None and q.a2 is not None
                            and (q.a1.kind != OperandKind.DEREF
                                 or (_deref_ok and _cst_mul(q.a2)
                                     and self._is_byte(q.re)
                                     and _lecture_elargie_simple(t)))
                            and q.a2.kind != OperandKind.DEREF
                            and ((q.a1.kind not in imm and q.a2.kind not in imm
                                  and self._is_byte(q.a1) and self._is_byte(q.a2))
                                 or (q.a1.kind not in imm
                                     and (self._is_byte(q.a1)
                                          or (_deref_ok and q.a1.kind == OperandKind.DEREF
                                              and self._deref_value_size(q.a1) == 1))
                                     and _cst_mul(q.a2) and self._is_byte(q.re))))
            if not self._coupe("V2_NO_PRODUIT_OCTETS_NEUTRE"):
                def _zero(o):
                    return o is not None and o.kind in imm \
                        and ((o.index or 0) & 0xFFFFFFFF) == 0
                _neutres = ("^", "|") if self._coupe("V2_NO_PRODUIT_NEUTRE_ARITH") \
                    else ("^", "|", "+", "-", "<<", ">>")
                change = True
                while change:
                    change = False
                    for t, qs in defs.items():
                        q = qs[0]
                        if cache.get(t) or len(qs) != 1 or q.op not in _neutres \
                                or not self._is_byte(q.re):
                            continue
                        x = q.a1 if _zero(q.a2) else None
                        if x is not None and x.kind == OperandKind.TEMP \
                                and cache.get(x.raw):
                            cache[t] = True
                            change = True
                    if self._coupe("V2_NO_PRODUIT_OCTETS_FOIS_UN"):
                        continue
                    for t, qs in defs.items():
                        q = qs[0]
                        if cache.get(t) or len(qs) != 1 or q.op != "*" \
                                or not self._is_byte(q.re) or q.a2 is None \
                                or q.a2.kind not in imm or ((q.a2.index or 0) & 0xFFFF) != 1:
                            continue
                        if q.a1 is not None and q.a1.kind == OperandKind.TEMP \
                                and cache.get(q.a1.raw):
                            cache[t] = True
                            change = True
            self._cache_produits = cache
        return cache.get(raw, False)

    def _neutre_sur_produit(self, q: Quad) -> bool:
        if q.op not in ("+", "-", "<<", ">>", "^", "|") or q.a2 is None \
                or q.a1 is None or q.re is None \
                or q.a1.kind != OperandKind.TEMP or q.re.kind != OperandKind.TEMP \
                or q.a2.kind not in (OperandKind.IMM_U, OperandKind.IMM_LU,
                                     OperandKind.IMM_L, OperandKind.IMM_RAW) \
                or ((q.a2.index or 0) & 0xFFFFFFFF) != 0 \
                or self._coupe("V2_NO_PRODUIT_NEUTRE_ARITH") \
                or not self._produit_d_octets(q.re.raw):
            return False
        ra, rd = self.reg(q.a1), self.reg(q.re)
        if ra not in ("WA", "BC", "DE", "HL") or rd not in ("WA", "BC", "DE", "HL"):
            return False
        if ra != rd:
            self._emit(f"ld{TAB}{rd},{ra}")
        self._hl_holds = q.re.raw if rd == "HL" else None
        self._flags_reg = None
        return True

    def _chevauche_vie(self, a: str, b: str) -> bool:
        ia = self.fl.intervals.get(a)
        ib = self.fl.intervals.get(b)
        if ia is None or ib is None or a == b:
            return False
        return ib.start < ia.end and ib.end > ia.start

    def _evict_conflits_idiome(self, xreg: str, temps: set) -> None:
        low = self._XLOWS.get(xreg)
        if not low:
            return
        cibles = {xreg, low} | {b for b, x in self._SUB_TO_X.items() if x == xreg}
        ivs = [self.fl.intervals[t] for t in temps if t in self.fl.intervals]
        if not ivs:
            return
        for v, r in sorted(self.alloc.mapping.items()):
            if v in temps or r not in cibles:
                continue
            iv = self.fl.intervals.get(v)
            if iv is None:
                continue
            if not any(i.start < iv.end and i.end > iv.start for i in ivs):
                continue
            libre = self._reg_libre_sur_intervalle(v, cibles)
            if libre is not None:
                self.alloc.mapping[v] = libre
            elif not self._coupe("V2_NO_EVICT_SPILL"):
                self._spiller_intrus_idiome(v)

    def _vies_se_chevauchent(self, a: str, b: str) -> bool:
        ia = self.fl.intervals.get(a)
        ib = self.fl.intervals.get(b)
        if ia is None or ib is None:
            return False
        return ia.start < ib.end and ib.start < ia.end

    def _separer_termes_index_2d(self, quads) -> None:
        prod: dict[str, object] = {}
        for q in quads:
            if q.re is not None and q.re.kind == OperandKind.TEMP:
                prod[q.re.raw] = q
        for q in quads:
            if q.op != "+" or q.a1.kind != OperandKind.TEMP \
                    or q.a2.kind != OperandKind.TEMP:
                continue
            x1 = self._ptr_reg.get(q.a1.raw)
            x2 = self._ptr_reg.get(q.a2.raw)
            if x1 is None or x1 != x2:
                continue
            p1, p2 = prod.get(q.a1.raw), prod.get(q.a2.raw)
            if p1 is None or p2 is None or p1.op != "*" or p2.op != "*":
                continue
            ordre = {id(v): i for i, v in enumerate(quads)}
            perdant = q.a1.raw if ordre[id(p1)] < ordre[id(p2)] else q.a2.raw
            evite = (x1,) + tuple(self._param_base_reg.values())
            neuf = self._pick_idiom_xreg(
                ("XWA", "XBC", "XDE", "XHL", "XIX", "XIY", "XIZ"),
                {perdant}, evite)
            if neuf and neuf != x1:
                self._ptr_reg[perdant] = neuf
                self._evict_conflits_idiome(neuf, {perdant})

    def _separer_somme_index(self) -> None:
        if _genv("V2_NO_SEPARER_SOMME_INDEX"):
            return
        quads = [it for bb in self.cfg.blocks for it in bb.items
                 if isinstance(it, Quad)]
        defs = {}
        for i, q in enumerate(quads):
            if q.re is not None and q.re.kind == OperandKind.TEMP:
                defs.setdefault(q.re.raw, i)
            if q.op == "=" and q.a1 is not None \
                    and q.a1.kind == OperandKind.TEMP:
                defs.setdefault(q.a1.raw, i)
        deja: list = []
        _alim = not self._coupe("V2_NO_SEPARER_SOMME_ALIMENT")
        source: dict = {}
        if _alim:
            for q in quads:
                if q.re is None or q.re.kind != OperandKind.TEMP \
                        or q.a1 is None or q.a1.kind != OperandKind.TEMP:
                    continue
                if (q.op == "+" and q.a2 is not None and q.a2.kind in (
                        OperandKind.IMM_U, OperandKind.IMM_LU, OperandKind.IMM_L,
                        OperandKind.IMM_RAW)) \
                        or (q.op == "=" and q.a2 is not None
                            and q.a2.kind == OperandKind.TEMP
                            and q.a1.raw == q.re.raw):
                    src = q.a2.raw if q.op == "=" else q.a1.raw
                    if src != q.re.raw:
                        source.setdefault(q.re.raw, src)
        for q in quads:
            if q.op != "+" or q.a1 is None or q.a2 is None \
                    or q.a1.kind != OperandKind.TEMP \
                    or q.a2.kind != OperandKind.TEMP or q.a1.raw == q.a2.raw:
                continue
            ta, tb = q.a1.raw, q.a2.raw
            xa = self._ptr_reg.get(ta)
            if xa is None or xa != self._ptr_reg.get(tb) \
                    or not self._chevauche_vie(ta, tb):
                for t, autre in ((ta, tb), (tb, ta)):
                    s = source.get(t)
                    xs = self._ptr_reg.get(s) if s is not None else None
                    if xs is None or xs != self._ptr_reg.get(autre) \
                            or xs == self._ptr_reg.get(t) \
                            or not self._chevauche_vie(s, autre) \
                            or defs.get(s, 0) > defs.get(autre, 0):
                        continue
                    self._deplacer_groupe_idiome(
                        s, xs, quads, deja,
                        self._ptr_reg.get(q.re.raw) if q.re is not None else None)
                continue
            perdant = ta if defs.get(ta, 0) <= defs.get(tb, 0) else tb
            self._deplacer_groupe_idiome(
                perdant, xa, quads, deja,
                self._ptr_reg.get(q.re.raw) if q.re is not None else None)

    def _separer_chaines_imbriquees(self) -> None:
        if _genv("V2_NO_SEPARER_CHAINES_IMBRIQUEES"):
            return
        quads = [it for bb in self.cfg.blocks for it in bb.items
                 if isinstance(it, Quad)]
        pere: dict = {}

        def rac(x):
            while pere.get(x, x) != x:
                x = pere[x]
            return x
        for q in quads:
            if q.re is None or q.re.kind != OperandKind.TEMP:
                continue
            for a in (q.a1, q.a2):
                if a is not None and a.kind == OperandKind.TEMP \
                        and a.raw != q.re.raw:
                    ra, rb = rac(a.raw), rac(q.re.raw)
                    if ra != rb:
                        pere[ra] = rb
        sig: dict = {}
        for q in quads:
            if q.re is not None and q.re.kind == OperandKind.TEMP:
                sig.setdefault(q.re.raw, (q.op, q.a1.raw if q.a1 is not None
                                          else None, q.a2.raw if q.a2 is not None
                                          else None))

        def lies(t, u):
            st, su = sig.get(t), sig.get(u)
            if rac(t) == rac(u) or (st is not None and st == su):
                return True
            return st is not None and su is not None and st[0] == su[0] == "+" \
                and st[1] == su[1] and str(st[2]).startswith("#") \
                and str(su[2]).startswith("#")
        par: dict = {}
        for t, x in self._ptr_reg.items():
            iv = self.fl.intervals.get(t)
            if x and iv is not None and t.startswith("T"):
                par.setdefault(x, []).append((iv.start, iv.end, t))
        alloues: set = set()
        for t, r in self.alloc.mapping.items():
            iv = self.fl.intervals.get(t)
            if t in self._ptr_reg or iv is None or not t.startswith("T"):
                continue
            lo = self._XLOWS.get(r, self._XLOWS.get(self._SUB_TO_X.get(r, ""), r))
            x = self._X_OF.get(lo, lo)
            if x in par:
                par[x].append((iv.start, iv.end, t))
                alloues.add(t)
        deja: list = []
        for x, l in par.items():
            l.sort()
            for i, (a, b, t) in enumerate(l):
                if t in alloues:
                    for (c, d, u) in l[i + 1:]:
                        if c >= b:
                            break
                        if a < c and d <= b and u not in alloues \
                                and not lies(t, u) \
                                and self._ptr_reg.get(u) == x:
                            tete = max((e for e in l[i + 1:]
                                        if e[0] < b and e[2] not in alloues
                                        and rac(e[2]) == rac(u)
                                        and self._ptr_reg.get(e[2]) == x),
                                       default=(c, d, u))[2]
                            self._deplacer_groupe_idiome(tete, x, quads, deja)
                    continue
                if self._ptr_reg.get(t) != x:
                    continue
                for (c, d, u) in l[i + 1:]:
                    if c >= b:
                        break
                    if a < c and d <= b and not lies(t, u) \
                            and self._ptr_reg.get(u) == x:
                        if self._deplacer_groupe_idiome(t, x, quads, deja):
                            break
                        tete = max((e for e in l[i + 1:]
                                    if e[0] < b and rac(e[2]) == rac(u)
                                    and self._ptr_reg.get(e[2]) == x),
                                   default=(c, d, u))[2]
                        self._deplacer_groupe_idiome(tete, x, quads, deja)

    def _deplacer_groupe_idiome(self, perdant: str, xa: str, quads: list,
                                deja: list, autre=None) -> bool:
        bouge = {perdant}
        encore = True
        while encore:
            encore = False
            for p in quads:
                if p.re is None or p.re.raw not in bouge \
                        or p.op not in ("=", "*", "<<"):
                    continue
                src = p.a1 if p.op != "=" else p.a2
                if src is None or src.kind != OperandKind.TEMP \
                        or src.raw in bouge \
                        or self._ptr_reg.get(src.raw) != xa:
                    continue
                bouge.add(src.raw)
                encore = True
        ivs = [self.fl.intervals[t] for t in bouge if t in self.fl.intervals]
        d0 = min((i.start for i in ivs), default=0)
        d1 = max((i.end for i in ivs), default=0)
        evite = (xa, autre) \
            + tuple(x for x, a, b in deja if a < d1 and b > d0) \
            + tuple(self._param_base_reg.values()) \
            + tuple(self._xregs_tenus_pendant(bouge, set()))
        if ivs:
            occ = []
            for v, r in self.alloc.mapping.items():
                iv = self.fl.intervals.get(v)
                if v in bouge or v in self._ptr_reg or iv is None \
                        or not (iv.start < d1 and iv.end > d0):
                    continue
                lo = self._XLOWS.get(r, self._XLOWS.get(
                    self._SUB_TO_X.get(r, ""), r))
                occ.append(self._X_OF.get(lo, lo))
            evite = evite + tuple(occ)
        evite = tuple(x for x in evite if x)
        r0 = self.alloc.mapping.get(perdant, "")
        lo0 = self._XLOWS.get(r0, self._XLOWS.get(
            self._SUB_TO_X.get(r0, ""), r0))
        x0 = self._X_OF.get(lo0, lo0)
        prefs = ("XWA", "XBC", "XDE", "XHL", "XIX", "XIY", "XIZ")
        if x0 in prefs:
            prefs = (x0,) + tuple(x for x in prefs if x != x0)
        neuf = self._pick_idiom_xreg(prefs, bouge, evite,
                                     spill_si_exclu=True)
        if not neuf or neuf in evite:
            return False
        deja.append((neuf, d0, d1))
        for t in bouge:
            self._ptr_reg[t] = neuf
        self._evict_conflits_idiome(neuf, bouge)
        return True

    def _separer_index_chaines(self) -> None:
        quads = [it for bb in self.cfg.blocks for it in bb.items
                 if isinstance(it, Quad)]
        _ordre = {id(v): i for i, v in enumerate(quads)}
        _accum = []
        for q in quads:
            if q.op != "+" or q.re is None or q.a1 is None or q.a2 is None:
                continue
            xr = self._ptr_reg.get(q.re.raw)
            if xr is None or self._ptr_reg.get(q.a1.raw) != xr:
                continue
            if q.a2.kind != OperandKind.TEMP:
                continue
            xi = self._ptr_reg.get(q.a2.raw)
            if xi is None or xi == xr:
                continue
            _accum.append((q, xr, q.a2.raw))
        _deja_donnes: list = []
        for a in range(len(_accum)):
            for b in range(a + 1, len(_accum)):
                qa, xra, ia = _accum[a]
                qb, xrb, ib = _accum[b]
                if ia == ib or self._ptr_reg.get(ia) != self._ptr_reg.get(ib):
                    continue
                if not self._chevauche_vie(ia, ib):
                    continue
                perdant = ia if _ordre[id(qa)] < _ordre[id(qb)] else ib
                xa = self._ptr_reg[perdant]
                _bouge = {perdant}
                _encore = True
                while _encore:
                    _encore = False
                    for _q in quads:
                        if _q.re is None or _q.re.raw not in _bouge:
                            continue
                        if _q.op not in ("=", "*", "<<"):
                            continue
                        _src = _q.a1
                        if _src is None or _src.kind != OperandKind.TEMP:
                            continue
                        if _src.raw in _bouge or self._ptr_reg.get(_src.raw) != xa:
                            continue
                        _bouge.add(_src.raw)
                        _encore = True
                _evite = ((xa, xra, xrb) + tuple(_deja_donnes)
                          + tuple(self._param_base_reg.values()))
                _neuf = self._pick_idiom_xreg(
                    ("XWA", "XBC", "XDE", "XHL", "XIX", "XIY", "XIZ"),
                    _bouge, _evite, spill_si_exclu=True)
                if _neuf in _evite:
                    continue
                if _neuf and _neuf != xa:
                    _deja_donnes.append(_neuf)
                    for _t in _bouge:
                        self._ptr_reg[_t] = _neuf
                    self._evict_conflits_idiome(_neuf, _bouge)

    def _pick_idiom_xreg(self, prefs: tuple, group: set, deja: tuple,
                         ignorer_maillons: bool = False,
                         spill_si_exclu: bool = False) -> str:
        chevauchants = self._vregs_overlapping(group)
        occupes: set = set()
        if not _genv("V2_NO_IDIOME_PARAM_HOISTE"):
            _hoist = {getattr(self, a, None): b for a, b in (
                ("_a_param", "WA"), ("_c_param", "BC"), ("_e_param", "DE"))}
            for v in chevauchants:
                if v in _hoist and v is not None:
                    occupes.add(_hoist[v])
        for v in chevauchants:
            r = self.alloc.mapping.get(v)
            if ignorer_maillons:
                _xi = self._ptr_reg.get(v)
                if _xi is not None:
                    occupes.add(_xi)
                    occupes.add(self._XLOWS.get(_xi, _xi))
                    if r is not None and self._X_OF.get(r, r) != _xi                             and self._XLOWS.get(_xi) != r:
                        continue
            if r is None:
                continue
            occupes.add(r)
            occupes.add(self._XLOWS.get(r, r))
            _x = self._SUB_TO_X.get(r)
            if _x:
                occupes.add(self._XLOWS.get(_x, _x))
        for x in prefs:
            if x not in deja and self._XLOWS.get(x) not in occupes:
                return x
        for x in prefs:
            if x in deja:
                continue
            low = self._XLOWS.get(x)
            if not low:
                continue
            cibles = {x, low} | {b for b, xx in self._SUB_TO_X.items() if xx == x}
            occupants = [v for v in chevauchants
                         if self.alloc.mapping.get(v) in cibles]
            _places = {v: self._reg_libre_sur_intervalle(v, cibles)
                       for v in occupants}
            if all(p is not None for p in _places.values()):
                for _v, _p in _places.items():
                    self.alloc.mapping[_v] = _p
                return x
        if spill_si_exclu and prefs[0] in deja:
            _x = self._spiller_pour_idiome(prefs, deja, chevauchants)
            if _x is not None:
                return _x
            return next((x for x in prefs if x not in deja), prefs[0])
        return prefs[0]

    def _spiller_pour_idiome(self, prefs: tuple, deja: tuple,
                             chevauchants) -> str | None:
        if not getattr(self, "_spill_autorise", False):
            return None
        meilleur = None
        for x in prefs:
            if x in deja:
                continue
            low = self._XLOWS.get(x)
            if not low:
                continue
            cibles = {x, low} | {b for b, xx in self._SUB_TO_X.items()
                                 if xx == x}
            occupants = [v for v in chevauchants
                         if self.alloc.mapping.get(v) in cibles]
            if not occupants:
                continue
            if any(v in self._ptr_reg or v in self._spill_off
                   or v in self._frame_temp_off
                   or not (v and v[0] == "T") for v in occupants):
                continue
            if meilleur is None or len(occupants) < len(meilleur[1]):
                meilleur = (x, occupants)
        if meilleur is None:
            return None
        x, occupants = meilleur
        for v in occupants:
            self._spiller_vreg(v)
        return x

    def _rendre_slot_idiome(self, v: str, off) -> None:
        if off is None or v not in self._spills_idiome \
                or _genv("V2_NO_RENDRE_SLOT_IDIOME"):
            return
        if any(o == off for o in self._spill_off.values()) \
                or off + 4 != self._frame_size:
            return
        slots = getattr(self, "_slots_idiome", [])
        place = next((s for s in slots if s[0] == off), None)
        if place is None:
            return
        slots.remove(place)
        self._frame_size -= 4
        self._spills_idiome.discard(v)
        try:
            self.alloc.spilled.remove(v)
        except (AttributeError, TypeError, ValueError, KeyError):
            pass

    def _spiller_vreg(self, v: str) -> None:
        if v in self._spill_off:
            return
        sz = 4
        self._spills_idiome.add(v)
        _fl = getattr(self, "fl", None)
        iv = _fl.intervals.get(v) if _fl is not None else None
        place = None
        if iv is not None and not _genv("V2_NO_SPILL_IDIOME_PARTAGE"):
            for off, ivs in getattr(self, "_slots_idiome", ()):
                if all(iv.start > o.end or iv.end < o.start for o in ivs):
                    place = (off, ivs)
                    break
        _zm = getattr(self, "_cases_mixtes", None)
        if place is None and iv is not None and _zm is not None:
            _sl, _b, _fin = _zm
            o = _b
            while o + sz <= _fin:
                gene = next((s for s in _sl for w in s[2]
                             if not (iv.start > w.end or iv.end < w.start)
                             and o < s[0] + s[1] and s[0] < o + sz), None)
                if gene is None:
                    break
                o = max(o + 2, gene[0] + gene[1] + ((gene[0] + gene[1] - _b) & 1))
            if o + sz <= _fin:
                _ivs = [iv]
                _sl.append((o, sz, _ivs))
                place = (o, _ivs)
                iv = None
        if place is None:
            place = (self._frame_size, [])
            if not hasattr(self, "_slots_idiome"):
                self._slots_idiome = []
            self._slots_idiome.append(place)
            self._frame_size += sz
        if iv is not None:
            place[1].append(iv)
        self._spill_off[v] = place[0]
        self.alloc.mapping.pop(v, None)
        try:
            if v not in self.alloc.spilled:
                self.alloc.spilled.append(v)
        except (AttributeError, TypeError):
            pass

    def _free_xregs_for_idiom(self, prefs: tuple, group: set) -> None:
        taken = {self._XLOWS[x] for x in prefs if x in self._XLOWS}
        survivants = self._vregs_overlapping(group)
        if self._coupe("V2_NO_INTRUS_PAR_BANC"):
            def _b(r):
                return r
        else:
            def _b(r):
                r = self._SUB_TO_X.get(r) or r
                return self._XLOWS.get(r, r)
        intrus = [v for v, r in sorted(self.alloc.mapping.items())
                  if r is not None and _b(r) in taken and v not in group
                  and v in survivants]
        if not intrus:
            return
        occupes = set(self.alloc.mapping.values()) | taken

        for v in intrus:
            libre = self._reg_libre_sur_intervalle(v, taken)
            if libre is None:
                self._spiller_intrus_idiome(v)
                continue
            _r0 = self.alloc.mapping.get(v) or ""
            if _r0 in self._XLOWS and libre in self._X_OF \
                    and not self._coupe("V2_NO_INTRUS_PAR_BANC"):
                libre = self._X_OF[libre]
                if self._ptr_reg.get(v) == _r0:
                    self._ptr_reg[v] = libre
            if v in getattr(self.alloc, "promoted_params", {}) \
                    and not self._coupe("V2_NO_INTRUS_PROMU"):
                self.alloc.promoted_params[v] = libre
            self.alloc.mapping[v] = libre

    def _xreg_libre_sans_deplacer(self, groupe: set, prefs: tuple,
                                  deja: tuple, interdits=()):
        avant = dict(self.alloc.mapping)
        cand = self._pick_idiom_xreg(prefs, groupe, deja)
        if self.alloc.mapping != avant:
            self.alloc.mapping.clear()
            self.alloc.mapping.update(avant)
            return None
        if cand in deja or cand not in prefs \
                or self._XLOWS.get(cand) in interdits:
            return None
        ivs = [self.fl.intervals[t] for t in groupe if t in self.fl.intervals]
        if not ivs:
            return None
        g0 = min(i.start for i in ivs)
        g1 = max(i.end for i in ivs)
        banc = self._XLOWS.get(cand)
        for v, r in list(self.alloc.mapping.items()) + list(self._ptr_reg.items()):
            if not r or v in groupe:
                continue
            if self._XLOWS.get(self._SUB_TO_X.get(r) or r, r) != banc:
                continue
            iv = self.fl.intervals.get(v)
            if iv is not None and iv.start < g1 and g0 < iv.end:
                return None
        return cand

    def _spiller_intrus_idiome(self, v: str) -> None:
        if not getattr(self, "_cadre_ouvert", False):
            return
        if (v in self._ptr_reg or v in self._spill_off
                or v in self._frame_temp_off):
            return
        if not v or v[0] not in ("T", "I"):
            return
        if v[0] == "I":
            try:
                if int(v[1:]) in self._frame_off:
                    return
            except ValueError:
                return
        self._spiller_vreg(v)

    def _separer_adresses_simultanees(self) -> None:
        prefs = ("XBC", "XDE", "XHL", "XIX", "XIY", "XIZ", "XWA")
        for bb in self.cfg.blocks:
            for it in bb.items:
                if not isinstance(it, Quad):
                    continue
                bases = []
                for o in (it.a1, it.a2):
                    if o is not None and o.kind == OperandKind.DEREF \
                            and o.base is not None \
                            and o.base.kind in (OperandKind.TEMP,
                                                OperandKind.LOCAL):
                        bases.append(o.base.raw)
                if len(bases) != 2 or bases[0] == bases[1]:
                    continue
                x0 = self._ptr_reg.get(bases[0])
                x1 = self._ptr_reg.get(bases[1])
                if x0 is None or x0 != x1:
                    continue
                b0 = self._field_base_param.get(bases[0])
                b1 = self._field_base_param.get(bases[1])
                if b0 is not None and b0 == b1:
                    continue
                groupe = self._chaine_adresse(bases[1], x1)
                _idx_regs = set()
                for _bb2 in self.cfg.blocks:
                    for _it2 in _bb2.items:
                        if not isinstance(_it2, Quad) or _it2.op != "+":
                            continue
                        if _it2.re is None or _it2.a1 is None or _it2.a2 is None:
                            continue
                        if _it2.re.raw not in groupe or _it2.a1.raw not in groupe:
                            continue
                        if _it2.a2.kind != OperandKind.TEMP:
                            continue
                        _xi = self._ptr_reg.get(_it2.a2.raw)
                        if _xi is not None and _it2.a2.raw not in groupe:
                            _idx_regs.add(_xi)
                neuf = self._pick_idiom_xreg(prefs, groupe,
                                             (x0,) + tuple(_idx_regs),
                                             ignorer_maillons=True)
                if neuf == x0 or neuf in _idx_regs:
                    continue
                for t in groupe:
                    self._ptr_reg[t] = neuf

    def _separer_src_de_scaled_index(self) -> None:
        scaled_dests: set[str] = set()
        for ch in getattr(self, "_scaled_chains", ()):
            scaled_dests |= set(getattr(ch, "chain_temps", ()))
        if not scaled_dests:
            return
        prefs = ("XIX", "XIY", "XIZ", "XDE", "XHL", "XBC")
        occupes = set(self._param_base_reg.values())
        for t in scaled_dests:
            r = self._ptr_reg.get(t)
            if r:
                occupes.add(r)
        for bb in self.cfg.blocks:
            for it in bb.items:
                if not (isinstance(it, Quad) and it.op == "="):
                    continue
                if not (it.a1.kind == OperandKind.DEREF
                        and it.a2.kind == OperandKind.DEREF
                        and it.a1.base is not None
                        and it.a2.base is not None):
                    continue
                dst_base = it.a1.base.raw
                src_base = it.a2.base.raw
                if dst_base not in scaled_dests:
                    continue
                if self._ptr_reg.get(src_base) != "XWA":
                    continue
                groupe = self._chaine_adresse(src_base, "XWA")
                neuf = self._pick_idiom_xreg(prefs, groupe,
                                             ("XWA",) + tuple(occupes))
                if neuf and neuf != "XWA":
                    for tt in groupe:
                        self._ptr_reg[tt] = neuf
                    occupes.add(neuf)

    def _chaine_adresse(self, base: str, xreg: str) -> set:
        producteurs: dict[str, list] = {}
        for bb in self.cfg.blocks:
            for it in bb.items:
                if not (isinstance(it, Quad) and it.re is not None
                        and it.re.kind in (OperandKind.TEMP,
                                           OperandKind.LOCAL)):
                    continue
                if it.op == "=" and it.a1 is not None \
                        and it.a1.kind == OperandKind.DEREF:
                    continue
                producteurs.setdefault(it.re.raw, []).append(it)
        groupe = {base}
        pile = [base]
        while pile:
            cur = pile.pop()
            for it in producteurs.get(cur, []):
                for o in (it.a1, it.a2):
                    if o is None:
                        continue
                    r = (o.base.raw if o.kind == OperandKind.DEREF
                         and o.base is not None else o.raw)
                    if r in groupe:
                        continue
                    if self._ptr_reg.get(r) == xreg:
                        groupe.add(r)
                        pile.append(r)
        return groupe

    def _groupes_se_chevauchent(self, g1: set, g2: set) -> bool:
        if not g1 or not g2:
            return False
        b1 = [self.fl.intervals[v] for v in g1 if v in self.fl.intervals]
        b2 = [self.fl.intervals[v] for v in g2 if v in self.fl.intervals]
        if not b1 or not b2:
            return False
        a0, a1 = min(i.start for i in b1), max(i.end for i in b1)
        c0, c1 = min(i.start for i in b2), max(i.end for i in b2)
        return a0 < c1 and a1 > c0

    def _etendre_depuis_octet(self, src, xreg: str, signed: bool,
                              reg: str = None) -> None:
        _lo = self._XLOW16.get(xreg)
        if not _lo:
            return
        _octet = self._BYTE_REG.get(_lo)
        _prec = self.out[-1] if self.out else ""
        _pose_octet = bool(_octet) and _prec.startswith(
            "%sld%s%s," % (TAB, TAB, _octet))
        if _pose_octet or reg == _octet or self._operand_is_byte(src):
            if signed and self._octet_elargi(src) \
                    and not self._coupe("V2_NO_OCTET_U8_EXTZ"):
                signed = False
            self._emit("%s%s%s" % ("exts" if signed else "extz", TAB, _lo))

    def _scratch_xreg_hors_pointeurs(self, q, addr: str) -> str:
        pos = self._pos_of_item.get(id(q)) if hasattr(self, "_pos_of_item") \
            else None
        occupes = {x for x in (addr,) if x}
        for t, x in self._ptr_reg.items():
            iv = self.fl.intervals.get(t)
            if iv is None:
                continue
            if pos is None or (iv.start <= pos <= iv.end):
                occupes.add(x)
                occupes.add(self._XLOWS.get(x, x))
        for x in ("XWA", "XBC", "XDE", "XHL", "XIX", "XIY", "XIZ"):
            if x not in occupes and not any(
                    x in a for a in (addr,) if a):
                return x
        return "XWA"

    def _reg_libre_sur_intervalle(self, v: str, exclus: set) -> str | None:
        iv = self.fl.intervals.get(v)
        if iv is None:
            return None
        cands = ("DE", "HL", "IX", "IY", "IZ", "BC", "WA")
        _forbid = getattr(iv, "forbidden", set())
        if _forbid:
            cands = tuple(r for r in cands if r not in _forbid)
        if iv.crosses_call:
            cands = ("IZ", "IX", "IY")
        _reserves = {self._XLOWS.get(x, x)
                     for x in (set(self._ptr_reg.values())
                               | getattr(self, "_xregs_reserves", set()))}
        if _reserves:
            _reste = tuple(r for r in cands if r not in _reserves)
            if _reste:
                cands = _reste
        _utiles = {r for r in cands if r not in exclus}
        if not _utiles:
            return None
        _occupes: set = set()
        _norm = getattr(self, "_norm_reg_libre", None)
        if _norm is None:
            _norm = {}
        for w, rw in self.alloc.mapping.items():
            if w == v:
                continue
            n = _norm.get(rw)
            if n is None:
                n = _norm[rw] = self._XLOWS.get(
                    rw, self._XLOWS.get(self._SUB_TO_X.get(rw, ""), rw))
            if n not in _utiles or n in _occupes:
                continue
            iw = self.fl.intervals.get(w)
            if iw is not None and iw.start < iv.end and iw.end > iv.start:
                _occupes.add(n)
                if len(_occupes) == len(_utiles):
                    return None
        if not _genv("V2_NO_LIBRE_VOIT_CHAINES"):
            for w, rw in self._ptr_reg.items():
                if w == v or not rw:
                    continue
                rw = self._XLOWS.get(rw, rw)
                if rw not in _utiles or rw in _occupes:
                    continue
                iw = self.fl.intervals.get(w)
                if iw is not None and iw.start < iv.end and iw.end > iv.start:
                    _occupes.add(rw)
        for r in cands:
            if r in _utiles and r not in _occupes:
                return r
        return None

    def _composantes_addr(self, quads, addr: set) -> list[set]:
        parent: dict[str, str] = {t: t for t in addr}

        def trouve(x: str) -> str:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def unir(a: str, b: str) -> None:
            ra, rb = trouve(a), trouve(b)
            if ra != rb:
                parent[ra] = rb

        for it in quads:
            if it.re is None or it.re.kind != OperandKind.TEMP \
                    or it.re.raw not in addr:
                continue
            if it.op == "+":
                for o in (it.a1, it.a2):
                    if o.kind == OperandKind.TEMP and o.raw in addr:
                        unir(it.re.raw, o.raw)
        for it in quads:
            if it.op == "=" and it.a1.kind == OperandKind.TEMP \
                    and it.a2.kind == OperandKind.TEMP \
                    and it.a1.raw in addr and it.a2.raw in addr:
                unir(it.a1.raw, it.a2.raw)
        comps: dict[str, OrderedSet] = {}
        for t in addr:
            comps.setdefault(trouve(t), OrderedSet()).add(t)
        return list(comps.values())

    def _cote_copie_bloc(self, op) -> int | None:
        if op is None:
            return None
        if op.kind == OperandKind.DEREF and op.base is not None:
            sz = self._deref_value_size(op) or 0
            t = self._op_type(op.base)
            pointee = self.mod.ptr_types.get(
                t, t - 16 if t is not None and 17 <= t <= 25 else t)
            if sz > 4 or (sz > 0 and self._est_agregat(pointee)):
                return sz
            return None
        if op.kind in (OperandKind.LOCAL, OperandKind.PARAM):
            if op.kind == OperandKind.LOCAL and op.index not in self._frame_off:
                return None
            rt = self._resolve_type(self._op_type(op))
            sz = self._aggregate_size(rt) or 0
            if sz > 0 and (self._est_agregat(rt) or sz > 4):
                return sz
            return None
        if op.kind == OperandKind.SYMBOL and op.name:
            rt = self._resolve_type(self._op_type(op))
            sz = self._aggregate_size(rt) or 0
            if sz > 0 and (self._est_agregat(rt) or sz > 4):
                return sz
            return None
        return None

    def _ptr_regs_copie_bloc(self) -> None:
        self._copie_bloc_bases: set[str] = set()
        items_de: dict[str, list] = {}

        def _noter(o, it) -> None:
            if o is None:
                return
            if o.kind == OperandKind.TEMP:
                lst = items_de.setdefault(o.raw, [])
                if not lst or lst[-1] is not it:
                    lst.append(it)
            if o.base is not None:
                _noter(o.base, it)

        for bb in self.cfg.blocks:
            for it in bb.items:
                if isinstance(it, Quad):
                    for o in (it.a1, it.a2, it.re):
                        _noter(o, it)
                elif isinstance(it, CallArg):
                    _noter(it.arg, it)
                elif isinstance(it, Call):
                    _noter(it.result, it)
                elif isinstance(it, Branch):
                    _noter(it.cond, it)

        def _chargement_simple(it, raw: str) -> bool:
            return (isinstance(it, Quad) and it.op == "="
                    and it.a1.kind == OperandKind.TEMP and it.a1.raw == raw
                    and it.re is not None and it.re.raw == raw
                    and it.a2.kind in (OperandKind.PARAM, OperandKind.LOCAL,
                                       OperandKind.SYMBOL))

        for bb in self.cfg.blocks:
            for it in bb.items:
                if not isinstance(it, Quad) or it.op != "=":
                    continue
                d = self._cote_copie_bloc(it.a1)
                s = self._cote_copie_bloc(it.a2)
                if d is None or s is None or d != s:
                    continue
                for o, x in ((it.a1, "XIX"), (it.a2, "XIY")):
                    if o.kind != OperandKind.DEREF or o.base is None                             or o.base.kind != OperandKind.TEMP:
                        continue
                    raw = o.base.raw
                    autres = [x for x in items_de.get(raw, []) if x is not it]
                    if len(autres) != 1 or not _chargement_simple(autres[0],
                                                                  raw):
                        continue
                    if raw in getattr(self, "_indexed_addr", ()):
                        continue
                    if raw in self._sym_addr:
                        continue
                    if self._ptr_reg.get(raw) in ("XIX", "XIY"):
                        continue
                    self._ptr_reg[raw] = x
                    self._copie_bloc_bases.add(raw)

    def _assign_addr_groups(self) -> None:
        quads = [it for bb in self.cfg.blocks for it in bb.items
                 if isinstance(it, Quad)]
        addr = OrderedSet()
        for it in quads:
            if it.op == "ADDR" and it.re.kind == OperandKind.TEMP \
                    and it.re.raw not in self._sym_addr:
                addr.add(it.re.raw)
        changed = True
        while changed:
            changed = False
            for it in quads:
                if it.op == "+" and it.re is not None \
                        and it.re.kind == OperandKind.TEMP \
                        and it.re.raw not in addr \
                        and it.re.raw not in self._sym_addr:
                    if (it.a1.kind == OperandKind.TEMP and it.a1.raw in addr) \
                            or (it.a2.kind == OperandKind.TEMP
                                and it.a2.raw in addr):
                        addr.add(it.re.raw)
                        changed = True
                if it.op == "=" and it.a1.kind == OperandKind.TEMP \
                        and it.a2.kind == OperandKind.TEMP \
                        and it.a2.raw in addr and it.a1.raw not in addr:
                    addr.add(it.a1.raw)
                    changed = True
        if not addr:
            return
        index = OrderedSet()
        feeders: dict[str, list[str]] = {}
        for it in quads:
            if it.op in ("=", "*") and it.a1.kind == OperandKind.TEMP \
                    and it.a2.kind == OperandKind.TEMP:
                feeders.setdefault(it.a1.raw, []).append(it.a2.raw)
            if it.op == "*" and it.re is not None \
                    and it.re.kind == OperandKind.TEMP \
                    and it.a1.kind == OperandKind.TEMP:
                feeders.setdefault(it.re.raw, []).append(it.a1.raw)
        for it in quads:
            if it.op == "+" and it.re is not None and it.re.raw in addr:
                for o in (it.a1, it.a2):
                    if o.kind == OperandKind.TEMP and o.raw not in addr:
                        index.add(o.raw)
        stack = list(index)
        while stack:
            cur = stack.pop()
            for f in feeders.get(cur, []):
                if f not in index and f not in addr:
                    index.add(f)
                    stack.append(f)
        grp = addr | index
        bases_prises = tuple(self._param_base_reg.values())
        comps = self._composantes_addr(quads, addr)
        if len(comps) > 1:
            assignes: list[tuple] = []
            for comp in sorted(comps, key=lambda c: min(
                    (self.fl.intervals[t].start for t in c
                     if t in self.fl.intervals), default=0)):
                ivs = [self.fl.intervals[t] for t in comp
                       if t in self.fl.intervals]
                if not ivs:
                    continue
                c0 = min(i.start for i in ivs)
                c1 = max(i.end for i in ivs)
                pris = tuple(x for s, e, x in assignes if s < c1 and e > c0)
                _prefs = ("XBC", "XDE", "XHL", "XIX", "XIY")
                _repli = ("XDE", "XHL", "XIX", "XIY", "XBC")
                if not self._coupe("V2_NO_ADDR_TRAVERSE_APPEL") and any(
                        getattr(self.fl.intervals.get(t), "crosses_call", False)
                        for t in comp):
                    _prefs = _repli = ("XIX", "XIY", "XIZ")
                x = self._pick_idiom_xreg(_prefs, comp, bases_prises + pris)
                if x in pris:
                    x = next((r for r in _repli
                              if r not in pris and r not in bases_prises), x)
                self._evict_conflits_idiome(x, comp)
                for t in comp:
                    self._ptr_reg[t] = x
                assignes.append((c0, c1, x))
            x_idx = self._pick_idiom_xreg(
                ("XWA", "XDE", "XHL", "XIX", "XIY"), grp,
                tuple(x for _, _, x in assignes) + bases_prises)
            if not _genv("V2_NO_INDEX_HORS_CHAINES"):
                _tenus = self._xregs_tenus_pendant(set(index), grp)
                if x_idx in _tenus:
                    _alt = self._pick_idiom_xreg(
                        ("XWA", "XDE", "XHL", "XIX", "XIY"), grp,
                        tuple(x for _, _, x in assignes) + bases_prises
                        + tuple(_tenus))
                    if _alt not in _tenus:
                        x_idx = _alt
            if not _genv("V2_NO_INDEX_PAR_COMPOSANTE") \
                    and self._index_par_composante(quads, index, grp, x_idx,
                                                   assignes, bases_prises):
                return
            self._evict_conflits_idiome(x_idx, index)
            for t in index:
                self._ptr_reg[t] = x_idx
            return
        x_addr = self._pick_idiom_xreg(("XBC", "XDE", "XHL", "XIX", "XIY"),
                                       grp, bases_prises)
        x_idx = self._pick_idiom_xreg(("XWA", "XDE", "XHL", "XIX", "XIY"), grp,
                                      (x_addr,) + bases_prises)
        self._evict_conflits_idiome(x_addr, addr)
        self._evict_conflits_idiome(x_idx, index)
        for t in addr:
            self._ptr_reg[t] = x_addr
        for t in index:
            self._ptr_reg[t] = x_idx

    def _assign_indexed_addr_groups(self) -> None:
        self._indexed_emit: dict[int, dict] = {}
        self._indexed_skip: set[int] = set()
        self._indexed_load_emit: dict[int, dict] = {}
        self._indexed_addr: dict[str, tuple] = {}
        self._indexed_chain: dict[str, dict] = {}
        self._cidx_chains: list = []
        quads = [it for bb in self.cfg.blocks for it in bb.items
                 if isinstance(it, Quad)]
        addr_q = {it.re.raw: it for it in quads
                  if it.op == "ADDR" and it.re is not None
                  and it.re.kind == OperandKind.TEMP and it.a1.name}
        idx_load = {it.a1.raw: it for it in quads
                    if it.op == "=" and it.a1.kind == OperandKind.TEMP
                    and it.a2.kind in (OperandKind.PARAM, OperandKind.SYMBOL,
                                       OperandKind.LOCAL)}
        _ndefs: dict[str, int] = {}
        for it in quads:
            if it.re is not None and it.re.kind == OperandKind.TEMP:
                _ndefs[it.re.raw] = _ndefs.get(it.re.raw, 0) + 1
        _multi = (set() if _genv("V2_NO_INDEX_DEF_UNIQUE")
                  else {t for t, n in _ndefs.items() if n > 1})
        idx_load = {t: q for t, q in idx_load.items() if t not in _multi}
        temp_copy = {it.a1.raw: it.a2.raw for it in quads
                     if it.op == "=" and it.a1.kind == OperandKind.TEMP
                     and it.a2.kind == OperandKind.TEMP
                     and it.a1.raw not in _multi}
        for dst, src in list(temp_copy.items()):
            seen: set[str] = set()
            cur = src
            while cur in temp_copy and cur not in seen:
                seen.add(cur)
                cur = temp_copy[cur]
            if cur in idx_load:
                idx_load.setdefault(dst, idx_load[cur])
        if not self._coupe("V2_NO_INDEX_SOURCE_ECRITE"):
            _pos_q = {id(it): self._pos_of_item.get(id(it)) for bb in self.cfg.blocks
                      for it in bb.items}
            _items = [(self._pos_of_item.get(id(it)), it) for bb in self.cfg.blocks
                      for it in bb.items]
            for t, q0 in list(idx_load.items()):
                p0 = _pos_q.get(id(q0))
                iv = self.fl.intervals.get(t)
                if p0 is None or iv is None:
                    continue
                s = q0.a2
                for p, it in _items:
                    if p is None or not (p0 < p <= iv.end):
                        continue
                    if isinstance(it, Call) and s.kind == OperandKind.SYMBOL:
                        idx_load.pop(t, None)
                        break
                    if isinstance(it, Quad) and it.a1 is not None \
                            and it.a1.kind == s.kind and it.a1.raw == s.raw \
                            and (it.op in self._OPS_ECRIT_A1
                                 or it.op in ("++", "--")):
                        idx_load.pop(t, None)
                        break
        scale_def = {it.re.raw: it for it in quads
                     if it.op == "*" and it.re is not None
                     and it.re.kind == OperandKind.TEMP
                     and it.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_LU,
                                        OperandKind.IMM_RAW)
                     and it.a1.kind == OperandKind.TEMP}
        deref_of: dict[str, object] = {}
        for bb in self.cfg.blocks:
            for it in bb.items:
                if isinstance(it, Quad):
                    for o in (it.a1, it.a2):
                        if o.kind == OperandKind.DEREF and o.base is not None \
                                and o.base.kind == OperandKind.TEMP:
                            deref_of.setdefault(o.base.raw, it)
                elif isinstance(it, CallArg):
                    a = it.arg
                    if a.kind == OperandKind.DEREF and a.base is not None \
                            and a.base.kind == OperandKind.TEMP:
                        deref_of.setdefault(a.base.raw, it)
        for it in quads:
            if it.op == "+" and it.re is not None \
                    and it.re.kind == OperandKind.TEMP \
                    and it.re.raw in deref_of \
                    and it.a1.kind == OperandKind.TEMP \
                    and it.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_LU,
                                       OperandKind.IMM_RAW) \
                    and (it.a2.index & 0xFFFFFFFF) == 0:
                deref_of.setdefault(it.a1.raw, deref_of[it.re.raw])
        imm_kinds = (OperandKind.IMM_U, OperandKind.IMM_LU, OperandKind.IMM_RAW)

        def resolve_index_chain(raw: str) -> dict | None:
            seen: set[str] = set()
            cur = raw
            bias = 0
            skip: list[int] = []
            while cur not in seen:
                seen.add(cur)
                if cur in _multi:
                    return None
                ld = idx_load.get(cur)
                if ld is not None:
                    return {"load": ld, "bias": bias, "skip": skip}
                q = self._def_by_temp.get(cur)
                if q is None:
                    return None
                if q.op == "=" and q.a1.kind == OperandKind.TEMP \
                        and q.a2.kind == OperandKind.TEMP:
                    skip.append(id(q))
                    cur = q.a2.raw
                    continue
                if q.op == "+" and q.re is not None \
                        and q.re.kind == OperandKind.TEMP:
                    t_op = imm_op = None
                    for o, oth in ((q.a1, q.a2), (q.a2, q.a1)):
                        if o.kind == OperandKind.TEMP \
                                and oth.kind in imm_kinds:
                            t_op, imm_op = o, oth
                            break
                    if t_op is None and not _genv("V2_NO_INDEXE_BIAIS_DIRECT"):
                        for o, oth in ((q.a1, q.a2), (q.a2, q.a1)):
                            if o.kind in (OperandKind.PARAM, OperandKind.LOCAL,
                                          OperandKind.SYMBOL) \
                                    and oth.kind in imm_kinds \
                                    and 0 <= (oth.index or 0) <= 0xFF:
                                skip.append(id(q))
                                return {"load": Quad("=", q.re, o, q.re),
                                        "bias": (bias + oth.index) & 0xFF,
                                        "skip": skip, "direct": q}
                    if t_op is None or imm_op is None:
                        return None
                    imm_v = imm_op.index
                    if imm_v < 0 or imm_v > 0xFF:
                        return None
                    skip.append(id(q))
                    bias = (bias + imm_v) & 0xFF
                    cur = t_op.raw
                    continue
                return None
            return None

        for plus in quads:
            if plus.op != "+" or plus.re is None \
                    or plus.re.kind != OperandKind.TEMP:
                continue
            base_op = idx_op = None
            for o, oth in ((plus.a1, plus.a2), (plus.a2, plus.a1)):
                if o.kind == OperandKind.TEMP and o.raw in addr_q:
                    base_op, idx_op = o, oth
                    break
            if base_op is None or idx_op is None \
                    or idx_op.kind != OperandKind.TEMP:
                continue
            tptr = plus.re.raw
            scale = 1
            scale_signed = False
            cur = idx_op.raw
            sc = scale_def.get(cur)
            if sc is not None:
                scale = sc.a2.index
                scale_signed = self._signed_op(sc.re)
                cur = sc.a1.raw
            idx_info = resolve_index_chain(cur)
            if idx_info is None:
                continue
            ld = idx_info["load"]
            src = ld.a2
            if self._op_type(src) not in (2, 3):
                continue
            if idx_info.get("direct") is not None:
                _ib = next((k for k, it in enumerate(quads)
                            if it is idx_info["direct"]), None)
                _ia = next((k for k, it in enumerate(quads) if it is plus), None)
                _dqk = deref_of.get(tptr)
                _id = next((k for k, it in enumerate(quads) if it is _dqk), _ia)
                if _ib is None or _ia is None or any(
                        src.raw in (it.a1.raw, it.re.raw if it.re is not None else None)
                        and it.op not in ("==", "!=", "<", ">", "<=", ">=")
                        for it in quads[_ib + 1:max(_ia, _id or _ia) + 1]):
                    continue
            dq = deref_of.get(tptr)
            if dq is None:
                continue
            if not self._coupe("V2_NO_INDEXE_SANS_APPEL"):
                _pp = self._pos_of_item.get(id(plus))
                _pd = self._pos_of_item.get(id(dq))
                if _pp is not None and _pd is not None and any(
                        isinstance(it, Call)
                        and _pp < (self._pos_of_item.get(id(it)) or -1) < _pd
                        for bb in self.cfg.blocks for it in bb.items):
                    continue
            _bases_tp = {tptr}
            if not self._coupe("V2_NO_STORE_ALIAS_ZERO"):
                _bases_tp |= {it.re.raw for it in quads
                              if it.op == "+" and it.re is not None
                              and it.a1.kind == OperandKind.TEMP
                              and it.a1.raw == tptr
                              and it.a2.kind in imm_kinds
                              and (it.a2.index & 0xFFFFFFFF) == 0}
            is_store = (isinstance(dq, Quad) and dq.op == "="
                        and dq.a1.kind == OperandKind.DEREF
                        and dq.a1.base is not None and dq.a1.base.raw in _bases_tp)
            if is_store and dq.a1.base.raw != tptr:
                continue
            store_sz = self._deref_value_size(dq.a1) if is_store else None
            if (is_store and isinstance(dq, Quad)
                    and dq.a2.kind == OperandKind.DEREF
                    and (store_sz or 0) <= 4
                    and not _genv("V2_NO_INDEXE_M2M_GENERIQUE")):
                _ip = next((k for k, it in enumerate(quads) if it is plus), None)
                _iq = next((k for k, it in enumerate(quads) if it is dq), None)
                if _ip is not None and _iq is not None and _iq - _ip > 1:
                    continue
            if (isinstance(dq, Quad) and dq.op == "="
                    and dq.a1.kind == OperandKind.DEREF
                    and dq.a2.kind == OperandKind.DEREF
                    and dq.a2.base is not None and dq.a2.base.raw == tptr
                    and dq.a1.base is not None and dq.a1.base.raw != tptr
                    and (self._deref_value_size(dq.a1) or 0) <= 4
                    and not _genv("V2_NO_INDEXE_M2M_GENERIQUE")):
                continue
            store_var = is_store and (dq.a2.kind not in imm_kinds
                                      or store_sz == 4)
            base_xreg, idx_reg = ("XDE", "BC") if store_var else ("XBC", "WA")
            chain = {
                "src": src, "sym": addr_q[base_op.raw].a1.name,
                "base_op": addr_q[base_op.raw].a1,
                "scale": scale, "scale_signed": scale_signed,
                "base_xreg": base_xreg, "idx_reg": idx_reg,
                "idx_bias": idx_info["bias"],
            }
            if store_var and dq.a2.kind == OperandKind.TEMP \
                    and self._type_size(self._op_type(dq.a2)) == 4:
                val_src = None
                for q2 in quads:
                    if q2.op == "=" and q2.a1.kind == OperandKind.TEMP \
                            and q2.a1.raw == dq.a2.raw \
                            and q2.a2.kind in (OperandKind.PARAM,
                                               OperandKind.SYMBOL):
                        val_src = q2.a2
                        self._indexed_skip.add(id(q2))
                        break
                if val_src is not None:
                    chain["base_xreg"], chain["idx_reg"] = "XBC", "WA"
                    chain["store32_val"] = val_src
                    self._indexed_skip.add(id(dq))
                    base_xreg = "XBC"
            chain.setdefault("val_reg", "XDE")
            chain["tptr"] = tptr
            chain["dq_id"] = id(dq)
            if self._c_index:
                shift = {"XBC": "XDE", "XDE": "XHL", "BC": "DE"}
                chain["_unshifted"] = (chain["base_xreg"], chain["idx_reg"],
                                       chain["val_reg"])
                chain["base_xreg"] = shift.get(chain["base_xreg"],
                                               chain["base_xreg"])
                chain["idx_reg"] = shift.get(chain["idx_reg"], chain["idx_reg"])
                chain["val_reg"] = shift.get(chain["val_reg"], chain["val_reg"])
                chain["_src_is_c"] = (src.kind == OperandKind.PARAM
                                      and src.raw == self._c_param)
                base_xreg = chain["base_xreg"]
                self._cidx_chains.append((id(plus), chain))
            self._indexed_emit[id(plus)] = chain
            self._indexed_skip.add(id(addr_q[base_op.raw]))
            self._indexed_skip.add(id(ld))
            for qid in idx_info["skip"]:
                self._indexed_skip.add(qid)
            if ld.a2.kind == OperandKind.SYMBOL:
                sym_name = ld.a2.name
                idx_ld_pos = next((k for k, it in enumerate(quads)
                                    if it is ld), None)
                plus_pos = next((k for k, it in enumerate(quads)
                                  if it is plus), None)
                if idx_ld_pos is not None and plus_pos is not None:
                    has_side_effect = False
                    for k in range(idx_ld_pos + 1, plus_pos):
                        it_k = quads[k]
                        if it_k.a1.kind == OperandKind.SYMBOL \
                                and it_k.a1.name == sym_name:
                            has_side_effect = True
                            break
                    if has_side_effect:
                        chain["pre_emit_load"] = True
                        self._indexed_skip.discard(id(ld))
                        self._indexed_load_emit[id(ld)] = chain
            if sc is not None:
                self._indexed_skip.add(id(sc))
            self._ptr_reg[tptr] = base_xreg
            self._indexed_addr[tptr] = (chain["base_xreg"], chain["idx_reg"])
            self._indexed_chain[tptr] = chain
            _deux_ops = ("=", "==", "!=", "<", "<=", ">", ">=", "+", "-", "*",
                         "/", "%", "&", "|", "^", "<<", ">>")
            _plus = not self._coupe("V2_NO_FOLD_IDX_DEUX_DEREF")
            for _bb in self.cfg.blocks:
                for _it in _bb.items:
                    if not (isinstance(_it, Quad)
                            and (_it.op == "=" or (_plus and _it.op in _deux_ops))
                            and _it.a1.kind == OperandKind.DEREF
                            and _it.a2.kind == OperandKind.DEREF
                            and _it.a1.base is not None
                            and _it.a2.base is not None
                            and tptr in (_it.a1.base.raw, _it.a2.base.raw)):
                        continue
                    if _it.op != "=":
                        chain["fold_idx"] = True
                        continue
                    _sz = self._aggregate_size(self._op_type(_it.re)) or 0
                    if _sz > 4:
                        chain["fold_idx"] = True
        if self._cidx_chains:
            _, last = self._cidx_chains[-1]
            b, i, v = last["_unshifted"]
            last["base_xreg"], last["idx_reg"], last["val_reg"] = b, i, v
            last["c_index_last"] = True
            self._ptr_reg[last["tptr"]] = b
            self._indexed_addr[last["tptr"]] = (b, i)
        for it in quads:
            if it.op == "+" and it.re is not None \
                    and it.re.kind == OperandKind.TEMP \
                    and it.a1.kind == OperandKind.TEMP \
                    and it.a1.raw in self._indexed_addr \
                    and it.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_LU,
                                       OperandKind.IMM_RAW) \
                    and (it.a2.index & 0xFFFFFFFF) == 0:
                self._indexed_addr.setdefault(
                    it.re.raw, self._indexed_addr[it.a1.raw])
                self._indexed_skip.add(id(it))

    def _racine_ptr(self, t: str | None) -> str | None:
        seen: set[str] = set()
        cur = t
        src = getattr(self, "_ptr_copy_src", {})
        while cur in src and cur not in seen:
            seen.add(cur)
            cur = src[cur]
        return cur

    def _separer_indexed_simultanes(self) -> None:
        self._pop_apres = getattr(self, "_pop_apres", {})
        if not self._indexed_addr:
            return
        cands = ("XIX", "XIY", "XIZ", "XHL")

        def _reloger(tv: str, pris: set) -> None:
            neuf = next((x for x in cands
                         if self._XLOWS.get(x) not in pris), None)
            if neuf is None:
                return
            _, idx = self._indexed_addr[tv]
            self._indexed_addr[tv] = (neuf, idx)
            self._ptr_reg[tv] = neuf
            ch = self._indexed_chain.get(tv)
            if ch is not None:
                ch["base_xreg"] = neuf

        for tv, (bx, ix) in list(self._indexed_addr.items()):
            lo = self._XLOWS.get(bx)
            _nx = ((lambda r: r) if _genv("V2_NO_BASE_HORS_VIVANT_X")
                   else (lambda r: self._XLOWS.get(r, r)))
            intrus = {v for v in self._vregs_overlapping({tv})
                      if _nx(self.alloc.mapping.get(v)) == lo}
            autres = set()
            if not _genv("V2_NO_BASE_HORS_INDEX_VIVANT"):
                for tv2, (bx2, ix2) in self._indexed_addr.items():
                    if tv2 == tv or not self._chevauche_vie(tv, tv2):
                        continue
                    for r2 in (ix2, self._XLOWS.get(bx2, bx2)):
                        if r2:
                            autres.add(self._XLOWS.get(r2, r2))
                if lo in autres:
                    intrus.add(f"<index d'une chaîne vivante ({lo})>")
            if ix and not _genv("V2_NO_BASE_HORS_INDEX_VIVANT"):
                ixl = self._XLOWS.get(ix, ix)
                ivt = self.fl.intervals.get(tv)
                ch = self._indexed_chain.get(tv)
                if ivt is not None and ch is not None and not ch.get("fold_idx"):
                    for v, r in self.alloc.mapping.items():
                        rr = self._XLOWS.get(r, self._XLOWS.get(
                            self._SUB_TO_X.get(r, ""), r))
                        iv = self.fl.intervals.get(v)
                        if v != tv and rr == ixl and iv is not None \
                                and ivt.start < iv.start < ivt.end:
                            ch["fold_idx"] = True
                            break
            if not intrus:
                continue
            pris = {ix, lo} | autres
            for v in self._vregs_overlapping({tv}):
                r = self.alloc.mapping.get(v)
                if r:
                    pris.add(self._XLOWS.get(r, r))
            _reloger(tv, pris)
            if self._indexed_addr[tv][0] == bx                     and not _genv("V2_NO_BASE_INDEXEE_PUSH"):
                ch = self._indexed_chain.get(tv)
                if ch is not None and ch.get("dq_id") is not None:
                    ch["sauve_base"] = bx
                    self._pop_apres[ch["dq_id"]] = bx

        for bb in self.cfg.blocks:
            for q in bb.items:
                if not isinstance(q, Quad):
                    continue
                ts = [o.base.raw for o in (q.a1, q.a2)
                      if o.kind == OperandKind.DEREF and o.base is not None
                      and o.base.raw in self._indexed_addr]
                if len(ts) < 2 or ts[0] == ts[1]:
                    continue
                t0, t1 = ts[0], ts[1]
                b0, i0 = self._indexed_addr[t0]
                b1, i1 = self._indexed_addr[t1]
                for tv, bv, other_idx in ((t1, b1, i0), (t0, b0, i1)):
                    if self._XLOWS.get(bv) != other_idx:
                        continue
                    pris = {i0, i1, self._XLOWS.get(b0), self._XLOWS.get(b1)}
                    for v in self._vregs_overlapping({t0, t1}):
                        r = self.alloc.mapping.get(v)
                        if r:
                            pris.add(self._XLOWS.get(r, r))
                    _reloger(tv, pris)
                    break

        if self._coupe("V2_NO_BASE_INDEXEE_VS_PTR"):
            return
        for bb in self.cfg.blocks:
            for q in bb.items:
                if not isinstance(q, Quad):
                    continue
                ds = [o.base.raw for o in (q.a1, q.a2)
                      if o.kind == OperandKind.DEREF and o.base is not None]
                if len(ds) < 2 or ds[0] == ds[1]:
                    continue
                for tv, autre in ((ds[0], ds[1]), (ds[1], ds[0])):
                    if tv not in self._indexed_addr or autre in self._indexed_addr:
                        continue
                    bx, ix = self._indexed_addr[tv]
                    px = self._ptr_reg.get(autre)
                    if px is None or self._XLOWS.get(px) != self._XLOWS.get(bx):
                        continue
                    pris = {ix, self._XLOWS.get(bx)}
                    for v in self._vregs_overlapping({tv, autre}):
                        for r in (self.alloc.mapping.get(v), self._ptr_reg.get(v)):
                            if r:
                                pris.add(self._XLOWS.get(r, r))
                    for v, r in self.alloc.mapping.items():
                        if v.startswith("I") and r:
                            pris.add(self._banque_r16(r) or r)
                    _reloger(tv, pris)

    def _emit_indexed_load_only(self, ch: dict) -> None:
        src = ch["src"]
        byte_src = self._op_type(src) in (2, 3)
        idx_reg = ch["idx_reg"]
        if idx_reg == "WA":
            if byte_src:
                self._load_src_into("A", src)
            else:
                self._load_src_into("WA", src)
        else:
            idx_b = self._BYTE_REG[idx_reg]
            if byte_src:
                self._load_src_into("A", src)
            else:
                self._load_src_into(idx_reg, src)

    def _emit_add_bias(self, reg: str, v: int) -> None:
        if 1 <= v <= 8:
            self._emit(f"inc{TAB}0x{v:x},{reg}")
        else:
            self._emit(f"add{TAB}{reg},0x{v:x}")

    def _indice_wa_en_attente(self, ch: dict, q) -> bool:
        if self._coupe("V2_NO_INDICE_WA_EN_ATTENTE"):
            return False
        pos = self._pos_of_item.get(id(q))
        if pos is None:
            return False
        mien = ch.get("tptr")
        for tv, v in self._indexed_addr.items():
            if tv == mien or not v or v[1] != "WA":
                continue
            iv = self.fl.intervals.get(tv)
            if iv is not None and iv.start < pos <= iv.end:
                return True
        return False

    def _alias_zero(self, tp) -> set:
        if tp is None or self._coupe("V2_NO_ALIAS_ZERO_DEMENAGE"):
            return set()
        cache = self.__dict__.setdefault("_alias_zero_cache", {})
        if tp in cache:
            return cache[tp]
        _imm = (OperandKind.IMM_U, OperandKind.IMM_RAW, OperandKind.IMM_LU, OperandKind.IMM_L)
        fils = {}
        for bb in self.cfg.blocks:
            for it in bb.items:
                if isinstance(it, Quad) and it.op == "+" and it.a1 is not None                         and it.a2 is not None and it.a2.kind in _imm                         and (it.a2.index or 0) == 0 and it.re is not None:
                    fils.setdefault(it.a1.raw, []).append(it.re.raw)
        vus, pile = set(), [tp]
        while pile:
            x = pile.pop()
            for y in fils.get(x, ()):
                if y not in vus:
                    vus.add(y)
                    pile.append(y)
        cache[tp] = vus
        return vus

    def _emit_indexed_addr(self, ch: dict, q=None) -> None:
        src, sym = ch["src"], ch["sym"]
        idx_reg, base_xreg, scale = ch["idx_reg"], ch["base_xreg"], ch["scale"]
        if ch.get("sauve_base") and not ch.get("_pousse"):
            self._emit(f"push{TAB}{ch['sauve_base']}")
            self._arg_depth += 4
            ch["_pousse"] = True
        byte_src = self._op_type(src) in (2, 3)
        ext = "exts" if self._signed_op(src) else "extz"
        pre_loaded = ch.get("pre_emit_load", False)

        scale_signed = ch.get("scale_signed", False)

        def scale_reg(reg: str) -> None:
            if scale == 2:
                self._emit(f"add{TAB}{reg},{reg}")
            elif scale > 1 and (scale & (scale - 1)) == 0:
                self._emit(f"sla{TAB}0x{scale.bit_length() - 1:x},{reg}")
            elif scale > 1:
                mnem = "muls" if scale_signed else "mul"
                self._emit(f"{mnem}{TAB}X{reg},0x{scale:x}")

        _wa_vivant = (idx_reg == "WA" and not pre_loaded and q is not None
                      and not _genv("V2_NO_INDEX_L_LIBRE")
                      and (self._r16_habite("WA", q)
                           or self._indice_wa_en_attente(ch, q)))
        if _wa_vivant:
            _base16 = self._XLOW16.get(base_xreg)
            for _w in ("DE", "HL", "BC", "IX", "IY", "IZ"):
                if _w == _base16 or self._r16_habite(_w, q):
                    continue
                _ancien = self._indexed_addr.get(ch.get("tptr"))
                _neuf = (base_xreg, _w)
                for _k, _v in list(self._indexed_addr.items()):
                    if _v is _ancien or _k in self._alias_zero(ch.get("tptr")):
                        self._indexed_addr[_k] = _neuf
                ch["idx_reg"] = idx_reg = _w
                break
            else:
                _pos = self._pos_of_item.get(id(q))
                _lies = {o.raw for o in (q.a1, q.a2, getattr(q, "re", None)) if o is not None}
                _wa_vreg = _pos is not None and any(
                    r and v not in _lies and self._banque_r16(r) == "WA"
                    and (lambda iv: iv is not None and iv.start <= _pos <= iv.end)(
                        self.fl.intervals.get(v))
                    for v, r in list(self.alloc.mapping.items()) + list(self._ptr_reg.items()))
                if not _wa_vreg \
                        and not self._coupe("V2_NO_REPLI_INDICE_EN_ATTENTE"):
                    _mien = ch.get("tptr")
                    for _tv, _v in list(self._indexed_addr.items()):
                        if _tv == _mien or not _v or _v[1] != "WA" or _pos is None:
                            continue
                        _iv = self.fl.intervals.get(_tv)
                        if _iv is None or not (_iv.start < _pos <= _iv.end):
                            continue
                        _bx = _v[0]
                        self._emit(f"lda{TAB}{_bx},{_bx}+WA")
                        for _k, _vv in list(self._indexed_addr.items()):
                            if _vv == _v:
                                self._indexed_addr[_k] = (_bx, None)
                        self._loaded_base.pop(_bx, None)
        _cle_wa = None
        _reuse = None
        if idx_reg == "WA" and not pre_loaded \
                and not self._coupe("V2_NO_INDEX_WA_CACHE"):
            _rs = self.reg(src) if src.kind in (OperandKind.TEMP,
                                                OperandKind.LOCAL) else None
            _bs = self._banc_x(_rs) if _rs else None
            if _bs and _bs != "XWA":
                _cle_wa = (src.raw, ext, ch.get("idx_bias") or 0, _bs)
                _c = getattr(self, "_wa_index", None)
                _bid = getattr(self, "_cur_emitting_bid", None)
                _meme_flot = _c is not None and (_c[3] == _bid or (
                    _bid is not None and list(getattr(
                        next((b for b in self.cfg.blocks if b.bid == _bid), None),
                        "pred", ()) or ()) == [_c[3]]))
                if _c and _c[0] == _cle_wa and _meme_flot \
                        and _c[2] == self._x_ecrit.get("XWA", 0) \
                        and self._x_ecrit.get(_bs, 0) <= _c[2]:
                    _reuse = _c[1]
        if idx_reg == "WA" and _reuse is not None and (_reuse == scale or _reuse == 1):
            if _reuse != scale:
                scale_reg("WA")
            self._wa_index = (_cle_wa, scale, self._x_ecrit.get("XWA", 0),
                              getattr(self, "_cur_emitting_bid", None))
        elif idx_reg == "WA":
            if not pre_loaded:
                if byte_src:
                    self._load_src_into("A", src)
                    if ch.get("idx_bias"):
                        self._emit(
                            f"add{TAB}A,0x{ch['idx_bias'] & 0xFF:x}")
                    self._emit(f"{ext}{TAB}WA")
                else:
                    self._load_src_into("WA", src)
                    if ch.get("idx_bias"):
                        self._emit(
                            f"add{TAB}WA,0x{ch['idx_bias'] & 0xFFFF:x}")
            else:
                if byte_src:
                    if ch.get("idx_bias"):
                        self._emit(
                            f"add{TAB}A,0x{ch['idx_bias'] & 0xFF:x}")
                    self._emit(f"{ext}{TAB}WA")
            scale_reg("WA")
            if _cle_wa is not None:
                self._wa_index = (_cle_wa, scale, self._x_ecrit.get("XWA", 0),
                                  getattr(self, "_cur_emitting_bid", None))
        else:
            if q is not None and not _genv("V2_NO_INDEX_S_LIBRE") \
                    and not ch.get("_src_is_c") and not ch.get("c_index_last") \
                    and idx_reg in ("BC", "DE", "HL") \
                    and self._r16_habite(idx_reg, q):
                _base16 = self._XLOW16.get(base_xreg)
                for _w in ("BC", "DE", "HL"):
                    if _w in (idx_reg, _base16) or self._r16_habite(_w, q):
                        continue
                    _ancien = self._indexed_addr.get(ch.get("tptr"))
                    _neuf = (base_xreg, _w)
                    for _k, _v in list(self._indexed_addr.items()):
                        if _v is _ancien or _k in self._alias_zero(ch.get("tptr")):
                            self._indexed_addr[_k] = _neuf
                    ch["idx_reg"] = idx_reg = _w
                    break
            idx_b = self._BYTE_REG[idx_reg]
            _bias = (0 if _genv("V2_NO_IDX_BIAS_HORS_WA")
                     else (ch.get("idx_bias") or 0))
            if scale > 1 and _wa_vivant:
                if byte_src:
                    self._load_src_into(idx_b, src)
                    if _bias:
                        self._emit_add_bias(idx_b, _bias & 0xFF)
                    self._emit(f"{ext}{TAB}{idx_reg}")
                else:
                    self._load_src_into(idx_reg, src)
                    if _bias:
                        self._emit_add_bias(idx_reg, _bias & 0xFFFF)
                scale_reg(idx_reg)
            elif scale > 1:
                if byte_src:
                    self._load_src_into("A", src)
                    if _bias:
                        self._emit_add_bias("A", _bias & 0xFF)
                    self._emit(f"{ext}{TAB}WA")
                else:
                    self._load_src_into("WA", src)
                    if _bias:
                        self._emit_add_bias("WA", _bias & 0xFFFF)
                self._emit(f"ld{TAB}{idx_reg},WA")
                scale_reg(idx_reg)
            elif ch.get("c_index_last") and ch.get("_src_is_c") \
                    and idx_b == "C":
                self._emit(f"{ext}{TAB}{idx_reg}")
            else:
                if byte_src and q is not None and idx_b != "A"                         and not _genv("V2_NO_INDEX_OCTET_HORS_A")                         and (self._r16_habite("WA", q)
                             or self._indice_wa_en_attente(ch, q)):
                    self._load_src_into(idx_b, src)
                    if _bias:
                        self._emit_add_bias(idx_b, _bias & 0xFF)
                    self._emit(f"{ext}{TAB}{idx_reg}")
                elif byte_src:
                    self._load_src_into("A", src)
                    if _bias:
                        self._emit_add_bias("A", _bias & 0xFF)
                    self._emit(f"ld{TAB}{idx_b},A")
                    self._emit(f"{ext}{TAB}{idx_reg}")
                else:
                    self._load_src_into(idx_reg, src)
                    if _bias:
                        self._emit_add_bias(idx_reg, _bias & 0xFFFF)
        if sym is not None and q is not None \
                and not self._coupe("V2_NO_BASE_S_LIBRE") \
                and self._XLOW16.get(base_xreg) \
                and self._r16_habite(self._XLOW16[base_xreg], q):
            for _x in ("XBC", "XDE", "XHL", "XIY", "XIZ", "XIX"):
                _l = self._XLOW16[_x]
                if _x == base_xreg or _l == idx_reg or self._r16_habite(_l, q):
                    continue
                if _l in ("IX", "IY", "IZ") and not self._ixyz_libre(_l):
                    continue
                _ancien = self._indexed_addr.get(ch.get("tptr"))
                _neuf = (_x, idx_reg)
                for _k, _v in list(self._indexed_addr.items()):
                    if _v is _ancien or _k in self._alias_zero(ch.get("tptr")):
                        self._indexed_addr[_k] = _neuf
                ch["base_xreg"] = base_xreg = _x
                break
            else:
                _xi = self._X_OF.get(idx_reg)
                if _xi and _xi != base_xreg and "store32_val" not in ch \
                        and not ch.get("fold_idx"):
                    _ancien = self._indexed_addr.get(ch.get("tptr"))
                    for _k, _v in list(self._indexed_addr.items()):
                        if _v is _ancien or _k in self._alias_zero(ch.get("tptr")):
                            self._indexed_addr[_k] = (_xi, None)
                    self._emit(f"{'exts' if ch.get('scale_signed') else 'extz'}"
                               f"{TAB}{_xi}")
                    self._emit(f"add{TAB}{_xi},{sym}")
                    ch["base_xreg"] = _xi
                    sym = None
                    self._loaded_base.pop(_xi, None)
                    return
        if sym is not None:
            self._emit(f"lda{TAB}{base_xreg},{sym}")
        else:
            base_op = ch.get("base_op")
            if base_op is not None and base_op.kind == OperandKind.DEREF \
                    and base_op.base is not None:
                self._load_u32_into(base_xreg, base_op.base)
            else:
                raise SelectError(f"indexed base non gérée: "
                                  f"{base_op.raw if base_op else None}")
        if "store32_val" in ch:
            vr = ch.get("val_reg", "XDE")
            self._load_u32_into(vr, ch["store32_val"])
            self._emit(f"ld{TAB}({base_xreg}+{idx_reg}),{vr}")
        elif ch.get("fold_idx"):
            self._emit(f"lda{TAB}{base_xreg},{base_xreg}+{idx_reg}")
            tp = ch.get("tptr")
            if tp is not None:
                _ancien = self._indexed_addr.get(tp)
                if _ancien is not None and not self._coupe("V2_NO_REPLI_ALIAS"):
                    for _k, _v in list(self._indexed_addr.items()):
                        if _v is _ancien or _k in self._alias_zero(ch.get("tptr")):
                            self._indexed_addr[_k] = (base_xreg, None)
                self._indexed_addr[tp] = (base_xreg, None)
            self._loaded_base[base_xreg] = tp
        self._flags_reg = None

    def _assign_scaled_addr_groups(self) -> None:
        self._scaled_chains = [
            ch for ch in find_scaled_addr_chains(self.cfg)
            if ch.base_param.kind == OperandKind.PARAM
            or self._type_size(self._op_type(ch.base_param)) == 4]
        self._scaled_emit: dict[int, object] = {}
        self._scaled_skip: set[int] = set()
        groupe: set = set()
        for ch in self._scaled_chains:
            groupe |= set(ch.chain_temps) | set(ch.field_temps)
        prefs = (("XHL", "XBC", "XDE", "XIX", "XIY", "XIZ")
                 if getattr(self, "_iz_holds_byte", False)
                 else ("XBC", "XHL", "XDE", "XIX", "XIY", "XIZ"))
        bases_prises = tuple(self._param_base_reg.values()) + tuple(
            x for ch in self._scaled_chains
            if ch.base_param.kind == OperandKind.LOCAL
            for x in (self._ptr_reg.get(ch.base_param.raw)
                      or self.alloc.reg(ch.base_param.raw) or "",)
            if x.startswith("X"))
        if _genv("V2_PTRGUARD", "1") != "0":
            _x_de = {v: k for k, v in self._XLOWS.items()}
            bases_prises += tuple(
                _x_de.get(x, x) if not (x or "").startswith("X") else x
                for k, x in list(self._ptr_reg.items())
                            + list(self.alloc.mapping.items())
                if k.startswith("I") and x
                and any(self._vies_se_chevauchent(k, t) for t in groupe))

        ptr_xreg = (self._pick_idiom_xreg(prefs, groupe, bases_prises)
                    if self._scaled_chains else prefs[0])
        if self._scaled_chains:
            chevauchants = self._vregs_overlapping(groupe)

            def n_intrus(x: str) -> int:
                r = self._XLOWS.get(x)
                return sum(1 for v in chevauchants
                           if self.alloc.mapping.get(v) == r)
            if n_intrus(ptr_xreg):
                libres = [x for x in prefs if x not in bases_prises] or list(prefs)
                ptr_xreg = min(libres, key=lambda x: (n_intrus(x),
                                                      libres.index(x)))
            if _genv("V2_PTRGUARD", "1") != "0" \
                    and ptr_xreg in bases_prises:
                _ivs = [self.fl.intervals[t] for t in groupe
                        if t in self.fl.intervals]

                def n_precis(x: str) -> int:
                    low = self._XLOWS.get(x)
                    cibles = {x, low} | {b for b, xx in self._SUB_TO_X.items()
                                         if xx == x}
                    n = 0
                    for v, r in self.alloc.mapping.items():
                        if v in groupe or r not in cibles:
                            continue
                        iv = self.fl.intervals.get(v)
                        if iv is not None and any(i.start < iv.end
                                                  and i.end > iv.start
                                                  for i in _ivs):
                            n += 1
                    return n
                libres = [x for x in prefs if x not in bases_prises]
                if libres:
                    ptr_xreg = min(libres, key=lambda x: (n_precis(x),
                                                          libres.index(x)))
        if self._scaled_chains:
            self._free_xregs_for_idiom((ptr_xreg,), groupe)
        self._scaled_xreg = ptr_xreg
        self._scaled_xreg_of: dict[int, str] = {}
        pris_chaines: set[str] = set()
        for ch in self._scaled_chains:
            xr = ptr_xreg
            if ch.ptr_local is not None and ch.ptr_local == ch.base_param.raw:
                cand = (self._ptr_reg.get(ch.ptr_local)
                        or self.alloc.reg(ch.ptr_local))
                if cand == "XWA":
                    _occ = set(pris_chaines) | set(bases_prises) | {
                        x2 for k2, x2 in self._ptr_reg.items()
                        if k2 != ch.ptr_local and (x2 or "").startswith("X")}
                    _neuf = next((x for x in ("XHL", "XDE", "XBC",
                                              "XIX", "XIY", "XIZ")
                                  if x not in _occ), None)
                    if _neuf is not None:
                        cand = _neuf
                        pris_chaines.add(_neuf)
                if cand and cand.startswith("X"):
                    xr = cand
                self._scaled_xreg_of[id(ch)] = xr
                self._scaled_emit[id(ch.base_add)] = ch
                self._scaled_skip |= ch.skip
                for t in ch.chain_temps:
                    self._ptr_reg[t] = xr
                for t in ch.field_temps:
                    self._ptr_reg[t] = xr
                self._ptr_reg[ch.ptr_local] = xr
                continue
            if ch.base_param.kind == OperandKind.LOCAL \
                    and ch.ptr_local is not None:
                cand = (self._ptr_reg.get(ch.ptr_local)
                        or self.alloc.reg(ch.ptr_local))
                base_x = (self._ptr_reg.get(ch.base_param.raw)
                          or self.alloc.reg(ch.base_param.raw))
                iv = self.fl.intervals.get(ch.ptr_local)
                if iv is not None and iv.crosses_call \
                        and not (cand or "").startswith(("XIX", "XIY", "XIZ")):
                    cand = next(
                        (x for x in ("XIX", "XIY", "XIZ")
                         if x != base_x and x not in pris_chaines
                         and x not in bases_prises), cand)
                if cand and cand.startswith("X") and cand != base_x:
                    xr = cand
                    pris_chaines.add(xr)
            self._scaled_xreg_of[id(ch)] = xr
            self._scaled_emit[id(ch.base_add)] = ch
            self._scaled_skip |= ch.skip
            for t in ch.chain_temps:
                self._ptr_reg[t] = xr
            for t in ch.field_temps:
                self._ptr_reg[t] = xr

    def _resynchroniser_scaled_xreg(self) -> None:
        carte = getattr(self, "_scaled_xreg_of", None)
        if not carte:
            return
        for ch in getattr(self, "_scaled_chains", ()):
            avis = {self._ptr_reg[t] for t in ch.chain_temps
                    if t in self._ptr_reg}
            if len(avis) != 1:
                continue
            x = avis.pop()
            if x and x.startswith("X") and carte.get(id(ch)) != x:
                carte[id(ch)] = x

    def _assign_deref_u32_groups(self) -> None:
        blocks = self.cfg.blocks
        quads = [it for bb in blocks for it in bb.items
                 if isinstance(it, Quad)]

        def block_is_jump_target(quad) -> bool:
            for i, bb in enumerate(blocks):
                if quad in bb.items:
                    return i > 0 and not blocks[i - 1].falls_through
            return False

        self._deref_u32_xwa: set[str] = set()
        self._deref_acc_add: set[int] = set()
        for it in quads:
            if it.op == "+" and it.re is not None \
                    and it.re.kind == OperandKind.TEMP \
                    and (it.a1.kind == OperandKind.DEREF
                         or it.a2.kind == OperandKind.DEREF):
                size4 = [o for o in (it.a1, it.a2)
                         if o.kind == OperandKind.TEMP
                         and self._type_size(self._op_type(o)) == 4]
                if it.a1.kind == OperandKind.DEREF \
                        and self._deref_value_size(it.a1) == 4:
                    self._ptr_reg.setdefault(it.re.raw, "XHL")
                    self._deref_acc_add.add(id(it))
                    for o in size4:
                        self._ptr_reg.setdefault(o.raw, "XWA")
                        self._deref_u32_xwa.add(o.raw)
                elif size4:
                    xreg = "XWA" if block_is_jump_target(it) else "XHL"
                    members = [it.re.raw] + [o.raw for o in size4]
                    if not _genv("V2_NO_DEREF_U32_LIBRE"):
                        _ivs = [self.fl.intervals[t] for t in members
                                if t in self.fl.intervals]
                        if _ivs:
                            _a = min(i.start for i in _ivs)
                            _b = max(i.end for i in _ivs)
                            _pris = set()
                            for v, r in self.alloc.mapping.items():
                                iv = self.fl.intervals.get(v)
                                if v in members or iv is None \
                                        or not (iv.start < _b and _a < iv.end):
                                    continue
                                _pris.add(self._X_OF.get(
                                    self._SUB_TO_X.get(r, r), r))
                                _pris.add(self._SUB_TO_X.get(r, r))
                            for t, x in self._ptr_reg.items():
                                iv = self.fl.intervals.get(t)
                                if t not in members and iv is not None \
                                        and iv.start < _b and _a < iv.end:
                                    _pris.add(x)
                            if xreg in _pris:
                                _lib = next((x for x in (
                                    "XHL", "XWA", "XBC", "XDE", "XIX", "XIY",
                                    "XIZ") if x not in _pris), None)
                                if _lib is not None:
                                    xreg = _lib
                    for t in members:
                        self._ptr_reg.setdefault(t, xreg)
                        if xreg == "XWA":
                            self._deref_u32_xwa.add(t)

    def _emit_scaled_addr(self, ch, q=None) -> None:
        _xr = getattr(self, "_scaled_xreg_of", {}).get(
            id(ch), getattr(self, "_scaled_xreg",
                            "XHL" if self._iz_holds_byte else "XBC"))
        _abri = (q is not None and _xr != "XWA" and self._wa_occupe(q)
                 and not self._coupe("V2_NO_SCALED_ABRI_XWA"))
        _base_xwa = (_xr == "XWA" and ch.ptr_local is not None
                     and ch.base_param is not None
                     and ch.ptr_local == ch.base_param.raw
                     and self._ptr_reg.get(ch.ptr_local) == "XWA"
                     and not self._coupe("V2_NO_AUTO_AVANCE_XWA"))
        _bp = getattr(ch, "base_param", None)
        _base_dans_xwa = (
            not _abri and not _base_xwa and _xr != "XWA" and _bp is not None
            and _bp.kind in (OperandKind.TEMP, OperandKind.LOCAL)
            and not (ch.ptr_local is not None and ch.ptr_local == _bp.raw)
            and (self._ptr_reg.get(_bp.raw) == "XWA"
                 or (_bp.raw not in self._ptr_reg
                     and self.alloc.reg(_bp.raw) in ("XWA", "WA")))
            and not self._coupe("V2_NO_BASE_XWA_ABRI"))
        if _base_dans_xwa:
            _abri = True
        if _abri or _base_xwa:
            self._emit(f"push{TAB}XWA")
            self._arg_depth += 4
        self._base_xwa_en_pile = _base_xwa
        self._base_xwa_abri = _base_dans_xwa
        try:
            self._emit_scaled_addr_corps(ch, q)
        finally:
            self._base_xwa_abri = False
            self._base_xwa_en_pile = False
            if _base_xwa:
                self._emit(f"inc{TAB}0x4,XSP")
                self._arg_depth -= 4
            if _abri:
                self._emit(f"pop{TAB}XWA")
                self._arg_depth -= 4
                self._loaded_base.pop("XWA", None)
                getattr(self, "_x_tenu", {}).pop("XWA", None)
        pl = ch.ptr_local
        if pl is None or _genv("V2_NO_LOCALE_DE_CHAINE") \
                or not (self._locale_reecrite(pl)
                        or self._locale_lue_directement(pl, ch)):
            return
        xr = self._scaled_xreg_of.get(id(ch))
        r = self._ptr_reg.get(pl) or self.alloc.reg(pl)
        if not (xr and xr.startswith("X")):
            return
        if r and r.startswith("X"):
            if r != xr:
                self._emit(f"ld{TAB}{r},{xr}")
                self._loaded_base[r] = pl
        elif r is None and pl in self._spill_off:
            off = self._spill_off[pl] + self._arg_depth
            self._emit(f"ld{TAB}(XSP+0x{off:x}),{xr}")

    def _cp32_a2_dans_xwa(self, a1, a2, q) -> bool:
        if _genv("V2_NO_CP32_A2_DANS_XWA") \
                or a2.kind not in (OperandKind.TEMP, OperandKind.LOCAL):
            return False
        x2 = self._ptr_reg.get(a2.raw) or self.reg(a2)
        if self._loaded_base.get("XWA") == a2.raw:
            x2 = "XWA"
        if x2 is None or self._banque_r16(x2) != "WA":
            return False
        if self.reg(a1) is None and (
                a1.raw in self._spill_off or a1.kind == OperandKind.PARAM
                or (a1.kind == OperandKind.SYMBOL and a1.name
                    and a1.name not in _G_ALIAS)):
            m = self._mem_or_reg(a1, False)
            if m.startswith("("):
                self._emit(f"cp{TAB}{m},XWA")
                return True
        _coupe = _genv("V2_NO_CP32_A1_EN_PLACE")
        r1 = self._ptr_reg.get(a1.raw) or self.reg(a1)
        x1 = r1 if (r1 and r1.startswith("X")) else self._X_OF.get(r1 or "")
        if not _coupe and x1 and x1 != "XWA" \
                and self._type_size(self._op_type(a1)) == 4 \
                and a1.kind in (OperandKind.TEMP, OperandKind.LOCAL):
            self._emit(f"cp{TAB}{x1},XWA")
            return True
        r = self._safe_scratch(evite=("WA",), q=q)
        if not _coupe and self._r16_habite(_X_TO_LO16.get(r, r), q):
            r = next((w for w in ("BC", "DE", "HL")
                      if not self._r16_habite(w, q)
                      and not self._scratch_hosts_live_vreg(w, q)), None)
            if r is None:
                raise SelectError("cp32 : aucun X-reg libre hors chaîne")
        xa = self._X_OF.get(_X_TO_LO16.get(r, r), None)
        if xa is None or xa == "XWA":
            return False
        self._load_u32_into(xa, a1)
        self._emit(f"cp{TAB}{xa},XWA")
        return True

    def _jointure_sans_preuve(self, src, xreg) -> bool:
        if src.kind != OperandKind.TEMP or self._spill_off.get(src.raw) is None \
                or self.alloc.mapping.get(src.raw) is not None \
                or xreg not in self._XLOW16 \
                or self._coupe("V2_NO_SPILL_JOINTURE_CASE"):
            return False
        n = sum(1 for bb in self.cfg.blocks for q in bb.items
                if isinstance(q, Quad)
                and any(o.raw == src.raw for o in self._definis_par(q)))
        if n < 2:
            return False
        t = self._x_tenu.get(xreg)
        if t is not None and t[0] == src.raw and self._x_ecrit.get(xreg, 0) == t[1]:
            return False
        return not self._defs_toutes_dans(src.raw, xreg)

    def _chaine_ecrasee_par_alloc(self, src, xreg) -> bool:
        raw = src.raw
        if src.kind != OperandKind.TEMP or self._spill_off.get(raw) is None \
                or self.alloc.mapping.get(raw) is not None \
                or xreg not in self._XLOW16 \
                or self._coupe("V2_NO_CHAINE_ECRASEE_ALLOC"):
            return False
        if self._loaded_base.get(xreg) == raw:
            return False
        t = self._x_tenu.get(xreg)
        if t is not None and t[0] == raw and self._x_ecrit.get(xreg, 0) == t[1]:
            return False
        qc = getattr(self, "_quad_en_cours", None)
        pos = self._pos_of_item.get(id(qc)) if qc is not None else None
        ivs = self.fl.intervals.get(raw)
        if pos is None or ivs is None:
            return False
        bk = self._XLOW16[xreg]
        for v, r in self.alloc.mapping.items():
            if v == raw or r is None or self._banque_r16(r) != bk:
                continue
            iv = self.fl.intervals.get(v)
            if iv is not None and ivs.start < iv.start < pos:
                return True
        return False

    def _copie_globale_intacte(self, tmp, q) -> bool:
        if tmp is None or tmp.kind != OperandKind.TEMP:
            return False
        for bb in self.cfg.blocks:
            items = bb.items
            if not any(it is q for it in items):
                continue
            k = next(i for i, it in enumerate(items) if it is q)
            for j in range(k - 1, -1, -1):
                it = items[j]
                if not isinstance(it, Quad):
                    return False
                if it.op == "=" and it.a1 is not None and it.a1.raw == tmp.raw:
                    return it.a2 is not None and it.a2.kind == OperandKind.SYMBOL
                if it.a1 is not None and it.a1.kind in (OperandKind.DEREF,
                                                        OperandKind.SYMBOL) \
                        and (it.op == "=" or it.op.endswith("=")):
                    return False
            return False
        return False

    def _maillon_range_sans_preuve(self, src, xreg) -> bool:
        raw = src.raw
        if src.kind not in (OperandKind.TEMP, OperandKind.LOCAL) \
                or self._spill_off.get(raw) is None \
                or xreg not in self._XLOW16 \
                or self._coupe("V2_NO_MAILLON_CASE_SANS_PREUVE"):
            return False
        if raw[:1] == "I" and raw not in self._ptr_locaux_traversants:
            return False
        iv = self.fl.intervals.get(raw)
        if iv is None:
            return False
        if not getattr(iv, "crosses_call", False):
            if self._coupe("V2_NO_MAILLON_CASE_ECRITE"):
                return False
            _w = getattr(self, "_cases32", {}).get(self._spill_off.get(raw))
            if _w is None or not (iv.start <= _w <= iv.end) \
                    or self._spill_slot_size(raw) < 4:
                return False
        if self._loaded_base.get(xreg) == raw:
            return False
        t = self._x_tenu.get(xreg)
        if t is not None and t[0] == raw and self._x_ecrit.get(xreg, 0) == t[1]:
            return False
        return not self._defs_toutes_dans(raw, xreg)

    def _defs_toutes_dans(self, raw: str, xreg: str) -> bool:
        d = getattr(self, "_defs_xreg", {}).get(raw)
        if not d or any(x != xreg for x in d):
            return False
        n = sum(1 for bb in self.cfg.blocks for q in bb.items
                if isinstance(q, Quad)
                and any(o.raw == raw for o in self._definis_par(q)))
        return n == len(d)

    def _locale_lue_directement(self, raw: str, ch) -> bool:
        if _genv("V2_NO_LOCALE_LUE_DIRECTE"):
            return False
        for bb in self.cfg.blocks:
            for q in bb.items:
                if id(q) in ch.skip:
                    continue
                if not isinstance(q, Quad):
                    lus = (getattr(q, "arg", None), getattr(q, "cond", None))
                elif q.op == "+" and q.a1 is not None and q.a1.raw == raw \
                        and q.re is not None and q.re.raw in ch.field_temps:
                    continue
                else:
                    lus = (q.a2,) if q.op in self._OPS_ECRIT_A1 \
                        else (q.a1, q.a2)
                if any(getattr(o, "raw", None) == raw for o in lus):
                    return True
        return False

    def _temp_multi_def(self, raw: str) -> bool:
        c = getattr(self, "_cache_multi_def", None)
        if c is None or c[0] is not self.cfg:
            n = {}
            for bb in self.cfg.blocks:
                for q in bb.items:
                    r = getattr(q, "re", None)
                    if isinstance(q, Quad) and r is not None \
                            and r.kind == OperandKind.TEMP:
                        n[r.raw] = n.get(r.raw, 0) + 1
            c = self._cache_multi_def = (self.cfg, {t for t, k in n.items() if k > 1})
        return raw in c[1]

    def _purger_ptr_reg_jonction(self) -> None:
        if self._coupe("V2_NO_PTR_REG_JONCTION"):
            return
        for t in [t for t in self._ptr_reg
                  if t in self._spill_off and t not in self._ptr_offset
                  and self._temp_multi_def(t)]:
            x = self._ptr_reg.pop(t)
            if self._loaded_base.get(x) == t:
                self._loaded_base[x] = None

    def _locale_reecrite(self, raw: str) -> bool:
        n = 0
        for bb in self.cfg.blocks:
            for q in bb.items:
                if isinstance(q, Quad) and q.op in self._OPS_ECRIT_A1 \
                        and q.a1 is not None and q.a1.raw == raw:
                    n += 1
                    if n > 1:
                        return True
        return False

    def _emit_scaled_addr_corps(self, ch, q=None) -> None:
        idx = ch.idx_op
        is_pow2_scale = ch.size >= 2 and (ch.size & (ch.size - 1)) == 0
        idx_signed = self._signed_op(idx)
        ext_xwa = "exts" if idx_signed else "extz"
        _deja_xwa = (idx.kind == OperandKind.TEMP
                     and self._racine_ptr(self._loaded_base.get("XWA"))
                     == self._racine_ptr(idx.raw))
        if _deja_xwa:
            pass
        elif self._operand_is_byte(idx) or self._is_byte(idx):
            self._load_src_into("A", idx)
            ext = "exts" if self._signed_op(idx) else "extz"
            self._emit(f"{ext}{TAB}WA")
        else:
            self._load_src_into("WA", idx)
        cmt = str(ch.size) if ch.size >= 10 else ""
        if ch.size == 1:
            xr1 = getattr(self, "_scaled_xreg_of", {}).get(
                id(ch), getattr(self, "_scaled_xreg",
                                "XHL" if self._iz_holds_byte else "XBC"))
            if xr1 == "XWA" and getattr(self, "_base_xwa_en_pile", False):
                self._emit(f"exts{TAB}XWA")
                self._emit(f"add{TAB}XWA,(XSP+0x0)")
            else:
                self._emit(f"lda{TAB}{xr1},{xr1}+WA")
            self._loaded_base[xr1] = ch.ptr_local
            self._flags_reg = None
            return
        if is_pow2_scale:
            self._emit(f"{ext_xwa}{TAB}XWA")
            if ch.size == 2:
                self._emit(f"add{TAB}XWA,XWA", comment=cmt)
            else:
                k = ch.size.bit_length() - 1
                self._emit(f"sla{TAB}0x{k:x},XWA", comment=cmt)
        else:
            self._emit(f"muls{TAB}XWA,0x{ch.size:x}", comment=cmt)
        xr = getattr(self, "_scaled_xreg_of", {}).get(
            id(ch), getattr(self, "_scaled_xreg",
                            "XHL" if self._iz_holds_byte else "XBC"))
        lo = self._XLOW16.get(xr, "BC")
        use_lda = self._iz_holds_byte
        _mem_base = (self._emit_u32_mem_operand(ch.base_param)
                     if use_lda else None)
        if use_lda and _mem_base == "XBC" \
                and not _genv("V2_NO_LDA_BASE_XBC"):
            if ch.offset:
                if 1 <= ch.offset <= 8:
                    self._emit(f"inc{TAB}0x{ch.offset:x},WA")
                else:
                    c = str(ch.offset) if ch.offset >= 10 else ""
                    self._emit(f"add{TAB}WA,0x{ch.offset:x}", comment=c)
            self._emit(f"lda{TAB}{xr},XBC+WA")
        elif use_lda:
            mem = self._emit_u32_mem_operand(ch.base_param)
            if q is not None and not _genv("V2_NO_SCALED_XR_LIBRE") \
                    and self._r16_habite(self._XLOW16.get(xr, "BC"), q):
                for _c in ("XHL", "XDE", "XIY", "XIZ", "XIX"):
                    _lo = self._XLOW16.get(_c)
                    if _c == xr or _c in str(mem) or self._r16_habite(_lo, q):
                        continue
                    if _c in ("XIX", "XIY", "XIZ") and not self._ixyz_libre(_lo):
                        continue
                    xr = _c
                    self._scaled_xreg_of[id(ch)] = xr
                    for _t in tuple(ch.chain_temps) + tuple(ch.field_temps):
                        self._ptr_reg[_t] = xr
                    break
            ix = "BC"
            if q is not None and not _genv("V2_NO_INDEX_LDA_LIBRE")                     and self._r16_habite("BC", q):
                _cands = ("DE", "HL") + (() if self._coupe("V2_NO_INDEX_LDA_IXYZ")
                                         else ("IY", "IZ", "IX"))
                for _w in _cands:
                    if _w in ("IX", "IY", "IZ") and (
                            self._XLOW16.get(xr) == _w
                            or not self._ixyz_libre(_w)):
                        continue
                    if not self._r16_habite(_w, q) and _w not in str(mem):
                        ix = _w
                        break
            self._emit(f"ld{TAB}{ix},WA")
            if ch.offset:
                if 1 <= ch.offset <= 8:
                    self._emit(f"inc{TAB}0x{ch.offset:x},{ix}")
                else:
                    c = str(ch.offset) if ch.offset >= 10 else ""
                    self._emit(f"add{TAB}{ix},0x{ch.offset:x}", comment=c)
            if mem == "XWA" and getattr(self, "_base_xwa_abri", False):
                mem = "(XSP+0x0)"
            self._emit(f"ld{TAB}XWA,{mem}")
            self._emit(f"lda{TAB}{xr},XWA+{ix}")
        else:
            if ch.offset:
                if 1 <= ch.offset <= 8:
                    self._emit(f"inc{TAB}0x{ch.offset:x},WA")
                else:
                    c = str(ch.offset) if ch.offset >= 10 else ""
                    self._emit(f"add{TAB}WA,0x{ch.offset:x}", comment=c)
            if ch.ptr_local is not None and ch.ptr_local == ch.base_param.raw \
                    and self._ptr_reg.get(ch.ptr_local) == xr:
                if not is_pow2_scale or ch.offset:
                    self._emit(f"{ext_xwa}{TAB}XWA")
                if xr == "XWA" and getattr(self, "_base_xwa_en_pile", False):
                    self._emit(f"add{TAB}XWA,(XSP+0x0)")
                else:
                    self._emit(f"add{TAB}{xr},XWA")
                self._loaded_base[xr] = ch.ptr_local
                self._flags_reg = None
                return
            if is_pow2_scale and not ch.offset:
                self._emit(f"ld{TAB}{xr},XWA")
            else:
                self._emit(f"ld{TAB}{lo},WA")
                self._emit(f"exts{TAB}{xr}")
            mem = self._emit_u32_mem_operand(ch.base_param)
            if mem == "XWA" and getattr(self, "_base_xwa_abri", False):
                mem = "(XSP+0x0)"
            self._emit(f"add{TAB}{xr},{mem}")
        key = ch.ptr_local if ch.ptr_local is not None else ch.base_add.re.raw
        self._loaded_base[xr] = key
        self._flags_reg = None

    def _assign_const_scaled_addr_groups(self) -> None:
        self._const_scaled_emit: dict[int, object] = {}
        self._const_scaled_skip: set[int] = set()
        quads = [it for bb in self.cfg.blocks for it in bb.items
                 if isinstance(it, Quad)]
        producers: dict[str, Quad] = {}
        for q in quads:
            d = q.a1 if q.op == "=" else getattr(q, "re", None)
            if d is not None and d.kind == OperandKind.TEMP:
                producers[d.raw] = q
        imm = (OperandKind.IMM_U, OperandKind.IMM_LU, OperandKind.IMM_RAW)
        TL = (OperandKind.TEMP, OperandKind.LOCAL)
        deref_ptrs: set[str] = set()
        for it in quads:
            for o in (it.a1, it.a2, getattr(it, "re", None)):
                if o is not None and o.kind == OperandKind.DEREF \
                        and o.base is not None and o.base.kind in TL:
                    deref_ptrs.add(o.base.raw)
        changed = True
        while changed:
            changed = False
            for it in quads:
                if it.op == "=" and it.a1.kind in TL and it.a2.kind in TL \
                        and it.a1.raw in deref_ptrs \
                        and it.a2.raw not in deref_ptrs:
                    deref_ptrs.add(it.a2.raw); changed = True
                if it.op == "+" and it.re is not None and it.re.raw in deref_ptrs:
                    for o in (it.a1, it.a2):
                        if o.kind in TL and o.raw not in deref_ptrs:
                            deref_ptrs.add(o.raw); changed = True
        for q in quads:
            if q.op != "+" or q.re is None or q.re.kind != OperandKind.TEMP:
                continue
            if q.re.raw not in deref_ptrs:
                continue
            for cst, idxo in ((q.a1, q.a2), (q.a2, q.a1)):
                if cst.kind not in imm or idxo.kind != OperandKind.TEMP:
                    continue
                if (cst.index or 0) < 256:
                    continue
                skip = {id(q)}
                chain = {q.re.raw, idxo.raw}
                shift = 0
                idx_src = None
                wide_src = None
                cur = idxo.raw
                ok = False
                for _ in range(8):
                    p = producers.get(cur)
                    if p is None:
                        break
                    if p.op == "=" and p.a2.kind in TL:
                        skip.add(id(p)); chain.add(p.a2.raw)
                        cur = p.a2.raw; continue
                    if p.op == "=" and p.a2.kind == OperandKind.PARAM:
                        skip.add(id(p)); idx_src = p.a2; wide_src = p.a1
                        ok = True
                        break
                    if p.op == "<<" and p.a2.kind in imm and p.a1.kind in TL \
                            and shift == 0:
                        shift = p.a2.index & 0xFF
                        skip.add(id(p)); chain.add(p.a1.raw)
                        cur = p.a1.raw; continue
                    break
                if not ok:
                    continue
                ptr_local = None
                for c in quads:
                    if c.op == "=" and c.a2.kind == OperandKind.TEMP \
                            and c.a2.raw == q.re.raw and c.a1.kind in TL:
                        ptr_local = c.a1.raw
                        skip.add(id(c)); break
                field_temps: dict[str, int] = {}
                base_keys = {q.re.raw}
                if ptr_local is not None:
                    base_keys.add(ptr_local)
                for c in quads:
                    if c.op == "+" and c.re is not None \
                            and c.re.kind == OperandKind.TEMP \
                            and c.a2.kind in imm and c.a1.kind in TL \
                            and c.a1.raw in base_keys:
                        field_temps[c.re.raw] = c.a2.index & 0xFFFFFFFF
                        skip.add(id(c))
                if any(i in self._scaled_skip or i in self._scaled_emit
                       or i in getattr(self, "_indexed_emit", {})
                       or i in getattr(self, "_indexed_skip", set())
                       for i in skip):
                    continue
                base = cst.index & 0xFFFFFFFF
                ptr_keys = set(base_keys) | set(field_temps.keys())
                deref_sites = 0
                for c in quads:
                    for o in (c.a1, c.a2, getattr(c, "re", None)):
                        if o is not None and o.kind == OperandKind.DEREF \
                                and o.base is not None \
                                and o.base.raw in ptr_keys:
                            deref_sites += 1
                store_var = any(
                    c.op == "=" and c.a1.kind == OperandKind.DEREF
                    and c.a1.base is not None
                    and c.a1.base.raw in ptr_keys
                    and c.a2.kind not in (OperandKind.IMM_U, OperandKind.IMM_LU,
                                          OperandKind.IMM_RAW)
                    for c in quads)
                xreg = "XWA" if (deref_sites <= 1 and not store_var) else "XBC"
                key = ptr_local if ptr_local is not None else q.re.raw
                if not _genv("V2_NO_CHAINE_CONST_DISTINCTE"):
                    xreg = self._xreg_chaine_const(xreg, key, ptr_local,
                                                   set(chain) | set(field_temps))
                self._const_scaled_emit[id(q)] = {
                    "idx": idx_src, "shift": shift, "base": base, "reg": xreg,
                    "wide_src": wide_src if wide_src is not None else idxo,
                    "key": ptr_local if ptr_local is not None else q.re.raw,
                }
                self._const_scaled_skip |= (skip - {id(q)})
                for t in chain:
                    self._ptr_reg[t] = xreg
                if ptr_local is not None:
                    self._ptr_reg[ptr_local] = xreg
                for t, off in field_temps.items():
                    self._ptr_reg[t] = xreg
                    self._ptr_offset[t] = off
                _grp = set(chain) | set(field_temps)
                if ptr_local is not None:
                    _grp.add(ptr_local)
                self._evict_conflits_idiome(xreg, _grp)
                break

    def _index_par_composante(self, quads, index: set, grp: set, x_idx: str,
                              assignes: list, bases_prises: tuple) -> bool:
        parent = {t: t for t in index}

        def trouve(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x
        for q in quads:
            if q.re is None or q.re.raw not in index:
                continue
            for o in (q.a1, q.a2):
                if o is not None and o.kind == OperandKind.TEMP \
                        and o.raw in index:
                    parent[trouve(q.re.raw)] = trouve(o.raw)
        comps: dict = {}
        for t in index:
            comps.setdefault(trouve(t), set()).add(t)
        if len(comps) < 2:
            return False

        def bornes(c):
            ivs = [self.fl.intervals[t] for t in c if t in self.fl.intervals]
            return (min(i.start for i in ivs), max(i.end for i in ivs)) \
                if ivs else None
        faits: list = []
        for c in sorted(comps.values(), key=lambda c: (bornes(c) or (0, 0))[0]):
            b = bornes(c)
            x = x_idx
            if b is not None:
                c0, c1 = b
                excl = set(self._xregs_tenus_pendant(c, grp))
                excl |= {xr for s, e, xr in faits + list(assignes)
                         if s < c1 and e > c0}
                if x in excl:
                    alt = self._pick_idiom_xreg(
                        ("XWA", "XDE", "XHL", "XIX", "XIY"), c,
                        bases_prises + tuple(excl))
                    if alt not in excl and alt not in bases_prises:
                        x = alt
                if x in excl and not getattr(self, "_gc_flag", False) \
                        and _genv("V2_INDEX_COMPOSANTE_REFUS"):
                    raise SelectError(
                        f"index {sorted(c)} : aucun X-reg libre (tenus {sorted(excl)})")
                faits.append((c0, c1, x))
            self._evict_conflits_idiome(x, c)
            for t in c:
                self._ptr_reg[t] = x
        return True

    def _xregs_tenus_pendant(self, membres: set, groupe: set) -> set:
        ivs = [self.fl.intervals[t] for t in membres if t in self.fl.intervals]
        if not ivs:
            return set()
        d, f = min(i.start for i in ivs), max(i.end for i in ivs)
        tenus = set()
        for k, x in self._ptr_reg.items():
            if k in groupe or not (x or "").startswith("X"):
                continue
            iv = self.fl.intervals.get(k)
            if iv is not None and iv.start < f and d < iv.end:
                tenus.add(x)
        return tenus

    def _xreg_chaine_const(self, xreg: str, key: str, ptr_local,
                           groupe: set) -> str:
        iv = self.fl.intervals.get(key)

        def chevauche(k: str) -> bool:
            iv2 = self.fl.intervals.get(k)
            if iv is None or iv2 is None:
                return False
            return iv.start < iv2.end and iv2.start < iv.end

        groupe = set(groupe) | {key}
        if ptr_local is not None:
            groupe.add(ptr_local)
        pris = {x for k, x in self._ptr_reg.items()
                if k not in groupe and (x or "").startswith("X") and chevauche(k)}
        _x_de = {lo: x for x, lo in self._XLOWS.items()}
        _x_de.update(self._SUB_TO_X)
        for v, r in self.alloc.mapping.items():
            if v not in groupe and r and chevauche(v):
                pris.add(_x_de.get(r, r))
        appel = iv is not None and iv.crosses_call
        survit = ("XIX", "XIY", "XIZ")
        if xreg not in pris and not (appel and xreg not in survit):
            return xreg
        cands = []
        if ptr_local is not None:
            cands.append(self.alloc.reg(ptr_local))
        cands += list(survit) if appel else ["XHL", "XDE", "XBC", "XIX", "XIY",
                                             "XIZ"]
        for x in cands:
            if x and x.startswith("X") and x != "XWA" and x not in pris \
                    and not (appel and x not in survit):
                return x
        return xreg

    def _emit_const_scaled_addr(self, ch) -> None:
        idx = ch["idx"]
        wide_src = ch.get("wide_src", idx)
        ext_wa = "exts" if self._signed_op(idx) else "extz"
        ext_xreg = "exts" if self._signed_op(wide_src) \
            else "extz"
        if self._operand_is_byte(idx) or self._is_byte(idx):
            self._load_src_into("A", idx)
            self._emit(f"{ext_wa}{TAB}WA")
        else:
            self._load_src_into("WA", idx)
        if ch["shift"]:
            self._emit(f"sll{TAB}0x{ch['shift']:x},WA")
        xreg = ch.get("reg", "XWA")
        base = ch["base"]
        cmt = str(base) if base >= 10 else ""
        if xreg != "XWA":
            self._emit(f"ld{TAB}{self._XLOWS[xreg]},WA")
            self._emit(f"{ext_xreg}{TAB}{xreg}")
            self._emit(f"add{TAB}{xreg},0x{base:x}", comment=cmt)
        else:
            self._emit(f"{ext_xreg}{TAB}XWA")
            self._emit(f"add{TAB}XWA,0x{base:x}", comment=cmt)
        self._loaded_base[xreg] = ch["key"]
        self._flags_reg = None

    def _spill_slot_size(self, raw: str) -> int:
        t = None
        if raw and raw[0] == "I":
            try:
                t = self._local_type.get(int(raw[1:]))
            except ValueError:
                t = None
        elif raw and raw[0] == "T":
            try:
                t = self._temp_type.get(int(raw[1:]))
            except ValueError:
                t = None
        if _genv("V2_NO_SLOT_TAILLE"):
            return 2
        return self._type_size(t) or self._type_size(self._resolve_type(t)) or 2

    def _detour_hors_xwa(self, raw: str, r: str) -> str:
        if _genv("V2_NO_DETOUR_XWA"):
            return r
        twa = self._loaded_base.get("XWA")
        iwa = self.fl.intervals.get(twa) if isinstance(twa, str) else None
        ivd = self.fl.intervals.get(raw)
        if not (twa is not None and twa != raw
                and self._ptr_reg.get(twa) == "XWA"
                and iwa is not None and iwa.end > self._cur_pos
                and ivd is not None and (ivd.end - ivd.start) <= 2):
            return r
        pris = set()
        for x, t in self._loaded_base.items():
            it = self.fl.intervals.get(t) if isinstance(t, str) else None
            if it is None or it.end > self._cur_pos:
                pris.add(self._XLOWS.get(x, x))
        for v, rv in self.alloc.mapping.items():
            iv = self.fl.intervals.get(v)
            if v != raw and v not in self._ptr_reg and iv is not None \
                    and iv.start <= self._cur_pos <= iv.end:
                pris.add(self._XLOWS.get(rv, self._XLOWS.get(
                    self._SUB_TO_X.get(rv, ""), rv)))
        for v, x in self._ptr_reg.items():
            iv = self.fl.intervals.get(v)
            if x and v != raw and iv is not None \
                    and iv.start <= self._cur_pos <= iv.end:
                pris.add(self._XLOWS.get(x, x))
        for c in ("BC", "DE", "HL"):
            if c not in pris:
                nr = self._BYTE_REG[c] if r in self._SUB_TO_X else c
                self._temp_override[raw] = nr
                return nr
        return r

    def _detour_hors_chaine(self, raw: str, r: str | None) -> str | None:
        if r is None or raw in self._ptr_reg:
            return r
        ov = self._temp_override.get(raw)
        if ov is not None:
            return ov
        xp = self._X_OF.get(r) or self._SUB_TO_X.get(r)
        if xp == "XWA":
            return self._detour_hors_xwa(raw, r)
        if xp is None:
            return r
        tb = self._loaded_base.get(xp)
        ivb = self.fl.intervals.get(tb) if isinstance(tb, str) else None
        ivd = self.fl.intervals.get(raw)
        if not (tb is not None and self._ptr_reg.get(tb) == xp
                and ivb is not None and ivb.end > self._cur_pos
                and ivd is not None and (ivd.end - ivd.start) <= 2):
            return r
        twa = self._loaded_base.get("XWA")
        iwa = self.fl.intervals.get(twa) if isinstance(twa, str) else None
        if (twa is not None and self._ptr_reg.get(twa) == "XWA"
                and iwa is not None and iwa.end > self._cur_pos):
            return r
        nr = "A" if r in self._SUB_TO_X else "WA"
        self._temp_override[raw] = nr
        return nr

    def reg(self, op: Operand) -> str | None:
        if op.kind in (OperandKind.TEMP, OperandKind.LOCAL):
            ov = self._temp_override.get(op.raw)
            if ov is not None:
                return ov
            return self.alloc.reg(op.raw)
        if op.kind == OperandKind.PARAM:
            if op.raw == self._a_param:
                return "A"
            if op.raw == self._c_param:
                return "C"
            if op.raw == self._e_param:
                return "E"
            return self.alloc.promoted_params.get(op.raw)
        return None

    def _ld_ajuste(self, dst: str, src: str, signed: bool = False) -> None:
        if src is None or dst is None or dst == src:
            return
        ld, ls = _largeur_reg(dst), _largeur_reg(src)
        ext = "exts" if signed else "extz"
        if ld == 4 and ls == 2:
            lo = (_X_TO_LO16.get(dst) or (None if self._coupe("V2_NO_LO16_INDEX") else _LO16_INDEX.get(dst)))
            if lo is not None:
                if lo != src:
                    self._emit(f"ld{TAB}{lo},{src}")
                self._emit(f"{ext}{TAB}{dst}")
                return
        if ld == 4 and ls == 1:
            lo16 = (_X_TO_LO16.get(dst) or (None if self._coupe("V2_NO_LO16_INDEX") else _LO16_INDEX.get(dst)))
            lo8 = self._BYTE_REG.get(lo16) if lo16 else None
            if lo16 is not None and lo8 is not None:
                if lo8 != src:
                    self._emit(f"ld{TAB}{lo8},{src}")
                self._emit(f"{ext}{TAB}{lo16}")
                self._emit(f"{ext}{TAB}{dst}")
                return
        if ld == 2 and ls == 1:
            lo8 = self._BYTE_REG.get(dst)
            if lo8 is not None:
                if lo8 != src:
                    self._emit(f"ld{TAB}{lo8},{src}")
                self._emit(f"{ext}{TAB}{dst}")
                return
        if ld == 1 and ls != 1:
            src = self._BYTE_REG.get(src, src)
        self._emit(f"ld{TAB}{dst},{src}")

    def _octet_de(self, r):
        if r is None:
            return r
        b = self._BYTE_REG.get(r)
        if b is not None:
            return b
        lo = self._XLOWS.get(r)
        if lo is not None:
            return self._BYTE_REG.get(lo, lo)
        return r

    def _srcs_largeur_de(self, dst: str, src: str) -> str:
        if src is None or dst is None:
            return src
        if _largeur_reg(dst) == 1 and _largeur_reg(src) != 1:
            return self._BYTE_REG.get(src, src)
        return src

    def _load_src_into(self, dst_reg: str, src: Operand) -> None:
        if src.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW):
            v = src.index & 0xFFFF
            cmt = str(src.index) if src.index >= 10 else ""
            self._emit(f"ld{TAB}{dst_reg},0x{v:x}", comment=cmt)
        elif src.kind in (OperandKind.IMM_LU, OperandKind.IMM_L):
            v = src.index & 0xFFFFFFFF
            self._emit(f"ld{TAB}{dst_reg},0x{v:x}")
        elif src.kind == OperandKind.SYMBOL and src.name:
            _al = _G_ALIAS.get(src.name)
            if _al is not None:
                _cible = dst_reg
                if _largeur_reg(_al) == 1 and _cible in self._BYTE_REG:
                    _cible = self._BYTE_REG[_cible]
                elif _largeur_reg(_al) == 1 \
                        and _cible in self._X_OF:
                    _cible = self._BYTE_REG.get(
                        self._XLOW16.get(_cible, _cible), _cible)
                if _al != _cible:
                    self._emit(f"ld{TAB}{_cible},{_al}")
            elif (dst_reg in ("WA", "BC", "DE", "HL")
                  or (dst_reg in ("IX", "IY", "IZ")
                      and not _genv("V2_NO_OCTET_VERS_IXIYIZ"))) \
                    and (self._type_size(self._op_type(src)) or 2) == 1 \
                    and not _genv("V2_NO_SYMBOLE_OCTET_R16"):
                ext = "exts" if self._signed_op(src) else "extz"
                self._emit(f"ld{TAB}{self._BYTE_REG[dst_reg]},({src.name})")
                self._emit(f"{ext}{TAB}{dst_reg}")
            else:
                self._emit(f"ld{TAB}{dst_reg},({src.name})")
        elif src.kind == OperandKind.PARAM:
            pr = "A" if src.raw == self._a_param \
                else "C" if src.raw == self._c_param \
                else "E" if src.raw == self._e_param \
                else self.alloc.promoted_params.get(src.raw)
            if pr is not None:
                if dst_reg in self._BYTE_REG.values() and pr in self._BYTE_REG:
                    pr = self._BYTE_REG[pr]
                if pr != dst_reg:
                    self._emit(f"ld{TAB}{dst_reg},{pr}")
            else:
                off = self.param_off.get(src.index, 4) + self._arg_depth
                ld_reg = dst_reg
                if dst_reg in self._X_OF \
                        and self._is_ptr_type(self._op_type(src)):
                    ld_reg = self._X_OF[dst_reg]
                self._emit(f"ld{TAB}{ld_reg},(XSP+0x{off:x})")
        elif src.kind in (OperandKind.TEMP, OperandKind.LOCAL):
            _xs = self._ptr_reg.get(src.raw)
            _ts = self._x_tenu.get(_xs) if _xs else None
            _chaine_tient = (
                _xs in self._XLOW16 and dst_reg in ("WA", "BC", "DE", "HL",
                                                    "IX", "IY", "IZ")
                and _ts is not None and _ts[0] == src.raw
                and self._x_ecrit.get(_xs, 0) == _ts[1]
                and self._loaded_base.get(_xs) == src.raw
                and not self._ptr_offset.get(src.raw, 0)
                and not self._indexed_addr.get(src.raw)
                and self.reg(src) is None
                and not self._coupe("V2_NO_CHARGE_CHAINE_R16"))
            if src.raw in self._spill_off and not _chaine_tient \
                    and not (src.raw in self._ptr_reg
                             and dst_reg in ("XWA", "XBC", "XDE", "XHL",
                                             "XIX", "XIY", "XIZ")):
                off = self._spill_off[src.raw] + self._arg_depth
                if dst_reg in ("IX", "IY", "IZ") \
                        and (self._type_size(self._op_type(src)) or 2) == 1:
                    _sc = self._safe_scratch(evite=(dst_reg,))
                    ext = "exts" if self._signed_op(src) else "extz"
                    if self._scratch_habite(_sc, src.raw) \
                            and not self._coupe("V2_NO_OCTET_INDEX_DIRECT"):
                        self._emit(f"ld{TAB}{dst_reg},(XSP+0x{off:x})")
                        self._emit(f"{ext}{TAB}{dst_reg}")
                        return
                    _lo = self._BYTE_REG[_sc]
                    self._emit(f"ld{TAB}{_lo},(XSP+0x{off:x})")
                    self._emit(f"{ext}{TAB}{_sc}")
                    self._emit(f"ld{TAB}{dst_reg},{_sc}")
                    return
                if dst_reg in ("WA", "BC", "DE", "HL") \
                        and (self._type_size(self._op_type(src)) or 2) == 1 \
                        and not _genv("V2_NO_OCTET_SPILL_R16"):
                    ext = "exts" if self._signed_op(src) else "extz"
                    self._emit(f"ld{TAB}{self._BYTE_REG[dst_reg]},(XSP+0x{off:x})")
                    self._emit(f"{ext}{TAB}{dst_reg}")
                    return
                _lo16 = self._XLOW16.get(dst_reg)
                _sz = self._type_size(self._op_type(src)) or 2
                if _lo16 is not None and _sz in (1, 2) \
                        and not self._coupe("V2_NO_SPILL_ETROIT_XREG"):
                    ext = "exts" if self._signed_op(src) else "extz"
                    if _sz == 2:
                        self._emit(f"ld{TAB}{_lo16},(XSP+0x{off:x})")
                        self._emit(f"{ext}{TAB}{dst_reg}")
                        return
                    if _lo16 in ("WA", "BC", "DE", "HL"):
                        self._emit(f"ld{TAB}{self._BYTE_REG[_lo16]},(XSP+0x{off:x})")
                        self._emit(f"{ext}{TAB}{_lo16}")
                        self._emit(f"{ext}{TAB}{dst_reg}")
                        return
                self._emit(f"ld{TAB}{dst_reg},(XSP+0x{off:x})")
                return
            _ixa = getattr(self, "_indexed_addr", {}).get(src.raw)
            if _ixa is not None and _ixa[1] in ("WA", "BC", "DE", "HL")  \
                    and dst_reg in ("XWA", "XBC", "XDE", "XHL",
                                    "XIX", "XIY", "XIZ") \
                    and not self._coupe("V2_NO_INDEXE_MATERIALISE"):
                self._emit(f"lda{TAB}{dst_reg},{_ixa[0]}+{_ixa[1]}")
                if (self._XLOW16.get(dst_reg) == _ixa[1] or dst_reg == _ixa[0]) \
                        and not self._coupe("V2_NO_INDEXE_MATERIALISE_REPLI"):
                    _al = self._alias_zero(src.raw) | {src.raw}
                    for _k, _v in list(self._indexed_addr.items()):
                        if _k in _al or _v is _ixa:
                            self._indexed_addr[_k] = (dst_reg, None)
                return
            if _ixa is not None and _ixa[1] is None and _ixa[0] in self._XLOW16 \
                    and dst_reg in ("XWA", "XBC", "XDE", "XHL",
                                    "XIX", "XIY", "XIZ") \
                    and not self._coupe("V2_NO_INDEXE_REPLIE_LU"):
                if _ixa[0] != dst_reg:
                    self._emit(f"ld{TAB}{dst_reg},{_ixa[0]}")
                return
            if src.raw in self._ptr_reg \
                    and dst_reg in ("XWA", "XBC", "XDE", "XHL",
                                    "XIX", "XIY", "XIZ"):
                src_xreg = self._ptr_reg[src.raw]
                _lb = self._loaded_base.get(src_xreg)
                _ra = self.reg(src)
                _rax = (_ra if _ra and _ra.startswith("X")
                        else self._X_OF.get(_ra or ""))
                _t = self._x_tenu.get(src_xreg)
                _ivs = self.fl.intervals.get(src.raw)
                _ivt = self.fl.intervals.get(_t[0]) if _t is not None else None
                _perime = ((_lb is not None
                            and self._racine_ptr(_lb) != self._racine_ptr(src.raw))
                           or (_t is not None and _t[0] == src.raw
                               and self._x_ecrit.get(src_xreg, 0) != _t[1])
                           or (_t is not None and _t[0] != src.raw
                               and _ivs is not None and _ivt is not None
                               and _ivt.start > _ivs.start
                               and self._racine_ptr(_t[0]) != self._racine_ptr(src.raw)
                               and not self._coupe("V2_NO_CHAINE_PERIMEE_TENU_AUTRE")))
                if _perime and _t is not None and _t[0] == src.raw \
                        and self._x_ecrit.get(src_xreg, 0) == _t[1] \
                        and not self._coupe("V2_NO_TENU_FRAIS_PRIME"):
                    _perime = False
                if _perime and _rax and _rax != src_xreg \
                        and not self._coupe("V2_NO_CHAINE_PERIMEE_LUE"):
                    src_xreg = _rax
                if (not _perime or src_xreg == self._ptr_reg.get(src.raw)) \
                        and self._chaine_ecrasee_par_alloc(src, src_xreg):
                    _off = self._spill_off[src.raw] + self._arg_depth
                    self._emit(f"ld{TAB}{dst_reg},(XSP+0x{_off:x})")
                    return
                if self._jointure_sans_preuve(src, src_xreg):
                    _off = self._spill_off[src.raw] + self._arg_depth
                    self._emit(f"ld{TAB}{dst_reg},(XSP+0x{_off:x})")
                    return
                if src_xreg != dst_reg:
                    self._emit(f"ld{TAB}{dst_reg},{src_xreg}")
                return
            if self.reg(src) is None and src.raw in self._ptr_reg:
                src_xreg = self._ptr_reg[src.raw]
                lo_of = {"XWA": "WA", "XBC": "BC", "XDE": "DE", "XHL": "HL",
                         "XIX": "IX", "XIY": "IY", "XIZ": "IZ"}.get(src_xreg)
                if lo_of and dst_reg != lo_of:
                    self._emit(f"ld{TAB}{dst_reg},{lo_of}")
                return
            if src.kind in (OperandKind.TEMP, OperandKind.LOCAL) \
                    and not self._coupe("V2_NO_CHARGE_DEPUIS_CHAINE"):
                _x = self._ptr_reg.get(src.raw)
                if _x and self._XLOW16.get(_x) == dst_reg \
                        and not self._ptr_offset.get(src.raw, 0):
                    _lb = self._loaded_base.get(_x)
                    if _lb is not None and (
                            _lb == src.raw
                            or self._resolve_simple_source(src).raw == _lb):
                        return
                    _t = self._x_tenu.get(_x)
                    if _t is not None and _t[0] == src.raw \
                            and self._x_ecrit.get(_x, 0) == _t[1] \
                            and not self._coupe("V2_NO_CHARGE_CHAINE_TENU"):
                        return
                elif _x and _x in self._XLOW16 \
                        and dst_reg in ("WA", "BC", "DE", "HL") \
                        and self._XLOW16[_x] != dst_reg \
                        and not self._ptr_offset.get(src.raw, 0) \
                        and not self._indexed_addr.get(src.raw) \
                        and not self._coupe("V2_NO_CHARGE_CHAINE_PREUVE"):
                    _vrai = self._resolve_simple_source(src).raw
                    _ok = {src.raw, _vrai}
                    _t = self._x_tenu.get(_x)
                    if self._loaded_base.get(_x) in _ok and _t is not None \
                            and _t[0] in _ok \
                            and self._x_ecrit.get(_x, 0) == _t[1]:
                        self._emit(f"ld{TAB}{dst_reg},{self._XLOW16[_x]}")
                        return
            r = self.reg(src)
            _xp = self._x_prouve(src)
            if _xp is None and not self._coupe("V2_NO_SRC_CHAINE_PROUVEE_COPIE"):
                _xp = self._x_prouve_copie(src)
            if _xp in self._XLOW16 and not self._coupe("V2_NO_SRC_CHAINE_PROUVEE"):
                _lo = self._XLOW16[_xp]
                if self._banque_r16(r or "") != self._banque_r16(_lo):
                    r = _lo
            _B2W = {"A": "WA", "W": "WA", "C": "BC", "B": "BC",
                    "E": "DE", "D": "DE", "L": "HL", "H": "HL"}
            if dst_reg in _B2W and r in ("IX", "IY"):
                self._emit(f"ld{TAB}{_B2W[dst_reg]},{r}")
                return
            if dst_reg in self._BYTE_REG.values() and r in self._BYTE_REG:
                r = self._BYTE_REG[r]
            r16_to_x = self._X_OF
            if dst_reg in ("XWA", "XBC", "XDE", "XHL", "XIX", "XIY", "XIZ") \
                    and r in r16_to_x \
                    and (self._is_u32(src)
                         or (self._type_size(self._op_type(src)) or 0) == 4):
                r = r16_to_x[r]
            elif dst_reg in ("XWA", "XBC", "XDE", "XHL", "XIX", "XIY", "XIZ") \
                    and r in r16_to_x:
                lo = {"XWA": "WA", "XBC": "BC", "XDE": "DE",
                       "XHL": "HL", "XIX": "IX", "XIY": "IY",
                       "XIZ": "IZ"}.get(dst_reg)
                if lo is not None and r != lo:
                    self._emit(f"ld{TAB}{lo},{r}")
                ext = "exts" if self._signed_op(src) else "extz"
                if lo is not None and self._is_byte(src) \
                        and not self._coupe("V2_NO_ELARGI_OCTET_DEUX_TEMPS"):
                    self._emit(f"{ext}{TAB}{lo}")
                self._emit(f"{ext}{TAB}{dst_reg}")
                return
            x_to_lo = {"XWA": "WA", "XBC": "BC", "XDE": "DE", "XHL": "HL",
                       "XIX": "IX", "XIY": "IY", "XIZ": "IZ"}
            if dst_reg in ("WA", "BC", "DE", "HL", "IX", "IY", "IZ",
                            "A", "B", "C", "D", "E", "H", "L") \
                    and r in x_to_lo:
                src_lo = x_to_lo[r]
                if dst_reg in self._BYTE_REG.values():
                    src_byte = self._BYTE_REG.get(src_lo, src_lo)
                    if src_byte != dst_reg:
                        self._emit(f"ld{TAB}{dst_reg},{src_byte}")
                else:
                    if src_lo != dst_reg:
                        self._emit(f"ld{TAB}{dst_reg},{src_lo}")
                return
            _srcs = ("WA", "BC", "DE", "HL") + (
                () if self._coupe("V2_NO_CHARGE_OCTET_R16_INDEX")
                else ("IX", "IY", "IZ"))
            if dst_reg in ("WA", "BC", "DE", "HL") and r in _srcs \
                    and r != dst_reg \
                    and (self._type_size(self._op_type(src)) or 2) == 1 \
                    and not self._coupe("V2_NO_CHARGE_OCTET_R16"):
                self._emit(f"ld{TAB}{dst_reg},{r}")
                ext = "exts" if self._signed_op(src) else "extz"
                self._emit(f"{ext}{TAB}{dst_reg}")
                return
            if r != dst_reg:
                self._emit(f"ld{TAB}{dst_reg},{r}")
        elif src.kind == OperandKind.DEREF and src.base is not None:
            self._emit(f"ld{TAB}{dst_reg},{self._deref_addr(src.base)}")
        else:
            raise SelectError(f"load src non géré: {src.raw}")

    _ISR_SAVE = ["XIZ", "XIY", "XIX", "XHL", "XDE", "XBC", "XWA"]

    def select(self) -> list[str]:
        self._select_generic()
        if _debug_lignes():
            self._out_brut = list(self.out)
        self._fix_ext_byte_forms()
        self._peephole_relecture_inutile()
        self._peephole_add_copie_relue()
        self._peephole_octet_elargi_copie()
        self._peephole_elargi_aller_retour()
        self._peephole_base_copiee()
        self._peephole_add_vers_deplacement()
        self._peephole_op_neutre()
        self._peephole_zero_avant_extension()
        self._peephole_troncature_double()
        self._peephole_index_16()
        self._peephole_post_inc_copie()
        self._peephole_ext_avant_mul()
        self._peephole_copie_inutile()
        self._peephole_copie_renommee()
        self._peephole_copie_retour_appel()
        self._peephole_scratch_xwa()
        if not _genv("V2_NO_REPLI_2E_TOUR"):
            self._peephole_base_copiee()
            self._peephole_add_vers_deplacement()
        self._peephole_index_dans_acces()
        self._peephole_lda_sans_deplacement()
        self._peephole_ret_conditionnel()
        self._peephole_ld_aller_retour()
        self._out_avant_chaine = list(self.out)
        self._peephole_chaine_octet()
        return self.out

    def _peephole_ld_aller_retour(self) -> None:
        if _genv("V2_NO_LD_ALLER_RETOUR"):
            return
        pat = re.compile(r"^\tld\t(\w+),(\w+)$")
        i = 0
        while i + 1 < len(self.out):
            a, b = pat.match(self.out[i]), pat.match(self.out[i + 1])
            if a and b and a.group(1) == b.group(2) \
                    and a.group(2) == b.group(1):
                del self.out[i + 1]
                continue
            i += 1

    _BANC_X = {
        "XWA": ("XWA", "WA", "W", "A", "QWA", "QW", "QA"),
        "XBC": ("XBC", "BC", "B", "C", "QBC", "QB", "QC"),
        "XDE": ("XDE", "DE", "D", "E", "QDE", "QD", "QE"),
        "XHL": ("XHL", "HL", "H", "L", "QHL", "QH", "QL"),
        "XIX": ("XIX", "IX", "IXL", "IXH", "QIX", "QIXL", "QIXH"),
        "XIY": ("XIY", "IY", "IYL", "IYH", "QIY", "QIYL", "QIYH"),
        "XIZ": ("XIZ", "IZ", "IZL", "IZH", "QIZ", "QIZL", "QIZH"),
    }
    _SAUTS = ("j", "jr", "jrl", "jp", "djnz", "cal", "call", "calr", "ret",
              "reti", "retd", "swi", "halt")
    _POSE_DRAPEAUX = ("cp", "cpb", "cpw", "add", "addb", "addw", "sub", "subb",
                      "subw", "and", "andb", "andw", "or", "orb", "orw", "xor",
                      "xorb", "xorw", "neg")
    _DRAPEAUX_NEUTRES = ("ld", "ldb", "ldw", "lda", "push", "pushw", "extz",
                         "exts")

    def _sans_valeur_rendue(self) -> bool:
        c = getattr(self, "_sans_valeur_rendue_c", None)
        if c is not None and c[0] is self.fn:
            return c[1]
        fn = getattr(self, "fn", None)
        if fn is None:
            return False
        r = not any(type(it).__name__ == "InlineAsm"
                    or getattr(getattr(it, a, None), "kind", None) == OperandKind.RETREG
                    for it in fn.body for a in ("a1", "a2", "re"))
        self._sans_valeur_rendue_c = (fn, r)
        return r

    def _x_mort_apres(self, xt: str, j: int,
                      parties: tuple = ("lo", "hi")) -> bool:
        banc = self._BANC_X[xt]
        lo16 = banc[1]
        mot = re.compile(r"\b(%s)\b" % "|".join(banc))
        labels = getattr(self, "_labels_idx", None)
        if labels is None or labels[0] is not self.out \
                or labels[1] != len(self.out):
            idx = {}
            for k, l in enumerate(self.out):
                m = re.match(r"^(\w+):", l)
                if m:
                    idx[m.group(1)] = k
            self._labels_idx = labels = (self.out, len(self.out), idx)
        idx = labels[2]
        a_voir = [(j, frozenset(parties))]
        vus = set()
        pas = 0
        while a_voir:
            k, vivant = a_voir.pop()
            while True:
                if (k, vivant) in vus:
                    break
                vus.add((k, vivant))
                pas += 1
                if pas > (2000 if _genv("V2_PLAFOND_MORT_FIXE")
                          else max(2000, 4 * len(self.out))) \
                        or k >= len(self.out):
                    return False
                l = self.out[k]
                k += 1
                if "\n" in l:
                    return False
                if not l.startswith("\t"):
                    continue
                s = l.strip()
                mn, _, ops = s.partition("\t")
                ops = ops.split(";")[0].strip()
                if mn in ("j", "jr", "jrl"):
                    cc, _, cible = ops.rpartition(",")
                    if cible not in idx:
                        return False
                    if cc:
                        a_voir.append((idx[cible], vivant))
                        continue
                    k = idx[cible]
                    continue
                if mn == "ret" and not ops:
                    if xt in ("XWA", "XBC", "XDE"):
                        break
                    if xt == "XHL" and self._sans_valeur_rendue() \
                            and not self.fn.is_interrupt \
                            and not self._coupe("V2_NO_XHL_MORT_VOID"):
                        break
                    if _abi_ixiy() and xt in ("XIX", "XIY") \
                            and not self.fn.is_interrupt:
                        break
                    return False
                if mn == "cal" and re.fullmatch(r"_\w+", ops) \
                        and ops not in _asm_publics():
                    if xt in ("XWA", "XBC", "XDE", "XHL"):
                        break
                    continue
                if xt == "XBC" and mn in ("ldir", "ldirw", "lddr", "lddrw", "ldi", "ldiw",
                                          "ldd", "lddw", "cpir", "cpirw", "cpdr", "cpdrw",
                                          "cpi", "cpiw", "cpd", "cpdw") \
                        and not self._coupe("V2_NO_BLOC_LIT_BC"):
                    return False
                if mn in self._SAUTS or (mn == "pop" and ops == "SR"):
                    return False
                noms = set(mot.findall(ops))
                if not noms:
                    continue
                dst, _, src = ops.partition(",")
                src_lit = bool(mot.search(src))
                if mn in ("ld", "lda", "pop") and not src_lit:
                    if dst == xt:
                        break
                    if mn == "ld" and dst == lo16:
                        vivant = vivant - {"lo"}
                        continue
                    if mn == "ld" and dst == banc[4] \
                            and not self._coupe("V2_NO_Q_ECRIT_MORT"):
                        vivant = vivant - {"hi"}
                        if not vivant:
                            break
                        continue
                    if mn == "ld" and dst == self._BYTE_REG.get(lo16) \
                            and "lo" in vivant:
                        vivant = vivant | {"octet_neuf"}
                        continue
                if mn in ("extz", "exts") and ops == lo16 \
                        and "octet_neuf" in vivant:
                    vivant = vivant - {"lo", "octet_neuf"}
                    if not vivant:
                        break
                    continue
                if mn in ("extz", "exts") and ops == xt and "lo" not in vivant:
                    break
                if mn in ("mul", "muls") and dst == xt and not src_lit:
                    if "lo" in vivant:
                        return False
                    break
                if mn in ("mul", "muls") and dst == lo16 and not src_lit:
                    if "octet_neuf" in vivant:
                        vivant = vivant - {"lo", "octet_neuf"}
                        if not vivant:
                            break
                        continue
                    if "lo" in vivant:
                        return False
                    continue
                lus = set()
                for n in noms:
                    lus.add("hi" if n.startswith(("X", "Q")) else "lo")
                    if n.startswith("X"):
                        lus.add("lo")
                if lus & vivant:
                    return False
        return True

    def _drapeaux_morts_apres(self, j: int) -> bool:
        suit = not _genv("V2_NO_DRAPEAUX_SUIT_SAUTS")
        idx = None
        vus = set()
        k = j
        while k < len(self.out):
            if k in vus:
                return False
            vus.add(k)
            l = self.out[k]
            k += 1
            s = l.strip()
            if not l.startswith("\t") or s.endswith(":"):
                if suit and re.match(r"^\w+:", l) and "\n" not in l:
                    continue
                return False
            mn, _, ops = s.partition("\t")
            if suit and mn in ("j", "jr", "jrl") and "," not in ops:
                if idx is None:
                    idx = {m.group(1): n for n, ll in enumerate(self.out)
                           if (m := re.match(r"^(\w+):", ll))}
                cible = ops.split(";")[0].strip()
                if cible not in idx:
                    return False
                k = idx[cible]
                continue
            if mn in self._POSE_DRAPEAUX:
                return True
            if mn in ("sll", "srl", "sla", "sra", "rlc", "rrc") \
                    and not _genv("V2_NO_DECALAGE_POSE_DRAPEAUX"):
                return True
            if mn == "ret" and not ops.split(";")[0].strip():
                return True
            if mn not in self._DRAPEAUX_NEUTRES:
                return False
        return False

    _MODIFIE_DERNIER = ("inc", "dec", "incb", "decb", "incw", "decw", "sll",
                        "srl", "sla", "sra", "rl", "rr", "rlc", "rrc", "extz",
                        "exts", "neg", "cpl", "res", "set", "chg", "tset",
                        "scc", "daa", "mirr", "bs1f", "bs1b", "paa", "link",
                        "unlk", "minc1", "minc2", "minc4", "mdec1", "mdec2",
                        "mdec4", "rld", "rrd")

    def _peephole_copie_inutile(self) -> None:
        if _genv("V2_NO_COPIE_INUTILE"):
            return
        from asm900.encoder import encode_line, Unsupported
        r16 = ("WA", "BC", "DE", "HL", "IX", "IY", "IZ")
        _q = not self._coupe("V2_NO_COPIE_INUTILE_Q")
        r1s = r16 + (tuple("Q" + r for r in r16) if _q else ())
        cp = re.compile(r"^\tld\t(%s),(%s)$" % ("|".join(r1s), "|".join(r16)))
        i = 0
        while i < len(self.out):
            m = cp.match(self.out[i])
            if not m or m.group(1) == m.group(2):
                i += 1
                continue
            r1, r2 = m.group(1), m.group(2)
            x1, p1 = ("X" + r1[1:], "hi") if r1.startswith("Q") else ("X" + r1, "lo")
            b1 = re.compile(r"\b(%s)\b" % "|".join(self._BANC_X[x1]))
            b2 = re.compile(r"\b(%s)\b" % "|".join(self._BANC_X["X" + r2]))
            usages, ok, fin = [], True, None
            j = i + 1
            while j < len(self.out):
                l = self.out[j]
                s = l.strip()
                if not l.startswith("\t") or "\n" in l:
                    break
                mn, _, ops = s.partition("\t")
                ops = ops.split(";")[0].strip()
                if mn in self._SAUTS or mn.startswith(("ldi", "ldd", "cpi", "cpd")):
                    break
                dst, _, src = ops.partition(",")
                if mn in self._MODIFIE_DERNIER and (b1.search(ops)
                                                    or b2.search(ops)):
                    ok = False
                    break
                if b2.search(dst) or (mn in ("pop", "ex") and b2.search(ops)):
                    if _q and usages and not b1.search(ops) \
                            and mn not in ("pop", "ex"):
                        fin = "r2_ecrit"
                        break
                    ok = False
                    break
                if b1.search(ops):
                    if mn == "ld" and dst == r1 and not b1.search(src):
                        fin = "redefini"
                        break
                    if not b1.search(dst) and set(b1.findall(src)) == {r1} \
                            and mn not in ("ex", "push", "pop"):
                        usages.append(j)
                        j += 1
                        continue
                    ok = False
                    break
                j += 1
            if ok and usages and (fin == "redefini" or self._x_mort_apres(
                    x1, j, (p1,))):
                neufs = {}
                for u in usages:
                    l = self.out[u]
                    tete, _, reste = l.partition(",")
                    n = tete + "," + re.sub(r"\b%s\b" % r1, r2, reste)
                    try:
                        encode_line(n.split(";")[0].strip().replace("\t", " "))
                    except (Unsupported, Exception):
                        neufs = None
                        break
                    neufs[u] = n
                if neufs:
                    for u, n in neufs.items():
                        self.out[u] = n
                    del self.out[i]
                    continue
            i += 1

    def _peephole_copie_renommee(self) -> None:
        if _genv("V2_NO_COPIE_RENOMMEE"):
            return
        from asm900.encoder import encode_line, Unsupported
        xs_ = "XWA|XBC|XDE|XHL|XIX|XIY|XIZ"
        cp = re.compile(r"^\tld\t(%s),(%s)$" % (xs_, xs_))
        i = 0
        while i < len(self.out):
            m = cp.match(self.out[i])
            if not m or m.group(1) == m.group(2):
                i += 1
                continue
            xt, xs = m.group(1), m.group(2)
            bt = re.compile(r"\b(%s)\b" % "|".join(self._BANC_X[xt]))
            bs = re.compile(r"\b(%s)\b" % "|".join(self._BANC_X[xs]))
            fen, ok, j = [], True, i + 1
            while j < len(self.out):
                l = self.out[j]
                s = l.strip()
                if not l.startswith("\t") or "\n" in l:
                    break
                mn = s.split("\t")[0]
                if mn in self._SAUTS or mn.startswith(("ldi", "ldd", "cpi", "cpd")) \
                        or mn in ("push", "pop", "ex"):
                    break
                corps = s.split(";")[0]
                if bs.search(corps):
                    ok = bool(fen) and self._x_mort_apres(xt, j)
                    break
                if bt.search(corps):
                    if set(bt.findall(corps)) != {xt}:
                        ok = False
                        break
                    fen.append(j)
                j += 1
            if not (ok and fen and self._x_mort_apres(xs, i + 1)
                    and self._x_mort_apres(xt, j)):
                i += 1
                continue
            neufs = {}
            for u in fen:
                n = re.sub(r"\b%s\b" % xt, xs, self.out[u])
                try:
                    encode_line(n.split(";")[0].strip().replace("\t", " "))
                except (Unsupported, Exception):
                    neufs = None
                    break
                neufs[u] = n
            if not neufs:
                i += 1
                continue
            for u, n in neufs.items():
                self.out[u] = n
            del self.out[i]

    def _peephole_zero_avant_extension(self) -> None:
        if _genv("V2_NO_ZERO_AVANT_EXTENSION"):
            return
        octets = {"XWA": ("A", "WA"), "XBC": ("C", "BC"), "XDE": ("E", "DE"), "XHL": ("L", "HL")}
        i = 0
        while i + 3 < len(self.out):
            l0 = self.out[i].strip().replace(TAB, " ")
            m0 = re.fullmatch(r"ld (X(?:WA|BC|DE|HL)),0x0", l0)
            if m0:
                xr = m0.group(1)
                b, r16 = octets[xr]
                l1 = self.out[i + 1].strip().replace(TAB, " ")
                l2 = self.out[i + 2].strip().replace(TAB, " ")
                l3 = self.out[i + 3].strip().replace(TAB, " ")
                m1 = re.fullmatch(r"ld " + b + r",(.+)", l1)
                m3 = re.fullmatch(r"muls? " + xr + r",(.+)", l3)
                _mul_ok = m3 is not None and not _genv("V2_NO_ZERO_AVANT_MUL") \
                    and self._banque_r16(r16) not in {
                        self._banque_r16(t) for t in re.findall(r"[A-Z][A-Z0-9]*", m3.group(1))
                        if self._banque_r16(t)}
                if m1 and l2 == f"extz {r16}" and (l3 in (f"exts {xr}", f"extz {xr}")
                                                    or _mul_ok):
                    src = m1.group(1)
                    lus = {self._banque_r16(t) for t in re.findall(r"[A-Z][A-Z0-9]*", src)
                           if self._banque_r16(t)}
                    if self._banque_r16(r16) not in lus:
                        del self.out[i]
                        continue
            i += 1

    def _peephole_troncature_double(self) -> None:
        if self._coupe("V2_NO_TRONCATURE_DOUBLE"):
            return
        lo8 = {"WA": "A", "BC": "C", "DE": "E", "HL": "L"}
        x_de = self._X_OF
        i = 0
        while i + 3 < len(self.out):
            l0 = self.out[i].strip().replace(TAB, " ")
            m0 = re.fullmatch(r"ld (WA|BC|DE|HL),(WA|BC|DE|HL)", l0)
            if m0 and m0.group(1) != m0.group(2):
                r1, r2 = m0.group(1), m0.group(2)
                if [self.out[i + k].strip().replace(TAB, " ") for k in (1, 2, 3)] == [
                        f"extz {r1}", f"ld {lo8[r2]},{lo8[r1]}", f"extz {r2}"] \
                        and self._x_mort_apres(x_de[r1], i + 4, ("lo",)):
                    self.out[i:i + 4] = [f"{TAB}extz{TAB}{r2}"]
                    continue
            i += 1

    _RE_MEM_CHAINE = r"\((?:XSP\+0x[0-9a-f]+|_\w+(?: \+ 0x[0-9a-f]+)?)\)"

    def _chaine_octet(self, i: int):
        R16 = ("WA", "BC", "DE", "HL")
        lo = {"WA": "A", "BC": "C", "DE": "E", "HL": "L"}
        hi = {"WA": "W", "BC": "B", "DE": "D", "HL": "H"}
        octet = {v: (k, 0) for k, v in lo.items()} | {v: (k, 1) for k, v in hi.items()}
        mem = self._RE_MEM_CHAINE
        val = {r: [(r, 0), (r, 1)] for r in R16}
        ecrits, meilleur = set(), None
        k = i
        while k < len(self.out) and k - i < 10:
            s = self.out[k].strip().replace(TAB, " ")
            m = re.fullmatch(r"ld (WA|BC|DE|HL),(WA|BC|DE|HL)", s)
            m2 = re.fullmatch(r"ld (WA|BC|DE|HL),(" + mem + ")", s)
            m3 = re.fullmatch(r"ld ([ACELWBDH]),([ACELWBDH])", s)
            m4 = re.fullmatch(r"ld ([ACEL]),(" + mem + ")", s)
            m5 = re.fullmatch(r"extz (WA|BC|DE|HL)", s)
            if m:
                val[m.group(1)] = list(val[m.group(2)])
                ecrits.add(m.group(1))
            elif m2 and k == i:
                val[m2.group(1)] = [(m2.group(2), 0), (m2.group(2), 1)]
                ecrits.add(m2.group(1))
            elif m3:
                (ra, ba), (rb, bb) = octet[m3.group(1)], octet[m3.group(2)]
                val[ra][ba] = val[rb][bb]
                ecrits.add(ra)
            elif m4 and k == i:
                ra, _ = octet[m4.group(1)]
                val[ra][0] = (m4.group(2), 0)
                ecrits.add(ra)
            elif m5:
                rf = m5.group(1)
                val[rf][1] = "0"
                ecrits.add(rf)
                src = val[rf][0]
                if src != "0" and src[1] == 0:
                    s0 = src[0]
                    if s0 == rf:
                        rep = [f"{TAB}extz{TAB}{rf}"]
                    elif s0 in R16:
                        rep = [f"{TAB}ld{TAB}{lo[rf]},{lo[s0]}", f"{TAB}extz{TAB}{rf}"]
                    else:
                        rep = [f"{TAB}ld{TAB}{lo[rf]},{s0}", f"{TAB}extz{TAB}{rf}"]
                        if k - i + 1 <= 3 and not _genv("V2_CHAINE_OCTET_MEM3"):
                            rep = None
                    if rep is not None and len(rep) < k - i + 1:
                        meilleur = (k, rep, set(ecrits) - {rf})
            else:
                break
            k += 1
        return meilleur

    def _peephole_chaine_octet(self) -> None:
        if self._coupe("V2_NO_CHAINE_OCTET"):
            return
        _seul = _genv("V2_CHAINE_OCTET_SEUL")
        if _seul is not None and self.fn.name not in _seul.split(","):
            return
        _rangs = _genv("V2_CHAINE_OCTET_RANGS")
        _rangs = None if _rangs is None else {int(x) for x in _rangs.split(",") if x}
        rang = 0
        i = 0
        while i < len(self.out):
            r = self._chaine_octet(i)
            if r is not None:
                j, rep, morts = r
                if all(self._x_mort_apres(self._X_OF[x], j + 1, ("lo",)) for x in morts):
                    rang += 1
                    if _rangs is not None and (rang - 1) not in _rangs:
                        i = j + 1
                        continue
                    self.out[i:j + 1] = rep
                    continue
            i += 1

    _SCRATCH_SURS = ("ld", "ldb", "ldw", "lda", "extz", "exts", "add", "adc", "sub",
                     "sbc", "and", "or", "xor", "cp", "cpb", "cpw", "inc", "dec", "sll",
                     "sla", "srl", "sra", "mul", "muls", "neg", "cpl", "res", "set",
                     "bit", "addw", "subw", "andw", "orw", "xorw")

    def _peephole_scratch_xwa(self) -> None:
        if self._coupe("V2_NO_SCRATCH_XWA"):
            return
        from asm900.encoder import encode_line, Unsupported
        bx = self._BANC_X
        r16_de = {}
        for x, noms in bx.items():
            r16_de[noms[1]] = (x, "lo")
            r16_de[noms[4]] = (x, "hi")
        cands = ["XBC", "XDE", "XHL"] + (["XIX", "XIY"] if _abi_ixiy() else [])
        tok_wa = re.compile(r"\b(%s)\b" % "|".join(bx["XWA"]))
        sauv_b = re.compile(r"^\tld\t(\w+),WA$")
        i = 0
        while i < len(self.out) - 2:
            l0 = self.out[i]
            mode, rs = None, None
            if l0 == "\tpush\tXWA":
                mode = "A"
            else:
                mb = sauv_b.match(l0)
                if mb and mb.group(1) in r16_de and mb.group(1) != "WA":
                    mode, rs = "B", mb.group(1)
            if mode is None:
                i += 1
                continue
            fin = "\tpop\tXWA" if mode == "A" else f"\tld\tWA,{rs}"
            rs_re = (re.compile(r"\b(%s)\b" % "|".join(bx[r16_de[rs][0]]))
                     if rs else None)
            j, ok = i + 1, True
            while j < len(self.out) and self.out[j] != fin:
                l = self.out[j]
                mn = l.strip().split("\t")[0]
                if not l.startswith("\t") or "\n" in l or mn not in self._SCRATCH_SURS \
                        or (rs_re and rs_re.search(l)) \
                        or re.search(r"\bXSP\b(?!\+(0x[0-9a-f]+|\d+))", l):
                    ok = False
                    break
                j += 1
            if not ok or j >= len(self.out) or j == i + 1:
                i += 1
                continue
            corps = self.out[i + 1:j]
            _sv = self.out[j]
            self.out[j] = "\tld\tXWA,0x0"
            try:
                scratch_pur = self._x_mort_apres("XWA", i + 1)
            finally:
                self.out[j] = _sv
            if not scratch_pur or not any(tok_wa.search(l) for l in corps):
                i += 1
                continue
            if mode == "B" and not self._x_mort_apres("XWA", j + 1, ("hi",)):
                i += 1
                continue
            cites = lambda x: any(re.search(r"\b(%s)\b" % "|".join(bx[x]), l) for l in corps)
            xf, saute_copie = None, False
            for x in cands:
                if not cites(x) and self._x_mort_apres(x, i + 1):
                    xf = x
                    break
            if xf is None:
                mc = re.fullmatch(r"\tld\tWA,(BC|DE|HL)", corps[0])
                if mc:
                    x = r16_de[mc.group(1)][0]
                    if not any(re.search(r"\b(%s)\b" % "|".join(bx[x]), l) for l in corps[1:]) \
                            and self._x_mort_apres(x, i + 2):
                        xf, saute_copie = x, True
            if xf is None:
                i += 1
                continue
            def _roles(x):
                n = bx[x]
                if x in ("XIX", "XIY", "XIZ"):
                    return {"X": n[0], "R": n[1], "lo": n[2], "hi": n[3],
                            "Q": n[4], "Qlo": n[5], "Qhi": n[6]}
                return {"X": n[0], "R": n[1], "hi": n[2], "lo": n[3],
                        "Q": n[4], "Qhi": n[5], "Qlo": n[6]}
            _rw, _rf = _roles("XWA"), _roles(xf)
            carte = {_rw[k]: _rf[k] for k in _rw}
            neuf = []
            for l in (corps[1:] if saute_copie else corps):
                n = tok_wa.sub(lambda m: carte[m.group(1)], l)
                if mode == "A":
                    def _dep(m):
                        d = int(m.group(1), 0) - 4
                        if d < 0:
                            raise ValueError
                        return f"XSP+0x{d:x}"
                    try:
                        n = re.sub(r"XSP\+(0x[0-9a-f]+|\d+)", _dep, n)
                    except ValueError:
                        neuf = None
                        break
                try:
                    encode_line(n.split(";")[0].strip().replace(TAB, " "))
                except (Unsupported, Exception):
                    neuf = None
                    break
                neuf.append(n)
            if neuf is None:
                i += 1
                continue
            garde_sauv = mode == "B" and not self._x_mort_apres(
                r16_de[rs][0], j + 1, (r16_de[rs][1],))
            self.out[i:j + 1] = ([l0] if garde_sauv else []) + neuf
            i += 1

    def _peephole_index_dans_acces(self) -> None:
        if self._coupe("V2_NO_INDEX_DANS_ACCES"):
            return
        from asm900.encoder import encode_line, Unsupported
        xr = r"X(?:WA|BC|DE|HL|IX|IY|IZ)"
        p0 = re.compile(r"^\tlda\t(%s),(XSP\+(?:0x[0-9a-f]+|\d+)|_\w+(?: \+ 0x[0-9a-f]+)?)$" % xr)
        p1 = re.compile(r"^\tlda\t(%s),\1\+(WA|BC|DE|HL|IX|IY|IZ)$" % xr)
        i = 0
        while i + 2 < len(self.out):
            m0 = p0.match(self.out[i])
            m1 = p1.match(self.out[i + 1]) if m0 else None
            if not (m0 and m1 and m1.group(1) == m0.group(1)):
                i += 1
                continue
            xb, base, r = m0.group(1), m0.group(2), m1.group(2)
            if r in self._BANC_X[xb]:
                i += 1
                continue
            l2 = self.out[i + 2]
            mn = l2.strip().split("\t")[0]
            acc = re.compile(r"\(%s(?:\+(0x[0-9a-f]+|\d+))?\)" % xb)
            trouves = acc.findall(l2)
            hors = acc.sub("", l2)
            if not l2.startswith("\t") or "\n" in l2 or mn in self._SAUTS \
                    or len(trouves) != 1 \
                    or re.search(r"\b(%s)\b" % "|".join(self._BANC_X[xb]), hors) \
                    or not self._x_mort_apres(xb, i + 3):
                i += 1
                continue
            d = int(trouves[0], 0) if trouves[0] else 0
            if base.startswith("XSP+"):
                nb = f"XSP+0x{int(base[4:], 0) + d:x}"
            else:
                sym, _, k = base.partition(" + ")
                tot = (int(k, 0) if k else 0) + d
                nb = f"{sym} + 0x{tot:x}" if tot else sym
            n0 = f"\tlda\t{xb},{nb}"
            n2 = acc.sub(f"({xb}+{r})", l2)
            try:
                for n in (n0, n2):
                    encode_line(n.split(";")[0].strip().replace(TAB, " "))
            except (Unsupported, Exception):
                i += 1
                continue
            self.out[i:i + 3] = [n0, n2]
            i += 1

    def _peephole_index_16(self) -> None:
        if _genv("V2_NO_INDEX_16"):
            return
        x_de = self._X_OF
        i = 0
        while i + 1 < len(self.out):
            m0 = re.fullmatch(r"\textz\t(WA|BC|DE|HL)", self.out[i])
            if m0:
                r16 = m0.group(1)
                xr = x_de[r16]
                if self.out[i + 1] in (f"\texts\t{xr}", f"\textz\t{xr}"):
                    m2 = re.fullmatch(r"\tsll\t(0x[0-7]|[0-7]),%s" % xr,
                                      self.out[i + 2]) if i + 2 < len(self.out) else None
                    apres = i + 3 if m2 else i + 2
                    if self._x_mort_apres(xr, apres, ("hi",)):
                        if m2:
                            self.out[i + 2] = f"\tsll\t{m2.group(1)},{r16}"
                        del self.out[i + 1]
            i += 1

    def _peephole_op_neutre(self) -> None:
        if _genv("V2_NO_OP_NEUTRE"):
            return
        pat = re.compile(r"^\t(add|sub|or|xor|addw|subw|orw|xorw)\t"
                         r"(X?(?:WA|BC|DE|HL|IX|IY|IZ)|[AWBCDEHL]),0x0$")
        i = 0
        while i < len(self.out):
            if pat.match(self.out[i]) and self._drapeaux_morts_apres(i + 1):
                del self.out[i]
                continue
            i += 1

    def _peephole_post_inc_copie(self) -> None:
        if self._coupe("V2_NO_POST_INC_COPIE"):
            return
        from asm900.encoder import encode_line, Unsupported
        xr = r"X(?:WA|BC|DE|HL|IX|IY|IZ)"
        cp = re.compile(r"^\tld\t(%s),(%s)$" % (xr, xr))
        inc = re.compile(r"^\tinc\t(0x[124]|[124]),(%s)$" % xr)
        rupture = re.compile(
            r"^\t(j|jr|jrl|jp|cal|call|calr|ret|reti|retd|djnz|swi)\b")
        i = 0
        while i < len(self.out) - 2:
            m = cp.match(self.out[i])
            mi = inc.match(self.out[i + 1]) if m else None
            if not (m and mi and mi.group(2) == m.group(2)
                    and m.group(1) != m.group(2)):
                i += 1
                continue
            xt, xs, k = m.group(1), m.group(2), int(mi.group(1), 0)
            fam_t = self._BANC_X[xt]
            fam_s = self._BANC_X[xs]
            mot = re.compile(r"\b(%s)\b" % "|".join(fam_t + fam_s))
            j, trouve = i + 2, None
            while j < len(self.out):
                l = self.out[j]
                if not l.startswith("\t") or rupture.match(l) or "\n" in l:
                    break
                corps = l.split(";")[0]
                if f"({xt})" in corps:
                    trouve = j
                    break
                if mot.search(corps):
                    break
                j += 1
            if trouve is None:
                i += 1
                continue
            l = self.out[trouve]
            corps = l.split(";")[0]
            mm = re.match(r"^\t(ld|ldb|ldw|ldl)\t(.+)$", corps)
            ops = [o.strip() for o in mm.group(2).split(",")] if mm else []
            if len(ops) != 2 or ops.count(f"({xt})") != 1:
                i += 1
                continue
            autre = ops[1] if ops[0] == f"({xt})" else ops[0]
            taille = {"ldb": 1, "ldw": 2, "ldl": 4}.get(mm.group(1)) \
                or _TAILLE_REG.get(autre)
            if autre == xt and ops[0] == autre:
                parties = ()
            elif autre == fam_t[1] and ops[0] == autre:
                parties = ("hi",)
            else:
                parties = ("lo", "hi")
                if re.search(r"\b(%s)\b" % "|".join(fam_t), autre):
                    i += 1
                    continue
            if taille != k or autre.startswith("(") \
                    or re.search(r"\b(%s)\b" % "|".join(fam_s), autre) \
                    or (parties and not self._x_mort_apres(xt, trouve + 1,
                                                           parties)):
                i += 1
                continue
            neuf = l.replace(f"({xt})", f"({xs}+:{k})", 1)
            try:
                encode_line(neuf.split(";")[0].strip().replace("\t", " "))
            except (Unsupported, Exception):
                i += 1
                continue
            self.out[trouve] = neuf
            del self.out[i:i + 2]

    def _peephole_ext_avant_mul(self) -> None:
        if self._coupe("V2_NO_EXT_AVANT_MUL"):
            return
        ext = re.compile(r"^\t(?:exts|extz)\t(X(?:WA|BC|DE|HL|IX|IY|IZ))$")
        mul = re.compile(r"^\t(?:mul|muls)\t(X(?:WA|BC|DE|HL|IX|IY|IZ)),")
        i = 0
        while i < len(self.out) - 1:
            m, m2 = ext.match(self.out[i]), mul.match(self.out[i + 1])
            if m and m2 and m.group(1) == m2.group(1):
                del self.out[i]
                continue
            i += 1

    def _peephole_base_copiee(self) -> None:
        _nom = getattr(getattr(self, "fn", None), "name", None)
        _no = _genv("V2_NO_BASE_COPIEE", "")
        if _no and (_no == "1" or _nom in _no.split(",")):
            return
        _seul = _genv("V2_BASE_COPIEE", "")
        if _seul and _seul != "1" and _nom not in _seul.split(","):
            return
        from asm900.encoder import encode_line, Unsupported
        cp = re.compile(r"^\tld\t(X(?:WA|BC|DE|HL|IX|IY|IZ)),"
                        r"(X(?:WA|BC|DE|HL|IX|IY|IZ))$")
        ad = re.compile(r"^\tadd\t(X\w+),(0x[0-9a-f]+|\d+)$")
        i = 0
        while i < len(self.out) - 1:
            m = cp.match(self.out[i])
            if not m or m.group(1) == m.group(2):
                i += 1
                continue
            xt, xs = m.group(1), m.group(2)
            k, j = 0, i + 1
            ma = ad.match(self.out[j])
            if ma and ma.group(1) == xt:
                k, j = int(ma.group(2), 0), j + 1
            if not self._coupe("V2_NO_BASE_COPIEE_INTERCALEE"):
                _bancs = re.compile(r"\b(%s)\b" % "|".join(
                    self._BANC_X[xt] + self._BANC_X[xs]))
                _mns = ("ld", "ldb", "ldw", "lda")
                if k == 0 and not self._coupe("V2_NO_BASE_COPIEE_EXT"):
                    _mns += ("extz", "exts")
                while j < len(self.out) - 1 and self.out[j].startswith("\t") \
                        and "\n" not in self.out[j] \
                        and self.out[j].strip().split("\t")[0] in _mns \
                        and not _bancs.search(self.out[j]):
                    j += 1
            if j >= len(self.out):
                break
            l = self.out[j]
            s = l.strip()
            mn = s.split("\t")[0]
            acc = re.compile(r"\(%s(?:\+(0x[0-9a-f]+|\d+))?\)" % xt)
            hors = acc.sub("", l)
            if not l.startswith("\t") or mn in self._SAUTS \
                    or not acc.search(l) \
                    or re.search(r"\b(%s)\b" % "|".join(self._BANC_X[xt]), hors):
                i += 1
                continue

            def _rempl(mm):
                d = k + (int(mm.group(1), 0) if mm.group(1) else 0)
                return f"({xs}+0x{d:x})" if d else f"({xs})"
            neuf = acc.sub(_rempl, l)
            ok = all(0 <= k + (int(mm.group(1), 0) if mm.group(1) else 0) <= 0x7f
                     for mm in acc.finditer(l))
            if ok and self._x_mort_apres(xt, j + 1) \
                    and (k == 0 or mn in self._POSE_DRAPEAUX
                         or self._drapeaux_morts_apres(j + 1)):
                try:
                    encode_line(neuf.split(";")[0].strip().replace("\t", " "))
                except (Unsupported, Exception):
                    ok = False
                if ok:
                    _deb = i + (2 if k or (ma and ma.group(1) == xt) else 1)
                    self.out[i:j + 1] = self.out[_deb:j] + [neuf]
                    continue
            i += 1

    def _peephole_add_copie_relue(self) -> None:
        if self._coupe("V2_NO_ADD_COPIE_RELUE"):
            return
        from asm900.encoder import encode_line, Unsupported
        xr = r"(X(?:WA|BC|DE|HL|IX|IY|IZ))"
        ld = re.compile(r"^\tld\t%s,(\(XSP(?:\+0x[0-9a-f]+)?\))$" % xr)
        ad = re.compile(r"^\tadd\t%s,(0x[0-9a-f]+|\d+)$" % xr)
        cp = re.compile(r"^\tld\t%s,%s$" % (xr, xr))
        i = 0
        while i + 3 < len(self.out):
            m0 = ld.match(self.out[i])
            m1 = ad.match(self.out[i + 1]) if m0 else None
            m2 = cp.match(self.out[i + 2]) if m1 else None
            if not m2:
                i += 1
                continue
            xa, mem = m0.group(1), m0.group(2)
            xt = m2.group(1)
            k = int(m1.group(2), 0)
            if m1.group(1) != xa or m2.group(2) != xa or xt == xa \
                    or self.out[i + 3] != self.out[i] or k > 0x7fff \
                    or not self._drapeaux_morts_apres(i + 4):
                i += 1
                continue
            neuf = f"\tlda\t{xt},{xa}+0x{k:x}"
            try:
                encode_line(neuf.strip().replace("\t", " "))
            except (Unsupported, Exception):
                i += 1
                continue
            self.out[i + 1:i + 4] = [neuf]
            i += 1

    def _peephole_octet_elargi_copie(self) -> None:
        if self._coupe("V2_NO_OCTET_ELARGI_COPIE"):
            return
        from asm900.encoder import encode_line, Unsupported
        r16 = r"(WA|BC|DE|HL|IX|IY|IZ)"
        l0 = re.compile(r"^\tld\tA,(\([^():]+\))$")
        l1 = re.compile(r"^\tld\t(\w+),A$")
        l2 = re.compile(r"^\textz\t%s$" % r16)
        l3 = re.compile(r"^\tld\t%s,%s$" % (r16, r16))
        i = 0
        while i + 3 < len(self.out):
            m0 = l0.match(self.out[i])
            m1 = l1.match(self.out[i + 1]) if m0 else None
            m2 = l2.match(self.out[i + 2]) if m1 else None
            m3 = l3.match(self.out[i + 3]) if m2 else None
            if not m3:
                i += 1
                continue
            r, r2 = m2.group(1), m3.group(1)
            if self._BYTE_REG.get(r) != m1.group(1) or m3.group(2) != r \
                    or r in ("WA", r2) \
                    or not self._x_mort_apres("X" + r, i + 4, ("lo",)) \
                    or (r2 != "WA"
                        and not self._x_mort_apres("XWA", i + 4, ("lo",))):
                i += 1
                continue
            neuf = [f"\tld\t{self._BYTE_REG[r2]},{m0.group(1)}", f"\textz\t{r2}"]
            try:
                for n in neuf:
                    encode_line(n.strip().replace("\t", " "))
            except (Unsupported, Exception):
                i += 1
                continue
            self.out[i:i + 4] = neuf
            i += 1

    def _peephole_elargi_aller_retour(self) -> None:
        if self._coupe("V2_NO_ELARGI_ALLER_RETOUR"):
            return
        r16 = r"(WA|BC|DE|HL|IX|IY|IZ)"
        l0 = re.compile(r"^\tld\t%s,%s$" % (r16, r16))
        l1 = re.compile(r"^\t(extz|exts)\tX%s$" % r16)
        l2 = re.compile(r"^\tld\tX%s,X%s$" % (r16, r16))
        i = 0
        while i + 2 < len(self.out):
            m0 = l0.match(self.out[i])
            m1 = l1.match(self.out[i + 1]) if m0 else None
            m2 = l2.match(self.out[i + 2]) if m1 else None
            if m2 and m0.group(1) != m0.group(2) and m1.group(2) == m0.group(1) \
                    and m2.group(1) == m0.group(2) and m2.group(2) == m0.group(1) \
                    and self._x_mort_apres("X" + m0.group(1), i + 3):
                self.out[i:i + 3] = [f"\t{m1.group(1)}\tX{m0.group(2)}"]
            i += 1

    def _peephole_add_vers_deplacement(self) -> None:
        if self._coupe("V2_NO_ADD_VERS_DEPLACEMENT"):
            return
        from asm900.encoder import encode_line, Unsupported
        ad = re.compile(r"^\tadd\t(X(?:WA|BC|DE|HL|IX|IY|IZ)),(0x[0-9a-f]+|\d+)$")
        i = 0
        while i < len(self.out) - 1:
            ma = ad.match(self.out[i])
            if not ma:
                i += 1
                continue
            xr, k, j = ma.group(1), int(ma.group(2), 0), i + 1
            banc = re.compile(r"\b(%s)\b" % "|".join(self._BANC_X[xr]))
            while j < len(self.out) - 1 and self.out[j].startswith("\t") \
                    and self.out[j].strip().split("\t")[0] in (
                        "ld", "ldb", "ldw", "lda") \
                    and not banc.search(self.out[j]):
                j += 1
            l = self.out[j]
            mn = l.strip().split("\t")[0]
            acc = re.compile(r"\(%s(?:\+(0x[0-9a-f]+|\d+))?\)" % xr)
            hors = acc.sub("", l)
            if not l.startswith("\t") or mn in self._SAUTS \
                    or not acc.search(l) \
                    or re.search(r"\b(%s)\b" % "|".join(self._BANC_X[xr]), hors):
                i += 1
                continue

            def _rempl(mm):
                return f"({xr}+0x{k + (int(mm.group(1), 0) if mm.group(1) else 0):x})"
            neuf = acc.sub(_rempl, l)
            ok = all(0 <= k + (int(mm.group(1), 0) if mm.group(1) else 0) <= 0x7f
                     for mm in acc.finditer(l))
            if ok and self._x_mort_apres(xr, j + 1) \
                    and self._drapeaux_morts_apres(i + 1):
                try:
                    encode_line(neuf.split(";")[0].strip().replace("\t", " "))
                except (Unsupported, Exception):
                    ok = False
                if ok:
                    self.out[j] = neuf
                    del self.out[i]
                    continue
            i += 1

    def _peephole_cumul_en_memoire(self) -> None:
        _nom = getattr(getattr(self, "fn", None), "name", None)
        _no = _genv("V2_NO_CUMUL_MEMOIRE", "")
        if _no and (_no == "1" or _nom in _no.split(",")):
            return
        from asm900.encoder import encode_line, Unsupported
        r16 = r"(WA|BC|DE|HL|IX|IY|IZ)"
        ld1 = re.compile(r"^\tld\t%s,(\([^():]+\))$" % r16)
        opr = re.compile(r"^\t(add|sub|and|or|xor)\t%s,%s$" % (r16, r16))
        i = 0
        while i + 2 < len(self.out):
            m1 = ld1.match(self.out[i])
            m2 = opr.match(self.out[i + 1]) if m1 else None
            if not m2:
                i += 1
                continue
            r, mem = m1.group(1), m1.group(2)
            op, r2, s = m2.group(1), m2.group(2), m2.group(3)
            xt = "X" + r
            banc = self._BANC_X[xt]
            if r2 != r or s in banc \
                    or re.search(r"\b(%s)\b" % "|".join(banc), mem) \
                    or self.out[i + 2] != f"\tld\t{mem},{r}" \
                    or not self._x_mort_apres(xt, i + 3, ("lo",)):
                i += 1
                continue
            neuf = f"\t{op}\t{mem},{s}"
            try:
                encode_line(neuf.strip().replace("\t", " "))
            except (Unsupported, Exception):
                i += 1
                continue
            self.out[i:i + 3] = [neuf]
            i += 1

    def _peephole_lda_sans_deplacement(self) -> None:
        pat = re.compile(r"^\tlda\t(\w+),(\w+)\+0x0$")
        for i, line in enumerate(self.out):
            m = pat.match(line)
            if m:
                self.out[i] = f"\tlda\t{m.group(1)},{m.group(2)}"

    def _peephole_ret_conditionnel(self) -> None:
        lab = re.compile(r"^(L\d+):")
        saut = re.compile(r"^\tj\t(\w+),(L\d+)$")
        sorties = set()
        for i, line in enumerate(self.out):
            m = lab.match(line)
            if m and i + 1 < len(self.out) and self.out[i + 1].split(TAB)[0] == "\tret"[1:]:
                sorties.add(m.group(1))
            elif m and i + 1 < len(self.out) and self.out[i + 1].strip().startswith("ret"):
                sorties.add(m.group(1))
        if not sorties:
            return
        change = False
        for i, line in enumerate(self.out):
            m = saut.match(line)
            if m and m.group(2) in sorties:
                self.out[i] = f"\tret\t{m.group(1)}"
                change = True
        return

    def _peephole_copie_retour_appel(self) -> None:
        _X = ("XWA", "XBC", "XDE", "XIX", "XIY", "XIZ")
        _ECRIT_HL = re.compile(r"^\s*(ld|lda|extz|exts|add|sub|and|or|xor|inc|dec|mul|"
                               r"div|sll|srl|sra|pop)\b[^,;]*\b(XHL|HL|H|L)\s*(,|$)")
        out = self.out
        i = 0
        n_supp = 0
        while i + 1 < len(out):
            if not out[i].strip().startswith("cal\t"):
                i += 1
                continue
            m = re.match(r"^\s*ld\t(X\w\w),XHL\s*$", out[i + 1])
            if not m or m.group(1) not in _X:
                i += 1
                continue
            xr = m.group(1)
            j = i + 2
            usages = 0
            sur = True
            while j < len(out):
                ln = out[j]
                s = ln.strip()
                if (not s) or s.endswith(":") or s.startswith(";"):
                    sur = False
                    break
                if re.match(r"^(cal|ret|j|jr|jp|djnz)\b", s):
                    sur = False
                    break
                if _ECRIT_HL.match(ln):
                    sur = False
                    break
                if re.search(rf"\b{xr}\b", s):
                    if re.search(rf"\({xr}(\+0x[0-9a-f]+)?\)", s):
                        usages += 1
                        if usages > 1:
                            sur = False
                        break
                    sur = False
                    break
                j += 1
            if sur and usages == 1 and self._x_mort_apres(xr, j + 1):
                out[j] = out[j].replace(f"({xr}", "(XHL")
                del out[i + 1]
                n_supp += 1
                continue
            i += 1

    def _peephole_relecture_inutile(self) -> None:
        pat = re.compile(r"^\tld\t\((.+)\),(\w+)$")
        ident = re.compile(r"^\tld\t(\w+),\1$")
        mov8 = re.compile(r"^\tld\t(\w+),(\w+)$")
        ext = re.compile(r"^\t(?:extz|exts)\t(\w+)$")
        lo_of = self._BYTE_REG
        out: list[str] = []
        for line in self.out:
            if len(out) >= 2:
                m1 = mov8.match(out[-2])
                m2 = ext.match(out[-1])
                m3 = mov8.match(line)
                if m1 and m2 and m3 \
                        and lo_of.get(m2.group(1)) == m1.group(1) \
                        and m3.group(1) == m1.group(2) \
                        and m3.group(2) == m1.group(1):
                    continue
            if ident.match(line):
                continue
            if out and line == out[-1] and not self._coupe("V2_NO_COPIE_DOUBLEE"):
                _m = mov8.match(line)
                if _m and _m.group(1) in self._R16_DE \
                        and _m.group(2) in self._R16_DE \
                        and self._banque_r16(_m.group(1)) != self._banque_r16(_m.group(2)):
                    continue
            m_prev = pat.match(out[-1]) if out else None
            if m_prev is not None:
                mem, reg = m_prev.group(1), m_prev.group(2)
                if line == f"\tld\t{reg},({mem})":
                    continue
            out.append(line)
        self.out[:] = out
        self._peephole_elargissement_mort()

    def _peephole_elargissement_mort(self) -> None:
        mov8 = re.compile(r"^\tld\t(\w+),(\w+)$")
        ext = re.compile(r"^\t(?:extz|exts)\t(\w+)$")
        lo_of = self._BYTE_REG
        hi_of = {r16: "Q" + r16 for r16 in lo_of}
        drop: set[int] = set()
        n = len(self.out)
        for i in range(n - 1):
            m1 = mov8.match(self.out[i])
            m2 = ext.match(self.out[i + 1])
            if not (m1 and m2 and lo_of.get(m2.group(1)) == m1.group(1)):
                continue
            r16 = m2.group(1)
            lo = lo_of[r16]
            toks = re.compile(r"\b(%s|%s|X%s|Q%s)\b" % (r16, lo, r16, r16))
            for j in range(i + 2, n):
                l = self.out[j]
                s = l.strip()
                if (not s.startswith(("ld", "extz", "exts", "add", "sub", "and",
                                      "or", "xor", "cp", "inc", "dec", "sll",
                                      "srl", "sra", "sla", "mul", "div", "lda",
                                      "push", "pop", "res", "set", "bit"))
                        or s.endswith(":")):
                    break
                m_w = re.match(r"^\tld\t(\w+),", l)
                if m_w and m_w.group(1) == r16 \
                        and not (toks.search(l[m_w.end():])
                                 and not _genv("V2_NO_ELARG_MORT_LU")):
                    drop.add(i)
                    drop.add(i + 1)
                    break
                if toks.search(l):
                    break
        if drop:
            self.out[:] = [l for k, l in enumerate(self.out) if k not in drop]

    def _select_generic(self) -> list[str]:
        memx_kind = self._detect_memx_byte_loop()
        if memx_kind is not None \
                and not self.alloc.callee_saved_used \
                and not self.fn.is_interrupt \
                and not self._frame_size:
            self._emit_memx_byte_loop(memx_kind)
            self._strip_unused_labels()
            return self.out
        self._loaded_base: dict[str, str] = {}
        for sc in self.fn.static_consts:
            if sc.is_const:
                self._emit(f"f_const section romdata large align=2,2")
            else:
                self._emit(f"f_data section data large align=2,2")
            self.out.append(f"{sc.label}:")
            _pc = getattr(sc, "pieces", [])
            _kinds = {k for k, _v in _pc}
            if _pc and (len(_kinds & {"c", "s", "l"}) > 1
                        or (_kinds & {"c", "s", "l"} and _kinds & {"r", "Z", "S"})
                        or (_kinds & {"Z", "S"} and "r" in _kinds)) \
                    and not _genv("V2_NO_STATIQUE_MIXTE"):
                _oct: list = []
                for k, v in _pc:
                    if k in ("c", "s", "l"):
                        _w = {"c": 1, "s": 2, "l": 4}[k]
                        for x in v:
                            x &= (1 << (8 * _w)) - 1
                            _oct += [(x >> (8 * b)) & 0xFF for b in range(_w)]
                    elif k == "r":
                        _oct += [0] * v
                    else:
                        _oct += [ord(ch) & 0xFF for ch in v] + ([0] if k == "Z" else [])
                _tot = self._aggregate_size(sc.type_) or 0
                _oct += [0] * max(0, _tot - len(_oct))
                for _d in range(0, len(_oct), 16):
                    self._emit("db " + ",".join(str(x) for x in _oct[_d:_d + 16]))
                continue
            if sc.str_value is not None:
                lit = sc.str_value.replace('"', '""')
                self._emit(f'db "{lit}"' + (",0" if sc.str_nul else ""))
            elif sc.init_values:
                values_str = ",".join(str(v) for v in sc.init_values)
                mnem = {1: "db", 2: "dw", 4: "dl"}.get(
                    getattr(sc, "elem_bytes", 2), "dw")
                if getattr(sc, "elem_bytes", 2) == 1 \
                        and not _genv("V2_NO_OCTETS_LIGNES_PAIRES"):
                    _tot1 = None if _genv("V2_NO_STATIQUE_LOCALE_TAILLE") \
                        else self._aggregate_size(sc.type_)
                    _oct = [v & 0xFF for v in sc.init_values]
                    _oct += [0] * max(0, (_tot1 or 0) - len(_oct))
                    for _d in range(0, len(_oct), 16):
                        self._emit("db " + ",".join(str(x) for x in _oct[_d:_d + 16]))
                    continue
                self._emit(f"{mnem} {values_str}")
                _tot = None if _genv("V2_NO_STATIQUE_LOCALE_TAILLE") \
                    else self._aggregate_size(sc.type_)
                _eb = getattr(sc, "elem_bytes", 2)
                _reste = (_tot or 0) - _eb * len(sc.init_values)
                if _reste > 0:
                    if _reste % 2 == 0 and _eb != 1:
                        self._emit("dw " + ",".join("0" for _ in range(_reste // 2)))
                    else:
                        self._emit("db " + ",".join("0" for _ in range(_reste)))
            else:
                sz = (None if _genv("V2_NO_STATIQUE_LOCALE_TAILLE")
                      else self._aggregate_size(sc.type_)) \
                    or type_size(sc.type_) or 2
                if sz == 1:
                    self._emit("db 0")
                else:
                    self._emit("dw " + ",".join("0" for _ in range((sz + 1) // 2)))
        if self.fn.static_consts:
            self._emit(f"f_code section code large align=1,1")
        empty_isr = self.fn.is_interrupt and not any(
            isinstance(it, (Quad, Call, CallArg, Branch))
            for bb in self.cfg.blocks for it in bb.items)
        if empty_isr:
            self._emit("reti")
            self._strip_unused_labels()
            return self.out
        if not self.fn.is_interrupt and self._emit_local_scratch_wrapper():
            self._strip_unused_labels()
            return self.out
        if self.fn.is_interrupt:
            for r in self._ISR_SAVE:
                self._emit(f"push{TAB}{r}")
        else:
            for r in self.alloc.callee_saved_used:
                save = ("X" + r) if getattr(self, "_save_width", {}).get(r) == 4 else r
                self._emit(f"push{TAB}{save}")
        if self._frame_size:
            if self._frame_size <= 8:
                self._emit(f"dec{TAB}0x{self._frame_size:x},XSP")
            else:
                self._emit(f"lda{TAB}XSP,XSP-0x{self._frame_size:x}")
        if self._c_param is not None:
            off = self.param_off.get(int(self._c_param[1:]), 4)
            self._emit(f"ld{TAB}C,(XSP+0x{off:x})")
        if self._e_param is not None:
            off = self.param_off.get(int(self._e_param[1:]), 4)
            self._emit(f"ld{TAB}E,(XSP+0x{off:x})")
        if self._a_param is not None:
            off = self.param_off.get(int(self._a_param[1:]), 4)
            self._emit(f"ld{TAB}A,(XSP+0x{off:x})")
        for p, r in self.alloc.promoted_params.items():
            idx = int(p[1:])
            off = self.param_off.get(idx, 4)
            self._emit(f"ld{TAB}{r},(XSP+0x{off:x})")
            if r == "HL":
                self._hl_holds = p
        layout = self._layout
        _tables, _sautes = self._detecter_tables_sauts(layout)
        for i, bb in enumerate(layout):
            if bb.bid in _sautes:
                continue
            if bb.label is not None:
                self.out.append(f"L{bb.label}:  ;1 ")
                _cible = re.compile(r"\t(j|jr|jrl|jp|djnz)\t(.*,)?L%d$" % bb.label)
                if self._last_was_ret \
                        and not _genv("V2_NO_LABEL_RET_NEUF") \
                        and any(_cible.match(_l.split(";")[0].rstrip())
                                for _l in self.out):
                    self._last_was_ret = False
            if bb.bid in _tables:
                self._emit_table_sauts(_tables[bb.bid])
                self._hl_holds = None
                continue
            self._cur_next_bid = (layout[i + 1].bid
                                  if i + 1 < len(layout) else None)
            self._cur_invert_to = self._inverted.get(bb.bid)
            self._cur_guard_ret = self._guard_ret.get(bb.bid)
            self._cur_guard_ret_taken = bb.bid in self._guard_ret_taken
            _last_br = None
            for it in bb.items:
                if isinstance(it, Branch):
                    _last_br = it
            switch_dispatch = self._has_switch \
                and self._guard_cmp_op(bb) in ("==", "!=") \
                and _last_br is not None and _last_br.kind == "true"
            if self._cur_guard_ret is not None and i + 1 < len(layout) \
                    and layout[i + 1].label is not None \
                    and layout[i + 1].label not in self._tailcall_case \
                    and not switch_dispatch:
                self._used_labels.add(layout[i + 1].label)

            prev = layout[i - 1] if i > 0 else None
            if i > 0 and not (prev is not None and prev.falls_through
                              and list(bb.pred) == [prev.bid]):
                self._hl_holds = None
            _sp = getattr(self, "_sortie_pile", None)
            if _sp is None:
                _sp = self._sortie_pile = {}
            if i > 0 and not self._coupe("V2_NO_PILE_PAR_PRED") \
                    and (prev is None or prev.bid not in bb.pred):
                _pe = next((_sp[p] for p in bb.pred if p in _sp), None)
                if _pe is not None:
                    self._arg_depth, self._pending_arg_cleanup = _pe
            if i > 0 and (len(bb.pred) > 1 or prev is None or prev.bid not in bb.pred):
                self._purger_ptr_reg_jonction()
            self._emit_block(bb)
            _sp[bb.bid] = (self._arg_depth, self._pending_arg_cleanup)
            _has_br = bool(bb.items) and isinstance(bb.items[-1], Branch)
            _cond_ft = (_has_br and bb.items[-1].kind != "jmp"
                        and bb.bid not in self._inverted
                        and not self._coupe("V2_NO_CHUTE_APRES_BRANCHE"))
            if bb.falls_through and not self._last_was_ret and (not _has_br or _cond_ft):
                _ft = bb.bid + 1
                _nxt = layout[i + 1].bid if i + 1 < len(layout) else None
                _in_layout = {b.bid for b in layout}
                if _ft != _nxt and _ft in _in_layout:
                    _lbl = next((b.label for b in self.cfg.blocks
                                 if b.bid == _ft), None)
                    if _lbl is not None:
                        _lbl = self._exit_redirect.get(_lbl, _lbl)
                        self._emit(f"j{TAB}L{_lbl}")
                        self._used_labels.add(_lbl)
        ret_blocks = [b for b in self.cfg.blocks
                      if any(isinstance(it, Quad) and it.op == "="
                             and it.a1.kind == OperandKind.RETREG
                             for it in b.items)]
        if len(ret_blocks) == 1 and ret_blocks[0].label is not None:
            self._used_labels.add(ret_blocks[0].label)
        self.out = [ln for ln in self.out
                    if not self._is_dead_label(ln)]
        return self.out

    def _detecter_tables_sauts(self, layout):
        tables, sautes = {}, set()
        if self._coupe("V2_NO_TABLE_SAUTS"):
            return tables, sautes
        imm = (OperandKind.IMM_U, OperandKind.IMM_RAW)
        vars_ = (OperandKind.TEMP, OperandKind.LOCAL, OperandKind.PARAM)

        def maillon(bb):
            if len(bb.items) != 2:
                return None
            q, br = bb.items
            if isinstance(q, Quad) and q.op == "==" and q.re is not None \
                    and q.a1 is not None and q.a1.kind in vars_ \
                    and q.a2 is not None and q.a2.kind in imm \
                    and isinstance(br, Branch) and br.kind == "true" \
                    and br.cond is not None and br.cond.raw == q.re.raw:
                return q, br
            return None

        def banc(v):
            for r in (self.alloc.mapping.get(v), self._ptr_reg.get(v)):
                if r:
                    yield self._banque_r16(r) or r

        i = 0
        while i < len(layout):
            run = []
            j = i
            while j < len(layout):
                m = maillon(layout[j])
                if m is None:
                    break
                if run and (m[0].a1.raw != run[0][1].a1.raw
                            or layout[j].label is not None
                            or list(layout[j].pred) != [layout[j - 1].bid]):
                    break
                run.append((layout[j], m[0], m[1]))
                j += 1
            info = self._table_sauts_admissible(run, banc)
            if info is None:
                i = j if run else i + 1
                continue
            tables[run[0][0].bid] = info
            sautes.update(b.bid for b, _, _ in run[1:])
            if info.get("valeurs") is not None:
                chaine = {b.bid for b, _, _ in run}
                for lb in set(info["cas"].values()):
                    bid = self.cfg.label_to_block.get(lb)
                    bb_ = next((b for b in self.cfg.blocks if b.bid == bid), None)
                    if bb_ is not None and set(bb_.pred) <= chaine:
                        sautes.add(bid)
            if info["absorbe"] is not None:
                sautes.add(info["absorbe"])
            i = j
        return tables, sautes

    def _table_sauts_admissible(self, run, banc):
        if len(run) < 8:
            return None
        last = run[-1][0]
        suivant = next((b for b in self.cfg.blocks if b.bid == last.bid + 1),
                       None)
        if not last.falls_through or suivant is None:
            return None
        absorbe = None
        if suivant.label is not None:
            defaut = suivant.label
        elif len(suivant.items) == 1 and isinstance(suivant.items[0], Branch) \
                and suivant.items[0].kind == "jmp" \
                and list(suivant.pred) == [last.bid]:
            defaut, absorbe = suivant.items[0].target, suivant.bid
        else:
            return None
        cas = {}
        for _, q, br in run:
            v = q.a2.index & 0xFFFF
            if v in cas:
                return None
            cas[v] = br.target
        lo, hi = min(cas), max(cas)
        if hi - lo + 1 > 2 * len(cas):
            return None
        s = run[0][1].a1
        sz = self._type_size(self._op_type(s)) or 0
        if sz not in (1, 2) or (sz == 1 and hi > 0xFF):
            return None
        cibles = set(cas.values()) | {defaut}
        if cibles & set(getattr(self, "_tailcall_case", ()) or ()):
            return None
        emises = {b.label for b in self._layout if b.label is not None}
        n = 500000 + min(cas.values())

        def finale(lb):
            vus = set()
            while lb in self._exit_redirect and lb not in vus:
                vus.add(lb)
                lb = self._exit_redirect[lb]
            return lb
        cas = {v: finale(lb) for v, lb in cas.items()}
        defaut = finale(defaut)
        if not ({defaut} | set(cas.values())) <= emises:
            return None
        vivants = set()
        for lb in cibles:
            bid = self.cfg.label_to_block.get(lb)
            if bid is None:
                return None
            vivants |= set(self.fl.live_in.get(bid, ()))
        pris = {b for v in vivants for b in banc(v)}
        if "WA" in pris:
            return None
        x = next((x for x in ("XHL", "XDE", "XBC")
                  if self._XLOWS[x] not in pris), None)
        if x is None:
            return None
        return {"s": s, "sz": sz, "cas": cas, "lo": lo, "hi": hi,
                "defaut": defaut, "x": x, "n": n,
                "absorbe": absorbe, "valeurs": self._switch_valeurs(cas, defaut, lo, hi, finale)}

    def _switch_valeurs(self, cas, defaut, lo, hi, finale):
        if self._coupe("V2_NO_SWITCH_TABLE_VALEURS") or set(cas) != set(range(lo, hi + 1)):
            return None
        blocs = {b.bid: b for b in self.cfg.blocks}
        var, fin, vals = None, None, {}
        for v, lb in cas.items():
            b = blocs.get(self.cfg.label_to_block.get(lb))
            if b is None:
                return None
            it = list(b.items)
            if not it or not isinstance(it[-1], Branch) or it[-1].kind != "jmp":
                return None
            f = finale(it[-1].target)
            q = it[:-1]
            if len(q) == 2 and all(isinstance(x, Quad) for x in q) \
                    and q[0].op == "ADDR" and q[0].a1 is not None \
                    and q[0].a1.kind == OperandKind.SYMBOL and q[0].a1.name \
                    and q[0].re is not None and q[1].op == "=" \
                    and q[1].a2 is not None and q[1].a2.raw == q[0].re.raw:
                cible, txt = q[1].a1, q[0].a1.name
            elif len(q) == 1 and isinstance(q[0], Quad) and q[0].op == "=" \
                    and q[0].a2 is not None \
                    and q[0].a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW, OperandKind.IMM_LU):
                cible, txt = q[0].a1, f"0x{(q[0].a2.index or 0) & 0xFFFFFFFF:x}"
            else:
                return None
            if cible is None or cible.kind not in (OperandKind.LOCAL, OperandKind.TEMP):
                return None
            if var is None:
                var, fin = cible, f
            elif cible.raw != var.raw or f != fin:
                return None
            vals[v] = txt
        if fin != defaut:
            return None
        vsz = self._type_size(self._op_type(var)) or 0
        if vsz not in (2, 4):
            return None
        return {"var": var, "vsz": vsz, "vals": vals, "fin": fin}

    def _emit_table_sauts(self, t) -> None:
        if t["sz"] == 1:
            self._load_src_into("A", t["s"])
            self._emit(f"extz{TAB}WA")
        else:
            self._load_src_into("WA", t["s"])
        if t["lo"]:
            self._emit(f"sub{TAB}WA,0x{t['lo']:x}")
        self._emit(f"cp{TAB}WA,0x{t['hi'] - t['lo']:x}")
        self._emit(f"j{TAB}ugt,L{t['defaut']}")
        x, n = t["x"], t["n"]
        tv = t.get("valeurs")
        if tv is not None:
            var, vsz = tv["var"], tv["vsz"]
            self._emit(f"sll{TAB}0x2,WA" if vsz == 4 else f"add{TAB}WA,WA")
            self._emit(f"lda{TAB}{x},S{n}")
            r = self.reg(var)
            rx = (self._X_OF.get(r, r) if vsz == 4 else self._XLOWS.get(r, r)) if r else None
            if rx and (rx in self._XLOWS or rx in self._XLOWS.values()) and rx != x \
                    and self._XLOWS.get(rx, rx) != self._XLOWS.get(x):
                self._emit(f"ld{TAB}{rx},({x}+WA)")
            else:
                acc = "XWA" if vsz == 4 else "WA"
                self._emit(f"ld{TAB}{acc},({x}+WA)")
                if var.raw in self._spill_off:
                    self._emit(f"ld{TAB}(XSP+0x{self._spill_off[var.raw] + self._arg_depth:x}),{acc}")
                elif r:
                    self._emit(f"ld{TAB}{rx},{acc}")
                else:
                    raise SelectError(f"table de valeurs : destination introuvable {var!r}")
            self._used_labels.add(tv["fin"])
            self._emit(f"j{TAB}L{tv['fin']}")
            self._emit("f_const section romdata large align=2,2")
            self._emit("align 2")
            self.out.append(f"S{n}:")
            d = "dl" if vsz == 4 else "dw"
            for v in range(t["lo"], t["hi"] + 1):
                self._emit(f"{d}{TAB}{tv['vals'][v]}")
            self._emit("f_code section code large align=1,1")
            self._flags_reg = None
            return
        self._emit(f"add{TAB}WA,WA")
        self._emit(f"lda{TAB}{x},S{n}")
        self._emit(f"ld{TAB}WA,({x}+WA)")
        self._emit(f"lda{TAB}{x},L{n}")
        self._emit(f"j{TAB}{x}+WA")
        self.out.append(f"L{n}:")
        self._used_labels.add(n)
        self._emit("f_const section romdata large align=2,2")
        self._emit("align 2")
        self.out.append(f"S{n}:")
        for v in range(t["lo"], t["hi"] + 1):
            lb = t["cas"].get(v, t["defaut"])
            self._used_labels.add(lb)
            self._emit(f"dw{TAB}L{lb}-L{n}")
        self._used_labels.add(t["defaut"])
        self._emit("f_code section code large align=1,1")
        self._flags_reg = None

    def _guard_cmp_op(self, bb) -> str | None:
        last_cmp = None
        for it in bb.items:
            if isinstance(it, Quad) and it.op in _CMP_TRUE_JUMP:
                last_cmp = it.op
        return last_cmp

    def _is_dead_label(self, line: str) -> bool:
        import re
        m = re.match(r"L(\d+):", line)
        return m is not None and int(m.group(1)) not in self._used_labels

    def _bid_of_label(self, label: int) -> int | None:
        for b in self.cfg.blocks:
            if b.label == label:
                return b.bid
        return None

    def _emit_frame_dealloc(self) -> None:
        dealloc = self._frame_size + self._frame_pending_args
        if not dealloc:
            return
        if dealloc <= 8:
            self._emit(f"inc{TAB}0x{dealloc:x},XSP")
        else:
            self._emit(f"lda{TAB}XSP,XSP+0x{dealloc:x}")

    def _epilogue_and_ret(self) -> None:
        if self.fn.is_interrupt:
            self._emit_frame_dealloc()
            for r in reversed(self._ISR_SAVE):
                self._emit(f"pop{TAB}{r}")
            self._emit("reti")
            return
        self._emit_frame_dealloc()
        for r in reversed(self.alloc.callee_saved_used):
            rest = ("X" + r) if getattr(self, "_save_width", {}).get(r) == 4 else r
            self._emit(f"pop{TAB}{rest}")
        self._emit("ret")

    def _loaded_base_a_l_entree(self, bb):
        sortie = getattr(self, "_lb_sortie", None)
        if sortie is None:
            sortie = self._lb_sortie = {}
        pred = list(getattr(bb, "pred", ()) or ())
        if not pred:
            return None
        def _etat(p, prof=0):
            if p in sortie:
                return sortie[p]
            if p >= bb.bid or prof > 16 or self._coupe("V2_NO_LB_BLOC_FUSIONNE"):
                return None
            blocs = {b.bid: b for b in self.cfg.blocks}
            pp = list(getattr(blocs.get(p), "pred", ()) or ())
            if not pp:
                return None
            r = None
            for q in pp:
                e = _etat(q, prof + 1)
                if e is None:
                    return None
                r = dict(e) if r is None else {k: v for k, v in r.items()
                                                if e.get(k) == v}
            return r
        etats = [_etat(p) for p in pred]
        if any(e is None for e in etats):
            return {}
        commun = dict(etats[0])
        for autre in etats[1:]:
            commun = {k: v for k, v in commun.items() if autre.get(k) == v}
        _vx = commun.get("XWA")
        if not (_vx and _vx.startswith("T") and self._ptr_reg.get(_vx) == "XWA"
                and not self._coupe("V2_NO_XWA_TEMP_SURVIT")):
            commun.pop("XWA", None)
        return commun

    def _emit_block(self, bb) -> None:
        if not _genv("V2_NO_MAILLON_PERDU") and self._maillons_rangés():
            ps = getattr(self, "_mp_sortie", None)
            if ps is None:
                ps = self._mp_sortie = {}
            pred = list(getattr(bb, "pred", ()) or ())
            if any(p not in ps for p in pred):
                self._maillons_perdus = set(self._maillons_rangés())
            else:
                self._maillons_perdus = set().union(*(ps[p] for p in pred))
        try:
            return self._emit_block_corps(bb)
        finally:
            if getattr(self, "_lb_sortie", None) is None:
                self._lb_sortie = {}
            self._lb_sortie[bb.bid] = dict(self._loaded_base)
            if getattr(self, "_maillons_perdus", None) is not None:
                self._mp_sortie[bb.bid] = set(self._maillons_perdus)

    def _emit_block_corps(self, bb) -> None:
        self._cur_emitting_bid = bb.bid
        if self._coupe("V2_NO_CARGS_OUVERTS_LINEAIRE") \
                or not hasattr(self, "_cargs_ouverts"):
            self._cargs_ouverts = 0
        self._case_rangee.clear()
        self._x_tenu.clear()
        if bb.bid in self._dead_guard:
            self._emit("ret")
            self._used_labels.add(self._dead_guard[bb.bid])
            self._last_was_ret = False
            return
        if bb.label in self._tailcall_case:
            self._emit(f"j{TAB}{self._tailcall_case[bb.label]}")
            self._last_was_ret = True
            return
        self._flags_reg = None
        _vx = self._loaded_base.get("XWA")
        if not (_vx and _vx.startswith("T") and self._ptr_reg.get(_vx) == "XWA"
                and not self._coupe("V2_NO_XWA_TEMP_SURVIT")):
            self._loaded_base.pop("XWA", None)
        _entree = self._loaded_base_a_l_entree(bb)
        if _entree is not None:
            self._loaded_base.clear()
            self._loaded_base.update(_entree)
        items = bb.items
        i = 0
        while i < len(items):
            it = items[i]
            if _debug_lignes():
                _lc = getattr(it, "ligne_c", 0) or getattr(it, "line", 0)
                if _lc:
                    self._ligne_c = _lc
            self._cur_pos = self._lin_block_start.get(bb.bid, 0) + i
            if (isinstance(it, Quad) and i + 8 < len(items)
                    and all(isinstance(items[i + k], Quad) for k in range(9))):
                q0 = items[i]
                p1 = items[i + 1]
                p2 = items[i + 2]
                q1 = items[i + 3]
                p3 = items[i + 4]
                p4 = items[i + 5]
                q2 = items[i + 6]
                p5 = items[i + 7]
                q3 = items[i + 8]
                plus_ok = all(
                    q.op == "+" and q.re is not None
                    and q.re.kind == OperandKind.TEMP
                    for q in (p1, p2, p3, p4, p5)
                )
                if (plus_ok
                        and q0.op == "=" and q0.a1.kind == OperandKind.LOCAL
                        and q0.a2.kind == OperandKind.DEREF and q0.a2.base
                        and self._type_size(self._op_type(q0.a1)) == 2
                        and q1.op == "=" and q1.a1.kind == OperandKind.DEREF
                        and q1.a1.base and q1.a2.kind == OperandKind.DEREF
                        and q1.a2.base and self._deref_value_size(q1.a1) == 2
                        and q2.op == "=" and q2.a1.kind == OperandKind.DEREF
                        and q2.a1.base and q2.a2.kind == OperandKind.DEREF
                        and q2.a2.base and self._deref_value_size(q2.a1) == 2
                        and q3.op == "=" and q3.a1.kind == OperandKind.DEREF
                        and q3.a1.base and q3.a2.kind == OperandKind.LOCAL
                        and q3.a2.raw == q0.a1.raw
                        and self._deref_value_size(q3.a1) == 2):
                    self._emit_word_rotate3(q0, p1, p2, q1, p3, p4, q2, p5, q3)
                    i += 9
                    continue
            if (isinstance(it, Quad) and it.op == "&"
                    and it.a1.kind == OperandKind.DEREF and it.a1.base
                    and it.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW)
                    and (it.a2.index & (it.a2.index - 1)) == 0
                    and it.a2.index != 0
                    and it.a2.index <= 0xFF
                    and i + 2 < len(items)
                    and isinstance(items[i + 1], Quad)
                    and items[i + 1].op in ("==", "!=")
                    and items[i + 1].a1.raw == it.re.raw
                    and items[i + 1].a2.kind in (OperandKind.IMM_U,
                                                 OperandKind.IMM_RAW)
                    and (items[i + 1].a2.index & 0xFFFF) == 0
                    and isinstance(items[i + 2], Branch)
                    and items[i + 2].cond is not None
                    and items[i + 2].cond.raw == items[i + 1].re.raw):
                self._emit_bit_test(it, items[i + 1], items[i + 2])
                i += 3
                continue
            if (isinstance(it, Quad) and it.op == "&"
                    and it.a1.kind == OperandKind.SYMBOL and it.a1.name
                    and it.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW)
                    and (it.a2.index & (it.a2.index - 1)) == 0
                    and it.a2.index != 0
                    and i + 2 < len(items)
                    and isinstance(items[i + 1], Quad)
                    and items[i + 1].op in ("==", "!=")
                    and items[i + 1].a1.raw == it.re.raw
                    and items[i + 1].a2.kind in (OperandKind.IMM_U,
                                                 OperandKind.IMM_RAW)
                    and (items[i + 1].a2.index & 0xFFFF) == 0
                    and isinstance(items[i + 2], Branch)
                    and items[i + 2].cond is not None
                    and items[i + 2].cond.raw == items[i + 1].re.raw):
                n = (it.a2.index & 0xFF).bit_length() - 1
                self._emit(f"bit{TAB}0x{n:x},({it.a1.name})")
                cmp_q = items[i + 1]
                br = items[i + 2]
                true_map, false_map = _CMP_TRUE_JUMP, _CMP_FALSE_JUMP
                if self._cur_invert_to is not None:
                    jc = (true_map if br.kind == "false"
                          else false_map)[cmp_q.op]
                    target = self._cur_invert_to
                else:
                    jc = (false_map if br.kind == "false"
                          else true_map)[cmp_q.op]
                    target = br.target
                self._flags_reg = None
                self._emit_branch_tail(jc, target, cmp_q, br,
                                        true_map, false_map)
                i += 3
                continue
            if (isinstance(it, Quad) and it.op == "&"
                    and it.a1.kind in (OperandKind.TEMP, OperandKind.LOCAL)
                    and self.reg(it.a1) is not None
                    and it.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW)
                    and (it.a2.index & (it.a2.index - 1)) == 0
                    and it.a2.index != 0
                    and i + 2 < len(items)
                    and isinstance(items[i + 1], Quad)
                    and items[i + 1].op in ("==", "!=")
                    and items[i + 1].a1.raw == it.re.raw
                    and items[i + 1].a2.kind in (OperandKind.IMM_U,
                                                 OperandKind.IMM_RAW)
                    and (items[i + 1].a2.index & 0xFFFF) == 0
                    and isinstance(items[i + 2], Branch)
                    and items[i + 2].cond is not None
                    and items[i + 2].cond.raw == items[i + 1].re.raw):
                self._emit_bit_test_reg(it, items[i + 1], items[i + 2])
                i += 3
                continue
            if (isinstance(it, Quad) and it.op == "="
                    and it.a2.kind == OperandKind.DEREF and it.a2.base is not None
                    and it.a2.base.raw in self._indexed_addr
                    and self._operand_is_byte(it.a2)
                    and it.a1.kind in (OperandKind.TEMP, OperandKind.LOCAL)
                    and i + 2 < len(items)
                    and isinstance(items[i + 1], Quad)
                    and items[i + 1].op in ("==", "!=")
                    and items[i + 1].a1.raw == it.a1.raw
                    and items[i + 1].a2.kind in (OperandKind.IMM_U,
                                                 OperandKind.IMM_RAW)
                    and (items[i + 1].a2.index & 0xFFFF) == 0
                    and isinstance(items[i + 2], Branch)
                    and items[i + 2].cond is not None
                    and items[i + 2].cond.raw == items[i + 1].re.raw
                    and self._vreg_ref_count(it.a1.raw) == 2):
                self._emit_indexed_byte_test(it, items[i + 1], items[i + 2])
                i += 3
                continue
            if (isinstance(it, Quad) and it.op == "="
                    and i + 5 < len(items)
                    and isinstance(items[i + 1], Quad)
                    and items[i + 1].op == "&"
                    and isinstance(items[i + 2], Quad)
                    and items[i + 2].op == "="
                    and isinstance(items[i + 3], Quad)
                    and items[i + 3].op == "&"
                    and isinstance(items[i + 4], Quad)
                    and items[i + 4].op in ("==", "!=")
                    and isinstance(items[i + 5], Branch)
                    and items[i + 5].cond is not None
                    and items[i + 5].cond.raw == items[i + 4].re.raw):
                q0 = it
                q1 = items[i + 1]
                q2 = items[i + 2]
                q3 = items[i + 3]
                cmp_q = items[i + 4]
                br = items[i + 5]
                q_ok = (
                    q0.a1.kind == OperandKind.TEMP
                    and q1.a1.kind == OperandKind.TEMP
                    and q1.a1.raw == q0.a1.raw
                    and q1.re is not None
                    and q1.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW)
                    and q2.a1.kind == OperandKind.TEMP
                    and q3.a1.kind == OperandKind.TEMP
                    and q3.a1.raw == q2.a1.raw
                    and q3.re is not None
                    and q3.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW)
                    and (q1.a2.index & 0xFFFF) == (q3.a2.index & 0xFFFF)
                    and {cmp_q.a1.raw, cmp_q.a2.raw} == {q1.re.raw, q3.re.raw}
                )
                if q_ok:
                    self._emit_masked_compare_test(q3, q1, cmp_q, br)
                    i += 6
                    continue
            if (isinstance(it, Quad) and it.op == "&"
                    and i + 3 < len(items)
                    and isinstance(items[i + 1], Quad)
                    and items[i + 1].op == "&"
                    and isinstance(items[i + 2], Quad)
                    and items[i + 2].op in ("==", "!=")
                    and isinstance(items[i + 3], Branch)
                    and items[i + 3].cond is not None
                    and items[i + 3].cond.raw == items[i + 2].re.raw):
                q1 = it
                q2 = items[i + 1]
                cmp_q = items[i + 2]
                br = items[i + 3]
                q1_ok = q1.re is not None and q1.a2.kind in (OperandKind.IMM_U,
                                                             OperandKind.IMM_RAW)
                q2_ok = q2.re is not None and q2.a2.kind in (OperandKind.IMM_U,
                                                             OperandKind.IMM_RAW)
                if q1_ok and q2_ok \
                        and (q1.a2.index & 0xFFFF) == (q2.a2.index & 0xFFFF) \
                        and not self._is_byte(q1.re) and not self._is_byte(q2.re) \
                        and not self._is_u32(q1.re) and not self._is_u32(q2.re) \
                        and {cmp_q.a1.raw, cmp_q.a2.raw} == {q1.re.raw, q2.re.raw}:
                    self._emit_masked_compare_test(q1, q2, cmp_q, br)
                    i += 4
                    continue
            if (isinstance(it, Quad) and it.op == "="
                    and i + 3 < len(items)
                    and all(isinstance(items[i + k], Quad) for k in range(4))):
                q0 = it
                q1 = items[i + 1]
                q2 = items[i + 2]
                q3 = items[i + 3]
                if (q0.a1.kind == OperandKind.SYMBOL and q0.a1.name
                        and q0.a2.kind in (OperandKind.TEMP, OperandKind.LOCAL)
                        and q0.a2.raw in self._ptr_reg
                        and self._type_size(self._op_type(q0.re)) == 4
                        and q1.op == ">>"
                        and q1.a1.kind == OperandKind.SYMBOL
                        and q1.a1.name == q0.a1.name
                        and q1.a2.kind in (OperandKind.IMM_U,
                                           OperandKind.IMM_LU,
                                           OperandKind.IMM_RAW)
                        and (q1.a2.index & 0xFFFFFFFF) == 16
                        and q2.op == "&"
                        and q2.a1.kind == OperandKind.TEMP
                        and q2.a1.raw == q1.re.raw
                        and q2.a2.kind in (OperandKind.IMM_U,
                                           OperandKind.IMM_LU,
                                           OperandKind.IMM_RAW)
                        and q3.op == "="
                        and q3.a2.kind == OperandKind.TEMP
                        and q3.a2.raw == q2.re.raw
                        and q3.a1.kind in (OperandKind.LOCAL,
                                           OperandKind.TEMP)):
                    self._emit_store_shift_mask_u32(q0, q1, q2, q3)
                    i += 4
                    continue
            if (isinstance(it, Quad) and it.op == "="
                    and i + 4 < len(items)
                    and all(isinstance(items[i + k], Quad) for k in range(5))):
                q0 = it
                q1 = items[i + 1]
                q2 = items[i + 2]
                q3 = items[i + 3]
                q4 = items[i + 4]
                if (q0.a1.kind == OperandKind.TEMP
                        and q0.a2.kind == OperandKind.PARAM
                        and self._type_size(self._op_type(q0.a2)) == 2
                        and self._is_u32(q0.a1)
                        and q1.op == "+"
                        and q1.a1.kind == OperandKind.TEMP
                        and q1.a1.raw == q0.a1.raw
                        and q1.a2.kind in (OperandKind.IMM_U,
                                           OperandKind.IMM_LU,
                                           OperandKind.IMM_RAW)
                        and (q1.a2.index & 0xFFFFFFFF) == 1
                        and q2.op == "%"
                        and q2.a1.kind in (OperandKind.LOCAL,
                                           OperandKind.TEMP)
                        and self._is_u32(q2.a1)
                        and q2.a2.kind == OperandKind.TEMP
                        and q2.a2.raw == q1.re.raw
                        and q3.op == "="
                        and q3.a2.kind == OperandKind.TEMP
                        and q3.a2.raw == q2.re.raw
                        and q4.op == "="
                        and q4.a1.kind == OperandKind.RETREG
                        and q4.a2.kind in (OperandKind.LOCAL,
                                           OperandKind.TEMP)
                        and q4.a2.raw == q3.a1.raw):
                    self._emit_u32_mod_return(q0, q1, q2, q3, q4)
                    i += 5
                    continue
            if (isinstance(it, Quad) and it.op == "="
                    and i + 7 < len(items)
                    and all(isinstance(items[i + k], Quad) for k in range(5))
                    and isinstance(items[i + 5], CallArg)
                    and isinstance(items[i + 6], CallArg)
                    and isinstance(items[i + 7], Call)):
                q0 = it
                q1 = items[i + 1]
                q2 = items[i + 2]
                q3 = items[i + 3]
                q4 = items[i + 4]
                q5 = items[i + 5]
                q6 = items[i + 6]
                q7 = items[i + 7]
                if (q0.a1.kind == OperandKind.TEMP
                        and self._is_u32(q0.a1)
                        and q0.a2.kind == OperandKind.LOCAL
                        and self._operand_is_byte(q0.a2)
                        and q1.op == "*"
                        and q1.a1.kind == OperandKind.TEMP
                        and q1.a1.raw == q0.a1.raw
                        and q1.a2.kind == OperandKind.IMM_LU
                        and (q1.a2.index & 0xFFFFFFFF) == 512
                        and q2.op == "+"
                        and q2.a1.kind == OperandKind.TEMP
                        and q2.a1.raw == q1.re.raw
                        and q2.a2.kind == OperandKind.IMM_LU
                        and q3.op == "="
                        and q3.a1.kind == OperandKind.LOCAL
                        and self._is_u32(q3.a1)
                        and q3.a2.kind == OperandKind.TEMP
                        and q3.a2.raw == q2.re.raw
                        and q4.op == "="
                        and q4.a1.kind == OperandKind.SYMBOL
                        and q4.a1.name
                        and q4.a2.kind == OperandKind.LOCAL
                        and q4.a2.raw == q0.a2.raw
                        and self._operand_is_byte(q4.a2)
                        and q5.arg.kind == OperandKind.LOCAL
                        and q5.arg.raw == q3.a1.raw
                        and q6.arg.kind == OperandKind.PARAM
                        and q7.arg_bytes == 8):
                    self._emit_byte_slot_offset_call(q0, q1, q2, q3, q4,
                                                     q5, q6, q7)
                    i += 8
                    continue
            if (isinstance(it, Quad) and it.op == "="
                    and i + 15 < len(items)
                    and all(isinstance(items[i + k], Quad) for k in range(16))):
                q0 = it
                q1 = items[i + 1]
                q2 = items[i + 2]
                q3 = items[i + 3]
                q4 = items[i + 4]
                q5 = items[i + 5]
                q6 = items[i + 6]
                q7 = items[i + 7]
                q8 = items[i + 8]
                q9 = items[i + 9]
                q10 = items[i + 10]
                q11 = items[i + 11]
                q12_dead = items[i + 12]
                q13 = items[i + 13]
                q14 = items[i + 14]
                q15 = items[i + 15]
                if (q0.a1.kind == OperandKind.TEMP
                        and q0.a2.kind == OperandKind.SYMBOL and q0.a2.name
                        and self._operand_is_byte(q0.a2)
                        and q1.op == "*"
                        and q1.a1.kind == OperandKind.TEMP
                        and q1.a1.raw == q0.a1.raw
                        and q1.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW)
                        and (q1.a2.index & 0xFFFF) == 6
                        and q2.op == "ADDR"
                        and q2.a1.kind == OperandKind.SYMBOL and q2.a1.name
                        and q3.op == "+"
                        and q3.a1.kind == OperandKind.TEMP
                        and q3.a1.raw == q2.re.raw
                        and q3.a2.kind == OperandKind.TEMP
                        and q3.a2.raw == q1.re.raw
                        and q4.op == "+"
                        and q4.a1.kind == OperandKind.TEMP
                        and q4.a1.raw == q3.re.raw
                        and q4.a2.kind == OperandKind.IMM_LU
                        and (q4.a2.index & 0xFFFFFFFF) == 0
                        and q5.op == "="
                        and q5.a1.kind == OperandKind.DEREF
                        and q5.a2.kind == OperandKind.PARAM
                        and self._operand_is_byte(q5.a2)
                        and q6.op == "="
                        and q6.a1.kind == OperandKind.TEMP
                        and q6.a2.kind == OperandKind.SYMBOL
                        and q6.a2.name == q0.a2.name
                        and q7.op == "*"
                        and q7.a1.kind == OperandKind.TEMP
                        and q7.a1.raw == q6.a1.raw
                        and q7.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW)
                        and (q7.a2.index & 0xFFFF) == 6
                        and q8.op == "ADDR"
                        and q8.a1.kind == OperandKind.SYMBOL
                        and q8.a1.name == q2.a1.name
                        and q9.op == "+"
                        and q9.a1.kind == OperandKind.TEMP
                        and q9.a1.raw == q8.re.raw
                        and q9.a2.kind == OperandKind.TEMP
                        and q9.a2.raw == q7.re.raw
                        and q10.op == "+"
                        and q10.a1.kind == OperandKind.TEMP
                        and q10.a1.raw == q9.re.raw
                        and q10.a2.kind == OperandKind.IMM_LU
                        and (q10.a2.index & 0xFFFFFFFF) == 2
                        and q11.op == "="
                        and q11.a1.kind == OperandKind.DEREF
                        and q11.a2.kind == OperandKind.PARAM
                        and self._type_size(self._op_type(q11.a2)) == 4
                        and q12_dead.op == "="
                        and q12_dead.a2.kind == OperandKind.SYMBOL
                        and q12_dead.a2.name == q0.a2.name
                        and q13.op == "+="
                        and q13.a1.kind == OperandKind.SYMBOL
                        and q13.a1.name == q0.a2.name
                        and q13.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW)
                        and (q13.a2.index & 0xFF) == 1
                        and q14.op == "-"
                        and q14.a1.kind == OperandKind.SYMBOL
                        and q14.a1.name == q0.a2.name
                        and q14.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW)
                        and (q14.a2.index & 0xFF) == 1
                        and q15.op == "="
                        and q15.a1.kind == OperandKind.RETREG
                        and q15.a2.kind == OperandKind.TEMP
                        and q15.a2.raw == q14.re.raw):
                    self._emit_counted_callback_store(q0, q1, q2, q3, q4,
                                                      q5, q6, q7, q8, q9,
                                                      q10, q11, q13, q14)
                    i += 16
                    continue
            if (isinstance(it, Quad) and it.op == "="
                    and it.a1.kind == OperandKind.SYMBOL and it.a1.name
                    and it.a2.kind in (OperandKind.TEMP, OperandKind.LOCAL)
                    and it.a2.raw in self._ptr_reg
                    and self._type_size(self._op_type(it.re)) == 4
                    and i + 2 < len(items)
                    and isinstance(items[i + 1], Quad)
                    and items[i + 1].op in ("==", "!=")
                    and items[i + 1].a1.kind == OperandKind.SYMBOL
                    and items[i + 1].a1.name == it.a1.name
                    and items[i + 1].a2.kind in (OperandKind.IMM_U,
                                                 OperandKind.IMM_LU,
                                                 OperandKind.IMM_RAW)
                    and (items[i + 1].a2.index & 0xFFFFFFFF) == 0
                    and isinstance(items[i + 2], Branch)
                    and items[i + 2].cond is not None
                    and items[i + 2].cond.raw == items[i + 1].re.raw):
                cmp_q = items[i + 1]
                br = items[i + 2]
                xr = self._ptr_reg[it.a2.raw]
                self._emit_item(it)
                self._emit(f"or{TAB}{xr},{xr}")
                true_map, false_map = _CMP_TRUE_JUMP, _CMP_FALSE_JUMP
                if self._cur_invert_to is not None:
                    jc = (true_map if br.kind == "false"
                          else false_map)[cmp_q.op]
                    target = self._cur_invert_to
                else:
                    jc = (false_map if br.kind == "false"
                          else true_map)[cmp_q.op]
                    target = br.target
                self._flags_reg = None
                self._emit_branch_tail(jc, target, cmp_q, br,
                                       true_map, false_map)
                i += 3
                continue
            if (isinstance(it, Quad) and it.op in _CMP_FALSE_JUMP
                    and i + 1 < len(items)
                    and isinstance(items[i + 1], Branch)
                    and items[i + 1].cond is not None
                    and items[i + 1].cond.raw == it.re.raw):
                if getattr(self, "_maillons_perdus", None) \
                        and not _genv("V2_NO_TRAVERSANT_NON_SPILLE"):
                    self._relire_maillons_perdus(
                        (it.a1, it.a2), self._pos_of_item.get(id(it)))
                _pa = None if self._coupe("V2_NO_POP_ABRI_CMP_FUSIONNEE") \
                    else getattr(self, "_pop_apres", {}).get(id(it))
                _n0 = len(self.out)
                self._emit_compare_branch(it, items[i + 1])
                if _pa is not None:
                    self._poser_pop_avant_saut(_n0, _pa)
                i += 2
                continue
            if isinstance(it, Call) and it.arg_bytes \
                    and i + 1 < len(items):
                j = i + 1
                while j < len(items) and isinstance(items[j], Quad):
                    j += 1
                if j < len(items) and isinstance(items[j], (Call, CallArg)):
                    _suivant = items[j]
                    _res = getattr(it, "result", None)
                    _flux = {_res.raw} if _res is not None else set()
                    if _res is not None \
                            and not _genv("V2_NO_IMBRIQUE_VIA_COPIE"):
                        for _q in items[i + 1:j]:
                            _srcs = {o.raw for o in (_q.a1, _q.a2)
                                     if o is not None}
                            if _q.op == "=" and _q.a2 is not None \
                                    and _q.a2.raw in _flux and _q.a1 is not None:
                                _flux.add(_q.a1.raw)
                            elif _q.re is not None and _srcs & _flux:
                                _flux.add(_q.re.raw)
                    if isinstance(_suivant, CallArg) and _res is not None                             and _suivant.arg is not None                             and _suivant.arg.raw in _flux:
                        _seul = getattr(self, "_cargs_ouverts", 0) \
                            - (it.arg_bytes or 0) > 0 \
                            and not self._coupe("V2_NO_PURGE_SEUL_FLUX")
                        if _seul:
                            self._purge_seul = True
                        self._emit_item(it)
                        if _seul:
                            self._purge_seul = False
                        i += 1
                        continue
                    if isinstance(_suivant, CallArg) \
                            and getattr(self, "_cargs_ouverts", 0) \
                            - (it.arg_bytes or 0) > 0 \
                            and not _genv("V2_NO_IMBRIQUE_OUVERT"):
                        self._purge_seul = True
                        self._emit_item(it)
                        self._purge_seul = False
                        i += 1
                        continue
                    if not _genv("V2_NO_STACKCAP"):
                        k = j
                        while k < len(items) and not isinstance(items[k], Call):
                            k += 1
                        _suiv = items[k].arg_bytes if k < len(items) else 0
                        if self._pending_arg_cleanup + it.arg_bytes + _suiv > 32:
                            self._emit_item(it)
                            i += 1
                            continue
                    self._defer_call_cleanup = True
                    self._emit_item(it)
                    self._defer_call_cleanup = False
                    i += 1
                    continue
            self._emit_item(it)
            i += 1

    def _vreg_ref_count(self, raw: str) -> int:
        n = 0
        for bb in self.cfg.blocks:
            for it in bb.items:
                if not isinstance(it, Quad):
                    continue
                ops = [it.a1, it.a2, it.re]
                ops += [o.base for o in (it.a1, it.a2)
                        if o is not None and o.kind == OperandKind.DEREF
                        and o.base is not None]
                if any(o is not None and o.raw == raw for o in ops):
                    n += 1
        return n

    def _emit_indexed_byte_test(self, load_q: Quad, cmp_q: Quad,
                                br: Branch) -> None:
        self._emit(f"ld{TAB}A,{self._deref_addr(load_q.a2.base)}")
        signed = self._cmp_signed(cmp_q)
        true_map = _CMP_TRUE_JUMP_S if signed else _CMP_TRUE_JUMP
        false_map = _CMP_FALSE_JUMP_S if signed else _CMP_FALSE_JUMP
        if self._cur_invert_to is not None:
            condmap = true_map if br.kind == "false" else false_map
            target = self._cur_invert_to
        else:
            condmap = false_map if br.kind == "false" else true_map
            target = br.target
        jc = condmap[cmp_q.op]
        self._emit(f"cp{TAB}A,0x{cmp_q.a2.index & 0xFF:x}")
        self._emit_branch_tail(jc, target, cmp_q, br, true_map, false_map)
        self._flags_reg = None

    def _emit_bit_test(self, and_q: Quad, cmp_q: Quad, br: Branch) -> None:
        n = (and_q.a2.index & 0xFF).bit_length() - 1
        self._emit(f"bit{TAB}0x{n:x},{self._deref_addr(and_q.a1.base)}")
        true_map, false_map = _CMP_TRUE_JUMP, _CMP_FALSE_JUMP
        if self._cur_invert_to is not None:
            jc = (true_map if br.kind == "false" else false_map)[cmp_q.op]
            target = self._cur_invert_to
        else:
            jc = (false_map if br.kind == "false" else true_map)[cmp_q.op]
            target = br.target
        self._flags_reg = None
        self._emit_branch_tail(jc, target, cmp_q, br, true_map, false_map)

    def _emit_bit_test_reg(self, and_q: Quad, cmp_q: Quad, br: Branch) -> None:
        n = (and_q.a2.index & 0xFFFF).bit_length() - 1
        r = self.reg(and_q.a1)
        if self._operand_is_byte(and_q.a1) and r in self._BYTE_REG:
            r = self._BYTE_REG[r]
        self._emit(f"bit{TAB}0x{n:x},{r}")
        true_map, false_map = _CMP_TRUE_JUMP, _CMP_FALSE_JUMP
        if self._cur_invert_to is not None:
            jc = (true_map if br.kind == "false" else false_map)[cmp_q.op]
            target = self._cur_invert_to
        else:
            jc = (false_map if br.kind == "false" else true_map)[cmp_q.op]
            target = br.target
        self._flags_reg = None
        self._emit_branch_tail(jc, target, cmp_q, br, true_map, false_map)

    def _emit_masked_compare_test(self, q1: Quad, q2: Quad,
                                  cmp_q: Quad, br: Branch) -> None:
        lhs_q = q1 if cmp_q.a1.raw == q1.re.raw else q2
        rhs_q = q1 if cmp_q.a2.raw == q1.re.raw else q2
        lhs = self._resolve_simple_source(lhs_q.a1)
        rhs = self._resolve_simple_source(rhs_q.a1)
        mask = lhs_q.a2.index & 0xFFFF

        signed = self._cmp_signed(cmp_q)
        true_map = _CMP_TRUE_JUMP_S if signed else _CMP_TRUE_JUMP
        false_map = _CMP_FALSE_JUMP_S if signed else _CMP_FALSE_JUMP
        if self._cur_invert_to is not None:
            condmap = true_map if br.kind == "false" else false_map
            target = self._cur_invert_to
        else:
            condmap = false_map if br.kind == "false" else true_map
            target = br.target
        jc = condmap[cmp_q.op]

        self._load_src_into("WA", rhs)
        self._emit(f"ld{TAB}BC,WA")
        self._emit(f"and{TAB}BC,0x{mask:x}")
        self._load_src_into("WA", lhs)
        self._emit(f"and{TAB}WA,0x{mask:x}")
        self._emit(f"cp{TAB}WA,BC")
        self._flags_reg = None
        self._emit_branch_tail(jc, target, cmp_q, br, true_map, false_map)

    def _emit_word_rotate3(self, q0: Quad, p1: Quad, p2: Quad,
                           q1: Quad, p3: Quad, p4: Quad,
                           q2: Quad, p5: Quad, q3: Quad) -> None:
        def addr_from_plus(pq: Quad) -> str:
            base = pq.a1
            off = pq.a2.index & 0xFFFFFFFF
            if base.kind == OperandKind.PARAM:
                xr = self._param_base_reg.get(base.raw, "XWA")
            elif base.kind == OperandKind.TEMP and base.raw in self._ptr_reg:
                xr = self._ptr_reg[base.raw]
                off = (self._ptr_offset.get(base.raw, 0) + off) & 0xFFFFFFFF
            else:
                xr = "XWA"
            return f"({xr}+0x{off:x})" if off else f"({xr})"

        a0 = self._deref_addr(q0.a2.base)
        a1 = addr_from_plus(p1)
        b1 = addr_from_plus(p2)
        a2 = addr_from_plus(p3)
        b2 = addr_from_plus(p4)
        a3 = addr_from_plus(p5)

        self._emit(f"ld{TAB}DE,{a0}")
        self._emit(f"ld{TAB}WA,{b1}")
        self._emit(f"ld{TAB}{a1},WA")
        self._emit(f"ld{TAB}WA,{b2}")
        self._emit(f"ld{TAB}{a2},WA")
        self._emit(f"ld{TAB}{a3},DE")
        self._flags_reg = None

    def _emit_store_shift_mask_u32(self, q0: Quad, q1: Quad,
                                   q2: Quad, q3: Quad) -> None:
        src_xr = self._ptr_reg.get(q0.a2.raw, "XHL")
        sh = q1.a2.index & 0x1F
        sh_imm = 0 if sh == 16 else sh
        self._emit(f"ld{TAB}({q0.a1.name}),{src_xr}")
        self._emit(f"ld{TAB}XDE,{src_xr}")
        self._emit(f"srl{TAB}0x{sh_imm:x},XDE")
        self._emit(f"and{TAB}XDE,0x{q2.a2.index & 0xFFFFFFFF:x}")
        self._ptr_reg[q2.re.raw] = "XDE"
        if q3.a1.kind in (OperandKind.LOCAL, OperandKind.TEMP):
            self._ptr_reg[q3.a1.raw] = "XDE"
            self.alloc.mapping[q3.a1.raw] = "XDE"
        self._flags_reg = None

    def _emit_u32_mod_return(self, q0: Quad, q1: Quad, q2: Quad,
                             q3: Quad, q4: Quad) -> None:
        off = self.param_off.get(q0.a2.index, 4)
        self._emit(f"ld{TAB}WA,(XSP+0x{off:x})")
        ext = "exts" if self._signed_op(q0.a2) else "extz"
        self._emit(f"{ext}{TAB}XWA")
        self._emit(f"ld{TAB}XBC,XWA")
        self._emit(f"inc{TAB}0x1,XBC")
        self._load_u32_into("XWA", q2.a1)
        helper = "C9H_remlu"
        if helper not in self.externs:
            self.externs.append(helper)
        self._emit(f"cal{TAB}{helper}")
        self._epilogue_and_ret()

    def _emit_byte_slot_offset_call(self, q0: Quad, q1: Quad, q2: Quad,
                                    q3: Quad, q4: Quad, q5: CallArg,
                                    q6: CallArg, q7: Call) -> None:
        slot_r = self.reg(q0.a2)
        if slot_r is None:
            raise SelectError(f"byte slot non alloué: {q0.a2.raw}")
        slot_lo = self._BYTE_REG.get(slot_r, slot_r)
        self._emit(f"ld{TAB}XWA,0x0")
        if slot_lo != "A":
            self._emit(f"ld{TAB}A,{slot_lo}")
        sh = ((q1.a2.index & 0xFFFFFFFF).bit_length() - 1) & 0x1F
        self._emit(f"sll{TAB}0x{sh:x},XWA")
        self._emit(f"add{TAB}XWA,0x{q2.a2.index & 0xFFFFFFFF:x}")
        self._emit(f"ld{TAB}({q4.a1.name}),{slot_lo}")
        self._emit(f"push{TAB}XWA")
        off = self.param_off.get(q6.arg.index, 4) + 4
        self._emit(f"ld{TAB}XWA,(XSP+0x{off:x})")
        self._emit(f"push{TAB}XWA")
        self._emit(f"cal{TAB}{q7.target.lstrip('@')}")
        if q7.arg_bytes:
            self._emit(f"inc{TAB}0x{q7.arg_bytes:x},XSP")
        self._arg_depth = 0
        self._flags_reg = None
        self._hl_holds = None

    def _emit_counted_callback_store(self, q0: Quad, q1: Quad, q2: Quad,
                                     q3: Quad, q4: Quad, q5: Quad,
                                     q6: Quad, q7: Quad, q8: Quad,
                                     q9: Quad, q10: Quad, q11: Quad,
                                     q12: Quad, q13: Quad) -> None:
        self._emit(f"ld{TAB}A,({q0.a2.name})")
        self._emit(f"extz{TAB}WA")
        self._emit(f"muls{TAB}XWA,0x{q1.a2.index & 0xFFFF:x}")
        self._emit(f"ld{TAB}BC,WA")
        self._emit(f"lda{TAB}XDE,{q2.a1.name}")
        line_off = self.param_off.get(q5.a2.index, 4)
        self._emit(f"ld{TAB}A,(XSP+0x{line_off:x})")
        self._emit(f"ld{TAB}(XDE+BC),A")
        self._emit(f"ld{TAB}A,({q6.a2.name})")
        self._emit(f"extz{TAB}WA")
        self._emit(f"muls{TAB}XWA,0x{q7.a2.index & 0xFFFF:x}")
        self._emit(f"ld{TAB}BC,WA")
        self._emit(f"lda{TAB}XDE,{q8.a1.name} + 0x{q10.a2.index & 0xFFFFFFFF:x}")
        cb_off = self.param_off.get(q10.a2.index, 4)
        self._emit(f"ld{TAB}XWA,(XSP+0x{cb_off:x})")
        self._emit(f"ld{TAB}(XDE+BC),XWA")
        self._emit(f"incb{TAB}0x1,({q12.a1.name})")
        self._emit(f"ld{TAB}L,({q13.a1.name})")
        self._emit(f"dec{TAB}0x1,L")
        self._flags_reg = None
        self._hl_holds = None

    def _emit_item(self, it) -> None:
        self._pos_cur = self._pos_of_item.get(id(it))
        if _debug_lignes():
            _lc = getattr(it, "ligne_c", 0) or getattr(it, "line", 0)
            if _lc:
                self._ligne_c = _lc
        self._masque_prec = getattr(self, "_masque_pose", None)
        self._masque_pose = None
        if not self._coupe("V2_NO_PTR_REG_PERIME"):
            self._purger_caches_perimes()
        if isinstance(it, FuncEnd):
            if self._exit_label is not None and self._cur_emitting_bid == self._exit_bid:
                self.out.append(f"L{self._exit_label}:  ;1 ")
                self._used_labels.add(self._exit_label)
                self._epilogue_and_ret()
                return
            if self._last_was_ret:
                return
            if self._exit_label is not None:
                self._emit(f"j{TAB}L{self._exit_label}")
                self._used_labels.add(self._exit_label)
                return
            self._epilogue_and_ret()
            return
        if isinstance(it, InlineAsm):
            self.out.append(it.text)
            self._last_was_ret = it.text.strip().split()[:1] == ["ret"]
            self._flags_reg = None
            self._hl_holds = None
            return
        if isinstance(it, Branch):
            if it.kind == "jmp":
                no_epi = (not self.alloc.callee_saved_used
                          and not self.fn.is_interrupt and not self._frame_size)
                if no_epi and self._target_is_void_return(it.target) \
                        and self._bid_of_label(it.target) != self._cur_next_bid:
                    self._emit("ret")
                    if it.target in self._exit_redirect.values():
                        self._used_labels.add(it.target)
                    return
                tgt = self._exit_redirect.get(it.target, it.target)
                seen: set[int] = set()
                while tgt not in seen:
                    seen.add(tgt)
                    tbid = self._bid_of_label(tgt)
                    if tbid is None or tbid not in self._absorbed:
                        break
                    tbb = next((b for b in self.cfg.blocks if b.bid == tbid), None)
                    if tbb is None:
                        break
                    content = [x for x in tbb.items
                               if not isinstance(x, FuncEnd)]
                    if len(content) == 1 and isinstance(content[0], Branch) \
                            and content[0].kind == "jmp":
                        tgt = self._exit_redirect.get(content[0].target,
                                                       content[0].target)
                    else:
                        break
                _tb = self._bid_of_label(tgt)
                if _tb is not None and _tb in self._absorbed:
                    _tbb = next((b for b in self.cfg.blocks
                                 if b.bid == _tb), None)
                    if _tbb is not None and _tbb.items \
                            and all(isinstance(x, FuncEnd)
                                    for x in _tbb.items):
                        self._epilogue_and_ret()
                        return
                if self._bid_of_label(tgt) != self._cur_next_bid:
                    self._emit(f"j{TAB}L{tgt}")
                    self._used_labels.add(tgt)
            if it.kind in ("true", "false") and it.cond is not None \
                    and not self._coupe("V2_NO_BRANCHE_NON_FUSIONNEE"):
                c = it.cond
                tgt = self._exit_redirect.get(it.target, it.target)
                if c.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW,
                              OperandKind.IMM_LU, OperandKind.IMM_L):
                    vk = c.index or 0
                else:
                    vk = None
                    if c.kind == OperandKind.TEMP:
                        if not hasattr(self, "_ndefs_branche"):
                            nd: dict[str, int] = {}
                            for _bb in self.cfg.blocks:
                                for _it in _bb.items:
                                    if isinstance(_it, Quad) and _it.re is not None \
                                            and _it.re.kind == OperandKind.TEMP:
                                        nd[_it.re.raw] = nd.get(_it.re.raw, 0) + 1
                            self._ndefs_branche = nd
                        d = self._def_by_temp.get(c.raw)
                        if d is not None and self._ndefs_branche.get(c.raw) == 1 \
                                and d.op == "=" and d.a2 is not None \
                                and d.a2.kind in (OperandKind.IMM_U,
                                                  OperandKind.IMM_RAW,
                                                  OperandKind.IMM_LU,
                                                  OperandKind.IMM_L):
                            vk = d.a2.index or 0
                if vk is not None:
                    if (vk != 0) == (it.kind == "true") \
                            and self._bid_of_label(tgt) != self._cur_next_bid:
                        self._emit(f"j{TAB}L{tgt}")
                        self._used_labels.add(tgt)
                    return
                r = self.reg(c) if c.kind in (OperandKind.TEMP,
                                              OperandKind.LOCAL) else None
                if r is not None:
                    self._emit(f"cp{TAB}{r},0x0")
                elif c.kind in (OperandKind.TEMP, OperandKind.LOCAL) \
                        and c.raw in self._spill_off:
                    byte = self._is_byte(c)
                    self._emit(f"cp{'b' if byte else 'w'}{TAB}"
                               f"{self._mem_or_reg(c, byte)},0x0")
                else:
                    raise SelectError(f"branche non fusionnée sur {c!r}")
                self._emit(f"j{TAB}{'ne' if it.kind == 'true' else 'eq'},L{tgt}")
                self._used_labels.add(tgt)
                self._flags_reg = None
            return
        if isinstance(it, Quad):
            if getattr(self, "_maillons_perdus", None):
                self._relire_maillons_perdus(
                    ((it.a1, it.a2) if it.a1 is not None
                     and it.a1.kind == OperandKind.DEREF
                     and not self._coupe("V2_NO_MAILLON_BASE_STORE")
                     else (it.a2,)) if it.op == "=" else (it.a1, it.a2),
                                             self._pos_of_item.get(id(it)))
            self._abriter_tenu_avant(it)
            _tick_avant = self._x_tick
            self._quad_en_cours = it
            self._emit_quad(it)
            _pp = getattr(self, "_precopie_en_pile", None)
            if _pp is not None:
                _t, _dxp, _fin, _occp = _pp
                _pos_it = self._pos_of_item.get(id(it))
                if _pos_it is not None and _pos_it >= _fin:
                    _re = getattr(it, "re", None)
                    if _re is not None and (
                            self._ptr_reg.get(_re.raw) == _dxp
                            or self._loaded_base.get(_dxp) == _re.raw):
                        _iv_t = self.fl.intervals.get(_t)
                        _lib = None if self._coupe("V2_NO_PRECOPIE_POP_AILLEURS") \
                            or _iv_t is None else next(
                                (x for x in ("XDE", "XBC", "XHL", "XWA",
                                             "XIY", "XIZ", "XIX")
                                 if x != _dxp
                                 and x != self._ptr_reg.get(_re.raw)
                                 and (self._XLOW16[x] not in ("IX", "IY", "IZ")
                                      or self._ixyz_libre(self._XLOW16[x]))
                                 and self._banc_libre_sur(x, _pos_it, _iv_t.end,
                                                          {_t})), None)
                        if _lib is None:
                            raise SelectError("pré-copie en pile : le résultat occupe "
                                              f"{_dxp}")
                        _dxp = _lib
                        self._ptr_reg[_t] = _lib
                    self._emit(f"pop{TAB}{_dxp}")
                    self._arg_depth -= 4
                    self._loaded_base[_dxp] = _t
                    getattr(self, "_x_tenu", {}).pop(_dxp, None)
                    self._precopie_en_pile = None
            self._noter_resultat_quad(it, _tick_avant)
            if getattr(self, "_maillons_perdus", None):
                for _d in self._definis_par(it):
                    self._maillons_perdus.discard(_d.raw)
            _ps = getattr(self, "_pending_post_store", None)
            if _ps is not None:
                self._pending_post_store = None
                _off, _reg = _ps
                self._emit(f"ld{TAB}(XSP+0x{_off:x}),{_reg}")
            _pa = getattr(self, "_pop_apres", {}).get(id(it))
            if _pa is not None:
                self._emit(f"pop{TAB}{_pa}")
                self._arg_depth -= 4
            if _ps is None:
                self._ranger_maillon_traversant(it)
            return
        if isinstance(it, (CallArg, Call)):
            if isinstance(it, CallArg) and getattr(self, "_maillons_perdus", None):
                self._relire_maillons_perdus((it.arg,),
                                             self._pos_of_item.get(id(it)))
            _d0 = self._arg_depth
            _tk0 = self._x_tick
            self._emit_call(it)
            if isinstance(it, Call) and not self._coupe("V2_NO_TENU_RESULTAT_APPEL"):
                _rr = getattr(it, "result", None)
                _xr = self._ptr_reg.get(_rr.raw) if _rr is not None else None
                if _xr in self._XLOW16 \
                        and self.__dict__.get("_x_dest_ecrit", {}).get(_xr, 0) > _tk0:
                    self._noter_tenu(_xr, _rr.raw)
                    if not self._coupe("V2_NO_BASE_RESULTAT_APPEL"):
                        self._loaded_base[_xr] = _rr.raw
            if isinstance(it, CallArg):
                self._cargs_ouverts = getattr(self, "_cargs_ouverts", 0) \
                    + max(0, self._arg_depth - _d0)
            else:
                self._cargs_ouverts = max(
                    0, getattr(self, "_cargs_ouverts", 0) - (it.arg_bytes or 0))
            return
        raise SelectError(f"item non géré: {it!r}")

    def _noter_def_chaine(self, q: Quad, n_avant: int) -> None:
        if q.op != "=" or q.a1.kind != OperandKind.TEMP \
                or self._coupe("V2_NO_COPIE_CHAINE_JOINTURE"):
            return
        _x = self._ptr_reg.get(q.a1.raw)
        if not _x or not _x.startswith("X"):
            return
        _d = self.__dict__.setdefault("_defs_xreg", {}).setdefault(q.a1.raw, [])
        if len(_d) != n_avant:
            return
        _der = self.out[-1].split("\t") if self.out else []
        _dst = _der[2].split(",")[0] if len(_der) > 2 and _der[1] in ("ld", "lda") else None
        if self._loaded_base.get(_x) == q.a1.raw or _dst == _x:
            _d.append(_x)

    def _emit_quad(self, q: Quad) -> None:
        if _debug_lignes():
            self._ligne_c = q.line
        _n_out = len(self.out)
        self._emit_quad_base(q)
        self._jonction_dans_alloc(q, _n_out)
        if q.op == "=" and q.a1 is not None and q.a1.kind == OperandKind.DEREF \
                and q.re is not None and q.re.kind == OperandKind.TEMP \
                and q.a2 is not None and q.a2.kind != OperandKind.DEREF \
                and q.re.raw != q.a2.raw and q.re.raw in self._used \
                and not self._coupe("V2_NO_RESULTAT_AFFECTATION_MEM"):
            self._emit_quad_base(Quad(op="=", a1=q.re, a2=q.a2, re=q.re, line=q.line))

    def _jonction_dans_alloc(self, q: Quad, n_out: int) -> None:
        re = q.re
        if re is None or re.kind != OperandKind.TEMP or q.op in ("JMP", "FALSE", "TRUE") \
                or re.raw in self._spill_off or not self._temp_multi_def(re.raw) \
                or self._coupe("V2_NO_JONCTION_DANS_ALLOC"):
            return
        if (self._type_size(self._op_type(re)) or 0) != 4 \
                or self._ptr_offset.get(re.raw) or self._indexed_addr.get(re.raw):
            return
        _rd = self.reg(re)
        _xa = self._X_OF.get(_rd, _rd) if _rd else None
        _xp = self._ptr_reg.get(re.raw)
        _src = q.a2 if q.op == "=" and q.a1 is not None and q.a1.raw == re.raw else None
        if _xp in self._XLOWS and not self._x_tient_copie(_xp, re) \
                and not (_src is not None and self._x_tient_copie(_xp, _src)):
            _der = self.out[-1].strip().split(TAB) if len(self.out) > n_out else []
            if not (len(_der) >= 2 and _der[0] in ("ld", "lda", "extz", "exts")
                    and _der[1].split(",")[0] == _xp):
                _xp = None
        if _xa not in self._XLOWS or _xp not in self._XLOWS or _xp == _xa \
                or self._r16_habite(self._XLOWS[_xa], q):
            return
        self._emit(f"ld{TAB}{_xa},{_xp}")
        self._ptr_reg[re.raw] = _xa
        self._loaded_base[_xa] = re.raw
        self._x_tenu[_xa] = (re.raw, self._x_ecrit.get(_xa, 0))

    def _emit_quad_base(self, q: Quad) -> None:
        op = q.op
        self._hl_holds = None
        if id(q) in getattr(self, "_copy_fold_skip", ()):
            return
        if id(q) in getattr(self, "_mul_elargi_skip", ()):
            return
        if id(q) in getattr(self, "_mul_elargi", ()):
            self._emit_mul_elargi(q)
            return
        if op == "=" and self._copie_agregat(q):
            return
        if id(q) in self._scaled_emit:
            self._emit_scaled_addr(self._scaled_emit[id(q)], q)
            return
        if id(q) in self._scaled_skip:
            return
        if id(q) in self._const_scaled_emit:
            self._emit_const_scaled_addr(self._const_scaled_emit[id(q)])
            return
        if id(q) in self._const_scaled_skip:
            return
        if id(q) in self._indexed_emit:
            self._emit_indexed_addr(self._indexed_emit[id(q)], q)
            return
        if id(q) in self._indexed_load_emit:
            self._emit_indexed_load_only(self._indexed_load_emit[id(q)])
            return
        if id(q) in self._indexed_skip:
            return
        if id(q) in self._byte_rmw_emit:
            self._emit_byte_rmw_chain(self._byte_rmw_emit[id(q)])
            return
        if id(q) in self._byte_rmw_skip:
            return
        if self._is_sym_quad(q):
            return
        if self._is_frame_quad(q):
            self._emit_frame_quad(q)
            return
        if self._is_const_addr_quad(q):
            self._emit_const_addr_quad(q)
            return
        if self._is_ptr_quad(q):
            _nd = (len(getattr(self, "_defs_xreg", {}).get(q.a1.raw, ()))
                   if q.a1 is not None else 0)
            self._emit_ptr_quad(q)
            self._noter_def_chaine(q, _nd)
            return
        if op == "=":
            _n0 = len(self.out)
            _nd = len(getattr(self, "_defs_xreg", {}).get(q.a1.raw, ()))
            self._emit_assign(q)
            self._noter_def_chaine(q, _nd)
            self._copie_vers_chaine(q, _n0)
            return
        if op in _ALU_REG:
            if self._neutre_sur_produit(q):
                return
            self._emit_binop(q)
            return
        if op in ("+=", "-="):
            self._emit_compound(q)
            return
        if op in ("&=", "|=", "^=") and q.a1.kind == OperandKind.SYMBOL \
                and q.a1.name:
            self._emit_compound_logical_sym(q)
            return
        if op in ("&=", "|=", "^=") and q.a1.kind in (OperandKind.TEMP,
                                                       OperandKind.LOCAL,
                                                       OperandKind.PARAM):
            self._emit_compound_logical_reg(q)
            return
        if op in ("/=", "%=") and q.a1.kind in (OperandKind.TEMP,
                                                  OperandKind.LOCAL):
            r = self.reg(q.a1)
            if q.a2.kind not in (OperandKind.IMM_U, OperandKind.IMM_RAW):
                raise SelectError(f"compound div src non-imm: {q.a2.raw}")
            if r is None:
                if q.a1.raw not in self._spill_off:
                    raise SelectError(f"compound div sur non-vreg: {q.a1.raw}")
                mem = self._mem_or_reg(q.a1, False)
                self._emit(f"ld{TAB}WA,{mem}")
                self._emit(f"extz{TAB}XWA")
                self._emit(f"div{TAB}XWA,0x{q.a2.index & 0xFFFF:x}")
                self._emit(f"ld{TAB}{mem},{'QWA' if op == '%=' else 'WA'}")
                self._flags_reg = None
                return
            if r != "WA":
                self._emit(f"ld{TAB}WA,{r}")
            self._emit(f"extz{TAB}XWA")
            self._emit(f"div{TAB}XWA,0x{q.a2.index & 0xFFFF:x}")
            result_lo = "QWA" if op == "%=" else "WA"
            result_lo = self._srcs_largeur_de(r, result_lo)
            if r != result_lo:
                self._emit(f"ld{TAB}{r},{result_lo}")
            self._flags_reg = None
            return
        if op in ("<<=", ">>=") and q.a1.kind == OperandKind.PARAM \
                and self._type_size(self._op_type(q.a1)) == 4 \
                and q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_LU,
                                   OperandKind.IMM_L, OperandKind.IMM_RAW):
            off = self.param_off.get(q.a1.index, 4) + self._arg_depth
            mem = f"(XSP+0x{off:x})"
            signed = self._signed_op(q.a1)
            if op == "<<=":
                mnem = "sla" if signed else "sll"
            else:
                mnem = "sra" if signed else "srl"
            k = q.a2.index & 0x1F
            self._emit(f"ld{TAB}XWA,{mem}")
            if k or self._coupe("V2_NO_DECALAGE_IMM_DECOUPE"):
                self._emit(f"{mnem}{TAB}0x{k:x},XWA")
            self._emit(f"ld{TAB}{mem},XWA")
            self._flags_reg = None
            return
        if op in ("<<=", ">>=") and q.a1.kind == OperandKind.SYMBOL \
                and q.a1.name:
            sz = self._type_size(self._op_type(q.a1)) or 2
            if sz <= 2:
                byte = sz == 1
                signed = self._signed_op(q.a1)
                if op == "<<=":
                    base = "sla" if signed else "sll"
                else:
                    base = "sra" if signed else "srl"
                suffix = "b" if byte else "w"
                addr = f"({q.a1.name})"
                if q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW) \
                        and (q.a2.index & 0xFFFF) == 1:
                    self._emit(f"{base}{suffix}{TAB}{addr}")
                    self._flags_reg = None
                    return
            if q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_LU,
                             OperandKind.IMM_L, OperandKind.IMM_RAW):
                signed = self._signed_op(q.a1)
                if op == "<<=":
                    mnem = "sla" if signed else "sll"
                else:
                    mnem = "sra" if signed else "srl"
                k = q.a2.index & 0x1F
                addr = f"({q.a1.name})"
                _r = "XWA" if sz >= 4 else ("WA" if sz >= 2 else "A")
                self._emit(f"ld{TAB}{_r},{addr}")
                if k or self._coupe("V2_NO_DECALAGE_IMM_DECOUPE"):
                    self._emit(f"{mnem}{TAB}0x{k:x},{_r}")
                self._emit(f"ld{TAB}{addr},{_r}")
                self._flags_reg = None
                return
        if op in ("<<=", ">>=") and q.a1.kind == OperandKind.PARAM \
                and (self._type_size(self._op_type(q.a1)) or 2) <= 2 \
                and q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW):
            _sz = self._type_size(self._op_type(q.a1)) or 2
            _byte = _sz == 1
            _signed = self._signed_op(q.a1)
            _base = ("sla" if _signed else "sll") if op == "<<=" \
                else ("sra" if _signed else "srl")
            _k = (q.a2.index or 0) & 0x1F
            _r = self.reg(q.a1)
            if _r is not None:
                _rr = self._BYTE_REG.get(_r, _r) if _byte else _r
                self._emit(f"{_base}{TAB}0x{_k:x},{_rr}")
            else:
                _addr = f"(XSP+0x{self.param_off.get(q.a1.index, 4) + self._arg_depth:x})"
                if _k == 1:
                    self._emit(f"{_base}{'b' if _byte else 'w'}{TAB}{_addr}")
                else:
                    _sc = "A" if _byte else "WA"
                    self._emit(f"ld{TAB}{_sc},{_addr}")
                    self._emit(f"{_base}{TAB}0x{_k:x},{_sc}")
                    self._emit(f"ld{TAB}{_addr},{_sc}")
            self._flags_reg = None
            return
        if op in ("<<=", ">>=") and q.a1.kind in (OperandKind.TEMP,
                                                   OperandKind.LOCAL):
            r = self.reg(q.a1)
            if r is None and q.a1.raw in self._spill_off \
                    and q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW) \
                    and (self._type_size(self._op_type(q.a1)) or 2) <= 2 \
                    and not self._coupe("V2_NO_DECALAGE_COMPOSE_SPILLE"):
                _byte = (self._type_size(self._op_type(q.a1)) or 2) == 1
                _signed = self._signed_op(q.a1)
                _base = ("sla" if _signed else "sll") if op == "<<=" \
                    else ("sra" if _signed else "srl")
                _k = (q.a2.index or 0) & 0x1F
                _addr = f"(XSP+0x{self._spill_off[q.a1.raw] + self._arg_depth:x})"
                if _k == 1:
                    self._emit(f"{_base}{'b' if _byte else 'w'}{TAB}{_addr}")
                elif _k:
                    _w = self._safe_scratch(q=q, resultat_ok=False)
                    _sc = self._BYTE_REG[_w] if _byte else _w
                    self._emit(f"ld{TAB}{_sc},{_addr}")
                    self._emit(f"{_base}{TAB}0x{_k:x},{_sc}")
                    self._emit(f"ld{TAB}{_addr},{_sc}")
                self._flags_reg = None
                return
            if r is None:
                raise SelectError(f"compound shift sur non-vreg: {q.a1.raw}")
            byte = self._is_byte(q.a1)
            if byte and r in self._BYTE_REG:
                r = self._BYTE_REG[r]
            signed = self._signed_op(q.a1)
            if op == "<<=":
                mnem = "sla" if signed else "sll"
            else:
                mnem = "sra" if signed else "srl"
            if q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW):
                if (q.a2.index & 0x1F) or self._coupe("V2_NO_DECALAGE_IMM_DECOUPE"):
                    self._emit(f"{mnem}{TAB}0x{q.a2.index & 0x1F:x},{r}")
                self._flags_reg = None
                return
            raise SelectError(f"compound shift non-imm: {q.a2.raw}")
        if op in ("/=", "%="):
            if not self._is_u32(q.a1) and self.reg(q.a1) is not None:
                self._emit_muldiv(Quad(q.op[0], q.a1, q.a2, q.a1, q.line))
                return
            if not self._is_u32(q.a1) \
                    and q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW):
                mem = None
                if q.a1.kind == OperandKind.PARAM:
                    off = self.param_off.get(q.a1.index, 4) + self._arg_depth
                    mem = f"(XSP+0x{off:x})"
                elif q.a1.kind == OperandKind.SYMBOL and q.a1.name:
                    mem = f"({q.a1.name})"
                if mem is not None:
                    signed = self._signed_op(q.a1)
                    byte = self._is_byte(q.a1)
                    n = q.a2.index & (0xFF if byte else 0xFFFF)
                    if byte:
                        self._emit(f"ld{TAB}A,{mem}")
                        self._emit(f"{'exts' if signed else 'extz'}{TAB}WA")
                        self._emit(f"{'divs' if signed else 'div'}{TAB}WA,0x{n:x}")
                        res = "W" if op == "%=" else "A"
                    else:
                        self._emit(f"ld{TAB}WA,{mem}")
                        self._emit(f"{'exts' if signed else 'extz'}{TAB}XWA")
                        self._emit(f"{'divs' if signed else 'div'}{TAB}XWA,0x{n:x}")
                        res = "QWA" if op == "%=" else "WA"
                    self._emit(f"ld{TAB}{mem},{res}")
                    self._flags_reg = None
                    return
        if op in ("*", "/", "%"):
            self._emit_muldiv(q)
            return
        if op in ("<<", ">>"):
            if self._neutre_sur_produit(q):
                return
            self._emit_shift(q)
            return
        if op == "UMINUS":
            if self._is_u32(q.re):
                xreg = self._ptr_reg.get(q.re.raw)
                if xreg is None and not self._coupe("V2_NO_UMINUS32_ALLOCATEUR"):
                    _r = self.reg(q.re)
                    xreg = _r if (_r and _r.startswith("X")) else self._X_OF.get(_r or "")
                _spille = (self.reg(q.re) is None and q.re.kind == OperandKind.TEMP
                           and q.re.raw in self._spill_off
                           and not self._coupe("V2_NO_UMINUS32_SPILL"))
                if xreg is None and _spille:
                    _w = self._scratch_hors_chaine_xwa(q, False)
                    xreg = self._X_OF.get(_w, _w if (_w or "").startswith("X") else None)
                xreg = xreg or "XHL"
                if _spille:
                    self._pending_post_store = (
                        self._spill_off[q.re.raw] + self._arg_depth, xreg)
                self._load_u32_into(xreg, q.a1)
                lo = self._XLOW16.get(xreg, "HL")
                hi = "Q" + lo
                self._emit(f"cpl{TAB}{lo}")
                self._emit(f"cpl{TAB}{hi}")
                self._emit(f"inc{TAB}0x1,{xreg}")
                self._flags_reg = None
                if q.re.kind == OperandKind.TEMP and not _spille \
                        and not self._coupe("V2_NO_UMINUS32_NOTE"):
                    self._noter_tenu(xreg, q.re.raw)
                return
            r = self.reg(q.re)
            if r is None and q.re.kind == OperandKind.TEMP \
                    and not _genv("V2_NO_NEG_SPILL"):
                r = self._scratch_hors_chaine_xwa(q, False)
                _sc = self._BYTE_REG.get(r, r) if self._is_byte(q.re) else r
                if q.re.raw in self._spill_off:
                    self._pending_post_store = (
                        self._spill_off[q.re.raw] + self._arg_depth, _sc)
                else:
                    self._temp_override[q.re.raw] = _sc
            if r is None:
                raise SelectError(f"UMINUS sans reg: {q.re.raw}")
            byte_dst = self._is_byte(q.re) and r in self._BYTE_REG
            target = self._BYTE_REG[r] if byte_dst else r
            a1_r = self.reg(q.a1)
            if a1_r != target:
                self._load_src_into(target, q.a1)
            self._emit_neg(target)
            self._flags_reg = None
            self._hl_holds = q.re.raw if r == "HL" and not byte_dst else None
            return
        if op in ("~", "COMPL"):
            if self._is_u32(q.re):
                xreg = self._ptr_reg.get(q.re.raw, "XHL")
                _noter = False
                if q.re.raw not in self._ptr_reg and q.re.kind == OperandKind.TEMP \
                        and not self._coupe("V2_NO_COMPL32_ALLOCATEUR"):
                    _r = self.reg(q.re)
                    _x = self._X_OF.get(_r, _r) if _r else None
                    if _x in self._XLOW16:
                        xreg = _x
                    _noter = True
                    if _r is None and q.re.raw in self._spill_off \
                            and not self._coupe("V2_NO_COMPL32_SPILL"):
                        _w = self._scratch_hors_chaine_xwa(q, False)
                        xreg = self._X_OF.get(_w, xreg)
                        self._pending_post_store = (
                            self._spill_off[q.re.raw] + self._arg_depth, xreg)
                self._load_u32_into(xreg, q.a1)
                lo = self._XLOW16.get(xreg, "HL")
                hi = "Q" + lo
                self._emit(f"cpl{TAB}{lo}")
                self._emit(f"cpl{TAB}{hi}")
                if _noter:
                    self._ptr_reg[q.re.raw] = xreg
                    self._noter_tenu(xreg, q.re.raw)
                self._flags_reg = None
                return
            rr = self.reg(q.re)
            _xch = self._ptr_reg.get(q.re.raw) if q.re is not None else None
            _dans_chaine = (_xch in self._XLOW16
                            and not self._coupe("V2_NO_COMPL_DANS_CHAINE"))
            if _dans_chaine:
                rr = self._XLOW16[_xch]
            _case_compl = None
            if rr is None and q.re is not None and q.re.raw in self._spill_off \
                    and not self._coupe("V2_NO_COMPL_SPILL"):
                rr = self._scratch_resultat_spille(q)
                _case_compl = self._spill_off[q.re.raw]
            if rr is None:
                raise SelectError(f"~ sans reg: {q!r}")
            a1_r = self.reg(q.a1)
            byte_dst = self._is_byte(q.re) and rr in self._BYTE_REG
            target = self._BYTE_REG[rr] if byte_dst else rr
            if _case_compl is not None:
                self._pending_post_store = (_case_compl + self._arg_depth, target)
            if a1_r == "WA" and not byte_dst:
                self._emit("cpl\tWA")
                if rr != "WA":
                    self._emit(f"ld{TAB}{rr},WA")
            else:
                if a1_r != target:
                    self._load_src_into(target, q.a1)
                self._emit(f"cpl{TAB}{target}")
            self._flags_reg = None
            self._hl_holds = q.re.raw if rr == "HL" else None
            if _dans_chaine:
                self._noter_tenu(_xch, q.re.raw)
                if q.re.raw in self._spill_off:
                    self._emit(f"ld{TAB}(XSP+0x{self._spill_off[q.re.raw] + self._arg_depth:x}),{target}")
            return
        if op in _CMP_TRUE_JUMP:
            self._emit_compare_value(q)
            return
        if op in ("*=", "/=", "%=") and q.re is not None \
                and q.re.kind == OperandKind.TEMP \
                and not self._coupe("V2_NO_COMPOSE_MULDIV"):
            q1 = Quad(op[0], q.a1, q.a2, q.re, q.line)
            q2 = Quad("=", q.a1, q.re, q.re, q.line)
            _p = self._pos_of_item.get(id(q))
            if _p is not None:
                self._pos_of_item[id(q1)] = _p
                self._pos_of_item[id(q2)] = _p
            self._emit_quad(q1)
            self._emit_quad(q2)
            return
        raise SelectError(f"quad op non géré: {op}")

    def _is_returned_temp(self, op) -> bool:
        if op is None or op.kind not in (OperandKind.TEMP, OperandKind.LOCAL):
            return False
        return op.raw in self._returned_temps

    def _emit_compare_value(self, q: Quad) -> None:
        dst = self.reg(q.re)
        if dst is None and q.re is not None \
                and q.re.kind == OperandKind.TEMP \
                and not _genv("V2_NO_CMP_VALEUR_SPILL"):
            dst = self._scratch_hors_chaine_xwa(q, False)
            _sc = self._BYTE_REG.get(dst, dst) if self._is_byte(q.re) else dst
            if q.re.raw in self._spill_off:
                self._pending_post_store = (
                    self._spill_off[q.re.raw] + self._arg_depth, _sc)
            else:
                self._temp_override[q.re.raw] = _sc
        if dst is None:
            raise SelectError(f"compare-value sans reg dest: {q.re.raw}")
        if self._is_returned_temp(q.re):
            byte_re = self._is_byte(q.re)
            ret_reg = "HL"
            if dst != ret_reg and dst not in ("HL", "L"):
                self.alloc.mapping[q.re.raw] = ret_reg
                dst = ret_reg
        a1, a2 = q.a1, q.a2
        if q.op in ("==", "!=") and self._type_size(self._op_type(a1)) == 4 \
                and a2.kind in (OperandKind.IMM_U, OperandKind.IMM_LU,
                                OperandKind.IMM_RAW) \
                and (a2.index & 0xFFFFFFFF) == 0:
            self._emit_or_test_zero(a1, q)
            cc_map = _CMP_TRUE_JUMP_S if self._cmp_signed(q) else _CMP_TRUE_JUMP
            self._emit(f"scc{TAB}{cc_map[q.op]},{dst}")
            self._flags_reg = None
            self._hl_holds = q.re.raw if dst == "HL" else None
            return
        if a1.kind == OperandKind.DEREF or a2.kind == OperandKind.DEREF:
            self._emit_cp_deref(a1, a2, q)
            cc_map = _CMP_TRUE_JUMP_S if self._cmp_signed(q) else _CMP_TRUE_JUMP
            self._emit(f"scc{TAB}{cc_map[q.op]},{dst}")
            self._flags_reg = None
            self._hl_holds = q.re.raw if dst == "HL" else None
            return
        a1r = self.reg(a1)
        a2_imm = a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW) or (
            a2.kind == OperandKind.IMM_L
            and (self._type_size(self._op_type(a1)) or 2) <= 2
            and not self._coupe("V2_NO_CP_IMM_L_ETROIT"))
        a1_mem = None
        if a1r is None and a1.kind == OperandKind.PARAM:
            a1_mem = f"(XSP+0x{self.param_off.get(a1.index, 4) + self._arg_depth:x})"
        elif a1r is None and a1.kind == OperandKind.SYMBOL and a1.name:
            a1_mem = f"({a1.name})"
        if self._is_u32(a1) or self._type_size(self._op_type(a1)) == 4:
            _sx, _abri32 = "XWA", False
            if not self._r16_libre_ici(q, "WA") \
                    and not self._coupe("V2_NO_CP32_SCRUTATEUR_HORS_WA"):
                _ban2 = {self._banque_r16(r) for r in (
                    self.reg(a2) if a2.kind in (OperandKind.TEMP, OperandKind.LOCAL,
                                                OperandKind.PARAM) else None,
                    self._x_prouve(a2)) if r}
                _ban2 = {self._banque_r16(self._XLOWS.get(r, r)) for r in _ban2 if r} | _ban2
                _xd = self._X_OF.get(dst) or self._SUB_TO_X.get(dst)
                _cands = tuple(dict.fromkeys(c for c in (_xd, "XHL", "XBC", "XDE") if c))
                _sx = next((c for c in _cands
                            if self._banque_r16(self._XLOW16[c]) not in _ban2
                            and self._r16_libre_ici(q, self._XLOW16[c])), None)
                if _sx is None:
                    _sx, _abri32 = "XWA", True
            if _abri32:
                self._emit(f"push{TAB}XWA")
                self._arg_depth += 4
            if _sx != "XWA" or _abri32:
                self._load_u32_into(_sx, a1)
                if a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW,
                               OperandKind.IMM_LU, OperandKind.IMM_L):
                    a2s = f"0x{a2.index & 0xFFFFFFFF:x}"
                else:
                    a2s = self._mem_or_reg(a2, False)
                    if a2s in self._X_OF and self._type_size(self._op_type(a2)) == 4:
                        a2s = self._X_OF[a2s]
                    _xa2 = self._x_prouve(a2)
                    if _xa2 is None and not self._coupe("V2_NO_CP32_A2_CHAINE_COPIE"):
                        _xa2 = self._x_prouve_copie(a2)
                    if _xa2 and _xa2 != a2s and _xa2 != _sx:
                        a2s = _xa2
                self._emit(f"cp{TAB}{_sx},{a2s}")
                if _abri32:
                    self._emit(f"pop{TAB}XWA")
                    self._arg_depth -= 4
            elif not self._cp32_a2_dans_xwa(a1, a2, q):
                self._load_u32_into("XWA", a1)
                if a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW,
                               OperandKind.IMM_LU, OperandKind.IMM_L):
                    a2s = f"0x{a2.index & 0xFFFFFFFF:x}"
                else:
                    a2s = self._mem_or_reg(a2, False)
                    if a2s in self._X_OF and self._type_size(self._op_type(a2)) == 4 \
                            and not _genv("V2_NO_CP32_FORME_X"):
                        a2s = self._X_OF[a2s]
                    _xa2 = self._x_prouve(a2)
                    if _xa2 is None and not self._coupe("V2_NO_CP32_A2_CHAINE_COPIE"):
                        _xa2 = self._x_prouve_copie(a2)
                    if _xa2 and _xa2 != a2s and _xa2 != "XWA" \
                            and not self._coupe("V2_NO_CP32_A2_CHAINE"):
                        a2s = _xa2
                self._emit(f"cp{TAB}XWA,{a2s}")
            cc_map = _CMP_TRUE_JUMP_S if self._cmp_signed(q) else _CMP_TRUE_JUMP
            self._emit(f"scc{TAB}{cc_map[q.op]},{dst}")
            self._flags_reg = None
            self._hl_holds = q.re.raw if dst == "HL" else None
            return
        if a1_mem is not None and a2_imm:
            cp = "cpb" if self._is_byte(a1) else "cpw"
            self._emit(f"{cp}{TAB}{a1_mem},0x{a2.index & 0xFF if cp == 'cpb' else a2.index & 0xFFFF:x}")
        else:
            if a1r is None:
                _scr = "WA"
                _r2w = self.reg(a2) if a2.kind in (OperandKind.TEMP,
                                                   OperandKind.LOCAL) else None
                _a2_wa = (_r2w in ("A", "W", "WA", "XWA", "QWA")
                          and not self._coupe("V2_NO_SCRUTATEUR_HORS_A2"))
                if self._wa_occupe(q) or _a2_wa:
                    _r2 = self.reg(a2)

                    def _fam(r):
                        return self._X_OF.get(r) or self._SUB_TO_X.get(r) or r
                    if dst in ("BC", "DE", "HL") and (
                            _r2 is None or _fam(_r2) != _fam(dst)):
                        _scr = dst
                    else:
                        _ev = (self._XLOWS.get(_r2, _r2),) if _r2 else ()
                        _scr = self._safe_scratch(evite=("WA",) + _ev, q=q)
                self._load_src_into(_scr, a1)
                a1r = _scr
            byte_a1 = self._is_byte(a1) and a1r in self._BYTE_REG
            _r16_a1 = a1r
            _hors_plage = False
            if byte_a1 and a2_imm and not self._coupe("V2_NO_CMP_OCTET_HORS_PLAGE"):
                _v16 = a2.index & 0xFFFF
                _sv = _v16 - 0x10000 if _v16 >= 0x8000 else _v16
                _s1 = self._op_type(a1) in _SIGNED_TYPES
                _hors_plage = not (-128 <= _sv <= 127) if _s1 else not (0 <= _sv <= 255)
            if byte_a1 and not _hors_plage:
                a1r = self._BYTE_REG[a1r]
            _vf = (a2.index or 0) & 0xFFFFFFFF if (a2_imm or a2.kind in (
                OperandKind.IMM_L, OperandKind.IMM_LU)) else 0
            _vfs = _vf - 0x100000000 if _vf >= 0x80000000 else _vf
            _imm32 = (a2_imm and byte_a1 and _r16_a1 in self._X_OF
                      and a2.kind in (OperandKind.IMM_L, OperandKind.IMM_LU)
                      and not (-0x8000 <= _vfs <= 0xFFFF)
                      and not self._coupe("V2_NO_CMP_OCTET_IMM32"))
            _s1b = self._op_type(a1) in _SIGNED_TYPES
            _imm16w = (byte_a1 and not _imm32 and _r16_a1 in self._X_OF
                       and a2.kind in (OperandKind.IMM_L, OperandKind.IMM_LU)
                       and -0x8000 <= _vfs <= 0xFFFF
                       and not ((-128 <= _vfs <= 127) if _s1b else (0 <= _vfs <= 255))
                       and not self._coupe("V2_NO_CMP_OCTET_IMM_LU16"))
            _imm32_16 = False
            if not byte_a1 and _r16_a1 in self._X_OF \
                    and a2.kind in (OperandKind.IMM_L, OperandKind.IMM_LU) \
                    and (self._type_size(self._op_type(a1)) or 2) == 2 \
                    and not self._coupe("V2_NO_CMP_16_IMM32"):
                _s16 = self._op_type(a1) in _SIGNED_TYPES
                _imm32_16 = not ((-0x8000 <= _vfs <= 0x7FFF) if _s16 else (0 <= _vfs <= 0xFFFF))
            if _imm32_16:
                _e = 'exts' if _s16 else 'extz'
                self._emit(f"{_e}{TAB}{self._X_OF[_r16_a1]}")
                self._emit(f"cp{TAB}{self._X_OF[_r16_a1]},0x{_vf:x}")
            elif _imm32:
                _s1 = self._op_type(a1) in _SIGNED_TYPES
                _e = 'exts' if _s1 else 'extz'
                self._emit(f"{_e}{TAB}{_r16_a1}")
                self._emit(f"{_e}{TAB}{self._X_OF[_r16_a1]}")
                self._emit(f"cp{TAB}{self._X_OF[_r16_a1]},0x{_vf:x}")
            elif _imm16w:
                self._emit(f"{'exts' if _s1b else 'extz'}{TAB}{_r16_a1}")
                self._emit(f"cp{TAB}{_r16_a1},0x{_vf & 0xFFFF:x}")
            elif a2_imm and _hors_plage:
                _s1 = self._op_type(a1) in _SIGNED_TYPES
                self._emit(f"{'exts' if _s1 else 'extz'}{TAB}{_r16_a1}")
                self._emit(f"cp{TAB}{_r16_a1},0x{a2.index & 0xFFFF:x}")
            elif a2_imm:
                mask = 0xFF if byte_a1 else 0xFFFF
                self._emit(f"cp{TAB}{a1r},0x{a2.index & mask:x}")
            elif a2.kind == OperandKind.PARAM and self.reg(a2) is None:
                off = self.param_off.get(a2.index, 4) + self._arg_depth
                self._emit(f"cp{TAB}{a1r},(XSP+0x{off:x})")
            elif a2.kind == OperandKind.SYMBOL and a2.name:
                self._emit(f"cp{TAB}{a1r},({a2.name})")
            else:
                r2c = self.reg(a2)
                if byte_a1 and r2c is not None:
                    r2c = self._BYTE_REG.get(r2c, r2c)
                if r2c is None:
                    r2c = self._mem_or_reg(a2, byte_a1)
                self._emit(f"cp{TAB}{a1r},{r2c}")
        cc_map = _CMP_TRUE_JUMP_S if self._cmp_signed(q) else _CMP_TRUE_JUMP
        self._emit(f"scc{TAB}{cc_map[q.op]},{dst}")
        self._flags_reg = None
        self._hl_holds = q.re.raw if dst == "HL" else None

    def _mem_or_reg(self, op: Operand, byte: bool) -> str:
        if op.kind == OperandKind.DEREF and op.base is not None:
            return self._deref_addr(op.base)
        if op.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW,
                       OperandKind.IMM_LU) or (
                op.kind == OperandKind.IMM_L
                and not _genv("V2_NO_MEM_OR_REG_IMM_L")):
            return f"0x{op.index & (0xFF if byte else 0xFFFF):x}"
        r = self.reg(op)
        if r is not None:
            return self._BYTE_REG.get(r, r) if byte else r
        if op.raw in self._spill_off:
            off = self._spill_off[op.raw] + self._arg_depth
            return f"(XSP+0x{off:x})"
        if op.kind == OperandKind.PARAM:
            off = self.param_off.get(op.index, 4) + self._arg_depth
            return f"(XSP+0x{off:x})"
        if op.kind == OperandKind.SYMBOL and op.name:
            _al = _G_ALIAS.get(op.name)
            if _al is not None:
                return self._BYTE_REG.get(_al, _al) if byte else _al
            return f"({op.name})"
        raise SelectError(f"opérande cp non géré: {op.raw}")

    def _x_prouve(self, op) -> "str | None":
        if op is None or op.kind not in (OperandKind.TEMP, OperandKind.LOCAL):
            return None
        x = self._ptr_reg.get(op.raw)
        t = self._x_tenu.get(x) if x else None
        if t is not None and t[0] == op.raw and self._x_ecrit.get(x, 0) == t[1]:
            return x
        return None

    def _x_domicile_local(self, op) -> "str | None":
        if op is None or op.kind not in (OperandKind.TEMP, OperandKind.LOCAL):
            return None
        vu, cur = set(), op
        while cur is not None and cur.raw not in vu:
            vu.add(cur.raw)
            if cur.kind == OperandKind.LOCAL:
                for x, v in self._loaded_base.items():
                    if v == cur.raw and x in self._XLOW16:
                        return x
                x = self._ptr_reg.get(cur.raw)
                if x in self._XLOW16 and cur.raw not in self._spill_off                         and self._defs_toutes_dans(cur.raw, x)                         and self._loaded_base.get(x) in (None, cur.raw):
                    return x
                return None
            dq = self._def_by_temp.get(cur.raw)
            if dq is None or dq.op != "=" or dq.a2 is None                     or dq.a2.kind == OperandKind.DEREF:
                return None
            cur = dq.a2
        return None

    def _index_usages(self) -> None:
        if hasattr(self, "_suivant_quad"):
            return
        self._suivant_quad, self._nb_usages = {}, collections.Counter()
        for bb in self.cfg.blocks:
            its = bb.items
            for i, it in enumerate(its):
                if i + 1 < len(its):
                    self._suivant_quad[id(it)] = its[i + 1]
                _dest = getattr(it, "a1", None) if getattr(it, "op", None) == "=" else None
                for o in (getattr(it, "a1", None), getattr(it, "a2", None),
                          getattr(it, "arg", None), getattr(it, "callee", None)):
                    if o is None:
                        continue
                    if o.kind == OperandKind.TEMP and o is not _dest:
                        self._nb_usages[o.raw] += 1
                    b = getattr(o, "base", None)
                    if b is not None and getattr(b, "raw", None):
                        self._nb_usages[b.raw] += 1

    def _plier_champ_prouve(self, q) -> bool:
        if self._coupe("V2_NO_PLIE_CHAMP_PROUVE") or q.op != "+" or q.re is None \
                or q.re.kind != OperandKind.TEMP or q.a1 is None or q.a2 is None:
            return False
        imm = (OperandKind.IMM_U, OperandKind.IMM_LU, OperandKind.IMM_RAW)
        if q.a2.kind in imm and q.a1.kind in (OperandKind.TEMP, OperandKind.LOCAL):
            base, k = q.a1, q.a2.index & 0xFFFFFFFF
        elif q.a1.kind in imm and q.a2.kind in (OperandKind.TEMP, OperandKind.LOCAL):
            base, k = q.a2, q.a1.index & 0xFFFFFFFF
        else:
            return False
        if not 0 < k < 0x8000:
            return False
        if self._ptr_offset.get(base.raw, 0):
            return False
        self._index_usages()
        if self._nb_usages.get(q.re.raw, 0) != 1:
            return False
        r = self._x_prouve_copie(base)
        if r is None:
            r0 = self._ptr_reg.get(base.raw)
            if r0 and self._loaded_base.get(r0) == base.raw:
                r = r0
        if r is None:
            _d = self._x_domicile_local(base)
            if _d is not None and self._ptr_reg.get(base.raw) == _d:
                r = _d
        if r not in self._XLOW16:
            return False
        _br = self._banque_r16(self._XLOW16[r])

        def _use(it):
            return isinstance(it, Quad) and any(
                o is not None and o.kind == OperandKind.DEREF and o.base is not None
                and o.base.raw == q.re.raw for o in (it.a1, it.a2))
        nx, inter = self._suivant_quad.get(id(q)), []
        while nx is not None and not _use(nx) and len(inter) < 2:
            if not (isinstance(nx, Quad) and nx.op == "+" and nx.re is not None
                    and nx.re.kind == OperandKind.TEMP
                    and any(o is not None and o.kind in imm for o in (nx.a1, nx.a2))):
                return False
            _xi = self._ptr_reg.get(nx.re.raw)
            if _xi is None or self._banque_r16(self._XLOW16.get(_xi, "")) == _br:
                return False
            inter.append(nx)
            nx = self._suivant_quad.get(id(nx))
        if not isinstance(nx, Quad) or nx.op != "=" or not _use(nx):
            return False
        off = (self._ptr_offset.get(base.raw, 0) + k) & 0xFFFFFFFF
        if off >= 0x8000:
            return False
        self._ptr_reg[q.re.raw] = r
        self._ptr_offset[q.re.raw] = off
        return True

    def _copie_vers_champ(self, q) -> bool:
        if self._coupe("V2_NO_COPIE_VERS_CHAMP") or self._coupe("V2_NO_PLIE_CHAMP_PROUVE") \
                or q.op != "=" or q.a1 is None or q.a2 is None \
                or q.a1.kind != OperandKind.TEMP or q.a2.kind not in (
                    OperandKind.TEMP, OperandKind.LOCAL):
            return False
        if (self._type_size(self._op_type(q.a1)) or 2) != 4 \
                or (self._type_size(self._op_type(q.a2)) or 2) != 4:
            return False
        r = self._x_prouve_copie(q.a2)
        if r is None:
            r0 = self._ptr_reg.get(q.a2.raw)
            if r0 and self._loaded_base.get(r0) == q.a2.raw:
                r = r0
        if r is None:
            r = self._x_domicile_local(q.a2)
        if r not in self._XLOW16 or q.a1.raw in self._spill_off:
            return False
        self._index_usages()
        if self._nb_usages.get(q.a1.raw, 0) != 1:
            return False
        nx = self._suivant_quad.get(id(q))
        imm = (OperandKind.IMM_U, OperandKind.IMM_LU, OperandKind.IMM_RAW)
        if not (isinstance(nx, Quad) and nx.op == "+" and nx.re is not None
                and nx.re.kind == OperandKind.TEMP
                and any(o is not None and o.raw == q.a1.raw for o in (nx.a1, nx.a2))
                and any(o is not None and o.kind in imm for o in (nx.a1, nx.a2))
                and self._nb_usages.get(nx.re.raw, 0) == 1):
            return False
        if self._ptr_offset.get(q.a2.raw, 0):
            return False
        self._ptr_reg[q.a1.raw] = r
        self._ptr_offset.pop(q.a1.raw, None)
        return True

    def _x_tient_copie(self, x: str, op) -> bool:
        if op is None or op.kind not in (OperandKind.TEMP, OperandKind.LOCAL):
            return False
        t = self._x_tenu.get(x)
        if t is None or self._x_ecrit.get(x, 0) != t[1]:
            return False
        vu, cur = {op.raw}, op
        while cur.kind == OperandKind.TEMP:
            dq = self._def_by_temp.get(cur.raw)
            if dq is None or dq.op != "=" or dq.a2 is None \
                    or dq.a2.kind == OperandKind.DEREF or dq.a2.raw in vu:
                break
            cur = dq.a2
            vu.add(cur.raw)
        return t[0] in vu

    def _x_prouve_copie(self, op) -> "str | None":
        x = self._x_prouve(op)
        if x is not None or op is None \
                or op.kind not in (OperandKind.TEMP, OperandKind.LOCAL):
            return x
        xc = self._ptr_reg.get(op.raw)
        t = self._x_tenu.get(xc) if xc else None
        if t is None or self._x_ecrit.get(xc, 0) != t[1] \
                or self._ptr_reg.get(t[0]) != xc:
            return None
        vu, cur = {op.raw}, op
        while cur.kind == OperandKind.TEMP:
            dq = self._def_by_temp.get(cur.raw)
            if dq is None or dq.op != "=" or dq.a2 is None \
                    or dq.a2.kind == OperandKind.DEREF or dq.a2.raw in vu:
                break
            cur = dq.a2
            vu.add(cur.raw)
        return xc if t[0] in vu else None

    def _emit_or_test_zero(self, a1: Operand, q=None) -> str:
        xr = self.reg(a1)
        if not (xr and xr.startswith("X")):
            xr = self._param_base_reg.get(a1.raw)
        if xr is None or not xr.startswith("X"):
            xr = "XWA"
            if q is not None and self._r16_habite("WA", q) \
                    and not self._coupe("V2_NO_TEST_NUL_HORS_CHAINE"):
                xr = next((x for x in ("XBC", "XDE", "XHL")
                           if not self._r16_habite(self._XLOW16[x], q)), xr)
        if self._loaded_base.get(xr) != a1.raw:
            self._load_u32_into(xr, a1)
            self._loaded_base[xr] = a1.raw
        self._emit(f"or{TAB}{xr},{xr}")
        self._flags_reg = None
        return xr

    def _emit_neg(self, reg: str) -> None:
        if reg.startswith("X"):
            self._emit(f"xor{TAB}{reg},0xffffffff")
            self._emit(f"inc{TAB}0x1,{reg}")
        else:
            self._emit(f"neg{TAB}{reg}")

    def _emit_byte_load(self, dst_byte: str, src: str) -> None:
        if dst_byte == "QIZH" and src.startswith("("):
            self._emit(f"ld{TAB}A,{src}")
            self._emit(f"ld{TAB}QIZH,A")
        else:
            self._emit(f"ld{TAB}{dst_byte},{src}")

    _R16_DE = {"XWA": "WA", "W": "WA", "A": "WA", "WA": "WA",
               "XBC": "BC", "B": "BC", "C": "BC", "BC": "BC",
               "XDE": "DE", "D": "DE", "E": "DE", "DE": "DE",
               "XHL": "HL", "H": "HL", "L": "HL", "HL": "HL",
               "XIX": "IX", "IX": "IX", "XIY": "IY", "IY": "IY",
               "XIZ": "IZ", "IZ": "IZ", "IZL": "IZ", "IZH": "IZ"}

    def _scratch_habite(self, sc: str, sauf: str) -> bool:
        q = getattr(self, "_quad_en_cours", None)
        pos = self._pos_of_item.get(id(q)) if q is not None else None
        if pos is None:
            return False
        _b = self._banque_r16(sc)
        for v, r in list(self.alloc.mapping.items()) + list(self._ptr_reg.items()):
            if v == sauf or self._banque_r16(r) != _b:
                continue
            iv = self.fl.intervals.get(v)
            if iv is not None and iv.start <= pos < iv.end:
                return True
        return False

    def _banque_reprise(self, acc: str, re_raw: str, pos, ivr) -> bool:
        _b = self._banque_r16(acc)
        paires = list(self.alloc.mapping.items())
        if not self._coupe("V2_NO_ACC_U32_VOIT_CHAINES"):
            paires += list(self._ptr_reg.items())
        return any(v != re_raw and self._banque_r16(r) == _b
                   and (iv := self.fl.intervals.get(v)) is not None
                   and pos < iv.start < ivr.end
                   for v, r in paires)

    def _banque_r16(self, reg: str):
        return self._R16_DE.get(reg)

    def _bancs_de_l_adresse(self, op: str) -> set:
        if not op or not op.startswith("("):
            return set()
        out = set()
        for tok in re.findall(r"[A-Za-z]+", op):
            if tok == "XSP":
                continue
            b = self._R16_DE.get(tok)
            if b:
                out.add(b)
        return out

    def _emit_cp_deref(self, a1: Operand, a2: Operand, q=None) -> None:
        byte = self._operand_is_byte(a1) or self._operand_is_byte(a2)
        imm_k = (OperandKind.IMM_U, OperandKind.IMM_LU, OperandKind.IMM_RAW)
        if not self._coupe("V2_NO_CP_DEREF_IMM_L"):
            imm_k = imm_k + (OperandKind.IMM_L,)
        if a1.kind == OperandKind.DEREF and a2.kind in imm_k \
                and (a2.index & 0xFFFFFFFF) == 0 \
                and self._deref_value_size(a1) == 4:
            _ad = self._deref_addr(a1.base)
            _xr, _abri = "XWA", False
            if q is not None and self._r16_habite("WA", q) \
                    and not self._coupe("V2_NO_CP_DEREF32_HORS_WA"):
                _ban = self._bancs_de_l_adresse(_ad)
                _xr = next((x for x in ("XBC", "XDE", "XHL")
                            if self._XLOW16[x] not in _ban
                            and not self._r16_habite(self._XLOW16[x], q)), None)
                if _xr is None:
                    _xr, _abri = "XWA", True
            if _abri:
                self._emit(f"push{TAB}XWA")
                self._arg_depth += 4
                _ad = self._deref_addr(a1.base)
            self._emit(f"ld{TAB}{_xr},{_ad}")
            if q is not None and q.op not in ("==", "!=") \
                    and not self._coupe("V2_NO_CP_DEREF32_ORDRE_CP"):
                self._emit(f"cp{TAB}{_xr},0x0")
            else:
                self._emit(f"or{TAB}{_xr},{_xr}")
            if _abri:
                self._emit(f"pop{TAB}XWA")
                self._arg_depth -= 4
            self._flags_reg = None
            return
        if a2.kind == OperandKind.DEREF and a2.base is not None \
                and (a1.kind != OperandKind.DEREF
                     or (self._deref_value_size(a1) == 4
                         and self._deref_value_size(a2) == 4
                         and not self._coupe("V2_NO_CP_DEREF_32_DEUX"))) \
                and (self._deref_value_size(a2) == 4
                     or self._type_size(self._op_type(a1)) == 4) \
                and not self._coupe("V2_NO_CP_DEREF_32"):
            addr = self._deref_addr(a2.base)
            x, _abri = self._x_cp32(addr, (), q)
            if _abri:
                self._emit(f"push{TAB}{x}")
                self._arg_depth += 4
                addr = self._deref_addr(a2.base)
            self._load_u32_into(x, a1)
            self._emit(f"cp{TAB}{x},{addr}")
            if _abri:
                self._emit(f"pop{TAB}{x}")
                self._arg_depth -= 4
            self._flags_reg = None
            return
        if a1.kind == OperandKind.DEREF and a1.base is not None \
                and a2.kind != OperandKind.DEREF \
                and a2.kind not in (OperandKind.IMM_U, OperandKind.IMM_LU,
                                    OperandKind.IMM_RAW) \
                and (self._deref_value_size(a1) == 4
                     or self._type_size(self._op_type(a2)) == 4) \
                and not self._coupe("V2_NO_CP_DEREF_32"):
            addr = self._deref_addr(a1.base)
            r2 = self._ptr_reg.get(a2.raw) or self.reg(a2)
            x2 = self._X_OF.get(r2, r2) if r2 else None
            x, _abri = self._x_cp32(addr, (x2,), q)
            if _abri:
                self._emit(f"push{TAB}{x}")
                self._arg_depth += 4
                addr = self._deref_addr(a1.base)
            self._emit(f"ld{TAB}{x},{addr}")
            if a2.kind == OperandKind.IMM_L and not self._coupe("V2_NO_CP_DEREF_IMM_L"):
                self._emit(f"cp{TAB}{x},0x{a2.index & 0xFFFFFFFF:x}")
                if _abri:
                    self._emit(f"pop{TAB}{x}")
                    self._arg_depth -= 4
                self._flags_reg = None
                return
            _abri2 = False
            if x2 not in ("XWA", "XBC", "XDE", "XHL", "XIX", "XIY", "XIZ"):
                if q is not None and not self._coupe("V2_NO_CP_DEREF32_HORS_HABITE"):
                    x2 = next((c for c in ("XDE", "XBC", "XHL", "XWA")
                               if c != x and c not in addr
                               and not self._r16_habite(self._XLOW16[c], q)), None)
                    if x2 is None:
                        x2 = next((c for c in ("XDE", "XBC", "XHL", "XWA")
                                   if c != x and c not in addr), "XBC")
                        _abri2 = self._r16_habite(self._XLOW16[x2], q)
                else:
                    x2 = next((c for c in ("XDE", "XBC", "XHL", "XWA")
                               if c != x and c not in addr), "XBC")
                if _abri2:
                    self._emit(f"push{TAB}{x2}")
                    self._arg_depth += 4
                self._load_u32_into(x2, a2)
            self._emit(f"cp{TAB}{x},{x2}")
            if _abri2:
                self._emit(f"pop{TAB}{x2}")
                self._arg_depth -= 4
            if _abri:
                self._emit(f"pop{TAB}{x}")
                self._arg_depth -= 4
            self._flags_reg = None
            return
        imm_k = (OperandKind.IMM_U, OperandKind.IMM_RAW)
        if a1.kind == OperandKind.DEREF and a1.base is not None and a2.kind in imm_k \
                and self._deref_value_size(a1) == 4 \
                and not self._coupe("V2_NO_CP_DEREF32_IMM_ETROIT"):
            _ad = self._deref_addr(a1.base)
            _xr, _abri = "XWA", False
            if q is not None and self._r16_habite("WA", q):
                _ban = self._bancs_de_l_adresse(_ad)
                _xr = next((x for x in ("XBC", "XDE", "XHL")
                            if self._XLOW16[x] not in _ban
                            and not self._r16_habite(self._XLOW16[x], q)), None)
                if _xr is None:
                    _xr, _abri = "XWA", True
            if _abri:
                self._emit(f"push{TAB}XWA")
                self._arg_depth += 4
                _ad = self._deref_addr(a1.base)
            self._emit(f"ld{TAB}{_xr},{_ad}")
            self._emit(f"cp{TAB}{_xr},0x{a2.index & 0xFFFFFFFF:x}")
            if _abri:
                self._emit(f"pop{TAB}XWA")
                self._arg_depth -= 4
            self._flags_reg = None
            return
        if a1.kind == OperandKind.DEREF and a2.kind in imm_k:
            cp = "cpb" if byte else "cpw"
            self._emit(f"{cp}{TAB}{self._deref_addr(a1.base)},"
                       f"{self._mem_or_reg(a2, byte)}")
            return
        a1r = (self.reg(a1) if a1.kind in (OperandKind.TEMP, OperandKind.LOCAL,
                                           OperandKind.PARAM) else None)
        a1b = self._BYTE_REG.get(a1r, a1r) if a1r else None
        if byte and a1b in set(self._BYTE_REG.values()) \
                and a2.kind == OperandKind.DEREF and a2.base is not None:
            addr_str = self._deref_addr(a2.base)
            if a1b == "QIZH":
                use_c = "XWA" in addr_str
                br = "C" if use_c else "A"
                self._emit(f"ld{TAB}{br},QIZH")
                self._emit(f"cp{TAB}{br},{addr_str}")
            else:
                self._emit(f"cp{TAB}{a1b},{addr_str}")
            self._flags_reg = None
            return
        if self._is_u32(a1) or self._is_u32(a2):
            xa1 = self.reg(a1) if a1.kind in (
                OperandKind.TEMP, OperandKind.LOCAL) else None
            if xa1 is None or not xa1.startswith("X"):
                xa1 = self._ptr_reg.get(a1.raw)
            if xa1 is not None and xa1.startswith("X"):
                scratch = "XWA" if xa1 != "XWA" else "XBC"
                self._load_u32_into(scratch, a2)
                self._emit(f"cp{TAB}{xa1},{scratch}")
                self._flags_reg = None
                return
        if a1.kind == OperandKind.DEREF and a1.base is not None \
                and self._operand_is_u32(a1) \
                and a2.kind in (OperandKind.IMM_U, OperandKind.IMM_LU,
                                OperandKind.IMM_L, OperandKind.IMM_RAW):
            _addr = self._deref_addr(a1.base)
            _evite = tuple(sorted(self._bancs_de_l_adresse(_addr)))
            _w = self._safe_scratch(evite=_evite, q=q)
            if _w is not None and not self._scratch_vivant(_w, q) \
                    and self._banque_r16(_w) not in _evite:
                _x = self._X_OF.get(_w, _w)
                self._emit(f"ld{TAB}{_x},{_addr}")
                self._emit(f"cp{TAB}{_x},0x{(a2.index or 0) & 0xFFFFFFFF:x}")
                self._flags_reg = None
                return
        areg = "A" if byte else "WA"
        a1o = self._mem_or_reg(a1, byte)
        _hp32 = None
        if a2.kind in (OperandKind.IMM_L, OperandKind.IMM_LU) and a1.kind == OperandKind.DEREF \
                and not self._operand_is_u32(a1) \
                and not self._coupe("V2_NO_CMP_BRANCHE_16_IMM32"):
            _vf = (a2.index or 0) & 0xFFFFFFFF
            _sv = _vf - 0x100000000 if _vf >= 0x80000000 else _vf
            _s1 = self._signed_op(a1)
            _b1 = self._operand_is_byte(a1)
            _lo, _hi = ((-0x80, 0x7F) if _b1 else (-0x8000, 0x7FFF)) if _s1 \
                else ((0, 0xFF) if _b1 else (0, 0xFFFF))
            if not (_lo <= _sv <= _hi):
                _hp32 = (_s1, _b1, _vf)
        if a2.kind == OperandKind.IMM_L and not self._operand_is_u32(a1) \
                and not self._coupe("V2_NO_CP_DEREF_IMM_L_ETROIT"):
            a2o = f"0x{(a2.index or 0) & (0xFF if byte else 0xFFFF):x}"
        else:
            a2o = self._mem_or_reg(a2, byte)
        _abri_a2 = None
        if a2o == areg:
            _w = self._safe_scratch(
                evite=("WA",), q=None if self._coupe("V2_NO_CP_A2_SCRATCH_Q") else q)
            if q is not None and not self._coupe("V2_NO_CP_A2_ABRI") \
                    and self._scratch_vivant(_w, q):
                _abri_a2 = self._X_OF.get(_w, _w)
            areg = self._BYTE_REG.get(_w, _w) if byte else _w
        elif q is not None and areg in ("A", "WA") \
                and self._scratch_vivant("WA", q) \
                and not self._coupe("V2_NO_CP_DEREF_WA_HABITE"):
            _ev = {"WA"} | set(self._bancs_de_l_adresse(a1o)) | set(self._bancs_de_l_adresse(a2o))
            _w = next((r for r in ("BC", "DE", "HL")
                       if r not in _ev and not self._scratch_vivant(r, q)
                       and not self._chaine_vivante_dans(self._X_OF[r], q)), None)
            if _w is not None:
                areg = self._BYTE_REG[_w] if byte else _w
            elif "XSP" not in a1o and "XSP" not in a2o:
                _abri_a2 = "XWA"
        _bancs_a2 = self._bancs_de_l_adresse(a2o)
        if _bancs_a2 and self._banque_r16(areg) in _bancs_a2:
            _pris = set(_bancs_a2)
            _occ = list(getattr(self, "_loaded_base", {}))
            _occ += list(getattr(self, "_ptr_reg", {}).values())
            for _x in _occ:
                _b = self._banque_r16(_x)
                if _b:
                    _pris.add(_b)
            _b1 = self._banque_r16(a1o)
            if not _b1 and a1.kind == OperandKind.DEREF \
                    and a1.base is not None and q is not None \
                    and not self._coupe("V2_NO_CP_BANC_PTR_MORT") \
                    and a1o == f"({self._ptr_reg.get(a1.base.raw)})":
                _bp = self._banque_r16(self._ptr_reg[a1.base.raw])
                if _bp and _bp in self._BYTE_REG and _bp not in _bancs_a2 \
                        and self._vivant_apres(q, a1.base.raw) is False:
                    _b1 = _bp
            if _b1 and _b1 not in _bancs_a2:
                _w = _b1
            else:
                _w = self._safe_scratch(evite=tuple(sorted(_pris)), q=q)
            _veto_a1 = _genv("V2_NO_VETO_A1") != "1"
            if _w is not None and (_w != _b1 or not _veto_a1) \
                    and (self._banque_r16(_w) in _bancs_a2
                         or self._scratch_vivant(_w, q)):
                _w = None
            if _w is not None:
                areg = self._BYTE_REG.get(_w, _w) if byte else _w
        _abri = None
        _bancs_a2 = self._bancs_de_l_adresse(a2o)
        _a1o_pousse = None
        _m_xsp = re.match(r"^\(XSP\+0x([0-9a-fA-F]+)\)$", a1o)
        if _m_xsp and not _genv("V2_NO_CP_ABRI_XSP"):
            _a1o_pousse = f"(XSP+0x{int(_m_xsp.group(1), 16) + 4:x})"
        if _bancs_a2 and self._banque_r16(areg) in _bancs_a2 \
                and ("XSP" not in a1o or _a1o_pousse is not None) \
                and "XSP" not in a2o \
                and not (byte and a1o in ("IX", "IY")) \
                and not _genv("V2_NO_CP_ABRI"):
            _b1o = self._bancs_de_l_adresse(a1o) | (
                {self._banque_r16(a1o)} if self._banque_r16(a1o) else set())
            _r = next((r for r in ("DE", "HL", "BC", "WA")
                       if r not in _bancs_a2 and r not in _b1o
                       and (not byte or r in self._BYTE_REG)), None)
            if _r is not None:
                _abri = self._X_OF.get(_r, _r)
                self._emit(f"push{TAB}{_abri}")
                areg = self._BYTE_REG[_r] if byte else _r
                if _a1o_pousse is not None:
                    a1o = _a1o_pousse
        if _abri is None and _abri_a2 is not None \
                and ("XSP" not in a1o or _a1o_pousse is not None):
            _abri = _abri_a2
            self._emit(f"push{TAB}{_abri}")
            if _a1o_pousse is not None:
                a1o = _a1o_pousse
        if byte and a1o in ("IX", "IY"):
            self._emit(f"ld{TAB}WA,{a1o}")
        else:
            self._emit(f"ld{TAB}{areg},{a1o}")
        if byte and a2o in ("IX", "IY"):
            self._emit(f"ld{TAB}BC,{a2o}")
            a2o = "C"
        _r16p = {"A": "WA", "C": "BC", "E": "DE", "L": "HL"}.get(areg, areg) \
            if _hp32 is not None and _hp32[1] else areg
        if _hp32 is not None and _r16p in ("WA", "BC", "DE", "HL"):
            _e = "exts" if _hp32[0] else "extz"
            if _hp32[1]:
                self._emit(f"{_e}{TAB}{_r16p}")
            self._emit(f"{_e}{TAB}{self._X_OF[_r16p]}")
            self._emit(f"cp{TAB}{self._X_OF[_r16p]},0x{_hp32[2]:x}")
        else:
            self._emit(f"cp{TAB}{areg},{a2o}")
        if _abri is not None:
            self._emit(f"pop{TAB}{_abri}")
        self._flags_reg = None

    _XLOW16 = {"XWA": "WA", "XBC": "BC", "XHL": "HL", "XDE": "DE",
               "XIX": "IX", "XIY": "IY", "XIZ": "IZ"}

    def _is_const_addr_quad(self, q: Quad) -> bool:
        imm = (OperandKind.IMM_U, OperandKind.IMM_LU, OperandKind.IMM_RAW)
        if q.op == "=" and q.a1.kind == OperandKind.TEMP \
                and q.a1.raw in self._const_addr and q.a2.kind in imm:
            return True
        if q.op == "=" and q.a1.kind == OperandKind.DEREF \
                and q.a1.base is not None \
                and q.a1.base.raw not in self._const_addr:
            return False
        for o in (q.a1, q.a2):
            if o.kind == OperandKind.DEREF and o.base is not None \
                    and o.base.raw in self._const_addr:
                return True
        return False

    def _emit_const_addr_quad(self, q: Quad) -> None:
        op = q.op
        imm = (OperandKind.IMM_U, OperandKind.IMM_LU, OperandKind.IMM_RAW)
        if op == "=" and q.a1.kind == OperandKind.TEMP \
                and q.a1.raw in self._const_addr and q.a2.kind in imm:
            return
        if op == "=" and q.a1.kind == OperandKind.DEREF:
            addr = self._const_addr[q.a1.base.raw]
            if q.a2.kind in imm:
                byte = self._operand_is_byte(q.a1) or self._is_byte(q.re)
                mnem = "ldb" if byte else "ldw"
                v = q.a2.index & (0xFF if byte else 0xFFFF)
                self._emit(f"{mnem}{TAB}(0x{addr:x}),0x{v:x}")
                return
            sz_val = self._type_size(self._op_type(q.a2)) \
                or self._type_size(self._op_type(q.re)) or 2
            _dv = self._deref_value_size(q.a1) \
                if not self._coupe("V2_NO_LARGEUR_POINTEE") else None
            if _dv in (1, 2, 4):
                sz_val = _dv
            if sz_val >= 4:
                xreg = self._ptr_reg.get(q.a2.raw) if q.a2.kind in (
                    OperandKind.TEMP, OperandKind.LOCAL) else None
                if xreg is not None:
                    self._emit(f"ld{TAB}(0x{addr:x}),{xreg}")
                else:
                    self._load_u32_into("XWA", q.a2)
                    self._emit(f"ld{TAB}(0x{addr:x}),XWA")
                return
            vreg = self.reg(q.a2)
            if vreg is not None:
                byte = self._operand_is_byte(q.a1) or self._is_byte(q.re)
                if byte and vreg in self._BYTE_REG:
                    vreg = self._BYTE_REG[vreg]
                self._emit(f"ld{TAB}(0x{addr:x}),{vreg}")
                return
            byte = self._is_byte(q.a2)
            if not byte and (self._operand_is_byte(q.a1) or self._is_byte(q.re)) \
                    and not _genv("V2_NO_STORE_CONST_LARGEUR_CIBLE"):
                byte = True
            vr = "A" if byte else "WA"
            self._load_src_into(vr, q.a2)
            self._emit(f"ld{TAB}(0x{addr:x}),{vr}")
            return
        if op == "=" and q.a2.kind == OperandKind.DEREF:
            addr = self._const_addr[q.a2.base.raw]
            byte = self._is_byte(q.re)
            dst = q.a1
            if dst.kind == OperandKind.SYMBOL and dst.name:
                sz = self._type_size(self._op_type(dst)) \
                    or self._type_size(self._op_type(q.re)) or 2
                sr = "A" if (byte or sz == 1) else ("XWA" if sz >= 4 else "WA")
                self._emit(f"ld{TAB}{sr},(0x{addr:x})")
                self._emit(f"ld{TAB}({dst.name}),{sr}")
                self._hl_holds = None
                return
            if dst.kind == OperandKind.RETREG:
                dr = "L" if byte else "HL"
            else:
                dr = self.reg(dst)
                if dr is None and dst.kind in (OperandKind.TEMP,
                                               OperandKind.LOCAL):
                    _sc = "A" if byte else "WA"
                    if dst.raw in self._spill_off:
                        dr = "WA"
                        self._pending_post_store = (
                            self._spill_off[dst.raw] + self._arg_depth, _sc)
                    elif dst.kind == OperandKind.TEMP:
                        dr = "WA"
                        self._temp_override[dst.raw] = _sc
                if byte:
                    dr = self._BYTE_REG.get(dr, dr)
                _xd = self._X_OF.get(dr) or (dr if dr in self._XLOWS else None)
                _ps = self._type_size(self._deref_type(q.a2))
                if _xd and _ps in (1, 2) and not byte \
                        and self._type_size(self._op_type(dst)) == 4 \
                        and not self._coupe("V2_NO_CONST_ADR_ELARGIE"):
                    _r16 = self._XLOWS[_xd]
                    _ext = "exts" if self._signed_op(q.a2) else "extz"
                    if _ps == 1:
                        self._emit(f"ld{TAB}{self._BYTE_REG[_r16]},(0x{addr:x})")
                        self._emit(f"{_ext}{TAB}{_r16}")
                    else:
                        self._emit(f"ld{TAB}{_r16},(0x{addr:x})")
                    self._emit(f"{_ext}{TAB}{_xd}")
                    self._hl_holds = None
                    return
            self._emit(f"ld{TAB}{dr},(0x{addr:x})")
            self._hl_holds = None
            return
        if op in _ALU_REG and q.a1.kind == OperandKind.DEREF \
                and q.a1.base is not None \
                and q.a1.base.raw in self._const_addr \
                and q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW):
            addr = self._const_addr[q.a1.base.raw]
            byte = self._operand_is_byte(q.a1) or self._is_byte(q.re)
            mnem_byte = {"&": "and", "|": "or", "^": "xor",
                          "+": "add", "-": "sub"}[op]
            rd = self.reg(q.re) if q.re is not None else None
            if rd is None and q.re is not None \
                    and q.re.kind == OperandKind.TEMP:
                rd = "WA"
                _sc = "A" if byte else "WA"
                if q.re.raw in self._spill_off:
                    self._pending_post_store = (
                        self._spill_off[q.re.raw] + self._arg_depth, _sc)
                else:
                    self._temp_override[q.re.raw] = _sc
            if rd is None:
                raise SelectError(f"const-addr binop sans reg dest: {q!r}")
            if byte:
                rd_byte = self._BYTE_REG.get(rd, rd)
                self._emit(f"ld{TAB}{rd_byte},(0x{addr:x})")
                self._emit(f"{mnem_byte}{TAB}{rd_byte},"
                            f"0x{q.a2.index & 0xFF:x}")
            else:
                self._emit(f"ld{TAB}{rd},(0x{addr:x})")
                self._emit(f"{mnem_byte}{TAB}{rd},0x{q.a2.index & 0xFFFF:x}")
            self._flags_reg = rd
            return
        if op in _ALU_REG and q.a1.kind in imm \
                and q.a2.kind == OperandKind.DEREF \
                and q.a2.base is not None \
                and q.a2.base.raw in self._const_addr:
            addr = self._const_addr[q.a2.base.raw]
            byte = self._operand_is_byte(q.a2) or self._is_byte(q.re)
            rd = self.reg(q.re) if q.re is not None else None
            if rd is None and q.re is not None \
                    and q.re.kind == OperandKind.TEMP:
                _sc = "A" if byte else "WA"
                rd = "WA"
                if q.re.raw in self._spill_off:
                    self._pending_post_store = (
                        self._spill_off[q.re.raw] + self._arg_depth, _sc)
                else:
                    self._temp_override[q.re.raw] = _sc
            if rd is not None:
                target = self._BYTE_REG.get(rd, rd) if byte else rd
                v = (q.a1.index or 0) & (0xFF if byte else 0xFFFF)
                self._emit(f"ld{TAB}{target},0x{v:x}")
                self._emit(f"{_ALU_REG[op]}{TAB}{target},(0x{addr:x})")
                self._flags_reg = None
                return
        if op in ("<<", ">>", "/", "%") and q.a1.kind == OperandKind.DEREF \
                and q.a1.base is not None \
                and q.a1.base.raw in self._const_addr \
                and q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW):
            n = q.a2.index or 0
            signed = self._signed_op(q.a1)
            pow2 = n > 0 and (n & (n - 1)) == 0
            if op in ("<<", ">>") or (pow2 and not signed):
                addr = self._const_addr[q.a1.base.raw]
                byte = self._operand_is_byte(q.a1) or self._is_byte(q.re)
                rd = self.reg(q.re) if q.re is not None else None
                if rd is None and q.re is not None \
                        and q.re.kind == OperandKind.TEMP:
                    _sc = "A" if byte else "WA"
                    rd = _sc
                    if q.re.raw in self._spill_off:
                        self._pending_post_store = (
                            self._spill_off[q.re.raw] + self._arg_depth, _sc)
                    else:
                        self._temp_override[q.re.raw] = _sc
                target = self._BYTE_REG.get(rd, rd) if byte else rd
                self._emit(f"ld{TAB}{target},(0x{addr:x})")
                if op == "%":
                    if n > 1:
                        mask = (n - 1) & (0xFF if byte else 0xFFFF)
                        self._emit(f"and{TAB}{target},0x{mask:x}")
                elif op == "/":
                    if n > 1:
                        self._emit(
                            f"srl{TAB}0x{n.bit_length() - 1:x},{target}")
                else:
                    k = n & 0x1F
                    mnem = ("sra" if signed else "srl") if op == ">>" else "sla"
                    if k:
                        self._emit(f"{mnem}{TAB}0x{k:x},{target}")
                self._flags_reg = None
                return
        if op in _ALU_REG and q.a1.kind == OperandKind.DEREF \
                and q.a1.base is not None \
                and q.a1.base.raw in self._const_addr \
                and q.a2.kind in (OperandKind.PARAM, OperandKind.TEMP,
                                   OperandKind.LOCAL):
            addr = self._const_addr[q.a1.base.raw]
            byte = self._operand_is_byte(q.a1) or self._is_byte(q.re)
            rd = self.reg(q.re) if q.re is not None else None
            if rd is not None:
                target = self._BYTE_REG.get(rd, rd) if byte else rd
                a2r = self.reg(q.a2)
                if a2r is not None:
                    a2s = self._BYTE_REG.get(a2r, a2r) if byte else a2r
                elif q.a2.kind == OperandKind.PARAM:
                    off = self.param_off.get(q.a2.index, 4) + self._arg_depth
                    a2s = f"(XSP+0x{off:x})"
                else:
                    a2s = None
                if a2s is not None and a2s != target:
                    self._emit(f"ld{TAB}{target},(0x{addr:x})")
                    self._emit(f"{_ALU_REG[op]}{TAB}{target},{a2s}")
                    self._flags_reg = target
                    return
        if op in _ALU_REG and q.a2.kind == OperandKind.DEREF \
                and q.a2.base is not None \
                and q.a2.base.raw in self._const_addr \
                and q.a1.kind in (OperandKind.SYMBOL, OperandKind.TEMP,
                                   OperandKind.LOCAL, OperandKind.PARAM):
            addr = self._const_addr[q.a2.base.raw]
            byte = self._operand_is_byte(q.a2) or self._is_byte(q.re)
            rd = self.reg(q.re) if q.re is not None else None
            if rd is not None:
                target = self._BYTE_REG.get(rd, rd) if byte else rd
                loaded = True
                r1 = self.reg(q.a1)
                if q.a1.kind == OperandKind.SYMBOL and q.a1.name:
                    self._emit(f"ld{TAB}{target},({q.a1.name})")
                elif r1 is not None:
                    src = self._BYTE_REG.get(r1, r1) if byte else r1
                    if src != target:
                        self._emit(f"ld{TAB}{target},{src}")
                elif q.a1.kind == OperandKind.PARAM:
                    off = self.param_off.get(q.a1.index, 4) + self._arg_depth
                    self._emit(f"ld{TAB}{target},(XSP+0x{off:x})")
                else:
                    loaded = False
                if loaded:
                    self._emit(f"{_ALU_REG[op]}{TAB}{target},(0x{addr:x})")
                    self._flags_reg = target
                    return
        if op in ("&=", "|=", "^=") and q.a1.kind == OperandKind.DEREF \
                and (q.a2.kind in imm or self._coupe("V2_NO_BITOP_CONST_IMM")):
            addr = self._const_addr[q.a1.base.raw]
            mask = q.a2.index & 0xFF
            if op == "|=" and mask and (mask & (mask - 1)) == 0:
                self._emit(f"set{TAB}0x{mask.bit_length() - 1:x},(0x{addr:x})")
                return
            if op == "&=":
                inv = (~mask) & 0xFF
                if inv and (inv & (inv - 1)) == 0:
                    self._emit(f"res{TAB}0x{inv.bit_length() - 1:x},(0x{addr:x})")
                    return
            mnem = {"&=": "andb", "|=": "orb", "^=": "xorb"}[op]
            self._emit(f"{mnem}{TAB}(0x{addr:x}),0x{mask:x}")
            self._flags_reg = None
            return
        if op in ("+=", "-=") and q.a1.kind == OperandKind.DEREF \
                and q.a1.base is not None \
                and q.a1.base.raw in self._const_addr \
                and q.a2.kind in imm:
            addr = self._const_addr[q.a1.base.raw]
            byte = self._operand_is_byte(q.a1) or self._is_byte(q.re)
            v = q.a2.index & (0xFF if byte else 0xFFFF)
            sfx = "b" if byte else "w"
            if 1 <= v <= 8:
                mnem = ("inc" if op == "+=" else "dec") + sfx
                self._emit(f"{mnem}{TAB}0x{v:x},(0x{addr:x})")
            else:
                mnem = ("add" if op == "+=" else "sub") + sfx
                self._emit(f"{mnem}{TAB}(0x{addr:x}),0x{v:x}")
            self._flags_reg = None
            return
        if op in ("+=", "-=", "&=", "|=", "^=") \
                and q.a1.kind == OperandKind.DEREF \
                and q.a1.base is not None \
                and q.a1.base.raw in self._const_addr \
                and q.a2.kind not in imm:
            addr = self._const_addr[q.a1.base.raw]
            byte = self._operand_is_byte(q.a1) or self._is_byte(q.re)
            reg = "A" if byte else "WA"
            self._load_src_into(reg, q.a2)
            mnem = {"+=": "add", "-=": "sub", "&=": "and",
                    "|=": "or", "^=": "xor"}[op]
            self._emit(f"{mnem}{TAB}(0x{addr:x}),{reg}")
            self._flags_reg = None
            return
        if q.op == "ADDR" and q.a1.kind == OperandKind.DEREF \
                and q.a1.base is not None and q.a1.base.raw in self._const_addr:
            self._const_addr[q.re.raw] = self._const_addr[q.a1.base.raw]
            return
        raise SelectError(f"const-addr quad non géré: {q!r}")

    def _is_ptr_quad(self, q: Quad) -> bool:
        if q.op in _CMP_TRUE_JUMP:
            return False
        if q.op in ("UMINUS", "~", "COMPL"):
            return False
        if q.a1.kind == OperandKind.DEREF or q.a2.kind == OperandKind.DEREF:
            return True
        tgt = q.a1 if q.op == "=" else q.re
        return (tgt is not None and tgt.kind == OperandKind.TEMP
                and tgt.raw in self._ptr_reg)

    def _deref_addr(self, base_op: Operand) -> str:
        if base_op.raw in self._sym_addr:
            return self._operande_sym(base_op.raw)
        if base_op.raw in self._frame_addr:
            return f"(XSP+0x{self._frame_addr[base_op.raw] + self._arg_depth:x})"
        if base_op.raw in self._indexed_addr:
            bx, ix = self._indexed_addr[base_op.raw]
            return f"({bx})" if ix is None else f"({bx}+{ix})"
        if base_op.raw in self._const_addr:
            return f"(0x{self._const_addr[base_op.raw]:x})"
        xreg = self._ptr_reg.get(base_op.raw)
        off = self._ptr_offset.get(base_op.raw, 0)
        src = self._field_base_param.get(base_op.raw)
        if src is not None and xreg in ("XWA", "XBC", "XDE", "XHL") \
                and self._loaded_base.get(xreg) != src:
            p = self._param_operand(src)
            if p is not None:
                self._load_u32_into(xreg, p)
                self._loaded_base[xreg] = src
        return f"({xreg}+0x{off:x})" if off else f"({xreg})"

    def _param_operand(self, raw: str) -> Operand | None:
        kind = {"P": OperandKind.PARAM, "I": OperandKind.LOCAL,
                "T": OperandKind.TEMP}.get(raw[:1])
        if kind is None:
            return None
        try:
            idx = int(raw[1:])
        except ValueError:
            return None
        return Operand(kind=kind, index=idx, raw=raw)

    def _calculer_adresses_symboliques(self) -> None:
        if _genv("NGPC_NO_SYMADDR") == "1":
            return
        quads = [it for bb in self.cfg.blocks for it in bb.items
                 if isinstance(it, Quad)]
        imm = (OperandKind.IMM_U, OperandKind.IMM_LU, OperandKind.IMM_RAW)

        def cible(q: Quad):
            if q.op == "=":
                return q.a1.raw if q.a1 is not None \
                    and q.a1.kind == OperandKind.TEMP else None
            return q.re.raw if (q.re is not None
                                and q.re.kind == OperandKind.TEMP) else None

        n_def: dict[str, int] = {}
        for q in quads:
            c = cible(q)
            if c is not None:
                n_def[c] = n_def.get(c, 0) + 1

        cand: dict[str, tuple[str, int]] = {}
        racine: dict[str, str] = {}
        for q in quads:
            if q.op == "ADDR" and q.re is not None \
                    and q.re.kind == OperandKind.TEMP \
                    and n_def.get(q.re.raw, 0) == 1 \
                    and q.a1.kind == OperandKind.SYMBOL and q.a1.name:
                cand[q.re.raw] = (q.a1.name, 0)
                racine[q.re.raw] = q.re.raw

        if not cand:
            return

        change = True
        while change:
            change = False
            for q in quads:
                if q.op == "+" and q.re is not None \
                        and q.re.kind == OperandKind.TEMP and q.re.raw not in cand \
                        and n_def.get(q.re.raw, 0) == 1 \
                        and q.a1.kind == OperandKind.TEMP and q.a1.raw in cand \
                        and q.a2.kind in imm:
                    sym, off = cand[q.a1.raw]
                    cand[q.re.raw] = (sym, off + (q.a2.index & 0xFFFFFFFF))
                    racine[q.re.raw] = racine[q.a1.raw]
                    change = True
                elif q.op == "=" and q.a1.kind == OperandKind.TEMP \
                        and q.a1.raw not in cand \
                        and n_def.get(q.a1.raw, 0) == 1 \
                        and q.a2.kind == OperandKind.TEMP and q.a2.raw in cand:
                    cand[q.a1.raw] = cand[q.a2.raw]
                    racine[q.a1.raw] = racine[q.a2.raw]
                    change = True
                elif q.op == "ADDR" and q.re is not None                         and q.re.kind == OperandKind.TEMP                         and q.re.raw not in cand                         and n_def.get(q.re.raw, 0) == 1                         and q.a1.kind == OperandKind.DEREF                         and q.a1.base is not None                         and q.a1.base.raw in cand:
                    cand[q.re.raw] = cand[q.a1.base.raw]
                    racine[q.re.raw] = racine[q.a1.base.raw]
                    change = True
                elif q.op == "+" and q.re is not None \
                        and q.re.kind == OperandKind.TEMP \
                        and q.re.raw not in cand \
                        and n_def.get(q.re.raw, 0) == 1 \
                        and q.a1.kind == OperandKind.DEREF \
                        and q.a1.base is not None and q.a1.base.raw in cand \
                        and q.a2.kind in imm \
                        and self._pointe_agregat(q.a1.base) \
                        and not self._coupe("V2_NO_SYMADDR_CHAMP_DEREF"):
                    sym, off = cand[q.a1.base.raw]
                    cand[q.re.raw] = (sym, off + (q.a2.index & 0xFFFFFFFF))
                    racine[q.re.raw] = racine[q.a1.base.raw]
                    change = True

        mauvaises: set[str] = set()

        def usage_licite(q: Quad, t: str) -> bool:
            if q.op == "+" and q.a1.kind == OperandKind.TEMP and q.a1.raw == t \
                    and q.a2.kind in imm and q.re is not None \
                    and q.re.raw in cand:
                return True
            if q.op == "=" and q.a2.kind == OperandKind.TEMP and q.a2.raw == t \
                    and q.a1.kind == OperandKind.TEMP and q.a1.raw in cand:
                return True
            return False

        for bb in self.cfg.blocks:
            for it in bb.items:
                if isinstance(it, Quad):
                    for o in (it.a1, it.a2):
                        if o is None:
                            continue
                        if o.kind == OperandKind.DEREF and o.base is not None \
                                and o.base.raw in cand:
                            if it.op == "ADDR" and it.re is not None                                     and it.re.raw not in cand:
                                mauvaises.add(racine[o.base.raw])
                            if it.op == "+" and o is it.a1 and it.re is not None \
                                    and it.re.raw not in cand \
                                    and self._pointe_agregat(o.base) \
                                    and not self._coupe("V2_NO_SYMADDR_CHAMP_DEREF"):
                                mauvaises.add(racine[o.base.raw])
                            continue
                        if o.kind == OperandKind.TEMP and o.raw in cand:
                            if it.op == "=" and o is it.a1:
                                continue
                            if not usage_licite(it, o.raw):
                                mauvaises.add(racine[o.raw])
                elif isinstance(it, CallArg):
                    o = it.arg
                    if o.kind == OperandKind.TEMP and o.raw in cand:
                        mauvaises.add(racine[o.raw])
                    if o.kind == OperandKind.DEREF and o.base is not None \
                            and o.base.raw in cand:
                        continue

        for t, (sym, off) in cand.items():
            if racine[t] not in mauvaises:
                self._sym_addr[t] = (sym, off)

    def _operande_sym(self, t: str) -> str:
        sym, off = self._sym_addr[t]
        return f"({sym})" if off == 0 else f"({sym} + 0x{off:x})"

    def _is_sym_quad(self, q: Quad) -> bool:
        return (q.re is not None and q.re.kind == OperandKind.TEMP
                and q.re.raw in self._sym_addr
                and q.op in ("ADDR", "+")) or \
               (q.op == "=" and q.a1 is not None
                and q.a1.kind == OperandKind.TEMP and q.a1.raw in self._sym_addr
                and q.a2 is not None and q.a2.kind == OperandKind.TEMP
                and q.a2.raw in self._sym_addr)

    def _is_frame_quad(self, q: Quad) -> bool:
        if q.op in _CMP_TRUE_JUMP:
            return False
        if q.op == "ADDR" and q.a1.kind == OperandKind.LOCAL \
                and q.a1.index in self._frame_off:
            return True
        if q.op == "ADDR" and q.a1.kind == OperandKind.TEMP \
                and q.a1.raw in self._frame_temp_off:
            return True
        if q.op == "ADDR" and q.a1.kind == OperandKind.PARAM \
                and self._param_frame_off(q.a1) is not None:
            return True
        if q.op == "+" and q.a1.kind == OperandKind.TEMP \
                and q.a1.raw in self._frame_addr:
            return True
        if self._cadre_en_a2(q):
            return True
        if q.op == "+" and q.a1.kind == OperandKind.LOCAL \
                and q.a1.index in self._frame_off \
                and self._est_agregat(self._op_type(q.a1)) \
                and q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_LU,
                                  OperandKind.IMM_RAW) \
                and q.re is not None and q.re.kind == OperandKind.TEMP:
            return True
        if q.op == "=" and q.a2.kind == OperandKind.TEMP \
                and q.a2.raw in self._frame_addr \
                and q.a1.kind == OperandKind.TEMP:
            return True
        for o in (q.a1, q.a2):
            if o.kind == OperandKind.DEREF and o.base is not None \
                    and o.base.raw in self._frame_addr:
                return True
        return False

    def _carg_aggregate_off(self, a: Operand) -> "tuple[int, int] | None":
        if a is None:
            return None
        if a.kind == OperandKind.LOCAL:
            sz = self._struct_size(self._op_type(a))
            if sz is not None and a.index in self._frame_off:
                return (self._frame_off[a.index] + self._arg_depth,
                        (sz + 1) & ~1)
            return None
        if a.kind == OperandKind.PARAM:
            off = self._param_frame_off(a)
            if off is not None:
                sz = self._struct_size(self._op_type(a))
                return (off + self._arg_depth, (sz + 1) & ~1)
        return None

    def _param_frame_off(self, op: Operand) -> int | None:
        if op is None or op.kind != OperandKind.PARAM:
            return None
        if self._struct_size(self._op_type(op)) is None:
            if _genv("V2_NO_PARAM_ADRESSE") or not any(
                    isinstance(it, Quad) and it.op == "ADDR" and it.a1 is not None
                    and it.a1.kind == OperandKind.PARAM and it.a1.index == op.index
                    for it in self.fn.body):
                return None
        return self.param_off.get(op.index)

    def _emit_frame_index(self, q: Quad, base: int) -> None:
        xr_idx = self._ptr_reg.get(q.a2.raw)
        idx = self._XLOWS.get(xr_idx) if xr_idx else None
        if idx is None:
            idx = self.reg(q.a2)
        if idx is None:
            idx = self._safe_scratch()
            self._load_src_into(idx, q.a2)
        xreg = self._ptr_reg.get(q.re.raw)
        _deja = (xr_idx,) if xr_idx else ()
        if xreg is not None and any(
                t != q.re.raw and x == xreg and t in self._spill_off
                and self._vies_se_chevauchent(t, q.re.raw)
                for t, x in self._ptr_reg.items()):
            _deja = _deja + (xreg,)
            xreg = None
        if (xreg is None or self._XLOWS.get(xreg) == idx) \
                and not self._coupe("V2_NO_CADRE_HORS_SPILL_X"):
            _deja = _deja + tuple(
                x for t, x in self._ptr_reg.items()
                if t != q.re.raw and t in self._spill_off and x
                and self._vies_se_chevauchent(t, q.re.raw))
        _ivr = self.fl.intervals.get(q.re.raw)
        _trav = (_ivr is not None and _ivr.crosses_call
                 and self._coupe("V2_CADRE_TRAVERSANT"))
        if _trav and xreg in ("XWA", "XBC", "XDE", "XHL"):
            xreg = None
        if xreg is None or self._XLOWS.get(xreg) == idx:
            xreg = self._pick_idiom_xreg(
                ("XIZ", "XIY", "XIX") if _trav else ("XDE", "XBC", "XHL", "XIX", "XIY"),
                OrderedSet([q.re.raw]), _deja)
            if _trav:
                self._ptr_reg[q.re.raw] = xreg
        self._emit(f"lda{TAB}{xreg},XSP+0x{base + self._arg_depth:x}")
        _tout = (idx in ("BC", "DE", "HL", "IX", "IY", "IZ")
                 and self._coupe("V2_FRAMEFOLD_TOUT"))
        if (idx in ("WA", "A") or _tout) and _genv("V2_NO_FRAMEFOLD") != "1":
            self._emit(f"lda{TAB}{xreg},{xreg}+{idx if _tout else ('WA' if idx == 'WA' else 'A')}")
            self._indexed_addr[q.re.raw] = (xreg, None)
            self._loaded_base[xreg] = q.re.raw
            return
        self._indexed_addr[q.re.raw] = (xreg, idx)

    def _ixyz_libre(self, lo: str) -> bool:
        return (self.fn.is_interrupt or lo in self.alloc.callee_saved_used
                or (lo in ("IX", "IY") and _abi_ixiy()))

    def _cadre_en_a2(self, q: Quad) -> bool:
        return (q.op == "+" and q.a2 is not None and q.a2.kind == OperandKind.TEMP
                and q.a2.raw in self._frame_addr
                and q.a1.kind in (OperandKind.TEMP, OperandKind.LOCAL, OperandKind.PARAM)
                and q.a1.raw not in self._frame_addr
                and not self._coupe("V2_NO_CADRE_A2"))

    def _emit_frame_quad(self, q: Quad) -> None:
        imm = (OperandKind.IMM_U, OperandKind.IMM_LU, OperandKind.IMM_RAW)
        if self._cadre_en_a2(q):
            import copy
            q = copy.copy(q)
            q.a1, q.a2 = q.a2, q.a1
        if q.op == "ADDR":
            if q.a1.kind == OperandKind.DEREF and q.a1.base is not None \
                    and q.a1.base.raw in self._frame_addr:
                self._frame_addr[q.re.raw] = self._frame_addr[q.a1.base.raw]
                return
            if q.a1.kind == OperandKind.TEMP:
                self._frame_addr[q.re.raw] = self._frame_temp_off[q.a1.raw]
                return
            if q.a1.kind == OperandKind.PARAM:
                self._frame_addr[q.re.raw] = self._param_frame_off(q.a1)
                return
            self._frame_addr[q.re.raw] = self._frame_off[q.a1.index]
            return
        if q.op == "+" and q.a1.raw in self._frame_addr:
            base = self._frame_addr[q.a1.raw]
            if q.a2.kind in imm:
                self._frame_addr[q.re.raw] = base + (q.a2.index & 0xFFFFFFFF)
                return
            self._emit_frame_index(q, base)
            return
        if q.op == "+" and q.a1.kind == OperandKind.LOCAL \
                and q.a1.index in self._frame_off \
                and self._est_agregat(self._op_type(q.a1)):
            base = self._frame_off[q.a1.index]
            if q.a2.kind in imm:
                self._frame_addr[q.re.raw] = base + (q.a2.index & 0xFFFFFFFF)
                return
            self._emit_frame_index(q, base)
            return
        if q.op == "=" and q.a2.kind == OperandKind.TEMP \
                and q.a2.raw in self._frame_addr \
                and (q.a1.kind == OperandKind.TEMP
                     or self._coupe("V2_NO_CADRE_COPIE_TEMP_SEUL")):
            self._frame_addr[q.a1.raw] = self._frame_addr[q.a2.raw]
            return
        if q.op in ("+=", "-=") and q.a1.kind == OperandKind.DEREF \
                and q.a1.base is not None \
                and q.a1.base.raw in self._frame_addr \
                and q.a2.kind in imm:
            addr = self._deref_addr(q.a1.base)
            byte = self._operand_is_byte(q.a1)
            v = q.a2.index & (0xFF if byte else 0xFFFF)
            sfx = "b" if byte else "w"
            if 1 <= v <= 8:
                mnem = ("inc" if q.op == "+=" else "dec") + sfx
                self._emit(f"{mnem}{TAB}0x{v:x},{addr}")
            else:
                mnem = ("add" if q.op == "+=" else "sub") + sfx
                self._emit(f"{mnem}{TAB}{addr},0x{v:x}")
            self._flags_reg = None
            return
        if q.op == "=" and q.a1.kind == OperandKind.DEREF \
                and q.a1.base.raw in self._frame_addr:
            addr = self._deref_addr(q.a1.base)
            byte = self._operand_is_byte(q.a1) \
                or self._type_size(self._op_type(q.a2)) == 1
            if not byte and not _genv("V2_NO_CHAMP_CADRE_32") \
                    and ((self._deref_value_size(q.a1) or 0) >= 4
                         or (self._type_size(self._op_type(q.a2)) or 0) >= 4) \
                    and q.a2.kind != OperandKind.DEREF:
                if q.a2.kind == OperandKind.TEMP and q.a2.raw in self._frame_addr \
                        and not self._coupe("V2_NO_CADRE_COPIE_TEMP_SEUL"):
                    _off = self._frame_addr[q.a2.raw] + self._arg_depth
                    self._emit(f"lda{TAB}XWA,XSP+0x{_off:x}")
                    self._loaded_base.pop("XWA", None)
                    self._emit(f"ld{TAB}{addr},XWA")
                    self._flags_reg = None
                    return
                _xs = self._ptr_reg.get(q.a2.raw) \
                    if q.a2.kind in (OperandKind.TEMP, OperandKind.LOCAL) else None
                if not (_xs and _xs.startswith("X")):
                    _xs = "XWA"
                    self._load_u32_into(_xs, q.a2)
                    self._loaded_base.pop(_xs, None)
                self._emit(f"ld{TAB}{addr},{_xs}")
                self._flags_reg = None
                return
            if q.a2.kind in imm:
                mnem = "ldb" if byte else "ldw"
                v = q.a2.index & (0xFF if byte else 0xFFFF)
                self._emit(f"{mnem}{TAB}{addr},0x{v:x}")
                self._flags_reg = None
                return
            reg = "A" if byte else "WA"
            if q.a2.kind == OperandKind.DEREF and q.a2.base is not None:
                self._emit(f"ld{TAB}{reg},{self._deref_addr(q.a2.base)}")
            else:
                self._load_src_into(reg, q.a2)
            self._emit(f"ld{TAB}{addr},{reg}")
            self._flags_reg = None
            return
        if q.op == "=" and q.a2.kind == OperandKind.DEREF \
                and q.a2.base is not None \
                and q.a2.base.raw in self._frame_addr \
                and q.a1.kind == OperandKind.DEREF and q.a1.base is not None:
            src = self._deref_addr(q.a2.base)
            dst = self._deref_addr(q.a1.base)
            byte = self._operand_is_byte(q.a1) or self._operand_is_byte(q.a2)
            _ev = () if _genv("V2_NO_SCRATCH_HORS_ADRESSES") else \
                tuple(self._XLOWS[x] for x in re.findall(r"X[A-Z]{2}",
                                                       src + dst)
                      if x in self._XLOWS)
            w = self._safe_scratch(evite=_ev, q=q)
            r = self._BYTE_REG[w] if byte else w
            self._emit(f"ld{TAB}{r},{src}")
            self._emit(f"ld{TAB}{dst},{r}")
            self._flags_reg = None
            return
        if q.op == "=" and q.a2.kind == OperandKind.DEREF \
                and q.a2.base is not None \
                and q.a2.base.raw in self._frame_addr \
                and q.a1.kind == OperandKind.SYMBOL and q.a1.name:
            addr = self._deref_addr(q.a2.base)
            sz = self._type_size(self._op_type(q.a1)) \
                or self._type_size(self._op_type(q.re)) or 2
            src_octet = self._operand_is_byte(q.a2)
            if sz == 1:
                sr = "A"
                self._emit(f"ld{TAB}A,{addr}")
            elif src_octet:
                etend = "exts" if self._signed_op(q.a2) else "extz"
                self._emit(f"ld{TAB}A,{addr}")
                self._emit(f"{etend}{TAB}WA")
                if sz >= 4:
                    self._emit(f"{etend}{TAB}XWA")
                    sr = "XWA"
                else:
                    sr = "WA"
            else:
                sr = "XWA" if sz >= 4 else "WA"
                self._emit(f"ld{TAB}{sr},{addr}")
            self._emit(f"ld{TAB}({q.a1.name}),{sr}")
            self._flags_reg = None
            return
        if q.op in ("+=", "-=", "&=", "|=", "^=") \
                and q.a1.kind == OperandKind.DEREF and q.a1.base is not None \
                and q.a2.kind == OperandKind.DEREF and q.a2.base is not None \
                and (q.a1.base.raw in self._frame_addr
                     or q.a2.base.raw in self._frame_addr):
            dst = self._deref_addr(q.a1.base)
            src = self._deref_addr(q.a2.base)
            dst_octet = self._operand_is_byte(q.a1)
            src_octet = self._operand_is_byte(q.a2)
            byte = dst_octet or src_octet
            w = self._safe_scratch(evite=(), q=q)
            r = self._BYTE_REG[w] if byte else w
            mn = {"+=": "add", "-=": "sub", "&=": "and",
                  "|=": "or", "^=": "xor"}[q.op]
            if src_octet and not dst_octet:
                etend = "exts" if self._signed_op(q.a2) else "extz"
                self._emit(f"ld{TAB}{self._BYTE_REG[w]},{src}")
                self._emit(f"{etend}{TAB}{w}")
                self._emit(f"{mn}{TAB}{dst},{w}")
                self._flags_reg = None
                return
            self._emit(f"ld{TAB}{r},{src}")
            self._emit(f"{mn}{TAB}{dst},{r}")
            self._flags_reg = None
            return
        if q.op in ("+", "-", "&", "|", "^") and q.re is not None \
                and q.a1.kind == OperandKind.DEREF and q.a1.base is not None \
                and q.a1.base.raw in self._frame_addr \
                and q.a2.kind in imm:
            rd = self.reg(q.re)
            if rd is not None:
                byte = self._operand_is_byte(q.a1) or self._is_byte(q.re)
                reg = self._BYTE_REG.get(rd, rd) if byte else rd
                addr = self._deref_addr(q.a1.base)
                self._emit(f"ld{TAB}{reg},{addr}")
                v = q.a2.index & (0xFF if byte else 0xFFFF)
                if q.op in ("+", "-") and 1 <= v <= 8 \
                        and not self._next_uses_flag_of(q):
                    mn = "inc" if q.op == "+" else "dec"
                    self._emit(f"{mn}{TAB}0x{v:x},{reg}")
                    self._flags_reg = None
                else:
                    mn = {"+": "add", "-": "sub", "&": "and",
                          "|": "or", "^": "xor"}[q.op]
                    self._emit(f"{mn}{TAB}{reg},0x{v:x}")
                    self._flags_reg = reg
                return
        if q.op in ("+=", "-=", "&=", "|=", "^=") \
                and q.a2.kind == OperandKind.DEREF and q.a2.base is not None \
                and q.a2.base.raw in self._frame_addr \
                and q.a1.kind in (OperandKind.LOCAL, OperandKind.TEMP):
            rd = self.reg(q.a1)
            if rd is not None:
                byte = self._operand_is_byte(q.a1) \
                    or self._operand_is_byte(q.a2)
                reg = self._BYTE_REG.get(rd, rd) if byte else rd
                addr = self._deref_addr(q.a2.base)
                mn = {"+=": "add", "-=": "sub", "&=": "and",
                      "|=": "or", "^=": "xor"}[q.op]
                self._emit(f"{mn}{TAB}{reg},{addr}")
                self._flags_reg = reg
                return
        if q.op == "=" and q.a2.kind == OperandKind.DEREF \
                and q.a2.base.raw in self._frame_addr \
                and q.a1.kind in (OperandKind.TEMP, OperandKind.LOCAL,
                                  OperandKind.RETREG):
            addr = self._deref_addr(q.a2.base)
            byte = self._operand_is_byte(q.a2)
            _spill_dst = (self.reg(q.a1) is None
                          and (q.a1.kind == OperandKind.TEMP
                               or (q.a1.kind == OperandKind.LOCAL
                                   and not os.environ.get(
                                       "V2_NO_SPILL_DST_LOCAL")))
                          and q.a1.raw in self._spill_off
                          and q.a1.raw not in self._ptr_reg)
            _large = (self._type_size(self._op_type(q.a1)) or 1) >= 2 \
                and not _genv("V2_NO_SPILL_DST_OCTET_ETENDU")
            _octet = byte and not _large
            dr = self.reg(q.a1) or ("L" if _octet else "HL")
            if self.reg(q.a1) is None and _spill_dst \
                    and not _genv("V2_NO_SCRATCH_SPILL_DST_LIBRE") \
                    and self._r16_habite("HL", q):
                for _w in ("DE", "BC", "WA"):
                    if not self._r16_habite(_w, q):
                        dr = self._BYTE_REG[_w] if _octet else _w
                        break
            _ext_apres = None
            if byte and dr in self._BYTE_REG \
                    and (self._type_size(self._op_type(q.a1)) or 1) >= 2 \
                    and not _genv("V2_NO_CHAMP_OCTET_ETENDU"):
                _ext_apres = (dr, (self._type_size(self._op_type(q.a1)) or 2) >= 4)
            if byte and dr in self._BYTE_REG:
                dr = self._BYTE_REG[dr]
            if _ext_apres is not None:
                _r16, _x32 = _ext_apres
                _sg = "exts" if self._deref_type(q.a2) in _SIGNED_TYPES \
                    else "extz"
                self._emit(f"ld{TAB}{dr},{addr}")
                self._emit(f"{_sg}{TAB}{_r16}")
                if _x32:
                    self._emit(f"{_sg}{TAB}{self._X_OF.get(_r16, _r16)}")
                self._flags_reg = None
                if _spill_dst:
                    self._pending_post_store = (
                        self._spill_off[q.a1.raw] + self._arg_depth,
                        self._X_OF.get(_r16, _r16) if _x32 else _r16)
                return
            elif not byte and (self._type_size(self._op_type(q.a1)) or 2) >= 4 \
                    and (self._deref_value_size(q.a2) or 2) >= 4:
                dr = self._X_OF.get(dr, dr)
            elif not byte and dr in self._XLOWS \
                    and (self._deref_value_size(q.a2) or 4) <= 2:
                _lo = self._XLOWS[dr]
                self._emit(f"ld{TAB}{_lo},{addr}")
                self._emit("%s%s%s" % (
                    "exts" if self._deref_type(q.a2) in _SIGNED_TYPES
                    else "extz", TAB, dr))
                self._flags_reg = None
                if _spill_dst:
                    self._pending_post_store = (
                        self._spill_off[q.a1.raw] + self._arg_depth, dr)
                return
            elif not byte and dr in self._X_OF \
                    and (self._type_size(self._op_type(q.a1)) or 2) >= 4 \
                    and (self._deref_value_size(q.a2) or 4) <= 2 \
                    and not self._coupe("V2_NO_CHAMP16_VERS_32"):
                self._emit(f"ld{TAB}{dr},{addr}")
                self._emit("%s%s%s" % (
                    "exts" if self._deref_type(q.a2) in _SIGNED_TYPES
                    else "extz", TAB, self._X_OF[dr]))
                self._flags_reg = None
                if _spill_dst:
                    self._pending_post_store = (
                        self._spill_off[q.a1.raw] + self._arg_depth, self._X_OF[dr])
                return
            self._emit(f"ld{TAB}{dr},{addr}")
            self._flags_reg = None
            if _spill_dst:
                self._pending_post_store = (
                    self._spill_off[q.a1.raw] + self._arg_depth, dr)
            return
        if q.op == "*" and q.a1.kind == OperandKind.DEREF \
                and q.a1.base is not None and q.re is not None \
                and q.a2.kind in imm:
            byte = self._operand_is_byte(q.a1)
            rd = self.reg(q.re)
            if rd is None and q.re.kind == OperandKind.TEMP:
                rd = "WA"
                if q.re.raw in self._spill_off:
                    self._pending_post_store = (
                        self._spill_off[q.re.raw] + self._arg_depth, "WA")
                else:
                    self._temp_override[q.re.raw] = "WA"
            if rd is not None and rd in self._BYTE_REG:
                src = self._BYTE_REG[rd] if byte else rd
                self._emit(f"ld{TAB}{src},{self._deref_addr(q.a1.base)}")
                self._emit(f"mul{TAB}{rd},0x{(q.a2.index or 0) & 0xFFFF:x}")
                _xr = self._ptr_reg.get(q.re.raw)
                if _xr is not None:
                    _lo = self._XLOW16.get(_xr)
                    if _lo is not None and _lo != rd:
                        self._emit(f"ld{TAB}{_lo},{rd}")
                    self._loaded_base[_xr] = q.re.raw
                self._flags_reg = None
                return
        if q.op in ("+", "-", "&", "|", "^") and q.a1.kind == OperandKind.DEREF \
                and q.a1.base is not None and q.re is not None \
                and (q.a2.kind != OperandKind.DEREF
                     or (q.a2.base is not None
                         and q.a2.base.raw in self._frame_addr
                         and (self._deref_value_size(q.a2) or 2)
                         == (1 if self._is_byte(q.re) else 2))) \
                and not self._is_u32(q.re) and not self._operand_is_u32(q.a1) \
                and (self._type_size(self._op_type(q.re)) or 2) <= 2 \
                and not self._coupe("V2_NO_ARITH_CHAMP_CADRE"):
            byte = self._is_byte(q.re)
            addr = self._deref_addr(q.a1.base)
            _adr16 = {self._XLOWS.get(t, t) for t in re.findall(r"X?[A-Z]{2,3}", addr)}
            r2 = self.reg(q.a2) if q.a2.kind in (OperandKind.TEMP, OperandKind.LOCAL) else None
            r2 = self._XLOWS.get(r2, r2)
            rd = self.reg(q.re)
            _spill = rd is None
            if rd is None or rd not in self._BYTE_REG or rd == r2 or rd in _adr16:
                rd = self._safe_scratch(evite=tuple(_adr16 | {r2 or ""}), q=q)
                if rd not in self._BYTE_REG or rd == r2 or rd in _adr16:
                    raise SelectError(f"arith champ de cadre sans scratch: {q!r}")
            tgt = self._BYTE_REG[rd] if byte else rd
            if not byte and self._deref_value_size(q.a1) == 1:
                self._emit(f"ld{TAB}{self._BYTE_REG[rd]},{addr}")
                self._emit(f"{'exts' if self._signed_op(q.a1) else 'extz'}{TAB}{rd}")
            else:
                self._emit(f"ld{TAB}{tgt},{addr}")
            if q.a2.kind in imm:
                op2 = f"0x{(q.a2.index or 0) & (0xFF if byte else 0xFFFF):x}"
            elif q.a2.kind == OperandKind.DEREF:
                op2 = self._deref_addr(q.a2.base)
                if self._banque_r16(rd) in {self._banque_r16(t) for t in
                                            re.findall(r"X?[A-Z]{2,3}", op2)}:
                    raise SelectError(f"arith champ de cadre, adresse dans le résultat: {q!r}")
            elif r2 is not None:
                if byte:
                    op2 = self._BYTE_REG[r2]
                elif self._operand_is_byte(q.a2):
                    _s = self._safe_scratch(evite=tuple(_adr16 | {rd, r2}), q=q)
                    if _s not in self._BYTE_REG or _s in (rd, r2):
                        raise SelectError(f"arith champ de cadre sans scratch: {q!r}")
                    self._emit(f"ld{TAB}{self._BYTE_REG[_s]},{self._BYTE_REG[r2]}")
                    self._emit(f"{'exts' if self._signed_op(q.a2) else 'extz'}{TAB}{_s}")
                    op2 = _s
                else:
                    op2 = r2
            else:
                op2 = self._mem_or_reg(q.a2, byte)
            mn = {"+": "add", "-": "sub", "&": "and", "|": "or", "^": "xor"}[q.op]
            self._emit(f"{mn}{TAB}{tgt},{op2}")
            if _spill and q.re.kind == OperandKind.TEMP and q.re.raw in self._spill_off:
                self._emit(f"ld{TAB}(XSP+0x{self._spill_off[q.re.raw] + self._arg_depth:x}),{tgt}")
            elif rd != self.reg(q.re) and q.re.kind == OperandKind.TEMP:
                self._temp_override[q.re.raw] = tgt
            self._flags_reg = None
            return
        if q.op in ("<<", ">>") and q.a1.kind == OperandKind.DEREF \
                and q.a1.base is not None and q.re is not None \
                and q.a2.kind in imm \
                and not self._coupe("V2_NO_DECALAGE_DEREF_CADRE"):
            byte = self._operand_is_byte(q.a1)
            rd = self.reg(q.re)
            if rd is None and q.re.kind == OperandKind.TEMP:
                rd = "WA"
                if q.re.raw in self._spill_off:
                    self._pending_post_store = (
                        self._spill_off[q.re.raw] + self._arg_depth,
                        "A" if byte else "WA")
                else:
                    self._temp_override[q.re.raw] = "A" if byte else "WA"
            if rd is not None and rd in self._BYTE_REG:
                tgt = self._BYTE_REG[rd] if byte else rd
                self._emit(f"ld{TAB}{tgt},{self._deref_addr(q.a1.base)}")
                if not byte and self._is_byte(q.re) is False \
                        and self._deref_value_size(q.a1) == 1:
                    self._emit(f"extz{TAB}{rd}")
                n = (q.a2.index or 0) & 0x1F
                if n:
                    if q.op == "<<":
                        mn = "sla" if self._signed_op(q.a1) else "sll"
                    else:
                        mn = "sra" if self._signed_op(q.a1) else "srl"
                    self._emit_shift_imm(mn, n, tgt)
                self._flags_reg = None
                return
        if q.op in ("+=", "-=", "&=", "|=", "^=") \
                and q.a1.kind == OperandKind.DEREF and q.a1.base is not None \
                and q.a1.base.raw in self._frame_addr \
                and q.a2.kind != OperandKind.DEREF:
            dst = self._deref_addr(q.a1.base)
            mn = {"+=": "add", "-=": "sub", "&=": "and",
                  "|=": "or", "^=": "xor"}[q.op]
            byte = self._operand_is_byte(q.a1)
            if q.a2.kind in imm:
                v = (q.a2.index or 0) & (0xFF if byte else 0xFFFF)
                sfx = "b" if byte else "w"
                self._emit(f"{mn}{sfx}{TAB}{dst},0x{v:x}")
            else:
                w = self._safe_scratch(evite=(), q=q)
                r = self._BYTE_REG[w] if byte else w
                self._load_src_into(r, q.a2)
                self._emit(f"{mn}{TAB}{dst},{r}")
            self._flags_reg = None
            return
        if q.op in _ALU_REG and q.re is not None \
                and q.re.kind == OperandKind.TEMP \
                and not self._is_ptr_type(self._op_type(q.re)):
            _mem_op, _autre = None, None
            for o, autre in ((q.a2, q.a1), (q.a1, q.a2)):
                if o.kind == OperandKind.DEREF and o.base is not None \
                        and o.base.raw in self._frame_addr \
                        and autre.kind != OperandKind.DEREF:
                    _mem_op, _autre = o, autre
                    break
            if _mem_op is not None and (q.op != "-" or _mem_op is q.a2):
                _byte = self._is_byte(q.re) or self._operand_is_byte(_mem_op)
                _rd = self.reg(q.re)
                _case = None
                if _rd is None and q.re.raw in self._spill_off:
                    _rd = "WA"
                    _case = self._mem_or_reg(q.re, _byte)
                if _rd is not None:
                    _tg = self._BYTE_REG.get(_rd, _rd) if _byte else _rd
                    _ra = self.reg(_autre) if _autre.kind in (
                        OperandKind.TEMP, OperandKind.LOCAL,
                        OperandKind.PARAM) else None
                    _src = (self._BYTE_REG.get(_ra, _ra) if (_byte and _ra)
                            else _ra)
                    if _src is not None:
                        if _src != _tg:
                            self._ld_ajuste(_tg, _src, self._signed_op(_autre))
                    else:
                        self._load_src_into(_tg, _autre)
                    self._emit(f"{_ALU_REG[q.op]}{TAB}{_tg},"
                               f"{self._deref_addr(_mem_op.base)}")
                    if _case is not None:
                        self._emit(f"ld{TAB}{_case},{_tg}")
                    self._flags_reg = None
                    return
        if q.op == "+" and q.re is not None and q.re.kind == OperandKind.TEMP \
                and self._is_ptr_type(self._op_type(q.re)):
            _ptr, _idx = None, None
            for o, autre in ((q.a1, q.a2), (q.a2, q.a1)):
                if o.kind == OperandKind.DEREF and o.base is not None \
                        and o.base.raw in self._frame_addr \
                        and autre.kind in (OperandKind.TEMP, OperandKind.LOCAL,
                                           OperandKind.PARAM):
                    _ptr, _idx = o, autre
            _isz = self._type_size(self._op_type(_idx)) if _idx else None
            if _ptr is not None and _isz in (2, 4):
                xr = self._ptr_reg.get(q.re.raw)
                if xr is None:
                    xr = self._pick_idiom_xreg(
                        ("XWA", "XBC", "XDE", "XHL", "XIX", "XIY"),
                        OrderedSet([q.re.raw]), ())
                if _isz == 4:
                    self._load_src_into(xr, _idx)
                else:
                    self._load_src_into(self._XLOW16[xr], _idx)
                    self._emit(f"{'exts' if self._signed_op(_idx) else 'extz'}"
                               f"{TAB}{xr}")
                self._emit(f"add{TAB}{xr},{self._deref_addr(_ptr.base)}")
                self._indexed_addr[q.re.raw] = (xr, None)
                self._loaded_base[xr] = q.re.raw
                self._flags_reg = None
                return
        if q.op in ("+=", "-=", "&=", "|=", "^=") \
                and q.a1.kind in (OperandKind.LOCAL, OperandKind.TEMP) \
                and q.a2.kind == OperandKind.DEREF and q.a2.base is not None \
                and q.a2.base.raw in self._frame_addr \
                and not self._coupe("V2_NO_COMPOSE_DEPUIS_CADRE"):
            mn = {"+=": "add", "-=": "sub", "&=": "and",
                  "|=": "or", "^=": "xor"}[q.op]
            byte = self._operand_is_byte(q.a1)
            src = self._deref_addr(q.a2.base)
            dst = self._mem_or_reg(q.a1, byte)
            if not dst.startswith("("):
                self._emit(f"{mn}{TAB}{dst},{src}")
            else:
                w = self._safe_scratch(evite=(), q=q)
                r = self._BYTE_REG[w] if byte else w
                self._emit(f"ld{TAB}{r},{src}")
                self._emit(f"{mn}{TAB}{dst},{r}")
            self._flags_reg = None
            return
        raise SelectError(f"frame quad non géré: {q!r}")

    def _emit_ptr_quad(self, q: Quad) -> None:
        if q.op in ("*=", "/=", "%=") and q.a1.kind == OperandKind.DEREF \
                and q.a1.base is not None and q.re is not None \
                and q.re.kind == OperandKind.TEMP \
                and self._deref_value_size(q.a1) in (1, 2) \
                and (q.a1.base.raw in getattr(self, "_const_addr", {})
                     or q.a1.base.raw in getattr(self, "_sym_addr", {})) \
                and not self._coupe("V2_NO_COMPOSE_MULDIV_DEREF"):
            q1 = Quad(q.op[0], q.a1, q.a2, q.re, q.line)
            q2 = Quad("=", q.a1, q.re, q.re, q.line)
            _p = self._pos_of_item.get(id(q))
            if _p is not None:
                self._pos_of_item[id(q1)] = _p
                self._pos_of_item[id(q2)] = _p
            self._emit_quad(q1)
            self._emit_quad(q2)
            return
        if q.op in _ALU_REG and q.re is not None and self._is_byte(q.re):
            self._emit_binop(q)
            _xr = self._ptr_reg.get(q.re.raw)
            if _xr and _xr.startswith("X"):
                _lo16 = self._XLOWS.get(_xr)
                _lo8 = self._BYTE_REG.get(_lo16) if _lo16 else None
                _r = self.reg(q.re)
                _rb = self._BYTE_REG.get(_r, _r)
                if _lo8 and _rb:
                    if _rb != _lo8:
                        self._emit(f"ld{TAB}{_lo8},{_rb}")
                    _ext = "exts" if self._signed_op(q.re) else "extz"
                    self._emit(f"{_ext}{TAB}{_lo16}")
                    self._emit(f"{_ext}{TAB}{_xr}")
                    self._loaded_base[_xr] = q.re.raw
            return
        if q.op in ("&=", "|=", "^=") and q.a1.kind == OperandKind.DEREF \
                and q.a1.base is not None \
                and q.a2.kind == OperandKind.DEREF and q.a2.base is not None:
            byte = self._operand_is_byte(q.a1)
            reg = "A" if byte else "WA"
            if not byte and self._operand_is_u32(q.a1) \
                    and not _genv("V2_NO_RMW_DEREF_32"):
                reg = "XWA"
            self._emit(f"ld{TAB}{reg},{self._deref_addr(q.a2.base)}")
            mnem = {"&=": "and", "|=": "or", "^=": "xor"}[q.op]
            if byte:
                mnem += "b"
            self._emit(f"{mnem}{TAB}{self._deref_addr(q.a1.base)},{reg}")
            self._flags_reg = None
            return
        if q.op in ("&=", "|=", "^=") and q.a1.kind == OperandKind.DEREF \
                and q.a1.base is not None \
                and q.a2.kind in (OperandKind.TEMP, OperandKind.LOCAL):
            addr = self._deref_addr(q.a1.base)
            byte = self._operand_is_byte(q.a1)
            reg = self.reg(q.a2)
            if reg is None and not self._coupe("V2_NO_COMPOSE_MASQUE_SANS_REG"):
                _adr16 = {self._XLOWS.get(t, t) for t in re.findall(r"X?[A-Z]{2,3}", addr)}
                _xp = self._x_prouve(q.a2)
                if _xp and self._XLOW16.get(_xp) not in _adr16:
                    reg = self._XLOW16[_xp]
                else:
                    _w = "WA" if "WA" not in _adr16 else self._safe_scratch(
                        evite=tuple(_adr16), q=q)
                    if _w in _adr16 or _w not in self._BYTE_REG:
                        raise SelectError(f"masque sans scratch: {q!r}")
                    if self._operand_is_u32(q.a1):
                        self._load_u32_into(self._X_OF[_w], q.a2)
                    else:
                        self._load_src_into(self._BYTE_REG[_w] if byte else _w, q.a2)
                    reg = _w
            if byte and reg in self._BYTE_REG:
                reg = self._BYTE_REG[reg]
            elif self._operand_is_u32(q.a1) and reg \
                    and not _genv("V2_NO_RMW_DEREF_32"):
                reg = self._X_OF.get(reg, reg)
            mnem = {"&=": "and", "|=": "or", "^=": "xor"}[q.op]
            if byte:
                mnem += "b"
            self._emit(f"{mnem}{TAB}{addr},{reg}")
            self._flags_reg = None
            return
        _masque_32 = q.op in ("&=", "|=", "^=") \
            and q.a1.kind == OperandKind.DEREF and q.a1.base is not None \
            and q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW,
                              OperandKind.IMM_LU, OperandKind.IMM_L) \
            and self._operand_is_byte(q.a1) is False \
            and self._deref_value_size(q.a1) == 4 \
            and not _genv("V2_NO_MASQUE_DEREF_32")
        if q.op in ("&=", "|=", "^=") and q.a1.kind == OperandKind.DEREF \
                and q.a1.base is not None and not _masque_32 \
                and q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW):
            addr = self._deref_addr(q.a1.base)
            _taille = None if _genv("V2_NO_MASQUE_MOT") \
                else self._type_size(self._op_type(q.re))
            if _taille == 2 and not self._operand_is_byte(q.a1):
                mask16 = q.a2.index & 0xFFFF
                mnem = {"&=": "andw", "|=": "orw", "^=": "xorw"}[q.op]
                self._emit(f"{mnem}{TAB}{addr},0x{mask16:x}")
                self._flags_reg = None
                return
            mask = q.a2.index & 0xFF
            if q.op == "|=" and mask and (mask & (mask - 1)) == 0:
                self._emit(f"set{TAB}0x{mask.bit_length() - 1:x},{addr}")
                return
            if q.op == "&=":
                inv = (~mask) & 0xFF
                if inv and (inv & (inv - 1)) == 0:
                    self._emit(f"res{TAB}0x{inv.bit_length() - 1:x},{addr}")
                    return
            mnem = {"&=": "andb", "|=": "orb", "^=": "xorb"}[q.op]
            self._emit(f"{mnem}{TAB}{addr},0x{mask:x}")
            self._flags_reg = None
            return
        if (_masque_32 or q.op in ("+=", "-=")) \
                and q.a1.kind == OperandKind.DEREF \
                and q.a1.base is not None \
                and self._operand_is_byte(q.a1) is False \
                and self._deref_value_size(q.a1) == 4:
            addr = self._deref_addr(q.a1.base)
            mnem = {"+=": "add", "-=": "sub", "&=": "and", "|=": "or",
                    "^=": "xor"}[q.op]
            imm_kinds = (OperandKind.IMM_U, OperandKind.IMM_LU,
                         OperandKind.IMM_L, OperandKind.IMM_RAW)
            scratch = self._scratch_xreg_hors_pointeurs(q, addr)
            _lo = self._XLOWS.get(scratch, scratch)
            _sauve = (scratch if "XSP" not in addr
                      and self._scratch_vivant(_lo, q) else None)
            if _sauve is not None:
                self._emit(f"push{TAB}{_sauve}")
                self._arg_depth += 4
            if q.a2.kind in imm_kinds:
                v = q.a2.index & 0xFFFFFFFF
                self._emit(f"ld{TAB}{scratch},0x{v:x}")
                self._emit(f"{mnem}{TAB}{addr},{scratch}")
            else:
                self._load_u32_into(scratch, q.a2)
                self._emit(f"{mnem}{TAB}{addr},{scratch}")
            if _sauve is not None:
                self._arg_depth -= 4
                self._emit(f"pop{TAB}{_sauve}")
            _ecrire = q.re is not None and q.re.kind == OperandKind.TEMP \
                and q.re.raw in self._used
            _dest = "XHL"
            if _ecrire and not self._coupe("V2_NO_COMPOSE32_RE_LU_APRES"):
                _iv = self.fl.intervals.get(q.re.raw)
                _pos = self._pos_of_item.get(id(q))
                _ecrire = _iv is not None and _pos is not None and _iv.end > _pos
                _rr = self.reg(q.re)
                _dest = (_rr if _rr in self._XLOW16 else self._X_OF.get(_rr or "")) \
                    or "XHL"
            if _ecrire:
                self._emit(f"ld{TAB}{_dest},{addr}")
                if _dest != "XHL" or not self._coupe("V2_NO_COMPOSE32_RE_LU_APRES"):
                    self._ptr_reg[q.re.raw] = _dest
                    self._noter_tenu(_dest, q.re.raw)
            self._flags_reg = None
            return
        if q.op in ("+=", "-=") and q.a1.kind == OperandKind.DEREF \
                and q.a1.base is not None \
                and q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW) \
                and 1 <= (q.a2.index & 0xFF) <= 8:
            addr = self._deref_addr(q.a1.base)
            byte = self._operand_is_byte(q.a1)
            mnem = ("incb" if byte else "incw") if q.op == "+=" \
                else ("decb" if byte else "decw")
            self._emit(f"{mnem}{TAB}0x{q.a2.index & 0xFF:x},{addr}")
            if q.re is not None and q.re.kind == OperandKind.TEMP \
                    and q.re.raw in self._used:
                rd = self.reg(q.re)
                if rd is not None:
                    reg_byte = self._BYTE_REG.get(rd, rd) if byte else rd
                    self._emit(f"ld{TAB}{reg_byte},{addr}")
            self._flags_reg = None
            return
        if q.op in ("&=", "|=", "^=") and q.a1.kind == OperandKind.DEREF \
                and q.a1.base is not None \
                and q.a2.kind in (OperandKind.PARAM, OperandKind.SYMBOL) \
                and not self._coupe("V2_NO_COMPOSE_LOGIQUE_MEM"):
            addr = self._deref_addr(q.a1.base)
            _adr16 = {self._XLOWS.get(t, t) for t in re.findall(r"X?[A-Z]{2,3}", addr)}
            _w = "WA" if "WA" not in _adr16 else self._safe_scratch(
                evite=tuple(_adr16), q=q)
            if _w in _adr16 or _w not in self._BYTE_REG:
                raise SelectError(f"composé logique sans scratch: {q!r}")
            if self._operand_is_u32(q.a1):
                _v = self._X_OF[_w]
                self._load_u32_into(_v, q.a2)
            elif self._operand_is_byte(q.a1):
                _v = self._BYTE_REG[_w]
                self._load_src_into(_v, q.a2)
            else:
                _v = _w
                self._load_src_into(_v, q.a2)
            mn = {"&=": "and", "|=": "or", "^=": "xor"}[q.op]
            self._emit(f"{mn}{TAB}{addr},{_v}")
            if self._re_lu_apres(q):
                rd = self.reg(q.re)
                if rd is not None:
                    self._emit(f"ld{TAB}{self._BYTE_REG.get(rd, rd) if self._operand_is_byte(q.a1) else rd},{addr}")
            self._flags_reg = None
            return
        if q.op in ("<<=", ">>=") and q.a1.kind == OperandKind.DEREF \
                and q.a1.base is not None \
                and q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW,
                                  OperandKind.IMM_LU, OperandKind.IMM_L) \
                and not self._coupe("V2_NO_DECALAGE_COMPOSE_DEREF"):
            addr = self._deref_addr(q.a1.base)
            _u32 = self._operand_is_u32(q.a1)
            _byte = bool(self._operand_is_byte(q.a1))
            _signe = self._deref_type(q.a1) in (2, 4, 6, 8)
            _mn = ("sla" if _signe else "sll") if q.op == "<<=" \
                else ("sra" if _signe else "srl")
            _k = (q.a2.index or 0) & 0x1F
            _pos = self._pos_of_item.get(id(q))
            _morts = {q.re.raw} if q.re is not None else set()
            _ivb = self.fl.intervals.get(q.a1.base.raw)
            if _ivb is not None and _pos is not None and _ivb.end <= _pos:
                _morts.add(q.a1.base.raw)
            _viv = set()
            for bb in self.cfg.blocks:
                _viv |= self.fl.live_out.get(bb.bid, set())
            if _pos is not None:
                _viv |= {v for v, iv in self.fl.intervals.items()
                         if iv.start <= _pos <= iv.end}
            _viv -= _morts
            _hoist = getattr(self, "_bancs_params_hoistes", None)
            _hoist = _hoist() if _hoist is not None else set()
            _adr = set(re.findall(r"X?[A-Z]{2,3}", addr))
            _adr |= {self._XLOWS.get(t, t) for t in _adr} | {self._X_OF.get(t, t) for t in _adr}

            def _habite(x):
                lo = self._XLOWS.get(x, x)
                cib = {lo, x} | {b for b, xx in self._SUB_TO_X.items() if xx == x}
                if self._banque_r16(lo) in _hoist:
                    return True
                if any(self.alloc.mapping.get(v) in cib for v in _viv):
                    return True
                return any(xx in cib and t in _viv for t, xx in self._ptr_reg.items())
            _cands = [x for x in ("XWA", "XBC", "XDE", "XHL")
                      if x not in _adr and self._XLOWS.get(x, x) not in _adr]
            if not _cands:
                raise SelectError(f"décalage composé déréf sans scratch: {q!r}")
            _x = next((x for x in _cands if not _habite(x)), _cands[0])
            _lo = self._XLOWS.get(_x, _x)
            _v = _x if _u32 else (self._BYTE_REG[_lo] if _byte else _lo)
            _sauve = _x if _habite(_x) else None
            if _sauve is not None and "XSP" in addr:
                raise SelectError(f"décalage composé déréf : abri sous XSP: {q!r}")
            if _k:
                if _sauve is not None:
                    self._emit(f"push{TAB}{_sauve}")
                    self._arg_depth += 4
                self._emit(f"ld{TAB}{_v},{addr}")
                self._emit(f"{_mn}{TAB}0x{_k:x},{_v}")
                self._emit(f"ld{TAB}{addr},{_v}")
                if _sauve is not None:
                    self._arg_depth -= 4
                    self._emit(f"pop{TAB}{_sauve}")
            if self._re_lu_apres(q):
                rd = self.reg(q.re)
                if rd is not None:
                    if _u32:
                        rd = (rd if rd in self._XLOW16 else self._X_OF.get(rd)) or rd
                    elif _byte:
                        rd = self._BYTE_REG.get(rd, rd)
                    self._emit(f"ld{TAB}{rd},{addr}")
            self._flags_reg = None
            return
        if q.op in ("+=", "-=") and q.a1.kind == OperandKind.DEREF \
                and q.a1.base is not None \
                and q.a2.kind not in (OperandKind.IMM_U, OperandKind.IMM_RAW,
                                       OperandKind.IMM_LU, OperandKind.IMM_L):
            addr = self._deref_addr(q.a1.base)
            byte = self._operand_is_byte(q.a1)
            valreg = "A" if byte else "WA"
            _adr16 = {self._XLOWS.get(t, t) for t in re.findall(r"X?[A-Z]{2,3}", addr)}
            if "WA" in _adr16 and not _genv("V2_NO_COMPOSE_HORS_ADRESSE"):
                _r2 = self.reg(q.a2) if q.a2.kind in (
                    OperandKind.TEMP, OperandKind.LOCAL) else None
                _r2 = self._XLOWS.get(_r2, _r2)
                _pret = (_r2 in ("BC", "DE", "HL", "IX", "IY", "IZ")
                         and _r2 not in _adr16
                         and self._operand_is_byte(q.a2) == byte
                         and (not byte or _r2 in self._BYTE_REG))
                if _pret:
                    _v = self._BYTE_REG[_r2] if byte else _r2
                    self._emit(f"{'add' if q.op == '+=' else 'sub'}{TAB}{addr},{_v}")
                    if self._re_lu_apres(q):
                        rd = self.reg(q.re)
                        if rd is not None:
                            self._emit(f"ld{TAB}{self._BYTE_REG.get(rd, rd) if byte else rd},{addr}")
                    self._flags_reg = None
                    return
                _w = self._safe_scratch(evite=tuple(_adr16), q=q)
                if _w not in _adr16 and _w in self._BYTE_REG:
                    valreg = self._BYTE_REG[_w] if byte else _w
            if not byte and self._operand_is_byte(q.a2):
                _t = self._resolve_type(
                    self._deref_type(q.a2)
                    if q.a2.kind == OperandKind.DEREF
                    else self._op_type(q.a2))
                self._load_src_into(self._BYTE_REG.get(valreg, "A"), q.a2)
                self._emit(f"{'exts' if _t in (2, 4, 6, 8) else 'extz'}{TAB}{valreg}")
            else:
                self._load_src_into(valreg, q.a2)
            mnem = "add" if q.op == "+=" else "sub"
            self._emit(f"{mnem}{TAB}{addr},{valreg}")
            if self._re_lu_apres(q):
                rd = self.reg(q.re)
                if rd is not None:
                    reg_byte = self._BYTE_REG.get(rd, rd) if byte else rd
                    self._emit(f"ld{TAB}{reg_byte},{addr}")
            self._flags_reg = None
            return
        if q.op in _ALU_REG and q.a1.kind == OperandKind.DEREF \
                and q.a1.base is not None \
                and id(q) not in getattr(self, "_deref_acc_add", set()) \
                and not (q.re is not None and self.reg(q.re) is None
                         and q.re.raw in self._ptr_reg):
            addr = self._deref_addr(q.a1.base)
            dr = self.reg(q.re)
            byte = self._operand_is_byte(q.a1)
            if dr is None and q.re is not None and q.re.raw in self._spill_off \
                    and not self._spill_idiome \
                    and not self._coupe("V2_NO_ALU_DEREF_SPILL"):
                _ev = tuple(self._XLOWS[x] for x in re.findall(r"X[A-Z]{2}", addr)
                            if x in self._XLOWS)
                dr = self._safe_scratch(evite=_ev, q=q)
                _sz = self._type_size(self._op_type(q.re)) or 2
                if _sz == 4:
                    dr = self._X_OF.get(dr, dr)
                _st = (dr if _sz == 4
                       else self._BYTE_REG.get(dr, dr) if _sz == 1 else dr)
                self._pending_post_store = (
                    self._spill_off[q.re.raw] + self._arg_depth, _st)
            _drx = self._X_OF.get(dr) or (
                dr if dr in self._X_OF.values()
                and not self._coupe("V2_NO_ALU_DEREF_32_FORME_X") else None)
            if not byte and dr is not None \
                    and (self._deref_value_size(q.a1) or 2) == 4 \
                    and _drx \
                    and not self._coupe("V2_NO_ALU_DEREF_32"):
                xr = _drx
                xb = None
                if q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_LU,
                                 OperandKind.IMM_L, OperandKind.IMM_RAW) \
                        and not self._coupe("V2_NO_ALU_DEREF_32_IMM"):
                    self._emit(f"ld{TAB}{xr},{addr}")
                    self._emit(f"{_ALU_REG[q.op]}{TAB}{xr},"
                               f"0x{(q.a2.index or 0) & 0xFFFFFFFF:x}")
                    if q.re is not None and q.re.kind == OperandKind.TEMP \
                            and not self._coupe("V2_NO_ALU_DEREF_32_IMM_NOTE"):
                        self._loaded_base[xr] = q.re.raw
                        self._noter_tenu(xr, q.re.raw)
                    _xc = self._ptr_reg.get(q.re.raw) if q.re is not None else None
                    if _xc is not None and _xc != xr and _xc in self._XLOWS \
                            and not self._coupe("V2_NO_ALU_DEREF_32_CHAINE"):
                        if self._chaine_vivante_dans(_xc, q):
                            raise SelectError(f"ALU déréf 32 : X-reg de chaîne tenu : {q!r}")
                        self._emit(f"ld{TAB}{_xc},{xr}")
                        self._loaded_base[_xc] = q.re.raw
                    self._flags_reg = None
                    return
                if q.a2.kind in (OperandKind.TEMP, OperandKind.LOCAL):
                    xb = self._ptr_reg.get(q.a2.raw) or self._X_OF.get(self.reg(q.a2))
                if xb is None or xb == xr or xb in addr:
                    _ev = tuple(self._XLOWS[x] for x in re.findall(r"X[A-Z]{2}", addr)
                                if x in self._XLOWS) + (dr,)
                    _w = self._safe_scratch(evite=_ev, q=q)
                    xb = self._X_OF.get(_w, "XWA")
                    self._load_u32_into(xb, q.a2)
                self._emit(f"ld{TAB}{xr},{addr}")
                self._emit(f"{_ALU_REG[q.op]}{TAB}{xr},{xb}")
                if q.re is not None and q.re.kind == OperandKind.TEMP \
                        and not self._coupe("V2_NO_ALU_DEREF_32_IMM_NOTE"):
                    self._loaded_base[xr] = q.re.raw
                    self._noter_tenu(xr, q.re.raw)
                self._flags_reg = None
                return
            reg = self._BYTE_REG.get(dr, dr) if byte else dr
            b = self._mem_or_reg(q.a2, byte)
            if b == reg and not _genv("V2_NO_ALU_DEREF_MEME_REG"):
                if q.op != "-":
                    self._emit(f"{_ALU_REG[q.op]}{TAB}{reg},{addr}")
                else:
                    _ev = tuple(self._XLOWS[x] for x in
                                re.findall(r"X[A-Z]{2}", addr)
                                if x in self._XLOWS) + (dr,)
                    w = self._safe_scratch(evite=_ev, q=q)
                    w = self._BYTE_REG[w] if byte else w
                    self._emit(f"ld{TAB}{w},{addr}")
                    self._emit(f"sub{TAB}{w},{reg}")
                    self._emit(f"ld{TAB}{reg},{w}")
                self._flags_reg = reg if q.op != "-" else None
                return
            _vs = self._deref_value_size(q.a1) or 2
            _px = self._ptr_reg.get(q.re.raw) if q.re is not None else None
            if not byte and reg in self._X_OF.values() and _vs < 4 \
                    and _px in self._X_OF.values() and _px != reg \
                    and _px not in addr and _px not in str(b) \
                    and not self._coupe("V2_NO_DEREF_ETROIT_X"):
                reg = _px
            if not byte and reg in self._X_OF.values() and _vs < 4 \
                    and not self._coupe("V2_NO_DEREF_ETROIT_X"):
                lo = self._XLOW16[reg]
                ext = "exts" if self._signed_op(q.a1) else "extz"
                if _vs == 1:
                    self._emit(f"ld{TAB}{self._BYTE_REG[lo]},{addr}")
                    self._emit(f"{ext}{TAB}{lo}")
                else:
                    self._emit(f"ld{TAB}{lo},{addr}")
                self._emit(f"{ext}{TAB}{reg}")
                self._emit(f"{_ALU_REG[q.op]}{TAB}{reg},{b}")
                self._flags_reg = reg
                return
            self._emit(f"ld{TAB}{reg},{addr}")
            self._emit(f"{_ALU_REG[q.op]}{TAB}{reg},{b}")
            self._flags_reg = reg
            return
        _spille = q.re is not None and self.reg(q.re) is None \
            and q.re.raw in self._spill_off \
            and not self._coupe("V2_NO_DECALAGE_DEREF_SPILLE")
        if q.op in ("<<", ">>") and q.a1.kind == OperandKind.DEREF \
                and q.a1.base is not None and q.re is not None \
                and (self.reg(q.re) is not None or _spille) \
                and q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW,
                                  OperandKind.IMM_LU):
            dr = self.reg(q.re) if not _spille \
                else self._safe_scratch(evite=(), q=q)
            byte = self._operand_is_byte(q.a1)
            reg = self._BYTE_REG.get(dr, dr) if byte else dr
            _x32 = None
            if not byte and self._deref_value_size(q.a1) == 4 \
                    and (dr in self._X_OF or dr in self._XLOW16) \
                    and not self._coupe("V2_NO_DECALAGE_DEREF_32"):
                _x32 = dr if dr in self._XLOW16 else self._X_OF[dr]
                reg = _x32
            self._emit(f"ld{TAB}{reg},{self._deref_addr(q.a1.base)}")
            if _x32 is not None and q.re.kind == OperandKind.TEMP:
                self._ptr_reg[q.re.raw] = _x32
            n = q.a2.index & 0xFF
            if q.op == "<<":
                mnem = "sla"
            else:
                mnem = "sra" if self._signed_op(q.a1) else "srl"
            _nul = n == 0 and not self._coupe("V2_NO_DECALAGE_NUL_DEREF")
            if not _nul and n > 15 and not self._coupe("V2_NO_DECALAGE_DEREF_GRAND"):
                self._emit_shift_imm(mnem, n, reg)
            elif not _nul:
                self._emit(f"{mnem}{TAB}0x{n:x},{reg}")
            if _spille:
                _off = self._spill_off[q.re.raw] + self._arg_depth
                self._emit(f"ld{TAB}(XSP+0x{_off:x}),{reg}")
                self._flags_reg = None
                return
            self._flags_reg = None if _nul else reg
            return
        if q.op == "ADDR" and q.re is not None and q.re.raw in self._ptr_reg:
            if q.re.raw in getattr(self, "_static_addr_temps", {}):
                only_carg = True
                for bb in self.cfg.blocks:
                    for it in bb.items:
                        if isinstance(it, Quad):
                            for o in (it.a1, it.a2):
                                if o.kind == OperandKind.TEMP \
                                        and o.raw == q.re.raw \
                                        and not (it.op == "ADDR"
                                                  and it.re is not None
                                                  and it.re.raw == q.re.raw):
                                    only_carg = False
                                if o.kind == OperandKind.DEREF and o.base \
                                        and o.base.raw == q.re.raw:
                                    only_carg = False
                if only_carg:
                    return
            xreg = self._ptr_reg[q.re.raw]
            _pos_a = self._pos_of_item.get(id(q))
            if _pos_a is not None and xreg in self._XLOW16 \
                    and not self._coupe("V2_NO_ADDR_PREASSIGNE_HABITE"):
                _grp = {q.re.raw}
                _plus = False
                _encore = True
                while _encore:
                    _encore = False
                    for _bb in self.cfg.blocks:
                        for _it in _bb.items:
                            if isinstance(_it, Quad) and _it.op in ("+", "=") \
                                    and _it.re is not None \
                                    and _it.re.raw not in _grp \
                                    and self._ptr_reg.get(_it.re.raw) == xreg \
                                    and any(o is not None and o.kind == OperandKind.TEMP
                                            and o.raw in _grp for o in (_it.a1, _it.a2)):
                                _grp.add(_it.re.raw)
                                _plus = _plus or _it.op == "+"
                                _encore = True
                _ivs = [self.fl.intervals.get(v) for v in _grp]
                _ivs = [iv for iv in _ivs if iv is not None]

                def _occupe(x):
                    _b = self._banque_r16(self._XLOW16[x])
                    for v, r in self.alloc.mapping.items():
                        if v in _grp or r is None \
                                or self._banque_r16(self._XLOWS.get(r, r)) != _b:
                            continue
                        jv = self.fl.intervals.get(v)
                        if jv is not None and any(jv.start < iv.end and iv.start < jv.end
                                                  for iv in _ivs):
                            return True
                    for v, r in self._ptr_reg.items():
                        if v in _grp or r is None \
                                or self._banque_r16(self._XLOWS.get(r, r)) != _b:
                            continue
                        jv = self.fl.intervals.get(v)
                        if jv is not None and jv.end > _pos_a and any(
                                jv.start < iv.end and iv.start < jv.end for iv in _ivs):
                            return True
                    return False
                _loc = [v for v, r in self.alloc.mapping.items()
                        if v[:1] == "I" and v not in _grp and r is not None
                        and self._banque_r16(self._XLOWS.get(r, r))
                        == self._banque_r16(self._XLOW16[xreg])
                        and (jv := self.fl.intervals.get(v)) is not None
                        and jv.start <= _pos_a <= jv.end]
                if _loc and _ivs and _plus:
                    _lib = next((x for x in ("XBC", "XHL", "XWA", "XDE")
                                 if x != xreg and not _occupe(x)), None)
                    if _lib is None and _genv("V2_ADRESSE_LOCAL_INDEX"):
                        _lib = next((x for x in ("XIZ", "XIY", "XIX")
                                     if x != xreg and not _occupe(x)
                                     and self._ixyz_libre(self._XLOW16[x])), None)
                    if _lib is not None:
                        for v in _grp:
                            self._ptr_reg[v] = _lib
                        xreg = _lib
                    else:
                        _fin_g = max(iv.end for iv in _ivs)
                        if len(_loc) == 1 and not getattr(self, "_precopie_en_pile", None) \
                                and (_genv("V2_ADRESSE_LOCAL_PILE")
                                     or (self._gc_flag and not self._coupe(
                                         "V2_NO_ADRESSE_LOCAL_PILE_DERNIER"))) \
                                and self._trajet_sans_lecture(_loc[0], q, _fin_g):
                            self._emit(f"push{TAB}{xreg}")
                            self._arg_depth += 4
                            self._precopie_en_pile = (_loc[0], xreg, _fin_g, None)
                        else:
                            raise SelectError(
                                f"adresse pré-assignée sur le local {_loc[0]}: {q!r}")
            _alias = {q.re.raw}
            if not _genv("V2_NO_ADDR_ADD_VIA_COPIE"):
                _encore = True
                while _encore:
                    _encore = False
                    for bb in self.cfg.blocks:
                        for it in bb.items:
                            if isinstance(it, Quad) and it.op == "=" \
                                    and it.a1 is not None and it.a2 is not None \
                                    and it.a1.kind == OperandKind.TEMP \
                                    and it.a2.kind == OperandKind.TEMP \
                                    and it.a2.raw in _alias \
                                    and it.a1.raw not in _alias:
                                _alias.add(it.a1.raw)
                                _encore = True
            used_in_add = False
            for bb in self.cfg.blocks:
                for it in bb.items:
                    if isinstance(it, Quad) and it.op == "+" \
                            and ((it.a1.kind == OperandKind.TEMP
                                  and it.a1.raw in _alias)
                                 or (it.a2.kind == OperandKind.TEMP
                                     and it.a2.raw in _alias)):
                        used_in_add = True; break
                if used_in_add: break
            if not used_in_add:
                xreg = "XWA"
                _emplois = []
                for _bb in self.cfg.blocks:
                    for _it in _bb.items:
                        if _it is q:
                            continue
                        for _o in (getattr(_it, "a1", None),
                                   getattr(_it, "a2", None),
                                   getattr(_it, "arg", None),
                                   getattr(_it, "re", None)):
                            _b = _o
                            while _b is not None:
                                if _b.kind == OperandKind.TEMP \
                                        and _b.raw == q.re.raw:
                                    _emplois.append((_it, _o))
                                _b = _b.base
                if _emplois and all(
                        isinstance(_it, Quad) and _it.op == "="
                        and _o is _it.a2
                        and _it.a1.kind == OperandKind.RETREG
                        for _it, _o in _emplois):
                    xreg = "XHL"
                self._ptr_reg[q.re.raw] = xreg
                for bb in self.cfg.blocks:
                    for it in bb.items:
                        if isinstance(it, Quad) and it.op == "=" \
                                and it.a1.kind == OperandKind.TEMP \
                                and it.a2.kind == OperandKind.TEMP \
                                and it.a2.raw == q.re.raw \
                                and self._ptr_reg.get(it.a1.raw) is not None:
                            self._ptr_reg[it.a1.raw] = xreg
            _tenu = self._loaded_base.get(xreg)
            _mien = q.re.raw if q.re is not None else None
            if _tenu is not None and _tenu != _mien:
                _fait = False
                for _bb in self.cfg.blocks:
                    if _fait:
                        break
                    for _it in _bb.items:
                        _op = getattr(_it, "op", None)
                        if _op not in ("=", "+") or _it.a1 is None:
                            continue
                        _src = (_it.a2 if _op == "=" else _it.a1)
                        if _src is None or _src.kind != OperandKind.TEMP                                 or _src.raw != _tenu:
                            continue
                        if _op == "+" and (_it.a2 is None or _it.a2.kind not in (
                                OperandKind.IMM_U, OperandKind.IMM_LU,
                                OperandKind.IMM_RAW)):
                            continue
                        _dst = getattr(_it, "re", None)
                        if _dst is None or _dst.kind != OperandKind.TEMP:
                            continue
                        _dx = self._ptr_reg.get(_dst.raw)
                        _deja = (self._loaded_base.get(_dx) == _dst.raw
                                 and not _genv("V2_NO_PRECOPIE_DEJA"))
                        if not _deja and _dx \
                                and not _genv("V2_NO_PRECOPIE_RACINE"):
                            _lb = self._loaded_base.get(_dx)
                            _deja = _lb is not None and (
                                self._racine_ptr(_lb) == self._racine_ptr(_dst.raw))
                        _occ = self._loaded_base.get(_dx) if _dx else None
                        _pos_q = self._pos_of_item.get(id(q))
                        _iv_occ = self.fl.intervals.get(_occ) if _occ else None
                        _op_dans_dx = (
                            _occ is not None and _occ != _tenu
                            and _iv_occ is not None and _pos_q is not None
                            and _iv_occ.start <= _pos_q < _iv_occ.end
                            and not self._coupe("V2_NO_PRECOPIE_TENU_VIVANT"))
                        if _dx and _dx != xreg and not _deja \
                                and _dst.raw not in self._pre_copie \
                                and not self._coupe("V2_NO_PRECOPIE_LIBRE") \
                                and self._XLOW16.get(_dx) \
                                and (_op_dans_dx
                                     or self._r16_habite(self._XLOW16[_dx], q)):
                            _lib = next((x for x in ("XDE", "XBC", "XHL", "XWA",
                                                     "XIY", "XIZ", "XIX")
                                         if x not in (xreg, _dx)
                                         and not self._r16_habite(
                                             self._XLOW16[x], q)
                                         and (self._XLOW16[x] not in
                                              ("IX", "IY", "IZ")
                                              or self.fn.is_interrupt
                                              or self._XLOW16[x] in
                                              self.alloc.callee_saved_used)),
                                        None)
                            if _lib is not None:
                                self._emit(f"ld{TAB}{_lib},{xreg}")
                                self._ptr_reg[_tenu] = _lib
                                self._loaded_base[_lib] = _tenu
                                _fait = True
                                break
                            _off = self._spill_off.get(_tenu)
                            if _off is not None and _tenu not in getattr(
                                    self, "_frame_temp_off", {}):
                                self._emit(f"ld{TAB}(XSP+0x"
                                           f"{_off + self._arg_depth:x}),{xreg}")
                                self._ptr_reg.pop(_tenu, None)
                                _fait = True
                                break
                            if _op_dans_dx:
                                if getattr(self, "_precopie_en_pile", None):
                                    raise SelectError("pré-copie en pile déjà ouverte")
                                self._emit(f"push{TAB}{xreg}")
                                self._arg_depth += 4
                                self._precopie_en_pile = (_tenu, _dx, _iv_occ.end,
                                                          _occ)
                                self._pre_copie.add(_dst.raw)
                                _fait = True
                                break
                        if _dx and _dx != xreg and not _deja \
                                and _dst.raw not in self._pre_copie:
                            self._emit(f"ld{TAB}{_dx},{xreg}")
                            self._loaded_base[_dx] = _tenu
                            self._pre_copie.add(_dst.raw)
                        _fait = True
                        break
            if _tenu is not None and _tenu != _mien \
                    and self._ptr_reg.get(_tenu) == xreg:
                _besoin = False
                for _bb in self.cfg.blocks:
                    for _it in _bb.items:
                        if getattr(_it, "op", None) != "+" \
                                or getattr(_it, "re", None) is None \
                                or _it.a1 is None or _it.a2 is None:
                            continue
                        _paire = {o.raw for o in (_it.a1, _it.a2)
                                  if o.kind == OperandKind.TEMP}
                        if _paire == {_mien, _tenu}:
                            _besoin = True
                            break
                    if _besoin:
                        break
                if _besoin:
                    _lo = self._safe_scratch(
                        evite=(self._XLOW16.get(xreg, "WA"),
                               self._XLOWS.get(xreg, "")), q=q)
                    _neuf = self._X_OF.get(_lo)
                    if _neuf and _neuf != xreg:
                        self._emit(f"ld{TAB}{_neuf},{xreg}")
                        self._ptr_reg[_tenu] = _neuf
                        self._loaded_base[_neuf] = _tenu
            self._abriter_base_vivante(xreg, q)
            mnem = "ld" if used_in_add else "lda"
            if q.a1.name is None and q.a1.kind == OperandKind.DEREF \
                    and q.a1.base is not None:
                self._load_u32_into(xreg, q.a1.base)
            else:
                self._emit(f"{mnem}{TAB}{xreg},{q.a1.name}")
            if q.re is not None and q.re.kind == OperandKind.TEMP:
                self._loaded_base[xreg] = q.re.raw
            return
        if q.op == "=" and q.a1.kind == OperandKind.DEREF and q.a1.base \
                and q.a2.kind == OperandKind.DEREF and q.a2.base:
            sz = (self._deref_value_size(q.a1)
                  or self._deref_value_size(q.a2)
                  or self._type_size(self._op_type(q.re)) or 2)
            bases = tuple(
                self._XLOWS.get(self._ptr_reg.get(o.base.raw, ""), "")
                for o in (q.a1, q.a2))
            if not _genv("V2_NO_SCRATCH_HORS_INDEX"):
                _ia = getattr(self, "_indexed_addr", {})
                for o in (q.a1, q.a2):
                    _ent = _ia.get(o.base.raw) if o.base is not None else None
                    _ir = _ent[1] if _ent else None
                    if _ent and _ent[0] and not self._coupe("V2_NO_BASE_S_LIBRE"):
                        bases += (self._XLOWS.get(_ent[0], _ent[0]),)
                    if _ir:
                        _x = self._SUB_TO_X.get(_ir) or self._X_OF.get(_ir) \
                            or (_ir if _ir.startswith("X") else None)
                        bases += (self._XLOWS.get(_x, _ir) if _x else _ir,)
            w = self._safe_scratch(evite=bases, q=q)
            _xsrc = self._ptr_reg.get(q.a2.base.raw)
            _wsrc = self._XLOWS.get(_xsrc or "", "")
            _idx = getattr(self, "_indexed_addr", ())
            _xdst = self._ptr_reg.get(q.a1.base.raw)
            _octet_hors_ixyz = (
                not self._coupe("V2_NO_COPIE_OCTET_HORS_IXYZ")
                and (self._deref_value_size(q.a1)
                     or self._deref_value_size(q.a2)) == 1
                and _wsrc in ("IX", "IY", "IZ"))
            if _octet_hors_ixyz:
                _xsrc = None
            elif _wsrc and _wsrc != w and _xsrc != _xdst \
                    and q.a2.base.raw not in _idx \
                    and q.a1.base.raw not in _idx \
                    and not self._scratch_hosts_live_vreg(_wsrc, q):
                w = _wsrc
            else:
                _xsrc = None
            if sz > 4:
                _dst_idx = (q.a1.base is not None
                            and q.a1.base.raw in self._indexed_addr)
                _src_idx = (q.a2.base is not None
                            and q.a2.base.raw in self._indexed_addr)
                if _dst_idx and not _src_idx:
                    try:
                        self._emit_bloc_copie_dst_dabord(q, sz)
                        return
                    except SelectError:
                        pass
                self._emit_bloc_copie(
                    self._deref_addr(q.a1.base).strip("()"),
                    self._deref_addr(q.a2.base).strip("()"), sz, q)
                return
            spill_x = None
            if self._scratch_hosts_live_vreg(w, q):
                spill_x = self._X_OF.get(w, "X" + w)
                self._emit(f"push{TAB}{spill_x}")
            if sz >= 4:
                r = self._X_OF.get(w, "X" + w)
            elif sz >= 2:
                r = w
            else:
                r = self._BYTE_REG[w]
            _ssz = self._deref_value_size(q.a2) or sz
            if _ssz < sz and sz <= 4 and w in self._BYTE_REG \
                    and not self._coupe("V2_NO_COPIE_MEM_ELARGIE"):
                _ext = "exts" if self._signed_op(q.a2) else "extz"
                if _ssz == 1:
                    self._emit(f"ld{TAB}{self._BYTE_REG[w]},{self._deref_addr(q.a2.base)}")
                    self._emit(f"{_ext}{TAB}{w}")
                else:
                    self._emit(f"ld{TAB}{w},{self._deref_addr(q.a2.base)}")
                if sz == 4:
                    self._emit(f"{_ext}{TAB}{r}")
            else:
                self._emit(f"ld{TAB}{r},{self._deref_addr(q.a2.base)}")
            self._emit(f"ld{TAB}{self._deref_addr(q.a1.base)},{r}")
            if _xsrc is not None:
                self._loaded_base.pop(_xsrc, None)
            _rr = self.reg(q.re) if q.re is not None else None
            if _octet_hors_ixyz and _rr is not None \
                    and self._resultat_mort_apres(q):
                _rr = None
            if _rr in self._X_OF and r in self._XLOW16 \
                    and self._type_size(self._op_type(q.re)) == 4 \
                    and not self._coupe("V2_NO_COPIE_MEM_RE_X"):
                _rr = self._X_OF[_rr]
            if _rr is not None and _rr != r:
                self._ld_ajuste(_rr, r, False)
            if spill_x is not None:
                self._emit(f"pop{TAB}{spill_x}")
            self._flags_reg = None
            return
        if q.op == "=" and q.a2.kind == OperandKind.DEREF and q.a2.base \
                and q.a1.kind == OperandKind.TEMP \
                and q.a1.raw in self._ptr_reg:
            xreg = self._ptr_reg[q.a1.raw]
            addr = self._deref_addr(q.a2.base)
            pt = self._op_type(q.a2.base)
            pointee = self.mod.ptr_types.get(
                pt, pt - 16 if pt and 17 <= pt <= 25 else pt)
            src_sz = self._type_size(self._resolve_type(pointee)) or 2
            if src_sz >= 4:
                self._emit(f"ld{TAB}{xreg},{addr}")
            else:
                lo = self._XLOW16.get(xreg, "WA")
                signed = self._resolve_type(pointee) in _SIGNED_TYPES
                ext = "exts" if signed else "extz"
                b = self._BYTE_REG.get(lo) if src_sz <= 1 else None
                if b is not None:
                    self._emit_byte_load(b, addr)
                    self._emit(f"{ext}{TAB}{lo}")
                else:
                    self._emit(f"ld{TAB}{lo},{addr}")
                self._emit(f"{ext}{TAB}{xreg}")
            self._loaded_base[xreg] = q.a1.raw
            if q.a1.raw in self._spill_off \
                    and not self._coupe("V2_NO_CHARGE_CHAINE_CASE"):
                _off = self._spill_off[q.a1.raw] + self._arg_depth
                _w = xreg if self._spill_slot_size(q.a1.raw) >= 4 \
                    else self._XLOW16.get(xreg, xreg)
                self._emit(f"ld{TAB}(XSP+0x{_off:x}),{_w}")
            self._flags_reg = None
            return
        if q.op == "=" and q.a2.kind == OperandKind.DEREF and q.a2.base:
            if q.a1.kind == OperandKind.TEMP and q.a1.raw not in self._used:
                return
            addr = self._deref_addr(q.a2.base)
            valtype = self._op_type(q.re) if q.re is not None else None
            sz = self._type_size(valtype) or 2
            dst = q.a1
            if dst.kind == OperandKind.RETREG:
                dstreg = "XHL" if sz >= 4 else ("HL" if sz >= 2 else "L")
            elif sz >= 4 and dst.kind == OperandKind.TEMP \
                    and dst.raw not in self._ptr_reg:
                _r16 = self.reg(dst)
                dstreg = self._X_OF.get(_r16, "XHL") if _r16 else "XHL"
                if _r16 in self._XLOW16 \
                        and not self._coupe("V2_NO_DEREF32_DST_FORME_X"):
                    dstreg = _r16
            else:
                dstreg = self.reg(dst) or ("HL" if sz >= 2 else "L")
            dst_spilled = (dst.kind in (OperandKind.TEMP, OperandKind.LOCAL)
                           and self.reg(dst) is None
                           and dst.raw in self._spill_off)
            _abri_hl = None
            _param_pile = (dst.kind == OperandKind.PARAM and self.reg(dst) is None
                           and dst.raw not in (self._a_param, self._c_param, self._e_param)
                           and dst.raw not in self.alloc.promoted_params
                           and not self._coupe("V2_NO_PARAM_ECRIT_PILE")
                           and not self._coupe("V2_NO_PARAM_PILE_SCRATCH"))
            if dst_spilled or _param_pile:
                dstreg = "XHL" if sz >= 4 else ("HL" if sz >= 2 else "A")
                if sz >= 2 and not self._coupe("V2_NO_SPILL_SCRATCH_LIBRE"):
                    _b = q.a2.base.raw
                    _ad = {self._banque_r16(r) for r in
                           [self._ptr_reg.get(_b)]
                           + list(self._indexed_addr.get(_b) or ()) if r}
                    _w = next((w for w in ("HL", "WA", "BC", "DE")
                               if w not in _ad
                               and not self._r16_habite(w, q)), None)
                    if _w is not None:
                        dstreg = self._X_OF[_w] if sz >= 4 else _w
                    elif self._r16_habite("HL", q) \
                            and not self._coupe("V2_NO_SPILL_ABRI_HL"):
                        _abri_hl = "XHL" if sz >= 4 else "HL"
                elif sz == 1 and self._r16_habite("WA", q) \
                        and not self._coupe("V2_NO_SPILL_OCTET_HORS_A"):
                    _b = q.a2.base.raw
                    _ad = {self._banque_r16(r) for r in
                           [self._ptr_reg.get(_b)]
                           + list(self._indexed_addr.get(_b) or ()) if r}
                    _w = next((w for w in ("BC", "DE", "HL")
                               if w not in _ad
                               and not self._r16_habite(w, q)), None)
                    if _w is not None:
                        dstreg = self._BYTE_REG[_w]
                    else:
                        _abri_hl = "WA"
            dst_sym = (dst.kind == OperandKind.SYMBOL and dst.name is not None)
            if dst_sym:
                dstreg = "XWA" if sz >= 4 else ("WA" if sz >= 2 else "A")
            _pt = self._op_type(q.a2.base)
            _pointee = self.mod.ptr_types.get(
                _pt, _pt - 16 if _pt and 17 <= _pt <= 25 else _pt)
            _src_sz = self._type_size(self._resolve_type(_pointee)) or sz
            _signed = self._resolve_type(_pointee) in (2, 4, 6, 8)
            _ext = "exts" if _signed else "extz"
            if _abri_hl is not None:
                if "XSP" in str(addr):
                    _abri_hl = None
                else:
                    self._emit(f"push{TAB}{_abri_hl}")
                    self._arg_depth += 4 if _abri_hl == "XHL" else 2
            _bf = self._champ_de_bits(q.a2)
            if _bf is not None:
                _pos, _masque, _bits, _sg = _bf
                _largeur = _masque.bit_length() - _pos
                if _bits <= 8:
                    _rt = (dstreg if dstreg in self._BYTE_REG.values()
                           else self._octet_de(dstreg))
                else:
                    _rt = dstreg
                    if _rt in self._BYTE_REG.values():
                        _rt = next((r for r, b in self._BYTE_REG.items()
                                    if b == _rt and not r.startswith("Q")), None)
                    elif _rt in self._XLOW16:
                        _rt = self._XLOW16[_rt]
                if _rt is None:
                    raise SelectError(f"champ de bits : pas de registre {dstreg}")
                self._emit(f"ld{TAB}{_rt},{addr}")
                if _pos + _largeur != _bits:
                    self._emit(f"and{TAB}{_rt},0x{_masque:x}")
                if _pos:
                    self._emit(f"{'sra' if _sg else 'srl'}"
                               f"{TAB}0x{_pos:x},{_rt}")
                if dstreg.startswith("X") and _rt != dstreg:
                    self._emit(f"{'exts' if _sg else 'extz'}{TAB}{dstreg}")
                if dst_spilled:
                    self._emit(f"ld{TAB}{self._mem_or_reg(dst, sz <= 1)},{dstreg}")
                if _abri_hl is not None:
                    self._arg_depth -= 4 if _abri_hl == "XHL" else 2
                    self._emit(f"pop{TAB}{_abri_hl}")
                if dst_sym:
                    self._emit(f"ld{TAB}({dst.name}),{dstreg}")
                self._flags_reg = None
                return
            if sz == 1 and _src_sz == 1 and dstreg in self._BYTE_REG \
                    and dstreg in ("WA", "BC", "DE", "HL") \
                    and not self._coupe("V2_NO_DEST_OCTET_R16"):
                self._emit_byte_load(self._BYTE_REG[dstreg], addr)
            elif (self._operand_is_byte(q.a2) or _src_sz == 1) and sz >= 2 \
                    and dstreg in self._BYTE_REG:
                self._emit_byte_load(self._BYTE_REG[dstreg], addr)
                self._emit(f"{_ext}{TAB}{dstreg}")
            elif _src_sz == 1 and sz >= 4 and dstreg.startswith("X") \
                    and dstreg in self._XLOW16 \
                    and self._XLOW16[dstreg] in self._BYTE_REG:
                _lo16 = self._XLOW16[dstreg]
                self._emit_byte_load(self._BYTE_REG[_lo16], addr)
                self._emit(f"{_ext}{TAB}{_lo16}")
                self._emit(f"{_ext}{TAB}{dstreg}")
            elif _src_sz == 2 and sz >= 4 and dstreg.startswith("X"):
                self._emit(f"ld{TAB}{self._XLOW16[dstreg]},{addr}")
                self._emit(f"{_ext}{TAB}{dstreg}")
            else:
                self._emit(f"ld{TAB}{dstreg},{addr}")
            if dstreg.startswith("X") and dst.kind == OperandKind.TEMP \
                    and _abri_hl is None \
                    and not (dst_spilled
                             and not self._coupe("V2_NO_DEREF_SPILL_SANS_CHAINE")):
                self._ptr_reg.setdefault(dst.raw, dstreg)
            if dst_spilled:
                self._emit(f"ld{TAB}{self._mem_or_reg(dst, sz <= 1)},{dstreg}")

            def _ranger_param():
                _po = self.param_off.get(dst.index, 4) + self._arg_depth
                _rp = (self._BYTE_REG.get(dstreg, dstreg) if sz <= 1
                       else self._XLOW16.get(dstreg, dstreg) if sz == 2
                       else self._X_OF.get(dstreg, dstreg))
                self._emit(f"ld{TAB}(XSP+0x{_po:x}),{_rp}")
            _param_range = False
            if _param_pile and _abri_hl is not None:
                _ranger_param()
                _param_range = True
            if _abri_hl is not None:
                self._arg_depth -= 4 if _abri_hl == "XHL" else 2
                self._emit(f"pop{TAB}{_abri_hl}")
            if dst_sym:
                self._emit(f"ld{TAB}({dst.name}),{dstreg}")
            if dst.kind == OperandKind.PARAM \
                    and dst.raw not in (self._a_param, self._c_param, self._e_param) \
                    and dst.raw not in self.alloc.promoted_params \
                    and not dst_spilled and not _param_range \
                    and not self._coupe("V2_NO_PARAM_ECRIT_PILE"):
                _ranger_param()
            self._flags_reg = None
            return
        if q.op == "=" and q.a1.kind == OperandKind.DEREF and q.a1.base:
            addr = self._deref_addr(q.a1.base)
            if "None" in addr and q.a1.base.raw in self._spill_off \
                    and self._spill_slot_size(q.a1.base.raw) >= 4 \
                    and not self._coupe("V2_NO_STORE_BASE_SPILLEE"):
                _rv = self.reg(q.a2) if q.a2.kind in (OperandKind.TEMP,
                                                      OperandKind.LOCAL) else None
                _bv = self._banque_r16(_rv) if _rv else None
                _xs = next((x for x in ("XHL", "XDE", "XBC", "XWA", "XIX", "XIY")
                            if self._XLOWS[x] != _bv
                            and not self._r16_habite(self._XLOWS[x], q)
                            and (x not in ("XIX", "XIY")
                                 or self._ixyz_libre(self._XLOWS[x]))), None)
                if _xs is not None:
                    _o = self._spill_off[q.a1.base.raw] + self._arg_depth
                    self._emit(f"ld{TAB}{_xs},(XSP+0x{_o:x})")
                    self._loaded_base.pop(_xs, None)
                    addr = f"({_xs})"
            _bf = self._champ_de_bits(q.a1)
            if _bf is not None and (_bf[1].bit_length() - _bf[0]) == _bf[2]:
                _bf = None
            if _bf is not None and q.a2.kind in (
                    OperandKind.IMM_U, OperandKind.IMM_LU,
                    OperandKind.IMM_L, OperandKind.IMM_RAW):
                _pos, _masque, _bits, _sg = _bf
                _largeur = _masque.bit_length() - _pos
                _plein = (1 << _largeur) - 1
                _v = (q.a2.index or 0) & _plein
                _tous = (1 << _bits) - 1
                _suf = "b" if _bits <= 8 else "w"
                if _v == 0:
                    self._emit(f"and{_suf}{TAB}{addr},"
                               f"0x{(~_masque) & _tous:x}")
                elif _v == _plein:
                    self._emit(f"or{_suf}{TAB}{addr},0x{_masque:x}")
                else:
                    _r = "A" if _bits <= 8 else "WA"
                    _ev = ["WA"]
                    for _nom in ("WA", "BC", "DE", "HL", "IX", "IY",
                                 "IZ", "XWA", "XBC", "XDE", "XHL",
                                 "XIX", "XIY", "XIZ"):
                        if _nom in addr:
                            _ev.append(self._XLOWS.get(_nom, _nom))
                    if "WA" in _ev[1:]:
                        _alt = self._safe_scratch(evite=tuple(_ev), q=q)
                        if _alt in _ev[1:] or _alt in addr:
                            raise SelectError(
                                "champ de bits : le conteneur n'a pas de "
                                "registre hors de l'adresse")
                        _r = (self._BYTE_REG[_alt] if _bits <= 8
                              else _alt)
                    _decale = _v << _pos
                    self._emit(f"ld{TAB}{_r},{addr}")
                    self._emit(f"and{TAB}{_r},0x{(~_masque) & _tous:x}")
                    if _decale and (_decale & (_decale - 1)) == 0:
                        self._emit(f"set{TAB}0x{_decale.bit_length() - 1:x},{_r}")
                    else:
                        self._emit(f"or{TAB}{_r},0x{_decale:x}")
                    self._emit(f"ld{TAB}{addr},{_r}")
                self._flags_reg = None
                return
            if _bf is not None and q.a2.kind in (
                    OperandKind.TEMP, OperandKind.LOCAL,
                    OperandKind.PARAM, OperandKind.SYMBOL):
                _pos, _masque, _bits, _sg = _bf
                _largeur = _masque.bit_length() - _pos
                _plein = (1 << _largeur) - 1
                _tous = (1 << _bits) - 1
                _r = "A" if _bits <= 8 else "WA"
                _evite = ["WA" if _r == "A" else _r]
                for _nom in ("WA", "BC", "DE", "HL", "IX", "IY", "IZ",
                             "XWA", "XBC", "XDE", "XHL", "XIX", "XIY", "XIZ"):
                    if _nom in addr:
                        _evite.append(self._XLOWS.get(_nom, _nom))
                _sauve16 = self._safe_scratch(evite=tuple(_evite), q=q)
                if _sauve16 in _evite or _sauve16 in addr:
                    raise SelectError(
                        "champ de bits : pas de scratch libre pour la valeur")
                _sauve = (self._BYTE_REG[_sauve16] if _bits <= 8
                          else _sauve16)
                _val_sz = self._type_size(self._op_type(q.a2)) or 1
                if _bits <= 8:
                    self._load_src_into("A", q.a2)
                    if _largeur != _bits:
                        self._emit(f"and{TAB}A,0x{_plein:x}")
                    if _pos:
                        self._emit(f"sll{TAB}0x{_pos:x},A")
                    self._emit(f"ld{TAB}{_sauve},A")
                else:
                    if _val_sz >= 2:
                        self._load_src_into(_sauve16, q.a2)
                    else:
                        self._load_src_into("A", q.a2)
                        self._emit(f"extz{TAB}WA")
                        self._emit(f"ld{TAB}{_sauve16},WA")
                    if _largeur == 8 and _sauve16 in self._BYTE_HI_REG:
                        self._emit(f"ld{TAB}{self._BYTE_HI_REG[_sauve16]},0x0")
                    elif _largeur != _bits:
                        self._emit(f"and{TAB}{_sauve16},0x{_plein:x}")
                    if _pos:
                        self._emit(f"sll{TAB}0x{_pos:x},{_sauve16}")
                self._emit(f"ld{TAB}{_r},{addr}")
                self._emit(f"and{TAB}{_r},0x{(~_masque) & _tous:x}")
                self._emit(f"or{TAB}{_r},{_sauve}")
                self._emit(f"ld{TAB}{addr},{_r}")
                self._flags_reg = None
                return
            sz = self._deref_value_size(q.a1) \
                or self._type_size(self._op_type(q.re)) \
                or self._type_size(self._op_type(q.a2)) or 2
            if q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_LU,
                             OperandKind.IMM_RAW):
                byte = self._operand_is_byte(q.a1) or sz == 1
                bw = 1 if byte else (sz if sz in (2, 4) else 2)
                if bw <= 2:
                    mnem = "ldb" if bw == 1 else "ldw"
                    v = q.a2.index & (0xFF if bw == 1 else 0xFFFF)
                    self._emit(f"{mnem}{TAB}{addr},0x{v:x}")
                    self._flags_reg = None
                    return
            _val16 = "WA"
            _chaine_wa = (not _genv("V2_NO_STORE_HORS_CHAINE_WA")
                          and self._scratch_hors_chaine_xwa(q, False) != "WA")
            if re.search(r"\bX?WA\b", addr) or _chaine_wa:
                _evite = tuple(self._XLOWS.get(t, t)
                               for t in re.findall(r"X?(?:WA|BC|DE|HL)", addr))
                _val16 = self._safe_scratch(evite=_evite + ("WA",), q=q)
            valreg = (f"X{_val16}" if sz >= 4
                      else (_val16 if sz >= 2 else self._BYTE_REG[_val16]))
            src_r = (self.reg(q.a2)
                     if q.a2.kind in (OperandKind.TEMP, OperandKind.LOCAL)
                     else None)
            if sz == 2 and src_r in ("IX", "IY", "IZ") \
                    and (self._type_size(self._op_type(q.a2)) or 2) == 2 \
                    and not self._coupe("V2_NO_STORE_DEPUIS_IXYZ"):
                self._emit(f"ld{TAB}{addr},{src_r}")
                self._flags_reg = None
                return
            if sz == 2 and src_r in ("HL", "WA", "BC", "DE"):
                if (self._type_size(self._op_type(q.a2)) or 2) == 1 \
                        and not self._coupe("V2_NO_STORE_OCTET_ELARGI"):
                    _ext = "exts" if self._signed_op(q.a2) else "extz"
                    self._emit(f"{_ext}{TAB}{src_r}")
                self._emit(f"ld{TAB}{addr},{src_r}")
                self._flags_reg = None
                return
            _sauve = None
            if _val16 != "WA" and "XSP" not in addr                     and self._scratch_vivant(_val16, q):
                _sauve = valreg if valreg.startswith("X") else _val16
                _prof = 4 if valreg.startswith("X") else 2
                self._emit(f"push{TAB}{_sauve}")
                self._arg_depth += _prof
            if valreg.startswith("X"):
                self._load_u32_into(valreg, q.a2)
            else:
                self._load_src_into(valreg, q.a2)
            self._emit(f"ld{TAB}{addr},{valreg}")
            if _sauve is not None:
                self._arg_depth -= _prof
                self._emit(f"pop{TAB}{_sauve}")
            self._flags_reg = None
            return
        if q.op == "=" and q.a1.kind == OperandKind.TEMP \
                and self._is_u32(q.a1) and not self._is_u32(q.a2):
            xreg = self._ptr_reg[q.a1.raw]
            if q.a2.kind == OperandKind.TEMP \
                    and self._racine_ptr(self._loaded_base.get(xreg)) \
                    == self._racine_ptr(q.a2.raw):
                self._loaded_base[xreg] = q.a1.raw
                self._flags_reg = None
                return
            if q.a2.kind in (OperandKind.IMM_LU, OperandKind.IMM_L) \
                    and not _genv("V2_NO_CONST_LONGUE_U32"):
                self._emit(f"ld{TAB}{xreg},0x{q.a2.index & 0xFFFFFFFF:x}",
                           comment=str(q.a2.index))
                self._loaded_base[xreg] = q.a1.raw
                if q.a1.kind == OperandKind.TEMP and q.a1.raw in self._spill_off \
                        and not self._coupe("V2_NO_CONST_LONGUE_CASE"):
                    _off = self._spill_off[q.a1.raw] + self._arg_depth
                    _s = xreg if self._spill_slot_size(q.a1.raw) >= 4 \
                        else self._XLOW16.get(xreg, xreg)
                    self._emit(f"ld{TAB}(XSP+0x{_off:x}),{_s}")
                if not self._coupe("V2_NO_COPIE_CHAINE_JOINTURE"):
                    self.__dict__.setdefault("_defs_xreg", {}).setdefault(
                        q.a1.raw, []).append(xreg)
                self._flags_reg = None
                return
            if q.a2.kind == OperandKind.TEMP \
                    and not _genv("V2_NO_DEF_PTR_JOINTURE") \
                    and self._defs_toutes_dans(q.a2.raw, xreg):
                signed = self._op_type(q.a2) in (2, 4, 6, 8)
                self._emit(f"{'exts' if signed else 'extz'}{TAB}{xreg}")
                self._loaded_base[xreg] = q.a1.raw
                self._flags_reg = None
                return
            lo = self._XLOW16.get(xreg, "WA")
            if getattr(self, "_masque_prec", None) == (lo, q.a2.raw) \
                    and not _genv("V2_NO_MASQUE_PTR_RELU"):
                signed = self._op_type(q.a2) in (2, 4, 6, 8)
                self._emit(f"{'exts' if signed else 'extz'}{TAB}{xreg}")
                self._loaded_base[xreg] = q.a1.raw
                self._flags_reg = None
                return
            self._load_src_into(lo, q.a2)
            signed = self._op_type(q.a2) in (2, 4, 6, 8)
            if (self._is_byte(q.a2) or self._operand_is_byte(q.a2)) \
                    and not _genv("V2_NO_ELARGI_OCTET_MOT"):
                self._emit(f"{'exts' if signed else 'extz'}{TAB}{lo}")
            self._emit(f"{'exts' if signed else 'extz'}{TAB}{xreg}")
            self._loaded_base[xreg] = q.a1.raw
            self._flags_reg = None
            return
        if q.op == "=" and q.a1.kind == OperandKind.TEMP:
            _xl = self._base_locale_directe(q)
            if _xl is not None:
                self._ptr_reg[q.a1.raw] = _xl
                self._ptr_offset[q.a1.raw] = 0
                return
            xreg = self._ptr_reg[q.a1.raw]
            _elargie = (q.a2.kind == OperandKind.TEMP
                        and self._ptr_reg.get(q.a2.raw) == xreg
                        and self._loaded_base.get(xreg) != q.a2.raw
                        and (self._type_size(self._op_type(q.a2)) or 2)
                        < (self._type_size(self._op_type(q.a1)) or 2)
                        and not _genv("V2_NO_COPIE_ELARGIE_REELLE"))
            if q.a2.kind == OperandKind.TEMP \
                    and self._ptr_reg.get(q.a2.raw) == xreg and not _elargie:
                self._ptr_offset[q.a1.raw] = self._ptr_offset.get(q.a2.raw, 0)
                if self._loaded_base.get(xreg) == q.a2.raw:
                    self._loaded_base[xreg] = q.a1.raw
                if self._x_prouve(q.a2) == xreg \
                        and not self._coupe("V2_NO_PREUVE_COPIE_CHAINE"):
                    self._noter_tenu(xreg, q.a1.raw)
                if q.a1.raw in self._spill_off:
                    off = self._spill_off[q.a1.raw] + self._arg_depth
                    _src = xreg
                    if self._spill_slot_size(q.a1.raw) < 4 \
                            and not _genv("V2_NO_SLOT_LARGEUR"):
                        _src = self._XLOW16.get(xreg, xreg)
                    self._emit(f"ld{TAB}(XSP+0x{off:x}),{_src}")
                return
            if self._copie_vers_champ(q):
                return
            _n0 = len(self.out)
            if not self._coupe("V2_NO_ABRI_BASE_CHARGE_PTR"):
                self._abriter_base_vivante(xreg, q)
                _n0 = len(self.out)
            self._load_u32_into(xreg, q.a2)
            self.__dict__.setdefault("_defs_xreg", {}).setdefault(
                q.a1.raw, []).append(xreg)
            if _elargie:
                _ext = "exts" if self._signed_op(q.a2) else "extz"
                _ssz = self._type_size(self._op_type(q.a2)) or 2
                if len(self.out) == _n0 and q.a2.raw in self._spill_off \
                        and xreg in self._XLOWS and _ssz in (1, 2) \
                        and not self._coupe("V2_NO_ELARGIE_SPILLEE"):
                    _lo = self._XLOWS[xreg]
                    _dst = self._BYTE_REG[_lo] if _ssz == 1 else _lo
                    _off = self._spill_off[q.a2.raw] + self._arg_depth
                    if _ssz == 1:
                        self._emit_byte_load(_dst, f"(XSP+0x{_off:x})")
                    else:
                        self._emit(f"ld{TAB}{_dst},(XSP+0x{_off:x})")
                if (self._type_size(self._op_type(q.a2)) or 2) == 1 \
                        and xreg in self._XLOWS:
                    self._emit(f"{_ext}{TAB}{self._XLOWS[xreg]}")
                self._emit(f"{_ext}{TAB}{xreg}")
            self._loaded_base[xreg] = q.a1.raw
            if q.a1.raw in self._spill_off:
                off = self._spill_off[q.a1.raw] + self._arg_depth
                _src = xreg
                if self._spill_slot_size(q.a1.raw) < 4 \
                        and not _genv("V2_NO_SLOT_LARGEUR"):
                    _src = self._XLOW16.get(xreg, xreg)
                self._emit(f"ld{TAB}(XSP+0x{off:x}),{_src}")
            return
        if q.op == "*" and q.re is not None and q.re.kind == OperandKind.TEMP \
                and q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_LU,
                                  OperandKind.IMM_RAW):
            if q.re.raw not in self._ptr_reg:
                _rd = self.reg(q.re)
                _n = q.a2.index or 0
                _case = None
                if _rd is None and q.re.raw in self._spill_off:
                    _rd = "WA"
                    _case = self._mem_or_reg(q.re, self._is_byte(q.re))
                if _rd is not None and q.a1.kind == OperandKind.DEREF \
                        and q.a1.base is not None \
                        and _n > 0 and (_n & (_n - 1)) == 0:
                    _byte = self._is_byte(q.re)
                    _tg = self._BYTE_REG.get(_rd, _rd) if _byte else _rd
                    self._emit(f"ld{TAB}{_tg},{self._deref_addr(q.a1.base)}")
                    if _n > 1 or self._coupe("V2_NO_ECHELLE_UN"):
                        self._emit(f"sll{TAB}0x{_n.bit_length() - 1:x},{_tg}")
                    if _case is not None:
                        self._emit(f"ld{TAB}{_case},{_tg}")
                    self._flags_reg = None
                    return
                if self._emit_muldiv_memoire(q):
                    return
            xreg = self._ptr_reg[q.re.raw]
            if not self._coupe("V2_NO_ECHELLE_HORS_RESIDENT") \
                    and self._resident_alloc(self._XLOW16.get(xreg, "WA"), q):
                _lib = self._xreg_libre_chaine(xreg, q)
                if _lib is None:
                    raise SelectError(f"échelle : X-reg habité, aucun libre: {q!r}")
                self._ptr_reg[q.re.raw] = _lib
                xreg = _lib
            lo = self._XLOW16.get(xreg, "WA")
            n = q.a2.index
            a1_r = self.reg(q.a1) if q.a1.kind == OperandKind.TEMP else None
            already_zext = (getattr(self, '_zero_extended_xregs', {})
                            .get(q.a1.raw) == xreg)
            src_sz = self._type_size(self._op_type(q.a1)) or 2
            in_low_r16 = (a1_r is not None and a1_r != xreg
                          and self._XLOW16.get(xreg) == a1_r
                          and q.a1.raw not in self._ptr_reg
                          and src_sz <= 2)
            needs_ext = in_low_r16 and not already_zext
            do_32bit_shift = in_low_r16 or already_zext
            if src_sz <= 2 and not already_zext:
                needs_ext = True
                do_32bit_shift = True
            if src_sz >= 4:
                needs_ext = False
                do_32bit_shift = True
            a1_x = self._ptr_reg.get(q.a1.raw)
            if a1_x and a1_x.startswith("X") and a1_x != xreg:
                self._emit(f"ld{TAB}{xreg},{a1_x}")
                needs_ext = False
                do_32bit_shift = True
            elif a1_x == xreg \
                    and self._racine_ptr(self._loaded_base.get(xreg)) \
                    != self._racine_ptr(q.a1.raw) \
                    and a1_r is not None \
                    and a1_r != self._XLOW16.get(xreg):
                if a1_r in self._XLOW16:
                    self._emit(f"ld{TAB}{xreg},{a1_r}")
                else:
                    _lo = self._XLOW16.get(xreg, "WA")
                    self._emit(f"ld{TAB}{_lo},{a1_r}")
                    signed = self._signed_op(q.a1)
                    self._emit(f"{'exts' if signed else 'extz'}{TAB}{xreg}")
                self._loaded_base[xreg] = q.a1.raw
                needs_ext = False
                do_32bit_shift = True
            elif a1_x != xreg and a1_r != self._XLOW16.get(xreg):
                self._load_u32_into(xreg, q.a1)
                needs_ext = False
                do_32bit_shift = True
            if n == 2:
                if needs_ext:
                    signed = self._signed_op(q.a1)
                    self._etendre_depuis_octet(q.a1, xreg, signed, a1_r)
                    self._emit(f"{'exts' if signed else 'extz'}{TAB}{xreg}")
                self._emit(f"add{TAB}{xreg},{xreg}")
                if q.re is not None and q.re.kind == OperandKind.TEMP:
                    self._loaded_base[xreg] = q.re.raw
            elif n == 1 and not self._coupe("V2_NO_ECHELLE_UN"):
                if needs_ext:
                    signed = self._signed_op(q.a1)
                    self._etendre_depuis_octet(q.a1, xreg, signed, a1_r)
                    self._emit(f"{'exts' if signed else 'extz'}{TAB}{xreg}")
                if q.re is not None and q.re.kind == OperandKind.TEMP:
                    self._loaded_base[xreg] = q.re.raw
            elif n > 0 and (n & (n - 1)) == 0:
                if needs_ext:
                    signed = self._signed_op(q.a1)
                    self._etendre_depuis_octet(q.a1, xreg, signed, a1_r)
                    self._emit(f"{'exts' if signed else 'extz'}{TAB}{xreg}")
                if do_32bit_shift:
                    self._emit(f"sll{TAB}0x{n.bit_length() - 1:x},{xreg}")
                else:
                    self._emit(f"sla{TAB}0x{n.bit_length() - 1:x},{lo}")
                if q.re is not None and q.re.kind == OperandKind.TEMP \
                        and not self._coupe("V2_NO_ECHELLE_NOTE_RESULTAT"):
                    self._loaded_base[xreg] = q.re.raw
            else:
                _sgn = self._signed_op(q.a1)
                if needs_ext:
                    self._etendre_depuis_octet(q.a1, xreg, False, a1_r)
                if not (not _sgn and self._mul_decompose(q, xreg, n)):
                    self._emit(f"{'muls' if _sgn else 'mul'}{TAB}{xreg},0x{n:x}")
            if q.re is not None and q.re.kind == OperandKind.TEMP:
                self._loaded_base[xreg] = q.re.raw
            self._flags_reg = None
            return
        if q.op == "-" and q.re is not None and q.re.kind == OperandKind.TEMP \
                and q.re.raw in self._ptr_reg \
                and q.a1.kind in (OperandKind.TEMP, OperandKind.LOCAL,
                                   OperandKind.SYMBOL) \
                and q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW,
                                   OperandKind.IMM_LU):
            xreg = self._ptr_reg[q.re.raw]
            if self._loaded_base.get(xreg) != q.a1.raw:
                self._load_u32_into(xreg, q.a1)
                self._loaded_base[xreg] = q.a1.raw
            v = q.a2.index & 0xFFFFFFFF
            if 1 <= v <= 8 and not self._next_uses_flag_of(q):
                self._emit(f"dec{TAB}0x{v:x},{xreg}")
            else:
                self._emit(f"sub{TAB}{xreg},0x{v:x}")
            if not _genv("V2_NO_MOINS_NOTE"):
                self._loaded_base[xreg] = q.re.raw
            self._flags_reg = None
            return
        if q.op == "-" and q.re is not None and q.re.kind == OperandKind.TEMP \
                and q.re.raw in self._ptr_reg \
                and q.a1.kind == OperandKind.TEMP and q.a2.kind == OperandKind.TEMP \
                and not self._coupe("V2_NO_PTR_MOINS_INDEX"):
            xreg = self._ptr_reg[q.re.raw]
            x1 = self._ptr_reg.get(q.a1.raw)
            x2 = self._ptr_reg.get(q.a2.raw)

            def _prouve(t, x):
                if x not in self._XLOW16:
                    return False
                _t = self._x_tenu.get(x)
                return (self._loaded_base.get(x) == t
                        or (_t is not None and _t[0] == t
                            and self._x_ecrit.get(x, 0) == _t[1])
                        or self._defs_toutes_dans(t, x))
            if x1 != x2 and _prouve(q.a1.raw, x1) and _prouve(q.a2.raw, x2):
                if xreg == x1:
                    self._emit(f"sub{TAB}{xreg},{x2}")
                elif xreg == x2:
                    self._emit_neg(xreg)
                    self._emit(f"add{TAB}{xreg},{x1}")
                else:
                    self._emit(f"ld{TAB}{xreg},{x1}")
                    self._emit(f"sub{TAB}{xreg},{x2}")
                self._loaded_base[xreg] = q.re.raw
                self._flags_reg = None
                return
        if q.op == "+" and q.re is not None and q.re.kind == OperandKind.TEMP \
                and q.re.raw in self._ptr_reg \
                and q.a1.kind == OperandKind.DEREF and q.a1.base is not None \
                and q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_LU,
                                  OperandKind.IMM_RAW) \
                and id(q) not in getattr(self, "_deref_acc_add", set()) \
                and self._ptr_reg.get(q.a1.base.raw) is not None:
            src = self._ptr_reg[q.a1.base.raw]
            dst = self._ptr_reg[q.re.raw]
            off = self._ptr_offset.get(q.a1.base.raw, 0) \
                + (q.a2.index & 0xFFFFFFFF)
            if src == dst:
                self._ptr_offset[q.re.raw] = off
            else:
                self._emit(f"ld{TAB}{dst},{src}")
                if off:
                    self._emit(f"add{TAB}{dst},0x{off:x}")
                    off = 0
                self._ptr_offset[q.re.raw] = off
            self._flags_reg = None
            return
        if q.op == "+" and q.re is not None and q.re.kind == OperandKind.TEMP \
                and q.re.raw in self._ptr_reg:
            if id(q) in getattr(self, "_deref_acc_add", set()):
                _dst = self._ptr_reg.get(q.re.raw, "XHL")
                if _genv("V2_NO_DEREF_ACC_DEST"):
                    _dst = "XHL"
                if _dst == "XHL" and q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_LU,
                                                   OperandKind.IMM_RAW) \
                        and self._r16_habite("HL", q) \
                        and not self._coupe("V2_NO_DEREF_ACC_HL_HABITE"):
                    _ra = self.reg(q.re)
                    _xa = self._X_OF.get(_ra, _ra if _ra in self._XLOWS else None) if _ra else None
                    if _xa is not None and _xa != "XHL" and _xa in self._XLOWS \
                            and _xa not in self._deref_addr(q.a1.base):
                        _dst = _xa
                        self._ptr_reg[q.re.raw] = _xa
                if _dst != "XHL" and q.a2.kind in (
                        OperandKind.IMM_U, OperandKind.IMM_LU,
                        OperandKind.IMM_RAW):
                    self._emit(f"ld{TAB}{_dst},{self._deref_addr(q.a1.base)}")
                    _n = (q.a2.index or 0) & 0xFFFFFFFF
                    if _n:
                        self._emit(f"add{TAB}{_dst},0x{_n:x}")
                    self._ptr_offset.pop(q.re.raw, None)
                    self._flags_reg = None
                    return
                self._emit(f"ld{TAB}XHL,{self._deref_addr(q.a1.base)}")
                if q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_LU,
                                 OperandKind.IMM_RAW):
                    _n = (q.a2.index or 0) & 0xFFFFFFFF
                    if _n:
                        self._emit(f"add{TAB}XHL,0x{_n:x}")
                else:
                    self._emit(f"add{TAB}XHL,XWA")
                if _dst != "XHL":
                    self._emit(f"ld{TAB}{_dst},XHL")
                    self._ptr_offset.pop(q.re.raw, None)
                self._flags_reg = None
                return
            _b0 = q.a1 if q.a1 is not None and q.a1.kind == OperandKind.TEMP else None
            if _b0 is not None and q.a2 is not None \
                    and q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_LU, OperandKind.IMM_RAW) \
                    and (q.a2.index or 0) & 0xFFFFFFFF \
                    and self._indexed_addr.get(_b0.raw, (None, None))[1] is not None \
                    and not self._coupe("V2_NO_INDEXE_PLUS_D"):
                _bx, _ix = self._indexed_addr[_b0.raw]
                self._emit(f"lda{TAB}{_bx},{_bx}+{_ix}")
                self._indexed_addr[_b0.raw] = (_bx, None)
                self._loaded_base[_bx] = _b0.raw
            if self._plier_champ_prouve(q):
                self._flags_reg = None
                return
            xreg = self._ptr_reg[q.re.raw]
            a1, a2 = q.a1, q.a2
            in_xreg = other = None
            for o, oth in ((a1, a2), (a2, a1)):
                if o.kind == OperandKind.TEMP \
                        and self._ptr_reg.get(o.raw) == xreg:
                    in_xreg, other = o, oth
                    break
            imm_kinds = (OperandKind.IMM_U, OperandKind.IMM_LU,
                         OperandKind.IMM_RAW)
            if in_xreg is not None:
                other_xreg = (self._ptr_reg.get(other.raw)
                              if other.kind in (OperandKind.TEMP,
                                                 OperandKind.LOCAL,
                                                 OperandKind.PARAM)
                              else None)
                if other.kind in imm_kinds:
                    v = other.index & 0xFFFFFFFF
                    if q.re is not None and q.re.raw in getattr(
                            self, "_ptr_carg_only", set()):
                        base_off = 0
                        if in_xreg.kind == OperandKind.TEMP:
                            base_off = self._ptr_offset.get(in_xreg.raw, 0)
                        self._ptr_offset[q.re.raw] = (base_off + v) & 0xFFFFFFFF
                    elif v == 0:
                        if q.re is not None \
                                and q.re.kind == OperandKind.TEMP \
                                and in_xreg.kind == OperandKind.TEMP \
                                and in_xreg.raw in self._indexed_addr:
                            self._indexed_addr[q.re.raw] = \
                                self._indexed_addr[in_xreg.raw]
                            if in_xreg.raw in self._indexed_chain:
                                self._indexed_chain[q.re.raw] = \
                                    self._indexed_chain[in_xreg.raw]
                        if q.re is not None \
                                and q.re.kind == OperandKind.TEMP \
                                and in_xreg.kind == OperandKind.TEMP \
                                and in_xreg.raw in self._ptr_offset:
                            self._ptr_offset[q.re.raw] = \
                                self._ptr_offset[in_xreg.raw]
                        if q.re is not None \
                                and q.re.kind == OperandKind.TEMP \
                                and in_xreg.kind == OperandKind.TEMP \
                                and (self._racine_ptr(
                                        self._loaded_base.get(xreg))
                                     == self._racine_ptr(in_xreg.raw)):
                            self._loaded_base[xreg] = q.re.raw
                    elif v != 0:
                        rb = (self.reg(in_xreg)
                              if in_xreg.kind in (OperandKind.TEMP,
                                                  OperandKind.LOCAL)
                              else None)
                        lo = self._XLOW16.get(xreg)
                        deja_charge = (
                            self._racine_ptr(self._loaded_base.get(xreg))
                            == self._racine_ptr(in_xreg.raw))
                        if in_xreg.raw in self._indexed_addr:
                            _bx, _ix = self._indexed_addr[in_xreg.raw]
                            if _ix is None:
                                if xreg != _bx:
                                    self._emit(f"ld{TAB}{xreg},{_bx}")
                            else:
                                self._emit(f"lda{TAB}{xreg},{_bx}+{_ix}")
                            self._loaded_base[xreg] = in_xreg.raw
                        elif rb is not None and not rb.startswith("X") \
                                and rb != lo and not deja_charge:
                            signed = self._signed_op(in_xreg)
                            ext = "exts" if signed else "extz"
                            if self._is_byte(in_xreg) \
                                    and rb in self._BYTE_REG \
                                    and lo in self._BYTE_REG:
                                if not signed:
                                    self._emit(f"ld{TAB}{xreg},0x0")
                                    self._emit(f"ld{TAB}{self._BYTE_REG[lo]},"
                                               f"{self._BYTE_REG[rb]}")
                                else:
                                    self._emit(f"ld{TAB}{self._BYTE_REG[lo]},"
                                               f"{self._BYTE_REG[rb]}")
                                    self._emit(f"exts{TAB}{lo}")
                                    self._emit(f"exts{TAB}{xreg}")
                            elif (self._type_size(self._op_type(in_xreg)) or 2) == 4 \
                                    and rb in self._X_OF \
                                    and not self._coupe("V2_NO_BASE_REMAT_X32"):
                                if self._X_OF[rb] != xreg:
                                    self._emit(f"ld{TAB}{xreg},{self._X_OF[rb]}")
                            else:
                                self._emit(f"ld{TAB}{lo},{rb}")
                                self._emit(f"{ext}{TAB}{xreg}")
                            self._loaded_base[xreg] = in_xreg.raw
                        _lo = _X_TO_LO16.get(xreg)
                        _f = None
                        if _lo and q.re is not None \
                                and q.re.kind == OperandKind.TEMP \
                                and not self._coupe("V2_NO_ADD_HORS_PLACE") \
                                and self._r16_habite_reel(_lo, q):
                            _f = self._x_libre_sur_vie(q, {_lo})
                            if _f is None and _TRANSFORMEE[0] > 0:
                                raise SelectError(
                                    f"add en place sur {xreg} habité : {q!r}")
                        if _f is not None:
                            self._emit(f"ld{TAB}{_f},{xreg}")
                            self._emit(f"add{TAB}{_f},0x{v:x}")
                            self._ptr_reg[q.re.raw] = _f
                            self._loaded_base[_f] = q.re.raw
                            xreg = _f
                        else:
                            self._emit(f"add{TAB}{xreg},0x{v:x}")
                        if q.re is not None and q.re.kind == OperandKind.TEMP:
                            self._loaded_base[xreg] = q.re.raw
                elif other_xreg is not None and other_xreg == xreg:
                    _src = self._resolve_simple_source(other)
                    if not (_src.kind == OperandKind.PARAM
                            or (_src.kind in (OperandKind.TEMP, OperandKind.LOCAL)
                                and _src.raw in self._spill_off)
                            or (_src.kind == OperandKind.SYMBOL and _src.name)):
                        _src = other
                    _lo = self._safe_scratch(
                        evite=(self._XLOW16.get(xreg, "WA"),
                               self._XLOWS.get(xreg, "")), q=q)
                    self._load_src_into(_lo, _src)
                    _sx = self._X_OF.get(_lo, _lo)
                    _signed = self._signed_op(other)
                    _ext = "exts" if _signed else "extz"
                    if self._operand_is_byte(other):
                        self._emit(f"{_ext}{TAB}{_lo}")
                    self._emit(f"{_ext}{TAB}{_sx}")
                    self._emit(f"add{TAB}{xreg},{_sx}")
                    if q.re is not None and q.re.kind == OperandKind.TEMP:
                        self._loaded_base[xreg] = q.re.raw
                elif other_xreg is not None:
                    if not other_xreg.startswith("X"):
                        w16 = other_xreg
                        ext = "exts" if self._signed_op(other) else "extz"
                        if self._operand_is_byte(other):
                            self._emit(f"{ext}{TAB}{w16}")
                        self._emit(f"{ext}{TAB}X{w16}")
                        other_xreg = "X" + w16
                    else:
                        _alloc = (self.reg(other)
                                  if other.kind in (OperandKind.TEMP,
                                                    OperandKind.LOCAL)
                                  else None)
                        _deja_la = (self._loaded_base.get(other_xreg) == other.raw
                                    and not _genv("V2_NO_INDEX_DEJA_LA"))
                        if _alloc is not None                                 and other.kind == OperandKind.TEMP                                 and self._ptr_reg.get(other.raw) not in (
                                    None, self._X_OF.get(_alloc, _alloc)):
                            _vrai = self._resolve_simple_source(other)
                            if _vrai is not other and _vrai.kind in (
                                    OperandKind.LOCAL, OperandKind.PARAM):
                                _r2 = self.reg(_vrai)
                                if _r2 is not None and not _r2.startswith("X"):
                                    _alloc = _r2
                                    other = _vrai
                        if not _deja_la \
                                and self._loaded_base.get(other_xreg) != other.raw \
                                and _alloc and not _alloc.startswith("X") \
                                and _alloc != self._XLOWS.get(other_xreg):
                            _lo = self._XLOWS.get(other_xreg)
                            ext = ("exts" if self._signed_op(other)
                                   else "extz")
                            if self._operand_is_byte(other) \
                                    and _alloc in self._BYTE_REG \
                                    and _lo in self._BYTE_REG:
                                self._emit(f"ld{TAB}{self._BYTE_REG[_lo]},"
                                           f"{self._BYTE_REG[_alloc]}")
                                self._emit(f"{ext}{TAB}{_lo}")
                            else:
                                self._emit(f"ld{TAB}{_lo},{_alloc}")
                            self._emit(f"{ext}{TAB}{other_xreg}")
                            self._loaded_base[other_xreg] = other.raw
                    _rb = (self.reg(in_xreg)
                           if in_xreg.kind in (OperandKind.TEMP, OperandKind.LOCAL)
                           else None)
                    _lo_x = self._XLOW16.get(xreg)
                    _sz_in = self._type_size(self._op_type(in_xreg)) or 2
                    if _sz_in <= 2 and _lo_x \
                            and _rb in (_lo_x, self._BYTE_REG.get(_lo_x)) \
                            and self._loaded_base.get(xreg) != in_xreg.raw \
                            and not self._coupe("V2_NO_INDEX_XREG_ETENDU"):
                        _ext = "exts" if self._signed_op(in_xreg) else "extz"
                        if _sz_in == 1 and _lo_x in self._BYTE_REG:
                            self._emit(f"{_ext}{TAB}{_lo_x}")
                        self._emit(f"{_ext}{TAB}{xreg}")
                    self._emit(f"add{TAB}{xreg},{other_xreg}")
                    if q.re is not None and q.re.kind == OperandKind.TEMP:
                        self._loaded_base[xreg] = q.re.raw
                elif other.kind == OperandKind.DEREF and other.base is not None:
                    self._emit(f"add{TAB}{xreg},{self._deref_addr(other.base)}")
                    if q.re is not None and q.re.kind == OperandKind.TEMP:
                        self._loaded_base[xreg] = q.re.raw
                else:
                    other_sz = self._type_size(self._op_type(other)) or 2
                    mem = self._emit_u32_mem_operand(other) \
                        if other_sz >= 4 else None
                    if mem is not None:
                        self._emit(f"add{TAB}{xreg},{mem}")
                    elif other.kind in (OperandKind.TEMP, OperandKind.LOCAL,
                                        OperandKind.PARAM):
                        sz = self._type_size(self._op_type(other)) or 2
                        if sz <= 2:
                            r2 = self.reg(other)
                            if r2 is not None and r2 != "WA":
                                self._emit(f"ld{TAB}WA,{r2}")
                            elif r2 is None and other.kind == OperandKind.PARAM:
                                off = self.param_off.get(other.index, 4) + self._arg_depth
                                self._emit(f"ld{TAB}WA,(XSP+0x{off:x})")
                            elif r2 is None:
                                raise SelectError(
                                    f"ptr add a2 non géré: {other.raw}")
                            signed = self._signed_op(other)
                            ext = "exts" if signed else "extz"
                            self._emit(f"{ext}{TAB}XWA")
                            self._emit(f"add{TAB}{xreg},XWA")
                        else:
                            raise SelectError(
                                f"ptr add a2 non géré: {other.raw}")
                    elif other.kind == OperandKind.SYMBOL and other.name:
                        self._emit(f"add{TAB}{xreg},{other.name}")
                    else:
                        raise SelectError(f"ptr add a2 non géré: {other.raw}")
                    if q.re is not None and q.re.kind == OperandKind.TEMP \
                            and not self._coupe("V2_NO_BASE_APRES_ADD_MEM"):
                        self._loaded_base[xreg] = q.re.raw
                self._flags_reg = None
                return
            base = a1 if a2.kind in imm_kinds else a2
            offop = a2 if base is a1 else a1
            if base.kind == OperandKind.TEMP and offop.kind in imm_kinds \
                    and (offop.index or 0) & 0xFFFFFFFF \
                    and self._indexed_addr.get(base.raw, (None, None))[1] is not None \
                    and not self._coupe("V2_NO_INDEXE_PLUS_D"):
                _bx, _ix = self._indexed_addr[base.raw]
                self._emit(f"lda{TAB}{_bx},{_bx}+{_ix}")
                self._indexed_addr[base.raw] = (_bx, None)
                self._loaded_base[_bx] = base.raw
            re_derefed = False
            for bb in self.cfg.blocks:
                for it2 in bb.items:
                    if isinstance(it2, Quad):
                        cks = (it2.a1, it2.a2)
                    elif isinstance(it2, CallArg):
                        cks = (it2.arg,)
                    elif isinstance(it2, Call) \
                            and getattr(it2, "callee", None) is not None \
                            and not self._coupe("V2_NO_DEREF_CIBLE_APPEL"):
                        cks = (it2.callee,)
                    else:
                        continue
                    for o in cks:
                        if o.kind == OperandKind.DEREF and o.base \
                                and o.base.raw == q.re.raw:
                            re_derefed = True
                            break
                    if re_derefed:
                        break
                if re_derefed:
                    break
            if not re_derefed and offop.kind in imm_kinds \
                    and (offop.index & 0xFFFFFFFF) != 0:
                if q.re is not None and q.re.raw in getattr(
                        self, "_ptr_carg_only", set()):
                    if self._loaded_base.get(xreg) != base.raw:
                        self._load_u32_into(xreg, base)
                        self._loaded_base[xreg] = base.raw
                    self._ptr_offset[q.re.raw] = offop.index & 0xFFFFFFFF
                    self._flags_reg = None
                    return
                _pb = self._ptr_reg.get(base.raw) \
                    if base.kind in (OperandKind.TEMP, OperandKind.LOCAL) else None
                _ivb = self.fl.intervals.get(base.raw)
                _pq = self._pos_of_item.get(id(q))
                if _pb == xreg and _ivb is not None and _pq is not None \
                        and _ivb.end > _pq and q.re is not None \
                        and not self._coupe("V2_NO_BASE_SURVIT_ADD"):
                    _lib = next((x for x in ("XDE", "XBC", "XHL", "XWA", "XIY",
                                             "XIZ", "XIX")
                                 if x != xreg
                                 and not self._r16_habite(self._XLOW16[x], q)
                                 and (self._XLOW16[x] not in ("IX", "IY", "IZ")
                                      or self._ixyz_libre(self._XLOW16[x]))), None)
                    if _lib is not None:
                        self._emit(f"ld{TAB}{_lib},{xreg}")
                        self._ptr_reg[q.re.raw] = _lib
                        self._loaded_base[_lib] = base.raw
                        xreg = _lib
                if q.re is not None and _pq is not None \
                        and not self._coupe("V2_NO_MAILLON_HORS_CHAINE_VIVANTE"):
                    if self._chaine_vivante_dans(xreg, q) \
                            or self._resident_alloc(self._XLOW16.get(xreg, "WA"), q):
                        _lib = self._xreg_libre_chaine(xreg, q)
                        if _lib is None:
                            raise SelectError(f"maillon : X-reg tenu par une chaîne vivante: {q!r}")
                        self._ptr_reg[q.re.raw] = _lib
                        xreg = _lib
                if self._loaded_base.get(xreg) != base.raw:
                    self._load_u32_into(xreg, base)
                    self._loaded_base[xreg] = base.raw
                v = offop.index & 0xFFFFFFFF
                if 1 <= v <= 8 and not self._next_uses_flag_of(q):
                    self._emit(f"inc{TAB}0x{v:x},{xreg}")
                else:
                    self._emit(f"add{TAB}{xreg},0x{v:x}")
                if q.re is not None and q.re.kind == OperandKind.TEMP:
                    self._loaded_base[xreg] = q.re.raw
                self._flags_reg = None
                return
            if offop.kind not in imm_kinds:
                self._emit_reg_index_add(q, xreg, base, offop, re_derefed)
                self._flags_reg = None
                return
            _v = offop.index & 0xFFFFFFFF
            if 0x8000 <= _v <= 0xFFFF7FFF \
                    and not _genv("V2_NO_DEPLACEMENT_SIGNE"):
                if self._loaded_base.get(xreg) != base.raw:
                    self._load_u32_into(xreg, base)
                self._emit(f"add{TAB}{xreg},0x{_v:x}")
                self._ptr_offset[q.re.raw] = 0
                self._loaded_base[xreg] = q.re.raw
                self._flags_reg = None
                return
            _bx = self._alias_base_si_entame(q, base, xreg, re_derefed)
            if _bx is not None:
                self._ptr_reg[q.re.raw] = _bx
                self._ptr_offset[q.re.raw] = offop.index & 0xFFFFFFFF
                self._flags_reg = None
                return
            if self._loaded_base.get(xreg) != base.raw and xreg != "XWA" \
                    and q.re is not None and q.re.kind == OperandKind.TEMP \
                    and not self._coupe("V2_NO_BASE_HORS_X_HABITE"):
                _lo = self._XLOWS.get(xreg)
                if _lo and self._r16_habite(_lo, q):
                    _nx = self._x_libre_sur_vie(q, {_lo})
                    if _nx is not None:
                        xreg = _nx
                        self._ptr_reg[q.re.raw] = _nx
            reload_xwa = xreg == "XWA" and not self._is_read_only_use(q.re)
            if reload_xwa or self._loaded_base.get(xreg) != base.raw:
                self._load_u32_into(xreg, base)
                self._loaded_base[xreg] = base.raw
            self._ptr_offset[q.re.raw] = offop.index & 0xFFFFFFFF
            if (offop.index & 0xFFFFFFFF) == 0 and not re_derefed \
                    and not _genv("V2_NO_OFFSET0_RESULTAT"):
                self._loaded_base[xreg] = q.re.raw
            self._flags_reg = None
            return
        if q.op == "-" and q.re is not None \
                and q.re.kind == OperandKind.TEMP \
                and q.re.raw in self._ptr_reg \
                and q.a1.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW,
                                   OperandKind.IMM_LU) \
                and q.a2.kind == OperandKind.DEREF and q.a2.base is not None:
            xreg = self._ptr_reg[q.re.raw]
            lo = self._XLOW16.get(xreg, "WA")
            lo_byte = self._BYTE_REG.get(lo, lo)
            self._emit(f"ld{TAB}{lo_byte},{self._deref_addr(q.a2.base)}")
            signed = self._operand_is_byte(q.a2) \
                and self._signed_op(q.a2.base)
            self._emit(f"{'exts' if signed else 'extz'}{TAB}{lo}")
            self._emit(f"{'exts' if signed else 'extz'}{TAB}{xreg}")
            self._emit_neg(xreg)
            imm_val = q.a1.index & 0xFFFFFFFF
            if imm_val:
                self._emit(f"add{TAB}{xreg},0x{imm_val:x}")
            if not _genv("V2_NO_MOINS_NOTE"):
                self._loaded_base[xreg] = q.re.raw
            self._flags_reg = None
            return
        if q.op == "-" and q.re is not None \
                and q.re.kind == OperandKind.TEMP \
                and q.re.raw in self._ptr_reg \
                and q.a1.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW,
                                   OperandKind.IMM_LU) \
                and q.a2.kind in (OperandKind.TEMP, OperandKind.LOCAL,
                                   OperandKind.PARAM):
            xreg = self._ptr_reg[q.re.raw]
            lo = self._XLOW16.get(xreg, "WA")
            r2 = self.reg(q.a2)
            if r2 is not None and r2 != lo:
                self._emit(f"ld{TAB}{lo},{r2}")
            elif r2 is None and q.a2.kind == OperandKind.PARAM:
                off = self.param_off.get(q.a2.index, 4) + self._arg_depth
                self._emit(f"ld{TAB}{lo},(XSP+0x{off:x})")
            elif r2 is None and q.a2.raw in self._spill_off                     and not _genv("V2_NO_MOINS_NOTE"):
                off = self._spill_off[q.a2.raw] + self._arg_depth
                self._emit(f"ld{TAB}{lo},(XSP+0x{off:x})")
            signed = self._signed_op(q.a2)
            self._emit(f"{'exts' if signed else 'extz'}{TAB}{xreg}")
            self._emit_neg(xreg)
            imm_val = q.a1.index & 0xFFFFFFFF
            if imm_val:
                self._emit(f"add{TAB}{xreg},0x{imm_val:x}")
            if not _genv("V2_NO_MOINS_NOTE"):
                self._loaded_base[xreg] = q.re.raw
            self._flags_reg = None
            return
        if q.op in ("+=", "-=", "&=", "|=", "^=") \
                and q.a2.kind == OperandKind.DEREF and q.a2.base is not None \
                and q.a1.kind in (OperandKind.LOCAL, OperandKind.TEMP):
            rd = self.reg(q.a1)
            if rd is not None:
                byte = self._operand_is_byte(q.a1)
                src_byte = self._operand_is_byte(q.a2)
                addr = self._deref_addr(q.a2.base)
                op_mnem = {"+=": "add", "-=": "sub", "&=": "and",
                           "|=": "or", "^=": "xor"}[q.op]
                if src_byte and not byte:
                    ext = "exts" if self._signed_op(q.a2) else "extz"
                    self._emit(f"ld{TAB}A,{addr}")
                    self._emit(f"{ext}{TAB}WA")
                    self._emit(f"{op_mnem}{TAB}{rd},WA")
                    self._flags_reg = rd
                    return
                reg = self._BYTE_REG.get(rd, rd) if byte else rd
                self._emit(f"{op_mnem}{TAB}{reg},{addr}")
                self._flags_reg = reg
                return
        if q.op in ("+", "-", "&", "|", "^") and q.re is not None \
                and q.re.kind == OperandKind.TEMP and q.re.raw not in self._ptr_reg \
                and q.a2.kind == OperandKind.DEREF and q.a2.base is not None \
                and (self._type_size(self._op_type(q.re)) or 2) <= 2 \
                and (self._deref_value_size(q.a2) or 2) <= 2 \
                and q.a1.kind in (OperandKind.TEMP, OperandKind.LOCAL,
                                  OperandKind.PARAM):
            rd = self.reg(q.re)
            spille = (rd is None and q.re.raw in self._spill_off
                      and not self._coupe("V2_NO_BINOP_DEREF_RES_SPILL"))
            if rd is not None or spille:
                byte = self._operand_is_byte(q.re)
                addr = self._deref_addr(q.a2.base)
                if rd is not None:
                    reg = self._BYTE_REG.get(rd, rd) if byte else rd
                else:
                    reg = self._scratch_hors_chaine_xwa(q, byte)

                def _fam(t):
                    return t if t.startswith("X") else (
                        self._X_OF.get(t) or self._SUB_TO_X.get(t))
                fams = {_fam(t) for t in re.findall(r"\b(X?[A-Z]{1,3})\b",
                                                    addr)} - {None}
                calc = reg
                if _fam(reg) in fams and (
                        spille or not self._coupe("V2_NO_BINOP_DEREF_HORS_ADRESSE")):
                    calc = next((r for r in (("A", "C", "E", "L") if byte
                                             else ("WA", "BC", "DE", "HL"))
                                 if _fam(r) not in fams
                                 and _fam(r) != _fam(self.reg(q.a1) or "")
                                 and self._r16_libre_ici(q, r)), None)
                    if calc is None:
                        raise SelectError(f"binop déréf : pas de scratch hors {addr}")
                if self.reg(q.a1) != calc:
                    self._load_src_into(calc, q.a1)
                op_mnem = {"+": "add", "-": "sub", "&": "and",
                           "|": "or", "^": "xor"}[q.op]
                self._emit(f"{op_mnem}{TAB}{calc},{addr}")
                if spille:
                    off = self._spill_off[q.re.raw] + self._arg_depth
                    self._emit(f"ld{TAB}(XSP+0x{off:x}),{calc}")
                    self._flags_reg = None
                    return
                if calc != reg:
                    self._emit(f"ld{TAB}{reg},{calc}")
                    self._flags_reg = None
                    return
                self._flags_reg = reg
                return
        if q.op in ("+", "-") and q.re is not None \
                and q.re.kind == OperandKind.TEMP \
                and q.re.raw not in self._ptr_reg \
                and q.a2.kind == OperandKind.DEREF and q.a2.base is not None \
                and (self._type_size(self._op_type(q.re)) or 2) == 4 \
                and (self._deref_value_size(q.a2) or 2) == 4 \
                and q.a1.kind in (OperandKind.TEMP, OperandKind.LOCAL,
                                  OperandKind.PARAM):
            rd = self.reg(q.re)
            if rd is not None and rd in self._X_OF:
                xr = self._X_OF[rd]
                xr_final = xr
                _adr32 = self._deref_addr(q.a2.base)
                _fams32 = set(re.findall(r"\b(X[A-Z]{1,3})\b", _adr32))
                if xr in _fams32 and not self._coupe("V2_NO_ALU_MEM32_HORS_ADRESSE"):
                    _ra1 = self.reg(q.a1) or ""
                    _fa1 = _ra1 if _ra1.startswith("X") else (
                        self._X_OF.get(_ra1) or self._SUB_TO_X.get(_ra1))
                    _sc = next((r for r in ("WA", "BC", "DE", "HL")
                                if self._X_OF[r] not in _fams32 and self._X_OF[r] != _fa1
                                and self._r16_libre_ici(q, r)), None)
                    if _sc is None:
                        raise SelectError(f"binop déréf 32 : pas de scratch hors {_adr32}")
                    rd, xr = _sc, self._X_OF[_sc]
                _xa = self._ptr_reg.get(q.a1.raw) if q.a1.kind == OperandKind.TEMP else None
                if _xa is not None and self._loaded_base.get(_xa) == q.a1.raw \
                        and (self._type_size(self._op_type(q.a1)) or 0) == 4 \
                        and not self._coupe("V2_NO_ALU_MEM32_A1_CHAINE"):
                    if _xa != xr:
                        self._emit(f"ld{TAB}{xr},{_xa}")
                elif (self._type_size(self._op_type(q.a1)) or 0) == 4 \
                        and not self._coupe("V2_NO_ALU_MEM32_A1_32"):
                    if self.reg(q.a1) != rd:
                        self._load_u32_into(xr, q.a1)
                else:
                    if self.reg(q.a1) != rd:
                        self._load_src_into(rd, q.a1)
                    self._emit(f"{'exts' if self._signed_op(q.a1) else 'extz'}"
                               f"{TAB}{xr}")
                self._emit(f"{'add' if q.op == '+' else 'sub'}"
                           f"{TAB}{xr},{self._deref_addr(q.a2.base)}")
                if xr != xr_final:
                    self._emit(f"ld{TAB}{xr_final},{xr}")
                    xr = xr_final
                self._loaded_base[xr] = q.re.raw
                self._flags_reg = xr if xr == xr_final else None
                return
        if q.op in ("&", "|", "^") and q.re is not None \
                and q.re.kind == OperandKind.TEMP \
                and q.re.raw in self._ptr_reg \
                and q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW) \
                and q.a1.kind in (OperandKind.TEMP, OperandKind.LOCAL,
                                   OperandKind.PARAM):
            xreg = self._ptr_reg[q.re.raw]
            lo = self._XLOW16.get(xreg, "WA")
            r1 = self.reg(q.a1)
            if r1 is None and q.a1.raw in self._ptr_reg:
                r1 = self._XLOW16.get(self._ptr_reg[q.a1.raw])
            if r1 is not None:
                if r1 != lo:
                    self._emit(f"ld{TAB}{lo},{r1}")
            elif q.a1.kind == OperandKind.PARAM:
                off = self.param_off.get(q.a1.index, 4) + self._arg_depth
                self._emit(f"ld{TAB}{lo},(XSP+0x{off:x})")
            elif q.a1.raw in self._spill_off \
                    and not self._coupe("V2_NO_MASQUE_SOURCE_PILE"):
                off = self._spill_off[q.a1.raw] + self._arg_depth
                if (self._type_size(self._op_type(q.a1)) or 2) == 1 \
                        and lo in self._BYTE_REG:
                    self._emit(f"ld{TAB}{self._BYTE_REG[lo]},(XSP+0x{off:x})")
                    self._emit(f"{'exts' if self._signed_op(q.a1) else 'extz'}{TAB}{lo}")
                else:
                    self._emit(f"ld{TAB}{lo},(XSP+0x{off:x})")
            else:
                raise SelectError(f"ptr mask source non allouée: {q.a1.raw}")
            mn = {"&": "and", "|": "or", "^": "xor"}[q.op]
            self._emit(f"{mn}{TAB}{lo},0x{q.a2.index & 0xFFFF:x}")
            self._masque_pose = (lo, q.re.raw)
            _ra = self.reg(q.re)
            _xa_r = self._X_OF.get(_ra or "")
            _banc_chaine = False
            if _xa_r and not self._coupe("V2_NO_RECOPIE_BANC_CHAINE"):
                _lb = self._loaded_base.get(_xa_r)
                _cands = {v for v, xr in self._ptr_reg.items() if xr == _xa_r}
                if isinstance(_lb, str):
                    _cands.add(_lb)
                _cands.discard(q.re.raw)
                _banc_chaine = any(self._vivant_apres(q, v) for v in _cands)
            if _ra is not None and _ra != lo and _largeur_reg(_ra) == 2 \
                    and not _banc_chaine \
                    and not self._coupe("V2_NO_INDEX_VALEUR_RECOPIE"):
                self._emit(f"ld{TAB}{_ra},{lo}")
            self._flags_reg = None
            return
        if q.op in ("%", "/") and q.re is not None \
                and q.re.kind == OperandKind.TEMP \
                and q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW,
                                   OperandKind.IMM_LU, OperandKind.TEMP,
                                   OperandKind.LOCAL, OperandKind.PARAM,
                                   OperandKind.DEREF) \
                and (q.a1.kind in (OperandKind.TEMP, OperandKind.LOCAL,
                                   OperandKind.PARAM, OperandKind.DEREF)
                     or (q.a1.kind == OperandKind.SYMBOL
                         and not _genv("V2_NO_DIV_CHAINE_GLOBALE"))):
            if q.re.raw in self._ptr_reg:
                xreg = self._ptr_reg[q.re.raw]
            else:
                _rd = self.reg(q.re)
                xreg = self._X_OF.get(_rd) if _rd is not None else None
            _div_slot = None
            if xreg is None and q.re.raw in self._spill_off                     and q.re.raw not in self._ptr_reg                     and not _genv("V2_NO_DIV_CHAINE_SPILL"):
                _r2e = self.reg(q.a2) if q.a2.kind in (
                    OperandKind.TEMP, OperandKind.LOCAL) else None
                _w = self._safe_scratch(evite=tuple(x for x in (_r2e,) if x),
                                        q=q)
                xreg = self._X_OF.get(_w)
                _div_slot = self._spill_off[q.re.raw]
            if xreg is None:
                raise SelectError(f"ptr div sans registre cible: {q!r}")
            lo = self._XLOW16.get(xreg, "WA")
            lo_b = self._BYTE_REG.get(lo, lo)
            signed = self._signed_op(q.a1)
            ext = "exts" if signed else "extz"
            ok = True
            _pre_bs = None
            _r2p = self.reg(q.a2) if q.a2.kind in (OperandKind.TEMP,
                                                   OperandKind.LOCAL) else None
            if _r2p is not None and self._banque_r16(_r2p) == self._banque_r16(lo) \
                    and not self._coupe("V2_NO_DIVISEUR_HORS_DEST"):
                _ev = [lo, lo_b, _r2p]
                if q.a1.kind == OperandKind.DEREF and q.a1.base is not None:
                    _xb = self._ptr_reg.get(q.a1.base.raw) \
                        or self._X_OF.get(self.reg(q.a1.base) or "")
                    if _xb in self._XLOW16:
                        _ev += [self._XLOW16[_xb], _xb]
                _w = self._safe_scratch(evite=tuple(_ev), q=q)
                if _w in ("WA", "BC", "DE", "HL") \
                        and self._banque_r16(_w) not in {self._banque_r16(r) for r in _ev}:
                    _wb = self._BYTE_REG.get(_w, _w)
                    if self._operand_is_byte(q.a2):
                        _src_b = self._BYTE_REG.get(_r2p, _r2p)
                        self._emit(f"ld{TAB}{_wb},{_src_b}")
                        self._emit(f"{'exts' if self._signed_op(q.a2) else 'extz'}{TAB}{_w}")
                    else:
                        self._emit(f"ld{TAB}{_w},{self._XLOW16.get(_r2p, _r2p)}")
                    _pre_bs = _w
                else:
                    raise SelectError(f"ptr div : diviseur dans la destination, pas de scratch: {q!r}")
            if q.a1.kind == OperandKind.DEREF and q.a1.base is not None:
                addr = self._deref_addr(q.a1.base)
                if addr == "(None)" \
                        and not _genv("V2_NO_DIV_BASE_PARAM"):
                    _src = q.a1.base
                    _kinds = (OperandKind.PARAM, OperandKind.LOCAL)
                    if not _genv("V2_NO_DIV_BASE_GLOBALE") \
                            and self._copie_globale_intacte(_src, q):
                        _kinds = _kinds + (OperandKind.SYMBOL,)
                    if _src.kind == OperandKind.TEMP:
                        _src = next((it.a2 for bb in self.cfg.blocks
                                     for it in bb.items
                                     if isinstance(it, Quad) and it.op == "="
                                     and it.a1.raw == _src.raw
                                     and it.a2.kind in _kinds),
                                    _src)
                    if _src.kind in _kinds:
                        self._load_u32_into(xreg, _src)
                        addr = f"({xreg})"
                if self._operand_is_byte(q.a1):
                    self._emit(f"ld{TAB}{lo_b},{addr}")
                    self._emit(f"{ext}{TAB}{lo}")
                else:
                    self._emit(f"ld{TAB}{lo},{addr}")
            else:
                r1 = self.reg(q.a1)
                if r1 is None and q.a1.raw in self._ptr_reg:
                    r1 = self._XLOW16.get(self._ptr_reg[q.a1.raw])
                if r1 is not None:
                    if self._operand_is_byte(q.a1) and r1 not in self._BYTE_REG.values() \
                            and not self._coupe("V2_NO_DIVIDENDE_OCTET_R16"):
                        _r1b = self._octet_de(r1)
                        if _r1b and _r1b in self._BYTE_REG.values():
                            r1 = _r1b
                    if self._operand_is_byte(q.a1) \
                            and r1 in self._BYTE_REG.values():
                        if r1 != lo_b:
                            self._emit(f"ld{TAB}{lo_b},{r1}")
                        self._emit(f"{ext}{TAB}{lo}")
                    elif r1 != lo:
                        self._emit(f"ld{TAB}{lo},{r1}")
                elif q.a1.kind == OperandKind.PARAM:
                    off = self.param_off.get(q.a1.index, 4) + self._arg_depth
                    if self._operand_is_byte(q.a1):
                        self._emit(f"ld{TAB}{lo_b},(XSP+0x{off:x})")
                        self._emit(f"{ext}{TAB}{lo}")
                    else:
                        self._emit(f"ld{TAB}{lo},(XSP+0x{off:x})")
                elif q.a1.kind == OperandKind.SYMBOL and q.a1.name \
                        and not _genv("V2_NO_DIV_CHAINE_GLOBALE"):
                    if self._operand_is_byte(q.a1):
                        self._emit(f"ld{TAB}{lo_b},({q.a1.name})")
                        self._emit(f"{ext}{TAB}{lo}")
                    else:
                        self._emit(f"ld{TAB}{lo},({q.a1.name})")
                else:
                    ok = False
            if ok:
                _n2 = (q.a2.index or 0) & 0xFFFF if q.a2.kind in (
                    OperandKind.IMM_U, OperandKind.IMM_RAW, OperandKind.IMM_LU) else 0
                _dec = (not signed and _n2 > 1 and (_n2 & (_n2 - 1)) == 0
                        and q.a2.kind != OperandKind.IMM_LU
                        and not self._coupe("V2_NO_DIV_CHAINE_DECALAGE"))
                if _dec and q.op == "/":
                    self._emit(f"srl{TAB}0x{_n2.bit_length() - 1:x},{lo}")
                elif _dec:
                    self._emit(f"and{TAB}{lo},0x{_n2 - 1:x}")
                else:
                    self._emit(f"{ext}{TAB}{xreg}")
                    _abri_div = None
                    if _pre_bs is not None:
                        bs = _pre_bs
                    elif q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW,
                                       OperandKind.IMM_LU):
                        bs = f"0x{q.a2.index & 0xFFFF:x}"
                    else:
                        r2 = self.reg(q.a2)
                        if r2 in ("WA", "BC", "DE", "HL", "IX", "IY", "IZ") \
                                and r2 != lo and not self._operand_is_byte(q.a2):
                            bs = r2
                        else:
                            w = self._safe_scratch(evite=(lo,), q=q)
                            if q is not None and w in self._X_OF \
                                    and self._r16_habite(w, q) \
                                    and not self._coupe("V2_NO_DIV_SCRATCH_ABRI"):
                                _abri_div = self._X_OF[w]
                                self._emit(f"push{TAB}{_abri_div}")
                                self._arg_depth += 4
                            w_b = self._BYTE_REG.get(w, w)
                            ext2 = "exts" if self._signed_op(q.a2) else "extz"
                            if r2 is not None:
                                if self._operand_is_byte(q.a2) \
                                        and r2 in self._BYTE_REG.values():
                                    self._emit(f"ld{TAB}{w_b},{r2}")
                                    self._emit(f"{ext2}{TAB}{w}")
                                elif self._operand_is_byte(q.a2) \
                                        and r2 in self._BYTE_REG \
                                        and not self._coupe("V2_NO_DIVISEUR_OCTET_R16"):
                                    if w_b != self._BYTE_REG[r2]:
                                        self._emit(f"ld{TAB}{w_b},{self._BYTE_REG[r2]}")
                                    self._emit(f"{ext2}{TAB}{w}")
                                else:
                                    self._emit(f"ld{TAB}{w},{r2}")
                            elif q.a2.kind == OperandKind.PARAM:
                                off = self.param_off.get(q.a2.index, 4) \
                                    + self._arg_depth
                                if self._operand_is_byte(q.a2):
                                    self._emit(f"ld{TAB}{w_b},(XSP+0x{off:x})")
                                    self._emit(f"{ext2}{TAB}{w}")
                                else:
                                    self._emit(f"ld{TAB}{w},(XSP+0x{off:x})")
                            elif q.a2.kind in (OperandKind.LOCAL, OperandKind.TEMP) \
                                    and q.a2.raw in self._spill_off \
                                    and not self._coupe("V2_NO_DIVISEUR_SPILLE"):
                                off = self._spill_off[q.a2.raw] + self._arg_depth
                                if self._operand_is_byte(q.a2):
                                    self._emit(f"ld{TAB}{w_b},(XSP+0x{off:x})")
                                    self._emit(f"{ext2}{TAB}{w}")
                                else:
                                    self._emit(f"ld{TAB}{w},(XSP+0x{off:x})")
                            elif q.a2.kind == OperandKind.DEREF \
                                    and q.a2.base is not None:
                                addr2 = self._deref_addr(q.a2.base)
                                if self._operand_is_byte(q.a2):
                                    self._emit(f"ld{TAB}{w_b},{addr2}")
                                    self._emit(f"{ext2}{TAB}{w}")
                                else:
                                    self._emit(f"ld{TAB}{w},{addr2}")
                            else:
                                raise SelectError(
                                    f"ptr div diviseur non matérialisable: "
                                    f"{q.a2.raw}")
                            bs = w
                    self._emit(f"{'divs' if signed else 'div'}{TAB}{xreg},{bs}")
                    if q.op == "%":
                        self._emit(f"ld{TAB}{lo},Q{lo}")
                    if _abri_div is not None:
                        self._emit(f"pop{TAB}{_abri_div}")
                        self._arg_depth -= 4
                if q.re.raw in self._ptr_reg:
                    self._emit(f"{'exts' if signed else 'extz'}{TAB}{xreg}")
                    self._loaded_base[xreg] = q.re.raw
                if _div_slot is not None:
                    _o = _div_slot + self._arg_depth
                    _v = lo_b if self._is_byte(q.re) else lo
                    self._emit(f"ld{TAB}(XSP+0x{_o:x}),{_v}")
                    self._loaded_base.pop(xreg, None)
                self._flags_reg = None
                return
        if q.op == "*" and q.re is not None \
                and q.re.kind == OperandKind.TEMP \
                and q.re.raw in self._ptr_reg \
                and q.a1.kind in (OperandKind.TEMP, OperandKind.LOCAL,
                                   OperandKind.PARAM) \
                and q.a2.kind in (OperandKind.TEMP, OperandKind.LOCAL,
                                   OperandKind.PARAM):
            xreg = self._ptr_reg[q.re.raw]
            lo = self._XLOW16.get(xreg, "WA")
            lo_b = self._BYTE_REG.get(lo, lo)

            def _mat16(op_, dst16, dst8):
                r = self.reg(op_)
                if r is None and op_.raw in self._ptr_reg:
                    r = self._XLOW16.get(self._ptr_reg[op_.raw])
                byte = self._operand_is_byte(op_)
                ext = "exts" if self._signed_op(op_) else "extz"
                if r is not None:
                    if byte and r in self._BYTE_REG.values():
                        if r != dst8:
                            self._emit(f"ld{TAB}{dst8},{r}")
                        self._emit(f"{ext}{TAB}{dst16}")
                        return dst16
                    if r != dst16:
                        self._emit(f"ld{TAB}{dst16},{r}")
                    return dst16
                if op_.kind == OperandKind.PARAM:
                    off = self.param_off.get(op_.index, 4) + self._arg_depth
                    if byte:
                        self._emit(f"ld{TAB}{dst8},(XSP+0x{off:x})")
                        self._emit(f"{ext}{TAB}{dst16}")
                    else:
                        self._emit(f"ld{TAB}{dst16},(XSP+0x{off:x})")
                    return dst16
                return None

            fa, fb = q.a1, q.a2
            if not self._coupe("V2_NO_MUL_CHAINE_FACTEUR_ECRASE"):
                _rb, _ra = self.reg(fb), self.reg(fa)
                if _rb is not None and self._banc_x(_rb) == xreg \
                        and (_ra is None or self._banc_x(_ra) != xreg):
                    fa, fb = fb, fa
            r1 = _mat16(fa, lo, lo_b)
            if r1 is not None:
                r2 = self.reg(fb)
                if r2 in ("WA", "BC", "DE", "HL", "IX", "IY", "IZ") \
                        and not self._operand_is_byte(fb):
                    b16 = r2
                else:
                    w = self._safe_scratch(evite=(lo,), q=q)
                    b16 = _mat16(fb, w, self._BYTE_REG.get(w, w))
                if b16 is not None:
                    self._emit(f"mul{TAB}{xreg},{b16}")
                    if q.re is not None and q.re.kind == OperandKind.TEMP:
                        self._loaded_base[xreg] = q.re.raw
                    self._flags_reg = None
                    return
        if q.op in ("<<", ">>") and q.re is not None and q.re.kind == OperandKind.TEMP \
                and self.reg(q.re) is None \
                and q.a1.kind in (OperandKind.TEMP, OperandKind.LOCAL,
                                  OperandKind.PARAM, OperandKind.SYMBOL) \
                and q.a2 is not None \
                and q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW) \
                and self._ptr_reg.get(q.re.raw) in self._XLOW16 \
                and not self._coupe("V2_NO_SHIFT_IMM_DANS_CHAINE"):
            _x = self._ptr_reg[q.re.raw]
            _lo = self._XLOW16[_x]
            _sg = self._signed_op(q.a1)
            _oct = self._operand_is_byte(q.a1) and _lo in self._BYTE_REG
            _cible = self._BYTE_REG[_lo] if _oct else _lo
            self._load_src_into(_cible, q.a1)
            _mn = "sll" if q.op == "<<" else ("sra" if _sg else "srl")
            self._emit_shift_imm(_mn, q.a2.index or 0, _cible)
            if _oct:
                self._emit(f"{'exts' if _sg else 'extz'}{TAB}{_lo}")
            self._emit(f"{'exts' if _sg else 'extz'}{TAB}{_x}")
            if q.re.raw in self._spill_off:
                _t = self._spill_slot_size(q.re.raw)
                self._emit(f"ld{TAB}(XSP+0x{self._spill_off[q.re.raw] + self._arg_depth:x}),"
                           f"{_x if _t >= 4 else (_lo if _t == 2 else self._BYTE_REG.get(_lo, _lo))}")
            self._loaded_base[_x] = q.re.raw
            self._noter_tenu(_x, q.re.raw)
            self._flags_reg = None
            return
        if q.op in ("<<", ">>") and q.re is not None \
                and self.reg(q.re) is not None:
            self._emit_shift(q)
            _x = self._ptr_reg.get(q.re.raw) if q.re.kind == OperandKind.TEMP \
                else None
            _lo = self._XLOW16.get(_x) if _x else None
            _r = self.reg(q.re)
            if _lo and _r and not _genv("V2_NO_SHIFT_VERS_CHAINE"):
                _rx = self._X_OF.get(_r) or self._SUB_TO_X.get(_r)
                if _rx != _x:
                    _oct = self._operand_is_byte(q.a1) or self._is_byte(q.re)
                    _rb = self._BYTE_REG.get(_r, _r)
                    if (_oct or _r in self._SUB_TO_X) \
                            and _lo in self._BYTE_REG and _rb in self._SUB_TO_X:
                        self._emit(f"ld{TAB}{self._BYTE_REG[_lo]},{_rb}")
                        self._emit(f"extz{TAB}{_lo}")
                    else:
                        self._emit(f"ld{TAB}{_lo},{_r}")
                    if not _genv("V2_NO_SHIFT_CHAINE_X"):
                        self._emit(f"{'exts' if self._signed_op(q.re) else 'extz'}"
                                   f"{TAB}{_x}")
                    self._loaded_base[_x] = q.re.raw
            return
        if q.op in ("+=", "-=") and q.a1.kind == OperandKind.DEREF \
                and q.a1.base is not None \
                and q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW,
                                  OperandKind.IMM_LU):
            mem = self._deref_addr(q.a1.base)
            byte = self._operand_is_byte(q.a1) or self._is_byte(q.re)
            v = (q.a2.index or 0) & (0xFF if byte else 0xFFFF)
            sfx = "b" if byte else "w"
            if 1 <= v <= 8:
                mnem = ("inc" if q.op == "+=" else "dec") + sfx
                self._emit(f"{mnem}{TAB}0x{v:x},{mem}")
            else:
                mnem = ("add" if q.op == "+=" else "sub") + sfx
                self._emit(f"{mnem}{TAB}{mem},0x{v:x}")
            self._flags_reg = None
            return
        if q.op in ("+=", "-=", "&=", "|=", "^=") \
                and q.a2.kind == OperandKind.DEREF and q.a2.base is not None:
            src_byte = self._operand_is_byte(q.a2)
            dst_byte = self._is_byte(q.a1)
            byte = src_byte or dst_byte
            etend = src_byte and not dst_byte and self._op_type(q.a1) is not None
            mem = self._deref_addr(q.a2.base)
            base = {"+=": "add", "-=": "sub", "&=": "and",
                    "|=": "or", "^=": "xor"}[q.op]
            r = self.reg(q.a1)
            if r is not None:
                if etend:
                    ext = "exts" if self._signed_op(q.a2) else "extz"
                    self._emit(f"ld{TAB}A,{mem}")
                    self._emit(f"{ext}{TAB}WA")
                    self._emit(f"{base}{TAB}{r},WA")
                    self._flags_reg = None
                    return
                tgt = self._BYTE_REG.get(r, r) if byte else r
                self._emit(f"{base}{TAB}{tgt},{mem}")
                self._flags_reg = None
                return
            sc = "A" if byte else "WA"
            dst_mem = None
            if q.a1.raw in self._spill_off:
                dst_mem = (f"(XSP+0x"
                           f"{self._spill_off[q.a1.raw] + self._arg_depth:x})")
            elif q.a1.kind == OperandKind.PARAM:
                dst_mem = (f"(XSP+0x"
                           f"{self.param_off.get(q.a1.index, 4) + self._arg_depth:x})")
            elif q.a1.kind == OperandKind.SYMBOL and q.a1.name:
                dst_mem = f"({q.a1.name})"
            elif q.a1.kind == OperandKind.LOCAL \
                    and q.a1.index in self._frame_off:
                dst_mem = f"(XSP+0x{self._frame_off[q.a1.index]:x})"
            if dst_mem is not None:
                if etend:
                    ext = "exts" if self._signed_op(q.a2) else "extz"
                    self._emit(f"ld{TAB}A,{mem}")
                    self._emit(f"{ext}{TAB}WA")
                    self._emit(f"{base}{TAB}{dst_mem},WA")
                    self._flags_reg = None
                    return
                self._emit(f"ld{TAB}{sc},{mem}")
                self._emit(f"{base}{TAB}{dst_mem},{sc}")
                self._flags_reg = None
                return
        if q.op in _ALU_REG and q.re is not None \
                and q.a1.kind != OperandKind.DEREF \
                and q.a2.kind != OperandKind.DEREF \
                and q.a1.raw not in self._ptr_reg \
                and q.a2.raw not in self._ptr_reg:
            _n0 = len(self.out)
            self._emit_binop(q)
            _ra = self.reg(q.re)
            if _ra is not None and _largeur_reg(_ra) == 2 and len(self.out) > _n0 \
                    and not self._coupe("V2_NO_INDEX_VALEUR_RECOPIE"):
                _der = str(self.out[-1]).split(";")[0].strip().split(TAB)
                if len(_der) == 2 and _der[0] in ("add", "sub", "and", "or", "xor") \
                        and "," in _der[1]:
                    _dst = _der[1].split(",")[0]
                    if _dst != _ra and _largeur_reg(_dst) == 2:
                        self._emit(f"ld{TAB}{_ra},{_dst}")
            return
        if q.op in ("&", "|", "^") and q.re is not None and q.re.kind == OperandKind.TEMP \
                and (q.a1.kind in (OperandKind.TEMP, OperandKind.LOCAL, OperandKind.PARAM)
                     or (q.a1.kind == OperandKind.DEREF and q.a1.base is not None
                         and (self._type_size(self._op_type(q.a1))
                              or self._deref_value_size(q.a1) or 0) == 4
                         and getattr(self, "_gc_flag", False)
                         and not self._coupe("V2_NO_ALU_IMM_VALEUR_X_DEREF"))) \
                and q.a2 is not None and q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_LU,
                                                       OperandKind.IMM_L, OperandKind.IMM_RAW) \
                and q.re.raw in self._ptr_reg \
                and not self._coupe("V2_NO_ALU_IMM_VALEUR_X"):
            _xa = self._ptr_reg.get(q.a1.raw)
            _xr = self._ptr_reg[q.re.raw]
            if _xr in self._XLOWS:
                _deja = _xa is not None and self._loaded_base.get(_xa) == q.a1.raw
                if not (_deja and _xa == _xr):
                    if self._chaine_vivante_dans(_xr, q) \
                            or self._resident_alloc(self._XLOW16.get(_xr, "WA"), q):
                        raise SelectError(f"valeur en X-reg : destination tenue : {q!r}")
                    if _deja:
                        self._emit(f"ld{TAB}{_xr},{_xa}")
                    else:
                        self._load_u32_into(_xr, q.a1)
                _v = q.a2.index & 0xFFFFFFFF
                self._emit(f"{_ALU_REG[q.op]}{TAB}{_xr},0x{_v:x}")
                self._loaded_base[_xr] = q.re.raw
                self._ptr_offset.pop(q.re.raw, None)
                _ra = self.reg(q.re)
                if _ra is not None and self._X_OF.get(_ra, _ra) != _xr:
                    _sz = self._type_size(self._op_type(q.re)) or 2
                    if _largeur_reg(_ra) == 4 or _sz == 4:
                        self._emit(f"ld{TAB}{self._X_OF.get(_ra, _ra)},{_xr}")
                    elif _largeur_reg(_ra) == 2:
                        self._emit(f"ld{TAB}{_ra},{self._XLOWS[_xr]}")
                    else:
                        raise SelectError(f"valeur en X-reg : registre octet : {q!r}")
                self._flags_reg = None
                return
        if q.op in ("*", "/", "%") and q.re is not None \
                and q.a1.kind != OperandKind.DEREF \
                and q.a2 is not None and q.a2.kind != OperandKind.DEREF \
                and q.a1.raw not in self._ptr_reg \
                and q.a2.raw not in self._ptr_reg \
                and getattr(self, "_gc_flag", False) \
                and not self._coupe("V2_NO_INDEX_MULDIV"):
            _n0 = len(self.out)
            self._emit_muldiv(q)
            _x = self._ptr_reg.get(q.re.raw)
            _r = self.reg(q.re)
            _sz = self._type_size(self._op_type(q.re)) or 0
            if _x is not None and _largeur_reg(_x) == 4 and _sz in (1, 2):
                if _r is not None and _largeur_reg(_r) in (1, 2):
                    if _sz == 1 and _largeur_reg(_r) == 2:
                        _rb = self._BYTE_REG.get(_r)
                        if _rb is None:
                            raise SelectError(f"produit octet sans octet bas : {q!r}")
                        _r = _rb
                    self._ld_ajuste(_x, _r, self._signed_op(q.re))
                elif _r is None and q.op in ("*", "/") and any(
                        str(l).split(";")[0].strip().split(TAB)[-1].startswith(_x + ",")
                        and str(l).strip().split(TAB)[0] in ("mul", "muls", "div", "divs")
                        for l in self.out[_n0:][-1:]):
                    if _sz == 1:
                        raise SelectError(f"produit octet en X-reg : {q!r}")
                    self._emit(f"{'exts' if self._signed_op(q.re) else 'extz'}{TAB}{_x}")
                else:
                    raise SelectError(f"ptr quad non géré (produit d'index): {q!r}")
            return
        if q.op in _ALU_REG and q.re is not None \
                and q.a2.kind == OperandKind.DEREF and q.a2.base is not None \
                and q.a1.kind != OperandKind.DEREF:
            _rd = self.reg(q.re)
            if _rd is None and q.re.kind == OperandKind.TEMP \
                    and q.re.raw in self._spill_off \
                    and getattr(self, "_gc_flag", False) \
                    and not self._coupe("V2_NO_ALU_MEM_SPILL"):
                _bx = self._ptr_reg.get(q.a2.base.raw) \
                    or self._X_OF.get(self.reg(q.a2.base) or "")
                _bb = self._banque_r16(self._XLOW16.get(_bx, "")) if _bx else None
                _r1b = self._banque_r16(self.reg(q.a1) or "")
                _w = next((w for w in ("HL", "BC", "DE", "WA")
                           if w != _bb and w != _r1b and not self._r16_habite(w, q)), None)
                if _w is not None:
                    _rd = _w
                    _b1 = self._operand_is_byte(q.a2) or self._is_byte(q.re)
                    _fin = (self._BYTE_REG[_w] if _b1 else
                            (self._X_OF[_w] if self._type_size(self._op_type(q.re)) == 4 else _w))
                    self._pending_post_store = (
                        self._spill_off[q.re.raw] + self._arg_depth, _fin)
            if _rd is not None:
                _byte = self._operand_is_byte(q.a2) or self._is_byte(q.re)
                _mem = self._deref_addr(q.a2.base)
                _tgt = self._BYTE_REG.get(_rd, _rd) if _byte else _rd
                if not _byte and _tgt in self._X_OF \
                        and self._type_size(self._op_type(q.re)) == 4 \
                        and not self._coupe("V2_NO_ALU_MEM_RESULTAT32"):
                    _tgt = self._X_OF[_tgt]
                _ra = self.reg(q.a1)
                _src = (self._BYTE_REG.get(_ra, _ra)
                        if (_byte and _ra is not None) else _ra)
                _l_mem = self._type_size(self._deref_type(q.a2)) or 0
                _sz_re = self._type_size(self._op_type(q.re)) or 0
                if _byte and not self._is_byte(q.re) and _sz_re in (2, 4) \
                        and _l_mem == 1 \
                        and not self._coupe("V2_NO_ALU_MEM_OCTET_LARGE"):
                    if q.op not in ("^", "|", "&") \
                            or self._deref_type(q.a2) in _SIGNED_TYPES:
                        raise SelectError(f"ptr quad non géré (octet vers large): {q!r}")
                    _w = _rd if _rd in self._X_OF else self._XLOWS.get(_rd, _rd)
                    if _w not in self._X_OF:
                        raise SelectError(f"ptr quad non géré (octet vers large): {q!r}")
                    _tw = self._X_OF[_w] if _sz_re == 4 else _w
                    _ra = self.reg(q.a1)
                    _sa = _ra
                    if _sa is not None and (_sa == _w or self._X_OF.get(_sa) == _tw
                                            or _sa == _tw):
                        _sa = _tw
                    if _sa != _tw:
                        if _sa is not None:
                            self._ld_ajuste(_tw, _sa, self._signed_op(q.a1))
                        else:
                            self._load_src_into(_tw, q.a1)
                    self._emit(f"{_ALU_REG[q.op]}{TAB}{self._BYTE_REG[_w]},{_mem}")
                    if q.op == "&":
                        self._emit(f"extz{TAB}{_w}")
                        if _sz_re == 4:
                            self._emit(f"extz{TAB}{_tw}")
                    self._flags_reg = None
                    return
                if _tgt in self._XLOWS and 0 < _l_mem < 4 \
                        and not self._coupe("V2_NO_ALU_MEM_ETROITE"):
                    if q.op not in ("^", "|", "&") or _l_mem != 2 \
                            or self._deref_type(q.a2) in _SIGNED_TYPES:
                        raise SelectError(f"ptr quad non géré (mémoire étroite): {q!r}")
                    if _src is not None and self._X_OF.get(_src) == _tgt:
                        _src = _tgt
                    if _src != _tgt:
                        if _src is not None:
                            self._ld_ajuste(_tgt, _src, self._signed_op(q.a1))
                        else:
                            self._load_src_into(_tgt, q.a1)
                    _bas = self._XLOWS[_tgt]
                    self._emit(f"{_ALU_REG[q.op]}{TAB}{_bas},{_mem}")
                    if q.op == "&":
                        self._emit(f"extz{TAB}{_tgt}")
                    self._flags_reg = None
                    return
                _famt = _tgt if _tgt.startswith("X") else (
                    self._X_OF.get(_tgt) or self._SUB_TO_X.get(_tgt))
                _fams_m = set(re.findall(r"\bX[A-Z]{2,3}\b", _mem))
                if _src != _tgt and _famt in _fams_m \
                        and not self._coupe("V2_NO_ALU_MEM_HORS_ADRESSE"):
                    _ra1 = self.reg(q.a1) or ""
                    _fa1 = _ra1 if _ra1.startswith("X") else (
                        self._X_OF.get(_ra1) or self._SUB_TO_X.get(_ra1))
                    _r16 = next((r for r in ("WA", "BC", "DE", "HL")
                                 if self._X_OF[r] not in _fams_m and self._X_OF[r] != _fa1
                                 and self._r16_libre_ici(q, r)), None)
                    if _r16 is None:
                        raise SelectError(f"ALU mémoire : pas de scratch hors {_mem}")
                    _sc = (self._X_OF[_r16] if _tgt.startswith("X")
                           else self._BYTE_REG[_r16] if _byte else _r16)
                    if _src is not None:
                        self._ld_ajuste(_sc, _src, self._signed_op(q.a1))
                    else:
                        self._load_src_into(_sc, q.a1)
                    self._emit(f"{_ALU_REG[q.op]}{TAB}{_sc},{_mem}")
                    self._emit(f"ld{TAB}{_tgt},{_sc}")
                    if _tgt.startswith("X") and q.re.kind == OperandKind.TEMP \
                            and not self._coupe("V2_NO_ALU_MEM32_NOTE"):
                        self._loaded_base[_tgt] = q.re.raw
                        self._noter_tenu(_tgt, q.re.raw)
                    self._flags_reg = None
                    return
                if _src != _tgt:
                    if _src is not None:
                        self._ld_ajuste(_tgt, _src, self._signed_op(q.a1))
                    else:
                        self._load_src_into(_tgt, q.a1)
                self._emit(f"{_ALU_REG[q.op]}{TAB}{_tgt},{_mem}")
                if _tgt.startswith("X") and q.re is not None \
                        and q.re.kind == OperandKind.TEMP \
                        and not self._coupe("V2_NO_ALU_MEM32_NOTE"):
                    self._loaded_base[_tgt] = q.re.raw
                    self._noter_tenu(_tgt, q.re.raw)
                self._flags_reg = None
                return
        if q.op in ("*", "/", "%") and self._emit_muldiv_memoire(q):
            return
        if q.op in ("<<", ">>") and q.a1.kind == OperandKind.DEREF \
                and q.a2 is not None and q.a2.kind not in (
                    OperandKind.IMM_U, OperandKind.IMM_RAW, OperandKind.IMM_LU,
                    OperandKind.IMM_L, OperandKind.DEREF) \
                and q.re is not None and q.re.kind == OperandKind.TEMP \
                and not self._coupe("V2_NO_DECALAGE_DEREF_VAR"):
            self._emit_shift(q)
            return
        raise SelectError(f"ptr quad non géré: {q!r}")

    def _emit_muldiv_memoire(self, q: Quad) -> bool:
        imm = (OperandKind.IMM_U, OperandKind.IMM_LU, OperandKind.IMM_RAW)
        if q.re is None or q.re.kind != OperandKind.TEMP:
            return False
        rd = self.reg(q.re)
        case = None
        if rd is None:
            if q.re.raw not in self._spill_off:
                return False
            rd = "WA"
            case = self._mem_or_reg(q.re, self._is_byte(q.re))
        a1, a2 = q.a1, q.a2
        d1 = a1.kind == OperandKind.DEREF and a1.base is not None
        d2 = a2.kind == OperandKind.DEREF and a2.base is not None
        if d1 == d2:
            return False
        if d1:
            if q.op != "*":
                return False
            a1, a2 = a2, a1
        mem = self._deref_addr(a2.base)
        if "None" in mem:
            return False
        if "XWA" in mem and a1.kind not in imm:
            return False
        signed = self._signed_op(q.a1) or self._signed_op(q.a2)
        byte = self._operand_is_byte(a2)
        res_byte = self._is_byte(q.re)
        mn = {"*": "mul", "/": "div", "%": "div"}[q.op] + ("s" if signed else "")
        if byte:
            if not res_byte and q.op != "*":
                return False
            if a1.kind in imm and q.op == "*":
                self._emit(f"ld{TAB}A,{mem}")
                self._emit(f"{mn}{TAB}WA,0x{(a1.index or 0) & 0xFF:x}")
            else:
                self._load_src_into("A", a1)
                if q.op != "*":
                    self._emit(f"{'exts' if signed else 'extz'}{TAB}WA")
                self._emit(f"{mn}{TAB}WA,{mem}")
            src = "W" if q.op == "%" else ("A" if res_byte else "WA")
            if q.op == "*" and res_byte and rd in self._BYTE_REG \
                    and q.re is not None and q.re.kind == OperandKind.TEMP \
                    and not self._coupe("V2_NO_PRODUIT_OCTET_DEREF") \
                    and self._produit_d_octets(q.re.raw):
                if rd != "WA":
                    self._emit(f"ld{TAB}{rd},WA")
                if case is not None:
                    self._emit(f"ld{TAB}{case},{self._BYTE_REG[rd]}")
                self._flags_reg = None
                return True
        else:
            if q.op != "*" or res_byte:
                return False
            if a1.kind in imm:
                self._emit(f"ld{TAB}WA,{mem}")
                self._emit(f"{mn}{TAB}XWA,0x{(a1.index or 0) & 0xFFFF:x}")
            else:
                self._load_src_into("WA", a1)
                self._emit(f"{mn}{TAB}XWA,{mem}")
            src = "WA"
        tgt = self._BYTE_REG.get(rd, rd) if res_byte else rd
        if tgt != src:
            self._emit(f"ld{TAB}{tgt},{src}")
        if case is not None:
            self._emit(f"ld{TAB}{case},{tgt}")
        self._flags_reg = None
        return True

    def _is_read_only_use(self, temp: Operand) -> bool:
        if temp is None or temp.kind != OperandKind.TEMP:
            return False
        name = temp.raw
        has_carg_use = False
        for bb in self.cfg.blocks:
            for it in bb.items:
                if isinstance(it, CallArg) and it.arg.kind == OperandKind.DEREF \
                        and it.arg.base is not None \
                        and it.arg.base.raw == name:
                    has_carg_use = True
                    continue
                if isinstance(it, Quad):
                    if it.a1.kind == OperandKind.DEREF and it.a1.base \
                            and it.a1.base.raw == name:
                        return False
                    if it.a2.kind == OperandKind.DEREF and it.a2.base \
                            and it.a2.base.raw == name:
                        continue
                    if it.op in ("&=", "|=", "^=", "+=", "-=") \
                            and it.a1.kind == OperandKind.DEREF \
                            and it.a1.base and it.a1.base.raw == name:
                        return False
        return has_carg_use

    @staticmethod
    def _control_reg(op: Operand) -> str | None:
        if op.kind != OperandKind.SYMBOL or not op.name:
            return None
        m = re.fullmatch(r"GCW(\d)", op.name)
        return f"DMAC{m.group(1)}" if m else None

    def _emit_assign(self, q: Quad) -> None:
        dst = q.a1
        src = q.a2
        if self._octet_lu_en_place(q):
            return
        _xp = getattr(self, "_produit32_de", {}).get(src.raw) \
            if src.kind == OperandKind.TEMP else None
        if _xp is not None and dst.kind == OperandKind.SYMBOL and dst.name \
                and _G_ALIAS.get(dst.name) is None \
                and (self._type_size(self._op_type(dst)) or 0) == 4 \
                and not self._coupe("V2_NO_PRODUIT16_ENTIER"):
            _t = self._x_tenu.get(_xp)
            if _t is not None and _t[0] == src.raw \
                    and self._x_ecrit.get(_xp, 0) == _t[1]:
                self._emit(f"ld{TAB}({dst.name}),{_xp}")
                self._flags_reg = None
                return
        if _xp is not None and dst.kind == OperandKind.TEMP \
                and not self._coupe("V2_NO_PRODUIT16_ENTIER"):
            _t = self._x_tenu.get(_xp)
            _dsz = self._type_size(self._op_type(dst)) or 0
            _rd = self.reg(dst)
            _xd = _rd if _rd in self._XLOW16 else self._X_OF.get(_rd or "")
            if _t is not None and _t[0] == src.raw \
                    and self._x_ecrit.get(_xp, 0) == _t[1] \
                    and _dsz in (2, 4) and _xd is not None:
                if _xd != _xp:
                    self._emit(f"ld{TAB}{_xd},{_xp}")
                self._ptr_reg[dst.raw] = _xd
                self._noter_tenu(_xd, dst.raw)
                self._loaded_base[_xd] = dst.raw
                if _dsz == 2:
                    self._produit32_de[dst.raw] = _xd
                self._hl_holds = None
                self._flags_reg = None
                return
        if (dst.kind == OperandKind.TEMP and src.kind == OperandKind.TEMP
                and src.raw in self._ptr_reg
                and self._type_size(self._op_type(dst)) == 4
                and self._type_size(self._op_type(src)) == 4
                and not self._jointure_sans_preuve(src, self._ptr_reg[src.raw])):
            self._ptr_reg.setdefault(dst.raw, self._ptr_reg[src.raw])
            if src.raw in self._ptr_offset:
                self._ptr_offset.setdefault(dst.raw, self._ptr_offset[src.raw])
            _xs = self._ptr_reg.get(dst.raw)
            _rd = self.reg(dst)
            _xd = _rd if _rd in self._XLOW16 else self._X_OF.get(_rd or "")
            _ivd = self.fl.intervals.get(dst.raw)
            _pos = self._pos_of_item.get(id(q))
            if (_xs in self._XLOW16 and _xd in self._XLOW16 and _xd != _xs
                    and not self._ptr_offset.get(dst.raw)
                    and not self._indexed_addr.get(src.raw)
                    and _ivd is not None and _pos is not None
                    and not self._coupe("V2_NO_ALIAS_COPIE_CONFLIT")):
                _bs = self._banque_r16(_xs)
                _conflit = any(
                    v not in (dst.raw, src.raw) and r is not None
                    and self._banque_r16(r) == _bs
                    and (jv := self.fl.intervals.get(v)) is not None
                    and jv.start <= _ivd.end and jv.end >= _pos
                    for v, r in self.alloc.mapping.items())
                if not _conflit and not self._coupe("V2_NO_ALIAS_COPIE_CONFLIT_CHAINE"):
                    _conflit = any(
                        v not in (dst.raw, src.raw) and xr == _xs
                        and (jv := self.fl.intervals.get(v)) is not None
                        and _pos < jv.start <= _ivd.end
                        for v, xr in self._ptr_reg.items())
                _xd_libre = not any(
                    v not in (dst.raw, src.raw) and r is not None
                    and self._banque_r16(r) == self._banque_r16(_xd)
                    and (jv := self.fl.intervals.get(v)) is not None
                    and jv.start < _ivd.end and jv.end > _pos
                    for v, r in list(self.alloc.mapping.items())
                    + list(self._ptr_reg.items()))
                if not _conflit and not self._coupe("V2_NO_ALIAS_COPIE_JOINTURE") \
                        and sum(1 for _bb in self.cfg.blocks for _q in _bb.items
                                if isinstance(_q, Quad)
                                and any(o.raw == dst.raw
                                        for o in self._definis_par(_q))) >= 2:
                    _conflit = _xd_libre = True
                if not _conflit and _xd_libre \
                        and not self._coupe("V2_NO_ALIAS_COPIE_LECTEUR_ETROIT"):
                    _conflit = any(
                        isinstance(_q, Quad) and _q.op == "="
                        and _q.a2 is not None and _q.a2.raw == dst.raw
                        and _q.a1 is not None
                        and (self._type_size(self._op_type(_q.a1)) or 4) < 4
                        for _bb in self.cfg.blocks for _q in _bb.items)
                if _conflit and _xd_libre:
                    self._emit(f"ld{TAB}{_xd},{_xs}")
                    self._ptr_reg[dst.raw] = _xd
                    self._noter_tenu(_xd, dst.raw)
                    self._loaded_base[_xd] = dst.raw
                    self._hl_holds = None
                    self._flags_reg = None
                    return
        def _src_is_volatile(s):
            if s.kind == OperandKind.SYMBOL and s.name and self.mod is not None:
                for g in self.mod.globals:
                    gname = g.name if g.name.startswith("_") else f"_{g.name}"
                    sname = s.name if s.name.startswith("_") else f"_{s.name}"
                    if gname == sname:
                        return g.type_ in getattr(self.mod, "qualified_types", {})
            if s.kind == OperandKind.DEREF and s.base is not None:
                return True
            return False
        if (dst.kind == OperandKind.TEMP and dst.raw not in self._used
                and not _src_is_volatile(src)):
            return
        if dst.kind == OperandKind.TEMP and dst.raw not in self._used \
                and src.kind in (OperandKind.SYMBOL, OperandKind.DEREF):
            byte = self._is_byte(dst) or self._operand_is_byte(src)
            if src.kind == OperandKind.SYMBOL and src.name:
                if byte:
                    self._emit(f"ld{TAB}A,({src.name})")
                else:
                    self._emit(f"ld{TAB}WA,({src.name})")
                self._hl_holds = None
                self._flags_reg = None
                return
        creg_src = self._control_reg(src)
        creg_dst = self._control_reg(dst)
        if creg_src is not None:
            sz = self._type_size(self._op_type(q.re)) or 2
            if dst.kind == OperandKind.RETREG:
                dr = "XHL" if sz >= 4 else ("HL" if sz >= 2 else "L")
            else:
                dr = self.reg(dst) or ("HL" if sz >= 2 else "L")
            self._emit(f"ldc{TAB}{dr},{creg_src}")
            self._hl_holds = None
            self._flags_reg = None
            return
        if creg_dst is not None:
            sz = self._type_size(self._op_type(src)) \
                or self._type_size(self._op_type(q.re)) or 2
            vr = "XWA" if sz >= 4 else ("WA" if sz >= 2 else "A")
            self._load_src_into(vr, src)
            self._emit(f"ldc{TAB}{creg_dst},{vr}")
            self._flags_reg = None
            return
        if dst.kind == OperandKind.RETREG:
            if self._is_u32(src) and src.kind in (OperandKind.TEMP,
                                                   OperandKind.LOCAL):
                xr = self._ptr_reg.get(src.raw)
                if xr is None:
                    r = self.reg(src)
                    if r is None:
                        self._load_u32_into("XHL", src)
                        return
                    xr = r if r.startswith("X") else self._X_OF.get(r, r)
                if xr != "XHL":
                    self._emit(f"ld{TAB}XHL,{xr}")
                return
            if self._ptr_reg.get(src.raw) == "XHL":
                return
            if src.raw in getattr(self, "_deref_u32_xwa", set()):
                self._emit(f"ld{TAB}XHL,{self._ptr_reg.get(src.raw, 'XWA')}")
                return
            if self._type_size(self._op_type(q.re)) == 4:
                self._load_u32_into("XHL", src)
                return
            if self._is_u32(src) \
                    and src.kind in (OperandKind.PARAM, OperandKind.SYMBOL):
                self._load_u32_into("XHL", src)
                return
            _agt = self._aggregate_size(self._op_type(q.re)) \
                if self._op_type(q.re) is not None else None
            if _agt in (3, 4) and not self._is_u32(q.re) \
                    and any(s.sid == self._resolve_type(self._op_type(q.re))
                            for s in self.mod.structs) \
                    and not _genv("V2_NO_PETIT_AGREGAT_REGISTRE"):
                self._load_u32_into("XHL", src)
                self._hl_holds = None
                return
            ret_reg = "L" if self._is_byte(q.re) else "HL"
            if src.kind in (OperandKind.TEMP, OperandKind.LOCAL) \
                    and self.reg(src) == "HL":
                if ret_reg == "HL" and self._operand_is_byte(src) \
                        and not self._coupe("V2_NO_RETOUR_OCTET_ETENDU") \
                        and not (src.kind == OperandKind.TEMP
                                 and self._produit_d_octets(src.raw)
                                 and not self._signed_op(q.re)):
                    ext = "exts" if self._signed_op(src) else "extz"
                    _der = self.out[-1].split(";")[0].strip() if self.out else ""
                    if _der.replace(" ", "\t") != f"{ext}\tHL":
                        self._emit(f"{ext}{TAB}HL")
                    self._hl_holds = None
                return
            if ret_reg == "HL" and self._operand_is_byte(src):
                self._load_src_into("L", src)
                ext = "exts" if self._signed_op(src) else "extz"
                self._emit(f"{ext}{TAB}HL")
                self._hl_holds = None
                return
            if ret_reg == "L" and not self._operand_is_byte(src) \
                    and not self._is_u32(src) \
                    and src.kind in (OperandKind.PARAM, OperandKind.SYMBOL):
                self._load_src_into("HL", src)
                self._hl_holds = None
                return
            self._load_src_into(ret_reg, src)
            return
        if dst.kind == OperandKind.SYMBOL and dst.name:
            if src.kind in (OperandKind.IMM_U, OperandKind.IMM_LU,
                            OperandKind.IMM_RAW):
                sz = self._type_size(self._op_type(q.re)) or 2
                if sz == 1:
                    self._emit(f"ldb{TAB}({dst.name}),"
                               f"0x{src.index & 0xFF:x}")
                    self._flags_reg = None
                    return
                if sz == 2:
                    self._emit(f"ldw{TAB}({dst.name}),"
                               f"0x{src.index & 0xFFFF:x}")
                    self._flags_reg = None
                    return
            sz_re = self._type_size(self._op_type(q.re)) or 2
            _src_mem = src.kind == OperandKind.SYMBOL or (
                not _genv("V2_NO_STORE_GLOBAL_LIBRE_PARAM")
                and (src.kind == OperandKind.PARAM
                     or (src.kind in (OperandKind.TEMP, OperandKind.LOCAL)
                         and self.reg(src) is None
                         and src.raw in self._spill_off))) or (
                not _genv("V2_NO_STORE_GLOBAL_LIBRE_REG")
                and src.kind in (OperandKind.TEMP, OperandKind.LOCAL)
                and self.reg(src) in ("BC", "DE", "HL", "B", "C", "D", "E",
                                      "H", "L"))
            if sz_re <= 2 and _src_mem \
                    and not _genv("V2_NO_STORE_GLOBAL_LIBRE") \
                    and self._r16_habite("WA", q):
                _w = next((w for w in ("BC", "DE", "HL")
                           if not self._r16_habite(w, q)), None)
                _r = (self._BYTE_REG[_w] if sz_re == 1 else _w) if _w else \
                    ("A" if sz_re == 1 else "WA")
                if _w is None:
                    self._emit(f"push{TAB}XWA")
                self._load_src_into(_r, src)
                self._emit(f"ld{TAB}({dst.name}),{_r}")
                if _w is None:
                    self._emit(f"pop{TAB}XWA")
                if _w == "HL" or _w is None:
                    self._hl_holds = None
                self._flags_reg = None
                return
            if sz_re == 1:
                self._load_src_into("A", src)
                self._emit(f"ld{TAB}({dst.name}),A")
            elif sz_re >= 4:
                if src.kind in (OperandKind.TEMP, OperandKind.LOCAL) \
                        and src.raw in self._ptr_reg:
                    self._emit(f"ld{TAB}({dst.name}),{self._ptr_reg[src.raw]}")
                else:
                    self._load_u32_into("XWA", src)
                    self._emit(f"ld{TAB}({dst.name}),XWA")
            else:
                _rs = self.reg(src) if src.kind == OperandKind.TEMP else None
                if (_rs in ("WA", "BC", "DE", "HL") and self._is_byte(src)
                        and not self._signed_op(dst)
                        and self._produit_d_octets(src.raw)
                        and not self._coupe("V2_NO_PRODUIT_OCTETS_STORE")):
                    if _rs != "WA":
                        self._emit(f"ld{TAB}WA,{_rs}")
                else:
                    self._load_src_into("WA", src)
                self._emit(f"ld{TAB}({dst.name}),WA")
            return
        if dst.kind == OperandKind.DEREF:
            raise SelectError("store via pointeur: TODO")
        if dst.kind == OperandKind.TEMP \
                and self._is_u32(dst) and dst.raw not in self._ptr_reg \
                and src.kind in (OperandKind.PARAM, OperandKind.SYMBOL,
                                  OperandKind.IMM_U, OperandKind.IMM_LU,
                                  OperandKind.IMM_L, OperandKind.IMM_RAW) \
                and not (self._is_byte(src)
                         and self._op_type(src) not in _SIGNED_TYPES):
            _u32x = "XHL"
            _occ = [v for v, _xr in self._ptr_reg.items()
                    if _xr == "XHL" and v != dst.raw]
            _occ_vivants = [v for v in _occ
                            if self._vies_se_chevauchent(v, dst.raw)]
            _xhl_propre = (self._X_OF.get(self.reg(dst) or "") == "XHL"
                           or self.reg(dst) == "XHL") and not _occ_vivants \
                and not self._coupe("V2_NO_U32X_GARDE_XHL_PROPRE")
            if _occ and not _xhl_propre and (self._scratch_hosts_live_vreg("HL", q)
                                             or _occ_vivants) \
                    and not any(self._alimente(dst.raw, v) for v in _occ):
                _rd = self.reg(dst)
                _xd0 = self._X_OF.get(_rd) if _rd else None
                if _xd0 and _xd0 != "XHL" \
                        and not self._coupe("V2_NO_U32X_REG_DST") \
                        and not self._r16_habite(self._XLOWS.get(_xd0, _xd0), q):
                    _u32x = _xd0
                else:
                    _cands = ("XWA", "XBC", "XDE", "XIX", "XIY", "XIZ")
                    if not self.fn.is_interrupt \
                            and not self._coupe("V2_NO_U32X_INDEX_SAUVE"):
                        _cands = tuple(c for c in _cands
                                       if c[1:] not in ("IX", "IY", "IZ")
                                       or self._ixyz_libre(c[1:]))
                    if not self._coupe("V2_NO_U32X_VIE_ENTIERE"):
                        _cands = tuple(c for c in _cands
                                       if self._x_libre_sur_la_vie(c, dst.raw)) + _cands
                    for _c in _cands:
                        if not self._scratch_hosts_live_vreg(
                                self._XLOWS.get(_c, _c), q):
                            _u32x = _c
                            break
            elif (not _occ or (not _occ_vivants
                               and not self._coupe("V2_NO_U32X_HL_OCC_MORT"))) \
                    and not self._coupe("V2_NO_U32X_HL_ALLOCATEUR") \
                    and not self._x_libre_sur_la_vie("XHL", dst.raw):
                _rd = self.reg(dst)
                _xd0 = self._X_OF.get(_rd, _rd) if _rd else None
                _cands = ((_xd0,) if _xd0 else ()) + ("XWA", "XBC", "XDE")
                _u32x = next((c for c in _cands if c in self._XLOWS and c != "XHL"
                              and self._x_libre_sur_la_vie(c, dst.raw)), _u32x)
                if _u32x == "XHL" and dst.raw in self._spill_off \
                        and self._r16_habite("HL", q) \
                        and not self._coupe("V2_NO_U32X_CASE_LIBRE_ICI"):
                    _u32x = next((c for c in ("XWA", "XBC", "XDE")
                                  if not self._r16_habite(self._XLOWS[c], q)), _u32x)
            _rdj = self.reg(dst)
            _xj = self._X_OF.get(_rdj, _rdj) if _rdj else None
            def _banc_libre_pour_dst(x):
                pos = self._pos_of_item.get(id(q))
                if pos is None:
                    return False
                b = self._banque_r16(self._XLOWS[x])
                lies = {o.raw for o in (q.a1, q.a2, q.re) if o is not None}
                for v, r in list(self.alloc.mapping.items()) + list(self._ptr_reg.items()):
                    if v in lies or r is None or self._banque_r16(r) != b:
                        continue
                    if r == _rdj and (v, r) in self.alloc.mapping.items():
                        continue
                    iv = self.fl.intervals.get(v)
                    if iv is not None and iv.start <= pos <= iv.end:
                        return False
                return True
            _multi = self._temp_multi_def(dst.raw)
            if _xj in self._XLOWS and _xj != _u32x \
                    and dst.raw not in self._spill_off \
                    and (_multi or not self._coupe("V2_NO_U32X_ALLOC_UNIQUE")) \
                    and not self._coupe("V2_NO_U32X_JONCTION_ALLOC") \
                    and (not self._r16_habite(self._XLOWS[_xj], q)
                         or (not _multi and _banc_libre_pour_dst(_xj))):
                _u32x = _xj
            self._load_u32_into(_u32x, src)
            self._ptr_reg.setdefault(dst.raw, _u32x)
            if self._ptr_reg.get(dst.raw) == _u32x \
                    and not _genv("V2_NO_ELARGI_TIENT_BASE"):
                self._loaded_base[_u32x] = dst.raw
            if dst.raw in self._spill_off \
                    and not self._coupe("V2_NO_U32X_IMM_CASE"):
                _off = self._spill_off[dst.raw] + self._arg_depth
                _s = _u32x if self._spill_slot_size(dst.raw) >= 4 \
                    else self._XLOW16.get(_u32x, _u32x)
                self._emit(f"ld{TAB}(XSP+0x{_off:x}),{_s}")
            self._flags_reg = None
            self._hl_holds = None
            return
        if dst.kind == OperandKind.TEMP \
                and self._is_u32(src) and not self._is_u32(dst) \
                and dst.raw not in self._ptr_reg \
                and src.kind == OperandKind.PARAM \
                and self._dst_only_used_as_return(dst.raw):
            self._load_u32_into("XHL", src)
            self._flags_reg = None
            self._hl_holds = None
            return
        dr = self.reg(dst)
        if dr is None and dst.kind == OperandKind.TEMP:
            only_param_compound = True
            seen_use = False
            for bb in self.cfg.blocks:
                for it in bb.items:
                    if not isinstance(it, Quad):
                        continue
                    ref_a1 = it.a1.kind == OperandKind.TEMP and it.a1.raw == dst.raw
                    ref_a2 = it.a2.kind == OperandKind.TEMP and it.a2.raw == dst.raw
                    if not (ref_a1 or ref_a2):
                        continue
                    if it.op == "=" and ref_a1:
                        continue
                    seen_use = True
                    if not (ref_a2 and it.op in ("+=", "-=", "&=", "|=", "^=")
                            and it.a1.kind == OperandKind.PARAM):
                        only_param_compound = False
                        break
                if not only_param_compound:
                    break
            if seen_use and only_param_compound \
                    and (dst.raw not in self._spill_off
                         or self._coupe("V2_NO_COPIE_COMPOSE_PARAM_SPILL")):
                return
        if dr is not None and dst.kind == OperandKind.PARAM \
                and dst.raw not in (self._a_param, self._c_param, self._e_param) \
                and dst.raw not in self.alloc.promoted_params \
                and not self._coupe("V2_NO_PARAM_ECRIT_PILE"):
            dr = None
        if dr is None and dst.kind == OperandKind.PARAM:
            off = self.param_off.get(dst.index, 4) + self._arg_depth
            byte = self._is_byte(dst)
            large = (self._type_size(self._op_type(dst)) or 2) >= 4
            if large:
                self._load_u32_into("XWA", src)
                self._emit(f"ld{TAB}(XSP+0x{off:x}),XWA")
                self._loaded_base.pop("XWA", None)
            elif src.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW,
                              OperandKind.IMM_LU, OperandKind.IMM_L):
                v = src.index & (0xFF if byte else 0xFFFF)
                self._emit(f"{'ldb' if byte else 'ldw'}{TAB}(XSP+0x{off:x}),0x{v:x}")
            else:
                reg = "A" if byte else "WA"
                if not self._coupe("V2_NO_PARAM_ECRIT_SANS_WA") \
                        and self._r16_habite("WA", q):
                    _sr = (self.reg(src) if src.kind in (OperandKind.TEMP, OperandKind.LOCAL)
                           and src.raw not in self._spill_off else None)
                    if _sr in self._BYTE_REG and _sr != "WA":
                        reg = self._BYTE_REG[_sr] if byte else _sr
                    elif _sr in ("IX", "IY", "IZ") and not byte:
                        reg = _sr
                    else:
                        _l = next((r for r in ("BC", "DE", "HL")
                                   if not self._r16_habite(r, q)), None)
                        if _l is not None:
                            reg = self._BYTE_REG[_l] if byte else _l
                            self._load_src_into(reg, src)
                    if reg not in ("A", "WA"):
                        self._emit(f"ld{TAB}(XSP+0x{off:x}),{reg}")
                        self._flags_reg = None
                        return
                self._load_src_into(reg, src)
                self._emit(f"ld{TAB}(XSP+0x{off:x}),{reg}")
            self._flags_reg = None
            return
        if dr is None and dst.raw in self._spill_off:
            off = self._spill_off[dst.raw] + self._arg_depth
            byte = self._is_byte(dst)
            if (self._type_size(self._op_type(dst)) or 2) >= 4 \
                    and not _genv("V2_NO_SPILL_COPIE4"):
                _xs = self._ptr_reg.get(src.raw) \
                    if src.kind in (OperandKind.TEMP, OperandKind.LOCAL) else None
                if _xs is None:
                    _xs = self._X_OF.get(self._scratch_hors_chaine_xwa(q, False),
                                         "XWA")
                    self._load_u32_into(_xs, src)
                    self._loaded_base.pop(_xs, None)
                self._emit(f"ld{TAB}(XSP+0x{off:x}),{_xs}")
                self._flags_reg = None
                return
            if src.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW,
                            OperandKind.IMM_LU, OperandKind.IMM_L):
                v = src.index & (0xFF if byte else 0xFFFF)
                self._emit(f"{'ldb' if byte else 'ldw'}{TAB}(XSP+0x{off:x}),0x{v:x}")
            else:
                reg = self._scratch_hors_chaine_xwa(q, byte)
                _abri = self._banque_r16(reg)
                if _abri is None or _genv("V2_NO_COPIE_SPILL_ABRITEE") \
                        or not self._r16_habite(_abri, q):
                    _abri = None
                else:
                    self._emit(f"push{TAB}{_abri}")
                    self._arg_depth += 2
                    off += 2
                _rs = self.reg(src) if src.kind in (
                    OperandKind.TEMP, OperandKind.LOCAL) else None
                if not byte and (_rs in ("WA", "BC", "DE", "HL") or (
                        _rs in ("IX", "IY", "IZ")
                        and not self._coupe("V2_NO_PRODUIT_OCTETS_INDEX"))) \
                        and reg in self._BYTE_REG \
                        and src.kind == OperandKind.TEMP \
                        and not self._signed_op(dst) \
                        and self._produit_d_octets(src.raw) \
                        and not self._coupe("V2_NO_PRODUIT_SPILL_MOT"):
                    if _rs != reg:
                        self._emit(f"ld{TAB}{reg},{_rs}")
                elif not byte and _rs and self._is_byte(src) \
                        and reg in self._BYTE_REG \
                        and not _genv("V2_NO_SPILL_ELARGI"):
                    _rb = self._BYTE_REG[reg]
                    _sb = self._BYTE_REG.get(_rs, _rs)
                    if _sb != _rb:
                        self._emit(f"ld{TAB}{_rb},{_sb}")
                    self._emit(f"{'exts' if self._signed_op(src) else 'extz'}"
                               f"{TAB}{reg}")
                elif not byte and _rs is None and self._is_byte(src) \
                        and reg in self._BYTE_REG \
                        and src.kind in (OperandKind.PARAM, OperandKind.SYMBOL,
                                         OperandKind.TEMP, OperandKind.LOCAL) \
                        and not self._coupe("V2_NO_SPILL_ELARGI_MEM"):
                    self._load_src_into(self._BYTE_REG[reg], src)
                    self._emit(f"{'exts' if self._signed_op(src) else 'extz'}"
                               f"{TAB}{reg}")
                else:
                    self._load_src_into(reg, src)
                self._emit(f"ld{TAB}(XSP+0x{off:x}),{reg}")
                if _abri is not None:
                    self._emit(f"pop{TAB}{_abri}")
                    self._arg_depth -= 2
            self._flags_reg = None
            return
        if dr is None:
            raise SelectError(f"assign dst non alloué: {dst.raw}")
        if dst.kind == OperandKind.TEMP:
            dr = self._detour_hors_chaine(dst.raw, dr)
        if self._is_byte(dst) and dr in self._BYTE_REG \
                and src.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW):
            self._emit(f"ld{TAB}{self._BYTE_REG[dr]},0x{src.index & 0xFF:x}")
            self._hl_holds = None
            self._flags_reg = None
            return
        if self._is_byte(dst) and dr in self._BYTE_REG and self._is_byte(src) \
                and src.kind in (OperandKind.PARAM, OperandKind.SYMBOL):
            self._emit_byte_load(self._BYTE_REG[dr], self._mem_or_reg(src, True))
            self._hl_holds = None
            self._flags_reg = None
            return
        if (self._is_byte(dst) and not self._is_byte(src)
                and not self._is_u32(src)
                and src.kind in (OperandKind.PARAM, OperandKind.SYMBOL,
                                 OperandKind.TEMP, OperandKind.LOCAL)):
            if (dst.kind == OperandKind.TEMP
                    and dr in ("HL", "WA", "BC", "DE")
                    and src.kind == OperandKind.PARAM
                    and self._dst_byte_only_used_as_return(dst.raw)):
                self._load_src_into(dr, src)
                self._hl_holds = dst.raw if dr == "HL" else None
                return
            ext = "exts" if self._signed_op(dst) else "extz"
            if self._wa_occupe(q):
                self._load_src_into(dr, src)
                self._emit(f"{ext}{TAB}{dr}")
                self._hl_holds = dst.raw if dr == "HL" else None
                return
            self._load_src_into("WA", src)
            if dr in self._BYTE_REG:
                self._emit(f"ld{TAB}{self._BYTE_REG[dr]},A")
                self._emit(f"{ext}{TAB}{dr}")
            else:
                self._emit(f"{ext}{TAB}WA")
                self._emit(f"ld{TAB}{dr},WA")
            self._hl_holds = dst.raw if dr == "HL" else None
            return
        if (self._is_u32(dst) and not self._is_u32(src) and self._is_byte(src)
                and self._op_type(src) not in _SIGNED_TYPES
                and (dr in ("WA", "BC", "DE", "HL") or dr in _X_TO_LO16)
                and src.kind in (OperandKind.TEMP, OperandKind.LOCAL,
                                 OperandKind.PARAM, OperandKind.SYMBOL)):
            _lo16 = dr if dr in ("WA", "BC", "DE", "HL") else _X_TO_LO16.get(dr)
            xreg = ("X" + _lo16) if _lo16 else None
            if xreg is not None:
                lo_byte = self._BYTE_REG[_lo16]
                src_r = self.reg(src)
                if src.kind in (OperandKind.TEMP, OperandKind.LOCAL) \
                        and src_r in self._BYTE_REG \
                        and self._BYTE_REG[src_r] == lo_byte \
                        and not self._coupe("V2_NO_ELARGI_OCTET_EN_PLACE"):
                    self._emit(f"extz{TAB}{_lo16}")
                    self._emit(f"extz{TAB}{xreg}")
                    self._zero_extended_xregs = getattr(
                        self, '_zero_extended_xregs', {})
                    self._zero_extended_xregs[dst.raw] = xreg
                    self._hl_holds = None
                    self._flags_reg = None
                    return
                self._emit(f"ld{TAB}{xreg},0x0")
                if src_r in self._BYTE_REG:
                    src_byte = self._BYTE_REG[src_r]
                    if src_byte != lo_byte:
                        self._emit(f"ld{TAB}{lo_byte},{src_byte}")
                elif src.kind == OperandKind.PARAM:
                    off = self.param_off.get(src.index, 4) + self._arg_depth
                    self._emit(f"ld{TAB}{lo_byte},(XSP+0x{off:x})")
                elif src.kind == OperandKind.SYMBOL and src.name:
                    self._emit(f"ld{TAB}{lo_byte},({src.name})")
                elif src.raw in self._spill_off \
                        and not _genv("V2_NO_PROMO_OCTET_SPILL"):
                    off = self._spill_off[src.raw] + self._arg_depth
                    self._emit(f"ld{TAB}{lo_byte},(XSP+0x{off:x})")
                self._zero_extended_xregs = getattr(
                    self, '_zero_extended_xregs', {})
                self._zero_extended_xregs[dst.raw] = xreg
                self._hl_holds = None
                self._flags_reg = None
                return
        _dst_signe = self._signed_op(dst) and not self._coupe("V2_NO_PRODUIT_OCTETS_SIGNE")
        if (not self._is_byte(dst) and not self._is_u32(dst)
                and src.kind == OperandKind.TEMP and self._is_byte(src)
                and not _genv("V2_NO_PRODUIT_OCTETS_ENTIER")
                and not _dst_signe
                and self._produit_d_octets(src.raw)):
            sr = self.reg(src)
            _sr_mot = sr in self._BYTE_REG or (
                sr in ("IX", "IY", "IZ") and not self._coupe("V2_NO_PRODUIT_OCTETS_INDEX"))
            if _sr_mot and dr in self._BYTE_REG:
                if sr != dr:
                    self._emit(f"ld{TAB}{dr},{sr}")
                self._hl_holds = dst.raw if dr == "HL" else None
                self._flags_reg = None
                return
            _mcase = (self._mem_or_reg(src, True)
                      if dr in self._BYTE_REG and src.raw in self._spill_off else "")
            if _mcase.startswith("(XSP") and src.raw[:1] == "T" \
                    and not self._coupe("V2_NO_PRODUIT_OCTETS_CASE_MOT"):
                self._emit(f"ld{TAB}{dr},{_mcase}")
                self._hl_holds = dst.raw if dr == "HL" else None
                self._flags_reg = None
                return
        if (not self._is_byte(dst) and not self._is_u32(dst)
                and self._is_byte(src) and dr in self._BYTE_REG
                and src.kind in (OperandKind.PARAM, OperandKind.SYMBOL,
                                 OperandKind.TEMP, OperandKind.LOCAL)):
            sr = (self.reg(src)
                  if src.kind in (OperandKind.TEMP, OperandKind.LOCAL) else None)
            if sr in ("IX", "IY"):
                if sr != dr:
                    self._emit(f"ld{TAB}{dr},{sr}")
                ext = "exts" if self._signed_op(src) else "extz"
                self._emit(f"{ext}{TAB}{dr}")
                self._hl_holds = dst.raw if dr == "HL" else None
                return
            self._emit_byte_load(self._BYTE_REG[dr], self._mem_or_reg(src, True))
            ext = "exts" if self._signed_op(src) else "extz"
            self._emit(f"{ext}{TAB}{dr}")
            self._hl_holds = dst.raw if dr == "HL" else None
            return
        _dr_ok = ("WA", "BC", "DE", "HL") if self._coupe("V2_NO_ELARGI16_INDEX") \
            else ("WA", "BC", "DE", "HL", "IX", "IY", "IZ")
        if (self._is_u32(dst) and not self._is_u32(src)
                and not self._is_byte(src)
                and dr in _dr_ok
                and src.kind in (OperandKind.TEMP, OperandKind.LOCAL,
                                 OperandKind.PARAM, OperandKind.SYMBOL)):
            self._load_src_into(dr, src)
            ext = "exts" if self._signed_op(src) else "extz"
            self._emit(f"{ext}{TAB}X{dr}")
            if dst.kind == OperandKind.TEMP and not self._coupe("V2_NO_ELARGI16_ANNONCE"):
                self._ptr_reg[dst.raw] = f"X{dr}"
                self._noter_tenu(f"X{dr}", dst.raw)
                self._loaded_base[f"X{dr}"] = dst.raw
            self._hl_holds = None
            self._flags_reg = None
            return
        if (src.kind in (OperandKind.IMM_LU, OperandKind.IMM_L)
                and dr in self._X_OF
                and self._type_size(self._op_type(dst)) == 4):
            _xr = self._ptr_reg.get(dst.raw)
            self._load_src_into(_xr if (_xr and _xr.startswith("X"))
                                else self._X_OF[dr], src)
            self._hl_holds = None
            self._flags_reg = None
            return
        _tdst = self._type_size(self._op_type(dst)) or 0
        _tsrc = self._type_size(self._op_type(src)) or 0
        _tsrc_ok = _tsrc == 2 or (_tsrc == 1
                                  and not _genv("V2_NO_ELARGI_OCTET_U32"))
        if (_tdst == 4 and _tsrc_ok and dr in self._X_OF
                and src.kind in (OperandKind.TEMP, OperandKind.LOCAL,
                                 OperandKind.PARAM, OperandKind.SYMBOL)):
            _xr = self._ptr_reg.get(dst.raw)
            _xd = _xr if (_xr and _xr.startswith("X")) else self._X_OF[dr]
            _lo = self._XLOWS.get(_xd, dr)
            _ext = 'exts' if self._signed_op(src) else 'extz'
            _lo8 = self._BYTE_REG.get(_lo) or {"IX": "IXL", "IY": "IYL",
                                               "IZ": "IZL"}.get(_lo)
            if _tsrc == 1 and _lo8 and not _genv("V2_NO_ELARGI_OCTET_X"):
                self._load_src_into(_lo8, src)
                self._emit(f"{_ext}{TAB}{_lo}")
            else:
                self._load_src_into(_lo, src)
            self._emit(f"{_ext}{TAB}{_xd}")
            if not _genv("V2_NO_ELARGI_TIENT_BASE"):
                self._loaded_base[_xd] = dst.raw
                if not self._coupe("V2_NO_A2_DEJA_ETENDU"):
                    self._noter_tenu(_xd, dst.raw)
            self._hl_holds = None
            self._flags_reg = None
            return
        if (_tdst == 4 and _tsrc == 4 and dr in self._X_OF
                and dst.kind == OperandKind.TEMP
                and src.kind in (OperandKind.TEMP, OperandKind.LOCAL)
                and (src.raw in self._ptr_reg or src.raw in self._spill_off)
                and not _genv("V2_NO_COPIE_U32")):
            _xr = self._ptr_reg.get(dst.raw)
            _xd = _xr if (_xr and _xr.startswith("X")) else self._X_OF[dr]
            self._load_src_into(_xd, src)
            self._ptr_reg[dst.raw] = _xd
            self._loaded_base.pop(_xd, None)
            self._hl_holds = None
            self._flags_reg = None
            return
        if (_tdst == 4 and _tsrc == 4 and dr in self._X_OF
                and dst.kind == OperandKind.TEMP
                and src.kind == OperandKind.SYMBOL and src.name
                and _G_ALIAS.get(src.name) is None
                and not _genv("V2_NO_COPIE_PTR_GLOBAL")):
            _xr = self._ptr_reg.get(dst.raw)
            _xd = _xr if (_xr and _xr.startswith("X")) else self._X_OF[dr]
            self._emit(f"ld{TAB}{_xd},({src.name})")
            self._ptr_reg[dst.raw] = _xd
            self._loaded_base.pop(_xd, None)
            self._hl_holds = None
            self._flags_reg = None
            return
        if dst.kind == OperandKind.TEMP and dr in ("XWA", "XBC", "XDE", "XHL") \
                and dst.raw not in self._ptr_reg \
                and dst.raw not in self._temp_override \
                and not self._coupe("V2_NO_COPIE_X_HORS_CHAINE"):
            _pos = self._pos_of_item.get(id(q))
            _lo = self._banque_r16(dr)
            _src_raw = src.raw if src.kind in (OperandKind.TEMP,
                                               OperandKind.LOCAL) else None
            if _pos is not None and any(
                    v != dst.raw and v != _src_raw and xr
                    and self._banque_r16(xr) == _lo
                    and self.alloc.mapping.get(v) is None
                    and (iv := self.fl.intervals.get(v)) is not None
                    and iv.start < _pos < iv.end
                    for v, xr in self._ptr_reg.items()):
                _x = self._x_libre_sur_vie(q, {_lo})
                if _x is not None:
                    self._temp_override[dst.raw] = _x
                    dr = _x
                elif self._partager_registre_source(q):
                    return
        if src.kind == OperandKind.TEMP and dr is not None \
                and not self._ptr_offset.get(src.raw) \
                and not self._indexed_addr.get(src.raw) \
                and not self._coupe("V2_NO_COPIE_DEPUIS_CHAINE"):
            _xs = self._ptr_reg.get(src.raw)
            _rs = self.reg(src)
            _t = self._x_tenu.get(_xs) if _xs else None
            _tenu = (_t is not None and _t[0] == src.raw
                     and self._x_ecrit.get(_xs, 0) == _t[1])
            if not _tenu and _xs in self._XLOW16 \
                    and not self._coupe("V2_NO_COPIE_CHAINE_JOINTURE"):
                _tenu = self._defs_toutes_dans(src.raw, _xs)
            if _xs in self._XLOW16 and _tenu \
                    and self._banque_r16(_rs) != self._banque_r16(_xs) \
                    and self._banque_r16(dr) != self._banque_r16(_xs):
                if dr in self._XLOW16:
                    self._emit(f"ld{TAB}{dr},{_xs}")
                    if self._ptr_reg.get(dst.raw) == dr \
                            and not self._coupe("V2_NO_PLIE_CHAMP_PROUVE"):
                        self.__dict__.setdefault("_defs_xreg", {}).setdefault(
                            dst.raw, []).append(dr)
                    if dst.kind == OperandKind.TEMP \
                            and self._ptr_reg.get(dst.raw) not in (None, dr) \
                            and not self._coupe("V2_NO_COPIE_CHAINE_DEST_NOTEE"):
                        self._ptr_reg[dst.raw] = dr
                        self._ptr_offset.pop(dst.raw, None)
                        self._noter_tenu(dr, dst.raw)
                        self._loaded_base[dr] = dst.raw
                    return
                if dr in self._X_OF:
                    self._emit(f"ld{TAB}{dr},{self._XLOW16[_xs]}")
                    return
        _rs32 = self.reg(src) if src.kind == OperandKind.TEMP else None
        if _rs32 in self._XLOW16 and not self._coupe("V2_NO_COPIE_U32_SRC_X"):
            _rs32 = self._XLOW16[_rs32]
        if dr in self._X_OF and _rs32 in self._X_OF \
                and dst.kind == OperandKind.TEMP and _rs32 != dr \
                and self._type_size(self._op_type(dst)) == 4 \
                and self._type_size(self._op_type(src)) == 4 \
                and not self._is_ptr_type(self._op_type(dst)) \
                and self._loaded_base.get(self._X_OF[_rs32]) in (src.raw, None) \
                and not self._coupe("V2_NO_COPIE_U32_ENTIERE"):
            self._emit(f"ld{TAB}{self._X_OF[dr]},{self._X_OF[_rs32]}")
            self._loaded_base[self._X_OF[dr]] = dst.raw
            self._noter_tenu(self._X_OF[dr], dst.raw)
            return
        if src.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW) \
                and dst.kind == OperandKind.TEMP and dr in self._X_OF \
                and self._type_size(self._op_type(dst)) == 4 \
                and not self._coupe("V2_NO_IMM_U32_DST_R16"):
            _v = src.index & 0xFFFF
            self._emit(f"ld{TAB}{self._X_OF[dr]},0x{_v:x}",
                       comment=str(src.index) if src.index >= 10 else "")
            self._loaded_base[self._X_OF[dr]] = dst.raw
            self._noter_tenu(self._X_OF[dr], dst.raw)
            return
        self._load_src_into(dr, src)
        if dr == "HL":
            self._hl_holds = dst.raw

    def _partager_registre_source(self, q: Quad) -> bool:
        dst, src = q.a1, q.a2
        if src.kind not in (OperandKind.TEMP, OperandKind.LOCAL):
            return False
        sx = self._ptr_reg.get(src.raw) or self.reg(src)
        if sx not in self._XLOW16:
            return False
        ivd = self.fl.intervals.get(dst.raw)
        ivs = self.fl.intervals.get(src.raw)
        if ivd is None or ivs is None or ivd.end - ivd.start > 2 \
                or ivs.start > ivd.start or ivs.end < ivd.end:
            return False
        lecteurs = []
        for it in self.fn.body:
            if not isinstance(it, Quad) or it is q:
                continue
            for o in (it.a1, it.a2):
                if o is None:
                    continue
                if (o.kind == OperandKind.TEMP and o.raw == dst.raw) or (
                        o.kind == OperandKind.DEREF and o.base is not None
                        and o.base.raw == dst.raw):
                    lecteurs.append((it, o))
        if len(lecteurs) != 1:
            return False
        it, o = lecteurs[0]
        if not ((it.op == "ADDR" and o is it.a1 and o.kind == OperandKind.DEREF)
                or (it.op == "=" and o is it.a2
                    and o.kind == OperandKind.TEMP)):
            return False
        self._temp_override[dst.raw] = sx
        return True

    def _dst_only_used_as_return(self, raw: str) -> bool:
        used_as_ret = 0
        for bb in self.cfg.blocks:
            for it in bb.items:
                if not isinstance(it, Quad):
                    continue
                if it.a2.kind in (OperandKind.TEMP, OperandKind.LOCAL) \
                        and it.a2.raw == raw:
                    if it.op == "=" and it.a1.kind == OperandKind.RETREG:
                        used_as_ret += 1
                    else:
                        return False
                if it.op != "=" and it.a1.kind in (OperandKind.TEMP,
                                                    OperandKind.LOCAL) \
                        and it.a1.raw == raw:
                    return False
                for o in (it.a1, it.a2):
                    if o.kind == OperandKind.DEREF and o.base \
                            and o.base.raw == raw:
                        return False
        for bb in self.cfg.blocks:
            for it in bb.items:
                if hasattr(it, "arg"):
                    if it.arg.kind in (OperandKind.TEMP, OperandKind.LOCAL) \
                            and it.arg.raw == raw:
                        return False
                    if it.arg.kind == OperandKind.DEREF and it.arg.base \
                            and it.arg.base.raw == raw:
                        return False
        return used_as_ret >= 1

    def _dst_byte_only_used_as_return(self, raw: str) -> bool:
        used_as_ret = 0
        for bb in self.cfg.blocks:
            for it in bb.items:
                if not isinstance(it, Quad):
                    continue
                if it.a2.kind in (OperandKind.TEMP, OperandKind.LOCAL) \
                        and it.a2.raw == raw:
                    if it.op == "=" and it.a1.kind == OperandKind.RETREG \
                            and it.re is not None \
                            and self._is_byte(it.re):
                        used_as_ret += 1
                    else:
                        return False
                if it.op != "=" and it.a1.kind in (OperandKind.TEMP,
                                                    OperandKind.LOCAL) \
                        and it.a1.raw == raw:
                    return False
                for o in (it.a1, it.a2):
                    if o.kind == OperandKind.DEREF and o.base \
                            and o.base.raw == raw:
                        return False
        for bb in self.cfg.blocks:
            for it in bb.items:
                if hasattr(it, "arg"):
                    if it.arg.kind in (OperandKind.TEMP, OperandKind.LOCAL) \
                            and it.arg.raw == raw:
                        return False
                    if it.arg.kind == OperandKind.DEREF and it.arg.base \
                            and it.arg.base.raw == raw:
                        return False
        return used_as_ret >= 1

    def _octet_lu_en_place(self, q: Quad) -> bool:
        dst, src = q.a1, q.a2
        if dst is None or src is None or dst.kind != OperandKind.TEMP \
                or src.kind not in (OperandKind.TEMP, OperandKind.LOCAL, OperandKind.PARAM) \
                or not self._is_byte(dst) \
                or (self._type_size(self._op_type(src)) or 1) < 2 \
                or self._coupe("V2_NO_OCTET_LU_EN_PLACE"):
            return False
        rs = self._reg_effectif(src)
        lo = self._BYTE_REG.get(_X_TO_LO16.get(rs, rs)) if rs else None
        if lo is None:
            return False
        suiv, n = None, 0
        for bb in self.cfg.blocks:
            for k, it in enumerate(bb.items):
                if it is q and k + 1 < len(bb.items):
                    suiv = bb.items[k + 1]
                for o in (getattr(it, "a1", None), getattr(it, "a2", None),
                          getattr(it, "cond", None), getattr(it, "arg", None)):
                    if isinstance(o, Operand) and (o.raw == dst.raw or (
                            o.kind == OperandKind.DEREF and o.base is not None
                            and o.base.raw == dst.raw)):
                        n += 1
        if not (isinstance(suiv, Quad) and suiv.op == "&" and suiv.a1 is not None
                and suiv.a1.raw == dst.raw and suiv.a2 is not None
                and suiv.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW)
                and n == 2):
            return False
        _rr = self.reg(suiv.re) if suiv.re is not None else None
        _rx = self._ptr_reg.get(suiv.re.raw) if suiv.re is not None else None
        _bs = self._banque_r16(_X_TO_LO16.get(rs, rs))
        if (_rr and self._banque_r16(_rr) == _bs) or (_rx and self._banque_r16(_rx) == _bs):
            return False
        self._temp_override[dst.raw] = lo
        return True

    def _next_uses_flag_of(self, q: Quad) -> bool:
        if q.re is None or q.re.kind not in (OperandKind.TEMP,
                                              OperandKind.LOCAL,
                                              OperandKind.PARAM):
            return False
        tracked = {q.re.raw}
        if q.op in ("+=", "-=") and q.a1.kind in (OperandKind.TEMP,
                                                   OperandKind.LOCAL,
                                                   OperandKind.PARAM):
            tracked.add(q.a1.raw)
        for bb in self.cfg.blocks:
            try:
                idx = bb.items.index(q)
            except ValueError:
                continue
            for it in bb.items[idx + 1:]:
                if not isinstance(it, Quad) and not isinstance(it, Branch):
                    continue
                if isinstance(it, Branch):
                    if it.cond is not None and it.cond.raw in tracked:
                        return True
                    continue
                if it.op in ("==", "!=") \
                        and it.a1.raw in tracked \
                        and it.a2.kind in (OperandKind.IMM_U,
                                            OperandKind.IMM_RAW,
                                            OperandKind.IMM_LU) \
                        and (it.a2.index or 0) == 0:
                    return True
                if it.op == "=" and it.a2.raw in tracked \
                        and it.a1.kind in (OperandKind.TEMP,
                                            OperandKind.LOCAL,
                                            OperandKind.PARAM):
                    tracked.add(it.a1.raw)
                    continue
                if it.a1.kind in (OperandKind.TEMP,
                                   OperandKind.LOCAL,
                                   OperandKind.PARAM) \
                        and it.a1.raw in tracked \
                        and it.op not in ("==", "!="):
                    tracked.discard(it.a1.raw)
            return False
        return False

    def _emit_u32_mem_operand(self, op: Operand) -> str | None:
        if op.kind == OperandKind.PARAM:
            if self._type_size(self._op_type(op)) != 4:
                return None
            return f"(XSP+0x{self.param_off.get(op.index, 4) + self._arg_depth:x})"
        if op.kind == OperandKind.SYMBOL and op.name:
            if self._type_size(self._op_type(op)) != 4:
                return None
            return f"({op.name})"
        if op.kind == OperandKind.LOCAL:
            xr = self._ptr_reg.get(op.raw) or self.alloc.reg(op.raw)
            if xr and xr.startswith("X"):
                return xr
            if op.raw in self._spill_off:
                off = self._spill_off[op.raw] + self._arg_depth
                return f"(XSP+0x{off:x})"
        return None

    def _reg_effectif(self, op):
        raw = getattr(op, "raw", None)
        if raw is not None:
            x = self._ptr_reg.get(raw)
            if x is not None:
                return _X_TO_LO16.get(x, x)
        return self.reg(op)

    def _emit_binop(self, q: Quad) -> None:
        if q.op in ("^", "-", "&", "|") and q.a1.raw == q.a2.raw \
                and q.a1.kind == q.a2.kind \
                and not self._is_u32(q.re):
            rr = self.reg(q.re)
            if rr is not None:
                byte_dst = self._is_byte(q.re) and rr in self._BYTE_REG
                target = self._BYTE_REG[rr] if byte_dst else rr
                if q.op in ("^", "-"):
                    self._emit(f"ld{TAB}{target},0x0")
                    self._flags_reg = None
                    return
                if q.op in ("&", "|"):
                    if self._reg_effectif(q.a1) != rr:
                        self._load_src_into(target, q.a1)
                    self._flags_reg = None
                    return
        _k_a2 = (OperandKind.TEMP, OperandKind.LOCAL) + (
            () if self._coupe("V2_NO_IMM32_GAUCHE") else (OperandKind.PARAM,))
        if q.op in ("+", "&", "|", "^") \
                and q.a1.kind == OperandKind.IMM_LU \
                and q.a2.kind in _k_a2 \
                and (self._is_u32(q.a2)
                     or self._type_size(self._op_type(q.a2)) == 4):
            q = self._permute(q)
        if q.op == "+" \
                and q.a1.kind in (OperandKind.TEMP, OperandKind.LOCAL,
                                  OperandKind.PARAM) \
                and q.a2.kind in (OperandKind.TEMP, OperandKind.LOCAL,
                                  OperandKind.PARAM) \
                and (self._type_size(self._op_type(q.a1)) or 2) <= 2 \
                and not self._is_byte(q.a1) \
                and self._is_ptr_type(self._op_type(q.a2)) \
                and self._is_ptr_type(self._op_type(q.re)):
            q = self._permute(q)
        if q.op == "+" and q.re is not None and q.re.kind == OperandKind.TEMP \
                and self._is_ptr_type(self._op_type(q.re)):
            _imm = (OperandKind.IMM_U, OperandKind.IMM_LU, OperandKind.IMM_L,
                    OperandKind.IMM_RAW)
            _ci = [o for o in (q.a1, q.a2) if o.kind in _imm]
            _vi = [o for o in (q.a1, q.a2)
                   if o.kind in (OperandKind.TEMP, OperandKind.LOCAL,
                                 OperandKind.PARAM)]
            if len(_ci) == 1 and len(_vi) == 1 \
                    and (self._type_size(self._op_type(_vi[0])) or 2) <= 2 \
                    and not self._is_byte(_vi[0]):
                _rd = self.reg(q.re)
                _acc = self._ptr_reg.get(q.re.raw) \
                    or (self._X_OF.get(_rd, _rd) if _rd else None)
                if _acc and _acc.startswith("X") and _acc in self._XLOW16:
                    self._load_src_into(self._XLOW16[_acc], _vi[0])
                    self._emit(f"{'exts' if self._signed_op(_vi[0]) else 'extz'}"
                               f"{TAB}{_acc}")
                    _v = (_ci[0].index or 0) & 0xFFFFFFFF
                    if _v:
                        self._emit(f"add{TAB}{_acc},0x{_v:x}")
                    self._ptr_reg[q.re.raw] = _acc
                    self._flags_reg = None
                    return
        if self._is_byte(q.re) and q.op in _ALU_REG:
            rr = self.reg(q.re)
            if rr is None and q.re.kind == OperandKind.TEMP:
                rr = self._scratch_resultat_spille(q)
                _scb = self._BYTE_REG.get(rr, "A")
                if q.re.raw in self._spill_off:
                    self._pending_post_store = (
                        self._spill_off[q.re.raw] + self._arg_depth, _scb)
                else:
                    self._temp_override[q.re.raw] = _scb
            elif not self._coupe("V2_NO_OCTET_HORS_CHAINE"):
                rr = self._resultat_hors_chaine(q, rr, wa_ok=True)
            lo = self._BYTE_REG.get(rr)
            if lo is None:
                raise SelectError(f"byte binop sans reg bas: {rr}")
            a1r = self._reg_effectif(q.a1)
            try:
                _a2b = self._byte_operand(q.a2)
            except Exception:
                _a2b = None
            _x2p = self._x_prouve(q.a2)
            if _x2p in self._XLOW16 and not self._coupe("V2_NO_A2_OCTET_CHAINE") \
                    and self._BYTE_REG.get(self._XLOW16[_x2p]):
                _a2b = self._BYTE_REG[self._XLOW16[_x2p]]
            _adr_r16 = ()
            if _a2b is not None and _a2b.startswith("(") \
                    and not _genv("V2_NO_LO_HORS_ADRESSE_A2"):
                _inv = {v: k for k, v in self._BYTE_REG.items()}
                _adr_r16 = tuple({self._XLOWS.get(t) or _inv.get(t) or t
                                  for t in re.findall(r"[A-Z]+", _a2b)})
            _a2_adr_lo = rr in _adr_r16
            if (_a2b == lo or _a2_adr_lo) and q.op in _ALU_REG:
                if a1r is not None:
                    _a1b = self._octet_de(a1r)
                elif q.a1.kind == OperandKind.PARAM:
                    _a1b = (f"(XSP+0x{self.param_off.get(q.a1.index, 4) + self._arg_depth:x})")
                elif q.a1.kind == OperandKind.SYMBOL and q.a1.name:
                    _a1b = f"({q.a1.name})"
                else:
                    _a1b = self._byte_operand(q.a1)
                if q.op in ("+", "&", "|", "^") and _a1b != lo \
                        and not _a2_adr_lo:
                    self._emit(f"{_ALU_REG[q.op]}{TAB}{lo},{_a1b}")
                    self._flags_reg = rr
                    self._hl_holds = None
                    return
                _sc16 = self._safe_scratch(evite=(rr, self.reg(q.a2)) + _adr_r16,
                                           q=q)
                _scb = self._BYTE_REG.get(_sc16)
                if _scb is not None and _scb != lo and _a1b != _scb \
                        and _sc16 not in _adr_r16:
                    _abri = None
                    if self._r16_habite(_sc16, q) \
                            and not self._coupe("V2_NO_ABRI_SCRATCH_OCTET"):
                        _abri = _sc16
                        self._emit(f"push{TAB}{_abri}")
                        self._arg_depth += 2

                        def _dec(s):
                            return re.sub(r"\(XSP\+0x([0-9a-f]+)\)",
                                          lambda m: f"(XSP+0x{int(m.group(1), 16) + 2:x})", s)
                        _a1b = _dec(_a1b)
                        _a2b = _dec(_a2b) if _a2b else _a2b
                    self._emit(f"ld{TAB}{_scb},{_a1b}")
                    self._emit(f"{_ALU_REG[q.op]}{TAB}{_scb},"
                               f"{_a2b if _a2_adr_lo else lo}")
                    self._emit(f"ld{TAB}{lo},{_scb}")
                    if _abri is not None:
                        self._arg_depth -= 2
                        self._emit(f"pop{TAB}{_abri}")
                    self._flags_reg = None
                    self._hl_holds = None
                    return
            if a1r is not None:
                src_lo = self._octet_de(a1r)
                if src_lo != lo:
                    self._emit(f"ld{TAB}{lo},{src_lo}")
            elif q.a1.kind == OperandKind.PARAM:
                self._emit(f"ld{TAB}{lo},(XSP+0x"
                           f"{self.param_off.get(q.a1.index, 4) + self._arg_depth:x})")
            elif q.a1.kind == OperandKind.SYMBOL and q.a1.name:
                self._emit(f"ld{TAB}{lo},({q.a1.name})")
            else:
                self._emit(f"ld{TAB}{lo},{self._byte_operand(q.a1)}")
            if q.op in ("+", "-") \
                    and q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW) \
                    and q.a2.index is not None \
                    and 1 <= (q.a2.index & 0xFF) <= 8 \
                    and not self._next_uses_flag_of(q):
                mnem = "inc" if q.op == "+" else "dec"
                self._emit(f"{mnem}{TAB}0x{q.a2.index & 0xFF:x},{lo}")
                self._flags_reg = None
                self._hl_holds = None
                return
            if q.op in ("|", "&") \
                    and q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW) \
                    and q.a2.index is not None \
                    and not self._next_uses_flag_of(q):
                imm = q.a2.index & 0xFF
                if q.op == "|" and imm != 0 and (imm & (imm - 1)) == 0:
                    bit = imm.bit_length() - 1
                    self._emit(f"set{TAB}0x{bit:x},{lo}")
                    self._flags_reg = None
                    self._hl_holds = None
                    return
                if q.op == "&":
                    inv = (~imm) & 0xFF
                    if inv != 0 and (inv & (inv - 1)) == 0:
                        bit = inv.bit_length() - 1
                        self._emit(f"res{TAB}0x{bit:x},{lo}")
                        self._flags_reg = None
                        self._hl_holds = None
                        return
            _a2b = self._byte_operand(q.a2)
            _x2 = self._x_prouve(q.a2)
            if _x2 in self._XLOW16 and not self._coupe("V2_NO_A2_OCTET_CHAINE"):
                _l2 = self._XLOW16[_x2]
                if self._BYTE_REG.get(_l2):
                    _a2b = self._BYTE_REG[_l2]
            if _a2b in self._XLOW16 and not self._coupe("V2_NO_A2_OCTET_FORME_X"):
                _l2 = self._XLOW16[_a2b]
                _a2b = self._BYTE_REG.get(_l2) or {"IX": "IXL", "IY": "IYL",
                                                    "IZ": "IZL"}.get(_l2, _a2b)
            self._emit(f"{_ALU_REG[q.op]}{TAB}{lo},{_a2b}")
            self._flags_reg = rr
            self._hl_holds = None
            return
        _taille4 = lambda o: self._is_u32(o) \
            or self._type_size(self._op_type(o)) == 4
        if q.op == "+" and q.re is not None and _taille4(q.re) \
                and q.a1.kind in (OperandKind.TEMP, OperandKind.LOCAL,
                                  OperandKind.PARAM) \
                and q.a2 is not None and not _taille4(q.a1) \
                and _taille4(q.a2) \
                and not self._coupe("V2_NO_PTR_PLUS_COURT_32"):
            q.a1, q.a2 = q.a2, q.a1
            try:
                return self._emit_binop(q)
            finally:
                q.a1, q.a2 = q.a2, q.a1
        _a1x = self._ptr_reg.get(q.a1.raw)
        _acc = _a1x if (_a1x or "").startswith("X") else "XHL"
        a1_size4 = self._is_u32(q.a1) \
            or self._type_size(self._op_type(q.a1)) == 4
        if not a1_size4 and q.a1.kind in (OperandKind.IMM_LU, OperandKind.IMM_L) \
                and q.re is not None and _taille4(q.re) and q.a2 is not None \
                and _taille4(q.a2) and not self._coupe("V2_NO_IMM32_GAUCHE"):
            a1_size4 = True
        if not a1_size4 and q.a1.kind in (OperandKind.IMM_RAW, OperandKind.IMM_U) \
                and q.re is not None and _taille4(q.re) and q.a2 is not None \
                and _taille4(q.a2) and not self._coupe("V2_NO_IMM_BRUT_GAUCHE_32"):
            a1_size4 = True
        if a1_size4 and q.a1.raw == q.a2.raw and q.a1.kind == q.a2.kind:
            if q.op in ("^", "-"):
                self._emit(f"ld{TAB}{_acc},0x0")
                self._flags_reg = None
                return
            if q.op in ("&", "|"):
                self._load_u32_into(_acc, q.a1)
                self._flags_reg = None
                return
        if a1_size4 and q.op in _ALU_REG:
            _a2x = (self._ptr_reg.get(q.a2.raw)
                    if q.a2 is not None
                    and q.a2.kind in (OperandKind.TEMP, OperandKind.LOCAL)
                    else None)
            if _a2x is None and q.a2 is not None \
                    and q.a2.kind in (OperandKind.TEMP, OperandKind.LOCAL):
                _r2 = self.reg(q.a2)
                _a2x = (_r2 if (_r2 or "").startswith("X")
                        else self._X_OF.get(_r2) if _r2 else None)
            _pos = self._pos_of_item.get(id(q))
            _occ = set()
            if _pos is not None:
                for _raw, _xr in self._ptr_reg.items():
                    if not (_xr or "").startswith("X"):
                        continue
                    if not (_raw and _raw[0] == "I"):
                        continue
                    if _raw in (q.a1.raw, q.a2.raw,
                                q.re.raw if q.re is not None else None):
                        continue
                    _ivl = self.fl.intervals.get(_raw)
                    if _ivl is not None and _ivl.start <= _pos <= _ivl.end:
                        _occ.add(_xr)
            if (_a2x == _acc or _acc in _occ) and q.a1.raw != q.a2.raw:
                _rr0 = self.reg(q.re) if (q.re is not None and q.re.kind
                                          == OperandKind.TEMP) else None
                _xr0 = self._SUB_TO_X.get(_rr0, self._X_OF.get(_rr0, _rr0)) \
                    if _rr0 and not self._coupe("V2_NO_ACC_U32_RE_DABORD") else None
                _xr0 = _xr0 if _xr0 in ("XWA", "XBC", "XDE", "XHL", "XIX", "XIY",
                                        "XIZ") else None
                _acc = next((x for x in ([_xr0] if _xr0 else []) + [
                                         "XHL", "XBC", "XDE", "XWA",
                                         "XIX", "XIY", "XIZ"]
                             if x != _a2x and x not in _occ
                             and x != self._ptr_reg.get(q.a1.raw)
                             and not self._x_loge_un_local_vivant(x, q)),
                            _acc)
            elif _acc == "XHL" and not (_a1x or "").startswith("X") \
                    and _pos is not None \
                    and not _genv("V2_NO_U32_ACC_ALLOC"):
                _miens = {o.raw for o in (q.a1, q.a2, q.re) if o is not None}

                def _heberge(xr, isel_aussi=False):
                    for v, r in self.alloc.mapping.items():
                        if v in _miens:
                            continue
                        iv = self.fl.intervals.get(v)
                        if iv is None or not (iv.start < _pos < iv.end):
                            continue
                        if isel_aussi and self._ptr_reg.get(v) != xr:
                            if not (v[:1] == "I" and v not in self._ptr_reg
                                    and self._banque_r16(r)
                                    == self._banque_r16(xr)
                                    and self._x_loge_un_local_vivant(xr, q)):
                                continue
                        if self._X_OF.get(self._SUB_TO_X.get(r, r), r) == xr \
                                or self._SUB_TO_X.get(r, r) == xr:
                            return True
                    return False
                if _heberge("XHL", isel_aussi=True):
                    _rr = self.reg(q.re) if (q.re is not None and q.re.kind
                                             == OperandKind.TEMP) else None
                    _xr = self._X_OF.get(self._SUB_TO_X.get(_rr, _rr), _rr) \
                        if _rr else None
                    _cands = ([_xr] if _xr else []) + [
                        "XBC", "XDE", "XWA", "XIX", "XIY", "XIZ"]
                    _acc = next((x for x in _cands
                                 if x in ("XWA", "XBC", "XDE", "XIX", "XIY",
                                          "XIZ")
                                 and x != _a2x and not _heberge(x)), _acc)
            if _acc == _a1x and _pos is not None \
                    and q.re is not None and q.re.raw != q.a1.raw \
                    and not _genv("V2_NO_U32_ACC_A1_VIVANT"):
                _iv1 = self.fl.intervals.get(q.a1.raw)
                if _iv1 is not None and _iv1.end > _pos:
                    _miens = {o.raw for o in (q.a1, q.a2, q.re)
                              if o is not None}
                    _pris = {_acc, _a2x}
                    for v, r in self.alloc.mapping.items():
                        iv = self.fl.intervals.get(v)
                        if v not in _miens and iv is not None \
                                and iv.start < _pos < iv.end:
                            _pris.add(self._SUB_TO_X.get(r, self._X_OF.get(r, r)))
                    for v, xr in self._ptr_reg.items():
                        iv = self.fl.intervals.get(v)
                        if v not in _miens and iv is not None \
                                and iv.start < _pos < iv.end:
                            _pris.add(xr)
                    _rr = self.reg(q.re) if q.re.kind == OperandKind.TEMP \
                        else None
                    _xr = self._SUB_TO_X.get(_rr, self._X_OF.get(_rr, _rr)) \
                        if _rr else None
                    _acc = next((x for x in ([_xr] if _xr else [])
                                 + ["XBC", "XDE", "XWA", "XHL"]
                                 if x in ("XWA", "XBC", "XDE", "XHL")
                                 and x not in _pris), _acc)
            _lo_acc = self._XLOW16.get(_acc)
            if _lo_acc and not self._coupe("V2_NO_ACC_U32_HABITE") \
                    and self._r16_habite(_lo_acc, q):
                for _x in ("XWA", "XBC", "XDE", "XHL", "XIY", "XIZ", "XIX"):
                    _l = self._XLOW16.get(_x)
                    if _x in (_acc, _a2x) or self._r16_habite(_l, q):
                        continue
                    if _l in ("IX", "IY", "IZ") and not self._ixyz_libre(_l):
                        continue
                    _acc = _x
                    break
            self._load_u32_into(_acc, q.a1)
            bmem = self._emit_u32_mem_operand(q.a2)
            if bmem is not None:
                self._emit(f"{_ALU_REG[q.op]}{TAB}{_acc},{bmem}")
            elif q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_LU,
                               OperandKind.IMM_L, OperandKind.IMM_RAW):
                v = q.a2.index & 0xFFFFFFFF
                _ident = (v == 0 and q.op in ("+", "-", "|", "^")) \
                    or (v == 0xFFFFFFFF and q.op == "&")
                if _ident:
                    if q.re is not None and q.re.kind == OperandKind.TEMP \
                            and not self._coupe("V2_NO_IDENTITE_U32_NOTEE"):
                        _rri = self.reg(q.re)
                        _xri = (_rri if (_rri or "").startswith("X")
                                else self._X_OF.get(_rri or "")) if _rri else None
                        _ivi = self.fl.intervals.get(q.re.raw)
                        if _xri and _xri != _acc and _pos is not None and _ivi is not None \
                                and _xri in self._XLOW16 \
                                and not self._coupe("V2_NO_IDENTITE_U32_REPRISE") \
                                and self._banque_reprise(_acc, q.re.raw, _pos, _ivi):
                            self._emit(f"ld{TAB}{_xri},{_acc}")
                            _acc = _xri
                            self._loaded_base[_acc] = q.re.raw
                        self._ptr_reg[q.re.raw] = _acc
                        self._noter_tenu(_acc, q.re.raw)
                        if q.re.raw in self._spill_off \
                                and self._spill_slot_size(q.re.raw) >= 4 \
                                and not self._coupe("V2_NO_IDENTITE_U32_CASE"):
                            _offi = self._spill_off[q.re.raw] + self._arg_depth
                            self._emit(f"ld{TAB}(XSP+0x{_offi:x}),{_acc}")
                    self._flags_reg = None
                    return
                _xi = "XHL" if _genv("V2_NO_U32_IMM_ACC") else _acc
                _lo = self._XLOWS.get(_xi, "HL")
                if q.op in ("+", "-") and 1 <= v <= 8 \
                        and not self._next_uses_flag_of(q):
                    mnem = "inc" if q.op == "+" else "dec"
                    self._emit(f"{mnem}{TAB}0x{v:x},{_xi}")
                elif q.op == "&" and v == 0xFFFF:
                    self._emit(f"ld{TAB}Q{_lo},0x0")
                elif q.op == "&" and v == 0xFFFF0000:
                    self._emit(f"ld{TAB}{_lo},0x0")
                else:
                    self._emit(f"{_ALU_REG[q.op]}{TAB}{_acc},0x{v:x}")
            elif q.a2.kind in (OperandKind.TEMP, OperandKind.LOCAL) \
                    and q.a2.raw in self._ptr_reg:
                _xa2c = self._ptr_reg[q.a2.raw]
                if q.a2.raw in self._spill_off and self._x_prouve(q.a2) != _xa2c \
                        and (self._type_size(self._op_type(q.a2)) or 0) == 4 \
                        and not self._coupe("V2_NO_ALU32_A2_CASE"):
                    _off2 = self._spill_off[q.a2.raw] + self._arg_depth
                    self._emit(f"{_ALU_REG[q.op]}{TAB}{_acc},(XSP+0x{_off2:x})")
                else:
                    self._emit(f"{_ALU_REG[q.op]}{TAB}{_acc},{_xa2c}")
            elif q.a2.kind in (OperandKind.TEMP, OperandKind.LOCAL):
                r2 = self.reg(q.a2)
                if r2 is None and q.a2.raw in self._spill_off \
                        and self._type_size(self._op_type(q.a2)) == 4:
                    _o = self._spill_off[q.a2.raw] + self._arg_depth
                    self._emit(f"{_ALU_REG[q.op]}{TAB}{_acc},(XSP+0x{_o:x})")
                    if q.re is not None and q.re.kind == OperandKind.TEMP:
                        _ivq = self.fl.intervals.get(q.re.raw)
                        if self.reg(q.re) is None and q.re.raw in self._spill_off \
                                and self._spill_slot_size(q.re.raw) >= 4 \
                                and _pos is not None and _ivq is not None \
                                and _acc in self._XLOW16 \
                                and not self._coupe("V2_NO_ACC_U32_SPILLE_RANGE") \
                                and not self._coupe("V2_NO_ACC_U32_VOIT_CHAINES") \
                                and (self._banque_reprise(_acc, q.re.raw, _pos, _ivq)
                                     or not self._coupe("V2_NO_ACC_U32_CASE_TOUJOURS")):
                            _of = self._spill_off[q.re.raw] + self._arg_depth
                            self._emit(f"ld{TAB}(XSP+0x{_of:x}),{_acc}")
                        _rrq = self.reg(q.re)
                        _xrq = self._X_OF.get(_rrq or "", _rrq)
                        if _ivq is not None and _ivq.crosses_call \
                                and _xrq in ("XIX", "XIY", "XIZ") and _xrq != _acc \
                                and not self._coupe("V2_NO_ACC_U32_VERS_ALLOC_APPEL"):
                            self._emit(f"ld{TAB}{_xrq},{_acc}")
                            _acc = _xrq
                        self._ptr_reg[q.re.raw] = _acc
                        self._noter_tenu(_acc, q.re.raw)
                    return
                if r2 is None:
                    raise SelectError(f"u32 binop a2 non géré: {q.a2.raw}")
                if r2 in ("XWA", "XBC", "XDE", "XHL", "XIX", "XIY", "XIZ"):
                    self._emit(f"{_ALU_REG[q.op]}{TAB}{_acc},{r2}")
                elif r2 in self._X_OF and self._X_OF[r2] != _acc \
                        and self._is_ptr_type(self._op_type(q.a2)) \
                        and not self._coupe("V2_NO_PTR_R16_ENTIER"):
                    self._emit(f"{_ALU_REG[q.op]}{TAB}{_acc},{self._X_OF[r2]}")
                elif r2 in self._X_OF and self._X_OF[r2] != _acc \
                        and self._loaded_base.get(self._X_OF[r2]) == q.a2.raw \
                        and (_t2 := self._x_tenu.get(self._X_OF[r2])) is not None \
                        and _t2[0] == q.a2.raw \
                        and self._x_ecrit.get(self._X_OF[r2], 0) == _t2[1] \
                        and not self._coupe("V2_NO_A2_DEJA_ETENDU"):
                    self._emit(f"{_ALU_REG[q.op]}{TAB}{_acc},{self._X_OF[r2]}")
                elif r2 in self._X_OF and self._X_OF[r2] != _acc \
                        and (self._type_size(self._op_type(q.a2)) or 2) == 4 \
                        and self._x_tient_copie(self._X_OF[r2], q.a2) \
                        and not self._coupe("V2_NO_A2_U32_PROUVE_COPIE"):
                    self._emit(f"{_ALU_REG[q.op]}{TAB}{_acc},{self._X_OF[r2]}")
                else:
                    _ext = next(x for x in ("XBC", "XDE", "XWA") if x != _acc)
                    if not self._coupe("V2_NO_EXT_U32_LIBRE"):
                        _place = self._X_OF.get(r2)
                        if _place == _acc or self._coupe("V2_NO_EXT_U32_SUR_PLACE"):
                            _place = None
                        _ext = next(
                            (x for x in ("XBC", "XDE", "XWA", "XIX", "XIY",
                                         "XIZ")
                             if x != _acc and self._banque_r16(x)
                             != self._banque_r16(r2)
                             and not self._r16_habite(self._XLOW16[x], q)),
                            _place or _ext)
                    _ext_lo = self._XLOW16[_ext]
                    signed = self._signed_op(q.a2)
                    if (self._type_size(self._op_type(q.a2)) or 2) == 1 \
                            and not self._coupe("V2_NO_PTR_PLUS_COURT_32"):
                        _b = self._BYTE_REG[_ext_lo]
                        _rb = self._BYTE_REG.get(r2, r2)
                        if _rb != _b:
                            self._emit(f"ld{TAB}{_b},{_rb}")
                        self._emit(f"{'exts' if signed else 'extz'}"
                                   f"{TAB}{_ext_lo}")
                    elif r2 != _ext_lo:
                        self._emit(f"ld{TAB}{_ext_lo},{r2}")
                    self._emit(f"{'exts' if signed else 'extz'}{TAB}{_ext}")
                    self._emit(f"{_ALU_REG[q.op]}{TAB}{_acc},{_ext}")
            else:
                raise SelectError(f"u32 binop a2 non géré: {q.a2.raw}")
            if q.re is not None and q.re.kind == OperandKind.TEMP:
                _rr = self.reg(q.re)
                _xr = (_rr if (_rr or "").startswith("X")
                       else self._X_OF.get(_rr or "")) if _rr else None
                _ivr = self.fl.intervals.get(q.re.raw)
                if _xr and _xr != _acc and _pos is not None and _ivr is not None \
                        and not self._coupe("V2_NO_ACC_U32_VERS_ALLOC"):
                    _reattribue = self._banque_reprise(_acc, q.re.raw, _pos, _ivr)
                    if not _reattribue and _ivr.crosses_call \
                            and _xr in ("XIX", "XIY", "XIZ") \
                            and not self._coupe("V2_NO_ACC_U32_VERS_ALLOC_APPEL"):
                        _reattribue = True
                    if _reattribue:
                        self._emit(f"ld{TAB}{_xr},{_acc}")
                        _acc = _xr
                elif not _xr and q.re.raw in self._spill_off \
                        and self._spill_slot_size(q.re.raw) >= 4 \
                        and _pos is not None and _ivr is not None \
                        and _acc in self._XLOW16 \
                        and not self._coupe("V2_NO_ACC_U32_SPILLE_RANGE"):
                    if self._banque_reprise(_acc, q.re.raw, _pos, _ivr) \
                            or not self._coupe("V2_NO_ACC_U32_CASE_TOUJOURS"):
                        _off = self._spill_off[q.re.raw] + self._arg_depth
                        self._emit(f"ld{TAB}(XSP+0x{_off:x}),{_acc}")
                self._ptr_reg[q.re.raw] = _acc
                self._noter_tenu(_acc, q.re.raw)
                if not self._coupe("V2_NO_ACC_U32_BASE_NOTEE"):
                    self._loaded_base[_acc] = q.re.raw
            return
        a1r = self._reg_effectif(q.a1)
        self._evacuer_a2_hors_dest(q)
        if a1r is None and q.a1.kind == OperandKind.PARAM and q.re is not None:
            rd = self.reg(q.re)
            if rd is not None:
                off = self.param_off.get(q.a1.index, 4) + self._arg_depth
                self._emit(f"ld{TAB}{rd},(XSP+0x{off:x})")
                a1r = rd
        elif a1r is None and q.a1.kind == OperandKind.SYMBOL \
                and q.a1.name and q.re is not None:
            rd = self.reg(q.re)
            if rd is not None:
                self._emit(f"ld{TAB}{rd},({q.a1.name})")
                a1r = rd
        else:
            _R16 = ("WA", "BC", "DE", "HL", "IX", "IY", "IZ")
            rd = self.reg(q.re) if q.re is not None else None
            if rd is not None and q.re is not None \
                    and q.re.kind == OperandKind.TEMP:
                rd = self._detour_hors_chaine(q.re.raw, rd)
            if rd is None and q.re is not None \
                    and q.re.kind == OperandKind.TEMP:
                rd = self._scratch_resultat_spille(q)
                _sc = self._BYTE_REG.get(rd, rd) if self._is_byte(q.re) else rd
                if q.re.raw in self._spill_off:
                    self._pending_post_store = (
                        self._spill_off[q.re.raw] + self._arg_depth, _sc)
                else:
                    self._temp_override[q.re.raw] = _sc
            if rd is not None and a1r is not None and a1r != rd \
                    and rd in _R16 and a1r in _R16:
                _a2r_pre = self.reg(q.a2) if q.a2 is not None else None
                if _a2r_pre == rd and q.op in ("+", "&", "|", "^") \
                        and q.op in _ALU_REG:
                    self._emit(f"{_ALU_REG[q.op]}{TAB}{rd},{a1r}")
                    self._flags_reg = rd
                    return
                if _a2r_pre == rd and q.op in _ALU_REG:
                    _sc = self._safe_scratch(evite=(rd, a1r), q=q)
                    if q.op == "-" and not self._r16_libre_ici(q, _sc) \
                            and not self._coupe("V2_NO_SOUS_NEG"):
                        self._emit(f"neg{TAB}{rd}")
                        self._emit(f"add{TAB}{rd},{a1r}")
                        self._flags_reg = None
                        return
                    self._emit(f"ld{TAB}{_sc},{a1r}")
                    self._emit(f"{_ALU_REG[q.op]}{TAB}{_sc},{rd}")
                    self._emit(f"ld{TAB}{rd},{_sc}")
                    self._flags_reg = None
                    return
                self._emit(f"ld{TAB}{rd},{a1r}")
                a1r = rd
            elif rd is not None and a1r is None and rd in _R16:
                _a2r_i = self.reg(q.a2) if q.a2 is not None else None
                if _a2r_i == rd and q.op in _ALU_REG:
                    if q.op in ("+", "&", "|", "^"):
                        if q.a1.kind in (OperandKind.TEMP, OperandKind.LOCAL,
                                         OperandKind.PARAM) \
                                and not _genv("V2_NO_BINOP_A1_SPILL"):
                            self._emit(f"{_ALU_REG[q.op]}{TAB}{rd},"
                                       f"{self._mem_or_reg(q.a1, False)}")
                        else:
                            self._emit(f"{_ALU_REG[q.op]}{TAB}{rd},"
                                       f"0x{(q.a1.index or 0) & 0xFFFF:x}")
                        self._flags_reg = rd
                        return
                    _sc = self._safe_scratch(evite=(rd, _a2r_i), q=q)
                    if q.op == "-" and _sc and not self._r16_libre_ici(q, _sc) \
                            and not self._coupe("V2_NO_SOUS_NEG"):
                        _a1s = (self._mem_or_reg(q.a1, False)
                                if q.a1.kind in (OperandKind.TEMP, OperandKind.LOCAL,
                                                 OperandKind.PARAM)
                                else f"0x{(q.a1.index or 0) & 0xFFFF:x}")
                        self._emit(f"neg{TAB}{rd}")
                        self._emit(f"add{TAB}{rd},{_a1s}")
                        self._flags_reg = None
                        return
                    if _sc and _sc != rd:
                        self._load_src_into(_sc, q.a1)
                        self._emit(f"{_ALU_REG[q.op]}{TAB}{_sc},{rd}")
                        self._emit(f"ld{TAB}{rd},{_sc}")
                        self._flags_reg = None
                        return
                self._load_src_into(rd, q.a1)
                a1r = rd
        if q.op in ("+", "-") \
                and q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW) \
                and q.a2.index is not None \
                and 1 <= (q.a2.index & 0xFFFF) <= 8 \
                and not self._next_uses_flag_of(q):
            mnem = "inc" if q.op == "+" else "dec"
            self._emit(f"{mnem}{TAB}0x{q.a2.index & 0xFFFF:x},{a1r}")
            self._flags_reg = None
            return
        if q.op in ("|", "&") \
                and q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW) \
                and q.a2.index is not None \
                and a1r is not None \
                and not self._next_uses_flag_of(q):
            imm = q.a2.index & 0xFFFF
            mask_size = (self._type_size(self._op_type(q.re)) or 2) * 8
            if q.op == "|" and imm != 0 and (imm & (imm - 1)) == 0:
                bit = imm.bit_length() - 1
                if bit < mask_size:
                    self._emit(f"set{TAB}0x{bit:x},{a1r}")
                    self._flags_reg = None
                    return
            if q.op == "&":
                inv = (~imm) & ((1 << mask_size) - 1)
                if inv != 0 and (inv & (inv - 1)) == 0:
                    bit = inv.bit_length() - 1
                    if bit < mask_size:
                        self._emit(f"res{TAB}0x{bit:x},{a1r}")
                        self._flags_reg = None
                        return
        if q.op == "&" \
                and q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW) \
                and q.a2.index is not None \
                and a1r in self._BYTE_HI_REG \
                and not self._next_uses_flag_of(q):
            imm = q.a2.index & 0xFFFF
            if imm == 0xFF:
                self._emit(f"ld{TAB}{self._BYTE_HI_REG[a1r]},0x0")
                self._flags_reg = None
                return
            if imm == 0xFF00:
                self._emit(f"ld{TAB}{self._BYTE_REG[a1r]},0x0")
                self._flags_reg = None
                return
        if q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW, OperandKind.IMM_LU):
            mask = 0xFFFFFFFF if q.a2.kind == OperandKind.IMM_LU else 0xFFFF
            self._emit(f"{_ALU_REG[q.op]}{TAB}{a1r},0x{q.a2.index & mask:x}")
            self._flags_reg = a1r
            return
        a2r = self.reg(q.a2)
        _xp2 = self._x_prouve_copie(q.a2)
        if _xp2 in self._XLOW16 and a2r is not None \
                and not self._coupe("V2_NO_A2_CHAINE_PROUVEE"):
            _lo2 = self._XLOW16[_xp2]
            if self._banque_r16(a2r) != self._banque_r16(_lo2):
                if a2r in self._XLOW16 or a2r in self._X_OF:
                    a2r = _lo2
                elif self._BYTE_REG.get(_lo2):
                    a2r = self._BYTE_REG[_lo2]
        if a1r is None and a2r is not None \
                and q.a1.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW):
            rd = self.reg(q.re) if q.re is not None else None
            if rd is None:
                raise SelectError(f"binop dst non alloué: {q!r}")
            self._emit(f"ld{TAB}{rd},0x{q.a1.index & 0xFFFF:x}")
            self._emit(f"{_ALU_REG[q.op]}{TAB}{rd},{a2r}")
            self._flags_reg = rd
            return
        if a1r is not None and a2r is None \
                and q.a2.kind == OperandKind.PARAM:
            off = self.param_off.get(q.a2.index, 4) + self._arg_depth
            self._emit(f"{_ALU_REG[q.op]}{TAB}{a1r},(XSP+0x{off:x})")
            self._flags_reg = a1r
            return
        if a1r is not None and a2r is None \
                and q.a2.kind == OperandKind.SYMBOL \
                and q.a2.name:
            _xa = self._X_OF.get(a1r)
            if _xa is not None and q.op in ("+", "-") \
                    and (self._type_size(self._op_type(q.a2)) or 2) >= 4 \
                    and not _genv("V2_NO_ALU_SYM_32"):
                if not self._is_u32(q.a1):
                    self._emit(f"{'exts' if self._signed_op(q.a1) else 'extz'}"
                               f"{TAB}{_xa}")
                self._emit(f"{_ALU_REG[q.op]}{TAB}{_xa},({q.a2.name})")
                self._flags_reg = None
                return
            self._emit(f"{_ALU_REG[q.op]}{TAB}{a1r},({q.a2.name})")
            self._flags_reg = a1r
            return
        if a1r is None or a2r is None:
            rd = self.reg(q.re) if q.re is not None else None
            byte = self._is_byte(q.re) if q.re is not None else False
            if rd is None and q.re is not None \
                    and q.re.kind == OperandKind.TEMP:
                _r2 = self.reg(q.a2)
                _r2x = self._XLOWS.get(_r2, _r2) if _r2 else None
                _sc = "A" if byte else "WA"
                rd = "WA"
                if _r2 and _r2x in ("WA", "A", "W"):
                    _autre = self._safe_scratch(evite=(_r2, _r2x), q=q)
                    if _autre and _autre != "WA":
                        rd = _autre
                        _sc = self._BYTE_REG.get(_autre, _autre) if byte \
                            else _autre
                if q.re.raw in self._spill_off:
                    self._pending_post_store = (
                        self._spill_off[q.re.raw] + self._arg_depth, _sc)
                else:
                    self._temp_override[q.re.raw] = _sc
            if rd is not None:
                target = self._BYTE_REG.get(rd, rd) if byte else rd
                self._load_src_into(target, q.a1)
                try:
                    m2 = self._mem_or_reg(q.a2, byte)
                except Exception:
                    m2 = None
                if m2 is not None and m2 != target:
                    self._emit(f"{_ALU_REG[q.op]}{TAB}{target},{m2}")
                    self._flags_reg = None
                    return
            raise SelectError(f"binop opérandes non alloués: {q!r}")
        if a1r in ("WA", "BC", "DE", "HL", "IX", "IY", "IZ") \
                and a2r in self._XLOW16:
            a2r = self._XLOW16[a2r]
        self._emit(f"{_ALU_REG[q.op]}{TAB}{a1r},{a2r}")
        self._flags_reg = a1r

    def _evacuer_a2_hors_dest(self, q: Quad) -> None:
        if q.re is None or q.a2 is None or q.a1 is None:
            return
        if q.a2.kind not in (OperandKind.TEMP, OperandKind.LOCAL,
                             OperandKind.PARAM):
            return
        if q.a1.kind in (OperandKind.TEMP, OperandKind.LOCAL, OperandKind.PARAM) \
                and q.a1.raw == q.a2.raw:
            return
        rd = self.reg(q.re)
        r2 = self.reg(q.a2)
        _xp = self._x_prouve_copie(q.a2)
        if rd is not None and r2 is not None and _xp in self._XLOW16 \
                and self.reg(q.a1) != rd \
                and self._banque_r16(rd) == self._banque_r16(self._XLOW16[_xp]) \
                and self._banque_r16(r2) != self._banque_r16(rd) \
                and not self._coupe("V2_NO_EVAC_A2_CHAINE"):
            _lo = self._XLOW16[_xp]
            _dst = r2 if r2 in ("WA", "BC", "DE", "HL") \
                and not self._r16_habite(r2, q) else \
                self._reg_libre_sur_intervalle(q.a2.raw, {rd, _lo})
            if _dst in ("WA", "BC", "DE", "HL", "IX", "IY", "IZ"):
                self._emit(f"ld{TAB}{_dst},{_lo}")
                self.alloc.mapping[q.a2.raw] = _dst
                return
        if rd is None or r2 is None or rd != r2:
            return
        if self.reg(q.a1) == rd:
            return
        libre = self._reg_libre_sur_intervalle(q.a2.raw, {rd})
        if libre is None:
            return
        self._emit(f"ld{TAB}{libre},{r2}")
        self.alloc.mapping[q.a2.raw] = libre

    def _emit_compound_logical_reg(self, q: Quad) -> None:
        if q.a1.kind in (OperandKind.LOCAL, OperandKind.TEMP) \
                and q.a1.raw in self._ptr_reg \
                and self._type_size(self._op_type(q.a1)) == 4:
            xreg = self._ptr_reg[q.a1.raw]
            mnem = {"&=": "and", "|=": "or", "^=": "xor"}[q.op]
            mem = self._emit_u32_mem_operand(q.a2)
            if mem is not None:
                self._emit(f"{mnem}{TAB}{xreg},{mem}")
                self._flags_reg = None
                return
            if q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_LU,
                              OperandKind.IMM_L, OperandKind.IMM_RAW):
                v = q.a2.index & 0xFFFFFFFF
                self._emit(f"{mnem}{TAB}{xreg},0x{v:x}")
                self._flags_reg = None
                return
        if q.a1.kind == OperandKind.LOCAL \
                and q.a1.index in self._frame_off \
                and self.reg(q.a1) is None \
                and q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW):
            off = self._frame_off[q.a1.index]
            addr = f"(XSP+0x{off:x})"
            sz = self._type_size(self._op_type(q.a1)) or 1
            byte = sz == 1
            mask = q.a2.index & (0xFF if byte else 0xFFFF)
            if byte and q.op == "|=" and mask != 0 \
                    and (mask & (mask - 1)) == 0:
                bit = mask.bit_length() - 1
                self._emit(f"set{TAB}0x{bit:x},{addr}")
                self._flags_reg = None
                return
            if byte and q.op == "&=":
                inv = (~mask) & 0xFF
                if inv != 0 and (inv & (inv - 1)) == 0:
                    bit = inv.bit_length() - 1
                    self._emit(f"res{TAB}0x{bit:x},{addr}")
                    self._flags_reg = None
                    return
            mnem_b = {"&=": "andb", "|=": "orb", "^=": "xorb"}[q.op]
            mnem_w = {"&=": "andw", "|=": "orw", "^=": "xorw"}[q.op]
            mnem = mnem_b if byte else mnem_w
            self._emit(f"{mnem}{TAB}{addr},0x{mask:x}")
            self._flags_reg = None
            return
        r = self.reg(q.a1)
        if r is None:
            _off = None
            if q.a1.raw in self._spill_off:
                _off = self._spill_off[q.a1.raw] + self._arg_depth
            elif q.a1.kind == OperandKind.LOCAL \
                    and q.a1.index in self._frame_off:
                _off = self._frame_off[q.a1.index]
            elif q.a1.kind == OperandKind.PARAM:
                _off = self.param_off.get(q.a1.index, 4) + self._arg_depth
            if _off is not None:
                addr = f"(XSP+0x{_off:x})"
                sz = self._type_size(self._op_type(q.a1)) or 1
                b = sz == 1
                base = {"&=": "and", "|=": "or", "^=": "xor"}[q.op]
                if sz == 4:
                    if q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_LU,
                                     OperandKind.IMM_L, OperandKind.IMM_RAW):
                        v = (q.a2.index or 0) & 0xFFFFFFFF
                        self._emit(f"ld{TAB}XWA,0x{v:x}")
                    else:
                        self._load_src_into("XWA", q.a2)
                    self._emit(f"{base}{TAB}{addr},XWA")
                    self._flags_reg = None
                    return
                if q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW):
                    v = (q.a2.index or 0) & (0xFF if b else 0xFFFF)
                    self._emit(f"{base}{'b' if b else 'w'}{TAB}{addr},0x{v:x}")
                else:
                    sc = "A" if b else "WA"
                    self._load_src_into(sc, q.a2)
                    self._emit(f"{base}{TAB}{addr},{sc}")
                self._flags_reg = None
                return
            raise SelectError(f"compound logical sur non-vreg: {q.a1.raw}")
        byte = self._is_byte(q.a1)
        if byte and r in self._BYTE_REG:
            r = self._BYTE_REG[r]
        mnem_map = {"&=": "and", "|=": "or", "^=": "xor"}
        mnem = mnem_map[q.op]
        imm = (OperandKind.IMM_U, OperandKind.IMM_LU, OperandKind.IMM_L,
               OperandKind.IMM_RAW)
        if q.a2.kind in imm:
            if not byte and (r.startswith("X") or self._is_u32(q.a1)):
                r = self._X_OF.get(r, r)
                mask = 0xFFFFFFFF
            else:
                mask = 0xFF if byte else 0xFFFF
            self._emit(f"{mnem}{TAB}{r},0x{q.a2.index & mask:x}")
            self._flags_reg = r
            return
        r2 = self.reg(q.a2)
        if q.a2.kind in (OperandKind.TEMP, OperandKind.LOCAL) and not byte \
                and (r.startswith("X") or self._is_u32(q.a1)) \
                and self._type_size(self._op_type(q.a2)) == 4 \
                and not self._coupe("V2_NO_COMPOSE_SRC_CHAINE"):
            _sx = self._ptr_reg.get(q.a2.raw)
            if _sx and _sx.startswith("X"):
                r2 = _sx
        if r2 is None and q.a2.kind != OperandKind.DEREF:
            _m = self._mem_or_reg(q.a2, byte)
            if _m and _m.startswith("("):
                self._emit(f"{mnem}{TAB}{r},{_m}")
                self._flags_reg = r
                return
        if r2 is None:
            raise SelectError(f"compound logical src non géré: {q.a2.raw}")
        _large = r.startswith("X") or self._is_u32(q.a1)
        _ssz = 1 if self._operand_is_byte(q.a2) else (
            self._type_size(self._op_type(q.a2)) or 2)
        if (not byte and _ssz < (4 if _large else 2) and r2 in self._BYTE_REG
                and not _genv("V2_NO_COMPOSE16_SRC_OCTET")):
            ext = "exts" if self._signed_op(q.a2) else "extz"
            w = self._safe_scratch(evite=(self._XLOWS.get(r, r),), q=q)
            if w != r2:
                if _ssz == 1:
                    self._emit(f"ld{TAB}{self._BYTE_REG[w]},{self._BYTE_REG[r2]}")
                else:
                    self._emit(f"ld{TAB}{w},{r2}")
            if _ssz == 1:
                self._emit(f"{ext}{TAB}{w}")
            if _large:
                self._emit(f"{ext}{TAB}{self._X_OF[w]}")
            r2 = w
        if byte:
            r2_use = self._BYTE_REG.get(r2, r2)
        elif r.startswith("X") or self._is_u32(q.a1):
            r2_use = self._X_OF.get(r2, r2)
            if not r.startswith("X") and r in self._X_OF \
                    and not self._coupe("V2_NO_COMPOSE32_DST_X"):
                r = self._X_OF[r]
        else:
            r2_use = r2
        self._emit(f"{mnem}{TAB}{r},{r2_use}")
        self._flags_reg = r

    def _emit_compound_logical_sym(self, q: Quad) -> None:
        sym = q.a1.name
        sz = self._type_size(self._op_type(q.a1)) or 2
        byte = sz == 1
        mnem_map = {"&=": "and", "|=": "or", "^=": "xor"}
        if sz == 4:
            if q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_LU,
                             OperandKind.IMM_L, OperandKind.IMM_RAW):
                self._emit(f"ld{TAB}XWA,0x{(q.a2.index or 0) & 0xFFFFFFFF:x}")
            else:
                self._load_u32_into("XWA", q.a2)
            self._emit(f"{mnem_map[q.op]}{TAB}({sym}),XWA")
            self._flags_reg = None
            return
        mnem = mnem_map[q.op] + ("b" if byte else "w")
        imm = (OperandKind.IMM_U, OperandKind.IMM_RAW)
        if q.a2.kind in imm:
            mask_val = q.a2.index & 0xFF if byte else q.a2.index & 0xFFFF
            if q.op == "|=" and byte and mask_val != 0 \
                    and (mask_val & (mask_val - 1)) == 0:
                bit = mask_val.bit_length() - 1
                self._emit(f"set{TAB}0x{bit:x},({sym})")
                self._flags_reg = None
                return
            if q.op == "&=" and byte:
                inv = (~mask_val) & 0xFF
                if inv != 0 and (inv & (inv - 1)) == 0:
                    bit = inv.bit_length() - 1
                    self._emit(f"res{TAB}0x{bit:x},({sym})")
                    self._flags_reg = None
                    return
            self._emit(f"{mnem}{TAB}({sym}),0x{mask_val:x}")
            self._flags_reg = None
            return
        r2 = self.reg(q.a2)
        if r2 is None and q.a2.kind in (OperandKind.PARAM, OperandKind.TEMP,
                                        OperandKind.LOCAL, OperandKind.SYMBOL):
            r2 = "WA"
            self._load_src_into("A" if byte else "WA", q.a2)
        if r2 is None:
            raise SelectError(f"compound logical src non géré: {q.a2.raw}")
        r2_use = self._BYTE_REG.get(r2, r2) if byte else r2
        self._emit(f"{mnem}{TAB}({sym}),{r2_use}")
        self._flags_reg = None

    def _emit_compound(self, q: Quad) -> None:
        if q.a1.kind == OperandKind.SYMBOL and q.a1.name:
            addr = f"({q.a1.name})"
            sz = self._type_size(self._op_type(q.a1)) or 2
            byte = sz == 1
            u32 = sz == 4
            imm = (OperandKind.IMM_U, OperandKind.IMM_RAW, OperandKind.IMM_LU,
                   OperandKind.IMM_L)
            _sx, _abri = "XWA", False
            if u32 and not _genv("V2_NO_COMPOSE32_LIBRE") \
                    and self._r16_habite("WA", q):
                _l = next((r for r in ("BC", "DE", "HL")
                           if not self._r16_habite(r, q)), None)
                if _l is None:
                    _abri = True
                    self._emit(f"push{TAB}XWA")
                else:
                    _sx = "X" + _l
            if u32 and q.a2.kind in imm:
                v = q.a2.index & 0xFFFFFFFF
                mnem = "add" if q.op == "+=" else "sub"
                self._emit(f"ld{TAB}{_sx},0x{v:x}")
                self._emit(f"{mnem}{TAB}{addr},{_sx}")
                if _abri:
                    self._emit(f"pop{TAB}XWA")
                if _sx == "XHL":
                    self._hl_holds = None
                self._flags_reg = None
                return
            if u32:
                self._load_u32_into(_sx, q.a2)
                mnem = "add" if q.op == "+=" else "sub"
                self._emit(f"{mnem}{TAB}{addr},{_sx}")
                if _abri:
                    self._emit(f"pop{TAB}XWA")
                if _sx == "XHL":
                    self._hl_holds = None
                self._flags_reg = None
                return
            if q.a2.kind in imm and 1 <= (q.a2.index & 0xFFFF) <= 8:
                if byte:
                    mnem = "incb" if q.op == "+=" else "decb"
                else:
                    mnem = "incw" if q.op == "+=" else "decw"
                self._emit(f"{mnem}{TAB}0x{q.a2.index & 0xFFFF:x},{addr}")
                if q.re is not None and q.re.kind == OperandKind.TEMP \
                        and q.re.raw in self._used:
                    rd = self.reg(q.re)
                    if rd is not None:
                        reg_byte = self._BYTE_REG.get(rd, rd) if byte else rd
                        self._emit(f"ld{TAB}{reg_byte},{addr}")
                self._flags_reg = None
                return
            mnem = ("add" if q.op == "+=" else "sub") + ("b" if byte else "w")
            if q.a2.kind in imm:
                v = q.a2.index & (0xFF if byte else 0xFFFF)
                self._emit(f"{mnem}{TAB}{addr},0x{v:x}")
                self._flags_reg = None
                return
            r2 = self.reg(q.a2)
            if r2 is None:
                load_reg = "A" if byte else "WA"
                if q.a2.kind == OperandKind.PARAM:
                    off = self.param_off.get(q.a2.index, 4) + self._arg_depth
                    self._emit(f"ld{TAB}{load_reg},(XSP+0x{off:x})")
                elif q.a2.kind == OperandKind.SYMBOL and q.a2.name:
                    self._emit(f"ld{TAB}{load_reg},({q.a2.name})")
                elif q.a2.kind in (OperandKind.LOCAL, OperandKind.TEMP) \
                        and q.a2.raw in self._spill_off:
                    off = self._spill_off[q.a2.raw] + self._arg_depth
                    self._emit(f"ld{TAB}{load_reg},(XSP+0x{off:x})")
                else:
                    raise SelectError(f"compound src non géré: {q.a2.raw}")
                op_mnem = "add" if q.op == "+=" else "sub"
                self._emit(f"{op_mnem}{TAB}{addr},{load_reg}")
                self._flags_reg = None
                return
            r = "A" if byte else "WA"
            if r2 in ("WA", "A", "W") or self._SUB_TO_X.get(r2) == "XWA":
                libre = self._reg_libre_sur_intervalle(q.a2.raw, {"WA"})
                if libre is not None:
                    src = self._BYTE_REG.get(r2, r2) if byte else r2
                    dst = self._BYTE_REG.get(libre, libre) if byte else libre
                    self._emit(f"ld{TAB}{dst},{src}")
                    self.alloc.mapping[q.a2.raw] = libre
                    r2 = libre
            if not byte and self._operand_is_byte(q.a2) \
                    and r2 in self._BYTE_REG:
                _t = self._resolve_type(self._op_type(q.a2))
                self._emit(f"{'exts' if _t in (2, 4, 6, 8) else 'extz'}{TAB}{r2}")
            self._emit(f"ld{TAB}{r},{addr}")
            mnem_r = "add" if q.op == "+=" else "sub"
            r2_b = self._BYTE_REG.get(r2, r2) if byte else r2
            self._emit(f"{mnem_r}{TAB}{r},{r2_b}")
            self._emit(f"ld{TAB}{addr},{r}")
            self._flags_reg = None
            return
        if q.a1.kind == OperandKind.PARAM \
                and self.reg(q.a1) is None \
                and self._type_size(self._op_type(q.a1)) in (1, 2):
            off = self.param_off.get(q.a1.index, 4) + self._arg_depth
            addr = f"(XSP+0x{off:x})"
            byte = self._type_size(self._op_type(q.a1)) == 1
            imm = (OperandKind.IMM_U, OperandKind.IMM_RAW, OperandKind.IMM_LU)
            eff_src = q.a2
            while eff_src.kind == OperandKind.TEMP and self.reg(eff_src) is None:
                d = self._def_by_temp.get(eff_src.raw)
                if d is None or d.op != "=" or d.a2.kind not in (
                        OperandKind.TEMP, OperandKind.LOCAL,
                        OperandKind.PARAM, OperandKind.SYMBOL):
                    break
                eff_src = d.a2
            if eff_src.kind in imm and 1 <= (eff_src.index & 0xFFFF) <= 8:
                mnem = ("incb" if byte else "incw") if q.op == "+=" \
                    else ("decb" if byte else "decw")
                self._emit(f"{mnem}{TAB}0x{eff_src.index & 0xFFFF:x},{addr}")
                self._flags_reg = None
                return
            if eff_src.kind in imm:
                v = eff_src.index & (0xFF if byte else 0xFFFF)
                mnem = ("add" if q.op == "+=" else "sub") + ("b" if byte else "w")
                self._emit(f"{mnem}{TAB}{addr},0x{v:x}")
                self._flags_reg = None
                return
            op_mnem = "add" if q.op == "+=" else "sub"
            if byte and not self._is_byte(eff_src):
                self._load_src_into("WA", eff_src)
                self._emit(f"{op_mnem}{TAB}{addr},A")
                self._flags_reg = None
                return
            r2 = self.reg(eff_src)
            if r2 is not None:
                r2_use = self._BYTE_REG.get(r2, r2) if byte else r2
                if self._is_ext_byte(r2_use):
                    scratch = "A" if byte else "WA"
                    self._emit(f"ld{TAB}{scratch},{r2_use}")
                    r2_use = scratch
                self._emit(f"{op_mnem}{TAB}{addr},{r2_use}")
                self._flags_reg = None
                return
            load_reg = "A" if byte else "WA"
            if eff_src.kind in (OperandKind.PARAM, OperandKind.SYMBOL,
                                OperandKind.LOCAL, OperandKind.TEMP):
                self._load_src_into(load_reg, eff_src)
                self._emit(f"{op_mnem}{TAB}{addr},{load_reg}")
                self._flags_reg = None
                return
        if q.a1.kind == OperandKind.PARAM \
                and self._type_size(self._op_type(q.a1)) == 4 \
                and q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_LU,
                                   OperandKind.IMM_RAW):
            off = self.param_off.get(q.a1.index, 4) + self._arg_depth
            mem = f"(XSP+0x{off:x})"
            v = q.a2.index & 0xFFFFFFFF
            mnem = "add" if q.op == "+=" else "sub"
            _sx = self._x_scratch_libre(q) \
                if not _genv("V2_NO_INC_PARAM_LIBRE") else "XWA"
            self._emit(f"ld{TAB}{_sx},0x{v:x}")
            self._emit(f"{mnem}{TAB}{mem},{_sx}")
            if _sx != "XWA":
                self._loaded_base.pop(_sx, None)
            self._flags_reg = None
            return
        if q.a1.kind == OperandKind.PARAM \
                and self.reg(q.a1) is None \
                and self._type_size(self._op_type(q.a1)) == 4 \
                and q.op in ("+=", "-=", "&=", "|=", "^=") \
                and not _genv("V2_NO_COMPOSE_PARAM32_REG"):
            off = self.param_off.get(q.a1.index, 4) + self._arg_depth
            mem = f"(XSP+0x{off:x})"
            mnem = {"+=": "add", "-=": "sub",
                    "&=": "and", "|=": "or", "^=": "xor"}[q.op]
            src = self._ptr_reg.get(q.a2.raw) or self.reg(q.a2)
            if not (src and src.startswith("X")
                    and self._type_size(self._op_type(q.a2)) == 4):
                src = self._x_scratch_libre(q)
                self._load_src_into(src, q.a2)
                self._loaded_base.pop(src, None)
            self._emit(f"{mnem}{TAB}{mem},{src}")
            self._flags_reg = None
            return
        if q.a1.kind == OperandKind.LOCAL and q.a1.raw in self._ptr_reg \
                and self._type_size(self._op_type(q.a1)) == 4 \
                and q.op in ("+=", "-=", "&=", "|=", "^="):
            xreg = self._ptr_reg[q.a1.raw]
            mnem = {"+=": "add", "-=": "sub",
                    "&=": "and", "|=": "or", "^=": "xor"}[q.op]
            mem = self._emit_u32_mem_operand(q.a2)
            if mem is not None:
                self._emit(f"{mnem}{TAB}{xreg},{mem}")
                self._flags_reg = None
                return
            if q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_LU,
                              OperandKind.IMM_L, OperandKind.IMM_RAW):
                v = q.a2.index & 0xFFFFFFFF
                if q.op in ("+=", "-=") and 1 <= v <= 8 \
                        and not self._next_uses_flag_of(q):
                    inc_mnem = "inc" if q.op == "+=" else "dec"
                    self._emit(f"{inc_mnem}{TAB}0x{v:x},{xreg}")
                else:
                    self._emit(f"{mnem}{TAB}{xreg},0x{v:x}")
                self._flags_reg = None
                return
        r = self.reg(q.a1)
        if r is None and q.a1.raw in self._spill_off:
            off = self._spill_off[q.a1.raw] + self._arg_depth
            addr = f"(XSP+0x{off:x})"
            byte = self._operand_is_byte(q.a1)
            imm = (OperandKind.IMM_U, OperandKind.IMM_RAW, OperandKind.IMM_LU)
            if q.a2.kind in imm:
                v = q.a2.index & (0xFF if byte else 0xFFFF)
                if q.op in ("+=", "-=") and 1 <= v <= 8:
                    mn = ("inc" if q.op == "+=" else "dec") + ("b" if byte else "w")
                    self._emit(f"{mn}{TAB}0x{v:x},{addr}")
                else:
                    base = {"+=": "add", "-=": "sub", "&=": "and",
                            "|=": "or", "^=": "xor"}[q.op]
                    self._emit(f"{base}{'b' if byte else 'w'}{TAB}{addr},0x{v:x}")
                self._flags_reg = None
                return
            base = {"+=": "add", "-=": "sub", "&=": "and",
                    "|=": "or", "^=": "xor"}[q.op]
            r2 = self.reg(q.a2)
            use = self._BYTE_REG.get(r2, r2) if (byte and r2) else r2
            if use is None or self._is_ext_byte(use):
                scratch = "A" if byte else "WA"
                self._emit(f"ld{TAB}{scratch},"
                           f"{self._byte_operand(q.a2) if byte else self._mem_or_reg(q.a2, False)}")
                use = scratch
            self._emit(f"{base}{TAB}{addr},{use}")
            self._flags_reg = None
            return
        if r is None:
            raise SelectError(f"compound sur non-vreg: {q.a1.raw}")
        if self._operand_is_byte(q.a1) and r in self._BYTE_REG:
            r = self._BYTE_REG[r]
        imm = (OperandKind.IMM_U, OperandKind.IMM_RAW, OperandKind.IMM_LU)
        if q.a2.kind in imm and 1 <= (q.a2.index & 0xFFFFFFFF) <= 8:
            mnem = "inc" if q.op == "+=" else "dec"
            self._emit(f"{mnem}{TAB}0x{q.a2.index & 0xFFFFFFFF:x},{r}")
            return
        mnem = "add" if q.op == "+=" else "sub"
        if q.a2.kind in imm:
            mask = 0xFFFFFFFF if q.a2.kind == OperandKind.IMM_LU else 0xFFFF
            self._emit(f"{mnem}{TAB}{r},0x{q.a2.index & mask:x}")
        else:
            r2 = self.reg(q.a2)
            if r2 is None:
                _mem = None
                if q.a2.kind == OperandKind.PARAM:
                    _off = self.param_off.get(q.a2.index, 4) + self._arg_depth
                    _mem = f"(XSP+0x{_off:x})"
                elif q.a2.kind == OperandKind.SYMBOL and q.a2.name:
                    _mem = f"({q.a2.name})"
                if _mem is not None:
                    _rsz = 4 if r.startswith("X") else (
                        1 if (r in self._BYTE_REG.values()
                              or self._is_ext_byte(r)) else 2)
                    _ssz = self._type_size(self._op_type(q.a2)) or _rsz
                    if _ssz == _rsz:
                        self._emit(f"{mnem}{TAB}{r},{_mem}")
                        return
                    w = self._safe_scratch(evite=(self._XLOWS.get(r, r),), q=q)
                    ext = "exts" if self._signed_op(q.a2) else "extz"
                    if _ssz == 1:
                        self._emit_byte_load(self._BYTE_REG[w], _mem)
                        self._emit(f"{ext}{TAB}{w}")
                    else:
                        self._emit(f"ld{TAB}{w},{_mem}")
                    if _rsz == 4:
                        self._emit(f"{ext}{TAB}{self._X_OF[w]}")
                        self._emit(f"{mnem}{TAB}{r},{self._X_OF[w]}")
                    else:
                        self._emit(f"{mnem}{TAB}{r},{w}")
                    return
                if q.a2.kind in (OperandKind.LOCAL, OperandKind.TEMP) \
                        and q.a2.raw in self._spill_off:
                    off = self._spill_off[q.a2.raw] + self._arg_depth
                    self._emit(f"{mnem}{TAB}{r},(XSP+0x{off:x})")
                    return
                raise SelectError(f"compound src non géré: {q.a2.raw}")
            if r.startswith("X") and not r2.startswith("X") \
                    and r2 in self._X_OF:
                ext = "exts" if self._signed_op(q.a2) else "extz"
                if self._type_size(self._op_type(q.a2)) == 4 \
                        and not self._coupe("V2_NO_COMPOSE_SRC_U32"):
                    pass
                else:
                    if self._operand_is_byte(q.a2):
                        self._emit(f"{ext}{TAB}{r2}")
                    self._emit(f"{ext}{TAB}{self._X_OF[r2]}")
                r2 = self._X_OF[r2]
            elif (not r.startswith("X") and r in self._BYTE_REG
                    and r2 in self._BYTE_REG and self._operand_is_byte(q.a2)
                    and not self._operand_is_byte(q.a1)
                    and not _genv("V2_NO_COMPOSE16_SRC_OCTET")):
                ext = "exts" if self._signed_op(q.a2) else "extz"
                w = self._safe_scratch(evite=(r,), q=q)
                if w != r2:
                    self._emit(f"ld{TAB}{self._BYTE_REG[w]},{self._BYTE_REG[r2]}")
                self._emit(f"{ext}{TAB}{w}")
                r2 = w
            elif ((r in self._BYTE_REG.values() or self._is_ext_byte(r))
                    and r2 in self._BYTE_REG
                    and not _genv("V2_NO_COMPOSE_OCTET_SRC_R16")):
                r2 = self._BYTE_REG[r2]
            elif r2 in self._XLOW16 and not r.startswith("X") \
                    and not self._coupe("V2_NO_COMPOSE_SRC_X_ETROIT"):
                _l2 = self._XLOW16[r2]
                if r in self._BYTE_REG.values() or self._is_ext_byte(r):
                    r2 = self._BYTE_REG.get(_l2) or {"IX": "IXL", "IY": "IYL",
                                                      "IZ": "IZL"}.get(_l2, r2)
                else:
                    r2 = _l2
            self._emit(f"{mnem}{TAB}{r},{r2}")

    _X_OF = {"WA": "XWA", "BC": "XBC", "DE": "XDE", "HL": "XHL",
             "IX": "XIX", "IY": "XIY", "IZ": "XIZ"}

    def _x_reel(self, op: Operand) -> str | None:
        if op.kind not in (OperandKind.TEMP, OperandKind.LOCAL):
            return None
        for x, held in self._loaded_base.items():
            if held == op.raw and x in self._XLOW16 \
                    and self._ptr_reg.get(op.raw) == x:
                return x
        return None

    def _emit_reg_index_add(self, q, xreg: str, a: Operand, b: Operand,
                            re_derefed: bool) -> None:
        lo = self._XLOW16.get(xreg, "WA")
        dst = self.reg(q.re) if q.re is not None else None
        if dst is not None and q.re is not None \
                and q.re.kind == OperandKind.TEMP \
                and not _genv("V2_NO_DETOUR_INDEX_ADD"):
            _xd = self._X_OF.get(dst) or self._SUB_TO_X.get(dst)
            _tb = self._loaded_base.get(_xd) if _xd else None
            _ib = self.fl.intervals.get(_tb) if isinstance(_tb, str) else None
            _xr = self._ptr_reg.get(q.re.raw)
            if _tb is not None and _tb != q.re.raw \
                    and self._ptr_reg.get(_tb) == _xd \
                    and _ib is not None and _ib.end > self._cur_pos \
                    and _xr and _xr != _xd and self._XLOW16.get(_xr) \
                    and not (isinstance(self._loaded_base.get(_xr), str)
                             and self._loaded_base.get(_xr) not in
                             (a.raw, b.raw)
                             and (self.fl.intervals.get(
                                 self._loaded_base.get(_xr)) is not None)
                             and self.fl.intervals[
                                 self._loaded_base.get(_xr)].end
                             > self._cur_pos):
                dst = self._XLOW16[_xr]
                self._temp_override[q.re.raw] = dst
            else:
                dst = self._detour_hors_chaine(q.re.raw, dst) or dst
        spilled = dst is None
        if spilled:
            dst = lo
        if self.reg(b) == dst and self.reg(a) != dst:
            a, b = b, a
        sa = self._type_size(self._op_type(a)) or 2
        sb = self._type_size(self._op_type(b)) or 2
        signed = self._signed_op(a) \
            or self._signed_op(b)
        xa, xb = self._x_reel(a), self._x_reel(b)
        _deux_index = (sa <= 2 and sb <= 2) \
            or bool(_genv("V2_NO_SOMME_INDEX_SANS_ADRESSE"))
        if (_deux_index and xa and xb and q.re is not None
                and q.re.kind == OperandKind.TEMP
                and q.re.raw in self._ptr_reg and not re_derefed):
            xr = self._ptr_reg[q.re.raw]
            lo_r = self._XLOW16.get(xr)
            la, lb = self._XLOW16.get(xa), self._XLOW16.get(xb)
            if lo_r and la and lb:
                if xr == xb:
                    self._emit(f"add{TAB}{lo_r},{la}")
                elif xr == xa:
                    self._emit(f"add{TAB}{lo_r},{lb}")
                else:
                    self._emit(f"ld{TAB}{lo_r},{la}")
                    self._emit(f"add{TAB}{lo_r},{lb}")
                self._emit(f"{'exts' if signed else 'extz'}{TAB}{xr}")
                self._loaded_base[xr] = q.re.raw
                return
        if sa <= 2 and sb <= 2:
            ra = self._mem_or_reg(a, False)
            if ra != dst:
                self._emit(f"ld{TAB}{dst},{ra}")
            self._emit(f"add{TAB}{dst},{self._mem_or_reg(b, False)}")
            if spilled:
                self._emit(f"ld{TAB}{self._mem_or_reg(q.re, False)},{dst}")
            self._loaded_base[xreg] = None
            if re_derefed:
                xd = self._X_OF.get(dst)
                if xd != xreg:
                    self._emit(f"ld{TAB}{lo},{dst}")
                self._emit(f"{'exts' if signed else 'extz'}{TAB}{xreg}")
                self._loaded_base[xreg] = q.re.raw
            elif dst == lo and q.re is not None \
                    and q.re.raw in self._ptr_reg:
                self._emit(f"{'exts' if signed else 'extz'}{TAB}{xreg}")
                self._loaded_base[xreg] = q.re.raw
            return
        rb = self.reg(b)
        xb = self._X_OF.get(rb, rb)
        if b.kind == OperandKind.SYMBOL and b.name \
                and (self._type_size(self._op_type(b)) or 2) == 4 \
                and not self._coupe("V2_NO_ADD_PTR_GLOBAL"):
            self._load_u32_into(xreg, a)
            self._emit(f"add{TAB}{xreg},({b.name})")
            self._loaded_base[xreg] = q.re.raw if q.re is not None else None
            self._flags_reg = None
            return
        if b.kind in (OperandKind.TEMP, OperandKind.LOCAL) \
                and not self._coupe("V2_NO_ADD_B_CHAINE_TENUE"):
            _xc = self._ptr_reg.get(b.raw)
            if _xc and _xc != xreg and _xc in self._XLOW16 and (
                    self._loaded_base.get(_xc) == b.raw or self._x_prouve(b) == _xc):
                xb = _xc
        if xb not in self._XLOW16 or xb == xreg:
            raise SelectError(f"ptr add reg+reg non géré: {a.raw}+{b.raw}")
        self._load_u32_into(xreg, a)
        self._emit(f"add{TAB}{xreg},{xb}")
        self._loaded_base[xreg] = q.re.raw if q.re is not None else None

    _X_LO_WORD = {"XWA": "WA", "XBC": "BC", "XDE": "DE", "XHL": "HL",
                  "XIX": "IX", "XIY": "IY", "XIZ": "IZ"}
    _X_LO_BYTE = {"XWA": "A", "XBC": "C", "XDE": "E", "XHL": "L",
                  "XIX": "IXL", "XIY": "IYL", "XIZ": "IZL"}

    def _load_u32_into(self, xreg: str, src: Operand) -> None:
        if src.raw in self._indexed_addr:
            bx, ix = self._indexed_addr[src.raw]
            if ix is None:
                if xreg != bx:
                    self._emit(f"ld{TAB}{xreg},{bx}")
            else:
                self._emit(f"lda{TAB}{xreg},{bx}+{ix}")
            self._loaded_base[xreg] = src.raw
            return
        if src.kind == OperandKind.PARAM:
            off = self.param_off.get(src.index, 4) + self._arg_depth
            if self._is_byte(src) \
                    and self._op_type(src) not in _SIGNED_TYPES \
                    and xreg in self._X_LO_BYTE:
                lo_byte = self._X_LO_BYTE[xreg]
                self._emit(f"ld{TAB}{xreg},0x0")
                self._emit(f"ld{TAB}{lo_byte},(XSP+0x{off:x})")
                return
            if self._is_byte(src) and self._signed_op(src) \
                    and xreg in self._X_LO_BYTE:
                lo_byte = self._X_LO_BYTE[xreg]
                lo_word = self._X_LO_WORD[xreg]
                self._emit(f"ld{TAB}{lo_byte},(XSP+0x{off:x})")
                self._emit(f"exts{TAB}{lo_word}")
                self._emit(f"exts{TAB}{xreg}")
                return
            src_sz = self._type_size(self._op_type(src))
            if src_sz == 2 and xreg in self._X_LO_WORD:
                lo_word = self._X_LO_WORD[xreg]
                self._emit(f"ld{TAB}{lo_word},(XSP+0x{off:x})")
                ext = "exts" if self._signed_op(src) else "extz"
                self._emit(f"{ext}{TAB}{xreg}")
                return
            self._emit(f"ld{TAB}{xreg},(XSP+0x{off:x})")
        elif src.kind == OperandKind.SYMBOL and src.name:
            sz = self._type_size(self._op_type(src))
            if sz == 1 and self._op_type(src) not in _SIGNED_TYPES \
                    and xreg in ("XWA", "XBC", "XDE", "XHL"):
                lo_byte = {"XWA": "A", "XBC": "C",
                            "XDE": "E", "XHL": "L"}[xreg]
                self._emit(f"ld{TAB}{xreg},0x0")
                self._emit(f"ld{TAB}{lo_byte},({src.name})")
                return
            if sz == 1 and self._signed_op(src) \
                    and xreg in ("XWA", "XBC", "XDE", "XHL"):
                lo_byte = {"XWA": "A", "XBC": "C",
                            "XDE": "E", "XHL": "L"}[xreg]
                lo_word = {"XWA": "WA", "XBC": "BC",
                            "XDE": "DE", "XHL": "HL"}[xreg]
                self._emit(f"ld{TAB}{lo_byte},({src.name})")
                self._emit(f"exts{TAB}{lo_word}")
                self._emit(f"exts{TAB}{xreg}")
                return
            if sz == 2 and xreg in ("XWA", "XBC", "XDE", "XHL"):
                lo_word = {"XWA": "WA", "XBC": "BC",
                            "XDE": "DE", "XHL": "HL"}[xreg]
                self._emit(f"ld{TAB}{lo_word},({src.name})")
                ext = "exts" if self._signed_op(src) else "extz"
                self._emit(f"{ext}{TAB}{xreg}")
                return
            if sz in (1, 2) and xreg in ("XIX", "XIY", "XIZ") \
                    and src.name not in _G_ALIAS \
                    and not _genv("V2_NO_U32_INDEX_IXIYIZ"):
                lo_word = xreg[1:]
                ext = "exts" if self._signed_op(src) else "extz"
                self._emit(f"ld{TAB}{lo_word},({src.name})")
                if sz == 1:
                    self._emit(f"{ext}{TAB}{lo_word}")
                self._emit(f"{ext}{TAB}{xreg}")
                return
            if src.name in _G_ALIAS:
                _r = _G_ALIAS[src.name]
                if _r != xreg:
                    self._emit(f"ld{TAB}{xreg},{_r}")
            else:
                self._emit(f"ld{TAB}{xreg},({src.name})")
        elif src.kind in (OperandKind.IMM_U, OperandKind.IMM_LU,
                          OperandKind.IMM_L, OperandKind.IMM_RAW):
            self._emit(f"ld{TAB}{xreg},0x{src.index & 0xFFFFFFFF:x}")
        elif src.kind in (OperandKind.TEMP, OperandKind.LOCAL) \
                and src.raw in self._ptr_reg:
            src_xreg = self._ptr_reg[src.raw]
            if self._jointure_sans_preuve(src, src_xreg) \
                    or self._maillon_range_sans_preuve(src, src_xreg):
                _off = self._spill_off[src.raw]
                self._emit(f"ld{TAB}{xreg},(XSP+0x{_off + self._arg_depth:x})")
                return
            if src_xreg != xreg:
                self._emit(f"ld{TAB}{xreg},{src_xreg}")
        elif src.kind in (OperandKind.TEMP, OperandKind.LOCAL) \
                and self.reg(src) is not None:
            lo = self._XLOW16.get(xreg, "WA")
            r = self.reg(src)
            src_sz4 = self._is_u32(src) \
                or self._type_size(self._op_type(src)) == 4
            if src_sz4 and r == lo:
                return
            if r in ("XWA", "XBC", "XDE", "XHL", "XIX", "XIY", "XIZ"):
                if r != xreg:
                    self._emit(f"ld{TAB}{xreg},{r}")
                return
            if src_sz4 and r in self._X_OF:
                self._emit(f"ld{TAB}{xreg},{self._X_OF[r]}")
                return
            if self._is_byte(src) and self._op_type(src) not in _SIGNED_TYPES \
                    and r in self._BYTE_REG:
                src_byte = self._BYTE_REG[r]
                lo_byte = self._BYTE_REG.get(lo)
                if lo_byte is not None and src_byte == lo_byte \
                        and not self._coupe("V2_NO_OCTET_DEJA_EN_PLACE"):
                    self._emit(f"extz{TAB}{lo}")
                    self._emit(f"extz{TAB}{xreg}")
                    return
                if lo_byte is not None:
                    self._emit(f"ld{TAB}{xreg},0x0")
                    if src_byte != lo_byte:
                        self._emit(f"ld{TAB}{lo_byte},{src_byte}")
                    return
            if r != lo:
                self._emit(f"ld{TAB}{lo},{r}")
            ext = "exts" if self._signed_op(src) else "extz"
            if self._is_byte(src) and r in self._BYTE_REG \
                    and not _genv("V2_NO_OCTET_VERS_XREG_ETENDU"):
                self._emit(f"{ext}{TAB}{lo}")
            self._emit(f"{ext}{TAB}{xreg}")
        elif src.kind == OperandKind.DEREF and src.base is not None:
            _b = src.base
            if _b.kind == OperandKind.TEMP and self.reg(_b) is None \
                    and _b.raw not in self._ptr_reg and _b.raw in self._spill_off \
                    and not getattr(self, "_indexed_addr", {}).get(_b.raw) \
                    and not self._coupe("V2_NO_DEREF32_BASE_SPILLEE"):
                self._emit(f"ld{TAB}{xreg},(XSP+0x{self._spill_off[_b.raw] + self._arg_depth:x})")
                addr = f"({xreg})"
            else:
                addr = self._deref_addr(src.base)
            sz = self._deref_value_size(src) or 2
            lo_word = self._XLOW16.get(xreg, "WA")
            lo_byte = self._BYTE_REG.get(lo_word, "A")
            signed = self._signed_op(src)
            ext = "exts" if signed else "extz"
            if sz >= 4:
                self._emit(f"ld{TAB}{xreg},{addr}")
            elif sz == 1:
                if signed:
                    self._emit(f"ld{TAB}{lo_byte},{addr}")
                    self._emit(f"exts{TAB}{lo_word}")
                    self._emit(f"exts{TAB}{xreg}")
                else:
                    self._emit(f"ld{TAB}{xreg},0x0")
                    self._emit(f"ld{TAB}{lo_byte},{addr}")
            else:
                self._emit(f"ld{TAB}{lo_word},{addr}")
                self._emit(f"{ext}{TAB}{xreg}")
        elif src.raw in self._spill_off:
            off = self._spill_off[src.raw] + self._arg_depth
            addr = f"(XSP+0x{off:x})"
            sz = self._type_size(self._op_type(src)) or 2
            lo_word = self._XLOW16.get(xreg, "WA")
            lo_byte = self._BYTE_REG.get(lo_word, "A")
            signed = self._signed_op(src)
            ext = "exts" if signed else "extz"
            if sz >= 4:
                self._emit(f"ld{TAB}{xreg},{addr}")
            elif sz == 1:
                if signed:
                    self._emit(f"ld{TAB}{lo_byte},{addr}")
                    self._emit(f"exts{TAB}{lo_word}")
                    self._emit(f"exts{TAB}{xreg}")
                else:
                    self._emit(f"ld{TAB}{xreg},0x0")
                    self._emit(f"ld{TAB}{lo_byte},{addr}")
            else:
                self._emit(f"ld{TAB}{lo_word},{addr}")
                self._emit(f"{ext}{TAB}{xreg}")
        else:
            raise SelectError(f"load u32 src non géré: {src.raw}")

    _QHI = {'XWA': 'QWA', 'XBC': 'QBC', 'XDE': 'QDE', 'XHL': 'QHL',
            'XIX': 'QIX', 'XIY': 'QIY', 'XIZ': 'QIZ'}

    def _liberer_hl_pour_u32(self) -> None:
        u32_ops = ("+", "-", "&", "|", "^", "<<", ">>", "*", "UMINUS")
        for bb in self.cfg.blocks:
            for q in bb.items:
                if not isinstance(q, Quad) or q.op not in u32_ops:
                    continue
                if q.re is None or q.re.kind != OperandKind.TEMP:
                    continue
                tailles = [self._type_size(self._op_type(o))
                           for o in (q.a1, q.a2, q.re) if o is not None]
                if not any(t == 4 for t in tailles if t):
                    continue
                self._free_xregs_for_idiom(("XHL",), {q.re.raw})

    def _xreg_u32_libre(self, q) -> str:
        pos = self._pos_of_item.get(id(q))
        pris = set()
        if pos is not None:
            for v, r in self.alloc.mapping.items():
                iv = self.fl.intervals.get(v)
                if iv is not None and iv.start < pos and iv.end > pos:
                    pris.add(r)
                    pris.add(self._XLOWS.get(r, r))
            for tv, x in self._ptr_reg.items():
                iv = self.fl.intervals.get(tv)
                if iv is not None and iv.start < pos and iv.end > pos:
                    pris.add(self._XLOWS.get(x, x))
        return next((x for x in ("XHL", "XIX", "XIY", "XDE")
                     if self._XLOWS.get(x) not in pris), "XHL")

    def _source_etroite(self, op: Operand, largeur: int,
                        use_count: dict) -> "tuple | None":
        vus: set[str] = set()
        chaine: list = []
        cur = op
        while True:
            taille = self._type_size(self._op_type(cur))
            if taille == largeur:
                return cur, chaine
            if cur.kind != OperandKind.TEMP or cur.raw in vus:
                return None
            vus.add(cur.raw)
            if use_count.get(cur.raw, 0) != 1:
                return None
            q = self._def_by_temp.get(cur.raw)
            if q is None or q.op != "=" or q.a1.kind != OperandKind.TEMP:
                return None
            if q.a2.kind == OperandKind.DEREF:
                return None
            chaine.append(q)
            cur = q.a2

    def _registre_redonne(self, reg: str, mort: int, pos: int, exclus: set) -> bool:
        fam = next((f for f in _FAMILLE_X.values() if reg in f), {reg})
        iv = self.fl.intervals
        for table in (self.alloc.mapping, self._ptr_reg):
            for w, rw in table.items():
                if not rw or w in exclus or rw not in fam:
                    continue
                iw = iv.get(w)
                if iw is not None and iw.start < pos and iw.end > mort:
                    return True
        return False

    def _replier_mul_elargi(self) -> None:
        use_count = self._compute_use_counts()
        for bb in self.cfg.blocks:
            for q in bb.items:
                if not (isinstance(q, Quad) and q.op == "*"
                        and q.re is not None
                        and q.re.kind == OperandKind.TEMP):
                    continue
                large = self._type_size(self._op_type(q.re))
                if large not in (2, 4):
                    continue
                etroit = large // 2
                r1 = self._source_etroite(q.a1, etroit, use_count)
                r2 = self._source_etroite(q.a2, etroit, use_count)
                if r1 is None or r2 is None:
                    continue
                s1, c1 = r1
                s2, c2 = r2
                _IMM = (OperandKind.IMM_U, OperandKind.IMM_LU,
                        OperandKind.IMM_RAW, OperandKind.IMM_L)
                if s1.kind in _IMM or s2.kind in _IMM:
                    continue
                if not self._coupe("V2_NO_MUL_ELARGI_VIE"):
                    _pq = self._pos_of_item.get(id(q)) \
                        if hasattr(self, "_pos_of_item") else None
                    _court = False
                    _absorbes = {c.a1.raw for c in (*c1, *c2)} | {s1.raw, s2.raw}
                    for _s in (s1, s2):
                        if _s.kind in (OperandKind.TEMP, OperandKind.LOCAL) \
                                and self.reg(_s) is not None:
                            _iv = self.fl.intervals.get(_s.raw)
                            if _pq is None or _iv is None:
                                _court = True
                            elif _iv.end < _pq:
                                if self._coupe("V2_NO_MUL_ELARGI_VIE_FIN") \
                                        or self._registre_redonne(
                                            self.reg(_s), _iv.end, _pq, _absorbes):
                                    _court = True
                                elif not self._coupe("V2_NO_MUL_ELARGI_SCRATCH_ENTRE"):
                                    for _bb2 in self.cfg.blocks:
                                        for _it in _bb2.items:
                                            _pi = self._pos_of_item.get(id(_it))
                                            if _pi is None or not (_iv.end < _pi < _pq):
                                                continue
                                            if isinstance(_it, Call) or (
                                                    isinstance(_it, Quad)
                                                    and _it.op in ("/", "%", "*", "<<", ">>")):
                                                _court = True
                    if _court:
                        continue
                dst = self.reg(q.re)
                if dst is None:
                    continue
                if large == 4:
                    xdst = self._X_OF.get(dst)
                    lo = dst
                else:
                    xdst = dst
                    lo = self._BYTE_REG.get(dst)
                if xdst is None or lo is None:
                    continue
                if etroit == 1 and dst not in ("WA", "BC", "DE", "HL"):
                    continue
                try:
                    op2 = self._mem_or_reg(s2, byte=(etroit == 1))
                except SelectError:
                    continue
                if not op2.startswith("(") and not op2.startswith("0x"):
                    if op2 in (xdst, dst, lo, self._BYTE_REG.get(dst)):
                        continue
                    if self._X_OF.get(op2) == xdst:
                        continue
                self._mul_elargi[id(q)] = (s1, s2, xdst, lo, etroit, op2)
                for c in c1 + c2:
                    self._mul_elargi_skip.add(id(c))

    def _emit_mul_elargi(self, q: Quad) -> None:
        s1, s2, xdst, lo, etroit, op2 = self._mul_elargi[id(q)]
        if op2.startswith("(") and not os.environ.get(
                "V2_NO_MUL_ELARGI_OFFSET_FINAL"):
            op2 = self._mem_or_reg(s2, byte=(etroit == 1))
        self._load_src_into(lo, s1)
        if self._coupe("V2_NO_MUL_ELARGI_SIGNE_OPERATION"):
            mnem = "muls" if (self._signed_op(s1) or self._signed_op(s2)) else "mul"
        else:
            mnem = "muls" if self._signed_op(q.re) else "mul"
        self._emit(f"{mnem}{TAB}{xdst},{op2}")
        if q.re is not None and q.re.kind == OperandKind.TEMP                 and xdst.startswith("X"):
            self._ptr_reg[q.re.raw] = xdst
        self._flags_reg = None

    def _separer_base_deref_de_index(self) -> None:
        if _genv("V2_NO_SEP_BASE_DEREF"):
            return
        quads = [it for bb in self.cfg.blocks for it in bb.items
                 if isinstance(it, Quad)]
        for q in quads:
            if q.op != "+" or q.a1 is None or q.a2 is None \
                    or q.a1.kind != OperandKind.TEMP \
                    or q.a2.kind != OperandKind.DEREF or q.a2.base is None \
                    or q.a2.base.kind != OperandKind.TEMP:
                continue
            a, b = q.a1.raw, q.a2.base.raw
            xa, xb = self._ptr_reg.get(a), self._ptr_reg.get(b)
            if xa is None or xa != xb or not self._vies_se_chevauchent(a, b):
                continue
            groupe = {b}
            encore = True
            while encore:
                encore = False
                for _q in quads:
                    if _q.op == "=" and _q.re is not None \
                            and _q.re.raw in groupe and _q.a2 is not None \
                            and _q.a2.kind == OperandKind.TEMP \
                            and _q.a2.raw not in groupe \
                            and self._ptr_reg.get(_q.a2.raw) == xb:
                        groupe.add(_q.a2.raw)
                        encore = True
            pris = {x for t, x in self._ptr_reg.items()
                    if t not in groupe and any(self._vies_se_chevauchent(t, g)
                                               for g in groupe)}
            neuf = self._pick_idiom_xreg(
                ("XHL", "XWA", "XBC", "XDE", "XIX", "XIY", "XIZ"),
                groupe, tuple(pris | {xa}) + tuple(
                    self._param_base_reg.values()), spill_si_exclu=True)
            if not neuf or neuf == xa or neuf in pris:
                continue
            for t in groupe:
                self._ptr_reg[t] = neuf
            self._evict_conflits_idiome(neuf, groupe)

    def _mul_decompose(self, q: Quad, xreg: str, n: int) -> bool:
        if self._coupe("V2_NO_MUL_DECOMPOSE") or not xreg in self._XLOW16:
            return False
        k = (n & -n).bit_length() - 1
        m = n >> k
        p = op = None
        if m > 1 and ((m - 1) & (m - 2)) == 0:
            p, op = (m - 1).bit_length() - 1, "add"
        elif ((m + 1) & m) == 0 and m > 1:
            p, op = (m + 1).bit_length() - 1, "sub"
        if p is None or p < 1 or p > 15 or k > 15:
            return False
        pos = self._pos_of_item.get(id(q))
        if pos is None:
            return False
        pris = {xreg}
        for v, r in self.alloc.mapping.items():
            iv = self.fl.intervals.get(v)
            if iv is None or (iv.start <= pos and iv.end >= pos):
                b = self._banc_x(r) if r else None
                pris.add(b or r)
        for t, x in self._ptr_reg.items():
            iv = self.fl.intervals.get(t)
            if iv is None or (iv.start <= pos and iv.end >= pos):
                pris.add(self._banc_x(x) or x)
        pris |= {self._banc_x(x) or x
                 for x in getattr(self, "_scaled_xreg_of", {}).values()}
        if getattr(self, "_scaled_xreg", None):
            pris.add(self._banc_x(self._scaled_xreg) or self._scaled_xreg)
        for o in (q.a1, q.a2):
            if o is not None and o.kind in (OperandKind.TEMP, OperandKind.LOCAL):
                r = self.reg(o)
                if r:
                    pris.add(self._banc_x(r) or r)
        s = next((x for x in ("XBC", "XDE", "XHL", "XWA") if x not in pris), None)
        if s is None:
            return False
        if not (self.out and self.out[-1].strip() == f"extz{TAB}{xreg}"):
            self._emit(f"extz{TAB}{xreg}")
        self._emit(f"ld{TAB}{s},{xreg}")
        self._emit(f"sll{TAB}0x{p:x},{xreg}")
        self._emit(f"{op}{TAB}{xreg},{s}")
        if k:
            self._emit(f"sll{TAB}0x{k:x},{xreg}")
        return True

    def _x_scratch_libre(self, q: Quad) -> str:
        pos = self._pos_of_item.get(id(q))
        if pos is None:
            return "XWA"
        lies = {o.raw for o in (q.a1, q.a2, q.re)
                if o is not None and o.kind in (OperandKind.TEMP,
                                                OperandKind.LOCAL)}

        def _vit(v):
            iv = self.fl.intervals.get(v)
            return iv is not None and iv.start < pos < iv.end
        pris = set()
        for v, r in self.alloc.mapping.items():
            if v not in lies and _vit(v):
                pris.add(self._X_OF.get(r) or self._SUB_TO_X.get(r) or r)
        for t, x in self._ptr_reg.items():
            if t not in lies and _vit(t):
                pris.add(x)
        for x in ("XWA", "XBC", "XDE", "XHL"):
            if x not in pris:
                return x
        return "XWA"

    def _copie_vers_chaine(self, q: Quad, n0: int) -> None:
        if self._coupe("V2_NO_COPIE_VERS_CHAINE"):
            return
        dst, src = q.a1, q.a2
        if dst is None or src is None \
                or dst.kind not in (OperandKind.TEMP, OperandKind.LOCAL) \
                or src.kind not in (OperandKind.TEMP, OperandKind.LOCAL):
            return
        dx = self._ptr_reg.get(dst.raw)
        if not dx or not dx.startswith("X") or dst.raw in self._ptr_offset:
            return
        if (self._type_size(self._op_type(dst)) or 2) != 4:
            return
        sx = self._ptr_reg.get(src.raw)
        if sx is None:
            r = self.reg(src)
            sx = self._X_OF.get(r) or (r if r and r.startswith("X") else None)
        if not sx or sx == dx or src.raw in self._ptr_offset:
            return
        bancs = {dx, self._XLOW16.get(dx, dx)}
        for l in self.out[n0:]:
            corps = l.split(";")[0].strip()
            if corps and corps.split()[0] in ("ld", "lda") \
                    and corps.split(None, 1)[1].split(",")[0].strip() in bancs:
                return
        self._emit(f"ld{TAB}{dx},{sx}")

    def _ranger_maillon_traversant(self, q: Quad) -> None:
        if _genv("V2_NO_RANGE_TRAVERSANT"):
            return
        for re_ in self._definis_par(q):
            self._ranger_un_maillon(re_.raw)

    def _ranger_un_maillon(self, raw: str) -> None:
        if raw[:1] == "I" and raw not in self._ptr_locaux_traversants:
            return
        x = self._ptr_reg.get(raw)
        if x is None or not x.startswith("X") or raw not in self._spill_off:
            return
        iv = self.fl.intervals.get(raw)
        if iv is None or not getattr(iv, "crosses_call", False):
            return
        off = self._spill_off[raw] + self._arg_depth
        if self.out and self._loaded_base.get(x) != raw \
                and not self._coupe("V2_NO_RANGE_REG_ECRIT"):
            _p = self.out[-1].strip().split(None, 1)
            _d = _p[1].split(",")[0].strip() if len(_p) > 1 else ""
            if _d in self._XLOW16 and _d != x and self._loaded_base.get(_d) == raw:
                x = _d
        src = x if self._spill_slot_size(raw) >= 4 else self._XLOW16.get(x, x)
        if self.out and self.out[-1].strip().replace("\t", " ") \
                == f"ld (XSP+0x{off:x}),{src}":
            return
        self._emit(f"ld{TAB}(XSP+0x{off:x}),{src}")

    _OPS_ECRIT_A1 = {"=", "+=", "-=", "*=", "/=", "%=", "&=", "|=", "^=",
                     "<<=", ">>="}

    def _octet_elargi(self, op, prof: int = 0) -> bool:
        if op is None or op.kind != OperandKind.TEMP or prof > 4:
            return False
        if not hasattr(self, "_defs_temps"):
            d = {}
            for bb in self.cfg.blocks:
                for it in bb.items:
                    if isinstance(it, Quad) and it.re is not None \
                            and it.re.kind == OperandKind.TEMP:
                        d.setdefault(it.re.raw, []).append(it)
            self._defs_temps = d
        defs = self._defs_temps.get(op.raw, [])
        if len(defs) != 1 or defs[0].op != "=":
            return False
        src = defs[0].a2
        if src is None:
            return False
        if self._operand_is_byte(src):
            return not self._signed_op(src)
        return self._octet_elargi(src, prof + 1)

    def _definis_par(self, q: Quad) -> list:
        d = []
        if q.re is not None and q.re.kind == OperandKind.TEMP:
            d.append(q.re)
        if q.op in self._OPS_ECRIT_A1 and q.a1 is not None                 and q.a1.kind == OperandKind.LOCAL                 and not _genv("V2_NO_PTR_LOCAL_TRAVERSANT"):
            d.append(q.a1)
        return d

    def _maillons_rangés(self) -> set:
        c = set()
        for raw, x in self._ptr_reg.items():
            if raw[:1] == "I" and raw not in self._ptr_locaux_traversants:
                continue
            iv = self.fl.intervals.get(raw)
            if x in ("XWA", "XBC", "XDE", "XHL") and raw in self._spill_off \
                    and iv is not None and getattr(iv, "crosses_call", False) \
                    and self._spill_slot_size(raw) >= 4:
                c.add(raw)
        return c

    def _relire_maillons_perdus(self, ops, pos) -> None:
        perdus = getattr(self, "_maillons_perdus", None)
        if not perdus or pos is None:
            return
        ops = [o.base if (o is not None and o.kind == OperandKind.DEREF
                          and o.base is not None) else o for o in ops]
        lies = {o.raw for o in ops if o is not None
                and o.kind in (OperandKind.TEMP, OperandKind.LOCAL)}
        for o in ops:
            if o is None or o.kind not in (OperandKind.TEMP, OperandKind.LOCAL) \
                    or o.raw not in perdus:
                continue
            x = self._ptr_reg.get(o.raw)
            if x is None:
                continue
            conflit = False
            for v, r in self.alloc.mapping.items():
                if v in lies or v in self._ptr_reg:
                    continue
                if self._SUB_TO_X.get(r, r) != x and r != self._XLOWS.get(x):
                    continue
                iv = self.fl.intervals.get(v)
                if iv is not None and iv.start < pos < iv.end:
                    _qc = getattr(self, "_quad_en_cours", None)
                    if _qc is not None \
                            and not self._coupe("V2_NO_MAILLON_VIVACITE_EXACTE"):
                        from liveness import quad_use_def
                        _u, _ = quad_use_def(
                            getattr(self, "_quad_orig", {}).get(id(_qc), _qc))
                        if v not in _u and self._vivant_apres(_qc, v) is False:
                            continue
                    conflit = True
                    break
            if conflit:
                continue
            if not self._coupe("V2_NO_MAILLON_PERDU_HORS_CHAINE"):
                _ch = any(v != o.raw and xr == x
                          and (iv := self.fl.intervals.get(v)) is not None
                          and iv.start < pos <= iv.end
                          and self._vivant_apres(getattr(self, "_quad_en_cours", None)
                                                 or Quad("=", None, None, None, 0), v)
                          is not False
                          for v, xr in self._ptr_reg.items())
                if _ch:
                    _alt = next((y for y in ("XWA", "XBC", "XDE", "XHL")
                                 if y != x and not any(
                                     v != o.raw and xr == y
                                     and (iv := self.fl.intervals.get(v)) is not None
                                     and iv.start < pos <= iv.end
                                     for v, xr in self._ptr_reg.items())
                                 and not self._r16_habite(self._XLOWS[y],
                                                          getattr(self, "_quad_en_cours", None))),
                                None)
                    if _alt is None:
                        continue
                    x = _alt
                    self._ptr_reg[o.raw] = x
            off = self._spill_off[o.raw] + self._arg_depth
            self._emit(f"ld{TAB}{x},(XSP+0x{off:x})")
            self._loaded_base.pop(x, None)
            if not self._coupe("V2_NO_ARG4_SUIT_RELECTURE"):
                self._loaded_base[x] = o.raw
                self._noter_tenu(x, o.raw)
            perdus.discard(o.raw)

    def _wa_occupe(self, q: Quad) -> bool:
        if _genv("V2_NO_SCRATCH_HORS_WA"):
            return False
        return self._scratch_hors_chaine_xwa(q, False) != "WA"

    def _r16_libre_ici(self, q: Quad, r: str) -> bool:
        pos = self._pos_of_item.get(id(q))
        if pos is None:
            return False
        x = self._X_OF.get(r) or self._SUB_TO_X.get(r)
        lies = {o.raw for o in (q.a1, q.a2, q.re)
                if o is not None and o.kind == OperandKind.TEMP}

        def _vit(v) -> bool:
            iv = self.fl.intervals.get(v)
            return iv is not None and iv.start < pos < iv.end
        for v, rr in self.alloc.mapping.items():
            if v not in lies and _vit(v) and (
                    rr == x or self._X_OF.get(rr) == x
                    or self._SUB_TO_X.get(rr) == x):
                return False
        return not any(xx == x and tv not in lies and _vit(tv)
                       for tv, xx in self._ptr_reg.items())

    def _scratch_hors_chaine_xwa(self, q: Quad, byte: bool) -> str:
        defaut = "A" if byte else "WA"
        pos = self._pos_of_item.get(id(q))
        if pos is None:
            return defaut
        lies = {o.raw for o in (q.a1, q.a2, q.re)
                if o is not None and o.kind == OperandKind.TEMP}

        def _vit(v) -> bool:
            iv = self.fl.intervals.get(v)
            return iv is not None and iv.start < pos < iv.end
        _wa_alloc = (not _genv("V2_NO_ABRI_ALLOC_WA")) and any(
            r in ("WA", "A", "W", "XWA") and v not in lies and _vit(v)
            for v, r in self.alloc.mapping.items())
        if not _wa_alloc and not any(x == "XWA" and tv not in lies and _vit(tv)
                                     for tv, x in self._ptr_reg.items()):
            return defaut
        pris = {"WA"}
        for v, r in self.alloc.mapping.items():
            if v not in lies and _vit(v):
                pris.add(r)
                pris.add(self._XLOWS.get(r, r))
                _x = self._SUB_TO_X.get(r)
                if _x:
                    pris.add(self._XLOWS.get(_x, _x))
        for tv, x in self._ptr_reg.items():
            if tv not in lies and _vit(tv):
                pris.add(self._XLOWS.get(x, x))
        for r16, r8 in (("BC", "C"), ("DE", "E"), ("HL", "L")):
            if r16 not in pris:
                return r8 if byte else r16
        if not byte and not self._coupe("V2_NO_SCRATCH_IXYZ"):
            for r16 in ("IX", "IY", "IZ"):
                if r16 not in pris and self._ixyz_libre(r16):
                    return r16
        return defaut

    def _abriter_chaine_hors_xwa(self, q: Quad) -> None:
        if _genv("V2_NO_ABRI_XWA"):
            return False
        pos = self._pos_of_item.get(id(q))
        if pos is None:
            return False
        lies = {o.raw for o in (q.a1, q.a2, q.re)
                if o is not None and o.kind == OperandKind.TEMP}
        vivants = []
        for tv, x in self._ptr_reg.items():
            if x != "XWA" or tv in lies:
                continue
            iv = self.fl.intervals.get(tv)
            if iv is not None and iv.start < pos < iv.end:
                vivants.append(tv)
        if not _genv("V2_NO_ABRI_ALLOC_WA"):
            for v, r in self.alloc.mapping.items():
                if r in ("WA", "A", "W", "XWA") and v not in lies                         and v not in self._ptr_reg:
                    iv = self.fl.intervals.get(v)
                    if iv is not None and iv.start < pos < iv.end:
                        rd = self.reg(q.re) if q.re is not None else None
                        return self._SUB_TO_X.get(rd, rd) != "XWA"                             and self._XLOWS.get(rd, rd) != "WA"
        if not vivants:
            return False
        pris = {"WA"}
        for o in (q.a1, q.a2, q.re):
            r = self.reg(o) if o is not None else None
            if r:
                pris.add(self._XLOWS.get(r, r))
                pris.add(self._XLOWS.get(self._SUB_TO_X.get(r, r), r))
        fin = max(self.fl.intervals[tv].end for tv in vivants)

        def _recoupe(iv) -> bool:
            return iv is not None and iv.start <= fin and iv.end >= pos
        for v, r in self.alloc.mapping.items():
            if _recoupe(self.fl.intervals.get(v)):
                pris.add(r)
                pris.add(self._XLOWS.get(r, r))
                _x = self._SUB_TO_X.get(r)
                if _x:
                    pris.add(self._XLOWS.get(_x, _x))
        for tv, x in self._ptr_reg.items():
            if tv not in vivants and _recoupe(self.fl.intervals.get(tv)):
                pris.add(self._XLOWS.get(x, x))
        _cands = ("XIX", "XIY", "XDE", "XHL")
        if not self.fn.is_interrupt and not self._coupe("V2_NO_ABRI_XWA_SAUVE"):
            _cands = tuple(x for x in _cands if x[1:] not in ("IX", "IY")
                           or self._ixyz_libre(x[1:]))
        libre = next((x for x in _cands
                      if self._XLOWS.get(x) not in pris), None)
        if libre is None:
            rd = self.reg(q.re) if q.re is not None else None
            return self._SUB_TO_X.get(rd, rd) != "XWA" \
                and self._XLOWS.get(rd, rd) != "WA"
        _t_xwa = self._x_tenu.get("XWA")
        _preuve = (_t_xwa is not None and _t_xwa[0] in vivants
                   and self._x_ecrit.get("XWA", 0) == _t_xwa[1]
                   and not self._coupe("V2_NO_ABRI_XWA_PREUVE"))
        self._emit(f"ld{TAB}{libre},XWA")
        if _preuve:
            self._noter_tenu(libre, _t_xwa[0])
        for tv in vivants:
            self._ptr_reg[tv] = libre
        lb = getattr(self, "_loaded_base", None)
        if lb is not None and lb.get("XWA") is not None:
            lb[libre] = lb["XWA"]
        return False

    def _noter_resultat_u32(self, q: Quad, xreg: str) -> None:
        if q.re is None or q.re.kind != OperandKind.TEMP:
            return
        off = self._spill_off.get(q.re.raw)
        if off is not None and q.re.raw not in getattr(self, "_frame_temp_off", {})                 and not self._coupe("V2_NO_RESULTAT_U32_EN_CASE"):
            self._emit(f"ld{TAB}(XSP+0x{off + self._arg_depth:x}),{xreg}")
            self._ptr_reg.pop(q.re.raw, None)
            return
        _r = self.alloc.mapping.get(q.re.raw)
        if _r is not None and self._type_size(self._op_type(q.re)) == 4 \
                and not self._coupe("V2_NO_RESULTAT_U32_REG_ALLOUE"):
            _xr = self._X_OF.get(self._SUB_TO_X.get(_r, _r), _r)
            if _xr in _FAMILLE_X:
                if _xr != xreg:
                    self._emit(f"ld{TAB}{_xr},{xreg}")
                self._ptr_reg[q.re.raw] = _xr
                return
        self._ptr_reg[q.re.raw] = xreg

    def _emit_muldiv(self, q: Quad) -> None:
        if self._is_u32(q.a1):
            if q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_LU,
                              OperandKind.IMM_L, OperandKind.IMM_RAW):
                n = q.a2.index & 0xFFFFFFFF if q.a2.index is not None else 0
                signed = self._op_type(q.a1) == 8
                if q.op == "*" and n == 0:
                    self._emit(f"ld{TAB}XHL,0x0")
                    self._noter_resultat_u32(q, "XHL")
                    self._flags_reg = None
                    return
                _xu = "XHL"
                _ra = self.reg(q.re) if (q.re is not None and q.re.kind ==
                                         OperandKind.TEMP) else None
                _xa = self._X_OF.get(_ra, _ra) if _ra else None
                if _xa in ("XWA", "XBC", "XDE", "XHL", "XIX", "XIY", "XIZ") \
                        and not _genv("V2_NO_U32_POW2_ALLOC"):
                    _xu = _xa
                _pos = self._pos_of_item.get(id(q))
                if _pos is not None and not _genv("V2_NO_U32_POW2_CHAINE"):
                    _lies = {o.raw for o in (q.a1, q.a2, q.re)
                             if o is not None and o.kind in (OperandKind.TEMP,
                                                             OperandKind.LOCAL)}

                    def _vit(v):
                        iv = self.fl.intervals.get(v)
                        return iv is not None and iv.start < _pos < iv.end
                    _chaines = {x for t, x in self._ptr_reg.items()
                                if t not in _lies and _vit(t)}
                    if _xu in _chaines:
                        _pris = set(_chaines)
                        for v, r in self.alloc.mapping.items():
                            if v not in _lies and _vit(v):
                                _pris.add(self._X_OF.get(
                                    self._SUB_TO_X.get(r, r), r))
                                _pris.add(self._SUB_TO_X.get(r, r))
                        _libre = next((x for x in ("XWA", "XBC", "XDE", "XHL",
                                                   "XIX", "XIY", "XIZ")
                                       if x not in _pris), None)
                        if _libre is not None:
                            _xu = _libre
                if q.op == "*" and n == 1:
                    self._load_u32_into(_xu, q.a1)
                    self._noter_resultat_u32(q, _xu)
                    self._flags_reg = None
                    return
                if q.op == "*" and n >= 2 and (n & (n - 1)) == 0:
                    self._load_u32_into(_xu, q.a1)
                    if n == 2:
                        self._emit(f"add{TAB}{_xu},{_xu}")
                    else:
                        mnem = "sla" if signed else "sll"
                        self._emit(f"{mnem}{TAB}0x{n.bit_length() - 1:x},{_xu}")
                    self._noter_resultat_u32(q, _xu)
                    self._flags_reg = None
                    return
                if q.op == "/" and n >= 2 and (n & (n - 1)) == 0 and not signed:
                    self._load_u32_into("XHL", q.a1)
                    self._emit(f"srl{TAB}0x{n.bit_length() - 1:x},XHL")
                    self._noter_resultat_u32(q, "XHL")
                    self._flags_reg = None
                    return
                if q.op == "/" and n >= 2 and (n & (n - 1)) == 0 and signed \
                        and not self._coupe("V2_NO_DIVS32_DECALAGE"):
                    k = n.bit_length() - 1
                    self._load_u32_into("XWA", q.a1)
                    self._emit(f"ld{TAB}XHL,XWA")
                    self._emit(f"sra{TAB}0xf,XHL")
                    self._emit(f"sra{TAB}0x0,XHL")
                    self._emit(f"and{TAB}XHL,0x{n - 1:x}")
                    self._emit(f"add{TAB}XHL,XWA")
                    while k > 0:
                        p = min(k, 16)
                        self._emit(f"sra{TAB}0x{p % 16:x},XHL")
                        k -= p
                    self._noter_resultat_u32(q, "XHL")
                    self._flags_reg = None
                    return
            _abris = [] if self._coupe("V2_NO_ABRI_AIDE32") else [
                x for b, x in (("BC", "XBC"), ("DE", "XDE"))
                if self._r16_habite(b, q) or self._operande_survit(b, q)]
            _res = "XHL"
            if _abris is not None and not self._coupe("V2_NO_ABRI_AIDE32") \
                    and not self._coupe("V2_NO_ABRI_AIDE32_XHL"):
                for b, x in (("WA", "XWA"), ("HL", "XHL")):
                    if self._r16_habite(b, q) or self._operande_survit(b, q):
                        _abris.append(x)
                if "XHL" in _abris:
                    _res = next((x for x in ("XWA", "XBC", "XDE") if x not in _abris), None)
                    if _res is None:
                        raise SelectError(f"aide 32 bits : aucun registre pour le résultat {q!r}")
            for _x in _abris:
                self._emit(f"push{TAB}{_x}")
                self._arg_depth += 4
            self._load_u32_into("XWA", q.a1)
            self._load_u32_into("XBC", q.a2)
            helper = {"*": "C9H_mullu", "/": "C9H_divlu",
                      "%": "C9H_remlu"}[q.op]
            if self._op_type(q.a1) == 8:
                helper = {"*": "C9H_mulls", "/": "C9H_divls",
                          "%": "C9H_remls"}[q.op]
            if helper not in self.externs:
                self.externs.append(helper)
            self._emit(f"cal{TAB}{helper}")
            if _res != "XHL":
                self._emit(f"ld{TAB}{_res},XHL")
            for _x in reversed(_abris):
                self._arg_depth -= 4
                self._emit(f"pop{TAB}{_x}")
            if not self._coupe("V2_NO_AIDE32_RESULTAT_XHL"):
                self._noter_resultat_u32(q, _res)
            self._flags_reg = None
            return
        self._sous_abri_xwa(q, self._emit_muldiv_16)

    def _sous_abri_xwa(self, q: Quad, emettre) -> None:
        if q.op in ("*", "/") and q.a2 is not None \
                and q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW) \
                and not self._coupe("V2_NO_ABRI_XWA_PUISSANCE2"):
            _n = (q.a2.index or 0) & 0xFFFF
            _rd = self.reg(q.re) if q.re is not None else None
            if _n >= 2 and (_n & (_n - 1)) == 0 and _rd is not None \
                    and self._XLOWS.get(self._SUB_TO_X.get(_rd, _rd), _rd) != "WA" \
                    and not self._is_byte(q.re) \
                    and (q.op == "*" or self._op_type(q.a1) not in _SIGNED_TYPES):
                emettre(q)
                return
        if self._abriter_chaine_hors_xwa(q):
            self._emit(f"push{TAB}XWA")
            self._arg_depth += 4
            self._abri_xwa_actif = True
            try:
                emettre(q)
                _ps = getattr(self, "_pending_post_store", None)
                if _ps is not None:
                    self._pending_post_store = None
                    self._emit(f"ld{TAB}(XSP+0x{_ps[0]:x}),{_ps[1]}")
            finally:
                self._arg_depth -= 4
                self._abri_xwa_actif = False
            self._emit(f"pop{TAB}XWA")
            return
        emettre(q)

    def _emit_muldiv_16(self, q: Quad) -> None:
        _byte_imm_n = q.a2.index & 0xFF if q.a2.kind in \
            (OperandKind.IMM_U, OperandKind.IMM_RAW) else 0
        _byte_is_pow2 = _byte_imm_n >= 2 and (_byte_imm_n & (_byte_imm_n - 1)) == 0
        if q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW) \
                and self._is_byte(q.a1) and self._is_byte(q.re) \
                and not _byte_is_pow2:
            n = q.a2.index & 0xFF
            signed = self._signed_op(q.a1)
            rd = self.reg(q.re)
            if rd is None and q.re is not None \
                    and q.re.kind == OperandKind.TEMP \
                    and not _genv("V2_NO_MULDIV_OCTET_SPILL"):
                rd = "WA"
                if q.re.raw in self._spill_off:
                    self._pending_post_store = (
                        self._spill_off[q.re.raw] + self._arg_depth, "A")
                else:
                    self._temp_override[q.re.raw] = "A"
            rd_byte = self._BYTE_REG.get(rd, rd) if rd in self._BYTE_REG else rd
            if q.op == "*" and n == 0:
                self._emit(f"ld{TAB}{rd_byte},0x0")
                self._flags_reg = None
                return
            if q.op == "*" and n == 1:
                a1r = self.reg(q.a1)
                if a1r is None and q.a1.kind == OperandKind.PARAM:
                    off = self.param_off.get(q.a1.index, 4) + self._arg_depth
                    self._emit(f"ld{TAB}{rd_byte},(XSP+0x{off:x})")
                elif a1r in self._BYTE_REG and rd in self._BYTE_REG \
                        and q.a1.kind == OperandKind.TEMP \
                        and self._produit_d_octets(q.re.raw) \
                        and not self._coupe("V2_NO_PRODUIT_OCTETS_FOIS_UN"):
                    if a1r != rd:
                        self._emit(f"ld{TAB}{rd},{a1r}")
                else:
                    a1_target = self._BYTE_REG.get(a1r, a1r)
                    if a1_target != rd_byte:
                        self._emit(f"ld{TAB}{rd_byte},{a1_target}")
                self._flags_reg = None
                return
            a1r = self.reg(q.a1)
            if a1r is None and q.a1.kind == OperandKind.PARAM:
                off = self.param_off.get(q.a1.index, 4) + self._arg_depth
                self._emit(f"ld{TAB}A,(XSP+0x{off:x})")
            elif a1r in self._BYTE_REG and self._BYTE_REG[a1r] != "A":
                self._emit(f"ld{TAB}A,{self._BYTE_REG[a1r]}")
            elif a1r is not None and a1r != "WA":
                self._emit(f"ld{TAB}A,{self._BYTE_REG.get(a1r, a1r)}")
            elif a1r is None:
                self._load_src_into("A", q.a1)
            if q.op == "*":
                mnem = "muls" if signed else "mul"
                self._emit(f"{mnem}{TAB}WA,0x{n:x}")
                _mots = ("BC", "DE", "HL") \
                    if self._coupe("V2_NO_PRODUIT_OCTET_IMM_MOT_INDEX") \
                    else ("BC", "DE", "HL", "IX", "IY", "IZ")
                if rd in _mots and q.re is not None \
                        and q.re.kind == OperandKind.TEMP \
                        and self._produit_d_octets(q.re.raw) \
                        and not self._coupe("V2_NO_PRODUIT_OCTET_IMM_MOT"):
                    self._emit(f"ld{TAB}{rd},WA")
                elif rd_byte != "A":
                    self._emit(f"ld{TAB}{rd_byte},A")
            else:
                self._emit(f"{'exts' if signed else 'extz'}{TAB}WA")
                mnem = "divs" if signed else "div"
                self._emit(f"{mnem}{TAB}WA,0x{n:x}")
                src_byte = "W" if q.op == "%" else "A"
                if rd_byte != src_byte:
                    self._emit(f"ld{TAB}{rd_byte},{src_byte}")
            self._flags_reg = None
            return
        if q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW):
            n = q.a2.index & 0xFFFF
            if q.op == "*" and n == 0:
                rd = self.reg(q.re)
                if rd is not None:
                    self._emit(f"ld{TAB}{rd},0x0")
                    self._flags_reg = None
                    return
            if q.op == "*" and n == 1:
                rd = self.reg(q.re)
                if rd is not None:
                    a1r = self.reg(q.a1)
                    _cst1 = None
                    if q.a1.kind in (OperandKind.TEMP, OperandKind.LOCAL) \
                            and not self._coupe("V2_NO_MUL_UN_CHARGE"):
                        _defs1: dict = {}
                        for _bbd in self.cfg.blocks:
                            for _qd in _bbd.items:
                                if isinstance(_qd, Quad) and _qd.re is not None \
                                        and _qd.re.kind in (OperandKind.TEMP, OperandKind.LOCAL):
                                    _defs1.setdefault(_qd.re.raw, []).append(_qd)
                        _cst1 = self._valeur_constante_simple(q.a1, _defs1)
                    if _cst1 is not None and rd in ("WA", "BC", "DE", "HL") \
                            and not self._coupe("V2_NO_MUL_UN_CHARGE"):
                        self._emit(f"ld{TAB}{rd},0x{_cst1 & 0xFFFF:x}")
                    elif q.a1.kind in (OperandKind.TEMP, OperandKind.LOCAL) \
                            and a1r == rd and rd in ("WA", "BC", "DE", "HL") \
                            and not self._coupe("V2_NO_MUL_UN_CHARGE"):
                        self._load_src_into(rd, q.a1)
                    elif a1r is not None and a1r != rd:
                        self._emit(f"ld{TAB}{rd},{a1r}")
                    elif a1r is None and q.a1.kind == OperandKind.PARAM:
                        off = self.param_off.get(q.a1.index, 4) + self._arg_depth
                        self._emit(f"ld{TAB}{rd},(XSP+0x{off:x})")
                    elif a1r is None and q.a1.kind == OperandKind.SYMBOL \
                            and q.a1.name:
                        self._emit(f"ld{TAB}{rd},({q.a1.name})")
                    self._flags_reg = None
                    return
            if q.op == "/" and n > 1 and (n & (n - 1)) == 0 \
                    and self._op_type(q.a1) not in _SIGNED_TYPES:
                signed_div = False
                byte_op = self._is_byte(q.re)
                rd = self.reg(q.re)
                if rd is not None:
                    a1r = self.reg(q.a1)
                    target = self._BYTE_REG.get(rd, rd) if byte_op else rd
                    a1_target = self._BYTE_REG.get(a1r, a1r) if byte_op else a1r
                    if a1_target is not None and a1_target != target:
                        self._emit(f"ld{TAB}{target},{a1_target}")
                    elif a1r is None and q.a1.kind == OperandKind.PARAM:
                        off = self.param_off.get(q.a1.index, 4) + self._arg_depth
                        self._emit(f"ld{TAB}{target},(XSP+0x{off:x})")
                    elif a1r is None and q.a1.kind == OperandKind.SYMBOL \
                            and q.a1.name:
                        self._emit(f"ld{TAB}{target},({q.a1.name})")
                    elif a1r is None and q.a1.kind == OperandKind.TEMP \
                            and q.a1.raw in self._spill_off \
                            and q.a1.raw not in self._ptr_reg \
                            and not _genv("V2_NO_DECALAGE_SOURCE_SPILL"):
                        self._load_src_into(target, q.a1)
                    elif a1r is None and q.a1.kind == OperandKind.TEMP:
                        pass
                    elif a1r is None:
                        self._load_src_into(target, q.a1)
                    mnem = "sra" if signed_div else "srl"
                    self._emit(f"{mnem}{TAB}0x{n.bit_length() - 1:x},{target}")
                    self._flags_reg = None
                    return
                if q.re is not None and q.re.raw in self._spill_off \
                        and not self._coupe("V2_NO_DECALAGE_RESULTAT_SPILL"):
                    a1r = self.reg(q.a1)
                    if a1r is None and q.a1.kind == OperandKind.PARAM:
                        off = self.param_off.get(q.a1.index, 4) + self._arg_depth
                        self._emit(f"ld{TAB}WA,(XSP+0x{off:x})")
                    elif a1r is not None and a1r != "WA":
                        self._emit(f"ld{TAB}WA,{a1r}")
                    elif a1r is None:
                        self._load_src_into("WA", q.a1)
                    self._emit(f"srl{TAB}0x{n.bit_length() - 1:x},WA")
                    self._emit(f"ld{TAB}{self._mem_or_reg(q.re, False)},WA")
                    self._flags_reg = None
                    return
            if q.op == "*" and n >= 2 and (n & (n - 1)) == 0:
                rd = self.reg(q.re)
                if rd is not None:
                    a1r = self.reg(q.a1)
                    if n == 2:
                        if a1r is not None and a1r != rd:
                            self._emit(f"ld{TAB}{rd},{a1r}")
                            self._emit(f"add{TAB}{rd},{a1r}")
                            self._flags_reg = None
                            return
                        if a1r is not None and a1r == rd:
                            self._emit(f"add{TAB}{rd},{rd}")
                            self._flags_reg = None
                            return
                        byte_dst = self._is_byte(q.re) and rd in self._BYTE_REG
                        target = self._BYTE_REG[rd] if byte_dst else rd
                        use_mem_form = self._dst_only_used_as_return(q.re.raw) \
                            if q.re is not None else False
                        if q.a1.kind == OperandKind.PARAM:
                            off = self.param_off.get(q.a1.index, 4) + self._arg_depth
                            mem = f"(XSP+0x{off:x})"
                            self._emit(f"ld{TAB}{target},{mem}")
                            if use_mem_form:
                                self._emit(f"add{TAB}{target},{mem}")
                            else:
                                self._emit(f"add{TAB}{target},{target}")
                            self._flags_reg = None
                            return
                        if q.a1.kind == OperandKind.SYMBOL and q.a1.name:
                            mem = f"({q.a1.name})"
                            self._emit(f"ld{TAB}{target},{mem}")
                            if use_mem_form:
                                self._emit(f"add{TAB}{target},{mem}")
                            else:
                                self._emit(f"add{TAB}{target},{target}")
                            self._flags_reg = None
                            return
                        self._load_src_into(target, q.a1)
                        self._emit(f"add{TAB}{target},{target}")
                        self._flags_reg = None
                        return
                    else:
                        if a1r is not None and a1r != rd:
                            self._emit(f"ld{TAB}{rd},{a1r}")
                        elif a1r is None and q.a1.kind == OperandKind.PARAM:
                            off = self.param_off.get(q.a1.index, 4) + self._arg_depth
                            self._emit(f"ld{TAB}{rd},(XSP+0x{off:x})")
                        elif a1r is None and q.a1.kind == OperandKind.SYMBOL \
                                and q.a1.name:
                            self._emit(f"ld{TAB}{rd},({q.a1.name})")
                        elif a1r is None and q.a1.kind == OperandKind.TEMP \
                                and q.a1.raw in self._spill_off \
                                and q.a1.raw not in self._ptr_reg \
                                and not _genv("V2_NO_DECALAGE_SOURCE_SPILL"):
                            self._load_src_into(rd, q.a1)
                        elif a1r is None and q.a1.kind == OperandKind.TEMP:
                            pass
                        elif a1r is None:
                            self._load_src_into(rd, q.a1)
                        signed = self._signed_op(q.a1)
                        mnem = "sla" if signed else "sll"
                        self._emit(f"{mnem}{TAB}0x{n.bit_length() - 1:x},{rd}")
                        self._flags_reg = None
                        return
            a1r = self.reg(q.a1)
            _oct = self._is_byte(q.a1) \
                and not _genv("V2_NO_MULDIV_OCTET_ETENDU")
            _ext1 = "exts" if self._signed_op(q.a1) else "extz"
            if a1r is None and q.a1.kind == OperandKind.PARAM:
                off = self.param_off.get(q.a1.index, 4) + self._arg_depth
                if _oct:
                    self._emit(f"ld{TAB}A,(XSP+0x{off:x})")
                    self._emit(f"{_ext1}{TAB}WA")
                else:
                    self._emit(f"ld{TAB}WA,(XSP+0x{off:x})")
            elif a1r is not None and a1r != "WA" and _oct \
                    and self._octet_de(a1r) is not None:
                _b = self._octet_de(a1r)
                if _b != "A":
                    self._emit(f"ld{TAB}A,{_b}")
                self._emit(f"{_ext1}{TAB}WA")
            elif a1r == "WA" and _oct:
                self._emit(f"{_ext1}{TAB}WA")
            elif a1r is not None and a1r != "WA":
                self._emit(f"ld{TAB}WA,{a1r}")
            elif a1r is None:
                self._load_src_into("WA", q.a1)
            signed = self._signed_op(q.a1)
            _spill = q.re is not None and self.reg(q.re) is None
            _dst = (self.reg(q.re) if q.re is not None else None) or "HL"
            if q.op == "*":
                mnem = "muls" if signed else "mul"
                self._emit(f"{mnem}{TAB}XWA,0x{n:x}")
                _src = "WA"
            else:
                self._emit(f"{'exts' if signed else 'extz'}{TAB}XWA")
                mnem = "divs" if signed else "div"
                self._emit(f"{mnem}{TAB}XWA,0x{n:x}")
                _src = "QWA" if q.op == "%" else "WA"
            if q.op == "*" and not _spill and q.re is not None \
                    and q.re.kind == OperandKind.TEMP and _dst in self._X_OF \
                    and not self._coupe("V2_NO_PRODUIT16_ENTIER_IMM") \
                    and not (getattr(self, "_abri_xwa_actif", False)
                             and self._X_OF[_dst] == "XWA") \
                    and self._produit16_vers_32(q.re.raw):
                _xd = self._X_OF[_dst]
                if _xd != "XWA":
                    self._emit(f"ld{TAB}{_xd},XWA")
                self._ptr_reg[q.re.raw] = _xd
                self._noter_tenu(_xd, q.re.raw)
                self._loaded_base[_xd] = q.re.raw
                self.__dict__.setdefault("_produit32_de", {})[q.re.raw] = _xd
                self._flags_reg = None
                return
            if _spill:
                self._emit(f"ld{TAB}{self._mem_or_reg(q.re, False)},{_src}")
            else:
                _src = self._srcs_largeur_de(_dst, _src)
                self._emit(f"ld{TAB}{_dst},{_src}")
            self._flags_reg = None
            return
        signed = self._signed_op(q.a1) \
            or self._signed_op(q.re)
        def _octet_ns(o):
            if self._octet_elargi(o):
                return True
            _kinds = (OperandKind.TEMP, OperandKind.LOCAL, OperandKind.PARAM) \
                if self._coupe("V2_NO_MUL_OCTETS_GLOBAUX") else \
                (OperandKind.TEMP, OperandKind.LOCAL, OperandKind.PARAM, OperandKind.SYMBOL)
            return (not self._coupe("V2_NO_MUL_OCTETS_DIRECTS")
                    and o is not None
                    and o.kind in _kinds
                    and (o.kind != OperandKind.SYMBOL or bool(o.name))
                    and self._operand_is_byte(o) and not self._signed_op(o))
        if q.op == "*" and not signed and not self._coupe("V2_NO_MUL_OCTETS") \
                and not str(self.reg(q.re) or "").startswith("X") \
                and _octet_ns(q.a1) and _octet_ns(q.a2):
            b1, b2 = self._byte_operand(q.a1), self._byte_operand(q.a2)
            if b2 == "A":
                b1, b2 = b2, b1
            _oct = ("A", "W", "B", "C", "D", "E", "H", "L", "IXL", "IXH",
                    "IYL", "IYH", "IZL", "IZH")
            if b2 != "A" and (b2 in _oct[1:8] or b2.startswith("(")) \
                    and (b1 in _oct or b1.startswith("(")):
                if b1 != "A":
                    self._emit(f"ld{TAB}A,{b1}")
                self._emit(f"mul{TAB}WA,{b2}")
                if q.re is not None and self.reg(q.re) is None:
                    self._emit(f"ld{TAB}{self._mem_or_reg(q.re, False)},WA")
                else:
                    self._ld_ajuste((self.reg(q.re) if q.re is not None
                                     else None) or "HL", "WA", False)
                self._flags_reg = None
                return
        a1r = self.reg(q.a1)
        a2r_pre = self.reg(q.a2)
        _fam_a2 = str(a2r_pre).lstrip("X") if a2r_pre else None
        _fam_a1 = str(a1r).lstrip("X") if a1r else None
        if _fam_a2 == "WA" and _fam_a1 != "WA" \
                and q.a2.kind in (OperandKind.TEMP, OperandKind.LOCAL):
            tmp = self._safe_scratch(evite=("WA", a1r or ""), q=q)
            if q.re is not None and q.re.kind == OperandKind.TEMP \
                    and not self._coupe("V2_NO_DIVISEUR_HABITE"):
                _pos = self._pos_of_item.get(id(q))

                def _r16(r):
                    x = self._SUB_TO_X.get(r) or self._X_OF.get(r) or r
                    return self._XLOWS.get(x, x)
                _habite = _pos is not None and any(
                    v not in (q.re.raw, q.a2.raw) and _r16(r) == tmp
                    and (iv := self.fl.intervals.get(v)) is not None
                    and iv.start <= _pos <= iv.end
                    for v, r in self.alloc.mapping.items())
                if not _habite and not self._coupe("V2_NO_DIVISEUR_HORS_CHAINE"):
                    _habite = self._r16_habite(tmp, q)
                if _habite:
                    _sauves = {str(r).lstrip("XQ")
                               for r in self.alloc.callee_saved_used}
                    _non_sauves = set() if self._coupe("V2_NO_DIVISEUR_HORS_CHAINE") \
                        else {r for r in ("IX", "IY", "IZ") if r not in _sauves}
                    _alt = self._reg_libre_sur_intervalle(
                        q.re.raw, {"WA", _fam_a1 or ""} | _non_sauves)
                    if _alt:
                        tmp = _alt
                    elif not self._coupe("V2_NO_DIVISEUR_HORS_CHAINE") \
                            and self._r16_habite(tmp, q):
                        _bre = self._banque_r16(self.reg(q.re) or "")
                        _tmp2 = next((r for r in ("BC", "DE", "HL")
                                      if r not in (_fam_a1, "WA") and r != _bre), None) \
                            if self._gc_flag and not self._coupe("V2_NO_DIVISEUR_ABRI") else None
                        if _tmp2 is None:
                            raise SelectError(f"diviseur sans registre hors chaîne: {q!r}")
                        _abri_div = self._X_OF[_tmp2]
                        self._emit(f"push{TAB}{_abri_div}")
                        self._arg_depth += 4
                        tmp = _tmp2
            if str(a2r_pre).startswith("X"):
                tmp = "X" + tmp
            self._emit(f"ld{TAB}{tmp},{a2r_pre}")
            self.alloc.mapping[q.a2.raw] = tmp
        a1_deja_32 = False
        if self._operand_is_byte(q.a1) and q.a1.kind not in (
                OperandKind.IMM_U, OperandKind.IMM_RAW,
                OperandKind.IMM_L, OperandKind.IMM_LU):
            src8 = self._byte_operand(q.a1)
            if src8 != "A":
                self._emit(f"ld{TAB}A,{src8}")
            self._emit(f"{'exts' if self._signed_op(q.a1) else 'extz'}{TAB}WA")
            a1r = "WA"
        elif a1r is None and q.a1.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW,
                                           OperandKind.IMM_L, OperandKind.IMM_LU):
            if q.op == "*":
                self._emit(f"ld{TAB}WA,0x{q.a1.index & 0xFFFF:x}")
            else:
                self._emit(f"ld{TAB}XWA,0x{q.a1.index & 0xFFFFFFFF:x}")
                a1_deja_32 = True
        elif a1r is None and q.a1.kind == OperandKind.SYMBOL and q.a1.name:
            self._emit(f"ld{TAB}WA,({q.a1.name})")
        elif a1r is None and q.a1.kind == OperandKind.PARAM:
            off = self.param_off.get(q.a1.index, 4) + self._arg_depth
            self._emit(f"ld{TAB}WA,(XSP+0x{off:x})")
        elif a1r is not None and a1r != "WA":
            self._emit(f"ld{TAB}WA,{a1r}")
        elif a1r is None:
            self._load_src_into("WA", q.a1)
        a2r = self.reg(q.a2)
        if a2r is None and q.a2.kind == OperandKind.PARAM:
            off2 = self.param_off.get(q.a2.index, 4) + self._arg_depth
            b_op = f"(XSP+0x{off2:x})"
        elif a2r is None and q.a2.kind == OperandKind.SYMBOL and q.a2.name:
            b_op = f"({q.a2.name})"
        elif a2r is None and q.a2.raw in self._spill_off \
                and not _genv("V2_NO_MULDIV_FACTEUR_SPILL"):
            b_op = self._mem_or_reg(q.a2, False)
        else:
            b_op = a2r if a2r is not None else "BC"
        if b_op in _X_TO_LO16:
            b_op = _X_TO_LO16[b_op]
        if self._operand_is_byte(q.a2) and q.a2.kind not in (
                OperandKind.IMM_U, OperandKind.IMM_RAW,
                OperandKind.IMM_L, OperandKind.IMM_LU):
            _sc = self._safe_scratch(evite=("WA", "XWA"), q=q)
            _sc = _X_TO_LO16.get(_sc, _sc)
            _en_place = False
            _abri_facteur = None
            if _sc != "WA" and self._r16_habite(_sc, q) \
                    and not self._coupe("V2_NO_FACTEUR_OCTET_HORS_CHAINE"):
                _b2 = self._banque_r16(self.reg(q.a2) or "")
                _iv2 = self.fl.intervals.get(q.a2.raw)
                _pos = self._pos_of_item.get(id(q))
                if _b2 and _b2 != "WA" and _iv2 is not None and _pos is not None \
                        and _iv2.end <= _pos and not self._r16_habite(_b2, q) \
                        and self._byte_operand(q.a2) == self._BYTE_REG.get(_b2):
                    _sc, _en_place = _b2, True
                else:
                    _rd = self.reg(q.re) if q.re is not None else None
                    if self._coupe("V2_NO_FACTEUR_OCTET_ABRI") or _sc not in self._X_OF \
                            or self._banque_r16(_rd or "") == self._banque_r16(_sc):
                        raise SelectError(f"facteur octet sans scratch hors chaîne: {q!r}")
                    _abri_facteur = self._X_OF[_sc]
                    self._emit(f"push{TAB}{_abri_facteur}")
                    self._arg_depth += 4
            if _sc not in ("WA",):
                _lo8 = self._BYTE_REG.get(_sc, _sc)
                if not _en_place:
                    self._emit(f"ld{TAB}{_lo8},{self._byte_operand(q.a2)}")
                self._emit(
                    f"{'exts' if self._signed_op(q.a2) else 'extz'}{TAB}{_sc}")
                b_op = _sc
        re_spilled = q.re is not None and self.reg(q.re) is None
        dstr = (self.reg(q.re) if q.re is not None else None) or "HL"
        _abri_f = locals().get("_abri_facteur")
        _abri_d = locals().get("_abri_div")

        def _fin_abri():
            if _abri_f:
                self._arg_depth -= 4
                self._emit(f"pop{TAB}{_abri_f}")
            if _abri_d:
                self._arg_depth -= 4
                self._emit(f"pop{TAB}{_abri_d}")
        if q.op == "*":
            mnem = "muls" if signed else "mul"
            self._emit(f"{mnem}{TAB}XWA,{b_op}")
            _fin_abri()
            if re_spilled:
                self._emit(f"ld{TAB}{self._mem_or_reg(q.re, False)},WA")
            elif q.re is not None and q.re.kind == OperandKind.TEMP \
                    and dstr in self._X_OF and self._produit16_vers_32(q.re.raw):
                _xd = self._X_OF[dstr]
                if _xd != "XWA":
                    self._emit(f"ld{TAB}{_xd},XWA")
                self._ptr_reg[q.re.raw] = _xd
                self._noter_tenu(_xd, q.re.raw)
                self._loaded_base[_xd] = q.re.raw
                self.__dict__.setdefault("_produit32_de", {})[q.re.raw] = _xd
            else:
                self._ld_ajuste(dstr, "WA", signed)
        else:
            if not a1_deja_32:
                self._emit(f"{'exts' if signed else 'extz'}{TAB}XWA")
            mnem = "divs" if signed else "div"
            self._emit(f"{mnem}{TAB}XWA,{b_op}")
            _fin_abri()
            src = "QWA" if q.op == "%" else "WA"
            if re_spilled:
                if src == "QWA":
                    self._emit(f"ld{TAB}WA,QWA")
                    src = "WA"
                self._emit(f"ld{TAB}{self._mem_or_reg(q.re, False)},{src}")
            else:
                self._ld_ajuste(dstr, src, signed)

    def _emit_shift_imm(self, mnem: str, n: int, target: str) -> None:
        n &= 0x1F
        while n > 15:
            self._emit(f"{mnem}{TAB}0x0,{target}")
            n -= 16
        if n:
            self._emit(f"{mnem}{TAB}0x{n:x},{target}")

    def _emit_shift(self, q: Quad) -> None:
        if q.a2.kind not in (OperandKind.IMM_U, OperandKind.IMM_RAW) \
                and not _genv("V2_NO_ABRI_DECALAGE"):
            self._sous_abri_xwa(q, self._emit_shift_corps)
            return
        self._emit_shift_corps(q)

    def _emit_shift_corps(self, q: Quad) -> None:
        signed = self._signed_op(q.a1) \
            or self._signed_op(q.re)
        if q.op == "<<":
            mnem = "sla" if signed else "sll"
        else:
            mnem = "sra" if signed else "srl"
        if self._is_u32(q.a1) \
                and q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW):
            xr = self._ptr_reg.get(q.re.raw) if q.re is not None else None
            if not (xr and xr.startswith("X")):
                _r16 = self.reg(q.re) if q.re is not None else None
                if _r16 in self._X_OF:
                    xr = self._X_OF[_r16]
                elif _r16 in self._XLOWS \
                        and not self._coupe("V2_NO_DECALAGE_U32_ALLOC_FORME_X"):
                    xr = _r16
            if not (xr and xr.startswith("X")):
                vivants = self._vregs_overlapping(
                    {q.re.raw} if q.re is not None else set())
                pris = {self.alloc.mapping.get(v) for v in vivants}
                if not self._coupe("V2_NO_DECALAGE_U32_PRIS_FORME_X"):
                    pris |= {self._XLOWS.get(r, r) for r in pris if r}
                pris |= {self._XLOWS.get(_xr, _xr)
                         for _v, _xr in self._ptr_reg.items() if _v in vivants}
                xr = next((x for x in ("XHL", "XWA", "XBC", "XDE")
                           if self._XLOWS.get(x) not in pris), "XWA")
            self._load_u32_into(xr, q.a1)
            self._emit_shift_imm(mnem, q.a2.index or 0, xr)
            if q.re is not None and q.re.kind in (OperandKind.TEMP, OperandKind.LOCAL) \
                    and q.re.raw in self._spill_off \
                    and not self._coupe("V2_NO_DECALAGE_U32_SPILLE"):
                self._emit(f"ld{TAB}(XSP+0x{self._spill_off[q.re.raw] + self._arg_depth:x}),{xr}")
            if q.re is not None and q.re.kind == OperandKind.TEMP:
                self._ptr_reg.setdefault(q.re.raw, xr)
                self._loaded_base[xr] = q.re.raw
            self._flags_reg = None
            return
        rr = self.reg(q.re)
        if rr is None and q.re is not None \
                and q.re.kind == OperandKind.TEMP:
            _sc = "A" if self._is_byte(q.re) else "WA"
            rr = "WA"
            if q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW) \
                    and self._r16_habite("WA", q) \
                    and not self._coupe("V2_NO_DECALAGE_SCRATCH_VIVANT"):
                _alt = next((w for w in ("HL", "DE", "BC")
                             if not self._r16_habite(w, q)), None)
                if _alt is not None:
                    rr = _alt
                    _sc = ({"HL": "L", "DE": "E", "BC": "C"}[_alt]
                           if self._is_byte(q.re) else _alt)
                elif q.re.raw in self._spill_off \
                        and id(q) not in getattr(self, "_pop_apres", {}):
                    self._emit(f"push{TAB}XWA")
                    self._arg_depth += 4
                    self.__dict__.setdefault("_pop_apres", {})[id(q)] = "XWA"
            if q.re.raw in self._spill_off:
                self._pending_post_store = (
                    self._spill_off[q.re.raw] + self._arg_depth, _sc)
            else:
                self._temp_override[q.re.raw] = _sc
        if rr is None:
            raise SelectError(f"shift sans reg: {q!r}")
        if not _genv("V2_NO_DECALAGE_HORS_ADRESSE"):
            rr = self._resultat_hors_chaine(q, rr)
        if rr == "XWA" and q.a2.kind not in (OperandKind.IMM_U, OperandKind.IMM_RAW) \
                and self._type_size(self._op_type(q.re)) == 4 \
                and not self._coupe("V2_NO_DECALAGE_VAR_HORS_XWA"):
            rr = "WA"
        _relais_wa = None
        if rr == "WA" and q.a2.kind not in (OperandKind.IMM_U,
                                            OperandKind.IMM_RAW) \
                and not _genv("V2_NO_DECALAGE_VAR_HORS_WA"):
            if q.re is not None and q.re.raw in self._spill_off \
                    and getattr(self, "_pending_post_store", None):
                _off, _sc = self._pending_post_store
                rr = next((w for w in ("HL", "DE", "BC")
                           if not self._scratch_hosts_live_vreg(w, q)
                           and not self._r16_habite(w, q)
                           and self._banque_r16(w) != self._banque_r16(
                               self.reg(q.a2) or "")), None)
                if rr is None and not getattr(self, "_abri_xwa_actif", False) \
                        and (self._gc_flag or self._coupe("V2_NO_ABRI_DECALAGE_DERNIER")) \
                        and not self._coupe("V2_NO_DECALAGE_VAR_ABRI"):
                    _b2 = self._banque_r16(self.reg(q.a2) or "")
                    _adr = set()
                    if q.a1.kind == OperandKind.DEREF and q.a1.base is not None:
                        _adr = {self._banque_r16(r) for r in (
                            self.reg(q.a1.base), self._ptr_reg.get(q.a1.base.raw)) if r}
                    rr = next((w for w in ("HL", "DE", "BC")
                               if self._banque_r16(w) != _b2 and w not in _adr), None)
                    if rr is not None:
                        self._emit(f"push{TAB}{self._X_OF[rr]}")
                        self._arg_depth += 4
                        _off += 4
                        self.__dict__.setdefault("_pop_apres", {})[id(q)] = self._X_OF[rr]
                if rr is None:
                    raise SelectError(f"décalage variable, résultat en WA: {q!r}")
                _st = self._BYTE_REG[rr] if _sc == "A" else rr
                if _sc != "A" and (self._type_size(self._op_type(q.re)) or 2) == 4 \
                        and rr in self._X_OF \
                        and not self._coupe("V2_NO_DECALAGE_SPILL_X32"):
                    _st = self._X_OF[rr]
                self._pending_post_store = (_off, _st)
            else:
                try:
                    rr = self._resultat_hors_chaine(q, rr, force=True)
                except SelectError:
                    _rel = self._relais_decalage_wa(q)
                    if _rel is None and self._gc_flag \
                            and not getattr(self, "_abri_xwa_actif", False) \
                            and id(q) not in getattr(self, "_pop_apres", {}) \
                            and q.re is not None and q.re.kind == OperandKind.TEMP \
                            and not self._coupe("V2_NO_DECALAGE_RELAIS_ABRITE"):
                        _b2 = self._banque_r16(self.reg(q.a2) or "") \
                            if q.a2 is not None else None
                        _xc = self._x_prouve(q.a2) if q.a2 is not None else None
                        _bc = {_b2, self._banque_r16(self._XLOW16.get(_xc, ""))
                               if _xc else None, self._banque_r16("WA")}
                        _ad = set()
                        if q.a1.kind == OperandKind.DEREF and q.a1.base is not None:
                            _ad = {self._banque_r16(r) for r in (
                                self.reg(q.a1.base),
                                self._ptr_reg.get(q.a1.base.raw)) if r}
                        _w = next((w for w in ("HL", "DE", "BC")
                                   if self._banque_r16(w) not in _bc
                                   and self._banque_r16(w) not in _ad), None)
                        if _w is not None:
                            self._emit(f"push{TAB}{self._X_OF[_w]}")
                            self._arg_depth += 4
                            self.__dict__.setdefault("_pop_apres", {})[id(q)] = \
                                self._X_OF[_w]
                            _rel = _w
                    if _rel is None:
                        raise
                    rr, _relais_wa = _rel, rr
        load_target = rr
        _taille_a1 = self._type_size(self._op_type(q.a1)) if q.a1 is not None else None
        _octet_ok = not (q.op == ">>" and (_taille_a1 or 1) > 1 and not self._is_byte(q.a1)
                         and not self._operand_is_byte(q.a1)
                         and not self._coupe("V2_NO_DECALAGE_DROIT_OCTET_LARGE"))
        if self._is_byte(q.re) and rr in self._BYTE_REG and _octet_ok:
            load_target = self._BYTE_REG[rr]
        elif (self._type_size(self._op_type(q.re)) == 4) and rr in self._X_OF:
            load_target = self._X_OF[rr]
        _compteur_pret = False
        _r2 = self.reg(q.a2)
        _fam = lambda r: self._X_OF.get(r) or self._SUB_TO_X.get(r) or r
        _xc = self._x_prouve(q.a2)
        _pop_compte = False
        if _xc and _xc != "XWA" and _xc != _fam(_r2 or "") and rr != "WA" \
                and not self._coupe("V2_NO_COMPTE_CHAINE_PROUVEE"):
            _a1w = (self.reg(q.a1) in ("A", "WA", "XWA")
                    or (q.a1.kind in (OperandKind.TEMP, OperandKind.LOCAL)
                        and self._ptr_reg.get(q.a1.raw) == "XWA"))
            _b1p = q.a1.base if q.a1.kind == OperandKind.DEREF else None
            if not _a1w and _b1p is not None \
                    and _b1p.kind in (OperandKind.TEMP, OperandKind.LOCAL) \
                    and (self._ptr_reg.get(_b1p.raw) == "XWA"
                         or self.reg(_b1p) in ("WA", "XWA")) \
                    and self._vivant_apres(q, _b1p.raw) is False \
                    and not self._coupe("V2_NO_COMPTE_PROUVE_BASE_WA"):
                _a1w = True
            if _a1w:
                self._emit(f"push{TAB}{self._XLOW16[_xc]}")
                self._arg_depth += 2
                _pop_compte = True
            else:
                self._emit(f"ld{TAB}WA,{self._XLOW16[_xc]}")
            _compteur_pret = True
        if not _compteur_pret and q.a2.kind not in (OperandKind.IMM_U, OperandKind.IMM_RAW) \
                and _r2 is not None and _r2 not in ("A", "WA") \
                and rr != "WA" and _fam(_r2) == _fam(rr) \
                and self.reg(q.a1) != rr \
                and not _genv("V2_NO_COMPTEUR_AVANT"):
            _compteur_pret = True
            _b1 = q.a1.base if q.a1.kind == OperandKind.DEREF else None
            _base_wa = (_b1 is not None and _b1.kind in (OperandKind.TEMP, OperandKind.LOCAL)
                        and (self._ptr_reg.get(_b1.raw) == "XWA"
                             or self.reg(_b1) in ("WA", "XWA"))
                        and self._vivant_apres(q, _b1.raw) is False
                        and not self._coupe("V2_NO_COMPTEUR_AVANT_BASE_WA"))
            if (self.reg(q.a1) in ("A", "WA", "XWA") or _base_wa) \
                    and not self._coupe("V2_NO_COMPTEUR_AVANT_VALEUR_WA"):
                self._emit(f"push{TAB}{self._XLOW16[_fam(_r2)]}")
                self._arg_depth += 2
                _pop_compte = True
            elif (self._type_size(self._op_type(q.a2)) or 2) == 1:
                self._load_src_into("A", q.a2)
            else:
                self._load_src_into("WA", q.a2)
        _a1x = self._ptr_reg.get(q.a1.raw) \
            if q.a1.kind in (OperandKind.TEMP, OperandKind.LOCAL) else None
        _hors_chaine = (_a1x in self._XLOW16 and load_target in self._XLOW16
                        and _a1x != load_target
                        and not self._coupe("V2_NO_DECALAGE_VALEUR_CHAINE"))
        if self.reg(q.a1) != rr or _hors_chaine or _pop_compte:
            self._load_src_into(load_target, q.a1)
        if _pop_compte:
            self._emit(f"pop{TAB}WA")
            self._arg_depth -= 2
        if q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW):
            self._emit_shift_imm(mnem, q.a2.index or 0, load_target)
            self._flags_reg = None
            return
        if not _compteur_pret and rr != "WA"                 and self.reg(q.a2) not in ("A", "WA"):
            a2_sz = self._type_size(self._op_type(q.a2)) or 2
            if a2_sz == 1:
                self._load_src_into("A", q.a2)
            else:
                self._load_src_into("WA", q.a2)
        _lbl_fin = self._next_synth_label()
        _rx = rr in self._XLOW16 and not self._coupe("V2_NO_DECALAGE16_FORME_X")
        if self._type_size(self._op_type(q.re)) == 4 and (rr in self._X_OF or _rx):
            _x = rr if _rx else self._X_OF[rr]
            _lbl16 = self._next_synth_label()
            self._emit(f"bit{TAB}0x4,A")
            self._emit(f"j{TAB}z,L{_lbl16}")
            self._used_labels.add(_lbl16)
            self._emit(f"{mnem}{TAB}0x0,{_x}")
            self.out.append(f"L{_lbl16}:  ;1 ")
            self._used_labels.add(_lbl16)
        self._emit(f"and{TAB}A,0xf")
        shift_target = rr
        if self._is_byte(q.re) and rr in self._BYTE_REG and _octet_ok:
            shift_target = self._BYTE_REG[rr]
        elif (self._type_size(self._op_type(q.re)) == 4) and rr in self._X_OF:
            shift_target = self._X_OF[rr]
        lbl = _lbl_fin
        no_epi = not self.alloc.callee_saved_used and not self.fn.is_interrupt
        _ret_z_ok = True
        if not self._coupe("V2_NO_RET_Z_REGISTRE_RETOUR"):
            _rq = self._quad_retour_de(q)
            _ret_z_ok = (_rq is not None
                         and self._banque_r16(shift_target) == "HL"
                         and (self._type_size(self._op_type(q.re)) or 2)
                         == (self._type_size(self._op_type(_rq.re)) or 2))
        if no_epi and self._shift_result_returned(q) and _relais_wa is None and _ret_z_ok:
            self._emit("ret\tz")
        else:
            self._emit(f"j{TAB}z,L{lbl}")
            self._used_labels.add(lbl)
        self._emit(f"{mnem}{TAB}A,{shift_target}")
        self.out.append(f"L{lbl}:  ;1 ")
        self._used_labels.add(lbl)
        if _relais_wa is not None:
            if shift_target in self._XLOW16:
                _dst = "XWA"
            elif shift_target in ("A", "W", "B", "C", "D", "E", "H", "L",
                                  "IXL", "IYL", "IZL"):
                _dst = "A"
            else:
                _dst = "WA"
            self._emit(f"ld{TAB}{_dst},{shift_target}")
            shift_target = _dst
        if shift_target in self._XLOW16 and q.re is not None \
                and q.re.kind == OperandKind.TEMP \
                and not self._coupe("V2_NO_A2_U32_PROUVE_COPIE"):
            self._noter_tenu(shift_target, q.re.raw)
            _b_sh = self._banque_r16(self._XLOW16[shift_target])
            _copie_ailleurs = any(
                isinstance(it, Quad) and it.op == "=" and it.a2 is not None
                and it.a2.raw == q.re.raw and it.a1 is not None
                and it.a1.kind == OperandKind.TEMP
                and self._banque_r16(self.reg(it.a1) or "") not in (None, _b_sh)
                for bb in self.cfg.blocks for it in bb.items)
            if self._ptr_reg.get(q.re.raw) in (None, shift_target) \
                    and not _copie_ailleurs \
                    and self._X_OF.get(self.reg(q.re) or "") == shift_target:
                self._ptr_reg[q.re.raw] = shift_target
                self._loaded_base[shift_target] = q.re.raw
        self._flags_reg = None

    def _quad_retour_de(self, q: Quad):
        body = self.fn.body
        idx = next((i for i, it in enumerate(body) if it is q), None)
        if idx is None or q.re is None:
            return None
        for it in body[idx + 1:]:
            if isinstance(it, Label):
                continue
            if isinstance(it, Quad) and it.op == "=" and it.a1 is not None \
                    and it.a1.kind == OperandKind.RETREG and it.a2 is not None \
                    and it.a2.raw == q.re.raw:
                return it
            return None
        return None

    def _shift_result_returned(self, q: Quad) -> bool:
        body = self.fn.body
        idx = next((i for i, it in enumerate(body) if it is q), None)
        if idx is None:
            return False
        for it in body[idx + 1:]:
            if isinstance(it, Label):
                continue
            return (isinstance(it, Quad) and it.op == "="
                    and it.a1.kind == OperandKind.RETREG
                    and it.a2.kind in (OperandKind.TEMP, OperandKind.LOCAL)
                    and it.a2.raw == q.re.raw)
        return False

    def _next_synth_label(self) -> int:
        n = getattr(self.mod, "_synth_label_n", 50000)
        self.mod._synth_label_n = n + 1
        return n

    _MIROIR_CMP = {"<": ">", ">": "<", "<=": ">=", ">=": "<=",
                   "==": "==", "!=": "!="}

    def _x_libre_sur_vie(self, q: Quad, exclus: set):
        pos = self._pos_of_item.get(id(q))
        iv = self.fl.intervals.get(q.re.raw) if q.re is not None else None
        if pos is None or iv is None:
            return None
        lies = {o.raw for o in (q.a1, q.a2, q.re) if o is not None}
        for x, lo in (("XDE", "DE"), ("XHL", "HL"), ("XBC", "BC"),
                      ("XIX", "IX"), ("XIY", "IY"), ("XIZ", "IZ")):
            if lo in exclus or lo in (iv.forbidden or ()):
                continue
            if iv.crosses_call and lo in ("DE", "HL", "BC"):
                continue
            occupe = False
            for v, r in list(self.alloc.mapping.items()) \
                    + list(self._ptr_reg.items()):
                if v in lies or r is None or self._banque_r16(r) != lo:
                    continue
                jv = self.fl.intervals.get(v)
                if jv is None or (jv.start <= iv.end and pos <= jv.end):
                    occupe = True
                    break
            if not occupe:
                return x
        return None

    def _r16_habite_reel(self, r16: str, q: Quad) -> bool:
        if self._coupe("V2_NO_HABITE_REEL"):
            return self._r16_habite(r16, q)
        pos = self._pos_of_item.get(id(q))
        if pos is None:
            return False
        banc = self._banque_r16(r16)
        lies = {o.raw for o in (q.a1, q.a2, getattr(q, "re", None)) if o is not None}
        if banc in self._bancs_params_hoistes():
            _p = {"WA": self._a_param, "BC": self._c_param, "DE": self._e_param}[banc]
            if _p not in lies:
                return True
        occupants = []
        for v, r in self.alloc.mapping.items():
            _x = self._ptr_reg.get(v)
            if _x is not None and r is not None \
                    and self._banque_r16(_x) != self._banque_r16(r):
                continue
            occupants.append((v, r))
        occupants += list(self._ptr_reg.items())
        for v, br in getattr(self, "_indexed_addr", {}).items():
            for r in br:
                occupants.append((v, r))
        for v, r in occupants:
            if v in lies or r is None or self._banque_r16(r) != banc:
                continue
            iv = self.fl.intervals.get(v)
            if iv is not None and iv.start <= pos <= iv.end:
                return True
        return False

    def _operande_survit(self, r16: str, q: Quad) -> bool:
        if self._coupe("V2_NO_ABRI_OPERANDE_AIDE32"):
            return False
        pos = self._pos_of_item.get(id(q))
        if pos is None:
            return False
        banc = self._banque_r16(r16)
        for o in (q.a1, q.a2):
            if o is None or o.kind not in (OperandKind.TEMP, OperandKind.LOCAL,
                                           OperandKind.PARAM):
                continue
            r = self._ptr_reg.get(o.raw) or self.alloc.mapping.get(o.raw)
            if r is None or self._banque_r16(self._XLOWS.get(r, r)) != banc:
                continue
            iv = self.fl.intervals.get(o.raw)
            if iv is not None and iv.end > pos:
                return True
        return False

    def _x_cp32(self, addr: str, evite: tuple, q):
        ordre = ("XWA", "XDE", "XBC", "XHL")
        ancien = next((c for c in ordre if c not in addr and c not in evite), "XWA")
        if q is None or self._coupe("V2_NO_CP_DEREF32_HORS_HABITE"):
            return ancien, False
        libre = next((c for c in ordre if c not in addr and c not in evite
                      and not self._r16_habite(self._XLOW16[c], q)), None)
        if libre is not None:
            return libre, False
        return ancien, self._r16_habite(self._XLOW16[ancien], q)

    def _resident_alloc(self, r16: str, q: Quad) -> bool:
        pos = self._pos_of_item.get(id(q))
        if pos is None:
            return False
        banc = self._banque_r16(r16)
        lies = {o.raw for o in (q.a1, q.a2, getattr(q, "re", None)) if o is not None}
        for v, r in self.alloc.mapping.items():
            if v in lies or r is None or self._banque_r16(r) != banc:
                continue
            _x = self._ptr_reg.get(v)
            if _x is not None and self._banque_r16(_x) != banc:
                continue
            iv = self.fl.intervals.get(v)
            if iv is not None and iv.start < pos < iv.end:
                return True
        return False

    def _banc_libre_sur(self, x: str, debut: int, fin: int, garde) -> bool:
        banc = self._banque_r16(self._XLOW16.get(x, x))
        if banc in self._bancs_params_hoistes():
            return False
        for v, r in list(self.alloc.mapping.items()) + list(self._ptr_reg.items()):
            if v in garde or r is None:
                continue
            if v in self.alloc.mapping and r == self.alloc.mapping.get(v):
                _x = self._ptr_reg.get(v)
                if _x is not None and self._banque_r16(self._XLOW16.get(_x, _x)) != banc:
                    continue
            if self._banque_r16(self._XLOW16.get(r, r)) != banc:
                continue
            iv = self.fl.intervals.get(v)
            if iv is not None and iv.end > debut and iv.start <= fin:
                return False
        return True

    def _chaine_vivante_dans(self, x: str, q: Quad) -> bool:
        pos = self._pos_of_item.get(id(q))
        if pos is None:
            return False
        lies = {o.raw for o in (q.a1, q.a2, getattr(q, "re", None)) if o is not None}
        for t, xr in self._ptr_reg.items():
            if xr != x or t in lies:
                continue
            iv = self.fl.intervals.get(t)
            if iv is not None and iv.start < pos < iv.end \
                    and self._loaded_base.get(x) == t:
                return True
        return False

    def _xreg_libre_chaine(self, xreg: str, q: Quad):
        return next((x for x in ("XDE", "XBC", "XHL", "XWA", "XIY", "XIZ", "XIX")
                     if x != xreg
                     and not self._chaine_vivante_dans(x, q)
                     and not self._resident_alloc(self._XLOW16[x], q)
                     and not self._r16_habite(self._XLOW16[x], q)
                     and (self._XLOW16[x] not in ("IX", "IY", "IZ")
                          or self._ixyz_libre(self._XLOW16[x]))), None)

    def _r16_habite(self, r16: str, q: Quad) -> bool:
        pos = self._pos_of_item.get(id(q))
        if pos is None:
            return False
        banc = self._banque_r16(r16)
        lies = {o.raw for o in (q.a1, q.a2, getattr(q, "re", None))
                if o is not None}
        if banc in self._bancs_params_hoistes():
            _p = {"WA": self._a_param, "BC": self._c_param, "DE": self._e_param}[banc]
            if _p not in lies:
                return True
        occupants = list(self.alloc.mapping.items()) + list(self._ptr_reg.items())
        if not _genv("V2_NO_HABITE_CHAINE_INDEXEE"):
            for v, br in getattr(self, "_indexed_addr", {}).items():
                for r in br:
                    occupants.append((v, r))
        for v, r in occupants:
            if v in lies or r is None or self._banque_r16(r) != banc:
                continue
            iv = self.fl.intervals.get(v)
            if iv is not None and iv.start <= pos <= iv.end:
                return True
        return False

    def _abriter_base_vivante(self, xreg: str, q) -> None:
        _tenu = self._loaded_base.get(xreg)
        _mien = q.re.raw if q.re is not None else None
        if _tenu is not None and _tenu != _mien \
                and self._ptr_reg.get(_tenu) == xreg \
                and self._loaded_base.get(xreg) == _tenu \
                and not self._coupe("V2_NO_ABRI_BASE_VIVANTE"):
            _pq = self._pos_of_item.get(id(q))
            _ivt = self.fl.intervals.get(_tenu)
            _autre = _mien is None or (
                self._racine_ptr(_tenu) != self._racine_ptr(_mien))
            if _pq is not None and _ivt is not None and _ivt.end > _pq \
                    and _autre:
                _lib = next((x for x in ("XDE", "XBC", "XHL", "XWA",
                                         "XIY", "XIZ", "XIX")
                             if x != xreg
                             and x not in self._loaded_base
                             and not self._r16_habite(self._XLOW16[x], q)
                             and self._x_libre_sur_la_vie(x, _tenu)
                             and (self._XLOW16[x] not in ("IX", "IY", "IZ")
                                  or self.fn.is_interrupt
                                  or self._XLOW16[x]
                                  in self.alloc.callee_saved_used)),
                            None)
                _off = self._spill_off.get(_tenu)
                if _lib is not None:
                    self._emit(f"ld{TAB}{_lib},{xreg}")
                    self._ptr_reg[_tenu] = _lib
                    self._loaded_base[_lib] = _tenu
                elif _off is not None and _tenu not in getattr(
                        self, "_frame_temp_off", {}):
                    self._emit(f"ld{TAB}(XSP+0x"
                               f"{_off + self._arg_depth:x}),{xreg}")
                    self._ptr_reg.pop(_tenu, None)
                else:
                    _fin = self._fin_occupation_x(xreg, _tenu, _pq, _ivt.end)
                    if _fin is None or getattr(self, "_precopie_en_pile", None) \
                            or not self._trajet_sans_lecture(_tenu, q, _fin):
                        if not getattr(self, "_gc_flag", False):
                            raise SelectError(
                                f"base vivante {_tenu} écrasée par {q!r} (aucun abri)")
                    else:
                        self._emit(f"push{TAB}{xreg}")
                        self._arg_depth += 4
                        self._precopie_en_pile = (_tenu, xreg, _fin, _mien)

    def _fin_occupation_x(self, xr: str, v0: str, pos: int, fin_v0: int):
        banc = self._banque_r16(self._XLOWS.get(xr, xr))
        fin = pos
        for v, r in list(self.alloc.mapping.items()) + list(self._ptr_reg.items()):
            if v == v0 or r is None or self._banque_r16(self._XLOWS.get(r, r)) != banc:
                continue
            jv = self.fl.intervals.get(v)
            if jv is None or jv.end <= pos or jv.start >= fin_v0:
                continue
            fin = max(fin, jv.end)
        return fin if fin < fin_v0 else None

    def _trajet_sans_lecture(self, v0: str, q: Quad, fin: int) -> bool:
        pq = self._pos_of_item.get(id(q))
        for bb in self.cfg.blocks:
            if not any(it is q for it in bb.items):
                continue
            vu = False
            for it in bb.items:
                if it is q:
                    vu = True
                    continue
                if not vu:
                    continue
                p = self._pos_of_item.get(id(it))
                if p is None or p > fin:
                    continue
                for o in (getattr(it, "a1", None), getattr(it, "a2", None),
                          getattr(it, "re", None)):
                    if o is None:
                        continue
                    if getattr(o, "raw", None) == v0:
                        return False
                    b = getattr(o, "base", None)
                    if b is not None and getattr(b, "raw", None) == v0:
                        return False
            return any(self._pos_of_item.get(id(it)) == fin for it in bb.items) \
                and pq is not None and pq < fin
        return False

    def _x_libre_sur_la_vie(self, xr: str, v0: str) -> bool:
        _iv = self.fl.intervals.get(v0)
        if _iv is None:
            return False
        banc = self._banque_r16(self._XLOWS.get(xr, xr))
        for v, r in list(self.alloc.mapping.items()) + list(self._ptr_reg.items()):
            if v == v0 or r is None:
                continue
            if self._banque_r16(self._XLOWS.get(r, r)) != banc:
                continue
            jv = self.fl.intervals.get(v)
            if jv is not None and jv.start < _iv.end and _iv.start < jv.end:
                return False
        return True

    def _relais_decalage_wa(self, q: Quad):
        if self._coupe("V2_NO_DECALAGE_RELAIS_WA") \
                or getattr(self, "_abri_xwa_actif", False) \
                or q.re is None or q.re.kind != OperandKind.TEMP:
            return None
        _b2 = self._banque_r16(self.reg(q.a2) or "") if q.a2 is not None else None
        _xc = self._x_prouve(q.a2) if q.a2 is not None else None
        _bancs_compte = {_b2, self._banque_r16(self._XLOW16.get(_xc, "")) if _xc else None}
        _adr = set()
        if q.a1 is not None and q.a1.kind == OperandKind.DEREF and q.a1.base is not None:
            _adr = {self._banque_r16(r) for r in (
                self.reg(q.a1.base), self._ptr_reg.get(q.a1.base.raw)) if r}
        _b1 = None
        if q.a1 is not None and q.a1.kind in (OperandKind.TEMP, OperandKind.LOCAL,
                                              OperandKind.PARAM):
            _b1 = {self._banque_r16(r) for r in (
                self.reg(q.a1), self._ptr_reg.get(q.a1.raw)) if r}
            if self._vivant_apres(q, q.a1.raw) is not False:
                _adr |= _b1
        _cands = ("HL", "DE", "BC")
        if not self._coupe("V2_NO_DECALAGE_RELAIS_INDEX"):
            _cands += tuple(w for w in ("IZ", "IX", "IY") if self._ixyz_libre(w))
        for w in _cands:
            b = self._banque_r16(w)
            if b in _bancs_compte or b in _adr or self._r16_habite(w, q):
                continue
            return w
        return None

    def _resultat_hors_chaine(self, q: Quad, rr, force: bool = False,
                              wa_ok: bool = False):
        if force:
            if q.re is None or q.re.kind != OperandKind.TEMP \
                    or q.re.raw not in self.fl.intervals:
                raise SelectError(f"décalage variable, résultat en WA: {q!r}")
        elif rr not in (("BC", "DE", "HL", "WA") if wa_ok else ("BC", "DE", "HL")) \
                or q.re is None \
                or q.re.kind != OperandKind.TEMP or not self._r16_habite(rr, q):
            return rr
        _iv = self.fl.intervals.get(q.re.raw)
        if _iv is None:
            return rr
        _r2 = self.reg(q.a2) if q.a2 is not None else None
        _r2b = self._banque_r16(_r2) if _r2 else None
        _a1_wa = (q.a1 is not None
                  and self._banque_r16(self.reg(q.a1) or "") == self._banque_r16("WA")
                  and not self._coupe("V2_NO_BANC_COMPTE_VALEUR_WA"))
        if force and _r2b and q.a2.kind == OperandKind.TEMP and not _a1_wa \
                and not self._coupe("V2_NO_HORS_WA_BANC_COMPTE"):
            _iv2 = self.fl.intervals.get(q.a2.raw)
            if _iv2 is not None and _iv2.end <= _iv.start:
                _r2b = None

        _detours = [] if self._coupe("V2_NO_HORS_CHAINE_VOIT_DETOURS") \
            else list(self._temp_override.items())

        def _libre(w):
            banc = self._banque_r16(w)
            if banc == _r2b:
                return False
            for v, r in list(self.alloc.mapping.items()) \
                    + list(self._ptr_reg.items()) + _detours:
                if v == q.re.raw or r is None or self._banque_r16(r) != banc:
                    continue
                jv = self.fl.intervals.get(v)
                _fin = _iv.end + (1 if wa_ok and not self._coupe(
                    "V2_NO_OCTET_HORS_CHAINE_STRICT") else 0)
                if jv is not None and jv.start < _fin and _iv.start < jv.end:
                    return False
            return True
        _w = next((w for w in ("HL", "DE", "BC") if w != rr and _libre(w)), None)
        if _w is None:
            if force:
                raise SelectError(f"décalage variable, résultat en WA: {q!r}")
            return rr
        self._temp_override[q.re.raw] = _w
        return _w

    def _emit_compare_branch(self, cmp_q: Quad, br: Branch) -> None:
        _pop_cp = None
        a1 = cmp_q.a1
        a2 = cmp_q.a2
        if (_genv("V2_MIROIR") == "1"
                and cmp_q.op in self._MIROIR_CMP
                and self.reg(a1) is None and a1.raw in self._spill_off
                and self.reg(a2) is not None
                and self._is_byte(a1) == self._is_byte(a2)
                and self._type_size(self._op_type(a1))
                == self._type_size(self._op_type(a2))
                and a2.kind in (OperandKind.TEMP, OperandKind.LOCAL,
                                OperandKind.PARAM)):
            cmp_q = Quad(self._MIROIR_CMP[cmp_q.op], a2, a1,
                         cmp_q.re, cmp_q.line)
            a1, a2 = cmp_q.a1, cmp_q.a2
        _IMM = (OperandKind.IMM_U, OperandKind.IMM_RAW, OperandKind.IMM_LU)
        if (a1.kind in _IMM and a2.kind in _IMM and cmp_q.op in ("==", "!=")
                and self._cur_invert_to is None):
            v1, v2 = a1.index & 0xFFFFFFFF, a2.index & 0xFFFFFFFF
            res = (v1 == v2) if cmp_q.op == "==" else (v1 != v2)
            taken = res if br.kind == "true" else (not res)
            if taken and not self._coupe("V2_NO_CMP_CONSTANT_JMP"):
                self._emit_item(Branch("jmp", None, br.target))
            elif taken:
                self._emit(f"j{TAB}L{br.target}")
                self._used_labels.add(br.target)
            self._flags_reg = None
            return
        mem = None
        a1_reg = self.reg(a1)
        if a1_reg is None and a1.kind == OperandKind.PARAM:
            off = self.param_off.get(a1.index, 4) + self._arg_depth
            mem = f"(XSP+0x{off:x})"
        elif a1_reg is None and a1.kind == OperandKind.SYMBOL and a1.name:
            mem = f"({a1.name})"
        elif a1_reg is None and a1.raw in self._spill_off:
            off = self._spill_off[a1.raw] + self._arg_depth
            mem = f"(XSP+0x{off:x})"
        signed = self._cmp_signed(cmp_q)
        true_map = _CMP_TRUE_JUMP_S if signed else _CMP_TRUE_JUMP
        false_map = _CMP_FALSE_JUMP_S if signed else _CMP_FALSE_JUMP
        if self._cur_invert_to is not None:
            condmap = true_map if br.kind == "false" else false_map
            target = self._cur_invert_to
        else:
            condmap = false_map if br.kind == "false" else true_map
            target = br.target
        cmp_op = cmp_q.op
        if a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW) \
                and (a2.index & 0xFFFFFFFF) == 0 and not self._cmp_signed(cmp_q):
            cmp_op = {">": "!=", "<=": "=="}.get(cmp_op, cmp_op)
        jc = condmap[cmp_op]
        if a1.kind == OperandKind.DEREF or a2.kind == OperandKind.DEREF:
            self._emit_cp_deref(a1, a2, cmp_q)
            self._emit_branch_tail(jc, target, cmp_q, br, true_map, false_map)
            return
        if cmp_q.op in ("==", "!=") \
                and self._type_size(self._op_type(a1)) == 4 \
                and a2.kind in (OperandKind.IMM_U, OperandKind.IMM_LU,
                                OperandKind.IMM_RAW) \
                and (a2.index & 0xFFFFFFFF) == 0:
            self._emit_or_test_zero(a1, cmp_q)
            self._emit_branch_tail(jc, target, cmp_q, br, true_map, false_map)
            return
        if self._is_u32(a1) or self._type_size(self._op_type(a1)) == 4:
            if self._cp32_a2_dans_xwa(a1, a2, cmp_q):
                self._emit_branch_tail(jc, target, cmp_q, br, true_map, false_map)
                return
            if not _genv("V2_NO_CP32_EN_PLACE") \
                    and a1.kind in (OperandKind.TEMP, OperandKind.LOCAL) \
                    and a1.raw not in self._spill_off:
                _r1 = self._ptr_reg.get(a1.raw) or self.reg(a1)
                _x1 = _r1 if (_r1 or "").startswith("X") else None
                if _x1 is not None and _x1 != "XWA":
                    if a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW,
                                   OperandKind.IMM_LU, OperandKind.IMM_L):
                        _a2s = f"0x{a2.index & 0xFFFFFFFF:x}"
                    else:
                        _r2 = (self._ptr_reg.get(a2.raw) or self.reg(a2)) \
                            if a2.kind in (OperandKind.TEMP, OperandKind.LOCAL) \
                            and a2.raw not in self._spill_off else None
                        _a2s = _r2 if (_r2 or "").startswith("X") else None
                    if _a2s is not None:
                        self._emit(f"cp{TAB}{_x1},{_a2s}")
                        self._emit_branch_tail(jc, target, cmp_q, br,
                                               true_map, false_map)
                        return
            self._load_u32_into("XWA", a1)
            if a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW,
                           OperandKind.IMM_LU, OperandKind.IMM_L):
                a2s = f"0x{a2.index & 0xFFFFFFFF:x}"
            else:
                a2s = self._mem_or_reg(a2, False)
                if a2.kind in (OperandKind.TEMP, OperandKind.LOCAL) \
                        and not self._coupe("V2_NO_CP32_BRANCHE_A2_CHAINE"):
                    _xa2 = self._x_prouve(a2)
                    if _xa2 and _xa2 != a2s and _xa2 != "XWA":
                        a2s = _xa2
                if a2s in ("WA", "BC", "DE", "HL", "IX", "IY", "IZ"):
                    _xs, _abri = "XBC", None
                    if not self._coupe("V2_NO_CP32_ELARGI_LIBRE") \
                            and self._r16_habite("BC", cmp_q):
                        _xs = next((x for x in ("XDE", "XHL", "XIX", "XIY", "XIZ")
                                    if self._XLOWS[x] != a2s
                                    and not self._r16_habite(self._XLOWS[x], cmp_q)
                                    and (x not in ("XIX", "XIY", "XIZ")
                                         or self._ixyz_libre(self._XLOWS[x]))),
                                   None)
                        if _xs is None:
                            _xs = _abri = "XBC"
                            self._emit(f"push{TAB}XBC")
                            self._arg_depth += 4
                    self._load_u32_into(_xs, a2)
                    a2s = _xs
                    if _abri is not None:
                        self._emit(f"cp{TAB}XWA,{a2s}")
                        self._arg_depth -= 4
                        self._emit(f"pop{TAB}XBC")
                        self._emit_branch_tail(jc, target, cmp_q, br, true_map, false_map)
                        return
            self._emit(f"cp{TAB}XWA,{a2s}")
            self._emit_branch_tail(jc, target, cmp_q, br, true_map, false_map)
            return
        if cmp_q.op in ("==", "!="):
            lhs_mask = self._masked_compare_chain(a1)
            rhs_mask = self._masked_compare_chain(a2)
            if lhs_mask is not None and rhs_mask is not None \
                    and lhs_mask["mask"] == rhs_mask["mask"]:
                mask = lhs_mask["mask"]
                self._load_src_into("WA", rhs_mask["src"])
                self._emit(f"ld{TAB}BC,WA")
                self._emit(f"and{TAB}BC,0x{mask:x}")
                self._load_src_into("WA", lhs_mask["src"])
                self._emit(f"and{TAB}WA,0x{mask:x}")
                self._emit(f"cp{TAB}WA,BC")
                self._emit_branch_tail(jc, target, cmp_q, br, true_map, false_map)
                return
        _dern = self.out[-1].split(TAB)[1] if self.out \
            and len(self.out[-1].split(TAB)) > 1 else ""
        _logique_signe = (cmp_q.op in ("<", "<=", ">", ">=")
                          and _dern.rstrip("bw") in ("and", "or", "xor")
                          and not self._coupe("V2_NO_DRAPEAUX_LOGIQUE_SIGNE"))
        if (cmp_q.op in ("==", "!=", "<", "<=", ">", ">=")
                and a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW)
                and (a2.index & 0xFFFF) == 0
                and a1_reg is not None and a1_reg == self._flags_reg
                and not _logique_signe):
            self._emit_branch_tail(jc, target, cmp_q, br, true_map, false_map)
            return
        if mem is not None and a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW):
            if self._is_byte(a1):
                self._emit(f"cpb{TAB}{mem},0x{a2.index & 0xFF:x}")
            else:
                self._emit(f"cpw{TAB}{mem},0x{a2.index & 0xFFFF:x}")
        else:
            a1_mem_form = None
            r = self.reg(a1)
            if r is None and a1.raw in self._spill_off:
                byte = self._is_byte(a1)
                w = self._safe_scratch(evite=(), q=cmp_q, resultat_ok=False)
                r = self._BYTE_REG.get(w, w) if byte else w
                off = self._spill_off[a1.raw] + self._arg_depth
                _r2 = self.reg(a2)
                _octet_ok = not byte or (
                    not _genv("V2_NO_CP_MEM_OCTET")
                    and (_r2 in self._BYTE_REG
                         or _r2 in self._BYTE_REG.values()))
                if (_octet_ok and _r2 is not None
                        and self._banque_r16(_r2) is not None
                        and self._banque_r16(_r2) == self._banque_r16(r)):
                    a1_mem_form = f"(XSP+0x{off:x})"
                else:
                    if not _genv("V2_NO_CP_SCRATCH_ABRITE") \
                            and self._r16_habite(w, cmp_q):
                        self._emit(f"push{TAB}{w}")
                        self._arg_depth += 2
                        _pop_cp = w
                        off = self._spill_off[a1.raw] + self._arg_depth
                    self._emit(f"ld{TAB}{r},(XSP+0x{off:x})")
            if r is None and a1.kind in (OperandKind.SYMBOL, OperandKind.PARAM):
                byte = self._is_byte(a1)
                load_r = "A" if byte else "WA"
                a2_reg = self.reg(a2)
                if a2_reg in ("WA", "A", "W", "XWA", "QWA"):
                    w = self._safe_scratch(evite=(a2_reg,), q=cmp_q)
                    load_r = self._BYTE_REG.get(w, w) if byte else w
                elif not self._coupe("V2_NO_CP_PARAM_SCRATCH") \
                        and self._r16_habite("WA", cmp_q):
                    _b2 = self._banque_r16(a2_reg) if a2_reg else None
                    _w = next((x for x in ("BC", "DE", "HL")
                               if x != _b2 and not self._r16_habite(x, cmp_q)),
                              None)
                    if _w is not None:
                        load_r = self._BYTE_REG[_w] if byte else _w
                    else:
                        self._emit(f"push{TAB}WA")
                        self._arg_depth += 2
                        _pop_cp = "WA"
                if a1.kind == OperandKind.PARAM:
                    off = self.param_off.get(a1.index, 4) + self._arg_depth
                    self._emit(f"ld{TAB}{load_r},(XSP+0x{off:x})")
                else:
                    self._emit(f"ld{TAB}{load_r},({a1.name})")
                r = load_r
            if r is None:
                raise SelectError(f"compare a1 non géré: {a1.raw}")
            byte_a1 = self._is_byte(a1) and r in self._BYTE_REG
            _r16_br = r
            _hp_br = None
            if byte_a1 and a1_mem_form is None \
                    and a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW,
                                    OperandKind.IMM_L, OperandKind.IMM_LU) \
                    and r in ("WA", "BC", "DE", "HL") \
                    and not self._coupe("V2_NO_CMP_BRANCHE_OCTET_HORS_PLAGE"):
                _vf = a2.index & 0xFFFFFFFF
                _wide = a2.kind in (OperandKind.IMM_L, OperandKind.IMM_LU)
                _sv = (_vf - 0x100000000 if _vf >= 0x80000000 else _vf) if _wide \
                    else ((_vf & 0xFFFF) - 0x10000 if (_vf & 0xFFFF) >= 0x8000
                          else (_vf & 0xFFFF))
                _s1 = self._op_type(a1) in _SIGNED_TYPES
                if not ((-128 <= _sv <= 127) if _s1 else (0 <= _sv <= 255)):
                    _hp_br = (_s1, _sv, _wide and not (-0x8000 <= _sv <= 0xFFFF))
            _hp16 = False
            if _hp_br is None and not byte_a1 and a1_mem_form is None \
                    and a2.kind in (OperandKind.IMM_L, OperandKind.IMM_LU) \
                    and r in ("WA", "BC", "DE", "HL") \
                    and (self._type_size(self._op_type(a1)) or 2) == 2 \
                    and not self._coupe("V2_NO_CMP_BRANCHE_16_IMM32"):
                _vf = a2.index & 0xFFFFFFFF
                _sv = _vf - 0x100000000 if _vf >= 0x80000000 else _vf
                _s1 = self._op_type(a1) in _SIGNED_TYPES
                if not ((-0x8000 <= _sv <= 0x7FFF) if _s1 else (0 <= _sv <= 0xFFFF)):
                    _hp_br = (_s1, _sv, True)
                    _hp16 = True
            if byte_a1 and _hp_br is None:
                r = self._BYTE_REG[r]
            if r == "QIZH" and a2.kind not in (OperandKind.IMM_U,
                                               OperandKind.IMM_RAW):
                self._emit("ld\tA,QIZH")
                r = "A"
            if a1_mem_form is not None:
                _r2m = self.reg(a2)
                if self._is_byte(a1):
                    _r2m = self._BYTE_REG.get(_r2m, _r2m)
                self._emit(f"cp{TAB}{a1_mem_form},{_r2m}")
            elif _hp_br is not None:
                _e = "exts" if _hp_br[0] else "extz"
                if not _hp16:
                    self._emit(f"{_e}{TAB}{_r16_br}")
                if _hp_br[2]:
                    self._emit(f"{_e}{TAB}{self._X_OF[_r16_br]}")
                    self._emit(f"cp{TAB}{self._X_OF[_r16_br]},0x{_hp_br[1] & 0xFFFFFFFF:x}")
                else:
                    self._emit(f"cp{TAB}{_r16_br},0x{_hp_br[1] & 0xFFFF:x}")
            elif a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW):
                mask = 0xFF if byte_a1 else 0xFFFF
                self._emit(f"cp{TAB}{r},0x{a2.index & mask:x}")
            elif a2.kind == OperandKind.PARAM:
                off = self.param_off.get(a2.index, 4) + self._arg_depth
                self._emit(f"cp{TAB}{r},(XSP+0x{off:x})")
            elif a2.kind == OperandKind.SYMBOL and a2.name:
                self._emit(f"cp{TAB}{r},({a2.name})")
            else:
                r2 = self.reg(a2)
                if r2 is None:
                    r2 = self._mem_or_reg(
                        a2, self._is_byte(a1) or r in self._BYTE_REG.values())
                elif (r in self._BYTE_REG.values() or self._is_byte(a1)) \
                        and r2 in self._BYTE_REG:
                    r2 = self._BYTE_REG[r2]
                self._emit(f"cp{TAB}{r},{r2}")
        if _pop_cp is not None:
            self._emit(f"pop{TAB}{_pop_cp}")
            self._arg_depth -= 2
        no_epi = (not self.alloc.callee_saved_used and not self.fn.is_interrupt
                  and not self._frame_size)
        if self._garde_absorbee(cmp_q, true_map, false_map, no_epi):
            return
        if no_epi and getattr(self, "_cur_guard_ret_taken", False):
            self._emit(f"ret{TAB}{jc}")
            return
        if no_epi and self._cur_invert_to is None:
            rv = self._resolve_return_vreg(br.target)
            if (rv is not None and rv.kind in (OperandKind.TEMP,
                                               OperandKind.LOCAL,
                                               OperandKind.PARAM)
                    and self.reg(rv) in ("HL", "L")):
                self._emit(f"ret{TAB}{jc}")
                return
            if self._target_is_void_return(br.target):
                self._emit(f"ret{TAB}{jc}")
                if self._target_is_final_return(br.target):
                    self._used_labels.add(br.target)
                return
        self._cond_jump(jc, target)

    def _cond_jump(self, jc: str, target: int) -> None:
        handler = self._tailcall_case.get(target)
        if handler is not None:
            self._emit(f"j{TAB}{jc},{handler}")
        else:
            target = self._exit_redirect.get(target, target)
            self._emit(f"j{TAB}{jc},L{target}")
            self._used_labels.add(target)

    def _garde_absorbee(self, cmp_q, true_map, false_map, no_epi) -> bool:
        if self._cur_guard_ret is not None and (no_epi
                                                 or self._exit_label is not None):
            gcmp_op = cmp_q.op
            if cmp_q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW) \
                    and (cmp_q.a2.index & 0xFFFFFFFF) == 0 \
                    and not self._cmp_signed(cmp_q):
                gcmp_op = {">": "!=", "<=": "=="}.get(gcmp_op, gcmp_op)
            gcond = (true_map if self._cur_guard_ret == "false"
                     else false_map)[gcmp_op]
            if no_epi:
                self._emit(f"ret{TAB}{gcond}")
            else:
                self._emit(f"j{TAB}{gcond},L{self._exit_label}")
                self._used_labels.add(self._exit_label)
            return True
        if self._cur_guard_ret is not None:
            gcmp_op = cmp_q.op
            if cmp_q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW) \
                    and (cmp_q.a2.index & 0xFFFFFFFF) == 0 \
                    and not self._cmp_signed(cmp_q):
                gcmp_op = {">": "!=", "<=": "=="}.get(gcmp_op, gcmp_op)
            ginv = (false_map if self._cur_guard_ret == "false"
                    else true_map)[gcmp_op]
            l_skip = self._next_synth_label()
            self._emit(f"j{TAB}{ginv},L{l_skip}")
            self._epilogue_and_ret()
            self.out.append(f"L{l_skip}:  ;1 ")
            self._used_labels.add(l_skip)
            return True
        return False

    def _emit_branch_tail(self, jc, target, cmp_q, br, true_map, false_map):
        no_epi = (not self.alloc.callee_saved_used and not self.fn.is_interrupt
                  and not self._frame_size)
        if not no_epi and self._cur_guard_ret is not None                 and not self._coupe("V2_NO_GARDE_ABSORBEE_QUEUE")                 and self._garde_absorbee(cmp_q, true_map, false_map, no_epi):
            return
        if no_epi and self._cur_guard_ret is not None:
            gcmp_op = cmp_q.op
            if cmp_q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW) \
                    and (cmp_q.a2.index & 0xFFFFFFFF) == 0 \
                    and not self._cmp_signed(cmp_q):
                gcmp_op = {">": "!=", "<=": "=="}.get(gcmp_op, gcmp_op)
            gcond = (true_map if self._cur_guard_ret == "false"
                     else false_map)[gcmp_op]
            self._emit(f"ret{TAB}{gcond}")
            return
        if no_epi and self._cur_invert_to is None \
                and self._target_is_void_return(br.target):
            self._emit(f"ret{TAB}{jc}")
            if self._target_is_final_return(br.target):
                self._used_labels.add(br.target)
            return
        if no_epi and self._cur_invert_to is None:
            ret_op = self._resolve_return_vreg(br.target)
            if ret_op is not None:
                ret_reg = self.reg(ret_op)
                if ret_reg in ("HL", "L"):
                    self._emit(f"ret{TAB}{jc}")
                    self._used_labels.add(br.target)
                    return
        self._cond_jump(jc, target)

    def _target_is_final_return(self, label: int) -> bool:
        blocks = self.cfg.blocks
        i = next((k for k, b in enumerate(blocks) if b.label == label), None)
        while i is not None and i < len(blocks):
            bb = blocks[i]
            content = [it for it in bb.items
                       if isinstance(it, (Quad, Call, CallArg, Branch))]
            if not content:
                if bb.items and all(isinstance(it, FuncEnd) for it in bb.items):
                    return True
                if bb.falls_through and i + 1 < len(blocks):
                    i += 1
                    continue
                return False
            return False
        return False

    def _target_is_void_return(self, label: int) -> bool:
        blocks = self.cfg.blocks
        seen: set[int] = set()
        i = next((k for k, b in enumerate(blocks) if b.label == label), None)
        while i is not None and i < len(blocks) and i not in seen:
            seen.add(i)
            bb = blocks[i]
            content = [it for it in bb.items
                       if isinstance(it, (Quad, Call, CallArg, Branch))]
            if not content:
                if not bb.items and bb.falls_through and i + 1 < len(blocks):
                    i += 1
                    continue
                if bb.items and all(isinstance(it, FuncEnd) for it in bb.items):
                    return True
                if bb.falls_through and i + 1 < len(blocks):
                    i += 1
                    continue
                return False
            if len(content) == 1 and isinstance(content[0], Branch) \
                    and content[0].kind == "jmp":
                tgt = getattr(self, "_exit_redirect", {}).get(
                    content[0].target, content[0].target)
                i = next((k for k, b in enumerate(blocks) if b.label == tgt),
                         None)
                continue
            return False
        return False

    def _resolve_return_vreg(self, label: int) -> Operand | None:
        blocks = self.cfg.blocks
        i = next((k for k, b in enumerate(blocks) if b.label == label), None)
        if i is None:
            return None
        while i < len(blocks):
            bb = blocks[i]
            content = [it for it in bb.items
                       if isinstance(it, (Quad, Call, CallArg))]
            branches = [it for it in bb.items if isinstance(it, Branch)]
            if not content and not branches:
                if bb.falls_through and i + 1 < len(blocks):
                    i += 1
                    continue
                return None
            if (len(content) == 1 and not branches
                    and isinstance(content[0], Quad)
                    and content[0].op == "="
                    and content[0].a1.kind == OperandKind.RETREG):
                return content[0].a2
            return None
        return None

    def _taille_param_carg(self, it) -> "int | None":
        c = getattr(self, "_cache_param_carg", None)
        if c is None:
            c = {}
            protos = {}
            for _f in getattr(self.mod, "functions", ()) or ():
                protos[_f.name.lstrip("@_")] = _f.params
            attente = []
            for x in self.fn.body:
                if isinstance(x, CallArg):
                    attente.append(x)
                elif isinstance(x, Call):
                    ps = protos.get((x.target or "").lstrip("@_")) if x.target else None
                    if ps is None or len(ps) > len(attente):
                        attente = []
                        continue
                    for k, p in enumerate(ps):
                        c[id(attente[-1 - k])] = self._type_size(p.type_)
                    del attente[len(attente) - len(ps):]
            self._cache_param_carg = c
        return c.get(id(it))

    def _x_pour_arg4(self, q=None) -> str:
        if self._coupe("V2_NO_ARG4_SCRATCH_SUR"):
            return "XWA"
        pos = self._pos_of_item.get(id(q)) if q is not None else None
        ev = {self._XLOWS.get(x, x) for x in self._param_base_reg.values() if x}
        if pos is not None:
            for t, x in self._ptr_reg.items():
                iv = self.fl.intervals.get(t)
                if x and iv is not None and iv.start <= pos <= iv.end:
                    ev.add(self._XLOWS.get(x, x))
        sc = self._safe_scratch(evite=tuple(ev), q=q, resultat_ok=False)
        return self._X_OF.get(sc, "XWA") if sc else "XWA"

    def _emit_call(self, it) -> None:
        if isinstance(it, CallArg):
            a = it.arg
            w = self._type_size(self._op_type(a)) or 2
            _agg = self._carg_aggregate_off(a)
            if _agg is not None:
                n = _agg[1]
                if n <= 8:
                    self._emit(f"dec{TAB}0x{n:x},XSP")
                else:
                    self._emit(f"lda{TAB}XSP,XSP-0x{n:x}")
                src = _agg[0] + n
                self._emit(f"lda{TAB}XIY,XSP+0x{src:x}")
                self._emit(f"ld{TAB}XIX,XSP")
                if n % 2 == 0 and n // 2 <= 2:
                    for _ in range(n // 2):
                        self._emit(f"ldiw{TAB}(XIX+),(XIY+)")
                else:
                    self._emit(f"ld{TAB}BC,0x{n // 2:x}")
                    self._emit(f"ldirw{TAB}(XIX+),(XIY+)")
                for _x in ("XIX", "XIY", "XBC"):
                    self._loaded_base.pop(_x, None)
                self._flags_reg = None
                self._arg_depth += n
                return
            if w < 4 and a.kind in (OperandKind.TEMP, OperandKind.LOCAL, OperandKind.PARAM,
                                    OperandKind.SYMBOL, OperandKind.IMM_U,
                                    OperandKind.IMM_RAW) \
                    and not self._coupe("V2_NO_CARG_ELARGI_PROTO") \
                    and self._taille_param_carg(it) == 4:
                _xa = self._x_pour_arg4(it)
                if a.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW):
                    self._emit(f"ld{TAB}{_xa},0x{(a.index or 0) & 0xFFFFFFFF:x}")
                else:
                    self._load_u32_into(_xa, a)
                self._emit(f"push{TAB}{_xa}")
                self._arg_depth += 4
                self._flags_reg = None
                return
            if a.kind == OperandKind.TEMP \
                    and getattr(self, "_static_addr_temps", {}).get(a.raw):
                sn = self._static_addr_temps[a.raw]
                self._emit(f"pushw{TAB}{sn} >> 16")
                self._emit(f"pushw{TAB}{sn} & 0xffff")
                self._arg_depth += 4
                return
            if a.kind == OperandKind.TEMP and a.raw in self._frame_addr:
                off = self._frame_addr[a.raw] + self._arg_depth
                self._emit(f"lda{TAB}XWA,XSP+0x{off:x}")
                self._emit(f"push{TAB}XWA")
                self._arg_depth += 4
                return
            if a.kind in (OperandKind.IMM_LU, OperandKind.IMM_L):
                _v = self._loaded_base.get("XWA")
                _pos_a = self._pos_of_item.get(id(it))
                _iv_v = self.fl.intervals.get(_v) if _v else None
                _vivant = (_v is not None and _iv_v is not None and _pos_a is not None
                           and _iv_v.end > _pos_a) or any(
                    (x == "XWA" or self._banque_r16(x or "") == "WA")
                    and (iv := self.fl.intervals.get(t)) is not None
                    and _pos_a is not None and iv.start < _pos_a < iv.end
                    for t, x in list(self._ptr_reg.items())
                    + list(self.alloc.mapping.items()))
                if _vivant and not self._coupe("V2_NO_ARG_LONG_SANS_XWA"):
                    _k = a.index & 0xFFFFFFFF
                    self._emit(f"pushw{TAB}0x{_k >> 16:x}")
                    self._emit(f"pushw{TAB}0x{_k & 0xFFFF:x}")
                    self._arg_depth += 4
                    return
                self._emit(f"ld{TAB}XWA,0x{a.index & 0xFFFFFFFF:x}")
                self._emit(f"push{TAB}XWA")
                if not self._coupe("V2_NO_ARG_LONG_SANS_XWA"):
                    self._loaded_base.pop("XWA", None)
                    getattr(self, "_x_tenu", {}).pop("XWA", None)
                self._arg_depth += 4
                return
            if a.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW):
                self._emit(f"pushw{TAB}0x{a.index & 0xFFFF:x}")
                w = 2
            elif a.kind == OperandKind.DEREF and a.base is not None:
                addr = self._deref_addr(a.base)
                dw = self._deref_value_size(a) or w
                _val, _val_x = "WA", "XWA"
                if "XWA" in addr and not self._coupe("V2_NO_ARG_DEREF_HORS_BASE"):
                    _sc = self._safe_scratch(evite=("WA", "XWA"))
                    if _sc and _sc in self._X_OF and _sc in self._BYTE_REG:
                        _val, _val_x = _sc, self._X_OF[_sc]
                if self._operand_is_byte(a):
                    self._emit(f"ld{TAB}{self._BYTE_REG[_val]},{addr}")
                    self._emit(f"extz{TAB}{_val}")
                    self._emit(f"push{TAB}{_val}")
                elif dw >= 4:
                    self._emit(f"ld{TAB}{_val_x},{addr}")
                    self._emit(f"push{TAB}{_val_x}")
                else:
                    self._emit(f"pushw{TAB}{addr}")
                self._arg_depth += 4 if dw >= 4 else 2
                return
            elif self.reg(a) is None and self._operand_is_byte(a) \
                    and a.kind == OperandKind.PARAM:
                off = self.param_off.get(a.index, 4) + self._arg_depth
                self._emit(f"ld{TAB}A,(XSP+0x{off:x})")
                self._emit(f"extz{TAB}WA")
                self._emit(f"push{TAB}WA")
                self._arg_depth += 2
                return
            elif a.kind == OperandKind.TEMP and a.raw in self._ptr_reg:
                xreg = self._ptr_reg[a.raw]
                off = self._ptr_offset.get(a.raw, 0)
                if off:
                    self._emit(f"lda{TAB}XWA,{xreg}+0x{off:x}")
                    self._emit(f"push{TAB}XWA")
                else:
                    self._emit(f"push{TAB}{xreg}")
                self._arg_depth += 4
                return
            else:
                r = self.reg(a)
                if r is not None:
                    if self._operand_is_byte(a) \
                            and (r in self._BYTE_REG.values() or r == "WA"):
                        if r in self._BYTE_REG.values() and r != "A":
                            self._emit(f"ld{TAB}A,{r}")
                        elif r in ("BC", "DE", "HL"):
                            self._emit(f"ld{TAB}A,{self._BYTE_REG[r]}")
                        ext = "exts" if self._signed_op(a) \
                            else "extz"
                        self._emit(f"{ext}{TAB}WA")
                        self._emit(f"push{TAB}WA")
                        w = 2
                    elif w >= 4 and self._is_u32(a) \
                            and a.kind == OperandKind.TEMP \
                            and a.raw not in self._ptr_reg:
                        if r in self._XLOW16 \
                                and not self._coupe("V2_NO_CARG32_FORME_X"):
                            self._emit(f"push{TAB}{r}")
                        elif self._racine_ptr(self._loaded_base.get("XHL")) \
                                == self._racine_ptr(a.raw) \
                                or self._xhl_porte_retour(a.raw):
                            self._emit(f"push{TAB}XHL")
                        elif r in self._X_OF and self._x_ecrit_en_dernier(self._X_OF[r]) \
                                and not self._coupe("V2_NO_CARG32_X_ECRIT"):
                            self._emit(f"push{TAB}{self._X_OF[r]}")
                        else:
                            if r in ("WA", "BC", "DE", "IX", "IY", "IZ"):
                                self._emit(f"ld{TAB}HL,{r}")
                            self._emit(f"{'exts' if self._signed_op(a) else 'extz'}"
                                       f"{TAB}XHL")
                            self._emit(f"push{TAB}XHL")
                    elif w >= 4:
                        if a.kind == OperandKind.PARAM:
                            off = self.param_off.get(a.index, 4) + self._arg_depth
                            _xa = self._x_pour_arg4(it)
                            self._emit(f"ld{TAB}{_xa},(XSP+0x{off:x})")
                            self._emit(f"push{TAB}{_xa}")
                        elif (_xr4 := next((x for x, v in self._loaded_base.items()
                                            if v == a.raw and x in self._XLOW16
                                            and x != self._X_OF.get(r, r)), None)) \
                                and (_t4 := self._x_tenu.get(_xr4)) is not None \
                                and _t4[0] == a.raw \
                                and self._x_ecrit.get(_xr4, 0) == _t4[1] \
                                and not self._coupe("V2_NO_ARG4_SUIT_RELECTURE"):
                            self._emit(f"push{TAB}{_xr4}")
                        elif r in ("WA", "BC", "DE", "HL"):
                            self._emit(f"push{TAB}X{r}")
                        else:
                            self._emit(f"push{TAB}{r}")
                    else:
                        self._emit(f"push{TAB}{r}")
                elif a.kind == OperandKind.PARAM:
                    off = self.param_off.get(a.index, 4) + self._arg_depth
                    if w >= 4:
                        _xa = self._x_pour_arg4(it)
                        self._emit(f"ld{TAB}{_xa},(XSP+0x{off:x})")
                        self._emit(f"push{TAB}{_xa}")
                    else:
                        self._emit(f"pushw{TAB}(XSP+0x{off:x})")
                elif a.kind == OperandKind.SYMBOL and a.name:
                    if w >= 4:
                        _xa = self._x_pour_arg4(it)
                        self._emit(f"ld{TAB}{_xa},({a.name})")
                        self._emit(f"push{TAB}{_xa}")
                    else:
                        self._emit(f"pushw{TAB}({a.name})")
                elif a.raw in self._spill_off:
                    off = self._spill_off[a.raw] + self._arg_depth
                    src = f"(XSP+0x{off:x})"
                    if w >= 4:
                        self._emit(f"ld{TAB}XWA,{src}")
                        self._emit(f"push{TAB}XWA")
                    elif self._operand_is_byte(a):
                        ext = "exts" if self._signed_op(a) else "extz"
                        self._emit(f"ld{TAB}A,{src}")
                        self._emit(f"{ext}{TAB}WA")
                        self._emit(f"push{TAB}WA")
                        w = 2
                    else:
                        self._emit(f"pushw{TAB}{src}")
                else:
                    raise SelectError(f"CARG non géré: {a.raw}")
            self._arg_depth += max(w, 2)
            return
        if isinstance(it, Call):
            target = it.target.lstrip("@")
            if it is self._tail_call:
                if self._pending_arg_cleanup:
                    n = self._pending_arg_cleanup
                    self._pending_arg_cleanup = 0
                    if n <= 8:
                        self._emit(f"inc{TAB}0x{n:x},XSP")
                    else:
                        self._emit(f"lda{TAB}XSP,XSP+0x{n:x}")
                _cal_tc = getattr(it, "callee", None)
                if _cal_tc is not None:
                    self._load_u32_into("XWA", _cal_tc)
                    self._emit(f"j{TAB}XWA")
                    self._loaded_base.pop("XWA", None)
                else:
                    self._emit(f"j{TAB}{target}")
                self._last_was_ret = True
                self._arg_depth = 0
                return
            _cal_op = getattr(it, "callee", None)
            if _cal_op is not None:
                self._load_u32_into("XWA", _cal_op)
                _k = self._numero_appel()
                _asm_off = None
                _fams = self._ixiy_familles(_k, "")
                if self._asm_save_off is not None and _fams:
                    _asm_off = self._asm_save_off + self._arg_depth
                    for _j, _xf in enumerate(("XIX", "XIY")):
                        if _xf in _fams:
                            self._emit(f"ld{TAB}(XSP+0x{_asm_off + (4 * _j if self._zone_rangement == 8 else 0):x}),{_xf}")
                self._emit(f"call{TAB}XWA", f"APPEL{_k}" if _abi_ixiy() else "")
                if _asm_off is not None:
                    for _j, _xf in enumerate(("XIX", "XIY")):
                        if _xf in _fams:
                            self._emit(f"ld{TAB}{_xf},(XSP+0x{_asm_off + (4 * _j if self._zone_rangement == 8 else 0):x})")
                self._loaded_base.pop("XWA", None)
            else:
                _sauves = []
                _pos = self._pos_of_item.get(id(it))
                if not it.arg_bytes and _pos is not None \
                        and not _genv("V2_NO_CHAINE_AUTOUR_CAL"):
                    _res = it.result.raw if it.result is not None else None
                    _rx = (self._ptr_reg.get(_res) or self._X_OF.get(
                        self.reg(it.result) or "", "")) if _res else ""
                    for _t, _x in sorted(self._ptr_reg.items()):
                        if _x not in ("XWA", "XBC", "XDE", "XHL") \
                                or _x in _sauves or _t == _res:
                            continue
                        if _res is not None and _x in ("XHL", _rx):
                            continue
                        _iv = self.fl.intervals.get(_t)
                        if _iv is not None and _iv.start < _pos < _iv.end:
                            _sauves.append(_x)
                    if not self._coupe("V2_NO_INDEX_AUTOUR_CAL"):
                        for _t, (_bx, _ix) in sorted(self._indexed_addr.items()):
                            _xi = self._X_OF.get(_ix or "") or self._SUB_TO_X.get(_ix or "")
                            if not _xi or _xi not in ("XBC", "XDE") \
                                    or _xi in _sauves or _xi == _rx:
                                continue
                            _iv = self.fl.intervals.get(_t)
                            if _iv is not None and _iv.start < _pos < _iv.end:
                                _sauves.append(_xi)
                for _x in _sauves:
                    self._emit(f"push{TAB}{_x}")
                _asm_off = None
                _k = self._numero_appel()
                _fams = ("XIX", "XIY") if target in _asm_publics() \
                    else self._ixiy_familles(_k, target)
                if self._asm_save_off is not None and _fams:
                    _asm_off = (self._asm_save_off + self._arg_depth
                                + 4 * len(_sauves))
                    for _j, _xf in enumerate(("XIX", "XIY")):
                        if _xf in _fams:
                            self._emit(f"ld{TAB}(XSP+0x{_asm_off + (4 * _j if self._zone_rangement == 8 else 0):x}),{_xf}")
                self._emit(f"cal{TAB}{target}", f"APPEL{_k}" if _abi_ixiy() else "")
                if _asm_off is not None:
                    for _j, _xf in enumerate(("XIX", "XIY")):
                        if _xf in _fams:
                            self._emit(f"ld{TAB}{_xf},(XSP+0x{_asm_off + (4 * _j if self._zone_rangement == 8 else 0):x})")
                for _x in reversed(_sauves):
                    self._emit(f"pop{TAB}{_x}")
            self._flags_reg = None
            self._hl_holds = None
            for _x in ("XWA", "XBC", "XDE", "XHL"):
                self._loaded_base.pop(_x, None)
            self._retour_xhl = None
            if it.result is not None and it.result.kind == OperandKind.TEMP \
                    and self._type_size(self._op_type(it.result)) == 4:
                self._retour_xhl = (it.result.raw, len(self.out))
            if it.result is not None and it.result.kind == OperandKind.TEMP                     and it.result.raw in self._frame_temp_off:
                _at = self._resolve_type(self._op_type(it.result))
                _asz = self._aggregate_size(_at) or 0
                if self._est_agregat(_at) and 0 < _asz <= 4:
                    _off = self._frame_temp_off[it.result.raw] + self._arg_depth
                    _adr = self._adr_courte("XSP+0x%x" % _off)
                    self._emit(f"ld{TAB}({_adr}),{'XHL' if _asz > 2 else 'HL'}")
            if it.result is not None and it.result.kind == OperandKind.TEMP:
                rx = self._ptr_reg.get(it.result.raw)
                if rx is not None and rx != "XHL":
                    _rsz = self._type_size(self._op_type(it.result)) or 2
                    if _rsz <= 2:
                        _ext = "exts" if self._signed_op(it.result) else "extz"
                        if _rsz <= 1:
                            self._emit(f"{_ext}{TAB}HL")
                        self._emit(f"{_ext}{TAB}XHL")
                    self._emit(f"ld{TAB}{rx},XHL")
            rsz = (self._type_size(self._op_type(it.result)) or 2) \
                if it.result is not None else 0
            if it.result is not None \
                    and it.result.kind in (OperandKind.TEMP, OperandKind.LOCAL) \
                    and self._ptr_reg.get(it.result.raw) is None \
                    and rsz <= 2:
                abi = "HL" if rsz >= 2 else "L"
                dr = self.reg(it.result)
                if dr is not None and dr != abi:
                    if rsz <= 1:
                        dr = self._BYTE_REG.get(
                            dr, {"IX": "IXL", "IY": "IYL",
                                 "IZ": "IZL"}.get(dr, dr))
                    if dr != abi:
                        self._emit(f"ld{TAB}{dr},{abi}")
                elif dr is None and it.result.raw in self._spill_off:
                    self._emit(
                        f"ld{TAB}{self._mem_or_reg(it.result, rsz <= 1)},{abi}")
            if it.result is not None \
                    and it.result.kind in (OperandKind.TEMP, OperandKind.LOCAL) \
                    and self._ptr_reg.get(it.result.raw) is None \
                    and rsz >= 4 and not _genv("V2_NO_RETOUR32"):
                dr = self.reg(it.result)
                if dr is not None:
                    xd = self._X_OF.get(dr, dr)
                    if xd != "XHL":
                        self._emit(f"ld{TAB}{xd},XHL")
                elif it.result.raw in self._spill_off:
                    self._emit(f"ld{TAB}{self._mem_or_reg(it.result, False)},XHL")
            _reste = max(0, self._arg_depth - it.arg_bytes
                         - self._pending_arg_cleanup)
            if it.arg_bytes and self._frame_size \
                    and it.result is not None \
                    and it.result.raw in self._returned_temps \
                    and self._fusion_retour:
                self._frame_pending_args = it.arg_bytes
                self._arg_depth = _reste
                return
            if self._defer_call_cleanup:
                self._pending_arg_cleanup += it.arg_bytes
                self._arg_depth = self._pending_arg_cleanup + _reste
                return
            if self._pending_arg_cleanup and not getattr(self, "_purge_seul", False) \
                    and getattr(self, "_cargs_ouverts", 0) - (it.arg_bytes or 0) > 0 \
                    and not self._coupe("V2_NO_PURGE_SEUL_OUVERT"):
                if it.arg_bytes:
                    if it.arg_bytes <= 8:
                        self._emit(f"inc{TAB}0x{it.arg_bytes:x},XSP")
                    else:
                        self._emit(f"lda{TAB}XSP,XSP+0x{it.arg_bytes:x}")
                self._arg_depth = _reste + self._pending_arg_cleanup
                return
            if getattr(self, "_purge_seul", False):
                if it.arg_bytes <= 8:
                    self._emit(f"inc{TAB}0x{it.arg_bytes:x},XSP")
                else:
                    self._emit(f"lda{TAB}XSP,XSP+0x{it.arg_bytes:x}")
                self._arg_depth = _reste + self._pending_arg_cleanup
                return
            total = it.arg_bytes + self._pending_arg_cleanup
            self._pending_arg_cleanup = 0
            if total:
                if total <= 8:
                    self._emit(f"inc{TAB}0x{total:x},XSP")
                else:
                    self._emit(f"lda{TAB}XSP,XSP+0x{total:x}")
            self._arg_depth = _reste
            return

_NON_SIGNES_COURTS = (3, 5, 7)

def _div_puissance2(fn: Function) -> Function:
    if _genv("V2_NO_DIV_PUISSANCE2"):
        return fn
    from tac_parser import parse_operand
    neuf, change = [], False
    for it in fn.body:
        if isinstance(it, Quad) and it.op in ("%", "/") and it.a1 is not None \
                and it.a2 is not None and it.a2.kind == OperandKind.IMM_U \
                and it.a1.kind == OperandKind.TEMP \
                and fn.temps.get(it.a1.index) in _NON_SIGNES_COURTS \
                and it.re is not None and it.re.kind == OperandKind.TEMP \
                and fn.temps.get(it.re.index) in _NON_SIGNES_COURTS:
            n = (it.a2.index or 0) & 0xFFFF
            if n > 1 and not (n & (n - 1)):
                if it.op == "%":
                    it = Quad("&", it.a1, parse_operand(f"#U{n - 1}"), it.re,
                              it.line)
                else:
                    it = Quad(">>", it.a1,
                              parse_operand(f"#U{n.bit_length() - 1}"), it.re,
                              it.line)
                change = True
        neuf.append(it)
    if not change:
        return fn
    import copy as _copy
    f2 = _copy.copy(fn)
    f2.body = neuf
    return f2

_CMP_MIROIR = {"<": ">", ">": "<", "<=": ">=", ">=": "<=", "==": "==", "!=": "!="}

def _param32_locale(fn: Function, mod: Module = None) -> Function:
    _no = _genv("V2_NO_PARAM32_LOCALE", "")
    if _no == "1" or (_no and fn.name in _no.split(",")):
        return fn
    if any(isinstance(it, Call) for it in fn.body):
        return fn
    import copy as _copy
    from tac_parser import LocalDecl

    def _base(t):
        vus = set()
        while mod is not None and t in getattr(mod, "typedefs", {}) and t not in vus:
            vus.add(t)
            t = mod.typedefs[t]
        return t

    def _ptr(t):
        t = _base(t)
        return isinstance(t, int) and 17 <= t <= 25 \
            or (mod is not None and t in getattr(mod, "ptr_types", {}))

    adr = {it.a1.raw for it in fn.body if isinstance(it, Quad) and it.op == "ADDR"
           and it.a1 is not None and it.a1.kind == OperandKind.PARAM}
    ecrits = {it.a1.raw for it in fn.body if isinstance(it, Quad)
              and it.a1 is not None and it.a1.kind == OperandKind.PARAM
              and (it.op == "=" or it.op in ("++", "--")
                   or (it.op.endswith("=") and it.op not in ("==", "!=", "<=", ">=")))}
    cands = {}
    for k, p in enumerate(fn.params, start=1):
        if type_size(_base(p.type_)) == 4 and not _ptr(p.type_) and f"P{k}" not in adr \
                and f"P{k}" in ecrits:
            cands[f"P{k}"] = (k, p)
    if not cands:
        return fn
    li = max((l.index for l in fn.locals), default=0)
    ti = max(fn.temps, default=0)
    neuf_loc, ren, tete = list(fn.locals), {}, []
    for raw, (k, p) in cands.items():
        li += 1
        ti += 1
        neuf_loc.append(LocalDecl(li, f"__p{k}", p.type_, 4, 1))
        loc = Operand(OperandKind.LOCAL, index=li, raw=f"I{li}")
        ren[raw] = loc
        tete.append(Quad("=", loc, Operand(OperandKind.PARAM, index=k, raw=raw),
                         Operand(OperandKind.TEMP, index=ti, raw=f"T{ti}")))
    temps = dict(fn.temps)
    for q in tete:
        temps[q.re.index] = fn.params[q.a2.index - 1].type_

    def r(o):
        if not isinstance(o, Operand):
            return o
        if o.kind == OperandKind.PARAM and o.raw in ren:
            return ren[o.raw]
        if o.kind == OperandKind.DEREF and o.base is not None:
            b = r(o.base)
            if b is not o.base:
                o2 = _copy.copy(o)
                o2.base = b
                return o2
        return o

    corps = []
    for it in fn.body:
        it2 = it
        for nom in ("a1", "a2", "re", "cond", "arg", "result", "callee"):
            o = getattr(it2, nom, None)
            if isinstance(o, Operand):
                n = r(o)
                if n is not o:
                    if it2 is it:
                        it2 = _copy.copy(it)
                    setattr(it2, nom, n)
        corps.append(it2)
    f2 = _copy.copy(fn)
    f2.locals = neuf_loc
    f2.temps = temps
    f2.body = tete + corps
    return f2

def _locale_constante(fn: Function, mod: Module = None) -> Function:
    if _genv("V2_NO_LOCALE_CONSTANTE"):
        return fn
    imm = (OperandKind.IMM_U, OperandKind.IMM_RAW, OperandKind.IMM_LU,
           OperandKind.IMM_L)
    corps = list(fn.body)

    def _ops(it):
        for nom in ("a1", "a2", "re", "cond"):
            o = getattr(it, nom, None)
            while isinstance(o, Operand):
                yield nom, o
                o = o.base

    ecrit, init = {}, {}
    entree = True
    for k, it in enumerate(corps):
        if not isinstance(it, Quad):
            entree = False
            continue
        if it.op == "ADDR":
            for _, o in _ops(it):
                if o.kind == OperandKind.LOCAL:
                    ecrit[o.raw] = ecrit.get(o.raw, 0) + 2
            continue
        if (it.op == "=" or (it.op.endswith("=") and it.op not in (
                "==", "!=", "<=", ">="))) and it.a1 is not None \
                and it.a1.kind == OperandKind.LOCAL:
            ecrit[it.a1.raw] = ecrit.get(it.a1.raw, 0) + 1
            if it.op == "=" and entree and it.a2 is not None \
                    and it.a2.kind in (OperandKind.IMM_LU, OperandKind.IMM_L):
                init[it.a1.raw] = k
    def _est_ptr(v):
        t = next((l.type_ for l in fn.locals if f"I{l.index}" == v), None)
        vus = set()
        while mod is not None and t in getattr(mod, "typedefs", {}) and t not in vus:
            vus.add(t)
            t = mod.typedefs[t]
        return t is not None and (17 <= t <= 25 or t in getattr(mod, "ptr_types", {}))
    cands = {v: k for v, k in init.items() if ecrit.get(v) == 1 and _est_ptr(v)}
    if not cands:
        return fn
    change = False
    for k, it in enumerate(corps):
        if not isinstance(it, Quad) or k in cands.values():
            continue
        if it.op in ("+", "-"):
            a1, a2 = it.a1, it.a2
            if it.op != "=" and a1 is not None and a1.kind == OperandKind.LOCAL \
                    and a1.raw in cands:
                a1 = corps[cands[a1.raw]].a2
            if a2 is not None and a2.kind == OperandKind.LOCAL and a2.raw in cands:
                a2 = corps[cands[a2.raw]].a2
            if a1 is not it.a1 or a2 is not it.a2:
                corps[k] = Quad(it.op, a1, a2, it.re, it.line)
                change = True
    if not change:
        return fn
    lus = set()
    for k, it in enumerate(corps):
        if k in cands.values():
            continue
        for _, o in _ops(it):
            lus.add(o.raw)
    for v, k in cands.items():
        q = corps[k]
        if v not in lus and (q.re is None or q.re.raw not in lus):
            corps[k] = None
    import copy as _copy
    fn2 = _copy.copy(fn)
    fn2.body = [it for it in corps if it is not None]
    return fn2

def _cmp_constante_a_droite(fn: Function) -> Function:
    if _genv("V2_NO_CMP_CONSTANTE_GAUCHE"):
        return fn
    imm = (OperandKind.IMM_U, OperandKind.IMM_RAW, OperandKind.IMM_LU,
           OperandKind.IMM_L)
    import operator as _opm
    _OPS = {"<": _opm.lt, ">": _opm.gt, "<=": _opm.le, ">=": _opm.ge,
            "==": _opm.eq, "!=": _opm.ne}
    signes = (OperandKind.IMM_RAW, OperandKind.IMM_L)
    neuf, change = [], False
    corps = list(fn.body)
    k = 0
    while k < len(corps):
        it = corps[k]
        if isinstance(it, Quad) and it.op in _CMP_MIROIR \
                and it.a1 is not None and it.a2 is not None \
                and it.a1.kind in imm and it.a2.kind not in imm:
            it = Quad(_CMP_MIROIR[it.op], it.a2, it.a1, it.re, it.line)
            change = True
        elif isinstance(it, Quad) and it.op in _CMP_MIROIR \
                and it.a1 is not None and it.a2 is not None \
                and it.a1.kind in imm and it.a2.kind in imm \
                and (it.a1.kind in signes) == (it.a2.kind in signes) \
                and k + 1 < len(corps) and isinstance(corps[k + 1], Branch) \
                and corps[k + 1].kind in ("true", "false") \
                and corps[k + 1].cond is not None and it.re is not None \
                and corps[k + 1].cond.raw == it.re.raw:
            v = _OPS[it.op](it.a1.index or 0, it.a2.index or 0)
            br = corps[k + 1]
            if (br.kind == "true") == v:
                neuf.append(Branch("jmp", None, br.target))
            change = True
            k += 2
            continue
        neuf.append(it)
        k += 1
    if not change:
        return fn
    import copy as _copy
    f2 = _copy.copy(fn)
    f2.body = neuf
    return f2

_TRANSFORMEE = [0]

def _compiler_transformee(*a, **k):
    _TRANSFORMEE[0] += 1
    try:
        return _select_function_brut(*a, **k)
    finally:
        _TRANSFORMEE[0] -= 1

def _select_function_brut(fn: Function, mod: Module, _sans_ivsr: bool = False,
                    _sans_cse: bool = False):
    fn = _div_puissance2(fn)
    fn = _cmp_constante_a_droite(fn)
    fn = _param32_locale(fn, mod)
    fn = _locale_constante(fn, mod)
    _tos = _genv("V2_TOILES", "")
    _ton = _genv("V2_NO_TOILES", "")
    if _tos and not _sans_cse and not _sans_ivsr \
            and not (_ton and (_ton == "1" or fn.name in _ton.split(","))) \
            and (_tos == "1" or fn.name in _tos.split(",")):
        from toiles_locales import toiles_fonction
        fn_t = toiles_fonction(fn)
        if fn_t is not fn:
            try:
                res = _compiler_transformee(fn_t, mod)
                if not _adresses_entamees(_lignes_jugees(*res)):
                    return res
            except SelectError:
                pass
    _ivn = _genv("V2_NO_INVARIANTS", "")
    _ivs = _genv("V2_INVARIANTS", "")
    if not _sans_cse and not _sans_ivsr \
            and not (_ivn and (_ivn == "1" or fn.name in _ivn.split(","))) \
            and not (_ivs and _ivs != "1" and fn.name not in _ivs.split(",")):
        from invariants_boucle import invariants_fonction
        fn_i = invariants_fonction(fn, mod)
        if fn_i.body != fn.body:
            try:
                res = _compiler_transformee(fn_i, mod)
                if not _adresses_entamees(_lignes_jugees(*res)):
                    return res
            except SelectError:
                pass
    _sbn = _genv("V2_NO_SAUT_BOOLEEN", "")
    _sbs = _genv("V2_SAUT_BOOLEEN", "")
    if not _sans_cse and not _sans_ivsr \
            and not (_sbn and (_sbn == "1" or fn.name in _sbn.split(","))) \
            and not (_sbs and _sbs != "1" and fn.name not in _sbs.split(",")):
        from saut_booleen import saut_booleen_fonction
        fn_b = saut_booleen_fonction(fn, mod)
        if fn_b.body != fn.body:
            try:
                res = _compiler_transformee(fn_b, mod)
                if not _adresses_entamees(_lignes_jugees(*res)):
                    return res
            except SelectError:
                pass
    _csel = _genv("V2_CSE_LOCAL") \
        or ("" if _genv("V2_NO_CSE_LOCAL") else "1")
    if _csel and not _sans_cse and not _genv("V2_CSE") \
            and (_csel == "1" or fn.name in _csel.split(",")):
        from cse import cse_fonction
        fn_c = cse_fonction(fn, local=True)
        if fn_c.body != fn.body:
            try:
                res = _compiler_transformee(fn_c, mod, _sans_ivsr, _sans_cse=True)
                if not _adresses_entamees(_lignes_jugees(*res)):
                    return res
            except SelectError:
                pass
    _ivsr = _genv("V2_IVSR") \
        or ("" if _genv("V2_NO_IVSR") else "1")
    if _ivsr and not _sans_ivsr \
            and (_ivsr == "1" or fn.name in _ivsr.split(",")):
        from ivsr import ivsr_fonction
        fn_r = ivsr_fonction(fn, mod)
        if fn_r.body != fn.body:
            try:
                res = _compiler_transformee(fn_r, mod, _sans_ivsr=True,
                                      _sans_cse=True)
                if not _adresses_entamees(_lignes_jugees(*res)):
                    return res
            except SelectError:
                pass
    if _genv("V2_CSE"):
        from cse import cse_fonction
        fn = cse_fonction(fn)
    for _spill, _gc in ((True, False), (False, False), (False, True)):
        try:
            if _gc and _TRANSFORMEE[0] > 0 \
                    and _genv("V2_SANS_GC_TRANSFORMEE"):
                raise SelectError("coloriage refusé : version transformée")
            sel = InstrSelector(_tac_intact(fn), mod, use_graph_coloring=_gc,
                                spill_idiome=_spill)
            lines = sel.select()
        except SelectError:
            if (_spill, _gc) != (False, True):
                continue
            raise
        _nseb = _genv("V2_NO_SPILL_ECRASE_BASE", "")
        if _spill and getattr(sel, "_spills_idiome", None) \
                and not (_nseb and (_nseb == "1" or fn.name in _nseb.split(","))) \
                and _spill_ecrase_une_base(_lignes_jugees(lines, sel)):
            continue
        if _spill and (_spill, _gc) != (False, True) \
                and not _genv("V2_NO_SPILL_REPLI_ENTAMEE") \
                and _adresses_entamees(_lignes_jugees(lines, sel)):
            continue
        _manque = _bloc_copie_sans_sauvegarde(fn, lines, sel)
        if _manque:
            try:
                sel_b = InstrSelector(_tac_intact(fn), mod, use_graph_coloring=_gc,
                                      spill_idiome=_spill, force_sauve=_manque)
                lines, sel = sel_b.select(), sel_b
            except SelectError:
                pass
        lines, sel = _sans_sauvegarde_inutile(fn, mod, lines, sel)
        _manque = _index_ecrit_non_sauve(fn, lines, sel)
        if _manque:
            try:
                sel_b = InstrSelector(_tac_intact(fn), mod, use_graph_coloring=_gc,
                                      spill_idiome=_spill,
                                      force_sauve=tuple(dict.fromkeys(
                                          tuple(getattr(sel, "_force_sauve", ())) + _manque)))
                lines, sel = sel_b.select(), sel_b
            except SelectError:
                pass
        return _retour_octet_etendu(lines, sel)

def _bloc_copie_sans_sauvegarde(fn, lines, sel) -> tuple:
    if fn.is_interrupt or fn.name.startswith("C9H_") \
            or _genv("V2_NO_SAUVE_BLOC_COPIE"):
        return ()
    _abi = _genv("V2_ABI_IXIY_APPELANT", "")
    if _abi and (_abi == "1" or fn.name in _abi.split(",")):
        return ()
    if not any(re.match(r"\s*(ldir|ldirw|lddr|lddrw|ldi|ldiw|ldd|lddw)\b", l)
               and re.search(r"\bXI[XY]\b", l) for l in lines):
        return ()
    sauves = {str(r).strip("XQ") for r in getattr(sel.alloc, "callee_saved_used", ())}
    return tuple(r for r in ("IX", "IY") if r not in sauves)

def _index_ecrit_non_sauve(fn, lines, sel) -> tuple:
    if fn.is_interrupt or fn.name.startswith("C9H_") \
            or _genv("V2_NO_SAUVE_INDEX_ECRIT"):
        return ()
    _abi = _genv("V2_ABI_IXIY_APPELANT", "")
    if _abi and (_abi == "1" or fn.name in _abi.split(",")):
        return ()
    sauves = {re.sub(r"^[XQ](?=I[XYZ]$)", "", str(r))
              for r in getattr(sel.alloc, "callee_saved_used", ())}
    _ecrits = _bancs_index_ecrits(lines)
    return tuple(r for r in ("IX", "IY") if r in _ecrits and r not in sauves)

_ECRIT_DEST_1 = {"ld", "lda", "add", "adc", "sub", "sbc", "and", "or", "xor", "extz",
                 "exts", "mul", "muls", "div", "divs", "cpl", "neg", "pop", "ex"}
_ECRIT_DEST_2 = {"inc", "dec", "scc", "set", "res", "sll", "srl", "sla", "sra",
                 "rl", "rr", "rlc", "rrc"}

def _bancs_index_ecrits(lines) -> set:
    out = set()
    for l in lines:
        parts = l.strip().split(None, 1)
        if len(parts) < 2 or parts[0].endswith(":"):
            continue
        mn = parts[0]
        ops = [o.strip() for o in parts[1].split(";")[0].split(",")]
        if mn in _ECRIT_DEST_2 and len(ops) == 2:
            dst = ops[-1]
        elif mn in _ECRIT_DEST_1 or mn in _ECRIT_DEST_2:
            dst = ops[0]
        else:
            continue
        m = re.fullmatch(r"[XQ]?I([XYZ])[LH]?", dst)
        if m:
            out.add("I" + m.group(1))
    return out

_BANCS_X = {
    "XWA": ("WA", "W", "A", "QWA", "QW", "QA"),
    "XBC": ("BC", "B", "C", "QBC", "QB", "QC"),
    "XDE": ("DE", "D", "E", "QDE", "QD", "QE"),
    "XHL": ("HL", "H", "L", "QHL", "QH", "QL"),
    "XIX": ("IX", "IXH", "IXL", "QIX", "QIXH", "QIXL"),
    "XIY": ("IY", "IYH", "IYL", "QIY", "QIYH", "QIYL"),
    "XIZ": ("IZ", "IZH", "IZL", "QIZ", "QIZH", "QIZL"),
}
_SOUS_X = {s: x for x, ss in _BANCS_X.items() for s in ss}
_DEST_2E = {"inc", "dec", "sll", "srl", "sla", "sra", "rl", "rr", "rlc", "rrc", "scc"}
_SANS_DEST = {"push", "cp", "cpw", "cpb", "bit", "j", "jr", "jrl", "cal", "ret",
              "reti", "djnz", "calr"}
_R16 = ("WA", "BC", "DE", "HL", "IX", "IY", "IZ")

def _fusion_etats(etats):
    etats = [e for e in etats if e is not None]
    if not etats:
        return {}
    out = {}
    for x in set().union(*etats):
        vals = [e.get(x) for e in etats]
        entame = next((v for v in vals if v not in (None, "ok")), None)
        if entame:
            out[x] = entame
        elif all(v == "ok" for v in vals):
            out[x] = "ok"
    return out

def _lignes_jugees(lines, sel=None):
    if _genv("V2_NO_FILETS_AVANT_CHAINE"):
        return lines
    return getattr(sel, "_out_avant_chaine", None) or lines

def _adresses_entamees(lines) -> int:
    fautes = 0
    adresse: dict | None = {}
    _pile = []
    arrivees: dict = {}
    vus = set()
    for brut in lines:
        l = brut.split(";")[0].strip()
        if not l:
            continue
        lab = re.match(r"^(\w+):", l)
        if lab:
            vus.add(lab.group(1))
            adresse = _fusion_etats([adresse] + arrivees.get(lab.group(1), []))
            continue
        if adresse is None:
            adresse = {}
        m = re.match(r"^(\w+)\s*(.*)$", l)
        if not m:
            continue
        mn, reste = m.group(1).lower(), m.group(2)
        ops = [o.strip() for o in re.split(r",(?![^(]*\))", reste)] if reste else []
        for o in ops:
            for x in re.findall(r"\((X[A-Z]{2})(?:[+-][^)]*)?\)", o):
                if adresse.get(x) not in (None, "ok"):
                    fautes += 1
        if mn in ("j", "jr", "jrl") and ops:
            cible = ops[-1]
            if re.match(r"^L\d+$", cible) and cible not in vus:
                arrivees.setdefault(cible, []).append(dict(adresse))
            if len(ops) == 1:
                adresse = None
                continue
        if mn in ("ret", "reti"):
            adresse = None
            continue
        if mn == "push" and ops and (ops[0] in _SOUS_X or ops[0].startswith("X")):
            _x = _SOUS_X.get(ops[0], ops[0])
            _pile.append((ops[0], adresse.get(_x)))
            continue
        if mn == "pop" and ops and _pile and _pile[-1][0] == ops[0]:
            _r, _etat = _pile.pop()
            _x = _SOUS_X.get(_r, _r)
            if _etat is None:
                adresse.pop(_x, None)
            else:
                adresse[_x] = _etat
            continue
        if mn in ("cal", "calr"):
            adresse.clear()
            continue
        if not ops or mn in _SANS_DEST:
            continue
        d = ops[1] if (mn in _DEST_2E and len(ops) == 2) else ops[0]
        if d.startswith("("):
            continue
        if d in _BANCS_X:
            adresse[d] = "ok"
        elif d in _SOUS_X:
            x = _SOUS_X[d]
            if (mn in ("mul", "muls", "div", "divs") and d in _R16) \
                    or (mn in ("extz", "exts") and d == x):
                adresse[x] = "ok"
            elif x in adresse:
                adresse[x] = l
    return fautes

def _spill_ecrase_une_base(lines) -> bool:
    charge = False
    for l in lines:
        corps = l.split(";")[0].strip().replace("\t", " ")
        if not corps:
            continue
        if re.match(r"(ld|lda)\s+XWA\s*,", corps):
            charge = True
            continue
        if charge and re.match(r"ld\s+WA\s*,\s*\(XSP", corps):
            return True
        if charge and "XWA" in corps:
            charge = False
    return False

_FAMILLE_IZ = {
    "IZ": ("IZ", "XIZ", "QIZ", "IZL", "IZH", "QIZL", "QIZH"),
    "IY": ("IY", "XIY", "QIY", "IYL", "IYH", "QIYL", "QIYH"),
    "IX": ("IX", "XIX", "QIX", "IXL", "IXH", "QIXL", "QIXH"),
}

def _refere(lines, reg: str) -> bool:
    noms = _FAMILLE_IZ.get(reg.strip("XQ"), (reg,))
    motif = re.compile(r"\b(" + "|".join(noms) + r")\b")
    for l in lines:
        corps = l.split(";")[0].strip()
        if not corps or corps.split()[0] in ("push", "pop"):
            continue
        if motif.search(corps):
            return True
    return False

def _tail_call(lines):
    out = []
    for l in lines:
        corps = str(l).split(";")[0].strip()
        if corps == "ret" and out:
            prec = str(out[-1]).split(";")[0].strip()
            morceaux = prec.split(None, 1)
            if morceaux and morceaux[0] == "cal" and len(morceaux) == 2 \
                    and not morceaux[1].strip().startswith("C9H_"):
                cible = morceaux[1].strip()
                out[-1] = f"j{TAB}{cible}"
                continue
        out.append(l)
    return out

def _tac_intact(fn):
    if _genv("V2_NO_TAC_INTACT"):
        return fn
    import copy
    return copy.deepcopy(fn)

def _retour_octet_etendu(lines, sel):
    if not _genv("V2_RETOUR_OCTET_ETENDU"):
        return lines, sel
    rets = [it for bb in sel.cfg.blocks for it in bb.items
            if isinstance(it, Quad) and it.op == "=" and it.a1 is not None
            and it.a1.kind == OperandKind.RETREG and it.a2 is not None]
    if not rets or not all(
            (sel._type_size(sel._op_type(q.a2)) or 2) == 1
            or (q.a2.kind == OperandKind.IMM_U and False) for q in rets):
        return lines, sel
    out = []
    for l in lines:
        if l.strip() == "ret" and not (out and out[-1].strip() == "extz	HL"):
            out.append(f"	extz	HL")
        out.append(l)
    return out, sel

def _sans_sauvegarde_inutile(fn, mod, lines, sel):
    lines, sel = _sans_sauvegarde_inutile_brut(fn, mod, lines, sel)
    lines = _post_increment(_tail_call(lines), fn.name)
    lines = _scratch_xwa_final(fn, _cumul_en_memoire(_slots_en_q(fn, lines, sel), sel), sel)
    if not getattr(fn, "is_interrupt", False):
        from slots_en_q import compacter_cadre
        lines = compacter_cadre(lines, fn.name, getattr(sel, "_frame_size", 0),
                                getattr(sel, "_objets_cadre", ()))
    return _isr_sauvegardes_utiles(fn, lines), sel

_ISR_BAS16 = {"XWA": "WA", "XBC": "BC", "XDE": "DE", "XHL": "HL",
              "XIX": "IX", "XIY": "IY", "XIZ": "IZ"}
_ISR_NOMS = {}
for _x, _bas in _ISR_BAS16.items():
    for _n in ("X" + _bas, "Q" + _bas):
        _ISR_NOMS[_n] = (_x, 4)
    _ISR_NOMS[_bas] = (_x, 2)
for _n, _x in (("A", "XWA"), ("W", "XWA"), ("B", "XBC"), ("C", "XBC"), ("D", "XDE"), ("E", "XDE"),
               ("H", "XHL"), ("L", "XHL"), ("IXL", "XIX"), ("IXH", "XIX"), ("IYL", "XIY"),
               ("IYH", "XIY"), ("IZL", "XIZ"), ("IZH", "XIZ")):
    _ISR_NOMS[_n] = (_x, 2)
for _n, _x in (("QA", "XWA"), ("QW", "XWA"), ("QB", "XBC"), ("QC", "XBC"), ("QD", "XDE"),
               ("QE", "XDE"), ("QH", "XHL"), ("QL", "XHL"), ("QIXL", "XIX"), ("QIXH", "XIX"),
               ("QIYL", "XIY"), ("QIYH", "XIY"), ("QIZL", "XIZ"), ("QIZH", "XIZ")):
    _ISR_NOMS[_n] = (_x, 4)

def _isr_sauvegardes_utiles(fn, lines):
    if not getattr(fn, "is_interrupt", False) or _genv("V2_NO_ISR_SAUVEGARDES_UTILES"):
        return lines
    sauve = InstrSelector._ISR_SAVE
    nets = [l.split(";")[0].strip() for l in lines]
    pro = ["push\t" + r for r in sauve]
    epi = ["pop\t" + r for r in reversed(sauve)]
    i0 = next((i for i in range(len(nets)) if nets[i:i + len(pro)] == pro), None)
    if i0 is None:
        return lines
    epis = [i for i in range(len(nets)) if nets[i:i + len(epi)] == epi
            and i + len(epi) < len(nets) and nets[i + len(epi)].startswith("reti")]
    if not epis:
        return lines
    exclus = set(range(i0, i0 + len(pro)))
    for i in epis:
        exclus.update(range(i, i + len(epi)))
    besoin = {}
    for i, l in enumerate(nets):
        if i in exclus or not l or l.endswith(":") or l.startswith(("$", "f_", "end")):
            continue
        p = l.split(None, 1)
        mn = p[0].lower()
        if mn in ("cal", "calr", "call", "swi"):
            return lines
        ops = p[1].upper() if len(p) > 1 else ""
        if mn.startswith(("ldir", "lddr", "ldi", "ldd", "cpir", "cpdr", "cpi", "cpd")):
            besoin["XBC"] = max(besoin.get("XBC", 0), 2)
            if not ops:
                besoin["XDE"] = besoin["XHL"] = 4
        if mn in ("rld", "rrd", "daa", "cpl", "neg"):
            besoin["XWA"] = max(besoin.get("XWA", 0), 2)
        for tok in re.findall(r"[A-Z]+", ops):
            if tok in _ISR_NOMS:
                x, t = _ISR_NOMS[tok]
                besoin[x] = max(besoin.get(x, 0), t)
    garde = [x for x in sauve if x in besoin]
    noms = [(x if besoin[x] == 4 else _ISR_BAS16[x]) for x in garde]
    out, i = [], 0
    while i < len(lines):
        if i == i0:
            out += ["\tpush\t" + n for n in noms]
            i += len(pro)
            continue
        if i in epis:
            out += ["\tpop\t" + n for n in reversed(noms)]
            i += len(epi)
            continue
        out.append(lines[i])
        i += 1
    return out

def _cumul_en_memoire(lines, sel):
    if sel is None or not hasattr(sel, "_peephole_cumul_en_memoire"):
        return lines
    avant = sel.out
    try:
        sel.out = list(lines)
        sel._peephole_cumul_en_memoire()
        return sel.out
    finally:
        sel.out = avant

def _scratch_xwa_final(fn, lines, sel):
    if sel is None or fn.is_interrupt or not hasattr(sel, "_peephole_scratch_xwa"):
        return lines
    avant = sel.out
    try:
        sel.out = list(lines)
        sel._peephole_scratch_xwa()
        if not sel._coupe("V2_NO_COPIES_FINALES"):
            sel._peephole_copie_inutile()
            sel._peephole_copie_renommee()
        return sel.out
    finally:
        sel.out = avant

def _slots_en_q(fn, lines, sel):
    from slots_en_q import loger
    adresses = set(getattr(sel, "_frame_off", {}).values()) \
        | set(getattr(sel, "_frame_temp_off", {}).values())
    candidats = {off for v, off in getattr(sel, "_spill_off", {}).items()
                 if off not in adresses and sel._spill_slot_size(v) < 4}
    return loger(lines, fn.name, candidats, getattr(sel, "_frame_size", 0),
                 fn.is_interrupt)

_FAMILLE_X = {
    "XWA": {"XWA", "WA", "W", "A", "QWA", "QW", "QA"},
    "XBC": {"XBC", "BC", "B", "C", "QBC", "QB", "QC"},
    "XDE": {"XDE", "DE", "D", "E", "QDE", "QD", "QE"},
    "XHL": {"XHL", "HL", "H", "L", "QHL", "QH", "QL"},
    "XIX": {"XIX", "IX", "IXL", "IXH", "QIX", "QIXL", "QIXH"},
    "XIY": {"XIY", "IY", "IYL", "IYH", "QIY", "QIYL", "QIYH"},
    "XIZ": {"XIZ", "IZ", "IZL", "IZH", "QIZ", "QIZL", "QIZH"},
}
_TAILLE_REG = {**{r: 1 for r in ("A", "W", "B", "C", "D", "E", "H", "L",
                                 "IXL", "IXH", "IYL", "IYH", "IZL", "IZH")},
               **{r: 2 for r in ("WA", "BC", "DE", "HL", "IX", "IY", "IZ")},
               **{r: 4 for r in _FAMILLE_X}}

def _post_increment(lines, nom: str = ""):
    _non = _genv("V2_NO_POST_INC", "")
    if _non == "1" or (_non and nom in _non.split(",")):
        return lines
    out = list(lines)
    i = 0
    while i < len(out):
        m = re.match(r"^\t(ld|ldb|ldw|ldl)\t(.+)$", out[i])
        if not m:
            i += 1
            continue
        mn, ops = m.group(1), [o.strip() for o in m.group(2).split(",")]
        if len(ops) != 2:
            i += 1
            continue
        mem = [k for k, o in enumerate(ops)
               if re.fullmatch(r"\((X(?:WA|BC|DE|HL|IX|IY|IZ))\)", o)]
        if len(mem) != 1:
            i += 1
            continue
        k = mem[0]
        xp = ops[k][1:-1]
        autre = ops[1 - k]
        fam = _FAMILLE_X[xp]
        if autre.startswith("(") or autre in fam:
            i += 1
            continue
        taille = {"ldb": 1, "ldw": 2, "ldl": 4}.get(mn) \
            or _TAILLE_REG.get(autre)
        if taille is None:
            i += 1
            continue
        for j in range(i + 1, len(out)):
            l = out[j]
            if re.match(r"^\S", l) or re.match(
                    r"^\t(j|jr|jrl|jp|cal|call|calr|ret|reti|retd|djnz|swi)\b",
                    l):
                break
            if l == f"\tinc\t0x{taille:x},{xp}":
                ops[k] = f"({xp}+:{taille})"
                out[i] = f"\t{mn}\t{ops[0]},{ops[1]}"
                del out[j]
                break
            corps = l.split(";")[0]
            if set(re.findall(r"\b[A-Z][A-Z0-9]*\b", corps)) & fam:
                break
        i += 1
    return out

def _sans_sauvegarde_inutile_brut(fn, mod, lines, sel):
    inutiles = {r for r in getattr(sel.alloc, "callee_saved_used", ())
                if not _refere(lines, r)}
    if not inutiles or fn.is_interrupt:
        return lines, sel
    try:
        sel2 = InstrSelector(_tac_intact(fn), mod,
                             use_graph_coloring=getattr(sel, '_gc_flag',
                                                        False),
                             callee_exclus=inutiles,
                             spill_idiome=getattr(sel, "_spill_idiome", True),
                             force_sauve=getattr(sel, "_force_sauve", ()))
        lines2 = sel2.select()
    except (SelectError, Exception):
        return lines, sel
    if any(_refere(lines2, r) for r in inutiles):
        return lines, sel
    if _index_ecrit_non_sauve(fn, lines2, sel2):
        return lines, sel
    if _taille_octets(lines2) >= _taille_octets(lines):
        return lines, sel
    return lines2, sel2

def _taille_octets(lines) -> int:
    from asm900.encoder import encode_line as _enc, Unsupported as _Uns
    total = 0
    for l in lines:
        corps = l.split(";")[0].strip()
        if not corps or corps.endswith(":"):
            continue
        try:
            total += len(_enc(corps).data)
        except (_Uns, Exception):
            total += 3
    return total

if __name__ == "__main__":
    from tac_parser import parse_tac_file
    if len(sys.argv) < 2:
        print("usage: isel.py <file.tac> [fn_name]")
        sys.exit(1)
    mod = parse_tac_file(sys.argv[1])
    want = sys.argv[2] if len(sys.argv) > 2 else None
    for fn in mod.functions:
        if want and fn.name != want:
            continue
        print(f"=== isel {fn.name} ===")
        try:
            lines, _ = select_function(fn, mod)
            print("\n".join(lines))
        except SelectError as e:
            print(f"  SelectError: {e}")
        print()

_FAM_IXIY = {"IX": {"XIX", "IX", "IXL", "IXH", "QIX", "QIXL", "QIXH"},
             "IY": {"XIY", "IY", "IYL", "IYH", "QIY", "QIYL", "QIYH"}}

def _appels_ixiy_vivants(lines) -> set:
    ins, lab = [], {}
    for l in lines:
        l = str(l)
        m = re.match(r"^(L\w+):", l)
        if m:
            lab[m.group(1)] = len(ins)
            continue
        if not l.startswith("	"):
            continue
        corps, _, com = l.partition(";")
        p2 = corps.strip().split(None, 1)
        if not p2:
            continue
        k = re.search(r"APPEL(\d+)", com)
        ins.append((p2[0], p2[1] if len(p2) > 1 else "", int(k.group(1)) if k else None))
    n = len(ins)
    succ = []
    for i, (mn, ops, _k) in enumerate(ins):
        nxt = [i + 1] if i + 1 < n else []
        if mn in ("ret", "reti"):
            succ.append([])
        elif mn in ("j", "jp", "jr", "jrl", "djnz"):
            parts = [x.strip() for x in ops.split(",")]
            c = parts[-1]
            cond = len(parts) == 2 or mn == "djnz"
            if c in lab:
                succ.append([lab[c]] + (nxt if cond else []))
            elif c.startswith("_") or c.startswith("X"):
                succ.append(nxt if cond else [])
            else:
                succ.append(sorted(set(lab.values())) + (nxt if cond else []))
        else:
            succ.append(nxt)
    precis = not _genv("V2_NO_VIVACITE_OCTET")
    gk = [_gen_kill_ixiy(mn, ops, precis) for mn, ops, _k in ins]
    if precis and not _genv("V2_NO_COPIE_EXTZ_OCTET"):
        for i in range(n - 1):
            bas = _copie_puis_extz(ins[i][:2], ins[i + 1][:2])
            if bas is not None:
                gk[i] = (bas, gk[i][1])
    viv = [frozenset()] * (n + 1)
    chg = True
    while chg:
        chg = False
        for i in range(n - 1, -1, -1):
            g, t = gk[i]
            sortie = frozenset().union(*[viv[s] for s in succ[i]])
            v = (sortie - t) | g
            if v != viv[i]:
                viv[i] = v
                chg = True
    out: dict = {}
    for i, (mn, ops, k) in enumerate(ins):
        if k is None:
            continue
        fams = {o[:2] for s in succ[i] for o in viv[s]}
        if fams:
            out[k] = fams
    return out

_OCTETS_IXIY = {}
for _f in ("IX", "IY"):
    for _nom, _oc in (("X" + _f, (0, 1, 2, 3)), (_f, (0, 1)), (_f + "L", (0,)),
                      (_f + "H", (1,)), ("Q" + _f, (2, 3)), ("Q" + _f + "L", (2,)),
                      ("Q" + _f + "H", (3,))):
        _OCTETS_IXIY[_nom] = frozenset(f"{_f}{o}" for o in _oc)

def _copie_puis_extz(a, b):
    (mn, ops), (mn2, ops2) = a, b
    p = [x.strip() for x in ops.split(",")] if ops else []
    if mn != "ld" or len(p) != 2 or p[1] not in ("IX", "IY") \
            or p[0] not in ("WA", "BC", "DE", "HL"):
        return None
    if mn2 not in ("extz", "exts") or ops2.strip() != p[0]:
        return None
    return _OCTETS_IXIY[p[1] + "L"]

def _gen_kill_ixiy(mn, ops, precis=True):
    parts = [x.strip() for x in ops.split(",")] if ops else []

    def octets(txt):
        return frozenset().union(*[_OCTETS_IXIY.get(r, frozenset())
                                   for r in re.findall(r"[A-Z]\w*", txt)])
    tous = octets(ops)
    if not precis:
        if mn in ("ld", "lda", "pop") and parts and parts[0] in ("XIX", "XIY"):
            return octets(",".join(parts[1:])), _OCTETS_IXIY[parts[0]]
        return tous, frozenset()
    d = parts[0] if parts else ""
    if mn in ("ld", "lda", "pop") and d in _OCTETS_IXIY:
        return octets(",".join(parts[1:])), _OCTETS_IXIY[d]
    if mn in ("extz", "exts") and len(parts) == 1 and d in _OCTETS_IXIY:
        oc = sorted(_OCTETS_IXIY[d])
        bas = frozenset(oc[:len(oc) // 2]) if len(oc) > 1 else frozenset(oc)
        return bas, _OCTETS_IXIY[d] - bas
    if mn in ("mul", "muls") and len(parts) == 2 and d in _OCTETS_IXIY \
            and len(_OCTETS_IXIY[d]) > 1 \
            and not _genv("V2_NO_MUL_DEST_OCTET"):
        oc = sorted(_OCTETS_IXIY[d])
        bas = frozenset(oc[:len(oc) // 2])
        return bas | octets(parts[1]), _OCTETS_IXIY[d] - bas - octets(parts[1])
    return tous, frozenset()

def select_function(fn: Function, mod: Module, _sans_ivsr: bool = False,
                    _sans_cse: bool = False):
    res = _select_function_code(fn, mod, _sans_ivsr, _sans_cse)
    if not _debug_lignes():
        return res
    return _poser_reperes_lignes(res)

def _poser_reperes_lignes(res):
    import difflib
    lignes, sel = res[0], (res[1] if len(res) > 1 else None)
    ref = list(getattr(sel, "_out_brut", None) or getattr(sel, "_out_avant_chaine", None) or [])
    if not ref:
        return res
    ref_txt = [_REPERE_APPEL.sub("", str(l)) for l in ref]
    fin_txt = [str(l) for l in lignes]
    num = [0] * len(lignes)
    sm = difflib.SequenceMatcher(None, ref_txt, fin_txt, autojunk=False)
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            for k in range(j2 - j1):
                num[j1 + k] = getattr(ref[i1 + k], "ligne_c", 0) or 0
        elif op == "replace":
            src = [getattr(ref[i], "ligne_c", 0) or 0 for i in range(i1, i2)]
            for k in range(j2 - j1):
                num[j1 + k] = src[min(k, len(src) - 1)] or next((x for x in src if x), 0)
    premier = next((n for n in num if n), 0)
    for k, l in enumerate(lignes):
        if num[k]:
            break
        num[k] = premier
    out, cur = [], 0
    for l, n in zip(lignes, num):
        s = str(l)
        instr = s.startswith("\t") and not s.lstrip().startswith(";")
        if instr and n and n != cur:
            out.append(f"\t;@ligne {n}")
            cur = n
        out.append(l)
    return (out,) + tuple(res[1:])

def _select_function_code(fn: Function, mod: Module, _sans_ivsr: bool = False,
                          _sans_cse: bool = False):
    _IXIY_A_SAUVER.pop(fn.name, None)
    res = _select_function_brut(fn, mod, _sans_ivsr, _sans_cse)
    if not _abi_ixiy():
        return res
    voulu: dict = {}
    for _ in range(3):
        manque = {k: f for k, f in _appels_ixiy_vivants(res[0]).items()
                  if not f <= voulu.get(k, set())}
        if not manque:
            return _sans_reperes_appel(res)
        for k, f in manque.items():
            voulu[k] = voulu.get(k, set()) | f
        _IXIY_A_SAUVER[fn.name] = {k: set(f) for k, f in voulu.items()}
        res = _select_function_brut(fn, mod, _sans_ivsr, _sans_cse)
    _IXIY_A_SAUVER[fn.name] = "TOUS"
    return _sans_reperes_appel(_select_function_brut(fn, mod, _sans_ivsr, _sans_cse))

_REPERE_APPEL = re.compile(r"	;	APPEL\d+$")

def _sans_reperes_appel(res):
    if _genv("V2_GARDER_REPERES_APPEL"):
        return res
    lignes = [_REPERE_APPEL.sub("", l) if isinstance(l, str) else l for l in res[0]]
    return (lignes,) + tuple(res[1:])
