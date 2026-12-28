# Dead-reckoned lyric sync

Dead-reckoned lyric synchronization estimates the current playback position of a song without a live player progress API (such as MPRIS or Spotify `progress_ms`) by anchoring a monotonic clock to an audio fingerprint match offset and projecting forward.

## Formula & latency compensation

When [songrec](./songrec.md) identifies a track from a ~10s microphone capture, the reported `offset` reflects where the audio was during the capture window, not when the HTTP response arrives. To keep lyric highlighting aligned with the room audio:

$$\text{playhead}(t) = \text{offset} + (t_{\text{mono}} - t_{\text{match}}) + \text{lead}$$

In [radio mode](../modes/radio.md), `DEFAULT_LEAD_S` is calibrated to **12.6 seconds** (overridable via `--lead` on the CLI). Without this forward bias, highlighted lyrics lag a couple of lines behind the vocals.

## Re-anchoring & drift handling

- **Same track:** subsequent [fingerprint](./shazam-fingerprinting.md) matches re-anchor `offset` and `t_match` to correct clock or tempo drift.
- **Track change:** when a new track is identified, the lyric timeline swaps to the new song.
- **Non-musical gaps:** during speech, ads, or quiet passages where recognition misses, the timeline continues rendering smoothly until a new match arrives.

## Related

- [Radio mode](../modes/radio.md)
- [songrec](./songrec.md)
- [Shazam-style fingerprinting](./shazam-fingerprinting.md)
- [Audio vs video lyrics sync](../av-sync.md) — offline per-track video offset (waveform cross-correlation) for music-video playback
