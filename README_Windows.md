# Windows Guide: Running SoE Bridge and Connecting PuTTY via Named Pipe

**Version:** 0.0.8  
**Applies to:** `serial_bridge_0.0.8_LinWin.py` & `serial_server_0.0.8_LinWin.py`  
**Last Updated:** 31.12.2026

---

## Overview

This guide explains how to run **Serial over Ethernet Bridge** (`serial_bridge_0.0.8_LinWin.py`) on **Windows** and connect a local **PuTTY** terminal session to a remote serial device (such as a Cisco C1700 router attached to `/dev/ttyS0` on a Linux host) using a **Windows Named Pipe** (`\\.\pipe\COM2`) — without physical COM ports or third-party virtual serial drivers.

---

## Why Physical COM Ports Are Rare Today — and Why Named Pipes Replace Them

### The Disappearance of Hardware COM Ports
Legacy 9-pin RS-232 (`DE-9`) serial ports (`COM1`, `COM2`, etc.) have been removed from almost all modern laptops, mini-PCs, and standard desktop motherboards in favor of USB, Thunderbolt, and Ethernet/Wi-Fi.

Common ways people deal with missing COM ports on Windows include:
1. **USB-to-RS-232 adapters** (FTDI, Silicon Labs CP210x, Prolific PL2303): useful only when the target device sits directly beside your PC with a physical console cable.
2. **Kernel-mode virtual COM port drivers** (such as `com0com` or Virtual Serial Port Driver): emulate `COMx` pairs in the Windows kernel, but require administrator installation, signed drivers (often restricted on corporate Windows 10/11 systems with Secure Boot), and extra maintenance.

### Windows Named Pipes as a Zero-Driver Replacement
**Windows Named Pipes** (`\\.\pipe\<name>`) are a built-in Inter-Process Communication (IPC) mechanism in Windows:
- **No kernel driver required:** Works completely in user space out of the box on Windows.
- **Native PuTTY & Hypervisor support:** PuTTY can open a named pipe path directly in **Serial** mode as if it were a COM port (the same mechanism used by Hyper-V, VMware, VirtualBox, and QEMU serial consoles).
- **Network-transparent with SoE Bridge:** `serial_bridge_0.0.8_LinWin.py --namedpipe COM2` exposes the remote hardware serial port encrypted over TCP/IP as the local Windows named pipe `\\.\pipe\COM2`.
- **Framing handled by the server:** Because a named pipe carries a raw byte stream rather than UART electrical signals, physical serial settings (baud rate, data bits, parity, stop bits, flow control) are enforced at the **SoE Server** attached to the real serial port, while PuTTY simply reads and writes bytes through `\\.\pipe\COM2`.

---

## Architecture

```mermaid
flowchart LR
    DEV["Cisco C1700 Console<br/>RS-232 (9600 8N1N)"] <-->|" /dev/ttyS0 "| SRV["SoE Server (Linux)<br/>serial_server_0.0.8_LinWin.py"]
    SRV <-->|"Encrypted TCP/IP<br/>(TLS 1.2+ / --secauto)"| BR["SoE Bridge (Windows)<br/>serial_bridge_0.0.8_LinWin.py --namedpipe COM2"]
    BR <-->|"Windows Named Pipe<br/>\\\\.\\pipe\\COM2"| PUTTY["PuTTY (Windows)<br/>Connection type: Serial"]
```

---

## Prerequisites on Windows

1. **Python 3.6 or newer** (tested on Python 3.9 and 3.13)
2. **`pywin32`** package (required for `--namedpipe` on Windows):
   ```powershell
   pip install pywin32
   ```
   *(Optional: `pip install pyserial` if you ever bridge to a physical `COMx` port on Windows.)*
3. **PuTTY** for Windows (`putty.exe`), available from [chiark.greenend.org.uk](https://www.chiark.greenend.org.uk/~sgtatham/putty/).

---

## Step 1: Start SoE Server on the Remote Machine

On the host physically wired to the target serial device (for example, a Linux machine with a Cisco C1700 connected to `/dev/ttyS0` at `9600 8N1N`):

```bash
sudo python3 serial_server_0.0.8_LinWin.py \
  --comport /dev/ttyS0 \
  --baud 9600 \
  --line 8N1N \
  --port 10001 \
  --secauto \
  --pwd MySecret \
  --count
```

> **Note:** On Linux, accessing `/dev/ttyS0` requires either `sudo` or membership in the `dialout` group (`sudo usermod -aG dialout $USER`).

---

## Step 2: Start SoE Bridge on Windows (`--namedpipe COM2`)

Open **Command Prompt** (`cmd.exe`) or **PowerShell** on Windows in the repository directory and run:

```powershell
python serial_bridge_0.0.8_LinWin.py -H <SERVER_IP> -p 10001 --namedpipe COM2 --secauto --pwd MySecret --ask --count
```

Key flags used here:
- `-H <SERVER_IP>` / `-p 10001`: IPv4/IPv6 address or hostname and TCP port of the SoE Server.
- `--namedpipe COM2`: Creates the Windows Named Pipe `\\.\pipe\COM2` (passing `--namedpipe \\.\pipe\COM2` also works cleanly). Mutually exclusive with `--comport`.
- `--secauto`: Enables TLS 1.2+ transport encryption (matching `--secauto` on the server).
- `--pwd MySecret`: Authenticates against the server password.
- `--ask`: Queries and logs the remote server serial line parameters (`/dev/ttyS0 9600 8N1N`) and keepalive interval on connect.
- `--count`: Displays live `IN` / `OUT` byte counters in the TUI status bar.

When ready, the bridge connects to the server and creates the local pipe:
```text
Bridge is starting...
Connected to <SERVER_IP>:10001.
SRV-->BR: Remote Params: /dev/ttyS0 9600 8N1N
Server version identified: 0.0.8
SRV-->BR: KeepAlive 90s - OK
Creating named pipe \\.\pipe\COM2...
Named pipe \\.\pipe\COM2 created. Waiting for connection...
```

### Optional: Saving Settings in `soebridge.conf`
Instead of typing all options every time, you can configure `soebridge.conf` on Windows:

```ini
[DEFAULT]
host = 192.168.1.10
port = 10001
namedpipe = COM2
secauto = True
pwd = MySecret
ask = True
count = True
```

Then simply start the bridge with:
```powershell
python serial_bridge_0.0.8_LinWin.py
```

---

## Step 3: Connect PuTTY to `\\.\pipe\COM2`

> **Important:** Start `serial_bridge_0.0.8_LinWin.py` **before** clicking **Open** in PuTTY so that `\\.\pipe\COM2` already exists and is listening.

1. Launch **PuTTY** (`putty.exe`).
2. In the **Session** category (selected by default on the left):
   - Under **Connection type**, select **Serial**.
   - In **Serial line**, enter:
     ```text
     \\.\pipe\COM2
     ```
   - In **Speed**, enter `9600` (match the baud rate configured on the SoE Server).

![PuTTY Configuration - Session set to Serial on \\.\pipe\COM2](pytty.png)

3. *(Optional)* In the left **Category** tree, click **Connection -> Serial** to verify the line parameters match standard defaults:
   - **Serial line to connect to:** `\\.\pipe\COM2`
   - **Speed (baud):** `9600`
   - **Data bits:** `8`
   - **Stop bits:** `1`
   - **Parity:** `None`
   - **Flow control:** `None`
4. *(Optional)* Return to **Session**, enter a name under **Saved Sessions** (for example, `SoE-COM2`), and click **Save** for one-click reuse later.
5. Click **Open**.

In the bridge window, you will see:
```text
Client connected to \\.\pipe\COM2
```

In the PuTTY terminal window, press **`Enter`** once to display the remote device prompt. Connected to a Cisco C1700 on `/dev/ttyS0`, your terminal session looks like:

```text
Router>show version | include Cisco|C1700|uptime
Cisco IOS Software, C1700 Software (C1700-IPBASE-M), Version 12.4(1c), RELEASE SOFTWARE (fc1)
Copyright (c) 1986-2005 by Cisco Systems, Inc.
Router uptime is 23 hours, 47 minutes
Cisco 1721 (MPC860P) processor (revision 0x500) with 84432K/13872K bytes of memory.
Router>
```

---

## Disconnecting and Reconnecting

- When you close the PuTTY window, `serial_bridge_0.0.8_LinWin.py` detects the broken pipe, logs `Client disconnected.`, resets the pipe handle (`DisconnectNamedPipe`), and immediately waits for a new client connection.
- You do **not** need to restart `serial_bridge_0.0.8_LinWin.py` or `serial_server_0.0.8_LinWin.py` between PuTTY sessions.
- Because `serial_bridge` creates the pipe with `maxInstances = 1`, only **one** PuTTY session can attach to `\\.\pipe\COM2` at a time.

---

## Troubleshooting

| Symptom | Cause | Solution |
| :--- | :--- | :--- |
| **`Unable to open connection to \\.\pipe\COM2` / `The system cannot find the file specified`** | `serial_bridge_0.0.8_LinWin.py` is not running yet, or exited on error. | Start `serial_bridge` first and wait until it prints `Named pipe \\.\pipe\COM2 created. Waiting for connection...` before clicking **Open** in PuTTY. |
| **`Access is denied` in PuTTY** | Privilege mismatch between `serial_bridge` and PuTTY (for example, bridge started as Administrator and PuTTY as standard user). | Run both `serial_bridge` and PuTTY under the same user / elevation level. |
| **`--namedpipe requires pywin32`** | `pywin32` is not installed in the active Python environment. | Run `pip install pywin32` in the same Python environment used to launch `serial_bridge`. |
| **Another PuTTY window cannot connect** | Named pipe permits one connected client at a time (`maxInstances = 1`). | Close the existing PuTTY session before opening a new one. |
| **Garbled characters on screen** | Baud rate or framing mismatch on the **SoE Server** port (not in PuTTY). | Check `--baud` and `--line` on `serial_server_0.0.8_LinWin.py` (for Cisco consoles, standard settings are `--baud 9600 --line 8N1N`). |
| **`--comport, --vport, and --namedpipe are mutually exclusive`** | More than one interface option was supplied on CLI, or `soebridge.conf` conflicts with CLI. | Use only `--namedpipe COM2` on Windows when connecting via PuTTY. |

---

## Related Documentation

- [README.md](README.md) — Main project overview and quick start
- [README_SoEBridge.md](README_SoEBridge.md) — Complete SoE Bridge reference
- [README_SoEServer.md](README_SoEServer.md) — Complete SoE Server reference
- [README_Config.md](README_Config.md) — Configuration file syntax
- [SoE_SSL.md](SoE_SSL.md) — TLS/SSL certificates and encryption setup
