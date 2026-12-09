"""Step 0 feasibility probe. Not the real plugin.

Starts a local socket server inside Cinema 4D and runs the Python it receives on the main
thread. Each request says how it wants to be handed over to the main thread ("event" =
SpecialEventAdd, "timer" = MessageData timer), so the client can find out which of the two
works. Without a window (-nogui) Cinema 4D quits as soon as start-up is over, so there the
plugin keeps it alive by running its own loop on the main thread ("loop").
"""
import io
import json
import os
import queue
import socket
import sys
import threading
import time
import traceback
import c4d
from c4d import plugins

PROBE_ID = 1000010   # Maxon "testing only" ID
PORT_FILE = os.environ.get("C4D_BRIDGE_PROBE_PORTFILE")
T0 = time.time()
HEADLESS = "-nogui" in sys.argv

_jobs = queue.Queue()
_scope = {"c4d": c4d}


def _run(job, trigger):
    out = io.StringIO()
    old = sys.stdout, sys.stderr
    sys.stdout = sys.stderr = out
    t = time.perf_counter()
    reply = {"ok": True, "trigger": trigger, "main": c4d.threading.GeIsMainThread()}
    try:
        _scope.pop("result", None)
        exec(compile(job["code"], "<bridge>", "exec"), _scope)
        reply["result"] = repr(_scope.get("result"))
    except Exception:
        reply["ok"] = False
        reply["err"] = traceback.format_exc()
    finally:
        sys.stdout, sys.stderr = old
    reply["out"] = out.getvalue()
    reply["ms"] = round((time.perf_counter() - t) * 1000, 2)
    job["reply"] = reply
    job["done"].set()


def _drain(trigger):
    keep = []
    while True:
        try:
            job = _jobs.get_nowait()
        except queue.Empty:
            break
        if job["via"] == trigger:
            _run(job, trigger)
        else:
            keep.append(job)
    for job in keep:
        _jobs.put(job)


class Pump(plugins.MessageData):
    def GetTimer(self):
        return 30

    def CoreMessage(self, id, bc):
        if id == PROBE_ID:
            _drain("event")
        elif id == c4d.MSG_TIMER:
            _drain("timer")
        return True


def _client(conn):
    f = conn.makefile("rwb")
    for line in f:
        req = json.loads(line.decode("utf-8"))
        job = {"code": req["code"], "via": req.get("via", "event"), "done": threading.Event()}
        _jobs.put(job)
        if job["via"] == "event":
            c4d.SpecialEventAdd(PROBE_ID)
        if job["done"].wait(req.get("timeout", 15)):
            reply = job["reply"]
        else:
            reply = {"ok": False, "err": "no delivery to the main thread via %s" % job["via"]}
        f.write((json.dumps(reply) + "\n").encode("utf-8"))
        f.flush()


def _serve():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    with open(PORT_FILE, "w") as f:
        f.write("%d %s" % (srv.getsockname()[1], "headless" if HEADLESS else "gui"))
    while True:
        conn, _ = srv.accept()
        threading.Thread(target=_client, args=(conn,), daemon=True).start()


def PluginMessage(id, data):
    if id == c4d.C4DPL_COMMANDLINEARGS and PORT_FILE and HEADLESS:
        while True:   # keeps Cinema 4D alive; every job runs right here on the main thread
            job = _jobs.get()
            if job["code"] == "__quit__":
                job["reply"] = {"ok": True, "result": "'bye'"}
                job["done"].set()
                break
            _run(job, "loop")
    return False


if __name__ == "__main__" and PORT_FILE:
    plugins.RegisterMessagePlugin(PROBE_ID, "c4d-bridge probe", 0, Pump())
    threading.Thread(target=_serve, daemon=True).start()
