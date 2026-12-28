"""Analyse a saved playlist: facts about its sound and order, plus an AI write-up.

The facts are computed from the database (year, tempo, energy, key, genre and mood
per track) and say how the playlist moves: whether it is sorted by year, tempo or
energy, how the tempo and energy change across the night, how smoothly the keys
follow each other, and which genres and moods it holds.

The write-up is optional. A local Ollama model turns the facts into a short
description. It is told to use only those facts, and its output is labelled as
AI-generated. It is not stored or published anywhere by this module.

Run: ``python -m karaoke.playlist_analysis <playlist_id> [--no-llm] [--model M]``
"""

from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import urllib.request
from collections import Counter
from typing import Any, Optional

from .logger import log

# Two models, two jobs. The write-up is built from the facts, so it needs the
# instruction-following model. The tagline is lyrical and sees no figures at all, so a
# small creative model is enough; gemma3:1b invents facts when it is given any.
WRITE_UP_MODEL = "qwen3:4b-instruct"
TAGLINE_MODEL = "gemma3:1b"
DECADE_WORDS = {"1950s": "fifties", "1960s": "sixties", "1970s": "seventies", "1980s": "eighties",
                "1990s": "nineties", "2000s": "two-thousands", "2010s": "twenty-tens",
                "2020s": "twenty-twenties"}
ARC_THRESHOLD = {"bpm": 8.0, "energy": 0.05}  # change needed between the thirds to call an arc
WRITE_UP_VERSION = 2  # bump when the write-up text rules change, so cached texts are redone
# A guest credit in a title or artist string: "feat. X", "ft X", "featuring X".
FEATURING = re.compile(r"\b(?:feat|ft|featuring)\.?\s+([^()\[\]\-/]+)", re.IGNORECASE)
SORT_MIN_RHO = 0.5  # rank correlation with position needed to call a playlist sorted
SORT_MIN_KNOWN = 8  # tracks with a value needed before a sort is claimed
_TAGLINE_CLICHES = ("let's go", "let’s go", "swing your hips", "let's dance", "let’s dance",
                    "dusty roads", "let's bleed", "let’s bleed", "totally tubular")
_GARBLE_RE = re.compile(r"(?:\b\d+%\s+\d+%|\bpercentile\b.*\bpercentile\b|\b(\w+)\s+\1\b)", re.IGNORECASE)


def _primary_artist(credit: Any) -> str:
    """The credit without its guest part: "Queens Of The Stone Age / feat. Dave Grohl" -> the band."""
    head = re.split(r"\s*/?\s*\b(?:feat|ft|featuring)\.?\s", str(credit), maxsplit=1, flags=re.IGNORECASE)[0]
    return " ".join(head.strip(" /").split())


def _ranks(values: list[float]) -> list[float]:
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        avg = (i + j) / 2 + 1
        for k in range(i, j + 1):
            ranks[order[k]] = avg
        i = j + 1
    return ranks


def _spearman(xs: list[float], ys: list[float]) -> Optional[float]:
    """Rank correlation of two equal-length series, or None when it is undefined."""
    if len(xs) < 3 or len(xs) != len(ys):
        return None
    rx, ry = _ranks(xs), _ranks(ys)
    mx, my = statistics.fmean(rx), statistics.fmean(ry)
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    den = (sum((a - mx) ** 2 for a in rx) * sum((b - my) ** 2 for b in ry)) ** 0.5
    return None if den == 0 else num / den


def _arc(values: list[float], threshold: float) -> Optional[str]:
    """How a series moves from its first third to its last third."""
    if len(values) < 6:
        return None
    third = len(values) // 3
    start, end = statistics.fmean(values[:third]), statistics.fmean(values[-third:])
    if end - start >= threshold:
        return "rises"
    if start - end >= threshold:
        return "falls"
    return "flat"


def _camelot(key: Optional[str]) -> Optional[str]:
    if not key:
        return None
    from .musictheory import parse_key

    parsed = parse_key(key)
    return parsed.camelot if parsed else None


def _key_smoothness(keys: list[Optional[str]]) -> Optional[float]:
    """Mean Camelot compatibility of neighbouring tracks (1 = all same key, 0 = clashing)."""
    from .dj_suggest import camelot_score

    codes = [_camelot(k) for k in keys]
    pairs = [camelot_score(a, b) for a, b in zip(codes, codes[1:]) if a and b]
    return round(statistics.fmean(pairs), 2) if pairs else None


def _arc_sentence(f: dict[str, Any], tracks: list[dict[str, Any]]) -> Optional[str]:
    """One sentence on how the night moves: energy, tempo and the dominant mood, early vs late.

    Computed from the same series as the arc claims; the write-up model does not word it.
    """
    parts = []
    energy, tempo = f.get("energy_arc"), f.get("tempo_arc")
    if energy:
        parts.append({"rises": "energy rises", "falls": "energy falls",
                      "flat": "energy stays flat"}[energy])
    if tempo:
        parts.append({"rises": "the tempo rises", "falls": "the tempo falls",
                      "flat": "the tempo stays flat"}[tempo])
    moods = [t["mood"] for t in tracks if t.get("mood")]
    n = len(tracks)
    third = n // 3
    if third >= 3 and len(moods) >= 2 * third:
        first = [t.get("mood") for t in tracks[:third] if t.get("mood")]
        last = [t.get("mood") for t in tracks[-third:] if t.get("mood")]
        if first and last:
            a = Counter(first).most_common(1)[0][0]
            b = Counter(last).most_common(1)[0][0]
            parts.append(f"the dominant mood goes from {a} early to {b} late" if a != b
                         else f"the dominant mood stays {a}")
    if not parts:
        return None
    text = ", ".join(parts)
    return text[0].upper() + text[1:] + "."


def _journeys(tracks: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """Song-level movement from the mood timelines: a journey, the most borderline, the saddest.

    Each card names the track, its mood path (arc), how many swings it has and the share of
    its duration that sits on a borderline between two moods. Nothing is guessed: a track
    without a mood timeline is simply not counted.
    """
    rows = [(i, t) for i, t in enumerate(tracks)
            if isinstance(t.get("mood_summary"), dict) and t["mood_summary"].get("shares")]
    if not rows:
        return None
    out: dict[str, Any] = {"known": len(rows)}
    bl = [float(t["mood_summary"]["borderline_share"]) for _, t in rows
          if t["mood_summary"].get("borderline_share") is not None]
    if bl:
        out["borderline_median"] = round(statistics.median(bl), 2)

    def card(i: int, t: dict[str, Any]) -> dict[str, Any]:
        s = t["mood_summary"]
        steps = [x.strip() for x in str(s.get("arc") or "").split("→") if x.strip()]
        swings = s.get("swings") or []
        big = max(swings, key=lambda sw: sw.get("jump", 0)) if swings else None
        c = {"position": i + 1, "track_id": t.get("track_id"), "title": t.get("title") or "",
             "artist": t.get("artist") or "", "arc": steps, "swing_count": s.get("swing_count", 0),
             "borderline_share": s.get("borderline_share"), "shares": s.get("shares", {}),
             "largest_swing": ({"at_s": big["at_s"], "from": big.get("from"), "to": big.get("to")}
                               if big and big.get("at_s") is not None else None)}
        c["sentence"] = _journey_sentence(c)
        return c

    journeys = [(i, t) for i, t in rows if len(set(
        x.strip() for x in str(t["mood_summary"].get("arc") or "").split("→") if x.strip())) >= 2
        and t["mood_summary"].get("swing_count", 0) >= 2]
    if journeys:
        # Prefer normal-length songs (largest turn within 8 min) ranked by swings_per_minute
        # so 20-minute live sessions / full-album rips don't hijack every Spotlight.
        def _swing_at(t: dict[str, Any]) -> float:
            sw = t["mood_summary"].get("swings") or []
            if not sw:
                return 0.0
            big = max(sw, key=lambda s: s.get("jump", 0))
            return float(big.get("at_s") or 0.0)

        normal = [(i, t) for i, t in journeys if _swing_at(t) <= 480.0]
        pool = normal or journeys
        i, t = max(pool, key=lambda it: (it[1]["mood_summary"].get("swings_per_minute", 0),
                                         it[1]["mood_summary"].get("swing_count", 0)))
        out["journey"] = card(i, t)
    bordered = [(i, t) for i, t in rows if (t["mood_summary"].get("borderline_share") or 0) > 0]
    if bordered:
        i, t = max(bordered, key=lambda it: it[1]["mood_summary"]["borderline_share"])
        out["most_borderline"] = card(i, t)
        head = f"{out['most_borderline']['title']} by {out['most_borderline']['artist']}"
        pct = _pct(out["most_borderline"]["borderline_share"])
        out["most_borderline"]["sentence"] = (
            f"{head} sits on the line between two moods for {pct} of its length, "
            "so its mood label is debatable.")
    sad = [(i, t) for i, t in rows if t["mood_summary"]["shares"].get("sad", 0) > 0]
    if sad:
        i, t = max(sad, key=lambda it: it[1]["mood_summary"]["shares"]["sad"])
        out["saddest"] = card(i, t)
        head = f"{out['saddest']['title']} by {out['saddest']['artist']}"
        out["saddest"]["sentence"] = (
            f"{head} is the saddest track, {_pct(out['saddest']['shares']['sad'])} sad.")
    return out


def _mmss(seconds: float) -> str:
    m, s = divmod(int(round(seconds)), 60)
    return f"{m}:{s:02d}"


def _journey_sentence(c: dict[str, Any]) -> str:
    """'X by Y goes from happy to sad, with 4 mood swings (biggest turn at 2:20, angry to sad).'"""
    steps = c["arc"]
    head = f"{c['title']} by {c['artist']}"
    if len(steps) >= 2 and steps[0] != steps[-1]:
        path = f"goes from {steps[0]} to {steps[-1]}"
    else:
        distinct = list(dict.fromkeys(steps))
        path = f"swings between {' and '.join(distinct[:2])}" if len(distinct) >= 2 else "stays put"
    s = f"{head} {path}, with {c['swing_count']} mood swings"
    big = c.get("largest_swing")
    if big and big.get("at_s") is not None:
        s += f" (biggest turn at {_mmss(big['at_s'])}, {big['from']} to {big['to']})"
    return s + "."


def facts(tracks: list[dict[str, Any]], name: Optional[str] = None) -> dict[str, Any]:
    """Facts about a playlist's sound and order, from per-track rows in playlist order.

    Each row may carry: year, bpm, energy, key (a label such as 'A minor'), genre,
    mood (dominant mood). Missing values are skipped, not guessed. ``name`` is the
    playlist title; a "Genre: X" title is checked against the tags it actually has.
    """
    n = len(tracks)
    out: dict[str, Any] = {"tracks": n}
    if not n:
        return out

    years = [(i, t["year"]) for i, t in enumerate(tracks) if t.get("year")]
    bpms = [(i, float(t["bpm"])) for i, t in enumerate(tracks) if t.get("bpm")]
    energies = [(i, float(t["energy"])) for i, t in enumerate(tracks) if t.get("energy") is not None]
    if years:
        ys = [y for _, y in years]
        out["years"] = {"known": len(ys), "min": min(ys), "median": int(statistics.median(ys)),
                        "max": max(ys)}
        decades = Counter(f"{(y // 10) * 10}s" for y in ys)
        out["decades"] = {d: round(c / len(ys), 2) for d, c in sorted(decades.items())}
    if bpms:
        bs = sorted(b for _, b in bpms)
        out["bpm"] = {"known": len(bs), "median": round(statistics.median(bs)),
                      "p10": round(bs[len(bs) // 10]), "p90": round(bs[(len(bs) - 1) * 9 // 10])}
        out["tempo_arc"] = _arc([b for _, b in bpms], ARC_THRESHOLD["bpm"])
    if energies:
        out["energy_arc"] = _arc([e for _, e in energies], ARC_THRESHOLD["energy"])

    # Sort: correlate each known value with the position in the playlist.
    sorts: list[tuple[float, str]] = []
    for label, series in (("year", years), ("bpm", bpms), ("energy", energies)):
        if len(series) >= SORT_MIN_KNOWN:
            rho = _spearman([i for i, _ in series], [float(v) for _, v in series])
            if rho is not None:
                sorts.append((rho, label))
    best = max(sorts, key=lambda s: abs(s[0]), default=None)
    if best and abs(best[0]) >= SORT_MIN_RHO:
        direction = "ascending" if best[0] > 0 else "descending"
        out["sorted_by"] = f"{best[1]} ({direction}, rho {best[0]:+.2f})"
    else:
        out["sorted_by"] = "no clear order (looks curated by feel or shuffled)"

    genres = [t["genre"] for t in tracks if t.get("genre")]
    out["genres_known"] = len(genres)  # 0 means the genre data is missing, not "no genre"
    if genres:
        g = Counter(genres)
        out["genres"] = [{"genre": k, "share": round(v / len(genres), 2)} for k, v in g.most_common(5)]
        # Grouped: neighbouring tracks share a genre far more often than chance.
        same = sum(1 for a, b in zip(genres, genres[1:]) if a == b)
        out["genre_neighbour_share"] = round(same / max(1, len(genres) - 1), 2)
        if name and name.lower().startswith("genre:"):
            named = name.split(":", 1)[1].strip().lower()
            top = [x["genre"] for x in out["genres"]]
            out["title_genre_in_top_tags"] = any(named in g or g in named for g in top)
            out["title_genre"] = named

    moods = [t["mood"] for t in tracks if t.get("mood")]
    if moods:
        m = Counter(moods)
        out["moods"] = [{"mood": k, "share": round(v / len(moods), 2)} for k, v in m.most_common(4)]

    artists = [_primary_artist(t["artist"]) for t in tracks if t.get("artist")]
    artists = [a for a in artists if a]
    if artists:
        ac = Counter(artists)
        out["artists"] = {"distinct": len(ac),
                          "top": [{"artist": a, "tracks": c} for a, c in ac.most_common(5)]}
        # A featured guest is named in the title ("(feat. X)") or the credit ("X feat. Y").
        guests: list[str] = []
        featured_tracks = 0
        for t in tracks:
            # Search the credit and the title separately, so a guest cannot run on into the title.
            found = [g for part in (t.get("artist") or "", t.get("title") or "")
                     for g in FEATURING.findall(part)]
            if found:
                featured_tracks += 1
                guests.extend(" ".join(g.split()) for g in found)
        out["featuring"] = {"tracks": featured_tracks,
                            "guests": [{"artist": g, "tracks": c}
                                       for g, c in Counter(guests).most_common(5)]}

    views = [(i, int(t["views"])) for i, t in enumerate(tracks) if t.get("views") is not None]
    if views:
        # YouTube view counts of the video each track uses (karaoke.youtube_views scan).
        # They measure that recording (a cover or live take can have more), not the artist.
        by_views = sorted(views, key=lambda iv: -iv[1])[:3]
        artist_views: Counter[str] = Counter()
        for i, v in views:
            if tracks[i].get("artist"):
                artist_views[_primary_artist(tracks[i]["artist"])] += v
        out["popularity"] = {
            "known": len(views),
            "median_views": int(statistics.median(v for _, v in views)),
            "top_tracks": [{"title": tracks[i].get("title") or "", "artist": tracks[i].get("artist") or "",
                            "views": v} for i, v in by_views],
            "top_artists": [{"artist": a, "views": v} for a, v in artist_views.most_common(3) if a],
        }

    smooth = _key_smoothness([t.get("key") for t in tracks])
    if smooth is not None:
        out["key_smoothness"] = smooth
    arc = _arc_sentence(out, tracks)
    if arc:
        out["arc"] = arc  # computed in code; the write-up model does not word it
    journeys = _journeys(tracks)
    if journeys:
        out["journeys"] = journeys
    return out


def _pct(share: float) -> str:
    return f"{round(share * 100)}%"


def _human_views(views: int) -> str:
    """Compact human-readable YouTube view count: 2.8B, 259M, 13.7M, 520K, 5,000."""
    if views >= 1_000_000_000:
        return f"{views / 1_000_000_000:.1f}B"
    if views >= 100_000_000:
        return f"{round(views / 1_000_000)}M"
    if views >= 1_000_000:
        return f"{views / 1_000_000:.1f}M"
    if views >= 100_000:
        return f"{round(views / 1_000)}K"
    if views >= 10_000:
        return f"{views / 1_000:.1f}K"
    return f"{views:,}"


def _listed(names: list[str]) -> str:
    """'A', 'A and B', 'A, B and C'."""
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _stats_strip(f: dict[str, Any]) -> str:
    """Deterministic scannable one-line metadata strip for published playlist descriptions."""
    parts: list[str] = []
    if f.get("tracks"):
        parts.append(f"{f['tracks']} tracks")
    y = f.get("years")
    if y:
        parts.append(f"{y['min']}–{y['max']}" if y["min"] != y["max"] else str(y["min"]))
    if f.get("bpm"):
        parts.append(f"~{f['bpm']['median']} BPM")
    if f.get("artists"):
        parts.append(f"{f['artists']['distinct']} artists")
    if f.get("genres"):
        parts.append(", ".join(g["genre"].title() for g in f["genres"][:3]))
    return " · ".join(parts)


def claims(f: dict[str, Any]) -> list[str]:
    """Plain claims computed in code, one per line. The write-up model may only phrase these.

    Comparative words are chosen here, not by the model: "largest" needs a single leader,
    "majority" needs more than half, and a tie is said as a tie. Figures are written
    exactly as they will be checked, so a rephrased number is an error the checker sees.
    """
    if not f.get("tracks"):
        return []
    out = [f"The playlist has {f['tracks']} tracks."]
    y = f.get("years")
    if y:
        out.append(f"Years run from {y['min']} to {y['max']}, median {y['median']}.")
        decades = f.get("decades", {})
        if decades:
            top_d, top_s = max(decades.items(), key=lambda kv: kv[1])
            if top_s >= 0.99:
                out.append(f"All tracks are from the {top_d}.")
            elif top_s > 0.5:
                out.append(f"A majority ({_pct(top_s)}) of tracks are from the {top_d}.")
            else:
                out.append(f"The {top_d} have the largest share of tracks, {_pct(top_s)}.")
    if f.get("bpm"):
        b = f["bpm"]
        out.append(f"Median tempo {b['median']} BPM (range {b['p10']} to {b['p90']} BPM).")
    if f.get("arc"):
        out.append(f["arc"])  # energy, tempo and mood early vs late, computed in facts()
    if f.get("sorted_by") and not f["sorted_by"].startswith("no clear order"):
        out.append(f"The order follows {f['sorted_by'].split(' (')[0]} ({f['sorted_by'].split('(')[1].split(',')[0]}).")
    if f.get("genres_known") == 0:
        out.append("Genre data is missing for this playlist.")
    if f.get("genres"):
        out.append("Top tags: " + ", ".join(f"{g['genre']} {_pct(g['share'])}"
                                            for g in f["genres"][:3]) + ".")
    if f.get("genres") and f["genres"][0]["share"] > 0.5:
        out.append(f"A majority of tracks are {f['genres'][0]['genre']}.")
    elif f.get("genres"):
        out.append("No single genre reaches half the tracks.")
    if f.get("title_genre_in_top_tags") is False:
        out.append(f"The title's genre, {f['title_genre']}, is not among the top tags.")
    if f.get("moods"):
        out.append("Mood: " + ", ".join(f"{m['mood']} {_pct(m['share'])}" for m in f["moods"][:2]) + ".")
    a = f.get("artists")
    if a:
        out.append(f"{a['distinct']} different artists.")
        top = a["top"]
        if top:
            lead = top[0]["tracks"]
            leaders = [t["artist"] for t in top if t["tracks"] == lead]
            if len(leaders) == 1:
                out.append(f"{leaders[0]} has the most tracks, {lead}.")
            else:
                out.append(f"The top count is {lead} tracks, shared by {_listed(leaders)}.")
    fe = f.get("featuring")
    if fe and fe["tracks"]:
        guests = ", ".join(g["artist"] for g in fe["guests"][:3])
        noun = "track credits" if fe["tracks"] == 1 else "tracks credit"
        out.append(f"{fe['tracks']} {noun} a featured guest; guests include {guests}.")
    p = f.get("popularity")
    if p:
        t = p["top_tracks"][0]
        out.append(f"Most-viewed YouTube video: {t['title']} by {t['artist']} ({_human_views(t['views'])} views).")
        if p["top_artists"]:
            ta = p["top_artists"][0]
            # Avoid repeating the same artist + same view count when one video accounts for it
            same_artist = _primary_artist(t["artist"]).lower() == ta["artist"].lower()
            if not same_artist or ta["views"] > t["views"] * 1.15:
                out.append(f"Most-viewed artist across tracks: {ta['artist']} ({_human_views(ta['views'])} total views).")
    return out


CLAIMS_PROMPT = (
    "You write crisp, natural liner notes for a public music playlist. "
    "The user message lists verified facts, one per line. Synthesize the most interesting "
    "facts into 2 or 3 tight, readable sentences (under 80 words) — do NOT copy the lines "
    "verbatim or dump every statistic like a spreadsheet. Highlight the sound (genres, mood "
    "or arc), standout artists or guests, and the biggest YouTube track. Keep every number "
    "and name exact; plain text only (no markdown asterisks). Never invent claims, artists, "
    "or figures not in the list. Reply as a JSON object with one key: description."
)

DESCRIBE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"description": {"type": "string"}},
    "required": ["description"],
}


def _ollama_chat(model: str, system: str, user: str, url: str, timeout: float,
                 fmt: Optional[dict[str, Any]] = None) -> str:
    payload = {
        "model": model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "stream": False,
        "think": False,  # qwen3 models otherwise spend the budget on reasoning
        "options": {"num_predict": 400, "temperature": 0.4},
    }
    if fmt is not None:
        payload["format"] = fmt  # Ollama constrains the reply to this JSON schema
    req = urllib.request.Request(f"{url}/api/chat", data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8")).get("message", {}).get("content", "")


SYSTEM_PROMPT = (
    "You write a short note about a karaoke playlist for the people running the night. "
    "Use ONLY the facts you are given. Mention a number, decade, genre or claim only if "
    "it appears in the facts; if a detail is not there, leave it out. If genres_known is 0, "
    "say the genre data is missing. Do not invent artists, songs, years or claims. "
    "If the title's genre is not among the tags, say so plainly. If artists.top is given, "
    "name the one or two artists with the most tracks. If popularity is given, name the "
    "most-viewed track or artist, and say that the views are of the YouTube video the track "
    "uses, not of the artist as a whole. Reply with a JSON object "
    'with two keys: "description" (two or three plain sentences) and "arc" (one short '
    "phrase on how the night moves).")

TAGLINE_PROMPT = (
    "Write ONE vivid, punchy liner-note tagline (4 to 9 words) for the playlist described in "
    "the user message. Match its genre and mood. No numbers, no years, no quotation marks. "
    "Avoid clichés like 'let's go', 'swing your hips', 'let's dance', 'vibes', or 'dusty roads'. "
    "Reply with the tagline only.")


def _parse_reply(text: str) -> dict[str, str]:
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        try:
            obj = json.loads(text[start:end + 1])
            if isinstance(obj, dict) and obj.get("description"):
                return {"description": str(obj["description"]).strip(),
                        "arc": str(obj.get("arc", "")).strip()}
        except json.JSONDecodeError:
            pass
    return {"description": text.strip(), "arc": ""}


def _base_url(url: Optional[str]) -> str:
    return (url or os.environ.get("OLLAMA_URL") or "http://127.0.0.1:11434").rstrip("/")


def describe(playlist_facts: dict[str, Any], model: str = WRITE_UP_MODEL,
             url: Optional[str] = None, timeout: float = 120.0,
             variant: str = "facts") -> dict[str, Any]:
    """Description and arc from the write-up model. {} if Ollama is unreachable.

    variant "facts": the facts as JSON, free prompt (the original).
    variant "claims": computed claim lines, schema-constrained JSON reply.
    """
    out: dict[str, Any] = {}
    try:
        for attempt in range(2):
            if variant == "claims":
                text = _ollama_chat(model, CLAIMS_PROMPT, "\n".join(claims(playlist_facts)),
                                    _base_url(url), timeout, fmt=DESCRIBE_SCHEMA)
            else:
                text = _ollama_chat(model, SYSTEM_PROMPT, json.dumps(playlist_facts, indent=1),
                                    _base_url(url), timeout)
            out = _parse_reply(text)
            if not _GARBLE_RE.search(out.get("description", "")) or attempt == 1:
                break
    except Exception as exc:  # network or model errors: the facts still stand alone
        log.warning("playlist analysis: Ollama write-up skipped: %s", exc)
        return {}
    if variant == "claims":
        out["arc"] = playlist_facts.get("arc", "")  # computed, never model-written
    out["model"] = model
    out["variant"] = variant
    out["ai_generated"] = True
    return out


def _tagline_name(name: str, playlist_facts: Optional[dict[str, Any]] = None) -> str:
    """The playlist title (years spelled out) plus digit-free mood/genre/artist hints."""
    for digits, word in DECADE_WORDS.items():
        name = name.replace(digits, word)
    if not playlist_facts:
        return name
    hints: list[str] = []
    moods = [m["mood"] for m in (playlist_facts.get("moods") or [])[:2] if m.get("mood")]
    if moods:
        hints.append("mood: " + ", ".join(moods))
    genres = [g["genre"] for g in (playlist_facts.get("genres") or [])[:2] if g.get("genre")]
    if genres:
        hints.append("genres: " + ", ".join(genres))
    artists = [a["artist"] for a in ((playlist_facts.get("artists") or {}).get("top") or [])[:2]
               if a.get("artist") and not any(ch.isdigit() for ch in a["artist"])]
    if artists:
        hints.append("artists: " + ", ".join(artists))
    if not hints:
        return name
    return f"{name} ({'; '.join(hints)})"


def tagline(name: str, model: str = TAGLINE_MODEL, url: Optional[str] = None,
            timeout: float = 60.0, playlist_facts: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """A punchy tagline from the tagline model. {} if Ollama is unreachable.

    The model sees only digit-free context (title + optional mood/genres/artists).
    Replies with digits, clichés, or excessive length are retried/dropped.
    """
    prompt_user = _tagline_name(name, playlist_facts=playlist_facts)
    fallback = ""
    try:
        for _ in range(3):
            text = _ollama_chat(model, TAGLINE_PROMPT, prompt_user, _base_url(url), timeout)
            line = text.strip().splitlines()[0].strip().strip("\"'“”") if text.strip() else ""
            if line and not any(ch.isdigit() for ch in line) and len(line.split()) <= 12:
                if not any(c in line.lower() for c in _TAGLINE_CLICHES):
                    return {"tagline": line, "model": model, "ai_generated": True}
                fallback = fallback or line
    except Exception as exc:
        log.warning("playlist analysis: tagline skipped: %s", exc)
        return {}
    return {"tagline": fallback, "model": model, "ai_generated": True}


def load_tracks(playlist_id: str, conn: Any) -> tuple[Optional[str], list[dict[str, Any]]]:
    """(playlist name, per-track rows in playlist order) for a saved playlist."""
    from .localcache import ensure_yt_video_views_schema

    ensure_yt_video_views_schema(conn)
    conn.commit()  # the table must exist for the query below, even if it is brand new
    head = conn.execute("SELECT name FROM saved_playlists WHERE playlist_id = %s",
                        (playlist_id,)).fetchone()
    rows = conn.execute(
        """
        SELECT spt.track_id, spt.artist, spt.title,
               a.bpm, a.energy, a.detected_key AS key,
               (SELECT v.views FROM yt_video_views v WHERE v.video_id = spt.video_id) AS views,
               (SELECT y.year FROM track_year y WHERE y.track_id = spt.track_id
                  AND y.source <> 'title-remaster' ORDER BY y.noted_at DESC LIMIT 1) AS year,
               -- Same signal the Genre rules select by: the artist's top genre, with the
               -- track's own tag only when the artist has none.
               COALESCE(
                 (SELECT ag.genre FROM artist_genres ag
                   WHERE ag.artist_normalized = lower(trim(spt.artist))
                   ORDER BY ag.weight DESC NULLS LAST LIMIT 1),
                 (SELECT g.genre FROM track_genre g WHERE g.track_id = spt.track_id)) AS genre,
               (SELECT m.summary->>'dominant' FROM track_moods m WHERE m.track_id = spt.track_id
                  ORDER BY m.updated_at DESC LIMIT 1) AS mood,
               (SELECT m.summary FROM track_moods m WHERE m.track_id = spt.track_id
                  ORDER BY m.updated_at DESC LIMIT 1) AS mood_summary
        FROM saved_playlist_tracks spt
        LEFT JOIN track_analysis a ON a.track_id = spt.track_id
        WHERE spt.playlist_id = %s
        ORDER BY spt.position
        """,
        (playlist_id,),
    ).fetchall()
    return (head or {}).get("name"), [dict(r) for r in rows]


def lyric_quote(track_id: Any, conn: Any, at_s: Optional[float] = None) -> Optional[dict[str, Any]]:
    """One lyric line for a track: the last timed line before ``at_s`` (else the first), or the
    first plain line. Lines of fewer than three words are skipped."""
    row = conn.execute(
        "SELECT synced_lyrics, plain_lyrics FROM lyrics WHERE track_id = %s "
        "AND (synced_lyrics IS NOT NULL OR plain_lyrics IS NOT NULL) "
        "ORDER BY (synced_lyrics IS NOT NULL) DESC LIMIT 1", (track_id,)).fetchone()
    if not row:
        return None
    if row["synced_lyrics"]:
        timed = []
        for line in row["synced_lyrics"].splitlines():
            m = re.match(r"^\[(\d+):(\d+(?:\.\d+)?)\]\s*(.*)$", line.strip())
            if m:
                # Enhanced LRC carries word tags (<26:37.44>This); the quote is plain text.
                text = " ".join(re.sub(r"<\d+:\d+(?:\.\d+)?>", "", m.group(3)).split())
                if len(text.split()) >= 3:
                    timed.append((int(m.group(1)) * 60 + float(m.group(2)), text))
        if timed:
            before = [x for x in timed if at_s is not None and x[0] <= at_s]
            t, text = before[-1] if before else timed[0]
            return {"line": text, "at": _mmss(t), "source": "synced lyrics"}
    plain = [x.strip() for x in (row["plain_lyrics"] or "").splitlines() if len(x.split()) >= 3]
    return {"line": plain[0], "at": None, "source": "lyrics"} if plain else None


NOTICE_URL = "https://github.com/violetina/karaoke/blob/main/docs/concepts/playlist-analysis.md"


def _notice(models: dict[str, str], *, published: bool = False) -> str:
    if published:
        return ("Auto-curated from the local karaoke graph; write-up by local models "
                f"({models['description']}, {models['tagline']}). More: {NOTICE_URL}")
    return ("AI-generated. Every figure and claim is computed from the local karaoke graph; "
            "the description and tagline are written by small local models "
            f"({models['description']}, {models['tagline']}). Review before publishing. "
            f"More: {NOTICE_URL}")


def analyse(playlist_id: str, conn: Any = None, with_llm: bool = True,
            model: str = WRITE_UP_MODEL, tagline_model: str = TAGLINE_MODEL,
            url: Optional[str] = None, variant: str = "claims") -> dict[str, Any]:
    """Facts for one saved playlist, and an AI write-up when ``with_llm``.

    The write-up is labelled AI-generated with the models that wrote it and a link to the
    concept page; the figures are computed from the local karaoke graph, not by a model.
    """
    from . import localcache

    own = conn is None
    c = conn or localcache.connect()
    try:
        name, tracks = load_tracks(playlist_id, c)
        result: dict[str, Any] = {"playlist_id": playlist_id, "name": name,
                                  "facts": facts(tracks, name=name)}
        card = (result["facts"].get("journeys") or {}).get("journey")
        if card and card.get("track_id") is not None:
            at = (card.get("largest_swing") or {}).get("at_s")
            quote = lyric_quote(card["track_id"], c, at)
            if quote:
                card["quote"] = quote  # a lyric line from the track itself, for the spotlight
    finally:
        if own:
            c.close()
    if with_llm and tracks:
        desc = describe(result["facts"], model=model, url=url, variant=variant)
        tag = tagline(name or playlist_id, model=tagline_model, url=url,
                      playlist_facts=result["facts"])
        if desc or tag.get("tagline"):
            models = {"tagline": tagline_model, "description": model}
            result["write_up"] = {
                "tagline": tag.get("tagline", ""),
                "description": desc.get("description", ""),
                "arc": desc.get("arc", ""),
                "variant": variant,
                "models": models,
                "ai_generated": True,
                "notice": _notice(models),
            }
    return result


def playlist_text(playlist_id: str, conn: Any, rule_description: str = "") -> str:
    """The text published as a playlist's YouTube description: tagline, natural AI summary,
    compact deterministic metadata strip, song spotlight, and clean public AI notice.
    Cached against the track list so it is rewritten only when tracks, models, or
    ``WRITE_UP_VERSION`` change.

    Returns "" when the write-up cannot be made (Ollama down): the caller then keeps the
    rule line alone rather than publishing without the AI label.
    """
    import hashlib

    from . import localcache

    name, tracks = load_tracks(playlist_id, conn)
    models = {"tagline": TAGLINE_MODEL, "description": WRITE_UP_MODEL}
    key = hashlib.sha256(json.dumps(
        [WRITE_UP_VERSION, name, rule_description, models,
         [t.get("track_id") for t in tracks]]).encode("utf-8")).hexdigest()
    cached = localcache.get_write_up(playlist_id, conn=conn)
    if cached and cached["content_hash"] == key:
        return cached["text"]
    res = analyse(playlist_id, conn=conn, with_llm=True)
    w = res.get("write_up") or {}
    if not w.get("description"):
        return ""
    f = res.get("facts") or {}
    parts: list[str] = []
    if w.get("tagline"):
        parts.append(w["tagline"].replace("*", ""))
    parts.append(w["description"].replace("*", ""))
    meta_lines: list[str] = []
    strip = _stats_strip(f)
    if strip:
        meta_lines.append(strip)
    spot = ((f.get("journeys") or {}).get("journey") or None)
    if spot:
        q = spot.get("quote")
        line = ""
        if q:
            when = f" at {q['at']}" if q.get("at") else ""
            line = f' — "{q["line"]}" ({when.strip()})' if when else f' — "{q["line"]}"'
        meta_lines.append(f"Spotlight: {spot['sentence']}{line}")
    if meta_lines:
        parts.append("\n".join(meta_lines))
    parts.append(_notice(w.get("models") or models, published=True))
    text = "\n\n".join(parts)
    localcache.save_write_up(playlist_id, key, text, conn=conn)
    return text


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("playlist_id")
    parser.add_argument("--no-llm", action="store_true", help="facts only, no Ollama call")
    parser.add_argument("--model", default=WRITE_UP_MODEL, help="model for the description")
    parser.add_argument("--tagline-model", default=TAGLINE_MODEL, help="model for the tagline")
    parser.add_argument("--variant", choices=["claims", "facts"], default="claims",
                        help="claims: computed claim lines (default); facts: the older JSON prompt")
    args = parser.parse_args(argv)
    res = analyse(args.playlist_id, with_llm=not args.no_llm, model=args.model,
                  tagline_model=args.tagline_model, variant=args.variant)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
