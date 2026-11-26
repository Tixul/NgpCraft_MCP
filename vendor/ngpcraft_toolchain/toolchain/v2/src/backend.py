#!/usr/bin/env python3
from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field

sys.path.insert(0, os.path.dirname(__file__))

from tac_parser import (
    Module, Function, Quad, Label, Branch, CallArg, Call, FuncEnd,
    Operand, OperandKind, parse_tac_file, type_size, GlobalDecl,
)

CRLF = "\r\n"
TAB = "\t"

_ALU_REG = {"+": "add", "-": "sub", "&": "and", "|": "or", "^": "xor"}

_CMP_FALSE_JUMP = {
    "==": "ne", "!=": "eq",
    "<": "uge", "<=": "ugt", ">": "ule", ">=": "ult",
}
_CMP_TRUE_JUMP = {
    "==": "eq", "!=": "ne",
    "<": "ult", "<=": "ule", ">": "ugt", ">=": "uge",
}

class BackendError(Exception):
    pass

@dataclass
class AsmFunction:
    name: str
    lines: list[str] = field(default_factory=list)

class CodeGen:

    def __init__(self, fn: Function, mod: Module):
        self.fn = fn
        self.mod = mod
        self.out: list[str] = []
        self.param_off: dict[int, int] = {}
        off = 4
        for i, p in enumerate(fn.params):
            self.param_off[i + 1] = off
            sz = type_size(p.type_) or 2
            off += max(sz, 2)

    def _emit(self, instr: str, comment: str = "") -> None:
        if comment:
            self.out.append(f"{TAB}{instr}{TAB};{TAB}{comment}")
        else:
            self.out.append(f"{TAB}{instr}")

    def _global_label(self, op: Operand) -> str | None:
        if op.kind == OperandKind.SYMBOL and op.name:
            return op.name
        return None

    def generate(self) -> list[str]:
        body = [b for b in self.fn.body if not isinstance(b, FuncEnd)]

        for matcher in (
            self._match_ret_const,
            self._match_ret_global,
            self._match_store_global,
            self._match_add_const,
            self._match_binop_u16,
            self._match_muldiv,
            self._match_shift,
            self._match_if_return,
        ):
            if matcher(body):
                return self.out
        raise BackendError(
            f"fn {self.fn.name}: pattern non encore supporté (Phase A.1)."
        )

    def _is_assign_to_A(self, q) -> bool:
        return (isinstance(q, Quad) and q.op == "="
                and q.a1.kind == OperandKind.RETREG)

    def _match_ret_const(self, body) -> bool:
        quads = [b for b in body if isinstance(b, Quad)]
        if len(quads) != 1:
            return False
        q = quads[0]
        if (self._is_assign_to_A(q)
                and q.a2.kind in (OperandKind.IMM_U, OperandKind.IMM_LU,
                                  OperandKind.IMM_RAW)):
            val = q.a2.index & 0xFFFF
            self._emit(f"ld{TAB}HL,0x{val:04X}", comment=str(q.a2.index))
            self._emit("ret")
            return True
        return False

    def _match_ret_global(self, body) -> bool:
        quads = [b for b in body if isinstance(b, Quad)]
        if len(quads) != 1:
            return False
        q = quads[0]
        g = self._global_label(q.a2)
        if self._is_assign_to_A(q) and g is not None:
            self._emit(f"ld{TAB}HL,({g})")
            self._emit("ret")
            return True
        return False

    def _match_store_global(self, body) -> bool:
        quads = [b for b in body if isinstance(b, Quad)]
        if len(quads) != 1:
            return False
        q = quads[0]
        g = self._global_label(q.a1)
        if (q.op == "=" and g is not None
                and q.a2.kind == OperandKind.PARAM):
            off = self.param_off.get(q.a2.index, 4)
            self._emit(f"ld{TAB}WA,(XSP+0x{off:X})")
            self._emit(f"ld{TAB}({g}),WA")
            self._emit("ret")
            return True
        return False

    def _match_binop_u16(self, body) -> bool:
        quads = [b for b in body if isinstance(b, Quad)]
        alu = next((q for q in quads if q.op in _ALU_REG), None)
        if alu is None:
            return False
        src_of: dict[str, Operand] = {}
        for q in quads:
            if (q.op == "=" and q.re.kind == OperandKind.TEMP
                    and q.a2.kind == OperandKind.PARAM):
                src_of[q.re.raw] = q.a2
        a_src = src_of.get(alu.a1.raw)
        b_src = src_of.get(alu.a2.raw)
        if a_src is None or b_src is None:
            return False
        a_off = self.param_off.get(a_src.index, 4)
        b_off = self.param_off.get(b_src.index, 6)
        self._emit(f"ld{TAB}WA,(XSP+0x{b_off:X})")
        self._emit(f"ld{TAB}HL,(XSP+0x{a_off:X})")
        self._emit(f"{_ALU_REG[alu.op]}{TAB}HL,WA")
        self._emit("ret")
        return True

    def _match_add_const(self, body) -> bool:
        quads = [b for b in body if isinstance(b, Quad)]
        alu = next((q for q in quads if q.op == "+"
                    and q.a2.kind == OperandKind.IMM_U), None)
        if alu is None:
            return False
        n = alu.a2.index
        if not (1 <= n <= 8):
            return False
        src = next((q.a2 for q in quads
                    if q.op == "=" and q.re.raw == alu.a1.raw
                    and q.a2.kind == OperandKind.PARAM), None)
        if src is None:
            return False
        off = self.param_off.get(src.index, 4)
        self._emit(f"ld{TAB}HL,(XSP+0x{off:X})")
        self._emit(f"inc{TAB}0x{n:X},HL")
        self._emit("ret")
        return True

    def _cmp_mem_operand(self, op: Operand) -> str | None:
        if op.kind == OperandKind.PARAM:
            off = self.param_off.get(op.index, 4)
            return f"(XSP+0x{off:X})"
        if op.kind == OperandKind.SYMBOL and op.name:
            return f"({op.name})"
        return None

    def _emit_return_value(self, src: Operand) -> None:
        if src.kind in (OperandKind.IMM_U, OperandKind.IMM_RAW):
            val = src.index & 0xFFFF
            self._emit(f"ld{TAB}HL,0x{val:X}", comment=str(src.index))
        elif src.kind == OperandKind.SYMBOL and src.name:
            self._emit(f"ld{TAB}HL,({src.name})")
        elif src.kind == OperandKind.PARAM:
            off = self.param_off.get(src.index, 4)
            self._emit(f"ld{TAB}HL,(XSP+0x{off:X})")
        else:
            raise BackendError(f"return value {src.raw} non géré")

    def _match_if_return(self, body) -> bool:
        if any(isinstance(b, (Call, CallArg)) for b in body):
            return False
        cmp_q = next((b for b in body if isinstance(b, Quad)
                      and b.op in _CMP_FALSE_JUMP), None)
        if cmp_q is None:
            return False
        br = next((b for b in body if isinstance(b, Branch)
                   and b.cond is not None and b.cond.raw == cmp_q.re.raw), None)
        if br is None:
            return False
        mem = self._cmp_mem_operand(cmp_q.a1)
        if mem is None or cmp_q.a2.kind not in (OperandKind.IMM_U,
                                                OperandKind.IMM_RAW):
            return False
        imm = cmp_q.a2.index & 0xFFFF
        condmap = _CMP_FALSE_JUMP if br.kind == "false" else _CMP_TRUE_JUMP
        jcond = condmap[cmp_q.op]

        idx_br = body.index(br)
        then_items = []
        i = idx_br + 1
        while i < len(body) and not isinstance(body[i], Label):
            then_items.append(body[i])
            i += 1
        else_items = body[i + 1:] if i < len(body) else []

        def emit_block(items):
            for it in items:
                if isinstance(it, Quad) and it.op == "=" \
                        and it.a1.kind == OperandKind.RETREG:
                    self._emit_return_value(it.a2)
            self._emit("ret")

        cpw = "cpw" if True else "cpb"
        self._emit(f"{cpw}{TAB}{mem},0x{imm:X}")
        self._emit(f"j{TAB}{jcond},L{br.target}")
        emit_block([it for it in then_items if isinstance(it, Quad)])
        self.out.append(f"L{br.target}:  ;1 ")
        emit_block([it for it in else_items if isinstance(it, Quad)])
        return True

    def _match_shift(self, body) -> bool:
        quads = [b for b in body if isinstance(b, Quad)]
        alu = next((q for q in quads if q.op in ("<<", ">>")), None)
        if alu is None:
            return False
        src_of = {q.re.raw: q.a2 for q in quads
                  if q.op == "=" and q.re.kind == OperandKind.TEMP
                  and q.a2.kind == OperandKind.PARAM}
        v_src = src_of.get(alu.a1.raw)
        c_src = src_of.get(alu.a2.raw)
        if v_src is None or c_src is None:
            return False
        v_off = self.param_off.get(v_src.index, 4)
        c_off = self.param_off.get(c_src.index, 6)
        v_type = (self.fn.params[v_src.index - 1].type_
                  if 0 < v_src.index <= len(self.fn.params) else None)
        signed = v_type in (2, 4, 6, 8)
        if alu.op == "<<":
            op = "sll"
        else:
            op = "sra" if signed else "srl"
        self._emit(f"ld{TAB}WA,(XSP+0x{c_off:X})")
        self._emit(f"ld{TAB}HL,(XSP+0x{v_off:X})")
        self._emit(f"and{TAB}A,0xf", comment="00001111b")
        self._emit("ret{0}z".format(TAB))
        self._emit(f"{op}{TAB}A,HL")
        lbl = self.mod_label_next()
        self.out.append(f"L{lbl}:  ;1 ")
        self._emit("ret")
        return True

    def mod_label_next(self) -> int:
        n = getattr(self.mod, "_label_counter", 50000)
        self.mod._label_counter = n + 1
        return n

    def _match_muldiv(self, body) -> bool:
        quads = [b for b in body if isinstance(b, Quad)]
        alu = next((q for q in quads if q.op in ("*", "/", "%")), None)
        if alu is None:
            return False
        src_of = {q.re.raw: q.a2 for q in quads
                  if q.op == "=" and q.re.kind == OperandKind.TEMP
                  and q.a2.kind == OperandKind.PARAM}
        a_src = src_of.get(alu.a1.raw)
        b_src = src_of.get(alu.a2.raw)
        if a_src is None or b_src is None:
            return False
        a_off = self.param_off.get(a_src.index, 4)
        b_off = self.param_off.get(b_src.index, 6)
        self._emit(f"ld{TAB}BC,(XSP+0x{b_off:X})")
        self._emit(f"ld{TAB}WA,(XSP+0x{a_off:X})")
        if alu.op == "*":
            self._emit(f"mul{TAB}XWA,BC")
            self._emit(f"ld{TAB}HL,WA")
        else:
            self._emit("extz{0}XWA".format(TAB))
            self._emit(f"div{TAB}XWA,BC")
            self._emit(f"ld{TAB}HL,{'QWA' if alu.op == '%' else 'WA'}")
        self._emit("ret")
        return True

def _elem_size(mod: Module, t: int) -> int | None:
    seen: set[int] = set()
    while t not in seen:
        seen.add(t)
        if t in mod.ptr_types:
            return 4
        if t in mod.typedefs:
            t = mod.typedefs[t]
        elif t in mod.qualified_types:
            t = mod.qualified_types[t]
        else:
            break
    return type_size(t)

def _label_sclass(line: str | None) -> int:
    if not line:
        return -1
    fields = line.strip().split(",")
    if len(fields) > 3 and fields[3].lstrip("-").isdigit():
        return int(fields[3])
    return -1

def _module_name(file_path: str) -> str:
    p = file_path.replace("\\", "/")
    if len(p) > 1 and p[1] == ":":
        p = p[2:]
    p = p.lstrip("/")
    out = "".join(c if c.isalnum() else "_" for c in p)
    return out

def emit_module(mod: Module, module_name: str | None = None) -> str:
    lines: list[str] = []
    name = module_name or _module_name(mod.file)
    lines.append("; NgpCraft Toolchain v2 backend (TAC -> asm)")
    lines.append(f"{TAB}$MAXIMUM")
    lines.append(f"{TAB}module {name}")

    lines.append("f_code section code large align=1,1")
    use_isel = os.environ.get("V2_ISEL", "1") != "0"
    from tac_parser import Call
    defined_labels = {f"_{fn.name}" for fn in mod.functions}
    externs: list[str] = []

    def add_extern(sym: str):
        if sym not in externs:
            externs.append(sym)

    _global_sclass: dict[str, int] = {}
    for g in mod.globals:
        gname = g.name if g.name.startswith("_") else f"_{g.name}"
        _global_sclass[gname] = g.sclass

    def _scan_symbols(op):
        if op is None:
            return
        if hasattr(op, "kind") and op.kind == OperandKind.SYMBOL and op.name:
            yield op.name
            return
        if hasattr(op, "base"):
            yield from _scan_symbols(op.base)

    for fn in mod.functions:
        for it in fn.body:
            if isinstance(it, Call):
                tgt = it.target.lstrip("@")
                tgt = tgt if tgt.startswith("_") else f"_{tgt}"
                if tgt not in defined_labels:
                    add_extern(tgt)
            if isinstance(it, Quad):
                for o in (it.a1, it.a2, it.re):
                    for sym in _scan_symbols(o):
                        ename = sym if sym.startswith("_") else f"_{sym}"
                        if _global_sclass.get(ename) == 6 \
                                and ename not in defined_labels:
                            add_extern(ename)
            if isinstance(it, CallArg):
                for sym in _scan_symbols(it.arg):
                    ename = sym if sym.startswith("_") else f"_{sym}"
                    if _global_sclass.get(ename) == 6 \
                            and ename not in defined_labels:
                        add_extern(ename)
        if _label_sclass(fn.label_line) != 5:
            lines.append(f"{TAB}public _{fn.name}")
        lines.append(f"_{fn.name}:")
        if fn.static_consts and not use_isel:
            for sc in fn.static_consts:
                if sc.is_const:
                    lines.append(f"{TAB}f_const section romdata large align=2,2")
                else:
                    lines.append(f"{TAB}f_data section data large align=2,2")
                lines.append(f"{sc.label}:")
                values_str = ",".join(str(v) for v in sc.init_values)
                lines.append(f"{TAB}dw {values_str}")
            lines.append(f"{TAB}f_code section code large align=1,1")
        emitted = False
        if use_isel:
            try:
                from isel import select_function
                fn_lines, sel = select_function(fn, mod)
                lines.extend(fn_lines)
                for h in sel.externs:
                    add_extern(h)
                emitted = True
            except Exception:
                emitted = False
        if not emitted:
            cg = CodeGen(fn, mod)
            try:
                lines.extend(cg.generate())
            except BackendError as e:
                lines.append(f"{TAB}; TODO unsupported: {e}")

    extern_set = set(externs)

    def _asm_name(g) -> str:
        return g.name if g.name.startswith("_") else f"_{g.name}"

    data_globals = [g for g in mod.globals
                    if _asm_name(g) not in extern_set
                    and _asm_name(g) not in defined_labels
                    and g.sclass != 6]

    extern_pos = [i for i, g in enumerate(mod.globals)
                  if _asm_name(g) in extern_set]
    data_pos = [i for i, g in enumerate(mod.globals)
                if _asm_name(g) not in extern_set]
    all_externs_tracked = all(
        any(_asm_name(g) == e for g in mod.globals) for e in externs)
    extern_after_data = bool(
        externs and data_globals and all_externs_tracked
        and extern_pos and data_pos and min(extern_pos) > max(data_pos))

    def _emit_extern():
        for i in range(0, len(externs), 8):
            lines.append(f"{TAB}extern large " + ",".join(externs[i:i + 8]))

    if not extern_after_data:
        _emit_extern()
    if data_globals:
        lines.append("f_area section data large align=2,2")
        for g in data_globals:
            if g.type_ in mod.array_types:
                elem, count = mod.array_types[g.type_]
                sz = (_elem_size(mod, elem) or 1) * count
            else:
                sz = _elem_size(mod, g.type_) or 2
            label = _asm_name(g)
            if g.sclass != 5:
                lines.append(f"{TAB}public {label}")
            lines.append(f"{label}:")
            lines.append(f"{TAB}dsb {sz}")

    if extern_after_data:
        _emit_extern()
    lines.append(f"{TAB}end")
    return CRLF.join(lines) + CRLF

def main() -> int:
    import argparse
    ap = argparse.ArgumentParser(description="TAC -> asm backend (v2 Phase A)")
    ap.add_argument("tac", help="fichier .tac (de thc1)")
    ap.add_argument("-o", "--out", help="fichier asm de sortie")
    ap.add_argument("--module", help="nom de module override")
    args = ap.parse_args()

    mod = parse_tac_file(args.tac)
    asm = emit_module(mod, args.module)
    if args.out:
        with open(args.out, "w", newline="") as f:
            f.write(asm)
    else:
        sys.stdout.write(asm)
    return 0

if __name__ == "__main__":
    sys.exit(main())
