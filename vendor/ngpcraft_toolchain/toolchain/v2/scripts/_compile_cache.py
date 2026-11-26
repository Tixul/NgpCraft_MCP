#!/usr/bin/env python3
import hashlib
import re
import os
import sys
from concurrent.futures import ProcessPoolExecutor

ICI = os.path.dirname(os.path.abspath(__file__))
V2 = os.path.normpath(os.path.join(ICI, ".."))
CACHE = os.environ.get("V2_CACHE", r"C:/tmp/v2cache")

def _graine_fixe() -> None:
    if os.environ.get("PYTHONHASHSEED") == "0" or os.environ.get("V2_GRAINE_LIBRE"):
        return
    import __main__
    p = getattr(__main__, "__file__", "") or ""
    if not p.endswith(".py") or "pytest" in p.lower():
        return
    import multiprocessing
    if getattr(__main__, "__name__", "") == "__mp_main__" \
            or multiprocessing.parent_process() is not None:
        return
    import subprocess
    env = dict(os.environ, PYTHONHASHSEED="0")
    raise SystemExit(subprocess.run([sys.executable] + sys.argv, env=env).returncode)

_graine_fixe()

_CLE_COMPILO = None

def _dates_src() -> dict:
    out = {}
    for d, dirs, fs in os.walk(os.path.join(V2, "src")):
        dirs[:] = [x for x in dirs if x != "__pycache__"]
        for f in fs:
            if f.endswith(".py"):
                p = os.path.join(d, f)
                out[p] = os.stat(p).st_mtime_ns
    return out

_DATES_T0 = _dates_src()
_ALERTE_DONNEE = False

def _src_inchange() -> bool:
    global _ALERTE_DONNEE
    if _dates_src() == _DATES_T0:
        return True
    if not _ALERTE_DONNEE:
        _ALERTE_DONNEE = True
        sys.stderr.write("⛔ _compile_cache : src/ modifié depuis le lancement — cache NON écrit" + chr(10))
    return False

def _chemins():
    for p in (V2, os.path.join(V2, "src"), os.path.join(V2, "src", "asm900")):
        if p not in sys.path:
            sys.path.insert(0, p)

def cle_compilateur() -> str:
    global _CLE_COMPILO
    if _CLE_COMPILO is None:
        h = hashlib.sha256()
        src = os.path.join(V2, "src")
        for d, dirs, fs in sorted(os.walk(src)):
            dirs[:] = sorted(x for x in dirs if x != "__pycache__")
            for f in sorted(fs):
                if f.endswith(".py"):
                    p = os.path.join(d, f)
                    h.update(os.path.relpath(p, src).encode())
                    h.update(open(p, "rb").read())
        for k in sorted(os.environ):
            if k.startswith(("V2_", "NGPC_")) \
                    and k not in ("V2_WORKERS", "V2_CACHE", "V2_FONCTIONS_PARALLELES"):
                h.update(f"{k}={os.environ[k]}\0".encode())
        h.update(("PYTHONHASHSEED=%s\0" % os.environ.get(
            "PYTHONHASHSEED", "aleatoire")).encode())
        _CLE_COMPILO = h.hexdigest()[:16]
    return _CLE_COMPILO

def _ecrire_atomique(chemin: str, texte: str) -> None:
    os.makedirs(os.path.dirname(chemin), exist_ok=True)
    tmp = f"{chemin}.{os.getpid()}.tmp"
    with open(tmp, "w", newline="", encoding="latin-1") as f:
        f.write(texte)
    os.replace(tmp, chemin)

def _preparer(args):
    src, incs, defs, nom = args
    _chemins()
    from src.frontend.preprocessor import Preprocessor, PreprocessorConfig
    pp = Preprocessor(PreprocessorConfig(include_paths=list(incs),
                                         use_env_paths=False,
                                         predefined=dict(defs)))
    txt = pp.process(open(src, encoding="latin-1").read(), src)
    h = hashlib.sha256()
    for morceau in (cle_compilateur(), nom, src, txt):
        h.update(morceau.encode("utf-8", "surrogateescape"))
        h.update(b"\0")
    return txt, os.path.join(CACHE, "asm", h.hexdigest()[:32] + ".asm")

def _compiler_vraiment(args, txt, fichier):
    import json
    src, _incs, _defs, nom = args
    from src.frontend.parser import parse
    from src.frontend.sema import analyze
    from src.frontend.codegen import generate
    import module_asm
    ast = parse(txt, src)
    asm = module_asm.tac_to_asm(generate(ast, analyze(ast).symtab), nom)
    if not _src_inchange():
        return asm
    _ecrire_atomique(fichier[:-4] + ".slots.json",
                     json.dumps(module_asm.CARTE_SLOTS_TEMPS))
    _ecrire_atomique(fichier, asm)
    return asm

def _compiler_un(args):
    src = args[0]
    if src.endswith(".asm"):
        return open(src, encoding="latin-1").read().replace("\r\n", "\n"), True
    txt, fichier = _preparer(args)
    if os.path.exists(fichier):
        return open(fichier, encoding="latin-1").read(), True
    return _compiler_vraiment(args, txt, fichier), False

def _carte_un(args):
    import json
    try:
        if args[0].endswith(".asm"):
            return None, "asm fourni : pas de carte"
        txt, fichier = _preparer(args)
        carte = fichier[:-4] + ".slots.json"
        if os.path.exists(fichier) and os.path.exists(carte):
            return (open(fichier, encoding="latin-1").read(),
                    json.load(open(carte, encoding="latin-1")))
        asm = _compiler_vraiment(args, txt, fichier)
        return asm, json.load(open(carte, encoding="latin-1"))
    except Exception as e:
        return None, f"{type(e).__name__}: {str(e)[:120]}"

def cartes_modules(taches, workers=None):
    if not taches:
        return []
    _poser_publics_asm(taches)
    plafond = int(os.environ.get("V2_WORKERS", "0") or 0) or (os.cpu_count() or 4)
    workers = min(workers or plafond, len(taches))
    if workers <= 1:
        return [_carte_un(t) for t in taches]
    import __main__
    fichier = __main__.__dict__.pop("__file__", None)
    try:
        with ProcessPoolExecutor(max_workers=workers) as ex:
            return list(ex.map(_carte_un, taches))
    finally:
        if fichier is not None:
            __main__.__file__ = fichier

def _compiler_tolerant(args):
    try:
        return _compiler_un(args)
    except Exception as e:
        return None, f"{type(e).__name__}: {str(e)[:120]}"

def _poser_publics_asm(taches) -> None:
    pubs = set()
    for t in taches:
        if str(t[0]).lower().endswith(".asm") and os.path.exists(t[0]):
            txt = open(t[0], encoding="latin-1").read()
            noms = re.findall(r"(?im)^\s*public\s+(_\w+)", txt)
            lignes = [l.split(";", 1)[0] for l in txt.splitlines()]
            debuts = {}
            for i, l in enumerate(lignes):
                m = re.match(r"\s*(_\w+)\s*:", l)
                if m and m.group(1) in noms:
                    debuts[m.group(1)] = i
            bornes = sorted(v for k, v in debuts.items()
                            if "__L" not in k) + [len(lignes)]
            for nom in noms:
                if nom not in debuts:
                    pubs.add(nom)
                    continue
                i = debuts[nom]
                fin = next(b for b in bornes if b > i)
                corps = "\n".join(lignes[i + 1:fin])
                if re.search(r"(?i)\b[xq]?i[xy][lh]?\b|\bcall?\b", corps):
                    pubs.add(nom)
    val = ",".join(sorted(pubs))
    if os.environ.get("V2_ASM_PUBLICS", "") != val:
        global _CLE_COMPILO
        if val:
            os.environ["V2_ASM_PUBLICS"] = val
        else:
            os.environ.pop("V2_ASM_PUBLICS", None)
        _CLE_COMPILO = None

def compiler_modules(taches, workers=None, tolerant=False):
    if not taches:
        return []
    os.environ.setdefault("V2_FONCTIONS_PARALLELES", "1")
    _poser_publics_asm(taches)
    f = _compiler_tolerant if tolerant else _compiler_un
    plafond = int(os.environ.get("V2_WORKERS", "0") or 0) or (os.cpu_count() or 4)
    workers = min(workers or plafond, len(taches))
    if workers <= 1:
        return [f(t) for t in taches]
    import __main__
    fichier = __main__.__dict__.pop("__file__", None)
    try:
        with ProcessPoolExecutor(max_workers=workers) as ex:
            return list(ex.map(f, taches))
    finally:
        if fichier is not None:
            __main__.__file__ = fichier

def assembler(asm: str, nom_fichier: str) -> str:
    h = hashlib.sha256((cle_compilateur() + "\0" + nom_fichier + "\0"
                        + asm).encode("utf-8", "surrogateescape"))
    fichier = os.path.join(CACHE, "obj", h.hexdigest()[:32] + ".t9obj")
    if os.path.exists(fichier):
        return open(fichier, encoding="latin-1").read()
    _chemins()
    from asm900.assembler import assemble_to_json
    obj = assemble_to_json(asm, nom_fichier)
    if _src_inchange():
        _ecrire_atomique(fichier, obj)
    return obj
