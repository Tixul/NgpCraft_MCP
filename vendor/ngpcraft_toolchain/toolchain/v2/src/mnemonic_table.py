#!/usr/bin/env python3
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

@dataclass(frozen=True)
class Mnemonic:
    name: str
    idx7: int
    flags16: int
    category: str
    handler_fun: str
    note: str = ""

    @property
    def is_no_op(self) -> bool:
        return self.idx7 == 0x02

    @property
    def is_dispatch_error(self) -> bool:
        return self.idx7 in _ERROR_SLOTS

_ERROR_SLOTS = frozenset({
    0x0e,
    0x1a, 0x1b, 0x1c, 0x1d, 0x1e, 0x1f, 0x20,
    0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27,
    0x3d, 0x41,
    0x4b, 0x4c,
    0x52, 0x55,
    0x53, 0x54,
    0x5a, 0x5b, 0x5c, 0x5d, 0x5e,
})

MNEMONICS_DATA = [
    ("=",       0x00, 0x9000, "assign",    "FUN_00409ab0", "Assignment"),
    ("FASS",    0x01, 0x9001, "assign",    "FUN_0040d340", "Float-ASSign (révélé via disasm_query byte-dump)"),
    ("DUMMY",   0x02, 0x8002, "assign",    "FUN_00409b50", "NO-OP — skip totalement"),
    ("PIN",     0x03, 0x8003, "assign",    "FUN_00409b50", "Pointer-In (asmASS variant)"),
    ("FLAG",    0x04, 0x9004, "assign",    "FUN_0040a9e0", "Flag setup"),
    ("CONV",    0x05, 0x9005, "convert",   "FUN_0040a0f0", "Type conversion (asmCONV)"),
    ("HIGH",    0x06, 0x9006, "convert",   "FUN_0040a880", "Extract high bits"),
    ("LOW",     0x07, 0x9007, "convert",   "FUN_0040a880", "Extract low bits"),
    ("FORCE",   0x08, 0x9008, "convert",   "FUN_0040a970", "Force value to reg"),
    ("EX",      0x09, 0xc009, "compare",   "FUN_0040adb0", "Compare-fusion (consomme next node, asmFLAG main)"),
    ("BSET",    0x0a, 0xd00a, "bitop",     "FUN_00405450", "Bit set"),
    ("BCLR",    0x0b, 0xd00b, "bitop",     "FUN_00405450", "Bit clear"),
    ("BFINS",   0x0c, 0xd00c, "bitop",     "FUN_00405780", "Bit-field insert"),
    ("BFEXT",   0x0d, 0x900d, "bitop",     "FUN_00405bc0", "Bit-field extract"),
    ("LDIR",    0x0e, 0x900e, "block",     "FUN_00401590", "LDIR block-instruction (slot error pre-opt)"),
    ("LDDR",    0x0f, 0x900f, "block",     "FUN_0040cce0", "LDDR block-instruction"),

    ("+=",      0x10, 0xd010, "compound",  "FUN_0040ae80", "ADD-assign"),
    ("-=",      0x11, 0xd011, "compound",  "FUN_0040ae80", "SUB-assign"),
    ("*=",      0x12, 0xd012, "compound",  "FUN_0040ae80", "MUL-assign"),
    ("/=",      0x13, 0xd013, "compound",  "FUN_0040ae80", "DIV-assign"),
    ("%=",      0x14, 0xd014, "compound",  "FUN_0040ae80", "MOD-assign"),
    ("<<=",     0x15, 0xd015, "compound",  "FUN_0040be90", "Shift-left-assign"),
    (">>=",     0x16, 0xd016, "compound",  "FUN_0040c0f0", "Shift-right-assign"),
    ("&=",      0x17, 0xd017, "compound",  "FUN_0040c120", "AND-assign"),
    ("|=",      0x18, 0xd018, "compound",  "FUN_0040c120", "OR-assign"),
    ("^=",      0x19, 0xd019, "compound",  "FUN_0040c120", "XOR-assign"),

    ("+",       0x1a, 0xb41a, "binop",     "FUN_00401550", "ADD (slot error post-pre-emit)"),
    ("-",       0x1b, 0xb01b, "binop",     "FUN_00401550", "SUB"),
    ("*",       0x1c, 0xb41c, "binop",     "FUN_00401550", "MUL"),
    ("/",       0x1d, 0xb01d, "binop",     "FUN_00401550", "DIV"),
    ("%",       0x1e, 0xb01e, "binop",     "FUN_00401550", "MOD"),
    ("<<",      0x1f, 0xb01f, "shift",     "FUN_00401550", "Shift-left"),
    (">>",      0x20, 0xb020, "shift",     "FUN_00401550", "Shift-right"),
    ("&",       0x21, 0xb421, "binop",     "FUN_00401550", "Bitwise AND"),
    ("|",       0x22, 0xb422, "binop",     "FUN_00401550", "Bitwise OR"),
    ("^",       0x23, 0xb423, "binop",     "FUN_00401550", "Bitwise XOR"),
    ("ADD",     0x24, 0xb024, "binop",     "FUN_00401550", "ADD (variant — possibly addr-add)"),

    ("UPLUS",   0x25, 0x9025, "unary",     "FUN_00401550", "Unary plus"),
    ("UMINUS",  0x26, 0x9026, "unary",     "FUN_00401550", "Unary minus"),
    ("~",       0x27, 0x9027, "unary",     "FUN_00401550", "Bitwise NOT"),
    ("ADDR",    0x28, 0x9028, "unary",     "FUN_0040c2a0", "Address-of"),
    ("NEG",     0x29, 0xc029, "unary",     "FUN_0040c140", "Negation"),
    ("NOT",     0x2a, 0xc02a, "unary",     "FUN_0040c140", "Logical NOT"),

    ("++",      0x2b, 0xd02b, "unary",     "FUN_0040b0c0", "Increment (peephole inc/dec for *2^k)"),
    ("--",      0x2c, 0xd02c, "unary",     "FUN_0040b0c0", "Decrement"),

    ("<=",      0x2d, 0xb82d, "compare",   "FUN_0040c690", "Less-or-equal"),
    ("<",       0x2e, 0xb82e, "compare",   "FUN_0040c690", "Less-than"),
    (">=",      0x2f, 0xb82f, "compare",   "FUN_0040c690", "Greater-or-equal"),
    (">",       0x30, 0xb830, "compare",   "FUN_0040c690", "Greater-than"),
    ("==",      0x31, 0xbc31, "compare",   "FUN_0040c690", "Equal"),
    ("!=",      0x32, 0xbc32, "compare",   "FUN_0040c690", "Not-equal"),

    ("CCALL",   0x33, 0x9233, "call",      "FUN_00410470", "C-call (cdecl)"),
    ("CCALP",   0x34, 0x9234, "call",      "FUN_00410470", "C-call pointer"),
    ("ACALL",   0x35, 0x9235, "call",      "FUN_00410da0", "A-call (adecl)"),
    ("ACALP",   0x36, 0x9236, "call",      "FUN_00410da0", "A-call pointer"),
    ("ARICALL", 0x37, 0xb237, "call",      "FUN_00411480", "ARIthmetic CALL (C9H_* runtime helpers)"),
    ("FCALL",   0x38, 0x5238, "call",      "FUN_0040d180", "Float call variant 1"),
    ("FCALL",   0x39, 0x7239, "call",      "FUN_0040d180", "Float call variant 2"),
    ("FCALL",   0x3a, 0xb23a, "call",      "FUN_0040d180", "Float call variant 3"),

    ("CARG",      0x3b, 0x403b, "carg",   "FUN_0040faf0", "C-arg push"),
    ("CARG &",    0x3c, 0x403c, "carg",   "FUN_0040faf0", "C-arg push (addr-of)"),
    ("CARG LDIR", 0x3d, 0x403d, "carg",   "FUN_00401590", "C-arg push (block copy)"),
    ("CFARG",     0x3e, 0x403e, "carg",   "FUN_0040d7f0", "C-arg float"),
    ("AARG",      0x3f, 0x403f, "carg",   "FUN_00410a00", "A-arg push"),
    ("AARG &",    0x40, 0x4040, "carg",   "FUN_00410a00", "A-arg push (addr-of)"),
    ("AARG LDIR", 0x41, 0x4041, "carg",   "FUN_00401590", "A-arg push (block copy)"),
    ("AFARG",     0x42, 0x4042, "carg",   "FUN_0040d7f0", "A-arg float"),

    ("BLE",     0x43, 0x3943, "branch",    "FUN_00406c90", "Byte branch <="),
    ("BLT",     0x44, 0x3944, "branch",    "FUN_00406c90", "Byte branch <"),
    ("BGE",     0x45, 0x3945, "branch",    "FUN_00406c90", "Byte branch >="),
    ("BGT",     0x46, 0x3946, "branch",    "FUN_00406c90", "Byte branch >"),
    ("BEQ",     0x47, 0x3d47, "branch",    "FUN_00406c90", "Byte branch =="),
    ("BNE",     0x48, 0x3d48, "branch",    "FUN_00406c90", "Byte branch !="),
    ("JRBC",    0x49, 0x3949, "branch",    "FUN_00405530", "Jump-relative if bit clear"),
    ("JRBS",    0x4a, 0x394a, "branch",    "FUN_00405530", "Jump-relative if bit set"),

    ("FALSE",   0x4b, 0x114b, "branch",    "FUN_00401550", "Branch if false (slot error post-pre-emit)"),
    ("TRUE",    0x4c, 0x114c, "branch",    "FUN_00401550", "Branch if true"),
    ("SWITCH",  0x4d, 0x404d, "switch",    "FUN_00407300", "Switch start"),
    ("SWCONST", 0x4e, 0x904e, "switch",    "FUN_00407300", "Switch constant case"),
    ("CONST",   0x4f, 0x904f, "switch",    "FUN_00407300", "Constant data"),
    ("JMP",     0x50, 0x0150, "branch",    "FUN_004072b0", "Unconditional jump"),
    ("LAB",     0x51, 0x0051, "label",     "FUN_004017d0", "Label definition"),
    ("LINE",    0x52, 0x0052, "directive", "FUN_004017c0", "Line marker (skip-list)"),

    ("{",        0x53, 0x0053, "directive", "FUN_00401880", "Block start"),
    ("}",        0x54, 0x0054, "directive", "FUN_00401880", "Block end"),
    ("FILE",     0x55, 0x0055, "directive", "FUN_004017b0", "File directive"),
    ("asm",      0x56, 0x0056, "directive", "FUN_00401760", "Inline asm (lowercase)"),
    ("ASM",      0x57, 0x0057, "directive", "FUN_00401760", "Inline asm uppercase"),
    ("BEGIN",    0x58, 0x0058, "directive", "FUN_0040e830", "Function start (prologue)"),
    ("END",      0x59, 0x0059, "directive", "FUN_0040f150", "Function end (epilogue)"),
    ("SECTION",  0x5a, 0x005a, "directive", "FUN_00401550", "Section directive"),
    ("STACK",    0x5b, 0x005b, "directive", "FUN_00401550", "Stack-check directive"),
    ("LOOP",     0x5c, 0x005c, "directive", "FUN_00401550", "Loop opt directive"),
    ("DEFINE",   0x5d, 0x005d, "directive", "FUN_00401550", "Define directive"),
    ("DISINT",   0x5e, 0x005e, "directive", "FUN_00401550", "DisInterrupt"),
    ("BASEPUSH", 0x5f, 0x005f, "directive", "FUN_0040dae0", "Base ptr push (PUSH XIY,XIX)"),
    ("BASEPOP",  0x60, 0x0060, "directive", "FUN_0040dae0", "Base ptr pop (POP XIX,XIY)"),
]

_BY_NAME: dict[str, Mnemonic] = {}
_BY_IDX7: dict[int, Mnemonic] = {}
_ALL: list[Mnemonic] = []

for name, idx7, flags16, cat, handler, note in MNEMONICS_DATA:
    m = Mnemonic(name=name, idx7=idx7, flags16=flags16, category=cat,
                 handler_fun=handler, note=note)
    _ALL.append(m)
    if name in _BY_NAME and _BY_NAME[name].idx7 != idx7:
        pass
    else:
        _BY_NAME[name] = m
    _BY_IDX7[idx7] = m

def lookup(name: str) -> Optional[Mnemonic]:
    return _BY_NAME.get(name)

def lookup_by_idx7(idx7: int) -> Optional[Mnemonic]:
    return _BY_IDX7.get(idx7 & 0x7F)

def all_mnemonics() -> list[Mnemonic]:
    return list(_ALL)

def mnemonics_by_category(category: str) -> list[Mnemonic]:
    return [m for m in _ALL if m.category == category]

def _dump():
    print(f"{'idx7':>5} {'flags16':>7} {'name':<14} {'category':<10} {'handler':<14}")
    print("-" * 65)
    for m in sorted(_ALL, key=lambda x: x.idx7):
        flag = "!" if m.is_dispatch_error else ("*" if m.is_no_op else " ")
        print(f"{flag} 0x{m.idx7:02x}  0x{m.flags16:04x} {m.name:<14} {m.category:<10} {m.handler_fun}")
    print(f"\nTotal: {len(_ALL)} mnémoniques.")

if __name__ == "__main__":
    _dump()
