# Changelog — ngpc_disasm

## 2026-12-20

### Fixed — BIOS call names

- `swi n` was named as if `n` were the BIOS function, so every `swi 1` read
  `BIOS_CLOCKGEARSET`. Games call the BIOS with `swi 1` and the function number in
  `RW3`: the listing now names the call from a constant loaded into `RW3` just before,
  in the same block (`swi 1  ; BIOS call: BIOS_FLASHERS (RW3 = 8)`), and keeps
  `; BIOS call (function number in RW3)` otherwise. Addresses in the vector table
  `0xFFFE00 + 4n` are named `BIOS vector NAME`. Full function table (0 to 26).
  Listing only; the asm900 output is unchanged. README and MANUAL examples replaced
  by real outputs (Stargunner, Dark Arms).

### Added — code copied to RAM, decoded where it runs

- Flow mode finds code the game copies to work RAM and then calls
  (`ld XDE, dst ; ld XHL, src ; ld BC, n ; ldir ; ... call dst`): its ROM bytes get
  a `ramimg_` label and stay data, and a section at the end of the listing decodes
  each image at its run address. Found in 24 retail games, nearly always SNK's flash
  routines (0x73 / 0x62 bytes at 0x6E00). Copies the code never calls into are data
  (save data, tables) and are left alone. Listing only; the asm900 output is unchanged.

### Changed — pointer scan: targets that start like no function

- A pointer-scan target whose first instruction is `halt`, `incf`, `decf`, `ldf`,
  `rcf`, `scf`, `pop SR`, `pop F`, `push F` or `ex F,F'` is no longer tried: no
  function of the measured games starts so. False entry points against linker maps:
  62 → 46 and 10 → 5, no reachable code lost; Metal Slug 1st Mission 88.1 → 88.6 %.
- Tried and dropped: the same test over the target's whole first block. It halved
  the false entry points again, but hand-written games use these instructions inside
  code: Metal Slug fell from 88 % to 64 % of its executed code.

### Changed — fewer false entry points from the pointer scan

- Flow mode was judged against the linker maps of three NgpCraft games,
  disassembled without them: it finds 100 %, 100 % and 99.6 % of the code reachable
  from the entry point (the rest is library code never called, and code copied to
  RAM before it runs).
- Most false pointer-scan entry points were pointers to data starting with `0E` or
  `07`, which decode as a lone `ret` / `reti`. Such targets are no longer tried
  (58 false for 1 real one on the largest game). False entry points: 120 → 62 there,
  18 → 10 on another; no reachable code lost, retail coverage unchanged.

### Changed — flow mode is the default for a whole ROM

- With no `--mode`, a ROM with a header given whole (no `--start` / `--end`) is
  disassembled in flow mode; a range, or a file without a header (raw bytes), stays
  linear. `--mode` still forces either. The MCP tool follows the same rule.

### Added — jump tables as `dl label` (asm900 output)

- In flow mode, each entry of a jump table the code reads and calls is written
  `dl label` instead of `db` bytes, so the table follows its targets when code
  moves (Dark Arms: 3 666 entries, the SNK vector table at 0x200040 included).
  Pointers found only by the pointer scan stay bytes: most of their copies may be
  other data, and a false `dl` would change it once code moves.

## 2026-12-19

### Added (8, same day) — labels on data pointers (asm900 output)

- A 24/32-bit address operand outside jumps and calls (`ld XWA, 0x00200080`,
  `lda XHL, 0x200774`, `ld XIY, (0x2063CE:24)`) is written with the label there, or a
  new `dat_XXXXXX` label on the data: `lda XHL, dat_200774`. asm900 gives a label of a
  `large` section the same 24/32-bit form, so the ROM is rebuilt unchanged, and the
  pointer now follows its data when code is moved. Dark Arms in flow mode: 1 113
  `dat_` labels, 2 105 operands. Values inside a `db` table stay numbers.
- Checked against NgpCraft's own `t900as.py`: it is a v0.1 subset (no `:24`
  suffixes, no bank registers, memory forms need `cpb`/`incw`…), so the asm900
  output targets Toshiba's asm900 only.

### Changed (7, same day) — no more misaligned code in flow mode

- A pointer found by the scan can be four bytes of code not reached yet
  (`21 24 20 00` = `ld A, 0x24 ; ld W, 0x00` reads as 0x202421). When the code
  found later splits every copy of such a pointer, it is withdrawn and the trace
  runs again without it (at most 3 times). Its trial code had been hiding the real
  code there.
- Executed code found from the entry point alone, no instruction misaligned in any
  of the three: Puyo Pop 100 %, Dark Arms 93 %, Metal Slug 1st Mission 88 %.
  A 2 MB ROM takes about 6 s instead of 4.

### Changed (6, same day) — `CB 81` cleared, flow mode reaches more code

- **`CB 81` (`add A, C`) is no longer flagged `!BROKEN`.** Retail *Puyo Pop* runs it
  at 12 places (first 0x201086) and *Metal Slug 1st Mission* at 5 (first 0x244AE6),
  inside ordinary instruction streams (native core coverage, real BIOS). A sold game
  cannot hang on it, so the 2026-03 bisect hang had another cause. 42 CB sub-ops run
  in Dark Arms, Puyo Pop or Metal Slug now decode without a warning; the untested ones
  keep `!SUSPECT`.
- Flow mode follows two more patterns: a table indexed by addition after the
  `sll` (`add XWA, table` or `add XIY, XWA`, then `ld XWA, (XWA)`), and code
  addresses the code stores in memory (`lda XWA, next ; ld (XIX+10), XWA`), tried
  strictly like pointers from data.
- Executed code found from the entry point alone: Puyo Pop 61 → 93 %, Metal Slug
  1st Mission 70 → 85 % (0 misaligned), Dark Arms 85 → 89 %.

### Added (5, same day) — small tools

- Label lines say who calls or jumps there: `sub_200633:  ; 7 refs: 0x200341,
  0x2003AC, 0x2003F9, 0x200466 (+3)`.
- `--max-lines N`: the output stops after N lines with a comment saying how many
  were left out. The MCP tool passes 20 000 by default (`max_lines`, 0 = no
  limit): a whole ROM no longer brings the server down.
- Standard output is UTF-8 when it is a pipe (the MCP server reads it): the
  banner's dash came out as a replacement character. On a console, a character
  its code page lacks becomes `?` instead of a crash. A reader leaving the pipe
  early (`| head`) is no longer a traceback.
- Strings are cut at 64 characters per `db` line (asm900 refuses longer ones).
- Final round trip with these changes: 23 whole ROMs rebuilt byte for byte in
  both modes (SNK, third-party, homebrew, an NgpCraft game).
- Tried and dropped: showing BIOS-font kana strings in data. Even filtered, it
  found alphabet tables and graphics, not text (games use their own encodings).

### Added (3, same day) — asm900 source output

- **`--syntax asm900`**: a source file that Toshiba `asm900` + `tulink` + `tuconv`
  turn back into the same ROM, byte for byte (whole ROM with its header unless
  `--start`; with `-o`, the `.lcf` is written next to it). Labels on branch
  targets, so code can be edited and re-assembled. Size suffixes keep the encoded
  form where asm900 would pick another (`(0x004070:24)`, `(XIX+0x0010:16)`,
  `0x0005:16`, `ld A, 1:3`, `cp E, 0x05:8`, `(-XHL:1)`); bytes no asm900 source
  produces stay `db` with the instruction in a comment. Checked: 4 750 / 4 750
  legal forms; 23 whole ROMs rebuilt in both modes (see below).
  Test: `tests/test_roundtrip_asm900.py` in the standalone repo (SKIP without the
  Toshiba tools).

### Fixed (4, same day) — found by the round trip

- `(-r32)` / `(r32+)` now show their step, `(-XHL:4)`; the step code `11`
  (none) decodes as `db`. Before, the step bits leaked into the register name
  (`(-XHL11)`).
- Q halves of bank registers are named as asm900 does: `QA0`, `QWA0` (were
  `RQA0`, `RQWA0`).
- `(r32+d16)` prints its displacement in hex on 4 digits (`(XIX+0x0010)`), so
  it is told apart from the d8 form.
- Every hardware name is now a comment, the address stays in the operand with
  its encoded width (`ldb (0x6F), 0x4E ; HW_WATCHDOG`, `ld XDE, 0x00009000
  ; SCR1_MAP_BASE`); `jp`/`call`/`lda` keep the width too (`0x004028`).
- `rld` / `rrd` print `A`, not `[A]`.
- Two old shortcuts removed: `C5 r 40+R` was shown as a post-increment store
  (it is `mul RR,(r32+)`), `80 15 ..` as a post-increment load (it is
  `cpir A,(XWA+)`).
- Measured again after the step fix: Dark Arms flow mode finds 85 % of the
  executed addresses (2 misaligned), not 89 %: the old figure counted code
  reached through data decoded as code (`ld HL,(-XBC3)` calling a real routine).

### Added (2, same day)

- **Flow mode** (`--mode flow`, the default stays `linear`). Recursive descent
  from the entry point, `--seed` addresses and the map's code sections: it
  follows interrupt vectors the game installs (`ld XRR,addr` + `ld (0x6FB8..0x6FFF),XRR`,
  and the SNK `lda XIX,table` / `lda XIY,0x6FB8` copy), `call XWA` / `jp XWA`
  jump tables read through `(XHL+WA)` (entry size from `sll 2|3|4`), and code
  pointers found in data (`--no-scan` to turn off; each candidate must pass a
  strict trial decode). Everything never reached is printed as data: `db` rows,
  ASCII strings, long runs summarised (`--full-data` to list them). New labels
  `int_`, `tbl_`, `ptr_`. Measured against code coverage of a native emulator
  run with the real BIOS, from the entry point alone: 89 % of the executed
  addresses of Dark Arms (0 misaligned), 70 % Metal Slug 1st Mission (1), 60 %
  Puyo Pop (2); 100 % of an NgpCraft game's linked code with its map. A 2 MB
  ROM listing drops from 1.5 million lines to about 50 000.
- **Linker maps** (`--map`): `t900ld.py` and Toshiba `tulink` formats. Public
  symbols name labels and annotate data addresses. Standalone test
  `tests/test_flow.py` (synthetic ROM + both map formats).

### Fixed (3, same day)

- **`JP/CALL cc,mem` and `LDA R,mem` notation.** They take the effective address,
  written without parentheses as asm900 requires (`jp NZ,XHL`, `call 0x1234`).
  They were printed `jp NZ,(0x1234)`, and an absolute target got no label.
  `tests/test_legal_forms.py` now demands the asm900 notation (4 750 / 4 750).
- **27 CB sub-ops executed by retail Dark Arms** (native emulator, real BIOS,
  6 000 frames: `04 05 1C 60 61 69 89 8A 8D 8F A1 A2 A3 CA CC CF D8 D9 DA DB DC DF EE F1 F2 F7 FE`)
  no longer carry a warning. `CB 81` (`add A,C`) and the other byte-ALU sub-ops
  keep `!BROKEN`.
- **Hardware name in comments.** A memory operand kept the address but its
  comment repeated the address (`ld (0x6FCC),XWA ; = 0x6FCC`); the comment now
  gives the name (`; VBL_VECTOR_LO`). A name shown in the comment is no longer
  repeated by the `; -> label` cross-reference.

### Added

- **Whole legal universe checked against asm900.** Every form of the Toshiba
  code table (TLCS-900/L1 catalogue, appendix B), over 16 addressing modes
  (incl. 24-bit absolute, d16, register index, pre-decrement/post-increment)
  and 3 register sets: 4 750 instructions assembled by `asm900.exe`. All decode
  with the assembled length, no false `!UNDEFINED` / `!BROKEN`, and the same
  mnemonic and operands. No decoder change was needed. The bytes are frozen in
  the standalone repo's `tests/legal_forms.tsv`; `tests/test_legal_forms.py`
  re-runs the check without any Toshiba tool (the decoder of 2026-11-03 fails
  39 of them: the forms added on 2026-12-15).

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
