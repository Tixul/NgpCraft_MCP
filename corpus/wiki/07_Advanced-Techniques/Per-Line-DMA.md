# Per-Line DMA Techniques

> One or two registers rewritten on **every scanline** with no CPU instruction per line: colour
> gradients, a free-form window mask, scroll tables. How to get two triggers per line, exactly
> when each register takes effect, and what the console confirmed.

Read first: [DMA](../03_Graphics/DMA.md) (channels, vectors, modes) and
[Effects and Raster §6.5b](../03_Graphics/Effects-and-Raster.md) (HI.E). Status labels
(*console*, *console, inside a mix*, *emulator only*) are defined in the
[Overview](Overview.md).

---

## 1. The Two Per-Line Triggers

There is only **one** H-blank input on the CPU: the TI0 pin, counted by Timer0. A second
trigger comes from cascading Timer1 on Timer0's matches.

| Trigger | Source | Register setup | Micro-DMA start vector |
|---|---|---|---|
| Every line | Timer0 counts the H-blank pin | `T0CLK = 00`, `TREG0 = 1` | `0x10` (INTT0) |
| Every line, second flow | Timer1 counts Timer0's matches | `T1CLK = 00` (TO0TRG), `TREG1 = 1` | `0x11` (INTT1) |
| Every *n* lines | same as above | `TREG1 = n` (8 = one tile row) | `0x11`, or a CPU interrupt |

```c
R8(0x24) &= 0xF0;      /* T01MOD: Timer0 = TI0 pin, Timer1 = Timer0 matches, two 8-bit timers */
R8(0x22)  = 1;         /* TREG0: one match per H-blank   */
R8(0x23)  = 1;         /* TREG1: one match per Timer0 match */
R8(0x20)  = 0x83;      /* TRUN: prescaler + Timer0 + Timer1 */
R8(0x8000) = 0xC0;     /* VBlank + HI.E. With 0x80 the H-blank pin never pulses on hardware */
```

**There is no third per-line trigger.** Timer2's external input is not wired to anything and
it cannot be cascaded, so it cannot count lines; Timer3 paces the Z80 in most sound drivers.
To feed more than two registers per line, make each transfer wider (§2) or choose one table
that covers adjacent registers.

Lab: [timer-probe](https://github.com/Tixul/RnD/tree/main/labs/1-per-line/timer-probe/).

### 1.1 Rules that apply to every per-line flow

- **Priority**: when two channels are requested together, the lower channel number is served
  first. That order is guaranteed and can be used on purpose (channel 1 may read what
  channel 0 has just written).
- **The same start vector on two channels is a chain, not a pair**: the lower channel takes
  every request until its count ends, then the next one takes over. Two parallel flows need
  two vectors (`0x10` and `0x11`).
- A channel cannot increment source and destination at the same time, and cannot walk
  backwards through its source.
- Tables may live in RAM, in the cartridge or in Z80 RAM
  ([DMA §12.8](../03_Graphics/DMA.md)). A table that never depends on the player belongs in
  ROM: its cost is the transfer alone.

## 2. Transfer Widths Worth Knowing

| `DMAM` | Transfer | Typical per-line use |
|---|---|---|
| `0x08` | 1 byte, source++ | one register (`0x8030` plane priority) |
| `0x09` | 2 bytes, source++ | scroll X+Y pair, sprite offset pair, one colour, the DAC pair |
| `0x0A` | 4 bytes, source++ | **two colours**, the **whole window** (`0x8002..0x8005`), **both planes' scroll** (`0x8032..0x8035`) |

Mode `0x0A` is the one most code forgets: a single channel can set four adjacent registers on
every line.

## 3. Which Line Does a Table Entry Affect?

In one frame Timer0 sees **152 pulses, in this order: line 198, then 0, 1, … 150. Line 151
gives no H-blank signal** (stated in the K2GE documentation). A table of 152 entries is therefore
consumed exactly once, but the effect of entry *k* depends on the register:

| Register | When the new value is used | Entry written at the pulse of line *k* shows on |
|---|---|---|
| Scroll `0x8032..0x8035`, sprite offset `0x8020/21`, plane priority `0x8030` | next line drawn | line *k + 1* |
| Window `0x8002..0x8005` | read while the current line is still being produced | line *k* |
| Palette entries, backdrop `0x83E0`, outside colour `0x83F0` | read when each dot leaves the chip, one line after it was composed | line *k − 1*, from a few dots after its left edge to its right edge, then the first dots of line *k* |

Practical form, with a 152-entry table armed during VBlank (entry 0 goes out at line 198,
entry 1 at line 0, and so on):

- scroll-type registers: table entry *i* is screen line *i*;
- window: table entry *i* is screen line *i − 1*: shift the table by one;
- colours: table entry *i* is screen line *i − 2*, except its first dots: shift the table by two.

**What was measured on a console** (2026-12-25, §10): scroll, priority and window take one value per
line; a colour is read dot by dot, on the line before the one being composed. **What comes from
the emulator**: the exact position of the DMA write in the line, so the width of the
strip on the left that keeps the previous colour (8 to 20 dots). On a smooth gradient that strip is
invisible. Between two very different colours it shows as a small step near the left edge, and no
per-line DMA on the H-blank pulse removes it. If a colour and a scroll split must line up, build
a one-line test pattern and look at it on a console.

Consequence of the missing pulse at line 151: anything that must change *for the last line
only* cannot be done by a per-line flow. See the vertical scroll case in
[More Colours §4](More-Colours.md).

## 4. Arming Cleanly in VBlank

A request that is already pending when the channel is armed makes the whole table start one
entry early. The sequence below removes stale requests, lets a one-byte dummy transfer absorb
any that is still latched, then arms the real transfer.

```asm
; channel 0: 152 x 4 bytes, table address in (0x6000), destination = the window registers
_win_arm:
        ldb   (0x7c),0              ; DMA0V = 0: channel disconnected
        ldb   (0x73),0x00           ; INTT0/INTT1 level 0, requests cleared (CONSTANT write)
        ld    xwa,0x6010            ; dummy byte
        ldcl  dmas0,xwa
        ldcl  dmad0,xwa
        ld    wa,1
        ldcw  dmac0,wa
        ld    a,8                   ; byte, source++
        ldcb  dmam0,a
        ldb   (0x7c),0x10           ; connect...
        ldb   (0x7c),0              ; ...and disconnect: a stale request is now consumed
        ld    xwa,(0x6000)
        ldcl  dmas0,xwa
        ld    xwa,0x8002
        ldcl  dmad0,xwa
        ld    wa,152
        ldcw  dmac0,wa
        ld    a,0x0a                ; 4 bytes, source++
        ldcb  dmam0,a
        ldb   (0x7c),0x10           ; start vector = INTT0
        ret
```

- **Write interrupt-level registers (`0x70..0x7A`) as constants.** They are not readable in a
  dependable way: `and`/`or` on `0x73` once put both timers at level 7 and silently disabled the band
  interrupt. `0x00` = both sources reserved for the DMA; `0x50` = INTT1 at level 5, INTT0 for
  the DMA; both forms also clear the pending flags.
- **Arm before line 198**, the first pulse. In the VBlank handler: first the Z80's frame tick,
  then the DMA arming, then music data, then everything else.
- **Enable interrupts at the start of a VBlank** at boot (wait for bit 6 of `0x8010` to drop,
  then rise). Otherwise the first handler runs mid-frame and the first table is armed about
  100 lines late.
- `ldcw hl,dmac0` at the next VBlank must return 0. Keep that check in debug builds: it is the
  cheapest proof that every line got its transfer.
- Micro-DMA is blocked while interrupts are masked with `DI`; long masked sections in the main
  loop shift lines.

## 5. Four Palette Colours per Line — 567 Colours on Screen

*Status: console, inside a mix (a racing test and a landscape test).*

Channel 0 writes 4 bytes to `0x8302` (SCR2 palette 0, colours 1 and 2) and channel 1 writes
4 bytes to `0x830A` (palette 1, colours 1 and 2) on every line. No CPU work per line.

| Mode | Distinct colours, plane alone |
|---|---|
| Fixed palettes | 5 |
| One DMA (2 colours per line) | 305 |
| Two DMAs (4 colours per line) | **567** (theoretical maximum 4 × 151 = 604) |

The usual static limit is about 146 colours. This does not make a *picture* richer by itself:
the same four palette slots change for the whole line. It is ideal for skies, water, fog,
sunsets and ground shading, where colour depends on the line.

**Fog for free.** On a perspective floor or a road, distance depends only on the screen line.
Blend each ground colour towards the horizon colour in the table and the scenery sinks into
haze at no cost. All the pseudo-3D techniques in
[Real-Time Rendering](Realtime-Rendering.md) and [Voxel Terrain](Voxel-Terrain.md) rely on it.

**Animation** = changing the source pointer in VBlank. A 256-entry periodic table can scroll by
moving its start address.

**Backdrop as a third colour.** The backdrop `0x83E0` is a normal target for a word transfer.
Where a plane is transparent it gives a full gradient without using a palette slot.

Labs: [one-dma-colours](https://github.com/Tixul/RnD/tree/main/labs/1-per-line/one-dma-colours/), [two-dma-colours](https://github.com/Tixul/RnD/tree/main/labs/1-per-line/two-dma-colours/).

## 6. The Window as a Free-Form Mask

*Status: console, inside a mix (a dungeon test).*

`0x8002..0x8005` hold the window origin and size: `WBA.H, WBA.V, WSI.H, WSI.V`. Everything
outside the window, **planes and sprites**, takes one colour (`0x83F0 + 2 × OOWC`, OOWC = bits
2..0 of `0x8012`). The horizontal part is taken **line by line**: a commercial game already
relies on it (Samurai Shodown! 2 closes the window for a single line above its status bar from
its line interrupt).

Rewriting the four bytes on every line gives each line its own visible interval, hence any
shape with **one interval per line**: disc, diamond, keyhole, cone, wavy borders.

```
entry for one line:  WBA.H = left edge, 0, WSI.H = width, 152
closed line:         WSI.H = 0        (the whole line takes the outside colour)
```

- **Keep `WBA.V = 0` and `WSI.V = 152` in every entry.** The VBlank interrupt fires after line
  `WBA.V + WSI.V`; if those bytes move, so does your frame.
- **Never let `WBA.H + WSI.H` exceed 160** (nor the vertical sum exceed 152): the documentation
  warns of display and interrupt trouble.
- The table entry is taken like a palette entry (§3): entry *i* affects screen line *i − 1*.
- Sprites are clipped too. That is welcome for a lantern (nothing pokes out of the light) but
  the status bar must stay in lines that are always open.
- Second flow: channel 1 writes one word per line to `0x83F0`, so the outside is a gradient
  (dusk, fog) and not a flat colour.

Lab: [window-mask](https://github.com/Tixul/RnD/tree/main/labs/1-per-line/window-mask/).

### 6.1 Cost, and where it went

Lantern following a point, radius about 36, two tables (double buffer):

| Version | CPU |
|---|---|
| Whole table computed in C | 77 % |
| Whole table in assembly, code in the cartridge | 49 % |
| Only the disc, plus erasing the previous one | 21 % |
| Only the lines that *leave* the disc are erased, routine copied to RAM | **13.3 %** |
| The same with a per-line outside gradient, larger disc | 17.3 % |
| Computed by the Z80 in its own RAM ([Z80 Coprocessor §4](Z80-Coprocessor.md)) | 5.5 % |
| Precomputed animation read from ROM (iris, waves) | **4.0 %** |

Two general lessons: code executed from the cartridge is slow, so a hot routine is copied to
RAM; and an effect that does not depend on the player (transitions, waves) should be
precomputed. A 128-frame animation is 128 × 152 × 4 = 77 824 bytes of ROM and costs only the
transfers.

### 6.2 Uses

- A light around the hero in a cave or at night; the radius can flicker.
- Screen transitions: iris, wavy curtain, shutters, keyhole.
- Limited vision (scope, porthole), free-form dialogue frames, heat distortion on borders.
- **The table is also game data.** To know whether an enemy is lit, read the two bytes of its
  line in the displayed table. What the player sees is then exactly what the game tests.

Limits: one visible interval per line. Two discs side by side, or a dark hole inside a lit area,
cannot be done.

## 7. Plane Priority per Line

*Status: console (slight flicker visible); see [More Colours §7](More-Colours.md).*

Bit 7 of `0x8030` selects the front plane. A byte table on channel 0 can swap the planes on
chosen lines. The value is taken like a scroll register. A pattern "one line in two, inverted
every frame" interlaces two images.

## 8. When a Dense Table Is Not the Answer

*Status: console for basic operation; the comparison figures are emulator measurements.*

A per-line flow always costs 152 transfers. If a signal changes only a few times per frame, let
the timer **wait** instead:

- channel 0 (Timer0, byte) writes the *next delay* into `TREG0` (`0x22`);
- channel 1 (Timer1 cascaded, long) writes the *next value* to its destination.

Each match reprograms its own clock: the CPU runs no raster interrupt, and data shrink to 5
bytes per change instead of 4 bytes per line. The last delay is 0, which means 256 pulses, i.e. out
of the frame. `TRDC` bit 0 must be clear so that `TREG0` is not double-buffered.

| Changes per frame | CPU interrupt per change | Dense DMA | Self-clocked DMA |
|---|---|---|---|
| 7 | 101 | 99 | **103** |
| 47 | 87 | 99 | **101** |
| 150 | 49 | **99** | 96 |

(background work units completed per frame; more is better.) With few changes a plain CPU interrupt
is nearly as good; with a change on almost every line the dense table wins. The self-clocked
form uses both per-line triggers and two channels.

Lab: [self-clocked-dma](https://github.com/Tixul/RnD/tree/main/labs/1-per-line/self-clocked-dma/).

## 9. Things That Do Not Work

- **More than two per-line flows** (§1).
- **DMA into OAM or tile memory during display as a free copy**: those memories are arbitrated
  with the display and accesses are slowed. Registers and palettes are not.
- **Simulating forward motion by per-line vertical scroll of a flat plane**: the picture
  collapses into repeated rows. A real perspective needs different art per distance
  ([Real-Time Rendering](Realtime-Rendering.md)).
- **Loading whole palette bands by DMA alone, with no CPU**: a band is 32 words to 32
  different addresses, and the channels cannot be re-pointed without the CPU. Use the interrupt
  method in [More Colours §3](More-Colours.md).

## 10. Probing When the Video Chip Reads a Register

*Status: console (one photo, 2026-12-25).*

Question: at which moment of a line does the video chip read the back colour (`0x83E0`), a palette
colour, a scroll register (`0x8034`), the plane priority (`0x8030`) and the window (`0x8004`)? Lab:
[mid-line-probe](https://github.com/Tixul/RnD/tree/main/labs/1-per-line/mid-line-probe/).

Set-up: five bands of 24 lines, one per register. On every line, as soon as the line counter `0x8009`
changes, the CPU writes value A, waits D loops, then writes value B. D runs from 0 to K − 1 over 22
lines, where K = loops per line, measured at start-up (32 on the console, with the probe copied to RAM).

How to read the picture:

- a **diagonal** edge between A and B = the register is read pixel by pixel;
- a **step** = the register is read once per line; the height of the step tells the moment.

Result on the console:

| Register | Picture | Meaning |
|---|---|---|
| Backdrop `0x83E0`, palette colour `0x830A` | diagonal | read dot by dot: the old colour stays on the left, the new one shows on the right |
| Scroll `0x8034`, priority `0x8030`, window `0x8004` | no cut | one value per line |

- **Speed**: 2 clocks per dot (1.96 measured over 22 lines). The 160 dots take 320 of the 515 clocks
  of a line. The first dot leaves about 8 clocks (±4) after `0x8009` changes.
- **Which line**: the chip composes a line while it sends out the previous one. When `0x8009` changes
  to *V*, the screen starts showing line *V − 2*.
- **To change a colour without a cut**, write it between 330 and 515 clocks after `0x8009` changes.
- **To cut on purpose**, write at `8 + 2 × x` clocks for dot *x*. Expect an edge that shakes by several
  dots: a polling loop does not see the change of `0x8009` at the same clock on every line.
- A `djnz` in RAM that jumps to itself takes 14 clocks.

The NgpCraft emulator draws the same picture since its core of 2026-12-25. Older ones only show steps.

Trap: the library has no 32-bit division (`C9H_divlu` is missing); keep the computations in 16 bits.

## 11. A Rippling Reflection Computed by the Z80

*Status: emulator only.*

A sunset panorama (256 × 80, drawn by program: 152 tiles, 9 palettes) reflected in a rippling lake.
Plane 2 = the landscape; plane 1 = the **same tiles** with dark blue palettes, scrolled line by line by
channel 0 from a table the Z80 computes while it plays the music; channel 1 sets the back colour from
a ROM table. The sailing boat and its reflection are sprites. Lab:
[water-reflection](https://github.com/Tixul/RnD/tree/main/labs/10-effects/water-reflection/).

Three tricks:

1. **The reflection is stored upside down** in plane 1's map (rows 10..19 reversed, vertical flip
   bit set): a ripple is just V = −dv, H = pan + dh; there is no mirror line to compute.
2. **One 16-bit accumulator per axis** whose high byte **is** the table index (angle 5 bits |
   amplitude 3 bits).
3. **72 unrolled lines written by `push`**: 105 Z80 cycles per line.

| Version | Z80 busy (worst) |
|---|---|
| first: a mirror line and a back colour per line | 77 % (478 cycles per line) |
| delivered | 21.7 % (~10 % on average) |

The main CPU does nothing measurable: its free time is the same as when the effect is stopped.

Checked over 1 800 images: tables equal to the exact model, ripple phase without jumps, pixels exact
(constant one-image offset), music identical, no Z80 delay, no DMA word left.

Price: the reflected background no longer ripples (fixed ROM table); only the landscape pixels do.
The boat's reflection takes the ripple of a single line.

## See Also

- [More Colours](More-Colours.md) — palette bands, second plane as a colour layer
- [Z80 Coprocessor](Z80-Coprocessor.md) — tables computed by the Z80 and read by the DMA
- [Sprites Beyond 64](Sprites-Beyond-64.md) — per-line sprite offsets
- [DMA](../03_Graphics/DMA.md) — channels, vectors, modes, pitfalls
- [Effects and Raster](../03_Graphics/Effects-and-Raster.md) — CPU raster splits
