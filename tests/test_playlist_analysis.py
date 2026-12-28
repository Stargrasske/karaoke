"""Facts about a playlist's order and sound, and the optional Ollama write-up."""

from karaoke import playlist_analysis as pa


def _rows(years=None, bpms=None, energies=None, keys=None, genres=None, moods=None):
    n = max(len(x) for x in (years, bpms, energies, keys, genres, moods) if x)
    out = []
    for i in range(n):
        out.append({
            "year": years[i] if years else None,
            "bpm": bpms[i] if bpms else None,
            "energy": energies[i] if energies else None,
            "key": keys[i] if keys else None,
            "genre": genres[i] if genres else None,
            "mood": moods[i] if moods else None,
        })
    return out


def test_empty_playlist_has_only_the_count():
    assert pa.facts([]) == {"tracks": 0}


def test_playlist_sorted_by_year_is_called_ascending():
    years = list(range(1960, 1990))  # 30 tracks, in order
    f = pa.facts(_rows(years=years))
    assert f["sorted_by"].startswith("year (ascending")
    assert f["years"]["min"] == 1960 and f["years"]["max"] == 1989


def test_shuffled_playlist_is_not_called_sorted():
    years = [1980, 1961, 1999, 1970, 1988, 1965, 1992, 1968, 1975, 1963, 1990, 1972]
    assert pa.facts(_rows(years=years))["sorted_by"].startswith("no clear order")


def test_tempo_that_falls_across_the_night_is_reported():
    bpms = [150] * 6 + [120] * 6 + [90] * 6
    f = pa.facts(_rows(bpms=bpms))
    assert f["tempo_arc"] == "falls"
    assert f["bpm"]["median"] == 120


def test_decades_are_a_share_not_a_guess():
    f = pa.facts(_rows(years=[1961, 1968, 1972, 1979]))
    assert f["decades"] == {"1960s": 0.5, "1970s": 0.5}


def test_title_genre_is_checked_against_the_tags():
    genres = ["blues rock"] * 4 + ["punk rock"] * 2
    f = pa.facts(_rows(genres=genres), name="Genre: Blues Rock")
    assert f["title_genre_in_top_tags"] is True
    f2 = pa.facts(_rows(genres=["punk rock"] * 4), name="Genre: Folk")
    assert f2["title_genre_in_top_tags"] is False


def test_key_smoothness_is_one_for_a_single_key():
    f = pa.facts(_rows(keys=["A minor"] * 5))
    assert f["key_smoothness"] == 1.0


def test_write_up_is_skipped_when_ollama_is_down():
    assert pa.describe({"tracks": 1}, url="http://127.0.0.1:9", timeout=2) == {}


def test_reply_json_is_parsed_and_plain_text_is_kept():
    ok = pa._parse_reply('{"description": "d", "arc": "a"}')
    assert ok == {"description": "d", "arc": "a"}
    plain = pa._parse_reply("just some prose")
    assert plain == {"description": "just some prose", "arc": ""}


def test_tagline_is_skipped_when_ollama_is_down():
    assert pa.tagline("Genre: Folk", url="http://127.0.0.1:9", timeout=2) == {}


def test_tagline_model_gets_no_figures(monkeypatch):
    seen = {}

    def fake(model, system, user, url, timeout):
        seen["user"] = user
        return "Folk hearts, punk bones"

    monkeypatch.setattr(pa, "_ollama_chat", fake)
    out = pa.tagline("Decade: 1960s")
    assert "1960" not in seen["user"] and "sixties" in seen["user"]
    assert out["tagline"] == "Folk hearts, punk bones"
    assert out["model"] == pa.TAGLINE_MODEL


def test_tagline_with_a_figure_or_long_line_is_dropped(monkeypatch):
    monkeypatch.setattr(pa, "_ollama_chat", lambda *a, **k: "Rocking since 1968!")
    assert pa.tagline("Genre: Folk")["tagline"] == ""
    monkeypatch.setattr(pa, "_ollama_chat",
                        lambda *a, **k: "one two three four five six seven eight nine ten eleven twelve thirteen")
    assert pa.tagline("Genre: Folk")["tagline"] == ""


def test_artists_top_list_and_featuring_guests_come_from_the_credits():
    tracks = [
        {"artist": "Queens Of The Stone Age", "title": "Song For The Dead"},
        {"artist": "Queens Of The Stone Age / feat. Dave Grohl", "title": "Song (Live)"},
        {"artist": "65daysofstatic", "title": "Come to Me (feat. Robert Smith)"},
        {"artist": "Queens Of The Stone Age", "title": "No One Knows"},
    ]
    out = pa.facts(tracks)
    assert out["artists"]["distinct"] == 2
    assert out["artists"]["top"][0] == {"artist": "Queens Of The Stone Age", "tracks": 3}
    assert out["featuring"]["tracks"] == 2
    guests = {g["artist"] for g in out["featuring"]["guests"]}
    assert guests == {"Dave Grohl", "Robert Smith"}


def test_no_artist_data_means_no_artist_facts():
    out = pa.facts([{"year": 1990}, {"year": 1991}])
    assert "artists" not in out and "featuring" not in out


def test_popularity_names_the_most_viewed_tracks_and_artists():
    tracks = [
        {"artist": "A", "title": "x", "views": 100},
        {"artist": "B", "title": "y", "views": 5000},
        {"artist": "A feat. C", "title": "z", "views": 300},
    ]
    pop = pa.facts(tracks)["popularity"]
    assert pop["known"] == 3
    assert pop["top_tracks"][0] == {"title": "y", "artist": "B", "views": 5000}
    assert pop["top_artists"][0] == {"artist": "B", "views": 5000}
    assert pop["top_artists"][1] == {"artist": "A", "views": 400}


def test_no_views_means_no_popularity_fact():
    assert "popularity" not in pa.facts([{"artist": "A", "title": "x"}])


def test_claims_say_a_tie_as_a_tie_and_only_name_a_unique_leader():
    tied = {"tracks": 6, "artists": {"distinct": 4, "top": [
        {"artist": "A", "tracks": 2}, {"artist": "B", "tracks": 2}, {"artist": "C", "tracks": 2}]}}
    lines = pa.claims(tied)
    assert "The top count is 2 tracks, shared by A, B and C." in lines
    assert not any("has the most tracks" in x for x in lines)
    solo = {"tracks": 6, "artists": {"distinct": 4, "top": [
        {"artist": "A", "tracks": 3}, {"artist": "B", "tracks": 1}]}}
    assert "A has the most tracks, 3." in pa.claims(solo)


def test_majority_is_only_said_above_half():
    genre = {"tracks": 10, "genres_known": 10,
             "genres": [{"genre": "rock", "share": 0.4}, {"genre": "pop", "share": 0.3}]}
    lines = pa.claims(genre)
    assert "No single genre reaches half the tracks." in lines
    assert not any("majority" in x for x in lines)
    genre["genres"][0]["share"] = 0.6
    assert "A majority of tracks are rock." in pa.claims(genre)


def test_claims_carry_human_views_and_deduplicate_same_artist():
    f = {"tracks": 3, "popularity": {"top_tracks": [
        {"title": "Song", "artist": "Band", "views": 2129048516}], "top_artists": [
        {"artist": "Band", "views": 2129048516}]}}
    lines = pa.claims(f)
    assert any("2.1B views" in x for x in lines)
    assert not any("Most-viewed artist across tracks" in x for x in lines)

    f_diff = {"tracks": 3, "popularity": {"top_tracks": [
        {"title": "Song", "artist": "Band", "views": 13449715}], "top_artists": [
        {"artist": "Other", "views": 21067904}]}}
    lines2 = pa.claims(f_diff)
    assert any("13.4M views" in x for x in lines2)
    assert any("Other (21.1M total views)" in x for x in lines2)


def test_claims_grammar_for_100pct_decade_and_single_guest():
    f = {
        "tracks": 10,
        "years": {"known": 10, "min": 1970, "max": 1979, "median": 1975},
        "decades": {"1970s": 1.0},
        "featuring": {"tracks": 1, "guests": [{"artist": "Dave Grohl", "tracks": 1}]},
        "sorted_by": "no clear order (looks curated by feel or shuffled)",
    }
    lines = pa.claims(f)
    assert "All tracks are from the 1970s." in lines
    assert not any("majority (100%)" in x for x in lines)
    assert "1 track credits a featured guest; guests include Dave Grohl." in lines
    assert not any("does not follow year" in x for x in lines)


def test_journeys_prefers_normal_length_song_over_long_live_session():
    tracks = [
        {"track_id": 1, "title": "Live 20min Jam", "artist": "JamBand", "mood": "angry", "mood_summary": {
            "arc": "angry → tender", "shares": {"angry": 0.5, "tender": 0.5},
            "swing_count": 12, "swings_per_minute": 0.6, "borderline_share": 0.1,
            "swings": [{"at_s": 900.0, "from": "angry", "to": "tender", "jump": 0.9}]}},
        {"track_id": 2, "title": "Sharp Song", "artist": "Band", "mood": "sad", "mood_summary": {
            "arc": "sad → happy", "shares": {"sad": 0.5, "happy": 0.5},
            "swing_count": 4, "swings_per_minute": 1.1, "borderline_share": 0.1,
            "swings": [{"at_s": 120.0, "from": "sad", "to": "happy", "jump": 0.8}]}},
    ]
    j = pa._journeys(tracks)
    assert j["journey"]["title"] == "Sharp Song"


def test_tagline_retries_cliches_and_uses_digit_free_facts(monkeypatch):
    replies = iter(["Swing your hips, let's go!", "Velvet static through midnight air"])
    seen = {}

    def fake(model, system, user, url, timeout):
        seen["user"] = user
        return next(replies)

    monkeypatch.setattr(pa, "_ollama_chat", fake)
    f = {"moods": [{"mood": "tender", "share": 0.7}],
         "genres": [{"genre": "ambient", "share": 0.4}],
         "artists": {"top": [{"artist": "Aphex Twin", "tracks": 2}, {"artist": "65daysofstatic", "tracks": 2}]}}
    out = pa.tagline("Genre: Ambient", playlist_facts=f)
    assert out["tagline"] == "Velvet static through midnight air"
    assert "Aphex Twin" in seen["user"]
    assert "65daysofstatic" not in seen["user"]  # digits stripped out of tagline prompt
    assert not any(ch.isdigit() for ch in seen["user"])


def test_published_notice_omits_review_before_publishing():
    n = pa._notice({"description": "qwen3:4b-instruct", "tagline": "gemma3:1b"}, published=True)
    assert "Review before publishing" not in n
    assert pa.NOTICE_URL in n
    assert "qwen3:4b-instruct" in n


def test_stats_strip_formats_compact_summary_line():
    f = {
        "tracks": 99,
        "years": {"min": 1970, "max": 1979},
        "bpm": {"median": 123},
        "artists": {"distinct": 85},
        "genres": [{"genre": "progressive rock", "share": 0.12}, {"genre": "rock", "share": 0.11}],
    }
    assert pa._stats_strip(f) == "99 tracks · 1970–1979 · ~123 BPM · 85 artists · Progressive Rock, Rock"


def test_claims_variant_sends_claim_lines_and_the_json_schema(monkeypatch):
    seen = {}

    def fake(model, system, user, url, timeout, fmt=None):
        seen.update(system=system, user=user, fmt=fmt)
        return '{"description": "ok.", "arc": "model wording, ignored"}'

    monkeypatch.setattr(pa, "_ollama_chat", fake)
    f = {"tracks": 5, "years": {"known": 5, "min": 1970, "max": 1979, "median": 1976},
         "arc": "Energy falls, the tempo stays flat."}
    out = pa.describe(f, model="m", variant="claims")
    assert seen["fmt"] == pa.DESCRIBE_SCHEMA
    assert seen["user"] == "\n".join(pa.claims(f))
    assert "Energy falls, the tempo stays flat." in seen["user"]
    assert out["variant"] == "claims" and out["description"] == "ok."
    assert out["arc"] == "Energy falls, the tempo stays flat."  # computed, not the model's wording


def test_arc_sentence_says_energy_tempo_and_the_mood_turn():
    tracks = ([{"mood": "angry"}] * 3) + ([{"mood": "tender"}] * 3) + ([{"mood": "happy"}] * 3)
    s = pa._arc_sentence({"energy_arc": "falls", "tempo_arc": "flat"}, tracks)
    assert s == "Energy falls, the tempo stays flat, the dominant mood goes from angry early to happy late."
    same = [{"mood": "sad"}] * 9
    assert pa._arc_sentence({"energy_arc": "rises"}, same) == "Energy rises, the dominant mood stays sad."
    assert pa._arc_sentence({}, []) is None


def test_journey_is_a_track_with_several_swings_between_moods():
    tracks = [
        {"track_id": 1, "title": "Calm", "artist": "A", "mood": "happy", "mood_summary": {
            "arc": "happy", "shares": {"happy": 1.0}, "swing_count": 0, "borderline_share": 0.0}},
        {"track_id": 2, "title": "Sheep", "artist": "B", "mood": "sad", "mood_summary": {
            "arc": "sad → angry → sad → angry → sad", "shares": {"sad": 0.6, "angry": 0.4},
            "swing_count": 4, "swings_per_minute": 1.0, "borderline_share": 0.2,
            "swings": [{"at_s": 100.0, "from": "sad", "to": "angry", "jump": 0.5},
                       {"at_s": 200.0, "from": "angry", "to": "sad", "jump": 0.9}]}},
    ]
    j = pa._journeys(tracks)
    card = j["journey"]
    assert card["title"] == "Sheep" and card["position"] == 2 and card["swing_count"] == 4
    assert card["sentence"] == ("Sheep by B swings between sad and angry, with 4 mood swings "
                                "(biggest turn at 3:20, angry to sad).")
    assert j["saddest"]["sentence"] == "Sheep by B is the saddest track, 60% sad."
    assert "most_borderline" in j and "debatable" in j["most_borderline"]["sentence"]


def test_no_mood_timelines_means_no_journey_facts():
    assert pa._journeys([{"track_id": 1, "title": "x", "artist": "y"}]) is None


def test_lyric_quote_is_the_last_timed_line_before_the_turn():
    class Row(dict):
        def __getitem__(self, k):
            return dict.__getitem__(self, k)

    class Conn:
        def execute(self, *a, **k):
            class Cur:
                def fetchone(self_inner):
                    return Row(synced_lyrics="[00:10.00] First line of song\n[01:40.00] Harmlessly passing in the grass\n[02:30.00] Later line here\n[03:00.00] ",
                               plain_lyrics=None)
            return Cur()

    q = pa.lyric_quote(1, Conn(), at_s=50.0)
    assert q == {"line": "First line of song", "at": "0:10", "source": "synced lyrics"}
    q2 = pa.lyric_quote(1, Conn(), at_s=110.0)
    assert q2["line"] == "Harmlessly passing in the grass" and q2["at"] == "1:40"


def test_write_up_notice_says_ai_generated_local_small_models_and_links_the_doc():
    n = pa._notice({"description": "qwen3:4b-instruct", "tagline": "gemma3:1b"})
    assert n.startswith("AI-generated.")
    assert "local karaoke graph" in n and "qwen3:4b-instruct" in n and "gemma3:1b" in n
    assert pa.NOTICE_URL in n and "Review before publishing" in n


def test_lyric_quote_strips_word_timestamps_from_enhanced_lrc():
    class Row(dict):
        pass

    class Conn:
        def execute(self, *a, **k):
            class Cur:
                def fetchone(self_inner):
                    return Row(synced_lyrics="[00:50.00] <00:50.44>This <00:50.60>is <00:50.76>broken <00:51.24>quiet\n",
                               plain_lyrics=None)
            return Cur()

    q = pa.lyric_quote(1, Conn(), at_s=60.0)
    assert q["line"] == "This is broken quiet" and "<" not in q["line"] and q["at"] == "0:50"
