# Real-Time Rendering

> Rotation, scaling, a rotating perspective floor, filled and textured polygons, a ray-cast maze and a
> sector engine on a machine that has none of them in hardware. One addressing trick makes most of it
> possible; the rest is about writing fewer bytes.

Status labels are defined in the [Overview](Overview.md). Percentages are of the main CPU; a frame is
199 scanlines, 102 400 cycles.

---

## 1. The Addressing Trick

Store the texture in ROM, **one byte per texel, 256 bytes per row, aligned on 64 KB**. A texel address is
then three independent bytes:

```
bits 23..16 = bank of the texture      (constant)
bits 15..8  = integer part of v
bits  7..0  = integer part of u
```

With *u* and *v* in 8.8 fixed point, the address needs no multiplication and no addition, and the texture
wraps by itself. There is **no edge test** if the image is surrounded by transparent texels.

```asm
        ld    xwa,(0x6010)          ; once: upper word of XWA = texture bank
; per pixel, u in DE, v in HL, steps in IX and IZ
        ld    w,h                   ; v, integer part
        ld    a,d                   ; u, integer part
        ld    a,(xwa)               ; texel
        sll   2,b                   ; pack four 2-bit pixels per byte
        or    b,a
        add   de,ix                 ; u += du
        add   hl,iz                 ; v += dv
```

Seven instructions per pixel. The pixel byte order in a tile row matters: the **odd** byte holds
pixels 0-3.

**Data reads from the cartridge cost the same as RAM reads; code fetches do not.** So the texture stays in
ROM and the loop is copied to RAM. All figures below depend on it.

## 2. Rotating and Scaling a Sprite

*Status: console, inside a mix (a boss fight).*

A 32×32 object made of 16 hardware sprites; its 16 tiles are redrawn every frame by inverse sampling.
Per frame, from an angle and a scale:

```
c = cos(angle) * scale        s = sin(angle) * scale          (8.8 fixed point)
per pixel :  u += c,   v += s
per row   :  u -= s,   v += c      (row start, kept separately)
```

- **50.5 % at 60 fps** for 1 024 pixels, about 50 cycles each. 25 % at 30 fps; a 16×16 object at 60 fps about
  13 %.
- Kernel 258 bytes, copied to RAM. Draw in a RAM buffer (two of them), copy 256 bytes in VBlank with
  `ldirw`.
- A 256×128 texture limits how small the object can get before sampling leaves the texture. With
  **256×256** (64 KB) *v* covers its whole range, so the object can shrink to nothing.
- Free effects once this runs: spin speed, pulsing size, white flash by palette, arrival from far away.
- Draw only the part that turns. A fixed ring around a rotor belongs in ordinary tiles.
- The unrolled loop exceeds the ±127-byte reach of `jr` and `djnz`: use `jrl`, which stays relative, so
  the routine can be moved.

Lab: [sprite-rotation](https://github.com/Tixul/RnD/tree/main/labs/3-rendering/sprite-rotation/).

## 3. Scaling Only

*Status: console, inside a mix (a racing test).*

Without rotation *v* is constant along a row: **5 instructions per pixel**. Rows above and below the image are
cleared without sampling, so cost follows the visible size.

To keep two scaled opponents cheap:

- redraw **only when the size changes** (68 % of the redraws avoided); recompute the position every frame;
- at most **one redraw per frame**, the other keeps its size one frame longer. Worst case fell from 53 % to
  43 %; typical 18 to 38 % for two opponents;
- **freeze the target before drawing.** If VBlank changes the wanted size during a late draw, the object is
  recorded with the new size and shows the tiles of the old one. The bug appeared only when sound
  mixing was added and shifted the timing;
- clear the "ready" flag at the start of each draw.

Labs: [z80-road-rivals](https://github.com/Tixul/RnD/tree/main/labs/5-z80/z80-road-rivals/) (two scaled opponents), [full-mix-racer](https://github.com/Tixul/RnD/tree/main/labs/6-audio/full-mix-racer/) (the same, with the full mix).

## 4. A Rotating Perspective Floor ("Mode 7")

*Status: console, inside a mix (a racing test at 60 fps).*

Labs: [mode7-floor](https://github.com/Tixul/RnD/tree/main/labs/3-rendering/mode7-floor/), [mode7-fog](https://github.com/Tixul/RnD/tree/main/labs/3-rendering/mode7-fog/).

### 4.1 Principle

The floor is 160×64 pixels: 160 **unique** tiles. The CPU writes pixels into the tiles. It samples 32
rows, each shown on two screen lines.

- Distance of a row = camera height × focal length / (line − horizon). `(U0, V0, DU, DV)` is **precomputed in
  ROM for 256 headings × 32 rows**: 64 KB. The CPU only adds the camera position.
- Texels are stored **pre-doubled**: colour × 5 puts the same value in two neighbouring pixels, so four samples make
  a byte pair with one shift and one `or`.
- Sky and mountains are on the other plane and scroll with the heading.

First version: 30 fps at 75.65 %. Adding fog by per-line DMA (free, [Per-Line DMA §5](Per-Line-DMA.md)) and
Z80 music left 14 to 17 % for the game.

### 4.2 Level of detail

Fog hides the distance, so distant rows may be sampled more coarsely. In 4×2 blocks a second texture stores
each texel as colour × `0x55`, i.e. four identical pixels: one read is one byte written. With half the rows in
4×2, the time left for the game **doubled** (14 → 27 %), with hardly any visible loss.

Lab: [mode7-lod](https://github.com/Tixul/RnD/tree/main/labs/3-rendering/mode7-lod/).

### 4.3 Getting to a locked 60 fps

Each step was measured on the same scene:

1. **Draw directly into the hidden tile set.** Two sets of 160 tiles in video memory; VBlank rewrites 160 map
   entries to flip. No 2 560-byte copy, no RAM buffers. Writes during display are throttled (about 25 lines per
   frame), but a copy would cost more.
2. **Write words**, forming both bytes of a tile row before storing: half the accesses to throttled memory.
3. **Unrolled, generated code** with 8-bit displacements around a centred pointer (2.2 KB in RAM).
4. **u and v in one 32-bit register**: `XHL = v:u`, `XIX = dv:du`, a single addition per sample. The carry of *u*
   falls in the lowest fraction bit of *v*: an error of 1/256 texel.

   ```asm
        ld    w,qh                  ; v integer part (upper half of XHL)
        ld    a,h                   ; u integer part
        ld    b,(xwa)
        add   xhl,xix               ; both coordinates at once
   ```
5. **Three levels**: 2×2 near, 4×2 in the middle, 8×2 far.
6. Row state kept in registers between rows: 8 lines saved.

| Setting | Lines per frame (of 199) | Rate |
|---|---|---|
| Everything 2×2 | 204 | 30 fps |
| 16 rows in 4×2 | 150 | 60 fps |
| 20 in 4×2, 4 of them in 8×2 | 137 | 60 fps |
| 24 in 4×2, 8 of them in 8×2 | 123 | 60 fps |

**What broke 60 fps was the music**: the ring was refilled 50 bytes at a time every few frames, making some VBlanks
46 lines long. Capped at 10 bytes per frame, no frame was missed.

Lab: [mode7-60fps](https://github.com/Tixul/RnD/tree/main/labs/3-rendering/mode7-60fps/).

### 4.4 Lessons from a complete race at 60 fps

- **Draw the floor first**, right after VBlank, with the camera of the previous step, then run the game logic. Part
  of the floor is written during VBlank, unthrottled; a late game step no longer delays the flip. The price is one
  frame of input latency.
- **Predict, do not react.** Choose the level before drawing: end of the game step + cost of the level must fit.
  Return to a finer level only after 30 comfortable frames, or it flickers.
- **Prefiltered textures.** Far away a sample skips 3 to 20 texels: thin white borders and dashes hit or miss, and
  the distance swarms. Paint one texture per distance range (wider borders, no dashes, plain grass). Flicker in the
  background fell by 35 % for half a line per frame.
- **Two scales against repetition.** A 256×256 world wraps, so the camera saw copies of the track. Distant rows
  use a second map where one texel covers 2×2, with the track centred in a 512×512 world. The row table is already
  divided by two: no extra cycle.
- Pure white borders stay bright in the fog because the third palette colour is not in the per-line flow. A warm cream
  white blends better.
- Sprites are staged in a shadow table and copied **at the flip**, so cars stay in phase with the floor.
- Game logic in C copied to RAM: 33.1 → 27.1 lines per frame.

## 5. Filled Polygons Without Drawing a Pixel

*Status: console.*

The planes contain only long rows of flat colour with one vertical edge, and per-line DMA slides them.

```
plane 2, row for colours (a,b):  a a a a | b b b b      edge at x = 128 of the plane
plane 1, row for colour c:       (transparent) | c c c c
channel 0, 4 bytes/line -> 0x8032 : scroll X, Y of both planes
channel 1, 4 bytes/line -> 0x8002 : the window
```

- vertical scroll picks the colour pair, horizontal scroll places the edge to the pixel;
- the window gives the left and right silhouette, everything outside takes the background colour.

That makes **four edges per line, hence up to three faces of a convex solid** on each line: enough for a cube or a
pyramid, solid and shaded, at **60 fps**.

The CPU handles geometry only:

1. rotate and project the vertices; face visibility = sign of the *projected* area (rounded normals fail on grazing
   faces);
2. shade = palette colours;
3. cut the object into slices between vertex heights: within a slice the order of faces is constant, so each edge is a
   straight line;
4. an assembly kernel in RAM adds four slopes per line and writes 8 bytes. Slopes are written into its instructions.

Cost: 144 lines per frame on average, 204 at worst. The worst case exceeds a frame, so **three tables in a queue**
let light frames get ahead: no missed frame in 4 000. C only in the cartridge needed 909 lines.

Limits: 128 pixels wide at most; convex; three faces per line (a pyramid seen from steeply above shows four); both planes and
the window are taken, so everything else must be sprites. Mind the latching difference: scroll entries and window entries are
offset by one line ([Per-Line DMA §3](Per-Line-DMA.md)).

Lab: [raster-polygons](https://github.com/Tixul/RnD/tree/main/labs/3-rendering/raster-polygons/).

## 6. An Inside View: Corridor and Canyon

*Status: emulator only (two test games, byte-exact against a Python model).*

Turn the raster polygon around: put the camera **inside** a box-shaped corridor. Every line then has only **two
edges** (left wall | middle | right wall), one per plane:

```
plane 2, row v:  left wall colour | middle colour (palette 0, colour 2)     edge at 64, 128 or 192 px
plane 1, row v:  (transparent)    | right wall colour
channel 0 -> 0x8032 : scroll of both planes (places the two edges, picks the row)
channel 1 -> 0x8304 : one word per line = the MIDDLE colour of that line
```

- The **window stays fully open**, so **sprites are free everywhere**. With a solid object drawn by the window
  (§5), no sprite is visible outside its silhouette: the window clips sprites too.
- Channel 1, freed from the window, writes the middle colour on every line: ceiling beams and floor sleepers
  that scroll towards the player, distance fog, or, with the far colour set to a pale haze instead of black,
  an open **sky gradient** above a striped sand floor (a canyon). The colours come from a precomputed ROM block
  indexed by distance band, stripe phase and line, copied with `ldirw`.
- The four corridor edges all pass through the vanishing point; each frame is cut into three zones (ceiling,
  far wall band, floor), each zone into sub-intervals where every edge is either clamped (0 or 160) or live.
  Cut **exactly** at the first line where an edge leaves the table range: a cut rounded towards zero left one
  live line outside the table (22 positions in 173 250).
- Curves: slide the vanishing point. Moving the camera half as much as the player ship gives a good parallax.

Cost on the main CPU: about 104 lines per frame for the tables in C + assembly kernel, ~50 once the Z80 writes
the scroll table ([Z80 Coprocessor §10](Z80-Coprocessor.md)).

Games: [GALERIE](https://github.com/Tixul/RnD/tree/main/games/galerie/) (the corridor), [SILLAGE](https://github.com/Tixul/RnD/tree/main/games/sillage/) (the canyon).

## 7. 3D Actors Drawn Into Sprites

*Status: emulator only (8 000 actor images byte-exact against the Python twin).*

Rocks, gems, enemy fighters and mines are **polygon models** drawn every frame into a square of sprite tiles:

1. rotate the vertices (two angles, 8-bit sine table, 16-bit products), orthographic projection: a model fits
   in ±60, the canvas scale is `rad * 4` in 8.8;
2. for each face whose rotated normal points to the camera (`nz < 0`), a light level 1..3 from the rotated
   normal, then a filled triangle in assembly;
3. the canvas is a column layout: tile = row + 4 × column, so a 32-pixel column is 64 contiguous bytes and a
   triangle row is one or two 16-bit writes with left/right masks (tables in RAM). Slopes and end values are
   patched into the kernel instructions; there is no clipping, models are built to fit.

**Far and near.** Small sizes (8 and 16 px) are **precomputed** by the same code in Python (16 headings × 8
tilts per model, ~230 KB of ROM) and copied. Large sizes (24 and 32 px) are drawn in real time.

**One recalculation per buffer.** A large actor without a valid image is drawn at once; otherwise only the
**oldest** image is redrawn, the others copy their previous image (VRAM to VRAM) and only move. Rotation then
runs at 30, 15 or 10 fps with 1, 2 or 3 large actors, movement stays at 30. Skip the redraw when model, angles
and size are those of the kept image (an enemy flying straight). A second redraw may be done only if enough
lines remain before the buffer's deadline (next even VBlank, plus one buffer if another one is already waiting).

**Non-convex models.** A model is a list of **convex parts**; parts are drawn from the farthest to the nearest
(rotated part centre, stable insertion sort), faces culled inside each part. A flat wing is two back-to-back
triangles. A part flagged *dark* (metal) always takes the darkest shade.

Measured cost of one real-time actor at 24 px: rock ~140 lines, fighter (5 parts) ~150, mine with four long
spikes 222 (long thin triangles cover many rows: keep such models precomputed).

Games: [GALERIE](https://github.com/Tixul/RnD/tree/main/games/galerie/) (rocks and gems), [SILLAGE](https://github.com/Tixul/RnD/tree/main/games/sillage/) (fighters, mines).

## 8. A Turning Showcase Model on a Title Screen

*Status: emulator only.*

A 96 × 72 ship turning on itself costs **no 3D at run time**:

- 96 images of a full turn are rendered offline from the game model, with a **per-pixel depth buffer** (sorting
  faces by mean depth puts the engine ring in front of the hull when seen nose-on), a grazing light for two clear
  tones and a one-pixel outline: 108 tiles × 96 images = 162 KB of ROM;
- three tile sets, one per queued buffer, and three regions in the map of plane 1 placed so that two regions are
  never visible together (rows 0 / 16 / 0, columns 0 / 0 / 16 for a 12 × 9 tile picture);
- each frame copies one image (864 words) into the set of the buffer being built; VBlank shows a region by
  **changing the scroll of plane 1 only**. Plane 2 holds a sky in 17 palette bands. No DMA, no raster.

Game: [SILLAGE](https://github.com/Tixul/RnD/tree/main/games/sillage/) (the ship on the title screen).

## 9. Keeping a 3D Shooter at 30 fps

*Status: emulator only (0 missed frame in 3 × 3 000 frames of random play and the full test).*

Budget: one buffer every two frames = 398 lines. First attempt: 43 missed frames in 700. What fixed it:

| Change | Effect |
|---|---|
| Z80 writes the per-line scroll table | corridor 104 → ~50 lines |
| **One game step per frame** (speeds given per 30 fps frame) instead of two | logic in cartridge C: 118 → 53 lines |
| At most one *forced* real-time redraw per buffer, others shown precomputed for one more buffer | removes the worst spikes |
| Redraw only images at least two buffers old, never an unchanged one | average actor cost halved |
| Real-time actors capped at 24 px (9 sprites instead of 16) | less fill, more sprites left |
| Spiky models always precomputed | −250 lines when one comes close |
| 8 objects instead of 10 | the object loop in C was 68 lines spread over the whole function |

Profile per function first (emulator instruction records + breakpoint on the frame function): the guess was
"the actors", the largest single item was the game logic running twice from the cartridge.

Games: [GALERIE](https://github.com/Tixul/RnD/tree/main/games/galerie/), [SILLAGE](https://github.com/Tixul/RnD/tree/main/games/sillage/).

## 10. Vector Lines Into Tiles Taken on Demand

*Status: console (smooth with 4 objects; every image pixel-exact against a Python twin in the emulator).*

Wireframe objects in the style of the vector arcade machines, drawn segment by segment (Bresenham) by the main
CPU. No sprite, one plane:

- the object area is 20 × 17 cells of plane 1; an **empty cell stays on tile 0**. The first pixel that falls in a
  cell takes the next tile of a pool, clears it and records its VRAM address in a cell table in RAM (17 rows of 32
  words); a list keeps which cell took each tile;
- **two pools** (tiles 1-215 and 216-430): the next image is drawn into the hidden pool. In the VBlank the map words
  of the new image's cells are written and those of the old image cleared, **from the allocation lists**: no scan
  of the map, at most 25 lines;
- the line kernel is **generated** (3 KB) and copied to RAM: four families (x-major up and down, y-major left and
  right), eight pixel positions unrolled per tile byte. In x-major lines the pixels of one byte gather in a
  register and the byte is written once (one OR per byte instead of one per pixel); the entry point is taken from
  a table; the minor step and the change of cell sit outside the unrolled body, reached by short jumps;
- geometry in assembly: two-axis rotation with 8-bit products from a 320-step sine table, perspective from a table
  of reciprocals, about 700 cycles per vertex. The counters are drawn with a **vector font** by the same kernel
  at start-up.

| Scene | Edges | Pixels | Cost (lines) | Images per second |
|---|---|---|---|---|
| 1 cube | 12 | 307 | 73 | 60 |
| 2 objects | 24 | 613 | 157 | 60 |
| 4 objects | 65 | 1 396 | 347 | 30 |
| large icosahedron | 30 | 1 038 | 231 | 30 |
| 2 objects, kernel in C | 24 | 606 | 1 016 | 10 |

**Ceiling at 60 fps: about 2 small objects, 25-30 edges, 600-700 pixels.** A steady 30 fps (one image every two
frames, thanks to the two pools) looks smooth for wireframe: 4 objects were found smooth on a console. Where the
time goes: 22-27 cycles per pixel in x-major lines, 33-36 in y-major, ~500 to start a segment, 200-250 per tile
taken. The large icosahedron went from 880 lines to 601 by calling the kernel **at its RAM address** (it had been
copied but was still called in the cartridge: nothing breaks, it is just twice as slow), then to 225 by unrolling.

Next steps not taken: start data computed once per vertex (edges share vertices), rotation by product tables,
pure 2D shapes (no geometry), short debris lines.

Lab: [vector-lines](https://github.com/Tixul/RnD/tree/main/labs/3-rendering/vector-lines/).

## 11. A Ray-Cast Maze

*Status: emulator only (every image checked against a Python twin).*

A maze in the style of the first-person shooters of the early 1990s: textured walls, the full width of the screen,
no tearing, a locked 30 fps. View 160 × 96 (lines 28-123), **40 rays of 4 pixels**, a 32 × 32 maze, 4 textures of
16 × 16 in 3 colours, 16 palettes (2 tints × 2 faces × 4 fog levels, chosen per tile by the nearest ray).

- **Double buffer on the two planes.** Each plane owns 20 × 12 tiles (480 in all). The plane being drawn is
  scrolled onto empty rows of its own map; the VBlank swaps the two scroll values. Nothing is copied.
- **One ray is one byte per tile row** (4 equal pixels); the 12 tiles of a column follow each other, so the next
  screen line is `+2`. The two rays of a tile column are **one word per line**; a wall centred on the horizon is
  5 segments (zeros, the taller ray alone, both, the taller alone, zeros).
- **Ceiling and floor cost nothing**: empty map cells point to tile 0, and the backdrop colour is changed on every
  line by micro-DMA (Timer0 → channel 0 → `0x83E0`, see [Per-Line DMA](Per-Line-DMA.md)).
- **The ray**: grid stepping (DDA) with the camera-plane method (ray *i* = direction + *i* × step: no trigonometry,
  no fish-eye correction), `65536 / r` from a table, and **one 8-byte record per distance** (top of wall, fog,
  first texel, texel step): no division in the frame.
- Everything hot is assembly in RAM (`ray.asm`, 0x5E8 bytes). The TLCS-900/H gives access to the **high halves of
  the 32-bit registers** (`qh`, `qa`, `qbc`...): with `xhl = left << 16 | right` the two rays advance their texel
  in one addition, read by `ld w,(xiy+qh)` / `ld a,(xiy+h)`. The index register is signed: aim at the middle of
  the 256-byte block (+128). A near wall (two equal rays) reads once per line; loops unrolled by 8.

| Version | Lines per image |
|---|---|
| first draft in C | 640 |
| all assembly, in RAM | median 334 (demo), 357 against the walls, peak 398 |

Split: rays ~105, preparation ~35, drawing ~190. The drawing cost follows the **instruction bytes fetched** (the
prefetch queue), not the instruction count; a taken jump empties the queue. Over 7 200 frames the demo shows 3 570
images at 30 fps and 13 at 20.

Traps: the VBlank starts after line `WBA.V + WSI.V`, so a 96-line window moved it to line 124 (the gradient shifted
by 24 lines): keep the window full screen. The DMA parameters must not share RAM with ray records. `asm900` refuses
`dl` and `pl` as labels (they are condition codes). `ld bc,0` leaves the top of `xbc`: use `ld xbc,0` for a pointer.
Lab: [raycaster](https://github.com/Tixul/RnD/tree/main/labs/9-3d-engines/raycaster/).

## 12. Objects in the Maze

*Status: emulator only.*

Scaled objects hidden by the walls, without hardware sprites (16 objects up to 160 × 96): they are drawn **into the
wall tile columns**. Four flying eyes wander (two animation frames), six barrels and six braziers stand at the end
of the dead ends (solid, they block no passage).

1. Projection in assembly: `d = dx cos + dy sin`, `l = dy cos − dx sin`; kept when `96 ≤ d < 8190` and `|l| ≤ d`;
   width `98304 / d`, centre `320 + 485 l / d`; the height and vertical step come **from the wall table at distance
   d** (an object is as tall as a wall); sorted far to near by insertion.
2. A word per tile column, bit *k* = object *k*: the cost follows the width of the objects.
3. Per column, the walls first, then each object, ray by ray, **only if it is nearer than that ray's wall** (the
   wall distance is the depth buffer), only on the **opaque rows** of its texture column (a table gives the first
   and last), transparent texels skipped. The object's palette goes only on the tile rows it wrote.

| Scene | Lines per image |
|---|---|
| no object in view | ~400 |
| an object at 0.75 cell | 500-560 (20 fps) |
| an eye against the camera | ~690 |

Demo over 7 200 frames: 1 668 images at 30 fps, 1 271 at 20. **Known defect**: one palette per 8 × 8 tile, so the
wall pixels of a tile touched by an object take the object's colours. Trap: `dec` / `jr nz` on a count of 0 makes
256 turns (0 objects = 256 objects). Lab: [raycaster-objects](https://github.com/Tixul/RnD/tree/main/labs/9-3d-engines/raycaster-objects/).

## 13. Sliding Doors

*Status: emulator only.*

A thin wall in the middle of its cell that slides into the side wall, the corridor seen through the opening. Twelve
metal doors open when the camera is in their cell or the next one and close behind; they block until nearly open.

- Map byte `0x80 | orientation << 6 | number`. **The grid stepping does not change**: at a hit, `cp (xbc),128`
  detects a door cell; the door plane lies at the entry distance plus half a step. If the ray leaves the cell
  first, or passes through the opening, stepping goes on; otherwise it hits texture 9 with the column `hit point −
  opening`, the same computation as a wall with a shifted coordinate. A wall hit just after a door cell takes the
  frame texture.
- The opening values are copied with the objects (one `ldirw` of 56 words).
- Two gains found on the way, valid for the two previous labs: `sra 4` inline instead of a subroutine (80 calls per
  image, −6 lines), objects 12 cells away or more on one axis not projected (−8 lines). The 30 fps threshold is
  398 lines and the demo median was 407: 30 fps images went from 651 to 1 786 over 7 200 frames.

Lab: [raycaster-doors](https://github.com/Tixul/RnD/tree/main/labs/9-3d-engines/raycaster-doors/).

## 14. Textured Polygons

*Status: emulator only.*

A die (6 faces of 16 × 16, lit and shaded versions = 12 textures) turning on three axes, drawn by the main CPU in
80 columns of 2 pixels × 96 lines into the tiles of the hidden plane (two planes swapped in the VBlank, as in §11).

- Three rotated axes (9 products in 1.14), the 8 corners are sums of ± axes; projection in ×16 fixed point; a face
  is visible when its cross product is positive.
- Per face, the four edges fill **top/bottom tables** (y, u, v per column) by quotient and remainder carried from
  column to column (Bresenham): the exact division of the model, without a division per column. Then one
  **vertical span** per column, affine texture: u and v in one 32-bit register, texel `(qd & 0xF0) | d`, the nibble
  ORed into the cleared tile.
- Only the tile rectangle of the cube is cleared and put back into the map.

| Step | Lines per image |
|---|---|
| first version | 530 (15-20 fps) |
| edges without division | −45 |
| 3 axes instead of 8 rotated corners | −12 |
| 32-bit clear, map by increments | −14 |
| span in registers, unrolled ×2 with displacements | −50 |
| result | median 354: 72 % of the images at 30 fps, the rest at 20 |

What is left (107 lines) is the texel loop, 8 instructions per line of 2 pixels; going further needs pre-masked
textures (3 KB more RAM). Traps: `ld wa,...` overwrites `a` (three bugs); a label and `db` on one line is a syntax
error; `rb1`-`rb4` are register names. Lab: [textured-cube](https://github.com/Tixul/RnD/tree/main/labs/9-3d-engines/textured-cube/).

## 15. A Sector Engine, and a Game on It

*Status: emulator only (every image checked against a Python twin).*

An original engine in the style of Doom and Build: **convex sectors** with their own floor and ceiling heights,
joined by **portals**; stairs, a window with sill and lintel, a pillar, a pit, slanted walls. View 160 × 96 in the
tiles of the hidden plane (swap as in §11). It became a complete game in five levels:
[SECTEURS](https://github.com/Tixul/RnD/tree/main/games/secteurs/).

**Walls.** `render()` walks a queue of sectors, each with a window of columns `[xa, xb)`. Vertices are rotated once
per image; walls facing the camera are clipped to the near plane z = 16; `iz = 2^18 / z`, screen x `= 640 + 5 ×
iz >> 11`. A portal queues its neighbour with the window of its **true** projection. Per column, `iz` and `u·iz`
are interpolated exactly (quotient and remainder); the four heights are `768 − (K × iz >> 10)` with `K = (h − eye)
× 5`, one multiplication each. Each column keeps a **window of lines**: a solid wall closes it, a portal draws its
upper and lower steps and narrows it. Default detail: 40 columns of 4 pixels, one texel = one byte, 3 instructions
per line; a near wall reads one texel per 2 lines. Textures live in ROM, **one 256-byte page per texture column**
(64 texels repeated 4 times): `ld a,(xhl)` plus `add c,e / adc l,d`, 8 cycles instead of 17.7 for an indexed read,
and the texture wraps at 64 by itself.

**Floors.** Visplanes and spans, as in Doom: each drawn column hands its floor lines to a plane (height, light; a
new plane when the column is taken and not adjacent; 8 at most). After the walls the planes become spans; per span
`z = 512 H / dy`, four multiplications for U0, V0, dU, dV; the texel loop is four byte additions (U, V in 8.8, the
ROM address `0x24+level : v << 8 | u`, a 64 × 64 texture that wraps without a mask), unrolled ×4. The tile body is
colour 0, so the **per-line gradient** (DMA) gives the stone its colour and its distance fog without touching the
palette shared with the walls. Cost ~200 lines per image.

**Light and moving parts.** Per-sector light plus three distance thresholds on `iz` select one of **four texture
sets in ROM** (colours shifted towards dark): zero cycles in the line loop. Animated sector effects (rotating
beacon over 8 sectors, pulse, flicker) recompute the sector lights each step from a list of the animated sectors
only. **Doors** are sectors whose ceiling lives in RAM; **lifts** are sectors whose floor lives in RAM. Wall records
(18 bytes each) are precomputed per level in ROM.

**Showing the image early.** Outside the view lines both planes show only empty rows, so the plane swap is done **as
soon as the beam leaves the view**, not at the VBlank; 600 swaps checked outside the view. The game logic runs while
waiting.

**The game.** Five levels (keys, locked doors, lifts, a pit, an exit), four enemy kinds, pickups, two weapons, sounds
on the Z80, title, death and end screens. Enemies are scaled sprites hidden by a per-column table of events (depth,
top, bottom, three per column, the third reserved for the solid wall at the back). With enemies the frame went from
~60 to 528 lines of game logic; it was brought back to ~240:

- *point in sector* and *where does this move lead* in assembly in RAM (two 16-bit multiplications per wall);
- a **16-entry cache** of that second query, emptied when a door, a lift or the level changes;
- the object loop in assembly, the per-object work split into small C functions (cc900 keeps the locals of small
  functions in registers, those of big ones on the stack), and bounded to the last used slot;
- the "sector seen" set tested byte by byte.

Both changes were proven by running the old and new code side by side on every call (11 400 object steps, 111 000
cache queries, no difference).

| Measure (default detail) | Value |
|---|---|
| walls, median | ~550 lines when walking, ~780 in the demo (15-20 fps) |
| texture from ROM pages | 8 cycles per texel instead of 17.7 |
| one visited column | ~1 400 cycles |
| floor | ~200 lines per image |

Traps: polygons must be clockwise. The camera exactly on a portal (zero cross product) gives an empty view. cc900
calls `C9H_mulls` / `C9H_divls`, which must be supplied (result in `XHL`), and `C9H_mullu` (from `(u32) × u16`, or
`&array[n]` on a large struct) is absent. **cc900 compiles `(s32)dx * v / d` with `v`, `d` unsigned 16-bit as a
signed multiply followed by an UNSIGNED division**: wrong whenever `dx < 0` (enemies could only move right and
down); compute on the absolute value and restore the sign. `asm900` refuses `rc1`, `dw`, `dp`, `divs` as labels;
`ld a,(..)` after `ld wa,..` loses `w`. The end of a 4 Mbit chip is the save area: the ROM stays at 512 KB, so only
three light levels are stored.

## 16. Choosing

| Wanted | Technique | Cost |
|---|---|---|
| Fast arcade road, much game logic | [Road on the Z80](Z80-Coprocessor.md) | ≤ 2.4 % |
| Free turning on a flat map | Mode 7 with levels of detail | 60-75 % |
| Relief | [Voxel terrain](Voxel-Terrain.md) | 75-95 %, 20-30 fps |
| One spinning, zooming object | Sprite rotation | 13-50 % |
| Rotating solid, title, ship | Raster polygons | ~70 %, both planes |
| Flying inside a corridor or canyon, 3D enemies | Inside view + 3D actors in sprites (+ Z80 scroll table) | 30 fps, ~100 % of a 2-frame buffer |
| A showcase model on a title screen | Precomputed turn, regions switched by scroll | one copy per frame |
| Wireframe objects, vector style | Lines into tiles taken on demand, two pools | 2 objects at 60 fps, 4 at 30 |
| First-person maze, textured walls | Ray casting, double buffer on the two planes | ~340 lines, 30 fps |
| Rooms at several heights, stairs, windows | Sector engine with portals and visplanes | 550-1 070 lines, 15-20 fps |
| A textured solid | Spans with edges by Bresenham | ~350 lines, 20-30 fps |

## See Also

- [CPU and Memory Techniques](CPU-and-Memory-Techniques.md) — running code from RAM, compiler traps
- [Per-Line DMA](Per-Line-DMA.md) — fog, window, scroll tables
- [Pseudo-3D Road](../03_Graphics/Pseudo-3D-Road.md)
