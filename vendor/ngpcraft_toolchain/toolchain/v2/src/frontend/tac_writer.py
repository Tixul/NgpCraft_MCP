from __future__ import annotations

import copy
import os as _os
from dataclasses import dataclass, field
from io import StringIO
from typing import Optional

from .ast_nodes import (
    ArrayType, EnumType, FloatType, FunctionType, IntType, PtrType, StructType,
    Type, TypedefRef, UnionType, VoidType,
)

TYPE_VOID = 1
TYPE_S8 = 2
TYPE_U8 = 3
TYPE_S16 = 4
TYPE_U16 = 5
TYPE_INT = 6
TYPE_UINT = 7
TYPE_S32 = 8
TYPE_U32 = 9
TYPE_BOOL = 16
TYPE_PTR_VOID = 17
FIRST_SYNTHETIC_ID = 40000
TYPE_PTR_S8 = 18
TYPE_PTR_U8 = 19
TYPE_PTR_S16 = 20
TYPE_PTR_U16 = 21
TYPE_PTR_INT = 22
TYPE_PTR_UINT = 23
TYPE_PTR_S32 = 24
TYPE_PTR_U32 = 25
FIRST_USER_TYPE_ID = 64

class _RecordStream:

    def __init__(self, writer: "TacWriter") -> None:
        self._writer = writer

    def write(self, text: str) -> None:
        w = self._writer
        if w._body_types_on and w.in_function_body and w._body_buf is not None:
            w._body_buf.append(text)
        else:
            w._real_buf.write(text)

    def getvalue(self) -> str:
        return self._writer._real_buf.getvalue()

class TacWriter:

    def __init__(self) -> None:
        self._real_buf = StringIO()
        self._body_buf = None
        self._buf = _RecordStream(self)
        self.t_counter = 0
        self.i_counter = 0
        self.p_counter = 0
        self.block_counter = 0
        self.l_counter = 0
        self.s_counter = 0
        self.decl_id_counter = FIRST_USER_TYPE_ID - 1
        self.synthetic_decl_counter = 39999
        self.in_function_body = False
        self._body_types_on = _os.environ.get("V2_BODY_TYPES", "1") != "0"
        self._user_type_ids: dict[str, int] = {}
        self._body_type_ids: dict[str, int] = {}
        self._body_declared: set[int] = set()
        self._anchor_cache: dict[str, tuple[int, int]] = {}
        self._ptr_wrapper_cache: dict[int, int] = {}
        self._typedef_name_to_id: dict[str, int] = {}
        self._struct_tag_to_id: dict[str, int] = {}
        self._typedef_ptr_wrapper_cache: dict[int, int] = {}
        self._user_ptr_wrapper_cache: dict[int, int] = {}
        self._first_wrapper_fn_seen: bool = False
        self._fn_rck_seen: set = set()
        self._anon_struct_typedef: dict[str, int] = {}
        self._typedef_base_id: dict[int, int] = {}
        self._fnptr_type_ids: set[int] = set()

    def text(self) -> str:
        return self._buf.getvalue()

    def write(self, s: str) -> None:
        self._buf.write(s)

    def reset_function_counters(self) -> None:
        self.t_counter = 0
        self.i_counter = 0
        self.p_counter = 0
        self.block_counter = 0

    def next_temp(self) -> int:
        self.t_counter += 1
        return self.t_counter

    def next_local(self) -> int:
        self.i_counter += 1
        return self.i_counter

    def next_param(self) -> int:
        self.p_counter += 1
        return self.p_counter

    def next_label(self) -> int:
        self.l_counter += 1
        return self.l_counter

    def next_static(self) -> int:
        self.s_counter += 1
        return self.s_counter

    def next_decl_id(self) -> int:
        if self._body_types_on and self.in_function_body:
            self.synthetic_decl_counter += 1
            self._body_declared.add(self.synthetic_decl_counter)
            return self.synthetic_decl_counter
        self.decl_id_counter += 1
        return self.decl_id_counter

    def next_synthetic_decl_id(self) -> int:
        self.synthetic_decl_counter += 1
        return self.synthetic_decl_counter

    def open_block(self) -> int:
        self.block_counter += 1
        bid = self.block_counter
        self._buf.write(f"{{,{bid}\n")
        return bid

    def next_block_id(self) -> int:
        self.block_counter += 1
        return self.block_counter

    def close_block(self, bid: int) -> None:
        self._buf.write(f"}},{bid}\n")

    def type_id(self, t: Type) -> int:
        if isinstance(t, VoidType):
            quals = getattr(t, "qualifiers", frozenset())
            for q, ch in (("const", "c"), ("volatile", "v")):
                if q in quals:
                    key = self._type_key(t)
                    if _os.environ.get("V2_NO_QUALIF_PORTEE"):
                        if key in self._user_type_ids:
                            return self._user_type_ids[key]
                    else:
                        hit = self._lookup_type_id(key)
                        if hit is not None:
                            return hit
                    qid = self.next_decl_id()
                    self._buf.write(f"\t{qid},{ch},{TYPE_VOID}\n")
                    if _os.environ.get("V2_NO_QUALIF_PORTEE"):
                        self._user_type_ids[key] = qid
                    else:
                        self._register_type_id(key, qid)
                    return qid
            return TYPE_VOID
        if isinstance(t, IntType):
            return self._int_type_id(t)
        if isinstance(t, FloatType):
            return TYPE_INT
        if isinstance(t, PtrType):
            return self._ptr_type_id(t)
        if isinstance(t, (StructType, UnionType)):
            quals = getattr(t, "qualifiers", frozenset())
            qual_ch = "c" if "const" in quals else ("v" if "volatile" in quals else None)
            if qual_ch is not None:
                base = copy.copy(t)
                base.qualifiers = frozenset(
                    q for q in quals if q not in ("const", "volatile"))
                base_id = self.type_id(base)
                if getattr(self, "_const_typedef_direct", False):
                    for _td_id, _base in self._typedef_base_id.items():
                        if _base == base_id:
                            base_id = _td_id
                            break
                return self._qual_wrapper_of_id(base_id, qual_ch)
            if t.tag and t.tag in self._struct_tag_to_id:
                return self._struct_tag_to_id[t.tag]
            return self._user_type_id(t)
        if isinstance(t, ArrayType):
            return self._array_type_id(t)
        if isinstance(t, EnumType):
            alias = getattr(t, "typedef_alias", None)
            if alias and alias in self._typedef_name_to_id:
                return self._typedef_name_to_id[alias]
            return self.emit_enum(t)
        if isinstance(t, FunctionType):
            alias = getattr(t, "typedef_alias", None)
            if alias and alias in self._typedef_name_to_id:
                return self._typedef_name_to_id[alias]
            if isinstance(t.return_type, PtrType):
                return_type_id = self.type_id(t.return_type.target)
                param_type_ids = tuple(self.type_id(p.type) for p in t.params)
                _fn_id, ptr_id = self.emit_fn_type_anchor(
                    return_type_id,
                    len(t.params),
                    param_type_ids,
                    kind_char="c",
                )
                return ptr_id
            return self._user_type_id(t)
        if isinstance(t, TypedefRef):
            return TYPE_INT
        return TYPE_INT

    def base_type_id(self, t: Type) -> int:
        if isinstance(t, IntType):
            size = t.nbytes
            signed = t.signed
            kind = getattr(t, "kind", "int")
            if size == 1:
                return TYPE_S8 if signed else TYPE_U8
            if size == 2:
                if kind == "short":
                    return TYPE_S16 if signed else TYPE_U16
                return TYPE_INT if signed else TYPE_UINT
            if size == 4:
                return TYPE_S32 if signed else TYPE_U32
            return TYPE_INT
        if isinstance(t, FunctionType) and getattr(t, "typedef_alias", None):
            bare = copy.copy(t)
            bare.typedef_alias = None
            return self.type_id(bare)
        if isinstance(t, EnumType) and getattr(t, "typedef_alias", None):
            bare = copy.copy(t)
            bare.typedef_alias = None
            return self.type_id(bare)
        return self.type_id(t)

    def _int_type_id(self, t: IntType) -> int:
        alias = getattr(t, "typedef_alias", None)
        if alias and alias in self._typedef_name_to_id:
            base_id = self._typedef_name_to_id[alias]
        else:
            size = t.nbytes
            signed = t.signed
            kind = getattr(t, "kind", "int")
            if size == 1:
                base_id = TYPE_S8 if signed else TYPE_U8
            elif size == 2:
                if kind == "short":
                    base_id = TYPE_S16 if signed else TYPE_U16
                else:
                    base_id = TYPE_INT if signed else TYPE_UINT
            elif size == 4:
                base_id = TYPE_S32 if signed else TYPE_U32
            else:
                base_id = TYPE_INT
        quals = getattr(t, "qualifiers", frozenset())
        if "const" in quals:
            cid = self._qual_wrapper_of_id(base_id, "c")
            if "volatile" in quals and not _os.environ.get("V2_NO_CONST_VOLATILE"):
                vid = self._qual_wrapper_of_id(cid, "v")
                self._register_type_id(self._type_key(t), vid)
                return vid
            return cid
        if "volatile" in quals:
            key = self._type_key(t)
            if _os.environ.get("V2_NO_QUALIF_PORTEE"):
                if key in self._user_type_ids:
                    return self._user_type_ids[key]
            else:
                hit = self._lookup_type_id(key)
                if hit is not None:
                    return hit
            qid = self.next_decl_id()
            self._buf.write(f"\t{qid},v,{base_id}\n")
            if _os.environ.get("V2_NO_QUALIF_PORTEE"):
                self._user_type_ids[key] = qid
            else:
                self._register_type_id(key, qid)
            return qid
        return base_id

    def _ptr_type_id(self, t: PtrType) -> int:
        if isinstance(t.target, FunctionType):
            alias = getattr(t.target, "typedef_alias", None)
            if alias and alias in self._typedef_name_to_id:
                return self.emit_user_ptr_wrapper(self._typedef_name_to_id[alias])
            return_type_id = self.type_id(t.target.return_type)
            param_type_ids = tuple(self.type_id(p.type) for p in t.target.params)
            fn_kind = "i" if "__interrupt" in getattr(t.target, "attributes", []) else "c"
            _fn_id, ptr_id = self.emit_fn_type_anchor(
                return_type_id,
                len(t.target.params),
                param_type_ids,
                kind_char=fn_kind,
            )
            return ptr_id
        if isinstance(t.target, StructType) and t.target.tag:
            struct_id = self._struct_tag_to_id.get(t.target.tag)
            if struct_id is not None:
                return self.emit_user_ptr_wrapper(struct_id)
        if isinstance(t.target, StructType):
            tgt = t.target
            quals = getattr(tgt, "qualifiers", frozenset())
            if quals & {"const", "volatile"}:
                import dataclasses
                unq = dataclasses.replace(tgt, qualifiers=frozenset())
                base_typedef = self._anon_struct_typedef.get(self._type_key(unq))
                if base_typedef is None and tgt.tag:
                    base_typedef = self._struct_tag_to_id.get(tgt.tag)
                if base_typedef is not None:
                    ch = "c" if "const" in quals else "v"
                    qual_id = self._qual_wrapper_of_id(base_typedef, ch)
                    ptr_id = self.emit_user_ptr_wrapper(qual_id)
                    for mf in (unq.fields or []):
                        m_tid = self.type_id(mf.type)
                        m_qual = self._qual_wrapper_of_id(m_tid, ch)
                        self.emit_user_ptr_wrapper(m_qual)
                        if isinstance(mf.type, UnionType) and mf.type.fields:
                            for uf in mf.type.fields:
                                u_tid = self.type_id(uf.type)
                                u_td = next((k for k, v in self._typedef_base_id.items()
                                             if v == u_tid), None)
                                u_qual = self._qual_wrapper_of_id(
                                    u_td if u_td is not None else u_tid, ch)
                                self.emit_user_ptr_wrapper(u_qual)
                                if isinstance(uf.type, StructType) and uf.type.fields:
                                    for ff in uf.type.fields:
                                        f_tid = self.type_id(ff.type)
                                        f_qual = self._qual_wrapper_of_id(f_tid, ch)
                                        self.emit_user_ptr_wrapper(f_qual)
                    return ptr_id
            typedef_id = self._anon_struct_typedef.get(self._type_key(tgt))
            if typedef_id is not None:
                return self.emit_user_ptr_wrapper(typedef_id)
        if isinstance(t.target, IntType):
            quals = getattr(t.target, "qualifiers", frozenset())
            if "volatile" in quals or "const" in quals:
                return self.emit_user_ptr_wrapper(self.type_id(t.target))
            alias = getattr(t.target, "typedef_alias", None)
            if alias and alias in self._typedef_name_to_id:
                typedef_id = self._typedef_name_to_id[alias]
                return self.emit_user_ptr_wrapper(typedef_id)
            size = t.target.nbytes
            signed = t.target.signed
            if size == 1:
                return TYPE_PTR_S8 if signed else TYPE_PTR_U8
            if size == 2:
                return TYPE_PTR_S16 if signed else TYPE_PTR_U16
            if size == 4:
                return TYPE_PTR_S32 if signed else TYPE_PTR_U32
        if isinstance(t.target, VoidType):
            quals = getattr(t.target, "qualifiers", frozenset())
            if "const" in quals or "volatile" in quals:
                return self.emit_user_ptr_wrapper(self.type_id(t.target))
            return TYPE_PTR_VOID
        key = self._type_key(t)
        hit = self._lookup_type_id(key)
        if hit is not None:
            return hit
        _cible = t.target
        _tag = getattr(_cible, "tag", None)
        _en_cours = getattr(self, "_structs_en_cours", {})
        if isinstance(_cible, StructType) and not isinstance(_cible, UnionType) \
                and _tag and _tag in _en_cours:
            sid = _en_cours[_tag]
            pid = self._user_ptr_wrapper_cache.get(sid)
            if pid is None:
                pid = self.next_decl_id()
                self._user_ptr_wrapper_cache[sid] = pid
                self._autoref_attente.add(pid)
            self._register_type_id(key, pid)
            return pid
        target_id = self.type_id(t.target)
        pid = self.next_decl_id()
        self._buf.write(f"\t{pid},p,{target_id},1\n")
        self._register_type_id(key, pid)
        return pid

    def _qual_wrapper_of_id(self, base_id: int, ch: str) -> int:
        key = f"__{ch}_of_{base_id}"
        wid = self._lookup_type_id(key)
        if wid is None:
            wid = self.next_decl_id()
            self._buf.write(f"\t{wid},{ch},{base_id}\n")
            self._register_type_id(key, wid)
        return wid

    def _cache_ok(self, tid) -> bool:
        if tid is None:
            return False
        return tid < FIRST_SYNTHETIC_ID or tid in self._body_declared

    def type_perm_utilisable(self, key: str) -> bool:
        return self._cache_ok(self._user_type_ids.get(key))

    def begin_function_body(self, body_buf) -> None:
        self.in_function_body = True
        self._body_buf = body_buf
        self._body_type_ids = {}
        self._body_declared = set()

    def end_function_body(self) -> None:
        self._body_buf = None
        self.in_function_body = False
        self._body_type_ids = {}
        self._body_declared = set()

    def _in_body_scope(self) -> bool:
        return bool(self._body_types_on and self.in_function_body)

    def _lookup_type_id(self, key: str):
        hit = self._user_type_ids.get(key)
        if hit is not None and self._cache_ok(hit):
            return hit
        if self._in_body_scope():
            hit = self._body_type_ids.get(key)
            if hit is not None and self._cache_ok(hit):
                return hit
        return None

    def _register_type_id(self, key: str, tid: int) -> None:
        if self._in_body_scope() and tid >= FIRST_SYNTHETIC_ID:
            self._body_type_ids[key] = tid
        else:
            self._user_type_ids[key] = tid

    def _user_type_id(self, t: Type) -> int:
        key = self._type_key(t)
        hit = self._lookup_type_id(key)
        if hit is not None:
            return hit
        new_id = self.next_decl_id()
        self._register_type_id(key, new_id)
        return new_id

    def _array_type_id(self, t: "ArrayType") -> int:
        from .ast_nodes import IntLiteral
        count = t.size.value if isinstance(t.size, IntLiteral) else -1
        key = self._type_key(t)
        _portee = not _os.environ.get("V2_NO_QUALIF_PORTEE")
        if count != -1:
            if _portee:
                hit = self._lookup_type_id(key)
                if hit is not None:
                    return hit
            elif key in self._user_type_ids:
                return self._user_type_ids[key]
        if isinstance(t.element, StructType):
            typedef_id = self._anon_struct_typedef.get(self._type_key(t.element))
            base_id = typedef_id if typedef_id is not None else self.type_id(t.element)
        else:
            base_id = self.type_id(t.element)
        if isinstance(t.element, IntType) and "volatile" in getattr(t.element, "qualifiers", frozenset()):
            self.emit_user_ptr_wrapper(base_id)
        arr_id = self.next_decl_id()
        self._buf.write(f"\t{arr_id},a,{base_id},1,{count}\n")
        if count != -1:
            if _portee:
                self._register_type_id(key, arr_id)
            else:
                self._user_type_ids[key] = arr_id
        return arr_id

    @staticmethod
    def _type_key(t: Type) -> str:
        if isinstance(t, ArrayType):
            size = t.size.value if getattr(t.size, "value", None) is not None else "?"
            quals = ",".join(sorted(getattr(t, "qualifiers", ())))
            return f"ArrayType({TacWriter._type_key(t.element)};{size};{quals})"
        return repr(t)

    def emit_enum(self, t: "EnumType") -> int:
        key = self._type_key(t)
        if key in self._user_type_ids:
            return self._user_type_ids[key]
        from .ast_nodes import IntLiteral
        members = t.enumerators or []
        eid = self.next_decl_id()
        self._buf.write(f'\t{eid},n,"",{len(members)}\n')
        val = 0
        for m in members:
            if m.value is not None and isinstance(m.value, IntLiteral):
                val = m.value.value
            self._buf.write(f'\t,"{m.name}",{val}\n')
            val += 1
        self._user_type_ids[key] = eid
        return eid

    def emit_typedef(self, name: str, base_type_id: int) -> int:
        tid = self.next_decl_id()
        self._buf.write(f'\t{tid},t,"{name}",{base_type_id}\n')
        self._typedef_name_to_id[name] = tid
        self._typedef_base_id[tid] = base_type_id
        return tid

    def register_typedef(self, name: str, type_id: int) -> None:
        self._typedef_name_to_id[name] = type_id

    def register_anon_struct_typedef(self, st: "Type", typedef_id: int) -> None:
        self._anon_struct_typedef[self._type_key(st)] = typedef_id

    def get_typedef_id(self, name: str) -> Optional[int]:
        return self._typedef_name_to_id.get(name)

    def get_struct_id(self, tag: str) -> Optional[int]:
        return self._struct_tag_to_id.get(tag)

    def field_offsets(self, st: "StructType") -> list[int]:
        if isinstance(st, UnionType) and not _os.environ.get(
                "V2_NO_UNION_OFFSET0"):
            return [0] * len(st.fields or [])
        offs: list[int] = []
        offset = 0
        for f in (st.fields or []):
            sz = self.sizeof_type(f.type)
            align = min(sz, 2) if sz > 0 else 1
            if align > 0 and offset % align != 0:
                offset += align - (offset % align)
            offs.append(offset)
            if align > 0 and sz % align != 0:
                sz += align - (sz % align)
            offset += sz
        return offs

    def emit_struct(self, st: "StructType") -> int:
        if isinstance(st, UnionType):
            return self.emit_union(st)
        if st.tag and st.tag in self._struct_tag_to_id:
            return self._struct_tag_to_id[st.tag]
        struct_id = self.next_decl_id()
        self._user_type_ids[self._type_key(st)] = struct_id
        _autoref = st.tag and not _os.environ.get("V2_NO_STRUCT_AUTOREF")
        if _autoref:
            self._structs_en_cours = getattr(self, "_structs_en_cours", {})
            self._structs_en_cours[st.tag] = struct_id
            self._autoref_attente = getattr(self, "_autoref_attente", set())
        field_records: list[tuple[str, int, int, bool, Optional[int]]] = []
        offset = 0
        for f in (st.fields or []):
            if isinstance(f.type, StructType):
                typedef_id = self._anon_struct_typedef.get(self._type_key(f.type))
                field_type_id = typedef_id if typedef_id is not None else self.type_id(f.type)
            elif isinstance(f.type, UnionType) and f.type.fields:
                field_type_id = self.emit_union(f.type)
            else:
                field_type_id = self.type_id(f.type)
            elem_id: Optional[int] = None
            if isinstance(f.type, ArrayType):
                if isinstance(f.type.element, StructType):
                    typedef_id = self._anon_struct_typedef.get(self._type_key(f.type.element))
                    elem_id = typedef_id if typedef_id is not None else self.type_id(f.type.element)
                else:
                    elem_id = self.type_id(f.type.element)
            sz = self.sizeof_type(f.type)
            align = min(sz, 2) if sz > 0 else 1
            if align > 0 and offset % align != 0:
                offset += align - (offset % align)
            field_records.append((f.name, field_type_id, offset, isinstance(f.type, ArrayType), elem_id))
            if align > 0 and sz % align != 0:
                sz += align - (sz % align)
            offset += sz
        for _name, field_type_id, _off, is_array, elem_id in field_records:
            if not is_array:
                continue
            if (field_type_id >= FIRST_USER_TYPE_ID
                    and field_type_id not in self._typedef_ptr_wrapper_cache
                    and field_type_id not in self._user_ptr_wrapper_cache):
                wrapper_id = self.next_decl_id()
                self._buf.write(f"\t{wrapper_id},p,{field_type_id},1\n")
                self._typedef_ptr_wrapper_cache[field_type_id] = wrapper_id
            if (elem_id is not None
                    and elem_id >= FIRST_USER_TYPE_ID
                    and elem_id not in self._typedef_ptr_wrapper_cache
                    and elem_id not in self._user_ptr_wrapper_cache):
                ewrap = self.next_decl_id()
                self._buf.write(f"\t{ewrap},p,{elem_id},1\n")
                self._typedef_ptr_wrapper_cache[elem_id] = ewrap
        _apres = []
        for _name, field_type_id, _off, is_array, _elem_id in field_records:
            if is_array:
                continue
            if (field_type_id >= FIRST_USER_TYPE_ID
                    and field_type_id not in self._typedef_ptr_wrapper_cache
                    and field_type_id not in self._user_ptr_wrapper_cache):
                if field_type_id in getattr(self, "_autoref_attente", ()):
                    if field_type_id not in _apres:
                        _apres.append(field_type_id)
                    continue
                wrapper_id = self.next_decl_id()
                self._buf.write(f"\t{wrapper_id},p,{field_type_id},1\n")
                self._typedef_ptr_wrapper_cache[field_type_id] = wrapper_id
        if offset % 2 != 0:
            offset += 1
        nfields = len(field_records)
        tag = st.tag or ""
        self._buf.write(f'\t{struct_id},s,"{tag}",{offset},{nfields}\n')
        for (name, tid, off, _is_array, _elem_id) in field_records:
            self._buf.write(f'\t,"{name}",{tid},{off}\n')
        if st.tag:
            self._struct_tag_to_id[st.tag] = struct_id
        if struct_id not in self._user_ptr_wrapper_cache:
            wrap_id = self.next_decl_id()
            self._buf.write(f"\t{wrap_id},p,{struct_id},1\n")
            self._user_ptr_wrapper_cache[struct_id] = wrap_id
        elif self._user_ptr_wrapper_cache[struct_id] in getattr(self, "_autoref_attente", ()):
            wrap_id = self._user_ptr_wrapper_cache[struct_id]
            self._autoref_attente.discard(wrap_id)
            self._buf.write(f"\t{wrap_id},p,{struct_id},1\n")
        for field_type_id in _apres:
            if field_type_id not in self._typedef_ptr_wrapper_cache:
                wrapper_id = self.next_decl_id()
                self._buf.write(f"\t{wrapper_id},p,{field_type_id},1\n")
                self._typedef_ptr_wrapper_cache[field_type_id] = wrapper_id
        if _autoref:
            self._structs_en_cours.pop(st.tag, None)
        return struct_id

    def emit_union(self, ut: "UnionType") -> int:
        if ut.tag and ut.tag in self._struct_tag_to_id:
            return self._struct_tag_to_id[ut.tag]
        key = self._type_key(ut)
        if key in self._user_type_ids and getattr(self, "_union_bodies_emitted", None) \
                and key in self._union_bodies_emitted:
            return self._user_type_ids[key]
        union_id = self._user_type_ids.get(key) or self.next_decl_id()
        self._user_type_ids[key] = union_id
        if not hasattr(self, "_union_bodies_emitted"):
            self._union_bodies_emitted = set()
        self._union_bodies_emitted.add(key)
        member_recs: list[tuple[str, int]] = []
        for f in (ut.fields or []):
            if isinstance(f.type, StructType):
                td = self._anon_struct_typedef.get(self._type_key(f.type))
                ftid = td if td is not None else self.type_id(f.type)
            elif isinstance(f.type, UnionType):
                ftid = self.emit_union(f.type)
            else:
                ftid = self.type_id(f.type)
            member_recs.append((f.name, ftid))
        for _name, ftid in member_recs:
            if (ftid >= FIRST_USER_TYPE_ID
                    and ftid not in self._typedef_ptr_wrapper_cache
                    and ftid not in self._user_ptr_wrapper_cache):
                wid = self.next_decl_id()
                self._buf.write(f"\t{wid},p,{ftid},1\n")
                self._typedef_ptr_wrapper_cache[ftid] = wid
        size = self.sizeof_type(ut)
        tag = ut.tag or ""
        self._buf.write(f'\t{union_id},u,"{tag}",{size},{len(member_recs)}\n')
        for name, ftid in member_recs:
            self._buf.write(f'\t,"{name}",{ftid},0\n')
        if ut.tag:
            self._struct_tag_to_id[ut.tag] = union_id
        if union_id not in self._user_ptr_wrapper_cache:
            wid = self.next_decl_id()
            self._buf.write(f"\t{wid},p,{union_id},1\n")
            self._user_ptr_wrapper_cache[union_id] = wid
        return union_id

    def emit_user_ptr_wrapper(self, target_id: int) -> int:
        hit = self._user_ptr_wrapper_cache.get(target_id)
        if hit is not None and self._cache_ok(hit):
            return hit
        hit = self._typedef_ptr_wrapper_cache.get(target_id)
        if hit is not None and self._cache_ok(hit):
            return hit
        wrap_id = self.next_decl_id()
        self._buf.write(f"\t{wrap_id},p,{target_id},1\n")
        self._user_ptr_wrapper_cache[target_id] = wrap_id
        return wrap_id

    def get_field_ptr_wrapper(self, field_type_id: int) -> Optional[int]:
        return self._typedef_ptr_wrapper_cache.get(field_type_id)

    def sizeof_type(self, t: "Type") -> int:
        if isinstance(t, IntType):
            return t.nbytes
        if isinstance(t, FloatType):
            return t.nbytes
        if isinstance(t, PtrType):
            return 4 if t.far else 4
        if isinstance(t, FunctionType):
            return 4
        if isinstance(t, EnumType):
            return 2
        if isinstance(t, ArrayType):
            if t.size is None:
                return 0
            from .ast_nodes import IntLiteral
            count = 0
            if isinstance(t.size, IntLiteral):
                count = t.size.value
            return count * self.sizeof_type(t.element)
        if isinstance(t, UnionType):
            if not t.fields:
                return 0
            sz = max((self.sizeof_type(f.type) for f in t.fields), default=0)
            if sz % 2 != 0:
                sz += 1
            return sz
        if isinstance(t, StructType):
            if not t.fields:
                return 0
            sz = 0
            for f in t.fields:
                fs = self.sizeof_type(f.type)
                align = min(fs, 2) if fs > 0 else 1
                if align > 0 and sz % align != 0:
                    sz += align - (sz % align)
                if align > 0 and fs % align != 0:
                    fs += align - (fs % align)
                sz += fs
            if sz % 2 != 0:
                sz += 1
            return sz
        return 0

    def emit_file(self, path: str) -> None:
        self._buf.write(f"FILE,{path}\n")

    def emit_line(self, line: int, col: Optional[int] = None) -> None:
        if col is None:
            self._buf.write(f"LINE,{line}\n")
        else:
            self._buf.write(f"LINE,{line},{col}\n")

    def emit_global(
        self,
        name: str,
        type_id: int,
        sclass: int = 4,
        init: int = 0,
        align: int = 3,
        seg: int = 2,
    ) -> None:
        if sclass == 6:
            if not hasattr(self, "_emitted_extern_globals"):
                self._emitted_extern_globals = set()
            if name in self._emitted_extern_globals:
                return
            self._emitted_extern_globals.add(name)
        self._buf.write(
            f'\t@_{name},"{name}",{type_id},{sclass},{init},{align},{seg}\n'
        )

    def emit_static_anon(self, type_id: int, sclass: int = 4) -> int:
        sid = self.next_static()
        self._buf.write(f'\t@..S{sid},"",{type_id},{sclass},0,3,0\n')
        return sid

    def emit_fn_type_anchor(
        self,
        return_type_id: int,
        nargs: int,
        param_type_ids: Optional[tuple[int, ...]] = None,
        kind_char: str = "c",
        param_is_user_ptr: Optional[tuple[bool, ...]] = None,
        use_cache: bool = True,
        force_wrapper_first: bool = False,
        has_struct_ptr_param: bool = False,
        has_nonconst_struct_ptr_param: bool = False,
        first_param_is_array: bool = False,
    ) -> tuple[int, int]:
        param_key = ",".join(str(t) for t in (param_type_ids or ()))
        key = f"anchor_{kind_char}_{return_type_id}_{nargs}_{param_key}"
        if use_cache and key in self._anchor_cache:
            hit = self._anchor_cache[key]
            if _os.environ.get("V2_NO_QUALIF_PORTEE") \
                    or all(self._cache_ok(x) for x in hit):
                return hit

        def emit_param_wrapper(tid: int) -> None:
            if 17 <= tid <= 25:
                if tid in self._ptr_wrapper_cache:
                    return
                wrapper_id = self.next_decl_id()
                self._buf.write(f"\t{wrapper_id},p,{tid},1\n")
                self._ptr_wrapper_cache[tid] = wrapper_id
                return
            if tid < FIRST_USER_TYPE_ID:
                return
            if (tid in self._user_ptr_wrapper_cache
                    or tid in self._typedef_ptr_wrapper_cache
                    or tid in self._ptr_wrapper_cache):
                return
            wrapper_id = self.next_decl_id()
            self._buf.write(f"\t{wrapper_id},p,{tid},1\n")
            self._user_ptr_wrapper_cache[tid] = wrapper_id
            base = self._typedef_base_id.get(tid)
            if (base is not None and base in self._fnptr_type_ids
                    and base not in self._user_ptr_wrapper_cache
                    and base not in self._typedef_ptr_wrapper_cache
                    and base not in self._ptr_wrapper_cache):
                base_wrap = self.next_decl_id()
                self._buf.write(f"\t{base_wrap},p,{base},1\n")
                self._user_ptr_wrapper_cache[base] = base_wrap

        wrapper_ids = (
            set(self._ptr_wrapper_cache.values())
            | set(self._typedef_ptr_wrapper_cache.values())
            | set(self._user_ptr_wrapper_cache.values())
        )
        has_user_scalar_param = bool(
            param_type_ids and any(
                tid >= FIRST_USER_TYPE_ID
                and tid not in wrapper_ids
                and not (param_is_user_ptr and i < len(param_is_user_ptr) and param_is_user_ptr[i])
                for i, tid in enumerate(param_type_ids)
            )
        )
        has_user_ptr_param = bool(
            param_is_user_ptr and any(param_is_user_ptr)
        )
        has_builtin_ptr_param = bool(
            param_type_ids and any(18 <= tid <= 25 for tid in param_type_ids)
        )
        has_ptr_param = has_user_ptr_param or has_builtin_ptr_param
        trigger_a = bool(param_type_ids and any(
            (18 <= t <= 25) and t in self._ptr_wrapper_cache
            for t in param_type_ids))
        rck = (return_type_id, nargs, kind_char)
        trigger_b = rck in self._fn_rck_seen
        is_first_ptr_fn = has_ptr_param and not self._first_wrapper_fn_seen
        void_builtin_ptr_reserve = not (trigger_a or trigger_b)
        user_ptr_reserve = not (has_struct_ptr_param and trigger_b)
        reserve_anchor_first = (
            not force_wrapper_first and (
                (has_user_ptr_param and user_ptr_reserve)
                or (has_builtin_ptr_param and (
                    2 <= return_type_id <= 5
                    or (return_type_id == 1
                        and (void_builtin_ptr_reserve if not has_user_ptr_param
                             else is_first_ptr_fn))
                ))
                or (has_user_scalar_param and not has_builtin_ptr_param
                    and not (has_nonconst_struct_ptr_param and trigger_b)
                    and not first_param_is_array)
            )
        )
        if has_ptr_param:
            self._first_wrapper_fn_seen = True
        self._fn_rck_seen.add(rck)

        if reserve_anchor_first:
            fn_id = self.next_decl_id()
            if param_type_ids:
                for tid in param_type_ids:
                    emit_param_wrapper(tid)
            self._buf.write(
                f'\t{fn_id},x,"",{kind_char},{return_type_id},-1\n'
            )
            ptr_id = self.next_decl_id()
            self._buf.write(f"\t{ptr_id},p,{fn_id},1\n")
        else:
            if param_type_ids:
                for tid in param_type_ids:
                    emit_param_wrapper(tid)
            fn_id = self.next_decl_id()
            self._buf.write(
                f'\t{fn_id},x,"",{kind_char},{return_type_id},-1\n'
            )
            ptr_id = self.next_decl_id()
            self._buf.write(f"\t{ptr_id},p,{fn_id},1\n")
        self._fnptr_type_ids.add(ptr_id)
        if use_cache:
            self._anchor_cache[key] = (fn_id, ptr_id)
        return (fn_id, ptr_id)

    def emit_fn_record(
        self,
        name: str,
        return_type_id: int,
        nargs: int,
        kind_char: str = "c",
    ) -> int:
        fid = self.next_decl_id()
        self._buf.write(
            f'\t{fid},x,"{name}",{kind_char},{return_type_id},{nargs}\n'
        )
        return fid

    def emit_param(self, name: str, type_id: int, size: int = 1) -> None:
        self._buf.write(f'\t,"{name}",{type_id},{size}\n')

    def emit_global_fn_label(
        self,
        name: str,
        fn_record_id: int,
        sclass: int = 4,
        init: int = 1,
        align: int = 3,
        seg: int = 0,
    ) -> None:
        self._buf.write(
            f'\t@_{name},"{name}",{fn_record_id},{sclass},{init},{align},{seg}\n'
        )

    def emit_temp_decl(self, temp_id: int, type_id: int) -> None:
        self._buf.write(f"\tT{temp_id},{type_id}\n")

    def emit_local_decl(self, local_id: int, name: str, type_id: int,
                        size: int = 1, scope: int = 1) -> None:
        self._buf.write(f'\tI{local_id},"{name}",{type_id},{size},{scope}\n')

    def emit_begin(self, name: str) -> None:
        self._buf.write(f"BEGIN,{name}\n")

    def emit_end(self, name: str) -> None:
        self._buf.write(f"END,{name}\n")

    def emit_quad(self, op: str, a1: str, a2: str, re: str) -> None:
        self._buf.write(f"{op},{a1},{a2},{re}\n")

    def emit_assign(self, src: str, dst: str, type_tag: str) -> None:
        self._buf.write(f"=,{dst},{src},{type_tag}\n")

    def emit_jmp(self, label_id: int) -> None:
        self._buf.write(f"JMP,L{label_id}\n")

    def emit_lab(self, label_id: int) -> None:
        self._buf.write(f"LAB,L{label_id}\n")

    def emit_false(self, cond: str, label_id: int) -> None:
        self._buf.write(f"FALSE,{cond},,L{label_id}\n")

    def emit_true(self, cond: str, label_id: int) -> None:
        self._buf.write(f"TRUE,{cond},,L{label_id}\n")
