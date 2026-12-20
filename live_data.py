"""Short, project-scoped, read-only snapshots for the live monitor."""

from contextlib import closing, ExitStack
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import stat

from runs import birth


class BoardUnavailable(RuntimeError):
    """Transient failure. Keep the previous frame and retry on the next refresh."""


# Fetch only the current group and its most recent attempt for each experiment.
# Never expose workspace paths, command lines, process IDs, notes or log contents.
_ROWS = """
WITH latest AS (
    SELECT owner, max(id) AS bid FROM batches GROUP BY owner
), attempts AS (
    SELECT r.batch, max(r.id) AS rid, sum(r.state='ok') AS done
    FROM runs r JOIN latest l ON l.bid=r.batch AND l.owner=r.owner
    GROUP BY r.batch
)
SELECT m.id,m.title,m.link,m.status,m.updated,m.help,
       b.total,b.policy,b.state AS batch_state,coalesce(nullif(b.summary,''),b.title,'') AS summary,
       a.done,r.id AS rid,r.state AS run_state,r.started,r.ended,r.pid,r.birth,r.folder,r.spec
FROM members m
LEFT JOIN latest l ON m.id=l.owner
LEFT JOIN batches b ON b.id=l.bid
LEFT JOIN attempts a ON a.batch=l.bid
LEFT JOIN runs r ON r.id=a.rid
WHERE m.workspace IS NOT NULL ORDER BY m.rowid
"""


def _read_rows(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or path.resolve() != path:
        raise BoardUnavailable("无法安全读取这个项目的监控数据")
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True, timeout=.15)) as db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA query_only=ON')
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('BEGIN')
        project = db.execute('SELECT name FROM project LIMIT 1').fetchone()
        if project is None:
            raise BoardUnavailable('项目还未初始化')
        return project['name'], db.execute(_ROWS).fetchall()


def _object(blob):
    try:
        value = json.loads(blob)
    except (ValueError, TypeError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def _json_at(directory, name):
    """No FIFO waits, symlink traversal, unbounded reads or file descriptor leaks."""
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_nlink != 1 or info.st_size > 65536):
                return {}, 0
            blob = os.read(fd, 65537)
            data = _object(blob) if len(blob) <= 65536 else {}
            return data, info.st_mtime if data else 0
        finally:
            os.close(fd)
    except OSError:
        return {}, 0


def _outputs(root, row):
    # The DB stores the absolute path. Only open the expected private run subtree,
    # component by component, even if the training script replaced output/ itself.
    if not row['folder']:
        return {}, {}, 0
    try:
        parts = Path(row['folder']).relative_to(root).parts
        if len(parts) != 3 or parts[:2] != ('runs', row['id']) or '..' in parts:
            return {}, {}, 0
        with ExitStack() as stack:
            fd = None
            for part in (root, *parts, 'output'):
                fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                stack.callback(os.close, fd)
                if os.fstat(fd).st_uid != os.getuid():
                    return {}, {}, 0
            progress, pt = _json_at(fd, 'progress.json')
            metrics, mt = _json_at(fd, 'metrics.json')
            return progress, metrics, max(pt, mt)
    except (OSError, ValueError, TypeError):
        return {}, {}, 0


def _number(value):
    return type(value) in (float, int) and -1e100 < value < 1e100 and math.isfinite(value)


def _progress(data):
    pct = data.get('percent')
    if _number(pct) and 0 <= pct <= 100:
        return pct
    done, total = data.get('done'), data.get('total')
    if _number(done) and _number(total) and 0 <= done <= total and total > 0:
        return round(100 * done / total, 1)
    return None


_PRIVATE = re.compile(r'password|passwd|token|secret|api[_-]?key|credential|auth|cookie|private[_-]?key|密钥|密码', re.I)


def _metrics(data):
    result = {}
    for key, value in data.items():
        if not _number(value) or _PRIVATE.search(key) or '..' in key:
            continue
        if re.fullmatch(r'[\w][\w.%@ -]{0,27}(?:/[\w.%@-]{1,16})?', key) and len(key) <= 32:
            result[key] = value
        if len(result) == 6:
            break
    return result


def _text(value, limit):
    if not isinstance(value, str):
        return ''
    value = re.sub(r'[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069\ud800-\udfff]', ' ', value)
    if _PRIVATE.search(value) or re.search(r'(?i)\bbearer\s+\S+|\bsk-[\w-]{12,}', value):
        return '敏感信息已隐藏，请在实验会话中查看'
    return re.sub(r'(?<![\w/])(?:~?/(?!/)|https?://)[^\s，。；]+', '…', value[:limit]).strip()


def _link(value):
    link = re.fullmatch(r'(?:\[([^\[\]\r\n]{1,300})\]\()?(t3-thread://v2/[\w-]+/[\w-]+)\)?', value or '')
    if not link:
        return ''
    return f'[{_text(link[1],300)}]({link[2]})' if link[1] else link[2]


def _date(value):
    try:
        date = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return date.astimezone(timezone.utc) if date.tzinfo else date.replace(tzinfo=timezone.utc)
    except (AttributeError, ValueError, OverflowError):
        return None


def _stamp(date):
    return date.isoformat(timespec='seconds') if date else None


def _project_row(root, row, now):
    data, metrics, mtime = _outputs(root, row)
    state, run_state = row['status'], row['run_state']
    if state == 'running' and run_state == 'running' and (
            not row['birth'] or row['birth'] != birth(row['pid'])):
        state = 'investigating'
    done, total = row['done'] or 0, row['total'] or 0
    pct = 100 if run_state == 'ok' else _progress(data)
    partial = (pct or 0)/100 if run_state == 'running' else 0
    overall = round(100*(done + partial)/total, 1) if total and (done or pct is not None) else None
    help_info = None
    if state == 'needs_user':
        fields = _object(row['help'])
        help_info = {k: _text(fields.get(k), 900) for k in ('issue', 'tried', 'decision')}
    start, end = _date(row['started']), _date(row['ended'])
    updated = _date(row['updated']) or start or now
    if 0 < mtime <= now.timestamp():
        updated = max(updated, datetime.fromtimestamp(mtime, tz=timezone.utc))
    elapsed = None
    if start and (end or run_state == 'running'):
        elapsed = max(0, int(((end or now)-start).total_seconds()))
    gpu = str(_object(row['spec']).get('gpu',''))
    if not re.fullmatch(r'cpu|[0-9]+(?:,[0-9]+)*', gpu):
        gpu = ''
    return dict(id=_text(row['id'], 40), title=_text(row['title'],180), link=_link(row['link']),
                status=state, progress=overall, done=done, total=total, gpu=gpu,
                updated=_stamp(updated), summary=_text(row['summary'],900), help=help_info,
                run=f"R{row['rid']:04d}" if row['rid'] else '', run_state=run_state,
                batch_state=row['batch_state'], policy=row['policy'], run_progress=pct,
                run_started=_stamp(start), run_ended=_stamp(end), elapsed_seconds=elapsed,
                metrics=_metrics(metrics))


def read_board(db_path):
    """Read a new frame. A missing/busy database is distinct from an empty project."""
    path = Path(db_path).absolute()
    try:
        name, rows = _read_rows(path)
    except FileNotFoundError:
        raise BoardUnavailable('未找到项目数据库，请先初始化项目') from None
    except sqlite3.OperationalError as exc:
        if 'locked' in str(exc) or 'busy' in str(exc):
            raise BoardUnavailable('数据库繁忙，稍后重试') from None
        raise BoardUnavailable('监控暂时无法读取项目状态') from None
    except (OSError, sqlite3.Error, RuntimeError):
        raise BoardUnavailable('监控暂时无法读取项目状态') from None
    # Release SQLite's read lock before touching progress files or checking processes.
    now = datetime.now(timezone.utc)
    return dict(project=_text(name,180),updated=_stamp(now),
                experiments=[_project_row(path.parent,row,now) for row in rows])
