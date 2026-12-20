'use strict';
// Real local CLI, Git and SQLite. All T3 endpoints and identities below are synthetic.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {spawnSync, execFileSync} = require('node:child_process');
const src = path.resolve(__dirname, '..');
const library = Function('tools', fs.readFileSync(path.join(src, 'bridge.js'), 'utf8'));

function fixture(t, homeName='') {
  const temp = fs.mkdtempSync(path.join(os.homedir(), '.rf-bridge-'));
  t.after(() => fs.rmSync(temp, {recursive:true,force:true}));
  const home = path.join(temp,homeName);
  const env = {HOME:home, TMPDIR:home, PATH:'/usr/bin:/bin', LANG:'C.UTF-8'};
  const repo = path.join(home, '论文 project');
  const bin = path.join(home, '.local/bin');
  const lib = path.join(home, '.local/lib/research-flow');
  for (const d of [repo,bin]) fs.mkdirSync(d, {recursive:true,mode:0o700});
  const python = path.join(bin,'python3');
  const pythonExe = execFileSync('python3',['-I','-c','import sys; print(sys.executable)'],{encoding:'utf8'}).trim();
  fs.symlinkSync(pythonExe,python);
  execFileSync(python,['-IB',path.join(src,'install.py')],{cwd:repo,env,encoding:'utf8'});
  function git(cwd,...args) {
    return execFileSync('git', ['-c','user.name=Fixture','-c','user.email=fixture@localhost',
      '-c','core.hooksPath=/dev/null',...args], {cwd,env,encoding:'utf8'}).trim();
  }
  git(repo,'init','-q','-b','main');
  fs.writeFileSync(path.join(repo,'settings.txt'),'base');
  git(repo,'add','settings.txt');
  git(repo,'commit','-qm','fixture');
  const head=git(repo,'rev-parse','HEAD');
  const project = {id:'paper',workspaceRoot:repo,title:'示例项目',scripts:[]};
  const windows = new Map(), delivered = new Map(), launches = new Map();
  const sends = [], starts = [], renders = [], fault = {};
  function register(id,props={}) {
    windows.set(id,{threadId:id,projectId:'paper',title:id,link:'mock://paper/'+id,
      activeRunId:'turn-'+id,worktreePath:null,...props});
  }
  for (const id of ['hub','a','b','c','monitor']) register(id);
  const ok = structuredContent => ({structuredContent});
  const fail = text => ({isError:true,content:[{type:'text',text}]});
  function client(id, extra={}) {
    let pending;
    return library({
      ...extra,
      async mcp__t3_code__t3_thread_list() {
        return ok({currentThreadId:id,projectId:project.id});
      },
      async mcp__t3_code__t3_project_read({projectId}) {
        assert.equal(projectId,project.id);
        return ok({...project});
      },
      async mcp__t3_code__t3_thread_read({threadId}) {
        if(fault.lostRead && threadId.startsWith('new-')) return fail('read failed');
        return windows.has(threadId) ? ok({thread:{...windows.get(threadId)},items:fault.items||[]}) : fail('unknown');
      },
      async mcp__t3_code__t3_thread_launch(args) {
        starts.push(args);
        assert.equal(args.projectId, project.id);
        assert.equal(args.message, undefined);
        const {clientRequestId:key,workspaceStrategy:s}=args;
        assert.equal(s.type,'worktree');
        if (!launches.has(key)) {
          const threadId = 'new-'+launches.size;
          const worktreePath = fault.badTree ? repo : path.join(home, threadId);
          if (!fault.badTree) git(repo,'worktree','add','-q','-b',s.branch,worktreePath,s.baseRef);
          register(threadId,{worktreePath,title:args.title});
          launches.set(key,{threadId,link:windows.get(threadId).link,projectId:project.id});
        }
        if (fault.lostLaunch) return fail('launch response lost');
        return ok(launches.get(key));
      },
      async mcp__t3_code__t3_thread_send(args) {
        sends.push({sender:id,...args});
        assert.equal(args.mode,'queue');
        assert.ok(args.clientRequestId);
        if (fault.offline) return fail('T3 offline');
        const {clientRequestId:key,threadId}=args;
        if (!delivered.has(key)) delivered.set(key,{threadId,runId:'run-'+delivered.size,
          delivery:windows.get(threadId).status==='running'?'queued':'started'});
        if (fault.lostSend) return fail('delivery response lost');
        return ok(delivered.get(key));
      },
      async mcp__t3_code__html_preview({html}) {
        renders.push(html);
        return ok({contentHeight:500});
      },
      async mcp__t3_code__html_render(args) {
        assert.equal(args.html,renders.at(-1));
        assert.equal(args.height,500);
        return fault.render ? fail('render not available') : ok({htmlRender:{height:500}});
      },
      async exec_command({cmd}) {
        assert.ok(cmd.startsWith('"$HOME/.local/bin/research-flow"'));
        const r=spawnSync('/bin/bash',['-c',cmd],{cwd:repo,env,encoding:'utf8',timeout:12000});
        if (r.error) throw r.error;
        assert.equal(r.stderr,'');
        if (fault.split) {
          pending={exit_code:r.status,output:r.stdout.slice(7)};
          return {session_id:27,output:r.stdout.slice(0,7)};
        }
        return {exit_code:r.status,output:r.stdout};
      },
      async write_stdin({session_id,chars}) {
        assert.equal(session_id,27);
        assert.equal(chars,'');
        return pending;
      }
    });
  }
  const hub=client('hub'), a=client('a'), b=client('b'), monitor=client('monitor');
  async function pair() {
    await hub.call('init');
    await a.call('join',{explicit:true,title:'baseline'});
    await b.call('join',{explicit:true,title:'ablation'});
  }
  return {home,env,lib,python,repo,project,head,git,windows,delivered,launches,sends,starts,renders,
    fault,client,hub,a,b,monitor,pair};
}

test('manual registration requires a declaration and always uses T3 identity and root',async t=>{
  const {hub,a,b,repo,home,git,fault,sends,starts}=fixture(t);
  fault.split=true;
  const init=await hub.call('init',{root:'/not/the/project',project:'other',thread:'a'});
  assert.equal(init.root,repo);
  assert.equal(init.member.thread,'hub');
  assert.equal((await a.call('info')).member,null);
  await assert.rejects(a.call('join',{title:'baseline'}));
  await assert.rejects(a.call('search'));
  await assert.rejects(a.call('init'));
  const entry={explicit:true,title:'实验 1',thread:'b',project:'other'};
  const member=await a.call('join',entry);
  assert.deepEqual(await a.call('join',entry),member);
  assert.equal(member.thread,'a');
  assert.equal(member.id,'E001');
  assert.equal(git(member.workspace,'branch','--show-current'),member.branch);
  const other=await b.call('join',{explicit:true,title:'实验 1'});
  assert.equal(new Set([repo,member.workspace,other.workspace]).size,3);
  assert.equal(starts.length+sends.length,0);
  const detail="研究资料\nRESEARCH_FLOW_JSON\n$(touch \"$HOME/unsafe\")\n'quoted'";
  const note={section:'研究目标',title:'范围',summary:'论文目标',detail};
  fault.items=[{type:'user_message',createdBy:'user',visibility:'local',runId:'turn-hub',text:'把论文目标写入研究记忆'}];
  await hub.call('write',{...note,saveRequest:'把论文目标写入研究记忆'});
  await assert.rejects(a.call('write',note));
  const index=await a.call('search',{sections:['研究目标']});
  assert.equal(index.items.length,1);
  assert.equal(index.items[0].detail,undefined);
  assert.equal((await a.call('get',{id:index.items[0].id})).detail,detail);
  assert.equal(fs.existsSync(path.join(home,'unsafe')),false);
});

test('only an explicit user save in the active lead turn can turn a discussion into a note',async t=>{
  const {hub,pair,fault,windows}=fixture(t);
  await pair();
  const note={section:'整体架构',key:'architecture',title:'注意力',summary:'仅存方案 A'};
  const quote='把方案 A 写入研究记忆';
  const direct={type:'user_message',createdBy:'user',visibility:'local',runId:'turn-hub',position:1,text:quote};
  const save=(saveRequest=quote)=>hub.call('write',{...note,saveRequest,userSaveRequested:true});
  for(const text of ['那就改成方案 A','给模型加个新模块','把权重保存到文件','查询研究记忆']) {
    fault.items=[{...direct,text}];
    await assert.rejects(save(text));
  }
  for(const change of [{senderThreadId:'a'},{createdBy:'agent'},{runId:'last'},{visibility:'inherited'},
     {text:'不要'+quote},{text:'方案可行'},{text:'请勿'+quote}]) {
    fault.items=[{...direct,...change}];
    await assert.rejects(save());
  }
  fault.items=[direct,{...direct,position:2,text:'先别记'}];
  await assert.rejects(save());
  assert.deepEqual((await hub.call('search')).items,[]);
  fault.items=[{...direct,text:quote+'，方案 B 暂不保存。'}];
  await assert.rejects(hub.call('write',{...note,userSaveRequested:true}));
  await assert.rejects(save('方案 B 暂不保存'));
  const saved=await save();
  assert.equal(saved.inserted,true);
  assert.equal((await save()).inserted,false);
  assert.equal((await hub.call('search',{query:'方案 B'})).items.length,0);
  fault.items=[{...direct,text:'只把这一条入库'}];
  assert.equal((await save('只把这一条入库')).inserted,false);
  windows.get('hub').activeRunId='later-turn';
  await assert.rejects(save());
});

test('lead creates a real worktree, survives lost launch and start replies, no second window',async t=>{
  const {hub,a,git,repo,head,client,starts,launches,fault,sends,delivered}=fixture(t);
  git(repo,'update-ref','refs/remotes/origin/main',head);
  git(repo,'symbolic-ref','refs/remotes/origin/HEAD','refs/remotes/origin/main');
  await hub.call('init');
  const opts={title:'消融',sections:['研究目标'],request:'new-1',goal:'比较同一设置'};
  await assert.rejects(a.create(opts));
  fault.lostLaunch=true;
  const lost=await hub.create(opts);
  assert.match(lost.error,/launch response lost/);
  assert.equal(lost.request,opts.request);
  fault.lostLaunch=false;
  fault.lostSend=true;
  const first=await hub.create(opts);
  assert.ok(first.error);
  assert.equal(first.member.base,head);
  assert.equal(first.member.workspace,path.join(path.dirname(repo),'new-0'));
  assert.equal(starts[0].workspaceStrategy.startFromOrigin,true);
  assert.equal(starts[0].workspaceStrategy.baseRef,'origin/main');
  assert.equal(starts[0].clientRequestId,starts[1].clientRequestId);
  assert.equal(git(first.member.workspace,'branch','--show-current'),first.member.branch);
  assert.equal(git(repo,'branch','--show-current'),'main');
  fault.lostSend=false;
  const retry=await hub.create(opts);
  assert.equal(retry.member.workspace,first.member.workspace);
  assert.equal(retry.member.id,first.member.id);
  assert.equal(retry.delivery,'started');
  assert.equal(launches.size,1);
  assert.equal(delivered.size,1);
  assert.equal(sends[0].clientRequestId,sends.at(-1).clientRequestId);
  assert.match(sends[0].message,/RF-START.*research-join/);
  assert.ok(sends[0].message.includes(opts.goal));
  assert.deepEqual((await client(first.member.thread).call('info')).member,first.member);
  await assert.rejects(hub.create({...opts,title:'另一个研究方向'}));
});

test('an unavailable fresh window can retry with the original request in the next turn',async t=>{
  const {hub,windows,launches,fault}=fixture(t);
  await hub.call('init');
  fault.lostRead=true;
  const first=await hub.create({title:'retry'});
  assert.match(first.error,/read failed/);
  assert.ok(first.request && first.link);
  windows.get('hub').activeRunId='another-turn';
  fault.lostRead=false;
  const second=await hub.create({title:'retry',request:first.request});
  assert.equal(second.member.link,first.link);
  assert.equal(launches.size,1);
});

test('a new thread that points to the main checkout is not adopted or instructed',async t=>{
  const {hub,sends,fault}=fixture(t);
  await hub.call('init');
  fault.badTree=true;
  const rejected=await hub.create({title:'invalid checkout'});
  assert.equal(rejected.registered,false);
  assert.ok(rejected.link);
  assert.equal(sends.length,0);
  assert.equal((await hub.call('list')).length,1);
});

test('only two authorized parties can continue, receive or close a dialogue',async t=>{
  const {hub,a,b,pair,client,sends,windows}=fixture(t);
  await pair();
  const c=client('c');
  await c.call('join',{explicit:true,title:'third'});
  const topic={source:'E001',to:'E002',topic:'测试集划分与随机种子'};
  await assert.rejects(a.call('discuss',topic));
  await assert.rejects(c.call('discuss',{...topic,authorized:true}));
  assert.equal(sends.length,0);
  const invite=await hub.call('discuss',{...topic,authorized:true});
  assert.equal(invite.kind,'invite');
  assert.equal(invite.target,'a');
  assert.equal(invite.received,null);
  await assert.rejects(b.receive(invite.id));
  await assert.rejects(hub.receive(invite.id));
  await assert.rejects(a.call('receive',{id:invite.id}));
  await assert.rejects(a.call('reply',{id:invite.id,text:'尚未读过'}));
  assert.equal((await a.receive(invite.id)).alreadyReceived,false);
  assert.equal((await a.receive(invite.id)).alreadyReceived,true);
  assert.ok((await hub.call('outbox'))[0].received);
  windows.get('b').status='running';
  const q=await a.call('reply',{id:invite.id,kind:'question',text:'验证集用哪些种子？'});
  assert.equal(q.delivery,'queued');
  assert.equal(q.received,null);
  assert.deepEqual((await b.call('inbox')).map(x=>x.id),[q.id]);
  assert.ok(sends.at(-1).message.includes(q.id));
  assert.ok(!sends.at(-1).message.includes(topic.topic));
  await assert.rejects(c.receive(q.id));
  assert.equal((await b.receive(q.id)).body.text,'验证集用哪些种子？');
  const ans=await b.call('reply',{id:q.id,text:'7 和 8'});
  await assert.rejects(b.call('reply',{id:q.id,text:'重复投递'}));
  await a.receive(ans.id);
  const follow=await a.call('reply',{id:ans.id,kind:'question',text:'分别的结果呢？'});
  await b.receive(follow.id);
  const result=await b.call('reply',{id:follow.id,text:'本地档案含两个结果'});
  await a.receive(result.id);
  const final=await a.call('reply',{id:result.id,kind:'done',text:'已明确'});
  await b.receive(final.id);
  await assert.rejects(b.call('reply',{id:final.id,text:'继续'}));
  const ref={channel:final.channel};
  const convo=await a.call('conversation',ref);
  assert.equal(convo.closed,1);
  assert.deepEqual(convo.items.map(x=>x.id),[q.id,ans.id,follow.id,result.id,final.id]);
  await assert.rejects(c.call('conversation',ref));
  assert.deepEqual(sends.map(x=>x.threadId),['a','b','a','b','a','b']);
});

test('only original sender retries the same request, including a lost acknowledgement',async t=>{
  const {a,b,pair,sends,delivered,fault}=fixture(t);
  await pair();
  fault.offline=true;
  const pending=await a.call('discuss',{to:'E002',authorized:true,topic:'确认设置'});
  assert.equal(pending.saved,true);
  assert.equal(delivered.size,0);
  await assert.rejects(b.send(pending.id));
  fault.offline=false;
  fault.lostSend=true;
  await assert.rejects(a.send(pending.id),/delivery response lost/);
  fault.lostSend=false;
  const sent=await a.send(pending.id);
  assert.equal(sent.target,'b');
  assert.equal(sent.delivery,'started');
  await a.send(pending.id);
  assert.equal(sends.length,3);
  assert.equal(delivered.size,1);
  assert.equal(new Set(sends.map(x=>x.clientRequestId)).size,1);
  await b.receive(sent.id);
  assert.ok((await a.send(sent.id)).received);
  assert.equal(sends.length,3);
});

test('scope is revalidated before delivery, including on retry',async t=>{
  const {a,pair,windows,sends,project}=fixture(t);
  await pair();
  const target=windows.get('b');
  target.projectId='other';
  const saved=await a.call('discuss',{authorized:true,to:'E002',topic:'跨项目不可发送'});
  assert.equal(saved.saved,true);
  assert.equal(sends.length,0);
  target.projectId=project.id;
  for(const bad of [{settled:true},{archived:true},{relationshipToParent:'subagent'},{delegatedFrom:{}}]) {
    windows.set('b',{...target,...bad});
    await assert.rejects(a.send(saved.id));
  }
  assert.equal(sends.length,0);
  windows.set('b',target);
  assert.equal((await a.send(saved.id)).target,'b');
  assert.equal(sends.length,1);
  windows.get('a').relationshipToParent='subagent';
  await assert.rejects(a.call('info'));
});

test('monitor receives only blocked alerts, with fallback for unavailable HTML',async t=>{
  const {hub,a,monitor,pair,sends,renders,fault}=fixture(t);
  await pair();
  await assert.rejects(monitor.call('monitor'));
  await monitor.call('monitor',{explicit:true});
  await assert.rejects(monitor.call('write',{title:'x'}));
  await a.call('investigate',{note:'检查数据目录'});
  const issue={issue:'缺文件',tried:'检查本地路径',decision:'请确认输入位置'};
  await assert.rejects(a.call('help',issue));
  assert.equal(sends.length,0);
  const alert=await a.call('help',{...issue,blocked:true});
  assert.equal(alert.kind,'alert');
  assert.equal(sends.length,1);
  assert.equal(sends[0].threadId,'monitor');
  assert.match(sends[0].message,/research-monitor/);
  assert.deepEqual(await hub.call('inbox'),[]);
  await monitor.receive(alert.id);
  const panel=await monitor.dashboard();
  assert.equal(panel.rows,2);
  assert.equal(panel.rendered,true);
  assert.ok(renders.at(-1).includes(issue.decision));
  fault.render=true;
  const text=await monitor.dashboard();
  assert.equal(text.rendered,false);
  assert.ok(text.text.includes(issue.decision));
  await a.call('resolve',{note:'已更新输入路径'});
  assert.equal((await monitor.call('board')).experiments[0].help,null);
});

test('monitor setup pins the project, preserves scripts and refuses collisions',async t=>{
  const {project,client,pair,monitor,lib,python}=fixture(t);
  await pair();
  await monitor.call('monitor',{explicit:true});
  const existing={id:'custom',name:'test',runOnWorktreeCreate:false,icon:'test',command:'pytest'};
  project.scripts.push(existing);
  const writes=[],servers={};
  const extra={
    async mcp__t3_code__t3_mcp_servers_read({projectId}) {
      assert.equal(projectId,project.id);
      return {structuredContent:{servers}};
    },
    async mcp__t3_code__t3_mcp_server_update({projectId,name,server}){
      assert.equal(projectId,project.id);
      writes.push(name);servers[name]=server;
      return {structuredContent:{servers}};
    },
    async mcp__t3_code__t3_project_update({projectId,scripts}){
      assert.equal(projectId,project.id);
      writes.push('scripts');project.scripts=scripts;
      return {structuredContent:project};
    }
  };
  await assert.rejects(client('a',extra).setupMonitor(),/主会话/);
  project.scripts.push({...existing,id:'research-flow-live'});
  await assert.rejects(client('hub',extra).setupMonitor(),/未覆盖/);
  project.scripts.pop();
  assert.deepEqual(writes,[]);
  assert.equal((await client('monitor',extra).setupMonitor()).installed,true);
  await client('hub',extra).setupMonitor();
  assert.deepEqual(writes,['research_live','scripts']);
  const {command,args}=servers.research_live;
  assert.equal(command,python);
  assert.deepEqual(args,['-I','-B',path.join(lib,'monitor_app.py'),'--project-id',project.id]);
  assert.equal(project.scripts.length,2);
  assert.deepEqual(project.scripts[0],existing);
  assert.ok(project.scripts[1].command.endsWith(' --terminal'));
  assert.equal(project.scripts[1].runOnWorktreeCreate,false);
  servers.research_live.enabled=false;
  await assert.rejects(client('hub',extra).setupMonitor(),/不覆盖/);
  assert.deepEqual(writes,['research_live','scripts']);
});

test('monitor launcher and terminal command work under a quoted HOME without shell expansion',async t=>{
  const {project,client,hub,env,repo,python,lib}=fixture(t,'研究员\'s "lab" $HOME $(touch injected)');
  await hub.call('init');
  const servers={};
  const lead=client('hub',{
    async mcp__t3_code__t3_mcp_servers_read(){return {structuredContent:{servers}};},
    async mcp__t3_code__t3_mcp_server_update({name,server}){
      servers[name]=server;
      return {structuredContent:{servers}};
    },
    async mcp__t3_code__t3_project_update({scripts}){
      project.scripts=scripts;
      return {structuredContent:project};
    }
  });
  await lead.setupMonitor();
  const {command,args}=servers.research_live;
  assert.equal(command,python);
  assert.equal(args[2],path.join(lib,'monitor_app.py'));
  const request={id:1,jsonrpc:'2.0',method:'tools/call',
    params:{name:'show_experiment_monitor',arguments:{}}};
  const result=execFileSync(command,args,{cwd:repo,env,input:JSON.stringify(request)+'\n',encoding:'utf8'});
  assert.equal(JSON.parse(result).result._meta.initial.board.project,project.title);
  const terminal=execFileSync('/bin/sh',['-c',project.scripts[0].command],{cwd:repo,env,encoding:'utf8'});
  assert.ok(terminal.includes(project.title));
  assert.equal(fs.existsSync(path.join(repo,'injected')),false);
});

test('a live app opens once without a snapshot, and a demo never calls the app',async t=>{
  const {client,hub,renders}=fixture(t);
  await hub.call('init');
  let calls=0;
  const clientWithApp=client('hub',{
    async mcp__research_live__show_experiment_monitor(args){
      assert.deepEqual(args,{});
      calls++;
      return {content:[{type:'text',text:'ok'}]};
    }
  });
  assert.equal((await clientWithApp.dashboard()).appRequested,true);
  assert.equal(renders.length,0);
  await clientWithApp.dashboard(true);
  assert.match(renders.at(-1),/\{"mode":"demo"/);
  assert.equal(calls,1);
  await hub.dashboard();
  assert.match(renders.at(-1),/\{"mode":"snapshot"/);
});

test('authorized early report is only sent to the lead and is idempotent',async t=>{
  const {hub,a,b,pair,sends}=fixture(t);
  await pair();
  const batch=await a.call('batch',{total:3,policy:'hold',title:'仅测试阶段报告'});
  const body={batch:batch.id,milestone:'design',summary:'待运行',detail:'计划收集三个种子的实验数据'};
  await assert.rejects(a.call('report',body));
  const sent=await a.call('report',{...body,authorized:true});
  assert.equal(sent.kind,'report');
  assert.match(sends[0].message,/research-report/);
  assert.equal(sends[0].threadId,'hub');
  assert.deepEqual(await b.call('inbox'),[]);
  await assert.rejects(hub.receive(sent.id,['讨论中的方案']),/原文摘录/);
  const received=await hub.receive(sent.id,[body.summary]);
  assert.equal(received.progressNote.summary,body.summary);
  assert.equal((await hub.receive(sent.id)).alreadyReceived,true);
  assert.equal((await a.call('search',{sections:['当前进展'],history:true})).items.length,1);
  assert.equal((await hub.call('get',{id:received.body.record})).detail,body.detail);
  assert.equal((await a.call('report',{...body,authorized:true})).id,sent.id);
  assert.equal(sends.length,1);
  assert.equal((await a.call('info')).batch.state,'open');
});

test('shared scratch refuses registration while allowing a synthetic dashboard',async t=>{
  const {hub,home,project}=fixture(t);
  project.workspaceRoot=path.join(home,'.t3','scratch');
  fs.mkdirSync(project.workspaceRoot,{recursive:true});
  await assert.rejects(hub.call('init'));
  assert.equal((await hub.dashboard(true)).rendered,true);
  assert.deepEqual(fs.readdirSync(path.join(home,'.local/state/research-flow')),[]);
});
