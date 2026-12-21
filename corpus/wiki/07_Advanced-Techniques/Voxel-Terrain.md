# Voxel Terrain

> Flying over a real relief, with occluded enemies, on a 6 MHz CPU without framebuffer. How one ray per column becomes
> affordable, how to hold a fixed frame rate, and why the first versions were hard to read.

**Status.** The engine of §1 to §4 is *console*: the version with a boss, Z80 particles and music was confirmed on hardware. The
readability work (§5), the flying-trials engine (§6), the textured relief (§7) and the oblique view (§8) are *emulator only* so far. Labels are defined in
the [Overview](Overview.md).

The principle is that of *Comanche* (NovaLogic, 1992): a height map, one ray per screen column, painted from near to far. Everything
below is about doing it on this machine.

---

## 1. World and Screen

- World: 256×256 cells that wrap, one byte of height and one byte of shade per cell, 64 KB each, aligned. The address is `bank : v : u`, as in
  [Real-Time Rendering §1](Realtime-Rendering.md).
- Screen: 40 columns of 4 pixels over about 90 lines. Four identical pixels are one byte of a tile row.
- A ray takes about 30 samples with a **growing step** (2 cells near, then 4, then 8).
- A sample is visible only if it projects above everything already drawn in its column. Then the gap is filled with its shade.
- Rate: a fixed 30 fps, i.e. two frames (398 lines) per picture. Average cost 260 to 310 lines, 383 at worst.

## 2. Making a Ray Cheap

### 2.1 Thresholds instead of projection

Most samples are hidden, so do not project them. For each possible height already reached on screen (one row per line), RAM holds **the terrain height to
exceed at each distance**. A hidden sample costs one comparison:

```asm
        add   xhl,xix               ; advance along the ray (u and v together)
        ld    w,qh
        ld    a,h
        ld    b,(xwa)               ; terrain height, from ROM
        sub   b,CAM                 ; immediate patched when the altitude changes
        cp    b,(xiz+k)             ; threshold for sample k, row of the current top
        jr    ule,hidden
```

A visible sample reads the projection table in ROM, which returns directly the **address of the next threshold row**. No multiplication
anywhere. The thresholds take 4 to 6.5 KB of RAM depending on the layout.

### 2.2 Filling a column

- Tiles are numbered **down the columns**, so a screen column is a run of evenly spaced bytes.
- One unrolled series of stores covers the full height. It is entered at the new top and stopped by a `ret` written over the store of the old top, then
  restored.
- Each threshold row also holds a `jp` to its own entry point, so that `call xiz+n` lands in the right place.

### 2.3 Everything the hardware can give

- **Flip in one write.** Both pictures sit one above the other in the plane; changing picture = changing the vertical scroll.
- **Free water.** Water is the transparent colour: the backdrop, recoloured per line by DMA, shows through. Switching between ready-made
  tables makes the sea shimmer or turns it into lava, with zero computation.
- **Haze.** The second DMA channel recolours the ground shades per line.
- **Sky**: only the lines left by the previous picture of the same tile set are erased.
- **Fades** between levels: point the DMA at darker tables.
- **Light is data.** Night, dawn or Mars on the same relief are other colour tables in ROM, 0 cycles.
- **Reflections**: the same distant tiles, flipped vertically.

### 2.4 Near columns by pairs

Closer than 24 cells, two neighbouring columns look at nearly the same cell. One ray serves both, with 16-bit stores; they separate further on. Worst case: 437 → 397
lines.

## 3. Holding the Frame Rate

1. **Adaptive view distance** in steps (140, 108, 76, 56 cells…).
2. Reacting to the last picture oscillates: reopening a slice of distance can cost 95 lines. **Remember what each slice cost** and reopen it only when
   it fits. After a cut wait about 20 pictures.
3. **A clock inside the kernel**: half-way through the columns read the current line; if the picture will be late, stop the remaining
   rays early. Rarely used, but it removes the last missed frames.
4. Both are needed. The clock alone was *worse* (40 missed frames against 1 over 32 sessions), because expensive columns are often the last ones.
5. **Constant distance beats maximum distance.** Players notice mountains appearing and disappearing more than they value a few extra cells.
6. Hot C (sprites, particles) in RAM: 28 → 7 lines per frame.

## 4. Objects in the Relief

**Clipping an enemy by the mountains.** While drawing, point the stack at a buffer: each column pushes the height reached at five
distances. For an object at distance *d*, resume from the nearest stored value and recompute only the few samples left to *d*. This gives, per column, the first visible line. The
image (13 sizes in ROM) is then cut column by column in RAM and uploaded at the flip.

- One object = chained sprites, one position to write.
- A 48-pixel boss reuses the slots of three enemies.
- Explosion sparks are moved by the Z80, which also hides them: the main CPU sends the terrain height of the 40 columns once per explosion.
- Status bar on the same plane as distant clouds: the **DMA-end interrupt** of the backdrop flow resets the scroll at the right line. No extra
  timer.

## 5. Making It Readable

*Emulator only.* The first console feedback was: it works, but it looks like noise with big pixels. The causes, and the cures:

| Problem | Cause | Cure |
|---|---|---|
| Bar-code cliffs | ray step (8 cells) longer than the wall (2-4) | spread the wall shade over the plateau behind it, by the length of the step |
| Swarming | dithering | solid shades: one per orientation (lit wall, shaded wall, ground) |
| Staircase edges of 4-8 pixels | one height per column | store edges as a **list** (height, shade); join edges of neighbouring columns separating the same shades with a **sloped mask** |
| Speckles | isolated map cells | majority filter on the map |
| Popping | view distance changing all the time | fixed distance |

Also: columns whose lower part is already correct in the hidden tile set are not redrawn (24 lines saved). Contours become accurate to the pixel while the computation stays at 40
columns.

**One material per world.** The hardware recolours *screen lines*, not materials: snow close to the camera turned green because it used the colours of the bottom
lines. With a single material (canyon, moon, volcano, city) all three colours serve light and the per-line gradient reads as haze.

## 6. A Material Engine for Calm Flight

*Emulator only.* A second engine, for flying trials at a locked **20 fps**, starts from the opposite priority: understand the scene at first glance.

- **High camera, set back**: you see the *tops* of shapes.
- The map holds a **material** (three light levels × two families); 0 = water.
- Each 8×8 cell chooses one of 16 palettes = family × 8 distance bands: distance fades the relief, cell by cell.
- 23 samples per ray; a distant sample is kept only if it adds at least 2 lines; the distant map is simplified by majority.

**Put materials that touch in the same palette family.** A cell has one palette. With grass and sand in different families every beach showed green or brown teeth. Grouping
"forest, grass, sand" and "rock, light rock, white" cut the wrongly coloured area **from 9.1 % to 3.2 %**, and was faster since there were fewer bands to paint. This rule is valid for any
tile background.

**60 Hz turning at 20 fps.** Between two pictures shift the whole plane by the scroll register, by the difference between the true heading and the drawn heading (the
"reprojection" of VR headsets). An extra column on each side, a mirrored copy, covers the uncovered edge. Attached sprites shift too. Cost: 2 to 3 lines per frame. The step per
frame went from 0,0,4 to 1,1,2 pixels. It corrects rotation only: a per-line shift to imitate *forward* motion was worse than nothing (16.2 % of pixels changing at each new picture instead of
12.6 %).

**Waves in perspective**: backdrop tables for 4 views × 18 heights × 16 phases, 276 KB of ROM, read by the DMA at 60 Hz.

**Detail = small objects, not patterns.** Speckle in flat areas is glued to the screen while the ground moves, like a wire mesh. Trees, houses, lighthouses, boats drawn as sprites work much
better:

- world cut in 16×16-cell blocks, two objects per block at most; for 32 headings × 4 quarter positions the visible blocks are **listed offline from near to far**: no sort, and when sprites run out
  the farthest are dropped;
- projection in assembly: 6 multiplications and a `131072 / z` table, about one line per object;
- occlusion: one or two ray tests per picture, results cached; a new object appears only after its test;
- limit density when *building* the map (10 objects per 3×3 blocks).

Tried and rejected: strata following altitude, chequered fields (one cell in two is sampled, which gives random blocks), ink lines above shapes, fringes at borders (a comb at mid-distance).

## 7. Textured Relief

*Emulator only, very recent.* The ray now gives the **shape** alone. Between two visible hits, every **screen line** reads its own texel at the position interpolated along the ray. One texture byte is a ready-made
pattern of 4 pixels: the grain is per pixel and stays attached to the ground.

```asm
; per line, 34 cycles
        add   xhl,xde               ; interpolated ground position
        ld    w,qh
        ld    a,h
        ld    b,(xwa)               ; 4 pixels of texture
        ld    (-xiy:2),b            ; previous line of the column
```

What made it affordable (700-960 lines at first, 440-570 at the end, out of 597 at 20 fps):

- **15 samples per ray instead of 23**: the texture hides the loss of shape. This was the largest gain;
- step per line read from a ROM table: no multiplication except for runs above 20 lines;
- water is an erase, distances beyond 50 cells are plain, the very near reads once per two lines;
- three **register banks** (ray, run, palettes): nothing pushed on the stack;
- a ray stops when nothing further can exceed the summit;
- if a picture is too expensive, distant runs of 2 lines become plain in the next one.

World: heights 256×256, texture 512×512 per island (four 64 KB pages) with sea on the seams, so no run on land changes page.

### 7.1 Distant Mountains

At first everything beyond 50 cells was plain: flat vertical facets, crests in stair steps, green squares inside the rock. Three changes fixed most of it:

- **a far map with the light already painted in**: 256×256 bytes per island (slopes in sun and shade, snow, gullies), read line by line exactly like the near ground. Its 12-cell steps fit the step tables that exist already;
- **sloped crests**: once the picture is drawn, a step of 2 to 23 lines between two neighbouring columns receives a triangle cut in the bytes of the higher column (read tile memory, AND with a mask), so the texture continues by itself. About 25 lines per picture;
- **a separate palette family for the far ground**: a whole massif is mineral, no tile on its sides turns green. No cost.

It was paid for by reading one texel for two lines on one more sample, by unrolling, and by a better brake. Lessons on the brake:

- drop the **short** runs first. A tall face costs little per line and it is what the player looks at; cutting by distance made the big faces striped again;
- decide **half way through the picture by prediction** (cost of the previous picture plus the drift so far) rather than with a fixed threshold: 148 switches fell to 26 over the same flight;
- an event known to be expensive (sparks, a landing) must warn the brake **before** the picture is drawn.

Remaining defects: palette borders in 8-pixel squares, far ground still plain when the picture is heavy, 4-pixel columns, stair-stepped coastlines. A run above 80 lines (wall against the camera) needs an explicit line count, or the kernel never ends.

## 8. The Other Answer: Precomputed Oblique View

*Emulator only.* If turning is not needed, project the relief **offline** (oblique view, cliff faces, cast shadows), cut it into tiles, and let the hardware scroll it.

- **60 fps, CPU almost free**, best readability of all.
- A height map stays available for the game: the shadow of the helicopter follows the ground and moves away with altitude.
- Eight directions of movement, no rotation.

For most projects this is the right first choice.

## 9. Budget Summary

| Resource | Use |
|---|---|
| Video tiles | 480 of 512 for two pictures; everything else must fit in 32 tiles, or the view is reduced to 88 lines |
| RAM | thresholds 4-6.5 KB, kernel 2.2-2.7 KB: nearly all of it |
| ROM | 128-192 KB per world, more with precomputed waves |
| DMA | channels 0 and 1 (per-line colours); channel 2 free for samples |
| Z80 | music, particles |
| CPU | 75 % (30 fps engine) to 95 % (20 fps engines) |

## 10. Traps

- Cancelling a ray with a special value must take later operations into account: a "0 = stop" height went through the altitude subtraction and gave 161 wrong pictures. Use `cam - 128`.
- A copy routine with fixed RAM parameters must not be shared by VBlank and the main program.
- Hygiene of the bench: run complete demonstrations. The endless loop of §7 never showed in short tests.
- When sprite slots are shared, restore their **palette** as well as their tile.

## See Also

- [Real-Time Rendering](Realtime-Rendering.md) — addressing trick, mode 7
- [Per-Line DMA](Per-Line-DMA.md) — gradients, fog, free water
- [CPU and Memory Techniques](CPU-and-Memory-Techniques.md) — code in RAM, idioms
