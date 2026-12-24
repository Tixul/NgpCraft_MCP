# CPU and Memory Techniques

> Code in RAM measured on hardware, overlays, collision scheduling, compression and caches, partial
> uploads, and the traps met while writing hand-tuned kernels. Several popular ideas turned out slower: they are listed with
> their figures.

Status labels are defined in the [Overview](Overview.md). Method of measurement:
[Measuring Performance](../05_Systems/Measuring-Performance.md).

---

## 1. Hot Code in RAM

*Status: console, figures read on the console's screen.*

| Kernel (clocks) | From the cartridge | From RAM | Gain | Emulator, RAM |
|---|---|---|---|---|
| 512 additions | 10 125 | 5 506 | **× 1.83** | 5 382 |
| 64 memory updates | 5 538 | 3 470 | **× 1.59** | 3 342 |
| Compare and branch | 5 154 | 3 146 | **× 1.63** | 3 154 |

- Only **instruction fetches** are slow in the cartridge. Data reads cost the same as in RAM: leave tables and textures
  in ROM.
- A calibrated emulator matches the cartridge figures to 0.2 %, but the console is **2 to 4 % slower in RAM**. Keep about
  4 % of margin on a kernel tuned to the last line.
- Typical budget: 2 to 4 KB. Work RAM is `0x4000..0x6BFF`, stack included.

**Assembly**: write it position-independent (relative jumps `jr`, `jrl`, `djnz`; no `calr` out of the routine), copy it
at start-up between two labels, call it through a pointer. Check the size at start-up and stop if it overflows its slot.

**C**: place the hot functions in their own section (`#pragma section code f_ramc`), link that section at its RAM address while
storing it after the code in ROM, and copy it first thing in `main()`. Absolute jumps are then already correct. On a complete game
this took logic from 33.1 to 27.1 lines per frame; for a sprite and particle routine, 28 to 7.

> Any pointer to a routine installed in RAM is valid only **after** the copy. Install interrupt vectors after it.

Lab: [code-in-ram](https://github.com/Tixul/RnD/tree/main/labs/8-cpu-memory/code-in-ram/).

## 2. Swapping Code in and out (Overlays)

*Status: console: correct execution, error counter at zero.*

RAM only has to hold what is alive **at the same moment**. Eight routines (366 bytes) ran through a 64-byte window:

- **CPU overlay**: copy the routine with `ldirw`, then call it. Simple, no timer, no DMA.
- **DMA prefetch**: a second window is filled in the background while the first executes. Since a channel cannot advance both
  addresses, two channels relay: ROM → fixed 4-byte box → window, 4 bytes per H-blank, one interrupt at the end.

Work done per frame, four calls per loaded routine:

| | Console | Emulator |
|---|---|---|
| Straight from the cartridge | 80-81 | 82 |
| CPU overlay | **~83** | 87 |
| DMA prefetch | ~83 | 86 |
| DMA requested too late | 75-79 | 79 |

A block pays off when `reuses × (time in ROM − time in RAM) > copy + dispatch`. With one use it loses; with eight the emulator
gives +17 %. **The plain CPU copy is as good as the DMA** and much simpler. Always keep a ROM fallback for a block that is not ready, and
never evict a routine that is still on the call stack.

The same reasoning applies to data: processing an array in place, when each element is read before it is overwritten, saves the
output buffer.

Lab: [code-overlays](https://github.com/Tixul/RnD/tree/main/labs/8-cpu-memory/code-overlays/).

## 3. One Test Instead of Two

*Status: emulator only.*

Clamping or bouncing in `[lo, hi]` normally needs two tests. Store positions **relative to `lo`**: the test becomes
`u + v <= R` in *unsigned* arithmetic, since a negative result is a huge unsigned number. The usual path has one test, the sign is examined
only when it fails.

- Saves 15 to 19 % of the movement cycles for 128 actors, 118 → 90 bytes.
- Domain: `R + max speed < 32768`. Use a local origin per room, not world coordinates.
- Same idea for a strict box test: `(u16)(dx + rx - 1) < 2*rx - 1`. Note the −1: `dx + rx < 2*rx` wrongly accepts the edge.

## 4. Scheduling Collision Tests

*Status: emulator only.*

If the gap between two boxes is *g* and the fastest closing speed is *S* per frame, no contact is possible for `floor(g / S)` frames. Compute the gap once
and **do not test again before frame `floor(g / S) + 1`**.

Implementation: a wheel of 64 lists; each frame empties one list, tests its members and re-files them. Average cycles for 128 actors against one target:

| Scene | Test all | Wheel |
|---|---|---|
| Actors far away | 10 975 | **2 222** |
| Spread over the screen | 11 169 | **5 388** |
| Dense | **15 709** | 40 741 |
| Target teleports every frame | **10 972** | 53 076 |

- The average hides **spikes**: 49 tests in one frame, 17 558 cycles, against 11 144 for the plain loop.
- A teleport, a dash faster than *S*, a size change or a recycled slot invalidates the deadlines.
- With 8 enemies a plain loop is better. Use the idea for distant wake-ups, AI ranges, large maps.

Lab: [collision-scheduler](https://github.com/Tixul/RnD/tree/main/labs/8-cpu-memory/collision-scheduler/).

## 5. Compressing Tiles

*Status: emulator only; 34 real banks, 63 408 bytes.*

| Format | Size | Median decode, 12-tile pose |
|---|---|---|
| Raw, `ldirw` | 63 408 | 1 496 cycles |
| Dictionary of whole tiles | 49 808 (−21 %) | 2 520, or 2 068 in RAM |
| Frequent rows on one byte, `0xFF` + literal | 46 580 (−26.5 %, best of three per bank) | 8 420, or **4 723** in RAM |
| Bit-packed row dictionary | 41 823 (−34 %, best per bank) | 42 040 in C |

**No compressed format is faster than a raw copy.** Compress to save cartridge space, choose the format per bank, keep raw what loads during action. An
offset per tile lets a pose be decoded without reading the bank from its start. Unrolling the eight rows of a tile and running from RAM made the row
format almost nine times faster than the first bit-stream version.

Before inventing a format, remove duplicates. In the same 3 963 tiles: 2 799 distinct, 2 721 with flips, 2 692 with colour permutation. Duplicates were *between* poses,
hardly ever inside one, so the saving is ROM, not video memory.

Labs: [tile-audit](https://github.com/Tixul/RnD/tree/main/labs/8-cpu-memory/tile-audit/), [tile-dictionary](https://github.com/Tixul/RnD/tree/main/labs/8-cpu-memory/tile-dictionary/).

## 6. Caching Decoded Poses

*Status: emulator only, replaying recorded game sessions.*

| Policy, 1 KB | Speed against no cache |
|---|---|
| Least-recently-used, variable blocks | **0.52-0.72: slower** |
| Fixed slots, round robin | 1.40-1.64 |
| Fixed slots, direct index `key & (n − 1)` | 1.48-1.68 |
| Same, identifiers chosen offline to avoid clashes | **1.67-2.36** |

The least-recently-used cache had 65 to 79 % hits and still lost: its bookkeeping cost more than decoding. Prefer the simplest structure and move the
intelligence into the build: replay sessions and assign identifiers so that poses used together fall in different slots. Validate on sessions
that were not used for the choice; one configuration got slightly worse.

Lab: [pose-cache](https://github.com/Tixul/RnD/tree/main/labs/8-cpu-memory/pose-cache/).

## 7. Uploading Only What Changes

*Status: offline study with a measured copy routine.*

A copy costs about `96 + 18 × words` cycles. Between successive poses, sending at most **two ranges** covering all changed words (small unchanged gaps included) saves 9 to
16 % of the copy cycles. The plan can be computed at build time for known transitions. It becomes wrong if anything else writes these tiles.

## 8. Useful Kernel Idioms

- **Unrolled stores with a movable stop.** To fill a variable count, enter an unrolled series of stores at the right point and end it with a `ret` (`0x0E`) written
  into the code, then restore the byte. No counter, no test. RAM only.
- **Self-modified immediates** for values constant over a frame: page of a map, camera height, slopes.
- **Jump stored in the table**: each table row carries a `jp` to its entry point; `call xiz+n` goes there without computing an address.
- **Register banks** (`ldf`, `incf`, `decf`) give each stage of a kernel its own registers without pushing them. Leave bank 3 to the BIOS.
- **Stack pointer as an output pointer**: `push` writes and moves in one instruction. Interrupts must be masked, or must have their own safe room.
- **Two 16-bit accumulators in one 32-bit register** when a carry into the lowest bit is harmless.
- **DMA-end interrupt as a free split**: a per-line flow stopped at line *n* raises its INTTC there. That gives a screen split with no extra timer.

## 9. Traps Met Along the Way

| Trap | Effect | Remedy |
|---|---|---|
| `dec 1,bc` then `jr nz` | flags unchanged, endless loop | `djnz bc`, or an explicit compare |
| `R8(a) \| (R8(a+1) << 8)` | high byte lost, shift done on 8 bits | cast to `u16` first |
| `(x ? 0x98 : 0x18) << 8` | result 0 | `0x9800u : 0x1800u` |
| `(u8)x >> 3 << 6` | computed on 8 bits | cast to `u16` |
| `t[i][j]`, arrays of odd-sized structures | 32-bit multiply helper called, slow or unlinked | flat array, shifts |
| `(long)s16 * (long)u16` | unsigned multiply | keep both signed |
| `(u16)(u8)` applied to a negative `s16` | sign-extended | mask with `0xFF` |
| Edge search written inside a large loop at `-O3` | wrong result on 25 % of frames | move it to its own function |
| `jr` / `djnz` beyond ±127 bytes | assembler error or wrong target | `jrl` |
| Bare `ldirw` with XIX/XIY loaded | copies XHL → XDE | write `ldirw (xix+),(xiy+)` |
| Fixed RAM parameters shared by VBlank and main loop | corrupted copies | one parameter block per context |
| `0x8009` (line counter) read as time | reaches 152 before the VBlank interrupt | count lines from 152 |

## 10. Measuring Honestly

- **Time a function with the line counter `0x8009`** around it. A "free loop" counter changes meaning as soon as the loop itself changes: it announced 35 % for a mixer that
  cost 13.8 %.
- **Costs do not add up.** With palette bands running (22 %), the bullet kernel cost 1.8 lines per bullet instead of 0.9, as interrupts cut into it. Re-measure each kernel
  *inside* the final mix.
- **Mixing reveals races** that no isolated test triggers, because every duration changes. Freeze the inputs of any long computation VBlank may modify.
- Compare each frame with an exact model written in another language. A bench of 24 frames saw nothing where 268 frames out of 1 096 were wrong.
- Fill RAM with random values at start-up at least once: hardware does not clear it.

## See Also

- [Assembly](../02_CPU-and-Toolchain/Assembly.md) · [Build Toolchain](../02_CPU-and-Toolchain/Build-Toolchain.md)
- [Collision](../05_Systems/Collision.md) · [Asset Pipeline](../06_Pipeline-and-Patterns/Asset-Pipeline.md)
