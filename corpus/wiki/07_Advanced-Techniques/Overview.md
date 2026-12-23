# Advanced Techniques — Overview

> What roughly fifty experiments on the Neo Geo Pocket Color established: which techniques run on a real console, which are proven only in an
> emulator, what each one costs, which can be combined, and which ideas failed.

These pages are self-contained recipes: principle, register setup, costs, limits, traps. They build on the basics described in the other sections.

| Page | Content |
|---|---|
| [Per-Line DMA](Per-Line-DMA.md) | two flows per scanline, colour gradients, window masks, latching |
| [More Colours](More-Colours.md) | second plane as colour layer, palette bands, vertical scrolling, alternating images |
| [Real-Time Rendering](Realtime-Rendering.md) | sprite rotation and scaling, mode 7 at 60 fps, polygons without pixels, inside views, 3D actors in sprites |
| [Voxel Terrain](Voxel-Terrain.md) | flying over a relief, frame-rate control, readability, a prerendered world to live in |
| [Z80 Coprocessor](Z80-Coprocessor.md) | masks, path finding, bullets, roads, computed by the sound CPU |
| [Sampled Audio Mixer](Sampled-Audio-Mixer.md) | five stereo voices plus PSG music |
| [Sprites Beyond 64](Sprites-Beyond-64.md) | recycling, moving roots, software sprites |
| [CPU and Memory Techniques](CPU-and-Memory-Techniques.md) | code in RAM, overlays, scheduling, compression, traps |

---

## 1. Status Labels

| Label | Meaning |
|---|---|
| **console** | seen working on a real console, in its own test program |
| **console, inside a mix** | seen working on a real console as part of a larger test program |
| **console, with a reservation** | works, with a visible defect described in the text |
| **emulator only** | pixel- or byte-exact against an independent model in an emulator calibrated on console timing; not yet tried on hardware |

Cycle and percentage figures come from the calibrated emulator unless stated otherwise. Console feedback is mostly visual ("works, looks right"), not instrumented, except for
the code-in-RAM figures.

## 2. Status and Cost of Each Technique

| Technique | Status | Main CPU | Details |
|---|---|---|---|
| Two DMA flows per line (4 colours) | console, inside a mix | ~0 per line | [§5](Per-Line-DMA.md) |
| Window mask per line | console, inside a mix | 4-17 % | [§6](Per-Line-DMA.md) |
| Self-clocked sparse DMA | console (basic operation) | small | [§8](Per-Line-DMA.md) |
| Second plane as colour layer | console | 0 % | [§2](More-Colours.md) |
| Palette bands, per-line backdrop | console, with a reservation: line visible between bands | 22 % | [§3](More-Colours.md) |
| Palette bands, single backdrop, vertical scroll | console | 18 % | [§4](More-Colours.md) |
| Alternating palettes or planes | console, with a reservation: slight flicker | ~0 | [§7](More-Colours.md) |
| Colour pairs packed in palettes | emulator only | 0 | [§8](More-Colours.md) |
| Per-line sprite offset | console | ~2.4 % | [Sprites §12](../03_Graphics/Sprites-and-OAM.md) |
| Recycled sprites with palettes (160) | console | 12-15 % | [§2](Sprites-Beyond-64.md) |
| Moving chain roots (304) | console | small | [§3](Sprites-Beyond-64.md) |
| Bullets in a plane (112) | console | see page | [Tilemaps §9](../03_Graphics/Tilemaps-and-Scrolling.md) |
| Software sprites, formations | emulator only | high | [§5-6](Sprites-Beyond-64.md) |
| Stereo sample stream by DMA | console | 2.1 % | [Audio §7.8](../04_Audio/Audio.md) |
| Five-voice mixer | console, inside a mix | 14-25 % | [page](Sampled-Audio-Mixer.md) |
| Baked music player on the Z80 | console | ~0 | [Audio §11](../04_Audio/Audio.md) |
| Z80 raster tables | console | ~0 | [Audio §11.2](../04_Audio/Audio.md) |
| Z80 lantern, paths, bullets, road | console, inside a mix | 0-5.5 % | [page](Z80-Coprocessor.md) |
| Even road stripes | emulator only | 0 | [§7.1](Z80-Coprocessor.md) |
| Sprite rotation and scaling | console, inside a mix | 50 % at 60 fps | [§2](Realtime-Rendering.md) |
| Mode 7 floor | console, inside a mix | 62-75 % at 60 fps | [§4](Realtime-Rendering.md) |
| Raster polygons | console | ~72 % at 60 fps | [§5](Realtime-Rendering.md) |
| Inside view (corridor, canyon), middle colour per line | emulator only | 50-104 lines per 30 fps buffer | [§6](Realtime-Rendering.md) |
| 3D actors drawn into sprites, precomputed far, real time near | emulator only | 140-150 lines per redraw | [§7](Realtime-Rendering.md) |
| Turning model on a title screen | emulator only | one 864-word copy per frame | [§8](Realtime-Rendering.md) |
| Z80 scroll table of a corridor | emulator only | main CPU 104 → ~50 lines | [§10](Z80-Coprocessor.md) |
| Voxel terrain, combat engine | console, with a reservation: scenery hard to read | ~75 % at 30 fps | [§1-4](Voxel-Terrain.md) |
| Voxel terrain: readable, textured, oblique versions | emulator only | up to 95 % | [§5-8](Voxel-Terrain.md) |
| Precomputed diorama: pixel occlusion, seaplane, screen changes | emulator only | 30-65 % at 60 fps | [§8.1-8.3](Voxel-Terrain.md) |
| Hot code in RAM | console, measured | × 1.6 to 1.8 faster | [§1](CPU-and-Memory-Techniques.md) |
| Code overlays by CPU or DMA | console | gain +3 % in the test | [§2](CPU-and-Memory-Techniques.md) |
| Collision scheduling, tile dictionaries, pose cache | emulator only | varies | [§3-7](CPU-and-Memory-Techniques.md) |

## 3. Hardware Facts These Pages Rely On

- `0x8000` must be `0xC0` (VBlank + HI.E): with `0x80` the H-blank pin never pulses on a console.
- Only **two** per-line triggers exist: Timer0, and Timer1 cascaded on it. Line 151 gives no H-blank signal.
- Palettes, window and backdrop act on the current line; scroll, sprite offset and plane priority act on the next.
- φT1 is 48 kHz: `TREG2 = 6` gives 8 kHz.
- Data reads from the cartridge cost the same as RAM; instruction fetches do not.
- Video registers and palettes can be written during display. OAM, maps and tiles are throttled then.
- Micro-DMA can read the cartridge and Z80 RAM.
- RAM is not cleared at power-on.

## 4. Resource Map

T = timer, D = micro-DMA channel. Everything is shared among these.

| Technique | Timers | DMA | Z80 | Also takes |
|---|---|---|---|---|
| Per-line colours (4) | T0 T1 | D0 D1 | | |
| Window mask | T0 (T1) | D0 (D1) | optional | window |
| Sprite offset per line | T0 | D0 | | ROM tables |
| Palette bands | T0 T1 | none with a single backdrop | | 1 interrupt per 8 lines, the plane's 16 palettes |
| Sample stream or mixer | T2 | any one (D2 advised) | | DAC, 1.3 KB of buffers |
| Baked music | | | ~3 % | 256-byte ring |
| Z80 road | T0 T1 | D0 D1 | 57-76 % | one plane |
| Z80 bullets / paths | | | 64 % / background | OAM copy |
| Sprite rotation | | | | 16 tiles and sprites per object |
| Mode 7 | (T0 T1 for fog) | (D0 D1) | | 160-320 tiles, one plane |
| Voxel terrain | T0 T1 | D0 D1 | free | 480 tiles, most of RAM |
| Precomputed diorama | | | music | all 512 tiles, 5 KB of hot code, 2 MB ROM |
| Raster polygons | T0 T1 | D0 D1 | | both planes, window |
| Inside view + 3D actors | T0 T1 | D0 D1 | scroll table (optional) | both planes, 192 tiles, 3 sprite shadow tables |

Timer3 usually clocks the Z80 driver; with the ultralight player it is free. Channel 3 was never needed.

**One test ran everything at once**: road computed by the Z80, music, two per-line flows, two scaled opponents and sampled sounds, using T0, T1, T2, D0, D1, D2. It works on the console.

## 5. Rules for Combining

1. **Never two features on one DMA channel.** Move one: start register, end vector and level register change together.
2. **Never more than two per-line flows.** Merge neighbouring registers into one 4-byte transfer.
3. **VBlank order**: read the Z80's READY flag, send its parameters and tick, arm the DMA (before line 198), feed the music, then the rest.
4. **Keep VBlank short and regular.** Cap music refills at about 10 bytes per frame; spread status-bar updates.
5. **Give each kernel its own fixed RAM range**, and check sizes at start-up. A 4-byte variable overlapping the next one broke a whole picture.
6. **One heavy job per Z80.**
7. **Costs do not add up**; measure inside the mix.
8. **Freeze inputs** of long computations against VBlank.
9. What is heard has priority over what is seen, but only when it is urgent.

## 6. Starting Points by Genre

| Game | Foundation |
|---|---|
| Arcade racing | Z80 road, per-line sky, scaled rivals, mixer |
| Racing with free turning | mode 7 at 60 fps with levels of detail and fog |
| Shooter | bullets on the Z80 or in a plane, per-line sky, chained enemies |
| Dungeon, horror | window lantern and path finding on the Z80, translucent ghosts |
| Platformer, fighting | two planes as one rich picture; bands for vertical scrolling |
| Flight over relief | oblique precomputed view first; voxels if turning is essential |
| Adventure in a 3/4 world | precomputed diorama: a height map for the game, the actor hidden to the pixel by the scenery |
| 3D rail shooter | inside view (canyon) with the Z80 writing the scroll table, 3D actors in sprites, one game step per frame at 30 fps |

## 7. Ideas That Failed

Kept here so that nobody pays for them twice.

| Idea | Result |
|---|---|
| Palette bands loaded by DMA alone | impossible: the channels cannot be re-pointed without the CPU |
| Reloading tiles for each row | +0.6 to +0.8 dB for 15-30 % of the CPU |
| Alternating two planes to enrich a picture | no gain within the tile budget, strong flicker |
| Bands on the second plane as well | +0.07 dB, twice the copy |
| Per-line scroll to imitate forward motion | more visible change, not less |
| Third per-line flow with Timer2 | its input is not connected |
| Dithering or patterns on voxel terrain | noise, or a mesh stuck to the screen |
| Least-recently-used pose cache | slower than decoding every time |
| Compressed tiles faster than raw | never observed |
| Sorting sprites on one axis for chaining | slower than no sorting |
| DMA code loading faster than `ldirw` | equal at best |
| Painted panorama behind a few near voxel samples | looked worse than the real distant relief |
| AI image-to-image retouch of the prerendered relief | modest gain, not kept |

## 8. Credits and Prior Art

Techniques here were written and measured independently unless noted; no third-party code is included. Ideas we build on, or that others found first:

- **Thor / Shadow Of Dawn** (`ngpcdev`, MIT licence): palettes renewed every 8 lines with double buffering by row parity ("HiColor"), which our palette bands adapt to an interrupt. Also earlier work on sampled sound by
  micro-DMA, a software mode 7, 128 sprites by rewriting OAM mid-screen, and filled 3D.
- **/Mic**, *udmadac* (2012): DAC playback by micro-DMA.
- **SNK**, *Samurai Shodown! 2*: window size changed from a line interrupt, the hardware evidence that the window is taken per line.
- **NovaLogic**, *Comanche* (1992): the voxel-space principle.
- **Argonaut Software / Nintendo**, *Star Fox* (1993): the on-rails 3D shooter genre of the canyon test game (genre only, nothing else taken).
- **Vicarious Visions**, *Tony Hawk's Pro Skater 2* (GBA, 2001): a prerendered isometric level plus a height map for the game, the model of the diorama.
- Read for the voxel work (ideas only, no code): *Mars* (Tim Clarke, 1993) for colour by slope, Sik's voxel mech game on Mega Drive, juanmv94's GBA voxel demo, Tonc (Jasper Vijn) on GBA mode 7, Playdate landscape experiments.

## See Also

- [Measuring Performance](../05_Systems/Measuring-Performance.md)
- [DMA](../03_Graphics/DMA.md) · [Effects and Raster](../03_Graphics/Effects-and-Raster.md) · [Audio](../04_Audio/Audio.md)
