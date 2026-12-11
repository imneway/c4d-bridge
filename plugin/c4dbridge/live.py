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
from bridge import tr

# Maxon "testing only" numbers; a number of our own has to be requested from Maxon before
# this is given to anybody else. gsg-asset-browser uses 1000008 and 1000009.
PUMP_ID = 1000006
PANEL_ID = 1000007

SWITCH_ALLOW = 1001
TEXT_LOG = 1002
BUTTON_BACKUPS = 1003
LINES = 30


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


# the big "allow edits" switch
SWITCH_H = 84                      # height in the dialog's units



def switch_bitmap(w, h, on, scale=2, bg=(51, 51, 51)):
    """The switch as a picture of w x h units, drawn `scale` times as fine (for sharp edges on
    high-resolution screens): a card with a sliding toggle, and below it what it is for."""
    S = scale * 3                  # drawn three times larger again, then shrunk: smooth edges
    W, H = w * S, h * S
    cm = c4d.bitmaps.GeClipMap()
    cm.Init(W, H, 32)
    cm.BeginDraw()

    def fill(color, x1, y1, x2, y2, r):      # rectangle with round corners of radius r
        cm.SetColor(*color)
        cm.FillRect(x1 + r, y1, x2 - r, y2)
        cm.FillRect(x1, y1 + r, x2, y2 - r)
        for cx, cy in ((x1, y1), (x2 - 2 * r, y1), (x1, y2 - 2 * r), (x2 - 2 * r, y2 - 2 * r)):
            cm.FillEllipse(cx, cy, cx + 2 * r, cy + 2 * r)

    fill(bg, 0, 0, W - 1, H - 1, 0)
    card = (34, 92, 58) if on else (66, 66, 66)
    fill(card, 0, 0, W - 1, H - 1, 8 * S)
    font = c4d.bitmaps.GeClipMap.GetDefaultFont(c4d.GE_FONT_DEFAULT_SYSTEM)
    cm.SetFont(font, 14 * S)
    cm.SetColor(255, 255, 255)
    text_h = cm.TextHeight()
    th, tw, gap = 26 * S, 48 * S, 9 * S                       # the toggle, above the text
    ty = (H - th - gap - text_h) // 2
    tx = (W - tw) // 2
    fill((63, 185, 110) if on else (110, 110, 110), tx, ty, tx + tw, ty + th, th // 2)
    k = th - 6 * S                                            # its knob
    kx = tx + tw - 3 * S - k if on else tx + 3 * S
    cm.SetColor(255, 255, 255)
    cm.FillEllipse(kx, ty + 3 * S, kx + k, ty + 3 * S + k)
    cm.SetColor(*((255, 255, 255) if on else (200, 200, 200)))
    text = tr("允许 Agent 编辑场景", "Allow agent to edit scene")
    cm.TextAt((W - cm.TextWidth(text)) // 2, ty + th + gap, text)
    cm.EndDraw()
    big = cm.GetBitmap()
    small = c4d.bitmaps.BaseBitmap()
    small.Init(w * scale, h * scale, 24)
    big.ScaleIt(small, 256, True, False)
    return small


class Switch(gui.GeUserArea):
    """A large on/off switch; a click turns it over."""

    def __init__(self):
        super().__init__()
        self.on = False
        self._pic = None           # (width, on, bitmap)

    def GetMinSize(self):
        return 240, SWITCH_H

    def set(self, on):
        if on != self.on:
            self.on = on
            self.Redraw()

    def DrawMsg(self, x1, y1, x2, y2, msg):
        self.OffScreenOn()
        w, h = self.GetWidth(), self.GetHeight()
        if not self._pic or self._pic[:2] != (w, self.on):
            c = gui.GetGuiWorldColor(c4d.COLOR_BG)
            bg = (int(c.x * 255), int(c.y * 255), int(c.z * 255))
            self._pic = (w, self.on, switch_bitmap(w, h, self.on, bg=bg))
        pic = self._pic[2]
        self.DrawBitmap(pic, 0, 0, w, h, 0, 0, pic.GetBw(), pic.GetBh(), c4d.BMP_NORMALSCALED)

    def InputEvent(self, msg):
        if msg[c4d.BFM_INPUT_DEVICE] == c4d.BFM_INPUT_MOUSE and msg[c4d.BFM_INPUT_CHANNEL] == c4d.BFM_INPUT_MOUSELEFT:
            host["allow"](not host["allowed"]())
            self.set(host["allowed"]())
        return True


class Panel(gui.GeDialog):
    def __init__(self):
        super().__init__()
        self.switch = Switch()

    def CreateLayout(self):
        self.SetTitle("C4D Bridge")
        self.GroupBegin(0, c4d.BFH_SCALEFIT | c4d.BFV_SCALEFIT, cols=1)
        self.GroupBorderSpace(10, 10, 10, 10)
        self.GroupSpace(0, 8)
        self.AddUserArea(SWITCH_ALLOW, c4d.BFH_SCALEFIT, 0, SWITCH_H)
        self.AttachUserArea(self.switch, SWITCH_ALLOW)
        self.AddMultiLineEditText(TEXT_LOG, c4d.BFH_SCALEFIT | c4d.BFV_SCALEFIT, 320, 120,
                                  c4d.DR_MULTILINE_READONLY | c4d.DR_MULTILINE_WORDWRAP)
        self.AddButton(BUTTON_BACKUPS, c4d.BFH_LEFT, 0, 0, tr("打开修改前的备份", "Open backups made before edits"))
        self.GroupEnd()
        return True

    def InitValues(self):
        self.Refresh()
        self.SetTimer(500)
        return True

    def Refresh(self):
        self.switch.set(host["allowed"]())
        text = "\n".join(reversed(host["log"]()[-LINES:])) or tr(   # newest first
            "Agent 查看或修改这个场景时，会一条条记在这里。", "What agents look at or change in this scene is listed here.")
        if text != self.GetString(TEXT_LOG):
            self.SetString(TEXT_LOG, text)

    def Timer(self, msg):
        self.Refresh()

    def Command(self, id, msg):
        if id == BUTTON_BACKUPS:
            folder = host["backups"]()
            os.makedirs(folder, exist_ok=True)
            c4d.storage.ShowInFinder(folder, True)
        return True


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
    icon = c4d.bitmaps.BaseBitmap()       # res/icon.png, drawn by dev/make_icon.py
    if icon.InitWith(os.path.join(os.path.dirname(os.path.abspath(__file__)), "res", "icon.png"))[0] != c4d.IMAGERESULT_OK:
        icon = None
    plugins.RegisterMessagePlugin(PUMP_ID, "C4D Bridge", 0, Pump())
    plugins.RegisterCommandPlugin(PANEL_ID, "C4D Bridge", 0, icon, tr("Agent 能否编辑场景，以及它做过什么", "Whether agents may edit the scene, and what they did"), OpenPanel())
