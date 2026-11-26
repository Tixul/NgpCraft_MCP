from __future__ import annotations

import copy
import os
import sys
from typing import Optional, Union

if not os.environ.get("V2_NO_RECURSION_LARGE") and sys.getrecursionlimit() < 20000:
    sys.setrecursionlimit(20000)

from .ast_nodes import (
    ArrayIndex, ArrayType, Assignment, BinaryOp, Break, Call, Case, Cast,
    CharLiteral, Comma, Compound, Conditional, Continue, Decl, Default,
    AsmStmt, DoWhile, EmptyStmt, EnumType, Enumerator, Expr, ExprStmt, FieldDecl,
    FloatLiteral, For, FunctionDecl, FunctionType, Goto, Identifier, If,
    InitList, IntLiteral, IntType, Label, MemberAccess, ParamDecl, PtrType, Return,
    Sizeof, Stmt, StringLiteral, StructDecl, StructType, Switch,
    TranslationUnit, Type, TypedefDecl, TypedefRef, UnaryOp, UnionType,
    VarDecl, VoidType, While, FloatType,
    CHAR, UCHAR, SHORT, USHORT, INT, UINT, LONG, ULONG, VOID,
)
from .lexer import Lexer
from .tokens import Token, TokenId

class ParseError(Exception):
    def __init__(self, msg: str, line: int, col: int) -> None:
        super().__init__(f"{line}:{col}: {msg}")
        self.line = line
        self.col = col

_TS_VOID = 0x001
_TS_CHAR = 0x002
_TS_SHORT = 0x004
_TS_INT = 0x008
_TS_LONG = 0x010
_TS_FLOAT = 0x020
_TS_DOUBLE = 0x040
_TS_SIGNED = 0x080
_TS_UNSIGNED = 0x100

class Parser:

    def __init__(self, source: str, file: str = "<input>") -> None:
        self.lex = Lexer(source, file)
        self.tokens: list[Token] = []
        self.pos = 0
        self.file = file
        self.typedef_names: set[str] = set()
        while True:
            t = self.lex.next_token()
            self.tokens.append(t)
            if t.id == TokenId.EOF:
                break

    def _peek(self, offset: int = 0) -> Token:
        idx = min(self.pos + offset, len(self.tokens) - 1)
        return self.tokens[idx]

    def _advance(self) -> Token:
        t = self.tokens[self.pos]
        if self.pos < len(self.tokens) - 1:
            self.pos += 1
        return t

    def _check(self, *ids: TokenId) -> bool:
        return self._peek().id in ids

    def _match(self, *ids: TokenId) -> Optional[Token]:
        if self._check(*ids):
            return self._advance()
        return None

    def _expect(self, id: TokenId, what: str = "") -> Token:
        if self._peek().id == id:
            return self._advance()
        t = self._peek()
        raise ParseError(
            f"Expected {what or id.name}, got {t.id.name}({t.value!r})",
            t.line, t.col,
        )

    def _error(self, msg: str) -> ParseError:
        t = self._peek()
        return ParseError(msg, t.line, t.col)

    def _tok_file(self, tok: Token) -> str:
        return tok.file or self.file

    def parse(self) -> TranslationUnit:
        tu = TranslationUnit(file=self.file)
        tu.line_events = list(self.lex.line_events)
        while not self._check(TokenId.EOF):
            decl = self._parse_external_declaration()
            if isinstance(decl, list):
                tu.decls.extend(decl)
            elif decl is not None:
                tu.decls.append(decl)
        return tu

    def _parse_external_declaration(self) -> Union[Decl, list[Decl], None]:
        while self._match(TokenId.PUNCT_SEMI) is not None:
            pass
        if self._check(TokenId.EOF):
            return None

        start_pos = self.pos
        start_tok = self._peek()
        specs = self._parse_declaration_specifiers()
        if specs is None and self._peek().id == TokenId.IDENTIFIER \
                and self._peek(1).id == TokenId.PUNCT_LPAREN:
            specs = {"base_type": IntType(nbytes=2, signed=True, kind="int")}
        if specs is None:
            raise self._error("expected declaration")

        if self._match(TokenId.PUNCT_SEMI) is not None:
            return StructDecl(
                name=specs.get("tag", ""),
                line=start_tok.line, col=start_tok.col,
                file=self._tok_file(start_tok),
                token_index=start_pos,
                type=specs["base_type"],
            )

        decl_info = self._parse_declarator(specs["base_type"])
        name, declared_type = decl_info

        is_typedef = specs.get("storage") == "typedef"

        if isinstance(declared_type, FunctionType) and declared_type.params                 and all(p.storage == "__kr__" for p in declared_type.params)                 and not self._check(TokenId.PUNCT_LBRACE, TokenId.PUNCT_SEMI):
            _par_nom = {p.name: p for p in declared_type.params}
            while not self._check(TokenId.PUNCT_LBRACE):
                _d = self._parse_local_declaration()
                for _x in (_d if isinstance(_d, list) else [_d]):
                    if getattr(_x, "name", None) in _par_nom:
                        _par_nom[_x.name].type = _x.type
        if isinstance(declared_type, FunctionType):
            for _p in declared_type.params:
                if _p.storage == "__kr__":
                    _p.storage = None
        if isinstance(declared_type, FunctionType) and self._check(TokenId.PUNCT_LBRACE):
            body = self._parse_compound_statement()
            return FunctionDecl(
                name=name,
                line=start_tok.line, col=start_tok.col,
                file=self._tok_file(start_tok),
                token_index=self.pos,
                type=declared_type,
                storage=specs.get("storage"),
                attributes=specs.get("attributes", []),
                body=body,
            )

        decls: list[Decl] = []
        decls.append(self._build_decl_from_info(
            name, declared_type, specs, is_typedef, start_tok))
        while self._match(TokenId.PUNCT_COMMA) is not None:
            n2, t2 = self._parse_declarator(specs["base_type"])
            decls.append(self._build_decl_from_info(
                n2, t2, specs, is_typedef, self._peek()))
        self._expect(TokenId.PUNCT_SEMI, ";")
        return decls

    def _build_decl_from_info(
        self,
        name: str,
        declared_type: Type,
        specs: dict,
        is_typedef: bool,
        start_tok: Token,
    ) -> Decl:
        init = None
        if self._match(TokenId.OP_ASSIGN) is not None:
            init = self._parse_initializer()

        if is_typedef:
            self.typedef_names.add(name)
            return TypedefDecl(
                name=name,
                line=start_tok.line, col=start_tok.col,
                file=self._tok_file(start_tok),
                token_index=self.pos,
                type=declared_type,
                attributes=specs.get("attributes", []),
            )

        if isinstance(declared_type, FunctionType) \
                and not getattr(declared_type, "_est_pointeur", False):
            return FunctionDecl(
                name=name,
                line=start_tok.line, col=start_tok.col,
                file=self._tok_file(start_tok),
                token_index=self.pos,
                type=declared_type,
                storage=specs.get("storage"),
                attributes=specs.get("attributes", []),
                body=None,
            )

        return VarDecl(
            name=name,
            line=start_tok.line, col=start_tok.col,
            file=self._tok_file(start_tok),
            token_index=self.pos,
            type=declared_type,
            storage=specs.get("storage"),
            init=init,
        )

    def _parse_initializer(self) -> Expr:
        if self._peek().id == TokenId.PUNCT_LBRACE:
            return self._parse_initializer_list()
        return self._parse_assignment_expr()

    def _parse_initializer_list(self) -> InitList:
        start = self._expect(TokenId.PUNCT_LBRACE, "{")
        values: list[Expr] = []
        if self._peek().id != TokenId.PUNCT_RBRACE:
            while True:
                values.append(self._parse_initializer())
                if self._match(TokenId.PUNCT_COMMA) is None:
                    break
                if self._peek().id == TokenId.PUNCT_RBRACE:
                    break
        self._expect(TokenId.PUNCT_RBRACE, "}")
        return InitList(line=start.line, col=start.col, values=values)

    def _parse_declaration_specifiers(self) -> Optional[dict]:
        ts_bits = 0
        storage: Optional[str] = None
        qualifiers: set = set()
        attributes: list[str] = []
        base_complex: Optional[Type] = None

        seen_any = False

        while True:
            t = self._peek()
            if t.id == TokenId.TYPE_SPEC:
                ts_bits |= t.value
                self._advance()
                seen_any = True
                continue
            if t.id == TokenId.STORAGE_CLASS:
                storage = self._storage_name(t.value)
                self._advance()
                seen_any = True
                continue
            if t.id == TokenId.QUALIFIER:
                qualifiers.add("const" if t.value == 1 else "volatile")
                self._advance()
                seen_any = True
                continue
            if t.id == TokenId.CC_ATTR:
                attributes.append(self._cc_attr_name(t.value))
                self._advance()
                seen_any = True
                continue
            if t.id == TokenId.MEM_MODEL:
                attributes.append(self._mem_model_name(t.value))
                self._advance()
                seen_any = True
                continue
            if t.id == TokenId.TAG_STRUCT_UNION:
                base_complex = self._parse_struct_or_union(t.value == 1)
                seen_any = True
                continue
            if t.id == TokenId.TAG_ENUM:
                base_complex = self._parse_enum()
                seen_any = True
                continue
            if (t.id == TokenId.IDENTIFIER
                    and t.value in self.typedef_names
                    and base_complex is None
                    and ts_bits == 0):
                base_complex = TypedefRef(name=t.value)
                self._advance()
                seen_any = True
                continue
            break

        if not seen_any:
            return None

        if base_complex is not None:
            base_type = base_complex
            if qualifiers:
                base_type.qualifiers = frozenset(qualifiers)
        else:
            base_type = self._bits_to_int_type(ts_bits, qualifiers)

        return {
            "base_type": base_type,
            "storage": storage,
            "qualifiers": qualifiers,
            "attributes": attributes,
            "tag": getattr(base_complex, "tag", "") or "",
        }

    @staticmethod
    def _storage_name(value: int) -> str:
        names = {1: "typedef", 2: "extern", 4: "static", 8: "auto",
                 16: "register", 32: "__inline"}
        return names.get(value, "?")

    @staticmethod
    def _cc_attr_name(value: int) -> str:
        names = {1: "__adecl", 2: "__cdecl", 4: "__interrupt"}
        return names.get(value, "__attr?")

    @staticmethod
    def _mem_model_name(value: int) -> str:
        names = {1: "__tiny", 2: "__near", 3: "__far", 4: "__compact",
                 8: "__local", 0xd: "__pic", 0xe: "__pid"}
        return names.get(value, "__mem?")

    def _bits_to_int_type(self, bits: int, qualifiers: set) -> Type:
        if bits == 0:
            t = IntType(nbytes=2, signed=True, kind="int")
        elif bits & _TS_VOID:
            t = VoidType()
        elif bits & _TS_FLOAT:
            t = FloatType(nbytes=4)
        elif bits & _TS_DOUBLE:
            t = FloatType(nbytes=8)
        elif bits & _TS_CHAR:
            t = IntType(nbytes=1, signed=not bool(bits & _TS_UNSIGNED), kind="char")
        elif bits & _TS_LONG:
            t = IntType(nbytes=4, signed=not bool(bits & _TS_UNSIGNED), kind="long")
        elif bits & _TS_SHORT:
            t = IntType(nbytes=2, signed=not bool(bits & _TS_UNSIGNED), kind="short")
        elif bits & _TS_INT:
            t = IntType(nbytes=2, signed=not bool(bits & _TS_UNSIGNED), kind="int")
        elif bits & _TS_UNSIGNED:
            t = IntType(nbytes=2, signed=False, kind="int")
        elif bits & _TS_SIGNED:
            t = IntType(nbytes=2, signed=True, kind="int")
        else:
            t = IntType(nbytes=2, signed=True, kind="int")
        if qualifiers:
            t.qualifiers = frozenset(qualifiers)
        return t

    def _parse_struct_or_union(self, is_struct: bool) -> Type:
        self._advance()
        tag: Optional[str] = None
        if self._peek().id == TokenId.IDENTIFIER:
            tag = self._advance().value

        fields: Optional[list[FieldDecl]] = None
        if self._match(TokenId.PUNCT_LBRACE) is not None:
            fields = []
            while not self._check(TokenId.PUNCT_RBRACE, TokenId.EOF):
                specs = self._parse_declaration_specifiers()
                if specs is None:
                    raise self._error("expected struct field")
                while True:
                    fname, ftype = self._parse_declarator(specs["base_type"])
                    bitwidth = None
                    if self._match(TokenId.PUNCT_COLON) is not None:
                        bitwidth = self._parse_constant_expr()
                    fields.append(FieldDecl(name=fname, type=ftype, bitwidth=bitwidth))
                    if not self._match(TokenId.PUNCT_COMMA):
                        break
                self._expect(TokenId.PUNCT_SEMI, ";")
            self._expect(TokenId.PUNCT_RBRACE, "}")

        return StructType(tag=tag, fields=fields) if is_struct \
            else UnionType(tag=tag, fields=fields)

    def _parse_enum(self) -> EnumType:
        self._advance()
        tag: Optional[str] = None
        if self._peek().id == TokenId.IDENTIFIER:
            tag = self._advance().value

        enumerators: Optional[list[Enumerator]] = None
        if self._match(TokenId.PUNCT_LBRACE) is not None:
            enumerators = []
            while not self._check(TokenId.PUNCT_RBRACE, TokenId.EOF):
                name = self._expect(TokenId.IDENTIFIER, "enum constant").value
                value = None
                if self._match(TokenId.OP_ASSIGN) is not None:
                    value = self._parse_constant_expr()
                enumerators.append(Enumerator(name=name, value=value))
                if not self._match(TokenId.PUNCT_COMMA):
                    break
            self._expect(TokenId.PUNCT_RBRACE, "}")
        return EnumType(tag=tag, enumerators=enumerators)

    def _parse_declarator(self, base_type: Type) -> tuple[str, Type]:
        lead: set = set()
        if not os.environ.get("V2_NO_MODELE_AVANT_ETOILE"):
            while self._peek().id == TokenId.MEM_MODEL:
                lead.add(self._mem_model_name(self._peek().value))
                self._advance()
        while self._match(TokenId.OP_STAR) is not None:
            quals: set = set(lead)
            lead = set()
            while True:
                t = self._peek()
                if t.id == TokenId.QUALIFIER:
                    quals.add("const" if t.value == 1 else "volatile")
                    self._advance()
                elif t.id == TokenId.MEM_MODEL:
                    quals.add(self._mem_model_name(t.value))
                    self._advance()
                else:
                    break
            ptr = PtrType(
                target=base_type,
                far="__far" in quals,
                near="__near" in quals,
            )
            if quals & {"const", "volatile"}:
                ptr.qualifiers = frozenset(quals & {"const", "volatile"})
            base_type = ptr

        return self._parse_direct_declarator(base_type)

    def _parse_direct_declarator(self, base_type: Type) -> tuple[str, Type]:
        name: str = ""
        inner_holder: Optional[tuple[str, callable]] = None
        if self._match(TokenId.PUNCT_LPAREN) is not None:
            base_original = base_type
            inner_name, inner_type = self._parse_declarator(base_type)
            self._expect(TokenId.PUNCT_RPAREN, ")")
            name = inner_name
            if self._check(TokenId.PUNCT_LBRACKET):
                _depth, _t = 0, inner_type
                while isinstance(_t, PtrType) and not _t.qualifiers:
                    _depth += 1
                    _t = _t.target
                if _depth > 0 and _t is base_original:
                    _, suffixed = self._parse_declarator_suffix(
                        "", base_original)
                    for _ in range(_depth):
                        suffixed = PtrType(target=suffixed)
                    return name, suffixed
                if not os.environ.get("V2_NO_DECL_PAREN_GENERAL"):
                    _chaine, _t = [], inner_type
                    while isinstance(_t, (PtrType, ArrayType)) \
                            and _t is not base_original:
                        _chaine.append(_t)
                        _t = _t.target if isinstance(_t, PtrType) \
                            else _t.element
                    if _chaine and _t is base_original:
                        _, suffixed = self._parse_declarator_suffix(
                            "", base_original)
                        for _n in reversed(_chaine):
                            _c = copy.copy(_n)
                            if isinstance(_c, PtrType):
                                _c.target = suffixed
                            else:
                                _c.element = suffixed
                            suffixed = _c
                        return name, suffixed
            if self._check(TokenId.PUNCT_LPAREN):
                _dims, _t = [], inner_type
                while isinstance(_t, ArrayType):
                    _dims.append(_t.size)
                    _t = _t.element
                if isinstance(_t, PtrType):
                    _, _fn = self._parse_declarator_suffix("", _t)
                    if isinstance(_fn, FunctionType):
                        _fn._est_pointeur = True
                        for _size in reversed(_dims):
                            _fn = ArrayType(element=_fn, size=_size)
                        return name, _fn
            base_type = inner_type
            return self._parse_declarator_suffix(name, base_type)
        if self._peek().id == TokenId.IDENTIFIER:
            name = self._advance().value
        elif self._peek().id in (TokenId.PUNCT_RPAREN, TokenId.PUNCT_COMMA,
                                  TokenId.PUNCT_SEMI, TokenId.PUNCT_LBRACKET,
                                  TokenId.PUNCT_RBRACKET):
            name = ""
        return self._parse_declarator_suffix(name, base_type)

    def _parse_declarator_suffix(self, name: str, base_type: Type) -> tuple[str, Type]:
        while True:
            if self._check(TokenId.PUNCT_LBRACKET):
                dims: list = []
                while self._match(TokenId.PUNCT_LBRACKET) is not None:
                    size = None
                    if not self._check(TokenId.PUNCT_RBRACKET):
                        size = self._parse_constant_expr()
                    self._expect(TokenId.PUNCT_RBRACKET, "]")
                    dims.append(size)
                for size in reversed(dims):
                    base_type = ArrayType(element=base_type, size=size)
                continue
            if self._match(TokenId.PUNCT_LPAREN) is not None:
                params, varargs = self._parse_param_list()
                self._expect(TokenId.PUNCT_RPAREN, ")")
                base_type = FunctionType(
                    return_type=base_type,
                    params=params,
                    varargs=varargs,
                )
                continue
            break
        return name, base_type

    def _parse_param_list(self) -> tuple[list[ParamDecl], bool]:
        params: list[ParamDecl] = []
        varargs = False
        if self._check(TokenId.PUNCT_RPAREN):
            return [], False
        if (self._peek().id == TokenId.TYPE_SPEC and self._peek().value == _TS_VOID
                and self._peek(1).id == TokenId.PUNCT_RPAREN):
            self._advance()
            return [], False

        while True:
            if self._match(TokenId.OP_ELLIPSIS) is not None:
                varargs = True
                break
            specs = self._parse_declaration_specifiers()
            if specs is None and self._peek().id == TokenId.IDENTIFIER                     and self._peek(1).id in (TokenId.PUNCT_COMMA, TokenId.PUNCT_RPAREN):
                tok = self._advance()
                params.append(ParamDecl(name=tok.value, type=IntType(
                    nbytes=2, signed=True, kind="int"), storage="__kr__"))
                if not self._match(TokenId.PUNCT_COMMA):
                    break
                continue
            if specs is None:
                raise self._error("expected parameter type")
            pname, ptype = self._parse_declarator(specs["base_type"])
            params.append(ParamDecl(name=pname, type=ptype,
                                    storage=specs.get("storage")))
            if not self._match(TokenId.PUNCT_COMMA):
                break
        return params, varargs

    def _parse_compound_statement(self) -> Compound:
        start = self._expect(TokenId.PUNCT_LBRACE, "{")
        decls: list[Decl] = []
        stmts: list[Stmt] = []
        while self._can_start_declaration():
            d = self._parse_local_declaration()
            if isinstance(d, list):
                decls.extend(d)
            else:
                decls.append(d)
        while not self._check(TokenId.PUNCT_RBRACE, TokenId.EOF):
            stmts.append(self._parse_statement())
        end = self._expect(TokenId.PUNCT_RBRACE, "}")
        return Compound(line=start.line, col=start.col,
                        end_line=end.line, end_col=end.col,
                        decls=decls, stmts=stmts)

    def _can_start_declaration(self) -> bool:
        t = self._peek()
        if t.id in (TokenId.TYPE_SPEC, TokenId.STORAGE_CLASS, TokenId.QUALIFIER,
                    TokenId.CC_ATTR, TokenId.MEM_MODEL,
                    TokenId.TAG_STRUCT_UNION, TokenId.TAG_ENUM):
            return True
        if t.id == TokenId.IDENTIFIER and t.value in self.typedef_names:
            return True
        return False

    def _parse_local_declaration(self) -> Union[Decl, list[Decl]]:
        start_tok = self._peek()
        specs = self._parse_declaration_specifiers()
        if self._match(TokenId.PUNCT_SEMI) is not None:
            return StructDecl(name=specs.get("tag", ""), type=specs["base_type"],
                              line=start_tok.line, col=start_tok.col)
        is_typedef = specs.get("storage") == "typedef"
        decls = []
        while True:
            name, decl_type = self._parse_declarator(specs["base_type"])
            decls.append(self._build_decl_from_info(name, decl_type, specs,
                                                     is_typedef, start_tok))
            if not self._match(TokenId.PUNCT_COMMA):
                break
        self._expect(TokenId.PUNCT_SEMI, ";")
        return decls

    def _parse_statement(self) -> Stmt:
        t = self._peek()
        if t.id == TokenId.IDENTIFIER and self._peek(1).id == TokenId.PUNCT_COLON:
            name = self._advance().value
            self._advance()
            body = self._parse_statement()
            return Label(line=t.line, col=t.col, name=name, body=body)
        if t.id == TokenId.CASE:
            self._advance()
            value = self._parse_constant_expr()
            self._expect(TokenId.PUNCT_COLON, ":")
            body = self._parse_statement()
            return Case(line=t.line, col=t.col, value=value, body=body)
        if t.id == TokenId.DEFAULT:
            self._advance()
            self._expect(TokenId.PUNCT_COLON, ":")
            body = self._parse_statement()
            return Default(line=t.line, col=t.col, body=body)
        if t.id == TokenId.PUNCT_LBRACE:
            return self._parse_compound_statement()
        if t.id == TokenId.PUNCT_SEMI:
            self._advance()
            return EmptyStmt(line=t.line, col=t.col)
        if t.id == TokenId.IF:
            return self._parse_if()
        if t.id == TokenId.WHILE:
            return self._parse_while()
        if t.id == TokenId.DO:
            return self._parse_do_while()
        if t.id == TokenId.FOR:
            return self._parse_for()
        if t.id == TokenId.SWITCH:
            return self._parse_switch()
        if t.id == TokenId.BREAK:
            self._advance()
            self._expect(TokenId.PUNCT_SEMI, ";")
            return Break(line=t.line, col=t.col)
        if t.id == TokenId.CONTINUE:
            self._advance()
            self._expect(TokenId.PUNCT_SEMI, ";")
            return Continue(line=t.line, col=t.col)
        if t.id == TokenId.RETURN:
            self._advance()
            expr = None
            if not self._check(TokenId.PUNCT_SEMI):
                expr = self._parse_expression()
            semi = self._expect(TokenId.PUNCT_SEMI, ";")
            col = semi.col if expr is None else t.col
            return Return(line=t.line, col=col, expr=expr)
        if t.id == TokenId.GOTO:
            self._advance()
            name = self._expect(TokenId.IDENTIFIER, "label").value
            self._expect(TokenId.PUNCT_SEMI, ";")
            return Goto(line=t.line, col=t.col, label=name)
        if t.id == TokenId.ASM_BLOCK:
            self._advance()
            self._expect(TokenId.PUNCT_LPAREN, "(")
            value = ""
            while self._check(TokenId.STRING_LITERAL):
                value += self._advance().value
            self._expect(TokenId.PUNCT_RPAREN, ")")
            self._expect(TokenId.PUNCT_SEMI, ";")
            return AsmStmt(line=t.line, col=t.col, text=value)
        expr = self._parse_expression()
        self._expect(TokenId.PUNCT_SEMI, ";")
        return ExprStmt(line=t.line, col=t.col, expr=expr)

    def _parse_if(self) -> If:
        t = self._advance()
        self._expect(TokenId.PUNCT_LPAREN, "(")
        cond = self._parse_expression()
        self._expect(TokenId.PUNCT_RPAREN, ")")
        then_body = self._parse_statement()
        else_body = None
        if self._match(TokenId.ELSE) is not None:
            else_body = self._parse_statement()
        return If(line=t.line, col=t.col, cond=cond,
                  then_body=then_body, else_body=else_body)

    def _parse_while(self) -> While:
        t = self._advance()
        self._expect(TokenId.PUNCT_LPAREN, "(")
        cond = self._parse_expression()
        self._expect(TokenId.PUNCT_RPAREN, ")")
        body = self._parse_statement()
        return While(line=t.line, col=t.col, cond=cond, body=body)

    def _parse_do_while(self) -> DoWhile:
        t = self._advance()
        body = self._parse_statement()
        self._expect(TokenId.WHILE, "while")
        self._expect(TokenId.PUNCT_LPAREN, "(")
        cond = self._parse_expression()
        self._expect(TokenId.PUNCT_RPAREN, ")")
        self._expect(TokenId.PUNCT_SEMI, ";")
        return DoWhile(line=t.line, col=t.col, body=body, cond=cond)

    def _parse_for(self) -> For:
        t = self._advance()
        self._expect(TokenId.PUNCT_LPAREN, "(")
        init: Optional[Union[Expr, Decl]] = None
        if not self._check(TokenId.PUNCT_SEMI):
            if self._can_start_declaration():
                init_decls = self._parse_local_declaration()
                init = init_decls if isinstance(init_decls, list) else [init_decls]
            else:
                init = self._parse_expression()
                self._expect(TokenId.PUNCT_SEMI, ";")
        else:
            self._advance()
        cond = None
        if not self._check(TokenId.PUNCT_SEMI):
            cond = self._parse_expression()
        self._expect(TokenId.PUNCT_SEMI, ";")
        step = None
        if not self._check(TokenId.PUNCT_RPAREN):
            step = self._parse_expression()
        self._expect(TokenId.PUNCT_RPAREN, ")")
        body = self._parse_statement()
        return For(line=t.line, col=t.col, init=init, cond=cond, step=step, body=body)

    def _parse_switch(self) -> Switch:
        t = self._advance()
        self._expect(TokenId.PUNCT_LPAREN, "(")
        expr = self._parse_expression()
        self._expect(TokenId.PUNCT_RPAREN, ")")
        body = self._parse_statement()
        return Switch(line=t.line, col=t.col, expr=expr, body=body)

    def _parse_expression(self) -> Expr:
        e = self._parse_assignment_expr()
        if not self._check(TokenId.PUNCT_COMMA):
            return e
        exprs = [e]
        while self._match(TokenId.PUNCT_COMMA) is not None:
            exprs.append(self._parse_assignment_expr())
        return Comma(line=e.line, col=e.col, exprs=exprs)

    def _parse_assignment_expr(self) -> Expr:
        left = self._parse_conditional_expr()
        t = self._peek()
        if t.id == TokenId.OP_ASSIGN:
            self._advance()
            right = self._parse_assignment_expr()
            return Assignment(line=t.line, col=t.col, op="=", target=left, value=right)
        compound_ops = {
            TokenId.OP_ASSIGN_ADD: "+=",
            TokenId.OP_ASSIGN_SUB: "-=",
            TokenId.OP_ASSIGN_MUL: "*=",
            TokenId.OP_ASSIGN_DIV: "/=",
            TokenId.OP_ASSIGN_MOD: "%=",
            TokenId.OP_ASSIGN_AND: "&=",
            TokenId.OP_ASSIGN_OR: "|=",
            TokenId.OP_ASSIGN_XOR: "^=",
            TokenId.OP_ASSIGN_LSHIFT: "<<=",
            TokenId.OP_ASSIGN_RSHIFT: ">>=",
        }
        if t.id in compound_ops:
            self._advance()
            right = self._parse_assignment_expr()
            return Assignment(line=t.line, col=t.col, op=compound_ops[t.id],
                              target=left, value=right)
        return left

    def _parse_conditional_expr(self) -> Expr:
        c = self._parse_logical_or()
        if self._peek().id == TokenId.PUNCT_QUESTION:
            t = self._advance()
            then_v = self._parse_expression()
            self._expect(TokenId.PUNCT_COLON, ":")
            else_v = self._parse_conditional_expr()
            return Conditional(line=t.line, col=t.col,
                               cond=c, then_val=then_v, else_val=else_v)
        return c

    def _parse_constant_expr(self) -> Expr:
        return self._parse_conditional_expr()

    def _binop_loop(self, sub_parse, *op_ids: TokenId) -> Expr:
        left = sub_parse()
        while self._peek().id in op_ids:
            t = self._advance()
            right = sub_parse()
            left = BinaryOp(line=t.line, col=t.col,
                            op=str(t.value), left=left, right=right)
        return left

    def _parse_logical_or(self) -> Expr:
        return self._binop_loop(self._parse_logical_and, TokenId.OP_LOR)

    def _parse_logical_and(self) -> Expr:
        return self._binop_loop(self._parse_bitor, TokenId.OP_LAND)

    def _parse_bitor(self) -> Expr:
        return self._binop_loop(self._parse_bitxor, TokenId.OP_PIPE)

    def _parse_bitxor(self) -> Expr:
        return self._binop_loop(self._parse_bitand, TokenId.OP_CARET)

    def _parse_bitand(self) -> Expr:
        return self._binop_loop(self._parse_equality, TokenId.OP_AMP)

    def _parse_equality(self) -> Expr:
        return self._binop_loop(self._parse_relational, TokenId.OP_EQ, TokenId.OP_NE)

    def _parse_relational(self) -> Expr:
        return self._binop_loop(self._parse_shift,
                                TokenId.OP_LT, TokenId.OP_GT,
                                TokenId.OP_LE, TokenId.OP_GE)

    def _parse_shift(self) -> Expr:
        return self._binop_loop(self._parse_add,
                                TokenId.OP_LSHIFT, TokenId.OP_RSHIFT)

    def _parse_add(self) -> Expr:
        return self._binop_loop(self._parse_mul, TokenId.OP_PLUS, TokenId.OP_MINUS)

    def _parse_mul(self) -> Expr:
        return self._binop_loop(self._parse_cast,
                                TokenId.OP_STAR, TokenId.OP_SLASH, TokenId.OP_PERCENT)

    def _parse_cast(self) -> Expr:
        if self._check(TokenId.PUNCT_LPAREN):
            saved = self.pos
            self._advance()
            if (self._peek().id in (TokenId.TYPE_SPEC, TokenId.QUALIFIER,
                                     TokenId.TAG_STRUCT_UNION, TokenId.TAG_ENUM,
                                     TokenId.MEM_MODEL)
                    or (self._peek().id == TokenId.IDENTIFIER
                        and self._peek().value in self.typedef_names)):
                specs = self._parse_declaration_specifiers()
                _, target_type = self._parse_declarator(specs["base_type"])
                if not self._match(TokenId.PUNCT_RPAREN):
                    raise self._error("expected ')' after type cast")
                operand = self._parse_cast()
                return Cast(line=self.tokens[saved].line, col=self.tokens[saved].col,
                            target_type=target_type, operand=operand)
            self.pos = saved
        return self._parse_unary()

    def _parse_unary(self) -> Expr:
        t = self._peek()
        unary_ops = {
            TokenId.OP_PLUS: "+", TokenId.OP_MINUS: "-",
            TokenId.OP_BANG: "!", TokenId.OP_TILDE: "~",
            TokenId.OP_STAR: "*", TokenId.OP_AMP: "&",
        }
        if t.id in unary_ops:
            self._advance()
            operand = self._parse_cast()
            return UnaryOp(line=t.line, col=t.col, op=unary_ops[t.id], operand=operand)
        if t.id == TokenId.OP_INC or t.id == TokenId.OP_DEC:
            self._advance()
            operand = self._parse_unary()
            op = "++" if t.id == TokenId.OP_INC else "--"
            return UnaryOp(line=t.line, col=t.col, op=op, operand=operand, postfix=False)
        if t.id == TokenId.SIZEOF:
            self._advance()
            if self._match(TokenId.PUNCT_LPAREN) is not None:
                if self._peek().id in (TokenId.TYPE_SPEC, TokenId.QUALIFIER,
                                        TokenId.TAG_STRUCT_UNION, TokenId.TAG_ENUM):
                    specs = self._parse_declaration_specifiers()
                    _, target_type = self._parse_declarator(specs["base_type"])
                    self._expect(TokenId.PUNCT_RPAREN, ")")
                    return Sizeof(line=t.line, col=t.col, arg=target_type)
                if (self._peek().id == TokenId.IDENTIFIER
                        and self._peek().value in self.typedef_names):
                    specs = self._parse_declaration_specifiers()
                    _, target_type = self._parse_declarator(specs["base_type"])
                    self._expect(TokenId.PUNCT_RPAREN, ")")
                    return Sizeof(line=t.line, col=t.col, arg=target_type)
                expr = self._parse_expression()
                self._expect(TokenId.PUNCT_RPAREN, ")")
                return Sizeof(line=t.line, col=t.col, arg=expr)
            expr = self._parse_unary()
            return Sizeof(line=t.line, col=t.col, arg=expr)
        return self._parse_postfix()

    def _parse_postfix(self) -> Expr:
        e = self._parse_primary()
        while True:
            t = self._peek()
            if t.id == TokenId.PUNCT_LBRACKET:
                self._advance()
                idx = self._parse_expression()
                self._expect(TokenId.PUNCT_RBRACKET, "]")
                e = ArrayIndex(line=t.line, col=t.col, array=e, index=idx)
                continue
            if t.id == TokenId.PUNCT_LPAREN:
                self._advance()
                args = []
                if not self._check(TokenId.PUNCT_RPAREN):
                    args.append(self._parse_assignment_expr())
                    while self._match(TokenId.PUNCT_COMMA) is not None:
                        args.append(self._parse_assignment_expr())
                self._expect(TokenId.PUNCT_RPAREN, ")")
                e = Call(line=t.line, col=t.col, func=e, args=args)
                continue
            if t.id == TokenId.PUNCT_DOT:
                self._advance()
                fname = self._expect(TokenId.IDENTIFIER, "field name").value
                e = MemberAccess(line=t.line, col=t.col, obj=e, field=fname, arrow=False)
                continue
            if t.id == TokenId.OP_ARROW:
                self._advance()
                fname = self._expect(TokenId.IDENTIFIER, "field name").value
                e = MemberAccess(line=t.line, col=t.col, obj=e, field=fname, arrow=True)
                continue
            if t.id == TokenId.OP_INC:
                self._advance()
                e = UnaryOp(line=t.line, col=t.col, op="++", operand=e, postfix=True)
                continue
            if t.id == TokenId.OP_DEC:
                self._advance()
                e = UnaryOp(line=t.line, col=t.col, op="--", operand=e, postfix=True)
                continue
            break
        return e

    def _parse_primary(self) -> Expr:
        t = self._peek()
        if t.id == TokenId.INT_LITERAL:
            self._advance()
            return IntLiteral(line=t.line, col=t.col, value=t.value, suffix="",
                              decimal=getattr(t, "decimal", True))
        if t.id == TokenId.LONG_LITERAL:
            self._advance()
            return IntLiteral(line=t.line, col=t.col, value=t.value, suffix="L")
        if t.id == TokenId.UINT_LITERAL:
            self._advance()
            return IntLiteral(line=t.line, col=t.col, value=t.value, suffix="U")
        if t.id == TokenId.ULONG_LITERAL:
            self._advance()
            return IntLiteral(line=t.line, col=t.col, value=t.value, suffix="UL")
        if t.id in (TokenId.FLOAT_LITERAL, TokenId.DOUBLE_LITERAL,
                    TokenId.LONG_DOUBLE_LITERAL):
            self._advance()
            sfx = {TokenId.FLOAT_LITERAL: "F",
                   TokenId.DOUBLE_LITERAL: "",
                   TokenId.LONG_DOUBLE_LITERAL: "L"}[t.id]
            return FloatLiteral(line=t.line, col=t.col, value=t.value, suffix=sfx)
        if t.id == TokenId.STRING_LITERAL:
            self._advance()
            value = t.value
            while self._peek().id == TokenId.STRING_LITERAL:
                value += self._advance().value
            return StringLiteral(line=t.line, col=t.col, value=value)
        if t.id == TokenId.CHAR_LITERAL:
            self._advance()
            return CharLiteral(line=t.line, col=t.col, value=t.value)
        if t.id == TokenId.IDENTIFIER:
            self._advance()
            return Identifier(line=t.line, col=t.col, name=t.value)
        if t.id == TokenId.REG_NAME:
            self._advance()
            return Identifier(line=t.line, col=t.col, name=str(t.value or ""))
        if t.id == TokenId.PUNCT_LPAREN:
            self._advance()
            e = self._parse_expression()
            self._expect(TokenId.PUNCT_RPAREN, ")")
            return e
        raise self._error(f"unexpected token {t.id.name} in expression")

def parse(source: str, file: str = "<input>") -> TranslationUnit:
    return Parser(source, file).parse()
