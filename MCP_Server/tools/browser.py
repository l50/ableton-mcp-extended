"""Browser tools: browse Live's browser, load items by URI or path, and import Set tracks."""

import json
from typing import Any

from mcp.server.fastmcp import Context

from MCP_Server import connection, live_set_tracks, plugin_discovery
from MCP_Server.conversions import DEFAULT_TIME_SIGNATURE, beat_to_bar, to_zero_based
from MCP_Server.tools.base import ErrorFormatter, ableton_tool
from MCP_Server.tools.ui_state import armed_tracks_reader

BROWSER_UNAVAILABLE_MESSAGE = (
    "Error: The Ableton browser is not available. "
    "Make sure Ableton Live is fully loaded and try again."
)
LIVE_UNREACHABLE_MESSAGE = (
    "Error: Could not access the Ableton Live application. "
    "Make sure Ableton Live is running and the Remote Script is loaded."
)
# How many of the equally good matches to name when a plug-in name is ambiguous.
MAX_AMBIGUOUS_MATCHES_SHOWN = 5
# query: URI prefixes Live uses for items under Places roots rather than built-in categories.
PLACES_QUERY_URI_PREFIXES = ("query:UserLibrary", "query:CurrentProject", "query:LivePacks")


def _browser_error(action: str, path_hints: bool = False) -> ErrorFormatter:
    """Turn the Remote Script's browser errors into actionable replies."""

    def format_error(exc: Exception) -> str:
        message = str(exc)
        if "Browser is not available" in message:
            return BROWSER_UNAVAILABLE_MESSAGE
        if "Could not access Live application" in message:
            return LIVE_UNREACHABLE_MESSAGE
        if path_hints and "Unknown or unavailable category" in message:
            return (
                f"Error: {message}. Please check the available categories using get_browser_tree."
            )
        if path_hints and "Path part" in message and "not found" in message:
            return f"Error: {message}. Please check the path and try again."
        return f"Error {action}: {message}"

    return format_error


def _format_browser_tree(item: dict[str, Any], indent: int = 0) -> str:
    """Render one browser folder and its children as an indented bullet list."""
    if not item:
        return ""
    line = "  " * indent + f"• {item.get('name', 'Unknown')}"
    if item.get("path", ""):
        line += f" (path: {item['path']})"
    if item.get("has_more", False):
        line += " [...]"
    children = "".join(
        _format_browser_tree(child, indent + 1) for child in item.get("children", [])
    )
    return line + "\n" + children


def _load_item(ableton: connection.AbletonConnection, track_index: int, uri: str) -> Any:
    """Load the browser item *uri* onto a track (0-based index)."""
    return ableton.send_command("load_browser_item", {"track_index": track_index, "item_uri": uri})


def _is_builtin_category_uri(uri: str) -> bool:
    """Whether *uri* names an item under a built-in browser category (not Places or its roots)."""
    return uri.startswith("query:") and not uri.startswith(PLACES_QUERY_URI_PREFIXES)


def _clip_location(result: dict[str, Any]) -> str:
    """Where a loaded clip sits: its 1-based Session slot or its Arrangement bar."""
    if "clip_slot" in result:
        return f"slot {int(result['clip_slot']) + 1}"
    bar = beat_to_bar(
        float(result.get("arrangement_start", 0.0)),
        int(result.get("signature_numerator", DEFAULT_TIME_SIGNATURE[0])),
        int(result.get("signature_denominator", DEFAULT_TIME_SIGNATURE[1])),
    )
    return f"the Arrangement at bar {bar}"


def _format_created_item_reply(result: dict[str, Any], track_index: int, uri: str) -> str:
    """Format a load reply naming the created track, clip or device, and 1-based position."""
    item_name = result.get("item_name", uri)
    track_name = result.get("track_name", "?")
    clip_name = result.get("clip_name", item_name)
    if result.get("created") == "track":
        return (
            f"Loaded '{item_name}' onto new track {int(result.get('track_index', 0)) + 1} "
            f"('{track_name}') as clip '{clip_name}' in {_clip_location(result)}. Live put it "
            f"on a new track rather than the requested track {track_index}."
        )
    if result.get("created") == "clip":
        return (
            f"Loaded '{item_name}' on track {track_index} ('{track_name}') "
            f"as clip '{clip_name}' in {_clip_location(result)}."
        )
    device_name = result.get("device_name", "?")
    device_number = int(result.get("device_index", 0)) + 1
    return (
        f"Loaded '{item_name}' on track {track_index} ('{track_name}') "
        f"as device '{device_name}' (device {device_number})."
    )


@ableton_tool("getting browser tree", format_error=_browser_error("getting browser tree"))
def get_browser_tree(ctx: Context, category_type: str = "all") -> str:
    """
    Get a hierarchical tree of browser categories and Places folders from Ableton.

    With 'all', includes built-in categories, Places roots (User Library,
    Current Project, Packs), and any folders added to Live's Places. Each
    added Places folder carries a "path" of "Places/<folder name>" to pass to
    get_browser_items_at_path; folders sharing a name get "Places/<name> (1)",
    "Places/<name> (2)", ... in Places order.

    Any loadable item (instrument, effect, preset, rack, plug-in, audio file, or
    .mid/.alc clip file) listed under built-in categories, User Library, Current
    Project, Packs or Places (including numbered "Places/<name> (k)" folders)
    loads by its listed uri with load_instrument_or_effect; a .mid/.alc clip
    file lands in an empty Session slot on that track or on a new track, as the
    reply says.
    Tracks inside another Live Set (.als) are listed and imported with
    list_set_tracks and load_set_track. load_device_from_path remains for
    loading a .adv, .adg or .amxd file directly by folder-name path (checking
    User Library first and the first matching Places folder) without looking up
    a URI first, or when a browser item reports no uri.

    Parameters:
    - category_type: Type of categories to get ('all', 'instruments', 'sounds', 'drums', 'audio_effects', 'midi_effects')
    """
    result = connection.get_ableton_connection().send_command(
        "get_browser_tree", {"category_type": category_type}
    )
    categories = result.get("categories", [])
    if "available_categories" in result and len(categories) == 0:
        return (
            f"No categories found for '{category_type}'. "
            f"Available browser categories: {', '.join(result.get('available_categories', []))}"
        )

    total_folders = result.get("total_folders", 0)
    header = f"Browser tree for '{category_type}' (showing {total_folders} folders):\n\n"
    return header + "".join(_format_browser_tree(category) + "\n" for category in categories)


@ableton_tool(
    "getting browser items at path",
    format_error=_browser_error("getting browser items at path", path_hints=True),
)
def get_browser_items_at_path(ctx: Context, path: str) -> str:
    """
    Get browser items at a specific path in Ableton's browser.

    Parameters:
    - path: Slash-separated path in the format "root/folder/subfolder", where
      root is a browser category (e.g. 'instruments', 'sounds', 'drums',
      'audio_effects', 'midi_effects', 'plugins'), a Places root
      ('User Library', 'Current Project', 'Packs'), or 'Places/<folder name>'
      for a folder added to Live's Places (e.g. 'Places/My Samples' or
      'Places/My Samples/Drums'). A bare Places folder name also works when it
      doesn't clash with a browser category; a category of the same name wins.
      When several Places folders share a name, use the numbered path the tree
      shows ('Places/Samples (2)'); the plain name returns an error listing them.
      Use get_browser_tree to discover available categories and Places folders.
      Any loadable item returned here with a uri (instrument, effect, preset,
      rack, plug-in, audio file such as .wav, .aif, .flac or .mp3, MIDI file
      (.mid) or Live Clip (.alc)) loads via load_instrument_or_effect, including
      items under Places (and numbered 'Places/<name> (k)' folders), User
      Library, Current Project and Packs. A MIDI file or Live Clip lands in an
      empty Session slot on that track or on a new track, as the reply says. Tracks inside a .als Live Set have no
      children in this listing; use list_set_tracks and load_set_track to list
      and import them. Use load_device_from_path when loading a .adv, .adg or
      .amxd file directly by folder-name path without browsing for a URI first,
      or when an item reports no uri.
    """
    result = connection.get_ableton_connection().send_command(
        "get_browser_items_at_path", {"path": path}
    )
    if "error" in result and "available_categories" in result:
        return (
            f"Error: {result.get('error', '')}\n"
            f"Available browser categories: {', '.join(result.get('available_categories', []))}"
        )
    return json.dumps(result, indent=2)


@ableton_tool("loading instrument by URI")
def load_instrument_or_effect(ctx: Context, track_index: int, uri: str) -> str:
    """
    Load a browser item (instrument, effect, preset, rack, plug-in, audio file, MIDI file or Live Clip) by URI.

    Searches built-in categories (instruments, sounds, drums, audio effects,
    MIDI effects, plugins), Places roots (User Library, Current Project, Packs),
    and user-added Places folders. Loading an audio file places a Session audio
    clip on an audio track or a Simpler device on a MIDI track. Audio files,
    MIDI files (.mid, .midi) and Live Clips (.alc) load with the highlighted or
    first empty Session clip slot on the track selected and never replace an
    existing clip; a track with no empty clip slot is refused before anything
    changes, as are group and non-MIDI non-audio tracks for audio files. MIDI
    files requested on an audio track are refused before selection or loading;
    choose a MIDI track. Live may put a MIDI file or Live Clip on a new track instead of track_index; the
    reply names the track that got the clip (1-based), the clip, and where it
    sits (Session slot or Arrangement bar), and an error says nothing was
    loaded when no clip appears. Audio files and items under
    Places, User Library, Current Project or Packs report what was created, the
    track, and the 1-based slot or device position; built-in category items
    report the new devices on the track. For tracks inside
    another .als Live Set, use list_set_tracks and load_set_track instead.

    Parameters:
    - track_index: Track number (1-based).
    - uri: The URI returned by get_browser_items_at_path (e.g., 'query:Synths#Instrument%20Rack:Bass:FileId_5116' or 'userfolder:/...#riff.wav').
    """
    ableton = connection.get_ableton_connection()
    result = _load_item(ableton, to_zero_based(track_index, "track_index"), uri)
    if not result.get("loaded", False):
        return f"Failed to load instrument with URI '{uri}'"
    created = result.get("created")
    if (
        created in ("clip", "track")
        or result.get("is_audio_file")
        or (created == "device" and not _is_builtin_category_uri(uri))
    ):
        return _format_created_item_reply(result, track_index, uri)
    new_devices = result.get("new_devices", [])
    if new_devices:
        return (
            f"Loaded instrument with URI '{uri}' on track {track_index}. "
            f"New devices: {', '.join(new_devices)}"
        )
    devices = result.get("devices_after", [])
    return (
        f"Loaded instrument with URI '{uri}' on track {track_index}. "
        f"Devices on track: {', '.join(devices)}"
    )


@ableton_tool("loading drum kit")
def load_drum_kit(ctx: Context, track_index: int, rack_uri: str, kit_path: str) -> str:
    """
    Load a drum rack and then load a specific drum kit into it.

    Parameters:
    - track_index: Track number (1-based).
    - rack_uri: The URI of the drum rack to load (e.g., 'Drums/Drum Rack').
    - kit_path: Path to the drum kit inside the browser (e.g., 'drums/acoustic/kit1').
    """
    ableton = connection.get_ableton_connection()
    ti = to_zero_based(track_index, "track_index")

    if not _load_item(ableton, ti, rack_uri).get("loaded", False):
        return f"Failed to load drum rack with URI '{rack_uri}'"

    kit_result = ableton.send_command("get_browser_items_at_path", {"path": kit_path})
    if "error" in kit_result:
        return f"Loaded drum rack but failed to find drum kit: {kit_result.get('error')}"

    loadable_kits = [item for item in kit_result.get("items", []) if item.get("is_loadable", False)]
    if not loadable_kits:
        return f"Loaded drum rack but no loadable drum kits found at '{kit_path}'"

    kit = loadable_kits[0]
    _load_item(ableton, ti, kit.get("uri"))
    return f"Loaded drum rack and kit '{kit.get('name')}' on track {track_index}"


@ableton_tool("listing external plugins")
def list_external_plugins(
    ctx: Context,
    query: str = "",
    max_results: int = 50,
    refresh_cache: bool = False,
) -> str:
    """List discovered external plugins (VST/AU), optionally filtered by name query.

    Parameters:
    - query: Optional case-insensitive search string.
    - max_results: Maximum number of plugins to display.
    - refresh_cache: If True, force a rescan instead of using cached results.
    """
    ableton = connection.get_ableton_connection()
    plugins = plugin_discovery.get_cached_external_plugins(ableton, force_refresh=refresh_cache)
    matches = (
        [plugin for _, plugin in plugin_discovery.rank_plugins(plugins, query)]
        if query
        else plugins
    )

    if not matches:
        if query:
            return f"No external plugins matched query '{query}'."
        return "No external plugins were discovered."

    shown = matches[: max(1, int(max_results))]
    lines = [f"External plugins discovered: {len(matches)} total, showing {len(shown)}", ""]
    lines.extend(
        f"  {number}. {plugin.get('name', 'Unknown')} (path: {plugin.get('path', '?')})"
        for number, plugin in enumerate(shown, start=1)
    )
    if len(matches) > len(shown):
        lines.append("")
        lines.append(f"Use max_results={len(matches)} (or a tighter query) to see more.")
    return "\n".join(lines)


@ableton_tool("loading external plugin")
def load_external_plugin(
    ctx: Context,
    track_index: int,
    plugin_name: str,
    exact_match: bool = False,
    refresh_cache: bool = False,
) -> str:
    """Load an external plugin onto a track by plugin name (no URI required).

    Parameters:
    - track_index: Track number (1-based).
    - plugin_name: Plugin name to match (e.g., "FabFilter Pro-Q 3").
    - exact_match: If True, require exact normalized name match.
    - refresh_cache: If True, force a rescan before matching.
    """
    if not plugin_name or not plugin_name.strip():
        return "Error: plugin_name is required."

    ableton = connection.get_ableton_connection()
    ti = to_zero_based(track_index, "track_index")
    plugins = plugin_discovery.get_cached_external_plugins(ableton, force_refresh=refresh_cache)

    scored = plugin_discovery.rank_plugins(plugins, plugin_name, exact_match=exact_match)
    if not scored:
        return (
            f"No external plugin matched '{plugin_name}'. "
            f"Try list_external_plugins(query='{plugin_name}') to inspect candidates."
        )

    top_score = scored[0][0]
    top_plugins = [plugin for score, plugin in scored if score == top_score]
    # Without an exact match, refuse to guess between equally strong candidates.
    if len(top_plugins) > 1 and top_score < plugin_discovery.EXACT_MATCH_SCORE:
        options = ", ".join(p.get("name", "?") for p in top_plugins[:MAX_AMBIGUOUS_MATCHES_SHOWN])
        return (
            f"Multiple plugins match '{plugin_name}': {options}. "
            "Please be more specific or set exact_match=True."
        )

    chosen = top_plugins[0]
    if _load_item(ableton, ti, chosen.get("uri")).get("loaded", False):
        return (
            f"Loaded external plugin '{chosen.get('name', '?')}' on track {track_index} "
            f"(matched '{plugin_name}')."
        )
    return f"Failed to load external plugin '{chosen.get('name', '?')}'."


@ableton_tool("loading device from path")
def load_device_from_path(ctx: Context, track_index: int, path: str) -> str:
    """Load a device, preset or rack from a file path in Live's browser.

    Walks the browser by name, so it reaches files that have no usable browser
    URI, such as a Max for Live device (.amxd), a device preset (.adv) or a
    rack (.adg) saved in the User Library.

    Parameters:
    - track_index: Track number (1-based).
    - path: Slash-separated path to the file, relative to the User Library,
      e.g. 'Presets/MIDI Effects/Max MIDI Effect/My Device.amxd'. Start with
      'Current Project', 'Packs' or the name of a folder added to Live's Places
      to look there instead. The extension may be left off when unambiguous.
    """
    if not path or not path.strip():
        return "Error: path is required."
    result = connection.get_ableton_connection().send_command(
        "load_device_from_path",
        {"track_index": to_zero_based(track_index, "track_index"), "path": path},
    )
    if not result.get("loaded", False):
        return f"Failed to load '{path}' onto track {track_index}."
    return (
        f"Loaded '{result.get('item_name', path)}' onto track {track_index} as device "
        f"'{result.get('device_name', '?')}' (device {result.get('device_index', 0) + 1})."
    )


@ableton_tool(
    "listing tracks in Live Set",
    format_error=_browser_error("listing tracks in Live Set", path_hints=True),
)
def list_set_tracks(ctx: Context, als_path: str) -> str:
    """List the tracks inside another Ableton Live Set (.als), as Live's browser shows them.

    Resolves *als_path* through the Remote Script (Places folders including
    'Places/<name>' and numbered 'Places/<name> (k)', Current Project, User
    Library, or Packs) and reads the Set's track children via Live's browser
    API when exposed. When Live's Python API returns no children for .als
    files (as on Live 12.4), falls back on macOS to expanding the Set in Live's
    Browser UI via accessibility after the standard UI-safety check, then
    collapses what it opened and restores focus.

    Parameters:
    - als_path: Browser path to the .als file (e.g. 'Places/My Project/Song.als'
      or 'Current Project/Backup.als').
    """
    if not als_path or not als_path.strip():
        return "Error: als_path is required."
    ableton = connection.get_ableton_connection()
    result = ableton.send_command("get_set_tracks", {"als_path": als_path})
    if result.get("needs_ui"):
        ui_result = live_set_tracks.list_set_tracks_via_ui(result, armed_reader=armed_tracks_reader)
        return json.dumps(ui_result, indent=2)
    tracks = [
        {
            "index": int(item.get("index", idx)) + 1,
            "name": item.get("name", "Unknown"),
            **({"uri": item["uri"]} if item.get("uri") is not None else {}),
        }
        for idx, item in enumerate(result.get("tracks") or [])
    ]
    payload = {
        "als_path": result.get("als_path", als_path),
        "als_name": result.get("als_name"),
        "als_uri": result.get("als_uri"),
        "via": result.get("via", "api"),
        "track_count": len(tracks),
        "tracks": tracks,
    }
    return json.dumps(payload, indent=2)


@ableton_tool(
    "loading track from Live Set",
    format_error=_browser_error("loading track from Live Set", path_hints=True),
)
def load_set_track(
    ctx: Context,
    als_path: str,
    track_name: str,
    position: int | None = None,
) -> str:
    """Import one track (with its devices and clips) from another Live Set (.als) into the open Set.

    Tries Live's browser API first, and falls back on macOS to Live's Browser UI
    (expanding the .als in the Browser, copying the track row, and pasting it
    at the requested track position) when Live's Python API exposes no .als
    children. Verifies and reports the imported track's 1-based index, devices,
    and arrangement/session clips (including bar and beat positions).

    Parameters:
    - als_path: Browser path to the source .als file (e.g. 'Places/My Project/Song.als'
      or 'Current Project/Other.als').
    - track_name: Name of the track inside the source .als to import, exactly as
      list_set_tracks returns it.
    - position: Optional 1-based track number where the imported track should
      be inserted (1 = first track; omit or None to append after the last track).
    """
    if not als_path or not als_path.strip():
        return "Error: als_path is required."
    if not track_name or not track_name.strip():
        return "Error: track_name is required."
    insert_index: int | None = None
    if position is not None:
        if isinstance(position, bool) or not isinstance(position, int):
            raise ValueError(f"position must be a 1-based integer, got {position!r}")
        insert_index = to_zero_based(position, "position")

    ableton = connection.get_ableton_connection()
    result = ableton.send_command(
        "load_set_track",
        {"als_path": als_path, "track_name": track_name, "insert_index": insert_index},
    )
    if result.get("needs_ui"):
        ui_result = live_set_tracks.load_set_track_via_ui(
            result,
            track_name,
            position=position,
            live=ableton,
            armed_reader=armed_tracks_reader,
        )
        return json.dumps(ui_result, indent=2)
    if not result.get("loaded", False):
        return f"Failed to load track '{track_name}' from '{als_path}'."

    num = int(result.get("signature_numerator", DEFAULT_TIME_SIGNATURE[0]))
    denom = int(result.get("signature_denominator", DEFAULT_TIME_SIGNATURE[1]))
    session_clips = [
        {"slot": int(sc.get("slot_index", 0)) + 1, "name": sc.get("name", "")}
        for sc in result.get("session_clips") or []
    ]
    payload = {
        "ok": True,
        "loaded": True,
        "via": result.get("via", "api"),
        "als_path": result.get("als_path", als_path),
        "als_name": result.get("als_name"),
        "als_uri": result.get("als_uri"),
        "track_index": int(result.get("track_index", 0)) + 1,
        "track_name": result.get("track_name", track_name),
        "tracks_imported": int(result.get("tracks_imported", 1)),
        "devices": result.get("devices", []),
        "arrangement_clips": live_set_tracks.format_clip_bars(
            result.get("arrangement_clips") or [], num, denom
        ),
        "session_clips": session_clips,
    }
    return json.dumps(payload, indent=2)
