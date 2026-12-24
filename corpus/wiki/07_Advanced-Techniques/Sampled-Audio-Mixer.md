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

Lab: [pcm-mixer](https://github.com/Tixul/RnD/tree/main/labs/6-audio/pcm-mixer/).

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

Lab: [full-mix-racer](https://github.com/Tixul/RnD/tree/main/labs/6-audio/full-mix-racer/).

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

## 9. Sound Effects Over the Z80 Music

*Status: emulator only.*

The ultralight player sends every music byte through one routine that keeps **shadow registers** per
port (the last latch byte of each register, the data byte that followed it, the register latched
last). When a voice (register >> 1) is held by a sound effect, the music byte does not reach the PSG.
When the effect ends, the voice gets its latch, its note data (none for noise) and its volume again,
on both ports. Lab: [z80-sound-effects](https://github.com/Tixul/RnD/tree/main/labs/6-audio/z80-sound-effects/).

- 2 slots (voice 3 and noise); requests are posted by the main CPU (id + 1) **before** the tick.
- An effect is a stream of PSG writes in the music's format, preceded by its length in frames:
  1 058 bytes for 7 effects. Stereo = different volumes per port.
- Z80 busy 26 % at worst, no delay.

Checked: a Python model of the driver plus the log of the main CPU's requests gives 8 840 PSG writes
identical (61 effects, 7 at once, replacements); without effects the output equals the plain player
(3 597 images).

Trap of the bench: the writes of a heavy frame (24 bytes) overflow past the end of one emulated
frame. Compare the whole stream and its timing (nothing early, nothing a frame late), not frame by
frame.

## 10. A Sampler Clocked by the Z80

*Status: emulator only; to confirm on a console: INT5 triggering a micro-DMA.*

Micro-DMA channel 0 (mode 9: word, source +1, to `0xA2` = both converters) uses start vector `0x0C`
= INT5: each Z80 write to `0xC000` sends one sample, so the **Z80 is the sample clock** and the pitch
of a note is the length of its loop. Lab: [z80-dac-samples](https://github.com/Tixul/RnD/tree/main/labs/6-audio/z80-dac-samples/).

- `INTE45` (`0x71`) = `0x0C`: INT4 (VBlank) keeps its level, INT5 gets level 0, or the main CPU would
  take the interrupt too.
- The counted Z80 loop: `ld (0xC000),a`, tick test, `djnz` (b), `jp (hl)` into a slide of `nop`:
  period = 95 + 13 (b − 1) + 4 n Z80 cycles (steps of 4), 216..511 = 14.2..6.0 kHz.
- The Z80 reads the score (one step per 8 frames: id + b + n, then PSG bass and melody bytes) and
  posts a note sequence number; in VBlank the main CPU re-arms the micro-DMA on the new sample when
  that number changes. Fallback: vector `0x12` = Timer2 at 8 kHz.

Checked over 95 notes (132 823 DAC writes): every note is its sample, in order from the first byte;
speed within 0.93 % (the 4-cycle step), Timer2 within 0.26 %; the previous note overruns by 4
samples at most.

Trap of the bench: an emulated frame stops a little **after** line 152, so the last events of a run
belong to the next image. Unfold the line number ((line − 152) mod 199, + 199 if it goes back) or the
time stamps go backwards and correct notes look wrong.

## 11. Two Sampled Voices, One per Converter

*Status: emulator only; the console decides which converter is left.*

Channel 0: vector `0x0C` (INT5, the Z80) → `0xA3`, the **melody** (pluck, voice) at variable pitch.
Channel 1: vector `0x12` (Timer2 at 8 kHz) → `0xA2`, the **drums**. Mode 8 = byte, source +1. The
score has [melody id + 1, b, n] or [0], [drum id + 1] or [0], then PSG bytes. Lab:
[two-voice-samples](https://github.com/Tixul/RnD/tree/main/labs/6-audio/two-voice-samples/).

- **Arm one voice without disturbing the other**: each arming clears **only its own** pending
  request (INT5: `0x71` = `0x0C`; Timer2: bit 3 of `0x74`). Clearing both lost drum hits.
- **Tuning**: with 4-cycle steps the worst error at 8 000 Hz is 18 cents; instruments recorded at
  8 325 Hz (found by a sweep from 6 to 10 kHz) bring it down to 7 cents.

Checked: melody 68 notes and drums 89, each note the one in the score, none missed, bytes exact
(241 939 + 107 833); speed within 0.65 % / 0.26 %; a muted voice makes no write.

Traps of the bench: in the emulator's log the address field of a DMA write is the **source** address
(in ROM, like the code): sort by time, not by address. The mode changes a few VBlanks after the key
press: read the mode variable.

Left or right: the emulator outputs `0xA3` on the right, the official documentation says left (§7).
This ROM settles it on a console.

## See Also

- [Audio](../04_Audio/Audio.md) — PSG, Z80 driver, single DAC stream
- [Overview §4](Overview.md) — which timers and channels each technique takes
