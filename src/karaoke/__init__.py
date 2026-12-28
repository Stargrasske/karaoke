"""karaoke-000: local karaoke + lyric semantic search."""
import os

def _load_runtime_secrets() -> None:
    """Load $XDG_RUNTIME_DIR/karaoke/secrets.env (rendered from OpenBao by scripts/bao_env.py, tmpfs, mode 600).

    Services get this file through systemd (EnvironmentFile); this makes a CLI or make target started from a shell see
    the same secrets without a password in any file on disk. Real environment variables win (setdefault). Without it
    KARAOKE_PG_URL would silently fall back to the old localhost database. KARAOKE_SECRETS_ENV overrides the path
    (tests point it at nothing). Missing or unreadable file: nothing happens.
    """
    path = os.environ.get("KARAOKE_SECRETS_ENV") or os.path.join(
        os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"), "karaoke", "secrets.env")
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                key, sep, val = line.strip().partition("=")
                if sep and key and not key.startswith("#"):
                    os.environ.setdefault(key, val.strip('"'))
    except OSError:
        pass


_load_runtime_secrets()
os.environ.setdefault("TQDM_DISABLE", "1")
os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

__version__ = "1.5.0"

