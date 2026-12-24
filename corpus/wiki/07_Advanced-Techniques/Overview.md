# Advanced Techniques — Overview

> What roughly fifty experiments on the Neo Geo Pocket Color established: which techniques run on a real console, which are proven only in an
> emulator, what each one costs, which can be combined, and which ideas failed.

These pages are self-contained recipes: principle, register setup, costs, limits, traps. They build on the basics described in the other sections.

| Page | Content |
|---|---|
| [Per-Line DMA](Per-Line-DMA.md) | two flows per scanline, colour gradients, window masks, latching |
| [More Colours](More-Colours.md) | second plane as colour layer, palette bands, vertical scrolling, alternating images |
| [Real-Time Rendering](Realtime-Rendering.md) | sprite rotation and scaling, mode 7 at 60 fps, polygons without pixels, inside views, 3D actors in sprites, vector lines, ray casting, textured polygons, a sector engine |
| [Voxel Terrain](Voxel-Terrain.md) | flying over a relief, frame-rate control, readability, a prerendered world to live in, larger and turning worlds |
| [Z80 Coprocessor](Z80-Coprocessor.md) | masks, path finding, bullets, roads, computed by the sound CPU |
| [Sampled Audio Mixer](Sampled-Audio-Mixer.md) | five stereo voices plus PSG music |
| [Sprites Beyond 64](Sprites-Beyond-64.md) | recycling, moving roots, software sprites |
| [CPU and Memory Techniques](CPU-and-Memory-Techniques.md) | code in RAM, overlays, scheduling, compression, traps |
| [Visual Effects](Visual-Effects.md) | effects with no hardware mode: tile video, palette lighting, transparency, proportional font, shadows, destructible terrain |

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
| Vector lines into tiles taken on demand | console | 157 lines for 2 objects (60 fps) | [§10](Realtime-Rendering.md) |
| Ray-cast maze, objects, sliding doors | emulator only | 330-410 lines, 30 fps (20 near objects) | [§11-13](Realtime-Rendering.md) |
| Textured polygons (spans, edges without division) | emulator only | ~354 lines, 20-30 fps | [§14](Realtime-Rendering.md) |
| Sector engine with portals, visplanes, doors, lifts; a game on it | emulator only | 550-1 070 lines, 15-20 fps | [§15](Realtime-Rendering.md) |
| Z80 scroll table of a corridor | emulator only | main CPU 104 → ~50 lines | [§10](Z80-Coprocessor.md) |
| Infinite world computed by the Z80 | emulator only (slower version: console) | ~0 (C: 43-100 %) | [§11](Z80-Coprocessor.md#11-an-infinite-world) |
| Voxel terrain, combat engine | console, with a reservation: scenery hard to read | ~75 % at 30 fps | [§1-4](Voxel-Terrain.md) |
| Voxel terrain: readable and textured versions | emulator only | up to 95 % | [§5-7](Voxel-Terrain.md) |
| Voxel terrain: precomputed oblique view | console | see page | [§8](Voxel-Terrain.md) |
| Precomputed diorama: walker with pixel occlusion | emulator only | 30-65 % at 60 fps | [§8.1](Voxel-Terrain.md) |
| Precomputed diorama: seaplane, screen changes without a lost frame | console | 30-65 % at 60 fps | [§8.2-8.3](Voxel-Terrain.md) |
| Precomputed diorama 8 × larger, compressed occlusion | emulator only | drawing median 66 lines | [§8.4](Voxel-Terrain.md) |
| Precomputed diorama turning by quarters | emulator only | ~5 black frames per turn | [§8.5](Voxel-Terrain.md) |
| Probe of when the video chip reads a register | emulator only (made for a console photo) | diagnostic | [Per-Line DMA §10](Per-Line-DMA.md#10-probing-when-the-video-chip-reads-a-register) |
| Rippling reflection, table computed by the Z80 | emulator only | ~0 (Z80 ~22 % at worst) | [Per-Line DMA §11](Per-Line-DMA.md#11-a-rippling-reflection-computed-by-the-z80) |
| Falling sand simulated by the Z80 | emulator only | copies of the changed chunks (C: all of it, 1.6 × slower) | [Z80 §12](Z80-Coprocessor.md#12-falling-sand-simulated-by-the-z80) |
| Demo effects (plasma, tunnel, bars) by the Z80 | emulator only | ~0 (Z80 48-68 %) | [Z80 §13](Z80-Coprocessor.md#13-demo-effects-computed-by-the-z80) |
| Wavetable synth on the Z80, DAC through INT5 | emulator only | ~0 | [Z80 §14](Z80-Coprocessor.md#14-the-z80-gets-a-dac-a-wavetable-synth) |
| Sound effects over the Z80 music | emulator only | ~0 (Z80 26 % at worst) | [Mixer §9](Sampled-Audio-Mixer.md#9-sound-effects-over-the-z80-music) |
| Samples clocked by the Z80, one or two voices | emulator only | ~0 (one re-arm per note) | [Mixer §10-11](Sampled-Audio-Mixer.md#10-a-sampler-clocked-by-the-z80) |
| Full-screen video from a tile codec, 15 images/s | emulator only | 93 lines on average, 180 at worst | [Visual Effects §1](Visual-Effects.md#1-full-screen-video-from-a-tile-codec) |
| Dynamic lighting by palette | emulator only | 10-36 lines in VBlank | [Visual Effects §2](Visual-Effects.md#2-dynamic-lighting-by-palette) |
| True transparency to the pixel | emulator only | most of the frame at 60 fps (tight margin) | [Visual Effects §3](Visual-Effects.md#3-true-transparency-to-the-pixel) |
| Proportional font with kerning | emulator only | ~5 lines per letter | [Visual Effects §4](Visual-Effects.md#4-a-proportional-font-with-kerning) |
| Cast shadows and fog of war | emulator only | at most 104 lines, 60 fps | [Visual Effects §5](Visual-Effects.md#5-cast-shadows-and-fog-of-war) |
| Cloud shadows following the relief, veil | emulator only | median 8 lines | [Visual Effects §6](Visual-Effects.md) |
| Terrain destroyed to the pixel, scrolling | emulator only | 31 lines, 96 with an explosion | [Visual Effects §7](Visual-Effects.md) |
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
| Vector lines | | | | one plane, 430 tiles, 3 KB of hot code |
| Infinite world | | | 25-70 %, all its 4 KB | one plane, 33 tiles, 16 palettes |
| Ray casting, textured polygons | T0 | D0 | music | both planes (480 tiles), 1.5-4.4 KB of hot code |
| Sector engine (game) | T0 | D0 | music, effects | both planes, most of RAM, 512 KB ROM |
| Larger or turning diorama | | | music | all 512 tiles, 4 MB ROM |
| Water reflection | T0 T1 | D0 D1 | table ~22 % + music | both planes (the same tiles twice) |
| Demo effects | T0 T1 | D0 D1 | 48-68 % | one plane, fixed drawings |
| Falling sand | | | 67 %, all its 4 KB | one plane |
| Z80 synth or Z80-clocked samples | (T2 for the drums) | D0 (D1) | all of it: it is the sample clock | DAC, INT5 |
| Sound effects over the music | | | 26 % at worst | the PSG voices it borrows |
| Tile video | | | music | both planes, 448 tiles, ~1 MB of ROM per 24 s |
| Palette lighting | | | music | the 16 palettes of a plane, a 24 KB table, an unrolled loop in RAM |
| True transparency | | | | plane 1 and its 16 palettes, 2 × 182 tiles |
| Proportional font | | | | a canvas of 108 tiles, 52 KB of ROM |
| Cast shadows | | | | the 16 palettes of plane 2, 31 KB of ROM |
| Cloud shadows | | | | plane 1, a second fast RAM area, 80 KB of ROM per view |
| Destructible terrain | | | | both planes, 418 fixed tile slots, a 4 KB tile pool |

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
| First-person maze | ray casting, objects in the wall columns, sliding doors; 30 fps |
| First-person shooter with rooms at several heights | sector engine (see the game SECTEURS): 15-20 fps |
| Artillery, digging | destructible terrain with copy-on-write tiles |
| Dungeon seen from above | cast shadows and fog of war, braziers by palette |
| Adventure, story with a lot of text | proportional font: twice as much text in a box |
| Sandbox toy | falling sand on the Z80, the main CPU stays free |
| Video intro or ending | tile codec, music on the Z80 |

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
| Skipping the write of transparent floor texels | the test costs as much as the write |
| Writing ceilings and floors to 0 column by column instead of a 32-bit clear | slower, computed |
| Water reflection with a mirror line computed per line | 77 % of the Z80; storing the reflection flipped in the map makes it free |
| Copying the glyph loop of the font to internal RAM | one line gained: the number of instructions is what counts |
| One long `ldir` to clear a buffer | delays the VBlank interrupt by ~38 lines; short copies instead |

## 8. Credits and Prior Art

Techniques here were written and measured independently unless noted; no third-party code is included. Ideas we build on, or that others found first:

- **Thor / Shadow Of Dawn** (`ngpcdev`, MIT licence): palettes renewed every 8 lines with double buffering by row parity ("HiColor"), which our palette bands adapt to an interrupt. Also earlier work on sampled sound by
  micro-DMA, a software mode 7, 128 sprites by rewriting OAM mid-screen, and filled 3D.
- **/Mic**, *udmadac* (2012): DAC playback by micro-DMA.
- **SNK**, *Samurai Shodown! 2*: window size changed from a line interrupt, the hardware evidence that the window is taken per line.
- **NovaLogic**, *Comanche* (1992): the voxel-space principle.
- **W. E. Lorensen and H. E. Cline** (SIGGRAPH 1987, marching cubes): the corner-based tile choice of the infinite world is its 2D form, marching squares.
- **J. E. Bresenham** (IBM Systems Journal, 1965): the line algorithm of the vector lines; the vector arcade machines in general for their look (genre only, no game in particular).
- **Argonaut Software / Nintendo**, *Star Fox* (1993): the on-rails 3D shooter genre of the canyon test game (genre only, nothing else taken).
- **Vicarious Visions**, *Tony Hawk's Pro Skater 2* (GBA, 2001): a prerendered isometric level plus a height map for the game, the model of the diorama.
- **Nintendo**, *Pilotwings* (1990): the idea of scored flying events (voxel-readable, voxel-horizon, voxel-seaplane). No graphics, sound, text or level taken.
- **id Software**, *Wolfenstein 3D* (1992) and *Doom* (1993, source published 1997): grid ray casting with scaled objects and sliding doors; convex sectors with portals, a window of lines per column, visplanes and spans for the floors, sprites clipped by the walls in front ("drawsegs"). Also described by Fabien Sanglard, *Game Engine Black Book: Doom*. Ideas only: no level, graphics or code taken.
- **Ken Silverman**, the Build engine (1995): sectors joined by portals.
- **Lode Vandevenne**, "Raycasting" tutorial (lodev.org): the camera-plane method (no trigonometry, no fish-eye correction) and its sprite part.
- **Chris Hecker**, articles on perspective texture mapping (1995-96): affine spans and exact 1/z, u/z interpolation.
- **DMA Design**, *Lemmings* (1991), and **Team17**, *Worms* (1995): the genre of the destructible terrain (genre only).
- **Falling Sand Game** (2005) and **Dan-Ball**, *Powder Game*: the genre of falling-sand toys behind z80-sand (genre only, no code taken).
- Classic techniques with no single author, rewritten here: per-line water reflections, the demoscene plasma, tunnel and colour bars, tile-based video codecs, wavetable synthesis, sound effects that borrow a music voice, the roguelike field of view and fog of war, pair kerning of proportional fonts.
- Read for the voxel work (ideas only, no code): *Mars* (Tim Clarke, 1993) for colour by slope, Sik's voxel mech game on Mega Drive, juanmv94's GBA voxel demo, Tonc (Jasper Vijn) on GBA mode 7, Playdate landscape experiments.

## See Also

- [Measuring Performance](../05_Systems/Measuring-Performance.md)
- [DMA](../03_Graphics/DMA.md) · [Effects and Raster](../03_Graphics/Effects-and-Raster.md) · [Audio](../04_Audio/Audio.md)
