# AbletonMCP/init.py
from __future__ import absolute_import, print_function, unicode_literals

from _Framework.ControlSurface import ControlSurface
import socket
import hashlib
import json
import math
import os
import threading
import time
import traceback

# Change queue import for Python 2
try:
    import Queue as queue  # Python 2
except ImportError:
    import queue  # Python 3

# Constants for socket communication
DEFAULT_PORT = 9877
HOST = "localhost"

# Commands that modify Live's state and so run on Live's main thread. Must
# match the MCP server's MODIFYING_COMMANDS; tests/unit/test_command_consistency.py
# enforces this.
MAIN_THREAD_COMMANDS = (
    "create_midi_track", "set_track_name",
    "create_clip", "add_notes_to_clip", "set_clip_name",
    "set_tempo", "fire_clip", "stop_clip",
    "start_playback", "stop_playback", "load_browser_item",
    "load_device_from_path",
    "set_song_time", "set_arrangement_loop", "jump_to_cue",
    "create_cue_point", "delete_cue_point",
    "create_arrangement_clip", "create_arrangement_audio_clip",
    "duplicate_to_arrangement", "delete_arrangement_clip",
    "set_arrangement_clip_property",
    "copy_arrangement_audio_region", "move_arrangement_clip",
    "set_view", "control_arrangement_view",
    "manage_clip_automation",
    "add_notes_to_arrangement_clip",
    "remove_arrangement_clip_notes", "set_arrangement_clip_bounds",
    "set_arrangement_clip_end", "split_arrangement_clip",
    "add_warp_marker", "move_warp_marker", "remove_warp_marker",
    "set_device_parameter", "set_device_enabled",
    "delete_device", "navigate_preset",
    "delete_track", "select_track", "duplicate_track",
    "set_track_volume", "set_track_panning",
    "set_track_mute", "set_track_solo", "set_track_arm",
    "set_track_input", "set_track_monitoring", "set_tracks_state",
    "sample_automation",
    "insert_take_lane", "create_take_lane_audio_clip", "set_take_lane_clip_bounds",
    "set_take_lane_name", "comp_take_lane_region",
    "load_set_track",
    "back_to_arrangement",
)

# Commands that only read Live's state and run on the socket thread. Together
# with MAIN_THREAD_COMMANDS they are every command this script handles, which
# get_capabilities reports so the MCP server can tell which of its tools this
# copy of the script supports. tests/unit/test_remote_script_capabilities.py
# checks that the two lists name exactly the commands _process_command handles.
READ_COMMANDS = (
    "get_capabilities",
    "get_session_info", "get_track_info", "get_track_routing_options",
    "get_recording_status", "get_selected_track", "get_take_lanes",
    "get_detail_clip_identity", "list_tracks",
    "get_cpu_load", "get_output_meters", "get_track_volume",
    "get_browser_item", "get_browser_categories", "get_browser_items",
    "get_browser_tree", "get_browser_items_at_path", "get_set_tracks",
    "get_arrangement_info", "get_cue_points", "get_automation_parameter",
    "get_arrangement_clip_notes", "get_clip_warp_markers",
    "get_device_parameters", "get_chain_info", "get_drum_pad_info",
)

# Audio clip settings a copy or move must carry over from its source.
AUDIO_CLIP_PROPERTIES = ("file_path", "warping", "warp_mode", "gain",
                         "pitch_coarse", "pitch_fine")
# Beats or seconds: below this, two clip times count as equal.
CLIP_TIME_TOLERANCE = 1e-3
# Beat tolerance for matching an existing warp marker and verifying read-back.
WARP_MARKER_TOLERANCE = 1e-4
# Sample-time tolerance (seconds) when verifying warp marker sample_time read-back.
WARP_SAMPLE_TIME_TOLERANCE = 1e-3
# Minimum beat separation from a neighbouring marker when moving a warp marker.
WARP_MARKER_MIN_GAP = 1e-6
# Room left between the last clip on a track and a temporary staged copy.
STAGING_GAP_BEATS = 16.0
# Live's arrangement range, in beats (Track.create_midi_clip's documented limit).
MAX_ARRANGEMENT_TIME = 1576800.0
# get_arrangement_info with include_contents ends a reply after the track that
# brings it to this many clips, notes and take lanes.
ARRANGEMENT_CONTENTS_PAGE = 4000
# Live's fastest tempo; it bounds how many beats an unwarped region can span.
MAX_TEMPO_BPM = 999.0
# Automation reads: beats per sample_automation call (each costs a main-thread
# tick or more, and a main-thread command must answer within 10 s) and values
# per get_automation_parameter call.
AUTOMATION_MAX_SAMPLES = 32
AUTOMATION_MAX_FORMAT_VALUES = 512
# Output meter sampling window bounds and safety sample cap.
METER_MIN_DURATION_MS = 1
METER_MAX_DURATION_MS = 5000
METER_MAX_SAMPLES = 1000
# Cue point matching tolerance (beats), playhead/verification tolerance, and
# maximum main-thread ticks to wait for Live to apply current_song_time.
CUE_TIME_TOLERANCE = 0.01
CUE_PLAYHEAD_TOLERANCE = 1e-3
CUE_SETTLE_MAX_TICKS = 15
# Normalized parameter delta below this counts as unchanged (float32 jitter).
MIXER_CHANGE_TOLERANCE = 1e-5

def create_instance(c_instance):
    """Create and return the AbletonMCP script instance"""
    return AbletonMCP(c_instance)

class AbletonMCP(ControlSurface):
    """AbletonMCP Remote Script for Ableton Live"""
    
    def __init__(self, c_instance):
        """Initialize the control surface"""
        ControlSurface.__init__(self, c_instance)
        self.log_message("AbletonMCP Remote Script initializing...")
        
        # Socket server for communication
        self.server = None
        self.client_threads = []
        self.server_thread = None
        self.running = False
        
        # Cache the song reference for easier access
        self._song = self.song()
        
        # Start the socket server
        self.start_server()
        
        self.log_message("AbletonMCP initialized")
        
        # Show a message in Ableton
        self.show_message("AbletonMCP: Listening for commands on port " + str(DEFAULT_PORT))
    
    def disconnect(self):
        """Called when Ableton closes or the control surface is removed"""
        self.log_message("AbletonMCP disconnecting...")
        self.running = False
        
        # Stop the server
        if self.server:
            try:
                self.server.close()
            except:
                pass
        
        # Wait for the server thread to exit
        if self.server_thread and self.server_thread.is_alive():
            self.server_thread.join(1.0)
            
        # Clean up any client threads
        for client_thread in self.client_threads[:]:
            if client_thread.is_alive():
                # We don't join them as they might be stuck
                self.log_message("Client thread still alive during disconnect")
        
        ControlSurface.disconnect(self)
        self.log_message("AbletonMCP disconnected")
    
    def start_server(self):
        """Start the socket server in a separate thread"""
        try:
            self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self.server.bind((HOST, DEFAULT_PORT))
            self.server.listen(5)  # Allow up to 5 pending connections
            
            self.running = True
            self.server_thread = threading.Thread(target=self._server_thread)
            self.server_thread.daemon = True
            self.server_thread.start()
            
            self.log_message("Server started on port " + str(DEFAULT_PORT))
        except Exception as e:
            self.log_message("Error starting server: " + str(e))
            self.show_message("AbletonMCP: Error starting server - " + str(e))
    
    def _server_thread(self):
        """Server thread implementation - handles client connections"""
        try:
            self.log_message("Server thread started")
            # Set a timeout to allow regular checking of running flag
            self.server.settimeout(1.0)
            
            while self.running:
                try:
                    # Accept connections with timeout
                    client, address = self.server.accept()
                    self.log_message("Connection accepted from " + str(address))
                    self.show_message("AbletonMCP: Client connected")
                    
                    # Handle client in a separate thread
                    client_thread = threading.Thread(
                        target=self._handle_client,
                        args=(client,)
                    )
                    client_thread.daemon = True
                    client_thread.start()
                    
                    # Keep track of client threads
                    self.client_threads.append(client_thread)
                    
                    # Clean up finished client threads
                    self.client_threads = [t for t in self.client_threads if t.is_alive()]
                    
                except socket.timeout:
                    # No connection yet, just continue
                    continue
                except Exception as e:
                    if self.running:  # Only log if still running
                        self.log_message("Server accept error: " + str(e))
                    time.sleep(0.5)
            
            self.log_message("Server thread stopped")
        except Exception as e:
            self.log_message("Server thread error: " + str(e))
    
    def _handle_client(self, client):
        """Handle communication with a connected client"""
        self.log_message("Client handler started")
        client.settimeout(None)  # No timeout for client socket
        buffer = ''  # Changed from b'' to '' for Python 2
        
        try:
            while self.running:
                try:
                    # Receive data
                    data = client.recv(8192)
                    
                    if not data:
                        # Client disconnected
                        self.log_message("Client disconnected")
                        break
                    
                    # Accumulate data in buffer with explicit encoding/decoding
                    try:
                        # Python 3: data is bytes, decode to string
                        buffer += data.decode('utf-8')
                    except AttributeError:
                        # Python 2: data is already string
                        buffer += data
                    
                    try:
                        # Try to parse command from buffer
                        command = json.loads(buffer)  # Removed decode('utf-8')
                        buffer = ''  # Clear buffer after successful parse
                        
                        self.log_message("Received command: " + str(command.get("type", "unknown")))
                        
                        # Process the command and get response
                        response = self._process_command(command)
                        
                        # Send the response with explicit encoding
                        try:
                            # Python 3: encode string to bytes
                            client.sendall(json.dumps(response).encode('utf-8'))
                        except AttributeError:
                            # Python 2: string is already bytes
                            client.sendall(json.dumps(response))
                    except ValueError:
                        # Incomplete data, wait for more
                        continue
                        
                except Exception as e:
                    self.log_message("Error handling client data: " + str(e))
                    self.log_message(traceback.format_exc())
                    
                    # Send error response if possible
                    error_response = {
                        "status": "error",
                        "message": str(e)
                    }
                    try:
                        # Python 3: encode string to bytes
                        client.sendall(json.dumps(error_response).encode('utf-8'))
                    except AttributeError:
                        # Python 2: string is already bytes
                        client.sendall(json.dumps(error_response))
                    except:
                        # If we can't send the error, the connection is probably dead
                        break
                    
                    # For serious errors, break the loop
                    if not isinstance(e, ValueError):
                        break
        except Exception as e:
            self.log_message("Error in client handler: " + str(e))
        finally:
            try:
                client.close()
            except:
                pass
            self.log_message("Client handler stopped")
    
    def _process_command(self, command):
        """Process a command from the client and return a response"""
        command_type = command.get("type", "")
        params = command.get("params", {})
        
        # Initialize response
        response = {
            "status": "success",
            "result": {}
        }
        
        try:
            # Route the command to the appropriate handler
            if command_type == "get_capabilities":
                response["result"] = self._get_capabilities()
            elif command_type == "get_session_info":
                response["result"] = self._get_session_info()
            elif command_type == "get_track_info":
                track_index = params.get("track_index", 0)
                include_clip_slots = params.get("include_clip_slots", True)
                response["result"] = self._get_track_info(
                    track_index, include_clip_slots)
            elif command_type == "get_track_routing_options":
                response["result"] = self._get_track_routing_options(params)
            elif command_type == "get_recording_status":
                response["result"] = self._get_recording_status()
            elif command_type == "get_selected_track":
                response["result"] = self._get_selected_track()
            elif command_type == "get_take_lanes":
                response["result"] = self._list_take_lanes(params)
            elif command_type == "get_detail_clip_identity":
                response["result"] = self._detail_clip_identity()
            elif command_type == "list_tracks":
                response["result"] = self._list_tracks(
                    params.get("include_returns", True),
                    params.get("include_master", True))
            elif command_type == "get_cpu_load":
                response["result"] = self._get_cpu_load()
            elif command_type == "get_output_meters":
                track_indices, duration_ms = self._validate_output_meters_params(params)
                response_queue = queue.Queue()

                def start_meter_sampling():
                    self._run_steps(
                        self._get_output_meters_steps(track_indices, duration_ms),
                        response_queue,
                    )

                try:
                    self.schedule_message(0, start_meter_sampling)
                except AssertionError:
                    start_meter_sampling()

                wait_timeout = max(10.0, (duration_ms / 1000.0) + 5.0)
                try:
                    task_response = response_queue.get(timeout=wait_timeout)
                    if task_response.get("status") == "error":
                        response["status"] = "error"
                        response["message"] = task_response.get("message", "Unknown error")
                    else:
                        response["result"] = task_response.get("result", {})
                except queue.Empty:
                    response["status"] = "error"
                    response["message"] = "Timeout waiting for meter sampling to complete"
            # Commands that modify Live's state should be scheduled on the main thread
            elif command_type in MAIN_THREAD_COMMANDS:
                # Use a thread-safe approach with a response queue
                response_queue = queue.Queue()
                
                # Define a function to execute on the main thread
                def main_thread_task():
                    try:
                        result = None
                        if command_type == "create_midi_track":
                            index = params.get("index", -1)
                            result = self._create_midi_track(index)
                        elif command_type == "set_track_name":
                            track_index = params.get("track_index", 0)
                            name = params.get("name", "")
                            result = self._set_track_name(track_index, name)
                        elif command_type == "create_clip":
                            track_index = params.get("track_index", 0)
                            clip_index = params.get("clip_index", 0)
                            length = params.get("length", 4.0)
                            result = self._create_clip(track_index, clip_index, length)
                        elif command_type == "add_notes_to_clip":
                            track_index = params.get("track_index", 0)
                            clip_index = params.get("clip_index", 0)
                            notes = params.get("notes", [])
                            result = self._add_notes_to_clip(track_index, clip_index, notes)
                        elif command_type == "set_clip_name":
                            track_index = params.get("track_index", 0)
                            clip_index = params.get("clip_index", 0)
                            name = params.get("name", "")
                            result = self._set_clip_name(track_index, clip_index, name)
                        elif command_type == "set_tempo":
                            tempo = params.get("tempo", 120.0)
                            result = self._set_tempo(tempo)
                        elif command_type == "fire_clip":
                            track_index = params.get("track_index", 0)
                            clip_index = params.get("clip_index", 0)
                            result = self._fire_clip(track_index, clip_index)
                        elif command_type == "stop_clip":
                            track_index = params.get("track_index", 0)
                            clip_index = params.get("clip_index", 0)
                            result = self._stop_clip(track_index, clip_index)
                        elif command_type == "start_playback":
                            result = self._start_playback()
                        elif command_type == "stop_playback":
                            result = self._stop_playback()
                        elif command_type == "load_browser_item":
                            track_index = params.get("track_index", 0)
                            item_uri = params.get("item_uri", "")
                            result = self._load_browser_item(track_index, item_uri)
                        elif command_type == "load_device_from_path":
                            track_index = params.get("track_index", 0)
                            path = params.get("path", "")
                            result = self._load_device_from_path(track_index, path)
                        elif command_type == "load_set_track":
                            result = self._load_set_track(params)
                        elif command_type == "set_song_time":
                            time_val = params.get("time", 0.0)
                            result = self._set_song_time(time_val)
                        elif command_type == "set_arrangement_loop":
                            enabled = params.get("enabled", True)
                            start = params.get("start", None)
                            length = params.get("length", None)
                            self._run_steps(
                                self._set_arrangement_loop_steps(enabled, start, length),
                                response_queue)
                            return
                        elif command_type == "back_to_arrangement":
                            self._run_steps(
                                self._back_to_arrangement_steps(params),
                                response_queue)
                            return
                        elif command_type == "jump_to_cue":
                            direction = params.get("direction", None)
                            name = params.get("name", None)
                            result = self._jump_to_cue(direction, name)
                        elif command_type == "create_cue_point":
                            time_val = params.get("time", 0.0)
                            name = params.get("name", "")
                            self._run_steps(
                                self._create_cue_point(time_val, name),
                                response_queue)
                            return
                        elif command_type == "delete_cue_point":
                            time_val = params.get("time", 0.0)
                            self._run_steps(
                                self._delete_cue_point(time_val),
                                response_queue)
                            return
                        elif command_type == "create_arrangement_clip":
                            ti = params.get("track_index", 0)
                            pos = params.get("position", 0.0)
                            length = params.get("length", 4.0)
                            clip_name = params.get("name", "")
                            result = self._create_arrangement_clip(ti, pos, length, clip_name)
                        elif command_type == "create_arrangement_audio_clip":
                            ti = params.get("track_index", 0)
                            pos = params.get("position", 0.0)
                            fp = params.get("file_path", "")
                            result = self._create_arrangement_audio_clip(ti, pos, fp)
                        elif command_type == "duplicate_to_arrangement":
                            ti = params.get("track_index", 0)
                            ci = params.get("clip_index", 0)
                            dt = params.get("destination_time", 0.0)
                            result = self._duplicate_to_arrangement(ti, ci, dt)
                        elif command_type == "delete_arrangement_clip":
                            ti = params.get("track_index", 0)
                            ci = params.get("clip_index", None)
                            cn = params.get("clip_name", None)
                            result = self._delete_arrangement_clip(ti, ci, cn)
                        elif command_type == "set_arrangement_clip_property":
                            ti = params.get("track_index", 0)
                            ci = params.get("clip_index", None)
                            cn = params.get("clip_name", None)
                            prop = params.get("property", "")
                            val = params.get("value", None)
                            result = self._set_arrangement_clip_property(ti, ci, prop, val, cn)
                        elif command_type == "copy_arrangement_audio_region":
                            self._run_steps(self._copy_arrangement_audio_region(params),
                                            response_queue)
                            return
                        elif command_type == "move_arrangement_clip":
                            self._run_steps(self._move_arrangement_clip(params),
                                            response_queue)
                            return
                        elif command_type == "set_view":
                            vn = params.get("view_name", "Arranger")
                            result = self._set_view(vn)
                        elif command_type == "control_arrangement_view":
                            action = params.get("action", "")
                            ti = params.get("track_index", 0)
                            result = self._control_arrangement_view(action, ti)
                        elif command_type == "manage_clip_automation":
                            ti = params.get("track_index", 0)
                            ci = params.get("clip_index", None)
                            cn = params.get("clip_name", None)
                            action = params.get("action", "create")
                            pn = params.get("parameter_name", "")
                            result = self._manage_clip_automation(ti, ci, action, pn, cn)
                        elif command_type == "add_notes_to_arrangement_clip":
                            ti = params.get("track_index", 0)
                            ci = params.get("clip_index", 0)
                            notes = params.get("notes", [])
                            result = self._add_notes_to_arrangement_clip(ti, ci, notes)
                        elif command_type == "remove_arrangement_clip_notes":
                            self._run_steps(self._remove_arrangement_clip_notes(params),
                                            response_queue)
                            return
                        elif command_type == "set_arrangement_clip_bounds":
                            self._run_steps(self._set_arrangement_clip_bounds(params),
                                            response_queue)
                            return
                        elif command_type == "set_arrangement_clip_end":
                            self._run_steps(self._set_arrangement_clip_end(params),
                                            response_queue)
                            return
                        elif command_type == "split_arrangement_clip":
                            self._run_steps(self._split_arrangement_clip(params),
                                            response_queue)
                            return
                        elif command_type == "add_warp_marker":
                            self._run_steps(self._add_warp_marker(params),
                                            response_queue)
                            return
                        elif command_type == "move_warp_marker":
                            self._run_steps(self._move_warp_marker(params),
                                            response_queue)
                            return
                        elif command_type == "remove_warp_marker":
                            self._run_steps(self._remove_warp_marker(params),
                                            response_queue)
                            return
                        # Device modifying commands
                        elif command_type == "sample_automation":
                            self._run_steps(self._sample_automation(params),
                                            response_queue)
                            return
                        elif command_type == "insert_take_lane":
                            result = self._insert_take_lane(params)
                        elif command_type == "create_take_lane_audio_clip":
                            self._run_steps(self._create_take_lane_audio_clip(params),
                                            response_queue)
                            return
                        elif command_type == "set_take_lane_clip_bounds":
                            self._run_steps(self._set_take_lane_clip_bounds(params),
                                            response_queue)
                            return
                        elif command_type == "set_take_lane_name":
                            result = self._set_take_lane_name(params)
                        elif command_type == "comp_take_lane_region":
                            self._run_steps(self._comp_take_lane_region(params),
                                            response_queue)
                            return
                        elif command_type == "set_device_parameter":
                            ti = params.get("track_index", 0)
                            di = params.get("device_index", 0)
                            ci = params.get("chain_index", None)
                            pn = params.get("parameter_name", None)
                            pi = params.get("parameter_index", None)
                            val = params.get("value", 0.0)
                            dp = params.get("device_path", None)
                            if dp is not None:
                                result = self._set_device_parameter_at_path(ti, dp, pn, pi, val)
                            else:
                                result = self._set_device_parameter(ti, di, ci, pn, pi, val)
                        elif command_type == "set_device_enabled":
                            ti = params.get("track_index", 0)
                            di = params.get("device_index", 0)
                            ci = params.get("chain_index", None)
                            enabled = params.get("enabled", True)
                            dp = params.get("device_path", None)
                            if dp is not None:
                                result = self._set_device_enabled_at_path(ti, dp, enabled)
                            else:
                                result = self._set_device_enabled(ti, di, ci, enabled)
                        elif command_type == "delete_device":
                            ti = params.get("track_index", 0)
                            di = params.get("device_index", 0)
                            result = self._delete_device(ti, di)
                        elif command_type == "delete_track":
                            ti = params.get("track_index", 0)
                            result = self._delete_track(ti)
                        elif command_type == "duplicate_track":
                            result = self._duplicate_track(params)
                        elif command_type == "select_track":
                            ti = params.get("track_index")
                            result = self._select_track(ti)
                        elif command_type == "set_track_volume":
                            ti = params.get("track_index", 0)
                            volume = params.get("volume", 0.85)
                            allow_linked = bool(params.get("allow_linked", False))
                            result = self._set_track_volume(
                                ti, volume, allow_linked)
                        elif command_type == "set_track_panning":
                            ti = params.get("track_index", 0)
                            panning = params.get("panning", 0.0)
                            allow_linked = bool(params.get("allow_linked", False))
                            result = self._set_track_panning(
                                ti, panning, allow_linked)
                        elif command_type == "set_track_mute":
                            result = self._set_track_mute(params)
                        elif command_type == "set_track_solo":
                            result = self._set_track_solo(params)
                        elif command_type == "set_track_arm":
                            result = self._set_track_arm(params)
                        elif command_type == "set_track_input":
                            result = self._set_track_input(params)
                        elif command_type == "set_track_monitoring":
                            result = self._set_track_monitoring(params)
                        elif command_type == "set_tracks_state":
                            result = self._set_tracks_state(params)
                        elif command_type == "navigate_preset":
                            ti = params.get("track_index", 0)
                            di = params.get("device_index", 0)
                            ci = params.get("chain_index", None)
                            direction = params.get("direction", "current")
                            result = self._navigate_preset(ti, di, ci, direction)

                        # Put the result in the queue
                        response_queue.put({"status": "success", "result": result})
                    except Exception as e:
                        self.log_message("Error in main thread task: " + str(e))
                        self.log_message(traceback.format_exc())
                        response_queue.put({"status": "error", "message": str(e)})
                
                # Schedule the task to run on the main thread
                try:
                    self.schedule_message(0, main_thread_task)
                except AssertionError:
                    # If we're already on the main thread, execute directly
                    main_thread_task()
                
                # Wait for the response with a timeout
                try:
                    task_response = response_queue.get(timeout=10.0)
                    if task_response.get("status") == "error":
                        response["status"] = "error"
                        response["message"] = task_response.get("message", "Unknown error")
                    else:
                        response["result"] = task_response.get("result", {})
                except queue.Empty:
                    response["status"] = "error"
                    response["message"] = "Timeout waiting for operation to complete"
            elif command_type == "get_track_volume":
                ti = params.get("track_index", 0)
                response["result"] = self._get_track_volume(ti)
            elif command_type == "get_browser_item":
                uri = params.get("uri", None)
                path = params.get("path", None)
                response["result"] = self._get_browser_item(uri, path)
            elif command_type == "get_browser_categories":
                category_type = params.get("category_type", "all")
                response["result"] = self._get_browser_categories(category_type)
            elif command_type == "get_browser_items":
                path = params.get("path", "")
                item_type = params.get("item_type", "all")
                response["result"] = self._get_browser_items(path, item_type)
            # Add the new browser commands
            elif command_type == "get_browser_tree":
                category_type = params.get("category_type", "all")
                response["result"] = self.get_browser_tree(category_type)
            elif command_type == "get_browser_items_at_path":
                path = params.get("path", "")
                response["result"] = self.get_browser_items_at_path(path)
            elif command_type == "get_set_tracks":
                als_path = params.get("als_path", "")
                response["result"] = self._get_set_tracks(als_path)
            elif command_type == "get_arrangement_info":
                track_index = params.get("track_index", -1)
                response["result"] = self._get_arrangement_info(
                    track_index, params.get("include_contents") is True, params.get("from_index", 0))
            elif command_type == "get_cue_points":
                response["result"] = self._get_cue_points()
            elif command_type == "get_automation_parameter":
                response["result"] = self._get_automation_parameter(params)
            elif command_type == "get_arrangement_clip_notes":
                response["result"] = self._get_arrangement_clip_notes(params)
            elif command_type == "get_clip_warp_markers":
                response["result"] = self._get_clip_warp_markers(params)
            # Device read-only commands
            elif command_type == "get_device_parameters":
                ti = params.get("track_index", 0)
                di = params.get("device_index", 0)
                ci = params.get("chain_index", None)
                show_all = params.get("show_all", False)
                dp = params.get("device_path", None)
                if dp is not None:
                    response["result"] = self._get_device_parameters_at_path(ti, dp, show_all)
                else:
                    response["result"] = self._get_device_parameters(ti, di, ci, show_all)
            elif command_type == "get_chain_info":
                ti = params.get("track_index", 0)
                di = params.get("device_index", 0)
                ci = params.get("chain_index", None)
                dp = params.get("device_path", None)
                if dp is not None:
                    response["result"] = self._get_chain_info_at_path(ti, dp)
                else:
                    response["result"] = self._get_chain_info(ti, di, ci)
            elif command_type == "get_drum_pad_info":
                ti = params.get("track_index", 0)
                di = params.get("device_index", 0)
                response["result"] = self._get_drum_pad_info(ti, di)
            else:
                response["status"] = "error"
                response["message"] = "Unknown command: " + command_type
        except Exception as e:
            self.log_message("Error processing command: " + str(e))
            self.log_message(traceback.format_exc())
            response["status"] = "error"
            response["message"] = str(e)
        
        return response
    
    # Arrangement helper methods

    def _get_arrangement_clip_info(self, clip):
        """Serialize a Clip object to ArrangementClipInfo dict."""
        try:
            info = {
                "name": clip.name,
                "start_time": clip.start_time,
                "end_time": clip.end_time,
                "length": clip.end_time - clip.start_time,
                "is_midi": clip.is_midi_clip,
                "is_audio": clip.is_audio_clip,
                "muted": clip.muted,
                "color": clip.color,
                "looping": clip.looping,
                "loop_start": clip.loop_start,
                "loop_end": clip.loop_end,
                "start_marker": self._safe_attr(clip, "start_marker"),
                "end_marker": self._safe_attr(clip, "end_marker"),
            }
            if clip.is_audio_clip:
                info["file_path"] = clip.file_path
                info["warping"] = clip.warping
            return info
        except Exception as e:
            self.log_message("Error getting arrangement clip info: " + str(e))
            return {"name": "unknown", "error": str(e)}

    def _get_transport_info(self):
        """Serialize Song transport state to TransportInfo dict."""
        try:
            return {
                "is_playing": self._song.is_playing,
                "tempo": self._song.tempo,
                "signature_numerator": self._song.signature_numerator,
                "signature_denominator": self._song.signature_denominator,
                "current_time": self._song.current_song_time,
                "song_length": self._song.song_length,
                "loop_enabled": self._song.loop,
                "loop_start": self._song.loop_start,
                "loop_length": self._song.loop_length,
                "arrangement_overdub": self._song.arrangement_overdub,
                "back_to_arranger": self._song.back_to_arranger,
            }
        except Exception as e:
            self.log_message("Error getting transport info: " + str(e))
            raise

    def _resolve_arrangement_clip(self, track_index, clip_index=None, clip_name=None):
        """Resolve an arrangement clip by index or name.

        Returns (track, clip) tuple.
        """
        if track_index < 0 or track_index >= len(self._song.tracks):
            raise IndexError("Track index {0} out of range (0-{1})".format(
                track_index, len(self._song.tracks) - 1))

        track = self._song.tracks[track_index]
        clips = track.arrangement_clips

        if clip_name:
            matches = [(i, c) for i, c in enumerate(clips) if c.name == clip_name]
            if len(matches) == 0:
                raise ValueError("No arrangement clip named '{0}' on track '{1}'".format(
                    clip_name, track.name))
            if len(matches) > 1:
                raise ValueError("Ambiguous: {0} clips named '{1}' on track '{2}'".format(
                    len(matches), clip_name, track.name))
            return track, matches[0][1]

        if clip_index is None:
            raise ValueError("Either clip_index or clip_name must be provided")

        if clip_index < 0 or clip_index >= len(clips):
            raise IndexError("Clip index {0} out of range (0-{1}) on track '{2}'".format(
                clip_index, len(clips) - 1, track.name))

        return track, clips[clip_index]

    def _check_overlap(self, track, position, length):
        """Return list of clip names that overlap with [position, position+length)."""
        overlapped = []
        end = position + length
        for clip in track.arrangement_clips:
            if clip.start_time < end and clip.end_time > position:
                overlapped.append(clip.name or "(unnamed)")
        return overlapped

    # Command implementations

    def _get_capabilities(self):
        """Report the commands this script handles and which file Live loaded.

        The MCP server compares the commands with the ones its tools send,
        so it can warn about an outdated copy of this script at connect time.
        """
        path = os.path.abspath(__file__)
        if path.endswith((".pyc", ".pyo")):
            path = path[:-1]
        digest = None
        try:
            with open(path, "rb") as source:
                digest = hashlib.sha256(source.read()).hexdigest()
        except (IOError, OSError):
            pass
        return {
            "commands": sorted(set(READ_COMMANDS + MAIN_THREAD_COMMANDS)),
            "script_path": path,
            "script_sha256": digest,
        }

    def _get_session_info(self):
        """Get information about the current session"""
        try:
            result = {
                "tempo": self._song.tempo,
                "signature_numerator": self._song.signature_numerator,
                "signature_denominator": self._song.signature_denominator,
                "track_count": len(self._song.tracks),
                "return_track_count": len(self._song.return_tracks),
                "master_track": {
                    "name": "Master",
                    "volume": self._song.master_track.mixer_device.volume.value,
                    "panning": self._song.master_track.mixer_device.panning.value
                }
            }
            return result
        except Exception as e:
            self.log_message("Error getting session info: " + str(e))
            raise
    
    def _get_track_info(self, track_index, include_clip_slots=True):
        """Get information about a track, including its routing, monitoring,
        arm and group state. include_clip_slots=False leaves out the session
        clip slots, which are the bulk of the reply on large Sets."""
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")
            
            track = self._song.tracks[track_index]
            
            # Get clip slots
            clip_slots = []
            for slot_index, slot in enumerate(
                    track.clip_slots if include_clip_slots else []):
                clip_info = None
                if slot.has_clip:
                    clip = slot.clip
                    clip_info = {
                        "name": clip.name,
                        "length": clip.length,
                        "is_playing": clip.is_playing,
                        "is_recording": clip.is_recording
                    }
                
                clip_slots.append({
                    "index": slot_index,
                    "has_clip": slot.has_clip,
                    "clip": clip_info
                })
            
            # Get devices
            devices = []
            for device_index, device in enumerate(track.devices):
                devices.append({
                    "index": device_index,
                    "name": device.name,
                    "class_name": device.class_name,
                    "type": self._get_device_type(device)
                })
            
            is_group = bool(getattr(track, "is_foldable", False))

            result = {
                "index": track_index,
                "name": track.name,
                "is_audio_track": track.has_audio_input,
                "is_midi_track": track.has_midi_input,
                "is_group_track": is_group,
                "mute": track.mute,
                "solo": track.solo,
                "arm": None if is_group else track.arm,
                "volume": track.mixer_device.volume.value,
                "panning": track.mixer_device.panning.value,
                "clip_slots": clip_slots,
                "devices": devices
            }
            if not include_clip_slots:
                del result["clip_slots"]

            group = self._safe_attr(track, "group_track")
            is_grouped = bool(self._safe_attr(track, "is_grouped", False))
            group_ref = None
            if is_grouped and group is not None:
                group_ref = {"index": self._index_of(group, self._song.tracks),
                             "name": group.name}
            take_lanes = self._safe_attr(track, "take_lanes")
            result.update({
                "input": self._routing(track, "input"),
                "output": self._routing(track, "output"),
                "monitoring": self._monitoring_name(track),
                "can_be_armed": self._can_arm(track),
                "implicit_arm": self._safe_attr(track, "implicit_arm"),
                "is_foldable": is_group,
                "fold_state": (bool(self._safe_attr(track, "fold_state", False))
                               if is_group else None),
                "is_grouped": is_grouped,
                "group_track": group_ref,
                "is_visible": self._safe_attr(track, "is_visible"),
                "muted_via_solo": self._safe_attr(track, "muted_via_solo"),
                "is_frozen": self._safe_attr(track, "is_frozen"),
                "can_be_frozen": self._safe_attr(track, "can_be_frozen"),
                "color": self._safe_attr(track, "color"),
                "arrangement_clip_count": self._arrangement_clip_count(track),
                "take_lane_count": (len(list(take_lanes))
                                    if take_lanes is not None else None),
                "overridden_by_session": self._track_overridden_by_session(track),
            })
            return result
        except Exception as e:
            self.log_message("Error getting track info: " + str(e))
            raise
    
    def _create_midi_track(self, index):
        """Create a new MIDI track at the specified index"""
        try:
            # Create the track
            self._song.create_midi_track(index)
            
            # Get the new track
            new_track_index = len(self._song.tracks) - 1 if index == -1 else index
            new_track = self._song.tracks[new_track_index]
            
            result = {
                "index": new_track_index,
                "name": new_track.name
            }
            return result
        except Exception as e:
            self.log_message("Error creating MIDI track: " + str(e))
            raise
    
    
    def _set_track_name(self, track_index, name):
        """Set the name of a track"""
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")
            
            # Set the name
            track = self._song.tracks[track_index]
            track.name = name
            
            result = {
                "name": track.name
            }
            return result
        except Exception as e:
            self.log_message("Error setting track name: " + str(e))
            raise

    def _get_selected_track(self):
        """Return the currently selected track without changing anything."""
        try:
            view = self._safe_attr(self._song, "view")
            track = (self._safe_attr(view, "selected_track")
                     if view is not None else None)
            if track is None:
                return {"selected_track": None}
            return {"selected_track": self._track_ref(track)}
        except Exception as e:
            self.log_message("Error getting selected track: " + str(e))
            raise

    def _duplicate_track(self, params):
        """Duplicate a session track and edit only the newly inserted copy."""
        index = params.get("track_index")
        if isinstance(index, bool) or not isinstance(index, int):
            raise ValueError("track_index must be an integer")
        tracks = list(self._song.tracks)
        if index < 0 or index >= len(tracks):
            raise IndexError("track_index out of range")
        source = tracks[index]
        if self._safe_attr(source, "is_foldable", False):
            raise ValueError("Duplicating group tracks is not supported")
        name = params.get("name")
        if name is not None and not isinstance(name, str):
            raise ValueError("name must be a string or null")
        self._song.duplicate_track(index)
        updated = list(self._song.tracks)
        if (len(updated) != len(tracks) + 1 or
                updated[:index + 1] != tracks[:index + 1] or
                updated[index + 2:] != tracks[index + 1:] or
                updated[index + 1] in tracks):
            raise RuntimeError("Live did not insert one copy after the source; inspect the Set")
        copy = updated[index + 1]
        try:
            if self._can_arm(copy):
                copy.arm = False
            copy.solo = False
            copy.mute = False
            if name is not None:
                copy.name = name
            if params.get("clear_clips", False):
                for clip in list(copy.arrangement_clips):
                    copy.delete_clip(clip)
        except Exception as e:
            raise RuntimeError("Copy created at track {0}, but setup failed: {1}".format(index + 2, e))
        return {"track_index": index + 1, "name": copy.name}

    def _select_track(self, track_index):
        """Select a session track by 0-based index and read it back."""
        try:
            if isinstance(track_index, bool) or not isinstance(track_index, int):
                raise ValueError("track_index must be an integer")
            tracks = list(self._song.tracks)
            if track_index < 0 or track_index >= len(tracks):
                range_hint = " (1-{0})".format(len(tracks)) if tracks else ""
                raise IndexError(
                    "track_index {0} is out of range: the Set has {1} "
                    "track(s){2}".format(
                        track_index + 1, len(tracks), range_hint))
            target = tracks[track_index]
            self._song.view.selected_track = target
            selected = self._song.view.selected_track
            if selected != target:
                actual = (self._track_ref(selected)
                          if selected is not None else None)
                if actual is not None and "index" in actual:
                    # Report the actual track in the same 1-based numbering
                    # as the requested track_index.
                    actual["index"] += 1
                raise RuntimeError(
                    "Live did not select track '{0}' (track_index {1}); "
                    "selected track is {2}".format(
                        target.name, track_index + 1, actual))
            return {"selected_track": self._track_ref(selected)}
        except Exception as e:
            self.log_message("Error selecting track: " + str(e))
            raise

    def _get_track_volume(self, track_index):
        """Get current volume and panning for a track's mixer fader."""
        try:
            all_tracks = list(self._song.tracks) + list(self._song.return_tracks)
            if track_index < 0 or track_index >= len(all_tracks):
                raise IndexError("Track index {0} out of range (0-{1})".format(
                    track_index, len(all_tracks) - 1))
            track = all_tracks[track_index]
            vol_param = track.mixer_device.volume
            pan_param = track.mixer_device.panning
            result = {
                "track_name": track.name,
                "volume": vol_param.value,
                "volume_min": vol_param.min,
                "volume_max": vol_param.max,
                "panning": pan_param.value,
                "panning_min": pan_param.min,
                "panning_max": pan_param.max,
            }
            self._add_volume_display(result, vol_param)
            return result
        except Exception as e:
            self.log_message("Error getting track volume: " + str(e))
            raise

    def _format_param_display(self, param, value):
        """Return Live's formatted readout (e.g. '-6.0 dB') for *value*, or None."""
        try:
            return str(param.str_for_value(value))
        except Exception:
            return None

    def _add_volume_display(self, result, vol_param):
        """Add Live's own fader readout (e.g. "-6.0 dB") to *result* when available."""
        display = self._format_param_display(vol_param, vol_param.value)
        if display is not None:
            result["volume_display"] = display

    def _all_mixer_tracks(self):
        """Return session tracks, return tracks, and master track when present."""
        tracks = list(self._song.tracks) + list(self._song.return_tracks)
        master = self._safe_attr(self._song, "master_track")
        if master is not None and not any(t == master for t in tracks):
            tracks.append(master)
        return tracks

    def _selected_tracks(self):
        """Return tracks in the active selection if Live's API exposes multi-selection.

        Reads Track.is_part_of_selection (Live's LOM property on Track).
        Returns None when the property is not exposed by the Live object model.
        """
        pool = self._all_mixer_tracks()
        exposed = False
        selected = []
        for track in pool:
            flag = self._safe_attr(track, "is_part_of_selection")
            if isinstance(flag, (bool, int)):
                exposed = True
                if flag:
                    selected.append(track)
        if exposed:
            return selected
        return None

    def _other_selected_tracks(self, target_track):
        """Return other selected tracks when *target_track* is in a multi-selection."""
        selected = self._selected_tracks()
        if not selected or len(selected) <= 1:
            return []
        if not any(target_track == s for s in selected):
            return []
        return [s for s in selected if s != target_track]

    def _describe_mixer_track(self, track):
        index = self._index_of(track, self._song.tracks)
        if index is not None:
            return "'{0}' (track {1})".format(track.name, index + 1)
        index = self._index_of(track, self._song.return_tracks)
        if index is not None:
            return "'{0}' (return {1})".format(
                track.name, self._return_track_label(index))
        return "'{0}' (master)".format(track.name)

    def _multi_selection_error(self, target, others, param_label=None,
                               restored=None, unconfirmed=None):
        """Build a clear error naming the target and other affected tracks."""
        target_desc = self._describe_mixer_track(target)
        others_desc = ", ".join(self._describe_mixer_track(t) for t in others)
        if restored is None:
            return (
                "Track {0} is part of a multi-track selection with {1}; "
                "deselect first or pass allow_linked=true"
            ).format(target_desc, others_desc)
        if restored:
            return (
                "Track {0} is part of a multi-track selection — setting {1} "
                "also moved {2}; all tracks were restored to their original "
                "values. Deselect first or pass allow_linked=true"
            ).format(target_desc, param_label, others_desc)
        return (
            "Track {0} is part of a multi-track selection — setting {1} "
            "also moved {2}, and restoring original values could not confirm: "
            "{3}. Deselect first or pass allow_linked=true"
        ).format(target_desc, param_label, others_desc,
                 "; ".join(unconfirmed or ()))

    def _mixer_param(self, track, attr):
        """Return a numeric MixerDevice parameter on *track*, or None."""
        mixer = self._safe_attr(track, "mixer_device")
        if mixer is None:
            return None
        param = self._safe_attr(mixer, attr)
        if param is None:
            return None
        val = self._safe_attr(param, "value")
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            return None
        return param

    def _snapshot_mixer_params(self, attr, include_display=False):
        """Snapshot (track, param, value, display) across all tracks."""
        snapshot = []
        for track in self._all_mixer_tracks():
            param = self._mixer_param(track, attr)
            if param is None:
                continue
            val = float(param.value)
            display = (self._format_param_display(param, val)
                       if include_display else None)
            snapshot.append((track, param, val, display))
        return snapshot

    def _linked_entry(self, track, target_tracks, before_val, after_val,
                      before_disp=None, after_disp=None):
        entry = {
            "track": self._track_ref(track),
            "track_name": track.name,
            "is_target": any(track == t for t in target_tracks),
            "before": before_val,
            "after": after_val,
        }
        if before_disp is not None:
            entry["before_display"] = before_disp
        if after_disp is not None:
            entry["after_display"] = after_disp
        return entry

    def _restore_mixer_params(self, snapshot, target_track):
        """Restore snapshotted mixer parameters and return any unconfirmed diffs.

        Restores the target track first so Live's linked multi-selection moves
        other selected tracks back together, then fixes any remaining drift
        and verifies every snapshotted track matches its original value.
        """
        for track, param, orig_val, _ in snapshot:
            if track == target_track:
                try:
                    if abs(float(param.value) - orig_val) > MIXER_CHANGE_TOLERANCE:
                        param.value = orig_val
                except Exception:
                    pass
                break
        for track, param, orig_val, _ in snapshot:
            try:
                if abs(float(param.value) - orig_val) > MIXER_CHANGE_TOLERANCE:
                    param.value = orig_val
            except Exception:
                pass
        unconfirmed = []
        for track, param, orig_val, _ in snapshot:
            try:
                now = float(param.value)
            except Exception as e:
                unconfirmed.append("{0} (unreadable: {1})".format(
                    self._describe_mixer_track(track), e))
                continue
            if abs(now - orig_val) > MIXER_CHANGE_TOLERANCE:
                unconfirmed.append("{0} (was {1:.4f}, now {2:.4f})".format(
                    self._describe_mixer_track(track), orig_val, now))
        return unconfirmed

    def _set_mixer_param(self, track_index, value, attr, param_label,
                         allow_linked=False, include_display=False):
        """Write a MixerDevice parameter with multi-track selection protection."""
        all_tracks = list(self._song.tracks) + list(self._song.return_tracks)
        if track_index < 0 or track_index >= len(all_tracks):
            raise IndexError("Track index {0} out of range (0-{1})".format(
                track_index, len(all_tracks) - 1))
        track = all_tracks[track_index]
        param = getattr(track.mixer_device, attr)
        clamped = max(param.min, min(param.max, float(value)))

        if not allow_linked:
            others = [t for t in self._other_selected_tracks(track)
                      if self._mixer_param(t, attr) is not None]
            if others:
                raise ValueError(self._multi_selection_error(track, others))

        snapshot = self._snapshot_mixer_params(
            attr, include_display=include_display)
        try:
            param.value = clamped
        except Exception as exc:
            unconfirmed = self._restore_mixer_params(snapshot, track)
            if unconfirmed:
                raise RuntimeError(
                    "Failed to restore original values after error ({0}); "
                    "could not confirm: {1}".format(
                        exc, "; ".join(unconfirmed)))
            raise

        changed = []
        other_tracks = []
        for t, p, before_val, before_disp in snapshot:
            after_val = float(p.value)
            if abs(after_val - before_val) > MIXER_CHANGE_TOLERANCE:
                after_disp = (self._format_param_display(p, after_val)
                              if include_display else None)
                changed.append(self._linked_entry(
                    t, [track], before_val, after_val,
                    before_disp, after_disp))
                if t != track:
                    other_tracks.append(t)

        if other_tracks and not allow_linked:
            unconfirmed = self._restore_mixer_params(snapshot, track)
            if unconfirmed:
                raise RuntimeError(self._multi_selection_error(
                    track, other_tracks, param_label=param_label,
                    restored=False, unconfirmed=unconfirmed))
            raise ValueError(self._multi_selection_error(
                track, other_tracks, param_label=param_label, restored=True))

        result = {
            "track_name": track.name,
            attr: param.value,
        }
        if include_display:
            self._add_volume_display(result, param)
        if other_tracks:
            result["linked_changes"] = changed
        return result

    def _set_track_volume(self, track_index, volume, allow_linked=False):
        """Set the mixer fader volume for a track.

        Args:
            track_index: 0-based track index (includes return tracks after session tracks)
            volume: normalized 0.0 (silence) to 1.0 (max). 0.85 = 0dB unity gain.
            allow_linked: if True, allow multi-selected tracks to move together
                and report every changed track in ``linked_changes``.
        """
        try:
            return self._set_mixer_param(
                track_index, volume, "volume", "volume",
                allow_linked=allow_linked, include_display=True)
        except Exception as e:
            self.log_message("Error setting track volume: " + str(e))
            raise

    def _set_track_panning(self, track_index, panning, allow_linked=False):
        """Set the mixer panning for a track.

        Args:
            track_index: 0-based track index
            panning: -1.0 (full left) to +1.0 (full right), 0.0 = center
            allow_linked: if True, allow multi-selected tracks to move together
                and report every changed track in ``linked_changes``.
        """
        try:
            return self._set_mixer_param(
                track_index, panning, "panning", "panning",
                allow_linked=allow_linked, include_display=False)
        except Exception as e:
            self.log_message("Error setting track panning: " + str(e))
            raise

    # Track addressing and recording-safety helpers
    #
    # Every handler below addresses its track through _resolve_track, so a
    # command can name a track by index, by name, or (where it makes sense) as
    # a return track, and can carry an expect_name guard. Indices on the wire
    # are 0-based like the rest of this script, but error messages quote the
    # 1-based numbers the MCP tools show to callers.

    _TRACK_REF_KEYS = ("track_index", "track_name", "return_track_index",
                       "expect_name")
    _TRACK_STATE_KEYS = ("mute", "solo", "arm", "input_type", "input_channel",
                         "monitoring")
    _NO_INPUT = "no input"

    @staticmethod
    def _safe_attr(obj, name, default=None):
        """getattr that also swallows the RuntimeError Live raises for
        properties a track kind does not have (e.g. arm on a group)."""
        try:
            return getattr(obj, name, default)
        except Exception:
            return default

    @staticmethod
    def _return_track_label(index):
        return chr(ord("A") + index)

    @staticmethod
    def _routing_name(routing):
        if routing is None:
            return None
        return getattr(routing, "display_name", None)

    def _index_of(self, track, pool):
        for i, candidate in enumerate(pool):
            if candidate == track:
                return i
        return None

    def _track_ref(self, track):
        """Compact reference to a track: index for tracks, letter for returns."""
        index = self._index_of(track, self._song.tracks)
        if index is not None:
            return {"index": index, "name": track.name}
        index = self._index_of(track, self._song.return_tracks)
        if index is not None:
            return {"return_track": self._return_track_label(index),
                    "name": track.name}
        return {"master": True, "name": track.name}

    def _describe_track(self, track):
        index = self._index_of(track, self._song.tracks)
        if index is not None:
            return "'{0}' (track_index {1})".format(track.name, index + 1)
        index = self._index_of(track, self._song.return_tracks)
        return "'{0}' (return_track {1})".format(
            track.name, self._return_track_label(index))

    def _check_expect_name(self, track, expect_name):
        """Fail when the addressed track is not the one the caller expects.

        Track indices shift whenever tracks are inserted or groups change, so
        a write that carries expect_name refuses to touch a different track.
        """
        if expect_name in (None, ""):
            return
        actual = track.name or ""
        if actual.lower() != str(expect_name).lower():
            raise ValueError(
                "expect_name mismatch: expected '{0}' but the addressed track "
                "is '{1}'; nothing was changed".format(expect_name, actual))

    def _resolve_track(self, params, allow_returns=False):
        """Return the Track that params address.

        params holds exactly one of track_index (0-based over song.tracks,
        groups included), track_name (case-insensitive exact match) or
        return_track_index (0-based over song.return_tracks, only when
        allow_returns). An optional expect_name must match the resolved
        track's name. Raises IndexError or ValueError naming the problem.
        """
        tracks = list(self._song.tracks)
        returns = list(self._song.return_tracks)
        track_index = params.get("track_index")
        track_name = params.get("track_name") or ""
        return_index = params.get("return_track_index")

        given = []
        if track_index is not None:
            given.append("track_index")
        if track_name:
            given.append("track_name")
        if return_index is not None:
            given.append("return_track_index")
        if len(given) != 1:
            raise ValueError(
                "Give exactly one of track_index, track_name or return_track "
                "(got {0})".format(", ".join(given) or "none"))

        if track_index is not None:
            track_index = int(track_index)
            if track_index < 0 or track_index >= len(tracks):
                raise IndexError(
                    "track_index {0} is out of range: the Set has {1} "
                    "track(s) (1-{1})".format(track_index + 1, len(tracks)))
            track = tracks[track_index]
        elif return_index is not None:
            if not allow_returns:
                raise ValueError(
                    "This command does not apply to return tracks")
            return_index = int(return_index)
            if return_index < 0 or return_index >= len(returns):
                raise IndexError(
                    "return_track {0} does not exist: the Set has {1} return "
                    "track(s)".format(return_index + 1, len(returns)))
            track = returns[return_index]
        else:
            wanted = track_name.lower()
            pool = tracks + (returns if allow_returns else [])
            matches = [t for t in pool if (t.name or "").lower() == wanted]
            if not matches:
                raise ValueError("No track named '{0}'. Tracks: {1}".format(
                    track_name, ", ".join(
                        "'{0}'".format(t.name) for t in pool) or "(none)"))
            if len(matches) > 1:
                raise ValueError(
                    "Track name '{0}' is ambiguous; {1} tracks match: {2}. "
                    "Use track_index or return_track instead.".format(
                        track_name, len(matches), ", ".join(
                            self._describe_track(t) for t in matches)))
            track = matches[0]

        self._check_expect_name(track, params.get("expect_name"))
        return track

    def _is_return(self, track):
        return self._index_of(track, self._song.return_tracks) is not None

    def _is_group(self, track):
        return bool(self._safe_attr(track, "is_foldable", False))

    def _can_arm(self, track):
        if self._is_group(track) or self._is_return(track):
            return False
        return bool(self._safe_attr(track, "can_be_armed", True))

    def _require_armable(self, track):
        if self._is_group(track):
            raise ValueError(
                "Track '{0}' is a group track and has no Arm state".format(
                    track.name))
        if not self._can_arm(track):
            raise ValueError(
                "Track '{0}' cannot be armed (group, return and master tracks "
                "have no Arm state)".format(track.name))

    def _track_kind(self, track):
        if self._is_return(track):
            return "return"
        if self._index_of(track, self._song.tracks) is None:
            return "master"
        if self._is_group(track):
            return "group"
        if self._safe_attr(track, "has_midi_input", False):
            return "midi"
        if self._safe_attr(track, "has_audio_input", False):
            return "audio"
        return "unknown"

    def _routing(self, track, direction):
        current = self._safe_attr(track, direction + "_routing_type")
        if current is None:
            return None
        return {
            "type": self._routing_name(current),
            "channel": self._routing_name(
                self._safe_attr(track, direction + "_routing_channel")),
        }

    def _monitoring_states(self):
        """Map 'in'/'auto'/'off' to Live's Track.monitoring_states values."""
        try:
            import Live
            states = Live.Track.Track.monitoring_states
            return {"in": states.IN, "auto": states.AUTO, "off": states.OFF}
        except Exception:
            # Live's enum values; used when the Live module is not importable.
            return {"in": 0, "auto": 1, "off": 2}

    def _monitoring_name(self, track):
        value = self._safe_attr(track, "current_monitoring_state")
        if value is None:
            return None
        for name, state in self._monitoring_states().items():
            if value == state:
                return name
        return str(value)

    def _require_monitorable(self, track):
        if self._is_group(track):
            raise ValueError(
                "Track '{0}' is a group track and has no monitoring "
                "state".format(track.name))
        if not self._can_arm(track):
            raise ValueError(
                "Track '{0}' has no monitoring state (return and master "
                "tracks cannot be monitored)".format(track.name))
        if not hasattr(track, "current_monitoring_state"):
            raise ValueError(
                "Monitoring is not available in this Live version")
        if self._safe_attr(track, "is_frozen", False):
            raise ValueError(
                "Track '{0}' is frozen; unfreeze it before changing "
                "monitoring".format(track.name))

    def _require_input_routing(self, track):
        if self._is_group(track):
            raise ValueError(
                "Track '{0}' is a group track and has no input "
                "routing".format(track.name))
        if self._is_return(track):
            raise ValueError(
                "Track '{0}' is a return track and has no input "
                "routing".format(track.name))
        if not hasattr(track, "available_input_routing_types"):
            raise ValueError(
                "Input routing is not available in this Live version")

    def _match_routing(self, options, wanted, label):
        wanted_lower = wanted.lower()
        for option in options:
            if (self._routing_name(option) or "").lower() == wanted_lower:
                return option
        raise ValueError("No {0} named '{1}'. Valid: {2}".format(
            label, wanted, ", ".join(
                "'{0}'".format(self._routing_name(o)) for o in options)
            or "(none)"))

    def _apply_input(self, track, input_type, input_channel):
        """Set the input type (and optionally channel) by display name.

        The type is assigned only when it differs from the current one, so a
        retry that names the current type only changes the channel. When the
        channel is not offered after the type change, the previous type and
        channel are restored before the error is raised.
        """
        target = self._match_routing(
            list(track.available_input_routing_types), input_type,
            "input type")
        previous_type = self._safe_attr(track, "input_routing_type")
        previous_channel = self._safe_attr(track, "input_routing_channel")
        type_changed = ((self._routing_name(previous_type) or "").lower()
                        != input_type.lower())
        if type_changed:
            track.input_routing_type = target
        if not input_channel:
            return
        channels = list(self._safe_attr(
            track, "available_input_routing_channels", []) or [])
        try:
            channel = self._match_routing(channels, input_channel,
                                          "input channel")
        except ValueError as e:
            if type_changed:
                track.input_routing_type = previous_type
                if previous_channel is not None:
                    track.input_routing_channel = previous_channel
                raise ValueError(
                    "{0} for input type '{1}'. The input was left "
                    "unchanged. Set input_type on its own first, then call "
                    "again to change only input_channel (naming the same "
                    "input_type).".format(e, input_type))
            raise
        track.input_routing_channel = channel

    def _arm_warnings(self, track, include_others=True):
        warnings = []
        armed = bool(self._safe_attr(track, "arm", False))
        if armed:
            current_input = self._routing(track, "input")
            if (current_input and (current_input.get("type") or "").lower()
                    == self._NO_INPUT):
                warnings.append(
                    "'{0}' is armed with input 'No Input', so it records "
                    "nothing".format(track.name))
            if self._monitoring_name(track) == "in":
                warnings.append(
                    "'{0}' has monitoring 'In', so its input is always "
                    "audible".format(track.name))
            if include_others:
                others = [t.name for t in self._song.tracks
                          if t != track and self._can_arm(t)
                          and self._safe_attr(t, "arm", False)]
                if others:
                    warnings.append("Other tracks are still armed: {0}".format(
                        ", ".join(others)))
        if self._safe_attr(track, "implicit_arm", False):
            warnings.append(
                "'{0}' has implicit_arm set (Live's auto-arm on selection), "
                "so it can record even when arm is off".format(track.name))
        return warnings

    def _track_state(self, track):
        """Mixer and recording state, as reported by set_tracks_state."""
        return {
            "mute": self._safe_attr(track, "mute"),
            "solo": self._safe_attr(track, "solo"),
            "arm": (bool(self._safe_attr(track, "arm", False))
                    if self._can_arm(track) else None),
            "input": self._routing(track, "input"),
            "monitoring": self._monitoring_name(track),
        }

    def _raw_state(self, track):
        """Raw Live values captured before a batch, for rollback."""
        raw = {"mute": self._safe_attr(track, "mute"),
               "solo": self._safe_attr(track, "solo")}
        if self._can_arm(track):
            raw["arm"] = self._safe_attr(track, "arm")
        for attr in ("input_routing_type", "input_routing_channel",
                     "current_monitoring_state"):
            value = self._safe_attr(track, attr)
            if value is not None:
                raw[attr] = value
        return raw

    def _restore_raw(self, track, raw):
        errors = []
        for attr in ("input_routing_type", "input_routing_channel",
                     "current_monitoring_state", "mute", "solo", "arm"):
            if attr not in raw or raw[attr] is None:
                continue
            try:
                if self._safe_attr(track, attr) != raw[attr]:
                    setattr(track, attr, raw[attr])
            except Exception as e:
                errors.append("{0}.{1}: {2}".format(track.name, attr, e))
        return errors

    def _arrangement_clip_count(self, track):
        try:
            return len(list(track.arrangement_clips))
        except Exception:
            return None

    # Recording-safety command implementations

    def _restore_track_state_snapshot(self, snapshot, target, read_fn,
                                      restore_fn, format_fn=None):
        """Restore snapshotted track state, target first, and return unconfirmed diffs."""
        for t, orig_raw, _ in snapshot:
            if t == target:
                try:
                    if read_fn(t) != orig_raw:
                        restore_fn(t, orig_raw)
                except Exception:
                    pass
                break
        for t, orig_raw, _ in snapshot:
            try:
                if read_fn(t) != orig_raw:
                    restore_fn(t, orig_raw)
            except Exception:
                pass
        unconfirmed = []
        for t, orig_raw, orig_fmt in snapshot:
            try:
                now_raw = read_fn(t)
            except Exception as e:
                unconfirmed.append("{0} (unreadable: {1})".format(
                    self._describe_mixer_track(t), e))
                continue
            if now_raw != orig_raw:
                now_fmt = (format_fn(t, now_raw)
                           if format_fn is not None else now_raw)
                unconfirmed.append("{0} (was {1!r}, now {2!r})".format(
                    self._describe_mixer_track(t), orig_fmt, now_fmt))
        return unconfirmed

    def _guard_track_state_write(self, target, pool, label, allow_linked,
                                 read_fn, write_fn, restore_fn,
                                 format_fn=None, expected_other_fn=None):
        """Snapshot *pool* around *write_fn*; restore or report linked changes.

        Returns a ``linked_changes`` list when at least one non-target track
        deviated from its expected value and *allow_linked* is True, or None
        when only expected changes occurred. Raises ValueError/RuntimeError
        when another track changed unexpectedly without *allow_linked*.
        """
        snapshot = []
        for t in pool:
            raw = read_fn(t)
            fmt = format_fn(t, raw) if format_fn is not None else raw
            snapshot.append((t, raw, fmt))
        try:
            write_fn()
        except Exception as exc:
            unconfirmed = self._restore_track_state_snapshot(
                snapshot, target, read_fn, restore_fn, format_fn)
            if unconfirmed:
                raise RuntimeError(
                    "Failed to restore original values after error ({0}); "
                    "could not confirm: {1}".format(
                        exc, "; ".join(unconfirmed)))
            raise

        changed = []
        other_tracks = []
        for t, orig_raw, orig_fmt in snapshot:
            now_raw = read_fn(t)
            if t == target:
                if now_raw != orig_raw:
                    now_fmt = (format_fn(t, now_raw)
                               if format_fn is not None else now_raw)
                    changed.append(self._linked_entry(
                        t, [target], orig_fmt, now_fmt))
            else:
                expected_raw = (expected_other_fn(t, orig_raw)
                                if expected_other_fn is not None else orig_raw)
                if now_raw != expected_raw:
                    now_fmt = (format_fn(t, now_raw)
                               if format_fn is not None else now_raw)
                    changed.append(self._linked_entry(
                        t, [target], orig_fmt, now_fmt))
                    other_tracks.append(t)

        if not other_tracks:
            return None

        if not allow_linked:
            unconfirmed = self._restore_track_state_snapshot(
                snapshot, target, read_fn, restore_fn, format_fn)
            if unconfirmed:
                raise RuntimeError(self._multi_selection_error(
                    target, other_tracks, param_label=label,
                    restored=False, unconfirmed=unconfirmed))
            raise ValueError(self._multi_selection_error(
                target, other_tracks, param_label=label, restored=True))

        return changed

    def _set_track_mute(self, params):
        """Mute or unmute a track or return track."""
        try:
            track = self._resolve_track(params, allow_returns=True)
            mute = bool(params.get("mute", True))
            allow_linked = bool(params.get("allow_linked", False))
            pool = list(self._song.tracks) + list(self._song.return_tracks)
            if not allow_linked:
                others = [t for t in self._other_selected_tracks(track)
                          if any(t == p for p in pool)]
                if others:
                    raise ValueError(self._multi_selection_error(track, others))
            linked = self._guard_track_state_write(
                track, pool, "mute", allow_linked,
                read_fn=lambda t: bool(self._safe_attr(t, "mute", False)),
                write_fn=lambda: setattr(track, "mute", mute),
                restore_fn=lambda t, v: setattr(t, "mute", v),
            )
            result = {
                "track": self._track_ref(track),
                "mute": bool(track.mute),
                "solo": bool(self._safe_attr(track, "solo", False)),
                "muted_via_solo": bool(
                    self._safe_attr(track, "muted_via_solo", False)),
            }
            if linked is not None:
                result["linked_changes"] = linked
            return result
        except Exception as e:
            self.log_message("Error setting track mute: " + str(e))
            raise

    def _set_track_solo(self, params):
        """Solo or unsolo a track or return track.

        Live's API bypasses exclusive solo, so with exclusive=True this
        unsolos every other track and return track itself, in the same task.
        """
        try:
            track = self._resolve_track(params, allow_returns=True)
            solo = bool(params.get("solo", True))
            allow_linked = bool(params.get("allow_linked", False))
            pool = list(self._song.tracks) + list(self._song.return_tracks)
            exclusive_clear = solo and bool(params.get("exclusive", False))
            previously_soloed = (
                [other for other in pool
                 if other != track and self._safe_attr(other, "solo", False)]
                if exclusive_clear else []
            )

            def _write_solo():
                for other in previously_soloed:
                    if self._safe_attr(other, "solo", False):
                        other.solo = False
                track.solo = solo

            linked = self._guard_track_state_write(
                track, pool, "solo", allow_linked,
                read_fn=lambda t: bool(self._safe_attr(t, "solo", False)),
                write_fn=_write_solo,
                restore_fn=lambda t, v: setattr(t, "solo", v),
                expected_other_fn=(
                    (lambda _t, _orig: False) if exclusive_clear else None),
            )
            unsoloed = [
                other.name for other in previously_soloed
                if not self._safe_attr(other, "solo", False)
            ]
            result = {
                "track": self._track_ref(track),
                "solo": bool(track.solo),
                "unsoloed": unsoloed,
            }
            if linked is not None:
                result["linked_changes"] = linked
            return result
        except Exception as e:
            self.log_message("Error setting track solo: " + str(e))
            raise

    def _set_track_arm(self, params):
        """Arm or disarm a track for recording.

        Group, return and master tracks have no Arm state, and touching
        track.arm on one raises inside Live, so they are refused with a clear
        message first. Frozen tracks cannot be armed. With exclusive=True,
        every other armed track is disarmed in the same main-thread task.
        """
        try:
            track = self._resolve_track(params)
            arm = bool(params.get("arm", True))
            allow_linked = bool(params.get("allow_linked", False))
            self._require_armable(track)
            if arm and self._safe_attr(track, "is_frozen", False):
                raise ValueError(
                    "Track '{0}' is frozen; unfreeze it before "
                    "arming".format(track.name))
            armable_pool = [t for t in self._song.tracks if self._can_arm(t)]
            exclusive_clear = arm and bool(params.get("exclusive", False))
            previously_armed = (
                [other for other in armable_pool
                 if other != track and self._safe_attr(other, "arm", False)]
                if exclusive_clear else []
            )

            def _write_arm():
                for other in previously_armed:
                    if self._safe_attr(other, "arm", False):
                        other.arm = False
                track.arm = arm

            linked = self._guard_track_state_write(
                track, armable_pool, "arm", allow_linked,
                read_fn=lambda t: bool(self._safe_attr(t, "arm", False)),
                write_fn=_write_arm,
                restore_fn=lambda t, v: setattr(t, "arm", v),
                expected_other_fn=(
                    (lambda _t, _orig: False) if exclusive_clear else None),
            )
            disarmed = [
                other.name for other in previously_armed
                if not self._safe_attr(other, "arm", False)
            ]
            result = {
                "track": self._track_ref(track),
                "arm": bool(track.arm),
                "implicit_arm": bool(
                    self._safe_attr(track, "implicit_arm", False)),
                "input": self._routing(track, "input"),
                "monitoring": self._monitoring_name(track),
                "disarmed": disarmed,
                "warnings": self._arm_warnings(track),
            }
            if linked is not None:
                result["linked_changes"] = linked
            return result
        except Exception as e:
            self.log_message("Error setting track arm: " + str(e))
            raise

    def _get_track_routing_options(self, params):
        """Current input/output routing plus the names Live offers."""
        try:
            track = self._resolve_track(params, allow_returns=True)
            result = {"track": self._track_ref(track)}
            for direction in ("input", "output"):
                current = self._routing(track, direction)
                types = list(self._safe_attr(
                    track, "available_{0}_routing_types".format(direction),
                    []) or [])
                if current is None and not types:
                    result[direction] = None
                    continue
                channels = list(self._safe_attr(
                    track, "available_{0}_routing_channels".format(direction),
                    []) or [])
                result[direction] = {
                    "current": current,
                    "types": [self._routing_name(t) for t in types],
                    "channels": [self._routing_name(c) for c in channels],
                }
            return result
        except Exception as e:
            self.log_message("Error getting routing options: " + str(e))
            raise

    def _set_track_input(self, params):
        """Set a track's input type and channel by display name."""
        try:
            track = self._resolve_track(params)
            input_type = str(params.get("input_type") or "")
            input_channel = str(params.get("input_channel") or "")
            allow_linked = bool(params.get("allow_linked", False))
            if not input_type:
                raise ValueError("input_type is required")
            self._require_input_routing(track)
            pool = [t for t in self._song.tracks
                    if not self._is_group(t)
                    and hasattr(t, "available_input_routing_types")]
            if not allow_linked:
                target_kind = self._track_kind(track)
                others = [t for t in self._other_selected_tracks(track)
                          if any(t == p for p in pool)
                          and self._track_kind(t) == target_kind]
                if others:
                    raise ValueError(self._multi_selection_error(track, others))

            def _read_input(t):
                return (
                    self._routing_name(self._safe_attr(t, "input_routing_type")),
                    self._routing_name(self._safe_attr(t, "input_routing_channel")),
                )

            def _restore_input(t, orig):
                orig_type, orig_chan = orig
                if orig_type:
                    matched_type = self._match_routing(
                        list(self._safe_attr(
                            t, "available_input_routing_types", []) or []),
                        orig_type, "input type")
                    t.input_routing_type = matched_type
                if orig_chan:
                    matched_chan = self._match_routing(
                        list(self._safe_attr(
                            t, "available_input_routing_channels", []) or []),
                        orig_chan, "input channel")
                    t.input_routing_channel = matched_chan

            def _format_input(t, raw):
                orig_type, orig_chan = raw
                if orig_type is None:
                    return None
                return {
                    "type": orig_type,
                    "channel": orig_chan,
                }

            linked = self._guard_track_state_write(
                track, pool, "input routing", allow_linked,
                read_fn=_read_input,
                write_fn=lambda: self._apply_input(
                    track, input_type, input_channel),
                restore_fn=_restore_input,
                format_fn=_format_input,
            )
            warnings = []
            current_input = self._routing(track, "input")
            if (((current_input or {}).get("type") or "").lower()
                    == self._NO_INPUT
                    and self._can_arm(track)
                    and self._safe_attr(track, "arm", False)):
                warnings.append(
                    "'{0}' is still armed with input 'No Input'; disarm it "
                    "if it should not record".format(track.name))
            result = {
                "track": self._track_ref(track),
                "input": current_input,
                "available_channels": [
                    self._routing_name(c) for c in list(self._safe_attr(
                        track, "available_input_routing_channels", [])
                        or [])],
                "arm": (bool(self._safe_attr(track, "arm", False))
                        if self._can_arm(track) else None),
                "warnings": warnings,
            }
            if linked is not None:
                result["linked_changes"] = linked
            return result
        except Exception as e:
            self.log_message("Error setting track input: " + str(e))
            raise

    def _set_track_monitoring(self, params):
        """Set monitoring to 'in', 'auto' or 'off'."""
        try:
            track = self._resolve_track(params)
            state = str(params.get("state") or "").strip().lower()
            allow_linked = bool(params.get("allow_linked", False))
            states = self._monitoring_states()
            if state not in states:
                raise ValueError(
                    "state must be one of in, auto, off (got '{0}')".format(
                        params.get("state")))
            self._require_monitorable(track)
            pool = [t for t in self._song.tracks
                    if not self._is_group(t) and self._can_arm(t)
                    and hasattr(t, "current_monitoring_state")]
            if not allow_linked:
                others = [t for t in self._other_selected_tracks(track)
                          if any(t == p for p in pool)]
                if others:
                    raise ValueError(self._multi_selection_error(track, others))
            rev_states = dict((v, k) for k, v in states.items())
            linked = self._guard_track_state_write(
                track, pool, "monitoring", allow_linked,
                read_fn=lambda t: self._safe_attr(
                    t, "current_monitoring_state"),
                write_fn=lambda: setattr(
                    track, "current_monitoring_state", states[state]),
                restore_fn=lambda t, v: setattr(
                    t, "current_monitoring_state", v),
                format_fn=lambda _t, v: rev_states.get(
                    v, str(v) if v is not None else None),
            )
            result = {
                "track": self._track_ref(track),
                "monitoring": self._monitoring_name(track),
            }
            if linked is not None:
                result["linked_changes"] = linked
            return result
        except Exception as e:
            self.log_message("Error setting track monitoring: " + str(e))
            raise

    def _plan_track_change(self, change, seen, number):
        """Resolve and validate one set_tracks_state entry without writing.

        Every problem found in the entry is raised together in one ValueError.
        """
        if not isinstance(change, dict):
            raise ValueError("each change must be an object")
        issues = []
        unknown = sorted(set(change) - set(self._TRACK_REF_KEYS)
                         - set(self._TRACK_STATE_KEYS))
        if unknown:
            issues.append("unknown key(s): {0}".format(", ".join(unknown)))
        requested = dict((k, change[k]) for k in self._TRACK_STATE_KEYS
                         if change.get(k) is not None)
        if not requested:
            issues.append("nothing to change; give mute, solo, arm, "
                          "input_type, input_channel or monitoring")
        for key in ("mute", "solo", "arm"):
            if key in requested and not isinstance(requested[key], bool):
                issues.append("{0} must be true or false".format(key))
        for key in ("input_type", "input_channel"):
            if key in requested:
                requested[key] = str(requested[key])
        if "monitoring" in requested:
            state = str(requested["monitoring"]).strip().lower()
            if state in self._monitoring_states():
                requested["monitoring"] = state
            else:
                issues.append("monitoring must be one of in, auto, off "
                              "(got '{0}')".format(requested["monitoring"]))

        try:
            track = self._resolve_track(change, allow_returns=True)
        except (ValueError, IndexError, TypeError) as e:
            raise ValueError("; ".join(issues + [str(e)]))
        earlier = [n for other, n in seen if other == track]
        if earlier:
            issues.append("'{0}' is already changed by change {1}".format(
                track.name, earlier[0]))
        else:
            seen.append((track, number))

        if "arm" in requested:
            try:
                self._require_armable(track)
            except ValueError as e:
                issues.append(str(e))
            else:
                if (requested["arm"] is True
                        and self._safe_attr(track, "is_frozen", False)):
                    issues.append("Track '{0}' is frozen; unfreeze it before "
                                  "arming".format(track.name))
        if "input_type" in requested or "input_channel" in requested:
            try:
                self._require_input_routing(track)
                current_type = self._routing_name(
                    self._safe_attr(track, "input_routing_type")) or ""
                input_type = requested.get("input_type") or current_type
                if "input_type" in requested:
                    self._match_routing(
                        list(track.available_input_routing_types),
                        input_type, "input type")
                # A channel can be checked up front only when the type stays
                # the same; after a type change Live offers a new channel list,
                # which is checked during the apply (and rolled back on error).
                if (requested.get("input_channel")
                        and input_type.lower() == current_type.lower()):
                    self._match_routing(
                        list(self._safe_attr(
                            track, "available_input_routing_channels", [])
                            or []),
                        requested["input_channel"], "input channel")
            except ValueError as e:
                issues.append(str(e))
        if "monitoring" in requested:
            try:
                self._require_monitorable(track)
            except ValueError as e:
                issues.append(str(e))
        if issues:
            raise ValueError("; ".join(issues))
        return {
            "track": track,
            "requested": requested,
            "before": self._track_state(track),
            "raw": self._raw_state(track),
        }

    def _apply_track_change(self, plan):
        track = plan["track"]
        requested = plan["requested"]
        if "input_type" in requested or "input_channel" in requested:
            current_type = self._routing_name(
                self._safe_attr(track, "input_routing_type")) or ""
            self._apply_input(track, requested.get("input_type") or current_type,
                              requested.get("input_channel") or "")
        if "monitoring" in requested:
            states = self._monitoring_states()
            track.current_monitoring_state = states[requested["monitoring"]]
        if "mute" in requested:
            track.mute = requested["mute"]
        if "solo" in requested:
            track.solo = requested["solo"]
        if "arm" in requested:
            track.arm = requested["arm"]

    def _rollback_tracks_state(self, applied, plans, other_snapshots):
        errors = []
        for plan in reversed(applied):
            errors.extend(self._restore_raw(plan["track"], plan["raw"]))
        for plan in plans:
            if (plan not in applied
                    and self._track_state(plan["track"]) != plan["before"]):
                errors.extend(self._restore_raw(plan["track"], plan["raw"]))
        for t, before_state, raw in other_snapshots:
            if self._track_state(t) != before_state:
                errors.extend(self._restore_raw(t, raw))
        return errors

    def _unconfirmed_tracks_state(self, plans, other_snapshots):
        unconfirmed = []
        for plan in plans:
            if self._track_state(plan["track"]) != plan["before"]:
                unconfirmed.append("{0} (state not restored)".format(
                    self._describe_mixer_track(plan["track"])))
        for t, before_state, _ in other_snapshots:
            if self._track_state(t) != before_state:
                unconfirmed.append("{0} (state not restored)".format(
                    self._describe_mixer_track(t)))
        return unconfirmed

    def _set_tracks_state(self, params):
        """Change several tracks' state in one validated batch.

        Every entry is resolved and validated before anything is written; any
        problem rejects the whole batch with every problem listed. With
        dry_run=True nothing is written and the resolved targets are
        returned. If Live rejects a write part-way, or if a write moves
        another track without allow_linked=True, every affected track is
        restored to its earlier state before the error is raised.
        """
        try:
            changes = params.get("changes")
            dry_run = bool(params.get("dry_run", False))
            if not isinstance(changes, list) or not changes:
                raise ValueError("changes must be a non-empty list")
            plans, problems, seen = [], [], []
            for number, change in enumerate(changes, 1):
                try:
                    plans.append(self._plan_track_change(change, seen, number))
                except (ValueError, IndexError, TypeError) as e:
                    problems.append("change {0}: {1}".format(number, e))
            if problems:
                raise ValueError(
                    "Rejected the whole batch; nothing was changed. " +
                    "; ".join(problems))

            if dry_run:
                return {
                    "dry_run": True,
                    "changes": [{"track": self._track_ref(p["track"]),
                                 "before": p["before"],
                                 "requested": p["requested"]}
                                for p in plans],
                    "warnings": [],
                }

            allow_linked = bool(params.get("allow_linked", False))
            all_pool = list(self._song.tracks) + list(self._song.return_tracks)
            target_tracks = [p["track"] for p in plans]
            if not allow_linked:
                for plan in plans:
                    requested = plan["requested"]
                    t = plan["track"]
                    others = self._other_selected_tracks(t)
                    if not others:
                        continue
                    affected = []
                    if "mute" in requested:
                        affected.extend(
                            o for o in others if any(o == p for p in all_pool))
                    if "monitoring" in requested:
                        affected.extend(
                            o for o in others
                            if not self._is_group(o) and self._can_arm(o)
                            and hasattr(o, "current_monitoring_state"))
                    if "input_type" in requested or "input_channel" in requested:
                        tk = self._track_kind(t)
                        affected.extend(
                            o for o in others
                            if not self._is_group(o)
                            and hasattr(o, "available_input_routing_types")
                            and self._track_kind(o) == tk)
                    unique_affected = []
                    for o in affected:
                        if not any(o == u for u in unique_affected):
                            unique_affected.append(o)
                    if unique_affected:
                        raise ValueError(
                            self._multi_selection_error(t, unique_affected))
            other_snapshots = [
                (t, self._track_state(t), self._raw_state(t))
                for t in all_pool
                if not any(t == target for target in target_tracks)
            ]

            applied = []
            causing_track = None
            linked_others = []
            linked_involved = []
            try:
                for plan in plans:
                    step_before = [
                        (t, self._track_state(t))
                        for t in all_pool if t != plan["track"]
                    ]
                    applied.append(plan)
                    self._apply_track_change(plan)
                    step_moved = [
                        t for t, prev in step_before
                        if self._track_state(t) != prev
                    ]
                    if step_moved:
                        if causing_track is None:
                            causing_track = plan["track"]
                        if not any(plan["track"] == u for u in linked_involved):
                            linked_involved.append(plan["track"])
                        for moved in step_moved:
                            if not any(moved == u for u in linked_others):
                                linked_others.append(moved)
                            if not any(moved == u for u in linked_involved):
                                linked_involved.append(moved)
                        if not allow_linked:
                            break
            except Exception as e:
                rollback_errors = self._rollback_tracks_state(
                    applied, plans, other_snapshots)
                unconfirmed = self._unconfirmed_tracks_state(
                    plans, other_snapshots)
                failures = list(rollback_errors)
                failures.extend(unconfirmed)
                message = ("Live rejected the change to '{0}': {1}. Every "
                           "track in the batch was restored".format(
                               applied[-1]["track"].name, e))
                if failures:
                    message += ", except: " + "; ".join(failures)
                raise RuntimeError(message)

            if linked_others and not allow_linked:
                self._rollback_tracks_state(applied, plans, other_snapshots)
                unconfirmed = self._unconfirmed_tracks_state(
                    plans, other_snapshots)
                if unconfirmed:
                    raise RuntimeError(self._multi_selection_error(
                        causing_track, linked_others,
                        param_label="track state",
                        restored=False, unconfirmed=unconfirmed))
                raise ValueError(self._multi_selection_error(
                    causing_track, linked_others,
                    param_label="track state", restored=True))

            warnings = []
            for plan in plans:
                if "arm" in plan["requested"] or "input_type" in plan["requested"]:
                    warnings.extend(self._arm_warnings(plan["track"],
                                                       include_others=False))
            result = {
                "dry_run": False,
                "changes": [{"track": self._track_ref(p["track"]),
                             "before": p["before"],
                             "after": self._track_state(p["track"])}
                            for p in plans],
                "warnings": warnings,
            }
            if linked_others:
                linked = []
                for p in plans:
                    if any(p["track"] == u for u in linked_involved):
                        linked.append(self._linked_entry(
                            p["track"], target_tracks,
                            p["before"], self._track_state(p["track"])))
                for t, before_state, _ in other_snapshots:
                    if any(t == u for u in linked_involved):
                        linked.append(self._linked_entry(
                            t, target_tracks,
                            before_state, self._track_state(t)))
                result["linked_changes"] = linked
            return result
        except Exception as e:
            self.log_message("Error setting tracks state: " + str(e))
            raise

    def _get_recording_status(self):
        """Pre-recording check: transport flags, armed tracks and warnings."""
        try:
            song = self._song
            transport = {}
            for key in ("is_playing", "record_mode", "session_record",
                        "arrangement_overdub", "punch_in", "punch_out",
                        "metronome", "count_in_duration", "loop",
                        "exclusive_arm", "exclusive_solo"):
                transport[key] = self._safe_attr(song, key)

            armed_tracks, warnings, by_input = [], [], {}
            for index, track in enumerate(song.tracks):
                if not self._can_arm(track):
                    continue
                arm = bool(self._safe_attr(track, "arm", False))
                implicit = bool(self._safe_attr(track, "implicit_arm", False))
                current_input = self._routing(track, "input")
                monitoring = self._monitoring_name(track)
                if arm or implicit:
                    armed_tracks.append({
                        "index": index, "name": track.name, "arm": arm,
                        "implicit_arm": implicit, "input": current_input,
                        "monitoring": monitoring})
                input_type = ((current_input or {}).get("type") or "")
                if arm and input_type.lower() == self._NO_INPUT:
                    warnings.append("'{0}' is armed with input 'No Input', "
                                    "so it records nothing".format(track.name))
                elif arm and current_input:
                    key = (input_type, current_input.get("channel"))
                    by_input.setdefault(key, []).append(track.name)
                if implicit:
                    warnings.append(
                        "'{0}' has implicit_arm set (Live's auto-arm on "
                        "selection), so it can record even when arm is "
                        "off".format(track.name))
                if monitoring == "in" and not arm:
                    warnings.append(
                        "'{0}' has monitoring 'In' while not armed, so its "
                        "input is audible".format(track.name))
            for (input_type, channel), names in sorted(by_input.items()):
                if len(names) > 1:
                    warnings.append(
                        "{0} armed tracks share input '{1}' / '{2}': "
                        "{3}".format(len(names), input_type, channel,
                                     ", ".join(names)))
            if transport["record_mode"] and not transport["is_playing"]:
                warnings.append("Arrangement record is on while the "
                                "transport is stopped; the next play "
                                "records")
            return {"transport": transport, "armed_tracks": armed_tracks,
                    "warnings": warnings}
        except Exception as e:
            self.log_message("Error getting recording status: " + str(e))
            raise

    def _track_row(self, track, index):
        is_group = self._is_group(track)
        armable = self._can_arm(track)
        group = self._safe_attr(track, "group_track")
        return {
            "index": index,
            "name": track.name,
            "kind": self._track_kind(track),
            "group": (group.name if group is not None
                      and self._safe_attr(track, "is_grouped", False)
                      else None),
            "folded": (bool(self._safe_attr(track, "fold_state", False))
                       if is_group else None),
            "visible": self._safe_attr(track, "is_visible"),
            "mute": self._safe_attr(track, "mute"),
            "solo": self._safe_attr(track, "solo"),
            "muted_via_solo": self._safe_attr(track, "muted_via_solo"),
            "arm": (bool(self._safe_attr(track, "arm", False))
                    if armable else None),
            "implicit_arm": self._safe_attr(track, "implicit_arm"),
            "can_be_armed": armable,
            "input": self._routing(track, "input"),
            "monitoring": self._monitoring_name(track),
            "output": self._routing(track, "output"),
            "device_count": len(list(self._safe_attr(track, "devices", [])
                                     or [])),
            "arrangement_clip_count": self._arrangement_clip_count(track),
        }

    def _list_tracks(self, include_returns=True, include_master=True):
        """One compact row per track, in a single pass."""
        try:
            rows = [self._track_row(t, i)
                    for i, t in enumerate(self._song.tracks)]
            if include_returns:
                for i, track in enumerate(self._song.return_tracks):
                    row = self._track_row(track, None)
                    row["return_track"] = self._return_track_label(i)
                    rows.append(row)
            if include_master:
                rows.append(self._track_row(self._song.master_track, None))
            return {"tracks": rows}
        except Exception as e:
            self.log_message("Error listing tracks: " + str(e))
            raise

    def _create_clip(self, track_index, clip_index, length):
        """Create a new MIDI clip in the specified track and clip slot"""
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")
            
            track = self._song.tracks[track_index]
            
            if clip_index < 0 or clip_index >= len(track.clip_slots):
                raise IndexError("Clip index out of range")
            
            clip_slot = track.clip_slots[clip_index]
            
            # Check if the clip slot already has a clip
            if clip_slot.has_clip:
                raise Exception("Clip slot already has a clip")
            
            # Create the clip
            clip_slot.create_clip(length)
            
            result = {
                "name": clip_slot.clip.name,
                "length": clip_slot.clip.length
            }
            return result
        except Exception as e:
            self.log_message("Error creating clip: " + str(e))
            raise
    
    def _add_notes_to_clip(self, track_index, clip_index, notes):
        """Add MIDI notes to a clip"""
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")
            
            track = self._song.tracks[track_index]
            
            if clip_index < 0 or clip_index >= len(track.clip_slots):
                raise IndexError("Clip index out of range")
            
            clip_slot = track.clip_slots[clip_index]
            
            if not clip_slot.has_clip:
                raise Exception("No clip in slot")
            
            clip = clip_slot.clip
            
            # Convert note data to Live's format
            live_notes = []
            for note in notes:
                pitch = note.get("pitch", 60)
                start_time = note.get("start_time", 0.0)
                duration = note.get("duration", 0.25)
                velocity = note.get("velocity", 100)
                mute = note.get("mute", False)
                
                live_notes.append((pitch, start_time, duration, velocity, mute))
            
            # Add the notes
            clip.set_notes(tuple(live_notes))
            
            result = {
                "note_count": len(notes)
            }
            return result
        except Exception as e:
            self.log_message("Error adding notes to clip: " + str(e))
            raise
    
    def _set_clip_name(self, track_index, clip_index, name):
        """Set the name of a clip"""
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")
            
            track = self._song.tracks[track_index]
            
            if clip_index < 0 or clip_index >= len(track.clip_slots):
                raise IndexError("Clip index out of range")
            
            clip_slot = track.clip_slots[clip_index]
            
            if not clip_slot.has_clip:
                raise Exception("No clip in slot")
            
            clip = clip_slot.clip
            clip.name = name
            
            result = {
                "name": clip.name
            }
            return result
        except Exception as e:
            self.log_message("Error setting clip name: " + str(e))
            raise
    
    def _set_tempo(self, tempo):
        """Set the tempo of the session"""
        try:
            self._song.tempo = tempo
            
            result = {
                "tempo": self._song.tempo
            }
            return result
        except Exception as e:
            self.log_message("Error setting tempo: " + str(e))
            raise
    
    def _fire_clip(self, track_index, clip_index):
        """Fire a clip"""
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")
            
            track = self._song.tracks[track_index]
            
            if clip_index < 0 or clip_index >= len(track.clip_slots):
                raise IndexError("Clip index out of range")
            
            clip_slot = track.clip_slots[clip_index]
            
            if not clip_slot.has_clip:
                raise Exception("No clip in slot")
            
            clip_slot.fire()
            
            result = {
                "fired": True
            }
            return result
        except Exception as e:
            self.log_message("Error firing clip: " + str(e))
            raise
    
    def _stop_clip(self, track_index, clip_index):
        """Stop a clip"""
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")
            
            track = self._song.tracks[track_index]
            
            if clip_index < 0 or clip_index >= len(track.clip_slots):
                raise IndexError("Clip index out of range")
            
            clip_slot = track.clip_slots[clip_index]
            
            clip_slot.stop()
            
            result = {
                "stopped": True
            }
            return result
        except Exception as e:
            self.log_message("Error stopping clip: " + str(e))
            raise
    
    
    def _start_playback(self):
        """Start playing the session"""
        try:
            self._song.start_playing()
            
            result = {
                "playing": self._song.is_playing
            }
            return result
        except Exception as e:
            self.log_message("Error starting playback: " + str(e))
            raise
    
    def _stop_playback(self):
        """Stop playing the session"""
        try:
            self._song.stop_playing()
            
            result = {
                "playing": self._song.is_playing
            }
            return result
        except Exception as e:
            self.log_message("Error stopping playback: " + str(e))
            raise

    # Browser helper methods

    def _normalize_browser_category_name(self, category_name):
        """Normalize browser category names for robust matching."""
        try:
            normalized = (category_name or "").strip().lower()
            normalized = normalized.replace("-", "_").replace(" ", "_")
            while "__" in normalized:
                normalized = normalized.replace("__", "_")
            normalized = normalized.strip("_")

            # Canonical category aliases
            alias_map = {
                "instrument": "instruments",
                "sound": "sounds",
                "drum": "drums",
                "audioeffects": "audio_effects",
                "audio_fx": "audio_effects",
                "audiofx": "audio_effects",
                "midieffects": "midi_effects",
                "midi_fx": "midi_effects",
                "midifx": "midi_effects",
                "plugin": "plugins",
                "vst": "plugins",
                "vst2": "plugins",
                "vst3": "plugins",
                "au": "plugins",
            }

            if normalized in alias_map:
                return alias_map[normalized]

            compact = normalized.replace("_", "")
            if compact in alias_map:
                return alias_map[compact]

            return normalized
        except Exception:
            return (category_name or "").strip().lower()

    def _split_browser_path(self, path):
        """Split a browser path into normalized path parts."""
        if not path:
            return []
        return [part.strip() for part in path.split("/") if part and part.strip()]

    def _resolve_browser_root_category(self, browser, root_category, browser_attrs=None):
        """Resolve a root browser category or Places folder to the corresponding browser item."""
        normalized_root = self._normalize_browser_category_name(root_category)

        standard_roots = {
            "instruments": "instruments",
            "sounds": "sounds",
            "drums": "drums",
            "audio_effects": "audio_effects",
            "midi_effects": "midi_effects",
            "plugins": "plugins",
        }

        attr_name = standard_roots.get(normalized_root)
        if attr_name and hasattr(browser, attr_name):
            return getattr(browser, attr_name), attr_name

        attrs = browser_attrs if browser_attrs is not None else [a for a in dir(browser) if not a.startswith('_')]
        for attr in attrs:
            if attr == "user_folders":
                continue
            if self._normalize_browser_category_name(attr) == normalized_root:
                try:
                    return getattr(browser, attr), attr
                except Exception as e:
                    self.log_message("Error accessing browser attribute {0}: {1}".format(attr, str(e)))

        folder, label = self._resolve_places_listing_folder(browser, root_category)
        if folder is not None:
            return folder, label

        return None, normalized_root

    def _resolve_browser_path_root(self, browser, path_parts, browser_attrs=None):
        """Resolve a browser path's root; return (item, root label, remaining parts).

        "Places/<folder name>" always names a user-added Places folder; any
        other first part goes through _resolve_browser_root_category.
        """
        if len(path_parts) > 1 and path_parts[0].lower() == "places":
            folder, label = self._resolve_places_listing_folder(browser, path_parts[1])
            return folder, "Places/" + (label or path_parts[1]), path_parts[2:]
        item, root = self._resolve_browser_root_category(browser, path_parts[0], browser_attrs)
        return item, root, path_parts[1:]
    
    def _get_browser_item(self, uri, path):
        """Get a browser item by URI or path"""
        try:
            # Access the application's browser instance instead of creating a new one
            app = self.application()
            if not app:
                raise RuntimeError("Could not access Live application")
                
            result = {
                "uri": uri,
                "path": path,
                "found": False
            }
            
            # Try to find by URI first if provided
            if uri:
                item = self._find_browser_item_by_uri(app.browser, uri)
                if item:
                    result["found"] = True
                    result["item"] = {
                        "name": item.name,
                        "is_folder": item.is_folder,
                        "is_device": item.is_device,
                        "is_loadable": item.is_loadable,
                        "uri": item.uri
                    }
                    return result
            
            # If URI not provided or not found, try by path
            if path:
                # Parse the path and navigate to the specified item
                path_parts = self._split_browser_path(path)
                if not path_parts:
                    result["error"] = "Invalid path"
                    return result
                
                # Determine the root based on the first part
                current_item, _, remaining_parts = self._resolve_browser_path_root(
                    app.browser, path_parts
                )
                if current_item is None:
                    # Default to instruments if not specified
                    current_item = app.browser.instruments
                    # Don't skip the first part in this case
                    remaining_parts = path_parts
                
                # Navigate through the path
                for part in remaining_parts:
                    found = False
                    for child in current_item.children:
                        if child.name.lower() == part.lower():
                            current_item = child
                            found = True
                            break
                    
                    if not found:
                        result["error"] = "Path part '{0}' not found".format(part)
                        return result
                
                # Found the item
                result["found"] = True
                result["item"] = {
                    "name": current_item.name,
                    "is_folder": current_item.is_folder,
                    "is_device": current_item.is_device,
                    "is_loadable": current_item.is_loadable,
                    "uri": current_item.uri
                }
            
            return result
        except Exception as e:
            self.log_message("Error getting browser item: " + str(e))
            self.log_message(traceback.format_exc())
            raise   
    
    
    
    # Built-in browser category attribute names, searched first on URI lookup.
    _BUILTIN_BROWSER_CATEGORIES = (
        "instruments",
        "sounds",
        "drums",
        "audio_effects",
        "midi_effects",
        "plugins",
    )
    # Audio file extensions Live's browser marks loadable.
    _AUDIO_FILE_EXTENSIONS = (
        ".wav", ".aif", ".aiff", ".flac", ".mp3", ".ogg",
        ".m4a", ".aac", ".caf", ".rex", ".rx2", ".sd2",
    )
    # Built-in entries under Places in Live's Browser Sidebar, before user folders.
    _PLACES_SIDEBAR_BUILTINS = (
        "packs", "splice", "cloud", "push", "user library", "current project",
    )
    _PLACES_ROOT_SIDEBAR_LABELS = {
        "user_library": "User Library",
        "current_project": "Current Project",
        "packs": "Packs",
    }

    _MIDI_CLIP_FILE_EXTENSIONS = (".mid", ".midi")
    _LIVE_CLIP_FILE_EXTENSIONS = (".alc",)
    # Per clip file kind, the name used in replies.
    _CLIP_FILE_LABELS = {"audio": "audio file", "midi": "MIDI file", "live_clip": "Live Clip"}

    def _clip_file_kind(self, item):
        """'audio', 'midi' or 'live_clip' for an audio, MIDI or Live Clip file item, else None."""
        if getattr(item, "is_device", False):
            return None
        name = (getattr(item, "name", "") or "").strip().lower()
        if name.endswith(self._AUDIO_FILE_EXTENSIONS):
            return "audio"
        if name.endswith(self._MIDI_CLIP_FILE_EXTENSIONS):
            return "midi"
        if name.endswith(self._LIVE_CLIP_FILE_EXTENSIONS):
            return "live_clip"
        return None

    def _same_live_object(self, a, b):
        """Whether *a* and *b* refer to the same Live object, treating invalid handles as unequal."""
        if a is b:
            return True
        try:
            return bool(a == b)
        except Exception:
            return False

    def _pick_empty_clip_slot(self, track, label, item_name):
        """Return (slot_index, slot) of an empty Session clip slot on *track*, or raise."""
        clip_slots = list(getattr(track, "clip_slots", None) or [])
        if not clip_slots:
            raise ValueError(
                "Cannot load {0} '{1}' onto track '{2}': "
                "the track has no session clip slots".format(label, item_name, track.name)
            )
        highlighted = getattr(self._song.view, "highlighted_clip_slot", None)
        if highlighted is not None:
            for idx, slot in enumerate(clip_slots):
                if self._same_live_object(slot, highlighted):
                    if not getattr(slot, "has_clip", False):
                        return idx, slot
                    break
        for idx, slot in enumerate(clip_slots):
            if not getattr(slot, "has_clip", False):
                return idx, slot
        raise ValueError(
            "Cannot load {0} '{1}' onto track '{2}': "
            "no empty session clip slot is available".format(label, item_name, track.name)
        )

    def _new_track_indices(self, before_tracks):
        """Indices in the Set's tracks now of tracks missing from *before_tracks*."""
        return [
            i for i, t in enumerate(self._song.tracks)
            if not any(self._same_live_object(t, old) for old in before_tracks)
        ]

    def _track_arrangement_clips(self, track):
        """A track's Arrangement clips; group tracks have none."""
        if getattr(track, "is_foldable", False):
            return []
        return list(getattr(track, "arrangement_clips", None) or [])

    def _candidate_clip_slots(self, track, slot_index, slot, before_filled_slots):
        """Yield the highlighted slot first, then any other slot not filled before loading."""
        yield slot_index, slot
        try:
            clip_slots = list(getattr(track, "clip_slots", None) or [])
        except Exception:
            return
        for i, candidate in enumerate(clip_slots):
            if i not in before_filled_slots and (i != slot_index or candidate is not slot):
                yield i, candidate

    def _new_clip_fields(self, track, before_arrangement, item_name, slots=None):
        """Name and location of a clip on *track* that is in *slots* or new to its Arrangement."""
        if slots is None:
            try:
                slots = enumerate(list(getattr(track, "clip_slots", None) or []))
            except Exception:
                slots = ()
        for slot_index, slot in slots:
            try:
                if not getattr(slot, "has_clip", False):
                    continue
                clip = getattr(slot, "clip", None)
                fields = {
                    "clip_name": getattr(clip, "name", None) or item_name,
                    "clip_slot": slot_index,
                }
                if getattr(clip, "is_audio_clip", False):
                    fields["file_path"] = getattr(clip, "file_path", None)
                return fields
            except Exception:
                continue
        try:
            arrangement_clips = self._track_arrangement_clips(track)
        except Exception:
            arrangement_clips = []
        for clip in arrangement_clips:
            if not any(self._same_live_object(clip, old) for old in before_arrangement):
                try:
                    fields = {
                        "clip_name": getattr(clip, "name", None) or item_name,
                        "arrangement_start": getattr(clip, "start_time", 0.0),
                        "signature_numerator": getattr(self._song, "signature_numerator", 4),
                        "signature_denominator": getattr(self._song, "signature_denominator", 4),
                    }
                    if getattr(clip, "is_audio_clip", False):
                        fields["file_path"] = getattr(clip, "file_path", None)
                    return fields
                except Exception:
                    continue
        return None

    def _load_clip_file(self, app, track, track_index, item, item_uri, label):
        """Load a clip file with an empty Session slot on *track* highlighted.

        Live puts the clip in that slot (never over an existing clip), in
        another empty slot or the track's Arrangement, or on a new track; the
        result says which.
        """
        item_name = getattr(item, "name", "") or ""
        before_track_name = track.name
        slot_index, slot = self._pick_empty_clip_slot(track, label, item_name)
        before_tracks = list(self._song.tracks)
        before_filled_slots = set(
            i for i, s in enumerate(getattr(track, "clip_slots", None) or [])
            if getattr(s, "has_clip", False)
        )
        before_arrangement = self._track_arrangement_clips(track)
        self._song.view.selected_track = track
        self._song.view.highlighted_clip_slot = slot
        self._load_with_session_view(app, item)
        try:
            track_name = track.name
        except Exception:
            track_name = before_track_name
        result = {
            "loaded": True,
            "created": "clip",
            "item_name": item_name,
            "track_name": track_name,
            "track_index": track_index,
            "uri": item_uri,
        }
        if label == self._CLIP_FILE_LABELS["audio"]:
            result["is_audio_file"] = True
        placed = self._new_clip_fields(
            track,
            before_arrangement,
            item_name,
            self._candidate_clip_slots(track, slot_index, slot, before_filled_slots),
        )
        if placed:
            result.update(placed)
            return result
        added = self._new_track_indices(before_tracks)
        tracks = list(self._song.tracks)
        for idx in added:
            placed = self._new_clip_fields(tracks[idx], (), item_name)
            if placed:
                result.update(placed)
                result.update({
                    "created": "track",
                    "track_index": idx,
                    "track_name": tracks[idx].name,
                    "requested_track_index": track_index,
                })
                return result
        if added:
            raise RuntimeError(
                "Live created track {0} ('{1}') for {2} '{3}' but it holds no clip".format(
                    added[0] + 1, tracks[added[0]].name, label, item_name
                )
            )
        raise RuntimeError(
            "Nothing was loaded: Live did not place {0} '{1}' into clip slot {2} on "
            "track '{3}' or on a new track".format(label, item_name, slot_index + 1, track_name)
        )

    def _simpler_holds_file(self, device, file_name):
        """Whether *device* is a Simpler holding the audio file named *file_name*."""
        if getattr(device, "class_name", None) != "OriginalSimpler":
            return False
        sample_path = getattr(getattr(device, "sample", None), "file_path", None)
        if sample_path:
            return str(sample_path).replace("\\", "/").rsplit("/", 1)[-1] == file_name
        return getattr(device, "name", None) == file_name.rsplit(".", 1)[0]

    def _load_with_session_view(self, app, item):
        """Run browser.load_item(item) with Session view active so clip/Simpler drops take."""
        app_view = getattr(app, "view", None)
        restore_arranger = False
        if app_view is not None and hasattr(app_view, "is_view_visible") and hasattr(app_view, "show_view"):
            try:
                if app_view.is_view_visible("Arranger"):
                    app_view.show_view("Session")
                    restore_arranger = True
            except Exception as e:
                self.log_message("Could not switch view before load_item: {0}".format(str(e)))
        try:
            app.browser.load_item(item)
        finally:
            if restore_arranger:
                try:
                    app_view.show_view("Arranger")
                except Exception as e:
                    self.log_message("Could not restore Arranger view after load_item: {0}".format(str(e)))

    def _load_browser_item(self, track_index, item_uri):
        """Load a browser item onto a track by its URI.

        Audio files on audio tracks, MIDI files (refused on audio tracks) and
        Live Clips load with an empty Session slot on the track highlighted,
        never over an existing clip; Live may put the clip in that slot, in
        another empty slot, in the track's Arrangement, or on a new track, and
        the result names where it went. Audio files on MIDI tracks load as
        Simpler.
        """
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")

            track = self._song.tracks[track_index]

            app = self.application()
            if not app:
                raise RuntimeError("Could not access Live application")
            if not getattr(app, "browser", None):
                raise RuntimeError("Browser is not available in the Live application")

            item = self._find_browser_item_by_uri(app.browser, item_uri)
            if not item:
                raise ValueError("Browser item with URI '{0}' not found".format(item_uri))

            item_name = getattr(item, "name", "") or ""
            if item_name.strip().lower().endswith(".als"):
                raise ValueError(
                    "'{0}' is a Live Set (.als); use list_set_tracks and load_set_track "
                    "to import a track from it".format(item_name)
                )
            if getattr(item, "is_folder", False) or not getattr(item, "is_loadable", True):
                raise ValueError(
                    "Browser item '{0}' is {1} and cannot be loaded".format(
                        item_name,
                        "a folder" if getattr(item, "is_folder", False) else "not loadable",
                    )
                )

            kind = self._clip_file_kind(item)
            if kind == "midi" and getattr(track, "has_audio_input", False) and not getattr(track, "has_midi_input", False):
                raise ValueError(
                    "Cannot load MIDI file '{0}' onto audio track '{1}': choose a MIDI track".format(
                        item_name, track.name
                    )
                )
            if kind in ("midi", "live_clip"):
                return self._load_clip_file(
                    app, track, track_index, item, item_uri, self._CLIP_FILE_LABELS[kind]
                )
            if kind == "audio":
                is_group = bool(getattr(track, "is_foldable", False))
                has_audio = bool(getattr(track, "has_audio_input", False)) and not is_group
                has_midi = bool(getattr(track, "has_midi_input", False)) and not is_group
                if not (has_audio or has_midi):
                    raise ValueError(
                        "Cannot load audio file '{0}' onto {1} track '{2}': "
                        "audio files need an audio or MIDI track".format(
                            item_name, "group" if is_group else "non-MIDI, non-audio", track.name
                        )
                    )
                if has_audio:
                    return self._load_clip_file(
                        app, track, track_index, item, item_uri, self._CLIP_FILE_LABELS[kind]
                    )

                before_ids = self._device_ids(track)
                self._song.view.selected_track = track
                self._load_with_session_view(app, item)
                after_ids = self._device_ids(track)
                if after_ids != before_ids:
                    added = self._added_device_indices(before_ids, after_ids)
                else:
                    added = [
                        i for i, device in enumerate(track.devices)
                        if self._simpler_holds_file(device, item_name)
                    ][:1]
                if not after_ids or not added:
                    raise ValueError(
                        "Cannot load audio file '{0}' onto MIDI track '{1}': "
                        "Live's API did not place a clip or device on the track".format(
                            item_name, track.name
                        )
                    )
                return {
                    "loaded": True,
                    "is_audio_file": True,
                    "created": "device",
                    "item_name": item_name,
                    "device_name": after_ids[added[0]][0],
                    "device_index": added[0],
                    "new_devices": [after_ids[i][0] for i in added],
                    "devices_after": [name for name, _ in after_ids],
                    "track_name": track.name,
                    "track_index": track_index,
                    "uri": item_uri,
                }

            before_ids = self._device_ids(track)
            self._song.view.selected_track = track
            app.browser.load_item(item)

            result = {
                "loaded": True,
                "item_name": item.name,
                "track_name": track.name,
                "uri": item_uri
            }
            after_ids = self._device_ids(track)
            if after_ids:
                result["devices_after"] = [name for name, _ in after_ids]
                if after_ids != before_ids:
                    added = self._added_device_indices(before_ids, after_ids)
                    result["created"] = "device"
                    result["device_name"] = after_ids[added[0]][0]
                    result["device_index"] = added[0]
                    result["new_devices"] = [after_ids[i][0] for i in added]
            return result
        except Exception as e:
            self.log_message("Error loading browser item: {0}".format(str(e)))
            self.log_message(traceback.format_exc())
            raise
    
    # Load a device, preset or rack by its file path in the browser

    # Extensions Live may show on a browser file; a path may leave them off.
    _DEVICE_FILE_EXTENSIONS = (".amxd", ".adv", ".adg", ".adm")
    # Names a path's first part may use for a Places root, normalized.
    _BROWSER_ROOT_NAMES = {
        "user library": "user_library",
        "current project": "current_project",
        "packs": "packs",
    }
    # How many sibling names an error lists.
    _BROWSER_LISTING_LIMIT = 10
    # query: URI prefixes Live uses for items under a Places root, with that root's name.
    _PLACES_QUERY_URI_ROOTS = (
        ("query:UserLibrary", "user library"),
        ("query:CurrentProject", "current project"),
        ("query:LivePacks", "packs"),
    )

    def _without_device_extension(self, name):
        """A browser name, lower-cased, without a device file extension."""
        lowered = name.strip().lower()
        for extension in self._DEVICE_FILE_EXTENSIONS:
            if lowered.endswith(extension):
                return lowered[:-len(extension)]
        return lowered

    def _find_browser_child(self, parent, part):
        """The child of a browser item that a path part names, or None.

        An exact name wins; otherwise names match with the device file
        extension left off on either side. Raises ValueError when that is
        ambiguous, so 'Pad' never silently picks between Pad.adv and Pad.adg.
        """
        children = list(parent.children)
        wanted = part.strip().lower()
        for child in children:
            if child.name.strip().lower() == wanted:
                return child
        bare = self._without_device_extension(part)
        if bare != wanted:
            matches = [c for c in children if c.name.strip().lower() == bare]
        else:
            matches = [c for c in children if self._without_device_extension(c.name) == bare]
        if len(matches) > 1:
            raise ValueError("Path part '{0}' matches several items in '{1}': {2}. "
                             "Include the file extension.".format(
                                 part, parent.name, ", ".join(c.name for c in matches)))
        return matches[0] if matches else None

    def _describe_browser_children(self, parent):
        """The first few child names of a browser item, for error messages."""
        names = [c.name for c in list(parent.children)]
        shown = ", ".join(names[:self._BROWSER_LISTING_LIMIT]) or "nothing"
        if len(names) > self._BROWSER_LISTING_LIMIT:
            shown += ", ... ({0} in all)".format(len(names))
        return shown

    def _browser_user_folders(self, browser):
        """Return (folder, name) pairs for folders added to Live's Places."""
        try:
            folders = list(getattr(browser, "user_folders", None) or [])
        except Exception as e:
            self.log_message("Error accessing browser user_folders: {0}".format(str(e)))
            return []
        result = []
        for folder in folders:
            name = getattr(folder, "name", None)
            if name and name.strip():
                result.append((folder, name))
        return result

    def _resolve_places_root_attr(self, browser, name):
        """Resolve a built-in Places root ('User Library', 'Current Project', 'Packs')."""
        first = (name or "").strip().lower().replace("_", " ").replace("-", " ")
        first = " ".join(first.split())
        attr = self._BROWSER_ROOT_NAMES.get(first)
        if attr is not None:
            try:
                item = getattr(browser, attr, None)
            except Exception as e:
                self.log_message("Error accessing browser attribute {0}: {1}".format(attr, str(e)))
                return None, None
            if item is not None:
                return item, attr
        return None, None

    def _resolve_places_user_folder(self, browser, name):
        """Find a user-added Places folder by name (case-insensitive)."""
        wanted = (name or "").strip().lower()
        for folder, folder_name in self._browser_user_folders(browser):
            if folder_name.strip().lower() == wanted:
                return folder
        return None

    def _places_folder_labels(self, browser):
        """Return (folder, label) pairs giving each user-added Places folder a unique label.

        A unique name is its own label. Folders sharing a name are labeled
        "<name> (k)", k = 1, 2, ... in Places order, skipping any label that
        equals another folder's literal name.
        """
        folders = self._browser_user_folders(browser)
        literal = [name.strip().lower() for _, name in folders]
        counts = {}
        for key in literal:
            counts[key] = counts.get(key, 0) + 1
        next_k = {}
        labeled = []
        for (folder, name), key in zip(folders, literal):
            if counts[key] == 1:
                labeled.append((folder, name))
                continue
            k = next_k.get(key, 1)
            while "{0} ({1})".format(key, k) in counts:
                k += 1
            next_k[key] = k + 1
            labeled.append((folder, "{0} ({1})".format(name, k)))
        return labeled

    def _resolve_places_listing_folder(self, browser, name):
        """Resolve a Places folder label for the listing tools; return (folder, label).

        Raises ValueError when the name is shared by several folders.
        """
        wanted = (name or "").strip().lower()
        labeled = self._places_folder_labels(browser)
        for folder, label in labeled:
            if label.strip().lower() == wanted:
                return folder, label
        shared = ["Places/" + label for folder, label in labeled
                  if folder.name.strip().lower() == wanted]
        if shared:
            raise ValueError("Several Places folders are named '{0}'; use one of: {1}".format(
                name, ", ".join(shared)))
        return None, None

    def _available_browser_roots(self, browser, browser_attrs):
        """List available browser category attributes and "Places/<label>" folder paths."""
        available = [attr for attr in browser_attrs if attr != "user_folders"]
        for _, label in self._places_folder_labels(browser):
            available.append("Places/" + label)
        return available

    def _browser_file_root(self, browser, parts):
        """Pick the browser root a file path starts in.

        Returns (root_item, remaining_parts). A first part naming a Places root
        ('User Library', 'Current Project', 'Packs') or a folder the user added
        to Live's Places starts there; anything else is relative to the User
        Library, which is where saved presets and devices live.
        """
        item, _ = self._resolve_places_root_attr(browser, parts[0])
        if item is not None:
            return item, parts[1:]
        user_library = getattr(browser, "user_library", None)
        if user_library is not None and self._find_browser_child(user_library, parts[0]):
            return user_library, parts
        folder = self._resolve_places_user_folder(browser, parts[0])
        if folder is not None:
            return folder, parts[1:]
        if user_library is None:
            raise ValueError("The browser has no User Library")
        return user_library, parts

    def _find_browser_file(self, browser, path):
        """Walk the browser by name to the item a file path names."""
        parts = self._split_browser_path(path)
        if not parts:
            raise ValueError("path is empty")
        if any(part in (".", "..") for part in parts):
            raise ValueError("path must not contain '.' or '..': {0}".format(path))
        item, rest = self._browser_file_root(browser, parts)
        if not rest:
            raise ValueError("'{0}' is a browser location, not a file; add the path of a "
                             "device, preset or rack inside it".format(parts[0]))
        for part in rest:
            child = self._find_browser_child(item, part)
            if child is None:
                raise ValueError("Path part '{0}' not found in '{1}'. It holds: {2}".format(
                    part, item.name, self._describe_browser_children(item)))
            item = child
        return item

    def _device_ids(self, track):
        """(name, class) of each device on a track, read now.

        Read before and after a load rather than keeping device objects: Live
        raises when a replaced device's object is touched, and when two device
        objects of different kinds are compared with ==.
        """
        return [(d.name, d.class_name) for d in track.devices]

    def _added_device_indices(self, before_ids, after_ids):
        """Indices in *after_ids* of the devices a load added to a track.

        A load usually inserts one device, but an instrument loaded onto a
        track that already has one replaces it, so the count can stay the same.
        """
        if not before_ids:
            return list(range(len(after_ids)))
        changed = [i for i, ident in enumerate(after_ids)
                   if i >= len(before_ids) or ident != before_ids[i]]
        if len(after_ids) == len(before_ids) + 1:
            # One inserted device shifts the ones after it; it is the first change.
            return changed[:1]
        # A replacement; an identical device loaded over itself changes nothing
        # to compare, so the devices that are there now are the loaded ones.
        return changed or list(range(len(after_ids)))

    def _load_device_from_path(self, track_index, path):
        """Load the device, preset or rack at a browser file path onto a track."""
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")
            track = self._song.tracks[track_index]

            app = self.application()
            browser = app.browser if app else None
            if not browser:
                raise RuntimeError("Browser is not available")

            item = self._find_browser_file(browser, path)
            if item.is_folder or not item.is_loadable:
                raise ValueError("'{0}' is {1}, not something that can be loaded".format(
                    item.name, "a folder" if item.is_folder else "not loadable"))

            before_ids = self._device_ids(track)
            self._song.view.selected_track = track
            browser.load_item(item)

            after = list(track.devices)
            added = self._added_device_indices(before_ids, self._device_ids(track))
            if not added:
                raise RuntimeError(
                    "Live loaded '{0}' but no new device appeared on track '{1}'".format(
                        item.name, track.name))
            device = after[added[0]]
            return {
                "loaded": True,
                "item_name": item.name,
                "uri": item.uri,
                "track_name": track.name,
                "device_name": device.name,
                "device_index": added[0],
                "devices_added": len(added),
            }
        except Exception as e:
            self.log_message("Error loading device from path: {0}".format(str(e)))
            self.log_message(traceback.format_exc())
            raise

    def _is_browser_object(self, obj):
        """Whether *obj* is Live's root Browser container rather than a BrowserItem."""
        names = set(dir(obj))
        if "instruments" in names or "user_folders" in names:
            return True
        return any(attr in names for attr in self._BROWSER_ROOT_NAMES.values())

    def _browser_uri_roots(self, browser, uri):
        """Browser roots searched for a URI.

        The roots the URI names come first: for a userfolder: URI the Places
        folders whose URI begins it, and for a User Library, Current Project or
        Packs query: URI that root. Built-in categories, Places, then other
        browser roots follow.
        """
        named = []
        builtin = []
        places = []
        others = []
        seen_ids = set()

        def add(group, item):
            if item is not None and id(item) not in seen_ids:
                seen_ids.add(id(item))
                group.append(item)

        places_roots = {
            root_name: self._resolve_places_root_attr(browser, root_name)[0]
            for root_name in ("user library", "current project", "packs")
        }
        folders = [folder for folder, _ in self._browser_user_folders(browser)]

        uri_text = str(uri or "")
        if uri_text.startswith("userfolder:"):
            for folder in folders:
                folder_uri = getattr(folder, "uri", None)
                if folder_uri and uri_text.startswith(folder_uri):
                    add(named, folder)
        for prefix, root_name in self._PLACES_QUERY_URI_ROOTS:
            if uri_text.startswith(prefix):
                add(named, places_roots[root_name])

        for attr in self._BUILTIN_BROWSER_CATEGORIES:
            try:
                add(builtin, getattr(browser, attr, None))
            except Exception as e:
                self.log_message("Error accessing browser attribute {0}: {1}".format(attr, str(e)))

        ordered_places = (
            [places_roots["user library"], places_roots["current project"]]
            + folders
            + [places_roots["packs"]]
        )
        for item in ordered_places:
            add(places, item)

        skip = (
            set(self._BUILTIN_BROWSER_CATEGORIES)
            | set(self._BROWSER_ROOT_NAMES.values())
            | {"user_folders"}
        )
        for attr in [a for a in dir(browser) if not a.startswith("_") and a not in skip]:
            try:
                candidate = getattr(browser, attr, None)
            except Exception as e:
                self.log_message("Error accessing browser attribute {0}: {1}".format(attr, str(e)))
                continue
            if candidate is not None and not callable(candidate) and (
                hasattr(candidate, "children") or hasattr(candidate, "uri")
            ):
                add(others, candidate)

        return named + builtin + places + others

    def _find_browser_item_by_uri(self, browser_or_item, uri, max_depth=10, current_depth=0):
        """Find a browser item by its URI across categories, Places roots and Places folders."""
        if not uri or browser_or_item is None:
            return None
        try:
            is_root_browser = current_depth == 0 and self._is_browser_object(browser_or_item)
            if not is_root_browser and hasattr(browser_or_item, 'uri') and browser_or_item.uri == uri:
                return browser_or_item

            if current_depth >= max_depth:
                return None

            if is_root_browser:
                for category in self._browser_uri_roots(browser_or_item, uri):
                    item = self._find_browser_item_by_uri(category, uri, max_depth, current_depth + 1)
                    if item:
                        return item
                return None

            if hasattr(browser_or_item, 'children') and browser_or_item.children:
                for child in browser_or_item.children:
                    item = self._find_browser_item_by_uri(child, uri, max_depth, current_depth + 1)
                    if item:
                        return item

            return None
        except Exception as e:
            self.log_message("Error finding browser item by URI: {0}".format(str(e)))
            return None

    # Listing and importing tracks from another Live Set (.als)

    def _same_browser_item(self, a, b):
        """Whether *a* and *b* refer to the same BrowserItem across Boost.Python wrappers."""
        if a is b:
            return True
        try:
            if a == b:
                return True
        except Exception:
            pass
        uri_a = getattr(a, "uri", None)
        uri_b = getattr(b, "uri", None)
        return bool(uri_a and uri_b and uri_a == uri_b)

    def _places_sidebar_target(self, browser, target_folder):
        """Return (section, sidebar_name, occurrence) for a user-added Places folder."""
        raw_name = (getattr(target_folder, "name", "") or "").strip()
        wanted = raw_name.lower()
        occurrence = 1 if wanted in self._PLACES_SIDEBAR_BUILTINS else 0
        for folder, folder_name in self._browser_user_folders(browser):
            if self._same_browser_item(folder, target_folder):
                break
            if folder_name.strip().lower() == wanted:
                occurrence += 1
        return "places", raw_name, occurrence

    def _resolve_set_als(self, browser, als_path):
        """Resolve *als_path* to (als_item, browser_target) using the Places path helpers."""
        parts = self._split_browser_path(als_path)
        if not parts:
            raise ValueError("als_path is empty")
        if any(part in (".", "..") for part in parts):
            raise ValueError("als_path must not contain '.' or '..': {0}".format(als_path))

        browser_attrs = [attr for attr in dir(browser) if not attr.startswith("_")]
        if len(parts) > 1 and parts[0].lower() == "places":
            root_item, label = self._resolve_places_listing_folder(browser, parts[1])
            if root_item is None:
                raise ValueError("Unknown or unavailable category: Places/{0}".format(parts[1]))
            remaining_parts = parts[2:]
            section, sidebar_name, occurrence = self._places_sidebar_target(browser, root_item)
        else:
            places_root, places_attr = self._resolve_places_root_attr(browser, parts[0])
            if places_root is not None:
                root_item = places_root
                remaining_parts = parts[1:]
                section = "places"
                sidebar_name = self._PLACES_ROOT_SIDEBAR_LABELS[places_attr]
                occurrence = 0
            else:
                root_item, resolved_root = self._resolve_browser_root_category(
                    browser, parts[0], browser_attrs
                )
                if root_item is None:
                    raise ValueError("Unknown or unavailable category: {0}".format(resolved_root))
                remaining_parts = parts[1:]
                if any(
                    self._same_browser_item(f, root_item)
                    for f, _ in self._browser_user_folders(browser)
                ):
                    section, sidebar_name, occurrence = self._places_sidebar_target(browser, root_item)
                else:
                    section = "library"
                    sidebar_name = getattr(root_item, "name", None) or resolved_root
                    occurrence = 0

        if not remaining_parts:
            raise ValueError("'{0}' is a browser location, not a Live Set (.als)".format(als_path))

        current_item = root_item
        content_path = []
        for part in remaining_parts:
            if not hasattr(current_item, "children"):
                raise ValueError(
                    "Item '{0}' has no children".format(getattr(current_item, "name", part))
                )
            children = list(current_item.children)
            wanted = part.strip().lower()
            match = None
            for child in children:
                cname = (getattr(child, "name", "") or "").strip()
                if cname.lower() == wanted:
                    match = child
                    break
            if match is None:
                raise ValueError(
                    "Path part '{0}' not found in '{1}'. It holds: {2}".format(
                        part,
                        getattr(current_item, "name", ""),
                        self._describe_browser_children(current_item),
                    )
                )
            current_item = match
            content_path.append(current_item.name)

        als_name = (getattr(current_item, "name", "") or "").strip()
        if not als_name.lower().endswith(".als"):
            raise ValueError("'{0}' is not a Live Set (.als)".format(als_name or als_path))

        browser_target = {
            "sidebar_section": section,
            "sidebar_name": sidebar_name,
            "sidebar_occurrence": occurrence,
            "content_path": content_path,
        }
        return current_item, browser_target

    def _als_track_items(self, als_item):
        """Return track BrowserItems inside an .als when Live's Python API exposes them."""
        raw = list(getattr(als_item, "children", None) or [])
        if not raw and "iter_children" in dir(als_item):
            try:
                raw = list(getattr(als_item, "iter_children", None) or [])
            except Exception:
                raw = []
        if raw and (getattr(raw[-1], "name", "") or "").strip().lower() == "grooves":
            raw = raw[:-1]
        return raw

    def _match_als_track_item(self, track_items, track_name, als_name):
        """Find the one track item named *track_name* inside *als_name*."""
        wanted = (track_name or "").strip()
        if not wanted:
            raise ValueError("track_name is required")
        exact = [it for it in track_items if (getattr(it, "name", "") or "").strip() == wanted]
        if len(exact) == 1:
            return exact[0]
        if len(exact) > 1:
            raise ValueError(
                "Multiple tracks named '{0}' in '{1}'".format(wanted, als_name)
            )
        available = ", ".join(getattr(it, "name", "") for it in track_items) or "none"
        raise ValueError(
            "Track '{0}' not found in '{1}'. Available tracks: {2}".format(
                wanted, als_name, available
            )
        )

    def _imported_track_summary(self, track, track_index):
        """Summarize an imported track's devices and clips."""
        devices = [d.name for d in getattr(track, "devices", None) or []]
        arr_clips = [
            {
                "name": getattr(clip, "name", ""),
                "start_time": getattr(clip, "start_time", 0.0),
                "end_time": getattr(clip, "end_time", 0.0),
                "is_audio": bool(getattr(clip, "is_audio_clip", False)),
            }
            for clip in self._track_arrangement_clips(track)
        ]
        session_clips = []
        for slot_idx, slot in enumerate(getattr(track, "clip_slots", None) or []):
            if getattr(slot, "has_clip", False) and getattr(slot, "clip", None) is not None:
                session_clips.append({
                    "slot_index": slot_idx,
                    "name": getattr(slot.clip, "name", ""),
                })
        return {
            "track_index": track_index,
            "track_name": track.name,
            "devices": devices,
            "arrangement_clips": arr_clips,
            "session_clips": session_clips,
        }

    def _get_set_tracks(self, als_path):
        """List the tracks inside an .als Set via Live's browser API, or return UI target."""
        try:
            app = self.application()
            if not app:
                raise RuntimeError("Could not access Live application")
            browser = getattr(app, "browser", None)
            if not browser:
                raise RuntimeError("Browser is not available in the Live application")

            als_item, browser_target = self._resolve_set_als(browser, als_path)
            track_items = self._als_track_items(als_item)
            if track_items:
                return {
                    "als_path": als_path,
                    "als_name": als_item.name,
                    "als_uri": getattr(als_item, "uri", None),
                    "needs_ui": False,
                    "via": "api",
                    "tracks": [
                        {
                            "index": i,
                            "name": getattr(item, "name", "Unknown"),
                            "uri": getattr(item, "uri", None),
                            "is_loadable": bool(getattr(item, "is_loadable", False)),
                        }
                        for i, item in enumerate(track_items)
                    ],
                }
            return {
                "als_path": als_path,
                "als_name": als_item.name,
                "als_uri": getattr(als_item, "uri", None),
                "needs_ui": True,
                "browser_target": browser_target,
            }
        except Exception as e:
            self.log_message("Error getting set tracks: {0}".format(str(e)))
            self.log_message(traceback.format_exc())
            raise

    def _load_set_track(self, params):
        """Import one track from an .als Set via Live's browser API, or return UI target."""
        try:
            als_path = params.get("als_path", "")
            track_name = params.get("track_name", "")
            insert_index = params.get("insert_index", None)
            if not track_name or not str(track_name).strip():
                raise ValueError("track_name is required")

            track_count = len(self._song.tracks)
            if insert_index is not None:
                if isinstance(insert_index, bool) or not isinstance(insert_index, int):
                    raise ValueError("insert_index must be an integer")
                if insert_index < 0 or insert_index > track_count:
                    raise IndexError(
                        "Position out of range: valid 1-based positions are 1..{0}".format(
                            track_count + 1
                        )
                    )

            app = self.application()
            if not app:
                raise RuntimeError("Could not access Live application")
            browser = getattr(app, "browser", None)
            if not browser:
                raise RuntimeError("Browser is not available in the Live application")

            als_item, browser_target = self._resolve_set_als(browser, als_path)
            track_items = self._als_track_items(als_item)
            if not track_items or (insert_index == 0 and track_count > 0):
                return {
                    "loaded": False,
                    "needs_ui": True,
                    "als_path": als_path,
                    "als_name": als_item.name,
                    "als_uri": getattr(als_item, "uri", None),
                    "browser_target": browser_target,
                    "track_count": track_count,
                }

            target_item = self._match_als_track_item(track_items, track_name, als_item.name)
            if not getattr(target_item, "is_loadable", True):
                raise ValueError(
                    "Track '{0}' in '{1}' is not loadable".format(target_item.name, als_item.name)
                )

            before_tracks = list(self._song.tracks)
            if before_tracks:
                if insert_index is None:
                    self._song.view.selected_track = before_tracks[-1]
                else:
                    self._song.view.selected_track = before_tracks[insert_index - 1]

            browser.load_item(target_item)

            after_tracks = list(self._song.tracks)
            added_indices = self._new_track_indices(before_tracks)
            if not added_indices:
                raise RuntimeError(
                    "Live loaded '{0}' from '{1}' but no new track appeared in the Set".format(
                        target_item.name, als_item.name
                    )
                )
            imported_idx = added_indices[0]
            if insert_index is not None and imported_idx != insert_index:
                raise RuntimeError(
                    "Live imported '{0}' from '{1}' at track {2}, not the requested track {3}".format(
                        target_item.name, als_item.name, imported_idx + 1, insert_index + 1
                    )
                )
            summary = self._imported_track_summary(after_tracks[imported_idx], imported_idx)
            summary.update({
                "loaded": True,
                "needs_ui": False,
                "via": "api",
                "als_path": als_path,
                "als_name": als_item.name,
                "als_uri": getattr(als_item, "uri", None),
                "tracks_imported": len(added_indices),
                "signature_numerator": getattr(self._song, "signature_numerator", 4),
                "signature_denominator": getattr(self._song, "signature_denominator", 4),
            })
            return summary
        except Exception as e:
            self.log_message("Error loading set track: {0}".format(str(e)))
            self.log_message(traceback.format_exc())
            raise
    
    # Arrangement command handlers

    def _get_arrangement_info(self, track_index, include_contents=False, from_index=0):
        """Get arrangement clips and transport for one or all tracks.

        With include_contents every MIDI clip also carries its "notes" (as
        get_arrangement_clip_notes gives them) and every track its
        "take_lanes" (as get_take_lanes gives them, or "take_lanes_error").
        A command takes a tenth of a second or more to be answered however
        little it reads, so reading a large Set clip by clip takes minutes.
        A reply that would grow too long ends after a whole track and says in
        "next_index" which from_index to ask for next (null at the end).
        """
        try:
            transport = self._get_transport_info()
            tracks_data = []
            items, next_index = 0, None

            if track_index == -1:
                tracks = list(enumerate(self._song.tracks))[from_index:]
            else:
                if track_index < 0 or track_index >= len(self._song.tracks):
                    raise IndexError("Track index out of range")
                tracks = [(track_index, self._song.tracks[track_index])]

            for idx, track in tracks:
                is_group = bool(getattr(track, "is_foldable", False))
                if is_group and track_index == -1:
                    continue
                if items >= ARRANGEMENT_CONTENTS_PAGE:
                    next_index = idx
                    break

                clips = []
                if not is_group:
                    for ci, clip in enumerate(track.arrangement_clips):
                        clip_info = self._get_arrangement_clip_info(clip)
                        clip_info["index"] = ci
                        clips.append(clip_info)

                tracks_data.append({
                    "index": idx,
                    "name": track.name,
                    "is_midi": track.has_midi_input,
                    "is_audio": track.has_audio_input,
                    "is_group_track": is_group,
                    "arrangement_clips": clips,
                    "clip_count": len(clips),
                    "overridden_by_session": self._track_overridden_by_session(track),
                })
                if include_contents:
                    items += self._add_track_contents(idx, tracks_data[-1])

            reply = {"transport": transport, "tracks": tracks_data}
            if include_contents:
                reply["next_index"] = next_index
            return reply
        except Exception as e:
            self.log_message("Error getting arrangement info: " + str(e))
            raise

    def _add_track_contents(self, track_index, row):
        """Add the notes of a track's MIDI clips and its take lanes to its row; return how many items."""
        items = 0
        for clip in row["arrangement_clips"]:
            items += 1
            if clip.get("is_midi"):
                clip["notes"] = self._get_arrangement_clip_notes(
                    {"track_index": track_index, "clip_index": clip["index"]})["notes"]
                items += len(clip["notes"])
        try:
            row["take_lanes"] = self._list_take_lanes({"track_index": track_index})["take_lanes"]
            items += sum(1 + len(lane["clips"]) for lane in row["take_lanes"])
        except Exception as e:
            row["take_lanes_error"] = str(e)
        return items

    def _get_cue_points(self):
        """Get all cue points."""
        try:
            cue_points = []
            for cp in self._song.cue_points:
                cue_points.append({"name": cp.name, "time": cp.time})
            return {"cue_points": cue_points}
        except Exception as e:
            self.log_message("Error getting cue points: " + str(e))
            raise

    def _set_song_time(self, time):
        """Set playback position."""
        try:
            self._song.current_song_time = time
            return {"time": self._song.current_song_time}
        except Exception as e:
            self.log_message("Error setting song time: " + str(e))
            raise

    def _set_arrangement_loop(self, enabled, start=None, length=None):
        """Set arrangement loop state and region; return what was asked.

        Live applies these Song writes when the current main-thread tick
        ends, so reading them back here would still give the previous state.
        A setting that is not given is reported as it stands.
        """
        try:
            requested = {
                "enabled": bool(enabled),
                "start": self._song.loop_start if start is None else start,
                "length": self._song.loop_length if length is None else length,
            }
            # Region first: if Live refuses it, the loop switch is left as it was.
            if start is not None:
                self._song.loop_start = start
            if length is not None:
                self._song.loop_length = length
            self._song.loop = enabled
            return requested
        except Exception as e:
            self.log_message("Error setting arrangement loop: " + str(e))
            raise

    def _set_arrangement_loop_steps(self, enabled, start=None, length=None):
        """Set the arrangement loop, then read it back once Live has applied it.

        A stepped handler (see _run_steps). The reply is the loop as Live
        shows it on the next tick, plus the values that were requested.
        Live refuses a loop start whose end, at the current loop length, would
        run past the song's end, so a move that also shortens the loop sets
        the length first and lets Live apply it before setting the start.
        """
        try:
            shrink_first = start is not None and length is not None and \
                length < self._song.loop_length
            if shrink_first:
                self._song.loop_length = length
        except Exception as e:
            self.log_message("Error setting arrangement loop: " + str(e))
            raise
        if shrink_first:
            yield
            requested = self._set_arrangement_loop(enabled, start, None)
            requested["length"] = length
        else:
            requested = self._set_arrangement_loop(enabled, start, length)
        yield
        try:
            return {
                "enabled": bool(self._song.loop),
                "start": self._song.loop_start,
                "length": self._song.loop_length,
                "requested": requested,
            }
        except Exception as e:
            self.log_message("Error reading back arrangement loop: " + str(e))
            raise

    def _track_playing_session_slot(self, track):
        """Return the 0-based index of the playing Session clip slot on *track*, or None."""
        playing_slot = self._safe_attr(track, "playing_slot_index")
        if (isinstance(playing_slot, int)
                and not isinstance(playing_slot, bool)
                and playing_slot >= 0):
            return playing_slot
        clip_slots = self._safe_attr(track, "clip_slots")
        if clip_slots:
            for slot_index, slot in enumerate(clip_slots):
                if getattr(slot, "has_clip", False) is True:
                    clip = getattr(slot, "clip", None)
                    if clip is not None and getattr(clip, "is_playing", False) is True:
                        return slot_index
        return None

    def _track_overridden_by_session(self, track):
        """Return True when a Session clip or Session state is overriding *track*'s Arrangement."""
        track_bta = self._safe_attr(track, "back_to_arranger")
        if isinstance(track_bta, bool) and track_bta:
            return True
        return self._track_playing_session_slot(track) is not None

    def _stop_track_session_clips(self, track):
        """Stop any playing or triggered Session clips on *track*.

        Returns True if a stop was issued on the track, False if no Session
        clip on the track was playing or triggered.
        """
        active_slots = []
        raw_clip_slots = self._safe_attr(track, "clip_slots")
        clip_slots = list(raw_clip_slots) if raw_clip_slots else []
        for slot in clip_slots:
            if getattr(slot, "has_clip", False) is True:
                clip = getattr(slot, "clip", None)
                is_playing = (clip is not None
                              and getattr(clip, "is_playing", False) is True)
                is_triggered = getattr(slot, "is_triggered", False) is True
                if is_playing or is_triggered:
                    active_slots.append(slot)
        playing_slot = self._track_playing_session_slot(track)
        if not active_slots and playing_slot is None:
            return False

        stop_all = getattr(track, "stop_all_clips", None)
        if callable(stop_all):
            try:
                stop_all(False)
            except TypeError:
                stop_all()
            return True

        slots_to_stop = active_slots
        if not slots_to_stop and playing_slot is not None and 0 <= playing_slot < len(clip_slots):
            slots_to_stop = [clip_slots[playing_slot]]

        stopped = False
        for slot in slots_to_stop:
            stop_slot = getattr(slot, "stop", None)
            if callable(stop_slot):
                stop_slot()
                stopped = True
        return stopped

    def _validate_back_to_arrangement_indices(self, params, track_count):
        """Validate optional 0-based track_indices before changing Live state."""
        if not isinstance(params, dict):
            raise ValueError("params must be an object")
        raw_indices = params.get("track_indices", None)
        if raw_indices is None:
            return None
        if not isinstance(raw_indices, (list, tuple)):
            raise ValueError("track_indices must be a list of track indices or null")
        if len(raw_indices) == 0:
            raise ValueError(
                "track_indices must not be empty; omit it to return all tracks to the arrangement"
            )
        seen = set()
        unique_indices = []
        range_hint = " (1-{0})".format(track_count) if track_count else ""
        for idx in raw_indices:
            if isinstance(idx, bool) or not isinstance(idx, int):
                raise ValueError("track_indices entries must be integers")
            if idx < 0 or idx >= track_count:
                raise IndexError(
                    "track_index {0} is out of range: the Set has {1} track(s){2}".format(
                        idx + 1, track_count, range_hint
                    )
                )
            if idx not in seen:
                seen.add(idx)
                unique_indices.append(idx)
        return unique_indices

    def _back_to_arrangement_steps(self, params):
        """Stop playing Session clips, return targeted tracks to Arrangement, and read state back.

        A stepped handler (see _run_steps): validates track_indices and
        per-track back_to_arranger support before changing anything, stops
        playing or triggered Session clips on the selected tracks, clears
        track.back_to_arranger on each targeted track when track_indices is
        given (leaving unselected tracks' Session playback untouched) or clears
        song.back_to_arranger globally when omitted, yields one tick for Live
        to commit the change, and reads back song.back_to_arranger and any
        still-overridden tracks.
        """
        try:
            tracks = list(self._song.tracks)
            indices = self._validate_back_to_arrangement_indices(params, len(tracks))
            if indices is None:
                target_tracks = list(enumerate(tracks))
            else:
                target_tracks = [(idx, tracks[idx]) for idx in indices]
                for _, track in target_tracks:
                    if not hasattr(track, "back_to_arranger"):
                        raise RuntimeError(
                            "This Live version does not expose per-track "
                            "back_to_arranger; omit track_indices to return "
                            "all tracks to the arrangement"
                        )

            stopped_tracks = []
            for idx, track in target_tracks:
                if self._stop_track_session_clips(track):
                    stopped_tracks.append({"index": idx, "name": track.name})
                if indices is not None:
                    track.back_to_arranger = False

            if indices is None:
                self._song.back_to_arranger = False
        except Exception as e:
            self.log_message("Error returning to arrangement: " + str(e))
            raise
        yield
        try:
            current_tracks = list(self._song.tracks)
            overridden_tracks = [
                {"index": idx, "name": track.name}
                for idx, track in enumerate(current_tracks)
                if self._track_overridden_by_session(track)
            ]
            return {
                "back_to_arranger": bool(self._song.back_to_arranger),
                "stopped_tracks": stopped_tracks,
                "overridden_tracks": overridden_tracks,
            }
        except Exception as e:
            self.log_message("Error reading back arrangement state: " + str(e))
            raise

    def _jump_to_cue(self, direction=None, name=None):
        """Jump to cue point by direction or name."""
        try:
            if direction == "next":
                self._song.jump_to_next_cue()
                return {"direction": "next", "time": self._song.current_song_time}
            elif direction == "prev":
                self._song.jump_to_prev_cue()
                return {"direction": "prev", "time": self._song.current_song_time}
            elif name:
                for cp in self._song.cue_points:
                    if cp.name == name:
                        cp.jump()
                        return {"name": cp.name, "time": cp.time}
                raise ValueError("Cue point '{0}' not found".format(name))
            else:
                raise ValueError("Provide direction ('next'/'prev') or name")
        except Exception as e:
            self.log_message("Error jumping to cue: " + str(e))
            raise

    def _find_cue_at(self, time):
        """Return the cue point closest to time within CUE_TIME_TOLERANCE, or None."""
        matches = [
            cp for cp in tuple(self._song.cue_points)
            if abs(cp.time - time) < CUE_TIME_TOLERANCE
        ]
        if not matches:
            return None
        return min(matches, key=lambda cp: abs(cp.time - time))

    @staticmethod
    def _cue_snapshots_match(expected, actual):
        """Whether two sorted (time, name) cue-point snapshots match."""
        if len(expected) != len(actual):
            return False
        for (exp_time, exp_name), (act_time, act_name) in zip(expected, actual):
            if abs(exp_time - act_time) > CUE_PLAYHEAD_TOLERANCE or exp_name != act_name:
                return False
        return True

    def _stray_cue_times(self, before_times):
        """Cue times present now that were not present in before_times."""
        after_times = sorted(cp.time for cp in tuple(self._song.cue_points))
        return [
            t for t in after_times
            if not any(abs(t - old) <= CUE_PLAYHEAD_TOLERANCE for old in before_times)
        ]

    def _remove_stray_cue(self, stray_time, expected_cues):
        """Remove a stray cue at stray_time and verify cue_points matches expected_cues."""
        yield from self._set_song_time_and_wait(stray_time)
        still_present = self._find_cue_at(stray_time)
        if still_present is not None and abs(still_present.time - stray_time) <= CUE_PLAYHEAD_TOLERANCE:
            self._song.set_or_delete_cue()
            yield
        after_cues = sorted((cp.time, cp.name) for cp in tuple(self._song.cue_points))
        if not self._cue_snapshots_match(expected_cues, after_cues):
            raise RuntimeError(
                "stray cue at beat {0} could not be cleanly removed".format(stray_time)
            )

    def _set_song_time_and_wait(self, target_time):
        """Move current_song_time to target_time and yield until Live applies it.

        A step generator for use with ``yield from``. Live applies writes to
        current_song_time only after the current main-thread tick ends, so
        toggling a cue point on the same tick acts on the previous playhead.
        """
        self._song.current_song_time = target_time
        for _ in range(CUE_SETTLE_MAX_TICKS):
            yield
            actual = self._song.current_song_time
            if abs(actual - target_time) <= CUE_PLAYHEAD_TOLERANCE:
                return actual
        raise RuntimeError(
            "Playhead did not move to requested beat {0} (current_song_time is {1})".format(
                target_time, self._song.current_song_time
            )
        )

    def _create_cue_point(self, time, name=""):
        """Create a cue point at the given beat, waiting for Live to apply the playhead.

        A stepped handler (see _run_steps). Moves current_song_time, waits for
        Live to apply it on a later tick, toggles the cue point, and re-reads
        cue_points to confirm the cue landed at the requested beat. If Live
        placed the cue at a different beat (for example due to grid snapping),
        removes that stray cue, verifies removal without touching other cues,
        and raises RuntimeError. Applies and verifies any requested name,
        returning the actual time and name.
        """
        try:
            target_time = float(time)
            if target_time < 0:
                raise ValueError("Cue point time must be >= 0, got {0}".format(target_time))
            existing = self._find_cue_at(target_time)
            if existing is not None:
                raise ValueError("Cue point already exists at this position: " + existing.name)

            yield from self._set_song_time_and_wait(target_time)

            existing = self._find_cue_at(target_time)
            if existing is not None:
                raise ValueError("Cue point already exists at this position: " + existing.name)

            before_cues = sorted((cp.time, cp.name) for cp in tuple(self._song.cue_points))
            before_times = [t for t, _ in before_cues]

            self._song.set_or_delete_cue()
            yield

            created = self._find_cue_at(target_time)
            if created is None or abs(created.time - target_time) > CUE_PLAYHEAD_TOLERANCE:
                stray = self._stray_cue_times(before_times)
                if len(stray) == 1:
                    stray_time = stray[0]
                    try:
                        yield from self._remove_stray_cue(stray_time, before_cues)
                    except Exception as cleanup_err:
                        raise RuntimeError(
                            "Cue point landed at beat {0} instead of requested beat {1} "
                            "(Live's grid snapping can cause this), and failed to remove the stray cue: {2}".format(
                                stray_time, target_time, cleanup_err
                            )
                        )
                    raise RuntimeError(
                        "Cue point landed at beat {0} instead of requested beat {1} "
                        "(Live's grid snapping can cause this); removed the stray cue at beat {0}".format(
                            stray_time, target_time
                        )
                    )
                if stray:
                    raise RuntimeError(
                        "Cue point landed at beat {0} instead of requested beat {1} "
                        "(Live's grid snapping can cause this); left unexpected cues untouched: {2}".format(
                            stray[0], target_time, stray
                        )
                    )
                raise RuntimeError(
                    "Cue point was not created at requested beat {0}".format(target_time)
                )

            if name:
                created.name = name
                yield
                created = self._find_cue_at(target_time)
                if created is None or abs(created.time - target_time) > CUE_PLAYHEAD_TOLERANCE:
                    raise RuntimeError(
                        "Cue point at beat {0} disappeared after naming".format(target_time)
                    )
                if created.name != name:
                    raise RuntimeError(
                        "Cue point name did not stick at beat {0}: expected '{1}', got '{2}'".format(
                            created.time, name, created.name
                        )
                    )

            return {"time": created.time, "name": created.name}
        except Exception as e:
            self.log_message("Error creating cue point: " + str(e))
            raise

    def _delete_cue_point(self, time):
        """Delete the cue point at the given beat, waiting for Live to apply the playhead.

        A stepped handler (see _run_steps). Refuses when no cue point sits at
        the requested beat, moves current_song_time to that cue's exact time,
        waits for Live to apply it on a later tick, toggles the cue point, and
        re-reads cue_points to verify only that cue was removed.
        """
        try:
            requested_time = float(time)
            if requested_time < 0:
                raise ValueError("Cue point time must be >= 0, got {0}".format(requested_time))

            target = self._find_cue_at(requested_time)
            if target is None:
                raise ValueError("No cue point at this position (beat {0})".format(requested_time))
            target_time = target.time

            yield from self._set_song_time_and_wait(target_time)

            settled_cues = list(self._song.cue_points)
            matches = [
                (i, cp) for i, cp in enumerate(settled_cues)
                if abs(cp.time - target_time) <= CUE_PLAYHEAD_TOLERANCE
            ]
            if not matches:
                raise ValueError("No cue point at this position (beat {0})".format(target_time))

            target_idx, target = min(matches, key=lambda item: abs(item[1].time - target_time))
            target_time = target.time
            target_name = target.name
            expected_remaining = sorted(
                (cp.time, cp.name) for i, cp in enumerate(settled_cues) if i != target_idx
            )

            self._song.set_or_delete_cue()
            yield

            after_cues = sorted((cp.time, cp.name) for cp in tuple(self._song.cue_points))
            if not self._cue_snapshots_match(expected_remaining, after_cues):
                still_there = any(
                    abs(t - target_time) < CUE_TIME_TOLERANCE and n == target_name
                    for t, n in after_cues
                )
                missing_others = [
                    (t, n) for t, n in expected_remaining
                    if not any(
                        abs(at - t) <= CUE_PLAYHEAD_TOLERANCE and an == n
                        for at, an in after_cues
                    )
                ]
                if missing_others:
                    wrong_time, wrong_name = missing_others[0]
                    raise RuntimeError(
                        "Deleted wrong cue point '{0}' at beat {1} instead of '{2}' at beat {3}".format(
                            wrong_name, wrong_time, target_name, target_time
                        )
                    )
                if still_there:
                    raise RuntimeError(
                        "Cue point '{0}' at beat {1} was not deleted".format(
                            target_name, target_time
                        )
                    )
                raise RuntimeError(
                    "Unexpected cue points after deleting '{0}' at beat {1}: "
                    "expected {2} remaining, got {3}".format(
                        target_name, target_time, len(expected_remaining), len(after_cues)
                    )
                )

            return {"deleted": True, "time": target_time, "name": target_name}
        except Exception as e:
            self.log_message("Error deleting cue point: " + str(e))
            raise

    def _validate_not_return_or_master(self, track_index):
        """Raise if track is a return or master track."""
        track = self._song.tracks[track_index]
        # Return tracks and master track are separate in the Live API,
        # but if accessed via tracks list they are regular tracks.
        # Check by comparing against return_tracks and master_track.
        for rt in self._song.return_tracks:
            if track == rt:
                raise ValueError("Cannot create arrangement clips on return track '{0}'".format(track.name))
        if track == self._song.master_track:
            raise ValueError("Cannot create arrangement clips on master track")

    def _create_arrangement_clip(self, track_index, position, length, name=""):
        """Create MIDI clip in arrangement, optionally naming it."""
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")
            self._validate_not_return_or_master(track_index)
            track = self._song.tracks[track_index]
            overlapped = self._check_overlap(track, position, length)
            existing = list(track.arrangement_clips)
            track.create_midi_clip(position, length)
            # Find the newly created clip; only a clip that was not there before
            # counts, so a clip already starting at this position is never renamed.
            result = {"start_time": position, "length": length, "is_midi": True}
            matches = [c for c in track.arrangement_clips
                       if abs(c.start_time - position) < 0.01]
            fresh = [c for c in matches if not any(c == old for old in existing)]
            for clip in fresh[:1]:
                if name:
                    clip.name = name
                result = self._get_arrangement_clip_info(clip)
            result["overlapped_clips"] = overlapped
            return result
        except Exception as e:
            self.log_message("Error creating arrangement clip: " + str(e))
            raise

    def _create_arrangement_audio_clip(self, track_index, position, file_path):
        """Create audio clip in arrangement from file."""
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")
            self._validate_not_return_or_master(track_index)
            track = self._song.tracks[track_index]
            track.create_audio_clip(file_path, position)
            # Find the newly created clip
            result = {"start_time": position, "file_path": file_path, "is_audio": True}
            for clip in track.arrangement_clips:
                if abs(clip.start_time - position) < 0.01:
                    result = self._get_arrangement_clip_info(clip)
                    break
            return result
        except Exception as e:
            self.log_message("Error creating arrangement audio clip: " + str(e))
            raise

    def _duplicate_to_arrangement(self, track_index, clip_index, destination_time):
        """Duplicate a session clip to arrangement."""
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")
            track = self._song.tracks[track_index]
            if clip_index < 0 or clip_index >= len(track.clip_slots):
                raise IndexError("Clip slot index out of range")
            slot = track.clip_slots[clip_index]
            if not slot.has_clip:
                raise ValueError("No clip in slot {0}".format(clip_index))
            clip = slot.clip
            track.duplicate_clip_to_arrangement(clip, destination_time)
            # Find the duplicated clip
            result = {"start_time": destination_time, "duplicated": True}
            for arr_clip in track.arrangement_clips:
                if abs(arr_clip.start_time - destination_time) < 0.01:
                    result = self._get_arrangement_clip_info(arr_clip)
                    result["duplicated"] = True
                    break
            return result
        except Exception as e:
            self.log_message("Error duplicating to arrangement: " + str(e))
            raise

    def _add_notes_to_arrangement_clip(self, track_index, clip_index, notes):
        """Add MIDI notes to an arrangement clip."""
        try:
            track, clip = self._resolve_arrangement_clip(track_index, clip_index)
            if not clip.is_midi_clip:
                raise ValueError("Clip is not a MIDI clip")
            live_notes = []
            for note in notes:
                pitch = note.get("pitch", 60)
                start_time = note.get("start_time", 0.0)
                duration = note.get("duration", 0.25)
                velocity = note.get("velocity", 100)
                mute = note.get("mute", False)
                live_notes.append((pitch, start_time, duration, velocity, mute))
            clip.set_notes(tuple(live_notes))
            return {"note_count": len(notes)}
        except Exception as e:
            self.log_message("Error adding notes to arrangement clip: " + str(e))
            raise

    def _take_lane_track(self, params):
        track = self._resolve_track(params)
        if not hasattr(track, "take_lanes"):
            raise RuntimeError("This Live version does not expose take lanes")
        return track

    def _take_lane_clip_info(self, clip, index):
        """A take-lane clip's place, window and audio file (null for MIDI)."""
        audio = clip.is_audio_clip
        return {"clip_index": index, "name": clip.name,
                "start": clip.start_time, "end": clip.end_time,
                "start_marker": self._safe_attr(clip, "start_marker"),
                "end_marker": self._safe_attr(clip, "end_marker"),
                "warping": self._safe_attr(clip, "warping") if audio else None,
                "file": clip.file_path if audio else None}

    def _list_take_lanes(self, params):
        track = self._take_lane_track(params)
        return {"track_index": list(self._song.tracks).index(track),
                "take_lanes": [
                    {"lane_index": i, "name": lane.name,
                     "clips": [self._take_lane_clip_info(clip, j)
                               for j, clip in enumerate(lane.arrangement_clips)]}
                    for i, lane in enumerate(track.take_lanes)]}

    def _creation_take_lane_track(self, params):
        """Validate the target before either take-lane creation command mutates Live."""
        index = params.get("track_index")
        if isinstance(index, bool) or not isinstance(index, int):
            raise ValueError("track_index must be an integer")
        return self._take_lane_track(params)

    def _insert_take_lane(self, params):
        """Insert one take lane and return its zero-based index and the new count."""
        track = self._creation_take_lane_track(params)
        before = list(track.take_lanes)
        track.create_take_lane()
        lanes = list(track.take_lanes)
        new = [i for i, lane in enumerate(lanes) if not any(lane == old for old in before)]
        if len(lanes) != len(before) + 1 or len(new) != 1:
            raise RuntimeError("Live did not insert exactly one take lane; inspect get_take_lanes")
        return {"track_index": params["track_index"], "lane_index": new[0],
                "lane_count": len(lanes)}

    def _create_take_lane_audio_clip(self, params):
        """Create from disk, apply loop range before markers, then verify after Live ticks.

        Marker units follow the imported clip: beats when warped, seconds otherwise.
        position is where start_marker lands in song beats, not the file start: e.g.
        position=16, start_marker=4, end_marker=8 places that window at beat 16.
        The imported clip first spans the whole file from ``position`` and would replace
        lane clips it overlaps, so a lane with a clip ending after ``position`` is refused.
        A failure after creation is reported without deleting: Track.delete_clip on a take
        removes main-lane material, and the API cannot delete a take lane.
        """
        track = self._creation_take_lane_track(params)
        if not track.has_audio_input or track.has_midi_input:
            raise ValueError("Take-lane audio creation requires an audio track")
        lanes = list(track.take_lanes)
        index = params.get("lane_index")
        if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(lanes):
            # Lane numbers in messages are 1-based, matching the MCP tool's lane_index.
            raise IndexError("Take lane {0} out of range (the track has {1})".format(
                index + 1 if isinstance(index, int) else index, len(lanes)))
        path = params.get("file_path")
        if not isinstance(path, str) or not os.path.isfile(path):
            raise ValueError("Audio file does not exist: {0}".format(path))
        position = self._finite_beat(params, "position")
        start = self._finite_beat(params, "start_marker")
        end = self._finite_beat(params, "end_marker")
        if position < 0 or position >= MAX_ARRANGEMENT_TIME:
            raise ValueError("position is outside the song")
        if start < 0 or end <= start:
            raise ValueError("start_marker must be nonnegative and end_marker must be after start_marker")
        name = params.get("name")
        if not isinstance(name, str):
            raise ValueError("name must be a string")
        lane = lanes[index]
        if not callable(getattr(lane, "create_audio_clip", None)):
            raise RuntimeError("This Live version does not expose TakeLane.create_audio_clip")
        later = [item.name for item in lane.arrangement_clips
                 if item.end_time > position + CLIP_TIME_TOLERANCE]
        if later:
            raise ValueError("Take lane {0} has clips ending after position {1} ({2}); the imported "
                             "file would overwrite them".format(index + 1, position, ", ".join(later)))
        clip = lane.create_audio_clip(path, position)
        if clip is None:
            raise RuntimeError("Live did not return the created take-lane clip; inspect get_take_lanes")
        yield
        try:
            clip.looping = False
            clip.name = name
            window = {"loop_start": start, "loop_end": end,
                      "start_marker": start, "end_marker": end}
            for step in self._apply_windows([(clip, window)]):
                yield step
        except Exception as e:
            raise RuntimeError("Setting the created take-lane clip's window failed ({0}); "
                               "clip left in place, inspect get_take_lanes".format(e))
        clips = list(lane.arrangement_clips)
        matches = [i for i, item in enumerate(clips) if item == clip]
        if (len(matches) != 1 or abs(clip.start_time - position) > CLIP_TIME_TOLERANCE
                or abs(clip.start_marker - start) > CLIP_TIME_TOLERANCE
                or abs(clip.end_marker - end) > CLIP_TIME_TOLERANCE
                or clip.name != name):
            raise RuntimeError("Created take-lane clip failed position, marker or name read-back; "
                               "clip left in place, inspect get_take_lanes")
        return {"track_index": params["track_index"], "lane_index": index,
               "clip": self._take_lane_clip_info(clip, matches[0])}

    @staticmethod
    def _shared_range(old, new):
        """The (start, end) two windows' loop ranges have in common, or None."""
        start = max(old["loop_start"], new["loop_start"])
        end = min(old["loop_end"], new["loop_end"])
        return (start, end) if end - start > CLIP_TIME_TOLERANCE else None

    def _slide_window(self, clip, window):
        """Apply a window without the clip outgrowing the longer of the old and new ones.

        A step generator. _apply_windows widens before it narrows, so a window that
        slides goes through the part both windows share. Windows that share nothing
        briefly span both.
        """
        current = {"loop_start": clip.loop_start, "loop_end": clip.loop_end}
        shared = self._shared_range(current, window)
        if shared and shared not in ((current["loop_start"], current["loop_end"]),
                                     (window["loop_start"], window["loop_end"])):
            start, end = shared
            for step in self._apply_windows([(clip, {
                    "loop_start": start, "loop_end": end,
                    "start_marker": start, "end_marker": end})]):
                yield step
        for step in self._apply_windows([(clip, window)]):
            yield step

    def _set_take_lane_clip_bounds(self, params):
        """Edit a take's window, checking safety before writes and after Live ticks."""
        track = self._creation_take_lane_track(params)
        lane_index, clip_index = params.get("lane_index"), params.get("clip_index")
        lanes = list(track.take_lanes)
        if (isinstance(lane_index, bool) or not isinstance(lane_index, int)
                or not 0 <= lane_index < len(lanes)):
            raise IndexError("Take lane index out of range")
        lane = lanes[lane_index]
        clips = list(lane.arrangement_clips)
        if (isinstance(clip_index, bool) or not isinstance(clip_index, int)
                or not 0 <= clip_index < len(clips)):
            raise IndexError("Take-lane clip index out of range")
        if (self._safe_attr(self._song, "record_mode", False)
                and self._safe_attr(self._song, "is_playing", False)):
            raise RuntimeError("Live is recording in the Arrangement; stop recording first")
        clip = clips[clip_index]
        if params.get("start_marker") is None and params.get("end_marker") is None:
            raise ValueError("Give start_marker, end_marker or both")
        before = self._clip_snapshot(clip)
        start = (before["start_marker"] if params.get("start_marker") is None
                 else self._finite_beat(params, "start_marker"))
        end = (before["end_marker"] if params.get("end_marker") is None
               else self._finite_beat(params, "end_marker"))
        if end <= start:
            raise ValueError("end_marker must be after start_marker")
        if clip.is_audio_clip and start < 0:
            raise ValueError("Audio start_marker must not be negative")
        left, old_right = clip.start_time, clip.end_time
        comparable = self._length_comparable(before)
        window = {"start_marker": start, "end_marker": end,
                  "loop_start": before["loop_start"] if before["looping"] else start,
                  "loop_end": before["loop_end"] if before["looping"] else end}
        old_span = before["loop_end"] - before["loop_start"]
        new_span = window["loop_end"] - window["loop_start"]
        spans = [(new_span, "")]
        if self._shared_range(before, window) is None:
            spans.append((max(before["loop_end"], window["loop_end"])
                          - min(before["loop_start"], window["loop_start"]),
                          " while the clip moves there, because the old and new windows do not "
                          "overlap; go there in two or more overlapping steps, or use a lane of "
                          "its own"))
        # The present span keeps its place in the song, so only added clip time moves the
        # right edge. Tempo automation there is unknown: allow for Live's fastest tempo.
        beats_per_unit = 1.0 if comparable else MAX_TEMPO_BPM / 60.0
        for span, reason in spans:
            if span <= old_span:
                continue
            right = old_right + (span - old_span) * beats_per_unit
            if right >= MAX_ARRANGEMENT_TIME:
                raise ValueError("The new window would end outside the song" + reason)
            if any(other != clip and other.start_time >= left
                   and round(right - other.start_time, 6) > 0 for other in clips):
                raise ValueError("The new window would overlap the next clip in this take lane"
                                 + reason)
        others = [(other, self._clip_snapshot(other), other.start_time)
                  for other in clips if other != clip]
        expected = dict(before, **window)
        expected["length"] = before["length"] + new_span - old_span
        keys = sorted(key for key in expected if key != "length" or comparable)
        try:
            for step in self._slide_window(clip, window):
                yield step
            after_clips = list(lane.arrangement_clips)
            wrong = self._snapshot_mismatches(expected, self._clip_snapshot(clip), keys)
            if abs(clip.start_time - left) > CLIP_TIME_TOLERANCE:
                wrong.append("clip left edge moved")
            if after_clips != clips:
                wrong.append("lane clip identities or order changed")
            for other, snapshot, other_start in others:
                other_keys = sorted(key for key in snapshot
                                    if key != "length" or self._length_comparable(snapshot))
                if (self._snapshot_mismatches(snapshot, self._clip_snapshot(other), other_keys)
                        or abs(other.start_time - other_start) > CLIP_TIME_TOLERANCE):
                    wrong.append("another clip in the lane changed")
            if wrong:
                raise RuntimeError("read-back failed: " + "; ".join(wrong))
        except Exception as error:
            try:
                yield
                for step in self._slide_window(clip, before):
                    yield step
                restored = self._snapshot_mismatches(before, self._clip_snapshot(clip), keys)
                if restored or abs(clip.start_time - left) > CLIP_TIME_TOLERANCE:
                    raise RuntimeError("original clip state did not read back")
            except Exception as rollback:
                raise RuntimeError("Take-lane bounds edit failed ({0}); restoring the old "
                                   "window also failed ({1}); inspect the lane".format(error, rollback))
            raise RuntimeError("Take-lane bounds edit failed ({0}); old markers and loop "
                               "range restored; inspect the lane".format(error))
        return {"track_index": params["track_index"], "lane_index": lane_index,
                "clip": self._take_lane_clip_info(clip, clip_index),
                "previous": {key: before[key] for key in
                             ("start_marker", "end_marker", "loop_start", "loop_end")}}

    def _set_take_lane_name(self, params):
        """Rename one take lane, and nothing else (the name is all this command can change).

        Only a lane whose current name is ``expect_lane_name`` is renamed, so a stale request
        cannot rename a lane it did not mean. The reply is the name read back.
        """
        track = self._take_lane_track(params)
        lanes = list(track.take_lanes)
        lane_index = params.get("lane_index")
        if (isinstance(lane_index, bool) or not isinstance(lane_index, int)
                or not 0 <= lane_index < len(lanes)):
            raise IndexError("Take lane index {0} out of range (the track has {1})".format(
                lane_index, len(lanes)))
        name, expect = params.get("name"), params.get("expect_lane_name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("name must be a non-empty string")
        if not isinstance(expect, str):
            raise ValueError("expect_lane_name must be the lane's current name")
        lane = lanes[lane_index]
        if lane.name != expect:
            raise ValueError("Take lane {0} is named '{1}', not '{2}'".format(
                lane_index, lane.name, expect))
        lane.name = name
        return {"track_index": list(self._song.tracks).index(track),
                "lane_index": lane_index, "name": lane.name}

    def _detail_clip_identity(self):
        """Which take-lane clip Song.View.detail_clip is, by object identity (read-only).

        Live shows the clip that was just selected in the Arrangement as the detail clip.
        Names and spans cannot tell two copies apart, so the clip is looked up in every
        track's take lanes by identity: the reply names its track, lane and clip index (all
        0-based, as get_take_lanes numbers them). ``is_take_lane_clip`` is false for a
        main-lane clip, and ``found`` is false when a take-lane clip is in no listed lane.
        Nothing is written.
        """
        song = self._song
        detail = song.view.detail_clip
        reply = {"features": ["take_lane_rename"],
                 "has_detail_clip": detail is not None, "is_take_lane_clip": False,
                 "found": False, "matches": 0, "track_index": None,
                 "lane_index": None, "clip_index": None,
                 "name": None, "start": None, "end": None}
        if detail is None:
            return reply
        reply["name"] = self._safe_attr(detail, "name")
        reply["start"] = self._safe_attr(detail, "start_time")
        reply["end"] = self._safe_attr(detail, "end_time")
        reply["is_take_lane_clip"] = self._safe_attr(
            detail, "is_take_lane_clip", False) is True
        if not reply["is_take_lane_clip"]:
            return reply
        hits = []
        for track_index, track in enumerate(song.tracks):
            for lane_index, lane in enumerate(self._safe_attr(track, "take_lanes", None) or []):
                for clip_index, clip in enumerate(lane.arrangement_clips):
                    if clip is detail or clip == detail:
                        hits.append((track_index, lane_index, clip_index))
        reply["matches"] = len(hits)
        if len(hits) == 1:
            reply["found"] = True
            reply["track_index"], reply["lane_index"], reply["clip_index"] = hits[0]
        return reply

    def _delete_arrangement_clip(self, track_index, clip_index=None, clip_name=None):
        """Delete an arrangement clip."""
        try:
            track, clip = self._resolve_arrangement_clip(track_index, clip_index, clip_name)
            track.delete_clip(clip)
            return {"deleted": True}
        except Exception as e:
            self.log_message("Error deleting arrangement clip: " + str(e))
            raise

    # Arrangement clip copy and move.
    #
    # Live's API cannot move an arrangement clip or copy part of one: start_time
    # is read-only. Track.duplicate_clip_to_arrangement does accept an
    # arrangement clip and writes a full copy that keeps the source's audio
    # file, warp state, warp markers, gain and pitch, and the copy's markers can
    # then be narrowed. A duplicate overwrites whatever it lands on, so anything
    # that is not yet the final clip is staged past the end of the track, where
    # nothing can be overwritten, and deleted afterwards.

    def _run_steps(self, steps, response_queue):
        """Run a stepped handler, one Live main-thread tick per step.

        Live applies clip edits such as new markers only when the current
        tick ends: until then end_time keeps its old value and a duplicate
        copies the clip as it was. A stepped handler is a generator that
        yields wherever it needs Live to commit what it has done so far; it
        resumes on the next tick, and its return value is the reply.
        """
        try:
            next(steps)
        except StopIteration as done:
            response_queue.put({"status": "success", "result": done.value})
            return
        except Exception as e:
            self.log_message("Error in main thread task: " + str(e))
            self.log_message(traceback.format_exc())
            response_queue.put({"status": "error", "message": str(e)})
            return
        self.schedule_message(1, lambda: self._run_steps(steps, response_queue))

    def _clip_snapshot(self, clip):
        """The clip settings a copy or move must carry over unchanged."""
        snap = {
            "name": clip.name,
            "is_audio": bool(clip.is_audio_clip),
            "length": clip.end_time - clip.start_time,
            "muted": clip.muted,
            "color": clip.color,
            "looping": clip.looping,
            "loop_start": clip.loop_start,
            "loop_end": clip.loop_end,
            "start_marker": clip.start_marker,
            "end_marker": clip.end_marker,
        }
        if snap["is_audio"]:
            for prop in AUDIO_CLIP_PROPERTIES:
                snap[prop] = getattr(clip, prop)
        return snap

    @staticmethod
    def _snapshot_mismatches(expected, actual, keys):
        """Keys whose values differ between two clip snapshots."""
        mismatches = []
        for key in keys:
            want, got = expected.get(key), actual.get(key)
            if isinstance(want, float) or isinstance(got, float):
                if want is None or got is None or abs(want - got) > CLIP_TIME_TOLERANCE:
                    mismatches.append("{0}: expected {1}, got {2}".format(key, want, got))
            elif want != got:
                mismatches.append("{0}: expected {1}, got {2}".format(key, want, got))
        return mismatches

    def _audio_clip_info(self, clip):
        """Arrangement clip info plus the audio settings a copy carries over."""
        info = self._get_arrangement_clip_info(clip)
        info["start_marker"] = clip.start_marker
        info["end_marker"] = clip.end_marker
        if clip.is_audio_clip:
            for prop in AUDIO_CLIP_PROPERTIES:
                info[prop] = getattr(clip, prop)
        return info

    def _staging_time(self, track, reserved_end):
        """An arrangement time on *track* where a temporary clip overwrites nothing.

        It lies past every clip on the track and past *reserved_end*, the end
        of the range the final clip will occupy.
        """
        end = reserved_end
        for clip in track.arrangement_clips:
            end = max(end, clip.end_time)
        return end + STAGING_GAP_BEATS

    @staticmethod
    def _check_arrangement_range(destination_time, length):
        """Refuse a clip that would not fit inside Live's arrangement range."""
        if destination_time < 0 or destination_time + length > MAX_ARRANGEMENT_TIME:
            raise ValueError("Arrangement time {0} is outside Live's range (0-{1} beats)".format(
                destination_time, MAX_ARRANGEMENT_TIME))

    @staticmethod
    def _length_comparable(snapshot):
        """Whether a clip's length in beats is the same wherever it is placed.

        An unwarped audio clip plays in seconds, so its length in beats follows
        the tempo at its position; its file-seconds markers prove its content.
        """
        return not snapshot["is_audio"] or bool(snapshot["warping"])

    @staticmethod
    def _reserved_length(clip):
        """The most beats *clip* can span wherever on the arrangement it is placed.

        An unwarped audio clip plays its markers' seconds of the file, so its
        length in beats is bounded by Live's fastest tempo.
        """
        length = clip.end_time - clip.start_time
        if clip.is_audio_clip and not clip.warping:
            length = max(length, (clip.end_marker - clip.start_marker) * MAX_TEMPO_BPM / 60.0)
        return length

    def _duplicate_arrangement_clip(self, track, clip, destination_time, length):
        """Duplicate *clip* onto *track* at *destination_time*.

        Returns the copy and the names of the other clips it landed on, judged
        by where they were before the copy cut into them.
        """
        self._check_arrangement_range(destination_time, length)
        before = [(old, old.name, old.start_time, old.end_time)
                  for old in track.arrangement_clips]
        track.duplicate_clip_to_arrangement(clip, destination_time)
        for candidate in track.arrangement_clips:
            if abs(candidate.start_time - destination_time) <= CLIP_TIME_TOLERANCE and \
                    not any(candidate == old for old, _, _, _ in before):
                overlapped = [
                    name or "(unnamed)" for old, name, start, end in before
                    if old != clip and start < candidate.end_time - CLIP_TIME_TOLERANCE and
                    end > candidate.start_time + CLIP_TIME_TOLERANCE]
                return candidate, overlapped
        raise RuntimeError("Live did not create the copy at beat {0} on track '{1}'".format(
            destination_time, track.name))

    @staticmethod
    def _seconds_to_clip_time(clip, seconds):
        """Convert a time in the clip's audio file to the clip's own time unit.

        Unwarped clips already count in seconds of the file. Warped clips count
        in beats, mapped from the file through the warp markers; outside the
        first and last marker the nearest segment's tempo is extended.
        """
        if not clip.warping:
            return seconds
        points = []
        for marker in clip.warp_markers:
            if isinstance(marker, dict):
                points.append((marker["sample_time"], marker["beat_time"]))
            else:
                points.append((marker.sample_time, marker.beat_time))
        points.sort()
        if len(points) < 2:
            raise ValueError("Clip '{0}' is warped but has fewer than two warp markers; "
                             "cannot map seconds to beats".format(clip.name))
        index = 0
        while index < len(points) - 2 and seconds > points[index + 1][0]:
            index += 1
        (s0, b0), (s1, b1) = points[index], points[index + 1]
        return b0 + (seconds - s0) * (b1 - b0) / (s1 - s0)

    @staticmethod
    def _set_clip_window(clip, start, end):
        """Narrow an unlooped clip to [start, end) in the clip's time unit.

        Each bound is set in an order that never puts the start after the end,
        which Live refuses.
        """
        if start >= clip.loop_end:
            clip.loop_end = end
            clip.loop_start = start
        else:
            clip.loop_start = start
            clip.loop_end = end
        if start >= clip.end_marker:
            clip.end_marker = end
            clip.start_marker = start
        else:
            clip.start_marker = start
            clip.end_marker = end

    def _copy_arrangement_audio_region(self, params):
        """Copy part of an arrangement audio clip, by seconds of its file, to a new spot.

        A stepped handler (see _run_steps). The copy references the source
        clip's own audio file; nothing is rendered. It keeps the source's warp
        state, warp mode, warp markers, gain and pitch, so an unwarped source
        still plays at its original speed.
        """
        try:
            track, src = self._resolve_arrangement_clip(
                params.get("track_index", 0), params.get("clip_index"), params.get("clip_name"))
            if not src.is_audio_clip:
                raise ValueError("Clip '{0}' is a MIDI clip; region copy needs an audio "
                                 "clip".format(src.name))
            region_start = float(params.get("region_start", 0.0))
            region_end = float(params.get("region_end", 0.0))
            duration = float(src.sample_length) / float(src.sample_rate)
            if region_start < 0 or region_end <= region_start or \
                    region_end > duration + CLIP_TIME_TOLERANCE:
                raise ValueError(
                    "Region {0}-{1}s is not inside the clip's audio file (0-{2:.3f}s)".format(
                        region_start, region_end, duration))
            destination_time = float(params.get("destination_time", 0.0))

            source = self._clip_snapshot(src)
            window_start = self._seconds_to_clip_time(src, region_start)
            window_end = self._seconds_to_clip_time(src, region_end)
            if src.warping:
                reserved = window_end - window_start
            else:
                # Unwarped length in beats follows the tempo; bound it by Live's
                # fastest tempo so the staged clip can never be overwritten.
                reserved = (region_end - region_start) * MAX_TEMPO_BPM / 60.0
            self._check_arrangement_range(destination_time, reserved)
            source_length = src.end_time - src.start_time
            staging = self._staging_time(track, destination_time + reserved)
            staged, _ = self._duplicate_arrangement_clip(
                track, src, staging, max(source_length, reserved))
            yield
            try:
                if staged.looping:
                    staged.looping = False
                    yield
                self._set_clip_window(staged, window_start, window_end)
                yield
                trimmed = self._clip_snapshot(staged)
                expected = {"loop_start": window_start, "loop_end": window_end,
                            "start_marker": window_start, "end_marker": window_end}
                if src.warping:
                    expected["length"] = window_end - window_start
                wrong = self._snapshot_mismatches(expected, trimmed, sorted(expected))
                if wrong:
                    raise RuntimeError("Live did not narrow the copy to the region: " +
                                       "; ".join(wrong))
                copy, overlapped = self._duplicate_arrangement_clip(
                    track, staged, destination_time, reserved)
                yield
            finally:
                track.delete_clip(staged)

            final = self._clip_snapshot(copy)
            keys = ["loop_start", "loop_end", "start_marker", "end_marker", "looping"]
            if self._length_comparable(source):
                keys.append("length")
            wrong = self._snapshot_mismatches(source, final, AUDIO_CLIP_PROPERTIES) + \
                self._snapshot_mismatches(trimmed, final, keys)
            if wrong:
                track.delete_clip(copy)
                raise RuntimeError("The copy at beat {0} differs from what was asked, so it was "
                                   "removed: {1}".format(destination_time, "; ".join(wrong)))
            result = self._audio_clip_info(copy)
            result.update({
                "source_clip": src.name,
                "track": track.name,
                "region_start": region_start,
                "region_end": region_end,
                "overlapped_clips": overlapped,
            })
            return result
        except Exception as e:
            self.log_message("Error copying arrangement audio region: " + str(e))
            raise

    def _verified_duplicate(self, track, clip, expected, destination_time, length):
        """Duplicate *clip* and check the copy matches *expected*; drop it if not.

        A step generator for use with ``yield from``; returns the copy and the
        clips it landed on.
        """
        copy, overlapped = self._duplicate_arrangement_clip(
            track, clip, destination_time, length)
        yield
        keys = sorted(key for key in expected
                      if key != "length" or self._length_comparable(expected))
        wrong = self._snapshot_mismatches(expected, self._clip_snapshot(copy), keys)
        if wrong:
            track.delete_clip(copy)
            raise RuntimeError("The copy at beat {0} did not match the original, so it was "
                               "removed: {1}".format(destination_time, "; ".join(wrong)))
        return copy, overlapped

    def _move_arrangement_clip(self, params):
        """Move an arrangement clip: copy it, verify the copy, then delete the original.

        A stepped handler (see _run_steps). When the new spot overlaps the clip
        itself, the copy is first staged past the end of the
        track, so the original is never overwritten while it is still the only
        intact version.
        """
        try:
            track, src = self._resolve_arrangement_clip(
                params.get("track_index", 0), params.get("clip_index"), params.get("clip_name"))
            destination_time = float(params.get("destination_time", 0.0))
            source = self._clip_snapshot(src)
            reserved = self._reserved_length(src)
            original_start = src.start_time
            if abs(destination_time - original_start) <= CLIP_TIME_TOLERANCE:
                raise ValueError("Clip '{0}' is already at beat {1}".format(
                    src.name, destination_time))
            self._check_arrangement_range(destination_time, reserved)
            overlaps_itself = destination_time < src.end_time and \
                destination_time + reserved > original_start

            staged_at = None
            if overlaps_itself:
                staged_at = self._staging_time(track, destination_time + reserved)
                staged, _ = yield from self._verified_duplicate(
                    track, src, source, staged_at, reserved)
                track.delete_clip(src)
                yield
                try:
                    moved, overlapped = yield from self._verified_duplicate(
                        track, staged, source, destination_time, reserved)
                except Exception as e:
                    raise RuntimeError("{0}. The original was already replaced by an intact "
                                       "copy at beat {1} on track '{2}', which was kept".format(
                                           e, staged_at, track.name))
                track.delete_clip(staged)
            else:
                moved, overlapped = yield from self._verified_duplicate(
                    track, src, source, destination_time, reserved)
                track.delete_clip(src)
            yield

            result = self._audio_clip_info(moved)
            result.update({
                "track": track.name,
                "moved_from": original_start,
                "staged_at": staged_at,
                "overlapped_clips": overlapped,
            })
            return result
        except Exception as e:
            self.log_message("Error moving arrangement clip: " + str(e))
            raise

    def _set_arrangement_clip_property(self, track_index, clip_index, property_name, value,
                                       clip_name=None):
        """Set a property on an arrangement clip addressed by index or name.

        The returned clip_name is the clip's name before the change, so the
        caller can report which clip was actually modified.
        """
        try:
            ALLOWED = ("name", "muted", "color", "looping", "loop_start", "loop_end",
                       "gain", "pitch_coarse", "pitch_fine", "warping", "warp_mode")
            if property_name not in ALLOWED:
                raise ValueError("Property '{0}' not allowed. Allowed: {1}".format(
                    property_name, ", ".join(ALLOWED)))
            track, clip = self._resolve_arrangement_clip(track_index, clip_index, clip_name)
            resolved_name = clip.name
            setattr(clip, property_name, value)
            return {"clip_name": resolved_name, "property": property_name,
                    "value": getattr(clip, property_name)}
        except Exception as e:
            self.log_message("Error setting arrangement clip property: " + str(e))
            raise

    # Arrangement clip notes, trim and split.
    #
    # Live's API has no call that splits an arrangement clip or sets its end:
    # start_time and end_time are read-only. What it does have is the way a
    # duplicate lands: a clip duplicated onto part of another clip cuts that
    # part out, as pasting does, and the clip it cut keeps playing the rest as
    # before. A split builds the right-hand piece past the end of the track,
    # from a copy whose left part a second copy cuts away, then duplicates the
    # piece to the split point, where it cuts the original. Shortening a clip
    # is a split whose right-hand piece is then deleted. Until the result has
    # been checked, a verified backup copy waits past the end of the track,
    # and it is put back in the clip's place if the check fails.

    # Most note events a clip check will enumerate before refusing; a tiny
    # loop repeated across a long clip would otherwise run unbounded.
    MAX_NOTE_EVENTS = 100000

    @staticmethod
    def _require_midi_clip(clip):
        if not clip.is_midi_clip:
            raise ValueError("Clip '{0}' is an audio clip; notes need a MIDI clip".format(
                clip.name))

    @staticmethod
    def _note_fields(note):
        """Pitch, start, duration, velocity and mute of a Live note (object or dict)."""
        if isinstance(note, dict):
            value = note.get
        else:
            value = lambda key: getattr(note, key, None)
        return {"pitch": value("pitch"), "start_time": value("start_time"),
                "duration": value("duration"), "velocity": value("velocity"),
                "mute": bool(value("mute"))}

    @staticmethod
    def _clip_note_window(clip, start=None, end=None):
        """The clip-time range [low, high) to read or remove notes in.

        By default it is the part of the clip that plays: from loop start to
        loop end for an unlooped clip (Live's clip start and end), and from
        the earlier of start marker and loop start to loop end for a looped
        one.
        """
        if clip.looping:
            low, high = min(clip.start_marker, clip.loop_start), clip.loop_end
        else:
            low, high = clip.loop_start, clip.loop_end
        low = low if start is None else float(start)
        high = high if end is None else float(end)
        if high <= low:
            raise ValueError("Note range end {0} must be after its start {1}".format(high, low))
        return low, high

    def _clip_notes(self, clip, low, high, from_pitch=0, pitch_span=128):
        """Notes starting in [low, high) of clip time, sorted by start then pitch."""
        notes = [self._note_fields(note)
                 for note in clip.get_notes_extended(from_pitch, pitch_span, low, high - low)]
        notes.sort(key=lambda note: (note["start_time"], note["pitch"]))
        return notes

    @staticmethod
    def _clip_segments(clip):
        """The clip-time segments an arrangement clip plays, in order.

        Each item is (song_start, clip_from, clip_to): clip time clip_from
        plays at song beat song_start, which is always before the clip's end. An unlooped clip plays loop start to
        loop end once; a looped clip plays from its start marker to its loop
        end, then its loop over and over until its right edge.
        """
        start, end = clip.start_time, clip.end_time
        if not clip.looping:
            yield start, clip.loop_start, clip.loop_end
            return
        loop_start, loop_end = clip.loop_start, clip.loop_end
        loop_length = loop_end - loop_start
        if loop_length <= 0:
            return
        first = clip.start_marker if clip.start_marker < loop_end else loop_start
        yield start, first, loop_end
        song = start + (loop_end - first)
        while song < end:
            yield song, loop_start, loop_end
            song += loop_length

    def _first_song_time(self, clip, time):
        """The song beat where clip time *time* first plays, or None if it never does."""
        end = clip.end_time
        for song, clip_from, clip_to in self._clip_segments(clip):
            if clip_from <= time < clip_to:
                when = song + (time - clip_from)
                return when if when < end else None
        return None

    def _segment_note_events(self, clip, segments, end):
        """Notes *clip* plays across (song_start, clip_from, clip_to) segments before *end*."""
        notes = self._clip_notes(clip, -MAX_ARRANGEMENT_TIME, 2 * MAX_ARRANGEMENT_TIME)
        events = []
        for song, clip_from, clip_to in segments:
            for note in notes:
                when = song + (note["start_time"] - clip_from)
                if clip_from <= note["start_time"] < clip_to and when < end:
                    events.append((round(when, 6), note["pitch"], round(note["duration"], 6),
                                   round(float(note["velocity"]), 6), note["mute"]))
            if len(events) > self.MAX_NOTE_EVENTS:
                raise ValueError("Clip '{0}' plays more than {1} notes; too many to "
                                 "verify".format(clip.name, self.MAX_NOTE_EVENTS))
        return sorted(events)

    def _note_events(self, clip):
        """Every note a MIDI clip plays, as (song beat, pitch, duration, velocity, mute)."""
        return self._segment_note_events(clip, self._clip_segments(clip), clip.end_time)

    def _clip_reply(self, track, clip):
        """A clip's info, with its current index on the track."""
        info = self._audio_clip_info(clip)
        info["index"] = next(
            (i for i, c in enumerate(track.arrangement_clips) if c == clip), None)
        return info

    def _get_arrangement_clip_notes(self, params):
        """Read the notes of an arrangement MIDI clip.

        Each note gives its start in clip beats and the song beat where it
        first plays (None when it never plays, e.g. hidden past the end).
        """
        try:
            track, clip = self._resolve_arrangement_clip(
                params.get("track_index", 0), params.get("clip_index"), params.get("clip_name"))
            self._require_midi_clip(clip)
            low, high = self._clip_note_window(clip, params.get("start"), params.get("end"))
            notes = self._clip_notes(clip, low, high)
            for note in notes:
                note["song_time"] = self._first_song_time(clip, note["start_time"])
            return {
                "track": track.name,
                "clip": self._clip_reply(track, clip),
                "range_start": low,
                "range_end": high,
                "note_count": len(notes),
                "notes": notes,
            }
        except Exception as e:
            self.log_message("Error reading arrangement clip notes: " + str(e))
            raise

    def _remove_arrangement_clip_notes(self, params):
        """Remove the notes that start in a clip-time range, optionally of one pitch.

        A stepped handler (see _run_steps): after Live has applied the removal
        the range is read again, and any note still there is an error.
        """
        try:
            track, clip = self._resolve_arrangement_clip(
                params.get("track_index", 0), params.get("clip_index"), params.get("clip_name"))
            self._require_midi_clip(clip)
            low, high = self._clip_note_window(clip, params.get("start"), params.get("end"))
            pitch = params.get("pitch")
            from_pitch, pitch_span = (int(pitch), 1) if pitch is not None else (0, 128)
            removed = self._clip_notes(clip, low, high, from_pitch, pitch_span)
            clip.remove_notes_extended(from_pitch, pitch_span, low, high - low)
            yield
            left = self._clip_notes(clip, low, high, from_pitch, pitch_span)
            if left:
                raise RuntimeError("Live left {0} note(s) starting in {1}-{2}".format(
                    len(left), low, high))
            remaining = self._clip_notes(clip, -MAX_ARRANGEMENT_TIME, 2 * MAX_ARRANGEMENT_TIME)
            return {
                "track": track.name,
                "clip": self._clip_reply(track, clip),
                "range_start": low,
                "range_end": high,
                "pitch": pitch,
                "removed": len(removed),
                "removed_notes": removed,
                "remaining": len(remaining),
            }
        except Exception as e:
            self.log_message("Error removing arrangement clip notes: " + str(e))
            raise

    @staticmethod
    def _set_range(clip, low_name, high_name, low, high):
        """Set a clip's start/end pair in an order Live accepts (start never after end)."""
        if low >= getattr(clip, high_name):
            setattr(clip, high_name, high)
            setattr(clip, low_name, low)
        else:
            setattr(clip, low_name, low)
            setattr(clip, high_name, high)

    def _put_window_back(self, clip, snapshot):
        self._set_range(clip, "loop_start", "loop_end",
                        snapshot["loop_start"], snapshot["loop_end"])
        self._set_range(clip, "start_marker", "end_marker",
                        snapshot["start_marker"], snapshot["end_marker"])

    def _set_arrangement_clip_bounds(self, params):
        """Set an arrangement clip's start and/or end marker, keeping its loop state.

        A stepped handler (see _run_steps). A looped clip keeps its looping,
        loop start and loop end; only its markers move. An unlooped clip plays
        from its loop start to its loop end, so those move with the markers.
        If Live changes anything else, the clip is put back and it is an error.
        """
        try:
            track, clip = self._resolve_arrangement_clip(
                params.get("track_index", 0), params.get("clip_index"), params.get("clip_name"))
            start_marker, end_marker = params.get("start_marker"), params.get("end_marker")
            if start_marker is None and end_marker is None:
                raise ValueError("Give start_marker, end_marker or both")
            before = self._clip_snapshot(clip)
            new_start = before["start_marker"] if start_marker is None else float(start_marker)
            new_end = before["end_marker"] if end_marker is None else float(end_marker)
            if new_end <= new_start:
                raise ValueError("End marker {0} must be after start marker {1}".format(
                    new_end, new_start))
            expected = {"looping": before["looping"], "start_marker": new_start,
                        "end_marker": new_end}
            self._set_range(clip, "start_marker", "end_marker", new_start, new_end)
            if before["looping"]:
                expected.update(loop_start=before["loop_start"], loop_end=before["loop_end"])
            else:
                self._set_range(clip, "loop_start", "loop_end", new_start, new_end)
                expected.update(loop_start=new_start, loop_end=new_end)
            yield
            wrong = self._snapshot_mismatches(expected, self._clip_snapshot(clip),
                                              sorted(expected))
            if wrong:
                self._put_window_back(clip, before)
                yield
                raise RuntimeError("Live did not set the markers as asked, so the clip's "
                                   "markers and loop were put back: " + "; ".join(wrong))
            return {
                "track": track.name,
                "clip": self._clip_reply(track, clip),
                "previous": {key: before[key] for key in
                             ("start_marker", "end_marker", "loop_start", "loop_end")},
                "previous_end_time": before["length"] + clip.start_time,
            }
        except Exception as e:
            self.log_message("Error setting arrangement clip bounds: " + str(e))
            raise

    @staticmethod
    def _clip_at(track, time, exclude=()):
        """The arrangement clip on *track* that starts at *time*."""
        for clip in track.arrangement_clips:
            if abs(clip.start_time - time) <= CLIP_TIME_TOLERANCE and \
                    not any(clip == other for other in exclude):
                return clip
        raise RuntimeError("No clip starts at beat {0} on track '{1}'".format(time, track.name))

    @staticmethod
    def _units_per_beat(clip):
        """Clip-time units per song beat: seconds for unwarped audio, else beats."""
        if clip.is_audio_clip and not clip.warping:
            return (clip.loop_end - clip.loop_start) / (clip.end_time - clip.start_time)
        return 1.0

    def _clip_time_at(self, clip, beat):
        """The clip time that plays at song beat *beat* inside the clip."""
        units = self._units_per_beat(clip)
        for song, clip_from, clip_to in self._clip_segments(clip):
            span = (clip_to - clip_from) / units
            if song <= beat < song + span:
                return clip_from + (beat - song) * units
        raise ValueError("Beat {0} is not inside clip '{1}'".format(beat, clip.name))

    def _delete_if_present(self, track, clip):
        if clip is not None and any(c == clip for c in track.arrangement_clips):
            track.delete_clip(clip)

    def _split_steps(self, track, clip, beat):
        """Split *clip* at song beat *beat*; a step generator returning (left, right).

        Raises, with the original put back from the backup copy, if Live's
        result differs from the original anywhere except where it was cut.
        """
        start, end = clip.start_time, clip.end_time
        if not start + CLIP_TIME_TOLERANCE < beat < end - CLIP_TIME_TOLERANCE:
            raise ValueError("Beat {0} is not inside clip '{1}' (beats {2}-{3})".format(
                beat, clip.name, start, end))
        length = end - start
        cut = beat - start
        before = self._clip_snapshot(clip)
        right_start_marker = self._clip_time_at(clip, beat)
        events = self._note_events(clip) if clip.is_midi_clip else None
        backup_at = self._staging_time(track, end)
        # The right-hand piece is built at piece_at; the copy that cuts its left
        # part off sits just before it, so leave a clip's length free there.
        piece_at = backup_at + length + STAGING_GAP_BEATS + length
        self._check_arrangement_range(piece_at, length)

        backup, _ = yield from self._verified_duplicate(track, clip, before, backup_at, length)
        copy = cutter = piece = None
        placed = False
        try:
            copy, _ = yield from self._verified_duplicate(track, clip, before, piece_at, length)
            cutter, _ = self._duplicate_arrangement_clip(track, clip, piece_at + cut - length,
                                                         length)
            yield
            track.delete_clip(cutter)
            cutter = None
            yield
            piece = self._clip_at(track, piece_at + cut)
            placed = True
            right, _ = self._duplicate_arrangement_clip(track, piece, beat, end - beat)
            yield
            track.delete_clip(piece)
            piece = None
            yield
            left = self._clip_at(track, start)
            right = self._clip_at(track, beat)
            wrong = self._split_mismatches(track, before, events, left, right, start, beat, end,
                                           right_start_marker)
            if wrong:
                raise RuntimeError("Live's split differs from the original: " + "; ".join(wrong))
        except Exception as e:
            for leftover in (copy, cutter, piece):
                self._delete_if_present(track, leftover)
            if not placed:
                # Nothing has touched the original yet; only the backup goes.
                track.delete_clip(backup)
                yield
                raise RuntimeError("{0}. The original clip was not changed".format(e))
            restored = yield from self._restore_from_backup(track, backup, before, start, end)
            raise RuntimeError("{0}. {1}".format(e, restored))
        track.delete_clip(backup)
        yield
        return left, right

    def _split_mismatches(self, track, before, events, left, right, start, beat, end,
                          right_start_marker):
        """What differs between the two pieces and the original clip they came from."""
        wrong = []
        between = [c for c in track.arrangement_clips
                   if c.start_time < end - CLIP_TIME_TOLERANCE and
                   c.end_time > start + CLIP_TIME_TOLERANCE and c != left and c != right]
        if between:
            wrong.append("{0} other clip(s) inside the original's range".format(len(between)))
        same = ["name", "is_audio", "muted", "color", "looping"]
        if before["is_audio"]:
            same += list(AUDIO_CLIP_PROPERTIES)
        left_expected = dict(before, length=beat - start)
        right_expected = dict(before, length=end - beat)
        left_keys = same + ["length", "start_marker"]
        right_keys = same + ["length"]
        if before["looping"]:
            left_keys += ["loop_start", "loop_end"]
            right_keys += ["loop_start", "loop_end"]
        else:
            left_keys += ["loop_start"]
            right_keys += ["loop_end"]
        if before["is_audio"]:
            right_expected["start_marker"] = right_start_marker
            right_keys.append("start_marker")
        if not self._length_comparable(before):
            left_keys.remove("length")
            right_keys.remove("length")
        wrong += ["left " + w for w in self._snapshot_mismatches(
            left_expected, self._clip_snapshot(left), left_keys)]
        wrong += ["right " + w for w in self._snapshot_mismatches(
            right_expected, self._clip_snapshot(right), right_keys)]
        for name, clip, edge, expected_edge in (("left", left, left.end_time, beat),
                                                ("right", right, right.end_time, end)):
            if abs(edge - expected_edge) > CLIP_TIME_TOLERANCE:
                wrong.append("{0} ends at beat {1}, not {2}".format(name, edge, expected_edge))
        if events is not None:
            pieces = sorted(self._note_events(left) + self._note_events(right))
            if pieces != events:
                wrong.append("the pieces play {0} note(s) where the original played {1} "
                             "(or at other times)".format(len(pieces), len(events)))
        return wrong

    def _restore_from_backup(self, track, backup, before, start, end):
        """Put the backup copy back in the original's place; a step generator.

        Returns a sentence saying what was done, for the error message.
        """
        try:
            for clip in list(track.arrangement_clips):
                if clip != backup and clip.start_time < end - CLIP_TIME_TOLERANCE and \
                        clip.end_time > start + CLIP_TIME_TOLERANCE:
                    track.delete_clip(clip)
            yield
            yield from self._verified_duplicate(track, backup, before, start, end - start)
            track.delete_clip(backup)
            yield
            return "The original clip was put back at beat {0}".format(start)
        except Exception as e:
            return ("Putting the original back failed ({0}); an intact copy is kept at beat {1} "
                    "on track '{2}'".format(e, backup.start_time, track.name))

    @staticmethod
    def _required_beat(params, name):
        value = params.get(name)
        if value is None:
            raise ValueError("Give {0}, in song beats".format(name))
        return float(value)

    # ── Arrangement audio clip warp markers ──────────────────────────────

    @staticmethod
    def _require_int_param(params, name):
        value = params.get(name)
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("{0} must be an integer".format(name))
        return value

    @staticmethod
    def _require_finite_float_param(params, name):
        value = params.get(name)
        if isinstance(value, bool) or value is None:
            raise ValueError("{0} must be a finite number".format(name))
        try:
            num = float(value)
        except (TypeError, ValueError):
            raise ValueError("{0} must be a finite number".format(name))
        if math.isnan(num) or math.isinf(num):
            raise ValueError("{0} must be a finite number".format(name))
        return num

    def _resolve_warped_audio_clip(self, track_index, clip_index):
        """Resolve an arrangement clip and require that it is a warped audio clip."""
        tracks = list(self._song.tracks)
        if track_index < 0 or track_index >= len(tracks):
            range_hint = " (1-{0})".format(len(tracks)) if tracks else ""
            raise IndexError(
                "track_index {0} is out of range: the Set has {1} track(s){2}".format(
                    track_index + 1, len(tracks), range_hint))
        track = tracks[track_index]
        clips = list(track.arrangement_clips)
        if clip_index < 0 or clip_index >= len(clips):
            range_hint = " (1-{0})".format(len(clips)) if clips else ""
            raise IndexError(
                "clip_index {0} is out of range: track '{1}' has {2} arrangement clip(s){3}".format(
                    clip_index + 1, track.name, len(clips), range_hint))
        clip = clips[clip_index]
        clip_label = clip.name or "(unnamed)"
        if not getattr(clip, "is_audio_clip", False):
            raise ValueError(
                "Clip '{0}' (clip_index {1}) on track '{2}' is not an audio clip; "
                "warp markers are only supported on warped audio clips".format(
                    clip_label, clip_index + 1, track.name))
        if not getattr(clip, "warping", False):
            raise ValueError(
                "Clip '{0}' (clip_index {1}) on track '{2}' is not warped; "
                "enable warping on the clip before reading or editing warp markers".format(
                    clip_label, clip_index + 1, track.name))
        return track, clip

    @staticmethod
    def _read_warp_markers(clip):
        """Return a clip's warp markers as [{beat_time, sample_time}] sorted by beat_time."""
        markers = []
        for marker in clip.warp_markers:
            if isinstance(marker, dict):
                beat_time = float(marker["beat_time"])
                sample_time = float(marker["sample_time"])
            else:
                beat_time = float(marker.beat_time)
                sample_time = float(marker.sample_time)
            markers.append({
                "beat_time": beat_time,
                "sample_time": sample_time,
            })
        markers.sort(key=lambda m: m["beat_time"])
        return markers

    @staticmethod
    def _find_warp_marker_index(markers, beat_time, tolerance=WARP_MARKER_TOLERANCE):
        """Return the index of the warp marker closest to beat_time within tolerance, or None."""
        best_idx = None
        best_dist = None
        for idx, marker in enumerate(markers):
            dist = abs(marker["beat_time"] - beat_time)
            if dist <= tolerance and (best_dist is None or dist < best_dist):
                best_idx = idx
                best_dist = dist
        return best_idx

    @staticmethod
    def _format_existing_beats(markers):
        if not markers:
            return "none"
        return ", ".join("{0:.6g}".format(m["beat_time"]) for m in markers)

    @staticmethod
    def _make_warp_marker(sample_time, beat_time):
        """Build a Live.Clip.WarpMarker(sample_time, beat_time) specification."""
        import Live
        return Live.Clip.WarpMarker(float(sample_time), float(beat_time))

    def _call_add_warp_marker(self, clip, beat_time, sample_time=None):
        """Invoke Live's Clip.add_warp_marker(Live.Clip.WarpMarker(sample_time, beat_time)).

        Clip.beat_to_sample_time returns sample frames, while WarpMarker.sample_time
        is in seconds of the audio file, so convert via clip.sample_rate when
        sample_time is omitted. Returns the resolved sample_time in seconds.
        """
        if sample_time is None:
            sample_rate = float(clip.sample_rate)
            if math.isnan(sample_rate) or math.isinf(sample_rate) or sample_rate <= 0.0:
                raise RuntimeError("Clip has invalid sample_rate: {0}".format(sample_rate))
            sample_frames = float(clip.beat_to_sample_time(float(beat_time)))
            if math.isnan(sample_frames) or math.isinf(sample_frames):
                raise RuntimeError(
                    "Clip returned non-finite sample_frames for beat_time {0}: {1}".format(
                        beat_time, sample_frames))
            sample_time = sample_frames / sample_rate
            if math.isnan(sample_time) or math.isinf(sample_time):
                raise RuntimeError(
                    "Clip produced non-finite sample_time for beat_time {0}: {1}".format(
                        beat_time, sample_time))
        resolved_sample_time = float(sample_time)
        marker = self._make_warp_marker(resolved_sample_time, beat_time)
        clip.add_warp_marker(marker)
        return resolved_sample_time

    def _get_clip_warp_markers(self, params):
        """Read all warp markers of a warped arrangement audio clip."""
        try:
            track_index = self._require_int_param(params, "track_index")
            clip_index = self._require_int_param(params, "clip_index")
            track, clip = self._resolve_warped_audio_clip(track_index, clip_index)
            markers = self._read_warp_markers(clip)
            return {
                "track_index": track_index,
                "track_name": track.name,
                "clip_index": clip_index,
                "clip_name": clip.name,
                "warp_markers": markers,
            }
        except Exception as e:
            self.log_message("Error getting clip warp markers: " + str(e))
            raise

    def _add_warp_marker(self, params):
        """Add a warp marker to a warped arrangement audio clip and read markers back."""
        try:
            track_index = self._require_int_param(params, "track_index")
            clip_index = self._require_int_param(params, "clip_index")
            beat_time = self._require_finite_float_param(params, "beat_time")
            raw_sample_time = params.get("sample_time")
            sample_time = None
            if raw_sample_time is not None:
                sample_time = self._require_finite_float_param(params, "sample_time")
                if sample_time < 0.0:
                    raise ValueError("sample_time must be >= 0, got {0}".format(sample_time))
            track, clip = self._resolve_warped_audio_clip(track_index, clip_index)
            clip_label = clip.name or "(unnamed)"
            before = self._read_warp_markers(clip)
            existing_idx = self._find_warp_marker_index(before, beat_time)
            if existing_idx is not None:
                raise ValueError(
                    "A warp marker already exists at beat_time {0} on clip '{1}'".format(
                        before[existing_idx]["beat_time"], clip_label))
            if sample_time is not None:
                prev_marker = None
                next_marker = None
                for marker in before:
                    if marker["beat_time"] < beat_time:
                        prev_marker = marker
                    elif marker["beat_time"] > beat_time and next_marker is None:
                        next_marker = marker
                if prev_marker is not None and sample_time <= prev_marker["sample_time"]:
                    raise ValueError(
                        "sample_time {0} at beat_time {1} must be greater than the previous "
                        "warp marker's sample_time {2} (at beat_time {3})".format(
                            sample_time, beat_time,
                            prev_marker["sample_time"], prev_marker["beat_time"]))
                if next_marker is not None and sample_time >= next_marker["sample_time"]:
                    raise ValueError(
                        "sample_time {0} at beat_time {1} must be less than the next "
                        "warp marker's sample_time {2} (at beat_time {3})".format(
                            sample_time, beat_time,
                            next_marker["sample_time"], next_marker["beat_time"]))
            expected_sample_time = self._call_add_warp_marker(clip, beat_time, sample_time)
            yield
            after = self._read_warp_markers(clip)
            added_idx = self._find_warp_marker_index(after, beat_time)
            if len(after) != len(before) + 1 or added_idx is None:
                raise RuntimeError(
                    "Live did not add a warp marker at beat_time {0} on clip '{1}'".format(
                        beat_time, clip_label))
            added = after[added_idx]
            if abs(added["sample_time"] - expected_sample_time) > WARP_SAMPLE_TIME_TOLERANCE:
                raise RuntimeError(
                    "Live placed warp marker at beat_time {0} with sample_time {1}, "
                    "not requested {2}".format(
                        added["beat_time"], added["sample_time"], expected_sample_time))
            return {
                "track_index": track_index,
                "track_name": track.name,
                "clip_index": clip_index,
                "clip_name": clip.name,
                "added": added,
                "before": before,
                "after": after,
            }
        except Exception as e:
            self.log_message("Error adding warp marker: " + str(e))
            raise

    def _move_warp_marker(self, params):
        """Move an existing warp marker by beat_time_distance and read markers back."""
        try:
            track_index = self._require_int_param(params, "track_index")
            clip_index = self._require_int_param(params, "clip_index")
            beat_time = self._require_finite_float_param(params, "beat_time")
            distance = self._require_finite_float_param(params, "beat_time_distance")
            track, clip = self._resolve_warped_audio_clip(track_index, clip_index)
            clip_label = clip.name or "(unnamed)"
            before = self._read_warp_markers(clip)
            idx = self._find_warp_marker_index(before, beat_time)
            if idx is None:
                raise ValueError(
                    "No warp marker found at beat_time {0} on clip '{1}' "
                    "(existing beat_times: {2})".format(
                        beat_time, clip_label, self._format_existing_beats(before)))
            old_beat = before[idx]["beat_time"]
            old_sample = before[idx]["sample_time"]
            target_beat = old_beat + distance
            if idx > 0:
                prev_beat = before[idx - 1]["beat_time"]
                if target_beat <= prev_beat + WARP_MARKER_MIN_GAP:
                    raise ValueError(
                        "Cannot move warp marker at beat_time {0} by {1} (to {2}): "
                        "would cross or reach the previous warp marker at beat_time {3}".format(
                            old_beat, distance, target_beat, prev_beat))
            if idx < len(before) - 1:
                next_beat = before[idx + 1]["beat_time"]
                if target_beat >= next_beat - WARP_MARKER_MIN_GAP:
                    raise ValueError(
                        "Cannot move warp marker at beat_time {0} by {1} (to {2}): "
                        "would cross or reach the next warp marker at beat_time {3}".format(
                            old_beat, distance, target_beat, next_beat))
            if distance != 0.0:
                clip.move_warp_marker(old_beat, distance)
                yield
            after = self._read_warp_markers(clip)
            if len(after) != len(before):
                raise RuntimeError(
                    "Live did not move warp marker from beat_time {0} to {1} on clip '{2}' "
                    "(marker count changed from {3} to {4})".format(
                        old_beat, target_beat, clip_label, len(before), len(after)))
            moved_marker = after[idx]
            beat_tolerance = (
                min(WARP_MARKER_TOLERANCE, abs(distance) / 2.0)
                if distance != 0.0
                else WARP_MARKER_TOLERANCE
            )
            if abs(moved_marker["beat_time"] - target_beat) > beat_tolerance:
                raise RuntimeError(
                    "Live did not move warp marker from beat_time {0} to {1} on clip '{2}'".format(
                        old_beat, target_beat, clip_label))
            if abs(moved_marker["sample_time"] - old_sample) > WARP_SAMPLE_TIME_TOLERANCE:
                raise RuntimeError(
                    "Live moved warp marker from beat_time {0} to {1} on clip '{2}', "
                    "but sample_time shifted from {3} to {4}".format(
                        old_beat, moved_marker["beat_time"], clip_label,
                        old_sample, moved_marker["sample_time"]))
            return {
                "track_index": track_index,
                "track_name": track.name,
                "clip_index": clip_index,
                "clip_name": clip.name,
                "moved": {
                    "from_beat_time": old_beat,
                    "to_beat_time": moved_marker["beat_time"],
                    "beat_time_distance": distance,
                    "sample_time": moved_marker["sample_time"],
                },
                "before": before,
                "after": after,
            }
        except Exception as e:
            self.log_message("Error moving warp marker: " + str(e))
            raise

    def _remove_warp_marker(self, params):
        """Remove an existing warp marker at beat_time and read markers back."""
        try:
            track_index = self._require_int_param(params, "track_index")
            clip_index = self._require_int_param(params, "clip_index")
            beat_time = self._require_finite_float_param(params, "beat_time")
            track, clip = self._resolve_warped_audio_clip(track_index, clip_index)
            clip_label = clip.name or "(unnamed)"
            before = self._read_warp_markers(clip)
            idx = self._find_warp_marker_index(before, beat_time)
            if idx is None:
                raise ValueError(
                    "No warp marker found at beat_time {0} on clip '{1}' "
                    "(existing beat_times: {2})".format(
                        beat_time, clip_label, self._format_existing_beats(before)))
            removed = before[idx]
            clip.remove_warp_marker(removed["beat_time"])
            yield
            after = self._read_warp_markers(clip)
            before_near = sum(
                1 for marker in before
                if abs(marker["beat_time"] - removed["beat_time"]) <= WARP_MARKER_TOLERANCE
            )
            after_near = sum(
                1 for marker in after
                if abs(marker["beat_time"] - removed["beat_time"]) <= WARP_MARKER_TOLERANCE
            )
            if len(after) != len(before) - 1 or after_near != before_near - 1:
                raise RuntimeError(
                    "Live did not remove warp marker at beat_time {0} on clip '{1}'".format(
                        removed["beat_time"], clip_label))
            return {
                "track_index": track_index,
                "track_name": track.name,
                "clip_index": clip_index,
                "clip_name": clip.name,
                "removed": removed,
                "before": before,
                "after": after,
            }
        except Exception as e:
            self.log_message("Error removing warp marker: " + str(e))
            raise

    def _split_arrangement_clip(self, params):
        """Split an arrangement clip (MIDI or audio) at a song beat.

        A stepped handler (see _run_steps); the reply holds both pieces.
        """
        try:
            track, clip = self._resolve_arrangement_clip(
                params.get("track_index", 0), params.get("clip_index"), params.get("clip_name"))
            beat = self._required_beat(params, "beat")
            original = {"start_time": clip.start_time, "end_time": clip.end_time}
            left, right = yield from self._split_steps(track, clip, beat)
            return {
                "track": track.name,
                "split_at": beat,
                "original": original,
                "left": self._clip_reply(track, left),
                "right": self._clip_reply(track, right),
            }
        except Exception as e:
            self.log_message("Error splitting arrangement clip: " + str(e))
            raise

    def _set_arrangement_clip_end(self, params):
        """Move an arrangement clip's right edge to a song beat, keeping its loop state.

        A stepped handler (see _run_steps). Shortening splits the clip at the
        new end and deletes the right-hand piece, so a looped clip keeps its
        loop exactly. Lengthening works for an unlooped clip, by moving its
        loop end and end marker; Live's API has no call that lengthens a
        looped arrangement clip, so that is refused.
        """
        try:
            track, clip = self._resolve_arrangement_clip(
                params.get("track_index", 0), params.get("clip_index"), params.get("clip_name"))
            end_beat = self._required_beat(params, "end_beat")
            start, end = clip.start_time, clip.end_time
            if end_beat <= start + CLIP_TIME_TOLERANCE:
                raise ValueError("End beat {0} must be after the clip's start (beat {1})".format(
                    end_beat, start))
            reply = {"track": track.name, "previous_end_time": end}
            if abs(end_beat - end) <= CLIP_TIME_TOLERANCE:
                reply.update(clip=self._clip_reply(track, clip), method="unchanged")
                return reply
            if end_beat < end:
                left, right = yield from self._split_steps(track, clip, end_beat)
                track.delete_clip(right)
                yield
                reply.update(clip=self._clip_reply(track, left), method="split")
                return reply
            if clip.looping:
                raise ValueError(
                    "Clip '{0}' is looped: Live's API has no call that lengthens a looped "
                    "arrangement clip, and its loop and markers do not set its length. Only "
                    "shortening keeps a looped clip's loop".format(clip.name))
            blocking = [c.name or "(unnamed)" for c in track.arrangement_clips
                        if c != clip and c.start_time < end_beat - CLIP_TIME_TOLERANCE and
                        c.end_time > end + CLIP_TIME_TOLERANCE]
            if blocking:
                raise ValueError("Lengthening clip '{0}' to beat {1} would run into {2}".format(
                    clip.name, end_beat, ", ".join(blocking)))
            before = self._clip_snapshot(clip)
            new_end = clip.loop_end + (end_beat - end) * self._units_per_beat(clip)
            self._set_range(clip, "loop_start", "loop_end", clip.loop_start, new_end)
            self._set_range(clip, "start_marker", "end_marker", clip.start_marker, new_end)
            yield
            after = self._clip_snapshot(clip)
            wrong = self._snapshot_mismatches(before, after, ["looping", "loop_start",
                                                              "start_marker"])
            if abs(clip.end_time - end_beat) > CLIP_TIME_TOLERANCE:
                wrong.append("end: expected beat {0}, got {1}".format(end_beat, clip.end_time))
            if wrong:
                self._put_window_back(clip, before)
                yield
                raise RuntimeError("Live did not lengthen the clip as asked, so it was put "
                                   "back: " + "; ".join(wrong))
            reply.update(clip=self._clip_reply(track, clip), method="markers")
            return reply
        except Exception as e:
            self.log_message("Error setting arrangement clip end: " + str(e))
            raise

    # Comping: copy a region of a take lane onto the main lane.
    #
    # Live comps by copying what a take lane plays in a time range onto the
    # main lane, in place of what the main lane played there. The script API
    # has no comp call, so this is built like the copy and split handlers.
    # Each take-lane clip the range touches is copied past the end of the
    # track, as a new clip from its own file or notes, and narrowed to its
    # part of the range; each main-lane clip the range touches is backed up
    # there too. Nothing that already exists has changed yet. Then each
    # narrowed copy is duplicated into place, where it
    # cuts out what it lands on: a clip it covers goes, a clip it overlaps
    # keeps the rest. Main-lane material left where the lane has no clip
    # inside the range is split off and deleted. The result is read back; if
    # it is wrong, the backups are put back in their places.

    @staticmethod
    def _finite_beat(params, name, default=None):
        value = params.get(name, default)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or \
                math.isnan(value) or math.isinf(value):
            raise ValueError("{0} must be a number of beats".format(name))
        return float(value)

    def _take_lanes_state(self, track):
        """Everything a comp must leave unchanged on a track's take lanes."""
        state = []
        for lane in track.take_lanes:
            clips = []
            for clip in lane.arrangement_clips:
                snap = self._clip_snapshot(clip)
                snap["start_time"] = clip.start_time
                clips.append(snap)
            state.append({"name": lane.name, "clips": clips})
        return state

    def _comp_request(self, params):
        """Check a comp request and work out its pieces, changing nothing.

        Each piece is one take-lane clip's part of the range: the song beats
        it covers and the clip-time window that plays there.
        """
        track = self._take_lane_track(params)
        lanes = list(track.take_lanes)
        lane_index = params.get("lane_index")
        if isinstance(lane_index, bool) or not isinstance(lane_index, int) or \
                not 0 <= lane_index < len(lanes):
            # Messages number lanes from 1, as the MCP tool's caller does.
            number = lane_index + 1 if type(lane_index) is int else lane_index
            raise IndexError("Take lane {0} does not exist: track '{1}' has {2} take "
                             "lane(s)".format(number, track.name, len(lanes)))
        song = self._song
        if self._safe_attr(song, "record_mode", False) and \
                self._safe_attr(song, "is_playing", False):
            raise RuntimeError("Live is recording in the Arrangement; stop the recording "
                               "before comping")
        start = self._finite_beat(params, "start_time")
        end = self._finite_beat(params, "end_time")
        shift = self._finite_beat(params, "shift_beats", 0.0)
        if start < 0:
            raise ValueError("start_time {0} is before the start of the song".format(start))
        if end <= start + CLIP_TIME_TOLERANCE:
            raise ValueError("The range {0}-{1} is empty or inverted: end_time must be after "
                             "start_time".format(start, end))
        self._check_arrangement_range(start + shift, end - start)
        lane = lanes[lane_index]
        pieces = []
        for clip_index, clip in enumerate(lane.arrangement_clips):
            low, high = max(start, clip.start_time), min(end, clip.end_time)
            if high - low <= CLIP_TIME_TOLERANCE:
                continue
            whole = low <= clip.start_time + CLIP_TIME_TOLERANCE and \
                high >= clip.end_time - CLIP_TIME_TOLERANCE
            span = clip.end_time - clip.start_time
            if clip.looping and not self._plays_once(clip, span):
                # A copy is a new clip, and the API cannot set a looped clip's length.
                raise ValueError(
                    "Take-lane clip '{0}' (beats {1}-{2}) is looped; turn its loop off to "
                    "comp it".format(clip.name, clip.start_time, clip.end_time))
            if whole and not clip.looping:
                window = {"looping": False,
                          "loop_start": clip.loop_start, "loop_end": clip.loop_end,
                          "start_marker": clip.start_marker, "end_marker": clip.end_marker}
            else:
                units = 1.0 if clip.looping else self._units_per_beat(clip)
                first = clip.loop_start + (low - clip.start_time) * units
                last = first + (high - low) * units
                window = {"looping": False, "loop_start": first, "loop_end": last,
                          "start_marker": first, "end_marker": last}
            pieces.append({"clip": clip, "clip_index": clip_index, "start": low, "end": high,
                           "whole": whole, "window": window,
                           "source": self._clip_snapshot(clip)})
        if not pieces:
            raise ValueError("Take lane {0} ('{1}') has no clip between beats {2} and {3}; "
                             "nothing to comp".format(lane_index + 1, lane.name, start, end))
        return track, lane_index, lane, start, end, shift, pieces

    def _stage_take(self, track, clip, at):
        """An unlooped main-lane copy of take-lane clip *clip*, made at song beat *at*.

        Track.duplicate_clip_to_arrangement cannot be used: given a take-lane clip,
        Live 12.4 duplicates the main-lane clips in that clip's span instead. So the
        copy is made like Live's own comp: a new clip from the take's own audio file
        (or with its notes), given the take's audio settings.
        """
        before = list(track.arrangement_clips)
        if clip.is_audio_clip:
            track.create_audio_clip(clip.file_path, at)
        else:
            track.create_midi_clip(at, max(clip.end_time - clip.start_time,
                                           clip.loop_end - clip.loop_start))
        new = [c for c in track.arrangement_clips
               if abs(c.start_time - at) <= CLIP_TIME_TOLERANCE and
               not any(c == old for old in before)]
        if len(new) != 1:
            raise RuntimeError("Live did not make one copy of take '{0}' at beat {1}".format(
                clip.name, at))
        copy = new[0]
        if copy.looping:
            copy.looping = False
        props = ["name", "muted", "color"]
        if clip.is_audio_clip:
            props += ["warping", "warp_mode", "gain", "pitch_coarse", "pitch_fine"]
        for prop in props:
            if getattr(copy, prop) != getattr(clip, prop):
                setattr(copy, prop, getattr(clip, prop))
        if clip.is_midi_clip:
            notes = self._clip_notes(clip, -MAX_ARRANGEMENT_TIME, 2 * MAX_ARRANGEMENT_TIME)
            copy.set_notes(tuple((n["pitch"], n["start_time"], n["duration"], n["velocity"],
                                  n["mute"]) for n in notes))
        return copy

    @staticmethod
    def _warp_points(clip):
        """A warped audio clip's warp markers as (sample time, beat time) pairs."""
        if not clip.is_audio_clip or not clip.warping:
            return []
        points = []
        for marker in clip.warp_markers:
            if isinstance(marker, dict):
                points.append((round(marker["sample_time"], 6), round(marker["beat_time"], 6)))
            else:
                points.append((round(marker.sample_time, 6), round(marker.beat_time, 6)))
        return sorted(points)

    @staticmethod
    def _window_room(clip, window):
        """Beats an unlooped copy can span while _apply_windows moves it to *window*.

        Accounts for negative clip starts, the clip's current arrangement span,
        and Live's fastest tempo when the clip is unwarped audio.
        """
        units = MAX_TEMPO_BPM / 60.0 if clip.is_audio_clip and not clip.warping else 1.0
        max_end = max(clip.loop_end, window["loop_end"], clip.end_marker, window["end_marker"])
        min_start = min(0.0, clip.loop_start, window["loop_start"],
                        clip.start_marker, window["start_marker"])
        return max(clip.end_time - clip.start_time, (max_end - min_start) * units)

    @staticmethod
    def _plays_once(clip, span):
        """Whether a looped clip never repeats: it starts at its loop start and its loop
        covers the whole clip (MIDI and warped audio, whose clip time is in beats).

        Such a clip, like a MIDI clip Live makes looped, plays as an unlooped one would.
        """
        if clip.is_audio_clip and not clip.warping:
            return False
        return abs(clip.start_marker - clip.loop_start) <= CLIP_TIME_TOLERANCE and \
            clip.loop_end - clip.loop_start >= span - CLIP_TIME_TOLERANCE

    def _apply_windows(self, targets):
        """Put each unlooped copy on its window; a step generator, one tick a step.

        A clip made from a recorded file opens on another part of the file (the
        last pass of a loop recording), so the window is always set. Live checks
        a new loop or marker value against the old values until the tick ends,
        and an unlooped clip's start marker follows its loop start. So each step
        sets the loop range first, then the markers: the ends are widened, then
        the starts set, then the ends narrowed.
        """
        for clip, window in targets:
            if window["loop_end"] > clip.loop_end:
                clip.loop_end = window["loop_end"]
            if window["end_marker"] > clip.end_marker:
                clip.end_marker = window["end_marker"]
        yield
        for clip, window in targets:
            clip.loop_start = window["loop_start"]
            clip.start_marker = window["start_marker"]
        yield
        for clip, window in targets:
            clip.loop_end = window["loop_end"]
            clip.end_marker = window["end_marker"]
        yield

    def _piece_expectation(self, piece):
        """What a narrowed copy of a piece must read back as."""
        expected = dict(piece["window"])
        keys = ["looping", "loop_start", "loop_end", "start_marker", "end_marker", "name",
                "is_audio", "muted"]
        expected.update(name=piece["source"]["name"], is_audio=piece["source"]["is_audio"],
                        muted=piece["source"]["muted"])
        if piece["source"]["is_audio"]:
            for prop in AUDIO_CLIP_PROPERTIES:
                expected[prop] = piece["source"][prop]
            keys += list(AUDIO_CLIP_PROPERTIES)
        if self._length_comparable(piece["source"]):
            expected["length"] = piece["end"] - piece["start"]
            keys.append("length")
        return expected, keys

    def _comp_events(self, piece, song_start):
        """The notes a MIDI piece plays, as song-time events starting at *song_start*."""
        clip_from = piece["window"]["loop_start"]
        clip_to = piece["window"]["loop_end"]
        return self._segment_note_events(
            piece["clip"], [(song_start, clip_from, clip_to)],
            song_start + (clip_to - clip_from))

    @staticmethod
    def _range_overlaps(clip, low, high):
        return clip.start_time < high - CLIP_TIME_TOLERANCE and \
            clip.end_time > low + CLIP_TIME_TOLERANCE

    def _comp_take_lane_region(self, params):
        """Copy a time range of one take lane onto the main lane (Live's comping).

        A stepped handler (see _run_steps). The take lane is left as it was.
        The main lane's clips inside the range are replaced and the clips
        across its edges are trimmed to the parts outside it. Every request
        is checked before anything changes.
        """
        try:
            track, lane_index, lane, start, end, shift, pieces = self._comp_request(params)
            low, high = start + shift, end + shift
            lanes_before = self._take_lanes_state(track)
            affected = [(clip, self._clip_snapshot(clip), clip.start_time, clip.end_time)
                        for clip in track.arrangement_clips
                        if self._range_overlaps(clip, low, high)]
            untouched = [(clip, self._clip_snapshot(clip), clip.start_time)
                         for clip in track.arrangement_clips
                         if not self._range_overlaps(clip, low, high)]
            for piece in pieces:
                if piece["clip"].is_midi_clip:
                    piece["events"] = self._comp_events(piece, piece["start"] + shift)

            # 1. Stage the pieces and the backups past the end of the track.
            staging = self._staging_time(track, high)
            staged, backups = [], []
            initial = list(track.arrangement_clips)
            try:
                for piece in pieces:
                    piece["staged"] = self._stage_take(track, piece["clip"], staging)
                    staged.append(piece["staged"])
                    staging += self._window_room(piece["staged"], piece["window"]) + \
                        STAGING_GAP_BEATS
                for clip, snap, clip_start, clip_end in affected:
                    reserved = self._reserved_length(clip)
                    backup, _ = self._duplicate_arrangement_clip(track, clip, staging, reserved)
                    backups.append((backup, snap, clip_start, clip_end))
                    staging += reserved + STAGING_GAP_BEATS
                known = initial + staged + [b[0] for b in backups]
                extra = [c for c in track.arrangement_clips
                         if not any(c == other for other in known)]
                if extra:
                    raise RuntimeError("Live made {0} clip(s) it was not asked for".format(
                        len(extra)))
                yield
                yield from self._apply_windows(
                    [(piece["staged"], piece["window"]) for piece in pieces])
                wrong = []
                for piece in pieces:
                    expected, keys = self._piece_expectation(piece)
                    wrong += ["copy of '{0}': {1}".format(piece["source"]["name"], w)
                              for w in self._snapshot_mismatches(
                                  expected, self._clip_snapshot(piece["staged"]), keys)]
                    if self._warp_points(piece["staged"]) != self._warp_points(piece["clip"]):
                        wrong.append("copy of '{0}': its warp markers differ from the "
                                     "take's".format(piece["source"]["name"]))
                    if "events" in piece and self._note_events(piece["staged"]) != \
                            self._comp_events(piece, piece["staged"].start_time):
                        wrong.append("copy of '{0}': its notes differ from the take's".format(
                            piece["source"]["name"]))
                for backup, snap, _, _ in backups:
                    keys = sorted(key for key in snap
                                  if key != "length" or self._length_comparable(snap))
                    wrong += ["backup of '{0}': {1}".format(snap["name"], w)
                              for w in self._snapshot_mismatches(
                                  snap, self._clip_snapshot(backup), keys)]
                if wrong:
                    raise RuntimeError("Live did not stage the comp as asked: " +
                                       "; ".join(wrong))
            except Exception as e:
                for clip in list(track.arrangement_clips):
                    if not any(clip == old for old in initial):
                        self._delete_if_present(track, clip)
                yield
                raise RuntimeError("{0}. The main lane was not changed".format(e))

            # 2. Change the main lane; put it back from the backups on any failure.
            placed = []
            try:
                for piece in pieces:
                    copy, _ = self._duplicate_arrangement_clip(
                        track, piece["staged"], piece["start"] + shift,
                        self._reserved_length(piece["staged"]))
                    placed.append(copy)
                    piece["placed"] = copy
                yield
                for piece in pieces:
                    track.delete_clip(piece["staged"])
                yield
                for clip in list(track.arrangement_clips):
                    if any(clip == other for other in placed) or \
                            any(clip == b[0] for b in backups) or \
                            not self._range_overlaps(clip, low, high):
                        continue
                    if clip.start_time < low - CLIP_TIME_TOLERANCE:
                        _, clip = yield from self._split_steps(track, clip, low)
                    if clip.end_time > high + CLIP_TIME_TOLERANCE:
                        clip, _ = yield from self._split_steps(track, clip, high)
                    track.delete_clip(clip)
                    yield
                wrong = self._comp_mismatches(track, pieces, affected, untouched, low, high,
                                              shift, backups)
                if self._take_lanes_state(track) != lanes_before:
                    wrong.append("the take lanes changed")
                if wrong:
                    raise RuntimeError("Live's comp differs from what was asked: " +
                                       "; ".join(wrong))
            except Exception as e:
                restored = yield from self._restore_comp(track, backups, untouched)
                raise RuntimeError("{0}. {1}".format(e, restored))
            for backup, _, _, _ in backups:
                track.delete_clip(backup)
            yield

            replaced, trimmed = [], []
            for clip, snap, clip_start, clip_end in affected:
                entry = {"name": snap["name"], "start_time": clip_start, "end_time": clip_end}
                kept = [{"start_time": clip_start, "end_time": low}] \
                    if clip_start < low - CLIP_TIME_TOLERANCE else []
                if clip_end > high + CLIP_TIME_TOLERANCE:
                    kept.append({"start_time": high, "end_time": clip_end})
                if kept:
                    entry["kept"] = kept
                    trimmed.append(entry)
                else:
                    replaced.append(entry)
            clips = []
            for piece in pieces:
                info = self._clip_reply(track, piece["placed"])
                info["clip_index"] = info.pop("index")
                info["source"] = {"clip_index": piece["clip_index"],
                                  "name": piece["source"]["name"],
                                  "start_time": piece["clip"].start_time,
                                  "end_time": piece["clip"].end_time,
                                  "whole_clip": piece["whole"]}
                clips.append(info)
            reply = {"track_index": list(self._song.tracks).index(track),
                     "track": track.name, "lane_index": lane_index, "lane": lane.name,
                     "start_time": start, "end_time": end, "shift_beats": shift,
                     "destination_start": low, "destination_end": high,
                     "clips": clips, "replaced": replaced, "trimmed": trimmed,
                     "take_lanes_unchanged": True}
            if len(clips) == 1:
                reply["clip"] = clips[0]
            return reply
        except Exception as e:
            self.log_message("Error comping take-lane region: " + str(e))
            raise

    def _comp_mismatches(self, track, pieces, affected, untouched, low, high, shift, backups):
        """What differs between the main lane after a comp and what the comp promised."""
        wrong = []
        placed = [piece["placed"] for piece in pieces]
        main = [clip for clip in track.arrangement_clips
                if not any(clip == b[0] for b in backups)]
        inside = [clip for clip in main if self._range_overlaps(clip, low, high)]
        strays = [clip for clip in inside if not any(clip == other for other in placed)]
        if strays:
            wrong.append("{0} other clip(s) left inside beats {1}-{2}".format(
                len(strays), low, high))
        for piece in pieces:
            copy = piece["placed"]
            if not any(copy == clip for clip in main):
                wrong.append("the copy of '{0}' is gone".format(piece["source"]["name"]))
                continue
            expected, keys = self._piece_expectation(piece)
            wrong += ["copy of '{0}': {1}".format(piece["source"]["name"], w)
                      for w in self._snapshot_mismatches(expected, self._clip_snapshot(copy),
                                                         keys)]
            target = piece["start"] + shift
            if abs(copy.start_time - target) > CLIP_TIME_TOLERANCE:
                wrong.append("the copy of '{0}' starts at beat {1}, not {2}".format(
                    piece["source"]["name"], copy.start_time, target))
            if self._warp_points(copy) != self._warp_points(piece["clip"]):
                wrong.append("the copy of '{0}' has other warp markers than the take".format(
                    piece["source"]["name"]))
            if "events" in piece and self._note_events(copy) != piece["events"]:
                wrong.append("the copy of '{0}' plays other notes than the take".format(
                    piece["source"]["name"]))
        for clip, snap, clip_start in untouched:
            if not any(clip == other for other in main):
                wrong.append("clip '{0}' at beat {1} is gone".format(snap["name"], clip_start))
                continue
            keys = sorted(snap)
            mismatches = self._snapshot_mismatches(snap, self._clip_snapshot(clip), keys)
            if mismatches or abs(clip.start_time - clip_start) > CLIP_TIME_TOLERANCE:
                wrong.append("clip '{0}' at beat {1} changed: {2}".format(
                    snap["name"], clip_start, "; ".join(mismatches) or "it moved"))
        remnants = []
        for clip, snap, clip_start, clip_end in affected:
            edges = []
            if clip_start < low - CLIP_TIME_TOLERANCE:
                edges.append((clip_start, low, snap["start_marker"]))
            if clip_end > high + CLIP_TIME_TOLERANCE:
                marker = None
                if not snap["looping"]:
                    units = 1.0 if self._length_comparable(snap) else \
                        (snap["loop_end"] - snap["loop_start"]) / (clip_end - clip_start)
                    marker = snap["loop_start"] + (high - clip_start) * units
                edges.append((high, clip_end, marker))
            for edge_start, edge_end, marker in edges:
                match = [c for c in main
                         if abs(c.start_time - edge_start) <= CLIP_TIME_TOLERANCE and
                         abs(c.end_time - edge_end) <= CLIP_TIME_TOLERANCE]
                if len(match) != 1:
                    wrong.append("clip '{0}' should keep beats {1}-{2}, but {3} clip(s) "
                                 "are there".format(snap["name"], edge_start, edge_end,
                                                    len(match)))
                    continue
                remnants.append(match[0])
                kept = self._clip_snapshot(match[0])
                keys = ["name", "is_audio", "muted", "looping"]
                if snap["is_audio"]:
                    keys += list(AUDIO_CLIP_PROPERTIES)
                expected = dict(snap)
                if marker is not None:
                    expected["start_marker"] = marker
                    keys.append("start_marker")
                wrong += ["kept part of '{0}': {1}".format(snap["name"], w)
                          for w in self._snapshot_mismatches(expected, kept, keys)]
        known = len(placed) + len(untouched) + len(remnants)
        if len(main) != known:
            wrong.append("the main lane holds {0} clips where {1} were expected".format(
                len(main), known))
        return wrong

    def _restore_comp(self, track, backups, untouched):
        """Put the main lane back from the backups after a failed comp; a step generator.

        Returns a sentence saying what was done, for the error message.
        """
        try:
            keep = [b[0] for b in backups] + [clip for clip, _, _ in untouched]
            for clip in list(track.arrangement_clips):
                if not any(clip == other for other in keep):
                    track.delete_clip(clip)
            yield
            for backup, snap, start, end in backups:
                yield from self._verified_duplicate(track, backup, snap, start, end - start)
            for backup, _, _, _ in backups:
                track.delete_clip(backup)
            yield
            return "The main lane was put back as it was"
        except Exception as e:
            kept = ", ".join("beat {0}".format(b[0].start_time) for b in backups
                             if any(b[0] == c for c in track.arrangement_clips))
            return ("Putting the main lane back failed ({0}); intact backups of the main-lane "
                    "clips are kept on track '{1}' at {2}".format(e, track.name,
                                                                 kept or "no position"))

    def _set_view(self, view_name):
        """Switch Ableton view."""
        try:
            app = self.application()
            app.view.show_view(view_name)
            return {"visible": app.view.is_view_visible(view_name)}
        except Exception as e:
            self.log_message("Error setting view: " + str(e))
            raise

    def _control_arrangement_view(self, action, track_index=0):
        """Dispatch arrangement view controls; zoom and scroll act horizontally."""
        try:
            app = self.application()
            if action == "zoom_in":
                app.view.zoom_view(3, "Arranger", False)
            elif action == "zoom_out":
                app.view.zoom_view(2, "Arranger", False)
            elif action == "scroll_right":
                app.view.scroll_view(3, "Arranger", False)
            elif action == "scroll_left":
                app.view.scroll_view(2, "Arranger", False)
            elif action == "follow_on":
                self._song.view.follow_song = True
            elif action == "follow_off":
                self._song.view.follow_song = False
            elif action == "collapse_track":
                if track_index < 0 or track_index >= len(self._song.tracks):
                    raise IndexError("Track index out of range")
                self._song.tracks[track_index].view.is_collapsed = True
            elif action == "expand_track":
                if track_index < 0 or track_index >= len(self._song.tracks):
                    raise IndexError("Track index out of range")
                self._song.tracks[track_index].view.is_collapsed = False
            else:
                raise ValueError("Unknown action: " + action)
            return {"action": action, "done": True}
        except Exception as e:
            self.log_message("Error controlling arrangement view: " + str(e))
            raise

    def _manage_clip_automation(self, track_index, clip_index, action, parameter_name="",
                                clip_name=None):
        """Create or clear automation envelopes on a clip addressed by index or name."""
        try:
            track, clip = self._resolve_arrangement_clip(track_index, clip_index, clip_name)
            if action == "clear_all":
                clip.clear_all_envelopes()
                return {"action": "clear_all", "clip_name": clip.name, "done": True}
            # Find the parameter
            param = None
            # Check mixer device first
            mixer = track.mixer_device
            for p in [mixer.volume, mixer.panning]:
                if p.name.lower() == parameter_name.lower():
                    param = p
                    break
            # Check sends
            if param is None:
                for send in mixer.sends:
                    if send.name.lower() == parameter_name.lower():
                        param = send
                        break
            # Check track devices
            if param is None:
                for device in track.devices:
                    for p in device.parameters:
                        if p.name.lower() == parameter_name.lower():
                            param = p
                            break
                    if param:
                        break
            if param is None:
                raise ValueError("Parameter '{0}' not found on track '{1}'".format(
                    parameter_name, track.name))
            if action == "create":
                clip.create_automation_envelope(param)
                return {"action": "create", "parameter": param.name,
                        "clip_name": clip.name, "done": True}
            elif action == "clear":
                clip.clear_envelope(param)
                return {"action": "clear", "parameter": param.name,
                        "clip_name": clip.name, "done": True}
            else:
                raise ValueError("Unknown action: " + action)
        except Exception as e:
            self.log_message("Error managing clip automation: " + str(e))
            raise

    # ── Device command handlers ──────────────────────────────────────

    def _get_device_parameters(self, track_index, device_index, chain_index=None, show_all=False):
        """Return parameter list for a device."""
        try:
            track, device = self._resolve_device(track_index, device_index)

            # If chain_index, navigate into chain
            target_device = device
            if chain_index is not None:
                if not device.can_have_chains:
                    raise ValueError("Device '{0}' is not a rack".format(device.name))
                chains = device.chains
                if chain_index < 0 or chain_index >= len(chains):
                    raise IndexError("Chain index {0} out of range".format(chain_index))
                chain = chains[chain_index]
                if not chain.devices:
                    raise ValueError("Chain '{0}' has no devices".format(chain.name))
                target_device = chain.devices[0]

            return self._device_parameters_payload(target_device)
        except Exception as e:
            self.log_message("Error getting device parameters: " + str(e))
            raise

    def _device_parameters_payload(self, target_device):
        """Build the get_device_parameters reply for one device."""
        params = target_device.parameters
        param_list = []
        for i, p in enumerate(params):
            pmin = p.min
            pmax = p.max
            raw_val = p.value
            norm = (raw_val - pmin) / (pmax - pmin) if pmax != pmin else 0.0
            entry = {
                "index": i,
                "name": p.name,
                "value": round(norm, 4),
                "min": pmin,
                "max": pmax,
                "display_value": str(p),
                "is_enabled": p.is_enabled,
                "is_quantized": p.is_quantized,
                "value_items": list(p.value_items) if p.is_quantized else [],
            }
            param_list.append(entry)

        return {
            "device_name": target_device.name,
            "device_class": target_device.class_name,
            "parameter_count": len(params),
            "parameters": param_list,
        }

    def _set_device_parameter(self, track_index, device_index, chain_index=None,
                              parameter_name=None, parameter_index=None, value=0.0):
        """Set a device parameter by name or index. Value is normalized 0.0-1.0."""
        try:
            track, device = self._resolve_device(track_index, device_index)

            target_device = device
            if chain_index is not None:
                if not device.can_have_chains:
                    raise ValueError("Device '{0}' is not a rack".format(device.name))
                chain = device.chains[chain_index]
                if not chain.devices:
                    raise ValueError("Chain '{0}' has no devices".format(chain.name))
                target_device = chain.devices[0]

            return self._write_device_parameter(
                target_device, parameter_name, parameter_index, value)
        except Exception as e:
            self.log_message("Error setting device parameter: " + str(e))
            raise

    def _write_device_parameter(self, target_device, parameter_name, parameter_index, value):
        """Set one parameter on a device. Value is normalized 0.0-1.0."""
        param, match_type = self._find_parameter(
            target_device, name=parameter_name, index=parameter_index)

        if not param.is_enabled:
            raise ValueError("Parameter '{0}' is currently disabled".format(param.name))

        pmin = param.min
        pmax = param.max
        old_norm = (param.value - pmin) / (pmax - pmin) if pmax != pmin else 0.0

        # Clamp normalized value
        clamped = max(0.0, min(1.0, value))
        was_clamped = (clamped != value)

        # Denormalize
        raw_value = pmin + clamped * (pmax - pmin)
        param.value = raw_value

        return {
            "parameter_name": param.name,
            "old_value": round(old_norm, 4),
            "new_value": round(clamped, 4),
            "display_value": str(param),
            "clamped": was_clamped,
        }

    def _set_device_enabled(self, track_index, device_index, chain_index=None, enabled=True):
        """Enable or disable a device via its 'Device On' parameter."""
        try:
            track, device = self._resolve_device(track_index, device_index)

            target_device = device
            if chain_index is not None:
                if not device.can_have_chains:
                    raise ValueError("Device '{0}' is not a rack".format(device.name))
                chain = device.chains[chain_index]
                if not chain.devices:
                    raise ValueError("Chain has no devices")
                target_device = chain.devices[0]

            return self._write_device_enabled(target_device, enabled)
        except Exception as e:
            self.log_message("Error setting device enabled: " + str(e))
            raise

    def _write_device_enabled(self, target_device, enabled):
        """Turn a device on or off through its 'Device On' parameter."""
        # Use "Device On" parameter (always index 0) instead of
        # is_active which is read-only in the Live API.
        params = target_device.parameters
        if not params:
            raise ValueError("Device '{0}' has no parameters".format(target_device.name))
        on_param = params[0]
        on_param.value = on_param.max if enabled else on_param.min

        return {
            "device_name": target_device.name,
            "is_active": enabled,
        }

    def _get_chain_info(self, track_index, device_index, chain_index=None):
        """Get chain information for a rack device."""
        try:
            track, device = self._resolve_device(track_index, device_index)

            if not device.can_have_chains:
                raise ValueError("Device '{0}' is not a rack and has no chains".format(device.name))

            if chain_index is not None:
                # Detail for a specific chain
                chains = device.chains
                if chain_index < 0 or chain_index >= len(chains):
                    raise IndexError("Chain index {0} out of range".format(chain_index))
                return self._chain_detail(chains[chain_index])
            else:
                return self._rack_chains(device)
        except Exception as e:
            self.log_message("Error getting chain info: " + str(e))
            raise

    def _chain_detail(self, chain):
        """The get_chain_info reply for one chain: its devices."""
        devices = []
        for di, d in enumerate(chain.devices):
            devices.append({
                "index": di,
                "name": d.name,
                "class_name": d.class_name,
                "type": self._get_device_type(d),
                "is_active": d.is_active,
                "parameter_count": len(d.parameters),
            })
        return {
            "chain_name": chain.name,
            "devices": devices,
        }

    def _rack_chains(self, device):
        """The get_chain_info reply for a rack: all its chains."""
        chain_list = []
        for ci, chain in enumerate(device.chains):
            chain_devices = []
            for di, d in enumerate(chain.devices):
                chain_devices.append({
                    "index": di,
                    "name": d.name,
                    "type": self._get_device_type(d),
                })
            chain_list.append({
                "index": ci,
                "name": chain.name,
                "mute": chain.mute,
                "solo": chain.solo,
                "device_count": len(chain.devices),
                "devices": chain_devices,
            })
        return {
            "device_name": device.name,
            "chain_count": len(device.chains),
            "chains": chain_list,
        }

    # Device paths: reach a device at any rack depth

    def _resolve_device_path(self, track_index, device_path):
        """Walk a device path to the device or chain it names.

        device_path is the 0-based wire form [["device", i], ["chain", j], ...]:
        a device on the track, then alternately one of its chains and a device on
        that chain, as deep as the racks nest. Returns (track, node, kind) where
        kind is "device" or "chain" for the last step. Raises ValueError or
        IndexError, naming the step, when the path does not lead anywhere.
        """
        if track_index < 0 or track_index >= len(self._song.tracks):
            raise IndexError("Track index {0} out of range (0-{1})".format(
                track_index, len(self._song.tracks) - 1))
        track = self._song.tracks[track_index]
        if not isinstance(device_path, (list, tuple)) or not device_path:
            raise ValueError("device_path must be a non-empty list of steps")

        node = track
        kind = "track"
        for step_number, step in enumerate(device_path, 1):
            try:
                step_kind, index = step
            except (TypeError, ValueError):
                raise ValueError("device_path step {0} must be [kind, index], got {1!r}".format(
                    step_number, step))
            if not isinstance(index, int) or isinstance(index, bool):
                raise ValueError("device_path step {0} has a non-integer index {1!r}".format(
                    step_number, index))
            if step_kind == "device" and kind in ("track", "chain"):
                siblings = node.devices
                where = "'{0}'".format(node.name)
            elif step_kind == "chain" and kind == "device":
                if not node.can_have_chains:
                    raise ValueError(
                        "device_path step {0}: device '{1}' is not a rack and has no chains".format(
                            step_number, node.name))
                siblings = node.chains
                where = "'{0}'".format(node.name)
            else:
                raise ValueError(
                    "device_path step {0}: a {1} cannot follow a {2}; a path alternates "
                    "device and chain, starting with a device".format(step_number, step_kind, kind))
            if index < 0 or index >= len(siblings):
                raise IndexError("device_path step {0}: {1} index {2} out of range on {3} "
                                 "({4} available)".format(
                                     step_number, step_kind, index, where, len(siblings)))
            node = siblings[index]
            kind = step_kind
        return track, node, kind

    def _device_at_path(self, track_index, device_path):
        """Resolve a device path that must end on a device."""
        track, node, kind = self._resolve_device_path(track_index, device_path)
        if kind != "device":
            raise ValueError("device_path ends on chain '{0}'; it must end on a device".format(
                node.name))
        return node

    def _get_device_parameters_at_path(self, track_index, device_path, show_all=False):
        """get_device_parameters for the device a path leads to."""
        try:
            return self._device_parameters_payload(
                self._device_at_path(track_index, device_path))
        except Exception as e:
            self.log_message("Error getting device parameters at path: " + str(e))
            raise

    def _set_device_parameter_at_path(self, track_index, device_path, parameter_name=None,
                                      parameter_index=None, value=0.0):
        """set_device_parameter on the device a path leads to."""
        try:
            return self._write_device_parameter(
                self._device_at_path(track_index, device_path),
                parameter_name, parameter_index, value)
        except Exception as e:
            self.log_message("Error setting device parameter at path: " + str(e))
            raise

    def _set_device_enabled_at_path(self, track_index, device_path, enabled=True):
        """set_device_enabled on the device a path leads to."""
        try:
            return self._write_device_enabled(
                self._device_at_path(track_index, device_path), enabled)
        except Exception as e:
            self.log_message("Error setting device enabled at path: " + str(e))
            raise

    def _get_chain_info_at_path(self, track_index, device_path):
        """get_chain_info for a path: a rack's chains, or one chain's devices."""
        try:
            track, node, kind = self._resolve_device_path(track_index, device_path)
            if kind == "chain":
                return self._chain_detail(node)
            if not node.can_have_chains:
                raise ValueError("Device '{0}' is not a rack and has no chains".format(node.name))
            return self._rack_chains(node)
        except Exception as e:
            self.log_message("Error getting chain info at path: " + str(e))
            raise

    def _get_drum_pad_info(self, track_index, device_index):
        """Get drum pad info for a Drum Rack."""
        try:
            track, device = self._resolve_device(track_index, device_index)

            if not device.can_have_drum_pads:
                raise ValueError("Device '{0}' is not a Drum Rack".format(device.name))

            filled_pads = []
            for pad in device.drum_pads:
                if pad.chains:
                    pad_devices = []
                    for chain in pad.chains:
                        for d in chain.devices:
                            pad_devices.append({
                                "index": 0,
                                "name": d.name,
                                "type": self._get_device_type(d),
                            })
                    filled_pads.append({
                        "note": pad.note,
                        "name": pad.name,
                        "mute": pad.mute,
                        "solo": pad.solo,
                        "chains": [{
                            "name": c.name,
                            "devices": [{"index": di, "name": d.name, "type": self._get_device_type(d)}
                                        for di, d in enumerate(c.devices)]
                        } for c in pad.chains],
                    })

            return {
                "device_name": device.name,
                "filled_pads": filled_pads,
            }
        except Exception as e:
            self.log_message("Error getting drum pad info: " + str(e))
            raise

    def _delete_device(self, track_index, device_index):
        """Delete a device from a track."""
        try:
            track, device = self._resolve_device(track_index, device_index)
            device_name = device.name
            track.delete_device(device_index)
            return {
                "deleted_device": device_name,
                "remaining_devices": len(track.devices),
            }
        except Exception as e:
            self.log_message("Error deleting device: " + str(e))
            raise

    def _delete_track(self, track_index):
        """Delete a track from the session."""
        try:
            if len(self._song.tracks) <= 1:
                raise ValueError(
                    "Cannot delete the last remaining session track. "
                    "Ableton must always have at least one track."
                )
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index {0} out of range (0-{1})".format(
                    track_index, len(self._song.tracks) - 1))
            track_name = self._song.tracks[track_index].name
            self._song.delete_track(track_index)
            return {
                "deleted_track": track_name,
                "remaining_tracks": len(self._song.tracks),
            }
        except Exception as e:
            self.log_message("Error deleting track: " + str(e))
            raise

    def _navigate_preset(self, track_index, device_index, chain_index=None, direction="current"):
        """Navigate device presets."""
        try:
            track, device = self._resolve_device(track_index, device_index)

            target_device = device
            if chain_index is not None:
                if not device.can_have_chains:
                    raise ValueError("Device '{0}' is not a rack".format(device.name))
                chain = device.chains[chain_index]
                if not chain.devices:
                    raise ValueError("Chain has no devices")
                target_device = chain.devices[0]

            if not hasattr(target_device, 'presets') or not target_device.presets:
                raise ValueError("Device '{0}' has no presets available".format(
                    target_device.name))

            presets = list(target_device.presets)
            current_idx = target_device.selected_preset_index

            if direction == "next":
                new_idx = min(current_idx + 1, len(presets) - 1)
                target_device.selected_preset_index = new_idx
            elif direction == "previous":
                new_idx = max(current_idx - 1, 0)
                target_device.selected_preset_index = new_idx
            elif direction == "current":
                new_idx = current_idx
            else:
                raise ValueError("Invalid direction: {0}".format(direction))

            return {
                "device_name": target_device.name,
                "preset_name": presets[new_idx] if new_idx < len(presets) else "",
                "preset_index": new_idx,
                "preset_count": len(presets),
            }
        except Exception as e:
            self.log_message("Error navigating preset: " + str(e))
            raise

    # Device helper methods

    def _resolve_device(self, track_index, device_index, chain_index=None):
        """Resolve a device reference to (track, device) tuple.

        Parameters:
        - track_index: 0-based track index
        - device_index: 0-based device index on track (or within chain)
        - chain_index: optional 0-based chain index for rack devices

        Returns (track, device) tuple.
        Raises IndexError or ValueError on invalid references.
        """
        if track_index < 0 or track_index >= len(self._song.tracks):
            raise IndexError("Track index {0} out of range (0-{1})".format(
                track_index, len(self._song.tracks) - 1))

        track = self._song.tracks[track_index]

        if device_index < 0 or device_index >= len(track.devices):
            raise IndexError("Device index {0} out of range on track '{1}' (0-{2})".format(
                device_index, track.name,
                len(track.devices) - 1 if track.devices else 0))

        device = track.devices[device_index]

        if chain_index is not None:
            # Navigate into rack chain
            if not device.can_have_chains:
                raise ValueError("Device '{0}' is not a rack and has no chains".format(device.name))
            chains = device.chains
            if chain_index < 0 or chain_index >= len(chains):
                raise IndexError("Chain index {0} out of range on '{1}' (0-{2})".format(
                    chain_index, device.name, len(chains) - 1))
            # Return the first device in the chain (or the chain's device list)
            # For now, return the chain's first device. If a nested device_index
            # is needed, callers can extend this.
            chain = chains[chain_index]
            if not chain.devices:
                raise ValueError("Chain '{0}' has no devices".format(chain.name))
            # Use device_index 0 within the chain for now (callers pass separate index)
            return track, device

        return track, device

    def _find_parameter(self, device, name=None, index=None):
        """Find a parameter on a device by name or index.

        Lookup order:
        1. Exact name match (case-sensitive)
        2. Case-insensitive exact match
        3. Case-insensitive partial match
        4. By 0-based index

        Returns (parameter, match_type) tuple where match_type is
        'exact', 'case_insensitive', 'partial', or 'index'.
        Raises ValueError if not found.
        """
        params = device.parameters

        if name is not None:
            # Step 1: exact match
            for p in params:
                if p.name == name:
                    return p, "exact"

            # Step 2: case-insensitive exact match
            name_lower = name.lower()
            for p in params:
                if p.name.lower() == name_lower:
                    return p, "case_insensitive"

            # Step 3: case-insensitive partial match
            for p in params:
                if name_lower in p.name.lower():
                    return p, "partial"

            raise ValueError("Parameter '{0}' not found on device '{1}'".format(
                name, device.name))

        if index is not None:
            if index < 0 or index >= len(params):
                raise IndexError("Parameter index {0} out of range on '{1}' (0-{2})".format(
                    index, device.name, len(params) - 1))
            return params[index], "index"

        raise ValueError("Either name or index must be provided")

    def _get_device_info(self, device):
        """Build a device info dict."""
        info = {
            "name": device.name,
            "class_name": device.class_name,
            "type": self._get_device_type(device),
            "is_active": device.is_active,
            "can_have_chains": device.can_have_chains,
            "can_have_drum_pads": device.can_have_drum_pads,
            "parameter_count": len(device.parameters),
        }
        try:
            info["class_display_name"] = device.class_display_name
        except Exception:
            info["class_display_name"] = device.class_name
        return info

    # General helper methods

    def _get_device_type(self, device):
        """Get the type of a device"""
        try:
            # Simple heuristic - in a real implementation you'd look at the device class
            if device.can_have_drum_pads:
                return "drum_machine"
            elif device.can_have_chains:
                return "rack"
            elif "instrument" in device.class_display_name.lower():
                return "instrument"
            elif "audio_effect" in device.class_name.lower():
                return "audio_effect"
            elif "midi_effect" in device.class_name.lower():
                return "midi_effect"
            # Live's Device.type: 1 = instrument, 2 = audio effect, 4 = MIDI effect
            # (the Live API's Device.type enum).
            device_type = getattr(device, "type", None)
            if device_type == 2:
                return "audio_effect"
            elif device_type == 4:
                return "midi_effect"
            else:
                return "unknown"
        except:
            return "unknown"
    
    def get_browser_tree(self, category_type="all"):
        """
        Get a simplified tree of browser categories and Places folders.
        
        Args:
            category_type: Type of categories to get ('all', 'instruments', 'sounds', etc.).
                'all' also lists each user-added Places folder with path "Places/<name>",
                or "Places/<name> (k)" when several folders share a name. Any loadable
                item (instrument, effect, preset, rack, plug-in, audio file, or .mid/.alc
                clip file) listed under built-in categories, User Library, Current
                Project, Packs or Places loads by its listed uri via
                load_instrument_or_effect (see _load_browser_item for clip-file
                placement and track rules). Tracks inside
                another Live Set (.als) are listed and imported with list_set_tracks
                and load_set_track. load_device_from_path walks a folder-name path
                ("My Samples/My Rack.adg", checking User Library first and the first
                matching Places folder) when loading a .adv/.adg/.amxd directly by
                path or when an item has no uri.
            
        Returns:
            Dictionary with the browser tree structure
        """
        try:
            # Access the application's browser instance instead of creating a new one
            app = self.application()
            if not app:
                raise RuntimeError("Could not access Live application")
                
            # Check if browser is available
            if not hasattr(app, 'browser') or app.browser is None:
                raise RuntimeError("Browser is not available in the Live application")
            
            # Log available browser attributes to help diagnose issues
            browser_attrs = [attr for attr in dir(app.browser) if not attr.startswith('_')]
            self.log_message("Available browser attributes: {0}".format(browser_attrs))
            
            available_categories = self._available_browser_roots(app.browser, browser_attrs)
            result = {
                "type": category_type,
                "categories": [],
                "available_categories": available_categories,
            }
            
            # Helper function to process a browser item and its children
            def process_item(item, depth=0):
                if not item:
                    return None
                
                return {
                    "name": item.name if hasattr(item, 'name') else "Unknown",
                    "is_folder": hasattr(item, 'children') and bool(item.children),
                    "is_device": hasattr(item, 'is_device') and item.is_device,
                    "is_loadable": hasattr(item, 'is_loadable') and item.is_loadable,
                    "uri": item.uri if hasattr(item, 'uri') else None,
                    "children": []
                }

            
            # Process based on category type and available attributes
            if (category_type == "all" or category_type == "instruments") and hasattr(app.browser, 'instruments'):
                try:
                    instruments = process_item(app.browser.instruments)
                    if instruments:
                        instruments["name"] = "Instruments"  # Ensure consistent naming
                        result["categories"].append(instruments)
                except Exception as e:
                    self.log_message("Error processing instruments: {0}".format(str(e)))
            
            if (category_type == "all" or category_type == "sounds") and hasattr(app.browser, 'sounds'):
                try:
                    sounds = process_item(app.browser.sounds)
                    if sounds:
                        sounds["name"] = "Sounds"  # Ensure consistent naming
                        result["categories"].append(sounds)
                except Exception as e:
                    self.log_message("Error processing sounds: {0}".format(str(e)))
            
            if (category_type == "all" or category_type == "drums") and hasattr(app.browser, 'drums'):
                try:
                    drums = process_item(app.browser.drums)
                    if drums:
                        drums["name"] = "Drums"  # Ensure consistent naming
                        result["categories"].append(drums)
                except Exception as e:
                    self.log_message("Error processing drums: {0}".format(str(e)))
            
            if (category_type == "all" or category_type == "audio_effects") and hasattr(app.browser, 'audio_effects'):
                try:
                    audio_effects = process_item(app.browser.audio_effects)
                    if audio_effects:
                        audio_effects["name"] = "Audio Effects"  # Ensure consistent naming
                        result["categories"].append(audio_effects)
                except Exception as e:
                    self.log_message("Error processing audio_effects: {0}".format(str(e)))
            
            if (category_type == "all" or category_type == "midi_effects") and hasattr(app.browser, 'midi_effects'):
                try:
                    midi_effects = process_item(app.browser.midi_effects)
                    if midi_effects:
                        midi_effects["name"] = "MIDI Effects"
                        result["categories"].append(midi_effects)
                except Exception as e:
                    self.log_message("Error processing midi_effects: {0}".format(str(e)))
            
            # Try to process other potentially available categories
            for attr in browser_attrs:
                if attr not in ['instruments', 'sounds', 'drums', 'audio_effects', 'midi_effects', 'user_folders'] and \
                   (category_type == "all" or category_type == attr):
                    try:
                        item = getattr(app.browser, attr)
                        if hasattr(item, 'children') or hasattr(item, 'name'):
                            category = process_item(item)
                            if category:
                                category["name"] = attr.capitalize()
                                result["categories"].append(category)
                    except Exception as e:
                        self.log_message("Error processing {0}: {1}".format(attr, str(e)))

            # Include folders added to Live's Places (browser.user_folders)
            if category_type == "all":
                for folder, label in self._places_folder_labels(app.browser):
                    try:
                        category = process_item(folder)
                        if category:
                            category["path"] = "Places/" + label
                            result["categories"].append(category)
                    except Exception as e:
                        self.log_message("Error processing Places folder {0}: {1}".format(label, str(e)))
            
            self.log_message("Browser tree generated for {0} with {1} root categories".format(
                category_type, len(result['categories'])))
            return result
            
        except Exception as e:
            self.log_message("Error getting browser tree: {0}".format(str(e)))
            self.log_message(traceback.format_exc())
            raise
    
    def get_browser_items_at_path(self, path):
        """
        Get browser items at a specific path.
        
        Args:
            path: Path in the format "root/folder/subfolder"
                 where root is a browser category (instruments, sounds, drums,
                 audio_effects, midi_effects, plugins, etc.), a Places root
                 (User Library, Current Project, Packs), or "Places/<folder name>"
                 for a folder added to Live's Places ("Places/<name> (k)" when
                 several folders share a name). A bare Places folder name also
                 works when it doesn't clash with a browser category. Any loadable
                 item returned here (device, preset, rack, plug-in, audio file, or
                 .mid/.alc clip file) with a uri loads via load_instrument_or_effect
                 (see _load_browser_item for clip-file placement and track rules),
                 across built-in
                 categories, User Library, Current Project, Packs and Places (including
                 numbered "Places/<name> (k)" folders). Tracks inside a .als Live Set
                 list and import via list_set_tracks and load_set_track.
                 load_device_from_path remains for loading a .adv/.adg/.amxd device
                 directly by folder-name path or when an item reports no uri.
                 
        Returns:
            Dictionary with items at the specified path
        """
        try:
            # Access the application's browser instance instead of creating a new one
            app = self.application()
            if not app:
                raise RuntimeError("Could not access Live application")
                
            # Check if browser is available
            if not hasattr(app, 'browser') or app.browser is None:
                raise RuntimeError("Browser is not available in the Live application")
            
            # Log available browser attributes to help diagnose issues
            browser_attrs = [attr for attr in dir(app.browser) if not attr.startswith('_')]
            self.log_message("Available browser attributes: {0}".format(browser_attrs))
                
            # Parse the path
            path_parts = self._split_browser_path(path)
            if not path_parts:
                raise ValueError("Invalid path")
            
            # Determine the root category
            current_item, resolved_root, remaining_parts = self._resolve_browser_path_root(
                app.browser, path_parts, browser_attrs
            )
            if current_item is None:
                # If we still haven't found the category, return available categories
                return {
                    "path": path,
                    "error": "Unknown or unavailable category: {0}".format(resolved_root),
                    "available_categories": self._available_browser_roots(app.browser, browser_attrs),
                    "items": []
                }

            # Navigate through the path
            walked_parts = [resolved_root]
            for part in remaining_parts:
                if not hasattr(current_item, 'children'):
                    return {
                        "path": path,
                        "error": "Item at '{0}' has no children".format('/'.join(walked_parts)),
                        "items": []
                    }
                
                found = False
                for child in current_item.children:
                    if hasattr(child, 'name') and child.name.strip().lower() == part.lower():
                        current_item = child
                        found = True
                        break
                
                if not found:
                    return {
                        "path": path,
                        "error": "Path part '{0}' not found".format(part),
                        "items": []
                    }
                walked_parts.append(part)
            
            # Get items at the current path
            items = []
            if hasattr(current_item, 'children'):
                for child in current_item.children:
                    item_info = {
                        "name": child.name if hasattr(child, 'name') else "Unknown",
                        "is_folder": hasattr(child, 'children') and bool(child.children),
                        "is_device": hasattr(child, 'is_device') and child.is_device,
                        "is_loadable": hasattr(child, 'is_loadable') and child.is_loadable,
                        "uri": child.uri if hasattr(child, 'uri') else None
                    }
                    items.append(item_info)
            
            result = {
                "path": path,
                "name": current_item.name if hasattr(current_item, 'name') else "Unknown",
                "uri": current_item.uri if hasattr(current_item, 'uri') else None,
                "is_folder": hasattr(current_item, 'children') and bool(current_item.children),
                "is_device": hasattr(current_item, 'is_device') and current_item.is_device,
                "is_loadable": hasattr(current_item, 'is_loadable') and current_item.is_loadable,
                "items": items
            }
            
            self.log_message("Retrieved {0} items at path: {1}".format(len(items), path))
            return result
            
        except Exception as e:
            self.log_message("Error getting browser items at path: {0}".format(str(e)))
            self.log_message(traceback.format_exc())
            raise

    # Arrangement (track) automation: reading what the envelope plays

    def _automation_target(self, params):
        """The DeviceParameter an automation command addresses, with labels.

        params: song_tempo (true for the song tempo), or main (true for the
        Main track) or a track as _resolve_track takes it (returns allowed);
        then mixer ("volume", "panning" or "send" with send_index) or a
        device (device_index, or device_name: case-insensitive exact, must be
        unique) with parameter_name (case-insensitive exact, must be unique)
        or parameter_index. Returns (parameter, info).
        """
        if params.get("song_tempo"):
            param = self._song.master_track.mixer_device.song_tempo
            return param, {"track": "Main", "device": "Mixer", "parameter": param.name}
        if params.get("main"):
            track = self._song.master_track
        else:
            track = self._resolve_track(params, allow_returns=True)
        mixer_kind = params.get("mixer")
        if mixer_kind is not None:
            mixer = track.mixer_device
            if mixer_kind == "volume":
                param = mixer.volume
            elif mixer_kind == "panning":
                param = mixer.panning
            elif mixer_kind == "send":
                sends = list(mixer.sends)
                index = int(params.get("send_index", -1))
                if index < 0 or index >= len(sends):
                    raise IndexError("send_index {0} is out of range: track '{1}' has {2} "
                                     "send(s)".format(index, track.name, len(sends)))
                param = sends[index]
            else:
                raise ValueError("mixer must be 'volume', 'panning' or 'send' (got {0!r})".format(
                    mixer_kind))
            return param, {"track": track.name, "device": "Mixer", "parameter": param.name}
        devices = list(track.devices)
        index = params.get("device_index")
        device_name = params.get("device_name")
        if device_name is not None:
            named = [d for d in devices if (d.name or "").lower() == str(device_name).lower()]
            if not named:
                raise ValueError("Track '{0}' has no device named '{1}'. Devices: {2}".format(
                    track.name, device_name, ", ".join("'{0}'".format(d.name) for d in devices)
                    or "(none)"))
            if len(named) > 1:
                raise ValueError("Track '{0}' has {1} devices named '{2}'; give its "
                                 "device_index".format(track.name, len(named), device_name))
            device = named[0]
        elif index is None:
            raise ValueError("Give mixer, device_index or device_name for the parameter")
        else:
            index = int(index)
            if index < 0 or index >= len(devices):
                raise IndexError("device_index {0} is out of range: track '{1}' has {2} "
                                 "device(s)".format(index, track.name, len(devices)))
            device = devices[index]
        plist = list(device.parameters)
        name = params.get("parameter_name")
        if name is not None:
            found = [p for p in plist if (p.name or "").lower() == str(name).lower()]
            if not found:
                raise ValueError("Device '{0}' has no parameter named '{1}'. Parameters: {2}".format(
                    device.name, name, ", ".join("'{0}'".format(p.name) for p in plist)))
            if len(found) > 1:
                raise ValueError("Device '{0}' has {1} parameters named '{2}'; use "
                                 "parameter_index".format(device.name, len(found), name))
            param = found[0]
        else:
            pindex = int(params.get("parameter_index", -1))
            if pindex < 0 or pindex >= len(plist):
                raise IndexError("parameter_index {0} is out of range: device '{1}' has {2} "
                                 "parameter(s)".format(pindex, device.name, len(plist)))
            param = plist[pindex]
        return param, {"track": track.name, "device": device.name, "parameter": param.name}

    def _get_automation_parameter(self, params):
        """Describe an automatable parameter and format values the way Live shows them.

        Read-only. The reply holds the parameter's range, current value, Live's
        own text for it, its automation state (0 none, 1 playing, 2
        overridden) and, for each number in params["values"], Live's text for
        that value (str_for_value), so a caller converts through Live itself.
        It also reports the playhead (with the transport stopped, the value
        is what the envelope plays there).
        """
        param, info = self._automation_target(params)
        values = params.get("values") or []
        if len(values) > AUTOMATION_MAX_FORMAT_VALUES:
            raise ValueError("At most {0} values can be formatted at once (got {1})".format(
                AUTOMATION_MAX_FORMAT_VALUES, len(values)))
        info.update({
            "min": param.min,
            "max": param.max,
            "value": param.value,
            "display": str(param.str_for_value(param.value)),
            "automation_state": int(param.automation_state),
            "is_quantized": bool(param.is_quantized),
            "formatted": [[float(v), str(param.str_for_value(float(v)))] for v in values],
            "playhead": self._song.current_song_time,
            "playing": bool(self._song.is_playing),
            "same_name_on_track": self._same_name_on_track(params, param),
        })
        return info

    def _same_name_on_track(self, params, param):
        """How many of the track's automatable parameters (mixer and every device) share
        this parameter's name; None for the song tempo."""
        if params.get("song_tempo"):
            return None
        track = self._song.master_track if params.get("main") else \
            self._resolve_track(params, allow_returns=True)
        mixer = track.mixer_device
        pool = [mixer.volume, mixer.panning] + list(mixer.sends)
        activator = getattr(mixer, "track_activator", None)
        if activator is not None:
            pool.append(activator)
        for device in track.devices:
            pool.extend(device.parameters)
        return sum(1 for p in pool if (p.name or "") == (param.name or ""))

    def _sample_automation(self, params):
        """Read what an envelope plays at each beat, by moving the stopped playhead.

        A stepped handler (see _run_steps). Live's API has no access to
        arrangement envelopes, but with the transport stopped a parameter
        follows its automation when the playhead moves. For each beat the
        playhead is set, Live is given settle_ticks ticks to apply it, and the
        parameter's value and Live's text for it are read. The playhead is
        put back where it was and read back. Refused while Live is playing.
        """
        param, info = self._automation_target(params)
        beats = [float(b) for b in (params.get("beats") or [])]
        if not beats:
            raise ValueError("Give at least one beat to sample")
        if len(beats) > AUTOMATION_MAX_SAMPLES:
            raise ValueError("At most {0} beats can be sampled at once (got {1})".format(
                AUTOMATION_MAX_SAMPLES, len(beats)))
        if any(b < 0 for b in beats):
            raise ValueError("Beats must be >= 0")
        settle = max(1, int(params.get("settle_ticks", 1)))
        if self._song.is_playing:
            raise ValueError("Live is playing; stop playback before reading automation")
        was = self._song.current_song_time
        samples = []
        try:
            for beat in beats:
                self._song.current_song_time = beat
                for _ in range(settle):
                    yield
                value = param.value
                samples.append({
                    "beat": beat,
                    "playhead": self._song.current_song_time,
                    "value": value,
                    "display": str(param.str_for_value(value)),
                })
        except Exception:
            self._song.current_song_time = was  # a failed read still puts the playhead back
            raise
        self._song.current_song_time = was
        yield
        info.update({
            "samples": samples,
            "automation_state": int(param.automation_state),
            "playhead_before": was,
            "playhead_after": self._song.current_song_time,
            "playing": bool(self._song.is_playing),
        })
        return info

    # Output meters and CPU load

    def _monotonic_time(self):
        """Monotonic timestamp in seconds; separate method so tests can control time."""
        return getattr(time, "monotonic", time.time)()

    def _get_cpu_load(self):
        """Return Live's average and peak audio process usage."""
        app = self.application()
        if not app:
            raise RuntimeError("Could not access Live application")
        try:
            avg = float(app.average_process_usage)
            peak = float(app.peak_process_usage)
        except AttributeError as e:
            raise RuntimeError(
                "Live application does not expose process usage metrics: " + str(e)
            )
        return {
            "average_process_usage": avg,
            "peak_process_usage": peak,
        }

    def _validate_output_meters_params(self, params):
        """Validate get_output_meters parameters before scheduling or reading anything."""
        if not isinstance(params, dict):
            raise ValueError("params must be an object")

        duration_ms = params.get("duration_ms", 500)
        if isinstance(duration_ms, bool) or not isinstance(duration_ms, (int, float)):
            raise ValueError("duration_ms must be a number")
        duration_val = float(duration_ms)
        if math.isnan(duration_val) or math.isinf(duration_val):
            raise ValueError("duration_ms must be a finite number")
        if duration_val < METER_MIN_DURATION_MS or duration_val > METER_MAX_DURATION_MS:
            raise ValueError(
                "duration_ms must be between {0} and {1} (got {2})".format(
                    METER_MIN_DURATION_MS, METER_MAX_DURATION_MS, duration_ms
                )
            )

        raw_indices = params.get("track_indices", None)
        if raw_indices is None:
            return None, duration_val

        if not isinstance(raw_indices, (list, tuple)):
            raise ValueError("track_indices must be a list of track indices or null")
        if len(raw_indices) == 0:
            raise ValueError("track_indices must not be empty; omit it to sample all tracks")

        seen = set()
        unique_indices = []
        for idx in raw_indices:
            if isinstance(idx, bool) or not isinstance(idx, int):
                raise ValueError("track_indices entries must be integers")
            if idx < 0:
                raise ValueError("track_indices entries must be >= 0 (got {0})".format(idx))
            if idx not in seen:
                seen.add(idx)
                unique_indices.append(idx)

        return unique_indices, duration_val

    def _read_track_meter(self, track, has_audio_output):
        """Read (left, right, level) meter values for one track."""
        if not has_audio_output:
            return 0.0, 0.0, 0.0
        return (
            float(track.output_meter_left),
            float(track.output_meter_right),
            float(track.output_meter_level),
        )

    def _get_output_meters_steps(self, track_indices, duration_ms):
        """Sample track output meters over duration_ms without blocking Live's main thread.

        A stepped handler (see _run_steps): validates track indices before
        reading any meter, takes one sample per scheduled tick until the
        window ends, and returns peak and average left/right/level values.
        """
        tracks = list(self._song.tracks)
        if track_indices is None:
            selected_tracks = list(enumerate(tracks))
            selected_returns = list(enumerate(self._song.return_tracks))
        else:
            for idx in track_indices:
                if idx < 0 or idx >= len(tracks):
                    raise IndexError(
                        "track_index {0} is out of range: the Set has {1} track(s) (1-{1})".format(
                            idx + 1, len(tracks)
                        )
                    )
            selected_tracks = [(idx, tracks[idx]) for idx in track_indices]
            selected_returns = []

        master = self._song.master_track

        entries = []
        for idx, track in selected_tracks:
            entries.append({
                "section": "tracks",
                "track": track,
                "meta": {
                    "index": idx,
                    "name": track.name,
                    "kind": self._track_kind(track),
                    "has_audio_output": bool(self._safe_attr(track, "has_audio_output", True)),
                },
            })
        for idx, track in selected_returns:
            entries.append({
                "section": "return_tracks",
                "track": track,
                "meta": {
                    "return_track": self._return_track_label(idx),
                    "name": track.name,
                    "has_audio_output": bool(self._safe_attr(track, "has_audio_output", True)),
                },
            })
        if master is not None:
            entries.append({
                "section": "main",
                "track": master,
                "meta": {
                    "name": master.name,
                    "has_audio_output": bool(self._safe_attr(master, "has_audio_output", True)),
                },
            })

        for entry in entries:
            entry["peak"] = [0.0, 0.0, 0.0]
            entry["sum"] = [0.0, 0.0, 0.0]

        def take_sample():
            for entry in entries:
                left, right, level = self._read_track_meter(
                    entry["track"], entry["meta"]["has_audio_output"]
                )
                peak = entry["peak"]
                total = entry["sum"]
                if left > peak[0]:
                    peak[0] = left
                if right > peak[1]:
                    peak[1] = right
                if level > peak[2]:
                    peak[2] = level
                total[0] += left
                total[1] += right
                total[2] += level

        start = self._monotonic_time()
        deadline = start + (duration_ms / 1000.0)
        sample_count = 0

        take_sample()
        sample_count += 1

        while self._monotonic_time() < deadline and sample_count < METER_MAX_SAMPLES:
            yield
            if not getattr(self, "running", True):
                raise RuntimeError("Remote script disconnected during meter sampling")
            take_sample()
            sample_count += 1

        elapsed_ms = round((self._monotonic_time() - start) * 1000.0, 1)

        def build_row(entry):
            row = dict(entry["meta"])
            peak = entry["peak"]
            total = entry["sum"]
            row["peak"] = {
                "left": peak[0],
                "right": peak[1],
                "level": peak[2],
            }
            row["average"] = {
                "left": total[0] / sample_count,
                "right": total[1] / sample_count,
                "level": total[2] / sample_count,
            }
            return row

        track_rows = [build_row(e) for e in entries if e["section"] == "tracks"]
        return_rows = [build_row(e) for e in entries if e["section"] == "return_tracks"]
        main_rows = [build_row(e) for e in entries if e["section"] == "main"]

        return {
            "duration_ms": duration_ms,
            "elapsed_ms": elapsed_ms,
            "sample_count": sample_count,
            "is_playing": bool(self._song.is_playing),
            "tracks": track_rows,
            "return_tracks": return_rows,
            "main": main_rows[0] if main_rows else None,
        }
