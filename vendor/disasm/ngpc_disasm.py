#!/usr/bin/env python3
"""
ngpc_disasm.py — NGPC/NGP Disassembler
Part of the NgpCraft open-source toolchain for Neo Geo Pocket Color.

MIT License
Copyright (c) 2026 NgpCraft Tixu
Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:
The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.
THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
THE SOFTWARE.

Full TLCS-900/H decoder with NGPC memory map annotations.
Handles both homebrew (NgpCraft toolchain) and CC900-compiled binaries.

Usage:
  python ngpc_disasm.py rom.ngc
  python ngpc_disasm.py rom.ngc --base 0x200000
  python ngpc_disasm.py rom.ngc --start 0x200040 --end 0x200200
  python ngpc_disasm.py rom.ngc -o output.asm

Architecture — two-pass linear sweep:
  Pass 1 (disassemble, label collection): decode each instruction, collect all
    CALL/JP target addresses into LabelMap. Unknown bytes → 1-byte step.
  Pass 2 (emit): re-decode with label lookup. Emit address, hex bytes, mnemonic,
    optional annotation comment (HW register name, silicon warning, cross-ref).

Decode dispatch (decode_one):
  1. decode_fixed   — single-byte opcodes + short fixed patterns (NOP, RET, EI…)
  2. decode_xx      — 0x20..0x7F range (LD imm, PUSH, POP, JR, JRL, LD R32 imm32)
  3. decode_B0_mem  — zz==3 prefix (0xB0..0xFF) → abs-store, RET cc, indirect JP/CALL
  4. decode_zz_r    — mem>=23 (C8+zz+r family): ALU on registers, LINK, UNLK, LDC, shifts
  5. decode_zz_mem  — mem<=21: indirect/abs loads and stores, LDIW, LDIRW

NGPC silicon bugs / mis-decodes annotated inline:
  D0..D5 = WORD MEMORY-addressing family, decoded like C0..C5 / E0..E5
           (`D2 AF 4D 00 61` = `incw 1,(0x004DAF)`). The word register-direct
           prefix is D8..DF, NOT D0..D7. The old "D0..D7 = word-register prefix /
           silicon-broken" framing was a mis-decode (HW-confirmed 2026-07-03).
  LINK XIY, N with N >= 5              → broken
  See also: T900_DENSE_REF.md §41, silicon_bugs.md

LDC encoding (TLCS-900/L1 catalog ALT00146, pattern 1 1 z z 1 r r r):
  C8+r  zz=00 → byte  register (R8,  ldcb)   0xC8+r
  D8+r  zz=01 → word  register (R16, ldcw)   0xD8+r   ← the word register-direct prefix
                (D0+r is NOT a word-register prefix — D0..D7 is a WORD MEMORY family)
  E8+r  zz=10 → lword register (R32, ldcl)   0xE8+r
  NOTE: HW-confirmed 2026-07-03 — D8..DF is a 16-bit WORD prefix (R16) in BOTH the
  LDC sub-byte context AND the ALU-register-source context. There is no size
  asymmetry: D8+r = R16 (WA…SP) everywhere, E8+r = R32 (XWA…XSP) everywhere. So
  LDC D8 2E cr decodes as "ldc CR, WA" (word), matching CC900 ldcw DMAC0, WA.

Sources: t900as.py (encoder), TMP95C061BFG datasheet (Toshiba, ALT00146),
         HW_REGISTERS.md, BIOS_REF.md, ngpc_romtool.py, silicon notes.
"""

import sys, os, re, argparse
from collections import ChainMap

ROM_BASE    = 0x200000
HEADER_SIZE = 64

# ============================================================
# Register tables
# ============================================================
R8  = ['W',  'A',  'B',  'C',  'D',  'E',  'H',  'L' ]
R16 = ['WA', 'BC', 'DE', 'HL', 'IX', 'IY', 'IZ', 'SP']
R32 = ['XWA','XBC','XDE','XHL','XIX','XIY','XIZ','XSP']


def _rcode_r32_name(code):
    """Name the 32-bit register an EXTENDED REGISTER CODE points at.

    The byte after a secondary-addressing prefix is `rrrrrrmm`: six bits of
    register code, two of mode. The code is the same one the C7/D7/E7 escapes
    use, and it can name a register in ANY bank -- it is NOT a bare 3-bit number.

        0xE0..0xFF  current bank      code = 0xE0 + reg*4 + byte_pos
        0xD0..0xDF  previous bank     (XWA..XHL only)
        0x00..0xCF  absolute bank b   code = b*16 + reg*4 + byte_pos

    Reading it as `(code >> 2) & 7` is right BY ACCIDENT for a current-bank code
    and wrong for every other, which is why the mistake survived: compilers emit
    current-bank codes almost exclusively. Densha de Go! 2 does not -- it walks
    its object list through bank 1's BC (`E3 14 21` = `ld XBC,(XBC1)`), and this
    file used to print that as `ld XBC,(XIY)`.
    """
    if code >= 0xE0:                       # current bank
        return R32[(code >> 2) & 0x07]
    if code >= 0xD0:                       # previous bank -- XWA..XHL only
        return R32[(code >> 2) & 0x03] + "'"
    bank = code >> 4                       # absolute bank
    return f'{R32[(code & 0x0F) >> 2]}{bank}'


# Byte names inside each 32-bit register, by byte position 0..3.
_RCODE_BYTE = [['A', 'W', 'QA', 'QW'], ['C', 'B', 'QC', 'QB'],
               ['E', 'D', 'QE', 'QD'], ['L', 'H', 'QL', 'QH'],
               ['IXL', 'IXH', 'QIXL', 'QIXH'], ['IYL', 'IYH', 'QIYL', 'QIYH'],
               ['IZL', 'IZH', 'QIZL', 'QIZH'], ['SPL', 'SPH', 'QSPL', 'QSPH']]


def _rcode_name(code, sz):
    """Name the register an EXTENDED REGISTER CODE designates at size sz.

    This is the operand of the C7 / D7 / E7 escapes (byte / word / long):
    `C7|D7|E7 <code> <op>`. Map checked against the official Toshiba
    assembler (asm900):  ld RW3,1 -> C7 31 A9 ; ld IXL,1 -> C7 F0 A9 ;
    ld QA,1 -> C7 E2 A9 ; ldw RWA3,1 -> D7 30 A9 ; push QIZ -> D7 FA 04.

        0xE0..0xFF  current bank   group = (code>>2)&7 (XWA..XSP), pos = code&3
        0xD0..0xDF  previous bank  group = (code>>2)&3 (XWA..XHL), pos = code&3
        0x00..0xCF  absolute bank  bank = code>>4, group = (code&15)>>2, pos = code&3

    A word must sit at byte position 0 (low half) or 2 (Q half), a long at 0.
    Returns None for a code that names nothing at that size.
    """
    if code >= 0xE0:
        grp, pos, pre, suf = (code >> 2) & 7, code & 3, '', ''
    elif code >= 0xD0:
        grp, pos, pre, suf = (code >> 2) & 3, code & 3, '', "'"
    else:
        grp, pos, pre, suf = (code & 0x0F) >> 2, code & 3, 'R', str(code >> 4)
    if sz == 'b':
        name = _RCODE_BYTE[grp][pos]
        return f'{"" if name.startswith("Q") else pre}{name}{suf}'   # asm900: RA0, QA0
    if sz == 'w':
        if pos & 1:
            return None
        return f'{"Q" if pos == 2 else pre}{R16[grp]}{suf}'          # asm900: RWA3, QWA3
    if pos:
        return None
    return f'{R32[grp]}{suf}' if pre == '' else f'{R32[grp]}{suf}'


def _mul_dest_reg(rr, sz):
    """Destination of MUL/MULS/DIV/DIVS RR,x -- the 3-bit RR field is NOT an
    index (Toshiba, <Divide> note 3). Word operation: a LONG register,
    000..111 = XWA..XSP. Byte operation: a WORD register and only the ODD
    codes exist: 001 = WA, 011 = BC, 101 = DE, 111 = HL. So `CE 53` is
    `div BC,H` (what cc900 prints for a u16 % u8), not `div HL,H`."""
    if sz == 'b':
        return R16[rr >> 1] if (rr & 1) else None
    return R32[rr]

# Condition codes — cc index 0..15
CC = ['F','LT','LE','ULE','OV','MI','Z','C',
      'T','GE','GT','UGT','NOV','PL','NZ','NC']

# ============================================================
# NGPC hardware I/O register map (address → name)
# ============================================================
HW_IO = {
    0x0020: 'HW_TRUN',      # Timer run control
    0x0022: 'HW_TREG0',     # Timer 0 reload value
    0x0023: 'HW_TREG1',     # Timer 1 reload value
    0x0024: 'HW_T01MOD',    # Timer 0/1 mode
    0x0025: 'HW_TFFCR',     # Timer flip-flop control
    0x0026: 'HW_TREG2',     # Timer 2 (PWM0)
    0x0027: 'HW_TREG3',     # Timer 3 (audio, PWM1)
    0x0028: 'HW_T23MOD',    # Timer 2/3 mode
    0x006B: 'HW_WATCHDOG_ALT', # Alt watchdog (Metal Slug)
    0x006F: 'HW_WATCHDOG',  # Watchdog — write 0x4E to reset
    0x0073: 'HW_ROM_BANK',  # ROM bank register
    0x007C: 'HW_DMA0V',     # DMA channel 0 vector
    0x007D: 'HW_DMA1V',     # DMA channel 1 vector
    0x007E: 'HW_DMA2V',     # DMA channel 2 vector
    0x007F: 'HW_DMA3V',     # DMA channel 3 vector
}

# Memory-mapped hardware registers
HW_MEM = {
    0x6F80: 'HW_BAT_VOLT',      # Battery voltage (u16)
    0x6F82: 'HW_JOYPAD',        # Joypad state
    0x6F84: 'HW_USR_BOOT',      # Boot reason (0=normal, 1=resume, 2=alarm)
    0x6F85: 'HW_USR_SHUTDOWN',  # OS-requested shutdown flag
    0x6F86: 'HW_USR_ANSWER',    # User response (bit5 must be 0)
    0x6F87: 'HW_LANGUAGE',      # System language
    0x6F91: 'HW_OS_VERSION',    # 0=NGP mono, !=0=NGPC color
    0x6FCC: 'VBL_VECTOR_LO',    # VBlank ISR low word (user sets this)
    0x6FCE: 'VBL_VECTOR_HI',    # VBlank ISR high word
    0x8000: 'K2GE_BASE',
    0x8002: 'K2GE_TRANSPARENCY',
    0x8008: 'K2GE_SCR1_SCROLL_X',
    0x8009: 'K2GE_SCR1_SCROLL_Y',
    0x800A: 'K2GE_SCR2_SCROLL_X',
    0x800B: 'K2GE_SCR2_SCROLL_Y',
    0x8010: 'K2GE_BG_COLOR',
    0x8012: 'K2GE_WIN_X1',
    0x8013: 'K2GE_WIN_Y1',
    0x8014: 'K2GE_WIN_X2',
    0x8015: 'K2GE_WIN_Y2',
    0x8102: 'K2GE_LED',
    0x8800: 'SPR_VRAM_BASE',    # Sprite VRAM (64 sprites × 4 bytes)
    0x8C00: 'SPR_PAL_IDX_BASE', # Sprite palette indices
    0x9000: 'SCR1_MAP_BASE',    # Scroll plane 1 tilemap
    0x9800: 'SCR2_MAP_BASE',    # Scroll plane 2 tilemap
    0xA000: 'TILE_RAM_BASE',    # Character/Tile RAM
}

# DMA control register numbers → names (for LDC instruction)
CR_NAMES = {
    0x00: 'DMAS0', 0x04: 'DMAS1', 0x08: 'DMAS2', 0x0C: 'DMAS3',
    0x10: 'DMAD0', 0x14: 'DMAD1', 0x18: 'DMAD2', 0x1C: 'DMAD3',
    0x20: 'DMAC0', 0x22: 'DMAM0',
    0x24: 'DMAC1', 0x26: 'DMAM1',
    0x28: 'DMAC2', 0x2A: 'DMAM2',
    0x2C: 'DMAC3', 0x2E: 'DMAM3',
    0x30: 'INTNEST',
}

# BIOS functions, by vector number. A game reaches one either with `swi 1` and
# the number in RW3, or through the table at 0xFFFE00 + 4*n (the swi 1 handler
# uses the same table). Names as in SNK's headers.
BIOS_FUNCS = {
    0: 'BIOS_SHUTDOWN', 1: 'BIOS_CLOCKGEARSET', 2: 'BIOS_RTCGET', 4: 'BIOS_INTLVSET',
    5: 'BIOS_SYSFONTSET', 6: 'BIOS_FLASHWRITE', 7: 'BIOS_FLASHALLERS',
    8: 'BIOS_FLASHERS', 9: 'BIOS_ALARMSET', 11: 'BIOS_ALARMDOWNSET',
    13: 'BIOS_FLASHPROTECT', 14: 'BIOS_GEMODESET', 16: 'BIOS_COMINIT',
    17: 'BIOS_COMSENDSTART', 18: 'BIOS_COMRECIVESTART', 19: 'BIOS_COMCREATEDATA',
    20: 'BIOS_COMGETDATA', 21: 'BIOS_COMONRTS', 22: 'BIOS_COMOFFRTS',
    23: 'BIOS_COMSENDSTATUS', 24: 'BIOS_COMRECIVESTATUS',
    25: 'BIOS_COMCREATEBUFDATA', 26: 'BIOS_COMGETBUFDATA',
}

# ============================================================
# Address annotation helpers
# ============================================================

# Symbols read from a linker map (--map): addr -> name. Hardware names win.
USER_SYMBOLS = {}

def annotate_addr(addr):
    """Return symbolic name for a known address, or None."""
    if addr in HW_IO:
        return HW_IO[addr]
    if addr in HW_MEM:
        return HW_MEM[addr]
    if addr in USER_SYMBOLS:
        return USER_SYMBOLS[addr]
    if 0xFFFE00 <= addr < 0xFFFE00 + 4 * 27 and addr % 4 == 0 \
            and (addr - 0xFFFE00) // 4 in BIOS_FUNCS:
        return f'BIOS vector {BIOS_FUNCS[(addr - 0xFFFE00) // 4]}'
    if addr == 0xFFFE00:
        return 'BIOS_VECTOR_TABLE'
    if 0xFF0000 <= addr <= 0xFFFFFF:
        return f'BIOS+0x{addr - 0xFF0000:04X}'
    return None

def fmt_addr(addr):
    """Format address with optional annotation."""
    name = annotate_addr(addr)
    s = f'0x{addr:06X}'
    if name:
        s += f'  ; {name}'
    return s

def fmt_mem(addr, size_hint=''):
    """16-bit absolute memory operand: the address stays in the operand (asm900
    can re-assemble it), its name, if known, is returned for the comment."""
    return f'(0x{addr:04X})', annotate_addr(addr)

# ============================================================
# Byte-level helpers
# ============================================================

def u8(data, i):
    return data[i]

def u16(data, i):
    return data[i] | (data[i+1] << 8)

def u24(data, i):
    return data[i] | (data[i+1] << 8) | (data[i+2] << 16)

def u32(data, i):
    return data[i] | (data[i+1] << 8) | (data[i+2] << 16) | (data[i+3] << 24)

def s8(data, i):
    v = data[i]
    return v - 256 if v >= 128 else v

def s16(data, i):
    v = u16(data, i)
    return v - 65536 if v >= 32768 else v

def _safe(data, i, n=1):
    """True if data[i..i+n-1] is accessible."""
    return i + n <= len(data)

# ============================================================
# Broken opcode detection helpers
# ============================================================

def check_broken_link(n):
    """True when LINK has a POSITIVE frame size (a frame that folds back).

    Toshiba: LINK r,dd = PUSH r ; LD r,XSP ; ADD XSP,dd. Locals need dd < 0;
    with dd > 0 XSP rises back over the saved register (and past +4, over the
    caller's data), so the next pushes destroy them. HW-confirmed 2026-12-15
    (hw_test_link_xiy: dd = -8 / 0 / +4 / +8 give exactly the Toshiba values).
    The old belief "link XIY,N>=5 broken on silicon" (bisect z10/z11/z12) was
    this sign error of the old toolchain, not a CPU defect."""
    return n > 0

# ============================================================
# decode_fixed — simple 1..4 byte opcodes
# Returns (length, mnem, ops, refs, warn) or None
# refs = list of (target_addr, 'call'|'jump')
# ============================================================

def decode_fixed(data, pos, cur_addr, base):
    b = data[pos]
    refs = []
    warn = None

    if b == 0x00:
        return (1, 'nop', '', refs, warn)

    if b == 0x06:
        if not _safe(data, pos, 2): return None
        n = data[pos+1]
        if n == 0x07:
            return (2, 'di', '', refs, warn)
        return (2, 'ei', str(n), refs, warn)

    if b == 0x07:
        return (1, 'reti', '', refs, warn)

    if b == 0x08:
        if not _safe(data, pos, 3): return None
        n8, imm8 = data[pos+1], data[pos+2]
        nm = annotate_addr(n8)
        op1 = f'(0x{n8:02X})'
        return (3, 'ldb', f'{op1}, 0x{imm8:02X}' + (f'  ; {nm}' if nm else ''), refs, warn)

    if b == 0x09:
        if not _safe(data, pos, 2): return None
        imm8 = data[pos+1]
        return (2, 'push', f'0x{imm8:02X}', refs, warn)

    if b == 0x0A:
        if not _safe(data, pos, 4): return None
        n8 = data[pos+1]
        imm16 = u16(data, pos+2)
        nm = annotate_addr(n8)
        op1 = f'(0x{n8:02X})'
        return (4, 'ldw', f'{op1}, 0x{imm16:04X}' + (f'  ; {nm}' if nm else ''), refs, warn)

    if b == 0x0B:
        if not _safe(data, pos, 3): return None
        imm16 = u16(data, pos+1)
        return (3, 'pushw', f'0x{imm16:04X}', refs, warn)

    if b == 0x0C:
        return (1, 'incf', '', refs, warn)

    if b == 0x0D:
        return (1, 'decf', '', refs, warn)

    if b == 0x0E:
        return (1, 'ret', '', refs, warn)

    if b == 0x0F:
        if not _safe(data, pos, 3): return None
        d = s16(data, pos+1)
        return (3, 'retd', f'{d}', refs, warn)

    if b == 0x10:
        return (1, 'rcf', '', refs, warn)

    if b == 0x11:
        return (1, 'scf', '', refs, warn)

    if b == 0x12:
        return (1, 'ccf', '', refs, warn)

    if b == 0x13:
        return (1, 'zcf', '', refs, warn)

    if b == 0x14:
        return (1, 'push', 'A', refs, warn)

    if b == 0x15:
        return (1, 'pop', 'A', refs, warn)

    if b == 0x16:
        return (1, 'ex', "F,F'", refs, warn)

    if b == 0x17:
        if not _safe(data, pos, 2): return None
        n = data[pos+1] & 0x07
        return (2, 'ldf', str(n), refs, warn)

    if b == 0x18:
        return (1, 'push', 'F', refs, warn)

    if b == 0x19:
        return (1, 'pop', 'F', refs, warn)

    if b == 0x1A:
        # JP #16
        if not _safe(data, pos, 3): return None
        addr = u16(data, pos+1)
        nm = annotate_addr(addr)
        s = f'0x{addr:04X}'
        if nm: s += f'  ; {nm}'
        refs.append((addr, 'jump'))
        return (3, 'jp', s, refs, warn)

    if b == 0x1B:
        # JP #24
        if not _safe(data, pos, 4): return None
        addr = u24(data, pos+1)
        nm = annotate_addr(addr)
        s = f'0x{addr:06X}'
        if nm: s += f'  ; {nm}'
        refs.append((addr, 'jump'))
        return (4, 'jp', s, refs, warn)

    if b == 0x1C:
        # CALL #16
        if not _safe(data, pos, 3): return None
        addr = u16(data, pos+1)
        nm = annotate_addr(addr)
        s = f'0x{addr:04X}'
        if nm: s += f'  ; {nm}'
        refs.append((addr, 'call'))
        return (3, 'call', s, refs, warn)

    if b == 0x1D:
        # CALL #24
        if not _safe(data, pos, 4): return None
        addr = u24(data, pos+1)
        nm = annotate_addr(addr)
        s = f'0x{addr:06X}'
        if nm: s += f'  ; {nm}'
        refs.append((addr, 'call'))
        return (4, 'call', s, refs, warn)

    if b == 0x1E:
        # CALR d16 (relative call)
        if not _safe(data, pos, 3): return None
        d = s16(data, pos+1)
        addr = (cur_addr + 3 + d) & 0xFFFFFF
        nm = annotate_addr(addr)
        s = f'0x{addr:06X}'
        if nm: s += f'  ; {nm}'
        refs.append((addr, 'call'))
        return (3, 'calr', s, refs, warn)

    if b == 0xF7:
        # LDX (#8),#8 — 6 bytes
        if not _safe(data, pos, 6): return None
        n8  = data[pos+2]
        imm = data[pos+4]
        nm = annotate_addr(n8)
        op1 = f'(0x{n8:02X})'
        return (6, 'ldx', f'{op1}, 0x{imm:02X}' + (f'  ; {nm}' if nm else ''), refs, warn)

    if 0xF8 <= b <= 0xFF:
        # SWI n
        n = b & 0x07
        s = str(n)
        if n == 1:
            s += '  ; BIOS call (function number in RW3)'
        return (1, 'swi', s, refs, warn)

    # 0x02: PUSH SR, 0x03: POP SR, 0x05: HALT
    if b == 0x02:
        return (1, 'push', 'SR', refs, warn)
    if b == 0x03:
        return (1, 'pop', 'SR', refs, warn)
    if b == 0x05:
        return (1, 'halt', '', refs, warn)

    return None  # not a fixed opcode

# ============================================================
# decode_xx — 0x20..0x7F range (LD imm, PUSH, POP, JR, JRL)
# ============================================================

def decode_xx(data, pos, cur_addr, base):
    b = data[pos]
    refs = []
    warn = None

    grp = b & 0xF8
    r   = b & 0x07

    if grp == 0x20:
        # LD R8, imm8
        if not _safe(data, pos, 2): return None
        imm = data[pos+1]
        return (2, 'ld', f'{R8[r]}, 0x{imm:02X}', refs, warn)

    if grp == 0x28:
        # PUSH R16
        return (1, 'push', R16[r], refs, warn)

    if grp == 0x30:
        # LD R16, imm16
        if not _safe(data, pos, 3): return None
        imm = u16(data, pos+1)
        nm = annotate_addr(imm)
        s = f'0x{imm:04X}'
        if nm: s += f'  ; {nm}'
        return (3, 'ld', f'{R16[r]}, {s}', refs, warn)

    if grp == 0x38:
        # PUSH R32
        return (1, 'push', R32[r], refs, warn)

    if grp == 0x40:
        # LD R32, imm32
        if not _safe(data, pos, 5): return None
        imm = u32(data, pos+1)
        nm = annotate_addr(imm)
        s = f'0x{imm:08X}'
        if nm: s += f'  ; {nm}'
        # Check if this looks like a ROM pointer
        if ROM_BASE <= imm <= 0x3FFFFF:
            refs.append((imm, 'data'))
        return (5, 'ld', f'{R32[r]}, {s}', refs, warn)

    if grp == 0x48:
        # POP R16
        return (1, 'pop', R16[r], refs, warn)

    if grp == 0x50:
        # Undefined opcode range (asm900: `pop XWA` = 0x58, nothing encodes to 0x50)
        return None

    if grp == 0x58:
        # POP R32 — every SNK epilogue: 5D 5C 0E = pop XIY / pop XIX / ret
        return (1, 'pop', R32[r], refs, warn)

    # JR / JRL — handled by bit pattern
    if (b & 0x70) == 0x70:
        # JRL cc, disp16 (3 bytes)
        if not _safe(data, pos, 3): return None
        cc_idx = b & 0x0F
        d = s16(data, pos+1)
        target = (cur_addr + 3 + d) & 0xFFFFFF
        cc_str = '' if cc_idx == 8 else f'{CC[cc_idx]}, '
        refs.append((target, 'jump'))
        nm = annotate_addr(target)
        s = f'0x{target:06X}'
        if nm: s += f'  ; {nm}'
        return (3, 'jrl', f'{cc_str}{s}', refs, warn)

    if (b & 0x60) == 0x60:
        # JR cc, disp8 (2 bytes)
        if not _safe(data, pos, 2): return None
        cc_idx = b & 0x0F
        d = s8(data, pos+1)
        target = (cur_addr + 2 + d) & 0xFFFFFF
        cc_str = '' if cc_idx == 8 else f'{CC[cc_idx]}, '
        refs.append((target, 'jump'))
        nm = annotate_addr(target)
        s = f'0x{target:06X}'
        if nm: s += f'  ; {nm}'
        return (2, 'jr', f'{cc_str}{s}', refs, warn)

    return None

# ============================================================
# decode_zz_r — C8+zz+r prefix family (ALU on registers, LINK, UNLK, LDC, shifts)
#
# Prefix byte layout in ALU-register context:
#   C8..CF  (1100 1rrr) : byte  operand — R8  source  → sz='b', safe
#   D0..D7  (1101 0rrr) : NOT a register prefix — WORD MEMORY-addressing family
#                         (HW-confirmed 2026-07-03). D0..D5 are routed to
#                         decode_zz_mem, D7 is the word extended-register escape.
#   D8..DF  (1101 1rrr) : word  operand — R16 source  → sz='w', safe (HW 2026-07-03)
#                         — THIS is the word register-direct prefix, not D0..D7.
#   E8..EF  (1110 1rrr) : lword operand — R32 source  → sz='l', safe (extz, LDIRW…)
#   C7      (1100 0111) : extended bank register prefix (bank_idx byte follows)
#
# LDC sub-encoding note (when second byte is 0x2E/0x2F):
#   In the LDC instruction encoding (catalog ALT00146 §4, pattern 1 1 z z 1 r r r),
#   D8+r means R16 (word) and E8+r means R32 (long word). HW-confirmed 2026-07-03:
#   this matches the ALU register context exactly — D8+r selects R16 there too. The
#   disassembler uses _zz_regs() for both and shows "ldc CR, WA" for a D8 2E cr
#   sequence (CC900 ldcw DMAC0, WA). Use E8 (ldcl with R32=XWA) for 32-bit registers
#   (DMAS/DMAD); D8 (ldcw with WA) is correct for 16-bit registers (DMAC/DMAM).
# ============================================================

def _zz_regs(b):
    """Returns (size_str, reg_name, is_broken) for C8+zz+r / E8+r prefix byte.

    In ALU-register context:
      C8..CF → ('b', R8[r],  False/True)  byte register; CB has a broken variant
                                          (the True is a prefix-level "has a broken
                                          sub-op" hint — decode_zz_r narrows it: only
                                          non-mul/div CB byte-ALU actually hangs)
      D8..DF → ('w', R16[r], False)       WORD register (R16, WA…SP), safe — HW-confirmed
                                          2026-07-03 (was wrongly R32/lword). The SAME
                                          register appears at D8+r (word) and E8+r (long).
      E8..EF → ('l', R32[r], False)       lword register (R32, XWA…XSP), safe
      C7     → ('b', None,   False)       extended bank-reg prefix, r=None sentinel

    Instructions once believed broken on NGPC silicon (bisect 2026-03-22):
      CB xx → byte ALU using R8[3] = C as source. `add A, C` = CB 81 was blamed
              for a hang, but retail Puyo Pop (12 sites) and Metal Slug 1st
              Mission (5 sites) execute CB 81 (emulator coverage 2026-12-19), so
              the hang had another cause. Untested sub-ops stay !SUSPECT.
              NUANCE (hw_test_bytediv, real NGPC 2026-07-08): this is SUB-OP-SPECIFIC.
              Byte MUL/DIV with C source (CB sub-op 0x40..0x5F; `CB 51` = `div A, C`)
              EXECUTES and is CORRECT — it is NOT broken (used by retail mr_robot).
              Only the non-mul/div CB byte-ALU sub-ops hang; decode_zz_r narrows the
              warning accordingly.
      D0..D7 xx → NOT word ALU, not handled here. HW-confirmed 2026-07-03: D0..D7 is a
                  WORD MEMORY family (e.g. `D0 B6 3F 50 00` = `cpw (0xB6),0x0050`),
                  decoded by decode_zz_mem. The 2026-05-20 `D0 C8` crash was the
                  toolchain emitting D0 for an intended word-reg-immediate — but D0 is
                  a memory mode — not a silicon bug.

    See module docstring for the LDC context asymmetry (D8 = R16 for LDC encoding
    but this function returns R32 — both naming conventions refer to the same bits).
    """
    if 0xC8 <= b <= 0xCF:
        # CB (byte ALU with C source) has a broken variant on silicon; the other
        # C8..CF variants are confirmed safe in CC900 production code. The True
        # here is a prefix-level "has a broken sub-op" hint — decode_zz_r narrows
        # it: byte mul/div (CB sub-op 0x40..0x5F, e.g. `CB 51` = `div A, C`) is
        # HW-cleared (hw_test_bytediv 2026-07-08), only the other CB byte-ALU hangs.
        return ('b', R8[b & 7], b == 0xCB)
    if 0xD8 <= b <= 0xDF:
        return ('w', R16[b & 7], False)  # WORD source — R16 (WA…SP). HW-confirmed
                                         # 2026-07-03: D8..DF is 16-bit word, NOT lword.
                                         # (`D8 89` = `ld BC, WA`, high16 preserved.)
    if 0xE8 <= b <= 0xEF:
        return ('l', R32[b & 7], False)  # LONG source — R32 (XWA…XSP): the genuine
                                         # 32-bit prefix (extz, LDIRW, link, etc.)
    # 0xC7 — extended bank register prefix; _getmem(0xC7)=23 routes here
    if b == 0xC7:
        return ('b', None, False)   # None = extended, next byte = bank_idx
    # 0xE7 — LONG extended-register prefix (getr=0x07 -> reg code is the next
    # byte, indexing the 256-entry r32 table; getzz=2=long). getmem(0xE7)=0x17
    # routes here just like C7. The reg code is decoded per ngdis r32_names
    # (e.g. 0x38 -> XDE3, bank 3). Used by the real SNK BIOS boot at 0xFF112F.
    if b == 0xE7:
        return ('l', None, False)
    return (None, None, False)

def _imm_for_size(sz):
    return {'b': 1, 'w': 2, 'l': 4}.get(sz, 1)

# ---- Undefined opcodes (Toshiba TLCS-900/L1 catalogue, appendix C code maps) ----
# Executing one raises INTUNDEF (vector 0x08). The NGPC BIOS handler (0xFF2305)
# POWERS THE CONSOLE OFF (RAM survives). Measured on a real NGPC 2026-12-15 for the
# crossed-out "dummy" codes 01H, 04H and reg-group sub-ops 1A/1B/3B/3F; the blank
# codes are undefined per the same maps (not measured one by one).
UNDEF_MEASURED = ('!UNDEFINED opcode -> INTUNDEF: the NGPC BIOS powers the console '
                  'off (HW-measured 2026-12-15)')
UNDEF_BLANK    = ('!UNDEFINED opcode (blank in the Toshiba code map) -> INTUNDEF: '
                  'the NGPC BIOS powers the console off')
_UNDEF_FIRST_MEASURED = {0x01, 0x04}
_UNDEF_FIRST_BLANK    = {0x1F, 0x50, 0x51, 0x52, 0x53, 0x54, 0x55, 0x56, 0x57,
                         0xC6, 0xD6, 0xE6, 0xF6}

# Register group (C8+zz+r / C7, D7, E7 escapes), 2nd byte -> sizes that exist
# (catalogue 900/L1 p170 code map + appendix A size columns). Anything else is
# undefined: e.g. LINK/UNLK are long-only, DAA byte-only, MIRR/MULA/BS1x/MINC/MDEC
# word-only, EXTZ/EXTS/PAA word+long, SCC/DJNZ/EX/CP r,#3/bit ops byte+word.
_REG_SUB_SIZES = {}
def _rs(subs, sizes):
    for x in subs: _REG_SUB_SIZES[x] = sizes
_rs((0x03, 0x04, 0x05), 'bwl'); _rs((0x06, 0x07), 'bw'); _rs(range(0x08, 0x0C), 'bw')
_rs((0x0C, 0x0D), 'l');  _rs((0x0E, 0x0F), 'w'); _rs((0x10,), 'b')
_rs((0x12, 0x13, 0x14), 'wl'); _rs((0x16, 0x19), 'w'); _rs((0x1C,), 'bw')
_rs(range(0x20, 0x25), 'bw'); _rs(range(0x28, 0x2D), 'bw'); _rs((0x2E, 0x2F), 'bwl')
_rs(range(0x30, 0x35), 'bw'); _rs((0x38, 0x39, 0x3A, 0x3C, 0x3D, 0x3E), 'w')
_rs(range(0x40, 0x60), 'bw'); _rs(range(0x60, 0x70), 'bwl'); _rs(range(0x70, 0x80), 'bw')
_rs(range(0x80, 0xB8), 'bwl'); _rs(range(0xB8, 0xC0), 'bw'); _rs(range(0xC0, 0xD8), 'bwl')
_rs(range(0xD8, 0xE0), 'bw'); _rs(range(0xE0, 0x100), 'bwl')
_REG_SUB_MEASURED = {0x1A, 0x1B, 0x3B, 0x3F}   # crossed-out "dummy" codes

def decode_zz_r(data, pos, cur_addr, base, reg_override=None, wide_override=None):
    if not _safe(data, pos, 2): return None
    b  = data[pos]
    c  = data[pos+1]
    # ---- Extended-register escapes C7 / D7 / E7 (byte / word / long) ----
    # `C7|D7|E7 <register code> <op>` is the SAME instruction set as the short
    # C8+r / D8+r / E8+r register forms, with the register named by a full
    # 8-bit code (upper halves, IX/IY/IZ/SP bytes, other banks). D7 is NOT a
    # member of a "broken D0..D7 prefix": `D7 FA 04` is `push QIZ`, emitted by
    # cc900 in ordinary prologues. Decode the tail with the short-form decoder.
    if reg_override is None and b in (0xC7, 0xD7, 0xE7):
        if not _safe(data, pos, 3): return None
        code = data[pos+1]
        esz = {0xC7: 'b', 0xD7: 'w', 0xE7: 'l'}[b]
        name = _rcode_name(code, esz)
        if name is None:
            return (3, 'db', f'0x{b:02X}, 0x{code:02X}, 0x{data[pos+2]:02X}', [],
                    f'register code 0x{code:02X} names no {esz} register')
        wide = (_rcode_name(code & ~1, 'w') if esz == 'b'
                else _rcode_name(code & ~3, 'l') if esz == 'w' else None)
        short = {0xC7: 0xC8, 0xD7: 0xD8, 0xE7: 0xE8}[b]
        synth = bytes([short]) + bytes(data[pos+2:pos+2+8])
        r = decode_zz_r(synth, 0, (cur_addr + 1) & 0xFFFFFF, base,
                        reg_override=name, wide_override=wide)
        if r is None:
            return (3, 'db', f'0x{b:02X}, 0x{code:02X}, 0x{data[pos+2]:02X}', [],
                    f'ext-reg {name} op=0x{data[pos+2]:02X}')
        n, mnem, ops, refs2, warn2 = r
        return (n + 1, mnem, ops, refs2, warn2)
    sz, reg, broken = _zz_regs(b)
    if reg_override is not None:
        reg, broken = reg_override, False

    refs = []
    # Silicon warnings — differentiated per sub-op.
    # Confirmed broken (validated via hardware bisect, see notes mémoire):
    #   CA 90 = adc W, B (W>0)  → confirmed silicon fault
    # (CB 81 = add A, C was listed here after bisect_j8z13 2026-03-22, but
    # retail Puyo Pop executes it at 12 sites, e.g. 0x201086, and Metal Slug
    # 1st Mission at 5, e.g. 0x244AE6 — native core coverage 2026-12-19. A
    # sold game cannot hang on it, so the bisect hang had another cause.)
    # (The old "D0 06 = cpl WA / D0 C8 = add WA,imm" hangs were bytes our own
    # toolchain mis-encoded: D0 is a word MEMORY mode, so the CPU ran a
    # different, malformed instruction. Not a silicon fault — HW 2026-07-03.)
    # Other CB xx sub-ops are in the same "suspect family" but
    # NOT individually tested as broken (example: CB 1C = djnz C, 121
    # occurrences in Densha de Go! 2 which boots and runs).
    _CB_CONFIRMED_SUBOPS = {}
    # EXECUTED BY SHIPPED GAMES, real BIOS, native core with instruction
    # coverage (2026-12-19): Dark Arms - Beast Buster 1999 (USA), Puyo Pop (USA)
    # and Metal Slug 1st Mission (USA). A sub-op that hung the CPU could not
    # run inside a retail game, so these lose the !SUSPECT flag.
    _CB_RETAIL_EXECUTED = {0x04, 0x05, 0x0A, 0x1C, 0x31, 0x33, 0x60, 0x61, 0x62,
                           0x64, 0x69, 0x6E, 0x81, 0x83, 0x89, 0x8A, 0x8D, 0x8E,
                           0x8F, 0xA1, 0xA2, 0xA3, 0xC8, 0xCA, 0xCC, 0xCD, 0xCF,
                           0xD8, 0xD9, 0xDA, 0xDB, 0xDC, 0xDE, 0xDF, 0xE5, 0xEE,
                           0xEF, 0xF1, 0xF2, 0xF4, 0xF7, 0xFE}

    if broken:
        if 0x40 <= c <= 0x5F:
            # NUANCE (hw_test_bytediv, real NGPC 2026-07-08): byte MUL/DIV with C
            # source (`CB 51` = `div A, C`) EXECUTES and is CORRECT on real
            # hardware, used by retail mr_robot. Only the other CB sub-ops hang.
            warn = None
        else:
            if c in _CB_RETAIL_EXECUTED:
                warn = None
            elif c in _CB_CONFIRMED_SUBOPS:
                warn = (f'!BROKEN {_CB_CONFIRMED_SUBOPS[c]} '
                        f'(CB {c:02X}) confirmed silicon hang — use CF (L-source) instead')
            else:
                warn = (f'!SUSPECT CB {c:02X} (byte ALU C-source family; '
                        f'CB 81 and 41 other sub-ops run in retail games — '
                        f'this sub-op is untested)')
    else:
        warn = None
    is_e8 = (0xE8 <= b <= 0xEF)

    # ---- Extended register prefix (0xC7) — next byte is bank reg index ----
    if b == 0xC7:
        if not _safe(data, pos, 3): return None
        bank_idx = data[pos+1]
        bank_num = bank_idx >> 4
        reg_num  = bank_idx & 0x07
        ext_reg  = f'r{R8[reg_num]}{bank_num}'   # e.g. rA2, rW3
        c2 = data[pos+2]
        if c2 == 0x04: return (3, 'push', ext_reg, refs, warn)
        if c2 == 0x05: return (3, 'pop',  ext_reg, refs, warn)
        if c2 == 0x06: return (3, 'cpl',  ext_reg, refs, warn)
        if c2 == 0x07: return (3, 'neg',  ext_reg, refs, warn)
        if c2 == 0x12: return (3, 'extz', ext_reg, refs, warn)
        if c2 == 0x13: return (3, 'exts', ext_reg, refs, warn)
        if c2 == 0x03:
            if not _safe(data, pos, 4): return None
            return (4, 'ld', f'{ext_reg}, 0x{data[pos+3]:02X}', refs, warn)
        if 0x60 <= c2 <= 0x67:
            return (3, 'inc', f'{(c2 & 7) or 8}, {ext_reg}', refs, warn)
        if 0x68 <= c2 <= 0x6F:
            return (3, 'dec', f'{(c2 & 7) or 8}, {ext_reg}', refs, warn)
        if 0xA8 <= c2 <= 0xAF:
            return (3, 'ld',  f'{ext_reg}, {c2 & 7}', refs, warn)
        if 0xC8 <= c2 <= 0xCF:
            if not _safe(data, pos, 4): return None
            return (4, 'add', f'{ext_reg}, 0x{data[pos+3]:02X}', refs, warn)
        if 0xCF == c2:
            if not _safe(data, pos, 4): return None
            return (4, 'cp',  f'{ext_reg}, 0x{data[pos+3]:02X}', refs, warn)
        if 0xD8 <= c2 <= 0xDF:
            return (3, 'cp',  f'{ext_reg}, {c2 & 7}', refs, warn)
        for base_op, mnem in [(0x80,'add'),(0x88,'ld'),(0x90,'adc'),(0x98,'ld'),
                               (0xA0,'sub'),(0xB0,'sbc'),(0xC0,'and'),
                               (0xD0,'xor'),(0xE0,'or'),(0xF0,'cp')]:
            if base_op <= c2 < base_op + 8:
                return (3, mnem, f'{R8[c2 & 7]}, {ext_reg}' if c2 >= 0x98 else
                                 f'{ext_reg}, {R8[c2 & 7]}', refs, warn)
        return (3, 'db', f'0x{b:02X}, 0x{bank_idx:02X}, 0x{c2:02X}', refs,
                f'ext-reg bank{bank_num} op=0x{c2:02X}')

    # ---- LONG extended-register prefix (0xE7) — next byte is the r32 code ----
    if b == 0xE7:
        if not _safe(data, pos, 3): return None
        code = data[pos+1]
        if code < 0x40 and (code & 3) == 0:            # banked XWA/XBC/XDE/XHL
            ext_reg = f"X{('WA','BC','DE','HL')[(code >> 2) & 3]}{code >> 4}"
        elif 0xE0 <= code and (code & 3) == 0:          # current-bank X-registers
            ext_reg = ('XWA','XBC','XDE','XHL','XIX','XIY','XIZ','XSP')[(code - 0xE0) >> 2]
        else:
            ext_reg = f"?{code:02X}"
        c2 = data[pos+2]
        if c2 == 0x04: return (3, 'push', ext_reg, refs, warn)
        if c2 == 0x05: return (3, 'pop',  ext_reg, refs, warn)
        if c2 == 0x06: return (3, 'cpl',  ext_reg, refs, warn)
        if c2 == 0x07: return (3, 'neg',  ext_reg, refs, warn)
        if c2 == 0x10: return (3, 'daa',  ext_reg, refs, warn)
        if c2 == 0x12: return (3, 'extz', ext_reg, refs, warn)
        if c2 == 0x13: return (3, 'exts', ext_reg, refs, warn)
        if c2 == 0x03:                                  # ld r32, imm32 (4-byte imm)
            if not _safe(data, pos, 7): return None
            imm = int.from_bytes(bytes(data[pos+3:pos+7]), 'little')
            return (7, 'ld', f'{ext_reg}, 0x{imm:08X}', refs, warn)
        if 0x60 <= c2 <= 0x67:
            return (3, 'inc', f'{(c2 & 7) or 8}, {ext_reg}', refs, warn)
        if 0x68 <= c2 <= 0x6F:
            return (3, 'dec', f'{(c2 & 7) or 8}, {ext_reg}', refs, warn)
        if 0xA8 <= c2 <= 0xAF:                          # ld r32, #3 (compact imm)
            return (3, 'ld', f'{ext_reg}, {c2 & 7}', refs, warn)
        if 0xC8 <= c2 <= 0xCF:                          # ALU r32, imm32
            if not _safe(data, pos, 7): return None
            imm = int.from_bytes(bytes(data[pos+3:pos+7]), 'little')
            mnem = ('add','adc','sub','sbc','and','xor','or','cp')[c2 & 7]
            return (7, mnem, f'{ext_reg}, 0x{imm:08X}', refs, warn)
        if 0xD8 <= c2 <= 0xDF:                          # cp r32, #3
            return (3, 'cp', f'{ext_reg}, {c2 & 7}', refs, warn)
        return (3, 'db', f'0x{b:02X}, 0x{code:02X}, 0x{c2:02X}', refs,
                f'ext-reg-long op=0x{c2:02X}')

    if reg is None:
        return None

    # ---- Size gate: sub-ops that do not exist at this operand size ----
    if sz not in _REG_SUB_SIZES.get(c, ''):
        uw = UNDEF_MEASURED if c in _REG_SUB_MEASURED else UNDEF_BLANK
        return (2, 'db', f'0x{b:02X}, 0x{c:02X}', refs, uw)

    # ---- Word-only / word+long specials (catalogue 900/L1 p170) ----
    if c in (0x0E, 0x0F):                     # BS1F / BS1B A, r   (word)
        return (2, 'bs1f' if c == 0x0E else 'bs1b', f'A, {reg}', refs, warn)
    if c == 0x14:                             # PAA r               (word, long)
        return (2, 'paa', reg, refs, warn)
    if c == 0x16:                             # MIRR r              (word)
        return (2, 'mirr', reg, refs, warn)
    if c == 0x19:                             # MULA rr: dst coded LONG
        # dst <- dst + (XDE) x (XHL), XHL -= 2 ; D8+r : 19 names the long register.
        dst = wide_override if reg_override is not None else R32[b & 7]
        return (2, 'mula', dst, refs, warn)
    if c in (0x38, 0x39, 0x3A, 0x3C, 0x3D, 0x3E):
        # MINCn / MDECn num, r (word) : the 16-bit immediate holds num - step.
        if not _safe(data, pos, 4): return None
        step = (1, 2, 4)[(c & 3)] if c < 0x3B else (1, 2, 4)[(c - 0x3C)]
        num = (u16(data, pos + 2) + step) & 0xFFFF
        mnem = ('minc' if c < 0x3B else 'mdec') + str(step)
        return (4, mnem, f'0x{num:04X}, {reg}', refs, warn)

    # ---- Single-op instructions (second byte is exact) ----
    # ---- MUL/DIV immediate (second byte 0x08-0x0B, imm follows) ----
    # Dest = wide register (one size up), from prefix r field
    if c in (0x08, 0x09, 0x0A, 0x0B):
        mnem = ('mul', 'muls', 'div', 'divs')[c - 0x08]
        if wide_override is not None:
            dr = wide_override
        else:
            dr = _mul_dest_reg(b & 7, sz)
            if dr is None:   # byte rr,# with W/B/D/H: "Specification not possible!"
                return (2, 'db', f'0x{b:02X}, 0x{c:02X}', refs, UNDEF_BLANK)
        if sz == 'b':
            if not _safe(data, pos, 3): return None
            imm = data[pos + 2]
            return (3, mnem, f'{dr}, 0x{imm:02X}', refs, warn)
        else:
            if not _safe(data, pos, 4): return None
            imm = u16(data, pos + 2)
            return (4, mnem, f'{dr}, 0x{imm:04X}', refs, warn)

    if c == 0x04:
        return (2, 'push', reg, refs, warn)
    if c == 0x05:
        return (2, 'pop', reg, refs, warn)
    if c == 0x06:
        return (2, 'cpl', reg, refs, warn)
    if c == 0x07:
        return (2, 'neg', reg, refs, warn)
    if c == 0x10:
        return (2, 'daa', reg, refs, warn)
    if c == 0x12:
        return (2, 'extz', reg, refs, warn)
    if c == 0x13:
        return (2, 'exts', reg, refs, warn)

    if c == 0x0C:
        # LINK r32, d16 (E8+r, 4 bytes total)
        if not _safe(data, pos, 4): return None
        n = s16(data, pos+2)
        w = warn
        # Any register: a POSITIVE frame size folds the frame back over the
        # saved register (see check_broken_link; bugs_silicon LINK_XIY_N_GE_5).
        if check_broken_link(n):
            w = (f'!SUSPECT positive frame: XSP rises over the saved {reg} '
                 f'(Toshiba ADD XSP,dd, HW-confirmed 2026-12-15); locals need link {reg}, -{n}')
        return (4, 'link', f'{reg}, {n}', refs, w)

    if c == 0x0D:
        # UNLK r32
        return (2, 'unlk', reg, refs, warn)

    if c == 0x1C:
        # DJNZ r, d8
        if not _safe(data, pos, 3): return None
        d = s8(data, pos+2)
        target = (cur_addr + 3 + d) & 0xFFFFFF
        refs.append((target, 'jump'))
        return (3, 'djnz', f'{reg}, 0x{target:06X}', refs, warn)

    if c == 0x2E:
        # LDC cr, r  (write CR) — encoding: [prefix][0x2E][cr_num]
        # prefix: C8+r=ldcb(R8), D8+r=ldcw(R16, shown as WA…SP), E8+r=ldcl(R32)
        # D0+r (broken!) was the old t900as.py bug (zz=0x08 → D0). Fixed: zz=0x10→D8, zz=0x20→E8.
        # CC900 uses: E8 2E cr for DMAS/DMAD (32-bit source/dest addr)
        #             D8 2E cr for DMAC (16-bit count, displayed as WA — HW 2026-07-03: D8=word/R16)
        #             C9 2E cr for DMAM (8-bit mode, A register)
        if not _safe(data, pos, 3): return None
        cr = data[pos+2]
        cr_nm = CR_NAMES.get(cr, f'CR_0x{cr:02X}')
        return (3, 'ldc', f'{cr_nm}, {reg}', refs, warn)

    if c == 0x2F:
        # LDC r, cr  (read CR) — encoding: [prefix][0x2F][cr_num]
        # Reads CR into register. For a word (R16/WA) CR read use the D8 word
        # register-direct prefix — NOT D0 (D0..D7 is a WORD MEMORY family, not a
        # register prefix; HW-confirmed 2026-07-03). Safe: ldcb for R8, ldcw (D8)
        # for R16, or ldcl (E8) for R32.
        if not _safe(data, pos, 3): return None
        cr = data[pos+2]
        cr_nm = CR_NAMES.get(cr, f'CR_0x{cr:02X}')
        return (3, 'ldc', f'{reg}, {cr_nm}', refs, warn)

    if c == 0x03:
        # LD r, imm
        isz = _imm_for_size(sz)
        if not _safe(data, pos, 2 + isz): return None
        if isz == 1: imm = u8(data, pos+2)
        elif isz == 2: imm = u16(data, pos+2)
        else: imm = u32(data, pos+2)
        nm = annotate_addr(imm)
        s = f'0x{imm:0{isz*2}X}'
        if nm: s += f'  ; {nm}'
        return (2 + isz, 'ld', f'{reg}, {s}', refs, warn)

    # ---- INC / DEC ----
    if 0x60 <= c <= 0x67:
        n = c & 0x07
        if n == 0: n = 8
        return (2, 'inc', f'{n}, {reg}', refs, warn)
    if 0x68 <= c <= 0x6F:
        n = c & 0x07
        if n == 0: n = 8
        return (2, 'dec', f'{n}, {reg}', refs, warn)

    # ---- LD r, imm3 (3-bit immediate packed in opcode byte)  0xA8..0xAF ----
    if 0xA8 <= c <= 0xAF:
        imm3 = c & 0x07
        return (2, 'ld', f'{reg}, {imm3}', refs, warn)

    # ---- CP r, imm3  0xD8..0xDF ----
    if 0xD8 <= c <= 0xDF:
        imm3 = c & 0x07
        return (2, 'cp', f'{reg}, {imm3}', refs, warn)

    # ---- ALU R, r (second byte = op_base + R_dest) ----
    # Determine destination register set based on source register size
    def dest_reg(idx):
        if sz == 'b': return R8[idx]
        if sz == 'w': return R16[idx]
        return R32[idx]

    alu_r_ops = {
        0x80: 'add', 0x88: 'ld',  0x90: 'adc', 0x98: None,  # 0x98 = LD r, R (reverse)
        0xA0: 'sub', 0xB0: 'sbc', 0xB8: 'ex',
        0xC0: 'and', 0xD0: 'xor', 0xE0: 'or',  0xF0: 'cp',
    }
    for base_op, mnem in alu_r_ops.items():
        if base_op <= c < base_op + 8:
            R_idx = c & 0x07
            # `adc W, B` (CA 90) fails on NGPC silicon when W > 0 — see
            # bugs_silicon.json ADC_W_B_W_GT_0. Static disasm can't know W's
            # runtime value, so flag the instruction for review.
            if (mnem == 'adc' and sz == 'b'
                    and reg == 'B' and dest_reg(R_idx) == 'W'):
                warn = '!BROKEN adc W,B fails when W>0 (silicon) — keep W==0 or restructure'
            # NOTE (HW-confirmed 2026-07-03): D8..DF ALU r+r is a WORD (16-bit)
            # operation on R16 and works correctly on real NGPC silicon — it is
            # NOT broken. It was previously (incorrectly) flagged BROKEN under the
            # belief that D8..DF was a 32-bit long-register prefix. Real-HW test:
            # `D8 89` (= `ld BC, WA`) with XWA=0x11223344, XBC=0xAAAAAAAA yields
            # XBC=0xAAAA3344 — a clean word copy (high16 preserved). The historical
            # `_emit_copy_xwa_to_xhl` byte-split (toolchain, 2026-05-20) was needed
            # because `D8 8B` is actually `ld HL, WA` (word, low16 only), NOT the
            # 32-bit `ld XHL, XWA` copy the toolchain intended — the correct 32-bit
            # copy uses the E8 (lword) prefix: `E8 8B` = `ld XHL, XWA`. So no warn
            # is emitted here for D8..DF.
            if base_op == 0x98:
                # LD r, R  (reverse direction)
                return (2, 'ld', f'{reg}, {dest_reg(R_idx)}', refs, warn)
            if mnem:
                return (2, mnem, f'{dest_reg(R_idx)}, {reg}', refs, warn)

    # ---- ALU r, imm ----
    alu_imm_ops = {
        0xC8: 'add', 0xC9: 'adc', 0xCA: 'sub', 0xCB: 'sbc',
        0xCC: 'and', 0xCD: 'xor', 0xCE: 'or',  0xCF: 'cp',
    }
    if c in alu_imm_ops:
        isz = _imm_for_size(sz)
        if not _safe(data, pos, 2 + isz): return None
        if isz == 1: imm = u8(data, pos+2)
        elif isz == 2: imm = u16(data, pos+2)
        else: imm = u32(data, pos+2)
        nm = annotate_addr(imm)
        s = f'0x{imm:0{isz*2}X}'
        if nm: s += f'  ; {nm}'
        return (2 + isz, alu_imm_ops[c], f'{reg}, {s}', refs, warn)

    # ---- Shifts / rotates by immediate ----
    shift_ops = {
        0xE8: 'rlc', 0xE9: 'rrc', 0xEA: 'rl',  0xEB: 'rr',
        0xEC: 'sla', 0xED: 'sra', 0xEE: 'sll', 0xEF: 'srl',
    }
    if c in shift_ops:
        if not _safe(data, pos, 3): return None
        count = data[pos+2] & 0x0F
        if count == 0: count = 16
        return (3, shift_ops[c], f'{count}, {reg}', refs, warn)

    # ---- Shifts / rotates by A ----
    shift_a_ops = {
        0xF8: 'rlc', 0xF9: 'rrc', 0xFA: 'rl',  0xFB: 'rr',
        0xFC: 'sla', 0xFD: 'sra', 0xFE: 'sll', 0xFF: 'srl',
    }
    if c in shift_a_ops:
        return (2, shift_a_ops[c], f'A, {reg}', refs, warn)

    # ---- Bit operations ----
    if 0x20 <= c <= 0x24:
        bit_ops = {0x20:'andcf', 0x21:'orcf', 0x22:'xorcf', 0x23:'ldcf', 0x24:'stcf'}
        if not _safe(data, pos, 3): return None
        bit = data[pos+2] & 0x0F
        return (3, bit_ops[c], f'{bit}, {reg}', refs, warn)
    if 0x28 <= c <= 0x2C:
        bit_a_ops = {0x28:'andcf', 0x29:'orcf', 0x2A:'xorcf', 0x2B:'ldcf', 0x2C:'stcf'}
        return (2, bit_a_ops[c], f'A, {reg}', refs, warn)
    if 0x30 <= c <= 0x34:
        bit2_ops = {0x30:'res', 0x31:'set', 0x32:'chg', 0x33:'bit', 0x34:'tset'}
        if not _safe(data, pos, 3): return None
        bit = data[pos+2] & 0x0F
        return (3, bit2_ops[c], f'{bit}, {reg}', refs, warn)

    # ---- SCC cc, r ----
    if 0x70 <= c <= 0x7F:
        cc_idx = c & 0x0F
        return (2, 'scc', f'{CC[cc_idx]}, {reg}', refs, warn)

    # ---- MUL/DIV (register form) — dest is one size wider than source ----
    # sz='b' → R16 dest, sz='w' → R32 dest (datasheet §5 MUL/DIV)
    if 0x40 <= c <= 0x5F:
        dr = _mul_dest_reg(c & 7, sz)
        if dr is None:       # byte RR,r with an even RR code: no such register
            return (2, 'db', f'0x{b:02X}, 0x{c:02X}', refs, UNDEF_BLANK)
        mnem = ('mul', 'muls', 'div', 'divs')[(c - 0x40) >> 3]
        return (2, mnem, f'{dr}, {reg}', refs, warn)

    return None  # unrecognized

# ============================================================
# decode_zz_mem — indirect and abs16 load/store forms
#
# For bytes 0x80..0xFF (excluding the zz==3/B0_mem group), the first byte encodes
# both the memory addressing mode and the data size (zz):
#
#   First byte layout: s z z m m m m m
#     s      = bit 7 (always 1 in this group)
#     zz     = bits [5:4] — data size: 00=byte, 01=word, 10=lword
#     mmmmm  = _getmem() — addressing mode index 0..21
#
# _getmem(b): extracts the 5-bit mem mode from bits [6,3:0]:
#   mm = b & 0x4F  (mask out bits [5:4] = zz, keep bit6 and bits[3:0])
#   mem = ((mm & 0x40) >> 2) | (mm & 0x0F)  → 0..21
#
# mem mode table (see _retmem_info):
#   0..7   → (r32)          ARI: indirect via XWA..XSP
#   8..15  → (r32+d8)       ARID: indirect with signed 8-bit displacement
#   16     → (abs8)         ABS_B: 1-byte absolute address
#   17     → (abs16)        ABS_W: 2-byte absolute address (C1, D1, E1 prefixes)
#   18     → (abs24)        ABS_L: 3-byte absolute address
#   19     → ARI secondary  various r32+offset/index modes
#   20     → (-r32)         ARI_PD: pre-decrement
#   21     → (r32+)         ARI_PI: post-increment
#   >=23   → C8+zz+r        register source → routed to decode_zz_r
#
# Special hard-coded patterns (checked before general dispatch):
#   0x84 0x10        → LDIW  (XDE+),(XHL+)  — single word copy (NGPC: XIY/XIX)
#   0x95 0x11        → LDIRW (XDE+),(XHL+)  — repeat word copy (NGPC: XIY/XIX)
#   0xC1/0xD1/0xE1   → abs16 byte/word/lword loads (safe — these are mem forms, not ALU prefix)
#
# D0..D5 are the WORD members of this family (HW-confirmed 2026-07-03), exactly
# like C0..C5 (byte) and E0..E5 (long): `D2 AF 4D 00 61` = `incw 1,(0x004DAF)`.
# They go through the general _retmem_info path, which takes the size from zz.
# ============================================================

def _getmem(b):
    """Extract 5-bit memory mode from first byte of an indirect instruction.
    Layout: bit6 → bit4 of result, bits[3:0] → bits[3:0] of result.
    Values 0..21 = memory addressing modes; >=23 = register source (→ decode_zz_r)."""
    mm = b & 0x4F
    return ((mm & 0x40) >> 2) | (mm & 0x0F)

def _getzz_mem(b):
    """Extract 2-bit data-size field from first byte: bits[5:4] → 00=byte, 01=word, 10=lword."""
    return (b & 0x30) >> 4

def decode_zz_mem(data, pos, cur_addr, base):
    b = data[pos]
    refs = []
    warn = None

    mem = _getmem(b)
    zz  = _getzz_mem(b)

    # ============================================================
    # Special hard-coded patterns from our toolchain (confirmed HW)
    # ============================================================

    # 0x84 0x10 — what the legacy t900as emits for LDIW. NOT the standard
    # encoding (asl / asm900: ldiw = 93 10, ldi (XIX+),(XIY+) = 85 10) and no
    # pointer pair is selected by register 4; kept so old homebrew still reads.
    # (0x95 0x11 = ldirw (XIX+),(XIY+) is decoded by the general path below.)
    if b == 0x84 and _safe(data, pos, 2) and data[pos+1] == 0x10:
        return (2, 'ldiw', '(XDE+),(XHL+)', refs,
                'non-standard LDIW encoding 84 10 (legacy t900as; asm900 ldiw = 93 10)')

    # ============================================================
    # (r32+d8) forms — load
    # 0x88..0x8F d8 op  → LD R8, (r32+d8)
    # 0x98..0x9F d8 op  → LD R16, (r32+d8)
    # 0xA8..0xAF d8 op  → LD R32, (r32+d8)
    # ============================================================
    if 0x88 <= b <= 0x8F:
        if not _safe(data, pos, 3): return None
        r32_idx = b & 0x07
        d = s8(data, pos+1)
        op = data[pos+2]
        if 0x20 <= op <= 0x27:
            r_idx = op & 0x07
            sign = '+' if d >= 0 else ''
            return (3, 'ld', f'{R8[r_idx]}, ({R32[r32_idx]}{sign}{d})', refs, warn)

    if 0x98 <= b <= 0x9F:
        if not _safe(data, pos, 3): return None
        r32_idx = b & 0x07
        d = s8(data, pos+1)
        op = data[pos+2]
        if 0x20 <= op <= 0x27:
            r_idx = op & 0x07
            sign = '+' if d >= 0 else ''
            return (3, 'ld', f'{R16[r_idx]}, ({R32[r32_idx]}{sign}{d})', refs, warn)

    if 0xA8 <= b <= 0xAF:
        if not _safe(data, pos, 3): return None
        r32_idx = b & 0x07
        d = s8(data, pos+1)
        op = data[pos+2]
        if 0x20 <= op <= 0x27:
            r_idx = op & 0x07
            sign = '+' if d >= 0 else ''
            return (3, 'ld', f'{R32[r_idx]}, ({R32[r32_idx]}{sign}{d})', refs, warn)

    # ============================================================
    # (r32+d8) forms — store
    # 0xB8..0xBF d8 op
    # 0x30..0x37 → LD (r32+d8), R16 or R32
    # 0x31..0x38 → LD (r32+d8), R8 (different base in our assembler)
    # 0x50..0x57 → LD (r32+d8), R16 (datasheet §5 instruction map)
    # 0x60..0x67 → LD (r32+d8), R32
    # ============================================================
    if 0xB8 <= b <= 0xBF:
        if not _safe(data, pos, 3): return None
        r32_idx = b & 0x07
        d = s8(data, pos+1)
        op = data[pos+2]
        sign = '+' if d >= 0 else ''
        mem_str = f'({R32[r32_idx]}{sign}{d})'

        if 0x40 <= op <= 0x47:
            return (3, 'ld', f'{mem_str}, {R8[op & 7]}', refs, warn)
        if 0x50 <= op <= 0x57:
            return (3, 'ld', f'{mem_str}, {R16[op & 7]}', refs, warn)
        if 0x60 <= op <= 0x67:
            return (3, 'ld', f'{mem_str}, {R32[op & 7]}', refs, warn)
        # Our assembler uses 0x30/0x31 for store (alternate encoding)
        if 0x30 <= op <= 0x37:
            # Ambiguous: could be R16 or R32 — use R16 (common case)
            return (3, 'ld', f'{mem_str}, {R16[op & 7]}', refs, warn)
        if 0x38 <= op <= 0x3F:
            return (3, 'ld', f'{mem_str}, {R32[op & 7]}', refs, warn)
        # Byte store variant 0x31+R8 (our toolchain)
        # Already covered by 0x30-0x37 above; handle specifically if needed

    # ============================================================
    # abs16 byte load — C1 lo hi (0x20+R8)
    # ============================================================
    if b == 0xC1:
        if not _safe(data, pos, 4): return None
        addr = u16(data, pos+1)
        op   = data[pos+3]
        if 0x20 <= op <= 0x27:
            r_idx = op & 0x07
            mem_s, anm = fmt_mem(addr)
            s = f'{R8[r_idx]}, {mem_s}'
            if anm: s += f'  ; {anm}'
            return (4, 'ld', s, refs, warn)

    # ============================================================
    # abs16 word load — D1 lo hi (0x20+R16)  (SAFE — not D0 ALU)
    # ============================================================
    if b == 0xD1:
        if not _safe(data, pos, 4): return None
        addr = u16(data, pos+1)
        op   = data[pos+3]
        if 0x20 <= op <= 0x27:
            r_idx = op & 0x07
            mem_s, anm = fmt_mem(addr)
            s = f'{R16[r_idx]}, {mem_s}'
            if anm: s += f'  ; {anm}'
            return (4, 'ld', s, refs, warn)
        # Any other op: general memory decoder below (`D1 66 40 64` = `incw 4,(0x4066)`)

    # ============================================================
    # abs16 long load — E1 lo hi (0x20+R32)
    # ============================================================
    if b == 0xE1:
        if not _safe(data, pos, 4): return None
        addr = u16(data, pos+1)
        op   = data[pos+3]
        if 0x20 <= op <= 0x27:
            r_idx = op & 0x07
            mem_s, anm = fmt_mem(addr)
            s = f'{R32[r_idx]}, {mem_s}'
            if anm: s += f'  ; {anm}'
            return (4, 'ld', s, refs, warn)

    # (2026-12-19) Two old shortcuts were removed here: `C5 r 40+R` read as a
    # post-increment store and `80 15 r 20+R` as a post-increment load. Neither is
    # a Toshiba encoding: `C5 0A 43` is `mul BC,(XDE0+:4)`, and `80 15` is no
    # instruction. The general decoder below handles both.

    # ============================================================
    # General fallback using _retmem_info — covers all other mem modes
    # (ARI_XWA..XSP, ARI_PD, ARI_PI, ARI, ABS_B, ABS_L, etc.)
    # ============================================================
    n, mem_str, addr_val = _retmem_info(data, pos, mem)
    if n is None:
        return None
    if not _safe(data, pos, n + 1):
        return None
    op = data[pos + n]
    ann = ''
    if addr_val is not None:
        anm = annotate_addr(addr_val)
        if anm: ann = f'  ; {anm}'

    # Select register set from zz
    if zz == 0:   reg_set = R8
    elif zz == 1: reg_set = R16
    else:         reg_set = R32
    # LD R, (mem) — 0x20+R
    if 0x20 <= op <= 0x27:
        return (n+1, 'ld', f'{reg_set[op & 7]}, {mem_str}{ann}', refs, warn)
    # ALU R, (mem)
    for base_op, mnem in [(0x80,'add'),(0x90,'adc'),(0xA0,'sub'),(0xB0,'sbc'),
                           (0xC0,'and'),(0xD0,'xor'),(0xE0,'or'),(0xF0,'cp')]:
        if base_op <= op < base_op + 8:
            return (n+1, mnem, f'{reg_set[op & 7]}, {mem_str}{ann}', refs, warn)
    # ADD/SUB/AND/XOR/OR/CP (mem), R — 0x88+R range
    for base_op, mnem in [(0x88,'add'),(0x98,'adc'),(0xA8,'sub'),(0xB8,'sbc'),
                           (0xC8,'and'),(0xD8,'xor'),(0xE8,'or'),(0xF8,'cp')]:
        if base_op <= op < base_op + 8:
            return (n+1, mnem, f'{mem_str}, {reg_set[op & 7]}{ann}', refs, warn)
    # Long size stops here: asm900 has no long push / ex / inc / dec / shift /
    # ALU-immediate / mul-div / block op on memory (emulator
    # tests/data/asm900_source_memory_group.tsv). E0..E5 + those sub-ops are data.
    if zz == 2:
        return None
    # Size suffix for the forms with no register operand to carry the size:
    # `C1 66 40 61` = inc 1,(0x4066) but `D1 66 40 61` = incw 1,(0x4066).
    sfx = ('', 'w')[zz]
    # EX (mem), R — 0x30+R
    if 0x30 <= op <= 0x37:
        return (n+1, 'ex', f'{mem_str}, {reg_set[op & 7]}{ann}', refs, warn)
    # INC/DEC n, (mem) — 0x60+n / 0x68+n
    if 0x60 <= op <= 0x67:
        cnt = (op & 7) or 8
        return (n+1, 'inc' + sfx, f'{cnt}, {mem_str}{ann}', refs, warn)
    if 0x68 <= op <= 0x6F:
        cnt = (op & 7) or 8
        return (n+1, 'dec' + sfx, f'{cnt}, {mem_str}{ann}', refs, warn)
    # PUSH (mem) — 0x04
    if op == 0x04:
        return (n+1, 'push' + sfx, f'{mem_str}{ann}', refs, warn)
    # RLD/RRD [A], (mem) — 0x06/0x07
    if op == 0x06 and zz == 0: return (n+1, 'rld', f'A, {mem_str}{ann}', refs, warn)
    if op == 0x07 and zz == 0: return (n+1, 'rrd', f'A, {mem_str}{ann}', refs, warn)
    # Rotates/shifts (mem) — 0x78..0x7F
    shift_mem = {0x78:'rlc',0x79:'rrc',0x7A:'rl',0x7B:'rr',
                 0x7C:'sla',0x7D:'sra',0x7E:'sll',0x7F:'srl'}
    if op in shift_mem:
        return (n+1, shift_mem[op] + sfx, f'{mem_str}{ann}', refs, warn)
    # ALU (mem), #imm — 0x38..0x3F
    alu_imm = {0x38:'add',0x39:'adc',0x3A:'sub',0x3B:'sbc',
               0x3C:'and',0x3D:'xor',0x3E:'or',0x3F:'cp'}
    if op in alu_imm:
        if zz == 0:
            if not _safe(data, pos, n + 2): return None
            imm = data[pos + n + 1]
            return (n+2, alu_imm[op], f'{mem_str}, 0x{imm:02X}{ann}', refs, warn)
        elif zz == 1:
            if not _safe(data, pos, n + 3): return None
            imm = u16(data, pos + n + 1)
            return (n+3, alu_imm[op] + sfx, f'{mem_str}, 0x{imm:04X}{ann}', refs, warn)
    # MUL/MULS/DIV/DIVS RR, (mem) — 0x40..0x5F (dest one size wider than zz)
    if 0x40 <= op <= 0x5F:
        mul_ops = {0x40:'mul', 0x48:'muls', 0x50:'div', 0x58:'divs'}
        for base, mnem in mul_ops.items():
            if base <= op < base + 8:
                dr = _mul_dest_reg(op & 7, 'b' if zz == 0 else 'w')
                if dr is None: return None
                return (n+1, mnem, f'{dr}, {mem_str}{ann}', refs, warn)
    # LDI/LDIR/LDD/LDDR/CPI/CPIR/CPD/CPDR — 0x10..0x17
    _block_ops = {0x10:'ldi', 0x11:'ldir', 0x12:'ldd', 0x13:'lddr',
                  0x14:'cpi', 0x15:'cpir', 0x16:'cpd', 0x17:'cpdr'}
    # Register-indirect only (asl: ldi = 83 10, ldiw = 93 10, ldi (XIX+),(XIY+) = 85 10);
    # on an absolute or indexed mode these bytes are data, not a block op.
    if op in _block_ops and mem <= 7:
        if op <= 0x13:
            # LDx: the register selects the pointer PAIR — 3 = (XDE+),(XHL+), 5 = (XIX+),(XIY+)
            pair = {3: ('XDE', 'XHL'), 5: ('XIX', 'XIY')}.get(mem)
            if pair is None: return None
            step = '+' if op <= 0x11 else '-'
            return (n+1, _block_ops[op] + sfx, f'({pair[0]}{step}),({pair[1]}{step})', refs, warn)
        # CPx: `cpir A,(XHL+)` = 83 15, `cpd A,(XBC-)` = 81 16
        step = '+' if op <= 0x15 else '-'
        return (n+1, _block_ops[op] + sfx, f'{("A", "WA")[zz]}, ({R32[mem]}{step})', refs, warn)
    # LD (nn), (mem) — 0x19  (dest=nn abs16, src=mem indirect, per datasheet §5)
    if op == 0x19:
        if not _safe(data, pos, n + 3): return None
        nn = u16(data, pos + n + 1)
        nn_s, nn_anm = fmt_mem(nn)
        ann2 = f'  ; {nn_anm}' if nn_anm else ''
        return (n+3, 'ld' + sfx, f'{nn_s}, {mem_str}{ann2}', refs, warn)

    return None

# ============================================================
# _retmem_info — decode the addressing-mode bytes for a given mem index
#
# Called by decode_zz_mem and decode_B0_mem after extracting mem=_getmem(b).
# pos points to the first byte (the prefix byte b), not the byte after it.
#
# Returns (n_consumed, mem_str, addr_val_or_None) or (None, None, None) on error.
#   n_consumed : total bytes consumed INCLUDING the prefix byte b.
#   mem_str    : human-readable address expression, e.g. "(XWA+4)" or "(0x8032)".
#   addr_val   : numeric address if statically known (for HW annotation), else None.
#
# Trailing operation byte is NOT consumed here — callers read data[pos + n_consumed].
# ============================================================

def _retmem_info(data, pos, mem):
    # mem 0..7  — ARI: register-indirect (r32), no extra bytes
    if 0 <= mem <= 7:
        return (1, f'({R32[mem]})', None)

    # mem 8..15 — ARID: register-indirect with signed 8-bit displacement (r32+d8)
    elif 8 <= mem <= 15:
        if not _safe(data, pos, 2): return (None, None, None)
        d = s8(data, pos+1)
        sign = '+' if d >= 0 else ''
        return (2, f'({R32[mem-8]}{sign}{d})', None)

    # mem 16 — ABS_B: 1-byte absolute address (I/O space 0x00..0xFF)
    elif mem == 16:
        if not _safe(data, pos, 2): return (None, None, None)
        addr = data[pos+1]
        return (2, f'(0x{addr:02X})', addr)

    # mem 17 — ABS_W: 2-byte absolute address (0x0000..0xFFFF, covers all HW registers)
    #   Used by C1 (byte), D1 (word), E1 (lword) prefix bytes in decode_zz_mem
    elif mem == 17:
        if not _safe(data, pos, 3): return (None, None, None)
        addr = u16(data, pos+1)
        return (3, f'(0x{addr:04X})', addr)

    # mem 18 — ABS_L: 3-byte absolute address (full 24-bit address space)
    elif mem == 18:
        if not _safe(data, pos, 4): return (None, None, None)
        addr = u24(data, pos+1)
        return (4, f'(0x{addr:06X})', addr)

    # mem 19 — ARI with secondary byte: encodes (r32), (r32+d16), or (r32+reg)
    #   Second byte layout: [register code:6][mode:2]
    #   mode 0x00 → (r32)       — same as mem 0..7 but via secondary byte
    #   mode 0x01 → (r32+d16)   — with signed 16-bit displacement (4 bytes total)
    #   0x03      → (r32+R8)    — indexed: third byte = r32 code, fourth = r8 code
    #   0x07      → (r32+R16)   — indexed: third byte = r32 code, fourth = r16 code
    #   Both index codes are EXTENDED register codes (asl: `(XHL+A)` = 03 EC E0,
    #   `(XIY+B)` = 03 F4 E5), not 3-bit indexes. Any other xxxxxx11 byte is no mode.
    elif mem == 19:
        if not _safe(data, pos, 2): return (None, None, None)
        b2 = data[pos+1]
        mode = b2 & 0x03
        if mode == 0x00:                 # (r32) — secondary-byte form
            return (2, f'({_rcode_r32_name(b2)})', None)
        elif mode == 0x01:               # (r32+d16) — displacement 16
            if not _safe(data, pos, 4): return (None, None, None)
            d = s16(data, pos+2)
            # hex on 4 digits: the width tells the d16 form apart from the d8 one
            disp = f'+0x{d:04X}' if d >= 0 else f'-0x{-d:04X}'
            return (4, f'({_rcode_r32_name(b2)}{disp})', None)
        elif b2 in (0x03, 0x07):         # (r32+r8) / (r32+r16)
            if not _safe(data, pos, 4): return (None, None, None)
            base = _rcode_r32_name(data[pos+2])
            idx = _rcode_name(data[pos+3], 'w' if b2 == 0x07 else 'b')
            if idx is None: return (None, None, None)
            return (4, f'({base}+{idx})', None)
        return (None, None, None)

    # mem 20 / 21 — ARI_PD / ARI_PI: pre-decrement (-r32) / post-increment (r32+)
    #   Second byte `rrrrrrss`: register code, then the step: 00 = 1, 01 = 2,
    #   10 = 4 (11 does not exist). The step is printed as asm900 writes it,
    #   `(-XHL:4)`, `(XIX+:1)`: asm900 defaults it to the operand size, but the
    #   bytes may say otherwise (`E4 EC 22` = `ld XDE,(-XHL:1)`).
    elif mem in (20, 21):
        if not _safe(data, pos, 2): return (None, None, None)
        code = data[pos+1]
        if code & 3 == 3: return (None, None, None)
        name, step = _rcode_r32_name(code & 0xFC), 1 << (code & 3)
        if mem == 20:
            return (2, f'(-{name}:{step})', None)
        return (2, f'({name}+:{step})', None)

    # mem >= 23 — register-source forms (C8+zz+r prefix) — should be routed to decode_zz_r
    # This path means a caller passed an unexpected mem value.
    return (None, None, None)

# ============================================================
# decode_B0_mem — B0 memory forms (abs stores, RET cc, JP/CALL/LD indirect)
# First byte has getzz == 3 (bits 5:4 = 11), so 0xB0-0xBF or 0xF0-0xFF
# ============================================================

def decode_B0_mem(data, pos, cur_addr, base):
    b = data[pos]
    refs = []
    warn = None

    # ---- RET cc  — 0xB0 + 0xF0+cc ----
    if b == 0xB0 and _safe(data, pos, 2) and data[pos+1] >= 0xF0:
        cc_idx = data[pos+1] & 0x0F
        if cc_idx == 8:
            return (2, 'ret', '', refs, warn)
        return (2, 'ret', CC[cc_idx], refs, warn)

    # ---- LDAR R, $+4+d16  — 0xF3 0x13 d16 op ----
    if b == 0xF3 and _safe(data, pos, 2) and data[pos+1] == 0x13:
        if not _safe(data, pos, 5): return None
        d = s16(data, pos+2)
        target = (cur_addr + 4 + d) & 0xFFFFFF
        op = data[pos+4]
        r_idx = op & 0x07
        if op & 0x10:  # s-bit: 0=word(R16), 1=long(R32) — datasheet §5 LDAR encoding
            return (5, 'ldar', f'{R32[r_idx]}, 0x{target:06X}', refs, warn)
        return (5, 'ldar', f'{R16[r_idx]}, 0x{target:06X}', refs, warn)

    # ---- General retmem dispatch ----
    mem = _getmem(b)
    n, mem_str, addr_val = _retmem_info(data, pos, mem)
    if n is None:
        return None

    # Annotation for known HW addresses
    ann = ''
    if addr_val is not None:
        anm = annotate_addr(addr_val)
        if anm: ann = f'  ; {anm}'

    if not _safe(data, pos, n + 1):
        return None
    op = data[pos + n]

    # JP / CALL / LDA take the EFFECTIVE ADDRESS itself, not the memory at it
    # (Toshiba: `JP cc,mem` = PC <- mem ; `LDA R,mem` = R <- mem). asm900 writes
    # the operand without parentheses (`jp NZ,XHL`, `call 0x1234`,
    # `lda XWA,XIX+0x10`) and refuses the parenthesised form. An absolute
    # address is a static branch target: it gets a label like JP #24 does.
    ea_str = mem_str[1:-1]
    if addr_val is not None:
        nm = annotate_addr(addr_val)
        ea_ann = f'  ; {nm}' if nm else ''
    else:
        ea_ann = ''

    # JP [cc,] mem — 0xD0+cc
    if 0xD0 <= op <= 0xDF:
        cc_idx = op & 0x0F
        if addr_val is not None:
            refs.append((addr_val, 'jump'))
        if cc_idx == 8:
            return (n+1, 'jp', f'{ea_str}{ea_ann}', refs, warn)
        return (n+1, 'jp', f'{CC[cc_idx]}, {ea_str}{ea_ann}', refs, warn)

    # CALL [cc,] mem — 0xE0+cc
    if 0xE0 <= op <= 0xEF:
        cc_idx = op & 0x0F
        if addr_val is not None:
            refs.append((addr_val, 'call'))
        if cc_idx == 8:
            return (n+1, 'call', f'{ea_str}{ea_ann}', refs, warn)
        return (n+1, 'call', f'{CC[cc_idx]}, {ea_str}{ea_ann}', refs, warn)

    # LD (mem), R8 — 0x40+R8
    if 0x40 <= op <= 0x47:
        return (n+1, 'ld', f'{mem_str}, {R8[op & 7]}{ann}', refs, warn)

    # LD (mem), R16 — 0x50+R16
    if 0x50 <= op <= 0x57:
        return (n+1, 'ldw', f'{mem_str}, {R16[op & 7]}{ann}', refs, warn)

    # LD (mem), R32 — 0x60+R32
    if 0x60 <= op <= 0x67:
        return (n+1, 'ld', f'{mem_str}, {R32[op & 7]}{ann}', refs, warn)

    # LDA R16, (mem) — 0x20+R16
    if 0x20 <= op <= 0x27:
        return (n+1, 'lda', f'{R16[op & 7]}, {ea_str}{ea_ann}', refs, warn)

    # LDA R32, (mem) — 0x30+R32
    if 0x30 <= op <= 0x37:
        return (n+1, 'lda', f'{R32[op & 7]}, {ea_str}{ea_ann}', refs, warn)

    # LD (mem), #imm8 — 0x00 imm8
    if op == 0x00:
        if not _safe(data, pos, n + 2): return None
        imm8 = data[pos + n + 1]
        return (n+2, 'ld', f'{mem_str}, 0x{imm8:02X}{ann}', refs, warn)

    # LDW (mem), #imm16 — 0x02 lo hi
    if op == 0x02:
        if not _safe(data, pos, n + 3): return None
        imm16 = u16(data, pos + n + 1)
        return (n+3, 'ldw', f'{mem_str}, 0x{imm16:04X}{ann}', refs, warn)

    # POP (mem) — 0x04
    if op == 0x04:
        return (n+1, 'pop', f'{mem_str}{ann}', refs, warn)

    # POPW (mem) — 0x06
    if op == 0x06:
        return (n+1, 'popw', f'{mem_str}{ann}', refs, warn)

    # LD (mem), (#16) — 0x14 lo hi
    if op == 0x14:
        if not _safe(data, pos, n + 3): return None
        src = u16(data, pos + n + 1)
        src_s, src_anm = fmt_mem(src)
        ann2 = f'  ; {src_anm}' if src_anm else ''
        return (n+3, 'ld', f'{mem_str}, {src_s}{ann2}', refs, warn)

    # LDW (mem), (#16) — 0x16 lo hi
    if op == 0x16:
        if not _safe(data, pos, n + 3): return None
        src = u16(data, pos + n + 1)
        src_s, src_anm = fmt_mem(src)
        ann2 = f'  ; {src_anm}' if src_anm else ''
        return (n+3, 'ldw', f'{mem_str}, {src_s}{ann2}', refs, warn)

    # Bit manipulation instructions
    if op == 0x28: return (n+1, 'andcf', f'A, {mem_str}{ann}', refs, warn)
    if op == 0x29: return (n+1, 'orcf',  f'A, {mem_str}{ann}', refs, warn)
    if op == 0x2A: return (n+1, 'xorcf', f'A, {mem_str}{ann}', refs, warn)
    if op == 0x2B: return (n+1, 'ldcf',  f'A, {mem_str}{ann}', refs, warn)
    if op == 0x2C: return (n+1, 'stcf',  f'A, {mem_str}{ann}', refs, warn)
    if 0x80 <= op <= 0x87: return (n+1, 'andcf', f'{op & 7}, {mem_str}{ann}', refs, warn)
    if 0x88 <= op <= 0x8F: return (n+1, 'orcf',  f'{op & 7}, {mem_str}{ann}', refs, warn)
    if 0x90 <= op <= 0x97: return (n+1, 'xorcf', f'{op & 7}, {mem_str}{ann}', refs, warn)
    if 0x98 <= op <= 0x9F: return (n+1, 'ldcf',  f'{op & 7}, {mem_str}{ann}', refs, warn)
    if 0xA0 <= op <= 0xA7: return (n+1, 'stcf',  f'{op & 7}, {mem_str}{ann}', refs, warn)
    if 0xA8 <= op <= 0xAF: return (n+1, 'tset',  f'{op & 7}, {mem_str}{ann}', refs, warn)
    if 0xB0 <= op <= 0xB7: return (n+1, 'res',   f'{op & 7}, {mem_str}{ann}', refs, warn)
    if 0xB8 <= op <= 0xBF: return (n+1, 'set',   f'{op & 7}, {mem_str}{ann}', refs, warn)
    if 0xC0 <= op <= 0xC7: return (n+1, 'chg',   f'{op & 7}, {mem_str}{ann}', refs, warn)
    if 0xC8 <= op <= 0xCF: return (n+1, 'bit',   f'{op & 7}, {mem_str}{ann}', refs, warn)

    return None

# ============================================================
# Main decode dispatcher
# ============================================================

def decode_one(data, pos, cur_addr, base):
    """Decode one instruction at data[pos] (cur_addr = ROM address of this byte).

    Returns (length, mnem, ops, refs, warn) or None on complete failure.
      length : byte count of this instruction (always >= 1)
      mnem   : mnemonic string (lowercase, e.g. 'ld', 'call', 'ldc')
      ops    : operands string (empty string if none)
      refs   : list of (target_addr, 'call'|'jump'|'data') for Pass 1 label collection
      warn   : warning string if broken opcode detected, else None

    Dispatch order (first match wins):
      1. decode_fixed   — exact single-byte opcodes and short patterns (NOP, RET, EI, SWI…)
      2. decode_xx      — 0x20..0x7F range: LD imm8/16/32, PUSH/POP, JR/JRL
      3. >= 0x80 with zz==3 → decode_B0_mem (stores, RET cc, indirect JP/CALL, LDAR)
      4. >= 0x80 with mem>=23 → decode_zz_r (register ALU, LINK, UNLK, LDC, shifts)
      5. >= 0x80 with mem<=21 → decode_zz_mem (indirect/abs loads/stores, LDIW, LDIRW)
      6. Fallback: emit raw 'db 0xXX' with '?? unknown opcode' warning
    """
    if pos >= len(data):
        return None

    b = data[pos]

    # 1. Try fixed opcodes first (catches NOP, RET, RETI, EI, DI, JP/CALL abs, SWI…)
    r = decode_fixed(data, pos, cur_addr, base)
    if r: return r

    # 2. 0x20..0x7F — LD imm, PUSH/POP R16/R32, JR/JRL, LD R32 imm32
    if b < 0x80:
        r = decode_xx(data, pos, cur_addr, base)
        if r: return r

    # 3..5. 0x80..0xFF — decode based on zz (bits[5:4]) and mem (_getmem)
    if b >= 0x80:
        zz  = (b & 0x30) >> 4
        mem = _getmem(b)

        if zz == 3:
            # B0_mem group: absolute stores (LD (abs),R), RET cc, indirect JP/CALL, LDAR
            r = decode_B0_mem(data, pos, cur_addr, base)
            if r: return r
        else:
            if mem >= 23:
                # C8+zz+r: ALU on register, LINK/UNLK, LDC, shifts, bit ops.
                # Also the C7 / D7 / E7 extended-register escapes.
                # (D0..D5 have mem<23 and route to decode_zz_mem, not here.)
                r = decode_zz_r(data, pos, cur_addr, base)
                if r: return r
            elif mem <= 21:
                # Indirect addressing: (r32), (r32+d8), (abs8/16/24), post-inc/pre-dec,
                # in byte (C0..C5, 80..8F), word (D0..D5, 90..9F) and long (E0..E5, A0..AF).
                r = decode_zz_mem(data, pos, cur_addr, base)
                if r: return r

    # Fallback: unrecognized byte → emit raw db directive
    if b in _UNDEF_FIRST_MEASURED:
        return (1, 'db', f'0x{b:02X}', [], UNDEF_MEASURED)
    if b in _UNDEF_FIRST_BLANK:
        return (1, 'db', f'0x{b:02X}', [], UNDEF_BLANK)
    return (1, 'db', f'0x{b:02X}', [], '?? unknown opcode')

# ============================================================
# ROM header parser
# ============================================================

def parse_header(data):
    """Parse NGPC ROM header. Returns dict or None."""
    if len(data) < HEADER_SIZE:
        return None
    copyright_s = data[0:28]
    if (copyright_s != b"COPYRIGHT BY SNK CORPORATION" and
        copyright_s != b" LICENSED BY SNK CORPORATION"):
        return None
    licensed = (copyright_s[0:1] == b' ')
    entry    = u32(data, 0x1C) if len(data) >= 0x20 else ROM_BASE + HEADER_SIZE
    sw_id    = u16(data, 0x20) if len(data) >= 0x22 else 0
    # 0x22 = sub-code / version ; 0x23 = compatible system (0x10 = color)
    color    = (data[0x23] == 0x10) if len(data) >= 0x24 else False
    title    = data[0x24:0x30].rstrip(b' \x00').decode('ascii', errors='replace')
    return {
        'licensed': licensed,
        'entry':    entry,
        'sw_id':    sw_id,
        'color':    color,
        'title':    title,
        'base':     ROM_BASE,
    }

# ============================================================
# Label manager
# ============================================================

class LabelMap:
    def __init__(self):
        self._labels = {}   # addr -> name
        self._calls  = set()
        self._jumps  = set()
        self._xrefs  = {}   # addr -> set of the addresses that call / jump there

    def add_ref(self, addr, kind, src=None):
        if src is not None and kind in ('call', 'jump'):
            self._xrefs.setdefault(addr, set()).add(src)
        if kind == 'call':
            self._calls.add(addr)
        elif kind == 'jump':
            self._jumps.add(addr)
        hw = annotate_addr(addr)
        if hw and addr not in self._labels:
            self._labels[addr] = hw

    def add_entry(self, addr):
        self._labels.setdefault(addr, 'entry_point')

    def add_symbol(self, addr, name):
        """A name from the linker map: always wins over sub_/loc_ names."""
        self._labels[addr] = name

    def finalize(self):
        """Generate labels for all referenced addresses."""
        for addr in self._calls:
            if addr not in self._labels:
                self._labels[addr] = f'sub_{addr:06X}'
        for addr in self._jumps:
            if addr not in self._labels:
                self._labels[addr] = f'loc_{addr:06X}'

    def get(self, addr):
        return self._labels.get(addr)

    def line(self, addr, shown=4):
        """The label line for addr (None if it has no label), with who calls or
        jumps there: `sub_200400:  ; 3 refs: 0x200100, 0x2001F0, 0x200388`."""
        lbl = self._labels.get(addr)
        if not lbl:
            return None
        refs = sorted(self._xrefs.get(addr, ()))
        if not refs:
            return f'{lbl}:'
        more = f' (+{len(refs) - shown})' if len(refs) > shown else ''
        return (f'{lbl}:  ; {len(refs)} ref{"s" if len(refs) > 1 else ""}: '
                + ', '.join(f'0x{r:06X}' for r in refs[:shown]) + more)

    def all_sorted(self):
        return sorted(self._labels.items())

# ============================================================
# Pattern recognition (prologue/epilogue)
# ============================================================

def detect_pattern(data, pos):
    """Return a comment string if a known structural pattern is detected at pos.

    Detected patterns:
      ED 0C d16  → LINK XIY, N  — t900cc.py/CC900 function prologue
                   annotated !SUSPECT if N > 0: a positive frame raises XSP back
                   over the saved register (not a silicon bug, HW 2026-12-15)
      ED 0D      → UNLK XIY     — function epilogue
    Returns None if no pattern matched.
    """
    if pos + 4 <= len(data):
        # LINK XIY, N (ED = E8+5 = XIY prefix, 0C = LINK sub-op, d16 = displacement)
        if data[pos] == 0xED and data[pos+1] == 0x0C:
            n = s16(data, pos+2)
            broken = ' !SUSPECT positive frame' if check_broken_link(n) else ''
            return f'; --- function prologue (link XIY, {n}){broken} ---'
        # UNLK XIY (ED = XIY prefix, 0D = UNLK sub-op)
        if data[pos] == 0xED and data[pos+1] == 0x0D:
            return '; --- function epilogue (unlk XIY) ---'
    return None

# ============================================================
# Linear sweep disassembler
# ============================================================

def disassemble(data, base, start=None, end=None, init_labels=None):
    """Two-pass linear sweep disassembler.

    Args:
      data        : raw ROM bytes (no header offset adjustment needed)
      base        : ROM base address (default 0x200000 for NGPC cartridges)
      start/end   : address range to disassemble (default = entire ROM)
      init_labels : pre-populated LabelMap (e.g. with entry_point from header)

    Pass 1 — label collection:
      Decode each instruction and record CALL/JP target addresses in LabelMap.
      Unknown bytes advance by 1 byte. Labels are finalized (sub_XXXXXX / loc_XXXXXX)
      after the full pass.

    Pass 2 — emit:
      Re-decode every instruction. For each:
        • emit label line if this address is a known target
        • emit detect_pattern() comment for prologue/epilogue markers
        • emit: ADDR: hex_bytes    mnem operands    ; comment
          comment = silicon warning (if broken opcode) OR cross-ref label (if CALL/JP)
          OR HW register annotation embedded in operand string

    Returns list of strings (one line per instruction + label lines).
    """
    if start is None: start = base
    if end   is None: end   = base + len(data)

    labels = init_labels if init_labels is not None else LabelMap()

    # --- Pass 1: collect labels ---
    pos = start - base
    while pos < len(data) and (base + pos) < end:
        cur_addr = base + pos
        r = decode_one(data, pos, cur_addr, base)
        if r is None:
            pos += 1
            continue
        length, mnem, ops, refs, warn = r
        for (ref_addr, kind) in refs:
            labels.add_ref(ref_addr, kind, cur_addr)
        pos += length if length > 0 else 1

    labels.finalize()

    # --- Pass 2: emit ---
    lines = []
    pos = start - base

    while pos < len(data) and (base + pos) < end:
        cur_addr = base + pos

        # Emit label if this address is a target
        lbl = labels.line(cur_addr)
        if lbl:
            lines.append(f'\n{lbl}')

        # Pattern detection comment
        pat = detect_pattern(data, pos)
        if pat:
            lines.append(f'  {pat}')

        r = decode_one(data, pos, cur_addr, base)
        if r is None:
            b = data[pos]
            lines.append(f'0x{cur_addr:06X}: {b:02X}              db    0x{b:02X}  ; ?? undecodable')
            pos += 1
            continue

        length, mnem, ops, refs, warn = r

        # Format hex bytes
        end_byte = min(pos + length, len(data))
        hex_bytes = ' '.join(f'{data[i]:02X}' for i in range(pos, end_byte))

        # Build instruction text
        if ops:
            instr = f'{mnem:<8} {ops}'
        else:
            instr = mnem

        # Warning or cross-reference comment
        if warn:
            comment = f'  ; {warn}'
        else:
            comment = ''
            for (ref_addr, kind) in refs:
                lbl = labels.get(ref_addr)
                if lbl and f'; {lbl}' not in instr:   # map name already shown
                    comment = f'  ; -> {lbl}'
                    break

        # Format: ADDR: hex   mnem ops  ; comment
        hex_col = f'{hex_bytes:<16}'
        lines.append(f'0x{cur_addr:06X}: {hex_col}  {instr}{comment}')

        pos += length if length > 0 else 1

    return lines


# ============================================================
# Linker map (--map): symbols and section ranges
# ============================================================

_T9_SYM  = re.compile(r'^\s+(\S+)\s+0x([0-9A-Fa-f]+)\s*$')
_T9_SEC  = re.compile(r'^\s+(\S+)\s+ROM\s+0x([0-9A-Fa-f]+)\s+(\d+) bytes')
_TU_SEC  = re.compile(r'^\s+(rom|ram)\s+(\S+)\s+(CODE|ROMDATA|DATA)\s+([0-9A-Fa-f]+)\s+([0-9A-Fa-f]+)\s')
_TU_SYM1 = re.compile(r'^\s+(\S+)\s+([0-9A-Fa-f]+)\s+(\S+)')
_TU_SYM2 = re.compile(r'^\s+([0-9A-Fa-f]+)\s+(\S+)')


def load_map(path):
    """Read a t900ld.py or tulink (Toshiba) map.

    Returns {'symbols': {addr: name}, 'code': [(start, end)], 'data': [(start, end)]}
    with end exclusive. Only ROM sections go into 'code' / 'data'. When several
    names share an address the first public one is kept (linker-generated
    `__Bss_START`-style names never win over a C symbol).
    """
    with open(path, 'r', encoding='utf-8', errors='replace') as f:
        lines = f.read().splitlines()
    symbols, code, data = {}, [], []

    def add_sym(addr, name):
        if addr not in symbols or (symbols[addr].startswith('__') and not name.startswith('__')):
            symbols[addr] = name

    if lines and lines[0].startswith('# t900ld.py map file'):
        part = None
        for ln in lines:
            if ln.startswith('==='):
                part = ln.strip('= ').lower()
                continue
            if part == 'public symbols':
                m = _T9_SYM.match(ln)
                if m:
                    add_sym(int(m.group(2), 16), m.group(1))
            elif part == 'placed sections':
                m = _T9_SEC.match(ln)
                if m and int(m.group(3)):
                    start = int(m.group(2), 16)
                    if start < 0x200000:
                        continue                      # f_area: RAM
                    rng = (start, start + int(m.group(3)))
                    (code if 'code' in m.group(1).lower() else data).append(rng)
    else:                                             # tulink
        in_syms, pending = False, None
        for ln in lines:
            m = _TU_SEC.match(ln)
            if m and not in_syms:
                start, size = int(m.group(4), 16), int(m.group(5), 16)
                if m.group(1) == 'rom' and size:
                    (code if m.group(3) == 'CODE' else data).append((start, start + size))
                continue
            if ln.strip().startswith('Symbol table for'):
                in_syms = True
                continue
            if not in_syms:
                continue
            st = ln.strip()
            if not st or st.startswith(('Symbol', '---', 'Input module')):
                pending = None
                continue
            if pending:
                m = _TU_SYM2.match(ln)
                if m:
                    add_sym(int(m.group(1), 16), pending)
                pending = None
                continue
            m = _TU_SYM1.match(ln)
            if m and re.fullmatch(r'[0-9A-Fa-f]+', m.group(2)):
                add_sym(int(m.group(2), 16), m.group(1))
            elif re.fullmatch(r'[A-Za-z_.$][\w.$]*', st):
                pending = st                          # long name: address on next line
    code.sort()
    data.sort()
    return {'symbols': symbols, 'code': code, 'data': data}


# ============================================================
# Flow mode: follow the code from its entry points
# ============================================================

VECTOR_LO, VECTOR_HI = 0x6FB8, 0x6FFF   # interrupt vectors the game writes in RAM
_RE_HEX = re.compile(r'0x([0-9A-Fa-f]+)')


def _cond_part(ops):
    """Operands without the trailing `; comment`."""
    return ops.split(';')[0].strip()


def ends_flow(mnem, ops):
    """True when execution never falls through to the next instruction."""
    o = _cond_part(ops)
    if mnem in ('reti', 'retd'):
        return True
    if mnem == 'ret':
        return o == ''                       # `ret cc` falls through
    if mnem in ('jp', 'jr', 'jrl'):
        return ',' not in o                  # no condition = always taken
    return False


def _store_target(ops):
    """Absolute address written by `ld (addr), R32`, or None."""
    m = re.search(r'= 0x([0-9A-Fa-f]+)', ops)
    if m:
        return int(m.group(1), 16)
    m = re.match(r'\(0x([0-9A-Fa-f]+)\)', ops)
    return int(m.group(1), 16) if m else None


class _Tracer:
    """Recursive descent over a ROM image (see trace_code)."""

    def __init__(self, data, base, lo, hi):
        self.data, self.base, self.lo, self.hi = data, base, lo, hi
        self.insns, self.owner = {}, {}       # addr -> decode ; byte -> insn start
        self.vectors, self.tables = {}, {}
        self.speculative = set()              # seeds accepted by the pointer scan
        self.stored = []                      # ROM addresses the code writes to memory
        self.from_stored = set()              # speculative seeds that came from `stored`
        self.ptr_src = {}                     # pointer-scan seed -> addresses of its bytes
        self.banned = set()                   # pointer-scan seeds refused by split_seeds

    # -- helpers -----------------------------------------------------------
    def _reject(self, why, at=None):
        """Strict-mode rejection: remembered for diagnosis, returns None."""
        self.last_reject = (why, at)
        return None

    def _decode(self, a):
        p = a - self.base
        if p < 0 or p >= len(self.data):
            return None
        return decode_one(self.data, p, a, self.base)

    def looks_like_code(self, t, owner):
        if not (self.lo <= t < self.hi) or (t in owner and owner[t] != t):
            return False
        r = self._decode(t)
        return r is not None and r[1] != 'db'

    def read_table(self, tab, owner, tables, work, stride=4):
        """Entries of a table of 32-bit pointers, one every `stride` bytes (4, or
        8/16 for `pointer + data` records indexed with `sll 3` / `sll 4`): stop
        at the first entry that is not a ROM address holding a decodable
        instruction, or at 128 entries."""
        if tab in tables or tab in self.tables:
            return
        entries = []
        for k in range(128):
            p = tab - self.base + stride * k
            if p < 0 or p + 4 > len(self.data) or (tab + stride * k) in owner:
                break
            t = int.from_bytes(self.data[p:p + 4], 'little')
            if not self.looks_like_code(t, owner) or tab <= t < tab + stride * (k + 1):
                break
            entries.append(t)
        if entries:
            tables[tab] = entries
            # The pointers themselves are data: no trace may decode across them.
            for k in range(len(entries)):
                for i in range(4):
                    owner.setdefault(tab + stride * k + i, -1)
            work.extend(entries)

    # -- core --------------------------------------------------------------
    def run(self, seeds, strict=False):
        """Follow the code from `seeds`. Normal mode writes into the tracer.
        Strict mode (pointer-scan candidates) works in an overlay and returns
        it only if every path stays clean: no undecodable byte, no `!` warning,
        no overlap with an instruction, at least one return/jump reached.
        Returns the overlay dict, or None when strict mode rejects the seed."""
        lo, hi = self.lo, self.hi
        insns = ChainMap({}, self.insns) if strict else self.insns
        owner = ChainMap({}, self.owner) if strict else self.owner
        vectors = {} if strict else self.vectors
        tables = {} if strict else self.tables
        stored = [] if strict else self.stored
        work = [a for a in seeds if lo <= a < hi]
        ended = False
        budget = 4000 if strict else None
        if strict and seeds:
            p0 = seeds[0] - self.base
            if not (0 <= p0 < len(self.data)) or self.data[p0] in (0x00, 0xFF):
                return self._reject('fill-start')
        while work:
            a = work.pop()
            regs, from_table, based = {}, {}, {}
            stride = 4                 # entry size from the last `sll k, index`
            scaled = False             # an `sll 2|3|4` was seen in this block
            fill, last = 0, None
            while lo <= a < hi:
                if a in insns:
                    ended = True
                    break
                if a in owner:                       # middle of an instruction
                    if strict:
                        return self._reject('overlap', a)
                    break
                r = self._decode(a)
                if r is None or r[1] == 'db':
                    if strict:
                        return self._reject('undecodable', a)
                    break
                length, mnem, ops, refs, warn = r
                if strict and warn and not warn.startswith('!SUSPECT'):
                    return self._reject('warning', a)
                # Fill: the same one-byte instruction three times in a row
                # (`nop` = 00, `swi 7` = FF, ...) is padding, not code.
                byte = self.data[a - self.base] if length == 1 else None
                fill = fill + 1 if byte is not None and byte == last else 0
                last = byte
                if strict and fill >= 2:
                    return self._reject('fill', a)
                if any((a + i) in owner for i in range(1, length)):
                    if strict:
                        return self._reject('overlap', a)
                    break
                insns[a] = r
                for i in range(length):
                    owner[a + i] = a
                if budget is not None:
                    budget -= 1
                    if budget < 0:
                        return self._reject('budget', a)
                for (t, kind) in refs:
                    if kind in ('call', 'jump'):
                        if lo <= t < hi:
                            work.append(t)
                        elif strict and kind == 'jump' and t < 0xFF0000:
                            return self._reject('jump-out', a)
                o = _cond_part(ops)
                parts = [x.strip() for x in o.split(',')]
                if mnem == 'sll' and len(parts) == 2 and parts[0] in ('2', '3', '4'):
                    stride = 1 << int(parts[0])
                    scaled = True
                # `add XWA, TABLE` on a scaled index, or `add XIY, XWA` with XIY =
                # TABLE: the register now points into a table (read by `ld R,(XWA)`).
                if mnem == 'add' and len(parts) == 2 and parts[0] in R32 and scaled:
                    m = _RE_HEX.match(parts[1])
                    if m and parts[0] not in regs and lo <= int(m.group(1), 16) < hi:
                        based[parts[0]] = (int(m.group(1), 16), stride)
                    elif parts[1] in R32 and parts[0] in regs and lo <= regs[parts[0]] < hi:
                        based[parts[0]] = (regs[parts[0]], stride)
                    regs.pop(parts[0], None)
                if mnem in ('ld', 'lda') and len(parts) == 2 and parts[0] in R32:
                    m = _RE_HEX.match(parts[1])
                    ix = re.match(r'\((X\w+)\+\w+\)$', parts[1])
                    via = re.match(r'\((X\w+)\)$', parts[1])
                    from_table.pop(parts[0], None)
                    if m and not parts[1].startswith('('):
                        regs[parts[0]] = int(m.group(1), 16)
                        based.pop(parts[0], None)
                    elif via and via.group(1) in based:
                        from_table[parts[0]] = based[via.group(1)]
                        regs.pop(parts[0], None)
                    elif ix and ix.group(1) in regs:
                        # `ld XWA, (XHL+WA)` with XHL = table address.
                        from_table[parts[0]] = (regs[ix.group(1)], stride)
                        regs.pop(parts[0], None)
                    else:
                        regs.pop(parts[0], None)
                elif mnem == 'ld' and len(parts) == 2 and parts[1] in regs and parts[0].startswith('('):
                    dst = _store_target(ops)
                    tgt = regs[parts[1]]
                    if dst is not None and VECTOR_LO <= dst <= VECTOR_HI and lo <= tgt < hi:
                        vectors.setdefault(tgt, dst)
                        work.append(tgt)
                    elif lo <= tgt < hi:
                        # A code address kept in memory (`lda XWA, next ;
                        # ld (XIX+10), XWA ; ret`: a coroutine resumes there).
                        # Tried later, strictly, like a pointer from data.
                        stored.append(tgt)
                # SNK-style vector install: `lda XIX, ROM_TABLE ; lda XIY, 0x6FB8`
                # then a copy loop: the ROM table holds interrupt handlers.
                if mnem in ('ld', 'lda') and len(regs) >= 2:
                    vals = list(regs.values())
                    if any(VECTOR_LO <= v <= VECTOR_HI for v in vals):
                        for v in vals:
                            if lo <= v < hi:
                                self.read_table(v, owner, tables, work)
                                for t in tables.get(v, ()):
                                    vectors.setdefault(t, VECTOR_LO)
                if mnem in ('call', 'jp'):
                    reg = parts[-1]
                    if reg in regs and lo <= regs[reg] < hi:
                        work.append(regs[reg])
                    elif reg in from_table:
                        tab, step = from_table[reg]
                        self.read_table(tab, owner, tables, work, step)
                if ends_flow(mnem, ops):
                    ended = True
                    break
                a += length
        if strict:
            if not ended:
                return self._reject('no-end')
            return {'insns': insns.maps[0], 'owner': owner.maps[0],
                    'vectors': vectors, 'tables': tables, 'stored': stored}
        return {}

    def merge(self, ov):
        self.insns.update(ov['insns'])
        self.owner.update(ov['owner'])
        self.vectors.update(ov['vectors'])
        self.tables.update(ov['tables'])
        self.stored.extend(ov.get('stored', ()))

    def try_stored(self):
        """Strict trial of the code addresses the code itself wrote to memory."""
        grew = False
        while self.stored:
            v = self.stored.pop()
            if v in self.owner or v in self.insns:
                continue
            ov = self.run([v], strict=True)
            if ov is not None:
                self.merge(ov)
                self.speculative.add(v)
                self.from_stored.add(v)
                grew = True
        return grew

    # No function starts with these, but data read as code often does. Judged on
    # 3 linker maps: never the first instruction of a real entry point. Only the
    # first instruction: hand-written games (Metal Slug) use them inside code.
    _SYSTEM = {'halt', 'incf', 'decf', 'ldf', 'rcf', 'scf'}
    _SYSTEM_OPS = {('pop', 'SR'), ('pop', 'F'), ('push', 'F'), ('ex', "F,F'")}

    def _system_run(self, v):
        """True if the instruction at `v` is one of those above."""
        r = decode_one(self.data, v - self.base, v, self.base)
        if r is None or r[0] <= 0:
            return False
        return r[1] in self._SYSTEM or (r[1], r[2].split(';')[0].strip()) in self._SYSTEM_OPS

    def split_seeds(self):
        """Pointer-scan seeds whose every pointer turned out to be code bytes.

        A scanned "pointer" can be 4 bytes of code not reached yet (`21 24 20 00`
        = `ld A, 0x24 ; ld W, 0x00` reads as 0x202421). Once that code is decoded,
        an instruction boundary falls inside the 4 bytes. A seed none of whose
        pointers is still uncovered data or lies inside one instruction's operand
        has lost its evidence."""
        own, bad = self.owner, set()
        for v in self.speculative - self.from_stored:
            srcs = self.ptr_src.get(v)
            if not srcs:
                continue
            for a in srcs:
                o = [own.get(a + k) for k in range(4)]
                if all(x is None for x in o) or (o[0] is not None and o[0] != a
                                                 and len(set(o)) == 1):
                    break
            else:
                bad.add(v)
        return bad

    def scan_pointers(self, rounds=8):
        """Pointer scan: every 24-bit ROM address stored as 4 little-endian bytes
        (high byte 0) in bytes that are not code is a candidate entry point; it
        is kept only if a strict trial trace from it is clean. Repeats until no
        new code appears (new code brings new tables and pointers)."""
        data, base, lo, hi = self.data, self.base, self.lo, self.hi
        tried = set(self.banned)
        for _ in range(rounds):
            self.try_stored()
            cands = []
            for i in range(len(data) - 3):
                if data[i + 3] != 0 or not (0x20 <= data[i + 2] <= 0x3F):
                    continue
                if (base + i) in self.owner:
                    continue
                v = data[i] | (data[i + 1] << 8) | (data[i + 2] << 16)
                if lo <= v < hi:
                    self.ptr_src.setdefault(v, set()).add(base + i)
                if lo <= v < hi and v not in tried and v not in self.insns:
                    tried.add(v)
                    cands.append(v)
            grew = False
            for v in cands:
                if v in self.owner:
                    continue
                # A pointer to data whose first byte is 0E / 07 reads as a lone
                # `ret` / `reti`: a clean one-instruction "function". Measured
                # against linker maps and emulator coverage, such roots are
                # nearly all data (largest game measured: 58 false, 1 real), so refuse them.
                r = decode_one(data, v - base, v, base)
                if r is not None and r[1] in ('ret', 'reti', 'retd'):
                    continue
                if self._system_run(v):
                    continue
                ov = self.run([v], strict=True)
                if ov is not None:
                    self.merge(ov)
                    self.speculative.add(v)
                    grew = True
            if not grew:
                break


def trace_code(data, base, seeds, lo, hi, scan_pointers=False):
    """Recursive descent from `seeds`.

    Returns (insns, vectors, tables[, speculative]):
      insns   = {addr: decode_one tuple} for every reached instruction,
      vectors = {handler_addr: vector_addr} (`ld XRR, imm32` stored in
                0x6FB8..0x6FFF, or a ROM table copied there),
      tables  = {table_addr: [entry, ...]} jump tables followed
                (`lda XHL, TABLE ; ld XHL, (XHL+WA) ; call XHL`).
    A path stops at a byte that does not decode (`db`): in reached code that
    means it ran into data. With scan_pointers, ROM addresses found in data are
    tried as extra entry points (kept only when their trial trace is clean);
    the 4th value returned is the set of those accepted.
    """
    tr = _Tracer(data, base, lo, hi)
    tr.run(seeds)
    tr.try_stored()
    if scan_pointers:
        tr.scan_pointers()
        # A seed whose pointer bytes became code is withdrawn: trace again
        # without it (its trial code may have hidden the real code there).
        banned = set()
        for _ in range(3):
            bad = tr.split_seeds()
            if not bad:
                break
            banned |= bad
            tr = _Tracer(data, base, lo, hi)
            tr.banned = set(banned)
            tr.run(seeds)
            tr.try_stored()
            tr.scan_pointers()
        return tr.insns, tr.vectors, tr.tables, tr.speculative
    return tr.insns, tr.vectors, tr.tables


def _data_lines(data, base, a, b, labels, full):
    """`db` lines for data bytes [a, b), split at labels; ASCII runs as strings."""
    out = []
    cuts = sorted({a, b} | {x for x, _ in labels.all_sorted() if a < x < b})
    for s0, s1 in zip(cuts, cuts[1:]):
        lbl = labels.line(s0)
        if lbl:
            out.append(f'\n{lbl}')
        chunk = data[s0 - base:s1 - base]
        if not full and len(chunk) > 256:
            out += _db_rows(chunk[:16], s0)
            out.append(f'          ; ... 0x{len(chunk) - 16:X} more bytes of data, '
                       f'up to 0x{s1 - 1:06X} (--full-data to list them)')
            continue
        out += _db_rows(chunk, s0)
    return out


def _db_rows(chunk, addr):
    # `"` and `\\` never go in a string: asm900 reads `\\` as an escape.
    out, i = [], 0
    while i < len(chunk):
        j = i
        while j < len(chunk) and 0x20 <= chunk[j] < 0x7F and chunk[j] not in (0x22, 0x5C):
            j += 1
        j = min(j, i + 64)                           # asm900 refuses very long strings
        if j - i >= 6:                               # a readable string
            text = chunk[i:j].decode('ascii')
            tail = ', 0x00' if j < len(chunk) and chunk[j] == 0 else ''
            n = j - i + (1 if tail else 0)
            out.append(f'0x{addr + i:06X}: {"":16}  db       "{text}"{tail}')
            i += n
            continue
        row = chunk[i:i + 16]
        # stop the row before a string starts, so the string stays whole
        for k in range(1, len(row)):
            if all(0x20 <= c < 0x7F and c not in (0x22, 0x5C) for c in row[k:k + 6]) \
                    and len(row[k:k + 6]) == 6:
                row = row[:k]
                break
        out.append(f'0x{addr + i:06X}: {"":16}  db       ' + ', '.join(f'0x{c:02X}' for c in row))
        i += len(row)
    return out


def flow_analysis(data, base, start, end, seeds, labels, scan=True):
    """Trace the code and name what was found in `labels` (int_, tbl_, ptr_,
    sub_, loc_). Returns (insns, vectors, tables, found)."""
    r = trace_code(data, base, seeds, start, end, scan_pointers=scan)
    insns, vectors, tables = r[:3]
    found = r[3] if scan else set()
    for a in found:
        if labels.get(a) is None:
            labels.add_symbol(a, f'ptr_{a:06X}')
    for a, (length, mnem, ops, refs, warn) in insns.items():
        for (t, kind) in refs:
            labels.add_ref(t, kind, a)
    for tgt, vec in vectors.items():
        if labels.get(tgt) is None:
            labels.add_symbol(tgt, f'int_{tgt:06X}')
    for tab, entries in tables.items():
        if labels.get(tab) is None:
            labels.add_symbol(tab, f'tbl_{tab:06X}')
        for t in entries:
            labels.add_ref(t, 'call', tab)
    labels.finalize()
    return insns, vectors, tables, found


def data_pointers(data, base, insns, tables):
    """4-byte slots of data that hold a code pointer: {slot_addr: target}, the
    entries of the jump tables followed (stride 4, 8 or 16). Addresses the
    pointer scan found are left out: most of their copies may be other data
    (Dark Arms: 42 of 2 425 targets ran in a 6 000-frame capture), and a false
    `dl label` would change that data once code moves."""
    covered = set()
    for a, x in insns.items():
        covered.update(range(a, a + x[0]))
    slots = {}
    for tab, entries in tables.items():
        for stride in (4, 8, 16):
            at = [tab + stride * k for k in range(len(entries))]
            if all(int.from_bytes(data[x - base:x - base + 4], 'little') == t
                   for x, t in zip(at, entries)):
                slots.update(zip(at, entries))
                break
    return {a: t for a, t in slots.items()
            if not covered.intersection(range(a, a + 4))}


_RE_IMM_LOAD = re.compile(r'^(XDE|XHL|BC|XBC), (0x[0-9A-F]+|\d+)$')


def ram_images(data, base, insns, lo=0x4000, hi=0x6FB8):
    """Code images the program copies from ROM to work RAM before running them
    (flash routines): `ld XDE, dst ; ld XHL, src ; ld BC, n ; ldir`. Returns
    [(copy_addr, src, dst, size)], with dst in [lo, hi): video RAM is graphics
    and 0x6FB8.. is the vector table. Only a copy the code then calls or jumps
    into is code: most copies to RAM are data (save data, tables)."""
    starts = sorted(insns)
    targets = {t for x in insns.values() for t, kind in x[3] if t < 0x10000}
    out, seen = [], set()
    for k, a in enumerate(starts):
        mnem = insns[a][1]
        if mnem not in ('ldir', 'ldirw') or '(XDE+),(XHL+)' not in insns[a][2]:
            continue
        val = {}
        for b in starts[max(0, k - 6):k]:
            if insns[b][1] in ('ld', 'lda'):
                m = _RE_IMM_LOAD.match(insns[b][2].split(';')[0].strip())
                if m:
                    val[m.group(1).lstrip('X') if m.group(1) == 'XBC' else m.group(1)] = int(m.group(2), 0)
        src, dst, n = val.get('XHL'), val.get('XDE'), val.get('BC')
        if src is None or dst is None or not n:
            continue
        size = n * (2 if mnem == 'ldirw' else 1)
        if (lo <= dst and dst + size <= hi and base <= src
                and src + size <= base + len(data) and (src, dst, size) not in seen
                and any(dst <= t < dst + size for t in targets)):
            seen.add((src, dst, size))
            out.append((a, src, dst, size))
    return out


def ram_image_lines(data, base, images):
    """Each RAM code image decoded at the address it runs from (linear sweep
    over its bytes; its ROM bytes stay data in the main listing)."""
    lines = []
    for copy, src, dst, size in images:
        lines += ['', f'; ---- code copied to RAM by 0x{copy:06X}: 0x{size:X} bytes from ROM '
                      f'0x{src:06X} (ramimg_{src:06X}), run at 0x{dst:04X} ----']
        off = 0
        while off < size:
            pos = src - base + off
            r = decode_one(data, pos, dst + off, base)
            n = r[0] if r is not None and r[0] > 0 and off + r[0] <= size else 0
            if not n:
                lines.append(f'0x{dst + off:06X}: {data[pos]:02X}                db       0x{data[pos]:02X}')
                off += 1
                continue
            length, mnem, ops, refs, warn = r
            hex_bytes = ' '.join(f'{data[pos + i]:02X}' for i in range(length))
            instr = f'{mnem:<8} {ops}' if ops else mnem
            lines.append(f'0x{dst + off:06X}: {hex_bytes:<16}  {instr}'
                         + (f'  ; {warn}' if warn else ''))
            off += length
    return lines


_RE_LINE = re.compile(r'^0x[0-9A-F]{6}: [0-9A-F ]+?\s{2,}(\w+)\s*(.*)$')


def name_bios_calls(lines):
    """Listing post-pass: `swi 1` after `ld RW3, n` in the same block gets the
    name of BIOS function n (`; BIOS call: BIOS_FLASHERS (RW3 = 8)`)."""
    rw3, out = None, []
    for line in lines:
        m = _RE_LINE.match(line)
        if not m:
            if line.strip() and not line.lstrip().startswith(';'):
                rw3 = None                     # a label: another path can enter here
            out.append(line)
            continue
        mnem, ops = m.group(1), m.group(2).split(';')[0].strip()
        if mnem in ('ld', 'ldw') and ops.startswith('RW3, '):
            try:
                rw3 = int(ops[5:].split(':')[0], 0)
            except ValueError:
                rw3 = None
        elif mnem == 'swi' and ops == '1' and rw3 in BIOS_FUNCS:
            line = line.replace('; BIOS call (function number in RW3)',
                                f'; BIOS call: {BIOS_FUNCS[rw3]} (RW3 = {rw3})')
        elif mnem in ('ret', 'reti', 'retd', 'jp', 'jr', 'jrl', 'call', 'calr', 'swi'):
            rw3 = None
        out.append(line)
    return out


def disassemble_flow(data, base, start, end, seeds, labels, full_data=False, scan=True):
    """Flow-mode listing: reached code as instructions, the rest as data."""
    insns, vectors, tables, found = flow_analysis(data, base, start, end, seeds, labels, scan)
    lines = [f'; flow mode: {len(insns)} instructions reached from {len(seeds)} seed(s),'
             f' {len(vectors)} interrupt vector(s) and {len(tables)} jump table(s)'
             f' ({sum(map(len, tables.values()))} entries); everything else is data',
             f'; pointer scan: {len(found)} entry point(s) found as ROM addresses in data'
             f' (labels ptr_XXXXXX)' if scan else '; pointer scan: off (--no-scan)']
    for tgt, vec in sorted(vectors.items()):
        name = annotate_addr(vec)
        where = f'{name} (0x{vec:04X})' if name else f'0x{vec:04X}'
        lines.append(f';   vector {where} -> 0x{tgt:06X}')
    images = ram_images(data, base, insns)
    for copy, src, dst, size in images:
        if labels.get(src) is None:
            labels.add_symbol(src, f'ramimg_{src:06X}')
    if images:
        lines.append(f'; {len(images)} code image(s) copied to RAM: decoded at their run address'
                     f' at the end of the listing')
    a = start
    while a < end and a - base < len(data):
        if a in insns:
            lines += _insn_lines(data, base, a, insns[a], labels)
            a += insns[a][0]
            continue
        b = a + 1
        while b < end and b - base < len(data) and b not in insns:
            b += 1
        lines += _data_lines(data, base, a, b, labels, full_data)
        a = b
    return lines + ram_image_lines(data, base, images)


def _insn_lines(data, base, cur_addr, r, labels):
    """Label line(s) + one formatted instruction (same layout as linear mode)."""
    out = []
    pos = cur_addr - base
    lbl = labels.line(cur_addr)
    if lbl:
        out.append(f'\n{lbl}')
    pat = detect_pattern(data, pos)
    if pat:
        out.append(f'  {pat}')
    length, mnem, ops, refs, warn = r
    end_byte = min(pos + length, len(data))
    hex_bytes = ' '.join(f'{data[i]:02X}' for i in range(pos, end_byte))
    instr = f'{mnem:<8} {ops}' if ops else mnem
    comment = ''
    if warn:
        comment = f'  ; {warn}'
    else:
        for (ref_addr, kind) in refs:
            t = labels.get(ref_addr)
            if t and f'; {t}' not in instr:           # map name already shown
                comment = f'  ; -> {t}'
                break
    out.append(f'0x{cur_addr:06X}: {hex_bytes:<16}  {instr}{comment}')
    return out

# ============================================================
# asm900 source output (--syntax asm900)
# ============================================================
#
# asm900 picks the shortest encoding by itself: `ld A,(0x4070)` is the 16-bit
# absolute form, `jp 0x1234` the 16-bit jump, `ld A,1` the 2-byte `21 01`,
# `ld WA,1` the `ld r,#3` short form `D8 A9`. A ROM built by asm900 always holds
# those choices, but other bytes (hand-made code, other assemblers) can use a
# longer form for the same operation. The decoder keeps the encoded width in the
# number of hex digits (`0x70` / `0x0070` / `0x004070`); a size suffix puts it
# back where asm900 would shrink it: `(0x004070:24)`, `0x0001:16`, `1:3` (all
# checked against asm900 2026-12-19).

_REL_BRANCH = {'jr', 'jrl', 'calr', 'djnz', 'ldar'}
_HEXNUM = re.compile(r'(?<![\w$])0x([0-9A-F]+)\b')


def _natural_bits(v):
    return 8 if v < 0x100 else 16 if v < 0x10000 else 24 if v < 0x1000000 else 32


def _sized(m, address):
    """An address keeps its encoded width (abs8/16/24, jp #16/#24, d8/d16). An
    immediate has one encoding per size except the `#3` short form, which asm900
    takes for 0..7: only those values need the suffix."""
    digits = m.group(1)
    bits = 4 * len(digits)
    v = int(digits, 16)
    if bits in (16, 24, 32) and _natural_bits(v) < bits and (address or v < 8):
        return f'0x{digits}:{bits}'
    return m.group(0)


def _size_numbers(mnem, ops):
    address = mnem in ('jp', 'call', 'lda')
    out, depth, last = [], 0, 0
    for k, ch in enumerate(ops):                 # split into ( ... ) and the rest
        if ch in '()':
            seg = ops[last:k]
            out.append(_HEXNUM.sub(lambda m: _sized(m, address or depth > 0), seg))
            out.append(ch)
            depth += 1 if ch == '(' else -1
            last = k + 1
    out.append(_HEXNUM.sub(lambda m: _sized(m, address or depth > 0), ops[last:]))
    return ''.join(out)


def asm900_operands(addr, mnem, ops, label_of=None):
    """Operands of one decoded instruction, written so that asm900 rebuilds the
    same bytes. `label_of(target)` may give a label for a branch target."""
    ops = ops.split(';')[0].strip()
    if not ops:
        return ops
    if mnem in _REL_BRANCH:
        head, _, tgt = ops.rpartition(' ')
        t = int(tgt, 16)
        lab = label_of(t) if label_of else None
        if lab:
            tgt = lab
        else:
            d = t - addr
            tgt = f'$+0x{d:X}' if d >= 0 else f'$-0x{-d:X}'
        return f'{head} {tgt}' if head else tgt
    if mnem in ('rlc', 'rrc', 'rl', 'rr', 'sla', 'sra', 'sll', 'srl') and ops.startswith('16, '):
        ops = '0' + ops[2:]                 # a count of 16 is encoded 0: asm900 takes `0`
    if mnem[:4] not in ('minc', 'mdec'):   # num is always 16 bits there
        ops = _size_numbers(mnem, ops)
    if mnem == 'ld' and re.fullmatch(r'[A-Z0-9]+, \d+', ops):   # `ld r,#3` short form
        ops += ':3'
    elif mnem in ('cp', 'ld') and re.fullmatch(r"[A-Z0-9']+, 0x0[0-7]", ops):
        ops += ':8'                         # not the `ld/cp r,#3` short form
    if label_of and mnem in ('jp', 'call') and re.fullmatch(r'(\w+, )?0x[0-9A-F]+', ops):
        head, _, tgt = ops.rpartition(' ')
        lab = label_of(int(tgt, 16))
        if lab:
            ops = f'{head} {lab}' if head else lab
    elif label_of and mnem not in ('jp', 'call'):
        # A 24/32-bit address operand (`ld XWA, 0x00200080`, `lda XIZ, 0x2063CE`,
        # `ld XIY, (0x2063CE:24)`): a label there is encoded the same way, since a
        # label of a `large` section always takes the 24/32-bit form.
        def sub(m):
            lab = label_of(int(m.group(1), 16))
            return lab if lab else m.group(0)
        ops = _RE_ADDR_OPERAND.sub(sub, ops)
    return ops


# A 6- or 8-digit hex operand, alone or in parentheses, not an index offset.
_RE_ADDR_OPERAND = re.compile(r'(?<=[ (])0x([0-9A-F]{6}|[0-9A-F]{8})(?::24)?(?=\)|$|,)')


def data_addresses(insns):
    """ROM addresses that instructions load as a value or read: 24/32-bit
    operands of every instruction but jp/call/relative branches."""
    out = set()
    for a, (length, mnem, ops, refs, warn) in insns.items():
        if mnem in _REL_BRANCH or mnem in ('jp', 'call', 'db'):
            continue
        for m in _RE_ADDR_OPERAND.finditer(ops.split(';')[0].strip()):
            out.add(int(m.group(1), 16))
    return out


# Extended register codes that also have a short 3-bit form (C8+r / D8+r / E8+r):
# asm900 never writes them through the C7 / D7 / E7 escape.
_SHORT_CODE = {0xC7: {0xE0, 0xE1, 0xE4, 0xE5, 0xE8, 0xE9, 0xEC, 0xED},
               0xD7: set(range(0xE0, 0x100, 4)),
               0xE7: set(range(0xE0, 0x100, 4))}
# LDC control registers per operand size (TLCS-900/H, asm900 names).
_LDC_CR = {0: {0x22, 0x26, 0x2A, 0x2E},                     # DMAM0..3
           1: {0x20, 0x24, 0x28, 0x2C},                     # DMAC0..3
           2: set(range(0x00, 0x20, 4))}                    # DMAS0..3, DMAD0..3


def asm900_exact(raw):
    """False for bytes asm900 never assembles, whatever the source text: the
    instruction then has to be written as `db`. Each rule comes from a byte
    sequence of a retail ROM that came back different from asm900 (2026-12-19)."""
    b0, n = raw[0], len(raw)
    if b0 in (0x06, 0x17) and n == 2 and raw[1] > 7:      # ei n / ldf n: 3-bit field
        return False
    if b0 == 0xF7 and n == 6 and (raw[1] or raw[3] or raw[5]):   # ldx: zero fillers
        return False
    reg_prefix = 0xC8 <= b0 <= 0xEF and (b0 & 0x0F) >= 8
    escape = b0 in _SHORT_CODE
    if escape and n >= 3 and raw[1] in _SHORT_CODE[b0]:
        return False                        # current-bank register: short prefix exists
    if (reg_prefix and n >= 2) or (escape and n >= 3):
        i = 1 if reg_prefix else 2
        op, size = raw[i], (b0 >> 4) - 0xC
        nxt = raw[i + 1] if n > i + 1 else 0
        if reg_prefix and op == 0x03:       # `ld r,#` long form: 20+r/30+r/40+r exist
            return False
        if reg_prefix and 0x98 <= op <= 0x9F:   # `ld r,R`: asm900 writes R,r (88+R)
            return False
        if 0xE8 <= op <= 0xEF and n == i + 2 and nxt & 0xF0:   # shift count: 4 bits
            return False
        if (0x20 <= op <= 0x24 or 0x30 <= op <= 0x34) and n == i + 2 and nxt & 0xF0:
            return False                    # bit number: 4 bits (`res 8,WA` = D8 30 08)
        if reg_prefix and op in (0x04, 0x05) and (b0 >= 0xD8 or b0 == 0xC9):
            return False                    # push/pop: 14/15 (A), 28+r/48+r, 38+r/58+r
        if op in (0x2E, 0x2F) and nxt not in _LDC_CR.get(size, ()):
            return False                    # ldc: no such control register at this size
        if escape and b0 == 0xC7 and 0x08 <= op <= 0x0B and raw[1] & 1:
            return False                    # byte mul/div #: the code names a WORD register
        if escape and b0 == 0xD7 and (0x08 <= op <= 0x0B or op == 0x19) and raw[1] & 3:
            return False                    # word mul/div #, mula: the code names a LONG one
    if b0 == 0xB0 and n == 2 and raw[1] == 0xF8:            # `ret T`: asm900 writes 0E
        return False
    if b0 in (0xF1, 0xF2) and raw[-1] in (0xD8, 0xE8):      # jp/call (nn): 1A..1D
        return False
    if b0 == 0xF3 and n == 5 and raw[1] == 0x13 and not (0x20 <= raw[4] <= 0x27
                                                        or 0x30 <= raw[4] <= 0x37):
        return False                        # ldar: 20+r (word) / 30+r (long) only
    if b0 in (0xB3, 0xC3, 0xD3, 0xE3, 0xF3) and n >= 2:
        if raw[1] & 3 == 0 and raw[1] >= 0xE0:   # (r32) via 2nd byte: 80+r is shorter
            return False
        if raw[1] in (0x03, 0x07) and n >= 3 and raw[2] & 3:   # (r32+r) base misaligned
            return False
    if b0 == 0xF0 and n >= 3 and raw[2] in (0x00, 0x02):   # ld<w> (n8),#: 08 / 0A
        return False
    if b0 == 0xF1 and n >= 4 and raw[3] in (0x14, 0x16):   # ld (nn),(nn): `C1 .. 19 nn`
        return False
    if b0 in (0xC1, 0xD1) and n == 6 and raw[3] == 0x19 and raw[5] == 0:
        return False                        # ld (n8),(nn): asm900 uses `F0 n8 14 nn`
    if (0x80 <= b0 <= 0x87 or 0x90 <= b0 <= 0x97) and n == 2 and 0x10 <= raw[1] <= 0x13 \
            and b0 & 7 not in (3, 5):       # ldi/ldd: (XDE+),(XHL+) or (XIX+),(XIY+) only
        return False
    return True


def _modulo_ok(mnem, ops):
    """`minc2 num, r`: num must be a power of two above the step (asm900)."""
    m = re.match(r'(0x[0-9A-F]+|\d+)', ops)
    if not m:
        return False
    num, step = int(m.group(1), 0), int(mnem[-1])
    return num > step and num & (num - 1) == 0


def asm900_line(addr, raw, mnem, ops, label_of=None):
    """One source line that asm900 turns back into `raw`."""
    # A register of bank 4 or above (`XHL7`): the TLCS-900/H has banks 0..3 only,
    # asm900 has no name for it.
    bare = ops.split(';')[0].strip()
    bad = (re.search(r'\b[A-Z]{1,4}(?:[4-9]|1[0-5])\b', bare)   # bank >= 4: no name
           or (mnem in ('jp', 'call') and re.search(r'(?:^|, )0x[0-9A-F]{2}$|\+:|-[A-Z]', bare))
           or (mnem[:4] in ('minc', 'mdec') and not _modulo_ok(mnem, bare))
           or (mnem == 'scc' and bare.startswith('T,')))   # asm900 has no `T` condition
    if mnem == 'db' or bad or not asm900_exact(raw):
        text = f'{mnem} {ops.split(";")[0].strip()}'.strip()
        note = '' if mnem == 'db' else f'  ; {text} (bytes asm900 would not produce)'
        return '\tdb\t' + ', '.join(f'0x{x:02X}' for x in raw) + note
    ops = asm900_operands(addr, mnem, ops, label_of)
    return f'\t{mnem}\t{ops}' if ops else f'\t{mnem}'

def linear_insns(data, base, start, end, labels):
    """Linear sweep as a dict addr -> decode, with the branch targets in `labels`."""
    insns, pos = {}, start - base
    while pos < len(data) and base + pos < end:
        a = base + pos
        r = decode_one(data, pos, a, base)
        if r is None or r[0] <= 0:
            pos += 1                        # stays data: written as `db`
            continue
        insns[a] = r
        for t, kind in r[3]:
            labels.add_ref(t, kind, a)
        pos += r[0]
    labels.finalize()
    return insns


_NOT_A_LABEL = {x.upper() for x in R8 + R16 + R32 + CC}


def asm900_source(data, base, start, end, insns, labels, module='disasm', title='',
                  pointers=None):
    """A source file that asm900 assembles back into data[start:end], byte for
    byte, once linked at `start` (see asm900_lcf). `insns` maps an address to
    its decode (linear_insns or flow_analysis); every other byte is `db`, but a
    code pointer of `pointers` ({slot: target}, see data_pointers) whose target
    has a label is written `dl label`.
    Branch targets that start a line become labels, so the code can be edited
    and re-assembled; any other address stays a number."""
    starts = sorted(insns)
    import bisect

    def at_line_start(a):
        k = bisect.bisect_right(starts, a) - 1
        return k < 0 or starts[k] == a or a >= starts[k] + insns[starts[k]][0]

    names, used = {}, set()
    for a, name in labels.all_sorted():
        if (start <= a < end and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', name)
                and name.upper() not in _NOT_A_LABEL and name not in used
                and at_line_start(a)):
            names[a] = name
            used.add(name)
    # Data the code points to (`ld XWA, 0x00200080`): a `dat_` label, so the
    # pointer follows the data if code is inserted before it.
    for a in sorted(data_addresses(insns)):
        name = f'dat_{a:06X}'
        if start <= a < end and a not in names and name not in used and at_line_start(a):
            names[a] = name
            used.add(name)

    # A pointer slot becomes `dl label` when its target is named and no other
    # label or slot starts inside its 4 bytes.
    slots, last = {}, -4
    for a in sorted(pointers or ()):
        t = pointers[a]
        if (start <= a and a + 4 <= end and a >= last + 4 and t in names
                and not any(a + k in names for k in (1, 2, 3))):
            slots[a] = t
            last = a
    out = ['; ' + line for line in (
        f'asm900 source written by ngpc_disasm.py{" - " + title if title else ""}',
        f'Rebuilds 0x{start:06X}..0x{end - 1:06X} byte for byte:',
        '  asm900 -g FILE.asm',
        '  tulink -la -o FILE.abs FILE.lcf FILE.rel',
        '  tuconv -Fs24 FILE.abs        (S-records; s242ngp makes the .ngp)',
        '`db` lines that carry an instruction in their comment hold bytes asm900',
        'would encode differently (data read as code, or a longer form).')]
    out += ['', '\t$MAXIMUM', f'\tmodule\t{module}', 'f_code\tsection code large align=1,1']
    a = start
    while a < end and a - base < len(data):
        if a in names:
            out.append(f'{names[a]}:')
        if a in slots:
            out.append(f'\tdl\t{names[slots[a]]}\t; 0x{slots[a]:06X}')
            a += 4
            continue
        if a in insns:
            length, mnem, ops, refs, warn = insns[a]
            raw = data[a - base:a - base + length]
            line = asm900_line(a, raw, mnem, ops, names.get)
            note = '; '.join(x for x in (ops.split(';', 1)[1].strip() if ';' in ops else '',
                                         warn or '') if x and x not in line)
            out.append(f'{line}\t; {note}' if note and '; ' not in line else line)
            a += length
            continue
        b = a + 1
        while (b < end and b - base < len(data) and b not in insns and b not in names
               and b not in slots):
            b += 1
        for row in _db_rows(data[a - base:b - base], a):
            out.append('\t' + row.split('  db       ', 1)[1].join(('db\t', '')))
        a = b
    out += ['\tend', '']
    return out


def asm900_lcf(start, end):
    """Linker command file that places the f_code section of asm900_source."""
    size = max(end - start, 1)
    return ['memory', '{', f'    rom(RX) : org=0x{start:06X}, len=0x{size:06X}', '}',
            'sections', '{', f'    far_code org=0x{start:06X} : {{*(f_code)}}', '}', '']


# ============================================================
# Main
# ============================================================

def _cap(lines, max_lines):
    """Keep the first max_lines lines (0 = all) and say what was left out."""
    if max_lines <= 0 or len(lines) <= max_lines:
        return lines
    rest = len(lines) - max_lines
    return lines[:max_lines] + [f'; ... output cut by --max-lines {max_lines}: {rest} more '
                                f'line(s). Narrow --start/--end, use --mode flow, or raise '
                                f'--max-lines.']


def _parse_hex(text, name):
    """Parse a CLI hex argument with friendly error reporting."""
    try:
        return int(text, 16)
    except (TypeError, ValueError):
        sys.stderr.write(
            f"[ngpc_disasm] error: --{name} expects a hex value, got: {text!r}\n")
        sys.exit(2)

def main():
    parser = argparse.ArgumentParser(
        description='NgpCraft NGPC/NGP Disassembler — TLCS-900 with NGPC annotations')
    parser.add_argument('rom', help='ROM file (.ngc / .ngp / .bin)')
    parser.add_argument('--base',  default=None, help='Override ROM base address (hex, with or without 0x prefix)')
    parser.add_argument('--start', default=None, help='Start disassembly address (hex, with or without 0x prefix)')
    parser.add_argument('--end',   default=None, help='End disassembly address (hex, with or without 0x prefix)')
    parser.add_argument('-o', '--output', default=None, help='Output file (default: stdout)')
    parser.add_argument('--map', default=None,
                        help='Linker map (t900ld.py or Toshiba tulink): real names for '
                             'functions and variables; in flow mode its code sections are seeds')
    parser.add_argument('--mode', choices=('linear', 'flow'), default=None,
                        help='flow: follow the code from the entry point, seeds and map; the '
                             'rest is shown as data (default for a whole ROM with a header). '
                             'linear: decode every byte in order (default with --start/--end '
                             'or without a header)')
    parser.add_argument('--seed', action='append', default=[],
                        help='Extra code entry point for flow mode (hex, repeatable)')
    parser.add_argument('--no-scan', action='store_true',
                        help='Flow mode: do not try ROM addresses found in data as entry points')
    parser.add_argument('--full-data', action='store_true',
                        help='Flow mode: list every data byte (default: long runs are summarised)')
    parser.add_argument('--syntax', choices=('listing', 'asm900'), default='listing',
                        help='listing (default): addresses, bytes and annotations. asm900: a '
                             'source file Toshiba asm900 re-assembles into the same bytes '
                             '(whole ROM, header included, unless --start); with -o, the '
                             'linker command file is written next to it (.lcf)')
    parser.add_argument('--max-lines', type=int, default=0,
                        help='Stop after N output lines, with a last line saying how many '
                             'were left out (default 0: no limit). A cut asm900 source '
                             'does not assemble')
    args = parser.parse_args()

    try:
        with open(args.rom, 'rb') as f:
            data = f.read()
    except FileNotFoundError:
        sys.stderr.write(f"[ngpc_disasm] error: ROM file not found: {args.rom}\n")
        sys.exit(1)
    except PermissionError:
        sys.stderr.write(f"[ngpc_disasm] error: cannot read {args.rom} (permission denied)\n")
        sys.exit(1)
    except OSError as e:
        sys.stderr.write(f"[ngpc_disasm] error: cannot open {args.rom}: {e}\n")
        sys.exit(1)

    # Parse ROM header
    hdr = parse_header(data)
    if args.mode is None:
        # A whole cartridge: follow the code. A range or raw bytes: decode them all.
        args.mode = 'flow' if hdr and not (args.start or args.end) else 'linear'
    if hdr:
        base  = hdr['base']
        entry = hdr['entry']
        title = hdr['title']
        color = 'Color' if hdr['color'] else 'Monochrome'
        lic   = 'Licensed' if hdr['licensed'] else 'SNK'
    else:
        base  = ROM_BASE
        entry = ROM_BASE + HEADER_SIZE
        title = '(no header)'
        color = '?'
        lic   = '?'

    if args.base:
        base = _parse_hex(args.base, 'base')
    # Default start: skip header when ROM is detected (entry point or base+HEADER_SIZE)
    if args.start:
        start = _parse_hex(args.start, 'start')
    elif args.syntax == 'asm900':
        start = base                # the header too: the whole ROM is rebuilt
    elif hdr:
        start = base + HEADER_SIZE  # skip header bytes — shown separately in banner
    else:
        start = base
    end = _parse_hex(args.end, 'end') if args.end else base + len(data)

    # Reject reversed range up front — silent empty output is worse than a clear error.
    if start > end:
        sys.stderr.write(
            f"[ngpc_disasm] error: --start (0x{start:X}) is greater than "
            f"--end (0x{end:X}) — nothing to disassemble.\n")
        sys.exit(2)

    labels = LabelMap()
    if hdr:
        labels.add_entry(entry)

    mapinfo = None
    if args.map:
        try:
            mapinfo = load_map(args.map)
        except OSError as e:
            sys.stderr.write(f"[ngpc_disasm] error: cannot read map {args.map}: {e}\n")
            sys.exit(1)
        USER_SYMBOLS.update(mapinfo['symbols'])
        for addr, name in mapinfo['symbols'].items():
            if base <= addr < base + len(data):
                labels.add_symbol(addr, name)

    # Header banner
    size_kb = len(data) / 1024
    banner = [
        '; ============================================================',
        f'; NgpCraft Disassembler — {os.path.basename(args.rom)}',
        f'; Title    : {title}',
        f'; System   : NGPC {color}  ({lic})',
        f'; ROM size : {len(data)} bytes ({size_kb:.1f} KB)',
        f'; Base     : 0x{base:06X}',
    ]
    if hdr:
        banner += [
            f'; Entry    : 0x{entry:06X}',
            f'; Soft ID  : 0x{hdr["sw_id"]:04X}',
        ]
    banner += [
        '; ============================================================',
        '',
    ]
    if hdr:
        banner += [
            '; --- ROM Header (64 bytes) ---',
            f'0x{base:06X}: (header — 64 bytes, entry = 0x{entry:06X})',
            '',
        ]

    if args.mode == 'flow' or args.syntax == 'asm900':
        seeds = [_parse_hex(x, 'seed') for x in args.seed]
        if hdr:
            seeds.append(entry)
        if mapinfo:
            # Every section start and every symbol inside a code section.
            seeds += [a for a, _ in mapinfo['code']]
            seeds += [a for a in mapinfo['symbols']
                      if any(c0 <= a < c1 for c0, c1 in mapinfo['code'])]
        if not seeds:
            seeds = [start]
    if args.syntax == 'asm900':
        pointers = None
        if args.mode == 'flow':
            insns, _, tables, _ = flow_analysis(
                data, base, max(start, base + HEADER_SIZE) if hdr else start,
                end, seeds, labels, scan=not args.no_scan)
            pointers = data_pointers(data, base, insns, tables)
        else:
            insns = linear_insns(data, base, max(start, base + HEADER_SIZE) if hdr else start,
                                 end, labels)
        out_lines = _cap(asm900_source(data, base, start, end, insns, labels,
                                       title=title.strip(), pointers=pointers), args.max_lines)
        out_text = '\r\n'.join(out_lines)          # asm900 wants CRLF
        if args.output:
            lcf = os.path.splitext(args.output)[0] + '.lcf'
            try:
                with open(lcf, 'w', encoding='ascii', newline='') as f:
                    f.write('\r\n'.join(asm900_lcf(start, end)))
            except OSError as e:
                sys.stderr.write(f"[ngpc_disasm] error: cannot write {lcf}: {e}\n")
                sys.exit(1)
    else:
        if args.mode == 'flow':
            lines = disassemble_flow(data, base, start, end, seeds, labels, args.full_data,
                                     scan=not args.no_scan)
        else:
            lines = disassemble(data, base, start, end, init_labels=labels)
        out_lines = _cap(banner + name_bios_calls(lines), args.max_lines)
        out_text = '\n'.join(out_lines) + '\n'

    if args.output:
        try:
            with open(args.output, 'w', encoding='utf-8',
                      newline='' if args.syntax == 'asm900' else None) as f:
                f.write(out_text)
        except OSError as e:
            sys.stderr.write(f"[ngpc_disasm] error: cannot write {args.output}: {e}\n")
            sys.exit(1)
        print(f'[ngpc_disasm] Written {len(out_lines)} lines to {args.output}')
    else:
        try:
            if args.syntax == 'asm900':
                sys.stdout.flush()
                sys.stdout.buffer.write(out_text.encode('utf-8'))   # keep CRLF as is
            else:
                # A pipe (MCP server, `| less`) gets UTF-8; a console that cannot
                # show a character (outside its code page) gets `?`, never a crash.
                if hasattr(sys.stdout, 'reconfigure'):
                    if sys.stdout.isatty():
                        sys.stdout.reconfigure(errors='replace')
                    else:
                        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
                sys.stdout.write(out_text)
            sys.stdout.flush()
        except BrokenPipeError:             # `| head`: the reader left, not an error
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
    sys.exit(0)


if __name__ == '__main__':
    main()
