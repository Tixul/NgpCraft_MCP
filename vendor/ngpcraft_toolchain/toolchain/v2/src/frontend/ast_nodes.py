from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional, Union

@dataclass
class Type:
    qualifiers: frozenset = field(default_factory=frozenset)

@dataclass
class VoidType(Type):
    pass

@dataclass
class IntType(Type):
    nbytes: int = 2
    signed: bool = True
    kind: str = "int"
    typedef_alias: Optional[str] = None

@dataclass
class FloatType(Type):
    nbytes: int = 4

@dataclass
class PtrType(Type):
    target: Type = field(default_factory=VoidType)
    far: bool = False
    near: bool = False

@dataclass
class ArrayType(Type):
    element: Type = field(default_factory=VoidType)
    size: Optional["Expr"] = None

@dataclass
class StructType(Type):
    tag: Optional[str] = None
    fields: Optional[list["FieldDecl"]] = None

@dataclass
class UnionType(Type):
    tag: Optional[str] = None
    fields: Optional[list["FieldDecl"]] = None

@dataclass
class EnumType(Type):
    tag: Optional[str] = None
    enumerators: Optional[list["Enumerator"]] = None

@dataclass
class FunctionType(Type):
    return_type: Type = field(default_factory=VoidType)
    params: list["ParamDecl"] = field(default_factory=list)
    varargs: bool = False
    attributes: list[str] = field(default_factory=list)

@dataclass
class TypedefRef(Type):
    name: str = ""

@dataclass
class FieldDecl:
    name: str
    type: Type
    bitwidth: Optional["Expr"] = None

@dataclass
class Enumerator:
    name: str
    value: Optional["Expr"] = None

@dataclass
class Decl:
    name: str = ""
    line: int = 0
    col: int = 0
    file: str = ""
    token_index: int = 0

@dataclass
class TypedefDecl(Decl):
    type: Type = field(default_factory=VoidType)
    attributes: list[str] = field(default_factory=list)

@dataclass
class VarDecl(Decl):
    type: Type = field(default_factory=VoidType)
    storage: Optional[str] = None
    init: Optional["Expr"] = None
    is_param: bool = False

@dataclass
class ParamDecl(Decl):
    type: Type = field(default_factory=VoidType)
    storage: Optional[str] = None

@dataclass
class FunctionDecl(Decl):
    type: FunctionType = field(default_factory=FunctionType)
    storage: Optional[str] = None
    attributes: list[str] = field(default_factory=list)
    body: Optional["Compound"] = None

@dataclass
class StructDecl(Decl):
    type: Type = field(default_factory=VoidType)

@dataclass
class Stmt:
    line: int = 0
    col: int = 0

@dataclass
class EmptyStmt(Stmt):
    pass

@dataclass
class AsmStmt(Stmt):
    text: str = ""

@dataclass
class Compound(Stmt):
    decls: list[Decl] = field(default_factory=list)
    stmts: list[Stmt] = field(default_factory=list)
    end_line: int = 0
    end_col: int = 0

@dataclass
class ExprStmt(Stmt):
    expr: "Expr" = None

@dataclass
class If(Stmt):
    cond: "Expr" = None
    then_body: Stmt = None
    else_body: Optional[Stmt] = None

@dataclass
class While(Stmt):
    cond: "Expr" = None
    body: Stmt = None

@dataclass
class DoWhile(Stmt):
    body: Stmt = None
    cond: "Expr" = None

@dataclass
class For(Stmt):
    init: Optional[Union["Expr", Decl]] = None
    cond: Optional["Expr"] = None
    step: Optional["Expr"] = None
    body: Stmt = None

@dataclass
class Switch(Stmt):
    expr: "Expr" = None
    body: Stmt = None

@dataclass
class Case(Stmt):
    value: "Expr" = None
    body: Stmt = None

@dataclass
class Default(Stmt):
    body: Stmt = None

@dataclass
class Break(Stmt):
    pass

@dataclass
class Continue(Stmt):
    pass

@dataclass
class Return(Stmt):
    expr: Optional["Expr"] = None

@dataclass
class Goto(Stmt):
    label: str = ""

@dataclass
class Label(Stmt):
    name: str = ""
    body: Stmt = None

@dataclass
class Expr:
    line: int = 0
    col: int = 0
    type: Optional[Type] = None

@dataclass
class IntLiteral(Expr):
    value: int = 0
    suffix: str = ""
    decimal: bool = True

@dataclass
class FloatLiteral(Expr):
    value: float = 0.0
    suffix: str = ""

@dataclass
class StringLiteral(Expr):
    value: str = ""

@dataclass
class CharLiteral(IntLiteral):
    value: int = 0

@dataclass
class Identifier(Expr):
    name: str = ""

@dataclass
class InitList(Expr):
    values: list[Expr] = field(default_factory=list)

@dataclass
class BinaryOp(Expr):
    op: str = "+"
    left: Expr = None
    right: Expr = None

@dataclass
class UnaryOp(Expr):
    op: str = "-"
    operand: Expr = None
    postfix: bool = False

@dataclass
class Assignment(Expr):
    op: str = "="
    target: Expr = None
    value: Expr = None

@dataclass
class Conditional(Expr):
    cond: Expr = None
    then_val: Expr = None
    else_val: Expr = None

@dataclass
class Comma(Expr):
    exprs: list[Expr] = field(default_factory=list)

@dataclass
class Call(Expr):
    func: Expr = None
    args: list[Expr] = field(default_factory=list)

@dataclass
class MemberAccess(Expr):
    obj: Expr = None
    field: str = ""
    arrow: bool = False

@dataclass
class ArrayIndex(Expr):
    array: Expr = None
    index: Expr = None

@dataclass
class Cast(Expr):
    target_type: Type = None
    operand: Expr = None

@dataclass
class Sizeof(Expr):
    arg: Union[Type, Expr] = None

@dataclass
class TranslationUnit:
    file: str = ""
    decls: list[Decl] = field(default_factory=list)
    line_events: list[tuple[int, str, int, str, int]] = field(default_factory=list)
    pragmas: list[tuple[int, str]] = field(default_factory=list)

def make_int(nbytes: int = 2, signed: bool = True) -> IntType:
    return IntType(nbytes=nbytes, signed=signed)

VOID = VoidType()
CHAR = IntType(nbytes=1, signed=True)
UCHAR = IntType(nbytes=1, signed=False)
SHORT = IntType(nbytes=2, signed=True)
USHORT = IntType(nbytes=2, signed=False)
INT = IntType(nbytes=2, signed=True)
UINT = IntType(nbytes=2, signed=False)
LONG = IntType(nbytes=4, signed=True)
ULONG = IntType(nbytes=4, signed=False)
