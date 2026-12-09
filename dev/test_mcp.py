"""Checks of the MCP server (mcp\\c4d_mcp.py) against the workbench: python dev\\test_mcp.py [2025|2026]"""
import base64
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.join(os.path.dirname(HERE), "mcp", "c4d_mcp.py")
OUT = os.path.join(HERE, "out")
VERSION = ([a for a in sys.argv[1:] if not a.startswith("-")] or ["2025"])[0]
failed = []


def check(name, ok, detail=""):
    print("%s  %s   %s" % ("PASS" if ok else "FAIL", name, detail))
    if not ok:
        failed.append(name)


server = subprocess.Popen([sys.executable, SERVER], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
counter = [0]


def ask(method, params=None, wait=600):
    counter[0] += 1
    server.stdin.write((json.dumps({"jsonrpc": "2.0", "id": counter[0], "method": method, "params": params or {}}) + "\n").encode())
    server.stdin.flush()
    while True:
        message = json.loads(server.stdout.readline())
        if message.get("id") == counter[0]:
            return message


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
    bad, text, _, _ = tool("c4d_run", code="print(1)", live=True, edit=True, note="测试")
    check("live without an open Cinema 4D says so instead of hanging", bad, text[-160:])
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
