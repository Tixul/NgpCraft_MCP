from __future__ import annotations

from typing import Optional

from .tokens import TokenId

RESERVED_SENTINEL = 0xFFFF

KEYWORDS_C = {
    "void":     (TokenId.TYPE_SPEC, 0x0001),
    "char":     (TokenId.TYPE_SPEC, 0x0002),
    "short":    (TokenId.TYPE_SPEC, 0x0004),
    "int":      (TokenId.TYPE_SPEC, 0x0008),
    "long":     (TokenId.TYPE_SPEC, 0x0010),
    "float":    (TokenId.TYPE_SPEC, 0x0020),
    "double":   (TokenId.TYPE_SPEC, 0x0040),
    "signed":   (TokenId.TYPE_SPEC, 0x0080),
    "unsigned": (TokenId.TYPE_SPEC, 0x0100),

    "typedef":  (TokenId.STORAGE_CLASS, 0x0001),
    "extern":   (TokenId.STORAGE_CLASS, 0x0002),
    "static":   (TokenId.STORAGE_CLASS, 0x0004),
    "auto":     (TokenId.STORAGE_CLASS, 0x0008),
    "register": (TokenId.STORAGE_CLASS, 0x0010),

    "struct":   (TokenId.TAG_STRUCT_UNION, 0x0001),
    "union":    (TokenId.TAG_STRUCT_UNION, 0x0002),

    "const":    (TokenId.QUALIFIER, 0x0001),
    "volatile": (TokenId.QUALIFIER, 0x0002),

    "break":    (TokenId.BREAK, 0x0000),
    "case":     (TokenId.CASE, 0x0000),
    "continue": (TokenId.CONTINUE, 0x0000),
    "default":  (TokenId.DEFAULT, 0x0000),
    "do":       (TokenId.DO, 0x0000),
    "else":     (TokenId.ELSE, 0x0000),
    "enum":     (TokenId.TAG_ENUM, 0x0000),
    "for":      (TokenId.FOR, 0x0000),
    "goto":     (TokenId.GOTO, 0x0000),
    "if":       (TokenId.IF, 0x0000),
    "return":   (TokenId.RETURN, 0x0000),
    "sizeof":   (TokenId.SIZEOF, 0x0000),
    "switch":   (TokenId.SWITCH, 0x0000),
    "while":    (TokenId.WHILE, 0x0000),
}
assert len(KEYWORDS_C) == 32, f"Expected 32 C keywords, got {len(KEYWORDS_C)}"

KEYWORDS_TOSHIBA = {
    "__asm":      (TokenId.ASM_BLOCK, 0x0001),
    "__ASM":      (TokenId.ASM_BLOCK, 0x0002),

    "__inline":   (TokenId.STORAGE_CLASS, 0x0020),

    "__io":       (TokenId.IO_ATTR, 0x0040),

    "__adecl":    (TokenId.CC_ATTR, 0x0001),
    "__cdecl":    (TokenId.CC_ATTR, 0x0002),
    "__interrupt": (TokenId.CC_ATTR, 0x0004),
    "__eit":      (TokenId.CC_ATTR, RESERVED_SENTINEL),
    "__ing":      (TokenId.CC_ATTR, RESERVED_SENTINEL),
    "__fortran":  (TokenId.CC_ATTR, RESERVED_SENTINEL),
    "__pascal":   (TokenId.CC_ATTR, RESERVED_SENTINEL),

    "__tiny":     (TokenId.MEM_MODEL, 0x0001),
    "__near":     (TokenId.MEM_MODEL, 0x0002),
    "__far":      (TokenId.MEM_MODEL, 0x0003),
    "__compact":  (TokenId.MEM_MODEL, 0x0004),
    "__bank":     (TokenId.MEM_MODEL, RESERVED_SENTINEL),
    "__local":    (TokenId.MEM_MODEL, 0x0008),
    "__pic":      (TokenId.MEM_MODEL, 0x000d),
    "__pid":      (TokenId.MEM_MODEL, 0x000e),

    "__bsec":     (TokenId.SECTION_ATTR, RESERVED_SENTINEL),
    "__lsec":     (TokenId.SECTION_ATTR, RESERVED_SENTINEL),

    "__regbank":  (TokenId.REGBANK_ATTR, 0x0004),

    "__W":  (TokenId.REG_NAME, 0x0300),
    "__A":  (TokenId.REG_NAME, 0x0301),
    "__B":  (TokenId.REG_NAME, 0x0302),
    "__C":  (TokenId.REG_NAME, 0x0303),
    "__D":  (TokenId.REG_NAME, 0x0304),
    "__E":  (TokenId.REG_NAME, 0x0305),
    "__H":  (TokenId.REG_NAME, 0x0306),
    "__L":  (TokenId.REG_NAME, 0x0307),

    "__WA": (TokenId.REG_NAME, 0x0703),
    "__BC": (TokenId.REG_NAME, 0x0704),
    "__DE": (TokenId.REG_NAME, 0x0705),
    "__HL": (TokenId.REG_NAME, 0x0706),
    "__IX": (TokenId.REG_NAME, 0x0707),
    "__IY": (TokenId.REG_NAME, 0x0708),
    "__IZ": (TokenId.REG_NAME, 0x0709),
    "__SP": (TokenId.REG_NAME, 0x070a),

    "__XWA": (TokenId.REG_NAME, 0x0910),
    "__XBC": (TokenId.REG_NAME, 0x0911),
    "__XDE": (TokenId.REG_NAME, 0x0912),
    "__XHL": (TokenId.REG_NAME, 0x0913),
    "__XIX": (TokenId.REG_NAME, 0x0914),
    "__XIY": (TokenId.REG_NAME, 0x0915),
    "__XIZ": (TokenId.REG_NAME, 0x0916),
    "__XSP": (TokenId.REG_NAME, 0x0917),

    "__SR":  (TokenId.REG_NAME, 0x0918),
    "__ZF":  (TokenId.REG_NAME, 0x0919),
    "__VF":  (TokenId.REG_NAME, 0x091a),
    "__CF":  (TokenId.REG_NAME, 0x091b),

    "__NSP":  (TokenId.REG_NAME, 0x091c),
    "__XNSP": (TokenId.REG_NAME, 0x091d),

    "__INTNEST": (TokenId.REG_NAME, 0x091e),
}

_DMA_GROUPS = [
    ("DMAS", 0x0920),
    ("DMAD", 0x0928),
    ("DMAC", 0x0930),
    ("DMAM", 0x0938),
]
for _prefix, _base in _DMA_GROUPS:
    for _i in range(8):
        KEYWORDS_TOSHIBA[f"__{_prefix}{_i}"] = (TokenId.REG_NAME, _base + _i)

assert len(KEYWORDS_TOSHIBA) == 85, (
    f"Expected 85 Toshiba keywords, got {len(KEYWORDS_TOSHIBA)}"
)

_ALL_KEYWORDS = {**KEYWORDS_C, **KEYWORDS_TOSHIBA}

def lookup(name: str) -> Optional[tuple[TokenId, int]]:
    return _ALL_KEYWORDS.get(name)

def is_reserved_sentinel(token_value: int) -> bool:
    return token_value == RESERVED_SENTINEL

def hash_name(name: str) -> int:
    h = 0
    for c in name:
        h = (h * 2 + ord(c)) & 0xff
    return h

def total_keywords() -> int:
    return len(_ALL_KEYWORDS)

assert total_keywords() == 117
