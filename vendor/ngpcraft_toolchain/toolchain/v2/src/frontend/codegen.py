from __future__ import annotations

import os as _os_genv
if _os_genv.name == "nt":
    _GENV_DATA = _os_genv.environ._data

    def _genv(cle, defaut=None):
        return _GENV_DATA.get(cle, defaut)
else:
    _genv = _os_genv.environ.get

import copy
import os
from dataclasses import fields as dc_fields, is_dataclass
import os as _os
import re
from typing import Optional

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
from .symtab import Symbol, SymbolKind, SymbolTable
from .tac_writer import (
    FIRST_USER_TYPE_ID, TacWriter, TYPE_INT, TYPE_S8, TYPE_S16, TYPE_U16, TYPE_U8, TYPE_UINT, TYPE_S32,
    TYPE_U32, TYPE_VOID,
)

_TYPE_ID_TO_TYPE: dict[int, Type] = {
    TYPE_INT: IntType(nbytes=2, signed=True, kind="int"),
    TYPE_UINT: IntType(nbytes=2, signed=False, kind="int"),
    TYPE_S32: IntType(nbytes=4, signed=True, kind="long"),
    TYPE_U32: IntType(nbytes=4, signed=False, kind="long"),
}

def _z_tac(texte: str) -> str:
    if _genv("V2_NO_Z_FORMAT_THC1"):
        return '"' + texte.replace("\\", "\\\\").replace('"', '\\"') + '"'
    if not texte:
        return '""'
    morceaux, run = [], ""
    for ch in texte:
        o = ord(ch) & 0xFF
        if 0x20 <= o <= 0x7E and ch not in '"\\':
            run += ch
            continue
        if run:
            morceaux.append('"' + run + '"')
            run = ""
        morceaux.append(str(o))
    if run:
        morceaux.append('"' + run + '"')
    return ",".join(morceaux)

class CodegenError(Exception):
    pass

_BINOP_MAP = {
    "+": "+", "-": "-", "*": "*", "/": "/", "%": "%",
    "&": "&", "|": "|", "^": "^",
    "<<": "<<", ">>": ">>",
    "<": "<", ">": ">", "<=": "<=", ">=": ">=",
    "==": "==", "!=": "!=",
}

class Codegen:

    def __init__(self, symtab: SymbolTable) -> None:
        self.w = TacWriter()
        self.symtab = symtab
        self._file_path: str = ""
        self._locals: dict[str, int] = {}
        self._local_statics: dict[str, str] = {}
        self._params: dict[str, int] = {}
        self._current_fn_type: Optional[FunctionType] = None
        self._t1_temp_decls: Optional[list] = None
        self._t1_allocated: bool = False
        self._statement_synth_types: dict[str, int] = {}
        self._break_label: Optional[int] = None
        self._continue_label: Optional[int] = None
        self._for_continue_seq: int = 0
        self._while_break_seq: int = 0
        self._pending_direct_scalar_value: bool = False
        self._cont_marker_ids: dict[str, int] = {}
        self._goto_labels: dict[str, int] = {}
        self._preemitted_strings: dict = {}
        self._fn_declared: set = set()
        self._str_synth_cache: dict = {}
        self._block_stack: list[int] = []
        self._coerced_int: set[int] = set()
        self._arith_coerce_on: bool = _genv("V2_ARITH_COERCE", "1") != "0"

    def _precompute_implicit_calls(self, tu: TranslationUnit) -> None:
        declared: set = set()
        self._implicit_decl_at: set = set()

        def walk(n) -> None:
            if isinstance(n, Call) and isinstance(n.func, Identifier):
                nm = n.func.name
                sym = self.symtab.lookup(nm)
                if nm not in declared and (
                        sym is None or isinstance(sym.type, FunctionType)):
                    self._implicit_decl_at.add(id(n))
                    declared.add(nm)
            if isinstance(n, (list, tuple)):
                for x in n:
                    walk(x)
            elif is_dataclass(n) and not isinstance(n, type):
                for f in dc_fields(n):
                    walk(getattr(n, f.name, None))

        for decl in tu.decls:
            if isinstance(decl, FunctionDecl):
                declared.add(decl.name)
                if decl.body is not None:
                    walk(decl.body)
            elif isinstance(decl, VarDecl) and decl.init is not None:
                walk(decl.init)

    def generate(self, tu: TranslationUnit) -> str:
        self._precompute_implicit_calls(tu)
        self._file_path = tu.file or "<input>"
        self.w.emit_file(self._file_path)
        self.w.emit_line(1)
        current_decl_file = self._file_path
        prev_decl = None
        line_events = list(getattr(tu, "line_events", []))
        event_idx = 0
        for decl in tu.decls:
            while event_idx < len(line_events) and line_events[event_idx][0] <= getattr(decl, "token_index", 0):
                _tok_idx, from_file, from_line, to_file, to_line = line_events[event_idx]
                self.w.emit_line(from_line)
                if to_file != current_decl_file:
                    self.w.emit_file(to_file)
                    current_decl_file = to_file
                self.w.emit_line(to_line)
                event_idx += 1
            decl_file = getattr(decl, "file", "") or self._file_path
            if decl_file != current_decl_file:
                if prev_decl is not None:
                    self.w.emit_line(getattr(prev_decl, "line", 1))
                self.w.emit_file(decl_file)
                self.w.emit_line(max(1, getattr(decl, "line", 1) - 1))
                current_decl_file = decl_file
            if isinstance(decl, FunctionDecl) and decl.body is not None:
                self._emit_function(decl)
            else:
                self._maybe_emit_global_decl(decl)
            prev_decl = decl
        if tu.decls:
            last = tu.decls[-1]
            if (isinstance(last, FunctionDecl) and last.body is not None
                    and getattr(last.body, "end_line", None)):
                self.w.emit_line(last.body.end_line)
            else:
                self.w.emit_line(getattr(last, "line", 1))
        return self.w.text()

    def _maybe_emit_global_decl(self, decl: Decl) -> None:
        _nm = getattr(decl, "name", "") or ""
        if _nm.startswith("__v2pragma_section_"):
            _kind, _, _sec = _nm[len("__v2pragma_section_"):].partition("__")
            _k = {"code": 0, "data": 1, "area": 2, "const": 3}.get(_kind)
            if _k is not None and _sec:
                self.w.write(f"\tN,{_k},{_sec},f\n")
            return
        if isinstance(decl, TypedefDecl):
            base = decl.type
            if isinstance(base, PtrType) and isinstance(base.target, FunctionType):
                ft = base.target
                return_type_id = self.w.type_id(ft.return_type)
                kind = "c"
                param_type_ids = tuple(self.w.type_id(p.type) for p in ft.params)
                param_is_user_ptr = tuple(
                    self._is_user_ptr_type(p.type) for p in ft.params
                )
                typedef_id = self.w.next_decl_id()
                _fn_id, ptr_id = self.w.emit_fn_type_anchor(
                    return_type_id,
                    len(ft.params),
                    param_type_ids,
                    kind_char=kind,
                    param_is_user_ptr=param_is_user_ptr,
                    use_cache=True,
                )
                self.w.write(f'\t{typedef_id},t,"{decl.name}",{ptr_id}\n')
                self.w.register_typedef(decl.name, typedef_id)
                self.w._typedef_base_id[typedef_id] = ptr_id
                return
            if isinstance(base, FunctionType):
                kind = "i" if "__interrupt" in decl.attributes else "c"
                param_type_ids = tuple(self.w.type_id(p.type) for p in base.params)
                param_is_user_ptr = tuple(
                    self._is_user_ptr_type(p.type) for p in base.params
                )
                typedef_id = self.w.next_decl_id()
                if isinstance(base.return_type, PtrType):
                    return_type_id = self.w.type_id(base.return_type.target)
                    _fn_id, ptr_id = self.w.emit_fn_type_anchor(
                        return_type_id,
                        len(base.params),
                        param_type_ids,
                        kind_char=kind,
                        param_is_user_ptr=param_is_user_ptr,
                        use_cache=True,
                    )
                    self.w.write(f'\t{typedef_id},t,"{decl.name}",{ptr_id}\n')
                    self.w.register_typedef(decl.name, typedef_id)
                    self.w._typedef_base_id[typedef_id] = ptr_id
                    return
                return_type_id = self.w.type_id(base.return_type)
                fn_id, _ptr_id = self.w.emit_fn_type_anchor(
                    return_type_id,
                    len(base.params),
                    param_type_ids,
                    kind_char=kind,
                    param_is_user_ptr=param_is_user_ptr,
                    use_cache=True,
                )
                anon_typedef_id = self.w.next_decl_id()
                self.w.write(f'\t{anon_typedef_id},t,"",{fn_id}\n')
                self.w.write(f'\t{typedef_id},t,"{decl.name}",{anon_typedef_id}\n')
                self.w.register_typedef(decl.name, typedef_id)
                return
            if isinstance(base, (StructType, UnionType)) and base.fields is not None:
                struct_id = self.w.emit_struct(base)
                typedef_id = self.w.emit_typedef(decl.name, struct_id)
                if not base.tag:
                    self.w.register_anon_struct_typedef(base, typedef_id)
                if not base.tag:
                    try:
                        self.symtab.declare_tag(name=decl.name, type=base,
                                                line=decl.line, col=decl.col)
                    except Exception:
                        pass
            elif isinstance(base, EnumType):
                enum_id = self.w.emit_enum(base)
                self.w.emit_typedef(decl.name, enum_id)
            elif isinstance(base, TypedefRef) \
                    and self.w.get_typedef_id(base.name) is not None:
                self.w.emit_typedef(
                    decl.name, self.w.get_typedef_id(base.name))
            else:
                base_id = self.w.type_id(base)
                self.w.emit_typedef(decl.name, base_id)
            return
        if isinstance(decl, StructDecl):
            if isinstance(decl.type, (StructType, UnionType)) and decl.type.fields is not None:
                self.w.emit_struct(decl.type)
            elif isinstance(decl.type, EnumType) and decl.type.enumerators is not None:
                self.w.emit_enum(decl.type)
            return
        if isinstance(decl, FunctionDecl) and decl.body is None:
            ft = decl.type
            return_type_id = self.w.type_id(ft.return_type)
            kind = "c"
            if "__interrupt" in decl.attributes:
                kind = "i"
            elif "__adecl" in decl.attributes:
                kind = "a"
            param_type_ids = tuple(self.w.type_id(p.type) for p in ft.params)
            param_is_user_ptr = tuple(
                self._is_user_ptr_type(p.type) for p in ft.params
            )
            signature_can_reuse_extern_anchor = not any(
                self._has_user_scalar_param_type(p.type) for p in ft.params
            )
            fn_id, _ = self.w.emit_fn_type_anchor(
                return_type_id, len(ft.params), param_type_ids,
                kind_char=kind, param_is_user_ptr=param_is_user_ptr,
                use_cache=signature_can_reuse_extern_anchor,
                force_wrapper_first=(
                    self._should_force_extern_user_ptr_wrapper_first(decl)
                    or self._has_raw_fnptr_param(ft)
                ),
                has_struct_ptr_param=any(
                    self._is_struct_ptr_type(p.type) for p in ft.params),
                has_nonconst_struct_ptr_param=bool(
                    ft.params
                    and self._is_nonconst_struct_ptr_type(ft.params[0].type)),
                first_param_is_array=bool(
                    ft.params and isinstance(ft.params[0].type, ArrayType)),
            )
            self.w.write(
                f'\t@_{decl.name},"{decl.name}",{fn_id},6,0,3,0\n'
            )
            self._fn_declared.add(decl.name)
            return
        if isinstance(decl, VarDecl):
            if isinstance(decl.type, (StructType, UnionType)) \
                    and decl.type.fields is not None \
                    and self.w._type_key(decl.type) not in self.w._user_type_ids \
                    and not (decl.type.tag
                             and decl.type.tag in self.w._struct_tag_to_id) \
                    and not _genv("V2_NO_STRUCT_DANS_VARIABLE"):
                self.w.emit_struct(decl.type)
            if (isinstance(decl.type, ArrayType) and decl.type.size is not None
                    and not isinstance(decl.type.size, IntLiteral)):
                _sz = self._const_int_value(decl.type.size)
                if _sz is not None:
                    _nt = copy.copy(decl.type)
                    _nt.size = IntLiteral(value=_sz)
                    decl.type = _nt
            self.w._const_typedef_direct = True
            elem_id = None
            if isinstance(decl.type, ArrayType):
                _elem = decl.type.element
                if isinstance(_elem, StructType):
                    _td = self.w._anon_struct_typedef.get(self.w._type_key(_elem))
                    elem_id = _td if _td is not None else self.w.type_id(_elem)
                else:
                    elem_id = self.w.type_id(_elem)
                if (
                    elem_id >= 64
                    and isinstance(decl.type.element, IntType)
                    and "const" in decl.type.element.qualifiers
                ):
                    self.w.emit_user_ptr_wrapper(elem_id)
            if isinstance(decl.type, EnumType):
                enum_id = self.w.emit_enum(decl.type)
                self.w.emit_user_ptr_wrapper(enum_id)
                td_id = next((k for k, v in self.w._typedef_base_id.items()
                              if v == enum_id), None)
                t_id = td_id if td_id is not None else enum_id
            else:
                t_id = self.w.type_id(decl.type)
            if isinstance(decl.type, PtrType):
                self.w.emit_user_ptr_wrapper(t_id)
            elif isinstance(decl.type, IntType) and "volatile" in decl.type.qualifiers:
                self.w.emit_user_ptr_wrapper(t_id)
            if isinstance(decl.type, ArrayType):
                self.w.emit_user_ptr_wrapper(t_id)
                if elem_id is None:
                    elem_id = self.w.type_id(decl.type.element)
                if elem_id >= 64:
                    self.w.emit_user_ptr_wrapper(elem_id)
            self.w._const_typedef_direct = False
            if decl.storage == "extern":
                sclass = 6
            elif decl.storage == "static":
                sclass = 5
            else:
                sclass = 4
            if decl.init is not None and isinstance(decl.type, IntType):
                is_const_scalar = "const" in decl.type.qualifiers
                seg = 3 if is_const_scalar else 1
                if is_const_scalar:
                    self.w.emit_user_ptr_wrapper(t_id)
                self.w.emit_global(decl.name, t_id, sclass=sclass, init=0,
                                   align=3, seg=seg)
                val = self._static_init_scalar_value(decl.init)
                self.w.write(f"\t,{self._static_init_prefix(decl.type)}{val}\n")
                return
            if decl.init is not None and isinstance(decl.type, EnumType):
                self.w.emit_global(decl.name, t_id, sclass=sclass, init=0,
                                   align=3, seg=1)
                val = self._const_int_value(decl.init)
                self.w.write(f"\t,s{val if val is not None else 0}\n")
                return
            if isinstance(decl.init, InitList) \
                    and isinstance(decl.type, (ArrayType, StructType)) \
                    and self._agregat_struct(decl.type):
                decl.init = self._accolades(decl.type, decl.init)
            if decl.init is not None and isinstance(decl.type, ArrayType):
                if isinstance(decl.init, StringLiteral):
                    concrete_type = decl.type
                    concrete_id = t_id
                    if decl.type.size is None:
                        arr_size = len(decl.init.value) + 1
                        concrete_type = ArrayType(
                            element=decl.type.element,
                            size=IntLiteral(value=arr_size),
                        )
                        concrete_id = self.w.type_id(concrete_type)
                        self.w.emit_user_ptr_wrapper(concrete_id)
                    else:
                        arr_size = self._const_int_value(decl.type.size)
                    self.w.emit_global(decl.name, concrete_id, sclass=sclass, init=0,
                                       align=3, seg=self._seg_init(decl.type))
                    self._emit_global_string_array_init(decl.init, arr_size)
                    return
                concrete_type, concrete_id = decl.type, t_id
                if decl.type.size is None:
                    concrete_type = ArrayType(
                        element=decl.type.element,
                        size=IntLiteral(value=len(decl.init.values)),
                    )
                    concrete_id = self.w.type_id(concrete_type)
                    self.w.emit_user_ptr_wrapper(concrete_id)
                self.w.emit_global(decl.name, concrete_id, sclass=sclass, init=0,
                                   align=3, seg=self._seg_init(decl.type))
                self._emit_global_array_init(concrete_type, decl.init)
                return
            if (decl.init is not None
                    and self._is_function_name(decl.init)
                    and isinstance(decl.type, FunctionType)):
                base_id = t_id
                is_const = "const" in decl.type.qualifiers
                if getattr(decl.type, "_est_pointeur", False) and "const" in \
                        getattr(decl.type.return_type, "qualifiers", frozenset()):
                    is_const = True
                gid = (self.w._qual_wrapper_of_id(base_id, "c")
                       if is_const else base_id)
                self.w.emit_user_ptr_wrapper(gid)
                underlying = self.w.base_type_id(decl.type)
                if underlying != base_id:
                    self.w.emit_user_ptr_wrapper(underlying)
                self.w.emit_global(decl.name, gid, sclass=sclass, init=0,
                                   align=3, seg=3 if is_const else 1)
                self.w.write(f"\t,l_{decl.init.name}\n")
                return
            if (isinstance(decl.type, IntType)
                    and "const" in decl.type.qualifiers):
                self.w.emit_user_ptr_wrapper(t_id)
            if (isinstance(decl.type, StructType)
                    and isinstance(decl.init, InitList)):
                is_const = "const" in getattr(decl.type, "qualifiers",
                                              frozenset())
                self.w.emit_global(decl.name, t_id, sclass=sclass, init=0,
                                   align=3, seg=3 if is_const else 1)
                pending: list[tuple[int, str]] = []
                self._emit_struct_static_init(decl.type, decl.init, pending)
                return
            if (isinstance(decl.type, PtrType) and decl.init is not None
                    and not _genv("V2_NO_SEG_DONNEES_INIT")):
                v = decl.init
                if not _genv("V2_NO_INIT_ADRESSE_DECALEE"):
                    while isinstance(v, Cast):
                        v = v.operand
                if isinstance(v, StringLiteral) \
                        and not _genv("V2_NO_PTR_INIT_CHAINE"):
                    sid = self.w.next_static()
                    self.w.emit_global(decl.name, t_id, sclass=sclass, init=0,
                                       align=3, seg=self._seg_init(decl.type))
                    self.w.write(f"\t,lS{sid}\n")
                    self._emit_pending_strings([(sid, v.value)])
                    return
                if self._const_int_value(v) == 0:
                    val = "l0"
                elif (isinstance(v, Identifier)
                      or (isinstance(v, UnaryOp) and v.op == "&"
                          and isinstance(v.operand, Identifier))):
                    val = f"l_{self._static_sym_ref_name(v)}"
                elif isinstance(v, BinaryOp) and v.op in ("+", "-") \
                        and not _genv("V2_NO_INIT_ADRESSE_DECALEE"):
                    val = f"l{self._static_ptr_item(v)}"
                elif isinstance(v, UnaryOp) and v.op == "&" \
                        and not _genv("V2_NO_INIT_ADRESSE_ELEMENT"):
                    val = f"l{self._static_ptr_item(v)}"
                else:
                    val = None
                if val is not None:
                    self.w.emit_global(decl.name, t_id, sclass=sclass, init=0,
                                       align=3, seg=self._seg_init(decl.type))
                    self.w.write(f"\t,{val}\n")
                    return
            is_const = "const" in getattr(decl.type, "qualifiers", frozenset())
            init = 0 if is_const else (1 if decl.init is not None else 0)
            self.w.emit_global(decl.name, t_id, sclass=sclass, init=init,
                               align=3, seg=3 if is_const else 2)

    def _plier_ternaires_cond_constante(self, node):
        if isinstance(node, list):
            for i, x in enumerate(node):
                nx = self._plier_ternaires_cond_constante(x)
                if nx is not x:
                    node[i] = nx
            return node
        if isinstance(node, Type) or not is_dataclass(node) or isinstance(node, type):
            return node
        for f in dc_fields(node):
            v = getattr(node, f.name, None)
            if isinstance(v, (list, Expr)) or (is_dataclass(v) and not isinstance(v, Type)):
                nv = self._plier_ternaires_cond_constante(v)
                if nv is not v:
                    setattr(node, f.name, nv)
        if isinstance(node, BinaryOp) and node.op in ("&&", "||") \
                and not _genv("V2_NO_LOGIQUE_NEUTRE"):
            try:
                cl = self._const_int_value(node.left)
                cr = self._const_int_value(node.right)
            except Exception:
                cl = cr = None
            if (cl is None) != (cr is None):
                k = cl if cl is not None else cr
                x = node.right if cl is not None else node.left
                if (k != 0) == (node.op == "&&"):
                    if (isinstance(x, BinaryOp) and x.op in (
                            "<", "<=", ">", ">=", "==", "!=", "&&", "||")) \
                            or (isinstance(x, UnaryOp) and x.op == "!"):
                        return x
                    try:
                        tx = self._expr_type(x)
                    except Exception:
                        tx = None
                    if isinstance(tx, IntType):
                        suf = {(4, False): "UL", (4, True): "L",
                               (2, False): "U"}.get((tx.nbytes, tx.signed), "")
                        return BinaryOp(line=node.line, col=node.col, op="!=", left=x,
                                        right=IntLiteral(line=node.line, col=node.col,
                                                         value=0, suffix=suf))
        if isinstance(node, Conditional):
            try:
                c = self._const_int_value(node.cond)
                if c is None and not _genv("V2_NO_TERNAIRE_COND_DOMAINE") \
                        and self._expr_sans_effet(node.cond):
                    c = self._const_cond_value(node.cond)
            except Exception:
                c = None
            if c is None:
                return node
            branche = node.then_val if c else node.else_val
            try:
                rid = self._conditional_result_type_id(node)
                bt = self._expr_type(branche)
            except Exception:
                return node
            if bt is None and isinstance(branche, BinaryOp) and branche.op in (
                    "+", "-", "*", "/", "%", "&", "|", "^") \
                    and not _genv("V2_NO_PLIAGE_BRAS_BINOP"):
                try:
                    _tid = self._binop_promoted_type_id(branche.left, branche.right, branche.op)
                except Exception:
                    _tid = None
                bt = (IntType(nbytes=1, signed=(_tid == 2), kind="char")
                      if _tid in (2, 3) else _TYPE_ID_TO_TYPE.get(_tid))
            if not isinstance(bt, IntType):
                return node
            rt = _TYPE_ID_TO_TYPE.get(rid)
            if self.w.type_id(bt) == rid and (
                    not isinstance(rt, IntType) or rt.kind == bt.kind):
                return branche
            if not isinstance(rt, IntType):
                return node
            return Cast(target_type=copy.copy(rt), operand=branche)
        return node

    def _emit_function(self, fn: FunctionDecl) -> None:
        if not _genv("V2_NO_TERNAIRE_COND_CONSTANTE"):
            if not _genv("V2_NO_TYPE_FN_AVANT_PLIAGE"):
                self._current_fn_type = fn.type
                self._current_fn_name = fn.name
            self._plier_ternaires_cond_constante(fn.body)
        self.w.reset_function_counters()
        self._locals = {}
        self._local_statics = {}
        self._params = {}
        self._current_fn_type = fn.type
        self._current_fn_name = fn.name
        self._current_fn_body = fn.body
        self._t1_allocated = False
        self._statement_synth_types = {}
        self._call_init_ptr_wrappers: dict[int, int] = {}
        self._call_agg_buf: dict[int, tuple] = {}
        self._str_synth_cache: dict[str, int] = {}
        self._goto_labels: dict[str, int] = {}
        self._returns_seen = 0
        self._ret_t1_id = 1
        self._has_eager_t1 = False
        self._block_stack = []

        ft: FunctionType = fn.type
        return_type_id = self.w.type_id(ft.return_type)
        kind = "c"
        if "__interrupt" in fn.attributes:
            kind = "i"
        elif "__adecl" in fn.attributes:
            kind = "a"
        self._ret_agg_type = (ft.return_type
                              if self._agregat_param_cache(ft.return_type)
                              else None)
        hidden = ([ParamDecl(line=fn.line, col=fn.col, name="",
                             type=PtrType(target=ft.return_type))]
                  if self._ret_agg_type is not None else [])
        all_params = hidden + list(ft.params)
        param_type_ids = tuple(self.w.type_id(p.type) for p in all_params)
        param_is_user_ptr = tuple(
            self._is_user_ptr_type(p.type) for p in ft.params
        )
        signature_can_reuse_extern_anchor = not any(
            self._has_user_scalar_param_type(p.type) for p in ft.params
        )
        force_wrapper_first = (
            self._should_force_builtin_ptr_wrapper_first(fn)
            or self._should_force_user_ptr_wrapper_first(fn)
            or self._has_raw_fnptr_param(ft)
            or any(isinstance(p.type, EnumType) for p in ft.params)
        )
        has_struct_ptr = any(self._is_struct_ptr_type(p.type) for p in ft.params)
        has_nonconst_struct_ptr = bool(
            ft.params and self._is_nonconst_struct_ptr_type(ft.params[0].type))
        self.w.emit_fn_type_anchor(return_type_id, len(all_params),
                                    param_type_ids, kind_char=kind,
                                    param_is_user_ptr=param_is_user_ptr,
                                    use_cache=signature_can_reuse_extern_anchor,
                                    force_wrapper_first=force_wrapper_first,
                                    has_struct_ptr_param=has_struct_ptr,
                                    has_nonconst_struct_ptr_param=has_nonconst_struct_ptr,
                                    first_param_is_array=bool(
                                        ft.params
                                        and isinstance(ft.params[0].type, ArrayType)))
        def _decay_param(t):
            return PtrType(target=t.element) if isinstance(t, ArrayType) else t
        _param_type_ids = [self.w.type_id(_decay_param(p.type))
                           for p in all_params]
        body_line = fn.body.line if fn.body else fn.line
        body_col = fn.body.col if fn.body else fn.col
        self.w.emit_line(body_line, body_col)
        bid = self.w.open_block()
        self._block_stack.append(bid)
        self.w.emit_begin(fn.name)
        nargs = len(all_params)
        fn_record_id = self.w.emit_fn_record(
            fn.name, return_type_id, nargs, kind_char=kind,
        )
        def _decay(t):
            return PtrType(target=t.element) if isinstance(t, ArrayType) else t
        for p, _ptid in zip(all_params, _param_type_ids):
            pid = self.w.next_param()
            if p.name:
                self._params[p.name] = pid
            self.w.emit_param(p.name, _ptid, size=1)
        self.w.emit_global_fn_label(
            fn.name, fn_record_id,
            sclass=5 if fn.storage == "static" else 4,
        )
        self._fn_declared.add(fn.name)

        body_buf: list[str] = []
        temps_unused: list = []

        if (not isinstance(ft.return_type, VoidType)
                and self._is_single_return_simple(fn.body)
                and not self._return_needs_delayed_t1(fn.body)):
            ret_tid = self._alloc(body_buf, return_type_id)
            self._t1_allocated = True
            self._has_eager_t1 = True
            self._ret_t1_id = ret_tid

        self.w.begin_function_body(body_buf)
        self._lower_compound(fn.body, body_buf, temps_unused, emit_block=False)
        self.w.end_function_body()

        for line in body_buf:
            self.w.write(line)

        close_line = fn.body.end_line or body_line
        close_col = fn.body.end_col or (body_col + 12)
        self.w.emit_line(close_line, close_col)
        self.w.emit_end(fn.name)
        self.w.close_block(bid)
        self._block_stack.pop()

    def _natural_tac_type_id(self, e: Expr) -> Optional[int]:
        if isinstance(e, BinaryOp) and e.op not in ("&&", "||"):
            if e.op in ("==", "!=", "<", "<=", ">", ">="):
                return 16
            try:
                return self._binop_promoted_type_id(e.left, e.right, e.op)
            except Exception:
                return None
        t = self._expr_type(e)
        if isinstance(t, IntType):
            return self.w.base_type_id(t)
        return None

    _TAC_WIDTH = {TYPE_S8: 1, TYPE_U8: 1, TYPE_S16: 2, TYPE_U16: 2,
                  TYPE_INT: 2, TYPE_UINT: 2, TYPE_S32: 4, TYPE_U32: 4, 16: 2}

    def _common_arith_type_id(self, a: Optional[int], b: Optional[int]) -> Optional[int]:
        wa, wb = self._TAC_WIDTH.get(a), self._TAC_WIDTH.get(b)
        if wa is None or wb is None or wa == wb:
            return None
        if TYPE_U32 in (a, b):
            return TYPE_U32
        if TYPE_S32 in (a, b):
            return TYPE_S32
        if a in (TYPE_U16, TYPE_UINT) or b in (TYPE_U16, TYPE_UINT):
            return TYPE_UINT
        return TYPE_INT

    def _binop_promoted_type_id(self, left: Expr, right: Expr, op: str = "+") -> int:
        memo = self.__dict__.get("_memo_promu")
        if memo is None or _genv("V2_NO_MEMO_PROMU"):
            return self._binop_promoted_type_id_brut(left, right, op)
        k = (id(left), id(right), op)
        v = memo.get(k)
        if v is not None:
            return v[0]
        r = self._binop_promoted_type_id_brut(left, right, op)
        memo[k] = (r, left, right)
        return r

    def _binop_promoted_type_id_brut(self, left: Expr, right: Expr, op: str = "+") -> int:
        lt = self._expr_type(left)
        rt = self._expr_type(right)
        _ci = _genv("V2_NO_IMBRIQUE_OCTET_XO", "")
        if not (_ci == "1" or (_ci and getattr(self, "_current_fn_name", None) in _ci.split(","))):
            def _tac_t(x, t):
                if isinstance(x, BinaryOp) and (
                        (x.op in ("+", "-", "*", "/", "%") and self._is_byte_expressible(x))
                        or self._arbre_octet_xo(x)):
                    tid = self._binop_promoted_type_id(x.left, x.right, x.op)
                    if tid in (2, 3):
                        return IntType(nbytes=1, signed=(tid == 2), kind="char")
                return t
            lt, rt = _tac_t(left, lt), _tac_t(right, rt)
        if op in ("&", "|") and self._is_byte_expressible(left) and self._is_byte_expressible(right):
            _ts = lt
            if self._const_int_value(left) is not None \
                    and self._const_int_value(right) is None \
                    and not _genv("V2_NO_BITOP_OCTET_SIGNE_VARIABLE"):
                _ts = rt
            return 2 if (isinstance(_ts, IntType) and _ts.signed) else 3
        if op in ("+", "-"):
            if isinstance(lt, PtrType) and isinstance(rt, IntType):
                return self._value_type_id(lt, self._decl_attente())
            if op == "+" and isinstance(rt, PtrType) and isinstance(lt, IntType):
                return self._value_type_id(rt, self._decl_attente())
        if op == "-" and self._ptr_ou_tableau(lt) and self._ptr_ou_tableau(rt):
            return TYPE_S32
        if self._is_unsigned_int(lt, 4) or self._is_unsigned_int(rt, 4):
            return TYPE_U32
        if self._is_signed_int(lt, 4) or self._is_signed_int(rt, 4):
            return TYPE_S32
        lv = self._const_int_value(left)
        rv = self._const_int_value(right)
        if self._cast_large(left):
            lv = None
        if self._cast_large(right):
            rv = None
        if lv is not None and self._contient_enum(left):
            lv = None
        if rv is not None and self._contient_enum(right):
            rv = None
        def _fits(v, unsigned: bool) -> bool:
            return v is not None and (0 <= v <= 255 if unsigned else -128 <= v <= 127)

        l_is_lit = lv is not None
        r_is_lit = rv is not None
        if self._is_unsigned_int(lt, 1) and (self._is_unsigned_int(rt, 1)
                                             or _fits(rv, True)):
            return 3
        if l_is_lit and self._is_unsigned_int(rt, 1) and _fits(lv, True):
            return 3
        if self._is_signed_int(lt, 1) and (self._is_signed_int(rt, 1)
                                           or _fits(rv, False)):
            return 2
        if l_is_lit and self._is_signed_int(rt, 1) and _fits(lv, False):
            return 2
        if self._is_unsigned_int(lt, 2) or self._is_unsigned_int(rt, 2):
            return TYPE_UINT
        return TYPE_INT

    @staticmethod
    def _is_unsigned_int(t: Optional[Type], nbytes: int) -> bool:
        return isinstance(t, IntType) and not t.signed and t.nbytes == nbytes

    @staticmethod
    def _is_signed_int(t: Optional[Type], nbytes: int) -> bool:
        return isinstance(t, IntType) and t.signed and t.nbytes == nbytes

    def _expr_type(self, e: Expr) -> Optional[Type]:
        if isinstance(e, _ValeurAbaissee):
            return e.typ
        if isinstance(e, IntLiteral):
            if e.suffix == "UL":
                return IntType(nbytes=4, signed=False, kind="long")
            if e.suffix == "U":
                return IntType(nbytes=2, signed=False, kind="int")
            if e.suffix == "L":
                return IntType(nbytes=4, signed=True, kind="long")
            return IntType(nbytes=2, signed=True, kind="int")
        if isinstance(e, Identifier):
            sym = getattr(e, "_sym", None) or self.symtab.lookup(e.name)
            return sym.type if sym else None
        if isinstance(e, ArrayIndex):
            arr_type = self._expr_type(e.array)
            if isinstance(arr_type, ArrayType):
                return arr_type.element
            if isinstance(arr_type, PtrType):
                return arr_type.target
            return None
        if isinstance(e, UnaryOp):
            if e.op == "*":
                ptr_t = self._expr_type(e.operand)
                return ptr_t.target if isinstance(ptr_t, PtrType) else None
            if e.op == "&":
                operand_t = self._expr_type(e.operand)
                return PtrType(target=operand_t) if operand_t is not None else None
            if e.op in ("++", "--", "+", "-", "~"):
                return self._expr_type(e.operand)
            if e.op == "!":
                return IntType(nbytes=2, signed=False, kind="short")
        if isinstance(e, MemberAccess):
            struct = self._struct_of_member(e)
            if struct is not None and struct.fields:
                info = self._find_struct_field(struct, e.field)
                if info is not None:
                    return info[0].type
            return None
        if isinstance(e, Cast):
            return e.target_type
        if isinstance(e, (Assignment, Comma)) \
                and not _genv("V2_NO_TYPE_AFFECTATION"):
            return self._expr_type(e.target if isinstance(e, Assignment) else e.exprs[-1])
        if isinstance(e, Call):
            if isinstance(e.func, Identifier):
                sym = getattr(e.func, "_sym", None) or self.symtab.lookup(e.func.name)
                if sym is not None and isinstance(sym.type, FunctionType):
                    return sym.type.return_type
            return None
        if isinstance(e, BinaryOp):
            if e.op in ("&&", "||"):
                return IntType(nbytes=2, signed=False, kind="short")
            if e.op in ("<", "<=", ">", ">=", "==", "!=") \
                    and not _genv("V2_NO_TYPE_COMPARAISON"):
                return _TYPE_ID_TO_TYPE.get(TYPE_INT)
            if e.op in ("<<", ">>") and not _genv("V2_NO_TYPE_DECALAGE"):
                lt = self._expr_type(e.left)
                rt = self._expr_type(e.right)
                if isinstance(lt, IntType) and lt.nbytes == 1 \
                        and self._const_int_value(e.left) is not None \
                        and not _genv("V2_NO_DECALAGE_CST_OCTET_INT"):
                    return _TYPE_ID_TO_TYPE.get(TYPE_INT)
                gauche_4 = isinstance(lt, IntType) and lt.nbytes >= 4
                if isinstance(rt, IntType) and rt.nbytes >= 4 and not gauche_4:
                    if isinstance(lt, IntType) and lt.nbytes == 1:
                        return copy.copy(lt)
                    if isinstance(lt, IntType) and lt.nbytes == 2 and not lt.signed:
                        return copy.copy(lt)
                    return _TYPE_ID_TO_TYPE.get(TYPE_INT)
                if isinstance(lt, IntType) and lt.nbytes == 2 and lt.signed \
                        and isinstance(rt, IntType) and not rt.signed and rt.nbytes <= 2 \
                        and not _genv("V2_NO_TYPE_DECALAGE_SIGNE"):
                    return _TYPE_ID_TO_TYPE.get(TYPE_INT)
                if isinstance(lt, IntType) and lt.nbytes == 1 \
                        and isinstance(rt, IntType) and not rt.signed and rt.nbytes <= 2 \
                        and not _genv("V2_NO_TYPE_DECALAGE_OCTET"):
                    return copy.copy(lt)
            if id(e) in self._coerced_int:
                return _TYPE_ID_TO_TYPE.get(TYPE_INT)
            if e.op in ("+", "-") and not _genv("V2_NO_PTR_PLUS_TYPE"):
                lt = self._expr_type(e.left)
                rt = self._expr_type(e.right)
                if not _genv("V2_NO_TABLEAU_PLUS_TYPE"):
                    if isinstance(lt, ArrayType):
                        lt = PtrType(target=lt.element)
                    if isinstance(rt, ArrayType):
                        rt = PtrType(target=rt.element)
                if isinstance(lt, PtrType) and isinstance(rt, IntType):
                    return lt
                if e.op == "+" and isinstance(rt, PtrType) \
                        and isinstance(lt, IntType):
                    return rt
            tid = self._binop_promoted_type_id(e.left, e.right)
            return _TYPE_ID_TO_TYPE.get(tid)
        if isinstance(e, Conditional):
            then_type = self._expr_type(e.then_val)
            else_type = self._expr_type(e.else_val)
            if isinstance(then_type, IntType) and isinstance(else_type, IntType) \
                    and (then_type.nbytes == 1 or else_type.nbytes == 1) \
                    and not _genv("V2_NO_TERNAIRE_OCTET_TYPE_EXPR"):
                _to = self._ternaire_octet_xo(e)
                if _to is not None:
                    return IntType(nbytes=1, signed=(_to == 2), kind="char")
            if isinstance(then_type, IntType) and isinstance(else_type, IntType):
                if then_type.nbytes == else_type.nbytes and then_type.signed == else_type.signed:
                    return copy.copy(then_type)
                if not _genv("V2_NO_TERNAIRE_CONVERSIONS") \
                        and max(then_type.nbytes, else_type.nbytes) == 4:
                    n = max(then_type.nbytes, else_type.nbytes, 2)
                    ns = any(not t.signed and t.nbytes == n for t in (then_type, else_type))
                    return _TYPE_ID_TO_TYPE.get(
                        (TYPE_U32 if ns else TYPE_S32) if n == 4 else (TYPE_UINT if ns else TYPE_INT))
            if not _genv("V2_NO_TERNAIRE_POINTEURS"):
                def _ptr(t):
                    if isinstance(t, ArrayType):
                        return PtrType(target=t.element)
                    return t if isinstance(t, PtrType) else None
                pt, pe = _ptr(then_type), _ptr(else_type)
                if pt is not None and pe is not None:
                    cible = copy.copy(pt.target)
                    q = frozenset(getattr(pt.target, "qualifiers", frozenset())) \
                        | frozenset(getattr(pe.target, "qualifiers", frozenset()))
                    if q and hasattr(cible, "qualifiers"):
                        cible.qualifiers = q
                    return PtrType(target=cible)
                if pt is not None and self._const_int_value(e.else_val) == 0:
                    return pt
                if pe is not None and self._const_int_value(e.then_val) == 0:
                    return pe
        return None

    @staticmethod
    def _ptr_ou_tableau(t) -> bool:
        if isinstance(t, PtrType):
            return True
        return isinstance(t, ArrayType) and not _genv("V2_NO_PTRDIFF_ECHELLE")

    def _operand_needs_uint(self, e: Expr) -> bool:
        if isinstance(e, Identifier):
            sym = getattr(e, "_sym", None) or self.symtab.lookup(e.name)
            if sym is None or sym.type is None:
                return False
            t = sym.type
            if isinstance(t, IntType):
                return (not t.signed) and t.nbytes == 2
        return False

    def _alloc(self, out: list[str], type_id: int) -> int:
        tid = self.w.next_temp()
        att = getattr(self, "_decl_en_attente", None)
        if att:
            out.extend(att)
            att.clear()
        out.append(f"\tT{tid},{type_id}\n")
        return tid

    def _decl_attente(self) -> list:
        if _genv("V2_NO_DECL_SYNTH_ATTENTE"):
            return []
        if getattr(self, "_decl_en_attente", None) is None:
            self._decl_en_attente = []
        return self._decl_en_attente

    @staticmethod
    def _is_user_ptr_type(t: Type) -> bool:
        if not isinstance(t, PtrType):
            return False
        target = t.target
        if isinstance(target, (StructType, UnionType)):
            return True
        if isinstance(target, IntType) and getattr(target, "typedef_alias", None):
            return True
        if isinstance(target, VoidType) and (
            "const" in getattr(target, "qualifiers", frozenset())
            or "volatile" in getattr(target, "qualifiers", frozenset())
        ):
            return True
        return False

    @staticmethod
    def _is_struct_ptr_type(t: Type) -> bool:
        return isinstance(t, PtrType) and isinstance(t.target, (StructType, UnionType))

    @staticmethod
    def _is_nonconst_struct_ptr_type(t: Type) -> bool:
        return (isinstance(t, PtrType)
                and isinstance(t.target, (StructType, UnionType))
                and not (getattr(t.target, "qualifiers", frozenset())
                         & {"const", "volatile"}))

    @staticmethod
    def _has_user_scalar_param_type(t: Type) -> bool:
        if isinstance(t, FunctionType) and isinstance(t.return_type, PtrType):
            return False
        if isinstance(t, PtrType):
            return False
        if isinstance(t, IntType):
            return bool(getattr(t, "typedef_alias", None))
        return isinstance(t, (StructType, UnionType, ArrayType, EnumType, FunctionType))

    @staticmethod
    def _has_raw_fnptr_param(ft: FunctionType) -> bool:
        return any(
            isinstance(p.type, FunctionType)
            and isinstance(p.type.return_type, PtrType)
            and not getattr(p.type, "typedef_alias", None)
            for p in ft.params
        )

    def _should_force_extern_user_ptr_wrapper_first(self, fn: FunctionDecl) -> bool:
        ft = fn.type
        if len(ft.params) != 1 or not isinstance(ft.return_type, VoidType):
            if len(ft.params) == 2 and isinstance(ft.return_type, VoidType):
                first, second = ft.params[0].type, ft.params[1].type
                if (
                    isinstance(first, PtrType)
                    and isinstance(first.target, IntType)
                    and "const" in first.target.qualifiers
                    and getattr(first.target, "typedef_alias", None)
                    and first.target.nbytes == 1
                    and self._has_user_scalar_param_type(second)
                ):
                    return True
            return False
        param_type = ft.params[0].type
        if not isinstance(param_type, PtrType):
            return False
        target = param_type.target
        if isinstance(target, VoidType):
            quals = getattr(target, "qualifiers", frozenset())
            return not ("const" in quals or "volatile" in quals)
        if not isinstance(target, (StructType, UnionType)):
            return False
        return self.w.sizeof_type(target) <= 4

    @staticmethod
    def _should_force_builtin_ptr_wrapper_first(fn: FunctionDecl) -> bool:
        ft = fn.type
        body = fn.body
        if not isinstance(body, Compound) or body.decls:
            return False
        if len(ft.params) == 1:
            param_type = ft.params[0].type
            if not isinstance(param_type, PtrType):
                return False
            target = param_type.target
            if not isinstance(target, IntType):
                return False
            if getattr(target, "typedef_alias", None) or "volatile" in target.qualifiers:
                return False
            if len(body.stmts) != 1:
                return False
            stmt = body.stmts[0]
            if isinstance(ft.return_type, VoidType):
                if not isinstance(stmt, ExprStmt) or not isinstance(stmt.expr, Call):
                    return False
                if len(stmt.expr.args) != 1:
                    return False
                arg = stmt.expr.args[0]
                return (
                    isinstance(arg, UnaryOp)
                    and arg.op == "*"
                    and isinstance(arg.operand, Identifier)
                    and arg.operand.name == ft.params[0].name
                )
            if (isinstance(ft.return_type, IntType)
                    and ft.return_type.nbytes == 2
                    and not ft.return_type.signed
                    and target.nbytes == 2
                    and not target.signed
                    and isinstance(stmt, Return)
                    and isinstance(stmt.expr, UnaryOp)
                    and stmt.expr.op in ("++", "--")
                    and isinstance(stmt.expr.operand, UnaryOp)
                    and stmt.expr.operand.op == "*"
                    and isinstance(stmt.expr.operand.operand, Identifier)
                    and stmt.expr.operand.operand.name == ft.params[0].name):
                return True
        if (len(ft.params) == 2
                and isinstance(ft.return_type, VoidType)
                and isinstance(ft.params[0].type, PtrType)
                and isinstance(ft.params[0].type.target, IntType)
                and not getattr(ft.params[0].type.target, "typedef_alias", None)
                and "volatile" not in ft.params[0].type.target.qualifiers
                and len(body.stmts) == 1):
            stmt = body.stmts[0]
            return (
                isinstance(stmt, ExprStmt)
                and isinstance(stmt.expr, Assignment)
                and stmt.expr.op == "="
                and isinstance(stmt.expr.target, UnaryOp)
                and stmt.expr.target.op == "*"
                and isinstance(stmt.expr.target.operand, Identifier)
                and stmt.expr.target.operand.name == ft.params[0].name
                and isinstance(stmt.expr.value, Identifier)
                and stmt.expr.value.name == ft.params[1].name
            )
        return False

    @staticmethod
    def _should_force_user_ptr_wrapper_first(fn: FunctionDecl) -> bool:
        ft = fn.type
        body = fn.body
        if (len(ft.params) != 1
                or not isinstance(ft.return_type, VoidType)
                or not Codegen._is_user_ptr_type(ft.params[0].type)
                or not isinstance(body, Compound)
                or body.decls
                or len(body.stmts) < 2):
            return False
        first = body.stmts[0]
        if not isinstance(first, If):
            return False
        cond = first.cond
        if not (isinstance(cond, UnaryOp)
                and cond.op == "!"
                and isinstance(cond.operand, Identifier)
                and cond.operand.name == ft.params[0].name):
            return False
        then_stmt = first.then_body
        if not isinstance(then_stmt, Return) or then_stmt.expr is not None:
            return False
        for stmt in body.stmts[1:]:
            if not (isinstance(stmt, ExprStmt) and isinstance(stmt.expr, Assignment)):
                return False
            expr = stmt.expr
            if not (expr.op == "="
                    and isinstance(expr.target, MemberAccess)
                    and expr.target.arrow
                    and isinstance(expr.target.obj, Identifier)
                    and expr.target.obj.name == ft.params[0].name
                    and isinstance(expr.value, IntLiteral)
                    and expr.value.value == 0):
                return False
        return True

    def _find_struct_field(self, struct_type: StructType, field_name: str):
        if not struct_type.fields:
            return None
        if isinstance(struct_type, UnionType) and not os.environ.get(
                "V2_NO_UNION_OFFSET0"):
            f = next((f for f in struct_type.fields if f.name == field_name),
                     None)
            return (f, 0) if f is not None else None
        offset = 0
        for f in struct_type.fields:
            sz = self.w.sizeof_type(f.type)
            align = min(sz, 2) if sz > 0 else 1
            if align > 0 and offset % align != 0:
                offset += align - (offset % align)
            if f.name == field_name:
                return (f, offset)
            if align > 0 and sz % align != 0:
                sz += align - (sz % align)
            offset += sz
        return None

    def _struct_of_member(self, ma: MemberAccess) -> Optional[StructType]:
        obj_type = self._expr_type(ma.obj)
        if ma.arrow:
            if isinstance(obj_type, PtrType):
                obj_type = obj_type.target
        if isinstance(obj_type, (StructType, UnionType)):
            if obj_type.fields is None and obj_type.tag:
                tag_sym = self.symtab.lookup_tag(obj_type.tag)
                if tag_sym is not None and isinstance(
                    tag_sym.type, (StructType, UnionType)
                ):
                    return tag_sym.type
            return obj_type
        return None

    def _member_container_quals(self, ma: MemberAccess) -> frozenset:
        obj_type = self._expr_type(ma.obj)
        if ma.arrow and isinstance(obj_type, PtrType):
            obj_type = obj_type.target
        return getattr(obj_type, "qualifiers", frozenset())

    @staticmethod
    def _is_single_return_simple(body: Compound) -> bool:
        if body.decls:
            return False
        if len(body.stmts) != 1:
            return False
        s = body.stmts[0]
        return isinstance(s, Return)

    @staticmethod
    def _return_needs_delayed_t1(body: Compound) -> bool:
        if not Codegen._is_single_return_simple(body):
            return False
        ret = body.stmts[0]
        expr = ret.expr if isinstance(ret, Return) else None
        return Codegen._expr_has_synthetic_volatile_cast(expr)

    @staticmethod
    def _expr_has_synthetic_volatile_cast(e: Optional[Expr]) -> bool:
        if e is None:
            return False
        if isinstance(e, Cast):
            return (
                isinstance(e.target_type, PtrType)
                and isinstance(e.target_type.target, IntType)
                and "volatile" in getattr(e.target_type.target, "qualifiers", frozenset())
            )
        if isinstance(e, ArrayIndex):
            return (
                isinstance(e.array, Cast)
                and isinstance(e.array.target_type, PtrType)
                and isinstance(e.array.target_type.target, IntType)
                and "volatile" in getattr(e.array.target_type.target, "qualifiers", frozenset())
            )
        if isinstance(e, UnaryOp):
            return Codegen._expr_has_synthetic_volatile_cast(e.operand)
        if isinstance(e, BinaryOp):
            return (Codegen._expr_has_synthetic_volatile_cast(e.left)
                    or Codegen._expr_has_synthetic_volatile_cast(e.right))
        if isinstance(e, Assignment):
            return (Codegen._expr_has_synthetic_volatile_cast(e.target)
                    or Codegen._expr_has_synthetic_volatile_cast(e.value))
        if isinstance(e, Call):
            return (Codegen._expr_has_synthetic_volatile_cast(e.func)
                    or any(Codegen._expr_has_synthetic_volatile_cast(a) for a in e.args))
        if isinstance(e, Conditional):
            return (Codegen._expr_has_synthetic_volatile_cast(e.cond)
                    or Codegen._expr_has_synthetic_volatile_cast(e.then_val)
                    or Codegen._expr_has_synthetic_volatile_cast(e.else_val))
        return False

    def _predeclare_synthetic_volatile_types(self, e: Optional[Expr], out: list[str]) -> None:
        if e is None:
            return
        if isinstance(e, Cast):
            if (isinstance(e.target_type, PtrType)
                    and self._uses_synthetic_volatile_type(e.target_type.target)
                    and self._should_use_synthetic_volatile_type(e.target_type.target)):
                self._synthetic_type_id(e.target_type, out)
            self._predeclare_synthetic_volatile_types(e.operand, out)
            return
        if isinstance(e, UnaryOp):
            self._predeclare_synthetic_volatile_types(e.operand, out)
            return
        if isinstance(e, BinaryOp):
            self._predeclare_synthetic_volatile_types(e.left, out)
            self._predeclare_synthetic_volatile_types(e.right, out)
            return
        if isinstance(e, ArrayIndex):
            arr_type = self._expr_type(e.array)
            if isinstance(arr_type, PtrType) and self._uses_synthetic_volatile_type(arr_type.target):
                self._synthetic_type_id(arr_type.target, out)
                self._synthetic_type_id(arr_type, out)
            self._predeclare_synthetic_volatile_types(e.array, out)
            self._predeclare_synthetic_volatile_types(e.index, out)
            return
        if isinstance(e, Assignment):
            self._predeclare_synthetic_volatile_types(e.target, out)
            self._predeclare_synthetic_volatile_types(e.value, out)
            return
        if isinstance(e, Conditional):
            self._predeclare_synthetic_volatile_types(e.cond, out)
            self._predeclare_synthetic_volatile_types(e.then_val, out)
            self._predeclare_synthetic_volatile_types(e.else_val, out)
            return
        if isinstance(e, Call):
            self._predeclare_synthetic_volatile_types(e.func, out)
            for arg in e.args:
                self._predeclare_synthetic_volatile_types(arg, out)

    @staticmethod
    def _body_has_return(body: Compound) -> bool:
        for s in body.stmts:
            if Codegen._stmt_has_return(s):
                return True
        return False

    @staticmethod
    def _stmt_has_return(s: Stmt) -> bool:
        if isinstance(s, Return):
            return True
        if isinstance(s, Compound):
            return Codegen._body_has_return(s)
        if isinstance(s, If):
            return (Codegen._stmt_has_return(s.then_body)
                    or (s.else_body is not None and Codegen._stmt_has_return(s.else_body)))
        if isinstance(s, (While, DoWhile, For, Switch, Case, Default, Label)):
            return Codegen._stmt_has_return(getattr(s, "body", None))
        return False

    def _lower_compound(
        self,
        c: Compound,
        out: list[str],
        temps: list,
        *,
        emit_block: bool,
    ) -> None:
        needs_scope_block = emit_block and any(isinstance(d, VarDecl) for d in c.decls)
        _masques = None
        if needs_scope_block and not _genv("V2_NO_PORTEE_BLOC"):
            _absent = object()
            _masques = [(d.name, self._locals.get(d.name, _absent),
                         self._local_statics.get(d.name, _absent))
                        for d in c.decls if isinstance(d, VarDecl)]
        if needs_scope_block:
            bid = self.w.next_block_id()
            self._block_stack.append(bid)
            if c.line and c.col:
                out.append(f"LINE,{c.line},{c.col}\n")
            out.append(f"{{,{bid}\n")
        for d in c.decls:
            if isinstance(d, VarDecl):
                self._lower_local_decl(d, out, temps)
        for s in c.stmts:
            self._lower_stmt_preserve_synth(s, out, temps)
        if needs_scope_block:
            if c.end_line and c.end_col:
                out.append(f"LINE,{c.end_line},{c.end_col}\n")
            out.append(f"}},{bid}\n")
            self._block_stack.pop()
        if _masques:
            for _n, _l, _s in reversed(_masques):
                for _tab, _v in ((self._locals, _l), (self._local_statics, _s)):
                    if _v is _absent:
                        _tab.pop(_n, None)
                    else:
                        _tab[_n] = _v

    def _ptr_local_has_computed_assign(self, name: str) -> bool:
        body = getattr(self, "_current_fn_body", None)
        if body is None:
            return False
        found = [False]

        def is_copy_or_addr(v):
            return (isinstance(v, Identifier)
                    or (isinstance(v, UnaryOp) and v.op == "&"))

        def visit(node):
            if found[0] or node is None:
                return
            if (isinstance(node, Assignment) and node.op == "="
                    and isinstance(node.target, Identifier)
                    and node.target.name == name
                    and not is_copy_or_addr(node.value)):
                found[0] = True
                return
            children = getattr(node, "__dict__", None)
            if not children:
                return
            for v in children.values():
                if isinstance(v, list):
                    for it in v:
                        visit(it)
                elif hasattr(v, "__dict__"):
                    visit(v)

        visit(body)
        return found[0]

    @staticmethod
    def _init_is_call_result(init: Optional[Expr]) -> bool:
        if isinstance(init, Call):
            return any(
                not isinstance(a, (IntLiteral, CharLiteral)) for a in init.args
            )
        if isinstance(init, Conditional):
            return (Codegen._init_is_call_result(init.then_val)
                    and Codegen._init_is_call_result(init.else_val))
        return False

    def _lower_local_decl(self, vd: VarDecl, out: list[str], temps: list) -> None:
        if vd.storage == "static":
            self._lower_local_static_decl(vd, out, temps)
            return
        if isinstance(vd.type, ArrayType) and isinstance(vd.init, InitList) \
                and self._agregat_struct(vd.type):
            vd.init = self._accolades(vd.type, vd.init)
        if (isinstance(vd.type, ArrayType) and vd.type.size is None
                and isinstance(vd.init, (InitList, StringLiteral))):
            n = (len(vd.init.value) + 1 if isinstance(vd.init, StringLiteral)
                 else len(vd.init.values))
            inc_id = self.w.next_synthetic_decl_id()
            inc_ptr = self.w.next_synthetic_decl_id()
            out.append(f"\t{inc_id},a,{self.w.type_id(vd.type.element)},1,-1\n")
            out.append(f"\t{inc_ptr},p,{inc_id},1\n")
            vd = VarDecl(name=vd.name, type=ArrayType(element=vd.type.element,
                                                       size=IntLiteral(value=n)),
                         storage=vd.storage, init=vd.init, is_param=vd.is_param)
        if (isinstance(vd.type, ArrayType) and isinstance(vd.type.size, IntLiteral)
                and vd.init is None
                and not self.w.type_perm_utilisable(self.w._type_key(vd.type))):
            arr_id = self.w.next_synthetic_decl_id()
            ptr_id = self.w.next_synthetic_decl_id()
            elem_type_id = self.w.type_id(vd.type.element)
            out.append(f"\t{arr_id},a,{elem_type_id},1,{vd.type.size.value}\n")
            out.append(f"\t{ptr_id},p,{arr_id},1\n")
            iid = self.w.next_local()
            self._locals[vd.name] = iid
            out.append(f'\tI{iid},"{vd.name}",{arr_id},1,{self._block_stack[-1]}\n')
            return
        _perm = self.w.type_perm_utilisable(self.w._type_key(vd.type))
        if (isinstance(vd.type, ArrayType) and isinstance(vd.type.size, IntLiteral)
                and isinstance(vd.init, (InitList, StringLiteral))
                and (not _perm or not _genv("V2_NO_TABLEAU_LOCAL_PERM"))):
            elem_type_id = self.w.type_id(vd.type.element)
            count = vd.type.size.value
            if _perm:
                arr_id = self.w.type_id(vd.type)
            else:
                arr_id = self.w.next_synthetic_decl_id()
                ptr_id = self.w.next_synthetic_decl_id()
                out.append(f"\t{arr_id},a,{elem_type_id},1,{count}\n")
                out.append(f"\t{ptr_id},p,{arr_id},1\n")
            iid = self.w.next_local()
            self._locals[vd.name] = iid
            out.append(f'\tI{iid},"{vd.name}",{arr_id},1,{self._block_stack[-1]}\n')
            cst_id = self.w.next_synthetic_decl_id()
            cptr_id = self.w.next_synthetic_decl_id()
            out.append(f"\t{cst_id},c,{arr_id}\n")
            out.append(f"\t{cptr_id},p,{cst_id},1\n")
            sid = self.w.next_static()
            out.append(f'\tS{sid},"",{cst_id},3,1,3,3\n')
            if isinstance(vd.init, StringLiteral):
                self._emit_global_string_array_init(vd.init, count)
                _ecrit = len(vd.init.value) + (0 if count == len(vd.init.value) else 1)
                if count > _ecrit:
                    self.w.write(f"\t,r{count - _ecrit}\n")
            else:
                self._emit_static_scalar_lines(vd.type.element, vd.init.values)
            tid = self._alloc(out, arr_id)
            out.append(f"=,I{iid},S{sid},T{tid}\n")
            return
        type_id = self._value_type_id(vd.type, out)
        if (isinstance(vd.type, (StructType, UnionType))
                and getattr(vd.type, "typedef_alias", None)
                and vd.type.typedef_alias in self.w._typedef_name_to_id
                and not (getattr(vd.type, "qualifiers", frozenset())
                         & {"const", "volatile"})):
            type_id = self.w._typedef_name_to_id[vd.type.typedef_alias]
        if (isinstance(vd.type, PtrType)
                and self._uses_synthetic_volatile_type(vd.type.target)
                and self._should_use_synthetic_volatile_type(vd.type.target)):
            self._synthetic_type_id(PtrType(target=vd.type), out)
        if vd.storage == "extern":
            out.append(
                f'\t@_{vd.name},"{vd.name}",{type_id},6,1,3,2\n'
            )
            return
        iid = self.w.next_local()
        self._locals[vd.name] = iid
        addr_array_init = (
            isinstance(vd.init, UnaryOp)
            and vd.init.op == "&"
            and isinstance(vd.init.operand, ArrayIndex)
        )
        if addr_array_init and isinstance(vd.type, PtrType) and isinstance(vd.type.target, StructType):
            synth_id = self.w.next_synthetic_decl_id()
            out.append(f"\t{synth_id},p,{self.w.type_id(vd.type)},1\n")
        elif (isinstance(vd.type, PtrType) and type_id < 40000
                and type_id not in self._call_init_ptr_wrappers
                and (self._init_is_call_result(vd.init)
                     or (isinstance(vd.init, BinaryOp) and vd.init.op in ("+", "-")
                         and self._ptr_const_value(vd.init.left) is not None))):
            wid = self.w.next_synthetic_decl_id()
            out.append(f"\t{wid},p,{type_id},1\n")
            self._call_init_ptr_wrappers[type_id] = wid
        elif (isinstance(vd.type, PtrType) and vd.init is None
                and vd.storage not in ("extern", "static")
                and type_id < 40000
                and type_id not in self._call_init_ptr_wrappers
                and self._ptr_local_has_computed_assign(vd.name)):
            wid = self.w.next_synthetic_decl_id()
            out.append(f"\t{wid},p,{type_id},1\n")
            self._call_init_ptr_wrappers[type_id] = wid
        out.append(f'\tI{iid},"{vd.name}",{type_id},1,{self._block_stack[-1]}\n')
        _ts = self._type_concret(vd.type)
        if isinstance(_ts, (StructType, UnionType)) and isinstance(vd.init, InitList) \
                and not _genv("V2_NO_STRUCT_LOCALE_INIT"):
            base_id = self.w.type_id(_ts)
            cst_id = self.w.next_synthetic_decl_id()
            cptr_id = self.w.next_synthetic_decl_id()
            out.append(f"\t{cst_id},c,{base_id}\n")
            out.append(f"\t{cptr_id},p,{cst_id},1\n")
            sid = self.w.next_static()
            out.append(f'\tS{sid},"",{cst_id},3,1,3,3\n')
            pending: list = []
            self._emit_struct_static_init(_ts, self._accolades(_ts, vd.init), pending)
            self._emit_pending_strings(pending)
            tid = self._alloc(out, base_id)
            out.append(f"=,I{iid},S{sid},T{tid}\n")
            return
        if (addr_array_init and isinstance(vd.type, PtrType)
                and isinstance(vd.type.target, StructType)
                and "const" in getattr(vd.type.target, "qualifiers", frozenset())):
            arr = vd.init.operand.array
            if isinstance(arr, MemberAccess):
                st = self._struct_of_member(arr)
                fi = (self._find_struct_field(st, arr.field)
                      if st and st.fields else None)
                cq = self._member_container_quals(arr)
                if fi is not None and (cq & {"const", "volatile"}):
                    fdecl, _off = fi
                    elem = (fdecl.type.element
                            if isinstance(fdecl.type, ArrayType) else None)
                    if elem is not None and not (
                            getattr(elem, "qualifiers", frozenset())
                            & {"const", "volatile"}):
                        _ch = "c" if "const" in cq else "v"
                        self.w.emit_user_ptr_wrapper(
                            self.w._qual_wrapper_of_id(
                                self.w.type_id(elem), _ch))
        if vd.init is not None:
            if isinstance(vd.init, IntLiteral):
                tmp = self._lower_int_lit(
                    vd.init,
                    force_prefix=self._literal_prefix_for(vd.type),
                )
            elif isinstance(vd.type, IntType):
                if (isinstance(vd.init, UnaryOp) and vd.init.op == "*") or self._expr_has_synthetic_volatile_cast(vd.init):
                    self._predeclare_synthetic_volatile_types(vd.init, out)
                tag_id = self._ensure_t1_or_alloc(vd.type, out)
                if (self._is_u16_cast_of_binop(vd.init)
                        and self._arith_chain_all_u16_leaves(vd.init.operand)
                        and not vd.type.signed and vd.type.nbytes == 2):
                    t_cast = self._alloc(out, TYPE_U16)
                    t_inner = self._alloc(out, TYPE_UINT)
                    self._lower_arith_tree_into(vd.init.operand, t_inner, TYPE_UINT, out, temps)
                    out.append(f"=,T{t_cast},T{t_inner},T{t_cast}\n")
                    tmp = _ExprResult(value=f"T{t_cast}", type_tag=f"T{t_cast}")
                elif (isinstance(vd.init, Cast)
                        and isinstance(vd.init.target_type, IntType)
                        and vd.init.target_type.nbytes == 2
                        and not vd.init.target_type.signed
                        and isinstance(vd.init.operand, BinaryOp)
                        and vd.init.operand.op in ("/", "%")
                        and self._arith_chain_all_u16_leaves(vd.init.operand)
                        and not vd.type.signed and vd.type.nbytes == 2):
                    t_cast = self._alloc(out, TYPE_U16)
                    inner = self._lower_binop(vd.init.operand, out, temps)
                    out.append(f"=,T{t_cast},{inner.value},T{t_cast}\n")
                    tmp = _ExprResult(value=f"T{t_cast}", type_tag=f"T{t_cast}")
                elif (self._is_u16_cast_of_binop(vd.init)
                        and self._arith_chain_uint_promoting(vd.init.operand)
                        and not vd.type.signed and vd.type.nbytes == 2):
                    t_cast = self._alloc(out, TYPE_U16)
                    t_inner = self._alloc(out, TYPE_UINT)
                    self._lower_arith_tree_into(vd.init.operand, t_inner,
                                                TYPE_UINT, out, temps)
                    out.append(f"=,T{t_cast},T{t_inner},T{t_cast}\n")
                    tmp = _ExprResult(value=f"T{t_cast}", type_tag=f"T{t_cast}")
                elif (isinstance(vd.init, Cast)
                        and isinstance(vd.init.target_type, IntType)
                        and vd.init.target_type.nbytes == 2
                        and vd.init.target_type.signed
                        and isinstance(vd.init.operand, BinaryOp)
                        and vd.init.operand.op in ("+", "-", "*", "/", "%")
                        and vd.type.nbytes == 2 and vd.type.signed):
                    t_cast = self._alloc(out, TYPE_S16)
                    if self._octet_survit_xo(vd.init.operand) \
                            and not _genv("V2_NO_CAST_S16_OCTET_XO"):
                        inner = self._lower_binop(vd.init.operand, out, temps)
                    else:
                        inner = self._lower_binop(vd.init.operand, out, temps,
                                                  force_promoted_type_id=TYPE_INT)
                    out.append(f"=,T{t_cast},{inner.value},T{t_cast}\n")
                    tmp = _ExprResult(value=f"T{t_cast}", type_tag=f"T{t_cast}")
                elif (isinstance(vd.init, Cast)
                        and isinstance(vd.init.target_type, IntType)
                        and vd.init.target_type.nbytes == 2
                        and vd.init.target_type.signed
                        and isinstance(vd.init.operand, Conditional)
                        and vd.type.nbytes == 2 and vd.type.signed):
                    t_cast = self._alloc(out, TYPE_S16)
                    inner = self._lower_expr(vd.init.operand, out, temps)
                    out.append(f"=,T{t_cast},{inner.value},T{t_cast}\n")
                    tmp = _ExprResult(value=f"T{t_cast}", type_tag=f"T{t_cast}")
                elif (vd.type.nbytes == 1 and isinstance(vd.init, BinaryOp)
                        and vd.init.op in ("+", "-", "*", "/", "%")
                        and self._is_byte_expressible(vd.init)):
                    byte_id = TYPE_U8 if not vd.type.signed else TYPE_S8
                    tmp = self._lower_binop(vd.init, out, temps,
                                            force_promoted_type_id=byte_id)
                elif (vd.type.nbytes >= 2 and isinstance(vd.init, BinaryOp)
                        and vd.init.op in ("+", "-", "*", "/", "%", "<<", ">>")
                        and not self._octet_survit_xo(vd.init)
                        and self._binop_promoted_type_id(
                            vd.init.left, vd.init.right, vd.init.op) in (2, 3)):
                    tmp = self._lower_binop(vd.init, out, temps,
                                            force_promoted_type_id=TYPE_INT)
                elif (vd.type.nbytes in (1, 2) and isinstance(vd.init, Conditional)
                        and self._is_simple_int_lit_expr(vd.init.then_val)
                        and self._is_simple_int_lit_expr(vd.init.else_val)):
                    if vd.type.nbytes == 1:
                        self._ternary_target_type_id = (
                            TYPE_U8 if not vd.type.signed else TYPE_S8)
                    else:
                        self._ternary_target_type_id = self.w.base_type_id(vd.type)
                    try:
                        tmp = self._lower_expr(vd.init, out, temps)
                    finally:
                        self._ternary_target_type_id = None
                else:
                    self._pending_direct_scalar_value = isinstance(vd.init, BinaryOp)
                    try:
                        tmp = self._lower_expr(vd.init, out, temps)
                    finally:
                        self._pending_direct_scalar_value = False
                out.append(f"=,I{iid},{tmp.value},T{tag_id}\n")
                return
            elif isinstance(vd.init, Call):
                tag_id = self._alloc(out, self.w.base_type_id(vd.type))
                if not self._t1_allocated:
                    self._t1_allocated = True
                tmp = self._lower_expr(vd.init, out, temps)
                out.append(f"=,I{iid},{tmp.value},T{tag_id}\n")
                return
            elif addr_array_init:
                tag_id = self._ensure_t1_or_alloc(vd.type, out)
                tmp = self._lower_expr(vd.init, out, temps)
                out.append(f"=,I{iid},{tmp.value},T{tag_id}\n")
                return
            elif isinstance(vd.init, Cast):
                const_val = None
                if (isinstance(vd.type, PtrType)
                        and isinstance(vd.init.target_type, PtrType)):
                    const_val = self._ptr_const_value(vd.init)
                tag_id = self._ensure_t1_or_alloc(vd.type, out)
                if const_val is not None:
                    out.append(
                        f"=,I{iid},#LU{const_val & 0xffffffff},T{tag_id}\n"
                    )
                else:
                    tmp = self._lower_expr(vd.init, out, temps)
                    out.append(f"=,I{iid},{tmp.value},T{tag_id}\n")
                return
            elif isinstance(vd.init, UnaryOp) and vd.init.op == "*":
                self._predeclare_synthetic_volatile_types(vd.init, out)
                tag_id = self._ensure_t1_or_alloc(vd.type, out)
                tmp = self._lower_expr(vd.init, out, temps)
                out.append(f"=,I{iid},{tmp.value},T{tag_id}\n")
                return
            elif isinstance(vd.init, ArrayIndex):
                tag_id = self._ensure_t1_or_alloc(vd.type, out)
                tmp = self._lower_expr(vd.init, out, temps)
                out.append(f"=,I{iid},{tmp.value},T{tag_id}\n")
                return
            elif isinstance(vd.type, PtrType):
                tag_id = self._ensure_t1_or_alloc(vd.type, out)
                tmp = self._lower_expr(vd.init, out, temps)
                out.append(f"=,I{iid},{tmp.value},T{tag_id}\n")
                return
            else:
                tmp = self._lower_expr(vd.init, out, temps)
            if tmp.type_tag == "T1":
                tag_id = self._ensure_t1_or_alloc(vd.type, out)
                tag = f"T{tag_id}"
            else:
                tag = tmp.type_tag
            out.append(f"=,I{iid},{tmp.value},{tag}\n")

    @staticmethod
    def _static_init_prefix(t: Optional[Type]) -> str:
        nb = getattr(t, "nbytes", 2)
        return {1: "c", 2: "s", 4: "l"}.get(nb, "s")

    def _lower_local_static_decl(self, vd: VarDecl, out: list[str], temps: list) -> None:
        if isinstance(vd.type, IntType):
            type_id = self.w.type_id(vd.type)
            sid = self.w.next_static()
            label = f"S{sid}"
            self._local_statics[vd.name] = label
            out.append(f'\t{label},"{vd.name}",{type_id},3,1,3,1\n')
            val = (self._static_init_scalar_value(vd.init)
                   if vd.init is not None else 0)
            out.append(f"\t,{self._static_init_prefix(vd.type)}{val}\n")
            return
        if isinstance(vd.type, PtrType) \
                and not _genv("V2_NO_STATIC_LOCAL_PTR"):
            val = (self._static_init_scalar_value(vd.init)
                   if vd.init is not None else 0)
            if val == 0:
                type_id = self.w.type_id(vd.type)
                sid = self.w.next_static()
                label = f"S{sid}"
                self._local_statics[vd.name] = label
                out.append(f'\t{label},"{vd.name}",{type_id},3,1,3,2\n')
                return
        if type(vd.type).__name__ == "StructType" and vd.init is None \
                and not _genv("V2_NO_STATIC_LOCAL_STRUCT"):
            type_id = self.w.type_id(vd.type)
            sid = self.w.next_static()
            label = f"S{sid}"
            self._local_statics[vd.name] = label
            out.append(f'\t{label},"{vd.name}",{type_id},3,1,3,2\n')
            return
        if not isinstance(vd.type, ArrayType):
            raise CodegenError(f"unsupported local static type {type(vd.type).__name__}")
        if isinstance(vd.init, StringLiteral):
            elem_id = self.w.type_id(vd.type.element)
            esc = _z_tac(vd.init.value)
            if isinstance(vd.type.size, IntLiteral):
                length = vd.type.size.value
                incomplete = False
            else:
                length = len(vd.init.value) + 1
                incomplete = True
            if incomplete:
                inc_arr = self.w.next_synthetic_decl_id()
                inc_ptr = self.w.next_synthetic_decl_id()
                out.append(f"\t{inc_arr},a,{elem_id},1,-1\n")
                out.append(f"\t{inc_ptr},p,{inc_arr},1\n")
            arr_id = self.w.next_synthetic_decl_id()
            ptr_id = self.w.next_synthetic_decl_id()
            out.append(f"\t{arr_id},a,{elem_id},1,{length}\n")
            out.append(f"\t{ptr_id},p,{arr_id},1\n")
            sid = self.w.next_static()
            label = f"S{sid}"
            self._local_statics[vd.name] = label
            out.append(f'\t{label},"{vd.name}",{arr_id},3,1,3,3\n')
            directive = "S" if (not incomplete and length == len(vd.init.value)) else "Z"
            out.append(f'\t,{directive}{esc}\n')
            return
        if vd.init is None and not _genv("V2_NO_STATIQUE_LOCALE_BSS"):
            n = self._const_int_value(vd.type.size) \
                if vd.type.size is not None else None
            if n is not None:
                elem_id = self.w.type_id(vd.type.element)
                arr_id = self.w.next_synthetic_decl_id()
                ptr_id = self.w.next_synthetic_decl_id()
                out.append(f"\t{arr_id},a,{elem_id},1,{n}\n")
                out.append(f"\t{ptr_id},p,{arr_id},1\n")
                sid = self.w.next_static()
                label = f"S{sid}"
                self._local_statics[vd.name] = label
                out.append(f'\t{label},"{vd.name}",{arr_id},3,1,3,2\n')
                return
        if not isinstance(vd.init, InitList):
            raise CodegenError(f"unsupported local static init {type(vd.init).__name__}")
        if not isinstance(vd.type.size, IntLiteral) \
                and not _genv("V2_NO_STATIQUE_LOCALE_BORNE"):
            if vd.type.size is None:
                if self._agregat_struct(vd.type.element):
                    vd.init = self._accolades(vd.type, vd.init)
                n = len(vd.init.values)
                el = self._type_concret(vd.type.element)
                if isinstance(el, ArrayType) and vd.init.values and not any(
                        isinstance(v, (InitList, StringLiteral)) for v in vd.init.values):
                    feuilles, t = 1, el
                    while isinstance(t, ArrayType):
                        feuilles *= self._const_int_value(t.size) or 1
                        t = self._type_concret(t.element)
                    n = -(-n // feuilles)
            else:
                n = self._const_int_value(vd.type.size)
            if n is not None:
                vd = VarDecl(name=vd.name, type=ArrayType(element=vd.type.element,
                                                           size=IntLiteral(value=n)),
                             storage=vd.storage, init=vd.init, is_param=vd.is_param)
        if not isinstance(vd.type.size, IntLiteral):
            raise CodegenError("local static array requires a constant size")
        if isinstance(vd.type.element, ArrayType) \
                and not _genv("V2_NO_STATIQUE_LOCALE_MULTIDIM"):
            elem_type_id = self.w.type_id(vd.type.element)
            arr_id = self.w.next_synthetic_decl_id()
            ptr_id = self.w.next_synthetic_decl_id()
            out.append(f"\t{arr_id},a,{elem_type_id},1,{vd.type.size.value}\n")
            out.append(f"\t{ptr_id},p,{arr_id},1\n")
            sid = self.w.next_static()
            label = f"S{sid}"
            self._local_statics[vd.name] = label
            out.append(f'\t{label},"{vd.name}",{arr_id},3,1,3,'
                       f'{self._seg_init(vd.type)}\n')
            self.w.write = out.append
            try:
                self._emit_static_scalar_lines(vd.type.element, vd.init.values)
                self._completer_tableau(vd.type, vd.init)
            finally:
                del self.w.write
            return
        values = [self._static_init_scalar_value(v) for v in vd.init.values]
        arr_id = self.w.next_synthetic_decl_id()
        ptr_id = self.w.next_synthetic_decl_id()
        elem_type_id = self.w.type_id(vd.type.element)
        out.append(f"\t{arr_id},a,{elem_type_id},1,{vd.type.size.value}\n")
        out.append(f"\t{ptr_id},p,{arr_id},1\n")
        sid = self.w.next_static()
        label = f"S{sid}"
        self._local_statics[vd.name] = label
        seg = 3 if ("const" in getattr(vd.type.element, "qualifiers", frozenset())) else 1
        out.append(f'\t{label},"{vd.name}",{arr_id},3,1,3,{seg}\n')
        if values:
            prefix = self._static_init_prefix(vd.type.element)
            for i in range(0, len(values), 8):
                chunk = values[i:i + 8]
                rest = ",".join(str(v) for v in chunk[1:])
                suffix = f",{rest}" if rest else ""
                out.append(f"\t,{prefix}{chunk[0]}{suffix}\n")

    def _static_init_scalar_value(self, e: Expr) -> int:
        if isinstance(e, CharLiteral):
            return e.value
        if isinstance(e, InitList) and len(e.values) == 1:
            return self._static_init_scalar_value(e.values[0])
        v = self._const_int_value(e)
        if v is not None:
            return v
        raise CodegenError(f"unsupported static initializer element {type(e).__name__}")

    def _static_ptr_item(self, e: Expr) -> str:
        cv = self._const_int_value(e)
        if cv is None:
            cv = self._ptr_const_value(e)
        if cv is not None:
            return str(cv)
        if isinstance(e, BinaryOp) and e.op in ("+", "-") \
                and not _genv("V2_NO_INIT_ADRESSE_DECALEE"):
            base, k = e.left, self._const_int_value(e.right)
            if k is None and e.op == "+":
                base, k = e.right, self._const_int_value(e.left)
            if k is not None:
                t = self._expr_type(base)
                if isinstance(base, UnaryOp) and base.op == "&":
                    t = PtrType(target=self._expr_type(base.operand))
                elem = t.element if isinstance(t, ArrayType) else (
                    t.target if isinstance(t, PtrType) else None)
                if elem is not None:
                    off = k * self.w.sizeof_type(elem)
                    if e.op == "-":
                        off = -off
                    nom = "_" + self._static_sym_ref_name(base)
                    return f"{off}+{nom}" if off else nom
        if isinstance(e, UnaryOp) and e.op == "&" \
                and not isinstance(e.operand, Identifier) \
                and not _genv("V2_NO_INIT_ADRESSE_ELEMENT"):
            r = self._static_lvalue_addr(e.operand)
            if r is not None:
                return f"{r[1]}+_{r[0]}"
        return "_" + self._static_sym_ref_name(e)

    def _static_lvalue_addr(self, e: Expr):
        if isinstance(e, Identifier):
            return (e.name, 0)
        if isinstance(e, ArrayIndex):
            t = self._expr_type(e.array)
            k = self._const_int_value(e.index)
            if not isinstance(t, ArrayType) or k is None:
                return None
            r = self._static_lvalue_addr(e.array)
            if r is None:
                return None
            return (r[0], r[1] + k * self.w.sizeof_type(t.element))
        if isinstance(e, MemberAccess) and not e.arrow:
            st = self._struct_of_member(e)
            if st is None:
                return None
            fo = self._find_struct_field(st, e.field)
            r = self._static_lvalue_addr(e.obj)
            if fo is None or r is None:
                return None
            return (r[0], r[1] + fo[1])
        return None

    @staticmethod
    def _seg_init(t) -> int:
        if _genv("V2_NO_SEG_DONNEES_INIT"):
            return 3
        while isinstance(t, ArrayType):
            t = t.element
        if isinstance(t, FunctionType) and getattr(t, "_est_pointeur", False) \
                and "const" in getattr(t.return_type, "qualifiers", frozenset()):
            return 3
        return 3 if "const" in getattr(t, "qualifiers", frozenset()) else 1

    @staticmethod
    def _static_sym_ref_name(e: Expr) -> str:
        if isinstance(e, UnaryOp) and e.op == "&" and isinstance(e.operand, Identifier):
            return e.operand.name
        if isinstance(e, Identifier):
            return e.name
        raise CodegenError(
            f"unsupported static pointer initializer {type(e).__name__}")

    def _emit_global_array_init(self, arr_type: ArrayType, init: Expr) -> None:
        if not isinstance(init, InitList):
            raise CodegenError(f"unsupported global array init {type(init).__name__}")
        elem = arr_type.element
        if isinstance(elem, PtrType) or self._est_ptr_fonction(elem):
            pending_strings: list[tuple[int, str]] = []
            self._emit_static_ptr_list(init.values, pending_strings)
            self._completer_tableau(arr_type, init)
            self._emit_pending_strings(pending_strings)
            return
        if isinstance(elem, StructType):
            pending_strings = []
            for el in init.values:
                self._emit_struct_static_init(elem, el, pending_strings)
            self._completer_tableau(arr_type, init)
            self._emit_pending_strings(pending_strings)
            return
        pending_strings = []
        self._emit_static_scalar_lines(elem, init.values, pending_strings)
        self._completer_tableau(arr_type, init)
        self._emit_pending_strings(pending_strings)

    def _type_concret(self, t):
        for _ in range(8):
            if isinstance(t, TypedefRef):
                s = self.symtab.lookup(t.name)
                t = getattr(s, "type", None)
                continue
            break
        return t

    def _agregat_struct(self, t) -> bool:
        t = self._type_concret(t)
        while isinstance(t, ArrayType):
            t = self._type_concret(t.element)
        return isinstance(t, (StructType, UnionType))

    def _accolades(self, t, init):
        if not isinstance(init, InitList) or _genv("V2_NO_ELISION_ACCOLADES"):
            return init
        vals, _i = self._remplir_accolades(self._type_concret(t), init.values, 0)
        return InitList(values=vals)

    def _remplir_accolades(self, t, items, i):
        if isinstance(t, (StructType, UnionType)):
            membres = [f.type for f in (t.fields or [])]
            if isinstance(t, UnionType):
                membres = membres[:1]
            n = len(membres)
        elif isinstance(t, ArrayType):
            n = self._const_int_value(t.size) if t.size is not None else None
            membres = None
        else:
            return list(items[i:i + 1]), i + 1
        out, k = [], 0
        while i < len(items) and (n is None or k < n):
            mt = self._type_concret(membres[k] if membres is not None else t.element)
            it = items[i]
            agreg = isinstance(mt, (StructType, UnionType, ArrayType))
            if isinstance(it, InitList) and agreg:
                out.append(self._accolades(mt, it))
                i += 1
            elif agreg and not (isinstance(mt, ArrayType)
                                and isinstance(it, StringLiteral)):
                sub, i = self._remplir_accolades(mt, items, i)
                out.append(InitList(values=sub))
            else:
                out.append(it)
                i += 1
            k += 1
        return out, i

    def _est_ptr_fonction(self, t) -> bool:
        for _ in range(8):
            if isinstance(t, TypedefRef):
                s = self.symtab.lookup(t.name)
                t = getattr(s, "type", None)
                continue
            break
        return isinstance(t, FunctionType)

    def _completer_tableau(self, arr_type: ArrayType, init: InitList) -> None:
        count = self._const_int_value(arr_type.size) \
            if arr_type.size is not None else None
        if not count:
            return
        elem = arr_type.element
        donnes = len(init.values)
        if isinstance(elem, ArrayType) and init.values and not any(
                isinstance(v, (InitList, StringLiteral)) for v in init.values):
            feuilles = 1
            t = elem
            while isinstance(t, ArrayType):
                k = self._const_int_value(t.size) if t.size is not None else None
                if not k:
                    return
                feuilles *= k
                t = t.element
            donnes = -(-len(init.values) // feuilles)
        reste = count - donnes
        if reste > 0:
            self.w.write(f"\t,r{reste * self.w.sizeof_type(elem)}\n")

    def _emit_static_ptr_list(self, values: list,
                              pending_strings: "list[tuple[int, str]]") -> None:
        names = []
        for v in values:
            if isinstance(v, StringLiteral):
                sid = self.w.next_static()
                pending_strings.append((sid, v.value))
                names.append(f"S{sid}")
            else:
                names.append(self._static_ptr_item(v))
        for i in range(0, len(names), 8):
            chunk = names[i:i + 8]
            line = ",".join((f"l{n}" if j == 0 else n)
                            for j, n in enumerate(chunk))
            self.w.write(f"\t,{line}\n")

    def _emit_pending_strings(self, pending_strings: "list[tuple[int, str]]") -> None:
        if not pending_strings:
            return
        const_char = IntType(nbytes=1, signed=True, kind="char",
                             qualifiers=frozenset({"const"}))
        elem_id = self.w.type_id(const_char)
        for sid, sval in reversed(pending_strings):
            length = len(sval) + 1
            arr_t = ArrayType(element=const_char, size=IntLiteral(value=length))
            key = self.w._type_key(arr_t)
            if key in self._str_synth_cache:
                arr_id = self._str_synth_cache[key]
            else:
                arr_id = self.w.next_synthetic_decl_id()
                ptr_id = self.w.next_synthetic_decl_id()
                self.w.write(f"\t{arr_id},a,{elem_id},1,{length}\n")
                self.w.write(f"\t{ptr_id},p,{arr_id},1\n")
                self._str_synth_cache[key] = arr_id
            esc = _z_tac(sval)
            self.w.write(f'\tS{sid},"",{arr_id},5,0,3,3\n')
            self.w.write(f'\t,Z{esc}\n')

    def _emit_static_scalar_lines(self, elem_type: Type, init_values: list,
                                  pending_strings: "list | None" = None) -> None:
        if isinstance(elem_type, (StructType, UnionType)):
            ps: list = []
            for sub in init_values:
                self._emit_struct_static_init(elem_type, sub, ps)
            if ps:
                raise CodegenError(
                    "string init dans array de structs multi-dim non géré")
            return
        if isinstance(elem_type, ArrayType):
            sub_elem = elem_type.element
            if init_values and not any(
                    isinstance(s, (InitList, StringLiteral)) for s in init_values):
                feuille, par_rangee = elem_type, 1
                while isinstance(feuille, ArrayType):
                    k = self._const_int_value(feuille.size) \
                        if feuille.size is not None else None
                    if k is None:
                        raise CodegenError("init plate : dimension non constante")
                    par_rangee *= k
                    feuille = feuille.element
                if isinstance(feuille, (StructType, UnionType, PtrType)):
                    raise CodegenError(
                        f"init plate de {type(feuille).__name__} non gérée")
                self._emit_static_scalar_lines(feuille, init_values)
                reste = (-len(init_values)) % par_rangee
                if reste:
                    self.w.write(f"\t,r{reste * self.w.sizeof_type(feuille)}\n")
                return
            for sub in init_values:
                if isinstance(sub, StringLiteral):
                    n = self._const_int_value(elem_type.size) \
                        if elem_type.size is not None else None
                    octets = [ord(c) & 0xFF for c in sub.value] + [0]
                    if n is not None:
                        if len(octets) > n:
                            raise CodegenError(
                                f"chaîne trop longue pour char[{n}] : {sub.value!r}")
                        octets += [0] * (n - len(octets))
                    prefix = self._static_init_prefix(sub_elem)
                    for i in range(0, len(octets), 8):
                        bloc = octets[i:i + 8]
                        suite = ",".join(str(v) for v in bloc[1:])
                        self.w.write(
                            f"\t,{prefix}{bloc[0]}{',' + suite if suite else ''}\n")
                    continue
                if not isinstance(sub, InitList):
                    raise CodegenError(
                        f"unsupported multi-dim array init {type(sub).__name__}")
                self._emit_static_scalar_lines(sub_elem, sub.values,
                                               pending_strings)
                n = self._const_int_value(elem_type.size) \
                    if elem_type.size is not None else None
                plate = isinstance(sub_elem, ArrayType) and sub.values \
                    and not any(isinstance(v, (InitList, StringLiteral))
                                for v in sub.values)
                if n and len(sub.values) < n and not plate \
                        and not _genv("V2_NO_LIGNE_PARTIELLE"):
                    self.w.write(f"\t,r{(n - len(sub.values)) * self.w.sizeof_type(sub_elem)}\n")
            return
        if isinstance(elem_type, PtrType):
            if pending_strings is None:
                ps: list = []
                self._emit_static_ptr_list(init_values, ps)
                if ps:
                    raise CodegenError("chaîne dans un tableau de pointeurs "
                                       "sans tableau englobant pour la recueillir")
                return
            self._emit_static_ptr_list(init_values, pending_strings)
            return
        values = [self._fit_static_width(self._static_init_scalar_value(v),
                                         elem_type)
                  for v in init_values]
        if not values:
            return
        prefix = self._static_init_prefix(elem_type)
        step = 1 if any(isinstance(v, InitList) for v in init_values) else 8
        for i in range(0, len(values), step):
            chunk = values[i:i + step]
            rest = ",".join(str(v) for v in chunk[1:])
            suffix = f",{rest}" if rest else ""
            self.w.write(f"\t,{prefix}{chunk[0]}{suffix}\n")

    @staticmethod
    def _fit_static_width(v: int, elem_type: Optional[Type]) -> int:
        nb = getattr(elem_type, "nbytes", 2) or 2
        lo, hi = -(1 << (nb * 8 - 1)), (1 << (nb * 8))
        if lo <= v < hi:
            return v
        return v & ((1 << (nb * 8)) - 1)

    def _emit_struct_static_init(self, struct_type: StructType, init: Expr,
                                 pending_strings: list) -> None:
        if not isinstance(init, InitList):
            raise CodegenError(
                f"unsupported struct static init {type(init).__name__}")
        fields = struct_type.fields or []
        offs = self.w.field_offsets(struct_type)
        run: list[int] = []
        run_prefix: Optional[str] = None
        actual = 0

        def flush() -> None:
            nonlocal run, run_prefix
            if run:
                rest = ",".join(str(v) for v in run[1:])
                self.w.write(f"\t,{run_prefix}{run[0]}{',' + rest if rest else ''}\n")
                run = []
                run_prefix = None

        for i, fld in enumerate(fields):
            v = init.values[i] if i < len(init.values) else None
            ft = fld.type
            want = offs[i] if i < len(offs) else None
            if want is not None and want > actual:
                flush()
                self.w.write(f"\t,r{want - actual}\n")
                actual = want
            if isinstance(ft, IntType):
                val = self._const_int_value(v) if v is not None else 0
                if val is None:
                    raise CodegenError(
                        f"unsupported struct scalar field init {type(v).__name__}")
                pfx = self._static_init_prefix(ft)
                if run_prefix is not None and pfx != run_prefix:
                    flush()
                run_prefix = pfx
                run.append(val)
                actual += ft.nbytes
            elif isinstance(ft, (PtrType, FunctionType)):
                flush()
                actual += (self.w.sizeof_type(ft)
                           if isinstance(ft, PtrType) else 4)
                while isinstance(v, Cast) \
                        and not _genv("V2_NO_CHAMP_PTR_CAST"):
                    v = v.operand
                if isinstance(v, StringLiteral):
                    sid = self.w.next_static()
                    self.w.write(f"\t,lS{sid}\n")
                    pending_strings.append((sid, v.value))
                elif self._const_int_value(v) == 0:
                    self.w.write("\t,l0\n")
                elif isinstance(v, UnaryOp) and v.op == "&" \
                        and not isinstance(v.operand, Identifier) \
                        and not _genv("V2_NO_INIT_ADRESSE_ELEMENT"):
                    self.w.write(f"\t,l{self._static_ptr_item(v)}\n")
                elif (isinstance(v, Identifier)
                      or (isinstance(v, UnaryOp) and v.op == "&")):
                    self.w.write(f"\t,l_{self._static_sym_ref_name(v)}\n")
                elif isinstance(v, BinaryOp) and v.op in ("+", "-") \
                        and not _genv("V2_NO_INIT_ADRESSE_DECALEE"):
                    self.w.write(f"\t,l{self._static_ptr_item(v)}\n")
                else:
                    raise CodegenError(
                        f"unsupported struct ptr field init {type(v).__name__}")
            elif isinstance(ft, ArrayType):
                flush()
                if isinstance(v, StringLiteral):
                    _n = (ft.size.value if isinstance(ft.size, IntLiteral)
                          else len(v.value))
                    self._emit_global_string_array_init(v, _n)
                    _ecrit = len(v.value) + (0 if _n == len(v.value) else 1)
                    if _n > _ecrit:
                        self.w.write("\t,r%d\n" % (_n - _ecrit))
                    actual += _n
                    continue
                n = (ft.size.value if isinstance(ft.size, IntLiteral)
                     else len(v.values) if isinstance(v, InitList) else 0)
                esz = self.w.sizeof_type(ft.element)
                vals = v.values if isinstance(v, InitList) else []
                if isinstance(ft.element, PtrType):
                    self._emit_static_ptr_list(vals[:n], pending_strings)
                    reste = (n - min(len(vals), n)) * esz
                    if reste > 0:
                        self.w.write(f"\t,r{reste}\n")
                    actual += n * esz
                    continue
                for el in vals[:n]:
                    if isinstance(ft.element, StructType):
                        self._emit_struct_static_init(ft.element, el,
                                                      pending_strings)
                    else:
                        self._emit_static_scalar_lines(ft.element, [el])
                reste = (n - min(len(vals), n)) * esz
                if reste > 0:
                    self.w.write(f"\t,r{reste}\n")
                actual += n * esz
            elif isinstance(ft, StructType):
                flush()
                if v is None and not _genv("V2_NO_ELISION_ACCOLADES"):
                    v = InitList(values=[])
                self._emit_struct_static_init(ft, v, pending_strings)
                actual += self.w.sizeof_type(ft)
            else:
                raise CodegenError(
                    f"unsupported struct field init {type(ft).__name__}")
        flush()
        even = (actual + 1) & ~1
        pad = even - actual
        if pad > 0:
            self.w.write(f"\t,r{pad}\n")

    def _emit_global_string_array_init(self, init: StringLiteral,
                                       arr_size: Optional[int] = None) -> None:
        esc = _z_tac(init.value)
        directive = "S" if arr_size is not None and arr_size == len(init.value) else "Z"
        self.w.write(f'\t,{directive}{esc}\n')

    @staticmethod
    def _literal_prefix_for(t: Optional[Type]) -> str:
        if isinstance(t, IntType):
            if t.nbytes == 4 and not t.signed:
                return "#LU"
            if t.nbytes == 4 and t.signed:
                return "#L"
            if not t.signed and t.nbytes >= 2:
                return "#U"
        return "#"

    @staticmethod
    def _ligne_debug(s: Stmt, out: list[str]) -> None:
        if s.line and not isinstance(s, (Compound, EmptyStmt)) \
                and _genv("V2_DEBUG_LIGNES") == "1":
            out.append(f"LINE,{s.line}\n")

    def _lower_stmt(self, s: Stmt, out: list[str], temps: list) -> None:
        if s is None:
            return
        self._memo_promu = {}
        self._ligne_debug(s, out)
        if isinstance(s, Compound):
            self._lower_compound(s, out, temps, emit_block=True)
            return
        if isinstance(s, EmptyStmt):
            return
        if isinstance(s, AsmStmt):
            out.append(f"asm,{s.text}\n")
            return
        if isinstance(s, ExprStmt):
            if s.expr is not None and not self._is_void_cast_of_const(s.expr):
                self._lower_expr(s.expr, out, temps)
            return
        if isinstance(s, Return):
            self._lower_return(s, out, temps)
            return
        if isinstance(s, If):
            self._lower_if(s, out, temps)
            return
        if isinstance(s, While):
            self._lower_while(s, out, temps)
            return
        if isinstance(s, DoWhile):
            self._lower_do_while(s, out, temps)
            return
        if isinstance(s, For):
            self._lower_for(s, out, temps)
            return
        if isinstance(s, Switch):
            self._lower_switch(s, out, temps)
            return
        if isinstance(s, (Break, Continue)):
            self._lower_break_continue(s, out, temps)
            return
        if isinstance(s, Goto):
            out.append(f"JMP,L{self._goto_label_id(s.label)}\n")
            return
        if isinstance(s, Label):
            out.append(f"LAB,L{self._goto_label_id(s.name)}\n")
            self._lower_stmt(s.body, out, temps)
            return
        raise CodegenError(f"unsupported stmt {type(s).__name__}")

    def _goto_label_id(self, name: str) -> int:
        lid = self._goto_labels.get(name)
        if lid is None:
            lid = self.w.next_label()
            self._goto_labels[name] = lid
        return lid

    def _lower_else_branch(self, else_body: "Stmt", out: list[str], temps: list) -> None:
        self._lower_stmt(else_body, out, temps)

    def _lower_if(self, s: If, out: list[str], temps: list) -> None:
        if s.else_body is None:
            cond_const = self._const_cond_value(s.cond)
            if cond_const is not None:
                if cond_const:
                    self._lower_stmt(s.then_body, out, temps)
                else:
                    l_skip = self.w.next_label()
                    out.append(f"JMP,L{l_skip}\n")
                    self._lower_stmt(s.then_body, out, temps)
                    out.append(f"LAB,L{l_skip}\n")
                return
        elif _genv("V2_NO_REPLI_IF_ELSE") is None:
            cond_const = self._const_cond_value(s.cond)
            if cond_const is not None:
                then_returns = self._stmt_always_returns(s.then_body)
                if cond_const:
                    self._lower_stmt(s.then_body, out, temps)
                    l_end = self.w.next_label()
                    if not then_returns:
                        out.append(f"JMP,L{l_end}\n")
                    self._lower_else_branch(s.else_body, out, temps)
                    out.append(f"LAB,L{l_end}\n")
                else:
                    l_else = self.w.next_label()
                    l_end = self.w.next_label()
                    out.append(f"JMP,L{l_else}\n")
                    self._lower_stmt(s.then_body, out, temps)
                    if not then_returns:
                        out.append(f"JMP,L{l_end}\n")
                    out.append(f"LAB,L{l_else}\n")
                    self._lower_else_branch(s.else_body, out, temps)
                    out.append(f"LAB,L{l_end}\n")
                return
        if self._is_pure_and_chain(s.cond) or self._is_pure_or_chain(s.cond):
            l_then = self.w.next_label()
            l_skip = self.w.next_label()
            if s.cond.op == "&&":
                self._emit_and_operand(s.cond.left, l_skip, out, temps)
                self._emit_and_operand(s.cond.right, l_skip, out, temps)
            else:
                self._emit_or_operand(s.cond.left, l_then, l_skip, False, out, temps)
                self._emit_or_operand(s.cond.right, l_then, l_skip, True, out, temps)
            out.append(f"LAB,L{l_then}\n")
            self._lower_stmt(s.then_body, out, temps)
            if s.else_body is None:
                out.append(f"LAB,L{l_skip}\n")
            elif self._stmt_always_returns(s.then_body):
                out.append(f"LAB,L{l_skip}\n")
                self._lower_else_branch(s.else_body, out, temps)
            else:
                l_end = self.w.next_label()
                out.append(f"JMP,L{l_end}\n")
                out.append(f"LAB,L{l_skip}\n")
                self._lower_else_branch(s.else_body, out, temps)
                out.append(f"LAB,L{l_end}\n")
            return
        cond_res = self._lower_cond(s.cond, out, temps)
        l_else = self.w.next_label()
        out.append(f"FALSE,{cond_res.value},,L{l_else}\n")
        self._lower_stmt(s.then_body, out, temps)
        if s.else_body is None:
            out.append(f"LAB,L{l_else}\n")
            return
        then_returns = self._stmt_always_returns(s.then_body)
        if then_returns:
            out.append(f"LAB,L{l_else}\n")
            self._lower_else_branch(s.else_body, out, temps)
        else:
            l_end = self.w.next_label()
            out.append(f"JMP,L{l_end}\n")
            out.append(f"LAB,L{l_else}\n")
            self._lower_else_branch(s.else_body, out, temps)
            out.append(f"LAB,L{l_end}\n")

    @staticmethod
    def _is_logical_op(e: Expr) -> bool:
        return isinstance(e, BinaryOp) and e.op in ("&&", "||")

    @staticmethod
    def _compare_lit_prefix(lit: "IntLiteral", lit_prefix: str) -> Optional[str]:
        if lit.suffix == "" and lit_prefix != "#":
            return lit_prefix
        if lit_prefix == "#" and lit.suffix == "U":
            return "#"
        return None

    def _is_pure_and_chain(self, e: Expr) -> bool:
        if not (isinstance(e, BinaryOp) and e.op == "&&"):
            return False
        return self._and_chain_operand_ok(e.left) and self._and_chain_operand_ok(e.right)

    def _and_chain_operand_ok(self, e: Expr) -> bool:
        if isinstance(e, BinaryOp) and e.op == "||":
            return False
        if isinstance(e, BinaryOp) and e.op == "&&":
            return self._and_chain_operand_ok(e.left) and self._and_chain_operand_ok(e.right)
        return True

    def _is_pure_or_chain(self, e: Expr) -> bool:
        if not (isinstance(e, BinaryOp) and e.op == "||"):
            return False
        return self._or_chain_operand_ok(e.left) and self._or_chain_operand_ok(e.right)

    def _or_chain_operand_ok(self, e: Expr) -> bool:
        if isinstance(e, BinaryOp) and e.op == "&&":
            return False
        if isinstance(e, BinaryOp) and e.op == "||":
            return self._or_chain_operand_ok(e.left) and self._or_chain_operand_ok(e.right)
        return True

    def _emit_and_operand(self, e: Expr, l_skip: int, out: list, temps: list) -> None:
        if isinstance(e, BinaryOp) and e.op == "&&":
            l_then = self.w.next_label()
            self._emit_and_operand(e.left, l_skip, out, temps)
            self._emit_and_operand(e.right, l_skip, out, temps)
            out.append(f"LAB,L{l_then}\n")
            return
        c = self._lower_cond(e, out, temps, in_shortcircuit=True)
        out.append(f"FALSE,{c.value},,L{l_skip}\n")

    def _emit_or_operand(self, e: Expr, l_then: int, l_skip: int,
                         is_last: bool, out: list, temps: list) -> None:
        if isinstance(e, BinaryOp) and e.op == "||":
            l_sub = self.w.next_label()
            self._emit_or_operand(e.left, l_then, l_skip, False, out, temps)
            self._emit_or_operand(e.right, l_then, l_skip, is_last, out, temps)
            out.append(f"LAB,L{l_sub}\n")
            return
        c = self._lower_cond(e, out, temps, in_shortcircuit=True)
        if is_last:
            out.append(f"FALSE,{c.value},,L{l_skip}\n")
        else:
            out.append(f"TRUE,{c.value},,L{l_then}\n")

    @staticmethod
    def _stmt_always_returns(s: Stmt) -> bool:
        if isinstance(s, Return):
            return True
        if isinstance(s, Compound):
            if not s.stmts:
                return False
            return Codegen._stmt_always_returns(s.stmts[-1])
        if isinstance(s, If):
            return (s.else_body is not None
                    and Codegen._stmt_always_returns(s.then_body)
                    and Codegen._stmt_always_returns(s.else_body))
        return False

    @staticmethod
    def _stmt_has_break(s: Stmt) -> bool:
        if isinstance(s, Break):
            return True
        if isinstance(s, Compound):
            return any(Codegen._stmt_has_break(stmt) for stmt in s.stmts)
        if isinstance(s, If):
            return (Codegen._stmt_has_break(s.then_body)
                    or (s.else_body is not None and Codegen._stmt_has_break(s.else_body)))
        if isinstance(s, (Case, Default)):
            return Codegen._stmt_has_break(s.body)
        return False

    def _is_void_cast_of_const(self, e: Expr) -> bool:
        return (isinstance(e, Cast)
                and isinstance(e.target_type, VoidType)
                and self._const_int_value(e.operand) is not None)

    def _lower_cond(self, e: Expr, out: list[str], temps: list,
                    in_shortcircuit: bool = False) -> "_ExprResult":
        if isinstance(e, BinaryOp) and e.op in ("<", "<=", ">", ">=", "==", "!=") \
                and not _genv("V2_NO_PLIE_LOGIQUE"):
            _v = self._plie_comparaison(e)
            if _v is not None:
                e = IntLiteral(value=_v)
        e = self._cmp_constante_a_droite(e)
        if (
            isinstance(e, BinaryOp)
            and e.op in ("==", "!=", "<", "<=", ">", ">=")
            and (
                (isinstance(e.left, IntLiteral) and e.left.value == 0 and e.left.suffix == "")
                or (isinstance(e.right, IntLiteral) and e.right.value == 0 and e.right.suffix == "")
            )
        ):
            cond_tid = self._alloc(out, 16)
            def cmp_zero_prefix(expr: Expr) -> str:
                t = self._expr_type(expr)
                if isinstance(t, IntType):
                    if t.nbytes == 4 and not t.signed:
                        return "#LU"
                    if t.nbytes == 4 and t.signed:
                        return "#L"
                    if not t.signed and t.nbytes == 2:
                        return "#" if in_shortcircuit else "#U"
                return "#"
            if isinstance(e.left, IntLiteral) and e.left.value == 0 and e.left.suffix == "":
                right = self._lower_expr(e.right, out, temps)
                left_ref = f"{cmp_zero_prefix(e.right)}0"
                right_ref = right.value
            else:
                left = self._lower_expr(e.left, out, temps)
                left_ref = left.value
                right_ref = f"{cmp_zero_prefix(e.left)}0"
            out.append(f"{_BINOP_MAP.get(e.op, e.op)},{left_ref},{right_ref},T{cond_tid}\n")
            return _ExprResult(value=f"T{cond_tid}", type_tag=f"T{cond_tid}")
        if isinstance(e, BinaryOp) and e.op in ("==", "!=", "<", "<=", ">", ">="):
            self._cmp_en_condition = True
            try:
                return self._lower_binop(e, out, temps,
                                         compare_shortcircuit=in_shortcircuit)
            finally:
                self._cmp_en_condition = False
        if isinstance(e, BinaryOp) and self._is_byte_bitwise_binop(e):
            cond_tid = self._alloc(out, 16)
            value_tid = self._alloc(out, self.w.base_type_id(self._expr_type(e.left)))
            left_ref, right_ref = self._lower_byte_bitwise_refs(
                e.left, e.right, self.w.base_type_id(self._expr_type(e.left)), out, temps
            )
            out.append(f"{e.op},{left_ref},{right_ref},T{value_tid}\n")
            out.append(f"!=,T{value_tid},#0,T{cond_tid}\n")
            return _ExprResult(value=f"T{cond_tid}", type_tag=f"T{cond_tid}")
        bit_test_type = self._expr_type(e) or (
            self._expr_type(e.left)
            if isinstance(e, BinaryOp) and e.op == "&"
            else None
        )
        if (
            isinstance(e, BinaryOp)
            and e.op == "&"
            and isinstance(bit_test_type, IntType)
            and self._const_int_value(e.right) is not None
            and 0 <= self._const_int_value(e.right) <= 0xFF
        ):
            cond_tid = self._alloc(out, 16)
            mask_tid = self._alloc(out, TYPE_U8)
            val = self._lower_expr(e.left, out, temps)
            mask = self._const_int_value(e.right)
            left_type = self._expr_type(e.left)
            left_is_byte_var = (
                self._is_simple_value_expr(e.left)
                and isinstance(left_type, IntType)
                and left_type.nbytes == 1
            )
            if self._is_direct_memory_ref(val.value) or left_is_byte_var:
                out.append(f"&,{val.value},#{mask},T{mask_tid}\n")
            else:
                src_tid = self._alloc(out, TYPE_U8)
                out.append(f"=,T{src_tid},{val.value},T{src_tid}\n")
                out.append(f"&,T{src_tid},#{mask},T{mask_tid}\n")
            out.append(f"!=,T{mask_tid},#0,T{cond_tid}\n")
            return _ExprResult(value=f"T{cond_tid}", type_tag=f"T{cond_tid}")
        if isinstance(e, UnaryOp) and e.op == "!":
            return self._lower_unary(e, out, temps)
        if isinstance(e, MemberAccess):
            zero_prefix = self._zero_prefix_for(e)
            cond_tid = self._alloc(out, 16)
            val = self._lower_expr(e, out, temps)
            out.append(f"!=,{val.value},{zero_prefix}0,T{cond_tid}\n")
            return _ExprResult(value=f"T{cond_tid}", type_tag=f"T{cond_tid}")
        if isinstance(e, ArrayIndex):
            cond_tid = self._alloc(out, 16)
            val = self._lower_expr(e, out, temps)
            zero_prefix = self._zero_prefix_for(e)
            out.append(f"!=,{val.value},{zero_prefix}0,T{cond_tid}\n")
            return _ExprResult(value=f"T{cond_tid}", type_tag=f"T{cond_tid}")
        if isinstance(e, UnaryOp) and e.op == "*":
            cond_tid = self._alloc(out, 16)
            val = self._lower_expr(e, out, temps)
            zero_prefix = self._zero_prefix_for(e)
            out.append(f"!=,{val.value},{zero_prefix}0,T{cond_tid}\n")
            return _ExprResult(value=f"T{cond_tid}", type_tag=f"T{cond_tid}")
        cond_tid = self._alloc(out, 16)
        val = self._lower_expr(e, out, temps)
        zero_prefix = self._zero_prefix_for(e)
        out.append(f"!=,{val.value},{zero_prefix}0,T{cond_tid}\n")
        return _ExprResult(value=f"T{cond_tid}", type_tag=f"T{cond_tid}")

    @staticmethod
    def _is_direct_memory_ref(value: str) -> bool:
        return value.startswith("*")

    @staticmethod
    def _is_simple_value_expr(e: Expr) -> bool:
        return isinstance(e, (Identifier, IntLiteral, CharLiteral))

    def _zero_prefix_for(self, e: Expr) -> str:
        t = self._expr_type(e)
        if isinstance(t, PtrType):
            return "#LU"
        if isinstance(t, IntType):
            if t.nbytes == 4 and not t.signed:
                return "#LU"
            if t.nbytes == 4 and t.signed:
                return "#L"
            if not t.signed and t.nbytes == 2:
                return "#U"
            return "#"
        return "#"

    def _lower_while(self, s: While, out: list[str], temps: list) -> None:
        and_ops = self._flatten_loop_and(s.cond)
        if and_ops is not None:
            self._lower_loop_shortcircuit_and(and_ops, s.body, None, out, temps)
            return
        cval = self._const_int_value(s.cond)
        if cval is None and not _genv("V2_NO_REPLI_CMP_VALEUR") \
                and self._byte_range_comparison_value(s.cond) == 1:
            cval = 1
        if cval is not None and cval != 0:
            self.w.next_label()
            l_head = self.w.next_label()
            out.append(f"LAB,L{l_head}\n")
            self._while_break_seq += 1
            brk_marker = f"__BRK{self._while_break_seq}__"
            prev_break, prev_continue = self._break_label, self._continue_label
            self._break_label = brk_marker
            self._continue_label = l_head
            try:
                self._lower_stmt(s.body, out, temps)
            finally:
                self._break_label, self._continue_label = prev_break, prev_continue
            out.append(f"JMP,L{l_head}\n")
            if brk_marker in self._cont_marker_ids:
                out.append(f"LAB,L{self._cont_marker_ids[brk_marker]}\n")
            return
        cond_res = self._lower_cond(s.cond, out, temps)
        l_exit = self.w.next_label()
        out.append(f"FALSE,{cond_res.value},,L{l_exit}\n")
        l_head = self.w.next_label()
        out.append(f"LAB,L{l_head}\n")
        prev_break, prev_continue = self._break_label, self._continue_label
        self._break_label = l_exit
        cont_marker = None
        if _genv("V2_NO_CONTINUE_AU_TEST"):
            self._continue_label = l_head
        else:
            self._for_continue_seq += 1
            cont_marker = f"__CONT{self._for_continue_seq}__"
            self._continue_label = cont_marker
        try:
            self._lower_stmt(s.body, out, temps)
        finally:
            self._break_label, self._continue_label = prev_break, prev_continue
        if cont_marker in self._cont_marker_ids:
            out.append(f"LAB,L{self._cont_marker_ids[cont_marker]}\n")
        cond_res2 = self._lower_cond_negated(s.cond, out, temps)
        out.append(f"FALSE,{cond_res2.value},,L{l_head}\n")
        out.append(f"LAB,L{l_exit}\n")

    def _lower_do_while(self, s: DoWhile, out: list[str], temps: list) -> None:
        l_head = self.w.next_label()
        out.append(f"LAB,L{l_head}\n")
        prev_break, prev_continue = self._break_label, self._continue_label
        self._while_break_seq += 1
        brk_marker = f"__BRK{self._while_break_seq}__"
        self._break_label = brk_marker
        cont_marker = None
        if _genv("V2_NO_CONTINUE_AU_TEST"):
            self._continue_label = l_head
        else:
            self._for_continue_seq += 1
            cont_marker = f"__CONT{self._for_continue_seq}__"
            self._continue_label = cont_marker
        try:
            self._lower_stmt(s.body, out, temps)
        finally:
            self._break_label, self._continue_label = prev_break, prev_continue
        if cont_marker in self._cont_marker_ids:
            out.append(f"LAB,L{self._cont_marker_ids[cont_marker]}\n")
        if self._const_int_value(s.cond) != 0:
            cond_res = self._lower_cond_negated(s.cond, out, temps)
            out.append(f"FALSE,{cond_res.value},,L{l_head}\n")
        if brk_marker in self._cont_marker_ids:
            exit_id = self._cont_marker_ids[brk_marker]
        else:
            exit_id = self.w.next_label()
        out.append(f"LAB,L{exit_id}\n")

    def _lower_for(self, s: For, out: list[str], temps: list) -> None:
        if isinstance(s.init, list):
            for d in s.init:
                if isinstance(d, VarDecl):
                    self._lower_local_decl(d, out, temps)
        elif isinstance(s.init, Expr):
            self._lower_expr(s.init, out, temps)
        and_ops = self._flatten_loop_and(s.cond)
        if and_ops is not None:
            self._lower_loop_shortcircuit_and(and_ops, s.body, s.step, out, temps)
            return
        infinite = s.cond is None
        brk_marker = None
        if s.cond is not None:
            cond_res = self._lower_cond(s.cond, out, temps)
            l_exit = self.w.next_label()
            out.append(f"FALSE,{cond_res.value},,L{l_exit}\n")
            break_target: object = l_exit
        else:
            self.w.next_label()
            self._while_break_seq += 1
            brk_marker = f"__BRK{self._while_break_seq}__"
            break_target = brk_marker
        l_head = self.w.next_label()
        out.append(f"LAB,L{l_head}\n")
        self._for_continue_seq += 1
        cont_marker = f"__CONT{self._for_continue_seq}__"
        prev_break, prev_continue = self._break_label, self._continue_label
        self._break_label = break_target
        self._continue_label = cont_marker
        try:
            self._lower_stmt(s.body, out, temps)
        finally:
            self._break_label, self._continue_label = prev_break, prev_continue
        if cont_marker in self._cont_marker_ids:
            out.append(f"LAB,L{self._cont_marker_ids[cont_marker]}\n")
        if s.step is not None:
            self._lower_expr(s.step, out, temps)
        if s.cond is not None:
            cond_res2 = self._lower_cond_negated(s.cond, out, temps)
            out.append(f"FALSE,{cond_res2.value},,L{l_head}\n")
            out.append(f"LAB,L{l_exit}\n")
        else:
            out.append(f"JMP,L{l_head}\n")
            if brk_marker in self._cont_marker_ids:
                out.append(f"LAB,L{self._cont_marker_ids[brk_marker]}\n")

    def _flatten_loop_and(self, cond: Optional[Expr]) -> Optional[list]:
        if not (isinstance(cond, BinaryOp) and cond.op == "&&"):
            return None
        ops: list = []

        def rec(e: Expr) -> None:
            if isinstance(e, BinaryOp) and e.op == "&&":
                rec(e.left)
                rec(e.right)
            else:
                ops.append(e)

        rec(cond)
        cmp_ops = ("==", "!=", "<", "<=", ">", ">=")
        if all(isinstance(o, BinaryOp) and o.op in cmp_ops for o in ops):
            return ops
        return None

    def _lower_loop_shortcircuit_and(self, and_ops: list, body: Stmt,
                                     step: Optional[Expr], out: list[str],
                                     temps: list) -> None:
        l_exit = self.w.next_label()
        l_body = self.w.next_label()
        l_cond = self.w.next_label()
        out.append(f"JMP,L{l_cond}\n")
        out.append(f"LAB,L{l_body}\n")
        self._for_continue_seq += 1
        cont_marker = f"__CONT{self._for_continue_seq}__"
        prev_break, prev_continue = self._break_label, self._continue_label
        self._break_label = l_exit
        self._continue_label = cont_marker
        try:
            self._lower_stmt(body, out, temps)
        finally:
            self._break_label, self._continue_label = prev_break, prev_continue
        if cont_marker in self._cont_marker_ids:
            out.append(f"LAB,L{self._cont_marker_ids[cont_marker]}\n")
        if step is not None:
            self._lower_expr(step, out, temps)
        out.append(f"LAB,L{l_cond}\n")
        for op in and_ops[:-1]:
            neg = self._lower_cond_negated(op, out, temps)
            out.append(f"TRUE,{neg.value},,L{l_exit}\n")
        neg = self._lower_cond_negated(and_ops[-1], out, temps)
        out.append(f"FALSE,{neg.value},,L{l_body}\n")
        out.append(f"LAB,L{l_exit}\n")

    _CMP_MIROIR = {"==": "==", "!=": "!=", "<": ">", ">": "<", "<=": ">=", ">=": "<="}

    def _cmp_constante_a_droite(self, e: Expr) -> Expr:
        if not (isinstance(e, BinaryOp) and e.op in self._CMP_MIROIR):
            return e
        if _genv("V2_NO_CMP_CONSTANTE_GAUCHE_FE"):
            return e
        if self._const_int_value(e.left) is None \
                or self._const_int_value(e.right) is not None:
            return e
        n = copy.copy(e)
        n.op = self._CMP_MIROIR[e.op]
        n.left, n.right = e.right, e.left
        return n

    def _lower_cond_negated(self, e: Expr, out: list[str], temps: list) -> "_ExprResult":
        e = self._cmp_constante_a_droite(e)
        if isinstance(e, BinaryOp) and e.op in ("==", "!=", "<", "<=", ">", ">="):
            inverted_op = {
                "==": "!=", "!=": "==",
                "<": ">=", ">=": "<",
                ">": "<=", "<=": ">",
            }[e.op]
            inverted = BinaryOp(line=e.line, col=e.col, op=inverted_op,
                                left=e.left, right=e.right)
            self._cmp_en_condition = True
            try:
                return self._lower_binop(inverted, out, temps)
            finally:
                self._cmp_en_condition = False
        cond_tid = self._alloc(out, 16)
        val = self._lower_expr(e, out, temps)
        zero_prefix = self._zero_prefix_for(e)
        out.append(f"==,{val.value},{zero_prefix}0,T{cond_tid}\n")
        return _ExprResult(value=f"T{cond_tid}", type_tag=f"T{cond_tid}")

    def _lower_switch(self, s: Switch, out: list[str], temps: list) -> None:
        val = self._lower_expr(s.expr, out, temps)
        sw_tid = self._alloc(out, TYPE_UINT)
        copy_tid = self._alloc(out, TYPE_UINT)
        out.append(f"=,T{sw_tid},{val.value},T{copy_tid}\n")
        cases: list[tuple[int, int, Stmt]] = []
        default_label: Optional[int] = None
        l_disp = self.w.next_label()
        l_exit = self.w.next_label() if self._stmt_has_break(s.body) else None
        prev_break = self._break_label
        self._break_label = l_exit
        out.append(f"JMP,L{l_disp}\n")
        try:
            default_label = self._emit_switch_body(s.body, cases, out, temps)
        finally:
            self._break_label = prev_break
        out.append(f"LAB,L{l_disp}\n")
        for value, lab, _body in reversed(cases):
            cmp_tid = self._alloc(out, TYPE_UINT)
            out.append(f"==,T{sw_tid},#U{value},T{cmp_tid}\n")
            out.append(f"TRUE,T{cmp_tid},,L{lab}\n")
        if default_label is not None:
            out.append(f"JMP,L{default_label}\n")
        else:
            if l_exit is None:
                l_exit = self.w.next_label()
            out.append(f"JMP,L{l_exit}\n")

    def _emit_switch_body(self, body: Stmt, cases: list, out: list[str],
                          temps: list) -> Optional[int]:
        if not isinstance(body, Compound):
            raise CodegenError("switch body must be a compound statement")
        default_label: Optional[int] = None
        for stmt in body.stmts:
            if isinstance(stmt, Case):
                lab = self.w.next_label()
                cv = self._const_int_value(stmt.value)
                if cv is None:
                    raise CodegenError("non-literal case values not supported")
                cases.append((cv, lab, stmt.body))
                out.append(f"LAB,L{lab}\n")
                self._lower_stmt(stmt.body, out, temps)
            elif isinstance(stmt, Default):
                lab = self.w.next_label()
                out.append(f"LAB,L{lab}\n")
                self._lower_stmt(stmt.body, out, temps)
                default_label = lab
            else:
                self._lower_stmt(stmt, out, temps)
        return default_label

    def _lower_switch(self, s: Switch, out: list[str], temps: list) -> None:
        if not isinstance(s.body, Compound):
            raise CodegenError("switch body must be a compound statement")
        expr_type = self._expr_type(s.expr)
        if isinstance(expr_type, IntType):
            if expr_type.nbytes == 1:
                sw_type_id = self.w.base_type_id(expr_type)
                lit_prefix = "#"
            elif expr_type.nbytes == 2 and not expr_type.signed:
                sw_type_id = TYPE_UINT
                lit_prefix = "#U"
            else:
                sw_type_id = self.w.base_type_id(expr_type)
                lit_prefix = self._literal_prefix_for(expr_type)
        elif isinstance(expr_type, EnumType):
            sw_type_id = TYPE_INT
            lit_prefix = "#"
        else:
            sw_type_id = TYPE_UINT
            lit_prefix = "#U"
        if isinstance(s.expr, (MemberAccess, ArrayIndex)):
            sw_tid = self._alloc(out, sw_type_id)
            copy_tid = self._alloc(out, sw_type_id)
            val = self._lower_expr(s.expr, out, temps)
        else:
            val = self._lower_expr(s.expr, out, temps)
            sw_tid = self._alloc(out, sw_type_id)
            copy_tid = self._alloc(out, sw_type_id)
        out.append(f"=,T{sw_tid},{val.value},T{copy_tid}\n")

        flat_stmts: list[Stmt] = []
        for stmt in s.body.stmts:
            cur = stmt
            while isinstance(cur, (Case, Default)) and isinstance(cur.body, (Case, Default)):
                if isinstance(cur, Case):
                    flat_stmts.append(Case(line=cur.line, col=cur.col, value=cur.value,
                                           body=EmptyStmt(line=cur.line, col=cur.col)))
                else:
                    flat_stmts.append(Default(line=cur.line, col=cur.col,
                                              body=EmptyStmt(line=cur.line, col=cur.col)))
                cur = cur.body
            flat_stmts.append(cur)

        items: list[list] = []
        current: Optional[list] = None
        trailing_stmts: list[Stmt] = []
        for stmt in flat_stmts:
            if isinstance(stmt, Case):
                cv = self._const_int_value(stmt.value)
                if cv is None:
                    raise CodegenError("non-literal case values not supported")
                current = ["case", cv, [stmt.body], None]
                items.append(current)
            elif isinstance(stmt, Default):
                current = ["default", None, [stmt.body], None]
                items.append(current)
            else:
                if current is not None:
                    current[2].append(stmt)
                else:
                    trailing_stmts.append(stmt)

        l_disp = self.w.next_label()
        has_break = self._stmt_has_break(s.body)
        self._while_break_seq += 1
        brk_marker = f"__BRK{self._while_break_seq}__"

        prev_break = self._break_label
        self._break_label = brk_marker if has_break else None
        out.append(f"JMP,L{l_disp}\n")
        try:
            for item in items:
                body_stmts = item[2]
                body = body_stmts[0] if len(body_stmts) == 1 else Compound(
                    line=s.body.line, col=s.body.col, decls=[], stmts=body_stmts
                )
                item[3] = self.w.next_label()
                out.append(f"LAB,L{item[3]}\n")
                self._lower_stmt_preserve_synth(body, out, temps)
            for stmt in trailing_stmts:
                self._lower_stmt_preserve_synth(stmt, out, temps)
            if items and self._tail_falls_through(out):
                lid = self._cont_marker_ids.get(brk_marker)
                if lid is None:
                    lid = self.w.next_label()
                    self._cont_marker_ids[brk_marker] = lid
                out.append(f"JMP,L{lid}\n")
        finally:
            self._break_label = prev_break

        out.append(f"LAB,L{l_disp}\n")
        case_items = [it for it in items if it[0] == "case"]
        default_label: Optional[int] = None
        for it in items:
            if it[0] == "default":
                default_label = it[3]
        for it in reversed(case_items):
            cmp_tid = self._alloc(out, sw_type_id)
            out.append(f"==,T{sw_tid},{lit_prefix}{it[1]},T{cmp_tid}\n")
            out.append(f"TRUE,T{cmp_tid},,L{it[3]}\n")
        if default_label is not None:
            out.append(f"JMP,L{default_label}\n")
        if brk_marker in self._cont_marker_ids:
            out.append(f"LAB,L{self._cont_marker_ids[brk_marker]}\n")

    @staticmethod
    def _tail_falls_through(out: list[str]) -> bool:
        for line in reversed(out):
            s = line.strip()
            if not s or line.startswith("\t") or s.startswith(("LINE,", "FILE,")):
                continue
            return not s.startswith(("JMP,", "END,"))
        return True

    def _lower_stmt_preserve_synth(self, s: Stmt, out: list[str], temps: list) -> None:
        if s is None:
            return
        self._ligne_debug(s, out)
        if isinstance(s, Compound):
            self._lower_compound(s, out, temps, emit_block=True)
            return
        if isinstance(s, EmptyStmt):
            return
        if isinstance(s, AsmStmt):
            out.append(f"asm,{s.text}\n")
            return
        if isinstance(s, ExprStmt):
            if s.expr is not None and not self._is_void_cast_of_const(s.expr):
                self._lower_expr(s.expr, out, temps)
            return
        if isinstance(s, Return):
            self._lower_return(s, out, temps)
            return
        if isinstance(s, If):
            self._lower_if(s, out, temps)
            return
        if isinstance(s, While):
            self._lower_while(s, out, temps)
            return
        if isinstance(s, DoWhile):
            self._lower_do_while(s, out, temps)
            return
        if isinstance(s, For):
            self._lower_for(s, out, temps)
            return
        if isinstance(s, Switch):
            self._lower_switch(s, out, temps)
            return
        if isinstance(s, (Break, Continue)):
            self._lower_break_continue(s, out, temps)
            return
        if isinstance(s, Goto):
            out.append(f"JMP,L{self._goto_label_id(s.label)}\n")
            return
        if isinstance(s, Label):
            out.append(f"LAB,L{self._goto_label_id(s.name)}\n")
            self._lower_stmt_preserve_synth(s.body, out, temps)
            return
        raise CodegenError(f"unsupported stmt {type(s).__name__}")

    def _lower_break_continue(self, s, out: list[str], temps: list) -> None:
        if isinstance(s, Break):
            if self._break_label is None:
                raise CodegenError("break outside loop/switch")
            bl = self._break_label
            if isinstance(bl, str) and bl.startswith("__BRK"):
                lid = self._cont_marker_ids.get(bl)
                if lid is None:
                    lid = self.w.next_label()
                    self._cont_marker_ids[bl] = lid
                out.append(f"JMP,L{lid}\n")
            else:
                out.append(f"JMP,L{bl}\n")
        else:
            cl = self._continue_label
            if cl is None:
                raise CodegenError("continue outside loop")
            if isinstance(cl, str) and cl.startswith("__CONT"):
                lid = self._cont_marker_ids.get(cl)
                if lid is None:
                    lid = self.w.next_label()
                    self._cont_marker_ids[cl] = lid
                out.append(f"JMP,L{lid}\n")
            else:
                out.append(f"JMP,L{cl}\n")

    def _lower_return(self, r: Return, out: list[str], temps: list) -> None:
        e = r.expr
        while isinstance(e, Cast):
            e = e.operand
        avant = getattr(self, "_ternaire_retourne", None)
        self._ternaire_retourne = e if isinstance(e, Conditional) else None
        try:
            self._lower_return_corps(r, out, temps)
        finally:
            self._ternaire_retourne = avant

    def _lower_return_corps(self, r: Return, out: list[str], temps: list) -> None:
        if r.expr is None:
            if r.line and r.col:
                out.append(f"LINE,{r.line},{r.col}\n")
            out.append(f"END,{self._current_fn_name}\n")
            return
        if getattr(self, "_ret_agg_type", None) is not None \
                and isinstance(r.expr, Call) and isinstance(r.expr.func, Identifier) \
                and self._agregat_param_cache(self._expr_type(r.expr)) \
                and not _genv("V2_NO_AGREGAT_DEST_DIRECTE"):
            self._agg_dest_pour = (id(r.expr), "P1")
            try:
                self._lower_expr(r.expr, out, temps)
            finally:
                self._agg_dest_pour = None
            out.append(f"END,{self._current_fn_name}\n")
            self._returns_seen += 1
            return
        if getattr(self, "_ret_agg_type", None) is not None:
            val = self._lower_expr(r.expr, out, temps)
            tag_id = self._alloc(out, self.w.type_id(self._ret_agg_type))
            ptr_id = self._alloc(
                out, self.w.type_id(PtrType(target=self._ret_agg_type)))
            out.append(f"=,T{ptr_id},P1,T{ptr_id}\n")
            out.append(f"=,*T{ptr_id},{val.value},T{tag_id}\n")
            out.append(f"END,{self._current_fn_name}\n")
            self._returns_seen += 1
            return
        return_type_id = self.w.type_id(self._current_fn_type.return_type)
        delay_ret_alloc = self._expr_has_synthetic_volatile_cast(r.expr)
        if delay_ret_alloc:
            self._predeclare_synthetic_volatile_types(r.expr, out)
        if self._returns_seen == 0 and self._has_eager_t1:
            ret_tid = self._ret_t1_id
        else:
            ret_tid = self._alloc(out, return_type_id)
        if isinstance(r.expr, IntLiteral):
            rt = self._current_fn_type.return_type
            if isinstance(rt, IntType):
                force = self._literal_prefix_for(rt)
            else:
                force = "#"
            result = self._lower_int_lit(r.expr, force_prefix=force)
        elif (isinstance(r.expr, Cast)
                and isinstance(r.expr.target_type, PtrType)
                and self._ptr_const_value(r.expr) is not None):
            cv = self._ptr_const_value(r.expr) & 0xffffffff
            result = _ExprResult(value=f"#LU{cv}", type_tag=f"T{ret_tid}")
        elif (
            isinstance(r.expr, BinaryOp)
            and isinstance(self._current_fn_type.return_type, IntType)
            and self._current_fn_type.return_type.nbytes == 2
            and not self._current_fn_type.return_type.signed
            and self._is_bitpack_chain(r.expr)
        ):
            bitpack_tid = self._alloc(out, TYPE_UINT)
            self._lower_bitpack_into(r.expr, bitpack_tid, out, temps)
            result = _ExprResult(value=f"T{bitpack_tid}", type_tag=f"T{bitpack_tid}")
        elif (
            isinstance(r.expr, BinaryOp)
            and r.expr.op in ("+", "-", "*", "/", "%", "<<", ">>")
            and isinstance(self._current_fn_type.return_type, IntType)
            and self._current_fn_type.return_type.nbytes >= 2
            and not self._octet_survit_xo(r.expr)
            and self._binop_promoted_type_id(r.expr.left, r.expr.right, r.expr.op) in (2, 3)
        ):
            result = self._lower_binop(
                r.expr, out, temps, force_promoted_type_id=TYPE_INT
            )
        elif (
            isinstance(r.expr, BinaryOp)
            and r.expr.op in ("+", "-", "*", "/", "%", "&", "|", "^")
            and return_type_id >= FIRST_USER_TYPE_ID
            and self._binop_promoted_type_id(r.expr.left, r.expr.right, r.expr.op) in (2, 3)
        ):
            result = self._lower_binop(
                r.expr, out, temps, result_type_override=return_type_id
            )
        else:
            result = self._lower_expr(r.expr, out, temps)
        self._returns_seen += 1
        out.append(f"=,A,{result.value},T{ret_tid}\n")
        out.append(f"END,{self._current_fn_name}\n")

    def _return_type_signed(self) -> bool:
        ft = self._current_fn_type
        if ft is None:
            return True
        rt = ft.return_type
        if isinstance(rt, IntType):
            return rt.signed
        return True

    def _lower_expr(self, e: Expr, out: list[str], temps: list) -> "_ExprResult":
        if isinstance(e, _ValeurAbaissee):
            return _ExprResult(value=e.valeur, type_tag=e.valeur)
        if isinstance(e, IntLiteral):
            return self._lower_int_lit(e)
        if isinstance(e, Identifier):
            return self._lower_ident(e, out, temps)
        if isinstance(e, BinaryOp):
            if e.op in ("<", "<=", ">", ">=", "==", "!=") \
                    and not _genv("V2_NO_PLIE_COMPARAISON"):
                res = self._plie_comparaison(e)
                if res is None:
                    res = self._plie_cmp_octet_hors_domaine(e)
                if res is not None:
                    return _ExprResult(value=f"#{res}", type_tag="T1")
            if e.op in ("&&", "||") and not _genv("V2_NO_PLIE_LOGIQUE"):
                v = self._const_int_value(e)
                if v is None:
                    v = self._const_cond_value(e)
                if v is not None:
                    return _ExprResult(value=f"#{v}", type_tag="T1")
            r = self._lower_binop(e, out, temps)
            if e.op == "-" and not _genv("V2_NO_PTRDIFF_ECHELLE"):
                lt, rt = self._expr_type(e.left), self._expr_type(e.right)
                if self._ptr_ou_tableau(lt) and self._ptr_ou_tableau(rt):
                    cible = lt.element if isinstance(lt, ArrayType) else lt.target
                    n = self.w.sizeof_type(cible) or 1
                    if n > 1:
                        tid = self._alloc(out, TYPE_S32)
                        out.append(f"/,{r.value},#L{n},T{tid}\n")
                        return _ExprResult(value=f"T{tid}", type_tag=f"T{tid}")
            return r
        if isinstance(e, Assignment):
            return self._lower_assign(e, out, temps)
        if isinstance(e, UnaryOp):
            return self._lower_unary(e, out, temps)
        if isinstance(e, Call):
            return self._lower_call(e, out, temps)
        if isinstance(e, Cast):
            return self._lower_cast(e, out, temps)
        if isinstance(e, MemberAccess):
            return self._lower_member(e, out, temps)
        if isinstance(e, ArrayIndex):
            return self._lower_array_index(e, out, temps)
        if isinstance(e, Conditional):
            return self._lower_conditional(e, out, temps)
        if isinstance(e, Comma):
            return self._lower_comma(e, out, temps)
        if isinstance(e, StringLiteral):
            return self._lower_string_literal(e, out, temps)
        if isinstance(e, Sizeof):
            v = self._const_int_value(e)
            if v is None:
                raise CodegenError("sizeof d'un type de taille inconnue")
            return self._lower_const_int_value(v, "#U", TYPE_UINT)
        raise CodegenError(f"unsupported expr {type(e).__name__}")

    def _lower_string_literal(self, e: StringLiteral, out: list[str],
                              temps: list) -> "_ExprResult":
        pre = self._preemitted_strings.get(id(e))
        if pre is not None:
            sid, char_ptr_id = pre
        else:
            sid, char_ptr_id = self._emit_string_static(e, out)
        addr_tid = self._alloc(out, char_ptr_id)
        out.append(f"ADDR,S{sid},,T{addr_tid}\n")
        return _ExprResult(value=f"T{addr_tid}", type_tag=f"T{addr_tid}")

    def _emit_string_static(self, e: StringLiteral, out: list[str]) -> tuple[int, int]:
        const_char = IntType(nbytes=1, signed=True, kind="char",
                             qualifiers=frozenset({"const"}))
        elem_id = self.w.type_id(const_char)
        char_ptr_id = self.w.type_id(PtrType(target=const_char))
        length = len(e.value) + 1
        arr_type = ArrayType(element=const_char, size=IntLiteral(value=length))
        key = self.w._type_key(arr_type)
        _perm = self.w._user_type_ids.get(key)
        if _perm is not None and _perm < 40000:
            arr_id = _perm
        elif key in self._str_synth_cache:
            arr_id = self._str_synth_cache[key]
        else:
            arr_id = self.w.next_synthetic_decl_id()
            ptr_id = self.w.next_synthetic_decl_id()
            out.append(f"\t{arr_id},a,{elem_id},1,{length}\n")
            out.append(f"\t{ptr_id},p,{arr_id},1\n")
            self._str_synth_cache[key] = arr_id
        sid = self.w.next_static()
        scope = getattr(self.w, "block_counter", 1) or 1
        out.append(f'\tS{sid},"",{arr_id},3,{scope},3,3\n')
        esc = _z_tac(e.value)
        out.append(f'\t,Z{esc}\n')
        return (sid, char_ptr_id)

    def _prepare_member_ptr(
        self,
        e: MemberAccess,
        out: list[str],
        temps: list,
        preassigned_ptr_tid: Optional[int] = None,
    ) -> Optional[tuple[int, str, int]]:
        struct = self._struct_of_member(e)
        if struct is None or not struct.fields:
            return None
        info = self._find_struct_field(struct, e.field)
        if info is None:
            return None
        field_decl, offset = info
        field_type = field_decl.type
        field_typedef_id = self.w.type_id(field_type)
        cont_quals = self._member_container_quals(e)
        if cont_quals & {"const", "volatile"} and not (
            getattr(field_type, "qualifiers", frozenset()) & {"const", "volatile"}
        ):
            ch = "c" if "const" in cont_quals else "v"
            qual_field = self.w._qual_wrapper_of_id(field_typedef_id, ch)
            wrapper_id = self.w.emit_user_ptr_wrapper(qual_field)
        else:
            wrapper_id = self.w.get_field_ptr_wrapper(field_typedef_id)
            if wrapper_id is None:
                wrapper_id = self.w.type_id(PtrType(target=field_type))
        ptr_tid = preassigned_ptr_tid if preassigned_ptr_tid is not None else self._alloc(out, wrapper_id)
        b_obj, b_arrow = e.obj, e.arrow
        while (not b_arrow and isinstance(b_obj, MemberAccess)
               and isinstance(self._expr_type(b_obj), (StructType, UnionType))):
            outer = self._struct_of_member(b_obj)
            oinfo = self._find_struct_field(outer, b_obj.field) if outer else None
            if oinfo is None:
                break
            offset += oinfo[1]
            b_obj, b_arrow = b_obj.obj, b_obj.arrow
        e_obj, e_arrow = b_obj, b_arrow
        if (not e_arrow and isinstance(e_obj, ArrayIndex)
                and self._const_int_value(e_obj.index) == 0
                and isinstance(self._expr_type(e_obj.array), PtrType)):
            base_ref = self._lower_expr(e_obj.array, out, temps).value
        elif not e_arrow and isinstance(e_obj, ArrayIndex):
            elem_val = self._lower_array_index(e_obj, out, temps).value
            base_ref = elem_val[1:] if elem_val.startswith("*") else elem_val
        elif (not e_arrow and isinstance(e_obj, Identifier)
              and isinstance(self._expr_type(e_obj), (StructType, UnionType))):
            st = self._expr_type(e_obj)
            base_ptr_id = self.w.emit_user_ptr_wrapper(self.w.type_id(st))
            addr_tid = self._alloc(out, base_ptr_id)
            out.append(f"ADDR,{self._name_ref(e_obj.name)},,T{addr_tid}\n")
            base_ref = f"T{addr_tid}"
        else:
            base_ref = self._lower_expr(e_obj, out, temps).value
        return (ptr_tid, base_ref, offset)

    def _member_base_ref(self, e: MemberAccess, out: list[str], temps: list) -> str:
        return self._obj_base_ref(e.obj, e.arrow, out, temps)

    def _obj_base_ref(self, e_obj: Expr, arrow: bool,
                      out: list[str], temps: list) -> str:
        if not arrow and isinstance(e_obj, Call):
            return self._lower_expr(e_obj, out, temps).value
        if (not arrow and isinstance(e_obj, Identifier)
                and isinstance(self._expr_type(e_obj), (StructType, UnionType))):
            st = self._expr_type(e_obj)
            base_ptr_id = self.w.emit_user_ptr_wrapper(self.w.type_id(st))
            addr_tid = self._alloc(out, base_ptr_id)
            out.append(f"ADDR,{self._name_ref(e_obj.name)},,T{addr_tid}\n")
            return f"T{addr_tid}"
        if not arrow and isinstance(e_obj, ArrayIndex):
            v = self._lower_array_index(e_obj, out, temps).value
            return v[1:] if v.startswith("*") else v
        if not arrow and isinstance(e_obj, MemberAccess) \
                and isinstance(self._expr_type(e_obj), (StructType, UnionType)) \
                and not _genv("V2_NO_SOUS_STRUCT_ADDR"):
            v = self._lower_expr(e_obj, out, temps).value
            return v[1:] if v.startswith("*") else v
        return self._lower_expr(e_obj, out, temps).value

    def _member_ptr_wrapper_id(self, e: MemberAccess) -> Optional[int]:
        struct = self._struct_of_member(e)
        if struct is None or not struct.fields:
            return None
        info = self._find_struct_field(struct, e.field)
        if info is None:
            return None
        field_type = info[0].type
        field_typedef_id = self.w.type_id(field_type)
        cont_quals = self._member_container_quals(e)
        if cont_quals & {"const", "volatile"} and not (
            getattr(field_type, "qualifiers", frozenset()) & {"const", "volatile"}
        ):
            ch = "c" if "const" in cont_quals else "v"
            qual_field = self.w._qual_wrapper_of_id(field_typedef_id, ch)
            return self.w.emit_user_ptr_wrapper(qual_field)
        wrapper_id = self.w.get_field_ptr_wrapper(field_typedef_id)
        if wrapper_id is None:
            wrapper_id = self.w.type_id(PtrType(target=field_type))
        return wrapper_id

    def _lower_member(self, e: MemberAccess, out: list[str], temps: list) -> "_ExprResult":
        _ft = self._expr_type(e)
        if isinstance(_ft, ArrayType) \
                and not _genv("V2_NO_MEMBRE_TABLEAU_DEGRADE"):
            return self._lower_array_decay(e, _ft, out, temps)
        prepared = self._prepare_member_ptr(e, out, temps)
        if prepared is None:
            obj_res = self._lower_expr(e.obj, out, temps)
            tid = self._alloc(out, TYPE_UINT)
            sep = "->" if e.arrow else "."
            out.append(f"=,T{tid},{obj_res.value}{sep}{e.field},T{tid}\n")
            return _ExprResult(value=f"T{tid}", type_tag=f"T{tid}")
        ptr_tid, base_ref, offset = prepared
        out.append(f"+,{base_ref},#LU{offset},T{ptr_tid}\n")
        return _ExprResult(value=f"*T{ptr_tid}", type_tag=f"T{ptr_tid}")

    @staticmethod
    def _sans_deref(ref: str) -> str:
        return ref[1:] if ref.startswith("*") else ref

    def _lower_array_index(self, e: ArrayIndex, out: list[str], temps: list) -> "_ExprResult":
        arr_type = self._expr_type(e.array)
        _reste_tableau = (isinstance(arr_type, (ArrayType, PtrType))
                          and isinstance(getattr(arr_type, "element", None)
                                         or getattr(arr_type, "target", None),
                                         ArrayType))
        if isinstance(arr_type, PtrType):
            ptr_ref = self._lower_pointer_index_ref(e, arr_type, out, temps)
            if _reste_tableau:
                ptr_ref = self._sans_deref(ptr_ref)
            return _ExprResult(value=ptr_ref, type_tag=ptr_ref.replace("*", ""))
        if isinstance(arr_type, ArrayType):
            if self._is_array_param(e.array):
                ptr_type = PtrType(target=arr_type.element, far=True)
                ptr_ref = self._lower_pointer_index_ref(e, ptr_type, out, temps)
                if _reste_tableau:
                    ptr_ref = self._sans_deref(ptr_ref)
                return _ExprResult(value=ptr_ref, type_tag=ptr_ref.replace("*", ""))
            if isinstance(e.array, MemberAccess):
                ptr_ref = self._lower_member_array_index_ref(e, arr_type, out, temps)
                if ptr_ref is not None:
                    if _reste_tableau:
                        ptr_ref = self._sans_deref(ptr_ref)
                    return _ExprResult(value=ptr_ref,
                                       type_tag=ptr_ref.replace("*", ""))
            ptr_ref = self._lower_array_element_ref(e, out, temps)
            if _reste_tableau:
                ptr_ref = self._sans_deref(ptr_ref)
            return _ExprResult(value=ptr_ref, type_tag=ptr_ref.replace("*", ""))
        arr_res = self._lower_expr(e.array, out, temps)
        idx_res = self._lower_expr(e.index, out, temps)
        addr_tid = self._alloc(out, TYPE_UINT)
        out.append(f"+,{arr_res.value},{idx_res.value},T{addr_tid}\n")
        val_tid = self._alloc(out, TYPE_UINT)
        out.append(f"=,T{val_tid},*T{addr_tid},T{val_tid}\n")
        return _ExprResult(value=f"T{val_tid}", type_tag=f"T{val_tid}")

    @staticmethod
    def _is_simple_int_lit_expr(x: Expr) -> bool:
        return isinstance(x, IntLiteral) or (
            isinstance(x, UnaryOp) and x.op == "-"
            and isinstance(x.operand, IntLiteral))

    def _is_pointer_const_ternary(self, e: Expr) -> bool:
        if not isinstance(e, Conditional):
            return False
        then_type = self._expr_type(e.then_val)
        then_cv = self._ptr_const_value(e.then_val) if isinstance(e.then_val, Cast) and isinstance(e.then_val.target_type, PtrType) else None
        else_cv = self._ptr_const_value(e.else_val) if isinstance(e.else_val, Cast) and isinstance(e.else_val.target_type, PtrType) else None
        return (then_cv is not None and else_cv is not None
                and isinstance(then_type, PtrType))

    def _conditional_result_type_id(self, e: Conditional) -> int:
        if (isinstance(e.then_val, StringLiteral)
                and isinstance(e.else_val, StringLiteral)):
            const_char = IntType(nbytes=1, signed=True, kind="char",
                                 qualifiers=frozenset({"const"}))
            return self.w.type_id(PtrType(target=const_char))
        then_type = self._expr_type(e.then_val)
        else_type = self._expr_type(e.else_val)
        if not _genv("V2_NO_TERNAIRE_BRAS_BINOP"):
            def _type_bras(x, t):
                if t is None and isinstance(x, BinaryOp) and x.op in ("<<", ">>") \
                        and not _genv("V2_NO_TERNAIRE_BRAS_DECALAGE"):
                    _tl = self._expr_type(x.left)
                    if isinstance(_tl, IntType):
                        return _tl
                if t is None and isinstance(x, BinaryOp) and x.op in (
                        "+", "-", "*", "/", "%", "&", "|", "^"):
                    tid = self._binop_promoted_type_id(x.left, x.right, x.op)
                    if tid in (2, 3):
                        return IntType(nbytes=1, signed=(tid == 2), kind="char")
                    return _TYPE_ID_TO_TYPE.get(tid)
                if t is None and isinstance(x, Conditional) \
                        and not _genv("V2_NO_TERNAIRE_BRAS_TERNAIRE"):
                    tid = self._conditional_result_type_id(x)
                    if tid in (2, 3):
                        return IntType(nbytes=1, signed=(tid == 2), kind="char")
                    return _TYPE_ID_TO_TYPE.get(tid)
                return t
            then_type = _type_bras(e.then_val, then_type)
            else_type = _type_bras(e.else_val, else_type)
        if isinstance(then_type, PtrType) or isinstance(else_type, PtrType):
            ptr_type = (then_type if isinstance(then_type, PtrType)
                        else else_type)
            return self.w.type_id(ptr_type)
        def _est_cmp(x):
            return (isinstance(x, BinaryOp) and x.op in (
                "<", "<=", ">", ">=", "==", "!=", "&&", "||")) \
                or (isinstance(x, UnaryOp) and x.op == "!")
        if (_est_cmp(e.then_val) or _est_cmp(e.else_val)) \
                and not _genv("V2_NO_TERNAIRE_BRAS_COMPARAISON"):
            autre = e.else_val if _est_cmp(e.then_val) else e.then_val
            if _est_cmp(autre):
                return TYPE_INT
            ta = else_type if _est_cmp(e.then_val) else then_type
            if isinstance(ta, IntType):
                if ta.nbytes == 4:
                    return TYPE_S32 if ta.signed else TYPE_U32
                if ta.nbytes == 2 and not ta.signed:
                    return TYPE_UINT
                return TYPE_INT
        result_type_id = TYPE_INT
        if isinstance(then_type, IntType) and isinstance(else_type, IntType):
            result_type_id = self._binop_promoted_type_id(e.then_val, e.else_val, "+")
        elif isinstance(self._current_fn_type.return_type, IntType):
            rt = self._current_fn_type.return_type
            if rt.nbytes == 4:
                result_type_id = TYPE_U32 if not rt.signed else TYPE_S32
            elif rt.nbytes == 1:
                result_type_id = 3 if not rt.signed else 2
            elif not rt.signed:
                result_type_id = TYPE_U16
        if (isinstance(e.then_val, IntLiteral)
                and isinstance(e.else_val, IntLiteral)
                and isinstance(self._current_fn_type.return_type, IntType)
                and (_genv("V2_NO_TERNAIRE_HORS_RETOUR")
                     or e is getattr(self, "_ternaire_retourne", None))):
            rt = self._current_fn_type.return_type
            if rt.nbytes == 1 and getattr(rt, "typedef_alias", None):
                result_type_id = self.w.type_id(rt)
            if rt.nbytes == 2 and not rt.signed:
                result_type_id = TYPE_U16
        if not _genv("V2_NO_TERNAIRE_OCTET_XO"):
            _to = self._ternaire_octet_xo(e)
            if _to is not None:
                result_type_id = _to
        ctx_tid = getattr(self, "_ternary_target_type_id", None)
        if (ctx_tid is not None
                and self._is_simple_int_lit_expr(e.then_val)
                and self._is_simple_int_lit_expr(e.else_val)):
            result_type_id = ctx_tid
        return result_type_id

    def _type_bras_octet_xo(self, x: Expr) -> Optional[int]:
        if self._cast_large(x):
            return None
        if isinstance(x, BinaryOp):
            if x.op in ("<<", ">>"):
                return self._type_bras_octet_xo(x.left) if self._octet_survit_xo(x) else None
            if x.op in ("+", "-", "*", "/", "%", "&", "|", "^") and (
                    self._is_byte_expressible(x) or self._arbre_octet_xo(x)):
                tid = self._binop_promoted_type_id(x.left, x.right, x.op)
                return tid if tid in (2, 3) else None
            return None
        if isinstance(x, UnaryOp):
            if x.op in ("~", "-") and self._const_int_value(x.operand) is None:
                return self._type_bras_octet_xo(x.operand)
            if not (x.op == "*" and not _genv("V2_NO_TERNAIRE_BRAS_DEREF")):
                return None
        t = self._expr_type(x)
        if isinstance(t, IntType) and t.nbytes == 1:
            return 2 if t.signed else 3
        return None

    def _ternaire_octet_xo(self, e: Conditional) -> Optional[int]:
        non_signe, variable = False, False
        for x in (e.then_val, e.else_val):
            v = None if self._cast_large(x) else self._const_int_value(x)
            if v is not None and isinstance(x, BinaryOp) and x.op in ("<<", ">>") \
                    and not _genv("V2_NO_TERNAIRE_CST_DECALAGE_INT"):
                return None
            if v is not None and isinstance(x, BinaryOp) \
                    and not _genv("V2_NO_TERNAIRE_CST_32"):
                _tx = self._expr_type(x)
                if isinstance(_tx, IntType) and _tx.nbytes == 4:
                    return None
            if v is not None and isinstance(x, (BinaryOp, Cast)) \
                    and not _genv("V2_NO_TERNAIRE_CST_OCTET_TYPEE"):
                _tc = self._type_bras_octet_xo(x)
                if _tc is not None:
                    non_signe |= _tc == 3
                    continue
            if v is not None:
                if not -128 <= v <= 255:
                    return None
                non_signe |= v > 127
                continue
            tid = self._type_bras_octet_xo(x)
            if tid is None:
                return None
            variable = True
            non_signe |= tid == 3
        if not variable:
            return None
        return 3 if non_signe else 2

    def _lower_ternary_cond(self, cond: Expr, out: list[str], temps: list) -> "_ExprResult":
        prev = getattr(self, "_in_ternary_cond", False)
        self._in_ternary_cond = True
        try:
            return self._lower_cond(cond, out, temps)
        finally:
            self._in_ternary_cond = prev

    def _lower_conditional(self, e: Conditional, out: list[str], temps: list,
                           preassigned_tid: Optional[int] = None) -> "_ExprResult":
        if self._is_function_name(e.then_val) and self._is_function_name(e.else_val) \
                and not _genv("V2_NO_TERNAIRE_FONCTIONS"):
            fn_t = self._expr_type(e.then_val)
            ptr_id = self.w.type_id(PtrType(target=fn_t))
            result_tid = (preassigned_tid if preassigned_tid is not None
                          else self._alloc(out, ptr_id))
            cond_res = self._lower_ternary_cond(e.cond, out, temps)
            l_end = self.w.next_label()
            l_else = self.w.next_label()
            out.append(f"FALSE,{cond_res.value},,L{l_else}\n")
            t_tid = self._alloc(out, ptr_id)
            out.append(f"ADDR,@_{e.then_val.name},,T{t_tid}\n")
            out.append(f"=,T{result_tid},T{t_tid},T{result_tid}\n")
            out.append(f"JMP,L{l_end}\n")
            out.append(f"LAB,L{l_else}\n")
            e_tid = self._alloc(out, ptr_id)
            out.append(f"ADDR,@_{e.else_val.name},,T{e_tid}\n")
            out.append(f"=,T{result_tid},T{e_tid},T{result_tid}\n")
            out.append(f"LAB,L{l_end}\n")
            return _ExprResult(value=f"T{result_tid}", type_tag=f"T{result_tid}")
        then_type = self._expr_type(e.then_val)
        else_type = self._expr_type(e.else_val)
        then_cv = self._ptr_const_value(e.then_val) if isinstance(e.then_val, Cast) and isinstance(e.then_val.target_type, PtrType) else None
        else_cv = self._ptr_const_value(e.else_val) if isinstance(e.else_val, Cast) and isinstance(e.else_val.target_type, PtrType) else None
        if (then_cv is not None and else_cv is not None
                and isinstance(then_type, PtrType)):
            ptr_type_id = self.w.type_id(then_type)
            result_tid = (preassigned_tid if preassigned_tid is not None
                          else self._alloc(out, ptr_type_id))
            out.append(f"=,T{result_tid},#LU{else_cv & 0xffffffff},T{result_tid}\n")
            cond_res = self._lower_ternary_cond(e.cond, out, temps)
            l_done = self.w.next_label()
            out.append(f"FALSE,{cond_res.value},,L{l_done}\n")
            out.append(f"=,T{result_tid},#LU{then_cv & 0xffffffff},T{result_tid}\n")
            out.append(f"LAB,L{l_done}\n")
            return _ExprResult(value=f"T{result_tid}", type_tag=f"T{result_tid}")
        result_type_id = self._conditional_result_type_id(e)
        def _branch_value(expr: Expr) -> "_ExprResult":
            expr_type = self._expr_type(expr)
            expr_type_id = (
                self.w.base_type_id(expr_type)
                if isinstance(expr_type, IntType)
                else (self.w.type_id(expr_type) if expr_type is not None else None)
            )
            if expr_type_id is not None and expr_type_id != result_type_id:
                branch_tid = self._alloc(out, result_type_id)
                res = self._lower_expr(expr, out, temps)
                out.append(f"=,T{branch_tid},{res.value},T{branch_tid}\n")
                return _ExprResult(value=f"T{branch_tid}", type_tag=f"T{branch_tid}")
            res = self._lower_expr(expr, out, temps)
            return res
        def _simple_int_const(expr: Expr):
            if isinstance(expr, IntLiteral):
                return expr.value
            if (isinstance(expr, UnaryOp) and expr.op == "-"
                    and isinstance(expr.operand, IntLiteral)):
                return -expr.operand.value
            return None

        result_tid = (preassigned_tid if preassigned_tid is not None
                      else self._alloc(out, result_type_id))
        else_const = _simple_int_const(e.else_val)
        if else_const is not None:
            else_res = self._lower_const_int_value(
                else_const,
                self._literal_prefix_for_type_id(result_type_id),
                result_type_id,
            )
            out.append(f"=,T{result_tid},{else_res.value},T{result_tid}\n")

            def _emit_then() -> None:
                then_const = _simple_int_const(e.then_val)
                if then_const is not None:
                    then_res = self._lower_const_int_value(
                        then_const,
                        self._literal_prefix_for_type_id(result_type_id),
                        result_type_id,
                    )
                else:
                    then_res = _branch_value(e.then_val)
                out.append(f"=,T{result_tid},{then_res.value},T{result_tid}\n")

            if self._is_pure_and_chain(e.cond) or self._is_pure_or_chain(e.cond):
                l_end = self.w.next_label()
                l_then = self.w.next_label()
                l_skip = self.w.next_label()
                if e.cond.op == "&&":
                    self._emit_and_operand(e.cond.left, l_skip, out, temps)
                    self._emit_and_operand(e.cond.right, l_skip, out, temps)
                else:
                    self._emit_or_operand(e.cond.left, l_then, l_skip, False, out, temps)
                    self._emit_or_operand(e.cond.right, l_then, l_skip, True, out, temps)
                out.append(f"LAB,L{l_then}\n")
                _emit_then()
                out.append(f"LAB,L{l_skip}\n")
                out.append(f"LAB,L{l_end}\n")
            else:
                cond_res = self._lower_ternary_cond(e.cond, out, temps)
                l_done = self.w.next_label()
                out.append(f"FALSE,{cond_res.value},,L{l_done}\n")
                _emit_then()
                out.append(f"LAB,L{l_done}\n")
        else:
            cond_res = self._lower_ternary_cond(e.cond, out, temps)
            l_end = self.w.next_label()
            l_else = self.w.next_label()
            out.append(f"FALSE,{cond_res.value},,L{l_else}\n")
            then_res = _branch_value(e.then_val)
            out.append(f"=,T{result_tid},{then_res.value},T{result_tid}\n")
            out.append(f"JMP,L{l_end}\n")
            out.append(f"LAB,L{l_else}\n")
            else_res = _branch_value(e.else_val)
            out.append(f"=,T{result_tid},{else_res.value},T{result_tid}\n")
            out.append(f"LAB,L{l_end}\n")
        return _ExprResult(value=f"T{result_tid}", type_tag=f"T{result_tid}")

    def _lower_comma(self, e: Comma, out: list[str], temps: list) -> "_ExprResult":
        result: Optional[_ExprResult] = None
        for x in e.exprs:
            result = self._lower_expr(x, out, temps)
        return result if result is not None else _ExprResult(value="#0", type_tag="T1")

    def _lower_folded_const(self, value: int, type_id: int) -> "_ExprResult":
        if type_id == TYPE_U32:
            return _ExprResult(value=f"#LU{value & 0xFFFFFFFF}", type_tag="T1")
        if type_id == TYPE_S32:
            return _ExprResult(value=f"#L{value & 0xFFFFFFFF}", type_tag="T1")
        if type_id == TYPE_UINT:
            return _ExprResult(value=f"#U{value & 0xFFFF}", type_tag="T1")
        return _ExprResult(value=f"#{value}", type_tag="T1")

    def _lower_int_lit(self, e: IntLiteral, force_prefix: Optional[str] = None) -> "_ExprResult":
        if force_prefix is not None:
            prefix = force_prefix
        elif e.suffix == "UL":
            prefix = "#LU"
        elif e.suffix == "L":
            prefix = "#L"
        elif e.suffix == "U":
            prefix = "#U"
        else:
            prefix = "#"
        return _ExprResult(value=f"{prefix}{e.value}", type_tag="T1")

    def _lower_logical_binop(self, e: BinaryOp, out: list[str], temps: list) -> "_ExprResult":
        result_tid = self._alloc(out, TYPE_U16)
        out.append(f"=,T{result_tid},#U0,T{result_tid}\n")
        self.w.next_label()
        self.w.next_label()
        l_end = self.w.next_label()
        left_cond = self._lower_cond(e.left, out, temps)
        if e.op == "&&":
            l_set = self.w.next_label()
            l_done = self.w.next_label()
            out.append(f"FALSE,{left_cond.value},,L{l_done}\n")
            right_cond = self._lower_cond(e.right, out, temps)
            out.append(f"FALSE,{right_cond.value},,L{l_done}\n")
            out.append(f"LAB,L{l_set}\n")
            out.append(f"=,T{result_tid},#U1,T{result_tid}\n")
            out.append(f"LAB,L{l_done}\n")
        else:
            l_set = self.w.next_label()
            l_done = self.w.next_label()
            out.append(f"TRUE,{left_cond.value},,L{l_set}\n")
            right_cond = self._lower_cond(e.right, out, temps)
            out.append(f"FALSE,{right_cond.value},,L{l_done}\n")
            out.append(f"LAB,L{l_set}\n")
            out.append(f"=,T{result_tid},#U1,T{result_tid}\n")
            out.append(f"LAB,L{l_done}\n")
        out.append(f"LAB,L{l_end}\n")
        return _ExprResult(value=f"T{result_tid}", type_tag=f"T{result_tid}")

    @staticmethod
    def _type_width_bits(type_id: int) -> int:
        if type_id in (2, 3):
            return 8
        if type_id in (8, 9):
            return 32
        return 16

    @staticmethod
    def _literal_prefix_for_type_id(type_id: int) -> str:
        if type_id == TYPE_U32:
            return "#LU"
        if type_id == TYPE_S32:
            return "#L"
        if type_id in (TYPE_U16, TYPE_UINT):
            return "#U"
        return "#"

    def _gauche_cst_decalage(self, v: int, type_id: int) -> "_ExprResult":
        pre = self._literal_prefix_for_type_id(type_id)
        if type_id in (TYPE_S32, TYPE_INT, TYPE_S16, TYPE_S8) and v < 0:
            return _ExprResult(value=f"{pre}{v}", type_tag="T1")
        return self._lower_const_int_value(v, pre, type_id)

    def _lower_const_int_value(
        self,
        value: int,
        force_prefix: str,
        type_id: int,
    ) -> "_ExprResult":
        if force_prefix == "#" and value < 0:
            return _ExprResult(value=f"#{value}", type_tag="T1")
        mask = (1 << self._type_width_bits(type_id)) - 1
        return _ExprResult(value=f"{force_prefix}{value & mask}", type_tag="T1")

    def _const_cond_value(self, e: Expr) -> Optional[int]:
        if isinstance(e, UnaryOp) and e.op == "!":
            inner = self._const_cond_value(e.operand)
            return None if inner is None else (1 - inner)
        if isinstance(e, BinaryOp) and e.op in ("&&", "||") \
                and not _genv("V2_NO_PLIE_LOGIQUE_CMP"):
            g = self._const_cond_value(e.left)
            d = self._const_cond_value(e.right)
            absorbant = 0 if e.op == "&&" else 1
            if g == absorbant:
                return absorbant
            if g is not None and d is not None:
                return d
            if d == absorbant and self._expr_sans_effet(e.left):
                return absorbant
            return None
        bounded = self._byte_range_comparison_value(e)
        if bounded is not None:
            return bounded
        v = self._const_int_value(e)
        if v is None:
            return None
        return 1 if v != 0 else 0

    def _byte_range_comparison_value(self, e: Expr) -> Optional[int]:
        if not (isinstance(e, BinaryOp)
                and e.op in ("==", "!=", "<", "<=", ">", ">=")):
            return None
        lc = self._const_int_value(e.left)
        rc = self._const_int_value(e.right)
        if (lc is None) == (rc is None):
            return None
        value_expr = e.right if lc is not None else e.left
        constant = lc if lc is not None else rc
        _cst_e = e.left if lc is not None else e.right
        _tce = self._expr_type(_cst_e)
        _tve = self._expr_type(value_expr)
        _expr32 = (isinstance(_tce, IntType) and _tce.nbytes == 4
                   and isinstance(_tve, IntType) and _tve.nbytes in (1, 2)
                   and (_tce.signed or not _tve.signed)
                   and self._expr_sans_effet(value_expr)
                   and not _genv("V2_NO_REPLI_CMP_EXPR32"))
        if not isinstance(value_expr, (Identifier, MemberAccess)) and not _expr32 \
                and (_genv("V2_NO_REPLI_CMP_LVALUE")
                     or not self._lvalue_sans_effet(value_expr)):
            return None
        if isinstance(_tce, IntType) and _tce.nbytes == 4 and not _tce.signed \
                and isinstance(_tve, IntType) and _tve.signed \
                and not _genv("V2_NO_REPLI_CMP_UL_SIGNE"):
            return None
        if isinstance(_tce, IntType) and _tce.nbytes == 2 and not _tce.signed \
                and isinstance(_tve, IntType) and _tve.signed \
                and (_tve.nbytes == 2 or not _genv("V2_NO_CMP_S8_U16")) \
                and not _genv("V2_NO_REPLI_CMP_U16_SIGNE"):
            return None
        t = self._expr_type(value_expr)
        if (not isinstance(t, IntType) or t.nbytes not in (1, 2)
                or "volatile" in getattr(t, "qualifiers", frozenset())):
            return None
        if t.nbytes == 2:
            _cst = e.left if lc is not None else e.right
            _decimal_long = (32768 <= constant <= 65535
                             and isinstance(_cst, IntLiteral)
                             and _cst.suffix == "" and _cst.decimal
                             and not _genv("V2_NO_REPLI_CMP_DECIMAL"))
            _tc = self._expr_type(_cst)
            if (isinstance(_tc, IntType) and _tc.nbytes == 4 and _tc.signed
                    and not _genv("V2_NO_REPLI_CMP_LONG")):
                _decimal_long = True
            if (_expr32 and isinstance(_tc, IntType) and _tc.nbytes == 4
                    and not t.signed):
                _decimal_long = True
            if _genv("V2_NO_REPLI_CMP_16") \
                    or (-32768 <= constant <= 65535 and not _decimal_long):
                return None
            lo, hi = ((-32768, 32767) if t.signed else (0, 65535))
        else:
            lo, hi = ((-128, 127) if t.signed else (0, 255))
        op = e.op
        if lc is not None:
            op = {"<": ">", "<=": ">=", ">": "<", ">=": "<=",
                  "==": "==", "!=": "!="}[op]
        if op == "==" and not (lo <= constant <= hi):
            return 0
        if op == "!=" and not (lo <= constant <= hi):
            return 1
        if op == "<":
            return 1 if hi < constant else (0 if lo >= constant else None)
        if op == "<=":
            return 1 if hi <= constant else (0 if lo > constant else None)
        if op == ">":
            return 1 if lo > constant else (0 if hi <= constant else None)
        if op == ">=":
            return 1 if lo >= constant else (0 if hi < constant else None)
        return None

    def _expr_sans_effet(self, e: Expr) -> bool:
        if isinstance(e, IntLiteral):
            return True
        if "volatile" in getattr(self._expr_type(e), "qualifiers", frozenset()):
            return False
        if isinstance(e, Cast):
            return isinstance(self._expr_type(e), IntType) and self._expr_sans_effet(e.operand)
        if isinstance(e, BinaryOp):
            return self._expr_sans_effet(e.left) and self._expr_sans_effet(e.right)
        if isinstance(e, UnaryOp):
            if e.op in ("++", "--"):
                return False
            return self._expr_sans_effet(e.operand)
        if isinstance(e, Conditional):
            return all(self._expr_sans_effet(x) for x in (e.cond, e.then_val, e.else_val))
        if isinstance(e, ArrayIndex):
            return self._expr_sans_effet(e.array) and self._expr_sans_effet(e.index)
        if isinstance(e, MemberAccess):
            return self._expr_sans_effet(e.obj)
        return isinstance(e, Identifier)

    def _lvalue_sans_effet(self, e: Expr) -> bool:
        def non_volatile(x):
            return "volatile" not in getattr(self._expr_type(x), "qualifiers", frozenset())

        def pur(x):
            if isinstance(x, IntLiteral):
                return True
            if isinstance(x, Cast):
                return isinstance(self._expr_type(x), IntType) and pur(x.operand)
            if isinstance(x, BinaryOp):
                return x.op not in ("&&", "||") and pur(x.left) and pur(x.right)
            if isinstance(x, UnaryOp) and x.op in ("-", "~", "!", "+"):
                return pur(x.operand)
            return lval(x)

        def lval(x):
            if isinstance(x, Identifier):
                return non_volatile(x)
            if isinstance(x, MemberAccess):
                return non_volatile(x) and (pur(x.obj) if x.arrow else lval(x.obj))
            if isinstance(x, ArrayIndex):
                return non_volatile(x) and pur(x.array) and pur(x.index)
            if isinstance(x, UnaryOp) and x.op == "*" and not x.postfix:
                return non_volatile(x) and pur(x.operand)
            return False

        while isinstance(e, Cast):
            if not isinstance(self._expr_type(e), IntType):
                return False
            e = e.operand
        return isinstance(e, (ArrayIndex, UnaryOp, MemberAccess, Identifier)) and lval(e)

    def _cote_cmp_octet(self, x: Expr) -> Optional[tuple]:
        v = self._const_int_value(x)
        if v is not None:
            if isinstance(x, Cast) and isinstance(x.target_type, IntType) \
                    and x.target_type.nbytes == 1:
                return ("s" if x.target_type.signed else "u", True)
            if self._cast_large(x) or not -128 <= v <= 255:
                return None
            if v > 127 or (isinstance(x, IntLiteral) and "U" in x.suffix):
                return ("u", True)
            return ("s" if v < 0 else None, True)
        tid = self._type_bras_octet_xo(x)
        return None if tid is None else ("s" if tid == 2 else "u", False)

    def _cmp_octet_non_signe(self, e: BinaryOp) -> bool:
        if _genv("V2_NO_CMP_OCTET_NON_SIGNE"):
            return False
        g, d = self._cote_cmp_octet(e.left), self._cote_cmp_octet(e.right)
        if g is None or d is None:
            return False
        return {g[0], d[0]} >= {"s", "u"}

    def _plie_comparaison(self, e: BinaryOp) -> Optional[int]:
        va, vb = self._const_int_value(e.left), self._const_int_value(e.right)
        if va is None or vb is None:
            return None
        if self._cmp_octet_non_signe(e):
            a_, b_ = va & 0xFF, vb & 0xFF
            return int({"<": a_ < b_, "<=": a_ <= b_, ">": a_ > b_, ">=": a_ >= b_,
                        "==": a_ == b_, "!=": a_ != b_}[e.op])
        ta, tb = self._expr_type(e.left), self._expr_type(e.right)
        largeur = max(getattr(t, "nbytes", 2) if isinstance(t, IntType) else 2
                      for t in (ta, tb))
        largeur = 4 if largeur >= 4 else 2
        non_signe = any(isinstance(t, IntType) and not t.signed and t.nbytes >= largeur
                        for t in (ta, tb))
        m = (1 << (8 * largeur)) - 1

        def norm(v):
            v &= m
            return v if non_signe or v <= m >> 1 else v - (m + 1)
        a_, b_ = norm(va), norm(vb)
        return int({"<": a_ < b_, "<=": a_ <= b_, ">": a_ > b_, ">=": a_ >= b_,
                    "==": a_ == b_, "!=": a_ != b_}[e.op])

    def _plie_cmp_octet_hors_domaine(self, e: BinaryOp) -> Optional[int]:
        if _genv("V2_NO_PLIE_CMP_OCTET_HORS"):
            return None
        try:
            if self._byte_range_comparison_value(e) is not None:
                return None
        except Exception:
            pass
        lc, rc = self._const_int_value(e.left), self._const_int_value(e.right)
        if (lc is None) == (rc is None):
            return None
        if not _genv("V2_NO_PLIE_HORS_CMP_S8_U8") and self._cmp_octet_non_signe(e):
            return None
        val = e.right if lc is not None else e.left
        c = lc if lc is not None else rc
        t = self._expr_type(val)
        if not (isinstance(t, IntType) and t.nbytes == 1) or not self._expr_sans_effet(val):
            return None
        if (0 <= c <= 255) if (not t.signed and not _genv("V2_NO_PLIE_CMP_U8_NEGATIF")) \
                else (-128 <= c <= 255):
            return None
        _tc = self._expr_type(e.left if lc is not None else e.right)
        if isinstance(_tc, IntType) and not _tc.signed and t.signed:
            return None
        if isinstance(_tc, IntType) and not _tc.signed and c < 0:
            return None
        lo, hi = (-128, 127) if t.signed else (0, 255)
        op = e.op
        if lc is not None:
            op = {"<": ">", "<=": ">=", ">": "<", ">=": "<=", "==": "==", "!=": "!="}[op]

        def vrai(v):
            return {"<": v < c, "<=": v <= c, ">": v > c, ">=": v >= c,
                    "==": v == c, "!=": v != c}[op]
        a, b = vrai(lo), vrai(hi)
        return int(a) if a == b else None

    def _const_int_value(self, e: Expr) -> Optional[int]:
        if isinstance(e, IntLiteral):
            return e.value
        if isinstance(e, Comma) and e.exprs and len(e.exprs) > 1 \
                and not _genv("V2_NO_PLIE_VIRGULE") \
                and all((isinstance(x, Identifier) and self._expr_sans_effet(x))
                        or (isinstance(x, IntLiteral)
                            and not _genv("V2_NO_PLIE_VIRGULE_TETE_LITTERALE"))
                        for x in e.exprs[:-1]):
            return self._const_int_value(e.exprs[-1])
        if isinstance(e, Sizeof):
            arg = e.arg
            t = arg if isinstance(arg, Type) else self._expr_type(arg)
            if t is not None:
                return self.w.sizeof_type(t)
            return None
        if isinstance(e, Identifier):
            sym = getattr(e, "_sym", None) or self.symtab.lookup(e.name)
            if sym is not None and getattr(sym, "enum_value", None) is not None:
                return sym.enum_value
            return None
        if isinstance(e, UnaryOp):
            operand = self._const_int_value(e.operand)
            if operand is None:
                return None
            if e.op == "+":
                return operand
            if e.op == "-":
                _ot = self._expr_type(e.operand)
                if isinstance(_ot, IntType) and not _ot.signed and _ot.nbytes >= 2 \
                        and not _genv("V2_NO_MOINS_NON_SIGNE"):
                    return (-operand) & ((1 << (8 * _ot.nbytes)) - 1)
                if not _genv("V2_NO_MOINS_OCTET_CALCULE") and not _genv("V2_NO_PLIE_CHAR_THC1"):
                    _ct = self._const_typee(e.operand)
                    if _ct is not None and _ct[1] == "u8" and not _ct[2]:
                        return (-operand) & 0xFF
                return -operand
            if e.op == "~":
                operand_type = self._expr_type(e)
                width = self._type_width_bits(
                    self.w.type_id(operand_type) if operand_type is not None else TYPE_UINT
                )
                return (~operand) & ((1 << width) - 1)
            if e.op == "!" and not _genv("V2_NO_PLIE_NON"):
                return int(not operand)
            return None
        if isinstance(e, BinaryOp):
            if not _genv("V2_NO_PLIE_LOGIQUE"):
                if e.op in ("<", "<=", ">", ">=", "==", "!="):
                    return self._plie_comparaison(e)
                if e.op in ("&&", "||"):
                    g, d = self._const_int_value(e.left), self._const_int_value(e.right)
                    if g is None or d is None:
                        return None
                    return int(bool(g) and bool(d)) if e.op == "&&" else int(bool(g) or bool(d))
            if e.op in ("+", "-", "*", "&", "|", "^", "<<", ">>") \
                    and not _genv("V2_NO_PLIE_CHAR_THC1"):
                _t = self._const_typee(e)
                return _t[0] if _t is not None else None
            left = self._const_int_value(e.left)
            right = self._const_int_value(e.right)
            if left is None or right is None:
                return None
            try:
                if e.op == "+":
                    return left + right
                if e.op == "-":
                    return left - right
                if e.op == "*":
                    return left * right
                if e.op == "/":
                    return left // right
                if e.op == "%":
                    return left % right
                if e.op == "&":
                    return left & right
                if e.op == "|":
                    return left | right
                if e.op == "^":
                    return left ^ right
                if e.op == "<<":
                    return left << right
                if e.op == ">>":
                    return left >> right
            except ZeroDivisionError:
                return None
        if isinstance(e, Conditional) and not _genv("V2_NO_PLIE_TERNAIRE"):
            c = self._const_int_value(e.cond)
            if c is None:
                return None
            return self._const_int_value(e.then_val if c else e.else_val)
        _cible = e.target_type if isinstance(e, Cast) else None
        if isinstance(_cible, TypedefRef) \
                and not _genv("V2_NO_CAST_TYPEDEF_CONST"):
            for _ in range(8):
                if not isinstance(_cible, TypedefRef):
                    break
                _cible = getattr(self.symtab.lookup(_cible.name), "type", None)
        if isinstance(e, Cast) and isinstance(_cible, IntType):
            v = self._const_int_value(e.operand)
            if v is None:
                return None
            if _cible.nbytes == 4 and isinstance(e.operand, BinaryOp) \
                    and not _genv("V2_NO_PLIE_CHAR_VERS_32") \
                    and not _genv("V2_NO_PLIE_CHAR_THC1"):
                _ct = self._const_typee(e.operand)
                if _ct is not None and _ct[1] in ("s8", "u8") and not _ct[2]:
                    v &= 0xFFFF
                    if v >= 0x8000:
                        v -= 0x10000
            if _cible.nbytes == 1 and isinstance(e.operand, BinaryOp) \
                    and not _genv("V2_NO_CAST_OCTET_IDENTITE") \
                    and not _genv("V2_NO_PLIE_CHAR_THC1"):
                _ct1 = self._const_typee(e)
                if _ct1 is not None:
                    return _ct1[0]
            bits = _cible.nbytes * 8
            v &= (1 << bits) - 1
            if _cible.signed and v >= (1 << (bits - 1)):
                v -= 1 << bits
            return v
        return None

    def _const_typee(self, e: Expr):
        def _petit(v, non_signe=False):
            if -128 <= v <= 127 and not non_signe:
                return "s8"
            if 0 <= v <= 255:
                return "u8"
            return "int"
        if isinstance(e, IntLiteral):
            if "L" in (e.suffix or "").upper():
                return (e.value, "int", True)
            return (e.value, _petit(e.value), True)
        if isinstance(e, Sizeof):
            v = self._const_int_value(e)
            return None if v is None else (v, _petit(v, True), True)
        if isinstance(e, UnaryOp) and e.op == "-":
            o = self._const_typee(e.operand)
            if o is None:
                return None
            return (-o[0], _petit(-o[0]) if o[2] else "int", o[2])
        if isinstance(e, Cast) and isinstance(e.target_type, IntType) \
                and e.target_type.nbytes == 1:
            o = self._const_typee(e.operand)
            if o is None:
                return None
            _cible1 = "s8" if e.target_type.signed else "u8"
            if o[1] == _cible1 and not o[2] and not _genv("V2_NO_CAST_OCTET_IDENTITE"):
                return (o[0], _cible1, False)
            v = o[0] & 0xFF
            if e.target_type.signed and v >= 0x80:
                v -= 0x100
            return (v, "s8" if e.target_type.signed else "u8", o[2])
        if isinstance(e, BinaryOp) and e.op in ("+", "-", "*", "&", "|", "^",
                                                 "<<", ">>"):
            g, d = self._const_typee(e.left), self._const_typee(e.right)
            if g is None or d is None:
                return None
            a, b = g[0], d[0]
            _t16 = None
            if not _genv("V2_NO_PLIE_INT16"):
                _te = self._expr_type(e)
                if isinstance(_te, IntType) and _te.nbytes == 2:
                    _t16 = _te
            if _t16 is not None and e.op in ("<<", ">>"):
                b &= 15
            v = {"+": lambda: a + b, "-": lambda: a - b, "*": lambda: a * b,
                 "&": lambda: a & b, "|": lambda: a | b, "^": lambda: a ^ b,
                 "<<": lambda: a << b, ">>": lambda: a >> b}[e.op]()

            def _en16(x):
                if _t16 is None:
                    return x
                x &= 0xFFFF
                return x - 0x10000 if _t16.signed and x >= 0x8000 else x
            if e.op in ("<<", ">>"):
                if g[1] in ("s8", "u8") and not g[2]:
                    v &= 0xFF
                    if g[1] == "s8" and v >= 0x80:
                        v -= 0x100
                    return (v, g[1], False)
                return (_en16(v), "int", False)
            if g[1] != "int" and d[1] != "int":
                return (v, "u8" if "u8" in (g[1], d[1]) else "s8", False)
            return (_en16(v), "int", False)
        v = self._const_int_value(e)
        return None if v is None else (v, "int", False)

    def _is_literal_only_const(self, e: Expr) -> bool:
        if isinstance(e, (IntLiteral, CharLiteral)):
            return True
        if isinstance(e, UnaryOp):
            return e.op in ("+", "-", "~") and self._is_literal_only_const(e.operand)
        if isinstance(e, BinaryOp):
            return (self._is_literal_only_const(e.left)
                    and self._is_literal_only_const(e.right))
        if isinstance(e, Cast) and isinstance(e.target_type, IntType):
            return self._is_literal_only_const(e.operand)
        if isinstance(e, Conditional) and not _genv("V2_NO_PLIE_TERNAIRE"):
            return all(self._is_literal_only_const(x)
                       for x in (e.cond, e.then_val, e.else_val))
        return False

    def _lower_ident(self, e: Identifier, out: list[str], temps: list) -> "_ExprResult":
        sym = getattr(e, "_sym", None) or self.symtab.lookup(e.name)
        if sym is None:
            raise CodegenError(f"unresolved identifier '{e.name}'")
        ev = getattr(sym, "enum_value", None)
        if ev is not None:
            return _ExprResult(value=f"#{ev}", type_tag="T1")
        if isinstance(sym.type, ArrayType) and sym.name not in self._params:
            tid = self._alloc(out, self._array_elem_ptr_type_id(sym.type.element))
            out.append(f"ADDR,{self._symbol_ref(sym)},,T{tid}\n")
            return _ExprResult(value=f"T{tid}", type_tag=f"T{tid}")
        if self._is_function_name(e) \
                and not _genv("V2_NO_FONCTION_DECROIT"):
            tid = self._alloc(out, self.w.type_id(PtrType(target=sym.type)))
            out.append(f"ADDR,{self._symbol_ref(sym)},,T{tid}\n")
            return _ExprResult(value=f"T{tid}", type_tag=f"T{tid}")
        return _ExprResult(value=self._symbol_ref(sym), type_tag="T1")

    def _name_ref(self, name: str) -> str:
        if name in self._params:
            return f"P{self._params[name]}"
        if name in self._locals:
            return f"I{self._locals[name]}"
        if name in self._local_statics:
            return self._local_statics[name]
        g = self._PSEUDO_REG.get(name)
        if g is not None:
            return g
        return f"@_{name}"

    _PSEUDO_REG = {}
    for _i, _n in enumerate(("XWA", "XBC", "XDE", "XHL",
                             "XIX", "XIY", "XIZ", "XSP")):
        _PSEUDO_REG["__" + _n] = "GL%d" % _i
    for _i, _n in enumerate(("WA", "BC", "DE", "HL", "IX", "IY", "IZ", "SP")):
        _PSEUDO_REG["__" + _n] = "GW%d" % _i
    for _i, _n in enumerate(("W", "A", "B", "C", "D", "E", "H", "L")):
        _PSEUDO_REG["__" + _n] = "GB%d" % _i
    del _i, _n

    def _symbol_ref(self, sym: Symbol) -> str:
        g = self._PSEUDO_REG.get(sym.name)
        if g is not None:
            return g
        m = re.fullmatch(r"__DMAC([0-7])", sym.name)
        if m:
            return f"GCW{m.group(1)}"
        if sym.name in self._params:
            return f"P{self._params[sym.name]}"
        if sym.name in self._locals:
            return f"I{self._locals[sym.name]}"
        if sym.name in self._local_statics:
            return self._local_statics[sym.name]
        return f"@_{sym.name}"

    def _ptr_const_value(self, e: Expr) -> Optional[int]:
        if isinstance(e, Cast) and isinstance(e.target_type, PtrType):
            return self._ptr_const_value(e.operand)
        if isinstance(e, BinaryOp) and e.op in ("+", "-"):
            lt, rt = self._expr_type(e.left), self._expr_type(e.right)
            for base, off, bt in ((e.left, e.right, lt), (e.right, e.left, rt)):
                if not isinstance(bt, PtrType) or bt.target is None:
                    continue
                if e.op == "-" and base is e.right:
                    break
                b = self._ptr_const_value(base)
                o = self._const_int_value(off)
                if b is None or o is None:
                    break
                esz = self.w.sizeof_type(bt.target) or 1
                v = b + o * esz if e.op == "+" else b - o * esz
                return v & 0xFFFFFFFF
        return self._const_int_value(e)

    def _cast_large(self, e: Expr) -> bool:
        return (isinstance(e, Cast) and isinstance(e.target_type, IntType)
                and e.target_type.nbytes >= 2
                and not _genv("V2_NO_CAST_LARGE_CONSTANTE"))

    def _agregat_param_cache(self, t) -> bool:
        if not isinstance(t, (StructType, UnionType)):
            return False
        if _genv("V2_NO_PETIT_AGREGAT_REGISTRE"):
            return True
        return self.w.sizeof_type(t) > 4

    def _contient_enum(self, e) -> bool:
        if _genv("V2_NO_ENUM_INT"):
            return False
        if getattr(e, "_de_enum", False):
            return True
        if isinstance(e, Identifier):
            sym = getattr(e, "_sym", None) or self.symtab.lookup(e.name)
            return sym is not None and getattr(sym, "enum_value", None) is not None
        if isinstance(e, UnaryOp):
            return self._contient_enum(e.operand)
        if isinstance(e, BinaryOp):
            return self._contient_enum(e.left) or self._contient_enum(e.right)
        if isinstance(e, Cast):
            return not (isinstance(e.target_type, IntType) and e.target_type.nbytes == 1)                 and self._contient_enum(e.operand)
        return False

    def _is_byte_expressible(self, e: Expr) -> bool:
        if isinstance(e, IntLiteral):
            return e.suffix == ""
        if self._cast_large(e):
            return False
        if self._const_int_value(e) is not None:
            return not self._contient_enum(e)
        if isinstance(e, Cast):
            return isinstance(e.target_type, IntType) and e.target_type.nbytes == 1
        if isinstance(e, BinaryOp) and e.op in ("+", "-", "*", "/", "%", "&", "|", "^"):
            return self._is_byte_expressible(e.left) and self._is_byte_expressible(e.right)
        t = self._expr_type(e)
        return isinstance(t, IntType) and t.nbytes == 1

    _BYTE_CAST_OPS = ("+", "-", "*", "/", "%", "&", "|", "^", "<<", ">>")

    def _byte_survives_under_byte_cast(self, e: Expr) -> bool:
        cval = self._const_int_value(e)
        if cval is not None:
            return -128 <= cval <= 255
        if isinstance(e, BinaryOp) and e.op in ("<<", ">>") \
                and self._const_int_value(e.left) is not None \
                and not _genv("V2_NO_DECALAGE_GAUCHE_CONST_OCTET"):
            return False
        if isinstance(e, BinaryOp) and e.op in self._BYTE_CAST_OPS:
            return (self._byte_survives_under_byte_cast(e.left)
                    and self._byte_survives_under_byte_cast(e.right))
        if isinstance(e, Cast):
            return isinstance(e.target_type, IntType) and e.target_type.nbytes == 1
        t = self._expr_type(e)
        return isinstance(t, IntType) and t.nbytes == 1

    def _is_byte_arith_binop(self, x: Expr) -> bool:
        return (isinstance(x, BinaryOp)
                and x.op in ("+", "-", "*", "/", "%", "<<", ">>")
                and self._binop_promoted_type_id(x.left, x.right, x.op) in (2, 3))

    def _mark_coerced_int(self, e: Expr) -> None:
        if not (isinstance(e, BinaryOp) and e.op in ("+", "-")):
            return
        if not self._is_byte_expressible(e):
            return
        self._coerced_int.add(id(e))
        self._mark_coerced_int(e.left)
        self._mark_coerced_int(e.right)

    def _fold_const_reassoc(self, e: BinaryOp) -> Optional[BinaryOp]:
        if e.op not in ("+", "-"):
            return None
        c2 = self._const_int_value(e.right)
        if c2 is None:
            return None
        inner = e.left
        if not (isinstance(inner, BinaryOp) and inner.op in ("+", "-")):
            return None
        c1 = self._const_int_value(inner.right)
        if c1 is None or self._const_int_value(inner.left) is not None:
            return None
        delta = (c1 if inner.op == "+" else -c1) + (c2 if e.op == "+" else -c2)
        if _genv("V2_NO_REASSOC_LITTERAL") \
                or isinstance(e.right, IntLiteral):
            lit = copy.copy(e.right)
        elif isinstance(inner.right, IntLiteral):
            lit = copy.copy(inner.right)
        else:
            lit = IntLiteral(line=e.line, col=e.col, type=None,
                             value=abs(delta), suffix="", decimal=True)
        lit.value = abs(delta)
        if self._contient_enum(e.right) or self._contient_enum(inner.right):
            lit._de_enum = True
        return BinaryOp(line=e.line, col=e.col,
                        op="+" if delta >= 0 else "-",
                        left=inner.left, right=lit)

    def _lower_coerced_into(self, e: BinaryOp, tid: int,
                            out: list[str], temps: list) -> None:
        op = _BINOP_MAP.get(e.op, e.op)
        lc = self._const_int_value(e.left)
        rc = self._const_int_value(e.right)
        left_holder = None if lc is not None else self._alloc(out, TYPE_INT)
        right_holder = None if rc is not None else self._alloc(out, TYPE_INT)

        def emit_right() -> str:
            if rc is not None:
                return f"#{rc}"
            self._lower_coerced_operand_into(e.right, right_holder, out, temps)
            return f"T{right_holder}"

        def emit_left() -> str:
            if lc is not None:
                return f"#{lc}"
            self._lower_coerced_operand_into(e.left, left_holder, out, temps)
            return f"T{left_holder}"

        left_deep = (isinstance(e.left, BinaryOp)
                     and id(e.left) in self._coerced_int
                     and (isinstance(e.left.left, BinaryOp)
                          or self._arith_chain_has_cast(e.left)))
        if left_deep:
            left_ref = emit_left()
            right_ref = emit_right()
        else:
            right_ref = emit_right()
            left_ref = emit_left()
        out.append(f"{op},{left_ref},{right_ref},T{tid}\n")

    def _arith_chain_has_cast(self, e: Expr) -> bool:
        if not (isinstance(e, BinaryOp) and e.op in ("+", "-")):
            return False
        for side in (e.left, e.right):
            if (isinstance(side, Cast) and isinstance(side.target_type, IntType)
                    and side.target_type.signed and side.target_type.nbytes <= 2):
                return True
            if (isinstance(side, BinaryOp) and side.op in ("+", "-")
                    and self._arith_chain_has_cast(side)):
                return True
        return False

    def _mark_arith_chain_int(self, e: Expr) -> None:
        if not (isinstance(e, BinaryOp) and e.op in ("+", "-")):
            return
        self._coerced_int.add(id(e))
        self._mark_arith_chain_int(e.left)
        self._mark_arith_chain_int(e.right)

    def _lower_coerced_operand_into(self, e: Expr, holder: int,
                                   out: list[str], temps: list) -> None:
        if isinstance(e, BinaryOp) and id(e) in self._coerced_int:
            self._lower_coerced_into(e, holder, out, temps)
        else:
            val = self._lower_expr(e, out, temps)
            out.append(f"=,T{holder},{val.value},T{holder}\n")

    _ARITH_TREE_OPS = ("+", "-", "*")

    def _additive_chain_has_nested_binop(self, e: Expr) -> bool:
        if not (isinstance(e, BinaryOp) and e.op in ("+", "-")):
            return False
        for side in (e.left, e.right):
            if isinstance(side, BinaryOp) and side.op in self._ARITH_TREE_OPS:
                return True
        return False

    def _arith_chain_all_u16_leaves(self, e: Expr) -> bool:
        if isinstance(e, BinaryOp) and e.op in self._ARITH_TREE_OPS:
            return (self._arith_chain_all_u16_leaves(e.left)
                    and self._arith_chain_all_u16_leaves(e.right))
        if self._const_int_value(e) is not None:
            return True
        if isinstance(e, Cast):
            return False
        t = self._expr_type(e)
        return isinstance(t, IntType) and t.nbytes == 2 and not t.signed

    def _arith_chain_uint_promoting(self, e: Expr) -> bool:
        def leaves_ok(x: Expr) -> bool:
            if isinstance(x, BinaryOp) and x.op in self._ARITH_TREE_OPS:
                return leaves_ok(x.left) and leaves_ok(x.right)
            if isinstance(x, Cast):
                return False
            if self._const_int_value(x) is not None:
                return True
            t = self._expr_type(x)
            return isinstance(t, IntType) and t.nbytes <= 2 and not t.signed
        def has_uint(x: Expr) -> bool:
            if isinstance(x, BinaryOp) and x.op in self._ARITH_TREE_OPS:
                return has_uint(x.left) or has_uint(x.right)
            t = self._expr_type(x)
            return isinstance(t, IntType) and t.nbytes == 2 and not t.signed
        if not (isinstance(e, BinaryOp) and e.op in self._ARITH_TREE_OPS):
            return False
        return leaves_ok(e) and has_uint(e)

    def _lower_arith_tree_into(self, e: BinaryOp, tid: int, holder_type: int,
                               out: list[str], temps: list) -> None:
        op = _BINOP_MAP.get(e.op, e.op)
        lc = self._const_int_value(e.left)
        rc = self._const_int_value(e.right)
        if e.op in ("+", "*") and lc is not None and rc is None:
            e = BinaryOp(line=e.line, col=e.col, op=e.op,
                         left=e.right, right=e.left)
            lc, rc = rc, lc
        lit_prefix = self._literal_prefix_for_type_id(holder_type)
        left_holder = None if lc is not None else self._alloc(out, holder_type)
        right_holder = None if rc is not None else self._alloc(out, holder_type)

        def emit_right() -> str:
            if rc is not None:
                return f"{lit_prefix}{rc}"
            self._lower_arith_operand_into(e.right, right_holder, holder_type, out, temps)
            return f"T{right_holder}"

        def emit_left() -> str:
            if lc is not None:
                return f"{lit_prefix}{lc}"
            self._lower_arith_operand_into(e.left, left_holder, holder_type, out, temps)
            return f"T{left_holder}"

        left_deep = isinstance(e.left, BinaryOp) and e.left.op in self._ARITH_TREE_OPS
        if left_deep:
            left_ref = emit_left()
            right_ref = emit_right()
            if e.op == "+" and e.left.op in ("+", "-"):
                out.append(f"{op},{right_ref},{left_ref},T{tid}\n")
            else:
                out.append(f"{op},{left_ref},{right_ref},T{tid}\n")
        else:
            right_ref = emit_right()
            left_ref = emit_left()
            out.append(f"{op},{left_ref},{right_ref},T{tid}\n")

    @staticmethod
    def _is_u16_cast_of_binop(e: Expr) -> bool:
        return (isinstance(e, Cast) and isinstance(e.target_type, IntType)
                and e.target_type.nbytes == 2 and not e.target_type.signed
                and isinstance(e.operand, BinaryOp)
                and e.operand.op in Codegen._ARITH_TREE_OPS)

    def _arith_chain_all_u16_or_cast(self, e: Expr) -> bool:
        if self._is_u16_cast_of_binop(e):
            return self._arith_chain_all_u16_leaves(e.operand)
        if isinstance(e, BinaryOp) and e.op in self._ARITH_TREE_OPS:
            return (self._arith_chain_all_u16_or_cast(e.left)
                    and self._arith_chain_all_u16_or_cast(e.right))
        if self._const_int_value(e) is not None:
            return True
        t = self._expr_type(e)
        return isinstance(t, IntType) and t.nbytes == 2 and not t.signed

    def _arith_chain_has_u16_cast(self, e: Expr) -> bool:
        if self._is_u16_cast_of_binop(e):
            return True
        if isinstance(e, BinaryOp) and e.op in self._ARITH_TREE_OPS:
            return (self._arith_chain_has_u16_cast(e.left)
                    or self._arith_chain_has_u16_cast(e.right))
        return False

    @staticmethod
    def _fpa_is_base(cg, x) -> bool:
        return (isinstance(x, Cast) and isinstance(x.target_type, PtrType)
                and isinstance(x.target_type.target, IntType)
                and cg._ptr_const_value(x) is not None)

    def _is_far_ptr_arith(self, e: BinaryOp) -> bool:
        def is_mul(x):
            return (isinstance(x, BinaryOp) and x.op == "*"
                    and self._const_int_value(x.right) is not None
                    and isinstance(x.left, Identifier))
        if self._fpa_is_base(self, e.left) and is_mul(e.right):
            return True
        inner = e.left
        return (isinstance(inner, BinaryOp) and inner.op == "+"
                and self._fpa_is_base(self, inner.left) and is_mul(inner.right))

    def _lower_far_ptr_arith(self, e: BinaryOp, out: list[str],
                             temps: list) -> "_ExprResult":
        if isinstance(e.left, Cast):
            base_cast, mul, b_expr = e.left, e.right, None
        else:
            base_cast, mul, b_expr = e.left.left, e.left.right, e.right
        a_expr = mul.left
        const = self._const_int_value(mul.right)
        base_addr = self._ptr_const_value(base_cast) & 0xFFFFFFFF
        ptr_type = base_cast.target_type
        elem = self.w.sizeof_type(ptr_type.target) or 1
        ptr_tid = self._value_type_id(ptr_type, out)
        t2 = self._alloc(out, ptr_tid)
        t3 = self._alloc(out, TYPE_U32)
        t4 = self._alloc(out, TYPE_U32)
        if b_expr is not None:
            t5 = self._alloc(out, TYPE_INT)
            t6 = self._alloc(out, TYPE_INT)
            out.append(f"=,T{t6},{self._lower_expr(b_expr, out, temps).value},T{t6}\n")
            out.append(f"*,T{t6},#{elem},T{t5}\n")
            t7 = self._alloc(out, TYPE_U32)
            t8 = self._alloc(out, TYPE_UINT)
            t9 = self._alloc(out, TYPE_UINT)
            out.append(f"=,T{t9},{self._lower_expr(a_expr, out, temps).value},T{t9}\n")
            out.append(f"*,T{t9},#U{const},T{t8}\n")
            out.append(f"=,T{t7},T{t8},T{t7}\n")
            out.append(f"*,T{t7},#LU{elem},T{t4}\n")
            out.append(f"+,T{t4},T{t5},T{t3}\n")
            out.append(f"+,T{t3},#LU{base_addr},T{t2}\n")
        else:
            t5 = self._alloc(out, TYPE_UINT)
            t6 = self._alloc(out, TYPE_UINT)
            out.append(f"=,T{t6},{self._lower_expr(a_expr, out, temps).value},T{t6}\n")
            out.append(f"*,T{t6},#U{const},T{t5}\n")
            out.append(f"=,T{t4},T{t5},T{t4}\n")
            out.append(f"*,T{t4},#LU{elem},T{t3}\n")
            out.append(f"+,T{t3},#LU{base_addr},T{t2}\n")
        return _ExprResult(value=f"T{t2}", type_tag=f"T{t2}")

    def _is_pixel_extract(self, e: BinaryOp) -> bool:
        if not (isinstance(e, BinaryOp) and e.op == "&"):
            return False
        if self._const_int_value(e.right) is None:
            return False
        sh = e.left
        if not (isinstance(sh, BinaryOp) and sh.op == ">>"):
            return False
        load = sh.left
        if not isinstance(load, ArrayIndex):
            return False
        pt = self._expr_type(load.array)
        if not (isinstance(pt, PtrType) and self.w.sizeof_type(pt.target) == 2):
            return False
        if not (isinstance(sh.right, BinaryOp)
                and sh.right.op in self._ARITH_TREE_OPS
                and self._arith_tree_has_byte_leaf(sh.right)):
            return False
        idx = load.index
        if isinstance(idx, BinaryOp) and idx.op in self._ARITH_TREE_OPS:
            return self._arith_tree_has_byte_leaf(idx)
        it = self._expr_type(idx)
        return isinstance(it, IntType) and it.nbytes == 1

    def _arith_tree_has_byte_leaf(self, e: Expr) -> bool:
        if isinstance(e, BinaryOp) and e.op in self._ARITH_TREE_OPS:
            return (self._arith_tree_has_byte_leaf(e.left)
                    or self._arith_tree_has_byte_leaf(e.right))
        t = self._expr_type(e)
        return isinstance(t, IntType) and t.nbytes == 1

    def _lower_pixel_extract(self, e: BinaryOp, out: list[str],
                             temps: list) -> "_ExprResult":
        mask = self._const_int_value(e.right)
        sh = e.left
        load = sh.left
        amount = sh.right
        ptr_expr = load.array
        idx_expr = load.index
        ptr_type = self._expr_type(ptr_expr)
        t7 = self._alloc(out, TYPE_U8)
        t8 = self._alloc(out, TYPE_U8)
        t9 = self._alloc(out, TYPE_UINT)
        t10 = self._alloc(out, TYPE_UINT)
        t11 = self._alloc(out, TYPE_INT)
        self._lower_arith_tree_into(amount, t11, TYPE_INT, out, temps)
        idx_is_binop = (isinstance(idx_expr, BinaryOp)
                        and idx_expr.op in self._ARITH_TREE_OPS)
        if idx_is_binop:
            t14 = self._alloc(out, self._value_type_id(ptr_type, out))
            t15 = self._alloc(out, TYPE_U32)
            t16 = self._alloc(out, TYPE_U32)
            t17 = self._alloc(out, TYPE_INT)
            self._lower_arith_tree_into(idx_expr, t17, TYPE_INT, out, temps)
            out.append(f"=,T{t16},T{t17},T{t16}\n")
            out.append(f"*,T{t16},#LU2,T{t15}\n")
            ptr_val = self._lower_expr(ptr_expr, out, temps)
            out.append(f"+,T{t15},{ptr_val.value},T{t14}\n")
        else:
            t14 = self._alloc(out, self._value_type_id(ptr_type, out))
            t15 = self._alloc(out, TYPE_INT)
            t16 = self._alloc(out, TYPE_INT)
            idx_val = self._lower_expr(idx_expr, out, temps)
            out.append(f"=,T{t16},{idx_val.value},T{t16}\n")
            out.append(f"*,T{t16},#2,T{t15}\n")
            ptr_val = self._lower_expr(ptr_expr, out, temps)
            out.append(f"+,T{t15},{ptr_val.value},T{t14}\n")
        out.append(f"=,T{t10},*T{t14},T{t10}\n")
        out.append(f">>,T{t10},T{t11},T{t9}\n")
        out.append(f"=,T{t8},T{t9},T{t8}\n")
        out.append(f"&,T{t8},#{mask},T{t7}\n")
        return _ExprResult(value=f"T{t7}", type_tag=f"T{t7}")

    def _is_call_deref_extract(self, e: BinaryOp) -> bool:
        if not (isinstance(e, BinaryOp) and e.op == "&"):
            return False
        if self._const_int_value(e.right) is None:
            return False
        sh = e.left
        if not (isinstance(sh, BinaryOp) and sh.op == ">>"):
            return False
        load = sh.left
        if not (isinstance(load, UnaryOp) and load.op == "*"
                and isinstance(load.operand, Call)
                and isinstance(load.operand.func, Identifier)):
            return False
        pt = self._expr_type(load.operand)
        if not (isinstance(pt, PtrType) and self.w.sizeof_type(pt.target) == 2):
            return False
        return (isinstance(sh.right, BinaryOp)
                and sh.right.op in self._ARITH_TREE_OPS)

    def _lower_call_deref_extract(self, e: BinaryOp, out: list[str],
                                  temps: list) -> "_ExprResult":
        mask = self._const_int_value(e.right)
        sh = e.left
        call_expr = sh.left.operand
        amount = sh.right
        t_and = self._alloc(out, TYPE_UINT)
        t_shr = self._alloc(out, TYPE_UINT)
        t_val = self._alloc(out, TYPE_UINT)
        t_amt = self._alloc(out, TYPE_INT)
        call_res = self._lower_call(call_expr, out, temps)
        out.append(f"=,T{t_val},*{call_res.value},T{t_val}\n")
        self._lower_arith_tree_into(amount, t_amt, TYPE_INT, out, temps)
        out.append(f">>,T{t_val},T{t_amt},T{t_shr}\n")
        out.append(f"&,T{t_shr},#U{mask},T{t_and}\n")
        return _ExprResult(value=f"T{t_and}", type_tag=f"T{t_and}")

    def _lower_bitpack_store(self, e: Assignment, ptr_type: PtrType,
                             out: list[str], temps: list) -> "_ExprResult":
        ptr_expr = e.target.operand
        t_tag = self._alloc(out, self.w.base_type_id(ptr_type.target))
        t_ptr = self._alloc(out, self._value_type_id(ptr_type, out))
        t_val = self._alloc(out, TYPE_UINT)
        self._lower_bitpack_into(e.value, t_val, out, temps)
        ptr_val = self._lower_expr(ptr_expr, out, temps)
        out.append(f"=,T{t_ptr},{ptr_val.value},T{t_ptr}\n")
        out.append(f"=,*T{t_ptr},T{t_val},T{t_tag}\n")
        return _ExprResult(value=f"*T{t_ptr}", type_tag=f"T{t_tag}")

    def _is_var_mask_rmw_or(self, e: Assignment) -> bool:
        t = e.target
        if not (isinstance(t, UnaryOp) and t.op == "*"):
            return False
        pt = self._expr_type(t.operand)
        if not (isinstance(pt, PtrType) and isinstance(pt.target, IntType)):
            return False
        v = e.value
        if not (isinstance(v, BinaryOp) and v.op == "|"):
            return False
        left, right = v.left, v.right
        if not (isinstance(left, BinaryOp) and left.op == "&"
                and isinstance(left.left, UnaryOp) and left.left.op == "*"):
            return False
        mask = left.right
        if not (isinstance(mask, UnaryOp) and mask.op == "~"
                and isinstance(mask.operand, BinaryOp) and mask.operand.op == "<<"
                and self._const_int_value(mask.operand.left) is not None):
            return False
        return (isinstance(right, BinaryOp) and right.op == "<<"
                and isinstance(right.left, Cast)
                and isinstance(right.left.operand, BinaryOp)
                and right.left.operand.op == "&"
                and self._const_int_value(right.left.operand.right) is not None)

    def _lower_var_mask_rmw_or(self, e: Assignment, out: list[str],
                               temps: list) -> "_ExprResult":
        ptr_expr = e.target.operand
        ptr_type = self._expr_type(ptr_expr)
        elem_type = ptr_type.target
        or_expr = e.value
        read_and, shift_pack = or_expr.left, or_expr.right
        mask_shift = read_and.right.operand
        c1 = self._const_int_value(mask_shift.left)
        shift_expr = shift_pack.right
        cast = shift_pack.left
        inner_and = cast.operand
        c2 = self._const_int_value(inner_and.right)
        pv = lambda: self._lower_expr(ptr_expr, out, temps).value
        t5 = self._alloc(out, self.w.type_id(elem_type))
        t6 = self._alloc(out, self._value_type_id(ptr_type, out))
        t7 = self._alloc(out, TYPE_UINT)
        t8 = self._alloc(out, TYPE_UINT)
        t9 = self._alloc(out, TYPE_UINT)
        t10 = self._alloc(out, TYPE_UINT)
        t11 = self._alloc(out, TYPE_INT)
        out.append(f"=,T{t11},{self._lower_expr(shift_expr, out, temps).value},T{t11}\n")
        t12 = self._alloc(out, self.w.base_type_id(cast.target_type))
        t13 = self._alloc(out, TYPE_U8)
        out.append(f"&,{self._lower_expr(inner_and.left, out, temps).value},#{c2},T{t13}\n")
        out.append(f"=,T{t12},T{t13},T{t12}\n")
        out.append(f"=,T{t10},T{t12},T{t10}\n")
        out.append(f"<<,T{t10},T{t11},T{t9}\n")
        t14 = self._alloc(out, TYPE_UINT)
        t15 = self._alloc(out, TYPE_UINT)
        t16 = self._alloc(out, TYPE_UINT)
        t17 = self._alloc(out, TYPE_INT)
        mask_amt = mask_shift.right
        if isinstance(mask_amt, BinaryOp) and mask_amt.op in self._ARITH_TREE_OPS:
            self._lower_arith_tree_into(mask_amt, t17, TYPE_INT, out, temps)
        else:
            out.append(f"=,T{t17},{self._lower_expr(mask_amt, out, temps).value},T{t17}\n")
        out.append(f"<<,#U{c1},T{t17},T{t16}\n")
        out.append(f"~,T{t16},,T{t15}\n")
        t18 = self._alloc(out, self._value_type_id(ptr_type, out))
        out.append(f"=,T{t18},{pv()},T{t18}\n")
        out.append(f"=,T{t14},*T{t18},T{t14}\n")
        out.append(f"&,T{t14},T{t15},T{t8}\n")
        out.append(f"|,T{t8},T{t9},T{t7}\n")
        out.append(f"=,T{t6},{pv()},T{t6}\n")
        out.append(f"=,*T{t6},T{t7},T{t5}\n")
        return _ExprResult(value=f"*T{t6}", type_tag=f"T{t5}")

    def _lower_cast_bitpack_store(self, e: Assignment, ptr_type: PtrType,
                                  out: list[str], temps: list) -> "_ExprResult":
        ptr_expr = e.target.operand
        cast = e.value
        t_tag = self._alloc(out, self.w.base_type_id(ptr_type.target))
        t_ptr = self._alloc(out, self._value_type_id(ptr_type, out))
        t_cast = self._alloc(out, self.w.base_type_id(cast.target_type))
        _tmp: list[str] = []
        ptr_val = self._lower_expr(ptr_expr, _tmp, temps)
        _ptr_apres = (not _tmp and isinstance(ptr_val.value, str)
                      and ptr_val.value.startswith("@")
                      and not _genv("V2_NO_PTR_GLOBAL_APRES_VALEUR"))
        if not _ptr_apres:
            out.extend(_tmp)
            out.append(f"=,T{t_ptr},{ptr_val.value},T{t_ptr}\n")
        t_val = self._alloc(out, TYPE_UINT)
        self._lower_bitpack_into(cast.operand, t_val, out, temps)
        out.append(f"=,T{t_cast},T{t_val},T{t_cast}\n")
        if _ptr_apres:
            out.append(f"=,T{t_ptr},{ptr_val.value},T{t_ptr}\n")
        out.append(f"=,*T{t_ptr},T{t_cast},T{t_tag}\n")
        return _ExprResult(value=f"*T{t_ptr}", type_tag=f"T{t_tag}")

    def _is_volatile_rmw_or(self, e: Assignment) -> bool:
        t = e.target
        if not (isinstance(t, UnaryOp) and t.op == "*"
                and isinstance(t.operand, Cast)):
            return False
        cast = t.operand
        if not isinstance(cast.target_type, PtrType):
            return False
        tgt = cast.target_type.target
        if not (isinstance(tgt, IntType)
                and "volatile" in getattr(tgt, "qualifiers", frozenset())):
            return False
        if self._ptr_const_value(cast) is None:
            return False
        v = e.value
        if not (isinstance(v, BinaryOp) and v.op == "|"):
            return False
        left, right = v.left, v.right
        return (isinstance(left, BinaryOp) and left.op == "&"
                and self._const_int_value(left.right) is not None
                and isinstance(left.left, UnaryOp) and left.left.op == "*"
                and isinstance(right, BinaryOp) and right.op == "&"
                and self._const_int_value(right.right) is not None)

    def _lower_volatile_rmw_or(self, e: Assignment, out: list[str],
                               temps: list) -> "_ExprResult":
        cast = e.target.operand
        addr = self._ptr_const_value(cast) & 0xFFFFFFFF
        vol_ptr_type = cast.target_type
        or_expr = e.value
        c1 = self._const_int_value(or_expr.left.right)
        rhs_and = or_expr.right
        c2 = self._const_int_value(rhs_and.right)
        elem_size = self.w.sizeof_type(vol_ptr_type.target) or 1
        ptr_tid = self._synthetic_type_id(vol_ptr_type, out)
        elem_tid = self._synthetic_type_id(vol_ptr_type.target, out)
        t1 = self._alloc(out, elem_tid)
        t2 = self._alloc(out, ptr_tid)
        if elem_size == 1:
            t3 = self._alloc(out, elem_tid)
            t4 = self._alloc(out, elem_tid)
            t5 = self._alloc(out, TYPE_U8)
            rhs_val = self._lower_expr(rhs_and.left, out, temps)
            out.append(f"&,{rhs_val.value},#{c2},T{t5}\n")
            t6 = self._alloc(out, ptr_tid)
            out.append(f"=,T{t6},#LU{addr},T{t6}\n")
            out.append(f"&,*T{t6},#{c1},T{t4}\n")
            out.append(f"|,T{t4},T{t5},T{t3}\n")
            out.append(f"=,T{t2},#LU{addr},T{t2}\n")
            out.append(f"=,*T{t2},T{t3},T{t1}\n")
            return _ExprResult(value=f"*T{t2}", type_tag=f"T{t1}")
        t3 = self._alloc(out, TYPE_UINT)
        t4 = self._alloc(out, TYPE_UINT)
        t5 = self._alloc(out, TYPE_UINT)
        t6 = self._alloc(out, TYPE_U8)
        rhs_val = self._lower_expr(rhs_and.left, out, temps)
        out.append(f"&,{rhs_val.value},#{c2},T{t6}\n")
        out.append(f"=,T{t5},T{t6},T{t5}\n")
        t7 = self._alloc(out, TYPE_UINT)
        t8 = self._alloc(out, ptr_tid)
        out.append(f"=,T{t8},#LU{addr},T{t8}\n")
        out.append(f"=,T{t7},*T{t8},T{t7}\n")
        out.append(f"&,T{t7},#U{c1},T{t4}\n")
        out.append(f"|,T{t4},T{t5},T{t3}\n")
        out.append(f"=,T{t2},#LU{addr},T{t2}\n")
        out.append(f"=,*T{t2},T{t3},T{t1}\n")
        return _ExprResult(value=f"*T{t2}", type_tag=f"T{t1}")

    def _is_shl_or_assign(self, e: Assignment) -> bool:
        if e.op != "|=":
            return False
        rhs = e.value
        if not (isinstance(rhs, BinaryOp) and rhs.op == "<<"):
            return False
        val = rhs.left
        if not (isinstance(val, Cast) and isinstance(val.target_type, IntType)
                and val.target_type.nbytes == 2 and not val.target_type.signed):
            return False
        amount = rhs.right
        return (isinstance(amount, BinaryOp) and amount.op in self._ARITH_TREE_OPS
                and self._arith_tree_has_byte_leaf(amount))

    def _lower_shl_or_assign(self, e: Assignment, out: list[str],
                             temps: list) -> "_ExprResult":
        rhs = e.value
        cast_val = rhs.left
        amount = rhs.right
        lval_type = self._lvalue_type(e.target)
        t19 = self._alloc_assign_tag(e.target, lval_type, out)
        t20 = self._alloc(out, TYPE_UINT)
        t21 = self._alloc(out, TYPE_UINT)
        t22 = self._alloc(out, TYPE_INT)
        self._lower_arith_tree_into(amount, t22, TYPE_INT, out, temps)
        t25 = self._alloc(out, TYPE_U16)
        val = self._lower_expr(cast_val.operand, out, temps)
        out.append(f"=,T{t25},{val.value},T{t25}\n")
        out.append(f"=,T{t21},T{t25},T{t21}\n")
        out.append(f"<<,T{t21},T{t22},T{t20}\n")
        lref = self._lvalue_ref(e.target, out, temps)
        out.append(f"|=,{lref},T{t20},T{t19}\n")
        return _ExprResult(value=lref, type_tag=f"T{t19}")

    def _lower_arith_operand_into(self, e: Expr, holder: int, holder_type: int,
                                  out: list[str], temps: list) -> None:
        if self._is_u16_cast_of_binop(e):
            t_cast = self._alloc(out, TYPE_U16)
            t_inner = self._alloc(out, holder_type)
            self._lower_arith_tree_into(e.operand, t_inner, holder_type, out, temps)
            out.append(f"=,T{t_cast},T{t_inner},T{t_cast}\n")
            out.append(f"=,T{holder},T{t_cast},T{holder}\n")
        elif isinstance(e, BinaryOp) and e.op in self._ARITH_TREE_OPS:
            self._lower_arith_tree_into(e, holder, holder_type, out, temps)
        else:
            val = self._lower_expr(e, out, temps)
            out.append(f"=,T{holder},{val.value},T{holder}\n")

    _BITPACK_OPS = ("|", "&", "^")

    @staticmethod
    def _is_u16_cast(e: Expr) -> bool:
        return (isinstance(e, Cast) and isinstance(e.target_type, IntType)
                and e.target_type.nbytes == 2 and not e.target_type.signed)

    def _expr_has_u16_leaf(self, e: Expr) -> bool:
        if isinstance(e, BinaryOp):
            return (self._expr_has_u16_leaf(e.left)
                    or self._expr_has_u16_leaf(e.right))
        if isinstance(e, UnaryOp):
            return self._expr_has_u16_leaf(e.operand)
        if self._const_int_value(e) is not None:
            return False
        t = self._expr_type(e)
        return isinstance(t, IntType) and t.nbytes == 2

    def _is_bitpack_operand(self, e: Expr) -> bool:
        if isinstance(e, BinaryOp) and e.op in self._BITPACK_OPS:
            return self._is_bitpack_operand(e.left) and self._is_bitpack_operand(e.right)
        if isinstance(e, BinaryOp) and e.op in ("<<", ">>"):
            return (self._const_int_value(e.right) is not None
                    and self._is_bitpack_operand(e.left))
        if self._is_u16_cast(e):
            return True
        if self._const_int_value(e) is not None:
            return True
        t = self._expr_type(e)
        return isinstance(t, IntType) and t.nbytes <= 2

    def _bitpack_has_cast_or_shift(self, e: Expr) -> bool:
        if self._const_int_value(e) is not None:
            return False
        if self._is_u16_cast(e):
            return True
        if isinstance(e, BinaryOp) and e.op in ("<<", ">>"):
            return True
        if isinstance(e, BinaryOp) and e.op in self._BITPACK_OPS:
            return (self._bitpack_has_cast_or_shift(e.left)
                    or self._bitpack_has_cast_or_shift(e.right))
        return False

    def _is_bitpack_chain(self, e: Expr) -> bool:
        if not (isinstance(e, BinaryOp) and e.op in self._BITPACK_OPS):
            return False
        return (self._is_bitpack_operand(e.left)
                and self._is_bitpack_operand(e.right)
                and self._bitpack_has_cast_or_shift(e))

    def _flatten_bitpack_or(self, e: Expr) -> list[Expr]:
        if isinstance(e, BinaryOp) and e.op == "|":
            return self._flatten_bitpack_or(e.left) + self._flatten_bitpack_or(e.right)
        return [e]

    def _lower_bitpack_into(self, e: BinaryOp, tid: int,
                            out: list[str], temps: list) -> None:
        if e.op == "|":
            operands = self._flatten_bitpack_or(e)
            consts = [self._const_int_value(o) for o in operands]
            if any(c is not None for c in consts) and any(c is None for c in consts):
                nonconst = [o for o, c in zip(operands, consts) if c is None]
                folded = 0
                for c in consts:
                    if c is not None:
                        folded |= c
                chain_holder = self._alloc(out, TYPE_UINT)
                if len(nonconst) == 1:
                    self._lower_bitpack_operand_into(nonconst[0], chain_holder, out, temps)
                else:
                    chain = nonconst[0]
                    for o in nonconst[1:]:
                        chain = BinaryOp(op="|", left=chain, right=o)
                    self._lower_bitpack_into(chain, chain_holder, out, temps)
                out.append(f"|,T{chain_holder},#U{folded},T{tid}\n")
                return
        op = _BINOP_MAP.get(e.op, e.op)
        lc = self._const_int_value(e.left)
        rc = self._const_int_value(e.right)
        left_holder = None if lc is not None else self._alloc(out, TYPE_UINT)
        right_holder = None if rc is not None else self._alloc(out, TYPE_UINT)

        def emit_right() -> str:
            if rc is not None:
                return f"#U{rc}"
            self._lower_bitpack_operand_into(e.right, right_holder, out, temps)
            return f"T{right_holder}"

        def emit_left() -> str:
            if lc is not None:
                return f"#U{lc}"
            self._lower_bitpack_operand_into(e.left, left_holder, out, temps)
            return f"T{left_holder}"

        left_deep = isinstance(e.left, BinaryOp) and e.left.op == e.op
        if left_deep:
            left_ref = emit_left()
            right_ref = emit_right()
            out.append(f"{op},{right_ref},{left_ref},T{tid}\n")
        else:
            right_ref = emit_right()
            left_ref = emit_left()
            out.append(f"{op},{left_ref},{right_ref},T{tid}\n")

    def _lower_bitpack_operand_into(self, e: Expr, holder: int,
                                    out: list[str], temps: list) -> None:
        if isinstance(e, BinaryOp) and e.op in self._BITPACK_OPS:
            self._lower_bitpack_into(e, holder, out, temps)
        elif isinstance(e, BinaryOp) and e.op in ("<<", ">>") \
                and self._const_int_value(e.right) is None \
                and not _genv("V2_NO_BITPACK_COMPTE_VARIABLE"):
            r = self._lower_expr(e, out, temps)
            out.append(f"=,T{holder},{r.value},T{holder}\n")
        elif isinstance(e, BinaryOp) and e.op in ("<<", ">>"):
            cst = self._const_int_value(e.right)
            t_val = self._alloc(out, TYPE_UINT)
            self._lower_bitpack_operand_into(e.left, t_val, out, temps)
            out.append(f"{_BINOP_MAP[e.op]},T{t_val},#{cst},T{holder}\n")
        elif self._is_u16_cast(e) and not isinstance(e.operand, BinaryOp):
            t_cast = self._alloc(out, TYPE_U16)
            val = self._lower_expr(e.operand, out, temps)
            out.append(f"=,T{t_cast},{val.value},T{t_cast}\n")
            out.append(f"=,T{holder},T{t_cast},T{holder}\n")
        elif (self._is_u16_cast(e) and isinstance(e.operand, BinaryOp)
              and self._expr_has_u16_leaf(e.operand)):
            t_cast = self._alloc(out, TYPE_U16)
            t_inner = self._alloc(out, TYPE_UINT)
            self._lower_bitpack_operand_into(e.operand, t_inner, out, temps)
            out.append(f"=,T{t_cast},T{t_inner},T{t_cast}\n")
            out.append(f"=,T{holder},T{t_cast},T{holder}\n")
        else:
            val = self._lower_expr(e, out, temps)
            out.append(f"=,T{holder},{val.value},T{holder}\n")

    def _is_u16_bitwise_binop(self, e: Expr) -> bool:
        if not (isinstance(e, BinaryOp) and e.op in ("&", "|", "^", "<<", ">>")):
            return False
        if self._const_int_value(e) is not None:
            return False
        t = self._expr_type(e)
        return isinstance(t, IntType) and t.nbytes == 2 and not t.signed

    def _fill_u16_bitwise_operand(self, e: BinaryOp, holder: int,
                                  out: list[str], temps: list) -> None:
        op = _BINOP_MAP.get(e.op, e.op)
        rc = self._const_int_value(e.right)
        prefix = "#" if e.op in ("<<", ">>") else "#U"
        if rc is not None:
            t_tmp = self._alloc(out, TYPE_UINT)
            val = self._lower_expr(e.left, out, temps)
            out.append(f"=,T{t_tmp},{val.value},T{t_tmp}\n")
            out.append(f"{op},T{t_tmp},{prefix}{rc},T{holder}\n")
        else:
            val = self._lower_expr(e, out, temps)
            out.append(f"=,T{holder},{val.value},T{holder}\n")

    def _compare_operand_is_byte(self, x: Expr) -> bool:
        if self._is_byte_arith_binop(x):
            return True
        t = self._expr_type(x)
        return isinstance(t, IntType) and t.nbytes == 1

    def _emit_byte_binop_int_into(self, e: BinaryOp, tid: int,
                                  out: list[str], temps: list) -> None:
        op = _BINOP_MAP.get(e.op, e.op)
        lc = self._const_int_value(e.left)
        rc = self._const_int_value(e.right)
        if lc is not None:
            left_ref = f"#{lc}"
        else:
            ls = self._alloc(out, TYPE_INT)
            out.append(f"=,T{ls},{self._lower_expr(e.left, out, temps).value},T{ls}\n")
            left_ref = f"T{ls}"
        if rc is not None:
            right_ref = f"#{rc}"
        else:
            rs = self._alloc(out, TYPE_INT)
            out.append(f"=,T{rs},{self._lower_expr(e.right, out, temps).value},T{rs}\n")
            right_ref = f"T{rs}"
        out.append(f"{op},{left_ref},{right_ref},T{tid}\n")

    def _fill_compare_operand_int(self, operand: Expr, holder: int,
                                  out: list[str], temps: list) -> None:
        if self._is_byte_arith_binop(operand):
            self._emit_byte_binop_int_into(operand, holder, out, temps)
        else:
            ref = self._lower_expr(operand, out, temps).value
            out.append(f"=,T{holder},{ref},T{holder}\n")

    def _lower_operand(self, operand: Expr, out: list[str], temps: list,
                       force: Optional[int]) -> "_ExprResult":
        if (force is not None and isinstance(operand, BinaryOp)
                and operand.op in ("+", "-", "*", "/", "%")):
            return self._lower_binop(operand, out, temps,
                                     force_promoted_type_id=force)
        return self._lower_expr(operand, out, temps)

    def _lower_shift_count(self, count_expr: BinaryOp, out: list[str],
                           temps: list) -> "_ExprResult":
        count_tid = self._alloc(out, TYPE_INT)
        operand_tid = self._alloc(out, TYPE_INT)
        if self._const_int_value(count_expr.left) is not None:
            count_const = self._const_int_value(count_expr.left)
            count_operand = count_expr.right
            const_left = True
        else:
            count_const = self._const_int_value(count_expr.right)
            count_operand = count_expr.left
            const_left = False
        operand_res = self._lower_expr(count_operand, out, temps)
        out.append(f"=,T{operand_tid},{operand_res.value},T{operand_tid}\n")
        count_op = _BINOP_MAP.get(count_expr.op, count_expr.op)
        if const_left:
            out.append(f"{count_op},#{count_const},T{operand_tid},T{count_tid}\n")
        else:
            out.append(f"{count_op},T{operand_tid},#{count_const},T{count_tid}\n")
        return _ExprResult(value=f"T{count_tid}", type_tag=f"T{count_tid}")

    def _appel_droit_dabord(self, e: BinaryOp, out: list[str], temps: list) -> BinaryOp:
        if isinstance(e.right, _ValeurAbaissee) or e.op in ("&&", "||") \
                or not self._expr_has_call(e.right) \
                or self._const_int_value(e.left) is not None \
                or _genv("V2_NO_APPEL_DROIT_DABORD"):
            return e
        if self._expr_has_call(e.left):
            if _genv("V2_NO_APPELS_DEUX_COTES"):
                return e
            g, d = self._poids_cmp(e.left), self._poids_cmp(e.right)
            _rd = e.right
            while isinstance(_rd, Cast):
                _rd = _rd.operand
            _rd_ok = isinstance(_rd, Call) or (isinstance(_rd, ArrayIndex)
                                               and self._expr_has_call(_rd.index))
            _ops_ia = ("<<", ">>") if (_genv("V2_NO_POIDS_INDEX_APPEL_ARITH")
                                       or not _rd_ok) \
                else ("<<", ">>", "+", "-", "*", "&", "|", "^")
            if g is not None and e.op in _ops_ia and not _genv("V2_NO_POIDS_INDEX_APPEL"):
                if self._index_appel_sans_elargir(e.left):
                    g += 1
            if g is None or d is None or d < g:
                return e
        _rt = self._expr_type(e.right)
        if isinstance(e.right, BinaryOp) and not _genv("V2_NO_APPEL_DROIT_TYPE_OCTET") \
                and ((e.right.op in ("+", "-", "*", "/", "%")
                      and self._is_byte_expressible(e.right))
                     or self._arbre_octet_xo(e.right)):
            _tid = self._binop_promoted_type_id(e.right.left, e.right.right, e.right.op)
            if _tid in (2, 3):
                _rt = IntType(nbytes=1, signed=(_tid == 2), kind="char")
        _rr = self._lower_expr(e.right, out, temps)
        _v = _rr.value
        if (_v.startswith("*") or _v.startswith("@")) and isinstance(_rt, IntType):
            _tid = self._alloc(out, self.w.type_id(_rt))
            out.append(f"=,T{_tid},{_v},T{_tid}\n")
            _v = f"T{_tid}"
        return BinaryOp(line=e.line, col=e.col, op=e.op, left=e.left,
                        right=_ValeurAbaissee(_v, _rt, e.line, e.col))

    def _lower_binop(self, e: BinaryOp, out: list[str], temps: list,
                     result_type_override: Optional[int] = None,
                     compare_shortcircuit: bool = False,
                     force_promoted_type_id: Optional[int] = None) -> "_ExprResult":
        e = self._cmp_constante_a_droite(e)
        direct_scalar_value = self._pending_direct_scalar_value
        self._pending_direct_scalar_value = False
        if e.op in ("&&", "||"):
            return self._lower_logical_binop(e, out, temps)
        e = self._appel_droit_dabord(e, out, temps)
        folded = self._fold_const_reassoc(e)
        if folded is not None:
            return self._lower_binop(folded, out, temps, result_type_override,
                                     compare_shortcircuit, force_promoted_type_id)
        op = _BINOP_MAP.get(e.op, e.op)
        is_compare = e.op in ("==", "!=", "<", "<=", ">", ">=")
        if is_compare and not _genv("V2_NO_CMP_LONG_HORS_DOMAINE"):
            _cg, _cd = self._const_int_value(e.left), self._const_int_value(e.right)
            if (_cg is None) != (_cd is None) \
                    and self._byte_range_comparison_value(e) is None:
                _cst, _autre = (e.left, e.right) if _cg is not None else (e.right, e.left)
                _v = _cg if _cg is not None else _cd
                _tc, _ta = self._expr_type(_cst), self._expr_type(_autre)
                if isinstance(_tc, IntType) and _tc.nbytes == 4 \
                        and isinstance(_ta, IntType) and _ta.nbytes <= 2:
                    _bits = 8 * _ta.nbytes
                    _vs = _v if _v < (1 << 31) else _v - (1 << 32)
                    if _tc.signed is False:
                        _vs = _v & 0xFFFFFFFF
                    _lo, _hi = ((-(1 << (_bits - 1)), (1 << (_bits - 1)) - 1) if _ta.signed
                                else (0, (1 << _bits) - 1))
                    if _vs == 0 or not _lo <= _vs <= _hi:
                        _large = Cast(line=e.line, col=e.col,
                                      target_type=IntType(nbytes=4, signed=True, kind="long"),
                                      operand=_autre)
                        e = (BinaryOp(line=e.line, col=e.col, op=e.op, left=_cst, right=_large)
                             if _cg is not None else
                             BinaryOp(line=e.line, col=e.col, op=e.op, left=_large, right=_cst))
        if is_compare and self._cmp_octet_non_signe(e):
            def _en_u8(x):
                if self._cote_cmp_octet(x)[0] == "s":
                    return Cast(line=x.line, col=x.col, operand=x,
                                target_type=IntType(nbytes=1, signed=False, kind="char"))
                return x
            e = BinaryOp(line=e.line, col=e.col, op=e.op,
                         left=_en_u8(e.left), right=_en_u8(e.right))
        if is_compare and not getattr(self, "_cmp_en_condition", False) \
                and not _genv("V2_NO_REPLI_CMP_VALEUR"):
            _rv = self._byte_range_comparison_value(e)
            if _rv is not None:
                _tid = self._alloc(out, 16)
                out.append(f"=,T{_tid},#{_rv},T{_tid}\n")
                return _ExprResult(value=f"T{_tid}", type_tag=f"T{_tid}")
        if is_compare and not _genv("V2_NO_CMP_SIGNE_NON_SIGNE"):
            _tailles_s = (1, 2) if not _genv("V2_NO_CMP_S8_U16") else (2,)

            def _s16(x):
                t = self._expr_type(x)
                return (isinstance(t, IntType) and t.nbytes in _tailles_s and t.signed
                        and not isinstance(x, IntLiteral))

            def _u16(x):
                if isinstance(x, IntLiteral):
                    return x.suffix == "U" or (
                        x.suffix == "" and not x.decimal
                        and 32768 <= x.value <= 65535)
                t = self._expr_type(x)
                return isinstance(t, IntType) and t.nbytes == 2 and not t.signed

            def _en_non_signe(x):
                return Cast(line=x.line, col=x.col, operand=x,
                            target_type=IntType(nbytes=2, signed=False, kind="int"))
            if _s16(e.left) and _u16(e.right):
                e = BinaryOp(line=e.line, col=e.col, op=e.op,
                             left=_en_non_signe(e.left), right=e.right)
            elif _u16(e.left) and _s16(e.right):
                e = BinaryOp(line=e.line, col=e.col, op=e.op,
                             left=e.left, right=_en_non_signe(e.right))
        if is_compare and not _genv("V2_NO_CMP_SIGNE_NON_SIGNE_32"):
            _lim = 5 if not _genv("V2_NO_CMP_S32_U32") else 4

            def _s_etroit(x):
                t = self._expr_type(x)
                return (isinstance(t, IntType) and t.nbytes < _lim and t.signed
                        and self._const_int_value(x) is None)

            def _u32(x):
                t = self._expr_type(x)
                return isinstance(t, IntType) and t.nbytes == 4 and not t.signed

            def _en_u32(x):
                return Cast(line=x.line, col=x.col, operand=x,
                            target_type=IntType(nbytes=4, signed=False, kind="long"))
            if _s_etroit(e.left) and _u32(e.right):
                e = BinaryOp(line=e.line, col=e.col, op=e.op,
                             left=_en_u32(e.left), right=e.right)
            elif _u32(e.left) and _s_etroit(e.right):
                e = BinaryOp(line=e.line, col=e.col, op=e.op,
                             left=e.left, right=_en_u32(e.right))
        if not is_compare and e.op not in ("&&", "||"):
            cv = self._const_int_value(e)
            if cv is not None and not (
                    e.op == "-"
                    and isinstance(self._expr_type(e.left), PtrType)
                    and isinstance(self._expr_type(e.right), PtrType)):
                ptype = (result_type_override
                         if result_type_override is not None
                         else self._binop_promoted_type_id(e.left, e.right, e.op))
                return self._lower_folded_const(cv, ptype)
        if e.op == "&" and self._is_pixel_extract(e):
            return self._lower_pixel_extract(e, out, temps)
        if e.op == "&" and self._is_call_deref_extract(e):
            return self._lower_call_deref_extract(e, out, temps)
        if e.op == "+" and self._is_far_ptr_arith(e):
            return self._lower_far_ptr_arith(e, out, temps)
        is_shift = e.op in ("<<", ">>")
        left_const = self._const_int_value(e.left)
        right_const = self._const_int_value(e.right)
        left_is_lit = left_const is not None
        right_is_lit = right_const is not None
        is_commutative = e.op in ("+", "*", "&", "|", "^")
        left_is_lit_token = isinstance(e.left, IntLiteral)
        if not left_is_lit_token and isinstance(e.left, (Cast, UnaryOp)) \
                and not _genv("V2_NO_CAST_LITTERAL_COMMUTE"):
            _o = e.left
            while isinstance(_o, Cast) or (isinstance(_o, UnaryOp)
                                           and _o.op in ("-", "~", "+")):
                _o = _o.operand
            left_is_lit_token = isinstance(_o, IntLiteral)
        left_is_folded_const = left_is_lit and not left_is_lit_token
        if is_commutative and left_is_lit_token and not right_is_lit:
            e = BinaryOp(line=e.line, col=e.col, op=e.op, left=e.right, right=e.left)
            left_const, right_const = right_const, left_const
            left_is_lit, right_is_lit = right_is_lit, left_is_lit
        is_ptr_diff = (
            e.op == "-"
            and self._ptr_ou_tableau(self._expr_type(e.left))
            and self._ptr_ou_tableau(self._expr_type(e.right))
        )
        if is_shift:
            left_type = self._expr_type(e.left)
            if self._arbre_octet_xo(e.left):
                _tid = self._binop_promoted_type_id(e.left.left, e.left.right, e.left.op)
                if _tid in (2, 3):
                    left_type = IntType(nbytes=1, signed=(_tid == 2), kind="char")
            if isinstance(left_type, IntType):
                if left_type.nbytes == 4:
                    promoted_type_id = TYPE_U32 if not left_type.signed else TYPE_S32
                elif left_type.nbytes == 1 and left_const is not None \
                        and not _genv("V2_NO_DECALAGE_CST_OCTET_INT"):
                    promoted_type_id = TYPE_INT
                elif left_type.nbytes == 1:
                    promoted_type_id = 3 if not left_type.signed else 2
                elif not left_type.signed and left_type.nbytes == 2:
                    promoted_type_id = TYPE_UINT
                else:
                    promoted_type_id = TYPE_INT
            else:
                promoted_type_id = TYPE_INT
            shift_count_expr = (
                isinstance(e.right, BinaryOp)
                and e.right.op in ("+", "-")
                and (
                    (self._const_int_value(e.right.left) is not None
                     and isinstance(self._expr_type(e.right.right), IntType)
                     and self._expr_type(e.right.right).nbytes == 1)
                    or
                    (self._const_int_value(e.right.right) is not None
                     and isinstance(self._expr_type(e.right.left), IntType)
                     and self._expr_type(e.right.left).nbytes == 1)
                )
            )
            shift_count_promoted = bool(shift_count_expr)
        elif not is_compare:
            promoted_type_id = self._binop_promoted_type_id(e.left, e.right, e.op)
        else:
            promoted_type_id = TYPE_UINT
            shift_count_promoted = False
        if self._arith_coerce_on and id(e) in self._coerced_int:
            promoted_type_id = TYPE_INT
        if (self._arith_coerce_on and e.op in ("*", "/", "%")
                and promoted_type_id in (TYPE_INT, TYPE_UINT)):
            self._mark_coerced_int(e.left)
            self._mark_coerced_int(e.right)
        if force_promoted_type_id is not None and not is_compare:
            if force_promoted_type_id in (2, 3) and not is_shift:
                promoted_type_id = force_promoted_type_id
            elif promoted_type_id in (2, 3) and force_promoted_type_id not in (2, 3):
                promoted_type_id = force_promoted_type_id
        if not is_shift:
            shift_count_promoted = False
        if is_shift:
            lit_prefix = "#"
        elif is_compare:
            other = e.right if left_is_lit else e.left
            lit_node = e.left if left_is_lit else e.right
            other_type = self._expr_type(other)
            cmp_lit_val = left_const if left_is_lit else right_const
            lit_uint_tern = (getattr(self, "_in_ternary_cond", False)
                             and isinstance(lit_node, IntLiteral)
                             and lit_node.suffix in ("U", "UL"))
            if (isinstance(other_type, IntType) and other_type.nbytes == 4
                    and cmp_lit_val not in (0, None)):
                lit_prefix = "#LU" if not other_type.signed else "#L"
            elif (self._operand_needs_uint(other) or lit_uint_tern) and not compare_shortcircuit:
                lit_prefix = "#U"
            else:
                lit_prefix = "#"
        else:
            if promoted_type_id == TYPE_U32:
                lit_prefix = "#LU"
            elif promoted_type_id == TYPE_S32:
                lit_prefix = "#L"
            elif promoted_type_id == TYPE_UINT:
                lit_prefix = "#U"
            else:
                lit_prefix = "#"

        if (e.op in ("&", "|")
                and right_is_lit
                and isinstance(e.right, IntLiteral)
                and e.right.suffix in ("U", "UL")
                and promoted_type_id in (2, 3)
                and force_promoted_type_id is None
                and result_type_override is None):
            _lt = self._expr_type(e.left)
            if (isinstance(_lt, IntType) and _lt.nbytes == 1
                    and "const" in getattr(_lt, "qualifiers", frozenset())):
                result_tid = self._alloc(out, self.w.type_id(_lt))
                lval = self._lower_operand(e.left, out, temps, force_promoted_type_id)
                lit = self._lower_int_lit(e.right)
                out.append(f"{op},{lval.value},{lit.value},T{result_tid}\n")
                return _ExprResult(value=f"T{result_tid}", type_tag=f"T{result_tid}")

        both_ptr_indexed = (
            is_compare
            and isinstance(e.left, ArrayIndex)
            and isinstance(e.right, ArrayIndex)
            and isinstance(self._expr_type(e.left.array), PtrType)
            and isinstance(self._expr_type(e.right.array), PtrType)
            and self._const_int_value(e.left.index) is None
            and self._const_int_value(e.right.index) is None
        )
        if both_ptr_indexed:
            lpt = self._expr_type(e.left.array)
            rpt = self._expr_type(e.right.array)
            result_tid = self._alloc(out, 16)
            l_holder = self._alloc(out, self._value_type_id(lpt, out))
            r_holder = self._alloc(out, self._value_type_id(rpt, out))
            lref = self._lower_pointer_index_ref(e.left, lpt, out, temps,
                                                 addr_tid=l_holder)
            rref = self._lower_pointer_index_ref(e.right, rpt, out, temps,
                                                 addr_tid=r_holder)
            out.append(f"{op},{rref},{lref},T{result_tid}\n")
            return _ExprResult(value=f"T{result_tid}", type_tag=f"T{result_tid}")

        both_deref = (
            isinstance(e.left, UnaryOp) and e.left.op == "*"
            and isinstance(e.right, UnaryOp) and e.right.op == "*"
        )
        if is_compare and both_deref:
            result_tid = self._alloc(out, 16)
            lp = self._lower_expr(e.left.operand, out, temps)
            lt = self._expr_type(e.left.operand)
            l_tid = self._alloc(out, self.w.type_id(lt) if lt else TYPE_UINT)
            rp = self._lower_expr(e.right.operand, out, temps)
            rt = self._expr_type(e.right.operand)
            r_tid = self._alloc(out, self.w.type_id(rt) if rt else TYPE_UINT)
            out.append(f"=,T{l_tid},{lp.value},T{l_tid}\n")
            out.append(f"=,T{r_tid},{rp.value},T{r_tid}\n")
            out.append(f"{op},*T{l_tid},*T{r_tid},T{result_tid}\n")
            return _ExprResult(value=f"T{result_tid}", type_tag=f"T{result_tid}")

        if (is_compare
                and _genv("V2_NO_CMP_OCTET_SURVIT_XO")
                and (self._is_byte_arith_binop(e.left)
                     or self._is_byte_arith_binop(e.right))
                and self._compare_operand_is_byte(e.left)
                and self._compare_operand_is_byte(e.right)):
            result_tid = self._alloc(out, 16)
            l_holder = self._alloc(out, TYPE_INT)
            r_holder = self._alloc(out, TYPE_INT)
            self._fill_compare_operand_int(e.right, r_holder, out, temps)
            self._fill_compare_operand_int(e.left, l_holder, out, temps)
            out.append(f"{op},T{l_holder},T{r_holder},T{result_tid}\n")
            return _ExprResult(value=f"T{result_tid}", type_tag=f"T{result_tid}")

        if (is_compare
                and self._is_u16_bitwise_binop(e.left)
                and self._is_u16_bitwise_binop(e.right)):
            result_tid = self._alloc(out, 16)
            l_holder = self._alloc(out, TYPE_UINT)
            r_holder = self._alloc(out, TYPE_UINT)
            self._fill_u16_bitwise_operand(e.right, r_holder, out, temps)
            self._fill_u16_bitwise_operand(e.left, l_holder, out, temps)
            out.append(f"{op},T{l_holder},T{r_holder},T{result_tid}\n")
            return _ExprResult(value=f"T{result_tid}", type_tag=f"T{result_tid}")

        if is_compare:
            result_tid = self._alloc(out, 16)
            lnat = None if left_is_lit else self._natural_tac_type_id(e.left)
            rnat = None if right_is_lit else self._natural_tac_type_id(e.right)
            common = (self._common_arith_type_id(lnat, rnat)
                      if (lnat is not None and rnat is not None and lnat != rnat)
                      else None)
            if common is not None:
                l_hold = self._alloc(out, common) if lnat != common else None
                r_hold = self._alloc(out, common) if rnat != common else None

                def _cote(x, hold):
                    v = self._lower_expr(x, out, temps)
                    if hold is not None:
                        out.append(f"=,T{hold},{v.value},T{hold}\n")
                        v = _ExprResult(value=f"T{hold}", type_tag=f"T{hold}")
                    return v
                if self._cmp_droite_dabord(e):
                    rval = _cote(e.right, r_hold)
                    lval = _cote(e.left, l_hold)
                else:
                    lval = _cote(e.left, l_hold)
                    rval = _cote(e.right, r_hold)
                out.append(f"{op},{lval.value},{rval.value},T{result_tid}\n")
                return _ExprResult(value=f"T{result_tid}", type_tag=f"T{result_tid}")
            def _cst_cmp(x, v):
                tx = self._expr_type(x)
                if isinstance(tx, IntType) and tx.nbytes == 4 \
                        and not _genv("V2_NO_CMP_CST_CAST32"):
                    tid = TYPE_S32 if tx.signed else TYPE_U32
                    return self._lower_const_int_value(
                        v, self._literal_prefix_for_type_id(tid), tid)
                if isinstance(tx, IntType) and tx.nbytes in (1, 2) \
                        and lit_prefix in ("#L", "#LU") \
                        and not _genv("V2_NO_CMP_CST_ETROIT32"):
                    if lit_prefix == "#LU" and v < 0:
                        return _ExprResult(value=f"#LU{v & 0xFFFFFFFF}", type_tag="T1")
                    _p = "#U" if (tx.nbytes == 2 and not tx.signed) else "#"
                    return _ExprResult(value=f"{_p}{v}", type_tag="T1")
                return self._lower_const_int_value(v, lit_prefix, promoted_type_id)
            _r_avant = None
            if not right_is_lit and not left_is_lit and self._cmp_droite_dabord(e):
                _r_avant = self._lower_expr(e.right, out, temps)
            if left_is_lit:
                if isinstance(e.left, IntLiteral):
                    lval = self._lower_int_lit(
                        e.left, force_prefix=self._compare_lit_prefix(e.left, lit_prefix))
                else:
                    lval = _cst_cmp(e.left, left_const)
            else:
                lval = self._lower_expr(e.left, out, temps)
            if right_is_lit:
                if isinstance(e.right, IntLiteral):
                    rval = self._lower_int_lit(
                        e.right, force_prefix=self._compare_lit_prefix(e.right, lit_prefix))
                else:
                    rval = _cst_cmp(e.right, right_const)
            elif _r_avant is not None:
                rval = _r_avant
            else:
                rval = self._lower_expr(e.right, out, temps)
            out.append(f"{op},{lval.value},{rval.value},T{result_tid}\n")
            return _ExprResult(value=f"T{result_tid}", type_tag=f"T{result_tid}")

        if self._is_byte_bitwise_binop(e):
            result_tid = self._alloc(out, promoted_type_id)
            left_ref, right_ref = self._lower_byte_bitwise_refs(
                e.left, e.right, promoted_type_id, out, temps
            )
            out.append(f"{op},{left_ref},{right_ref},T{result_tid}\n")
            return _ExprResult(value=f"T{result_tid}", type_tag=f"T{result_tid}")
        volatile_byte_result_type = None
        if e.op in ("&", "|", "^"):
            volatile_byte_result_type = self._volatile_byte_bitwise_result_type_id(e, out)
        if volatile_byte_result_type is not None:
            result_tid = self._alloc(out, volatile_byte_result_type)
            if left_is_lit:
                left_ref = f"#{left_const}"
            else:
                left_ref = self._lower_expr(e.left, out, temps).value
            if right_is_lit:
                right_ref = f"#{right_const}"
            else:
                right_ref = self._lower_expr(e.right, out, temps).value
            out.append(f"{op},{left_ref},{right_ref},T{result_tid}\n")
            return _ExprResult(value=f"T{result_tid}", type_tag=f"T{result_tid}")

        def _ptrish(x):
            t = self._expr_type(x)
            if isinstance(t, ArrayType) \
                    and isinstance(x, (Identifier, MemberAccess)) \
                    and not _genv("V2_NO_TABLEAU_PLUS_INT"):
                return PtrType(target=t.element)
            return t
        def _intish(x):
            t = self._expr_type(x)
            if isinstance(t, IntType):
                return True
            return (t is None and isinstance(x, BinaryOp)
                    and x.op in ("+", "-", "*", "<<", ">>", "&", "|", "^", "/", "%")
                    and not isinstance(_ptrish(x.left), (PtrType, ArrayType))
                    and not isinstance(_ptrish(x.right), (PtrType, ArrayType))
                    and not _genv("V2_NO_INDICE_CALCULE"))
        ptr_plus_int = (
            e.op in ("+", "-")
            and (
                (isinstance(_ptrish(e.left), PtrType)
                 and _intish(e.right))
                or (e.op == "+"
                    and isinstance(_ptrish(e.right), PtrType)
                    and _intish(e.left))
            )
        )
        if ptr_plus_int:
            ptr_expr, int_expr = (
                (e.left, e.right)
                if isinstance(_ptrish(e.left), PtrType)
                else (e.right, e.left)
            )
            ptr_type = _ptrish(ptr_expr)
            result_tid = self._alloc(out, self._value_type_id(ptr_type, out) if ptr_type else TYPE_UINT)
            int_type = self._expr_type(int_expr)
            if isinstance(int_expr, IntLiteral):
                if isinstance(ptr_expr, MemberAccess) \
                        and isinstance(self._expr_type(ptr_expr), ArrayType) \
                        and not _genv("V2_NO_MEMBRE_TABLEAU_PLIE"):
                    prep = self._prepare_member_ptr(
                        ptr_expr, out, temps, preassigned_ptr_tid=result_tid)
                    if prep is not None:
                        _, base_ref, offset = prep
                        esz = self.w.sizeof_type(ptr_type.target) or 1
                        k = int(int_expr.value) * esz
                        off = offset - k if op == "-" else offset + k
                        out.append(f"+,{base_ref},#{off},T{result_tid}\n")
                        return _ExprResult(value=f"T{result_tid}",
                                           type_tag=f"T{result_tid}")
                ptr_val = self._lower_expr(ptr_expr, out, temps)
                esz = 1
                if ptr_type is not None and ptr_type.target is not None:
                    esz = self.w.sizeof_type(ptr_type.target) or 1
                off = int(int_expr.value) * esz
                if op == "-":
                    off = -off
                out.append(f"+,{ptr_val.value},#{off},T{result_tid}\n")
                return _ExprResult(value=f"T{result_tid}", type_tag=f"T{result_tid}")
            ptr_cast_const = (
                self._ptr_const_value(ptr_expr)
                if isinstance(ptr_expr, Cast) and isinstance(ptr_expr.target_type, PtrType)
                else None
            )
            if ptr_cast_const is not None:
                wide_type = TYPE_U32
                if isinstance(int_type, IntType) and int_type.signed:
                    wide_type = TYPE_S32
                wide_tid = self._alloc(out, wide_type)
                if (self._is_u16_cast_of_binop(int_expr)
                        and self._arith_chain_all_u16_leaves(int_expr.operand)):
                    t_cast = self._alloc(out, TYPE_U16)
                    t_inner = self._alloc(out, TYPE_UINT)
                    self._lower_arith_tree_into(int_expr.operand, t_inner, TYPE_UINT, out, temps)
                    out.append(f"=,T{t_cast},T{t_inner},T{t_cast}\n")
                    int_ref = f"T{t_cast}"
                elif (isinstance(int_expr, BinaryOp)
                        and int_expr.op in self._ARITH_TREE_OPS
                        and self._arith_chain_has_u16_cast(int_expr)
                        and self._arith_chain_all_u16_or_cast(int_expr)):
                    off_tid = self._alloc(out, TYPE_UINT)
                    self._lower_arith_tree_into(int_expr, off_tid, TYPE_UINT, out, temps)
                    int_ref = f"T{off_tid}"
                else:
                    int_ref = self._lower_expr(int_expr, out, temps).value
                out.append(f"=,T{wide_tid},{int_ref},T{wide_tid}\n")
                elem_size = (self.w.sizeof_type(ptr_type.target)
                             if ptr_type is not None
                             and getattr(ptr_type, "target", None) is not None
                             else 1)
                if elem_size > 1:
                    scaled_tid = self._alloc(out, wide_type)
                    out.append(
                        f"*,T{wide_tid},#LU{elem_size},T{scaled_tid}\n")
                    out.append(
                        f"{op},T{scaled_tid},#LU{ptr_cast_const},"
                        f"T{result_tid}\n")
                else:
                    out.append(
                        f"{op},T{wide_tid},#LU{ptr_cast_const},T{result_tid}\n")
                return _ExprResult(value=f"T{result_tid}", type_tag=f"T{result_tid}")
            prepared_ptr = (
                self._prepare_member_ptr(ptr_expr, out, temps)
                if isinstance(ptr_expr, MemberAccess)
                else None
            )
            wide_type = TYPE_U32
            if isinstance(int_type, IntType) and int_type.signed:
                wide_type = TYPE_S32
            esz = 1
            if ptr_type is not None and getattr(ptr_type, "target", None) is not None:
                esz = self.w.sizeof_type(ptr_type.target) or 1
            scaled_tid = (self._alloc(out, wide_type)
                          if esz > 1 and not _genv("V2_NO_PTR_ECHELLE")
                          else None)
            wide_tid = self._alloc(out, wide_type)
            if prepared_ptr is not None:
                ptr_tid, base_ref, offset = prepared_ptr
                out.append(f"+,{base_ref},#LU{offset},T{ptr_tid}\n")
                _champ_tab = isinstance(self._expr_type(ptr_expr), ArrayType) \
                    and not _genv("V2_NO_TABLEAU_PLUS_INT")
                ptr_val = _ExprResult(
                    value=f"T{ptr_tid}" if _champ_tab else f"*T{ptr_tid}",
                    type_tag=f"T{ptr_tid}")
            else:
                ptr_val = self._lower_expr(ptr_expr, out, temps)
            if int_type is None and isinstance(int_expr, BinaryOp) \
                    and not _genv("V2_NO_INDICE_CALCULE"):
                int_val = self._lower_binop(int_expr, out, temps,
                                            force_promoted_type_id=TYPE_UINT)
            else:
                int_val = self._lower_expr(int_expr, out, temps)
            out.append(f"=,T{wide_tid},{int_val.value},T{wide_tid}\n")
            if scaled_tid is not None:
                out.append(f"*,T{wide_tid},#LU{esz},T{scaled_tid}\n")
                wide_tid = scaled_tid
            if op == "-":
                out.append(f"{op},{ptr_val.value},T{wide_tid},T{result_tid}\n")
            else:
                out.append(f"{op},T{wide_tid},{ptr_val.value},T{result_tid}\n")
            return _ExprResult(value=f"T{result_tid}", type_tag=f"T{result_tid}")

        both_ptr_index_lit = (
            e.op in ("+", "-", "&", "|", "^")
            and isinstance(e.left, ArrayIndex)
            and isinstance(e.right, ArrayIndex)
            and isinstance(self._expr_type(e.left.array), PtrType)
            and isinstance(self._expr_type(e.right.array), PtrType)
            and self._const_int_value(e.left.index) is not None
            and self._const_int_value(e.right.index) is not None
        )
        if both_ptr_index_lit:
            result_tid = self._alloc(out, promoted_type_id)
            left_tid = self._alloc(out, promoted_type_id)
            right_tid = self._alloc(out, promoted_type_id)
            rval = self._lower_expr(e.right, out, temps)
            out.append(f"=,T{right_tid},{rval.value},T{right_tid}\n")
            lval = self._lower_expr(e.left, out, temps)
            out.append(f"=,T{left_tid},{lval.value},T{left_tid}\n")
            out.append(f"{op},T{left_tid},T{right_tid},T{result_tid}\n")
            return _ExprResult(value=f"T{result_tid}", type_tag=f"T{result_tid}")

        if (self._arith_coerce_on and e.op in ("+", "-")
                and promoted_type_id in (TYPE_INT, TYPE_UINT)
                and id(e) not in self._coerced_int
                and self._arith_chain_has_cast(e)):
            self._mark_arith_chain_int(e)
        if (self._arith_coerce_on and e.op in ("+", "-")
                and (id(e) in self._coerced_int
                     or (force_promoted_type_id in (TYPE_INT, TYPE_UINT)
                         and self._is_byte_expressible(e)))):
            self._mark_coerced_int(e)
            result_tid = self._alloc(out, promoted_type_id)
            self._lower_coerced_into(e, result_tid, out, temps)
            return _ExprResult(value=f"T{result_tid}", type_tag=f"T{result_tid}")
        if (e.op == "+"
                and promoted_type_id == TYPE_UINT
                and direct_scalar_value
                and result_type_override is None
                and force_promoted_type_id is None
                and isinstance(e.left, BinaryOp) and e.left.op == "*"
                and self._const_int_value(e.right) is None
                and not isinstance(e.right, BinaryOp)
                and (self._is_u16_cast(e.right) or self._is_u16_cast(e.left.left))):
            result_tid = self._alloc(out, TYPE_UINT)
            mul_tid = self._alloc(out, TYPE_UINT)
            right_holder = self._alloc(out, TYPE_UINT)
            self._lower_arith_operand_into(e.right, right_holder, TYPE_UINT, out, temps)
            self._lower_arith_tree_into(e.left, mul_tid, TYPE_UINT, out, temps)
            out.append(f"+,T{mul_tid},T{right_holder},T{result_tid}\n")
            return _ExprResult(value=f"T{result_tid}", type_tag=f"T{result_tid}")
        if (e.op in ("+", "-")
                and promoted_type_id == TYPE_UINT
                and direct_scalar_value
                and result_type_override is None
                and force_promoted_type_id is None
                and self._additive_chain_has_nested_binop(e)
                and self._arith_chain_all_u16_leaves(e)):
            result_tid = self._alloc(out, promoted_type_id)
            self._lower_arith_tree_into(e, result_tid, promoted_type_id, out, temps)
            return _ExprResult(value=f"T{result_tid}", type_tag=f"T{result_tid}")
        result_tid = self._alloc(out, result_type_override
                                 if result_type_override is not None
                                 else promoted_type_id)
        left_type = self._expr_type(e.left)
        right_type = self._expr_type(e.right)
        left_id = (
            self.w.base_type_id(left_type)
            if isinstance(left_type, IntType)
            else (self.w.type_id(left_type) if left_type else None)
        )
        right_id = (
            self.w.base_type_id(right_type)
            if isinstance(right_type, IntType)
            else (self.w.type_id(right_type) if right_type else None)
        )
        skip_left_load = (left_is_lit or left_id == promoted_type_id
                          or is_ptr_diff)
        skip_right_load = (right_is_lit or right_id == promoted_type_id
                           or is_ptr_diff)
        if is_shift and self._compte_32(e.right)                 and not _genv("V2_NO_DECALAGE_COMPTE_HORS_TYPE"):
            skip_right_load = True
        if force_promoted_type_id in (2, 3):
            if not left_is_lit and self._is_byte_expressible(e.left):
                skip_left_load = True
            if not right_is_lit and self._is_byte_expressible(e.right):
                skip_right_load = True
        if promoted_type_id in (2, 3):
            if (not left_is_lit and not skip_left_load
                    and isinstance(e.left, BinaryOp)
                    and (self._is_byte_expressible(e.left)
                         or self._arbre_octet_xo(e.left))):
                skip_left_load = True
            if (not right_is_lit and not skip_right_load
                    and isinstance(e.right, BinaryOp)
                    and (self._is_byte_expressible(e.right)
                         or self._arbre_octet_xo(e.right))):
                skip_right_load = True
        if is_shift and shift_count_promoted:
            skip_right_load = True
            right_load_type = TYPE_INT
        else:
            right_load_type = promoted_type_id
        if (e.op in ("|", "&", "^")
                and promoted_type_id in (TYPE_INT, TYPE_UINT)
                and not left_is_lit and not right_is_lit
                and isinstance(e.left, BinaryOp) and e.left.op in ("<<", ">>")
                and isinstance(e.right, (Cast, BinaryOp))):
            left_tid = self._alloc(out, promoted_type_id)
            right_tid = self._alloc(out, promoted_type_id)
            rval = self._lower_expr(e.right, out, temps)
            out.append(f"=,T{right_tid},{rval.value},T{right_tid}\n")
            if isinstance(e.left.right, IntLiteral):
                operand_tid = self._alloc(out, promoted_type_id)
                inner = self._lower_expr(e.left.left, out, temps)
                out.append(f"=,T{operand_tid},{inner.value},T{operand_tid}\n")
                count = self._lower_int_lit(e.left.right)
                out.append(f"{e.left.op},T{operand_tid},{count.value},T{left_tid}\n")
            else:
                self._lower_expr_into_preallocated_temp(e.left, left_tid, out, temps)
            out.append(f"{op},T{left_tid},T{right_tid},T{result_tid}\n")
            return _ExprResult(value=f"T{result_tid}", type_tag=f"T{result_tid}")
        if (e.op == "+" and promoted_type_id in (TYPE_INT, TYPE_UINT)
                and not left_is_lit and not right_is_lit
                and isinstance(e.left, BinaryOp) and e.left.op == "*"
                and (isinstance(e.left.left, Cast) or isinstance(e.left.right, Cast))
                and self._is_simple_value_expr(e.right)):
            left_tid = self._alloc(out, promoted_type_id)
            right_tid = self._alloc(out, promoted_type_id)
            rval = self._lower_expr(e.right, out, temps)
            out.append(f"=,T{right_tid},{rval.value},T{right_tid}\n")
            self._lower_expr_into_preallocated_temp(e.left, left_tid, out, temps)
            out.append(f"+,T{left_tid},T{right_tid},T{result_tid}\n")
            return _ExprResult(value=f"T{result_tid}", type_tag=f"T{result_tid}")
        if (is_commutative
                and isinstance(e.left, Call)
                and not isinstance(e.right, Call)
                and not left_is_lit and not right_is_lit
                and not skip_left_load and not skip_right_load):
            left_tid = self._alloc(out, promoted_type_id)
            right_tid = self._alloc(out, right_load_type)
            left_res = self._lower_expr(e.left, out, temps)
            right_res = self._lower_expr(e.right, out, temps)
            out.append(f"=,T{left_tid},{left_res.value},T{left_tid}\n")
            out.append(f"=,T{right_tid},{right_res.value},T{right_tid}\n")
            out.append(f"{op},T{right_tid},T{left_tid},T{result_tid}\n")
            return _ExprResult(value=f"T{result_tid}", type_tag=f"T{result_tid}")
        if (is_commutative
                and not left_is_lit and not right_is_lit
                and not skip_left_load and not skip_right_load
                and isinstance(e.left, Cast) and isinstance(e.right, Cast)):
            left_tid = self._alloc(out, promoted_type_id)
            right_tid = self._alloc(out, right_load_type)
            if self._expr_has_call(e.left) and not self._expr_has_call(e.right) \
                    and not _genv("V2_NO_APPEL_GAUCHE_DABORD"):
                left_res = self._lower_expr(e.left, out, temps)
                out.append(f"=,T{left_tid},{left_res.value},T{left_tid}\n")
                right_res = self._lower_expr(e.right, out, temps)
                out.append(f"=,T{right_tid},{right_res.value},T{right_tid}\n")
                out.append(f"{op},T{right_tid},T{left_tid},T{result_tid}\n")
                return _ExprResult(value=f"T{result_tid}", type_tag=f"T{result_tid}")
            right_res = self._lower_expr(e.right, out, temps)
            out.append(f"=,T{right_tid},{right_res.value},T{right_tid}\n")
            left_res = self._lower_expr(e.left, out, temps)
            out.append(f"=,T{left_tid},{left_res.value},T{left_tid}\n")
            out.append(f"{op},T{left_tid},T{right_tid},T{result_tid}\n")
            return _ExprResult(value=f"T{result_tid}", type_tag=f"T{result_tid}")
        if (is_commutative
                and not left_is_lit and not right_is_lit
                and skip_left_load and skip_right_load
                and not self._is_simple_value_expr(e.left)
                and not self._is_simple_value_expr(e.right)):
            left_tid = self._alloc(out, promoted_type_id)
            right_tid = self._alloc(out, right_load_type)
            _l = e.left
            while isinstance(_l, Cast):
                _l = _l.operand
            _rd = e.right
            while isinstance(_rd, Cast):
                _rd = _rd.operand
            _appel_g = ((isinstance(_l, Call)
                         or (self._expr_has_call(e.left)
                             and not _genv("V2_NO_APPEL_ENFOUI_GAUCHE_DABORD")))
                        and not self._expr_has_call(e.right)
                        and not _genv("V2_NO_APPEL_GAUCHE_DABORD_COMMUT"))
            _gauche_lourde = False
            if self._expr_has_call(e.left) and self._expr_has_call(e.right) \
                    and not _genv("V2_NO_COMMUT_POIDS_APPELS"):
                _pg, _pd = self._poids_cmp(e.left), self._poids_cmp(e.right)
                _gauche_lourde = _pg is not None and _pd is not None and _pg > _pd
            if _appel_g or _gauche_lourde or (self._index_appel_sans_elargir(e.left)
                            and (isinstance(_rd, Call) or (isinstance(_rd, ArrayIndex)
                                                           and self._expr_has_call(_rd.index)))
                            and not _genv("V2_NO_POIDS_INDEX_APPEL_ARITH")
                            and not _genv("V2_NO_POIDS_INDEX_APPEL")):
                self._lower_expr_into_preallocated_temp(e.left, left_tid, out, temps)
                self._lower_expr_into_preallocated_temp(e.right, right_tid, out, temps)
            else:
                self._lower_expr_into_preallocated_temp(e.right, right_tid, out, temps)
                self._lower_expr_into_preallocated_temp(e.left, left_tid, out, temps)
            if _appel_g:
                out.append(f"{op},T{right_tid},T{left_tid},T{result_tid}\n")
            else:
                out.append(f"{op},T{left_tid},T{right_tid},T{result_tid}\n")
            return _ExprResult(value=f"T{result_tid}", type_tag=f"T{result_tid}")
        preload_left_tid = None
        preload_right_tid = None
        if not left_is_lit and not skip_left_load and isinstance(e.left, Cast):
            preload_left_tid = self._alloc(out, promoted_type_id)
        if not right_is_lit and not skip_right_load and isinstance(e.right, Cast):
            preload_right_tid = self._alloc(out, right_load_type)
        if (is_commutative and not left_is_lit and not right_is_lit
                and not skip_left_load and skip_right_load
                and self._is_simple_value_expr(e.left)
                and not self._is_simple_value_expr(e.right)
                and (_genv("V2_NO_APPEL_GAUCHE_DABORD")
                     or not (self._expr_has_call(e.left)
                             and not self._expr_has_call(e.right)))):
            left_tid = self._alloc(out, promoted_type_id)
            rval = self._lower_expr(e.right, out, temps)
            lval = self._lower_expr(e.left, out, temps)
            out.append(f"=,T{left_tid},{lval.value},T{left_tid}\n")
            out.append(f"{op},T{left_tid},{rval.value},T{result_tid}\n")
            return _ExprResult(value=f"T{result_tid}", type_tag=f"T{result_tid}")
        if (is_commutative and not left_is_lit and not right_is_lit
                and skip_left_load and skip_right_load
                and promoted_type_id not in (TYPE_S32, TYPE_U32)
                and self._is_simple_value_expr(e.left)
                and not self._is_simple_value_expr(e.right)
                and (_genv("V2_NO_APPEL_GAUCHE_DABORD")
                     or not (self._expr_has_call(e.left)
                             and not self._expr_has_call(e.right)))):
            left_tid = self._alloc(out, promoted_type_id)
            rval = self._lower_expr(e.right, out, temps)
            lval = self._lower_expr(e.left, out, temps)
            out.append(f"=,T{left_tid},{lval.value},T{left_tid}\n")
            out.append(f"{op},T{left_tid},{rval.value},T{result_tid}\n")
            return _ExprResult(value=f"T{result_tid}", type_tag=f"T{result_tid}")
        eval_right_first = (
            is_commutative
            and not left_is_lit
            and not right_is_lit
            and skip_left_load
            and skip_right_load
            and (
                not self._is_simple_value_expr(e.left)
                or not self._is_simple_value_expr(e.right)
            )
            and (_genv("V2_NO_APPEL_GAUCHE_DABORD")
                 or not (self._expr_has_call(e.left) and not self._expr_has_call(e.right)))
        )
        _compte_natif = (is_shift and self._compte_32(e.right)
                         and not _genv("V2_NO_DECALAGE_COMPTE_HORS_TYPE"))
        if eval_right_first:
            if right_is_lit:
                rval = self._lower_const_int_value(right_const, lit_prefix, promoted_type_id)
            else:
                if is_shift and shift_count_expr:
                    rval = self._lower_shift_count(e.right, out, temps)
                else:
                    rval = self._lower_operand(e.right, out, temps,
                                               None if _compte_natif else force_promoted_type_id)
            if left_is_lit:
                if is_shift and isinstance(e.left, IntLiteral):
                    lval = self._lower_int_lit(e.left)
                elif is_shift and not _genv("V2_NO_DECALAGE_GAUCHE_CST_PREFIXE"):
                    lval = self._gauche_cst_decalage(left_const, promoted_type_id)
                else:
                    lval = self._lower_const_int_value(left_const, lit_prefix, promoted_type_id)
            else:
                lval = self._lower_operand(e.left, out, temps, force_promoted_type_id)
        else:
            if left_is_lit:
                if is_shift and isinstance(e.left, IntLiteral):
                    lval = self._lower_int_lit(e.left)
                elif is_shift and not _genv("V2_NO_DECALAGE_GAUCHE_CST_PREFIXE"):
                    lval = self._gauche_cst_decalage(left_const, promoted_type_id)
                else:
                    lval = self._lower_const_int_value(left_const, lit_prefix, promoted_type_id)
            else:
                lval = self._lower_operand(e.left, out, temps, force_promoted_type_id)
            if right_is_lit:
                rval = self._lower_const_int_value(right_const, lit_prefix, promoted_type_id)
            else:
                if is_shift and shift_count_expr:
                    rval = self._lower_shift_count(e.right, out, temps)
                else:
                    rval = self._lower_operand(e.right, out, temps,
                                               None if _compte_natif else force_promoted_type_id)
        swap = (is_commutative and skip_left_load and not skip_right_load)
        if swap:
            lval, rval = rval, lval
            left_is_lit, right_is_lit = right_is_lit, left_is_lit
            skip_left_load, skip_right_load = skip_right_load, skip_left_load
        if (is_commutative and skip_left_load and skip_right_load
                and self._is_simple_value_expr(e.left)
                and not self._is_simple_value_expr(e.right)):
            lval, rval = rval, lval
        left_ref = lval.value
        right_ref = rval.value
        if not skip_left_load:
            left_tid = preload_left_tid if preload_left_tid is not None else self._alloc(out, promoted_type_id)
            left_ref = f"T{left_tid}"
        if not skip_right_load:
            right_tid = preload_right_tid if preload_right_tid is not None else self._alloc(out, right_load_type)
            right_ref = f"T{right_tid}"
        if not skip_right_load:
            out.append(f"=,{right_ref},{rval.value},{right_ref}\n")
        if not skip_left_load:
            out.append(f"=,{left_ref},{lval.value},{left_ref}\n")
        _r = e.right
        while isinstance(_r, Cast):
            _r = _r.operand
        _replie_ok = (not left_is_folded_const
                      or (isinstance(_r, BinaryOp) and right_ref.startswith("T")
                          and not _genv("V2_NO_REPLIEE_APRES_CALCUL")))
        if (is_commutative and left_ref.startswith("#")
                and not right_ref.startswith("#")
                and _replie_ok):
            left_ref, right_ref = right_ref, left_ref
        out.append(f"{op},{left_ref},{right_ref},T{result_tid}\n")
        return _ExprResult(value=f"T{result_tid}", type_tag=f"T{result_tid}")

    def _is_byte_bitwise_binop(self, e: BinaryOp) -> bool:
        if e.op not in ("&", "|", "^"):
            return False
        if self._const_int_value(e.left) is not None or self._const_int_value(e.right) is not None:
            return False
        left_type = self._expr_type(e.left)
        right_type = self._expr_type(e.right)
        return (
            isinstance(left_type, IntType)
            and isinstance(right_type, IntType)
            and left_type.nbytes == 1
            and right_type.nbytes == 1
        )

    def _volatile_byte_bitwise_result_type_id(
        self,
        e: Expr,
        out: list[str],
    ) -> Optional[int]:
        t = self._expr_type(e)
        if isinstance(t, IntType) and t.nbytes == 1 and self._uses_synthetic_volatile_type(t):
            return self._value_type_id(t, out)
        if isinstance(e, BinaryOp) and e.op in ("&", "|", "^"):
            left_id = self._volatile_byte_bitwise_result_type_id(e.left, out)
            if left_id is not None:
                return left_id
            return self._volatile_byte_bitwise_result_type_id(e.right, out)
        return None

    def _lower_byte_bitwise_refs(
        self,
        left: Expr,
        right: Expr,
        result_type_id: int,
        out: list[str],
        temps: list,
    ) -> tuple[str, str]:
        if isinstance(left, UnaryOp) and left.op == "~":
            return (
                self._lower_byte_bitwise_unary_not_ref(left, result_type_id, out, temps),
                self._lower_expr(right, out, temps).value,
            )
        if isinstance(right, UnaryOp) and right.op == "~":
            return (
                self._lower_byte_bitwise_unary_not_ref(right, result_type_id, out, temps),
                self._lower_expr(left, out, temps).value,
            )
        return (self._lower_byte_operand(left, out, temps),
                self._lower_byte_operand(right, out, temps))

    def _lower_byte_operand(self, e: Expr, out: list[str], temps: list) -> str:
        if (isinstance(e, Cast) and isinstance(e.target_type, IntType)
                and e.target_type.nbytes == 1
                and not _genv("V2_NO_CAST_OCTET_BITWISE")):
            it = self._expr_type(e.operand)
            if not (isinstance(it, IntType) and it.nbytes == 1) \
                    and self._const_int_value(e.operand) is None:
                tid = self._alloc(out, self.w.base_type_id(e.target_type))
                v = self._lower_expr(e.operand, out, temps).value
                out.append(f"=,T{tid},{v},T{tid}\n")
                return f"T{tid}"
        return self._lower_expr(e, out, temps).value

    def _lower_byte_bitwise_unary_not_ref(
        self,
        e: UnaryOp,
        result_type_id: int,
        out: list[str],
        temps: list,
    ) -> str:
        operand_type = self._expr_type(e.operand)
        if isinstance(operand_type, IntType) and operand_type.nbytes < 2:
            promoted_id = TYPE_INT
        elif isinstance(operand_type, IntType) and operand_type.nbytes == 2:
            promoted_id = TYPE_INT if operand_type.signed else TYPE_UINT
        elif isinstance(operand_type, IntType) and operand_type.nbytes == 4:
            promoted_id = TYPE_U32 if not operand_type.signed else TYPE_S32
        else:
            promoted_id = TYPE_INT
        narrow_tid = self._alloc(out, result_type_id)
        unary_tid = self._alloc(out, promoted_id)
        operand = self._lower_expr(e.operand, out, temps)
        op_id = (
            self.w.base_type_id(operand_type)
            if isinstance(operand_type, IntType)
            else (self.w.type_id(operand_type) if operand_type else None)
        )
        if op_id != promoted_id and not isinstance(e.operand, IntLiteral):
            load_tid = self._alloc(out, promoted_id)
            out.append(f"=,T{load_tid},{operand.value},T{load_tid}\n")
            out.append(f"~,T{load_tid},,T{unary_tid}\n")
        else:
            out.append(f"~,{operand.value},,T{unary_tid}\n")
        out.append(f"=,T{narrow_tid},T{unary_tid},T{narrow_tid}\n")
        return f"T{narrow_tid}"

    def _volatile_byte_store_rhs_type_id(
        self,
        e: Expr,
        out: list[str],
    ) -> Optional[int]:
        if isinstance(e, Cast) and isinstance(e.target_type, IntType) and e.target_type.nbytes == 1:
            return self.w.base_type_id(e.target_type)
        if isinstance(e, BinaryOp) and e.op in ("&", "|", "^"):
            vol_id = self._volatile_byte_bitwise_result_type_id(e, out)
            if vol_id is not None:
                return vol_id
            left_type = self._expr_type(e.left)
            right_type = self._expr_type(e.right)
            left_ok = isinstance(left_type, IntType) and left_type.nbytes == 1
            right_ok = isinstance(right_type, IntType) and right_type.nbytes == 1
            if left_ok or right_ok or self._const_int_value(e.left) is not None or self._const_int_value(e.right) is not None:
                return TYPE_U8
        return None

    def _lower_expr_into_preallocated_temp(
        self,
        e: Expr,
        tid: int,
        out: list[str],
        temps: list,
    ) -> str:
        if isinstance(e, Cast):
            if isinstance(e.operand, IntLiteral) and isinstance(e.target_type, PtrType):
                operand = self._lower_int_lit(e.operand, force_prefix="#LU")
                out.append(f"=,T{tid},{operand.value},T{tid}\n")
                return f"T{tid}"
            operand_type = self._expr_type(e.operand)
            if (
                isinstance(e.target_type, IntType)
                and isinstance(operand_type, IntType)
                and operand_type.nbytes == e.target_type.nbytes
                and operand_type.signed == e.target_type.signed
            ):
                return self._lower_expr_into_preallocated_temp(e.operand, tid, out, temps)
            if isinstance(e.target_type, IntType):
                inner = self._lower_expr(e.operand, out, temps)
                out.append(f"=,T{tid},{inner.value},T{tid}\n")
                return f"T{tid}"
        if isinstance(e, BinaryOp) and e.op in ("&", "|", "^"):
            cast_left = isinstance(e.left, Cast) and isinstance(e.left.target_type, IntType) and e.left.target_type.nbytes == 1
            cast_right = isinstance(e.right, Cast) and isinstance(e.right.target_type, IntType) and e.right.target_type.nbytes == 1
            if e.op == "|" and (cast_left or cast_right):
                cast_expr = e.left if cast_left else e.right
                other_expr = e.right if cast_left else e.left
                other_tid: Optional[int] = None
                other_ref: str
                if isinstance(other_expr, BinaryOp) and other_expr.op in ("&", "|", "^"):
                    other_type_id = self._volatile_byte_bitwise_result_type_id(other_expr, out)
                    if other_type_id is None:
                        other_type_id = TYPE_U8
                    other_tid = self._alloc(out, other_type_id)
                cast_tid = self._alloc(out, TYPE_U8)
                self._lower_expr_into_preallocated_temp(cast_expr, cast_tid, out, temps)
                if other_tid is not None:
                    self._lower_expr_into_preallocated_temp(other_expr, other_tid, out, temps)
                    other_ref = f"T{other_tid}"
                    out.append(f"{_BINOP_MAP.get(e.op, e.op)},{other_ref},T{cast_tid},T{tid}\n")
                else:
                    other_ref = self._lower_expr(other_expr, out, temps).value
                    out.append(f"{_BINOP_MAP.get(e.op, e.op)},T{cast_tid},{other_ref},T{tid}\n")
                return f"T{tid}"
            left_const = self._const_int_value(e.left)
            right_const = self._const_int_value(e.right)
            if left_const is None and right_const is None \
                    and self._expr_has_call(e.left) and self._expr_has_call(e.right) \
                    and not _genv("V2_NO_PREALLOUE_LOGIQUE_ORDRE") \
                    and not self._gauche_dabord_appels(e):
                right_ref = self._lower_expr(e.right, out, temps).value
                left_ref = self._lower_expr(e.left, out, temps).value
                out.append(f"{_BINOP_MAP.get(e.op, e.op)},{left_ref},{right_ref},T{tid}\n")
                return f"T{tid}"
            left_ref = f"#{left_const}" if left_const is not None else self._lower_expr(e.left, out, temps).value
            right_ref = f"#{right_const}" if right_const is not None else self._lower_expr(e.right, out, temps).value
            out.append(f"{_BINOP_MAP.get(e.op, e.op)},{left_ref},{right_ref},T{tid}\n")
            return f"T{tid}"
        if isinstance(e, BinaryOp) and e.op in ("+", "*"):
            promoted_type_id = self._binop_promoted_type_id(e.left, e.right, e.op)
            left_const = self._const_int_value(e.left)
            right_const = self._const_int_value(e.right)
            lit_prefix = self._literal_prefix_for_type_id(promoted_type_id)
            left_tid: Optional[int] = None
            right_tid: Optional[int] = None
            if left_const is None:
                left_tid = self._alloc(out, promoted_type_id)
            if right_const is None:
                right_tid = self._alloc(out, promoted_type_id)
            if left_tid is not None and right_tid is not None \
                    and self._expr_has_call(e.left) and not self._expr_has_call(e.right) \
                    and not _genv("V2_NO_PREALLOUE_APPEL_GAUCHE"):
                for _x, _t in ((e.left, left_tid), (e.right, right_tid)):
                    if (self._is_simple_value_expr(_x)
                            or self._is_widening_cast_operand(_x, promoted_type_id)):
                        _v = self._lower_expr(_x, out, temps)
                        out.append(f"=,T{_t},{_v.value},T{_t}\n")
                    else:
                        self._lower_expr_into_preallocated_temp(_x, _t, out, temps)
                out.append(f"{_BINOP_MAP.get(e.op, e.op)},T{right_tid},T{left_tid},T{tid}\n")
                return f"T{tid}"
            if right_const is not None:
                right_ref = self._lower_const_int_value(right_const, lit_prefix, promoted_type_id).value
            else:
                if (self._is_simple_value_expr(e.right)
                        or self._is_widening_cast_operand(e.right, promoted_type_id)):
                    right_val = self._lower_expr(e.right, out, temps)
                    out.append(f"=,T{right_tid},{right_val.value},T{right_tid}\n")
                else:
                    self._lower_expr_into_preallocated_temp(e.right, right_tid, out, temps)
                right_ref = f"T{right_tid}"
            if left_const is not None:
                left_ref = self._lower_const_int_value(left_const, lit_prefix, promoted_type_id).value
            else:
                if (self._is_simple_value_expr(e.left)
                        or self._is_widening_cast_operand(e.left, promoted_type_id)):
                    left_val = self._lower_expr(e.left, out, temps)
                    out.append(f"=,T{left_tid},{left_val.value},T{left_tid}\n")
                else:
                    self._lower_expr_into_preallocated_temp(e.left, left_tid, out, temps)
                left_ref = f"T{left_tid}"
            out.append(f"{_BINOP_MAP.get(e.op, e.op)},{left_ref},{right_ref},T{tid}\n")
            return f"T{tid}"
        rhs = self._lower_expr(e, out, temps)
        out.append(f"=,T{tid},{rhs.value},T{tid}\n")
        return f"T{tid}"

    def _lower_binop_into_preallocated_temp_no_byte_quirk(
        self,
        e: BinaryOp,
        tid: int,
        out: list[str],
        temps: list,
    ) -> str:
        e = self._appel_droit_dabord(e, out, temps)
        op = _BINOP_MAP.get(e.op, e.op)
        left_type = self._expr_type(e.left)
        right_type = self._expr_type(e.right)
        if self._is_unsigned_int(left_type, 4) or self._is_unsigned_int(right_type, 4):
            promoted_type_id = TYPE_U32
        elif self._is_signed_int(left_type, 4) or self._is_signed_int(right_type, 4):
            promoted_type_id = TYPE_S32
        elif self._is_unsigned_int(left_type, 2) or self._is_unsigned_int(right_type, 2):
            promoted_type_id = TYPE_UINT
        else:
            promoted_type_id = TYPE_INT
        if e.op in ("<<", ">>") and isinstance(left_type, IntType) \
                and not _genv("V2_NO_DECALAGE_TYPE_GAUCHE"):
            if left_type.nbytes == 4:
                promoted_type_id = TYPE_S32 if left_type.signed else TYPE_U32
            elif left_type.nbytes == 2 and not left_type.signed:
                promoted_type_id = TYPE_UINT
            else:
                promoted_type_id = TYPE_INT
        if self._arith_coerce_on and e.op in ("*", "/", "%"):
            self._mark_coerced_int(e.left)
            self._mark_coerced_int(e.right)
        if (e.op in ("/", "%")
                and self._const_int_value(e.left) is None
                and self._const_int_value(e.right) is None):
            result_tid = self._alloc(out, promoted_type_id)
            num_tid = self._alloc(out, promoted_type_id)
            den_tid = self._alloc(out, promoted_type_id)
            if self._expr_has_call(e.left) and not self._expr_has_call(e.right) \
                    and not _genv("V2_NO_DIV_APPEL_NUM_DABORD"):
                self._emit_div_operand_in_place(e.left, num_tid, promoted_type_id, out, temps)
                self._emit_div_operand_in_place(e.right, den_tid, promoted_type_id, out, temps)
                out.append(f"{op},T{num_tid},T{den_tid},T{result_tid}\n")
                out.append(f"=,T{tid},T{result_tid},T{tid}\n")
                return f"T{tid}"
            self._emit_div_operand_in_place(e.right, den_tid, promoted_type_id, out, temps)
            self._emit_div_operand_in_place(e.left, num_tid, promoted_type_id, out, temps)
            out.append(f"{op},T{num_tid},T{den_tid},T{result_tid}\n")
            out.append(f"=,T{tid},T{result_tid},T{tid}\n")
            return f"T{tid}"
        is_shift = e.op in ("<<", ">>")
        result_tid = self._alloc(out, promoted_type_id)
        left_const = self._const_int_value(e.left)
        right_const = self._const_int_value(e.right)
        lit_prefix = self._literal_prefix_for_type_id(promoted_type_id)
        if (e.op in ("+", "-") and not is_shift
                and left_const is None and right_const is None
                and not (self._arith_coerce_on
                         and (id(e.left) in self._coerced_int
                              or id(e.right) in self._coerced_int))
                and self._is_simple_value_expr(e.left)
                and self._is_simple_value_expr(e.right)):
            left_tid = self._alloc(out, promoted_type_id)
            right_tid = self._alloc(out, promoted_type_id)
            rval = self._lower_expr(e.right, out, temps)
            out.append(f"=,T{right_tid},{rval.value},T{right_tid}\n")
            lval = self._lower_expr(e.left, out, temps)
            out.append(f"=,T{left_tid},{lval.value},T{left_tid}\n")
            out.append(f"{op},T{left_tid},T{right_tid},T{result_tid}\n")
            out.append(f"=,T{tid},T{result_tid},T{tid}\n")
            return f"T{tid}"
        if left_const is not None:
            left_ref = self._lower_const_int_value(left_const, lit_prefix, promoted_type_id).value
        elif self._arith_coerce_on and id(e.left) in self._coerced_int:
            left_ref = self._lower_expr(e.left, out, temps).value
        elif (e.op in ("/", "%")
              and isinstance(e.left, BinaryOp)
              and e.left.op in self._ARITH_TREE_OPS
              and promoted_type_id in (TYPE_INT, TYPE_UINT, TYPE_U32, TYPE_S32)):
            left_tid = self._alloc(out, promoted_type_id)
            self._lower_arith_operand_into(e.left, left_tid, promoted_type_id, out, temps)
            left_ref = f"T{left_tid}"
        else:
            left_val = self._lower_expr(e.left, out, temps)
            left_natural = (
                self.w.base_type_id(left_type)
                if isinstance(left_type, IntType)
                else (self.w.type_id(left_type) if left_type else None)
            )
            if is_shift and left_natural == promoted_type_id:
                left_ref = left_val.value
            else:
                left_tid = self._alloc(out, promoted_type_id)
                out.append(f"=,T{left_tid},{left_val.value},T{left_tid}\n")
                left_ref = f"T{left_tid}"
        if right_const is not None:
            right_prefix = "#" if is_shift else lit_prefix
            right_ref = self._lower_const_int_value(right_const, right_prefix, promoted_type_id).value
        elif self._arith_coerce_on and id(e.right) in self._coerced_int:
            right_ref = self._lower_expr(e.right, out, temps).value
        else:
            right_load_type = TYPE_INT if is_shift else promoted_type_id
            if isinstance(e.right, Cast):
                right_tid = self._alloc(out, right_load_type)
                right_val = self._lower_expr(e.right, out, temps)
                out.append(f"=,T{right_tid},{right_val.value},T{right_tid}\n")
            else:
                right_val = self._lower_expr(e.right, out, temps)
                right_tid = self._alloc(out, right_load_type)
                out.append(f"=,T{right_tid},{right_val.value},T{right_tid}\n")
            right_ref = f"T{right_tid}"
        if e.op in ("+", "*") and left_ref.startswith("#") and not right_ref.startswith("#"):
            left_ref, right_ref = right_ref, left_ref
        out.append(f"{op},{left_ref},{right_ref},T{result_tid}\n")
        out.append(f"=,T{tid},T{result_tid},T{tid}\n")
        return f"T{tid}"

    def _is_widening_cast_operand(self, e: Expr, promoted_type_id: int) -> bool:
        return (
            isinstance(e, Cast)
            and isinstance(e.target_type, IntType)
            and self.w.base_type_id(e.target_type) != promoted_type_id
        )

    def _emit_div_operand_in_place(
        self,
        operand: Expr,
        slot_tid: int,
        promoted_type_id: int,
        out: list[str],
        temps: list,
    ) -> None:
        otype = self._expr_type(operand)
        otid = (
            self.w.base_type_id(otype)
            if isinstance(otype, IntType)
            else (self.w.type_id(otype) if otype else None)
        )
        if otid == promoted_type_id:
            self._lower_expr_into_preallocated_temp(operand, slot_tid, out, temps)
        elif (isinstance(operand, BinaryOp)
              and operand.op in self._ARITH_TREE_OPS
              and promoted_type_id in (TYPE_INT, TYPE_UINT, TYPE_U32, TYPE_S32)):
            self._lower_arith_operand_into(operand, slot_tid, promoted_type_id, out, temps)
        else:
            oval = self._lower_expr(operand, out, temps)
            out.append(f"=,T{slot_tid},{oval.value},T{slot_tid}\n")

    def _cast_ptr_const_base(self, array: Expr) -> Optional[int]:
        if isinstance(array, Cast) and isinstance(array.target_type, PtrType):
            return self._const_int_value(array.operand)
        return None

    def _is_u16_cast_plus_const_index(self, index: Expr) -> bool:
        if not (isinstance(index, BinaryOp) and index.op == "+"):
            return False
        if self._const_int_value(index.right) is None:
            return False
        c = index.left
        return (isinstance(c, Cast) and isinstance(c.target_type, IntType)
                and c.target_type.nbytes == 2 and not c.target_type.signed
                and isinstance(c.operand, BinaryOp)
                and c.operand.op in self._ARITH_TREE_OPS
                and self._arith_chain_all_u16_leaves(c.operand))

    def _lower_u32_cast_index_chain(self, index: BinaryOp,
                                    out: list[str], temps: list) -> str:
        inner = index.left.operand
        const_val = self._const_int_value(index.right)
        t_u32 = self._alloc(out, TYPE_U32)
        t_plus = self._alloc(out, TYPE_UINT)
        t_widen = self._alloc(out, TYPE_UINT)
        t_cast = self._alloc(out, TYPE_U16)
        t_mul = self._alloc(out, TYPE_UINT)
        self._lower_arith_tree_into(inner, t_mul, TYPE_UINT, out, temps)
        out.append(f"=,T{t_cast},T{t_mul},T{t_cast}\n")
        out.append(f"=,T{t_widen},T{t_cast},T{t_widen}\n")
        out.append(f"+,T{t_widen},#U{const_val},T{t_plus}\n")
        out.append(f"=,T{t_u32},T{t_plus},T{t_u32}\n")
        return f"T{t_u32}"

    def _emit_pointer_index_addr(
        self,
        e: ArrayIndex,
        ptr_type: PtrType,
        addr_tid: int,
        out: list[str],
        temps: list,
    ) -> None:
        elem_type = ptr_type.target
        elem_size = self.w.sizeof_type(elem_type)
        if (elem_size == 1 and isinstance(elem_type, IntType)
                and self._is_u16_cast_plus_const_index(e.index)):
            offset_ref = self._lower_u32_cast_index_chain(e.index, out, temps)
            base_ref = self._lower_expr(e.array, out, temps).value
            out.append(f"+,{offset_ref},{base_ref},T{addr_tid}\n")
            return
        offset_type_id = self._index_offset_type_id(e.index, elem_size)
        offset_ref, const_bytes = self._lower_scaled_index_ref(
            e.index, elem_size, offset_type_id, out, temps
        )
        base_const = self._cast_ptr_const_base(e.array)
        if base_const is not None:
            base_ref = f"#LU{base_const}"
        else:
            base_ref = self._lower_expr(e.array, out, temps).value
        if const_bytes is not None:
            if base_const is not None:
                out.append(f"=,T{addr_tid},#LU{base_const + const_bytes},T{addr_tid}\n")
            else:
                out.append(f"+,{base_ref},#{const_bytes},T{addr_tid}\n")
            return
        out.append(f"+,{offset_ref},{base_ref},T{addr_tid}\n")

    def _lower_volatile_byte_ptr_index_assign(
        self,
        e: Assignment,
        out: list[str],
        temps: list,
    ) -> Optional["_ExprResult"]:
        if not self._is_volatile_byte_ptr_index_target(e.target):
            return None
        arr_type = self._expr_type(e.target.array)
        if not isinstance(arr_type, PtrType):
            return None
        sym_type = self._lvalue_type(e.target)
        tag_tid = self._alloc_assign_tag(e.target, sym_type, out)
        ptr_tid = self._alloc(out, self._value_type_id(arr_type, out))
        if e.op != "=" and isinstance(e.value, UnaryOp) and e.value.op == "~":
            lit_val = self._const_int_value(e.value.operand)
            if lit_val is not None:
                if isinstance(sym_type, IntType) and sym_type.nbytes == 1:
                    rhs_ref = f"#{(~lit_val) & 0xFF}"
                elif isinstance(sym_type, IntType) and sym_type.nbytes == 4:
                    prefix = "#LU" if not sym_type.signed else "#L"
                    rhs_ref = f"{prefix}{(~lit_val) & 0xFFFFFFFF}"
                else:
                    rhs_ref = f"#U{(~lit_val) & 0xFFFF}"
                self._emit_pointer_index_addr(e.target, arr_type, ptr_tid, out, temps)
                out.append(f"{e.op},*T{ptr_tid},{rhs_ref},T{tag_tid}\n")
                return _ExprResult(value=f"*T{ptr_tid}", type_tag=f"T{tag_tid}")
        rhs_pre_type_id = self._volatile_byte_store_rhs_type_id(e.value, out) if e.op == "=" else None
        delay_target_addr = (
            e.op == "="
            and isinstance(e.value, BinaryOp)
            and e.value.op == "|"
            and (
                (
                    isinstance(e.value.left, BinaryOp)
                    and e.value.left.op in ("&", "|", "^")
                    and isinstance(e.value.right, Cast)
                    and isinstance(e.value.right.target_type, IntType)
                    and e.value.right.target_type.nbytes == 1
                )
                or
                (
                    isinstance(e.value.right, BinaryOp)
                    and e.value.right.op in ("&", "|", "^")
                    and isinstance(e.value.left, Cast)
                    and isinstance(e.value.left.target_type, IntType)
                    and e.value.left.target_type.nbytes == 1
                )
            )
        )
        rhs_ref: str
        if rhs_pre_type_id is not None:
            rhs_tid = self._alloc(out, rhs_pre_type_id)
        else:
            rhs_tid = None
        if not delay_target_addr:
            self._emit_pointer_index_addr(e.target, arr_type, ptr_tid, out, temps)
        if rhs_tid is not None:
            rhs_ref = self._lower_expr_into_preallocated_temp(e.value, rhs_tid, out, temps)
        elif isinstance(e.value, IntLiteral):
            rhs_ref = self._lower_int_lit(e.value, force_prefix=self._literal_prefix_for(sym_type)).value
        else:
            rhs_ref = self._lower_expr(e.value, out, temps).value
        if delay_target_addr:
            self._emit_pointer_index_addr(e.target, arr_type, ptr_tid, out, temps)
        op = e.op
        if op == "=":
            out.append(f"=,*T{ptr_tid},{rhs_ref},T{tag_tid}\n")
        else:
            out.append(f"{op},*T{ptr_tid},{rhs_ref},T{tag_tid}\n")
        return _ExprResult(value=f"*T{ptr_tid}", type_tag=f"T{tag_tid}")

    def _is_array_param(self, e: Expr) -> bool:
        if not isinstance(e, Identifier) or e.name not in self._params:
            return False
        sym = getattr(e, "_sym", None) or self.symtab.lookup(e.name)
        return sym is not None and isinstance(sym.type, ArrayType)

    def _is_function_name(self, e: Expr) -> bool:
        if not isinstance(e, Identifier):
            return False
        sym = getattr(e, "_sym", None) or self.symtab.lookup(e.name)
        if sym is not None and isinstance(sym.type, FunctionType) \
                and getattr(sym.type, "_est_pointeur", False) \
                and not _genv("V2_NO_FONCTION_PAS_VARIABLE"):
            return False
        return sym is not None and isinstance(sym.type, FunctionType)

    @staticmethod
    def _is_deref_postinc(x: Expr) -> bool:
        return (isinstance(x, UnaryOp) and x.op == "*"
                and isinstance(x.operand, UnaryOp) and x.operand.op in ("++", "--")
                and getattr(x.operand, "postfix", False)
                and isinstance(x.operand.operand, Identifier))

    def _lower_deref_postinc_copy(self, e: Assignment, out: list[str],
                                  temps: list) -> "_ExprResult":
        dst_inc: UnaryOp = e.target.operand
        src_inc: UnaryOp = e.value.operand
        tag_id = self._alloc_assign_tag(e.target, self._lvalue_type(e.target), out)
        dst_ptr_type = self._expr_type(dst_inc.operand)
        src_ptr_type = self._expr_type(src_inc.operand)
        dst_old = self._alloc(out, self.w.type_id(dst_ptr_type) if dst_ptr_type else TYPE_UINT)
        src_old = self._alloc(out, self.w.type_id(src_ptr_type) if src_ptr_type else TYPE_UINT)
        self._emit_ptr_postinc_into(dst_inc, dst_old, dst_ptr_type, out)
        self._emit_ptr_postinc_into(src_inc, src_old, src_ptr_type, out)
        out.append(f"=,*T{dst_old},*T{src_old},T{tag_id}\n")
        return _ExprResult(value=f"*T{dst_old}", type_tag=f"T{tag_id}")

    def _emit_ptr_postinc_into(self, inc: UnaryOp, old_tid: int,
                               ptr_type: Optional[Type], out: list[str]) -> None:
        sym = getattr(inc.operand, "_sym", None) or self.symtab.lookup(inc.operand.name)
        ref = self._symbol_ref(sym)
        out.append(f"=,T{old_tid},{ref},T{old_tid}\n")
        ptr_id = self.w.type_id(ptr_type) if ptr_type else TYPE_UINT
        diff_tid = self._alloc(out, ptr_id)
        op = "+=" if inc.op == "++" else "-="
        elem_size = 1
        if isinstance(ptr_type, PtrType) and ptr_type.target is not None:
            elem_size = self.w.sizeof_type(ptr_type.target) or 1
        prefix = "#LU" if ptr_type and self.w.sizeof_type(ptr_type) == 4 else "#U"
        out.append(f"{op},{ref},{prefix}{elem_size},T{diff_tid}\n")

    def _lower_volatile_wide_ptr_index_store(
        self, e: Assignment, ptr_type: PtrType, out: list[str], temps: list
    ) -> "_ExprResult":
        target: ArrayIndex = e.target
        elem_type = ptr_type.target
        vol_id = self._synthetic_type_id(elem_type, out)
        ptr_id = self._value_type_id(ptr_type, out)
        tag_id = self._alloc(out, vol_id)
        addr_tid = self._alloc(out, ptr_id)
        val = e.value
        if (isinstance(val, Cast) and isinstance(val.target_type, IntType)
                and val.target_type.nbytes == 2 and not val.target_type.signed):
            cast_tid = self._alloc(out, TYPE_U16)
            inner = self._lower_expr(val.operand, out, temps)
            out.append(f"=,T{cast_tid},{inner.value},T{cast_tid}\n")
            val_ref = f"T{cast_tid}"
        else:
            val_ref = self._lower_expr(val, out, temps).value
        self._lower_pointer_index_ref(target, ptr_type, out, temps, addr_tid=addr_tid)
        out.append(f"=,*T{addr_tid},{val_ref},T{tag_id}\n")
        return _ExprResult(value=f"*T{addr_tid}", type_tag=f"T{tag_id}")

    def _lower_assign(self, e: Assignment, out: list[str], temps: list) -> "_ExprResult":
        if e.op == "=" and isinstance(e.value, Call) and isinstance(e.value.func, Identifier) \
                and self._agregat_param_cache(self._expr_type(e.value)) \
                and not _genv("V2_NO_AGREGAT_DEST_DIRECTE"):
            self._agg_dest_pour = (id(e.value), e.target)
            try:
                return self._lower_expr(e.value, out, temps)
            finally:
                self._agg_dest_pour = None
        special = self._lower_synthetic_ptr_const_assign(e, out, temps)
        if special is not None:
            return special
        if e.op == "|=" and self._is_shl_or_assign(e):
            return self._lower_shl_or_assign(e, out, temps)
        if e.op == "=" and self._is_volatile_rmw_or(e):
            return self._lower_volatile_rmw_or(e, out, temps)
        if e.op == "=" and self._is_var_mask_rmw_or(e):
            return self._lower_var_mask_rmw_or(e, out, temps)
        if (e.op == "=" and isinstance(e.target, UnaryOp) and e.target.op == "*"
                and self._expr_has_call(e.value)
                and not self._expr_has_call(e.target)
                and not _genv("V2_NO_DEREF_VALEUR_APPEL_DABORD")):
            tgt_type = self._lvalue_type(e.target) or self._expr_type(e.target)
            if tgt_type is not None:
                tag_id = self._alloc_assign_tag(e.target, tgt_type, out)
                if not _genv("V2_NO_PTR_RESERVE_AVANT"):
                    _tmp: list[str] = []
                    target_ref = self._lvalue_ref(e.target, _tmp, temps)
                    out.extend(l for l in _tmp if l.startswith("\t"))
                    val = self._lower_expr(e.value, out, temps)
                    out.extend(l for l in _tmp if not l.startswith("\t"))
                else:
                    val = self._lower_expr(e.value, out, temps)
                    target_ref = self._lvalue_ref(e.target, out, temps)
                out.append(f"=,{target_ref},{val.value},T{tag_id}\n")
                return _ExprResult(value=target_ref, type_tag=f"T{tag_id}")
        if (e.op == "=" and isinstance(e.target, UnaryOp) and e.target.op == "*"
                and self._is_bitpack_chain(e.value)):
            tp = self._expr_type(e.target.operand)
            if isinstance(tp, PtrType) and isinstance(tp.target, IntType):
                return self._lower_bitpack_store(e, tp, out, temps)
        if (e.op == "=" and isinstance(e.target, UnaryOp) and e.target.op == "*"
                and isinstance(e.value, Cast)
                and isinstance(e.value.target_type, IntType)
                and self._is_bitpack_chain(e.value.operand)):
            tp = self._expr_type(e.target.operand)
            if isinstance(tp, PtrType) and isinstance(tp.target, IntType):
                return self._lower_cast_bitpack_store(e, tp, out, temps)
        if (e.op == "=" and isinstance(e.target, ArrayIndex)
                and isinstance(e.value, Cast)
                and isinstance(e.value.target_type, IntType)
                and e.value.target_type.nbytes == 2
                and not e.value.target_type.signed
                and isinstance(e.value.operand, BinaryOp)
                and not self._is_bitpack_chain(e.value.operand)):
            _at = self._expr_type(e.target.array)
            if (isinstance(_at, PtrType) and isinstance(_at.target, IntType)
                    and _at.target.nbytes == 2
                    and "volatile" in getattr(_at.target, "qualifiers", frozenset())
                    and self._should_use_synthetic_volatile_type(_at.target)):
                return self._lower_volatile_wide_ptr_index_store(e, _at, out, temps)
        if (e.op == "=" and isinstance(e.target, ArrayIndex)
                and self._is_bitpack_chain(e.value)):
            tgt_ptr_type = self._expr_type(e.target.array)
            if (isinstance(tgt_ptr_type, PtrType)
                    and isinstance(tgt_ptr_type.target, IntType)):
                sym_type = self._lvalue_type(e.target)
                tag_id = self._alloc_assign_tag(e.target, sym_type, out)
                addr_tid = self._alloc(out, self._value_type_id(tgt_ptr_type, out))
                val_tid = self._alloc(out, TYPE_UINT)
                self._lower_pointer_index_ref(
                    e.target, tgt_ptr_type, out, temps, addr_tid=addr_tid
                )
                self._lower_bitpack_into(e.value, val_tid, out, temps)
                out.append(f"=,*T{addr_tid},T{val_tid},T{tag_id}\n")
                return _ExprResult(value=f"*T{addr_tid}", type_tag=f"T{tag_id}")
        if (e.op == "=" and isinstance(e.target, ArrayIndex)
                and isinstance(e.value, Call)):
            tgt_ptr_type = self._expr_type(e.target.array)
            if isinstance(tgt_ptr_type, PtrType):
                sym_type = self._lvalue_type(e.target)
                tag_id = self._alloc_assign_tag(e.target, sym_type, out)
                addr_tid = self._alloc(out, self._value_type_id(tgt_ptr_type, out))
                rhs = self._lower_expr(e.value, out, temps)
                self._lower_pointer_index_ref(
                    e.target, tgt_ptr_type, out, temps, addr_tid=addr_tid
                )
                out.append(f"=,*T{addr_tid},{rhs.value},T{tag_id}\n")
                return _ExprResult(value=f"*T{addr_tid}", type_tag=f"T{tag_id}")
        if e.op == "=" and isinstance(e.target, ArrayIndex) and isinstance(e.value, ArrayIndex):
            target_arr_type = self._expr_type(e.target.array)
            value_arr_type = self._expr_type(e.value.array)
            sym_type = self._lvalue_type(e.target)
            if (
                isinstance(target_arr_type, ArrayType)
                and isinstance(value_arr_type, ArrayType)
                and sym_type is not None
            ):
                tag_id = self._alloc_assign_tag(e.target, sym_type, out)
                dst_tid = self._alloc(out, self._array_elem_ptr_type_id(target_arr_type.element))
                src_tid = self._alloc(out, self._array_elem_ptr_type_id(value_arr_type.element))
                if (isinstance(e.target.array, MemberAccess)
                        and isinstance(e.value.array, MemberAccess)
                        and self._struct_of_member(e.target.array) is not None
                        and self._struct_of_member(e.value.array) is not None):
                    self._lower_member_array_index_ref(
                        e.target, target_arr_type, out, temps,
                        preassigned_addr_tid=dst_tid)
                    self._lower_member_array_index_ref(
                        e.value, value_arr_type, out, temps,
                        preassigned_addr_tid=src_tid)
                else:
                    self._emit_array_element_addr(e.target, target_arr_type, dst_tid, out, temps)
                    self._emit_array_element_addr(e.value, value_arr_type, src_tid, out, temps)
                out.append(f"=,*T{dst_tid},*T{src_tid},T{tag_id}\n")
                return _ExprResult(value=f"*T{dst_tid}", type_tag=f"T{tag_id}")
            if (
                isinstance(target_arr_type, ArrayType)
                and isinstance(value_arr_type, PtrType)
                and isinstance(e.target.array, MemberAccess)
                and self._struct_of_member(e.target.array) is not None
                and sym_type is not None
                and self.w.sizeof_type(value_arr_type.target) in (1, 2)
            ):
                tag_id = self._alloc_assign_tag(e.target, sym_type, out)
                dst_tid = self._alloc(out, self._array_elem_ptr_type_id(target_arr_type.element))
                src_tid = self._alloc(out, self._value_type_id(value_arr_type, out))
                self._lower_member_array_index_ref(
                    e.target, target_arr_type, out, temps, preassigned_addr_tid=dst_tid)
                self._emit_pointer_index_addr(e.value, value_arr_type, src_tid, out, temps)
                out.append(f"=,*T{dst_tid},*T{src_tid},T{tag_id}\n")
                return _ExprResult(value=f"*T{dst_tid}", type_tag=f"T{tag_id}")
            if (
                isinstance(target_arr_type, PtrType)
                and isinstance(value_arr_type, PtrType)
                and sym_type is not None
                and self.w.sizeof_type(target_arr_type.target) in (1, 2)
                and self.w.sizeof_type(value_arr_type.target) in (1, 2)
            ):
                tag_id = self._alloc_assign_tag(e.target, sym_type, out)
                dst_tid = self._alloc(out, self._value_type_id(target_arr_type, out))
                src_tid = self._alloc(out, self._value_type_id(value_arr_type, out))
                self._emit_pointer_index_addr(e.target, target_arr_type, dst_tid, out, temps)
                self._emit_pointer_index_addr(e.value, value_arr_type, src_tid, out, temps)
                out.append(f"=,*T{dst_tid},*T{src_tid},T{tag_id}\n")
                return _ExprResult(value=f"*T{dst_tid}", type_tag=f"T{tag_id}")
        if (
            e.op == "="
            and isinstance(e.target, ArrayIndex)
            and isinstance(e.value, Cast)
            and not (isinstance(self._expr_type(e.value), IntType)
                     and self._const_int_value(e.value) is not None
                     and not _genv("V2_NO_CAST_CONSTANT_TABLEAU"))
        ):
            arr_type = self._expr_type(e.target.array)
            sym_type = self._lvalue_type(e.target)
            if isinstance(arr_type, ArrayType) and sym_type is not None:
                tag_id = self._alloc_assign_tag(e.target, sym_type, out)
                addr_tid = self._alloc(out, self._array_elem_ptr_type_id(arr_type.element))
                if (isinstance(e.value.operand, IntLiteral)
                        and isinstance(e.value.target_type, PtrType)):
                    self._emit_array_element_addr(e.target, arr_type, addr_tid, out, temps)
                    imm = self._lower_int_lit(e.value.operand, force_prefix="#LU")
                    out.append(f"=,*T{addr_tid},{imm.value},T{tag_id}\n")
                    return _ExprResult(value=f"*T{addr_tid}", type_tag=f"T{tag_id}")
                rhs_tid = self._alloc(out, self.w.base_type_id(e.value.target_type))
                _pv = self._poids_su(e.value)
                if _pv is None and not _genv("V2_NO_VALEUR_APPEL_DABORD"):
                    _pv = self._poids_cmp(e.value)
                elif _pv is not None and self._expr_has_call(e.value) \
                        and not _genv("V2_NO_VALEUR_APPEL_COND"):
                    _pv = max(_pv, 1000)
                _pi, _t = 0, e.target
                while isinstance(_t, ArrayIndex) and _pi is not None:
                    _w = self._poids_su(_t.index)
                    if _w is None and not _genv("V2_NO_VALEUR_APPEL_DABORD"):
                        _w = self._poids_cmp(_t.index)
                    _pi = None if _w is None else (
                        _pi + 1 if _pi == _w and _w else max(_pi, _w))
                    _t = _t.array
                _valeur_dabord = (
                    _pv is not None and _pi is not None
                    and isinstance(_t, Identifier)
                    and _pv > max(1, _pi)
                    and not _genv("V2_NO_CAST_ORDRE_SU"))
                if not _valeur_dabord and isinstance(_t, Identifier) \
                        and self._expr_has_call(e.value) \
                        and not self._expr_has_call(e.target) \
                        and not _genv("V2_NO_VALEUR_APPEL_PRIME"):
                    _valeur_dabord = True
                if not _valeur_dabord:
                    self._emit_array_element_addr(e.target, arr_type, addr_tid, out, temps)
                if (isinstance(e.value.target_type, IntType)
                        and e.value.target_type.nbytes == 1
                        and isinstance(e.value.operand, BinaryOp)
                        and e.value.operand.op in ("+", "-", "*", "/", "%", "<<", ">>")):
                    self._lower_binop_into_preallocated_temp_no_byte_quirk(
                        e.value.operand, rhs_tid, out, temps)
                else:
                    self._lower_expr_into_preallocated_temp(e.value, rhs_tid, out, temps)
                if _valeur_dabord:
                    self._emit_array_element_addr(e.target, arr_type, addr_tid, out, temps)
                out.append(f"=,*T{addr_tid},T{rhs_tid},T{tag_id}\n")
                return _ExprResult(value=f"*T{addr_tid}", type_tag=f"T{tag_id}")
        if (e.op == "=" and isinstance(e.target, ArrayIndex)
                and isinstance(e.target.array, MemberAccess)
                and isinstance(e.value, Call)):
            m_arr_type = self._expr_type(e.target.array)
            m_sym_type = self._lvalue_type(e.target)
            if isinstance(m_arr_type, ArrayType) and m_sym_type is not None:
                tag_id = self._alloc_assign_tag(e.target, m_sym_type, out)
                dst_tid = self._alloc(out, self._array_elem_ptr_type_id(m_arr_type.element))
                result = self._lower_expr(e.value, out, temps)
                self._lower_member_array_index_ref(
                    e.target, m_arr_type, out, temps, preassigned_addr_tid=dst_tid)
                out.append(f"=,*T{dst_tid},{result.value},T{tag_id}\n")
                return _ExprResult(value=f"*T{dst_tid}", type_tag=f"T{tag_id}")
        if (e.op == "=" and isinstance(e.target, UnaryOp) and e.target.op == "*"
                and self._is_function_name(e.value)):
            sym_type = self._lvalue_type(e.target)
            tag_id = self._alloc_assign_tag(e.target, sym_type, out)
            mark = len(out)
            target_ref = self._lvalue_ref(e.target, out, temps)
            fn_type = self._expr_type(e.value)
            emitted = out[mark:]
            ops = [ln for ln in emitted if not ln.startswith("\t")]
            if len(ops) == 1 and emitted and emitted[-1] == ops[0]:
                del out[mark:]
                out.extend(ln for ln in emitted if ln.startswith("\t"))
                addr_tid = self._alloc(out, self.w.type_id(PtrType(target=fn_type)))
                out.append(ops[0])
            else:
                addr_tid = self._alloc(out, self.w.type_id(PtrType(target=fn_type)))
            out.append(f"ADDR,@_{e.value.name},,T{addr_tid}\n")
            out.append(f"=,{target_ref},T{addr_tid},T{tag_id}\n")
            return _ExprResult(value=target_ref, type_tag=f"T{tag_id}")
        if (e.op == "=" and self._is_deref_postinc(e.target)
                and self._is_deref_postinc(e.value)):
            return self._lower_deref_postinc_copy(e, out, temps)
        if (e.op == "=" and isinstance(e.target, (MemberAccess, ArrayIndex))
                and self._expr_has_call(e.value)):
            tgt_type = self._lvalue_type(e.target) or self._expr_type(e.target)
            infos = None
            if isinstance(e.target, MemberAccess):
                _st = self._struct_of_member(e.target)
                infos = (self._find_struct_field(_st, e.target.field)
                         if _st is not None and _st.fields else None)
            if tgt_type is not None and (infos is not None
                                         or isinstance(e.target, ArrayIndex)):
                tag_id = self._alloc_assign_tag(e.target, tgt_type, out)
                val = self._lower_expr(e.value, out, temps)
                if infos is not None:
                    field_decl, field_off = infos
                    wrap_id = self.w.get_field_ptr_wrapper(
                        self.w.type_id(field_decl.type))
                    if wrap_id is None:
                        wrap_id = self.w.type_id(PtrType(target=field_decl.type))
                    base_ref = self._obj_base_ref(e.target.obj, e.target.arrow,
                                                  out, temps)
                    wrap_tid = self._alloc(out, wrap_id)
                    out.append(f"+,{base_ref},#LU{field_off},T{wrap_tid}\n")
                    target_ref = f"*T{wrap_tid}"
                else:
                    target_ref = self._lvalue_ref(e.target, out, temps)
                out.append(f"=,{target_ref},{val.value},T{tag_id}\n")
                return _ExprResult(value=target_ref, type_tag=f"T{tag_id}")
        def _compose_meme_largeur():
            if e.op not in ("+=", "-=", "&=", "|=", "^=") \
                    or _genv("V2_NO_DEST_APPEL_DABORD_COMPOSE"):
                return False
            _tt = self._lvalue_type(e.target) or self._expr_type(e.target)
            _tv = self._expr_type(e.value)
            return isinstance(_tt, IntType) and isinstance(_tv, IntType) \
                and _tt.nbytes == _tv.nbytes
        def _a_branchement(x):
            if isinstance(x, Conditional) or (isinstance(x, BinaryOp) and x.op in ("&&", "||")):
                return True
            return any(_a_branchement(c) for c in getattr(x, "__dict__", {}).values()
                       if isinstance(c, Expr))
        _val_appel_ok = not self._expr_has_call(e.value) or (
            e.op != "=" and not _genv("V2_NO_DEST_APPEL_DABORD_DEUX")
            and not _a_branchement(e.value))
        if ((e.op == "=" or _compose_meme_largeur())
                and isinstance(e.target, (UnaryOp, ArrayIndex))
                and (not isinstance(e.target, UnaryOp) or e.target.op == "*")
                and self._expr_has_call(e.target)
                and _val_appel_ok
                and not _genv("V2_NO_DEST_APPEL_DABORD")):
            tgt_type = self._lvalue_type(e.target) or self._expr_type(e.target)
            if tgt_type is not None:
                tag_id = self._alloc_assign_tag(e.target, tgt_type, out)
                target_ref = self._lvalue_ref(e.target, out, temps)
                val = self._lower_expr(e.value, out, temps)
                out.append(f"{e.op},{target_ref},{val.value},T{tag_id}\n")
                return _ExprResult(value=target_ref, type_tag=f"T{tag_id}")
        if isinstance(e.target, MemberAccess):
            if e.op in ("+=", "-="):
                res = self._lower_ptr_compound_add(e, out, temps)
                if res is not None:
                    return res
            res = self._lower_member_assign(e, out, temps)
            if res is not None:
                return res
        special = self._lower_synthetic_cast_store(e, out, temps)
        if special is not None:
            return special
        special = self._lower_volatile_scalar_lvalue_store(e, out, temps)
        if special is not None:
            return special
        special = self._lower_volatile_byte_ptr_index_assign(e, out, temps)
        if special is not None:
            return special
        ptr_compound = self._lower_ptr_compound_add(e, out, temps)
        if ptr_compound is not None:
            return ptr_compound
        if (e.op == "=" and isinstance(e.target, Identifier)
                and isinstance(self._lvalue_type(e.target), PtrType)
                and isinstance(e.value, BinaryOp)):
            _pv = self._ptr_const_value(e.value)
            if _pv is not None:
                _tag = self._alloc(
                    out, self.w.type_id(self._lvalue_type(e.target)))
                _ref = self._lvalue_ref(e.target, out, temps)
                out.append(f"=,{_ref},#LU{_pv},T{_tag}\n")
                return _ExprResult(value=_ref, type_tag=f"T{_tag}")
        preassigned_type_tag: Optional[str] = None
        preassigned_target_ref: Optional[str] = None
        if (isinstance(e.target, Identifier)
                and (
                    (e.op == "=" and not isinstance(e.value, IntLiteral))
                    or (
                        e.op != "="
                        and (
                            isinstance(e.value, BinaryOp)
                            or (isinstance(e.value, UnaryOp) and e.value.op == "*")
                            or (isinstance(e.value, (UnaryOp, Cast))
                                and self._const_int_value(e.value) is None
                                and not _genv("V2_NO_ETIQUETTE_COMPOSE"))
                        )
                    )
                )):
            if (isinstance(e.value, UnaryOp) and e.value.op == "*") or self._expr_has_synthetic_volatile_cast(e.value):
                self._predeclare_synthetic_volatile_types(e.value, out)
            sym_type = self._lvalue_type(e.target)
            tag_id = self._alloc_assign_tag(e.target, sym_type, out)
            preassigned_type_tag = f"T{tag_id}"
        if self._is_volatile_byte_ptr_index_target(e.target):
            sym_type = self._lvalue_type(e.target)
            tag_id = self._alloc_assign_tag(e.target, sym_type, out)
            preassigned_type_tag = f"T{tag_id}"
            preassigned_target_ref = self._lvalue_ref(e.target, out, temps)
        if (e.op != "=" and isinstance(e.value, UnaryOp)
                and e.value.op == "~"):
            lit_val = self._const_int_value(e.value.operand)
            if lit_val is not None:
                lhs_type = self._lvalue_type(e.target)
                if isinstance(lhs_type, IntType) and lhs_type.nbytes == 1:
                    folded = (~lit_val) & 0xFF
                    rhs = _ExprResult(value=f"#{folded}", type_tag="T1")
                elif isinstance(lhs_type, IntType) and lhs_type.nbytes == 4:
                    folded = (~lit_val) & 0xFFFFFFFF
                    prefix = "#LU" if not lhs_type.signed else "#L"
                    rhs = _ExprResult(value=f"{prefix}{folded}", type_tag="T1")
                else:
                    folded = (~lit_val) & 0xFFFF
                    rhs = _ExprResult(value=f"#U{folded}", type_tag="T1")
                if preassigned_type_tag is not None:
                    tag = preassigned_type_tag
                    target_ref = preassigned_target_ref or self._lvalue_ref(e.target, out, temps)
                else:
                    tag_id = self._alloc_assign_tag(e.target, lhs_type, out)
                    tag = f"T{tag_id}"
                    target_ref = self._lvalue_ref(e.target, out, temps)
                out.append(f"{e.op},{target_ref},{rhs.value},{tag}\n")
                return _ExprResult(value=target_ref, type_tag=tag)

        if (e.op != "=" and isinstance(e.target, Identifier)
                and not isinstance(e.value, IntLiteral)
                and preassigned_type_tag is None):
            lhs_t = self._lvalue_type(e.target)
            val_t = self._expr_type(e.value)
            if (isinstance(lhs_t, IntType) and lhs_t.nbytes == 1
                    and isinstance(val_t, IntType) and val_t.nbytes >= 2):
                byte_id = TYPE_U8 if not lhs_t.signed else TYPE_S8
                tag_id = self._alloc(out, byte_id)
                nar_id = self._alloc(out, byte_id)
                val = self._lower_expr(e.value, out, temps)
                out.append(f"=,T{nar_id},{val.value},T{nar_id}\n")
                target_ref = self._lvalue_ref(e.target, out, temps)
                out.append(f"{e.op},{target_ref},T{nar_id},T{tag_id}\n")
                return _ExprResult(value=target_ref, type_tag=f"T{tag_id}")

        if isinstance(e.value, IntLiteral):
            if e.op in ("<<=", ">>="):
                rhs = self._lower_int_lit(e.value, force_prefix="#")
            else:
                lhs_type = self._lvalue_type(e.target)
                if isinstance(lhs_type, IntType) and not lhs_type.signed:
                    if lhs_type.nbytes == 4:
                        rhs = self._lower_int_lit(e.value, force_prefix="#LU")
                    elif lhs_type.nbytes == 2:
                        rhs = self._lower_int_lit(e.value, force_prefix="#U")
                    else:
                        rhs = self._lower_int_lit(e.value, force_prefix="#")
                else:
                    rhs = self._lower_expr(e.value, out, temps)
        else:
            lhs_type = self._lvalue_type(e.target)
            if (e.op == "=" and isinstance(e.value, BinaryOp)
                    and e.value.op in ("+", "-", "*", "/", "%", "<<", ">>")
                    and isinstance(lhs_type, IntType) and lhs_type.nbytes >= 2
                    and not self._is_byte_expressible(e.value)
                    and not self._octet_survit_xo(e.value)
                    and self._binop_promoted_type_id(
                        e.value.left, e.value.right, e.value.op) in (2, 3)):
                rhs = self._lower_binop(e.value, out, temps,
                                        force_promoted_type_id=TYPE_INT)
            elif (e.op == "=" and isinstance(e.value, BinaryOp)
                    and e.value.op in ("+", "-")
                    and isinstance(lhs_type, IntType) and lhs_type.nbytes == 1
                    and self._is_byte_expressible(e.value)):
                byte_id = TYPE_U8 if not lhs_type.signed else TYPE_S8
                rhs = self._lower_binop(e.value, out, temps,
                                        force_promoted_type_id=byte_id)
            elif (e.op == "=" and isinstance(e.value, Conditional)
                    and isinstance(lhs_type, IntType) and lhs_type.nbytes in (1, 2)
                    and self._is_simple_int_lit_expr(e.value.then_val)
                    and self._is_simple_int_lit_expr(e.value.else_val)):
                if lhs_type.nbytes == 1:
                    self._ternary_target_type_id = (
                        TYPE_U8 if not lhs_type.signed else TYPE_S8)
                else:
                    self._ternary_target_type_id = self.w.base_type_id(lhs_type)
                try:
                    rhs = self._lower_expr(e.value, out, temps)
                finally:
                    self._ternary_target_type_id = None
            else:
                self._pending_direct_scalar_value = isinstance(e.value, BinaryOp)
                try:
                    rhs = self._lower_expr(e.value, out, temps)
                finally:
                    self._pending_direct_scalar_value = False
        if (isinstance(e.target, UnaryOp) and e.target.op == "*"
                and rhs.type_tag == "T1"):
            sym_type = self._lvalue_type(e.target)
            tag_id = self._alloc_assign_tag(e.target, sym_type, out)
            type_tag = f"T{tag_id}"
            target_ref = self._lvalue_ref(e.target, out, temps)
        elif preassigned_target_ref is not None:
            target_ref = preassigned_target_ref
            type_tag = preassigned_type_tag or rhs.type_tag
        elif isinstance(e.target, ArrayIndex) and rhs.type_tag == "T1":
            sym_type = self._lvalue_type(e.target)
            tag_id = self._alloc_assign_tag(e.target, sym_type, out)
            type_tag = f"T{tag_id}"
            target_ref = self._lvalue_ref(e.target, out, temps)
        else:
            target_ref = self._lvalue_ref(e.target, out, temps)
            if preassigned_type_tag is not None:
                type_tag = preassigned_type_tag
            elif rhs.type_tag == "T1":
                sym_type = self._lvalue_type(e.target)
                tag_id = self._alloc_assign_tag(e.target, sym_type, out)
                type_tag = f"T{tag_id}"
            else:
                type_tag = rhs.type_tag
        op = e.op
        if op == "=":
            out.append(f"=,{target_ref},{rhs.value},{type_tag}\n")
        else:
            out.append(f"{op},{target_ref},{rhs.value},{type_tag}\n")
        return _ExprResult(value=target_ref, type_tag=type_tag)

    def _lower_ptr_compound_add(
        self, e: Assignment, out: list[str], temps: list,
    ) -> Optional["_ExprResult"]:
        membre = (isinstance(e.target, MemberAccess)
                  and not _genv("V2_NO_PTR_COMPOUND_MEMBRE"))
        if e.op not in ("+=", "-=") \
                or not (isinstance(e.target, Identifier) or membre):
            return None
        lhs_t = (self._expr_type(e.target) if membre
                 else self._lvalue_type(e.target))
        if not isinstance(lhs_t, PtrType) or lhs_t.target is None:
            return None
        if membre:
            esz = self.w.sizeof_type(lhs_t.target) or 1
            ptr_tid = self.w.type_id(lhs_t)
            struct = self._struct_of_member(e.target)
            info = (self._find_struct_field(struct, e.target.field)
                    if struct is not None and struct.fields else None)
            if info is None:
                return None
            _fdecl, _offset = info
            _wrap = self.w.get_field_ptr_wrapper(ptr_tid)
            if _wrap is None:
                _wrap = self.w.type_id(PtrType(target=lhs_t))
            _fp = self._alloc(out, _wrap)
            base_ref = self._member_base_ref(e.target, out, temps)
            out.append(f"+,{base_ref},#LU{_offset},T{_fp}\n")
            target_ref = f"*T{_fp}"
            kval = self._const_int_value(e.value)
            tag_id = self._alloc(out, ptr_tid)
            if kval is not None:
                out.append(f"{e.op},{target_ref},#LU{(kval * esz) & 0xFFFFFFFF},"
                           f"T{tag_id}\n")
                return _ExprResult(value=target_ref, type_tag=f"T{tag_id}")
            res_id = self._alloc(out, ptr_tid)
            scaled_id = self._alloc(out, TYPE_U32) if esz != 1 else None
            widen_id = self._alloc(out, TYPE_U32)
            val = self._lower_expr(e.value, out, temps)
            out.append(f"=,T{widen_id},{val.value},T{widen_id}\n")
            off_ref = f"T{widen_id}"
            if scaled_id is not None:
                out.append(f"*,T{widen_id},#LU{esz},T{scaled_id}\n")
                off_ref = f"T{scaled_id}"
            if e.op == "+=":
                out.append(f"+,{off_ref},{target_ref},T{res_id}\n")
            else:
                out.append(f"-,{target_ref},{off_ref},T{res_id}\n")
            out.append(f"=,{target_ref},T{res_id},T{tag_id}\n")
            return _ExprResult(value=target_ref, type_tag=f"T{tag_id}")
        esz = self.w.sizeof_type(lhs_t.target) or 1
        ptr_tid = self.w.type_id(lhs_t)
        kval = self._const_int_value(e.value)
        if kval is not None:
            tag_id = self._alloc(out, ptr_tid)
            target_ref = self._lvalue_ref(e.target, out, temps)
            out.append(f"{e.op},{target_ref},#LU{(kval * esz) & 0xFFFFFFFF},"
                       f"T{tag_id}\n")
            return _ExprResult(value=target_ref, type_tag=f"T{tag_id}")
        tag_id = self._alloc(out, ptr_tid)
        res_id = self._alloc(out, ptr_tid)
        scaled_id = self._alloc(out, TYPE_U32) if esz != 1 else None
        widen_id = self._alloc(out, TYPE_U32)
        val = self._lower_expr(e.value, out, temps)
        out.append(f"=,T{widen_id},{val.value},T{widen_id}\n")
        off_ref = f"T{widen_id}"
        if scaled_id is not None:
            out.append(f"*,T{widen_id},#LU{esz},T{scaled_id}\n")
            off_ref = f"T{scaled_id}"
        target_ref = self._lvalue_ref(e.target, out, temps)
        if e.op == "+=":
            out.append(f"+,{off_ref},{target_ref},T{res_id}\n")
        else:
            out.append(f"-,{target_ref},{off_ref},T{res_id}\n")
        out.append(f"=,{target_ref},T{res_id},T{tag_id}\n")
        return _ExprResult(value=target_ref, type_tag=f"T{tag_id}")

    def _lower_synthetic_ptr_const_assign(
        self, e: Assignment, out: list[str], temps: list,
    ) -> Optional["_ExprResult"]:
        if e.op != "=" or not isinstance(e.target, Identifier):
            return None
        tgt_type = self._lvalue_type(e.target)
        if not (isinstance(tgt_type, PtrType)
                and self._should_use_synthetic_volatile_type(tgt_type.target)):
            return None
        if not (isinstance(e.value, Cast)
                and isinstance(e.value.target_type, PtrType)):
            return None
        const_val = self._ptr_const_value(e.value)
        if const_val is None:
            return None
        tag_id = self._alloc_assign_tag(e.target, tgt_type, out)
        target_ref = self._lvalue_ref(e.target, out, temps)
        out.append(f"=,{target_ref},#LU{const_val & 0xffffffff},T{tag_id}\n")
        return _ExprResult(value=target_ref, type_tag=f"T{tag_id}")

    def _lower_synthetic_cast_store(
        self,
        e: Assignment,
        out: list[str],
        temps: list,
    ) -> Optional["_ExprResult"]:
        if e.op != "=" or not (isinstance(e.target, UnaryOp) and e.target.op == "*"):
            return None
        target_cast = e.target.operand
        if not (isinstance(target_cast, Cast)
                and isinstance(target_cast.target_type, PtrType)
                and isinstance(target_cast.target_type.target, PtrType)
                and isinstance(target_cast.operand, IntLiteral)
                and isinstance(e.value, Cast)
                and isinstance(e.value.target_type, PtrType)
                and self._uses_synthetic_function_pointer_target(e.value.target_type.target)):
            return None
        value_type_id = self._synthetic_type_id(e.value.target_type, out)
        target_type_id = self._synthetic_type_id(target_cast.target_type, out)
        tag_tid = self._alloc(out, value_type_id)
        ptr_tid = self._alloc(out, target_type_id)
        val_tid = self._alloc(out, value_type_id)
        out.append(f"=,T{ptr_tid},#LU{target_cast.operand.value},T{ptr_tid}\n")
        operand_is_fn = (
            self._is_function_name(e.value.operand)
            and isinstance(e.value.operand, Identifier)
            and e.value.operand.name not in self._params
            and e.value.operand.name not in self._locals
        )
        if operand_is_fn:
            fn_type = self._expr_type(e.value.operand)
            addr_tid = self._alloc(out, self.w.type_id(PtrType(target=fn_type)))
            out.append(f"ADDR,@_{e.value.operand.name},,T{addr_tid}\n")
            value_ref = f"T{addr_tid}"
        else:
            value_ref = self._lower_expr(e.value.operand, out, temps).value
        out.append(f"=,T{val_tid},{value_ref},T{val_tid}\n")
        out.append(f"=,*T{ptr_tid},T{val_tid},T{tag_tid}\n")
        return _ExprResult(value=f"*T{ptr_tid}", type_tag=f"T{tag_tid}")

    def _lower_volatile_scalar_lvalue_store(
        self, e: Assignment, out: list[str], temps: list,
    ) -> Optional["_ExprResult"]:
        if e.op != "=" or not (isinstance(e.target, UnaryOp) and e.target.op == "*"):
            return None
        cast = e.target.operand
        if not (isinstance(cast, Cast)
                and isinstance(cast.target_type, PtrType)
                and isinstance(cast.operand, IntLiteral)
                and self._should_use_synthetic_volatile_type(cast.target_type.target)):
            return None
        if not isinstance(e.value, ArrayIndex):
            return None
        rhs_arr_type = self._expr_type(e.value.array)
        if isinstance(rhs_arr_type, ArrayType):
            rhs_ptr_type = self._array_elem_ptr_type_id(rhs_arr_type.element)
            rhs_is_ptr = False
        elif isinstance(rhs_arr_type, PtrType):
            rhs_ptr_type = self._value_type_id(rhs_arr_type, out)
            rhs_is_ptr = True
        else:
            return None
        lhs_ptr_type = self._synthetic_type_id(cast.target_type, out)
        value_type = self._synthetic_type_id(cast.target_type.target, out)
        tag_id = self._alloc(out, value_type)
        if not self._t1_allocated:
            self._t1_allocated = True
        lhs_ptr = self._alloc(out, lhs_ptr_type)
        rhs_addr = self._alloc(out, rhs_ptr_type)
        out.append(f"=,T{lhs_ptr},#LU{cast.operand.value},T{lhs_ptr}\n")
        if rhs_is_ptr:
            self._lower_pointer_index_ref(
                e.value, rhs_arr_type, out, temps, addr_tid=rhs_addr
            )
        else:
            self._emit_array_element_addr(e.value, rhs_arr_type, rhs_addr, out, temps)
        out.append(f"=,*T{lhs_ptr},*T{rhs_addr},T{tag_id}\n")
        return _ExprResult(value=f"*T{lhs_ptr}", type_tag=f"T{tag_id}")

    def _lower_member_assign(self, e: Assignment,
                              out: list[str], temps: list) -> Optional["_ExprResult"]:
        target: MemberAccess = e.target
        struct = self._struct_of_member(target)
        if struct is None or not struct.fields:
            return None
        info = self._find_struct_field(struct, target.field)
        if info is None:
            return None
        field_decl, offset = info
        field_type = field_decl.type
        base_tag_id = self.w.base_type_id(field_type)
        field_typedef_id = self.w.type_id(field_type)
        wrapper_id = self.w.get_field_ptr_wrapper(field_typedef_id)
        if wrapper_id is None:
            wrapper_id = self.w.type_id(PtrType(target=field_type))
        needs_addr = (not target.arrow
                      and isinstance(target.obj, Identifier)
                      and isinstance(self._expr_type(target.obj),
                                     (StructType, UnionType)))
        rhs_prefix = self._literal_prefix_for(field_type)
        rhs_arr_base: Optional[Expr] = None
        rhs_index_off = 0
        rhs_obj_ok = isinstance(e.value.obj, Identifier) if isinstance(e.value, MemberAccess) else False
        if (isinstance(e.value, MemberAccess)
                and isinstance(e.value.obj, ArrayIndex)):
            _ci = self._const_int_value(e.value.obj.index)
            if _ci is not None:
                rhs_arr_base = e.value.obj.array
                rhs_index_off = _ci
                rhs_obj_ok = True
        if (not needs_addr and isinstance(e.value, MemberAccess)
                and (e.op != "=" or rhs_obj_ok)):
            rstruct = self._struct_of_member(e.value)
            rinfo = self._find_struct_field(rstruct, e.value.field) if rstruct and rstruct.fields else None
            if rinfo is not None:
                r_field_decl, r_offset = rinfo
                if rhs_arr_base is not None and rhs_index_off:
                    r_offset += rhs_index_off * self.w.sizeof_type(rstruct)
                r_field_typedef_id = self.w.type_id(r_field_decl.type)
                r_cont_quals = self._member_container_quals(e.value)
                if r_cont_quals & {"const", "volatile"} and not (
                    getattr(r_field_decl.type, "qualifiers", frozenset())
                    & {"const", "volatile"}
                ):
                    _ch = "c" if "const" in r_cont_quals else "v"
                    r_wrapper = self.w.emit_user_ptr_wrapper(
                        self.w._qual_wrapper_of_id(r_field_typedef_id, _ch))
                else:
                    r_wrapper = self.w.get_field_ptr_wrapper(r_field_typedef_id)
                    if r_wrapper is None:
                        r_wrapper = self.w.type_id(PtrType(target=r_field_decl.type))
                tag_id = self._alloc(out, base_tag_id)
                if not self._t1_allocated:
                    self._t1_allocated = True
                lhs_ptr = self._alloc(out, wrapper_id)
                rhs_ptr = self._alloc(out, r_wrapper)
                lbase = self._obj_base_ref(target.obj, target.arrow, out, temps)
                out.append(f"+,{lbase},#LU{offset},T{lhs_ptr}\n")
                rbase_expr = rhs_arr_base if rhs_arr_base is not None else e.value.obj
                r_arrow = e.value.arrow if rbase_expr is e.value.obj else False
                rbase = self._obj_base_ref(rbase_expr, r_arrow, out, temps)
                out.append(f"+,{rbase},#LU{r_offset},T{rhs_ptr}\n")
                out.append(f"{e.op},*T{lhs_ptr},*T{rhs_ptr},T{tag_id}\n")
                return _ExprResult(value=f"*T{lhs_ptr}", type_tag=f"T{tag_id}")
        tag_id = self._alloc(out, base_tag_id)
        if not self._t1_allocated:
            self._t1_allocated = True
        ptr_tid = self._alloc(out, wrapper_id)
        addr_tid = None
        if needs_addr:
            struct_ptr_wrapper = self.w.type_id(PtrType(target=struct))
            addr_tid = self._alloc(out, struct_ptr_wrapper)
            out.append(f"ADDR,{self._name_ref(target.obj.name)},,T{addr_tid}\n")
            arith_base = f"T{addr_tid}"
        elif not target.arrow and isinstance(target.obj, ArrayIndex):
            elem_val = self._lower_array_index(target.obj, out, temps).value
            arith_base = elem_val[1:] if elem_val.startswith("*") else elem_val
        elif (not target.arrow and isinstance(target.obj, MemberAccess)
                and isinstance(self._expr_type(target.obj),
                               (StructType, UnionType))
                and not _genv("V2_NO_SOUS_STRUCT_ASSIGN")):
            v = self._lower_expr(target.obj, out, temps).value
            arith_base = v[1:] if v.startswith("*") else v
        else:
            obj_res = self._lower_expr(target.obj, out, temps)
            arith_base = obj_res.value
        defer_lhs_addr = (
            (isinstance(e.value, MemberAccess)
             and isinstance(e.value.obj, ArrayIndex)
             and self._const_int_value(e.value.obj.index) is None)
            or (e.op == "=" and isinstance(e.value, Call))
        )
        ternary_holder: Optional[int] = None
        if (e.op == "=" and not defer_lhs_addr
                and isinstance(e.value, Conditional)
                and not self._is_pointer_const_ternary(e.value)):
            ternary_holder = self._alloc(
                out, self._conditional_result_type_id(e.value))
        if not defer_lhs_addr:
            out.append(f"+,{arith_base},#LU{offset},T{ptr_tid}\n")
        if isinstance(e.value, IntLiteral):
            rhs = self._lower_int_lit(e.value, force_prefix=rhs_prefix)
        elif ternary_holder is not None:
            rhs = self._lower_conditional(e.value, out, temps,
                                          preassigned_tid=ternary_holder)
        else:
            rhs = self._lower_expr(e.value, out, temps)
        if defer_lhs_addr:
            out.append(f"+,{arith_base},#LU{offset},T{ptr_tid}\n")
        op = e.op
        if op == "=":
            out.append(f"=,*T{ptr_tid},{rhs.value},T{tag_id}\n")
        else:
            out.append(f"{op},*T{ptr_tid},{rhs.value},T{tag_id}\n")
        return _ExprResult(value=f"*T{ptr_tid}", type_tag=f"T{tag_id}")

    def _lvalue_type(self, target: Expr) -> Optional[Type]:
        if isinstance(target, Identifier):
            sym = getattr(target, "_sym", None) or self.symtab.lookup(target.name)
            return sym.type if sym else None
        if isinstance(target, UnaryOp) and target.op == "*":
            tgt = self._lvalue_type(target.operand)
            if tgt is None:
                tgt = self._expr_type(target.operand)
            if isinstance(tgt, PtrType):
                return tgt.target
        if isinstance(target, ArrayIndex):
            arr_type = self._expr_type(target.array)
            if isinstance(arr_type, ArrayType):
                return arr_type.element
            if isinstance(arr_type, PtrType):
                return arr_type.target
        return None

    def _is_volatile_byte_ptr_index_target(self, target: Expr) -> bool:
        if not isinstance(target, ArrayIndex):
            return False
        arr_type = self._expr_type(target.array)
        return (
            isinstance(arr_type, PtrType)
            and isinstance(arr_type.target, IntType)
            and arr_type.target.nbytes == 1
            and "volatile" in arr_type.target.qualifiers
        )

    def _lvalue_ref(self, target: Expr, out: list[str], temps: list) -> str:
        if isinstance(target, Identifier):
            sym = getattr(target, "_sym", None) or self.symtab.lookup(target.name)
            if sym is None:
                raise CodegenError(f"unresolved assign target '{target.name}'")
            return self._symbol_ref(sym)
        if isinstance(target, UnaryOp) and target.op == "*":
            ptr_res = self._lower_expr(target.operand, out, temps)
            if ptr_res.value == ptr_res.type_tag:
                return f"*{ptr_res.value}"
            operand_type = self._expr_type(target.operand)
            if (isinstance(target.operand, Cast)
                    and isinstance(operand_type, PtrType)
                    and (
                        self._should_use_synthetic_volatile_type(operand_type.target)
                        or self._uses_synthetic_function_pointer_target(operand_type.target)
                    )):
                ptr_type_id = self._synthetic_type_id(operand_type, out)
            else:
                ptr_type_id = self.w.type_id(operand_type) if operand_type else TYPE_UINT
            tid = self._alloc(out, ptr_type_id)
            out.append(f"=,T{tid},{ptr_res.value},T{tid}\n")
            return f"*T{tid}"
        if isinstance(target, MemberAccess):
            obj_res = self._lower_expr(target.obj, out, temps)
            sep = "->" if target.arrow else "."
            return f"{obj_res.value}{sep}{target.field}"
        if isinstance(target, ArrayIndex):
            arr_type = self._expr_type(target.array)
            if isinstance(arr_type, ArrayType):
                if self._is_array_param(target.array):
                    ptr_type = PtrType(target=arr_type.element, far=True)
                    return self._lower_pointer_index_ref(target, ptr_type, out, temps)
                if isinstance(target.array, MemberAccess):
                    member_ptr = self._lower_member_array_index_ref(target, arr_type, out, temps)
                    if member_ptr is not None:
                        return member_ptr
                return self._lower_array_element_ref(target, out, temps)
            if isinstance(arr_type, PtrType):
                return self._lower_pointer_index_ref(target, arr_type, out, temps)
            arr_res = self._lower_expr(target.array, out, temps)
            idx_res = self._lower_expr(target.index, out, temps)
            addr_tid = self._alloc(out, TYPE_UINT)
            out.append(f"+,{arr_res.value},{idx_res.value},T{addr_tid}\n")
            return f"*T{addr_tid}"
        raise CodegenError(f"unsupported assignment target {type(target).__name__}")

    def _array_elem_ptr_type_id(self, elem_type: Type) -> int:
        elem_tid = self.w.type_id(elem_type)
        if isinstance(elem_type, IntType) and "volatile" not in elem_type.qualifiers:
            if "const" in elem_type.qualifiers and elem_tid >= FIRST_USER_TYPE_ID:
                return self.w.emit_user_ptr_wrapper(elem_tid)
            base_elem = copy.copy(elem_type)
            base_elem.typedef_alias = None
            return self.w.type_id(PtrType(target=base_elem))
        if elem_tid >= FIRST_USER_TYPE_ID:
            return self.w.emit_user_ptr_wrapper(elem_tid)
        return (self.w.emit_user_ptr_wrapper(elem_tid)
                if elem_tid >= 64
                else self.w.type_id(PtrType(target=elem_type)))

    def _indice_octet_xo(self, index_expr: Expr) -> bool:
        _ci = _genv("V2_NO_INDICE_OCTET_XO", "")
        if _ci == "1" or (_ci and getattr(self, "_current_fn_name", None) in _ci.split(",")):
            return False
        return self._octet_survit_xo(index_expr)

    def _type_terme_index_xo(self, lv, at, exterieur: bool) -> int:
        elem_size = self.w.sizeof_type(at.element)
        idx_type = self._expr_type(lv.index)
        octet = self._indice_octet_xo(lv.index) or (
            isinstance(idx_type, IntType) and idx_type.nbytes == 1)
        gros = exterieur and (self.w.sizeof_type(at) or 0) >= 0x8000
        if octet:
            if elem_size == 1:
                return TYPE_S16
            return TYPE_U32 if gros else TYPE_INT
        if isinstance(idx_type, IntType) and idx_type.nbytes == 2:
            if not idx_type.signed or gros or not exterieur:
                return TYPE_U32
            return TYPE_INT
        return TYPE_INT

    def _index_offset_type_id(self, index_expr: Expr, elem_size: int) -> int:
        if self._indice_octet_xo(index_expr):
            return TYPE_S16 if elem_size == 1 else TYPE_INT
        idx_type = self._expr_type(index_expr)
        if isinstance(idx_type, IntType) and idx_type.nbytes == 1:
            return TYPE_S16 if elem_size == 1 else TYPE_INT
        if isinstance(idx_type, IntType) and idx_type.nbytes == 2:
            if idx_type.signed and _genv("V2_INDEX_SIGNE_16"):
                return TYPE_INT
            return TYPE_U32
        return TYPE_INT

    def _lower_index_operand(self, index_expr: Expr, out: list[str],
                             temps: list) -> "_ExprResult":
        if self._indice_octet_xo(index_expr):
            return self._lower_expr(index_expr, out, temps)
        if (isinstance(index_expr, BinaryOp)
                and index_expr.op in ("+", "-")
                and self._is_byte_arith_binop(index_expr)
                and isinstance(index_expr.left, Identifier)
                and self._const_int_value(index_expr.left) is None
                and self._const_int_value(index_expr.right) is not None):
            return self._lower_binop(index_expr, out, temps,
                                     force_promoted_type_id=TYPE_INT)
        if (isinstance(index_expr, BinaryOp) and index_expr.op == "+"
                and isinstance(index_expr.left, BinaryOp)
                and index_expr.left.op == "*"
                and self._const_int_value(index_expr) is None
                and not isinstance(index_expr.right, BinaryOp)
                and self._const_int_value(index_expr.right) is None):
            tid = self._alloc(out, TYPE_UINT)
            left_holder = self._alloc(out, TYPE_UINT)
            right_holder = self._alloc(out, TYPE_UINT)
            self._lower_arith_operand_into(index_expr.right, right_holder,
                                           TYPE_UINT, out, temps)
            self._lower_arith_operand_into(index_expr.left, left_holder,
                                           TYPE_UINT, out, temps)
            out.append(f"+,T{left_holder},T{right_holder},T{tid}\n")
            return _ExprResult(value=f"T{tid}", type_tag=f"T{tid}")
        if (isinstance(index_expr, BinaryOp) and index_expr.op == "+"
                and isinstance(index_expr.left, Cast)
                and isinstance(index_expr.left.target_type, IntType)
                and index_expr.left.target_type.nbytes == 2
                and not index_expr.left.target_type.signed
                and isinstance(index_expr.left.operand, BinaryOp)
                and isinstance(index_expr.right, IntLiteral)):
            tid = self._alloc(out, TYPE_UINT)
            rewiden = self._alloc(out, TYPE_UINT)
            ucast = self._alloc(out, TYPE_U16)
            inner = self._lower_binop(index_expr.left.operand, out, temps)
            out.append(f"=,T{ucast},{inner.value},T{ucast}\n")
            out.append(f"=,T{rewiden},T{ucast},T{rewiden}\n")
            n_lit = self._lower_int_lit(
                index_expr.right,
                force_prefix=self._literal_prefix_for(
                    IntType(nbytes=2, signed=False, kind="int")))
            out.append(f"+,T{rewiden},{n_lit.value},T{tid}\n")
            return _ExprResult(value=f"T{tid}", type_tag=f"T{tid}")
        if (isinstance(index_expr, Cast)
                and isinstance(index_expr.target_type, IntType)
                and index_expr.target_type.nbytes == 2
                and not index_expr.target_type.signed
                and getattr(index_expr.target_type, "typedef_alias", None)
                and isinstance(index_expr.operand, BinaryOp)
                and index_expr.operand.op == "+"
                and isinstance(index_expr.operand.left, BinaryOp)
                and index_expr.operand.left.op == "*"
                and not isinstance(index_expr.operand.right, BinaryOp)
                and self._const_int_value(index_expr.operand.right) is None
                and self._const_int_value(index_expr.operand) is None):
            inner = index_expr.operand
            cast_tid = self._alloc(out, TYPE_U16)
            tid = self._alloc(out, TYPE_UINT)
            left_holder = self._alloc(out, TYPE_UINT)
            right_holder = self._alloc(out, TYPE_UINT)
            self._lower_arith_operand_into(inner.right, right_holder,
                                           TYPE_UINT, out, temps)
            self._lower_arith_operand_into(inner.left, left_holder,
                                           TYPE_UINT, out, temps)
            out.append(f"+,T{left_holder},T{right_holder},T{tid}\n")
            out.append(f"=,T{cast_tid},T{tid},T{cast_tid}\n")
            return _ExprResult(value=f"T{cast_tid}", type_tag=f"T{cast_tid}")
        return self._lower_expr(index_expr, out, temps)

    def _lower_scaled_index_ref(
        self,
        index_expr: Expr,
        elem_size: int,
        type_id: int,
        out: list[str],
        temps: list,
    ) -> tuple[str, Optional[int]]:
        const_idx = self._const_int_value(index_expr)
        if const_idx is not None:
            return (f"#{const_idx * elem_size}", const_idx * elem_size)
        if elem_size > 1:
            scaled_tid = self._alloc(out, type_id)
            raw_tid = self._alloc(out, type_id)
            idx_expr = self._lower_index_operand(index_expr, out, temps)
            out.append(f"=,T{raw_tid},{idx_expr.value},T{raw_tid}\n")
            scale_lit = f"#LU{elem_size}" if type_id == TYPE_U32 else f"#{elem_size}"
            out.append(f"*,T{raw_tid},{scale_lit},T{scaled_tid}\n")
            return (f"T{scaled_tid}", None)
        if not self._is_simple_value_expr(index_expr):
            idx_t = self._expr_type(index_expr)
            if self._indice_octet_xo(index_expr):
                idx_t = IntType(nbytes=1, signed=False, kind="char")
            if (isinstance(idx_t, IntType) and idx_t.nbytes == 1
                    and type_id not in (TYPE_U8, TYPE_S8)):
                widen_tid = self._alloc(out, type_id)
                idx_expr = self._lower_expr(index_expr, out, temps)
                out.append(f"=,T{widen_tid},{idx_expr.value},T{widen_tid}\n")
                return (f"T{widen_tid}", None)
            idx_expr = self._lower_expr(index_expr, out, temps)
            return (idx_expr.value, None)
        idx_tid = self._alloc(out, type_id)
        idx_expr = self._lower_expr(index_expr, out, temps)
        out.append(f"=,T{idx_tid},{idx_expr.value},T{idx_tid}\n")
        return (f"T{idx_tid}", None)

    def _lower_pointer_index_ref(
        self,
        e: ArrayIndex,
        ptr_type: PtrType,
        out: list[str],
        temps: list,
        addr_tid: Optional[int] = None,
    ) -> str:
        elem_type = ptr_type.target
        if addr_tid is None:
            addr_tid = self._alloc(out, self._value_type_id(ptr_type, out))
        elem_size = self.w.sizeof_type(elem_type)
        offset_type_id = self._index_offset_type_id(e.index, elem_size)
        member_first = self._lower_member_base_index_ref(
            e, ptr_type, elem_size, offset_type_id, addr_tid, out, temps
        )
        if member_first is not None:
            return member_first
        offset_ref, const_bytes = self._lower_scaled_index_ref(
            e.index, elem_size, offset_type_id, out, temps
        )
        base_const = self._cast_ptr_const_base(e.array)
        if base_const is not None:
            base_ref = f"#LU{base_const}"
        else:
            base_ref = self._lower_expr(e.array, out, temps).value
        if const_bytes is not None:
            if base_const is not None:
                out.append(f"=,T{addr_tid},#LU{base_const + const_bytes},T{addr_tid}\n")
            else:
                out.append(f"+,{base_ref},#{const_bytes},T{addr_tid}\n")
        else:
            out.append(f"+,{offset_ref},{base_ref},T{addr_tid}\n")
        return f"*T{addr_tid}"

    def _lower_member_base_index_ref(
        self,
        e: ArrayIndex,
        ptr_type: PtrType,
        elem_size: int,
        offset_type_id: int,
        addr_tid: int,
        out: list[str],
        temps: list,
    ) -> Optional[str]:
        if not (isinstance(e.array, MemberAccess) and elem_size > 1):
            return None
        if self._const_int_value(e.index) is not None:
            return None
        if self._cast_ptr_const_base(e.array) is not None:
            return None
        prepared = self._prepare_member_ptr(e.array, out, temps)
        if prepared is None:
            return None
        base_ptr_tid, mbase_ref, moffset = prepared
        scaled_tid = self._alloc(out, offset_type_id)
        out.append(f"+,{mbase_ref},#LU{moffset},T{base_ptr_tid}\n")
        raw_tid = self._alloc(out, offset_type_id)
        idx = self._lower_index_operand(e.index, out, temps)
        out.append(f"=,T{raw_tid},{idx.value},T{raw_tid}\n")
        scale_lit = (f"#LU{elem_size}" if offset_type_id == TYPE_U32
                     else f"#{elem_size}")
        out.append(f"*,T{raw_tid},{scale_lit},T{scaled_tid}\n")
        out.append(f"+,T{scaled_tid},*T{base_ptr_tid},T{addr_tid}\n")
        return f"*T{addr_tid}"

    def _aggregate_base_ref(self, obj: Expr, arrow: bool,
                            out: list[str], temps: list) -> str:
        return self._obj_base_ref(obj, arrow, out, temps)

    def _lower_member_array_index_ref(
        self,
        e: ArrayIndex,
        arr_type: ArrayType,
        out: list[str],
        temps: list,
        preassigned_addr_tid: Optional[int] = None,
    ) -> Optional[str]:
        if not isinstance(e.array, MemberAccess):
            return None
        struct = self._struct_of_member(e.array)
        if struct is None or not struct.fields:
            return None
        info = self._find_struct_field(struct, e.array.field)
        if info is None:
            return None
        _, field_offset = info
        elem_type = arr_type.element
        if ("const" in self._member_container_quals(e.array)
                and isinstance(elem_type, (IntType, StructType, UnionType))
                and "const" not in getattr(elem_type, "qualifiers", frozenset())):
            elem_type = copy.copy(elem_type)
            elem_type.qualifiers = frozenset(
                getattr(elem_type, "qualifiers", frozenset()) | {"const"})
        addr_tid = (preassigned_addr_tid if preassigned_addr_tid is not None
                    else self._alloc(out, self._array_elem_ptr_type_id(elem_type)))
        elem_size = self.w.sizeof_type(elem_type)
        offset_type_id = self._index_offset_type_id(e.index, elem_size)
        const_idx = self._const_int_value(e.index)
        combo_tid: Optional[int] = None
        if const_idx is None:
            combo_tid = self._alloc(out, offset_type_id)
        offset_ref, const_bytes = self._lower_scaled_index_ref(
            e.index, elem_size, offset_type_id, out, temps
        )
        _obj, _base_dabord = e.array.obj, False
        if (not e.array.arrow and not _genv("V2_NO_SOUS_STRUCT_INDEX")):
            while (isinstance(_obj, MemberAccess) and not _obj.arrow
                   and isinstance(self._expr_type(_obj),
                                  (StructType, UnionType))):
                _st = self._struct_of_member(_obj)
                _inf = (self._find_struct_field(_st, _obj.field)
                        if _st is not None and _st.fields else None)
                if _inf is None:
                    break
                field_offset += _inf[1]
                _obj = _obj.obj
            _base_dabord = (_obj is not e.array.obj
                            and isinstance(_obj, Identifier))
        if _base_dabord and combo_tid is not None:
            out.append(f"+,{offset_ref},#{field_offset},T{combo_tid}\n")
            base_ref = self._aggregate_base_ref(_obj, False, out, temps)
            out.append(f"+,{base_ref},T{combo_tid},T{addr_tid}\n")
            return f"*T{addr_tid}"
        base_ref = (self._aggregate_base_ref(_obj, False, out, temps)
                    if _obj is not e.array.obj
                    else self._aggregate_base_ref(e.array.obj, e.array.arrow,
                                                  out, temps))
        if const_bytes is not None:
            out.append(f"+,{base_ref},#{field_offset + const_bytes},T{addr_tid}\n")
            return f"*T{addr_tid}"
        if combo_tid is not None:
            out.append(f"+,{offset_ref},#{field_offset},T{combo_tid}\n")
            out.append(f"+,T{combo_tid},{base_ref},T{addr_tid}\n")
            return f"*T{addr_tid}"
        out.append(f"+,{offset_ref},{base_ref},T{addr_tid}\n")
        return f"*T{addr_tid}"

    def _lower_array_element_ref(self, e: ArrayIndex, out: list[str], temps: list) -> str:
        arr_type = self._expr_type(e.array)
        if not isinstance(arr_type, ArrayType):
            raise CodegenError("array element ref requires ArrayType")
        elem_type = arr_type.element
        ptr_type_id = self._array_elem_ptr_type_id(elem_type)
        addr_tid = self._alloc(out, ptr_type_id)
        self._emit_array_element_addr(e, arr_type, addr_tid, out, temps)
        return f"*T{addr_tid}"

    def _emit_array_element_addr(
        self,
        e: ArrayIndex,
        arr_type: ArrayType,
        addr_tid: int,
        out: list[str],
        temps: list,
    ) -> None:
        if self._is_array_param(e.array):
            ptr_type = PtrType(target=arr_type.element, far=True)
            self._emit_pointer_index_addr(e, ptr_type, addr_tid, out, temps)
            return
        ptr_type_id = self._array_elem_ptr_type_id(arr_type.element)
        if isinstance(e.array, MemberAccess):
            ref = self._lower_member_array_index_ref(
                e, arr_type, out, temps, preassigned_addr_tid=addr_tid)
            if ref is not None:
                return
        if (isinstance(e.array, MemberAccess) and not e.array.arrow
                and isinstance(e.array.obj, Identifier)
                and e.array.obj.name in self._locals):
            struct = self._struct_of_member(e.array)
            info = self._find_struct_field(struct, e.array.field) if struct else None
            if info is not None:
                member_off = info[1]
                elem_size = self.w.sizeof_type(arr_type.element)
                base_tid = self._alloc(out, ptr_type_id)
                out.append(f"ADDR,I{self._locals[e.array.obj.name]},,T{base_tid}\n")
                cidx = self._const_int_value(e.index)
                if cidx is not None:
                    out.append(f"+,T{base_tid},#{member_off + cidx * elem_size},T{addr_tid}\n")
                    return
                idx_ref = self._lower_array_index_offset(e, arr_type, out, temps)
                combo = self._alloc(out, ptr_type_id)
                out.append(f"+,{idx_ref},#{member_off},T{combo}\n")
                out.append(f"+,T{combo},T{base_tid},T{addr_tid}\n")
                return
        const_idx = self._const_int_value(e.index)
        if const_idx is not None:
            elem_size = self.w.sizeof_type(arr_type.element)
            base_tid = self._alloc(out, ptr_type_id)
            base_ref = self._lvalue_ref(e.array, out, temps)
            out.append(f"ADDR,{base_ref},,T{base_tid}\n")
            out.append(f"+,T{base_tid},#{const_idx * elem_size},T{addr_tid}\n")
            return
        niveaux = self._flatten_array_index_chain(e)
        if niveaux is not None:
            _xo = not _genv("V2_NO_INDEX_TYPE_XO")
            _ty = [self._type_terme_index_xo(lv, at, k == 0) if _xo else TYPE_INT
                   for k, (lv, at) in enumerate(niveaux)]
            t_int = self._lower_array_index_offset(niveaux[1][0], niveaux[1][1],
                                                   out, temps, _ty[1])
            t_ext = self._lower_array_index_offset(niveaux[0][0], niveaux[0][1],
                                                   out, temps, _ty[0])
            _acc = TYPE_U32 if TYPE_U32 in _ty[:2] else TYPE_INT
            off_tid = self._alloc(out, _acc)
            out.append(f"+,{t_ext},{t_int},T{off_tid}\n")
            for k, (lv, at) in enumerate(niveaux[2:], 2):
                t = self._lower_array_index_offset(lv, at, out, temps, _ty[k])
                _acc = TYPE_U32 if TYPE_U32 in (_acc, _ty[k]) else TYPE_INT
                nxt = self._alloc(out, _acc)
                out.append(f"+,{t},T{off_tid},T{nxt}\n")
                off_tid = nxt
            base_tid = self._alloc(out, ptr_type_id)
            base_ref = self._lvalue_ref(niveaux[0][0].array, out, temps)
            out.append(f"ADDR,{base_ref},,T{base_tid}\n")
            out.append(f"+,T{base_tid},T{off_tid},T{addr_tid}\n")
            return
        base_tid = self._alloc(out, ptr_type_id)
        idx_ref = self._lower_array_index_offset(e, arr_type, out, temps)
        base_ref = self._lvalue_ref(e.array, out, temps)
        out.append(f"ADDR,{base_ref},,T{base_tid}\n")
        out.append(f"+,T{base_tid},{idx_ref},T{addr_tid}\n")

    def _poids_su(self, e) -> Optional[int]:
        if isinstance(e, (IntLiteral, Sizeof)):
            return 0
        if isinstance(e, Cast):
            return self._poids_su(e.operand)
        if isinstance(e, Identifier):
            sym = getattr(e, "_sym", None) or self.symtab.lookup(e.name)
            if sym is not None and sym.kind == SymbolKind.ENUM_CONST:
                return 0
            return 1
        if isinstance(e, ArrayIndex):
            if not isinstance(e.array, Identifier):
                return None
            return self._poids_su(e.index)
        if isinstance(e, BinaryOp) and e.op in ("+", "-", "*", "/", "%", "<<",
                                                ">>", "&", "|", "^"):
            g, d = self._poids_su(e.left), self._poids_su(e.right)
            if g is None or d is None:
                return None
            return g + 1 if g == d and g else max(g, d)
        if isinstance(e, Conditional) and not os.environ.get(
                "V2_NO_SU_TERNAIRE"):
            a, b = self._poids_su(e.then_val), self._poids_su(e.else_val)
            if a is None or b is None:
                return None
            return max(1, a, b)
        return None

    def _gauche_dabord_appels(self, e: BinaryOp) -> bool:
        _rd = e.right
        while isinstance(_rd, Cast):
            _rd = _rd.operand
        if not _genv("V2_NO_COMMUT_POIDS_APPELS"):
            _pg, _pd = self._poids_cmp(e.left), self._poids_cmp(e.right)
            if _pg is not None and _pd is not None and _pg > _pd:
                return True
        return (self._index_appel_sans_elargir(e.left)
                and (isinstance(_rd, Call) or (isinstance(_rd, ArrayIndex)
                                               and self._expr_has_call(_rd.index)))
                and not _genv("V2_NO_POIDS_INDEX_APPEL_ARITH")
                and not _genv("V2_NO_POIDS_INDEX_APPEL"))

    def _index_appel_sans_elargir(self, e) -> bool:
        _l = e
        while isinstance(_l, Cast):
            if not _genv("V2_NO_INDEX_APPEL_ELARGI"):
                _to = self._expr_type(_l.operand)
                _tc = _l.target_type
                if isinstance(_to, IntType) and isinstance(_tc, IntType) \
                        and (_tc.nbytes > _to.nbytes
                             or (_tc.nbytes < _to.nbytes
                                 and not _genv("V2_NO_INDEX_APPEL_RETRECI"))
                             or (_tc.nbytes == _to.nbytes and _tc.signed != _to.signed
                                 and not _genv("V2_NO_INDEX_APPEL_SIGNE"))):
                    return False
            _l = _l.operand
        return isinstance(_l, ArrayIndex) and self._expr_has_call(_l.index)

    def _poids_cmp(self, e) -> Optional[int]:
        if isinstance(e, Call) and not _genv("V2_NO_POIDS_APPEL"):
            if _genv("V2_POIDS_APPEL_ARGS"):
                _ws = [self._poids_cmp(a) for a in (getattr(e, "args", None) or [])]
                return 1000 + max([w for w in _ws if w is not None] + [0])
            return 1000
        if isinstance(e, Conditional) and self._expr_has_call(e.cond) \
                and not _genv("V2_NO_POIDS_COND_APPEL"):
            return 1000
        if isinstance(e, Conditional) \
                and (self._expr_has_call(e.then_val) or self._expr_has_call(e.else_val)) \
                and not _genv("V2_NO_POIDS_BRAS_APPEL"):
            return 1000
        if isinstance(e, BinaryOp) and e.op in ("&&", "||") \
                and not _genv("V2_NO_POIDS_LOGIQUE"):
            g, d = self._poids_cmp(e.left), self._poids_cmp(e.right)
            return None if g is None or d is None else max(g, d)
        if isinstance(e, Comma) and e.exprs and not _genv("V2_NO_POIDS_APPEL"):
            ws = [self._poids_cmp(x) for x in e.exprs]
            return None if any(w is None for w in ws) else max(ws)
        if isinstance(e, UnaryOp) and e.op in ("-", "~", "!") \
                and not _genv("V2_NO_POIDS_APPEL"):
            return self._poids_cmp(e.operand)
        if isinstance(e, UnaryOp) and e.op == "*" and not _genv("V2_NO_POIDS_APPEL"):
            w = self._poids_cmp(e.operand)
            return None if w is None else max(w, 1)
        if isinstance(e, MemberAccess):
            return self._poids_cmp(e.obj)
        if isinstance(e, ArrayIndex):
            if isinstance(e.array, (Identifier, MemberAccess)):
                w = self._poids_cmp(e.index)
                return None if w is None else max(w, 1)
            return None
        if isinstance(e, Cast):
            return self._poids_cmp(e.operand)
        if isinstance(e, BinaryOp) and e.op in ("+", "-", "*", "/", "%", "<<",
                                                ">>", "&", "|", "^") + (
                ("<", "<=", ">", ">=", "==", "!=")
                if not _genv("V2_NO_POIDS_APPEL") else ()):
            g, d = self._poids_cmp(e.left), self._poids_cmp(e.right)
            if g is None or d is None:
                return None
            if e.op in ("<<", ">>") and g >= 1000 and not _genv("V2_NO_POIDS_INDEX_APPEL") \
                    and (self._expr_has_call(e.right)
                         or _genv("V2_NO_POIDS_SHIFT_COMPTE_APPEL")):
                if self._index_appel_sans_elargir(e.left):
                    g += 1
            return g + 1 if g == d and g else max(g, d)
        return self._poids_su(e)

    def _cmp_droite_dabord(self, e) -> bool:
        if _genv("V2_NO_CMP_LOURD_DABORD"):
            return False
        _seul = _genv("V2_CMP_LOURD_SEUL")
        if _seul is not None and getattr(self, "_current_fn_name", None) not in _seul.split(","):
            return False
        g, d = self._poids_cmp(e.left), self._poids_cmp(e.right)
        return g is not None and d is not None and d >= g and d > 0

    @staticmethod
    def _expr_has_call(e) -> bool:
        vus = set()

        def marche(n) -> bool:
            if isinstance(n, Call):
                return True
            if isinstance(n, (list, tuple)):
                return any(marche(x) for x in n)
            if not hasattr(n, "__dict__") or id(n) in vus:
                return False
            vus.add(id(n))
            return any(marche(v) for v in vars(n).values())

        return marche(e)

    def _flatten_array_index_chain(self, e: ArrayIndex):
        niveaux = []
        cur = e
        while True:
            t = self._expr_type(cur.array)
            if not isinstance(t, ArrayType) or self._is_array_param(cur.array):
                return None
            if self._const_int_value(cur.index) is not None:
                return None
            niveaux.append((cur, t))
            if not isinstance(cur.array, ArrayIndex):
                break
            cur = cur.array
        if len(niveaux) < 2 or not isinstance(cur.array, Identifier):
            return None
        niveaux.reverse()
        return niveaux

    def _lower_array_index_offset(
        self,
        e: ArrayIndex,
        arr_type: ArrayType,
        out: list[str],
        temps: list,
        force_type_id: Optional[int] = None,
    ) -> str:
        elem_size = self.w.sizeof_type(arr_type.element)
        idx_type = self._expr_type(e.index)
        if force_type_id is not None:
            idx_base_type = force_type_id
        elif self._indice_octet_xo(e.index) or (
                isinstance(idx_type, IntType) and idx_type.nbytes == 1):
            idx_base_type = TYPE_S16 if elem_size == 1 else TYPE_INT
            if elem_size > 1 and (self.w.sizeof_type(arr_type) or 0) >= 0x8000 \
                    and not _genv("V2_NO_INDEX_TYPE_XO"):
                idx_base_type = TYPE_U32
        elif isinstance(idx_type, IntType) and idx_type.nbytes == 2:
            idx_base_type = (TYPE_INT if idx_type.signed and _genv("V2_INDEX_SIGNE_16")
                             else TYPE_U32)
        else:
            idx_base_type = TYPE_INT
        if elem_size > 1:
            scaled_tid = self._alloc(out, idx_base_type)
            raw_tid = self._alloc(out, idx_base_type)
            idx_expr = self._lower_index_operand(e.index, out, temps)
            out.append(f"=,T{raw_tid},{idx_expr.value},T{raw_tid}\n")
            scale_lit = f"#LU{elem_size}" if idx_base_type == TYPE_U32 else f"#{elem_size}"
            out.append(f"*,T{raw_tid},{scale_lit},T{scaled_tid}\n")
            return f"T{scaled_tid}"
        if (isinstance(e.index, BinaryOp)
                and not self._indice_octet_xo(e.index)
                and e.index.op in ("+", "-", "*", "/", "%")
                and self._binop_promoted_type_id(
                    e.index.left, e.index.right, e.index.op) in (2, 3)):
            res = self._lower_binop(e.index, out, temps,
                                    force_promoted_type_id=TYPE_INT)
            return res.value
        idx_tid = self._alloc(out, idx_base_type)
        idx_expr = self._lower_expr(e.index, out, temps)
        out.append(f"=,T{idx_tid},{idx_expr.value},T{idx_tid}\n")
        return f"T{idx_tid}"

    def _ensure_t1_or_alloc(self, type_for_t: Optional[Type], out: list[str]) -> int:
        if self._t1_allocated and self._has_eager_t1 and self._returns_seen == 0:
            return self._ret_t1_id
        if type_for_t is None:
            type_for_t = IntType(nbytes=2, signed=False)
        if (
            self._uses_synthetic_volatile_type(type_for_t)
            or self._uses_synthetic_function_pointer_target(type_for_t)
            or (
                isinstance(type_for_t, PtrType)
                and (
                    self._uses_synthetic_volatile_type(type_for_t.target)
                    or self._uses_synthetic_function_pointer_target(type_for_t.target)
                )
            )
        ):
            type_id = self._value_type_id(type_for_t, out)
        else:
            type_id = self.w.base_type_id(type_for_t)
        tid = self._alloc(out, type_id)
        if not self._t1_allocated:
            self._t1_allocated = True
        return tid

    def _alloc_assign_tag(
        self,
        target: Expr,
        type_for_t: Optional[Type],
        out: list[str],
    ) -> int:
        if self._needs_synthetic_volatile_tag(target, type_for_t):
            if isinstance(target, UnaryOp) and isinstance(target.operand, Cast):
                self._synthetic_type_id(target.operand.target_type, out)
            tid = self._alloc(out, self._synthetic_type_id(type_for_t, out))
            if not self._t1_allocated:
                self._t1_allocated = True
            return tid
        if self._is_volatile_type(type_for_t):
            target_is_volatile_array_elem = (
                isinstance(target, ArrayIndex)
                and isinstance(self._expr_type(target.array), ArrayType)
            )
            use_synth = (
                self._should_use_synthetic_volatile_type(type_for_t)
                and not target_is_volatile_array_elem
                and not (
                    isinstance(target, UnaryOp)
                    and target.op == "*"
                    and isinstance(target.operand, Cast)
                )
            )
            type_id = (
                self._synthetic_type_id(type_for_t, out)
                if use_synth
                else self.w.type_id(type_for_t)
            )
            tid = self._alloc(out, type_id)
            if not self._t1_allocated:
                self._t1_allocated = True
            return tid
        return self._ensure_t1_or_alloc(type_for_t, out)

    @staticmethod
    def _is_volatile_type(t: Optional[Type]) -> bool:
        return t is not None and "volatile" in getattr(t, "qualifiers", frozenset())

    @staticmethod
    def _uses_synthetic_volatile_type(t: Optional[Type]) -> bool:
        return (
            isinstance(t, IntType)
            and "volatile" in getattr(t, "qualifiers", frozenset())
        )

    @staticmethod
    def _uses_synthetic_function_pointer_target(t: Optional[Type]) -> bool:
        if isinstance(t, FunctionType):
            return bool(getattr(t, "typedef_alias", None)) or isinstance(t.return_type, PtrType)
        if isinstance(t, PtrType):
            return Codegen._uses_synthetic_function_pointer_target(t.target)
        return False

    def _should_use_synthetic_volatile_type(self, t: Optional[Type]) -> bool:
        return (
            self._uses_synthetic_volatile_type(t)
            and t is not None
            and not self.w.type_perm_utilisable(self.w._type_key(t))
        )

    def _value_type_id(self, t: Optional[Type], out: list[str]) -> int:
        if t is None:
            return TYPE_UINT
        if self._should_use_synthetic_volatile_type(t):
            return self._synthetic_type_id(t, out)
        if self._uses_synthetic_function_pointer_target(t):
            return self._synthetic_type_id(t, out)
        if isinstance(t, PtrType) and (
            self._should_use_synthetic_volatile_type(t.target)
            or self._uses_synthetic_function_pointer_target(t.target)
        ):
            return self._synthetic_type_id(t, out)
        return self.w.type_id(t)

    def _needs_synthetic_volatile_tag(self, target: Expr, type_for_t: Optional[Type]) -> bool:
        return (
            isinstance(target, UnaryOp)
            and target.op == "*"
            and isinstance(target.operand, Cast)
            and (
                self._should_use_synthetic_volatile_type(type_for_t)
                or self._uses_synthetic_function_pointer_target(type_for_t)
            )
        )

    def _synthetic_type_id(self, t: Optional[Type], out: list[str]) -> int:
        if t is None:
            return TYPE_UINT
        alias = getattr(t, "typedef_alias", None)
        key = f"{repr(t)}|typedef={alias}" if alias else repr(t)
        if key in self._statement_synth_types:
            return self._statement_synth_types[key]
        if isinstance(t, IntType) and self._is_volatile_type(t):
            base = copy.copy(t)
            base.qualifiers = frozenset()
            base_id = self.w.type_id(base)
            qid = self.w.next_synthetic_decl_id()
            out.append(f"\t{qid},v,{base_id}\n")
            self._statement_synth_types[key] = qid
            return qid
        if isinstance(t, FunctionType):
            if alias:
                typedef_id = self.w.get_typedef_id(alias)
                if typedef_id is not None:
                    self._statement_synth_types[key] = typedef_id
                    return typedef_id
            if isinstance(t.return_type, PtrType):
                return_type_id = self.w.type_id(t.return_type.target)
                param_type_ids = tuple(self.w.type_id(p.type) for p in t.params)
                _fn_id, ptr_id = self.w.emit_fn_type_anchor(
                    return_type_id,
                    len(t.params),
                    param_type_ids,
                    kind_char="c",
                )
                self._statement_synth_types[key] = ptr_id
                return ptr_id
            return_type_id = self.w.type_id(t.return_type)
            param_type_ids = tuple(self.w.type_id(p.type) for p in t.params)
            fn_id, _ptr_id = self.w.emit_fn_type_anchor(
                return_type_id,
                len(t.params),
                param_type_ids,
                kind_char="c",
            )
            self._statement_synth_types[key] = fn_id
            return fn_id
        if isinstance(t, PtrType):
            target_id = self._synthetic_type_id(t.target, out)
            pid = self.w.next_synthetic_decl_id()
            out.append(f"\t{pid},p,{target_id},1\n")
            self._statement_synth_types[key] = pid
            return pid
        return self.w.type_id(t)

    def _lower_unary(self, e: UnaryOp, out: list[str], temps: list) -> "_ExprResult":
        if e.op in ("++", "--"):
            return self._lower_inc_dec(e, out, temps)
        if e.op == "*":
            return self._lower_deref(e, out, temps)
        if e.op == "&":
            return self._lower_addr_of(e, out, temps)
        if e.op in ("-", "~", "+"):
            cval = self._const_int_value(e)
            if cval is not None:
                t = self._expr_type(e)
                if isinstance(t, IntType):
                    return self._lower_const_int_value(
                        cval, self._literal_prefix_for(t), self.w.base_type_id(t)
                    )
        operand_type = self._expr_type(e.operand)
        if isinstance(operand_type, IntType) and operand_type.nbytes < 2:
            promoted_id = 3 if not operand_type.signed else 2
        elif isinstance(operand_type, IntType) and operand_type.nbytes == 2:
            if operand_type.signed:
                promoted_id = TYPE_INT
            else:
                promoted_id = TYPE_UINT
        elif isinstance(operand_type, IntType) and operand_type.nbytes == 4:
            promoted_id = TYPE_U32 if not operand_type.signed else TYPE_S32
        else:
            promoted_id = TYPE_INT
        if e.op == "+":
            return self._lower_expr(e.operand, out, temps)
        if e.op == "-":
            tid = self._alloc(out, promoted_id)
            operand = self._lower_expr(e.operand, out, temps)
            op_id = (self.w.base_type_id(operand_type)
                     if isinstance(operand_type, IntType)
                     else (self.w.type_id(operand_type) if operand_type else None))
            if op_id != promoted_id and not isinstance(e.operand, IntLiteral):
                load_tid = self._alloc(out, promoted_id)
                out.append(f"=,T{load_tid},{operand.value},T{load_tid}\n")
                out.append(f"UMINUS,T{load_tid},,T{tid}\n")
            else:
                out.append(f"UMINUS,{operand.value},,T{tid}\n")
            return _ExprResult(value=f"T{tid}", type_tag=f"T{tid}")
        if e.op == "~":
            if isinstance(e.operand, IntLiteral):
                folded = (~e.operand.value) & 0xFFFF
                return _ExprResult(value=f"#U{folded}", type_tag="T1")
            result_tid = self._alloc(out, promoted_id)
            operand = self._lower_expr(e.operand, out, temps)
            op_id = self.w.type_id(operand_type) if operand_type else None
            if op_id != promoted_id and not isinstance(e.operand, IntLiteral):
                load_tid = self._alloc(out, promoted_id)
                out.append(f"=,T{load_tid},{operand.value},T{load_tid}\n")
                out.append(f"~,T{load_tid},,T{result_tid}\n")
            else:
                out.append(f"~,{operand.value},,T{result_tid}\n")
            return _ExprResult(value=f"T{result_tid}", type_tag=f"T{result_tid}")
        if e.op == "!":
            if not _genv("V2_NO_PLIE_NON_CONSTANTE"):
                _cv = self._const_int_value(e.operand)
                if _cv is not None:
                    return _ExprResult(value=f"#{int(not _cv)}", type_tag="T1")
            tid = self._alloc(out, 16)
            operand = self._lower_expr(e.operand, out, temps)
            zero_prefix = self._zero_prefix_for(e.operand)
            out.append(f"==,{operand.value},{zero_prefix}0,T{tid}\n")
            return _ExprResult(value=f"T{tid}", type_tag=f"T{tid}")
        raise CodegenError(f"unsupported unary op {e.op}")

    def _inc_one_literal(self, t: Optional[Type]) -> str:
        if isinstance(t, PtrType) and t.target is not None \
                and not _genv("V2_NO_PAS_PTR_INCDEC"):
            return f"#LU{(self.w.sizeof_type(t.target) or 1) & 0xFFFFFFFF}"
        if isinstance(t, IntType):
            if t.nbytes == 4 and not t.signed:
                return "#LU1"
            if t.nbytes == 4:
                return "#L1"
            if t.nbytes == 2 and not t.signed:
                return "#U1"
            return "#1"
        return "#U1"

    def _lower_inc_dec(self, e: UnaryOp, out: list[str], temps: list) -> "_ExprResult":
        op = "+=" if e.op == "++" else "-="
        target = e.operand
        if isinstance(target, MemberAccess):
            struct = self._struct_of_member(target)
            if struct is not None and struct.fields:
                info = self._find_struct_field(struct, target.field)
                if info is not None:
                    field_decl, offset = info
                    field_type = field_decl.type
                    base_tag_id = self.w.base_type_id(field_type)
                    field_type_id = self.w.type_id(field_type)
                    wrapper_id = self.w.get_field_ptr_wrapper(field_type_id)
                    if wrapper_id is None:
                        wrapper_id = self.w.type_id(PtrType(target=field_type))
                    one_lit = self._inc_one_literal(field_type)
                    if not self._t1_allocated:
                        self._t1_allocated = True
                    if e.postfix:
                        old_tid = self._alloc(out, base_tag_id)
                        ptr_tid = self._alloc(out, wrapper_id)
                        base_ref = self._member_base_ref(target, out, temps)
                        out.append(f"+,{base_ref},#LU{offset},T{ptr_tid}\n")
                        out.append(f"=,T{old_tid},*T{ptr_tid},T{old_tid}\n")
                        diff_tid = self._alloc(out, base_tag_id)
                        out.append(f"{op},*T{ptr_tid},{one_lit},T{diff_tid}\n")
                        return _ExprResult(value=f"T{old_tid}", type_tag=f"T{old_tid}")
                    diff_tid = self._alloc(out, base_tag_id)
                    ptr_tid = self._alloc(out, wrapper_id)
                    base_ref = self._member_base_ref(target, out, temps)
                    out.append(f"+,{base_ref},#LU{offset},T{ptr_tid}\n")
                    out.append(f"{op},*T{ptr_tid},{one_lit},T{diff_tid}\n")
                    return _ExprResult(value=f"*T{ptr_tid}", type_tag=f"T{diff_tid}")
        if isinstance(target, ArrayIndex):
            arr_type = self._expr_type(target.array)
            if isinstance(arr_type, (ArrayType, PtrType)):
                elem_type = (arr_type.element if isinstance(arr_type, ArrayType)
                             else arr_type.target)
                base_tag_id = self.w.base_type_id(elem_type)
                one_lit = self._inc_one_literal(elem_type)
                if not self._t1_allocated:
                    self._t1_allocated = True
                if e.postfix:
                    old_tid = self._alloc(out, base_tag_id)
                    elem_ref = (self._lower_pointer_index_ref(target, arr_type, out, temps)
                                    if isinstance(arr_type, PtrType) else
                                    self._lower_array_element_ref(target, out, temps))
                    out.append(f"=,T{old_tid},{elem_ref},T{old_tid}\n")
                    diff_tid = self._alloc(out, base_tag_id)
                    out.append(f"{op},{elem_ref},{one_lit},T{diff_tid}\n")
                    return _ExprResult(value=f"T{old_tid}", type_tag=f"T{old_tid}")
                diff_tid = self._alloc(out, base_tag_id)
                elem_ref = (self._lower_pointer_index_ref(target, arr_type, out, temps)
                            if isinstance(arr_type, PtrType) else
                            self._lower_array_element_ref(target, out, temps))
                out.append(f"{op},{elem_ref},{one_lit},T{diff_tid}\n")
                return _ExprResult(value=elem_ref, type_tag=f"T{diff_tid}")
        if isinstance(target, UnaryOp) and target.op == "*":
            ptr_type = self._expr_type(target.operand)
            pointee = ptr_type.target if isinstance(ptr_type, PtrType) else None
            val_type_id = self.w.type_id(pointee) if pointee is not None else TYPE_U16
            one_lit = self._inc_one_literal(pointee)
            if e.postfix:
                old_tid = self._alloc(out, val_type_id)
                lv = self._lower_deref(target, out, temps)
                out.append(f"=,T{old_tid},{lv.value},T{old_tid}\n")
                diff_tid = self._alloc(out, val_type_id)
                out.append(f"{op},{lv.value},{one_lit},T{diff_tid}\n")
                return _ExprResult(value=f"T{old_tid}", type_tag=f"T{old_tid}")
            diff_tid = self._alloc(out, val_type_id)
            lv = self._lower_deref(target, out, temps)
            out.append(f"{op},{lv.value},{one_lit},T{diff_tid}\n")
            return _ExprResult(value=f"T{diff_tid}", type_tag=f"T{diff_tid}")
        if not isinstance(target, Identifier):
            raise CodegenError(f"unsupported {e.op} target {type(target).__name__}")
        sym = getattr(target, "_sym", None) or self.symtab.lookup(target.name)
        if sym is None:
            raise CodegenError(f"unresolved {e.op} target '{target.name}'")
        ref = self._symbol_ref(sym)
        type_id = self.w.base_type_id(sym.type) if sym.type else TYPE_U16
        if e.postfix:
            old_tid = self._alloc(out, type_id)
            out.append(f"=,T{old_tid},{ref},T{old_tid}\n")
            diff_tid = self._alloc(out, type_id)
            if isinstance(sym.type, IntType):
                if sym.type.nbytes == 4 and not sym.type.signed:
                    one_lit = "#LU1"
                elif sym.type.nbytes == 4:
                    one_lit = "#L1"
                elif sym.type.nbytes == 2 and not sym.type.signed:
                    one_lit = "#U1"
                else:
                    one_lit = "#1"
            elif isinstance(sym.type, PtrType) and self.w.sizeof_type(sym.type) == 4:
                esz = (self.w.sizeof_type(sym.type.target) or 1) if sym.type.target is not None else 1
                one_lit = f"#LU{esz}"
            else:
                one_lit = "#U1"
            out.append(f"{op},{ref},{one_lit},T{diff_tid}\n")
            return _ExprResult(value=f"T{old_tid}", type_tag=f"T{old_tid}")
        else:
            diff_tid = self._alloc(out, type_id)
            if isinstance(sym.type, IntType):
                if sym.type.nbytes == 4 and not sym.type.signed:
                    one_lit = "#LU1"
                elif sym.type.nbytes == 4:
                    one_lit = "#L1"
                elif sym.type.nbytes == 2 and not sym.type.signed:
                    one_lit = "#U1"
                else:
                    one_lit = "#1"
            elif isinstance(sym.type, PtrType) and self.w.sizeof_type(sym.type) == 4:
                esz = (self.w.sizeof_type(sym.type.target) or 1) if sym.type.target is not None else 1
                one_lit = f"#LU{esz}"
            else:
                one_lit = "#U1"
            out.append(f"{op},{ref},{one_lit},T{diff_tid}\n")
            return _ExprResult(value=ref, type_tag=f"T{diff_tid}")

    def _lower_deref(self, e: UnaryOp, out: list[str], temps: list) -> "_ExprResult":
        ptr_res = self._lower_expr(e.operand, out, temps)
        if ptr_res.value == ptr_res.type_tag:
            return _ExprResult(value=f"*{ptr_res.value}", type_tag=ptr_res.type_tag)
        operand_type = self._expr_type(e.operand)
        ptr_type_id = self._value_type_id(operand_type, out) if operand_type else TYPE_UINT
        tid = self._alloc(out, ptr_type_id)
        out.append(f"=,T{tid},{ptr_res.value},T{tid}\n")
        return _ExprResult(value=f"*T{tid}", type_tag=f"T{tid}")

    def _lower_addr_of(self, e: UnaryOp, out: list[str], temps: list) -> "_ExprResult":
        if isinstance(e.operand, UnaryOp) and e.operand.op == "*":
            return self._lower_expr(e.operand.operand, out, temps)
        if isinstance(e.operand, ArrayIndex):
            indexed = self._lower_expr(e.operand, out, temps)
            if indexed.value.startswith("*"):
                return _ExprResult(value=indexed.value[1:], type_tag=indexed.type_tag)
        if isinstance(e.operand, MemberAccess):
            if isinstance(self._expr_type(e.operand), ArrayType):
                prep = self._prepare_member_ptr(e.operand, out, temps)
                if prep is not None:
                    ptr_tid, base_ref, offset = prep
                    out.append(f"+,{base_ref},#LU{offset},T{ptr_tid}\n")
                    return _ExprResult(value=f"T{ptr_tid}",
                                       type_tag=f"T{ptr_tid}")
            m = self._lower_expr(e.operand, out, temps)
            if m.value.startswith("*"):
                return _ExprResult(value=m.value[1:], type_tag=m.type_tag)
        if isinstance(e.operand, Identifier):
            arr_t = self._expr_type(e.operand)
            if isinstance(arr_t, ArrayType):
                sym = getattr(e.operand, "_sym", None) \
                    or self.symtab.lookup(e.operand.name)
                if sym is not None:
                    addr_type_id = self.w.type_id(PtrType(target=arr_t))
                    tid = self._alloc(out, addr_type_id)
                    out.append(f"ADDR,{self._symbol_ref(sym)},,T{tid}\n")
                    return _ExprResult(value=f"T{tid}", type_tag=f"T{tid}")
        operand_type = self._expr_type(e.operand)
        if operand_type is not None:
            target = operand_type
            if (isinstance(operand_type, IntType)
                    and getattr(operand_type, "typedef_alias", None)
                    and not (getattr(operand_type, "qualifiers", frozenset())
                             & {"volatile", "const"})):
                target = copy.copy(operand_type)
                target.typedef_alias = None
            addr_type_id = self.w.type_id(PtrType(target=target))
        else:
            addr_type_id = TYPE_UINT
        tid = self._alloc(out, addr_type_id)
        operand_res = self._lower_expr(e.operand, out, temps)
        out.append(f"ADDR,{operand_res.value},,T{tid}\n")
        return _ExprResult(value=f"T{tid}", type_tag=f"T{tid}")

    def _lower_call(self, e: Call, out: list[str], temps: list) -> "_ExprResult":
        if not isinstance(e.func, Identifier):
            return self._lower_indirect_call(e, out, temps)
        fname = e.func.name
        sym = getattr(e.func, "_sym", None) or self.symtab.lookup(fname)
        if sym is not None and (
                (isinstance(sym.type, FunctionType)
                 and getattr(sym.type, "_est_pointeur", False))
                or (isinstance(sym.type, TypedefRef)
                    and self._est_ptr_fonction(sym.type))):
            return self._lower_indirect_call(e, out, temps)
        result_type_id = TYPE_UINT
        if sym is not None and isinstance(sym.type, FunctionType):
            result_type_id = self.w.type_id(sym.type.return_type)
        if id(e) in self._implicit_decl_at:
            impl_id = self.w.next_decl_id()
            out.append(f'\t{impl_id},x,"",c,{TYPE_INT},-1\n')
            out.append(f'\t@_{fname},"{fname}",{impl_id},6,1,3,0\n')
            file_id = self.w.next_decl_id()
            out.append(f'\t{file_id},x,"",c,{TYPE_INT},-1\n')
            out.append(f"\t{self.w.next_decl_id()},p,{file_id},1\n")
            self._fn_declared.add(fname)
            result_type_id = TYPE_INT
        preemitted: list = []
        for arg in e.args:
            if isinstance(arg, StringLiteral):
                self._preemitted_strings[id(arg)] = self._emit_string_static(arg, out)
                preemitted.append(id(arg))
            elif isinstance(arg, Conditional):
                for br in (arg.then_val, arg.else_val):
                    if isinstance(br, StringLiteral):
                        self._preemitted_strings[id(br)] = self._emit_string_static(br, out)
                        preemitted.append(id(br))
        _ret_agg = (sym.type.return_type
                    if (sym is not None and isinstance(sym.type, FunctionType)
                        and self._agregat_param_cache(sym.type.return_type))
                    else None)
        _agg_dest = None
        if _ret_agg is not None and getattr(self, "_agg_dest_pour", None) is not None \
                and self._agg_dest_pour[0] == id(e):
            _agg_dest = self._agg_dest_pour[1]
            self._agg_dest_pour = None
        _agg_buf = (self._alloc(out, self.w.type_id(_ret_agg))
                    if _ret_agg is not None and _agg_dest is None else None)
        result_tid = self._alloc(out, result_type_id)
        formal_types: list = []
        if sym is not None and isinstance(sym.type, FunctionType):
            formal_types = [p.type for p in sym.type.params]
        for i in range(len(e.args) - 1, -1, -1):
            arg = e.args[i]
            formal = formal_types[i] if i < len(formal_types) else None
            if isinstance(formal, FunctionType) \
                    and not _genv("V2_NO_LITTERAL_ARG_FONCTION") \
                    and (isinstance(arg, IntLiteral)
                         or (self._is_literal_only_const(arg)
                             and self._const_int_value(arg) is not None)):
                formal = PtrType(target=formal)
            decay_src = arg
            decay_at = self._expr_type(arg)
            if isinstance(arg, Cast) and isinstance(arg.target_type, PtrType):
                inner = self._expr_type(arg.operand)
                if isinstance(inner, ArrayType):
                    decay_src, decay_at = arg.operand, inner
            if (isinstance(arg, Identifier)
                    and arg.name in self._params
                    and isinstance(decay_at, ArrayType)):
                out.append(f"CARG,P{self._params[arg.name]}\n")
                continue
            member_decay = (isinstance(decay_src, MemberAccess)
                            and isinstance(decay_at, ArrayType))
            elem_qualified = (isinstance(decay_at, ArrayType)
                              and bool(getattr(decay_at.element, "qualifiers",
                                               frozenset()) & {"const", "volatile"}))
            if (isinstance(decay_at, ArrayType)
                    and isinstance(decay_at.element, IntType)
                    and not elem_qualified
                    and formal is not None
                    and (not isinstance(decay_src, MemberAccess) or member_decay)):
                formal_id = self.w.type_id(formal)
                bare_elem = copy.copy(decay_at.element)
                setattr(bare_elem, "typedef_alias", None)
                builtin_ptr_id = self.w.type_id(PtrType(target=bare_elem))
                fld = None
                if member_decay:
                    st = self._struct_of_member(decay_src)
                    fld = (self._find_struct_field(st, decay_src.field)
                           if st and st.fields else None)
                if (18 <= builtin_ptr_id <= 25 and formal_id != builtin_ptr_id
                        and (not member_decay or fld is not None)):
                    copy_tid = self._alloc(out, formal_id)
                    decay_tid = self._alloc(out, builtin_ptr_id)
                    if member_decay:
                        _fdecl, off = fld
                        base = self._obj_base_ref(decay_src.obj, decay_src.arrow,
                                                  out, temps)
                        out.append(f"+,{base},#LU{off},T{decay_tid}\n")
                    else:
                        base_ref = self._lvalue_ref(decay_src, out, temps)
                        out.append(f"ADDR,{base_ref},,T{decay_tid}\n")
                    out.append(f"=,T{copy_tid},T{decay_tid},T{copy_tid}\n")
                    out.append(f"CARG,T{copy_tid}\n")
                    continue
            if (isinstance(decay_at, ArrayType)
                    and isinstance(decay_at.element, IntType)
                    and isinstance(decay_src, Identifier)
                    and formal is not None and isinstance(formal, PtrType)):
                formal_id = self.w.type_id(formal)
                decay_ptr_id = self.w.type_id(PtrType(target=decay_at.element))
                if decay_ptr_id != formal_id:
                    copy_tid = self._alloc(out, formal_id)
                    decay_tid = self._alloc(out, decay_ptr_id)
                    base_ref = self._lvalue_ref(decay_src, out, temps)
                    out.append(f"ADDR,{base_ref},,T{decay_tid}\n")
                    out.append(f"=,T{copy_tid},T{decay_tid},T{copy_tid}\n")
                    out.append(f"CARG,T{copy_tid}\n")
                    continue
            if (isinstance(arg, UnaryOp) and arg.op == "&"
                    and isinstance(arg.operand, Identifier)
                    and formal is not None and isinstance(formal, PtrType)
                    and isinstance(formal.target, (StructType, UnionType))):
                _ot = self._expr_type(arg.operand)
                if isinstance(_ot, (StructType, UnionType)):
                    formal_id = self.w.type_id(formal)
                    addr_id = self.w.emit_user_ptr_wrapper(self.w.type_id(_ot))
                    if formal_id != addr_id:
                        copy_tid = self._alloc(out, formal_id)
                        addr_tid = self._alloc(out, addr_id)
                        ref = self._lvalue_ref(arg.operand, out, temps)
                        out.append(f"ADDR,{ref},,T{addr_tid}\n")
                        out.append(f"=,T{copy_tid},T{addr_tid},T{copy_tid}\n")
                        out.append(f"CARG,T{copy_tid}\n")
                        continue
            if (isinstance(arg, UnaryOp) and arg.op == "&"
                    and isinstance(arg.operand, ArrayIndex)
                    and formal is not None and isinstance(formal, PtrType)):
                _at = self._expr_type(arg.operand.array)
                _elem = _at.element if isinstance(_at, ArrayType) else None
                formal_id = self.w.type_id(formal)
                addr_id = (self._array_elem_ptr_type_id(_elem)
                           if _elem is not None else None)
                if addr_id is not None and formal_id != addr_id:
                    copy_tid = self._alloc(out, formal_id)
                    addr_val = self._lower_addr_of(arg, out, temps)
                    out.append(f"=,T{copy_tid},{addr_val.value},T{copy_tid}\n")
                    out.append(f"CARG,T{copy_tid}\n")
                    continue
            if (not isinstance(arg, IntLiteral)
                    and self._is_literal_only_const(arg)
                    and self._const_int_value(arg) is not None):
                cv = self._const_int_value(arg)
                if formal is not None:
                    prefix = ("#LU" if isinstance(formal, PtrType)
                              else self._literal_prefix_for(formal))
                else:
                    prefix = self._literal_prefix_for(self._expr_type(arg))
                if prefix == "#U":
                    cv &= 0xFFFF
                elif prefix == "#LU":
                    cv &= 0xFFFFFFFF
                out.append(f"CARG,{prefix}{cv}\n")
                continue
            copy_type_id = self._arg_copy_type(arg, formal)
            if copy_type_id is not None:
                copy_tid = self._alloc(out, copy_type_id)
                if (copy_type_id in (TYPE_U8, TYPE_S8)
                        and isinstance(arg, BinaryOp)
                        and self._is_byte_expressible(arg)):
                    arg_val = self._lower_binop(
                        arg, out, temps, force_promoted_type_id=copy_type_id)
                elif self._byte_binop_promoted_to_wider(arg, formal) \
                        and not self._copie_octet_formel_16(arg, formal):
                    arg_val = self._lower_binop(
                        arg, out, temps, force_promoted_type_id=TYPE_INT)
                else:
                    arg_val = self._lower_call_arg(arg, out, temps)
                out.append(f"=,T{copy_tid},{arg_val.value},T{copy_tid}\n")
                out.append(f"CARG,T{copy_tid}\n")
            elif isinstance(arg, IntLiteral) and formal is not None:
                prefix = ("#LU" if isinstance(formal, PtrType)
                          else self._literal_prefix_for(formal))
                lit = self._lower_int_lit(arg, force_prefix=prefix)
                if isinstance(formal, IntType) and formal.nbytes <= 2 \
                        and not _genv("V2_NO_LITTERAL_ARG_ETROIT"):
                    lit = self._lower_const_int_value(
                        arg.value, prefix, self.w.base_type_id(formal))
                out.append(f"CARG,{lit.value}\n")
            elif (isinstance(arg, Cast) and isinstance(arg.target_type, PtrType)
                    and self._const_int_value(arg.operand) is not None):
                cv = self._const_int_value(arg.operand)
                out.append(f"CARG,#LU{cv & 0xFFFFFFFF}\n")
            elif self._is_function_name(arg) \
                    and not _genv("V2_NO_ARG_FONCTION_ADDR"):
                fn_type = self._expr_type(arg)
                addr_tid = self._alloc(out, self.w.type_id(PtrType(target=fn_type)))
                out.append(f"ADDR,@_{arg.name},,T{addr_tid}\n")
                out.append(f"CARG,T{addr_tid}\n")
            else:
                arg_val = self._lower_call_arg(
                    self._unwrap_redundant_call_arg_cast(arg, formal), out, temps
                )
                out.append(f"CARG,{arg_val.value}\n")
        if _agg_buf is not None:
            _pid = self._alloc(out, self.w.type_id(PtrType(target=_ret_agg)))
            out.append(f"ADDR,T{_agg_buf},,T{_pid}\n")
            out.append(f"CARG,T{_pid}\n")
            self._call_agg_buf[id(e)] = (_agg_buf, _ret_agg)
        _agg_adr = None
        if _agg_dest is not None:
            if _agg_dest == "P1":
                _agg_adr = "P1"
            else:
                _agg_adr = self._lower_expr(
                    UnaryOp(line=e.line, col=e.col, op="&", operand=_agg_dest),
                    out, temps).value
            out.append(f"CARG,{_agg_adr}\n")
        nbytes = (4 if (_agg_buf is not None or _agg_adr is not None) else 0) + sum(
            self._arg_width(arg, formal_types[i] if i < len(formal_types) else None)
            for i, arg in enumerate(e.args)
        )
        out.append(f"CCALL,@_{fname},#{nbytes},T{result_tid}\n")
        if _agg_adr is not None:
            for k in preemitted:
                self._preemitted_strings.pop(k, None)
            return _ExprResult(value=_agg_adr, type_tag=f"T{result_tid}")
        if _agg_buf is not None:
            _aid = self._alloc(out, self.w.type_id(PtrType(target=_ret_agg)))
            out.append(f"ADDR,T{_agg_buf},,T{_aid}\n")
            for k in preemitted:
                self._preemitted_strings.pop(k, None)
            return _ExprResult(value=f"T{_aid}", type_tag=f"T{result_tid}")
        for k in preemitted:
            self._preemitted_strings.pop(k, None)
        return _ExprResult(value=f"T{result_tid}", type_tag=f"T{result_tid}")

    def _lower_indirect_call(self, e: Call, out: list[str],
                             temps: list) -> "_ExprResult":
        _deref_fn = 0
        if not _genv("V2_NO_APPEL_DEREF_FONCTION"):
            _f = e.func
            while isinstance(_f, UnaryOp) and _f.op == "*" and not _f.postfix:
                _ot = self._expr_type(_f.operand)
                for _ in range(8):
                    if isinstance(_ot, TypedefRef):
                        _ot = getattr(self.symtab.lookup(_ot.name), "type", None)
                        continue
                    break
                if not (isinstance(_ot, FunctionType)
                        or (isinstance(_ot, PtrType) and isinstance(_ot.target, FunctionType))):
                    break
                _f = _f.operand
                _deref_fn += 1
        ct = self._expr_type(e.func) if not _deref_fn else self._expr_type(_f)
        fn_type = None
        if isinstance(ct, FunctionType):
            fn_type = ct
        elif isinstance(ct, PtrType) and isinstance(ct.target, FunctionType):
            fn_type = ct.target
        if fn_type is not None:
            ret = fn_type.return_type
            result_type_id = (self.w.type_id(ret.target)
                              if isinstance(ret, PtrType) else self.w.type_id(ret))
        else:
            result_type_id = TYPE_VOID
        result_tid = self._alloc(out, result_type_id)
        callee_holder_tid: Optional[int] = None
        if isinstance(e.func, MemberAccess):
            holder_wrapper = self._member_ptr_wrapper_id(e.func)
            if holder_wrapper is not None:
                callee_holder_tid = self._alloc(out, holder_wrapper)
        formal_types = [p.type for p in fn_type.params] if fn_type else []
        for i in range(len(e.args) - 1, -1, -1):
            arg = e.args[i]
            formal = formal_types[i] if i < len(formal_types) else None
            copy_type_id = self._arg_copy_type(arg, formal)
            if copy_type_id is not None:
                copy_tid = self._alloc(out, copy_type_id)
                if (copy_type_id in (TYPE_U8, TYPE_S8)
                        and isinstance(arg, BinaryOp)
                        and self._is_byte_expressible(arg)):
                    arg_val = self._lower_binop(
                        arg, out, temps, force_promoted_type_id=copy_type_id)
                else:
                    arg_val = self._lower_call_arg(arg, out, temps)
                out.append(f"=,T{copy_tid},{arg_val.value},T{copy_tid}\n")
                out.append(f"CARG,T{copy_tid}\n")
            elif isinstance(arg, IntLiteral) and formal is not None:
                lit = self._lower_int_lit(arg, force_prefix=self._literal_prefix_for(formal))
                out.append(f"CARG,{lit.value}\n")
            else:
                arg_val = self._lower_call_arg(
                    self._unwrap_redundant_call_arg_cast(arg, formal), out, temps
                )
                out.append(f"CARG,{arg_val.value}\n")
        nbytes = sum(self._arg_width(arg) for arg in e.args)
        if callee_holder_tid is not None:
            prepared = self._prepare_member_ptr(
                e.func, out, temps, preassigned_ptr_tid=callee_holder_tid
            )
            if prepared is not None:
                _, base_ref, offset = prepared
                out.append(f"+,{base_ref},#LU{offset},T{callee_holder_tid}\n")
                callee_val = f"*T{callee_holder_tid}"
            else:
                callee_val = self._lower_expr(e.func, out, temps).value
        else:
            callee_val = self._lower_expr(e.func, out, temps).value
        if _deref_fn and callee_val.startswith("*"):
            callee_val = callee_val[1:]
        out.append(f"CCALP,{callee_val},#{nbytes},T{result_tid}\n")
        return _ExprResult(value=f"T{result_tid}", type_tag=f"T{result_tid}")

    def _arg_type(self, arg: Expr) -> Optional[Type]:
        if isinstance(arg, MemberAccess):
            struct = self._struct_of_member(arg)
            if struct is not None and struct.fields:
                info = self._find_struct_field(struct, arg.field)
                if info is not None:
                    return info[0].type
            return None
        if isinstance(arg, UnaryOp):
            if arg.op == "*":
                pt = self._expr_type(arg.operand)
                return pt.target if isinstance(pt, PtrType) else None
            if arg.op == "&":
                ot = self._expr_type(arg.operand)
                return PtrType(target=ot) if ot is not None else None
        t = self._expr_type(arg)
        if t is None and isinstance(arg, BinaryOp) and arg.op in ("+", "-"):
            for side, other in ((arg.left, arg.right), (arg.right, arg.left)):
                st = self._expr_type(side)
                if isinstance(st, ArrayType):
                    st = PtrType(target=st.element)
                if isinstance(st, PtrType):
                    ot = self._expr_type(other)
                    if arg.op == "-" and isinstance(ot, (PtrType, ArrayType)):
                        return None
                    return st
        if isinstance(t, ArrayType):
            return PtrType(target=t.element)
        return t

    def _lower_call_arg(self, arg: Expr, out: list[str], temps: list) -> "_ExprResult":
        arg_type = self._expr_type(arg)
        if isinstance(arg_type, ArrayType):
            return self._lower_array_decay(arg, arg_type, out, temps)
        return self._lower_expr(arg, out, temps)

    def _unwrap_redundant_call_arg_cast(self, arg: Expr, formal: Optional[Type]) -> Expr:
        if not (isinstance(arg, Cast) and formal is not None):
            return arg
        operand_type = self._arg_type(arg.operand)
        if operand_type is None:
            return arg
        if self.w.type_id(arg.target_type) != self.w.type_id(formal):
            return arg
        if self.w.type_id(operand_type) != self.w.type_id(formal):
            return arg
        return arg.operand

    def _lower_array_decay(
        self,
        arg: Expr,
        arg_type: ArrayType,
        out: list[str],
        temps: list,
    ) -> "_ExprResult":
        ptr_type_id = self.w.type_id(PtrType(target=arg_type.element))
        if isinstance(arg, MemberAccess):
            tid = self._alloc(out, ptr_type_id)
            prep = self._prepare_member_ptr(arg, out, temps, preassigned_ptr_tid=tid)
            if prep is not None:
                _, base_ref, offset = prep
                out.append(f"+,{base_ref},#LU{offset},T{tid}\n")
                return _ExprResult(value=f"T{tid}", type_tag=f"T{tid}")
        tid = self._alloc(out, ptr_type_id)
        base_ref = self._lvalue_ref(arg, out, temps)
        out.append(f"ADDR,{base_ref},,T{tid}\n")
        return _ExprResult(value=f"T{tid}", type_tag=f"T{tid}")

    def _arbre_octet_xo(self, e: Expr) -> bool:
        _ci = _genv("V2_NO_ARBRE_OCTET_XO", "")
        if _ci == "1" or (_ci and getattr(self, "_current_fn_name", None) in _ci.split(",")):
            return False
        return (isinstance(e, BinaryOp) and self._const_int_value(e) is None
                and self._feuilles_octet_xo(e))

    def _feuilles_octet_xo(self, e: Expr) -> bool:
        if isinstance(e, IntLiteral):
            return e.suffix.upper() in ("", "U") and 0 <= e.value <= 255
        if isinstance(e, Cast):
            return isinstance(e.target_type, IntType) and e.target_type.nbytes == 1
        cval = self._const_int_value(e)
        if cval is not None:
            return not isinstance(e, BinaryOp) and -128 <= cval <= 255
        if isinstance(e, Cast):
            return isinstance(e.target_type, IntType) and e.target_type.nbytes == 1
        if isinstance(e, BinaryOp):
            return (e.op in self._BYTE_CAST_OPS
                    and self._feuilles_octet_xo(e.left)
                    and self._feuilles_octet_xo(e.right))
        t = self._expr_type(e)
        return isinstance(t, IntType) and t.nbytes == 1

    def _compte_32(self, e: Expr) -> bool:
        t = self._expr_type(e)
        return isinstance(t, IntType) and t.nbytes == 4 and self._expr_sans_effet(e)

    def _octet_survit_xo(self, e: Expr) -> bool:
        if not isinstance(e, BinaryOp) or _genv("V2_NO_OCTET_SURVIT_XO"):
            return False
        if self._arbre_octet_xo(e):
            return True
        if e.op in ("<<", ">>"):
            _compte_ok = self._is_byte_expressible(e.right) or (
                self._compte_32(e.right)
                and not _genv("V2_NO_DECALAGE_COMPTE_HORS_TYPE"))
            if not _compte_ok and isinstance(self._expr_type(e.right), IntType) \
                    and not _genv("V2_NO_DECALAGE_COMPTE_QUELCONQUE"):
                _compte_ok = True
            return self._is_byte_expressible(e.left) and _compte_ok
        return self._is_byte_expressible(e)

    def _copie_octet_formel_16(self, arg: Expr, formal: Optional[Type]) -> bool:
        return (isinstance(arg, BinaryOp) and isinstance(formal, IntType)
                and formal.nbytes == 2
                and (self._is_byte_expressible(arg) or self._arbre_octet_xo(arg))
                and not _genv("V2_NO_COPIE_OCTET_FORMEL_16"))

    def _octet_vers_formel_32(self, arg: Expr, formal: Optional[Type]) -> bool:
        return (isinstance(arg, BinaryOp) and isinstance(formal, IntType)
                and formal.nbytes == 4
                and (self._is_byte_expressible(arg) or self._arbre_octet_xo(arg))
                and not _genv("V2_NO_OCTET_VERS_FORMEL_32"))

    def _byte_binop_promoted_to_wider(self, arg: Expr,
                                      formal: Optional[Type]) -> bool:
        if not (isinstance(arg, BinaryOp) and self._is_byte_expressible(arg)
                and isinstance(formal, IntType) and formal.nbytes == 2):
            return False
        gauche, droite = arg.left, arg.right
        return (isinstance(gauche, Identifier)
                and isinstance(droite, IntLiteral)) \
            or (isinstance(droite, Identifier)
                and isinstance(gauche, IntLiteral))

    def _arg_copy_type(self, arg: Expr, formal: Optional[Type]) -> Optional[int]:
        if isinstance(arg, IntLiteral):
            return None
        if (isinstance(arg, MemberAccess)
                and "const" in self._member_container_quals(arg)):
            at0 = self._arg_type(arg)
            if isinstance(at0, IntType) and at0.nbytes == 1:
                return None
        if isinstance(arg, Identifier):
            at_id = self._arg_type(arg)
            if (isinstance(at_id, IntType) and at_id.nbytes == 1
                    and "const" in getattr(at_id, "qualifiers", frozenset())):
                return None
        if (isinstance(arg, BinaryOp) and self._is_byte_expressible(arg)
                and isinstance(formal, IntType) and formal.nbytes == 1):
            return TYPE_S8 if formal.signed else TYPE_U8
        if self._copie_octet_formel_16(arg, formal):
            return self.w.base_type_id(formal)
        if (self._byte_binop_promoted_to_wider(arg, formal)):
            return self.w.base_type_id(formal)
        if self._octet_vers_formel_32(arg, formal):
            return self.w.base_type_id(formal)
        at = self._arg_type(arg)
        if at is None and isinstance(arg, Conditional) and isinstance(formal, IntType) \
                and not _genv("V2_NO_ARG_TERNAIRE_FORMEL"):
            _ct = _TYPE_ID_TO_TYPE.get(self._conditional_result_type_id(arg))
            if isinstance(_ct, IntType) and _ct.nbytes != formal.nbytes \
                    and 4 in (_ct.nbytes, formal.nbytes):
                at = _ct
        arg_is_byte = isinstance(at, IntType) and at.nbytes == 1
        if formal is None:
            return TYPE_INT if arg_is_byte else None
        fid = self.w.type_id(formal)
        if arg_is_byte:
            if isinstance(formal, IntType) and formal.nbytes == 1:
                return TYPE_INT
            if isinstance(formal, IntType):
                return self.w.base_type_id(formal)
            return fid
        if isinstance(arg, BinaryOp) and at is not None and self.w.type_id(at) != fid:
            if isinstance(formal, IntType):
                return self.w.base_type_id(formal)
            return fid
        if isinstance(formal, IntType) and isinstance(at, IntType) \
                and at.nbytes > formal.nbytes \
                and not _genv("V2_NO_COPIE_ARG_ETROITE"):
            return self.w.base_type_id(formal)
        if isinstance(formal, IntType) and isinstance(at, IntType) \
                and 1 < at.nbytes < formal.nbytes \
                and not _genv("V2_NO_COPIE_ARG_ELARGIE"):
            return self.w.base_type_id(formal)
        return None

    def _arg_width(self, arg: Expr, formal: Optional[Type] = None) -> int:
        def _resolu(t):
            if _genv("V2_NO_ARG_TYPEDEF"):
                return t
            for _ in range(8):
                if isinstance(t, TypedefRef):
                    s = self.symtab.lookup(t.name)
                    t = getattr(s, "type", None)
                    continue
                break
            return t
        formal = _resolu(formal)
        if isinstance(formal, (PtrType, ArrayType)) or (
                isinstance(formal, FunctionType)
                and not _genv("V2_NO_ARG_TYPEDEF")):
            return 4
        if isinstance(formal, IntType) and formal.nbytes == 4 \
                and not _genv("V2_NO_LARGEUR_FORMEL"):
            return 4
        if isinstance(formal, IntType) and formal.nbytes <= 2 \
                and not _genv("V2_NO_LARGEUR_COPIE_ETROITE") \
                and self._arg_copy_type(arg, formal) is not None:
            return 2
        if isinstance(formal, IntType) and formal.nbytes <= 2 \
                and isinstance(arg, IntLiteral) \
                and not _genv("V2_NO_LITTERAL_ARG_ETROIT"):
            return 2
        t = _resolu(self._arg_type(arg))
        if isinstance(t, FunctionType) and not _genv("V2_NO_ARG_TYPEDEF"):
            return 4
        if isinstance(t, (StructType, UnionType)):
            return (self.w.sizeof_type(t) + 1) & ~1
        if isinstance(t, (PtrType, ArrayType)):
            return 4
        if isinstance(t, IntType) and t.nbytes == 4:
            return 4
        return 2

    def _lower_cast(self, e: Cast, out: list[str], temps: list) -> "_ExprResult":
        target_is_volatile_ptr = (
            isinstance(e.target_type, PtrType)
            and (
                self._should_use_synthetic_volatile_type(e.target_type.target)
                or self._uses_synthetic_function_pointer_target(e.target_type.target)
            )
        )
        if target_is_volatile_ptr:
            target_type_id = self._synthetic_type_id(e.target_type, out)
        elif isinstance(e.target_type, IntType):
            target_type_id = self.w.base_type_id(e.target_type)
        else:
            target_type_id = self.w.type_id(e.target_type)
        if isinstance(e.target_type, IntType):
            cval = self._const_int_value(e)
            if cval is not None:
                return self._lower_const_int_value(
                    cval, self._literal_prefix_for(e.target_type), target_type_id
                )
        operand_type = self._expr_type(e.operand)
        if (isinstance(e.target_type, IntType)
                and e.target_type.nbytes == 1
                and isinstance(e.operand, BinaryOp)
                and e.operand.op in ("<<", ">>")
                and isinstance(self._expr_type(e.operand.left), IntType)
                and self._expr_type(e.operand.left).nbytes == 1
                and self._expr_type(e.operand.left).signed != e.target_type.signed
                and not _genv("V2_NO_CAST_SIGNE_DECALAGE_OCTET")):
            cast_tid = self._alloc(out, target_type_id)
            inner = self._lower_expr(e.operand, out, temps)
            out.append(f"=,T{cast_tid},{inner.value},T{cast_tid}\n")
            return _ExprResult(value=f"T{cast_tid}", type_tag=f"T{cast_tid}")
        if (isinstance(e.target_type, IntType)
                and e.target_type.nbytes == 1
                and isinstance(e.operand, BinaryOp)
                and (e.operand.op in ("/", "%")
                     or (e.operand.op == "*" and not _genv("V2_NO_CAST_SIGNE_MUL_OCTET")))
                and not _genv("V2_NO_CAST_SIGNE_DIV_OCTET")):
            _tg, _td = self._expr_type(e.operand.left), self._expr_type(e.operand.right)

            def _octet_binop(x, t):
                if t is None and isinstance(x, BinaryOp):
                    try:
                        tid = self._binop_promoted_type_id(x.left, x.right, x.op)
                    except Exception:
                        return None
                    if tid in (2, 3):
                        return IntType(nbytes=1, signed=(tid == 2), kind="char")
                return t
            _tg, _td = _octet_binop(e.operand.left, _tg), _octet_binop(e.operand.right, _td)
            if isinstance(_tg, IntType) and isinstance(_td, IntType) \
                    and _tg.nbytes == 1 and _td.nbytes <= 2 \
                    and (_tg.signed and _td.signed) != e.target_type.signed:
                cast_tid = self._alloc(out, target_type_id)
                inner = self._lower_expr(e.operand, out, temps)
                out.append(f"=,T{cast_tid},{inner.value},T{cast_tid}\n")
                return _ExprResult(value=f"T{cast_tid}", type_tag=f"T{cast_tid}")
        if (isinstance(e.target_type, IntType)
                and e.target_type.nbytes == 1
                and isinstance(e.operand, BinaryOp)
                and e.operand.op in self._BYTE_CAST_OPS
                and self._byte_survives_under_byte_cast(e.operand)):
            byte_id = TYPE_S8 if e.target_type.signed else TYPE_U8
            return self._lower_binop(e.operand, out, temps,
                                     force_promoted_type_id=byte_id)
        _op_q = bool(getattr(operand_type, "qualifiers", frozenset())
                     & {"const", "volatile"})
        _tg_q = bool(getattr(e.target_type, "qualifiers", frozenset())
                     & {"const", "volatile"})
        _ot = operand_type
        if isinstance(e.operand, BinaryOp) and e.operand.op in ("<<", ">>") \
                and not _genv("V2_NO_CAST_DECALAGE_TYPE_GAUCHE"):
            _lt = self._expr_type(e.operand.left)
            if isinstance(_lt, IntType) and _lt.nbytes >= 2:
                _ot = _lt
        if (
            isinstance(e.target_type, IntType)
            and isinstance(_ot, IntType)
            and _ot.nbytes == e.target_type.nbytes
            and _ot.signed == e.target_type.signed
            and _op_q == _tg_q
        ):
            if e.target_type.nbytes >= 2 and isinstance(e.operand, BinaryOp) \
                    and e.operand.op in ("<<", ">>") \
                    and isinstance(self._expr_type(e.operand.left), IntType) \
                    and self._expr_type(e.operand.left).nbytes == 1 \
                    and self._octet_survit_xo(e.operand) \
                    and not _genv("V2_NO_CAST_LARGE_DECALAGE_OCTET"):
                cast_tid = self._alloc(out, target_type_id)
                inner = self._lower_expr(e.operand, out, temps)
                out.append(f"=,T{cast_tid},{inner.value},T{cast_tid}\n")
                return _ExprResult(value=f"T{cast_tid}", type_tag=f"T{cast_tid}")
            return self._lower_expr(e.operand, out, temps)
        if (isinstance(e.operand, IntLiteral)
                and (isinstance(e.target_type, FunctionType)
                     or (isinstance(e.target_type, TypedefRef)
                         and self._est_ptr_fonction(e.target_type)))
                and not _genv("V2_NO_ARG_TYPEDEF")):
            return self._lower_int_lit(e.operand, force_prefix="#LU")
        cast_tid = self._alloc(out, target_type_id)
        if isinstance(e.operand, IntLiteral) and isinstance(e.target_type, PtrType):
            operand = self._lower_int_lit(e.operand, force_prefix="#LU")
            out.append(f"=,T{cast_tid},{operand.value},T{cast_tid}\n")
            return _ExprResult(value=f"T{cast_tid}", type_tag=f"T{cast_tid}")
        if (isinstance(e.target_type, IntType)
                and e.target_type.nbytes == 1
                and isinstance(e.operand, BinaryOp)
                and e.operand.op in ("+", "-", "*", "/", "%", "<<", ">>")):
            self._lower_binop_into_preallocated_temp_no_byte_quirk(
                e.operand, cast_tid, out, temps
            )
            return _ExprResult(value=f"T{cast_tid}", type_tag=f"T{cast_tid}")
        if isinstance(e.target_type, IntType) and isinstance(e.operand, BinaryOp):
            _op_lt = self._expr_type(e.operand.left)
            _shift_byte_lhs = (
                e.operand.op in ("<<", ">>")
                and isinstance(_op_lt, IntType) and _op_lt.nbytes == 1
            )
            if (e.target_type.nbytes >= 2 and not self._octet_survit_xo(e.operand)
                    and ((e.operand.op in ("+", "-", "*", "/", "%")
                          and self._is_byte_expressible(e.operand))
                         or _shift_byte_lhs)):
                operand = self._lower_binop(e.operand, out, temps,
                                            force_promoted_type_id=TYPE_INT)
            else:
                operand = self._lower_expr(e.operand, out, temps)
            out.append(f"=,T{cast_tid},{operand.value},T{cast_tid}\n")
            return _ExprResult(value=f"T{cast_tid}", type_tag=f"T{cast_tid}")
        if isinstance(e.target_type, IntType) and isinstance(e.operand, Cast):
            inner = self._lower_expr(e.operand, out, temps)
            out.append(f"=,T{cast_tid},{inner.value},T{cast_tid}\n")
            return _ExprResult(value=f"T{cast_tid}", type_tag=f"T{cast_tid}")
        if (isinstance(e.target_type, PtrType) and isinstance(e.operand, Cast)
                and isinstance(e.operand.target_type, IntType)
                and self._const_int_value(e.operand) is None):
            inner = self._lower_expr(e.operand, out, temps)
            out.append(f"=,T{cast_tid},{inner.value},T{cast_tid}\n")
            return _ExprResult(value=f"T{cast_tid}", type_tag=f"T{cast_tid}")
        if (isinstance(e.target_type, PtrType)
                and isinstance(e.operand, BinaryOp)
                and isinstance(operand_type, IntType)
                and operand_type.nbytes == 4):
            inner = self._lower_expr(e.operand, out, temps)
            out.append(f"=,T{cast_tid},{inner.value},T{cast_tid}\n")
            return _ExprResult(value=f"T{cast_tid}", type_tag=f"T{cast_tid}")
        self._lower_expr_into_preallocated_temp(e.operand, cast_tid, out, temps)
        return _ExprResult(value=f"T{cast_tid}", type_tag=f"T{cast_tid}")

    @property
    def _ret_tmp_id(self) -> int:
        return 1

class _ValeurAbaissee(Expr):

    def __init__(self, valeur: str, typ, line: int = 0, col: int = 0) -> None:
        self.line, self.col, self.type = line, col, typ
        self.valeur, self.typ = valeur, typ

class _ExprResult:

    __slots__ = ("value", "type_tag")

    def __init__(self, value: str, type_tag: str) -> None:
        self.value = value
        self.type_tag = type_tag

def generate(tu: TranslationUnit, symtab: SymbolTable) -> str:
    tac = Codegen(symtab).generate(tu)
    if "ADDR,*T" in tac and not _genv("V2_NO_ADDR_DEREF_COPIE"):
        tac = re.sub(r"(?m)^ADDR,\*(T\d+),,(T\d+)$", r"=,\2,\1,\2", tac)
    return tac
