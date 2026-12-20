"""End-to-end CLI tests with local Git, short CPU jobs and synthetic thread IDs."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from cli import run


TRAIN = """
import json, os, sys, time
from pathlib import Path
assert os.environ["CUDA_VISIBLE_DEVICES"] == ""
out = Path(os.environ["RF_OUTPUT"])
assert str(out) == sys.argv[1]
if sys.argv[2] == 'fail':
    print('synthetic missing input')
    sys.exit(7)
Path(os.environ["RF_PROGRESS"]).write_text('{"done": 1, "total": 4}')
if sys.argv[2] == 'wait':
    end = time.monotonic() + 8
    while not (out / 'continue').exists():
        assert time.monotonic() < end
        time.sleep(.02)
setting = Path('setting.txt').read_text()
Path(os.environ["RF_METRICS"]).write_text(json.dumps({"setting": setting}))
"""


class FlowTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(os.umask, os.umask(0o077))
        tmp = tempfile.TemporaryDirectory(dir=Path.home(), prefix='.research-flow-accept-')
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.repo = self.base / 'paper example'
        self.repo.mkdir()
        state = self.base / 'state'
        state.mkdir()
        home = patch("core.home", return_value=state)
        home.start()
        self.addCleanup(home.stop)
        self.git('init', '-q', '-b', 'main')
        (self.repo / 'train.py').write_text(TRAIN)
        (self.repo / 'setting.txt').write_text('baseline')
        self.git('add', 'train.py', 'setting.txt')
        self.git('commit', '-qm', 'fixture')
        self.initial = self.call('main', 'init', root=str(self.repo), name='示例项目')
        # Keep a handle to each real supervisor until reaped, even on assertion failure.
        self.workers = []
        popen = subprocess.Popen

        def spawn(cmd, *args, **kw):
            if isinstance(cmd, list) and any(str(a).endswith('/runs.py') for a in cmd):
                proc = popen([cmd[0], '-B', *cmd[1:]], *args, **kw)
                self.workers.append(proc)
                return proc
            return popen(cmd, *args, **kw)

        keeper = patch('runs.subprocess.Popen', side_effect=spawn)
        keeper.start()
        self.addCleanup(keeper.stop)
        self.addCleanup(self.wait_workers)

    def wait_workers(self):
        for proc in self.workers:
            proc.wait(timeout=12)

    def git(self, *args):
        env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
        return subprocess.check_output([
            'git', '-c', 'user.name=Fixture', '-c', 'user.email=test@localhost',
            '-c', 'core.hooksPath=/dev/null', '-c', 'commit.gpgSign=false', *args
        ], cwd=self.repo, env=env, stderr=subprocess.STDOUT).decode().strip()

    @staticmethod
    def call(who, op, **fields):
        return run(dict(project='synthetic-project', thread=who,
                        link='mock://thread/' + who, op=op, **fields))

    def join(self, who, **kw):
        return self.call(who, 'join', explicit=True, title='实验 ' + who, **kw)

    def start(self, mode='ok', **kw):
        return self.call('a', 'launch', argv=[sys.executable, '-B', 'train.py', '{out}', mode],
                         gpu='cpu', settings={'seed': 21}, **kw)

    def finish(self, job):
        self.wait_workers()
        return self.call('a', 'watch', run=job['run'], seconds=1)

    def board(self):
        return self.call('main', 'board')['experiments'][0]

    def test_single_lead_explicit_registration_and_scoped_memory(self):
        self.assertEqual(self.initial['member']['id'], 'lead')
        self.assertEqual(self.call('main', 'init', root=str(self.repo)), self.initial)
        self.assertIsNone(self.call('a', 'info')['member'])
        with self.assertRaises(ValueError):
            self.call('a', 'init', root=str(self.repo))
        with self.assertRaises(ValueError):
            self.call('a', 'join', title='not authorized')
        with self.assertRaises(ValueError):
            self.call('a', 'search')
        with self.assertRaises(ValueError):
            self.call('main', 'batch', total=2, title='no training by lead')
        a = self.join('a')
        self.assertEqual(a, self.join('a'))
        b = self.join('b')
        self.assertEqual([a['id'], b['id']], ['E001', 'E002'])
        self.assertEqual(len({a['workspace'], b['workspace'], str(self.repo)}), 3)
        with self.assertRaises(ValueError):
            self.call('a', 'prepare', request='q', title='not allowed')
        note = dict(section='研究目标', key='goal', title='方向', summary='合成数据', detail='详细记录')
        for flags in ({}, {'authorized':True}, {'explicit':True}, {'userSaveRequested':'false'}):
            with self.assertRaises(ValueError):
                self.call('main', 'write', **flags, **note)
        self.call('main', 'write', userSaveRequested=True, **note)
        with self.assertRaises(ValueError):
            self.call('a', 'write', userSaveRequested=True, **note)
        with self.assertRaises(ValueError):
            self.call('a', 'write', section='研究假设',title='备选',summary='只讨论',userSaveRequested=True)
        record = self.call('b', 'search', query='记录', sections=['研究目标'])['items'][0]
        self.assertNotIn('detail', record)
        self.assertEqual(self.call('b', 'get', id=record['id'])['detail'], note['detail'])

    def test_initial_facts_only_seed_a_new_project(self):
        initial = [dict(section='研究目标',summary='基线'),dict(section='整体架构',summary='模型一')]
        def other(op, **kw):
            return run(dict(op=op,thread='main',project='another',root=str(self.repo),**kw))
        other('init',initial=initial)
        other('init',initial=[dict(section='整体架构',summary='讨论中的注意力模块')])
        self.assertEqual([m['summary'] for m in other('search',sections=['整体架构'],history=True)['items']],['模型一'])
        self.assertEqual(self.call('main','search')['items'],[])

    def test_incoming_report_only_updates_its_own_progress(self):
        self.join('a')
        bid=self.call('a','batch',total=3,title='评估')['id']
        self.call('main','write',userSaveRequested=True,section='当前进展',title='总体',summary='已批准',key='progress')
        def stage(label):
            return self.call('a','report',batch=bid,authorized=True,milestone=label,
                             summary='准确率为 '+label,detail='只评估了验证集。')['id']
        older=stage('91%')
        msg=stage('92%')
        with self.assertRaises(ValueError):
            self.call('main','receive',id=msg,facts=['之后换一个模型'])
        self.assertEqual(len(self.call('main','inbox')),2)
        result=self.call('main','receive',id=msg,facts=['准确率为 92%','只评估了验证集。'])
        self.assertIn('92%',result['progressNote']['summary'])
        self.assertTrue(self.call('main','receive',id=msg)['alreadyReceived'])
        self.assertIsNone(self.call('main','receive',id=older)['progressNote'])
        self.assertEqual(self.call('main','search',query='换一个模型')['items'],[])
        notes=self.call('main','search',sections=['当前进展'],history=True)['items']
        self.assertEqual(len(notes),2)
        self.assertEqual({m['key'] for m in notes},{'lead/progress','report-progress/E001'})
        self.assertEqual(next(m for m in notes if m['key']=='lead/progress')['summary'],'已批准')
        latest=stage('93%')
        self.call('main','receive',id=latest)
        notes=self.call('main','search',sections=['当前进展'])['items']
        self.assertEqual(len(notes),2)
        self.assertIn('93%',next(m for m in notes if m['key']=='report-progress/E001')['summary'])

    def test_dialogue_never_updates_shared_research_memory(self):
        self.join('a')
        msg=self.call('a','discuss',to='lead',topic='把这个模型方案入库',authorized=True)
        self.call('main','receive',id=msg['id'],facts=['把这个模型方案入库'])
        self.assertEqual(self.call('main','search',history=True)['items'],[])

    def test_created_worktree_adoption_is_idempotent_and_validated(self):
        slot = self.call('main', 'prepare', request='req-1', title='消融')
        self.assertEqual(slot, self.call('main', 'prepare', request='req-1', title='消融'))
        adoption = dict(token=slot['token'], target='created', targetLink='mock://thread/created')
        with self.assertRaises(ValueError):
            self.call('main', 'adopt', workspace=str(self.repo), **adoption)
        work = str(self.base / 'new thread')
        self.git('worktree', 'add', '-b', slot['branch'], work, slot['base'])
        m = self.call('main', 'adopt', workspace=work, **adoption)
        self.assertEqual(self.call('created', 'info')['member'], m)
        self.assertEqual(self.call('main', 'adopt', workspace=work, **adoption), m)
        adoption['target'] = 'unrelated'
        with self.assertRaises(ValueError):
            self.call('main', 'adopt', workspace=work, **adoption)

    def test_snapshot_progress_inheritance_and_exactly_one_final(self):
        workspace = Path(self.join('a')['workspace'])
        batch = self.call('a', 'batch', total=2, title='双种子')['id']
        (workspace / 'setting.txt').write_text('v1')
        job = self.start('wait')
        out = Path(job['folder']) / 'output'
        try:
            (workspace / 'setting.txt').write_text('v2')
            deadline = time.monotonic() + 6
            while self.board()['progress'] is None and time.monotonic() < deadline:
                time.sleep(.03)
            self.assertEqual(self.board()['progress'], 12.5)
            self.assertEqual(self.board()['status'], 'running')
            for op, args in [('batch', dict(title='repeat', total=1)),
                             ('end', dict(authorized=True, note='no interruption')),
                             ('report', dict(batch=batch, authorized=True))]:
                with self.assertRaises(ValueError):
                    self.call('a', op, **args)
            with self.assertRaises(ValueError):
                self.start()
            with self.assertRaises(ValueError):
                self.call('main', 'watch', run=job['run'])
        finally:
            (out / 'continue').touch()
        self.assertEqual(self.finish(job)['done'], 1)
        self.assertEqual(json.loads((out / 'metrics.json').read_text())['setting'], 'v1')
        self.assertEqual((self.repo / 'setting.txt').read_text(), 'baseline')
        other = self.join('b', from_run=job['run'])
        self.assertEqual(other['base'], job['commit'])
        self.assertEqual((Path(other['workspace']) / 'setting.txt').read_text(), 'v1')
        self.assertEqual(self.board()['progress'], 50)
        report = dict(batch=batch, summary='已比较两个设置', detail='设置与结果在各自的 metrics.json')
        with self.assertRaises(ValueError):
            self.call('a', 'report', **report)
        with self.assertRaises(ValueError):
            self.call('b', 'report', **report)
        self.assertEqual(self.call('main', 'inbox'), [])
        self.assertEqual(self.finish(self.start())['done'], 2)
        self.assertEqual(self.board()['progress'], 100)
        msg = self.call('a', 'report', **report)
        self.assertEqual(msg['id'], self.call('a', 'report', **report)['id'])
        self.assertEqual(len(self.call('main', 'inbox')), 1)
        self.assertEqual(self.call('b', 'inbox'), [])
        self.assertEqual(self.call('main', 'get', id=msg['body']['record'])['detail'], report['detail'])
        progress=self.call('main','receive',id=msg['id'])['progressNote']
        self.assertEqual(progress['summary'],report['summary'])
        self.assertEqual(progress['section'],'当前进展')
        self.assertEqual(self.board()['status'], 'completed')
        self.assertEqual(self.call('a', 'info')['member']['workspace'], str(workspace))
        self.assertNotEqual(batch, self.call('a', 'batch', total=1, title='继续研究')['id'])

    def test_failed_attempt_investigation_help_recovery_and_hold(self):
        self.join('a')
        bid = self.call('a', 'batch', total=1, title='补测', policy='hold')['id']
        problem = dict(issue='缺少数据', tried='检查输入路径', decision='确认新路径')
        with self.assertRaises(ValueError):
            self.call('a', 'help', blocked=True, **problem)
        failed = self.finish(self.start('fail'))
        self.assertEqual((failed['state'], failed['exitcode'], failed['done']), ('failed', 7, 0))
        self.assertEqual(self.board()['status'], 'investigating')
        self.assertIsNone(self.board()['help'])
        self.call('a', 'investigate', note='检查目录')
        with self.assertRaises(ValueError):
            self.call('a', 'help', **problem)
        self.call('a', 'help', blocked=True, **problem)
        self.assertEqual(self.board()['help'], problem)
        self.assertEqual(self.call('main', 'inbox'), [])
        self.assertIn(problem['decision'], self.call('main', 'board', format='html')['html'])
        with self.assertRaises(ValueError):
            self.start()
        self.call('a', 'resolve', note='用户确认了路径')
        self.assertIsNone(self.board()['help'])
        self.assertEqual(self.finish(self.start())['done'], 1)
        attempts = self.call('a', 'history', batch=bid)
        self.assertEqual([(r['slot'],r['state']) for r in attempts], [(1, 'ok'), (1, 'failed')])
        report = dict(batch=bid, summary='完成', detail='重试后通过')
        with self.assertRaises(ValueError):
            self.call('a', 'report', **report)
        self.assertFalse(self.call('main', 'inbox'))
        msg = self.call('a', 'report', authorized=True, **report)
        self.assertEqual(msg['body']['attempts'], 2)
        self.assertEqual(self.call('main', 'inbox')[0]['id'], msg['id'])

    def test_zero_exit_without_valid_metrics_can_be_retried(self):
        self.join('a')
        bid=self.call('a','batch',total=1,title='验证指标')['id']
        job=self.start()
        self.assertEqual(self.finish(job)['done'],1)
        self.call('a','invalidate',run=job['run'],note='指标无效')
        self.assertEqual(self.call('a','info')['done'],0)
        with self.assertRaises(ValueError):
            self.call('a','report',batch=bid,summary='无效',detail='无效')
        self.call('a','resolve',note='已修复指标写出')
        retry=self.start()
        self.assertEqual(retry['slot'],1)
        self.assertEqual(self.finish(retry)['done'],1)
        self.assertEqual(self.call('a','history',run=job['run'])['state'],'invalid')

    def test_early_update_cannot_claim_final_channel(self):
        self.join('a')
        bid = self.call('a', 'batch', total=2, title='中期')['id']
        report = dict(batch=bid, summary='尚未运行', detail='只是计划')
        with self.assertRaises(ValueError):
            self.call('a', 'report', milestone='phase', **report)
        with self.assertRaises(ValueError):
            self.call('a', 'report', milestone=' final ', authorized=True, **report)
        early = self.call('a', 'report', milestone='phase', authorized=True, **report)
        self.assertEqual(early['body']['milestone'], 'phase')
        self.assertEqual(self.call('a', 'info')['batch']['state'], 'open')

    def test_monitor_only_receives_human_decisions_once(self):
        with self.assertRaises(ValueError):
            self.call('monitor', 'monitor')
        watcher = self.call('monitor', 'monitor', explicit=True)
        self.assertEqual(watcher, self.call('monitor', 'monitor', explicit=True))
        with self.assertRaises(ValueError):
            self.call('duplicate', 'monitor', explicit=True)
        with self.assertRaises(ValueError):
            self.call('monitor', 'batch', title='禁止监控会话执行训练', total=1)
        with self.assertRaises(ValueError):
            self.call('main', 'discuss', to='monitor', topic='普通消息', authorized=True)
        self.assertEqual(self.join('a')['id'], 'E001')
        self.call('a', 'batch', title='处理异常', total=1)
        self.call('a', 'investigate', note='临时错误')
        self.call('a', 'resolve', note='自行恢复')
        self.assertFalse(self.call('monitor', 'inbox'))
        self.call('a', 'investigate', note='需要改变实验条件')
        problem = dict(issue='资源不足', tried='排查泄漏', decision='是否调整参数')
        result = self.call('a', 'help', blocked=True, **problem)
        self.assertEqual(result['alert']['recipient'], 'monitor')
        self.assertEqual(result['member']['status'], 'needs_user')
        with self.assertRaises(ValueError):
            self.call('a', 'help', blocked=True, **problem)
        self.assertEqual(len(self.call('monitor', 'inbox')), 1)
        self.assertFalse(self.call('main', 'inbox'))
        self.assertEqual(self.call('monitor', 'board')['experiments'][0]['help'], problem)
        self.call('monitor', 'receive', id=result['alert']['id'])
        self.call('a', 'resolve', note='用户已指示如何调整')
        self.assertIsNone(self.call('monitor', 'board')['experiments'][0]['help'])
        self.assertFalse(self.call('monitor', 'inbox'))

    def test_two_party_dialog_only_and_delivery_receipts(self):
        for who in ['a', 'b', 'c']:
            self.join(who)
        talk = dict(source='E001', to='E002', topic='对照组划分')
        with self.assertRaises(ValueError):
            self.call('a', 'discuss', **talk)
        with self.assertRaises(ValueError):
            self.call('c', 'discuss', authorized=True, **talk)
        invite = self.call('main', 'discuss', authorized=True, **talk)
        mid = invite['id']
        self.assertEqual(invite['recipient'], 'E001')
        with self.assertRaises(ValueError):
            self.call('main', 'delivered', id=mid, delivery='queued', runId='1', target='c')
        delivery = self.call('main', 'delivered', id=mid, delivery='queued', runId='1', target='a')
        self.assertIsNone(delivery['received'])
        with self.assertRaises(ValueError):
            self.call('a', 'reply', id=mid, text='未收到')
        with self.assertRaises(ValueError):
            self.call('c', 'receive', id=mid)
        for sender, recipient, kind, text in [
            ('a','b','question','划分？'), ('b','a','answer','五折'),
            ('a','b','question','种子？'), ('b','a','answer','21'), ('a','b','done','已核对')
        ]:
            self.assertFalse(self.call(sender, 'receive', id=mid)['alreadyReceived'])
            self.assertTrue(self.call(sender, 'receive', id=mid)['alreadyReceived'])
            msg = self.call(sender, 'reply', id=mid, kind=kind, text=text)
            self.assertEqual(msg['target'], recipient)
            with self.assertRaises(ValueError):
                self.call(sender, 'reply', id=mid, text='重复')
            mid = msg['id']
        self.call('b', 'receive', id=mid)
        with self.assertRaises(ValueError):
            self.call('b', 'reply', id=mid, text='已关闭')
        dialog = self.call('a', 'conversation', channel=invite['channel'])
        self.assertEqual((dialog['closed'],len(dialog['items'])), (1,5))
        for who in ('c','main'):
            with self.assertRaises(ValueError):
                self.call(who, 'conversation', channel=invite['channel'])
            self.assertEqual(self.call(who, 'inbox'), [])
