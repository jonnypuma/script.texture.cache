# -*- coding: utf-8 -*-
"""Scan and clean stale or broken entries from Kodi's Textures13.db."""

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
import shutil
import sqlite3
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import unquote
from urllib.request import Request, urlopen

import xbmc
import xbmcgui
import xbmcvfs

from common import (
    acquire_run_lock,
    addon_profile_native,
    get_bool as _get_bool,
    localized as _localized,
    release_run_lock,
    set_bool as _set_bool,
    userdata_path,
)

USER_AGENT = "Kodi-TextureCache-Cleaner/1.0"
HTTP_DEAD_CODES = frozenset({404, 410})
NETWORK_VFS_SCHEMES = ("smb://", "nfs://", "ftp://", "sftp://", "dav://", "davs://", "upnp://")
ALL_VFS_SCHEMES = NETWORK_VFS_SCHEMES + ("special://",)


def find_textures_db():
    """Return the native path to Kodi's Textures13.db if it exists."""
    candidates = []
    try:
        translated = xbmcvfs.translatePath("special://database/Textures13.db")
        if translated:
            candidates.append(os.path.normpath(translated))
    except Exception:
        pass
    if userdata_path:
        candidates.append(os.path.normpath(os.path.join(userdata_path, "Database", "Textures13.db")))
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return candidates[0] if candidates else None


def find_thumbnails_dir():
    """Return the native path to Kodi's Thumbnails directory."""
    candidates = []
    try:
        translated = xbmcvfs.translatePath("special://thumbnails")
        if translated:
            candidates.append(os.path.normpath(translated))
    except Exception:
        pass
    if userdata_path:
        candidates.append(os.path.normpath(os.path.join(userdata_path, "Thumbnails")))
    for path in candidates:
        if path and os.path.isdir(path):
            return path
    return candidates[0] if candidates else None


def unwrap_texture_url(url):
    """Classify a Textures13.db URL as ('http'|'file'|'skip', target).

    Kodi wraps many URLs in ``image://<url_encoded>/``. Virtual handlers like
    ``image://video@.../`` or ``image://music@.../`` are skipped so embedded
    media artwork is never misclassified as a missing file.
    """
    raw = (url or "").strip()
    if not raw:
        return "skip", ""

    if raw.lower().startswith("image://"):
        inner = raw[8:]
        if inner.endswith("/"):
            inner = inner[:-1]
        if not inner:
            return "skip", ""
        # Skip Kodi virtual image providers (video@, music@, addons@, etc.)
        head = inner.split("/", 1)[0]
        if "@" in head and not head.lower().startswith(("http:", "https:")):
            return "skip", ""
        decoded = unquote(inner).strip()
        if not decoded:
            return "skip", ""
        raw = decoded

    low = raw.lower()
    if low.startswith(("http://", "https://")):
        return "http", raw
    if low.startswith((
        "androidapp://",
        "pvr://",
        "plugin://",
        "addons://",
        "resource://",
        "special://skin/",
    )):
        return "skip", ""
    if low.startswith(ALL_VFS_SCHEMES):
        return "file", raw
    if raw.startswith("\\\\") or os.path.isabs(raw) or (
        len(raw) >= 3 and raw[1] == ":" and raw[2] in ("\\", "/")
    ):
        return "file", raw
    return "skip", ""


def _cached_file_status(thumb_dir, cachedurl):
    """Return ('ok'|'missing'|'empty', full_path_or_none) for a cachedurl."""
    rel = (cachedurl or "").strip().lstrip("/\\")
    if not rel:
        return "missing", None
    rel_native = rel.replace("/", os.sep).replace("\\", os.sep)
    full = os.path.join(thumb_dir, rel_native) if thumb_dir else None
    if full and os.path.isfile(full):
        try:
            if os.path.getsize(full) <= 0:
                return "empty", full
            return "ok", full
        except OSError:
            return "missing", full
    try:
        vfs_path = "special://thumbnails/%s" % rel.replace("\\", "/")
        if xbmcvfs.exists(vfs_path):
            return "ok", full
    except Exception:
        pass
    return "missing", full


def _get_kodi_source_roots():
    """Return configured Kodi media source paths sorted longest-first."""
    roots = []
    for media in ("video", "music", "pictures", "files"):
        query = {
            "jsonrpc": "2.0",
            "method": "Files.GetSources",
            "params": {"media": media},
            "id": 1,
        }
        try:
            raw = xbmc.executeJSONRPC(json.dumps(query))
            data = json.loads(raw) if raw else {}
        except Exception:
            continue
        sources = (data.get("result") or {}).get("sources") or []
        for entry in sources:
            src_file = (entry or {}).get("file") or ""
            if not src_file:
                continue
            if src_file.lower().startswith("multipath://"):
                parts = [unquote(p) for p in src_file[12:].split("/") if p]
            else:
                parts = [src_file]
            for part in parts:
                cleaned = part.strip()
                if cleaned:
                    roots.append(cleaned)
    unique = sorted(set(roots), key=lambda p: len(p), reverse=True)
    return unique


def _extract_source_root(path, configured_roots=None):
    """Return (root_path, is_mount_or_share) for offline/unmounted root protection."""
    norm_slash = path.replace("\\", "/")
    norm_low = norm_slash.lower()

    for src in (configured_roots or ()):
        src_slash = src.replace("\\", "/").rstrip("/")
        if not src_slash:
            continue
        src_low = src_slash.lower()
        if norm_low == src_low or norm_low.startswith(src_low + "/"):
            return src, True

    if norm_low.startswith(NETWORK_VFS_SCHEMES):
        scheme_end = path.find("://") + 3
        scheme = path[:scheme_end]
        parts = [p for p in path[scheme_end:].split("/") if p]
        if len(parts) >= 2:
            return "%s%s/%s/" % (scheme, parts[0], parts[1]), True
        if len(parts) == 1:
            return "%s%s/" % (scheme, parts[0]), True
        return path, True

    if norm_low.startswith("special://"):
        parts = [p for p in path[10:].split("/") if p]
        if parts:
            return "special://%s/" % parts[0], False
        return path, False

    if path.startswith("\\\\") or (path.startswith("//") and not path.startswith("///")):
        sep = "\\" if path.startswith("\\\\") else "/"
        parts = [p for p in norm_slash.lstrip("/").split("/") if p]
        if len(parts) >= 2:
            return "%s%s%s%s%s" % (sep * 2, parts[0], sep, parts[1], sep), True
        return path, True

    if len(path) >= 3 and path[1] == ":" and path[2] in ("\\", "/"):
        return path[:2] + os.sep, False

    if norm_slash.startswith("/"):
        segs = [s for s in norm_slash.split("/") if s]
        if len(segs) >= 4 and segs[0] == "run" and segs[1] == "media":
            return "/run/media/%s/%s" % (segs[2], segs[3]), True
        if len(segs) >= 3 and segs[0] == "var" and segs[1] == "media":
            return "/var/media/%s" % segs[2], True
        if len(segs) >= 2 and segs[0] in ("mnt", "media", "Volumes"):
            return "/%s/%s" % (segs[0], segs[1]), True
        return "/", False

    return "", False


def _root_is_reachable(root, is_mount_or_share):
    """Return True if the share/drive/mountpoint root is online and mounted."""
    if not root:
        return True
    low = root.lower()
    if low.startswith(ALL_VFS_SCHEMES):
        try:
            if xbmcvfs.exists(root):
                return True
        except Exception:
            return True
        if hasattr(xbmcvfs, "listdir"):
            try:
                dirs, files = xbmcvfs.listdir(root)
                if dirs or files:
                    return True
            except Exception:
                pass
        return False

    if not os.path.isdir(root):
        return False
    if is_mount_or_share:
        try:
            return len(os.listdir(root)) > 0
        except OSError:
            return False
    return True


def _source_file_exists(path):
    """Check whether a local or Kodi VFS file path exists."""
    low = path.lower()
    if not low.startswith(ALL_VFS_SCHEMES):
        return os.path.exists(path)
    try:
        return bool(xbmcvfs.exists(path))
    except Exception:
        return True


def _check_http_url(url, timeout=5.0, stop_event=None):
    """Return (is_dead, status_label) for an HTTP/HTTPS URL.

    Only definitive 404/410 responses are flagged as dead so temporary network
    glitches or rate limits never remove valid cached artwork.
    """
    headers = {"User-Agent": USER_AGENT}
    for method in ("HEAD", "GET"):
        if stop_event is not None and stop_event.is_set():
            return False, "cancelled"
        req_headers = dict(headers)
        if method == "GET":
            req_headers["Range"] = "bytes=0-0"
        req = Request(url, headers=req_headers, method=method)
        try:
            resp = urlopen(req, timeout=timeout)
            try:
                code = getattr(resp, "status", None) or resp.getcode() or 200
            finally:
                resp.close()
            if code in HTTP_DEAD_CODES:
                return True, "HTTP %s" % code
            return False, "HTTP %s" % code
        except HTTPError as e:
            if e.code in HTTP_DEAD_CODES:
                return True, "HTTP %s" % e.code
            if method == "HEAD" and e.code in (400, 403, 405, 501):
                continue
            return False, "HTTP %s" % e.code
        except (URLError, OSError, ValueError):
            return False, "unreachable"
    return False, "ok"


def scan_texture_db(
    db_path,
    thumb_dir,
    check_files=True,
    check_http=False,
    progress_cb=None,
    cancel_cb=None,
    http_timeout=5.0,
    max_workers=8,
):
    """Scan Textures13.db for missing thumbnails, broken URLs, and orphan sizes."""
    if not db_path or not os.path.isfile(db_path):
        raise FileNotFoundError("Textures13.db not found: %s" % db_path)

    conn = sqlite3.connect(db_path, timeout=15.0)
    try:
        cur = conn.cursor()
        rows = cur.execute("SELECT id, url, cachedurl FROM texture").fetchall()
        orphan_sizes = cur.execute(
            "SELECT COUNT(*) FROM sizes WHERE idtexture NOT IN (SELECT id FROM texture)"
        ).fetchone()[0]
    finally:
        conn.close()

    total = len(rows)
    missing_cache = []
    broken_files = []
    broken_http = []
    http_candidates = []
    skipped_offline = {}
    root_reachability = {}
    configured_roots = _get_kodi_source_roots() if check_files else []

    for idx, (tex_id, url, cachedurl) in enumerate(rows):
        if cancel_cb and cancel_cb():
            break
        if progress_cb and (idx % 200 == 0 or idx + 1 == total):
            pct = int(((idx + 1) / float(max(total, 1))) * (50 if check_http else 100))
            progress_cb(pct, "Scanning texture DB (%d/%d)..." % (idx + 1, total))

        cache_state, cache_file = _cached_file_status(thumb_dir, cachedurl)
        if cache_state in ("missing", "empty"):
            missing_cache.append({
                "id": tex_id,
                "url": url or "",
                "cachedurl": cachedurl or "",
                "cache_file": cache_file,
                "reason": "0-byte thumbnail" if cache_state == "empty" else "missing thumbnail",
            })
            continue

        kind, target = unwrap_texture_url(url)
        if kind == "file" and check_files:
            root, is_mount = _extract_source_root(target, configured_roots)
            if root:
                if root not in root_reachability:
                    root_reachability[root] = _root_is_reachable(root, is_mount)
                if not root_reachability[root]:
                    skipped_offline[root] = skipped_offline.get(root, 0) + 1
                    continue
            if not _source_file_exists(target):
                broken_files.append({
                    "id": tex_id,
                    "url": url or "",
                    "cachedurl": cachedurl or "",
                    "cache_file": cache_file,
                    "reason": "missing source file",
                })
        elif kind == "http" and check_http:
            http_candidates.append((tex_id, url or "", cachedurl or "", cache_file, target))

    if check_http and http_candidates and not (cancel_cb and cancel_cb()):
        by_url = {}
        for item in http_candidates:
            by_url.setdefault(item[4], []).append(item)

        unique_urls = list(by_url.keys())
        total_http = len(unique_urls)
        done_http = 0
        stop_event = threading.Event()

        def _probe(target_url):
            if stop_event.is_set() or (cancel_cb and cancel_cb()):
                return False, "cancelled"
            try:
                return _check_http_url(target_url, http_timeout, stop_event=stop_event)
            except TypeError:
                return _check_http_url(target_url, http_timeout)

        with ThreadPoolExecutor(max_workers=max(1, min(max_workers, total_http))) as pool:
            future_map = {
                pool.submit(_probe, target_url): target_url
                for target_url in unique_urls
            }
            for future in as_completed(future_map):
                if cancel_cb and cancel_cb():
                    stop_event.set()
                    for pending in future_map:
                        pending.cancel()
                    break
                target_url = future_map[future]
                done_http += 1
                if progress_cb and (done_http % 25 == 0 or done_http == total_http):
                    pct = 50 + int((done_http / float(total_http)) * 50)
                    progress_cb(pct, "Checking HTTP URLs (%d/%d)..." % (done_http, total_http))
                try:
                    is_dead, status_label = future.result()
                except Exception:
                    continue
                if is_dead:
                    for tex_id, url, cachedurl, cache_file, _target in by_url[target_url]:
                        broken_http.append({
                            "id": tex_id,
                            "url": url,
                            "cachedurl": cachedurl,
                            "cache_file": cache_file,
                            "reason": status_label,
                        })

    return {
        "db_path": db_path,
        "thumb_dir": thumb_dir,
        "total_textures": total,
        "missing_cache": missing_cache,
        "broken_files": broken_files,
        "broken_http": broken_http,
        "skipped_offline": skipped_offline,
        "orphan_sizes": int(orphan_sizes or 0),
        "cancelled": bool(cancel_cb and cancel_cb()),
    }


def backup_textures_db(db_path):
    """Create a WAL-safe .bak snapshot of Textures13.db before modifying it."""
    if not db_path or not os.path.isfile(db_path):
        return None
    backup_path = "%s.bak" % db_path
    tmp_backup = "%s.tmp" % backup_path
    if os.path.exists(tmp_backup):
        try:
            os.remove(tmp_backup)
        except OSError:
            pass
    try:
        src = sqlite3.connect(db_path, timeout=15.0)
        try:
            dst = sqlite3.connect(tmp_backup, timeout=15.0)
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
    except (AttributeError, sqlite3.Error):
        shutil.copy2(db_path, tmp_backup)
    os.replace(tmp_backup, backup_path)
    return backup_path


def _delete_cached_file(item):
    cache_file = item.get("cache_file")
    if cache_file and os.path.isfile(cache_file):
        try:
            os.remove(cache_file)
            return True
        except OSError:
            pass
    rel = (item.get("cachedurl") or "").strip().lstrip("/\\")
    if rel:
        try:
            vfs_path = "special://thumbnails/%s" % rel.replace("\\", "/")
            if xbmcvfs.exists(vfs_path):
                return bool(xbmcvfs.delete(vfs_path))
        except Exception:
            pass
    return False


def clean_texture_db(
    db_path,
    scan_result,
    remove_missing_cache=True,
    remove_broken_files=True,
    remove_broken_http=True,
    remove_orphan_sizes=True,
    make_backup=True,
):
    """Delete flagged stale/broken entries from Textures13.db and Thumbnails."""
    items_to_remove = []
    if remove_missing_cache:
        items_to_remove.extend(scan_result.get("missing_cache") or [])
    if remove_broken_files:
        items_to_remove.extend(scan_result.get("broken_files") or [])
    if remove_broken_http:
        items_to_remove.extend(scan_result.get("broken_http") or [])

    ids = sorted({item["id"] for item in items_to_remove})
    orphan_sizes_count = scan_result.get("orphan_sizes", 0) if remove_orphan_sizes else 0

    if not ids and not orphan_sizes_count:
        return {
            "backup_path": None,
            "deleted_textures": 0,
            "deleted_sizes": 0,
            "deleted_files": 0,
        }

    backup_path = backup_textures_db(db_path) if make_backup else None

    deleted_textures = 0
    deleted_sizes = 0
    conn = sqlite3.connect(db_path, timeout=15.0)
    try:
        cur = conn.cursor()
        batch_size = 500
        for start in range(0, len(ids), batch_size):
            chunk = ids[start:start + batch_size]
            placeholders = ",".join("?" for _ in chunk)
            cur.execute("DELETE FROM sizes WHERE idtexture IN (%s)" % placeholders, chunk)
            deleted_sizes += cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
            cur.execute("DELETE FROM texture WHERE id IN (%s)" % placeholders, chunk)
            deleted_textures += cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
        if remove_orphan_sizes:
            cur.execute("DELETE FROM sizes WHERE idtexture NOT IN (SELECT id FROM texture)")
            deleted_sizes += cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
        conn.commit()
    finally:
        conn.close()

    deleted_files = 0
    for item in items_to_remove:
        if _delete_cached_file(item):
            deleted_files += 1

    return {
        "backup_path": backup_path,
        "deleted_textures": deleted_textures,
        "deleted_sizes": deleted_sizes,
        "deleted_files": deleted_files,
    }


def format_scan_report(scan_result, clean_result=None):
    """Build a human-readable summary of scan (and optional clean) results."""
    missing_cache = scan_result.get("missing_cache") or []
    broken_files = scan_result.get("broken_files") or []
    broken_http = scan_result.get("broken_http") or []
    skipped_offline = scan_result.get("skipped_offline") or {}
    orphan_sizes = scan_result.get("orphan_sizes", 0)

    lines = [
        "Texture Database Scan",
        "=" * 40,
        "Database: %s" % scan_result.get("db_path", ""),
        "Total texture rows: %d" % scan_result.get("total_textures", 0),
        "Missing / 0-byte thumbnails: %d" % len(missing_cache),
        "Broken local/VFS source URLs: %d" % len(broken_files),
        "Broken HTTP URLs (404/410): %d" % len(broken_http),
        "Orphaned sizes rows: %d" % orphan_sizes,
    ]
    if skipped_offline:
        skipped_total = sum(skipped_offline.values())
        lines.append(
            "Skipped (offline/unmounted sources): %d row(s) across %d source(s)"
            % (skipped_total, len(skipped_offline))
        )
        for root_path, count in sorted(skipped_offline.items()):
            lines.append("  - %s (%d)" % (root_path, count))
    if scan_result.get("cancelled"):
        lines.append("Note: Scan was cancelled before completion.")

    if clean_result is not None:
        lines.extend([
            "",
            "Cleanup Applied",
            "-" * 40,
            "Deleted texture rows: %d" % clean_result.get("deleted_textures", 0),
            "Deleted sizes rows: %d" % clean_result.get("deleted_sizes", 0),
            "Deleted thumbnail files: %d" % clean_result.get("deleted_files", 0),
        ])
        if clean_result.get("backup_path"):
            lines.append("Backup: %s" % clean_result["backup_path"])

    samples = []
    for label, group in (
        ("Missing cache", missing_cache),
        ("Broken file", broken_files),
        ("Broken HTTP", broken_http),
    ):
        for item in group[:15]:
            samples.append("[%s] (%s) %s" % (label, item.get("reason", ""), item.get("url", "")))
    if samples:
        lines.extend(["", "Sample findings (up to 15 per category):", "-" * 40])
        lines.extend(samples)

    return "\n".join(lines)


def run_db_cleaner_cmd(dry_run=False, check_http=False, log_fn=None, progress_cb=None, cancel_cb=None):
    """Non-interactive entry point for command sequences and scheduled runs."""
    db_path = find_textures_db()
    thumb_dir = find_thumbnails_dir()
    scan = scan_texture_db(
        db_path,
        thumb_dir,
        check_files=True,
        check_http=check_http,
        progress_cb=progress_cb,
        cancel_cb=cancel_cb,
    )
    clean = None
    if not dry_run and not scan.get("cancelled"):
        clean = clean_texture_db(db_path, scan)
    report = format_scan_report(scan, clean)
    if log_fn:
        log_fn(report)
    return scan, clean, report


def run_db_cleaner_ui(run_commands_fn=None):
    """Interactive UI for scanning and cleaning Textures13.db."""
    choices = [
        _localized(30210, "Quick scan (missing thumbnails + broken local/network files)"),
        _localized(30211, "Deep scan (+ check HTTP/HTTPS URLs for 404/410)"),
        _localized(30212, "Full clean (Prune non-library URLs + Clean Texture DB + Orphans)"),
    ]
    idx = xbmcgui.Dialog().select(_localized(30213, "Clean Texture Database"), choices)
    if idx < 0:
        return

    if idx == 2:
        if not _get_bool("allow_prune_delete", False):
            enable_prune = xbmcgui.Dialog().yesno(
                _localized(30213, "Clean Texture Database"),
                "“Allow prune delete (P)” is currently disabled in Safety settings.\n\n"
                "Enable it so Full clean removes non-library cache entries, or keep it off to preview prune (p)?",
                nolabel="Preview prune (p)",
                yeslabel="Enable & prune (P)",
            )
            if enable_prune:
                _set_bool("allow_prune_delete", True)
        if run_commands_fn is None:
            import main as _main
            run_commands_fn = _main.run_commands
        run_commands_fn(["cleandb", "P", "R"])
        return

    check_http = idx == 1
    db_path = find_textures_db()
    thumb_dir = find_thumbnails_dir()
    if not db_path or not os.path.isfile(db_path):
        xbmcgui.Dialog().ok(
            _localized(30213, "Clean Texture Database"),
            "Textures13.db was not found.",
        )
        return

    if not acquire_run_lock("cleandb"):
        xbmcgui.Dialog().ok(
            _localized(30000, "Texture Cache"),
            _localized(30060, "A texture cache run is already in progress."),
        )
        return

    try:
        progress = xbmcgui.DialogProgress()
        progress.create(_localized(30213, "Clean Texture Database"), "Scanning Textures13.db...")
        monitor = xbmc.Monitor()

        try:
            scan = scan_texture_db(
                db_path,
                thumb_dir,
                check_files=True,
                check_http=check_http,
                progress_cb=lambda pct, msg: progress.update(pct, msg),
                cancel_cb=lambda: progress.iscanceled() or monitor.abortRequested(),
            )
        except Exception as e:
            progress.close()
            xbmc.log("Texture Cache Addon: Texture DB scan failed - %s" % e, xbmc.LOGERROR)
            xbmcgui.Dialog().ok(_localized(30046, "Error"), "Texture DB scan failed:\n\n%s" % e)
            return
        progress.close()

        if scan.get("cancelled"):
            xbmcgui.Dialog().notification(
                _localized(30000, "Texture Cache"),
                _localized(30048, "Cancelled"),
                xbmcgui.NOTIFICATION_INFO,
                3000,
            )
            return

        total_issues = (
            len(scan["missing_cache"])
            + len(scan["broken_files"])
            + len(scan["broken_http"])
            + scan["orphan_sizes"]
        )
        report = format_scan_report(scan)
        xbmcgui.Dialog().textviewer(_localized(30213, "Clean Texture Database"), report)

        if total_issues == 0:
            xbmcgui.Dialog().ok(
                _localized(30213, "Clean Texture Database"),
                "No stale or broken Texture DB entries were found.",
            )
            return

        confirm_msg = (
            "Remove %d broken/missing texture row(s) and %d orphaned size row(s)?\n\n"
            "A backup (Textures13.db.bak) will be created first."
            % (
                len(scan["missing_cache"]) + len(scan["broken_files"]) + len(scan["broken_http"]),
                scan["orphan_sizes"],
            )
        )
        if not xbmcgui.Dialog().yesno(_localized(30213, "Clean Texture Database"), confirm_msg):
            return

        try:
            clean = clean_texture_db(db_path, scan)
        except Exception as e:
            xbmc.log("Texture Cache Addon: Texture DB clean failed - %s" % e, xbmc.LOGERROR)
            xbmcgui.Dialog().ok(_localized(30046, "Error"), "Texture DB clean failed:\n\n%s" % e)
            return

        xbmcgui.Dialog().ok(
            _localized(30213, "Clean Texture Database"),
            "Removed %d texture row(s), %d size row(s), and %d thumbnail file(s).\n\nBackup: %s"
            % (
                clean["deleted_textures"],
                clean["deleted_sizes"],
                clean["deleted_files"],
                clean.get("backup_path") or "(none)",
            ),
        )
    finally:
        release_run_lock()
