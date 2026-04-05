#!/usr/bin/env python3
"""
Pong — local 2-player.
  P1 (left)  : W / S
  P2 (right) : ↑ / ↓
  P  : pause    Q : quit to menu    R : rematch (on game-over screen)
"""
import curses
import random
import time
import json
import socket
import threading

MP_PORT = 55001


def get_lan_ip():
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def send_msg(sock, obj):
    data = json.dumps(obj) + "\n"
    sock.sendall(data.encode())


def recv_lines(sock, buf):
    """Return (list_of_msgs, updated_buf). Caller MUST rebind buf: msgs, buf = recv_lines(sock, buf)"""
    try:
        chunk = sock.recv(4096)
        if not chunk:
            raise OSError("Connection closed")
        buf += chunk.decode(errors="replace")
    except socket.timeout:
        pass
    lines = buf.split("\n")
    buf = lines[-1]
    msgs = []
    for line in lines[:-1]:
        line = line.strip()
        if not line:
            continue
        try:
            msgs.append(json.loads(line))
        except json.JSONDecodeError:
            pass
    return msgs, buf


class SharedState:
    """Thread-safe state container shared between game loop and net I/O thread."""

    def __init__(self):
        self._lock        = threading.Lock()
        self._client_dir  = None   # host reads: last P2 direction received
        self._outbound    = None   # host writes: state dict to send; thread clears on send
        self._game_state  = None   # client reads: latest state from host
        self._pending_dir = None   # client writes: direction to send; thread clears on send
        self._conn_error  = False
        self._error_msg   = ""

    def get_client_dir(self):
        # Intentionally sticky: replays last received direction each tick (held-key behaviour)
        with self._lock:
            return self._client_dir

    def set_client_dir(self, d):
        with self._lock:
            self._client_dir = d

    def get_outbound(self):
        with self._lock:
            v = self._outbound
            self._outbound = None
            return v

    def set_outbound(self, state):
        with self._lock:
            self._outbound = state

    def get_game_state(self):
        with self._lock:
            return self._game_state

    def set_game_state(self, state):
        with self._lock:
            self._game_state = state

    def get_pending_dir(self):
        with self._lock:
            v = self._pending_dir
            self._pending_dir = None
            return v

    def set_pending_dir(self, d):
        with self._lock:
            self._pending_dir = d

    def signal_error(self, msg):
        with self._lock:
            self._conn_error = True
            self._error_msg  = msg

    def has_error(self):
        with self._lock:
            return self._conn_error

    def get_error(self):
        """Return (has_error: bool, msg: str) atomically."""
        with self._lock:
            return self._conn_error, self._error_msg

    def get_error_msg(self):
        with self._lock:
            return self._error_msg


def net_thread_host(sock, shared):
    """Daemon thread for host: receive client dir, send outbound state."""
    buf = ""
    while True:
        try:
            msgs, buf = recv_lines(sock, buf)
            for msg in msgs:
                if msg.get("type") == "dir":
                    shared.set_client_dir(msg.get("dir"))
            state = shared.get_outbound()
            if state is not None:
                send_msg(sock, state)
        except OSError:
            shared.signal_error("Opponent disconnected")
            return


def net_thread_client(sock, shared):
    """Daemon thread for client: send pending dir, receive game state."""
    buf = ""
    while True:
        try:
            msgs, buf = recv_lines(sock, buf)
            for msg in msgs:
                if msg.get("type") == "state":
                    shared.set_game_state(msg)
            d = shared.get_pending_dir()
            if d is not None:
                send_msg(sock, {"type": "dir", "dir": d})
        except OSError:
            shared.signal_error("Connection lost")
            return


def _draw_pong_menu(screen, title, options, cursor):
    """Draw a centered double-border menu box. Returns key pressed."""
    screen.clear()
    my, mx = screen.getmaxyx()
    bw = max(max(len(t) for t in title) if title else 0,
             max(len(o) + 4 for o in options) if options else 0) + 6
    bw = max(bw, 30)
    bh = len(title) + 1 + len(options) + 2
    bt = max(0, (my - bh) // 2)
    bl = max(0, (mx - bw) // 2)
    tl, tr, bbl, br, h, v = '╔', '╗', '╚', '╝', '═', '║'
    try:
        screen.addstr(bt, bl, tl + h * (bw - 2) + tr)
        screen.addstr(bt + bh - 1, bl, bbl + h * (bw - 2) + br)
        for r in range(1, bh - 1):
            screen.addstr(bt + r, bl, v)
            screen.addstr(bt + r, bl + bw - 1, v)
        for i, line in enumerate(title):
            screen.addstr(bt + 1 + i, bl + 2, line[:bw - 4])
        sep = bt + 1 + len(title)
        screen.addstr(sep, bl + 1, '─' * (bw - 2))
        for i, opt in enumerate(options):
            row   = sep + 1 + i
            pre   = "> " if i == cursor else "  "
            attr  = curses.A_REVERSE if i == cursor else curses.A_NORMAL
            screen.addstr(row, bl + 3, (pre + opt)[:bw - 6], attr)
    except curses.error:
        pass
    screen.refresh()
    return screen.getch()


def show_host_screen(screen):
    """Bind TCP port, show LAN IP, block until client connects. Returns client socket or None."""
    ip = get_lan_ip()
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        srv.bind(("", MP_PORT))
        srv.listen(1)
        srv.settimeout(0.3)
    except OSError as e:
        _draw_overlay(screen, [f"  Bind error: {e}  ", "", "  [any key] Back  "])
        srv.close()
        return None

    screen.nodelay(True)
    while True:
        screen.clear()
        my, mx = screen.getmaxyx()
        lines = [
            "  HOST GAME  ",
            "",
            f"  Your IP : {ip}  ",
            f"  Port    : {MP_PORT}  ",
            "",
            "  Waiting for player...  ",
            "",
            "  [Q] Cancel  ",
        ]
        bw = max(len(l) for l in lines) + 4
        bh = len(lines) + 2
        bt = max(0, (my - bh) // 2)
        bl = max(0, (mx - bw) // 2)
        tl, tr, bbl, br, h, v = '╔', '╗', '╚', '╝', '═', '║'
        try:
            screen.addstr(bt, bl, tl + h * (bw - 2) + tr)
            screen.addstr(bt + bh - 1, bl, bbl + h * (bw - 2) + br)
            for r in range(1, bh - 1):
                screen.addstr(bt + r, bl, v)
                screen.addstr(bt + r, bl + bw - 1, v)
            for i, line in enumerate(lines):
                screen.addstr(bt + 1 + i, bl + 2, line[:bw - 4])
        except curses.error:
            pass
        screen.refresh()

        k = screen.getch()
        if k in (ord('q'), 27):
            srv.close()
            screen.nodelay(False)
            return None

        try:
            client_sock, _ = srv.accept()
            srv.close()
            screen.nodelay(False)
            return client_sock
        except socket.timeout:
            pass


def show_join_screen(screen):
    """Text-input screen for host IP. Returns connected socket or None."""
    screen.nodelay(False)
    ip_buf = ""
    err    = ""

    while True:
        screen.clear()
        my, mx = screen.getmaxyx()
        prompt  = f"  IP: {ip_buf}_  "
        lines   = [
            "  JOIN GAME  ",
            "",
            prompt,
            "",
        ]
        if err:
            lines += [f"  {err}  ", ""]
        lines += ["  [Enter] Connect   [Esc] Back  "]

        bw = max(len(l) for l in lines) + 4
        bh = len(lines) + 2
        bt = max(0, (my - bh) // 2)
        bl = max(0, (mx - bw) // 2)
        tl, tr, bbl, br, h, v = '╔', '╗', '╚', '╝', '═', '║'
        try:
            screen.addstr(bt, bl, tl + h * (bw - 2) + tr)
            screen.addstr(bt + bh - 1, bl, bbl + h * (bw - 2) + br)
            for r in range(1, bh - 1):
                screen.addstr(bt + r, bl, v)
                screen.addstr(bt + r, bl + bw - 1, v)
            for i, line in enumerate(lines):
                screen.addstr(bt + 1 + i, bl + 2, line[:bw - 4])
        except curses.error:
            pass
        screen.refresh()

        k = screen.getch()
        if k in (10, 13):          # Enter
            if not ip_buf:
                continue
            sock = None
            try:
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                sock.settimeout(5)
                sock.connect((ip_buf, MP_PORT))
                sock.settimeout(0.05)
                return sock
            except socket.timeout:
                err = "Timed out — is the host running?"
                if sock is not None:
                    sock.close()
            except OSError as e:
                err = str(e)[:40]
                if sock is not None:
                    sock.close()
        elif k == 27:              # Esc
            return None
        elif k in (curses.KEY_BACKSPACE, 127, 8):
            ip_buf = ip_buf[:-1]
            err    = ""
        elif 32 <= k <= 126:
            ip_buf += chr(k)
            err     = ""


def game_loop_mp_host(screen, client_sock):
    """Authoritative game loop. Runs physics, sends state to client each tick."""
    curses.curs_set(0)
    screen.nodelay(True)
    client_sock.settimeout(0.05)

    top, left, h, w = _get_area(screen)
    it  = top  + 2
    il  = left + 1
    ih  = h    - 3
    iw  = w    - 2

    p1c = il + 1
    p2c = il + iw - 2
    mid = it + ih // 2

    p1r = mid - PADDLE_LEN // 2
    p2r = mid - PADDLE_LEN // 2
    s1, s2 = 0, 0

    # Send geometry to client
    send_msg(client_sock, {
        "type": "handshake",
        "inner_top":    it,
        "inner_left":   il,
        "inner_height": ih,
        "inner_width":  iw,
    })

    shared = SharedState()
    t = threading.Thread(target=net_thread_host, args=(client_sock, shared), daemon=True)
    t.start()

    # Countdown
    for cd in (3, 2, 1):
        screen.clear()
        _draw_border(screen, top, left, h, w)
        try:
            screen.addstr(mid, il + iw // 2 - 2, f"  {cd}  ", curses.A_BOLD)
        except curses.error:
            pass
        screen.refresh()
        time.sleep(0.65)

    bally = float(mid)
    ballx = float(il + iw // 2)
    bvy   = random.choice([-1, 1]) * INIT_VY
    bvx   = random.choice([-1, 1]) * INIT_VX

    _DIR = {"UP": -1, "DOWN": 1}

    def _pack_state(done=False, winner=0):
        return {"type": "state", "p1r": p1r, "p2r": p2r,
                "bally": bally, "ballx": ballx,
                "s1": s1, "s2": s2, "done": done, "winner": winner}

    while True:
        if shared.has_error():
            _draw_overlay(screen, [
                "  Opponent disconnected  ", "", "  [any key] Main Menu  "
            ])
            return

        # P1 input (local — W/S)
        p1d = 0
        k   = screen.getch()
        while k != -1:
            if   k == ord('w'):         p1d = -1
            elif k == ord('s'):         p1d =  1
            elif k in (ord('q'), 27):
                shared.set_outbound(_pack_state(done=True, winner=0))
                time.sleep(0.15)
                return
            k = screen.getch()

        # P2 direction from net thread
        p2d = _DIR.get(shared.get_client_dir() or "", 0)

        # Move paddles
        p1r = max(it, min(it + ih - PADDLE_LEN, p1r + p1d))
        p2r = max(it, min(it + ih - PADDLE_LEN, p2r + p2d))

        # Ball physics
        ny = bally + bvy
        nx = ballx + bvx

        if ny < it:
            ny  = it + (it - ny)
            bvy = abs(bvy)
        elif ny > it + ih - 1:
            ny  = (it + ih - 1) - (ny - (it + ih - 1))
            bvy = -abs(bvy)

        scored = 0

        if bvx < 0 and ballx > p1c + 0.5 >= nx:
            brow = int(round(ny))
            if p1r <= brow < p1r + PADDLE_LEN:
                nx   = p1c + 1 + (p1c + 0.5 - nx)
                spd  = min(abs(bvx) * SPEED_INC, MAX_VX)
                bvx  = spd
                bvy  = max(-MAX_VY, min(MAX_VY,
                           (brow - (p1r + PADDLE_LEN // 2)) * 0.13))
            else:
                scored = 2
        elif bvx > 0 and ballx < p2c - 0.5 <= nx:
            brow = int(round(ny))
            if p2r <= brow < p2r + PADDLE_LEN:
                nx   = p2c - 1 - (nx - (p2c - 0.5))
                spd  = min(abs(bvx) * SPEED_INC, MAX_VX)
                bvx  = -spd
                bvy  = max(-MAX_VY, min(MAX_VY,
                           (brow - (p2r + PADDLE_LEN // 2)) * 0.13))
            else:
                scored = 1

        if scored:
            if scored == 1:
                s1 += 1
            else:
                s2 += 1

            done   = s1 >= WIN_SCORE or s2 >= WIN_SCORE
            winner = 1 if s1 >= WIN_SCORE else (2 if s2 >= WIN_SCORE else 0)

            shared.set_outbound(_pack_state(done=done, winner=winner))
            _draw_frame(screen, top, left, h, w, it, il, ih, iw,
                        p1c, p2c, p1r, p2r, bally, ballx, s1, s2, False)
            time.sleep(0.75)

            if done:
                w_name = "Player 1" if winner == 1 else "Player 2"
                _draw_overlay(screen, [
                    "     GAME  OVER     ",
                    "",
                    f"   {w_name} Wins!  ",
                    "",
                    f"     {s1}  —  {s2}        ",
                    "",
                    "  [Q] Main Menu     ",
                ])
                return

            # Reset ball served toward scorer's opponent
            bally = float(mid)
            ballx = float(il + iw // 2)
            bvy   = random.choice([-1, 1]) * INIT_VY
            bvx   = (1 if scored == 2 else -1) * INIT_VX
            ny, nx = bally, ballx
        else:
            bally, ballx = ny, nx

        shared.set_outbound(_pack_state())
        _draw_frame(screen, top, left, h, w, it, il, ih, iw,
                    p1c, p2c, p1r, p2r, bally, ballx, s1, s2, False)
        time.sleep(TICK)


def game_loop_mp_client(screen, host_sock):
    """Client game loop. Renders state received from host; sends ↑/↓ direction."""
    curses.curs_set(0)
    screen.nodelay(True)

    # Receive handshake (blocking, up to 10 s)
    host_sock.settimeout(10)
    buf, handshake = "", None
    while handshake is None:
        msgs, buf = recv_lines(host_sock, buf)
        for msg in msgs:
            if msg.get("type") == "handshake":
                handshake = msg
                break
    host_sock.settimeout(0.05)

    it  = handshake["inner_top"]
    il  = handshake["inner_left"]
    ih  = handshake["inner_height"]
    iw  = handshake["inner_width"]

    # Reconstruct outer box dimensions
    top  = it - 2
    left = il - 1
    h    = ih + 3
    w    = iw + 2

    p1c = il + 1
    p2c = il + iw - 2

    # Warn if terminal is too small
    my, mx = screen.getmaxyx()
    if my < top + h or mx < left + w:
        _draw_overlay(screen, [
            "  Terminal too small  ",
            "  Resize and rejoin   ",
            "",
            "  [any key] Back      ",
        ])
        host_sock.close()
        return

    shared = SharedState()
    t = threading.Thread(target=net_thread_client, args=(host_sock, shared), daemon=True)
    t.start()

    while True:
        if shared.has_error():
            _draw_overlay(screen, [
                "  Connection lost  ", "", "  [any key] Main Menu  "
            ])
            return

        # Read keys — client controls right (P2) paddle with ↑/↓
        p2d_name = None
        k = screen.getch()
        while k != -1:
            if   k == curses.KEY_UP:    p2d_name = "UP"
            elif k == curses.KEY_DOWN:  p2d_name = "DOWN"
            elif k in (ord('q'), 27):
                return
            k = screen.getch()

        if p2d_name:
            shared.set_pending_dir(p2d_name)

        state = shared.get_game_state()
        if state is None:
            time.sleep(TICK)
            continue

        p1r   = state["p1r"]
        p2r   = state["p2r"]
        bally = state["bally"]
        ballx = state["ballx"]
        s1    = state["s1"]
        s2    = state["s2"]
        done  = state["done"]
        winner = state.get("winner", 0)

        _draw_frame(screen, top, left, h, w, it, il, ih, iw,
                    p1c, p2c, p1r, p2r, bally, ballx, s1, s2, False)

        if done:
            if winner in (1, 2):
                w_name = "Player 1" if winner == 1 else "Player 2"
                _draw_overlay(screen, [
                    "     GAME  OVER     ",
                    "",
                    f"   {w_name} Wins!  ",
                    "",
                    f"     {s1}  —  {s2}        ",
                    "",
                    "  [Q] Main Menu     ",
                ])
            return

        time.sleep(TICK)


# ── Tunable constants ─────────────────────────────────────────────────────────
WIN_SCORE  = 7        # first to this score wins
PADDLE_LEN = 4        # paddle height in cells
TICK       = 0.030    # seconds per frame (~33 fps)
INIT_VX    = 0.55     # initial horizontal ball speed (cells/frame)
INIT_VY    = 0.28     # initial vertical ball speed
MAX_VX     = 1.05     # speed cap (horizontal)
MAX_VY     = 0.65     # speed cap (vertical)
SPEED_INC  = 1.07     # speed multiplier applied on each paddle hit


# ── Layout ────────────────────────────────────────────────────────────────────

def _get_area(screen):
    my, mx = screen.getmaxyx()
    h = max(int(my * 0.8), 14)
    w = max(int(mx * 0.8), 48)
    return (my - h) // 2, (mx - w) // 2, h, w


def _draw_border(screen, top, left, h, w):
    tl, tr, bl, br, hz, vt = '┌', '┐', '└', '┘', '─', '│'
    try:
        screen.addstr(top,         left, tl + hz * (w - 2) + tr)
        screen.addstr(top + h - 1, left, bl + hz * (w - 2) + br)
        for r in range(1, h - 1):
            screen.addstr(top + r, left,         vt)
            screen.addstr(top + r, left + w - 1, vt)
    except curses.error:
        pass


def _draw_overlay(screen, lines):
    """Centered double-border box. Blocks until key pressed; returns key code."""
    screen.nodelay(False)
    my, mx = screen.getmaxyx()
    bw = max(len(l) for l in lines) + 4
    bh = len(lines) + 2
    bt = (my - bh) // 2
    bl = (mx - bw) // 2
    tl, tr, bbl, br, h, v = '╔', '╗', '╚', '╝', '═', '║'
    try:
        screen.addstr(bt,          bl, tl + h * (bw - 2) + tr)
        screen.addstr(bt + bh - 1, bl, bbl + h * (bw - 2) + br)
        for r in range(1, bh - 1):
            screen.addstr(bt + r, bl,          v)
            screen.addstr(bt + r, bl + bw - 1, v)
        for i, line in enumerate(lines):
            screen.addstr(bt + 1 + i, bl + 2, line[:bw - 4])
    except curses.error:
        pass
    screen.refresh()
    return screen.getch()


# ── Rendering ─────────────────────────────────────────────────────────────────

def _draw_frame(screen, top, left, h, w,
                it, il, ih, iw,
                p1c, p2c, p1r, p2r,
                by, bx, s1, s2, paused):
    """
    it/il/ih/iw : inner top, left, height, width
    p1c/p2c     : paddle column positions
    p1r/p2r     : paddle top-row positions
    by/bx       : ball y, x (floats)
    """
    screen.clear()
    _draw_border(screen, top, left, h, w)

    # ── Header ────────────────────────────────────────────────────────
    iw_inner = w - 2
    lbl      = f"  P1: {s1}"
    center   = "PONG"
    rbl      = f"P2: {s2}  "
    pause_s  = " PAUSED " if paused else ""
    gap      = iw_inner - len(lbl) - len(center) - len(rbl) - len(pause_s)
    header   = (lbl
                + " " * max(0, gap // 2)
                + center
                + " " * max(0, gap - gap // 2)
                + pause_s
                + rbl)
    try:
        screen.addstr(top + 1, left + 1, header[:iw_inner])
    except curses.error:
        pass

    # ── Centre dashed divider ──────────────────────────────────────────
    cx = il + iw // 2
    for r in range(it, it + ih):
        if r % 2 == 0:
            try:
                screen.addstr(r, cx, '┊', curses.A_DIM)
            except curses.error:
                pass

    # ── Paddles ────────────────────────────────────────────────────────
    for i in range(PADDLE_LEN):
        try:
            screen.addstr(p1r + i, p1c, '█', curses.A_BOLD)
            screen.addstr(p2r + i, p2c, '█', curses.A_BOLD)
        except curses.error:
            pass

    # ── Ball ───────────────────────────────────────────────────────────
    try:
        screen.addstr(int(round(by)), int(round(bx)), 'O', curses.A_BOLD)
    except curses.error:
        pass

    # ── Controls hint inside bottom border ────────────────────────────
    hint = " W/S ◀  P1  vs  P2  ▶ ↑/↓  │  [P] Pause  [Q] Quit "
    try:
        screen.addstr(top + h - 1, left + 1, hint[:iw_inner])
    except curses.error:
        pass

    screen.refresh()


# ── Game loop ─────────────────────────────────────────────────────────────────

def _local_game_loop(screen):
    """Local 2-player game. Called from main menu."""
    curses.curs_set(0)
    screen.nodelay(True)

    while True:   # outer loop: rematch
        top, left, h, w = _get_area(screen)

        it = top  + 2       # inner top  (past border + header)
        il = left + 1       # inner left
        ih = h    - 3       # inner height (border top + header + border bottom)
        iw = w    - 2       # inner width

        p1c = il + 1            # left  paddle column
        p2c = il + iw - 2       # right paddle column
        mid = it + ih // 2

        p1r = mid - PADDLE_LEN // 2   # paddle top row
        p2r = mid - PADDLE_LEN // 2

        s1, s2 = 0, 0
        paused = False

        def reset_ball(serve_to=0):
            nonlocal bally, ballx, bvy, bvx
            bally = float(mid)
            ballx = float(il + iw // 2)
            bvy   = random.choice([-1, 1]) * INIT_VY
            dx    = serve_to if serve_to != 0 else random.choice([-1, 1])
            bvx   = dx * INIT_VX

        bally = float(mid)
        ballx = float(il + iw // 2)
        bvy   = random.choice([-1, 1]) * INIT_VY
        bvx   = random.choice([-1, 1]) * INIT_VX

        # ── Brief serve countdown ──────────────────────────────────────
        for cd in (3, 2, 1):
            screen.clear()
            _draw_border(screen, top, left, h, w)
            msg = f"  {cd}  "
            try:
                screen.addstr(mid, il + iw // 2 - 2, msg, curses.A_BOLD)
            except curses.error:
                pass
            screen.refresh()
            time.sleep(0.65)

        # ── Main game loop ─────────────────────────────────────────────
        game_over = False
        while not game_over:

            # Input: drain key buffer, keep last direction per player
            p1d, p2d = 0, 0
            k = screen.getch()
            while k != -1:
                if   k == ord('w'):        p1d = -1
                elif k == ord('s'):        p1d =  1
                elif k == curses.KEY_UP:   p2d = -1
                elif k == curses.KEY_DOWN: p2d =  1
                elif k == ord('p'):        paused = not paused
                elif k in (ord('q'), 27):
                    return          # back to launcher
                k = screen.getch()

            # Redraw when paused, skip physics
            if paused:
                _draw_frame(screen, top, left, h, w,
                            it, il, ih, iw, p1c, p2c, p1r, p2r,
                            bally, ballx, s1, s2, paused)
                time.sleep(TICK)
                continue

            # Move paddles (clamped inside inner field)
            p1r = max(it, min(it + ih - PADDLE_LEN, p1r + p1d))
            p2r = max(it, min(it + ih - PADDLE_LEN, p2r + p2d))

            # Ball physics
            ny = bally + bvy
            nx = ballx + bvx

            # Top / bottom wall bounce
            if ny < it:
                ny  = it + (it - ny)
                bvy = abs(bvy)
            elif ny > it + ih - 1:
                ny  = (it + ih - 1) - (ny - (it + ih - 1))
                bvy = -abs(bvy)

            scored = 0   # 1 = P1 scores, 2 = P2 scores

            # Left paddle (ball moving left, crossing p1c threshold)
            if bvx < 0 and ballx > p1c + 0.5 >= nx:
                brow = int(round(ny))
                if p1r <= brow < p1r + PADDLE_LEN:
                    # Bounce right; apply spin; bump speed
                    nx   = p1c + 1 + (p1c + 0.5 - nx)
                    spd  = min(abs(bvx) * SPEED_INC, MAX_VX)
                    bvx  = spd
                    bvy  = max(-MAX_VY, min(MAX_VY,
                               (brow - (p1r + PADDLE_LEN // 2)) * 0.13))
                else:
                    scored = 2   # P2 wins the point

            # Right paddle (ball moving right, crossing p2c threshold)
            elif bvx > 0 and ballx < p2c - 0.5 <= nx:
                brow = int(round(ny))
                if p2r <= brow < p2r + PADDLE_LEN:
                    nx   = p2c - 1 - (nx - (p2c - 0.5))
                    spd  = min(abs(bvx) * SPEED_INC, MAX_VX)
                    bvx  = -spd
                    bvy  = max(-MAX_VY, min(MAX_VY,
                               (brow - (p2r + PADDLE_LEN // 2)) * 0.13))
                else:
                    scored = 1   # P1 wins the point

            if scored:
                if scored == 1:
                    s1 += 1
                else:
                    s2 += 1

                if s1 >= WIN_SCORE or s2 >= WIN_SCORE:
                    game_over = True
                else:
                    # Flash the current frame then reset
                    _draw_frame(screen, top, left, h, w,
                                it, il, ih, iw, p1c, p2c, p1r, p2r,
                                bally, ballx, s1, s2, paused)
                    time.sleep(0.75)
                    reset_ball(serve_to=1 if scored == 2 else -1)
                    ny, nx = bally, ballx
            else:
                bally, ballx = ny, nx

            _draw_frame(screen, top, left, h, w,
                        it, il, ih, iw, p1c, p2c, p1r, p2r,
                        bally, ballx, s1, s2, paused)
            time.sleep(TICK)

        # ── Game over overlay ──────────────────────────────────────────
        winner = "Player 1" if s1 >= WIN_SCORE else "Player 2"
        key = _draw_overlay(screen, [
            "     GAME  OVER     ",
            "",
            f"   {winner} Wins!  ",
            "",
            f"     {s1}  —  {s2}        ",
            "",
            "  [R] Rematch       ",
            "  [Q] Main Menu     ",
        ])
        if key in (ord('r'), ord('R')):
            screen.nodelay(True)
            continue        # restart the outer while loop
        return              # exit back to launcher


def _show_mp_menu(screen):
    """Multiplayer submenu: Host Game / Join Game / Back."""
    options = ["Host Game", "Join Game", "Back"]
    cursor  = 0
    curses.curs_set(0)
    screen.nodelay(False)

    while True:
        key = _draw_pong_menu(screen, ["  MULTIPLAYER  "], options, cursor)

        if key in (curses.KEY_UP, ord('w')):
            cursor = (cursor - 1) % len(options)
        elif key in (curses.KEY_DOWN, ord('s')):
            cursor = (cursor + 1) % len(options)
        elif key in (10, 13, curses.KEY_ENTER):
            chosen = options[cursor]
            if chosen == "Back":
                return
            elif chosen == "Host Game":
                client_sock = show_host_screen(screen)
                if client_sock:
                    try:
                        game_loop_mp_host(screen, client_sock)
                    finally:
                        client_sock.close()
                curses.curs_set(0)
                screen.nodelay(False)
            elif chosen == "Join Game":
                host_sock = show_join_screen(screen)
                if host_sock:
                    try:
                        game_loop_mp_client(screen, host_sock)
                    finally:
                        host_sock.close()
                curses.curs_set(0)
                screen.nodelay(False)
        elif key in (ord('q'), 27):
            return


def main(screen):
    """Entry point — called by shell_universe or directly."""
    options = ["Local 2-Player", "Multiplayer", "Back"]
    cursor  = 0
    screen.nodelay(False)
    curses.curs_set(0)

    while True:
        key = _draw_pong_menu(screen, ["  P O N G  "], options, cursor)

        if key in (curses.KEY_UP, ord('w')):
            cursor = (cursor - 1) % len(options)
        elif key in (curses.KEY_DOWN, ord('s')):
            cursor = (cursor + 1) % len(options)
        elif key in (10, 13, curses.KEY_ENTER):
            chosen = options[cursor]
            if chosen == "Back":
                return
            elif chosen == "Local 2-Player":
                _local_game_loop(screen)
                curses.curs_set(0)
                screen.nodelay(False)
            elif chosen == "Multiplayer":
                _show_mp_menu(screen)
                curses.curs_set(0)
                screen.nodelay(False)
        elif key in (ord('q'), 27):
            return


if __name__ == "__main__":
    curses.wrapper(main)
