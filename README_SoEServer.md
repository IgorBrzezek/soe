# Serial over Ethernet Server (SoE Server)

**Program:** `serial_server_0.0.8_LinWin.py`
**Version:** 0.0.8
**Platform:** Windows / Linux (Cross-platform)
**Author:** Igor Brzezek
**Release Date:** December 24, 2026

## Version History

### v0.0.8 (December 24, 2026) - [REVIEW - SERIAL LINE SETTINGS, ROBUST PROTOCOL, CONFIG LOOKUP]
**Major Fixes & Improvements:**
- **Full Serial Line Settings Applied**: `--line` settings (data bits, parity, stop bits, flow control `N`/`X`/`H`/`R`/`D`) are now passed to `serial.Serial` (previously only `--baud` was applied). Accepted baud range is `50`–`4000000`.
- **Stream-Safe Protocol Parser**: Rewrote command extraction so protocol frames (`__#...#__`) mixed with serial payload, glued commands, and split TCP segments are handled without losing data.
- **Session & Serial Lifecycle**: One serial reader thread per session (`threading.Event` shutdown + serialized socket writes), stale buffered serial bytes discarded on connect, authentication handshake timeout (`15s`), periodic server `KEEPALIVE` heartbeat (`--keepalive`), and clean serial port reopen on device errors.
- **Config File Lookup & Parsing**: Implemented documented priority order (`--cfgfile`, `/etc/soe/soeserver.conf`, `./soeserver.conf`), loaded `showtransfer` from config, preserved `#` and `%` characters inside passwords, warned on unknown options/colors, and validated `--sec` files up front.
- **Security & SSL**: Constant-time password comparison (`hmac.compare_digest`), TLS 1.2+ enforcement, and `--secauto` certificates created in a private temporary directory removed immediately after loading (no `temp.crt`/`temp.key` left in CWD).
- **UI & Signal Handling**: Thread-safe TUI/log file locking, no-wrap status bars, `--mono` properly overriding `--color`/`color = True`, signal-safe `SIGWINCH` resize and `SIGTERM` shutdown, and single-setup POSIX `cbreak` keyboard handling.
- **Networking**: IPv6 support for `-a`/`--address`, `TCP_NODELAY`, and `SO_KEEPALIVE`.
- **CLI**: Added `--version` and cleaner error reporting (`FriendlyArgumentParser`).

### v0.0.53 (February 4, 2026) - [FIX - SSL HANDSHAKE & PACKET FRAGMENTATION]
- Windows Named Pipe support (`--namedpipe`), SSL setup moved outside loop, initial packet buffering and validation.

### v0.0.52b (January 10, 2026) - [FEAT - CONFIGURABLE TUI BUFFERS]
Previous version with configurable TUI buffer functionality.

## 1. Description

**SoE Server** is a multi-threaded Python application designed to act as a transparent bridge between a local Serial Port (COM/TTY) and a TCP/IP network. It operates as a **TCP Server**, listening for incoming connections from remote clients (such as *SoE Client*, *SoE Bridge*, or raw TCP tools) and bidirectionally forwarding data between the serial interface and the network socket.

The "LinWin" suffix indicates native support for both **Linux** (e.g., `/dev/ttyS0`, `/dev/ttyUSB0`) and **Windows** (e.g., `COM1`) environments, with automatic OS detection for keyboard handling and terminal setup.

### Key Features
*   **Bidirectional Bridging:** Full-duplex communication between Serial and TCP (IPv4 and IPv6).
*   **Full Serial Port Control:** Configures baud rate, data bits (`5`–`8`), parity (`N`/`O`/`E`/`M`/`S`), stop bits (`1`/`2`), and flow control (`N`/`X`/`H`/`R`/`D`).
*   **Windows Named Pipe Support:** Can use Windows Named Pipes instead of physical COM ports for IPC communication.
*   **Advanced TUI (Text User Interface):** Split-screen terminal interface showing system logs and real-time data traffic simultaneously.
*   **Security:** TLS 1.2+ encryption (`--secauto` or `--sec`) and constant-time password authorization (`--pwd`) with authentication timeout.
*   **Stream Protocol Handshake:** Supports the `__#...#__` handshake protocol for version exchange, keepalives, and serial port parameter reporting.
*   **Logging:** Thread-safe, rotation-based logging for system events (`--log`) and raw binary data traffic (`--logdata`).
*   **Configurable:** Controllable via CLI arguments or hierarchical configuration file (`soeserver.conf`).

---

## 2. Requirements & Installation

The application requires **Python 3.6+** (tested on Python 3.9 and 3.13).

### Dependencies
The program checks for missing libraries on startup.
*   **pyserial** (Required): For serial port communication.
*   **cryptography** (Optional): Required only when using `--secauto` (self-signed certificate generation).
*   **pywin32** (Optional, Windows only): Required for Named Pipe functionality (`--namedpipe`).

**Installation:**
```bash
# Basic installation (Linux/Mac)
pip install pyserial

# Full installation with --secauto SSL support
pip install pyserial cryptography

# Windows installation with Named Pipe support
pip install pyserial cryptography pywin32
```

---

## 3. Usage & Quick Start

### Basic Usage
To start the server bridging `COM1` to TCP port `10001`:

```bash
# Serial port example
python serial_server_0.0.8_LinWin.py --port 10001 --comport COM1 --baud 9600 --line 8N1N

# Windows Named Pipe example
python serial_server_0.0.8_LinWin.py --port 10001 --namedpipe mypipe
```

### Modes of Operation
1.  **TUI Mode (Default):** Displays a split-window interface for system logs and optional data monitor.
2.  **Batch Mode (`-b` or `--batch`):** No output to stdout/interface (useful for background services/daemons).
3.  **No-TUI Mode (`--notui`):** Prints line-by-line logs to stdout without TUI window management.

---

## 4. Configuration File (`soeserver.conf`)

The program looks for a configuration file in the following order (loads the **first one found**):
1.  File specified by `--cfgfile` argument.
2.  `/etc/soe/soeserver.conf`
3.  `./soeserver.conf` (Current working directory)

The configuration file uses standard INI format (`interpolation=None`). Below is a detailed explanation of all supported parameters.

### `[DEFAULT]` Section

#### Communication Settings
| Parameter | Description | Default |
| :--- | :--- | :--- |
| `port` | **Required.** TCP port to listen on (`1`–`65535`). | `None` (Must be set) |
| `address` | IPv4 or IPv6 address to bind to. `0.0.0.0` listens on all IPv4 interfaces. | `0.0.0.0` |
| `comport` | Serial port identifier (e.g., `COM1` or `/dev/ttyS0`). Mutually exclusive with `namedpipe`. | OS Dependent |
| `namedpipe`| **(Windows Only)** Named Pipe to use instead of COM port. Mutually exclusive with `comport`. | `None` |
| `baud` | Serial baud rate (`50`–`4000000`). | `9600` |
| `line` | Connection parameters in format `8N1N` (`Bits`/`Parity`/`Stop`/`Flow`). | `8N1N` |
| `keepalive` | Interval (in seconds) for protocol heartbeat messages (`0` = disabled). | `120` |

#### Security
| Parameter | Description | Default |
| :--- | :--- | :--- |
| `pwd` | Password required for client connection. If empty, authorization is open. | `None` |
| `secauto` | `True/False`. Enable TLS with auto-generated self-signed cert. | `False` |
| `sec` | Path to custom certs: `cert.pem,key.pem`. | `None` |

#### Logging
| Parameter | Description | Default |
| :--- | :--- | :--- |
| `log` | Filename for system event logs. Append `,new` to rotate on start. | `None` |
| `logmax` | Max number of rotated log files to keep. | `10` |
| `logsizemax` | Max size (KB) before rotating log files. | `4096` |
| `logdata` | Filename for **RAW** binary traffic dump. | `None` |
| `logdatamax` | Max number of data log files. | `10` |
| `logdatasizemax` | Max size (KB) of data log files. | `8192` |

#### Interface & Debug
| Parameter | Description | Default |
| :--- | :--- | :--- |
| `debug` | Enable verbose internal debug messages. | `False` |
| `color` | Enable ANSI colors. | `False` |
| `mono` | Disable colors even if `color` / `--color` is set. | `False` |
| `count` | Show byte counters (IN/OUT) in the status bar. | `False` |
| `showtransfer`| Show data in TUI/logs. Format: `mode,filter` (e.g., `ascii,all` or `hex,in`). | `None` |
| `notui` | Disable the TUI window manager (simple text output). | `False` |
| `batch` | Silent mode (no screen output). | `False` |
| `logbufferlines`| Number of lines to keep in the System Log scrollback. | `2000` |
| `transferbufferlines`| Number of lines to keep in the Data Monitor scrollback. | `2000` |

### `[COLORS]` Section
Allows customization of the TUI colors.
*   **Keys:** `version`, `cl_version`, `lip`, `rip`, `lport`, `rport`, `sportname`, `rportname`, `sportspeed`, `rportspeed`, `sportline`, `rportline`, `raw`, `raw_bg`, `sec`, `bg_statusline`, `fg_statusline`, `tags`, `brackets`, `dir_in`, `dir_out`, `cmd`, `acthead`.
*   **Values:** `RED`, `GREEN`, `YELLOW`, `BLUE`, `MAGENTA`, `CYAN`, `WHITE`, `BOLD`, `INVERSE`, `BG_BLACK`, `BG_RED`, `BG_GREEN`, `BG_YELLOW`, `BG_BLUE`, `BG_MAGENTA`, `BG_CYAN`, `BG_WHITE`.

---

## 5. Command Line Arguments

CLI arguments override settings in the config file.

| Argument | Description |
| :--- | :--- |
| `-p`, `--port` | TCP Listening Port. |
| `-a`, `--address` | Interface IPv4 or IPv6 address to bind (default `0.0.0.0`). |
| `--comport` | Serial port name. Mutually exclusive with `--namedpipe`. |
| `--namedpipe` | **(Windows Only)** Named Pipe name. Mutually exclusive with `--comport`. |
| `--baud` | Serial baud rate (`50`–`4000000`). |
| `--line` | Serial parameters (e.g., `8N1N`). |
| `--keepalive` | Heartbeat interval in seconds (`0` = off, default `120`). |
| `--pwd` | Set connection password. |
| `--secauto` | Enable automatic TLS (requires `cryptography`). |
| `--sec CERT,KEY` | Enable TLS with specific cert/key files. |
| `--log FILE[,new]` | Enable system logging to file. |
| `--logmax`, `--logsizemax` | System log rotation count and max size in KB. |
| `--logdata FILE[,new]` | Enable raw data logging to file. |
| `--logdatamax`, `--logdatasizemax` | Data log rotation count and max size in KB. |
| `--showtransfer [ARG]` | Enable data visualization (e.g., `--showtransfer ascii,all`). |
| `--color`, `--mono` | Enable colors or force monochrome (`--mono` overrides `--color`). |
| `--count` | Display IN/OUT counters in status line. |
| `--debug` | Enable debug messages. |
| `-b`, `--batch` | Run without any console output. |
| `--notui` | Run with standard stdout output (no window management). |
| `--cfgfile FILE` | Load specific configuration file. |
| `--version` | Show version and exit. |
| `-h`, `--help` | Show usage or full help. |

---

## 6. Validation & Error Handling

### Argument & Config Validation
*   **Port:** Must be `1`–`65535` (mandatory).
*   **Address:** Validated as IPv4 or IPv6 literal.
*   **Serial / Named Pipe:** `--comport` and `--namedpipe` are mutually exclusive; `--namedpipe` is Windows-only.
*   **Serial Parameters:** Baud rate `50`–`4000000`; `--line` must be 4 characters: `DataBits[5-8]` + `Parity[N/O/E/M/S]` + `StopBits[1/2]` + `Flow[N/X/H/R/D]` (case-insensitive).
*   **Security:** `--secauto` and `--sec` are mutually exclusive; `--sec` verifies `CERT,KEY` format and file existence.
*   **Logging:** Parent directories for `--log`/`--logdata` must exist; rotation counts and KB limits must be `>= 1`; buffer lines `>= 10`.
*   **Showtransfer:** Validated as `[ascii|hex][,[in|out|all]]`.

---

## 7. Interface (TUI) & Controls

When running in default mode, the screen is divided into sections:

1.  **Header:** Shows status, SSL mode, version, and buffer usage.
2.  **Window 0 (Top):** System Logs (connections, errors, status changes).
3.  **Window 1 (Bottom):** Data Transfer Monitor (real-time ASCII/HEX view of traffic).
4.  **Status Line (Bottom):** Connection details, IP/Ports, Baud rates, Counters.

### Keyboard Shortcuts
*   `TAB`: Switch focus between **System Log** and **Data Monitor** windows.
*   `UP` / `DOWN` Arrows: Scroll the text in the currently active window.
*   `CTRL+C`: Soft-disconnects an active client; if idle, gracefully shuts down the server.

---

## 8. Protocol & Security

### Handshake Protocol
The server uses a custom handshake (`__#...#__`) to negotiate with compatible clients (`serial_client`, `serial_bridge`):
*   Version exchange (`GETVER`, `CL_VER`, `BR_VER`, `SRV_VER`).
*   Keepalive negotiation & heartbeats (`GET_KA_TIMEOUT`, `MY_KA_TIMEOUT`, `KEEPALIVE`).
*   Remote serial parameter exchange (`ASK_COM_PARAMS`, `COM_PARAMS`).

### Security Modes
1.  **RAW (Default):** Plain TCP. Data is forwarded as-is.
2.  **Protected (`--pwd`):** Client must send `__#PWD_<password>#__` within 15 seconds. Verified in constant time; invalid passwords receive `__#BADPWD#__` and disconnect.
3.  **SSL/TLS (`--sec` / `--secauto`):** The TCP socket is wrapped in TLS 1.2+.
    *   `--secauto`: Generates an ephemeral self-signed certificate loaded via a private temporary directory and removed immediately.

---

## 9. Examples

### Example 1: Simple Debug Server
Listen on port 5000, bridge to Windows COM3, show hex data on screen.
```bash
python serial_server_0.0.8_LinWin.py -p 5000 --comport COM3 --showtransfer hex,all
```

### Example 2: Windows Named Pipe Server
Listen on port 5000, bridge to Windows Named Pipe "MySerialPipe".
```bash
python serial_server_0.0.8_LinWin.py -p 5000 --namedpipe MySerialPipe --showtransfer ascii,all
```

### Example 3: Secure Linux Server
Listen on all interfaces, port 8888, bridge to `/dev/ttyUSB0`, use SSL auto-generation, require password `secret`, and log everything to files.
```bash
python3 serial_server_0.0.8_LinWin.py \
  --port 8888 \
  --comport /dev/ttyUSB0 \
  --baud 115200 \
  --line 8N1N \
  --secauto \
  --pwd secret \
  --log /var/log/soe_sys.log \
  --logdata /var/log/soe_data.bin
```

### Example 4: Using Configuration File
```bash
python serial_server_0.0.8_LinWin.py --cfgfile ./mysettings.conf
```

## Screenshots

### 1. Colored TUI with ASCII Transfer Monitor (`--color --count --showtransfer ascii,all --secauto`)
Shows the top active header, TLS startup and authentication events, live Cisco C1700 output in the `DATA TRANSFER MONITOR`, and the bottom connection status bar with byte counters.
![SoE Server Colored TUI](screenshots/server_tui_cisco.png)

### 2. Hexadecimal Data Monitor (`--showtransfer hex,all --color --count`)
Displays transmitted serial bytes in hexadecimal format for low-level protocol or framing diagnostics.
![SoE Server Hex Monitor](screenshots/server_hex_monitor.png)

### 3. Monochrome TUI (`--mono --count`)
High-contrast inverse-video headers and status bar for monochrome terminals or accessibility.
![SoE Server Monochrome TUI](screenshots/server_mono_tui.png)

### 4. Standard Line Output Mode (`--notui --color --count`)
Scrolling terminal log mode without split TUI panes, including clean per-session duration and byte-count summaries.
![SoE Server Line Output](screenshots/server_notui_cli.png)
