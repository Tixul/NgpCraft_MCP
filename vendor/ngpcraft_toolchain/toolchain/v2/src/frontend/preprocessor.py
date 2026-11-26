from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .macros import Macro, MacroKind, MacroTable, init_builtin_macros

MAX_INCLUDE_DEPTH = 16

MAX_COND_DEPTH = 32

class PPError(Exception):

    def __init__(self, msg: str, file: str, line: int) -> None:
        super().__init__(f"{file}:{line}: {msg}")
        self.msg = msg
        self.file = file
        self.line = line

@dataclass
class CondFrame:
    active: bool
    any_taken: bool
    in_else: bool
    line: int

_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_DIRECTIVE_RE = re.compile(r"^\s*#\s*(\w+)\s*(.*)$")
_INCLUDE_RE = re.compile(r'^\s*(?:"([^"]+)"|<([^>]+)>)')

@dataclass
class PreprocessorConfig:
    include_paths: list[Path] = field(default_factory=list)
    """Search paths additionnels (en plus de THOME900/THOME)."""

    use_env_paths: bool = True
    """Si True, lit THOME900 et THOME depuis l'environnement."""

    predefined: dict[str, str] = field(default_factory=dict)
    """Macros prédéfinies (équivalent `-D NAME=VALUE`)."""

    undefined: list[str] = field(default_factory=list)
    """Macros à ne PAS définir (équivalent `-U NAME`)."""

    purge_builtins: bool = False
    """Si True, simule `-u` : purge LINE/FILE/DATE/TIME/STDC/Xmsdos."""

class Preprocessor:

    def __init__(self, config: Optional[PreprocessorConfig] = None) -> None:
        self.config = config or PreprocessorConfig()
        self.macros = MacroTable()
        init_builtin_macros(self.macros)

        for name, value in self.config.predefined.items():
            self.macros.define(Macro(
                name=name,
                body=value,
                kind=MacroKind.USER_CLI,
                purgeable_by_dash_u=True,
            ))

        for name in self.config.undefined:
            self.macros.undef(name)

        if self.config.purge_builtins:
            self.macros.purge_by_dash_u()

        self._search_paths: list[Path] = []
        self._search_paths.extend(self.config.include_paths)
        if self.config.use_env_paths:
            for env in ("THOME900", "THOME"):
                v = os.environ.get(env)
                if v:
                    p = Path(v) / "include"
                    if p.exists():
                        self._search_paths.append(p)

        self.errors: list[PPError] = []

    def process(self, source: str, file: str = "<input>") -> str:
        return self._process_text(source, file, include_depth=0)

    def process_file(self, path: Path) -> str:
        text = path.read_text(encoding="ascii", errors="replace")
        return self._process_text(text, str(path), include_depth=0)

    @staticmethod
    def _blank_comments(text: str) -> str:
        out: list[str] = []
        i, n = 0, len(text)
        while i < n:
            c = text[i]
            if c == '"' or c == "'":
                end = Preprocessor._skip_string(text, i, c)
                out.append(text[i:end])
                i = end
                continue
            if c == "/" and i + 1 < n and text[i + 1] == "/":
                j = i + 2
                while j < n and text[j] != "\n":
                    j += 1
                out.append(" " * (j - i))
                i = j
                continue
            if c == "/" and i + 1 < n and text[i + 1] == "*":
                end = text.find("*/", i + 2)
                end = n if end == -1 else end + 2
                out.append("".join("\n" if text[k] == "\n" else " "
                                   for k in range(i, end)))
                i = end
                continue
            out.append(c)
            i += 1
        return "".join(out)

    @staticmethod
    def _splice_continuations(lines: list[str]) -> list[str]:
        out: list[str] = []
        i, n = 0, len(lines)
        while i < n:
            cur = lines[i]
            consumed = 0
            while cur.endswith("\\") and i + 1 < n:
                cur = cur[:-1] + lines[i + 1]
                i += 1
                consumed += 1
            out.append(cur)
            out.extend([""] * consumed)
            i += 1
        return out

    def _process_text(
        self,
        source: str,
        file: str,
        include_depth: int,
    ) -> str:
        if include_depth > MAX_INCLUDE_DEPTH:
            raise PPError(
                f"Too deep #include nesting (max {MAX_INCLUDE_DEPTH})",
                file, 0,
            )

        self._set_file_macro(file)

        output_lines: list[str] = []
        cond_stack: list[CondFrame] = []

        lines = self._splice_continuations(source.splitlines())
        lines = self._blank_comments("\n".join(lines)).split("\n")
        line_no = 0
        while line_no < len(lines):
            line_no += 1
            raw = lines[line_no - 1]

            self._set_line_macro(line_no)

            m = _DIRECTIVE_RE.match(raw)
            if m:
                directive = m.group(1)
                rest = m.group(2).strip()
                active = self._cond_active(cond_stack)
                if directive in ("if", "ifdef", "ifndef"):
                    self._handle_cond_open(directive, rest, cond_stack, file, line_no)
                elif directive in ("elif", "else"):
                    self._handle_cond_alt(directive, rest, cond_stack, file, line_no)
                elif directive == "endif":
                    if not cond_stack:
                        self.errors.append(PPError("#endif without matching #if", file, line_no))
                    else:
                        cond_stack.pop()
                elif not active:
                    pass
                elif directive == "define":
                    self._handle_define(rest, file, line_no)
                elif directive == "undef":
                    self._handle_undef(rest, file, line_no)
                elif directive == "include":
                    included = self._handle_include(rest, file, line_no, include_depth)
                    if included is not None:
                        output_lines.append(included.rstrip("\n"))
                        continue
                elif directive == "error":
                    self.errors.append(PPError(f"#error {rest}", file, line_no))
                elif directive == "line":
                    pass
                elif directive == "pragma":
                    import os as _os
                    import re as _re
                    _m = _re.match(r"\s*section\s+(code|data|area|const)\s+(\w+)\s*$", rest)
                    if _os.environ.get("V2_NO_PRAGMA_SECTION"):
                        output_lines.append(raw)
                    elif _m:
                        output_lines.append(
                            f"extern char __v2pragma_section_{_m.group(1)}__{_m.group(2)};")
                    else:
                        output_lines.append("")
                    continue
                else:
                    self.errors.append(PPError(f"Unknown #{directive}", file, line_no))
                output_lines.append("")
                continue

            if not self._cond_active(cond_stack):
                output_lines.append("")
                continue

            consumed = 0
            joined = raw
            while self._has_unclosed_fnmacro_call(joined) \
                    and line_no + consumed < len(lines):
                consumed += 1
                joined = joined + " " + lines[line_no + consumed - 1]
            if consumed:
                output_lines.append(
                    self._expand_macros_in_line(joined, file, line_no))
                output_lines.extend([""] * consumed)
                line_no += consumed
                continue

            expanded = self._expand_macros_in_line(raw, file, line_no)
            output_lines.append(expanded)

        if cond_stack:
            for frame in cond_stack:
                self.errors.append(
                    PPError(f"Unterminated #if (opened at line {frame.line})", file, 0)
                )

        return "\n".join(output_lines) + ("\n" if source.endswith("\n") else "")

    def _set_line_macro(self, line: int) -> None:
        m = self.macros.lookup("__LINE__")
        if m is not None:
            m.body = str(line)

    def _set_file_macro(self, file: str) -> None:
        m = self.macros.lookup("__FILE__")
        if m is not None:
            m.body = f'"{file}"'

    def _cond_active(self, stack: list[CondFrame]) -> bool:
        return all(f.active for f in stack)

    def _handle_cond_open(
        self,
        directive: str,
        rest: str,
        stack: list[CondFrame],
        file: str,
        line: int,
    ) -> None:
        if len(stack) >= MAX_COND_DEPTH:
            self.errors.append(PPError(f"Too deep conditional nesting", file, line))
            return

        parent_active = self._cond_active(stack)

        if directive == "ifdef":
            name = rest.split()[0] if rest else ""
            cond = self.macros.is_defined(name)
        elif directive == "ifndef":
            name = rest.split()[0] if rest else ""
            cond = not self.macros.is_defined(name)
        else:
            cond = self._eval_pp_expr(rest, file, line)

        active = parent_active and cond
        stack.append(CondFrame(active=active, any_taken=active, in_else=False, line=line))

    def _handle_cond_alt(
        self,
        directive: str,
        rest: str,
        stack: list[CondFrame],
        file: str,
        line: int,
    ) -> None:
        if not stack:
            self.errors.append(PPError(f"#{directive} without matching #if", file, line))
            return

        frame = stack[-1]
        if frame.in_else and directive != "endif":
            self.errors.append(PPError(f"#{directive} after #else", file, line))
            return

        parent_active = self._cond_active(stack[:-1])

        if directive == "else":
            frame.active = parent_active and not frame.any_taken
            frame.in_else = True
            if frame.active:
                frame.any_taken = True
        else:
            if frame.any_taken or not parent_active:
                frame.active = False
            else:
                cond = self._eval_pp_expr(rest, file, line)
                frame.active = cond
                if cond:
                    frame.any_taken = True

    def _eval_pp_expr(self, expr: str, file: str, line: int) -> bool:
        from .pp_expr import eval_pp_expr
        try:
            value = eval_pp_expr(expr, self.macros)
            return value != 0
        except Exception as e:
            self.errors.append(PPError(f"#if expr error: {e}", file, line))
            return False

    def _handle_define(self, rest: str, file: str, line: int) -> None:
        rest = rest.lstrip()
        m = _IDENT_RE.match(rest)
        if not m:
            self.errors.append(PPError("Illegal macro name", file, line))
            return
        name = m.group(0)
        after_name = rest[m.end():]

        if after_name.startswith("("):
            end = after_name.index(")")
            param_str = after_name[1:end]
            params = [p.strip() for p in param_str.split(",")] if param_str.strip() else []
            body = after_name[end + 1:].strip()
            macro = Macro(
                name=name,
                body=body,
                kind=MacroKind.USER_SOURCE,
                params=params,
            )
        else:
            body = after_name.strip()
            macro = Macro(
                name=name,
                body=body,
                kind=MacroKind.USER_SOURCE,
            )

        old = self.macros.define(macro)
        if old is not None and old.body != macro.body:
            pass

    def _handle_undef(self, rest: str, file: str, line: int) -> None:
        name = rest.split()[0] if rest else ""
        if not name:
            self.errors.append(PPError("#undef expects a name", file, line))
            return
        self.macros.undef(name)

    def _handle_include(
        self,
        rest: str,
        file: str,
        line: int,
        depth: int,
    ) -> Optional[str]:
        expanded = self._expand_macros_in_line(rest, file, line)
        m = _INCLUDE_RE.match(expanded)
        if not m:
            self.errors.append(PPError("Invalid #include syntax", file, line))
            return None
        filename = m.group(1) or m.group(2)

        src_dir = Path(file).parent if file != "<input>" else Path(".")
        candidates = [src_dir / filename]
        for path in self._search_paths:
            candidates.append(Path(path) / filename)

        for c in candidates:
            if c.exists() and c.is_file():
                included_file = str(c)
                raw_included = c.read_text(encoding="ascii", errors="replace")
                included_text = self._process_text(
                    raw_included,
                    included_file,
                    include_depth=depth + 1,
                )
                if raw_included.splitlines() and raw_included.splitlines()[-1].strip() == "":
                    included_lines = included_text.splitlines()
                    if included_lines and included_lines[-1] == "":
                        included_text = "\n".join(included_lines[:-1])
                        if included_text:
                            included_text += "\n"
                if included_text and not included_text.endswith("\n"):
                    included_text += "\n"
                return (
                    f'#line 1 "{included_file}"\n'
                    f"{included_text}"
                    f'#line {line + 1} "{file}"\n'
                )

        self.errors.append(PPError(f"#include file not found: {filename}", file, line))
        return None

    def _has_unclosed_fnmacro_call(self, text: str) -> bool:
        for m in _IDENT_RE.finditer(text):
            macro = self.macros.lookup(m.group(0))
            if macro is None or not macro.is_function_like:
                continue
            j = m.end()
            while j < len(text) and text[j].isspace():
                j += 1
            if j >= len(text) or text[j] != "(":
                continue
            depth = 0
            for k in range(j, len(text)):
                if text[k] == "(":
                    depth += 1
                elif text[k] == ")":
                    depth -= 1
                    if depth == 0:
                        break
            if depth > 0:
                return True
        return False

    def _expand_macros_in_line(self, line: str, file: str, line_no: int) -> str:
        return self._expand_text(line, file, line_no, expanding=set())

    def _expand_text(
        self,
        text: str,
        file: str,
        line_no: int,
        expanding: set[str],
    ) -> str:
        out_parts: list[str] = []
        i = 0
        n = len(text)
        while i < n:
            c = text[i]

            if c == '"':
                end = self._skip_string(text, i, '"')
                out_parts.append(text[i:end])
                i = end
                continue
            if c == "'":
                end = self._skip_string(text, i, "'")
                out_parts.append(text[i:end])
                i = end
                continue
            if c == "/" and i + 1 < n and text[i + 1] == "*":
                end = text.find("*/", i + 2)
                if end == -1:
                    out_parts.append(text[i:])
                    return "".join(out_parts)
                out_parts.append(text[i:end + 2])
                i = end + 2
                continue
            if c == "/" and i + 1 < n and text[i + 1] == "/":
                out_parts.append(text[i:])
                return "".join(out_parts)

            m = _IDENT_RE.match(text, i)
            if m:
                name = m.group(0)
                if name in expanding:
                    out_parts.append(name)
                    i = m.end()
                    continue
                macro = self.macros.lookup(name)
                if macro is None:
                    out_parts.append(name)
                    i = m.end()
                    continue

                if macro.kind == MacroKind.MAGIC_LINE:
                    out_parts.append(str(line_no))
                    i = m.end()
                    continue
                if macro.kind == MacroKind.MAGIC_FILE:
                    out_parts.append(f'"{file}"')
                    i = m.end()
                    continue

                if macro.is_function_like:
                    j = m.end()
                    while j < n and text[j].isspace() and text[j] != "\n":
                        j += 1
                    if j < n and text[j] == "(":
                        args, new_i = self._parse_macro_args(text, j)
                        if args is None:
                            out_parts.append(name)
                            i = m.end()
                            continue
                        substituted = self._substitute_params(
                            macro.body, macro.params, args,
                            file, line_no, expanding
                        )
                        new_expanding = expanding | {name}
                        expanded = self._expand_text(
                            substituted, file, line_no, new_expanding
                        )
                        if not expanding:
                            consumed = new_i - i
                            if len(expanded) < consumed:
                                expanded = expanded + " " * (consumed - len(expanded))
                            expanded = f"\x01{new_i}\x01{expanded}\x02"
                        out_parts.append(expanded)
                        i = new_i
                        continue
                    out_parts.append(name)
                    i = m.end()
                    continue

                new_expanding = expanding | {name}
                expanded_body = self._expand_text(
                    macro.body, file, line_no, new_expanding
                )
                if not expanding:
                    consumed = m.end() - i
                    if len(expanded_body) < consumed:
                        expanded_body = expanded_body + " " * (
                            consumed - len(expanded_body)
                        )
                out_parts.append(expanded_body)
                i = m.end()
                continue

            out_parts.append(c)
            i += 1

        return "".join(out_parts)

    @staticmethod
    def _skip_string(text: str, start: int, quote: str) -> int:
        i = start + 1
        n = len(text)
        while i < n:
            if text[i] == "\\" and i + 1 < n:
                i += 2
                continue
            if text[i] == quote:
                return i + 1
            i += 1
        return n

    @staticmethod
    def _parse_macro_args(text: str, lparen_idx: int) -> tuple[Optional[list[str]], int]:
        assert text[lparen_idx] == "("
        i = lparen_idx + 1
        n = len(text)
        depth = 1
        current = []
        args: list[str] = []
        while i < n:
            c = text[i]
            if c == "(":
                depth += 1
                current.append(c)
                i += 1
                continue
            if c == ")":
                depth -= 1
                if depth == 0:
                    arg_str = "".join(current).strip()
                    if args or arg_str:
                        args.append(arg_str)
                    return args, i + 1
                current.append(c)
                i += 1
                continue
            if c == ",":
                if depth == 1:
                    args.append("".join(current).strip())
                    current = []
                    i += 1
                    continue
                current.append(c)
                i += 1
                continue
            if c == '"' or c == "'":
                end = Preprocessor._skip_string(text, i, c)
                current.append(text[i:end])
                i = end
                continue
            current.append(c)
            i += 1
        return None, lparen_idx

    @staticmethod
    def _stringize(arg: str) -> str:
        s = re.sub(r"\s+", " ", arg.strip())
        s = s.replace("\\", "\\\\").replace('"', '\\"')
        return '"' + s + '"'

    def _substitute_params(self, body: str, params: list[str], args: list[str],
                           file: str, line_no: int, expanding) -> str:
        raw_map = (dict(zip(params, args))
                   if params and len(args) == len(params) else {})
        exp_cache: dict[str, str] = {}

        def expanded(p: str) -> str:
            if p not in exp_cache:
                exp_cache[p] = self._expand_text(raw_map[p], file, line_no, expanding)
            return exp_cache[p]

        out_parts: list[str] = []
        i = 0
        n = len(body)
        while i < n:
            c = body[i]
            if c == '"' or c == "'":
                end = Preprocessor._skip_string(body, i, c)
                out_parts.append(body[i:end])
                i = end
                continue
            if c == "#" and i + 1 < n and body[i + 1] == "#":
                while out_parts and out_parts[-1].isspace():
                    out_parts.pop()
                i += 2
                while i < n and body[i] in " \t":
                    i += 1
                continue
            if c == "#" and raw_map:
                j = i + 1
                while j < n and body[j] in " \t":
                    j += 1
                m = _IDENT_RE.match(body, j)
                if m and m.group(0) in raw_map:
                    out_parts.append(self._stringize(raw_map[m.group(0)]))
                    i = m.end()
                    continue
            m = _IDENT_RE.match(body, i)
            if m:
                name = m.group(0)
                out_parts.append(expanded(name) if name in raw_map else name)
                i = m.end()
                continue
            out_parts.append(c)
            i += 1
        return "".join(out_parts)

def preprocess(
    source: str,
    file: str = "<input>",
    config: Optional[PreprocessorConfig] = None,
) -> tuple[str, list[PPError]]:
    pp = Preprocessor(config)
    output = pp.process(source, file)
    return output, pp.errors
