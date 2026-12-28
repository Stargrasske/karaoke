"""Startup warm-up of the mood cover thumbnails."""
from karaoke import moodframe


def test_warm_thumbnails_decodes_each_cover_once(tmp_path, monkeypatch):
    """Startup warm-up: every cached cover is decoded once, so requests never have to."""
    for name in ("a", "b", "c"):
        (tmp_path / name).write_bytes(b"x" * 10)
    moodframe._thumbs.clear()
    calls = []

    def fake_sample(path, cols, rows, **kw):
        calls.append(path.name)
        return [[(0, 0, 0)] * cols for _ in range(rows)]

    monkeypatch.setattr(moodframe.coverart, "sample", fake_sample)
    assert moodframe.warm_thumbnails(tmp_path) == 3
    assert sorted(calls) == ["a", "b", "c"]
    # A second warm, or a later mood request, is served from the cache: no new decodes.
    assert moodframe.warm_thumbnails(tmp_path) == 3
    assert len(calls) == 3
    moodframe._thumbs.clear()
