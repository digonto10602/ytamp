"""Small shared helpers: environment hygiene, formatting, paths."""
from __future__ import annotations

import ctypes
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path

# Conda / toolchain variables leak into child processes and make system
# binaries (mpv, yt-dlp, pw-cat) link against the wrong libraries. Every
# subprocess we spawn goes through clean_env().
_POISON = ("LD_LIBRARY_PATH", "LD_PRELOAD", "PYTHONHOME", "PYTHONPATH")


def clean_env() -> dict:
    env = dict(os.environ)
    for key in _POISON:
        env.pop(key, None)
    # Drop the conda env's bin dirs from PATH too: /usr/bin/yt-dlp starts with
    # "#!/usr/bin/env python3", which would otherwise run under the env's
    # Python (no python-secretstorage, so browser cookies cannot be decrypted).
    prefixes = {p for p in (os.environ.get("CONDA_PREFIX"), sys.prefix) if p}
    prefixes = {os.path.realpath(p) + os.sep for p in prefixes
                if os.path.realpath(p) not in ("/usr", "/usr/local", "/")}
    if prefixes and env.get("PATH"):
        env["PATH"] = os.pathsep.join(
            d for d in env["PATH"].split(os.pathsep)
            if not any(os.path.realpath(d).startswith(p) for p in prefixes)
        )
    return env


def ytdlp_path() -> str | None:
    """The yt-dlp to use for both search and playback.

    Prefer the system package: it is kept current by pacman (YouTube breaks
    old yt-dlp releases often) and can reach the system keyring through
    python-secretstorage. A copy inside a conda env shadows it on PATH but is
    usually older and lacks secretstorage, so browser cookies fail to decrypt.
    """
    if os.access("/usr/bin/yt-dlp", os.X_OK):
        return "/usr/bin/yt-dlp"
    return shutil.which("yt-dlp")


def config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return Path(base) / "ytamp"


def data_dir() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return Path(base) / "ytamp"


def runtime_dir() -> Path:
    base = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
    return Path(base)


def fmt_time(seconds) -> str:
    """Format seconds as M:SS, or H:MM:SS past an hour. '--:--' when unknown."""
    if seconds is None:
        return "--:--"
    try:
        total = int(max(0, float(seconds)))
    except (TypeError, ValueError):
        return "--:--"
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def fmt_count(n) -> str:
    """Compact view counts: 1.2M, 618M, 4.1K."""
    if not n:
        return ""
    try:
        n = int(n)
    except (TypeError, ValueError):
        return ""
    for limit, suffix in ((1_000_000_000, "B"), (1_000_000, "M"), (1_000, "K")):
        if n >= limit:
            value = n / limit
            return f"{value:.1f}{suffix}" if value < 10 else f"{value:.0f}{suffix}"
    return str(n)


def ellipsize(text: str, width: int) -> str:
    """Clip text to width, marking truncation with a single ellipsis."""
    text = "" if text is None else str(text)
    if width <= 0:
        return ""
    if len(text) <= width:
        return text
    if width == 1:
        return "…"
    return text[: width - 1] + "…"


def open_in_browser(url: str) -> bool:
    """Hand a URL to the desktop's browser. Never blocks the UI."""
    for cmd in (["xdg-open", url], [os.environ.get("BROWSER", ""), url]):
        if not cmd[0] or not shutil.which(cmd[0]):
            continue
        try:
            subprocess.Popen(
                cmd,
                env=clean_env(),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return True
        except OSError:
            continue
    return False


# Load libc once, at import time and before any threads exist, so the
# preexec_fn below only has to make a single already-resolved syscall.
try:
    _LIBC = ctypes.CDLL("libc.so.6", use_errno=True)
except OSError:
    _LIBC = None

_PR_SET_PDEATHSIG = 1


def die_with_parent() -> None:
    """preexec_fn: ask the kernel to SIGTERM this child if ytamp dies.

    Without this an orphaned capture process keeps running after a crash or a
    kill -9, and on Bluetooth that silently pins the headset to its low quality
    headset profile until the user notices and hunts the process down.
    """
    if _LIBC is not None:
        try:
            _LIBC.prctl(_PR_SET_PDEATHSIG, signal.SIGTERM)
        except Exception:
            pass
