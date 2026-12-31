# ==============================================================================
# Serial-to-TCP Bridge Server (SoE Server)
# Version: 0.0.8 [REVIEW - SERIAL LINE SETTINGS, ROBUST PROTOCOL, CONFIG LOOKUP]
# Date: 24.12.2026
# Author: Igor Brzezek
# Change Log: see change.log (summary of 0.0.8):
# - The serial line settings (--line: data bits/parity/stop bits/flow control)
#   are now really applied to the serial port (previously only the baud rate was).
# - Protocol parser rewritten: commands are extracted from the byte stream, the
#   remaining payload is forwarded to the serial port (no more lost data when a
#   command and data share a TCP segment), fragmented commands are re-assembled.
# - One serial reader per session (no leaked threads), serial errors (unplugged
#   adapter) trigger a clean re-open instead of a dead session.
# - Configuration lookup order (--cfgfile, /etc/soe/, ./) now matches the docs.
# - Passwords may contain '#', are compared in constant time.
# - No more temp.crt/temp.key left in the working directory (secauto).
# - IPv6 listen address, TCP_NODELAY/SO_KEEPALIVE, handshake timeouts.
# ==============================================================================

import socket
import argparse
import threading
import time
import sys
import os
import ssl
import signal
import datetime
import glob
import re
import configparser
import hmac
import ipaddress
import errno
import select
import tempfile
import shutil
import atexit

# --- Windows specific imports for keyboard handling ---
if sys.platform == "win32":
    import msvcrt
    import win32pipe
    import win32file
    import pywintypes
else:
    import tty
    import termios

# --- Dependencies Check ---
MISSING_LIBS = []
try:
    import serial # pip install pyserial
except ImportError:
    MISSING_LIBS.append("pyserial")

try:
    from cryptography import x509
    from cryptography.x509.oid import NameOID
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    HAS_CRYPTO = True
except ImportError:
    HAS_CRYPTO = False
    pass

if sys.platform == "win32":
    try:
        import win32pipe
        import win32file
        import pywintypes
        HAS_WIN32_PIPE = True
    except ImportError:
        HAS_WIN32_PIPE = False

if MISSING_LIBS:
    print("\n[ERROR] Missing required Python libraries:")
    print("  - pyserial (Required for serial port communication)")
    print("\nTo install missing dependencies, run:")
    print("  pip install pyserial\n")
    sys.exit(1)

# NOTE: 'cryptography' is only needed for --secauto (self-signed certificate
# generation). This is verified when the SSL context is created, so it also
# works when --secauto is enabled via a configuration file.

if sys.platform == "win32" and '--namedpipe' in sys.argv and not HAS_WIN32_PIPE:
    print("\n[ERROR] Missing required Python library for named pipe support:")
    print("  - pywin32 (Required for Windows named pipe functionality)")
    print("\nTo install, run:")
    print("  pip install pywin32\n")
    sys.exit(1)

# --- Author ---
__CODE_NAME__    = "Serial over Ethernet Server"
__CODE_AUTHOR__  = "Igor Brzezek"
__CODE_VERSION__ = "0.0.8"
__CODE_DATE__    = "24.12.2026"

# --- Misc constants
__TXT_SUMMARY__ = "---=== Summary ===---"

ASK_CMD        = b"__#ASK_COM_PARAMS#__"
DISCONNECT_CMD = b"__#DISCONNECT#__"
KEEPALIVE_CMD  = b"__#KEEPALIVE#__"
RELOAD_CMD     = b"__#RELOAD#__"
SHUTDOWN_CMD   = b"__#SHUTDOWN#__"
GETVER_CMD     = b"__#GETVER#__"
GET_KA_TIMEOUT_CMD = b"__#GET_KA_TIMEOUT#__"
MY_KA_TIMEOUT_CMD  = b"__#MY_KA_TIMEOUT_"
SEC_ERROR_MSG  = b"__#SECERROR#__"
BAD_PWD_MSG    = b"__#BADPWD#__"
BLOCKED_MSG    = b"__#IPBLOCKED#__"

# --- Constants & Commands ---
class Colors:
    RESET       = "\033[0m"
    RED         = "\033[91m"
    GREEN       = "\033[92m"
    YELLOW      = "\033[93m"
    CYAN        = "\033[96m"
    MAGENTA     = "\033[95m"
    WHITE       = "\033[97m"
    BLUE        = "\033[94m"
    BG_BLUE     = "\033[44m"
    BG_RED      = "\033[41m"
    BG_GREEN    = "\033[42m"
    BG_YELLOW   = "\033[43m"
    BG_MAGENTA  = "\033[45m"
    BG_CYAN     = "\033[46m"
    BG_WHITE    = "\033[47m"
    BG_BLACK    = "\033[40m"
    BOLD        = "\033[1m"
    INVERSE     = "\033[7m"
    CLEAR_LINE  = "\033[K"
    CLEAR_SCR   = "\033[2J\033[H"

class UiColors:
    _UI_COL_VERSION_    = Colors.CYAN
    _UI_COL_CL_VERSION_ = Colors.CYAN
    _UI_COL_LIP_        = Colors.YELLOW
    _UI_COL_LPORT_      = Colors.CYAN
    _UI_COL_RIP_        = Colors.YELLOW
    _UI_COL_RPORT_      = Colors.CYAN
    _UI_COL_SPORTNAME_  = Colors.YELLOW
    _UI_COL_SPORTSPEED_ = Colors.WHITE
    _UI_COL_SPORTLINE_  = Colors.CYAN
    _UI_COL_RPORTNAME_  = Colors.YELLOW
    _UI_COL_RPORTSPEED_ = Colors.WHITE
    _UI_COL_RPORTLINE_  = Colors.CYAN
    _UI_COL_RAW_        = Colors.WHITE
    _UI_COL_RAW_BG_     = Colors.BG_RED
    _UI_COL_SEC_        = Colors.GREEN
    _UI_COL_BG_STATUSLINE_ = Colors.BG_BLUE
    _UI_COL_FG_STATUSLINE_ = Colors.WHITE
    _UI_COL_TAGS_       = Colors.YELLOW
    _UI_COL_BRACKETS_   = Colors.WHITE
    _UI_COL_DIR_IN_     = Colors.GREEN
    _UI_COL_DIR_OUT_    = Colors.MAGENTA
    _UI_COL_CMD_        = Colors.MAGENTA
    _UI_COL_ACTHEAD_    = Colors.BG_RED

class GlobalState:
    keep_running = True
    reload_requested = False
    disconnect_requested = False
    resize_requested = False
    client_active = False
    client_type = "??"
    client_ver = ""
    stats = {"in": 0, "out": 0}
    args = None
    terminal_size = (0, 0)
    local_ip = "0.0.0.0"
    remote_ip = "???"
    remote_port = "???"
    remote_params = "?? ?? ??"
    failed_attempts = {}
    log_buffer = []
    transfer_buffer = []
    server_start_time = None
    total_sessions = 0
    session_stats = {"in": 0, "out": 0}
    active_window = 0
    scroll_offsets = [0, 0]
    # Transfer view settings
    transfer_mode = "ascii"
    transfer_filter = "all"

state = GlobalState()
ui_lock = threading.RLock()
file_lock = threading.Lock()

def _use_color():
    return bool(state.args and state.args.color and not state.args.mono)

# --- Named Pipe Wrapper Class ---
class NamedPipeWrapper:
    """Wrapper class to make Windows Named Pipe behave like pyserial Serial object"""
    def __init__(self, pipe_name):
        if not pipe_name.startswith('\\\\.\\pipe\\'):
            pipe_name = '\\\\.\\pipe\\' + pipe_name
        
        self.pipe_name = pipe_name
        self.pipe_handle = None
        self.connected = False
        
        # Try to connect to existing pipe first
        try:
            self.pipe_handle = win32file.CreateFile(
                pipe_name,
                win32file.GENERIC_READ | win32file.GENERIC_WRITE,
                0,
                None,
                win32file.OPEN_EXISTING,
                0,
                None
            )
            self.connected = True
        except pywintypes.error:
            # Pipe doesn't exist, create it as server
            self.pipe_handle = win32pipe.CreateNamedPipe(
                pipe_name,
                win32pipe.PIPE_ACCESS_DUPLEX,
                win32pipe.PIPE_TYPE_BYTE | win32pipe.PIPE_READMODE_BYTE | win32pipe.PIPE_WAIT,
                1,  # max instances
                65536,  # output buffer size
                65536,  # input buffer size
                300,  # timeout in ms
                None
            )
            # Don't wait for connection here - it will be checked in in_waiting
            self.connected = False
    
    @property
    def in_waiting(self):
        """Check if data is available to read"""
        if not self.connected:
            try:
                # Try to connect if not connected yet (non-blocking check)
                win32pipe.ConnectNamedPipe(self.pipe_handle, None)
                self.connected = True
            except pywintypes.error as e:
                # ERROR_PIPE_CONNECTED means already connected
                if e.winerror == 535:  # ERROR_PIPE_CONNECTED
                    self.connected = True
                else:
                    return 0
        
        try:
            # Peek to see if data is available
            # PeekNamedPipe returns (data, bytes_avail, message_bytes_left)
            _, avail, _ = win32pipe.PeekNamedPipe(self.pipe_handle, 0)
            return avail
        except:
            return 0
    
    def read(self, size=1):
        """Read data from named pipe"""
        if not self.connected:
            return b""
        try:
            _, data = win32file.ReadFile(self.pipe_handle, size)
            return data
        except:
            return b""
    
    def write(self, data):
        """Write data to named pipe"""
        if not self.connected:
            return 0
        try:
            _, written = win32file.WriteFile(self.pipe_handle, data)
            return written
        except:
            return 0
    
    def close(self):
        """Close the named pipe"""
        if self.pipe_handle:
            try:
                win32pipe.DisconnectNamedPipe(self.pipe_handle)
                win32file.CloseHandle(self.pipe_handle)
            except:
                pass
            self.pipe_handle = None
            self.connected = False

def _get_term_size():
    try:
        sz = os.get_terminal_size()
        if sz.columns > 0 and sz.lines > 0:
            return sz.columns, sz.lines
    except OSError:
        pass
    return 80, 24      # not a terminal or a terminal reporting size 0x0

def _rotate_logs(base_filename, max_files, ext=""):
    if max_files <= 0: return
    pattern = f"{glob.escape(base_filename)}*{glob.escape(ext)}"
    files = sorted(glob.glob(pattern), key=os.path.getmtime)
    while len(files) >= max_files:
        try: os.remove(files[0]); files.pop(0)
        except OSError: break

def _get_log_filename(arg_val, max_files):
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
        _rotate_logs(base, max_files, ext)
    return fname

def write_to_file(filename, data, is_binary=False, max_size_kb=0, max_files=0):
    if not filename: return
    data_len = len(data) if is_binary else len(data.encode('utf-8', errors='replace'))
    with file_lock:
        if max_size_kb > 0 and os.path.exists(filename):
            try:
                cur_size = os.path.getsize(filename)
                if cur_size > 0 and (cur_size >= max_size_kb * 1024 or cur_size + data_len > max_size_kb * 1024):
                    base, ext = os.path.splitext(filename)
                    _rotate_logs(base, max_files, ext)
                    timestamp = datetime.datetime.now().strftime('%Y%m%d_%H%M%S_%f')
                    os.replace(filename, f"{base}_{timestamp}{ext}")
            except OSError:
                pass
        mode = "ab" if is_binary else "a"
        try:
            kwargs = {} if is_binary else {"encoding": "utf-8", "errors": "replace"}
            with open(filename, mode, **kwargs) as f: f.write(data)
        except OSError: pass

def update_top_header():
    if state.args.batch or state.args.notui: return
    with ui_lock:
        cols, rows = _get_term_size()
        
        is_secure = state.args.secauto or state.args.sec
        if state.args.secauto: sec_mode = "SSL (A)"
        elif state.args.sec: sec_mode = "SSL (C)"
        else: sec_mode = "!! RAW !!"

        prefix = " ACTIVE -> " if state.args.showtransfer is not None and state.active_window == 0 else " "
        buf_len = len(state.log_buffer); cur_line = max(0, buf_len - state.scroll_offsets[0])
        line_info = f" (Lines: {cur_line}/{buf_len})"
        
        if _use_color():
            bg = UiColors._UI_COL_ACTHEAD_ if state.active_window == 0 and state.args.showtransfer is not None else UiColors._UI_COL_BG_STATUSLINE_
            fg, v_col = UiColors._UI_COL_FG_STATUSLINE_, UiColors._UI_COL_VERSION_
            
            if is_secure:
                sec_display = f"{UiColors._UI_COL_SEC_}{sec_mode}{fg}"
            else:
                sec_display = f"{UiColors._UI_COL_RAW_BG_}{UiColors._UI_COL_RAW_}{sec_mode}{Colors.RESET}{bg}{fg}"
                
            header_text_plain = f"{prefix}{__CODE_NAME__} ({__CODE_VERSION__}) | {sec_mode} | Running on {socket.gethostname()} {line_info}"
            header_text_styled = f"{prefix}{__CODE_NAME__} ({v_col}{__CODE_VERSION__}{fg}) | {sec_display} | Running on {socket.gethostname()} {line_info}"
            full_line = f"{bg}{fg}{header_text_styled.ljust(cols + (len(header_text_styled) - len(header_text_plain)))}{Colors.RESET}"
        else:
            header_text = f"{prefix}{__CODE_NAME__} v{__CODE_VERSION__} | {sec_mode} | Running on {socket.gethostname()} {line_info}"
            full_line = f"{Colors.INVERSE}{header_text.ljust(cols)}{Colors.RESET}"
        
        sys.stdout.write(f"\033[s\033[?7l\033[H{full_line}\033[?7h\033[u"); sys.stdout.flush()

def update_mid_separator():
    if state.args.showtransfer is None or state.args.batch or state.args.notui: return
    with ui_lock:
        cols, rows = _get_term_size(); mid = rows // 2
        prefix = " ACTIVE -> " if state.active_window == 1 else " "
        buf_len = len(state.transfer_buffer); cur_line = max(0, buf_len - state.scroll_offsets[1])
        line_info = f" (Lines: {cur_line}/{buf_len})"; sep_text = f"{prefix}DATA TRANSFER MONITOR [{state.transfer_mode.upper()}/{state.transfer_filter.upper()}]{line_info}"
        if _use_color():
            bg = UiColors._UI_COL_ACTHEAD_ if state.active_window == 1 else Colors.BG_BLUE
            line = f"{bg}{Colors.WHITE}{sep_text.center(cols)}{Colors.RESET}"
        else: line = f"{Colors.INVERSE}{sep_text.center(cols)}{Colors.RESET}"
        sys.stdout.write(f"\033[s\033[?7l\033[{mid+1};1H{line}\033[?7h\033[u"); sys.stdout.flush()

def render_window_content(window_id):
    if state.args.batch or state.args.notui: return
    with ui_lock:
        cols, rows = _get_term_size()
        if state.args.showtransfer is None:
            if window_id != 0: return
            start_row, height, buffer, offset = 2, rows - 2, state.log_buffer, state.scroll_offsets[0]
        else:
            mid = rows // 2
            if window_id == 0: start_row, height, buffer, offset = 2, mid - 1, state.log_buffer, state.scroll_offsets[0]
            else: start_row, height, buffer, offset = mid + 2, (rows - 1) - (mid + 2) + 1, state.transfer_buffer, state.scroll_offsets[1]
        if height <= 0: return
        for r in range(start_row, start_row + height):
            sys.stdout.write(f"\033[{r};1H{Colors.RESET}{' ' * cols}")
        sys.stdout.write(f"\033[{start_row + height - 1};1H>")
        if not buffer:
            sys.stdout.flush()
            return
        end_idx = len(buffer) - offset; start_idx = max(0, end_idx - height); display_lines = buffer[start_idx:end_idx]
        sys.stdout.write("\033[?7l")
        for i, line in enumerate(display_lines):
            sys.stdout.write(f"\033[{start_row + (height - len(display_lines)) + i};2H{line}")
        sys.stdout.write("\033[?7h")
        sys.stdout.flush()

def refresh_screen():
    if state.args.batch or state.args.notui: return
    with ui_lock:
        cols, rows = _get_term_size(); state.terminal_size = (cols, rows)
        sys.stdout.write(Colors.CLEAR_SCR); update_top_header(); update_mid_separator(); update_status_line()
        render_window_content(0)
        if state.args.showtransfer is not None: render_window_content(1)

def update_status_line():
    if state.args.batch or state.args.notui: return
    with ui_lock:
        cols, rows = _get_term_size(); state.terminal_size = (cols, rows)
        cl_ver_str_plain = f"({state.client_ver})" if state.client_ver else ""
        prefix_type_plain = f"{state.client_type} {cl_ver_str_plain}"
        r_parts = state.remote_params.split()
        r_name = r_parts[0] if len(r_parts) > 0 else "??"
        r_speed = r_parts[1] if len(r_parts) > 1 else "??"
        r_line = r_parts[2] if len(r_parts) > 2 else "??"
        count_info = f" | IN:{state.session_stats['in']} OUT:{state.session_stats['out']}" if state.args.count else ""
        
        # Use 0.0.0.0 display if listening on all interfaces and no client is active
        disp_local_ip = state.local_ip
        if not state.client_active and (state.args.address == "0.0.0.0" or not state.args.address):
            disp_local_ip = "0.0.0.0"

        if _use_color():
            bg, fg, v_cl_col = UiColors._UI_COL_BG_STATUSLINE_, UiColors._UI_COL_FG_STATUSLINE_, UiColors._UI_COL_CL_VERSION_
            cl_ver_str_styled = f"({v_cl_col}{state.client_ver}{fg})" if state.client_ver else ""
            line_text = (f" {state.client_type} {cl_ver_str_styled} | "
                    f"L: {UiColors._UI_COL_LIP_}{disp_local_ip}{fg}:{UiColors._UI_COL_LPORT_}{state.args.port}{fg} | "
                    f"R: {UiColors._UI_COL_RIP_}{state.remote_ip}{fg}:{UiColors._UI_COL_RPORT_}{state.remote_port}{fg} | "
                    f"L: {UiColors._UI_COL_SPORTNAME_}{state.args.comport}{fg} {UiColors._UI_COL_SPORTSPEED_}{state.args.baud}{fg} {UiColors._UI_COL_SPORTLINE_}{state.args.line}{fg} | "
                    f"R: {UiColors._UI_COL_RPORTNAME_}{r_name}{fg} {UiColors._UI_COL_RPORTSPEED_}{r_speed}{fg} {UiColors._UI_COL_RPORTLINE_}{r_line}{fg}{count_info} ")
            plain_len_text = f" {prefix_type_plain} | L: {disp_local_ip}:{state.args.port} | R: {state.remote_ip}:{state.remote_port} | L: {state.args.comport} {state.args.baud} {state.args.line} | R: {r_name} {r_speed} {r_line}{count_info} "
            full_line = f"{bg}{fg}{line_text.ljust(cols + (len(line_text) - len(plain_len_text)))}{Colors.RESET}"
        else:
            line_text = (f" {prefix_type_plain} | L: {disp_local_ip}:{state.args.port} | R: {state.remote_ip}:{state.remote_port} | "
                         f"L: {state.args.comport} {state.args.baud} {state.args.line} | R: {r_name} {r_speed} {r_line}{count_info} ")
            full_line = f"{Colors.INVERSE}{line_text.ljust(cols)}{Colors.RESET}"
        sys.stdout.write(f"\033[s\033[?7l\033[{rows};1H{full_line}\033[?7h\033[u"); sys.stdout.flush()

def log_msg(msg, color=Colors.CYAN, is_debug=False, direction="TO_SRV"):
    if is_debug and not state.args.debug: return
    ts = datetime.datetime.now().strftime('%H:%M:%S')
    use_col = _use_color()
    c_brk, c_tag, c_res, c_msg = (UiColors._UI_COL_BRACKETS_ if use_col else ""), (UiColors._UI_COL_TAGS_ if use_col else ""), (Colors.RESET if use_col else ""), (color if use_col else "")
    if "SRV_TO_" in direction:
        dir_color, target = (UiColors._UI_COL_DIR_OUT_ if use_col else ""), ("BR" if direction == "SRV_TO_BR" else "CL")
        dir_tag_plain, dir_tag = f"[SRV->{target}]", f"{c_brk}[{dir_color}SRV->{target}{c_brk}]{c_res}"
    else:
        dir_color = UiColors._UI_COL_DIR_IN_ if use_col else ""
        dir_tag_plain, dir_tag = f"[{state.client_type}->SRV]", f"{c_brk}[{dir_color}{state.client_type}->SRV{c_brk}]{c_res}"
    debug_prefix_plain, debug_prefix = (" (DEBUG)" if is_debug else ""), (f" {c_brk}({c_tag}DEBUG{c_brk}){c_res}" if is_debug else "")
    full_log_line, plain_log_line = f"{ts} {dir_tag}{debug_prefix} {c_msg}{msg}{c_res}", f"{ts} {dir_tag_plain}{debug_prefix_plain} {msg}\n"
    if hasattr(state, 'log_file_path') and state.log_file_path: write_to_file(state.log_file_path, plain_log_line, max_size_kb=state.args.logsizemax, max_files=state.args.logmax)
    
    if not state.args.batch:
        with ui_lock:
            if state.args.notui:
                sys.stdout.write(full_log_line + "\n")
                sys.stdout.flush()
            else:
                state.log_buffer.append(full_log_line)
                if len(state.log_buffer) > state.args.logbufferlines: state.log_buffer.pop(0)
                if state.scroll_offsets[0] == 0: render_window_content(0)
                update_top_header(); update_status_line()

def log_transfer(direction, data):
    if state.args.showtransfer is None: return
    # Apply filter
    if state.transfer_filter != "all" and direction.lower() != state.transfer_filter: return

    use_col = _use_color()
    color = (UiColors._UI_COL_DIR_IN_ if direction == "IN" else UiColors._UI_COL_DIR_OUT_) if use_col else ""
    
    if state.transfer_mode == "hex":
        msg = f"Data {direction} (hex): {data.hex(' ')}"
    else:
        try: decoded = data.decode('utf-8', errors='replace'); msg = f"Data {direction}: {repr(decoded)}"
        except: msg = f"Data {direction} (hex): {data.hex()}"
        
    ts = datetime.datetime.now().strftime('%H:%M:%S.%f')[:-3]; full_msg = f"{ts} {color}{msg}{Colors.RESET if use_col else ''}"
    
    if not state.args.batch:
        with ui_lock:
            if state.args.notui:
                sys.stdout.write(full_msg + "\n")
                sys.stdout.flush()
            else:
                state.transfer_buffer.append(full_msg)
                if len(state.transfer_buffer) > state.args.transferbufferlines: state.transfer_buffer.pop(0)
                if state.scroll_offsets[1] == 0: render_window_content(1)
                update_mid_separator()

_saved_term_settings = None

def _kb_setup_terminal():
    """Put the POSIX terminal in cbreak mode ONCE (no echo, no line buffering).
    ISIG stays enabled so CTRL-C still raises SIGINT and OPOST stays enabled so
    log output is not distorted. Returns False if stdin is not a terminal."""
    global _saved_term_settings
    if sys.platform == "win32" or not sys.stdin.isatty():
        return False
    try:
        fd = sys.stdin.fileno()
        _saved_term_settings = termios.tcgetattr(fd)
        tty.setcbreak(fd)
        atexit.register(_kb_restore_terminal)
        return True
    except Exception:
        _saved_term_settings = None
        return False

def _kb_restore_terminal():
    """Restore the terminal settings saved by _kb_setup_terminal()."""
    global _saved_term_settings
    if _saved_term_settings is not None:
        try:
            termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, _saved_term_settings)
        except Exception:
            pass
        _saved_term_settings = None

def kb_handler():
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
                # Read the whole escape sequence (e.g. ESC [ A) at once
                return os.read(fd, 8)
            return None
    while state.keep_running:
        curr_c, curr_r = _get_term_size()
        if state.resize_requested or (curr_c, curr_r) != state.terminal_size:
            state.resize_requested = False
            refresh_screen()
        try:
            key = get_key()
        except Exception:
            break   # stdin closed/unavailable - stop the keyboard thread
        if not key: 
            time.sleep(0.05); continue
        if (key == b'\t' or key == b'\x09') and state.args.showtransfer is not None:
            state.active_window = 1 - state.active_window; update_top_header(); update_mid_separator(); continue
        current_focus = state.active_window if state.args.showtransfer is not None else 0
        if key in [b'\xe0H', b'\x1b[A']:
            state.scroll_offsets[current_focus] += 1
            buf_len = len(state.log_buffer if current_focus == 0 else state.transfer_buffer)
            state.scroll_offsets[current_focus] = max(0, min(state.scroll_offsets[current_focus], max(0, buf_len - 5)))
            if current_focus == 0: update_top_header()
            else: update_mid_separator()
            render_window_content(current_focus)
        elif key in [b'\xe0P', b'\x1b[B']:
            state.scroll_offsets[current_focus] = max(0, state.scroll_offsets[current_focus] - 1)
            if current_focus == 0: update_top_header()
            else: update_mid_separator()
            render_window_content(current_focus)
        elif key == b'\x03': handle_sigint(None, None)

def handle_sigint(signum, frame):
    if state.client_active: 
        log_msg(f"Soft disconnect initiated (CTRL-C).", Colors.YELLOW)
        state.disconnect_requested = True
    else: 
        uptime = datetime.timedelta(seconds=int(time.time() - state.server_start_time))
        log_msg("# --- SoE server is stopping ---", Colors.RED)
        log_msg(f"System shutdown initiated (CTRL-C detected). Total uptime: {uptime}", Colors.RED)
        state.keep_running = False

def handle_resize(signum, frame):
    # Never draw inside a signal handler; kb_handler refreshes on the next tick.
    state.resize_requested = True

signal.signal(signal.SIGINT, handle_sigint)
if sys.platform != "win32": signal.signal(signal.SIGWINCH, handle_resize)
# SIGTERM (systemd, kill) performs the same clean shutdown as CTRL-C on an idle server
signal.signal(signal.SIGTERM, lambda s, f: (setattr(state, 'disconnect_requested', True), setattr(state, 'keep_running', False)))

def send_locked(conn, b_state, data):
    """Send data to the client. Serialised with a lock, because both the main
    session thread (protocol replies) and the serial reader thread write to the
    same socket and concurrent writes on an SSL socket are not thread safe."""
    with b_state['send_lock']:
        conn.sendall(data)

def serial_to_socket(ser, client_conn, b_state):
    """Forward data read from the serial port to the TCP client (one thread per session).
    The thread ends when the session is stopped (b_state['stop']), on a client
    send error or on a serial port error (stored in b_state['serial_error'])."""
    stop = b_state['stop']
    is_pipe = isinstance(ser, NamedPipeWrapper)
    try:
        while (not stop.is_set() and state.keep_running and not state.reload_requested
               and not state.disconnect_requested):
            if not b_state['authorized']:
                stop.wait(0.01); continue
            # --- read from the serial port / named pipe ---
            try:
                if is_pipe:
                    waiting = ser.in_waiting
                    data = ser.read(waiting) if waiting > 0 else b""
                    if not data:
                        time.sleep(0.005); continue
                else:
                    # Blocks up to ser.timeout (0.1 s) for the first byte, then
                    # returns whatever has arrived - low latency and no busy loop.
                    data = ser.read(max(1, ser.in_waiting))
                    if not data: continue
            except Exception as e:
                if not stop.is_set(): b_state['serial_error'] = str(e) or e.__class__.__name__
                break
            state.stats["out"] += len(data); state.session_stats["out"] += len(data)
            if state.args.showtransfer is not None: log_transfer("OUT", data)
            if state.args.count: update_status_line()
            if hasattr(state, 'logdata_file_path') and state.logdata_file_path: write_to_file(state.logdata_file_path, data, is_binary=True, max_size_kb=state.args.logdatasizemax, max_files=state.args.logdatamax)
            # --- send to the client ---
            try:
                send_locked(client_conn, b_state, data)
            except Exception:
                break   # client is gone, the main loop will notice via the stop event
    finally:
        stop.set()

def open_serial_port(args):
    """Open the serial port and apply ALL line settings (baud, data bits,
    parity, stop bits, flow control) from --baud/--line."""
    bytesize = {'5': serial.FIVEBITS, '6': serial.SIXBITS, '7': serial.SEVENBITS, '8': serial.EIGHTBITS}[args.line[0]]
    parity = {'N': serial.PARITY_NONE, 'O': serial.PARITY_ODD, 'E': serial.PARITY_EVEN,
              'M': serial.PARITY_MARK, 'S': serial.PARITY_SPACE}[args.line[1].upper()]
    stopbits = {'1': serial.STOPBITS_ONE, '2': serial.STOPBITS_TWO}[args.line[2]]
    flow = args.line[3].upper()
    return serial.Serial(port=args.comport, baudrate=args.baud, bytesize=bytesize, parity=parity,
                         stopbits=stopbits, xonxoff=(flow == 'X'), rtscts=(flow in ('H', 'R')),
                         dsrdtr=(flow == 'D'), timeout=0.1, write_timeout=5)

def generate_self_signed_cert():
    if not HAS_CRYPTO:
        raise RuntimeError("the 'cryptography' library is required for --secauto (pip install cryptography)")
    log_msg("Action: Generating self-signed SSL certificate...", Colors.WHITE, is_debug=True)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, u"serial-bridge")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=5))   # tolerate small clock skew
            .not_valid_after(now + datetime.timedelta(days=365))
            .sign(key, hashes.SHA256()))
    return cert.public_bytes(serialization.Encoding.PEM), key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption())


DEFAULT_CONFIG = {
    'port': None,
    'address': "0.0.0.0",
    'comport': None,
    'baud': 9600,
    'line': "8N1N",
    'keepalive': 120,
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
    'namedpipe': None,
    'h': False,
    'help': False,
    'version': False
}

def validate_args(args):
    """Validate command line arguments and configuration values"""
    
    # Apply default comport if neither comport nor namedpipe is specified
    if args.comport is None and args.namedpipe is None:
        args.comport = "COM1" if sys.platform == "win32" else "/dev/ttyS0"
    
    # Check port is provided and valid
    if args.port is None:
        print("[ERROR] Port is mandatory. Use -p PORT or port in config file.")
        return False
    if not isinstance(args.port, int) or args.port <= 0 or args.port > 65535:
        print(f"[ERROR] Invalid port number: {args.port}. Must be between 1 and 65535.")
        return False
    
    # Check address is valid (IPv4 or IPv6 literal)
    if args.address:
        try:
            ipaddress.ip_address(args.address)
        except ValueError:
            print(f"[ERROR] Invalid IP address: {args.address}")
            return False
    
    # Check that either --comport or --namedpipe is provided, but not both
    has_comport = args.comport is not None
    has_namedpipe = args.namedpipe is not None
    
    if has_comport and has_namedpipe:
        print("[ERROR] Cannot use both --comport and --namedpipe simultaneously. Choose one.")
        return False
    
    if not has_comport and not has_namedpipe:
        print("[ERROR] Either --comport or --namedpipe must be specified.")
        return False
    
    # Validate --namedpipe on Windows only
    if has_namedpipe and sys.platform != "win32":
        print("[ERROR] --namedpipe is only available on Windows. Use --comport on Linux/Mac.")
        return False
    
    # Validate baud rate. Any standard or custom rate is allowed here; if the
    # driver does not support it, opening the port reports a clear error.
    if not isinstance(args.baud, int) or isinstance(args.baud, bool) or not (50 <= args.baud <= 4000000):
        print(f"[ERROR] Invalid baud rate: {args.baud}. Must be an integer between 50 and 4000000 (e.g. 9600, 115200).")
        return False
    
    # Validate line format (should be 4 chars: DataBits[5-8], Parity[N/O/E/M/S], StopBits[1/2], Flow[N/X/H/R/D])
    if not isinstance(args.line, str) or len(args.line) != 4:
        print(f"[ERROR] Invalid line format: {args.line}. Must be 4 characters (e.g., 8N1N).")
        return False
    args.line = args.line.upper()   # accept e.g. '8n1n'
    
    data_bits = args.line[0]
    parity = args.line[1]
    stop_bits = args.line[2]
    flow = args.line[3]
    
    if data_bits not in ['5', '6', '7', '8']:
        print(f"[ERROR] Invalid data bits in line format: {data_bits}. Must be 5, 6, 7, or 8.")
        return False
    
    if parity not in ['N', 'O', 'E', 'M', 'S']:
        print(f"[ERROR] Invalid parity in line format: {parity}. Must be N(one), O(dd), E(ven), M(ark), or S(pace).")
        return False
    
    if stop_bits not in ['1', '2']:
        print(f"[ERROR] Invalid stop bits in line format: {stop_bits}. Must be 1 or 2.")
        return False
    
    if flow not in ['N', 'X', 'H', 'R', 'D']:
        print(f"[ERROR] Invalid flow control in line format: {flow}. Must be N(one), X(on/Xoff), H/R(TS/CTS), or D(SR/DTR).")
        return False
    
    # Validate keepalive
    if not isinstance(args.keepalive, int) or args.keepalive < 0:
        print(f"[ERROR] Invalid keepalive value: {args.keepalive}. Must be non-negative integer.")
        return False
    
    # Validate SSL options
    if args.secauto and args.sec:
        print("[ERROR] Cannot use both --secauto and --sec simultaneously. Choose one SSL method.")
        return False
    if args.sec:
        sec_parts = [p.strip() for p in args.sec.split(',')]
        if len(sec_parts) != 2 or not all(sec_parts):
            print(f"[ERROR] Invalid --sec value: {args.sec!r}. Expected format: CERT_FILE,KEY_FILE")
            return False
        for sec_file in sec_parts:
            if not os.path.isfile(sec_file):
                print(f"[ERROR] SSL file not found: {sec_file}")
                return False
    
    # Validate logmax and logsizemax
    if not isinstance(args.logmax, int) or args.logmax < 1:
        print(f"[ERROR] Invalid logmax: {args.logmax}. Must be at least 1.")
        return False
    
    if not isinstance(args.logsizemax, int) or args.logsizemax < 1:
        print(f"[ERROR] Invalid logsizemax: {args.logsizemax}. Must be at least 1.")
        return False
    
    # Validate logdatamax and logdatasizemax
    if not isinstance(args.logdatamax, int) or args.logdatamax < 1:
        print(f"[ERROR] Invalid logdatamax: {args.logdatamax}. Must be at least 1.")
        return False
    
    if not isinstance(args.logdatasizemax, int) or args.logdatasizemax < 1:
        print(f"[ERROR] Invalid logdatasizemax: {args.logdatasizemax}. Must be at least 1.")
        return False

    for opt_name, log_spec in (('--log', args.log), ('--logdata', args.logdata)):
        if log_spec:
            log_dir = os.path.dirname(log_spec.split(',')[0])
            if log_dir and not os.path.isdir(log_dir):
                print(f"[ERROR] Directory for {opt_name} does not exist: {log_dir}")
                return False
    
    # Validate buffer lines
    if not isinstance(args.logbufferlines, int) or args.logbufferlines < 10:
        print(f"[ERROR] Invalid logbufferlines: {args.logbufferlines}. Must be at least 10.")
        return False
    
    if not isinstance(args.transferbufferlines, int) or args.transferbufferlines < 10:
        print(f"[ERROR] Invalid transferbufferlines: {args.transferbufferlines}. Must be at least 10.")
        return False
    
    # Validate showtransfer format if provided
    if args.showtransfer:
        parts = args.showtransfer.split(',')
        if len(parts) > 0:
            fmt = parts[0].lower()
            if fmt not in ['ascii', 'hex']:
                print(f"[ERROR] Invalid showtransfer format: {fmt}. Must be 'ascii' or 'hex'.")
                return False
        if len(parts) > 1:
            direction = parts[1].lower()
            if direction not in ['in', 'out', 'all']:
                print(f"[ERROR] Invalid showtransfer direction: {direction}. Must be 'in', 'out', or 'all'.")
                return False
    
    # Note: --mono intentionally overrides --color (and color = True in config files).
    return True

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
    """Remove an inline comment ('  # text') but keep a '#' that is part of the
    value (e.g. a password like 'ab#cd'): a comment must be preceded by whitespace."""
    return re.split(r'\s+#', val, maxsplit=1)[0].strip()

def _find_config_file(explicit_path):
    """Return the configuration file to use or None.
    Order: --cfgfile, /etc/soe/soeserver.conf, ./soeserver.conf (first one found)."""
    if explicit_path:
        if not os.path.isfile(explicit_path):
            print(f"[ERROR] Configuration file not found: {explicit_path}")
            sys.exit(1)
        return explicit_path
    for candidate in ("/etc/soe/soeserver.conf", os.path.join(os.getcwd(), "soeserver.conf")):
        if os.path.isfile(candidate):
            return candidate
    return None

def load_hierarchical_config():
    config = DEFAULT_CONFIG.copy()
    temp_parser = FriendlyArgumentParser(add_help=False, allow_abbrev=False)
    temp_parser.add_argument("--cfgfile")
    temp_args, _ = temp_parser.parse_known_args()
    config_paths = []
    found_cfg = _find_config_file(temp_args.cfgfile)
    if found_cfg: config_paths.append(found_cfg)
    config['cfgfile'] = found_cfg
    
    for path in config_paths:
        if os.path.exists(path):
            cp = configparser.ConfigParser(interpolation=None, default_section="__CFG_NONE__")
            try:
                with open(path, 'r', encoding='utf-8') as f: file_content = f.read()
                try: cp.read_string(file_content)
                except configparser.MissingSectionHeaderError:
                    cp = configparser.ConfigParser(interpolation=None, default_section="__CFG_NONE__")
                    cp.read_string('[DEFAULT]\n' + file_content)

                # 1. Parse Standard Options (from DEFAULT or other sections, without [DEFAULT] leaking into [COLORS])
                int_keys = ['port', 'baud', 'keepalive', 'logmax', 'logsizemax', 'logdatamax', 'logdatasizemax', 'logbufferlines', 'transferbufferlines']
                
                sections_to_scan = []
                if 'DEFAULT' in cp: sections_to_scan.append(cp['DEFAULT'])
                for sec_name in cp.sections():
                    if sec_name.upper() in ('DEFAULT', 'COLORS'): continue
                    sections_to_scan.append(cp[sec_name])

                valid_cfg_keys = {k.lower() for k in config if k not in ('cfgfile', 'h', 'help', 'version')}
                seen_unknown = set()
                for section_data in sections_to_scan:
                    for k in section_data:
                        if k.lower() not in valid_cfg_keys and k.lower() not in seen_unknown:
                            seen_unknown.add(k.lower())
                            print(f"[WARNING] {path}: unknown option '{k}' (ignored)")
                    for key in config:
                        if key in ('cfgfile', 'h', 'help', 'version'): continue
                        # Check keys regardless of case
                        for k in section_data:
                            if k.lower() == key.lower():
                                val = _strip_inline_comment(section_data[k])
                                
                                if key in int_keys: 
                                    try: config[key] = int(val)
                                    except ValueError: print(f"[WARNING] {path}: invalid integer for '{k}': {val!r} (ignored)")
                                elif isinstance(DEFAULT_CONFIG[key], bool): 
                                    v_lower = val.lower()
                                    if v_lower in ['true', '1', 'yes', 'on']: config[key] = True
                                    elif v_lower in ['false', '0', 'no', 'off']: config[key] = False
                                    else: print(f"[WARNING] {path}: invalid boolean for '{k}': {val!r} (ignored)")
                                elif isinstance(DEFAULT_CONFIG[key], int): 
                                    try: config[key] = int(val)
                                    except ValueError: print(f"[WARNING] {path}: invalid integer for '{k}': {val!r} (ignored)")
                                else: 
                                    config[key] = val if val != '' else None
                                break
                
                # 2. Parse Custom Colors (from [COLORS] section)
                if 'COLORS' in cp:
                    for key in cp['COLORS']:
                        col_val_name = _strip_inline_comment(cp['COLORS'][key])
                        attr_name = f"_UI_COL_{key.upper()}_"
                        col_code = getattr(Colors, col_val_name.upper(), None)
                        if not hasattr(UiColors, attr_name):
                            print(f"[WARNING] {path}: unknown color element '{key}' (ignored)")
                        elif col_code is None:
                            print(f"[WARNING] {path}: unknown color '{col_val_name}' for '{key}' (ignored)")
                        else:
                            setattr(UiColors, attr_name, col_code)
            
            except (configparser.Error, OSError, UnicodeDecodeError) as e:
                print(f"[ERROR] Cannot read configuration file {path}: {e}")
                sys.exit(1)

    # Override with command line arguments
    parser = FriendlyArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument('-p', '--port', type=int)
    parser.add_argument('-a', '--address')
    parser.add_argument('--comport')
    parser.add_argument('--baud', type=int)
    parser.add_argument('--line')
    parser.add_argument('--keepalive', type=int)
    parser.add_argument('--secauto', action='store_true', default=None)
    parser.add_argument('--sec')
    parser.add_argument('--color', action='store_true', default=None)
    parser.add_argument('--mono', action='store_true', default=None)
    parser.add_argument('--count', action='store_true', default=None)
    parser.add_argument('--showtransfer', nargs='?', const='ascii,all', default=None)
    parser.add_argument('--debug', action='store_true', default=None)
    parser.add_argument('--pwd')
    parser.add_argument('--version', action='store_true', default=False)
    parser.add_argument('-h', action='store_true', default=False)
    parser.add_argument('--help', action='store_true', default=False)
    parser.add_argument('--log')
    parser.add_argument('--logmax', type=int)
    parser.add_argument('--logsizemax', type=int)
    parser.add_argument('--logdata')
    parser.add_argument('--logdatamax', type=int)
    parser.add_argument('--logdatasizemax', type=int)
    parser.add_argument('-b', '--batch', action='store_true', default=None)
    parser.add_argument('--notui', action='store_true', default=None)
    parser.add_argument('--logbufferlines', type=int)
    parser.add_argument('--transferbufferlines', type=int)
    parser.add_argument("--cfgfile")
    parser.add_argument('--namedpipe')
    
    # Parse arguments; argparse errors are reported in a short, friendly form
    cli_args = parser.parse_args()
    
    if cli_args.comport is not None and cli_args.namedpipe is not None:
        print("[ERROR] Cannot use both --comport and --namedpipe simultaneously. Choose one.")
        sys.exit(1)
    if cli_args.secauto and cli_args.sec is not None:
        print("[ERROR] Cannot use both --secauto and --sec simultaneously. Choose one SSL method.")
        sys.exit(1)

    for key, value in vars(cli_args).items():
        if value is not None:
            config[key] = value
            # Handle mutual exclusion between CLI overrides and config-file defaults
            if key == 'namedpipe': config['comport'] = None
            if key == 'comport': config['namedpipe'] = None
            if key == 'secauto' and value: config['sec'] = None
            if key == 'sec': config['secauto'] = False
        
    return argparse.Namespace(**config)


# --- Protocol framing helpers ---------------------------------------------------
# Protocol commands look like  __#NAME#__  or  __#NAME_value#__  and are mixed
# into the raw serial byte stream. TCP does not preserve message boundaries, so a
# command may arrive together with serial data, glued to another command or split
# over several segments. extract_commands() handles all of these cases.
_CMD_RE = re.compile(rb'__#.*?#__', re.DOTALL)
MAX_PENDING_CMD = 1024          # longest possible unfinished command that is held back
HANDSHAKE_TIMEOUT = 15          # seconds a client may stay unauthenticated (password mode)
SOCKET_TIMEOUT = 10             # seconds before a stalled send / SSL handshake is aborted

def extract_commands(buf):
    """Split a received byte string into (commands, payload, remainder).
    commands  - list of complete protocol commands (bytes, e.g. b'__#GETVER#__')
    payload   - all other bytes (real serial data) in their original order
    remainder - an unfinished command at the end of the buffer (kept for the next call)"""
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

class FatalServerError(Exception):
    """Unrecoverable error (e.g. the listening port cannot be bound) - do not retry."""

def build_ssl_context(args):
    """Create the server SSL context (self-signed certificate or certificate files)."""
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    if args.secauto:
        c_bytes, k_bytes = generate_self_signed_cert()
        # ssl needs files; keep them in a private temporary directory only
        # for the moment of loading and remove them immediately afterwards.
        tmpdir = tempfile.mkdtemp(prefix="soe_")
        try:
            crt, key = os.path.join(tmpdir, "server.crt"), os.path.join(tmpdir, "server.key")
            with open(crt, "wb") as f: f.write(c_bytes)
            with open(key, "wb") as f: f.write(k_bytes)
            ctx.load_cert_chain(certfile=crt, keyfile=key)
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
    else:
        cert_file, key_file = args.sec.split(',')
        ctx.load_cert_chain(certfile=cert_file.strip(), keyfile=key_file.strip())
    return ctx

def create_listen_socket(args):
    """Create, bind and return the listening socket (IPv4 or IPv6)."""
    family = socket.AF_INET6 if ':' in (args.address or '') else socket.AF_INET
    s = socket.socket(family, socket.SOCK_STREAM)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((args.address or "0.0.0.0", args.port))
        s.listen(5)
        s.settimeout(0.5)
    except OSError as e:
        s.close()
        raise FatalServerError(f"Cannot listen on {args.address}:{args.port}: {e}")
    return s

def run_session(conn, ser, args, ctx):
    """Serve one connected client until it disconnects or the server stops.
    Returns the serial port error text if the serial port failed, otherwise None."""
    session_start = time.time()
    # Low latency for interactive typing and early detection of dead peers
    try:
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        conn.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    except OSError:
        pass
    conn.settimeout(SOCKET_TIMEOUT)    # bounds the SSL handshake and stalled sends

    if ctx:
        try:
            log_msg("Action: Initiating SSL Handshake...", Colors.WHITE, is_debug=True)
            conn = ctx.wrap_socket(conn, server_side=True)
            log_msg("Success: SSL Handshake completed.", Colors.GREEN, is_debug=True)
        except Exception as e:
            log_msg(f"Error: SSL Handshake Failed: {e}", Colors.RED)
            try: conn.close()
            except Exception: pass
            return None

    b_state = {'authorized': not args.pwd, 'stop': threading.Event(),
               'send_lock': threading.Lock(), 'serial_error': None}
    stop = b_state['stop']

    def send(data):
        send_locked(conn, b_state, data)

    def srv_params():
        return f"__#COM_PARAMS_{state.args.comport} {state.args.baud} {state.args.line}#__".encode()

    def handle_command(cmd):
        """Process one protocol command. Returns True when the session must end."""
        inner = cmd[3:-3]       # strip the __# and #__ markers
        if cmd == KEEPALIVE_CMD:
            log_msg("Status: Received KEEPALIVE", Colors.WHITE, is_debug=True)
        elif inner.startswith((b'BR_VER_', b'CL_VER_')):
            new_type = "BR" if inner.startswith(b'BR_') else "CL"
            new_ver = inner.split(b'VER_', 1)[1].decode(errors='replace')
            if (new_type, new_ver) != (state.client_type, state.client_ver):   # clients repeat their ID
                state.client_type, state.client_ver = new_type, new_ver
                log_msg(f"Status: Client Identified as {state.client_type} (v{state.client_ver})", Colors.GREEN)
            if not args.pwd:
                b_state['authorized'] = True
                if state.client_type == "BR":
                    send(srv_params()); send(ASK_CMD)
        elif cmd == GETVER_CMD:
            send(f"__#SRV_VER_{__CODE_VERSION__}#__".encode())
        elif cmd == GET_KA_TIMEOUT_CMD:
            send(f"__#MY_KA_TIMEOUT_{state.args.keepalive}#__".encode())
        elif cmd == ASK_CMD:
            send(srv_params())
        elif inner.startswith(b'COM_PARAMS_'):
            # Serial parameters announced by a bridge
            state.remote_params = inner[len(b'COM_PARAMS_'):].decode(errors='replace').strip()
            log_msg(f"Status: Received Remote Params: {state.remote_params}", Colors.GREEN, is_debug=True)
        elif inner.startswith(b'PWD_'):
            if not args.pwd or hmac.compare_digest(inner[4:], args.pwd.encode()):
                if args.pwd:
                    log_msg("Status: Password Correct. Access Granted.", Colors.GREEN)
                b_state['authorized'] = True
                if state.client_type == "BR":
                    send(srv_params()); send(ASK_CMD)
            else:
                log_msg(f"Security: Invalid Password attempt from {state.remote_ip}", Colors.RED)
                send(BAD_PWD_MSG); time.sleep(0.5)
                return True
        elif cmd == DISCONNECT_CMD:
            return True
        elif inner.startswith(b'MY_KA_TIMEOUT_'):
            log_msg(f"Status: Client keepalive interval: {inner[len(b'MY_KA_TIMEOUT_'):].decode(errors='replace')}", Colors.WHITE, is_debug=True)
        else:
            log_msg(f"Status: Ignoring unknown protocol command {cmd!r}", Colors.WHITE, is_debug=True)
        return False

    reader = None
    try:
        log_msg(f"Action: Outgoing GETVER to {state.remote_ip}", Colors.MAGENTA, is_debug=True, direction="SRV_TO_CL")
        send(GETVER_CMD); send(GET_KA_TIMEOUT_CMD)
        # Throw away data that arrived on the serial port while nobody was connected
        if hasattr(ser, 'reset_input_buffer'):
            try: ser.reset_input_buffer()
            except Exception: pass
        reader = threading.Thread(target=serial_to_socket, args=(ser, conn, b_state), daemon=True)
        reader.start()

        pending = b""
        deadline = time.time() + HANDSHAKE_TIMEOUT
        next_keepalive = time.time() + args.keepalive if args.keepalive > 0 else None
        while (state.keep_running and not state.reload_requested
               and not state.disconnect_requested and not stop.is_set()):
            now = time.time()
            if args.pwd and not b_state['authorized'] and now > deadline:
                log_msg(f"Security: Authentication timeout ({HANDSHAKE_TIMEOUT}s) from {state.remote_ip}", Colors.RED)
                break
            if next_keepalive is not None and b_state['authorized'] and now >= next_keepalive:
                try:
                    send(KEEPALIVE_CMD)
                except Exception:
                    break
                next_keepalive = now + args.keepalive
            # Wait for data without blocking forever (keeps CTRL-C / stop responsive)
            has_data = isinstance(conn, ssl.SSLSocket) and conn.pending() > 0
            if not has_data:
                try:
                    has_data = bool(select.select([conn], [], [], 0.1)[0])
                except (OSError, ValueError):
                    break
            if not has_data:
                continue
            try:
                data = conn.recv(16384)
            except (socket.timeout, ssl.SSLWantReadError, ssl.SSLWantWriteError):
                continue
            except OSError:
                break
            if not data:
                break       # client closed the connection

            commands, payload, pending = extract_commands(pending + data)
            end_session = False
            for cmd in commands:
                if handle_command(cmd):
                    end_session = True
                    break
            if end_session:
                break

            if payload:
                if not b_state['authorized']:
                    if b'__#'.startswith(payload):      # maybe the start of a fragmented command
                        pending = payload + pending
                        continue
                    log_msg(f"Security: Raw data rejected (Unauthorized) from {state.remote_ip}", Colors.RED)
                    break
                state.stats["in"] += len(payload); state.session_stats["in"] += len(payload)
                if state.args.showtransfer is not None: log_transfer("IN", payload)
                if state.args.count: update_status_line()
                if hasattr(state, 'logdata_file_path') and state.logdata_file_path: write_to_file(state.logdata_file_path, payload, is_binary=True, max_size_kb=state.args.logdatasizemax, max_files=state.args.logdatamax)
                try:
                    ser.write(payload)
                except Exception as e:
                    b_state['serial_error'] = str(e) or e.__class__.__name__
                    break
            update_status_line()

        if state.disconnect_requested:
            try: send(DISCONNECT_CMD)
            except Exception: pass
            time.sleep(0.2)
    except OSError as e:
        if state.keep_running: log_msg(f"Error: Connection lost: {e}", Colors.RED, is_debug=True)
    finally:
        stop.set()
        try: conn.close()
        except Exception: pass
        if reader: reader.join(2)
        log_msg(f"Session ended. Duration: {datetime.timedelta(seconds=int(time.time()-session_start))} | IN: {state.session_stats['in']} OUT: {state.session_stats['out']}", Colors.RED)
    return b_state['serial_error']

def main():
    args = load_hierarchical_config(); state.args = args
    
    if args.h:
        print(f"{__CODE_NAME__} v{__CODE_VERSION__} ({__CODE_DATE__}) by {__CODE_AUTHOR__}")
        print(f"Usage: python serial_server_{__CODE_VERSION__}_LinWin.py -p PORT [-a ADDR] [--comport COM | --namedpipe NAME] [--baud BAUD] [--line LINE] [--pwd PWD] [--sec CERT,KEY|--secauto] [--cfgfile FILE] [--log FILE[,new]] [--logmax N] [--logsizemax N] [--logdata FILE[,new]] [--logdatamax N] [--logdatasizemax N] [--debug] [--color] [--mono] [--count] [--showtransfer [ascii|hex[,in|out|all]]] [-b|--batch] [--notui] [--logbufferlines M] [--transferbufferlines N] [--version]")
        sys.exit(0)

    if args.help:
        print(f"\n{__CODE_NAME__} v{__CODE_VERSION__}")
        print(f"Author: {__CODE_AUTHOR__} | Date: {__CODE_DATE__}\n")
        print("COMMUNICATION SETTINGS:")
        print(f"  -p, --port PORT      TCP listening port (required)")
        print(f"  -a, --address ADDR   IP address to bind, IPv4 or IPv6 (default: 0.0.0.0)")
        print(f"  --comport COM        Serial port name (default: {'COM1' if sys.platform == 'win32' else '/dev/ttyS0'})")
        print(f"  --namedpipe NAME     Windows Named Pipe name (Windows only, instead of --comport)")
        print(f"                       If pipe exists, connects to it; otherwise creates it")
        print(f"                       Example: --namedpipe mypipe or --namedpipe \\\\.\\pipe\\mypipe")
        print(f"  --baud BAUD          Baud rate, 50-4000000 (default: 9600)")
        print(f"  --line LINE          Serial params: [DataBits][Parity][StopBits][Flow] (default: 8N1N)")
        print(f"                       DataBits 5-8, Parity N/E/O/M/S, StopBits 1/2, Flow N/X/H/R/D")
        print(f"                       (e.g. 8N1N - 8 bits, None, 1 stop, No flow)")
        print(f"  --keepalive SEC      Keepalive interval in seconds, 0 = off (default: 120)")
        print(f"  --cfgfile FILE       Read settings from FILE (default lookup: /etc/soe/soeserver.conf, ./soeserver.conf)")
        print("\nSECURITY:")
        print(f"  --pwd PASSWORD       Password required for client connection (default: None)")
        print(f"  --secauto            Enable SSL with auto-generated certificate (default: False)")
        print(f"  --sec CERT,KEY       Enable SSL using provided files (default: None)")
        print("\nLOGGING:")
        print(f"  --log FILE[,new]     Log system messages to FILE (default: None)")
        print(f"  --logmax N           Max number of rotated system logs (default: 10)")
        print(f"  --logsizemax N       Max size of system log file in kB (default: 4096)")
        print(f"  --logdata FILE[,new] Log raw serial data to FILE (default: None)")
        print(f"  --logdatamax N       Max number of rotated data logs (default: 10)")
        print(f"  --logdatasizemax N   Max size of data log file in kB (default: 8192)")
        print("\nINTERFACE & DEBUG:")
        print(f"  --debug              Enable verbose debug messages (default: False)")
        print(f"  --color              Enable rich color interface (default: False)")
        print(f"  --mono               Disable colors even if --color is set (default: False)")
        print(f"  --count              Display Data Counters in status line (default: False)")
        print(f"  --showtransfer [ARG] Display real-time IO data transfer in logs (default: None)")
        print(f"                       Arguments: [ascii|hex[,in|out|all]] (default const: ascii,all)")
        print(f"  -b, --batch          Batch mode: no screen output (default: False)")
        print(f"  --notui              Disable TUI interface (default: False)")
        print(f"  --logbufferlines M   Max lines in system log buffer (default: 2000)")
        print(f"  --transferbufferlines N Max lines in data monitor buffer (default: 2000)")
        print(f"  --version            Show program version and exit")
        print(f"  -h                   Show simple usage one-liner")
        print(f"  --help               Show this detailed help information")
        sys.exit(0)

    if args.version: print(f"{__CODE_NAME__} ({__CODE_VERSION__})"); sys.exit(0)

    # Comprehensive argument validation (before any file is created)
    if not validate_args(args):
        sys.exit(1)

    if args.showtransfer:
        parts = args.showtransfer.split(',')
        if len(parts) >= 1:
            m = parts[0].lower()
            if m in ['ascii', 'hex']: state.transfer_mode = m
        if len(parts) >= 2:
            f = parts[1].lower()
            if f in ['in', 'out', 'all']: state.transfer_filter = f

    state.log_file_path, state.logdata_file_path = _get_log_filename(args.log, args.logmax), _get_log_filename(args.logdata, args.logdatamax)
    if sys.platform == "win32" and not args.batch: os.system('color')

    # Prepare the SSL context first so that a certificate problem is reported
    # on the plain console and not hidden behind the TUI.
    ctx = None
    if args.secauto or args.sec:
        try:
            ctx = build_ssl_context(args)
        except Exception as e:
            print(f"[ERROR] SSL setup failed: {e}")
            sys.exit(1)

    state.server_start_time = time.time(); refresh_screen()
    log_msg("# --- SoE server is starting ---", Colors.GREEN)
    
    ssl_status = "DISABLED"
    if args.secauto: ssl_status = "ENABLED (Auto-Self-Signed)"
    elif args.sec: ssl_status = "ENABLED (Certificate File)"
    log_msg(f"Config: SSL={ssl_status} | Port={args.port} | ComPort={args.comport or ('PIPE:' + str(args.namedpipe))} | Line={args.baud} {args.line}", Colors.YELLOW)
    if args.cfgfile: log_msg(f"Config: Loaded configuration file {args.cfgfile}", Colors.YELLOW)

    startup_ts = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    log_msg(f"Action: Server started at {startup_ts} (Version: {__CODE_VERSION__})", Colors.GREEN)
    
    if not args.batch and not args.notui:
        if sys.platform == "win32" or _kb_setup_terminal():
            threading.Thread(target=kb_handler, daemon=True).start()

    exit_code = 0
    last_error = None
    try:
        while state.keep_running:
            ser = listen_sock = None
            try:
                # Initialize serial port or named pipe
                if args.namedpipe:
                    log_msg(f"Action: Opening Named Pipe: {args.namedpipe}", Colors.GREEN, is_debug=True)
                    ser = NamedPipeWrapper(args.namedpipe)
                    log_msg(f"Success: Named Pipe opened: {args.namedpipe}", Colors.GREEN)
                    # Update comport display name for status line
                    args.comport = f"PIPE:{args.namedpipe}"
                else:
                    log_msg(f"Action: Opening serial port {args.comport} ({args.baud} {args.line})", Colors.GREEN, is_debug=True)
                    ser = open_serial_port(args)
                    log_msg(f"Success: Serial port opened: {args.comport}", Colors.GREEN, is_debug=True)

                listen_sock = create_listen_socket(args)
                last_error = None
                while state.keep_running and not state.reload_requested:
                    state.client_active, state.disconnect_requested, state.client_type, state.client_ver, state.remote_params, state.session_stats = False, False, "??", "", "?? ?? ??", {"in": 0, "out": 0}
                    state.local_ip = args.address if (args.address and args.address != "0.0.0.0") else "0.0.0.0"
                    state.remote_ip, state.remote_port = "???", "???"
                    update_status_line(); conn = None
                    log_msg("Status: Waiting for connection...", Colors.WHITE)
                    while state.keep_running and not state.reload_requested:
                        try: 
                            conn, addr = listen_sock.accept()
                            state.remote_ip, state.remote_port = addr[0], addr[1]   # IPv6 addresses have 4 fields
                            state.local_ip = conn.getsockname()[0]
                            state.client_active, state.total_sessions = True, state.total_sessions + 1; break
                        except socket.timeout: continue
                    if not conn: break

                    serial_error = run_session(conn, ser, args, ctx)

                    state.client_active = False
                    state.remote_ip, state.remote_port = "???", "???"
                    state.local_ip = args.address if (args.address and args.address != "0.0.0.0") else "0.0.0.0"
                    update_status_line()
                    if serial_error:
                        # The serial device failed (e.g. USB adapter unplugged): re-open it
                        raise OSError(f"Serial port error: {serial_error}")
            except FatalServerError as e:
                log_msg(f"Fatal Error: {e}", Colors.RED)
                exit_code = 1; state.keep_running = False
            except Exception as e:
                if state.keep_running:
                    msg = f"Error: {e}"
                    if msg != last_error:       # do not flood the log while retrying
                        log_msg(msg, Colors.RED); last_error = msg
                    for _ in range(20):         # retry in 2 s, stay responsive to CTRL-C
                        if not state.keep_running: break
                        time.sleep(0.1)
            finally:
                try:
                    if ser: ser.close()
                except Exception: pass
                try:
                    if listen_sock: listen_sock.close()
                except Exception: pass
    finally:
        _kb_restore_terminal()
        if not args.batch:
            if not args.notui:
                cols, rows = _get_term_size(); sys.stdout.write(f"\033[{rows+1};1H\n")
            total_duration = datetime.timedelta(seconds=int(time.time() - state.server_start_time))
            print(f"\n{__TXT_SUMMARY__}\n{__CODE_NAME__}")
            if not state.keep_running:
                print(f"Server shutdown initiated by user (CTRL-C detected).")
            print(f"Server uptime: {total_duration}")
            print(f"Total sessions: {state.total_sessions} | Data IN: {state.stats['in']}, OUT: {state.stats['out']}")
            print(f"End time: {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
    sys.exit(exit_code)

if __name__ == "__main__": main()
