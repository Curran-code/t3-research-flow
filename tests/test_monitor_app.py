"""Exercise the monitor over actual stdio against a throwaway user home."""
import hashlib
import json
import os
from pathlib import Path
import select
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest


SOURCE = Path(__file__).resolve().parents[1]
PROJECT = 'fixture-current-project'
DATA_URI = 'research-flow://current/board.json'


class MonitorStdioTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path.home(),prefix='.rf-monitor-test-')
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.repo = self.home/'fixture'
        self.repo.mkdir(mode=0o700)
        self.env = {'HOME':str(self.home),'TMPDIR':str(self.home),'LANG':'C.UTF-8',
                    'PATH':os.defpath,'CUDA_VISIBLE_DEVICES':''}
        self.lib = self.home/'lib'
        self.lib.mkdir(mode=0o700)
        for src in SOURCE.glob('*.py'):
            shutil.copyfile(src,self.lib/src.name)
        self.html = '<!doctype html><title>监控测试</title>'
        (self.lib/'monitor.html').write_text(self.html)
        self.proc = subprocess.Popen(
            [sys.executable,'-IB',str(self.lib/'monitor_app.py'),'--project-id',PROJECT],
            env=self.env, cwd=self.home, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, encoding='utf-8')
        self.addCleanup(self.stop)
        self.serial = 0
        self.init = self.call('initialize', protocolVersion='2025-11-25',
                              capabilities={},clientInfo={'name':'fixture','version':'1'})
        self.write({'jsonrpc':'2.0','method':'notifications/initialized'})

    def stop(self):
        try:
            _, errors = self.proc.communicate(timeout=3)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.communicate()
            self.fail('stdio monitor did not exit on EOF')
        self.assertEqual(self.proc.returncode,0,errors)

    def write(self, message):
        self.proc.stdin.write(json.dumps(message,ensure_ascii=False)+'\n')
        self.proc.stdin.flush()

    def request(self, method, **params):
        self.serial += 1
        self.write(dict(jsonrpc='2.0',id=self.serial,method=method,params=params))
        self.assertTrue(select.select([self.proc.stdout],[],[],4)[0],f'Timed out: {method}')
        envelope = json.loads(self.proc.stdout.readline())
        self.assertEqual(envelope['id'],self.serial)
        self.assertEqual(envelope['jsonrpc'],'2.0')
        return envelope

    def call(self, method, **params):
        reply = self.request(method,**params)
        self.assertNotIn('error',reply)
        return reply['result']

    def frame(self):
        resource = self.call('resources/read',uri=DATA_URI)['contents'][0]
        self.assertEqual(resource['uri'],DATA_URI)
        self.assertEqual(resource['mimeType'],'application/json')
        return json.loads(resource['text'])

    def cli(self,op,thread='lead',project=PROJECT,**options):
        request = dict(op=op,thread=thread,project=project,root=str(self.repo),
                       link=f'[会话](t3-thread://v2/test/{thread})',**options)
        result = subprocess.run([sys.executable,'-IB',str(self.lib/'cli.py')],
                                input=json.dumps(request),env=self.env,cwd=self.home,
                                text=True,capture_output=True,timeout=12)
        self.assertEqual(result.returncode,0,result.stderr+result.stdout)
        return json.loads(result.stdout)

    def test_manifest_tool_and_ui_resource(self):
        self.assertIn('resources',self.init['capabilities'])
        self.assertIn('tools',self.init['capabilities'])
        show = self.call('tools/list')['tools'][0]
        self.assertEqual(show['name'],'show_experiment_monitor')
        self.assertTrue(show['annotations']['readOnlyHint'])
        self.assertFalse(show['inputSchema']['additionalProperties'])
        app = show['_meta']['ui']['resourceUri']
        self.assertTrue(app.startswith('ui://'))
        resources = {r['uri']:r for r in self.call('resources/list')['resources']}
        self.assertEqual(resources[app]['mimeType'],'text/html;profile=mcp-app')
        self.assertEqual(resources[DATA_URI]['mimeType'],'application/json')
        ui = self.call('resources/read',uri=app)['contents'][0]
        self.assertEqual((ui['uri'],ui['mimeType'],ui['text']),
                         (app,'text/html;profile=mcp-app',self.html))
        self.cli('init',name='A')
        result = self.call('tools/call',name=show['name'],arguments={})
        initial = result['_meta']['initial']
        self.assertTrue(initial['ok'])
        self.assertEqual(initial['board']['project'],'A')
        self.assertEqual(initial['board']['experiments'],[])
        self.assertEqual(result['_meta']['ui']['resourceUri'],app)

    def test_project_scope_missing_lock_then_recovery(self):
        self.assertFalse(self.frame()['ok'])
        self.assertFalse((self.home/'.local/state/research-flow').exists())
        self.cli('init',project='other',name='private name')
        self.assertFalse(self.frame()['ok'])
        self.cli('init',name='允许的项目')
        wrong = self.request('tools/call',name='show_experiment_monitor',
                             arguments={'projectId':'other'})
        self.assertEqual(wrong['error']['code'],-32602)
        for uri in ('file:///not-allowed',DATA_URI+'?project=other','research-flow://other/board.json'):
            self.assertIn('error',self.request('resources/read',uri=uri))
        self.assertNotIn('private name',json.dumps(self.frame()))
        key = hashlib.sha256(PROJECT.encode()).hexdigest()[:32]
        path = self.home/'.local/state/research-flow'/key/'project.sqlite3'
        db = sqlite3.connect(path)
        try:
            db.execute('BEGIN EXCLUSIVE')
            error = self.frame()
            self.assertFalse(error['ok'])
            self.assertNotIn(str(self.home),error['error'])
        finally:
            db.close()
        restored = self.frame()
        self.assertEqual(restored['board']['project'],'允许的项目')
        self.assertEqual(restored['board']['experiments'],[])

    def test_poll_live_cpu_then_review_and_final_report(self):
        def git(*args):
            subprocess.run(['git','-c','core.hooksPath=/dev/null','-c','user.name=Fixture',
                            '-c','user.email=fixture@localhost',*args],
                           cwd=self.repo,env=self.env,check=True,timeout=8,capture_output=True)
        git('init','-q','-b','main')
        (self.repo/'job.py').write_text(textwrap.dedent("""
            import os, time
            from pathlib import Path
            assert os.environ['CUDA_VISIBLE_DEVICES']==''
            out=Path(os.environ['RF_OUTPUT'])
            for n in (25,70):
                Path(os.environ['RF_METRICS']).write_text('{"acc":%d}' % n)
                Path(os.environ['RF_PROGRESS']).write_text('{"percent":%d}' % n)
                end=time.monotonic()+10
                while not (out/str(n)).exists():
                    assert time.monotonic() < end
                    time.sleep(.02)
        """))
        git('add','job.py')
        git('commit','-qm','mock')
        self.cli('init',name='CPU')
        self.assertEqual(self.frame()['board']['experiments'],[])
        self.cli('join','agent',title='试验',explicit=True)
        self.assertEqual(self.frame()['board']['experiments'][0]['status'],'ready')
        b = self.cli('batch','agent',title='单次运行',total=1)
        job = self.cli('launch','agent',gpu='cpu',argv=[sys.executable,'-B','job.py'])
        out = Path(job['folder'])/'output'
        self.assertTrue(out.is_relative_to(self.home))
        try:
            for expected in (25,70):
                end = time.monotonic()+4
                while True:
                    row = self.frame()['board']['experiments'][0]
                    if row['run_progress']==expected:
                        break
                    self.assertLess(time.monotonic(),end,row)
                    time.sleep(.03)
                self.assertEqual(row['status'],'running')
                self.assertEqual(row['metrics']['acc'],expected)
                self.assertEqual(row['progress'],expected)
                (out/str(expected)).touch()
        finally:
            for n in (25,70):
                (out/str(n)).touch()
            self.cli('watch','agent',run=job['run'],seconds=5)
        row = self.frame()['board']['experiments'][0]
        self.assertEqual((row['run_progress'],row['status']),(100,'review'))
        self.cli('report','agent',batch=b['id'],summary='核对完成',detail='测试数据')
        final = self.frame()['board']['experiments'][0]
        self.assertEqual((final['status'],final['done']),('completed',1))
