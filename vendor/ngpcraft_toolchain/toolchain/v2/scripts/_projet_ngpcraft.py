import os
import re

class ProjetIllisible(Exception):
    pass

def _env_gmake():
    env = dict(os.environ)
    dossiers = env.get("PATH", "").split(os.pathsep)
    env["PATH"] = os.pathsep.join(
        d for d in dossiers
        if not any(os.path.isfile(os.path.join(d, n)) for n in ("sh.exe", "sh")))
    return env

def libs_par_gmake(proj, surcharges=None):
    import shlex
    import shutil
    import subprocess
    import tempfile
    mk = trouver_makefile(proj)
    gm = shutil.which("gmake") or (
        "C:/t900/BIN/gmake.exe" if os.path.exists("C:/t900/BIN/gmake.exe") else None)
    if mk is None or gm is None:
        return []
    fd, cible = tempfile.mkstemp(suffix=".mk")
    with os.fdopen(fd, "w") as f:
        f.write("zz_libs_v2:\n\t@echo $(LINK_LIBS)\n")
    try:
        r = subprocess.run([gm, "-s", "-f", mk, "-f", cible, "zz_libs_v2",
                            *(surcharges or [])], cwd=proj, env=_env_gmake(),
                           capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return []
    finally:
        os.remove(cible)
    if r.returncode != 0 or not r.stdout.strip():
        return []
    return [p for p in shlex.split(r.stdout.strip().splitlines()[-1], posix=True)
            if p.lower().endswith(".lib")]

def _vars_par_gmake(proj, mk_path):
    import shutil
    import subprocess
    import tempfile
    gm = shutil.which("gmake") or (
        "C:/t900/BIN/gmake.exe" if os.path.exists("C:/t900/BIN/gmake.exe")
        else None)
    if gm is None:
        return None
    fd, cible = tempfile.mkstemp(suffix=".mk")
    with os.fdopen(fd, "w") as f:
        f.write("zz_vars_v2:\n\t@echo $(OBJ_DIR)\n\t@echo $(OBJS)\n"
                "\t@echo $(CDEFS)\n")
    try:
        r = subprocess.run([gm, "-s", "-f", os.path.basename(mk_path),
                            "-f", cible, "zz_vars_v2"], cwd=proj, env=_env_gmake(),
                           capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    finally:
        os.remove(cible)
    lignes = r.stdout.splitlines()
    if r.returncode != 0 or len(lignes) < 3:
        return None
    obj_dir = lignes[0].strip().rstrip("/")
    mods = []
    for o in lignes[1].split():
        if obj_dir and o.startswith(obj_dir + "/"):
            o = o[len(obj_dir) + 1:]
        if o.endswith(".rel"):
            mods.append(o[:-4])
    if not mods:
        return None
    defs, incs = {}, []
    for t in lignes[2].split():
        m = re.match(r"-D(\w+)(?:=(\S*))?$", t)
        if m:
            defs[m.group(1)] = m.group(2) if m.group(2) is not None else "1"
        elif t.startswith("-I"):
            incs.append(t[2:])
    return list(dict.fromkeys(mods)), defs, incs

def taches_ngpcraft(proj):
    mk_path = trouver_makefile(proj)
    if mk_path is None:
        return _taches(proj, modules_auto(proj), _DEFS_BASE.copy(), [])
    mk = open(mk_path, encoding="latin-1").read()

    flags = {m.group(1): m.group(2)
             for m in re.finditer(r"^(\w+)\s*\?=\s*(\S+)", mk, re.M)}
    defs = dict(flags)
    defs.update({"NGP_FAR": "__far", "NGP_NEAR": "__near",
                 "NGPC": "1", "__TLCS900__": "1"})
    for m in re.finditer(r"-D(\w+)(?:=(\S+))?", mk):
        v = m.group(2) or "1"
        v = re.sub(r"\$\((\w+)\)", lambda r: flags.get(r.group(1), ""), v)
        defs[m.group(1)] = v

    mods, stack = [], []
    for line in mk.splitlines():
        s = line.strip()
        m = re.match(r"ifneq \(\$\(strip \$\((\w+)\)\),0\)", s)
        if m:
            stack.append(flags.get(m.group(1), "0") != "0")
            continue
        if s.startswith("ifneq") or s.startswith("ifeq"):
            stack.append(True)
            continue
        if s == "endif":
            if stack:
                stack.pop()
            continue
        if ".rel:" in s:
            continue
        if all(stack):
            for rel in re.findall(r"\$\(OBJ_DIR\)/([\w/]+)\.rel", s):
                mods.append(rel)

    if not mods:
        for line in mk.splitlines():
            s_ = line.strip()
            if ".rel:" in s_ or s_.startswith(("all:", "clean:", "\t")):
                continue
            m = re.match(r"^([\w/]+)\.rel\s*\\?$", s_)
            if m:
                mods.append(m.group(1))
    if not mods:
        return _taches(proj, modules_auto(proj), defs, [])
    mods = list(dict.fromkeys(mods))

    lu = _vars_par_gmake(proj, mk_path)
    if lu is not None:
        mods, defs_mk, incs_mk = lu
        defs = {"NGP_FAR": "__far", "NGP_NEAR": "__near",
                "NGPC": "1", "__TLCS900__": "1"}
        defs.update(defs_mk)
    else:
        incs_mk = []
    return _taches(proj, mods, defs, incs_mk)

_DEFS_BASE = {"NGP_FAR": "__far", "NGP_NEAR": "__near", "NGPC": "1", "__TLCS900__": "1"}

_MK_COMMUNS = ("makefile", "Makefile", "GNUmakefile")
_MK_WINDOWS = ("makefile_win", "makefile.windows", "makefile.win", "Makefile.win",
               "Makefile.windows", "makefile_windows")
_MK_UNIX = ("makefile_linux", "makefile.linux", "Makefile.linux", "makefile_unix",
            "makefile.unix", "makefile_mac", "makefile.mac")

def trouver_makefile(proj):
    noms = _MK_COMMUNS + (_MK_WINDOWS + _MK_UNIX if os.name == "nt" else _MK_UNIX + _MK_WINDOWS)
    return next((os.path.join(proj, n) for n in noms
                 if os.path.isfile(os.path.join(proj, n))), None)

_HORS_AUTO = {"build", "bin", "obj", "out", "__pycache__"}

def modules_auto(proj):
    racine = os.path.join(proj, "src")
    recursif = os.path.isdir(racine)
    if not recursif:
        racine = proj
    trouves = []
    for d, dirs, fs in os.walk(racine):
        dirs[:] = sorted(x for x in dirs if not x.startswith(".") and x not in _HORS_AUTO)
        for f in sorted(fs):
            if f.lower().endswith((".c", ".asm")):
                trouves.append(os.path.join(d, f))
        if not recursif:
            break
    if not trouves:
        raise ProjetIllisible("aucune source (.c / .asm) trouvée")

    def _porte_entete(p):
        if not p.lower().endswith(".c"):
            return False
        try:
            t = open(p, encoding="latin-1").read()
        except OSError:
            return False
        return "LICENSED BY SNK" in t or re.search(r'#\s*include\s*"carthdr\.h"', t) is not None
    tete = [p for p in trouves if _porte_entete(p)][:1]
    ordre = tete + [p for p in trouves if p not in tete]
    mods = []
    for p in ordre:
        rel = os.path.relpath(os.path.splitext(p)[0], proj).replace("\\", "/")
        if rel not in mods:
            mods.append(rel)
    return mods

def _taches(proj, mods, defs, incs_mk):

    incs = [os.path.join(proj, p) for p in
            ("src", "src/core", "src/gfx", "src/fx", "src/audio",
             "GraphX", "sound", "optional")]
    incs = [p for p in incs if os.path.isdir(p)]
    for p in incs_mk:
        p = os.path.join(proj, p)
        if os.path.isdir(p) and p not in incs:
            incs.append(p)
    for d, _, fs in os.walk(proj):
        if any(f.endswith(".h") for f in fs) and d not in incs:
            incs.append(d)

    taches = []
    for rel in mods:
        csrc = os.path.join(proj, rel + ".c")
        asrc = os.path.join(proj, rel + ".asm")
        if os.path.exists(csrc):
            taches.append((csrc, tuple(incs), dict(defs),
                           os.path.basename(rel) + "_c"))
        elif os.path.exists(asrc):
            taches.append((asrc, (), {}, ""))
        else:
            raise ProjetIllisible(f"{rel}: SOURCE INTROUVABLE")
    return mods, taches
