# Measuring Performance

How to get a performance number on NGPC that means something — and the traps that
produce numbers which look fine and are worthless.

Every figure on this page was **measured**, on an emulator with silicon-calibrated
wait-states or on hardware, in real projects (one of them a vertical shmup, ~330 KB ROM,
20 fps, heavy sprite and tilemap load). Where something is inferred rather than measured
it says so. Effect sizes are of course project-specific — the **methods and the traps**
are not.

> `Debug-Tools.md` documents the on-device profiler *API*. This page is about the
> *method*: what to measure, in which scene, and how to tell a real number from a
> broken one.

> **Credit:** this page was contributed by
> [Napsterix](https://github.com/Napsterix), from measurements taken while building a
> full NGPC game. Figures kept as measured; instruction-cost claims re-sourced against
> the Toshiba manual (see [TLCS-900/H Reference §37](../02_CPU-and-Toolchain/TLCS900-Reference.md)).

---

## 1. The one number that must be right first

**Wait-states.** An emulator that fetches cartridge code for free runs fetch-bound code
roughly **3.4x too fast**, and the whole cost model inverts: code that is expensive on
silicon looks free, and optimizations that help measure as "exactly zero".

Measured on one project, same scene, same build:

| | no wait-states | with wait-states | factor |
|---|---|---|---|
| cycles/frame | 99 638 | 286 958 | **2.88** |

See [Gameplay Patterns §3](../06_Pipeline-and-Patterns/Gameplay-Patterns.md) for the
silicon calibration itself (`cart_wait=3`, cart data `0`, `ldir_cost=14`, `vram_wait=3`).

**Consequence for the work, not just the number:** with `cart_wait=3` every *instruction
byte* costs 3 extra cycles. Shorter code is faster code, directly. That is why some
classic size-vs-speed trades reverse on this machine (§4.2).

> Before optimizing anything, verify your emulator applies wait-states. Several
> plausible optimizations were measured at "exactly 0%" for weeks because the saving
> was in instruction fetch, which was not being billed.

---

## 2. Measurement discipline

### 2.1 The scene is part of the measurement

The single most expensive lesson. One optimization pass, three scenes:

| scene | result |
|---|---|
| dense tilemap band (the tuning scene) | **−18.1 %** |
| 10 enemies on screen | **−2.9 %** |
| level start | **−8.3 %** |

Same code. On hardware, in the scene the player actually complained about: **1 %**.

The changes were not wrong — they hit the wrong bottleneck. Related: one technique
(padding structs to powers of two) was worth **1.2 %** in an empty scene and **12.9 %**
in a dense one.

**Rule: decide which scene actually drops frames *before* optimizing, and measure in
that one. A block distribution or a cycle count without naming the scene is worthless.**

### 2.2 Never measure at the frame cap

If the game waits for N VBlanks per frame, a per-frame VBlank counter **cannot go below
N**. At 3 VBlanks/frame the display floors at that value and every frame that would have
needed less is dragged up to it.

Two test ROMs were once handed to a tester with predictions that were both below the
floor — unreachable by construction.

**Always measure with the cap lifted** (an `UNCAP_FPS` build flag), or better with the
VBlank wait removed entirely so you get pure compute time.

### 2.3 A/B/A, not A/B

At effect sizes around 1 %, a single pair does not separate signal from noise. The third
run measures the *repeatability of the measurement*, which is the thing you actually
need to know. In frozen scenes, an A→B→A once returned **269 / 265 / 269** — noise below
one unit, so a 4-unit difference is real.

### 2.4 On-device A/B needs a frozen scene

Free play is not repeatable; an 8 % change cannot be separated from how the run went.
Build explicit benchmark scenes: fixed number of enemies at fixed positions, speed 0,
no spawns, scrolling stopped.

⚠️ **Verify the frozen scene actually contains the thing you are measuring.** A worm
benchmark scene looked ideal for testing a worm-related bug and reported "no difference"
— the scene sets `spawn_pending = 0`, so the code path under test never ran at all.

⚠️ **A more expensive scene must not measure cheaper.** Once a "10 enemies + 3 crates"
scene read *faster* than "10 enemies" (176 vs 234). Cause: the crate flag only takes
effect together with the freeze flag, so the second ROM was plain gameplay with
scrolling and spawns, not a frozen scene at all. **If a heavier scene measures lighter,
the scene is built wrong.**

### 2.5 The display resolves whole units — lengthen the window, not the load

A 1.5 % effect at a displayed value of 049 is *one unit*, indistinguishable from noise
on hardware. Raising the measurement window from 30 to 120 frames multiplies the number
by four at the same ratio: one unit becomes four. Check the accumulator width and the
digit count first.

Read the **average**, not the instantaneous value — in frozen scenes the latter jumped
by 18 units between two states, far more than the effect being measured.

### 2.6 You cannot measure a block by switching it off

Disabling a spawn-distribution loop reported **11.9 %**. The real cost was **1.3 %**.
The disabled loop also stopped spawning enemies, so the measurement included everything
those enemies would have caused: movement, drawing, collisions.

**For any block that *creates work*, replace only the mechanism and keep the effect
identical.**

### 2.7 A guard must be cheaper than what it prevents

A visibility check that skipped off-screen map objects was **48 % slower than no guard
at all** (375 778 vs 253 650 cycles/frame) because the guard itself used a linear search.
Rewritten as two integer comparisons against the known ring range, the same idea became
the single biggest win of that pass (−25 %).

### 2.8 Identical numbers are a warning, not a confirmation

A real code change never produces byte-identical cycle *and* instruction counts. Twice
this exposed a broken measurement rather than a neutral change:

- `make` did not rebuild a second translation unit when only one `.rel` was deleted —
  the "new" ROM was the old one (identical 275 855 cycles **and** 20 875 instructions).
- A constant was changed and the audio output stayed identical to the decimal place —
  because the effect that constant scaled was never being triggered (§3.2).

**Always check the ROM checksum before and after, and scan the linker output for
errors.** On a RAM overflow the linker aborts, the *old* ROM stays on disk, and the
measurement cheerfully reports "+0.0 %".

### 2.9 Compare on the SAME binary: switch the change at run time

Code runs from the cartridge with its wait states, so adding code moves everything linked after it.
On a scene that already sits at the edge of its budget, two builds of nearly the same source may
differ by a few missed frames for reasons unrelated to the change. To attribute a difference:

- put the change behind a global flag (`u8 g_feature = 1;`, initialised data), let the bench write
  0 into it, and compare two runs of the **same ROM**;
- if a small addition makes the count jump (one project: 5 → 20 missed frames out of 425 updates for
  a few hundred cycles per update), compare the *distribution* of end-of-update lines, not only the
  count. An unchanged average with many more misses means the scene has many updates within ~1 % of
  the limit: the scene's budget is the problem, any addition will flip them.

### 2.10 Count missed frames per update, over the whole scene

- Count with a counter incremented by the VBlank wait when it arrives too late, read it at **each
  update**, and exclude boot, loads and screens with the display off. A raw total read at the end
  mixes all of these, and an 8-bit counter wraps.
- Measure the **whole** duration of the scene. One scene measured ~3 % missed frames over 150 updates
  and ~60 % over 30 seconds, once its reinforcements had arrived.

### 2.11 A path that depends on timing cannot compare two builds

In a fight, the smallest timing change alters the run (enemy positions, projectiles, who hits
whom). One build measured **0.678** updates per frame against **0.603** with no real gain at all.

* Average **several runs with the input pattern shifted** (0 / 13 / 27 / 41 frames), skip the start
  (the first ~600 frames), and compare the averages.
* To compare two versions of the same code, prefer an A/B on the **same binary** (§2.9).
* Read the numbers **per slice** (every 100 frames): a summary over "frame 600 to the end" mixed a
  cutscene waiting for a button with the fight itself and reported 0.58 where the fight ran at 0.92.
* Count the game's **own update counter** per frame. The number of passes through the VBlank wait
  seen by a profiler is not the cadence.

---

## 3. Writing emulator probes

Automated probes are how you measure behaviour rather than eyeball it. They fail in
their own specific ways.

### 3.1 Wait for an event, never for a fixed number of frames

A probe that waits "300 VBlanks and then reads the value" reads it at an arbitrary point
— possibly ~100 game frames after the moment of interest, by which time the world has
moved on. One such probe reported a bug in the first two checkpoints of a game that did
not exist: at those two positions the terrain happened to be open, so the world scrolled
on during the fixed wait while at the other six it was blocked.

**Wait for the condition itself** (a counter becoming non-zero, a state variable
changing), then read within one frame.

### 3.2 Verify the start condition reaches the state you think it does

A sound probe waited for "the scroll register changes" to detect gameplay. The hardware
scroll register also moves on the **title screen**, because a starfield scrolls there.
The condition was satisfied after **8 frames**; entering gameplay actually takes **254**.
Twelve seconds of "gameplay audio" were recorded that contained not a single shot, and
led to a wrong conclusion about the sound engine.

**Assert that the thing you want to observe is actually happening** — count the events
(shots fired, enemies killed) and abort the probe if the count is zero. A recording with
no shots in it sounds exactly like a recording whose shots are inaudible.

### 3.3 Check struct offsets against the source

Reading `active` at offset 0 of a bullet struct returned the *x coordinate* — which for
a shot is always non-zero, hence always "true". The counter reported 2 shots where there
were 28. The struct was `{ u8 x, y, active; ... }`.

Padding matters too: if structs were padded to a power of two for indexing speed (§4.2),
the stride is the padded size, not `sizeof` of the fields.

### 3.4 Input timing must match the game's frame rate

At 20 fps a game frame spans **three** VBlanks. A key held for two VBlanks can fall
entirely between two `input_update()` calls and never produce an edge. Hold for at least
one full game frame, or hold continuously if the game supports it.

### 3.5 Never compare behaviour using no-wait benchmark ROMs

A behaviour probe comparing two `BENCH_NOWAIT` builds reported 798 differing samples.
The difference *was the speed-up*: without VBlank waiting, execution speed depends on
compute time, so the faster ROM simply advanced further in the same emulated time.

**Behaviour comparisons use normal builds; only cycle measurements use no-wait builds.**

### 3.6 A metric that does not isolate the effect is not counter-evidence

A probe measuring shot range read the y coordinates of *all* sprites in the pool —
enemies and stars included. Both ROMs reported y = 0 and it looked like the bug did not
exist. Reading the bullet array directly showed the real difference (20 → 0).

---

### 3.7 Bench traps met on a finished game

- **The BIOS copies the joypad port into `0x6F82` once per VBlank, one frame late.** A value
  is only seen if TWO VBlanks pass between writing the port and the game's read. Writing
  `0x6F82` yourself makes it flicker; writing the port just before the read makes the bench
  depend on the ROM's speed. Correct: decide the input at loop turn *t*, write only the port,
  right after the VBlank that opens the turn — read at *t+1*.
- **Benches can depend on LOST presses.** A menu walk had its "right" prefix only because
  five A presses in a row were being lost on one page. Once presses stopped being lost (see
  [Input](Input.md) §7.5) the walk broke. Every menu walk must follow the page it READS and
  wait for the press to be consumed before sending the next.
- **Write the choice, do not navigate to it.** On a fresh save only one track is unlocked:
  N presses to the right all land on the first one, and a profiler measured the same track
  ten times — which the ten identical cycle counts betrayed. Write the menu's selection
  variable, then **check the result** (read the track length) before concluding.
- **A probe build must be a CLEAN build.** When the probe is a `-D` compile flag and object
  files share one directory, building the probe without `clean` links objects from the normal
  build: a hybrid ROM that half-probes.
- **A probe block has owners.** A 32-byte debug block with bytes beyond it "unused" is not
  free — those addresses belong to nobody in particular. Values written there read back right
  once in 150 frames. Allocate probe fields explicitly and list their readers.
- **Date samples by the GAME's tick, not the emulator's frame.** With the loop running once
  per three frames, a lateral position that stays frozen three frames then moves looks
  exactly like an impact (three steering steps at once): 58 false "overshoots".
- **Take thresholds from a measurement, never from a comment.** One comment's lateral budget
  was wrong by a factor 1.7.
- **An emulator that writes flash into the ROM file** makes benches read the player's save:
  wipe the save block in memory at boot in every bench.
- **Two computations of the same thing always drift apart.** Tools that keep their own copy
  of a list (tracks, thumbnails) must REFUSE to run when the game has an entry they do not
  know — a tool that silently measures 9 tracks out of 10 says "all green"; one that
  computes quantiles over 9 while the ROM uses 10 accuses a healthy track. **A gate that
  accuses an innocent costs more than a silent one.** And break every gate on purpose once:
  a gate that has never failed has not been shown to work.

### 3.8 Let the console measure itself: read `RAS.V` in the interrupt

A coloured band read off the screen gives a fuzzy number. `RAS.V` (`0x8009`, readable at any
time, VBlank included) is the current scanline: store it on ISR entry and again after the work,
and the difference is the cost in scanlines, measured by the console itself. Keep a running
maximum and show the three numbers (entry line, last span, worst span) in a debug HUD, with a
button that resets the maximum.

```asm
    ld   a,(0x8009)          ; entry line
    ld   (_isr_line),a
    ...                      ; the work being measured
    ld   a,(0x8009)
    sub  a,(_isr_line)
    ld   (_isr_span),a       ; lines spent
```

Two reads and a subtraction. The entry line also calibrates a Timer0 split: which line does
comparator N really fire on, with your VBlank handler in front of it?

### 3.9 Bench traps met on a second finished game

- **Prove a dropped frame is harmless by program.** Count VBlanks against main-loop turns; on every
  mismatch capture that frame's screen and check that it is 100 % black (e.g. the image's extrema are
  all zero). Only drops under a fully black screen are acceptable. "The drops are at the transitions",
  without the capture, proves nothing.
- **Print the tightest frames.** Store the scanline at the end of each frame's work (`RAS.V`) and list
  the six worst over the run. A one-line margin is lost by any code move — including a data-only change
  (Build Toolchain, "Growing const data moves every function").
- **Validate an animated sprite pixel by pixel against its sheet**, on every rendered frame; tolerate
  only the exact colours of objects that pass in front. A colour count passed a sprite that was garbled
  one frame in ten.
- **A bench option that writes a variable every frame fabricates symptoms.** Forcing invincibility by
  rewriting the blink counter made the character "vanish" during a cut-scene where the game resets that
  counter. Limit every bench write to the phase that needs it.
- **Input has one frame of latency** (read at the top of the frame, used by the logic): a scripted
  release is seen one frame later; enemies placed by the bench next to the character hit it first.
- **Check the scenario reached the measured state** (door reached, fight over) before reading any number:
  a pilot without its fire button can simply die on the way.
- **Profiling by symbol:** `static` functions have no symbol, their cycles land in the public function
  that precedes them in the file; a runtime bucket (`C9H_*`) can hold other code. Read the map and the
  `cc900 -S` output before concluding.

## 4. Techniques with measured outcomes

Sizes are project-specific; the *sign* and the reasoning generalize.

### 4.1 Skip work that is off-screen — but check cheaply

Per-frame updates that iterate every object regardless of position are the classic find.
In one project, six animated objects placed near the end of the level cost their full
price across the *entire* level because their update was position-independent and each
one did a linear search per cell. Gating on a numeric range comparison: **−25 %**.

### 4.2 Struct padding to powers of two — and when it backfires

A non-power-of-two `sizeof` makes every `array[i].field` emit a multiply. On TLCS-900/H a
word `MUL RR,r` is **14 states** against **2** for a register-register `LD` — so a struct
index costs about **7x** a move, and more from memory (`MUL RR,(mem)` = 16). See
[TLCS-900/H Reference §37](../02_CPU-and-Toolchain/TLCS900-Reference.md) for the full
cost table. Padding the hot structs took multiply sites from **1143 to 642**: **−12.9 %**
in a dense scene, −1.2 % in an empty one.

⚠️ **It reverses.** Padding an 18-byte struct to 32 measured **+1.2 % slower**: the
field offsets no longer fit the 8-bit displacement form (`(r32+d8)` → `(r32+d16)`), and
with `cart_wait=3` every extra instruction byte costs 3 cycles. Padding also costs RAM,
and on a machine with 8 KB the linker will eventually refuse.

**Pad the hot arrays, measure each one, and watch the displacement boundary.**

### 4.3 Pointer walking instead of index arithmetic — measure each loop

The same transformation, two loops in the same project:

| loop | result |
|---|---|
| turret-shot **draw** loop | **−2.5 %** |
| enemy **update** loop | **+1.9 % (slower)** |

The difference is register pressure: in the update loop the pointer does not stay in a
register and the compiler spills it. This was re-measured twice, once with wait-states,
and stayed slower both times.

**Rule: pointer walking only in loops with few live values, and measure each one
separately.**

### 4.4 Cheap early-outs beat clever data structures

A per-frame loop over 16 projectile slots ran even when none were active. A single
`if (!any_active) return;` on a flag that already existed: **−1.5 %** at level start.

The same project measured that a *full* pass over all 79 object slots costs **4.0 %**
(9 394 cycles/frame) — so a bitset for free-slot search was evaluated and **deliberately
not built**: the cheap early-out had already taken most of it, and in the scene that
actually dropped frames the slots were *not* empty, so it was worth only 0.4 % there.

> If a bitset replaces an `active` field, it must **replace** it, not accompany it.
> Two sets of bookkeeping drift apart silently. Deleting the field turns every missed
> site into a compile error.

### 4.5 Measured and rejected

Kept here because "we tried that" is worth as much as "that worked":

| idea | measured |
|---|---|
| spawn list as index-sorted table | −1.3 %, but changed behaviour (a milestone shifted 12 VBlanks) — **reverted** |
| halving the enemy update rate | **+9.6 %**, and enemies stopped despawning |
| drawing only every other frame | the separately halvable parts totalled 1.7 % |
| flicker-multiplexing player shots | **+1.4 %** |
| shadow OAM buffer | slower, and never again |
| a mask table instead of `1 << (k & 7)` | **slower**: the compiler ran out of registers, kept the table address on the stack and reloaded it at every access |
| hand-written assembly for a C bit-search that already ran from RAM | exact (13 473 results compared) but **slower** (45 900 vs 33 200 cycles per call): counters kept in a memory frame and a subroutine per bit test cost more than the masks saved |
| a bytecode interpreter copied to RAM | **+1.5 %** only: its cost was reading the script BYTES from the cartridge, not its own code |

**A 1.3 % gain is not worth one unexplained behaviour change.** If a regression run
shifts by 12 VBlanks and you cannot say why, the change is not ready.

---

### 4.6 What an instruction costs when the code runs from the cartridge

Code executes from the cartridge, with its wait states: **the price of an instruction follows
the number of BYTES it makes the CPU fetch**, not its apparent complexity. Measured
instruction by instruction in a race loop:

| form | bytes | cycles |
|---|---|---|
| register-register (`ld wa,de`, `add hl,bc`) | 2 | 8 |
| `ld wa,(xix)`, `dec 0x2,xix` | 2 | 8–10 |
| `(xiz+d)`, `(xsp+d)`: a field reached through register + displacement | 3 | 14–16 |
| `ld wa,imm16`, `cp wa,0x80` | 4 | 16 |
| **register-indexed** `(xhl+bc)`, `(xiy+wa)` | **5** | **22** |
| **absolute address** `ld a,(_sym)` (24-bit) | **5** | ~22 |
| `mul xwa,de` | 2 | 25 |
| call with stacked parameters | — | ~100 and up; **~300** with several |

Observed average: **11–14 cycles per instruction.** Consequences:

* you win by executing FEWER instructions, not cleverer ones;
* **assembly only pays where the compiler emitted far too many instructions** — and where
  everything fits in registers: a first assembly walk that re-read its parameter block every
  slice saved 4 000 cycles out of 49 000; the rewrite that kept everything in registers saved
  21 000;
* **work done for nothing pays as much as assembly**: look first for UNEXPECTED CALLS in a
  per-function profile (two accessors called thirty times per turn in a loop, three calls
  per roadside post, a HUD label rewritten every turn, 72 tile writes to clear one text);
* **a per-segment cache** beats a shorter computation: a value that depends only on the
  current segment does not change while you stay in it;
* **a multi-parameter call costs ~300 cycles before doing anything**: a sprite-put function
  called ~20 times per turn became a macro inside the race loops.

### 4.7 Look at the WORST turn, block by block, on every scene

* **A mean of 2.00 VBlanks per turn can hide turns at 3** that the pacing catches up on the
  next one — a stutter. Count VBlanks **turn by turn** (a jitter histogram), on every track,
  for the whole race, not the first 600 frames.
* **An optimisation that wins on average can lose where it matters.** Computing a band colour
  once per slice instead of once per line "always wins" — measured, it was WORSE on flat road
  (+1 700 cycles) and barely better on climbs. A "same corner as the previous slice" cache
  (71–76 % repeats) won NOTHING: the memory compare and taken jump cost what the multiply
  cost. Both removed.
* **Profile the worst turn by basic block**: a band-fade loop, nine instructions per word and
  only on climbs, weighed 6 400 cycles in the heaviest turn — invisible in the average.
* **Put public twin labels on every function, basic block and static variable** (they emit no
  byte) and refuse the profiling build if the ROM differs by one byte from the shipped one:
  then every cycle is attributed by name on the real ROM.

### 4.8 An averaged lap does not measure a rate

The same bench driver covered 10 908 units in 6 000 frames before AND after a scroll-rate
change: the closed loop compensates (it reaches corners earlier, leaves the road more, spends
more time slow). What the player feels is the INSTANTANEOUS ratio at a READ speed — measure
units per frame bucketed by speed, and separately frames per loop turn on the shipped ROM.
Neither alone says what the eye sees.

### 4.9 Per-element C calls cost more than the work

A sprite builder that calls a C function once per 8×8 tile pays argument pushes, validation and
slot arithmetic per tile, all fetched from the cartridge. Measured in an emulator with calibrated
wait states on a 120-sprite scene: one C call per tile gave 214 frames for 600 VBlanks (~21 fps);
one assembly call per object — a column-major strip of 2×N tiles, clipped, written straight into
the back buffer — gave 593 for 600 (~59 fps), same picture. Validate once per object, batch per
object, and put the inner loop in assembly.

### 4.10 The frame budget: about 7 800 instructions from the cartridge

Measured on translated code running in real game scenes: **from the cartridge an instruction
costs 13.1 cycles on average** (2.68 bytes fetched over the 8-bit cartridge bus), **from internal
RAM 8.9 cycles**. A frame is about 102 000 cycles, so the budget is **~7 800 instructions per
frame when the code runs from the cartridge** — the NGPC is not faster than an 8-bit handheld
of the same era, it is in the same class.

What shipped games do, measured during play: **~8 000 instructions per frame** in a
run-and-gun, **~10 400** in a fast platformer, **99 % of them fetched from the cartridge and
no code executed from RAM**. Treat those numbers as the order of magnitude a full game lives
in.

Two consequences:

* a port of a game written for a machine of similar speed only holds 60 Hz if the port
  executes **fewer** instructions than the original — "translate one for one" is already too
  slow;
* on the cartridge, time follows the **bytes of code fetched**: the same 600-instruction
  sequence took **8 160 cycles from the cartridge and 4 320 from internal RAM (1.89×)** on a
  bench that ran it from both places.

### 4.11 Running hot code from internal RAM — what pays, and the rules

The fetch cost above makes internal RAM (`0x4000`–`0x6BFF`, zero wait states, 16-bit; the
system keeps `0x6C00`–`0x6FFF`) the fastest place to run code. In practice the time is
concentrated: **2 KiB of code made 52 % of the time** of a heavy scene. Measured gains:

* a dispatcher moved to RAM: a few percent on every scene;
* the per-tile search of a game port copied into RAM: its slowest rooms went from **~31 to
  ~58 updates per second**;
* making code fetch free (an emulator experiment, to size the opportunity): logical speed
  **0.75 → 1.00** on a scene that was too slow.

**Where to put it:** RAM is full in a real game. Overlay the code on a buffer that is **not
live at the same time** (a dialogue buffer outside dialogues), copy it in when the buffer is
free, clear a "copy valid" flag every time the buffer is reused, check a signature before
calling, and fall back to the ROM copy otherwise. It costs no stack byte.

**Rules for code that will run from a copy:**

1. **Only position-independent code moves.** Internal jumps must be relative (`jr` / `jrl`);
   check the listing (`asm900 -l`). A `switch` compiled as an **absolute jump table** cannot be
   moved as is.
2. ⛔ **cc900 compiles a direct call to a nearby function as `calr` — a RELATIVE call.** From
   the RAM copy it lands somewhere else, and the program dies (seen: a game that no longer
   started). Call other functions **through a pointer** (`call xwa`), or keep the copied
   routine a leaf.
3. With the open-source assembler, a `call` / `jp` to a label of the **same section** is also
   relaxed to a relative form — see the Build Toolchain page, §9.0c. Put code that will be
   copied in its own section.
4. **Copy only self-contained computation that carries the cost itself.** A small loop that
   calls functions left in ROM gains nothing (measured, and reverted).

5. **A copy limited by its buffer fails silently when the code grows.** A routine went from 816 to
   851 bytes for an 832-byte buffer: the copy was refused, the ROM version ran, and the cost went
   from ~9 000 to **17 700** cycles per frame. After every build, read the size from the map (label
   of the routine to the label after it) and fail the build above the limit.
6. **The switch must be free.** Testing a RAM pointer read from the cartridge at every call (~70
   cycles) was enough to push a frame-exact update past the end of its frame (a timing-sensitive
   bench regressed). Cheaper: a 4-byte `jp` stub placed in RAM and rewritten when the copy is
   installed or removed: no test at all.
7. **Check where a profiler's names come from.** A profiler that names RAM code by matching its bytes
   can credit the wrong routine when old copies remain in the buffer: read the memory.

⚠️ In the same port, three "obvious" C micro-optimisations were measured **slower**: mask
tables declared far (`NGP_FAR`, far reads), 32-bit shifts, and a local bitmap cleared every
frame. And the frame rate moved in steps (60 / 30): a tiny change can tip a scene over. Measure
each change on the scene that is at the limit.

### 4.12 A cache key that mixes a slow and a fast field never hits

A timer display cached its 9 converted tiles under a key made of the seconds **and** two animation
bits: every animation step changed the key and all 9 tiles were converted again. Key = the seconds
only, the 2 animated tiles redrawn on their own: **13 700 -> 4 200 cycles per frame**.

The reverse case: a "nothing moved since last frame" signature that **always misses** in some scenes
(a large moving enemy, a scrolling room) costs its full price for nothing (~2 000 cycles per drawn
frame there): skip it in those scenes. **Check a cache's hit rate in each kind of scene.**

### 4.13 Cheap rejections that paid off in a port

* **Test the rarer condition first.** A sprite piece is rejected when none of its 1-2 tile rows
  contains a flagged cell, before any X computation.
* **Skip a zero byte of a bitset at once.** Elements with a "destroyed" bit: when the byte is 0,
  skip 8 elements (`k |= 7`) instead of 8 variable shifts.
* **Bound what can hit.** Probes that can only return non-zero inside the bounding box of live
  bullets: elements whose probed cells are all outside the box are skipped (empty box = no bullet =
  nothing to probe).
* **Walk with a pointer where the index needs a multiply.** A table walked with `k * 3` -> pointer
  `+= 3`; a `[9][26][5]` word table re-indexed at each step -> pointer `+= 5`: **8 074 -> 5 388
  cycles per call**, and two rooms from 0.94 to 0.99 updates per frame.
* **Prove each rejection** with a temporary counter: how many skipped elements would have produced
  a non-zero result? It must be 0 (one check: 6 024 skips, 0). Remove the counter afterwards.

## 5. Regression: prove behaviour did not change

Speed work is only safe with an independent behaviour check. A scripted self-player that
drives the game through a fixed route and records the VBlank count at each milestone
(shop entered, boss reached, level end) catches what a cycle counter cannot.

Two things this catches that nothing else does:

- **Unexplained behaviour drift** from an "obviously neutral" optimization.
- **Your own stale baseline.** When milestone numbers were compared against figures from
  an older build, a harmless change looked like a 123-VBlank regression. Rebuilding the
  previous state produced a **byte-identical ROM** — proving the code was fine and the
  *baseline* was stale.

> **A baseline you do not refresh after every change to the run itself becomes an alarm
> that gets ignored.**

⚠️ **A self-player with invulnerability enabled will not find damage, collision or
projectile bugs** — frozen enemy shots cost nothing, so no milestone moves. Changes in
those areas need a probe that reads the objects themselves.

---

### 5.1 The equivalence gate: prove an optimisation computes the same thing

A faster ROM is not at the same place at the same frame, so **do not compare images: compare
loop turn by loop turn.** A breakpoint on the prologue of the frame-pacing function stops the
machine once per turn; dump all working RAM (stack excluded), the sprite table and its
palettes, on the reference and on the candidate, with the same joypad turn by turn.

* **What depends on time is not guessed, it is measured:** run the reference at TWO cartridge
  speeds; every byte that differs between the two runs is excluded, **by name** (sound, clock,
  VBlank counter, DMA pointers, HUD sprites — ~300 bytes; no road table or driving variable).
  **Always read the exclusion list after freezing a reference**: one frozen on a fast ROM
  excluded the lateral position and the shear tables as "time-dependent" because the bench
  wrote the joypad at the wrong moment — a blind gate.
* **Compare by symbol name** (`symbol+offset` from each ROM's map), so adding a variable does
  not shift the comparison. Translate pointers — into ROM *and into RAM* (a pointer to one of
  two buffers) — to symbols first.
* **Aliases:** an array regrouped into a struct for assembly changes NAME, not content; map
  old name → new location and say so on screen.
* **Run it on every track**: a defect broken on purpose in the SLOPE path passes on flat
  tracks. And it only covers the start of each race (400 turns): it is a regression gate for
  the computation, not an acceptance test of the whole track.
* It does not see VRAM: changes that write the planes are checked by looking.
* **Break it on purpose** after any change of mechanism (a flipped bit in a table must be
  caught at turn 0, under its OLD name).
* Keep the readable C version of every assembly routine behind a switch: it is the reference
  the gate compares against.

A bench of an emulator core may ignore a breakpoint on the FIRST instruction of each call, or
slice frames down to one instruction: turns then skip at random. Step with the lowest-level
run call and test the PC against the breakpoint yourself.

### 5.2 Stack depth in the heaviest scene, by witness

Fill the free zone between the last variable and the stack top with a witness byte (`0xA5`),
play the heaviest scene (race, several tracks, thousands of frames), and read how deep it was
overwritten. On a finished racer: **~300 bytes deep**, where a note claimed "~64" — and a
first optimisation that added 168 bytes of arrays had the stack overwrite the last variables
(menu, cable, engine sound), which the equivalence gate saw as SOUND variables changing.
**Every RAM byte you add comes out of that margin: measure it after each addition**, per
scene (race, pause, menus, saving) — margins of 24–60 bytes were measured on different
scenes of the same game.

**Free RAM you already own:** a 512-byte save buffer that is kept in RAM is 512 bytes whatever
it contains — a new *field* there costs no RAM, a new `static` does. Transient state (a HUD
cache, a 12-car pack's state, a ghost reader) can live in the buffer's unused tail, guarded
by compile-time asserts on offsets — see [Storage](Storage-and-Saves.md) §4.6.

### 5.3 Prove a ROM is fresh by its BYTES

A build that says nothing proves nothing (see [Build Toolchain](../02_CPU-and-Toolchain/Build-Toolchain.md) §8.5b —
header changes are not tracked). Search the ROM for a string you just added (must be there)
and one you just removed (must not be). A dead string still present = stale ROM, and every
measurement taken on it goes in the bin.

### 5.4 The stack grows down toward the initialised data — read the map's last RAM gap

With cc900's sections the RAM holds the zeroed data (`f_area`), then the initialised data (`f_data`,
copied at boot), then free space, then the stack growing down from its top. The `.map` file shows
that free space as a `*** Gap ***` line after the last RAM section: it is all the room the stack has.
Re-read it after every change that adds static or initialised variables.

Field report: in one project the margin silently fell to ~170 bytes; the first symptom was not a
crash but an initialised variable overwritten deep in a scene (a wrong room loaded during an intro).
Combine with §5.2 (witness bytes) to know the real depth.

### 5.5 Find the stack's lowest point exactly — log the writes, do not sample

**Sampling the stack pointer misses the peaks.** Reading `XSP` every 64 instructions reported
"lowest point 0x6B8E, no overflow" on a port whose stack actually went down to **0x6B56** and
overwrote variables. A witness fill (§5.2) tells you *that* it happened, not *who* did it.

The exact method, on an emulator that can log writes over an address range (the NgpCraft core's
write log, or a range watchpoint):

1. Log writes over the band between the end of the data (last RAM section in the `.map`) and
   the stack top. **Arm it after the startup code**, which clears that band.
2. Read the log every frame: the **lowest address written** and the **PC** that wrote it. A
   write from a stack-ish PC (BIOS `0xFF....`, an interrupt prologue) is the stack; a write
   from a game PC is a real variable living there.
3. For the call chain at the peak, replay to that frame and step one instruction at a time,
   keeping the lowest `XSP` and a copy of the stack: the 32-bit words that fall in the code
   range are return addresses.
4. `static` functions are not in the `.map`. Compile the file with `cc900 -S` and the same
   flags as the makefile, assemble with `asm900 -l`, and map PC − start of the module's
   `f_code` (from the `.map`) to the labels of the listing.

⚠️ **The BIOS pushes 12 bytes onto the INTERRUPTED stack before it switches to the interrupt
stack.** A private stack with a few bytes of margin only breaks when an interrupt lands at its
deepest point — a latent fault that one day's timing triggers (a return address overwritten,
then a jump into data). Count those 12 bytes, and nested interrupts (110 bytes measured at worst
in one project), in the margin.

**Every static you add moves the data end up toward the stack.** After each addition, check
the address of the last variable in the `.map`. Remedies that worked, in order of preference:

* overlay two buffers that are **never live at the same time**;
* move a deep operation (a flash write with its checksum, called from deep inside a script
  interpreter) out of the deep call chain: set a flag, and do it at the end of the loop where
  the stack is shallow;
* drop library objects nobody calls from the makefile (one port got 333 bytes back that way).

⛔ Do not "save RAM" by replacing one RAM copy with N copies straight from ROM inside VBlank: it
lengthens VBlank and shifts every timing-sensitive bench. Keep the same shape of copy.

## 6. Hardware traps the emulator cannot show

These produce a working emulator build and a broken cartridge.

### 6.1 RAM that is not what you assumed at power-on

The emulator clears RAM at reset. **Hardware does not.** A `static u8 flag;` read before
first write returns whatever was in the chip at power-on.

One such byte cost an entire title sequence: a "high scores already shown" flag was
non-zero at power-on, so the intro tick never ran, one text band stayed at its initial
2-scanline height, and the high-score page never appeared. Two symptoms, one byte.

**Set every static that is read before it is written explicitly at a deterministic point
in `main()`.**

⚠️ **And verify your own startup code actually initializes `.data` and clears `.bss`.**
In one project a `static u8 x = 2u;` arrived as **0** on hardware — that is not a CPU
quirk, it is a `crt0` that never copied the initialized-data image out of ROM. Check the
bootstrap before blaming the silicon; see
[TLCS-900/H Reference §10](../02_CPU-and-Toolchain/TLCS900-Reference.md) for the exact
crt0 sequence.

**Reproduce, do not guess:** fill RAM with a pattern right after reset
(`0xA5` over `0x4000`–`0x6BFF`) and boot. That turns "works here" into a measurement.

⚠️ When probing this, remember that whatever you *wait for* is also garbage. A loop
"until `lives != 0`" exits immediately on a 0xA5 fill, before the game has executed
anything.

### 6.2 VRAM writes during active display

The VBlank window is about **24 200 cycles** (47 non-visible lines x 515 cycles/line at
6.144 MHz). A glyph upload measured at ~24 200 cycles ran *guaranteed* into active
display, where the hardware is reading tile data — invisible on the emulator, "the intro
doesn't work" on hardware.

Any bulk VRAM write outside the normal game frame needs its **own** VBlank sync. And a
counter that paces those waits must be **reset per batch**: one that kept counting across
text blocks started each new batch at an arbitrary phase, sometimes with only one or two
glyphs of room left in the window.

### 6.3 Work inside the VBlank ISR

A raster-split table rebuild inside the VBlank ISR overran the window whenever the table
changed, arming the MicroDMA too late: wrong scroll on the topmost scanlines *and*
dropped frames — one cause, two symptoms that look unrelated. Measured **45 VBlanks** per
zoom phase against an ideal 24; rebuilding only the changed 16-line window brought it
to **32**.

Note this was only visible **with wait-states enabled** — without them the same test
showed 27 vs 24, which reads as noise.

### 6.4 Never put a stack or hot variables in video RAM

During active display the video chip throttles every CPU write to `0x8000`–`0xBFFF`
(tiles, maps, sprites, palettes — the video registers excepted): **about 3 extra cycles per access**, measured
on a console; nothing during VBlank, and block copies already include it. That looks small
until something writes there all the time.

Field report: a private stack placed in free character RAM (`0xB900`–`0xBBFF`, "unused
tiles") made the games running on it **12 to 20 % slower** — while the same stack in internal
RAM was *faster* than before. Free character RAM is free to *read*, not to write. Keep it for
data that is mostly read, or written during VBlank; stacks, buffers and variables written
often belong in internal RAM (`0x4000`–`0x6BFF`).

### 6.5 Z80 RAM: random at power-on, and every access holds the Z80

* **`0x7000`–`0x7FFF` is random at power-on on a console**; emulators give zeros. Every byte
  the two CPUs share must be written by the main CPU **before** the Z80 is released, and a test
  harness should fill that range with noise itself.
* **Each main-CPU access to Z80 RAM is a bus request that suspends the Z80** — and with it
  the music. Its exact price on silicon is still being calibrated; emulators may not charge it
  at all. Consequences:
  * no stack or busy buffer there: one port that kept a buffer at `0x7A00` made **784 accesses
    per frame in combat, 4 018 in the worst frame**;
  * poll a Z80 flag rarely (spin in main RAM between two reads), copy little per frame;
  * cc900's only block copy is `ldirw` (words); word writes into Z80 RAM were never validated
    on a console, so copy bytes through pointers.
* **Comparing a C sound driver with its Z80 version:** effects usually advance per game tick
  and music per VBlank. A single frame lost on one side (loading, start-up) shifts one against
  the other without any driver fault. Compare only with aligned VBlank clocks, from an empty
  scene, and check that the C writes are an exact prefix of the Z80 writes.

---

## 8. Measuring the CONSOLE against an emulator — a frame-counting recipe ⭐

You do not need a logic analyser, and you cannot use a stopwatch: the 8-bit timer
up-counters on this CPU are **not readable**, so a start/stop chronometer on an event
needs an ISR that perturbs what it measures. Count **frames** instead.

One frame is 16.67 ms (515 cycles × 199 lines × 60 Hz). Run a fixed workload for a fixed
number of frames and count how many times it completes; the same ROM in an emulator gives
the comparison. Bake the emulator's own figure into the ROM next to the live one and a
photograph of the screen becomes the whole report.

### What this turned up on real consoles (2026-08-19)

Four workloads, 30 frames each, two consoles — the counts agreed to within one:

| workload | what it isolates | emulator vs silicon |
|---|---|---|
| unrolled register ops, no memory | the raw core | **+9 %** |
| 16 reads from a `const` array in **cartridge** | cart data access | **+7 %** |
| 16 reads/writes in **work RAM** | RAM access | **+7 %** |
| the real BIOS-call turnaround (`COMGETDATA` ×4) | the BIOS COM path | **+23 to +30 %** |

Two results worth carrying:

- ✅ **A cartridge data read costs the SAME as a RAM read.** The ROM/RAM ratio is
  **1.034 on silicon and 1.034 in the emulator** — identical. Instruction *fetch* from
  cartridge is wait-stated; a data read is not, and that is now measured rather than
  assumed.
- ⚠️ **Long instructions are where fetch wait dominates.** Tracing the BIOS-call loop
  showed **81 % of its time in cartridge code**, not in the BIOS, and for the 4-to-6-byte
  instructions that call machinery uses, **fetch wait is up to 69 % of the instruction's
  cost**. Short 1-2 byte loops barely feel it. That is why the same machine looks 7 %
  fast on a simple loop and 30 % fast on a call-heavy one — and why a single global
  "wait states" number cannot describe both.

⚠️ **Trap for anyone building such a bench:** a headless harness must switch the cartridge
wait states ON explicitly. Left at their back-compat default of zero, cartridge code runs
about **three times too fast** and every figure the bench produces is measured against a
machine nobody actually runs.

---

### 8.1 A failure that only happens on the console — one binary, one-byte variants

When a player reports "the console powers off / crashes at X" and no emulator reproduces it,
the fastest way to a cause is a controlled set of builds, not more rewrites:

1. **Freeze one binary** — the exact ROM that fails. Rebuilding changes addresses (a path
   string embedded by an assert is enough), so derive every variant from that image.
2. **Make variants that differ by one byte or one patch**, each testing ONE hypothesis:
   the feature disabled (e.g. the save function returns immediately), candidate fix A, candidate
   fix B. Put added code in free ROM space and jump to it, so nothing else moves.
3. **Check the variants in the emulator first** for control and data flow only (the path runs,
   the stack returns balanced, the data is written) — not as proof of the hardware behaviour.
4. **Test each variant separately on the same cartridge and the same initial save state.**
   Record cartridge model/capacity, the flashing tool and how it treats the save sectors, the
   exact moment of failure, and whether it is a real power-off or a black/frozen screen.
5. **Verify the outcome after a power cycle** (e.g. the new best score is still there).

Before blaming padding: padding with `0xFF` leaves the prefix identical — compare two images
byte by byte; two "A/B" ROMs that differ in thousands of bytes of code are not a padding test.

What emulators typically do NOT reproduce, and therefore what to suspect first: interrupts
during a flash busy window, watchdog timing, low-battery shutdown requests
([Storage](Storage-and-Saves.md) §5.0d, §5.2b), narrow-divide overflow
([Build Toolchain](../02_CPU-and-Toolchain/Build-Toolchain.md) §8.1f), and bits the emulator never sets (a joypad bit
used as "power", [Input](Input.md) §4.3).

## 7. Checklist

Before trusting a performance number:

- [ ] Wait-states enabled in the emulator
- [ ] Measured in the scene that actually drops frames, and the scene is named
- [ ] Frame cap lifted
- [ ] A→B→A, noise below the effect size
- [ ] ROM checksum changed; linker output free of errors
- [ ] Behaviour regression run, baseline current
- [ ] For behaviour probes: normal build, not a no-wait build
- [ ] Probes wait for events, and assert the event actually occurred

---

## See Also

- [Gameplay Patterns](../06_Pipeline-and-Patterns/Gameplay-Patterns.md) — the silicon
  wait-state calibration
- [TLCS-900/H Reference](../02_CPU-and-Toolchain/TLCS900-Reference.md) — instruction
  cycle costs (§37)
- [Debug Tools](Debug-Tools.md) — on-device profiler
- [Game Loop](Game-Loop.md) — frame pacing, frame budgets
- [CPU and Memory Techniques](../07_Advanced-Techniques/CPU-and-Memory-Techniques.md) — Hot code in RAM, overlays, collision scheduling, tile compression, compiler and assembly traps.
