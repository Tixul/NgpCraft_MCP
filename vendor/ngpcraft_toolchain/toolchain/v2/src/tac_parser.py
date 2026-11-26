#!/usr/bin/env python3
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional, Union

BASE_TYPES = {
    1: "void",
    2: "s8",
    3: "u8",
    4: "s16",
    5: "u16",
    6: "int",
    7: "uint",
    8: "s32",
    9: "u32",
    16: "bool",
}

def type_name(n: int) -> str:
    return BASE_TYPES.get(n, f"T#{n}")

def type_size(n: int) -> Optional[int]:
    return {1: 0, 2: 1, 3: 1, 4: 2, 5: 2, 6: 2, 7: 2, 8: 4, 9: 4}.get(n)

class OperandKind(Enum):
    TEMP = "temp"
    LOCAL = "local"
    PARAM = "param"
    RETREG = "retreg"
    IMM_U = "imm_u"
    IMM_LU = "imm_lu"
    IMM_L = "imm_l"
    IMM_RAW = "imm_raw"
    DEREF = "deref"
    LABEL = "label"
    SYMBOL = "symbol"
    EMPTY = "empty"

@dataclass
class Operand:
    kind: OperandKind
    index: Optional[int] = None
    name: Optional[str] = None
    base: Optional["Operand"] = None
    raw: str = ""

    def __repr__(self) -> str:
        return f"Op({self.kind.value}:{self.raw})"

_RE_TEMP = re.compile(r"^T(\d+)$")
_RE_LOCAL = re.compile(r"^I(\d+)$")
_RE_STATIC = re.compile(r"^S(\d+)$")
_RE_PARAM = re.compile(r"^P(\d+)$")
_RE_LABEL = re.compile(r"^L(\d+)$")
_RE_IMM_LU = re.compile(r"^#LU(-?\d+)$")
_RE_IMM_U = re.compile(r"^#U(-?\d+)$")
_RE_IMM_L = re.compile(r"^#L(-?\d+)$")
_RE_IMM_RAW = re.compile(r"^#(-?\d+)$")
_RE_SYMBOL = re.compile(r"^@(.+)$")

def parse_operand(tok: str) -> Operand:
    tok = tok.strip()
    if tok == "":
        return Operand(OperandKind.EMPTY, raw=tok)
    if tok == "A":
        return Operand(OperandKind.RETREG, raw=tok)
    if tok.startswith("*"):
        inner = parse_operand(tok[1:])
        return Operand(OperandKind.DEREF, base=inner, raw=tok)
    m = _RE_TEMP.match(tok)
    if m:
        return Operand(OperandKind.TEMP, index=int(m.group(1)), raw=tok)
    m = _RE_LOCAL.match(tok)
    if m:
        return Operand(OperandKind.LOCAL, index=int(m.group(1)), raw=tok)
    m = _RE_PARAM.match(tok)
    if m:
        return Operand(OperandKind.PARAM, index=int(m.group(1)), raw=tok)
    m = _RE_LABEL.match(tok)
    if m:
        return Operand(OperandKind.LABEL, index=int(m.group(1)), raw=tok)
    m = _RE_IMM_LU.match(tok)
    if m:
        return Operand(OperandKind.IMM_LU, index=int(m.group(1)), raw=tok)
    m = _RE_IMM_U.match(tok)
    if m:
        return Operand(OperandKind.IMM_U, index=int(m.group(1)), raw=tok)
    m = _RE_IMM_L.match(tok)
    if m:
        return Operand(OperandKind.IMM_L, index=int(m.group(1)), raw=tok)
    m = _RE_IMM_RAW.match(tok)
    if m:
        return Operand(OperandKind.IMM_RAW, index=int(m.group(1)), raw=tok)
    m = _RE_SYMBOL.match(tok)
    if m:
        return Operand(OperandKind.SYMBOL, name=m.group(1), raw=tok)
    return Operand(OperandKind.SYMBOL, name=tok, raw=tok)

QUAD_OPS = {
    "=", "+", "-", "*", "/", "%", "&", "|", "^", "<<", ">>",
    "+=", "-=", "*=", "/=", "%=", "&=", "|=", "^=", "<<=", ">>=",
    "==", "!=", "<", "<=", ">", ">=",
    "UMINUS", "~", "COMPL",
    "ADDR",
}

@dataclass
class Quad:
    op: str
    a1: Operand
    a2: Operand
    re: Operand
    line: int = 0

    def __repr__(self) -> str:
        return f"Quad({self.op} {self.a1.raw},{self.a2.raw} -> {self.re.raw})"

@dataclass
class Label:
    target: int

@dataclass
class Branch:
    kind: str
    cond: Optional[Operand]
    target: int

@dataclass
class CallArg:
    arg: Operand

@dataclass
class Call:
    target: str
    arg_bytes: int
    result: Operand
    callee: "Operand | None" = None

@dataclass
class FuncEnd:
    name: str

@dataclass
class LocalDecl:
    index: int
    name: str
    type_: int
    size: int
    scope: int

@dataclass
class TempDecl:
    index: int
    type_: int

@dataclass
class ParamDecl:
    name: str
    type_: int
    size: int

@dataclass
class InlineAsm:
    text: str
    upper: bool = False

@dataclass
class PragmaRecord:
    kind: str
    args: list[str]

@dataclass
class StaticConst:
    name: str
    label: str
    type_: int
    sclass: int
    init_values: list[int] = field(default_factory=list)
    elem_bytes: int = 2
    str_value: str | None = None
    str_nul: bool = True
    is_const: bool = True
    pieces: list = field(default_factory=list)

@dataclass
class Function:
    name: str
    params: list[ParamDecl] = field(default_factory=list)
    locals: list[LocalDecl] = field(default_factory=list)
    temps: dict[int, int] = field(default_factory=dict)
    body: list = field(default_factory=list)
    label_line: Optional[str] = None
    is_interrupt: bool = False
    static_consts: list[StaticConst] = field(default_factory=list)

@dataclass
class GlobalDecl:
    name: str
    type_: int
    raw: str
    sclass: int = -1

@dataclass
class StructDecl:
    sid: int
    name: str
    size: int
    fields: list[tuple[str, int, int]] = field(default_factory=list)

@dataclass
class Module:
    file: str = ""
    functions: list[Function] = field(default_factory=list)
    globals: list[GlobalDecl] = field(default_factory=list)
    structs: list[StructDecl] = field(default_factory=list)
    raw_symbols: list[str] = field(default_factory=list)
    pragmas: list[PragmaRecord] = field(default_factory=list)
    ptr_types: dict[int, int] = field(default_factory=dict)
    array_types: dict[int, tuple[int, int]] = field(
        default_factory=dict)
    bitfield_types: dict[int, tuple[int, int, int]] = field(default_factory=dict)
    typedefs: dict[int, int] = field(default_factory=dict)
    qualified_types: dict[int, int] = field(default_factory=dict)

def _split_csv(line: str) -> list[str]:
    out: list[str] = []
    cur = []
    in_q = False
    for ch in line:
        if ch == '"':
            in_q = not in_q
            cur.append(ch)
        elif ch == "," and not in_q:
            out.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    out.append("".join(cur))
    return out

def _unquote(s: str) -> str:
    s = s.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        return s[1:-1]
    return s

class TacParseError(Exception):
    pass

def parse_tac(text: str) -> Module:
    mod = Module()
    cur_fn: Optional[Function] = None
    cur_struct: Optional[StructDecl] = None
    cur_line = 0

    for raw_line in text.splitlines():
        if raw_line.strip() == "":
            cur_struct = None
            continue
        indented = raw_line[:1] in ("\t", " ")
        line = raw_line.strip()
        if line.startswith("asm,"):
            if cur_fn is not None:
                cur_fn.body.append(InlineAsm(text=line[4:], upper=False))
            continue
        if line.startswith("ASM,"):
            if cur_fn is not None:
                cur_fn.body.append(InlineAsm(text=line[4:], upper=True))
            continue
        fields = _split_csv(line)
        head = fields[0]

        if head == "FILE":
            mod.file = fields[1] if len(fields) > 1 else ""
            cur_struct = None
            continue
        if head in ("STACK", "LOOP", "N", "DEFINE", "DISINT"):
            mod.pragmas.append(PragmaRecord(
                kind=head,
                args=[_unquote(f) for f in fields[1:]],
            ))
            cur_struct = None
            continue
        if head == "LINE":
            try:
                cur_line = int(fields[1])
            except (IndexError, ValueError):
                pass
            cur_struct = None
            continue
        if head in ("{", "}"):
            cur_struct = None
            continue

        if head == "BEGIN":
            cur_fn = Function(name=fields[1])
            mod.functions.append(cur_fn)
            cur_struct = None
            continue
        if head == "END":
            if cur_fn is not None:
                cur_fn.body.append(FuncEnd(name=fields[1] if len(fields) > 1 else cur_fn.name))
            cur_struct = None
            continue
        if head == "LAB":
            tgt = parse_operand(fields[1])
            if cur_fn is not None:
                cur_fn.body.append(Label(target=tgt.index if tgt.index is not None else -1))
            continue
        if head in ("JMP", "TRUE", "FALSE"):
            if head == "JMP":
                tgt = parse_operand(fields[1])
                br = Branch(kind="jmp", cond=None,
                            target=tgt.index if tgt.index is not None else -1)
            else:
                cond = parse_operand(fields[1])
                tgt = parse_operand(fields[-1])
                br = Branch(kind=head.lower(), cond=cond,
                            target=tgt.index if tgt.index is not None else -1)
            if cur_fn is not None:
                cur_fn.body.append(br)
                br.ligne_c = cur_line
            continue
        if head == "CARG":
            if cur_fn is not None:
                cur_fn.body.append(CallArg(arg=parse_operand(fields[1])))
                cur_fn.body[-1].ligne_c = cur_line
            continue
        if head == "CCALP":
            cal = parse_operand(fields[1])
            nb = parse_operand(fields[2]) if len(fields) > 2                 else Operand(OperandKind.EMPTY)
            res = parse_operand(fields[3]) if len(fields) > 3                 else Operand(OperandKind.EMPTY)
            if cur_fn is not None:
                cur_fn.body.append(Call(
                    target="",
                    arg_bytes=nb.index if nb.index is not None else 0,
                    result=res,
                    callee=cal,
                ))
                cur_fn.body[-1].ligne_c = cur_line
            continue
        if head == "CCALL":
            target = fields[1]
            nb = parse_operand(fields[2])
            res = parse_operand(fields[3]) if len(fields) > 3 else Operand(OperandKind.EMPTY)
            if cur_fn is not None:
                cur_fn.body.append(Call(
                    target=target,
                    arg_bytes=nb.index if nb.index is not None else 0,
                    result=res,
                ))
                cur_fn.body[-1].ligne_c = cur_line
            continue

        if head in QUAD_OPS:
            a1 = parse_operand(fields[1]) if len(fields) > 1 else Operand(OperandKind.EMPTY)
            a2 = parse_operand(fields[2]) if len(fields) > 2 else Operand(OperandKind.EMPTY)
            re = parse_operand(fields[3]) if len(fields) > 3 else Operand(OperandKind.EMPTY)
            if cur_fn is not None:
                cur_fn.body.append(Quad(op=head, a1=a1, a2=a2, re=re, line=cur_line))
            continue

        if indented:
            m = _RE_TEMP.match(head)
            if m and len(fields) == 2:
                idx = int(m.group(1))
                ty = int(fields[1])
                if cur_fn is not None:
                    cur_fn.temps[idx] = ty
                continue
            m = _RE_LOCAL.match(head)
            if m and len(fields) >= 4:
                if cur_fn is not None:
                    cur_fn.locals.append(LocalDecl(
                        index=int(m.group(1)),
                        name=_unquote(fields[1]),
                        type_=int(fields[2]),
                        size=int(fields[3]),
                        scope=int(fields[4]) if len(fields) > 4 else 0,
                    ))
                continue
            m = _RE_STATIC.match(head)
            if m and len(fields) >= 4 and cur_fn is not None:
                seg = int(fields[6]) if len(fields) > 6 else 1
                cur_fn.static_consts.append(StaticConst(
                    name=_unquote(fields[1]),
                    label=head,
                    type_=int(fields[2]),
                    sclass=int(fields[3]),
                    is_const=(seg == 3),
                ))
                continue
            if not head and len(fields) >= 2 and cur_fn is not None                     and cur_fn.static_consts                     and len(fields[1]) >= 2 and fields[1][0] in "ZS"                     and fields[1][1] == '"':
                raw = ",".join(fields[1:])
                q = raw[1:]
                if q.startswith('"') and q.endswith('"'):
                    sc = cur_fn.static_consts[-1]
                    sc.str_value = q[1:-1]
                    sc.str_nul = (fields[1][0] == "Z")
                    sc.pieces.append((fields[1][0], q[1:-1]))
                    continue
            if not head and len(fields) == 2 and cur_fn is not None \
                    and cur_fn.static_consts and fields[1][:1] == "r" \
                    and fields[1][1:].isdigit():
                cur_fn.static_consts[-1].pieces.append(("r", int(fields[1][1:])))
                continue

            if not head and len(fields) >= 2 \
                    and fields[1][:1] in ("c", "s", "l") \
                    and cur_fn is not None and cur_fn.static_consts:
                try:
                    first_val = int(fields[1][1:])
                    vals = [first_val]
                    for f in fields[2:]:
                        vals.append(int(f))
                    sc = cur_fn.static_consts[-1]
                    sc.init_values.extend(vals)
                    sc.elem_bytes = {"c": 1, "s": 2, "l": 4}[fields[1][0]]
                    sc.pieces.append((fields[1][0], vals))
                except ValueError:
                    pass
                continue
            if head.startswith("@"):
                if cur_fn is not None and cur_fn.label_line is None:
                    cur_fn.label_line = line
                else:
                    mod.globals.append(GlobalDecl(
                        name=head[1:],
                        type_=int(fields[2]) if len(fields) > 2 and fields[2].isdigit() else -1,
                        raw=line,
                        sclass=int(fields[3]) if len(fields) > 3
                        and fields[3].lstrip("-").isdigit() else -1,
                    ))
                continue
            if cur_struct is not None and head == "" \
                    and len(fields) > 1 and fields[1].startswith('"'):
                cur_struct.fields.append((
                    _unquote(fields[1]),
                    int(fields[2]) if len(fields) > 2
                    and fields[2].lstrip("-").isdigit() else -1,
                    int(fields[3]) if len(fields) > 3
                    and fields[3].lstrip("-").isdigit() else -1,
                ))
                continue
            if head == "" and len(fields) >= 3:
                if cur_fn is not None and fields[1].startswith('"'):
                    cur_fn.params.append(ParamDecl(
                        name=_unquote(fields[1]),
                        type_=int(fields[2]),
                        size=int(fields[3]) if len(fields) > 3 else 0,
                    ))
                continue
            if head.isdigit():
                kind = fields[1] if len(fields) > 1 else ""
                if kind == "x" and cur_fn is not None and len(fields) > 3 \
                        and _unquote(fields[2]) == cur_fn.name:
                    cur_fn.is_interrupt = (fields[3] == "i")
                if kind == "s" or (kind == "u"
                                   and not os.environ.get("V2_NO_UNION_TAILLE")):
                    cur_struct = StructDecl(
                        sid=int(head),
                        name=_unquote(fields[2]),
                        size=int(fields[3]) if len(fields) > 3 else 0,
                    )
                    mod.structs.append(cur_struct)
                    continue
                if kind == "p":
                    base = (int(fields[2])
                            if len(fields) > 2 and fields[2].lstrip("-").isdigit()
                            else -1)
                    mod.ptr_types[int(head)] = base
                elif kind == "t" and len(fields) >= 4 \
                        and fields[3].lstrip("-").isdigit():
                    mod.typedefs[int(head)] = int(fields[3])
                elif kind in ("v", "c") and len(fields) >= 3 \
                        and fields[2].lstrip("-").isdigit():
                    mod.qualified_types[int(head)] = int(fields[2])
                elif kind == "b" and len(fields) >= 5 \
                        and all(f.lstrip("-").isdigit() for f in fields[2:5]):
                    mod.bitfield_types[int(head)] = (
                        int(fields[2]), int(fields[3]), int(fields[4]))
                elif kind == "a" and len(fields) >= 5 \
                        and fields[2].lstrip("-").isdigit() \
                        and fields[4].lstrip("-").isdigit():
                    mod.array_types[int(head)] = (int(fields[2]), int(fields[4]))
                mod.raw_symbols.append(line)
                continue
            mod.raw_symbols.append(line)
            continue

        mod.raw_symbols.append(line)

    return mod

def bitfield_position(ordinal: int, largeur: int, bits_conteneur: int = 16):
    pos = bits_conteneur - ordinal - largeur
    masque = ((1 << largeur) - 1) << pos
    return pos, masque

def parse_tac_file(path: str) -> Module:
    with open(path, encoding="utf-8", errors="replace") as f:
        return parse_tac(f.read())

def _dump(mod: Module) -> None:
    print(f"FILE: {mod.file}")
    print(f"structs: {len(mod.structs)}  globals: {len(mod.globals)}  "
          f"functions: {len(mod.functions)}  raw_symbols: {len(mod.raw_symbols)}")
    for st in mod.structs:
        print(f"  struct {st.name} (id={st.sid}, size={st.size}): "
              f"{[(n, type_name(t), off) for n, t, off in st.fields]}")
    for fn in mod.functions:
        print(f"\n=== fn {fn.name} ===")
        print(f"  params: {[(p.name, type_name(p.type_)) for p in fn.params]}")
        print(f"  locals: {[(l.name, type_name(l.type_)) for l in fn.locals]}")
        print(f"  temps : {{ {', '.join(f'T{i}:{type_name(t)}' for i, t in sorted(fn.temps.items()))} }}")
        for item in fn.body:
            print(f"    {item!r}")

if __name__ == "__main__":
    import sys
    if len(sys.argv) < 2:
        print("usage: tac_parser.py <file.tac>")
        sys.exit(1)
    _dump(parse_tac_file(sys.argv[1]))
