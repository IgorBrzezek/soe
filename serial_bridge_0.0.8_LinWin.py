# ==============================================================================
# Serial over Ethernet Bridge (SoE Bridge)
# Version: 0.0.8 [REVIEW - VIRTUAL SERIAL PORT (--vport), STREAM PROTOCOL, CONFIG & SSL FIXES]
# Date: 24.12.2026
# Author: Igor Brzezek
# Change Log: see change.log (summary of 0.0.8):
# - Added Linux/POSIX virtual serial port (--vport [PATH|auto]) backed by a raw
#   PTY so local terminal tools (minicom, picocom, screen) can attach directly.
# - Fixed --ask (previously never invoked), --pwd in RAW mode, and SSL mode
#   without mandatory --pwd.
# - Replaced regex command stripping with stream-safe extract_commands() framing;
#   fixed elif bug that skipped ASK when paired with GETVER.
# - Replaced non-blocking SSLSocket + multi-thread keepalive writes with a single
#   I/O loop (blocking socket + SOCKET_TIMEOUT + select() + SSL pending()).
# - Applied full --line serial settings (M/S parity, X/H/R/D flow control) and
#   broadened baud validation (50-4000000).
# - Fixed --logdata binary corruption (raw bytes written untouched under file_lock).
# - Implemented documented config lookup order (--cfgfile, /etc/soe/soebridge.conf,
#   ./soebridge.conf), '#'/'%' safe passwords, --mono override, signal-safe resize.
# ==============================================================================

import sys
import os
import socket
import ssl
import threading
import time
import argparse
import platform
import select
import datetime
import signal
import glob
import configparser
import re
import atexit

if sys.platform == "win32":
    import msvcrt
    try:
        import win32pipe
        import win32file
        import win32event
        import winerror
        import pywintypes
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
__APP_NAME__    = "Serial over Ethernet Bridge"
__CODE_AUTHOR__  = "Igor Brzezek"
__CODE_VERSION__ = "0.0.8"
__CODE_DATE__    = "24.12.2026"

# Protocol Constants
ASK_CMD            = b"__#ASK_COM_PARAMS#__"
DISCONNECT_CMD     = b"__#DISCONNECT#__"
KEEPALIVE_CMD      = b"__#KEEPALIVE#__"
RELOAD_CMD         = b"__#RELOAD#__"
SHUTDOWN_CMD       = b"__#SHUTDOWN#__"
GETVER_CMD         = b"__#GETVER#__"
GET_KA_TIMEOUT_CMD = b"__#GET_KA_TIMEOUT#__"
MY_KA_TIMEOUT_CMD  = b"__#MY_KA_TIMEOUT_"
SEC_ERROR_MSG      = b"__#SECERROR#__"
BAD_PWD_MSG        = b"__#BADPWD#__"
BLOCKED_MSG        = b"__#IPBLOCKED#__"

CONNECT_TIMEOUT = 5
SOCKET_TIMEOUT  = 10
MAX_PENDING_CMD = 1024
ASK_TIMEOUT     = 3

# Application Default Configuration
DEFAULT_CONFIG = {
    'host': None,
    'port': None,
    'comport': None,
    'namedpipe': None,
    'vport': None,
    'baud': 9600,
    'line': "8N1N",
    'keepalive': 30,
    'secauto': False,
    'sec': None,
    'pwd': None,
    'log': None,
    'logmax': 10,
    'logsizemax': 4096,
    'logdata': None,
    'logdatamax': 10,
    'logdatasizemax': 8192,
    'logbufferlines': 2000,
    'transferbufferlines': 2000,
    'color': False,
    'mono': False,
    'count': False,
    'debug': False,
    'showtransfer': None,
    'cfgfile': None,
    'notui': False,
    'batch': False,
    'ask': False,
    'h': False,
    'help': False,
    'version': False
}

class Colors:
    RESET       = "\033[0m"
    RED         = "\033[91m"
    GREEN       = "\033[92m"
    YELLOW      = "\033[93m"
    BLUE        = "\033[94m"
    MAGENTA     = "\033[95m"
    CYAN        = "\033[96m"
    WHITE       = "\033[97m"
    BG_BLACK    = "\033[40m"
    BG_RED      = "\033[41m"
    BG_GREEN    = "\033[42m"
    BG_YELLOW   = "\033[43m"
    BG_BLUE     = "\033[44m"
    BG_MAGENTA  = "\033[45m"
    BG_CYAN     = "\033[46m"
    BG_WHITE    = "\033[47m"
    INVERSE     = "\033[7m"
    BOLD        = "\033[1m"
    CLEAR_LINE  = "\033[K"
    CLEAR_SCR   = "\033[2J\033[H"

    @staticmethod
    def get_by_name(name):
        return getattr(Colors, name.upper(), None)

class UiColors:
    _UI_COL_TIME_          = Colors.WHITE
    _UI_COL_INFO_          = Colors.GREEN
    _UI_COL_OK_            = Colors.GREEN
    _UI_COL_ERR_           = Colors.RED
    _UI_COL_CMD_           = Colors.MAGENTA
    _UI_COL_CMD_RESP_      = Colors.WHITE
    _UI_COL_VERSION_       = Colors.CYAN
    _UI_COL_SRV_VERSION_   = Colors.CYAN
    _UI_COL_LIP_           = Colors.YELLOW
    _UI_COL_LPORT_         = Colors.CYAN
    _UI_COL_RIP_           = Colors.YELLOW
    _UI_COL_RPORT_         = Colors.CYAN
    _UI_COL_SPORTNAME_     = Colors.YELLOW
    _UI_COL_SPORTSPEED_    = Colors.WHITE
    _UI_COL_SPORTLINE_     = Colors.CYAN
    _UI_COL_RPORTNAME_     = Colors.YELLOW
    _UI_COL_RPORTSPEED_    = Colors.WHITE
    _UI_COL_RPORTLINE_     = Colors.CYAN
    _UI_COL_RAW_           = Colors.WHITE
    _UI_COL_SEC_           = Colors.GREEN
    _UI_COL_BG_STATUSLINE_ = Colors.BG_BLUE
    _UI_COL_FG_STATUSLINE_ = Colors.WHITE
    _UI_COL_DIR_IN_        = Colors.GREEN
    _UI_COL_DIR_OUT_       = Colors.MAGENTA
    _UI_COL_ACTHEAD_       = Colors.BG_RED
    _UI_COL_LASTLINE_      = Colors.GREEN

# --- Protocol framing -----------------------------------------------------------
_CMD_RE = re.compile(rb'__#.*?#__', re.DOTALL)

def extract_commands(buf):
    """Split a received byte string into (commands, payload, remainder).
    commands  - complete protocol commands (e.g. b'__#SRV_VER_0.0.8#__')
    payload   - all other bytes (serial data) in original order
    remainder - an unfinished '__#...' prefix held back for the next read"""
    commands, payload, pos = [], bytearray(), 0
    while True:
        m = _CMD_RE.search(buf, pos)
        if not m:
            break
        payload += buf[pos:m.start()]
        commands.append(m.group(0))
        pos = m.end()
    tail = buf[pos:]
    start = tail.find(b'__#')
    if start >= 0 and len(tail) - start <= MAX_PENDING_CMD:
        payload += tail[:start]
        remainder = tail[start:]
    else:
        payload += tail
        remainder = b""
    return commands, bytes(payload), remainder

def _make_ssl_context(args):
    ctx = ssl.create_default_context(ssl.Purpose.SERVER_AUTH)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    if args.sec:
        cp, kp = [p.strip() for p in args.sec.split(',')]
        ctx.load_cert_chain(certfile=cp, keyfile=kp)
    return ctx

def _connect_tcp_ssl(args):
    """Open TCP (IPv4/IPv6/DNS) and optional TLS connection. Returns (sock, local_ip, local_port, is_sec, sec_str)."""
    raw_sock = socket.create_connection((args.host, args.port), timeout=CONNECT_TIMEOUT)
    try:
        local_ip, local_port = raw_sock.getsockname()[:2]
        raw_sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        raw_sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    except OSError:
        local_ip, local_port = "0.0.0.0", 0

    if args.secauto or args.sec:
        try:
            sock = _make_ssl_context(args).wrap_socket(raw_sock, server_hostname=args.host)
        except Exception:
            raw_sock.close()
            raise
        is_sec = True
        sec_str = "SSL (C)" if args.sec else "SSL (A)"
    else:
        sock = raw_sock
        is_sec = False
        sec_str = "RAW"

    sock.settimeout(SOCKET_TIMEOUT)
    return sock, local_ip, local_port, is_sec, sec_str

def get_server_info_full_handshake(args):
    """Query the remote SoE server for its version and serial parameters (--ask)."""
    res = {"version": "Unknown", "params": "Unknown", "error": None}
    sock = None
    try:
        sock, _, _, _, _ = _connect_tcp_ssl(args)
        msgs = [f"__#BR_VER_{__CODE_VERSION__}#__".encode()]
        if args.pwd:
            msgs.append(f"__#PWD_{args.pwd}#__".encode())
        msgs += [GETVER_CMD, ASK_CMD]
        sock.sendall(b"".join(msgs))

        buf = b""
        start_t = time.time()
        while time.time() - start_t < ASK_TIMEOUT:
            r, _, _ = select.select([sock], [], [], 0.2)
            if not r and not (isinstance(sock, ssl.SSLSocket) and sock.pending()):
                continue
            data = sock.recv(4096)
            if not data:
                break
            commands, _payload, buf = extract_commands(buf + data)
            for cmd in commands:
                inner = cmd[3:-3]
                if cmd == GETVER_CMD:
                    sock.sendall(f"__#BR_VER_{__CODE_VERSION__}#__".encode())
                elif cmd == GET_KA_TIMEOUT_CMD:
                    sock.sendall(f"__#MY_KA_TIMEOUT_{args.keepalive}#__".encode())
                elif inner.startswith(b'SRV_VER_'):
                    res["version"] = inner[len(b'SRV_VER_'):].decode(errors='replace')
                elif inner.startswith(b'COM_PARAMS_'):
                    res["params"] = inner[len(b'COM_PARAMS_'):].decode(errors='replace').strip()
                elif cmd == BAD_PWD_MSG:
                    res["error"] = "Invalid password."
                elif cmd == SEC_ERROR_MSG:
                    res["error"] = "Security error reported by the server."
                elif cmd == BLOCKED_MSG:
                    res["error"] = "IP address blocked by the server."
            if res["error"] or (res["version"] != "Unknown" and res["params"] != "Unknown"):
                break
        try:
            sock.sendall(DISCONNECT_CMD)
        except OSError:
            pass
    except (OSError, ssl.SSLError) as e:
        res["error"] = str(e)
        if getattr(args, 'debug', False):
            print(f"DEBUG: Ask Error: {e}")
    finally:
        if sock:
            try:
                sock.close()
            except OSError:
                pass
    return res

class SerialBridgeNode:
    def __init__(self, args):
        self.args = args
        self.keep_running = True
        self.exit_code = 0
        self.resize_requested = False
        self.serial_ready = False
        self.awaiting_params = False
        self.net_conn = None
        self.ser_obj = None
        self.vport_master_fd = None
        self.vport_slave_fd = None
        self.vport_slave_name = None
        self.vport_symlink_created = False
        self.pipe_connected = False
        self.pipe_read_pending = False
        self.pipe_connect_pending = False
        self.pipe_overlapped_read = None
        self.pipe_overlapped_write = None
        self.pipe_overlapped_connect = None
        self.pipe_path = None
        self.is_sec = False
        self.sec_mode_str = "RAW"
        self.remote_params = "?? ?? ??"
        self.__SRV_VER__ = "???"
        self.local_ip = "0.0.0.0"
        self.local_port = 0
        self.in_count = 0
        self.out_count = 0
        self.session_start = None
        self.log_buffer = []
        self.transfer_buffer = []
        self.active_window = 0
        self.scroll_offsets = [0, 0]
        self.cols, self.rows = self._get_term_size()
        self.rx_pending = b""
        self.rx_pending_since = 0.0

        self.tm_format = "ascii"
        self.tm_direction = "all"
        self._parse_showtransfer()

        self.log_file_path = self._get_log_filename(args.log, args.logmax)
        self.logdata_file_path = self._get_log_filename(args.logdata, args.logdatamax)

        self.prev_modem_signals = {}
        self.screen_lock = threading.RLock()
        self.file_lock = threading.Lock()
        self._saved_term_settings = None

        signal.signal(signal.SIGINT, self.signal_handler)
        signal.signal(signal.SIGTERM, self.signal_handler)
        if platform.system() != "Windows" and not self.args.notui and not self.args.batch:
            signal.signal(signal.SIGWINCH, self.handle_resize)

    def _use_color(self):
        return bool(self.args.color and not self.args.mono)

    def _port_label(self):
        if self.args.namedpipe:
            return f"PIPE:{self.args.namedpipe}"
        if self.args.vport:
            if self.args.vport != "auto":
                return f"VPORT:{self.args.vport}"
            return f"PTY:{self.vport_slave_name or 'auto'}"
        return self.args.comport

    def _parse_showtransfer(self):
        val = getattr(self.args, 'showtransfer', None)
        if val:
            parts = val.split(',')
            if len(parts) >= 1: self.tm_format = parts[0].lower()
            if len(parts) >= 2: self.tm_direction = parts[1].lower()

    def _get_log_filename(self, arg_val, max_files):
        if not arg_val: return None
        parts = arg_val.split(',')
        fname = parts[0]
        if not os.path.splitext(fname)[1]: fname += ".log"
        if len(parts) > 1 and parts[1].lower() == 'new':
            base, ext = os.path.splitext(fname); counter = 1; new_fname = fname
            while os.path.exists(new_fname):
                new_fname = f"{base}_{counter}{ext}"; counter += 1
            fname = new_fname
        if max_files:
            base, ext = os.path.splitext(fname)
            self._rotate_logs(base, max_files, ext)
        return fname

    def _rotate_logs(self, base_filename, max_files, ext=""):
        if max_files <= 0: return
        pattern = f"{glob.escape(base_filename)}*{glob.escape(ext)}"
        files = sorted(glob.glob(pattern), key=os.path.getmtime)
        while len(files) >= max_files:
            try: os.remove(files[0]); files.pop(0)
            except OSError: break

    def _sanitize_for_tui(self, text):
        """Sanitize text for TUI display to prevent layout breakage."""
        if not isinstance(text, str): return str(text)
        text = re.sub(r'\x1b\[[0-9;?]*[a-zA-Z]', '', text)
        text = text.replace('\n', ' ').replace('\r', '').replace('\t', '    ')
        return ''.join(ch for ch in text if ord(ch) >= 32)

    def _write_to_file(self, filename, data, is_binary=False, max_size_kb=0, max_files=0):
        if not filename: return
        data_len = len(data) if is_binary else len(data.encode('utf-8', errors='replace'))
        with self.file_lock:
            if max_size_kb > 0 and os.path.exists(filename):
                try:
                    cur_size = os.path.getsize(filename)
                    if cur_size > 0 and (cur_size >= max_size_kb * 1024 or cur_size + data_len > max_size_kb * 1024):
                        base, ext = os.path.splitext(filename)
                        self._rotate_logs(base, max_files, ext)
                        timestamp = datetime.datetime.now().strftime('%Y%m%d_%H%M%S_%f')
                        os.replace(filename, f"{base}_{timestamp}{ext}")
                except OSError:
                    pass
            mode = "ab" if is_binary else "a"
            try:
                kwargs = {} if is_binary else {"encoding": "utf-8", "errors": "replace"}
                with open(filename, mode, **kwargs) as f: f.write(data)
            except OSError: pass

    def _get_term_size(self):
        try:
            sz = os.get_terminal_size()
            if sz.columns > 0 and sz.lines > 0:
                return sz.columns, sz.lines
        except OSError:
            pass
        return 80, 24

    def handle_resize(self, signum, frame):
        # Never draw inside a signal handler; the main/kb loop handles it safely.
        self.resize_requested = True

    def refresh_screen(self):
        if self.args.batch or self.args.notui: return
        with self.screen_lock:
            self.cols, self.rows = self._get_term_size()
            sys.stdout.write(Colors.CLEAR_SCR)
            self.update_top_header()
            if self.args.showtransfer:
                self.update_mid_separator()
            self.render_windows()
            self.update_status_line()

    def update_top_header(self):
        if self.args.batch or self.args.notui: return
        with self.screen_lock:
            cols, _ = self._get_term_size()
            cols = max(1, cols)
            hostname = socket.gethostname()[:15]
            use_col = self._use_color()
            sec_color = UiColors._UI_COL_SEC_ if self.is_sec else UiColors._UI_COL_RAW_
            sec_info = f" | {sec_color}{self.sec_mode_str}{Colors.RESET if use_col else ''}"

            total = len(self.log_buffer)
            current = total - self.scroll_offsets[0]
            scroll_info = f" (Lines: {current}/{total})"
            prefix = " ACTIVE -> " if self.active_window == 0 and self.args.showtransfer else " "

            if use_col:
                bg = UiColors._UI_COL_ACTHEAD_ if self.active_window == 0 and self.args.showtransfer else UiColors._UI_COL_BG_STATUSLINE_
                fg = UiColors._UI_COL_FG_STATUSLINE_
                v_col = UiColors._UI_COL_VERSION_
                sec_info_plain = f" | {self.sec_mode_str}"
                header_text_plain = f"{prefix}{__APP_NAME__} ({__CODE_VERSION__}){sec_info_plain} | Running on {hostname}{scroll_info} "
                if len(header_text_plain) > cols:
                    header_text_styled = f"{prefix}{__APP_NAME__} ({v_col}{__CODE_VERSION__}{fg}){sec_info}{bg}{fg}"
                    header_text_plain = f"{prefix}{__APP_NAME__} ({__CODE_VERSION__}){sec_info_plain}"
                else:
                    header_text_styled = f"{prefix}{__APP_NAME__} ({v_col}{__CODE_VERSION__}{fg}){sec_info}{bg}{fg} | Running on {hostname}{scroll_info} "
                full_line = f"{bg}{fg}{header_text_styled.ljust(cols + (len(header_text_styled) - len(header_text_plain)))}{Colors.RESET}"
            else:
                header_text = f"{prefix}{__APP_NAME__} v{__CODE_VERSION__} | {self.sec_mode_str} | Running on {hostname}{scroll_info} "
                full_line = f"{Colors.INVERSE}{header_text[:cols].ljust(cols)}{Colors.RESET}"
            sys.stdout.write(f"\033[s\033[?7l\033[H{full_line}\033[?7h\033[u"); sys.stdout.flush()

    def update_mid_separator(self):
        if self.args.batch or self.args.notui or not self.args.showtransfer: return
        with self.screen_lock:
            cols, rows = self._get_term_size()
            cols = max(1, cols)
            mid = rows // 2
            total = len(self.transfer_buffer)
            current = total - self.scroll_offsets[1]
            scroll_info = f" (Lines: {current}/{total})"
            prefix = " ACTIVE -> " if self.active_window == 1 else " "
            sep_text = f"{prefix}DATA TRANSFER MONITOR ({self.tm_format.upper()}, {self.tm_direction.upper()}){scroll_info}"
            if len(sep_text) > cols: sep_text = sep_text[:cols]

            if self._use_color():
                bg = UiColors._UI_COL_ACTHEAD_ if self.active_window == 1 else Colors.BG_BLUE
                line = f"{bg}{Colors.WHITE}{sep_text.center(cols)}{Colors.RESET}"
            else:
                line = f"{Colors.INVERSE}{sep_text.center(cols)}{Colors.RESET}"
            sys.stdout.write(f"\033[s\033[?7l\033[{mid+1};1H{line}\033[?7h\033[u"); sys.stdout.flush()

    def render_windows(self):
        if self.args.batch or self.args.notui: return
        with self.screen_lock:
            _, rows = self._get_term_size()
            if not self.args.showtransfer:
                self.draw_buffer(self.log_buffer, 2, rows - 2, self.scroll_offsets[0])
            else:
                mid = rows // 2
                self.draw_buffer(self.log_buffer, 2, mid - 1, self.scroll_offsets[0])
                self.draw_buffer(self.transfer_buffer, mid + 2, (rows - 1) - (mid + 2) + 1, self.scroll_offsets[1])

    def draw_buffer(self, buffer, start_row, height, offset):
        if height <= 0: return
        with self.screen_lock:
            cols, _ = self._get_term_size()
            cols = max(1, cols)
            end_idx = len(buffer) - offset
            start_idx = max(0, end_idx - height)
            display_lines = buffer[start_idx:end_idx]

            use_col = self._use_color()
            marker_color = UiColors._UI_COL_LASTLINE_ if use_col else ""
            reset = Colors.RESET if use_col else ""

            sys.stdout.write("\033[?7l")
            for i in range(height):
                current_row = start_row + i
                line_idx = i - (height - len(display_lines))
                sys.stdout.write(f"\033[{current_row};1H{reset}{' ' * cols}\033[{current_row};1H")
                if line_idx >= 0:
                    line = display_lines[line_idx]
                    is_last_visible = (line_idx == len(display_lines) - 1 and offset == 0)
                    prefix = f"{marker_color}>{reset}" if is_last_visible else " "
                    sys.stdout.write(f"{prefix}{line}")
            sys.stdout.write("\033[?7h")
            sys.stdout.flush()

    def signal_handler(self, sig, frame):
        # Only set flags and signal Win32 events; cleanup() closes sockets safely.
        self.keep_running = False
        if getattr(self.args, 'namedpipe', None) is not None and sys.platform == "win32":
            for attr in ('pipe_read_event', 'pipe_event'):
                if hasattr(self, attr):
                    try: win32event.SetEvent(getattr(self, attr))
                    except Exception: pass

    def count_data(self, direction, size):
        if direction == "IN": self.in_count += size
        else: self.out_count += size
        if self.args.count: self.update_status_line()

    def update_status_line(self):
        if self.args.batch or self.args.notui: return
        with self.screen_lock:
            cols, rows = self._get_term_size()
            cols = max(1, cols)

            r_parts = self.remote_params.split()
            r_name, r_speed, r_line = (r_parts[0], r_parts[1], r_parts[2]) if len(r_parts) >= 3 else ("??", "??", "??")
            count_info = f" | IN:{self.in_count} OUT:{self.out_count}" if self.args.count else ""
            port_display = self._port_label()

            sv_ver_str_plain = f"({self.__SRV_VER__})"
            prefix_type_plain = f"SRV {sv_ver_str_plain}"

            if self._use_color():
                bg, fg = UiColors._UI_COL_BG_STATUSLINE_, UiColors._UI_COL_FG_STATUSLINE_
                v_sv_col = UiColors._UI_COL_SRV_VERSION_
                sv_ver_str_styled = f"({v_sv_col}{self.__SRV_VER__}{fg})"
                prefix_type_styled = f"SRV {sv_ver_str_styled}"

                line_text = (f" {prefix_type_styled} | "
                        f"L: {UiColors._UI_COL_LIP_}{self.local_ip}{fg}:{UiColors._UI_COL_LPORT_}{self.local_port}{fg} | "
                        f"R: {UiColors._UI_COL_RIP_}{self.args.host}{fg}:{UiColors._UI_COL_RPORT_}{self.args.port}{fg} | "
                        f"L: {UiColors._UI_COL_SPORTNAME_}{port_display}{fg} {UiColors._UI_COL_SPORTSPEED_}{self.args.baud}{fg} {UiColors._UI_COL_SPORTLINE_}{self.args.line}{fg} | "
                        f"R: {UiColors._UI_COL_RPORTNAME_}{r_name}{fg} {UiColors._UI_COL_RPORTSPEED_}{r_speed}{fg} {UiColors._UI_COL_RPORTLINE_}{r_line}{fg}{count_info} ")
                plain_len_text = (f" {prefix_type_plain} | L: {self.local_ip}:{self.local_port} | "
                                f"R: {self.args.host}:{self.args.port} | L: {port_display} {self.args.baud} {self.args.line} | "
                                f"R: {r_name} {r_speed} {r_line}{count_info} ")

                if len(plain_len_text) > cols:
                    line_text = f" {prefix_type_styled} | L: {port_display} | R: {r_name} {r_speed} {r_line}{count_info} "
                    plain_len_text = f" {prefix_type_plain} | L: {port_display} | R: {r_name} {r_speed} {r_line}{count_info} "
                    if len(plain_len_text) > cols:
                        line_text = f" {prefix_type_styled}{count_info} "
                        plain_len_text = f" {prefix_type_plain}{count_info} "

                full_line = f"{bg}{fg}{line_text.ljust(cols + (len(line_text) - len(plain_len_text)))}{Colors.RESET}"
            else:
                line_text = (f" {prefix_type_plain} | L: {self.local_ip}:{self.local_port} | "
                        f"R: {self.args.host}:{self.args.port} | L: {port_display} {self.args.baud} {self.args.line} | "
                        f"R: {r_name} {r_speed} {r_line}{count_info} ")
                full_line = f"{Colors.INVERSE}{line_text[:cols].ljust(cols)}{Colors.RESET}"
            sys.stdout.write(f"\033[s\033[?7l\033[{rows};1H{full_line}\033[?7h\033[u"); sys.stdout.flush()

    def log(self, msg, color=Colors.CYAN, is_debug=False):
        if is_debug and not self.args.debug: return
        ts = datetime.datetime.now().strftime('%H:%M:%S')
        display_msg = self._sanitize_for_tui(msg)

        if self._use_color():
            c = color; r = Colors.RESET
            t_col = UiColors._UI_COL_TIME_
            debug_tag = f" {Colors.YELLOW}(DEBUG){r}" if is_debug else ""
            line = f"{t_col}{ts}{r}{debug_tag} {c}{display_msg}{r}"
        else:
            debug_tag = " (DEBUG)" if is_debug else ""
            line = f"{ts}{debug_tag} {display_msg}"

        with self.screen_lock:
            self.log_buffer.append(line)
            if len(self.log_buffer) > self.args.logbufferlines: self.log_buffer.pop(0)

            plain_line = f"{ts}{' (DEBUG)' if is_debug else ''} {msg}\n"
            if self.log_file_path:
                self._write_to_file(self.log_file_path, plain_line, max_size_kb=self.args.logsizemax, max_files=self.args.logmax)

            if not self.args.batch:
                if self.args.notui:
                    sys.stdout.write(line + "\n")
                    sys.stdout.flush()
                else:
                    if self.scroll_offsets[0] == 0:
                        self.render_windows()
                        self.update_top_header()
                        self.update_status_line()
                    elif self.args.showtransfer:
                        self.update_mid_separator()

    def log_transfer(self, direction, data):
        if not self.args.showtransfer: return
        if self.tm_direction != "all" and direction.lower() != self.tm_direction: return

        ts = datetime.datetime.now().strftime('%H:%M:%S.%f')[:-3]
        if self.tm_format == "hex":
            msg = f"Data {direction} (hex): {data.hex(' ')}"
        else:
            decoded = data.decode('utf-8', errors='replace')
            msg = f"Data {direction}: {repr(decoded)}"

        display_msg = self._sanitize_for_tui(msg)
        if self._use_color():
            color = UiColors._UI_COL_DIR_IN_ if direction == "IN" else UiColors._UI_COL_DIR_OUT_
            full_msg = f"{ts} {color}[{direction}]{Colors.RESET} {display_msg}"
        else:
            full_msg = f"{ts} [{direction}] {display_msg}"

        with self.screen_lock:
            self.transfer_buffer.append(full_msg)
            if len(self.transfer_buffer) > self.args.transferbufferlines: self.transfer_buffer.pop(0)

            if not self.args.batch:
                if self.args.notui:
                    sys.stdout.write(full_msg + "\n")
                    sys.stdout.flush()
                else:
                    if self.scroll_offsets[1] == 0:
                        self.render_windows()
                    self.update_mid_separator()

    # ------------------------------------------------- keyboard & terminal setup
    def _kb_setup_terminal(self):
        if sys.platform == "win32" or not sys.stdin.isatty():
            return False
        try:
            fd = sys.stdin.fileno()
            self._saved_term_settings = termios.tcgetattr(fd)
            tty.setcbreak(fd)
            atexit.register(self._kb_restore_terminal)
            return True
        except Exception:
            self._saved_term_settings = None
            return False

    def _kb_restore_terminal(self):
        if self._saved_term_settings is not None:
            try:
                termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, self._saved_term_settings)
            except Exception:
                pass
            self._saved_term_settings = None

    def _kb_handler(self):
        if self.args.batch or self.args.notui: return
        def get_key():
            if sys.platform == "win32":
                if msvcrt.kbhit():
                    k = msvcrt.getch()
                    if k == b'\xe0': k += msvcrt.getch()
                    return k
                return None
            else:
                fd = sys.stdin.fileno()
                if select.select([fd], [], [], 0.1)[0]:
                    return os.read(fd, 8)
                return None

        while self.keep_running:
            curr_c, curr_r = self._get_term_size()
            if self.resize_requested or (curr_c, curr_r) != (self.cols, self.rows):
                self.resize_requested = False
                self.refresh_screen()
            try:
                key = get_key()
            except Exception:
                break
            if not key:
                time.sleep(0.05)
                continue
            if key in (b'\t', b'\x09') and self.args.showtransfer:
                self.active_window = 1 - self.active_window
                self.refresh_screen()
            elif key in (b'\xe0H', b'\x1b[A'):
                idx = self.active_window
                buf_len = len(self.log_buffer if idx == 0 else self.transfer_buffer)
                self.scroll_offsets[idx] = min(self.scroll_offsets[idx] + 1, max(0, buf_len - 1))
                self.render_windows(); self.update_top_header(); self.update_mid_separator(); self.update_status_line()
            elif key in (b'\xe0P', b'\x1b[B'):
                idx = self.active_window
                self.scroll_offsets[idx] = max(0, self.scroll_offsets[idx] - 1)
                self.render_windows(); self.update_top_header(); self.update_mid_separator(); self.update_status_line()
            elif key == b'\x03':
                self.signal_handler(None, None)

    # ---------------------------------------------- local port / pipe / vport I/O
    def _open_local_interface(self):
        if self.args.namedpipe:
            if sys.platform != "win32":
                raise RuntimeError("--namedpipe is only supported on Windows")
            if not WIN32_AVAILABLE:
                raise RuntimeError("--namedpipe requires pywin32 (pip install pywin32)")
            pipe_name = self.args.namedpipe
            pipe_path = pipe_name if pipe_name.startswith("\\\\.\\pipe\\") else f"\\\\.\\pipe\\{pipe_name}"
            self.pipe_path = pipe_path
            self.log(f"Creating named pipe {pipe_path}...", UiColors._UI_COL_INFO_)
            self.ser_obj = win32pipe.CreateNamedPipe(
                pipe_path,
                win32pipe.PIPE_ACCESS_DUPLEX | win32file.FILE_FLAG_OVERLAPPED,
                win32pipe.PIPE_TYPE_BYTE | win32pipe.PIPE_READMODE_BYTE,
                1, 65536, 65536, 0, None
            )
            self.pipe_overlapped_read = pywintypes.OVERLAPPED()
            self.pipe_overlapped_read.hEvent = win32event.CreateEvent(None, 1, 0, None)
            self.pipe_overlapped_write = pywintypes.OVERLAPPED()
            self.pipe_overlapped_write.hEvent = win32event.CreateEvent(None, 1, 0, None)
            self.pipe_overlapped_connect = pywintypes.OVERLAPPED()
            self.pipe_overlapped_connect.hEvent = win32event.CreateEvent(None, 1, 0, None)
            self.log(f"Named pipe {pipe_path} created. Waiting for connection...", UiColors._UI_COL_INFO_)
            return

        if self.args.vport:
            if sys.platform == "win32":
                raise RuntimeError("--vport is only supported on Linux/POSIX")
            master_fd, slave_fd = pty.openpty()
            try:
                tty.setraw(slave_fd)
                # Keep master non-blocking so an unopened slave buffer never stalls the bridge.
                flags = fcntl.fcntl(master_fd, fcntl.F_GETFL)
                fcntl.fcntl(master_fd, fcntl.F_SETFL, flags | os.O_NONBLOCK)
                slave_name = os.ttyname(slave_fd)
                self.vport_master_fd = master_fd
                self.vport_slave_fd = slave_fd
                self.vport_slave_name = slave_name

                if self.args.vport != "auto":
                    link_path = self.args.vport
                    if os.path.lexists(link_path):
                        if os.path.islink(link_path):
                            os.unlink(link_path)
                        else:
                            raise FileExistsError(f"Path already exists and is not a symlink: {link_path}")
                    os.symlink(slave_name, link_path)
                    self.vport_symlink_created = True
                    self.log(f"Virtual serial port ready: {link_path} -> {slave_name}", UiColors._UI_COL_OK_)
                else:
                    self.log(f"Virtual serial port ready: {slave_name}", UiColors._UI_COL_OK_)
            except Exception:
                for fd in (master_fd, slave_fd):
                    try: os.close(fd)
                    except OSError: pass
                self.vport_master_fd = None
                self.vport_slave_fd = None
                raise
            return

        bytesize = {'5': serial.FIVEBITS, '6': serial.SIXBITS, '7': serial.SEVENBITS, '8': serial.EIGHTBITS}[self.args.line[0]]
        parity = {'N': serial.PARITY_NONE, 'O': serial.PARITY_ODD, 'E': serial.PARITY_EVEN,
                  'M': serial.PARITY_MARK, 'S': serial.PARITY_SPACE}[self.args.line[1].upper()]
        stopbits = {'1': serial.STOPBITS_ONE, '2': serial.STOPBITS_TWO}[self.args.line[2]]
        flow = self.args.line[3].upper()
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
            write_timeout=5
        )
        self.log(f"Serial {self.args.comport} ({self.args.baud} {self.args.line}) opened.", UiColors._UI_COL_OK_)

    def _write_vport(self, data):
        """Write data from the server to the PTY master without hanging if no reader is attached."""
        view = memoryview(data)
        sent = 0
        deadline = time.time() + 0.1
        while sent < len(view):
            try:
                n = os.write(self.vport_master_fd, view[sent:])
                if n <= 0:
                    break
                sent += n
            except BlockingIOError:
                remaining = deadline - time.time()
                if remaining <= 0:
                    if self.args.debug:
                        self.log("DEBUG: Virtual port buffer full (no reader attached?)", UiColors._UI_COL_ERR_, is_debug=True)
                    break
                select.select([], [self.vport_master_fd], [], min(0.02, remaining))
            except OSError as e:
                self.log(f"Virtual port write error: {e}", UiColors._UI_COL_ERR_)
                self.exit_code = 1
                self.keep_running = False
                break
        return sent > 0

    def _write_local(self, data):
        """Forward payload received from the server to the local serial port / vport / pipe."""
        if not data:
            return
        wrote = False
        if self.args.namedpipe:
            if self.pipe_connected:
                try:
                    win32event.ResetEvent(self.pipe_overlapped_write.hEvent)
                    hr, _ = win32file.WriteFile(self.ser_obj, data, self.pipe_overlapped_write)
                    if hr == winerror.ERROR_IO_PENDING:
                        win32file.GetOverlappedResult(self.ser_obj, self.pipe_overlapped_write, True)
                    wrote = True
                except pywintypes.error as e:
                    if e.winerror == winerror.ERROR_IO_PENDING:
                        try:
                            win32file.GetOverlappedResult(self.ser_obj, self.pipe_overlapped_write, True)
                            wrote = True
                        except pywintypes.error as e2:
                            if e2.winerror in (winerror.ERROR_NO_DATA, winerror.ERROR_BROKEN_PIPE, winerror.ERROR_PIPE_NOT_CONNECTED):
                                self._handle_win32_pipe_disconnect()
                            else:
                                self.log(f"Pipe write error: {e2}", UiColors._UI_COL_ERR_)
                    elif e.winerror in (winerror.ERROR_NO_DATA, winerror.ERROR_BROKEN_PIPE, winerror.ERROR_PIPE_NOT_CONNECTED):
                        self._handle_win32_pipe_disconnect()
                    else:
                        self.log(f"Pipe write error: {e}", UiColors._UI_COL_ERR_)
        elif self.vport_master_fd is not None:
            wrote = self._write_vport(data)
        elif self.ser_obj:
            try:
                self.ser_obj.write(data)
                wrote = True
            except Exception as e:
                self.log(f"Serial write error: {e}", UiColors._UI_COL_ERR_)
                self.exit_code = 1
                self.keep_running = False

        if wrote:
            self.count_data("OUT", len(data))
            self.log_transfer("OUT", data)
            if self.logdata_file_path:
                self._write_to_file(self.logdata_file_path, data, is_binary=True,
                                    max_size_kb=self.args.logdatasizemax, max_files=self.args.logdatamax)

    def _forward_from_local(self, s_data):
        if not s_data:
            return
        try:
            self.net_conn.sendall(s_data)
        except (OSError, ssl.SSLError) as e:
            if self.keep_running:
                self.log(f"Connection lost while sending: {e}", UiColors._UI_COL_ERR_)
                self.exit_code = 1
                self.keep_running = False
            return
        self.count_data("IN", len(s_data))
        self.log_transfer("IN", s_data)
        if self.logdata_file_path:
            self._write_to_file(self.logdata_file_path, s_data, is_binary=True,
                                max_size_kb=self.args.logdatasizemax, max_files=self.args.logdatamax)

    def _poll_windows_named_pipe(self):
        if not self.pipe_connected and not self.pipe_connect_pending:
            try:
                win32event.ResetEvent(self.pipe_overlapped_connect.hEvent)
                rc = win32pipe.ConnectNamedPipe(self.ser_obj, self.pipe_overlapped_connect)
                if rc == 0:
                    self.pipe_connected = True
                    self.pipe_connect_pending = False
                    self.log(f"Client connected to {self.pipe_path}", UiColors._UI_COL_OK_)
                else:
                    self.pipe_connect_pending = True
            except pywintypes.error as e:
                if e.winerror == winerror.ERROR_IO_PENDING:
                    self.pipe_connect_pending = True
                elif e.winerror == winerror.ERROR_PIPE_CONNECTED:
                    self.pipe_connected = True
                    self.pipe_connect_pending = False
                    self.log(f"Client connected to {self.pipe_path}", UiColors._UI_COL_OK_)
                else:
                    self.log(f"DEBUG: ConnectNamedPipe error winerror={e.winerror}", UiColors._UI_COL_ERR_, is_debug=True)

        if self.pipe_connect_pending:
            if win32event.WaitForSingleObject(self.pipe_overlapped_connect.hEvent, 0) == win32event.WAIT_OBJECT_0:
                self.pipe_connected = True
                self.pipe_connect_pending = False
                self.log(f"Client connected to {self.pipe_path}", UiColors._UI_COL_OK_)
                self.log("DEBUG: Terminal client line status: CONNECTED", UiColors._UI_COL_INFO_, is_debug=True)

        if self.pipe_connected:
            try:
                if self.pipe_read_pending:
                    if win32event.WaitForSingleObject(self.pipe_overlapped_read.hEvent, 0) == win32event.WAIT_OBJECT_0:
                        try:
                            n_bytes = win32file.GetOverlappedResult(self.ser_obj, self.pipe_overlapped_read, False)
                            if n_bytes > 0:
                                self._forward_from_local(bytes(self.pipe_read_buffer[:n_bytes]))
                            self.pipe_read_pending = False
                        except pywintypes.error as e:
                            if e.winerror in (winerror.ERROR_BROKEN_PIPE, winerror.ERROR_PIPE_NOT_CONNECTED):
                                self._handle_win32_pipe_disconnect()
                            else:
                                self.pipe_read_pending = False

                if self.pipe_connected and not self.pipe_read_pending:
                    self.pipe_read_buffer = win32file.AllocateReadBuffer(4096)
                    try:
                        win32event.ResetEvent(self.pipe_overlapped_read.hEvent)
                        hr, _ = win32file.ReadFile(self.ser_obj, self.pipe_read_buffer, self.pipe_overlapped_read)
                        if hr == 0:
                            n_bytes = win32file.GetOverlappedResult(self.ser_obj, self.pipe_overlapped_read, False)
                            if n_bytes > 0:
                                self._forward_from_local(bytes(self.pipe_read_buffer[:n_bytes]))
                            self.pipe_read_pending = False
                        else:
                            self.pipe_read_pending = True
                    except pywintypes.error as e:
                        if e.winerror == winerror.ERROR_IO_PENDING:
                            self.pipe_read_pending = True
                        elif e.winerror in (winerror.ERROR_BROKEN_PIPE, winerror.ERROR_PIPE_NOT_CONNECTED):
                            self._handle_win32_pipe_disconnect()
                        else:
                            self.log(f"DEBUG: ReadFile error winerror={e.winerror} msg={e}", UiColors._UI_COL_ERR_, is_debug=True)
            except Exception as e:
                if self.args.debug:
                    self.log(f"DEBUG: Pipe read error: {e}", UiColors._UI_COL_ERR_, is_debug=True)

    def _handle_win32_pipe_disconnect(self):
        self.pipe_connected = False
        self.pipe_read_pending = False
        self.pipe_connect_pending = False
        self.log("Client disconnected.", UiColors._UI_COL_INFO_)
        self.log("DEBUG: Terminal client line status: DISCONNECTED", UiColors._UI_COL_ERR_, is_debug=True)
        try:
            win32pipe.DisconnectNamedPipe(self.ser_obj)
        except Exception:
            pass

    def _check_modem_signals(self):
        if not self.args.debug or not self.ser_obj or not self.ser_obj.is_open:
            return
        try:
            curr_signals = {'DSR': self.ser_obj.dsr, 'CD': self.ser_obj.cd, 'CTS': self.ser_obj.cts}
            if self.prev_modem_signals and self.prev_modem_signals != curr_signals:
                changes = [f"{k} {'HIGH' if v else 'LOW'}"
                           for k, v in curr_signals.items()
                           if self.prev_modem_signals.get(k) != v]
                if changes:
                    self.log(f"DEBUG: Serial Port Status Changed: {', '.join(changes)}", UiColors._UI_COL_INFO_, is_debug=True)
            self.prev_modem_signals = curr_signals
        except Exception:
            pass

    # ----------------------------------------------------------- protocol input
    def _send_local_params(self):
        msg = f"__#COM_PARAMS_{self._port_label()} {self.args.baud} {self.args.line}#__".encode()
        self.net_conn.sendall(msg)

    def _handle_command(self, cmd):
        """Handle one protocol command from the server. Returns True if session must end."""
        inner = cmd[3:-3]
        if cmd == DISCONNECT_CMD:
            self.log("SRV-->BR: Disconnect signal received.", UiColors._UI_COL_ERR_)
            return True
        if cmd == BAD_PWD_MSG:
            self.log("Error: Server rejected authorization password.", UiColors._UI_COL_ERR_)
            self.exit_code = 1
            return True
        if cmd == SEC_ERROR_MSG:
            self.log("Error: Security error reported by the server.", UiColors._UI_COL_ERR_)
            self.exit_code = 1
            return True
        if cmd == BLOCKED_MSG:
            self.log("Error: IP address blocked by the server.", UiColors._UI_COL_ERR_)
            self.exit_code = 1
            return True
        if cmd == KEEPALIVE_CMD:
            self.log("DEBUG: RX KEEPALIVE", is_debug=True)
        elif cmd == GETVER_CMD:
            self.log("DEBUG: RX GETVER", is_debug=True)
            self.net_conn.sendall(f"__#BR_VER_{__CODE_VERSION__}#__".encode())
        elif cmd == GET_KA_TIMEOUT_CMD:
            self.log("DEBUG: RX GET_KA_TIMEOUT", is_debug=True)
            self.net_conn.sendall(f"__#MY_KA_TIMEOUT_{self.args.keepalive}#__".encode())
        elif cmd == ASK_CMD:
            self.log("DEBUG: RX ASK_CMD", is_debug=True)
            self._send_local_params()
        elif inner.startswith(b'SRV_VER_'):
            self.__SRV_VER__ = inner[len(b'SRV_VER_'):].decode(errors='replace')
            self.log(f"Server version identified: {self.__SRV_VER__}", UiColors._UI_COL_OK_)
            self._send_local_params()
            if not self.args.notui and not self.args.batch:
                self.update_status_line()
        elif inner.startswith(b'MY_KA_TIMEOUT_'):
            try:
                srv_ka = int(inner[len(b'MY_KA_TIMEOUT_'):].decode(errors='replace'))
                if srv_ka == 0 or srv_ka > self.args.keepalive:
                    self.log(f"SRV-->BR: KeepAlive {srv_ka}s - OK", UiColors._UI_COL_OK_)
                else:
                    self.log(f"SRV-->BR: KeepAlive {srv_ka}s - RISK", UiColors._UI_COL_ERR_)
            except ValueError:
                pass
        elif inner.startswith(b'COM_PARAMS_'):
            self.remote_params = inner[len(b'COM_PARAMS_'):].decode(errors='replace').strip()
            self.log(f"DEBUG: RX COM_PARAMS: {self.remote_params}", is_debug=True)
            self.log(f"SRV-->BR: Remote Params: {self.remote_params}", UiColors._UI_COL_OK_)
            self.serial_ready = True
            self.awaiting_params = False
            if not self.args.notui and not self.args.batch:
                self.update_status_line()
        else:
            self.log(f"DEBUG: Ignoring unknown protocol command {cmd!r}", is_debug=True)
        return False

    def _on_network_data(self):
        try:
            data = self.net_conn.recv(16384)
        except (socket.timeout, ssl.SSLWantReadError, ssl.SSLWantWriteError):
            return
        except OSError as e:
            if self.keep_running:
                self.log(f"Connection lost: {e}", UiColors._UI_COL_ERR_)
                self.exit_code = 1
            self.keep_running = False
            return

        if not data:
            self.log("Server disconnected.", UiColors._UI_COL_INFO_)
            self.keep_running = False
            return

        commands, payload, self.rx_pending = extract_commands(self.rx_pending + data)
        if self.rx_pending:
            self.rx_pending_since = time.time()

        for cmd in commands:
            try:
                if self._handle_command(cmd):
                    self.keep_running = False
                    return
            except (OSError, ssl.SSLError) as e:
                if self.keep_running:
                    self.log(f"Connection lost during handshake: {e}", UiColors._UI_COL_ERR_)
                    self.exit_code = 1
                self.keep_running = False
                return

        if payload and self.serial_ready:
            self._write_local(payload)

    def _flush_stale_pending(self):
        if self.rx_pending and time.time() - self.rx_pending_since > 0.5:
            payload, self.rx_pending = self.rx_pending, b""
            if self.serial_ready:
                self._write_local(payload)

    # ------------------------------------------------------------------ main run
    def run(self):
        if not self.args.notui and not self.args.batch:
            self.refresh_screen()
            if sys.platform == "win32" or self._kb_setup_terminal():
                threading.Thread(target=self._kb_handler, daemon=True).start()

        self.log("Bridge is starting...", UiColors._UI_COL_INFO_)

        try:
            self._open_local_interface()
        except KeyboardInterrupt:
            self.keep_running = False
            self.cleanup()
            return 0
        except Exception as e:
            self.log(f"Port Error: {e}", UiColors._UI_COL_ERR_)
            self.exit_code = 1
            self.cleanup()
            return 1

        try:
            self.net_conn, self.local_ip, self.local_port, self.is_sec, self.sec_mode_str = _connect_tcp_ssl(self.args)
            self.session_start = time.time()
            self.serial_ready = True
            if not self.args.notui and not self.args.batch:
                self.update_top_header()
                self.update_status_line()
            self.log(f"Connected to {self.args.host}:{self.args.port}.", UiColors._UI_COL_OK_)
        except Exception as e:
            self.log(f"Net Error: {e}", UiColors._UI_COL_ERR_)
            self.exit_code = 1
            self.cleanup()
            return 1

        try:
            msgs = [f"__#BR_VER_{__CODE_VERSION__}#__".encode()]
            if self.args.pwd:
                msgs.append(f"__#PWD_{self.args.pwd}#__".encode())
            msgs += [GETVER_CMD, GET_KA_TIMEOUT_CMD, ASK_CMD]
            self.awaiting_params = True
            self.net_conn.sendall(b"".join(msgs))
        except (OSError, ssl.SSLError) as e:
            self.log(f"Handshake send failed: {e}", UiColors._UI_COL_ERR_)
            self.exit_code = 1
            self.cleanup()
            return 1

        next_keepalive = time.time() + self.args.keepalive if self.args.keepalive > 0 else None
        is_win = (sys.platform == "win32")
        ser_fd = None
        if not is_win:
            if self.vport_master_fd is not None:
                ser_fd = self.vport_master_fd
            elif self.ser_obj is not None:
                try:
                    ser_fd = self.ser_obj.fileno()
                except Exception:
                    ser_fd = None

        try:
            while self.keep_running:
                if is_win and not self.args.notui and not self.args.batch:
                    curr_c, curr_r = self._get_term_size()
                    if (curr_c, curr_r) != (self.cols, self.rows):
                        self.refresh_screen()

                if isinstance(self.net_conn, ssl.SSLSocket) and self.net_conn.pending() > 0:
                    readable = [self.net_conn]
                else:
                    watch = [self.net_conn]
                    if ser_fd is not None:
                        watch.append(ser_fd)
                    timeout = 0.01 if self.args.namedpipe or (ser_fd is None and self.ser_obj) else 0.05
                    try:
                        readable = select.select(watch, [], [], timeout)[0]
                    except (OSError, ValueError):
                        if self.keep_running:
                            self.log("Socket/port closed unexpectedly.", UiColors._UI_COL_ERR_)
                            self.exit_code = 1
                        break

                if self.net_conn in readable and self.keep_running:
                    self._on_network_data()

                if self.keep_running:
                    if self.args.namedpipe:
                        self._poll_windows_named_pipe()
                    elif self.vport_master_fd is not None and self.vport_master_fd in readable:
                        try:
                            s_data = os.read(self.vport_master_fd, 4096)
                            if s_data:
                                self._forward_from_local(s_data)
                        except BlockingIOError:
                            pass
                        except OSError as e:
                            if self.keep_running:
                                self.log(f"Virtual port read error: {e}", UiColors._UI_COL_ERR_)
                                self.exit_code = 1
                            break
                    elif self.ser_obj is not None:
                        if (ser_fd is not None and ser_fd in readable) or (ser_fd is None and self.ser_obj.in_waiting > 0):
                            try:
                                waiting = self.ser_obj.in_waiting
                                s_data = self.ser_obj.read(max(1, waiting))
                                if s_data:
                                    self._forward_from_local(s_data)
                            except Exception as e:
                                if self.keep_running:
                                    self.log(f"Serial read error: {e}", UiColors._UI_COL_ERR_)
                                    self.exit_code = 1
                                break
                        self._check_modem_signals()

                now = time.time()
                if self.keep_running and next_keepalive is not None and now >= next_keepalive:
                    try:
                        self.net_conn.sendall(KEEPALIVE_CMD)
                        next_keepalive = now + self.args.keepalive
                    except (OSError, ssl.SSLError) as e:
                        if self.keep_running:
                            self.log(f"Keepalive send failed: {e}", UiColors._UI_COL_ERR_)
                            self.exit_code = 1
                        break

                if self.keep_running:
                    self._flush_stale_pending()
        except KeyboardInterrupt:
            self.keep_running = False
        finally:
            self.cleanup()
        return self.exit_code

    def cleanup(self):
        self._kb_restore_terminal()
        if not self.args.notui and not self.args.batch:
            _, rows = self._get_term_size()
            sys.stdout.write(f"\033[0m\033[{rows};1H\n")
            sys.stdout.flush()

        use_named_pipe = getattr(self.args, 'namedpipe', None) is not None
        try:
            if use_named_pipe and sys.platform == "win32":
                for attr in ('pipe_overlapped_connect', 'pipe_overlapped_read', 'pipe_overlapped_write'):
                    ov = getattr(self, attr, None)
                    if ov and getattr(ov, 'hEvent', None):
                        try: win32file.CloseHandle(ov.hEvent)
                        except Exception: pass
            if self.vport_symlink_created and self.args.vport and os.path.islink(self.args.vport):
                try: os.unlink(self.args.vport)
                except OSError: pass
            for fd_attr in ('vport_master_fd', 'vport_slave_fd'):
                fd = getattr(self, fd_attr, None)
                if fd is not None:
                    try: os.close(fd)
                    except OSError: pass
                    setattr(self, fd_attr, None)
            if self.ser_obj:
                if use_named_pipe and sys.platform == "win32":
                    try: win32file.CloseHandle(self.ser_obj)
                    except Exception: pass
                else:
                    try: self.ser_obj.close()
                    except Exception: pass
                self.ser_obj = None
            if self.net_conn:
                try:
                    self.net_conn.sendall(DISCONNECT_CMD)
                except Exception:
                    pass
                try:
                    self.net_conn.close()
                except Exception:
                    pass
                self.net_conn = None
        except Exception:
            pass

        if not self.args.batch:
            dur = f"{int(time.time() - self.session_start)}s" if self.session_start else "N/A"
            summary = (f"\n---=== Summary ===---\n{__APP_NAME__}\nBR -> SRV ended.\n"
                       f"L: {self.local_ip}:{self.local_port} -> R: {self.args.host}:{self.args.port}\n"
                       f"Data Transmitted IN:{self.in_count}, OUT:{self.out_count}\nDuration: {dur}\n")
            sys.stdout.write(summary); sys.stdout.flush()

# ------------------------------------------------------------------ configuration
class FriendlyArgumentParser(argparse.ArgumentParser):
    """ArgumentParser reporting errors as short '[ERROR] ...' messages (exit code 1)."""
    def error(self, message):
        if message.startswith("unrecognized arguments:"):
            print(f"[ERROR] Unrecognized option: {message.split(':', 1)[1].strip()}")
        else:
            print(f"[ERROR] Invalid command line argument: {message}")
        print("Use: --help for full help or -h for usage summary")
        sys.exit(1)

def _strip_inline_comment(val):
    """Remove an inline comment ('  # text') while preserving '#' inside values."""
    return re.split(r'\s+#', val, maxsplit=1)[0].strip()

def _find_config_file(explicit_path):
    """Lookup order: --cfgfile, /etc/soe/soebridge.conf, ./soebridge.conf."""
    if explicit_path:
        if not os.path.isfile(explicit_path):
            print(f"[ERROR] Configuration file not found: {explicit_path}")
            sys.exit(1)
        return explicit_path
    for candidate in ("/etc/soe/soebridge.conf", os.path.join(os.getcwd(), "soebridge.conf")):
        if os.path.isfile(candidate):
            return candidate
    return None

def validate_args(args):
    is_ask = getattr(args, 'ask', False)
    is_namedpipe = getattr(args, 'namedpipe', None) is not None
    has_comport = getattr(args, 'comport', None) is not None
    has_vport = getattr(args, 'vport', None) is not None

    if not args.host:
        print("[ERROR] Host is mandatory. Use: -H HOST")
        return False
    if not args.port:
        print("[ERROR] Port is mandatory. Use: -p PORT")
        return False
    if not isinstance(args.port, int) or isinstance(args.port, bool) or not (1 <= args.port <= 65535):
        print(f"[ERROR] Invalid port: {args.port}. Must be 1-65535")
        return False

    selected_ifaces = sum((has_comport, is_namedpipe, has_vport))
    if not is_ask and selected_ifaces == 0:
        print("[ERROR] One of --comport, --vport, or --namedpipe must be specified")
        return False
    if selected_ifaces > 1:
        print("[ERROR] --comport, --vport, and --namedpipe are mutually exclusive. Choose only one")
        return False

    if is_namedpipe and sys.platform != "win32":
        print("[ERROR] --namedpipe is only on Windows. Use --comport or --vport on Linux/POSIX")
        return False
    if is_namedpipe and sys.platform == "win32" and not WIN32_AVAILABLE:
        print("[ERROR] --namedpipe requires pywin32. Run: pip install pywin32")
        return False
    if has_vport:
        if sys.platform == "win32":
            print("[ERROR] --vport is only available on Linux/POSIX. Use --comport or --namedpipe on Windows")
            return False
        if args.vport != "auto":
            parent = os.path.dirname(args.vport)
            if parent and not os.path.isdir(parent):
                print(f"[ERROR] Directory for --vport symlink does not exist: {parent}")
                return False

    if args.secauto and args.sec:
        print("[ERROR] Cannot use both --secauto and --sec. Choose one SSL method")
        return False
    if args.sec:
        parts = [p.strip() for p in args.sec.split(',')]
        if len(parts) != 2 or not all(parts):
            print(f"[ERROR] Invalid --sec value: {args.sec!r}. Expected format: CERT_FILE,KEY_FILE")
            return False
        for sec_file in parts:
            if not os.path.isfile(sec_file):
                print(f"[ERROR] SSL file not found: {sec_file}")
                return False

    if not isinstance(args.baud, int) or isinstance(args.baud, bool) or not (50 <= args.baud <= 4000000):
        print(f"[ERROR] Invalid baud rate: {args.baud}. Must be an integer between 50 and 4000000")
        return False

    if not isinstance(args.line, str) or len(args.line) != 4:
        print(f"[ERROR] Invalid line format: {args.line}. Must be 4 chars (e.g., 8N1N)")
        return False
    args.line = args.line.upper()

    if args.line[0] not in ('5', '6', '7', '8'):
        print(f"[ERROR] Invalid data bits: {args.line[0]}. Must be 5-8")
        return False
    if args.line[1] not in ('N', 'O', 'E', 'M', 'S'):
        print(f"[ERROR] Invalid parity: {args.line[1]}. Must be N/O/E/M/S")
        return False
    if args.line[2] not in ('1', '2'):
        print(f"[ERROR] Invalid stop bits: {args.line[2]}. Must be 1 or 2")
        return False
    if args.line[3] not in ('N', 'X', 'H', 'R', 'D'):
        print(f"[ERROR] Invalid flow control: {args.line[3]}. Must be N/X/H/R/D")
        return False

    if not isinstance(args.keepalive, int) or isinstance(args.keepalive, bool) or args.keepalive < 0:
        print(f"[ERROR] Invalid keepalive: {args.keepalive}. Must be 0 or positive")
        return False

    for name, val in (('logmax', args.logmax), ('logsizemax', args.logsizemax),
                      ('logdatamax', args.logdatamax), ('logdatasizemax', args.logdatasizemax)):
        if not isinstance(val, int) or isinstance(val, bool) or val < 1:
            print(f"[ERROR] Invalid {name}: {val}. Must be >= 1")
            return False

    for opt_name, log_spec in (('--log', args.log), ('--logdata', args.logdata)):
        if log_spec:
            log_dir = os.path.dirname(log_spec.split(',')[0])
            if log_dir and not os.path.isdir(log_dir):
                print(f"[ERROR] Directory for {opt_name} does not exist: {log_dir}")
                return False

    if not isinstance(args.logbufferlines, int) or args.logbufferlines < 10:
        print(f"[ERROR] Invalid logbufferlines: {args.logbufferlines}. Must be >= 10")
        return False
    if not isinstance(args.transferbufferlines, int) or args.transferbufferlines < 10:
        print(f"[ERROR] Invalid transferbufferlines: {args.transferbufferlines}. Must be >= 10")
        return False

    if args.showtransfer:
        parts = args.showtransfer.split(',')
        if len(parts) > 0 and parts[0].lower() not in ('ascii', 'hex'):
            print(f"[ERROR] Invalid showtransfer format: {parts[0]}. Must be ascii or hex")
            return False
        if len(parts) > 1 and parts[1].lower() not in ('in', 'out', 'all'):
            print(f"[ERROR] Invalid showtransfer direction: {parts[1]}. Must be in/out/all")
            return False

    return True

def load_hierarchical_config():
    config = DEFAULT_CONFIG.copy()
    temp_parser = FriendlyArgumentParser(add_help=False, allow_abbrev=False)
    temp_parser.add_argument("--cfgfile")
    temp_args, _ = temp_parser.parse_known_args()
    found_cfg = _find_config_file(temp_args.cfgfile)
    config['cfgfile'] = found_cfg

    if found_cfg:
        cp = configparser.ConfigParser(interpolation=None, default_section="__CFG_NONE__")
        try:
            with open(found_cfg, 'r', encoding='utf-8') as f:
                file_content = f.read()
            try:
                cp.read_string(file_content)
            except configparser.MissingSectionHeaderError:
                cp = configparser.ConfigParser(interpolation=None, default_section="__CFG_NONE__")
                cp.read_string('[DEFAULT]\n' + file_content)

            int_keys = {'port', 'baud', 'keepalive', 'logmax', 'logsizemax',
                        'logdatamax', 'logdatasizemax', 'logbufferlines', 'transferbufferlines'}
            sections_proxies = []
            if 'DEFAULT' in cp:
                sections_proxies.append(cp['DEFAULT'])
            for sec_name in cp.sections():
                if sec_name.upper() in ('DEFAULT', 'COLORS'): continue
                sections_proxies.append(cp[sec_name])

            valid_cfg_keys = {k.lower() for k in config if k not in ('cfgfile', 'h', 'help', 'version')}
            seen_unknown = set()
            for section_data in sections_proxies:
                for k in section_data:
                    if k.lower() not in valid_cfg_keys and k.lower() not in seen_unknown:
                        seen_unknown.add(k.lower())
                        print(f"[WARNING] {found_cfg}: unknown option '{k}' (ignored)")
                for key in config:
                    if key in ('cfgfile', 'h', 'help', 'version'): continue
                    for k in section_data:
                        if k.lower() == key.lower():
                            val = _strip_inline_comment(section_data[k])
                            if key in int_keys:
                                try: config[key] = int(val)
                                except ValueError: print(f"[WARNING] {found_cfg}: invalid integer for '{k}': {val!r} (ignored)")
                            elif isinstance(DEFAULT_CONFIG[key], bool):
                                v_lower = val.lower()
                                if v_lower in ('true', '1', 'yes', 'on'): config[key] = True
                                elif v_lower in ('false', '0', 'no', 'off'): config[key] = False
                                else: print(f"[WARNING] {found_cfg}: invalid boolean for '{k}': {val!r} (ignored)")
                            else:
                                config[key] = val if val != '' else None
                            break

            if 'COLORS' in cp:
                for key in cp['COLORS']:
                    col_val_name = _strip_inline_comment(cp['COLORS'][key])
                    attr_name = f"_UI_COL_{key.upper()}_"
                    col_code = Colors.get_by_name(col_val_name)
                    if not hasattr(UiColors, attr_name):
                        print(f"[WARNING] {found_cfg}: unknown color element '{key}' (ignored)")
                    elif col_code is None:
                        print(f"[WARNING] {found_cfg}: unknown color '{col_val_name}' for '{key}' (ignored)")
                    else:
                        setattr(UiColors, attr_name, col_code)
        except (configparser.Error, OSError, UnicodeDecodeError) as e:
            print(f"[ERROR] Cannot read configuration file {found_cfg}: {e}")
            sys.exit(1)

    parser = FriendlyArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument("-H", "--host")
    parser.add_argument("-p", "--port", type=int)
    parser.add_argument("--comport")
    parser.add_argument("--namedpipe")
    parser.add_argument("--vport", nargs='?', const="auto", default=None)
    parser.add_argument("--baud", type=int)
    parser.add_argument("--line")
    parser.add_argument("--keepalive", type=int)
    parser.add_argument("--secauto", action="store_true", default=None)
    parser.add_argument("--sec")
    parser.add_argument("--pwd")
    parser.add_argument("--log")
    parser.add_argument("--logmax", type=int)
    parser.add_argument("--logsizemax", type=int)
    parser.add_argument("--logdata")
    parser.add_argument("--logdatamax", type=int)
    parser.add_argument("--logdatasizemax", type=int)
    parser.add_argument("--logbufferlines", type=int)
    parser.add_argument("--transferbufferlines", type=int)
    parser.add_argument("--color", action="store_true", default=None)
    parser.add_argument("--mono", action="store_true", default=None)
    parser.add_argument("--count", action="store_true", default=None)
    parser.add_argument("--debug", action="store_true", default=None)
    parser.add_argument("--showtransfer", nargs='?', const="ascii,all", default=None)
    parser.add_argument("--version", action="store_true", default=False)
    parser.add_argument("-h", action="store_true", default=False)
    parser.add_argument("--help", action="store_true", default=False)
    parser.add_argument("--ask", action="store_true", default=None)
    parser.add_argument("--cfgfile")
    parser.add_argument("--notui", action="store_true", default=None)
    parser.add_argument("-b", "--batch", action="store_true", default=None)

    cli_args = parser.parse_args()

    cli_ifaces = sum(x is not None for x in (cli_args.comport, cli_args.namedpipe, cli_args.vport))
    if cli_ifaces > 1:
        print("[ERROR] --comport, --vport, and --namedpipe are mutually exclusive. Choose only one")
        sys.exit(1)
    if cli_args.secauto and cli_args.sec is not None:
        print("[ERROR] Cannot use both --secauto and --sec. Choose one SSL method")
        sys.exit(1)

    for key, value in vars(cli_args).items():
        if value is not None:
            config[key] = value
            if key == 'comport':
                config['namedpipe'] = None; config['vport'] = None
            elif key == 'namedpipe':
                config['comport'] = None; config['vport'] = None
            elif key == 'vport':
                config['comport'] = None; config['namedpipe'] = None
            elif key == 'secauto' and value:
                config['sec'] = None
            elif key == 'sec':
                config['secauto'] = False

    return argparse.Namespace(**config)

if __name__ == "__main__":
    args = load_hierarchical_config()
    if not args.batch and platform.system() == "Windows":
        os.system('color')

    if args.h:
        print(f"{__APP_NAME__} v{__CODE_VERSION__} ({__CODE_DATE__}) by {__CODE_AUTHOR__}")
        print(f"Usage: python serial_bridge_{__CODE_VERSION__}_LinWin.py -H HOST -p PORT (--comport COM | --vport [PATH] | --namedpipe NAME) [--baud BAUD] [--line LINE] [--keepalive SEC] [--secauto | --sec CERT,KEY] [--pwd PWD] [--log FILE[,new]] [--logdata FILE[,new]] [--color] [--mono] [--count] [--debug] [--showtransfer [F,D]] [--cfgfile FILE] [--notui] [-b|--batch] [--ask] [--version]")
        sys.exit(0)

    if args.help:
        print(f"{__APP_NAME__} v{__CODE_VERSION__} ({__CODE_DATE__}) by {__CODE_AUTHOR__}")
        print("\nCONFIGURATION SOURCES: CLI > --cfgfile > /etc/soe/soebridge.conf > ./soebridge.conf > Defaults")
        print("\nCONNECTION PARAMETERS:")
        print("  -H, --host ADDR          Remote server IPv4/IPv6 address or hostname")
        print("  -p, --port PORT          Remote server TCP port")
        print("  --keepalive SEC          Heartbeat interval in seconds, 0 = off (default: 30)")
        print("  --pwd PASSWORD           Authorization password")
        print("  --secauto                Enable TLS 1.2+ (accept self-signed server cert)")
        print("  --sec CERT,KEY           Enable TLS 1.2+ with client certificate and key files")
        print("  --cfgfile FILE           Path to a custom configuration file")
        print("\nSERIAL / VIRTUAL PORT PARAMETERS (choose one):")
        print("  --comport NAME           Local serial port name (e.g., COM1, /dev/ttyS0)")
        print("  --vport [PATH]           (Linux/POSIX) Create a virtual serial port (PTY) and")
        print("                           optional symlink at PATH (default: auto /dev/pts/N)")
        print("  --namedpipe NAME         (Windows) Create a Named Pipe (e.g., MySerialPipe)")
        print("  --baud SPEED             Serial port speed, 50-4000000 (default: 9600)")
        print("  --line PARAMS            4-char params: [Bits 5-8][Parity N/O/E/M/S][Stop 1/2][Flow N/X/H/R/D] (default: 8N1N)")
        print("\nLOGGING PARAMETERS:")
        print("  --log FILE[,new]         System log path. Add ',new' for a unique file per run")
        print("  --logmax N               Max rotated system log files (default: 10)")
        print("  --logsizemax KB          Max size per system log file (default: 4096)")
        print("  --logdata FILE[,new]     Binary data log path for raw IN/OUT traffic")
        print("  --logdatamax N           Max rotated data log files (default: 10)")
        print("  --logdatasizemax KB      Max size per data log file (default: 8192)")
        print("\nINTERFACE & DEBUG:")
        print("  --color                  Enable ANSI color output")
        print("  --mono                   Disable colors even if --color / color=True is set")
        print("  --count                  Display byte counters")
        print("  --debug                  Show debug info")
        print("  --showtransfer [F,D]     Enable monitor (default: ascii,all). FMT: ascii|hex, DIR: in|out|all")
        print("  --logbufferlines M       Max lines in system log buffer (default: 2000)")
        print("  --transferbufferlines N  Max lines in data monitor buffer (default: 2000)")
        print("  --notui                  Disable TUI windows, use standard line output")
        print("  -b, --batch              Batch mode: silent on stdout")
        print("\nSYSTEM COMMANDS:")
        print("  --version                Show version and exit")
        print("  --ask                    Query remote server version and serial parameters")
        sys.exit(0)

    if args.version:
        print(f"{__APP_NAME__} ({__CODE_VERSION__})")
        sys.exit(0)

    if not validate_args(args):
        sys.exit(1)

    if args.ask:
        print(f"Querying {args.host}:{args.port}...")
        info = get_server_info_full_handshake(args)
        if info["error"]:
            print(f"Error during --ask: {info['error']}", file=sys.stderr)
            sys.exit(1)
        print(f"Server Version : {info['version']}")
        print(f"Remote Serial  : {info['params']}")
        sys.exit(0 if info["version"] != "Unknown" else 1)

    node = SerialBridgeNode(args)
    sys.exit(node.run())
