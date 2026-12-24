# More Colours

> Getting past "16 palettes of 3 colours per plane": a second plane used as a colour layer,
> palettes reloaded for every tile row, fine vertical scrolling with them, half-step shades over
> time, and packing colour pairs into palettes. With fidelity figures, CPU cost and the one
> defect seen on hardware.

Status labels are defined in the [Overview](Overview.md). For colours that depend only on the
screen line (sky, fog), see [Per-Line DMA §5](Per-Line-DMA.md): it is cheaper than anything
here.

---

## 1. What Really Limits a Picture

A cell of 8×8 pixels shows 3 colours plus the backdrop, whatever the number of palettes. On a
detailed 256×152 background converted from 570 colours, with 447 tiles available:

| Method | Colours | Fidelity (PSNR) | CPU | Tiles, back / front plane |
|---|---|---|---|---|
| **Standard**: one plane, 16 palettes | 40 | 24.8 dB | 0 % | 447 / 0 |
| **Bands**: one plane, 8 palettes per tile row | 128 | 25.5 dB | 22 % | 447 / 0 |
| **Two planes**: second plane as a colour layer | 65 | 27.2 dB | **0 %** | 207 / 240 |
| **Two planes + bands** | 130 | 27.7 dB | 22 % | 207 / 240 |

What to take from it:

1. The tile count is *not* the main limit: with unlimited tiles, "bands" only rises from
   25.5 to 25.6 dB. The limit is three colours per cell.
2. The **second plane is the big lever, and it is free**: up to six colours plus the backdrop
   in one cell.
3. Bands double the number of colours and smooth gradients, for about a fifth of the CPU.

**Recommendation: start with two planes.** Add bands only if gradients still look poor.

## 2. The Second Plane as a Colour Layer

*Status: console: reported as perfect.*

Both planes draw the same scenery and scroll together. The back plane holds the base; the front
plane adds, only in the cells where it helps most, up to three more colours, its colour 0 being
transparent.

- Converter outline: encode the back plane; compute for each cell the error left; choose the
  cells where a front tile reduces it most; then share the tile budget. On the test picture the best
  split was 207 tiles behind and 240 in front, with 339 front cells.
- Tile reduction must be free to choose pattern × flip × palette: the same pattern can serve
  several cells with different palettes.
- Price: the front plane is no longer available for a status bar or for parallax. Put the
  status bar in sprites, or reserve a few palettes and rows.
- Both scroll registers must be written in the same VBlank.

## 3. Palette Bands: Eight Palettes per Tile Row

*Status: console, with a reservation: see §3.3.*

The principle (renewing palettes every 8 lines, double-buffered by row parity) comes from Thor's
"HiColor" mode, which uses the whole CPU on a still picture. Driven by an **interrupt every 8
lines**, it leaves about 80 % of the CPU to the game.

- Even tile rows use palettes 0-7 of the plane, odd rows use 8-15.
- While a row is displayed, the 8 palettes of the **next** row are written to the half that the
  previous row has just released.
- Timer1 counts Timer0's matches with `TREG1 = 8`: one INTT1 every 8 lines (vector address
  `0x6FD8`).

```asm
; (0x6020) long = palettes of the next band, IN RAM     (0x6024) long = 0x8300 or 0x8340
_band_isr:
        push  xbc
        push  xix
        push  xiy
        ld    xiy,(0x6020)
        ld    xix,(0x6024)
        ld    bc,32                 ; 8 palettes x 4 words
        ldirw (xix+),(xiy+)
        ld    (0x6020),xiy          ; the source walks by itself
        xorb  (0x6024),0x40         ; other half next time
        pop   xiy
        pop   xix
        pop   xbc
        reti
```

Labs: [palette-bands-scrolling](https://github.com/Tixul/RnD/tree/main/labs/2-colours/palette-bands-scrolling/), [palette-bands](https://github.com/Tixul/RnD/tree/main/labs/2-colours/palette-bands/).

### 3.1 Timing

Start Timer1 **during line 1**, so that the interrupts fall at lines 1, 9, … 145. An interrupt at
line 8*k* would be too early: once the copy is fast enough it overwrites palettes still used by
line 8*k* − 1. From 8*k* + 1 there are 7 lines of margin and the copy ends at most 2 lines after
the signal. A 20th dummy row in the source table absorbs the last interrupt, so the routine
needs no test at all.

### 3.2 Cost history (same picture, pixel-exact each time)

| Interrupt routine | CPU |
|---|---|
| C, far pointer loop | 62 % |
| Assembly `ldirw`, source in the cartridge, statistics kept | 34 % |
| Same, source in RAM | 29 % |
| Minimal routine above | **21 %** |

Split of the 21 %: about 5 % for dispatching 19 interrupts, 3 % for a per-line backdrop DMA, 12 %
for the copy itself. Copying only colours 1-3 with unrolled 32-bit moves was *slower* (23.7 %)
than a plain 32-word `ldirw`.

### 3.3 The visible line between bands

On a console, a thin line is visible between bands in the version that **also** rewrites the
backdrop on every line by DMA. The emulator shows nothing. The version with a **single
backdrop** for the whole picture (§4) is clean on the console.

Two causes are possible and not separated yet: the backdrop DMA running on the same H-blank
signal as the band interrupt, or the 32 palette words written during display. Until this is
settled:

> **Use one backdrop colour for the whole picture.** It costs 0.13 dB at most (27.60 against
> 27.73 dB), frees DMA channel 0, and lowers the cost to about 19 %.

Lab: [palette-bands-diagnostic](https://github.com/Tixul/RnD/tree/main/labs/2-colours/palette-bands-diagnostic/).

### 3.4 Horizontal scrolling

Free: rows do not move. The palettes of a row must serve its **whole** width (256 pixels for a
looping background), not only the 160 visible ones. For a wider map, new columns are streamed as
usual and must use the palettes of their row.

## 4. Bands With Fine Vertical Scrolling

*Status: console.*

Vertical scroll moves the row boundaries: with *s* the scroll value, the top row is
`r0 = s >> 3`, cut by `f = s & 7` lines, and boundaries fall on lines 8*k* − *f*. The interrupt
must follow. In each VBlank:

```c
R8(0x20) = 0x81;                 /* stop and clear Timer1, Timer0 keeps running        */
/* rows r0 and r0+1 -> their halves (parity of the row in the PICTURE), by ldirw       */
/* ISR source = row r0+2, ISR destination = the half used by r0                        */
R8(0x23) = (u8)(11 - f);         /* first interrupt: one line after row r0 has ended   */
R8(0x73) = 0x50;                 /* INTT1 level 5, INTT0 level 0, pending flags cleared */
R8(0x20) = 0x83;                 /* run                                                */
```

and the interrupt routine starts with `ldb (0x23),8` to return to one interrupt every 8 lines.

- **Use a single backdrop.** Line 151 has no H-blank signal
  ([Per-Line DMA §3](Per-Line-DMA.md)); when `f = 1` it is the first line of a new row, and a
  per-line backdrop cannot follow it.
- Measured on a 160×256 picture: 39 colours / 25.7 dB standard, **175 colours / 28.3 dB** with
  bands, **17.9 % CPU**. With the VBlank copies written in C it was 27.7 %.
- Taller maps: the hardware map wraps every 32 rows, so new rows need their tiles and their row
  index in the palette table.

Good for platformers and vertical shooters. Horizontal and vertical scrolling combine.

Lab: [palette-bands-vertical](https://github.com/Tixul/RnD/tree/main/labs/2-colours/palette-bands-vertical/).

## 5. A Shaded Sky or Sea Behind Everything

If the back plane is transparent somewhere, the backdrop `0x83E0` written per line by DMA gives a
smooth gradient for 3 % of the CPU, with no palette slot and no tile. It works very well alone;
just do not combine it with palette bands (§3.3).

## 6. Reloading Tiles per Row: Studied, Not Worth It

Reloading *N* tiles for each row (double-buffered) would raise the budget to about 447 + 17*N*
tiles. On a still 160×152 picture the best gain is +0.6 dB on two planes and +0.8 dB with bands,
for an estimated 15 to 30 % of the CPU plus throttled tile writes. The three-colours-per-cell
rule remains the limit. For maps larger than the screen, ordinary streaming in VBlank already does
the job.

## 7. The Time Axis: Two Images Alternating at 60 Hz

*Status: console: works, with a slight flicker.*

The LCD is slow and the eye averages two successive frames.

- **Alternating palettes.** A colour toggles between two neighbouring values: half steps, 31
  levels per component instead of 16, at the price of a palette copy per VBlank. Gain on a
  picture: +0.2 dB (16 palettes) to +0.4 dB (bands), and roughly twice as many perceived colours.
  Best use: **fades**, in 31 steps. Store `h >> 1` for even frames and `(h + 1) >> 1` for odd
  frames, for *h* from 0 to 30, as ready-made rows in ROM; VBlank copies one row with `ldirw`.
- **Alternating planes.** Toggling bit 7 of `0x8030` every frame shows the average of both planes.
  As a way to improve a full picture it brings nothing within 447 tiles (27.2 dB, the same as two
  fixed planes), with 19-26 % of pixels flickering strongly. As an **effect** it is excellent: a
  translucent ghost, mist, a pane of glass, for one register write per frame.
- For the ghost: the ghost lives in the front plane and moves by scrolling; the room is in the
  back plane. Three states: `0x80` (room in front: hidden), alternating (translucent), `0x00`
  (solid). **The room must use opaque colours 1-3 only**: colour 0 is transparent even in the
  front plane and would let the "hidden" ghost show through.
- Keep the difference between the two values small. One step is unobtrusive; opposite colours
  flash.
- A variant swaps the planes on alternate lines, inverted every frame, with a byte table to
  `0x8030` by DMA ([Per-Line DMA §7](Per-Line-DMA.md)).
- The same idea on a dither: a shadow whose pattern changes phase on every frame reads as an even
  veil ([Visual Effects §6.1](Visual-Effects.md#61-a-veil-instead-of-a-dither)).

Lab: [temporal-blend](https://github.com/Tixul/RnD/tree/main/labs/2-colours/temporal-blend/).

## 8. Fitting More Colour Combinations Into 16 Palettes

*Status: exact on the emulator; pure data preparation, no hardware risk.*

A two-colour pattern uses only two of the three opaque slots, so several patterns can share one
palette.

- **48 distinct colour pairs fit in 16 palettes**, which is the maximum since a palette offers
  three pairs. Construction: nine colours placed on a 3×3 grid; the 12 "lines" of that grid (rows,
  columns and wrapped diagonals) cover each of the 36 pairs exactly once, giving 12 palettes; four
  disjoint triplets give the 12 other pairs. The same glyph needs three index variants, for
  slots (1,2), (1,3) and (2,3): two extra tiles replace 32 extra palettes.
- **The number of colours is not a sufficient test.** All 45 pairs of *ten* colours need at least
  17 palettes: each colour must meet nine others, two per palette, so it appears in five palettes,
  and 50 occurrences do not fit in 48 slots.
- **One tile for two different drawings.** Two tiles can share one pattern under two palettes if,
  for some relative flip, their transparent masks are identical and the pairs (colour in A, colour
  in B) taken pixel by pixel take **at most three** distinct values. Give each pair an index; each
  palette lists its own component, repeats allowed.
- Reordering indices to share tiles is modest on real sprite banks: 191 → 190 patterns with the
  same three palettes, 186 with six. Run it when a bank is a few tiles too large.

Lab: [palette-packing](https://github.com/Tixul/RnD/tree/main/labs/2-colours/palette-packing/).

## 9. Choosing

| Need | Use |
|---|---|
| Gradient sky, fog, water | Per-line DMA, ~0 % |
| Rich background, no parallax | Two planes, 0 % |
| Very rich background, horizontal scroll | Two planes + bands, single backdrop, ~19 % |
| Rich vertical scroller | Bands with vertical phase, 18 % |
| Smooth fades | Alternating palettes, one copy per frame |
| Transparent ghost, mist | Alternating planes, 0 % |

## See Also

- [Per-Line DMA](Per-Line-DMA.md) — timers, latching, arming
- [Colors and Palettes](../03_Graphics/Colors-and-Palettes.md) — formats and constraints
- [Asset Pipeline](../06_Pipeline-and-Patterns/Asset-Pipeline.md) — converters
