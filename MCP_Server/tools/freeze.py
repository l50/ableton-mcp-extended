"""Freeze and unfreeze tracks with Live's own macOS context menu."""

import json
import logging
from functools import partial

import anyio
from mcp.server.fastmcp import Context

from MCP_Server import live_freeze, live_ui_state, remote_script_compat
from MCP_Server.app import mcp

logger = logging.getLogger(__name__)


async def _run(freeze: bool, ctx: Context, indices: list[int], timeout: float) -> str:
    def progress(done, total, item):
        # Progress notification failures must never abort an in-flight render.
        try:
            anyio.from_thread.run(ctx.report_progress, done, total, json.dumps(item))
        except Exception:
            logger.warning("Could not report freeze progress", exc_info=True)

    try:
        claim = live_ui_state.claim_ui()
    except live_ui_state.UnsafeUIState as exc:
        return json.dumps({"ok": False, "results": [], "stopped": str(exc)})
    try:
        # anyio runs the worker thread in a copy of this context.
        with remote_script_compat.running_tool("freeze_tracks" if freeze else "unfreeze_tracks"):
            result = await anyio.to_thread.run_sync(
                partial(live_freeze.run, indices, freeze, timeout, progress=progress, claim=claim)
            )
    finally:
        live_ui_state.release_ui(claim)
    return json.dumps(result)


@mcp.tool()
async def freeze_tracks(ctx: Context, track_indices: list[int], timeout: float = 300) -> str:
    """Freeze tracks sequentially and wait for each render to finish.

    Track indices are 1-based. Skips armed, group, already frozen, empty and
    non-freezable tracks. Stops on playback, recording, timeout or connection
    failure. Reports progress after each track and returns a status, frozen
    state, elapsed seconds and reason per attempted track. Requires macOS
    Accessibility and Arrangement view.
    """
    return await _run(True, ctx, track_indices, timeout)


@mcp.tool()
async def unfreeze_tracks(ctx: Context, track_indices: list[int], timeout: float = 300) -> str:
    """Unfreeze tracks sequentially, waiting for each state change.

    Track indices are 1-based. Skips armed, group and already unfrozen tracks.
    Stops on playback, recording, timeout or connection failure. Reports
    progress after each track and returns a status, frozen state, elapsed
    seconds and reason per attempted track. Requires macOS Accessibility and
    Arrangement view.
    """
    return await _run(False, ctx, track_indices, timeout)
