"""Ready-made ways of doing the common Octane things. Inside a script: `bridge.octane`.

    o = bridge.octane
    o.settings(kernel="pathtracing", samples=400)        make the document render with Octane
    red = o.material("Red", color=(0.8, 0.1, 0.1), roughness=0.3)
    o.assign(ball, red)
    o.light("Key", pos=(300, 400, -300), target=(0, 100, 0), power=40, size=(300, 300))
    o.environment(r"D:\\hdri\\studio.exr", power=1.2, rotation=30)      or o.environment(color=(1, 1, 1))
    o.camera(pos=(0, 200, -800), target=(0, 100, 0), focal=50)

Everything goes into the document in a way Ctrl+Z takes back. The parameter ids were read
from Octane 2027.1 with `c4d describe`; if a later Octane changes one, that is the way to
find it again: `c4d types --find octane` lists the type ids, and
`c4d describe type:1029508 --find gamma` looks into one without it being in the scene.
"""
import math
import os
import c4d
import bridge

MATERIAL, IMAGE, RGB, DISPLACEMENT, BLACKBODY = 1029501, 1029508, 1029504, 1031901, 1029641
LIGHT_TAG, ENVIRONMENT_TAG, CAMERA_TAG = 1029526, 1029643, 1029524
KINDS = {"diffuse": 2510, "glossy": 2511, "specular": 2513, "metallic": 2514, "universal": 2516}
KERNELS = {"directlighting": 1, "pathtracing": 2, "pmc": 3, "photontracing": 4}
MAX_SAMPLES = {1: 3024, 2: 3063, 3: 3086, 4: 3904}    # the "Max. samples" of each kernel
COLOR_SPACES = {"data": 0, "srgb": 1, "linear": 2, "acescg": 4}


def _vector(v):
    return v if isinstance(v, c4d.Vector) else c4d.Vector(*v)


def image(owner, path, color_space="srgb"):
    """An Image Texture shader that belongs to `owner` (a material or a tag). Use "data" as
    colour space for roughness, bump, normal and displacement maps."""
    sh = c4d.BaseShader(IMAGE)
    sh[1100] = path                               # File
    sh[1118] = COLOR_SPACES[color_space]          # Color space
    owner.InsertShader(sh)
    return sh


def material(name, color=None, kind="universal", roughness=None, metallic=None, specular=None, transmission=None,
             index=None, opacity=None, emission=None, color_map=None, roughness_map=None, bump_map=None,
             normal_map=None, displacement_map=None, displacement_height=None, doc=None):
    """A new Octane material in the document.

    color           (r, g, b), 0 to 1
    roughness, metallic, specular, transmission, opacity   0 to 1 (metallic: universal only)
    index           index of refraction, e.g. 1.45 for glass
    emission        power of a glowing surface (it becomes a light)
    *_map           picture files
    displacement_height   in cm; texture displacement (in Octane 2027.1 a mesh with it
                    vanishes from the render when the scene also has a mesh without it)"""
    mat = c4d.BaseMaterial(MATERIAL)
    mat.SetName(name)
    mat[2509] = KINDS[kind]
    if color is not None:
        mat[2515] = _vector(color)
    for value, pid in ((roughness, 2532), (specular, 2523), (transmission, 2556), (opacity, 2547), (index, 2551)):
        if value is not None:
            mat[pid] = float(value)
    if metallic is not None:
        mat[2613] = float(metallic)               # the universal material calls it "Specular map"
    for path, pid, space in ((color_map, 2517, "srgb"), (roughness_map, 2533, "data"), (bump_map, 2539, "data"), (normal_map, 2542, "data")):
        if path:
            mat[pid] = image(mat, path, space)
    if displacement_map:
        disp = c4d.BaseShader(DISPLACEMENT)
        mat.InsertShader(disp)
        tex = image(disp, displacement_map, "data")
        disp[2050] = tex
        if displacement_height is not None:
            disp[2052] = float(displacement_height)
        mat[2580] = disp
    if emission is not None:
        glow = c4d.BaseShader(BLACKBODY)
        glow[2021] = float(emission)              # Power
        glow[2027] = True                         # Surface brightness: power does not depend on the size
        mat.InsertShader(glow)
        mat[2557] = glow
    bridge.insert(mat, doc=doc)
    return mat


def assign(obj, mat):
    """Put a material on an object (reusing its material tag if it has one). Returns the tag."""
    tag = obj.GetTag(c4d.Ttexture)
    if tag is None:
        tag = obj.MakeTag(c4d.Ttexture)
        if obj.GetDocument():
            obj.GetDocument().AddUndo(c4d.UNDOTYPE_NEWOBJ, tag)
    elif obj.GetDocument():
        bridge.change(tag)
    tag[c4d.TEXTURETAG_MATERIAL] = mat
    return tag


def look_at(obj, target):
    """Turn an object so that it faces a point (cameras and lights look along their +Z).
    Works for a child of a turned parent too; its size is kept."""
    mg = obj.GetMg()
    direction = _vector(target) - mg.off
    if direction.GetLength() > 1e-6:
        if obj.GetDocument():
            bridge.change(obj)
        m = c4d.utils.HPBToMatrix(c4d.utils.VectorToHPB(direction))
        m.off = mg.off
        m.v1, m.v2, m.v3 = m.v1 * mg.v1.GetLength(), m.v2 * mg.v2.GetLength(), m.v3 * mg.v3.GetLength()
        obj.SetMg(m)
    return obj


def light(name="Light", pos=(0, 300, 0), target=None, power=30.0, size=(200, 200), temperature=6500.0, visible=True, doc=None):
    """An Octane area light: a rectangle at `pos` that faces `target`. `power` is for a
    light of any size (surface brightness is switched on), so making it larger makes it
    softer, not darker. `visible`: whether the camera sees the rectangle itself."""
    obj = c4d.BaseObject(c4d.Olight)
    obj.SetName(name)
    obj[c4d.LIGHT_TYPE] = c4d.LIGHT_TYPE_AREA
    obj[c4d.LIGHT_AREADETAILS_SIZEX], obj[c4d.LIGHT_AREADETAILS_SIZEY] = float(size[0]), float(size[1])
    obj.SetAbsPos(_vector(pos))
    tag = obj.MakeTag(LIGHT_TAG)
    tag[1151] = float(power)                      # Power
    tag[1152] = float(temperature)                # Temperature
    tag[1166] = True                              # Surface brightness
    tag[1163] = bool(visible)                     # Camera visibility
    if target is not None:
        look_at(obj, target)
    bridge.insert(obj, doc=doc)
    return obj


def environment(hdri=None, power=1.0, rotation=0.0, color=None, name="Environment", doc=None):
    """The light that comes from all around: a sky object with an Octane environment tag.
    `hdri` is a panorama picture (.hdr, .exr); without one the sky is a plain `color`
    (white by default). `rotation` in degrees turns the panorama around the vertical axis."""
    sky = c4d.BaseObject(c4d.Osky)
    sky.SetName(name)
    tag = sky.MakeTag(ENVIRONMENT_TAG)
    if hdri:
        if not os.path.exists(hdri):
            raise IOError("no such picture: %s" % hdri)
        tag[1150] = image(tag, hdri, "linear")
    else:
        sh = c4d.BaseShader(RGB)
        sh[1200] = _vector(color or (1, 1, 1))
        tag.InsertShader(sh)
        tag[1150] = sh
    tag[1151] = float(power)                      # Power
    tag[1154] = (float(rotation) % 360) / 360.0   # RotX: 0 to 1 is one full turn
    bridge.insert(sky, doc=doc)
    return sky


def camera(pos=(0, 150, -800), target=(0, 100, 0), focal=36.0, name="Camera", use=True, doc=None):
    """A camera at `pos` that looks at `target`, with an Octane camera tag. `use`: make it
    the camera the document is seen and rendered through."""
    doc = doc or bridge._doc(None)
    cam = c4d.BaseObject(c4d.Ocamera)
    cam.SetName(name)
    cam[c4d.CAMERA_FOCUS] = float(focal)
    cam.SetAbsPos(_vector(pos))
    cam.MakeTag(CAMERA_TAG)
    look_at(cam, target)
    bridge.insert(cam, doc=doc)
    view = doc.GetRenderBaseDraw() if use else None
    if view is not None:
        doc.AddUndo(c4d.UNDOTYPE_CHANGE_SMALL, view)   # so that Ctrl+Z goes back to the camera used before
        view.SetSceneCamera(cam)
    return cam


def settings(kernel="pathtracing", samples=None, size=None, doc=None):
    """Make the document's current render setting use Octane, with this kernel
    ("directlighting", "pathtracing", "pmc", "photontracing"), "Max. samples" and (width, height)."""
    doc = doc or bridge._doc(None)
    rd = bridge.change(doc.GetActiveRenderData())
    rd[c4d.RDATA_RENDERENGINE] = bridge.OCTANE
    vp = bridge.videopost(rd, bridge.OCTANE, create=True)
    vp[3001] = KERNELS[kernel]                    # Kernel
    if samples:
        vp[MAX_SAMPLES[KERNELS[kernel]]] = int(samples)
    if size:
        rd[c4d.RDATA_LOCKRATIO] = False
        rd[c4d.RDATA_XRES], rd[c4d.RDATA_YRES] = float(size[0]), float(size[1])
        rd[c4d.RDATA_FILMASPECT] = float(size[0]) / float(size[1])
    return vp
