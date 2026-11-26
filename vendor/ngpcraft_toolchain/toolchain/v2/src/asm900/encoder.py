from __future__ import annotations
import re
from dataclasses import dataclass, field

R8  = ['W', 'A', 'B', 'C', 'D', 'E', 'H', 'L']
R16 = ['WA', 'BC', 'DE', 'HL', 'IX', 'IY', 'IZ', 'SP']
R32 = ['XWA', 'XBC', 'XDE', 'XHL', 'XIX', 'XIY', 'XIZ', 'XSP']
R8I  = {r: i for i, r in enumerate(R8)}
R16I = {r: i for i, r in enumerate(R16)}
R32I = {r: i for i, r in enumerate(R32)}

CC = ['F', 'LT', 'LE', 'ULE', 'OV', 'MI', 'Z', 'C',
      'T', 'GE', 'GT', 'UGT', 'NOV', 'PL', 'NZ', 'NC']
CC_ALIAS = {
    'f': 0, 'lt': 1, 'le': 2, 'ule': 3, 'ov': 4, 'pe': 4, 'mi': 5, 'm': 5,
    'z': 6, 'eq': 6, 'c': 7, 'ult': 7, 'ct': 7,
    't': 8, 'ge': 9, 'gt': 10, 'ugt': 11, 'nov': 12, 'po': 12, 'pl': 13, 'p': 13,
    'nz': 14, 'ne': 15 - 1, 'nc': 15, 'uge': 15,
}
CC_ALIAS['ne'] = 14

_EXT_BYTE: dict[str, int] = {}
_EXT_WORD: dict[str, int] = {}
for _i, _r in enumerate(R16):
    _lo = {'WA': ('A', 'W'), 'BC': ('C', 'B'), 'DE': ('E', 'D'),
           'HL': ('L', 'H')}.get(_r, (_r + 'L', _r + 'H'))
    _hi = {'WA': ('QA', 'QW'), 'BC': ('QC', 'QB'), 'DE': ('QE', 'QD'),
           'HL': ('QL', 'QH')}.get(_r, ('Q' + _r + 'L', 'Q' + _r + 'H'))
    if _r not in ('WA', 'BC', 'DE', 'HL'):
        _EXT_BYTE[_lo[0]] = 0xE0 | (_i << 2) | 0
        _EXT_BYTE[_lo[1]] = 0xE0 | (_i << 2) | 1
    _EXT_BYTE[_hi[0]] = 0xE0 | (_i << 2) | 2
    _EXT_BYTE[_hi[1]] = 0xE0 | (_i << 2) | 3
    _EXT_WORD['Q' + _r] = 0xE0 | (_i << 2) | 2

_EXT_ALU = {'add': 0x80, 'adc': 0x90, 'sub': 0xA0, 'sbc': 0xB0,
            'and': 0xC0, 'xor': 0xD0, 'or': 0xE0, 'cp': 0xF0}

_EXT_ALU_IMM = {'add': 0xC8, 'adc': 0xC9, 'sub': 0xCA, 'sbc': 0xCB,
                'and': 0xCC, 'xor': 0xCD, 'or': 0xCE, 'cp': 0xCF}
_EXT_SHIFT = {'rlc': 0xE8, 'rrc': 0xE9, 'rl': 0xEA, 'rr': 0xEB,
              'sla': 0xEC, 'sra': 0xED, 'sll': 0xEE, 'srl': 0xEF}
_EXT_BIT = {'res': 0x30, 'set': 0x31, 'chg': 0x32, 'bit': 0x33, 'tset': 0x34}
_EXT_UNARY = {'cpl': 0x06, 'neg': 0x07, 'extz': 0x12, 'exts': 0x13,
              'daa': 0x10, 'paa': 0x14, 'mirr': 0x16}

_BANKED = {}
for _bk in range(4):
    _b = _bk * 0x10
    _BANKED.update({
        f'ra{_bk}': (1, _b + 0x0), f'rw{_bk}': (1, _b + 0x1),
        f'rc{_bk}': (1, _b + 0x4), f'rb{_bk}': (1, _b + 0x5),
        f're{_bk}': (1, _b + 0x8), f'rd{_bk}': (1, _b + 0x9),
        f'rl{_bk}': (1, _b + 0xC), f'rh{_bk}': (1, _b + 0xD),
        f'rwa{_bk}': (2, _b + 0x0), f'rbc{_bk}': (2, _b + 0x4),
        f'rde{_bk}': (2, _b + 0x8), f'rhl{_bk}': (2, _b + 0xC),
        f'xwa{_bk}': (4, _b + 0x0), f'xbc{_bk}': (4, _b + 0x4),
        f'xde{_bk}': (4, _b + 0x8), f'xhl{_bk}': (4, _b + 0xC),
    })
for _i, (_lo, _hi, _p) in enumerate((('a', 'w', 'wa'), ('c', 'b', 'bc'),
                                     ('e', 'd', 'de'), ('l', 'h', 'hl'))):
    _BANKED.update({_lo + "'": (1, 0xD0 + 4 * _i), _hi + "'": (1, 0xD1 + 4 * _i),
                    _p + "'": (2, 0xD0 + 4 * _i), 'x' + _p + "'": (4, 0xD0 + 4 * _i)})

def _ext_reg(tok: str):
    t = tok.strip().upper()
    if t in _EXT_BYTE:
        return (1, _EXT_BYTE[t])
    if t in _EXT_WORD:
        return (2, _EXT_WORD[t])
    if tok.strip().lower() in _BANKED:
        return _BANKED[tok.strip().lower()]
    return None

class Unsupported(Exception):
    pass

def _inc3(mn: str, n: int) -> int:
    if not (0 <= n <= 8):
        raise Unsupported(f"{mn} {n}: le champ n vaut 1..8 (3 bits) — utiliser lda/add/sub")
    return (0x60 if mn == 'inc' else 0x68) | (n & 7)

@dataclass
class Reloc:
    off: int
    size: int
    sym: str
    kind: str
    addend: int = 0

@dataclass
class Encoded:
    data: bytes = b''
    relocs: list = field(default_factory=list)

def _imm(tok: str) -> int | None:
    tok = tok.strip()
    if tok.startswith('+'):
        tok = tok[1:]
    try:
        if 'x' in tok.lower():
            return int(tok, 16)
        return int(tok, 10)
    except ValueError:
        return None

def _split_ops(rest: str) -> list[str]:
    return [o.strip() for o in rest.split(',')] if rest.strip() else []

def _mem_r32_disp(op: str):
    if not (op.startswith('(') and op.endswith(')')):
        return None
    inner = op[1:-1].strip()
    for r in R32:
        if inner == r:
            return (R32I[r], 0)
        if inner.startswith(r + '+') or inner.startswith(r + '-'):
            d = _imm(inner[len(r):])
            if d is not None:
                return (R32I[r], d)
    return None

def _mem_sans_disp(op: str) -> bool:
    if not (op.startswith('(') and op.endswith(')')):
        return False
    return op[1:-1].strip() in R32I

def _mem_pfx(base_d8: int, r32: int, sans_disp: bool, d: int) -> list[int]:
    if sans_disp:
        return [(base_d8 - 8) | r32]
    return [base_d8 | r32, d & 0xFF]

_REG_NAMES = sorted(
    set(R8) | set(R16) | set(R32) | set(_EXT_BYTE) | set(_EXT_WORD),
    key=len, reverse=True)
_REG_CANON_RE = re.compile(r"\b(" + "|".join(_REG_NAMES) + r")\b", re.I)

def _canon(op: str) -> str:
    return _REG_CANON_RE.sub(lambda m: m.group(1).upper(), op)

def encode_line(text: str) -> Encoded:
    e = _encode_line_brut(text)
    for r in e.relocs:
        if isinstance(r.sym, str) and (r.sym.upper() in R8I or r.sym.upper() in R16I
                                       or r.sym.upper() in R32I):
            raise Unsupported(f"registre pris pour un symbole : {text.strip()!r}")
    return e

_BASES_TAILLE = frozenset((
    'ld', 'cp', 'add', 'adc', 'sub', 'sbc', 'and', 'or', 'xor', 'inc', 'dec',
    'push', 'pop', 'rlc', 'rrc', 'rl', 'rr', 'sla', 'sra', 'sll', 'srl', 'neg', 'cpl'))

def _encode_line_brut(text: str) -> Encoded:
    s = text.strip()
    parts = s.split(None, 1)
    mn = parts[0].lower()
    ops = [_canon(o) for o in _split_ops(parts[1])] if len(parts) > 1 else []
    if mn in ('jp', 'call', 'cal') and len(ops) == 1             and re.fullmatch(r'x(?:wa|bc|de|hl)[0-3](?:\s*[+-].+)?', ops[0], re.I):
        ops = ['t', ops[0]]
    if mn in ('pushb', 'popb') and len(ops) == 1 and ops[0].startswith('('):
        mn = mn[:-1]
    _n_mn = 0
    if mn.endswith('w') and mn[:-1] in _BASES_TAILLE:
        _n_mn = 2
    for _k, _o in enumerate(ops):
        _pi = re.fullmatch(r'\(\s*(X\w+)\s*\+\s*\)', _o)
        _pd = re.fullmatch(r'\(\s*-\s*(X\w+)\s*\)', _o)
        if _pi is not None or _pd is not None:
            _oth = ops[1 - _k] if len(ops) == 2 else ''
            _n = 1 if _oth in R8I else (2 if _oth in R16I else (4 if _oth in R32I
                                                              else (_n_mn or 1)))
            if mn in ('mul', 'muls', 'div', 'divs') and _oth in (R16I.keys() | R32I.keys()):
                _n //= 2
            if _pi is not None:
                ops[_k] = '(' + _pi.group(1) + '+:' + str(_n) + ')'
            else:
                ops[_k] = '(-' + _pd.group(1) + ':' + str(_n) + ')'

    FIXED = {
        'nop': 0x00, 'reti': 0x07, 'ret': 0x0E, 'incf': 0x0C, 'decf': 0x0D,
        'rcf': 0x10, 'scf': 0x11, 'ccf': 0x12, 'zcf': 0x13, 'halt': 0x05,
    }
    if mn in FIXED and not ops:
        return Encoded(bytes([FIXED[mn]]))
    FIXED2 = {'ldir': b'\x83\x11', 'ldirw': b'\x93\x11'}
    if mn in FIXED2 and not ops:
        return Encoded(FIXED2[mn])
    _ops_u = [o.upper() for o in ops]
    if len(mn) > 1 and mn.endswith('b') and len(ops) >= 1:
        _d = _ops_u[0]
        _dst_octet = (_d in R8) or (_ext_reg(ops[0]) is not None
                                    and _ext_reg(ops[0])[0] == 1)
        if _dst_octet and mn[:-1] in ('ld', 'cp', 'add', 'sub', 'and',
                                      'or', 'xor', 'inc', 'dec'):
            mn = mn[:-1]
    if mn == 'push' and _ops_u == ['A']:
        return Encoded(b'\x14')
    if mn == 'pop' and _ops_u == ['A']:
        return Encoded(b'\x15')
    if mn == 'push' and _ops_u == ['F']:
        return Encoded(b'\x18')
    if mn == 'pop' and _ops_u == ['F']:
        return Encoded(b'\x19')
    if mn == 'push' and _ops_u == ['SR']:
        return Encoded(b'\x02')
    if mn == 'pop' and _ops_u == ['SR']:
        return Encoded(b'\x03')

    if mn == 'ret' and len(ops) == 1 and ops[0].lower() in CC_ALIAS:
        cc = CC_ALIAS[ops[0].lower()]
        return Encoded(bytes([0xB0, 0xF0 | cc]))

    ext = _ext_reg(ops[0]) if ops else None
    ext2 = _ext_reg(ops[1]) if len(ops) > 1 else None
    if mn in ('lda', 'jp', 'call', 'cal'):
        ext = ext2 = None
    if ext is not None or ext2 is not None:
        return _encode_ext(mn, ops, ext, ext2)

    if mn == 'push' and len(ops) == 1:
        if ops[0] in R16I:
            return Encoded(bytes([0x28 | R16I[ops[0]]]))
        if ops[0] in R32I:
            return Encoded(bytes([0x38 | R32I[ops[0]]]))
    if mn == 'pop' and len(ops) == 1:
        if ops[0] in R16I:
            return Encoded(bytes([0x48 | R16I[ops[0]]]))
        if ops[0] in R32I:
            return Encoded(bytes([0x58 | R32I[ops[0]]]))

    if mn == 'cp' and len(ops) == 2:
        _n = _imm(ops[1])
        if _n is not None and 0 <= _n <= 7:
            for _tbl, _pfx in ((R8I, 0xC8), (R16I, 0xD8)):
                if ops[0] in _tbl:
                    return Encoded(bytes([_pfx | _tbl[ops[0]], 0xD8 + _n]))

    if mn == 'ld' and len(ops) == 2:
        _n = _imm(ops[1])
        if _n is not None and 0 <= _n <= 7:
            for _tbl, _pfx in ((R16I, 0xD8), (R32I, 0xE8)):
                if ops[0] in _tbl:
                    return Encoded(bytes([_pfx | _tbl[ops[0]], 0xA8 + _n]))

    if mn == 'ld' and len(ops) == 2:
        dst, src = ops
        imm = _imm(src)
        if imm is not None:
            if dst in R8I:
                return Encoded(bytes([0x20 | R8I[dst], imm & 0xFF]))
            if dst in R16I:
                return Encoded(bytes([0x30 | R16I[dst], imm & 0xFF, (imm >> 8) & 0xFF]))
            if dst in R32I:
                return Encoded(bytes([0x40 | R32I[dst],
                                      imm & 0xFF, (imm >> 8) & 0xFF,
                                      (imm >> 16) & 0xFF, (imm >> 24) & 0xFF]))
        sy = re.fullmatch(r'_\w+|L\d+', src)
        if sy is not None:
            if dst in R32I:
                return Encoded(bytes([0x40 | R32I[dst], 0, 0, 0, 0]),
                               [Reloc(1, 4, src, 'abs32')])
            if dst in R16I:
                return Encoded(bytes([0x30 | R16I[dst], 0, 0]),
                               [Reloc(1, 2, src, 'abs16')])
        m = _mem_r32_disp(src)
        if m is not None and dst in (R8I | R16I | R32I | {}):
            r32, d = m
            nd = _mem_sans_disp(src)
            if -128 <= d <= 127:
                if dst in R8I:
                    return Encoded(bytes(_mem_pfx(0x88, r32, nd, d) + [0x20 | R8I[dst]]))
                if dst in R16I:
                    return Encoded(bytes(_mem_pfx(0x98, r32, nd, d) + [0x20 | R16I[dst]]))
                if dst in R32I:
                    return Encoded(bytes(_mem_pfx(0xA8, r32, nd, d) + [0x20 | R32I[dst]]))
        m = _mem_r32_disp(dst)
        if m is not None:
            r32, d = m
            nd = _mem_sans_disp(dst)
            if -128 <= d <= 127:
                if src in R8I:
                    return Encoded(bytes(_mem_pfx(0xB8, r32, nd, d) + [0x40 | R8I[src]]))
                if src in R16I:
                    return Encoded(bytes(_mem_pfx(0xB8, r32, nd, d) + [0x50 | R16I[src]]))
                if src in R32I:
                    return Encoded(bytes(_mem_pfx(0xB8, r32, nd, d) + [0x60 | R32I[src]]))

    def _sym_off(op):
        m = re.fullmatch(r'\(?\s*(_\w+|L\d+|S\d+)\s*(?:([+-])\s*(\w+))?\s*\)?', op)
        if not m:
            return None
        add = 0
        if m.group(2):
            v = _imm(m.group(3))
            if v is None:
                return None
            if v > 0x7FFFFFFF:
                v -= 0x100000000
            add = v if m.group(2) == '+' else -v
        return (m.group(1), add)

    def _sym(op):
        r = _sym_off(op)
        return r[0] if r else None

    def _bare_sym_off(op):
        return None if op.startswith('(') else _sym_off(op)

    if mn in ('jp', 'call', 'cal') and len(ops) == 1:
        _ft = re.fullmatch(r'(0x[0-9a-fA-F]+|\d+)\s*:\s*(16|24)', ops[0].strip())
        if _ft is not None:
            _v, _t = _imm(_ft.group(1)), int(_ft.group(2))
            if not (0 <= _v < (1 << _t)):
                raise Unsupported(f"{mn} {ops[0]} : adresse hors de la taille :{_t}")
            _op = (0x1A if mn == 'jp' else 0x1C) + (1 if _t == 24 else 0)
            return Encoded(bytes([_op] + [(_v >> _s) & 0xFF for _s in range(0, _t, 8)]))

    if mn == 'jp' and len(ops) == 1:
        v = _imm(ops[0])
        if v is not None:
            if v <= 0xFFFF:
                return Encoded(bytes([0x1A, v & 0xFF, (v >> 8) & 0xFF]))
            return Encoded(bytes([0x1B, v & 0xFF, (v >> 8) & 0xFF, (v >> 16) & 0xFF]))
        t = ops[0].strip()
        if re.fullmatch(r'\.?\w+', t) and t not in R8I and t not in R16I \
                and t not in R32I:
            return Encoded(bytes([0x1B, 0, 0, 0]), [Reloc(1, 3, t, 'abs24')])

    if mn in ('cal', 'call') and len(ops) == 1:
        _v = _imm(ops[0])
        if _v is not None:
            if _v <= 0xFFFF:
                return Encoded(bytes([0x1C, _v & 0xFF, (_v >> 8) & 0xFF]))
            return Encoded(bytes([0x1D, _v & 0xFF, (_v >> 8) & 0xFF,
                                  (_v >> 16) & 0xFF]))
        tgt = _sym(ops[0])
        if tgt is None and re.fullmatch(r'\.?[A-Za-z_]\w*', ops[0]) \
                and ops[0] not in R8I and ops[0] not in R16I and ops[0] not in R32I:
            tgt = ops[0]
        if tgt is not None:
            return Encoded(b'\x1d\x00\x00\x00', [Reloc(1, 3, tgt, 'abs24')])

    _ext = lambda o: _sym(o) and not re.fullmatch(r'L\d+', _sym(o))
    if mn == 'j' and 1 <= len(ops) <= 2:
        if len(ops) == 1 and _ext(ops[0]):
            return Encoded(b'\x1b\x00\x00\x00', [Reloc(1, 3, _sym(ops[0]), 'abs24')])
        if len(ops) == 2 and ops[0].lower() in CC_ALIAS and _ext(ops[1]):
            cc = CC_ALIAS[ops[0].lower()]
            return Encoded(bytes([0xF2, 0, 0, 0, 0xD0 | cc]),
                           [Reloc(1, 3, _sym(ops[1]), 'abs24')])

    if mn in ('j', 'jr', 'jrl') and 1 <= len(ops) <= 2:
        if len(ops) == 2 and ops[0].lower() in CC_ALIAS and _sym(ops[1]):
            cc = CC_ALIAS[ops[0].lower()]
            return Encoded(bytes([0x70 | cc, 0, 0]), [Reloc(1, 2, _sym(ops[1]), 'rel16')])
        if len(ops) == 1 and _sym(ops[0]):
            return Encoded(bytes([0x70 | 8, 0, 0]), [Reloc(1, 2, _sym(ops[0]), 'rel16')])

    if mn == 'ld' and len(ops) == 2 and _sym_off(ops[1]) and ops[1].startswith('('):
        dst = ops[0]
        rel = _sym_off(ops[1])
        if dst in R8I:
            return Encoded(bytes([0xC2, 0, 0, 0, 0x20 | R8I[dst]]),
                           [Reloc(1, 3, rel[0], 'abs24f', rel[1])])
        if dst in R16I:
            return Encoded(bytes([0xD2, 0, 0, 0, 0x20 | R16I[dst]]),
                           [Reloc(1, 3, rel[0], 'abs24f', rel[1])])
        if dst in R32I:
            return Encoded(bytes([0xE2, 0, 0, 0, 0x20 | R32I[dst]]),
                           [Reloc(1, 3, rel[0], 'abs24f', rel[1])])

    MEMOP = {'ld': 0x20, 'add': 0x80, 'adc': 0x90, 'sub': 0xA0, 'sbc': 0xB0,
             'and': 0xC0, 'xor': 0xD0, 'or': 0xE0, 'cp': 0xF0}
    if mn in MEMOP and len(ops) == 2:
        m = _mem_r32_disp(ops[1])
        if m is not None and -128 <= m[1] <= 127:
            r32, d = m
            nd = _mem_sans_disp(ops[1])
            dst = ops[0]
            if dst in R8I:
                return Encoded(bytes(_mem_pfx(0x88, r32, nd, d) + [MEMOP[mn] | R8I[dst]]))
            if dst in R16I:
                return Encoded(bytes(_mem_pfx(0x98, r32, nd, d) + [MEMOP[mn] | R16I[dst]]))
            if dst in R32I:
                return Encoded(bytes(_mem_pfx(0xA8, r32, nd, d) + [MEMOP[mn] | R32I[dst]]))

    ALU_MI = {'add': 0x38, 'adc': 0x39, 'sub': 0x3A, 'sbc': 0x3B,
              'and': 0x3C, 'xor': 0x3D, 'or': 0x3E, 'cp': 0x3F}
    if len(mn) >= 3 and mn[-1] in 'wb' and mn[:-1] in ALU_MI and len(ops) == 2:
        base, size = mn[:-1], mn[-1]
        m = _mem_r32_disp(ops[0])
        imm = _imm(ops[1])
        if m is not None and imm is not None and -128 <= m[1] <= 127:
            r32, d = m
            nd = _mem_sans_disp(ops[0])
            body = _mem_pfx(0x98 if size == 'w' else 0x88, r32, nd, d)
            body += [ALU_MI[base], imm & 0xFF]
            if size == 'w':
                body.append((imm >> 8) & 0xFF)
            return Encoded(bytes(body))

    def _rinfo(r):
        if r in R8I:  return ('b', R8I[r], 0xC8 | R8I[r])
        if r in R16I: return ('w', R16I[r], 0xD8 | R16I[r])
        if r in R32I: return ('l', R32I[r], 0xE8 | R32I[r])
        return None

    UNARY = {'cpl': 0x06, 'neg': 0x07, 'extz': 0x12, 'exts': 0x13, 'daa': 0x10}
    if mn in UNARY and len(ops) == 1 and _rinfo(ops[0]):
        _, _, pfx = _rinfo(ops[0])
        return Encoded(bytes([pfx, UNARY[mn]]))

    if mn in ('inc', 'dec') and len(ops) == 2 and _rinfo(ops[1]):
        n = _imm(ops[0])
        if n is not None:
            _, _, pfx = _rinfo(ops[1])
            return Encoded(bytes([pfx, _inc3(mn, n)]))

    SHIFT = {'rlc': 0xE8, 'rrc': 0xE9, 'rl': 0xEA, 'rr': 0xEB,
             'sla': 0xEC, 'sra': 0xED, 'sll': 0xEE, 'srl': 0xEF}
    if mn in SHIFT and len(ops) == 2 and _rinfo(ops[1]):
        cnt = _imm(ops[0])
        if cnt is not None:
            _, _, pfx = _rinfo(ops[1])
            return Encoded(bytes([pfx, SHIFT[mn], cnt & 0x0F]))

    if mn in ('mul', 'muls', 'div', 'divs') and len(ops) == 2:
        op = ('mul', 'muls', 'div', 'divs').index(mn)
        if ops[0] in ('IX', 'IY', 'IZ'):
            imm = _imm(ops[1])
            if imm is None:
                raise Unsupported(f"{mn} {ops[0]},{ops[1]} : forme octet "
                                  "refusée par asm900 (Operand type mismatch)")
            return Encoded(bytes([0xC7, _EXT_BYTE[ops[0] + 'L'], 0x08 + op,
                                  imm & 0xFF]))
        imm = _imm(ops[1])
        if imm is not None:
            if ops[0] in R32I:
                pfx = 0xD8 | R32I[ops[0]]
                return Encoded(bytes([pfx, 0x08 + op, imm & 0xFF, (imm >> 8) & 0xFF]))
            if ops[0] in R16I:
                pfx = 0xC8 | ((R16I[ops[0]] << 1) | 1)
                return Encoded(bytes([pfx, 0x08 + op, imm & 0xFF]))

    ALU_RR = {'add': 0x80, 'ld': 0x88, 'adc': 0x90, 'sub': 0xA0, 'sbc': 0xB0,
              'and': 0xC0, 'xor': 0xD0, 'or': 0xE0, 'cp': 0xF0}
    if mn in ALU_RR and len(ops) == 2 and _rinfo(ops[0]) and _rinfo(ops[1]):
        (szd, di, _), (szs, si, pfx) = _rinfo(ops[0]), _rinfo(ops[1])
        if szd == szs:
            return Encoded(bytes([pfx, ALU_RR[mn] | di]))

    ALU_RI = {'add': 0xC8, 'adc': 0xC9, 'sub': 0xCA, 'sbc': 0xCB,
              'and': 0xCC, 'xor': 0xCD, 'or': 0xCE, 'cp': 0xCF}
    if mn in ALU_RI and len(ops) == 2 and _rinfo(ops[0]):
        imm = _imm(ops[1])
        if imm is not None:
            sz, _, pfx = _rinfo(ops[0])
            body = [pfx, ALU_RI[mn], imm & 0xFF]
            if sz == 'w':
                body.append((imm >> 8) & 0xFF)
            elif sz == 'l':
                body += [(imm >> 8) & 0xFF, (imm >> 16) & 0xFF, (imm >> 24) & 0xFF]
            return Encoded(bytes(body))

    if mn == 'scc' and len(ops) == 2 and ops[0].lower() in CC_ALIAS and _rinfo(ops[1]):
        _, _, pfx = _rinfo(ops[1])
        return Encoded(bytes([pfx, 0x70 | CC_ALIAS[ops[0].lower()]]))

    BIT2 = {'res': 0x30, 'set': 0x31, 'chg': 0x32, 'bit': 0x33, 'tset': 0x34}
    if mn in BIT2 and len(ops) == 2 and _rinfo(ops[1]):
        bit = _imm(ops[0])
        if bit is not None:
            _, _, pfx = _rinfo(ops[1])
            return Encoded(bytes([pfx, BIT2[mn], bit & 0x0F]))

    def _mem_prefix(mem_code, zz):
        return 0x80 | (zz << 4) | ((mem_code & 0x10) << 2) | (mem_code & 0x0F)

    def _mem_operand(op):
        so = _sym_off(op)
        if so is not None and op.startswith('('):
            return (18, [0, 0, 0], Reloc(0, 3, so[0], 'abs24f', so[1]))
        pi = re.fullmatch(r'\((X\w+)\+:(\d+)\)', op)
        if pi is not None and pi.group(1) in R32I:
            n = int(pi.group(2))
            if n in (1, 2, 4):
                sub = {1: 0, 2: 1, 4: 2}[n]
                return (21, [0xE0 | (R32I[pi.group(1)] << 2) | sub], None)
        pd = re.fullmatch(r'\(-(X\w+):(\d+)\)', op)
        if pd is not None and pd.group(1) in R32I:
            n = int(pd.group(2))
            if n in (1, 2, 4):
                sub = {1: 0, 2: 1, 4: 2}[n]
                return (20, [0xE0 | (R32I[pd.group(1)] << 2) | sub], None)
        ia = re.fullmatch(r'\((0x[0-9a-fA-F]+|\d+)\s*:\s*(8|16|24)\)', op)
        if ia is not None:
            v, t = _imm(ia.group(1)), int(ia.group(2))
            if v is not None and 0 <= v < (1 << t):
                return ({8: 16, 16: 17, 24: 18}[t],
                        [(v >> s) & 0xFF for s in range(0, t, 8)], None)
            raise Unsupported(f"adresse {ia.group(1)} hors de la taille :{t}")
        io = re.fullmatch(r'\((0x[0-9a-fA-F]+|\d+)\)', op)
        if io is not None:
            v = _imm(io.group(1))
            if v is not None:
                if v < 0x100:
                    return (16, [v & 0xFF], None)
                if v < 0x10000:
                    return (17, [v & 0xFF, (v >> 8) & 0xFF], None)
                if v < 0x1000000:
                    return (18, [v & 0xFF, (v >> 8) & 0xFF,
                                 (v >> 16) & 0xFF], None)
        ix = re.fullmatch(r'\((X\w+)\+(\w+)\)', op)
        if ix is not None and ix.group(1) in R32I:
            base, idx = R32I[ix.group(1)], ix.group(2)
            if idx in R16I:
                return (19, [0x07, 0xE0 | (base << 2), 0xE0 | (R16I[idx] << 2)], None)
            if idx in _EXT_WORD:
                return (19, [0x07, 0xE0 | (base << 2), _EXT_WORD[idx]], None)
            if idx in R8I:
                _r = R8I[idx]
                _code = ((_r >> 1) << 2) | (0 if (_r & 1) else 1)
                return (19, [0x03, 0xE0 | (base << 2), 0xE0 | _code], None)
            if idx in _EXT_BYTE:
                return (19, [0x03, 0xE0 | (base << 2), _EXT_BYTE[idx]], None)
        bk = re.fullmatch(r'\(\s*(X(?:WA|BC|DE|HL)[0-3])\s*(?:([+-])\s*(\w+))?\s*\)', op, re.I)
        if bk is not None:
            code = _BANKED[bk.group(1).lower()][1]
            if bk.group(2) is None:
                return (19, [code], None)
            t = bk.group(3)
            d = _imm(t)
            if d is not None:
                d = -d if bk.group(2) == '-' else d
                if not -32768 <= d <= 32767:
                    raise Unsupported(f"déplacement {d} hors de 16 bits")
                return (19, [code | 1, d & 0xFF, (d >> 8) & 0xFF], None)
            if bk.group(2) == '+':
                tu = t.upper()
                if tu in R16I:
                    return (19, [0x07, code, 0xE0 | (R16I[tu] << 2)], None)
                if tu in _EXT_WORD:
                    return (19, [0x07, code, _EXT_WORD[tu]], None)
                if tu in R8I:
                    _r = R8I[tu]
                    return (19, [0x03, code, 0xE0 | ((_r >> 1) << 2) | (0 if _r & 1 else 1)], None)
                if tu in _EXT_BYTE:
                    return (19, [0x03, code, _EXT_BYTE[tu]], None)
        dt = re.fullmatch(r'\(\s*(X\w+)\s*([+-])\s*(0x[0-9a-fA-F]+|\d+)\s*:\s*(8|16)\s*\)', op)
        if dt is not None and dt.group(1) in R32I:
            r32 = R32I[dt.group(1)]
            d = int(dt.group(3), 0) * (-1 if dt.group(2) == '-' else 1)
            if dt.group(4) == '8':
                if not -128 <= d <= 127:
                    raise Unsupported(f"déplacement {d} hors de :8")
                return (8 + r32, [d & 0xFF], None)
            if not -32768 <= d <= 32767:
                raise Unsupported(f"déplacement {d} hors de :16")
            return (19, [0xE0 | (r32 << 2) | 1, d & 0xFF, (d >> 8) & 0xFF], None)
        m = _mem_r32_disp(op)
        if m is not None:
            r32, d = m
            if d == 0 and op.replace(' ', '') == f'({R32[r32]})':
                return (r32, [], None)
            if -128 <= d <= 127:
                return (8 + r32, [d & 0xFF], None)
            return (19, [0xE0 | (r32 << 2) | 1, d & 0xFF, (d >> 8) & 0xFF], None)
        return None

    if mn in ALU_RI and len(ops) == 2 and ops[0] in R32I:
        so = _bare_sym_off(ops[1])
        if so is not None:
            body = bytes([0xE8 | R32I[ops[0]], ALU_RI[mn], 0, 0, 0, 0])
            return Encoded(body, [Reloc(2, 4, so[0], 'abs32', so[1])])

    if mn == 'bit' and len(ops) == 2:
        n = _imm(ops[0])
        mo = _mem_operand(ops[1]) if n is not None and ops[1].startswith('(') else None
        if mo is not None:
            mem_code, extra, rel = mo
            pfx = _mem_prefix(mem_code, 3)
            relocs = [Reloc(1, 3, rel.sym, 'abs24f', rel.addend)] if rel else []
            return Encoded(bytes([pfx] + extra + [0xC8 | (n & 7)]), relocs)

    if mn == 'lda' and len(ops) == 2 and (ops[0] in R16I or ops[0] in R32I):
        addr = ops[1] if ops[1].startswith('(') else f'({ops[1]})'
        _t = 4 if ops[0] in R32I else 2
        addr = re.sub(r'^\((X\w+)\+\)$', lambda m_: f'({m_.group(1)}+:{_t})', addr)
        addr = re.sub(r'^\(-(X\w+)\)$', lambda m_: f'(-{m_.group(1)}:{_t})', addr)
        so = _sym_off(addr)
        if so is not None:
            pfx = _mem_prefix(18, 3)
            opb = (0x20 | R16I[ops[0]]) if ops[0] in R16I else (0x30 | R32I[ops[0]])
            return Encoded(bytes([pfx, 0, 0, 0, opb]),
                           [Reloc(1, 3, so[0], 'abs24f', so[1])])
        mo = _mem_operand(addr)
        if mo is not None:
            mem_code, extra, rel = mo
            pfx = _mem_prefix(mem_code, 3)
            opb = (0x20 | R16I[ops[0]]) if ops[0] in R16I else (0x30 | R32I[ops[0]])
            relocs = [Reloc(1, 3, rel.sym, 'abs24f', rel.addend)] if rel is not None else []
            return Encoded(bytes([pfx] + extra + [opb]), relocs)

    ALU_MR = {'add': 0x88, 'adc': 0x98, 'sub': 0xA8, 'sbc': 0xB8,
              'and': 0xC8, 'xor': 0xD8, 'or': 0xE8, 'cp': 0xF8}
    mn_alu = mn[:-1] if (len(mn) >= 3 and mn[-1] in 'bwl'
                         and mn[:-1] in ALU_MR) else mn
    if mn_alu in ('ld', *ALU_MR) and len(ops) == 2 and _rinfo(ops[1]):
        mo = _mem_operand(ops[0])
        if mo is not None:
            mem_code, extra, rel = mo
            szr, ridx, _ = _rinfo(ops[1])
            if mn_alu == 'ld':
                zz = 3
                opb = {'b': 0x40, 'w': 0x50, 'l': 0x60}[szr] | ridx
            else:
                zz = {'b': 0, 'w': 1, 'l': 2}[szr]
                opb = ALU_MR[mn_alu] | ridx
            pfx = _mem_prefix(mem_code, zz)
            relocs = [Reloc(1, 3, rel.sym, 'abs24f', rel.addend)] if rel is not None else []
            return Encoded(bytes([pfx] + extra + [opb]), relocs)

    if mn == 'push' and len(ops) == 1 and _imm(ops[0]) is not None:
        return Encoded(bytes([0x09, _imm(ops[0]) & 0xFF]))
    if mn == 'pushw' and len(ops) == 1 and _imm(ops[0]) is not None:
        v = _imm(ops[0])
        return Encoded(bytes([0x0B, v & 0xFF, (v >> 8) & 0xFF]))
    if mn == 'pushw' and len(ops) == 1:
        hi = re.fullmatch(r'([A-Za-z_]\w*)\s*>>\s*16', ops[0])
        lo = re.fullmatch(r'([A-Za-z_]\w*)\s*&\s*0x[fF]+', ops[0])
        if hi:
            return Encoded(b'\x0b\x00\x00', [Reloc(1, 2, hi.group(1), 'high16')])
        if lo:
            return Encoded(b'\x0b\x00\x00', [Reloc(1, 2, lo.group(1), 'low16')])

    SHIFT_A = {'rlc': 0xF8, 'rrc': 0xF9, 'rl': 0xFA, 'rr': 0xFB,
               'sla': 0xFC, 'sra': 0xFD, 'sll': 0xFE, 'srl': 0xFF}
    if mn in SHIFT_A and len(ops) == 2 and ops[0] == 'A' and _rinfo(ops[1]):
        _, _, pfx = _rinfo(ops[1])
        return Encoded(bytes([pfx, SHIFT_A[mn]]))

    if mn in ('push', 'pushw') and len(ops) == 1:
        mo = _mem_operand(ops[0])
        if mo is not None:
            mem_code, extra, rel = mo
            zz = 1 if mn == 'pushw' else 0
            pfx = _mem_prefix(mem_code, zz)
            relocs = [Reloc(1, 3, rel.sym, 'abs24f', rel.addend)] if rel else []
            return Encoded(bytes([pfx] + extra + [0x04]), relocs)

    if mn in ('ldb', 'ldw', 'ld') and len(ops) == 2:
        _a = ops[0]
        if _a.startswith('(') and _a.endswith(')'):
            _adr = _imm(_a[1:-1].strip())
            _v = _imm(ops[1])
            if _adr is not None and _v is not None and 0 <= _adr <= 0xFF:
                if mn == 'ldb' or (mn == 'ld' and 0 <= _v <= 0xFF):
                    return Encoded(bytes([0x08, _adr, _v & 0xFF]))
                if mn == 'ldw':
                    return Encoded(
                        bytes([0x0A, _adr, _v & 0xFF, (_v >> 8) & 0xFF]))

    if mn in ('ldb', 'ldw') and len(ops) == 2:
        mo = _mem_operand(ops[0])
        imm = _imm(ops[1])
        if mo is not None and imm is not None:
            mem_code, extra, rel = mo
            pfx = _mem_prefix(mem_code, 3)
            if mn == 'ldb':
                body = [pfx] + extra + [0x00, imm & 0xFF]
            else:
                body = [pfx] + extra + [0x02, imm & 0xFF, (imm >> 8) & 0xFF]
            relocs = [Reloc(1, 3, rel.sym, 'abs24f', rel.addend)] if rel else []
            return Encoded(bytes(body), relocs)

    if len(mn) >= 3 and mn[-1] in 'wb' and mn[:-1] in ALU_MI and len(ops) == 2:
        base, size = mn[:-1], mn[-1]
        mo = _mem_operand(ops[0])
        imm = _imm(ops[1])
        if mo is not None and imm is not None:
            mem_code, extra, rel = mo
            zz = 1 if size == 'w' else 0
            pfx = _mem_prefix(mem_code, zz)
            body = [pfx] + extra + [ALU_MI[base], imm & 0xFF]
            if size == 'w':
                body.append((imm >> 8) & 0xFF)
            relocs = [Reloc(1, 3, rel.sym, 'abs24f', rel.addend)] if rel else []
            return Encoded(bytes(body), relocs)

    if (mn[:3] in ('inc', 'dec') and (mn in ('inc', 'dec') or mn[-1] in 'wb')
            and len(ops) == 2):
        base = mn[:3]
        size = mn[-1] if mn[-1] in 'wb' else 'b'
        n = _imm(ops[0])
        mo = _mem_operand(ops[1])
        if n is not None and mo is not None:
            mem_code, extra, rel = mo
            zz = 1 if size == 'w' else 0
            pfx = _mem_prefix(mem_code, zz)
            opb = _inc3(base, n)
            relocs = [Reloc(1, 3, rel.sym, 'abs24f', rel.addend)] if rel else []
            return Encoded(bytes([pfx] + extra + [opb]), relocs)

    MULDIV_M = {'mul': 0x40, 'muls': 0x48, 'div': 0x50, 'divs': 0x58}
    if mn in MULDIV_M and len(ops) == 2 and ops[0] in R32I:
        mo = _mem_operand(ops[1])
        if mo is not None:
            mem_code, extra, rel = mo
            pfx = _mem_prefix(mem_code, 1)
            relocs = [Reloc(1, 3, rel.sym, 'abs24f', rel.addend)] if rel else []
            return Encoded(bytes([pfx] + extra + [MULDIV_M[mn] | R32I[ops[0]]]), relocs)

    SHIFT_M = {'rlc': 0x78, 'rrc': 0x79, 'rl': 0x7A, 'rr': 0x7B,
               'sla': 0x7C, 'sra': 0x7D, 'sll': 0x7E, 'srl': 0x7F}
    if len(mn) >= 3 and mn[-1] in 'wb' and mn[:-1] in SHIFT_M and len(ops) == 1:
        mo = _mem_operand(ops[0])
        if mo is not None:
            mem_code, extra, rel = mo
            zz = 1 if mn[-1] == 'w' else 0
            relocs = [Reloc(1, 3, rel.sym, 'abs24f', rel.addend)] if rel else []
            return Encoded(bytes([_mem_prefix(mem_code, zz)] + extra + [SHIFT_M[mn[:-1]]]), relocs)

    MEMLD = {'ld': 0x20, 'add': 0x80, 'adc': 0x90, 'sub': 0xA0, 'sbc': 0xB0,
             'and': 0xC0, 'xor': 0xD0, 'or': 0xE0, 'cp': 0xF0}
    if mn in MEMLD and len(ops) == 2 and _rinfo(ops[0]):
        mo = _mem_operand(ops[1])
        if mo is not None:
            mem_code, extra, rel = mo
            szr, ridx, _ = _rinfo(ops[0])
            zz = {'b': 0, 'w': 1, 'l': 2}[szr]
            pfx = _mem_prefix(mem_code, zz)
            relocs = [Reloc(1, 3, rel.sym, 'abs24f', rel.addend)] if rel else []
            return Encoded(bytes([pfx] + extra + [MEMLD[mn] | ridx]), relocs)

    if mn in ('ld', 'ldb', 'ldw') and len(ops) == 2 and _rinfo(ops[1]):
        mo = _mem_operand(ops[0])
        if mo is not None:
            mem_code, extra, rel = mo
            szr, ridx, _ = _rinfo(ops[1])
            pfx = _mem_prefix(mem_code, 3)
            opb = {'b': 0x40, 'w': 0x50, 'l': 0x60}[szr] | ridx
            relocs = [Reloc(1, 3, rel.sym, 'abs24f', rel.addend)] if rel else []
            return Encoded(bytes([pfx] + extra + [opb]), relocs)

    if len(mn) >= 3 and mn[-1] in 'wb' and len(ops) == 2:
        base = mn[:-1]
        opmap = {'ld': None, **{k: v for k, v in ALU_MI.items()}}
        if base in opmap:
            mo = _mem_operand(ops[0])
            imm = _imm(ops[1])
            if mo is not None and imm is not None:
                mem_code, extra, rel = mo
                size = mn[-1]
                if base == 'ld':
                    zz = 3
                    body = [_mem_prefix(mem_code, zz)] + extra
                    body += [0x00, imm & 0xFF] if size == 'b' else [0x02, imm & 0xFF, (imm >> 8) & 0xFF]
                else:
                    zz = 1 if size == 'w' else 0
                    body = [_mem_prefix(mem_code, zz)] + extra + [ALU_MI[base], imm & 0xFF]
                    if size == 'w':
                        body.append((imm >> 8) & 0xFF)
                relocs = [Reloc(1, 3, rel.sym, 'abs24f', rel.addend)] if rel else []
                return Encoded(bytes(body), relocs)

    QREG = {'QWA': 0xE2, 'QBC': 0xE6, 'QDE': 0xEA, 'QHL': 0xEE}
    QUNARY = {'cpl': 0x06, 'neg': 0x07, 'extz': 0x12, 'exts': 0x13}
    if mn in QUNARY and len(ops) == 1 and ops[0] in QREG:
        return Encoded(bytes([0xD7, QREG[ops[0]], QUNARY[mn]]))
    if mn == 'ld' and len(ops) == 2:
        d, s = ops
        if d in QREG and _imm(s) is not None:
            v = _imm(s)
            if 0 <= v <= 7:
                return Encoded(bytes([0xD7, QREG[d], 0xA8 | v]))
            return Encoded(bytes([0xD7, QREG[d], 0x03, v & 0xFF, (v >> 8) & 0xFF]))
        if d in R16I and s in QREG:
            return Encoded(bytes([0xD7, QREG[s], 0x88 | R16I[d]]))
        if d in QREG and s in R16I:
            return Encoded(bytes([0xD7, QREG[d], 0x98 | R16I[s]]))

    MULDIV_R = {'mul': 0x40, 'muls': 0x48, 'div': 0x50, 'divs': 0x58}
    if mn in MULDIV_R and len(ops) == 2:
        dst, src = ops
        if dst in R32I and src in R16I:
            return Encoded(bytes([0xD8 | R16I[src], MULDIV_R[mn] | R32I[dst]]))
        if dst in R16I and src in R8I:
            return Encoded(bytes([0xC8 | R8I[src],
                                  MULDIV_R[mn] | ((R16I[dst] << 1) | 1)]))
        if dst in R16I and src in _EXT_BYTE:
            return Encoded(bytes([0xC7, _EXT_BYTE[src],
                                  MULDIV_R[mn] | ((R16I[dst] << 1) | 1)]))

    CR_NUM = {'DMAS0': 0x00, 'DMAS1': 0x04, 'DMAS2': 0x08, 'DMAS3': 0x0C,
              'DMAD0': 0x10, 'DMAD1': 0x14, 'DMAD2': 0x18, 'DMAD3': 0x1C,
              'DMAC0': 0x20, 'DMAM0': 0x22, 'DMAC1': 0x24, 'DMAM1': 0x26,
              'DMAC2': 0x28, 'DMAM2': 0x2A, 'DMAC3': 0x2C, 'DMAM3': 0x2E,
              'INTNEST': 0x30}
    if mn == 'ldc' and len(ops) == 2:
        a, b = ops
        if a in CR_NUM and _rinfo(b):
            _, _, pfx = _rinfo(b)
            return Encoded(bytes([pfx, 0x2E, CR_NUM[a]]))
        if b in CR_NUM and _rinfo(a):
            _, _, pfx = _rinfo(a)
            return Encoded(bytes([pfx, 0x2F, CR_NUM[b]]))

    BITMEM = {'tset': 0xA8, 'res': 0xB0, 'set': 0xB8, 'chg': 0xC0, 'bit': 0xC8}
    if mn in BITMEM and len(ops) == 2:
        n = _imm(ops[0])
        mo = _mem_operand(ops[1])
        if n is not None and mo is not None:
            mem_code, extra, rel = mo
            pfx = _mem_prefix(mem_code, 3)
            relocs = [Reloc(1, 3, rel.sym, 'abs24f', rel.addend)] if rel else []
            return Encoded(bytes([pfx] + extra + [BITMEM[mn] | (n & 7)]), relocs)

    _CF_ORDER = ('andcf', 'orcf', 'xorcf', 'ldcf', 'stcf')
    if mn in _CF_ORDER and len(ops) == 2:
        k = _CF_ORDER.index(mn)
        src_is_a = ops[0].upper() == 'A'
        n = None if src_is_a else _imm(ops[0])
        if src_is_a or n is not None:
            ri = _rinfo(ops[1])
            if ri is not None:
                pfx = ri[2]
                if src_is_a:
                    return Encoded(bytes([pfx, 0x28 + k]))
                return Encoded(bytes([pfx, 0x20 + k, n & 0x0F]))
            mo = _mem_operand(ops[1])
            if mo is not None:
                mem_code, extra, rel = mo
                pfx = _mem_prefix(mem_code, 3)
                relocs = [Reloc(1, 3, rel.sym, 'abs24f', rel.addend)] if rel else []
                opb = (0x28 + k) if src_is_a else ((0x80 + (k << 3)) | (n & 7))
                return Encoded(bytes([pfx] + extra + [opb]), relocs)

    _ALU_ORDER = ('add', 'adc', 'sub', 'sbc', 'and', 'xor', 'or', 'cp')
    if (mn[:-1] in _ALU_ORDER and mn[-1] in 'wb') or mn in _ALU_ORDER:
        _b = mn[:-1] if mn[-1] in 'wb' and mn[:-1] in _ALU_ORDER else mn
        _sz = mn[-1] if (mn[-1] in 'wb' and mn[:-1] in _ALU_ORDER) else 'b'
        if _b in _ALU_ORDER and len(ops) == 2:
            imm = _imm(ops[1])
            mo = _mem_operand(ops[0]) if imm is not None else None
            if mo is not None:
                mem_code, extra, rel = mo
                zz = 1 if _sz == 'w' else 0
                pfx = _mem_prefix(mem_code, zz)
                body = [pfx] + extra + [0x38 + _ALU_ORDER.index(_b), imm & 0xFF]
                if _sz == 'w':
                    body.append((imm >> 8) & 0xFF)
                relocs = [Reloc(1, 3, rel.sym, 'abs24f', rel.addend)] if rel else []
                return Encoded(bytes(body), relocs)

    _SH_ORDER = ('rlc', 'rrc', 'rl', 'rr', 'sla', 'sra', 'sll', 'srl')
    if len(ops) == 1:
        _b = mn[:-1] if (mn[-1] in 'wb' and mn[:-1] in _SH_ORDER) else mn
        _sz = mn[-1] if (mn[-1] in 'wb' and mn[:-1] in _SH_ORDER) else 'b'
        if _b in _SH_ORDER:
            mo = _mem_operand(ops[0])
            if mo is not None:
                mem_code, extra, rel = mo
                pfx = _mem_prefix(mem_code, 1 if _sz == 'w' else 0)
                relocs = [Reloc(1, 3, rel.sym, 'abs24f', rel.addend)] if rel else []
                return Encoded(bytes([pfx] + extra
                                     + [0x78 + _SH_ORDER.index(_b)]), relocs)

    if mn in ('pop', 'popw', 'popb') and len(ops) == 1:
        mo = _mem_operand(ops[0])
        if mo is not None:
            mem_code, extra, rel = mo
            pfx = _mem_prefix(mem_code, 3)
            relocs = [Reloc(1, 3, rel.sym, 'abs24f', rel.addend)] if rel else []
            return Encoded(bytes([pfx] + extra + [0x06 if mn == 'popw' else 0x04]),
                           relocs)

    if mn in ('push', 'pop') and len(ops) == 1 and ops[0] in R8I:
        return Encoded(bytes([0xC8 | R8I[ops[0]], 0x04 if mn == 'push' else 0x05]))

    if mn == 'ex' and len(ops) == 2:
        if ops[0].upper() == 'F' and ops[1].upper().rstrip("'") == 'F':
            return Encoded(b'\x16')
        rd, rs = _rinfo(ops[0]), _rinfo(ops[1])
        if rd is not None and rs is not None and rd[0] == rs[0]:
            return Encoded(bytes([rs[2], 0xB8 | rd[1]]))
        if rd is None and rs is not None and rs[0] in ('b', 'w'):
            mo = _mem_operand(ops[0])
            if mo is not None:
                mem_code, extra, rel = mo
                pfx = _mem_prefix(mem_code, 1 if rs[0] == 'w' else 0)
                relocs = [Reloc(1, 3, rel.sym, 'abs24f', rel.addend)] if rel else []
                return Encoded(bytes([pfx] + extra + [0x30 | rs[1]]), relocs)

    if mn in ('mirr', 'paa') and len(ops) == 1 and _rinfo(ops[0]):
        return Encoded(bytes([_rinfo(ops[0])[2], 0x16 if mn == 'mirr' else 0x14]))
    if mn == 'mula' and len(ops) == 1 and ops[0] in R32I:
        return Encoded(bytes([0xD8 | R32I[ops[0]], 0x19]))

    if mn in ('bs1f', 'bs1b') and len(ops) == 2 and ops[0].upper() == 'A' \
            and ops[1] in R16I:
        return Encoded(bytes([0xD8 | R16I[ops[1]], 0x0E if mn == 'bs1f' else 0x0F]))

    _MINC = {'minc1': (0x38, 1), 'minc2': (0x39, 2), 'minc4': (0x3A, 4),
             'mdec1': (0x3C, 1), 'mdec2': (0x3D, 2), 'mdec4': (0x3E, 4)}
    if mn in _MINC and len(ops) == 2 and ops[1] in R16I:
        v = _imm(ops[0])
        if v is not None:
            opb, sub = _MINC[mn]
            m = (v - sub) & 0xFFFF
            return Encoded(bytes([0xD8 | R16I[ops[1]], opb,
                                  m & 0xFF, (m >> 8) & 0xFF]))

    if mn in ('rld', 'rrd') and len(ops) in (1, 2):
        tgt = ops[-1]
        if len(ops) == 1 or ops[0].upper() == 'A':
            mo = _mem_operand(tgt)
            if mo is not None:
                mem_code, extra, rel = mo
                pfx = _mem_prefix(mem_code, 0)
                relocs = [Reloc(1, 3, rel.sym, 'abs24f', rel.addend)] if rel else []
                return Encoded(bytes([pfx] + extra
                                     + [0x06 if mn == 'rld' else 0x07]), relocs)

    _CPX = {'cpi': 0x14, 'cpir': 0x15, 'cpd': 0x16, 'cpdr': 0x17}
    if mn.endswith('w') and mn[:-1] in _CPX and len(ops) == 2 and ops[0].upper() == 'WA':
        mn = mn[:-1]
    if mn in _CPX and len(ops) == 2:
        acc = ops[0].upper()
        pm = re.fullmatch(r'\((X\w+)[+-](?::\d+)?\)', ops[1])
        if acc in ('A', 'WA') and pm is not None and pm.group(1) in R32I:
            return Encoded(bytes([_mem_prefix(R32I[pm.group(1)],
                                              1 if acc == 'WA' else 0),
                                  _CPX[mn]]))

    _BLK = {'ldi': 0x10, 'ldir': 0x11, 'ldd': 0x12, 'lddr': 0x13}

    def _depi(op):
        return re.sub(r'\+:\d+\)$', '+)', op.strip())

    if len(ops) == 2:
        _b = mn[:-1] if (mn[-1] in 'wb' and mn[:-1] in _BLK) else mn
        _sz = mn[-1] if (mn[-1] in 'wb' and mn[:-1] in _BLK) else 'b'
        if _b in _BLK:
            up = '+' if _b in ('ldi', 'ldir') else '-'
            pair = (_depi(ops[0]).upper(), _depi(ops[1]).upper())
            base = {(f'(XDE{up})', f'(XHL{up})'): 0x83,
                    (f'(XIX{up})', f'(XIY{up})'): 0x85}.get(pair)
            if base is not None:
                return Encoded(bytes([base + (0x10 if _sz == 'w' else 0), _BLK[_b]]))

    if mn in ('ld', 'ldw', 'ldb') and len(ops) == 2:
        _sz = 'w' if mn == 'ldw' else 'b'
        imm = _imm(ops[1])
        if imm is not None and ops[0].startswith('('):
            mo = _mem_operand(ops[0])
            if mo is not None and mo[0] != 16:
                mem_code, extra, rel = mo
                body = ([_mem_prefix(mem_code, 3)] + extra
                        + [0x00 if _sz == 'b' else 0x02, imm & 0xFF])
                if _sz == 'w':
                    body.append((imm >> 8) & 0xFF)
                relocs = [Reloc(1, 3, rel.sym, 'abs24f', rel.addend)] if rel else []
                return Encoded(bytes(body), relocs)

    if mn in ('ld', 'ldw', 'ldb') and len(ops) == 2 \
            and ops[0].startswith('(') and ops[1].startswith('(') \
            and _imm(ops[1]) is None:
        _sz = 'w' if mn == 'ldw' else 'b'
        dnum = _imm(ops[0][1:-1]) if ops[0].endswith(')') else None
        snum = _imm(ops[1][1:-1]) if ops[1].endswith(')') else None
        d_abs16 = dnum is not None and dnum <= 0xFFFF
        use14 = (not d_abs16) or (dnum < 0x100 and not (snum is not None
                                                        and snum < 0x100))
        if use14 and snum is not None and snum <= 0xFFFF:
            mo = _mem_operand(ops[0])
            if mo is not None:
                mem_code, extra, rel = mo
                relocs = [Reloc(1, 3, rel.sym, 'abs24f', rel.addend)] if rel else []
                return Encoded(bytes([_mem_prefix(mem_code, 3)] + extra
                                     + [0x14 + (0 if _sz == 'b' else 2),
                                        snum & 0xFF, (snum >> 8) & 0xFF]), relocs)
        if d_abs16:
            mo = _mem_operand(ops[1])
            if mo is not None:
                mem_code, extra, rel = mo
                relocs = [Reloc(1, 3, rel.sym, 'abs24f', rel.addend)] if rel else []
                return Encoded(bytes([_mem_prefix(mem_code, 0 if _sz == 'b' else 1)]
                                     + extra
                                     + [0x19, dnum & 0xFF, (dnum >> 8) & 0xFF]),
                               relocs)

    _jm = re.fullmatch(r'(X\w+)\s*[+-].+', ops[0]) if len(ops) == 1 else None
    if mn in ('jp', 'call', 'cal') and _jm is not None and _jm.group(1) in R32I:
        ops = ['t', ops[0]]
    if mn in ('jp', 'call', 'cal') and len(ops) == 2 \
            and ops[0].lower() in CC_ALIAS and not ops[1].startswith('('):
        mo = _mem_operand('(' + ops[1] + ')')
        if mo is not None:
            mem_code, extra, rel = mo
            if mem_code in (20, 21):
                raise Unsupported(f"{mn} {ops[1]} : pas de saut en post-incrément")
            opb = 0xD0 if mn == 'jp' else 0xE0
            relocs = [Reloc(1, 3, rel.sym, 'abs24f', rel.addend)] if rel else []
            return Encoded(bytes([_mem_prefix(mem_code, 3)] + extra
                                 + [opb | CC_ALIAS[ops[0].lower()]]), relocs)

    if mn == 'calr' and len(ops) == 1:
        tgt = _sym(ops[0]) or (ops[0] if re.fullmatch(r'[A-Za-z_]\w*', ops[0])
                               else None)
        if tgt is not None:
            return Encoded(b'\x1e\x00\x00', [Reloc(1, 2, tgt, 'rel16')])
    if mn == 'retd' and len(ops) == 1:
        v = _imm(ops[0])
        if v is not None:
            return Encoded(bytes([0x0F, v & 0xFF, (v >> 8) & 0xFF]))

    if mn == 'djnz' and 1 <= len(ops) <= 2:
        reg = ops[0] if len(ops) == 2 else 'B'
        tgt = _sym(ops[-1]) or (ops[-1] if re.fullmatch(r'[A-Za-z_]\w*', ops[-1])
                                and ops[-1] not in R8I and ops[-1] not in R16I
                                else None)
        ri = _rinfo(reg)
        if tgt is not None and ri is not None and ri[0] in ('b', 'w'):
            return Encoded(bytes([ri[2], 0x1C, 0]), [Reloc(2, 1, tgt, 'rel8')])

    if mn == 'ldar' and len(ops) == 2:
        ri = _rinfo(ops[0])
        tgt = _sym(ops[1]) or (ops[1] if re.fullmatch(r'[A-Za-z_]\w*', ops[1])
                               else None)
        if ri is not None and tgt is not None and ri[0] in ('w', 'l'):
            zz = 0x00 if ri[0] == 'w' else 0x10
            return Encoded(bytes([0xF3, 0x13, 0, 0, 0x20 | zz | ri[1]]),
                           [Reloc(2, 2, tgt, 'rel16_ldar', 1)])

    if mn == 'ldx' and len(ops) == 2:
        a = _imm(ops[0][1:-1]) if ops[0].startswith('(') and ops[0].endswith(')') \
            else None
        v = _imm(ops[1])
        if a is not None and v is not None and a < 0x100:
            return Encoded(bytes([0xF7, 0x00, a & 0xFF, 0x00, v & 0xFF, 0x00]))

    if mn == 'link' and len(ops) == 2 and ops[0] in R32I:
        d = _imm(ops[1])
        if d is not None:
            return Encoded(bytes([0xE8 | R32I[ops[0]], 0x0C,
                                  d & 0xFF, (d >> 8) & 0xFF]))
    if mn == 'unlk' and len(ops) == 1 and ops[0] in R32I:
        return Encoded(bytes([0xE8 | R32I[ops[0]], 0x0D]))

    if mn == 'swi' and len(ops) == 1:
        n = _imm(ops[0])
        if n is not None:
            return Encoded(bytes([0xF8 | (n & 7)]))

    if mn in ('ei', 'di') and len(ops) <= 1:
        lvl = _imm(ops[0]) if ops else (7 if mn == 'di' else 0)
        return Encoded(bytes([0x06, (lvl if lvl is not None else 0) & 0xFF]))
    if mn == 'ldf' and len(ops) == 1:
        n = _imm(ops[0])
        if n is not None:
            if not 0 <= n <= 7:
                raise Unsupported(f"ldf {n} : banque 0..7")
            return Encoded(bytes([0x17, n]))

    if mn in ('ldcb', 'ldcw', 'ldcl', 'ldc') and len(ops) == 2:
        a, b = ops[0].upper(), ops[1]
        if a in CR_NUM and _rinfo(b):
            return Encoded(bytes([_rinfo(b)[2], 0x2E, CR_NUM[a]]))
        if b in CR_NUM and _rinfo(a):
            return Encoded(bytes([_rinfo(a)[2], 0x2F, CR_NUM[b]]))

    if mn in ('call', 'cal') and len(ops) == 1 and ops[0] in R32I:
        return Encoded(bytes([_mem_prefix(R32I[ops[0]], 3), 0xE8]))

    if mn in ('j', 'jp') and len(ops) == 1 and ops[0] in R32I:
        return Encoded(bytes([_mem_prefix(R32I[ops[0]], 3),
                              0xD0 | CC_ALIAS['t']]))

    if mn in ('jp', 'call', 'cal') and len(ops) == 2 \
            and ops[0].lower() in CC_ALIAS and ops[1] in R32I:
        opb = 0xD0 if mn == 'jp' else 0xE0
        return Encoded(bytes([_mem_prefix(R32I[ops[1]], 3),
                              opb | CC_ALIAS[ops[0].lower()]]))

    if mn == 'ld' and len(ops) == 2 and ops[0] in R32I:
        so = _bare_sym_off(ops[1])
        if so is not None:
            return Encoded(bytes([0x40 | R32I[ops[0]], 0, 0, 0, 0]),
                           [Reloc(1, 4, so[0], 'abs32', so[1])])

    _ALU16_IMM = {'add': 0xC8, 'adc': 0xD8, 'sub': 0xE8, 'sbc': 0xF8, 'cp': 0xF8}
    if mn in ('add', 'sub') and len(ops) == 2 and ops[0] in R16I:
        so = _bare_sym_off(ops[1])
        if so is not None:
            opb = 0xC8 if mn == 'add' else 0xE8
            return Encoded(bytes([0xD8 | R16I[ops[0]], opb, 0, 0]),
                           [Reloc(2, 3, so[0], 'abs24f', so[1])])

    if mn in MULDIV_M and len(ops) == 2 and ops[0] in R16I:
        mo = _mem_operand(ops[1])
        if mo is not None:
            mem_code, extra, rel = mo
            pfx = _mem_prefix(mem_code, 0)
            code = (R16I[ops[0]] << 1) | 1
            relocs = [Reloc(1, 3, rel.sym, 'abs24f', rel.addend)] if rel else []
            return Encoded(bytes([pfx] + extra + [MULDIV_M[mn] | code]), relocs)

    _LDI = {'ldi': (0x85, 0x10), 'ldir': (0x85, 0x11),
            'ldiw': (0x95, 0x10), 'ldirw': (0x95, 0x11)}
    if mn in _LDI and len(ops) == 2:
        a, b = (o.replace(' ', '').replace(':1', '').upper() for o in ops)
        if a == '(XIX+)' and b == '(XIY+)':
            return Encoded(bytes(_LDI[mn]), [])

    if mn in ('cal', 'call') and len(ops) == 2 \
            and ops[0].lower() in CC_ALIAS:
        cc = CC_ALIAS[ops[0].lower()]
        tgt = _sym(ops[1])
        if tgt is None and re.fullmatch(r'[A-Za-z_]\w*', ops[1]):
            tgt = ops[1]
        if tgt is not None:
            return Encoded(bytes([0xF2, 0, 0, 0, 0xE0 | cc]),
                           [Reloc(1, 3, tgt, 'abs24f')])

    if mn == 'j' and len(ops) == 1 and '+' in ops[0] and '(' not in ops[0]:
        base, _, idx = ops[0].partition('+')
        base, idx = base.strip().upper(), idx.strip().upper()
        if base in R32I and idx in R16I:
            return Encoded(bytes([0xF3, 0x07,
                                  0xE0 | (R32I[base] << 2),
                                  0xE0 | (R16I[idx] << 2),
                                  0xD8]), [])

    raise Unsupported(f"{mn} {','.join(ops)}")

def _encode_ext(mn: str, ops: list[str], ext, ext2) -> Encoded:
    if mn in ('ldb', 'ldw', 'ldl'):
        mn = 'ld'
    if (mn in ('mul', 'muls', 'div', 'divs') and len(ops) == 2
            and ops[0] in ('IX', 'IY', 'IZ')):
        raise Unsupported(f"{mn} {ops[0]},{ops[1]} : forme octet refusée par "
                          "asm900 (Operand type mismatch)")
    if mn in ('mul', 'muls', 'div', 'divs') and len(ops) == 2 \
            and ext is None and ext2 is not None and ext2[0] == 2 \
            and ops[0] in R32I:
        return Encoded(bytes([0xD7, ext2[1],
                              {'mul': 0x40, 'muls': 0x48, 'div': 0x50,
                               'divs': 0x58}[mn] | R32I[ops[0]]]))
    r = ext if ext is not None else ext2
    size, code = r
    pfx = {1: 0xC7, 2: 0xD7, 4: 0xE7}[size]
    other = ops[1] if ext is not None and len(ops) > 1 else (ops[0] if ext2 is not None else None)

    def _reg_idx(tok: str):
        t = tok.strip()
        return {1: R8I, 2: R16I, 4: R32I}[size].get(t)

    if mn == 'scc' and ext2 is not None and len(ops) == 2 and ops[0].lower() in CC_ALIAS:
        return Encoded(bytes([pfx, code, 0x70 | CC_ALIAS[ops[0].lower()]]))
    if mn == 'ex' and size == 4:
        raise Unsupported(f"ex {','.join(ops)} : pas de forme 32 bits")
    if mn == 'ex' and ext is None and ext2 is not None and len(ops) == 2:
        i = _reg_idx(ops[0])
        if i is not None:
            return Encoded(bytes([pfx, code, 0xB8 | i]))
    if mn in _EXT_UNARY and ext is not None and len(ops) == 1:
        return Encoded(bytes([pfx, code, _EXT_UNARY[mn]]))
    if mn == 'push' and ext is not None and len(ops) == 1:
        return Encoded(bytes([pfx, code, 0x04]))
    if mn == 'pop' and ext is not None and len(ops) == 1:
        return Encoded(bytes([pfx, code, 0x05]))

    if mn in ('inc', 'dec') and ext2 is not None and len(ops) == 2:
        n = _imm(ops[0])
        if n is not None:
            return Encoded(bytes([pfx, code, _inc3(mn, n)]))

    _CF = {'andcf': 0, 'orcf': 1, 'xorcf': 2, 'ldcf': 3, 'stcf': 4}
    if mn in _CF and ext2 is not None and len(ops) == 2:
        if ops[0].upper() == 'A':
            return Encoded(bytes([pfx, code, 0x28 + _CF[mn]]))
        n = _imm(ops[0])
        if n is not None and 0 <= n <= 15:
            return Encoded(bytes([pfx, code, 0x20 + _CF[mn], n]))

    if mn == 'bit' and ext2 is not None and len(ops) == 2:
        n = _imm(ops[0])
        if n is not None:
            return Encoded(bytes([pfx, code, 0x33, n & 0xFF]))

    if mn == 'ld' and ext is not None and other is not None:
        v = _imm(other)
        if v is not None:
            if 0 <= v <= 7:
                return Encoded(bytes([pfx, code, 0xA8 | v]))
            body = bytes([pfx, code, 0x03])
            return Encoded(body + int(v).to_bytes(size, 'little'))
        i = _reg_idx(other)
        if i is not None:
            return Encoded(bytes([pfx, code, 0x98 | i]))
    if mn == 'ld' and ext2 is not None and other is not None:
        i = _reg_idx(other)
        if i is not None:
            return Encoded(bytes([pfx, code, 0x88 | i]))

    if mn == 'cp' and ext is not None and other is not None:
        v = _imm(other)
        if v is not None:
            if 0 <= v <= 7 and size < 4:
                return Encoded(bytes([pfx, code, 0xD8 | v]))
            body = bytes([pfx, code, 0xCF])
            return Encoded(body + int(v).to_bytes(size, 'little'))

    if mn in _EXT_ALU and ext2 is not None and other is not None:
        i = _reg_idx(other)
        if i is not None:
            return Encoded(bytes([pfx, code, _EXT_ALU[mn] | i]))

    if mn in _EXT_BIT and ext2 is not None and len(ops) == 2:
        n = _imm(ops[0])
        if n is not None:
            return Encoded(bytes([pfx, code, _EXT_BIT[mn], n & 0xFF]))

    if mn in _EXT_SHIFT and ext2 is not None and len(ops) == 2:
        n = _imm(ops[0])
        if n is not None:
            return Encoded(bytes([pfx, code, _EXT_SHIFT[mn], n & 0xFF]))
        if ops[0].strip() == 'A':
            return Encoded(bytes([pfx, code,
                                  0xF8 + list(_EXT_SHIFT).index(mn)]))

    if mn in _EXT_ALU_IMM and ext is not None and other is not None:
        v = _imm(other)
        if v is not None:
            body = bytes([pfx, code, _EXT_ALU_IMM[mn]])
            return Encoded(body + int(v).to_bytes(size, 'little'))

    _MD = {'mul': 0x40, 'muls': 0x48, 'div': 0x50, 'divs': 0x58}
    if mn in _MD and ext2 is not None and size == 1 and len(ops) == 2 \
            and ops[0] in R16I:
        return Encoded(bytes([pfx, code,
                              _MD[mn] | ((R16I[ops[0]] << 1) | 1)]))

    raise Unsupported(f"registre étendu: {mn} {','.join(ops)}")
