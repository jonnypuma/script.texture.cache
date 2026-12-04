# -*- coding: utf-8 -*-
"""Library context menu handling for script.texture.cache."""

import shlex

import xbmc
import xbmcgui

from common import (
    get_int as _get_int,
    localized as _localized,
)
from webserver import _jsonrpc

_DBTYPE_RPC = {
    "movie": ("VideoLibrary.GetMovieDetails", "movieid", "moviedetails", "movies", "title",
              ["title", "uniqueid", "year"]),
    "tvshow": ("VideoLibrary.GetTVShowDetails", "tvshowid", "tvshowdetails", "tvshows", "title",
               ["title", "uniqueid", "year"]),
    "episode": ("VideoLibrary.GetEpisodeDetails", "episodeid", "episodedetails", "tvshows", "showtitle",
                ["title", "showtitle", "uniqueid", "season", "episode"]),
    "season": ("VideoLibrary.GetSeasonDetails", "seasonid", "seasondetails", "tvshows", "showtitle",
               ["title", "showtitle", "season", "tvshowid"]),
    "artist": ("AudioLibrary.GetArtistDetails", "artistid", "artistdetails", "artists", "artist",
               ["artist", "title"]),
    "album": ("AudioLibrary.GetAlbumDetails", "albumid", "albumdetails", "albums", "title",
              ["title", "artist"]),
    "song": ("AudioLibrary.GetSongDetails", "songid", "songdetails", "songs", "title",
             ["title", "artist", "album"]),
    "musicvideo": ("VideoLibrary.GetMusicVideoDetails", "musicvideoid", "musicvideodetails", "musicvideos", "title",
                   ["title", "artist", "uniqueid", "year"]),
    "set": ("VideoLibrary.GetMovieSetDetails", "setid", "setdetails", "sets", "title",
            ["title"]),
}

_DBTYPE_MIN_PROPS = {
    "movie": ["title"],
    "tvshow": ["title"],
    "episode": ["title", "showtitle"],
    "season": ["title", "showtitle", "season"],
    "artist": ["artist"],
    "album": ["title"],
    "song": ["title"],
    "musicvideo": ["title"],
    "set": ["title"],
}

CONTEXT_MATCH_DBID = 0
CONTEXT_MATCH_TITLE = 1
CONTEXT_MATCH_BOTH = 2


def _quote_cmd_arg(value):
    """Quote an argument safely for shlex.split (keeping readable double quotes when safe)."""
    text = (value or "").strip()
    if not text:
        return ""
    if '"' not in text and "\\" not in text and "$" not in text and "`" not in text:
        return '"%s"' % text
    return shlex.quote(text)


def _build_cache_cmd(mediaclass, target):
    quoted = _quote_cmd_arg(target)
    if not quoted:
        return ""
    return "c %s %s" % (mediaclass, quoted)


def _uniqueid_value(details):
    uid = details.get("uniqueid") or {}
    if isinstance(uid, dict):
        for key in ("imdb", "tmdb", "tvdb", "musicbrainz"):
            if uid.get(key):
                return str(uid[key])
        for value in uid.values():
            if value:
                return str(value)
    return ""


def _jsonrpc_details(method, id_key, dbid_int, result_key, properties):
    data = _jsonrpc(method, {id_key: dbid_int, "properties": properties})
    if data.get("error"):
        xbmc.log(
            "Texture Cache Addon: %s failed for id %s: %s"
            % (method, dbid_int, data.get("error")),
            xbmc.LOGWARNING,
        )
        return {}
    return (data.get("result") or {}).get(result_key) or {}


def _library_item_from_dbid(dbtype, dbid):
    spec = _DBTYPE_RPC.get(dbtype)
    if not spec:
        return None
    method, id_key, result_key, mediaclass, title_field, props = spec
    try:
        dbid_int = int(dbid)
    except (TypeError, ValueError):
        return None
    details = _jsonrpc_details(method, id_key, dbid_int, result_key, props)
    if not details:
        details = _jsonrpc_details(
            method, id_key, dbid_int, result_key, _DBTYPE_MIN_PROPS.get(dbtype, ["title"])
        )
    if not details:
        return None
    title = (details.get(title_field) or details.get("title") or details.get("label") or "").strip()
    if dbtype in ("episode", "season") and not title:
        title = (details.get("showtitle") or "").strip()
    return {
        "mediaclass": mediaclass,
        "title": title,
        "uniqueid": _uniqueid_value(details),
        "year": details.get("year"),
    }


def run_context_item(run_commands_fn=None):
    """Cache artwork for the focused library item (DBID, title, or both)."""
    if run_commands_fn is None:
        import main as _main
        run_commands_fn = _main.run_commands

    content = (xbmc.getInfoLabel("Container.Content") or "").lower()
    list_title = xbmc.getInfoLabel("ListItem.Title") or xbmc.getInfoLabel("ListItem.Label") or ""
    dbtype = (xbmc.getInfoLabel("ListItem.DBTYPE") or "").lower()
    showtitle = xbmc.getInfoLabel("ListItem.TVShowTitle") or ""
    dbid = (xbmc.getInfoLabel("ListItem.DBID") or "").strip()
    match_mode = _get_int("context_match", CONTEXT_MATCH_DBID)

    media_map = {
        "movies": "movies", "movie": "movies",
        "tvshows": "tvshows", "tvshow": "tvshows",
        "episodes": "tvshows", "episode": "tvshows",
        "seasons": "tvshows", "season": "tvshows",
        "artists": "artists", "artist": "artists",
        "albums": "albums", "album": "albums",
        "songs": "songs", "song": "songs",
        "musicvideos": "musicvideos", "musicvideo": "musicvideos",
        "sets": "sets", "set": "sets",
    }

    mediaclass = media_map.get(dbtype) or media_map.get(content)
    if not mediaclass:
        xbmcgui.Dialog().ok(
            _localized(30000, "Texture Cache"),
            _localized(30095, "Context cache is available for movies, TV, music, and sets."),
        )
        return

    is_episode_or_season = dbtype in ("episode", "episodes", "season", "seasons")
    title_filter = list_title
    if is_episode_or_season and showtitle:
        title_filter = showtitle

    extra_args = []
    display_name = title_filter
    resolved = None
    cmd = ""
    used_title_fallback = False

    if match_mode in (CONTEXT_MATCH_DBID, CONTEXT_MATCH_BOTH):
        resolved = _library_item_from_dbid(dbtype, dbid) if dbid else None
        if not resolved:
            used_title_fallback = True
            if not title_filter:
                xbmcgui.Dialog().ok(
                    _localized(30000, "Texture Cache"),
                    _localized(30089, "Could not resolve library ID %s; using the list title instead.")
                    % (dbid or "(empty)"),
                )
                return
            xbmcgui.Dialog().notification(
                _localized(30000, "Texture Cache"),
                _localized(30089, "Could not resolve library ID %s; using the list title instead.")
                % (dbid or "(empty)"),
                xbmcgui.NOTIFICATION_INFO,
                5000,
            )
            extra_args = []
            cmd = _build_cache_cmd(mediaclass, title_filter)
            display_name = title_filter
        else:
            mediaclass = resolved["mediaclass"]
            display_name = resolved["title"] or title_filter
            if match_mode == CONTEXT_MATCH_BOTH:
                check = (title_filter or list_title or "").strip().lower()
                got = (resolved["title"] or "").strip().lower()
                if check and got and check not in got and got not in check:
                    xbmcgui.Dialog().ok(
                        _localized(30000, "Texture Cache"),
                        "DBID and title do not match:\n\nID title: %s\nList title: %s"
                        % (resolved["title"], title_filter or list_title),
                    )
                    return
            if resolved["uniqueid"] and dbtype == "movie":
                extra_args = ["@filter.operator=is", "@filter=uniqueid"]
                cmd = _build_cache_cmd("movies", resolved["uniqueid"])
            elif resolved["uniqueid"] and dbtype == "tvshow":
                extra_args = ["@filter.operator=is", "@filter=uniqueid"]
                cmd = _build_cache_cmd("tvshows", resolved["uniqueid"])
            else:
                extra_args = ["@filter.operator=is"]
                cmd = _build_cache_cmd(mediaclass, resolved["title"] or title_filter)

    if match_mode == CONTEXT_MATCH_TITLE or (match_mode == CONTEXT_MATCH_BOTH and not resolved and not cmd):
        if not title_filter:
            xbmcgui.Dialog().ok(
                _localized(30000, "Texture Cache"),
                _localized(30096, "Could not determine item title."),
            )
            return
        extra_args = []
        cmd = _build_cache_cmd(mediaclass, title_filter)
        display_name = title_filter

    try:
        parsed_cmd = shlex.split(cmd) if cmd else []
    except ValueError:
        parsed_cmd = []
    if len(parsed_cmd) < 3 or not parsed_cmd[2].strip():
        xbmcgui.Dialog().ok(
            _localized(30000, "Texture Cache"),
            _localized(30097, "Could not determine item to cache."),
        )
        return

    match_label = ("library ID", "title", "library ID + title")[max(0, min(2, match_mode))]
    if used_title_fallback:
        match_label = "title (library ID fallback)"
    msg = "Cache missing artwork for:\n\n%s (%s)\nMatch: %s\n\nCommand: %s" % (
        display_name, mediaclass, match_label, cmd,
    )
    if is_episode_or_season:
        msg += "\n\n" + _localized(
            30088,
            "This will cache artwork for the TV show, not only this episode or season.",
        )
    if not xbmcgui.Dialog().yesno(_localized(30000, "Texture Cache"), msg):
        return
    run_commands_fn([cmd], run_source="context", extra_args=extra_args)
