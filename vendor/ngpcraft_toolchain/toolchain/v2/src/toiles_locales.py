from __future__ import annotations

import copy

from tac_parser import (Branch, Call, CallArg, InlineAsm, LocalDecl, Operand, OperandKind, Quad)
from cfg import build_cfg
from liveness import quad_use_def

def _locaux_de(op, acc):
    if op is None:
        return
    if op.kind == OperandKind.LOCAL:
        acc.add(op.raw)
    elif op.kind == OperandKind.DEREF:
        _locaux_de(op.base, acc)

def _operandes(it):
    if isinstance(it, Quad):
        return [it.a1, it.a2, it.re]
    if isinstance(it, Branch):
        return [it.cond]
    if isinstance(it, CallArg):
        return [it.arg]
    if isinstance(it, Call):
        return [it.result, it.callee]
    return []

def _renommer(op, ren):
    if op is None:
        return None
    if op.kind == OperandKind.LOCAL and op.raw in ren:
        n = ren[op.raw]
        return Operand(kind=OperandKind.LOCAL, index=int(n[1:]), raw=n)
    if op.kind == OperandKind.DEREF and op.base is not None:
        b = _renommer(op.base, ren)
        if b is not op.base:
            return Operand(kind=OperandKind.DEREF, base=b, raw="*" + b.raw)
    return op

class _UF:
    def __init__(self):
        self.p = {}

    def trouver(self, x):
        self.p.setdefault(x, x)
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def unir(self, a, b):
        ra, rb = self.trouver(a), self.trouver(b)
        if ra != rb:
            self.p[max(ra, rb)] = min(ra, rb)

def toiles_fonction(fn):
    body = fn.body
    if any(isinstance(it, InlineAsm) for it in body):
        return fn
    adresses = set()
    for it in body:
        if isinstance(it, Quad) and it.op == "ADDR":
            _locaux_de(it.a1, adresses)
            _locaux_de(it.a2, adresses)
    decl = {f"I{l.index}": l for l in fn.locals}
    candidats = {v for v in decl if v not in adresses}
    if not candidats:
        return fn
    pos = {id(it): i for i, it in enumerate(body)}
    lus, ecrits = {}, {}
    for i, it in enumerate(body):
        u, d = quad_use_def(it)
        u = {v for v in u if v in candidats}
        d = {v for v in d if v in candidats}
        nommees = set()
        for o in _operandes(it):
            _locaux_de(o, nommees)
        for v in nommees & candidats:
            if v not in u and v not in d:
                candidats.discard(v)
        if u:
            lus[i] = u
        if d:
            ecrits[i] = d
    if not candidats:
        return fn
    cfg = build_cfg(fn)
    blocs = []
    for bb in cfg.blocks:
        blocs.append([pos[id(it)] for it in bb.items if id(it) in pos])
    defs_par_bloc_sortie = [dict() for _ in blocs]

    def transfert(b, entree):
        cour = dict(entree)
        for p in blocs[b]:
            for v in ecrits.get(p, ()):
                if v in candidats:
                    cour[v] = frozenset((p,))
        return cour

    entree0 = {v: frozenset((-1,)) for v in candidats}
    ins = [dict() for _ in blocs]
    change = True
    tours = 0
    while change and tours < 200:
        change = False
        tours += 1
        for b, bb in enumerate(cfg.blocks):
            if b == 0:
                e = dict(entree0)
            else:
                e = {}
            for pr in bb.pred:
                for v, s in defs_par_bloc_sortie[pr].items():
                    e[v] = e.get(v, frozenset()) | s
            if b != 0 and not bb.pred:
                e = dict(entree0)
            ins[b] = e
            sortie = transfert(b, e)
            if sortie != defs_par_bloc_sortie[b]:
                defs_par_bloc_sortie[b] = sortie
                change = True
    if change:
        return fn
    uf = _UF()
    for v in candidats:
        uf.trouver((v, -1))
    toile_item = {}
    for b, ps in enumerate(blocs):
        cour = dict(ins[b])
        for p in ps:
            for v in lus.get(p, ()):
                atteint = cour.get(v, frozenset((-1,)))
                ancre = None
                for d in atteint:
                    if ancre is None:
                        ancre = (v, d)
                    else:
                        uf.unir(ancre, (v, d))
                toile_item[(p, v)] = ancre
            for v in ecrits.get(p, ()):
                if (p, v) in toile_item:
                    uf.unir(toile_item[(p, v)], (v, p))
                toile_item[(p, v)] = (v, p)
                cour[v] = frozenset((p,))
    par_var = {}
    for (p, v), r in toile_item.items():
        par_var.setdefault(v, set()).add(uf.trouver(r))
    n_local = max([l.index for l in fn.locals] + [0])
    nom_toile = {}
    for v in sorted(par_var, key=lambda x: int(x[1:])):
        toiles = sorted(par_var[v], key=lambda r: r[1])
        if len(toiles) < 2:
            continue
        garde = uf.trouver((v, -1))
        if garde not in toiles:
            garde = toiles[0]
        for r in toiles:
            if r == garde:
                continue
            n_local += 1
            nom_toile[r] = f"I{n_local}"
    if not nom_toile:
        return fn
    nfn = copy.copy(fn)
    nfn.locals = list(fn.locals)
    for r, nouveau in nom_toile.items():
        d = decl[r[0]]
        nfn.locals.append(LocalDecl(int(nouveau[1:]), d.name, d.type_, d.size, d.scope))
    nb = []
    for p, it in enumerate(body):
        ren = {}
        for v in set(lus.get(p, ())) | set(ecrits.get(p, ())):
            r = uf.trouver(toile_item[(p, v)])
            if r in nom_toile:
                ren[v] = nom_toile[r]
        if not ren:
            nb.append(it)
            continue
        it2 = copy.copy(it)
        if isinstance(it2, Quad):
            it2.a1, it2.a2, it2.re = (_renommer(it.a1, ren), _renommer(it.a2, ren), _renommer(it.re, ren))
        elif isinstance(it2, Branch):
            it2.cond = _renommer(it.cond, ren)
        elif isinstance(it2, CallArg):
            it2.arg = _renommer(it.arg, ren)
        elif isinstance(it2, Call):
            it2.result = _renommer(it.result, ren)
            it2.callee = _renommer(it.callee, ren)
        nb.append(it2)
    nfn.body = nb
    return nfn
