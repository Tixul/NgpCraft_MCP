#!/usr/bin/env python3
"""ngpcraft - build a Neo Geo Pocket (Color) ROM from C and assembly sources.

No Toshiba tool is needed: compiler, assembler and linker are NgpCraft's own.

    ngpcraft new <project_dir>          create a minimal project ("Hello" screen)
    ngpcraft build <project_dir> [-o OUT.ngc] [--size 2M] [VAR=value ...]

The project's makefile (or makefile_win / makefile_linux) gives the list of objects
and the -D defines. Without a makefile, every .c / .asm of src/ (or of the project
folder when there is no src/) is compiled.
"""
import multiprocessing
import os
import re
import sys

VERSION = "0.1.0-alpha"

if getattr(sys, "frozen", False):
    _BASE = os.path.join(getattr(sys, "_MEIPASS", os.path.dirname(sys.executable)), "toolchain")
    V2 = os.path.join(_BASE, "v2")
    TOOLS = os.path.join(_BASE, "tools")
    TEMPLATES = os.path.join(_BASE, "templates")
elif os.path.isdir(os.path.join(os.path.dirname(os.path.abspath(__file__)), "toolchain")):
    _BASE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "toolchain")
    V2 = os.path.join(_BASE, "v2")
    TOOLS = os.path.join(_BASE, "tools")
    TEMPLATES = os.path.join(_BASE, "templates")
else:
    _TC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    V2 = os.path.join(_TC, "NgpCraft_Toolchain_v2")
    TOOLS = os.path.join(_TC, "tools")
    TEMPLATES = os.path.join(_TC, "publication", "templates")

for _p in (TOOLS, os.path.join(V2, "scripts"), os.path.join(V2, "src", "asm900"),
           os.path.join(V2, "src"), V2):
    if _p not in sys.path:
        sys.path.insert(0, _p)

def _usage(code=0):
    print(__doc__.strip())
    print("\nOptions:\n"
          "  -o, --output FILE   output ROM (default: <project>/<OUTPUT_DIR>/<NAME>.ngc,\n"
          "                      read from the project makefile, i.e. bin/main.ngc)\n"
          "  --size SIZE         pad the ROM to SIZE (e.g. 2M); default: next power of two\n"
          "  -j, --jobs N        parallel compile processes (default: up to 4)\n"
          "  -g, --debug         also write <ROM>.ngdbg (C source lines, for the debugger);\n"
          "                      the ROM itself is byte-identical with or without it\n"
          "  VAR=value           makefile variable override (e.g. SYSTEM_LIB=C:/libs/system.lib)\n"
          "  --version           print the version")
    sys.exit(code)

def _fixed_hash_seed():
    if os.environ.get("PYTHONHASHSEED") == "0":
        return
    import subprocess
    env = dict(os.environ, PYTHONHASHSEED="0")
    if getattr(sys, "frozen", False):
        cmd = [sys.executable] + sys.argv[1:]
    else:
        cmd = [sys.executable, os.path.abspath(__file__)] + sys.argv[1:]
    sys.exit(subprocess.run(cmd, env=env).returncode)

def _makefile_var(proj, name, default):
    from _projet_ngpcraft import trouver_makefile
    mk = trouver_makefile(proj)
    if mk is None:
        return default
    try:
        txt = open(mk, encoding="latin-1").read()
    except OSError:
        return default
    m = re.search(rf"(?m)^\s*{name}\s*[:?]?=\s*(\S+)", txt)
    return m.group(1) if m else default

def _parse_size(s):
    m = re.fullmatch(r"(\d+)\s*([kKmM]?)", s.strip())
    if not m:
        raise ValueError(f"bad size: {s}")
    return int(m.group(1)) * {"": 1, "k": 1024, "m": 1 << 20}[m.group(2).lower()]

def build(argv):
    proj = None
    out = None
    size = None
    jobs = None
    debug = False
    overrides = []
    it = iter(argv)
    for a in it:
        if a in ("-o", "--output"):
            out = next(it, None)
        elif a in ("-g", "--debug"):
            debug = True
        elif a == "--size":
            size = _parse_size(next(it, ""))
        elif a in ("-j", "--jobs"):
            jobs = int(next(it, "0"))
        elif a in ("-h", "--help"):
            _usage(0)
        elif "=" in a and not a.startswith("-"):
            overrides.append(a)
        elif proj is None and not a.startswith("-"):
            proj = a
        else:
            print(f"ngpcraft: unknown argument: {a}")
            _usage(2)
    if proj is None:
        _usage(2)
    proj = os.path.abspath(proj)
    if not os.path.isdir(proj):
        print(f"ngpcraft: no such folder: {proj}")
        return 1

    cache_root = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    os.environ.setdefault("V2_CACHE", os.path.join(cache_root, "NgpCraft", "cache", VERSION))
    os.environ["V2_WORKERS"] = str(jobs or min(4, os.cpu_count() or 2))
    if debug:
        os.environ["V2_DEBUG_LIGNES"] = "1"
    else:
        os.environ.pop("V2_DEBUG_LIGNES", None)

    from _projet_ngpcraft import taches_ngpcraft, libs_par_gmake, ProjetIllisible
    from _compile_cache import compiler_modules, assembler
    import t900ld

    name = _makefile_var(proj, "NAME", "main")
    out_dir = _makefile_var(proj, "OUTPUT_DIR", "bin")
    work = os.path.join(proj, "build", "ngpcraft")
    os.makedirs(work, exist_ok=True)
    out = os.path.abspath(out or os.path.join(proj, out_dir, name + ".ngc"))

    try:
        mods, tasks = taches_ngpcraft(proj)
    except ProjetIllisible as e:
        print(f"ngpcraft: cannot read the project: {e}")
        return 1
    seen, pairs = set(), []
    for m, t in zip(mods, tasks):
        if m not in seen:
            seen.add(m)
            pairs.append((m, t))
    mods, tasks = [p[0] for p in pairs], [p[1] for p in pairs]
    os.chdir(proj)
    tasks = [(os.path.relpath(t[0], proj).replace("\\", "/")
              if os.path.isabs(t[0]) and os.path.normcase(t[0]).startswith(os.path.normcase(proj))
              else t[0],) + tuple(t[1:]) for t in tasks]
    print(f"[ngpcraft {VERSION}] {name}: {len(mods)} modules")

    objs, fails = [], []
    for rel, (asm_text, info) in zip(mods, compiler_modules(tasks, tolerant=True)):
        stem = rel.replace("/", "_")
        try:
            if asm_text is None:
                raise RuntimeError(info)
            t9 = assembler(asm_text, stem + ".asm")
        except Exception as e:
            msg = str(info) if asm_text is None else f"{type(e).__name__}: {str(e)[:160]}"
            print(f"  {rel}: FAILED  {msg}")
            fails.append(rel)
            continue
        obj = os.path.join(work, stem + ".t9obj")
        with open(obj, "w", newline="") as f:
            f.write(t9)
        objs.append(obj)
        print(f"  {rel}: ok{' (cached)' if info is True else ''}")
    if fails:
        print(f"ngpcraft: {len(fails)} module(s) failed to compile: {', '.join(fails)}")
        return 3

    libs = [os.path.join(proj, f) for f in sorted(os.listdir(proj)) if f.lower().endswith(".lib")]
    for lib in libs_par_gmake(proj, overrides):
        lib = os.path.normpath(lib if os.path.isabs(lib) else os.path.join(proj, lib))
        if not os.path.exists(lib):
            print(f"ngpcraft: library from the makefile not found: {lib}\n"
                  f"          (override it, e.g.: ngpcraft build <project> SYSTEM_LIB=C:/path/system.lib)")
            return 2
        if os.path.normcase(lib) not in {os.path.normcase(x) for x in libs}:
            libs.append(lib)

    out_bin = os.path.join(work, name + ".bin")
    out_map = os.path.join(work, name + ".map")
    out_dbg_work = os.path.join(work, name + ".ngdbg")
    out_dbg = os.path.splitext(out)[0] + ".ngdbg"
    for stale in (out_dbg_work, out_dbg):
        if os.path.exists(stale):
            os.remove(stale)
    if not t900ld.link(libs + objs, os.path.join(TOOLS, "ngpc.lcf"), out_bin, out_map) \
            or not os.path.exists(out_bin):
        print("ngpcraft: link failed")
        return 2

    rom = bytearray(open(out_bin, "rb").read())
    if not rom[:28].startswith((b" LICENSED BY SNK", b"COPYRIGHT BY SNK")):
        print("ngpcraft: the ROM has no SNK cartridge header: the FIRST source file must\n"
              "          define it (see the main.c created by `ngpcraft new`)")
        return 5
    target = size or (1 << max(17, (len(rom) - 1).bit_length()))
    if target < len(rom):
        print(f"ngpcraft: --size {target} is smaller than the ROM ({len(rom)} bytes)")
        return 2
    rom.extend(b"\xFF" * (target - len(rom)))
    os.makedirs(os.path.dirname(out), exist_ok=True)
    tmp = out + ".tmp"
    with open(tmp, "wb") as f:
        f.write(rom)
    os.replace(tmp, out)
    if debug and os.path.exists(out_dbg_work):
        import shutil
        shutil.copyfile(out_dbg_work, out_dbg + ".tmp")
        os.replace(out_dbg + ".tmp", out_dbg)
        print(f"[ngpcraft] {out_dbg}")
    title = bytes(rom[0x24:0x30]).decode("latin-1", "replace").rstrip()
    print(f"[ngpcraft] {out} ({len(rom) // 1024} KB, title '{title}')")
    return 0

def new(argv):
    import shutil
    if len(argv) != 1 or argv[0].startswith("-"):
        print("usage: ngpcraft new <project_dir>")
        return 2
    dst = os.path.abspath(argv[0])
    if os.path.exists(dst) and os.listdir(dst):
        print(f"ngpcraft: {dst} already exists and is not empty")
        return 1
    src = os.path.join(TEMPLATES, "hello")
    if not os.path.isdir(src):
        print(f"ngpcraft: project template not found: {src}")
        return 1
    shutil.copytree(src, dst, dirs_exist_ok=True)
    print(f"[ngpcraft] new project: {dst}\n"
          f"  build it:  ngpcraft build \"{dst}\"\n"
          f"  the ROM is written to {os.path.join(dst, 'bin', 'main.ngc')}")
    return 0

def main():
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help", "help"):
        _usage(0)
    if args[0] == "--version":
        print(f"ngpcraft {VERSION}")
        return 0
    if args[0] == "new":
        return new(args[1:])
    if args[0] != "build":
        print(f"ngpcraft: unknown command: {args[0]}")
        _usage(2)
    _fixed_hash_seed()
    return build(args[1:])

if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(main())
