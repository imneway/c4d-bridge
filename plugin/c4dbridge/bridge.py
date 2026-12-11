"""Helpers for scripts run through c4d-bridge. Inside a script they are available as `bridge`:

    print(bridge.scene())                     what is in the document
    bridge.render(r"D:\\out\\a.png")             Octane render of the active document
    bridge.shot(r"D:\\out\\a.png")               quick picture to check layout and framing
    print(bridge.describe(bridge.find("Cube")))   every parameter of something, with its id
    print(bridge.types("octane"))             the type ids of everything Octane adds
    bridge.octane.material(...), .light(...), .environment(...), .camera(...), .settings(...)
                                              ready-made Octane set-ups, see bridge_octane.py

The `c4d scene`, `c4d render`, `c4d shot`, `c4d describe`, `c4d open` and `c4d save`
commands are thin wrappers around these.

For changes that the user should be able to take back with Ctrl+Z (live mode, `--edit`):

    bridge.insert(obj)            put a new object or material into the document
    bridge.change(obj)            call this BEFORE changing something that exists
    bridge.remove(obj)            take something out of the document

Live mode without `--edit` only protects the open document. Anything else that changes
something (writing or deleting files, Cinema 4D's preferences, other documents) counts as an
edit all the same: send it with `--edit` and a note. The one exception, agreed with the user,
is the Render Queue, which the queue helpers below may use at any time:

    print(bridge.queue())                     what is in the Render Queue
    bridge.queue_add(r"D:\\x.c4d", take="Neo")   add a file, optionally one of its takes
    bridge.queue_start() / queue_stop()       start or stop rendering the queue
    bridge.queue_remove(i)                    take job i out of the queue
"""
import os
import time
import c4d

OCTANE = 1029525
ENGINES = {"octane": OCTANE, "viewport": c4d.RDATA_RENDERENGINE_PREVIEWHARDWARE,
           "standard": c4d.RDATA_RENDERENGINE_STANDARD}
ENGINE_NAMES = {OCTANE: "Octane", c4d.RDATA_RENDERENGINE_PREVIEWHARDWARE: "Viewport Renderer",
                c4d.RDATA_RENDERENGINE_STANDARD: "Standard", c4d.RDATA_RENDERENGINE_PHYSICAL: "Physical",
                1036219: "Redshift"}
# Without a window, the viewport renderer of Cinema 4D 2026 crashes on the second to fifth
# picture of any scene that has a camera or a light in it (access violation inside
# c4d_simulation, once a document it has drawn is freed). 2025 is fine: 36 in a row.
# So from 2026 on the quick picture comes from the standard renderer instead.
VIEWPORT_WORKS = c4d.GetC4DVersion() < 2026000
FORMATS = {".png": c4d.FILTER_PNG, ".jpg": c4d.FILTER_JPG, ".jpeg": c4d.FILTER_JPG, ".tif": c4d.FILTER_TIF}

# filled in by the receiver plugin: lets a render see a cancel and report its progress
# Set by the receiver. "doc": the document the running script was given, when that is not
# the open one (live mode hands scripts a copy); the helpers below then work on it too.
_host = {"cancel": lambda: False, "progress": lambda fraction: None, "live": False, "doc": None,
         "note": lambda text: None}   # note: a line for the panel of the user's Cinema 4D


def _doc(doc):
    return doc or _host["doc"] or c4d.documents.GetActiveDocument()


def walk(node, depth=0):
    """Every object (or shader, tag...) from `node` on, with its children: (node, depth)."""
    while node:
        yield node, depth
        for x in walk(node.GetDown(), depth + 1):
            yield x
        node = node.GetNext()


def _num(x):
    if abs(x) >= 1e7:
        return "%g" % x
    text = ("%.2f" % x).rstrip("0").rstrip(".")
    return "0" if text == "-0" else text


def _vec(v):
    return "(%s, %s, %s)" % (_num(v.x), _num(v.y), _num(v.z))


def _cycle(node, pid):
    """The choices of a drop-down parameter as {value: name}."""
    for bc, did, grp in node.GetDescription(c4d.DESCFLAGS_DESC_NONE):
        if did[0].id == pid:
            return dict((i, v) for i, v in bc[c4d.DESC_CYCLE]) if bc[c4d.DESC_CYCLE] else {}
    return {}


def videopost(rd, kind=OCTANE, create=False):
    """The Octane (or other) settings attached to a render setting."""
    vp = rd.GetFirstVideoPost()
    while vp:
        if vp.GetType() == kind:
            return vp
        vp = vp.GetNext()
    if create:
        vp = c4d.documents.BaseVideoPost(kind)
        rd.InsertVideoPost(vp)
    return vp


# ---------------------------------------------------------------- looking
def scene(doc=None, limit=200):
    """A text summary of the document: render settings, camera, object tree, materials."""
    doc = _doc(doc)
    out = []
    name = doc.GetDocumentName()
    where = os.path.join(doc.GetDocumentPath(), name) if doc.GetDocumentPath() else name + " (never saved)"
    out.append("document: %s | frame %d, %d fps" % (where, doc.GetTime().GetFrame(doc.GetFps()), doc.GetFps()))

    rd = doc.GetActiveRenderData()
    engine = rd[c4d.RDATA_RENDERENGINE]
    line = "render: %s, %dx%d, setting \"%s\"" % (ENGINE_NAMES.get(engine, "engine %s" % engine),
                                                  rd[c4d.RDATA_XRES], rd[c4d.RDATA_YRES], rd.GetName())
    vp = videopost(rd)
    if vp is not None:
        line += " | Octane kernel: %s" % _cycle(vp, 3001).get(vp[3001], vp[3001])
    elif engine == OCTANE:
        line += " | no Octane settings attached"
    out.append(line)

    bd = doc.GetRenderBaseDraw()
    cam = bd.GetSceneCamera(doc) if bd else None
    out.append("camera: %s" % ("%s at %s" % (cam.GetName(), _vec(cam.GetMg().off)) if cam else "editor camera (no camera object in use)"))

    objects = list(walk(doc.GetFirstObject()))
    out.append("objects: %d" % len(objects))
    active = set(id(o) for o in doc.GetActiveObjects(c4d.GETACTIVEOBJECTFLAGS_CHILDREN))
    for obj, depth in objects[:limit]:
        bits = ["%s%s [%s]" % ("  " * (depth + 1), obj.GetName(), obj.GetTypeName())]
        pos, rot, scale = obj.GetRelPos(), obj.GetRelRot(), obj.GetRelScale()
        if pos != c4d.Vector():
            bits.append("pos " + _vec(pos))
        if rot != c4d.Vector():
            bits.append("rot " + _vec(c4d.Vector(c4d.utils.RadToDeg(rot.x), c4d.utils.RadToDeg(rot.y), c4d.utils.RadToDeg(rot.z))) + " deg")
        if scale != c4d.Vector(1):
            bits.append("scale " + _vec(scale))
        if obj.IsInstanceOf(c4d.Opoint):
            bits.append("%d points" % obj.GetPointCount())
        if obj[c4d.ID_BASEOBJECT_VISIBILITY_RENDER] == 1:
            bits.append("hidden in render")
        if obj[c4d.ID_BASEOBJECT_VISIBILITY_EDITOR] == 1:
            bits.append("hidden in viewport")
        tags = []
        for tag in obj.GetTags():
            if tag.GetType() == c4d.Ttexture:
                mat = tag[c4d.TEXTURETAG_MATERIAL]
                tags.append("Material:%s" % (mat.GetName() if mat else "none"))
            else:
                tags.append(tag.GetTypeName())
        if tags:
            bits.append("tags: " + ", ".join(tags))
        if id(obj) in active or obj.GetBit(c4d.BIT_ACTIVE):
            bits.append("SELECTED")
        out.append("  ".join(bits))
    if len(objects) > limit:
        out.append("  ... and %d more (bridge.scene(limit=N) shows more)" % (len(objects) - limit))

    mats = doc.GetMaterials()
    out.append("materials: %d" % len(mats))
    users = [[] for mat in mats]   # by position, not by name: two materials can share a name
    for obj, depth in objects:
        for tag in obj.GetTags():
            if tag.GetType() == c4d.Ttexture and tag[c4d.TEXTURETAG_MATERIAL] in mats:
                users[mats.index(tag[c4d.TEXTURETAG_MATERIAL])].append(obj.GetName())
    for mat, used in list(zip(mats, users))[:limit]:
        out.append("  %s [%s]%s" % (mat.GetName(), mat.GetTypeName(),
                                    "  on: " + ", ".join(used[:6]) + (" ..." if len(used) > 6 else "") if used else "  (not used)"))
    return "\n".join(out)


def shaders(node):
    """All shaders inside a material (or tag, or shader), as a flat list in tree order."""
    return [sh for sh, depth in walk(node.GetFirstShader())]


TYPES = (("object", c4d.PLUGINTYPE_OBJECT, c4d.BaseObject), ("tag", c4d.PLUGINTYPE_TAG, c4d.BaseTag),
         ("material", c4d.PLUGINTYPE_MATERIAL, c4d.BaseMaterial), ("shader", c4d.PLUGINTYPE_SHADER, c4d.BaseShader),
         ("videopost", c4d.PLUGINTYPE_VIDEOPOST, c4d.documents.BaseVideoPost))


def types(find=None):
    """Every kind of object, tag, material, shader and render effect this Cinema 4D has, one
    per line: type id, kind, name, and the plugin file it comes from (so find="octane" gives
    everything Octane adds). `find` keeps only the lines containing that text."""
    rows = []
    for kind, flag, make in TYPES:
        for p in c4d.plugins.FilterPluginList(flag, True):
            source = os.path.splitext(os.path.basename(p.GetFilename() or ""))[0]
            rows.append("%-10d %-10s %-40s %s" % (p.GetID(), kind, p.GetName(), source))
    if find:
        rows = [r for r in rows if find.lower() in r.lower()]
    return "\n".join(sorted(rows, key=lambda r: (r[11:21], r[22:].lower())))


def new(type_id):
    """A fresh thing of a type id from types(), not yet in any document: to look at its
    parameters with describe(), or to insert."""
    for kind, flag, make in TYPES:
        if c4d.plugins.FindPlugin(type_id, flag):
            return make(type_id)
    raise ValueError("no object, tag, material, shader or videopost has the type id %r" % (type_id,))


def find(name, doc=None):
    """Something in the document by name: an object, a material, "Object:Tag" for a tag,
    or one of "render" (active render setting), "octane" (its Octane settings), "camera", "doc".
    "type:1029508" gives a fresh thing of that type id instead, to look at its parameters."""
    if name.startswith("type:") and name[5:].strip().isdigit():
        return new(int(name[5:]))
    doc = _doc(doc)
    if name == "doc":
        return doc
    if name == "render":
        return doc.GetActiveRenderData()
    if name == "octane":
        return videopost(doc.GetActiveRenderData())
    if name == "camera":
        bd = doc.GetRenderBaseDraw()
        return bd.GetSceneCamera(doc) if bd else None
    if ":" in name and doc.SearchObject(name) is None:
        obj_name, tag_name = name.rsplit(":", 1)
        obj = doc.SearchObject(obj_name)
        for tag in (obj.GetTags() if obj else []):
            if tag_name.lower() in tag.GetTypeName().lower() or tag_name.lower() in tag.GetName().lower():
                return tag
    return doc.SearchObject(name) or doc.SearchMaterial(name)


def describe(node, find=None):
    """Every parameter of an object, tag, material, shader or render setting: its id, its
    name in the interface, its value, and for drop-downs the choices. `find` keeps only
    the lines containing that text."""
    if node is None:
        return "nothing by that name"
    head = "%s [%s, type id %d]" % (node.GetName(), node.GetTypeName(), node.GetType())
    rows = []
    for bc, did, grp in node.GetDescription(c4d.DESCFLAGS_DESC_NONE):
        label = bc[c4d.DESC_NAME]
        levels = [did[i] for i in range(did.GetDepth())]
        if not label or not levels or levels[-1].dtype in (c4d.DTYPE_GROUP, c4d.DTYPE_SEPARATOR, c4d.DTYPE_BUTTON):
            continue
        pid = ",".join(str(level.id) for level in levels)   # user data is "700,1": node[700, 1]
        try:
            value = node[did]
        except Exception:
            value = "<not readable from Python>"
        if isinstance(value, c4d.Vector):
            text = _vec(value)
        elif isinstance(value, c4d.BaseList2D):
            text = "-> %s [%s]" % (value.GetName(), value.GetTypeName())
        elif isinstance(value, float):
            text = _num(value)
        else:
            text = repr(value) if isinstance(value, str) else str(value)
        choices = bc[c4d.DESC_CYCLE]
        if choices:
            names = [(i, v) for i, v in choices]
            text += " (%s)" % dict(names).get(value, "?")
            if len(names) <= 16:
                text += "   choices: " + ", ".join("%s=%s" % (i, v) for i, v in names)
        ident = bc[c4d.DESC_IDENT]
        rows.append("  %-6s %-34s %s%s" % (pid, label, text, "   {%s}" % ident if ident else ""))
    if find:
        rows = [r for r in rows if find.lower() in r.lower()]
    inner = shaders(node) if isinstance(node, c4d.BaseList2D) and not isinstance(node, c4d.documents.BaseDocument) else []
    tail = []
    if inner and not find:
        tail.append("shaders inside (bridge.shaders(x)[n] gives one of them):")
        tail += ["  [%d] %s%s [%s, type id %d]" % (n, "  " * depth, sh.GetName(), sh.GetTypeName(), sh.GetType())
                 for n, (sh, depth) in enumerate(walk(node.GetFirstShader()))]
    return "\n".join([head] + rows + tail)


# ---------------------------------------------------------------- pictures
class _Stopper(c4d.threading.C4DThread):
    """Does nothing; a render can be stopped by ending this thread from its progress callback."""

    def Main(self):
        while not self.TestBreak():
            time.sleep(0.05)


def render(path, size=None, samples=None, engine="octane", doc=None):
    """Render the document to a picture file (.png, .jpg or .tif).

    size     (width, height); default: what the document's render setting says
    samples  Octane "Max. samples"; default: what the document says. Use a low number
             (32 to 128) for checks: without it Octane may go up to thousands of samples
    engine   "octane", "standard", or "viewport": the quick picture that shot() takes

    The document's own render settings are left as they were. Can be cancelled while it
    runs (`c4d cancel`, or the time limit of `c4d render -t`). Returns a dict with the
    path, the size and the seconds it took."""
    doc = _doc(doc)
    fmt = FORMATS.get(os.path.splitext(path)[1].lower())
    if fmt is None:
        raise ValueError("unsupported picture type %r; use .png, .jpg or .tif" % os.path.splitext(path)[1])
    if _host["live"] and engine != "viewport":
        raise RuntimeError("no rendering inside the user's Cinema 4D; copy the scene to the workbench "
                           "with `c4d pull` and render there")
    if size and (int(size[0]) < 1 or int(size[1]) < 1):
        raise ValueError("size must be (width, height), both at least 1; got %r" % (size,))
    quick = engine == "viewport"
    if quick and not VIEWPORT_WORKS:
        engine = "standard"
    stopper = _Stopper()
    state = {"stop": False, "last": 0.0}
    target, old, rd = doc, None, None

    def progress(fraction, kind):
        try:
            if _host["cancel"]():
                state["stop"] = True
            now = time.time()
            if now - state["last"] > 0.25:
                state["last"] = now
                _host["progress"](fraction)
        except KeyboardInterrupt:       # the cancel itself arriving while we are in here
            state["stop"] = True
        if state["stop"]:
            stopper.End(False)

    try:
        _host["progress"](0.0)   # from here on a cancel is ours to notice: it only sets a flag
        if quick:
            # drawn from a throw-away copy of the document, see _viewport_copy()
            target = _viewport_copy(doc)
            rd = target.GetActiveRenderData()
        else:
            # RenderDocument takes the engine's own settings from the document's current
            # render setting, so work on a copy that is made current while the render runs
            old = doc.GetActiveRenderData()
            rd = old.GetClone()
            doc.InsertRenderData(rd)
            doc.SetActiveRenderData(rd)
        rd[c4d.RDATA_RENDERENGINE] = ENGINES[engine]
        if engine == "octane":
            vp = videopost(rd, OCTANE, create=True)
            if samples:
                for bc, did, grp in vp.GetDescription(c4d.DESCFLAGS_DESC_NONE):
                    if bc[c4d.DESC_NAME] in ("Max. samples", "Max samples"):   # one per kernel
                        vp[did[0].id] = int(samples)
                # Without "Override render settings (kernel, imager, post) for final renders"
                # Octane 2027.1 takes the kernel of a final render from elsewhere and ignores
                # the samples set here: renders ran with 4000 or 5000 samples (measured
                # 2026-12-10). Only on the copy, so the document stays as it was.
                vp[1005] = True
        if size:
            rd[c4d.RDATA_LOCKRATIO] = False   # or setting the width would change the height
            rd[c4d.RDATA_XRES], rd[c4d.RDATA_YRES] = float(size[0]), float(size[1])
            rd[c4d.RDATA_FILMASPECT] = float(size[0]) / float(size[1])
        w, h = int(rd[c4d.RDATA_XRES]), int(rd[c4d.RDATA_YRES])
        bmp = c4d.bitmaps.BaseBitmap()
        if bmp.Init(w, h, 24) != c4d.IMAGERESULT_OK:
            raise MemoryError("no memory for a %dx%d picture" % (w, h))
        target.ExecutePasses(None, True, True, True, c4d.BUILDFLAGS_NONE)
        flags = c4d.RENDERFLAGS_EXTERNAL
        if quick:   # the copy made for the quick picture needs no second copy
            flags |= c4d.RENDERFLAGS_NODOCUMENTCLONE
        result = c4d.RENDERRESULT_USERBREAK
        if not _host["cancel"]():
            stopper.Start()
            t = time.time()
            result = c4d.documents.RenderDocument(target, rd.GetDataInstance(), bmp, flags, th=stopper.Get(), prog=progress)
            seconds = time.time() - t
    finally:
        stopper.End(True)   # wait for it: Cinema 4D complains when a running thread is thrown away
        if old is not None:
            doc.SetActiveRenderData(old)
            rd.Remove()
        # the copy for the quick picture is simply dropped; KillDocument on it crashes Cinema 4D 2026
        cancelled = _host["cancel"]()
        _host["progress"](None)   # from here on a cancel interrupts the script again
    if state["stop"] or cancelled or result == c4d.RENDERRESULT_USERBREAK:
        raise KeyboardInterrupt()
    if result != c4d.RENDERRESULT_OK:
        raise RuntimeError("render failed, Cinema 4D result code %s" % result)
    folder = os.path.dirname(os.path.abspath(path))
    if not os.path.isdir(folder):
        os.makedirs(folder)
    if bmp.Save(path, fmt) != c4d.IMAGERESULT_OK:
        raise IOError("could not write %s" % path)
    return {"path": path, "size": (w, h), "seconds": round(seconds, 2), "engine": engine}


def _viewport_copy(doc):
    """A copy of the document for the quick picture; the document itself is not touched.

    In the copy, materials that are not plain Cinema 4D ones are unlinked from their
    objects: without a window, an object that carries an Octane material makes the whole
    viewport picture black (log: "Redraw failed: outofmemory [c4dvp_material_emulated.cpp]"),
    and unlinking in the document itself after such a failed draw crashes Cinema 4D 2026."""
    copy = doc.GetClone(c4d.COPYFLAGS_DOCUMENT)
    for obj, depth in walk(copy.GetFirstObject()):
        for tag in obj.GetTags():
            if tag.GetType() == c4d.Ttexture:
                mat = tag[c4d.TEXTURETAG_MATERIAL]
                if mat is not None and mat.GetType() != c4d.Mmaterial:
                    tag[c4d.TEXTURETAG_MATERIAL] = None
    return copy


def shot(path, size=(960, 540), doc=None):
    """A quick picture through the camera in use, to check layout and framing.

    In Cinema 4D 2025 it is the viewport: grid, selection, handles, and helper objects
    such as splines, nulls and lights. From 2026 on it is a plain render without those
    (see VIEWPORT_WORKS). Objects with Octane materials are plain grey either way; for
    the real look use render()."""
    return render(path, size=size, engine="viewport", doc=doc)


# ---------------------------------------------------------------- files
def _not_live(what):
    if _host["live"]:
        raise RuntimeError("%s is not done inside the user's Cinema 4D; use the workbench (`c4d pull` copies the scene there)" % what)


def open(path):
    """Load a .c4d file in place of the active document (which is closed, so that copies do
    not pile up). Returns the document."""
    _not_live("opening files")
    doc = c4d.documents.LoadDocument(path, c4d.SCENEFILTER_OBJECTS | c4d.SCENEFILTER_MATERIALS)
    if doc is None:
        raise IOError("could not load %s" % path)
    old = c4d.documents.GetActiveDocument()
    c4d.documents.InsertBaseDocument(doc)
    c4d.documents.SetActiveDocument(doc)
    # an empty untitled document is closed by Cinema 4D itself when another comes in
    if old is not None and old.IsAlive() and old != doc:
        c4d.documents.KillDocument(old)
    return doc


def save(path, doc=None):
    """Save the document as a .c4d file."""
    _not_live("saving files")
    doc = _doc(doc)
    folder = os.path.dirname(os.path.abspath(path))
    if not os.path.isdir(folder):
        os.makedirs(folder)
    if not c4d.documents.SaveDocument(doc, path, c4d.SAVEDOCUMENTFLAGS_NONE, c4d.FORMAT_C4DEXPORT):
        raise IOError("could not save %s" % path)
    doc.SetDocumentPath(os.path.dirname(os.path.abspath(path)))
    doc.SetDocumentName(os.path.basename(path))
    return path


# ---------------------------------------------------------------- the user's language
_zh = []


def tr(zh, en):
    """`zh` when Cinema 4D runs in Chinese, else `en`: what the user reads follows the language
    of Cinema 4D (only Chinese and English)."""
    if not _zh:
        _zh.append(any("\u4e00" <= ch <= "\u9fff" for ch in c4d.GetObjectName(c4d.Ocube)))
    return zh if _zh[0] else en


# ---------------------------------------------------------------- Render Queue
def queue():
    """The jobs in the Render Queue, one line each: number, on/off, status, file, take,
    render setting, time."""
    br = c4d.documents.GetBatchRender()
    jobs = br.GetJsonJobs() or []
    rows = []
    for i in range(br.GetElementCount()):
        j = jobs[i] if i < len(jobs) else {}
        rows.append("%-3d %-3s %-12s %s | take %s | %s | %s %s" % (
            i, "on" if br.GetEnableElement(i) else "off", j.get("status", br.GetElementStatus(i)),
            os.path.basename(br.GetElement(i)), br.GetActiveTakeName(i) or "-", br.GetActiveRenderSettingsName(i) or "-",
            j.get("render_time", ""), j.get("message", "")))
    return "\n".join(rows) or "(the Render Queue is empty)"


def queue_add(path, take=None, enable=True):
    """Add a .c4d file to the end of the Render Queue; `take`: the name of one of its takes
    (else the file's active take). Returns the job number."""
    br = c4d.documents.GetBatchRender()
    n = br.GetElementCount()
    if not br.AddFile(path, n):
        raise IOError("could not add %s to the Render Queue" % path)
    if take is not None:
        names = br.GetAllTakeNames(n)
        if take not in names:
            br.DelFile(n)
            raise ValueError("%s has no take %r; it has %s" % (os.path.basename(path), take, names))
        br.SetActiveTakeIndex(n, names.index(take), False)
    br.EnableElement(n, bool(enable))
    _host["note"](tr("渲染队列：加入 %s%s", "Render Queue: added %s%s") % (
        os.path.basename(path), (tr("（Take %s）", " (take %s)") % take) if take else ""))
    return n


def queue_remove(index):
    br = c4d.documents.GetBatchRender()
    name = os.path.basename(br.GetElement(index))
    br.DelFile(index)
    _host["note"](tr("渲染队列：移除 %s", "Render Queue: removed %s") % name)


def queue_start():
    c4d.documents.GetBatchRender().SetRendering(c4d.BR_START)
    _host["note"](tr("渲染队列：开始渲染", "Render Queue: started"))


def queue_stop():
    c4d.documents.GetBatchRender().SetRendering(c4d.BR_STOP)
    _host["note"](tr("渲染队列：停止渲染", "Render Queue: stopped"))


# ---------------------------------------------------------------- changes that can be undone
def insert(node, parent=None, doc=None):
    """Put a new object (optionally under `parent`) or a new material into the document,
    in a way that Ctrl+Z takes back. Returns the node."""
    doc = _doc(doc)
    if isinstance(node, c4d.BaseMaterial):
        doc.InsertMaterial(node)
    else:
        doc.InsertObject(node, parent)
    doc.AddUndo(c4d.UNDOTYPE_NEWOBJ, node)
    return node


def change(node):
    """Call this BEFORE changing an object, tag, material or render setting that is already
    in the document, so that Ctrl+Z brings the old state back. Returns the node."""
    node.GetDocument().AddUndo(c4d.UNDOTYPE_CHANGE, node)
    return node


def remove(node):
    """Take an object, tag or material out of the document, in a way that Ctrl+Z takes back."""
    node.GetDocument().AddUndo(c4d.UNDOTYPE_DELETEOBJ, node)
    node.Remove()


import bridge_octane as octane   # noqa: E402  (at the end: it uses what is defined above)
