"""Smart playlists: shaping, flow order, and in-place syncing."""
from unittest.mock import MagicMock

import pytest

from karaoke import dj_suggest, smart_playlists as sp


def _row(tid, artist, title="Song"):
    return {"track_id": tid, "artist": artist, "title": f"{title} {tid}" if title == "Song" else title,
            "url": f"https://music.youtube.com/watch?v=vid{tid:08d}", "kind": "youtube_music"}


def test_song_key_drops_version_tags():
    assert sp.song_key("Call Me (12'' Version)") == "call me"
    assert sp.song_key("Call Me - 2001 Remaster") == "call me"
    assert sp.song_key("Heroes [feat. Tove Lo]") == "heroes"


def test_cap_allows_two_per_act_and_no_second_version_of_a_song():
    rows = [_row(1, "Blondie", "Call Me"), _row(2, "Blondie", "Call Me (12'' Version)"),
            _row(3, "Blondie", "Atomic"), _row(4, "Blondie", "Maria"), _row(5, "Bowie", "Heroes")]
    out = sp.cap_per_act(rows)
    assert [r["track_id"] for r in out] == [1, 3, 5]


def test_cap_keeps_one_version_of_a_song_across_acts():
    rows = [_row(1, "Muddy Waters", "Who's Gonna Be Your Sweet Man"),
            _row(2, "Rory Gallagher & Muddy Waters", "Who's Gonna Be Your Sweet Man"),
            _row(3, "Rory Gallagher", "Bullfrog Blues")]
    assert [r["track_id"] for r in sp.cap_per_act(rows)] == [1, 3]


def test_cap_stops_at_the_limit():
    rows = [_row(i, f"Act {i}") for i in range(10)]
    assert len(sp.cap_per_act(rows, limit=4)) == 4


def test_flow_order_follows_the_best_next_song(monkeypatch):
    rows = [_row(1, "A"), _row(2, "B"), _row(3, "C"), _row(4, "D")]
    tracks = {r["track_id"]: dj_suggest.Track(r["track_id"]) for r in rows}
    monkeypatch.setattr(dj_suggest, "_load", lambda ids, conn, osc: tracks)
    # Each song is followed best by the next id up, except 1 -> 3.
    best_next = {1: 3, 3: 2, 2: 4}
    ids = {id(t): tid for tid, t in tracks.items()}

    def score(seed, cand, strategy):
        return 1.0 if best_next.get(ids[id(seed)]) == ids[id(cand)] else 0.1
    monkeypatch.setattr(dj_suggest, "score", score)
    out = sp.flow_order(rows, MagicMock(), None)
    assert [r["track_id"] for r in out] == [1, 3, 2, 4]


def test_flow_order_keeps_one_act_apart_when_it_can(monkeypatch):
    rows = [_row(1, "A"), _row(2, "A"), _row(3, "B")]
    tracks = {r["track_id"]: dj_suggest.Track(r["track_id"]) for r in rows}
    monkeypatch.setattr(dj_suggest, "_load", lambda ids, conn, osc: tracks)
    monkeypatch.setattr(dj_suggest, "score", lambda s, c, st: 0.9 if c is tracks[2] else 0.5)
    out = sp.flow_order(rows, MagicMock(), None)
    assert [r["track_id"] for r in out] == [1, 3, 2]


def test_push_creates_a_missing_playlist():
    yt = MagicMock()
    yt.create_playlist.return_value = "PLnew"
    rule = sp.Rule("Smart: Test", "desc", lambda c, o: [])
    pid = sp.push_ytmusic(rule, [_row(1, "A"), _row(2, "B")], yt, existing={})
    assert pid == "PLnew"
    yt.create_playlist.assert_called_once_with(
        "Smart: Test", description="desc", video_ids=["vid00000001", "vid00000002"],
        privacy_status="PUBLIC")


def test_push_replaces_contents_in_place():
    yt = MagicMock()
    yt.get_playlist.return_value = {"tracks": [
        {"videoId": "vid00000001", "setVideoId": "s1"},
        {"videoId": "old00000009", "setVideoId": "s9"}]}
    rule = sp.Rule("Smart: Test", "desc", lambda c, o: [])
    pid = sp.push_ytmusic(rule, [_row(1, "A"), _row(2, "B")], yt,
                          existing={"smart: test": "PLold"})
    assert pid == "PLold"                       # same id: links keep working
    yt.create_playlist.assert_not_called()
    yt.remove_playlist_items.assert_called_once_with(
        "PLold", [{"videoId": "old00000009", "setVideoId": "s9"}])
    yt.add_playlist_items.assert_called_once_with("PLold", ["vid00000002"], duplicates=True)


def test_save_local_keeps_a_known_youtube_link(monkeypatch):
    saved = {}
    monkeypatch.setattr("karaoke.localcache.delete_saved_playlist", lambda pid, conn=None: None)
    monkeypatch.setattr("karaoke.localcache.save_playlist",
                        lambda pid, name, **kw: saved.update(pid=pid, name=name, **kw))
    conn = MagicMock()
    conn.execute.return_value.fetchone.return_value = {"url": "https://music.youtube.com/playlist?list=PLx"}
    rule = sp.Rule("Smart: Dreamy", "floating", lambda c, o: [])
    assert sp.save_local(rule, [_row(1, "A")], conn) == "smart-smart-dreamy"
    assert saved["url"].endswith("PLx")
    assert saved["source_kind"] == "smart"
    assert saved["tracks"][0]["video_id"] == "vid00000001"


def test_refresh_dry_run_saves_nothing(monkeypatch):
    rule = sp.Rule("Smart: Test", "desc", lambda c, o: [1, 2])
    monkeypatch.setattr(sp, "RULES", (rule,))
    monkeypatch.setattr(sp, "build", lambda r, c, o: [_row(1, "A"), _row(2, "B")])
    monkeypatch.setattr(sp, "save_local", lambda *a, **k: pytest.fail("saved on a dry run"))
    out = sp.refresh(dry_run=True, conn=MagicMock(), os_client=MagicMock())
    assert out == [{"name": "Smart: Test", "count": 2, "first": ["A - Song 1", "B - Song 2"]}]


def test_every_rule_has_a_distinct_name():
    names = [r.name for r in sp.RULES]
    assert len(names) == len(set(names))
    assert all(n.startswith(("Genre: ", "Smart: ", "Decade: ")) for n in names)


def test_genre_penalty_grades_same_related_unrelated_unknown():
    assert sp.genre_penalty("rock", "rock") == sp.GENRE_PENALTY["same"]
    assert sp.genre_penalty("rock", "punk") == sp.GENRE_PENALTY["related"]
    assert sp.genre_penalty("punk", "country") == sp.GENRE_PENALTY["unrelated"]
    assert sp.genre_penalty(None, "jazz") == sp.GENRE_PENALTY["unknown"]


def test_each_song_takes_the_family_its_list_leans_to():
    options = {1: ["electronic", "pop", "rock"], 2: ["rock"], 3: ["rock", "punk"], 4: ["pop"]}
    fam = sp.assign_families(options, {})
    assert fam == {1: "rock", 2: "rock", 3: "rock", 4: "pop"}


def test_a_genre_less_song_borrows_its_sound_alikes_family():
    tracks = {1: dj_suggest.Track(1, clap=[1.0, 0.0]), 2: dj_suggest.Track(2, clap=[0.99, 0.1]),
              3: dj_suggest.Track(3, clap=[0.0, 1.0]), 4: dj_suggest.Track(4, clap=[0.1, 1.0])}
    fam = sp.assign_families({1: [], 2: ["jazz"], 3: [], 4: ["metal"]}, tracks)
    assert fam[1] == "jazz" and fam[3] == "metal"


def test_a_genre_less_song_with_no_close_sound_stays_unknown():
    tracks = {1: dj_suggest.Track(1, clap=[1.0, 0.0]), 2: dj_suggest.Track(2, clap=[0.0, 1.0])}
    assert sp.assign_families({1: [], 2: ["jazz"]}, tracks)[1] is None


def test_odd_one_out_genres_only_fill():
    rows = [_row(i, f"Act {i}") for i in range(1, 7)]
    fam = {1: "rock", 2: "country", 3: "rock", 4: "rock", 5: None, 6: "rock"}
    kept = sp.prefer_common_families(rows, fam, limit=5)
    assert [r["track_id"] for r in kept] == [1, 3, 4, 5, 6]
    assert len(sp.prefer_common_families(rows, fam, limit=10)) == 6


def test_a_family_of_more_than_five_plays_as_one_block(monkeypatch):
    rows = [_row(i, f"Act {i}") for i in range(1, 10)]
    tracks = {r["track_id"]: dj_suggest.Track(r["track_id"]) for r in rows}
    monkeypatch.setattr(dj_suggest, "score", lambda s, c, st: 0.5)
    fam = {1: "rock", 2: "jazz", 3: "rock", 4: "jazz", 5: "rock", 6: "rock", 7: "rock",
           8: "rock", 9: "jazz"}
    out = [r["track_id"] for r in sp.flow_order(rows, MagicMock(), None, families=fam, tracks=tracks)]
    rock = [i for i, t in enumerate(out) if fam[t] == "rock"]
    assert rock == list(range(rock[0], rock[0] + 6))


def test_flow_prefers_the_smaller_emotional_jump(monkeypatch):
    rows = [_row(1, "A"), _row(2, "B"), _row(3, "C")]
    tracks = {1: dj_suggest.Track(1, end=(0.8, 0.5, "joyful")),
              2: dj_suggest.Track(2, start=(-0.8, -1.0, "sad")),
              3: dj_suggest.Track(3, start=(0.7, 0.4, "joyful"))}
    monkeypatch.setattr(dj_suggest, "score", lambda s, c, st: 0.5)
    out = sp.flow_order(rows, MagicMock(), None, tracks=tracks)
    assert [r["track_id"] for r in out] == [1, 3, 2]


def test_genre_less_songs_can_sit_inside_a_block(monkeypatch):
    rows = [_row(i, f"Act {i}") for i in range(1, 10)]
    tracks = {r["track_id"]: dj_suggest.Track(r["track_id"]) for r in rows}
    # Song 9 (no genre) follows song 1 best; everything else is level.
    monkeypatch.setattr(dj_suggest, "score",
                        lambda s, c, st: 0.9 if (s.track_id, c.track_id) == (1, 9) else 0.5)
    fam = {i: "rock" for i in range(1, 8)} | {8: "jazz", 9: None}
    out = [r["track_id"] for r in sp.flow_order(rows, MagicMock(), None, families=fam, tracks=tracks)]
    assert out[1] == 9
    rock = [i for i, t in enumerate(out) if fam[t] == "rock"]
    assert all(fam[out[i]] in ("rock", None) for i in range(rock[0], rock[-1] + 1))


def test_two_spellings_of_one_artist_are_one_act():
    rows = [_row(1, 'Bonnie "Prince" Billy'), _row(2, "Bonnie Prince Billy"),
            _row(3, "Bonnie 'Prince' Bill"), _row(4, "Bowie")]
    acts = {1: "bpb", 2: "bpb", 3: "bpb"}
    assert [r["track_id"] for r in sp.cap_per_act(rows, acts=acts)] == [1, 2, 4]
    assert len(sp.cap_per_act(rows)) == 4


def test_act_keys_prefer_the_first_credited_mbid(monkeypatch):
    from karaoke import localcache

    rows = [_row(1, "Gorillaz, Fatoumata Diawara"), _row(2, "The Slits")]
    conn = MagicMock()
    conn.execute.return_value.fetchall.return_value = [{"track_id": 1, "mbid": "gorillaz-mbid"}]
    monkeypatch.setattr(localcache, "table_exists", lambda c, t: True)
    assert sp.act_keys(rows, conn) == {1: "gorillaz-mbid", 2: "slits"}


def test_flow_order_keeps_one_act_apart_across_spellings(monkeypatch):
    rows = [_row(1, "Bonnie Prince Billy"), _row(2, 'Bonnie "Prince" Billy'), _row(3, "Bowie")]
    tracks = {r["track_id"]: dj_suggest.Track(r["track_id"]) for r in rows}
    monkeypatch.setattr(dj_suggest, "score", lambda s, c, st: 0.9 if c.track_id == 2 else 0.5)
    out = sp.flow_order(rows, MagicMock(), None, tracks=tracks, acts={1: "bpb", 2: "bpb"})
    assert [r["track_id"] for r in out] == [1, 3, 2]


def test_a_weak_family_is_not_an_option():
    from karaoke import localcache

    with localcache.connect() as conn:
        localcache.ensure_artist_genres_table(conn)
        for genre, broad, w in (("progressive rock", "rock", 13), ("art rock", "rock", 11),
                                ("jazz fusion", "jazz", 9), ("modern classical", "classical", 4)):
            conn.execute("INSERT INTO artist_genres VALUES ('frank zappa', %s, %s, %s, 'musicbrainz', 0)",
                         (genre, broad, w))
        conn.commit()
        assert sp.genre_options([_row(1, "Frank Zappa")], conn) == {1: ["rock"]}


def test_decade_lists_exist_and_cover_every_year_once():
    names = [r.name for r in sp.RULES if r.name.startswith("Decade: ")]
    assert names[0] == "Decade: Before 1960" and names[-1] == "Decade: 2020s"
    spans = [(first, last) for _, first, last in sp.DECADES]
    assert all(b[0] == a[1] + 1 for a, b in zip(spans, spans[1:]))


def test_decade_ids_rank_by_play_count_other_lists_and_lyrics_and_skip_reissue_years():
    from karaoke import localcache, release_year

    with localcache.connect() as conn:
        release_year.ensure_schema(conn)
        for tid, plays in ((1, 0), (2, 3), (3, 0), (4, 0), (5, 0), (6, 0)):
            conn.execute("INSERT INTO tracks (track_id, artist, title, play_count)"
                         " VALUES (%s, %s, %s, %s)", (tid, f"A{tid}", f"T{tid}", plays))
        for tid, year, source in ((1, 1994, "album"), (2, 1991, "recording"), (3, 1999, "title"),
                                  (4, 1995, "title-remaster"), (5, 1989, "album"),
                                  (6, 2001, "album")):
            conn.execute("INSERT INTO track_year (track_id, year, source, noted_at)"
                         " VALUES (%s,%s,%s,0)", (tid, year, source))
        conn.execute("INSERT INTO lyrics (track_id, kind, synced_lyrics, plain_lyrics, source)"
                     " VALUES (1, 'approved', '[00:01.00]hi', 'hi', 'lrclib')")
        # track 3 was picked by two other smart lists; the list being built does not count
        for pid in ("smart-dreamy", "smart-party", "smart-decade-1990s"):
            conn.execute("INSERT INTO saved_playlists (playlist_id, name, source_kind,"
                         " created_at, updated_at) VALUES (%s, %s, 'smart', 0, 0)",
                         (pid, {"smart-dreamy": "Smart: Dreamy", "smart-party": "Smart: Party",
                                "smart-decade-1990s": "Decade: 1990s"}[pid]))
            conn.execute("INSERT INTO saved_playlist_tracks (playlist_id, position, track_id, artist, title)"
                         " VALUES (%s, 0, 3, 'A3', 'T3')", (pid,))
        conn.commit()
        ids = sp.decade_ids(conn, 1990, 1999, exclude_playlist="Decade: 1990s")
        # 2: 3 plays (6.0); 3: two other lists (3.0); 1: synced lyrics (1.0).
        # 4 (reissue year), 5 (1989) and 6 (2001) are not in the decade.
        assert ids == [2, 3, 1]


def test_rotate_candidates_moves_unplayed_tail_up_and_demotes_played_and_head():
    rows = [_row(i, f"Act {i}") for i in range(1, 8)]
    # Previous list had tracks 1..6 in positions 1..6 (head_cut = 6 // 3 = 2 -> [1, 2]).
    # Track 6 at the tail was played (play_count=2); tracks 3, 4, 5 at the tail were not played.
    # Track 7 is a fresh unplayed entrant not on the previous list.
    prev_pos = {1: 1, 2: 2, 3: 3, 4: 4, 5: 5, 6: 6}
    play_counts = {1: 0, 2: 0, 3: 0, 4: 0, 5: 0, 6: 2, 7: 0}
    rotated, stale = sp.rotate_candidates(rows, prev_pos, play_counts)
    # Unplayed tail from end upward (5, 4, 3), then fresh (7), then old head (1, 2), then played (6).
    assert [r["track_id"] for r in rotated] == [5, 4, 3, 7, 1, 2, 6]
    assert stale == {1, 2, 6}


def test_flow_order_penalizes_stale_tracks_so_fresh_songs_lead(monkeypatch):
    rows = [_row(5, "Tail"), _row(1, "OldHead"), _row(4, "TailTwo")]
    tracks = {r["track_id"]: dj_suggest.Track(r["track_id"]) for r in rows}
    monkeypatch.setattr(dj_suggest, "_load", lambda ids, conn, osc: tracks)
    # OldHead (1) has a slightly higher raw score from 5 (0.8 vs 0.7), but STALE_PENALTY=0.25
    # keeps TailTwo (4) ahead of OldHead (1).
    monkeypatch.setattr(dj_suggest, "score",
                        lambda s, c, st: 0.8 if c.track_id == 1 else 0.7)
    out = sp.flow_order(rows, MagicMock(), None, tracks=tracks, stale_ids={1})
    assert [r["track_id"] for r in out] == [5, 4, 1]


def test_push_ytmusic_reorders_when_playlist_rotates():
    yt = MagicMock()
    yt.get_playlist.return_value = {"tracks": [
        {"videoId": "vid00000001", "setVideoId": "s1"},
        {"videoId": "vid00000002", "setVideoId": "s2"}]}
    rule = sp.Rule("Smart: Test", "desc", lambda c, o: [])
    # Rotated: track 2 is now first, track 1 moved to the end.
    pid = sp.push_ytmusic(rule, [_row(2, "B"), _row(1, "A")], yt,
                          existing={"smart: test": "PLold"})
    assert pid == "PLold"
    # Nothing stays in place before the rotated opener, so the tail is re-appended in order.
    yt.remove_playlist_items.assert_called_once_with("PLold", [
        {"videoId": "vid00000002", "setVideoId": "s2"},
        {"videoId": "vid00000001", "setVideoId": "s1"}])
    yt.add_playlist_items.assert_called_once_with(
        "PLold", ["vid00000002", "vid00000001"], duplicates=True)


def test_push_one_missing_song_does_not_drop_the_rest():
    # Wanted A, X, B, C; X is not on YouTube yet. The old matcher stopped at X and
    # removed B and C too. Only the tail from X is re-appended.
    yt = MagicMock()
    yt.get_playlist.return_value = {"tracks": [
        {"videoId": "canon0000001", "setVideoId": "s1", "title": "Song 1", "artists": [{"name": "A"}]},
        {"videoId": "canon0000002", "setVideoId": "s2", "title": "Song 2", "artists": [{"name": "B"}]},
        {"videoId": "canon0000003", "setVideoId": "s3", "title": "Song 3", "artists": [{"name": "C"}]}]}
    rule = sp.Rule("Smart: Test", "desc", lambda c, o: [])
    sp.push_ytmusic(rule, [_row(1, "A"), _row(9, "X"), _row(2, "B"), _row(3, "C")], yt,
                    existing={"smart: test": "PLold"})
    yt.remove_playlist_items.assert_called_once_with("PLold", [
        {"videoId": "canon0000002", "setVideoId": "s2"},
        {"videoId": "canon0000003", "setVideoId": "s3"}])
    yt.add_playlist_items.assert_called_once_with(
        "PLold", ["vid00000009", "vid00000002", "vid00000003"], duplicates=True)


def test_push_matches_an_act_with_a_bracketed_alias():
    yt = MagicMock()
    yt.get_playlist.return_value = {"tracks": [
        {"videoId": "canon0000001", "setVideoId": "s1", "title": "Too Old To Die Young",
         "artists": [{"name": "Brother Dege (AKA Dege Legg)"}]}]}
    rule = sp.Rule("Smart: Test", "desc", lambda c, o: [])
    sp.push_ytmusic(rule, [_row(1, "Brother Dege", "Too Old To Die Young")], yt,
                    existing={"smart: test": "PLold"})
    yt.remove_playlist_items.assert_not_called()
    yt.add_playlist_items.assert_not_called()


def test_push_keeps_the_canonical_video_of_the_same_song():
    # YouTube holds another video ID for the same song (and the artist is credited
    # as "B & C"): nothing is wanted removed or re-added, so repeat runs are quiet.
    yt = MagicMock()
    yt.get_playlist.return_value = {"tracks": [
        {"videoId": "canon0000001", "setVideoId": "s1", "title": "Song 1",
         "artists": [{"name": "A"}]},
        {"videoId": "canon0000002", "setVideoId": "s2", "title": "Song 2 (Original Mix)",
         "artists": [{"name": "B & C"}]}]}
    rule = sp.Rule("Smart: Test", "desc", lambda c, o: [])
    sp.push_ytmusic(rule, [_row(1, "A"), _row(2, "B")], yt, existing={"smart: test": "PLold"})
    yt.remove_playlist_items.assert_not_called()
    yt.add_playlist_items.assert_not_called()


def test_push_removes_a_real_stale_track_between_canonical_matches():
    yt = MagicMock()
    yt.get_playlist.return_value = {"tracks": [
        {"videoId": "canon0000001", "setVideoId": "s1", "title": "Song 1", "artists": [{"name": "A"}]},
        {"videoId": "other0000009", "setVideoId": "s9", "title": "Other", "artists": [{"name": "Z"}]},
        {"videoId": "canon0000002", "setVideoId": "s2", "title": "Song 2", "artists": [{"name": "B"}]}]}
    rule = sp.Rule("Smart: Test", "desc", lambda c, o: [])
    sp.push_ytmusic(rule, [_row(1, "A"), _row(2, "B")], yt, existing={"smart: test": "PLold"})
    yt.remove_playlist_items.assert_called_once_with(
        "PLold", [{"videoId": "other0000009", "setVideoId": "s9"}])
    yt.add_playlist_items.assert_not_called()


def test_push_an_exact_video_keeps_its_slot_over_an_earlier_upload_of_the_same_song():
    # An earlier, wrong upload of the same song must not take the wanted slot away
    # from the exact video that is wanted: only the wrong upload goes.
    yt = MagicMock()
    yt.get_playlist.return_value = {"tracks": [
        {"videoId": "wrong0000009", "setVideoId": "s9", "title": "Song 1",
         "artists": [{"name": "A"}]},
        {"videoId": "vid00000001", "setVideoId": "s1", "title": "Song 1",
         "artists": [{"name": "A"}]}]}
    rule = sp.Rule("Smart: Test", "desc", lambda c, o: [])
    sp.push_ytmusic(rule, [_row(1, "A")], yt, existing={"smart: test": "PLold"})
    yt.remove_playlist_items.assert_called_once_with(
        "PLold", [{"videoId": "wrong0000009", "setVideoId": "s9"}])
    yt.add_playlist_items.assert_not_called()


def test_recorded_item_keeps_its_slot_when_youtube_swaps_the_video():
    # We added vid00000001. YouTube now shows a different upload under another title;
    # the recorded intent still matches, so nothing is edited.
    yt = MagicMock()
    yt.get_playlist.return_value = {"tracks": [
        {"videoId": "canon0000001", "setVideoId": "s1", "title": "Something Else",
         "artists": [{"name": "Z"}]}]}
    rule = sp.Rule("Smart: Test", "desc", lambda c, o: [])
    items = {"s1": "vid00000001"}
    sp.push_ytmusic(rule, [_row(1, "A")], yt, existing={"smart: test": "PLold"}, items=items)
    yt.remove_playlist_items.assert_not_called()
    yt.add_playlist_items.assert_not_called()
    assert items == {"s1": "vid00000001"}


def test_recorded_item_whose_song_is_no_longer_wanted_is_removed():
    yt = MagicMock()
    yt.get_playlist.return_value = {"tracks": [
        {"videoId": "vid00000001", "setVideoId": "s1"}]}
    rule = sp.Rule("Smart: Test", "desc", lambda c, o: [])
    items = {"s1": "old00000009"}     # we asked for a video that is not wanted any more
    sp.push_ytmusic(rule, [_row(1, "A"), _row(2, "B")], yt,
                    existing={"smart: test": "PLold"}, items=items)
    yt.remove_playlist_items.assert_called_once_with(
        "PLold", [{"videoId": "vid00000001", "setVideoId": "s1"}])


def test_additions_are_recorded_by_their_set_video_id():
    yt = MagicMock()
    yt.get_playlist.return_value = {"tracks": []}
    yt.add_playlist_items.return_value = {"playlistEditResults": [
        {"videoId": "vid00000001", "setVideoId": "n1"},
        {"videoId": "vid00000002", "setVideoId": "n2"}]}
    rule = sp.Rule("Smart: Test", "desc", lambda c, o: [])
    items = {}
    sp.push_ytmusic(rule, [_row(1, "A"), _row(2, "B")], yt,
                    existing={"smart: test": "PLold"}, items=items)
    assert items == {"n1": "vid00000001", "n2": "vid00000002"}


def test_unconfirmed_additions_absent_afterwards_are_remembered_as_refused():
    # 2 sent, only the first confirmed. The playlist afterwards shows the first video,
    # not the second: the second is a refusal, recorded so it is not retried every run.
    yt = MagicMock()
    yt.get_playlist.side_effect = [
        {"tracks": []},
        {"tracks": [{"videoId": "vid00000001", "setVideoId": "n1"}]}]
    yt.add_playlist_items.return_value = {"playlistEditResults": [
        {"videoId": "vid00000001", "setVideoId": "n1"}]}
    rule = sp.Rule("Smart: Test", "desc", lambda c, o: [])
    items = {}
    sp.push_ytmusic(rule, [_row(1, "A"), _row(2, "B")], yt,
                    existing={"smart: test": "PLold"}, items=items)
    assert items == {"n1": "vid00000001", "refused:vid00000002": "vid00000002"}


def test_confirmed_additions_align_past_a_missing_result():
    # Sent 1, 2, 3; YouTube confirms 1 and 3 only. Result 3 must not be mistaken for 2.
    assert sp._added_slots({"playlistEditResults": [
        {"videoId": "vid00000001", "setVideoId": "n1"},
        {"videoId": "vid00000003", "setVideoId": "n3"}]},
        ["vid00000001", "vid00000002", "vid00000003"]) == {"n1": "vid00000001", "n3": "vid00000003"}


def test_video_youtube_accepts_but_does_not_add_is_remembered_not_retried():
    # YouTube answers STATUS_SUCCEEDED with no result for vid00000002 and it is not on
    # the playlist afterwards: it is recorded as refused, not re-added every run.
    yt = MagicMock()
    yt.get_playlist.side_effect = [
        {"tracks": [{"videoId": "vid00000001", "setVideoId": "s1"}]},
        {"tracks": [{"videoId": "vid00000001", "setVideoId": "s1"}]}]
    yt.add_playlist_items.return_value = {"status": "STATUS_SUCCEEDED", "playlistEditResults": []}
    rule = sp.Rule("Smart: Test", "desc", lambda c, o: [])
    items = {"s1": "vid00000001"}
    sp.push_ytmusic(rule, [_row(1, "A"), _row(2, "B")], yt,
                    existing={"smart: test": "PLold"}, items=items)
    yt.add_playlist_items.assert_called_once_with("PLold", ["vid00000002"], duplicates=True)
    assert items == {"s1": "vid00000001", "refused:vid00000002": "vid00000002"}


def test_refused_video_does_not_churn_the_list_on_the_next_run():
    yt = MagicMock()
    yt.get_playlist.return_value = {"tracks": [{"videoId": "vid00000001", "setVideoId": "s1"}]}
    rule = sp.Rule("Smart: Test", "desc", lambda c, o: [])
    items = {"s1": "vid00000001", "refused:vid00000002": "vid00000002"}
    sp.push_ytmusic(rule, [_row(1, "A"), _row(2, "B")], yt,
                    existing={"smart: test": "PLold"}, items=items)
    yt.remove_playlist_items.assert_not_called()
    yt.add_playlist_items.assert_not_called()


def test_new_playlist_is_created_public_by_default(monkeypatch):
    monkeypatch.delenv("KARAOKE_SMART_PLAYLIST_VISIBILITY", raising=False)
    yt = MagicMock()
    yt.create_playlist.return_value = "PLnew"
    rule = sp.Rule("Smart: Test", "desc", lambda c, o: [])
    assert sp.push_ytmusic(rule, [_row(1, "A")], yt, existing={}) == "PLnew"
    assert yt.create_playlist.call_args.kwargs["privacy_status"] == "PUBLIC"


def test_existing_private_playlist_is_made_public_without_touching_tracks(monkeypatch):
    monkeypatch.delenv("KARAOKE_SMART_PLAYLIST_VISIBILITY", raising=False)
    yt = MagicMock()
    yt.get_playlist.return_value = {"privacy": "PRIVATE", "tracks": [
        {"videoId": "vid00000001", "setVideoId": "s1"}]}
    rule = sp.Rule("Smart: Test", "desc", lambda c, o: [])
    sp.push_ytmusic(rule, [_row(1, "A")], yt, existing={"smart: test": "PLold"})
    yt.set_playlist_privacy.assert_called_once_with("PLold", "PUBLIC")
    yt.remove_playlist_items.assert_not_called()
    yt.add_playlist_items.assert_not_called()


def test_playlist_already_at_the_right_visibility_is_left_alone(monkeypatch):
    monkeypatch.delenv("KARAOKE_SMART_PLAYLIST_VISIBILITY", raising=False)
    yt = MagicMock()
    yt.get_playlist.return_value = {"privacy": "PUBLIC", "tracks": [
        {"videoId": "vid00000001", "setVideoId": "s1"}]}
    rule = sp.Rule("Smart: Test", "desc", lambda c, o: [])
    sp.push_ytmusic(rule, [_row(1, "A")], yt, existing={"smart: test": "PLold"})
    yt.set_playlist_privacy.assert_not_called()


def test_visibility_can_be_set_and_unknown_values_fall_back_to_private(monkeypatch):
    monkeypatch.setenv("KARAOKE_SMART_PLAYLIST_VISIBILITY", "public")
    assert sp._visibility() == "PUBLIC"
    monkeypatch.setenv("KARAOKE_SMART_PLAYLIST_VISIBILITY", "nonsense")
    assert sp._visibility() == "PRIVATE"


def test_refused_visibility_change_does_not_stop_the_track_sync(monkeypatch):
    monkeypatch.delenv("KARAOKE_SMART_PLAYLIST_VISIBILITY", raising=False)
    yt = MagicMock()
    yt.get_playlist.return_value = {"privacy": "PRIVATE", "tracks": [
        {"videoId": "vid00000001", "setVideoId": "s1"},
        {"videoId": "old00000009", "setVideoId": "s9"}]}
    yt.set_playlist_privacy.side_effect = RuntimeError("refused")
    rule = sp.Rule("Smart: Test", "desc", lambda c, o: [])
    sp.push_ytmusic(rule, [_row(1, "A"), _row(2, "B")], yt, existing={"smart: test": "PLold"})
    yt.remove_playlist_items.assert_called_once()
    yt.add_playlist_items.assert_called_once()


def test_recorded_hot_tuna_style_row_is_not_churned():
    # The row whose artist and title were swapped: its song identity never matches
    # YouTube's item, but the recorded intent does, so it is not removed and re-added.
    yt = MagicMock()
    yt.get_playlist.return_value = {"tracks": [
        {"videoId": "vid00000001", "setVideoId": "s1", "title": "Hesitation Blues (Remastered)",
         "artists": [{"name": "Hot Tuna"}]},
        {"videoId": "vid00000002", "setVideoId": "s2", "title": "Other",
         "artists": [{"name": "Other"}]}]}
    rule = sp.Rule("Smart: Test", "desc", lambda c, o: [])
    items = {"s1": "vid00000001", "s2": "vid00000002"}
    sp.push_ytmusic(rule, [_row(1, "Hot tuna", "hesitation blues"), _row(2, "Other")], yt,
                    existing={"smart: test": "PLold"}, items=items)
    yt.remove_playlist_items.assert_not_called()
    yt.add_playlist_items.assert_not_called()


def test_subgenre_ids_combines_opensearch_and_postgres():
    from karaoke import localcache

    osc = MagicMock()
    osc.search.side_effect = [
        {"hits": {"hits": [{"_source": {
            "mbid": "mbid-joy",
            "library_names": ["Joy Division"],
            "genres": ["post-punk", "gothic rock"],
        }}]}},
        {"hits": {"hits": [{"_source": {"track_id": 3}}]}},
    ]
    with localcache.connect() as conn:
        localcache.ensure_artist_genres_table(conn)
        for tid, artist in ((1, "Joy Division"), (2, "The Cure"), (3, "Unclassified Act")):
            conn.execute("INSERT INTO tracks (track_id, artist, title, play_count)"
                         " VALUES (%s, %s, %s, 0)", (tid, artist, f"Song {tid}"))
        conn.execute("INSERT INTO artist_genres VALUES ('the cure', 'post-punk', 'punk', 8, 'mb', 0)")
        conn.commit()
        ids = sp.subgenre_ids(("post-punk", "proto-punk"), conn, osc)
        # 1 (OpenSearch top genre match) and 2 (Postgres artist_genres match) before 3 (track-level OS fallback)
        assert set(ids[:2]) == {1, 2}
        assert ids[2] == 3


def test_a_minor_tag_named_like_the_list_does_not_get_an_artist_in():
    from karaoke import localcache

    with localcache.connect() as conn:
        localcache.ensure_artist_genres_table(conn)
        for genre, broad, w in (("pop", "pop", 7), ("latin", "latin", 1)):
            conn.execute("INSERT INTO artist_genres VALUES ('jason derulo', %s, %s, %s, 'musicbrainz', 0)",
                         (genre, broad, w))
        for genre, broad, w in (("bolero", "latin", 3),):
            conn.execute("INSERT INTO artist_genres VALUES ('guadalupe pineda', %s, %s, %s, 'wikidata', 0)",
                         (genre, broad, w))
        for artist in ("Jason Derulo", "Guadalupe Pineda"):
            conn.execute("INSERT INTO tracks (artist, title) VALUES (%s, 'Song')", (artist,))
        conn.commit()
        ids = sp.genre_ids("latin", conn)
        artists = {r["artist"] for r in conn.execute(
            "SELECT artist FROM tracks WHERE track_id = ANY(%s)", (ids,)).fetchall()}
        assert artists == {"Guadalupe Pineda"}


def test_hot_artists_and_friends_selection():
    from karaoke import localcache

    with localcache.connect() as conn:
        conn.execute("INSERT INTO tracks (track_id, artist, title, play_count) VALUES (101, 'Hot Band', 'Hit Song', 10)")
        conn.execute("INSERT INTO tracks (track_id, artist, title, play_count) VALUES (102, 'Friend Band', 'Cool Track', 0)")
        conn.commit()

        # Mock OpenSearch client finding 'Friend Band' as vector neighbor of 'Hot Band'
        osc = MagicMock()
        osc.search.side_effect = [
            {"hits": {"hits": [{"_source": {"artist_vector": [0.1] * 384}}]}},
            {"hits": {"hits": [{"_source": {"name": "Hot Band"}}, {"_source": {"name": "Friend Band"}}]}}
        ]

        ids = sp.hot_artists_and_friends_ids(conn, osc, top_n=5, friends_per_artist=2)
        assert 101 in ids
        assert 102 in ids
        assert ids.index(101) < ids.index(102)



class _FakeYT:
    def __init__(self, description):
        self.description = description
        self.set_calls = []

    def get_playlist(self, playlist_id, limit=100):
        return {"description": self.description, "tracks": []}

    def set_playlist_description(self, playlist_id, description):
        self.set_calls.append((playlist_id, description))
        self.description = description


def _rule_for_publish():
    return sp.Rule(name="Decade: 1970s", description="Songs from 1970s.", select=lambda c, o: [])


def test_publish_write_up_writes_a_changed_description_and_skips_an_equal_one(monkeypatch):
    rule = _rule_for_publish()
    monkeypatch.setattr("karaoke.playlist_analysis.playlist_text", lambda *a, **k: "NEW TEXT")
    yt = _FakeYT(description="old")
    assert sp.publish_write_up(rule, "PL1", yt, conn=None) == "updated"
    assert yt.set_calls == [("PL1", "NEW TEXT")]
    assert sp.publish_write_up(rule, "PL1", yt, conn=None) == "unchanged"
    assert len(yt.set_calls) == 1


def test_publish_write_up_skips_when_there_is_no_ai_text(monkeypatch):
    monkeypatch.setattr("karaoke.playlist_analysis.playlist_text", lambda *a, **k: "")
    yt = _FakeYT(description="rule line")
    assert sp.publish_write_up(_rule_for_publish(), "PL1", yt, conn=None) == "skipped"
    assert yt.set_calls == []  # the rule line is left alone, never published without the label


def test_recreated_playlist_drops_its_cached_write_up(monkeypatch):
    from karaoke import localcache

    dropped = []
    monkeypatch.setattr(localcache, "delete_write_up", lambda pid, conn=None: dropped.append(pid))
    monkeypatch.setattr("karaoke.playlist_analysis.playlist_text", lambda *a, **k: "T")
    yt = _FakeYT(description="x")
    sp.publish_write_up(_rule_for_publish(), "PL2", yt, conn=None, created=True)
    assert dropped == [sp.slug("Decade: 1970s")]
