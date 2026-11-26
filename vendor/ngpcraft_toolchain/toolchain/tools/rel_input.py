from __future__ import annotations

import os
import sys

_ICI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_ICI, "..", "NgpCraft_Toolchain_v2", "src"))

from rel695 import (
    RelError, lire_bibliotheque, lire_module, modules_de,
)

_TYPE = {"CP": "code", "CR": "romdata", "CD": "data"}

def _nom_section(mod, index: int) -> "str | None":
    sec = mod.sections.get(index)
    return sec.nom if sec is not None else None

def _patch(mod, r) -> dict:
    base = r.valeur.base
    if base is None:
        genre, cible = "const", None
    elif base[0] == "R":
        genre, cible = "sec", _nom_section(mod, base[1])
        if cible is None:
            raise RelError("relocation vers la section %d, absente de %s"
                           % (base[1], mod.nom))
    elif base[0] in ("I", "N"):
        genre, cible = "sym", mod.noms_internes.get(base[1])
    elif base[0] == "X":
        genre, cible = "sym", mod.noms_externes.get(base[1])
    elif base[0] == "X-P":
        genre, cible = "sym-pc", mod.noms_externes.get(base[1])
    else:
        raise RelError("base %r non convertible" % (base,))
    if genre != "const" and cible is None:
        raise RelError("relocation vers un symbole sans nom dans %s" % mod.nom)
    return {
        "offset": r.offset,
        "ptype": "IEEE",
        "taille": r.taille,
        "relative": r.relative,
        "genre": genre,
        "cible": cible,
        "constante": r.valeur.constante,
        "transfo": r.valeur.transfo,
    }

def modules_charges(chemin: str) -> list:
    data = open(chemin, "rb").read()
    if chemin.lower().endswith(".lib"):
        bib = lire_bibliotheque(data)
        mods = [(m.nom, lire_module(data, m.offset)) for m in bib.modules]
    else:
        mods = [(m.nom, lire_module(data, m.offset)) for m in modules_de(data)]

    out = []
    for nom_mod, mod in mods:
        publics = set(mod.publics)
        symboles = {}
        sym_secs = {}
        for nom, terme in mod.publics.items():
            symboles[nom] = terme.constante
            if terme.base is not None and terme.base[0] == "R":
                s = _nom_section(mod, terme.base[1])
                if s:
                    sym_secs[nom] = s.lower()
        sections = []
        for sec in mod.sections.values():
            octets = bytes(sec.octets)
            if len(octets) < sec.taille:
                octets += bytes(sec.taille - len(octets))
            sections.append({
                "name": sec.nom,
                "stype": _TYPE.get(sec.lettres, "code"),
                "org": None,
                "displacement": "large",
                "data": octets.hex(),
                "patches": [_patch(mod, r) for r in sec.relocations],
                "align": max(1, sec.alignement),
                "ecrits": sorted(sec.ecrits),
            })
        externs = {n: 0 for n in mod.externes.values()}
        etiquette = "%s(%s)" % (os.path.basename(chemin), nom_mod)
        out.append((etiquette, publics, externs, symboles, sections, sym_secs))
    return out

def symboles_offerts(chemin: str) -> dict:
    data = open(chemin, "rb").read()
    bib = lire_bibliotheque(data)
    ordre = {m.offset: i for i, m in enumerate(bib.modules)}
    return {nom: ordre[off] for nom, off in bib.symboles.items()}
