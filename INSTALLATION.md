# Installation Guide
**Get Ableton MCP Extended running in under 10 minutes**

> **Want to see what's possible first?** Check out our [capabilities demonstration video](#capabilities-demonstration) to see Ableton MCP Extended in action before installing!

---

## Prerequisites

Before we start, make sure you have:

- [ ] **Ableton Live 11 or newer** (any edition - Intro, Standard, or Suite)
- [ ] **Python 3.10 or higher** ([Download here](https://www.python.org/downloads/))
- [ ] **Git** command-line tool.
- [ ] **Claude Desktop** or **Cursor IDE** ([Claude](https://claude.ai/download) | [Cursor](https://cursor.sh/)) | **Gemini CLI** works, but I've tested it and it's nowhere as good as the previous.
- [ ] **15 minutes** of uninterrupted time
- [ ] **Administrator privileges** on your computer

---

## Installation Steps

The installation process involves three main steps: getting the code, installing the remote script in Ableton, and configuring your AI assistant.

### Step 1: Get the Code

First, clone the repository and install the required Python package.

1.  **Clone the Repository:**
    ```bash
    git clone https://github.com/l50/ableton-mcp-extended.git
    cd ableton-mcp-extended
    ```

2.  **Install the Package:**
    This command installs the project in editable mode (or run `uv sync` if you use `uv`).
    ```bash
    pip install -e .
    ```

3.  **Verify Installation:**
    Run the following command. A success message indicates the Python component is correctly installed.
    ```bash
    python3 -c "from mcp.server.fastmcp import FastMCP; print('✅ Python package installed successfully!')"
    ```

---

### Step 2: Install the Ableton Remote Script

Ableton Live loads control scripts from a specific user directory.

Your Ableton Remote Scripts location depends on your operating system:

![image](https://github.com/user-attachments/assets/24997e12-8a80-433f-9070-ac72be684a87)

#### 🪟 Windows
```
C:\Users\[YourUsername]\Documents\Ableton\User Library\Remote Scripts\
```
**Quick way to find it:**
1. Open **File Explorer**
2. Paste this in the address bar: `%USERPROFILE%\Documents\Ableton\User Library\Remote Scripts`
3. Press **Enter**

#### 🍎 macOS
```
~/Music/Ableton/User Library/Remote Scripts/
```
**Quick way to find it:**
1. Open **Finder**
2. Press **Cmd + Shift + G**
3. Paste: `~/Music/Ableton/User Library/Remote Scripts`
4. Press **Enter**

### Install the Main Remote Script

The fastest way (on both macOS and Windows, using only the Python standard library) is to run the installer from the repository root:

```bash
python3 MCP_Server/install_remote_script.py
```

It copies `AbletonMCP_Remote_Script/__init__.py` into `<User Library>/Remote Scripts/AbletonMCP/`, backs up any existing copy as `__init__.py.bak-YYYYMMDD-HHMMSS`, and clears `__pycache__`. Pass `--user-library PATH` if your User Library is not at the default location (`~/Music/Ableton/User Library` on macOS, `~/Documents/Ableton/User Library` on Windows).

To install manually instead:
1. **Create folder:** In your Remote Scripts directory, create a new folder called `AbletonMCP`
2. **Copy file:** Copy `AbletonMCP_Remote_Script/__init__.py` into the `AbletonMCP` folder

**Your folder structure should look like:**
```
Remote Scripts/
├── AbletonMCP/
│   └── __init__.py
└── (other scripts...)
```

Same manual steps apply if you want to install the experimental UDP version of Ableton MCP server: create `AbletonMCP_UDP` and place `Ableton-MCP_hybrid-server/AbletonMCP_UDP/__init__.py` inside.

> 💡 **Tip:** Double-check this folder structure - it's the most common source of installation issues.

### Updating the Remote Script

The server checks the loaded Remote Script at connect (`get_capabilities`) and warns when the copy in Live is older than this server needs—including if you previously installed the upstream `uisato/ableton-mcp-extended` script. You can also inspect both sides anytime with the `get_server_info` tool.

Run `python3 MCP_Server/install_remote_script.py` from the checkout and restart Live; [Updating the Remote Script](README.md#updating-the-remote-script) in the README describes the warning, the installer and its options.

To update by hand, copy the new `__init__.py` over the old one, then:

1. **Delete the `__pycache__` folder** inside your installed `AbletonMCP` folder (and inside `AbletonMCP_UDP` if you use it). Live caches the compiled script there and can keep loading the stale `.pyc` instead of your new file.
2. **Quit and restart Ableton Live** so it loads the new script.

If a new command reports `Unknown command`, targeting a clip by name fails with `Clip index -1 out of range`, or a fix doesn't seem to take effect, check for a leftover `__pycache__` first.

---

### Step 3: Configure Ableton Live

Enable the Remote Script:

1.  **Open or restart Ableton Live.**
2.  Navigate to **Preferences** (`Ctrl + ,` or `Cmd + ,`).
3.  Go to the **Link, Tempo & MIDI** tab.
4.  In an empty **Control Surface** slot, select **AbletonMCP** from the dropdown menu.
5.  Set the **Input** and **Output** for the `AbletonMCP` surface to **None**.
6.  Close the Preferences window.

When the script is loaded correctly, you will see a message in Ableton's status bar: **"AbletonMCP: Listening for commands on port 9877"**.

---

### Step 4: Connect Your AI Assistant

Choose your preferred AI assistant:

### 🔵 Claude Desktop

1. **Open Claude Desktop**
2. Go to **Claude** → **Settings** → **Developer**
3. Click **"Edit Config"**
4. **Replace the entire content** with:

```json
{
  "mcpServers": {
    "AbletonMCP": {
      "command": "python3",
      "args": [
        "/path/to/ableton-mcp-extended/MCP_Server/server.py"
      ]
    }
  }
}
```

On Windows, use `"command": "python"` and double backslashes in the path (for example `"C:\\path\\to\\ableton-mcp-extended\\MCP_Server\\server.py"`). If the installed `ableton-mcp-extended` console script is on your `PATH`, you can also use `"command": "ableton-mcp-extended"` with no `args`.

5. **Update the path:** Replace `/path/to/ableton-mcp-extended` with your actual installation path
6. **Save** and **restart Claude Desktop**

#### 🔍 Finding Your Installation Path
**Windows:**
```bash
# In your ableton-mcp-extended folder, run:
echo %CD%\MCP_Server\server.py
```

**macOS:**
```bash
# In your ableton-mcp-extended folder, run:
echo $PWD/MCP_Server/server.py
```

### 🟡 Cursor IDE

1. **Open Cursor**
2. Go to **Settings** → **MCP**
3. **Add new MCP server:**
   - **Paste this**:

```json
{
  "mcpServers": {
    "AbletonMCP": {
      "command": "python3",
      "args": [
        "/path/to/ableton-mcp-extended/MCP_Server/server.py"
      ]
    }
  }
}
```

4. **Save settings**

### Verify AI Connection

**For Claude Desktop:**
Look for a **🔨 hammer icon** in the chat interface - this indicates MCP tools are loaded.

**For Cursor:**
You'll see a green dot next to the MCP server icon, and a message saying how many tools are enabled.

You might have to restart your AI assistant in order for changes to impact.

---

### Step 5: Test Your Installation

To confirm everything is working, try these commands in your AI assistant:

### Basic Tests
1. **"Get information about my current Ableton session"**
   - Should return details about your Ableton project

2. **"Create a new MIDI track"**
   - Should create a new track in Ableton

3. **"What tracks do I currently have?"**
   - Should list your tracks

If all three commands work correctly, congratulations! 🎉 Your installation is complete.

---

### Optional: Advanced Features

<details>
<summary><strong>⚡ High-Performance UDP Server (For Real-Time Control)</strong></summary>

For ultra-low latency parameter control (like the XY Mouse Controller example):

1. **Install UDP Remote Script:**
   - Create folder: `Remote Scripts/AbletonMCP_UDP/`
   - Copy: `Ableton-MCP_hybrid-server/AbletonMCP_UDP/__init__.py`

2. **Configure in Ableton:**
   - Add another Control Surface: "AbletonMCP_UDP"
   - Input/Output: "None"

3. **Test XY Mouse Controller:**
   ```bash
   cd experimental_tools/xy_mouse_controller
   pip install -r requirements.txt
   python mouse_parameter_controller_udp.py
   ```

**Perfect for:** Live performance, real-time effects, expressive control.

Note: both remote scripts (TCP and UDP) can co-exist without issues.
</details>

<details>
<summary><strong>🎤 ElevenLabs Voice Integration</strong></summary>

Add AI voice generation to your workflow:

1. **Get ElevenLabs API Key:**
   - Sign up at [elevenlabs.io](https://elevenlabs.io)
   - Get your API key from account settings

2. **Add to AI Assistant Config:**
   ```json
   {
     "mcpServers": {
       "AbletonMCP": {
         "command": "python3",
         "args": ["/path/to/ableton-mcp-extended/MCP_Server/server.py"]
       },
       "ElevenLabs": {
         "command": "python3",
         "args": ["/path/to/ableton-mcp-extended/elevenlabs_mcp/server.py"],
         "env": {
           "ELEVENLABS_API_KEY": "your-api-key-here"
         }
       }
     }
   }
   ```

3. **Test Voice Generation:**
   Try: *"Generate a voice saying 'Hello from ElevenLabs' and import it into Ableton"*

**Perfect for:** Vocals, narration, podcast production, creative voice effects
</details>

---

## 🛠️ Troubleshooting

### ❌ Common Issues & Solutions

<details>
<summary><strong>🔴 "AbletonMCP not found in Control Surface list"</strong></summary>

**Possible causes:**
- Remote Script not in correct folder
- File permissions issue
- Incorrect folder name

**Solutions:**
1. Verify folder path: `Remote Scripts/AbletonMCP/__init__.py`
2. Check file permissions (should be readable)
3. Restart Ableton Live completely
4. Check Ableton's log for error messages
</details>

<details>
<summary><strong>🟡 "No hammer icon in Claude Desktop"</strong></summary>

**Possible causes:**
- Incorrect path in config file
- Python not in system PATH
- MCP server file missing

**Solutions:**
1. Verify Python installation: `python --version`
2. Check absolute path to server.py file
3. Use double backslashes on Windows: `C:\\path\\to\\file`
4. Restart Claude Desktop after config changes
</details>

<details>
<summary><strong>🟠 "Connection refused" or "Socket error"</strong></summary>

**Possible causes:**
- Ableton not running
- Remote Script not loaded
- Firewall blocking connection

**Solutions:**
1. Make sure Ableton Live is running
2. Verify Remote Script is selected in Ableton preferences
3. Check Windows Firewall/macOS firewall settings
4. Try restarting both Ableton and your AI assistant
</details>

<details>
<summary><strong>🔵 "Python not found" error</strong></summary>

**Solutions:**
1. **Install Python:** Download from [python.org](https://python.org)
2. **Add to PATH:** During installation, check "Add Python to PATH"
3. **Verify installation:** Open terminal, type `python --version`
4. **Use full path:** If still issues, use full Python path in config
</details>

<details>
<summary><strong>🍎 macOS UI tools say "macOS blocked UI scripting" or fail to capture</strong></summary>

The macOS UI-driving tools (`export_audio`, `export_video`, `get_ui_state`, `clear_selection`, `save_set`, `save_set_as`, `insert_time`, `delete_time`, `cut_time`, `paste_time`, `duplicate_time`, `set_track_automation`, `get_track_automation` when listing breakpoints, `get_track_delay`, `set_track_delay`, `delete_take_lane_clip`, `delete_take_lane`, `freeze_tracks`, `unfreeze_tracks`, `capture_device_window`, `list_set_tracks` / `load_set_track` UI fallback, and `duplicate_track` with `clear_take_lanes`—see [UI state and safety](README.md#ui-state-and-safety-macos)) drive Live through macOS UI scripting, which needs permissions the Remote Script tools don't.

**Solutions:**
1. System Settings > Privacy & Security > **Accessibility**: turn on the app that runs the MCP server (Claude, Terminal, Cursor, ...)
2. System Settings > Privacy & Security > **Automation**: allow that app to control **System Events**
3. For `capture_device_window`, also turn on **Screen & System Audio Recording** (Screen Recording) for the same app
4. Restart the app after changing these settings
5. Close any dialog open in Live, stop playback/recording, turn off Key Map / MIDI Map / Computer MIDI Keyboard, and keep your hands off the mouse and keyboard while a UI tool runs
</details>

### 🔧 Advanced Troubleshooting

**Server Logs & Stdio Supervisor:**
By default `MCP_Server/server.py` runs a crash-resilient stdio supervisor (`MCP_Server/supervisor.py`) that spawns `server.py --worker`, respawns it if it exits unexpectedly, and replays the MCP `initialize` handshake.

1. Inspect the rotating log file at `logs/ableton-mcp.log` inside the repository (override its path with `ABLETON_MCP_LOG=/path/to/file.log`).
2. To run the server directly in-process without the supervisor, set `ABLETON_MCP_NO_SUPERVISOR=1` or pass `--worker` (`python3 MCP_Server/server.py --worker`).
3. Call the `get_server_info` tool from your AI assistant to verify the loaded Remote Script matches your checkout.

**Test Components Individually:**
```bash
# Test Python installation
python3 --version

# Test MCP server worker directly (waits on stdio; Ctrl+C to exit)
python3 MCP_Server/server.py --worker

# Test Ableton connection (with Ableton running)
python3 -c "import socket; s = socket.socket(); s.connect(('localhost', 9877)); print('✅ Connected')"

# Run the offline unit test suite
uv run --extra test python -m pytest -q --cov
```

---

## Capabilities Demonstration

📹 **See Ableton MCP Extended in action:** https://www.youtube.com/watch?v=7ZKPIrJuuKk

---

## Installation Complete!

**You're now ready to co-create with your AI assistant!**

### 🚀 Next Steps:
1. **[Watch the Demo Video](#capabilities-demonstration)** - See the amazing possibilities
2. **[Browse the Tool Reference](README.md#tool-reference)** - See all 100 available MCP tools
3. **[Join the Upstream Community](https://patreon.com/uisato)** - Share your creations

---

## 💬 Need Help?

- **🐛 Found a bug in this fork?** [Open an issue](https://github.com/l50/ableton-mcp-extended/issues)
- **❓ Upstream project & discussions:** [uisato/ableton-mcp-extended](https://github.com/uisato/ableton-mcp-extended/discussions)

---

<div align="center">

**Welcome to the future of music production!**

*Ready to make music through conversation? Let's create something amazing together.*

</div> 
