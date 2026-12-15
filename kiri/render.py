"""Turns the project into a video with ffmpeg: one pass per segment, a join (with optional transitions),
then a final pass for colour, captions and audio mixing."""
import math
import os
import shutil

from . import captions, ffx, model, ops


class RenderError(Exception):
    pass


def target(p, quality):
    ex = p["g"]["export"]; pf = ops.PLATFORMS[ex.get("platform", "youtube")]
    aspect = ex.get("aspect", pf["aspect"]); W, H = ops.ASPECTS[aspect]
    T = dict(W=W, H=H, fps=pf["fps"], crf=pf["crf"], preset="medium", abr=pf["abr"], safe=pf["safe"], aspect=aspect)
    if quality == "preview":
        T.update(W=W // 4 * 2, H=H // 4 * 2, crf=29, preset="ultrafast")
    return T


def atempo(f):
    out = []
    while f > 2.0:
        out.append("atempo=2.0"); f /= 2
    while f < 0.5:
        out.append("atempo=0.5"); f /= 0.5
    return out + [f"atempo={f:.4f}"]


def color_vf(c):
    f = []
    eq = [f"{k}={c[k]:g}" for k in ("brightness", "contrast", "saturation", "gamma") if k in c]
    if eq:
        f.append("eq=" + ":".join(eq))
    if "temperature" in c:
        f.append(f"colortemperature=temperature={int(c['temperature'])}")
    return f


def reframe(mode, W, H):
    if mode == "crop":
        return f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H}"
    if mode == "fit":
        return f"scale={W}:{H}:force_original_aspect_ratio=decrease,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:black"
    return (f"split[a][b];[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},gblur=sigma=30[bg];"
            f"[b]scale={W}:{H}:force_original_aspect_ratio=decrease[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2")


def pick_mode(p, c, T):
    m = p["g"]["export"].get("mode")
    if m:
        return m
    return "crop" if abs(math.log((c["w"] / c["h"]) / (T["W"] / T["H"]))) < 0.12 else "blur_pad"


def render_segment(p, seg, i, T, workdir, tools):
    c = p["clips"][seg["clip"]]; fx = seg["fx"]; W, H, fps = T["W"], T["H"], T["fps"]
    src_dur = seg["end"] - seg["start"]; out_dur = src_dur / seg["speed"]; pre = []
    if fx.get("stabilize") and ffx.has_filter("vidstabdetect"):
        trf = f"seg_{i}.trf"
        ffx.run(["-ss", f"{seg['start']:.3f}", "-t", f"{src_dur:.3f}", "-i", c["path"], "-an", "-vf", f"vidstabdetect=result={trf}", "-f", "null", "-"], cwd=workdir)
        pre.append(f"vidstabtransform=input={trf}:smoothing=12,unsharp=5:5:0.8")
    g = "[0:v]" + ",".join(pre + [reframe(pick_mode(p, c, T), W, H)]) if pre else "[0:v]" + reframe(pick_mode(p, c, T), W, H)
    key = fx.get("chromakey")
    if key:
        k = lambda h: "0x" + h.lstrip("#")
        g += (f",format=yuva420p,chromakey={k(key['color'])}:{key['similarity']:g}:{key['blend']:g}[fg];"
              f"color=c={k(key['background'])}:s={W}x{H}:r={fps}[bgc];[bgc][fg]overlay=shortest=1")
    post = color_vf(fx.get("color", {}))
    if fx.get("blur"):
        post.append(f"gblur=sigma={fx['blur']:g}")
    if seg["speed"] != 1:
        post.append(f"setpts=PTS/{seg['speed']:g}")
    post.append(f"fps={fps}")
    z = fx.get("zoom")
    if z and z[1] != z[0] or z and z[0] != 1:
        n = max(1, round(out_dur * fps))
        post.append(f"zoompan=z='{z[0]:g}+({z[1]:g}-{z[0]:g})*on/{n}':d=1:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={W}x{H}:fps={fps}")
    post.append("setsar=1,format=yuv420p")
    g += "," + ",".join(post) + "[v]"
    cmd = ["-ss", f"{seg['start']:.3f}", "-t", f"{src_dur:.3f}", "-i", c["path"]]
    if c["has_audio"]:
        a = [] + ([f"volume={fx['volume_db']:g}dB"] if fx.get("volume_db") else []) + (atempo(seg["speed"]) if seg["speed"] != 1 else [])
        ag = "[0:a]" + ",".join(a + ["aresample=48000,aformat=channel_layouts=stereo"]) + "[a]"
    else:
        cmd += ["-f", "lavfi", "-t", f"{out_dur:.3f}", "-i", "anullsrc=r=48000:cl=stereo"]
        ag = "[1:a]aresample=48000,aformat=channel_layouts=stereo[a]"
    out = f"seg_{i}.mp4"
    ffx.run(cmd + ["-filter_complex", g + ";" + ag, "-map", "[v]", "-map", "[a]", "-t", f"{out_dur:.3f}", "-c:v", "libx264", "-preset", T["preset"],
                   "-crf", str(T["crf"]), "-pix_fmt", "yuv420p", "-r", str(fps), "-c:a", "aac", "-b:a", T["abr"], "-ar", "48000", "-ac", "2", "-movflags", "+faststart", out], cwd=workdir)
    return out, out_dur


def join(files, durs, tr, T, workdir):
    out = "joined.mp4"
    if len(files) == 1:
        shutil.copy(os.path.join(workdir, files[0]), os.path.join(workdir, out)); return out, durs[0]
    d = min(tr["duration"], min(durs) / 2 - 0.05) if tr else 0
    if not tr or d < 0.1:
        with open(os.path.join(workdir, "concat.txt"), "w") as f:
            f.write("".join(f"file '{x}'\n" for x in files))
        ffx.run(["-f", "concat", "-safe", "0", "-i", "concat.txt", "-c", "copy", out], cwd=workdir)
        return out, sum(durs)
    ins, v, a, pv, pa, cum = [], "", "", "0:v", "0:a", durs[0]
    for x in files:
        ins += ["-i", x]
    for k in range(1, len(files)):
        v += f"[{pv}][{k}:v]xfade=transition={tr['type']}:duration={d:g}:offset={cum - d:.3f}[v{k}];"
        a += f"[{pa}][{k}:a]acrossfade=d={d:g}[a{k}];"
        pv, pa, cum = f"v{k}", f"a{k}", cum + durs[k] - d
    n = len(files) - 1
    ffx.run(ins + ["-filter_complex", (v + a).rstrip(";"), "-map", f"[v{n}]", "-map", f"[a{n}]", "-c:v", "libx264", "-preset", T["preset"], "-crf", str(T["crf"]),
                   "-pix_fmt", "yuv420p", "-r", str(T["fps"]), "-c:a", "aac", "-b:a", T["abr"], "-ar", "48000", "-ac", "2", out], cwd=workdir)
    return out, cum


def afade_chain(total, fade, music=False):
    return []


def final_pass(p, joined, total, T, workdir, out_name, tools, on_time=None):
    g, W, H = p["g"], T["W"], T["H"]; a = g["audio"]; vf = []
    if g["auto_levels"] and ffx.has_filter("normalize"):
        vf.append("normalize=smoothing=30")
    vf += color_vf(g["color"])
    if g["grade"]:
        vf.append(ops.GRADES[g["grade"]])
    if g["lut"]:
        asset = p["assets"][g["lut"]]; name = "lut" + os.path.splitext(asset["path"])[1].lower()
        shutil.copy(asset["path"], os.path.join(workdir, name)); vf.append(f"lut3d={name}")
    f = g["fade"]
    if f.get("in"):
        vf.append(f"fade=t=in:st=0:d={f['in']:g}")
    if f.get("out"):
        vf.append(f"fade=t=out:st={max(0, total - f['out']):.3f}:d={f['out']:g}")
    cap = g["captions"]
    if cap or g["texts"]:
        words, line_texts = [], None
        if cap:
            tr = g["transition"]; d = min(tr["duration"], 1.0) if tr and len(p["timeline"]) > 1 else 0
            for cid in {s["clip"] for s in p["timeline"]}:
                if not p["clips"][cid].get("transcript") and p["clips"][cid]["has_audio"]:
                    p["clips"][cid]["transcript"] = tools.transcribe(p["clips"][cid]["path"], cap.get("language", "auto"))
            words = model.timeline_words(p, d)
            if not words:
                raise RenderError("Captions need speech in the video, and I could not find any words.")
            if cap.get("translate_to"):
                groups = captions.group_words(words, int(cap.get("max_words", 4)))
                line_texts = tools.translate([" ".join(w["w"] for w in grp) for grp in groups], cap["translate_to"])
                cap = dict(cap, mode="lines")
        with open(os.path.join(workdir, "caps.ass"), "w", encoding="utf-8") as fh:
            fh.write(captions.build_ass(words, cap, W, H, T["safe"], g["texts"], line_texts))
        vf.append("subtitles=caps.ass")
    # ----- audio -----
    ins, parts, cur, n = [], [], "v0", 0
    base = []
    if a.get("denoise"):
        base.append(f"afftdn=nr={8 + a['denoise'] * 22:.0f}:nf=-35")
    if a.get("voice"):
        base.append("highpass=f=90,lowpass=f=14000,acompressor=threshold=-20dB:ratio=3:attack=5:release=80:makeup=2,equalizer=f=3000:t=q:w=1:g=2")
    parts.append("[0:a]" + (",".join(base) or "anull") + f"[{cur}]")
    idx = 1
    ms = lambda s: int(s * 1000)
    for vo in g["voiceover"]:
        ins += ["-i", p["assets"][vo["asset"]]["path"]]; n += 1
        parts += [f"[{idx}:a]volume={vo['volume_db']:g}dB,adelay={ms(vo['at'])}|{ms(vo['at'])},aresample=48000[vo{n}]",
                  f"[{cur}][vo{n}]amix=inputs=2:duration=first:normalize=0[v{n}]"]
        cur = f"v{n}"; idx += 1
    mu = g["music"]
    if mu:
        ins += ["-stream_loop", "-1", "-i", p["assets"][mu["asset"]]["path"]]
        parts.append(f"[{idx}:a]aresample=48000,volume={mu['volume_db']:g}dB,atrim=0:{total - mu['start']:.3f},asetpts=PTS-STARTPTS,"
                     f"afade=t=in:d=1,afade=t=out:st={max(0, total - mu['start'] - mu['fade_out']):.3f}:d={max(mu['fade_out'], 0.01):g},"
                     f"adelay={ms(mu['start'])}|{ms(mu['start'])}[mus]")
        if mu["duck"]:
            parts += [f"[{cur}]asplit=2[vk][vs]", "[mus][vs]sidechaincompress=threshold=0.03:ratio=10:attack=15:release=400[duck]",
                      "[vk][duck]amix=inputs=2:duration=first:normalize=0[mix]"]
        else:
            parts.append(f"[{cur}][mus]amix=inputs=2:duration=first:normalize=0[mix]")
        cur = "mix"; idx += 1
    for s in g["sfx"]:
        ins += ["-i", p["assets"][s["asset"]]["path"]]; n += 1
        parts += [f"[{idx}:a]aresample=48000,volume={s['volume_db']:g}dB,adelay={ms(s['at'])}|{ms(s['at'])}[sf{n}]",
                  f"[{cur}][sf{n}]amix=inputs=2:duration=first:normalize=0[m{n}]"]
        cur = f"m{n}"; idx += 1
    post = []
    if a.get("loudnorm"):
        post.append(f"loudnorm=I={a['loudnorm']:g}:TP=-1.5:LRA=11")
    if f.get("out"):
        post.append(f"afade=t=out:st={max(0, total - f['out']):.3f}:d={f['out']:g}")
    if f.get("in"):
        post.append(f"afade=t=in:d={f['in']:g}")
    parts.append(f"[{cur}]" + (",".join(post) or "anull") + "[aout]")
    out = os.path.join(workdir, out_name)
    vmap = ["-map", "0:v", "-c:v", "copy"]
    graph = ";".join(parts)
    if vf:
        graph = "[0:v]" + ",".join(vf + ["format=yuv420p"]) + "[vout];" + graph
        vmap = ["-map", "[vout]", "-c:v", "libx264", "-preset", T["preset"], "-crf", str(T["crf"]), "-pix_fmt", "yuv420p"]
    ffx.run(["-i", joined, *ins, "-filter_complex", graph, *vmap, "-map", "[aout]", "-c:a", "aac", "-b:a", T["abr"], "-ar", "48000", "-ac", "2",
             "-t", f"{total:.3f}", "-movflags", "+faststart", out_name], cwd=workdir, on_time=on_time)
    return out


def render(p, workdir, out_name, quality, tools, progress=lambda frac, label: None):
    if not p["timeline"]:
        raise RenderError("The timeline is empty. Upload a clip first.")
    os.makedirs(workdir, exist_ok=True)
    T = target(p, quality); n = len(p["timeline"]); files, durs = [], []
    for i, seg in enumerate(p["timeline"]):
        f, d = render_segment(p, seg, i, T, workdir, tools)
        files.append(f); durs.append(d); progress((i + 1) / (n + 2) * 0.6, f"Cutting part {i + 1} of {n}")
    progress(0.62, "Joining")
    joined, total = join(files, durs, p["g"]["transition"], T, workdir)
    progress(0.7, "Colour, captions and sound")
    out = final_pass(p, joined, total, T, workdir, out_name, tools, on_time=lambda t: progress(0.7 + 0.3 * min(1, t / max(total, 0.1)), "Colour, captions and sound"))
    progress(1.0, "Done")
    return out
