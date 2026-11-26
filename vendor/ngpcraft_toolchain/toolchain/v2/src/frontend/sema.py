from __future__ import annotations

import copy
import os
from dataclasses import dataclass, field
from typing import Optional, Union

from .ast_nodes import (
    ArrayIndex, ArrayType, Assignment, BinaryOp, Break, Call, Case, Cast,
    CharLiteral, Comma, Compound, Conditional, Continue, Decl, Default,
    AsmStmt, DoWhile, EmptyStmt, EnumType, Enumerator, Expr, ExprStmt, FieldDecl,
    FloatLiteral, For, FunctionDecl, FunctionType, Goto, Identifier, If,
    InitList, IntLiteral, IntType, Label, MemberAccess, ParamDecl, PtrType, Return,
    Sizeof, Stmt, StringLiteral, StructDecl, StructType, Switch,
    TranslationUnit, Type, TypedefDecl, TypedefRef, UnaryOp, UnionType,
    VarDecl, VoidType, While, FloatType,
)
from .symtab import Symbol, SymbolError, SymbolKind, SymbolTable

@dataclass
class SemaDiagnostic:
    severity: str
    message: str
    line: int
    col: int

    def __str__(self) -> str:
        return f"{self.severity} at {self.line}:{self.col}: {self.message}"

class Sema:

    def __init__(self) -> None:
        self.symtab = SymbolTable()
        self.diagnostics: list[SemaDiagnostic] = []
        self._current_function: Optional[FunctionDecl] = None
        self._pending_gotos: list[tuple[str, int, int]] = []
        self._prepopulate_builtins()

    def _prepopulate_builtins(self) -> None:
        from .keywords import KEYWORDS_TOSHIBA
        from .tokens import TokenId
        for name, (tok_id, _value) in KEYWORDS_TOSHIBA.items():
            if tok_id != TokenId.REG_NAME:
                continue
            try:
                self.symtab.declare(
                    name=name,
                    type=None,
                    kind=SymbolKind.OBJECT,
                    storage="extern",
                    is_forward=True,
                )
            except SymbolError:
                pass

    def analyze(self, tu: TranslationUnit) -> SymbolTable:
        for decl in tu.decls:
            self._visit_external_decl(decl)
        return self.symtab

    def _warn(self, msg: str, line: int = 0, col: int = 0) -> None:
        self.diagnostics.append(SemaDiagnostic("warning", msg, line, col))

    def _error(self, msg: str, line: int = 0, col: int = 0) -> None:
        self.diagnostics.append(SemaDiagnostic("error", msg, line, col))

    def _visit_external_decl(self, decl: Decl) -> None:
        if isinstance(decl, TypedefDecl):
            self._visit_typedef(decl)
        elif isinstance(decl, FunctionDecl):
            self._visit_function_decl(decl)
        elif isinstance(decl, VarDecl):
            self._visit_var_decl(decl, is_global=True)
        elif isinstance(decl, StructDecl):
            self._visit_struct_decl(decl)
        elif isinstance(decl, ParamDecl):
            self._visit_var_decl(VarDecl(name=decl.name, type=decl.type,
                                          storage=decl.storage), is_global=True)
        else:
            self._warn(f"unknown decl type {type(decl).__name__}",
                       getattr(decl, "line", 0), getattr(decl, "col", 0))

    def _visit_typedef(self, td: TypedefDecl) -> None:
        self._register_tag_if_complete(td.type)
        try:
            self.symtab.declare(
                name=td.name,
                type=self._resolve_type(td.type),
                kind=SymbolKind.TYPEDEF,
                storage="typedef",
                line=td.line, col=td.col,
            )
        except SymbolError as e:
            self._error(e.msg, e.line, e.col)

    def _visit_function_decl(self, fn: FunctionDecl) -> None:
        ft = fn.type
        if fn.attributes and not ft.attributes:
            ft.attributes = list(fn.attributes)
        ft.return_type = self._resolve_type(ft.return_type)
        for p in ft.params:
            p.type = self._resolve_type(p.type)

        is_definition = fn.body is not None
        try:
            sym = self.symtab.declare(
                name=fn.name,
                type=ft,
                kind=SymbolKind.OBJECT,
                storage=fn.storage,
                line=fn.line, col=fn.col,
                attributes=fn.attributes,
                is_forward=not is_definition,
            )
        except SymbolError as e:
            self._error(e.msg, e.line, e.col)
            return

        if not is_definition:
            return

        self._current_function = fn
        self.symtab.enter_scope()
        for i, p in enumerate(ft.params, start=1):
            if not p.name:
                continue
            try:
                self.symtab.declare(
                    name=p.name,
                    type=p.type,
                    kind=SymbolKind.BLOCK_AUTO,
                    storage=p.storage,
                    line=p.line, col=p.col,
                    param_index=i,
                )
            except SymbolError as e:
                self._error(e.msg, e.line, e.col)
        self._visit_compound(fn.body, push_scope=False)
        for name, line, col in self._pending_gotos:
            if self.symtab.lookup_label(name) is None:
                self._error(f"undefined label '{name}'", line, col)
        self._pending_gotos = []
        self.symtab.exit_scope()
        self._current_function = None

    def _completed_array_type(self, vd: VarDecl) -> Type:
        t = vd.type
        if not isinstance(t, ArrayType) or t.size is not None or vd.init is None:
            return t
        if isinstance(vd.init, InitList):
            n = len(vd.init.values)
            if not os.environ.get("V2_NO_ELISION_ACCOLADES"):
                n = self._elements_accoles(t.element, vd.init.values)
        elif isinstance(vd.init, StringLiteral):
            n = len(vd.init.value) + 1
        else:
            return t
        return ArrayType(element=t.element, size=IntLiteral(value=n))

    def _elements_accoles(self, elem, items) -> int:
        elem = self._resolve_type(elem)
        n, i = 0, 0
        while i < len(items):
            i = self._consommer(elem, items, i)
            n += 1
        return n

    def _consommer(self, t, items, i) -> int:
        t = self._resolve_type(t)
        it = items[i]
        if isinstance(it, InitList) or not isinstance(t, (StructType, UnionType, ArrayType)):
            return i + 1
        if isinstance(t, ArrayType) and isinstance(it, StringLiteral):
            return i + 1
        if isinstance(t, ArrayType):
            k = t.size.value if isinstance(t.size, IntLiteral) else None
            membres = None
        else:
            membres = [f.type for f in (t.fields or [])]
            if isinstance(t, UnionType):
                membres = membres[:1]
            k = len(membres)
        j = 0
        while i < len(items) and (k is None or j < k):
            i = self._consommer(membres[j] if membres is not None else t.element, items, i)
            j += 1
        return i

    def _visit_var_decl(self, vd: VarDecl, is_global: bool) -> None:
        vd.type = self._resolve_type(vd.type)
        self._register_tag_if_complete(vd.type)
        kind = SymbolKind.OBJECT if is_global else SymbolKind.BLOCK_AUTO
        try:
            self.symtab.declare(
                name=vd.name,
                type=self._completed_array_type(vd),
                kind=kind,
                storage=vd.storage,
                line=vd.line, col=vd.col,
                is_forward=(vd.storage == "extern" and vd.init is None),
            )
        except SymbolError as e:
            self._error(e.msg, e.line, e.col)
        if vd.init is not None:
            self._visit_expr(vd.init)

    def _visit_struct_decl(self, sd: StructDecl) -> None:
        sd.type = self._resolve_type(sd.type)
        self._register_tag_if_complete(sd.type)

    def _eval_enum_value(self, e: Expr) -> Optional[int]:
        if isinstance(e, IntLiteral):
            return e.value
        if isinstance(e, CharLiteral):
            return e.value
        if isinstance(e, Identifier):
            sym = self.symtab.lookup(e.name)
            if sym is not None and sym.kind == SymbolKind.ENUM_CONST:
                return sym.enum_value
            return None
        if isinstance(e, UnaryOp):
            v = self._eval_enum_value(e.operand)
            if v is None:
                return None
            return {"+": v, "-": -v, "~": ~v}.get(e.op)
        if isinstance(e, BinaryOp):
            a = self._eval_enum_value(e.left)
            b = self._eval_enum_value(e.right)
            if a is None or b is None:
                return None
            ops = {"+": lambda: a + b, "-": lambda: a - b, "*": lambda: a * b,
                   "<<": lambda: a << b, ">>": lambda: a >> b,
                   "|": lambda: a | b, "&": lambda: a & b, "^": lambda: a ^ b}
            fn = ops.get(e.op)
            return fn() if fn else None
        return None

    def _lier_tag_anticipe(self, t: Type) -> None:
        if not (isinstance(t, (StructType, UnionType)) and t.tag) \
                or os.environ.get("V2_NO_TAG_ANTICIPE"):
            return
        reg = self.__dict__.setdefault("_tags_anticipes", {})
        cle = (type(t).__name__, t.tag)
        if t.fields is None:
            comp = reg.get(cle)
            if comp is not None and comp.fields is not None:
                t.fields = comp.fields
            else:
                reg.setdefault(("?",) + cle, []).append(t)
        else:
            reg.setdefault(cle, t)
            for inc in reg.pop(("?",) + cle, []):
                if inc.fields is None:
                    inc.fields = t.fields

    def _register_tag_if_complete(self, t: Type) -> None:
        self._lier_tag_anticipe(t)
        if isinstance(t, (StructType, UnionType)) and t.tag and t.fields is not None:
            try:
                self.symtab.declare_tag(name=t.tag, type=t, line=0, col=0)
            except SymbolError:
                pass
        elif isinstance(t, EnumType) and t.tag and t.enumerators is not None:
            try:
                self.symtab.declare_tag(name=t.tag, type=t, line=0, col=0)
            except SymbolError:
                pass
        if isinstance(t, EnumType) and t.enumerators:
            next_val = 0
            for en in t.enumerators:
                if en.value is not None:
                    ev = self._eval_enum_value(en.value)
                    if ev is not None:
                        next_val = ev
                cur_val = next_val
                next_val += 1
                try:
                    sym = self.symtab.declare(
                        name=en.name,
                        type=IntType(nbytes=2, signed=True),
                        kind=SymbolKind.ENUM_CONST,
                        line=0, col=0,
                    )
                    sym.enum_value = cur_val
                except SymbolError as e:
                    self._error(e.msg, e.line, e.col)

    def _const_eval(self, e):
        if isinstance(e, IntLiteral):
            return e.value
        if isinstance(e, Identifier):
            sym = getattr(e, "_sym", None) or self.symtab.lookup(e.name)
            ev = getattr(sym, "enum_value", None) if sym is not None else None
            return ev
        if isinstance(e, Cast):
            return self._const_eval(e.operand)
        if isinstance(e, UnaryOp):
            v = self._const_eval(e.operand)
            if v is None:
                return None
            if e.op == "+":
                return v
            if e.op == "-":
                return -v
            if e.op == "~":
                return ~v
            if e.op == "!":
                return int(not v)
            return None
        if isinstance(e, BinaryOp):
            a = self._const_eval(e.left)
            b = self._const_eval(e.right)
            if a is None or b is None:
                return None
            try:
                return {
                    "+": lambda: a + b, "-": lambda: a - b, "*": lambda: a * b,
                    "/": lambda: a // b, "%": lambda: a % b,
                    "&": lambda: a & b, "|": lambda: a | b, "^": lambda: a ^ b,
                    "<<": lambda: a << b, ">>": lambda: a >> b,
                }[e.op]()
            except (KeyError, ZeroDivisionError):
                return None
        return None

    def _resolve_type(self, t: Type) -> Type:
        if t is None:
            return t
        if isinstance(t, TypedefRef):
            sym = self.symtab.lookup(t.name)
            if sym is not None and sym.kind == SymbolKind.TYPEDEF:
                if sym.type is None:
                    return t
                resolved = self._resolve_type(sym.type)
                if isinstance(resolved, Type):
                    resolved = copy.copy(resolved)
                    self._lier_tag_anticipe(resolved)
                if isinstance(resolved, (IntType, FunctionType, EnumType,
                                         StructType, UnionType)):
                    resolved.typedef_alias = t.name
                if getattr(t, "qualifiers", None):
                    resolved.qualifiers = frozenset(
                        set(getattr(resolved, "qualifiers", frozenset()))
                        | set(t.qualifiers)
                    )
                return resolved
            self._warn(f"unknown typedef '{t.name}'")
            return t
        if isinstance(t, PtrType):
            t.target = self._resolve_type(t.target)
            return t
        if isinstance(t, ArrayType):
            t.element = self._resolve_type(t.element)
            if t.size is not None and not isinstance(t.size, IntLiteral):
                v = self._const_eval(t.size)
                if v is not None:
                    t.size = IntLiteral(line=getattr(t.size, "line", 0),
                                        col=getattr(t.size, "col", 0), value=v)
            return t
        if isinstance(t, FunctionType):
            t.return_type = self._resolve_type(t.return_type)
            for p in t.params:
                p.type = self._resolve_type(p.type)
            return t
        if isinstance(t, (StructType, UnionType)):
            if t.fields:
                for f in t.fields:
                    f.type = self._resolve_type(f.type)
            return t
        return t

    def _visit_compound(self, c: Compound, push_scope: bool = True) -> None:
        if push_scope:
            self.symtab.enter_scope()
        try:
            for d in c.decls:
                if isinstance(d, TypedefDecl):
                    self._visit_typedef(d)
                elif isinstance(d, VarDecl):
                    self._visit_var_decl(d, is_global=False)
                elif isinstance(d, StructDecl):
                    self._visit_struct_decl(d)
                elif isinstance(d, FunctionDecl):
                    self._visit_function_decl(d)
            for s in c.stmts:
                self._visit_stmt(s)
        finally:
            if push_scope:
                self.symtab.exit_scope()

    def _visit_stmt(self, s: Stmt) -> None:
        if s is None:
            return
        if isinstance(s, Compound):
            self._visit_compound(s)
        elif isinstance(s, AsmStmt):
            pass
        elif isinstance(s, ExprStmt):
            if s.expr is not None:
                self._visit_expr(s.expr)
        elif isinstance(s, If):
            self._visit_expr(s.cond)
            self._visit_stmt(s.then_body)
            if s.else_body is not None:
                self._visit_stmt(s.else_body)
        elif isinstance(s, While):
            self._visit_expr(s.cond)
            self._visit_stmt(s.body)
        elif isinstance(s, DoWhile):
            self._visit_stmt(s.body)
            self._visit_expr(s.cond)
        elif isinstance(s, For):
            self.symtab.enter_scope()
            try:
                if isinstance(s.init, list):
                    for d in s.init:
                        if isinstance(d, VarDecl):
                            self._visit_var_decl(d, is_global=False)
                elif isinstance(s.init, Expr):
                    self._visit_expr(s.init)
                if s.cond is not None:
                    self._visit_expr(s.cond)
                if s.step is not None:
                    self._visit_expr(s.step)
                self._visit_stmt(s.body)
            finally:
                self.symtab.exit_scope()
        elif isinstance(s, Switch):
            self._visit_expr(s.expr)
            self._visit_stmt(s.body)
        elif isinstance(s, Case):
            self._visit_expr(s.value)
            self._visit_stmt(s.body)
        elif isinstance(s, Default):
            self._visit_stmt(s.body)
        elif isinstance(s, Return):
            if s.expr is not None:
                self._visit_expr(s.expr)
        elif isinstance(s, Goto):
            self._pending_gotos.append((s.label, s.line, s.col))
        elif isinstance(s, Label):
            try:
                self.symtab.declare_label(s.name, s.line, s.col)
            except SymbolError as e:
                self._error(e.msg, e.line, e.col)
            self._visit_stmt(s.body)
        elif isinstance(s, (Break, Continue, EmptyStmt)):
            pass
        else:
            self._warn(f"unhandled stmt type {type(s).__name__}", s.line, s.col)

    def _visit_expr(self, e: Expr) -> None:
        if e is None:
            return
        if isinstance(e, Identifier):
            self._resolve_identifier(e)
        elif isinstance(e, (IntLiteral, FloatLiteral, StringLiteral, CharLiteral)):
            pass
        elif isinstance(e, BinaryOp):
            self._visit_expr(e.left)
            self._visit_expr(e.right)
        elif isinstance(e, UnaryOp):
            self._visit_expr(e.operand)
        elif isinstance(e, Assignment):
            self._visit_expr(e.target)
            self._visit_expr(e.value)
        elif isinstance(e, Conditional):
            self._visit_expr(e.cond)
            self._visit_expr(e.then_val)
            self._visit_expr(e.else_val)
        elif isinstance(e, Comma):
            for x in e.exprs:
                self._visit_expr(x)
        elif isinstance(e, InitList):
            for x in e.values:
                self._visit_expr(x)
        elif isinstance(e, Call):
            self._visit_expr(e.func)
            for arg in e.args:
                self._visit_expr(arg)
        elif isinstance(e, MemberAccess):
            self._visit_expr(e.obj)
        elif isinstance(e, ArrayIndex):
            self._visit_expr(e.array)
            self._visit_expr(e.index)
        elif isinstance(e, Cast):
            e.target_type = self._resolve_type(e.target_type)
            self._visit_expr(e.operand)
        elif isinstance(e, Sizeof):
            if isinstance(e.arg, Type):
                e.arg = self._resolve_type(e.arg)
            elif isinstance(e.arg, Expr):
                self._visit_expr(e.arg)
        else:
            self._warn(f"unhandled expr type {type(e).__name__}", e.line, e.col)

    def _resolve_identifier(self, e: Identifier) -> None:
        sym = self.symtab.lookup(e.name)
        if sym is None:
            self._warn(f"implicit declaration of '{e.name}'", e.line, e.col)
            try:
                sym = self.symtab.declare(
                    name=e.name,
                    type=None,
                    kind=SymbolKind.OBJECT,
                    storage="extern",
                    line=e.line, col=e.col,
                    is_forward=True,
                )
            except SymbolError:
                pass
        e._sym = sym

def analyze(tu: TranslationUnit) -> Sema:
    sema = Sema()
    sema.analyze(tu)
    return sema
