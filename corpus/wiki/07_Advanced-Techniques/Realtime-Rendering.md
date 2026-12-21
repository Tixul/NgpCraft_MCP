# Real-Time Rendering

> Rotation, scaling, a rotating perspective floor and filled polygons on a machine that has none of
> them in hardware. One addressing trick makes most of it possible; the rest is about writing fewer
> bytes.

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

## 4. A Rotating Perspective Floor ("Mode 7")

*Status: console, inside a mix (a racing test at 60 fps).*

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

## 6. Choosing

| Wanted | Technique | Cost |
|---|---|---|
| Fast arcade road, much game logic | [Road on the Z80](Z80-Coprocessor.md) | ≤ 2.4 % |
| Free turning on a flat map | Mode 7 with levels of detail | 60-75 % |
| Relief | [Voxel terrain](Voxel-Terrain.md) | 75-95 %, 20-30 fps |
| One spinning, zooming object | Sprite rotation | 13-50 % |
| Rotating solid, title, ship | Raster polygons | ~70 %, both planes |

## See Also

- [CPU and Memory Techniques](CPU-and-Memory-Techniques.md) — running code from RAM, compiler traps
- [Per-Line DMA](Per-Line-DMA.md) — fog, window, scroll tables
- [Pseudo-3D Road](../03_Graphics/Pseudo-3D-Road.md)
