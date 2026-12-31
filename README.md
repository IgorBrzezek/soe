# Serial over Ethernet (SoE) - Complete Documentation

**Author:** Igor Brzezek  
**Latest Version:** 0.0.8  
**Last Updated:** December 24, 2026  
**Platform:** Windows / Linux (Cross-platform)

---

## Table of Contents

1. [Project Overview](#project-overview)
2. [System Architecture](#system-architecture)
3. [Component Breakdown](#component-breakdown)
4. [Quick Start Guide](#quick-start-guide)
5. [Installation](#installation)
6. [Security Features](#security-features)
7. [Configuration Files](#configuration-files)
8. [Troubleshooting](#troubleshooting)

---

## Project Overview

**Serial over Ethernet (SoE)** is a multi-threaded Python-based system designed to transparently bridge serial port communication over TCP/IP networks. It allows you to access serial devices (COM/TTY ports) from remote machines as if they were directly connected locally.

### What is Serial over Ethernet?

Serial over Ethernet encapsulates serial port data (typically used for connecting to legacy hardware like industrial controllers, network devices, and embedded systems) into standard TCP/IP packets, enabling:

- **Remote Access:** Connect to serial devices from anywhere on the network
- **Network Transparency:** Use standard networking infrastructure (IPv4, IPv6, LAN, WAN, VPN)
- **Bi-directional Communication:** Full-duplex data transfer
- **Security:** TLS 1.2+ encryption and password authentication
- **Queued Sequential Access:** Safely serves one active serial session at a time while additional clients queue cleanly on the TCP listen socket

### Why Use Serial over Ethernet?

Traditional serial ports are limited to short cable distances (typically ~50 meters for RS-232). Serial over Ethernet overcomes these limitations by:

✓ Extending serial device reach across entire networks  
✓ Eliminating expensive serial-to-fiber converters  
✓ Providing secure, encrypted communication  
✓ Enabling centralized device management  
✓ Supporting legacy hardware with modern networks  

---

## System Architecture

The SoE system consists of **four main components** that work together in different topologies:

1. **SoE Server**: Bridges physical serial port to network.
2. **SoE Bridge**: Connects network back to a local serial port/pipe.
3. **SoE Client**: Standalone terminal client.
4. **Serial Emulator**: Simulates a physical Cisco-like device for testing.

+ terminal apps like Putty, MobaXterm

### Architecture Diagram 1: System Overview

```
╔════════════════════════════════════════════════════════════════════════════╗
║                  SERIAL OVER ETHERNET (SoE) SYSTEM                         ║
╚════════════════════════════════════════════════════════════════════════════╝

┌─────────────────────────────────────────────────────────────────────┐
│ MACHINE A: Server Side (Physical Serial Device Present)             │
├─────────────────────────────────────────────────────────────────────┤
│                                                                     │
│  ┌──────────────────┐                                               │
│  │ Physical Serial  │                                               │
│  │ Device           │                                               │
│  │ (PLC, Router,    │                                               │
│  │  Sensor, etc.)   │                                               │
│  └────────┬─────────┘                                               │
│           │                                                         │
│           │ Serial Connection (RS-232/RS-485)                       │
│           ▼                                                         │
│  ┌──────────────────┐                                               │
│  │ Serial Port      │                                               │
│  │ COM1 / ttyS0     │                                               │
│  └────────┬─────────┘                                               │
│           │                                                         │
│           │ Serial Data (bidirectional)                             │
│           ▼                                                         │
│  ┌───────────────────────────────────────────┐                      │
│  │ SoE SERVER (0.0.8)                        │                      │
│  │                                           │                      │
│  │ Listens on TCP port (IPv4 / IPv6)         │                      │
│  │ Exposes IP:Port for clients               │                      │
│  │ Supports TLS 1.2+ encryption              │                      │
│  │ Password authentication                   │                      │
│  │ Supports Named Pipes (Windows)            │                      │
│  └────────────────┬──────────────────────────┘                      │
│                   │                                                 │
└───────────────────┼─────────────────────────────────────────────────┘
                    │
                    │ TCP/IP Connection (encrypted)
                    ▼
          ╔════════════════════════════════════╗
          ║   NETWORK (LAN/WAN/VPN)            ║
          ║   • SSL/TLS Encrypted              ║
          ║   • Password Protected             ║
          ║   • Custom Protocol Handshake      ║
          ╚═════════════╤══════════════════════╝
                        │
        ┌───────────────┼───────────────┐
        │               │               │
        ▼               ▼               ▼
┌────────────────┐ ┌────────────────┐ ┌────────────────┐
│ MACHINE B      │ │ MACHINE C      │ │ MACHINE D      │
├────────────────┤ ├────────────────┤ ├────────────────┤
│                │ │                │ │                │
│ ┌────────────┐ │ │ ┌────────────┐ │ │ ┌────────────┐ │
│ │ SoE CLIENT │ │ │ │ SoE CLIENT │ │ │ │ SoE BRIDGE │ │
│ │ (0.0.8)    │ │ │ │ (0.0.8)    │ │ │ │ (0.0.8)    │ │
│ │            │ │ │ │            │ │ │ │            │ │
│ │ Connects   │ │ │ │ Connects   │ │ │ │ Connects   │ │
│ │ to server  │ │ │ │ to server  │ │ │ │ to server  │ │
│ │ IP:Port    │ │ │ │ IP:Port    │ │ │ │ IP:Port    │ │
│ └─────┬──────┘ │ │ └─────┬──────┘ │ │ └─────┬──────┘ │
│       │        │ │       │        │ │       │        │
│ ┌─────▼──────┐ │ │ ┌─────▼──────┐ │ │ ┌─────▼──────┐ │
│ │ Built-in   │ │ │ │ Built-in   │ │ │ │ Creates    │ │
│ │ Terminal   │ │ │ │ Terminal   │ │ │ │ Virtual PTY│ │
│ │ Emulator   │ │ │ │ Emulator   │ │ │ │ /Pipe/COM  │ │
│ │            │ │ │ │            │ │ │ │            │ │
│ │ User types │ │ │ │ User types │ │ │ │            │ │
│ │ directly   │ │ │ │ directly   │ │ │ └─────┬──────┘ │
│ └────────────┘ │ │ └────────────┘ │ │       │        │
└────────────────┘ └────────────────┘ │ ┌─────▼──────┐ │
                                      │ │ External   │ │
                                      │ │ Terminal   │ │
                                      │ │ (Minicom/  │ │
                                      │ │ Putty)     │ │
                                      │ └────────────┘ │
                                      └────────────────┘

KEY:
  ──────────────────────────────────────────────────────────────────────────────
  • SoE SERVER: Connects to physical serial port, exposes TCP/IP port
  • SoE CLIENT: Connects to server, has built-in terminal (no external app)
  • SoE BRIDGE: Connects to server, creates virtual PTY/named pipe/COM for external terminal
```

---

## Component Breakdown

### 1. **SoE Server** (`serial_server_0.0.8_LinWin.py`)

#### Purpose
Acts as a **TCP server** that listens for incoming connections and bridges a local serial port to a remote client.

#### Key Features
- **Full Serial Line Control:** Applies baud rate (`50`–`4000000`), data bits, parity, stop bits, and flow control (`N`, `X`, `H`/`R`, `D`) directly to the port.
- **Advanced TUI:** Split-screen interface showing system logs and real-time traffic (`--showtransfer`).
- **Robust Stream Protocol:** Handshake protocol (`__#...#__`) extracted cleanly from the byte stream even when commands are fragmented or combined with serial data.
- **Flexible Configuration:** CLI arguments or INI-style config file (`--cfgfile`, `/etc/soe/soeserver.conf`, `./soeserver.conf`).
- **Cross-platform:** Works on Windows (`COM1`) and Linux (`/dev/ttyS0`).
- **Named Pipe Support:** (Windows) Can use Named Pipes (`--namedpipe`) instead of physical serial ports.
- **Security:** TLS 1.2+ support (`--secauto` with ephemeral temporary certs or `--sec`) and constant-time password protection (`--pwd`).

#### Example Usage
```bash
# Physical Serial Port
python serial_server_0.0.8_LinWin.py --port 10001 --comport COM1 --baud 9600 --line 8N1N

# Windows Named Pipe
python serial_server_0.0.8_LinWin.py --port 10001 --namedpipe MyPipe
```

#### Screenshots
1. **Colored TUI & ASCII Data Monitor (`--color --count --showtransfer ascii,all --secauto`):** Top header, system log, live Cisco C1700 ASCII stream, and bottom status bar with byte counters.  
   ![SoE Server Colored TUI](screenshots/server_tui_cisco.png)
2. **Hexadecimal Data Transfer Monitor (`--showtransfer hex,all --color --count`):** Real-time byte-by-byte hex inspection of transmitted serial data.  
   ![SoE Server Hex Monitor](screenshots/server_hex_monitor.png)
3. **Monochrome TUI (`--mono --count`):** High-contrast inverse-video status bars for monochrome or legacy terminals.  
   ![SoE Server Monochrome TUI](screenshots/server_mono_tui.png)
4. **Line Output Mode (`--notui --color --count`):** Plain scrolling console logs with session duration and IN/OUT transfer summary.  
   ![SoE Server Line Output](screenshots/server_notui_cli.png)

---

### 2. **SoE Client** (`serial_client_0.0.8_LinWin.py`)

#### Purpose
Acts as a **terminal emulator** (and scriptable pipe client) that connects to an SoE Server and provides an interactive or automated serial console.

#### Key Features
- **Single-Loop Select Architecture:** Non-blocking network/terminal I/O with clean terminal restoration and accurate exit codes (`0` success, `1` error).
- **User-Friendly Interface:** TUI with protected scrolling region and status lines showing connection stats and counters.
- **Scripting Mode:** Works with non-TTY / piped `stdin` (automatic `LF` -> `CR` translation and configurable `--wait` receive window).
- **Terminal Emulation:** Full byte pass-through for ANSI escape sequences, colors, and extended keys.
- **SSL/TLS:** Secure TLS 1.2+ connections (`--secauto`, `--sec`) without external dependencies.
- **Configuration:** CLI arguments or typed config file (`soeclient.conf`).

#### Example Usage
```bash
# Interactive TUI session
python serial_client_0.0.8_LinWin.py -H 192.168.1.10 -p 10001 --secauto

# Scripted command execution
printf "show version\n" | python serial_client_0.0.8_LinWin.py -H 192.168.1.10 -p 10001 --notui --wait 3
```

#### Screenshots
1. **Interactive Cisco C1700 Session (`--color --count --secauto`):** Colored top/bottom bars, TLS encryption indicator `SEC(A)`, and live router console output.  
   ![SoE Client Interactive TUI](screenshots/client_tui_cisco.png)
2. **Monochrome TUI without Header (`--nohead --count`):** Full terminal viewport with a bottom inverse-video status bar showing `show ip interface brief` output.  
   ![SoE Client Monochrome No-Header](screenshots/client_mono_nohead.png)
3. **Server Query Mode (`--ask`):** Queries server version and remote serial port parameters without starting an interactive session.  
   ![SoE Client Ask Mode](screenshots/client_ask.png)
4. **Scripted / Piped Mode (`--notui --wait 2`):** Sends commands from standard input and prints router output cleanly to stdout for automation.  
   ![SoE Client Piped Mode](screenshots/client_batch_pipe.png)

---

### 3. **SoE Bridge** (`serial_bridge_0.0.8_LinWin.py`)

#### Purpose
Acts as a **TCP client** that connects to a remote SoE Server and bridges the connection to a **local** physical serial port, Linux virtual serial port (`--vport` PTY), or Windows named pipe.

#### Key Features
- **Flexible Local Interface:** Physical serial ports (`--comport`), Linux virtual PTY ports (`--vport`), or Windows named pipes (`--namedpipe`).
- **Virtual Port Support:** Connect `minicom`, `picocom`, `screen`, or VMs directly to a remote serial device.
- **Advanced Logging:** Thread-safe raw binary traffic logging (`--logdata`) and system logs (`--log`).
- **Custom Handshake:** Stream-safe protocol negotiation with SoE Server and TLS 1.2+ support.
- **Configuration:** CLI arguments or INI config file (`--cfgfile`, `/etc/soe/soebridge.conf`, `./soebridge.conf`).

#### Example Usage
```bash
# Linux virtual serial port for minicom
python3 serial_bridge_0.0.8_LinWin.py -H 192.168.1.10 -p 10001 --vport /tmp/ttySOE0 --secauto --pwd MySecret

# Bridge to Windows named pipe (e.g., for PuTTY on \\.\pipe\COM2 or VMs)
python serial_bridge_0.0.8_LinWin.py -H 192.168.1.10 -p 10001 --namedpipe COM2 --secauto --pwd MySecret
```
See [README_Windows.md](README_Windows.md) for the step-by-step Windows PuTTY & Named Pipe guide.

#### Screenshots
1. **Virtual PTY & ASCII Monitor (`--vport /tmp/ttySOE0 --color --count --showtransfer ascii,all`):** Shows handshake negotiation, PTY link, live Cisco C1700 data flow, and byte counters.  
   ![SoE Bridge Colored TUI](screenshots/bridge_tui_vport.png)
2. **Hexadecimal Transfer Monitor (`--showtransfer hex,all --color --count`):** Displays raw hexadecimal bytes flowing between the local PTY and remote server.  
   ![SoE Bridge Hex Monitor](screenshots/bridge_hex_monitor.png)
3. **Monochrome TUI (`--mono --count`):** High-contrast inverse-video headers and transfer window without ANSI colors.  
   ![SoE Bridge Monochrome TUI](screenshots/bridge_mono_tui.png)
4. **Server Query Mode (`--ask --notui`):** Inspects remote server version and serial line configuration before bridging.  
   ![SoE Bridge Ask Mode](screenshots/bridge_ask_notui.png)

---

### 4. **Serial Emulator** (`serial_emu.py`) (v0.0.8)

#### Purpose
Simulates a Cisco-like physical device (router/switch) on a physical serial port, Linux/POSIX virtual PTY (`--vport`), or Windows named pipe. Useful for testing without real hardware.

#### Key Features
- **Cisco-like CLI:** Supports `enable`, `configure terminal`, `show running-config`, `Ctrl-Z`, Tab completion, and Up/Down command history.
- **System Integration:** Maps simulated commands to real OS commands (e.g., `show interfaces` -> `ipconfig`/`ip addr show`).
- **Triple Connectivity:** Acts as a simulated device on physical serial ports (`--comport`), Linux/POSIX virtual PTY ports (`--vport [PATH]`), or Windows Named Pipes (`--namedpipe`).
- **Configuration:** `serial_emu.conf` and `emu_commands.txt`.

#### Example Usage
```bash
# Simulate a device on a Linux/POSIX virtual serial port (PTY)
python3 serial_emu.py --vport /tmp/ttyEMU0 --tui

# Simulate a device on a Windows Named Pipe
python serial_emu.py --namedpipe device-sim --tui
```

#### Screenshots
1. **Colored TUI Status Bar (`--vport /tmp/ttyEMU0 --tui --count`):** Bottom status bar displaying port, serial format, simulated hostname, `CONNECTED` state, and `IN`/`OUT` counters.  
   ![Serial Emulator Colored TUI](screenshots/emu_tui_connected.png)
2. **Interactive Cisco-like CLI Session:** Demonstrates `show version`, `enable`, `configure terminal`, `hostname`, `Ctrl-Z`, and `show system-uptime` mapped via `emu_commands.txt`.  
   ![Serial Emulator Interactive CLI](screenshots/emu_console_ios.png)
3. **Monochrome TUI (`--mono --count`):** High-contrast inverse-video bottom status bar for monochrome terminals.  
   ![Serial Emulator Monochrome TUI](screenshots/emu_mono_tui.png)
4. **Console & Debug Output (`--notui --debug`):** Displays parsed runtime configuration, virtual PTY setup, and raw received byte diagnostics.  
   ![Serial Emulator Debug Output](screenshots/emu_notui_debug.png)

---

## Installation

### Prerequisites
- **Python 3.6 or later** (tested on Python 3.9 and 3.13)
- **pip** package manager

### Dependencies

#### Windows (Full Support)
```bash
pip install pyserial cryptography pywin32
```

#### Linux
```bash
pip install pyserial cryptography
```
*(Note: `cryptography` is only required on the Server when using `--secauto`. The Client uses only the Python standard library.)*

---

## Quick Start Guide

### Scenario: Connect to a Remote Serial Device

1.  **Server Side (Computer A with Device on COM1):**
    ```bash
    python serial_server_0.0.8_LinWin.py --port 10001 --comport COM1 --secauto --pwd MySecret
    ```

2.  **Client Side (Computer B):**
    ```bash
    python serial_client_0.0.8_LinWin.py -H <IP_OF_A> -p 10001 --secauto --pwd MySecret
    ```

---

## Security Features

### 1. SSL/TLS Encryption
Use `--secauto` to automatically generate self-signed certificates or `--sec cert.pem,key.pem` for custom certificates.

### 2. Password Authentication
Use `--pwd <password>` on both Server and Client/Bridge to enforce constant-time password authentication.

---

## Configuration Files

See `README_Config.md` for detailed configuration file syntax.

- **Server:** `soeserver.conf`
- **Client:** `soeclient.conf`
- **Bridge:** `soebridge.conf`
- **Emulator:** `serial_emu.conf`

---

## Troubleshooting

1.  **Named Pipe Error:** Ensure `pywin32` is installed (`pip install pywin32`).
2.  **Permission Denied:** Run as Administrator (Windows) or use `sudo`/dialout group (Linux).
3.  **Port in Use:** Check if another application (or instance) is using the COM port or TCP port.

---

**For more information, visit:** https://github.com/igorbrzezek
