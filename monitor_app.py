"""Project-pinned, read-only T3 MCP App. Newline-delimited stdio only, no network."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys

BASE = Path(__file__).resolve().parent
if __name__ == "__main__":
    sys.path.insert(0, str(BASE))

from live_data import BoardUnavailable, read_board

APP = "ui://research-flow/monitor-v2.html"
DATA = "research-flow://current/board.json"
MIME = "text/html;profile=mcp-app"
TOOL = "show_experiment_monitor"
INFO = {"name":"research_live", "title":"实验实时监控", "version":"2.0.0"}
APP_META = {"ui":{"resourceUri":APP}, "ui/resourceUri":APP}
RESOURCES = [
    {"name":"实验监控", "uri":APP, "mimeType":MIME},
    {"name":"当前实验状态", "uri":DATA, "mimeType":"application/json"},
]
SHOW = {
    "name": TOOL, "title":"打开实时实验监控",
    "description": ("在 T3 Code 对话内打开当前论文项目的实时实验监控面板。"
                    "用户要求查看或刷新实验时直接调用此工具一次。只读，面板自己更新，无需再次调用。"),
    "annotations":{"readOnlyHint":True,"destructiveHint":False,"idempotentHint":True,"openWorldHint":False},
    "inputSchema":{"type":"object","properties":{},"additionalProperties":False},
    "_meta": APP_META,
}

def database(project_id):
    if not isinstance(project_id, str) or not project_id.strip() or len(project_id) > 1000:
        raise ValueError("invalid project")
    key = hashlib.sha256(project_id.encode()).hexdigest()[:32]
    return Path.home()/'.local/state/research-flow'/key/'project.sqlite3'

def compact(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',',':'))

def frame(db):
    try:
        return {"ok": True, "board": read_board(db)}
    except BoardUnavailable as exc:
        return {"ok":False, "error":str(exc)}
    except (ValueError, OSError, TypeError, OverflowError):
        return {"ok":False,"error":"暂时无法读取实验状态"}

def page():
    return (BASE/"monitor.html").read_text(encoding="utf-8")

def standalone(data, demo=False):
    """Render a labelled fallback for hosts without an MCP App. Never poll in snapshot mode."""
    boot=compact({"mode":"demo" if demo else "snapshot","board":data})
    boot=boot.replace('<','\\u003c').replace('>','\\u003e').replace('&','\\u0026')
    return page().replace('{"mode":"live"}',boot,1)

class RpcError(Exception):
    def __init__(self, code, message):
        self.code, self.message = code, message

def dispatch(db, method, params):
    if method == 'initialize':
        version = params.get('protocolVersion')
        if version not in ('2024-11-05','2025-03-26','2025-06-18','2025-11-25'):
            version='2025-11-25'
        return {"protocolVersion":version,"capabilities":{"tools":{},"resources":{}},"serverInfo":INFO}
    if method == 'ping':
        return {}
    if method == 'tools/list':
        return {"tools":[SHOW]}
    if method == 'resources/list':
        return {"resources":RESOURCES}
    if method == 'resources/templates/list':
        return {"resourceTemplates":[]}
    if method == 'resources/read':
        uri = params.get('uri')
        if uri == APP:
            return {"contents":[dict(uri=APP, mimeType=MIME, text=page(),
                                     _meta={"ui":{"prefersBorder":False}})]}
        if uri == DATA:
            return {"contents":[dict(uri=DATA, mimeType="application/json", text=compact(frame(db)))]}
        raise RpcError(-32002, "Resource not found")
    if method == 'tools/call':
        if params.get('name') != TOOL or params.get('arguments', {}) != {}:
            raise RpcError(-32602, "Expected show_experiment_monitor with no arguments")
        current = frame(db)
        if current['ok']:
            board = current['board']
            hint = f"{board['project']} · 已登记 {len(board['experiments'])} 个实验。"
        else:
            hint = current['error']
        return {"content":[{"type":"text","text":hint+" 请使用工具附带的实时面板。"}],
                "_meta":dict(APP_META, initial=current)}
    raise RpcError(-32601,"Method not found")

def handle(db, line):
    rid=None
    try:
        msg=json.loads(line)
        if not isinstance(msg,dict) or msg.get('jsonrpc')!='2.0':
            raise RpcError(-32600,'Invalid request')
        if 'id' not in msg:
            return None
        rid=msg['id']
        params=msg.get("params",{})
        if not isinstance(params,dict):
            raise RpcError(-32602,'Invalid params')
        out=dispatch(db,msg.get('method'),params)
        return {"jsonrpc":"2.0","id":rid,"result":out}
    except RpcError as exc:
        code, text=exc.code,exc.message
    except (ValueError,RecursionError):
        code, text=-32700,'Parse error'
    except Exception:
        code, text=-32603,'Monitor request failed'
    return {"jsonrpc":"2.0","id":rid,"error":{"code":code,"message":text}}

def main():
    os.umask(0o077)
    ap=argparse.ArgumentParser()
    ap.add_argument("--project-id", required=True)
    ap.add_argument("--terminal",action="store_true")
    opts=ap.parse_args()
    db=database(opts.project_id)
    if opts.terminal:
        from monitor_terminal import run
        return run(db)
    for line in sys.stdin.buffer:
        response=handle(db,line)
        if response is not None:
            print(compact(response),flush=True)

if __name__ == '__main__':
    main()
