"""Turns a time range into a vertical clip: 9:16 layout, bouncy word captions, hook title, cover."""
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import config, roman
from .media import NO_WINDOW, run

W, H = config.OUT_W, config.OUT_H

# ASS colours are &HBBGGRR. `size` is the ASS font size (line height); _Font turns it into real pixels.
STYLES = {
    "bounce": {"label": "Bounce", "font": "Poppins ExtraBold", "size": 132, "base": "FFFFFF", "active": "00F0FF",
               "strong": "FFFFFF", "outline": 7, "pop": 112, "upper": True, "per": 3},
    "hype": {"label": "Hype", "font": "Anton", "size": 152, "base": "FFFFFF", "active": "3C3CFF",
             "strong": "00D7FF", "outline": 7, "pop": 114, "upper": True, "per": 2},
    "clean": {"label": "Clean", "font": "Poppins ExtraBold", "size": 100, "base": "FFFFFF", "active": "6BD7FF",
              "strong": "FFFFFF", "outline": 5, "pop": 106, "upper": False, "per": 4},
}
HOOK = {"font": "Poppins ExtraBold", "size": 96, "ink": "14100E", "box": "FFFFFF", "pad_x": 36, "pad_y": 22, "radius": 26,
        "max_w": 900}
FONT_FILES = {"Poppins ExtraBold": "Poppins-ExtraBold.ttf", "Anton": "Anton-Regular.ttf", "Archivo Black": "ArchivoBlack-Regular.ttf"}
CAP_MAX_W = 960   # captions never run wider than this, whatever is said


class _Font:
    """Measures text exactly as the renderer will draw it, so every word can be placed by hand: the highlighted
    word can grow without pushing its neighbours, and the heading box fits its text."""
    _cache: dict = {}

    def __init__(self, name):
        import struct
        path = Path(__file__).resolve().parent / "fonts" / FONT_FILES.get(name, FONT_FILES["Poppins ExtraBold"])
        d = path.read_bytes()
        tables = {}
        for i in range(struct.unpack(">H", d[4:6])[0]):
            tag, _, off, _ = struct.unpack(">4sIII", d[12 + 16 * i: 28 + 16 * i])
            tables[tag] = off
        self.upm = struct.unpack(">H", d[tables[b"head"] + 18: tables[b"head"] + 20])[0]
        o = tables[b"OS/2"]
        self.asc, self.desc = struct.unpack(">HH", d[o + 74: o + 78])      # what the renderer sizes the font by
        self.cap = struct.unpack(">h", d[o + 88: o + 90])[0] or int(self.upm * 0.7)
        self.path = str(path)
        self._pil = {}

    @classmethod
    def get(cls, name):
        if name not in cls._cache:
            cls._cache[name] = cls(name)
        return cls._cache[name]

    def em(self, size):
        return size * self.upm / (self.asc + self.desc)

    def width(self, text, size):
        """Pixels wide at this ASS size."""
        try:
            from PIL import ImageFont
            if "f" not in self._pil:
                self._pil["f"] = ImageFont.truetype(self.path, 200)
            return self._pil["f"].getlength(text) * self.em(size) / 200
        except Exception:  # noqa: BLE001 - no measuring library: a fair estimate keeps clips rendering
            return len(text) * self.em(size) * 0.62

    def cap_shift(self, size):
        """How far below the anchor the middle of a capital letter sits when text is centred on a point."""
        return ((self.asc - self.desc) / 2 - self.cap / 2) * size / (self.asc + self.desc)


CAPTION_LEAD = 0.0  # measured: word stamps are within 0.15 s of the voice, so no shift is needed
def install_fonts():
    """Copy the bundled caption fonts next to the data, so captions look the same on every machine and server."""
    src = Path(__file__).resolve().parent / "fonts"
    for f in src.glob("*.ttf"):
        if not (config.FONTS_DIR / f.name).exists():
            shutil.copyfile(f, config.FONTS_DIR / f.name)


LAYOUTS = {"blur": "Full frame + blurred fill", "zoom": "Zoomed in + blurred fill", "crop": "Fill the screen (centre crop)",
           "gameplay": "Facecam on top, gameplay below"}


def _ts(t):
    t = max(0.0, t)
    h, m = int(t // 3600), int(t % 3600 // 60)
    return f"{h}:{m:02d}:{t % 60:05.2f}"


def _clean(text):
    return re.sub(r"[\x00-\x1f\x7f]+", " ", re.sub(r"[{}\\]", "", str(text))).strip()


def _key(word):
    return re.sub(r"[^a-z0-9']", "", word.lower())


def _groups(words, per):
    out, cur = [], []
    for w in words:
        if cur and (len(cur) >= per or sum(len(x["w"]) for x in cur) + len(w["w"]) > 16
                    or w["s"] - cur[-1]["e"] > 0.45 or cur[-1]["w"][-1:] in ".?!"):
            out.append(cur)
            cur = []
        cur.append(w)
    if cur:
        out.append(cur)
    return out


def geometry(src_w, src_h, layout):
    """Where the video sits in the 1080x1920 frame, and where hook and captions go."""
    if src_h >= src_w and layout not in ("crop", "gameplay"):
        layout = "crop"  # already vertical or square: nothing to gain from a blurred fill
    if layout == "blur":
        fg_h = min(H, int(round(W * src_h / src_w / 2)) * 2)
    elif layout == "zoom":
        fg_h = 1000
    else:
        fg_h = H
    top = (H - fg_h) // 2
    if layout in ("crop", "gameplay"):
        return layout, fg_h, 300, 1380
    return layout, fg_h, max(230, top - 190), min(1640, top + fg_h + 180)


def _hook_events(hook, dur, y):
    """The heading: dark text in a white rounded box that fits it, on one line or two balanced ones."""
    f, size = _Font.get(HOOK["font"]), HOOK["size"]
    words = hook.split()
    if not words:
        return []
    lines = [" ".join(words)]
    if f.width(lines[0], size) > HOOK["max_w"] and len(words) > 1:      # two lines, split where they come out most even
        cut = min(range(1, len(words)), key=lambda i: max(f.width(" ".join(words[:i]), size), f.width(" ".join(words[i:]), size)))
        lines = [" ".join(words[:cut]), " ".join(words[cut:])]
    widest = max(f.width(l, size) for l in lines)
    if widest > HOOK["max_w"]:
        size = max(40, int(size * HOOK["max_w"] / widest))
        widest = max(f.width(l, size) for l in lines)
    line_h = f.em(size) * 1.16
    bw, bh = widest + 2 * HOOK["pad_x"], line_h * len(lines) + 2 * HOOK["pad_y"]
    x0, y0, r = (W - bw) / 2, y - bh / 2, min(HOOK["radius"], bh / 2)
    x1, y1 = x0 + bw, y0 + bh
    n = lambda v: f"{v:.0f}"                                                         # noqa: E731
    box = (f"m {n(x0 + r)} {n(y0)} l {n(x1 - r)} {n(y0)} b {n(x1)} {n(y0)} {n(x1)} {n(y0)} {n(x1)} {n(y0 + r)} "
           f"l {n(x1)} {n(y1 - r)} b {n(x1)} {n(y1)} {n(x1)} {n(y1)} {n(x1 - r)} {n(y1)} "
           f"l {n(x0 + r)} {n(y1)} b {n(x0)} {n(y1)} {n(x0)} {n(y1)} {n(x0)} {n(y1 - r)} "
           f"l {n(x0)} {n(y0 + r)} b {n(x0)} {n(y0)} {n(x0)} {n(y0)} {n(x0 + r)} {n(y0)}")
    span = f"{_ts(0)},{_ts(dur)}"
    ev = [f"Dialogue: 3,{span},Hook,,0,0,0,,{{\\an7\\pos(0,0)\\fad(160,0)\\c&H{HOOK['box']}&\\p1}}{box}{{\\p0}}"]
    for i, line in enumerate(lines):
        cy = y - line_h * (len(lines) - 1) / 2 + i * line_h - f.cap_shift(size)
        ev.append(f"Dialogue: 4,{span},Hook,,0,0,0,,{{\\an5\\pos({W // 2},{cy:.0f})\\fad(160,0)\\fs{size}}}{line}")
    return ev


def build_ass(words, start, end, hook, style_name, highlight, hook_y, cap_y) -> str:
    st = STYLES.get(style_name, STYLES["bounce"])
    words = [dict(w, s=w["s"] - CAPTION_LEAD, e=w["e"] - CAPTION_LEAD) for w in words]
    strong = {_key(h) for h in highlight if _key(h)}
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{st['font']},{st['size']},&H00{st['base']},&H00{st['base']},&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,{st['outline']},0,5,0,0,0,1
Style: Hook,{HOOK['font']},{HOOK['size']},&H00{HOOK['ink']},&H00{HOOK['ink']},&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,5,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    dur = end - start
    ev = _hook_events(_clean(hook), dur, hook_y)
    f = _Font.get(st["font"])
    inside = [dict(w, w=_clean(w["w"])) for w in words if w["s"] >= start - 0.05 and w["s"] < end]
    inside = sorted((w for w in inside if w["w"]), key=lambda w: w["s"])
    for i, w in enumerate(inside[:-1]):
        w["e"] = max(w["s"], min(w["e"], inside[i + 1]["s"]))
    groups = _groups(inside, st["per"])
    for gi, g in enumerate(groups):
        g_start = max(0.0, g[0]["s"] - start)
        g_end = min(g[-1]["e"] + 0.25, groups[gi + 1][0]["s"] if gi + 1 < len(groups) else end) - start
        if g_end - g_start < 0.02:
            continue
        texts = []
        for x in g:
            t = re.sub(r"[.,;:]+$", "", x["w"])
            texts.append(t.upper() if st["upper"] else t)
        if not all(roman.drawable(t) for t in texts):
            # A script the caption font cannot draw (Japanese, Thai, Chinese...): its words cannot be measured, so
            # they are not placed one by one. The line is drawn whole and centred, in a font the system has for it.
            line = " ".join(texts)
            fs = max(44, min(int(st["size"] * 0.7), int(1500 / max(1, len(line)) * 1.6)))
            ev.append(f"Dialogue: 1,{_ts(g_start)},{_ts(g_end)},Cap,,60,60,0,,{{\\an5\\pos({W // 2},{cap_y:.0f})\\q0\\fs{fs}}}{line}")
            continue
        size = st["size"]
        gap = f.width("n n", size) - 2 * f.width("n", size) + (2 * st["outline"] + 6) * size / st["size"]   # a space, plus room for both outlines
        total = sum(f.width(t, size) for t in texts) + gap * (len(texts) - 1)
        if total > CAP_MAX_W:                                  # a long phrase: shrink it to fit, never run off the frame
            size = max(36, int(size * CAP_MAX_W / total))
            gap = f.width("n n", size) - 2 * f.width("n", size) + (2 * st["outline"] + 6) * size / st["size"]   # a space, plus room for both outlines
            total = sum(f.width(t, size) for t in texts) + gap * (len(texts) - 1)
        cy = cap_y - f.cap_shift(size)
        x = (W - total) / 2
        p = st["pop"]
        for i, (w, t) in enumerate(zip(g, texts)):
            wd = f.width(t, size)
            p = max(104, min(st["pop"], 100 + int(2200 / max(wd, 1))))   # long words grow less, so they never touch their neighbours
            pos = f"\\an5\\pos({x + wd / 2:.0f},{cy:.0f})\\fs{size}"
            x += wd + gap
            a = max(g_start, w["s"] - start)
            b = (g[i + 1]["s"] - start) if i + 1 < len(g) else g_end
            base = st["strong"] if _key(w["w"]) in strong else st["base"]
            if a - g_start >= 0.02:                                                   # waiting to be said
                ev.append(f"Dialogue: 1,{_ts(g_start)},{_ts(a)},Cap,,0,0,0,,{{{pos}\\c&H{base}&}}{t}")
            if b - a >= 0.02:                                                         # being said: colour and a quick pop, in front
                ev.append(f"Dialogue: 2,{_ts(a)},{_ts(b)},Cap,,0,0,0,,{{{pos}\\c&H{st['active']}&\\fscx94\\fscy94"
                          f"\\t(0,90,\\fscx{p}\\fscy{p})\\t(90,200,\\fscx{p - 5}\\fscy{p - 5})}}{t}")
            if g_end - b >= 0.02:                                                     # said
                ev.append(f"Dialogue: 1,{_ts(b)},{_ts(g_end)},Cap,,0,0,0,,{{{pos}\\c&H{base}&\\fscx{p - 5}\\fscy{p - 5}"
                          f"\\t(0,90,\\fscx100\\fscy100)}}{t}")
    return head + "\n".join(ev) + "\n"


FACE_SHARE = 0.30                    # the webcam takes 30% of the height, the game the other 70%


def _even(n, lo=2):
    n = int(round(n))
    return max(lo, n - (n % 2))


def _stack_heights(fw, fh):
    """How tall the facecam band is. Keep the webcam's shape, but leave room for the game below."""
    face_h = _even(H * FACE_SHARE)       # always the same split: webcam on top, the game below it
    return face_h, H - face_h


def _fit_band(face, src_w, src_h):
    """Grow the webcam box, around its middle, to the shape of the band it goes in, so the picture is
    not cut into: a wide box gets more above and below it (head room), a tall one more at the sides.
    The part that would fall outside the video is moved back inside."""
    x, y, w, h = (float(v) for v in face[:4])
    want = W / _even(H * FACE_SHARE)             # the band's width over its height
    if w / max(h, 1) > want:
        h = w / want                              # too wide for the band: taller
    else:
        w = h * want                              # too tall for the band: wider
    cx, cy = x + float(face[2]) / 2, y + float(face[3]) / 2
    if src_w > 8:
        w = min(w, src_w)
    if src_h > 8:
        h = min(h, src_h)
    x, y = cx - w / 2, cy - h / 2
    if src_w > 8:
        x = max(0.0, min(x, src_w - w))
    if src_h > 8:
        y = max(0.0, min(y, src_h - h))
    return [int(x), int(y), int(w), int(h)]


def _game_region(src_w, src_h, fx, fy, fw, fh):
    """The largest rectangle of the source that does not overlap the webcam: that is the game."""
    src_w, src_h = int(src_w), int(src_h)
    regions = []
    if fx > 8:
        regions.append((0, 0, fx, src_h))
    if src_w - (fx + fw) > 8:
        regions.append((fx + fw, 0, src_w - (fx + fw), src_h))
    if fy > 8:
        regions.append((0, 0, src_w, fy))
    if src_h - (fy + fh) > 8:
        regions.append((0, fy + fh, src_w, src_h - (fy + fh)))
    if not regions:
        return 0, 0, src_w, src_h
    x, y, w, h = max(regions, key=lambda r: r[2] * r[3])
    if w * h < 0.35 * src_w * src_h:
        return 0, 0, src_w, src_h
    return x, y, w, h


def _face_box(facecam, src_w, src_h):
    """The webcam crop, clamped to the source and even, so ffmpeg will take it."""
    fx, fy, fw, fh = (int(v) for v in facecam[:4])
    if src_w > 8 and src_h > 8:
        fx = max(0, min(fx, src_w - 2))
        fy = max(0, min(fy, src_h - 2))
        fw = min(fw, src_w - fx)
        fh = min(fh, src_h - fy)
    return _even(fx, 0), _even(fy, 0), _even(fw), _even(fh)


SEEK_PAD = 12.0  # extra decode before the cut, so we land on a keyframe that is still before it


def _starts(path) -> dict:
    """When the picture and the sound of a file begin, in seconds, by their own clocks."""
    try:
        out = run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,start_time",
                   "-of", "csv=p=0", str(path)], timeout=60)
    except Exception:  # noqa: BLE001
        return {}
    got = {}
    for row in out.splitlines():
        parts = row.strip().split(",")
        if len(parts) >= 2 and parts[0] in ("video", "audio"):
            try:
                got[parts[0]] = float(parts[1])
            except ValueError:
                pass
    return got


def line_up(path: Path, work: Path) -> float:
    """Last line of defence: if the finished clip's picture and sound do not begin together, move the later one
    back (no re-encode). Returns how far they were apart. A gap of a few hundredths of a second is ignored."""
    s = _starts(path)
    if "video" not in s or "audio" not in s:
        return 0.0
    gap = s["video"] - s["audio"]          # + the picture starts late (you hear it first), - the sound starts late
    if abs(gap) <= 0.04:
        return 0.0
    fixed = work / ("fixed_" + path.name)
    shift_v = -gap if gap > 0 else 0.0
    shift_a = gap if gap < 0 else 0.0
    run(["ffmpeg", "-y", "-v", "error", "-itsoffset", f"{shift_v:.3f}", "-i", str(path),
         "-itsoffset", f"{shift_a:.3f}", "-i", str(path), "-map", "0:v:0", "-map", "1:a:0", "-c", "copy",
         "-avoid_negative_ts", "make_zero", "-movflags", "+faststart", str(fixed)], cwd=work)
    shutil.move(str(fixed), str(path))
    return gap


def _stream_start(src) -> float:
    """Where the file's own clock begins: the earlier of its picture and its sound. 0 if it cannot be read."""
    try:
        out = run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,start_time",
                   "-of", "csv=p=0", str(src)], timeout=60)
    except Exception:  # noqa: BLE001 - an unreadable start only means no shift
        return 0.0
    starts = []
    for row in out.splitlines():
        parts = row.strip().split(",")
        if len(parts) >= 2 and parts[0] in ("video", "audio"):
            try:
                starts.append(float(parts[1]))
            except ValueError:
                pass
    return max(0.0, min(starts)) if starts else 0.0


def _filter(layout, fg_h, facecam=None, src_w=0, src_h=0, vin="0:v"):
    v = f"[{vin}]"
    if layout == "gameplay" and facecam:
        # Facecam fills the top of the 9:16 frame; the game fills everything below it.
        fx, fy, fw, fh = _face_box(facecam, src_w, src_h)
        if fw > 8 and fh > 8:
            face_h, game_h = _stack_heights(fw, fh)
            # The band is as tall as the webcam's own shape makes it, so the box you drew is shown whole,
            # with no blur and nothing added around it.
            top = (f"[cam]crop={fw}:{fh}:{fx}:{fy},"
                   f"scale={W}:{face_h}:force_original_aspect_ratio=increase,crop={W}:{face_h},setsar=1[top];")
            if src_w > 8 and src_h > 8:
                gx, gy, gw, gh = _game_region(src_w, src_h, fx, fy, fw, fh)
                gx, gy, gw, gh = _even(gx, 0), _even(gy, 0), _even(gw), _even(gh)
                game = (f"[game]crop={gw}:{gh}:{gx}:{gy},"
                        f"scale={W}:{game_h}:force_original_aspect_ratio=increase,crop={W}:{game_h},setsar=1[bot];")
            else:
                game = (f"[game]scale={W}:{game_h}:force_original_aspect_ratio=increase,"
                        f"crop={W}:{game_h},setsar=1[bot];")
            return (f"{v}fps={config.OUT_FPS},split=2[cam][game];{top}{game}"
                    f"[top][bot]vstack=inputs=2[v0];")
    if layout == "crop" or (layout == "gameplay" and not facecam):
        return f"{v}fps={config.OUT_FPS},scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1[v0];"
    return (f"{v}fps={config.OUT_FPS},split=2[a][b];"
            f"[a]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,boxblur=6:2,"
            f"scale={W}:{H},eq=brightness=-0.14:saturation=1.15[bg];"
            f"[b]scale={W}:{fg_h}:force_original_aspect_ratio=increase,crop={W}:{fg_h}[fg];"
            f"[bg][fg]overlay=0:(H-h)/2,setsar=1[v0];")


def _hook_y(layout, hook_y, facecam=None):
    """Where the heading goes. In the gameplay layout it sits just below the facecam, on the game."""
    if layout == "gameplay" and facecam and len(facecam) == 4 and facecam[2] > 8:
        face_h, _ = _stack_heights(facecam[2], facecam[3])
        return face_h + 96
    return hook_y


_qsv_ok = None
RENDER_SECONDS = 600      # one clip's video encode; far beyond normal, so a frozen encoder is stopped, not waited on


def _scale_face(face, from_wh, to_w, to_h):
    """Move a webcam box from the file it was found on onto the file being cut."""
    if not face or not from_wh or not to_w or not to_h:
        return face
    ow, oh = int(from_wh[0] or 0), int(from_wh[1] or 0)
    if ow <= 0 or oh <= 0 or (ow == to_w and oh == to_h):
        return face
    sx, sy = to_w / ow, to_h / oh
    return [int(round(face[0] * sx)), int(round(face[1] * sy)),
            int(round(face[2] * sx)), int(round(face[3] * sy))]


def render_clip(src: Path, out_dir: Path, name: str, clip: dict, words: list, src_w: int, src_h: int) -> dict:
    """Writes <name>.mp4, <name>.jpg and <name>.ass into out_dir. Returns file names."""
    out_dir.mkdir(parents=True, exist_ok=True)
    start, end = clip["start"], clip["end"]
    layout, fg_h, hook_y, cap_y = geometry(src_w, src_h, clip.get("layout", "blur"))
    face = clip.get("facecam")
    if face and clip.get("facecam_size"):
        face = _scale_face(face, clip["facecam_size"], src_w, src_h)
    if face and len(face) == 4 and src_h > 8:
        face = _fit_band(face, src_w, src_h)
    if layout == "gameplay" and not (face and len(face) == 4):
        layout = "crop"     # no webcam found: the game fills the screen, which is still the right shape
    hook_y = _hook_y(layout, hook_y, face)
    if layout == "gameplay" and face and len(face) == 4 and face[2] > 8:
        cap_y = H - 180
    ass = build_ass(words if clip.get("captions", True) else [], start, end, clip.get("hook", ""), clip.get("style", "bounce"),
                    clip.get("highlight_words", []), hook_y, cap_y)
    # The clip is made in a short work folder and moved into place afterwards. The caption step of ffmpeg cannot
    # open files whose full path is longer than 260 characters on Windows, which a data folder deep inside other
    # folders easily reaches. Inside the work folder every name is short and relative (a drive colon would also
    # break the filter syntax).
    work = Path(tempfile.mkdtemp(prefix="pk"))
    try:
        return _render_in(work, src, out_dir, name, start, end, layout, fg_h, ass, face=face,
                          src_w=src_w, src_h=src_h)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _render_in(work: Path, src: Path, out_dir: Path, name: str, start, end, layout, fg_h, ass: str, face=None,
               src_w=0, src_h=0) -> dict:
    global _qsv_ok
    (work / f"{name}.ass").write_text(ass, encoding="utf-8")
    (work / "f").mkdir()
    for f in config.FONTS_DIR.glob("*.ttf"):
        shutil.copyfile(f, work / "f" / f.name)
    # Fast-seek a little before the cut, keep the file's own timestamps, then trim picture and sound
    # to the same second. Seeking only on open lands on an earlier keyframe for video, while audio
    # starts on time — you hear the moment, then see it. Cutting both inside the filter fixes that.
    dur = max(0.05, float(end) - float(start))
    # -copyts keeps the file's own clock, and a file rarely starts at 0 (a live piece starts at about 1.4 s,
    # a downloaded stretch at its keyframe). Add that start so picture and sound are both cut at the real second.
    t0 = _stream_start(src)
    a0 = max(0.0, float(start)) + t0
    b0 = a0 + dur
    seek = max(0.0, a0 - SEEK_PAD)
    fc = (f"[0:v]trim=start={a0:.3f}:end={b0:.3f},setpts=PTS-STARTPTS[vin];"
          + _filter(layout, fg_h, face, src_w, src_h, vin="vin")
          + f"[v0]ass={name}.ass:fontsdir=f[v];"
          + f"[0:a]atrim=start={a0:.3f}:end={b0:.3f},asetpts=PTS-STARTPTS,"
            f"aresample=48000:async=1:first_pts=0,"
            f"aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"loudnorm=I=-14:TP=-1.5:LRA=11[a]")
    base = ["ffmpeg", "-y", "-v", "error", "-ss", f"{seek:.3f}", "-copyts", "-i", str(src),
            "-filter_complex", fc, "-map", "[v]", "-map", "[a]",
            "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2",
            "-avoid_negative_ts", "make_zero", "-muxdelay", "0", "-muxpreload", "0",
            "-movflags", "+faststart", "-pix_fmt"]
    encoders = []
    if _qsv_ok is not False:
        encoders.append(("qsv", ["nv12", "-c:v", "h264_qsv", "-global_quality", "20", "-preset", "fast"]))
    encoders.append(("x264", ["yuv420p", "-c:v", "libx264", "-crf", "19", "-preset", "veryfast", "-profile:v", "high"]))
    err = None
    for label, enc in encoders:
        p = subprocess.run(base + enc + [f"{name}.mp4"], cwd=work, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", creationflags=NO_WINDOW, timeout=RENDER_SECONDS)
        if p.returncode == 0:
            if label == "qsv":
                _qsv_ok = True
            break
        err = p.stderr[-1200:]
        if label == "qsv":
            _qsv_ok = False
    else:
        raise RuntimeError(f"Render failed: {err}")
    try:
        line_up(work / f"{name}.mp4", work)
    except Exception:  # noqa: BLE001 - a clip that cannot be lined up is still a good clip
        pass
    cover_t = min(1.2, (end - start) / 2)
    run(["ffmpeg", "-y", "-v", "error", "-ss", f"{cover_t:.2f}", "-i", f"{name}.mp4", "-frames:v", "1",
         "-q:v", "3", f"{name}.jpg"], cwd=work)
    for ext in ("mp4", "jpg", "ass"):
        shutil.move(str(work / f"{name}.{ext}"), str(out_dir / f"{name}.{ext}"))
    return {"file": f"{name}.mp4", "cover": f"{name}.jpg", "layout": layout}
