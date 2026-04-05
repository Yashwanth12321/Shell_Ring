#!/usr/bin/env python3
import curses
import json
import random
import socket
import threading
import time

# ── States ────────────────────────────────────────────────────────────────────
MENU      = "MENU"
PLAYING   = "PLAYING"
PAUSED    = "PAUSED"
GAME_OVER = "GAME_OVER"
MP_HOST   = "MP_HOST"
MP_CLIENT = "MP_CLIENT"

SPEED_DELAYS = {1: 0.10, 2: 0.05, 3: 0.033}

# ── Multiplayer constants ─────────────────────────────────────────────────────
MP_PORT        = 55000
MP_MAX_PLAYERS = 4          # host + up to 3 clients
PLAYER_CHARS   = {          # {player_id: (head_char, body_char)}
    1: ('@', 'o'),
    2: ('$', 'x'),
    3: ('&', 's'),
    4: ('%', 'z'),
}


# ── Multiplayer shared state (thread-safe) ────────────────────────────────────

class SharedState:
    """Thread-safe container for inter-thread communication during multiplayer."""

    def __init__(self):
        self._lock            = threading.Lock()
        self._p2_direction    = "LEFT"   # host reads, net thread writes
        self._outbound        = None     # net thread reads, host writes
        self._pending_dir     = None     # net thread reads, client writes
        self._game_state      = None     # client reads, net thread writes
        self._error           = False
        self._error_msg       = ""

    # ── host side ────────────────────────────────────────────────────────
    def get_p2_direction(self):
        with self._lock:
            return self._p2_direction

    def set_p2_direction(self, d):
        with self._lock:
            self._p2_direction = d

    def set_outbound(self, state_dict):
        with self._lock:
            self._outbound = state_dict

    def get_and_clear_outbound(self):
        with self._lock:
            s = self._outbound
            self._outbound = None
            return s

    # ── client side ──────────────────────────────────────────────────────
    def set_pending_dir(self, d):
        with self._lock:
            self._pending_dir = d

    def get_and_clear_pending_dir(self):
        with self._lock:
            d = self._pending_dir
            self._pending_dir = None
            return d

    def set_game_state(self, gs):
        with self._lock:
            self._game_state = gs

    def get_game_state(self):
        with self._lock:
            return self._game_state

    # ── error signalling ─────────────────────────────────────────────────
    def signal_error(self, msg=""):
        with self._lock:
            self._error     = True
            self._error_msg = msg

    def has_error(self):
        with self._lock:
            return self._error

    def error_message(self):
        with self._lock:
            return self._error_msg


# ── Multiplayer shared state — host side (N players) ─────────────────────────

class SharedStateHost:
    """Thread-safe direction store + disconnect tracker for N-player host mode."""

    def __init__(self):
        self._lock         = threading.Lock()
        self._directions   = {}    # pid → direction string
        self._disconnected = set() # pids whose recv thread died

    def set_direction(self, pid, d):
        with self._lock:
            self._directions[pid] = d

    def get_direction(self, pid):
        with self._lock:
            return self._directions.get(pid, "LEFT")

    def mark_disconnected(self, pid):
        with self._lock:
            self._disconnected.add(pid)

    def get_disconnected(self):
        with self._lock:
            return frozenset(self._disconnected)


# ── Network helpers ───────────────────────────────────────────────────────────

def send_msg(sock, msg_dict):
    """Serialize msg_dict as a JSON line and send over sock."""
    data = json.dumps(msg_dict) + "\n"
    sock.sendall(data.encode("utf-8"))


def recv_lines(sock, buf):
    """
    Non-blocking-friendly receive.
    Returns (list_of_parsed_dicts, new_buf).
    Raises ConnectionError if the remote side closed.
    """
    chunk = sock.recv(4096)
    if not chunk:
        raise ConnectionError("Remote closed connection")
    buf += chunk.decode("utf-8")
    messages = []
    while "\n" in buf:
        line, buf = buf.split("\n", 1)
        line = line.strip()
        if not line:
            continue
        try:
            messages.append(json.loads(line))
        except json.JSONDecodeError:
            pass  # discard malformed line
    return messages, buf


def get_lan_ip():
    """Return the machine's primary LAN IPv4 address."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        try:
            return socket.gethostbyname(socket.gethostname())
        except Exception:
            return "127.0.0.1"

SNAKE_TITLE = [
    "███████╗███╗  ██╗ █████╗ ██╗  ██╗███████╗",
    "██╔════╝████╗ ██║██╔══██╗██║ ██╔╝██╔════╝",
    "███████╗██╔██╗██║███████║█████╔╝ █████╗  ",
    "╚════██║██║╚████║██╔══██║██╔═██╗ ██╔══╝  ",
    "███████║██║ ╚███║██║  ██║██║  ██╗███████╗",
    "╚══════╝╚═╝  ╚══╝╚═╝  ╚═╝╚═╝  ╚═╝╚══════╝",
]

# ── Layout helpers ────────────────────────────────────────────────────────────

def get_play_area(screen):
    """Return (top, left, height, width) for the 80%-of-terminal play area."""
    max_y, max_x = screen.getmaxyx()
    height = max(int(max_y * 0.8), 12)
    width  = max(int(max_x * 0.8), 44)
    top    = (max_y - height) // 2
    left   = (max_x - width)  // 2
    return top, left, height, width

def draw_box(screen, top, left, height, width, double=False):
    if double:
        tl, tr, bl, br, h, v = '╔', '╗', '╚', '╝', '═', '║'
    else:
        tl, tr, bl, br, h, v = '┌', '┐', '└', '┘', '─', '│'
    try:
        screen.addstr(top,              left, tl + h * (width - 2) + tr)
        screen.addstr(top + height - 1, left, bl + h * (width - 2) + br)
        for r in range(1, height - 1):
            screen.addstr(top + r, left,             v)
            screen.addstr(top + r, left + width - 1, v)
    except curses.error:
        pass

# ── Game rendering ─────────────────────────────────────────────────────────────

def draw_play_area(screen, top, left, height, width, score, speed_mode, paused,
                   score2=None):
    draw_box(screen, top, left, height, width)
    inner_w    = width - 2
    if score2 is None:
        score_str = f" Score: {score}"
    else:
        score_str = f" P1: {score}  P2: {score2}"
    speed_lbl  = "Incr" if speed_mode == 0 else f"{speed_mode}x"
    speed_str  = f"Speed: {speed_lbl}"
    paused_str = " PAUSED " if paused else ""

    available = inner_w - len(score_str) - len(paused_str)
    header    = score_str + speed_str.center(available) + paused_str
    try:
        screen.addstr(top + 1, left + 1, header[:inner_w])
    except curses.error:
        pass

def draw_game(screen, top, left, height, width,
              score, speed_mode, paused, snake, food, obstacle_set,
              snake2=None, score2=None):
    screen.clear()
    draw_play_area(screen, top, left, height, width, score, speed_mode, paused,
                   score2=score2)
    for oy, ox in obstacle_set:
        try:
            screen.addstr(oy, ox, '#', curses.A_BOLD)
        except curses.error:
            pass
    if food:
        try:
            screen.addstr(food[0], food[1], '*', curses.A_BOLD)
        except curses.error:
            pass
    # Draw snake2 beneath snake1 so snake1's head is always visible on overlap
    if snake2:
        for i, (sy, sx) in enumerate(snake2):
            ch   = MP2_HEAD if i == 0 else MP2_BODY
            attr = curses.A_BOLD if i == 0 else curses.A_NORMAL
            try:
                screen.addstr(sy, sx, ch, attr)
            except curses.error:
                pass
    for i, (sy, sx) in enumerate(snake):
        ch   = '@' if i == 0 else 'O'
        attr = curses.A_BOLD if i == 0 else curses.A_NORMAL
        try:
            screen.addstr(sy, sx, ch, attr)
        except curses.error:
            pass
    screen.refresh()

# ── Multiplayer rendering ─────────────────────────────────────────────────────

def draw_game_mp(screen, top, left, height, width, scores, speed_mode,
                 alive_snakes, food, obstacle_set, my_pid=1):
    """
    Render the N-player board.
    alive_snakes : dict[int, list[(r,c)]] — only living players
    scores       : dict[int, int]
    my_pid       : this player's snake is drawn last (on top of others)
    """
    screen.clear()
    draw_box(screen, top, left, height, width)
    inner_w    = width - 2
    score_str  = " " + "  ".join(
        f"P{pid}:{scores.get(pid, 0)}" for pid in sorted(scores)
    )
    speed_lbl  = "Incr" if speed_mode == 0 else f"{speed_mode}x"
    speed_str  = f" Spd:{speed_lbl}"
    gap        = inner_w - len(score_str) - len(speed_str)
    header     = score_str + " " * max(0, gap) + speed_str
    try:
        screen.addstr(top + 1, left + 1, header[:inner_w])
    except curses.error:
        pass
    for oy, ox in obstacle_set:
        try:
            screen.addstr(oy, ox, '#', curses.A_BOLD)
        except curses.error:
            pass
    if food:
        try:
            screen.addstr(food[0], food[1], '*', curses.A_BOLD)
        except curses.error:
            pass
    # Draw others first, self last (appears on top on overlap)
    for pid in sorted(alive_snakes.keys(), key=lambda p: (p == my_pid)):
        snake    = alive_snakes[pid]
        head_ch, body_ch = PLAYER_CHARS.get(pid, ('@', 'o'))
        for i, (sy, sx) in enumerate(snake):
            ch   = head_ch if i == 0 else body_ch
            attr = curses.A_BOLD if i == 0 else curses.A_NORMAL
            try:
                screen.addstr(sy, sx, ch, attr)
            except curses.error:
                pass
    screen.refresh()


def get_snake_starts(n_players, inner_top, inner_left, inner_height, inner_width):
    """
    Return [(snake_cells, direction), ...] for n_players snakes.
    Index 0 = Player 1 (host). Players alternate facing left/right.
    """
    cy      = inner_top + inner_height // 2
    results = []
    for i in range(n_players):
        cx = inner_left + (inner_width * (i + 1)) // (n_players + 1)
        if i % 2 == 0:
            snake, direction = [(cy, cx), (cy, cx - 1), (cy, cx - 2)], "RIGHT"
        else:
            snake, direction = [(cy, cx), (cy, cx + 1), (cy, cx + 2)], "LEFT"
        results.append((snake, direction))
    return results


# ── Spawn helpers ──────────────────────────────────────────────────────────────

def spawn_food(snake, obstacle_set, inner_top, inner_left, inner_height, inner_width):
    occupied = set(snake) | obstacle_set
    for _ in range(1000):
        y = random.randint(inner_top, inner_top + inner_height - 1)
        x = random.randint(inner_left, inner_left + inner_width - 1)
        if (y, x) not in occupied:
            return (y, x)
    return None  # board full

def generate_obstacles(snake, food, inner_top, inner_left, inner_height, inner_width):
    forbidden = set(snake) | {food}
    shapes = [
        [(0, 0)],
        [(0, 0), (0, 1)],
        [(0, 0), (1, 0)],
        [(0, 0), (0, 1), (1, 0)],
        [(0, 0), (0, 1), (0, 2)],
        [(0, 0), (1, 0), (2, 0)],
        [(0, 0), (1, 0), (1, 1)],
    ]
    obstacle_set = set()
    placed, attempts = 0, 0
    while placed < 7 and attempts < 400:
        attempts += 1
        shape = random.choice(shapes)
        oy = random.randint(inner_top,     inner_top     + inner_height - 4)
        ox = random.randint(inner_left,    inner_left    + inner_width  - 4)
        cells = frozenset((oy + dy, ox + dx) for dy, dx in shape)
        if all(
            inner_top  <= cy < inner_top  + inner_height and
            inner_left <= cx < inner_left + inner_width  and
            (cy, cx) not in forbidden and
            (cy, cx) not in obstacle_set
            for cy, cx in cells
        ):
            obstacle_set |= cells
            placed += 1
    return obstacle_set

# ── Screens ────────────────────────────────────────────────────────────────────

def show_menu(screen, speed_mode):
    """Main menu. Returns (next_state, speed_mode)."""
    screen.nodelay(False)
    options       = ["Play", "Multiplayer", "Speed", "Quit"]
    speed_options = [(0, "Incremental"), (1, "Normal"), (2, "2x"), (3, "3x")]
    cursor        = 0
    speed_cursor  = speed_mode
    in_speed      = False

    while True:
        screen.clear()
        max_y, max_x = screen.getmaxyx()
        box_w   = 46
        box_h   = 16
        box_top = (max_y - box_h) // 2
        box_lft = (max_x - box_w) // 2

        draw_box(screen, box_top, box_lft, box_h, box_w, double=True)

        for i, line in enumerate(SNAKE_TITLE):
            try:
                screen.addstr(box_top + 1 + i, box_lft + 2, line[:box_w - 4])
            except curses.error:
                pass

        menu_top = box_top + 1 + len(SNAKE_TITLE) + 1

        if not in_speed:
            for i, opt in enumerate(options):
                prefix = "> " if i == cursor else "  "
                attr   = curses.A_REVERSE if i == cursor else curses.A_NORMAL
                try:
                    screen.addstr(menu_top + i, box_lft + 6, prefix + opt, attr)
                except curses.error:
                    pass
        else:
            try:
                screen.addstr(menu_top, box_lft + 4, "  Speed Mode:", curses.A_BOLD)
            except curses.error:
                pass
            for i, (val, label) in enumerate(speed_options):
                prefix = "> " if val == speed_cursor else "  "
                attr   = curses.A_REVERSE if val == speed_cursor else curses.A_NORMAL
                try:
                    screen.addstr(menu_top + 1 + i, box_lft + 4,
                                  f"{prefix}{val} - {label}", attr)
                except curses.error:
                    pass
            try:
                screen.addstr(menu_top + 6, box_lft + 4, "  [Esc / Q] Back")
            except curses.error:
                pass

        screen.refresh()
        key = screen.getch()

        if in_speed:
            if key in (curses.KEY_UP, ord('w')):
                speed_cursor = (speed_cursor - 1) % len(speed_options)
            elif key in (curses.KEY_DOWN, ord('s')):
                speed_cursor = (speed_cursor + 1) % len(speed_options)
            elif key in (10, 13, curses.KEY_ENTER):
                speed_mode   = speed_cursor
                in_speed     = False
            elif key in (27, ord('q')):
                in_speed     = False
        else:
            if key in (curses.KEY_UP, ord('w')):
                cursor = (cursor - 1) % len(options)
            elif key in (curses.KEY_DOWN, ord('s')):
                cursor = (cursor + 1) % len(options)
            elif key in (10, 13, curses.KEY_ENTER):
                if options[cursor] == "Play":
                    return PLAYING, speed_mode
                elif options[cursor] == "Multiplayer":
                    role = show_mp_menu(screen)
                    if role == "host":
                        result = show_lobby_host(screen)
                        if result:
                            client_list, players = result
                            return (MP_HOST, client_list), speed_mode
                    elif role == "join":
                        sock, _err = show_join_screen(screen)
                        if sock:
                            handshake = show_lobby_client(screen, sock)
                            if handshake:
                                return (MP_CLIENT, (sock, handshake)), speed_mode
                    # cancelled or failed — fall back to menu
                elif options[cursor] == "Speed":
                    in_speed     = True
                    speed_cursor = speed_mode
                elif options[cursor] == "Quit":
                    return None, speed_mode
            elif key == ord('q'):
                return None, speed_mode


def show_game_over(screen, score):
    """Game-over overlay. Returns next state (MENU or None)."""
    screen.nodelay(False)
    max_y, max_x = screen.getmaxyx()
    box_w   = 23
    box_h   = 9
    box_top = (max_y - box_h) // 2
    box_lft = (max_x - box_w) // 2

    draw_box(screen, box_top, box_lft, box_h, box_w, double=True)

    lines = [
        "     GAME OVER     ",
        "",
        f"    Score: {score:<7}",
        "",
        "  [M]  Main Menu  ",
        "  [Q]  Quit       ",
    ]
    for i, line in enumerate(lines):
        try:
            screen.addstr(box_top + 1 + i, box_lft + 1, line[:box_w - 2])
        except curses.error:
            pass
    screen.refresh()

    while True:
        key = screen.getch()
        if key in (ord('m'), ord('M')):
            return MENU
        elif key in (ord('q'), ord('Q')):
            return None


# ── Multiplayer UI helpers ────────────────────────────────────────────────────

def _draw_lobby(screen, players, title, subtitle="", footer=""):
    """Render a lobby box listing connected players."""
    screen.clear()
    max_y, max_x = screen.getmaxyx()
    n     = len(players)
    box_h = max(n + 9, 12)
    box_w = 48
    bty   = (max_y - box_h) // 2
    blx   = (max_x - box_w) // 2
    draw_box(screen, bty, blx, box_h, box_w, double=True)
    try:
        screen.addstr(bty + 1, blx + 2, title[:box_w - 4], curses.A_BOLD)
        screen.addstr(bty + 2, blx + 2, "─" * (box_w - 4))
    except curses.error:
        pass
    for i, p in enumerate(players):
        pid    = p["id"]
        name   = p.get("name", p.get("ip", f"Player {pid}"))[:22]
        hch, _ = PLAYER_CHARS.get(pid, ('@', 'o'))
        label  = f"  P{pid} {hch}  {name}"
        try:
            screen.addstr(bty + 3 + i, blx + 2, label[:box_w - 4])
        except curses.error:
            pass
    if subtitle:
        try:
            screen.addstr(bty + 3 + n + 1, blx + 2, subtitle[:box_w - 4])
        except curses.error:
            pass
    if footer:
        try:
            screen.addstr(bty + box_h - 2, blx + 2, footer[:box_w - 4])
        except curses.error:
            pass
    screen.refresh()


def _show_countdown(screen, seconds=3):
    """Full-screen countdown overlay, then brief 'GO!'."""
    max_y, max_x = screen.getmaxyx()
    for i in range(seconds, 0, -1):
        screen.clear()
        msg = f"Starting in  {i} ..."
        try:
            screen.addstr(max_y // 2, max(0, (max_x - len(msg)) // 2), msg, curses.A_BOLD)
        except curses.error:
            pass
        screen.refresh()
        time.sleep(1.0)
    screen.clear()
    try:
        go = "  GO!  "
        screen.addstr(max_y // 2, max(0, (max_x - len(go)) // 2), go, curses.A_BOLD)
    except curses.error:
        pass
    screen.refresh()
    time.sleep(0.35)


def _show_disconnect(screen, msg):
    """Brief blocking overlay when network drops."""
    screen.nodelay(False)
    max_y, max_x = screen.getmaxyx()
    box_w   = max(len(msg) + 6, 36)
    box_h   = 5
    box_top = (max_y - box_h) // 2
    box_lft = (max_x - box_w) // 2
    draw_box(screen, box_top, box_lft, box_h, box_w, double=True)
    try:
        screen.addstr(box_top + 1, box_lft + 2, msg[:box_w - 4])
        screen.addstr(box_top + 2, box_lft + 2, "Press any key to return to menu")
    except curses.error:
        pass
    screen.refresh()
    screen.getch()


def _build_state_msg(tick, snakes, alive, scores, food, done, winner):
    return {
        "type":   "state",
        "tick":   tick,
        "snakes": {str(pid): [list(c) for c in s] for pid, s in snakes.items()},
        "alive":  {str(pid): a for pid, a in alive.items()},
        "scores": {str(pid): s for pid, s in scores.items()},
        "food":   list(food) if food else None,
        "done":   done,
        "winner": winner,
    }


def _broadcast(client_socks, msg_dict):
    """Send msg_dict to every client socket; silently drop failed sends."""
    for _pid, sock in list(client_socks.items()):
        try:
            send_msg(sock, msg_dict)
        except OSError:
            pass


# ── Multiplayer connection screens ────────────────────────────────────────────

def show_mp_menu(screen):
    """Multiplayer role picker. Returns 'host', 'join', or None (back)."""
    screen.nodelay(False)
    options = ["Host Game", "Join Game", "Back"]
    cursor  = 0
    while True:
        screen.clear()
        max_y, max_x = screen.getmaxyx()
        box_w   = 30
        box_h   = 9
        box_top = (max_y - box_h) // 2
        box_lft = (max_x - box_w) // 2
        draw_box(screen, box_top, box_lft, box_h, box_w, double=True)
        try:
            screen.addstr(box_top + 1, box_lft + 2, "  MULTIPLAYER", curses.A_BOLD)
            screen.addstr(box_top + 2, box_lft + 2, "─" * (box_w - 4))
        except curses.error:
            pass
        for i, opt in enumerate(options):
            prefix = "> " if i == cursor else "  "
            attr   = curses.A_REVERSE if i == cursor else curses.A_NORMAL
            try:
                screen.addstr(box_top + 4 + i, box_lft + 4, prefix + opt, attr)
            except curses.error:
                pass
        screen.refresh()
        key = screen.getch()
        if key in (curses.KEY_UP, ord('w')):
            cursor = (cursor - 1) % len(options)
        elif key in (curses.KEY_DOWN, ord('s')):
            cursor = (cursor + 1) % len(options)
        elif key in (10, 13, curses.KEY_ENTER):
            if options[cursor] == "Host Game":  return "host"
            if options[cursor] == "Join Game":  return "join"
            if options[cursor] == "Back":       return None
        elif key in (ord('q'), 27):
            return None


def show_lobby_host(screen):
    """
    Host lobby: accept up to MP_MAX_PLAYERS-1 clients.
    Shows each player's IP/hostname live as they connect.
    Host presses Enter/S to start when at least 1 client is connected.
    Returns (client_list, players) or None on cancel.
      client_list : [(player_id, sock, name), ...]
      players     : [{"id":N, "ip":..., "name":...}, ...]
    """
    lan_ip = get_lan_ip()
    try:
        host_name = socket.gethostname().split('.')[0]
    except Exception:
        host_name = lan_ip

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        srv.bind(("", MP_PORT))
        srv.listen(MP_MAX_PLAYERS - 1)
        srv.settimeout(0.2)
    except OSError as e:
        screen.clear()
        max_y, max_x = screen.getmaxyx()
        try:
            screen.addstr(max_y // 2,     2, f"Cannot bind port {MP_PORT}: {e}")
            screen.addstr(max_y // 2 + 1, 2, "Press any key to go back.")
        except curses.error:
            pass
        screen.refresh()
        screen.getch()
        srv.close()
        return None

    clients = []   # [(pid, sock, name)]
    players = [{"id": 1, "ip": lan_ip, "name": host_name + " (you)"}]

    while True:
        n_clients  = len(clients)
        can_start  = n_clients >= 1
        can_accept = n_clients < MP_MAX_PLAYERS - 1

        subtitle = f"  Connect to: {lan_ip}:{MP_PORT}" if can_accept else "  Lobby full"
        footer   = (
            "[Enter/S] Start  [Q] Cancel"
            if can_start else
            f"[Q] Cancel   Waiting for players... ({MP_MAX_PLAYERS - 1 - n_clients} more slots)"
        )
        _draw_lobby(screen, players, "  LOBBY — Waiting for players", subtitle, footer)

        screen.nodelay(True)
        key = screen.getch()
        screen.nodelay(False)

        if key in (ord('q'), ord('Q'), 27):
            for _, sock, _ in clients:
                try: sock.close()
                except Exception: pass
            srv.close()
            return None

        if key in (10, 13, ord('s'), ord('S'), curses.KEY_ENTER) and can_start:
            srv.close()
            return clients, players

        if can_accept:
            try:
                client_sock, (client_ip, _) = srv.accept()
                pid = len(clients) + 2
                try:
                    client_name = socket.gethostbyaddr(client_ip)[0].split('.')[0]
                except Exception:
                    client_name = client_ip
                clients.append((pid, client_sock, client_name))
                players.append({"id": pid, "ip": client_ip, "name": client_name})
                # Broadcast updated lobby to all connected clients
                lobby_msg = {"type": "lobby_update", "players": players}
                for _, sock, _ in clients:
                    try: send_msg(sock, lobby_msg)
                    except OSError: pass
            except socket.timeout:
                pass


def show_lobby_client(screen, sock):
    """
    Client lobby: receive lobby updates from host, wait for handshake (game start).
    Returns the handshake dict, or None on cancel/disconnect.
    """
    sock.settimeout(0.2)
    players = []
    buf     = ""

    while True:
        screen.nodelay(True)
        key = screen.getch()
        screen.nodelay(False)
        if key in (ord('q'), ord('Q'), 27):
            sock.close()
            return None

        try:
            msgs, buf = recv_lines(sock, buf)
            for msg in msgs:
                if msg.get("type") == "lobby_update":
                    players = msg["players"]
                elif msg.get("type") == "handshake":
                    return msg
        except socket.timeout:
            pass
        except (ConnectionError, OSError):
            screen.clear()
            max_y, max_x = screen.getmaxyx()
            try:
                screen.addstr(max_y // 2,     2, "Lost connection to host.")
                screen.addstr(max_y // 2 + 1, 2, "Press any key to go back.")
            except curses.error:
                pass
            screen.refresh()
            screen.getch()
            return None

        _draw_lobby(screen, players, "  LOBBY — Waiting for host to start...",
                    subtitle="", footer="[Q] Leave")


def show_join_screen(screen):
    """
    Client side: type host IP, attempt to connect.
    Returns (socket, '') on success or (None, error_str) on failure/cancel.
    """
    screen.nodelay(False)
    ip_chars = []
    error    = ""

    while True:
        screen.clear()
        max_y, max_x = screen.getmaxyx()
        box_w   = 40
        box_h   = 11
        box_top = (max_y - box_h) // 2
        box_lft = (max_x - box_w) // 2
        draw_box(screen, box_top, box_lft, box_h, box_w, double=True)

        ip_str = "".join(ip_chars)
        lines = [
            "  Join Multiplayer Game",
            "",
            "  Enter host IP address:",
            f"  > {ip_str}_",
            "",
        ]
        if error:
            lines.append(f"  {error[:box_w - 4]}")
        else:
            lines.append("  [Enter] Connect  [Esc/Q] Back")
        for i, line in enumerate(lines):
            try:
                screen.addstr(box_top + 1 + i, box_lft + 1, line[:box_w - 2])
            except curses.error:
                pass
        screen.refresh()

        key = screen.getch()

        if key in (27, ord('q')) and not ip_chars:
            return None, ""
        elif key in (curses.KEY_BACKSPACE, 127, 8):
            if ip_chars:
                ip_chars.pop()
            error = ""
        elif key in (10, 13, curses.KEY_ENTER):
            ip = ip_str.strip()
            if not ip:
                error = "Please enter an IP address."
                continue
            # Attempt connection
            error = f"Connecting to {ip}:{MP_PORT}..."
            screen.clear()
            # Redraw with "Connecting..." message
            draw_box(screen, box_top, box_lft, box_h, box_w, double=True)
            try:
                screen.addstr(box_top + 3, box_lft + 2, f"Connecting to {ip}:{MP_PORT}...")
            except curses.error:
                pass
            screen.refresh()
            try:
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                sock.settimeout(5.0)
                sock.connect((ip, MP_PORT))
                return sock, ""
            except Exception as e:
                error = f"Failed: {e}"
                if 'sock' in dir():
                    sock.close()
        elif 32 <= key <= 126:  # printable ASCII
            if len(ip_chars) < 15:  # max IPv4 length
                ip_chars.append(chr(key))
            error = ""


# ── Game loop ──────────────────────────────────────────────────────────────────

def game_loop(screen, speed_mode):
    """Run one game session. Returns (next_state, speed_mode)."""
    screen.nodelay(True)
    top, left, height, width = get_play_area(screen)

    # Inner playfield (inside border, below header row)
    inner_top    = top  + 2        # 1 border + 1 header
    inner_left   = left + 1
    inner_height = height - 3      # top border + header + bottom border
    inner_width  = width  - 2

    # Snake starts at center
    cy = inner_top  + inner_height // 2
    cx = inner_left + inner_width  // 2
    snake     = [(cy, cx), (cy, cx - 1), (cy, cx - 2)]
    direction = "RIGHT"

    # Place obstacles first (no food yet so they avoid snake only)
    food         = spawn_food(snake, set(), inner_top, inner_left, inner_height, inner_width)
    obstacle_set = generate_obstacles(snake, food, inner_top, inner_left, inner_height, inner_width)
    # Re-spawn food now that obstacles exist
    food         = spawn_food(snake, obstacle_set, inner_top, inner_left, inner_height, inner_width)

    score       = 0
    paused      = False
    incr_delay  = 0.15

    while True:
        delay = max(0.04, incr_delay) if speed_mode == 0 else SPEED_DELAYS[speed_mode]

        draw_game(screen, top, left, height, width,
                  score, speed_mode, paused, snake, food, obstacle_set)

        if paused:
            # Block until a key is pressed (no busy-wait while paused)
            screen.nodelay(False)
            key = screen.getch()
            screen.nodelay(True)
        else:
            time.sleep(delay)
            key = screen.getch()

        if key == ord('q'):
            return MENU, speed_mode

        if key == ord('p'):
            paused = not paused
            continue

        if paused:
            continue

        # ── Direction ──────────────────────────────────────────────────────
        if   key in (ord('w'), curses.KEY_UP)    and direction != "DOWN":
            direction = "UP"
        elif key in (ord('s'), curses.KEY_DOWN)  and direction != "UP":
            direction = "DOWN"
        elif key in (ord('a'), curses.KEY_LEFT)  and direction != "RIGHT":
            direction = "LEFT"
        elif key in (ord('d'), curses.KEY_RIGHT) and direction != "LEFT":
            direction = "RIGHT"

        # ── Move ───────────────────────────────────────────────────────────
        head_y, head_x = snake[0]
        if   direction == "UP":    head_y -= 1
        elif direction == "DOWN":  head_y += 1
        elif direction == "LEFT":  head_x -= 1
        elif direction == "RIGHT": head_x += 1

        new_head  = (head_y, head_x)
        snake_set = set(snake)

        # ── Collision ──────────────────────────────────────────────────────
        hit_wall = (
            head_y < inner_top  or head_y >= inner_top  + inner_height or
            head_x < inner_left or head_x >= inner_left + inner_width
        )
        if hit_wall or new_head in snake_set or new_head in obstacle_set:
            draw_game(screen, top, left, height, width,
                      score, speed_mode, paused, snake, food, obstacle_set)
            next_state = show_game_over(screen, score)
            return next_state, speed_mode

        # ── Advance snake ──────────────────────────────────────────────────
        snake.insert(0, new_head)
        if new_head == food:
            score += 1
            if speed_mode == 0:
                incr_delay -= 0.005
            food = spawn_food(snake, obstacle_set, inner_top, inner_left, inner_height, inner_width)
            if food is None:
                # Board full — treat as a win (return to menu)
                return MENU, speed_mode
        else:
            snake.pop()


# ── Multiplayer net threads ───────────────────────────────────────────────────

def recv_dir_thread(sock, player_id, shared):
    """Daemon thread: receive DirectionMsgs from one client and update SharedStateHost."""
    buf = ""
    try:
        sock.settimeout(0.1)
        while True:
            try:
                msgs, buf = recv_lines(sock, buf)
                for msg in msgs:
                    if msg.get("type") == "dir":
                        shared.set_direction(player_id, msg["dir"])
            except socket.timeout:
                pass
    except (ConnectionError, OSError):
        shared.mark_disconnected(player_id)
    finally:
        try:
            sock.close()
        except Exception:
            pass


def net_thread_client(sock, shared):
    """Daemon thread for client: send directions, receive game state."""
    buf = ""
    try:
        sock.settimeout(0.05)
        while not shared.has_error():
            d = shared.get_and_clear_pending_dir()
            if d is not None:
                send_msg(sock, {"type": "dir", "dir": d})
            try:
                msgs, buf = recv_lines(sock, buf)
                for msg in msgs:
                    if msg.get("type") == "state":
                        shared.set_game_state(msg)
                    elif msg.get("type") == "error":
                        shared.signal_error(msg.get("msg", "Host error"))
            except socket.timeout:
                pass
    except (ConnectionError, OSError):
        shared.signal_error("Connection lost")
    finally:
        try:
            sock.close()
        except Exception:
            pass


# ── Multiplayer game over screen ──────────────────────────────────────────────

def show_mp_game_over(screen, scores, winner_pid, all_pids):
    """
    N-player game-over overlay.
    scores     : dict[int, int]
    winner_pid : player_id of winner, or 0 for draw
    all_pids   : list of all player ids
    """
    screen.nodelay(False)
    max_y, max_x = screen.getmaxyx()
    n     = len(all_pids)
    box_h = n + 9
    box_w = 28
    bty   = (max_y - box_h) // 2
    blx   = (max_x - box_w) // 2

    draw_box(screen, bty, blx, box_h, box_w, double=True)
    result = "       Draw!      " if winner_pid == 0 else f"  Player {winner_pid} Wins! "
    lines  = ["     GAME OVER    ", "", result, ""]
    for pid in sorted(all_pids):
        lines.append(f"  P{pid}: {scores.get(pid, 0)} pts")
    lines += ["", "  [M] Menu  [Q] Quit"]
    for i, line in enumerate(lines):
        try:
            screen.addstr(bty + 1 + i, blx + 1, line[:box_w - 2])
        except curses.error:
            pass
    screen.refresh()
    while True:
        key = screen.getch()
        if key in (ord('m'), ord('M')): return MENU
        if key in (ord('q'), ord('Q')): return None


# ── Multiplayer game loops ────────────────────────────────────────────────────

def game_loop_mp_host(screen, speed_mode, client_info):
    """
    Authoritative N-player host game loop.
    client_info : [(player_id, sock, name), ...] from show_lobby_host
    """
    screen.nodelay(True)

    all_pids     = [1] + [pid for pid, _, _ in client_info]
    n_players    = len(all_pids)
    client_socks = {pid: sock for pid, sock, _ in client_info}

    top, left, height, width = get_play_area(screen)
    inner_top    = top  + 2
    inner_left   = left + 1
    inner_height = height - 3
    inner_width  = width  - 2

    # Place snakes
    starts     = get_snake_starts(n_players, inner_top, inner_left, inner_height, inner_width)
    snakes     = {}
    directions = {}
    for i, pid in enumerate(all_pids):
        snakes[pid], directions[pid] = starts[i]

    alive  = {pid: True for pid in all_pids}
    scores = {pid: 0    for pid in all_pids}

    # Obstacles and food
    all_cells    = [c for s in snakes.values() for c in s]
    food         = spawn_food(all_cells, set(),
                              inner_top, inner_left, inner_height, inner_width)
    obstacle_set = generate_obstacles(all_cells, food,
                                      inner_top, inner_left, inner_height, inner_width)
    for pid in all_pids:  # shift any snake that landed on an obstacle
        attempts = 0
        while any(c in obstacle_set for c in snakes[pid]) and attempts < 20:
            snakes[pid] = [(sy, sx + 2) for sy, sx in snakes[pid]]
            attempts += 1
    food = spawn_food([c for s in snakes.values() for c in s], obstacle_set,
                      inner_top, inner_left, inner_height, inner_width)

    # Send handshake to each client (this is the "game start" signal)
    snake_data = {str(pid): [list(c) for c in s] for pid, s in snakes.items()}
    dir_data   = {str(pid): d for pid, d in directions.items()}
    for pid, sock, _ in client_info:
        try:
            sock.settimeout(5.0)
            send_msg(sock, {
                "type":         "handshake",
                "player_id":    pid,
                "speed_mode":   speed_mode,
                "obstacles":    [list(c) for c in obstacle_set],
                "food":         list(food) if food else None,
                "inner_top":    inner_top,
                "inner_left":   inner_left,
                "inner_height": inner_height,
                "inner_width":  inner_width,
                "snakes":       snake_data,
                "directions":   dir_data,
            })
        except OSError:
            pass

    _show_countdown(screen, 3)
    screen.nodelay(True)

    # One receive-direction thread per client
    shared = SharedStateHost()
    for pid, sock, _ in client_info:
        t = threading.Thread(
            target=recv_dir_thread, args=(sock, pid, shared), daemon=True
        )
        t.start()

    incr_delay = 0.15
    tick       = 0

    def _next_head(snake, direction):
        hy, hx = snake[0]
        if   direction == "UP":    hy -= 1
        elif direction == "DOWN":  hy += 1
        elif direction == "LEFT":  hx -= 1
        elif direction == "RIGHT": hx += 1
        return hy, hx

    while True:
        alive_snakes = {pid: snakes[pid] for pid in all_pids if alive[pid]}
        delay = max(0.04, incr_delay) if speed_mode == 0 else SPEED_DELAYS[speed_mode]

        draw_game_mp(screen, top, left, height, width, scores, speed_mode,
                     alive_snakes, food, obstacle_set, my_pid=1)
        time.sleep(delay)
        key = screen.getch()

        if key == ord('q'):
            _broadcast(client_socks, {"type": "error", "msg": "Host quit"})
            return MENU, speed_mode

        # Update host direction (P1)
        d1 = directions[1]
        if   key in (ord('w'), curses.KEY_UP)    and d1 != "DOWN":  directions[1] = "UP"
        elif key in (ord('s'), curses.KEY_DOWN)  and d1 != "UP":    directions[1] = "DOWN"
        elif key in (ord('a'), curses.KEY_LEFT)  and d1 != "RIGHT": directions[1] = "LEFT"
        elif key in (ord('d'), curses.KEY_RIGHT) and d1 != "LEFT":  directions[1] = "RIGHT"

        # Update client directions from recv threads
        for pid in all_pids[1:]:
            if alive[pid]:
                directions[pid] = shared.get_direction(pid)

        # Mark newly disconnected clients as dead
        for pid in shared.get_disconnected():
            if alive.get(pid, False):
                alive[pid]    = False
                snakes[pid]   = []

        # Compute new heads for all alive snakes
        new_heads      = {}
        died_this_tick = set()

        for pid in all_pids:
            if not alive[pid]:
                continue
            new_h  = _next_head(snakes[pid], directions[pid])
            hy, hx = new_h
            if (hy < inner_top or hy >= inner_top + inner_height or
                    hx < inner_left or hx >= inner_left + inner_width or
                    new_h in obstacle_set or new_h in set(snakes[pid])):
                died_this_tick.add(pid)
            new_heads[pid] = new_h

        # Head-into-other-body collision
        for pid, new_h in list(new_heads.items()):
            if pid in died_this_tick:
                continue
            for other in all_pids:
                if other == pid or not alive[other] or other in died_this_tick:
                    continue
                if new_h in set(snakes[other]):
                    died_this_tick.add(pid)
                    break

        # Simultaneous head-to-head collision
        live_heads = [(pid, h) for pid, h in new_heads.items()
                      if pid not in died_this_tick]
        for i in range(len(live_heads)):
            for j in range(i + 1, len(live_heads)):
                if live_heads[i][1] == live_heads[j][1]:
                    died_this_tick.add(live_heads[i][0])
                    died_this_tick.add(live_heads[j][0])

        # Mark deaths and clear their board cells
        for pid in died_this_tick:
            alive[pid]  = False
            snakes[pid] = []

        n_alive = sum(1 for pid in all_pids if alive[pid])
        if n_alive <= 1:
            winner_pid  = next((pid for pid in all_pids if alive[pid]), 0)
            final_state = _build_state_msg(tick, snakes, alive, scores, food,
                                           done=True, winner=winner_pid)
            _broadcast(client_socks, final_state)
            time.sleep(0.15)
            alive_snakes = {pid: snakes[pid] for pid in all_pids if alive[pid]}
            draw_game_mp(screen, top, left, height, width, scores, speed_mode,
                         alive_snakes, food, obstacle_set, my_pid=1)
            next_state = show_mp_game_over(screen, scores, winner_pid, all_pids)
            return (next_state or MENU), speed_mode

        # Advance alive snakes
        ate_food = False
        for pid in all_pids:
            if not alive[pid]:
                continue
            new_h = new_heads[pid]
            snakes[pid].insert(0, new_h)
            if new_h == food:
                ate_food    = True
                scores[pid] += 1
            else:
                snakes[pid].pop()

        if ate_food:
            if speed_mode == 0:
                incr_delay -= 0.005
            all_cells = [c for pid in all_pids if alive[pid] for c in snakes[pid]]
            food = spawn_food(all_cells, obstacle_set,
                              inner_top, inner_left, inner_height, inner_width)
            if food is None:
                winner_pid  = max(scores, key=scores.get)
                final_state = _build_state_msg(tick, snakes, alive, scores, None,
                                               done=True, winner=winner_pid)
                _broadcast(client_socks, final_state)
                time.sleep(0.15)
                next_state = show_mp_game_over(screen, scores, winner_pid, all_pids)
                return (next_state or MENU), speed_mode

        tick += 1
        _broadcast(client_socks,
                   _build_state_msg(tick, snakes, alive, scores, food,
                                    done=False, winner=None))


def game_loop_mp_client(screen, host_sock, handshake):
    """
    Thin render loop for a client.
    handshake was already received in show_lobby_client.
    """
    my_pid     = handshake["player_id"]
    speed_mode = handshake.get("speed_mode", 1)

    obstacle_set = frozenset(tuple(c) for c in handshake["obstacles"])
    food_raw     = handshake.get("food")
    food         = tuple(food_raw) if food_raw else None
    inner_top    = handshake["inner_top"]
    inner_left   = handshake["inner_left"]
    inner_height = handshake["inner_height"]
    inner_width  = handshake["inner_width"]

    top    = inner_top  - 2
    left   = inner_left - 1
    height = inner_height + 3
    width  = inner_width  + 2

    raw_snakes   = handshake.get("snakes", {})
    all_pids     = sorted(int(p) for p in raw_snakes)
    alive_snakes = {int(p): [tuple(c) for c in s] for p, s in raw_snakes.items()}
    scores       = {pid: 0 for pid in all_pids}
    direction    = handshake.get("directions", {}).get(str(my_pid), "LEFT")

    _show_countdown(screen, 3)

    shared = SharedState()
    t = threading.Thread(target=net_thread_client, args=(host_sock, shared), daemon=True)
    t.start()

    screen.nodelay(True)
    delay = max(0.04, 0.15) if speed_mode == 0 else SPEED_DELAYS.get(speed_mode, 0.10)

    while True:
        if shared.has_error():
            _show_disconnect(screen, shared.error_message())
            return MENU, speed_mode

        key = screen.getch()
        if key == ord('q'):
            shared.signal_error("Client quit")
            return MENU, speed_mode

        if   key in (ord('w'), curses.KEY_UP)    and direction != "DOWN":  direction = "UP"
        elif key in (ord('s'), curses.KEY_DOWN)  and direction != "UP":    direction = "DOWN"
        elif key in (ord('a'), curses.KEY_LEFT)  and direction != "RIGHT": direction = "LEFT"
        elif key in (ord('d'), curses.KEY_RIGHT) and direction != "LEFT":  direction = "RIGHT"

        shared.set_pending_dir(direction)

        gs = shared.get_game_state()
        if gs:
            raw_snakes   = gs.get("snakes", {})
            raw_alive    = gs.get("alive",  {})
            raw_scores   = gs.get("scores", {})
            food_raw     = gs.get("food")
            food         = tuple(food_raw) if food_raw else None
            all_pids     = sorted(int(p) for p in raw_snakes)
            scores       = {int(p): v for p, v in raw_scores.items()}
            alive_snakes = {
                int(p): [tuple(c) for c in s]
                for p, s in raw_snakes.items()
                if raw_alive.get(p, True)
            }
            if gs.get("done"):
                winner_pid = gs.get("winner", 0)
                draw_game_mp(screen, top, left, height, width, scores, speed_mode,
                             alive_snakes, food, obstacle_set, my_pid=my_pid)
                next_state = show_mp_game_over(screen, scores, winner_pid, all_pids)
                return (next_state or MENU), speed_mode

        draw_game_mp(screen, top, left, height, width, scores, speed_mode,
                     alive_snakes, food, obstacle_set, my_pid=my_pid)
        time.sleep(delay)


# ── Entry point ────────────────────────────────────────────────────────────────

def main(screen):
    curses.curs_set(0)
    state      = MENU
    speed_mode = 1
    mp_data    = None   # holds MP-specific payload between menu and game loop

    while True:
        if state == MENU:
            result, speed_mode = show_menu(screen, speed_mode)
            if result is None:
                break
            elif isinstance(result, tuple):
                # Multiplayer: result = (MP_HOST|MP_CLIENT, payload)
                state, mp_data = result
            else:
                state = result

        elif state == PLAYING:
            state, speed_mode = game_loop(screen, speed_mode)
            if state is None:
                break

        elif state == MP_HOST:
            # mp_data = [(player_id, sock, name), ...]
            client_list, mp_data = mp_data, None
            state, speed_mode = game_loop_mp_host(screen, speed_mode, client_list)
            if state is None:
                break

        elif state == MP_CLIENT:
            # mp_data = (sock, handshake)
            sock, handshake = mp_data
            mp_data = None
            state, speed_mode = game_loop_mp_client(screen, sock, handshake)
            if state is None:
                break

        else:
            break

if __name__ == "__main__":
    curses.wrapper(main)
