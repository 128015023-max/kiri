"""Builds an ASS subtitle file: word-by-word captions, highlighted words, normal lines, and text overlays."""
import re


def ass_time(t):
    t = max(0.0, t)
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}"


def ass_color(hexs, alpha=0):
    h = hexs.lstrip("#")
    return f"&H{alpha:02X}{h[4:6]}{h[2:4]}{h[0:2]}".upper()


def esc(s):
    return re.sub(r"[{}\\]", "", str(s)).replace("\n", "\\N")


def group_words(words, max_words=4, max_gap=0.7):
    groups, cur = [], []
    for w in words:
        if cur and (len(cur) >= max_words or w["s"] - cur[-1]["e"] > max_gap or re.search(r"[.!?]$", cur[-1]["w"])):
            groups.append(cur); cur = []
        cur.append(w)
    if cur:
        groups.append(cur)
    return groups


def _norm(w):
    return re.sub(r"[^\w]", "", w).lower()


def build_ass(words, style, W, H, safe=(0.1, 0.2), texts=(), line_texts=None):
    """style: mode (words|highlight|lines), font, size (fraction of height), color, highlight_color, emphasis, position,
    uppercase, max_words. line_texts: replacement text per group (used for translated captions)."""
    s = style or {}
    mode = s.get("mode", "highlight")
    size = int(H * float(s.get("size", 0.085 if mode == "words" else 0.055)))
    pos = s.get("position", "bottom")
    align, margin = {"bottom": (2, int(H * safe[1])), "top": (8, int(H * safe[0])), "center": (5, 0)}.get(pos, (2, int(H * safe[1])))
    col, hi = s.get("color", "#FFFFFF"), s.get("highlight_color", "#FFD23F")
    emph = {_norm(x) for x in s.get("emphasis", [])}
    font = re.sub(r"[^A-Za-z0-9 \-]", "", str(s.get("font", "Arial")))[:40] or "Arial"
    up = bool(s.get("uppercase", mode == "words"))
    head = (f"[Script Info]\nScriptType: v4.00+\nPlayResX: {W}\nPlayResY: {H}\nWrapStyle: 0\n\n[V4+ Styles]\n"
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, "
            "ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
            f"Style: Cap,{font},{size},{ass_color(col)},&H000000FF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,{max(2, size // 12)},0,{align},{int(W * .06)},{int(W * .06)},{margin},1\n"
            f"Style: Title,{font},{int(H * .07)},&H00FFFFFF,&H000000FF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,{max(2, size // 12)},0,5,{int(W * .06)},{int(W * .06)},0,1\n\n"
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n")
    ev = []

    def txt(w):
        t = esc(w["w"]); t = t.upper() if up else t
        return t

    def colored(t, c):
        return f"{{\\c{ass_color(c)}}}{t}{{\\c{ass_color(col)}}}"

    groups = group_words(words, 1 if mode == "words" else int(s.get("max_words", 4)))
    for gi, g in enumerate(groups):
        if line_texts is not None and gi < len(line_texts):          # translated captions: whole line at once
            ev.append((g[0]["s"], g[-1]["e"] + 0.15, esc(line_texts[gi]))); continue
        if mode == "lines":
            ev.append((g[0]["s"], g[-1]["e"] + 0.15, " ".join(colored(txt(w), hi) if _norm(w["w"]) in emph else txt(w) for w in g)))
        elif mode == "words":
            for w in g:
                t = colored(txt(w), hi) if _norm(w["w"]) in emph else txt(w)
                ev.append((w["s"], max(w["e"], w["s"] + 0.12), "{\\fscx70\\fscy70\\t(0,90,\\fscx100\\fscy100)}" + t))
        else:                                                         # highlight: the spoken word lights up
            for i, w in enumerate(g):
                end = g[i + 1]["s"] if i + 1 < len(g) else w["e"] + 0.15
                parts = [colored(txt(x), hi) if (j == i or _norm(x["w"]) in emph) else txt(x) for j, x in enumerate(g)]
                ev.append((w["s"], max(end, w["s"] + 0.1), " ".join(parts)))
    lines = [f"Dialogue: 0,{ass_time(a)},{ass_time(b)},Cap,,0,0,0,,{t}" for a, b, t in ev]
    for x in texts:
        an = {"top": 8, "bottom": 2}.get(x.get("position"), 5)
        anim = {"pop": "\\fscx60\\fscy60\\t(0,180,\\fscx100\\fscy100)\\fad(120,150)", "fade": "\\fad(300,300)"}.get(x.get("animation", "pop"), "")
        c = ass_color(x.get("color", "#FFFFFF")); sz = int(H * float(x.get("size", 0.07)))
        lines.append(f"Dialogue: 1,{ass_time(x['start'])},{ass_time(x['end'])},Title,,0,0,0,,{{\\an{an}\\c{c}\\fs{sz}{anim}}}{esc(x['text'])}")
    return head + "\n".join(lines) + "\n"
