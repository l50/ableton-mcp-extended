"""The MCP tools, grouped by domain.

Importing this package registers every tool on ``MCP_Server.app.mcp``.
"""

from MCP_Server.tools import (
    arrangement,
    browser,
    clips,
    devices,
    export,
    freeze,
    meters,
    plugin_window,
    recording,
    save,
    session,
    take_lanes,
    time_edit,
    track_automation,
    track_delay,
    tracks,
    ui_state,
    warp_markers,
)

TOOL_MODULES = (
    session,
    tracks,
    recording,
    clips,
    browser,
    arrangement,
    devices,
    export,
    freeze,
    take_lanes,
    ui_state,
    save,
    time_edit,
    track_automation,
    track_delay,
    plugin_window,
    meters,
    warp_markers,
)
