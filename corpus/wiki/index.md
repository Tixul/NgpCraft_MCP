# NGPC Dev Wiki

A developer reference for programming the **Neo Geo Pocket Color** (NGPC) and its
TLCS-900/H CPU: hardware registers, graphics, audio, the CPU/toolchain, and reusable
game-programming patterns. Hardware-focused and engine-agnostic — every page documents
the machine and the techniques, not any single game or project.

> Conventions: addresses are hex (`0x8800`), CPU is the Toshiba TLCS-900/H at 6.144 MHz,
> the display is 160×152 visible with 152 visible scanlines per frame at ~60 Hz.

---

## Hardware

- **[Hardware Registers](01_Hardware/Hardware-Registers.md)** — Complete register
  reference: CPU spec table, memory map, timers (prescaler/modes/Timer3-Z80), interrupts
  (with MicroDMA), OAM, tilemaps, audio, IRQ, and the critical hardware gotchas.
- **[BIOS](01_Hardware/BIOS.md)** — BIOS calls (`SWI`), conventions, vectors, register
  bank 3, and the system library functions.

## CPU and Toolchain

- **[TLCS-900/H Reference](02_CPU-and-Toolchain/TLCS900-Reference.md)** — High-density
  CPU reference: registers, ABI / calling convention, data types, memory model, NGPC
  memory layout, opcode encoding, and the memory-form ALU encoding table.
- **[Assembly](02_CPU-and-Toolchain/Assembly.md)** — TLCS-900/H assembly: syntax,
  gotchas, `LDIRW` patterns, calling convention.
- **[Build Toolchain](02_CPU-and-Toolchain/Build-Toolchain.md)** — C compiler rules
  (C89, far pointers, `volatile`, ISR, inline ASM), memory model, the confirmed ABI,
  known compiler/linker bugs, and the CC900 toolchain internals (pipeline, TAC IR,
  runtime helpers, assembler/linker syntax).

## Graphics

- **[Graphics Overview](03_Graphics/Overview.md)** — The K2GE graphics pipeline at a glance.
- **[Sprites and OAM](03_Graphics/Sprites-and-OAM.md)** — OAM (`0x8800`), sprite palettes
  (`0x8C00`), metasprites, sprite budget, performance.
- **[Tilemaps and Scrolling](03_Graphics/Tilemaps-and-Scrolling.md)** — SCR1/SCR2 scroll
  planes, tilemaps, scrolling, HUD-as-tilemap.
- **[Colors and Palettes](03_Graphics/Colors-and-Palettes.md)** — Color/palette
  reference, indices, validation notes.
- **[Effects and Raster](03_Graphics/Effects-and-Raster.md)** — Raster/HBlank effects,
  palette FX, bitmap mode, text rendering, raster split performance.
- **[Pseudo-3D Road](03_Graphics/Pseudo-3D-Road.md)** — Forward-view racer road: two shipped
  engines measured, track format, and where the gameplay comes from; then, from a finished
  game: corners that arrive (§7), the full hill recipe with its acceptance bench (§8), the
  five causes of a flickering horizon (§9), objects on the road (§10), the driving model
  (§11), ground and scenery art (§12), CPU cost (§13) and a symptom→cause table (§14).
- **[DMA](03_Graphics/DMA.md)** — DMA usage, MicroDMA, raster DMA, performance,
  pitfalls, and the inline-ASM DMA sequences.
- **[VRAM Queue](03_Graphics/VRAM-Queue.md)** — Queued VRAM updates and the `LDIRW`
  copy contract.

## Audio

- **[Audio](04_Audio/Audio.md)** — Sound hardware, the audio driver, and playback patterns.

## Systems

- **[Game Loop](05_Systems/Game-Loop.md)** — Main loop, VBlank sync, watchdog, frame
  budget, state-machine patterns.
- **[Input](05_Systems/Input.md)** — Joypad polling, edge detection, menu/game input.
- **[Link Cable](05_Systems/Link-Cable.md)** — Serial channel 0, the 11 BIOS COM
  vectors, CTS/RTS handshake, cable-detect (`0xB1` bit2), and session handshakes.
- **[Storage and Saves](05_Systems/Storage-and-Saves.md)** — Flash save and RTC, save
  struct design, and flash hardware pitfalls.
- **[Collision](05_Systems/Collision.md)** — AABB and tile collision, shmup patterns,
  codegen pitfalls.
- **[Fixed-Point Math](05_Systems/Fixed-Point-Math.md)** — Fixed-point (8.4), LUTs,
  compression.
- **[Localization](05_Systems/Localization.md)** — BIOS language detection (EN/JP),
  bilingual ROM, string tables, system font.
- **[Debug Tools](05_Systems/Debug-Tools.md)** — On-device CPU profiler, ring-buffer
  log, runtime assert.
- **[Measuring Performance](05_Systems/Measuring-Performance.md)** — Measurement *method*:
  wait-states first, choosing the scene, A/B/A, writing emulator probes, techniques with
  measured outcomes (including the ones that backfired), and the hardware traps an
  emulator cannot show.

## Pipeline and Patterns

- **[Asset Pipeline](06_Pipeline-and-Patterns/Asset-Pipeline.md)** — PNG export,
  compression, runtime loading.
- **[Gameplay Patterns](06_Pipeline-and-Patterns/Gameplay-Patterns.md)** — State
  machines, pacing, and genre patterns (shmup, platformer, puzzle, grid, racing,
  adventure, roguelike/procedural dungeon).
- **[Translating Commercial ROMs](06_Pipeline-and-Patterns/Translating-Commercial-ROMs.md)** —
  Translating an existing game: making room on a second chip, finding and re-inserting
  text, fonts, graphics, and proving nothing else changed.

## Advanced Techniques

Results of about fifty experiments that push the hardware, each with its proof status.

- **[Overview](07_Advanced-Techniques/Overview.md)** — What runs on a real console, what is emulator only, costs, resource map, rules for combining, failed ideas, credits.
- **[Per-Line DMA](07_Advanced-Techniques/Per-Line-DMA.md)** — Two register flows per scanline without CPU: gradients, free-form window mask, priority, latching, a mid-line probe, water reflections.
- **[More Colours](07_Advanced-Techniques/More-Colours.md)** — Second plane as a colour layer, palette bands (also with vertical scrolling), alternating images.
- **[Real-Time Rendering](07_Advanced-Techniques/Realtime-Rendering.md)** — Sprite rotation and scaling, a mode 7 floor at 60 fps, filled polygons without drawing a pixel, vector lines, a ray-cast maze, textured polygons, a sector engine.
- **[Voxel Terrain](07_Advanced-Techniques/Voxel-Terrain.md)** — Flying over a relief: cheap rays, frame-rate control, objects, readability, textured and oblique versions, prerendered dioramas.
- **[Z80 Coprocessor](07_Advanced-Techniques/Z80-Coprocessor.md)** — Light masks, path finding, bullets, an arcade road, an infinite world, falling sand, demo effects and a synthesizer computed by the sound CPU, with music.
- **[Sampled Audio Mixer](07_Advanced-Techniques/Sampled-Audio-Mixer.md)** — Five stereo sample voices plus PSG music; sound effects, samples and two voices clocked by the Z80.
- **[Sprites Beyond 64](07_Advanced-Techniques/Sprites-Beyond-64.md)** — Recycling OAM entries and palettes, moving chain roots, software sprites.
- **[CPU and Memory Techniques](07_Advanced-Techniques/CPU-and-Memory-Techniques.md)** — Hot code in RAM, overlays, collision scheduling, tile compression, compiler and assembly traps.
- **[Visual Effects](07_Advanced-Techniques/Visual-Effects.md)** — Tile video, palette lighting, true transparency, a proportional font, cast and cloud shadows, terrain destroyed to the pixel.

---

## Quick start by task

| I want to… | Start here |
|------------|-----------|
| Look up a hardware register or the memory map | [Hardware Registers](01_Hardware/Hardware-Registers.md) |
| Set up the build / understand the compiler | [Build Toolchain](02_CPU-and-Toolchain/Build-Toolchain.md) |
| Write or read TLCS-900/H assembly | [Assembly](02_CPU-and-Toolchain/Assembly.md) · [TLCS-900/H Reference](02_CPU-and-Toolchain/TLCS900-Reference.md) |
| Draw sprites / scroll a background | [Sprites and OAM](03_Graphics/Sprites-and-OAM.md) · [Tilemaps and Scrolling](03_Graphics/Tilemaps-and-Scrolling.md) |
| Move data fast to VRAM | [DMA](03_Graphics/DMA.md) · [VRAM Queue](03_Graphics/VRAM-Queue.md) |
| Build a stable main loop | [Game Loop](05_Systems/Game-Loop.md) |
| Add save support | [Storage and Saves](05_Systems/Storage-and-Saves.md) |
| Link two consoles (multiplayer) | [Link Cable](05_Systems/Link-Cable.md) |
| Do a raster / HUD split | [Effects and Raster](03_Graphics/Effects-and-Raster.md) |
| Build a forward-view racer road | [Pseudo-3D Road](03_Graphics/Pseudo-3D-Road.md) |
| Go beyond the usual limits (colours, sprites, 3D, sampled sound) | [Advanced Techniques](07_Advanced-Techniques/Overview.md) |
| Make an optimization that actually measures | [Measuring Performance](05_Systems/Measuring-Performance.md) · [TLCS-900/H Reference §37](02_CPU-and-Toolchain/TLCS900-Reference.md) |
