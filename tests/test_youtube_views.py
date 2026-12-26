"""The yt-dlp view-count scan: a failed lookup is recorded, not raised."""
import sys
import types

from karaoke import youtube_views as yv


def test_scan_one_returns_views_from_metadata(monkeypatch):
    class FakeYDL:
        def __init__(self, opts):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def extract_info(self, url, download):
            assert download is False and "watch?v=abc" in url
            return {"view_count": 1234, "title": "Song"}

    monkeypatch.setitem(sys.modules, "yt_dlp", types.SimpleNamespace(YoutubeDL=FakeYDL))
    assert yv.scan_one("abc") == (1234, "Song", "")


def test_scan_one_records_a_failure_instead_of_raising(monkeypatch):
    class BoomYDL:
        def __init__(self, opts):
            raise RuntimeError("Sign in to confirm you're not a bot")

    monkeypatch.setitem(sys.modules, "yt_dlp", types.SimpleNamespace(YoutubeDL=BoomYDL))
    views, title, error = yv.scan_one("abc")
    assert views is None and title == ""
    assert error.startswith("RuntimeError")
