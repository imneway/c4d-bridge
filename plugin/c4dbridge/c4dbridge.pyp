"""c4d-bridge receiver: runs inside Cinema 4D and executes the Python that the `c4d`
command sends to it.

Two modes:

Workbench: a Cinema 4D started by `c4d start` without a window (it finds the
C4D_BRIDGE_STATE environment variable). Such a Cinema 4D would quit as soon as start-up is
over, so this plugin keeps it alive by running its own loop on the main thread; every job
runs right there, one after another.

Live: the user's own Cinema 4D, with a window, when this plugin has been installed into it
(`c4d install`). The person working there comes first:
- a script sees a copy of the open document, unless it was sent with --edit;
- --edit is refused unless the user has ticked "allow edits" in the Claude Bridge panel,
  and the tick only holds for the document it was given for and while the panel is open;
- before an edit a backup copy of the document is saved, and the edit is one undo step;
- no rendering, opening, saving or closing of files here, and no quitting.

Any other Cinema 4D without a window (render jobs, tests of other projects) is left alone.
"""
import ctypes
import io
import json
import linecache
import os
import queue
import secrets
import socket
import sys
import threading
import time
import traceback
import c4d

STATE = os.environ.get("C4D_BRIDGE_STATE")            # file to write port and token to
IDLE = float(os.environ.get("C4D_BRIDGE_IDLE_MIN") or 0) * 60   # quit after this long without a job
HEADLESS = "-nogui" in sys.argv
WORKBENCH = bool(STATE) and HEADLESS
LIVE = not STATE and not HEADLESS
ACTIVE = WORKBENCH or LIVE
HOME = os.path.join(os.environ.get("LOCALAPPDATA", ""), "c4d-bridge")
VERSION = c4d.GetC4DVersion() // 1000                 # 2025, 2026
if LIVE:
    STATE = os.path.join(HOME, "live-%d-%d.json" % (VERSION, os.getpid()))
T0 = time.time()

_token = secrets.token_hex(16)
_jobs = queue.Queue()
_scope = {}                                            # survives from one job to the next
_lock = threading.Lock()                               # guards _now, _waiting and _closing
_now = {"id": None, "since": None, "what": "", "thread": None, "cancel": False, "progress": None}   # the running job
# "progress" is a number from 0 to 1 while a bridge.render() is under way, else None
_waiting = {}                                          # id -> job, for jobs that have not started yet
_closing = False
_info = {"pid": os.getpid(), "c4d": c4d.GetC4DVersion(), "ready": False}
_real = sys.stdout, sys.stderr, list(sys.argv)
_count = 0
_live = {"allow": False, "doc": None, "log": [], "busy": False}   # live mode: the switch, and what the panel lists
bridge = live = None
if ACTIVE:   # the helpers scripts can use; they report render progress and see a cancel through these two
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import bridge
    bridge._host["cancel"] = lambda: _now["cancel"]
    bridge._host["progress"] = lambda fraction: _progress(fraction)
    bridge._host["live"] = LIVE
if LIVE:
    import live


def _progress(fraction):
    with _lock:   # _cancel() decides by this value how to stop the job
        _now["progress"] = fraction


def _write_state():
    """Written once, before anyone reads it: replacing a file that the `c4d` command happens
    to have open fails on Windows."""
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    tmp = STATE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"pid": _info["pid"], "port": _info["port"], "token": _token, "version": str(VERSION), "live": LIVE}, f)
    os.replace(tmp, STATE)


def _run(job, doc=None):
    """Execute one piece of Python on the main thread. What it printed is collected in
    job["out"]; _finish() puts everything back and sends the answer. `doc` is what the
    script gets as its document; by default the one that is open."""
    global _count
    _count += 1
    name = job.get("file") or "<c4d run %d>" % _count
    code = job["code"]
    # lets a traceback show the source lines, also of code that is not in a file, and the
    # lines as they were sent rather than an older copy Python may remember
    linecache.cache[name] = (len(code), None, code.splitlines(True), name)
    job["out"] = io.StringIO()
    reply = job["reply"] = {"ok": True}
    sys.stdout = sys.stderr = job["out"]
    sys.argv = [name] + list(job.get("args") or [])
    bridge._host["doc"] = doc
    # "private": the built-in commands (c4d scene, c4d shot ...) must not leave variables behind.
    # Live: nothing is kept either, or a later script could reach the user's document (or a
    # stale copy of it) through a variable an earlier one left.
    scope = {} if job.get("private") or LIVE else _scope
    scope.update(c4d=c4d, bridge=bridge, doc=doc or c4d.documents.GetActiveDocument(), __name__="__main__", __file__=name)
    t = time.perf_counter()
    try:
        with _lock:
            _now.update(id=job.get("id"), since=time.time(), what=name, thread=threading.get_ident(), cancel=False, progress=None)
        exec(compile(code, name, "exec"), scope)
    except SystemExit as e:
        reply["ok"] = e.code in (None, 0)
        reply["err"] = "" if reply["ok"] else "script exited with code %r\n" % (e.code,)
    except KeyboardInterrupt:
        reply.update(ok=False, cancelled=True, err="cancelled\n")
    except Exception as e:
        reply["ok"] = False
        reply["err"] = "".join(traceback.format_exception(type(e), e, e.__traceback__.tb_next))
    finally:
        for _ in range(3):    # even if a cancel lands right here
            try:
                with _lock:   # the script is over: from here on a cancel has nothing to interrupt
                    _now.update(id=None, since=None)
                break
            except KeyboardInterrupt:
                pass
    reply["ms"] = round((time.perf_counter() - t) * 1000, 2)


def _finish(job):
    """Put everything back after a job and send its answer. Safe to run twice: a cancel can
    land anywhere, also in here, and then the loop simply calls it again."""
    with _lock:
        _now.update(id=None, since=None, cancel=False, progress=None)
    sys.stdout, sys.stderr = _real[0], _real[1]
    sys.argv = list(_real[2])
    bridge._host["doc"] = None
    reply = job.get("reply") or {"ok": False, "cancelled": True, "err": "cancelled\n"}
    if "out" not in reply:
        reply["out"] = job["out"].getvalue() if job.get("out") else ""
    job["reply"] = reply
    job["done"].set()


def _reset():
    """Forget all variables and start again with one empty document."""
    _scope.clear()
    doc = c4d.documents.BaseDocument()
    c4d.documents.InsertBaseDocument(doc)
    c4d.documents.SetActiveDocument(doc)
    # Close every other document. Not "until none is left": Cinema 4D always keeps one
    # open and makes a new one when the last is closed, so that would never end.
    for _ in range(1000):
        other = c4d.documents.GetFirstDocument()
        if other == doc:
            other = other.GetNext()
        if other is None:
            break
        c4d.documents.KillDocument(other)
    return {"ok": True, "out": ""}


def _loop():
    """Main thread. Keeps Cinema 4D alive and runs the jobs, one after another."""
    global _closing
    _info["ready"] = True
    _info["startup_s"] = round(time.time() - T0, 1)
    last = time.time()
    job = None
    while True:
        try:
            if job is not None:
                _finish(job)
                job = None
                last = time.time()
            try:
                nxt = _jobs.get(timeout=2)
            except queue.Empty:
                if IDLE and time.time() - last > IDLE:
                    break
                continue
            with _lock:
                _waiting.pop(nxt.get("id"), None)
            if nxt.get("skip"):          # cancelled while it was waiting; already answered
                continue
            if nxt["op"] == "quit":
                nxt["reply"] = {"ok": True, "out": ""}
                nxt["done"].set()
                break
            job = nxt
            if job["op"] == "reset":
                job["reply"] = _reset()
            else:
                _run(job)
        except KeyboardInterrupt:        # a cancel that landed just outside its job
            continue
    # shutting down: no new jobs, and tell the ones that slipped in to try again
    with _lock:
        _closing = True
        _info["ready"] = False
    while True:
        try:
            late = _jobs.get_nowait()
        except queue.Empty:
            break
        late["reply"] = dict(_SHUTTING_DOWN)
        late["done"].set()
    try:
        os.remove(STATE)
    except OSError:
        pass


_SHUTTING_DOWN = {"ok": False, "retry": True, "out": "", "err": "the workbench is shutting down\n"}


# ---------------------------------------------------------------- live mode
def tr(zh, en):
    return bridge.tr(zh, en)


def _note(text):
    """A line for the panel."""
    _live["log"].append("%s  %s" % (time.strftime("%H:%M"), text))
    del _live["log"][:-40]


def _allowed():
    """Whether the script may change the open document: the switch is on, and the document
    is still the one it was switched on for. Main thread only."""
    doc = _live["doc"]
    if _live["allow"] and doc is not None and doc.IsAlive() and doc == c4d.documents.GetActiveDocument():
        return True
    if _live["allow"]:
        _note(tr("换了文档，允许编辑已自动关闭", "Another document is active: editing was switched off"))
    _live.update(allow=False, doc=None)
    return False


def _allow(on):
    if bool(on) != _live["allow"]:
        _note(tr("允许编辑：开", "Editing allowed: on") if on else tr("允许编辑：关", "Editing allowed: off"))
    _live.update(allow=bool(on), doc=c4d.documents.GetActiveDocument() if on else None)


def _copy_to(doc, folder, keep):
    """Save a copy of a document into one of our own folders, without touching the document
    or its file, and keep only the newest `keep` copies there. Returns the path, or None."""
    folder = os.path.join(HOME, folder)
    os.makedirs(folder, exist_ok=True)
    name = "%s %s-%03d.c4d" % (os.path.splitext(doc.GetDocumentName())[0], time.strftime("%Y%m%d-%H%M%S"), time.time() % 1 * 1000)
    file = os.path.join(folder, name)
    copy = doc.GetClone(c4d.COPYFLAGS_DOCUMENT)
    if copy is None or not c4d.documents.SaveDocument(copy, file, c4d.SAVEDOCUMENTFLAGS_DONTADDTORECENTLIST, c4d.FORMAT_C4DEXPORT):
        return None
    old = sorted((f for f in os.listdir(folder) if f.endswith(".c4d")), key=lambda f: os.path.getmtime(os.path.join(folder, f)))
    for f in old[:-keep]:
        try:
            os.remove(os.path.join(folder, f))
        except OSError:
            pass
    return file


def _run_live(job):
    """One script in the user's Cinema 4D. See the rules at the top of this file."""
    real = c4d.documents.GetActiveDocument()
    label = job.get("label") or tr("一段脚本", "a script")
    if not job.get("edit"):
        copy = real.GetClone(c4d.COPYFLAGS_DOCUMENT)
        if copy is None:      # never fall back to the real document
            job["reply"] = {"ok": False, "err": "no copy of the open document could be made, so the script was not run\n"}
            return
        before = real.GetHDirty(c4d.HDIRTYFLAGS_ALL)
        _run(job, copy)
        # It reached past its copy. Not proof of a change (a first look at some things also
        # counts), but worth telling both sides.
        if real.GetHDirty(c4d.HDIRTYFLAGS_ALL) != before:
            job["reply"]["touched"] = True
            job["reply"]["err"] = (job["reply"].get("err") or "") + \
                "WARNING: this script was not sent with --edit, yet it reached the open document instead of its copy and may have changed it\n"
            _note(tr("注意：只读脚本碰了原场景：", "Note: a read-only script reached the scene: ") + label)
            c4d.EventAdd()
        else:
            _note(tr("查看：", "Looked: ") + label)
        return
    if not _allowed():
        job["reply"] = {"ok": False, "refused": True, "err": "edits are not allowed: the user has to turn on the switch "
                        "\"允许 Agent 编辑场景\" (in English: \"Allow agent to edit scene\") at the top of the Claude Bridge panel (Extensions menu) of this "
                        "document; it turns green\n"}
        _note(tr("已拒绝修改（开关未打开）：", "Edit refused (switch is off): ") + label)
        return
    backup = _copy_to(real, "backups", 10)
    if not backup:
        job["reply"] = {"ok": False, "err": "no backup copy could be saved, so nothing was changed\n"}
        _note(tr("已拒绝修改（备份失败）：", "Edit refused (backup failed): ") + label)
        return
    real.StartUndo()
    try:
        _run(job, real)
    finally:
        # a cancel that arrives late must not leave the undo step open (ending it twice does no harm)
        for step in (real.EndUndo, real.EndUndo, c4d.EventAdd, c4d.EventAdd):
            try:
                step()
            except KeyboardInterrupt:
                pass
    job["reply"]["backup"] = backup
    _note(tr("修改：", "Edited: ") + label + ("" if job["reply"].get("ok") else tr("（出错）", " (error)")))


def _export():
    """A copy of the open document for the workbench (`c4d pull`)."""
    doc = c4d.documents.GetActiveDocument()
    file = _copy_to(doc, "pull", 3)
    if not file:
        return {"ok": False, "err": "could not save a copy of the document\n"}
    _note(tr("复制场景到后台工作台", "Copied the scene to the background workbench"))
    return {"ok": True, "out": "", "path": file, "folder": doc.GetDocumentPath(), "name": doc.GetDocumentName()}


def _drain():
    """Main thread, live mode: run the jobs that are waiting, one after another."""
    if _live["busy"]:      # a script that makes Cinema 4D handle messages must not start the next one
        return
    _live["busy"] = True
    try:
        while True:
            try:
                job = _jobs.get_nowait()
            except queue.Empty:
                return
            with _lock:
                _waiting.pop(job.get("id"), None)
            if job.get("skip"):          # cancelled while it was waiting; already answered
                continue
            try:
                if job["op"] == "export":
                    job["reply"] = _export()
                elif job["op"] == "allow":
                    _allow(job.get("on"))
                    job["reply"] = {"ok": True, "out": ""}
                else:
                    _run_live(job)
            except KeyboardInterrupt:    # a cancel that landed just outside the script
                pass
            except Exception:
                job["reply"] = {"ok": False, "err": traceback.format_exc()}
            for _ in range(3):           # a late cancel must not escape into Cinema 4D
                try:
                    _finish(job)
                    break
                except KeyboardInterrupt:
                    pass
    finally:
        _live["busy"] = False


def _status():
    with _lock:
        busy = _now["since"]
        return {"ok": True, "pid": _info["pid"], "c4d": _info["c4d"], "ready": _info["ready"],
                "busy": busy is not None, "busy_s": round(time.time() - busy, 1) if busy else 0,
                "what": _now["what"] if busy else "", "progress": _now["progress"], "queued": _jobs.qsize(),
                "up_s": round(time.time() - T0), "idle_min": IDLE / 60, "live": LIVE, "allow": _live["allow"]}


def _cancel(req):
    """Cancel one job: the one with the given id, or without an id whatever is running.
    A running job gets a KeyboardInterrupt, which works between two Python steps; it cannot
    interrupt a single long call into Cinema 4D, except a bridge.render(), which checks the
    cancel flag as it goes. A job that is still waiting is dropped."""
    jid = req.get("id")
    with _lock:
        if _now["since"] is not None and (jid is None or _now["id"] == jid):
            _now["cancel"] = True
            if _now["progress"] is None:   # a render watches the flag itself and stops cleanly
                ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(_now["thread"]), ctypes.py_object(KeyboardInterrupt))
            return {"ok": True, "cancelled": True}
        job = _waiting.pop(jid, None) if jid is not None else None
        if job is not None:
            job["skip"] = True
            job["reply"] = {"ok": False, "cancelled": True, "out": "", "err": "cancelled before it started\n"}
            job["done"].set()
            return {"ok": True, "cancelled": True}
    return {"ok": True, "cancelled": False}


def _queue(req):
    req["done"] = threading.Event()
    with _lock:
        if _closing:
            return dict(_SHUTTING_DOWN)
        if req.get("id") is not None:
            _waiting[req["id"]] = req
        _jobs.put(req)
    if LIVE:
        live.wake()
    req["done"].wait()
    return req["reply"]


def _client(conn):
    f = conn.makefile("rwb")
    try:
        for line in f:
            req = json.loads(line.decode("utf-8"))
            if not secrets.compare_digest(str(req.get("token", "")), _token):
                reply = {"ok": False, "err": "wrong token\n"}
            elif req.get("op") == "status":
                reply = _status()
            elif req.get("op") == "cancel":
                reply = _cancel(req)
            elif req.get("op") in OPS:
                reply = _queue(req)
            else:
                reply = {"ok": False, "err": "unknown request\n"}
            f.write((json.dumps(reply) + "\n").encode("utf-8"))
            f.flush()
    except (OSError, ValueError):
        pass
    finally:
        conn.close()


# What may be asked for. Live: nothing that ends or empties the user's Cinema 4D. "allow"
# flips the switch without the panel and only exists for this project's own tests.
OPS = ("run", "reset", "quit") if WORKBENCH else ("run", "export") + (("allow",) if os.environ.get("C4D_BRIDGE_TEST") else ())


def _serve(srv):
    while True:
        conn, _ = srv.accept()
        threading.Thread(target=_client, args=(conn,), daemon=True).start()


def PluginMessage(id, data):
    if WORKBENCH and id == c4d.C4DPL_COMMANDLINEARGS:
        _loop()
    elif LIVE and id == c4d.C4DPL_ENDACTIVITY:
        try:
            os.remove(STATE)
        except OSError:
            pass
    return False


if __name__ == "__main__" and ACTIVE:
    _srv = socket.socket()
    _srv.bind(("127.0.0.1", 0))   # this computer only, on a port picked by Windows
    _srv.listen(8)
    _info["port"] = _srv.getsockname()[1]
    if LIVE:
        bridge._host["note"] = _note
        live.host.update(drain=_drain, allowed=_allowed, allow=_allow, log=lambda: _live["log"],
                         backups=lambda: os.path.join(HOME, "backups"))
        live.register()
        _info["ready"] = True
    _write_state()
    threading.Thread(target=_serve, args=(_srv,), daemon=True).start()
