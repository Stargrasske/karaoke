# Shazam-style audio fingerprinting

Shazam-style audio fingerprinting identifies short, noisy audio excerpts (such as room microphone recordings) by hashing combinatorial time-frequency peak pairs from a spectrogram and matching those hashes against a reference database. Because hashes encode relative time offsets between peaks, a match yields both **track identity** and **exact temporal offset** within the recording.

## Practical considerations in live sync

- **Listening window latency:** recognition requires capturing a ~10-second audio snippet before querying and receiving a response, meaning the returned `offset` is already stale by the time the client receives it — requiring compensation such as [dead-reckoned lyric sync](./dead-reckoned-lyric-sync.md).
- **Chorus ambiguity / offset outliers:** repeated musical sections (choruses, hooks) can produce valid fingerprint matches at multiple timestamps in a song. Clients like [songrec](./songrec.md) return multiple candidate match dictionaries; taking a raw mean or first element can jump to the wrong chorus, so clustering offsets within a tight window (e.g., 5s) and taking the cluster median is more robust.
- **Metadata drift across sources:** fingerprint databases often store canonical or remaster-tagged credits (e.g., `"[2020 Remaster]"`), requiring relaxed title/artist normalization when joining against external lyric databases like LRCLIB.

## Related

- [songrec](./songrec.md)
- [Radio mode](../modes/radio.md)
- [Dead-reckoned lyric sync](./dead-reckoned-lyric-sync.md)
