#!/usr/bin/python3 -I
"""One JSON request via stdin. A caller may only act as a thread in its own T3 project."""
import os
import sys
from pathlib import Path
LIB = Path(__file__).resolve().parent
sys.path.insert(0,str(LIB))
import json
import core
import panel
import runs
import monitor_app
import live_data

def dispatch(p):
    r = p.req
    op = r['op']
    if op in ('init','info','status'):
        batch = runs.active(p) if p.actor and p.actor!='lead' else None
        result = dict(project=p.meta['name'],root=str(p.root),member=p.me,batch=batch,
                      done=runs.count(p,batch['id']) if batch else 0,
                      running=runs.current(p) if batch else None,lead=p.meta['link'])
        if op == 'info' and r.get('monitorRuntime') is True:
            # Derive both paths from the installed CLI, never the paper's checkout.
            result['runtime'] = dict(python=sys.executable, lib=str(LIB))
        return result
    if op=='join':
        core.require(r.get('explicit') is True,'仅在明确声明本会话是实验 Agent 后登记')
        return p.join()
    if op=='monitor':
        return p.monitor()
    if op=='prepare':
        return p.prepare()
    if op=='adopt':
        return p.join(created=True)
    if op=='list':
        return p.rows('SELECT id,thread,title,link,status,base,workspace,branch,updated FROM members ORDER BY rowid')
    if op in ('search','get','write'):
        return p.knowledge()
    if op in ('inbox','outbox','message','delivered','receive','discuss','conversation','reply'):
        return p.communications()
    if op=='batch':
        return runs.batch(p)
    if op=='launch':
        return runs.launch(p)
    if op=='watch':
        return runs.watch(p)
    if op=='report':
        return runs.report(p)
    if op in ('policy','end','investigate','help','resolve','invalidate'):
        return runs.transition(p)
    if op=='history':
        return runs.history(p)
    if op=='events':
        p.require_exp()
        return p.rows('SELECT * FROM events WHERE owner=? ORDER BY id DESC LIMIT 12',p.actor)
    if op=='board':
        data = live_data.read_board(p.file)
        if r.get('format')=='html':
            return {'html': monitor_app.standalone(data),'text':panel.render_text(data),'rows':len(data['experiments'])}
        return data
    raise ValueError('未知命令')

def run(req):
    os.umask(0o077)
    if req['op']=='demo':
        data=panel.demo()
        return {'html':monitor_app.standalone(data,True),'text':panel.render_text(data),'rows':len(data['experiments'])}
    p=core.Project(req)
    try:
        result=dispatch(p)
        p.db.commit()
        return result
    finally:
        p.db.close()

if __name__=='__main__':
    try:
        if sys.argv[1:] in (['--help'],['-h']) or sys.stdin.isatty():
            print('Research Flow · 在 T3 Code 项目窗口使用 $research-init / $research-join / $research-monitor。'
                  '内部接口从 stdin 读取 JSON。')
        else:
            print(core.dump(run(json.load(sys.stdin))))
    except Exception as exc:
        print(core.dump(dict(error=type(exc).__name__,detail=str(exc)[:900])))
        sys.exit(1)
