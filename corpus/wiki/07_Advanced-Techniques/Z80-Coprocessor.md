# The Z80 as a Coprocessor

> With the music baked into a tiny player, the Z80 is about 97 % idle. It cannot see the video
> chip or the cartridge, but the main CPU's micro-DMA can read its RAM. This page covers what it can
> compute, how to share the work without glitches, and how to keep it on time.

Prerequisite: [Audio §11](../04_Audio/Audio.md) (ultralight player, first raster coprocessor).
Status labels are defined in the [Overview](Overview.md).

---

## 1. What It Has Been Used For

| Job | Main CPU, done in C | Main CPU, Z80 doing it | Z80 load | Status |
|---|---|---|---|---|
| Per-line wave, road, magnifier | 31-48 % | ~0 | 35-43 % | console |
| Lantern mask (window per line) | 13 % (assembly) | 5.5 % | ~76 % | console, inside a mix |
| Shortest paths to the player | 42.6 % for 15 maps/s | ~0 for **44 maps/s** | the rest | console, inside a mix |
| 63 bullets: movement, collision, OAM table | 65.7 % | one 252-byte copy | ~64 % | console, inside a mix |
| Full arcade road (curves, hills, stripes) | n/a | ≤ 2.4 % | 57 % avg, 70 % worst | console, inside a mix |
| Particles over a rendered landscape | n/a | one table copy | light | console, inside a mix |
| Scroll table of a 3D corridor | ~104 lines per buffer | ~50 | ~34 % with music | emulator only |

Fair comparison: the C reference runs from the cartridge and is slow. Hand-written assembly copied
to RAM would be several times faster than that C. The point is that work on the Z80 is **free for
the main CPU**.

The Z80 cannot replace the main CPU for texture work: it does not see the ROM, and 4 KB cannot
hold a texture.

## 2. Contract Between the Two Processors

```
main CPU, VBlank:  1. read the Z80's READY flag       (which buffer is finished)
                   2. write parameters, then the frame tick LAST
                   3. arm the micro-DMA on the finished buffer (before line 198)
                   4. refill the music ring
Z80, forever:      wait for the tick -> play one frame of music -> compute -> publish READY
```

- **The music goes first**, right after the tick. The tick must reach the Z80 at the start of
  VBlank, before any copy; written later, heavy frames are split across two.
- **Read READY first.** If it is read at the end of VBlank, a fast Z80 may already have finished the
  *next* table: the effect is then one frame early, at random.
- **Double buffer** for a table read by the DMA. **Triple buffer** (READY / ACK) when production is
  slower or irregular: the main CPU says which one it reads, the Z80 always writes the third.
- **Parameters are single bytes**, or a group followed by a sequence number written last. A 16-bit
  value written while the Z80 reads it can be torn.
- **The result is shown one frame late**, since the Z80 starts after receiving the position. Hold
  the sprites back by one frame so that the light and the hero move together.
- Constant bytes (window entries, OAM attributes) are preloaded in the image sent to the Z80. It
  then writes only what changes.
- Clear Z80 RAM before loading and initialise every variable: on hardware it is random at power-on.
- Accesses to Z80 RAM briefly suspend the Z80. Copy with `ldirw`, do not poll.

## 3. Staying on Time

- **One heavy job at a time.** Measure free time by counting turns of the Z80's wait loop, and
  count missed ticks. "It looks right" hides missed frames.
- **Check the tick between small pieces of work.** One `ldir` of 418 bytes was enough to push the
  music into the next frame. Background jobs (paths) test the tick after each cell.
- **The stack is the fastest reader.** `pop hl` reads two bytes in 10 cycles. With interrupts
  disabled on the Z80, point SP at a table and pop it.
- **Self-modifying code** replaces per-item tests: write the sign (`neg` or `nop nop`), an amplitude
  (a jump over 0-3 shifts) or a position into the instructions once per frame.
- Erase only what the same buffer had lit two frames earlier.
- Move decisions to the main CPU when they are per *frame*, keep the Z80 for what is per *line* or per
  *object*.

## 4. A Mask Computed by the Z80

The Z80 fills the 152 × 4-byte window table of [Per-Line DMA §6](Per-Line-DMA.md) in its own RAM; micro-DMA
channel 0 copies it to `0x8002` line by line. The main CPU gives a centre and a radius.

**Any convex shape.** Store, for each line of the shape, its left and right edges relative to the
centre with a bias of 128:

```
x0 = cx + left[i]  - 128
x1 = cx + right[i] - 128          -> clamp to 0..160;  x1 <= x0 means a closed line
```

Everything stays in 8 bits plus a carry. The main CPU cuts the shape into one or two segments
(first line, count, table address, direction). Up/down symmetry is obtained by reading a segment
backwards; the left/right mirror is a second table (about 100 bytes, cheaper than mirroring each
line). A halo plus a cone of light in seven variants took 560 bytes and about 160 Z80 cycles
per line.

First attempt, all decisions made per line on the Z80: 149 missed frames in one session. With
the segments prepared by the main CPU: none.

## 5. Path Finding

A breadth-first search starts at the player's cell and writes in each floor cell the direction that leads
back to the player. An enemy reaching the centre of a cell reads **one byte**: that is its whole
artificial intelligence, whatever the number of enemies.

- Map 22 × 19 including a border of walls, so there is no edge test.
- The search queue is the Z80 stack area: a cell is read with `pop hl`; a null high byte ends the
  queue. About 345 Z80 cycles per cell, music included.
- 44 complete maps per second for 202 cells; one every four frames is plenty. Spare capacity can
  compute a second map (flight, path to an object).
- Smaller rooms (12 × 10) refresh 100 to 120 times per second even along with the music and a
  light mask, in 704 bytes of program.
- Loading walls: no division in the loop. A version with 120 divisions lost a frame per room.

## 6. Bullet Engine

The Z80 keeps 63 bullets in 8.8 fixed point, kills those leaving the screen, creates new ones from
an emitter (spiral, fan, ring), tests each against the player, and **writes the sprite table in OAM format**
(tile, attribute, x, y) in its RAM. The main CPU copies it in VBlank.

- `|dx| < 3 and |dy| < 3` against the player; a counter reports hits. One flag value disables
  collisions during invincibility.
- Pattern settings sent every frame: emitter position, number of births, starting angle, step per
  bullet, speed table. A few lines of C then create varied patterns.
- **Aiming**: finding the angle to the player with 64 dot products cost a whole frame. Use one
  division and a 17-entry arc-tangent table per octant.
- Initialise the sound first: loading the sound program erases Z80 RAM, including preset tile and
  attribute bytes.

## 7. An Arcade Road

The plane holds the road **twice**: rows of depth 0-103 in light colours, rows 128-231 in dark
colours. For every screen line the Z80 writes a horizontal and a vertical scroll:

- **stripes**: version = `(depth + position) & 4`, chosen by the vertical scroll alone; no palette
  write;
- **curves**: from the bottom up, `x += dx; dx += curve`;
- **hills**: row *r* at depth *z* is placed at line `48 + r ± (|hill| × z/4) >> 4`. Fill lines from
  the bottom to the top: a row falling below lines already filled is hidden behind the crest; a row
  spread over several lines is stretched in a dip;
- above the road, a transparent row lets the backdrop gradient through (second DMA channel).

29 tiles are enough. The first version used 95 % of the Z80 and missed frames; stack-fed
tables, self-modified signs and alternate registers brought it to 57 % on average.

**Placing opponents.** The Z80 also stores, for each depth row, the screen line where it falls. The main
CPU reads three bytes per rival: the line, its vertical scroll and its horizontal scroll. The rival is
visible if that line really shows its row, else it is behind the crest. Scaled sprites:
[Real-Time Rendering §3](Realtime-Rendering.md).

### 7.1 Even stripes

*Status: emulator only for this refinement.*

If stripe colours come from a texture walked per slice, their widths are irregular and jump. Instead
give each slice its **ground distance modulo 48**, use the car position as the phase, and make
half the period light, half dark. Limit the step to 8 units per slice in the distance, so that no
stripe is thinner than 3 lines. The ratio between neighbouring stripes fell from as much as 24 to 2.3.

## 8. Porting an Existing Routine Safely

To move a proven routine of a finished game to the Z80:

1. **Capture real calls** on an emulator: breakpoint at the entry (record parameters and tables), at the
   return (record outputs). 300 calls on each of ten tracks gave 3 000 cases.
2. Write a model in a desktop language from the source, until it is exact on every case.
3. Write the Z80 version and compare it **byte by byte** on the same cases, in a small test ROM.
4. Only then optimise, re-running the 3 000 cases each time: 223 → 128 → 106 screen lines.
5. Plug it into a copy of the game and compare RAM turn by turn.

Making the Z80 write directly in the format the DMA reads removes a copy on both sides.

## 9. Memory Map Example (4 KB)

| Z80 address | Content |
|---|---|
| `0x0000` | program: player + effect(s), 300-700 bytes |
| after it | constant tables (shape, sine, speeds) |
| `0x0900` / `0x0B80` | two 608-byte per-line tables |
| `0x0E00` | 256-byte music ring (page-aligned: 8-bit index wraps by itself) |
| `0x0F00` | variables, stack at the top of the free part |

The main CPU sees the same bytes at `0x7000 +` address.

## 10. Scroll Table of a 3D Corridor

*Status: emulator only.*

For the inside view of [Real-Time Rendering §6](Realtime-Rendering.md), the main CPU keeps the geometry (zones and
sub-intervals) and the Z80 fills the 4-byte-per-line scroll table (S1X, S1Y, S2X, S2Y) **in its own RAM**, where
channel 0 reads it (`0x7000 +` address).

| Z80 address | Content |
|---|---|
| `0x0000` | program (music player + table filler), 366 bytes |
| `0x0200`, `0x0300` | edge tables (scroll X by edge index, 8 × row), page-aligned |
| `0x0400` / `0x0660` / `0x08C0` | three 608-byte tables, one per queued buffer (status-bar lines preset once) |
| `0x0B20` / `0x0BC4` / `0x0C68` | three 164-byte job blocks: count, then 10 bytes per sub-interval (left/right slope, left/right start minus one slope, first line, line count) |
| `0x0E00` | music ring |
| `0x0F07` / `0x0F08` / `0x0F10` | jobs posted (written by the main CPU) / jobs done (written by the Z80) / 4-entry queue of buffer numbers |

Protocol:

1. the main CPU writes the job block byte by byte, then the buffer number into the queue, then increments the
   *posted* counter **last**;
2. the Z80 works while *done* ≠ *posted*, then increments *done*;
3. VBlank reads *done* **first and once**, and shows a buffer only if the Z80 has finished its job; otherwise the
   frame counts as missed;
4. before changing the screen layout, wait until *done* = *posted*.

**Post the job as early as possible.** The corridor depends only on the camera, so it is computed right after the
game step and **before** drawing the actors: the Z80 fills the table while the main CPU draws. Posted after the
actors, the Z80 sometimes finished too late (14 missed frames in 3 000).

Result: main CPU 104 → ~50 lines per buffer (worst 126 → 75); Z80 busy ~34 % with music; one 136-line table ≈ 205
Z80 cycles per line. Caution: the emulator charges no wait to the main CPU for accesses to `0x7000-0x7FFF`
(each access suspends the Z80 on hardware); the ~100 bytes written per buffer may cost a few more lines on a console.

## See Also

- [Audio](../04_Audio/Audio.md) — ultralight player and its stream format
- [Per-Line DMA](Per-Line-DMA.md) — how tables reach the video registers
- [Pseudo-3D Road](../03_Graphics/Pseudo-3D-Road.md) — road engines on the main CPU
