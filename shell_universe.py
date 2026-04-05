#!/usr/bin/env python3
"""
Shell Universe — your terminal playground.
Entry point for all apps. Run this file to start.
"""
import curses
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import snake as _snake
import pong as _pong

# ── Title art ─────────────────────────────────────────────────────────────────

TITLE = [
    " ███████╗██╗  ██╗███████╗██╗     ██╗     ",
    " ██╔════╝██║  ██║██╔════╝██║     ██║     ",
    " ███████╗███████║█████╗  ██║     ██║     ",
    " ╚════██║██╔══██║██╔══╝  ██║     ██║     ",
    " ███████║██║  ██║███████╗███████╗███████╗",
    " ╚══════╝╚═╝  ╚═╝╚══════╝╚══════╝╚══════╝",
    "                                          ",
    " ██╗   ██╗███╗  ██╗██╗██╗   ██╗███████╗  ",
    " ██║   ██║████╗ ██║██║██║   ██║██╔════╝  ",
    " ██║   ██║██╔██╗██║██║██║   ██║█████╗    ",
    " ██║   ██║██║╚████║██║╚██╗ ██╔╝██╔══╝    ",
    " ╚██████╔╝██║ ╚███║██║ ╚████╔╝ ███████╗  ",
    "  ╚═════╝ ╚═╝  ╚══╝╚═╝  ╚═══╝  ╚══════╝  ",
]

# ── Shared drawing helpers ────────────────────────────────────────────────────

def _draw_box(screen, top, left, height, width, double=False):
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


def _draw_menu_box(screen, title_lines, options, cursor, extra_lines=None):
    """
    Render a centered menu box with title art + navigable options.
    Returns (box_top, box_left, box_width) for callers that need it.
    """
    screen.clear()
    max_y, max_x = screen.getmaxyx()

    art_w   = max(len(l) for l in title_lines) if title_lines else 0
    opt_w   = max((len(o) + 4) for o in options) if options else 0
    box_w   = max(art_w + 4, opt_w + 6, 30)
    n_opts  = len(options)
    n_extra = len(extra_lines) if extra_lines else 0
    box_h   = len(title_lines) + 2 + n_opts + (2 + n_extra if extra_lines else 0) + 2

    bty = max(0, (max_y - box_h) // 2)
    blx = max(0, (max_x - box_w) // 2)

    _draw_box(screen, bty, blx, box_h, box_w, double=True)

    # Title art
    for i, line in enumerate(title_lines):
        try:
            screen.addstr(bty + 1 + i, blx + 2, line[:box_w - 4])
        except curses.error:
            pass

    # Separator
    sep_row = bty + 1 + len(title_lines)
    try:
        screen.addstr(sep_row, blx + 1, '─' * (box_w - 2))
    except curses.error:
        pass

    # Options
    for i, opt in enumerate(options):
        row    = sep_row + 1 + i
        prefix = "> " if i == cursor else "  "
        attr   = curses.A_REVERSE if i == cursor else curses.A_NORMAL
        try:
            screen.addstr(row, blx + 4, (prefix + opt)[:box_w - 6], attr)
        except curses.error:
            pass

    # Extra lines (e.g. footer note)
    if extra_lines:
        extra_start = sep_row + 1 + n_opts + 1
        for i, line in enumerate(extra_lines):
            try:
                screen.addstr(extra_start + i, blx + 4, line[:box_w - 6],
                              curses.A_DIM)
            except curses.error:
                pass

    screen.refresh()
    return bty, blx, box_w


# ── Arcade section ────────────────────────────────────────────────────────────

# Registry: add new games here as (label, callable(screen))
ARCADE_GAMES = [
    ("Snake", _snake.main),
    ("Pong",  _pong.main),
]


def show_arcade(screen):
    """Arcade submenu. Launches the selected game."""
    options = [label for label, _ in ARCADE_GAMES] + ["Back"]
    cursor  = 0
    screen.nodelay(False)

    while True:
        _draw_menu_box(screen,
                       title_lines=["  A R C A D E"],
                       options=options,
                       cursor=cursor)
        key = screen.getch()

        if key in (curses.KEY_UP, ord('w')):
            cursor = (cursor - 1) % len(options)
        elif key in (curses.KEY_DOWN, ord('s')):
            cursor = (cursor + 1) % len(options)
        elif key in (10, 13, curses.KEY_ENTER):
            chosen = options[cursor]
            if chosen == "Back":
                return
            # Find and launch the game
            for label, fn in ARCADE_GAMES:
                if label == chosen:
                    fn(screen)      # game returns when player quits to menu
                    curses.curs_set(0)  # restore in case game changed it
                    screen.nodelay(False)
                    break
        elif key in (ord('q'), 27):
            return


# ── Top-level launcher ────────────────────────────────────────────────────────

# Registry: add new top-level sections here as (label, callable(screen))
TOP_SECTIONS = [
    ("Arcade", show_arcade),
]


def launcher(screen):
    """Shell Universe main menu."""
    curses.curs_set(0)
    options = [label for label, _ in TOP_SECTIONS] + ["Quit"]
    cursor  = 0
    screen.nodelay(False)

    while True:
        _draw_menu_box(screen,
                       title_lines=TITLE,
                       options=options,
                       cursor=cursor,
                       extra_lines=["your terminal playground"])
        key = screen.getch()

        if key in (curses.KEY_UP, ord('w')):
            cursor = (cursor - 1) % len(options)
        elif key in (curses.KEY_DOWN, ord('s')):
            cursor = (cursor + 1) % len(options)
        elif key in (10, 13, curses.KEY_ENTER):
            chosen = options[cursor]
            if chosen == "Quit":
                break
            for label, fn in TOP_SECTIONS:
                if label == chosen:
                    fn(screen)
                    curses.curs_set(0)
                    screen.nodelay(False)
                    break
        elif key == ord('q'):
            break


if __name__ == "__main__":
    curses.wrapper(launcher)
