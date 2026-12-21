# ngpc_disasm

**TLCS-900/L1 disassembler for Neo Geo Pocket Color / Neo Geo Pocket ROMs**

Single-file, zero-dependency Python disassembler for NGPC and NGP cartridges.  
Part of the [NgpCraft](https://github.com/ngpcraft) open-source toolchain.

Implements the full TLCS-900/L1 instruction set from the official Toshiba TMP95C061BFG datasheet (ALT00146).

---

## Features

- **Full TLCS-900/L1 decoder** — fixed opcodes, all prefix families (B0/C8/D8/E8), indirect and immediate addressing, bit ops, shifts, block ops, multiply/divide
- **All addressing modes** — register-indirect, pre-decrement, post-increment, abs8/16/24, register+displacement, register-indexed
- **NGPC hardware register annotations** — joypad, VBlank vector, watchdog, K2GE, sprite VRAM, scroll planes, tile RAM
- **BIOS call names** — `swi 1` is named from the function number loaded in `RW3` just before (`; BIOS call: BIOS_FLASHERS (RW3 = 8)`); calls through the `0xFFFE00` vector table are named too
- **DMA LDC register names** — `DMAC0`, `DMAS0`, `DMAD0`, `DMAM1`…
- **Broken opcode detection** — `CB` byte-ALU sub-ops never seen in a retail game (`!SUSPECT`; 42 sub-ops, `add A, C` = `CB 81` included, run in Dark Arms, Puyo Pop or Metal Slug and decode clean, and the byte mul/div sub-ops `CB 0x40..0x5F` are HW-cleared per `hw_test_bytediv` 2026-07-08), `link r, +N` (a positive frame size folds the frame onto the saved register — HW-confirmed 2026-12-15, not a silicon bug), and `adc W, B` (silent wrong result when W>0) flagged inline as `; !BROKEN <reason — fix>` or `; !SUSPECT <reason>`. The CB and `adc W, B` flags were wired up in 2026-04 to match the README's claims. (`D0..D7` is **not** flagged: it is the word memory-addressing family plus the `D7` extended-register escape, decoded normally since 2026-11-03 — e.g. `D2 AF 4D 00 61` = `incw 1, (0x004DAF)`. The word register-direct prefix is `D8..DF`.)
- **Labels** — `entry_point:`, `sub_2XXXXX:` (call targets), `loc_2XXXXX:` (jump targets), and in flow mode `int_` (interrupt handlers), `tbl_` (jump tables), `ptr_` (code found through pointers), `ramimg_` (code copied to RAM), with `; -> sub_XXXXXX` cross-references on every call/jump, and on each label who calls or jumps there (`sub_200400:  ; 3 refs: 0x200100, 0x2001F0, 0x200388`)
- **Flow mode** (default for a whole ROM; `--mode flow`) — follows the code from the entry point instead of decoding every byte: interrupt vectors installed by the game, `call XWA` jump tables and code pointers stored in data are followed; everything that is never reached is listed as data (`db`, with ASCII strings). Code the game copies to RAM before calling it (SNK's flash routines at 0x6E00) is decoded at the address it runs from. A 2 MB cartridge goes from 1.5 million lines to about 75 000 (Dark Arms: 1 543 217 → 73 397).
- **asm900 source output** (`--syntax asm900`) — writes a source file that Toshiba's `asm900` + `tulink` rebuild into the same ROM, byte for byte, with labels on branch targets and on the data the code points to (`lda XHL, dat_200774`, jump tables as `dl label`) so the code can be edited and re-assembled (e.g. translation patches). Bytes that asm900 would encode differently stay `db`, with the instruction in a comment.
- **Linker maps** (`--map`) — reads the map of `t900ld.py` (NgpCraft) or of Toshiba's `tulink`: functions and variables get their real names, and in flow mode every code section is followed
- **Auto ROM header parsing** — detects title, entry point, color/mono, software ID from the 64-byte SNK header

---

## Quick Start

```bash
# Whole ROM: follows the code from the entry point (flow mode), data shown as data
python ngpc_disasm.py game.ngc -o game.asm

# An address range: every byte decoded in order (linear mode)
python ngpc_disasm.py game.ngc --start 0x200040 --end 0x200200

# Whole ROM, every byte decoded
python ngpc_disasm.py game.ngc --mode linear -o game.asm

# Raw binary at a custom base address
python ngpc_disasm.py code.bin --base 0x200040

# NGPC BIOS ROM
python ngpc_disasm.py ngp.bios --base 0xFF0000

# Source that asm900 re-assembles into the same ROM (+ game.lcf for tulink)
python ngpc_disasm.py game.ngc --syntax asm900 -o game.asm

# Your own game, with the names from the linker map
python ngpc_disasm.py build/game.ngc --map build/game.map
```

**Requirements:** Python 3.6+, no external dependencies.

---

## Output Example

`python ngpc_disasm.py Stargunner.ngc` (flow mode):

```asm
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
0x2079D6: 0B 20 00          pushw    0x0020
0x2079D9: 0B 18 0A          pushw    0x0A18
0x2079DC: 1D D9 26 21       call     0x2126D9  ; -> sub_2126D9
0x2079E0: EF 64             inc      4, XSP
0x2079E6: DE AC             ld       IZ, 4

loc_2079E8:  ; 1 ref: 0x207A9C
0x2079E8: 1D F9 DF 20       call     0x20DFF9  ; -> sub_20DFF9
0x2079EC: D2 BC 5E 00 20    ld       WA, (0x005EBC)
0x2079F1: D8 DC             cp       WA, 4
0x2079F3: 66 04             jr       Z, 0x2079F9  ; -> loc_2079F9
```

(A few lines left out after `0x2079CA` and `0x2079E0`.)

---

## Validation

Tested against real NGPC cartridges:

| ROM | Size | Notes |
|-----|------|-------|
| Stargunner *(homebrew, NgpCraft)* | 2 MB | Source available — all unknowns are data |
| Dark Arms Beast Buster *(SNK, official)* | 2 MB | CC900-compiled — all code correctly aligned |
| Delta Warp *(official)* | 2 MB | All unknowns are graphics tiles |

Unknown bytes in code regions are always data sections (tiles, strings, jump tables) — no missing code opcodes.

Checked against Toshiba's own assembler: every legal form of the TLCS-900/L1 code
table (catalogue appendix B), over 16 addressing modes and 3 register sets —
4 750 instructions assembled by `asm900.exe` — decodes with the right length, no
false warning, and the same mnemonic and operands. The bytes are frozen in
`tests/legal_forms.tsv`, so no Toshiba tool is needed to re-run it:

```bash
python tests/test_legal_forms.py
python tests/test_flow.py        # flow mode, both map formats, on a small synthetic ROM
```

Flow mode was measured against the addresses a real game executes (native
emulator with the real BIOS, code coverage over the attract mode and the first
level), starting from the entry point alone:

| ROM | Executed addresses found by flow mode | Misaligned |
|-----|------|------|
| Dark Arms Beast Buster | 93 % | 0 |
| Metal Slug 1st Mission | 88 % | 0 |
| Puyo Pop | 100 % | 0 |
| NgpCraft homebrew with its map | 100 % of the linked code | 0 |

Three games built with NgpCraft were also disassembled **without** their map, then
judged by it (the map says exactly which bytes are code). Of the code reachable from
the entry point, flow mode finds 100 %, 100 % and 99.6 %; the rest of their code
sections is library code linked but never called, and code copied to RAM before it
runs (a flash routine, functions moved to RAM for speed), which runs at another
address and is rightly left as data in the ROM. On the same judge, most pointer-scan
entry points were false (82 to 95 %). Two rules on the target's first instruction
(a lone `ret` / `reti`, or an instruction no function starts with) cut them from 120
to 46 and from 18 to 5 without losing reachable code; the code they still add is
small (0.4 % of the decoded instructions in the largest game, 324 of 84 070).

What it misses is code reached only through a pointer held in RAM or built at
run time. Give those addresses with `--seed` once found (emulator trace).

Round trip through Toshiba's own tools: `--syntax asm900` output, assembled by
`asm900`, linked by `tulink` and converted by `tuconv`, gives back the original
ROM byte for byte: all 4 750 legal forms, and 23 whole ROMs linked in both
modes (last run 2026-12-20) — SNK and third-party games (Metal Slug 1st & 2nd, Dark Arms,
Puyo Pop, Sonic, SNK vs. Capcom, Memories Off, Densha de Go! 2…), homebrew
(Stargunner, NEOTYPE, MRROBOT) and an NgpCraft game. Needs the Toshiba tools;
without them the test prints SKIP:

```bash
python tests/test_roundtrip_asm900.py [game.ngc ...]
```

---

## Command-Line Reference

| Option | Description |
|--------|-------------|
| `input` | ROM file (`.ngc`, `.ngp`, or raw `.bin`) |
| `--base ADDR` | ROM base address (default: `0x200000`) |
| `--start ADDR` | First address to disassemble (default: just after the 64-byte header; with `--syntax asm900`, the ROM base so the header is rebuilt too) |
| `--end ADDR` | Last address to disassemble (default: end of file) |
| `-o FILE` | Write to file instead of stdout |
| `--map FILE` | Linker map (`t900ld.py` or Toshiba `tulink`): real names for functions and variables; in flow mode its code sections are followed |
| `--mode linear\|flow` | `flow`: follow the code, the rest is data (default for a whole ROM with a header). `linear`: decode every byte in order (default with `--start`/`--end` or without a header) |
| `--seed ADDR` | Flow mode: one more code entry point (repeatable) |
| `--no-scan` | Flow mode: do not try ROM addresses found in data as entry points |
| `--full-data` | Flow mode: list every data byte (default: runs over 256 bytes are summarised) |
| `--max-lines N` | Stop after N lines, with a last line saying how many were left out (default: no limit) |
| `--syntax listing\|asm900` | `listing` (default): addresses, bytes, annotations. `asm900`: a source file asm900 re-assembles into the same bytes (whole ROM with its header unless `--start`); with `-o`, the linker command file `.lcf` is written next to it |

All addresses accept hex with or without the `0x` prefix (`0x200040` or
`200040`). Bad input is rejected up-front with a clear stderr message and
a non-zero exit code: missing ROM (`1`), permission denied (`1`), bad hex
(`2`), `--start` greater than `--end` (`2`). Successful runs exit `0`.

---

## Instruction Coverage

| Category | Instructions |
|----------|-------------|
| Fixed opcodes | `NOP`, `RET`, `RETI`, `RETD`, `EI`, `DI`, `HALT`, `PUSH/POP SR/A/F`, `LDF`, `INCF`, `DECF`, `SWI 0-7`, `LDX`, `CALR`, `JP`, `CALL` |
| Load immediate | `LD R8/R16/R32, #imm` |
| Stack | `PUSH`/`POP` R16/R32 |
| Branches | `JR cc, d8`, `JRL cc, d16`, `CALR d16`, `DJNZ`, `SCC` |
| C8+zz+r ALU | `ADD`, `ADC`, `SUB`, `SBC`, `AND`, `XOR`, `OR`, `CP`, `LD`, `INC`, `DEC`, `CPL`, `NEG`, `EXTZ`, `EXTS`, `DAA`, `PAA`, `MIRR`, `BS1F`, `BS1B`, `MINC1/2/4`, `MDEC1/2/4`, `MULA` |
| E8+r special | `LINK`, `UNLK`, `EXTZ`, `EXTS` |
| Indirect loads | `LD R, (r32)`, `LD R, (r32+d8)`, `LD R, (abs8/16/24)`, `LD R, (-r32)`, `LD R, (r32+)` |
| Indirect stores | `LD (r32+d8), R`, `LD (abs16/24), R`, `LD (mem), #imm` |
| B0+mem forms | `JP/CALL cc, mem`, `LD (mem), R`, `LDA R, mem`, `LDAR`, `POP/POPW (mem)` — jumps, calls and `lda` take the address itself, written without parentheses as asm900 does (`jp NZ, XHL`, `call 0x1234`) |
| Bit manipulation | `BIT`, `RES`, `SET`, `CHG`, `TSET`, `ANDCF`, `ORCF`, `XORCF`, `LDCF`, `STCF` |
| Shifts/rotates | `RLC`, `RRC`, `RL`, `RR`, `SLA`, `SRA`, `SLL`, `SRL` (register and memory forms) |
| Block ops | `LDI`, `LDIR`, `LDD`, `LDDR`, `CPI`, `CPIR`, `CPD`, `CPDR`, `LDIW`, `LDIRW` |
| Multiply/Divide | `MUL`, `MULS`, `DIV`, `DIVS` (register and immediate forms) |
| LDC | `LDC cr, r` / `LDC r, cr` with DMA register names (`DMAC0`, `DMAS0`…) |
| RLD/RRD | Rotate digit through accumulator |
| Undefined codes | Each register sub-op is checked against the operand sizes of the Toshiba code map; undefined codes are flagged `!UNDEFINED` (on silicon: INTUNDEF, the BIOS powers the console off — measured 2026-12-15) |

---

## NgpCraft Toolchain

| Tool | Purpose |
|------|---------|
| `t900as.py` | TLCS-900/L1 assembler |
| `ngpc_romtool.py` | ROM packer / header inspector |
| `ngpc_disasm.py` | This disassembler |

The listing follows asm900 notation, and `--syntax asm900` gives a source file that `asm900` + `tulink` + `tuconv` turn back into the same ROM (disassemble → edit → re-assemble), checked by `tests/test_roundtrip_asm900.py`.

---

## Reference

Instruction set from the official Toshiba **TMP95C061BFG** datasheet (ALT00146, publicly available on Mouser and Toshiba). NGPC hardware annotations from `HW_REGISTERS.md` and silicon testing notes.

---

## License

MIT — see [LICENSE](LICENSE).
