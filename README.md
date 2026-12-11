# c4d-bridge

Lets an AI agent (Claude Code, or any MCP client) drive Cinema 4D quickly on Windows.

- **Workbench**: a background Cinema 4D without a window starts on the first call and keeps its scene between calls; a script runs in about 0.1 s instead of the 10+ s of starting `c4dpy` each time.
- **Live mode**: reads the Cinema 4D you have open. It changes your scene only after you turn on the switch in the C4D Bridge panel; every change is one Ctrl+Z and a backup is saved first.
- **Octane helpers**: renders with a chosen size and sample count, ready-made materials, lights, environment and camera.
- **MCP server** with the same tools; pictures come back inline.

Status: personal tool, made public as is. Tested on Windows 11 with Cinema 4D 2025 and 2026 and Octane 2027.1. macOS is not supported yet. Uses the Python standard library only.

## Setup

1. Python 3.9+ on PATH. Cinema 4D is found in `Program Files`; for another place set `C4D_BRIDGE_C4D_2026=<path of Cinema 4D.exe>`.
2. Put `cli` on PATH (or call `python cli\c4d_cli.py`).
3. MCP: `claude mcp add c4d --scope user -- python <this folder>\mcp\c4d_mcp.py`
4. Live mode: `c4d -V 2026 install`, then restart Cinema 4D and open Extensions > C4D Bridge.

## Use

```
c4d run -c "print(doc.GetFirstObject())"     # Python in the workbench (c4d, doc, bridge ready)
c4d scene                                    # what is in the scene
c4d shot out.png                             # quick viewport picture
c4d render out.png --size 1280x720 --samples 64
c4d --live scene                             # the Cinema 4D you have open
c4d --live run --edit --note "what changes" script.py
```

`-V 2026` before the command picks the version (default: the newest installed). Helpers available in scripts are listed at the top of `plugin\c4dbridge\bridge.py`. Design notes (in Chinese): `开发方案.md`.

Note: the plugin uses Maxon's test plugin ids (1000006, 1000007); they may clash with other plugins under development.

The menu icon is Lucide's "workflow" icon (ISC License, see `plugin\c4dbridge\res\LICENSE-lucide.txt`).
