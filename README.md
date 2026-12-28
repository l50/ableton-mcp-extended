# Ableton MCP Extended
**Control Ableton Live using natural language via AI assistants like Claude or Cursor. This project provides a robust Model Context Protocol (MCP) server that translates natural language commands into precise actions within your Ableton Live session.**

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)
[![Ableton Live 11+](https://img.shields.io/badge/Ableton%20Live-11+-orange.svg)](https://www.ableton.com/)

---

Video demonstration: https://www.youtube.com/watch?v=7ZKPIrJuuKk

This tool is designed for producers, developers, and AI enthusiasts who want to streamline their music production workflow, experiment with generative music, and build custom integrations with Ableton Live.

**You can transform this conversation:**
```
👤 "Create a brief minimalist/neo-classical composition in a style similar to Ólafur Arnalds'. (Ableton MCP) / I've loaded four MIDI tracks called "Noire" and "Noire (2) ["Emotional Felt" presets], "Noire (2) ["Reversed Felt" preset, for ambient background], and "Noire (3) ["Ethereal Felt" preset, also for ambient background]. All loaded with nice piano instruments. You have also a MIDI track called "Strings" with a nice string ensemble instrument loaded. Feel free to add new instruments and effects, if pertinent."
🤖 "Creating MIDI clips... Adding effects... Done!"
👤 "Then, use ElevenLabs MCP to create a spoken-word audio clip (default voice and settings) with a relevant poem in the style of “Jim Morrison” to accompany the composition."  
🤖 "Generating poem... Transforming it into speech... Importing it into your session... Done!"
```

**Into this music production session**:

https://github.com/user-attachments/assets/d6ef2de5-bdeb-4097-acc0-67d70f7f85b3

---

## Key Features

This project provides comprehensive, programmatic control over the Ableton Live environment.

* **Session and Transport Control:**
    * Start and stop playback (`start_playback`, `stop_playback`), set tempo (`set_tempo`), and switch Live views (`set_ableton_view`).
    * Read session info (`get_session_info`), including tempo, time signature, and track counts, and check Remote Script compatibility (`get_server_info`).
    * Read Live's current audio CPU load (average and peak process usage) with `get_cpu_load`.

* **Track Management:**
    * Create (`create_midi_track`), duplicate (`duplicate_track`), rename (`set_track_name`), select (`select_track`), delete (`delete_track`, with `get_track_deletion_status` for Ableton's minimum-track rule), and inspect MIDI, audio, group, return, and master tracks (`get_track_info`, `list_tracks`). `select_track` sets Live's selected track directly and reads it back, with no undo step or device-chain change. See [Duplicating tracks](#duplicating-tracks).
    * Read and control track mixer properties: volume (`get_track_volume`, `set_track_volume`), panning (`set_track_panning`), mute (`set_track_mute`), solo (`set_track_solo`), and arm (`set_track_arm`). Mixer setters refuse silent linked changes when the target track is part of a multi-track selection unless `allow_linked=True` is passed. See [Multi-track selection and linked mixer changes](#multi-track-selection-and-linked-mixer-changes).
    * Inspect routing options (`get_track_routing_options`) and set a track's input type/channel (`set_track_input`) and monitoring (In/Auto/Off, `set_track_monitoring`) by the names Live shows.
    * Address tracks by number, name, or return letter, with an `expect_name` guard so a write fails instead of hitting the wrong track.
    * Change several tracks' mute/solo/arm/input/monitoring in one validated batch, with a dry run (`set_tracks_state`).
    * Check what is armed and what would record before recording (`get_recording_status`), and list every track compactly (`list_tracks`).
    * Sample track, return and Main output meters over a window (`get_output_meters`) to see which tracks are passing signal, returning peak and average levels in both dBFS and Live's raw 0-1 scale.
    * Inspect track grouping, fold state, and visibility (`get_track_info`, `list_tracks`), and collapse or expand tracks in the Arrangement (`control_arrangement_view`).

* **Session Clips and Notes:**
    * Create MIDI clips in Session clip slots (`create_clip`), add notes (`add_notes_to_clip`), rename clips (`set_clip_name`), and fire or stop clips (`fire_clip`, `stop_clip`).
    * Copy a Session clip into the Arrangement (`duplicate_clip_to_arrangement`).

* **Arrangement View, Transport & Locators:**
    * Jump playback (`set_song_time`), set or toggle the Arrangement loop (`set_arrangement_loop`), and list, jump to, create, or delete cue points/locators (`get_cue_points`, `jump_to_cue_point`, `create_cue_point`, `delete_cue_point`).
    * `control_arrangement_view` actions `zoom_in` and `zoom_out` narrow and widen the visible timeline without resizing tracks or hiding take lanes; `follow_on`/`follow_off` toggle Follow, and `collapse_track`/`expand_track` fold or unfold a track. Live's API cannot scroll the visible Arrangement window: `scroll_left` and `scroll_right` move only the insertion point earlier and later in time.

* **Arrangement Clip Editing:**
    * Create MIDI or audio clips directly in the Arrangement (`create_arrangement_midi_clip`, `create_arrangement_audio_clip`), delete clips (`delete_arrangement_clip`), and change clip properties such as name, mute, color, looping, loop start/end, gain, pitch, warping, and warp mode (`set_arrangement_clip_property`).
    * Copy part of an arrangement audio clip, given in seconds of its audio file, to a new bar on the same track with `copy_arrangement_clip_region`. The copy plays the original file, with no new audio file rendered.
    * Move an arrangement clip to a new bar on its track with `move_arrangement_clip`.
    * List a track's take lanes and each lane's clips (start, end, name, start and end markers, warping, and audio file) with `list_take_lanes`; insert an empty take lane with `insert_take_lane` and place a window of an existing audio file in it with `create_take_lane_audio_clip`, or change an existing take-lane clip's markers in place with `set_take_lane_clip_bounds`; comp a time range of one take lane onto the main lane with `comp_take_lane_region`, which replaces the main-lane clips in that range and trims the ones across its edges; and delete one take-lane clip or one empty take lane with `delete_take_lane_clip` and `delete_take_lane` (macOS UI). Live's script API cannot delete either (and its clip deletion removes the main-lane clip when given a take-lane clip), so the delete tools drive Live's own UI and read the result back. See [Take lanes](#take-lanes).
    * See [Copying and moving arrangement clips](#copying-and-moving-arrangement-clips).
    * Read the notes of an arrangement MIDI clip (`get_arrangement_clip_notes`), add notes (`add_notes_to_arrangement_clip`), and remove the notes in a range (`remove_arrangement_clip_notes`) without recreating the clip.
    * Split an arrangement clip at a beat (`split_arrangement_clip`), move its end (`set_arrangement_clip_end`), or set its start and end markers (`set_arrangement_clip_bounds`) without changing its loop state.
    * See [Arrangement clip notes, trimming and splitting](#arrangement-clip-notes-trimming-and-splitting).
    * Read, add, move, and remove warp markers on warped arrangement audio clips (`get_clip_warp_markers`, `add_warp_marker`, `move_warp_marker`, `remove_warp_marker`), reading the markers back and reporting before and after. See [Warp markers](#warp-markers).
    * `get_arrangement_info` lists each clip's exact beats (start, end, length), its loop and markers, the transport loop's start and length in beats, and flags tracks overridden by a Session View clip (`[OVERRIDDEN BY SESSION]`, mirrored as `overridden_by_session` in `get_track_info`).
    * Return playback from Session View clips to the Arrangement with `back_to_arrangement(track_indices=None)` (all tracks, or specific 1-based tracks on Live 12+), then read the state back. See [Arrangement clip notes, trimming and splitting](#arrangement-clip-notes-trimming-and-splitting).

* **Device and Parameter Control:**
    * Load instruments, effects, and presets from Ableton's browser by URI (`load_instrument_or_effect`), load drum kits (`load_drum_kit`), load devices/presets/racks by folder path (`load_device_from_path`), and discover or load external VST/AU plug-ins by name (`list_external_plugins`, `load_external_plugin`).
    * List parameters for any device on a track or nested inside racks (`get_device_parameters`, grouped by category or in full, with friendly parameter aliases), and inspect rack chains (`get_chain_info`) and Drum Rack pads (`get_drum_pad_info`).
    * Set device parameters using normalized values 0.0–1.0 (`set_device_parameter`), enable/disable or delete devices (`enable_device`, `disable_device`, `delete_device`), and step through device presets (`navigate_device_preset`).

* **Automation and Envelopes:**
    * Create or clear clip automation envelopes on arrangement clips (`manage_clip_automation`: `create`, `clear`, `clear_all`).
    * Write and read back arrangement (track) automation breakpoints—including song tempo—with `set_track_automation` and `get_track_automation`. Sampling values at given beats uses only the Remote Script; writing, clearing, and listing breakpoints use macOS UI scripting. See [Track automation](#track-automation-macos).

* **Browser Integration:**
    * Navigate and list items from Ableton's browser, including categories, Places roots (`User Library`, `Current Project`, `Packs`), and folders added to Live's Places (`get_browser_tree`, `get_browser_items_at_path`).
    * Load any loadable browser item—instruments, effects, presets, racks, plug-ins, audio files (`.wav`, `.aif`, `.flac`, `.mp3`, etc.), MIDI files (`.mid`), and Live Clips (`.alc`)—by its listed URI across categories, `User Library`, `Current Project`, `Packs`, and `Places` (`load_instrument_or_effect`), or load devices directly by folder-name path (`load_device_from_path`).
    * List the tracks inside another Live Set (`.als`) and import a track with its devices and clips into the open Set (`list_set_tracks`, `load_set_track`).
    * Place audio files from disk into the Arrangement (`create_arrangement_audio_clip`) or into a take lane (`create_take_lane_audio_clip`), or load browser audio files into Session slots / Simpler via `load_instrument_or_effect`.

* **Exporting Audio and Video (macOS):**
    * Render the Main output to WAV, AIFF, FLAC or MP3 with `export_audio`, choosing sample rate, bit depth, normalize, the rendered track (Main, one named track, or every track as its own file) and the range (whole Arrangement, loop brace, current selection, or a start and length you give in bars or beats).
    * Render the Arrangement's video along with the audio with `export_video`.
    * These drive Live's Export Audio/Video dialog through macOS UI scripting. See [Exporting audio and video](#exporting-audio-and-video-macos) for the requirements.

* **UI state, selection and saving (macOS):**
    * Read what Live's UI is doing with `get_ui_state`: Key Map and MIDI Map mode, open dialogs and their text, which view has focus, the transport, armed tracks, the selected track and whether the Arrangement has a time selection.
    * Remove a leftover time selection with `clear_selection`, which uses a menu command (no click in a lane) and checks the transport afterwards.
    * Save the open Set with `save_set` (returns the path and the file's new modification time) or to a new file with `save_set_as`. They run only when called.
    * Edit time across every track with `insert_time`, `delete_time`, `cut_time`, `paste_time` and `duplicate_time`: Live's own Insert Silence, Delete Time, Cut Time, Paste Time and Duplicate Time, which move clips, locators, tempo and track automation together. See [Time edits](#time-edits-macos).
    * Write arrangement (track) automation breakpoints at exact beats with `set_track_automation`, song tempo included, and read them back with `get_track_automation`; values are in dB, BPM and Live's other display units. See [Track automation](#track-automation-macos).
    * Read and set a track's Track Delay in milliseconds with `get_track_delay` and `set_track_delay`, by driving the mixer's Track Delay field; each returns the value Live shows, never the value asked for. See [Track Delay](#track-delay-macos).
    * Freeze or unfreeze tracks with `freeze_tracks` and `unfreeze_tracks`, which use each track's Arrangement context menu and wait for every render to finish. See [Freeze tracks](#freeze-tracks-macos).
    * Capture a plug-in's window as a PNG with `capture_device_window`: it opens or finds the window of a VST, VST3 or AU device, captures that window by its window id, and puts the window, the track selection and the frontmost app back. Optionally captures a numbered sequence while Live plays (`while_playing`). See [Plug-in window capture](#plug-in-window-capture-macos).
    * Every tool that drives Live's UI checks the UI state first and refuses, clicking nothing, in Key Map or MIDI Map mode, with a dialog open, or while Live is playing or recording. See [UI state and safety](#ui-state-and-safety-macos).

* **Voice & Audio Generation** 
    * Text-to-Speech Integration: Generate narration, vocal samples, or spoken elements through ElevenLabs MCP [included].
    * Custom Voice Creation: Clone voices for unique character in your tracks  
    * Sound Effects: Create custom SFX with AI
    * Direct Import: Generated audio appears instantly in your Ableton session

* **Extensible Framework for Custom Tools**
    * Example: XY Mouse Controller: Demonstrates creating custom Ableton controllers with the MCP framework
    * Ultra-Low Latency: High-performance UDP protocol enables responsive real-time control
    * Unlimited Possibilities: Build your own custom tools and controllers for Ableton Live

---

##  Quick Start (5 Minutes)

### Prerequisites
- Ableton Live 11+ (any edition)
- Python 3.10 or higher
- Claude Desktop or Cursor IDE

### 1. **Get the Code**
```bash
git clone https://github.com/l50/ableton-mcp-extended.git
cd ableton-mcp-extended
pip install -e .
```

### 2. **Install Ableton Script**
Run the installer from the repository root (uses only the Python standard library and works on macOS and Windows):

```bash
python3 MCP_Server/install_remote_script.py
```

By default it copies `AbletonMCP_Remote_Script/__init__.py` into `~/Music/Ableton/User Library/Remote Scripts/AbletonMCP/` on macOS or `~/Documents/Ableton/User Library/Remote Scripts/AbletonMCP/` on Windows, backs up any existing copy, and removes `__pycache__`. Pass `--user-library PATH` if your User Library lives elsewhere (see [Updating the Remote Script](#updating-the-remote-script)).

To install manually instead:
1. Find your Ableton User Library Remote Scripts folder:
   - **Windows**: `C:\Users\[You]\Documents\Ableton\User Library\Remote Scripts\`
   - **Mac**: `~/Music/Ableton/User Library/Remote Scripts/`
2. Create folder: `AbletonMCP`
3. Copy `AbletonMCP_Remote_Script/__init__.py` into this folder

### 3. **Configure Ableton**
1. Open Ableton Live
2. Go to **Preferences** → **Link, Tempo & MIDI**
3. Set **Control Surface** to "AbletonMCP"
4. Set Input/Output to "None"

### 4. **Connect AI Assistant**

**For Claude Desktop:**
```json
{
  "mcpServers": {
    "AbletonMCP": {
      "command": "python3",
      "args": ["/path/to/ableton-mcp-extended/MCP_Server/server.py"]
    }
  }
}
```

If you installed the package onto your `PATH`, you can also use `"command": "ableton-mcp-extended"` with no `args`.

**For Cursor:**
Add MCP server in Settings → MCP with the same command and path.

### 5. **Start Creating!** 
Open your AI assistant and try:
- *"Create a new MIDI track with a piano"*
- *"Add a simple drum beat"*
- *"What tracks do I currently have?"*

---

## How It Works

```mermaid
graph TB
    A[You: Natural Language] --> B[AI Assistant]
    B --> C[MCP Server]
    C --> D[Ableton Remote Script]
    D --> E[Ableton Live API]
    E --> F[🎵 Your Music]
    
    G[ElevenLabs AI] --> H[Generated Audio]
    H --> C
```

1. You issue a command in plain English to your AI assistant (e.g., "Create a new MIDI track and name it 'Bass'").
2. The AI Assistant understands the intent and calls the appropriate tool from the MCP server.
3. The MCP Server (started by `MCP_Server/server.py` or the `ableton-mcp-extended` entry point; tools live in `MCP_Server/tools/`) receives the tool call and constructs a specific JSON command.
4. The Ableton Remote Script (`AbletonMCP_Remote_Script/__init__.py`), running inside Live, receives the JSON command over TCP (`localhost:9877`).
5. The Remote Script executes the command using the official Ableton Live API, making the change in your session instantly.

**Crash-resilient stdio supervisor:** By default `MCP_Server/server.py` runs as a lightweight supervisor (`MCP_Server/supervisor.py`) that launches `server.py --worker` as a child process and forwards JSON-RPC over stdio. If the worker exits unexpectedly, the supervisor answers in-flight requests with an error, respawns the worker, and replays the MCP `initialize` handshake so hosts like Claude Desktop stay connected. Both processes log to `logs/ableton-mcp.log` inside the repository (override with `ABLETON_MCP_LOG=/path/to/file.log`). Pass `--worker` or set `ABLETON_MCP_NO_SUPERVISOR=1` to run the server in-process without the supervisor.

---

## Updating the Remote Script

The Remote Script in Live is a copy of `AbletonMCP_Remote_Script/__init__.py`, so it falls behind whenever you pull a newer server—and this fork's newer tools (recording safety, arrangement editing, device paths, take lanes, track automation, meters and CPU load, select/duplicate/freeze track, Places and Set track import, warp markers, `back_to_arrangement`, and `get_capabilities` itself) require this repository's Remote Script rather than the upstream copy.

When the server connects to Live it asks the script which commands it handles (`get_capabilities`) and logs one warning naming the tools that will not work, with the command to run. Tools registered with `@ableton_tool`, along with `freeze_tracks` and `unfreeze_tracks`, refuse up front with the same message after asking the script again (so a tool works as soon as Live restarts with the updated script) and before sending the command the script lacks:

```
select_track needs a newer AbletonMCP Remote Script: the copy Live loaded lacks select_track. Run `python3 /path/to/ableton-mcp-extended/MCP_Server/install_remote_script.py` and restart Live.
```

The other macOS UI tools are also listed in the connect warning and `get_server_info`; if one sends a command the loaded script lacks, the connection raises the same stale-script error (and `delete_take_lane_clip` / `delete_take_lane` keep their older-script refusal for same-named lanes and unnamed clips).

A script from before `get_capabilities` cannot list its commands. The server then sends a few read-only commands, which change nothing in Live, to work out which earlier version of the script it is, and names the tools that version lacks. `get_server_info` returns both sides: the path and SHA-256 of the script Live loaded (scripts with `get_capabilities` report them), whether it matches this checkout's copy, the tools that will not work, and the update command.

To update, run this from the checkout and restart Live (standard library only, works on macOS and Windows):

```bash
python3 MCP_Server/install_remote_script.py
```

It copies `AbletonMCP_Remote_Script/__init__.py` into `<User Library>/Remote Scripts/AbletonMCP/`, keeps the old copy next to it as `__init__.py.bak-YYYYMMDD-HHMMSS`, deletes that folder's `__pycache__`, and prints the line counts, the commands added and removed, and where the backup went. Options:

- `--user-library PATH`: the User Library to install into (default `~/Music/Ableton/User Library` on macOS; `~/Documents/Ableton/User Library` on Windows).

---

## Tool Reference

All 101 registered MCP tools are listed below by area.

**Indexing convention:** Track numbers, Session clip slots, Arrangement clip indices, devices, rack chains, parameters, take lanes, take-lane clips, and bars are **1-based** across the MCP tools, while beats are **0-based** (bar 1 = beat 0).

### Session, Transport & Server
- `get_session_info`: Return tempo, time signature, track/return counts, and master mixer state.
- `set_tempo`: Set the session tempo in BPM.
- `start_playback` / `stop_playback`: Start or stop Live's transport.
- `set_ableton_view`: Switch Live's view (`Arranger`, `Session`, `Detail`, `Detail/Clip`, `Detail/DeviceChain`, `Browser`).
- `get_server_info`: Compare the loaded Remote Script against this server (path, SHA-256, `stale`, unsupported tools, and update command).

### Tracks & Mixer
- `list_tracks`: Compactly list all session tracks (and optionally returns and master) with routing, mute/solo/arm, fold/visibility, device count, and arrangement clip count.
- `get_track_info`: Detailed track info including mixer state, devices, clip slots (`include_clip_slots`), routing, monitoring, group/fold state, freeze status, take-lane count, and `overridden_by_session`.
- `create_midi_track`: Insert a new MIDI track at a 1-based `index` (`-1` appends at the end).
- `set_track_name`: Rename a track.
- `duplicate_track`: Duplicate a session track immediately after the source, with optional rename, `clear_clips`, and `clear_take_lanes` (macOS UI when clearing take lanes).
- `select_track`: Set Live's selected track directly and read the selection back.
- `get_track_volume`: Read a track's fader volume (normalized 0.0–1.0 and dB) and panning.
- `set_track_volume` / `set_track_panning`: Set a track's volume (0.85 = 0 dB, 1.0 = +6 dB) or panning (-1.0 to 1.0), with `allow_linked` multi-selection protection.
- `get_track_deletion_status`: Report whether session tracks can be deleted (Ableton requires at least one session track).
- `delete_track`: Delete a session track by 1-based `track_index` or `track_name`.

### Recording Safety & Routing
- `get_recording_status`: Report transport recording flags, all armed tracks with input/monitoring, and safety warnings before recording.
- `get_track_routing_options`: List a track's current input/output routing and available type/channel names.
- `set_track_mute` / `set_track_solo` / `set_track_arm`: Set mute, solo (with optional `exclusive`), or arm (with optional `exclusive`) by track index, name, or return letter, with `expect_name` and `allow_linked` guards.
- `set_track_input` / `set_track_monitoring`: Set a track's input type/channel or monitoring (`in`, `auto`, `off`) by name, with `expect_name` and `allow_linked` guards.
- `set_tracks_state`: Apply mute/solo/arm/input/monitoring changes across multiple tracks in one validated batch, with `dry_run` and `allow_linked`.

### Output Meters & CPU Load
- `get_output_meters`: Sample peak and average output levels (raw 0.0–1.0 and dBFS) over 1–5000 ms for selected or all session tracks, returns, and Main.
- `get_cpu_load`: Return Live's `average_process_usage` and `peak_process_usage`.

### Session Clips
- `create_clip`: Create an empty MIDI clip in a Session clip slot with a given length in beats.
- `add_notes_to_clip`: Add MIDI notes (`pitch`, `start_time`, `duration`, `velocity`, `mute`) to a Session clip.
- `set_clip_name`: Rename a Session clip.
- `fire_clip` / `stop_clip`: Launch or stop a Session clip.

### Arrangement View, Transport, Loop & Cue Points
- `get_arrangement_info`: List transport state, Arrangement loop, clips (bars, beats, loop, markers, audio source), and `[OVERRIDDEN BY SESSION]` flags for one or all tracks.
- `back_to_arrangement`: Stop Session clips and return all tracks (or specific tracks on Live 12+) to Arrangement playback, reading state back.
- `set_song_time`: Move the playhead to a 1-based `bar` or 0-based `beat`.
- `set_arrangement_loop`: Enable/disable and position the Arrangement loop brace, reading back what Live applied.
- `control_arrangement_view`: Horizontal `zoom_in`/`zoom_out`, `scroll_left`/`scroll_right` (moves the insertion point only; Live's API cannot scroll the visible window), `follow_on`/`follow_off`, and `collapse_track`/`expand_track`.
- `get_cue_points` / `jump_to_cue_point`: List Arrangement locators or jump by `direction` (`next`/`prev`) or `name`.
- `create_cue_point` / `delete_cue_point`: Place or delete a locator at `bar` + `beat` offset (or absolute `beat` when `bar=0`) and verify the result.

### Arrangement Clips & Notes
- `create_arrangement_midi_clip` / `create_arrangement_audio_clip`: Place an empty MIDI clip (with optional `name`) or an audio file from disk in the Arrangement.
- `duplicate_clip_to_arrangement`: Copy a Session clip into the Arrangement at a bar or beat.
- `delete_arrangement_clip`: Delete an arrangement clip by index or name.
- `set_arrangement_clip_property`: Set clip properties (`name`, `muted`, `color`, `looping`, `loop_start`, `loop_end`, `gain`, `pitch_coarse`, `pitch_fine`, `warping`, `warp_mode`).
- `copy_arrangement_clip_region` / `move_arrangement_clip`: Copy an audio file region (in seconds) or move an arrangement clip to a new bar/beat on the same track with verification.
- `get_arrangement_clip_notes` / `add_notes_to_arrangement_clip` / `remove_arrangement_clip_notes`: Read, add, or remove notes in a range (optionally one pitch) of an arrangement MIDI clip.
- `set_arrangement_clip_bounds` / `set_arrangement_clip_end` / `split_arrangement_clip`: Adjust start/end markers, trim/lengthen an arrangement clip's right edge, or split a clip at a beat without losing loop state.
- `manage_clip_automation`: Create or clear automation envelopes (`create`, `clear`, `clear_all`) on an arrangement clip.

### Warp Markers
- `get_clip_warp_markers`: Read `{beat_time, sample_time}` warp markers of a warped arrangement audio clip.
- `add_warp_marker` / `move_warp_marker` / `remove_warp_marker`: Add, move, or remove warp markers with read-back verification.

### Take Lanes
- `list_take_lanes`: List a track's take lanes and each lane's clips (Remote Script).
- `insert_take_lane`: Insert an empty take lane on an audio or MIDI track (Remote Script).
- `create_take_lane_audio_clip`: Place a marker window of an audio file into an existing take lane (Remote Script).
- `set_take_lane_clip_bounds`: Change a take-lane clip's markers in place, keeping its left edge and refusing overlap with its next neighbour (Remote Script).
- `comp_take_lane_region`: Copy a beat range of one take lane onto the main lane, replacing/trimming main-lane clips with rollback protection (Remote Script).
- `delete_take_lane_clip` / `delete_take_lane`: Delete one take-lane clip or one empty take lane via Live's UI with identity verification (**macOS only**).

### Devices, Racks & Presets
- `get_device_parameters`: List a device's parameters grouped by category or in full (`category`, `show_all`), supporting nested `device_path` and friendly aliases.
- `set_device_parameter`: Set a device parameter (by name, alias, or 1-based index) to a normalized 0.0–1.0 value, supporting `device_path`.
- `enable_device` / `disable_device`: Activate or bypass a device on a track or inside nested racks (`device_path`).
- `get_chain_info`: List a rack's chains or a chain's devices at any nesting depth (`device_path`).
- `get_drum_pad_info`: List filled pads and their devices in a Drum Rack.
- `delete_device`: Remove a device from a track by index or name.
- `navigate_device_preset`: Step to the `next`, `previous`, or `current` preset on a device.

### Browser, Plug-ins & Importing Set Tracks
- `get_browser_tree` / `get_browser_items_at_path`: Browse Live's categories, `User Library`, `Current Project`, `Packs`, and user-added `Places/<folder>` folders.
- `load_instrument_or_effect`: Load any browser item with a URI (instruments, effects, presets, racks, plug-ins, audio files, `.mid`, `.alc`) onto a track.
- `load_drum_kit`: Load a Drum Rack URI and a kit from a browser path onto a track.
- `list_external_plugins` / `load_external_plugin`: Search cached VST/AU plug-ins and load one onto a track by name.
- `load_device_from_path`: Load a `.amxd`, `.adv`, or `.adg` file by folder-name path in User Library, Current Project, Packs, or Places.
- `list_set_tracks` / `load_set_track`: List tracks inside another `.als` Live Set and import one track (with devices and clips) into the open Set (falls back to Live's Browser UI on **macOS** when Live's API exposes no `.als` children, as on Live 12.4).

### UI State, Saving, Time Edits, Track Automation, Track Delay, Freeze, Capture & Export (macOS)
- `get_ui_state` / `clear_selection`: Read Live's UI safety state (Key/MIDI Map mode, dialogs, focus, transport, time selection, armed and selected tracks) or clear an Arrangement time selection (**macOS only**).
- `save_set` / `save_set_as`: Save the open Live Set in place or to a new `.als` path and verify the written file (**macOS only**).
- `insert_time` / `delete_time` / `cut_time` / `paste_time` / `duplicate_time`: Run Live's all-track time edits (moving clips, locators, tempo, and track automation together) with range and clip/locator read-back (**macOS only**).
- `get_track_automation` / `set_track_automation`: Read or write Arrangement track automation breakpoints (including song tempo) in display units. Sampling at `beats` uses only the Remote Script; listing breakpoints and writing/clearing require **macOS**.
- `get_track_delay` / `set_track_delay`: Read or set a track's mixer Track Delay in milliseconds (-1000 to 1000 ms) with read-back (**macOS only**).
- `freeze_tracks` / `unfreeze_tracks`: Freeze or unfreeze tracks sequentially via Live's Arrangement context menu with progress notifications (**macOS only**).
- `capture_device_window`: Capture a VST/VST3/AU plug-in window (or a `while_playing` sequence) as PNG by window ID (**macOS only**; also needs Screen Recording permission).
- `export_audio` / `export_video`: Render audio (`wav`, `aiff`, `flac`, `mp3`) or video + audio via File > Export Audio/Video with typed range, rendered track selection, and `afinfo` verification (**macOS only**).

---

## Advanced Features

<details>
<summary><strong>🚀 High-Performance Mode (UDP Server)</strong></summary>


For real-time parameter control with ultra-low latency:

```bash
# Install the hybrid server (macOS User Library path; on Windows use
# %USERPROFILE%\Documents\Ableton\User Library\Remote Scripts\AbletonMCP_UDP\)
cp -r Ableton-MCP_hybrid-server/AbletonMCP_UDP/ ~/Music/Ableton/User\ Library/Remote\ Scripts/AbletonMCP_UDP/

# Try the XY Mouse Controller example
cd experimental_tools/xy_mouse_controller
python3 mouse_parameter_controller_udp.py
```

This demonstrates how to build:
- Custom real-time controllers for Ableton
- Expressive performance tools
- Interactive music applications
</details>

<details>
<summary><strong>🎤 ElevenLabs Voice Integration</strong></summary>


This repository can be integrated with other MCP servers, such as one for ElevenLabs, to generate and import audio directly into your project.

Set up the ElevenLabs MCP server according to its instructions.

Update your AI assistant's config to include both servers.

Example mcp-config.json:

```json
{
  "mcpServers": {
    "AbletonMCP": {
      "command": "python",
      "args": ["/path/to/ableton-mcp-extended/MCP_Server/server.py"]
    },
    "ElevenLabs": {
      "command": "python",
      "args": ["/path/to/elevenlabs_mcp/server.py"],
      "env": {
        "ELEVENLABS_API_KEY": "your-api-key-here"
      }
    }
  }
}
```

</details>

---

## UI state and safety (macOS)

Key Map and MIDI Map mode, dialogs, keyboard focus and the Arrangement time selection are not in Live's Remote Script API, so `get_ui_state` reads them through macOS accessibility. Armed tracks and the selected track come from Live itself.

**macOS permissions for UI-driving tools:** Every macOS UI tool below requires the app running the MCP server (Claude Desktop, Cursor, Terminal, etc.) to have **Accessibility** (`System Settings > Privacy & Security > Accessibility`) and **Automation** permission to control **System Events** (`System Settings > Privacy & Security > Automation`). `capture_device_window` additionally requires **Screen & System Audio Recording** (`System Settings > Privacy & Security > Screen & System Audio Recording`). Restart the host app after granting permissions.

`get_ui_state` reports and never refuses. Its `safe_to_drive` is false, with the reasons in `unsafe_reasons`, in Key Map or MIDI Map mode, with any dialog open (the Export dialog, the Save panel, "Save changes?", the crash-recovery prompt and Live's other prompts), while playing or recording, with Computer MIDI Keyboard on, or when something could not be read. A value accessibility cannot tell apart is `null`, never a guess: for example `time_selection.present` is `null` while a view other than the Arrangement has focus. After a crash Live shows a "Report a Crash" help panel in its Learn View; that is a view, not a dialog, so `get_ui_state` reports it as `crash_report_panel: true` without treating the UI as unsafe.

`export_audio`, `export_video`, `clear_selection`, `save_set`, `save_set_as`, the time-edit tools (`insert_time`, `delete_time`, `cut_time`, `paste_time`, `duplicate_time`), `delete_take_lane_clip`, `delete_take_lane`, `get_track_delay`, `set_track_delay`, `capture_device_window`, `freeze_tracks`, `unfreeze_tracks`, `list_set_tracks` and `load_set_track` (when falling back to the Browser UI), and `set_track_automation` (and `get_track_automation` when it lists breakpoints, and `duplicate_track` with `clear_take_lanes`) all run this check first and refuse. The export tools never make a time selection or move the loop brace, so an export leaves the loop and the selection as it found them. After an export the Arrangement has no time selection (one that was already there is cleared with Playback > Move Insert Marker To Playhead) and the transport is as it was; the reply says so in `selection_cleared` and `transport_unchanged`, and a click that started playback is stopped. Clip and track selections are not cleared.

`save_set` needs a Set that already has a file (use `save_set_as` for an untitled one), and Live only enables Save while the Set has unsaved changes. Live saves a never-saved Set into a `<name> Project` folder it creates, so `save_set_as` returns the real `path` and the `requested_path`.

---

## Time edits (macOS)

`insert_time(beat, beats)`, `delete_time(start_beat, length_beats)`, `cut_time(start_beat, length_beats)`, `paste_time(beat)` and `duplicate_time(start_beat, length_beats)` run Live's own all-track commands (Create > Insert Silence, Edit > Delete Time, Cut Time, Paste Time, Duplicate Time). Positions are quarter-note beats from the start of the song on the sixteenth grid (multiples of 0.25). The edits are permanent: nothing here undoes, confirms or previews them.

Live 12 has no selection field to type into, so the range is set with the Arrangement loop: the loop is set to the range through the Remote Script, Edit > Select Loop turns it into the time selection, and the selection is read back from the Arrangement Editor's accessibility title (for example `Timeline, 5 to 6, selected on 9 Tracks`, which gives the range to a sixteenth). `paste_time` places the insert marker with the playhead (Playback > Move Insert Marker To Playhead) and reads it back the same way. A range that Live does not show as asked for, a menu item that is missing or disabled (for example Paste Time with nothing on Live's clipboard), or an unsafe UI state refuses the call before anything is edited.

After the edit the loop (on or off, start, length) and the playhead are put back exactly and read back, the time selection is cleared and the transport is checked, as for the other UI tools. Live shortens the song length when the loop moves in and then refuses a longer loop, so a loop that ran past the last content is walked back out in steps. A loop brace that Live itself moves with an edit is reported as it was seen (`loop.after_edit`) while the range loop is in use; the loop you had is restored as it was.

Every reply lists the positions of all clips and locators before and after, read from Live, with what moved, changed, was removed or was added. Tempo and track automation move with the edit but cannot be read through the Remote Script, so they are not reported. If a step fails after the menu item was clicked, `error` says the arrangement was edited and `state_left` says what state Live was left in. `cut_time` and `paste_time` use Live's own clipboard, which holds one range at a time, never the macOS pasteboard.

---

## Track automation (macOS)

`set_track_automation(track, parameter, points, clear_range=None)` writes arrangement (track) automation breakpoints, and `get_track_automation(track, parameter, beats=None, start_beat=None, end_beat=None)` reads them. `track` is a track number (1-based) or name, or `"song"` with `parameter="tempo"` for the song tempo; `parameter` is `"volume"`, `"panning"`, `"send A"` or `"<device>/<parameter>"`. Points are `[beat, value]` pairs with beats from the song start (bar 1 = beat 0) and values in the units Live shows: dB, BPM, panning -50 (50L) to 50 (50R). For silence give `"-inf"` (or any dB value at or below -70): Live's value field accepts -70 but not "-inf", and stores -70 as the fader minimum, which it shows as "-inf dB". `clear_range=[start, end]` first deletes that parameter's breakpoints in the range and nothing else.

Live's Remote Script API cannot reach arrangement envelopes (only clip envelopes), so the tools use what Live does offer:

- Reading values at beats (`get_track_automation(..., beats=[...])`) uses only the Remote Script: with the transport stopped a parameter follows its automation when the playhead moves, so the playhead is set to each beat, the value and Live's own text for it are read, and the playhead is put back. On a tempo slope Live reports the tempo a little ahead of the playhead (about an eighth of a beat), so tempo values there run ahead of the envelope.
- Writing, clearing and listing breakpoints drive Live's own keyboard editing of automation (Live 12 manual, "Accessibility and Keyboard Navigation"), with no mouse clicks: Automation Mode is turned on, the lane is chosen with the control's context menu > Show Automation (for a device parameter, from the track's volume lane with Shift+Option+Down; a parameter name shared on the track is refused), the insert marker is put on the beat with the playhead and Playback > Move Insert Marker To Playhead, Enter creates the breakpoint, its value is typed into Live's value field (so Live does the unit conversion) and Return commits it. Option+Right steps from breakpoint to breakpoint (the playhead follows, so the time is exact) and Delete removes the selected one.

Every step is read back from the Arrangement Editor's accessibility title, which names the selected lane (`selected on Automation lane Track Volume in Drums`), and the value field is read before Return. After writing, the breakpoints are listed again from Live (values from the label Live shows next to each selected breakpoint) and the envelope is sampled at each requested beat; the reply reports what Live holds and is `ok` only when that matches the request within 0.05 display units and 0.0001 beats. A mismatch is a plain failure, never reported as success. Automation Mode, the Main track's fold (for the tempo lane), the playhead, the breakpoint and time selections and the transport are put back and checked. The track's automation lane is left showing the written parameter (visible in Automation Mode). Live's navigation also stops where a clip starts or ends; such a stop is marked `clip_edge` and nothing is deleted there. Nothing is saved. Each breakpoint takes some seconds.

---

## Freeze tracks (macOS)

`freeze_tracks(track_indices, timeout=300)` and `unfreeze_tracks(track_indices, timeout=300)`
process 1-based track numbers sequentially. They select each track, use Live's Arrangement
context menu through macOS Accessibility, and wait for `is_frozen` to change. They send an
MCP progress notification after each track, and the reply reports the outcome and elapsed
seconds for every attempted track; a timeout or lost connection stops the run with an error.
Socket calls that fail in transit, and Live's own "Timeout waiting for operation" replies,
are retried; any other error Live reports stops the run at once. While a run is in progress,
other tools that click or type in Live refuse to start; other calls to Live still work and
take turns with the run on the shared connection. Already matching, armed and group tracks are
skipped; freezing also skips empty tracks and tracks Live reports cannot be frozen.
Playback, Arrangement Record and Session Record must all be off and are checked again
before the menu press and while waiting. A transport change stops the run. Since a menu
press and a transport change cannot be atomic, do not start playback or recording during
these operations. The Arrangement view must be visible, Accessibility must be granted to
the MCP server process, and the current Remote Script must be installed. Track names and
occurrences are rechecked during the run. A track header matches when its name equals the
track name, or is the track name followed by `, ` and a status such as `Frozen`, compared
case-sensitively; so `Kick` and `Kick Sub` coexist, but `Kick` next to a track named
`Kick, Sub` is refused as ambiguous. Avoid
renaming, adding, deleting or reordering duplicate-named tracks while the operation runs.

---

## Multi-track selection and linked mixer changes

When multiple tracks are selected together in Live, changing a mixer control on one selected track moves every selected track together. To prevent silent side effects, `set_track_volume`, `set_track_panning`, `set_track_mute`, `set_track_solo`, `set_track_arm`, `set_track_input`, `set_track_monitoring` and `set_tracks_state` accept an optional `allow_linked` flag (default `False`):

- With `allow_linked=False` (default): if the target track is part of a multi-track selection (checked via `Track.is_part_of_selection` before writing for volume, panning, mute, monitoring and input routing) or if writing moves any other track (checked against a pre-write snapshot of every track), the call fails with a multi-selection error (`deselect first or pass allow_linked=true`) and leaves every track's value as it was (restoring and confirming originals if a write already ran).
- With `allow_linked=True`: the write is applied and, whenever at least one other track changed, the reply includes a `linked_changes` list naming every track whose value changed along with its before and after values (including dB for volume). Automated parameters read their automation value at the playhead and are only listed if their value actually changed.
- When only the target track is affected, the reply is unchanged.

---

## Duplicating tracks

`duplicate_track(track_index, name=None, clear_clips=False, clear_take_lanes=False)` copies a session track immediately after its source and returns the new 1-based index. The copy is unarmed, unsoloed and unmuted. `clear_clips` removes arrangement clips (session clips remain); `clear_take_lanes` removes the copy's take lanes using the guarded macOS accessibility workflow described below. Duplicating and clearing clips work while Live plays; with `clear_take_lanes`, the tool first checks that Live's UI is safe to drive (not playing or recording, no Key Map or MIDI Map mode, no open dialog, accessibility permitted) and makes no copy if it is not. Group tracks are not supported. If a take-lane deletion fails, the reply identifies the already-created copy and the error; earlier deletions remain applied.

---

## Take lanes

`list_take_lanes(track_index)` lists a track's take lanes and their clips through the Remote Script and changes nothing. Each clip has its name, start and end (song beats), `start_marker` and `end_marker` (the part of its source it plays: beats, or seconds of the file for unwarped audio), `warping` and `file` (null for MIDI). After a loop recording every pass usually plays the same recorded file, pass *k* sitting at its own markers.

`insert_take_lane(track_index)` inserts one empty take lane on an audio or MIDI track and returns its `lane_index` and the new `lane_count`. `create_take_lane_audio_clip(track_index, lane_index, file_path, position, start_marker, end_marker, name)` places one clip from a file already on the Live machine into an existing lane. Indices are 1-based; `position` is the song beat where the window's start (`start_marker`) lands, not where the start of the file lands. For example, `position=16, start_marker=4, end_marker=8` places that source window at song beat 16. Markers follow the imported clip's warp state (beats for warped audio, seconds for unwarped audio). It disables looping, sets the loop range before the markers, and verifies position, markers and name after Live applies them. The reply's `clip` has the same fields as the listing. Bad indices, a missing file, a MIDI track, an inverted window, and a lane with a clip ending after `position` (the imported file first spans its full length and would overwrite it, so fill a lane in time order) are refused before anything changes. If Live fails after creation, the clip is left in place for inspection; no unsafe API deletion is attempted. Both tools use the Live API without UI automation.

`set_take_lane_clip_bounds(track_index, lane_index, clip_index, start_marker=None, end_marker=None)` changes the source window of an existing take-lane clip. All indices are 1-based, as the listing reports them. Supply either marker or both; omitted markers keep their old value. Markers use beats for MIDI and warped audio, seconds for unwarped audio. The clip's left edge (`start_time`) stays at the same song beat. An unlooped clip's loop range follows its markers; a looped clip keeps its looping and loop range. The reply contains `track_index`, `lane_index`, `clip` in the listing's format, and `previous` with the old markers and loop range. Bad indices, no marker supplied, nonfinite or inverted markers, a negative audio start marker, Arrangement recording, and a longer window that would overlap the next clip in the same lane are refused before writes. Narrowing a window, or sliding it to one that overlaps the old one without lengthening it, never moves the right edge outward. A new window that does not overlap the old one makes the clip briefly span both, so it is refused if that span would reach the next clip; go there in two or more overlapping steps, or use a lane of its own. For unwarped audio the seconds a window adds are checked at Live's fastest tempo (999 BPM), because tempo automation can change their length in beats, so widening can be refused where it would fit at the present tempo. After applying the window one Live tick per step, the tool verifies both markers, the left edge and every other clip in the lane; a failed edit restores the old markers and loop range and reports an error. It uses the Live API without UI automation.

`comp_take_lane_region(track_index, lane_index, start_time, end_time, shift_beats=0)` does what Live's comping does: it copies what take lane `lane_index` plays from `start_time` to `end_time` (song beats) onto the main lane, `shift_beats` later (0 keeps the take where it was recorded). The take lane is left as it was. Each take-lane clip the range touches is copied as a new clip made from the take's own audio file (or with its notes, for MIDI), given the take's warping, warp mode, gain and pitch, and narrowed to its part of the range: loop range first, then markers, because a clip made from a recorded file opens on the recording's last pass. The copy must come out with the take's warp markers. `Track.duplicate_clip_to_arrangement` is not used, because given a take-lane clip, Live 12.4 copies the main-lane clips in that clip's span instead. On the main lane, clips inside the range are replaced, clips across its edges are trimmed to the parts outside it, and where the lane has no clip inside the range the main lane is left empty. It works through the Remote Script, with no UI scripting, and Live may be playing. The copies, and backups of the main-lane clips the range touches, are built and checked past the end of the track before the main lane changes; the result is then read back (the copies, the trimmed parts, every other main-lane clip, and every take lane), and if anything is wrong the backups are put back. An index out of range, an empty or inverted range, a range in which the lane has no clip, a destination outside the song, a looped take-lane clip whose loop repeats (a looped clip whose loop covers it once is comped as an unlooped one), and a comp while Live is recording in the Arrangement are refused before anything changes. The reply lists the new main-lane clips (`clips`, plus `clip` when there is one) with the take-lane clip each came from, the main-lane clips it `replaced`, and those it `trimmed`, with the beats each kept.

`delete_take_lane_clip(track, lane, clip)` and `delete_take_lane(track, lane)` (**macOS only**) delete one clip of a take lane, or one empty lane (a lane that still has clips is refused). `track_index` is a 1-based track number (`track` may also be a track name); `lane_index`, `lane` and `clip` are the 1-based numbers `list_take_lanes` shows, and they shift after a delete, so list again before the next one.

Live's script API has no way to delete a take lane, and `Track.delete_clip` given a take-lane clip removes a clip of the *main* lane and leaves the take-lane clip in place, so these tools never call it. They select the item in Live's own UI through macOS accessibility and send Live's own Delete command, with the same guard as the other UI tools (Key Map or MIDI Map mode, a dialog, playing or recording all refuse). What makes them safe:

- A request the listing shows to be wrong (a lane or clip number out of range, a lane with clips, or two same-named clips in one lane that sit at the same or nearly the same place) is refused before the UI is touched. A clip with no name reads "Untitled" in Live, the same as a clip really named "Untitled", so the two count as one name for that last check.
- Live describes the selection in the title of the Arrangement Editor ("Timeline, 3 to 4, selected on Take Lane Edit in TL test, Track 4 of 6, 1 selected clip: Middle"). The delete is sent only when that title is exactly the one clip or lane asked for: never a main-lane clip, another lane, a range over several lanes or a track. A clip is selected by a click on its header strip and checked against the clip's name and span; a lane through its header's menu.
- Live's description carries a lane's name but not its position, and a clip's name but not which lane's copy it is, so it cannot tell **lanes that share a name** (Live names every lane it inserts "Lane") or **clips with no name** apart. Two more proofs do, and they need the newer Remote Script (it adds `get_detail_clip_identity` and `set_take_lane_name`):
  - A clip is also proven by object identity. After the click, `get_detail_clip_identity` (read-only) says which track, take lane and clip `Song.View.detail_clip` is, by identity against each lane's clips. The delete is sent only when that is the requested clip, and again immediately before it is sent. If the first row tried holds another lane's copy, the identity says so and the next row with that name is tried; a wrong row costs a click and never a delete.
  - A lane has nothing to read, so an empty lane that shares its name is given a unique temporary name (`mcp-delete-` and eight hex digits) for the moment of its deletion: set through `set_take_lane_name`, which can change a take lane's name and nothing else, and only on a lane that still has the name it is expected to have. The listing must then show that name on that lane only and exactly one lane header must carry it before the lane is selected, proven by that name in the selection's title, and deleted. If the lane is not deleted for any reason (a refused selection, a failing step, a deletion that Live undid or did not make) its original name is put back and read back, and the reply says so in `temp_name`. No other lane or clip is ever renamed.
  - Undo after a successful lane delete (measured on Live 12.4.16): Edit > Undo offers "Undo Delete Take Lane(s)". One step brings the lane back under its temporary name (`mcp-delete-...`), and a second step ("Undo Custom Action", the rename) puts the lane's own name back. Only after those two steps is the Set as it was before the call; a third step undoes something earlier.
  - With an older Remote Script in Live the tools refuse these two cases, touching nothing, with a message saying that a newer Remote Script is needed: run `python3 MCP_Server/install_remote_script.py` and restart Live (see [Updating the Remote Script](#updating-the-remote-script)), or rename the lanes and name the clips by hand.
- Before and after, every track's main lane is read in full (each clip's fields and, for a MIDI clip, its notes) together with every take lane. Every main lane must be equal, every other take lane unchanged, and the target track's take lanes must differ by exactly the one item. If anything else changed, Live's own Undo is pressed (only when its menu item names a delete), the Set is read again, and the call fails saying what happened.
- What the call changed to get there (the take-lane view of the track, the Device View, the scroll position, the selection, keyboard focus) is put back and read back. The reply says so in `view`, `item_selection`, `focus` and `clean`, and `ok` is true only when every read-back agrees. It reports what Live shows afterwards in `take_lanes_after`.
- A large Set takes longer, but not in proportion to its size: the track and take-lane headers are read in bulk, as are the clips, notes and take lanes of the whole Set, and a lane far off screen is reached in a few long scrolls. (A Remote Script older than this server still works, but reads the Set clip by clip, which is much slower: reinstall it.) Before the UI is touched the first read of the headers and of the Set is timed. When the whole call would take more than about two minutes, or one of these reads does not finish in time, it is refused (`refused`, with the reason in `error`) and nothing has changed: reinstall the Remote Script if `error` says it is the slow part, else delete the item by hand, or remove tracks and lanes the Set no longer needs. A UI step that does not answer within 20 s ends the call, and after a second one nothing more is asked of Live's UI; `warnings` then says what was not put back. If the delete or its undo timed out, the Set is read as after any delete to find out what it did.

The Arrangement must show the clip: the Device View is hidden while the call runs (it is shown again afterwards) and the lanes are scrolled into view, but a clip beyond the right edge of the visible timeline or narrower than a few points is refused. Clips are clicked at the Arrangement's current zoom; the loop is never changed.

## Track Delay (macOS)

`get_track_delay(track)` and `set_track_delay(track, ms)` read and set a track's Track Delay, the mixer's per-track timing offset in milliseconds (a negative value plays the track earlier). `track` is a 1-based track number or a track name. Live accepts -1000 to 1000 ms.

Live's script API has no Track Delay (probed on Live 12.4.16: neither `Track` nor `MixerDevice` has a delay attribute), so the tools drive the mixer's Track Delay field through macOS accessibility, after the same UI-state check as the other UI tools. The field is hidden until View > Mixer Controls > Track Options is on, and it can show milliseconds or samples (a per-track switch). The tools turn on only what is needed, switch a track that shows samples to milliseconds so a sample count is never read as milliseconds, and put the mixer, the section, the unit and the keyboard focus back afterwards, reading each back (`view`, `focus`, `clean` in the reply). The value is typed into the field with keystrokes (never the macOS pasteboard).

The reply gives `delay_ms`, the value Live shows after the write, next to `requested_ms`. `ok` is true only when they agree within `tolerance_ms` (0.001 ms: Live keeps the value as a 32-bit float but its text shows two decimals), so a write Live clamped or ignored fails instead of passing. Track Delay is not applied to an individual-track export (`export_audio` with a track chosen): to hear or measure it, render the Main output.

---

## Output meters and CPU load

`get_output_meters(track_indices=None, duration_ms=500)` samples Live's `output_meter_left`, `output_meter_right` and `output_meter_level` across scheduled Remote Script ticks over `duration_ms` (1 to 5000 ms) without blocking Live's main thread. Leave `track_indices` unset (`null`) to sample every session track, every return track and the Main track, or pass a list of 1-based session track numbers to sample those tracks plus Main. It works whether the transport is stopped or playing, so live input, monitoring or plug-in noise shows up even while stopped.

Each track entry returns `peak` and `average` with Live's raw 0.0–1.0 values (`left`, `right`, `level`) alongside their dBFS equivalents (`left_db`, `right_db`, `level_db`, linearly mapped from Live's -70 dBFS to +6 dBFS meter scale; `null` when silent at 0.0). Tracks without audio output (such as empty MIDI tracks) report `has_audio_output: false` and `0.0` levels. `left` and `right` reflect live channel levels, while `level` reflects Live's combined `output_meter_level` (which holds recent peaks briefly after playback stops).

`get_cpu_load()` returns Live's `average_process_usage` and `peak_process_usage` from `Application` (the same percentage scale Live's CPU meter displays; values above 100 indicate audio overload), letting you compare load before and after freezing tracks or switching plug-ins on and off.

---

## Plug-in window capture (macOS)

Several plug-ins show useful state only in their own window (a guitar plug-in's neck display, a drum library's mapping page). Live's API cannot open a plug-in window, so `capture_device_window(track_index, device_index, output_path=None, leave_open=None, while_playing=None, overwrite=False)` does it through macOS accessibility and returns the path of a PNG. `track_index` and `device_index` are 1-based, and the device must be a VST, VST3 or AU plug-in.

- It selects the device's track, presses the device's window button, finds the new window in the window list and captures that one window by its window id (`screencapture -l <id>`): never the screen, never a region. The file is checked to be a real PNG of a plausible size before it is returned, and the reply gives the window's title and size.
- The window is never chosen because it is frontmost or by its position. It must belong to Live and be tied to the device: it is the one new window that appeared when the device's button was pressed, or an already-open window whose title names the device and its track. When look-alike titles make that ambiguous (the same plug-in on two tracks), the device's own button closes and reopens its window to see which one goes away. Anything that cannot be told apart fails with no file written.
- Live's "Auto-Hide Plug-In Windows" setting hides the windows of tracks that are not selected; they stay in the window list and are captured as well. A plug-in window's title is `<device name>/<track name>`.
- `leave_open=true` leaves the window open, `false` closes it, and by default it is put back as it was found. The track selection and the frontmost application are put back and read back too. Every input goes to Live as an accessibility action (no mouse click, no key); the reply lists them with the pointer position before and after.
- `output_path` must end in `.png`; an existing file is never overwritten unless `overwrite=true`. Without it the PNG goes to a new temporary folder.
- `while_playing=[start_beat, end_beat, fps]` captures `name-0001.png`, `name-0002.png`, ... while Live plays. It needs the transport stopped and not recording, plays from `start_beat`, stops at `end_beat`, puts the playhead back and reads the transport back stopped; on any failure it still stops playback. Limits: 10 frames per second, 60 frames and 30 seconds of playback. The reply gives the time each frame was actually taken, which is later than asked when the capture is slower than the rate. It never arms a track or records.
- Like the other UI tools it runs the [UI state and safety](#ui-state-and-safety-macos) check first and refuses before touching Live when the UI is unsafe.

It needs the same Accessibility and Automation permissions as the export tools, plus **Screen Recording** for the app that runs the MCP server (System Settings > Privacy & Security > Screen & System Audio Recording), or macOS captures other apps' windows without their content. Only plug-ins that Live has enabled can be loaded: Audio Units appear only when "Use Audio Units" is on in Live's Plug-Ins preferences.

---

## Exporting Audio and Video (macOS)

Live's Remote Script API has no way to start an export, so `export_audio` and `export_video` work through Live's UI instead. They bring Live to the front, open **File > Export Audio/Video**, set the dialog (the rendered track, then Render Start and Render Length typed into their fields and read back), fill in the macOS Save panel, wait for the render to finish, and then check the files before they report success.

Requirements:

- macOS, with Ableton Live running and an audio device selected. Live must not have another dialog open. The tools read Live's current output device from its `Log.txt`. If Live reports `No Device` (an unplugged interface, for example), they stop before touching anything. If the log can't be read, `warnings` says the device wasn't checked. The tools find the Export dialog's controls by the accessibility names Live 12 gives them, so an older Live may not work.
- The app that runs the MCP server (Claude Desktop, your terminal, Cursor) needs **Accessibility** permission (System Settings > Privacy & Security > Accessibility). It also needs permission to control **System Events** (Automation). macOS asks for this the first time.
- Leave the mouse and keyboard alone until the tool returns. Live is in front during the export, and the call blocks until the render finishes, which can take minutes.

What gets set:

| Parameter | Values | Default |
| --- | --- | --- |
| `output_path` | Absolute file path. The folder must exist, and the extension is optional. | required |
| `format` | `wav`, `aiff`, `flac`, `mp3` (CBR 320) | `wav` |
| `sample_rate` | 22050, 32000, 44100, 48000, 88200, 96000, 176400, 192000 | 44100 |
| `bit_depth` | 16, 24, 32 (PCM only) | 24 |
| `render_range` | What to render when no start or length is given: `arrangement` (bar 1 to the end of the last clip), `loop` (the loop brace, read and never moved), `selection` (whatever Live pre-fills) | `arrangement` |
| `start_bar` / `start_beat` | Where to start: a 1-based bar, or a beat (0 = the start of the song). `start_bar` wins. With a start or a length given, `render_range` is ignored and the reply says `render_range: "custom"`. A start left out is 0. | none |
| `length_bars` / `length_beats` | How long to render, in bars or beats. `length_bars` wins. A length left out runs to the end of the Arrangement. | none |
| `rendered_track` | `Main` (Live's own mix), `all` (All Individual Tracks, one file per track) or the name of one track | `Main` |
| `normalize` | true / false | false |
| `overwrite` | Replace an existing file | false |
| `render_timeout` | Seconds to wait for the render to finish | 900 (`export_video`: 1800) |

The range is worked out from the Set (the transport and the clips) and typed into the dialog's Render Start and Render Length fields, which are read back before Export is pressed; a field that doesn't take its value fails the export before anything renders. Nothing selects the loop or the Arrangement, so no time selection is made and the loop brace never moves. The dialog counts in sixteenth notes, so a start or length you give has to be a whole number of sixteenths (a multiple of 0.25 beats) and is refused, not rounded, when it isn't. A range the tool reads from the Set (the end of the last clip, the loop brace) is widened to that grid, and `range_rounded` says so. Bars follow the Set's time signature. `dialog_range` in the reply shows what Live showed when Export was pressed.

`rendered_track` is chosen by name from the dialog's list and read back. With a track name, Live writes the file as `<name> <track>.wav`. A track name has to match exactly one track; two tracks with one name are refused, and "Main", "Master" and "All Individual Tracks" always mean Live's own entries. With `all`, `output_path` gives the name the files start with and Live writes one file per track beside it (`<name> <track>.wav`, return tracks included) and the Main mix as `<name>.wav`; `output_files` and `files` list them all. Live also writes a `.asd` analysis file beside each while Create Analysis File is on in the dialog. The tool checks the file count (one per track plus the Main mix) unless the Set has a group track. Live keeps the dialog settings these tools choose for your next manual export. Options the tools don't expose (dither, Render as Loop, Convert to Mono, Create Analysis File, video encoder) are left as they are.

Live renders what is playing, so `arrangement`, `loop` and a named range refuse to run while Session clips override the Arrangement (the Back to Arrangement button is lit). Click it first, or use `selection` to render what you hear.

The reply is JSON. `ok` is true only when every output file exists and has stopped growing, and `afinfo` doesn't report a different sample rate, bit depth or length than the request. If `afinfo` can't be run or leaves one of those values out, `ok` stays true and `warnings` says what wasn't checked. A failure comes back as `ok: false` with the reason in `error`. That covers a dialog that never opened, a control that wouldn't change, an unwritable folder, an existing file, a render timeout, or an error message Live showed (quoted verbatim in `dialog_text`). The reply also lists every UI step it took.

The tools return only after the render progress window has closed and every output file has stopped growing, so a reply with `ok: true` means the files are complete. If the export fails once the Export dialog has been asked for (the Save panel timing out, say), the tools cancel the Save panel and the Export dialog, then wait until Live shows no window the export opened. Nothing in the Set is changed or restored while an export window or a render is still up. When Live can't be shown to be clear, `export_pending` is true and `error` says what to check in Live. Until Live is shown clear of that export, the next export call stops before clicking anything and says so.

`files` has one row per rendered file with its `path`, `duration_seconds`, `sample_rate`, `bit_depth`, `channels`, `size_bytes` and `length_verified`. The file's length is checked against the range that was typed: `rendered_seconds` is the length `afinfo` reports for the first file, `expected_seconds` is the typed range's length in beats at the Set's current tempo, and `length_verified` is true when every file agrees with it to within half a second. If they don't, the file stays where it was written and the reply is `ok: false`. That check assumes one tempo, so a Set whose tempo changes inside the range fails it even when the file is right. `selection` has no expected length and is never length-verified.

`export_video` needs video clips in the Arrangement, because Live only enables Create Video when there are some. The video is written next to the audio file using the encoder already chosen in the dialog.

These tools can't run in CI. The unit tests stub out the UI scripting. A guarded manual check runs a real export against a scratch Set:

```bash
ABLETON_MCP_LIVE_TESTS=1 ABLETON_MCP_EXPORT_TESTS=1 \
    uv run --extra test python -m pytest -m integration tests/integration/test_live_export_live.py -s
```

---

## Copying and Moving Arrangement Clips

Live's API has no call that moves an arrangement clip or copies part of one. These two tools build both from what it does have: `Track.duplicate_clip_to_arrangement`, which accepts an arrangement clip, the clip's start and end markers, and `Track.delete_clip`.

`copy_arrangement_clip_region` copies a region of an arrangement audio clip to a new position. The region is given in seconds of the clip's audio file (`region_start_seconds`, `region_end_seconds`), where 0 is the file's first sample, not the clip's left edge. `get_arrangement_info` lists each audio clip's file and, for unwarped clips, which seconds of the file the clip currently plays. The destination is a bar (`destination_bar`, 1-based) or a beat (`destination_beat`) on the source clip's own track. The copy references the source clip's own audio file, so no file is written to the project's Samples folder. It keeps the source's name, warping, warp mode, warp markers, gain and pitch, so an unwarped source still plays at its original speed. A region of a warped clip is converted to beats through the clip's warp markers, and the copy is not looped.

`move_arrangement_clip` moves an arrangement clip, audio or MIDI, to a new bar or beat on the same track. The clip is duplicated to the new position and the copy is compared with the original (audio file, markers, warping, gain, pitch, name, color, mute, and length in beats unless the clip is unwarped audio, whose length in beats follows the tempo where it sits). Only when they match is the original deleted. A copy that doesn't match is deleted instead and the original is left as it was. A region copy that doesn't match what was asked is deleted too. Both tools refuse a destination outside Live's arrangement range before changing anything.

Both tools address the source clip by `clip_index` (1-based) or `clip_name`. A copy overwrites whatever it lands on, the way pasting in Live does: Live cuts the covered part out of the clips underneath, so a clip the copy lands inside is split in two around it. The reply lists the clips it overlapped. To keep anything else from being overwritten, every intermediate copy is made past the end of the track and removed afterwards. That covers the full-length copy a region is cut from, and the staging copy used when a clip moves onto a spot that overlaps itself.

Live applies new clip markers only when the Remote Script hands control back to it, so until then a duplicate still copies the clip as it was. Both commands therefore run in steps on Live's main thread, letting Live commit each change before the next step reads or copies the clip. A region copy or move takes a few hundred milliseconds.

A guarded check runs both tools against a scratch Set in real Live. Run it only with a throwaway Set open:

```bash
ABLETON_MCP_LIVE_TESTS=1 ABLETON_MCP_CLIP_EDIT_FILE=/path/to/take.wav \
    uv run --extra test python -m pytest -m integration tests/integration/test_arrangement_clip_edit_live.py -s
```

## Arrangement Clip Notes, Trimming and Splitting

`get_arrangement_clip_notes` lists the notes of an arrangement MIDI clip: pitch, start in clip beats (the time `add_notes_to_arrangement_clip` takes), the song beat where the note first plays, duration, velocity and mute. By default it reads the part of the clip that plays; `start` and `end` (clip beats) widen or narrow that, and a note outside what the clip plays shows as "not played". `remove_arrangement_clip_notes` removes the notes that start in a range, optionally only one `pitch`, and checks the range is empty afterwards.

Live's API has no call that splits an arrangement clip or sets its end. `split_arrangement_clip` uses the paste behaviour described above: it builds the right-hand piece past the end of the track, from a copy whose left part a second copy cuts away, then duplicates that piece to the split beat, where it cuts the original. Both pieces are compared with the original: positions, name, color, mute, looping and loop, audio settings, and for MIDI every note each piece plays. A verified backup copy waits past the end of the track until that check passes. If it fails, the pieces are removed and the backup is put back in the clip's place.

`set_arrangement_clip_end` takes the new end in song beats. Shortening is a split at the new end followed by deleting the right-hand piece, so a looped clip keeps its loop. An unlooped clip can also be lengthened, by moving its end marker, unless that would run into the next clip. Lengthening a looped clip is refused: its loop and markers don't set its length in the Arrangement, and Live's API has no call that does.

`set_arrangement_clip_bounds` sets a clip's start and/or end marker. A looped clip keeps its looping, loop start and loop end. An unlooped clip plays from start to end marker, so its length follows them. If Live changes anything else, the markers are put back and the tool reports an error.

`set_arrangement_loop` reports the loop as Live shows it after the change: Live applies loop changes after the command returns, so the reply is read on Live's next tick, and it warns when Live's loop differs from the one asked for. `start_beat=0` puts the loop at the start of the song.

`create_cue_point` and `delete_cue_point` place or remove Arrangement locators at a 1-based `bar` (with `beat` added as a 0-based beat offset inside that bar, so `bar=82, beat=2` in 4/4 targets beat `326.0`) or at an absolute 0-based `beat` when `bar=0`. Live applies writes to `current_song_time` after the current main-thread tick ends, so both commands move the playhead, wait for Live to apply the requested beat on a later tick before calling `set_or_delete_cue`, and re-read `cue_points` afterwards. `create_cue_point` returns the locator's actual bar, beat (`time`), and name, and fails if the playhead did not move, the cue did not land at the requested beat (removing any stray cue Live placed elsewhere), or the name did not stick. `delete_cue_point` refuses when no cue sits at the requested beat and verifies that only that cue was removed.

`back_to_arrangement(track_indices=None)` stops playing or triggered Session clips and returns tracks to the Arrangement (refusing out-of-range indices before changing anything). When `track_indices` is omitted, it stops Session clips on all tracks and sets Live's global `song.back_to_arranger = False`; when 1-based `track_indices` are given, it stops Session clips and sets `track.back_to_arranger = False` only on those tracks so unselected tracks keep playing in Session View (Live keeps `song.back_to_arranger` `True` while any other track, return track, or master/tempo automation remains overridden; requires Live 12+ per-track `back_to_arranger` and refuses before changing anything on older Live versions). After Live applies the change, it reads back `back_to_arranger`, `stopped_tracks`, and any remaining `overridden_tracks`; `ok` requires no overridden tracks and `back_to_arranger` to be `False` on global calls, and requires only the targeted tracks to be clear on per-track calls. Both `get_track_info` (`overridden_by_session`) and `get_arrangement_info` (`[OVERRIDDEN BY SESSION]` and the Back to Arrangement header note) report when a track's Arrangement clips are overridden by Session View.

---

## Warp Markers

Warp marker tools work on warped arrangement audio clips (1-based `track_index` and `clip_index`):

- `get_clip_warp_markers(track_index, clip_index)` returns the clip's markers as `[{beat_time, sample_time}]` sorted by `beat_time`, where `beat_time` is in clip beats and `sample_time` is in seconds of the audio file.
- `add_warp_marker(track_index, clip_index, beat_time, sample_time=None)` adds a warp marker via Live's `add_warp_marker`. Omit `sample_time` to place the marker at the clip's current beat-to-sample mapping without shifting timing.
- `move_warp_marker(track_index, clip_index, beat_time, beat_time_distance)` shifts the marker at `beat_time` by `beat_time_distance` beats via Live's `move_warp_marker`, keeping its `sample_time` pinned to the audio transient.
- `remove_warp_marker(track_index, clip_index, beat_time)` deletes the marker at `beat_time` via Live's `remove_warp_marker`.

Each mutating tool waits one Live tick, reads the markers back, verifies the change took effect, and returns JSON with `before`, `after`, and the `added`/`moved`/`removed` marker. Non-audio clips, unwarped clips, out-of-range track or clip indices, moves that would cross or reach a neighbouring marker, duplicate beat times, negative or out-of-order `sample_time` values, and missing markers are refused with a clear error before anything changes.

---

## Devices Inside Racks, and Loading by File Path

### Device paths

`get_device_parameters`, `set_device_parameter`, `get_chain_info`, `enable_device` and `disable_device` take a `device_path` that reaches a device at any rack depth. `chain_index` only goes one rack deep and then always means the chain's first device.

A path alternates devices and chains and starts with a device on the track. A bare number is a device and `cN` is a chain; every number is 1-based. `"1/c2/1/c1/1"` is device 1 on the track, its chain 2, the first device on that chain, that device's chain 1, and the first device on that chain. A list works too: `[1, ["chain", 2], 1, ["chain", 1], 1]` (a Python tuple like `("chain", 2)` is the same).

- `get_device_parameters`, `set_device_parameter`, `enable_device` and `disable_device` need a path that ends on a device.
- `get_chain_info` takes a path that ends on a rack, which lists the rack's chains, or on a chain (`"1/c2"`), which lists that chain's devices.
- `device_path` replaces `device_index`, `device_name` and `chain_index`. Giving both is an error, and so is a path that doesn't lead to a device. The error names the step that failed.

A Remote Script that predates device paths would ignore `device_path` and act on the track's first device. The tools send an out-of-range `device_index` with every path, so that older script rejects the request instead.

### Browsing categories and Places folders

`get_browser_tree(category_type="all")` lists Ableton's browser categories, Places roots (`User Library`, `Current Project`, `Packs`), and any user-added folders in Live's Places, each with a `path` of `Places/<folder name>`. `get_browser_items_at_path(path)` lists items at any depth under a browser category (such as `instruments/Synths`), a Places root (`User Library/Presets`, `Current Project`, `Packs`), or a user-added Places folder (such as `Places/My Samples` or `Places/My Samples/Drums`). The `Places/` prefix always means a user-added folder, so a folder named like a browser category (`Places/Samples`) stays reachable. A bare folder name (`My Samples`) also works when no browser category has that name; when one does, the category wins. When several Places folders share a name, the tree numbers them in Places order (`Places/Samples (1)`, `Places/Samples (2)`) and each opens at that path; the plain name then returns an error listing the numbered paths.

Any loadable item returned by `get_browser_items_at_path` that carries a `uri`—instruments, effects, plug-ins, presets (`.adv`), racks (`.adg`), Max for Live devices (`.amxd`), audio files (`.wav`, `.aif`, `.flac`, `.mp3` and Live's other loadable audio formats), MIDI files (`.mid`, `.midi`), and Live Clips (`.alc`)—loads by that `uri` with `load_instrument_or_effect(track_index, uri)`, across built-in categories, `User Library`, `Current Project`, `Packs`, and user-added `Places` folders (including numbered `Places/<name> (k)` folders and folders sharing a name with a built-in category or `User Library` folder). Loading an audio file places a Session audio clip on an audio track, or loads a Simpler instrument on a MIDI track. Audio files on audio tracks, MIDI files and Live Clips load with the highlighted or first empty Session clip slot on the track selected, never over an existing clip, and the reply says what was created (clip or device, track, and 1-based slot or device position). MIDI files requested on audio tracks are refused before selection or loading; choose a MIDI track. Tracks with no empty clip slot are refused before anything changes, and so are group and non-MIDI non-audio tracks for audio files. Live may put a MIDI file or Live Clip in another empty slot on that track, in its Arrangement, or on a new track rather than the `track_index` passed; the reply then names the track that got the clip (1-based index and name), the clip, and where it sits (Session slot or Arrangement bar). When no clip appears, the tool returns an error saying nothing was loaded. `load_device_from_path` remains for loading a `.adv`, `.adg` or `.amxd` file directly by a folder-name path without browsing for a URI first, or when a browser item reports no `uri` (`uri: null`); note that `load_device_from_path` checks `User Library` folders first and uses the first matching `Places` folder name rather than `Places/<label>`. Tracks inside another `.als` Live Set are listed and imported with `list_set_tracks` and `load_set_track`.

### Loading a device, preset or rack by path

`load_device_from_path(track_index, path)` loads a file by walking Live's browser by name, so it reaches files that have no usable browser URI: a Max for Live device (`.amxd`), a device preset (`.adv`) or a rack (`.adg`) saved in the User Library. The path is relative to the User Library, for example `Presets/MIDI Effects/Max MIDI Effect/My Device.amxd`. Start the path with `Current Project`, `Packs` or the name of a folder added to Live's Places to look there instead. Names match without regard to case, and the extension may be left off when only one file has that name. The reply names the device that appeared on the track and its 1-based index. The command fails without loading anything when a path part isn't found (the error lists what that folder holds), when the path names a folder, or when the load adds no device.

### Listing and importing tracks from another Live Set

`list_set_tracks(als_path)` lists the tracks inside another `.als` Live Set (under `Places/<folder>`, `Current Project`, `User Library` or `Packs`), and `load_set_track(als_path, track_name, position=None)` imports one track—with its devices and its Session and Arrangement clips at their original bars—into the open Set. `als_path` must name the `.als` file with its extension, and `track_name` must match a name `list_set_tracks` returned exactly. `position` is an optional 1-based track number where the imported track is inserted (`None` appends after the last track).

Both tools query the Remote Script first: if Live's Python API exposes track children on the `.als` `BrowserItem`, listing and loading stay entirely inside the Remote Script. On Live 12.4, `BrowserItem.children` and `iter_children` are empty for `.als` files and `browser.load_item` on the `.als` node itself would open the whole Set, so on macOS the tools fall back to Live's Browser UI through accessibility (after the [UI state and safety](#ui-state-and-safety-macos) check, refusing when a browser search or filter is active): they expand the `.als` in the Browser, read its track rows (excluding Live's trailing `Grooves` pool entry), copy the requested track row, paste it onto a uniquely named temporary sentinel track inserted at `position`, remove the sentinel, collapse what they expanded, restore Browser visibility and focus, and read back the imported track's devices and clip positions through the Remote Script.

---

## Components Overview

This project includes several specialized components:

### **Core MCP Server**
- Standard TCP communication for reliable AI control
- Extensive Ableton Live API integration
- Compatible with Claude Desktop, Cursor, and Gemini CLI.

### **Hybrid TCP/UDP Server** 
- High-performance real-time parameter control
- Ultra-low latency for live performance
- Perfect for controllers and interactive tools

### **ElevenLabs Integration**
- Professional text-to-speech generation
- Custom voice creation and cloning
- Direct import into Ableton sessions
- Real-time SFX generation

### **Experimental Tools & Examples**
- **XY Mouse Controller**: Example demonstrating how to build custom Ableton controllers
- **Extensible Framework**: Foundation for creating your own control interfaces
- **Proof of Concept**: Shows the power and flexibility of the MCP approach

---

## Documentation

- **[Installation Guide](INSTALLATION.md)** - Detailed setup instructions
- **[User Guide](README.md)** - What, which, and how  

### Running the tests

The unit tests stub out Ableton Live and include a session-wide guard that blocks real `osascript`, JXA, and `screencapture` calls, so they run safely without Live:

```bash
uv run --extra test python -m pytest -q --cov
```

`--cov` measures `MCP_Server` and `AbletonMCP_Remote_Script` and fails the run if total coverage drops below the `fail_under` value (95%) in `pyproject.toml`. Tests marked `integration` (`tests/integration/`) need a running Live instance and are skipped by default (`addopts = "-m 'not integration'"`).

### Linting

`ruff` lints and formats the MCP server package. The rules, and the files they cover, are set under `[tool.ruff]` in `pyproject.toml`:

```bash
uv run --extra dev ruff check
uv run --extra dev ruff format --check
```

---

## Community & Support

- **GitHub Issues (this fork):** [l50/ableton-mcp-extended issues](https://github.com/l50/ableton-mcp-extended/issues)
- **Upstream project:** [uisato/ableton-mcp-extended](https://github.com/uisato/ableton-mcp-extended)

### **Share Your Creations (Upstream Author)**
Tag the upstream author with your AI-generated experiments:

[YouTube](https://www.youtube.com/@uisato_) |
[Instagram](https://www.instagram.com/uisato_) |
[Patreon](https://www.patreon.com/c/uisato) |
[Website](https://www.uisato.art/) 

---

## What's Next

- ~**VST Plugin Support** - Discover, load, and control third-party plugins~ → Done!
- ~**Arrangement View** - Timeline control, clip editing, time edits, warp markers, take lanes, and track automation~ → Done!
- **Hardware Integration** - Bridge MIDI controllers through AI
- **Advanced AI** - Smarter and better music understanding and generation

---

## License & Credits

This project is licensed under the MIT License - see [LICENSE](LICENSE) for details.

**Forked from:** [uisato/ableton-mcp-extended](https://github.com/uisato/ableton-mcp-extended)

**Built with:**
- [Model Context Protocol](https://github.com/modelcontextprotocol) - AI integration framework
- [ElevenLabs API](https://elevenlabs.io) - Professional voice generation
- [Ableton Live](https://www.ableton.com) - Digital audio workstation

**Inspired by:** The original [ableton-mcp](https://github.com/ahujasid/ableton-mcp) project

---

<div align="center">

**Made with ❤️ for the music production community**

*If this project helps your creativity, consider giving it a ⭐ star!*

</div> 
