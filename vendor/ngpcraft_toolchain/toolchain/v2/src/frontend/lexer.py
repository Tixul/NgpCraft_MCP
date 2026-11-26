from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Iterator, Optional

from .keywords import lookup
from .tokens import (
    FLOAT_KIND_DOUBLE,
    FLOAT_KIND_FLOAT,
    FLOAT_KIND_LONG_DOUBLE,
    Token,
    TokenId,
)

_CC_WS    = 0x01
_CC_ALPHA = 0x02
_CC_DIGIT = 0x04
_CC_HEX   = 0x08
_CC_IDENT = 0x10
_CC_PUNCT = 0x20
_CC_OP    = 0x40
_CC_QUOTE = 0x80

_CHAR_CLASS = bytearray(256)
for _c in " \t\v\f":
    _CHAR_CLASS[ord(_c)] |= _CC_WS
for _c in "abcdefghijklmnopqrstuvwxyz_ABCDEFGHIJKLMNOPQRSTUVWXYZ":
    _CHAR_CLASS[ord(_c)] |= _CC_ALPHA | _CC_IDENT
for _c in "0123456789":
    _CHAR_CLASS[ord(_c)] |= _CC_DIGIT | _CC_IDENT
for _c in "abcdefABCDEF":
    _CHAR_CLASS[ord(_c)] |= _CC_HEX
for _c in "(){}[];,:?":
    _CHAR_CLASS[ord(_c)] |= _CC_PUNCT
for _c in "+-*/%&|^~!=<>.":
    _CHAR_CLASS[ord(_c)] |= _CC_OP
for _c in "'\"":
    _CHAR_CLASS[ord(_c)] |= _CC_QUOTE

_LINE_DIRECTIVE_RE = re.compile(r'^\s*#line\s+(\d+)(?:\s+"([^"]*)")?\s*$')

class LexError(Exception):

    def __init__(self, msg: str, line: int, col: int) -> None:
        super().__init__(f"{msg} at {line}:{col}")
        self.line = line
        self.col = col

_OP_2CHAR = {
    "<<": TokenId.OP_LSHIFT,
    ">>": TokenId.OP_RSHIFT,
    "<=": TokenId.OP_LE,
    ">=": TokenId.OP_GE,
    "==": TokenId.OP_EQ,
    "!=": TokenId.OP_NE,
    "&&": TokenId.OP_LAND,
    "||": TokenId.OP_LOR,
    "++": TokenId.OP_INC,
    "--": TokenId.OP_DEC,
    "->": TokenId.OP_ARROW,
    "+=": TokenId.OP_ASSIGN_ADD,
    "-=": TokenId.OP_ASSIGN_SUB,
    "*=": TokenId.OP_ASSIGN_MUL,
    "/=": TokenId.OP_ASSIGN_DIV,
    "%=": TokenId.OP_ASSIGN_MOD,
    "&=": TokenId.OP_ASSIGN_AND,
    "|=": TokenId.OP_ASSIGN_OR,
    "^=": TokenId.OP_ASSIGN_XOR,
}

_OP_3CHAR = {
    "<<=": TokenId.OP_ASSIGN_LSHIFT,
    ">>=": TokenId.OP_ASSIGN_RSHIFT,
    "...": TokenId.OP_ELLIPSIS,
}

_SINGLE_CHAR_TOK = {
    "(": TokenId.PUNCT_LPAREN,
    ")": TokenId.PUNCT_RPAREN,
    "{": TokenId.PUNCT_LBRACE,
    "}": TokenId.PUNCT_RBRACE,
    "[": TokenId.PUNCT_LBRACKET,
    "]": TokenId.PUNCT_RBRACKET,
    ";": TokenId.PUNCT_SEMI,
    ",": TokenId.PUNCT_COMMA,
    ".": TokenId.PUNCT_DOT,
    ":": TokenId.PUNCT_COLON,
    "?": TokenId.PUNCT_QUESTION,
    "+": TokenId.OP_PLUS,
    "-": TokenId.OP_MINUS,
    "*": TokenId.OP_STAR,
    "/": TokenId.OP_SLASH,
    "%": TokenId.OP_PERCENT,
    "&": TokenId.OP_AMP,
    "|": TokenId.OP_PIPE,
    "^": TokenId.OP_CARET,
    "~": TokenId.OP_TILDE,
    "!": TokenId.OP_BANG,
    "=": TokenId.OP_ASSIGN,
    "<": TokenId.OP_LT,
    ">": TokenId.OP_GT,
}

@dataclass
class Lexer:

    source: str
    file: Optional[str] = None
    pos: int = 0
    line: int = 1
    col: int = 1
    col_override: Optional[int] = None
    emitted_tokens: int = 0
    line_events: list[tuple[int, str, int, str, int]] = None

    def _peek(self, offset: int = 0) -> str:
        i = self.pos + offset
        if i >= len(self.source):
            return ""
        return self.source[i]

    def __post_init__(self) -> None:
        if self.line_events is None:
            self.line_events = []

    def _advance(self) -> str:
        if self.pos >= len(self.source):
            return ""
        c = self.source[self.pos]
        self.pos += 1
        if c == "\n":
            self.line += 1
            self.col = 1
        else:
            self.col += 1
        return c

    def _eof(self) -> bool:
        return self.pos >= len(self.source)

    def _skip_blanks(self) -> None:
        while not self._eof():
            c = self._peek()
            if c == "\x01":
                self.pos += 1
                start = self.pos
                while self.pos < len(self.source) and self.source[self.pos] != "\x01":
                    self.pos += 1
                self.col_override = int(self.source[start:self.pos] or "0")
                self.pos += 1
                continue
            if c == "\x02":
                self.col_override = None
                self.pos += 1
                continue
            if c == "#" and self.col == 1 and self._consume_line_directive():
                continue
            cc = _CHAR_CLASS[ord(c)] if c else 0
            if cc & _CC_WS or c == "\n":
                self._advance()
                continue
            if c == "/" and self._peek(1) == "/":
                while not self._eof() and self._peek() != "\n":
                    self._advance()
                continue
            if c == "/" and self._peek(1) == "*":
                start_line, start_col = self.line, self.col
                self._advance()
                self._advance()
                while True:
                    if self._eof():
                        raise LexError(
                            "Unterminated block comment", start_line, start_col
                        )
                    c = self._advance()
                    if c == "*" and self._peek() == "/":
                        self._advance()
                        break
                continue
            break

    def _consume_line_directive(self) -> bool:
        if self._peek() != "#" or self.col != 1:
            return False
        start = self.pos
        while not self._eof() and self._peek() != "\n":
            self._advance()
        text = self.source[start:self.pos]
        m = _LINE_DIRECTIVE_RE.match(text)
        if not m:
            self.pos = start
            self.col = 1
            return False
        old_file = self.file or ""
        old_line = self.line
        new_file = m.group(2) if m.group(2) is not None else old_file
        new_line = int(m.group(1))
        event_from_line = old_line if new_line == 1 else max(1, old_line - 1)
        self.line_events.append(
            (self.emitted_tokens, old_file, event_from_line, new_file, new_line)
        )
        if not self._eof() and self._peek() == "\n":
            self._advance()
        self.line = new_line
        self.file = new_file
        self.col = 1
        return True

    def _scan_identifier(self, start_line: int, start_col: int) -> Token:
        start = self.pos
        while not self._eof():
            c = self._peek()
            if not (_CHAR_CLASS[ord(c)] & _CC_IDENT):
                break
            self._advance()
        name = self.source[start:self.pos]
        kw = lookup(name)
        if kw is not None:
            tok_id, tok_value = kw
            if tok_id == TokenId.REG_NAME:
                return Token(tok_id, name, start_line, start_col, self.file)
            return Token(tok_id, tok_value, start_line, start_col, self.file)
        return Token(TokenId.IDENTIFIER, name, start_line, start_col, self.file)

    def _scan_number(self, start_line: int, start_col: int) -> Token:
        body_start = self.pos
        is_hex = False
        is_float = False

        if self._peek() == "0" and self._peek(1) in ("x", "X"):
            self._advance()
            self._advance()
            while not self._eof():
                c = self._peek()
                if _CHAR_CLASS[ord(c)] & (_CC_DIGIT | _CC_HEX):
                    self._advance()
                else:
                    break
            is_hex = True
        else:
            while not self._eof() and _CHAR_CLASS[ord(self._peek())] & _CC_DIGIT:
                self._advance()
            if self._peek() == "." and self._peek(1) and _CHAR_CLASS[ord(self._peek(1))] & _CC_DIGIT:
                is_float = True
                self._advance()
                while not self._eof() and _CHAR_CLASS[ord(self._peek())] & _CC_DIGIT:
                    self._advance()
            if self._peek() in ("e", "E"):
                is_float = True
                self._advance()
                if self._peek() in ("+", "-"):
                    self._advance()
                while not self._eof() and _CHAR_CLASS[ord(self._peek())] & _CC_DIGIT:
                    self._advance()

        body = self.source[body_start:self.pos]

        is_unsigned = False
        is_long = False
        is_explicit_float = False
        is_long_double = False
        while not self._eof():
            c = self._peek()
            if c in ("u", "U") and not is_float:
                is_unsigned = True
                self._advance()
            elif c in ("l", "L") and not is_float:
                is_long = True
                self._advance()
            elif c in ("l", "L") and is_float:
                is_long_double = True
                self._advance()
                break
            elif c in ("f", "F") and is_float:
                is_explicit_float = True
                self._advance()
                break
            else:
                break

        if is_float:
            value = float(body)
            if is_explicit_float:
                kind = TokenId.FLOAT_LITERAL
            elif is_long_double:
                kind = TokenId.LONG_DOUBLE_LITERAL
            else:
                kind = TokenId.DOUBLE_LITERAL
            return Token(kind, value, start_line, start_col, self.file)

        if is_hex:
            value = int(body, 16)
        elif body.startswith("0") and len(body) > 1:
            value = int(body, 8)
        else:
            value = int(body)

        if is_long and is_unsigned:
            kind = TokenId.ULONG_LITERAL
        elif is_long:
            kind = TokenId.LONG_LITERAL
        elif is_unsigned:
            kind = TokenId.UINT_LITERAL
        else:
            kind = TokenId.INT_LITERAL
        decimal = not is_hex and not (body.startswith("0") and len(body) > 1)
        return Token(kind, value, start_line, start_col, self.file, decimal)

    def _scan_char(self, start_line: int, start_col: int) -> Token:
        self._advance()
        if self._eof():
            raise LexError("Unterminated char literal", start_line, start_col)
        c = self._advance()
        if c == "\\":
            c = self._scan_escape(start_line, start_col)
        if self._peek() != "'":
            raise LexError("Multi-char or unterminated char literal", start_line, start_col)
        self._advance()
        return Token(TokenId.CHAR_LITERAL, ord(c) if isinstance(c, str) else c,
                     start_line, start_col, self.file)

    def _scan_string(self, start_line: int, start_col: int) -> Token:
        self._advance()
        parts: list[str] = []
        while True:
            if self._eof():
                raise LexError("Unterminated string literal", start_line, start_col)
            c = self._peek()
            if c == '"':
                self._advance()
                break
            if c == "\n":
                raise LexError("Newline in string literal", start_line, start_col)
            if c == "\\":
                self._advance()
                parts.append(self._scan_escape(start_line, start_col))
            else:
                parts.append(self._advance())
        return Token(TokenId.STRING_LITERAL, "".join(parts), start_line, start_col, self.file)

    def _scan_escape(self, ref_line: int, ref_col: int) -> str:
        if self._eof():
            raise LexError("EOF in escape sequence", ref_line, ref_col)
        c = self._advance()
        simple = {
            "n": "\n", "t": "\t", "r": "\r", "0": "\0", "\\": "\\",
            "'": "'", '"': '"', "a": "\a", "b": "\b", "f": "\f", "v": "\v",
            "?": "?",
        }
        if c in simple:
            return simple[c]
        if c == "x":
            digits = ""
            while not self._eof() and self._peek() in "0123456789abcdefABCDEF":
                digits += self._advance()
                if len(digits) >= 2:
                    break
            if not digits:
                raise LexError("Empty \\x escape", ref_line, ref_col)
            return chr(int(digits, 16))
        if c in "01234567":
            digits = c
            while not self._eof() and len(digits) < 3 and self._peek() in "01234567":
                digits += self._advance()
            return chr(int(digits, 8))
        return c

    def _scan_operator(self, start_line: int, start_col: int) -> Token:
        c1 = self._peek(0)
        c2 = self._peek(1)
        c3 = self._peek(2)

        three = (c1 + c2 + c3) if c1 and c2 and c3 else ""
        if three in _OP_3CHAR:
            self._advance(); self._advance(); self._advance()
            return Token(_OP_3CHAR[three], three, start_line, start_col, self.file)

        two = (c1 + c2) if c1 and c2 else ""
        if two in _OP_2CHAR:
            self._advance(); self._advance()
            return Token(_OP_2CHAR[two], two, start_line, start_col, self.file)

        self._advance()
        tok_id = _SINGLE_CHAR_TOK.get(c1)
        if tok_id is None:
            raise LexError(f"Unexpected operator char {c1!r}", start_line, start_col)
        return Token(tok_id, c1, start_line, start_col, self.file)

    def next_token(self) -> Token:
        self._skip_blanks()
        if self._eof():
            return Token(TokenId.EOF, None, self.line, self.col, self.file)

        start_line = self.line
        start_col = self.col_override if self.col_override is not None else self.col
        c = self._peek()
        cc = _CHAR_CLASS[ord(c)] if c else 0

        if cc & _CC_ALPHA:
            tok = self._scan_identifier(start_line, start_col)
            self.emitted_tokens += 1
            return tok
        if cc & _CC_DIGIT:
            tok = self._scan_number(start_line, start_col)
            self.emitted_tokens += 1
            return tok
        if c == ".":
            c2 = self._peek(1)
            if c2 and _CHAR_CLASS[ord(c2)] & _CC_DIGIT:
                tok = self._scan_number(start_line, start_col)
                self.emitted_tokens += 1
                return tok
            tok = self._scan_operator(start_line, start_col)
            self.emitted_tokens += 1
            return tok
        if c == "'":
            tok = self._scan_char(start_line, start_col)
            self.emitted_tokens += 1
            return tok
        if c == '"':
            tok = self._scan_string(start_line, start_col)
            self.emitted_tokens += 1
            return tok
        if cc & _CC_PUNCT:
            self._advance()
            tok_id = _SINGLE_CHAR_TOK.get(c)
            if tok_id is None:
                raise LexError(f"Unexpected punct {c!r}", start_line, start_col)
            tok = Token(tok_id, c, start_line, start_col, self.file)
            self.emitted_tokens += 1
            return tok
        if cc & _CC_OP:
            tok = self._scan_operator(start_line, start_col)
            self.emitted_tokens += 1
            return tok

        raise LexError(f"Unexpected character {c!r}", start_line, start_col)

    def __iter__(self) -> Iterator[Token]:
        while True:
            t = self.next_token()
            yield t
            if t.id == TokenId.EOF:
                return

def tokenize(source: str, file: Optional[str] = None) -> list[Token]:
    lex = Lexer(source, file)
    out: list[Token] = []
    for t in lex:
        if t.id == TokenId.EOF:
            break
        out.append(t)
    return out
