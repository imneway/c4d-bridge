"""The parts of the receiver that only exist in live mode: inside the user's own Cinema 4D,
which has a window and a person working in it.

- Pump hands the jobs that arrive on the network thread over to the main thread.
- Panel is the small window with the "allow edits" switch and the list of what was done.

The rules of live mode are kept in c4dbridge.pyp (`_run_live`); this file is only the
plumbing and the window.
"""
import os
import c4d
from c4d import gui, plugins

# Maxon "testing only" numbers; a number of our own has to be requested from Maxon before
# this is given to anybody else. gsg-asset-browser uses 1000008 and 1000009.
PUMP_ID = 1000006
PANEL_ID = 1000007

CHECK_ALLOW = 1001
TEXT_LOG = 1002
BUTTON_BACKUPS = 1003
LINES = 30
EMPTY = "Claude 查看或修改这个场景时，会一条条记在这里。"

host = {}      # filled in by c4dbridge.pyp: "drain" (run waiting jobs), "allowed" (is the switch
               # on), "allow" (set the switch), "log" (list of lines for the panel),
               # "backups" (the folder with the copies saved before each change)
_panel = None


class Pump(plugins.MessageData):
    """Runs waiting jobs on the main thread: at once when the network thread asks for it
    with SpecialEventAdd, and from a timer in case such a request got lost."""

    def GetTimer(self):
        return 250

    def CoreMessage(self, id, bc):
        if id in (PUMP_ID, c4d.MSG_TIMER):
            host["drain"]()
        return True


def wake():
    """Called from the network thread when a job is waiting."""
    c4d.SpecialEventAdd(PUMP_ID)


class Panel(gui.GeDialog):
    def CreateLayout(self):
        self.SetTitle("Claude Bridge")
        self.GroupBegin(0, c4d.BFH_SCALEFIT | c4d.BFV_SCALEFIT, cols=1)
        self.GroupBorderSpace(10, 10, 10, 10)
        self.GroupSpace(0, 8)
        self.AddCheckbox(CHECK_ALLOW, c4d.BFH_LEFT, 0, 0, "允许 Claude 修改这个场景")
        self.AddMultiLineEditText(TEXT_LOG, c4d.BFH_SCALEFIT | c4d.BFV_SCALEFIT, 320, 120,
                                  c4d.DR_MULTILINE_READONLY | c4d.DR_MULTILINE_WORDWRAP)
        self.AddButton(BUTTON_BACKUPS, c4d.BFH_LEFT, 0, 0, "打开修改前的备份")
        self.GroupEnd()
        return True

    def InitValues(self):
        self.Refresh()
        self.SetTimer(500)
        return True

    def Refresh(self):
        self.SetBool(CHECK_ALLOW, host["allowed"]())
        text = "\n".join(reversed(host["log"]()[-LINES:])) or EMPTY   # newest first
        if text != self.GetString(TEXT_LOG):
            self.SetString(TEXT_LOG, text)

    def Timer(self, msg):
        self.Refresh()

    def Command(self, id, msg):
        if id == CHECK_ALLOW:
            host["allow"](self.GetBool(CHECK_ALLOW))
            self.Refresh()
        elif id == BUTTON_BACKUPS:
            folder = host["backups"]()
            os.makedirs(folder, exist_ok=True)
            c4d.storage.ShowInFinder(folder, True)
        return True

    def DestroyWindow(self):
        # the switch is never on without being visible
        host["allow"](False)


class OpenPanel(plugins.CommandData):
    def Execute(self, doc):
        global _panel
        if _panel is None:
            _panel = Panel()
        return _panel.Open(c4d.DLG_TYPE_ASYNC, PANEL_ID, defaultw=360, defaulth=220)

    def RestoreLayout(self, sec_ref):
        global _panel
        if _panel is None:
            _panel = Panel()
        return _panel.Restore(PANEL_ID, sec_ref)


def register():
    plugins.RegisterMessagePlugin(PUMP_ID, "Claude Bridge", 0, Pump())
    plugins.RegisterCommandPlugin(PANEL_ID, "Claude Bridge", 0, None, "Claude 能否修改场景，以及它做过什么", OpenPanel())
