"""Offline tests for Bilibili's dedicated Linux / WSLg browser workflow."""

from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from neumann.skills import skills_source

BILI = "https://www.bilibili.com/video/BV1PcyAzLEoD"


@pytest.fixture
def auth(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(skills_source() / "neumann-video/scripts"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv("NEUMANN_VAULT", raising=False)
    monkeypatch.setitem(sys.modules, "yt_dlp", SimpleNamespace(YoutubeDL=lambda *_a, **_kw: pytest.fail("network")))
    import bilibili_auth
    return bilibili_auth


def fake_service(auth, monkeypatch, *responses):
    replies = iter(responses)
    calls = []

    class Client:
        def __init__(self, options, **kwargs):
            assert options["cookiesfrombrowser"] == ("chrome", str(auth.browser_profile()))
            assert "cookiefile" not in options
            assert options["quiet"] and options["socket_timeout"] > 0
            options["logger"].error("private information")

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def urlopen(self, url):
            calls.append(url)
            assert url == "https://api.bilibili.com/x/web-interface/nav"
            data = next(replies)
            if isinstance(data, Exception):
                raise data
            return BytesIO(json.dumps(data).encode())

    monkeypatch.setitem(sys.modules, "yt_dlp", SimpleNamespace(YoutubeDL=Client))
    return calls


def setup_profile(auth):
    profile = auth.browser_profile(create=True)
    profile.mkdir()
    return profile


@pytest.mark.parametrize("display", ["DISPLAY", "WAYLAND_DISPLAY"])
def test_default_login_opens_only_dedicated_chrome_and_verifies(auth, display, monkeypatch, capsys):
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setenv(display, ":0")
    monkeypatch.setenv("NEUMANN_GEMINI_FREE_KEY", "private information")
    monkeypatch.setattr(auth.shutil, "which", lambda name: "/usr/bin/google-chrome" if name == "google-chrome" else None)
    monkeypatch.setattr(auth.time, "sleep", lambda *_: None)
    profile = Path.home() / ".local/share/neumann/bilibili-chrome/Default"
    calls = fake_service(auth, monkeypatch, {"code": -101}, {"code": 0, "data": {"isLogin": True}})
    launches = []

    def open_chrome(argv, **options):
        assert not auth.enabled()
        assert argv[0] == "/usr/bin/google-chrome"
        assert f"--user-data-dir={profile.parent}" in argv
        assert "--profile-directory=Default" in argv
        assert "--app=https://passport.bilibili.com/login" in argv
        assert "NEUMANN_GEMINI_FREE_KEY" not in options["env"]
        assert options["stdout"] == options["stderr"] == subprocess.DEVNULL
        assert profile.parent.stat().st_mode & 0o777 == 0o700
        profile.mkdir()
        launches.append(argv)
        return SimpleNamespace(poll=lambda: 0)  # Chrome may hand off to an existing window.

    monkeypatch.setattr(subprocess, "Popen", open_chrome)
    assert auth.main("login") == 0
    assert len(launches) == 1 and len(calls) == 2
    path = auth.setting_path()
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.parent.stat().st_mode & 0o777 == 0o700
    assert json.loads(path.read_text()) == {"browser": "chrome"}
    out, err = capsys.readouterr()
    assert "Signed in" in out and "private information" not in out + err


def test_existing_profile_reused_without_gui_and_disconnect_keeps_profile(auth, monkeypatch):
    profile = setup_profile(auth)
    auth.enable()
    original = auth.setting_path().stat().st_ino
    monkeypatch.setattr(auth, "open_window", lambda: pytest.fail("opened Chrome"))
    calls = fake_service(auth, monkeypatch, *[{"code": 0, "data": {"isLogin": True}}] * 3)
    assert auth.main("status") == auth.main("login") == 0
    assert auth.setting_path().stat().st_ino == original
    assert auth.main("logout") == 0
    assert profile.is_dir() and not auth.enabled() and auth.main("status") == 1
    assert auth.yt_dlp_args(BILI) == []
    assert auth.main("login") == 0 and auth.enabled()
    assert len(calls) == 3


@pytest.mark.parametrize("reply", [
    {"code": -101}, {"code": 0, "data": {"isLogin": False}}, {"code": 0, "data": {"isLogin": "false"}},
    {"code": -352, "message": "private information"}, OSError("private information"),
])
def test_status_never_launches_chrome_or_exposes_private_errors(auth, monkeypatch, capsys, reply):
    setup_profile(auth)
    auth.enable()
    monkeypatch.setattr(auth, "open_window", lambda: pytest.fail("opened Chrome"))
    fake_service(auth, monkeypatch, reply)
    assert auth.main("status") == 1
    out, err = capsys.readouterr()
    assert "private information" not in out + err and auth.enabled()


def test_no_display_or_missing_chrome_gives_actionable_error(auth, monkeypatch, capsys):
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    assert auth.main("login") == 1
    assert "WSLg" in capsys.readouterr().err
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(auth.shutil, "which", lambda _: None)
    assert auth.main("login") == 1
    assert "Install Google Chrome" in capsys.readouterr().err
    assert not auth.enabled()


@pytest.mark.parametrize("stop", ["failed", "timeout", "cancel"])
def test_failed_or_cancelled_login_never_enables_profile(auth, monkeypatch, stop):
    monkeypatch.setattr(auth, "open_window", lambda: SimpleNamespace(poll=lambda: 1))
    ticks = iter([0, 181 if stop == "timeout" else 1])
    monkeypatch.setattr(auth.time, "monotonic", lambda: next(ticks))

    def pause(_):
        if stop == "cancel":
            raise KeyboardInterrupt

    monkeypatch.setattr(auth.time, "sleep", pause)
    assert auth.main("login") == (130 if stop == "cancel" else 1)
    assert not auth.enabled()


def test_never_falls_back_to_an_unrelated_profile_or_old_login(auth, tmp_path):
    profile = setup_profile(auth)
    auth.enable()
    auth.setting_path().write_text(json.dumps({"value": "obsolete", "expires": 0}))
    assert auth.yt_dlp_args(BILI) == []
    auth.enable()
    profile.rename(profile.with_name("elsewhere"))
    with pytest.raises(auth.LoginError, match="missing"):
        auth.yt_dlp_args(BILI)
    profile.symlink_to(profile.with_name("elsewhere"))
    with pytest.raises(auth.LoginError, match="Chrome profile"):
        auth.yt_dlp_args(BILI)
    auth.setting_path().chmod(0o644)
    with pytest.raises(auth.LoginError, match="Unsafe"):
        auth.yt_dlp_args(BILI)
    for other in ("https://youtu.be/abc", BILI + "?foo", BILI.replace(".com", ".com.evil")):
        assert auth.yt_dlp_args(other) == []
