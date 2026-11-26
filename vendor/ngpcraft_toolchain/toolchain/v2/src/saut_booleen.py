import copy

from tac_parser import Branch, Label, Operand, OperandKind, Quad

_IMM = (OperandKind.IMM_U, OperandKind.IMM_LU, OperandKind.IMM_L,
        OperandKind.IMM_RAW)

def _operandes(it):
    for nom in ("a1", "a2", "re", "arg", "cond", "result"):
        o = getattr(it, nom, None)
        while isinstance(o, Operand):
            yield o
            o = o.base

def _est_temp(o, t):
    return isinstance(o, Operand) and o.kind == OperandKind.TEMP and o.raw == t

def _ecrit(it, t):
    if not isinstance(it, Quad):
        return _est_temp(getattr(it, "result", None), t)
    if it.op == "=":
        return _est_temp(it.a1, t)
    return _est_temp(it.re, t)

def _valeur_avant(body, k, t, prof=0, vus=None):
    vus = set() if vus is None else vus
    while k >= 0:
        it = body[k]
        if isinstance(it, Label):
            d = k
            while d > 0 and isinstance(body[d - 1], Label):
                d -= 1
            suite = {body[x].target for x in range(d, k + 1)}
            if prof >= 8 or suite & vus:
                return None
            vus |= suite
            vals = set()
            for j, b in enumerate(body):
                if isinstance(b, Branch) and b.target in suite:
                    vals.add(_valeur_avant(body, j - 1, t, prof + 1, vus))
            if d > 0 and not (isinstance(body[d - 1], Branch)
                              and body[d - 1].kind == "jmp"):
                vals.add(_valeur_avant(body, d - 1, t, prof + 1, vus))
            if len(vals) != 1 or None in vals:
                return None
            return vals.pop()
        if isinstance(it, Branch) and it.kind == "jmp":
            return None
        if _ecrit(it, t):
            if isinstance(it, Quad) and it.op == "=" and it.a2.kind in _IMM:
                return it.a2.index
            return None
        k -= 1
    return None

def _candidats(body):
    lus, ecrits, tests = {}, {}, {}
    for i, it in enumerate(body):
        for o in _operandes(it):
            if o.kind == OperandKind.TEMP:
                lus.setdefault(o.raw, []).append(i)
        if isinstance(it, Quad) and it.op == "=" \
                and it.a1.kind == OperandKind.TEMP:
            ecrits.setdefault(it.a1.raw, []).append(i)
    out = []
    for t, idx in ecrits.items():
        if not all(isinstance(body[i], Quad) and body[i].op == "="
                   and body[i].a2.kind in _IMM for i in idx):
            continue
        lect = [i for i in lus.get(t, []) if i not in idx]
        ok = bool(lect)
        sites = []
        for i in lect:
            q = body[i]
            if not (isinstance(q, Quad) and q.op in ("!=", "==")
                    and _est_temp(q.a1, t) and q.a2.kind in _IMM
                    and q.a2.index == 0 and q.re.kind == OperandKind.TEMP
                    and i + 1 < len(body) and isinstance(body[i + 1], Branch)
                    and body[i + 1].kind in ("true", "false")
                    and _est_temp(body[i + 1].cond, q.re.raw)
                    and lus.get(q.re.raw, []) == [i, i + 1]):
                ok = False
                break
            sites.append(i)
        if ok:
            out.append((t, sites))
    return out

def _un_site(body, t, p, neuf_label):
    q, br = body[p], body[p + 1]
    r = p
    while r > 0 and isinstance(body[r - 1], Label):
        r -= 1
    if r == p:
        return False
    run = {body[k].target for k in range(r, p)}
    def destination(v):
        vrai = (v != 0) if q.op == "!=" else (v == 0)
        pris = vrai if br.kind == "true" else not vrai
        return br.target if pris else None
    preds = []
    for k, it in enumerate(body):
        if isinstance(it, Branch) and it.target in run and not (r <= k < p):
            v = _valeur_avant(body, k - 1, t)
            if v is None:
                return False
            preds.append((k, v))
    chute = None
    if r > 0 and not (isinstance(body[r - 1], Branch)
                      and body[r - 1].kind == "jmp"):
        v = _valeur_avant(body, r - 1, t)
        if v is None:
            return False
        chute = v
    apres = neuf_label()
    for k, v in preds:
        d = destination(v)
        body[k] = copy.copy(body[k])
        body[k].target = br.target if d is not None else apres
    body[p:p + 2] = [Label(apres)]
    if chute is not None and destination(chute) is not None:
        body.insert(r, Branch("jmp", None, br.target))
    return True

class _SansModule:
    pass

_SANS_MODULE = _SansModule()

def saut_booleen_fonction(fn, mod=None):
    f2 = copy.copy(fn)
    body = list(fn.body)
    f2.body = body
    porteur = mod if mod is not None else _SANS_MODULE

    def neuf_label():
        n = getattr(porteur, "_saut_booleen_n", 7000000)
        porteur._saut_booleen_n = n + 1
        return n

    traites = set()
    for _ in range(64):
        fait = False
        for t, sites in _candidats(body):
            for p in sorted(sites, reverse=True):
                if _un_site(body, t, p, neuf_label):
                    fait = True
                    traites.add(t)
                    break
            if fait:
                break
        if not fait:
            break
    if not traites:
        return f2
    def _ecriture_const(it):
        return isinstance(it, Quad) and it.op == "=" \
            and it.a1.kind == OperandKind.TEMP and it.a1.raw in traites \
            and it.a2.kind in _IMM
    encore_lus = set()
    for it in body:
        if _ecriture_const(it):
            continue
        for o in _operandes(it):
            if o.kind == OperandKind.TEMP and o.raw in traites:
                encore_lus.add(o.raw)
    f2.body = body = [it for it in body
                      if not (_ecriture_const(it) and it.a1.raw not in encore_lus)]
    return f2
