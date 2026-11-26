from __future__ import annotations

import os as _os_genv
if _os_genv.name == "nt":
    _GENV_DATA = _os_genv.environ._data

    def _genv(cle, defaut=None):
        return _GENV_DATA.get(cle, defaut)
else:
    _genv = _os_genv.environ.get

import copy
import os

from tac_parser import (Branch, Call, CallArg, Label, LocalDecl, OperandKind,
                        Quad, parse_operand, type_size)

_COMPOSES = {"+=", "-=", "*=", "/=", "%=", "&=", "|=", "^=", "<<=", ">>="}
_IMM = (OperandKind.IMM_U, OperandKind.IMM_LU, OperandKind.IMM_L,
        OperandKind.IMM_RAW)
_VAR = (OperandKind.LOCAL, OperandKind.PARAM)
_MAX_PAR_BOUCLE = 2

def _ecrit(it):
    if isinstance(it, Quad):
        if it.op == "=" or it.op in _COMPOSES:
            if it.a1 is not None and it.a1.kind in (OperandKind.TEMP,) + _VAR:
                return it.a1.raw
            return None
        if it.re is not None and it.re.kind in (OperandKind.TEMP,) + _VAR:
            return it.re.raw
    if isinstance(it, Call) and it.result is not None \
            and it.result.kind in (OperandKind.TEMP,) + _VAR:
        return it.result.raw
    return None

def _lus(it):
    out = []

    def o_(o, dest=False):
        if o is None:
            return
        if o.kind == OperandKind.DEREF and o.base is not None:
            o_(o.base)
        elif o.kind in (OperandKind.TEMP,) + _VAR and not dest:
            out.append(o.raw)

    if isinstance(it, Quad):
        if it.op == "=":
            o_(it.a1, dest=True)
            o_(it.a2)
        elif it.op in _COMPOSES:
            o_(it.a1)
            o_(it.a2)
        elif it.op == "ADDR":
            o_(it.a1)
        else:
            o_(it.a1)
            o_(it.a2)
    elif isinstance(it, Branch):
        o_(it.cond)
    elif isinstance(it, CallArg):
        o_(it.arg)
    elif isinstance(it, Call):
        o_(getattr(it, "callee", None))
    return out

class _Fonction:
    def __init__(self, fn):
        self.fn = fn
        self.n_temp = max(list(fn.temps) + [0])
        self.n_local = max([l.index for l in fn.locals] + [0])
        self.n_iv = 0
        self.ivs = {}
        self.info = {}

    def temp(self, typ):
        self.n_temp += 1
        self.fn.temps[self.n_temp] = typ
        return f"T{self.n_temp}"

    def type_de(self, o):
        try:
            n = int(o.raw[1:])
        except ValueError:
            return None
        if o.kind == OperandKind.TEMP:
            return self.fn.temps.get(n)
        if o.kind == OperandKind.LOCAL:
            return next((l.type_ for l in self.fn.locals if l.index == n), None)
        if o.kind == OperandKind.PARAM and 0 < n <= len(self.fn.params):
            return self.fn.params[n - 1].type_
        return None

    def local(self, typ):
        self.n_local += 1
        self.n_iv += 1
        self.fn.locals.append(LocalDecl(self.n_local, f"__iv{self.n_iv}",
                                        typ, 1, 1))
        return f"I{self.n_local}"

def _boucles(corps):
    lab_pos = {it.target: i for i, it in enumerate(corps) if isinstance(it, Label)}
    positions: dict = {}
    for i, it in enumerate(corps):
        if isinstance(it, Label):
            positions.setdefault(it.target, []).append(i)
    sauts = [(k, positions.get(b.target, ())) for k, b in enumerate(corps)
             if isinstance(b, Branch)]
    out = []
    for e, it in enumerate(corps):
        if not isinstance(it, Branch):
            continue
        h = lab_pos.get(it.target)
        if h is None or h >= e:
            continue
        lateral = any(not h <= k <= e and any(h <= p <= e for p in ps)
                      for k, ps in sauts)
        if not lateral:
            out.append((h, e))
    return out

def _une_boucle(F, h, e) -> bool:
    corps = F.fn.body
    region = range(h + 1, e + 1)
    if any(isinstance(corps[k], Call) for k in region):
        return False
    if any(isinstance(corps[k], (Label, Branch)) for k in range(h + 1, e)):
        return False
    ndefs, def_pos, lect = {}, {}, {}
    adresses = set()
    for k, it in enumerate(corps):
        w = _ecrit(it)
        if w:
            ndefs[w] = ndefs.get(w, 0) + 1
            def_pos[w] = k
        for r in _lus(it):
            lect.setdefault(r, []).append(k)
        if isinstance(it, Quad) and it.op == "ADDR" and it.a1 is not None \
                and it.a1.kind in _VAR:
            adresses.add(it.a1.raw)
    ecrits_region = {}
    for k in region:
        w = _ecrit(corps[k])
        if w:
            ecrits_region.setdefault(w, []).append(k)

    def induction(v):
        if v in adresses:
            return None
        pas = []
        for k in ecrits_region.get(v, ()):
            q = corps[k]
            if not (isinstance(q, Quad) and q.op in ("+=", "-=")
                    and q.a2 is not None and q.a2.kind in _IMM):
                return None
            pas.append((k, q.a2.index if q.op == "+=" else -q.a2.index))
        return pas or None

    def invariant(v):
        return v not in adresses and v not in ecrits_region

    def lineaire(nom, chaine):
        if ndefs.get(nom) != 1 or def_pos.get(nom) not in region:
            return None
        k = def_pos[nom]
        q = corps[k]
        if not isinstance(q, Quad):
            return None
        chaine.add(k)

        def op_(o):
            if o is None:
                return None
            if o.kind in _IMM:
                return {"#": o.index}
            if o.kind == OperandKind.TEMP:
                return lineaire(o.raw, chaine)
            if o.kind in _VAR:
                return {o.raw: 1}
            return None

        def som(a, b, s=1):
            if a is None or b is None:
                return None
            r = dict(a)
            for x, c in b.items():
                r[x] = r.get(x, 0) + s * c
            return r

        def mul(a, c):
            return None if a is None else {x: v * c for x, v in a.items()}

        if q.op == "=":
            return op_(q.a2) if q.a1.kind == OperandKind.TEMP else None
        if q.op == "ADDR":
            if q.a1 is not None and q.a1.kind == OperandKind.SYMBOL:
                return {"@" + q.a1.raw: 1}
            if q.a1 is not None and q.a1.kind == OperandKind.DEREF \
                    and q.a1.base is not None \
                    and q.a1.base.kind == OperandKind.TEMP:
                return lineaire(q.a1.base.raw, chaine)
            return None
        if q.op == "+":
            return som(op_(q.a1), op_(q.a2))
        if q.op == "-":
            return som(op_(q.a1), op_(q.a2), -1)
        if q.op == "*":
            if q.a2 is not None and q.a2.kind in _IMM:
                return mul(op_(q.a1), q.a2.index)
            if q.a1 is not None and q.a1.kind in _IMM:
                return mul(op_(q.a2), q.a1.index)
            return None
        if q.op == "<<" and q.a2 is not None and q.a2.kind in _IMM \
                and 0 <= q.a2.index < 16:
            return mul(op_(q.a1), 1 << q.a2.index)
        return None

    for k0 in region:
        q = corps[k0]
        if not (isinstance(q, Quad) and q.op == "+" and q.re is not None
                and q.re.kind == OperandKind.TEMP):
            continue
        t = q.re.raw
        usages = lect.get(t, [])
        if not usages or any(u not in region for u in usages):
            continue
        ok = True
        for u in usages:
            it = corps[u]
            if not isinstance(it, Quad):
                ok = False
                break
            directs = [o for o in (it.a1, it.a2, it.re) if o is not None
                       and o.kind == OperandKind.TEMP and o.raw == t]
            derefs = [o for o in (it.a1, it.a2) if o is not None
                      and o.kind == OperandKind.DEREF and o.base is not None
                      and o.base.raw == t]
            if not derefs or any(o is not it.re for o in directs):
                ok = False
                break
        if not ok:
            continue
        chaine = set()
        lin = lineaire(t, chaine)
        if lin is None:
            continue
        vs = [x for x, c in lin.items() if x not in ("#",) and c != 0
              and not x.startswith("@") and not invariant(x)]
        if len(vs) != 1:
            continue
        v = vs[0]
        if all(x in (v, "#") for x, c in lin.items() if c != 0):
            continue
        pas = induction(v)
        if pas is None:
            continue
        c = lin[v]
        lit_v = [k for k in chaine if v in _lus(corps[k])]
        k_min = min(lit_v + list(chaine))
        if any(isinstance(corps[k], Label) or _ecrit(corps[k]) == v
               for u in usages for k in range(k_min, u)):
            continue
        noms_chaine = {_ecrit(corps[k]) for k in chaine}
        if any(p not in chaine and p not in usages
               for n in noms_chaine for p in lect.get(n, ())):
            continue
        typ = F.fn.temps.get(int(t[1:]))
        cle = (corps[h].target, typ, frozenset(lin.items()))
        deja = sum(1 for x in F.ivs if x[0] == corps[h].target)
        if cle not in F.ivs and deja >= int(_genv("V2_IVSR_MAX")
                                            or _MAX_PAR_BOUCLE):
            continue
        return _reecrire(F, h, e, t, sorted(chaine), usages, pas, c, cle, v)
    return False

def _reecrire(F, h, e, t, chaine, usages, pas, c, cle, v) -> bool:
    corps = F.fn.body
    typ = cle[1]
    if typ is None:
        return False
    neuf_iv = cle not in F.ivs
    if neuf_iv:
        F.ivs[cle] = F.local(typ)
        F.info[F.ivs[cle]] = (corps[h].target, v, c)
    ip = F.ivs[cle]
    ren = {}

    def r_(o):
        if o is None:
            return None
        if o.kind == OperandKind.TEMP and o.raw in ren:
            return parse_operand(ren[o.raw])
        if o.kind == OperandKind.DEREF and o.base is not None \
                and o.base.kind == OperandKind.TEMP and o.base.raw in ren:
            return parse_operand("*" + ren[o.base.raw])
        return o

    pre = []
    for k in chaine:
        q = corps[k]
        d = _ecrit(q)
        ren[d] = F.temp(F.fn.temps.get(int(d[1:]), typ))
        nq = Quad(q.op, r_(q.a1), r_(q.a2), r_(q.re), q.line)
        if q.op == "=":
            nq.a1 = parse_operand(ren[d])
        pre.append(nq)
    pre.append(Quad("=", parse_operand(ip), parse_operand(ren[t]),
                    parse_operand(F.temp(typ)), 0))
    neuf = []
    retires = set(chaine)
    inc_pos = {k: p for k, p in pas}
    for k, it in enumerate(corps):
        if k == h and neuf_iv:
            neuf.extend(pre)
        if k in retires:
            continue
        if k in usages and isinstance(it, Quad) and it.op == "ADDR":
            neuf.append(Quad("=", it.re, parse_operand(ip), it.re, it.line))
            continue
        if k in usages:
            tc = F.temp(typ)
            neuf.append(Quad("=", parse_operand(tc), parse_operand(ip),
                             parse_operand(tc), it.line))
            it = copy.copy(it)
            for champ in ("a1", "a2"):
                o = getattr(it, champ)
                if o is not None and o.kind == OperandKind.DEREF \
                        and o.base is not None and o.base.raw == t:
                    setattr(it, champ, parse_operand("*" + tc))
            neuf.append(it)
            continue
        neuf.append(it)
        if k in inc_pos and neuf_iv:
            d = c * inc_pos[k]
            op = "+=" if d >= 0 else "-="
            neuf.append(Quad(op, parse_operand(ip),
                             parse_operand(f"#LU{abs(d)}"),
                             parse_operand(F.temp(typ)), it.line))
    F.fn.body = neuf
    return True

_MAX_COMPTEUR = {1: 127, 2: 32767, 4: 0x7FFFFFFF}
_REBOUCLE = {("true", "<"): "<", ("false", ">="): "<",
             ("true", "<="): "<=", ("false", ">"): "<=",
             ("true", "!="): "!=", ("false", "=="): "!="}

def _test_sur_pointeur(F) -> bool:
    import os
    if _genv("V2_NO_TEST_POINTEUR"):
        return False
    _seules = _genv("V2_TEST_POINTEUR", "")
    if _seules and _seules != "1" and F.fn.name not in _seules.split(","):
        return False
    corps = F.fn.body
    for h, e in _boucles(corps):
        if not (0 < e - 1 and isinstance(corps[h], Label)):
            continue
        if any(isinstance(corps[k], (Label, Branch)) for k in range(h + 1, e)):
            continue
        br, q = corps[e], corps[e - 1]
        if not (isinstance(br, Branch) and br.kind in ("true", "false")
                and br.cond is not None and br.cond.kind == OperandKind.TEMP
                and isinstance(q, Quad) and q.re is not None
                and q.re.raw == br.cond.raw and q.a1 is not None
                and q.a2 is not None and q.a2.kind in _IMM):
            continue
        rel = _REBOUCLE.get((br.kind, q.op))
        v = q.a1.raw
        cands = [(ip, c) for ip, (lab, vv, c) in F.info.items()
                 if lab == corps[h].target and vv == v and c > 0]
        if rel is None or q.a1.kind not in _VAR or not cands:
            continue
        ip, c = cands[0]
        ecr = [k for k in range(h + 1, e) if _ecrit(corps[k]) == v]
        if len(ecr) != 1:
            continue
        inc = corps[ecr[0]]
        if not (isinstance(inc, Quad) and inc.op == "+=" and inc.a2 is not None
                and inc.a2.kind in _IMM and inc.a2.index > 0):
            continue
        k_pas = inc.a2.index
        init = None
        for k in range(h - 1, -1, -1):
            if isinstance(corps[k], (Label,)) or isinstance(corps[k], Call):
                break
            if _ecrit(corps[k]) == v:
                init = k
                break
        if init is None:
            continue
        qi = corps[init]
        if not (isinstance(qi, Quad) and qi.op == "=" and qi.a2 is not None
                and qi.a2.kind in _IMM):
            continue
        i0, n = qi.a2.index, q.a2.index + (1 if rel == "<=" else 0)
        taille = type_size(_type_de_base(F, F.type_de(q.a1)) or 0)
        if taille not in _MAX_COMPTEUR or not 0 <= i0 < n \
                or n + k_pas - 1 > _MAX_COMPTEUR[taille]:
            continue
        if rel == "!=" and (n - i0) % k_pas:
            continue
        lus_ailleurs, morts = False, []
        lecteurs = {}
        for k, it in enumerate(corps):
            for r in _lus(it):
                lecteurs.setdefault(r, []).append(k)
        for k in lecteurs.get(v, ()):
            if not init <= k <= e - 1:
                lus_ailleurs = True
                break
            if k <= h or k in (ecr[0], e - 1):
                continue
            it = corps[k]
            if isinstance(it, Quad) and it.op == "=" and it.a1 is not None \
                    and it.a1.kind == OperandKind.TEMP \
                    and not lecteurs.get(it.a1.raw) \
                    and (it.re is None or not lecteurs.get(it.re.raw)):
                morts.append(k)
                continue
            lus_ailleurs = True
            break
        if lus_ailleurs:
            continue
        pre = next((k for k in range(h - 1, init, -1)
                    if isinstance(corps[k], Quad) and corps[k].op == "="
                    and corps[k].a1 is not None and corps[k].a1.raw == ip), None)
        if pre is None:
            continue
        typ = F.type_de(parse_operand(ip))
        fin = F.local(typ)
        tx = F.temp(typ)
        ajout = [Quad("+", parse_operand(ip), parse_operand(f"#LU{c * (n - i0)}"),
                      parse_operand(tx), qi.line),
                 Quad("=", parse_operand(fin), parse_operand(tx),
                      parse_operand(F.temp(typ)), qi.line)]
        op = {"<": ("<", ">="), "<=": ("<", ">="), "!=": ("!=", "==")}[rel]
        test = Quad(op[0] if br.kind == "true" else op[1], parse_operand(ip),
                    parse_operand(fin), q.re, q.line)
        retires = set(morts) | {ecr[0]}
        neuf = []
        for k, it in enumerate(corps):
            if k in retires:
                continue
            neuf.append(test if k == e - 1 else it)
            if k == pre:
                neuf.extend(ajout)
        F.fn.body = neuf
        return True
    return False

def _type_de_base(F, t):
    mod = getattr(F, "mod", None)
    if mod is None or t is None:
        return t
    vus = set()
    while t not in vus and (t in getattr(mod, "typedefs", {})
                            or t in getattr(mod, "qualified_types", {})):
        vus.add(t)
        t = mod.typedefs.get(t) or mod.qualified_types.get(t)
    return t

def ivsr_fonction(fn, mod=None):
    f2 = copy.copy(fn)
    f2.body = list(fn.body)
    f2.temps = dict(fn.temps)
    f2.locals = list(fn.locals)
    F = _Fonction(f2)
    F.mod = mod
    for _ in range(32):
        change = False
        for h, e in _boucles(f2.body):
            if _une_boucle(F, h, e):
                change = True
                break
        if not change:
            break
    for _ in range(32):
        if not _test_sur_pointeur(F):
            break
    return f2
