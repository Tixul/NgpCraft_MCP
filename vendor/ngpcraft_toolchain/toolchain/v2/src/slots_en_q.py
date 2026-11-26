import os as _os_genv
if _os_genv.name == "nt":
    _GENV_DATA = _os_genv.environ._data

    def _genv(cle, defaut=None):
        return _GENV_DATA.get(cle, defaut)
else:
    _genv = _os_genv.environ.get

import os
if not _genv("V2_NO_ABI_IXIY_APPELANT"):
    os.environ.setdefault("V2_ABI_IXIY_APPELANT", "1")
import re

BASES = ("WA", "BC", "DE", "HL", "IX", "IY")
_R16 = {"WA", "BC", "DE", "HL", "IX", "IY", "IZ"}
_TAILLE = {**{r: 1 for r in ("A", "W", "B", "C", "D", "E", "H", "L", "IXL", "IXH",
                             "IYL", "IYH", "IZL", "IZH")},
           **{r: 2 for r in _R16}, **{"X" + r: 4 for r in _R16}}
for _b in _R16:
    _TAILLE["Q" + _b] = 2
_FAMILLE = {
    "WA": {"XWA", "QWA", "QW", "QA"}, "BC": {"XBC", "QBC", "QB", "QC"},
    "DE": {"XDE", "QDE", "QD", "QE"}, "HL": {"XHL", "QHL", "QH", "QL"},
    "IX": {"XIX", "QIX", "QIXH", "QIXL"}, "IY": {"XIY", "QIY", "QIYH", "QIYL"},
}
_OCTETS_Q = {"WA": ("QW", "QA"), "BC": ("QB", "QC"), "DE": ("QD", "QE"),
             "HL": ("QH", "QL"), "IX": ("QIXH", "QIXL"), "IY": ("QIYH", "QIYL"),
             "IZ": ("QIZH", "QIZL")}
_NOMS_Q = {"Q" + b for b in _OCTETS_Q} | {x for c in _OCTETS_Q.values() for x in c}
_ECRIT_DE_HL = {"ldi", "ldiw", "ldir", "ldirw", "ldd", "lddw", "lddr", "lddrw",
                "cpi", "cpiw", "cpir", "cpirw", "cpd", "cpdw", "cpdr", "cpdrw"}
_ALU = {"add", "adc", "sub", "sbc", "and", "or", "xor"}
_RE_INS = re.compile(r"^\t([a-z]+)(?:\t([^;]*?))?\s*(;.*)?$")
_RE_ETIQ = re.compile(r"^([A-Za-z_.$][\w.$]*):")
_RE_ASM_LIT_XSP = re.compile(r"^\s+ld\s+\(_[A-Za-z_]\w*\)\s*,\s*xsp\s*$", re.I)

def _sans_retour(ins, haut):
    return not any(haut[p] is not None and (
        ins[p][1] in ("ret", "reti", "retd")
        or (ins[p][1] in _SAUTS and ins[p][2] and re.fullmatch(r"_[\w.$]+", ins[p][2][-1])))
        for p in range(len(ins)))

def _asm_lit_xsp(l):
    return bool(_RE_ASM_LIT_XSP.match(l)) and not _coupe("", "V2_NO_ASM_LIT_XSP")

_RE_SLOT = re.compile(r"^\(XSP(?:\+0x([0-9a-f]+))?\)$")
_RE_MEM_LUE = re.compile(r"\(XSP(?:\+0x[0-9a-f]+)?\)")
_RE_IMM = re.compile(r"^-?(?:0x[0-9a-f]+|\d+)$")
_SAUTS = {"j", "jr", "jrl", "jp"}
_FINS = {"ret", "reti", "retd"}
_CONDS = {"t", "f", "eq", "ne", "z", "nz", "lt", "le", "gt", "ge", "ult", "ule",
          "ugt", "uge", "c", "nc", "mi", "pl", "m", "p", "ov", "nov", "pe", "po"}

def _coupe(nom, var):
    v = os.environ.get(var, "")
    return v == "1" or (bool(v) and nom in v.split(","))

def _ops(txt):
    return [o.strip() for o in txt.split(",")] if txt and txt.strip() else []

def _taille_acces(mn, ops, k):
    if mn[-1:] in "bwl" and mn[:-1] in ({"ld", "cp", "push", "pop", "inc", "dec",
                                          "neg", "cpl"} | _ALU):
        return {"b": 1, "w": 2, "l": 4}[mn[-1]]
    if mn in ("mul", "muls", "div", "divs"):
        return {4: 2, 2: 1}.get(_TAILLE.get(ops[0])) if ops else None
    for i, o in enumerate(ops):
        if i != k and o in _TAILLE:
            return _TAILLE[o]
    return None

_R8 = {"A", "W", "C", "B", "E", "D", "L", "H"}

def _forme(mn, ops, k, t=2):
    suf = "w" if t == 2 else "b"
    regs = _R16 if t == 2 else _R8
    base = mn[:-1] if mn[-1:] == suf and mn[:-1] in (
        {"ld", "cp", "push", "inc", "dec"} | _ALU) else mn
    autre = ops[1 - k] if len(ops) == 2 else None
    if base == "ld" and len(ops) == 2:
        if k == 0 and (autre in regs or _RE_IMM.match(autre or "")):
            return False, True, lambda q: f"ld\t{q},{autre}"
        if k == 1 and autre in regs:
            return True, False, lambda q: f"ld\t{autre},{q}"
        return None
    if base == "cp" and len(ops) == 2:
        if k == 1 and autre in regs:
            return True, False, lambda q: f"cp\t{autre},{q}"
        if k == 0 and _RE_IMM.match(autre or ""):
            return True, False, lambda q: f"cp\t{q},{autre}"
        return None
    if base in _ALU and len(ops) == 2:
        if k == 1 and autre in regs:
            return True, False, lambda q: f"{base}\t{autre},{q}"
        if k == 0 and _RE_IMM.match(autre or ""):
            return True, True, lambda q: f"{base}\t{q},{autre}"
        return None
    if base in ("inc", "dec") and t == 1 and len(ops) == 2 and k == 1 \
            and _RE_IMM.match(ops[0]):
        return True, True, lambda q: f"{base}\t{ops[0]},{q}"
    if base == "push" and len(ops) == 1 and t == 2:
        return True, False, lambda q: f"push\t{q}"
    return None

class _Abandon(Exception):
    pass

def _delta_xsp(mn, ops):
    if mn in ("push", "pop") and len(ops) == 1:
        t = _TAILLE.get(ops[0])
        if t is None:
            if ops[0] not in ("SR", "F"):
                raise _Abandon(f"{mn} {ops[0]}")
            t = 2 if ops[0] == "SR" else 1
        return t if mn == "push" else -t
    if mn in ("pushw", "popw"):
        return 2 if mn == "pushw" else -2
    if mn in ("pushb", "popb"):
        return 1 if mn == "pushb" else -1
    if mn in ("pushl", "popl"):
        return 4 if mn == "pushl" else -4
    if mn in ("inc", "dec") and len(ops) == 2 and ops[1] == "XSP":
        n = int(ops[0], 0)
        return -n if mn == "inc" else n
    if mn == "lda" and len(ops) == 2 and ops[0] == "XSP":
        m = re.fullmatch(r"XSP([+-])0x([0-9a-f]+)", ops[1])
        if not m:
            raise _Abandon(f"lda XSP,{ops[1]}")
        n = int(m.group(2), 16)
        return n if m.group(1) == "-" else -n
    if any("XSP" in o and not o.startswith("(") and not
           (mn == "lda" and re.fullmatch(r"XSP(?:\+0x[0-9a-f]+)?", o)) for o in ops):
        raise _Abandon(f"{mn} {','.join(ops)}")
    return None

def loger(lines, nom, candidats, cadre, est_isr):
    if est_isr or not candidats or not cadre or (
            _coupe(nom, "V2_NO_SLOTS_Q") and _coupe(nom, "V2_NO_SLOT_STORE_MORT")):
        return lines
    try:
        return _loger(lines, candidats, cadre, nom)
    except _Abandon:
        return lines

def _loger(lines, candidats, cadre, nom=""):
    ins = []
    debut_bloc = {}
    _sections = not _coupe(nom, "V2_NO_SLOTS_Q_SECTIONS")
    en_code = True
    for i, l in enumerate(lines):
        ms = re.match(r"^\t(\w+)\s+section\b(.*)$", l) if _sections else None
        if ms:
            en_code = ms.group(1) == "f_code" or " code" in ms.group(2)
            continue
        if not en_code:
            continue
        m = _RE_ETIQ.match(l)
        if m:
            debut_bloc[m.group(1)] = len(ins)
            continue
        m = _RE_INS.match(l)
        if m:
            ins.append((i, m.group(1), _ops(m.group(2)), m.group(3) or ""))
        elif _asm_lit_xsp(l):
            continue
        elif l.strip() and not l.lstrip().startswith(";"):
            raise _Abandon(l)
    n = len(ins)
    if not n:
        raise _Abandon("vide")
    succ = [[] for _ in range(n)]
    for p, (_i, mn, ops, _c) in enumerate(ins):
        suivant = [p + 1] if p + 1 < n else []
        if mn in _FINS:
            succ[p] = suivant if ops else []
        elif mn in _SAUTS or mn == "djnz":
            cible = ops[-1] if ops else ""
            cond = mn == "djnz" or (len(ops) == 2 and ops[0] in _CONDS)
            if cible in debut_bloc:
                succ[p] = [debut_bloc[cible]] + (suivant if cond else [])
            elif re.fullmatch(r"_[\w.$]+", cible):
                succ[p] = suivant if cond else []
            else:
                succ[p] = sorted(set(debut_bloc.values())) + (suivant if cond else [])
        else:
            succ[p] = suivant
    haut = [None] * n
    haut[0] = 0
    pile = [0]
    while pile:
        p = pile.pop()
        _i, mn, ops, _c = ins[p]
        d = _delta_xsp(mn, ops)
        apres = haut[p] + (d or 0)
        for s in succ[p]:
            if haut[s] is None:
                haut[s] = apres
                pile.append(s)
            elif haut[s] != apres:
                raise _Abandon("hauteur de pile ambiguë")
    h0 = p_cadre = None
    for p, (_i, mn, ops, _c) in enumerate(ins):
        if (mn == "lda" and ops == ["XSP", f"XSP-0x{cadre:x}"]) or \
                (mn == "dec" and ops == [f"0x{cadre:x}", "XSP"]):
            if haut[p] is None:
                raise _Abandon("cadre inatteignable")
            h0, p_cadre = haut[p] + cadre, p
            break
    if h0 is None:
        raise _Abandon("cadre introuvable")
    cles = {h0 - off for off in candidats}
    texte = []
    for _i, mn, ops, _c in ins:
        if mn in _ECRIT_DE_HL:
            texte.append("XDE XHL")
        texte.append(_RE_MEM_LUE.sub(" ", ",".join(ops)))
    jetons = set(re.findall(r"\b[A-Z][A-Z0-9]*\b", " ".join(texte)))
    bases = [b for b in BASES if not (_FAMILLE[b] & jetons)] \
        if not _coupe(nom, "V2_NO_SLOTS_Q") else []
    sauve_x = {}
    if not _genv("V2_SLOTS_Q_IXIY") \
            and (not _genv("V2_ABI_IXIY_APPELANT")
                 or _genv("V2_NO_ABI_SLOTS_Q_IXIY")):
        if not _coupe(nom, "V2_NO_SLOTS_Q_IXIY_SAUVE"):
            for b in ("IX", "IY"):
                ps = [p for p, x in enumerate(ins) if x[1] == "push" and x[2] == [b]]
                po = [p for p, x in enumerate(ins) if x[1] == "pop" and x[2] == [b]]
                if b in bases and len(ps) == 1 and po and ps[0] < p_cadre \
                        and haut[ps[0]] is not None:
                    sauve_x[b] = ps[0]
        bases = [b for b in bases if b not in ("IX", "IY") or b in sauve_x]
    mention = {}
    if _coupe(nom, "V2_SLOTS_Q_VIE") and not _coupe(nom, "V2_NO_SLOTS_Q")             and not _coupe(nom, "V2_NO_SLOTS_Q_VIE"):
        ixiy_ok = bool(_genv("V2_SLOTS_Q_IXIY")) or (
            bool(_genv("V2_ABI_IXIY_APPELANT"))
            and not _genv("V2_NO_ABI_SLOTS_Q_IXIY"))
        for b in BASES:
            if b in bases or (b in ("IX", "IY") and not ixiy_ok):
                continue
            mention[b] = [p for p, (_i, mn, ops, _c) in enumerate(ins)
                          if (_FAMILLE[b] & set(re.findall(
                              r"\b[A-Z][A-Z0-9]*\b", _RE_MEM_LUE.sub(" ", ",".join(ops)))))
                          or (mn in _ECRIT_DE_HL and b in ("DE", "HL"))
                          or (mn == "mula" and b in ("DE", "HL", "IX"))
                          or haut[p] is None]
    qvive = {}
    for b in mention:
        fam = _FAMILLE[b]
        gen, tue = [False] * n, [False] * n
        for p, (_i, mn, ops, _c) in enumerate(ins):
            jet = set(re.findall(r"\b[A-Z][A-Z0-9]*\b", ",".join(ops)))
            src = set(re.findall(r"\b[A-Z][A-Z0-9]*\b", ",".join(ops[1:])))
            if mn in ("ld", "lda", "pop") and ops and ops[0] in ("X" + b, "Q" + b) \
                    and not (fam & src):
                tue[p] = True
            elif mn in ("extz", "exts") and ops == ["X" + b]:
                tue[p] = True
            elif (fam & jet) or (mn in _ECRIT_DE_HL and b in ("DE", "HL")) \
                    or (mn == "mula" and b in ("DE", "HL", "IX")) \
                    or (mn in _FINS and b == "HL"):
                gen[p] = True
        lin, lout = [False] * n, [False] * n
        change = True
        while change:
            change = False
            for p in range(n - 1, -1, -1):
                o = any(lin[s] for s in succ[p])
                i_ = gen[p] or (o and not tue[p])
                if o != lout[p] or i_ != lin[p]:
                    lout[p], lin[p] = o, i_
                    change = True
        qvive[b] = [p for p in range(n) if lin[p] or lout[p]]
    iz = None
    if not _coupe(nom, "V2_NO_SLOTS_Q") and not _coupe(nom, "V2_NO_SLOTS_QIZ"):
        pushs = [p for p, x in enumerate(ins) if x[1] == "push"
                 and x[2] in (["IZ"], ["XIZ"])]
        pops = [p for p, x in enumerate(ins) if x[1] == "pop"
                and x[2] in (["IZ"], ["XIZ"])]
        autres = set()
        for p, (_i, mn, ops, _c) in enumerate(ins):
            if p not in pushs and p not in pops:
                autres |= set(re.findall(r"\b[A-Z][A-Z0-9]*\b",
                                         _RE_MEM_LUE.sub(" ", ",".join(ops))))
        _sr = not pops and _sans_retour(ins, haut) \
            and not _coupe(nom, "V2_NO_CADRE_SANS_RETOUR")
        if len(pushs) == 1 and (pops or _sr) and pushs[0] < p_cadre \
                and haut[pushs[0]] is not None \
                and not ({"XIZ", "QIZ", "QIZH", "QIZL"} & autres) \
                and all(ins[p][2] == ins[pushs[0]][2] for p in pops):
            iz = (pushs[0], 4 if ins[pushs[0]][2] == ["XIZ"] else 2)
    morts = set()
    acces = {}
    for p, (_i, mn, ops, _c) in enumerate(ins):
        if haut[p] is None:
            continue
        for k, o in enumerate(ops):
            if mn == "lda" and k == 1 and o.startswith("XSP") \
                    and ops[0] != "XSP":
                m = re.fullmatch(r"XSP(?:\+0x([0-9a-f]+))?", o)
                cle = haut[p] - (int(m.group(1), 16) if m and m.group(1) else 0)
                morts |= {cle, cle + 1} & cles
                continue
            m = _RE_SLOT.match(o)
            if not m:
                if "XSP" in o and o.startswith("("):
                    raise _Abandon(f"accès pile non suivi : {o}")
                continue
            cle = haut[p] - (int(m.group(1), 16) if m.group(1) else 0)
            t = _taille_acces(mn, ops, k)
            touchees = set(range(cle - (t or 4) + 1, cle + 1))
            vises = {c for c in cles if {c, c - 1} & touchees}
            if not vises:
                continue
            if t not in (1, 2) or vises != {cle} or p in acces:
                morts |= vises
                continue
            f = _forme(mn, ops, k, t)
            acces[p] = (cle, f[0], f[1], f[2], t) if f else \
                (cle, True, None, None, t)
    vives = cles - morts
    acces = {p: a for p, a in acces.items() if a[0] in vives}
    if not acces:
        raise _Abandon("aucun emplacement logeable")

    def toiles_et_vie(acc):
        rin = [set() for _ in range(n)]
        rin[0] = {("E", c) for c in vives}
        rout = [None] * n
        travail = list(range(n))
        while travail:
            p = travail.pop()
            a = acc.get(p)
            o = rin[p]
            if a is not None and a[2] is not False:
                if a[2]:
                    o = {d for d in o if _cle_def(d, acc) != a[0]}
                o = o | {("D", p)}
            if o != rout[p]:
                rout[p] = o
                for s in succ[p]:
                    nv = rin[s] | o
                    if nv != rin[s]:
                        rin[s] = nv
                        travail.append(s)
        parent = {p: p for p in acc}

        def racine(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x
        lu_avant = set()
        for p, a in acc.items():
            if not a[1]:
                continue
            for d in rin[p]:
                if _cle_def(d, acc) != a[0]:
                    continue
                if d[0] == "E":
                    lu_avant.add(p)
                else:
                    parent[racine(d[1])] = racine(p)
        toile = {p: racine(p) for p in acc}
        membres = {}
        for p, w in toile.items():
            membres.setdefault(w, []).append(p)
        use = [set() for _ in range(n)]
        dfn = [set() for _ in range(n)]
        for p, a in acc.items():
            if a[1]:
                use[p].add(toile[p])
            if a[2]:
                dfn[p].add(toile[p])
        vin = [set() for _ in range(n)]
        vout = [set() for _ in range(n)]
        change = True
        while change:
            change = False
            for p in range(n - 1, -1, -1):
                o = set()
                for s in succ[p]:
                    o |= vin[s]
                i_ = use[p] | (o - dfn[p])
                if o != vout[p] or i_ != vin[p]:
                    vout[p], vin[p] = o, i_
                    change = True
        return toile, membres, {toile[p] for p in lu_avant}, vout, dfn, vin

    toile, membres, lus_avant, vout, dfn, vin = toiles_et_vie(acces)
    retirees = set()
    if not _coupe(nom, "V2_NO_SLOT_STORE_MORT"):
        retirees = {p for p, a in acces.items()
                    if a[2] and not a[1] and toile[p] not in vout[p]}
        entrees = set(debut_bloc.values())
        for p, a in sorted(acces.items()):
            if not a[1] or a[2] is not False or ins[p][1] != "ld":
                continue
            j = p + 1
            while j < n and j not in entrees:
                q = acces.get(j)
                if q is None or ins[j][1] not in ("ld", "ldw", "ldb") or q[1] \
                        or not q[2]:
                    break
                if q[0] == a[0]:
                    if ins[j][1] == "ld" and ins[j][2][1] == ins[p][2][0]:
                        retirees.add(j)
                    break
                j += 1
    if retirees:
        acces = {p: a for p, a in acces.items() if p not in retirees}
        toile, membres, lus_avant, vout, dfn, vin = toiles_et_vie(acces)
    appels = [p for p, x in enumerate(ins) if x[1] in ("cal", "calr", "call")]
    swis = [p for p, x in enumerate(ins) if x[1] == "swi"]
    traverse = set().union(*(vout[p] for p in appels))
    interdit = set().union(*(vout[p] for p in swis))
    logeables = {}
    for w, ps in membres.items():
        ts = {acces[p][4] for p in ps}
        if w in lus_avant or w in interdit or len(ts) != 1 \
                or any(acces[p][3] is None for p in ps):
            continue
        if ts == {1} and _coupe(nom, "V2_NO_SLOTS_Q_OCTET"):
            continue
        logeables[w] = ts.pop()
    conflit = {w: set() for w in logeables}
    for p in range(n):
        vv = (vout[p] | dfn[p]) & set(logeables)
        for a in vv:
            conflit[a] |= vv - {a}
    q_de, cases_de = {}, {}

    def libres_vie(w):
        return [b for b, ps in mention.items()
                if not any(w in vin[p] or w in vout[p] for p in ps)
                and not any(w in vin[p] or w in vout[p] for p in qvive[b])]

    def colorier(w, cands):
        pris = set().union(*(cases_de[v] for v in conflit[w] if v in cases_de))
        for b in cands:
            haut_b, bas_b = _OCTETS_Q[b]
            if logeables[w] == 2:
                if not ({haut_b, bas_b} & pris):
                    q_de[w], cases_de[w] = "Q" + b, {haut_b, bas_b}
                    return
                continue
            libre = [x for x in (bas_b, haut_b) if x not in pris]
            if libre:
                q_de[w], cases_de[w] = libre[0], {libre[0]}
                return
    ordre = sorted(logeables, key=lambda w: (-len(membres[w]), w))
    if mention:
        for w in ordre:
            if w not in traverse:
                colorier(w, list(bases) + libres_vie(w))
        if iz:
            for w in ordre:
                if w not in q_de:
                    colorier(w, ["IZ"])
    else:
        for w in ordre:
            colorier(w, ([] if w in traverse else list(bases)) + (["IZ"] if iz else []))
    if not q_de and not retirees:
        raise _Abandon("rien à faire")
    from asm900.encoder import encode_line, Unsupported
    out = list(lines)
    for p in retirees:
        out[ins[p][0]] = None
    for p, a in acces.items():
        if toile[p] not in q_de:
            continue
        i, _mn, _o, com = ins[p]
        neuf = "\t" + a[3](q_de[toile[p]])
        try:
            encode_line(neuf.strip().replace("\t", " "))
        except Unsupported as e:
            raise _Abandon(f"encodage {neuf.strip()} : {e}")
        out[i] = neuf + (f"\t{com}" if com else "")
    elargis = []
    if iz and iz[1] == 2 and any(v.startswith("QIZ") for v in q_de.values()):
        elargis.append(("IZ", haut[iz[0]]))
    for b, p_b in sauve_x.items():
        if any(v.startswith("Q" + b) for v in q_de.values()):
            elargis.append((b, haut[p_b]))
    h_av = h0 - cadre
    cadre_vide = cadre > 0 and not _coupe(nom, "V2_NO_CADRE_VIDE")
    liberations = []
    if cadre_vide:
        for p, (i, mn, ops, com) in enumerate(ins):
            if haut[p] is None or p == p_cadre or out[i] is None:
                continue
            d = _delta_xsp(mn, ops)
            if d is not None and d < 0 and haut[p] >= h0 and haut[p] + d < h0:
                if d == -cadre and haut[p] == h0 and mn in ("inc", "lda"):
                    liberations.append(i)
                    continue
                cadre_vide = False
                break
            if mn == "lda" and ops and ops[0] == "XSP":
                continue
            for m in re.finditer(r"(?<![\w-])XSP(?:\+0x([0-9a-f]+))?(?![\w-])",
                                 out[i].partition(";")[0]):
                cle = haut[p] - (int(m.group(1), 16) if m.group(1) else 0)
                if h_av < cle <= h0:
                    cadre_vide = False
                    break
            if not cadre_vide:
                break
        cadre_vide = cadre_vide and bool(liberations)
    if cadre_vide:
        out[ins[p_cadre][0]] = None
        for i in liberations:
            out[i] = None
    if elargis or cadre_vide:
        regs = {r for r, _h in elargis}
        for p, (i, mn, ops, com) in enumerate(ins):
            if mn in ("push", "pop") and len(ops) == 1 and ops[0] in regs:
                out[i] = f"\t{mn}\tX{ops[0]}" + (f"\t{com}" if com else "")
                continue
            if haut[p] is None or out[i] is None or "XSP" not in out[i]:
                continue
            corps, _s, reste = out[i].partition(";")

            def decale(m, hp=haut[p]):
                d = int(m.group(1), 16) if m.group(1) else 0
                k = sum(1 for _r, h_a in elargis if hp > h_a and hp - d <= h_a)
                n = d + 2 * k
                if cadre_vide and hp >= h0 and hp - d <= h_av:
                    n -= cadre
                if n == d:
                    return m.group(0)
                return "XSP" if n == 0 else f"XSP+0x{n:x}"
            corps = re.sub(r"(?<![\w-])XSP(?:\+0x([0-9a-f]+))?(?![\w-])",
                           decale, corps)
            out[i] = corps + (_s + reste if _s else "")
    out = [l for l in out if l is not None]
    i = 0
    while i + 1 < len(out):
        a = _RE_INS.match(out[i])
        b = _RE_INS.match(out[i + 1])
        if a and b and a.group(1) == b.group(1) == "ld":
            oa, ob = _ops(a.group(2)), _ops(b.group(2))
            if len(oa) == len(ob) == 2 and oa == ob[::-1] \
                    and oa[1] in _NOMS_Q:
                del out[i + 1]
                continue
        i += 1
    return out

def _cle_def(d, acc):
    return d[1] if d[0] == "E" else acc[d[1]][0]

def compacter_cadre(lines, nom, cadre, objets=None):
    if not cadre or _coupe(nom, "V2_NO_CADRE_COMPACT"):
        return lines
    try:
        return _compacter(lines, cadre, objets or ())
    except _Abandon:
        return lines

def _compacter(lines, cadre, objets=()):
    ins, debut_bloc, en_code = [], {}, True
    for i, l in enumerate(lines):
        ms = re.match(r"^\t(\w+)\s+section\b(.*)$", l)
        if ms:
            en_code = ms.group(1) == "f_code" or " code" in ms.group(2)
            continue
        if not en_code:
            continue
        m = _RE_ETIQ.match(l)
        if m:
            debut_bloc[m.group(1)] = len(ins)
            continue
        m = _RE_INS.match(l)
        if m:
            ins.append((i, m.group(1), _ops(m.group(2)), m.group(3) or ""))
        elif _asm_lit_xsp(l):
            continue
        elif l.strip() and not l.lstrip().startswith(";"):
            raise _Abandon(l)
    n = len(ins)
    if not n:
        raise _Abandon("vide")
    table = sorted({debut_bloc[m] for l in lines if re.match(r"^\t(dw|dd|dl)\t", l)
                    for m in re.findall(r"(L\w+)-", l) if m in debut_bloc})
    succ = [[] for _ in range(n)]
    for p, (_i, mn, ops, _c) in enumerate(ins):
        suivant = [p + 1] if p + 1 < n else []
        if mn in ("dw", "dd", "dl"):
            succ[p] = []
            continue
        if mn in _FINS:
            succ[p] = suivant if ops else []
        elif mn in _SAUTS or mn == "djnz":
            cible = ops[-1] if ops else ""
            cond = mn == "djnz" or (len(ops) == 2 and ops[0] in _CONDS)
            if cible in debut_bloc:
                succ[p] = [debut_bloc[cible]] + (suivant if cond else [])
            elif re.fullmatch(r"_[\w.$]+", cible):
                succ[p] = suivant if cond else []
            else:
                succ[p] = (table or sorted(set(debut_bloc.values()))) + (suivant if cond else [])
        else:
            succ[p] = suivant
    haut = [None] * n
    haut[0] = 0
    pile = [0]
    while pile:
        p = pile.pop()
        _i, mn, ops, _c = ins[p]
        d = _delta_xsp(mn, ops)
        apres = haut[p] + (d or 0)
        for s in succ[p]:
            if haut[s] is None:
                haut[s] = apres
                pile.append(s)
            elif haut[s] != apres:
                raise _Abandon("hauteur de pile ambiguë")
    p_cadre = h0 = None
    for p, (_i, mn, ops, _c) in enumerate(ins):
        if (mn == "lda" and ops == ["XSP", f"XSP-0x{cadre:x}"]) or \
                (mn == "dec" and ops == [f"0x{cadre:x}", "XSP"]):
            if haut[p] is None:
                raise _Abandon("cadre inatteignable")
            p_cadre, h0 = p, haut[p] + cadre
            break
    if p_cadre is None:
        raise _Abandon("cadre introuvable")
    h_av = h0 - cadre
    re_xsp = re.compile(r"(?<![\w-])XSP(?:\+0x([0-9a-f]+))?(?![\w-])")
    utilises = set()
    liberations = []
    acces = []
    for p, (i, mn, ops, com) in enumerate(ins):
        if haut[p] is None or p == p_cadre:
            continue
        d = _delta_xsp(mn, ops)
        if d is not None and d < 0 and haut[p] >= h0 and haut[p] + d < h0:
            if d == -cadre and haut[p] == h0 and mn in ("inc", "lda"):
                liberations.append(p)
                continue
            raise _Abandon("libération du cadre de forme inattendue")
        if mn == "lda" and ops and ops[0] == "XSP":
            continue
        for k, o in enumerate(ops):
            if "XSP" not in o:
                continue
            m = re_xsp.search(o)
            if not m:
                raise _Abandon(o)
            dep = int(m.group(1), 16) if m.group(1) else 0
            cle = haut[p] - dep
            if h_av < cle <= h0:
                if not o.startswith("("):
                    off = h0 - cle
                    obj = next(((oo, tt) for oo, tt in objets if oo <= off < oo + tt), None)
                    if obj is None or _coupe("", "V2_NO_CADRE_COMPACT_OBJETS"):
                        raise _Abandon("adresse d'une case prise")
                    for b in range(obj[0], obj[0] + obj[1]):
                        if b >= cadre:
                            raise _Abandon("objet à cheval sur le haut du cadre")
                        utilises.add(b)
                    continue
                if re.search(r"XSP\+0x[0-9a-f]+[+-]", o) or "XSP+" in o and o.count("+") > 1:
                    raise _Abandon("adressage indexé dans le cadre")
                t = _taille_acces(mn, ops, k)
                if t is None:
                    raise _Abandon(f"taille inconnue : {mn} {','.join(ops)}")
                off = h0 - cle
                for b in range(off, off + t):
                    if b >= cadre:
                        raise _Abandon("accès à cheval sur le haut du cadre")
                    utilises.add(b)
    if not liberations:
        if not _sans_retour(ins, haut) or _coupe("", "V2_NO_CADRE_SANS_RETOUR"):
            raise _Abandon("pas de libération")
    mots = sorted({b // 2 for b in utilises})
    neuf = {w: r for r, w in enumerate(mots)}
    c2 = 2 * len(mots)
    if c2 >= cadre:
        return lines
    delta = cadre - c2
    h0n = h0 - delta
    out = list(lines)

    def alloc(c, signe):
        if c == 0:
            return None
        if signe < 0:
            return f"\tdec\t0x{c:x},XSP" if c <= 8 else f"\tlda\tXSP,XSP-0x{c:x}"
        return f"\tinc\t0x{c:x},XSP" if c <= 8 else f"\tlda\tXSP,XSP+0x{c:x}"

    out[ins[p_cadre][0]] = alloc(c2, -1)
    for p in liberations:
        com = ins[p][3]
        a = alloc(c2, +1)
        out[ins[p][0]] = a + (f"\t{com}" if a and com else "") if a else None
    for p, (i, mn, ops, com) in enumerate(ins):
        if haut[p] is None or out[i] is None or p == p_cadre or p in liberations:
            continue
        if "XSP" not in out[i] or (mn == "lda" and ops and ops[0] == "XSP"):
            continue
        hp = haut[p]
        hpn = hp - delta if hp >= h0 else hp
        corps, _s, reste = out[i].partition(";")

        def decale(m, hp=hp, hpn=hpn):
            dep = int(m.group(1), 16) if m.group(1) else 0
            cle = hp - dep
            if h_av < cle <= h0:
                off = h0 - cle
                off2 = 2 * neuf[off // 2] + (off % 2)
                cle2 = h0n - off2
            elif cle > h0:
                cle2 = cle - delta
            else:
                cle2 = cle
            d2 = hpn - cle2
            if d2 < 0:
                raise _Abandon("déplacement négatif")
            return "XSP" if d2 == 0 else f"XSP+0x{d2:x}"
        corps = re_xsp.sub(decale, corps)
        out[i] = corps + (_s + reste if _s else "")
    return [l for l in out if l is not None]
