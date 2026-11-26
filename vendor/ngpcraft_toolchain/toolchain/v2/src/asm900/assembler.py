from __future__ import annotations
import json
import os
import re

from .encoder import encode_line, Unsupported, CC_ALIAS

_KIND = {
    'abs24': ('CALL_ABS24', -1),
    'abs24f': ('ABS24', 0),
    'rel16': ('JRL_REL16', -1),
    'rel8': ('DJNZ_REL8', -2),
    'rel16_ldar': ('JRL_REL16', -1),
    'abs16': ('ABS16', 0),
    'abs32': ('ABS32', 0),
    'high16': ('HIGH16', 0),
    'low16': ('LOW16', 0),
}

_DS = {'dsb': 1, 'dsw': 2, 'dsl': 4}
_DFILL = {'dfb': 1, 'dfw': 2, 'dfl': 4}
_DB = {'db': 1, 'dw': 2, 'dl': 4, 'dd': 4, 'dp': 3}

class AsmError(Exception):
    pass

class _Section:
    def __init__(self, name, stype):
        self.name = name.lower()
        self.stype = stype
        self.data = bytearray()
        self.patches = []
        self.items: list = []
        self.labels: dict[str, int] = {}
        self.align = 1
        self.lignes: list = []

_J_COURT, _J_LONG = 0x60, 0x70
_CC_TOUJOURS = 8
_J_RE = re.compile(r'^(j|jr|jrl)\s+(?:(\w+)\s*,\s*)?([A-Za-z_.$][\w.$]*)$', re.I)
_FORME_J = {'j': 'auto', 'jr': 'court', 'jrl': 'long'}

_CALR = 0x1E
_CAL_RE = re.compile(r'^cal\s+([A-Za-z_.$][\w.$]*)$', re.I)

def _relaxer(sec: _Section) -> None:
    longs = {i for i, it in enumerate(sec.items)
             if it[0] == 'j' and len(it) > 3 and it[3] == 'long'}
    far_calls: set = set()
    abs_jumps: set = set()

    def _taille_j(i, it):
        if i in abs_jumps:
            return 4 if it[1] == _CC_TOUJOURS else 5
        return 3 if i in longs else 2

    for _ in range(64):
        off, offs = 0, []
        for i, it in enumerate(sec.items):
            offs.append(off)
            if it[0] == 'j':
                off += _taille_j(i, it)
            elif it[0] == 'c':
                off += 4 if i in far_calls else 3
            elif it[0] == 'd':
                off += it[1]
            elif it[0] == 'a':
                off += (-off) % it[1]
            else:
                off += len(it[1])
        fin = off
        lab_off = {n: (offs[i] if i < len(offs) else fin)
                   for n, i in sec.labels.items()}
        change = False
        for i, it in enumerate(sec.items):
            if it[0] == 'c' and i not in far_calls:
                cible = lab_off.get(it[1])
                if cible is None or not (
                        -32768 <= cible - (offs[i] + 3) <= 32767):
                    far_calls.add(i); change = True
                continue
            if it[0] != 'j' or i in abs_jumps:
                continue
            cible = lab_off.get(it[2])
            if cible is None:
                if i not in longs:
                    longs.add(i); change = True
                continue
            if i in longs:
                if not (-32768 <= cible - (offs[i] + 3) <= 32767):
                    abs_jumps.add(i); change = True
                continue
            if not (-128 <= cible - (offs[i] + 2) <= 127):
                if len(it) > 3 and it[3] == 'court':
                    raise AsmError(
                        f"jr {it[2]} : deplacement {cible - (offs[i] + 2)} hors "
                        f"de [-128, 127] — utiliser `j` (relaxable) ou `jrl`")
                longs.add(i); change = True
        if not change:
            break
    else:
        raise AsmError("relaxation de branchement : pas de point fixe")

    off, offs = 0, []
    for i, it in enumerate(sec.items):
        offs.append(off)
        if it[0] == 'j':
            off += _taille_j(i, it)
        elif it[0] == 'c':
            off += 4 if i in far_calls else 3
        elif it[0] == 'd':
            off += it[1]
        elif it[0] == 'a':
            off += (-off) % it[1]
        else:
            off += len(it[1])
    fin = off
    lab_off = {n: (offs[i] if i < len(offs) else fin) for n, i in sec.labels.items()}
    sec.final_labels = lab_off
    sec.final_lignes = [[offs[i] if i < len(offs) else fin, n]
                        for i, n in getattr(sec, "lignes", [])]

    for i, it in enumerate(sec.items):
        debut = len(sec.data)
        if it[0] == 'a':
            fill = it[2] if len(it) > 2 else 0x00
            sec.data += bytes([fill]) * ((-debut) % it[1])
            continue
        if it[0] == 'd':
            if it[2] in lab_off and it[3] in lab_off:
                dv = lab_off[it[2]] - lab_off[it[3]]
                sec.data += (dv & ((1 << (8 * it[1])) - 1)).to_bytes(
                    it[1], 'little')
            else:
                if not hasattr(sec, 'pending_diffs'):
                    sec.pending_diffs = []
                sec.pending_diffs.append(
                    (len(sec.data), it[1], it[2], it[3]))
                sec.data += bytes(it[1])
            continue
        if it[0] == 'c':
            if i in far_calls:
                sec.data += bytes([0x1D, 0, 0, 0])
                sec.patches.append({'offset': debut, 'ptype': 'CALL_ABS24',
                                    'sym': it[1], 'instr_end': debut + 4,
                                    'addend': 0})
                continue
            d = lab_off[it[1]] - (offs[i] + 3)
            assert -32768 <= d <= 32767, f"CALR overflow interne: {d}"
            sec.data += bytes([_CALR, d & 0xFF, (d >> 8) & 0xFF])
            continue
        if it[0] == 'j':
            _, cc, cible = it[:3]
            if i in abs_jumps:
                if cc == _CC_TOUJOURS:
                    sec.data += bytes([0x1B, 0, 0, 0])
                    fin_instr = debut + 4
                else:
                    sec.data += bytes([0xF2, 0, 0, 0, 0xD0 | cc])
                    fin_instr = debut + 5
                sec.patches.append({'offset': debut, 'ptype': 'JP_ABS24',
                                    'sym': cible, 'instr_end': fin_instr,
                                    'addend': 0})
                continue
            taille = 3 if i in longs else 2
            d = lab_off[cible] - (offs[i] + taille)
            if taille == 2:
                sec.data += bytes([_J_COURT | cc, d & 0xFF])
            else:
                assert -32768 <= d <= 32767, f"JRL overflow: {d}"
                sec.data += bytes([_J_LONG | cc, d & 0xFF, (d >> 8) & 0xFF])
            continue
        _, data, relpatches = it
        sec.data += data
        for p in relpatches:
            sec.patches.append({**p,
                                'offset': debut + p['offset'],
                                'instr_end': debut + p['instr_end']})

def assemble(text: str, source: str = '?') -> dict:
    sections: dict[str, _Section] = {}
    order: list[str] = []
    cur: _Section | None = None
    publics: list[str] = []
    externs: dict[str, int] = {}
    symbols: dict[str, int] = {}
    sym_secs: dict[str, str] = {}

    equs: dict[str, int] = {}
    equ_re = re.compile(r'^(\w+)\s+equ\s+(.+)$', re.I)

    def _subst(s_: str) -> str:
        if not os.environ.get("V2_NO_PLIE_SYMBOLE_SUITE"):
            s_ = _plier_symboles(s_)
        if not equs:
            return s_
        return _plier_deplacements(
            re.sub(r'\b(' + '|'.join(map(re.escape, equs)) + r')\b',
                   lambda m: str(equs[m.group(1)]), s_))

    _NUM = r'(?:0x[0-9a-fA-F]+|[0-9][0-9a-fA-F]*[hH]|\d+)'
    _SUITE = re.compile(r'\(([A-Za-z]{1,4})((?:\s*[+-]\s*' + _NUM + r'){2,})\s*\)')

    def _val(tok: str) -> int:
        tok = tok.strip()
        if tok.lower().startswith('0x'):
            return int(tok, 16)
        if tok[-1] in 'hH':
            return int(tok[:-1], 16)
        return int(tok)

    def _plier_deplacements(s_: str) -> str:
        def un(m):
            total = 0
            for signe, tok in re.findall(r'([+-])\s*(' + _NUM + r')', m.group(2)):
                total += _val(tok) if signe == '+' else -_val(tok)
            return f"({m.group(1)}{'+' if total >= 0 else '-'}{abs(total)})"
        return _SUITE.sub(un, s_)

    _SUITE_SYM = re.compile(r'(?<![\w.$])([A-Za-z_.$][\w.$]*)((?:\s*[+-]\s*' + _NUM
                            + r'){2,})(?![\w.$])')

    def _plier_symboles(s_: str) -> str:
        def un(m):
            total = 0
            for signe, tok in re.findall(r'([+-])\s*(' + _NUM + r')', m.group(2)):
                total += _val(tok) if signe == '+' else -_val(tok)
            return f"{m.group(1)}{'+' if total >= 0 else '-'}{abs(total)}"
        return _SUITE_SYM.sub(un, s_)

    locaux = set(re.findall(r'^([A-Za-z_.$][\w.$]*|L\d+):',
                            text.replace(chr(13), ''), re.M))

    def _sec():
        if cur is None:
            raise AsmError("instruction/label hors section")
        return cur

    def _aligner_avant_labels(s_, item):
        idx = len(s_.items)
        s_.items.append(item)
        if os.environ.get("V2_NO_ASM_LABEL_ALIGNE"):
            return
        for n, i in s_.labels.items():
            if i == idx:
                s_.labels[n] = idx + 1

    def _add(s_, data, relpatches=()):
        s_.items.append(('b', bytes(data), list(relpatches)))

    def _sans_commentaire(s_: str) -> str:
        q, esc = None, False
        for i, ch in enumerate(s_):
            if q is not None:
                if esc:
                    esc = False
                elif ch == '\\':
                    esc = True
                elif ch == q:
                    q = None
            elif ch in '"\'':
                q = ch
            elif ch == ';':
                return s_[:i]
        return s_

    fichier_c = None
    for raw in text.replace('\r', '').split('\n'):
        _r = raw.strip()
        if _r.startswith(';@'):
            if _r.startswith(';@ligne ') and cur is not None:
                try:
                    cur.lignes.append((len(cur.items), int(_r[8:])))
                except ValueError:
                    pass
            elif _r.startswith(';@fichier '):
                fichier_c = _r[10:].strip()
            continue
        line = _sans_commentaire(raw).strip()
        if not line:
            continue
        low = line.lower()
        if low.startswith('$') or low.startswith('module') or low == 'end':
            continue

        m = equ_re.match(line)
        if m and m.group(1).lower() not in ('public', 'extern'):
            equs[m.group(1)] = _const(_subst(m.group(2).strip()))
            continue
        line = _subst(line)

        m = re.match(r'(\S+)\s+section\s+(\w+)', line, re.I)
        if m:
            name, stype = m.group(1), m.group(2)
            if name.lower() not in sections:
                sections[name.lower()] = _Section(name, stype)
                order.append(name.lower())
            cur = sections[name.lower()]
            ma = re.search(r'align\s*=\s*(\d+)', line, re.I)
            if ma:
                a = int(ma.group(1))
                cur.align = max(cur.align, a)
                if a > 1 and cur.items:
                    cur.items.append(('a', a, 0xFF))
            continue

        m = re.match(r'public\s+(.+)$', line, re.I)
        if m:
            publics.extend(v for v in _split_vals(m.group(1)) if v)
            continue
        m = re.match(r'extern\s+(?:large\s+|small\s+)?(.+)$', line, re.I)
        if m:
            for v in _split_vals(m.group(1)):
                if v:
                    externs[v] = 0
            continue

        m = re.match(r'([A-Za-z_.$][\w.$]*|L\d+):\s*(.*)', line)
        if m:
            lab = m.group(1)
            s = _sec()
            s.labels[lab] = len(s.items)
            sym_secs[lab] = s.name
            line = m.group(2).strip()
            if not line:
                continue
            low = line.lower()

        parts = line.split(None, 1)
        mn = parts[0].lower()
        rest = parts[1].strip() if len(parts) > 1 else ''
        if mn == 'align':
            a = int(rest, 0)
            if a:
                _sec().items.append(('a', a))
            _sec().align1_suivant = (a == 1)
            continue
        if mn in _DS:
            s_ = _sec()
            if s_.align > 1:
                _aligner_avant_labels(s_, ('a', s_.align, 0x00))
            s_.align1_suivant = False
            n = int(rest, 0)
            _add(s_, bytes(n * _DS[mn]))
            continue
        if mn in _DB or mn in _DFILL:
            s_ = _sec()
            if s_.align >= 2 and not getattr(s_, 'align1_suivant', False) \
                    and not os.environ.get("V2_NO_ASM_DW_ALIGNE"):
                _aligner_avant_labels(s_, ('a', 2, 0xFF))
        if mn in _DB or mn in _DFILL:
            _sec().align1_suivant = False
        if mn in _DFILL:
            parts = _split_vals(rest)
            n = int(parts[0].strip(), 0)
            v = int(parts[1].strip(), 0) if len(parts) > 1 else 0
            unit = _DFILL[mn]
            _add(_sec(),
                 (v & ((1 << (8 * unit)) - 1)).to_bytes(unit, 'little') * n)
            continue
        if mn in _DB:
            sz = _DB[mn]
            for v in _split_vals(rest):
                v = v.strip()
                if sz == 1 and v.startswith('"') and v.endswith('"'):
                    _add(_sec(), v[1:-1].encode('latin-1'))
                    continue
                try:
                    iv = _const(v)
                except AsmError:
                    md = re.match(r'^([A-Za-z_.$][\w.$]*)-([A-Za-z_.$][\w.$]*)$',
                                  v)
                    if md and md.group(1) in locaux and md.group(2) in locaux:
                        _sec().items.append(('d', sz, md.group(1), md.group(2)))
                        continue
                    _sym, _add_k = v, 0
                    ma = re.match(r'^([A-Za-z_.$][\w.$]*)\s*([+-])\s*'
                                  r'(0x[0-9a-fA-F]+|\d+)$', v)
                    if ma:
                        _sym = ma.group(1)
                        _add_k = int(ma.group(3), 0) * (1 if ma.group(2) == '+'
                                                        else -1)
                    _add(_sec(), bytes(sz), [{
                        'offset': 0,
                        'ptype': {1: 'ABS8', 2: 'ABS16', 3: 'ABS24', 4: 'ABS32'}[sz],
                        'sym': _sym,
                        'instr_end': sz,
                        'addend': _add_k,
                    }])
                    continue
                _iv = int(iv) & ((1 << (sz * 8)) - 1)
                _add(_sec(), _iv.to_bytes(sz, 'little'))
            continue

        s = _sec()
        mc = _CAL_RE.match(line)
        if mc and mc.group(1) in locaux:
            s.items.append(('c', mc.group(1)))
            continue
        mj = _J_RE.match(line)
        if mj:
            forme = _FORME_J[mj.group(1).lower()]
            cible = mj.group(3)
            cc = CC_ALIAS.get((mj.group(2) or 't').lower())
            if cc is not None and (cible.startswith('L') or cible in locaux):
                s.items.append(('j', cc, cible, forme))
                continue
        try:
            enc = encode_line(line)
        except Unsupported as e:
            raise AsmError(f"forme non supportée: {line!r} ({e})")
        rp = []
        for r in enc.relocs:
            ptype, delta = _KIND[r.kind]
            rp.append({'offset': r.off + delta, 'ptype': ptype, 'sym': r.sym,
                       'instr_end': len(enc.data),
                       'addend': getattr(r, 'addend', 0)})
        _add(s, enc.data, rp)

    for n in order:
        _relaxer(sections[n])
        for lab, off in sections[n].final_labels.items():
            symbols[lab] = off

    _all_labs: dict[str, int] = {}
    for n in order:
        _all_labs.update(sections[n].final_labels)
    for n in order:
        sec = sections[n]
        for off, sz, la, lb in getattr(sec, 'pending_diffs', []):
            if la not in _all_labs or lb not in _all_labs:
                raise AsmError(f"diff de labels irrésolue: {la}-{lb}")
            dv = _all_labs[la] - _all_labs[lb]
            sec.data[off:off + sz] = (dv & ((1 << (8 * sz)) - 1)).to_bytes(
                sz, 'little')

    obj = {
        'version': 1,
        'source': source,
        'publics': publics,
        'externs': externs,
        'symbols': symbols,
        'sym_secs': sym_secs,
        'sections': [
            {'name': sections[n].name, 'stype': sections[n].stype, 'org': None,
             'displacement': 'large', 'align': sections[n].align,
             'data': bytes(sections[n].data).hex(),
             'patches': sections[n].patches}
            for n in order
        ],
    }
    for sd, n in zip(obj['sections'], order):
        fl = getattr(sections[n], 'final_lignes', None)
        if fl:
            sd['lignes'] = fl
    if fichier_c:
        obj['fichier_c'] = fichier_c
    return obj

def _split_vals(rest: str) -> list[str]:
    out, buf, q, esc = [], [], None, False
    for ch in rest:
        if esc:
            buf.append(ch); esc = False; continue
        if ch == '\\':
            buf.append(ch); esc = True; continue
        if q is not None:
            buf.append(ch)
            if ch == q:
                q = None
            continue
        if ch in ('"', "'"):
            q = ch; buf.append(ch); continue
        if ch == ',':
            out.append(''.join(buf)); buf = []; continue
        buf.append(ch)
    out.append(''.join(buf))
    return [v.strip() for v in out if v.strip()]

def _const(tok: str) -> int:
    tok = tok.strip()
    if tok.startswith('"') and tok.endswith('"'):
        raise AsmError("chaîne dans db non gérée")
    try:
        return int(tok, 16) if 'x' in tok.lower() else int(tok, 10)
    except ValueError:
        raise AsmError(f"valeur data non constante: {tok!r}")

def assemble_to_json(text: str, source: str = '?') -> str:
    return json.dumps(assemble(text, source), indent=1)
