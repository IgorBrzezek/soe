# Serial over Ethernet Client (SoE Client)

**Program:** `serial_client_0.0.8_LinWin.py`
**Version:** 0.0.8
**Platform:** Windows / Linux (Cross-platform)
**Author:** Igor Brzezek
**Release Date:** December 24, 2026

## 1. Description

**SoE Client** is a specialized TCP terminal client designed to interact with the **SoE Server**. Unlike generic tools (like Telnet or PuTTY), this client implements the custom SoE handshake protocol (`__#...#__`), allowing it to:
*   Identify itself to the server as a human interface (`CL`).
*   Exchange version information and keepalive settings.
*   Authenticate using a password (`--pwd`).
*   **View Remote Serial Parameters:** Automatically fetch and display the baud rate and line settings of the remote physical serial port connected to the server.

It functions as a remote console for the serial device attached to the server (supporting interactive TUI mode as well as non-interactive scripting via piped `stdin`), handling input (keyboard/stdin) and output (screen) with pass-through support for ANSI colors and special keys.

### Key Features (v0.0.8)
*   **Single-Loop `select()` Architecture:** Eliminates concurrent SSL socket writes and terminal deadlocks, guaranteeing clean terminal restoration and accurate exit codes (`0` success, `1` error).
*   **Stream-Safe Protocol & UTF-8 Pass-Through:** Re-assembles fragmented or combined `__#...#__` protocol commands while passing raw device bytes directly to stdout without splitting multi-byte characters.
*   **Scripting & Piped Input Mode:** Works when `stdin` is not a terminal (e.g., `printf "show ver\n" | client ...`), translating `LF` to `CR` and waiting `--wait` seconds for trailing device output.
*   **Configuration File Support (`--cfgfile`):** Typed `key = value` parser with validation and CLI overrides.
*   **TUI (Text User Interface):** Uses a protected scrolling region with top/bottom no-wrap status lines and throttled counter redraws.
*   **Cross-Platform:** Native support for Windows (`msvcrt`) and POSIX (`termios`/`tty`) keyboard handling, plus IPv4/IPv6 and DNS host resolution.
*   **Security:** TLS 1.2+ support (`--secauto`, `--sec`) using Python's built-in `ssl` module.

---

## 2. Requirements & Installation

The application requires **Python 3.6+** (tested on Python 3.9 and 3.13).

### Dependencies
No external dependencies are required — SoE Client uses only the Python standard library (including `ssl` for TLS/SSL).

---

## 3. Usage & Quick Start

### Basic Connection
Connect to a server at `192.168.1.10` on port `10001`:
```bash
python serial_client_0.0.8_LinWin.py -H 192.168.1.10 -p 10001
```

### Using Configuration File
Load all settings from `soeclient.conf`:
```bash
python serial_client_0.0.8_LinWin.py --cfgfile soeclient.conf
```
*Note: CLI arguments override config file settings.*

### Secure Connection with Password
Connect using TLS (accepting self-signed certs) and a password:
```bash
python serial_client_0.0.8_LinWin.py -H 192.168.1.10 -p 10001 --secauto --pwd MySecretPwd
```

### Scripted Command Mode
Send commands from a pipe and exit after receiving the response:
```bash
printf "show version\n" | python serial_client_0.0.8_LinWin.py -H 192.168.1.10 -p 10001 --notui --wait 3
```

### Query Mode
Check the status and serial parameters of a remote server without starting a session:
```bash
python serial_client_0.0.8_LinWin.py -H 192.168.1.10 -p 10001 --ask
```
*Output:*
```
Querying 192.168.1.10:10001...
Server Version : 0.0.8
Remote Serial  : /dev/ttyS0 9600 8N1N
```

---

## 4. Configuration

The client can be configured via Command Line Arguments or a Configuration File.

### Configuration File (`soeclient.conf`)
The file uses a simple `key = value` format. Lines starting with `#` or `;` are comments, and section headers like `[DEFAULT]` are ignored.

```ini
host = 192.168.53.99
port = 10001
secauto = true
pwd = zaq12wsx
color = true
count = true
```

### Connection Parameters
| Argument | Config Key | Description |
| :--- | :--- | :--- |
| `-H`, `--host` | `host` | **Required.** Remote Server IPv4/IPv6 address or hostname. |
| `-p`, `--port` | `port` | **Required.** Remote TCP port (`1`–`65535`). |
| `--cfgfile` | N/A | Path to configuration file to load. |
| `--keepalive` | `keepalive` | Interval for sending heartbeat packets (`0` = off, default: `60`s). |
| `--pwd` | `pwd` | Authentication password (if server requires it). |

### Security
| Argument | Config Key | Description |
| :--- | :--- | :--- |
| `--secauto` | `secauto` | Enable TLS 1.2+ (auto-negotiation/self-signed). |
| `--sec` | `sec` | Enable TLS 1.2+ with specific certs (format: `cert.pem,key.pem`). |

### Interface Options
| Argument | Config Key | Description |
| :--- | :--- | :--- |
| `--color` | `color` | Enable colors for the Status Line (TUI). |
| `--notui` | `notui` | Disable the TUI (status lines and screen clearing). |
| `--nohead` | `nohead` | Hide the Top Status Bar (Hostname/Version info). |
| `--echo` | `echo` | Enable local echo (print characters as you type them). |
| `--count` | `count` | Show TX/RX byte counters in the bottom status line. |

### Scripting & System Commands
| Argument | Config Key | Description |
| :--- | :--- | :--- |
| `--wait` | `wait` | Keep receiving `SEC` seconds after piped `stdin` ends (default: `2`). |
| `--ask` | `ask` | Query the server for version and serial port settings, then exit. |
| `--version` | N/A | Show client version and exit. |
| `-h`, `--help` | N/A | Show short usage or full help message. |

---

## 5. Interface (TUI) & Controls

When running in default mode (without `--notui` and attached to a TTY):

1.  **Top Bar (Optional):** Shows Client Version, Security Mode, and Local Hostname.
2.  **Central Area:** The scrolling terminal window displaying data received from the remote serial device.
3.  **Bottom Bar:**
    *   **SRV:** Remote Server Version.
    *   **L:** Local IP:Port.
    *   **R:** Remote IP:Port.
    *   **S:** Remote Serial Parameters (e.g., `/dev/ttyS0 9600 8N1N`).
    *   **IN/OUT:** (Optional with `--count`) Real-time byte counters.

### Keyboard Controls
*   **Standard Input:** All keystrokes are sent to the remote device.
*   **Special Keys:** Arrow keys, Home, End, PageUp/Down, Insert, Delete, and F1-F10 are translated on Windows into standard ANSI escape sequences before sending (POSIX sends terminal escape sequences directly).
*   **CTRL+C:** Disconnect and Exit cleanly.

---

## 6. Compatibility Notes

*   **RouterOS / Cisco / Linux Consoles:** Raw byte pass-through preserves ANSI escape sequences, colors, and command history navigation (Up/Down arrows).
*   **Windows vs Linux:**
    *   **Windows:** Uses `msvcrt` for console input and a dedicated reader thread when `stdin` is piped.
    *   **Linux:** Uses `termios`/`tty` raw mode and `select()` for both TTY and piped `stdin`.

---

## 7. Examples

### Example 1: Cisco Router Console
Access a Cisco router connected to a remote SoE Server, enabling counters to monitor traffic:
```bash
python serial_client_0.0.8_LinWin.py -H 10.0.0.5 -p 2000 --color --count
```

### Example 2: Minimalist Raw Connection
Connect to a device with local echo enabled, hiding the UI bars:
```bash
python serial_client_0.0.8_LinWin.py -H 10.0.0.5 -p 2000 --notui --echo
```

## 8. Screenshots

### 1. Interactive Cisco C1700 TUI (`--color --count --secauto`)
Colored header and bottom status bars showing `SEC(A)` TLS status, local/remote endpoints, server serial line parameters, and live `IN`/`OUT` counters.
![SoE Client Interactive TUI](screenshots/client_tui_cisco.png)

### 2. Monochrome TUI without Top Header (`--nohead --count`)
Maximizes the terminal viewport by hiding the top header while keeping the inverse-video bottom status bar.
![SoE Client Monochrome No-Header](screenshots/client_mono_nohead.png)

### 3. Server Parameter Query (`--ask`)
Queries the server's SoE version and attached serial line configuration without opening an interactive console.
![SoE Client Ask Mode](screenshots/client_ask.png)

### 4. Scripted / Piped Mode (`--notui --wait 2`)
Reads commands from standard input (`LF` -> `CR` translated automatically) and prints the router response directly to stdout.
![SoE Client Piped Mode](screenshots/client_batch_pipe.png)
