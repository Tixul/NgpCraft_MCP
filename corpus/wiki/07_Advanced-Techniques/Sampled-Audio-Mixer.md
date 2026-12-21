# Sampled Audio Mixer

> Five sampled voices mixed in stereo by the main CPU, played by micro-DMA through the DAC, while
> the Z80 keeps playing PSG music. Buffer scheme, assembly, pitched voice, costs and traps.

Status: *console, inside a mix* (a racing test ran the mixer, the music, two per-line DMA flows and
scaled sprites together and was reported working). Two points remain open: see §7. Playing one
stream without mixing: [Audio §7.8](../04_Audio/Audio.md).

---

## 1. Architecture

```
main CPU:  mixes blocks of 160 stereo samples (20 ms) in RAM
micro-DMA: Timer2 at 8 kHz -> one word per sample -> 0x00A2 (both converters)
INTTCn:    end of a block -> re-arm the channel on the next buffer, within 125 us
Z80:       PSG music, untouched
```

One word is one stereo sample: low byte to `0xA2`, high byte to `0xA3`; silence is `0x8080`.

## 2. Timer and Channel

```c
R8(0x28) = (u8)((R8(0x28) & 0x3C) | 1);   /* T23MOD: Timer2 8-bit, clock phiT1 = 48 kHz */
R8(0x26) = 6;                              /* TREG2: 48 kHz / 6 = 8 kHz                  */
R8(0x20) = 0x87;                           /* TRUN: prescaler, Timer0, Timer1, Timer2    */
```

| Channel used | Start register | End-of-block vector | Level register |
|---|---|---|---|
| 0 | `0x7C = 0x12` | INTTC0, `0x6FF0` | `0x79` |
| 2 | `0x7E = 0x12` | INTTC2, `0x6FF8` | `0x7A` (low half) |

**Prefer channel 2**: channels 0 and 1 are then free for the two per-line video flows. Moving the
player from 0 to 2 changed nothing else.

## 3. Four Buffers, Not Two

A block lasts 20 ms, a frame 16.7 ms, so VBlank slides against block boundaries. With two buffers,
mixing sometimes started just before the end of the current block: 31 gaps per pass. With **four
buffers**, block *p + 2* is mixed while *p* plays, a whole block of margin: no gap.

```asm
_pcm_isr:                           ; INTTC2: the block has ended
        push  xwa
        push  xbc
        ld    wa,(0x6070)           ; number of the playing block
        inc   1,wa
        ld    (0x6070),wa
        cp    wa,(0x6072)           ; playing < mixed ?
        jr    c,isr_ready
        incw  1,(0x6074)            ; no: count an underrun, the old buffer plays again
isr_ready:
        ld    xbc,0x4c00            ; buffer (block & 3), 160 words each
        and   a,3
        jr    z,isr_buf
        ld    xbc,0x4d40
        dec   1,a                   ; 8-bit DEC sets Z
        jr    z,isr_buf
        ld    xbc,0x4e80
        dec   1,a
        jr    z,isr_buf
        ld    xbc,0x4fc0
isr_buf:
        ldcl  dmas2,xbc
        ld    wa,160
        ldcw  dmac2,wa
        ld    a,9
        ldcb  dmam2,a
        ldb   (0x7e),0x12
        pop   xbc
        pop   xwa
        reti
```

The Timer2 request arriving during the interrupt stays pending and is served at re-arming. Effective rate:
about 7 975 to 7 997 Hz; the difference is inaudible.

## 4. Mixing

Samples are stored **signed**, limited to ±25 so that five voices stay within ±125. The block is
filled with `0x8080`, then each voice is **added** byte by byte. No test, no clipping.

```asm
; add one voice to both sides (pan = 3); pan 1 = 0xA2 only, pan 2 = 0xA3 only
add_both:
        ld    a,(xix)               ; signed source sample
        inc   1,xix
        add   (xiy),a
        add   (xiy+1),a
        inc   2,xiy
        djnz  bc,add_both
```

- Copy the mixer to RAM.
- Cost is proportional to active voices × output samples. Playing a source sample twice does not
  halve the cost; adding one source byte to **two output words per turn** does.
- Per-voice panning is free: choose the loop.

## 5. A Voice With Variable Pitch

For an engine, wind or a siren: one 256-byte waveform aligned on 256 bytes, an 8.8 phase and a step.

```asm
        ld    xhl,0x5b00            ; waveform, 256-byte aligned
eng_loop:
        ld    l,d                   ; high byte of the phase = sample index
        ld    a,(xhl)
        ld    w,a                   ; same byte for both converters
        ld    (xiy),wa
        inc   2,xiy
        add   de,ix                 ; phase += step
        djnz  bc,eng_loop
```

Make it the **first** voice: it *writes* the block, so the silence fill disappears. Glide the step
towards its target (12 units per block) to avoid clicks. In the test the engine note followed speed, slope and
curves; tyre squeal looped on the outer side of the curve and a rush of air came from the side of an approaching rival.

## 6. Cost and Priorities

| Case | Main CPU |
|---|---|
| Playing one stream, no mixing | 2.1 % |
| Engine + squeal + effect, measured in screen lines | 13.8 % |
| Five voices, worst passage | 25 % |

In the main loop, mix first **only if less than one block is ahead**; otherwise draw first, then mix up to
three blocks ahead. A sound gap is heard, a rival redrawn one frame late is hardly seen.

> The first estimate of the engine mix was 35 %, taken from a "free loop" counter; the real cost was
> 13.8 %. The counter had changed speed because the loop itself tested more things. Time the function with
> the line counter `0x8009` instead.

## 7. What Is Still Open

- Which of `0xA2` / `0xA3` is the **left** ear: documentation says `0xA3`, not confirmed by ear.
- The audible balance between PSG music and sampled sounds. The mixed test was reported fine as a
  whole, without a separate statement on this point. A homebrew precedent switches the PSG off
  (`0xB8` / `0xB9`) around samples; the test ROM did not.

## 8. Traps

- `dec 1,bc` does **not** set the flags ([Assembly §3.1b](../02_CPU-and-Toolchain/Assembly.md)): the loop
  never ends. Use `djnz bc,label`.
- End a one-shot stream with silence samples: the converter holds its last value.
- Write `0x74` and `0x7A` as constants.
- Never let two features share a DMA channel: this was the only real conflict when everything was
  combined.

## See Also

- [Audio](../04_Audio/Audio.md) — PSG, Z80 driver, single DAC stream
- [Overview §4](Overview.md) — which timers and channels each technique takes
