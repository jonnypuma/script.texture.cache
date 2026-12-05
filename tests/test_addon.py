# -*- coding: utf-8 -*-
"""Unit tests for script.texture.cache with mocked Kodi modules."""

import os
import sys
import types
import xml.etree.ElementTree as ET
import zipfile

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)


def _install_kodi_stubs(tmp_path):
    profile_dir = str(tmp_path / "profile")
    os.makedirs(profile_dir, exist_ok=True)
    settings_store = {}

    xbmc = types.ModuleType("xbmc")
    xbmc.LOGINFO = 1
    xbmc.LOGWARNING = 2
    xbmc.LOGERROR = 3
    xbmc.log = lambda *a, **kw: None
    xbmc.executeJSONRPC = lambda *a, **kw: "{}"
    xbmc.executebuiltin = lambda *a, **kw: None
    xbmc.getCondVisibility = lambda *a, **kw: False
    xbmc.getGlobalIdleTime = lambda: 0

    class _Monitor:
        def __init__(self):
            self._abort = False

        def abortRequested(self):
            return self._abort

        def waitForAbort(self, timeout=0):
            return self._abort

    class _Player:
        def isPlaying(self):
            return False

    xbmc.Monitor = _Monitor
    xbmc.Player = _Player

    xbmcaddon = types.ModuleType("xbmcaddon")

    class _Addon:
        def getAddonInfo(self, key):
            if key == "path":
                return REPO_ROOT
            if key == "profile":
                return profile_dir
            if key == "version":
                return "2.0.6"
            return ""

        def getLocalizedString(self, sid):
            return ""

        def getSetting(self, key):
            return str(settings_store.get(key, ""))

        def getSettingBool(self, key):
            val = settings_store.get(key, False)
            if isinstance(val, bool):
                return val
            return str(val).lower() in ("true", "1", "yes")

        def getSettingInt(self, key):
            return int(settings_store.get(key, 0))

        def setSetting(self, key, val):
            settings_store[key] = str(val)

        def setSettingString(self, key, val):
            settings_store[key] = str(val)

        def setSettingBool(self, key, val):
            settings_store[key] = bool(val)

    xbmcaddon.Addon = _Addon

    xbmcgui = types.ModuleType("xbmcgui")
    xbmcgui.NOTIFICATION_INFO = 0

    class _Dialog:
        def ok(self, *a, **kw):
            return True

        def yesno(self, *a, **kw):
            return False

        def notification(self, *a, **kw):
            return None

    class _DialogProgress:
        def create(self, *a, **kw):
            pass

        def update(self, *a, **kw):
            pass

        def iscanceled(self):
            return False

        def close(self):
            pass

    xbmcgui.Dialog = _Dialog
    xbmcgui.DialogProgress = _DialogProgress
    xbmcgui.DialogProgressBG = _DialogProgress

    xbmcvfs = types.ModuleType("xbmcvfs")
    xbmcvfs.translatePath = lambda p: p

    sys.modules["xbmc"] = xbmc
    sys.modules["xbmcaddon"] = xbmcaddon
    sys.modules["xbmcgui"] = xbmcgui
    sys.modules["xbmcvfs"] = xbmcvfs

    return profile_dir, settings_store


def test_write_profile_setting_xml_safe(tmp_path):
    profile_dir, _ = _install_kodi_stubs(tmp_path)
    import importlib
    import common
    importlib.reload(common)

    settings_xml = os.path.join(profile_dir, "settings.xml")
    with open(settings_xml, "w", encoding="utf-8") as f:
        f.write(
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<settings version="2">\n'
            '  <setting id="next_scheduled_run_display">Never</setting>\n'
            '  <setting id="legacy_attr" value="old" />\n'
            '</settings>\n'
        )

    assert common._write_profile_setting("next_scheduled_run_display", "2026-11-20 & <test>")
    assert common._write_profile_setting("legacy_attr", 'new"val')
    assert not common._write_profile_setting("missing_key", "123")

    tree = ET.parse(settings_xml)
    root = tree.getroot()
    elems = {e.get("id"): e for e in root.iter("setting")}
    assert elems["next_scheduled_run_display"].text == "2026-11-20 & <test>"
    assert elems["legacy_attr"].get("value") == 'new"val'


def test_redact_secrets_and_prune_safety(tmp_path):
    profile_dir, settings_store = _install_kodi_stubs(tmp_path)
    import importlib
    import common
    import webserver
    import results_ui
    import context_handler
    import main
    importlib.reload(common)
    importlib.reload(webserver)
    importlib.reload(results_ui)
    importlib.reload(context_handler)
    importlib.reload(main)

    masked = main.redact_secrets("@webserver.password=secret123 @omdb.apikey=key999 c")
    assert "secret123" not in masked
    assert "key999" not in masked
    assert "@webserver.password=***" in masked
    assert "@omdb.apikey=***" in masked

    # Passwords containing spaces are fully masked when redacting argv tokens
    argv = ["@webserver.password=hunter two three", "@omdb.apikey=tok nine 123", "c"]
    safe_argv = main.redact_argv(argv)
    joined = " ".join(safe_argv)
    assert "hunter" not in joined
    assert "two" not in joined
    assert "three" not in joined
    assert "nine" not in joined
    assert safe_argv == ["@webserver.password=***", "@omdb.apikey=***", "c"]

    # Dynamic @cache.dropfile points into addon profile rather than /data/.kodi
    args = main.build_addon_args(include_password=True)
    expected_drop = "@cache.dropfile=%s" % os.path.join(profile_dir, "drop_invalid.json")
    assert expected_drop in args

    settings_store["allow_prune_delete"] = False
    assert main.apply_prune_safety(["c", "P"]) == ["c", "p"]

    settings_store["allow_prune_delete"] = True
    assert main.apply_prune_safety(["c", "P"]) == ["c", "P"]


def test_texturecache_kodi_log_redacts_secrets(tmp_path):
    _install_kodi_stubs(tmp_path)
    import importlib
    import xbmc
    import texturecache
    importlib.reload(texturecache)

    logs = []
    xbmc.log = lambda msg, level=1: logs.append(msg)

    safe = texturecache._redact_args(["@webserver.password=top secret", "@omdb.apikey=k123", "c"])
    assert safe == ["@webserver.password=***", "@omdb.apikey=***", "c"]

    texturecache.kodi_log("Command @webserver.password=hunter2 @omdb.apikey=abc999")
    assert logs
    assert "hunter2" not in logs[-1]
    assert "abc999" not in logs[-1]
    assert "@webserver.password=***" in logs[-1]
    assert "@omdb.apikey=***" in logs[-1]


def test_split_command_sequence_and_context_quoting(tmp_path):
    _install_kodi_stubs(tmp_path)
    import importlib
    import shlex
    import common
    import webserver
    import results_ui
    import context_handler
    import main
    importlib.reload(common)
    importlib.reload(webserver)
    importlib.reload(results_ui)
    importlib.reload(context_handler)
    importlib.reload(main)

    seq = 'c movies "The Good, the Bad and the Ugly", s \'Yes, Minister\', R'
    assert main.split_command_sequence(seq) == [
        'c movies "The Good, the Bad and the Ugly"',
        "s 'Yes, Minister'",
        "R",
    ]

    cmd = context_handler._build_cache_cmd("movies", 'Good, "Bad" & Ugly')
    assert shlex.split(cmd) == ["c", "movies", 'Good, "Bad" & Ugly']

    suffixes = {suffix for _label, suffix in main.MEDIA_TYPES}
    assert {"", " all", " video", " audio", " movies", " tvshows"}.issubset(suffixes)

    assert main._build_import_local_commands("") == ["qax video", "c", "R"]
    assert main._build_import_local_commands(" all") == ["qax video", "c all", "R"]
    assert main._build_import_local_commands(" video") == ["qax video", "c video", "R"]
    assert main._build_import_local_commands(" movies") == ["qax movies", "c movies", "R"]


def test_results_multi_summary_and_bounded_read(tmp_path):
    _install_kodi_stubs(tmp_path)
    import importlib
    import common
    import results_ui
    importlib.reload(common)
    importlib.reload(results_ui)

    sample = (
        "Intro line\n"
        "Cache pre-load activity summary for movies:\n"
        "Cached | 10\n"
        "TOTAL RUNTIME: 00:00:05\n"
        "Middle line\n"
        "Cache pre-load activity summary for tvshows:\n"
        "Cached | 20\n"
        "TOTAL RUNTIME: 00:00:08\n"
        "Footer line\n"
    )
    summary, rest = results_ui._extract_summary(sample)
    assert summary is not None
    assert "for movies" in summary
    assert "for tvshows" in summary
    assert "Intro line" in rest
    assert "Middle line" in rest
    assert "Footer line" in rest

    formatted = results_ui._format_summary_plain(summary)
    assert "for movies" in formatted
    assert "for tvshows" in formatted
    assert "10" in formatted
    assert "20" in formatted

    # Bounded read skips giant middle while still finding summary in tail
    big_file = tmp_path / "big_output.txt"
    with open(big_file, "w", encoding="utf-8") as f:
        f.write("HEADER\n")
        f.write("x" * 2000 + "\n")
        f.write("Cache pre-load activity summary for music:\nCached | 7\nTOTAL RUNTIME: 00:00:01\n")
    tail_summary, truncated_rest = results_ui._read_output_bounded(
        str(big_file), max_bytes=256, tail_bytes=256
    )
    assert tail_summary is not None
    assert "for music" in tail_summary
    assert "truncated" in truncated_rest
    assert len(truncated_rest) < 600


def test_atomic_write_pid_and_single_setting_write(tmp_path):
    _install_kodi_stubs(tmp_path)
    import importlib
    import xbmcaddon
    import common
    importlib.reload(common)

    target = str(tmp_path / "state.txt")
    common._atomic_write(target, "hello")
    with open(target, "r", encoding="utf-8") as f:
        assert f.read() == "hello"

    assert common._pid_is_alive(os.getpid()) is True
    assert common._pid_is_alive(-1) is False
    assert common._pid_is_alive("not-a-pid") is False

    # set_setting calls setSettingString once without redundant setSetting call
    calls = []
    orig_cls = xbmcaddon.Addon

    class _TrackingAddon(orig_cls):
        def setSetting(self, k, v):
            calls.append(("setSetting", k, v))
            super().setSetting(k, v)

        def setSettingString(self, k, v):
            calls.append(("setSettingString", k, v))
            super().setSettingString(k, v)

    xbmcaddon.Addon = _TrackingAddon
    common.set_setting("cmd_sequence", "c, R")
    assert calls == [("setSettingString", "cmd_sequence", "c, R")]


def test_run_should_stop_on_kodi_abort(tmp_path):
    _install_kodi_stubs(tmp_path)
    import importlib
    import main
    importlib.reload(main)

    class _DummyProgress:
        def iscanceled(self):
            return False

    class _DummyMonitor:
        def __init__(self, aborted):
            self._aborted = aborted

        def abortRequested(self):
            return self._aborted

    assert main._run_should_stop(_DummyProgress(), _DummyMonitor(False)) is False
    assert main._run_should_stop(_DummyProgress(), _DummyMonitor(True)) is True


def test_service_on_settings_changed(tmp_path):
    _, settings_store = _install_kodi_stubs(tmp_path)
    import importlib
    import common
    import service
    importlib.reload(common)
    importlib.reload(service)

    monitor = service.TextureCacheMonitor()
    settings_store["enable_service"] = False
    monitor.onSettingsChanged()
    assert monitor._schedule_was_on is False

    settings_store["enable_service"] = True
    monitor.onSettingsChanged()
    assert monitor._schedule_was_on is True


def test_refresh_next_scheduled_display_skips_unchanged(tmp_path):
    _, settings_store = _install_kodi_stubs(tmp_path)
    import importlib
    import time
    import xbmc
    import common
    importlib.reload(common)

    logs = []
    xbmc.log = lambda msg, level=1: logs.append(msg)
    settings_store["enable_service"] = True
    common._write_next_run(time.time() + 3600)

    first = common.refresh_next_scheduled_display()
    assert first != ""
    assert any("next scheduled run is" in m for m in logs)

    logs.clear()
    second = common.refresh_next_scheduled_display()
    assert second == first
    assert not any("next scheduled run is" in m for m in logs)


def test_package_build_zip(tmp_path):
    from tools.package import build_zip

    out_zip = tmp_path / "out.zip"
    path, count = build_zip(REPO_ROOT, str(out_zip))
    assert os.path.isfile(path)
    assert count > 0

    with zipfile.ZipFile(path, "r") as zf:
        names = set(zf.namelist())
        assert "script.texture.cache/addon.xml" in names
        assert "script.texture.cache/resources/settings.xml" in names
        assert "script.texture.cache/webserver.py" in names
        assert "script.texture.cache/results_ui.py" in names
        assert "script.texture.cache/context_handler.py" in names
        assert "script.texture.cache/tools/package.py" not in names
        assert not any(n.startswith("script.texture.cache/tests/") for n in names)
        assert not any("__pycache__" in n for n in names)
