# ngpc_disasm — User Manual

**NgpCraft NGPC/NGP Disassembler**  
Single-file Python disassembler for Neo Geo Pocket Color / Neo Geo Pocket ROMs.  
Full TLCS-900/L1 decoder with NGPC-specific hardware register annotations.  
Implements the official Toshiba TMP95C061BFG datasheet (ALT00146).

Released under the **MIT License** — free to use, modify, and redistribute.  
Part of the [NgpCraft](https://github.com/ngpcraft) open-source toolchain.

---

## Requirements

- Python 3.6+
- No external dependencies

---

## Quick Start

```bash
# Whole ROM: flow mode by default (code followed from the header entry point
# and the interrupt vectors, everything else shown as data)
python ngpc_disasm.py game.ngc

# An address range: linear mode by default (every byte decoded)
python ngpc_disasm.py game.ngc --start 0x200040 --end 0x200200

# Source that Toshiba asm900 re-assembles into the same bytes
python ngpc_disasm.py game.ngc --syntax asm900 -o game.asm

# Write output to file
python ngpc_disasm.py game.ngc -o game_disasm.asm

# Raw binary (no ROM header) at a custom base address
python ngpc_disasm.py code.bin --base 0x200040
```

---

## Command-Line Options

| Option | Description |
|--------|-------------|
| `input` | ROM file to disassemble (`.ngc`, `.ngp`, or raw `.bin`) |
| `--base ADDR` | ROM base address in memory (default: `0x200000` for NGPC ROMs) |
| `--start ADDR` | First address to disassemble (default: just after the 64-byte header, or `--base` for a file without header) |
| `--end ADDR` | Last address to disassemble (default: end of file) |
| `-o FILE` | Write output to FILE instead of stdout |
| `--map FILE` | Linker map, `t900ld.py` (NgpCraft) or Toshiba `tulink` format, detected automatically. Public symbols name the labels and annotate data addresses; in flow mode each code section start and each symbol inside a code section is an entry point |
| `--mode linear\|flow` | `flow`: follow the code (see [Flow mode](#flow-mode)), the default for a whole ROM with a header. `linear`: decode every byte from `--start` to `--end`, the default when a range is given or the file has no header |
| `--seed ADDR` | Flow mode: one more entry point. Repeat the option for several |
| `--no-scan` | Flow mode: skip the pointer scan (ROM addresses found in data are not tried as code) |
| `--full-data` | Flow mode: print every data byte. By default a data run over 256 bytes is shown as one summary line |
| `--max-lines N` | Stop after N output lines; a last comment line says how many were left out (default 0: no limit). A cut asm900 source does not assemble |
| `--syntax listing\|asm900` | `listing` (default): the annotated listing. `asm900`: a source file Toshiba asm900 re-assembles into the same bytes (see [asm900 source output](#asm900-source-output)) |

All addresses accept hex with or without the `0x` prefix (`0x200040` or
`200040`).

### Exit codes

- `0` — success
- `1` — ROM file missing, unreadable, or output file cannot be written
- `2` — bad CLI arg (non-hex address, `--start` greater than `--end`)

Errors print a single-line stderr message rather than a Python traceback,
so the tool can be wrapped cleanly in shell scripts and CI pipelines.

---

## Output Format

```
; ============================================================
; NgpCraft Disassembler — Stargunner.ngc
; Title    : NGPC2026
; System   : NGPC Color  (Licensed)
; ROM size : 2097152 bytes (2048.0 KB)
; Base     : 0x200000
; Entry    : 0x2079C5
; Soft ID  : 0x0000
; ============================================================

; --- ROM Header (64 bytes) ---
0x200000: (header — 64 bytes, entry = 0x2079C5)

; flow mode: 4028 instructions reached from 1 seed(s), 2 interrupt vector(s) and 0 jump table(s) (0 entries); everything else is data
; pointer scan: 4 entry point(s) found as ROM addresses in data (labels ptr_XXXXXX)
;   vector 0x6FB8 -> 0x20D0B0
;   vector VBL_VECTOR_LO (0x6FCC) -> 0x20D0B1
0x200040:                   db       "OPTIONS", 0x00
0x200048:                   db       "CONTINUE"
          ; ... 0x7975 more bytes of data, up to 0x2079C4 (--full-data to list them)

entry_point:
0x2079C5: 2E                push     IZ
0x2079C6: 1D D5 D0 20       call     0x20D0D5  ; -> sub_20D0D5
0x2079CA: 1D A8 D1 20       call     0x20D1A8  ; -> sub_20D1A8
```

(Stargunner, a homebrew game, in the default flow mode.)

### Line format

```
ADDR: hex_bytes        MNEMONIC  OPERANDS    ; comment/annotation
```

- `ADDR` — 24-bit ROM address (always `0x2xxxxx` for cartridge code)
- `hex_bytes` — raw bytes of the instruction, space-separated
- Annotations appear as `; comment` on the same line

---

## Labels

Branch and call targets are collected first (by a linear sweep in linear mode, by
the code tracer in flow mode), then the listing is printed with the labels in place.

Labels are generated automatically:

| Prefix | Meaning |
|--------|---------|
| `entry_point:` | ROM entry point (from header) |
| `sub_2XXXXX:` | Target of a `call`/`calr` instruction |
| `loc_2XXXXX:` | Target of a `jp`/`jr`/`jrl`/`djnz` instruction |
| `int_2XXXXX:` | Flow mode: interrupt handler the game installs in a vector (`0x6FB8..0x6FFF`) |
| `tbl_2XXXXX:` | Flow mode: jump table (the table itself, shown as data) |
| `ptr_2XXXXX:` | Flow mode: code found through a ROM address stored in data |
| `ramimg_XXXXXX:` | Flow mode: code the game copies into work RAM and runs there (see [Flow mode](#flow-mode), *Code copied to RAM*) |
| `dat_XXXXXX:` | `--syntax asm900` only: data whose address an instruction uses |
| *map name* | With `--map`: the linker's public symbol (`_main`, `_vbl_handler`…) replaces the generated label |

Labels appear on the line immediately before the labeled instruction, and call/jump operands include a cross-reference comment: `; -> sub_200100`. The label line itself says who calls or jumps there (the first four, then the count of the others):

```asm
sub_200090:  ; 1 ref: 0x200049
sub_200633:  ; 7 refs: 0x200341, 0x2003AC, 0x2003F9, 0x200466 (+3)    (Dark Arms, flow mode)
```

A jump-table entry counts the table as its caller.

---

## Hardware Register Annotations

Any instruction that references a known NGPC hardware address is annotated automatically.

### Examples

```asm
0x2008F1: C1 82 6F 21       ld       A, (0x6F82)  ; HW_JOYPAD
0x20D112: F1 CC 6F 61       ld       (0x6FCC), XBC  ; VBL_VECTOR_LO
```

(Dark Arms and Stargunner.)

The address stays in the operand, written with the width of its encoding
(`0x6F` = 8-bit, `0x6F82` = 16-bit, `0x006F82` = 24-bit), and the name goes in the
comment: the line is still valid asm900 source (changed 2026-12-19; names used to
replace the address inside the operand).

### Known registers

**CPU I/O (0x0000–0x00FF)**

| Address | Name | Description |
|---------|------|-------------|
| `0x0020` | `HW_TRUN` | Timer run control |
| `0x006F` | `HW_WATCHDOG` | Write `0x4E` to reset watchdog |
| `0x007C`–`0x007F` | `HW_DMA0V`–`HW_DMA3V` | DMA channel vectors |

**Memory-mapped (0x6F80–0xA000)**

| Address | Name | Description |
|---------|------|-------------|
| `0x6F82` | `HW_JOYPAD` | Joypad state (read) |
| `0x6F91` | `HW_OS_VERSION` | `0`=NGP mono, `!0`=NGPC color |
| `0x6FCC` | `VBL_VECTOR_LO` | VBlank ISR vector low word |
| `0x6FCE` | `VBL_VECTOR_HI` | VBlank ISR vector high word |
| `0x8002` | `K2GE_TRANSPARENCY` | K2GE transparency color |
| `0x8008`–`0x800B` | `K2GE_SCR1/2_SCROLL_X/Y` | Scroll plane offsets |
| `0x8800` | `SPR_VRAM_BASE` | Sprite VRAM (64 sprites × 4 bytes) |
| `0x9000` | `SCR1_MAP_BASE` | Scroll plane 1 tilemap |
| `0x9800` | `SCR2_MAP_BASE` | Scroll plane 2 tilemap |
| `0xA000` | `TILE_RAM_BASE` | Character/Tile RAM |

---

## BIOS Call Annotations

Games call the BIOS with `swi 1`, the function number in `RW3` (the number after
`swi` is not the BIOS function). When `RW3` is loaded with a constant shortly before,
in the same block, the listing names the function:

```asm
0x200732: F9                swi      1  ; BIOS call: BIOS_FLASHERS (RW3 = 8)
0x20074D: F9                swi      1  ; BIOS call: BIOS_FLASHWRITE (RW3 = 6)
```

(Dark Arms.) When the number is not found, the comment stays
`; BIOS call (function number in RW3)`. Code that calls through the vector table
at `0xFFFE00 + 4 × n` gets the name on the address:

```asm
0x24D3EE: 44 00 FE FF 00    ld       XIX, 0x00FFFE00  ; BIOS vector BIOS_SHUTDOWN
```

| n | Name | n | Name |
|---|------|---|------|
| 0 | `BIOS_SHUTDOWN` | 16 | `BIOS_COMINIT` |
| 1 | `BIOS_CLOCKGEARSET` | 17 | `BIOS_COMSENDSTART` |
| 2 | `BIOS_RTCGET` | 18 | `BIOS_COMRECIVESTART` |
| 4 | `BIOS_INTLVSET` | 19 | `BIOS_COMCREATEDATA` |
| 5 | `BIOS_SYSFONTSET` | 20 | `BIOS_COMGETDATA` |
| 6 | `BIOS_FLASHWRITE` | 21 | `BIOS_COMONRTS` |
| 7 | `BIOS_FLASHALLERS` | 22 | `BIOS_COMOFFRTS` |
| 8 | `BIOS_FLASHERS` | 23 | `BIOS_COMSENDSTATUS` |
| 9 | `BIOS_ALARMSET` | 24 | `BIOS_COMRECIVESTATUS` |
| 11 | `BIOS_ALARMDOWNSET` | 25 | `BIOS_COMCREATEBUFDATA` |
| 13 | `BIOS_FLASHPROTECT` | 26 | `BIOS_COMGETBUFDATA` |
| 14 | `BIOS_GEMODESET` | | |

Only the annotated listing names calls; `--syntax asm900` output is unchanged.
(Changed 2026-12-20: older versions named every `swi n` as if `n` were the BIOS
function, so every `swi 1` read `BIOS_CLOCKGEARSET`.)

-----|------|
| 0 | `BIOS_SHUTDOWN` |
| 1 | `BIOS_CLOCKGEARSET` |
| 2 | `BIOS_RTCGET` |
| 5 | `BIOS_SYSFONTSET` |
| 6 | `BIOS_FLASHWRITE` |
| 8 | `BIOS_FLASHERS` |
| 9 | `BIOS_ALARMSET` |

---

## Broken Opcode Detection

Instructions that are **known to crash or hang on NGPC silicon** are annotated with `; !BROKEN`;
instructions in a family under suspicion, never proven either way, get `; !SUSPECT`.

> **`D0..D7` is no longer flagged (fixed 2026-11-03).** `D0..D5` are the **word** members of
> the memory-addressing family, decoded exactly like `C0..C5` (byte) and `E0..E5` (long):
> `D2 AF 4D 00 61` = `incw 1, (0x004DAF)`, `D1 16 42 3F 02 00` = `cpw (0x4216), 0x0002`.
> `D7` is the word extended-register escape (`D7 FA 04` = `push QIZ`). The word
> register-direct prefix is `D8..DF`. Older versions printed these bytes as a
> `!BROKEN … word-reg ALU prefix` and lost the instruction length, which desynced the code
> that followed.

### Known broken opcodes on NGPC silicon

| Opcode(s) | Issue | Suggested fix |
|-----------|-------|---------------|
| `D0 C8..CF lo hi` (2026-05-20 crash) | The `stargunner_j16_C4_phase4_BROKEN_HW_20260520.ngc` **HW crash on 2026-05-20 was real**, but its cause was a toolchain **mis-emission**: it emitted `D0` intending a word-register-immediate (`<alu> WA, imm16`) — however `D0` is a **memory-addressing mode**, so the bytes executed as garbage. This is a code-generation bug, **not** a silicon defect. CC900 emits 0 instances of `<alu> WA, imm` and instead byte-splits. | Byte-split: `ld HL, imm; <alu> A, L; <carry> W, H` (the CC900 pattern, used for 25+ years) |
| `CB xx` (byte-ALU sub-ops not seen in a retail game) — `!SUSPECT` | Byte ALU using R8[3]=C as source. A 2026-03-22 bisect blamed `add A, C` (CB 81) for a hang, but retail games execute CB 81 (see the note below), so that hang had another cause. 42 sub-ops are cleared by retail code and the byte **MUL/DIV** sub-ops (`0x40..0x5F`) by hardware test; the rest are untested. | None needed for the cleared sub-ops. For an untested one, `C8..CF` with another source register (e.g. `add A, L` = CF 81) avoids the question |
| `link r, +N` (any N > 0, any register) — `!SUSPECT` | **Not a silicon bug** (ROM `hw_test_link_xiy`, real NGPC 2026-12-15: `dd` = −8 / 0 / +4 / +8 give exactly Toshiba's values). `LINK r,dd` = `PUSH r ; LD r,XSP ; ADD XSP,dd`: a **positive** `dd` raises XSP back over the saved register (and past +4 over the caller's data), so the next pushes destroy them. The old "N≥5 broken" bisect ran positive frame sizes. | Locals need a **negative** frame: `link XIY, -N` (or `link XIY, 0` then pushes / `add XSP, -N`) |
| `adc W, B` when W > 0 | High-byte add produces wrong result silently | Keep W=0 (count ≤ 255) or split the add manually |

> **Note:** `D0..D5` (word memory forms: `LD R16, (abs16)`, `incw 1, (abs24)`, `cpw (mem), #16`, …) are ordinary instructions and decode without a warning. The CB warning fires only on prefix `0xCB` **and only for its byte-ALU sub-ops** — the byte mul/div sub-ops (`0x40..0x5F`, e.g. `CB 51` = `div A, C`) decode without a warning (HW-cleared, see the correction note below). The surrounding C8..CF family (W/A/B/D/E/H/L sources) is confirmed safe by CC900 production code.

> **Correction (HW-confirmed 2026-07-08):** the **byte** mul/div register-to-register sub-family (`CB` sub-op `0x40..0x5F`; canonical `CB 51` = `div A, C`) is **not broken** — test ROM `hw_test_bytediv` on a real NGPC: `div A, C` with `WA=0x1F64`, `C=0x64` produced `WA=0x2450` (quotient `0x50`, remainder `0x24`), and the instruction is used by retail `mr_robot`. This narrows the `CB xx` broken-set: **only the non-mul/div CB byte-ALU sub-ops stayed under suspicion** (since 2026-12-19, retail games clear CB 81 and 41 others, see below); the byte mul/div sub-ops are HW-cleared, paralleling the WORD mul/div clearing (`D8..DF` sub-op `0x40..0x5F`, `hw_test_muldiv` 2026-07-06). The decoder still decodes these bytes as `div A, C`/`mul`/`divs`; only the `!BROKEN` annotation was narrowed.

> **Correction (HW-confirmed 2026-07-03):** `D8..DF` is a **16-bit WORD** register prefix (`R16`, WA…SP), **not** a 32-bit long-register prefix, and its ALU register-to-register forms are **not broken** — so `D8..DF` no longer appears in this table. Real-hardware test on a flashed NGPC ROM: `D8 89` (= `ld BC, WA`) with `XWA=0x11223344`, `XBC=0xAAAAAAAA` produced `XBC=0xAAAA3344` — a clean word copy (high 16 bits preserved); `D9 1C` (= `djnz BC`) with `XBC=0x00020000` produced `XBC=0x0002FFFF` (word decrement). The genuine 32-bit long prefix is `E8..EF` (`E8 89` = `ld XBC, XWA`). The earlier "broken working-bank long-register" belief was a size-classification error: `D8 8B` was read as the 32-bit `ld XHL, XWA` but is really the 16-bit `ld HL, WA`, which is why the toolchain's `_emit_copy_xwa_to_xhl` byte-split (2026-05-20) appeared necessary — the correct 32-bit copy is simply `E8 8B`. **The mul/div register-to-register sub-family (`D8..DF` sub-op `0x40..0x5F`; canonical `D9 50` = `div WA, BC`) is likewise HW-confirmed *not* broken** — test ROM `hw_test_muldiv` on a real NGPC (2026-07-06): `div WA, BC` with `XWA=0x000003E8`, `BC=0x000A` produced `XWA=0x00000064` (quotient 100 + remainder), disproving the old silicon-hang belief and paralleling the `add r+r` clearing (2026-07-05). **Correction (2026-12-15):** `0xB8..0xBF` is **not a gap**: the Toshiba code map (TLCS-900/L1 catalogue p170) gives it to `EX R, r` (byte and word; `D9 B8` = `ex WA, BC`), and it decodes without a warning. Shift-by-A (`0xF8..0xFF`, e.g. `D8 FF` = `srl A, WA`) is likewise an ordinary instruction (count = A<3:0>, 0 meaning 16); no hardware test has shown it broken, and the disassembler flags neither.

> **Synchronisation:** the broken-set above mirrors the NgpCraft toolchain's hardware-validation history (`stargunner_j16_C4_phase4*` test ROMs) and the NgpCraft_emulator `core/quirks_db.json` `cpu.d0_d7_non_immediate` and `cpu.link_xiy_large_frame` entries. (The former `cpu.d8_df_register_to_register` quirk was retired 2026-07-03 once real hardware proved `D8..DF` is a working 16-bit word prefix — see the correction note above.) When the toolchain or emulator quirk database bumps, this table is the resync target.

> **CB sub-ops run by retail games (2026-12-19):** native emulator runs of three retail
> games (real BIOS, code coverage) execute 42 CB sub-ops:
> `04 05 0A 1C 31 33 60 61 62 64 69 6E 81 83 89 8A 8D 8E 8F A1 A2 A3 C8 CA CC CD CF D8 D9 DA DB DC DE DF E5 EE EF F1 F2 F4 F7 FE`
> (*Dark Arms Beast Buster*: 27 of them; *Puyo Pop* and *Metal Slug 1st Mission* add the
> others). **`CB 81` (`add A, C`) is among them**: Puyo Pop runs it at 12 places (first
> 0x201086), Metal Slug at 5 (first 0x244AE6), inside ordinary instruction streams. A sold
> game cannot hang on it, so CB 81 is no longer flagged `!BROKEN`. These 42 decode without
> a warning; the other byte-ALU sub-ops keep `!SUSPECT`. In flow mode the pointer scan
> refuses a trial decode that meets a `!BROKEN` or `!UNDEFINED` warning (not a `!SUSPECT`
> one); code reached by a real branch is decoded whatever its warning.

> **About the `adc W, B` warning:** static disassembly cannot know the runtime value of `W`. The flag is unconditional — the reader is expected to verify intent. A safe `adc W, B` with `W==0` will still be flagged.

---

## Instruction Coverage

The decoder handles the full TLCS-900/L1 instruction set as documented in the TMP95C061BFG datasheet:

| Category | Instructions |
|----------|-------------|
| Fixed opcodes | `NOP`, `RET`, `RETI`, `RETD d16`, `EI n`, `DI`, `HALT`, `LDX`, `CALR d16`, `JP`, `CALL` |
| Flag / SR ops | `RCF`, `SCF`, `CCF`, `ZCF`, `INCF`, `DECF`, `LDF n`, `EX F,F'`, `PUSH`/`POP` SR/A/F |
| Load immediate | `LD R8, #imm8` / `LD R16, #imm16` / `LD R32, #imm32` |
| Stack | `PUSH`/`POP` R16/R32 |
| Branches | `JR cc, d8`, `JRL cc, d16`, `DJNZ r, d8`, `SCC cc, r` |
| Register ALU | `ADD`, `ADC`, `SUB`, `SBC`, `AND`, `XOR`, `OR`, `CP` (R,r and R,#imm) |
| Register ops | `LD R,r`, `INC`, `DEC`, `CPL`, `NEG`, `EXTZ`, `EXTS` (word/long), `DAA` (byte), `PAA` (word/long), `MIRR` (word), `BS1F` / `BS1B A, r` (word) |
| Modulo / MAC | `MINC1/2/4 num, r`, `MDEC1/2/4 num, r` (word; the code stores `num - step`, shown as `num`), `MULA rr` (`D8+r : 19`, destination shown as the long register) |
| Stack frame | `LINK r32, d16`, `UNLK r32` |
| Indirect loads | `LD R, (r32)`, `(r32+d8)`, `(-r32)`, `(r32+)`, `(abs8)`, `(abs16)`, `(abs24)`, `(r32+R)`, `(r32+d16)`. Pre-decrement / post-increment show their step as asm900 writes it, `(-XHL:4)`, `(XIX+:1)` (1, 2 or 4 from the low 2 bits of the code; `11` is no step and decodes as `db`). `(r32+d16)` prints its displacement in hex on 4 digits, `(XIZ+0x1234)`, `(XIX+0x0010)`, so it is not confused with the d8 form `(XIX+16)` |
| Indirect stores | `LD (r32+d8), R`, `LD (mem), R` (all register sizes), `LD (mem), #imm` |
| B0+mem forms | `JP/CALL cc, mem`, `LDA R, mem`, `LDAR R, $+d16`, `POP/POPW (mem)`. Jumps, calls and `lda` take the address itself and are written without parentheses, as asm900 requires (`jp NZ, XHL`, `call 0x1234`, `lda XWA, XIX+0x10`); an absolute target is a branch target for the labels (fixed 2026-12-19: was printed `jp NZ, (0x1234)` with no label) |
| Bit manipulation | `BIT`, `RES`, `SET`, `CHG`, `TSET`, `ANDCF`, `ORCF`, `XORCF`, `LDCF`, `STCF` |
| Shifts/rotates | `RLC`, `RRC`, `RL`, `RR`, `SLA`, `SRA`, `SLL`, `SRL` (register, immediate count, and memory forms) |
| Block copy/compare | `LDI`, `LDIR`, `LDD`, `LDDR`, `CPI`, `CPIR`, `CPD`, `CPDR`, `LDIW`, `LDIRW` |
| Multiply/Divide | `MUL RR, r` / `MUL RR, #imm`, `MULS`, `DIV`, `DIVS` (register and immediate forms) |
| RLD/RRD | Rotate BCD digit through accumulator |
| LDC | `LDC cr, r` / `LDC r, cr` — DMA registers annotated (`DMAC0`, `DMAS0`, `DMAD0`, `DMAM0`…) |
| Extended-register escapes | `C7` / `D7` / `E7 <register code> <op>` = byte / word / long. Same instruction set as the short `C8+r` / `D8+r` / `E8+r` forms, with the register named by a full 8-bit code: `0xE0..0xFF` current bank, `0xD0..0xDF` previous bank (`XWA'`), `0x00..0xCF` absolute bank (`RA3`, `RWA3`, `XHL3`), plus the Q halves and IX/IY/IZ/SP bytes. A Q half of a bank register is `QA0`, `QW1`, `QWA0`, `QHL3` (asm900 names; printed `RQ…` before 2026-12-19). Checked against asm900: `C7 31 A9` = `ld RW3,1`, `C7 30 CF 80` = `cp RA3,0x80`, `D7 FA 04` = `push QIZ`, `E7 3C 8D` = `ld XIY,XHL3`. |
| Undefined codes | Checked against the Toshiba code maps (TLCS-900/L1 catalogue, appendix C, p169-p172): a register-group sub-op that does not exist at the operand size (`link A`, `daa BC`, `scc` / `ex` / `mul` / `cp r,#3` on a long register, byte `mul` with an even `RR` code…) decodes as a 2-byte `db` flagged `!UNDEFINED`, never as a plausible instruction. On silicon an undefined code raises INTUNDEF and the NGPC BIOS powers the console off (measured 2026-12-15 for `01`, `04`, `C9 1A/1B/3B/3F`). |
| Proof | `tests/test_legal_forms.py`: 4 750 legal instructions (catalogue appendix B × 16 addressing modes × 3 register sets) assembled by Toshiba's `asm900.exe`, bytes frozen in `tests/legal_forms.tsv`. Each must decode to the assembled length, without `!UNDEFINED` / `!BROKEN`, with the same mnemonic and operands (notation aside: hex/decimal, I/O names, size suffix). 4 750 / 4 750 on 2026-12-19; the decoder of 2026-11-03 fails 39 (the forms added on 2026-12-15). Run it after any decoder change. |
| Size suffix | Memory operations with no register operand to carry the size get `w`: `C1 66 40 61` = `inc 1,(0x4066)`, `D1 66 40 61` = `incw 1,(0x4066)`. Same for `push`, shifts, ALU `(mem),#`, `ld (nn),(mem)` and block ops. None of these has a long form (asm900 refuses them), so `E0..E5` + one of these sub-ops decodes as `db`. |

---

## ROM Header

NGPC ROMs have a 64-byte header at `0x200000`:

| Offset | Size | Content |
|--------|------|---------|
| `0x00` | 28 | Copyright string (`COPYRIGHT BY SNK CORPORATION` or ` LICENSED BY SNK CORPORATION`) |
| `0x1C` | 4 | Entry point (32-bit LE) |
| `0x20` | 2 | Software ID (BCD) |
| `0x22` | 1 | Sub-code / version |
| `0x23` | 1 | Compatible system: `0x00` = NGP mono, `0x10` = NGPC color |
| `0x24` | 12 | Title (ASCII, space-padded) |
| `0x30` | 16 | Reserved (zeros) |

The disassembler auto-detects this header and uses the entry point, title, and color flag automatically.

---

## Understanding the Output

### Linear sweep limitations

**Linear sweep** (the default with `--start` / `--end`, or for a file without a header) decodes bytes in order from the start address. This means:

- **Jump tables** may be decoded as instructions (they aren't). Look for runs of `db` bytes between valid instruction sequences.
- **Data sections** embedded in code (e.g., ROM strings) will produce spurious instructions before the next real code.
- Use `--start` and `--end` to focus on known code regions, or use flow mode.

### Flow mode

Flow mode (the default for a whole ROM with a header; `--mode flow` forces it) decodes only what the code can reach, starting from the entry point
(plus `--seed` addresses and, with `--map`, the code sections). Everything else is
printed as data: `db` rows of 16 bytes, printable text of 6 characters or more as
a string, and runs over 256 bytes as one summary line (unless `--full-data`).

It follows:

- every `jp` / `jr` / `jrl` / `call` / `calr` / `djnz` target, and the next
  instruction unless the instruction ends the flow (`ret`, `reti`, `retd`,
  unconditional `jp` / `jr` / `jrl`);
- **interrupt vectors** the game installs: `ld XRR, addr` then `ld (0x6FB8..0x6FFF), XRR`,
  and the SNK table copy `lda XIX, table` / `lda XIY, 0x6FB8`;
- **jump tables** read then called: `lda XHL, table` / `ld XWA, (XHL+WA)` /
  `call XWA` (or `jp XWA`), with the entry size taken from the `sll 2|3|4`
  that scales the index. Entries are read until one is not a ROM address
  (at most 128); the table bytes stay data. A table indexed by addition is
  followed too: `add XWA, table` (or `add XIY, XWA` with XIY = table) after the
  `sll`, then `ld XWA, (XWA)` and `call XWA`;
- **code addresses the code stores**: `lda XWA, addr` then `ld (mem), XWA`
  (a coroutine or state machine that resumes there later). Each such address
  is tried strictly, with the same tests as the pointer scan below, even with
  `--no-scan`;
- **code pointers in data** (pointer scan, off with `--no-scan`): a 4-byte ROM
  address in bytes no instruction covers is tried as code, but only if a trial
  decode from there runs cleanly to a `ret` / `jp`: it must not start on `00` or
  `FF` fill, overlap known code, hit an undecodable byte or a warning other than
  `!SUSPECT`, run three
  identical one-byte instructions in a row, or leave the ROM. Accepted entries
  get a `ptr_` label. Four bytes of code not reached yet can read as an address
  (`21 24 20 00` = `ld A, 0x24 ; ld W, 0x00` reads as 0x202421): when the code
  found later puts an instruction boundary inside every copy of a pointer, that
  pointer is withdrawn and the trace runs again without it. A pointer whose target
  starts with a lone `ret` / `reti` / `retd` is not tried: it is almost always data
  whose first byte is `0E` / `07` (judged against linker maps: 58 false for 1 real,
  an empty function). Nor is one that starts with `halt`, `incf`, `decf`, `ldf`,
  `rcf`, `scf`, `pop SR`, `pop F`, `push F` or `ex F,F'`: no function of the measured
  games starts so. Only the first instruction counts: hand-written games use them
  inside their code (refusing any in the first block cost Metal Slug a quarter of
  its executed code).

The header of the listing says how many instructions, vectors, tables and
pointers were found, and which vector points where.

**Code copied to RAM.** Some code runs from work RAM: the game copies it there
(`ld XDE, dst ; ld XHL, src ; ld BC, n ; ldir`) and then calls it. SNK's flash
library is the usual case: 0x73 and 0x62 bytes copied to 0x6E00 (24 retail games
in the test set, among them Sonic, KOF R-1 and R-2, SvC Match of the Millennium).
Its ROM bytes get a `ramimg_XXXXXX` label and stay data, since they do not run
there; a section at the end of the listing decodes each image at the address it
runs from, so its branches land right:

```asm
; ---- code copied to RAM by 0x3F1F54: 0x73 bytes from ROM 0x3F1F79 (ramimg_3F1F79), run at 0x6E00 ----
0x006E00: F3 F1 55 55 00 AA  ld       (XIX+0x5555), 0xAA
0x006E06: F3 F1 AA 2A 00 55  ld       (XIX+0x2AAA), 0x55
...
0x006E27: 66 0A             jr       Z, 0x006E33
```

Only a copy the code then calls or jumps into counts (most copies to RAM are data:
save data, tables), and only to work RAM 0x4000..0x6FB7 (video RAM holds graphics;
the vector table is handled apart). The asm900 output is not affected.

What it cannot see: code reached only through a pointer held in RAM or computed
at run time (a state machine stored in a variable, a return through a pushed
address). Find those addresses with an emulator trace and give them with
`--seed`. Measured against real executed code (README, *Validation*): 88 to 100 %
of the executed addresses of three SNK-era games from the entry point alone,
100 % of an NgpCraft game's linked code with its map.

### Unknown bytes

Bytes that cannot be decoded appear as:

```asm
0x2002FF: 91                db       0x91  ; ?? unknown opcode
0x200308: 04                db       0x04  ; !UNDEFINED opcode -> INTUNDEF: the NGPC BIOS powers the console off (HW-measured 2026-12-15)
0x2430DD: C9 1A             db       0xC9, 0x1A  ; !UNDEFINED opcode -> INTUNDEF: the NGPC BIOS powers the console off (HW-measured 2026-12-15)
```

(Dark Arms in linear mode: data read as code.)

`!UNDEFINED` means the Toshiba code map lists the code as blank or as a crossed-out dummy
(`01`, `04`, `1F`, `50..57`, `C6`/`D6`/`E6`/`F6`, register sub-ops `1A`, `1B`, `3B`, `3F`, and
the size-invalid forms). Executed, it would switch the console off, so in a code region it
almost always means you are reading data.

This usually means:
1. The byte is part of a data table (jump target offsets, strings, graphics data)
2. The preceding instruction was decoded with wrong length, breaking alignment
3. A genuinely rare/unused opcode (undefined slots per datasheet)

### Function boundaries

The disassembler detects `LINK`/`UNLK` prologue/epilogue patterns from the NgpCraft toolchain. These appear as natural function delimiters in the output.

For CC900-compiled code (official SNK toolchain), function boundaries are identified by call/return patterns and label detection.

---

## asm900 source output

`--syntax asm900` writes a source file instead of a listing:

```bash
python ngpc_disasm.py game.ngc --syntax asm900 --mode flow -o game.asm   # + game.lcf
asm900 -g game.asm
tulink -la -o game.abs game.lcf game.rel
tuconv -Fs24 game.abs            # S-records; s242ngp turns them into a .ngp
```

The result is the original ROM, byte for byte (header included: without `--start`
the source covers the whole file). Both modes work: `--mode flow` gives code where
the code is and `db` everywhere else; linear mode decodes every byte.

```asm
entry_point:
	ld	XWA, 0x00200080
	ld	(0x6FCC), XWA	; VBL_VECTOR_LO
	call	sub_200090
	jp	entry_point
	db	"HELLO NGPC", 0x00
```

How it stays exact. asm900 chooses the encoding itself (shortest address, `#3` short
immediate, `jr` / `jp` size…), so the text must leave it no other choice:

| What the bytes hold | Written | asm900 alone would make |
|---|---|---|
| 24-bit address below 0x10000 | `(0x004070:24)` | the 16-bit form |
| 16-bit address below 0x100 | `(0x0070:16)` | the 8-bit form |
| 24-bit `jp` / `call` target below 0x10000 | `0x001234:24` | `jp #16` |
| 16-bit displacement in -128..127 | `(XIX+0x0010:16)` | `(XIX+16)`, 8-bit |
| 16/32-bit immediate 0..7 | `0x0005:16` | the 2-byte `ld r,#3` |
| `ld r,#3` short form | `ld A, 1:3` | `ld A,1` = `21 01` |
| byte immediate 0..7 in `ld` / `cp` | `cp E, 0x05:8` | `cp r,#3` |
| pre-decrement / post-increment step | `(-XHL:1)`, `(XIX+:4)` | the operand size |
| relative branch | a label, or `$+0x12` | — |

Bytes that no asm900 source can produce stay `db`, with the instruction in a comment
(`; ld XIX, XDE (bytes asm900 would not produce)`): the `ld r,R` form `98+R`
(asm900 writes `88+R`), a register reached through the `C7/D7/E7` escape although
it has a short code, `ld r,#` through a register prefix, non-zero spare bits
(`ei 9`, shift count or bit number above 15, `ldx` fillers), `push`/`pop` through a
prefix, `ld (n),#` through `F0`, `jp`/`call` through `F1`/`F2`, `ret` through `B0 F8`,
a bank 4+ register, `scc T` (asm900 has no `T`), an `ldc` control register of the
wrong size, `minc`/`mdec` with an impossible value. In retail code these are almost
always data read as code: cc900 + asm900 never emit them.

Labels: a branch target that starts a line gets its label (`sub_`, `loc_`, `int_`,
`tbl_`, `ptr_`, map names), so instructions can be added or removed and the branches
follow. A 24/32-bit address operand of any other instruction (`ld XWA, 0x00200080`,
`lda XHL, 0x200774`, `ld XIY, (0x2063CE:24)`) gets the label there, or a new
`dat_XXXXXX` one when it points at data: `lda XHL, dat_200774`. asm900 encodes a label
of a `large` section with the same 24/32-bit form, so the bytes do not change, and the
pointer follows the data if code moves. An address inside an instruction stays a
number (Dark Arms in flow mode: 1 113 `dat_` labels, 2 105 operands written with a label).

In flow mode, the entries of a jump table the code was seen to read and call are
written `dl label` (Dark Arms: 3 666 entries, the SNK vector table at 0x200040
included). Pointers found only by the pointer scan stay `db` bytes: most of their
copies can be other data (in Dark Arms, 42 of 2 425 targets ran during a 6 000-frame
capture), and a false `dl` would change that data once code moves.

Checked by `tests/test_roundtrip_asm900.py` (needs the Toshiba tools, SKIP otherwise):
all 4 750 legal forms, the synthetic ROM in both modes, and any ROM given as argument.
On 2026-12-20: 23 whole ROMs rebuilt byte for byte in both modes (SNK, third-party,
homebrew, and an NgpCraft game with its map).

Strings are cut at 64 characters per `db` line (asm900 refuses longer ones), and
never hold `"` or `\` (asm900 reads `\` as an escape).

---

## Working with Real ROMs

### NGPC color or mono ROM

```bash
python ngpc_disasm.py game.ngc
```

The disassembler auto-detects the ROM header and:
- Skips the 64-byte header (shown as a comment)
- Sets base address to `0x200000`
- Follows the code from the header entry point and the interrupt vectors (flow mode)
- Reports title, color/mono, and software ID

### Raw binary (no header)

```bash
python ngpc_disasm.py code.bin --base 0x200040
```

If no valid ROM header is detected, the file is treated as raw binary starting at `--base`.

### BIOS ROM

```bash
python ngpc_disasm.py ngp.bios --base 0xFF0000
```

The NGPC BIOS occupies `0xFF0000–0xFFFFFF` (64 KB).

---

## Known Limitations

- **Linear sweep decodes data as code** — the default for a range: data embedded in code is decoded as instructions; use `--mode flow` to separate code from data.
- **Flow mode misses run-time pointers** — code reached only through RAM pointers is shown as data; add it with `--seed`.
- **Symbols only from linker maps** — `--map` reads `t900ld.py` and `tulink` maps; there is no other symbol file format.
- **Re-assembly needs Toshiba's tools** — `--syntax asm900` output is checked against `asm900` / `tulink` / `tuconv`; NgpCraft's own `t900as.py` is not part of the check.
- **Indexed modes** — `(r32+r8)` / `(r32+r16)` take mode byte `03` / `07` and two extended register codes (`C3 03 EC E0` = `(XHL+A)`); any other mode byte ending in `11` is data and falls back to `db`.
- **Undefined opcodes** — slots that are blank in the instruction map (e.g. `0x50–0x57`) are emitted as `db`. `0x58–0x5F` is `pop XWA..XSP` (`5D 5C 0E` = `pop XIY / pop XIX / ret`, every SNK epilogue).

---

## Toolchain Integration

| Tool | Purpose |
|------|---------|
| `asm900` / `tulink` / `tuconv` | Toshiba tools: re-assemble `--syntax asm900` output (disassemble → edit → re-assemble) |
| `ngpc_disasm.py` | This disassembler |
| `--map` input | Linker maps from `t900ld.py` (NgpCraft) or Toshiba `tulink` |
