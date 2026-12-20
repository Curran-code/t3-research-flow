"""Independent fixtures, never open the account's projects or launch a real job."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

import core
import live_data
from runs import birth


class LiveDataTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=Path.home(), prefix='.rf-live-test-')
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / 'project ? #.sqlite3'
        self.db = sqlite3.connect(self.path, isolation_level=None, timeout=.1)
        self.addCleanup(self.db.close)
        self.db.executescript(core.SCHEMA)
        self.db.execute("INSERT INTO project VALUES ('test','示例','/private/root','lead','')")
        self.db.execute("""INSERT INTO members (id,thread,title,updated,status)
                           VALUES ('lead','main','主窗口',?,'ready')""", (core.now(),))

    def register(self):
        link = '[成员](t3-thread://v2/test-env/test-thread)'
        self.db.execute("""INSERT INTO members (id,thread,title,link,workspace,updated,status)
                           VALUES ('E001','one','对照一',?,'/private/worktree',?,'ready')""",
                        (link, core.now()))

    def launch(self):
        self.register()
        self.db.execute("""INSERT INTO batches (id,owner,title,total,policy,created)
                           VALUES (1,'E001','测试',2,'hold',?)""", (core.now(),))
        self.folder = self.root/'runs/E001/R0001-fixture'
        self.out = self.folder/'output'
        self.out.mkdir(parents=True)
        self.start = (datetime.now(timezone.utc)-timedelta(seconds=10)).replace(microsecond=0)
        self.db.execute("""INSERT INTO runs (id,owner,batch,slot,state,spec,folder,started,pid,birth,note)
                           VALUES (1,'E001',1,1,'running',?,?,?,?,?,'DO_NOT_SHOW_LOGS')""",
                        (json.dumps({'gpu':'3','argv':['--secret','DO_NOT_SHOW_ARGV']}),
                         str(self.folder), self.start.isoformat(), os.getpid(), birth(os.getpid())))
        self.db.execute("UPDATE members SET status='running' WHERE id='E001'")

    def read(self):
        return live_data.read_board(self.path)['experiments'][0]

    def test_missing_busy_empty_and_new_member(self):
        missing = self.root/'absent.db'
        with self.assertRaises(live_data.BoardUnavailable):
            live_data.read_board(missing)
        self.assertFalse(missing.exists())
        self.assertEqual(live_data.read_board(self.path)['experiments'], [])
        self.db.execute('BEGIN EXCLUSIVE')
        t0 = time.monotonic()
        with self.assertRaisesRegex(live_data.BoardUnavailable, '繁忙'):
            live_data.read_board(self.path)
        self.assertLess(time.monotonic()-t0, 1.0)
        self.db.rollback()
        self.register()
        item = self.read()
        self.assertEqual(item['status'],'ready')
        self.assertEqual(item['link'],'[成员](t3-thread://v2/test-env/test-thread)')
        self.assertIsNone(item['elapsed_seconds'])
        self.assertEqual(item['metrics'],{})
        self.assertIsNone(item['progress'])

    def test_live_files_review_and_completion_are_different(self):
        self.launch()
        before = self.path.read_bytes()
        self.assertIsNone(self.read()['run_progress'])
        (self.out/'progress.json').write_text('{"percent":24}')
        (self.out/'metrics.json').write_text('{"val/loss":0.12,"精度":89.1}')
        item = self.read()
        self.assertEqual((item['gpu'], item['run'], item['run_state']),('3','R0001','running'))
        self.assertEqual((item['progress'],item['run_progress']),(12,24))
        self.assertGreaterEqual(item['elapsed_seconds'],10)
        self.assertEqual(item['metrics'],{'val/loss':.12,'精度':89.1})
        (self.out/'progress.json').write_text('{"done":4,"total":5}')
        self.assertEqual(self.read()['progress'],40)
        self.assertEqual(self.path.read_bytes(),before)
        end = self.start + timedelta(seconds=5)
        self.db.execute("UPDATE runs SET state='ok', ended=?",(end.isoformat(),))
        self.db.execute("UPDATE members SET status='review' WHERE id='E001'")
        item = self.read()
        self.assertEqual((item['status'],item['done'],item['progress']),('review',1,50))
        self.assertEqual((item['run_progress'],item['elapsed_seconds']),(100,5))
        self.assertEqual((item['run_started'],item['run_ended']),(self.start.isoformat(),end.isoformat()))
        self.db.execute("INSERT INTO runs(id,owner,batch,slot,state) VALUES (2,'E001',1,2,'ok')")
        self.assertEqual((self.read()['progress'],self.read()['status']),(100,'review'))
        self.db.execute("UPDATE batches SET state='closed', summary='已归档'")
        self.db.execute("UPDATE members SET status='completed' WHERE id='E001'")
        self.assertEqual(self.read()['status'],'completed')
        self.db.execute("INSERT INTO batches(id,owner,title,total) VALUES (2,'E001','后续实验',4)")
        self.db.execute("UPDATE members SET status='ready' WHERE id='E001'")
        item = self.read()
        self.assertEqual((item['summary'], item['done'],item['total'],item['run']),('后续实验',0,4,''))

    def test_no_exposed_log_command_credentials_or_private_paths(self):
        self.launch()
        problem = json.dumps(dict(issue='缺少 /private/filename', tried='api_key=hidden-key',
                                  decision='哪份数据?',other='DO_NOT_SHOW_EXTRA'))
        self.db.execute("UPDATE members SET help=? WHERE id='E001'",(problem,))
        self.assertIsNone(self.read()['help'])
        self.db.execute("UPDATE members SET status='needs_user' WHERE id='E001'")
        (self.out/'metrics.json').write_text(json.dumps({
            'token':12345,'api_key':1234,'../folder':1,'text':'DO_NOT_SHOW_TEXT',
            'loss':.02,'accuracy':95,'likelihood':float('inf'),'bool':True,'num':float('nan'),
            'count':12,'e':5,'f':3,'g':2,'h':2,'i':2
        }))
        item = self.read()
        self.assertEqual(item['help']['decision'],'哪份数据?')
        self.assertEqual(item['metrics'],dict(loss=.02,accuracy=95,count=12,e=5,f=3,g=2))
        self.assertNotRegex(json.dumps(item,allow_nan=False),r'/private|DO_NOT_SHOW|hidden-key|'+self.root.name)
        self.db.execute("UPDATE members SET status='running' WHERE id='E001'")
        self.db.execute("UPDATE runs SET birth='reused'")
        self.assertEqual(self.read()['status'],'investigating')
        self.assertIsNone(self.read()['help'])

    def test_broken_files_and_unsafe_paths_never_block_or_escape(self):
        self.launch()
        metrics = self.out/'metrics.json'
        progress = self.out/'progress.json'
        progress.write_bytes(b'{"percent": false}')
        metrics.write_bytes(b'{"test":25}'+b' '*65536)
        self.assertEqual(self.read()['metrics'],{})
        self.assertIsNone(self.read()['run_progress'])
        metrics.write_bytes(b'\xff\x00')
        progress.write_bytes(b'{"percent":')
        self.assertEqual(self.read()['metrics'],{})
        self.assertIsNone(self.read()['progress'])
        metrics.unlink()
        os.mkfifo(metrics)
        self.assertEqual(self.read()['metrics'],{})
        metrics.unlink()
        outside = self.root/'private'
        outside.mkdir()
        (outside/'metrics.json').write_text('{"abc":42}')
        metrics.symlink_to(outside/'metrics.json')
        self.assertEqual(self.read()['metrics'],{})
        metrics.unlink()
        progress.unlink()
        self.out.rmdir()
        self.out.symlink_to(outside,target_is_directory=True)
        self.assertEqual(self.read()['metrics'],{})
        self.out.unlink()
        self.out.mkdir()
        (self.out/'metrics.json').write_text('{"new":1}')
        self.assertEqual(self.read()['metrics'],{'new':1})
        self.db.execute("UPDATE runs SET folder=?", (str(self.root/'runs/E001/..'),))
        self.assertEqual(self.read()['metrics'],{})

    def test_writer_can_commit_during_file_sampling(self):
        self.launch()
        sample = live_data._outputs
        def write_while_sampling(*args):
            self.db.execute("UPDATE members SET status='investigating' WHERE id='E001'")
            return sample(*args)
        with patch('live_data._outputs',side_effect=write_while_sampling):
            self.assertEqual(self.read()['status'],'running')
        self.assertEqual(self.read()['status'],'investigating')
