# Serial Device Emulator (serial_emu)
**Version:** 0.0.8  
**Author:** Igor Brzezek  
**Date:** 31.12.2026

## Overview

**Serial Device Emulator** (`serial_emu`) is a Python-based utility designed to simulate a physical serial device (modeling a Cisco IOS console) on a standard PC. It allows developers and network engineers to test serial terminal software, bridges, and servers without needing physical hardware.

The emulator accepts connections via **Physical Serial Ports** (`COMx` / `/dev/tty*`), **Linux/POSIX Virtual PTYs** (`--vport`), or **Windows Named Pipes** (`--namedpipe`), providing a Text User Interface (TUI) and a responsive interactive console that maps Cisco-like commands to real OS commands (Windows/Linux).

## Key Features

*   **Cisco IOS-like CLI:** Simulates User Exec (`>`), Privileged Exec (`#`), and Configuration (`(config)#`) modes, including Tab completion, Backspace/DEL editing, `Ctrl-C`, `Ctrl-Z`, and Up/Down command history.
*   **Triple Connectivity:**
    *   **Physical Serial Ports:** Works with COM ports on Windows and `/dev/tty*` on Linux.
    *   **Virtual Serial Ports (`--vport`):** Creates a raw Linux/POSIX PTY (`--vport /tmp/ttyEMU0` or `--vport` auto) that stays open across client disconnects/reconnects.
    *   **Named Pipes:** Overlapped asynchronous Windows Named Pipe server (`--namedpipe`) supporting client reconnections.
*   **Real System Integration:** Translates simulated commands (e.g., `show interfaces`) into actual OS commands (e.g., `ipconfig` or `ip addr show`), returning real-time data.
*   **Text User Interface (TUI):**
    *   Live status bar showing port parameters, connection status, and optional IN/OUT byte counters.
    *   **Smart Resizing:** Signal-safe `SIGWINCH` and terminal resize detection.
    *   **Peer Detection:** On Windows Named Pipes, detects if a **Serial Server** (`SRV`) or **Bridge** (`BR`) is connected.
    *   **Monochrome Mode:** High-contrast inverse video mode for legacy terminals.
*   **Customizable:** Configurable via CLI arguments, `serial_emu.conf`, and `emu_commands.txt`.

## Requirements

*   **Python:** 3.6 or higher (tested on Python 3.9 and 3.13)
*   **Dependencies:**
    *   `pyserial`
    *   `pywin32` (Windows only, for Named Pipe support)

### Installation

```bash
pip install pyserial
# If on Windows:
pip install pywin32
```

## Usage

### Basic Syntax

```bash
python serial_emu.py [options]
```

### Configuration Hierarchy

The application loads configuration in the following priority order (highest to lowest):
1.  **CLI Arguments** (e.g., `--baud 115200`)
2.  **Configuration File** (`--cfgfile FILE`, or `./serial_emu.conf` if present)
3.  **Internal Defaults** (Hardcoded values)

### Command Line Options

| Category | Option | Description |
| :--- | :--- | :--- |
| **Connection** | `--comport PORT` | Serial port (`COMx` creates PTY on POSIX or opens COM on Windows; `/dev/tty*` on Linux). |
| | `--vport [PATH]` | (Linux/POSIX) Create a virtual PTY port (optional symlink `PATH`, or `auto`). |
| | `--namedpipe NAME` | (Windows) Create Named Pipe (e.g., `device-sim`). |
| | `--baud RATE` | Baud rate, `50`–`4000000` (default: `9600`). |
| | `--line FORMAT` | Line settings `[Bits][Parity][Stop][Flow]` (default: `8N1N`). |
| **Device Sim** | `--hostname NAME` | Simulated hostname (default: `device-sim`). |
| | `--device-name NAME` | Device name shown in `show version` (default: `DEVICE-SIM`). |
| | `--device-model MODEL` | Model string shown in `show version` (default: `IOS XE`). |
| | `--device-version VER` | OS version shown in `show version` (default: `16.12.01`). |
| | `--enable-password PWD` | Password for `enable` command (default: `cisco`). |
| | `--login-banner BOOL` | Show login banner: `true`/`false` (default: `true`). |
| | `--login-message TEXT` | Custom login banner message. |
| | `--enable-history BOOL` | Enable Up/Down arrow command history: `true`/`false` (default: `true`). |
| **Files & UI** | `--cmdfile FILE` | Path to CSV file for custom command mapping. |
| | `--cfgfile FILE` | Load configuration from `FILE` (default: `./serial_emu.conf`). |
| | `--tui` / `--notui` | Enable or disable the bottom status bar interface. |
| | `--mono` | Enable monochrome mode (inverse video). |
| | `--count` | Show IN/OUT byte counters in the status line. |
| **Misc** | `-b`, `--batch` | Batch mode (suppresses console and TUI output for automation). |
| | `--debug` | Enable verbose debug output. |
| | `-h`, `--help` | Show help message and exit. |
| | `--version` | Show version and exit. |

## Usage Examples

### 1. Simulating a Device on a Linux Virtual Serial Port (PTY)
Ideal for local testing with `minicom`, `serial_server_0.0.8_LinWin.py`, or `serial_bridge_0.0.8_LinWin.py` on Linux without physical hardware.

```bash
python3 serial_emu.py --vport /tmp/ttyEMU0 --tui --count
```
*   **Result:** Creates a raw PTY symlinked at `/tmp/ttyEMU0` and cleans it up on exit.

### 2. Simulating a Device on a Named Pipe (Windows)
Ideal for testing with `serial_server` or `serial_bridge` on Windows.

```bash
python serial_emu.py --namedpipe device-sim --tui
```
*   **Result:** Creates `\\.\pipe\device-sim`.
*   **Detection:** If you connect a compatible Serial Server to this pipe, the status line changes from `DISCONNECTED` to `CONNECTED SRV` in green.

### 3. Physical Serial Port with Custom Baud Rate
```bash
python serial_emu.py --comport COM3 --baud 115200 --hostname CoreRouter
```

### 4. Monochrome Mode (Accessible)
Useful for high-contrast requirements or terminals with limited color support.
```bash
python3 serial_emu.py --vport /tmp/ttyEMU0 --mono
```
*   **Result:** The status line renders in inverse video instead of blue/red/green colors.

## Configuration Files

### `serial_emu.conf`
You can save persistent settings in this file:
```ini
[DEFAULT]
vport = /tmp/ttyEMU0
baud = 9600
line = 8N1N
hostname = Lab-Router-01
enable_password = secret
tui = True
mono = False
cmdfile = emu_commands.txt
```

### `emu_commands.txt`
Map simulated commands to real OS commands.  
**Format:** `"simulated_command","linux_command","windows_command"`

```csv
# Example
"show ip interface brief","ip addr show","ipconfig"
"show processes","ps aux","tasklist"
"show version","uname -a","systeminfo | findstr OS"
```

## Simulated Command Reference

Once connected to the emulator's console, the following commands are available. Tab completion and Up/Down history are supported.

### Built-in Cisco-like Commands
| Command | Description |
| :--- | :--- |
| `enable` | Enter Privileged Exec mode (password required). |
| `disable` | Return to User Exec mode. |
| `configure terminal` (`conf t`) | Enter Configuration mode. |
| `hostname <name>` | Change the device hostname (inside configuration mode). |
| `Ctrl-Z` / `end` | Exit Configuration mode directly back to Privileged Exec mode. |
| `show version` | Display simulated device name, model, version, and uptime. |
| `show running-config` | Dump the simulated running configuration. |
| `write memory` | Simulate saving configuration. |
| `history` / `clear history` | Show or clear command history. |
| `help` / `?` | Show available built-in commands and loaded custom command count. |
| `exit` / `quit` | Return from Privileged Exec or Configuration mode. |

### System Mapped Commands (Examples)
These commands execute real OS commands on the host machine and return the output to the serial console.

| Simulated Command | Windows Execution | Linux Execution |
| :--- | :--- | :--- |
| `show interfaces` | `ipconfig` | `ip addr show` |
| `show arp` | `arp -a` | `arp -a` |
| `show routes` | `route print` | `ip route show` |
| `show processes` | `tasklist` | `ps aux` |
| `show memory` | `wmic OS get ...` | `free -h` |
| `show uptime` | `systeminfo ...` | `uptime` |

*(See `emu_commands.txt` for the full list of mapped commands.)*

## Troubleshooting

1.  **Named Pipe Error (Windows):**
    *   *Error:* `ImportError: No module named win32pipe`
    *   *Fix:* Run `pip install pywin32`.

2.  **Virtual Port Error (`--vport` on Windows or `--namedpipe` on Linux):**
    *   Use `--vport` on Linux/POSIX and `--namedpipe` on Windows. `--comport` works on both platforms.

3.  **Colors not showing / Weird characters:**
    *   Ensure your terminal supports ANSI escape codes.
    *   On Windows `cmd.exe`, VT100 mode is enabled automatically.
    *   Use `--mono` if colors are unreadable.

4.  **"mutually exclusive" error for `--comport`, `--vport`, and `--namedpipe`:**
    *   Pass only one transport option on the CLI. If a different transport is set in `serial_emu.conf`, the CLI flag overrides it cleanly.

5.  **Status Line Artifacts:**
    *   The TUI handles `SIGWINCH` and terminal dimension changes automatically and uses no-wrap ANSI sequences (`\033[?7l`/`\033[?7h`) to prevent line wrapping artifacts.

## Screenshots

### 1. Colored TUI Status Bar (`--vport /tmp/ttyEMU0 --tui --count`)
Shows virtual PTY creation, active client connection status (`CONNECTED`), simulated hostname, serial framing, and live `IN`/`OUT` byte counters.
![Serial Emulator Colored TUI](screenshots/emu_tui_connected.png)

### 2. Interactive Cisco-like CLI Session
Demonstrates `show version`, `enable`, `configure terminal`, `hostname`, `Ctrl-Z`, and `show system-uptime` mapped via `emu_commands.txt`.
![Serial Emulator Interactive CLI](screenshots/emu_console_ios.png)

### 3. Monochrome TUI (`--mono --count`)
Inverse-video bottom status bar designed for high contrast and terminals with limited color support.
![Serial Emulator Monochrome TUI](screenshots/emu_mono_tui.png)

### 4. Console & Debug Mode (`--notui --debug`)
Line-by-line diagnostic output showing resolved configuration values, virtual port creation, and received input byte buffers.
![Serial Emulator Debug Mode](screenshots/emu_notui_debug.png)
