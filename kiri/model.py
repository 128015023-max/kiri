"""The project is a plain dict (easy to save, undo and show to the AI)."""
import copy


def new_project():
    return {"n": 0, "clips": {}, "assets": {}, "timeline": [], "credits": [], "g": {
        "color": {}, "grade": None, "lut": None, "auto_levels": False, "transition": None, "captions": None, "texts": [],
        "audio": {"loudnorm": -16}, "fade": {}, "music": None, "sfx": [], "voiceover": [], "export": {"platform": "youtube"}}}


def nid(p, prefix):
    p["n"] += 1
    return f"{prefix}{p['n']}"


def seg_dur(s):
    return (s["end"] - s["start"]) / s["speed"]


def total(p):
    return sum(seg_dur(s) for s in p["timeline"])


def add_segment(p, clip, start=None, end=None, index=None):
    c = p["clips"][clip]
    s = {"id": nid(p, "s"), "clip": clip, "start": 0.0 if start is None else start, "end": c["dur"] if end is None else end, "speed": 1.0, "fx": {}}
    p["timeline"].insert(len(p["timeline"]) if index is None else index, s)
    return s


def timeline_words(p, overlap=0.0):
    """Transcript words of every clip, moved to where they land on the final timeline (overlap = transition length)."""
    out, t0 = [], 0.0
    for s in p["timeline"]:
        tr = p["clips"][s["clip"]].get("transcript")
        if tr:
            for w in tr["words"]:
                if w["s"] >= s["start"] - 0.02 and w["e"] <= s["end"] + 0.02:
                    out.append({"w": w["w"], "s": t0 + (w["s"] - s["start"]) / s["speed"], "e": t0 + (w["e"] - s["start"]) / s["speed"]})
        t0 += seg_dur(s) - overlap
    return out


def summary(p):
    """What the AI is shown: enough to make decisions, short enough to stay cheap."""
    clips = {}
    for cid, c in p["clips"].items():
        tr = c.get("transcript")
        clips[cid] = {"name": c["name"], "duration": round(c["dur"], 2), "size": f'{c["w"]}x{c["h"]}', "has_audio": c["has_audio"],
                      "silences": c.get("silences", [])[:40], "scene_changes": c.get("scenes", [])[:40],
                      "transcript": None if not tr else {"language": tr.get("language"), "segments": tr["segments"][:120]}}
    return {"clips": clips, "assets": {k: {"name": v["name"], "kind": v["kind"]} for k, v in p["assets"].items()},
            "timeline": [{"id": s["id"], "clip": s["clip"], "start": round(s["start"], 2), "end": round(s["end"], 2), "speed": s["speed"],
                          "effects": s["fx"]} for s in p["timeline"]],
            "total_seconds": round(total(p), 2), "settings": copy.deepcopy(p["g"])}
