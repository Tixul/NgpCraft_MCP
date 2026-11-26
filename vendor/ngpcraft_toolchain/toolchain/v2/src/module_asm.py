from __future__ import annotations
import os
import re

from tac_parser import parse_tac as parse_tac_text, type_size
from isel import select_function, SelectError

class ModuleAsmError(Exception):
    pass

_SYM_RE = re.compile(r'@(_\w+),"([^"]*)",(\d+),(\d+),(\d+),(\d+),(\d+)')

def _struct_sizes(mod) -> dict:
    cache = getattr(mod, "_struct_size_cache", None)
    if cache is None:
        cache = {s.sid: s.size for s in getattr(mod, "structs", ())}
        try:
            mod._struct_size_cache = cache
        except Exception:
            pass
    return cache

def _size_of(mod, tid: int) -> int:
    if tid in mod.array_types:
        elem, count = mod.array_types[tid]
        return (_size_of(mod, elem) if elem not in (0,) else 1) * max(count, 0)
    if tid in mod.ptr_types:
        return 4
    if 17 <= tid <= 25 and not os.environ.get("V2_NO_DSB_PTR_INTEGRE"):
        return 4
    if tid in mod.typedefs:
        return _size_of(mod, mod.typedefs[tid])
    if tid in mod.qualified_types:
        return _size_of(mod, mod.qualified_types[tid])
    ssz = _struct_sizes(mod).get(tid)
    if ssz:
        return ssz
    s = type_size(tid)
    return s if s else 1

def _emit_data_line(kind: str, vals: str) -> str:
    directive = {'c': 'db', 's': 'dw', 'l': 'dl'}[kind]
    return f"\t{directive} {vals}"

CARTE_SLOTS_TEMPS: dict = {}

def _slots_temps_seuls(sel) -> list:
    spill = getattr(sel, "_spill_off", None) or {}
    autres = {o for v, o in spill.items() if not str(v).startswith("T")}
    return sorted({o for v, o in spill.items()
                   if str(v).startswith("T") and o not in autres})

_BASES = (("_synth_label_n", 50000), ("_saut_booleen_n", 7000000))
_SEUIL_PARALLELE = 60
_MOD_OUVRIER = None

def _compiler_une(mod, fn):
    for att, base in _BASES:
        setattr(mod, att, base)
    try:
        body, sel = select_function(fn, mod)
    except SelectError as e:
        raise ModuleAsmError(f"isel {fn.name}: {e}")
    conso = tuple(getattr(mod, att, base) - base for att, base in _BASES)
    return body, _slots_temps_seuls(sel), list(getattr(sel, "externs", [])), conso

def _ouvrier_init(tac_text):
    global _MOD_OUVRIER
    _MOD_OUVRIER = parse_tac_text(tac_text)

def _ouvrier_lot(indices):
    fns = _MOD_OUVRIER.functions
    return [(i, _compiler_une(_MOD_OUVRIER, fns[i])) for i in indices]

_ETIQ_RE = re.compile(r"\bL(\d+)\b")

def _decaler(body, decalages):
    if not any(d for d, _b, _c in decalages):
        return body

    def rep(m):
        n = int(m.group(1))
        for d, base, conso in decalages:
            if base <= n < base + conso:
                return f"L{n + d}"
        return m.group(0)
    return [_ETIQ_RE.sub(rep, l) if "L" in l else l for l in body]

def _selectionner_toutes(mod, tac_text):
    fns = mod.functions
    parallele = (len(fns) >= _SEUIL_PARALLELE
                 and os.environ.get("V2_FONCTIONS_PARALLELES") == "1"
                 and not os.environ.get("V2_NO_FONCTIONS_PARALLELES"))
    if not parallele:
        res = []
        for fn in fns:
            try:
                body, sel = select_function(fn, mod)
            except SelectError as e:
                raise ModuleAsmError(f"isel {fn.name}: {e}")
            res.append((body, _slots_temps_seuls(sel), list(getattr(sel, "externs", []))))
        return res
    from concurrent.futures import ProcessPoolExecutor
    ouvriers = min(int(os.environ.get("V2_WORKERS", "0") or 0) or (os.cpu_count() or 4),
                   max(1, len(fns) // 20))
    lots = [list(range(k, len(fns), ouvriers)) for k in range(ouvriers)]
    brut = {}
    import __main__
    fichier = __main__.__dict__.pop("__file__", None)
    try:
        with ProcessPoolExecutor(max_workers=ouvriers, initializer=_ouvrier_init,
                                 initargs=(tac_text,)) as ex:
            for r in ex.map(_ouvrier_lot, lots):
                for i, v in r:
                    brut[i] = v
    finally:
        if fichier is not None:
            __main__.__file__ = fichier
    res, cumul = [], [0] * len(_BASES)
    for i in range(len(fns)):
        body, slots, externs, conso = brut[i]
        dec = [(cumul[k], _BASES[k][1], conso[k]) for k in range(len(_BASES))]
        res.append((_decaler(body, dec), slots, externs))
        cumul = [cumul[k] + conso[k] for k in range(len(_BASES))]
    for k, (att, base) in enumerate(_BASES):
        setattr(mod, att, base + cumul[k])
    return res

def tac_to_asm(tac_text: str, module_name: str) -> str:
    CARTE_SLOTS_TEMPS.clear()
    mod = parse_tac_text(tac_text)
    lines = tac_text.replace('\r', '').split('\n')

    defs = []
    extern_names = []
    def_names = set()
    _claimed = {sc.label for fn in mod.functions for sc in fn.static_consts}
    _SREC_RE = re.compile(r'^\s*(S\d+),"",(\d+),(\d+),(\d+),(\d+),(\d+)\s*$')
    _N_RE = re.compile(r'^\s*N,([0-3]),(\w+),')
    _cur_sec = {0: "f_code", 1: "f_data", 2: "f_area", 3: "f_const"}
    _sec_of = {}
    _fn_sec = {}
    _pragma_ok = not os.environ.get("V2_NO_PRAGMA_SECTION")
    i = 0
    while i < len(lines):
        if _pragma_ok:
            _mn = _N_RE.match(lines[i])
            if _mn:
                _cur_sec[int(_mn.group(1))] = _mn.group(2)
                i += 1
                continue
            if lines[i].startswith("BEGIN,"):
                _fn_sec[lines[i][6:].strip()] = _cur_sec[0]
        m = _SYM_RE.search(lines[i])
        if not m:
            ms = _SREC_RE.match(lines[i])
            if ms and ms.group(1) not in _claimed:
                lbl, tid, sclass, seg = (ms.group(1), int(ms.group(2)),
                                         int(ms.group(3)), int(ms.group(6)))
                init = []
                j = i + 1
                while j < len(lines):
                    s = lines[j].strip()
                    if s.startswith(',') and re.match(
                            r',[csl]-?\d|,[csl]_|,lS|,Z"|,S"|,[ZS]\d|,r\d', s):
                        init.append(s)
                        j += 1
                    else:
                        break
                defs.append((lbl, sclass, seg, tid, init))
                def_names.add(lbl)
                if seg in (1, 2, 3):
                    _sec_of[lbl] = _cur_sec[seg]
                i = j
                continue
            i += 1
            continue
        name, _lbl, tid, sclass, _x, _align, seg = m.groups()
        tid, sclass, seg = int(tid), int(sclass), int(seg)
        if sclass == 6:
            extern_names.append(name)
            i += 1
            continue
        init = []
        j = i + 1
        while j < len(lines):
            s = lines[j].strip()
            if s.startswith(',') and re.match(r',[csl]-?\d|,[csl]_|,lS|,Z"|,S"|,[ZS]\d|,r\d', s):
                init.append(s)
                j += 1
            else:
                break
        defs.append((name, sclass, seg, tid, init))
        def_names.add(name)
        if seg in (1, 2, 3):
            _sec_of[name] = _cur_sec[seg]
        i = j

    fn_public = set()
    for ln in lines:
        m = _SYM_RE.search(ln)
        if m and int(m.group(4)) == 4 and int(m.group(7)) == 0:
            fn_public.add(m.group(1))

    out = ["\t$MAXIMUM", f"\tmodule {module_name}"]
    if os.environ.get("V2_DEBUG_LIGNES") == "1" and getattr(mod, "file", ""):
        out.append(f"\t;@fichier {mod.file}")

    _groupes = []
    for seg, defaut, genre in ((1, "f_data", "data"), (3, "f_const", "romdata")):
        _noms = list(dict.fromkeys(_sec_of.get(d[0], defaut) for d in defs if d[2] == seg))
        for _sn in _noms:
            _groupes.append((seg, f"{_sn} section {genre} large align=2,2",
                             [d for d in defs if d[2] == seg
                              and _sec_of.get(d[0], defaut) == _sn]))
    for seg, sect, seg_defs in _groupes:
        if not seg_defs:
            continue
        out.append(sect)
        for name, sclass, _seg, tid, init in seg_defs:
            if sclass == 4:
                out.append(f"\tpublic {name}")
            out.append(f"{name}:")
            for k, s in enumerate(init):
                if k and not os.environ.get("V2_NO_ALIGN1_ENTRE_LIGNES"):
                    out.append("\talign 1")
                out.append(_translate_init(s))
                if not os.environ.get("V2_NO_ALIGN1_ENTRE_LIGNES"):
                    continue
                out.append("\talign 1")
    data_end = len(out)

    _code_par_sec = {}
    helper_externs = []
    for fn, (body, slots, externs) in zip(mod.functions, _selectionner_toutes(mod, tac_text)):
        label = '_' + fn.name
        code = _code_par_sec.setdefault(_fn_sec.get(fn.name, "f_code"), [])
        if label in fn_public:
            code.append(f"\tpublic {label}")
        code.append(f"{label}:")
        code.extend(body)
        CARTE_SLOTS_TEMPS[label] = slots
        for h in externs:
            if h not in helper_externs:
                helper_externs.append(h)
    code = []
    for _sn, _l in (list(_code_par_sec.items()) or [("f_code", [])]):
        code.append(f"{_sn} section code large align=1,1")
        code.extend(_l)
    out[data_end:data_end] = code

    _bss_tous = [d for d in defs if d[2] == 2]
    for _sn in dict.fromkeys(_sec_of.get(d[0], "f_area") for d in _bss_tous):
        bss = [d for d in _bss_tous if _sec_of.get(d[0], "f_area") == _sn]
        out.append(f"{_sn} section data large align=2,2")
        for name, sclass, _seg, tid, init in bss:
            if _size_of(mod, tid) > 1:
                out.append("\talign 2")
            if sclass == 4:
                out.append(f"\tpublic {name}")
            out.append(f"{name}:")
            out.append(f"\tdsb {_size_of(mod, tid)}")

    ext = [n for n in dict.fromkeys(extern_names) if n not in def_names]
    ext += [h for h in helper_externs if h not in ext]
    for k in range(0, len(ext), 8):
        out.append("\textern large " + ",".join(ext[k:k + 8]))

    out.append("\tend")
    return "\n".join(out) + "\n"

def _translate_init(s: str) -> str:
    if s.startswith(',Z"') or re.match(r',Z\d', s):
        return f"\tdb {s[2:]},0"
    if s.startswith(',S"') or re.match(r',S\d', s):
        return f"\tdb {s[2:]}"
    m = re.match(r',r(\d+)$', s)
    if m:
        return f"\tdfb {m.group(1)},0"
    if s.startswith(',l'):
        elems = s[2:].split(',')
        if any(not re.match(r'-?\d+$', e) for e in elems):
            out = []
            for e in elems:
                m2 = re.match(r'(-?\d+)\+(_\w+)$', e)
                if m2:
                    k = int(m2.group(1))
                    out.append(f"{m2.group(2)}{'+' if k >= 0 else '-'}{abs(k)}")
                    continue
                if not re.match(r'(S\d+|_\w+|-?\d+)$', e):
                    raise ModuleAsmError(f"init non géré: {s!r}")
                out.append(e)
            return "\tdl " + ",".join(out)
    m = re.match(r',([csl])(-?\d.*)$', s)
    if m:
        return _emit_data_line(m.group(1), m.group(2))
    if s == ',l0':
        return "\tdl 0"
    raise ModuleAsmError(f"init non géré: {s!r}")
