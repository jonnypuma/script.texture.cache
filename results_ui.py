# -*- coding: utf-8 -*-
"""Output file management, summary formatting, results viewer, and export/clipboard helpers."""

import os
import shutil
import subprocess
import sys

import xbmc
import xbmcgui
import xbmcvfs

from common import (
    _atomic_write,
    addon_path_native,
    addon_profile_native,
    localized as _localized,
    profile_path,
)

OUTPUT_FILENAME = "texturecache_output.txt"
LAST_PATH_FILENAME = "last_output_path.txt"
STATUS_FILENAME = "last_run_status.txt"


def find_writable_output_dir():
    temp_path = None
    try:
        temp_path = os.path.normpath(xbmcvfs.translatePath("special://temp"))
    except Exception:
        pass
    candidates = [
        addon_profile_native,
        os.path.join(profile_path, "addon_data", "script.texture.cache") if profile_path else None,
        os.path.join(os.path.expanduser("~"), ".kodi", "addon_data", "script.texture.cache"),
        addon_path_native,
        temp_path,
    ]
    for output_dir in candidates:
        if not output_dir:
            continue
        output_dir = os.path.normpath(output_dir)
        if not os.path.isdir(output_dir):
            try:
                os.makedirs(output_dir, exist_ok=True)
            except OSError:
                continue
        candidate = os.path.join(output_dir, OUTPUT_FILENAME)
        try:
            with open(candidate, "a", encoding="utf-8"):
                pass
            return output_dir, candidate
        except (IOError, OSError):
            continue
    return None, None


def remember_output_path(path):
    if not path or not addon_profile_native:
        return
    try:
        marker = os.path.join(addon_profile_native, LAST_PATH_FILENAME)
        _atomic_write(marker, path)
    except (IOError, OSError):
        pass


def get_last_output_path():
    if addon_profile_native:
        marker = os.path.join(addon_profile_native, LAST_PATH_FILENAME)
        try:
            with open(marker, "r", encoding="utf-8") as f:
                path = f.read().strip()
            if path and os.path.exists(path):
                return path
        except (IOError, OSError):
            pass
        fallback = os.path.join(addon_profile_native, OUTPUT_FILENAME)
        if os.path.exists(fallback):
            return fallback
    _, candidate = find_writable_output_dir()
    if candidate and os.path.exists(candidate):
        return candidate
    return None


def get_last_status_path():
    if addon_profile_native:
        return os.path.join(addon_profile_native, STATUS_FILENAME)
    return None


def _write_status(status_lines):
    path = get_last_status_path()
    if not path:
        return
    try:
        _atomic_write(path, "\n".join(status_lines) + "\n")
    except (IOError, OSError):
        pass


def _linux_clipboard_cmd():
    if not sys.platform.startswith("linux"):
        return None
    if os.environ.get("WAYLAND_DISPLAY") and shutil.which("wl-copy"):
        return ["wl-copy"]
    if shutil.which("xclip"):
        return ["xclip", "-selection", "clipboard"]
    if shutil.which("xsel"):
        return ["xsel", "--clipboard", "--input"]
    if shutil.which("wl-copy"):
        return ["wl-copy"]
    return None


def _clipboard_supported():
    try:
        if xbmc.getCondVisibility("System.Platform.Android"):
            return False
    except Exception:
        pass
    if sys.platform.startswith("win") or sys.platform == "darwin":
        return True
    return _linux_clipboard_cmd() is not None


def _copy_to_clipboard(text):
    if not text:
        return False
    try:
        if sys.platform.startswith("win"):
            proc = subprocess.Popen(["clip"], stdin=subprocess.PIPE)
            proc.communicate(text.encode("utf-16le"))
            return proc.returncode == 0
        if sys.platform == "darwin":
            proc = subprocess.Popen(["pbcopy"], stdin=subprocess.PIPE)
            proc.communicate(text.encode("utf-8"))
            return proc.returncode == 0
        cmd = _linux_clipboard_cmd()
        if cmd:
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
            proc.communicate(text.encode("utf-8"))
            return proc.returncode == 0
    except Exception:
        return False
    return False


def export_output(output_file):
    if not output_file or not os.path.exists(output_file):
        xbmcgui.Dialog().ok(_localized(30030, "Export"), "No output file found.")
        return
    choices = [
        _localized(30031, "Show file path"),
        _localized(30032, "Copy path to clipboard"),
        _localized(30033, "Open folder (FileManager)"),
    ]
    idx = xbmcgui.Dialog().select(_localized(30030, "Export"), choices)
    if idx == 0:
        xbmcgui.Dialog().ok(_localized(30030, "Export"), output_file)
    elif idx == 1:
        if _clipboard_supported() and _copy_to_clipboard(output_file):
            xbmcgui.Dialog().notification(
                _localized(30030, "Export"),
                _localized(30068, "Path copied to clipboard."),
                xbmcgui.NOTIFICATION_INFO,
                4000,
            )
        else:
            xbmcgui.Dialog().ok(
                _localized(30032, "Copy path to clipboard"),
                "Clipboard is not available on this device.\n\nPath:\n%s" % output_file,
            )
    elif idx == 2:
        folder = os.path.dirname(output_file)
        try:
            xbmc.executebuiltin("ActivateWindow(FileManager,%s,return)" % folder)
        except Exception:
            xbmcgui.Dialog().ok(_localized(30030, "Export"), "Folder:\n%s" % folder)


def _extract_summary(content):
    """Extract all Cache pre-load activity summary blocks and return (summaries, rest)."""
    summary_marker = "Cache pre-load activity summary"
    lines = content.split("\n")
    summary_blocks = []
    current_block = None
    rest_lines = []

    for line in lines:
        if summary_marker in line:
            if current_block is not None:
                summary_blocks.append("\n".join(current_block))
            current_block = [line]
            continue
        if current_block is not None:
            current_block.append(line)
            if "TOTAL RUNTIME:" in line:
                summary_blocks.append("\n".join(current_block))
                current_block = None
            continue
        rest_lines.append(line)

    if current_block is not None:
        summary_blocks.append("\n".join(current_block))

    if not summary_blocks:
        return None, content
    return "\n\n".join(summary_blocks), "\n".join(rest_lines)


def _format_single_summary_plain(summary_raw):
    lines = summary_raw.split("\n")
    header = None
    totals = []
    timing = []

    for line in lines:
        s = line.strip()
        if "Cache pre-load activity summary" in line:
            header = line.strip().rstrip(":")
            continue
        if s.startswith("|") or s.startswith("-") or s.startswith("=") or not s:
            continue
        if ":" in line and (
            "Loading:" in line or "Parsing:" in line or "Comparing:" in line or "TOTAL RUNTIME:" in line
        ):
            timing.append(line.strip())
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) >= 2:
            cat = parts[0].strip()
            val = parts[-1].strip() if parts[-1] else "-"
            if not cat or not cat.replace("-", "").replace("=", "").strip():
                continue
            if cat.replace("-", "").replace(".", "").isdigit():
                continue
            totals.append((cat, val))

    if not header and not totals:
        return summary_raw

    result = []
    if header:
        result.append(header)
        result.append("=" * min(60, len(header)))
        result.append("")

    order = [
        "Not in Cache", "Stale Item", "Skipped", "Duplicate", "Ignored",
        "Cached", "Deleted", "Error", "Undefined", "Season-all", "TOTAL",
    ]
    seen = set()
    for cat in order:
        for c, v in totals:
            if c == cat:
                result.append("%-14s %s" % (c + ":", v))
                seen.add(c)
                break
    for c, v in totals:
        if c not in seen:
            result.append("%-14s %s" % (c + ":", v))

    if timing:
        result.append("")
        result.append("-" * 40)
        for t in timing:
            result.append(t)

    return "\n".join(result) if result else summary_raw


def _format_summary_plain(summary_raw):
    marker = "Cache pre-load activity summary"
    if summary_raw.count(marker) <= 1:
        return _format_single_summary_plain(summary_raw)
    chunks = summary_raw.split(marker)
    formatted = []
    for chunk in chunks[1:]:
        formatted.append(_format_single_summary_plain(marker + chunk))
    return ("\n\n" + ("=" * 40) + "\n\n").join(formatted)


def _load_status_text():
    path = get_last_status_path()
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except (IOError, OSError):
        return None


def _read_output_bounded(output_file, max_bytes=1024 * 1024, tail_bytes=256 * 1024):
    """Read output file without loading unbounded gigabyte logs into RAM."""
    size = os.path.getsize(output_file)
    if size <= max_bytes:
        with open(output_file, "r", encoding="utf-8", errors="replace") as f:
            content = f.read()
        return _extract_summary(content)

    with open(output_file, "rb") as f:
        head_raw = f.read(max_bytes)
        tail_offset = max(0, size - tail_bytes)
        f.seek(tail_offset)
        tail_raw = f.read(tail_bytes)

    head_text = head_raw.decode("utf-8", errors="replace")
    tail_text = tail_raw.decode("utf-8", errors="replace")
    summary, _ = _extract_summary(tail_text)
    rest = head_text + "\n\n... [truncated - full file: %s]" % output_file
    return summary, rest


def _show_results_modal(output_file, status_text=None):
    """Summary-first results, optional status, export, log path."""
    if not output_file or not os.path.exists(output_file):
        if status_text:
            xbmcgui.Dialog().textviewer(_localized(30040, "Run status"), status_text)
        return
    try:
        summary, rest = _read_output_bounded(output_file)

        if status_text is None:
            status_text = _load_status_text()

        choices = []
        pages = []

        if status_text:
            choices.append(_localized(30040, "Run status"))
            pages.append(status_text)

        if summary:
            choices.append(_localized(30041, "Summary"))
            pages.append(_format_summary_plain(summary))

        choices.append(_localized(30042, "Full log path"))
        pages.append(output_file)

        choices.append(_localized(30030, "Export…"))
        pages.append(None)

        choices.append(_localized(30043, "Details…"))
        pages.append(("details", rest))

        while True:
            idx = xbmcgui.Dialog().select(_localized(30044, "Texture Cache - Results"), choices)
            if idx < 0:
                break
            page = pages[idx]
            if page is None:
                export_output(output_file)
                continue
            if isinstance(page, tuple) and page[0] == "details":
                _show_detail_pages(page[1])
                continue
            xbmcgui.Dialog().textviewer(choices[idx], page if page else "")
    except (IOError, OSError) as e:
        xbmc.log("Texture Cache Addon: Could not read output file - %s" % str(e), xbmc.LOGERROR)


def _show_detail_pages(rest):
    page_size = 80
    rest_lines = rest.split("\n")
    num_pages = max(1, (len(rest_lines) + page_size - 1) // page_size)
    labels = ["Page %d of %d" % (i + 1, num_pages) for i in range(num_pages)]
    last_idx = 0
    while True:
        try:
            idx = xbmcgui.Dialog().select(
                _localized(30043, "Details…"),
                labels,
                preselect=last_idx,
            )
        except TypeError:
            idx = xbmcgui.Dialog().select(_localized(30043, "Details…"), labels)
        if idx < 0:
            break
        last_idx = idx
        chunk = "\n".join(rest_lines[idx * page_size:(idx + 1) * page_size])
        xbmcgui.Dialog().textviewer(labels[idx], chunk)


def view_last_results():
    path = get_last_output_path()
    if not path:
        xbmcgui.Dialog().ok(
            _localized(30045, "Last results"),
            "No previous results found. Run a command sequence first.",
        )
        return
    _show_results_modal(path)
