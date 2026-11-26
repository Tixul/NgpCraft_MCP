#!/usr/bin/env python3

import argparse
import json
import re
import sys
import os
from dataclasses import dataclass, field
from typing import Optional

@dataclass
class ObjSection:
    name: str
    stype: str
    org: Optional[int]
    displacement: str
    data: bytearray
    patches: list
    source: str
    obj_file: str
    align: int = 1
    ecrits: Optional[set] = None
    link_addr: Optional[int] = None
    ram_addr:  Optional[int] = None
    lignes: list = field(default_factory=list)
    fichier_c: str = ""

@dataclass
class MemoryRegion:
    name: str
    org: int
    length: int
    cursor: int = 0

    def __post_init__(self):
        self.cursor = self.org

@dataclass
class SectionRule:
    output_name: str
    region: str
    section_filter: list
    addr_expr: Optional[str] = None

def _extract_block(text: str, keyword: str) -> str:
    m = re.search(keyword + r'\s*\{', text)
    if not m:
        return ''
    start = m.end()
    depth = 1
    i = start
    while i < len(text) and depth > 0:
        if text[i] == '{':
            depth += 1
        elif text[i] == '}':
            depth -= 1
        i += 1
    return text[start:i - 1]

def parse_lcf(path: str):
    with open(path, encoding="utf-8") as f:
        text = f.read()

    text = re.sub(r'#[^\n]*', '', text)

    regions: dict[str, MemoryRegion] = {}
    rules: list[SectionRule] = []
    globals_: dict[str, int] = {}

    mem_body = _extract_block(text, 'memory')
    for line in mem_body.split('\n'):
        line = line.strip().rstrip(',')
        rm = re.match(
            r'(\w+)\s*:\s*org\s*=\s*(0x[0-9a-fA-F]+|\d+)'
            r'\s*,\s*len\s*=\s*(0x[0-9a-fA-F]+|\d+)',
            line
        )
        if rm:
            name = rm.group(1)
            org = int(rm.group(2), 0)
            length = int(rm.group(3), 0)
            regions[name] = MemoryRegion(name=name, org=org, length=length)

    sec_body = _extract_block(text, 'sections')
    if sec_body:
        for rm in re.finditer(
            r'(\w+)\s*>\s*(\w+)\s*(?:addr\s*=\s*(\w+))?\s*\{([^}]*)\}',
            sec_body
        ):
            out_name   = rm.group(1)
            region_name = rm.group(2)
            addr_expr  = rm.group(3)
            filter_str = rm.group(4)
            filters = [f.lower() for f in re.findall(r'\*\(([\w*]+)\)', filter_str)]
            rules.append(SectionRule(
                output_name=out_name,
                region=region_name,
                section_filter=filters,
                addr_expr=addr_expr,
            ))

    for line in text.split('\n'):
        line = line.strip()
        gm = re.match(r'^(\w+)\s*=\s*(0x[0-9a-fA-F]+|\d+)\s*$', line)
        if gm:
            globals_[gm.group(1)] = int(gm.group(2), 0)

    if not regions or not rules:
        print(f"ERROR: '{path}' n'a produit aucune "
              f"{'région mémoire' if not regions else 'règle de section'} — "
              f"syntaxe .lcf non reconnue ?\n"
              f"       t900ld attend `nom > region {{ *(f_sec) }}` "
              f"(cf. tools/ngpc.lcf), PAS la syntaxe tulink "
              f"`nom org=... : {{*(f_sec)}}`.", file=sys.stderr)
        sys.exit(4)

    return regions, rules, globals_

def _valeur_ieee(patch: dict, sec, sections_du_module: list,
                 symboles: dict) -> int:
    genre = patch["genre"]
    cible = patch["cible"]
    if genre == "const":
        v = patch["constante"]
    elif genre == "sec":
        base = None
        for s2 in sections_du_module:
            if s2.name.lower() == cible.lower() and s2.link_addr is not None:
                base = s2.ram_addr if s2.ram_addr is not None else s2.link_addr
                break
        if base is None:
            raise ValueError("section '%s' non placee" % cible)
        v = base + patch["constante"]
    elif genre in ("sym", "sym-pc"):
        if cible not in symboles:
            raise ValueError("symbole '%s' non resolu" % cible)
        v = symboles[cible] + patch["constante"]
        if genre == "sym-pc":
            champ = (sec.ram_addr if sec.ram_addr is not None else sec.link_addr)
            v -= champ + patch["offset"]
    else:
        raise ValueError("genre de relocation '%s' inconnu" % genre)
    t = patch.get("transfo")
    if t:
        if t[0] == "et":
            v &= t[1]
        else:
            v = (v >> t[1]) & ((1 << (t[2] - t[1] + 1)) - 1)
    return v

def _apply_patch(data: bytearray, offset: int, ptype: str,
                 target: int, instr_end_abs: int):
    if ptype in ('JP_ABS24', 'CALL_ABS24'):
        addr = target & 0xFFFFFF
        data[offset + 1] = addr & 0xFF
        data[offset + 2] = (addr >> 8) & 0xFF
        data[offset + 3] = (addr >> 16) & 0xFF

    elif ptype in ('CALR_REL16', 'JRL_REL16'):
        disp = target - instr_end_abs
        if not (-32768 <= disp <= 32767):
            raise ValueError(f"{ptype} disp {disp} out of [-32768, 32767]")
        data[offset + 1] = disp & 0xFF
        data[offset + 2] = (disp >> 8) & 0xFF

    elif ptype in ('JR_REL8', 'DJNZ_REL8'):
        disp = target - instr_end_abs
        if not (-128 <= disp <= 127):
            raise ValueError(f"{ptype} disp {disp} out of [-128, 127]")
        idx = offset + 1 if ptype == 'JR_REL8' else offset + 2
        data[idx] = disp & 0xFF

    elif ptype in ('ABS8', 'ABS16', 'ABS24', 'ABS32'):
        nbytes = int(ptype[3:]) // 8
        if target >> (nbytes * 8):
            raise ValueError(
                f"{ptype} : l'adresse 0x{target:X} ne tient pas sur {nbytes} octets "
                f"(mode d'adressage trop court a l'emission)")
        addr = target & ((1 << (nbytes * 8)) - 1)
        for i in range(nbytes):
            data[offset + i] = (addr >> (8 * i)) & 0xFF

    elif ptype == 'HIGH16':
        val = (target >> 16) & 0xFFFF
        data[offset + 0] = val & 0xFF
        data[offset + 1] = (val >> 8) & 0xFF

    elif ptype == 'LOW16':
        val = target & 0xFFFF
        data[offset + 0] = val & 0xFF
        data[offset + 1] = (val >> 8) & 0xFF

    elif ptype == 'LD_R32_SYM':
        addr = target & 0xFFFFFFFF
        data[offset + 0] = (addr >>  0) & 0xFF
        data[offset + 1] = (addr >>  8) & 0xFF
        data[offset + 2] = (addr >> 16) & 0xFF
        data[offset + 3] = (addr >> 24) & 0xFF

    elif ptype == 'LD_R16_SYM':
        val = target & 0xFFFF
        data[offset + 0] = (val >> 0) & 0xFF
        data[offset + 1] = (val >> 8) & 0xFF

    else:
        raise ValueError(f"Unknown patch type '{ptype}'")

def _charger_toshiba(chemin: str):
    from rel_input import modules_charges
    out = []
    for etiquette, publics, externs, symboles, sections, sym_secs in \
            modules_charges(chemin):
        secs = []
        for sd in sections:
            secs.append(ObjSection(
                name=sd["name"].lower(),
                stype=sd.get("stype", "code"),
                org=sd.get("org"),
                displacement=sd.get("displacement", "large"),
                data=bytearray.fromhex(sd.get("data", "")),
                patches=sd.get("patches", []),
                source=etiquette,
                obj_file=etiquette,
                align=int(sd.get("align", 1) or 1),
                ecrits=set(sd.get("ecrits", ())),
            ))
        out.append((etiquette, publics, externs, symboles, secs, sym_secs))
    return out

def _tirer_bibliotheques(obj_files: list, errors: list) -> list:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    sortie = []
    bibs = []
    definis: set = set()
    manquants: set = set()

    for chemin in obj_files:
        bas = chemin.lower()
        if bas.endswith(".lib"):
            bibs.append(chemin)
            continue
        if bas.endswith(".rel"):
            try:
                for m in _charger_toshiba(chemin):
                    sortie.append(("charge", m))
                    definis |= m[1]
                    manquants |= set(m[2])
            except Exception as e:
                errors.append("Cannot read '%s': %s" % (chemin, e))
            continue
        sortie.append(chemin)
        try:
            with open(chemin, encoding="utf-8") as f:
                o = json.load(f)
            definis |= set(o.get("publics", []))
            manquants |= set(o.get("externs", {}))
        except Exception:
            pass

    for chemin in bibs:
        try:
            from rel_input import modules_charges, symboles_offerts
            offre = symboles_offerts(chemin)
            tous = modules_charges(chemin)
        except Exception as e:
            errors.append("Cannot read '%s': %s" % (chemin, e))
            continue
        pris: set = set()
        change = True
        while change:
            change = False
            for nom in sorted(manquants - definis):
                i = offre.get(nom)
                if i is None or i in pris:
                    continue
                pris.add(i)
                etiquette, publics, externs, symboles, sections, sym_secs = tous[i]
                secs = [ObjSection(
                    name=sd["name"].lower(), stype=sd.get("stype", "code"),
                    org=sd.get("org"), displacement=sd.get("displacement", "large"),
                    data=bytearray.fromhex(sd.get("data", "")),
                    patches=sd.get("patches", []), source=etiquette,
                    obj_file=etiquette, align=int(sd.get("align", 1) or 1),
                    ecrits=set(sd.get("ecrits", ())),
                ) for sd in sections]
                sortie.append(("charge", (etiquette, publics, externs, symboles,
                                          secs, sym_secs)))
                definis |= publics
                manquants |= set(externs)
                change = True
    return sortie

def link(obj_files: list, lcf_path: str, output_bin: str,
         map_path: Optional[str]) -> bool:

    errors: list[str] = []

    loaded_objs = []

    obj_files = _tirer_bibliotheques(obj_files, errors)

    for obj_path in obj_files:
        if isinstance(obj_path, tuple):
            loaded_objs.append(obj_path[1])
            continue
        try:
            with open(obj_path, encoding="utf-8") as f:
                obj = json.load(f)
        except Exception as e:
            errors.append(f"Cannot read '{obj_path}': {e}")
            continue

        if obj.get("version") != 1:
            errors.append(f"'{obj_path}': unsupported .t9obj version {obj.get('version')!r}")
            continue

        source   = obj.get("source", os.path.basename(obj_path))
        publics  = set(obj.get("publics", []))
        externs  = dict(obj.get("externs", {}))
        symbols  = {k: int(v) for k, v in obj.get("symbols", {}).items()}
        sym_secs = {k: v.lower() for k, v in obj.get("sym_secs", {}).items()}

        obj_secs = []
        for sd in obj.get("sections", []):
            sec = ObjSection(
                name         = sd["name"].lower(),
                stype        = sd.get("stype", "code"),
                org          = sd.get("org"),
                displacement = sd.get("displacement", "large"),
                data         = bytearray.fromhex(sd.get("data", "")),
                patches      = sd.get("patches", []),
                source       = source,
                obj_file     = obj_path,
                align        = int(sd.get("align", 1) or 1),
                lignes       = sd.get("lignes", []),
                fichier_c    = obj.get("fichier_c", ""),
            )
            obj_secs.append(sec)

        loaded_objs.append((obj_path, publics, externs, symbols, obj_secs, sym_secs))

    if errors:
        _print_errors(errors)
        return False

    regions, rules, lcf_globals = parse_lcf(lcf_path)

    all_sections: list[ObjSection] = []
    for _, _, _, _, secs, _ in loaded_objs:
        all_sections.extend(secs)

    sections_by_type: dict[str, list[ObjSection]] = {}
    for sec in all_sections:
        sections_by_type.setdefault(sec.name, []).append(sec)

    far_area_end_ram: Optional[int] = None

    for rule in rules:
        region = regions.get(rule.region)
        if region is None:
            errors.append(f"LCF: unknown region '{rule.region}' for '{rule.output_name}'")
            continue

        to_place = []
        for fname in rule.section_filter:
            if fname == "*":
                _nommees = {f for r in rules for f in r.section_filter if f != "*"}
                to_place.extend(sec for sec in all_sections
                                if sec.name not in _nommees and sec.link_addr is None
                                and sec.stype in ("code", "romdata"))
                continue
            to_place.extend(sections_by_type.get(fname, []))

        if rule.addr_expr == "far_area_end" and far_area_end_ram is not None:
            a_grp = max([1] + [max(1, s.align) for s in to_place
                               if s.org is None])
            if region.cursor % a_grp:
                region.cursor += a_grp - (region.cursor % a_grp)
            if far_area_end_ram % a_grp:
                far_area_end_ram += a_grp - (far_area_end_ram % a_grp)

        rom_cursor_at_rule_start = region.cursor

        for sec in to_place:
            if sec.org is not None:
                link_addr = sec.org
            else:
                a = max(1, sec.align)
                if region.cursor % a:
                    region.cursor += a - (region.cursor % a)
                link_addr = region.cursor

            sec.link_addr = link_addr

            if rule.addr_expr == "far_area_end":
                if far_area_end_ram is None:
                    errors.append(
                        f"far_data ('{sec.source}') placed before far_area "
                        f"— cannot compute RAM address"
                    )
                    sec.ram_addr = region.cursor
                else:
                    sec.ram_addr = far_area_end_ram + (link_addr - rom_cursor_at_rule_start)

            end = link_addr + len(sec.data)
            if end > region.cursor:
                region.cursor = end

        if rule.output_name == "far_area":
            far_area_end_ram = region.cursor

    if errors:
        _print_errors(errors)
        return False

    global_symbols: dict[str, int] = {}

    def _remap_sym(sym_val: int, obj_secs_list, sec_hint: str = None) -> Optional[int]:
        if sec_hint is not None:
            for s in obj_secs_list:
                if s.name.lower() == sec_hint.lower() and s.link_addr is not None:
                    if s.org is not None:
                        return sym_val
                    if s.ram_addr is not None:
                        return s.ram_addr + sym_val
                    return s.link_addr + sym_val
        for s in obj_secs_list:
            if s.org is not None and s.link_addr is not None:
                if s.org <= sym_val < s.org + max(len(s.data), 1):
                    return sym_val
        for s in obj_secs_list:
            if s.org is None and s.link_addr is not None:
                if 0 <= sym_val <= len(s.data):
                    if s.ram_addr is not None:
                        return s.ram_addr + sym_val
                    return s.link_addr + sym_val
        return sym_val

    obj_local_syms: dict[str, dict[str, int]] = {}

    for obj_path, publics, externs, raw_symbols, obj_secs, sym_secs in loaded_objs:
        for sym_name in publics:
            sym_val = raw_symbols.get(sym_name)
            if sym_val is None:
                errors.append(f"'{obj_path}': PUBLIC symbol '{sym_name}' has no value")
                continue
            resolved = _remap_sym(sym_val, obj_secs, sec_hint=sym_secs.get(sym_name))
            if sym_name in global_symbols and global_symbols[sym_name] != resolved:
                errors.append(
                    f"Duplicate PUBLIC symbol '{sym_name}': "
                    f"0x{global_symbols[sym_name]:06X} vs 0x{resolved:06X}"
                )
            global_symbols[sym_name] = resolved

        local_syms: dict[str, int] = {}
        for sym_name, sym_val in raw_symbols.items():
            if sym_name in publics:
                continue
            local_syms[sym_name] = _remap_sym(sym_val, obj_secs, sec_hint=sym_secs.get(sym_name))
        obj_local_syms[obj_path] = local_syms

    linker_symbols: dict[str, int] = {}

    area_secs = sections_by_type.get("f_area", [])
    if area_secs and all(s.link_addr is not None for s in area_secs):
        linker_symbols["_Bss_START"] = min(s.link_addr for s in area_secs)
        linker_symbols["_Bss_END"]   = max(s.link_addr + len(s.data) for s in area_secs)
    else:
        ram = regions.get("ram")
        linker_symbols["_Bss_START"] = ram.org if ram else 0x4000
        linker_symbols["_Bss_END"]   = ram.org if ram else 0x4000

    data_secs = sections_by_type.get("f_data", [])
    if data_secs and all(s.link_addr is not None for s in data_secs):
        linker_symbols["_DataROM_START"]  = min(s.link_addr for s in data_secs)
        linker_symbols["_DataROM_END"]    = max(s.link_addr + len(s.data) for s in data_secs)
        ram_addrs = [s.ram_addr for s in data_secs if s.ram_addr is not None]
        linker_symbols["_DataRAM_START"] = min(ram_addrs) if ram_addrs else linker_symbols["_Bss_END"]
    else:
        rom = regions.get("rom")
        linker_symbols["_DataROM_START"] = rom.org if rom else 0x200000
        linker_symbols["_DataROM_END"]   = linker_symbols["_DataROM_START"]
        linker_symbols["_DataRAM_START"] = linker_symbols["_Bss_END"]

    if "stack_top" in lcf_globals:
        linker_symbols["_StackTop"] = lcf_globals["stack_top"]

    linker_symbols["_Bss_SIZE"]     = linker_symbols["_Bss_END"]     - linker_symbols["_Bss_START"]
    linker_symbols["_DataROM_SIZE"] = linker_symbols["_DataROM_END"] - linker_symbols["_DataROM_START"]

    for _n, _v in list(linker_symbols.items()):
        linker_symbols.setdefault("_" + _n, _v)

    full_symbols = {**linker_symbols, **global_symbols}

    if errors:
        _print_errors(errors)
        return False

    for sec in all_sections:
        if sec.link_addr is None:
            print(
                f"ERROR: section '{sec.name}' from '{sec.obj_file}' "
                f"not placed (no matching LCF rule) — ajoutez une règle .lcf",
                file=sys.stderr,
            )
            sys.exit(4)

        for patch in sec.patches:
            offset    = patch["offset"]
            ptype     = patch["ptype"]
            if ptype == "IEEE":
                meme_module = [x for x in all_sections
                               if x.obj_file == sec.obj_file]
                try:
                    v = _valeur_ieee(patch, sec, meme_module, full_symbols)
                except ValueError as e:
                    errors.append("'%s':%s+0x%04x : %s"
                                  % (sec.obj_file, sec.name, offset, e))
                    continue
                n = patch["taille"]
                sec.data[offset:offset + n] = \
                    (v & ((1 << (8 * n)) - 1)).to_bytes(n, "little")
                continue
            sym       = patch["sym"]
            instr_end = patch.get("instr_end", 0)
            addend    = patch.get("addend", 0)

            instr_end_abs = sec.link_addr + instr_end

            target = full_symbols.get(sym)
            if target is None:
                target = obj_local_syms.get(sec.obj_file, {}).get(sym)
            if target is None:
                errors.append(
                    f"'{sec.obj_file}':{sec.name}+0x{offset:04x}: "
                    f"undefined symbol '{sym}'"
                )
                continue

            needs_patch = (sec.org is None) or (sym in {s for _, p, _, _, _ in loaded_objs for s in p} - set(full_symbols)) or True

            try:
                _apply_patch(sec.data, offset, ptype, target + addend, instr_end_abs)
            except (ValueError, IndexError) as e:
                errors.append(
                    f"'{sec.obj_file}':{sec.name}+0x{offset:04x} "
                    f"ptype={ptype} sym={sym}: {e}"
                )

    if errors:
        _print_errors(errors)
        return False

    rom = regions.get("rom")
    if rom is None:
        print("ERROR: no 'rom' region in linker script", file=sys.stderr)
        return False

    rom_secs = [
        s for s in all_sections
        if s.link_addr is not None
        and rom.org <= s.link_addr < rom.org + rom.length
        and len(s.data) > 0
    ]
    if not rom_secs:
        print("ERROR: no ROM sections placed — empty binary", file=sys.stderr)
        return False

    bin_base = min(s.link_addr for s in rom_secs)
    bin_end  = max(s.link_addr + len(s.data) for s in rom_secs)
    bin_size = bin_end - bin_base

    rom_image = bytearray(b'\xFF' * bin_size)

    for sec in rom_secs:
        off = sec.link_addr - bin_base
        end = off + len(sec.data)
        if end > bin_size:
            print(
                f"WARNING: section '{sec.name}' (0x{sec.link_addr:06X}+{len(sec.data)}) "
                f"overflows binary range — truncated",
                file=sys.stderr,
            )
            end = bin_size
        if sec.ecrits is None:
            rom_image[off:end] = sec.data[:end - off]
        else:
            for i in sorted(sec.ecrits):
                if off + i < end:
                    rom_image[off + i] = sec.data[i]

    last = len(rom_image) - 1
    while last > 0 and rom_image[last] == 0xFF:
        last -= 1
    trimmed = bytes(rom_image[:last + 1])

    rom2 = regions.get("rom2")
    secs2 = [s for s in all_sections
             if rom2 is not None and s.link_addr is not None
             and rom2.org <= s.link_addr < rom2.org + rom2.length and len(s.data) > 0]
    if secs2:
        PUCE = 0x200000
        if len(trimmed) > PUCE:
            print("ERROR: 1re puce > 2 Mo, impossible d'ajouter la 2e", file=sys.stderr)
            return False
        fin2 = max(s.link_addr + len(s.data) for s in secs2) - rom2.org
        img2 = bytearray(b'\xFF' * fin2)
        for sec in secs2:
            o2 = sec.link_addr - rom2.org
            img2[o2:o2 + len(sec.data)] = sec.data
        trimmed = trimmed + b'\xFF' * (PUCE - len(trimmed)) + bytes(img2)

    with open(output_bin, "wb") as f:
        f.write(trimmed)

    print(
        f"  output : {output_bin}  ({len(trimmed)} bytes,"
        f" bin base 0x{bin_base:06X}, ROM base 0x{rom.org:06X})"
    )

    if map_path:
        with open(map_path, "w", encoding="utf-8") as mf:
            mf.write(f"# t900ld.py map file\n")
            _noms = [o[1][0] if isinstance(o, tuple) else o for o in obj_files]
            mf.write("# inputs: " + ", ".join(_noms) + "\n\n")

            mf.write("=== Linker symbols ===\n")
            for name, addr in sorted(linker_symbols.items()):
                mf.write(f"  {name:<24s} 0x{addr:08X}\n")

            mf.write("\n=== Public symbols ===\n")
            for name, addr in sorted(global_symbols.items()):
                mf.write(f"  {name:<24s} 0x{addr:08X}\n")

            mf.write("\n=== Placed sections ===\n")
            for sec in all_sections:
                if sec.link_addr is not None:
                    ram_note = (
                        f"  (RAM 0x{sec.ram_addr:06X})" if sec.ram_addr is not None else ""
                    )
                    mf.write(
                        f"  {sec.name:<16s} ROM 0x{sec.link_addr:08X}"
                        f"  {len(sec.data):5d} bytes"
                        f"  [{sec.source}]{ram_note}\n"
                    )

        print(f"  map    : {map_path}")

    if map_path and any(s.lignes for s in all_sections):
        _ecrire_ngdbg(os.path.splitext(map_path)[0] + ".ngdbg",
                      loaded_objs, obj_local_syms, global_symbols)

    return True

def _ecrire_ngdbg(chemin: str, loaded_objs: list, obj_local_syms: dict,
                  global_symbols: dict) -> None:
    fichiers: list = []
    lignes: list = []
    symboles: list = []
    for obj in loaded_objs:
        obj_path, publics, _ext, raw_symbols, obj_secs, sym_secs = obj
        fichier = next((s.fichier_c for s in obj_secs if s.fichier_c), "")
        if fichier and fichier not in fichiers:
            fichiers.append(fichier)
        fi = fichiers.index(fichier) if fichier else -1
        for s in obj_secs:
            if s.link_addr is None or not s.lignes:
                continue
            for off, ln in s.lignes:
                lignes.append([s.link_addr + off, fi, ln])
        if not isinstance(obj_path, str):
            continue
        locaux = obj_local_syms.get(obj_path, {})
        for nom in raw_symbols:
            if re.fullmatch(r"L\d+", nom):
                continue
            adr = global_symbols.get(nom) if nom in publics else locaux.get(nom)
            if adr is None:
                continue
            symboles.append({"nom": nom, "adresse": adr, "fichier": fi,
                             "section": sym_secs.get(nom, ""),
                             "public": nom in publics})
    lignes.sort(key=lambda e: e[0])
    symboles.sort(key=lambda e: e["adresse"])
    doc = {"format": "ngpcraft-debug", "version": 1, "fichiers": fichiers,
           "lignes": lignes, "symboles": symboles}
    tmp = chemin + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(doc, f, separators=(",", ":"))
    os.replace(tmp, chemin)
    print(f"  debug  : {chemin} ({len(lignes)} lines, {len(symboles)} symbols)")

def _print_errors(errors: list):
    for e in errors:
        print(f"ERROR: {e}", file=sys.stderr)

def main():
    p = argparse.ArgumentParser(
        description="t900ld.py — TLCS-900 Linker v0.1, NGPCraft Toolchain"
    )
    p.add_argument(
        "obj_files", nargs="+", metavar="FILE.t9obj",
        help="Input .t9obj files (section grouping preserves file order)",
    )
    p.add_argument(
        "-o", "--output", required=True, metavar="OUTPUT.bin",
        help="Output flat binary",
    )
    p.add_argument(
        "-m", "--map-script", required=True, metavar="SCRIPT.lcf",
        help="Linker script (.lcf)",
    )
    p.add_argument(
        "--map", metavar="OUTPUT.map",
        help="Optional symbol/section map file",
    )
    args = p.parse_args()

    print(f"t900ld.py — linking {len(args.obj_files)} object(s)")
    for f in args.obj_files:
        print(f"  input  : {f}")

    ok = link(args.obj_files, args.map_script, args.output, args.map)
    sys.exit(0 if ok else 1)

if __name__ == "__main__":
    main()
