#!/usr/bin/env python3
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

@dataclass(frozen=True)
class DispatchSlot:
    idx7: int
    handler_fun: str
    handler_name: str
    is_error: bool
    role: str
    note: str = ""

_DISPATCH_DATA = [
    (0x00, "FUN_00409ab0", "asmASS",          "assign",    "Assignment principal (`=`)"),
    (0x01, "FUN_0040d340", "asmASS_variant",  "assign",    "Variant non résolu (??SS)"),
    (0x02, "FUN_00409b50", "asmASS_dummy",    "assign",    "NO-OP (return immédiat)"),
    (0x03, "FUN_00409b50", "asmASS_pin",      "assign",    "Pointer-In via asmASS"),
    (0x04, "FUN_0040a9e0", "asmFORCE_main",   "convert",   "FORCE / FLAG setup"),
    (0x05, "FUN_0040a0f0", "asmCONV",         "convert",   "Type conversion"),
    (0x06, "FUN_0040a880", "asmHIGH",         "convert",   "Extract HIGH bits"),
    (0x07, "FUN_0040a880", "asmLOW",          "convert",   "Extract LOW bits"),
    (0x08, "FUN_0040a970", "asmFORCE_v",      "convert",   "FORCE variant"),
    (0x09, "FUN_0040adb0", "asmFLAG/EX",      "compare",   "Compare avec next-node fusion"),
    (0x0a, "FUN_00405450", "asmBIT_set",      "bitop",     "BSET (bit set)"),
    (0x0b, "FUN_00405450", "asmBIT_clr",      "bitop",     "BCLR (bit clear)"),
    (0x0c, "FUN_00405780", "asmBFINS",        "bitop",     "Bit-field insert"),
    (0x0d, "FUN_00405bc0", "asmBFEXT",        "bitop",     "Bit-field extract"),
    (0x0e, "FUN_00401590", "asmError_v1",     "error",     "ERROR slot"),
    (0x0f, "FUN_0040cce0", "asmLDDR",         "block",     "Block LDDR"),
    (0x10, "FUN_0040ae80", "asmARI_add",      "compound",  "+= (ADD-assign)"),
    (0x11, "FUN_0040ae80", "asmARI_sub",      "compound",  "-= (SUB-assign)"),
    (0x12, "FUN_0040ae80", "asmARI_mul",      "compound",  "*= (MUL-assign)"),
    (0x13, "FUN_0040ae80", "asmARI_div",      "compound",  "/= (DIV-assign)"),
    (0x14, "FUN_0040ae80", "asmARI_mod",      "compound",  "%= (MOD-assign)"),
    (0x15, "FUN_0040be90", "asmSHL_assign",   "compound",  "<<= (shl-assign)"),
    (0x16, "FUN_0040c0f0", "asmSHR_assign",   "compound",  ">>= (shr-assign)"),
    (0x17, "FUN_0040c120", "asmAND_assign",   "compound",  "&= (and-assign)"),
    (0x18, "FUN_0040c120", "asmOR_assign",    "compound",  "|= (or-assign)"),
    (0x19, "FUN_0040c120", "asmXOR_assign",   "compound",  "^= (xor-assign)"),
    (0x1a, "FUN_00401550", "asmError",        "error",     "ERROR (binop + dispatch path special)"),
    (0x1b, "FUN_00401550", "asmError",        "error",     "ERROR (binop -)"),
    (0x1c, "FUN_00401550", "asmError",        "error",     "ERROR (binop *)"),
    (0x1d, "FUN_00401550", "asmError",        "error",     "ERROR (binop /)"),
    (0x1e, "FUN_00401550", "asmError",        "error",     "ERROR (binop %)"),
    (0x1f, "FUN_00401550", "asmError",        "error",     "ERROR (shift <<)"),
    (0x20, "FUN_00401550", "asmError",        "error",     "ERROR (shift >>)"),
    (0x21, "FUN_00401550", "asmError",        "error",     "ERROR (binop &)"),
    (0x22, "FUN_00401550", "asmError",        "error",     "ERROR (binop |)"),
    (0x23, "FUN_00401550", "asmError",        "error",     "ERROR (binop ^)"),
    (0x24, "FUN_00401550", "asmError",        "error",     "ERROR (binop ADD variant)"),
    (0x25, "FUN_00401550", "asmError",        "error",     "ERROR (UPLUS)"),
    (0x26, "FUN_00401550", "asmError",        "error",     "ERROR (UMINUS)"),
    (0x27, "FUN_00401550", "asmError",        "error",     "ERROR (~)"),
    (0x28, "FUN_0040c2a0", "asmADDR",         "unary",     "Address-of"),
    (0x29, "FUN_0040c140", "asmNEG",          "unary",     "Negation"),
    (0x2a, "FUN_0040c140", "asmNOT",          "unary",     "Logical NOT"),
    (0x2b, "FUN_0040b0c0", "asmARI_inc",      "unary",     "++ avec peephole inc/dec"),
    (0x2c, "FUN_0040b0c0", "asmARI_dec",      "unary",     "--"),
    (0x2d, "FUN_0040c690", "asmCMP_le",       "compare",   "<="),
    (0x2e, "FUN_0040c690", "asmCMP_lt",       "compare",   "<"),
    (0x2f, "FUN_0040c690", "asmCMP_ge",       "compare",   ">="),
    (0x30, "FUN_0040c690", "asmCMP_gt",       "compare",   ">"),
    (0x31, "FUN_0040c690", "asmCMP_eq",       "compare",   "=="),
    (0x32, "FUN_0040c690", "asmCMP_ne",       "compare",   "!="),
    (0x33, "FUN_00410470", "asmCCALL",        "call",      "CCALL (cdecl)"),
    (0x34, "FUN_00410470", "asmCCALP",        "call",      "CCALL pointer"),
    (0x35, "FUN_00410da0", "asmACALL",        "call",      "ACALL (adecl)"),
    (0x36, "FUN_00410da0", "asmACALP",        "call",      "ACALL pointer"),
    (0x37, "FUN_00411480", "asmARICALL",      "call",      "ARIthmetic CALL (helpers C9H_*)"),
    (0x38, "FUN_0040d180", "asmFCALL_1",      "call",      "Float call variant 1"),
    (0x39, "FUN_0040d180", "asmFCALL_2",      "call",      "Float call variant 2"),
    (0x3a, "FUN_0040d180", "asmFCALL_3",      "call",      "Float call variant 3"),
    (0x3b, "FUN_0040faf0", "asmCARG",         "carg",      "C-arg push"),
    (0x3c, "FUN_0040faf0", "asmCARG_addr",    "carg",      "C-arg push (addr-of)"),
    (0x3d, "FUN_00401590", "asmError_v1",     "error",     "ERROR (CARG LDIR — special)"),
    (0x3e, "FUN_0040d7f0", "asmCFARG",        "carg",      "C-arg float"),
    (0x3f, "FUN_00410a00", "asmAARG",         "carg",      "A-arg push"),
    (0x40, "FUN_00410a00", "asmAARG_addr",    "carg",      "A-arg push (addr-of)"),
    (0x41, "FUN_00401590", "asmError_v1",     "error",     "ERROR (AARG LDIR — special)"),
    (0x42, "FUN_0040d7f0", "asmAFARG",        "carg",      "A-arg float"),
    (0x43, "FUN_00406c90", "asmBranch_le",    "branch",    "BLE (byte branch <=)"),
    (0x44, "FUN_00406c90", "asmBranch_lt",    "branch",    "BLT (byte branch <)"),
    (0x45, "FUN_00406c90", "asmBranch_ge",    "branch",    "BGE (byte branch >=)"),
    (0x46, "FUN_00406c90", "asmBranch_gt",    "branch",    "BGT (byte branch >)"),
    (0x47, "FUN_00406c90", "asmBranch_eq",    "branch",    "BEQ (byte branch ==)"),
    (0x48, "FUN_00406c90", "asmBranch_ne",    "branch",    "BNE (byte branch !=)"),
    (0x49, "FUN_00405530", "asmJRBC",         "branch",    "Jump-relative if bit clear"),
    (0x4a, "FUN_00405530", "asmJRBS",         "branch",    "Jump-relative if bit set"),
    (0x4b, "FUN_00401550", "asmError",        "error",     "ERROR (FALSE — special pre-dispatch)"),
    (0x4c, "FUN_00401550", "asmError",        "error",     "ERROR (TRUE — special pre-dispatch)"),
    (0x4d, "FUN_00407300", "asmSwitch_start", "switch",    "SWITCH start"),
    (0x4e, "FUN_00407300", "asmSwitch_const", "switch",    "SWCONST"),
    (0x4f, "FUN_00407300", "asmSwitch_data",  "switch",    "CONST data"),
    (0x50, "FUN_004072b0", "asmJMP",          "branch",    "JMP unconditionnel"),
    (0x51, "FUN_004017d0", "asmLAB",          "label",     "LAB (label définition)"),
    (0x52, "FUN_004017c0", "asmError",        "error",     "LINE marker (filtré pré-dispatch)"),
    (0x53, "FUN_00401880", "asmGOTO_v1",      "directive", "Handler check (0x61 ok, sinon ERROR)"),
    (0x54, "FUN_00401880", "asmGOTO_v2",      "directive", "Handler check (0x62 ok, sinon ERROR)"),
    (0x55, "FUN_004017b0", "asmError",        "error",     "FILE directive (filtré pré-dispatch)"),
    (0x56, "FUN_00401760", "asmPUB",          "directive", "PUBLIC symbol decl"),
    (0x57, "FUN_00401760", "asmPUB_v",        "directive", "PUBLIC variant"),
    (0x58, "FUN_0040e830", "asmBEGIN",        "directive", "BEGIN (prologue de fonction)"),
    (0x59, "FUN_0040f150", "asmEND",          "directive", "END (épilogue de fonction)"),
    (0x5a, "FUN_00401550", "asmError",        "error",     "SECTION (filtré pré-dispatch)"),
    (0x5b, "FUN_00401550", "asmError",        "error",     "STACK (filtré pré-dispatch)"),
    (0x5c, "FUN_00401550", "asmError",        "error",     "LOOP (filtré pré-dispatch)"),
    (0x5d, "FUN_00401550", "asmError",        "error",     "DEFINE (filtré pré-dispatch)"),
    (0x5e, "FUN_00401550", "asmError",        "error",     "DISINT (filtré pré-dispatch)"),
    (0x5f, "FUN_0040dae0", "asmBASEPUSH",     "directive", "BASEPUSH (PUSH XIY, PUSH XIX)"),
    (0x60, "FUN_0040dae0", "asmBASEPOP",      "directive", "BASEPOP (POP XIX, POP XIY)"),
    (0x61, "FUN_00401880", "asmGOTO_v1",      "directive", "GOTO/JMP variant 1"),
    (0x62, "FUN_00401880", "asmGOTO_v2",      "directive", "GOTO/JMP variant 2"),
]

_ERROR_FUNS = frozenset({"FUN_00401550", "FUN_00401590",
                         "FUN_004017b0", "FUN_004017c0"})

_BY_IDX: dict[int, DispatchSlot] = {}
_BY_FUN: dict[str, list[DispatchSlot]] = {}

for idx7, fn, hname, role, note in _DISPATCH_DATA:
    slot = DispatchSlot(
        idx7=idx7,
        handler_fun=fn,
        handler_name=hname,
        is_error=(fn in _ERROR_FUNS),
        role=role,
        note=note,
    )
    _BY_IDX[idx7] = slot
    _BY_FUN.setdefault(fn, []).append(slot)

def lookup(idx7: int) -> Optional[DispatchSlot]:
    return _BY_IDX.get(idx7 & 0x7F)

def slots_for_handler(handler_fun: str) -> list[DispatchSlot]:
    return _BY_FUN.get(handler_fun, [])

def error_slots() -> list[DispatchSlot]:
    return [s for s in _BY_IDX.values() if s.is_error]

def all_slots() -> list[DispatchSlot]:
    return [_BY_IDX[i] for i in sorted(_BY_IDX.keys())]

def grouped_handlers() -> dict[str, list[int]]:
    return {fn: [s.idx7 for s in slots] for fn, slots in _BY_FUN.items()}

def _dump() -> None:
    print(f"{'idx7':>5} {'role':<10} {'handler':<14} {'name':<18} note")
    print("-" * 80)
    for s in all_slots():
        marker = "!" if s.is_error else " "
        print(f"{marker} 0x{s.idx7:02x} {s.role:<10} {s.handler_fun:<14} "
              f"{s.handler_name:<18} {s.note}")
    print(f"\nTotal : {len(_BY_IDX)} slots, "
          f"{len(error_slots())} en ERROR, "
          f"{len(_BY_FUN)} handlers distincts.")
    print(f"\nHandlers les plus utilisés :")
    for fn, slots in sorted(_BY_FUN.items(),
                            key=lambda x: -len(x[1]))[:10]:
        idxs = ", ".join(f"0x{s.idx7:02x}" for s in slots)
        print(f"  {fn} ({len(slots):2d} slot(s)) : {idxs}")

if __name__ == "__main__":
    _dump()
