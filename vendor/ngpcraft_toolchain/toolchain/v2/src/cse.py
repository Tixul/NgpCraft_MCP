from __future__ import annotations

import os as _os_genv
if _os_genv.name == "nt":
    _GENV_DATA = _os_genv.environ._data

    def _genv(cle, defaut=None):
        return _GENV_DATA.get(cle, defaut)
else:
    _genv = _os_genv.environ.get

import copy

from tac_parser import (Branch, Call, CallArg, FuncEnd, Label, LocalDecl,
                        Operand, OperandKind, Quad, parse_operand)

_PURS = {"+", "-", "*", "<<", ">>", "&", "|", "^"}
_ECRIT_A1 = {"=", "+=", "-=", "*=", "/=", "%=", "&=", "|=", "^=", "<<=", ">>="}
_IMM = (OperandKind.IMM_U, OperandKind.IMM_LU, OperandKind.IMM_L,
        OperandKind.IMM_RAW)

def _operandes(it):
    if isinstance(it, Quad):
        return [o for o in (it.a1, it.a2, it.re) if o is not None]
    if isinstance(it, Branch):
        return [it.cond] if it.cond is not None else []
    if isinstance(it, CallArg):
        return [it.arg]
    if isinstance(it, Call):
        return [o for o in (it.result, it.callee) if o is not None]
    return []

def _feuilles_temps(o: Operand):
    if o is None:
        return []
    if o.kind == OperandKind.TEMP:
        return [o]
    if o.kind == OperandKind.DEREF and o.base is not None:
        return _feuilles_temps(o.base)
    return []

def _ecrits(it):
    if isinstance(it, Quad):
        out = []
        if it.op in _ECRIT_A1 and it.a1 is not None:
            out.append(it.a1)
        if it.re is not None and it.re.kind != OperandKind.EMPTY \
                and not (out and out[0].raw == it.re.raw):
            out.append(it.re)
        return out
    if isinstance(it, Call) and it.result is not None:
        return [it.result]
    return []

def _ecrits_de(it) -> set:
    return {o.raw for o in _ecrits(it) if o.kind == OperandKind.TEMP}

def _lectures(it):
    ecrits = {id(o) for o in _ecrits(it)}
    re_non_lu = isinstance(it, Quad) and not _genv("V2_NO_CSE_RE_NON_LU")
    out = []
    for o in _operandes(it):
        if o.kind == OperandKind.DEREF:
            out += [(t, "deref") for t in _feuilles_temps(o)]
        elif o.kind == OperandKind.TEMP and id(o) not in ecrits \
                and not (re_non_lu and o is it.re):
            out.append((o, it))
    return out

import os as _os_re

def _lus_de(it) -> set:
    return {t.raw for t, _ in _lectures(it)}

def _blocs(corps):
    debuts = {0}
    for i, it in enumerate(corps):
        if isinstance(it, Label):
            debuts.add(i)
        if isinstance(it, (Branch, FuncEnd)) and i + 1 < len(corps):
            debuts.add(i + 1)
    ordre = sorted(debuts)
    blocs = [(d, (ordre[k + 1] if k + 1 < len(ordre) else len(corps)))
             for k, d in enumerate(ordre)]
    etiq = {}
    for b, (d, f) in enumerate(blocs):
        for i in range(d, f):
            if isinstance(corps[i], Label):
                etiq[corps[i].target] = b
    succ = {b: set() for b in range(len(blocs))}
    for b, (d, f) in enumerate(blocs):
        der = corps[f - 1] if f > d else None
        if isinstance(der, Branch):
            if der.target in etiq:
                succ[b].add(etiq[der.target])
            if der.kind != "jmp" and b + 1 < len(blocs):
                succ[b].add(b + 1)
        elif isinstance(der, FuncEnd):
            pass
        elif b + 1 < len(blocs):
            succ[b].add(b + 1)
    return blocs, succ

class _CSE:
    def __init__(self, fn):
        self.fn = fn
        corps = fn.body
        self.adresses = set()
        self.defs = {}
        for it in corps:
            if isinstance(it, Quad) and it.op == "ADDR" and it.a1 is not None \
                    and it.a1.kind in (OperandKind.LOCAL, OperandKind.PARAM):
                self.adresses.add(it.a1.raw)
            for d in _ecrits(it):
                if d.kind == OperandKind.TEMP:
                    self.defs[d.raw] = self.defs.get(d.raw, 0) + 1
        self.canon = {}
        self.cand = {}

    def racine(self, r):
        while r in self.canon:
            r = self.canon[r]
        return r

    def _feuille_sure(self, o):
        if o is None or o.kind == OperandKind.EMPTY:
            return True
        if o.kind in _IMM or o.kind == OperandKind.TEMP:
            return True
        if o.kind in (OperandKind.LOCAL, OperandKind.PARAM):
            return o.raw not in self.adresses
        return False

    def _v(self, o):
        return self.racine(o.raw) if o.kind == OperandKind.TEMP else o.raw

    def _cle(self, q: Quad):
        typ = self.fn.temps.get(q.re.index) if q.re is not None \
            and q.re.kind == OperandKind.TEMP else None
        if typ is None or self.defs.get(q.re.raw, 0) != 1:
            return None
        if q.op == "=":
            if q.a1 is None or q.a1.raw != q.re.raw:
                return None
            if not self._feuille_sure(q.a2) or q.a2.kind == OperandKind.EMPTY:
                return None
            return ("=", self._v(q.a2), typ)
        if q.op == "ADDR":
            if q.a1 is None or q.a1.kind not in (OperandKind.LOCAL,
                                                 OperandKind.PARAM,
                                                 OperandKind.SYMBOL):
                return None
            return ("ADDR", q.a1.raw, typ)
        if q.op in _PURS:
            if not (self._feuille_sure(q.a1) and self._feuille_sure(q.a2)):
                return None
            return (q.op, self._v(q.a1), self._v(q.a2), typ)
        return None

    @staticmethod
    def _lit(cle, raw):
        return raw in cle[1:-1]

    def _tuer(self, dispo: dict, it):
        for d in _ecrits(it):
            if d.kind in (OperandKind.LOCAL, OperandKind.PARAM):
                for k in [k for k in dispo if self._lit(k, d.raw)]:
                    del dispo[k]

    def un_tour(self) -> bool:
        corps = self.fn.body
        blocs, succ = _blocs(corps)
        pred = {b: set() for b in succ}
        for b, ss in succ.items():
            for s in ss:
                pred[s].add(b)
        TOUT = None
        sortie = {b: TOUT for b in succ}

        def entree_de(b):
            if b == 0 or not pred[b]:
                return {}
            ps = [sortie[p] for p in pred[b] if sortie[p] is not TOUT]
            if not ps:
                return {}
            e = dict(ps[0])
            for p in ps[1:]:
                e = {k: v for k, v in e.items() if p.get(k) == v}
            return e

        def parcourt(b, dispo, noter):
            d, f = blocs[b]
            for i in range(d, f):
                it = corps[i]
                k = self._cle(it) if isinstance(it, Quad) else None
                self._tuer(dispo, it)
                if k is None:
                    continue
                if k in dispo and dispo[k] != it.re.raw:
                    if noter and i not in self.cand:
                        self.cand[i] = dispo[k]
                        self.canon[it.re.raw] = dispo[k]
                elif k not in dispo:
                    dispo[k] = self.racine(it.re.raw)
            return dispo

        change, tours = True, 0
        while change:
            change = False
            tours += 1
            if tours > 4 * len(blocs) + 16:
                self.abandon = True
                return False
            for b in range(len(blocs)):
                s = parcourt(b, entree_de(b), False)
                if s != sortie[b]:
                    sortie[b] = s
                    change = True
        avant = len(self.cand)
        for b in range(len(blocs)):
            parcourt(b, entree_de(b), True)
        return len(self.cand) != avant

    def retenus(self) -> set:
        corps = self.fn.body
        idx_def = {}
        for i, it in enumerate(corps):
            for r in _ecrits_de(it):
                idx_def[r] = i
        lecteurs = {}
        for i, it in enumerate(corps):
            for t, ctx in _lectures(it):
                lecteurs.setdefault(t.raw, []).append((i, ctx))
        garde = set(self.cand)

        def sur(i, ctx):
            if ctx == "deref" or i in garde:
                return True
            it = corps[i]
            if isinstance(it, Quad) and it.op in ("+", "-"):
                autre = it.a2 if it.a1 is not None and it.a1.kind == OperandKind.TEMP \
                    and it.a2 is not None and it.a2.kind in _IMM else None
                return autre is not None
            return False

        change = True
        while change:
            change = False
            for i in list(garde):
                r = corps[i].re.raw
                if not all(sur(j, ctx) for j, ctx in lecteurs.get(r, [])):
                    garde.discard(i)
                    change = True
        return garde

    def appliquer(self, garde: set):
        corps = self.fn.body
        renomme = {corps[i].re.raw: self.racine(self.cand[i]) for i in garde}

        def racine_physique(r):
            return renomme.get(r, r)

        def ren(o):
            if o is None:
                return o
            if o.kind == OperandKind.TEMP and o.raw in renomme:
                n = copy.copy(o)
                n.raw = racine_physique(o.raw)
                n.index = int(n.raw[1:])
                return n
            if o.kind == OperandKind.DEREF and o.base is not None:
                nb = ren(o.base)
                if nb is not o.base:
                    n = copy.copy(o)
                    n.base = nb
                    n.raw = "*" + nb.raw
                    return n
            return o

        neuf = []
        for i, it in enumerate(corps):
            if i in garde:
                continue
            if isinstance(it, Quad):
                it = Quad(it.op, ren(it.a1), ren(it.a2), ren(it.re), it.line)
            elif isinstance(it, Branch):
                it = Branch(it.kind, ren(it.cond), it.target)
            elif isinstance(it, CallArg):
                it = CallArg(ren(it.arg))
            elif isinstance(it, Call):
                it = copy.copy(it)
                it.callee = ren(it.callee)
            neuf.append(it)
        self.fn.body = neuf

    def appliquer_local(self, garde: set):
        corps = self.fn.body
        idx_def = {}
        for i, it in enumerate(corps):
            for r in _ecrits_de(it):
                idx_def[r] = i
        _lect = [_lectures(it) for it in corps]
        _lu_valeur = {}
        for it, ls in zip(corps, _lect):
            for t, ctx in ls:
                if ctx != "deref":
                    _lu_valeur.setdefault(t.raw, []).append(it)
        _memo_adr = {}

        def issue_d_addr(t, prof=0):
            i = idx_def.get(t)
            if i is None or prof > 8:
                return True
            q = corps[i]
            if not isinstance(q, Quad) or q.op == "ADDR":
                return True
            return any(issue_d_addr(o.raw, prof + 1) for o in (q.a1, q.a2)
                       if o is not None and o.kind == OperandKind.TEMP
                       and o.raw != t)

        def contient_mul(t, prof=0):
            i = idx_def.get(t)
            if i is None or prof > 8:
                return False
            q = corps[i]
            if not isinstance(q, Quad):
                return False
            if q.op == "*":
                k = q.a2.index if q.a2 is not None and q.a2.kind in _IMM \
                    else None
                if k is None or k <= 0 or k & (k - 1):
                    return True
            return any(contient_mul(o.raw, prof + 1) for o in (q.a1, q.a2)
                       if o is not None and o.kind == OperandKind.TEMP
                       and o.raw != t)

        def absorbee(t, prof=0):
            for q in corps:
                if prof < 8 and isinstance(q, Quad) and q.op == "=" \
                        and q.a2 is not None and q.a2.raw == t \
                        and q.a1 is not None and q.a1.kind == OperandKind.TEMP \
                        and absorbee(q.a1.raw, prof + 1):
                    return True
                if isinstance(q, Quad) and q.op in ("+", "-") \
                        and any(o is not None and o.raw == t
                                for o in (q.a1, q.a2)):
                    autre = q.a2 if q.a1 is not None and q.a1.raw == t else q.a1
                    if autre is not None and autre.kind == OperandKind.TEMP \
                            and issue_d_addr(autre.raw):
                        return True
                    if prof < 8 and q.re is not None \
                            and q.re.kind == OperandKind.TEMP \
                            and q.re.raw != t and absorbee(q.re.raw, prof + 1):
                        return True
            return False

        def deplacement(t):
            i = idx_def.get(t)
            q = corps[i] if i is not None else None
            return isinstance(q, Quad) and q.op in ("+", "-") \
                and any(o is not None and o.kind in _IMM for o in (q.a1, q.a2))

        import os as _os
        _v = _genv("V2_CSE_ADRESSE", "")
        _no = _genv("V2_NO_CSE_ADRESSE", "")
        if _no == "1" or (bool(_no) and self.fn.name in _no.split(",")):
            _adr = False
        elif _v and _v != "1":
            _adr = self.fn.name in _v.split(",")
        else:
            _adr = True

        def adresse_pleine(r):
            if r not in _memo_adr:
                _memo_adr[r] = _adresse_pleine(r)
            return _memo_adr[r]

        def _adresse_pleine(r):
            i = idx_def.get(r)
            q = corps[i] if i is not None else None
            if not (isinstance(q, Quad) and q.op == "+"):
                return False
            ops = [o for o in (q.a1, q.a2)
                   if o is not None and o.kind == OperandKind.TEMP]

            def addr_direct(o):
                j = idx_def.get(o.raw)
                return j is not None and isinstance(corps[j], Quad) \
                    and corps[j].op == "ADDR" and corps[j].a1 is not None \
                    and corps[j].a1.kind == OperandKind.SYMBOL
            def base_imbriquee(o, prof=0):
                if addr_direct(o):
                    return True
                j = idx_def.get(o.raw)
                q2 = corps[j] if j is not None else None
                if prof > 6 or not isinstance(q2, Quad):
                    return False
                if q2.op == "=" and q2.a2 is not None \
                        and q2.a2.kind == OperandKind.TEMP:
                    return base_imbriquee(q2.a2, prof + 1)
                if q2.op == "+":
                    return any(base_imbriquee(x, prof + 1) for x in (q2.a1, q2.a2)
                               if x is not None and x.kind == OperandKind.TEMP)
                return False
            _imbr = not _genv("V2_NO_CSE_ADRESSE_IMBRIQUEE")
            if _imbr and len(ops) == 2 and any(base_imbriquee(o) for o in ops) \
                    and contient_mul(r):
                pass
            elif not (len(ops) == 2 and any(addr_direct(o) for o in ops)
                      and any(contient_mul(o.raw) for o in ops
                              if not addr_direct(o))):
                return False
            for it in _lu_valeur.get(r, ()):
                if not (isinstance(it, Quad) and it.op == "+"
                        and any(o is not None and o.kind in _IMM
                                for o in (it.a1, it.a2))):
                    return False
            return True

        _n_max = int(_genv("V2_CSE_ADRESSE_N", "-1"))
        _vues: list = []

        _np = _genv("V2_NO_CSE_PRODUIT_INDEX", "")
        _prod = not (_np == "1" or (bool(_np) and self.fn.name in _np.split(",")))

        def produit_d_index(r):
            i = idx_def.get(r)
            q = corps[i] if i is not None else None
            if not (isinstance(q, Quad) and q.op == "*" and q.a2 is not None
                    and q.a2.kind in _IMM):
                return False
            k = q.a2.index
            if k is None or k <= 0 or not (k & (k - 1)):
                return False
            lecteurs = [it for it in corps if isinstance(it, Quad)
                        and any(o is not None and o.raw == r
                                for o in (it.a1, it.a2))]
            if not lecteurs:
                return False
            for it in lecteurs:
                if it.op != "+" or it.re is None:
                    return False
                autre = it.a2 if it.a1 is not None and it.a1.raw == r else it.a1
                if autre is None or autre.kind != OperandKind.TEMP:
                    return False
                j = idx_def.get(autre.raw)
                if j is None or not isinstance(corps[j], Quad) \
                        or corps[j].op not in ("*", "<<"):
                    return False
            return True

        def groupe_ok(r):
            if _adr and adresse_pleine(r):
                if r not in _vues:
                    _vues.append(r)
                return _n_max < 0 or _vues.index(r) < _n_max
            if _prod and produit_d_index(r):
                return True
            return not issue_d_addr(r) and contient_mul(r) \
                and not absorbee(r) and not deplacement(r)
        for _i in sorted(garde):
            groupe_ok(self.racine(self.cand[_i]))
        _vues.sort(key=lambda r: idx_def.get(r, 0))
        garde = {i for i in garde if groupe_ok(self.racine(self.cand[i]))}
        if _adr and _genv("V2_CSE_ADRESSE_TRACE"):
            print(f"[cse_adresse] {self.fn.name} : {len(_vues)} racines",
                  [(r, idx_def.get(r)) for r in _vues])
        lu_hors = set()
        for i, it in enumerate(corps):
            if i in garde:
                continue
            for t, _ctx in _lect[i]:
                lu_hors.add(t.raw)

        def copie_simple(q):
            return q.op == "=" and q.a2 is not None \
                and q.a2.kind in (OperandKind.LOCAL, OperandKind.PARAM) + _IMM

        n_temp = max(list(self.fn.temps) + [0])
        n_local = max([l.index for l in self.fn.locals] + [0])
        locaux = {}
        apres = {}
        remplace = {}
        for i in sorted(garde):
            q = corps[i]
            r = q.re.raw
            if r not in lu_hors:
                remplace[i] = None
                continue
            if copie_simple(q):
                remplace[i] = q
                continue
            racine = self.racine(self.cand[i])
            if racine not in idx_def:
                remplace[i] = q
                continue
            if racine not in locaux:
                typ = self.fn.temps.get(int(racine[1:]))
                n_local += 1
                self.fn.locals.append(LocalDecl(n_local, f"__cse{n_local}",
                                                typ, 1, 1))
                locaux[racine] = f"I{n_local}"
                n_temp += 1
                self.fn.temps[n_temp] = typ
                apres.setdefault(idx_def[racine], []).append(Quad(
                    "=", parse_operand(locaux[racine]), parse_operand(racine),
                    parse_operand(f"T{n_temp}"), q.line))
            remplace[i] = Quad("=", q.re, parse_operand(locaux[racine]),
                               q.re, q.line)
        neuf = []
        for i, it in enumerate(corps):
            if i in remplace:
                if remplace[i] is not None:
                    neuf.append(remplace[i])
            else:
                neuf.append(it)
            neuf.extend(apres.get(i, ()))
        if _adr:
            neuf = _sans_calculs_morts(neuf)
        self.fn.body = neuf
        return bool(locaux)

def _pur_vers_temp(it) -> bool:
    if not isinstance(it, Quad) or it.re is None \
            or it.re.kind != OperandKind.TEMP:
        return False
    lus = [o for o in (it.a1, it.a2) if o is not None]
    if any(o.kind in (OperandKind.DEREF, OperandKind.SYMBOL) for o in lus
           if not (it.op == "ADDR")):
        return False
    if it.op == "=":
        return it.a1 is not None and it.a1.raw == it.re.raw
    return it.op in _PURS or it.op == "ADDR"

def _sans_calculs_morts(corps):
    while True:
        lus = set()
        for it in corps:
            for t, _ctx in _lectures(it):
                lus.add(t.raw)
        neuf = [it for it in corps
                if not (_pur_vers_temp(it) and it.re.raw not in lus)]
        if len(neuf) == len(corps):
            return corps
        corps = neuf

def cse_fonction(fn, local: bool = False):
    f2 = copy.copy(fn)
    f2.body = list(fn.body)
    if local:
        f2.temps = dict(fn.temps)
        f2.locals = list(fn.locals)
    c = _CSE(f2)
    for _ in range(16):
        if not c.un_tour():
            break
    if getattr(c, "abandon", False):
        return copy.copy(fn)
    garde = c.retenus()
    if garde:
        if local:
            if not c.appliquer_local(garde):
                f2.body = list(fn.body)
        else:
            c.appliquer(garde)
    return f2
