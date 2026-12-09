# c4d-bridge

A bridge that lets Claude operate Cinema 4D quickly: a receiver plugin inside C4D plus a `c4d` command-line client. Plan, measured facts and open risks are in `开发方案.md`; read it before working and keep it current.

Using it: `c4d run script.py`, `c4d run -c "code"` or `c4d run -` (stdin) executes Python in a background Cinema 4D ("workbench") that starts by itself and keeps its state between calls; `-V 2026` before the command picks the version. To look at the result: `c4d scene`, `c4d shot out.png` (viewport, instant), `c4d render out.png --size 1280x720` (Octane), `c4d describe NAME --find text` (parameter ids); the same are available inside scripts as `bridge.*`. Details and exit codes are in section 2 of the plan. After changing the plugin, `c4d restart`; after any change, `python dev\test_workbench.py` and `python dev\test_tools.py` must pass for both `2025` and `2026`.

- Only stop a Cinema 4D process this project started itself (pid plus creation time, as `cli\c4d_cli.py` does). Never act on a C4D found by window title or process name.
- The user's own running C4D may only be reached through the live mode this project builds, and only changed when they have switched on "allow edits".
- `c4dpy` does not work on this machine (2025: licence prompt, 2026: crash). Use `Cinema 4D.exe -nogui`.
- Anything that shows a window or uses the mouse follows the user's Foreground Use rule.
- Plugin and client use the Python standard library only.
