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


def test_db_cleaner_scan_and_clean(tmp_path):
    _install_kodi_stubs(tmp_path)
    import importlib
    import sqlite3
    from urllib.parse import quote
    import common
    import db_cleaner
    importlib.reload(common)
    importlib.reload(db_cleaner)

    thumb_dir = tmp_path / "Thumbnails"
    (thumb_dir / "a").mkdir(parents=True)
    db_path = tmp_path / "Textures13.db"

    # Existing and missing local source files
    valid_src = tmp_path / "valid_poster.jpg"
    valid_src.write_bytes(b"img")
    missing_src = tmp_path / "deleted_poster.jpg"

    # Cached thumbnail files
    (thumb_dir / "a" / "valid.jpg").write_bytes(b"1234")
    (thumb_dir / "a" / "broken_src.jpg").write_bytes(b"1234")
    (thumb_dir / "a" / "zero.jpg").write_bytes(b"")
    (thumb_dir / "a" / "virtual.jpg").write_bytes(b"1234")
    (thumb_dir / "a" / "dead_http.jpg").write_bytes(b"1234")
    (thumb_dir / "a" / "dead_http2.jpg").write_bytes(b"1234")
    (thumb_dir / "a" / "live_http.jpg").write_bytes(b"1234")

    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE texture (id INTEGER PRIMARY KEY, url TEXT, cachedurl TEXT)")
    conn.execute("CREATE TABLE sizes (idtexture INTEGER, size INTEGER)")
    rows = [
        (1, str(valid_src), "a/valid.jpg"),
        (2, "image://%s/" % quote(str(missing_src), safe=""), "a/broken_src.jpg"),
        (3, str(valid_src), "a/missing_thumb.jpg"),
        (4, str(valid_src), "a/zero.jpg"),
        (5, "image://video@%2Fmissing%2Fvideo.mkv/", "a/virtual.jpg"),
        (6, "https://example.invalid/404.jpg", "a/dead_http.jpg"),
        (7, "https://example.invalid/200.jpg", "a/live_http.jpg"),
        (8, "https://example.invalid/404.jpg", "a/dead_http2.jpg"),
    ]
    conn.executemany("INSERT INTO texture (id, url, cachedurl) VALUES (?, ?, ?)", rows)
    conn.executemany(
        "INSERT INTO sizes (idtexture, size) VALUES (?, ?)",
        [(1, 1), (2, 1), (3, 1), (4, 1), (5, 1), (6, 1), (7, 1), (8, 1), (999, 1)],
    )
    conn.commit()
    conn.close()

    probed_urls = []
    orig_check = db_cleaner._check_http_url
    try:
        def _fake_check(url, timeout=5.0, stop_event=None):
            probed_urls.append(url)
            return (True, "HTTP 404") if "404.jpg" in url else (False, "HTTP 200")

        db_cleaner._check_http_url = _fake_check
        scan = db_cleaner.scan_texture_db(str(db_path), str(thumb_dir), check_files=True, check_http=True)
    finally:
        db_cleaner._check_http_url = orig_check

    # Duplicate 404.jpg rows (6 and 8) must only be probed once
    assert probed_urls.count("https://example.invalid/404.jpg") == 1
    assert scan["total_textures"] == 8
    assert {x["id"] for x in scan["missing_cache"]} == {3, 4}
    assert {x["id"] for x in scan["broken_files"]} == {2}
    assert {x["id"] for x in scan["broken_http"]} == {6, 8}
    assert scan["orphan_sizes"] == 1

    clean = db_cleaner.clean_texture_db(str(db_path), scan)
    assert os.path.isfile(clean["backup_path"])
    assert clean["deleted_textures"] == 5
    assert clean["deleted_sizes"] == 6
    assert clean["deleted_files"] == 4  # zero.jpg, broken_src.jpg, dead_http.jpg, dead_http2.jpg

    # Backup snapshot contains all 8 original rows even under WAL mode
    bak_conn = sqlite3.connect(clean["backup_path"])
    assert bak_conn.execute("SELECT COUNT(*) FROM texture").fetchone()[0] == 8
    bak_conn.close()

    conn = sqlite3.connect(str(db_path))
    remaining_ids = {r[0] for r in conn.execute("SELECT id FROM texture").fetchall()}
    remaining_sizes = {r[0] for r in conn.execute("SELECT idtexture FROM sizes").fetchall()}
    conn.close()
    assert remaining_ids == {1, 5, 7}
    assert remaining_sizes == {1, 5, 7}

    import main
    importlib.reload(main)
    assert main._is_destructive_command("cleandb") is True
    assert main._is_destructive_command("cleandb http") is True
    assert main._is_destructive_command("cleandb dryrun") is False


def test_db_cleaner_skips_offline_shares_and_skin_urls(tmp_path):
    _install_kodi_stubs(tmp_path)
    import importlib
    import sqlite3
    import xbmcvfs
    import common
    import db_cleaner
    importlib.reload(common)
    importlib.reload(db_cleaner)

    # special://skin/ is skipped by unwrap_texture_url
    assert db_cleaner.unwrap_texture_url("special://skin/extras/bg.jpg") == ("skip", "")

    thumb_dir = tmp_path / "Thumbnails"
    (thumb_dir / "b").mkdir(parents=True)
    for name in ("nas1.jpg", "nas2.jpg", "unmounted.jpg", "skin.jpg"):
        (thumb_dir / "b" / name).write_bytes(b"1234")

    # Simulate an unmounted empty mountpoint directory
    empty_mount = tmp_path / "empty_nas_mount"
    empty_mount.mkdir()

    # Simulate VFS where smb://sleeping-nas/movies/ is unreachable
    xbmcvfs.exists = lambda p: False

    db_path = tmp_path / "Textures13.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE texture (id INTEGER PRIMARY KEY, url TEXT, cachedurl TEXT)")
    conn.execute("CREATE TABLE sizes (idtexture INTEGER, size INTEGER)")
    rows = [
        (1, "smb://sleeping-nas/movies/FilmA/poster.jpg", "b/nas1.jpg"),
        (2, "smb://sleeping-nas/movies/FilmB/poster.jpg", "b/nas2.jpg"),
        (3, str(empty_mount / "FilmC" / "poster.jpg"), "b/unmounted.jpg"),
        (4, "special://skin/backgrounds/default.jpg", "b/skin.jpg"),
    ]
    conn.executemany("INSERT INTO texture (id, url, cachedurl) VALUES (?, ?, ?)", rows)
    conn.commit()
    conn.close()

    orig_sources = db_cleaner._get_kodi_source_roots
    try:
        db_cleaner._get_kodi_source_roots = lambda: [str(empty_mount)]
        scan = db_cleaner.scan_texture_db(str(db_path), str(thumb_dir), check_files=True, check_http=False)
    finally:
        db_cleaner._get_kodi_source_roots = orig_sources

    assert scan["broken_files"] == []
    assert scan["skipped_offline"].get("smb://sleeping-nas/movies/") == 2
    assert scan["skipped_offline"].get(str(empty_mount)) == 1
    report = db_cleaner.format_scan_report(scan)
    assert "Skipped (offline/unmounted sources): 3 row(s) across 2 source(s)" in report


def test_ipv6_webserver_formatting_and_addon_metadata(tmp_path):
    _, settings_store = _install_kodi_stubs(tmp_path)
    import importlib
    import common
    import webserver
    importlib.reload(common)
    importlib.reload(webserver)

    assert webserver.format_host_for_url("::1") == "[::1]"
    assert webserver.format_host_for_url("[fd00::10]") == "[fd00::10]"
    assert webserver.format_host_for_url("192.168.1.20") == "192.168.1.20"
    assert webserver.format_host_for_url("kodi.local") == "kodi.local"

    settings_store["webserver_use_kodi"] = False
    settings_store["webserver_host"] = "[::1]"
    settings_store["webserver_port"] = "8080"
    settings_store["webserver_scheme"] = webserver.SCHEME_HTTP
    host, port, _, _ = webserver.get_webserver_config()
    assert host == "::1"
    assert port == "8080"

    pinged_urls = []
    orig_ping_url = webserver._ping_url
    try:
        def _fake_ping(url, user, password, timeout, insecure=False):
            pinged_urls.append(url)
            return True, "Connected to %s" % url

        webserver._ping_url = _fake_ping
        ok, msg = webserver.ping_webserver(timeout=1.0)
    finally:
        webserver._ping_url = orig_ping_url

    assert ok is True
    assert pinged_urls == ["http://[::1]:8080/jsonrpc"]
    assert "http://[::1]:8080/jsonrpc" in msg

    # Verify addon.xml Kodi 19+ compatibility and metadata URLs
    tree = ET.parse(os.path.join(REPO_ROOT, "addon.xml"))
    root = tree.getroot()
    py_import = root.find("./requires/import[@addon='xbmc.python']")
    assert py_import is not None and py_import.get("version") == "3.0.0"
    source_text = (root.findtext("./extension[@point='xbmc.addon.metadata']/source") or "").strip()
    website_text = (root.findtext("./extension[@point='xbmc.addon.metadata']/website") or "").strip()
    assert source_text.startswith("https://github.com/")
    assert website_text.startswith("https://")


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
        assert "script.texture.cache/db_cleaner.py" in names
        assert "script.texture.cache/results_ui.py" in names
        assert "script.texture.cache/context_handler.py" in names
        assert "script.texture.cache/tools/package.py" not in names
        assert not any(n.startswith("script.texture.cache/tests/") for n in names)
        assert not any("__pycache__" in n for n in names)
