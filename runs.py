"""Run records and local supervisor. Training always runs from a pinned code directory."""
import sys
from pathlib import Path
if __name__ == '__main__':
    sys.path.insert(0,str(Path(__file__).resolve().parent))
import json
import sqlite3
import os
import re
import shutil
import subprocess
import time

import isolation
import memory
from core import require, now, dump, string, private, open_db

def active(p, owner=None):
    return p.one("SELECT * FROM batches WHERE owner=? AND state='open'",owner or p.actor)

def current(p, owner=None):
    return p.one("SELECT * FROM runs WHERE owner=? AND state IN ('running','preparing')",owner or p.actor)

def count(p, batch):
    return p.one("SELECT count(*) n FROM runs WHERE batch=? AND state='ok'", batch)['n']

def batch(p):
    p.require_exp()
    r = p.req
    require(not active(p), '已有一组实验待完成，请先处理当前组')
    total = int(r['total'])
    require(1 <= total <= 100000, 'total 必须为正数')
    policy = r.get('policy','auto')
    require(policy in ('auto','hold'),'仅支持 auto 或 hold')
    p.db.execute('INSERT INTO batches(owner,title,total,policy,created) VALUES(?,?,?,?,?)',
                 (p.actor,string(r['title'],'批次标题',180),total,policy,now()))
    p.status('ready')
    return active(p)

def birth(pid):
    try:
        stat = Path('/proc') / str(int(pid)) / 'stat'
        if stat.stat().st_uid != os.getuid():
            return None
        fields = stat.read_text().rsplit(')',1)[1].split()
        if fields[0] not in ('Z','X'):
            return fields[19]
    except (ValueError, OSError,IndexError, TypeError):
        pass
    return None

def write_json(path, obj):
    tmp = path.with_suffix('.tmp')
    with tmp.open('x') as f:
        f.write(dump(obj))
    tmp.replace(path)

def spec(req):
    gpu = str(req.get('gpu',''))
    require(re.fullmatch(r'cpu|[0-9]+(?:,[0-9]+)*',gpu), '请明确指定 GPU 编号（或 cpu），不会自动选卡')
    argv = req['argv']
    require(isinstance(argv,list) and argv and all(isinstance(a,str) and '\x00' not in a for a in argv),
            'argv 必须是程序和参数构成的列表')
    require(not any(re.search(r'(?i)^--?(api[_-]?key|password|token|secret)(=|$)',x) for x in argv),
            '不要把密钥放入可归档的命令行')
    params = req.get('settings',{})
    require(isinstance(params,dict), 'settings 须为实验配置对象')
    extras = req.get('extras',[])
    require(isinstance(extras,list), 'extras 须为工作树内的相对路径列表')
    return dict(argv=argv, gpu=gpu, settings=params, extras=extras)

def launch(p):
    p.require_exp()
    b = active(p)
    require(b and not current(p), '需要一个已开启且当前没有运行进程的批次')
    require(p.me['status'] != 'needs_user','请先记录用户决策并解除求助')
    slot = count(p,b['id'])+1
    require(slot <= b['total'],'当前组的运行已完成，请先分析结果')
    cfg = spec(p.req)
    workspace = Path(p.me['workspace'])
    isolation.verify_workspace(p.root, workspace, p.me['branch'])
    folder = private(p.folder/'runs'/p.actor)
    for arg in cfg['argv']:
        require(str(p.root)+'/' not in arg and str(workspace)+'/' not in arg,
                '请用相对代码路径和 {out} 目录，避免从共享工作区执行脚本。数据集请用独立路径。')
    rid = p.db.execute("INSERT INTO runs(owner,batch,slot,state,spec,started) VALUES(?,?,?,'preparing',?,?)",
                       (p.actor,b['id'],slot,dump(cfg),now())).lastrowid
    # A failed snapshot may leave a run folder. Never reuse it, even after SQL rollback.
    import tempfile
    target = Path(tempfile.mkdtemp(prefix=f'R{rid:04d}-',dir=folder))
    snap = isolation.snapshot(workspace,target/'code',cfg['extras'])
    out = private(target/'output')
    argv = [x.replace('{out}',str(out)).replace('{code}',str(target/'code')) for x in cfg['argv']]
    meta = dict(**cfg, command=argv, run=rid, batch=b['id'], slot=slot, owner=p.actor,
                snapshot=snap, started=now(), output=str(out), executable=shutil.which(argv[0]),
                environment={k:os.environ[k] for k in ('CONDA_DEFAULT_ENV','VIRTUAL_ENV','LANG') if k in os.environ})
    write_json(target/'run.json',meta)
    p.db.execute('UPDATE runs SET folder=?,code=? WHERE id=?',(str(target),snap['commit'],rid))
    p.status('running')
    with (target/'supervisor.log').open('x') as errors:
        proc = subprocess.Popen([sys.executable,'-I',str(Path(__file__).resolve()),str(p.file),str(rid),str(target)],
            stdin=subprocess.DEVNULL, stdout=errors, stderr=subprocess.STDOUT, start_new_session=True,
            cwd=target, close_fds=True)
    started = birth(proc.pid)
    require(started,'本地训练监督进程未能启动')
    p.db.execute("UPDATE runs SET state='running',pid=?,birth=? WHERE id=?",(proc.pid,started,rid))
    p.db.commit()
    return dict(run=rid, folder=str(target), commit=snap['commit'], batch=b['id'], slot=slot,
                total=b['total'], policy=b['policy'], gpu=cfg['gpu'], state='running')

def finish(db,rid,rc,note):
    db.execute('BEGIN IMMEDIATE')
    row = db.execute("SELECT * FROM runs WHERE id=? AND state='running'",(rid,)).fetchone()
    if not row:
        db.rollback()
        return
    status = 'review' if rc == 0 else 'investigating'
    stamp = now()
    db.execute('UPDATE runs SET state=?,ended=?,exitcode=?,note=? WHERE id=?',
               ('ok' if rc == 0 else 'failed',stamp,rc,note,rid))
    db.execute("UPDATE members SET status=?,updated=? WHERE id=? AND status='running'",
               (status,stamp,row['owner']))
    db.commit()

def worker(dbfile, rid, folder):
    os.umask(0o077)
    db = open_db(dbfile)
    db.execute('PRAGMA busy_timeout=300000')
    try:
        # Parent holds a transaction until both the snapshot and process identity are registered.
        db.execute('BEGIN IMMEDIATE')
        row = db.execute('SELECT * FROM runs WHERE id=?',(rid,)).fetchone()
        db.commit()
        if not row or row['pid'] != os.getpid() or row['folder'] != str(folder):
            return
        meta = json.loads((folder/'run.json').read_text())
        env = dict(os.environ)
        for name in ('PYTHONPATH','PYTHONHOME','GIT_WORK_TREE','GIT_DIR','GIT_INDEX_FILE'):
            env.pop(name,None)
        env.update(CUDA_VISIBLE_DEVICES='' if meta['gpu']=='cpu' else meta['gpu'],
                   RF_RUN_ID=str(rid),RF_OUTPUT=meta['output'],RF_PROGRESS=str(folder/'output/progress.json'),
                   RF_METRICS=str(folder/'output/metrics.json'),PYTHONUNBUFFERED='1')
        with (folder/'train.log').open('xb') as log:
            train = subprocess.Popen(meta['command'], cwd=folder/'code', env=env, stdin=subprocess.DEVNULL,
                                     stdout=log, stderr=subprocess.STDOUT)
            try:
                write_json(folder/'process.json',{'pid':train.pid,'birth':birth(train.pid)})
            except (OSError, ValueError) as exc:
                print('Process metadata warning:',exc, file=sys.stderr)
            finally:
                rc = train.wait()
        note = '' if rc==0 else f'训练退出码 {rc}，请排查日志'
    except Exception as exc:
        rc, note = -1, f'{type(exc).__name__}: {str(exc)[:350]}'
    try:
        write_json(folder/'result.json',dict(run=rid,pid=os.getpid(),birth=birth(os.getpid()),exitcode=rc,note=note))
    except OSError as exc:
        print('Result metadata warning:',exc,file=sys.stderr)
    for retry in range(3):
        try:
            finish(db,rid,rc,note)
            break
        except sqlite3.OperationalError as exc:
            db.rollback()
            if 'locked' not in str(exc) or retry==2:
                raise
            time.sleep(retry+1)
    db.close()

def small_json(file):
    if file.is_symlink() or not file.is_file():
        return {}
    try:
        with file.open('rb') as f:
            data = f.read(65537)
        x = json.loads(data) if len(data) <= 65536 else {}
        return x if isinstance(x,dict) else {}
    except (ValueError, OSError):
        return {}

def progress(row):
    if row['state']=='ok':
        return 100
    obj = small_json(Path(row['folder'])/'output/progress.json')
    percent = obj.get('percent')
    if isinstance(percent,(int,float)) and 0<=percent<=100:
        return percent
    done, total = obj.get('done'), obj.get('total')
    if isinstance(done,(int,float)) and isinstance(total,(int,float)) and 0 <= done <= total and total>0:
        return round(100*done/total,1)
    return None

def get_run(p):
    rid = int(p.req['run'])
    row = p.one('SELECT * FROM runs WHERE id=?',rid)
    require(row,'找不到此 Run')
    return row

def watch(p):
    row = get_run(p)
    require(row['owner']==p.actor,'只能监控本会话的训练')
    rid = row['id']
    stop = time.monotonic() + max(0,min(3600,float(p.req.get('seconds',0))))
    p.db.commit()
    while row['state']=='running':
        if not row['birth'] or row['birth'] != birth(row['pid']):
            result = small_json(Path(row['folder'])/'result.json')
            if (result.get('run'), result.get('pid'), result.get('birth')) == (rid,row['pid'],row['birth']) and type(result.get('exitcode')) is int:
                finish(p.db,rid,result['exitcode'],result.get('note',''))
                row=get_run(p)
                break
            child = small_json(Path(row['folder'])/'process.json')
            if child.get('birth') and child['birth']==birth(child.get('pid')):
                return {'run':rid, 'state':'detached','note':'训练进程仍在，监督进程已离开。先核实，勿重复启动。'}
            finish(p.db,rid,-1,'监督进程不在，须核实已有产物和训练进程，不能推断成功')
            row = get_run(p)
            break
        if time.monotonic() >= stop:
            break
        time.sleep(min(2, max(0,stop-time.monotonic())))
        row = get_run(p)
    b = p.one('SELECT * FROM batches WHERE id=?',row['batch'])
    return dict(run=rid,folder=row['folder'],batch=b['id'],state=row['state'],note=row['note'],
                exitcode=row['exitcode'],progress=progress(row),policy=b['policy'],done=count(p,b['id']),
                total=b['total'],batch_state=b['state'])

def report(p):
    p.require_exp()
    r=p.req
    bid = int(r['batch'])
    b = p.one('SELECT * FROM batches WHERE id=? AND owner=?',bid,p.actor)
    require(b,'找不到此实验组')
    done=count(p,bid)
    early = string(r['milestone'],'阶段标识',60) if r.get('milestone') else None
    name = 'batch-'+str(bid)+'-'+(early or 'final')
    require(early!='final','请换用不与终稿冲突的阶段标识')
    old=p.one('SELECT id FROM messages WHERE channel=? AND seq=0',name)
    if old:
        return p.message(old['id'])
    require(b['state']=='open','此组已结束')
    if early or b['policy']=='hold':
        require(r.get('authorized') is True,'需要用户指定现在汇报')
    if not early:
        require(not current(p) and done==b['total'],'整组尚未完成，不发送终稿')
        require(p.me['status'] not in ('investigating','needs_user'),'尚有待处理的问题')
    summary=string(r['summary'],'结果摘要',900)
    detail=string(r['detail'],'完整设置、证据与结论',30000)
    runs=p.rows('SELECT id,slot,code,state,folder FROM runs WHERE batch=? ORDER BY id',bid)
    record=memory.write(p.db,'实验记录',f"{p.actor} · {b['title']}"+(' · 阶段' if early else ''),
       summary,detail,source=p.actor,evidence=f"batch={bid}，history 查询全部运行、参数、快照和产物",key=name)
    if not early:
        p.db.execute("UPDATE batches SET state='closed',summary=? WHERE id=?",(summary,bid))
        p.status('completed')
    body={'record':record['id'],'summary':summary,'experiment':p.actor,'batch':bid,'done':done,
          'total':b['total'],'attempts':len(runs),'milestone':early}
    return p.add_msg(p.actor,'lead','report',body,name,0)

def transition(p):
    p.require_exp()
    r = p.req
    op = r['op']
    b = active(p)
    if op=='invalidate':
        row = get_run(p)
        require(b and row['owner']==p.actor and row['batch']==b['id'] and not current(p)
                and row['state']=='ok' and row['slot']==count(p,b['id']),
                '仅可复核本组最近的一次成功记录，已关闭或正在运行的组不可改动')
        note=string(r['note'],'无效原因及证据')
        p.db.execute("UPDATE runs SET state='invalid',note=? WHERE id=?",(note,row['id']))
        p.status('investigating',note)
        return get_run(p)
    if op=='policy':
        require(b and r['policy'] in ('auto','hold'),'没有活动批次或策略无效')
        p.db.execute('UPDATE batches SET policy=? WHERE id=?',(r['policy'],b['id']))
        return active(p)
    if op=='end':
        require(r.get('authorized') is True and b and not current(p),'需用户授权结束尚未汇报的一组，运行时不得关闭')
        p.db.execute("UPDATE batches SET state='stopped',summary=? WHERE id=?",(string(r['note'],'原因'),b['id']))
        p.status('paused',r['note'])
    elif op=='help':
        require(p.me['status']=='investigating','必须先排查。训练异常不会自动升级')
        obj={k:string(r[k],k,900) for k in ('issue','tried','decision')}
        require(r.get('blocked') is True,'仅在无法自主解决时求助')
        p.status('needs_user',dump(obj),obj)
        if p.one("SELECT id FROM members WHERE id='monitor'"):
            alert = p.add_msg(p.actor,'monitor','alert',{'experiment':p.actor},'alert-'+str(time.time_ns()),0)
            return {'alert':alert, 'member':p.member(p.actor)}
    elif op=='investigate':
        require(p.me['status']!='needs_user','须先处理现有求助')
        p.status('investigating',string(r['note'],'排查记录'))
    elif op=='resolve':
        require(p.me['status'] in ('needs_user','investigating'),'没有待处理事件')
        p.status('running' if current(p) else ('review' if b and count(p,b['id']) else 'ready'),
                 string(r['note'],'解决记录'))
    return p.member(p.actor)

def board(p):
    items=[]
    for m in p.rows("SELECT * FROM members WHERE workspace IS NOT NULL ORDER BY rowid"):
        b=p.one('SELECT * FROM batches WHERE owner=? ORDER BY id DESC LIMIT 1',m['id'])
        row=p.one('SELECT * FROM runs WHERE batch=? ORDER BY id DESC LIMIT 1',b['id']) if b else None
        done = count(p,b['id']) if b else 0
        total = b['total'] if b else 0
        pct = progress(row) if row else None
        extra = (pct or 0)/100 if row and row['state']=='running' else 0
        overall = round((done + extra)*100/total,1) if total and (done or pct is not None) else None
        state = m['status']
        if state=='running' and row and birth(row['pid'])!=row['birth']:
            state='investigating'
        items.append(dict(id=m['id'],title=m['title'],link=m['link'],status=state,
            updated=m['updated'],done=done,total=total,progress=overall,
            gpu=json.loads(row['spec'])['gpu'] if row else '',
            run=f"R{row['id']:04d}" if row else '',
            summary=(b['summary'] or b['title']) if b else '',
            help=json.loads(m['help']) if m['help'] and state=='needs_user' else None))
    return dict(project=p.meta['name'],updated=now(),experiments=items)

def history(p):
    r=p.req
    if 'run' in r:
        row=get_run(p)
        row['spec']=json.loads(row['spec'])
        row['progress']=progress(row)
        return row
    clauses,params=[],[]
    for key in ('owner','batch'):
        if key in r:
            clauses.append(key+'=?')
            params.append(r[key])
    where=' WHERE '+' AND '.join(clauses) if clauses else ''
    return p.rows('SELECT id,owner,batch,slot,state,started,ended,code,exitcode,folder FROM runs'+where+
                  ' ORDER BY id DESC LIMIT ? OFFSET ?',*params,min(100,max(1,int(r.get('limit',15)))),max(0,int(r.get('offset',0))))

if __name__=='__main__':
    worker(Path(sys.argv[1]),int(sys.argv[2]),Path(sys.argv[3]))
