# Voxel Terrain

> Flying over a real relief, with occluded enemies, on a 6 MHz CPU without framebuffer. How one ray per column becomes
> affordable, how to hold a fixed frame rate, and why the first versions were hard to read.

**Status.** The engine of §1 to §4 is *console*: the version with a boss, Z80 particles and music was confirmed on hardware. The
readability work (§5), the flying-trials engine (§6), the textured relief and its walking variant (§7) and the walking diorama (§8.1), the larger and turning worlds (§8.4-8.5) are *emulator only* so far; the oblique view (§8) and the seaplane over the diorama (§8.2-8.3) work on a console. Labels are defined in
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

Lab: [voxel-flight](https://github.com/Tixul/RnD/tree/main/labs/4-voxel/voxel-flight/).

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

Lab: [voxel-mix](https://github.com/Tixul/RnD/tree/main/labs/4-voxel/voxel-mix/).

## 4. Objects in the Relief

**Clipping an enemy by the mountains.** While drawing, point the stack at a buffer: each column pushes the height reached at five
distances. For an object at distance *d*, resume from the nearest stored value and recompute only the few samples left to *d*. This gives, per column, the first visible line. The
image (13 sizes in ROM) is then cut column by column in RAM and uploaded at the flip.

- One object = chained sprites, one position to write.
- A 48-pixel boss reuses the slots of three enemies.
- Explosion sparks are moved by the Z80, which also hides them: the main CPU sends the terrain height of the 40 columns once per explosion.
- Status bar on the same plane as distant clouds: the **DMA-end interrupt** of the backdrop flow resets the scroll at the right line. No extra
  timer.

Lab: [voxel-combat](https://github.com/Tixul/RnD/tree/main/labs/4-voxel/voxel-combat/).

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

Lab: [voxel-worlds](https://github.com/Tixul/RnD/tree/main/labs/4-voxel/voxel-worlds/).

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

Lab: [voxel-readable](https://github.com/Tixul/RnD/tree/main/labs/4-voxel/voxel-readable/).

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

Lab: [voxel-textured](https://github.com/Tixul/RnD/tree/main/labs/4-voxel/voxel-textured/).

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

### 7.2 A Lower Horizon to Walk In

*Emulator only.* The same engine with the camera of a walker: 12 units above the feet, 14 cells behind, a character seen from the back.

- Close to the ground, the horizon at line 40 left too little room for the distance. **Moving the horizon down to line 62** was a single constant; the
  step tables are regenerated from it and the distant islands gain the space.
- A **painted panorama** behind only 8 to 10 near samples was tried and abandoned: it looked worse than the real distant islands.
- The character uses the sprite slots and tiles of the map it replaces (21 sprites at most, 3 layers). It is always drawn in front: there is no occlusion by the relief in this engine.
- Walking: one step of 2 cells is climbed by itself, a jump clears 5, there is no water. The goals are placed by a breadth-first search on the height map so that every one can be reached on foot.

The picture stays at 20 fps; near rock is still made of large blocks.

Lab: [voxel-horizon](https://github.com/Tixul/RnD/tree/main/labs/4-voxel/voxel-horizon/).

## 8. The Other Answer: Precomputed Oblique View

*Console.* If turning is not needed, project the relief **offline** (oblique view, cliff faces, cast shadows), cut it into tiles, and let the hardware scroll it.

- **60 fps, CPU almost free**, best readability of all.
- A height map stays available for the game: the shadow of the helicopter follows the ground and moves away with altitude.
- Eight directions of movement, no rotation.

For most projects this is the right first choice.

Lab: [voxel-oblique](https://github.com/Tixul/RnD/tree/main/labs/4-voxel/voxel-oblique/).

### 8.1 The Diorama: a Prerendered World to Live In

*Emulator only.* The oblique view pushed to its end, on the model of the GBA port of *Tony Hawk's Pro Skater 2*: a prerendered 3/4 scenery, plus a height map for the game.

**Offline (Python).** The relief is rendered once: sun, cast shadows, outlines, cliff faces with a rim, cracks and a foot, foam on the shores, trees and houses drawn into the picture
with their depth. The camera looks at the ground at **0.42** (screen line = 0.42 × y − height): 0.64 showed too much of the tops, 0.28 hid too much. The picture is cut into 8×8 tiles,
3 colours + a backdrop forced common to the 16 palettes; about **12,700 unique tiles** (≈ 200 KB) for a 1024 × 1024-pixel torus. Rock and earth use **four** shades each (the darkest shared):
two equal shades in a ramp give flat patches, a fourth costs no palette.

**On the console.** The scenery is streamed like §8: 21 × 20 tile slots, one column and/or one row per frame in VBlank, never a row **and** a column in the same frame. The CPU no longer
draws the world; its time goes to what lives in it.

**What is really 3D** is a 256 × 256 height map (bit 7 = wall): ground under the feet, cliffs that block, jumps, falls, a shadow laid on the ground, and **occlusion to the pixel**:

- an `OCC` table (256 depths × 1056 columns, the torus width plus a margin) gives, for an object standing at depth *g* in screen column *x*, the first screen line hidden by the scenery in front of it;
- the object's tiles are masked against it in assembly, and the hidden pixels become a **dark silhouette** (a fourth "union" layer drawn in colour 1) so the player never loses the character;
- the masking routine exits at once when nothing is hidden: then the tiles are copied straight from ROM to video memory. Only hidden frames cost CPU;
- the same table hides crystals, the plane's shadow and the chimney smoke (one `OCC` read per house, its column precomputed).

**Cost.** Hot code in RAM (5 KB at `0x4400`); median frame 60 to 100 lines of drawing, worst around 130, at 60 fps. Proof on the emulator: the masked tiles recomputed in Python equal video memory on every
compared frame (about 4,000 per run, several seeds, including ~1,800 frames where the actor is partly hidden).

**Making the masking cheap** (worst frame 163 → 130 lines, a hidden plane 60 → 44):

- store the accumulated masks **complemented**: a pixel row becomes `src AND ~e`, and with 32-bit registers one `and` covers two rows
  (`ld xwa,(xix+)` / `and xwa,(xhl+)` / `ld (xde+),xwa`); the silhouette layer recovers `e` with one `xor 0xffffffff`;
- take each column's 2-bit mask from a table and walk the mask pointer from tile to tile instead of recomputing it;
- a **dithered shadow does not need pixel occlusion**: one table read in the middle of each of its tiles, shown when the upper half is
  visible. Laid on the relief it touches, it always took the full masking path: 15 lines for 2 tiles, now 3.

**Life on the other planes**, almost free:

- the second plane, in front of the scenery, carries a **cloud** lit in three tones and its **dithered shadow** on the ground (one pixel in two in the darkest shade). Its scroll follows the ground,
  so the shadow stays put while the cloud drifts with the wind; it comes back three times in four when it leaves the screen. 29 tiles;
- **chimney smoke**: three puffs per house from age tables (position, tile, height per age), three houses at most on screen, four tiles;
- **water that breathes without a single tile**: the generator finds the palette slots holding the foam and ripple colour; VBlank cycles that colour every 16 frames (3 writes).

Video memory ends full (512 of 512 tiles): 420 for the streamed scenery, the rest shared by the actor, the HUD, the cloud and the smoke.

Lab: [voxel-diorama](https://github.com/Tixul/RnD/tree/main/labs/4-voxel/voxel-diorama/).

### 8.2 A Plane over the Diorama

*Console* (the best-looking voxel result on hardware so far). The walker replaced by a seaplane, on a world rendered by the same program with a more tilted camera (0.34 instead of 0.42) and a relief 1.4 times higher.

- **Sprite from a 3D mock-up.** A concept image is redrawn by a small model of ellipsoids and boxes, lit by its normals and projected **with the world's own projection** (line = 0.34 × y − z):
  16 headings × 3 bank angles × 2 propeller frames = 96 frames of 24 × 24 (3 × 3 tiles, 3 layers + masks, 640 bytes each). Going from 24 × 32 to 24 × 24 cut the masking cost by a quarter.
- **Altitude is real.** The shadow is laid on the relief under the plane (it climbs the terraces); flying low, the plane passes **behind** cliffs; touching the relief is a crash; on water a seaplane floats and lands.
- **Heading** 0..255 with 64-direction speed tables; the depth component is scaled by the same 0.34. The D-pad gives the direction to turn to.
- **A relief that reads.** At 0.42 and the original height, the terraces read as flat stripes. Of four offline renders of one area (as is, higher ground lighter, a lower sun, relief × 1.4), the lower sun barely helped (its shadows drown in four tones); × 1.4 changed everything, and lightening the higher ground helps read the levels. The height is raised **after** the materials are chosen, so meadows, rocks and snow stay put. Peaks reach ~207 px, so the height map uses all 8 bits. Tilting the camera to 0.34 makes the massifs stand up; 0.28 crushed the ground too much. Changing the depth of the world also changes the map, because the periodic noise is drawn on a grid that depends on it.
- **Damped turns.** The turn speed ramps up and slows down near the heading, and the path follows the heading with inertia (1/8 of the gap per frame): the plane turns, then the land scrolls the new way. A lag on the camera's lead alone was tried first: the camera overshot and came back.
- **Camera** at half the plane's height, at most 50 pixels under it, whatever the relief below (centring between the plane and the ground made it slide ~50 pixels at every cliff), with about 30 pixels of lead in the direction of flight: without it the next goal appeared one second too late. The ceiling, 120 pixels over the ground, keeps the shadow on the screen.
- **High clouds on the second plane.** SCR1 was nearly empty. Four clouds scroll at 1.25 × the ground; the world's sprites go between the two planes (they pass under the clouds), the HUD in front. The clouds sit where SCR1 is not seen at scroll 0,0, so menus never show them and they are written once (writing them at take-off cost a frame). One scroll per plane: these clouds cannot have a shadow on the ground; OPTION brings back the low cloud and its shadow for comparison.
- **Compiler trap:** a signed byte table times a constant (`DXT[i] * 20`) is computed on 8 bits; 24 × 20 overflows. Cast to 16 bits first.
- **Heavy frames**: if drawing took more than 118 lines, the camera waits before crossing a tile boundary (up to 3 frames), so a tile row and a fully masked plane never land in the same frame.
- **HUD on fixed sprites**: an altimeter of six sprites that never change plus three moving marks (plane, ground under it, target height); rings as one 8 × 16 tile mirrored, with their own shadow; a counter and a clock in sprites, rewritten only when they change.

Lab: [voxel-seaplane](https://github.com/Tixul/RnD/tree/main/labs/4-voxel/voxel-seaplane/).

### 8.3 Changing Screens without a Lost Frame

Menus and result screens first cost 2 to 4 lost frames each (26 over a full demonstration), and a black frame at every take-off. All of it went away with five rules:

1. **Do not reload what you can glide to.** Outside the flight, the camera slides back towards the starting point (at most 7 pixels per frame, never a row and a column in the same frame); the
   menu sways around it. Starting a flight reloads the whole world only if the camera is still more than 48 pixels away; otherwise the flight camera finishes the trip.
2. **Write a text screen over several frames.** One line per frame (8 steps); it reads as a small reveal effect.
3. **Change a plane's content in the VBlank that changes its scroll.** The cloud block written at once, while the scroll was still that of the previous screen, showed in the wrong place for one frame.
4. **Cut cleanly.** Sprites follow one frame late (they are sent in VBlank) while plane writes show at once: clear the old screen's sprites at the moment its text is cleared.
5. **Keep VBlank work cheap.** Clearing 160 map cells and rewriting the 80-cell cloud from code in ROM inside VBlank took about 90 lines; doing the clearing in the main loop and only the cloud in VBlank fits.

Also: do any one-time lookup (here, finding 21 letters in the font) before the screen is switched on.

### 8.4 A World Eight Times Larger

*Emulator only.* The seaplane world went from 1024 × 1024 to 4096 × 2048 pixels, same game, in a 4 MB ROM.

- **Measure first.** 84 % of the cells have a tile of their own (grain, grass, foam); mirrors save 1.5 %, zlib 30 %:
  these tiles do not compress, about 215 KB per 1024 × 1024 pixels. That is the real wall. The occlusion table is
  264 KB for the same area, heights 64 KB, map and palettes 48 KB. The walker's paths (useless to a plane) were
  dropped. Scrolling has no limit: it was already streamed.
- **The world program takes a size factor**: noise at a constant feature size, houses ×F². At F = 1 it gives back
  the original ROM to the byte (tiles, map, heights, occlusion). The console code uses masks and shifts as macros;
  map and height indexes become 32-bit.
- **Occlusion compressed** from 2.06 MB to 789 KB: the gap between neighbouring columns lies within −7..+7 99.4 % of
  the time (0: 63 %, ±1: 23 %), coded on 2 bits per column plus nibbles, with an entry point every 64 columns;
  decoded in fast RAM, the shadow reuses the plane's decoding. Tiles take 17 bits (102 816 tiles, 1.6 MB, the second
  chip). The world need not be square.
- **Timing trap**: the smoke of the chimneys went through all 161 houses every frame, 36 lines, 6 % of frames lost.
  Houses filed by cells of 256 pixels, 4 cells under the camera: 7 lines.

A bench compares, on every frame, the 21 × 20 cells under the camera (map and tiles in video RAM) with the generated
world; in a "tour" mode the plane is pushed in a serpentine over the whole surface: 12 959 frames, 100 % of the cells
seen, none wrong. Drawing median 66 lines, worst 114. **Eight times is the ceiling of a 4 MB ROM**: both chips are full.
Lab: [voxel-giant-diorama](https://github.com/Tixul/RnD/tree/main/labs/4-voxel/voxel-giant-diorama/).

### 8.5 A Diorama That Turns by Quarters

*Emulator only.* The same game in a world seen from four angles: the **same ground rendered four times** on the PC
(rotated by 90° each), OPTION turns by a quarter, the plane keeps its place and its true heading.

- The ground must be **square and isotropic** (2048 × 2048 texels; the earlier 1024 × 3012 stretched ground would
  have changed shape when turning), and the camera a power of 2 (0.25: views of 2048 × 512, masks); relief × 0.74
  to keep the look. Four views take 2 MB (about 15 000 tiles and 97 KB of occlusion each).
- The turn happens in the VBlank: palettes to black **and** sprites cleared, `(x, 4g) → (4g, N − x)`, heading −64,
  420 tiles reloaded, about 5 black frames. Traps found by the bench: the breathing water, animated in VBlank, lit
  its colours again in the black; blacking out outside the VBlank gives a half-black frame; changing the view
  before the black gives one frame where the old and new views are mixed. The crystal mask does not depend on the
  camera and was kept, with its animation staggered: 71 lost frames down to 5.

Benches: scenery without a fault over 14 quarter turns (demo) and 20 (pad), plane masking 9 673 frames exact,
crystals 1 797 exact. Lab: [voxel-turning-diorama](https://github.com/Tixul/RnD/tree/main/labs/4-voxel/voxel-turning-diorama/).

## 9. Budget Summary

| Resource | Use |
|---|---|
| Video tiles | 480 of 512 for two pictures; everything else must fit in 32 tiles, or the view is reduced to 88 lines |
| RAM | thresholds 4-6.5 KB, kernel 2.2-2.7 KB: nearly all of it |
| ROM | 128-192 KB per world, more with precomputed waves |
| DMA | channels 0 and 1 (per-line colours); channel 2 free for samples |
| Z80 | music, particles |
| CPU | 75 % (30 fps engine) to 95 % (20 fps engines) |

The precomputed diorama of §8.1 needs something else entirely: all 512 tiles (420 streamed), 5 KB of hot code in RAM, a 2 MB ROM, no timer and no DMA; the Z80 plays the music. The larger worlds of §8.4-8.5 fill a 4 MB ROM.

## 10. Traps

- Cancelling a ray with a special value must take later operations into account: a "0 = stop" height went through the altitude subtraction and gave 161 wrong pictures. Use `cam - 128`.
- A copy routine with fixed RAM parameters must not be shared by VBlank and the main program.
- Hygiene of the bench: run complete demonstrations. The endless loop of §7 never showed in short tests.
- When sprite slots are shared, restore their **palette** as well as their tile.
- With the Toshiba compiler an `unsigned char` read from a table and multiplied by a constant is computed on **8 bits** (`row * 64` wrapped): text lines were not cleared. Cast to 16 bits first (see [Build Toolchain](../02_CPU-and-Toolchain/Build-Toolchain.md) §8.1b).
- Font tiles are opaque (dark background): a clock of 8-pixel glyphs placed 5 pixels apart lets the colon cover the left edge of the next digit, and a 0 reads as a 3. Draw the digits first (in front) or space them by 8.
- A bench that compares the actor's tiles must skip menus and result screens, where the same tiles hold the font, and the blink after a crash, where the actor is drawn off-screen on purpose.
- When the number of uploads per frame drops to 0 at a mode change, the first frame of the next mode can lose its uploads: VBlank should copy the larger of the new and previous counts.

## See Also

- [Real-Time Rendering](Realtime-Rendering.md) — addressing trick, mode 7
- [Per-Line DMA](Per-Line-DMA.md) — gradients, fog, free water
- [CPU and Memory Techniques](CPU-and-Memory-Techniques.md) — code in RAM, idioms
