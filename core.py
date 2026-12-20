"""A project has one lead. Thread identities come from the T3 bridge, never titles."""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import uuid

import isolation
import memory

def require(ok, why):
    if not ok:
        raise ValueError(why)

def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')

def dump(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':'))

def string(value, label, limit=1000):
    require(isinstance(value, str) and value.strip() and len(value) <= limit,
            f'{label} 必须是 1 至 {limit} 字的文本')
    return value.strip()

def private(path):
    path = Path(path)
    require(not path.is_symlink(), '拒绝使用链接目录')
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    require(path.stat().st_uid == os.getuid() and path.is_dir(), '状态目录不属于当前用户')
    path.chmod(0o700)
    return path

def home():
    p = Path.home() / '.local/state/research-flow'
    require(p.resolve().is_relative_to(Path.home().resolve()), '状态路径必须在当前用户目录中')
    return private(p)

SCHEMA = """
CREATE TABLE IF NOT EXISTS project (project TEXT PRIMARY KEY, name TEXT, root TEXT, hub TEXT, link TEXT);
CREATE TABLE IF NOT EXISTS members (
    id TEXT PRIMARY KEY, thread TEXT UNIQUE NOT NULL, title TEXT, link TEXT,
    workspace TEXT UNIQUE, base TEXT, branch TEXT, status TEXT, help TEXT, updated TEXT);
CREATE TABLE IF NOT EXISTS reservations (
    token TEXT PRIMARY KEY, title TEXT, branch TEXT, base TEXT, base_ref TEXT, origin INTEGER, adopted TEXT);
CREATE TABLE IF NOT EXISTS batches (
    id INTEGER PRIMARY KEY, owner TEXT, title TEXT, total INTEGER, policy TEXT, created TEXT,
    state TEXT DEFAULT 'open', summary TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS one_batch ON batches(owner) WHERE state='open';
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY, owner TEXT, batch INTEGER, slot INTEGER, state TEXT, spec TEXT,
    folder TEXT, started TEXT, ended TEXT, pid INTEGER, birth TEXT, code TEXT, exitcode INTEGER, note TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS one_run ON runs(owner) WHERE state IN ('preparing','running');
CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY, sender TEXT, recipient TEXT, kind TEXT, body TEXT,
    channel TEXT, seq INTEGER, created TEXT, delivery TEXT, run_id TEXT, received TEXT,
    UNIQUE(channel, seq));
CREATE TABLE IF NOT EXISTS dialogs (
    id TEXT PRIMARY KEY, a TEXT, b TEXT, topic TEXT, initiator TEXT, closed INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY, owner TEXT, status TEXT, body TEXT, created TEXT);
"""

def open_db(path):
    conn = sqlite3.connect(path, timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys=ON')
    return conn

class Project:
    def __init__(self, req):
        self.req = req
        self.app = string(req['project'], 'T3 项目 ID')
        self.thread = string(req['thread'], 'T3 会话 ID')
        self.link = req.get('link', '')
        self.folder = home() / hashlib.sha256(self.app.encode()).hexdigest()[:32]
        self.file = self.folder / 'project.sqlite3'
        self.tag = self.folder.name[:10]
        if req['op'] == 'init':
            private(self.folder)
        else:
            require(self.file.is_file(), '尚未初始化。请在本项目的主会话运行 $research-init')
        require(not self.file.is_symlink(), '数据库路径异常')
        self.db = open_db(self.file)
        try:
            if req['op'] == 'init':
                self.db.executescript(SCHEMA)
            self.db.execute('BEGIN IMMEDIATE' if req['op'] not in
                            ('board','status','search','get','log','history','inbox','conversation','list','outbox','info') else 'BEGIN')
            if req['op'] == 'init':
                self.initialize()
            self.meta = self.one('SELECT * FROM project')
            require(self.meta and self.meta['project'] == self.app, '项目登记不一致')
            self.root = Path(self.meta['root'])
            self.me = self.one('SELECT * FROM members WHERE thread=?', self.thread)
            if self.me is None:
                require(req['op'] in ('join','info','board','monitor'), '当前对话未登记。仅在用户明确指定时使用 $research-join')
            self.actor = self.me['id'] if self.me else None
            if self.actor == 'monitor':
                require(req['op'] in ('monitor','board','info','status','receive','message','inbox'),
                        '监控会话只能展示状态与接收求助')
        except BaseException:
            self.db.close()
            raise

    def one(self, sql, *params):
        row = self.db.execute(sql, params).fetchone()
        return dict(row) if row else None

    def rows(self, sql, *params):
        return [dict(r) for r in self.db.execute(sql, params)]

    def initialize(self):
        r = self.req
        root = Path(r['root']).expanduser().resolve(strict=True)
        require(root.is_dir() and root.stat().st_uid == os.getuid(), '项目目录须属于当前用户')
        require(root != Path.home().resolve(), '请选择具体论文目录')
        old = self.one('SELECT * FROM project')
        if old:
            require(old['hub'] == self.thread and old['root'] == str(root), '已有主会话或根目录不一致，不能覆盖')
        else:
            self.db.execute('INSERT INTO project VALUES(?,?,?,?,?)',
                            (self.app, string(r.get('name') or root.name, '项目名', 180), str(root), self.thread, self.link))
            self.db.execute("INSERT INTO members VALUES('lead',?,'Research Lead',?,NULL,NULL,NULL,'ready',NULL,?)",
                            (self.thread, self.link, now()))
        memory.schema(self.db)
        # Initial facts are accepted only as part of creating the project. Running
        # init again cannot replace any previously approved research notes.
        if not old:
            keys = {'研究目标':'goals', '整体架构':'architecture', '当前进展':'progress', '评测口径':'evaluation'}
            for note in r.get('initial', []):
                section = note['section']
                require(section in keys, '初始化仅接受每个基础板块的一条已有事实摘要')
                memory.write(self.db, section, section, string(note['summary'],'摘要',1200),
                             note.get('detail',''), source='lead', evidence=note.get('evidence',''),
                             key='lead/'+keys.pop(section))

    def member(self, mid):
        row = self.one('SELECT * FROM members WHERE id=?', mid)
        require(row, '未登记的实验或主会话')
        return row

    def require_exp(self):
        require(self.actor and self.actor != 'lead', '只有登记的实验会话可以执行此操作')

    def monitor(self):
        require(self.req.get('explicit') is True and self.actor in (None, 'monitor'), '请在独立会话明确声明监控身份')
        existing=self.one("SELECT * FROM members WHERE id='monitor'")
        if existing:
            require(existing['thread']==self.thread, '本项目已有监控窗口')
            return existing
        self.db.execute("INSERT INTO members VALUES('monitor',?,'Experiment Monitor',?,NULL,NULL,NULL,'ready',NULL,?)",
                        (self.thread,self.link,now()))
        return self.member('monitor')

    def base(self):
        info = isolation.inspect_repo(self.root)
        require(Path(info['root']).resolve() == self.root, '请用 Git 仓库根目录初始化')
        r = self.req
        if r.get('from_run'):
            row = self.one('SELECT code FROM runs WHERE id=?', int(r['from_run']))
            require(row and row['code'], '指定运行没有可用代码快照')
            return row['code'], False
        if r.get('base'):
            return string(r['base'], 'Git 基线', 240), False
        return info['default_base'], info['default_base'].startswith('origin/')

    def prepare(self):
        require(self.actor == 'lead', '仅主会话可以在用户要求时创建新会话')
        r = self.req
        token = hashlib.sha256(dump([self.app, self.thread, string(r['request'], 'request')]).encode()).hexdigest()[:20]
        old = self.one('SELECT * FROM reservations WHERE token=?', token)
        if old:
            return old
        ref, origin = self.base()
        sha = isolation.resolve_base(self.root, ref)
        branch = f'rf-{self.tag}-{token[:10]}'
        self.db.execute('INSERT INTO reservations VALUES(?,?,?,?,?,?,NULL)',
                        (token, string(r['title'], '实验名称', 180), branch, sha, ref, int(origin)))
        return self.one('SELECT * FROM reservations WHERE token=?', token)

    def join(self, created=False):
        r = self.req
        thread, link = self.thread, self.link
        if created:
            require(self.actor == 'lead', '只有主会话可以登记刚创建的实验')
            slot = self.one('SELECT * FROM reservations WHERE token=?', r['token'])
            require(slot, '找不到创建记录')
            thread, link = string(r['target'], '实验会话'), r['targetLink']
            if slot['adopted']:
                m = self.member(slot['adopted'])
                require(m['thread'] == thread, '创建记录已绑定其他实验')
                return m
        old = self.one('SELECT * FROM members WHERE thread=?', thread)
        if old:
            require(old['id'] != 'lead' and not created, '此对话已有身份')
            return old
        number = self.one('SELECT count(*)+1 AS n FROM members WHERE workspace IS NOT NULL')['n']
        mid = f'E{number:03d}'
        if created:
            title, branch = slot['title'], slot['branch']
            work = Path(r['workspace']).resolve(strict=True)
            require(work != self.root, '新会话没有获得独立工作区')
            actual = isolation.verify_workspace(self.root, work, branch)
            head = actual['head']
            require(head == slot['base'], '基线已更新，须核实后重新登记')
            self.db.execute('UPDATE reservations SET adopted=? WHERE token=?', (mid, r['token']))
        else:
            title = string(r['title'], '实验名称', 180)
            suffix = uuid.uuid4().hex[:8]
            branch = f'rf-{self.tag}-{mid.lower()}-{suffix}'
            ref, _ = self.base()
            target = private(self.folder / 'worktrees') / f'{mid}-{suffix}'
            actual = isolation.create_workspace(self.root, target, branch, ref)
            work, head = Path(actual['path']), actual['head']
        self.db.execute("INSERT INTO members VALUES(?,?,?,?,?,?,?,'ready',NULL,?)",
                        (mid, thread, title, link, str(work), head, branch, now()))
        return self.member(mid)

    def status(self, state, body='', help_info=None):
        self.require_exp()
        self.db.execute('UPDATE members SET status=?,help=?,updated=? WHERE id=?',
                        (state, dump(help_info) if help_info else None, now(), self.actor))
        self.db.execute('INSERT INTO events(owner,status,body,created) VALUES(?,?,?,?)',
                        (self.actor, state, body, now()))

    def knowledge(self):
        r = self.req
        if r['op'] == 'get':
            return memory.get(self.db, int(r['id']), offset=int(r.get('offset', 0)), limit=int(r.get('limit',4000)))
        if r['op'] == 'search':
            return memory.search(self.db, r.get('query',''), r.get('sections'), limit=int(r.get('limit',8)),
                                 budget=int(r.get('budget',2600)), history=bool(r.get('history')))
        require(self.actor == 'lead', '讨论内容只能由用户明确指示主会话保存。实验结果请走报告流程。')
        require(r.get('userSaveRequested') is True,
                '讨论默认只留在对话。仅在用户本轮明确要求入库时，按最新版 research-memory 的 saveRequest 保存。')
        section = string(r['section'], '板块', 80)
        key = r.get('key')
        return memory.write(self.db, section, string(r['title'], '标题', 180), string(r['summary'], '摘要', 1200),
                            r.get('detail',''), source=self.actor, evidence=r.get('evidence',''),
                            key=f'{self.actor}/{key}' if key else None)

    def report_progress(self, msg):
        """Only the current experiment's registered report can feed its progress entry."""
        require(self.actor == msg['recipient'] == 'lead', '实验报告必须由主会话接收')
        body = msg['body']
        sender, bid = msg['sender'], body['batch']
        report = self.one('''SELECT n.id,n.summary,n.detail FROM rf_notes n
            JOIN batches b ON b.owner=n.source WHERE b.id=? AND n.id=? AND n.source=?
            AND n.section='实验记录' AND n."key"=?''', bid, body['record'], sender, msg['channel'])
        require(report and body['experiment']==sender and report['summary']==body['summary'],
                '报告与实验记录不匹配')
        # An older queued delivery must not roll back newer progress.
        if self.one("""SELECT 1 FROM messages WHERE sender=? AND recipient='lead' AND kind='report'
                    AND received IS NOT NULL AND rowid>(SELECT rowid FROM messages WHERE id=?)""",
                    sender, msg['id']):
            return None
        facts = self.req.get('facts')
        if facts is None:
            summary = report['summary']
        else:
            require(isinstance(facts, list) and 0 < len(facts) <= 8, '请选择报告中的事实摘录')
            parts = [string(x,'报告摘录',900) for x in facts]
            require(all(x in report['summary'] or x in report['detail'] for x in parts),
                    '自动整理只接受该报告的原文摘录。讨论和改进建议留在对话中。')
            summary = string(' '.join(parts),'进展摘要',900)
        stage = '阶段' if body.get('milestone') else '终稿'
        return memory.write(self.db, '当前进展', f'{sender} · 实验进展', summary,
                            f"{stage}，完成 {body['done']}/{body['total']} 次。详见实验记录 #{report['id']}。",
                            source='lead', evidence=f"batch={bid} record={report['id']}",
                            key=f'report-progress/{sender}')

    def add_msg(self, sender, recipient, kind, body, channel, seq):
        mid = uuid.uuid4().hex
        self.member(recipient)
        require(sender != recipient, '不能发给自己')
        self.db.execute('INSERT INTO messages VALUES(?,?,?,?,?,?,?,?,NULL,NULL,NULL)',
                        (mid,sender,recipient,kind,dump(body),channel,seq,now()))
        return self.message(mid)

    def message(self, mid):
        msg = self.one('SELECT * FROM messages WHERE id=?', mid)
        require(msg and self.actor in (msg['sender'], msg['recipient']), '当前对话不是这条消息的参与者')
        msg['body'] = json.loads(msg['body'])
        msg['target'] = self.member(msg['recipient'])['thread']
        msg['origin'] = self.member(msg['sender'])['thread']
        return msg

    def communications(self):
        r, op = self.req, self.req['op']
        if op == 'outbox':
            return self.rows('SELECT id,kind,recipient,channel,delivery,run_id,received FROM messages WHERE sender=? ORDER BY rowid DESC LIMIT 40', self.actor)
        if op == 'inbox':
            return self.rows('SELECT id,kind,sender,channel FROM messages WHERE recipient=? AND received IS NULL', self.actor)
        if op in ('message','receive','delivered'):
            m = self.message(r['id'])
            if op == 'receive':
                require(self.actor == m['recipient'], '接收人不符')
                if not m['received']:
                    if m['kind']=='report':
                        m['progressNote'] = self.report_progress(m)
                    self.db.execute('UPDATE messages SET received=? WHERE id=?', (now(),m['id']))
                m['alreadyReceived'] = bool(m['received'])
            elif op == 'delivered':
                require(self.actor == m['sender'] and r['target'] == m['target'], '投递对象不符')
                self.db.execute('UPDATE messages SET delivery=?,run_id=? WHERE id=? AND delivery IS NULL',
                                (r['delivery'],r['runId'],m['id']))
                return self.message(m['id'])
            return m
        if op == 'discuss':
            a, b = r.get('source',self.actor), r['to']
            require('monitor' not in (a,b), '监控窗口只接受人工求助')
            require(a != b and (self.actor in (a,b) or self.actor == 'lead'), '仅参与者或主会话可发起')
            require(r.get('authorized') is True, '需要用户指定本轮交流对象和主题')
            topic = string(r['topic'], '交流主题', 1800)
            channel = uuid.uuid4().hex
            self.member(a); self.member(b)
            self.db.execute('INSERT INTO dialogs VALUES(?,?,?,?,?,0)', (channel,a,b,topic,self.actor))
            if self.actor != a:
                return self.add_msg(self.actor,a,'invite',{'topic':topic,'peer':b},channel,0)
            return self.add_msg(a,b,'question',{'topic':topic,'text':string(r.get('text') or topic,'问题',3500)},channel,1)
        if op == 'conversation':
            d = self.one('SELECT * FROM dialogs WHERE id=?',r['channel'])
            require(d and self.actor in (d['a'],d['b']), '仅参与双方可回读讨论')
            d['items'] = self.rows('SELECT sender,kind,body,id FROM messages WHERE channel=? AND seq>0 ORDER BY seq DESC LIMIT 8', d['id'])[::-1]
            return d
        if op == 'reply':
            m = self.message(r['id'])
            require(self.actor == m['recipient'] and m['received'], '先在指定的收件会话接收消息')
            d = self.one('SELECT * FROM dialogs WHERE id=?',m['channel'])
            require(d and not d['closed'] and self.actor in (d['a'],d['b']), '无法向此消息追问')
            other = d['b'] if self.actor == d['a'] else d['a']
            seq = m['seq'] + 1
            text = string(r['text'],'研究回复',4000)
            kind = r.get('kind','answer')
            require(kind in ('answer','question','done'), '无效消息类型')
            last = self.one('SELECT * FROM messages WHERE channel=? ORDER BY seq DESC LIMIT 1',d['id'])
            require(last['id'] == m['id'], '这条消息已回复，请查看最近的对话记录或发件箱')
            require(not self.one('SELECT id FROM messages WHERE channel=? AND sender=? AND body=?',
                d['id'], self.actor, dump({'topic':d['topic'],'text':text})), '相同内容已发送，停止重复追问')
            if kind == 'done':
                self.db.execute('UPDATE dialogs SET closed=1 WHERE id=?',(d['id'],))
            return self.add_msg(self.actor,other,kind,{'topic':d['topic'],'text':text},d['id'],seq)
        raise ValueError('未知通信操作')
