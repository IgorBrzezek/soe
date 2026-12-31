# Serial over Ethernet Bridge (SoE Bridge)

**Program:** `serial_bridge_0.0.8_LinWin.py`
**Version:** 0.0.8
**Platform:** Windows / Linux (Cross-platform)
**Author:** Igor Brzezek
**Release Date:** December 24, 2026

## Version History

### v0.0.8 (December 24, 2026) - [REVIEW - VIRTUAL PORT (--vport), STREAM PROTOCOL, CONFIG & SSL FIXES]
**Major New Features & Fixes:**
- **Linux/POSIX Virtual Serial Port (`--vport`):** Creates a raw PTY (`--vport /tmp/ttySOE0` or `--vport` for auto `/dev/pts/N`) so local serial tools (`minicom`, `picocom`, `screen`) can attach directly without external tools like `socat`. Preserves the PTY across client detach/reattach and cleans up the symlink on exit.
- **Fixed `--ask`, `--pwd` in RAW mode, and SSL without `--pwd`:** `--ask` now invokes `get_server_info_full_handshake()` and returns proper exit codes; `--pwd` works in both RAW and TLS modes; SSL works with or without `--pwd`.
- **Stream-Safe Protocol & Single-Loop I/O:** Replaced regex command stripping and non-blocking `SSLSocket` / multi-thread keepalive writes with `extract_commands()` and a single `select()` loop (blocking socket with `SOCKET_TIMEOUT`, `ssl.SSLSocket.pending()`, `TCP_NODELAY`, `SO_KEEPALIVE`, IPv6/DNS). Fixed the `elif` bug that skipped `ASK_CMD` when arriving alongside `GETVER_CMD`.
- **Full Serial Settings & Binary Data Logs:** Applied `M`/`S` parity and `N/X/H/R/D` flow control (`50`–`4000000` baud), fixed `--logdata` corruption so raw binary bytes are preserved untouched under `file_lock`.
- **Configuration & UI:** Implemented documented lookup order (`--cfgfile`, `/etc/soe/soebridge.conf`, `./soebridge.conf`), `#`/`%`-safe passwords, unknown key/color warnings, `--mono` override, signal-safe `SIGWINCH`/`SIGTERM`, no-wrap status bars, and single-setup POSIX `cbreak` keyboard handling.

### v0.0.70 (February 4, 2026) - [FIX: Proper DEFAULT_CONFIG Fallback]
- Added comprehensive validation, fixed CLI vs config precedence, overlapped Windows Named Pipe I/O, and immediate shutdown on Ctrl+C.

### v0.0.67 (February 2, 2026) - [NEW: Full Config Support + Custom Colors]
Previous version with configuration file support and customizable TUI colors.

## 1. Description

**SoE Bridge** is the client-side counterpart to the *SoE Server*. It acts as a transparent bridge between a remote TCP Server and a local Serial interface. While the Server *listens* for connections, the Bridge *initiates* a connection to a remote host and maps that data stream to a local resource.

This enables scenarios such as:
*   Connecting a physical device on "Computer A" (running SoE Server) to a local terminal program like `minicom` on "Computer B" (running SoE Bridge with `--vport`).
*   Connecting a legacy application or hardware port on "Computer B" (running SoE Bridge with `--comport`).
*   Connecting a VM (via Windows Named Pipe `--namedpipe`) to a remote serial device.

The "LinWin" suffix indicates native support for both **Linux** (e.g., `/dev/ttyUSB0`, `--vport /tmp/ttySOE0`) and **Windows** (e.g., `COM1` or `\\.\pipe\Name`).

### Key Features
*   **TCP Client Mode:** Actively connects to a remote TCP/IP server (IPv4, IPv6, DNS).
*   **Local Interfaces:**
    *   **Linux/POSIX Virtual Serial Port (`--vport`):** Creates a raw PTY (and optional symlink) for `minicom`, `picocom`, `screen`, etc.
    *   **Physical Serial Port (`--comport`):** Bridges network data to a real COM/TTY port with full line settings.
    *   **Windows Named Pipes (`--namedpipe`):** Creates a virtual pipe (e.g., `\\.\pipe\MyPipe`) for VMs (QEMU/VMware) or terminal apps.
*   **Advanced TUI:** Split-screen interface for monitoring system logs and raw data traffic simultaneously.
*   **Security:** TLS 1.2+ support (`--secauto`, `--sec`) and password authentication (`--pwd`).
*   **Stream Protocol Handshake:** Automatically exchanges version info, keepalives, and serial parameters with SoE Server.
*   **Logging:** Thread-safe, rotation-based system logs (`--log`) and raw binary data dumps (`--logdata`).

---

## 2. Requirements & Installation

The application requires **Python 3.6+** (tested on Python 3.9 and 3.13).

### Dependencies
*   **pyserial** (Required): For physical serial port communication.
*   **pywin32** (Required **only** if using `--namedpipe` on Windows).

*(Note: TLS/SSL uses Python's built-in `ssl` module; `cryptography` is not required by the Bridge.)*

**Installation:**
```bash
# Linux
pip install pyserial

# Windows (with Named Pipe support)
pip install pyserial pywin32
```

---

## 3. Usage & Quick Start

### Virtual Serial Port for Minicom (Linux/POSIX)
Create `/tmp/ttySOE0` on the local Linux machine connected to a remote SoE Server:
```bash
python3 serial_bridge_0.0.8_LinWin.py -H 192.168.1.10 -p 10001 --vport /tmp/ttySOE0 --secauto --pwd MySecret
```
Then attach `minicom` locally:
```bash
minicom -D /tmp/ttySOE0 -b 9600 -o
```

### Physical Serial Port
Connect local `COM17` (or `/dev/ttyUSB0`) to a server at `192.168.1.10:10001`:
```bash
python serial_bridge_0.0.8_LinWin.py -H 192.168.1.10 -p 10001 --comport COM17
```

### Windows Named Pipe (Windows Only)
Create a pipe `\\.\pipe\VMSerial` and connect to the server:
```bash
python serial_bridge_0.0.8_LinWin.py -H 192.168.1.10 -p 10001 --namedpipe VMSerial
```

### Modes of Operation
1.  **TUI Mode (Default):** Interactive split-screen interface with real-time monitoring.
2.  **No-TUI Mode (`--notui`):** Standard line-by-line stdout logging.
3.  **Batch Mode (`-b` / `--batch`):** Silent background operation.
4.  **Query Mode (`--ask`):** Connects briefly to check the server's version and configured serial parameters, then exits.

---

## 4. Configuration File (`soebridge.conf`)

The program looks for a configuration file in the following order (loads the **first one found**):
1.  File specified via `--cfgfile`.
2.  `/etc/soe/soebridge.conf`
3.  `./soebridge.conf` (Current working directory)

### `[DEFAULT]` Section

#### Connection Parameters (Network)
| Parameter | Description | Default |
| :--- | :--- | :--- |
| `host` | **Required.** IPv4/IPv6 address or hostname of the remote server. | `None` |
| `port` | **Required.** TCP port of the remote server (`1`–`65535`). | `None` |
| `pwd` | Password for authentication (if server requires it). | `None` |
| `keepalive` | Heartbeat interval in seconds (`0` = off). | `30` |

#### Serial / Virtual Port Parameters (Local)
*Note: Choose exactly one of `comport`, `vport`, or `namedpipe`.*

| Parameter | Description | Default |
| :--- | :--- | :--- |
| `comport` | Physical serial port (e.g., `COM1`, `/dev/ttyUSB0`). | `None` |
| `vport` | **(Linux/POSIX)** Create PTY virtual port (`auto` or symlink path e.g. `/tmp/ttySOE0`). | `None` |
| `namedpipe` | **(Windows Only)** Name of the pipe to create. | `None` |
| `baud` | Baud rate (`50`–`4000000`). | `9600` |
| `line` | Parameters: `[Bits 5-8][Parity N/O/E/M/S][Stop 1/2][Flow N/X/H/R/D]` (e.g., `8N1N`). | `8N1N` |

#### Security
| Parameter | Description | Default |
| :--- | :--- | :--- |
| `secauto` | `True/False`. Enable TLS 1.2+ (accept self-signed server cert). | `False` |
| `sec` | Path to client certs: `cert.pem,key.pem`. | `None` |

#### Logging & Interface
| Parameter | Description | Default |
| :--- | :--- | :--- |
| `log` | System log filename. Append `,new` to rotate on start. | `None` |
| `logmax`, `logsizemax` | Max rotated system log files (`10`) and size in KB (`4096`). | `10` / `4096` |
| `logdata` | Raw binary traffic dump filename. | `None` |
| `logdatamax`, `logdatasizemax` | Max rotated data log files (`10`) and size in KB (`8192`). | `10` / `8192` |
| `debug` | Enable verbose debug output. | `False` |
| `color` | Enable ANSI colors. | `False` |
| `mono` | Disable colors even if `color` / `--color` is set. | `False` |
| `count` | Show byte counters in status line. | `False` |
| `showtransfer`| Real-time monitor: `ascii` or `hex` + `in`/`out`/`all`. | `None` |
| `notui` | Disable windowed interface (simple stdout). | `False` |
| `batch` | Silent mode (no stdout). | `False` |
| `ask` | Query mode (connect, fetch info, exit). | `False` |

### `[COLORS]` Section
Customizes the TUI colors (e.g., `lip = YELLOW`, `err = RED`). See `soebridge.conf` for full list.

---

## 5. Command Line Arguments

CLI arguments override the config file.

| Argument | Description |
| :--- | :--- |
| `-H`, `--host` | Remote Server IPv4/IPv6 address or hostname. |
| `-p`, `--port` | Remote Server Port. |
| `--comport` | Local Physical Serial Port. |
| `--vport [PATH]` | **(Linux/POSIX)** Virtual serial port (PTY), optional symlink path (`auto` if omitted). |
| `--namedpipe` | **(Win)** Create a Local Named Pipe (e.g. `MyPipe`). |
| `--baud`, `--line`| Serial parameters (`50`–`4000000`, `8N1N`). |
| `--keepalive SEC` | Heartbeat interval in seconds (`0` = off, default `30`). |
| `--pwd` | Connection password. |
| `--secauto` | Enable automatic TLS 1.2+. |
| `--sec CERT,KEY` | Enable TLS 1.2+ with specific certs. |
| `--ask` | Query server info and exit. |
| `--log`, `--logdata`| File logging paths. |
| `--showtransfer` | Monitor traffic (e.g., `--showtransfer hex,all`). |
| `--color`, `--mono` | Enable colors or force monochrome. |
| `--count`, `--debug` | Byte counters and verbose debug logs. |
| `--notui`, `-b`, `--batch` | Plain stdout mode or silent batch mode. |
| `--cfgfile FILE` | Load specific configuration file. |
| `--version`, `-h`, `--help` | Show version or help. |

---

## 6. Interface (TUI) & Controls

The screen is divided into:
1.  **System Log (Top):** Connection events, errors, protocol status.
2.  **Data Monitor (Bottom):** Real-time ASCII or HEX view of data passing through the bridge.
3.  **Status Line:** Local/Remote IPs, Port settings, Byte counters.

### Keyboard Shortcuts
*   `TAB`: Switch active window (scroll focus).
*   `UP` / `DOWN`: Scroll history in the active window.
*   `CTRL+C`: Disconnect and Exit cleanly.

---

## 7. Protocol & Handshake

When connecting to a **SoE Server**, the Bridge performs a handshake:
1.  **Version Exchange:** Sends `__#BR_VER_...` and waits for `SRV_VER_...`.
2.  **Authentication:** If `--pwd` is set, sends `__#PWD_...`.
3.  **Parameter Sync:** Exchanges serial port settings (Baud/Line) so they can be displayed on both ends (`COM_PARAMS`).
4.  **KeepAlive:** Sends periodic `__#KEEPALIVE#__` packets (`--keepalive > 0`).

If connecting to a **Generic TCP Server** (non-SoE), the bridge passes raw bytes transparently as soon as the TCP connection opens.

---

## 8. Examples

### Example 1: Linux Virtual Port + Minicom
1.  **Server (Machine A with `/dev/ttyS0`):**
    ```bash
    python3 serial_server_0.0.8_LinWin.py -p 10001 --comport /dev/ttyS0 --secauto --pwd MySecret
    ```
2.  **Bridge (Machine B):**
    ```bash
    python3 serial_bridge_0.0.8_LinWin.py -H <IP_OF_A> -p 10001 --vport /tmp/ttySOE0 --secauto --pwd MySecret
    ```
3.  **Minicom (Machine B):**
    ```bash
    minicom -D /tmp/ttySOE0 -b 9600 -o
    ```

### Example 2: Virtual Machine Connection (Windows)
```bash
python serial_bridge_0.0.8_LinWin.py -H 192.168.1.50 -p 5000 --namedpipe DOSPipe --showtransfer hex,all
```
Map the VM's COM1 to Named Pipe `\\.\pipe\DOSPipe`.

### Example 3: Check Server Status
```bash
python serial_bridge_0.0.8_LinWin.py -H 192.168.1.50 -p 5000 --ask
```

## Screenshots

### 1. Virtual PTY Port & ASCII Monitor (`--vport /tmp/ttySOE0 --color --count --showtransfer ascii,all`)
Connects to an encrypted SoE Server, creates `/tmp/ttySOE0`, negotiates remote line parameters and keepalive, and displays live ASCII transfer frames.
![SoE Bridge Colored TUI](screenshots/bridge_tui_vport.png)

### 2. Hexadecimal Transfer Monitor (`--showtransfer hex,all --color --count`)
Logs every byte relayed between the local virtual/physical serial port and remote server in hexadecimal format.
![SoE Bridge Hex Monitor](screenshots/bridge_hex_monitor.png)

### 3. Monochrome TUI (`--mono --count`)
Forces inverse-video bars and monochrome text even when `color = True` is set in `soebridge.conf`.
![SoE Bridge Monochrome TUI](screenshots/bridge_mono_tui.png)

### 4. Server Query Mode (`--ask --notui`)
Inspects the remote SoE Server version and serial parameters (`--ask`) before starting a persistent bridge session.
![SoE Bridge Ask Mode](screenshots/bridge_ask_notui.png)
