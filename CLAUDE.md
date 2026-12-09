# c4d-bridge

A bridge that lets Claude operate Cinema 4D quickly: a receiver plugin inside C4D plus a `c4d` command-line client. Plan, measured facts and open risks are in `开发方案.md`; read it before working and keep it current.

- Only stop a Cinema 4D process this project started itself (by pid). Never find C4D by window title or process name.
- The user's own running C4D may only be reached through the live mode this project builds, and only changed when they have switched on "allow edits".
- `c4dpy` does not work on this machine (2025: licence prompt, 2026: crash). Use `Cinema 4D.exe -nogui`.
- Anything that shows a window or uses the mouse follows the user's Foreground Use rule.
- Plugin and client use the Python standard library only.
