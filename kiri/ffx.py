"""Thin wrappers around ffmpeg and ffprobe."""
import json
import re
import shutil
import subprocess
import threading


class FFError(Exception):
    pass


def available():
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def has_filter(name):
    out = subprocess.run(["ffmpeg", "-hide_banner", "-filters"], capture_output=True, text=True).stdout
    return re.search(rf"\s{re.escape(name)}\s", out) is not None


def run(args, cwd=None, on_time=None):
    """Run ffmpeg. on_time(seconds_of_output_done) is called as it progresses."""
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-progress", "pipe:1", "-nostats", *args]
    p = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    err = []
    reader = threading.Thread(target=lambda: err.extend(p.stderr), daemon=True)
    reader.start()
    for line in p.stdout:
        if on_time and line.startswith("out_time_us="):
            try:
                on_time(int(line.split("=", 1)[1]) / 1e6)
            except ValueError:
                pass
    p.wait(); reader.join(); p.stdout.close(); p.stderr.close()
    if p.returncode:
        raise FFError("".join(err)[-1500:])
    return "".join(err)


def _capture(args):
    return subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", *args], capture_output=True, text=True).stderr


def probe(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path], capture_output=True, text=True)
    if r.returncode:
        raise FFError("Could not read this file: " + r.stderr[-300:])
    j = json.loads(r.stdout)
    v = next((s for s in j["streams"] if s["codec_type"] == "video" and s.get("disposition", {}).get("attached_pic", 0) == 0), None)
    info = {"dur": float(j["format"].get("duration") or 0), "has_audio": any(s["codec_type"] == "audio" for s in j["streams"]),
            "has_video": v is not None, "w": 0, "h": 0, "fps": 30.0}
    if v:
        w, h = int(v["width"]), int(v["height"])
        rot = int(float(v.get("tags", {}).get("rotate", 0) or 0)) or next((int(s["rotation"]) for s in v.get("side_data_list", []) if "rotation" in s), 0)
        if abs(rot) in (90, 270):
            w, h = h, w
        n, _, d = (v.get("r_frame_rate") or "30/1").partition("/")
        info.update(w=w, h=h, fps=round(float(n) / float(d or 1), 2) if float(d or 1) else 30.0)
    return info


def detect_silence(path, min_silence=0.5, db=-35):
    err = _capture(["-i", path, "-vn", "-af", f"silencedetect=noise={db}dB:d={min_silence}", "-f", "null", "-"])
    dur = probe(path)["dur"]
    out, start = [], None
    for line in err.splitlines():
        m = re.search(r"silence_start: (-?[\d.]+)", line)
        if m:
            start = max(0.0, float(m.group(1)))
        m = re.search(r"silence_end: ([\d.]+)", line)
        if m and start is not None:
            out.append([round(start, 3), round(float(m.group(1)), 3)]); start = None
    if start is not None:
        out.append([round(start, 3), round(dur, 3)])
    return out


def detect_scenes(path, threshold=0.35):
    err = _capture(["-i", path, "-an", "-vf", f"scale=320:-2,select='gt(scene,{threshold})',showinfo", "-f", "null", "-"])
    return [round(float(m), 2) for m in re.findall(r"pts_time:([\d.]+)", err)]


def thumb(path, t, out, width=320):
    run(["-ss", str(max(0, t)), "-i", path, "-frames:v", "1", "-vf", f"scale={width}:-2", out])
