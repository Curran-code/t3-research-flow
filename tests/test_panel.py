"""Validate the dashboard without starting a server or creating T3 sessions."""

import math
from html.parser import HTMLParser
import unittest

import panel


class _Page(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.tags = []
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))

    def attributes(self, key):
        return [attrs for tag, attrs in self.tags if tag == key]


class DashboardTest(unittest.TestCase):
    def test_only_explicit_help_is_open_and_priority_sorted(self):
        data = panel.demo()
        for experiment in data["experiments"]:
            if experiment["status"] != "needs_user":
                experiment["help"] = {"issue": "旧的临时故障不应出现在面板上"}
        html = panel.render(data)
        cards = _Page(html).attributes("details")
        self.assertEqual(cards[0]["data-status"], "needs_user")
        self.assertEqual([card["data-status"] for card in cards if "open" in card], ["needs_user"])
        self.assertNotIn("旧的临时故障", html)
        self.assertIn(data["experiments"][2]["help"]["decision"], html)
        self.assertIn("GPU 0", html)
        self.assertIn("自主排查", html)
        self.assertIn("运行中 <b>2</b>", html)
        self.assertIn("全部 <b>5</b>", html)
        self.assertEqual(html.count('class="progress"'), 3)

    def test_values_are_text_and_cannot_supply_markup_script_or_style(self):
        attack = '"><img src="x" onerror="alert(0)"><script>attack()</script>'
        html = panel.render({
            "project": attack,
            "experiments": [
                dict(id=attack, status="needs_user", run=attack, gpu=attack, progress=attack,
                     title=attack, updated=attack, summary=attack, help={"issue": attack},
                     total=attack, done=attack),
                dict(id="E2", status=attack, link=attack),
            ],
        })
        page = _Page(html)
        self.assertIn("&lt;img", html)
        self.assertNotIn(attack, html)
        self.assertEqual(len(page.attributes("script")), 1)
        self.assertEqual(page.attributes("img"), [])
        self.assertEqual(page.attributes("a"), [])
        self.assertFalse(any("style" in attrs or "onerror" in attrs for _, attrs in page.tags))
        self.assertIn("未知", html)

    def test_links_only_open_t3_sessions(self):
        thread = "t3-thread://v2/9999-bb/1234-a"
        links = [
            f"[a [b] c]({thread})", "t3://thread/a5", "[title](javascript:alert(1))",
            "javascript:alert(1)", "data:text/html,abc", "file:///etc/shadow",
            "https://external.invalid", "//example.invalid/", "t3://a\" onclick=\"bad",
        ]
        html = panel.render({"experiments": [dict(id=i, link=url) for i, url in enumerate(links)]})
        anchors = _Page(html).attributes("a")
        self.assertEqual([a["href"] for a in anchors], [thread, links[1]])
        for a in anchors:
            self.assertIn("noopener", a["rel"])

    def test_progress_and_timestamps(self):
        percentages = [None, math.inf, float("nan"), "unknown", -1, 101, 0, 50.3, 100]
        html = panel.render({"updated": "2026-12-19T08:30:00+08:00", "experiments": [
            dict(progress=p, status="running") for p in percentages
        ]})
        self.assertIn("快照 · 2026-12-19 00:30 UTC", html)
        self.assertEqual(html.count('class="progress"'), 3)
        for label in ["0%", "50.3%", "100%"]:
            self.assertIn(f">{label}<", html)

    def test_mobile_layout_has_a_separate_progress_row_and_wraps_long_labels(self):
        title = "name-" + "X" * 120
        html = panel.render({"experiments": [dict(status="running", title=title, progress=65)]})
        self.assertIn("width=device-width", html)
        self.assertIn("overflow-wrap:anywhere", html)
        self.assertIn(title, html)
        css = html.split("@media (max-width:580px)")[1].split("</style>")[0]
        self.assertIn("minmax(0,1fr)", css)
        self.assertIn(".progress { grid-row:2; grid-column:1 / -1", css)
        self.assertIn("input { width:100%", css)

    def test_empty_state_not_demo_or_error(self):
        html = panel.render({"project": "测试项目", "experiments": []})
        self.assertIn("还没有登记实验", html)
        self.assertNotIn("示例数据", html)
        self.assertNotIn("<details", html)
        self.assertNotIn("<script>", html)
        self.assertIn("还没有登记实验", panel.render_text({}))

    def test_markdown_snapshot_preserves_t3_links_and_limits_alerts(self):
        data = panel.demo()
        link = "[实验 E001](t3-thread://v2/abc/123)"
        data["experiments"][0].update(link=link, help={"issue": "已经自行处理"})
        data["experiments"][1].update(link="[不安全](javascript:attack())")
        text = panel.render_text(data)
        self.assertIn(link, text)
        self.assertNotIn("javascript:", text)
        self.assertIn("63%", text)
        self.assertIn("GPU 0", text)
        self.assertIn("已完成 8/15 次", text)
        self.assertNotIn("已经自行处理", text)
        self.assertIn(data["experiments"][2]["help"]["tried"], text)
        self.assertLess(text.index("E003"), text.index("E001"))


if __name__ == "__main__":
    unittest.main()
