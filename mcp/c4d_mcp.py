"""The `c4d` command as an MCP server, so that an agent gets it as ready-made tools and sees
pictures directly. Each tool call runs `cli\\c4d_cli.py` once; nothing else is kept here.

Register it (once):  claude mcp add c4d --scope user -- python <this repository>\\mcp\\c4d_mcp.py
Standard library only. Speaks MCP over standard input/output, one JSON message per line.
"""
import base64
import json
import os
import subprocess
import sys
import threading
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
CLI = os.path.join(os.path.dirname(HERE), "cli", "c4d_cli.py")
PICTURES = os.path.join(os.environ.get("LOCALAPPDATA", HERE), "c4d-bridge", "pictures")
MAX_INLINE = 3_500_000      # bytes; larger pictures are only named, not sent along
NO_WINDOW = 0x08000000

INSTRUCTIONS = """Cinema 4D through c4d-bridge. A background Cinema 4D ("workbench", no window) starts by itself on the first call (about 12 s) and keeps its scene and variables between calls; version (e.g. "2026") picks which one; without it the newest installed.
- c4d_run executes Python with c4d, doc (the document) and bridge (helpers) ready. Build a whole set-up in one call. bridge.octane has ready-made Octane set-ups: material, assign, light, environment, camera, settings.
- Renders for checking: small (about 600 px) and samples 32 to 128; a large, high-sample render only when the user asks for the final picture. To judge brightness or colour, measure pixels in a c4d_run script instead of looking at many renders.
- To look: c4d_scene (summary), c4d_shot (quick grey picture), c4d_render (Octane), c4d_describe NAME (parameter ids; "type:ID" for a type not in the scene), c4d_types (type ids).
- live=true talks to the Cinema 4D the user has open (only after `c4d install` and a restart). Scripts there get a copy of the open scene; to change the real one pass edit=true with a short note the user reads in the panel, in their language. That is refused until the user turns on the switch at the top of the C4D Bridge panel ("允许 Agent 编辑场景"; it turns green): ask them. In edit scripts use bridge.insert(new), bridge.change(existing) before changing it, bridge.remove(x), so Ctrl+Z works. Read-only only protects the open scene technically, but anything else that changes something (writing or deleting files, preferences, other documents) is an edit all the same: use edit=true and a note. Exception the user agreed to: the Render Queue through bridge.queue(), queue_add(file, take=), queue_start(), queue_stop(), queue_remove(i), allowed at any time. c4d_render with live=true copies the open scene into the workbench and renders it there.
- When you are done with Cinema 4D for now (say, after a batch of renders, or the task is finished), call c4d_stop: an open workbench holds memory and graphics memory the user needs for their own renders. Starting it again later takes about 12 s.
- Exit codes in the results: 0 ok, 1 error, 3 refused (the user has not allowed edits), 124 timed out and interrupted, 125 stuck in a call that cannot be interrupted (wait, or c4d_status)."""

VERSION = {"type": "string", "description": "Cinema 4D version, e.g. \"2026\"; without it the running workbench, else the newest installed"}
LIVE = {"type": "boolean", "description": "the Cinema 4D the user has open instead of the workbench"}
SIZE = {"type": "string", "description": "WIDTHxHEIGHT, e.g. 1280x720"}
FILE = {"type": "string", "description": "where to write the picture (.png or .jpg); without it a new file in %LOCALAPPDATA%\\c4d-bridge\\pictures"}
FIND = {"type": "string", "description": "only the lines containing this text"}


def tool(name, description, properties=None, required=()):
    return {"name": name, "description": description,
            "inputSchema": {"type": "object", "properties": properties or {}, "required": list(required)}}


TOOLS = [
    tool("c4d_run", "Run Python in Cinema 4D and get back what it printed and any error. Names ready: c4d, doc, bridge.",
         {"code": {"type": "string"}, "version": VERSION, "live": LIVE,
          "edit": {"type": "boolean", "description": "live only: change the user's real scene (needs their permission in the panel)"},
          "note": {"type": "string", "description": "live: what is being done, in Chinese, shown to the user in the panel (required in spirit for edit=true)"},
          "timeout": {"type": "number", "description": "seconds before the script is interrupted (default 300, live 30)"}},
         ["code"]),
    tool("c4d_scene", "Summary of the document: render settings, camera, objects with positions and tags, materials and where they are used.",
         {"version": VERSION, "live": LIVE}),
    tool("c4d_describe", "Every parameter of something, with ids and values. NAME: an object or material name, \"Object:Tag\", \"render\", \"octane\", \"camera\", or \"type:1029508\" for a type that is not in the scene.",
         {"name": {"type": "string"}, "find": FIND, "version": VERSION, "live": LIVE}, ["name"]),
    tool("c4d_types", "Type ids of all objects, tags, materials, shaders and render effects (find=\"octane\": what Octane adds).",
         {"find": FIND, "version": VERSION}),
    tool("c4d_shot", "Quick picture of the scene through its camera, without Octane materials (about 0.1 s). Returns the picture.",
         {"size": SIZE, "file": FILE, "version": VERSION, "live": LIVE}),
    tool("c4d_render", "Render with Octane (or engine viewport/standard) and return the picture. With live=true the user's open scene is copied into the workbench and rendered there.",
         {"size": SIZE, "samples": {"type": "integer", "description": "Octane max. samples"},
          "engine": {"type": "string", "enum": ["octane", "viewport", "standard"]},
          "timeout": {"type": "number", "description": "seconds before the render is cancelled (default 1800)"},
          "file": FILE, "version": VERSION, "live": LIVE}),
    tool("c4d_pull", "Copy the scene open in the user's Cinema 4D into the workbench of the same version, to experiment on it there.",
         {"version": VERSION}),
    tool("c4d_open", "Open a .c4d file in the workbench (replaces its document).", {"file": {"type": "string"}, "version": VERSION}, ["file"]),
    tool("c4d_save", "Save the workbench document as a .c4d file.", {"file": {"type": "string"}, "version": VERSION}, ["file"]),
    tool("c4d_reset", "Empty the workbench: new document, no variables kept.", {"version": VERSION}),
    tool("c4d_stop", "Close the workbench, to give its memory and graphics memory back to the user. Refused while it "
         "runs a job (maybe another session's). It also closes by itself after 15 idle minutes.", {"version": VERSION}),
    tool("c4d_status", "Which workbenches and open Cinema 4Ds are there, and what they are doing."),
    tool("c4d_cancel", "Interrupt the script or render that is running.", {"version": VERSION, "live": LIVE}),
]

_out = threading.Lock()
_turn = threading.Lock()   # one call at a time goes to Cinema 4D, so that a cancel reaches the right one
_calls = {}                # request id -> {"cancel": [c4d commands that interrupt it], "started", "cancelled"}
_calls_lock = threading.Lock()


def send(message):
    data = (json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8")
    with _out:
        try:
            sys.stdout.buffer.write(data)
            sys.stdout.buffer.flush()
        except (OSError, ValueError):
            pass            # the client has gone; nobody is left to tell


def cli(args, version=None, live=False, stdin=None, timeout=None):
    """Run the c4d command; returns (exit code, text)."""
    command = [sys.executable, CLI] + (["-V", version] if version else []) + (["--live"] if live else []) + args
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    try:
        p = subprocess.run(command, input=(stdin or "").encode("utf-8"), capture_output=True, env=env,
                           timeout=timeout, creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired:
        return 124, "no answer in %d s" % timeout
    text = p.stdout.decode("utf-8", "replace")
    err = p.stderr.decode("utf-8", "replace")
    if err.strip():
        text = (text.rstrip("\n") + "\n" if text.strip() else "") + err
    return p.returncode, text.rstrip("\n")


def picture_file(given, prefix):
    if given:
        return os.path.abspath(given)
    os.makedirs(PICTURES, exist_ok=True)
    return os.path.join(PICTURES, "%s-%s-%s.png" % (prefix, time.strftime("%Y%m%d-%H%M%S"), uuid.uuid4().hex[:6]))


def call(name, a):
    """One tool call; returns MCP content and whether it failed."""
    version, live = a.get("version"), bool(a.get("live"))
    picture = None
    if name == "c4d_run":
        args = ["run"]
        if a.get("timeout"):
            args += ["-t", str(a["timeout"])]
        if a.get("note"):
            args += ["--note", a["note"]]
        if a.get("edit"):
            args.append("--edit")
        code, text = cli(args + ["-"], version, live, stdin=a.get("code", ""))
    elif name == "c4d_scene":
        code, text = cli(["scene"], version, live)
    elif name == "c4d_describe":
        # "--find=" and "--": a name such as "---LIGHTS---" must not be taken for an option
        code, text = cli(["describe"] + (["--find=" + a["find"]] if a.get("find") else []) + ["--", a["name"]], version, live)
    elif name == "c4d_types":
        code, text = cli(["types"] + (["--find=" + a["find"]] if a.get("find") else []), version)
    elif name in ("c4d_shot", "c4d_render"):
        kind = name[4:]
        picture = picture_file(a.get("file"), kind)
        args = [kind, picture] + (["--size", a["size"]] if a.get("size") else [])
        if kind == "render":
            for key in ("samples", "engine"):
                if a.get(key):
                    args += ["--" + key, str(a[key])]
            if a.get("timeout"):
                args += ["-t", str(a["timeout"])]
        code, text = cli(args, version, live)
    elif name == "c4d_pull":
        code, text = cli(["pull"], version)
    elif name in ("c4d_open", "c4d_save"):
        code, text = cli([name[4:], "--", a["file"]], version)
    elif name in ("c4d_reset", "c4d_status", "c4d_cancel", "c4d_stop"):
        code, text = cli([name[4:]], version, live and name == "c4d_cancel")
    else:
        return [{"type": "text", "text": "unknown tool %s" % name}], True
    meaning = {1: "error", 3: "refused: the user has not allowed edits in the C4D Bridge panel",
               124: "timed out and interrupted", 125: "stuck in a call that cannot be interrupted"}.get(code)
    if code:
        text = (text + "\n" if text else "") + "[exit code %d%s]" % (code, ": " + meaning if meaning else "")
    content = [{"type": "text", "text": text or "(done, nothing printed)"}]
    if picture and code == 0 and os.path.isfile(picture):
        kind = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}.get(os.path.splitext(picture)[1].lower())
        if kind and os.path.getsize(picture) <= MAX_INLINE:
            with open(picture, "rb") as f:
                content.append({"type": "image", "data": base64.b64encode(f.read()).decode("ascii"), "mimeType": kind})
    return content, code != 0


def cancel_commands(name, a):
    """The c4d commands that interrupt this call while it runs."""
    version, live = a.get("version"), bool(a.get("live"))
    if name == "c4d_render" and live:
        # the render itself runs in the workbench of the open Cinema 4D's version
        return [(["cancel"], v, False) for v in ([version] if version else ["2024", "2025", "2026", "2027"])]
    return [(["cancel"], version, live)]


def handle_call(rid, name, a):
    state = _calls[rid]
    queued = name not in ("c4d_status", "c4d_cancel")    # these two must get through while something runs
    try:
        while queued and not _turn.acquire(timeout=0.2):
            if state["cancelled"]:      # given up while waiting: answer now, not after the one before it
                queued = False
        with _calls_lock:
            skip = state["cancelled"]
            state["started"] = True
        if skip:
            content, failed = [{"type": "text", "text": "cancelled before it started"}], True
        else:
            content, failed = call(name, a)
    except Exception as e:    # a bad argument must not end the server
        content, failed = [{"type": "text", "text": "%s: %s" % (type(e).__name__, e)}], True
    finally:
        if queued:
            _turn.release()
        with _calls_lock:
            _calls.pop(rid, None)
    send({"jsonrpc": "2.0", "id": rid, "result": {"content": content, "isError": failed}})


def cancel(rid):
    with _calls_lock:
        state = _calls.get(rid)
        if not state:
            return
        state["cancelled"] = True
        running = state["started"]
    if running:
        for args, version, live in state["cancel"]:
            cli(args, version, live, timeout=60)


def main():
    for line in sys.stdin.buffer:
        try:
            message = json.loads(line.decode("utf-8"))
        except ValueError:
            continue
        if not isinstance(message, dict):
            continue
        method, rid = message.get("method"), message.get("id")
        if method == "notifications/cancelled":
            threading.Thread(target=cancel, args=((message.get("params") or {}).get("requestId"),), daemon=True).start()
            continue
        if rid is None:
            continue          # other notifications need no answer
        if method == "initialize":
            asked = (message.get("params") or {}).get("protocolVersion") or "2025-06-18"
            send({"jsonrpc": "2.0", "id": rid, "result": {
                "protocolVersion": asked, "capabilities": {"tools": {}},
                "serverInfo": {"name": "c4d-bridge", "version": "1.0"}, "instructions": INSTRUCTIONS}})
        elif method == "tools/list":
            send({"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            params = message.get("params") or {}
            name, a = params.get("name"), params.get("arguments") or {}
            with _calls_lock:
                _calls[rid] = {"cancel": cancel_commands(name, a), "started": False, "cancelled": False}
            threading.Thread(target=handle_call, args=(rid, name, a), daemon=True).start()
        elif method == "ping":
            send({"jsonrpc": "2.0", "id": rid, "result": {}})
        else:
            send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "unknown method %s" % method}})


    # the client has gone: interrupt what is still running in Cinema 4D, then end
    for rid in list(_calls):
        cancel(rid)


if __name__ == "__main__":
    main()
