# Visual Effects

> Pictures the hardware has no mode for: full-screen video, moving light, see-through shapes, a
> proportional font, shadows cast by walls or by clouds, terrain destroyed to the pixel. Each one is built from tiles, palettes and the map,
> with the heavy part prepared on the PC.

Status labels (*console*, *console, inside a mix*, *emulator only*) are defined in the
[Overview](Overview.md). Every effect here was checked pixel by pixel against an independent model.

---

## 1. Full-Screen Video From a Tile Codec

*Status: emulator only.*

Full-screen video (160 × 152) at 15 images a second with no bitmap mode: each image is a set of
tiles, map words and palettes. Lab: [tile-video](https://github.com/Tixul/RnD/tree/main/labs/10-effects/tile-video/).

**The encoder** (`encoder.py`, on the PC), for every image:

- 16 palettes of 3 colours per plane (k-means then Lloyd, starting from the previous image's
  palettes);
- tiles searched in all 4 flips among 448 places shared by the two planes;
- a new tile only takes a free place (neither on screen nor used by the image being built), the
  oldest first.

**The stream**: n tiles (place + 16 bytes), m map words (offset + word), 48 colours. 974 036 bytes for
360 images (24 s), stored in ROM from `0x220000`.

**The player** is only copies (`ldirw`). Image n is written into plane n & 1; in VBlank the plane
priority (`0x8030`) is swapped: a double buffer without tearing. The music stays on the Z80.

| Clip | Quality (PSNR) | New tiles per image |
|---|---|---|
| torus | 28.9 dB | 98 |
| fractal | 19.8 dB | 170 |
| journey | 36.5 dB | 5 |

Cost: 93 lines on average, 180 at worst per video image (out of 796) = 22.6 % of the main CPU at worst.
Checked over 1 580 images against the encoder's expected picture: no difference, images in order,
none late.

Traps: start with plane 2 in front (image 0 is written into plane 1); measure time in lines from the
VBlank (`0x8009` + 47, modulo 199), or the values make no sense.

## 2. Dynamic Lighting by Palette

*Status: emulator only.*

A wall and a door lit by a moving lantern without redrawing a tile. Lab:
[palette-lighting](https://github.com/Tixul/RnD/tree/main/labs/10-effects/palette-lighting/).

- **Tiles hold the orientation of the relief**: colour 0 = a transparent joint, 1 = slope towards
  the upper left, 2 = face, 3 = slope towards the lower right.
- **The 16 palettes of a plane are 16 light zones**: a k-means of the light triplets (upper-left
  slope, face, lower-right slope) over every cell-to-lantern offset (at a 2-pixel step). A 24 KB ROM
  table gives the zone of a cell for an offset, already shifted into the palette bits.
- Each VBlank: 128 colours copied from ROM (`ldirw`, one block per mode and level), then only the
  **high byte** of the 380 wall cells (plane 2) and 53 door cells (plane 1) is rewritten. No tile is
  ever flipped: a flipped relief would be lit backwards.
- The cell loop is generated unrolled (2 instructions per cell) and **copied to RAM**.

| Where the cell loop runs | Cost per image |
|---|---|
| ROM | 88 lines: overflows the VBlank, the writes land during the display |
| RAM, high byte only | 30 lines (36 at worst) when the lantern moves, 10 when it does not |

Checked over 2 970 images pixel by pixel: no difference.

Traps: `djnz` / `jr` are too short for an unrolled loop (use `jrl`); weak warm light rounds to an
olive tint, so green and blue are pulled down before rounding.

Limits: one moving light, 8-pixel steps. The same principle gives a day / night cycle (the sun mode
changes 6 colours an image).

## 3. True Transparency to the Pixel

*Status: emulator only; to confirm on a console: the margin is tight (12 wait loops at worst).*

The console cannot blend colours. Instead, under a shape, plane 1 (in front) shows **the scenery's own
pixels** with a **tinted palette**: plane 1 palette `4 t + k` = scenery palette `k` seen through tint
`t` (4 tints × 4 scenery palettes = 16). Lab:
[true-transparency](https://github.com/Tixul/RnD/tree/main/labs/10-effects/true-transparency/).

- A cell fully inside a shape = the scenery tile itself with the tinted palette.
- An edge cell = a composed tile: the scenery rows AND the 2-bit coverage of the shape; colour 0
  outside the shape, which is transparent.
- One cell has one palette, so two shapes never share a cell (each shape keeps its own band).

**Speed.** The coverage depends only on `((x0 + sx) & 7, y0 & 7)`. `generate.py` lists, for every
shape and every offset, its cells (offset, ready mask or FULL) with the **map address**
(`0x9000 + 2 × cell`) already computed. The assembler reads 5 bytes per cell and composes an edge tile
with 8 × (`ld` / `and` / `ld`); the map is written in the VBlank in 3-4 instructions per cell. Edge
tiles go into a double buffer of 2 × 182 tiles; the cell lists alternate, nothing is copied.

| Version | Frames per second |
|---|---|
| C only | 12 |
| C with per-offset tables | 30 |
| assembler composition loop | 47 |
| + map in the VBlank in assembler, ready addresses | 60, no frame lost |

Checked over 680 images (256 positions) pixel by pixel against `generate.py`'s composition.

Traps:

- cc900: `STINT[s] * 4 << 9` on a `u8` gives 0 (cast first);
- `dec 1,bc` does not set the flags: the following `jp nz` loops wrongly;
- a run of the emulator ends after line 152: read the shown-image variable **before** the run to know
  which image is drawn.

Next: overlapping shapes (priority per cell), animated shapes (masks per image), a light that
follows the player.

## 4. A Proportional Font With Kerning

*Status: emulator only.*

Letters 1 to 7 pixels wide, drawn to the pixel into a canvas of tiles: 118 characters fit in the
text box where the same letters at a fixed 8 pixels give 55 (× 2.1). Lab:
[proportional-font](https://github.com/Tixul/RnD/tree/main/labs/10-effects/proportional-font/).

- **Glyphs**: 12 rows (capital accents 0-1, capitals 2-8, lowercase 4-8, descenders 9-10, shadow 11).
  Ink = colour 3, shadow (1 right, 1 down) = colour 1.
- **The canvas** gives one tile to each cell of the box (18 × 6 = 108 tiles). Drawing is an OR over
  {0, 1, 3}, which is a max: the order of drawing does not matter, nothing has to be erased.
- Accented letters are composed (base + accent). French typography: a no-break space before
  `! ? : ;` and the closing guillemet, a typographic apostrophe.
- **Kerning**: for each pair, `generate.py` measures the gap between the right outline of the first
  letter and the left outline of the second (dilated by one row) and tightens by 0 to 2 pixels. The
  square table, 107 × 107 (11 KB), is read in constant time.
- **The console lays the text out**: at the start of a word it measures the word (kerning included)
  and breaks the line or the page, so any text works (names, numbers).
- Everything that touches the canvas runs in the VBlank: no tearing; the picture shows the state left
  by the last VBlank.

**Speed.** Glyphs are **pre-shifted** (8 shifts × 12 rows × 2 words, shadow included: 41 KB of ROM);
the assembler loop `ld / or (xhl) / ld / or (xhl+16)` runs only over the rows that are not empty.

| Work | Cost |
|---|---|
| one letter, plain C | 16 lines |
| one letter, pre-shifted + assembler | ~5 lines (15 at the start of a word) |
| clearing a page, C / assembler | 79 lines (more than the VBlank) / 14 lines |
| fast mode (A held): letters while under 20 lines | ~80 letters a second, VBlank ≤ 37 lines |

The loop costs ~100 cycles a row whether it writes video memory or not (the VBlank does not throttle
it), and copying it to internal RAM gains a single line: the number of instructions is what counts.

Checked over 7 280 images pixel by pixel against a model that replays the console's layout state
machine.

Traps: cc900 ignores `-S` together with `-c`; a test that wrote RAM at `0x4C00` overwrote the
program's variables (`0x4000-0x57FF`): use `0x6000` and above for scratch tests.

Next: two sizes, colour per word, a soft one-line scroll instead of turning the page, the same layout
for translations (font and kerning table generated from the text).

## 5. Cast Shadows and Fog of War

*Status: emulator only.*

A torch-lit dungeon seen from above: walls stop the light, the cells already seen stay a dim
grey-blue, braziers light their rooms. Plane 2 = the dungeon; each cell takes the palette of its
light level (16 palettes: 0 black, 1 "already seen", 2..15 torch). Only the high byte of the 380 map
words changes, in the VBlank. Lab: [cast-shadows](https://github.com/Tixul/RnD/tree/main/labs/10-effects/cast-shadows/).

**The ray tree** (`generate.py`). Each offset (dx, dy) within 8.75 cells gets **2 parents**: the cell
just before it on the segment from the torch, shifted by ± 0.3 cell across. Sorted by distance, the
parents are always done first. Seen = seen(parent 1) or seen(parent 2), through a parent that lets
light through.

- Offsets are **signed 16-bit indexes** into bordered buffers (38 × 37, walls all around): the CPU's
  signed `(xix + wa)` addressing does exactly that.
- Bit 0 of a cell = lets light through (fixed), bit 1 = seen this frame. An opaque cell never gets
  bit 1, so nothing has to be cleared.
- Light levels: 2 flickers × 64 torch positions inside its cell = 128 tables (31 KB of ROM). The
  braziers use the same tree, computed in advance. Fog of war: BASE = braziers, or 1 once explored.

**Speed.** One fused pass writes OUT = max(level, BASE) and marks the explored cells; OUT is a copy of
BASE beforehand (`ldirw`, 10 words per row).

| Version | Cost | Frames per second |
|---|---|---|
| tree pass, then a pass over the 380 cells | 189 lines | 30 |
| fused pass, radius 8 | at most 104 lines | 60, no frame lost |

Checked over 2 680 images (1 264 states) pixel by pixel against the exact model; walking with the
cross is tested against the walls.

Trap: a single 1 406-byte `ldir` (clearing the fog) delays the VBlank interrupt by ~38 lines; on the
bench one image already showed the next state. Short copies (10 words) gave no fault.

Next: enemies hidden outside the field of view (a sprite shows only if its cell is seen), two
torches, doors, coloured brazier light, a scrolling dungeon (sliding buffers).

## 6. Cloud Shadows That Follow the Relief

*Status: emulator only (every visible cell checked against a Python model).*

On a prerendered world ([Voxel Terrain §8](Voxel-Terrain.md#8-the-other-answer-precomputed-oblique-view)), the shadow
of a cloud must climb slopes and break on cliffs, not cut across them as a flat patch. Of three offline candidates
(ideal per pixel; a dither per 8 × 8 cell taken at the ground line seen at the middle of the cell; a flat dither),
the second follows the relief and fits the tiles.

- Plane 1 follows plane 2, shifted by the wind (an **even** number of pixels, so the dither stays on the ground's
  grid).
- Two tables per view in ROM: **GT**, the ground line seen at the middle of each 8-texel cell (16 KB, taken from the
  render: it follows slopes and cliffs), and **CL**, the cloud field laid on the ground (256 × 256 cells: nothing, edge
  25 %, core 50 %; 64 KB, rotated with the view so the same clouds return after a quarter turn).
  Cell = `TW[CL[(GT − wind_y) & 255][(X − wind_x) >> 3]]`. On flat ground the cell does not change as the wind
  passes (the plane offset makes the motion); on relief it changes slowly.
- Per frame: the new column or row of the 21 × 20 window plus **one refreshed row, in world order**; the row gives
  its turn when an edge is written or the frame is heavy (a cell waits ~40 frames at most). Take-off and quarter
  turns write all 420 cells at once.
- `ombres.asm` makes a cell in 9 instructions; the C part runs from a second fast RAM area (0x6000-0x67FF), copied
  at start. CL is aligned on 64 KB so the high half of `xwa` stays CL's and `w`, `a` are row and column.

Cost: median 8 scanlines, 95th percentile 10; about 35 % of the screen in shadow; in flight 30 lost frames instead
of 19 over 7 500.

Traps: the register index of `(xix+c)` / `(xiy+wa)` is **signed**: a cell index ≥ 128 read backwards (1.2 million wrong
cells on the bench); use a 32-bit address or a moving pointer. A rotating row counted relative to the window skips
one when the window moves: count it in the world. At take-off, set plane 1's scroll at once, or one frame shows the
shadow shifted. Lab: [cloud-shadows](https://github.com/Tixul/RnD/tree/main/labs/10-effects/cloud-shadows/).

### 6.1 A veil instead of a dither

The same lab tries a cheap translucency: the dither of the shadow **changes phase on every frame** (25 %: even / odd
rows; 50 %: checkerboard / inverse), so each pixel is dark one frame in two and the eye and the slow LCD blend it
into an even shade, as in the time-axis blending of [More Colours §7](More-Colours.md#7-the-time-axis-two-images-alternating-at-60-hz).
Cost: two tiles (16 words) rewritten in the VBlank, only when the phase changes; maps and benches unchanged. On a
console, the flicker of a strong contrast (darkest colour on light grass) is still to be judged; a lighter shadow
colour, or the veil on the core only, are the fallbacks.

## 7. Terrain Destroyed to the Pixel

*Status: emulator only (every explosion replayed by a Python model).*

A landscape that bombs carve to the pixel, as in artillery and lemming games, on a tile machine, scrolling at 60 fps.
1024 × 152 pixels of grass, earth, rock and caves (1 343 shared tiles, 6 palettes); colour 0 is transparent, colour 1
the darkest, used for the burnt rim. Plane 2 is the terrain; plane 1 holds mountains and clouds scrolling at half
speed, seen through the holes.

- **Fixed slots.** Every screen cell owns its tile slot in video RAM (22 columns × 19 rows = 418 slots, slot `1 + (x
  mod 22) × 19 + row`). A column entering the screen is copied from the ROM (shared tile) or from the pool.
- **Copy on write.** A byte per cell: 0 intact (ROM tile), 255 empty, otherwise its own tile in a RAM pool (254
  tiles, a stack of free ones). An explosion copies the ROM tile into the pool and carves it; an emptied cell gives
  its tile back. When the pool is full, new cells stay intact.
- **Carving by masks.** Per tile row, a hole mask (pixels with `|dx| ≤ isqrt(R² − dy²)`) and a rim mask up to `R + 2`;
  a 256-entry table spreads 8 pixels to 16 bits; hole: `w & ~mask`; rim: non-zero pixels become colour 1
  (`(n | n >> 1) & 0x5555`).
- **Spread over frames.** Explosions go into a queue and are carved cell by cell while the loop is under 150
  scanlines; the blast sprite hides the 2-3 frames. The order is fixed, so the model stays exact.
- `solid(x, y)` reads the pool or the ROM: bombs hit the ground to the pixel, marbles roll on it.

| Measure | Value |
|---|---|
| loop, median | 31 scanlines |
| loop with an explosion | median 96, worst 176 |
| first version (C, pixel by pixel) | explosion median 895 scanlines, 421 lost frames |
| spread version | 1 lost frame in 2 983 |

Trap (cc900): `a = cond ? unsigned_byte : -1` gives 255, not −1 (the type follows the byte): whole tile rows were
erased at the edge of the disc. Write `if` / `else`. Next steps: a larger terrain (cell states in bits), vertical
scrolling, falling earth, a two-player artillery game. Lab: [destructible-terrain](https://github.com/Tixul/RnD/tree/main/labs/10-effects/destructible-terrain/).

## See Also

- [Per-Line DMA](Per-Line-DMA.md) — per-line scroll and colour, used by the water reflection
- [More Colours](More-Colours.md) — palette bands, second plane as a colour layer
- [CPU and Memory Techniques](CPU-and-Memory-Techniques.md) — code in RAM, unrolled loops
- [Z80 Coprocessor](Z80-Coprocessor.md) — effects computed by the sound CPU
- [Voxel Terrain](Voxel-Terrain.md) — the prerendered world under the cloud shadows
