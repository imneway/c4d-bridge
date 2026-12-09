"""The `c4d` command as an MCP server, so that an agent gets it as ready-made tools and sees
pictures directly. Each tool call runs `cli\\c4d_cli.py` once; nothing else is kept here.

Register it (once):  claude mcp add c4d --scope user -- python D:\\Dev\\Projects\\c4d-bridge\\mcp\\c4d_mcp.py
Standard library only. Speaks MCP over standard input/output, one JSON message per line.
"""
import base64
import json
import os
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
CLI = os.path.join(os.path.dirname(HERE), "cli", "c4d_cli.py")
PICTURES = os.path.join(os.environ.get("LOCALAPPDATA", HERE), "c4d-bridge", "pictures")
MAX_INLINE = 3_500_000      # bytes; larger pictures are only named, not sent along
NO_WINDOW = 0x08000000

INSTRUCTIONS = """Cinema 4D through c4d-bridge. A background Cinema 4D ("workbench", no window) starts by itself on the first call (about 12 s) and keeps its scene and variables between calls; version "2025" or "2026" picks which one.
- c4d_run executes Python with c4d, doc (the document) and bridge (helpers) ready. Build a whole set-up in one call. bridge.octane has ready-made Octane set-ups: material, assign, light, environment, camera, settings.
- To look: c4d_scene (summary), c4d_shot (quick grey picture), c4d_render (Octane), c4d_describe NAME (parameter ids; "type:ID" for a type not in the scene), c4d_types (type ids).
- live=true talks to the Cinema 4D the user has open (only after `c4d install` and a restart). Scripts there get a copy of the open scene; to change the real one pass edit=true with a short Chinese note the user reads in the panel. That is refused until the user ticks "允许 Claude 修改这个场景" in the Claude Bridge panel: ask them. In edit scripts use bridge.insert(new), bridge.change(existing) before changing it, bridge.remove(x), so Ctrl+Z works. c4d_render with live=true copies the open scene into the workbench and renders it there.
- Exit codes in the results: 0 ok, 1 error, 3 refused (the user has not allowed edits), 124 timed out and interrupted, 125 stuck in a call that cannot be interrupted (wait, or c4d_status)."""

VERSION = {"type": "string", "enum": ["2025", "2026"], "description": "Cinema 4D version; without it the running workbench, else 2025"}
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
          "note": {"type": "string", "description": "live edit only: what is being done, in Chinese, shown to the user"},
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
    tool("c4d_status", "Which workbenches and open Cinema 4Ds are there, and what they are doing."),
    tool("c4d_cancel", "Interrupt the script or render that is running.", {"version": VERSION, "live": LIVE}),
]

_out = threading.Lock()
_running = {}       # request id -> (version, live), so that a cancelled call can be interrupted


def send(message):
    data = (json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8")
    with _out:
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()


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
    return os.path.join(PICTURES, "%s-%s-%03d.png" % (prefix, time.strftime("%Y%m%d-%H%M%S"), time.time() % 1 * 1000))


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
        code, text = cli(["describe", a["name"]] + (["--find", a["find"]] if a.get("find") else []), version, live)
    elif name == "c4d_types":
        code, text = cli(["types"] + (["--find", a["find"]] if a.get("find") else []), version)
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
        code, text = cli([name[4:], a["file"]], version)
    elif name in ("c4d_reset", "c4d_status", "c4d_cancel"):
        code, text = cli([name[4:]], version, live and name == "c4d_cancel")
    else:
        return [{"type": "text", "text": "unknown tool %s" % name}], True
    meaning = {1: "error", 3: "refused: the user has not allowed edits in the Claude Bridge panel",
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


def handle_call(message):
    params = message.get("params") or {}
    rid = message["id"]
    a = params.get("arguments") or {}
    _running[rid] = (a.get("version"), bool(a.get("live")))
    try:
        content, failed = call(params.get("name"), a)
        send({"jsonrpc": "2.0", "id": rid, "result": {"content": content, "isError": failed}})
    except Exception as e:    # a bad argument must not end the server
        send({"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": "%s: %s" % (type(e).__name__, e)}], "isError": True}})
    finally:
        _running.pop(rid, None)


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
            target = _running.get((message.get("params") or {}).get("requestId"))
            if target:
                threading.Thread(target=cli, args=(["cancel"], target[0], target[1]), daemon=True).start()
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
            threading.Thread(target=handle_call, args=(message,)).start()   # not daemon: a call still running is finished at the end
        elif method == "ping":
            send({"jsonrpc": "2.0", "id": rid, "result": {}})
        else:
            send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "unknown method %s" % method}})


if __name__ == "__main__":
    main()
