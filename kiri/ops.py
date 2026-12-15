"""Editing operations. The AI asks for them by name; each one changes the project and returns a short message.
Everything the AI sends is treated as untrusted: numbers are clamped, colours and names are validated, and files can
only be uploaded assets (never arbitrary paths)."""
import copy
import re

from . import model

OPS = {}


class OpError(Exception):
    pass


GRADES = {  # name -> ffmpeg filter
    "cinematic": "eq=contrast=1.12:saturation=0.9:gamma=0.97,colorbalance=rs=.06:gs=-.02:bs=-.08:rh=-.05:gh=0:bh=.09,vignette=PI/5",
    "teal_orange": "eq=contrast=1.1:saturation=1.1,colorbalance=rs=.08:bs=-.1:rm=.04:bm=-.04:rh=-.08:bh=.12",
    "warm": "colortemperature=temperature=4800,eq=saturation=1.08",
    "cool": "colortemperature=temperature=8500,eq=saturation=1.02",
    "vintage": "eq=contrast=0.95:saturation=0.75:gamma=1.05,colorbalance=rs=.08:gs=.03:bs=-.1,noise=alls=8:allf=t,vignette=PI/4",
    "black_white": "hue=s=0,eq=contrast=1.15",
    "vibrant": "eq=contrast=1.08:saturation=1.35",
    "faded": "eq=contrast=0.88:brightness=0.04:saturation=0.85",
}
TRANSITIONS = ("fade", "fadeblack", "dissolve", "wipeleft", "wiperight", "slideleft", "slideright", "smoothleft", "circleopen", "radial", "zoomin", "pixelize")
PLATFORMS = {
    "reels": dict(aspect="9:16", fps=30, crf=20, abr="160k", max_dur=90, safe=(0.12, 0.22)),
    "shorts": dict(aspect="9:16", fps=30, crf=20, abr="160k", max_dur=60, safe=(0.12, 0.2)),
    "tiktok": dict(aspect="9:16", fps=30, crf=20, abr="160k", max_dur=600, safe=(0.12, 0.22)),
    "youtube": dict(aspect="16:9", fps=30, crf=18, abr="192k", max_dur=None, safe=(0.05, 0.08)),
    "facebook": dict(aspect="1:1", fps=30, crf=21, abr="128k", max_dur=240, safe=(0.06, 0.1)),
    "square": dict(aspect="1:1", fps=30, crf=20, abr="160k", max_dur=None, safe=(0.06, 0.1)),
}
ASPECTS = {"9:16": (1080, 1920), "1:1": (1080, 1080), "16:9": (1920, 1080), "4:5": (1080, 1350)}
HEX = re.compile(r"#?[0-9a-fA-F]{6}")


def op(name):
    def deco(f):
        OPS[name] = f
        return f
    return deco


def clamp(v, lo, hi, default=None):
    try:
        f = float(v)
        if f != f:
            raise ValueError
    except (TypeError, ValueError):
        if default is None:
            raise OpError(f"expected a number, got {v!r}")
        return default
    return max(lo, min(hi, f))


def color(v, default="#FFFFFF"):
    return ("#" + v.lstrip("#")) if isinstance(v, str) and HEX.fullmatch(v) else default


def clip_of(p, a, key="clip"):
    cid = a.get(key)
    if cid not in p["clips"]:
        raise OpError(f"unknown clip {cid!r}; clips are: {', '.join(p['clips']) or 'none yet'}")
    return cid, p["clips"][cid]


def pick(p, target):
    if target in (None, "all"):
        return list(p["timeline"])
    ids = target if isinstance(target, list) else [target]
    segs = [s for s in p["timeline"] if s["id"] in ids or s["clip"] in ids]
    if not segs:
        raise OpError(f"no segment or clip matches {target!r}")
    return segs


def span(c, start, end):
    s, e = clamp(start, 0, c["dur"]), clamp(end, 0, c["dur"])
    if e - s < 0.1:
        raise OpError(f"range {start}-{end} is too short or outside the clip (it is {c['dur']:.1f}s long)")
    return s, e


def subtract(s, e, removes):
    pieces = [(s, e)]
    for rs, re_ in removes:
        out = []
        for a, b in pieces:
            if re_ <= a or rs >= b:
                out.append((a, b)); continue
            if rs > a:
                out.append((a, rs))
            if re_ < b:
                out.append((re_, b))
        pieces = out
    return [(a, b) for a, b in pieces if b - a >= 0.1]


def cut(p, cid, removes):
    new = []
    for seg in p["timeline"]:
        if seg["clip"] != cid:
            new.append(seg); continue
        for i, (a, b) in enumerate(subtract(seg["start"], seg["end"], removes)):
            ns = copy.deepcopy(seg); ns["start"], ns["end"] = a, b
            if i:
                ns["id"] = model.nid(p, "s")
            new.append(ns)
    p["timeline"][:] = new


def put_clip_segments(p, cid, segs):
    idx = [i for i, s in enumerate(p["timeline"]) if s["clip"] == cid]
    pos = idx[0] if idx else len(p["timeline"])
    p["timeline"][:] = [s for s in p["timeline"] if s["clip"] != cid]
    p["timeline"][pos:pos] = segs


# ---------- 1. cutting, trimming, pacing ----------
@op("trim")
def _trim(p, a, t):
    cid, c = clip_of(p, a); s, e = span(c, a.get("start", 0), a.get("end", c["dur"]))
    put_clip_segments(p, cid, [{"id": model.nid(p, "s"), "clip": cid, "start": s, "end": e, "speed": 1.0, "fx": {}}])
    return f"Trimmed {cid} to {s:.1f}s-{e:.1f}s"


@op("keep_ranges")
def _keep(p, a, t):
    cid, c = clip_of(p, a); rs = a.get("ranges") or []
    if not rs:
        raise OpError("keep_ranges needs ranges like [[0, 5], [12, 20]]")
    segs = []
    for r in rs[:60]:
        s, e = span(c, r[0], r[1])
        segs.append({"id": model.nid(p, "s"), "clip": cid, "start": s, "end": e, "speed": 1.0, "fx": {}})
    put_clip_segments(p, cid, segs)
    return f"Kept {len(segs)} part(s) of {cid}, in the order given"


@op("remove_ranges")
def _remove(p, a, t):
    cid, c = clip_of(p, a); before = model.total(p)
    cut(p, cid, [span(c, r[0], r[1]) for r in (a.get("ranges") or [])[:60]])
    return f"Removed {before - model.total(p):.1f}s from {cid}"


@op("remove_silence")
def _silence(p, a, t):
    mn, db, pad = clamp(a.get("min_silence", 0.5), 0.15, 5), clamp(a.get("threshold_db", -35), -60, -10), clamp(a.get("padding", 0.1), 0, 0.5)
    cids = [clip_of(p, a)[0]] if a.get("clip") else sorted({s["clip"] for s in p["timeline"]})
    before = model.total(p)
    for cid in cids:
        c = p["clips"][cid]
        if c["has_audio"]:
            cut(p, cid, [(s + pad, e - pad) for s, e in t.silence(c["path"], mn, db) if e - s > 2 * pad + 0.1])
    return f"Removed {before - model.total(p):.1f}s of silence and dead air (jump cuts)"


@op("split")
def _split(p, a, t):
    seg = pick(p, a.get("target"))[0]; at = clamp(a.get("at"), seg["start"] + 0.1, seg["end"] - 0.1)
    i = p["timeline"].index(seg); b = copy.deepcopy(seg); b["id"] = model.nid(p, "s"); b["start"] = at; seg["end"] = at
    p["timeline"].insert(i + 1, b)
    return f"Split {seg['id']} at {at:.1f}s"


@op("delete")
def _delete(p, a, t):
    segs = pick(p, a.get("target"))
    if len(segs) == len(p["timeline"]) and a.get("target") not in (None, "all"):
        pass
    p["timeline"][:] = [s for s in p["timeline"] if s not in segs]
    return f"Deleted {len(segs)} segment(s)"


@op("reorder")
def _reorder(p, a, t):
    order = [i for i in (a.get("order") or []) if any(s["id"] == i for s in p["timeline"])]
    first = [next(s for s in p["timeline"] if s["id"] == i) for i in order]
    p["timeline"][:] = first + [s for s in p["timeline"] if s not in first]
    return "Reordered the timeline"


@op("add_clip")
def _add(p, a, t):
    cid, c = clip_of(p, a); s, e = span(c, a.get("start", 0), a.get("end", c["dur"]))
    model.add_segment(p, cid, s, e, a.get("index"))
    return f"Added {cid} ({s:.1f}s-{e:.1f}s) to the timeline"


@op("insert_hook")
def _hook(p, a, t):
    cid, c = clip_of(p, a); s, e = span(c, a.get("start"), a.get("end"))
    model.add_segment(p, cid, s, min(e, s + 6), 0)
    return f"Put the moment at {s:.1f}s of {cid} at the very start as a hook"


@op("scene_split")
def _scenes(p, a, t):
    cid, c = clip_of(p, a); times = t.scenes(c["path"], clamp(a.get("threshold", 0.35), 0.1, 0.9)); c["scenes"] = times
    for x in times:
        for seg in list(p["timeline"]):
            if seg["clip"] == cid and seg["start"] + 0.3 < x < seg["end"] - 0.3:
                _split(p, {"target": seg["id"], "at": x}, t)
    return f"Found {len(times)} scene change(s) in {cid} and split the timeline there"


@op("speed")
def _speed(p, a, t):
    f = clamp(a.get("factor"), 0.1, 8)
    for s in pick(p, a.get("target")):
        s["speed"] = f
    return f"Set speed to {f:g}x" + (" (slow motion)" if f < 1 else "")


@op("speed_ramp")
def _ramp(p, a, t):
    seg = pick(p, a.get("target"))[0]; n = int(clamp(a.get("steps", 6), 2, 12)); f0, f1 = clamp(a.get("from", 1), 0.1, 8), clamp(a.get("to", 3), 0.1, 8)
    L = (seg["end"] - seg["start"]) / n; i = p["timeline"].index(seg); pieces = []
    for k in range(n):
        ns = copy.deepcopy(seg); ns["id"] = seg["id"] if k == 0 else model.nid(p, "s")
        ns["start"], ns["end"], ns["speed"] = seg["start"] + k * L, seg["start"] + (k + 1) * L, round(f0 + (f1 - f0) * k / (n - 1), 3)
        pieces.append(ns)
    p["timeline"][i:i + 1] = pieces
    return f"Speed ramp from {f0:g}x to {f1:g}x"


@op("zoom")
def _zoom(p, a, t):
    z0, z1 = clamp(a.get("from", 1.0), 1, 3), clamp(a.get("to", 1.2), 1, 3)
    for s in pick(p, a.get("target")):
        s["fx"]["zoom"] = [z0, z1]
    return f"Zoom {z0:g}x to {z1:g}x"


@op("zoom_alternate")
def _zalt(p, a, t):
    z = clamp(a.get("zoom", 1.12), 1.02, 1.6)
    for i, s in enumerate(p["timeline"]):
        s["fx"]["zoom"] = [z, z] if i % 2 else [1.0, 1.0]
    return f"Punched in {z:g}x on every other cut for a faster feel"


# ---------- 2. colour ----------
@op("color")
def _color(p, a, t):
    c = {}
    for k, lo, hi in (("brightness", -1, 1), ("contrast", 0, 3), ("saturation", 0, 3), ("gamma", 0.1, 3), ("temperature", 2000, 12000)):
        if k in a:
            c[k] = clamp(a[k], lo, hi)
    tgt = a.get("target", "global")
    if tgt in (None, "global"):
        p["g"]["color"].update(c)
    else:
        for s in pick(p, tgt):
            s["fx"].setdefault("color", {}).update(c)
    return "Colour adjusted: " + ", ".join(f"{k} {v:g}" for k, v in c.items())


@op("grade")
def _grade(p, a, t):
    name = a.get("preset")
    if name not in GRADES:
        raise OpError(f"unknown grade {name!r}; options: {', '.join(GRADES)}")
    p["g"]["grade"] = name
    return f"Applied the {name} look"


@op("lut")
def _lut(p, a, t):
    asset = p["assets"].get(a.get("asset"))
    if not asset or asset["kind"] != "lut":
        raise OpError("lut needs an uploaded .cube or .3dl file (asset id)")
    p["g"]["lut"] = a["asset"]
    return f"Applied LUT {asset['name']}"


@op("auto_levels")
def _levels(p, a, t):
    p["g"]["auto_levels"] = True
    return "Auto-corrected exposure and contrast"


# ---------- 3. captions and text ----------
@op("captions")
def _captions(p, a, t):
    if a.get("off"):
        p["g"]["captions"] = None
        return "Captions removed"
    st = {"mode": a.get("mode") if a.get("mode") in ("words", "highlight", "lines") else "highlight",
          "font": re.sub(r"[^A-Za-z0-9 \-]", "", str(a.get("font", "Arial")))[:40] or "Arial",
          "size": clamp(a.get("size", 0.06), 0.03, 0.14), "color": color(a.get("color")), "highlight_color": color(a.get("highlight_color"), "#FFD23F"),
          "position": a.get("position") if a.get("position") in ("bottom", "center", "top") else "bottom",
          "uppercase": bool(a.get("uppercase", a.get("mode") == "words")), "max_words": int(clamp(a.get("max_words", 4), 1, 8)),
          "emphasis": [str(x)[:30] for x in (a.get("emphasis") or [])[:30]], "language": str(a.get("language", "auto"))[:12],
          "translate_to": (str(a["translate_to"])[:30] if a.get("translate_to") else None)}
    p["g"]["captions"] = st
    return f"Captions on ({st['mode']} style" + (f", translated to {st['translate_to']}" if st["translate_to"] else "") + ")"


@op("transcribe")
def _transcribe(p, a, t):
    done = []
    for cid in ([clip_of(p, a)[0]] if a.get("clip") else list(p["clips"])):
        c = p["clips"][cid]
        if c["has_audio"] and not c.get("transcript"):
            c["transcript"] = t.transcribe(c["path"], str(a.get("language", "auto"))); done.append(cid)
    return "Transcribed " + (", ".join(done) if done else "nothing new (already done)")


@op("text")
def _text(p, a, t):
    s = clamp(a.get("start", 0), 0, 36000); e = clamp(a.get("end", s + 3), s + 0.2, 36000)
    p["g"]["texts"].append({"text": str(a.get("text", ""))[:200], "start": s, "end": e, "color": color(a.get("color")),
                            "size": clamp(a.get("size", 0.07), 0.03, 0.2), "position": a.get("position") if a.get("position") in ("top", "center", "bottom") else "center",
                            "animation": a.get("animation") if a.get("animation") in ("pop", "fade", "none") else "pop"})
    return f"Added text at {s:.1f}s"


# ---------- 4. audio ----------
@op("denoise")
def _denoise(p, a, t):
    p["g"]["audio"]["denoise"] = clamp(a.get("strength", 0.5), 0.1, 1)
    return "Background noise removal on"


@op("voice_enhance")
def _voice(p, a, t):
    p["g"]["audio"]["voice"] = True
    return "Voice enhancement on (cleaner, fuller speech)"


@op("normalize_audio")
def _norm(p, a, t):
    p["g"]["audio"]["loudnorm"] = clamp(a.get("target_lufs", -16), -30, -9)
    return "Volume balanced to a steady loudness"


@op("volume")
def _volume(p, a, t):
    db = clamp(a.get("gain_db"), -30, 20)
    for s in pick(p, a.get("target")):
        s["fx"]["volume_db"] = db
    return f"Volume {db:+g} dB"


@op("fade")
def _fade(p, a, t):
    p["g"]["fade"] = {"in": clamp(a.get("fade_in", 0.5), 0, 5), "out": clamp(a.get("fade_out", 1), 0, 5)}
    return "Fade in/out added"


def _audio_asset(p, a, t, kind):
    if a.get("asset"):
        if a["asset"] not in p["assets"]:
            raise OpError(f"unknown asset {a['asset']!r}")
        return a["asset"]
    if a.get("query"):
        return t.resolve_audio(p, kind, str(a["query"])[:80])
    raise OpError(f"{kind} needs an uploaded asset or a search query")


@op("music")
def _music(p, a, t):
    aid = _audio_asset(p, a, t, "music")
    p["g"]["music"] = {"asset": aid, "volume_db": clamp(a.get("volume_db", -18), -40, 0), "duck": bool(a.get("duck", True)),
                       "fade_out": clamp(a.get("fade_out", 2), 0, 8), "start": clamp(a.get("start", 0), 0, 3600)}
    return f"Background music: {p['assets'][aid]['name']} (ducks under speech)" if p["g"]["music"]["duck"] else f"Background music: {p['assets'][aid]['name']}"


@op("sfx")
def _sfx(p, a, t):
    aid = _audio_asset(p, a, t, "sfx")
    p["g"]["sfx"].append({"asset": aid, "at": clamp(a.get("at", 0), 0, 36000), "volume_db": clamp(a.get("volume_db", -6), -40, 6)})
    return f"Sound effect {p['assets'][aid]['name']} at {p['g']['sfx'][-1]['at']:.1f}s"


@op("voiceover")
def _vo(p, a, t):
    text = str(a.get("text", ""))[:1500]
    if not text.strip():
        raise OpError("voiceover needs text")
    aid = t.tts(p, text, str(a.get("voice", ""))[:40])
    p["g"]["voiceover"].append({"asset": aid, "at": clamp(a.get("at", 0), 0, 36000), "volume_db": clamp(a.get("volume_db", 0), -30, 10)})
    return "Generated a voice-over"


# ---------- 5. effects ----------
@op("transition")
def _transition(p, a, t):
    ty = a.get("type", "fade")
    if ty not in TRANSITIONS:
        raise OpError(f"unknown transition; options: {', '.join(TRANSITIONS)}")
    p["g"]["transition"] = {"type": ty, "duration": clamp(a.get("duration", 0.5), 0.1, 2)}
    return f"{ty} transitions between clips"


@op("blur")
def _blur(p, a, t):
    k = clamp(a.get("strength", 8), 0, 40)
    for s in pick(p, a.get("target")):
        s["fx"]["blur"] = k
    return f"Blur {k:g}"


@op("stabilize")
def _stab(p, a, t):
    for s in pick(p, a.get("target")):
        s["fx"]["stabilize"] = True
    return "Stabilizing shaky footage"


@op("chromakey")
def _key(p, a, t):
    for s in pick(p, a.get("target")):
        s["fx"]["chromakey"] = {"color": color(a.get("color"), "#00FF00"), "similarity": clamp(a.get("similarity", 0.15), 0.01, 0.6),
                                "blend": clamp(a.get("blend", 0.1), 0, 0.5), "background": color(a.get("background"), "#000000")}
    return "Green screen removed"


# ---------- 7. platforms ----------
@op("export")
def _export(p, a, t):
    pf = a.get("platform", p["g"]["export"].get("platform", "youtube"))
    if pf not in PLATFORMS:
        raise OpError(f"unknown platform; options: {', '.join(PLATFORMS)}")
    e = {"platform": pf}
    if a.get("aspect") in ASPECTS:
        e["aspect"] = a["aspect"]
    if a.get("mode") in ("crop", "blur_pad", "fit"):
        e["mode"] = a["mode"]
    p["g"]["export"] = e
    pr = PLATFORMS[pf]
    return f"Export set for {pf} ({e.get('aspect', pr['aspect'])})"


DOCS = """OPERATIONS (put each as {"op": "<name>", ...args} in the "ops" list; segment ids look like s1, clip ids like c1;
all times are SECONDS in the ORIGINAL clip unless stated; "target" is "all", a segment id, a clip id, or a list of those).

CUTTING & PACING
trim {clip,start,end} | keep_ranges {clip,ranges:[[s,e],...]} (also reorders: parts are placed in the order given)
remove_ranges {clip,ranges} | remove_silence {clip?,min_silence=0.5,threshold_db=-35,padding=0.1} (jump cuts, dead air)
split {target,at} | delete {target} | reorder {order:[segment ids]} | add_clip {clip,start?,end?,index?}
insert_hook {clip,start,end} (copy a strong moment, max 6s, to the very start) | scene_split {clip,threshold=0.35}
speed {target,factor} (0.5 = slow motion, 2 = fast) | speed_ramp {target,from,to,steps=6}
zoom {target,from,to} (1.0-3.0, slow push-in) | zoom_alternate {zoom=1.12} (punch-in on every other cut)
COLOUR
color {target="global",brightness(-1..1),contrast(0..3),saturation(0..3),gamma,temperature(2000-12000 K; lower = warmer)}
grade {preset: cinematic|teal_orange|warm|cool|vintage|black_white|vibrant|faded} | lut {asset} | auto_levels {}
CAPTIONS & TEXT (captions need the clip transcript: if "transcript" is null, first output {"op":"transcribe"} and stop)
transcribe {clip?,language?} | captions {mode: words|highlight|lines, font, size(0.03-0.14 of height), color, highlight_color,
 position: bottom|center|top, uppercase, max_words, emphasis:[important words], translate_to:"Spanish"} | captions {off:true}
text {text,start,end,position,size,color,animation: pop|fade|none} (title/overlay; start/end are FINAL-video seconds)
AUDIO
denoise {strength=0.5} | voice_enhance {} | normalize_audio {target_lufs=-16} | volume {target,gain_db} | fade {fade_in,fade_out}
music {asset | query, volume_db=-18, duck=true, fade_out=2, start=0} (query searches the internet for free music)
sfx {asset | query, at(final-video seconds), volume_db} | voiceover {text, voice?, at=0, volume_db=0} (spoken narration)
EFFECTS
transition {type: fade|fadeblack|dissolve|wipeleft|wiperight|slideleft|slideright|smoothleft|circleopen|radial|zoomin|pixelize, duration=0.5}
blur {target,strength} | stabilize {target} | chromakey {target,color="#00FF00",similarity,blend,background="#000000"}
EXPORT
export {platform: reels|shorts|tiktok|youtube|facebook|square, aspect?: 9:16|1:1|16:9|4:5, mode?: crop|blur_pad|fit}
"""


def apply(p, o, t):
    """Apply one op dict; returns (ok, message)."""
    name = o.get("op") if isinstance(o, dict) else None
    if name not in OPS:
        return False, f"I don't know how to do {name!r}"
    try:
        return True, OPS[name](p, o, t)
    except OpError as e:
        return False, f"{name}: {e}"
    except (KeyError, IndexError, TypeError, ValueError) as e:
        return False, f"{name}: could not use those settings ({type(e).__name__})"
