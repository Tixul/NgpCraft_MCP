from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
from typing import Optional, Union

class TokenId(IntEnum):

    EOF = 0
    ERROR = 0x100

    TAG_ENUM = 0x26
    CASE = 0x27
    DEFAULT = 0x28
    IF = 0x29
    SWITCH = 0x2a
    WHILE = 0x2b
    DO = 0x2c
    FOR = 0x2d
    GOTO = 0x2e
    CONTINUE = 0x2f
    BREAK = 0x30
    RETURN = 0x31
    ASM_BLOCK = 0x32
    SIZEOF = 0x33
    ELSE = 0x34
    TYPE_SPEC = 0x35
    TAG_STRUCT_UNION = 0x36
    STORAGE_CLASS = 0x37
    QUALIFIER = 0x38

    CC_ATTR = 0x3d
    MEM_MODEL = 0x3e
    REGBANK_ATTR = 0x3f
    SECTION_ATTR = 0x40
    IO_ATTR = 0x41
    REG_NAME = 0x42

    IDENTIFIER = 0x200
    INT_LITERAL = 0x201
    LONG_LITERAL = 0x202
    UINT_LITERAL = 0x203
    ULONG_LITERAL = 0x204
    FLOAT_LITERAL = 0x205
    DOUBLE_LITERAL = 0x206
    LONG_DOUBLE_LITERAL = 0x207
    STRING_LITERAL = 0x208
    CHAR_LITERAL = 0x209
    HEX_LITERAL = 0x20a

    OP_LSHIFT = 0x210
    OP_RSHIFT = 0x211
    OP_LE = 0x212
    OP_GE = 0x213
    OP_EQ = 0x214
    OP_NE = 0x215
    OP_LAND = 0x216
    OP_LOR = 0x217
    OP_INC = 0x218
    OP_DEC = 0x219
    OP_ARROW = 0x21a
    OP_ELLIPSIS = 0x21b

    OP_ASSIGN_ADD = 0x220
    OP_ASSIGN_SUB = 0x221
    OP_ASSIGN_MUL = 0x222
    OP_ASSIGN_DIV = 0x223
    OP_ASSIGN_MOD = 0x224
    OP_ASSIGN_AND = 0x225
    OP_ASSIGN_OR = 0x226
    OP_ASSIGN_XOR = 0x227
    OP_ASSIGN_LSHIFT = 0x228
    OP_ASSIGN_RSHIFT = 0x229

    PUNCT_LPAREN = 0x300
    PUNCT_RPAREN = 0x301
    PUNCT_LBRACE = 0x302
    PUNCT_RBRACE = 0x303
    PUNCT_LBRACKET = 0x304
    PUNCT_RBRACKET = 0x305
    PUNCT_SEMI = 0x306
    PUNCT_COMMA = 0x307
    PUNCT_DOT = 0x308
    PUNCT_COLON = 0x309
    PUNCT_QUESTION = 0x30a

    OP_PLUS = 0x310
    OP_MINUS = 0x311
    OP_STAR = 0x312
    OP_SLASH = 0x313
    OP_PERCENT = 0x314
    OP_AMP = 0x315
    OP_PIPE = 0x316
    OP_CARET = 0x317
    OP_TILDE = 0x318
    OP_BANG = 0x319
    OP_ASSIGN = 0x31a
    OP_LT = 0x31b
    OP_GT = 0x31c

FLOAT_KIND_FLOAT = 0x913
FLOAT_KIND_DOUBLE = 0x914
FLOAT_KIND_LONG_DOUBLE = 0x915

@dataclass(slots=True)
class Token:

    id: TokenId
    value: Union[None, int, float, str]
    line: int
    col: int
    file: Optional[str] = None
    decimal: bool = True

    def __repr__(self) -> str:
        if self.value is None:
            return f"Token({self.id.name}@{self.line}:{self.col})"
        return f"Token({self.id.name}={self.value!r}@{self.line}:{self.col})"
