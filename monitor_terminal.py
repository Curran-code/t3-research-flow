"""Read-only T3 terminal view. Closing this screen has no effect on training."""
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
import math
import os
import re
import select
import signal
import sys
import termios
import time
import tty
import unicodedata

import live_data


_INTERVAL = 2
_STATES = {
    "needs_user": ("等你处理", "1;31"),
    "running": ("运行中", "1;36"),
    "investigating": ("自主排查", "33"),
    "review": ("整理结果", "35"),
    "ready": ("待启动", "0"),
    "paused": ("已暂停", "0"),
    "completed": ("已完成", "32"),
    "unknown": ("未知", "0"),
}
_ORDER = {name: i for i, name in enumerate(_STATES)}
_PRIVATE = re.compile(r"(?:[a-z][\w+.-]*://|~?/|\.\.?/|[a-z]:\\)[^\s，。；]*", re.I)


def _clean(value):
    # Exclude terminal controls, direction overrides and nonprinting marks, even
    # if presented by a future data source that doesn't sanitize display text.
    s = "".join(c if c.isprintable() else " " for c in str("" if value is None else value)[:1000]
                if unicodedata.category(c)[0] != "M")
    return " ".join(_PRIVATE.sub("…", s).split())


def _width(text):
    return sum(2 if unicodedata.east_asian_width(c) in ("W", "F") else 1 for c in text)


def _fit(text, width):
    if width < 1:
        return ""
    if _width(text) <= width:
        return text
    used = 0
    for i, char in enumerate(text):
        used += _width(char)
        if used >= width:
            return text[:i] + "…"
    return text


def _pad(text, width):
    text = _fit(text, width)
    return text + " " * (width - _width(text))


def _clock(stamp):
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone(timezone.utc).strftime("%H:%M:%S")
    except (ValueError, AttributeError, OverflowError):
        return "--:--:--"


def _timer(seconds):
    if not isinstance(seconds, int) or seconds < 0:
        return "--:--:--"
    h, rest = divmod(seconds, 3600)
    return f"{h:02d}:{rest // 60:02d}:{rest % 60:02d}"


def _bar(pct, width):
    if not isinstance(pct, (int, float)) or not 0 <= pct <= 100 or not math.isfinite(pct):
        return "·" * width + "     —"
    filled = int(pct * width / 100)
    label = f"{pct:.1f}".removesuffix(".0")
    return "█" * filled + "░" * (width - filled) + f" {label:>4}%"


def _experiment(row, width):
    """Pairs of plain text and trusted ANSI styles. Never render links, paths or logs."""
    label, style = _STATES.get(row.get("status"), _STATES["unknown"])
    ident = _clean(row.get("id"))
    gpu = _clean(row.get("gpu"))
    device = "CPU" if gpu == "cpu" else f"GPU {gpu}" if gpu else "—"
    title = _clean(row.get("title"))
    run = _clean(row.get("run")) or "—"
    done, total = row.get("done"), row.get("total")
    count = f"{done}/{total}" if isinstance(done, int) and isinstance(total, int) and total else "—"
    elapsed = _timer(row.get("elapsed_seconds"))
    if width >= 88:
        left = _pad(f"{ident}  {title}", width - 65)
        yield (f"{left}  {_pad(label, 8)}  {_bar(row.get('progress'), 10)}  "
               f"{_pad(count, 7)}  {_pad(device, 9)}  {_pad(run, 5)}  {elapsed}", style)
    else:
        yield (f"{ident}  {label}  {title}", style)
        detail = f"  {_bar(row.get('progress'), 9)}  {count}  {device}  {run}  {elapsed}"
        if _width(detail) <= width:
            yield (detail, "")
        else:
            yield (f"  {_bar(row.get('progress'), 6)}  {count}", "")
            yield (f"  {device}  {run}  {elapsed}", "")
    if row.get("status") == "needs_user":
        help_info = row.get("help") or {}
        for field, name in (("issue", "问题"), ("tried", "已排查"), ("decision", "需要你")):
            value = _clean(help_info.get(field))
            if value:
                yield ("  " + name + "  " + value, "1" if field == "decision" else "")


def render(data, width=96, height=None, offset=0, stale=False, color=False):
    """Format a bounded frame and return its lines with the maximum scroll offset."""
    clock = _clock((data or {}).get("updated"))
    name = _clean((data or {}).get("project")) or "实验监控"
    live = height is not None
    mode = "读取失败 · 正在重试" if stale else ("实时 · 2s" if live else "快照")
    header = [(f"{mode}   {name}", "33" if stale else "1;36")]
    body = []
    if data is None:
        body.append(("暂时无法读取实验数据", ""))
    else:
        rows = data.get("experiments", [])
        counts = Counter(row.get("status") for row in rows)
        first = f"实验 {len(rows)}    运行 {counts['running']}"
        rest = f"待处理 {counts['needs_user']}    完成 {counts['completed']}"
        if width >= _width(first + "    " + rest):
            header.append((first + "    " + rest, "1"))
        else:
            header.extend(((first, "1"), (rest, "1")))
        if width >= 88 and rows:
            header.append((_pad("实验", width - 65) + "  " + _pad("状态", 8) + "  " +
                           _pad("整组进度", 16) + "  " + _pad("次数", 7) + "  " +
                           _pad("设备", 9) + "  " + _pad("运行", 5) + "  用时", ""))
        for row in sorted(rows, key=lambda r: _ORDER.get(r.get("status"), 99)):
            body.extend(_experiment(row, width))
        if not rows:
            body.extend([("还没有登记实验", "1"),
                         ("在独立对话中声明实验身份", ""),
                         ("$research-join", "36")])
            if live:
                body.append(("登记后此处会自动更新", ""))
    if stale and data:
        header.append(("上次成功  " + clock + " UTC", "33"))
    if not stale and width >= 48:
        left = _fit(header[0][0], width - 16)
        header[0] = (_pad(left, width - 12) + clock + " UTC", header[0][1])
    footer = []
    limit = 0
    if live:
        slots = max(1, height - len(header) - 1)
        limit = max(0, len(body) - slots)
        start = min(limit, max(0, offset))
        body = body[start:start + slots]
        hint = "q 退出"
        if limit:
            hint += f"  j/k 滚动 {start+1}/{limit+1}"
        if width < 48 and not stale:
            hint += f"  {clock} UTC"
        footer.append((hint, ""))
    frame = header + body + footer
    lines = []
    for text, style in frame[:height]:
        line = _fit(text, width)
        lines.append(f"\033[{style}m{line}\033[0m" if color and style else line)
    return lines, limit


def _emit(text):
    # A disconnected PTY must not leave buffered output to flush at interpreter exit.
    raw = memoryview(text.encode("utf-8"))
    while raw:
        written = os.write(sys.stdout.fileno(), raw)
        if not written:
            raise BrokenPipeError
        raw = raw[written:]


@contextmanager
def _screen(fd):
    saved = termios.tcgetattr(fd)
    def stop(*_):
        raise KeyboardInterrupt
    # A terminal launcher may have inherited an ignored SIGINT from a shell.
    old = {s: signal.signal(s, stop) for s in (signal.SIGHUP, signal.SIGTERM, signal.SIGINT)}
    try:
        tty.setcbreak(fd)
        _emit("\033[?1049h\033[?25l")
        yield
    finally:
        for sig, action in old.items():
            signal.signal(sig, action)
        try:
            termios.tcsetattr(fd, termios.TCSANOW, saved)
        finally:
            _emit("\033[0m\033[?25h\033[?1049l")


def _read(path, previous):
    try:
        return live_data.read_board(path), False
    except (live_data.BoardUnavailable, OSError, ValueError, TypeError, OverflowError):
        return previous, True


def run(db_path):
    """Foreground only. A pipe or noninteractive invocation prints one snapshot."""
    if not (sys.stdout.isatty() and sys.stdin.isatty()) or os.environ.get("TERM") == "dumb":
        data, _ = _read(db_path, None)
        print("\n".join(render(data)[0]))
        return
    fd = sys.stdin.fileno()
    color = "NO_COLOR" not in os.environ
    data, stale, offset, refresh = None, False, 0, 0
    try:
        with _screen(fd):
            while True:
                if time.monotonic() >= refresh:
                    data, stale = _read(db_path, data)
                    refresh = time.monotonic() + _INTERVAL
                cols, rows = os.get_terminal_size(sys.stdout.fileno())
                frame, limit = render(data, max(1, (cols or 80) - 1), rows or 24, offset, stale, color)
                offset = min(offset, limit)
                _emit("\033[H" + "\033[K\r\n".join(frame) + "\033[J")
                if not select.select([fd], [], [], max(0, refresh - time.monotonic()))[0]:
                    continue
                key = os.read(fd, 32)
                if not key or key in (b"q", b"Q", b"\x03", b"\x04"):
                    break
                if key in (b"j", b"\033[B"):
                    offset = min(limit, offset + 1)
                elif key in (b"k", b"\033[A"):
                    offset = max(0, offset - 1)
    except (KeyboardInterrupt, OSError, termios.error):
        return
