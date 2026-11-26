from __future__ import annotations

import copy
import os

from tac_parser import Call, Label, Branch, LocalDecl, OperandKind, Quad, \
    parse_operand, type_size
from ivsr import _IMM, _VAR, _boucles, _ecrit, _lus, _Fonction

_PURS = {"+", "-", "*", "<<", ">>", "&", "|", "^"}
_MAX_PAR_BOUCLE = 2

class _FonctionInv(_Fonction):
    def __init__(self, fn, mod=None):
        super().__init__(fn)
        self.mod = mod

    def base(self, t):
        if self.mod is None:
            return t
        vus = set()
        while t not in vus and (t in self.mod.typedefs
                                or t in self.mod.qualified_types):
            vus.add(t)
            t = self.mod.typedefs.get(t) or self.mod.qualified_types.get(t)
        return t

    def local(self, typ):
        self.n_local += 1
        self.n_iv += 1
        self.fn.locals.append(LocalDecl(self.n_local, f"__inv{self.n_iv}",
                                        typ, 1, 1))
        return f"I{self.n_local}"

def _coupe(var: str, F) -> bool:
    v = os.environ.get(var, "")
    return v == "1" or (bool(v) and F.fn.name in v.split(","))

def _vers_adresse(corps, u, def_pos) -> bool:
    q = corps[u]
    if not isinstance(q, Quad):
        return True
    for o in (q.a1, q.a2):
        if o is not None and o.kind == OperandKind.TEMP:
            d = def_pos.get(o.raw)
            if d is not None and isinstance(corps[d], Quad) and corps[d].op == "ADDR":
                return True
    r = q.re.raw if q.re is not None and q.re.kind == OperandKind.TEMP else None
    if r is None:
        return False
    for it in corps:
        if isinstance(it, Quad):
            for o in (it.a1, it.a2):
                if o is not None and o.kind == OperandKind.DEREF \
                        and o.base is not None and o.base.raw == r:
                    return True
    return False

def _court(F, q) -> bool:
    if not isinstance(q, Quad):
        return False
    for o in (q.a1, q.a2, q.re):
        if o is None or o.kind in _IMM:
            continue
        if o.kind not in (OperandKind.TEMP,) + _VAR:
            return False
        if type_size(F.base(F.type_de(o))) not in (1, 2):
            return False
    return True

def _atteint_adresse(F, corps, t, lect, def_pos) -> bool:
    vus, file = set(), [t]
    while file:
        n = file.pop()
        if n in vus:
            continue
        vus.add(n)
        for u in lect.get(n, ()):
            q = corps[u]
            if isinstance(q, Quad) and q.op in ("==", "!=", "<", "<=", ">", ">=") \
                    and getattr(F, "_boucle_simple", False) \
                    and not _coupe("V2_NO_INVARIANTS_COMPARAISON", F):
                if _vers_adresse(corps, u, def_pos) or any(
                        o is not None and o.kind not in _IMM
                        and (o.kind not in (OperandKind.TEMP,) + _VAR
                             or type_size(F.base(F.type_de(o))) not in (1, 2))
                        for o in (q.a1, q.a2)):
                    return True
                continue
            if _vers_adresse(corps, u, def_pos) or not _court(F, q):
                return True
            if q.op == "=" and q.a1 is not None and q.a1.kind in _VAR:
                continue
            if q.re is not None and q.re.kind == OperandKind.TEMP:
                file.append(q.re.raw)
    return False

def _une_boucle(F, h, e, faits) -> bool:
    corps = F.fn.body
    region = range(h + 1, e + 1)
    F._boucle_simple = not any(
        (h2 < h and e2 > e) or (h < h2 and e2 < e)
        for h2, e2 in _boucles(corps) if (h2, e2) != (h, e))
    if not os.environ.get("V2_INVARIANTS_AVEC_APPEL") \
            and any(isinstance(corps[k], Call) for k in region):
        return False
    if any(isinstance(corps[k], (Label, Branch)) for k in range(h + 1, e)):
        if _coupe("V2_NO_INVARIANTS_BRANCHES", F) or not F._boucle_simple:
            return False
        internes = {corps[k].target for k in range(h + 1, e + 1)
                    if isinstance(corps[k], Label)}
        if any(isinstance(it, Branch) and it.target in internes
               for k, it in enumerate(corps) if not h <= k <= e):
            return False
    if faits.get(h, 0) >= _MAX_PAR_BOUCLE:
        return False
    ndefs, def_pos, lect, adresses = {}, {}, {}, set()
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
    ecrits = {_ecrit(corps[k]) for k in region} - {None}

    memo = {}

    def inv(nom, chaine):
        if nom in memo:
            if memo[nom] is not None:
                chaine |= memo[nom]
            return memo[nom] is not None
        memo[nom] = None
        if ndefs.get(nom) != 1 or def_pos.get(nom) not in region:
            return False
        k = def_pos[nom]
        q = corps[k]
        if not isinstance(q, Quad) or q.re is None:
            return False
        if q.op == "=":
            if q.a1 is None or q.a1.kind != OperandKind.TEMP:
                return False
            ops = [q.a2]
        elif q.op in _PURS:
            if q.re.kind != OperandKind.TEMP or q.re.raw != nom:
                return False
            ops = [q.a1, q.a2]
        else:
            return False
        ch = {k}
        for o in ops:
            if o is None:
                return False
            if o.kind in _IMM:
                continue
            if o.kind in _VAR:
                if o.raw in adresses or o.raw in ecrits:
                    return False
                continue
            if o.kind == OperandKind.TEMP and inv(o.raw, ch):
                continue
            return False
        memo[nom] = ch
        chaine |= ch
        return True

    def _elargit(q):
        if _coupe("V2_NO_INVARIANTS_ELARGISSEMENT", F) or not F._boucle_simple \
                or q.op != "=" or q.a2 is None or q.a2.kind not in _VAR \
                or q.a1 is None or q.a1.kind != OperandKind.TEMP:
            return False
        return type_size(F.base(F.type_de(q.a2))) == 1 \
            and type_size(F.base(F.type_de(q.a1))) == 2

    for k0 in region:
        q = corps[k0]
        if not (isinstance(q, Quad) and (q.op in _PURS or _elargit(q))
                and q.re is not None and q.re.kind == OperandKind.TEMP):
            continue
        t = q.re.raw
        chaine = set()
        if not inv(t, chaine):
            continue
        usages = [u for u in lect.get(t, ()) if u != k0]
        if not usages or any(u not in region for u in usages):
            continue
        if any(u in chaine for u in usages):
            continue
        if any(isinstance(corps[u], Quad) and corps[u].re is not None
               and corps[u].re.kind == OperandKind.TEMP
               and inv(corps[u].re.raw, set()) for u in usages):
            continue
        if type_size(F.base(F.fn.temps.get(int(t[1:])))) not in (1, 2) \
                or _atteint_adresse(F, corps, t, lect, def_pos):
            continue
        internes = {_ecrit(corps[k]) for k in chaine} - {t}
        if any(p not in chaine for n in internes for p in lect.get(n, ())):
            continue
        typ = F.fn.temps.get(int(t[1:]))
        if typ is None:
            continue
        _reecrire(F, h, sorted(chaine), k0, t, typ)
        faits[h] = faits.get(h, 0) + 1
        return True
    return False

def _reecrire(F, h, chaine, k_racine, t, typ):
    corps = F.fn.body
    ik = F.local(typ)
    ren = {}

    def r_(o):
        if o is not None and o.kind == OperandKind.TEMP and o.raw in ren:
            return parse_operand(ren[o.raw])
        return o

    pre = []
    for k in chaine:
        q = corps[k]
        d = _ecrit(q)
        ren[d] = F.temp(F.fn.temps.get(int(d[1:]), typ))
        nq = Quad(q.op, r_(q.a1), r_(q.a2), r_(q.re), q.line)
        if q.op == "=":
            nq.a1 = parse_operand(ren[d])
            nq.re = parse_operand(ren[d])
        pre.append(nq)
    pre.append(Quad("=", parse_operand(ik), parse_operand(ren[t]),
                    parse_operand(F.temp(typ)), 0))
    neuf = []
    for k, it in enumerate(corps):
        if k == h:
            neuf.extend(pre)
        if k == k_racine:
            neuf.append(Quad("=", parse_operand(t), parse_operand(ik),
                             parse_operand(t), it.line))
            continue
        if k in chaine:
            continue
        neuf.append(it)
    F.fn.body = neuf

def _constantes(F, h, e) -> bool:
    corps = F.fn.body
    region = range(h + 1, e + 1)
    if any(isinstance(corps[k], (Label, Branch, Call)) for k in range(h + 1, e)):
        return False
    adresses = {it.a1.raw for it in corps if isinstance(it, Quad)
                and it.op == "ADDR" and it.a1 is not None and it.a1.kind in _VAR}
    for k in region:
        q = corps[k]
        if not (isinstance(q, Quad) and q.op == "=" and q.a1 is not None
                and q.a1.kind == OperandKind.LOCAL and q.a2 is not None
                and q.a2.kind in _IMM and q.a1.raw not in adresses):
            continue
        x = q.a1.raw
        change = False
        for j in range(k + 1, e + 1):
            it = corps[j]
            if _ecrit(it) == x:
                break
            if isinstance(it, Quad) and it.op == "=" and it.a1 is not None \
                    and it.a1.kind == OperandKind.DEREF \
                    and it.a2 is not None and it.a2.kind == OperandKind.LOCAL \
                    and it.a2.raw == x and x not in _lus(Quad("=", it.a1, None,
                                                             None, 0)):
                it = copy.copy(it)
                it.a2 = q.a2
                corps[j] = it
                change = True
        if change:
            if not any(x in _lus(it) for it in corps):
                del corps[k]
            return True
    return False

def _promouvoir(F, h, e) -> bool:
    corps = F.fn.body
    region = range(h + 1, e + 1)
    if any(isinstance(corps[k], Call) for k in region):
        return False
    if any(isinstance(corps[k], (Label, Branch)) for k in range(h + 1, e)):
        return False
    lab_pos = {it.target: j for j, it in enumerate(corps) if isinstance(it, Label)}
    if any(isinstance(b, Branch) and lab_pos.get(b.target, len(corps)) <= h
           for b in corps[e + 1:]):
        return False
    adresses = {it.a1.raw for it in corps if isinstance(it, Quad)
                and it.op == "ADDR" and it.a1 is not None and it.a1.kind in _VAR}
    cands = [_ecrit(corps[k]) for k in region] \
        + [r for k in region for r in _lus(corps[k])]
    for p in dict.fromkeys(cands):
        if not p or not p.startswith("P") or p in adresses:
            continue
        try:
            n = int(p[1:])
        except ValueError:
            continue
        if not 0 < n <= len(F.fn.params):
            continue
        typ = F.fn.params[n - 1].type_
        if any(p in _lus(corps[j]) or _ecrit(corps[j]) == p
               for j in range(e + 1, len(corps))):
            continue
        _reecrire_param(F, p, typ, h, region)
        return True
    return False

def _reecrire_param(F, p, typ, pre, region):
    corps = F.fn.body
    ik = F.local(typ)

    def r_(o):
        if o is None:
            return o
        if o.kind == OperandKind.PARAM and o.raw == p:
            return parse_operand(ik)
        if o.kind == OperandKind.DEREF and o.base is not None \
                and o.base.kind == OperandKind.PARAM and o.base.raw == p:
            return parse_operand("*" + ik)
        return o

    neuf = []
    for j, it in enumerate(corps):
        if j == pre:
            neuf.append(Quad("=", parse_operand(ik), parse_operand(p),
                             parse_operand(F.temp(typ)), 0))
        if j in region and isinstance(it, Quad):
            it = copy.copy(it)
            it.a1, it.a2, it.re = r_(it.a1), r_(it.a2), r_(it.re)
        neuf.append(it)
    F.fn.body = neuf

def invariants_fonction(fn, mod=None):
    f2 = copy.copy(fn)
    f2.body = list(fn.body)
    f2.temps = dict(fn.temps)
    f2.locals = list(fn.locals)
    F = _FonctionInv(f2, mod)
    faits_lab = {}
    for _ in range(32):
        change = False
        for h, e in _boucles(f2.body):
            lab = f2.body[h].target
            faits = {h: faits_lab.get(lab, 0)}
            if _une_boucle(F, h, e, faits):
                faits_lab[lab] = faits[h]
                change = True
                break
        if not change:
            break
    if not os.environ.get("V2_NO_CONST_LOCALE"):
        for _ in range(16):
            if not any(_constantes(F, h, e) for h, e in _boucles(f2.body)):
                break
    if not os.environ.get("V2_NO_PROMOTION_PARAM"):
        for _ in range(8):
            if not any(_promouvoir(F, h, e) for h, e in _boucles(f2.body)):
                break
    return f2
