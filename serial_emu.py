#!/usr/bin/env python3
# ==============================================================================
# Serial Device Emulator - Cisco-like Console Emulator
# Version: 0.0.8 [REVIEW - STREAM INPUT/ARROW KEYS, --vport PTY, CONFIG & TUI FIXES]
# Date: 31.12.2026
# Author: Igor Brzezek
# ==============================================================================
#
# Simulates a Cisco IOS-like serial console over physical serial ports,
# Linux/POSIX virtual serial ports (--vport / COMx), or Windows Named Pipes.
# Supports 50+ host-mapped commands via emu_commands.txt, interactive TUI
# status bar, tab completion, command history, and configuration files.
#
# ==============================================================================

import sys
import os
import threading
import time
import argparse
import select
import datetime
import signal
import subprocess
import re
import configparser
import csv
import ctypes
import shutil
import atexit
from enum import Enum

if sys.platform == "win32":
    import msvcrt
    try:
        import win32pipe
        import win32file
        import win32event
        import win32api
        import winerror
        import pywintypes

        for _attr, _code in (
            ('ERROR_PIPE_CONNECTED', 535),
            ('ERROR_NO_DATA', 232),
            ('ERROR_MORE_DATA', 234),
            ('ERROR_PIPE_BUSY', 231),
            ('ERROR_PIPE_LISTENING', 536),
            ('ERROR_CALL_NOT_IMPLEMENTED', 120),
            ('ERROR_PIPE_NOT_CONNECTED', 233),
            ('ERROR_BROKEN_PIPE', 109),
        ):
            if not hasattr(winerror, _attr):
                setattr(winerror, _attr, _code)

        WIN32_AVAILABLE = True
    except ImportError:
        WIN32_AVAILABLE = False
else:
    import pty
    import tty
    import termios
    import fcntl

try:
    import serial
except ImportError:
    if "--batch" not in sys.argv and "-b" not in sys.argv:
        print("\n[ERROR] Missing 'pyserial' library. Run: pip install pyserial")
    else:
        sys.stderr.write("[ERROR] Missing 'pyserial' library.\n")
    sys.exit(1)

# --- Author ---
__APP_NAME__    = "Serial Device Emulator"
__CODE_AUTHOR__  = "Igor Brzezek"
__CODE_VERSION__ = "0.0.8"
__CODE_DATE__    = "31.12.2026"

# ==============================================================================
# TUI CLASS - Text User Interface for Status Line
# ==============================================================================

_ANSI_ESCAPE_RE = re.compile(r'\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])')

class TUI:
    def __init__(self, args):
        if sys.platform == "win32":
            self._enable_ansi_windows()
        self.enabled = bool(args.tui and not args.batch and not args.notui)
        self.mono = args.mono
        self.count_chars = args.count
        if args.namedpipe:
            self.port_name = f"PIPE:{args.namedpipe}"
        elif args.vport:
            self.port_name = args.vport if args.vport != "auto" else "PTY:auto"
        else:
            self.port_name = args.comport or ("COM1" if sys.platform == "win32" else "/dev/ttyS0")
        self.baud = args.baud
        self.line_format = args.line
        self.hostname = args.hostname
        self.serial_in_count = 0
        self.serial_out_count = 0
        self.running = False
        self.is_connected = False
        self.peer_type = ""
        self._lock = threading.RLock()
        self._last_draw = 0.0
        self._started = False

        self.rows = 0
        self.cols = 0

        self.COLORS = {
            'reset': '\033[0m',
            'red': '\033[91m',
            'green': '\033[92m',
            'yellow': '\033[93m',
            'blue': '\033[94m',
            'magenta': '\033[95m',
            'cyan': '\033[96m',
            'white': '\033[97m',
        }

    def _enable_ansi_windows(self):
        try:
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.GetStdHandle(-11)
            mode = ctypes.c_ulong()
            kernel32.GetConsoleMode(handle, ctypes.byref(mode))
            mode.value |= 0x0004
            kernel32.SetConsoleMode(handle, mode)
        except Exception:
            pass

    def _term_size(self):
        cols, rows = shutil.get_terminal_size(fallback=(80, 24))
        return (cols if cols > 0 else 80), (rows if rows > 0 else 24)

    def _c(self, text, color='white'):
        if self.mono:
            return text
        return f"{self.COLORS[color]}{text}{self.COLORS['reset']}"

    def set_port_name(self, name):
        with self._lock:
            self.port_name = name
            if self.enabled and self._started:
                self._draw_status(force=True)

    def set_connected(self, state, peer_type=""):
        """Set connection state (True/False) and optional peer tag (e.g. 'SRV', 'CL')."""
        with self._lock:
            if self.is_connected != state or (state and self.peer_type != peer_type):
                self.is_connected = state
                self.peer_type = peer_type if state else ""
                if self.enabled and self._started:
                    self._draw_status(force=True)

    def _get_status_line(self):
        count_text = f" | IN:{self.serial_in_count} OUT:{self.serial_out_count}" if self.count_chars else ""
        conn_color = 'green' if self.is_connected else 'red'
        if self.is_connected:
            conn_text = f"CONNECTED {self.peer_type}".strip()
        else:
            conn_text = "DISCONNECTED"

        return (f"{self._c('SerialEmulator v' + __CODE_VERSION__, 'cyan')} | "
                f"Port: {self._c(self.port_name, 'white')} | "
                f"Baud: {self._c(str(self.baud), 'white')} | "
                f"Line: {self._c(self.line_format, 'white')} | "
                f"{self._c(self.hostname, 'white')} | "
                f"{self._c(conn_text, conn_color)}"
                f"{count_text}")

    def check_resize(self, force=False):
        if not self.enabled or not self._started:
            return
        try:
            cols, rows = self._term_size()
            with self._lock:
                if force or cols != self.cols or rows != self.rows:
                    self.rows = rows
                    self.cols = cols
                    bot_margin = max(1, self.rows - 1)
                    sys.stdout.write(f'\033[0m\033[r\033[2J\033[H\033[1;{bot_margin}r')
                    sys.stdout.flush()
                    self._draw_status(force=True)
        except Exception:
            pass

    def _draw_status(self, force=False):
        if not self.enabled or self.rows <= 0:
            return
        now = time.time()
        if not force and now - self._last_draw < 0.05:
            return
        self._last_draw = now

        line = self._get_status_line()
        text_len = len(_ANSI_ESCAPE_RE.sub('', line))
        padding = max(0, self.cols - text_len)

        if not self.mono:
            styled_line = line.replace('\033[0m', '\033[0;44m')
            final_line = f"\033[44m{styled_line}{' ' * padding}\033[0m"
        else:
            final_line = f"\033[7m{line}{' ' * padding}\033[0m"

        sys.stdout.write(f'\0337\033[?7l\033[{self.rows};1H{final_line}\033[?7h\0338')
        sys.stdout.flush()

    def add_in(self, count):
        with self._lock:
            self.serial_in_count += count
            if self.enabled and self._started and self.count_chars:
                self._draw_status()

    def add_out(self, count):
        with self._lock:
            self.serial_out_count += count
            if self.enabled and self._started and self.count_chars:
                self._draw_status()

    def print_log(self, msg):
        """Print an informational/debug message safely without breaking the TUI status bar."""
        with self._lock:
            sys.stdout.write(msg + "\n")
            sys.stdout.flush()

    def start(self):
        with self._lock:
            if self._started:
                return
            self.running = True
            self._started = True
            if self.enabled:
                cols, rows = self._term_size()
                self.rows = rows
                self.cols = cols
                bot_margin = max(1, self.rows - 1)
                sys.stdout.write(f'\033[2J\033[H\033[1;{bot_margin}r')
                sys.stdout.write(f"\n{self._c('Serial Device Emulator v' + __CODE_VERSION__, 'cyan')} starting...\n")
                sys.stdout.flush()
                self._draw_status(force=True)

    def stop(self):
        with self._lock:
            if not self._started:
                return
            self.running = False
            self._started = False
            if self.enabled:
                sys.stdout.write(f'\033[r\033[{max(1, self.rows)};1H\n')
                sys.stdout.flush()

# ==============================================================================
# ENUMS & DEFAULT CONFIGURATION
# ==============================================================================

class ExecMode(Enum):
    USER_EXEC = 1
    PRIVILEGED_EXEC = 2
    CONFIG_MODE = 3

DEFAULT_CONFIG = {
    'comport': None,
    'namedpipe': None,
    'vport': None,
    'baud': 9600,
    'line': "8N1N",
    'device_name': 'DEVICE-SIM',
    'device_model': 'IOS XE',
    'device_version': '16.12.01',
    'hostname': 'device-sim',
    'enable_password': 'cisco',
    'login_banner': True,
    'login_message': 'Welcome to Serial Device Emulator',
    'enable_history': True,
    'cmdfile': None,
    'cfgfile': None,
    'tui': True,
    'mono': False,
    'count': False,
    'notui': False,
    'batch': False,
    'debug': False,
    'h': False,
    'help': False,
    'version': False,
}

# ==============================================================================
# BUILT-IN PLATFORM COMMANDS (WINDOWS & LINUX)
# ==============================================================================

WINDOWS_COMMANDS = {
    'show system': 'systeminfo',
    'show uptime': 'systeminfo | findstr "System Boot Time"',
    'show memory': 'wmic OS get TotalVisibleMemorySize,FreePhysicalMemory /format:list',
    'show processor': 'wmic cpu get Name,NumberOfCores,NumberOfLogicalProcessors /format:list',
    'show disk': 'wmic logicaldisk get Name,Size,FreeSpace /format:list',
    'show drives': 'wmic logicaldisk get Name,VolumeName,Size /format:list',
    'show interfaces': 'ipconfig',
    'show ip': 'ipconfig',
    'show interfaces detail': 'ipconfig /all',
    'show arp': 'arp -a',
    'show routes': 'route print',
    'show routing-table': 'route print',
    'show tcp': 'netstat -an | findstr TCP',
    'show udp': 'netstat -an | findstr UDP',
    'show connections': 'netstat -ano',
    'show tcp-statistics': 'netstat -s -p tcp',
    'show ip-statistics': 'netstat -s',
    'show processes': 'tasklist',
    'show processes detail': 'tasklist /v',
    'show running-services': 'tasklist /svc',
    'show services': 'sc query',
    'show services detail': 'sc query state=all',
    'show users': 'query user',
    'show accounts': 'net user',
    'show groups': 'net localgroup',
    'show logged-in': 'query user',
    'show whoami': 'whoami /all',
    'show hardware': 'wmic baseboard get Product,Manufacturer,SerialNumber',
    'show bios': 'wmic bios get Version,Manufacturer,ReleaseDate',
    'show network-adapters': 'wmic nic get Name,MACAddress,Speed',
    'show time': 'time /t',
    'show date': 'date /t',
    'show ntp': 'w32tm /query /status',
    'show time-servers': 'w32tm /query /peers',
    'show filesystem': 'fsutil fsinfo drives',
    'show volumes': 'vol',
    'show partition-info': 'wmic partition get Name,Size,BlockSize',
    'dir /': 'dir \\',
    'show environment': 'set',
}

LINUX_COMMANDS = {
    'show system': 'uname -a',
    'show uptime': 'uptime',
    'show memory': 'free -h',
    'show processor': 'lscpu',
    'show disk': 'df -h',
    'show disks detail': 'lsblk',
    'show drives': 'lsblk -d -o NAME,SIZE,MODEL',
    'show loadavg': 'cat /proc/loadavg',
    'show interfaces': 'ip addr show',
    'show ip': 'ip -br addr show',
    'show interfaces detail': 'ip -d link show',
    'show arp': 'ip neigh show',
    'show routes': 'ip route show',
    'show routing-table': 'ip route show',
    'show tcp': 'ss -tan',
    'show udp': 'ss -uan',
    'show connections': 'ss -ano',
    'show dns': 'cat /etc/resolv.conf',
    'show tcp-statistics': 'ss -s',
    'show ip-statistics': 'netstat -s',
    'show processes': 'ps aux',
    'show processes detail': 'ps auxww',
    'show processes memory': 'ps aux --sort=-%mem | head -20',
    'show running-services': 'systemctl list-units --type=service --state=running',
    'show services': 'service --status-all',
    'show services detail': 'systemctl status --no-pager',
    'show users': 'who',
    'show accounts': 'cut -d: -f1 /etc/passwd',
    'show groups': 'cut -d: -f1 /etc/group',
    'show logged-in': 'w',
    'show whoami': 'whoami && id',
    'show hardware': 'cat /sys/class/dmi/id/product_name 2>/dev/null || uname -m',
    'show bios': 'cat /sys/class/dmi/id/bios_version 2>/dev/null || echo unavailable',
    'show pci': 'lspci',
    'show usb': 'lsusb',
    'show time': 'date',
    'show date': 'date +%Y-%m-%d',
    'show ntp': 'timedatectl show',
    'show filesystem': 'mount | grep -E "^/dev"',
    'show volumes': 'lsblk -o NAME,SIZE,TYPE',
    'show partition-info': 'lsblk -o NAME,FSTYPE,SIZE,MOUNTPOINT',
    'dir /': 'ls -la /',
    'show environment': 'env',
    'show cpu-usage': 'top -b -n 1 | head -15',
    'show netstat': 'ip -s link',
}

# ==============================================================================
# CISCO-LIKE DEVICE EMULATOR
# ==============================================================================

class CiscoLikeDevice:
    def __init__(self, args):
        self.args = args
        self.keep_running = True
        self.resize_requested = False
        self.hostname = args.hostname
        self.mode = ExecMode.USER_EXEC
        self.command_history = [] if args.enable_history else None
        self.history_index = -1
        self.ser_obj = None
        self.pipe_connected = False
        self.custom_commands = {}
        self.worker_thread = None
        self.shutdown_event = threading.Event()
        self.password_input_mode = False
        self.disconnect_requested = False
        self.line_buffer = ""
        self.escape_buffer = b""
        self._last_was_cr = False
        self.start_time = time.time()
        self.in_bytes = 0
        self.out_bytes = 0

        # PTY support (--vport or Linux COMx compatibility)
        self._pty_master_fd = None
        self._pty_slave_fd = None
        self._pty_slave_name = None
        self._pty_symlink_path = None
        self._pty_connected = False

        self.tui = TUI(args) if (args.tui and not args.batch and not args.notui) else None
        self.platform_commands = WINDOWS_COMMANDS if sys.platform == "win32" else LINUX_COMMANDS

        if args.cmdfile:
            self._load_cmdfile(args.cmdfile)

        self.all_commands = self._get_all_commands()

    def _log(self, msg):
        if self.args.batch:
            return
        if self.tui:
            self.tui.print_log(msg)
        else:
            print(msg, flush=True)

    def _debug(self, msg):
        if self.args.debug and not self.args.batch:
            self._log(f"[DEBUG] {msg}")

    def _get_all_commands(self):
        commands = set()
        commands.update(self.builtin_commands.keys())
        commands.update(self.platform_commands.keys())
        commands.update(self.custom_commands.keys())
        return sorted(commands)

    def _load_cmdfile(self, filepath):
        """Load custom commands from CSV: console_command,linux_command,windows_command."""
        try:
            with open(filepath, 'r', encoding='utf-8') as f:
                reader = csv.reader(f)
                for row in reader:
                    if not row or len(row) < 3 or row[0].strip().startswith('#'):
                        continue
                    console_cmd = row[0].strip().strip('"')
                    linux_cmd = row[1].strip().strip('"')
                    windows_cmd = row[2].strip().strip('"')
                    if not console_cmd:
                        continue
                    if sys.platform == "win32" and windows_cmd:
                        self.custom_commands[console_cmd.lower()] = windows_cmd
                    elif sys.platform != "win32" and linux_cmd:
                        self.custom_commands[console_cmd.lower()] = linux_cmd
        except Exception as e:
            self._log(f"[WARNING] Failed to load command file '{filepath}': {e}")

    def _signal_handler(self, sig, frame):
        self.keep_running = False
        self.shutdown_event.set()

    def _resize_handler(self, sig, frame):
        self.resize_requested = True

    def _normalize_line_endings(self, text):
        if not text:
            return text
        text = text.replace('\r\n', '\n').replace('\r', '\n').replace('\n', '\r\n')
        return text

    def _write_pty(self, data):
        """Write to PTY master without blocking forever if no reader has opened the slave."""
        view = memoryview(data)
        sent = 0
        deadline = time.time() + 0.1
        while sent < len(view):
            try:
                n = os.write(self._pty_master_fd, view[sent:])
                if n <= 0:
                    break
                sent += n
            except BlockingIOError:
                remaining = deadline - time.time()
                if remaining <= 0:
                    self._debug("PTY buffer full (no reader attached?)")
                    break
                select.select([], [self._pty_master_fd], [], min(0.02, remaining))
            except OSError as e:
                self._debug(f"PTY write error: {e}")
                break
        return sent

    def _send_output(self, data, flush=False):
        """Send output bytes/text to the active serial port, PTY, or Windows Named Pipe."""
        if isinstance(data, str):
            data = self._normalize_line_endings(data).encode('utf-8', errors='replace')
        if not data:
            return

        sent = 0
        try:
            if self._pty_master_fd is not None:
                sent = self._write_pty(data)
            elif self.ser_obj:
                if sys.platform == "win32" and self.args.namedpipe:
                    if self.pipe_connected:
                        ov = pywintypes.OVERLAPPED()
                        ov.hEvent = win32event.CreateEvent(None, 1, 0, None)
                        try:
                            hr, sent = win32file.WriteFile(self.ser_obj, data, ov)
                            if hr == winerror.ERROR_IO_PENDING:
                                sent = win32file.GetOverlappedResult(self.ser_obj, ov, True)
                        except pywintypes.error as e:
                            if e.winerror == winerror.ERROR_IO_PENDING:
                                try:
                                    sent = win32file.GetOverlappedResult(self.ser_obj, ov, True)
                                except pywintypes.error as e2:
                                    self._debug(f"WriteFile error {e2.winerror}: {e2}")
                            else:
                                self._debug(f"WriteFile error {e.winerror}: {e}")
                        finally:
                            try: win32api.CloseHandle(ov.hEvent)
                            except Exception: pass
                else:
                    sent = self.ser_obj.write(data) or len(data)
                    if flush or hasattr(self.ser_obj, 'flush'):
                        try:
                            self.ser_obj.flush()
                        except Exception:
                            pass
        except Exception as e:
            self._debug(f"Send output error: {e}")

        if sent > 0:
            self.out_bytes += sent
            if self.tui:
                self.tui.add_out(sent)

    def _get_prompt(self):
        if self.mode == ExecMode.CONFIG_MODE:
            return f"{self.hostname}(config)# "
        if self.mode == ExecMode.PRIVILEGED_EXEC:
            return f"{self.hostname}# "
        return f"{self.hostname}> "

    def _execute_system_command(self, cmd):
        """Execute mapped OS command safely with stdin closed and bounded timeout."""
        timeout = 10
        cmd_lower = cmd.lower()
        if any(slow in cmd_lower for slow in ('systeminfo', 'sc query state=all', 'tasklist /v', 'systemctl status', 'lscpu', 'lsblk')):
            timeout = 15
        try:
            result = subprocess.run(
                cmd,
                shell=True,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                errors='replace',
                timeout=timeout
            )
            output = result.stdout if result.stdout else result.stderr
            return output if output else "(no output)\n"
        except subprocess.TimeoutExpired:
            return "ERROR: Command timeout (command took too long to execute)\n"
        except Exception as e:
            return f"ERROR: {e}\n"

    # ==========================================================================
    # COMMAND HANDLERS
    # ==========================================================================

    def _cmd_exit(self, args_str):
        if self.mode == ExecMode.CONFIG_MODE:
            self.mode = ExecMode.PRIVILEGED_EXEC
        elif self.mode == ExecMode.PRIVILEGED_EXEC:
            self.mode = ExecMode.USER_EXEC
        return ""

    def _cmd_quit(self, args_str):
        return self._cmd_exit(args_str)

    def _cmd_end(self, args_str):
        if self.mode == ExecMode.CONFIG_MODE:
            self.mode = ExecMode.PRIVILEGED_EXEC
        return ""

    def _cmd_enable(self, args_str):
        if self.mode in (ExecMode.PRIVILEGED_EXEC, ExecMode.CONFIG_MODE):
            return ""
        self.password_input_mode = True
        return "Password: "

    def _cmd_disable(self, args_str):
        self.mode = ExecMode.USER_EXEC
        return ""

    def _cmd_config(self, args_str):
        if self.mode == ExecMode.USER_EXEC:
            return "% Insufficient privileges (enter 'enable' first)\n"
        self.mode = ExecMode.CONFIG_MODE
        return "Enter configuration commands, one per line. End with CNTL/Z.\n"

    def _cmd_hostname(self, args_str):
        new_name = args_str.strip()
        if new_name:
            if self.mode != ExecMode.CONFIG_MODE:
                return "% Must be in configuration mode ('configure terminal')\n"
            self.hostname = new_name
            if self.tui:
                with self.tui._lock:
                    self.tui.hostname = self.hostname
                    if self.tui.enabled:
                        self.tui._draw_status(force=True)
            return ""
        return f"Current hostname: {self.hostname}\n"

    def _cmd_show_version(self, args_str):
        uptime_secs = int(time.time() - self.start_time)
        return (
            f"\n{self.args.device_name} {self.args.device_model}\n"
            f"Version {self.args.device_version}\n\n"
            f" uptime is {datetime.timedelta(seconds=uptime_secs)}\n"
            f" System time: {datetime.datetime.now().isoformat(timespec='seconds')}\n"
            f" Model: {self.args.device_model}\n"
            f" Serial Number: SN{int(self.start_time) % 1000000:06d}\n\n"
        )

    def _cmd_show_clock(self, args_str):
        now = datetime.datetime.now()
        return f"{now.strftime('%a %b %d %H:%M:%S %Y')}\n"

    def _cmd_show_running_config(self, args_str):
        return (
            f"\nBuilding configuration...\n\n"
            f"Current configuration : 1423 bytes\n!\n"
            f"version {self.args.device_version}\n"
            f"hostname {self.hostname}\n!\n"
            f"enable password {self.args.enable_password}\n!\n"
            f"interface GigabitEthernet0/0\n ip address dhcp\n!\n"
            f"interface GigabitEthernet0/1\n no ip address\n shutdown\n!\n"
            f"line vty 0 4\n!\nend\n"
        )

    def _cmd_show_startup_config(self, args_str):
        return self._cmd_show_running_config(args_str)

    def _cmd_write_memory(self, args_str):
        return "Building configuration...[OK]\n"

    def _cmd_copy_run_start(self, args_str):
        return self._cmd_write_memory(args_str)

    def _cmd_clear_history(self, args_str):
        if self.command_history is not None:
            self.command_history.clear()
            self.history_index = -1
            return "History cleared\n"
        return "History disabled\n"

    def _cmd_history(self, args_str):
        if self.command_history is None:
            return "History disabled\n"
        if not self.command_history:
            return "No history\n"
        lines = ["Command history:"]
        for i, cmd in enumerate(self.command_history[-20:], 1):
            lines.append(f"  {i}: {cmd}")
        return "\n".join(lines) + "\n"

    def _cmd_help(self, args_str):
        return (
            "\nAvailable Commands:\n\n"
            "System:\n"
            "  show version               - Display device version\n"
            "  show clock                 - Display system time\n"
            "  show running-config        - Display running configuration\n"
            "  show startup-config        - Display startup configuration\n"
            "  show system                - Display system information\n"
            "  show memory                - Display memory usage\n"
            "  show processes             - Display running processes\n\n"
            "Network:\n"
            "  show interfaces            - Display network interfaces\n"
            "  show ip                    - Display IP configuration\n"
            "  show routes                - Display routing table\n"
            "  show arp                   - Display ARP table\n\n"
            "Device Management:\n"
            "  configure terminal         - Enter configuration mode\n"
            "  exit / quit / end          - Exit current mode\n"
            "  enable                     - Enter privileged mode\n"
            "  disable                    - Exit privileged mode\n"
            "  hostname <name>            - Set device hostname (in config mode)\n"
            "  write memory               - Save configuration\n"
            "  copy running-config startup-config - Save configuration\n\n"
            "History & Help:\n"
            "  history / clear history    - Show or clear command history\n"
            "  help / ?                   - Display this help\n\n"
            "Custom Commands:\n"
            f"  ({len(self.custom_commands)} loaded from cmdfile)\n\n"
        )

    @property
    def builtin_commands(self):
        return {
            'exit': self._cmd_exit,
            'quit': self._cmd_quit,
            'end': self._cmd_end,
            'enable': self._cmd_enable,
            'disable': self._cmd_disable,
            'configure terminal': self._cmd_config,
            'config t': self._cmd_config,
            'conf t': self._cmd_config,
            'hostname': self._cmd_hostname,
            'show version': self._cmd_show_version,
            'show clock': self._cmd_show_clock,
            'show running-config': self._cmd_show_running_config,
            'show startup-config': self._cmd_show_startup_config,
            'write memory': self._cmd_write_memory,
            'write': self._cmd_write_memory,
            'copy running-config startup-config': self._cmd_copy_run_start,
            'clear history': self._cmd_clear_history,
            'history': self._cmd_history,
            '?': self._cmd_help,
            'help': self._cmd_help,
            'h': self._cmd_help,
        }

    def _tab_complete(self, partial_cmd):
        partial_lower = partial_cmd.lower()
        matches = [cmd for cmd in self.all_commands if cmd.startswith(partial_lower)]
        if not matches:
            return
        if len(matches) == 1:
            suffix = matches[0][len(partial_lower):]
            if suffix:
                self._send_output(suffix)
                self.line_buffer += suffix
        else:
            self._send_output("\r\n" + "  ".join(matches) + f"\r\n{self._get_prompt()}{self.line_buffer}")

    def _redraw_input_line(self, old_len):
        """Erase the current input line and draw the prompt + line_buffer cleanly."""
        erase = b"\r" + b" " * (len(self._get_prompt()) + old_len) + b"\r"
        self._send_output(erase)
        self._send_output(f"{self._get_prompt()}{self.line_buffer}")

    def _process_escape_sequence(self):
        """Process completed or invalid ANSI escape sequences in self.escape_buffer."""
        buf = self.escape_buffer
        if not buf:
            return
        if buf == b'\x1b' or buf == b'\x1b[':
            return  # wait for more bytes of the CSI sequence

        if len(buf) >= 3 and buf[0] == 27 and buf[1] == 91:
            # Handle ESC [ A (Up) / ESC [ B (Down)
            arrow = buf[2]
            self.escape_buffer = buf[3:]
            if arrow == 65 and self.command_history:
                if self.history_index < len(self.command_history) - 1:
                    old_len = len(self.line_buffer)
                    self.history_index += 1
                    self.line_buffer = self.command_history[-(self.history_index + 1)]
                    self._redraw_input_line(old_len)
            elif arrow == 66 and self.command_history:
                old_len = len(self.line_buffer)
                if self.history_index > 0:
                    self.history_index -= 1
                    self.line_buffer = self.command_history[-(self.history_index + 1)]
                    self._redraw_input_line(old_len)
                elif self.history_index == 0:
                    self.history_index = -1
                    self.line_buffer = ""
                    self._redraw_input_line(old_len)
            return

        # Unknown escape sequence - drop it so it never blocks subsequent input
        self.escape_buffer = b""

    def process_command(self, cmd_line):
        """Match and execute a single entered command line."""
        cmd_stripped = cmd_line.strip()
        cmd_lower = cmd_stripped.lower()
        if not cmd_lower:
            return ""

        self.history_index = -1
        if self.command_history is not None and not self.password_input_mode:
            self.command_history.append(cmd_stripped)
            if len(self.command_history) > 100:
                self.command_history.pop(0)

        # Match built-in commands on exact match or word boundary (preserve original arg case)
        for cmd_name, cmd_func in self.builtin_commands.items():
            if cmd_lower == cmd_name or cmd_lower.startswith(cmd_name + " "):
                arg_str = cmd_stripped[len(cmd_name):].strip()
                return cmd_func(arg_str)

        if cmd_lower in self.custom_commands:
            return self._execute_system_command(self.custom_commands[cmd_lower])

        if cmd_lower in self.platform_commands:
            return self._execute_system_command(self.platform_commands[cmd_lower])

        return f"% Unknown command: {cmd_stripped}\n"

    def _execute_line(self, cmd_line):
        if self.password_input_mode:
            self.password_input_mode = False
            if cmd_line == self.args.enable_password:
                self.mode = ExecMode.PRIVILEGED_EXEC
                self._send_output("\r\n")
            else:
                self._send_output("\r\n% Access denied\r\n")
        else:
            self._send_output("\r\n")
            output = self.process_command(cmd_line)
            if output:
                self._send_output(output)
        self._send_output(self._get_prompt())

    def _process_input_bytes(self, data):
        """Process received bytes sequentially so pasted multi-line commands,
        CRLF endings, backspace, Tab, Ctrl-C, Ctrl-Z, and arrow keys all work."""
        for byte in data:
            if self.escape_buffer:
                self.escape_buffer += bytes([byte])
                self._process_escape_sequence()
                continue

            if byte == 27:  # ESC
                self.escape_buffer = b'\x1b'
                continue

            if byte == 13:  # CR
                self._last_was_cr = True
                cmd = self.line_buffer
                self.line_buffer = ""
                self._execute_line(cmd)
                continue

            if byte == 10:  # LF
                if self._last_was_cr:
                    self._last_was_cr = False
                    continue  # ignore LF of a CRLF pair
                cmd = self.line_buffer
                self.line_buffer = ""
                self._execute_line(cmd)
                continue

            self._last_was_cr = False

            if byte == 9:  # Tab
                if not self.password_input_mode:
                    self._tab_complete(self.line_buffer)
                continue

            if byte in (8, 127):  # Backspace / DEL
                if self.line_buffer:
                    self.line_buffer = self.line_buffer[:-1]
                    if not self.password_input_mode:
                        self._send_output(b"\b \b")
                continue

            if byte == 3:  # Ctrl-C
                self.line_buffer = ""
                self.password_input_mode = False
                self._send_output(f"^C\r\n{self._get_prompt()}")
                continue

            if byte == 26:  # Ctrl-Z (exit config mode)
                self.line_buffer = ""
                if self.mode == ExecMode.CONFIG_MODE:
                    self.mode = ExecMode.PRIVILEGED_EXEC
                self._send_output(f"^Z\r\n{self._get_prompt()}")
                continue

            if 32 <= byte <= 126:
                self.line_buffer += chr(byte)
                if not self.password_input_mode:
                    self._send_output(bytes([byte]))

    # ==========================================================================
    # TRANSPORT SETUP & MAIN LOOP
    # ==========================================================================

    def _detect_client_type(self):
        if sys.platform != "win32" or not self.ser_obj:
            return ""
        try:
            client_pid = win32pipe.GetNamedPipeClientProcessId(self.ser_obj)
            if not client_pid:
                return ""
            result = subprocess.run(
                f"wmic process where processid={client_pid} get commandline",
                shell=True, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=3
            )
            out = result.stdout.lower()
            if "serial_server" in out:
                return "SRV"
            if "serial_bridge" in out:
                return "BR"
            return "CL"
        except Exception:
            return ""

    def _open_port_or_pipe(self):
        """Open physical serial port, POSIX virtual PTY, or Windows Named Pipe."""
        if self.args.namedpipe:
            if sys.platform != "win32":
                raise RuntimeError("Named pipes are only supported on Windows")
            if not WIN32_AVAILABLE:
                raise RuntimeError("Named pipes require pywin32 (pip install pywin32)")
            pipe_name = self.args.namedpipe
            pipe_path = pipe_name if pipe_name.startswith("\\\\.\\pipe\\") else f"\\\\.\\pipe\\{pipe_name}"
            self._log(f"[INFO] Creating named pipe: {pipe_path}")
            self.ser_obj = win32pipe.CreateNamedPipe(
                pipe_path,
                win32pipe.PIPE_ACCESS_DUPLEX | win32file.FILE_FLAG_OVERLAPPED,
                win32pipe.PIPE_TYPE_BYTE | win32pipe.PIPE_READMODE_BYTE,
                1, 65536, 65536, 0, None
            )
            self._log(f"[INFO] Waiting for client connection to {pipe_path}...")
            self._wait_win32_pipe_connect(initial=True)
            return

        # Virtual PTY on Linux/POSIX: explicit --vport or legacy COMx name on POSIX
        use_pty = (sys.platform != "win32") and (
            self.args.vport is not None or
            (self.args.comport and self.args.comport.upper().startswith("COM"))
        )
        if use_pty:
            master_fd, slave_fd = pty.openpty()
            try:
                tty.setraw(slave_fd, termios.TCSANOW)
                flags = fcntl.fcntl(master_fd, fcntl.F_GETFL)
                fcntl.fcntl(master_fd, fcntl.F_SETFL, flags | os.O_NONBLOCK)
                slave_name = os.ttyname(slave_fd)
                self._pty_master_fd = master_fd
                self._pty_slave_fd = slave_fd
                self._pty_slave_name = slave_name

                target_link = None
                if self.args.vport and self.args.vport != "auto":
                    target_link = self.args.vport
                elif self.args.comport and self.args.comport.upper().startswith("COM"):
                    target_link = os.path.join(os.getcwd(), self.args.comport)

                if target_link:
                    if os.path.lexists(target_link):
                        if os.path.islink(target_link):
                            os.unlink(target_link)
                        else:
                            raise FileExistsError(f"Path already exists and is not a symlink: {target_link}")
                    os.symlink(slave_name, target_link)
                    self._pty_symlink_path = target_link
                    if self.tui:
                        self.tui.set_port_name(target_link)
                    self._log(f"[INFO] Virtual serial port ready: {target_link} -> {slave_name}")
                else:
                    if self.tui:
                        self.tui.set_port_name(f"PTY:{slave_name}")
                    self._log(f"[INFO] Virtual serial port ready: {slave_name}")
            except Exception:
                for fd in (master_fd, slave_fd):
                    try: os.close(fd)
                    except OSError: pass
                self._pty_master_fd = None
                self._pty_slave_fd = None
                raise
            return

        # Physical serial port
        bytesize = {'5': serial.FIVEBITS, '6': serial.SIXBITS, '7': serial.SEVENBITS, '8': serial.EIGHTBITS}[self.args.line[0]]
        parity = {'N': serial.PARITY_NONE, 'O': serial.PARITY_ODD, 'E': serial.PARITY_EVEN,
                  'M': serial.PARITY_MARK, 'S': serial.PARITY_SPACE}[self.args.line[1].upper()]
        stopbits_str = self.args.line[2:-1]
        stopbits = {'1': serial.STOPBITS_ONE, '1.5': serial.STOPBITS_ONE_POINT_FIVE, '2': serial.STOPBITS_TWO}[stopbits_str]
        flow = self.args.line[-1].upper()

        self._log(f"[INFO] Opening serial port: {self.args.comport} ({self.args.baud} {self.args.line})")
        self.ser_obj = serial.Serial(
            port=self.args.comport,
            baudrate=self.args.baud,
            bytesize=bytesize,
            parity=parity,
            stopbits=stopbits,
            xonxoff=(flow == 'X'),
            rtscts=(flow in ('H', 'R')),
            dsrdtr=(flow == 'D'),
            timeout=0.05,
            write_timeout=2
        )
        try:
            self.ser_obj.reset_input_buffer()
            self.ser_obj.reset_output_buffer()
        except Exception:
            pass
        if self.tui:
            self.tui.set_connected(True)
        self._log(f"[INFO] Serial port opened successfully ({self.args.line})")

    def _wait_win32_pipe_connect(self, initial=False):
        overlapped = pywintypes.OVERLAPPED()
        overlapped.hEvent = win32event.CreateEvent(None, 1, 0, None)
        try:
            pending = False
            try:
                win32pipe.ConnectNamedPipe(self.ser_obj, overlapped)
                pending = True
            except pywintypes.error as e:
                if e.winerror == winerror.ERROR_IO_PENDING:
                    pending = True
                elif e.winerror == winerror.ERROR_PIPE_CONNECTED:
                    self.pipe_connected = True
                else:
                    raise

            if pending:
                while self.keep_running and not self.shutdown_event.is_set():
                    rc = win32event.WaitForSingleObject(overlapped.hEvent, 100)
                    if rc == win32event.WAIT_OBJECT_0:
                        self.pipe_connected = True
                        break
        finally:
            try: win32api.CloseHandle(overlapped.hEvent)
            except Exception: pass

        if self.pipe_connected:
            peer = self._detect_client_type()
            if self.tui:
                self.tui.set_connected(True, peer)
            self._log("[INFO] Client connected to named pipe" if initial else "[INFO] Client reconnected to named pipe")

    def _send_welcome(self):
        if self.args.login_banner:
            self._send_output(f"\r\n{self.args.login_message}\r\n\r\n")
        self._send_output(self._get_prompt())

    def _worker_thread_main(self):
        try:
            self._open_port_or_pipe()
        except Exception as e:
            self._log(f"[ERROR] Failed to open serial/virtual interface: {e}")
            return

        if not self.keep_running or self.shutdown_event.is_set():
            return

        self._send_welcome()
        self._debug("Initial prompt sent, entering main loop")

        ser_fd = None
        if sys.platform != "win32" and self.ser_obj is not None:
            try: ser_fd = self.ser_obj.fileno()
            except Exception: ser_fd = None

        try:
            while self.keep_running and not self.shutdown_event.is_set():
                data = b""
                if self.args.namedpipe and sys.platform == "win32":
                    if self.pipe_connected:
                        try:
                            _, avail, _ = win32pipe.PeekNamedPipe(self.ser_obj, 0)
                            if avail > 0:
                                ov_r = pywintypes.OVERLAPPED()
                                ov_r.hEvent = win32event.CreateEvent(None, 1, 0, None)
                                try:
                                    buf_r = win32file.AllocateReadBuffer(min(4096, avail))
                                    hr, _ = win32file.ReadFile(self.ser_obj, buf_r, ov_r)
                                    if hr == winerror.ERROR_IO_PENDING:
                                        n_read = win32file.GetOverlappedResult(self.ser_obj, ov_r, True)
                                    else:
                                        n_read = win32file.GetOverlappedResult(self.ser_obj, ov_r, False)
                                    data = bytes(buf_r[:n_read])
                                except pywintypes.error as e_io:
                                    if e_io.winerror == winerror.ERROR_IO_PENDING:
                                        n_read = win32file.GetOverlappedResult(self.ser_obj, ov_r, True)
                                        data = bytes(buf_r[:n_read])
                                    else:
                                        raise
                                finally:
                                    try: win32api.CloseHandle(ov_r.hEvent)
                                    except Exception: pass
                            else:
                                time.sleep(0.01)
                        except pywintypes.error as e:
                            if e.winerror in (winerror.ERROR_BROKEN_PIPE, winerror.ERROR_PIPE_NOT_CONNECTED):
                                self._log("[INFO] Client disconnected from pipe")
                                self.pipe_connected = False
                                if self.tui:
                                    self.tui.set_connected(False)
                                try: win32pipe.DisconnectNamedPipe(self.ser_obj)
                                except Exception: pass
                                self._log("[INFO] Waiting for new connection...")
                                self._wait_win32_pipe_connect(initial=False)
                                if self.pipe_connected:
                                    self._send_welcome()
                                continue
                            time.sleep(0.01)
                elif self._pty_master_fd is not None:
                    r, _, _ = select.select([self._pty_master_fd], [], [], 0.05)
                    if r:
                        try:
                            data = os.read(self._pty_master_fd, 4096)
                            if data and not self._pty_connected:
                                self._pty_connected = True
                                if self.tui:
                                    self.tui.set_connected(True)
                                self._log("[INFO] Client connected to virtual serial port")
                        except BlockingIOError:
                            data = b""
                        except OSError as e:
                            self._debug(f"PTY read error: {e}")
                            break
                elif self.ser_obj is not None:
                    if ser_fd is not None:
                        r, _, _ = select.select([ser_fd], [], [], 0.05)
                        if r:
                            try:
                                data = self.ser_obj.read(max(1, self.ser_obj.in_waiting))
                            except Exception as e:
                                self._log(f"[ERROR] Serial read error: {e}")
                                break
                    else:
                        if self.ser_obj.in_waiting > 0:
                            data = self.ser_obj.read(self.ser_obj.in_waiting)
                        else:
                            time.sleep(0.01)

                if data:
                    self._debug(f"Got data: {data!r} ({len(data)} bytes)")
                    self.in_bytes += len(data)
                    if self.tui:
                        self.tui.add_in(len(data))
                    self._process_input_bytes(data)
        finally:
            self._cleanup_ports()

    def _cleanup_ports(self):
        if self._pty_symlink_path and os.path.islink(self._pty_symlink_path):
            try:
                os.unlink(self._pty_symlink_path)
                self._log(f"[INFO] Removed virtual port: {self._pty_symlink_path}")
            except OSError:
                pass
            self._pty_symlink_path = None
        for attr in ('_pty_master_fd', '_pty_slave_fd'):
            fd = getattr(self, attr, None)
            if fd is not None:
                try: os.close(fd)
                except OSError: pass
                setattr(self, attr, None)
        if self.ser_obj:
            try:
                if self.args.namedpipe and sys.platform == "win32":
                    try: win32pipe.DisconnectNamedPipe(self.ser_obj)
                    except Exception: pass
                    win32file.CloseHandle(self.ser_obj)
                else:
                    self.ser_obj.close()
            except Exception:
                pass
            self.ser_obj = None

    def run_serial(self):
        signal.signal(signal.SIGINT, self._signal_handler)
        signal.signal(signal.SIGTERM, self._signal_handler)
        if sys.platform != "win32":
            signal.signal(signal.SIGWINCH, self._resize_handler)

        if self.tui:
            self.tui.start()

        try:
            self.worker_thread = threading.Thread(target=self._worker_thread_main, name="SerialDeviceWorker", daemon=True)
            self.worker_thread.start()

            while self.worker_thread.is_alive() and not self.shutdown_event.is_set():
                try:
                    self.worker_thread.join(timeout=0.1)
                    if self.tui:
                        if self.resize_requested:
                            self.resize_requested = False
                            self.tui.check_resize(force=True)
                        else:
                            self.tui.check_resize()
                except KeyboardInterrupt:
                    self._signal_handler(None, None)
                    break
        finally:
            self.keep_running = False
            self.shutdown_event.set()
            if self.worker_thread and self.worker_thread.is_alive():
                self.worker_thread.join(timeout=2.0)
            self._cleanup_ports()
            if self.tui:
                self.tui.stop()
            if not self.args.batch:
                duration = int(time.time() - self.start_time)
                print(f"\n{__APP_NAME__} Session Summary")
                print("=" * 30)
                print(f"Duration: {datetime.timedelta(seconds=duration)}")
                print(f"Bytes IN:  {self.in_bytes}")
                print(f"Bytes OUT: {self.out_bytes}")
                print("=" * 30)
                print("Session closed.")

# ==============================================================================
# CONFIGURATION LOADER AND VALIDATOR
# ==============================================================================

class FriendlyArgumentParser(argparse.ArgumentParser):
    """ArgumentParser reporting errors cleanly with exit code 1."""
    def error(self, message):
        if message.startswith("unrecognized arguments:"):
            print(f"[ERROR] Unrecognized option: {message.split(':', 1)[1].strip()}")
        else:
            print(f"[ERROR] Invalid command line argument: {message}")
        print("Use: --help for full help or -h for usage summary")
        sys.exit(1)

def _strip_inline_comment(val):
    return re.split(r'\s+#', val, maxsplit=1)[0].strip()

def validate_line_format(line_param):
    """Validate 4-char (e.g. 8N1N) or 5-char (e.g. 8N1.5N) serial line format."""
    if not isinstance(line_param, str) or len(line_param) not in (4, 5):
        return False
    p = line_param.upper()
    data_bits = p[0]
    parity = p[1]
    stop_bits = p[2:-1]
    flow = p[-1]
    return (
        data_bits in ('5', '6', '7', '8')
        and parity in ('N', 'O', 'E', 'M', 'S')
        and stop_bits in ('1', '1.5', '2')
        and flow in ('N', 'X', 'H', 'R', 'D')
    )

def _resolve_cmdfile(cmdfile, cfg_dir):
    if not cmdfile:
        return None
    if os.path.isfile(cmdfile):
        return cmdfile
    if cfg_dir:
        candidate = os.path.join(cfg_dir, cmdfile)
        if os.path.isfile(candidate):
            return candidate
    script_dir = os.path.dirname(os.path.abspath(__file__))
    candidate = os.path.join(script_dir, cmdfile)
    if os.path.isfile(candidate):
        return candidate
    return cmdfile

def load_config():
    config = DEFAULT_CONFIG.copy()

    pre_parser = FriendlyArgumentParser(add_help=False, allow_abbrev=False)
    pre_parser.add_argument("--cfgfile")
    pre_args, _ = pre_parser.parse_known_args()

    cfg_dir = None
    if pre_args.cfgfile:
        if not os.path.isfile(pre_args.cfgfile):
            print(f"[ERROR] Configuration file not found: {pre_args.cfgfile}")
            sys.exit(1)
        config_file = pre_args.cfgfile
    else:
        config_file = os.path.join(os.getcwd(), "serial_emu.conf")

    if os.path.isfile(config_file):
        cfg_dir = os.path.dirname(os.path.abspath(config_file))
        cp = configparser.ConfigParser(interpolation=None, default_section="__CFG_NONE__")
        try:
            with open(config_file, 'r', encoding='utf-8') as f:
                content = f.read()
            try:
                cp.read_string(content)
            except configparser.MissingSectionHeaderError:
                cp = configparser.ConfigParser(interpolation=None, default_section="__CFG_NONE__")
                cp.read_string('[DEFAULT]\n' + content)

            sections_to_scan = []
            if 'DEFAULT' in cp:
                sections_to_scan.append(cp['DEFAULT'])
            for sec_name in cp.sections():
                if sec_name.upper() != 'DEFAULT':
                    sections_to_scan.append(cp[sec_name])

            valid_keys = {k for k in config if k not in ('cfgfile', 'h', 'help', 'version')}
            seen_unknown = set()
            for sec_data in sections_to_scan:
                for key in sec_data:
                    norm_key = key.lower().replace('-', '_')
                    if norm_key not in valid_keys:
                        if norm_key not in seen_unknown:
                            seen_unknown.add(norm_key)
                            print(f"[WARNING] {config_file}: unknown option '{key}' (ignored)")
                        continue
                    val = _strip_inline_comment(sec_data[key])
                    default_val = DEFAULT_CONFIG[norm_key]
                    if isinstance(default_val, bool):
                        v_low = val.lower()
                        if v_low in ('true', 'yes', '1', 'on'):
                            config[norm_key] = True
                        elif v_low in ('false', 'no', '0', 'off'):
                            config[norm_key] = False
                        else:
                            print(f"[WARNING] {config_file}: invalid boolean for '{key}': {val!r} (ignored)")
                    elif isinstance(default_val, int):
                        try:
                            config[norm_key] = int(val)
                        except ValueError:
                            print(f"[WARNING] {config_file}: invalid integer for '{key}': {val!r} (ignored)")
                    else:
                        config[norm_key] = val if val != '' else None
        except (configparser.Error, OSError, UnicodeDecodeError) as e:
            print(f"[ERROR] Cannot read configuration file '{config_file}': {e}")
            sys.exit(1)

    parser = FriendlyArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument("--comport")
    parser.add_argument("--namedpipe")
    parser.add_argument("--vport", nargs='?', const="auto", default=None)
    parser.add_argument("--baud", type=int)
    parser.add_argument("--line")
    parser.add_argument("--device-name", dest="device_name")
    parser.add_argument("--device-model", dest="device_model")
    parser.add_argument("--device-version", dest="device_version")
    parser.add_argument("--hostname")
    parser.add_argument("--enable-password", dest="enable_password")
    parser.add_argument("--cmdfile")
    parser.add_argument("--cfgfile")
    parser.add_argument("--tui", action="store_true", default=None)
    parser.add_argument("--notui", action="store_true", default=None)
    parser.add_argument("--mono", action="store_true", default=None)
    parser.add_argument("--count", action="store_true", default=None)
    parser.add_argument("--login-banner", dest="login_banner")
    parser.add_argument("--login-message", dest="login_message")
    parser.add_argument("--enable-history", dest="enable_history")
    parser.add_argument("-b", "--batch", action="store_true", default=None)
    parser.add_argument("--debug", action="store_true", default=None)
    parser.add_argument("-h", action="store_true", default=False)
    parser.add_argument("--help", action="store_true", default=False)
    parser.add_argument("--version", action="store_true", default=False)

    args = parser.parse_args()

    if args.h:
        print(f"{__APP_NAME__} v{__CODE_VERSION__} ({__CODE_DATE__}) by {__CODE_AUTHOR__}")
        print("Usage: python serial_emu.py (--comport PORT | --vport [PATH] | --namedpipe NAME) [--baud RATE] [--line FMT] [--hostname NAME] [--enable-password PWD] [--cmdfile FILE] [--cfgfile FILE] [--tui|--notui] [--mono] [--count] [-b|--batch] [--debug] [--version]")
        sys.exit(0)

    if args.help:
        print(f"{__APP_NAME__} v{__CODE_VERSION__} ({__CODE_DATE__}) by {__CODE_AUTHOR__}")
        print("\nUsage: python serial_emu.py [options]\n")
        print("INTERFACE (choose one):")
        print("  --comport PORT         Serial port (COMx on Windows creates/uses COM; /dev/ttyX on Linux)")
        print("  --vport [PATH]         (Linux/POSIX) Create virtual PTY port (optional symlink PATH, or auto)")
        print("  --namedpipe NAME       (Windows) Create Named Pipe (e.g. device-sim)")
        print("  --baud RATE            Baud rate, 50-4000000 (default: 9600)")
        print("  --line FORMAT          Serial format: [Bits][Parity][Stop][Flow] (default: 8N1N)")
        print("\nDEVICE IDENTITY:")
        print("  --hostname NAME        Simulated device hostname (default: device-sim)")
        print("  --device-name NAME     Device name in 'show version' (default: DEVICE-SIM)")
        print("  --device-model MODEL   Model string in 'show version' (default: IOS XE)")
        print("  --device-version VER   OS version in 'show version' (default: 16.12.01)")
        print("  --enable-password PWD  Password for 'enable' command (default: cisco)")
        print("  --login-banner BOOL    Show login banner: true/false (default: true)")
        print("  --login-message TEXT   Custom login banner text")
        print("  --enable-history BOOL  Enable Up/Down command history: true/false (default: true)")
        print("\nFILES & INTERFACE:")
        print("  --cmdfile FILE         CSV file with custom commands (default from serial_emu.conf)")
        print("  --cfgfile FILE         Load configuration from FILE (default: ./serial_emu.conf)")
        print("  --tui / --notui        Enable or disable bottom status bar TUI")
        print("  --mono                 Monochrome status bar (inverse video)")
        print("  --count                Show IN/OUT byte counters in TUI")
        print("  -b, --batch            Batch mode (suppresses console/TUI output)")
        print("  --debug                Enable debug output")
        print("  --version              Show version and exit")
        sys.exit(0)

    if args.version:
        print(f"{__APP_NAME__} ({__CODE_VERSION__})")
        sys.exit(0)

    cli_ifaces = sum(x is not None for x in (args.comport, args.namedpipe, args.vport))
    if cli_ifaces > 1:
        print("[ERROR] --comport, --vport, and --namedpipe are mutually exclusive. Choose only one.")
        sys.exit(1)

    for key, value in vars(args).items():
        if value is None or key in ('h', 'help', 'version'):
            continue
        if key == 'notui':
            if value:
                config['tui'] = False
                config['notui'] = True
        elif key == 'tui':
            if value:
                config['tui'] = True
                config['notui'] = False
        elif key in ('login_banner', 'enable_history'):
            v_low = str(value).strip().lower()
            if v_low in ('true', '1', 'yes', 'on'):
                config[key] = True
            elif v_low in ('false', '0', 'no', 'off'):
                config[key] = False
            else:
                print(f"[ERROR] Invalid boolean for --{key.replace('_', '-')}: {value!r}")
                sys.exit(1)
        else:
            config[key] = value
            if key == 'comport':
                config['namedpipe'] = None; config['vport'] = None
            elif key == 'namedpipe':
                config['comport'] = None; config['vport'] = None
            elif key == 'vport':
                config['comport'] = None; config['namedpipe'] = None

    # Resolve --cmdfile path if specified
    if config['cmdfile']:
        resolved_cmd = _resolve_cmdfile(config['cmdfile'], cfg_dir)
        if not os.path.isfile(resolved_cmd):
            print(f"[ERROR] Command file not found: {config['cmdfile']}")
            sys.exit(1)
        config['cmdfile'] = resolved_cmd

    # Validate selected interface
    if not config['comport'] and not config['namedpipe'] and not config['vport']:
        if sys.platform == "win32":
            config['namedpipe'] = 'device-sim'
        else:
            print("[ERROR] You must specify --comport, --vport, or --namedpipe")
            sys.exit(1)

    if config['namedpipe'] and sys.platform != "win32":
        print("[ERROR] --namedpipe is only supported on Windows. Use --comport or --vport on Linux/POSIX.")
        sys.exit(1)

    if config['vport']:
        if sys.platform == "win32":
            print("[ERROR] --vport is only supported on Linux/POSIX. Use --comport or --namedpipe on Windows.")
            sys.exit(1)
        if config['vport'] != "auto":
            parent = os.path.dirname(config['vport'])
            if parent and not os.path.isdir(parent):
                print(f"[ERROR] Directory for --vport symlink does not exist: {parent}")
                sys.exit(1)

    if not isinstance(config['baud'], int) or isinstance(config['baud'], bool) or not (50 <= config['baud'] <= 4000000):
        print(f"[ERROR] Invalid baud rate: {config['baud']}. Must be an integer between 50 and 4000000.")
        sys.exit(1)

    if not validate_line_format(config['line']):
        print(f"[ERROR] Invalid line format: {config['line']}. Expected format like 8N1N.")
        sys.exit(1)
    config['line'] = config['line'].upper()

    if config['batch']:
        config['tui'] = False

    return argparse.Namespace(**config)

# ==============================================================================
# MAIN ENTRY POINT
# ==============================================================================

def main():
    if sys.platform == "win32":
        os.system('color')

    args = load_config()
    if args.debug and not args.batch:
        print(f"[DEBUG] Starting {__APP_NAME__} v{__CODE_VERSION__}")
        print(f"[DEBUG] Configuration: {vars(args)}")

    device = CiscoLikeDevice(args)
    try:
        device.run_serial()
    except KeyboardInterrupt:
        pass
    except Exception as e:
        print(f"[ERROR] Unhandled exception: {e}", file=sys.stderr)
        if args.debug:
            import traceback
            traceback.print_exc()
        sys.exit(1)

if __name__ == "__main__":
    main()
