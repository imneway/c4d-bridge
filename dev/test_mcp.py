"""Checks of the MCP server (mcp\\c4d_mcp.py) against the workbench: python dev\\test_mcp.py [2025|2026]"""
import base64
import json
import os
import subprocess
import sys
import time

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
os.environ["C4D_BRIDGE_NAME"] = "test"   # a workbench of its own: never stop the one other sessions use

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.join(os.path.dirname(HERE), "mcp", "c4d_mcp.py")
OUT = os.path.join(HERE, "out")
VERSION = ([a for a in sys.argv[1:] if not a.startswith("-")] or ["2025"])[0]
failed = []


def check(name, ok, detail=""):
    print("%s  %s   %s" % ("PASS" if ok else "FAIL", name, detail))
    if not ok:
        failed.append(name)


# the test workbench goes away by itself 10 minutes after the test
subprocess.run([sys.executable, os.path.join(os.path.dirname(HERE), "cli", "c4d_cli.py"), "-V", VERSION, "start", "--idle", "10"], capture_output=True)
server = subprocess.Popen([sys.executable, SERVER], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
counter = [0]
answers = {}


def post(method, params=None):
    counter[0] += 1
    server.stdin.write((json.dumps({"jsonrpc": "2.0", "id": counter[0], "method": method, "params": params or {}}) + "\n").encode())
    server.stdin.flush()
    return counter[0]


def answer(rid):
    while rid not in answers:
        message = json.loads(server.stdout.readline())
        answers[message.get("id")] = message
    return answers.pop(rid)


def ask(method, params=None):
    return answer(post(method, params))


def cancel(rid):
    server.stdin.write((json.dumps({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": rid}}) + "\n").encode())
    server.stdin.flush()


def tool(tool_name, **arguments):
    t = time.time()
    r = ask("tools/call", {"name": tool_name, "arguments": dict(arguments, version=VERSION)})["result"]
    text = "\n".join(c["text"] for c in r["content"] if c["type"] == "text")
    images = [c for c in r["content"] if c["type"] == "image"]
    return r["isError"], text, images, time.time() - t


try:
    r = ask("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}})
    server.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
    check("it introduces itself, with instructions for the agent",
          r["result"]["protocolVersion"] == "2025-06-18" and "bridge.octane" in r["result"]["instructions"])
    names = [t["name"] for t in ask("tools/list")["result"]["tools"]]
    check("it lists the tools", {"c4d_run", "c4d_scene", "c4d_shot", "c4d_render", "c4d_describe", "c4d_types"} <= set(names), ", ".join(names))

    tool("c4d_reset")
    code = '''
o = bridge.octane
ball = c4d.BaseObject(c4d.Osphere); ball.SetName("Ball"); doc.InsertObject(ball)
o.assign(ball, o.material("Red", color=(0.8, 0.1, 0.1)))
o.light("Key", pos=(300, 400, -300), target=(0, 0, 0), power=15)
o.camera(pos=(0, 100, -600), target=(0, 0, 0))
print("built", len(doc.GetObjects()))
'''
    bad, text, _, s = tool("c4d_run", code=code)
    check("c4d_run runs code given as text, quotes and all, and returns what it printed", not bad and "built 3" in text, "%.1fs %s" % (s, text[-200:]))
    bad, text, _, _ = tool("c4d_scene")
    check("c4d_scene", not bad and "Ball [Sphere]" in text and "Material:Red" in text, text[-200:])
    bad, text, _, _ = tool("c4d_describe", name="Key:Octane Light", find="power")
    check("c4d_describe", not bad and "1151" in text, text[-200:])
    bad, text, _, _ = tool("c4d_types", find="octane light")
    check("c4d_types", not bad and "1029526" in text, text[-200:])
    bad, text, images, s = tool("c4d_shot", size="480x270")
    data = base64.b64decode(images[0]["data"]) if images else b""
    check("c4d_shot returns the picture itself", not bad and data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) > 3000, "%.1fs %d bytes  %s" % (s, len(data), text[-120:]))
    file = os.path.join(OUT, "mcp_render_%s.png" % VERSION)
    bad, text, images, s = tool("c4d_render", size="480x270", samples=50, file=file)
    check("c4d_render returns the Octane picture and writes it where asked", not bad and images and os.path.exists(file), "%.1fs  %s" % (s, text[-120:]))
    bad, text, _, _ = tool("c4d_run", code="raise ValueError('on purpose')")
    check("an error comes back as an error, with its message and exit code", bad and "on purpose" in text and "[exit code 1" in text, text[-160:])
    # Only when no Cinema 4D of this version is open: this test must never reach the user's.
    listed = subprocess.run([sys.executable, os.path.join(os.path.dirname(HERE), "cli", "c4d_cli.py"), "status"],
                            capture_output=True, encoding="utf-8").stdout
    if "live %s" % VERSION not in listed:
        bad, text, _, _ = tool("c4d_scene", live=True)
        check("live without an open Cinema 4D says so instead of hanging", bad and "no open Cinema 4D" in text, text[-160:])
    bad, text, _, _ = tool("c4d_run", code="n = doc.InsertObject(c4d.BaseObject(c4d.Onull)); doc.GetFirstObject().SetName('---LIGHTS---')")
    bad, text, _, _ = tool("c4d_describe", name="---LIGHTS---", find="-")
    check("names and search words that start with a dash are not taken for options", not bad and "---LIGHTS---" in text, text[-160:])

    slow = post("tools/call", {"name": "c4d_run", "arguments": {"code": "import time\nfor i in range(60): time.sleep(0.5)\nprint('slow finished')", "version": VERSION}})
    time.sleep(1.5)
    queued = post("tools/call", {"name": "c4d_run", "arguments": {"code": "print('queued ran')", "version": VERSION}})
    time.sleep(0.5)
    cancel(queued)
    q = answer(queued)["result"]
    t = time.time()
    cancel(slow)
    r = answer(slow)["result"]
    text = r["content"][0]["text"]
    check("cancelling a waiting call drops it and leaves the running one alone; cancelling the running one interrupts it",
          "cancelled before it started" in q["content"][0]["text"] and r["isError"] and "cancelled" in text and "slow finished" not in text and time.time() - t < 10,
          "%.1fs  %s" % (time.time() - t, text[-120:]))

    bad, text, _, _ = tool("c4d_stop")
    check("c4d_stop closes the workbench", not bad and "stopped" in text, text[-160:])

    r = ask("no/such/method")
    check("an unknown request gets an error answer", "error" in r)
finally:
    server.stdin.close()
    try:
        server.wait(30)
    except subprocess.TimeoutExpired:
        server.kill()

print("\n%s mcp: %s" % (VERSION, "ALL PASSED" if not failed else "FAILED: " + "; ".join(failed)))
sys.exit(1 if failed else 0)
