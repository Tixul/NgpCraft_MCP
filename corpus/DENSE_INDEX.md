# NGPC Dense Index — high-density entry point

> **Inactivity policy (2026-10-01):** disable the BIOS ten-minute idle request
> by clearing `User_Answer` / `HW_USR_ANSWER` (0x6F86) bit 6; keep reserved bit 5
> clear (`HW_USR_ANSWER &= (u8)0x9F;`). Continue handling every nonzero
> `HW_USR_SHUTDOWN` (0x6F85), including battery and POWER requests. This is a
> precaution pending investigation, not a confirmed hardware-defect diagnosis.

Compact map + cheat-sheet of the NGPC documentation corpus, optimized for fast LLM
loading. Inline facts are the must-knows; follow the page link for full detail. All
addresses hex. Console: Neo Geo Pocket Color, Toshiba TLCS-900/H @ 6.144 MHz, 160x152,
~60 Hz. Full pages live under `wiki/`.

---

## Memory map (the landmarks)

| Region | Range | Notes |
|--------|-------|-------|
| Work RAM | `0x004000`–`0x005FFF` | C vars / stack / BSS (8 KB usable) |
| Battery / save RAM | `0x006000`–`0x006BFF` | top user RAM ends `0x6BFF` |
| BIOS reserved | `0x006C00`–`0x006FFF` | incl. BIOS RAM vars at `0x6F80+` |
| Z80 / audio RAM | `0x007000`–`0x007FFF` | sound driver |
| K2GE video regs | `0x008000`–`0x008FFF` | display/scroll/sprite control |
| Palette RAM | `0x008200` (spr) `/8280` (SCR1) `/8300` (SCR2) | 0BGR 12-bit (RGB444) |
| OAM (sprites) | `0x008800` | 64 entries x 4 bytes |
| Sprite palette index | `0x008C00` | 1 byte/sprite |
| Tilemap SCR1 / SCR2 | `0x009000` / `0x009800` | 32x32 cells, 2 bytes/cell |
| Char / tile RAM | `0x00A000` | 2bpp tiles |
| Cartridge ROM | `0x200000`–`0x3FFFFF` | 2 MB, FAR access only (near can't reach) |
| 2nd chip (CS1) | `0x800000`– | 32 Mbit+ carts = 2 chips; file offset = half the file |
| Flash save (16 Mbit cart) | block 33 (`0x21`) @ `0x1FA000` (CPU `0x3FA000`) | block 34 = system-reserved |

**Save block is per cartridge size** — 4/8/16 Mbit = block `0x09`/`0x11`/`0x21` @
`0x07A000`/`0x0FA000`/`0x1FA000` (always `capacity − 0x6000`). The BIOS stores the card
type at **`0x6C58`** (`0`=none, `1`/`2`/`3` = 4/8/16 Mbit) — read it, never hardcode.
Wrong block = erasing your own ROM. See `wiki/05_Systems/Storage-and-Saves.md` §5.0.

## Key BIOS RAM variables (`0x6F80+`)

`0x6C58` cartridge type (0/1/2/3 = none/4/8/16 Mbit; `0x6C59` = CS1, the 2nd chip of 32 Mbit+ carts) ·
`0x6F82` joypad (active-high) · `0x6F85` shutdown-request flags · `0x6F87` language (0 = Japanese, 1 = English) ·
`0x6F91` hardware type (`>=0x10` = Color, else mono NGP).

## K2GE key registers (`0x80xx`)

`0x8000` display control · `0x8009` raster V position (current scanline) ·
`0x8020`/`0x8021` PO.H/PO.V global offset (shifts whole display) ·
`0x8032`/`0x8033` SCR1 scroll X/Y · `0x8034`/`0x8035` SCR2 scroll X/Y ·
`0x8118` BG_CTL (**Color mode only — never write on mono NGP**).
Color index 0 is forced transparent on BG planes → **use index 2** for opaque tile bg
(all-index-2 tile = `0xAAAA`). SCR Y scroll is inverted (camera down = decrease Y reg).

## Timing & frame budget

6.144 MHz · ~102,400 cycles/frame @ 60 Hz · 152 visible scanlines + ~47 VBlank (~199) ·
HBlank ~30 cycles (ISR must be <=1-2 register writes) · VBlank ~24,200 cycles.
**Watchdog:** write `0x4E` to WDCR (`0x6F`) every frame and inside any long loop. Timeout
~0.68 s (2²²/fc with the BIOS setting `WDMOD = F0H`, measured 0.675 s); on expiry the BIOS
**switches the console off** (no reset). IRQ entry ~80 cycles → a per-scanline
raster split (152 IRQ/frame) burns ~12% CPU (emulators often hide this).

**Measured on a console (TLCS900-Reference §38):** interrupt frame = SR at `(XSP)`, PC at
`(XSP+2)` · F bits 5/3 read 0 · MUL/DIV/CPIR = 900/L1 states × 2 exactly; extension-register
prefix +1 state · BIOS `BEXCS = 02H` = 0 wait; odd word / long = extra bus cycles (+4 cycles)
· write-only I/O regs read `FFH`; never read-modify-write `0x70-0x7A` · micro-DMA blocked under
`DI` (request kept) and a micro-DMA request ENDS a `halt` · VBlank IRQ follows the window
(`WIN_Y + WIN_H`) · serial TX single buffer, `INTTX0` ≈ end of the stop bit · dummy opcodes
`01H`/`04H` → undefined-instruction IRQ → BIOS powers off · BIOS hands over `0x6F83 = 40H`.

## CPU / ABI (TLCS-900/H, cc900)

Return: `u8`->`L`, `u16`->`HL`, `u32`->`XHL`. cc900 args on stack (arg0 @ `XSP+4`).
Caller-saved `XWA/XBC/XDE/XHL/XIX/XIY`; callee-saved **`XIZ`** only (cc900, checked on 25 functions). All ROM pointers must be FAR
(`NGP_FAR`/`__far`). C89 only: no float/double, no `long long`, decls at block start.
Memory-form ALU family `0x80|zz|mem` (compact compound-assign; see TLCS-900/H Reference).
`C7`/`D7`/`E7` = extended-register escapes (byte/word/long) + an 8-bit register code:
`D7 FA 04` = `push QIZ` (normal cc900 prologue), NOT an invalid pair. Byte `mul`/`div`
destination = odd RR codes only (1 WA, 3 BC, 5 DE, 7 HL): `CE 53` = `div BC,H`.
Without `-A`, `u16 % u8` / `u32 % u16` compile to a NARROW `div` — quotient overflow =
indeterminate result on the console, usually the "right" answer on emulators (Build-Toolchain §8.1f).

**Codegen must avoid** — toolchain mis-encode (NOT silicon): emitting a `D0`-prefix
byte for a word register op (`D0..D7` is the WORD MEMORY family; use `D8` word reg-direct
/ `E8` long). **Silicon-broken:** `adc W,B` with W>0; (`CB 81` = `add A,C` is NOT broken: retail Puyo Pop / Metal Slug run it, 2026-12-19; untested `CB` sub-ops stay suspect);
`srl A,XDE` with A=0 (zeroes XDE). NOT silicon bugs (2026-12-15): `link XIY,+N`
(a positive frame folds onto the saved XIY, Toshiba semantics, HW-confirmed: use `link XIY,-N`);
`D8..DF` `0xB8..0xBF` is `EX R,r`, not a gap. (Note: `D8..DF` `ld`/add/adc/sub/sbc/
and/xor/or/cp AND mul/muls/div/divs r+r (`0x40..0x5F`, e.g. `div WA,BC`=`D9 50`)
word forms are HW-confirmed working — not broken; mul/div cleared by
`hw_test_muldiv` 2026-07-06.) `ldirw` without operand
(`93 11`) copies (XHL+) -> (XDE+); `ldirw (xix+),(xiy+)` (`95 11`) copies (XIY+) -> (XIX+): the
prefix byte decides. `SCF`/`CCF` exist (0x11/0x12) and keep Z.

## Input (joypad `0x6F82`, active-high)

`UP=01 DOWN=02 LEFT=04 RIGHT=08 A=10 B=20 OPTION=40`; bit `80` is button D of an external
controller, **not** the power switch (power = `0x6F85` bit 7 only).
Edge "just pressed" = `cur & ~prev`. Read once/frame after VBlank sync; mark `volatile`.
`0x6F82` is the BIOS copy, refreshed at VBlank one frame late. Presses made during a long
load are lost unless the VBlank ISR latches them (Input §7.5).

## Audio

TLCS-900 never touches the T6W28 PSG directly — the **Z80** owns sound. Mailbox:
`0x00B8` run control (`0xAAAA` stop / `0x5555` start), `0x00BA` write 1 = Z80 NMI,
`0x00BC` 1-byte command (fast cmds echo `cmd XOR 0xFF`).
Timer prescaler tick T1 = **20.83 µs** (48 kHz), not 1.302 µs (`TREG3 = 0x62` = ~490 matches/s).
Sampled sound: one word to `0x00A2` feeds both DACs; a Timer2-paced micro-DMA plays 8 kHz stereo
at ~2 % CPU (Audio §7.8). The micro-DMA can READ Z80 RAM: the Z80 can compute per-line tables
and replay a baked PSG stream in 377 bytes (Audio §11).

## Toolchain

Official (proprietary, host-provided): `cc900 -> asm900 -> tulink -> tuconv -> s242ngp`
(driver invokes thc1->thc2 internally; TAC is the thc1->thc2 IR, optimisation-independent).
Open-source: `t900cc` / `t900as` / `t900ld` / `ngpc_romtool`. Runtime helpers `C9H_*`
(32-bit mul/div + float; 16-bit mul/div are native).

## Top gotchas

`0x8000` must be `0xC0` (HI.E): with `0x80` Timer0 gets no H-blank pulse on hardware, raster and per-line DMA die (emulators often hide it) · color-0-transparent (use index 2) · forgot `NGP_FAR` on ROM data · missing watchdog kick ·
`u8 * const` silent overflow (cast to `s16` first) · `u8 + u8` is ALSO summed on 8 bits
(cast every operand) · `int` constants are 16-bit (`512*256` = 0) · array sizes rounded to
even · the Makefile does not track headers (stale objects, green build) ·
link sprites `.rel` before maps ·
nested initialized local decl miscompiles (hoist it) · `SAVE_SIZE` must be 512 (256
unreliable) · checksum at fixed offset BEFORE terminal padding · disable the raster/Timer0
ISR before a flash write · install VBL ISR + `ei 0` or the joypad byte never updates ·
never erase the save block that holds the data (two-block journal, Storage §4.2b) · a save
slot is empty only if all 512 bytes are `0xFF` · a per-line DMA table rewritten while the
channel reads it tears — double-buffer it and swap at re-arm (DMA §5.3b) · equal sprite
priority: the LOWEST slot number is drawn on top · I/O `0x6E` is WDMOD and `0x6F` WDCR
(watchdog), NOT a flash /WE control · flash wrappers: `push sr / di / … / pop sr` (never a
closing `ei`), NEVER write WDMOD around a flash stub — clear WDCR before/after and inside the
erase stub's wait loop (101-byte stub, Storage §5.2b; switching it off killed consoles one erase
in two), return + verify the stub status
(Storage §5.2b) · console-only failure → one frozen binary + one-byte variants (Measuring §8.1).

---

## Advanced techniques (proof status in the Overview page)

- Only 2 per-line DMA triggers: vector `0x10` (Timer0 = every H-blank) and `0x11` (Timer1 cascaded). Line 151 gives no pulse. No third flow.
- Entry i of a table armed in VBlank: scroll / PO / priority show on line i; palette, window, backdrop on line i-1.
- Interrupt priority registers `0x70..0x7A`: write constants, never read-modify-write.
- Still picture: the second plane as a colour layer is the big gain, at 0 % CPU. Palette bands: use ONE backdrop for the whole picture.
- 5 sample voices: 4 buffers of 160 words, Timer2 at 8 kHz on DMA channel 2, signed samples up to +/-25, 14-25 % CPU.
- Z80: read READY, write parameters then the tick, arm the DMA before line 198. One heavy job at a time.
- Texture: 256-byte rows aligned on 64 KB, integer parts of v:u form the address. Mode 7 at 60 fps: draw into the hidden tile set, 3 levels of detail.
- Hot code in RAM: x1.6 to 1.83 measured on console; leave tables in the cartridge (data reads cost the same).
- `dec 1,bc` sets no flag: use `djnz bc,label`.
- cc900: `(s32)dx * v / d` with `v`, `d` unsigned 16-bit = signed multiply + UNSIGNED divide (wrong if `dx < 0`); `cond ? u8 : -1` gives 255; `(u32) * u16` calls the absent `C9H_mullu`.
- Register index `(xix+c)` / `(xiy+wa)` is SIGNED: a byte >= 128 reads backwards.
- 3D in tiles: the two planes as a double buffer (each owns 240 tiles, the hidden one scrolled to empty rows, swapped in VBlank); ceiling and floor = backdrop colour per line by DMA.

## Page index (full detail under `wiki/`)

**Hardware**
- `wiki/01_Hardware/Hardware-Registers.md` — full register reference, memory map, timers, interrupts, OAM/tilemap/audio tables, gotchas G1-G15.
- `wiki/01_Hardware/BIOS.md` — BIOS `SWI` calls, vectors, register bank 3, system library functions.

**CPU & Toolchain**
- `wiki/02_CPU-and-Toolchain/TLCS900-Reference.md` — registers, ABI, types, memory model, opcode encoding, mem-form ALU table, branch-free idioms, instruction costs (§37), hardware-measured CPU/interrupt/bus facts (§38).
- `wiki/02_CPU-and-Toolchain/Assembly.md` — asm syntax, gotchas, LDIRW patterns, calling convention.
- `wiki/02_CPU-and-Toolchain/Build-Toolchain.md` — C89 rules, far pointers, volatile, ISR, inline asm, ABI, known bugs, CC900 pipeline + TAC IR + C9H helpers.

**Graphics**
- `wiki/03_Graphics/Overview.md` — K2GE pipeline; pseudo-3D perspective lookup.
- `wiki/03_Graphics/Sprites-and-OAM.md` — OAM, metasprites, flip bits, 64-sprite budget, chaining, per-line PO.H/PO.V by DMA (128 sprites from 16 OAM entries, mirror, vertical stretch).
- `wiki/03_Graphics/Tilemaps-and-Scrolling.md` — SCR1/SCR2, 32x32 layout, stride blit, scroll inversion, HUD-as-tilemap, bullets drawn into a scroll plane (112 bullets + 56 sprites at 30 fps).
- `wiki/03_Graphics/Colors-and-Palettes.md` — RGB444, color-0 transparency fix, palette regions.
- `wiki/03_Graphics/Effects-and-Raster.md` — raster/HBlank effects, palette FX, bitmap, text, one-split HUD pattern.
- `wiki/03_Graphics/Pseudo-3D-Road.md` — forward-view racer: two measured engines, track format, corners that arrive (per-scanline look-ahead, double integration, distance blend), full hill recipe + acceptance bench, the five causes of a flickering horizon, objects on the road (1/d, priority, contact in world units), driving model, CPU budget, symptom→cause table.
- `wiki/03_Graphics/DMA.md` — MicroDMA, raster DMA, DMAM encoding, INTTC0 auto-rearm, safe start/wait, inline-asm sequences, source tables in ROM or Z80 RAM.
- `wiki/03_Graphics/VRAM-Queue.md` — queued VRAM updates, LDIRW CMD_COPY contract.

**Audio**
- `wiki/04_Audio/Audio.md` — sound hardware, Z80 driver, mailbox/ACK protocol, playback patterns.

**Systems**
- `wiki/05_Systems/Game-Loop.md` — main loop, VBlank sync, watchdog, frame budget, state machines, VBlank-counter roles.
- `wiki/05_Systems/Input.md` — joypad polling, edge detection, auto-repeat.
- `wiki/05_Systems/Link-Cable.md` — serial channel 0, 11 BIOS COM vectors, CTS/RTS handshake, cable-detect (`0xB1` bit2), symmetric loop, session handshake (initiator/responder), input lockstep, state exchange for a two-player racer (timeout counted in exchanges, GO timing, pumping the cable on blocking screens).
- `wiki/05_Systems/Storage-and-Saves.md` — flash save, RTC, save-struct design, two-block journal (sequence + CRC, never erase the live block), dirty-then-write-on-screen-change, save buffer as free RAM, low-battery shutdown bits, flash pitfalls.
- `wiki/05_Systems/Collision.md` — AABB/tile collision, typed enable matrix, codegen pitfalls.
- `wiki/05_Systems/Fixed-Point-Math.md` — fixed-point (8.x), LUTs, binary->BCD, compression.
- `wiki/05_Systems/Localization.md` — BIOS language detect, bilingual ROM, string tables, system font.
- `wiki/05_Systems/Debug-Tools.md` — on-device CPU profiler, ring-buffer log, runtime assert.
- `wiki/05_Systems/Measuring-Performance.md` — measurement method: wait-states first (no-wait emu runs ~3.4x too fast), name the scene, A/B/A, probe traps, measured/rejected techniques, cycles per instruction form from the cartridge, worst-turn profiling, the equivalence gate (RAM compared loop turn by loop turn, by symbol name), stack depth by witness fill and exactly by write log, ~7 800 instructions/frame from cartridge, hot code in RAM, hardware traps invisible on emulator (VRAM writes, Z80 RAM).

**Pipeline & Patterns**
- `wiki/06_Pipeline-and-Patterns/Asset-Pipeline.md` — PNG export, compression, runtime loading, tool limits.
- `wiki/06_Pipeline-and-Patterns/Translating-Commercial-ROMs.md` — translating an existing game: 4 MiB / second chip, the FF end-of-chip zone is the save, save block moves with chip size, follow the script interpreter, reference forms and false pointer sites, jump-out text blocks, VWF, accents, shared tiles, palette per cell, mono+colour, identity build, IPS release.
- `wiki/06_Pipeline-and-Patterns/Gameplay-Patterns.md` — state machines, pacing, genre patterns (shmup/platformer/puzzle/grid/racing/adventure/roguelike-procgen), imposed proportions vs random draws, difficulty quantiles, ghost car in 8 bytes/track, QR code in 16 tiles, entity management.

**Advanced Techniques**
- `wiki/07_Advanced-Techniques/Overview.md` — What runs on a real console, what is emulator only, costs, resource map, rules for combining, failed ideas, credits.
- `wiki/07_Advanced-Techniques/Per-Line-DMA.md` — Two register flows per scanline without CPU: gradients, free-form window mask, priority, latching, a mid-line probe (when the video chip reads its registers), water reflections.
- `wiki/07_Advanced-Techniques/More-Colours.md` — Second plane as a colour layer, palette bands (also with vertical scrolling), alternating images.
- `wiki/07_Advanced-Techniques/Realtime-Rendering.md` — Sprite rotation and scaling, a mode 7 floor at 60 fps, filled polygons without drawing a pixel, an inside view (corridor, canyon), 3D actors drawn into sprites, a turning model on a title screen, a 3D shooter held at 30 fps, vector lines into tiles taken on demand, a ray-cast maze (objects, sliding doors), textured polygons, a sector engine with portals and visplanes (the game SECTEURS).
- `wiki/07_Advanced-Techniques/Voxel-Terrain.md` — Flying over a relief: cheap rays, frame-rate control, objects, readability, textured and oblique versions, a lower horizon to walk in; the prerendered 3/4 diorama (height map, actor hidden to the pixel, cloud and smoke, water by palette), a seaplane over it, screen changes without a lost frame, a world eight times larger (compressed occlusion), a diorama that turns by quarters.
- `wiki/07_Advanced-Techniques/Z80-Coprocessor.md` — Light masks, path finding, bullets, an arcade road, the scroll table of a 3D corridor, an infinite world, falling sand, demo effects (plasma, tunnel, bars) and a wavetable synthesizer computed by the sound CPU, with music.
- `wiki/07_Advanced-Techniques/Sampled-Audio-Mixer.md` — Five stereo sample voices plus PSG music; sound effects over the music on the Z80, samples clocked by the Z80, two sampled voices.
- `wiki/07_Advanced-Techniques/Sprites-Beyond-64.md` — Recycling OAM entries and palettes, moving chain roots, software sprites.
- `wiki/07_Advanced-Techniques/Visual-Effects.md` — Effects with no hardware mode: full-screen video from a tile codec, palette lighting, true transparency to the pixel, a proportional font with kerning, cast shadows and fog of war, cloud shadows on a relief (and a veil), terrain destroyed to the pixel.
- `wiki/07_Advanced-Techniques/CPU-and-Memory-Techniques.md` — Hot code in RAM, overlays, collision scheduling, tile compression, compiler and assembly traps.

## Keyword router

scroll/parallax/HUD freeze -> Tilemaps, Effects-and-Raster · sprite/OAM/metasprite/flip -> Sprites-and-OAM ·
palette/color/transparent/fade -> Colors-and-Palettes · DMA/MicroDMA/LDIRW -> DMA, VRAM-Queue ·
save/flash/RTC/checksum -> Storage-and-Saves · joypad/button/edge -> Input ·
link/cable/serial/COM/multiplayer/2P/SC0/RTS/CTS/cable-detect -> Link-Cable ·
VBlank/watchdog/frame budget/state machine -> Game-Loop · interrupt/timer/vector -> Hardware-Registers, BIOS ·
benchmark/profiling/cycles/optimize/wait-states/how fast -> Measuring-Performance, TLCS900-Reference §37 ·
opcode/encoding/ABI/register -> TLCS900-Reference, Assembly · compiler/C89/far pointer/bug -> Build-Toolchain ·
PSG/Z80/SFX/music -> Audio · collision/AABB/tile -> Collision · fixed-point/LUT/BCD -> Fixed-Point-Math ·
PNG/tiles/font/asset -> Asset-Pipeline · procgen/dungeon/genre -> Gameplay-Patterns ·
racer/road/pseudo-3D/horizon/hill/corner/shear/rival -> Pseudo-3D-Road ·
QR/ghost/time attack/obstacle placement -> Gameplay-Patterns · accents/glyphs -> Localization ·
pause screen/transition/black frames -> Game-Loop ·
translation/romhack/fan translation/IPS/pointer/font hack/VWF -> Translating-Commercial-ROMs ·
stack overflow/write log/code in RAM/frame budget/Z80 RAM -> Measuring-Performance §4.10-6.5 ·
mode 7/rotation/scaling/polygon/3D/corridor/canyon/rail shooter/3D actors/title model/wireframe/vector/raycasting/Wolfenstein/Doom/sector/portal/visplane/FPS/texture mapping -> Realtime-Rendering · voxel/terrain/flight/diorama/isometric/prerendered/occlusion/height map/menu transition/rotating world -> Voxel-Terrain · window mask/gradient/fog/per-line/reflection/mid-line -> Per-Line-DMA ·
palette bands/more colours/flicker/translucent -> More-Colours · PCM/mixer/samples/voices/sound effects/drum machine -> Sampled-Audio-Mixer · path finding/bullets/corridor scroll table/infinite world/procedural/falling sand/plasma/synth on Z80 -> Z80-Coprocessor ·
more than 64 sprites/multiplex -> Sprites-Beyond-64 · overlay/tile compression/pose cache/collision wheel -> CPU-and-Memory-Techniques · video/FMV/lighting/normal map/transparency/proportional font/kerning/shadows/fog of war/destructible terrain/Worms -> Visual-Effects.
