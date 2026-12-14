"""Use Bilibili's website in a dedicated Linux Chrome profile, including on WSLg."""

import json
import logging
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time

SIGN_IN = "https://passport.bilibili.com/login"
NAV = "https://api.bilibili.com/x/web-interface/nav"
LOGIN = "neumann video login bilibili"
VIDEO = re.compile(r"https://www\.bilibili\.com/video/(?:BV[A-Za-z0-9]{10}|av[0-9]+)(?:\?p=[1-9][0-9]{0,4})?")
BROWSER = {"browser": "chrome"}


class LoginError(Exception):
    """Safe to display or include in a job error."""


def private_directory(folder, *, create=False):
    if not folder.is_absolute() or folder.is_symlink():
        raise LoginError("Expected a private Bilibili directory.")
    if create:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if folder.exists():
        info = folder.stat()
        if not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.getuid():
            raise LoginError("Bilibili directory must be private (mode 0700).")


def setting_path(*, create=False):
    # Retain the previous --browser selection. Never use legacy QR session values.
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    folder = base / "neumann" / "bilibili"
    private_directory(folder, create=create)
    return folder / "session.json"


def enabled():
    try:
        path = setting_path()
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.getuid():
            raise LoginError("Unsafe Bilibili login setting. Run neumann video logout bilibili.")
        return info.st_size <= 128 and json.loads(path.read_text(encoding="utf-8")) == BROWSER
    except FileNotFoundError:
        return False
    except (ValueError, OSError):
        raise LoginError(f"Cannot read Bilibili login setting. Run {LOGIN}.") from None


def enable():
    path = setting_path(create=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete_on_close=False) as f:
        json.dump(BROWSER, f)
        f.close()
        os.replace(f.name, path)


def browser_profile(*, create=False):
    folder = Path.home() / ".local/share/neumann/bilibili-chrome"
    private_directory(folder, create=create)
    profile = folder / "Default"
    if profile.is_symlink() or (profile.exists() and not profile.is_dir()):
        raise LoginError("Unsafe dedicated Bilibili Chrome profile.")
    return profile


def signed_in(profile):
    # Use the same yt-dlp profile as downloads. Chrome owns the session throughout.
    try:
        from yt_dlp import YoutubeDL
    except ImportError:
        raise LoginError("Install Neumann's video extra to verify Bilibili sign-in.") from None
    if not profile.is_dir():
        return False
    logger = logging.Logger("neumann.bilibili")
    logger.addHandler(logging.NullHandler())
    options = {"cookiesfrombrowser": ("chrome", str(profile)), "socket_timeout": 10,
               "logger": logger, "quiet": True, "no_warnings": True}
    try:
        with YoutubeDL(options, auto_init=False) as client:
            with client.urlopen(NAV) as response:
                result = json.loads(response.read(1024 * 1024))
    except Exception:
        # Browser errors and service responses may contain private information.
        raise LoginError("Could not verify Bilibili login. Check Chrome and your connection, then retry.") from None
    if isinstance(result, dict):
        if result.get("code") == -101:
            return False
        data = result.get("data")
        if result.get("code") == 0 and isinstance(data, dict) and type(data.get("isLogin")) is bool:
            return data["isLogin"]
    raise LoginError("Bilibili did not return a login status. Try again later.")


def yt_dlp_args(url, *, verify=False):
    if not VIDEO.fullmatch(url) or not enabled():
        return []
    profile = browser_profile()
    if not profile.is_dir() or (verify and not signed_in(profile)):
        raise LoginError(f"Bilibili sign-in expired or missing. Run {LOGIN} and retry.")
    return ["--cookies-from-browser", f"chrome:{profile}"]


def open_window():
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        raise LoginError("Sign-in needs a Linux desktop or WSLg. Run this command in a graphical session.")
    chrome = shutil.which("google-chrome") or shutil.which("google-chrome-stable")
    if not chrome:
        raise LoginError("Install Google Chrome inside Linux or WSL to sign in.")
    profile = browser_profile(create=True)
    args = [chrome, f"--user-data-dir={profile.parent}", f"--profile-directory={profile.name}",
            "--no-first-run", "--no-default-browser-check", f"--app={SIGN_IN}"]
    env = {k: v for k, v in os.environ.items() if k != "NEUMANN_GEMINI_FREE_KEY"}
    try:
        return subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, env=env, start_new_session=True)
    except OSError:
        raise LoginError("Could not open the dedicated Chrome window. Check Chrome and WSLg.") from None


def wait_for_sign_in():
    window = open_window()
    print("Sign in on Bilibili in the Chrome window. Close it after confirming. Ctrl-C stops waiting.", flush=True)
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        time.sleep(4)
        # Chrome may hand off the window to an existing process and exit successfully.
        if window.poll() not in (None, 0):
            raise LoginError("Chrome failed to open. Check your Linux desktop or WSLg.")
        if signed_in(browser_profile()):
            return
    raise LoginError(f"Timed out waiting for Bilibili sign-in. Run {LOGIN} again.")


def main(action):
    try:
        if action == "logout":
            setting_path().unlink(missing_ok=True)
            print("Neumann disconnected from Bilibili. The Chrome profile is unchanged.")
            return 0
        active = enabled()
        if action == "status" and not active:
            print(f"Bilibili is disconnected. Run {LOGIN}.")
            return 1
        if not signed_in(browser_profile()):
            if action == "status":
                print(f"Not signed in to Bilibili. Run {LOGIN}.")
                return 1
            wait_for_sign_in()
        if not active:
            enable()
        print("Signed in to Bilibili using Neumann's dedicated Chrome profile.")
        return 0
    except KeyboardInterrupt:
        print("Stopped waiting for sign-in.", file=sys.stderr)
        return 130
    except LoginError as error:
        print(error, file=sys.stderr)
        return 1
    except OSError:
        print("Cannot access local Bilibili settings or Chrome profile.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
