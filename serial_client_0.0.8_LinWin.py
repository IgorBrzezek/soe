# ==============================================================================
# Serial over Ethernet Client
# Version: 0.0.8 [REVIEW - SINGLE-THREADED I/O, SCRIPTING MODE, ROBUST PROTOCOL]
# Date: 24.12.2026
# Author: Igor Brzezek
# Change Log:
# - 0.0.8: Network I/O moved into one select() loop: no more concurrent writes to
#           an SSL socket from several threads, clean shutdown from any place and
#           the terminal is always restored (previously a remote close could leave
#           the terminal in raw mode / hang until a key was pressed).
#           Protocol commands are parsed from the byte stream (fragmented or glued
#           to data); data is passed through as bytes (no UTF-8 corruption when a
#           multi-byte character is split between TCP segments).
#           Works when stdin is not a terminal (scripting: echo "show ver" | client);
#           new --wait option, new --version option, exit codes (0 ok, 1 error).
#           Config file: typed values (a password such as "1" or "yes" is no longer
#           converted to True, port = 1 stays an integer), unknown keys are reported,
#           inline comments supported. IPv6 / host names via create_connection().
#           --keepalive 0 now disables keepalives (it used to flood the server).
#           SIGWINCH no longer deadlocks the screen output.
#           TCP_NODELAY (lower typing latency) and TCP keepalive enabled.
#           Connection errors are reported without Python tracebacks.
# - 0.0.56: Added --cfgfile option to read all CLI parameters from configuration file
#           Configuration file uses simple key=value format
#           CLI parameters override configuration file values
# - 0.0.55: Fixed protocol compliance - client now responds to __#GET_KA_TIMEOUT#__
#           Fixed get_server_info_ask() - now properly handles server requests first
#           Fixed Windows --echo crash when pressing arrow keys (ANSI sequences)
#           Fixed --count option - now accurately tracks raw bytes sent and received.
# - 0.0.54: Disabled ANSI filtering - RouterOS needs ANSI for colors and command history
#           Arrow keys now work perfectly with full colors and prompt preservation
# - 0.0.53: Fixed Windows extended key handling - now converts to ANSI escape sequences
#           Windows: \xe0\x48 -> ANSI: \x1b[A (Arrow Up), etc.
# - 0.0.52: Fixed Windows extended key handling (arrow keys, function keys, etc.)
#           Now properly sends 2-byte sequences for extended keys (e.g., \xe0\x48 for Up)
# - 0.0.51: Enhanced ANSI escape sequence filtering to fix RouterOS logout bug.
#           Added filtering for cursor home variations (\x1b[H, \x1b[;H, etc.)
#           Added filtering for alternate screen buffer switching (\x1b[?1049[hl])
# - 0.0.50: Initial version with TUI, ANSI filtering, and SSL support.
# ==============================================================================

import sys
import os
import socket
import ssl
import threading
import time
import argparse
import platform
import signal
import re
import select
import queue

# --- Platform Specific Keyboard Handling ---
if sys.platform == "win32":
    import msvcrt
else:
    import tty
    import termios

# --- Author ---
__APP_NAME__    = "Serial over Ethernet Client"
__CODE_VERSION__ = "0.0.8"
__CODE_DATE__    = "24.12.2026"
__CODE_AUTHOR__ = "Igor Brzezek"
__CODE_GITHUB__ = "https://github.com/igorbrzezek"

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

CONNECT_TIMEOUT = 5         # seconds to establish the TCP connection / SSL handshake
SOCKET_TIMEOUT  = 10        # seconds before a stalled send is aborted
MAX_PENDING_CMD = 1024      # longest unfinished protocol command that is held back
ASK_TIMEOUT     = 3         # seconds the --ask query waits for the server answer

# --- Constants & Protocol Commands ---
class Colors:
    RESET       = "\033[0m"
    RED         = "\033[91m"
    GREEN       = "\033[92m"
    YELLOW      = "\033[93m"
    CYAN        = "\033[96m"
    MAGENTA     = "\033[95m"
    WHITE       = "\033[97m"
    BG_BLUE     = "\033[44m"
    BG_RED      = "\033[41m"
    INVERSE     = "\033[7m"
    CLEAR_LINE  = "\033[K"
    CLEAR_SCR   = "\033[2J\033[H"
    SAVE_CUR    = "\033[s"
    RESTORE_CUR = "\033[u"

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

# --- Protocol framing -----------------------------------------------------------
# Commands look like  __#NAME#__  or  __#NAME_value#__  and are mixed into the raw
# serial data stream. TCP keeps no message boundaries, so a command can arrive
# together with data, glued to another command or split over several segments.
_CMD_RE = re.compile(rb'__#.*?#__', re.DOTALL)
# An escape sequence that is cut off at the end of a chunk (e.g. ESC [ 1 ;)
_PARTIAL_ESC_RE = re.compile(rb'\x1b(?:\[[0-9;?]*)?$')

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

class SoEClient:
    def __init__(self, args):
        self.args = args
        self.sock = None
        self.keep_running = True
        self.exit_code = 0
        self.final_message = None       # printed to stderr after the terminal was restored
        self.notify_server = True       # send __#DISCONNECT#__ on exit (not if the server closed)
        self.remote_params = "?? ?? ??"
        self.server_version = "?.?.?"
        self.local_ip = "0.0.0.0"
        self.local_port = 0
        self.sec_mode = "!! RAW !!"
        self.sent_count = 0
        self.recv_count = 0
        self.cols, self.rows = self._get_term_size()
        self.hostname = platform.node()
        self.rx_pending = b""           # unfinished protocol command from the previous chunk
        self.rx_pending_since = 0.0
        self.resize_requested = False
        self.mid_escape = False         # last output chunk ended inside an ANSI escape sequence
        self._status_key = None         # what is currently drawn in the status lines
        self._last_status_draw = 0.0
        self._term_saved = None         # POSIX terminal settings to restore on exit
        self._tui_active = False
        self.stdin_is_tty = sys.stdin.isatty()
        self.win_queue = queue.Queue()  # Windows: bytes typed / piped into stdin

        signal.signal(signal.SIGINT, self._handle_sigint)
        if platform.system() != "Windows":
            signal.signal(signal.SIGWINCH, self._handle_sigwinch)
            signal.signal(signal.SIGTERM, self._handle_sigint)

    # ------------------------------------------------------------------ helpers
    def _get_term_size(self):
        try:
            sz = os.get_terminal_size()
            if sz.columns > 0 and sz.lines > 0:
                return sz.columns, sz.lines
        except OSError:
            pass
        return 80, 24      # not a terminal or a terminal reporting size 0x0

    def _handle_sigint(self, signum, frame):
        # Only set flags here; the main loop performs the clean shutdown.
        self.request_stop()

    def _handle_sigwinch(self, signum, frame):
        # Never draw from a signal handler (the interrupted code may be drawing).
        self.resize_requested = True

    def request_stop(self, message=None, code=0, notify_server=True):
        """Ask the main loop to terminate. The first caller defines the exit status."""
        if self.keep_running:
            self.keep_running = False
            self.final_message = message
            self.exit_code = code
            self.notify_server = notify_server

    def _send(self, data):
        """Send bytes to the server; a failure terminates the session."""
        if not self.sock:
            return False
        try:
            self.sock.sendall(data)
            return True
        except OSError as e:
            self.request_stop(f"Connection lost: {e}", 1, notify_server=False)
            return False

    def _make_ssl_context(self):
        ctx = ssl.create_default_context(ssl.Purpose.SERVER_AUTH)
        # Self-signed server certificates are the norm for SoE: encrypt, but do not verify.
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        if self.args.sec:
            cert_file, key_file = [p.strip() for p in self.args.sec.split(',')]
            ctx.load_cert_chain(certfile=cert_file, keyfile=key_file)
        return ctx

    def _connect(self):
        """Open the TCP (and optional SSL) connection. Returns the socket.
        Raises OSError / ssl.SSLError on failure."""
        raw_sock = socket.create_connection((self.args.host, self.args.port), timeout=CONNECT_TIMEOUT)
        try:
            self.local_ip, self.local_port = raw_sock.getsockname()[:2]
            raw_sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            raw_sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        except OSError:
            pass
        if self.args.secauto or self.args.sec:
            try:
                sock = self._make_ssl_context().wrap_socket(raw_sock, server_hostname=self.args.host)
            except Exception:
                raw_sock.close()
                raise
            self.sec_mode = "SEC(C)" if self.args.sec else "SEC(A)"
        else:
            sock = raw_sock
            self.sec_mode = "!! RAW !!"
        sock.settimeout(SOCKET_TIMEOUT)
        return sock

    def _handshake_messages(self):
        """Identification, optional password and information requests sent right after connecting."""
        msgs = [f"__#CL_VER_{__CODE_VERSION__}#__".encode()]
        if self.args.pwd:
            msgs.append(f"__#PWD_{self.args.pwd}#__".encode())
        msgs += [GETVER_CMD, ASK_CMD]
        return b"".join(msgs)

    # --------------------------------------------------------------- terminal UI
    def _on_resize(self):
        new_cols, new_rows = self._get_term_size()
        if new_cols != self.cols or new_rows != self.rows:
            self.cols, self.rows = new_cols, new_rows
            if self._tui_active:
                # Recalculate and reapply scrolling region on resize
                self._setup_scrolling_region()
                self.update_status_line(force=True)

    def _setup_scrolling_region(self):
        """Setup scrolling region to protect status lines"""
        out = sys.stdout
        # Clear screen
        out.write(Colors.CLEAR_SCR)
        # Set scrolling region
        # If --nohead: scrolling region is from line 1 to (rows-1)
        # If not --nohead: scrolling region is from line 2 to (rows-1)
        top_margin = 1 if self.args.nohead else 2
        bot_margin = max(top_margin, self.rows - 1)
        out.write(f"\033[{top_margin};{bot_margin}r")
        # Move cursor to first line of scrolling region
        out.write(f"\033[{top_margin};1H")
        out.flush()

    def update_status_line(self, force=False):
        if self.args.notui or not self._tui_active:
            return
        # Redraw only when something changed and never in the middle of a remote escape sequence
        key = (self.cols, self.rows, self.server_version, self.remote_params, self.sec_mode,
               self.local_ip, self.local_port, self.recv_count if self.args.count else 0,
               self.sent_count if self.args.count else 0)
        if not force and key == self._status_key:
            return
        if self.mid_escape and not force:
            return
        if not force and time.time() - self._last_status_draw < 0.1:
            return      # at most 10 redraws per second while data is streaming
        self._status_key = key
        self._last_status_draw = time.time()

        # Build and write status lines using absolute positioning
        # Scrolling region protects these lines from being overwritten
        
        # --- TOP STATUS LINE ---
        top_line = ""
        if not self.args.nohead:
            top_plain = f" {__APP_NAME__} ({__CODE_VERSION__}) | {self.sec_mode} | Running on {self.hostname} "
            if self.args.color:
                s_col = UiColors._UI_COL_SEC_ if "SSL" in self.sec_mode or "SEC" in self.sec_mode else UiColors._UI_COL_RAW_
                s_bg = UiColors._UI_COL_BG_STATUSLINE_ if "SSL" in self.sec_mode or "SEC" in self.sec_mode else UiColors._UI_COL_RAW_BG_
                top_styled = (f" {UiColors._UI_COL_FG_STATUSLINE_}{__APP_NAME__} ({UiColors._UI_COL_CL_VERSION_}{__CODE_VERSION__}{UiColors._UI_COL_FG_STATUSLINE_}) | "
                              f"{s_bg}{s_col}{self.sec_mode}{UiColors._UI_COL_BG_STATUSLINE_}{UiColors._UI_COL_FG_STATUSLINE_} | "
                              f"Running on {UiColors._UI_COL_LIP_}{self.hostname}{UiColors._UI_COL_FG_STATUSLINE_} ")
                top_line = f"{UiColors._UI_COL_BG_STATUSLINE_}{top_styled.ljust(self.cols + (len(top_styled) - len(top_plain)))}{Colors.RESET}"
            else:
                top_line = f"{Colors.INVERSE}{top_plain.ljust(self.cols)}{Colors.RESET}"

        # --- BOTTOM STATUS LINE ---
        l_ip, l_port = self.local_ip, self.local_port
        r_ip, r_port = self.args.host, self.args.port
        
        bot_plain = (f" SRV ({self.server_version}) | L: {l_ip}:{l_port} | "
                      f"R: {r_ip}:{r_port} | S: {self.remote_params} ")
        
        if self.args.count:
            bot_plain += f"| IN:{self.recv_count} OUT:{self.sent_count} "
        
        if self.args.color:
            t_col = UiColors._UI_COL_FG_STATUSLINE_
            bot_styled = (f" {t_col}SRV ({UiColors._UI_COL_CL_VERSION_}{self.server_version}{t_col}) | "
                           f"L: {UiColors._UI_COL_LIP_}{l_ip}{t_col}:{UiColors._UI_COL_LPORT_}{l_port}{t_col} | "
                           f"R: {UiColors._UI_COL_RIP_}{r_ip}{t_col}:{UiColors._UI_COL_RPORT_}{r_port}{t_col} | "
                           f"S: {UiColors._UI_COL_RPORTSPEED_}{self.remote_params}{t_col} ")
            
            if self.args.count:
                bot_styled += f"| IN:{self.recv_count} OUT:{self.sent_count} "
            
            bot_line = f"{UiColors._UI_COL_BG_STATUSLINE_}{t_col}{bot_styled.ljust(self.cols + (len(bot_styled) - len(bot_plain)))}{Colors.RESET}"
        else:
            bot_line = f"{Colors.INVERSE}{bot_plain.ljust(self.cols)}{Colors.RESET}"

        out = sys.stdout
        # Save current cursor position (using DEC method which is more reliable)
        out.write("\0337\033[?7l")
        # Write top status line (outside scrolling region)
        if not self.args.nohead:
            out.write(f"\033[1;1H{top_line}")
        # Write bottom status line (outside scrolling region)
        out.write(f"\033[{self.rows};1H{bot_line}")
        # Re-enable line wrap and restore cursor position (back to scrolling region)
        out.write("\033[?7h\0338")
        out.flush()

    # ---------------------------------------------------------- terminal control
    def _enter_raw_mode(self):
        """Switch the local terminal to raw mode (POSIX). No-op if stdin is no terminal."""
        if sys.platform == "win32" or not self.stdin_is_tty:
            return
        fd = sys.stdin.fileno()
        self._term_saved = termios.tcgetattr(fd)
        tty.setraw(fd)

    def _cleanup(self):
        """Restore the terminal and close the connection (called once from run())."""
        if self.sock:
            if self.notify_server:
                try: self.sock.sendall(DISCONNECT_CMD)
                except OSError: pass
            try: self.sock.close()
            except OSError: pass
            self.sock = None
        if self._term_saved is not None:
            try: termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, self._term_saved)
            except Exception: pass
            self._term_saved = None
        if self._tui_active:
            sys.stdout.write("\033[r")                   # reset scrolling region
            sys.stdout.write(f"\033[{self.rows};1H\r\n")  # move below the status line
            sys.stdout.flush()
            self._tui_active = False
        if self.final_message:
            sys.stderr.write(self.final_message + "\n")
            sys.stderr.flush()

    # ----------------------------------------------------------- protocol input
    def _handle_command(self, cmd):
        """Process one protocol command received from the server."""
        inner = cmd[3:-3]
        if cmd == GETVER_CMD:
            self._send(f"__#CL_VER_{__CODE_VERSION__}#__".encode())
        elif cmd == GET_KA_TIMEOUT_CMD:
            self._send(f"__#MY_KA_TIMEOUT_{self.args.keepalive}#__".encode())
        elif inner.startswith(b'SRV_VER_'):
            self.server_version = inner[len(b'SRV_VER_'):].decode(errors='replace')
        elif inner.startswith(b'COM_PARAMS_'):
            self.remote_params = inner[len(b'COM_PARAMS_'):].decode(errors='replace').strip()
        elif cmd == BAD_PWD_MSG:
            self.request_stop(f"{Colors.RED}[ERROR] Invalid password.{Colors.RESET}", 1, notify_server=False)
        elif cmd == SEC_ERROR_MSG:
            self.request_stop(f"{Colors.RED}[ERROR] Security error reported by the server.{Colors.RESET}", 1, notify_server=False)
        elif cmd == BLOCKED_MSG:
            self.request_stop(f"{Colors.RED}[ERROR] Your IP address is blocked by the server.{Colors.RESET}", 1, notify_server=False)
        elif cmd == DISCONNECT_CMD:
            self.request_stop("Disconnected by the server.", 0, notify_server=False)
        # everything else (ASK_COM_PARAMS, KEEPALIVE, MY_KA_TIMEOUT...) needs no reaction

    def _write_stdout(self, payload):
        """Write raw bytes from the remote device to the local terminal."""
        try:
            sys.stdout.buffer.write(payload)
            sys.stdout.buffer.flush()
        except (BrokenPipeError, ValueError):
            self.request_stop(None, 0)
            return
        self.mid_escape = bool(_PARTIAL_ESC_RE.search(payload[-16:]))

    def _on_network_data(self):
        try:
            data = self.sock.recv(16384)
        except (socket.timeout, ssl.SSLWantReadError, ssl.SSLWantWriteError):
            return
        except OSError as e:
            self.request_stop(f"Connection lost: {e}", 1, notify_server=False)
            return
        if not data:
            self.request_stop("Connection closed by the server.", 0, notify_server=False)
            return
        # Count raw traffic before protocol filtering
        self.recv_count += len(data)
        commands, payload, self.rx_pending = extract_commands(self.rx_pending + data)
        if self.rx_pending:
            self.rx_pending_since = time.time()
        for cmd in commands:
            self._handle_command(cmd)
        if payload:
            self._write_stdout(payload)

    def _flush_stale_pending(self):
        """A '__#' that is never completed is ordinary data - show it after a short while."""
        if self.rx_pending and time.time() - self.rx_pending_since > 0.5:
            payload, self.rx_pending = self.rx_pending, b""
            self._write_stdout(payload)

    # ---------------------------------------------------------- keyboard / stdin
    def _convert_windows_key(self, key):
        """Convert Windows extended key sequences to ANSI escape sequences"""
        # Windows extended keys: \xe0\x<code> or \x00\x<code>
        if len(key) != 2 or key[0] not in (0x00, 0xe0):
            return key
        
        key_code = key[1]
        key_map = {
            # Arrow keys
            0x48: b'\x1b[A',  # Up
            0x50: b'\x1b[B',  # Down
            0x4B: b'\x1b[D',  # Left
            0x4D: b'\x1b[C',  # Right
            
            # Home/End
            0x47: b'\x1b[H',  # Home
            0x4F: b'\x1b[F',  # End
            
            # Insert/Delete
            0x52: b'\x1b[2~',  # Insert
            0x53: b'\x1b[3~',  # Delete
            
            # Page Up/Down
            0x49: b'\x1b[5~',  # Page Up
            0x51: b'\x1b[6~',  # Page Down
            
            # Function keys (F1-F10 with \x00 prefix)
            0x3B: b'\x1bOP',  # F1
            0x3C: b'\x1bOQ',  # F2
            0x3D: b'\x1bOR',  # F3
            0x3E: b'\x1bOS',  # F4
            0x3F: b'\x1b[15~',  # F5
            0x40: b'\x1b[17~',  # F6
            0x41: b'\x1b[18~',  # F7
            0x42: b'\x1b[19~',  # F8
            0x43: b'\x1b[20~',  # F9
            0x44: b'\x1b[21~',  # F10
        }
        
        return key_map.get(key_code, key)

    def _forward_input(self, data):
        """Send locally typed / piped bytes to the server (optionally echoing them)."""
        if self.stdin_is_tty:
            # Raw mode: CTRL-C arrives as a byte and terminates the client
            if b'\x03' in data:
                data = data.split(b'\x03', 1)[0]
                self.request_stop(None, 0)
                if not data:
                    return
        else:
            data = data.replace(b'\r\n', b'\r').replace(b'\n', b'\r')   # LF -> CR (device Enter key)
        if self.args.echo:
            self._write_stdout(data)
        if self._send(data):
            self.sent_count += len(data)

    def _stdin_reader_thread(self):
        """Windows only: blocking reader used when stdin is a pipe/file (msvcrt works for consoles only)."""
        while True:
            chunk = sys.stdin.buffer.read1(1024)
            self.win_queue.put(chunk)
            if not chunk:
                return

    def _poll_windows_keyboard(self, state):
        """Windows: collect console keys / piped input. state['eof'] is set at end of piped input."""
        if self.stdin_is_tty:
            while msvcrt.kbhit():
                char = msvcrt.getch()
                if char in (b'\x00', b'\xe0'):
                    char = self._convert_windows_key(char + msvcrt.getch())
                self._forward_input(char)
        else:
            try:
                while True:
                    chunk = self.win_queue.get_nowait()
                    if not chunk:
                        state['eof'] = True
                        return
                    self._forward_input(chunk)
            except queue.Empty:
                pass

    # ------------------------------------------------------------------ main loop
    def _io_loop(self):
        is_win = sys.platform == "win32"
        stdin_fd = None if is_win else sys.stdin.fileno()
        st = {'eof': False}
        eof_deadline = None
        next_keepalive = time.time() + self.args.keepalive if self.args.keepalive > 0 else None
        if is_win and not self.stdin_is_tty:
            threading.Thread(target=self._stdin_reader_thread, daemon=True).start()

        while self.keep_running:
            # --- wait for network data (and stdin on POSIX) ---
            try:
                if isinstance(self.sock, ssl.SSLSocket) and self.sock.pending() > 0:
                    readable = [self.sock]
                else:
                    watch = [self.sock]
                    if stdin_fd is not None and not st['eof']:
                        watch.append(stdin_fd)
                    readable = select.select(watch, [], [], 0.02 if is_win else 0.1)[0]
            except (OSError, ValueError):
                if self.keep_running:
                    self.request_stop("Connection lost.", 1, notify_server=False)
                break

            if self.sock in readable:
                self._on_network_data()
            if stdin_fd is not None and stdin_fd in readable and self.keep_running:
                try:
                    chunk = os.read(stdin_fd, 1024)
                except OSError:
                    chunk = b""
                if chunk:
                    self._forward_input(chunk)
                else:
                    st['eof'] = True        # end of piped input (or terminal closed)
                    if self.stdin_is_tty:
                        self.request_stop(None, 0)
            if is_win and self.keep_running:
                self._poll_windows_keyboard(st)

            # --- scripting mode: keep receiving for a moment after the input ended ---
            if st['eof'] and not self.stdin_is_tty and eof_deadline is None:
                eof_deadline = time.time() + self.args.wait
            if eof_deadline is not None and time.time() >= eof_deadline:
                self.request_stop(None, 0)

            # --- periodic work ---
            now = time.time()
            if next_keepalive is not None and now >= next_keepalive:
                self._send(KEEPALIVE_CMD)
                next_keepalive = now + self.args.keepalive
            self._flush_stale_pending()
            if self.resize_requested or is_win or self._tui_active:
                self.resize_requested = False
                self._on_resize()
            self.update_status_line()

    # --------------------------------------------------------------- --ask query
    def get_server_info_ask(self):
        res = {"version": "Unknown", "params": "Unknown", "error": None}
        sock = None
        try:
            sock = self._connect()
            sock.sendall(self._handshake_messages())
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
                    # Answer the requests the server sends right after connecting
                    if cmd == GETVER_CMD:
                        sock.sendall(f"__#CL_VER_{__CODE_VERSION__}#__".encode())
                    elif cmd == GET_KA_TIMEOUT_CMD:
                        sock.sendall(f"__#MY_KA_TIMEOUT_{self.args.keepalive}#__".encode())
                    elif inner.startswith(b'SRV_VER_'):
                        res["version"] = inner[len(b'SRV_VER_'):].decode(errors='replace')
                    elif inner.startswith(b'COM_PARAMS_'):
                        res["params"] = inner[len(b'COM_PARAMS_'):].decode(errors='replace').strip()
                    elif cmd == BAD_PWD_MSG:
                        res["error"] = "Invalid password."
                if res["error"] or (res["version"] != "Unknown" and res["params"] != "Unknown"):
                    break
            try: sock.sendall(DISCONNECT_CMD)
            except OSError: pass
        except (OSError, ssl.SSLError) as e:
            res["error"] = str(e)
        finally:
            if sock:
                try: sock.close()
                except OSError: pass
        return res

    def run(self):
        """Run the client. Returns the process exit code."""
        if self.args.ask:
            print(f"Querying {self.args.host}:{self.args.port}...")
            info = self.get_server_info_ask()
            if info["error"]:
                print(f"Error during --ask: {info['error']}", file=sys.stderr)
                return 1
            print(f"Server Version : {info['version']}")
            print(f"Remote Serial  : {info['params']}")
            return 0 if info["version"] != "Unknown" else 1

        try:
            self.sock = self._connect()
        except (OSError, ssl.SSLError) as e:
            print(f"Connection to {self.args.host}:{self.args.port} failed: {e}", file=sys.stderr)
            return 1

        try:
            self.sock.sendall(self._handshake_messages())
            self._enter_raw_mode()
            if not self.args.notui and sys.stdout.isatty():
                self._tui_active = True
                # Setup scrolling region to protect status lines and show the initial status
                self._setup_scrolling_region()
                self.update_status_line(force=True)
            self._io_loop()
        except (OSError, ssl.SSLError) as e:
            self.request_stop(f"Connection failed: {e}", 1, notify_server=False)
        finally:
            self._cleanup()
        return self.exit_code

# ------------------------------------------------------------------ configuration
# key -> type used when the value comes from the configuration file
CONFIG_TYPES = {
    'host': str, 'port': int, 'keepalive': int, 'wait': int, 'pwd': str, 'sec': str,
    'secauto': bool, 'color': bool, 'notui': bool, 'nohead': bool, 'echo': bool,
    'count': bool, 'ask': bool,
}
_TRUE_VALUES = ('true', 'yes', 'on', '1')
_FALSE_VALUES = ('false', 'no', 'off', '0')

def read_config_file(cfgfile):
    """Read a key=value configuration file and return a dictionary of typed parameters.
    Values are converted according to CONFIG_TYPES, so a password like '1' or 'yes'
    stays a string and a port stays an integer."""
    config = {}
    try:
        with open(cfgfile, 'r', encoding='utf-8') as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        print(f"Error: Configuration file '{cfgfile}' not found.", file=sys.stderr)
        sys.exit(1)
    except (OSError, UnicodeDecodeError) as e:
        print(f"Error reading configuration file: {e}", file=sys.stderr)
        sys.exit(1)

    for lineno, line in enumerate(lines, 1):
        line = line.strip()
        # Skip comments, empty lines and [section] headers (shared with server style files)
        if not line or line.startswith('#') or line.startswith(';') or (line.startswith('[') and line.endswith(']')):
            continue
        if '=' not in line:
            print(f"Warning: {cfgfile}:{lineno}: ignoring line without '=': {line}", file=sys.stderr)
            continue
        key, value = line.split('=', 1)
        key, value = key.strip().lower(), value.strip()
        # Remove quotes if present, otherwise drop an inline comment ("value  # comment")
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]
        else:
            value = re.split(r'\s+#', value, maxsplit=1)[0].strip()
        if key not in CONFIG_TYPES:
            print(f"Warning: {cfgfile}:{lineno}: unknown option '{key}' ignored", file=sys.stderr)
            continue
        typ = CONFIG_TYPES[key]
        if typ is bool:
            if value.lower() in _TRUE_VALUES:
                config[key] = True
            elif value.lower() in _FALSE_VALUES:
                config[key] = False
            else:
                print(f"Error: {cfgfile}:{lineno}: '{key}' must be true/false, got '{value}'", file=sys.stderr)
                sys.exit(1)
        elif typ is int:
            try:
                config[key] = int(value)
            except ValueError:
                print(f"Error: {cfgfile}:{lineno}: '{key}' must be an integer, got '{value}'", file=sys.stderr)
                sys.exit(1)
        else:
            config[key] = value
    return config

class FriendlyArgumentParser(argparse.ArgumentParser):
    """ArgumentParser reporting errors as short '[ERROR] ...' messages (exit code 1)."""
    def error(self, message):
        if message.startswith("unrecognized arguments:"):
            print(f"[ERROR] Unrecognized option: {message.split(':', 1)[1].strip()}")
        else:
            print(f"[ERROR] Invalid command line argument: {message}")
        print("Use: --help for full help or -h for usage summary")
        sys.exit(1)

def parse_args():
    # First, create a parser to handle --cfgfile option
    initial_parser = FriendlyArgumentParser(add_help=False, allow_abbrev=False)
    initial_parser.add_argument("--cfgfile")
    initial_args, _ = initial_parser.parse_known_args()
    
    # Read config file if specified
    config = {}
    if initial_args.cfgfile:
        config = read_config_file(initial_args.cfgfile)
        print(f"Loaded configuration from: {initial_args.cfgfile}")
    
    # Create main parser with defaults from config file
    parser = FriendlyArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument("--cfgfile", default=initial_args.cfgfile,
                        help="Read configuration from specified file")
    parser.add_argument("-H", "--host")
    parser.add_argument("-p", "--port", type=int)
    parser.add_argument("--keepalive", type=int)
    parser.add_argument("--wait", type=int)
    parser.add_argument("--secauto", action="store_true", default=None)
    parser.add_argument("--sec")
    parser.add_argument("--pwd")
    parser.add_argument("--color", action="store_true", default=None)
    parser.add_argument("--notui", action="store_true", default=None)
    parser.add_argument("--nohead", action="store_true", default=None)
    parser.add_argument("--echo", action="store_true", default=None)
    parser.add_argument("--count", action="store_true", default=None)
    parser.add_argument("--ask", action="store_true", default=None)
    parser.add_argument("--version", action="store_true", default=False)
    parser.add_argument("-h", action="store_true", default=False)
    parser.add_argument("--help", action="store_true", default=False)
    cli_args = parser.parse_args()

    if cli_args.secauto and cli_args.sec is not None:
        print("[ERROR] Cannot use both --secauto and --sec simultaneously. Choose one SSL method.")
        sys.exit(1)

    # Precedence: built-in values < configuration file < command line
    merged = {'host': None, 'port': None, 'keepalive': 60, 'wait': 2, 'secauto': False, 'sec': None,
              'pwd': None, 'color': False, 'notui': False, 'nohead': False, 'echo': False,
              'count': False, 'ask': False}
    merged.update(config)
    for key, value in vars(cli_args).items():
        if value is not None:
            merged[key] = value
            if key == 'secauto' and value:
                merged['sec'] = None
            elif key == 'sec':
                merged['secauto'] = False
    args = argparse.Namespace(**merged)
    
    if args.h or args.help:
        print(f"{__APP_NAME__} v{__CODE_VERSION__} ({__CODE_DATE__})")
        print(f"Author: {__CODE_AUTHOR__} | GitHub: {__CODE_GITHUB__}")

        if args.h:
            print(f"\nUsage: python serial_client_{__CODE_VERSION__}_LinWin.py -H <host> -p <port> [--cfgfile FILE] [--keepalive SEC] [--pwd PWD] [--secauto] [--sec CERT,KEY] [--color] [--notui] [--nohead] [--echo] [--count] [--wait SEC] [--ask] [--version]")
            sys.exit(0)
            
        if args.help:
            print("\nCONNECTION PARAMETERS:")
            print("  -H, --host ADDR      Remote host name or IP address (IPv4/IPv6)")
            print("  -p, --port PORT      Remote port")
            print("  --cfgfile FILE       Read configuration from specified file")
            print("  --keepalive SEC      Heartbeat interval in seconds, 0 = off (default: 60)")
            print("  --pwd PASSWORD       Authentication password")
            print("\nSECURITY:")
            print("  --secauto            Enable SSL (auto-generated/standard)")
            print("  --sec CERT,KEY       Enable SSL with specific certificate and key files")
            print("\nINTERFACE:")
            print("  --color              Enable TUI status line colors")
            print("  --notui              Disable TUI (status line and screen clearing)")
            print("  --nohead             Hide the top status line (Host info)")
            print("  --echo               Enable local echo of transmitted characters")
            print("  --count              Show sent/received byte counters in status line")
            print("\nSCRIPTING (stdin is not a terminal, e.g. echo 'show version' | client ...):")
            print("  --wait SEC           Keep receiving SEC seconds after the input ended (default: 2)")
            print("                       Input line feeds (LF) are sent as carriage returns (Enter)")
            print("\nSYSTEM COMMANDS:")
            print("  --ask                Query remote server version and serial parameters")
            print("  --version            Show program version and exit")
            print("\nCONFIGURATION FILE FORMAT:")
            print("  The configuration file uses simple key=value format.")
            print("  Boolean values: true/false, yes/no, on/off, 1/0")
            print("  Example: host = 192.168.1.1")
            print("           port = 10001")
            print("           secauto = true")
            sys.exit(0)

    if args.version:
        print(f"{__APP_NAME__} ({__CODE_VERSION__})")
        sys.exit(0)

    if not args.host or not args.port:
        print(f"{__APP_NAME__} v{__CODE_VERSION__}")
        print("Error: The following arguments are required: -H/--host, -p/--port")
        print("Use -h for short usage or --help for details.")
        sys.exit(1)

    # --- value validation ---
    if not (1 <= args.port <= 65535):
        print(f"[ERROR] Invalid port number: {args.port}. Must be between 1 and 65535.")
        sys.exit(1)
    if args.keepalive < 0:
        print(f"[ERROR] Invalid keepalive value: {args.keepalive}. Must be 0 (off) or positive.")
        sys.exit(1)
    if args.wait < 0:
        print(f"[ERROR] Invalid wait value: {args.wait}. Must be 0 or positive.")
        sys.exit(1)
    if args.secauto and args.sec:
        print("[ERROR] Cannot use both --secauto and --sec simultaneously. Choose one SSL method.")
        sys.exit(1)
    if args.sec:
        parts = [p.strip() for p in args.sec.split(',')]
        if len(parts) != 2 or not all(parts):
            print(f"[ERROR] Invalid --sec value: {args.sec!r}. Expected format: CERT_FILE,KEY_FILE")
            sys.exit(1)
        for path in parts:
            if not os.path.isfile(path):
                print(f"[ERROR] SSL file not found: {path}")
                sys.exit(1)

    return args

if __name__ == "__main__":
    if platform.system() == "Windows":
        os.system('color')
        
    cli_args = parse_args()
    client = SoEClient(cli_args)
    sys.exit(client.run())
