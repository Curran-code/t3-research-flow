"""Read-only experiment snapshots for T3 Code. All records are untrusted text."""

from collections import Counter
from datetime import datetime, timezone
from html import escape
import math
import re
from urllib.parse import urlsplit


# The order also determines where each group appears in the list.
_STATUS = {
    "needs_user": "等你处理",
    "running": "运行中",
    "investigating": "自主排查",
    "review": "整理结果",
    "ready": "待启动",
    "paused": "已暂停",
    "completed": "已完成",
    "unknown": "未知",
}


def _text(value):
    return escape(str(value)) if value is not None else ""


def _time(value):
    try:
        when = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return when.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    except (ValueError, OverflowError):
        return "时间未知"


def _thread_url(value):
    raw = str(value or "").strip()
    markdown = re.fullmatch(r"\[.*\]\(([^\s()]+)\)", raw)
    url = markdown.group(1) if markdown else raw
    # T3 supplies [title](t3-thread://v2/environment/thread). Do not turn
    # arbitrary locations, script URLs or text from the log into actions.
    if not re.fullmatch(r"(?:t3-thread|t3|t3code)://[\w.~/:-]+", url, re.ASCII):
        return ""
    if not urlsplit(url).netloc:
        return ""
    return url


def _link(value):
    url = _thread_url(value)
    if not url:
        return ""
    return (f'<a href="{escape(url)}" target="_blank" rel="noopener noreferrer">'
            '进入实验对话 <span aria-hidden="true">↗</span></a>')


def _percent(value):
    try:
        percentage = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(percentage) or not 0 <= percentage <= 100:
        return None
    return f"{percentage:.1f}".removesuffix(".0") + "%"


def _progress(value):
    label = _percent(value)
    if not label:
        return ""
    return (f'<span class="progress"><span class="track"><span style="width:{label}">'
            f'</span></span><span>{label}</span></span>')


def _metadata(item):
    parts = []
    if item.get("run"):
        parts.append(str(item["run"]))
    if item.get("gpu") not in (None, ""):
        parts.append("CPU" if item["gpu"] == "cpu" else "GPU " + str(item["gpu"]))
    if item.get("total"):
        parts.append(f'已完成 {item.get("done", 0)}/{item["total"]} 次')
    return " · ".join(parts)


def _row(item, status):
    metadata = _text(_metadata(item))
    progress = _progress(item.get("progress"))
    action = status == "needs_user"
    content = ""
    if action:
        problem = item.get("help") or {}
        fields = (("issue", "问题"), ("tried", "已排查"), ("decision", "需要你"))
        content = '<dl>' + "".join(
            f'<dt>{label}</dt><dd>{_text(problem[key])}</dd>'
            for key, label in fields if problem.get(key)
        ) + '</dl>'
        if content == "<dl></dl>":
            content = "<p>请在该实验对话中查看具体问题。</p>"
    if item.get("summary"):
        content += f'<p>{_text(item["summary"])}</p>'
    return f"""
    <details data-status="{status}"{" open" if action else ""}>
      <summary>
        <span class="description">
          <span class="name"><code>{_text(item.get("id"))}</code>{_text(item.get("title"))}</span>
          <span class="meta">{metadata}</span>
        </span>
        {progress}
        <span class="state"><i></i>{_STATUS[status]}</span>
        <span class="arrow" aria-hidden="true"></span>
      </summary>
      <section>{content}
        <footer><span>更新于 {_time(item.get("updated"))}</span>{_link(item.get("link"))}</footer>
      </section>
    </details>"""


def _rows(data):
    order = {status: i for i, status in enumerate(_STATUS)}
    rows = []
    for item in data.get("experiments", []):
        state = str(item.get("status"))
        rows.append((item, state if state in order else "unknown"))
    return sorted(rows, key=lambda pair: order[pair[1]])


def _markdown(value):
    text = " ".join(str(value).split()) if value is not None else ""
    return re.sub(r"([\\`*_\[\]|<>~])", r"\\\1", text)


def render_text(data: dict) -> str:
    """Compact Markdown when HTML cannot be embedded in this T3 environment."""
    rows = _rows(data)
    lines = [f'**{_markdown(data.get("project") or "实验监控")}** · 快照 · {_time(data.get("updated"))}']
    if not rows:
        return lines[0] + "\n\n还没有登记实验。"
    counts = Counter(state for _, state in rows)
    totals = [f"共 {len(rows)} 个实验"] + [f"{_STATUS[state]} {n}" for state, n in counts.items()]
    lines += ["", " · ".join(totals), ""]
    for item, state in rows:
        name = _markdown(item.get("title"))
        raw = str(item.get("link") or "")
        url = _thread_url(raw)
        if url:
            # Preserve the native T3 link exactly, but never copy nested Markdown links or HTML.
            if re.fullmatch(r"\[[^\n\r<>]*\]\([^)]+\)", raw) and "](" not in raw.rsplit("](", 1)[0]:
                name = raw
            else:
                name = f"[{name or '进入实验对话'}]({url})"
        fields = [_markdown(item.get("id")), name, _STATUS[state], _markdown(_metadata(item)),
                  _percent(item.get("progress"))]
        lines.append("- " + " · ".join(filter(None, fields)))
        if state == "needs_user":
            problem = item.get("help") or {}
            for key, label in (("issue", "问题"), ("tried", "已排查"), ("decision", "需要你")):
                if problem.get(key):
                    lines.append(f"  - **{label}**　{_markdown(problem[key])}")
    return "\n".join(lines)


def render(data: dict) -> str:
    """Return a standalone HTML snapshot. No remote fetches or filesystem reads."""
    rows = _rows(data)
    counts = Counter(status for _, status in rows)
    tabs = '<button data-filter="all" aria-pressed="true">全部 <b>%d</b></button>' % len(rows)
    for status, label in _STATUS.items():
        if counts[status]:
            tabs += (f'<button data-filter="{status}" aria-pressed="false">'
                     f'{label} <b>{counts[status]}</b></button>')
    if rows:
        body = f"""
          <nav aria-label="按状态筛选">
            <div class="tabs">{tabs}</div>
            <input type="search" placeholder="搜索实验、GPU 或摘要" aria-label="搜索实验、GPU 或摘要">
          </nav>
          <div id="list">
            {''.join(_row(item, status) for item, status in rows)}
          </div>
          <div class="empty" role="status" hidden>没有符合条件的实验</div>
          <script>{_FILTERS}</script>"""
    else:
        body = ('<div class="empty">还没有登记实验。<br>'
                '在项目的独立会话中声明「你是这个项目的实验 Agent」即可加入。</div>')

    return f"""<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>实验监控</title><style>{_STYLE}</style></head>
<body><main>
  <header><strong>{_text(data.get("project") or "实验监控")}</strong>
    <span>快照 · {_time(data.get("updated"))}</span></header>
  {body}
</main></body>
</html>"""


_FILTERS = """
const buttons = Array.from(document.querySelectorAll('button[data-filter]'));
const entries = Array.from(document.querySelectorAll('details'), row => ({
  row, text: row.textContent.toLowerCase().replace(/\\s+/g,' ')
}));
const query = document.querySelector('input');
function filter() {
  const choice = buttons.find(button => button.getAttribute('aria-pressed') === 'true').dataset.filter;
  const terms = query.value.toLowerCase().trim().split(/\\s+/);
  for (const {row,text} of entries) {
    row.hidden = (choice !== 'all' && choice !== row.dataset.status) || !terms.every(t => text.includes(t));
  }
  document.querySelector('.empty').hidden = entries.some(item => !item.row.hidden);
}
for (const button of buttons) {
  button.addEventListener('click', () => {
    for (const item of buttons) item.setAttribute('aria-pressed', String(item === button));
    filter();
  });
}
query.addEventListener('input', filter);
"""

_STYLE = """
* { box-sizing:border-box }
[hidden] { display:none!important }
body { margin:0; font:14px/1.5 var(--font-sans,system-ui,sans-serif); color:var(--foreground,#172128) }
main {
  --soft:var(--muted-foreground,#64748b); --line:var(--border,#d9dfe5);
  --blue:var(--info,#166896); --green:var(--success,#15835d);
  --warn:var(--destructive,#bd4032); --r:var(--radius,8px);
  overflow-wrap:anywhere; font-variant-numeric:tabular-nums;
}
header, nav, .tabs, footer, .state, .progress { display:flex; align-items:center; flex-wrap:wrap }
header, nav, footer { justify-content:space-between; gap:6px 14px }
header strong { font-weight:620; font-size:16px }
header span, footer, .meta, .progress { color:var(--soft); font-size:12px }
nav { margin:14px 0 4px }
.tabs { gap:4px; flex:1 1 auto }
input, button { color:inherit; font:inherit; font-size:13px; border-radius:var(--r); background:transparent }
input { border:1px solid var(--line); padding:6px 10px; width:176px; min-width:0; max-width:100% }
button { padding:6px 9px; cursor:pointer; border:0; color:var(--soft) }
button b { margin-left:3px; font-weight:550 }
button[data-filter=needs_user] { color:var(--warn) }
button:hover, summary:hover { background:color-mix(in srgb, currentColor 4%, transparent) }
button[aria-pressed=true] { background:var(--secondary,#e8edf1); color:var(--secondary-foreground,#152739) }
button:focus-visible, summary:focus-visible, input:focus-visible, a:focus-visible {
  outline:2px solid var(--ring,#3684b2); outline-offset:-2px;
}
#list { margin-top:12px }
details { --tone:var(--soft); border-bottom:1px solid var(--line) }
details[data-status=completed] { --tone:var(--green) }
details[data-status=running] { --tone:var(--blue) }
details[data-status=needs_user] {
  --tone:var(--warn); border:1px solid color-mix(in srgb, var(--warn) 34%, var(--line));
  background:color-mix(in srgb, var(--warn) 4%, transparent);
  border-radius:var(--r); margin:8px 0;
}
summary {
  display:grid; grid-template-columns:minmax(0,1fr) minmax(96px,21%) 5.5em 12px;
  align-items:center; gap:5px 16px; padding:13px 12px; cursor:pointer; list-style:none;
}
summary::-webkit-details-marker { display:none }
.description, .name, .meta { display:block }
.name { font-weight:560 }
.meta { margin-top:3px; line-height:1.4 }
code { font:12px var(--font-mono,monospace); color:var(--soft); margin-right:10px }
.progress { flex-wrap:nowrap; gap:7px; justify-content:space-between }
.track { display:block; flex:1; height:5px; background:var(--line); border-radius:6px; overflow:hidden }
.track span { display:block; background:var(--tone); height:5px; border-radius:inherit }
.state { grid-column:3; justify-content:flex-end; gap:6px; font-size:13px; color:var(--tone) }
i { background:currentColor; width:6px; height:6px; border-radius:50% }
.arrow { grid-column:4; width:7px; height:7px; border-right:1.5px solid; border-bottom:1.5px solid;
         color:var(--soft); transform:rotate(-45deg) }
details[open] .arrow { transform:translateY(-2px) rotate(45deg) }
section { padding:0 12px 12px; font-size:13px }
dl { display:grid; grid-template-columns:4em minmax(0,1fr); gap:6px; margin:0 0 12px }
dt { font-weight:550; color:var(--soft) }
dd, p { white-space:pre-wrap }
dd { margin:0 }
p { margin:0 0 12px }
a { color:var(--blue); text-decoration:none; font-weight:550; font-size:13px }
a:hover { text-decoration:underline }
.empty { color:var(--soft); font-size:13px; line-height:1.8; margin-top:16px }
@media (max-width:580px) {
  header, nav { gap:7px }
  button { padding:6px 7px }
  input { width:100% }
  summary { grid-template-columns:minmax(0,1fr) max-content 9px; column-gap:8px; padding:12px 9px }
  .state { grid-column:2; grid-row:1; font-size:12px }
  .arrow { grid-column:3; grid-row:1 }
  .progress { grid-row:2; grid-column:1 / -1 }
  section { padding:0 9px 12px }
}
"""


def demo() -> dict:
    """Synthetic data for UI verification, never returned from project queries."""
    stamp = "2026-12-19T06:00:00Z"
    values = [
        ("基线复现", "completed", 0, 3, 3, 100, "三次评测已完成，配置与指标已保存。"),
        ("损失函数权重对比", "running", 1, 8, 15, 63, "正在验证第三组权重。"),
        ("模型结构消融", "needs_user", 2, 0, 3, None, ""),
        ("随机裁剪强度", "running", 3, 1, 6, 34, "三档裁剪强度，每档两次。"),
        ("评估协议复核", "investigating", None, 1, 2, None, "正在核对验证集样本索引。"),
    ]
    rows = []
    for i, (title, state, gpu, done, total, pct, summary) in enumerate(values, 1):
        rows.append(dict(id=f"E{i:03}", title=title, status=state, gpu=gpu, done=done, total=total,
                         progress=pct, summary=summary, updated=stamp, run=f"R{min(total,done+1):03}"))
    rows[2]["help"] = dict(issue="显存不足，训练已暂停。", tried="已排除显存泄漏，保留原批次大小。",
                           decision="指定可用的更大显存 GPU，或决定是否调整批次大小。")
    return {"project": "视觉模型研究 · 示例数据", "updated": stamp, "experiments": rows}
