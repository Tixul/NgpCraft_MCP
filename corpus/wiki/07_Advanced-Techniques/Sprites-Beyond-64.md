# Sprites Beyond 64

> Showing more than 64 sprites: moving the whole sprite layer per line, reusing OAM entries
> during the frame, moving chained groups by their root, and drawing objects into a tile plane. What
> each method can promise, and what it cannot.

Status labels are defined in the [Overview](Overview.md). OAM format and chaining basics:
[Sprites and OAM](../03_Graphics/Sprites-and-OAM.md).

---

## 1. Choosing a Method

| Method | Shown in one frame | Restrictions | Status |
|---|---|---|---|
| Per-line sprite offset (`0x8020/21`) | 128 from 16 entries | the *whole* layer moves on those lines | console |
| Recycling entries with palettes | 160 | objects sorted by height, gaps between reuses | console |
| Moving chained groups by their root | 304 | groups repeat one animated shape | console |
| Bullets as tiles in a scroll plane | 112 bullets + 56 sprites, 30 fps | uses a plane, few colours | console |
| Software sprites merged in tiles | 48 free 8×8 + 64 sprites, 60 fps | one colour, 128×128 field | emulator only |
| Formation in a scroll plane | 512 motifs + 64 sprites, 60 fps | formation moves as one block | emulator only |

The per-line offset and the bullet plane are described in
[Sprites and OAM §12](../03_Graphics/Sprites-and-OAM.md) and
[Tilemaps and Scrolling §9](../03_Graphics/Tilemaps-and-Scrolling.md). This page covers the
others. No method creates 300 *independent* objects at the same height: the limit is always
64 entries for overlapping objects.

## 2. Recycling OAM Entries During the Frame

*Status: console.* An entry whose sprite has been fully displayed can be moved lower and shown
again. No empty horizontal band across the whole screen is needed: only **that entry** must be
idle.

Labs: [oam-slot-reuse](https://github.com/Tixul/RnD/tree/main/labs/7-sprites/oam-slot-reuse/), [sprite-recycling](https://github.com/Tixul/RnD/tree/main/labs/7-sprites/sprite-recycling/).

### 2.1 The planning model

Treat every resource (OAM entry, sprite palette) as having a **lifetime** in lines. With a guard
*g*:

```
release  = y_old + height + g        earliest line at which the resource may be rewritten
deadline = y_new - g - 1             latest line
```

- Sort objects by their first line and give them cyclically to *channels* (here: 4 entries + 1
  palette = one 16×16 object).
- Service lines are the raster interrupts. Always serve the task with the earliest deadline: for
  unit tasks with a release and a deadline this finds a schedule whenever one exists.
- Use a guard of 2 to 4 lines. The guard is a safety hypothesis, not a measured property of the
  video chip.
- Palettes are resources like any other: 32 different three-colour sets were shown with 8 palettes
  rotating. Tiles and attributes are left alone during display.

### 2.2 Write structures, not words

A generic "address, value" queue handled four words per interrupt. A 16×16 object needs four
position words and three colours, but its four positions derive from one:

```
p = x + 256*y      ->      p,  p + 8,  p + 2048,  p + 2056
```

(valid when the object does not wrap). One specialised routine performs the full transition in a
single interrupt:

| | Generic words | One command per object |
|---|---|---|
| Interrupts per frame | 42 | **24** |
| Interrupt cycles (sum) | 12 772 | **8 932** |
| Command stream | 756 bytes | 336 bytes |

The richer command also *accepts scenes the generic one refuses*, because a transition no longer
has to be spread over several service lines. Commands consumed once can be read straight from ROM:
the RAM copy was pure waste.

Result: 160 complete 8×8 placements (32 recycled 16×16 objects and 32 permanent sprites).

### 2.3 Practical rules

- `0x8000 = 0xC0` (HI.E), or nothing moves on a real console.
- Routines in RAM. The interrupt must preserve every register it touches.
- Player-controlled objects can break a precomputed plan: keep them in permanent entries, and
  recycle only waves with known trajectories, or check the plan each frame and drop an object when
  it does not fit.

## 3. Moving Chained Groups by Their Root

*Status: console.* With `H.ch` and `V.ch` set, an entry's position is relative to the previous one.
A fully chained group follows its first entry, the **root**. So:

- upload the group's *shape* (relative offsets) once per VBlank; it may be animated;
- during display, move **only the root** each time the group must appear again.

Two groups of 32 entries, roots moved 8 times: 5 × 32 + 4 × 32 + 16 = **304** visible placements.

| Mover | Raster bytes | Background work left |
|---|---|---|
| Interrupt copying 32 absolute positions | 512 | 210 |
| Interrupt writing one root word | 16 | 224 |
| Micro-DMA writing root words | 28 + 2 | **231** (+10 %) |

DMA version: channel 0 on INTT0 writes root A, channel 1 on INTT1 writes root B, one word each,
every 16 lines. When only one group must move, the other is rewritten with the same value. Two
interrupts per frame remain, to start and to stop.

- The root may be rewritten only **after the last line of all its children** and before the first
  line of the next appearance: for a 16-line group starting at *h*, between *h* + 20 and *h* + 27
  with a 4-line guard. The 8-line height of the root alone is not the criterion.
- Suited to repeated animated patterns: bullet curtains, debris, rain. Destroying one element of
  one appearance needs a mask and extra attribute writes; that was not built.
- Hot code for the shape upload: 453 bytes unrolled, or 59 bytes in a loop for only 2 % less
  background work. Prefer the loop when RAM is short.

Lab: [chained-roots](https://github.com/Tixul/RnD/tree/main/labs/7-sprites/chained-roots/).

## 4. Chaining to Publish Fewer Coordinates

*Status: emulator only for the ordering method; chaining itself is confirmed on console.*

Lab: [axis-chaining](https://github.com/Tixul/RnD/tree/main/labs/7-sprites/axis-chaining/).

### 4.1 One position per object

Give each multi-tile object fixed consecutive entries, chained. Its tiles and palettes change only
when the pose changes, and each frame writes **one** position. In a test shooter this cut sprite
drawing from 50-80 lines to about 20.

> **Hiding pitfall.** The usual "hide all sprites" loop (`Y = 160` everywhere) destroys the
> relative offsets of chained entries and scatters the object. Hide only the head of each chain.

### 4.2 Sharing axes between objects

If many objects combine a few horizontal and vertical movements (`x = bx + X[group]`,
`y = by + Y[group]`), two neighbours in OAM with the same X group have a constant X difference:
chain them on X only. Same for Y, independently.

Draw a graph: X groups on one side, Y groups on the other, each object is an edge. A path using every edge
once and always sharing an end with the previous edge (an Eulerian path) gives an order in which each
new object publishes **one** coordinate instead of two: 65 values instead of 128 for 64 objects,
which is the minimum.

Honest gain: position work fell from 2 706 to 1 968 cycles against the best unchained routine, only
about **0.8 % of the frame**. Sorting by X alone or Y alone was *worse* than doing nothing. Worth
it for a stable wave whose routine can be generated; not in general.

## 5. Software Sprites in a Tile Plane

*Status: emulator only.*

An 8×8 motif at any position touches at most 4 cells, and there are only 64 sub-cell phases. The
shifted fragments are precomputed (64 tiles for a dot, 81 for a 2×2 square, 225 for an 8×8 motif).
Where several fragments share a cell, their OR is built in RAM.

**How many merged tiles can be needed?** Let *F* be the number of non-empty fragments and *C* the
number of merged cells.

| Planes used | A cell is merged from | Bound |
|---|---|---|
| Two (the first two fragments take one plane each) | 3 fragments | `C ≤ F / 3` |
| One | 2 fragments | `C ≤ F / 2` |

64 motifs of 8×8 give `F ≤ 256`, so 85 merged tiles always suffice with two planes, whatever the
positions. This is a guarantee on memory, **not on speed**.

**Moving the grid.** The tile grid need not start at the screen origin: shift every object by
(gx, gy) and compensate with the scroll register. Averaged over the 64 origins, a square of side *s*
touches `(s + 7)² / 64` cells, so some origin satisfies `F ≤ N (s + 7)² / 64`: 225 instead of 256 for
64 motifs of 8×8, hence 112 merged tiles on a single plane. A histogram of positions modulo 8 finds
that origin without trial renderings. Stopping at the first origin that satisfies the bound costs less
than searching for the best (14 800 against 20 300 cycles).

Rates measured: 128 dots, 64 small squares or 48 motifs of 8×8 at 60 fps, along with 64 hardware
sprites; 64 motifs of 8×8 drop to 30 fps. Fragments identical to one already present are skipped,
since OR-ing twice changes nothing.

For real bullets, prefer the console-proven bullet plane
([Tilemaps and Scrolling §9](../03_Graphics/Tilemaps-and-Scrolling.md)).

Labs: [grid-origin](https://github.com/Tixul/RnD/tree/main/labs/7-sprites/grid-origin/), [software-sprites](https://github.com/Tixul/RnD/tree/main/labs/7-sprites/software-sprites/).

## 6. Factoring a Common Movement

*Status: emulator only.*

Write each position as `anchor + group movement + local movement`. Everything whose local movement
is zero can be merged once into a plane and moved by its scroll register, for any trajectory of the
group: line, sine, shake. Only the few objects that move *inside* the formation are repaired each
frame, at most 4 cells each:

1. restore **all** old cells, 2. then insert **all** new ones (this order handles overlaps),
3. skip everything when the local positions have not changed.

Cost follows the number of local movements, not the size of the formation: 512 motifs in two
formations plus 64 hardware sprites ran at 60 fps. Storing tiles once per flip class (H, V, HV) saved
3 to 43 % of the tiles, less as the scene gets denser.

Uses: invader-style formations, starfields, swarms, large bosses made of tiles.

Lab: [shared-motion](https://github.com/Tixul/RnD/tree/main/labs/7-sprites/shared-motion/).

## 7. Checklist

1. Can the objects live in a plane (formation, bullets)? Cheapest.
2. Do several objects repeat the same shape at different heights? Move roots.
3. Are the objects distinct but spread vertically? Recycle entries with a guard.
4. Is the effect global (reflection, bands of ships, wave)? Per-line offset.
5. Otherwise, reduce entries per object before anything else: chain, share, use planes for bosses.

## See Also

- [Sprites and OAM](../03_Graphics/Sprites-and-OAM.md) — format, chaining, per-line offset
- [Z80 Coprocessor §6](Z80-Coprocessor.md) — 63 bullets computed by the Z80
- [CPU and Memory Techniques](CPU-and-Memory-Techniques.md) — code in RAM, collision scheduling
