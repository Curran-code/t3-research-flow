"""Check the terminal renderer and its input loop without touching any real project."""
import contextlib
import io
import os
from pathlib import Path
import pty
import select
import signal
import subprocess
import sys
import termios
import time
import unittest
from unittest.mock import patch

import monitor_terminal as terminal


def board(*rows):
    return dict(project="测试项目", updated="2026-01-01T04:35:02+00:00", experiments=list(rows))


def row(state="running", **kw):
    value = dict(id="E001", title="验证集实验", gpu="0", run="R0021", done=1,
                 total=4, elapsed_seconds=3700, progress=35.5, status=state)
    value.update(kw)
    return value


class TerminalTests(unittest.TestCase):
    def test_counts_help_and_progress(self):
        data = board(row(), row("investigating", help={"issue": "不应发出求助"}),
                     row("needs_user", help=dict(issue="输入不足", tried="已检查", decision="指定数量")))
        text = "\n".join(terminal.render(data)[0])
        for label in ("35.5%", "GPU 0", "1/4", "01:01:40", "实验 3", "运行 1",
                      "待处理 1", "输入不足", "已检查", "指定数量", "04:35:02 UTC"):
            self.assertIn(label, text)
        self.assertNotIn("不应发出求助", text)
        self.assertLess(text.index("等你处理"), text.index("运行中"))
        self.assertNotIn("q 退出", text)

    def test_wide_and_narrow_and_scroll(self):
        data = board(*(row(id=f"E{i:03}", title="权重" * 200) for i in range(1, 31)))
        for width in (24, 35, 64, 88, 100, 151):
            lines, limit = terminal.render(data, width, 9)
            self.assertTrue(all(terminal._width(line) <= width for line in lines))
            self.assertLessEqual(len(lines), 9)
            self.assertIn("E001", "\n".join(lines))
            self.assertGreater(limit, 0)
            last, _ = terminal.render(data, width, 9, limit)
            self.assertIn("E030", "\n".join(last))

    def test_no_escape_or_path_leaks(self):
        malicious = "\x1b]8;;t3-thread://v2/ABC/XYZ\x07\x1b[2J\ud800\u202e\n\x9b /home/user/key"
        data = board(row("needs_user", title=malicious, link=malicious, run=malicious, gpu=malicious,
                         help={"issue": malicious, "tried": malicious, "decision": malicious}))
        data["project"] = malicious
        lines, _ = terminal.render(data, 200)
        for line in lines:
            self.assertTrue(line.isprintable())
            self.assertNotIn("/home", line)
            self.assertNotIn("t3-thread", line)

    def test_non_interactive_one_snapshot(self):
        output = io.StringIO()
        with patch.object(terminal.live_data, "read_board", return_value=board()) as read:
            with contextlib.redirect_stdout(output):
                terminal.run("fake")
            read.assert_called_once_with("fake")
        text = output.getvalue()
        self.assertIn("实验 0", text)
        self.assertIn("还没有登记实验", text)
        self.assertNotIn("实时", text)
        self.assertNotIn("\x1b", text)

    def test_pty_refresh_retry_and_exit(self):
        # Only the data source and interval are simulated. Actual cbreak, alternate
        # screen, retries and cleanup run inside an unprivileged child PTY.
        self.assertEqual(terminal._INTERVAL, 2)
        script = """
import signal
import monitor_terminal as t
signal.signal(signal.SIGINT, signal.SIG_IGN)
t._INTERVAL = .12
samples = iter(['empty', 'live', 'timeout', 'fixed'])
def read(_):
    name = next(samples, 'fixed')
    if name == 'timeout':
        raise t.live_data.BoardUnavailable('arbitrary failure /private/log')
    row = {'id':'E005','status':'running','progress':21 if name=='live' else 72}
    return {'project':'Demo', 'experiments':[] if name=='empty' else [row]}
t.live_data.read_board = read
t.run('unused')
"""
        for action in ("quit", "interrupt", "disconnect"):
            master, slave = pty.openpty()
            self.addCleanup(os.close, slave)
            original = termios.tcgetattr(slave)
            p = subprocess.Popen([sys.executable, "-B", "-c", script],
                                 cwd=Path(__file__).resolve().parents[1],
                                 env={**os.environ, "TERM": "xterm-256color"},
                                 stdin=slave, stdout=slave, stderr=slave)
            try:
                seen = b""
                deadline = time.monotonic() + 5
                while b"72%" not in seen and time.monotonic() < deadline:
                    if select.select([master], [], [], .15)[0]:
                        seen += os.read(master, 8192)
                    if p.poll() is not None:
                        break
                self.assertIn("还没有登记实验".encode(), seen)
                self.assertGreaterEqual(seen.count(b"21%"), 2)
                self.assertIn("读取失败".encode(), seen)
                self.assertIn(b"72%", seen)
                self.assertNotIn(b"/private/log", seen)
                if action == "disconnect":
                    os.close(master)
                    master = None
                elif action == "interrupt":
                    p.send_signal(signal.SIGINT)
                else:
                    os.write(master, b"q")
                self.assertEqual(p.wait(2), 0)
                if master is not None:
                    self.assertEqual(termios.tcgetattr(slave), original)
            finally:
                if master is not None:
                    os.close(master)
                if p.poll() is None:
                    p.kill()
                    p.wait()


if __name__ == "__main__":
    unittest.main()
