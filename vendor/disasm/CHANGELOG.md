# Changelog — ngpc_disasm

## 2026-12-15

### Changed (3, same day — console result)

- **`link r, +N` is NOT a silicon bug.** ROM `hw_test_link_xiy` on a real NGPC
  (2026-12-15): `link XIY,dd` with dd = -8 / 0 / +4 / +8 gives exactly Toshiba's
  values (`PUSH r ; LD r,XSP ; ADD XSP,dd`). A positive frame size raises XSP
  back over the saved register (past +4, over the caller's data); the old
  "N>=5 broken on silicon" bisect ran positive sizes. The warning is now
  `!SUSPECT positive frame …` on **any** register and **any** N > 0, and
  suggests `link r, -N`. The prologue marker follows (and also recognises
  negative frames).

### Fixed (2, same day)

- **`LINK` warning narrowed to `XIY`.** It fired on any register (`link XWA, 8`)
  although the documented failure (`LINK_XIY_N_GE_5`) is about `XIY` only. The
  text now reads `!BROKEN LINK XIY, N=…` and recalls Toshiba's definition
  (`PUSH r ; LD r,XSP ; ADD XSP,dd`): a positive frame size raises XSP back over
  the saved register, so the observed failure may be that sign.
- MANUAL: `D8..DF` + `0xB8..0xBF` is `EX R, r` (Toshiba code map), not a
  "silicon-broken gap"; shift-by-A `0xF8..0xFF` is not shown broken either.
  Neither was ever flagged by the code.

### Fixed

- **Register group checked against the Toshiba code map** (TLCS-900/L1 catalogue,
  appendix C p170 + appendix A size columns). Forms that do not exist at the
  operand size no longer print as plausible instructions: `link A` / `unlk BC`
  (long only), `daa BC` (byte only), `extz A` (word/long only), and on a long
  register `cpl`, `neg`, `mul`/`div` (both forms), `djnz`, `scc`, `ex`,
  `cp r,#3`, `andcf`…`stcf`, `res`/`set`/`chg`/`bit`/`tset`. In graphics data
  the old decoder showed e.g. `EA 55` as `div XIY, XDE`; it is now a 2-byte `db`
  flagged `!UNDEFINED`. Byte `mul`/`div` with an even `RR` / `rr` code
  ("Specification not possible!") gets the same flag.

### Added

- `BS1F` / `BS1B A, r`, `MIRR r`, `MULA rr` (word), `PAA r` (word/long),
  `MINC1/2/4` and `MDEC1/2/4 num, r` (the code stores `num - step`; shown as
  `num`). Checked on the manual's examples: `DC 38 07 00` = `minc1 0x0008, IX`,
  `DE 3E 7C 00` = `mdec4 0x0080, IZ`, `EE 14` = `paa XIZ`, `DC 19` = `mula XIX`.
- `!UNDEFINED` annotation for the undefined first bytes (`01`, `04`, `1F`,
  `50..57`, `C6`/`D6`/`E6`/`F6`) and register sub-ops `1A`, `1B`, `3B`, `3F`:
  on silicon they raise INTUNDEF and the NGPC BIOS handler powers the console
  off — measured on a real NGPC on 2026-12-15 for `01`, `04`, `C9 1A/1B/3B/3F`.

## 2026-11-03

### Fixed

- **`D0..D5` decode as the word memory family.** The legacy "broken D0..D7
  word-register ALU prefix" handler and the `D1` fallback caught these bytes
  before the general memory decoder, printed `!BROKEN` and consumed the wrong
  length, which desynced everything after them. They now go through the same
  path as `C0..C5` / `E0..E5`: `D2 AF 4D 00 61` = `incw 1,(0x004DAF)`,
  `D1 16 42 3F 02 00` = `cpw (0x4216),0x0002`, `D1 66 40 64` = `incw 4,(0x4066)`.
  On SNK vs. Capcom MotM the `!BROKEN` count drops from 32 231 to 227.
  Reported by an outside user reversing the NGPC↔Dreamcast link library.
- **`0x58..0x5F` = `pop XWA..XSP`, `0x50..0x57` undefined.** The two rows were
  swapped: every SNK epilogue (`5D 5C 0E` = `pop XIY / pop XIX / ret`) showed as
  unknown bytes. Checked against asl and asm900 (`pop XWA` = `58`).
- **Size suffix** on memory operations with no register operand: `inc`/`dec`,
  `push`, shifts, ALU `(mem),#`, `ld (nn),(mem)`, block ops. `C1 66 40 61` =
  `inc 1,(0x4066)`, `D1 66 40 61` = `incw 1,(0x4066)`. None of them has a long
  form: asm900 refuses `incl`/`pushl`/`srll`/`addl (mem),#`, so `E0..E5` + those
  sub-ops now decode as `db` (asl accepts them; asm900 is the reference).
- **Indexed modes `(r32+r8)` / `(r32+r16)`.** The index register is an extended
  register code, not a 3-bit index: `C3 03 EC E0` is `(XHL+A)`, was `(XHL+W)`.
  Only mode bytes `03` / `07` are accepted; other `xxxxxx11` bytes are data.
- **Block ops** decode only on register-indirect modes, with their real pointer
  pair: `85 10` = `ldi (XIX+),(XIY+)`, `95 11` = `ldirw (XIX+),(XIY+)` (was
  printed with `XDE`/`XHL`). `84 10` (legacy t900as LDIW) is kept but flagged
  as non-standard.
- Merged with the standalone repo (D0..D7 / CB / D8 comments, header colour
  flag read at `0x23`): both copies are identical again, docs included.

Verification: the emulator's asm900 table (`tests/data/asm900_source_memory_group.tsv`,
930 encodings from the official assembler) now decodes 930/930 (was 500/930);
every distinct instruction form in MotM, KoF R-2 and Bikkuriman 2000
re-assembled with asl and decoded back.

## 2026-09-28

### Fixed

- **`C7` / `D7` / `E7` are the extended-register escapes, not a "broken D0..D7
  prefix".** `D7 FA 04` was printed as `rl A,SP ; !SUSPECT` followed by an
  unknown byte; it is `push QIZ` (and `D7 FA 05` = `pop QIZ`), emitted by cc900
  in ordinary function prologues. The false alarm led a user to rewrite correct
  functions. The three escapes now decode their register code (current bank,
  previous bank `'`, absolute bank `R..n`; byte / word / Q-half / long names)
  and hand the tail to the normal register decoder. Map checked against the
  official assembler: `C7 31 A9` = `ld RW3,1`, `C7 F0 A9` = `ld IXL,1`,
  `C7 E2 A9` = `ld QA,1`, `D7 30 A9` = `ldw RWA3,1`, `C7 F0 0A C0` = `div IX,0xC0`.
- **MUL/MULS/DIV/DIVS destination at BYTE size.** The 3-bit RR field is not an
  index: at byte size only odd codes exist (001 WA, 011 BC, 101 DE, 111 HL).
  `CE 53` (what cc900 emits for `u16 % u8`) is `div BC,H`, not `div HL,H`;
  `CD 08 07` is `mul DE,7`, not `mul IY,7`. Fixed in the register, immediate
  and memory forms.
- The `CB 0x40..0x5F` carve-out of 2026-07-08 had not reached this copy:
  `CB 51` (`div WA,C`) is no longer flagged.

## 2026-07-08

### Fixed

- **Byte reg-reg mul/div (`CB 0x40..0x5F`) no longer flagged.** Flashed HW test
  `hw_test_bytediv` on real NGPC proved byte `mul/muls/div/divs` with C as source
  (canonical `CB 51 = div A,C`) executes and is correct — it is NOT part of the
  `add A,C` (`CB 81`) silicon hang. `decode_zz_r` now emits no warning for
  `CB 0x40..0x5F`; the residual `!SUSPECT CB xx` message for other untested
  C-source sub-ops notes the mul/div carve-out. The `CB 81` `!BROKEN` flag is
  unchanged. `_zz_regs` docstring/comments updated to the sub-op-specific nuance.
- Mirror note: this file is a dist mirror; the durable edit belongs to upstream
  `NgpCraft_Disasm/`.

## 2026-04-20

Audit pass focused on closing the gap between what the README/MANUAL claim and
what the code actually does, plus making the CLI behave correctly under
unhappy-path conditions (missing file, bad hex, reversed range).

### Fixed

- **CB family broken-opcode flag now emitted.** The README has long claimed
  that `CB xx` (byte ALU using the C register as source) hangs on NGPC silicon
  and should be flagged `; !BROKEN`, but the decoder was silently producing
  `add A, C` (and friends) with no warning. `_zz_regs(b)` now returns
  `is_broken=True` when `b == 0xCB`; `decode_zz_r` emits
  `!BROKEN CB family (byte ALU C-source) — silicon hang, use CF (L-source) instead`.
  Other byte-ALU prefixes (C8 W-source, C9 A-source, CA B-source, CC..CF) are
  confirmed safe (CC900 production code uses them).
  Validated against `bisect_j8z13 (2026-03-22)`.
- **`adc W, B` (`CA 90`) broken-instruction detection.** TLCS-900 `adc W, B`
  silently produces wrong high-byte results when `W > 0` on NGPC. The decoder
  now flags this specific `(prefix, sub-op)` pair with
  `!BROKEN adc W,B fails when W>0 (silicon) — keep W==0 or restructure`.
  Static disassembly cannot know the runtime value of `W`, so the warning is
  unconditional — left to the reader to verify intent.
- **Friendly error on missing / unreadable ROM file.** `open(args.rom, 'rb')`
  used to dump a Python traceback on `FileNotFoundError` / `PermissionError`.
  Now: clean stderr message (`[ngpc_disasm] error: ROM file not found: …`)
  and `sys.exit(1)`.
- **Friendly error on bad hex CLI argument.** `int(args.start, 16)` on
  `--start xyz` used to throw `ValueError`. Now routed through a `_parse_hex`
  helper that prints a clear message and exits with code 2.
- **Friendly error on `--start > --end`.** Used to silently produce empty
  output. Now: clear stderr message with both values in hex, exits with
  code 2.
- **Friendly error on `--output` write failure.** Wrapped in `try/except OSError`
  with stderr message + `sys.exit(1)`.
- **Explicit `sys.exit(0)` on success.** `main()` previously fell off the end,
  relying on Python's implicit-zero behaviour. Now the success path is explicit
  so script-level wrappers (CI, MCP) get a reliable signal.

### Documentation

- `_zz_regs` docstring updated to list the two confirmed silicon bugs (CB and
  D0..D7) with fix recipes inline. README claims now match implementation.
- `--base` / `--start` / `--end` help text now mentions "with or without 0x
  prefix" — `int(s, 16)` already handled both, but it was undocumented.

### Notes

- The MCP server (`@ngpcraft/mcp`) consumes this script through
  `vendor/disasm/ngpc_disasm.py`. The same edits were synced into the workspace
  copy of NgpCraft_Disasm and into the MCP
  vendor snapshot.
- Bug-DB entry `CB_FAMILY_BROKEN` in `bugs_silicon.json` was tightened: the
  scope is "0xCB prefix specifically" (validated `CB 81`); the broader "C-prefix
  family" wording was removed because C8/C9/CA/CC..CF are confirmed safe.

### Skipped (audited but no fix applied)

- **Inline HW-register annotations inside operand strings.** Style remains
  `ld XIY, 0x6FCC  ; HW_VBL_ISR_PTR`. Standard assemblers (including
  `t900as.py`, `asm900.exe`) honour `;` line-comments mid-line, so round-trip
  is preserved in practice. Restructuring output emission to separate
  comments was judged disproportionate.
- **Conditional ALU forms (`adc cc, reg` etc.).** Audit raised this as a
  potential gap, but no failing test case was provided and the Toshiba
  TMP95C061BFG datasheet treatment is ambiguous. Left for a future pass with
  a concrete reproducer.
- **Strict header validation** — homebrew without an SNK header continues to
  fall back silently to `(no header)`. Adding a bounds check on entry-point
  was rejected as a false-positive risk for hand-rolled ROMs.

---

Earlier history not tracked in this file.
