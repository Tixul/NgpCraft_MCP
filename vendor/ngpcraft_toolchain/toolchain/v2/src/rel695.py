from __future__ import annotations

from dataclasses import dataclass, field

MB = 0xE0
ME = 0xE1
AS = 0xE2
AD = 0xEC
NI = 0xF0
ATN = 0xF1
LIB_ENTREE = 0xF8
LIB_DEFINIT = 0xE8
LIB_IMPORTE = 0xE9
LIB_FIN = 0xF9

LETTRE_W = 0xD7
LETTRE_N = 0xCE

class RelError(Exception):
    pass

class Flux:

    def __init__(self, data: bytes, pos: int = 0):
        self.d = data
        self.pos = pos

    def octet(self) -> int:
        if self.pos >= len(self.d):
            raise RelError("fin de fichier prematuree a 0x%x" % self.pos)
        v = self.d[self.pos]
        self.pos += 1
        return v

    def voir(self) -> "int | None":
        return self.d[self.pos] if self.pos < len(self.d) else None

    def nombre(self) -> int:
        v = self.octet()
        if v < 0x80:
            return v
        if (v & 0xF0) == 0x80:
            n = v & 0x0F
        elif v == 0xDE:
            n = 1
        elif v == 0xDF:
            n = 2
        else:
            raise RelError("nombre invalide 0x%02x a 0x%x" % (v, self.pos - 1))
        out = 0
        for _ in range(n):
            out = out * 0x100 + self.octet()
        return out

    def longueur(self) -> int:
        v = self.octet()
        if v < 0x80:
            return v
        if (v & 0xF0) != 0xD0:
            raise RelError("longueur invalide 0x%02x a 0x%x"
                           % (v, self.pos - 1))
        n = 1 if v == 0xDE else 2
        out = 0
        for _ in range(n):
            out = out * 0x100 + self.octet()
        return out

    def chaine(self) -> str:
        n = self.longueur()
        brut = self.d[self.pos:self.pos + n]
        if len(brut) != n:
            raise RelError("chaine tronquee a 0x%x" % self.pos)
        self.pos += n
        return brut.decode("latin-1")

    def attendre(self, valeur: int, quoi: str) -> None:
        v = self.octet()
        if v != valeur:
            raise RelError("%s : attendu 0x%02x, lu 0x%02x a 0x%x"
                           % (quoi, valeur, v, self.pos - 1))

@dataclass
class Module:
    nom: str
    offset: int

@dataclass
class Bibliotheque:
    nom: str
    modules: list = field(default_factory=list)
    symboles: dict = field(default_factory=dict)
    imports: dict = field(default_factory=dict)

def _entete_module(data: bytes, pos: int) -> "tuple[str, str, int] | None":
    if data[pos:pos + 1] != bytes([MB]):
        return None
    try:
        f = Flux(data, pos + 1)
        proc = f.chaine()
        nom = f.chaine()
    except RelError:
        return None
    if not proc.isprintable() or not nom.isprintable():
        return None
    return proc, nom, f.pos

def lire_bibliotheque(data: bytes) -> Bibliotheque:
    tete = _entete_module(data, 0)
    if tete is None or tete[0] != "LIBRARY":
        raise RelError("ce n'est pas une bibliotheque (pas de MB \"LIBRARY\")")
    bib = Bibliotheque(nom=tete[1])

    pos = tete[2]
    while pos < len(data):
        t = _entete_module(data, pos)
        if t is not None and t[0] == "T900":
            bib.modules.append(Module(nom=t[1], offset=pos))
        pos += 1

    debuts = {m.offset for m in bib.modules}

    f = Flux(data, tete[2])
    fin_index = min(debuts) if debuts else len(data)
    while f.pos < fin_index:
        t = f.octet()
        if t != LIB_ENTREE:
            continue
        if f.pos < len(data) and data[f.pos] != 0x14:
            continue
        f.attendre(0x14, "entree de bibliotheque")
        f.nombre()
        f.nombre()
        offset = f.nombre()
        f.nombre()
        definis: list = []
        importes: list = []
        while True:
            t = f.octet()
            if t == LIB_FIN:
                break
            if t == LIB_DEFINIT:
                f.nombre()
                definis.append(f.chaine())
            elif t == LIB_IMPORTE:
                f.nombre()
                importes.append(f.chaine())
            else:
                raise RelError(
                    "entree de bibliotheque : 0x%02x inattendu a 0x%x "
                    "(attendu 0xE8 defini / 0xE9 importe / 0xF9 fin)"
                    % (t, f.pos - 1))
        if offset not in debuts:
            raise RelError(
                "l'index designe 0x%x pour %s, qui n'est pas un debut de "
                "module (%s)" % (offset, definis,
                                 ", ".join(hex(x) for x in sorted(debuts))))
        for nom in definis:
            bib.symboles[nom] = offset
        for nom in importes:
            bib.imports.setdefault(offset, []).append(nom)
    return bib

def modules_de(data: bytes) -> "list[Module]":
    tete = _entete_module(data, 0)
    if tete is not None and tete[0] == "T900":
        return [Module(nom=tete[1], offset=0)]
    return lire_bibliotheque(data).modules

ST = 0xE6
SA = 0xE7
SB = 0xE5
LD = 0xE4
NI_SYM = 0xE8
NX_SYM = 0xE9

VAR_I = 0xC9
VAR_L = 0xCC
VAR_N = 0xCE
VAR_P = 0xD0
VAR_R = 0xD2
VAR_S = 0xD3
VAR_W = 0xD7
VAR_X = 0xD8

PLUS = 0xA5
MOINS = 0xA6
ET = 0xB0
BITS = 0xB3
BORNES = 0xB9

RELOC_DEBUT = 0xBC
RELOC_FIN = 0xBD
RELOC2_DEBUT = 0xBA
RELOC2_FIN = 0xBB

REPETER = 0xF7
LD2 = 0xED

RELOC_TAILLE_DEFAUT = 4

@dataclass
class Terme:
    constante: int = 0
    base: "tuple | None" = None
    transfo: "tuple | None" = None

    def _brut(self) -> "int | None":
        return self.constante if self.base is None else None

    def applique(self, transfo: tuple) -> "Terme":
        v = self._brut()
        if v is not None and self.transfo is None:
            if transfo[0] == "et":
                return Terme(v & transfo[1])
            deb, fin = transfo[1], transfo[2]
            return Terme((v >> deb) & ((1 << (fin - deb + 1)) - 1))
        if self.transfo is not None:
            raise RelError("deux transformations sur la meme valeur")
        return Terme(self.constante, self.base, transfo)

    def __add__(self, autre: "Terme") -> "Terme":
        if self.base is not None and autre.base is not None:
            raise RelError("expression a deux bases relogeables")
        return Terme(self.constante + autre.constante,
                     self.base if self.base is not None else autre.base)

    def __sub__(self, autre: "Terme") -> "Terme":
        if autre.base is None:
            return Terme(self.constante - autre.constante, self.base)
        if self.base is not None and self.base[0] == "X"                 and autre.base[0] == "P":
            return Terme(self.constante - autre.constante,
                         ("X-P", self.base[1], autre.base[1]))
        if self.base == autre.base:
            return Terme(self.constante - autre.constante, None)
        raise RelError("soustraction de bases non prise en charge : %r - %r"
                       % (self.base, autre.base))

@dataclass
class Relocation:
    offset: int
    taille: int
    valeur: "Terme"
    relative: bool = False

@dataclass
class Section:
    index: int
    nom: str = ""
    lettres: str = ""
    alignement: int = 1
    taille: int = 0
    octets: bytearray = field(default_factory=bytearray)
    relocations: list = field(default_factory=list)
    curseur: int = 0
    ecrits: set = field(default_factory=set)

    def ecrire(self, brut: bytes) -> int:
        if len(self.octets) < self.curseur:
            self.octets += bytes(self.curseur - len(self.octets))
        debut = self.curseur
        fin = debut + len(brut)
        if fin > len(self.octets):
            self.octets += bytes(fin - len(self.octets))
        self.octets[debut:fin] = brut
        self.ecrits.update(range(debut, fin))
        self.curseur = fin
        return debut

@dataclass
class ModuleLu:
    nom: str
    sections: dict = field(default_factory=dict)
    publics: dict = field(default_factory=dict)
    externes: dict = field(default_factory=dict)
    sommaire: dict = field(default_factory=dict)
    noms_internes: dict = field(default_factory=dict)
    noms_externes: dict = field(default_factory=dict)

def lire_expression(f: Flux, attendus: int = 1):
    pile: list = []
    while True:
        t = f.voir()
        if t is None:
            break
        if t < 0x80 or (t & 0xF0) == 0x80 or t in (0xDE, 0xDF):
            pile.append(Terme(f.nombre()))
            continue
        if t in (VAR_R, VAR_X, VAR_I, VAR_P, VAR_S, VAR_L, VAR_N):
            f.octet()
            n = f.nombre()
            if t == VAR_R:
                pile.append(Terme(0, ("R", n)))
            elif t == VAR_X:
                pile.append(Terme(0, ("X", n)))
            elif t == VAR_P:
                pile.append(Terme(0, ("P", n)))
            elif t in (VAR_I, VAR_N):
                pile.append(Terme(0, ("I" if t == VAR_I else "N", n)))
            else:
                raise RelError(
                    "variable '%s' non prise en charge dans une expression "
                    "(a 0x%x)" % (chr(ord("A") + t - 0xC1), f.pos - 1))
            continue
        if t in (PLUS, MOINS):
            f.octet()
            if len(pile) < 2:
                raise RelError("expression : pile vide a 0x%x" % (f.pos - 1))
            b = pile.pop()
            a = pile.pop()
            pile.append(a + b if t == PLUS else a - b)
            continue
        if t == ET:
            f.octet()
            if len(pile) < 2:
                raise RelError("expression : pile vide a 0x%x" % (f.pos - 1))
            masque = pile.pop()
            if masque.base is not None:
                raise RelError("masque relogeable a 0x%x" % (f.pos - 1))
            pile.append(pile.pop().applique(("et", masque.constante)))
            continue
        if t == BORNES:
            f.octet()
            if len(pile) < 4:
                raise RelError("verification de domaine : %d termes a 0x%x "
                               "(forme a 4 bornes non prise en charge)"
                               % (len(pile), f.pos - 1))
            del pile[-3:]
            continue
        if t == BITS:
            f.octet()
            if len(pile) < 3:
                raise RelError("expression : pile vide a 0x%x" % (f.pos - 1))
            fin = pile.pop()
            deb = pile.pop()
            if fin.base is not None or deb.base is not None:
                raise RelError("bornes de bits relogeables a 0x%x"
                               % (f.pos - 1))
            pile.append(pile.pop().applique(
                ("bits", deb.constante, fin.constante)))
            continue
        break
    if attendus is None:
        return pile
    if len(pile) != attendus:
        raise RelError("expression mal formee (%d termes, %d attendus) a 0x%x"
                       % (len(pile), attendus, f.pos))
    return pile[0] if attendus == 1 else pile

def _sauter_expression(f: Flux) -> None:
    lire_expression(f)

def lire_module(data: bytes, debut: int = 0) -> ModuleLu:
    tete = _entete_module(data, debut)
    if tete is None or tete[0] != "T900":
        raise RelError("pas d'en-tete de module T900 a 0x%x" % debut)
    mod = ModuleLu(nom=tete[1])
    f = Flux(data, tete[2])

    f.attendre(AD, "description d'adresse")
    f.nombre()
    f.nombre()
    f.octet()

    while f.voir() == AS:
        pos_av = f.pos
        f.octet()
        if f.voir() != VAR_W:
            f.pos = pos_av
            break
        f.octet()
        n = f.nombre()
        mod.sommaire[n] = lire_expression(f).constante

    for cle, lecteur in ((2, _partie_sections), (3, _partie_symboles),
                         (5, _partie_donnees)):
        off = mod.sommaire.get(cle)
        if off is None:
            continue
        lecteur(Flux(data, debut + off), mod)
    return mod

def _partie_sections(f: Flux, mod: ModuleLu) -> None:
    while True:
        t = f.voir()
        if t == ST:
            f.octet()
            n = f.nombre()
            sec = mod.sections.setdefault(n, Section(index=n))
            lettres = ""
            while f.voir() is not None and 0xC1 <= f.voir() <= 0xDA:
                lettres += chr(ord("A") + f.octet() - 0xC1)
            sec.lettres = lettres
            sec.nom = f.chaine()
        elif t == SA:
            f.octet()
            n = f.nombre()
            mod.sections.setdefault(n, Section(index=n)).alignement = f.nombre()
        elif t == AS:
            f.octet()
            v = f.octet()
            n = f.nombre()
            val = lire_expression(f)
            if v == VAR_S:
                mod.sections.setdefault(n, Section(index=n)).taille = \
                    val.constante
        else:
            return

def _partie_symboles(f: Flux, mod: ModuleLu) -> None:
    noms = mod.noms_internes
    while True:
        t = f.voir()
        if t == NI_SYM:
            f.octet()
            idx = f.nombre()
            noms[idx] = f.chaine()
        elif t == NX_SYM:
            f.octet()
            idx = f.nombre()
            nom = f.chaine()
            mod.externes[idx] = nom
            mod.noms_externes[idx] = nom
        elif t == ATN:
            f.octet()
            f.octet()
            f.nombre()
            f.nombre()
            f.nombre()
            while f.voir() is not None and (f.voir() < 0x80
                                            or (f.voir() & 0xF0) == 0x80
                                            or f.voir() in (0xDE, 0xDF)):
                f.nombre()
        elif t == AS:
            f.octet()
            v = f.octet()
            idx = f.nombre()
            val = lire_expression(f)
            if v == VAR_I and idx in noms:
                mod.publics[noms[idx]] = val
        else:
            return

def _partie_donnees(f: Flux, mod: ModuleLu) -> None:
    courante = None
    repetition = 1
    while True:
        t = f.voir()
        if t == SB:
            f.octet()
            courante = f.nombre()
            mod.sections.setdefault(courante, Section(index=courante))
            repetition = 1
        elif t == REPETER:
            f.octet()
            repetition = f.nombre()
        elif t == LD2:
            f.octet()
            k = f.nombre()
            if courante is None:
                raise RelError("octets hors de toute section a 0x%x" % f.pos)
            brut = f.d[f.pos:f.pos + k]
            if len(brut) != k:
                raise RelError("octets tronques a 0x%x" % f.pos)
            f.pos += k
            mod.sections[courante].ecrire(brut * repetition)
            repetition = 1
        elif t == AS:
            f.octet()
            var = f.octet()
            n = f.nombre()
            val = lire_expression(f)
            if var == VAR_P:
                sec = mod.sections.setdefault(n, Section(index=n))
                if val.base is not None and val.base != ("R", n):
                    raise RelError("compteur de programme sur une autre base : "
                                   "%r a 0x%x" % (val.base, f.pos))
                sec.curseur = val.constante
                courante = n
        elif t == LD:
            f.octet()
            if courante is None:
                raise RelError("octets hors de toute section a 0x%x" % f.pos)
            sec = mod.sections[courante]
            while True:
                b = f.voir()
                if b is None or b >= 0xC0:
                    repetition = 1
                    break
                if b < 0x85:
                    k = f.nombre()
                    brut = f.d[f.pos:f.pos + k]
                    if len(brut) != k:
                        raise RelError("octets tronques a 0x%x" % f.pos)
                    f.pos += k
                    sec.ecrire(brut * repetition)
                    repetition = 1
                    continue
                if b in (RELOC_DEBUT, RELOC2_DEBUT):
                    f.octet()
                    val, taille = _reloc(f, b)
                    debut = sec.ecrire(bytes(taille) * repetition)
                    sec.relocations.append(
                        Relocation(offset=debut, taille=taille, valeur=val,
                                   relative=(b == RELOC2_DEBUT)))
                    repetition = 1
                    continue
                raise RelError("element de donnees 0x%02x inattendu a 0x%x"
                               % (b, f.pos))
        else:
            return

def _reloc(f: Flux, ouvrant: int) -> "tuple[Terme, int]":
    pile = lire_expression(f, attendus=None)
    if len(pile) == 2:
        val, taille_t = pile
        if taille_t.base is not None:
            raise RelError("taille de relocation relogeable a 0x%x" % f.pos)
        taille = taille_t.constante
    elif len(pile) == 1:
        val, taille = pile[0], RELOC_TAILLE_DEFAUT
    else:
        raise RelError("relocation : %d termes a 0x%x" % (len(pile), f.pos))
    b2 = f.octet()
    if b2 != ouvrant + 1:
        raise RelError("relocation : fermant 0x%02x pour ouvrant 0x%02x a 0x%x"
                       % (b2, ouvrant, f.pos - 1))
    return val, taille

class Environnement:

    def __init__(self, sections: dict, symboles: dict):
        self.sections = sections
        self.symboles = symboles

    def adresse_section(self, module: str, index: int) -> int:
        cle = (module, index)
        if cle not in self.sections:
            raise RelError("section %d de %s sans adresse" % (index, module))
        return self.sections[cle]

    def adresse_symbole(self, nom: str) -> int:
        if nom not in self.symboles:
            raise RelError("symbole '%s' sans adresse" % nom)
        return self.symboles[nom]

def _nom_symbole(mod: ModuleLu, classe: str, index: int) -> str:
    table = mod.noms_externes if classe == "X" else mod.noms_internes
    nom = table.get(index)
    if nom is None:
        raise RelError("symbole %s%d inconnu dans %s" % (classe, index, mod.nom))
    return nom

def resoudre(terme: Terme, mod: ModuleLu, env: Environnement,
             adresse_champ: int) -> int:
    base = terme.base
    if base is None:
        v = terme.constante
    elif base[0] == "R":
        v = env.adresse_section(mod.nom, base[1]) + terme.constante
    elif base[0] in ("I", "N", "X"):
        nom = _nom_symbole(mod, base[0], base[1])
        v = env.adresse_symbole(nom) + terme.constante
    elif base[0] == "X-P":
        nom = _nom_symbole(mod, "X", base[1])
        v = env.adresse_symbole(nom) - adresse_champ + terme.constante
    else:
        raise RelError("base %r non resolue" % (base,))
    if terme.transfo is not None:
        t = terme.transfo
        if t[0] == "et":
            v &= t[1]
        else:
            v = (v >> t[1]) & ((1 << (t[2] - t[1] + 1)) - 1)
    return v

def appliquer(mod: ModuleLu, env: Environnement) -> "dict[int, bytes]":
    out: dict = {}
    for idx, sec in mod.sections.items():
        octets = bytearray(sec.octets)
        base = env.adresse_section(mod.nom, idx) \
            if (mod.nom, idx) in env.sections else None
        for r in sec.relocations:
            if base is None:
                raise RelError("relocation dans une section sans adresse")
            v = resoudre(r.valeur, mod, env, base + r.offset)
            octets[r.offset:r.offset + r.taille] = \
                (v & ((1 << (8 * r.taille)) - 1)).to_bytes(r.taille, "little")
        out[idx] = bytes(octets)
    return out
