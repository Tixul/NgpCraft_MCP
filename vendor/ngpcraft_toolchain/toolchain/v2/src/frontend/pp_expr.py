from __future__ import annotations

from typing import Optional

from .macros import MacroTable, MacroKind

class PPExprError(Exception):
    pass

class _Tok:
    NUMBER = "num"
    IDENT = "id"
    OP = "op"
    LPAREN = "("
    RPAREN = ")"
    EOF = "eof"

_OPS = {
    "<<": "<<", ">>": ">>",
    "<=": "<=", ">=": ">=", "==": "==", "!=": "!=",
    "&&": "&&", "||": "||",
    "+": "+", "-": "-", "*": "*", "/": "/", "%": "%",
    "&": "&", "|": "|", "^": "^", "~": "~", "!": "!",
    "<": "<", ">": ">",
    "?": "?", ":": ":",
}

def _tokenize_pp_expr(text: str) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c.isspace():
            i += 1
            continue
        if c.isdigit():
            j = i
            if c == "0" and i + 1 < n and text[i + 1] in ("x", "X"):
                j += 2
                while j < n and (text[j].isdigit() or text[j].lower() in "abcdef"):
                    j += 1
                tokens.append((_Tok.NUMBER, text[i:j]))
                i = j
                continue
            while j < n and text[j].isdigit():
                j += 1
            while j < n and text[j] in "uUlL":
                j += 1
            tokens.append((_Tok.NUMBER, text[i:j]))
            i = j
            continue
        if c.isalpha() or c == "_":
            j = i
            while j < n and (text[j].isalnum() or text[j] == "_"):
                j += 1
            tokens.append((_Tok.IDENT, text[i:j]))
            i = j
            continue
        if c == "'":
            j = i + 1
            value = 0
            if j < n and text[j] == "\\":
                j += 1
                if j < n:
                    esc_map = {
                        "n": ord("\n"), "t": ord("\t"), "r": ord("\r"),
                        "0": 0, "\\": ord("\\"), "'": ord("'"), '"': ord('"'),
                    }
                    value = esc_map.get(text[j], ord(text[j]))
                    j += 1
            elif j < n:
                value = ord(text[j])
                j += 1
            if j < n and text[j] == "'":
                j += 1
            tokens.append((_Tok.NUMBER, str(value)))
            i = j
            continue
        if c == "(":
            tokens.append((_Tok.LPAREN, c))
            i += 1
            continue
        if c == ")":
            tokens.append((_Tok.RPAREN, c))
            i += 1
            continue
        if i + 1 < n and text[i:i + 2] in _OPS:
            tokens.append((_Tok.OP, text[i:i + 2]))
            i += 2
            continue
        if c in _OPS:
            tokens.append((_Tok.OP, c))
            i += 1
            continue
        raise PPExprError(f"Unexpected char {c!r} in #if expr at pos {i}")
    tokens.append((_Tok.EOF, ""))
    return tokens

class _Parser:
    def __init__(self, tokens: list[tuple[str, str]], macros: MacroTable) -> None:
        self.tokens = tokens
        self.pos = 0
        self.macros = macros

    def _peek(self) -> tuple[str, str]:
        return self.tokens[self.pos]

    def _advance(self) -> tuple[str, str]:
        t = self.tokens[self.pos]
        self.pos += 1
        return t

    def _expect_op(self, op: str) -> None:
        tt, raw = self._advance()
        if tt != _Tok.OP or raw != op:
            raise PPExprError(f"Expected {op!r}, got {raw!r}")

    def parse(self) -> int:
        v = self._parse_ternary()
        if self._peek()[0] != _Tok.EOF:
            raise PPExprError(f"Unexpected trailing token {self._peek()!r}")
        return v

    def _parse_ternary(self) -> int:
        cond = self._parse_logical_or()
        if self._peek() == (_Tok.OP, "?"):
            self._advance()
            then_v = self._parse_ternary()
            if self._peek() != (_Tok.OP, ":"):
                raise PPExprError("Expected ':' in ternary")
            self._advance()
            else_v = self._parse_ternary()
            return then_v if cond != 0 else else_v
        return cond

    def _parse_logical_or(self) -> int:
        v = self._parse_logical_and()
        while self._peek() == (_Tok.OP, "||"):
            self._advance()
            r = self._parse_logical_and()
            v = 1 if (v != 0 or r != 0) else 0
        return v

    def _parse_logical_and(self) -> int:
        v = self._parse_bitor()
        while self._peek() == (_Tok.OP, "&&"):
            self._advance()
            r = self._parse_bitor()
            v = 1 if (v != 0 and r != 0) else 0
        return v

    def _parse_bitor(self) -> int:
        v = self._parse_bitxor()
        while self._peek() == (_Tok.OP, "|"):
            self._advance()
            v |= self._parse_bitxor()
        return v

    def _parse_bitxor(self) -> int:
        v = self._parse_bitand()
        while self._peek() == (_Tok.OP, "^"):
            self._advance()
            v ^= self._parse_bitand()
        return v

    def _parse_bitand(self) -> int:
        v = self._parse_eq()
        while self._peek() == (_Tok.OP, "&"):
            self._advance()
            v &= self._parse_eq()
        return v

    def _parse_eq(self) -> int:
        v = self._parse_rel()
        while True:
            tt, raw = self._peek()
            if tt == _Tok.OP and raw in ("==", "!="):
                self._advance()
                r = self._parse_rel()
                if raw == "==":
                    v = 1 if v == r else 0
                else:
                    v = 1 if v != r else 0
            else:
                break
        return v

    def _parse_rel(self) -> int:
        v = self._parse_shift()
        while True:
            tt, raw = self._peek()
            if tt == _Tok.OP and raw in ("<", "<=", ">", ">="):
                self._advance()
                r = self._parse_shift()
                if raw == "<":
                    v = 1 if v < r else 0
                elif raw == "<=":
                    v = 1 if v <= r else 0
                elif raw == ">":
                    v = 1 if v > r else 0
                else:
                    v = 1 if v >= r else 0
            else:
                break
        return v

    def _parse_shift(self) -> int:
        v = self._parse_add()
        while True:
            tt, raw = self._peek()
            if tt == _Tok.OP and raw in ("<<", ">>"):
                self._advance()
                r = self._parse_add()
                if raw == "<<":
                    v = (v << r) & 0xffffffff
                    if v & 0x80000000:
                        v -= 0x100000000
                else:
                    v = v >> r
            else:
                break
        return v

    def _parse_add(self) -> int:
        v = self._parse_mul()
        while True:
            tt, raw = self._peek()
            if tt == _Tok.OP and raw in ("+", "-"):
                self._advance()
                r = self._parse_mul()
                v = v + r if raw == "+" else v - r
            else:
                break
        return v

    def _parse_mul(self) -> int:
        v = self._parse_unary()
        while True:
            tt, raw = self._peek()
            if tt == _Tok.OP and raw in ("*", "/", "%"):
                self._advance()
                r = self._parse_unary()
                if raw == "*":
                    v = v * r
                elif raw == "/":
                    if r == 0:
                        raise PPExprError("Division by zero in #if")
                    v = int(v / r) if (v < 0) ^ (r < 0) else v // r
                else:
                    if r == 0:
                        raise PPExprError("Modulo by zero in #if")
                    v = v - int(v / r) * r if (v < 0) ^ (r < 0) else v % r
            else:
                break
        return v

    def _parse_unary(self) -> int:
        tt, raw = self._peek()
        if tt == _Tok.OP and raw in ("+", "-", "!", "~"):
            self._advance()
            v = self._parse_unary()
            if raw == "+":
                return v
            if raw == "-":
                return -v
            if raw == "!":
                return 1 if v == 0 else 0
            return (~v) & 0xffffffff
        return self._parse_primary()

    def _parse_primary(self) -> int:
        tt, raw = self._advance()
        if tt == _Tok.NUMBER:
            stripped = raw.rstrip("uUlL")
            if stripped.startswith("0x") or stripped.startswith("0X"):
                return int(stripped, 16)
            if stripped.startswith("0") and len(stripped) > 1:
                return int(stripped, 8)
            return int(stripped) if stripped else 0
        if tt == _Tok.LPAREN:
            v = self._parse_ternary()
            if self._peek()[0] != _Tok.RPAREN:
                raise PPExprError("Expected ')'")
            self._advance()
            return v
        if tt == _Tok.IDENT:
            name = raw
            if name == "defined":
                next_tt, next_raw = self._peek()
                if next_tt == _Tok.LPAREN:
                    self._advance()
                    nt, nm = self._advance()
                    if nt != _Tok.IDENT:
                        raise PPExprError("`defined` expects an identifier")
                    if self._peek()[0] != _Tok.RPAREN:
                        raise PPExprError("Expected ')' after defined(name")
                    self._advance()
                    return 1 if self.macros.is_defined(nm) else 0
                if next_tt == _Tok.IDENT:
                    nt, nm = self._advance()
                    return 1 if self.macros.is_defined(nm) else 0
                raise PPExprError("`defined` expects an identifier")
            macro = self.macros.lookup(name)
            if macro is None:
                return 0
            if macro.is_function_like:
                return 0
            return eval_pp_expr(macro.body, self.macros)
        raise PPExprError(f"Unexpected token {raw!r}")

def eval_pp_expr(text: str, macros: MacroTable) -> int:
    tokens = _tokenize_pp_expr(text)
    if len(tokens) == 1 and tokens[0][0] == _Tok.EOF:
        return 0
    parser = _Parser(tokens, macros)
    return parser.parse()
