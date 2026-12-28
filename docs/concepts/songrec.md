# songrec

`songrec` is an open-source Shazam-compatible audio fingerprinting client (packaged on Gentoo as `media-sound/songrec`). In the karaoke platform, it serves as the core live audio recognition engine for microphone/room listening, output-monitor listening, and continuous radio mode.

## Role in karaoke

- **Track identification:** listens to a PipeWire/PulseAudio source (either the room microphone or the active output sink monitor) for ~10 seconds and queries Shazam's fingerprint database to return artist, title, and candidate playback offsets.
- **Lyric timing anchor:** beyond naming the track, `songrec` returns `offset` values (seconds into the track at match time), which `karaoke` pairs with `time.monotonic()` to drive [dead-reckoned lyric sync](./dead-reckoned-lyric-sync.md).
- **Outlier-resistant offset estimation:** because [fingerprinting](./shazam-fingerprinting.md) can return multiple candidate matches with occasional distant outliers (e.g., matching a repeated chorus), `karaoke.identify.robust_offset()` clusters candidate offsets within a 5-second window and takes the median of the largest tight cluster.
- **TUI tie-breaking:** during desktop player detection, mic-identified tracks from `songrec` are given top priority in `preferred_player()` to break ties when multiple media players are simultaneously active.

## Operational modes using songrec

- **[Radio mode](../modes/radio.md) (`R` / `karaoke -r`):** continuous room-mic identification with duration-aware scan scheduling and timeline swapping.
- **Listen / Output mode (`--listen` / `--output`):** one-shot `songrec` lock on the microphone or sink monitor, anchored with `time.monotonic()`.
- **Record mode (`O` / `karaoke-recording`):** unattended sink-monitor FLAC capture paired with periodic `songrec` identification markers (~45s interval) for offline track slicing.

## Related

- [Radio mode](../modes/radio.md)
- [Shazam-style fingerprinting](./shazam-fingerprinting.md)
- [Dead-reckoned lyric sync](./dead-reckoned-lyric-sync.md)
- [Next-song suggestion](../next-song-suggestion.md) (its matches seed the live queue)
