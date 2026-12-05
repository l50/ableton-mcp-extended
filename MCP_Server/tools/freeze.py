"""Freeze and unfreeze tracks with Live's own macOS context menu."""

import contextlib
import json

import anyio
from mcp.server.fastmcp import Context

from MCP_Server import live_freeze
from MCP_Server.app import mcp


def _run(ctx: Context, indices: list[int], freeze: bool, timeout: float) -> str:
    def progress(done, total, item):
        # Progress notification failures must never abort an in-flight render.
        with contextlib.suppress(Exception):
            anyio.from_thread.run(ctx.report_progress, done, total, json.dumps(item))

    return json.dumps(live_freeze.run(indices, freeze, timeout, progress=progress))


@mcp.tool()
def freeze_tracks(ctx: Context, track_indices: list[int], timeout: float = 300) -> str:
    """Freeze tracks sequentially and wait for each render to finish.

    Track indices are 1-based. Skips armed, group, already frozen, empty and
    non-freezable tracks. Stops on playback, recording, timeout or connection
    failure. Returns a status, frozen state, elapsed seconds and reason per
    attempted track. Requires macOS Accessibility and Arrangement view.
    """
    return _run(ctx, track_indices, True, timeout)


@mcp.tool()
def unfreeze_tracks(ctx: Context, track_indices: list[int], timeout: float = 300) -> str:
    """Unfreeze tracks sequentially, waiting for each state change.

    Track indices are 1-based. Skips armed, group and already unfrozen tracks.
    Stops on playback, recording, timeout or connection failure. Returns a
    status, frozen state, elapsed seconds and reason per attempted track.
    Requires macOS Accessibility and Arrangement view.
    """
    return _run(ctx, track_indices, False, timeout)
