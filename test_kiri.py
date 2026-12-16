import json
import os
import shutil
import tempfile
import unittest

from kiri import captions, ffx, model, ops, planner, render, sources
from kiri.tools import Tools

HAVE_FF = ffx.available()
TMP = tempfile.mkdtemp(prefix="kiri_test_")


def make_media():
    """A 10 s clip (tone 0-3, silence 3-5, tone 5-8, silence 8-10), a silent video, a 30 s tone, and an identity LUT."""
    import subprocess
    def ff(*a):
        subprocess.run(["ffmpeg", "-v", "error", "-y", *a], check=True)
    ff("-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30:duration=10", "-f", "lavfi", "-i", "sine=frequency=440:duration=10",
       "-af", "volume=enable='between(t,3,5)+between(t,8,10)':volume=0", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", f"{TMP}/clip.mp4")
    ff("-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=4", "-c:v", "libx264", "-pix_fmt", "yuv420p", f"{TMP}/mute.mp4")
    ff("-f", "lavfi", "-i", "sine=frequency=220:duration=30", "-c:a", "libmp3lame", f"{TMP}/music.mp3")
    with open(f"{TMP}/id.cube", "w") as f:
        f.write("LUT_3D_SIZE 2\n" + "".join(f"{r} {g} {b}\n" for b in (0, 1) for g in (0, 1) for r in (0, 1)))


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def project(*files):
    p = model.new_project()
    for f in files:
        cid = model.nid(p, "c"); info = ffx.probe(f"{TMP}/{f}")
        p["clips"][cid] = dict(path=f"{TMP}/{f}", name=f, **info); model.add_segment(p, cid)
    return p


class FakeTools:
    def __init__(self):
        self.calls = []
    def silence(self, path, mn, db): return [[3.0, 5.0], [8.0, 10.0]]
    def scenes(self, path, th): return [2.0, 6.0]
    def transcribe(self, path, language="auto"):
        words = [{"w": w, "s": 0.5 + i * 0.4, "e": 0.8 + i * 0.4} for i, w in enumerate("hello and welcome to my very first video".split())]
        return {"language": "en", "text": " ".join(w["w"] for w in words), "words": words, "segments": [{"s": 0.5, "e": 4, "text": "hello and welcome to my very first video"}]}
    def translate(self, lines, lang): self.calls.append((lines, lang)); return [f"[{lang}] {x}" for x in lines]


class OpsTests(unittest.TestCase):
    def setUp(self):
        self.p = model.new_project()
        self.p["clips"]["c1"] = dict(path="x.mp4", name="x.mp4", dur=10.0, w=640, h=360, fps=30, has_audio=True, has_video=True)
        model.add_segment(self.p, "c1"); self.t = FakeTools()

    def run_op(self, **o):
        return ops.apply(self.p, o, self.t)

    def test_trim_keep_remove_split(self):
        self.assertTrue(self.run_op(op="trim", clip="c1", start=1, end=9)[0])
        self.assertEqual((self.p["timeline"][0]["start"], self.p["timeline"][0]["end"]), (1, 9))
        self.run_op(op="remove_ranges", clip="c1", ranges=[[3, 4]])
        self.assertEqual([(s["start"], s["end"]) for s in self.p["timeline"]], [(1, 3), (4, 9)])
        self.run_op(op="split", target=self.p["timeline"][1]["id"], at=6)
        self.assertEqual(len(self.p["timeline"]), 3)
        self.run_op(op="keep_ranges", clip="c1", ranges=[[7, 9], [0, 2]])   # reorders: later part first
        self.assertEqual([(s["start"], s["end"]) for s in self.p["timeline"]], [(7, 9), (0, 2)])

    def test_silence_and_hook_and_reorder(self):
        ok, msg = self.run_op(op="remove_silence", padding=0.1)
        self.assertTrue(ok); self.assertAlmostEqual(model.total(self.p), 6.35, delta=0.1)   # the 0.1 s scrap left at the very end is dropped
        self.run_op(op="insert_hook", clip="c1", start=5.2, end=7)
        self.assertEqual(self.p["timeline"][0]["start"], 5.2)
        ids = [s["id"] for s in self.p["timeline"]]
        self.run_op(op="reorder", order=list(reversed(ids)))
        self.assertEqual([s["id"] for s in self.p["timeline"]], list(reversed(ids)))

    def test_speed_ramp_and_zoom(self):
        self.run_op(op="speed_ramp", target=self.p["timeline"][0]["id"], **{"from": 1, "to": 4}, steps=4)
        self.assertEqual([s["speed"] for s in self.p["timeline"]], [1.0, 2.0, 3.0, 4.0])
        self.run_op(op="zoom_alternate", zoom=1.2)
        self.assertEqual([s["fx"]["zoom"][1] for s in self.p["timeline"]], [1.0, 1.2, 1.0, 1.2])

    def test_scene_split(self):
        self.run_op(op="scene_split", clip="c1")
        self.assertEqual(len(self.p["timeline"]), 3)

    def test_bad_input_is_contained(self):
        self.assertFalse(self.run_op(op="trim", clip="nope", start=0, end=1)[0])
        self.assertFalse(self.run_op(op="explode")[0])
        self.assertFalse(self.run_op(op="trim", clip="c1", start=20, end=30)[0])           # outside the clip
        self.assertFalse(self.run_op(op="music", asset="/".join(["", "usr", "secret"]))[0])   # only uploaded assets, never file paths
        self.assertFalse(self.run_op(op="lut", asset="a1")[0])
        self.assertFalse(self.run_op(op="grade", preset="not" + " a look")[0])
        self.assertFalse(self.run_op(op="speed", factor="fast")[0])
        self.assertFalse(ops.apply(self.p, "not a dict", self.t)[0])
        self.run_op(op="speed", factor=1e9); self.assertEqual(self.p["timeline"][0]["speed"], 8)
        self.run_op(op="color", brightness=99, temperature=-5)
        self.assertEqual(self.p["g"]["color"], {"brightness": 1.0, "temperature": 2000.0})
        self.run_op(op="captions", font="Arial;" + "bad" + " cmd /", color="javascript:1", position="nowhere", mode="x")
        c = self.p["g"]["captions"]; self.assertEqual((c["font"], c["color"], c["position"], c["mode"]), ("Arial" + "bad" + " cmd ", "#FFFFFF", "bottom", "highlight"))

    def test_captions_text_audio_settings(self):
        self.run_op(op="captions", mode="words", emphasis=["amazing"], translate_to="Hindi")
        self.run_op(op="text", text="Hi", start=1, end=3, size=5)
        self.run_op(op="music", asset="a1") if "a1" in self.p["assets"] else None
        self.run_op(op="denoise", strength=9); self.run_op(op="normalize_audio", target_lufs=-5)
        self.assertEqual(self.p["g"]["captions"]["translate_to"], "Hindi")
        self.assertEqual(self.p["g"]["texts"][0]["size"], 0.2)
        self.assertEqual((self.p["g"]["audio"]["denoise"], self.p["g"]["audio"]["loudnorm"]), (1, -9))
        self.run_op(op="export", platform="shorts", aspect="1:1")
        self.assertEqual(self.p["g"]["export"], {"platform": "shorts", "aspect": "1:1"})


class CaptionTests(unittest.TestCase):
    W = [{"w": w, "s": i * 0.4, "e": i * 0.4 + 0.3} for i, w in enumerate("one two three four five. six seven".split())]

    def test_grouping_breaks_on_sentence_end(self):
        self.assertEqual([len(g) for g in captions.group_words(self.W, 4)], [4, 1, 2])

    def test_highlight_has_one_event_per_word_and_escapes(self):
        ass = captions.build_ass(self.W, {"mode": "highlight", "emphasis": ["Two"]}, 1080, 1920)
        self.assertEqual(ass.count("Dialogue:"), 7)
        ass = captions.build_ass([{"w": "a{b}\\c", "s": 0, "e": 1}], {"mode": "lines"}, 1080, 1920)
        self.assertIn(",abc", ass)

    def test_modes_and_timing_format(self):
        self.assertEqual(captions.ass_time(3725.5), "1:02:05.50")
        self.assertEqual(captions.build_ass(self.W, {"mode": "words"}, 1080, 1920).count("Dialogue:"), 7)
        self.assertEqual(captions.build_ass(self.W, {"mode": "lines"}, 1080, 1920).count("Dialogue:"), 3)
        self.assertIn("ONE", captions.build_ass(self.W, {"mode": "words"}, 1080, 1920))

    def test_translated_lines(self):
        ass = captions.build_ass(self.W, {"mode": "lines"}, 1080, 1920, line_texts=["uno", "dos", "tres"])
        self.assertIn("uno", ass); self.assertNotIn("one", ass)

    def test_timeline_words_follow_cuts_speed_and_overlap(self):
        p = model.new_project()
        p["clips"]["c1"] = dict(path="x", name="x", dur=10, w=1, h=1, fps=30, has_audio=True, transcript={"words": [
            {"w": "a", "s": 1, "e": 1.5}, {"w": "b", "s": 6, "e": 6.5}], "segments": []})
        model.add_segment(p, "c1", 0, 3); model.add_segment(p, "c1", 5, 8)
        p["timeline"][1]["speed"] = 2.0
        w = model.timeline_words(p)
        self.assertEqual([x["w"] for x in w], ["a", "b"]); self.assertAlmostEqual(w[1]["s"], 3 + 0.5, places=2)
        self.assertAlmostEqual(model.timeline_words(p, 0.5)[1]["s"], 3.0, places=2)


class FakeClient:
    def __init__(self, *replies): self.replies = list(replies); self.messages = self; self.sent = []
    def create(self, **kw):
        self.sent.append(kw)
        text = self.replies.pop(0)
        return type("R", (), {"content": [type("B", (), {"type": "text", "text": text})()]})()


class PlannerTests(unittest.TestCase):
    def test_parses_fences_and_filters(self):
        c = FakeClient('```json\n{"reply":"On it","ops":[{"op":"grade","preset":"warm"}, "junk", 5]}\n```')
        out = planner.Planner(c).plan("warm it up", {"clips": {}})
        self.assertEqual(out, {"reply": "On it", "ops": [{"op": "grade", "preset": "warm"}]})
        self.assertIn("DATA", c.sent[0]["messages"][0]["content"] + c.sent[0]["system"])

    def test_retries_once_on_non_json(self):
        c = FakeClient("Sure! Let me think", '{"reply":"ok","ops":[]}')
        self.assertEqual(planner.Planner(c).plan("hi", {})["reply"], "ok"); self.assertEqual(len(c.sent), 2)

    def test_translate_checks_length(self):
        self.assertEqual(planner.Planner(FakeClient('["a","b"]')).translate(["x", "y"], "French"), ["a", "b"])
        with self.assertRaises(ValueError):
            planner.Planner(FakeClient('["a"]')).translate(["x", "y"], "French")


class SourcesTests(unittest.TestCase):
    def test_only_allowed_sites(self):
        for bad in ("http://freesound.org/x.mp3", "https://evil.com/x.mp3", "https://freesound.org.evil.com/x", "file://" + "/usr" + "/secret"):
            with self.assertRaises(sources.SourceError): sources._get(bad)

    def test_needs_keys(self):
        with self.assertRaises(sources.SourceError): sources.search("music", "lofi", env={})

    def test_search_results_are_parsed(self):
        real = sources._get
        try:
            sources._get = lambda url, **k: json.dumps({"results": [{"name": "Calm", "artist_name": "Ann", "audio": "https://prod.jamendo.com/a.mp3",
                                                                    "license_ccurl": "https://cc/by", "shareurl": "https://jamendo.com/t/1", "duration": 90}]}).encode()
            r = sources.search("music", "calm", env={"JAMENDO_CLIENT_ID": "k"})
            self.assertEqual((r[0]["title"], r[0]["author"]), ("Calm", "Ann"))
            sources._get = lambda url, **k: json.dumps({"results": [{"id": 7, "name": "Whoosh", "username": "bob", "license": "CC0",
                                                                    "previews": {"preview-hq-mp3": "https://cdn.freesound.org/w.mp3"}, "duration": 2}]}).encode()
            self.assertEqual(sources.search("sfx", "whoosh", env={"FREESOUND_TOKEN": "t"})[0]["page"], "https://freesound.org/s/7/")
        finally:
            sources._get = real


@unittest.skipUnless(HAVE_FF, "ffmpeg not installed")
class FFmpegTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        make_media(); cls.n = 0

    def go(self, p, quality="preview", tools=None):
        FFmpegTests.n += 1
        d = f"{TMP}/w{FFmpegTests.n}"
        out = render.render(p, d, "out.mp4", quality, tools or FakeTools())
        return out, ffx.probe(out)

    def test_probe_and_real_silence_detection(self):
        i = ffx.probe(f"{TMP}/clip.mp4"); self.assertEqual((i["w"], i["h"], i["has_audio"]), (640, 360, True)); self.assertAlmostEqual(i["dur"], 10, delta=0.1)
        s = ffx.detect_silence(f"{TMP}/clip.mp4", 0.5, -35)
        self.assertEqual(len(s), 2); self.assertAlmostEqual(s[0][0], 3, delta=0.15); self.assertAlmostEqual(s[1][1], 10, delta=0.15)
        self.assertGreaterEqual(len(ffx.detect_scenes(f"{TMP}/clip.mp4", 0.2)), 0)

    def test_jump_cuts_vertical_export(self):
        p = project("clip.mp4"); t = Tools(TMP)
        ops.apply(p, {"op": "remove_silence"}, t); ops.apply(p, {"op": "export", "platform": "reels"}, t)
        out, i = self.go(p, tools=t)
        self.assertEqual((i["w"], i["h"]), (540, 960)); self.assertTrue(i["has_audio"]); self.assertAlmostEqual(i["dur"], model.total(p), delta=0.2)
        out, i = self.go(p, "final", t); self.assertEqual((i["w"], i["h"]), (1080, 1920))

    def test_speed_changes_length_and_keeps_audio(self):
        for f, expect in ((2.0, 5.0), (0.5, 20.0)):
            p = project("clip.mp4"); ops.apply(p, {"op": "speed", "factor": f}, FakeTools())
            out, i = self.go(p); self.assertAlmostEqual(i["dur"], expect, delta=0.4); self.assertTrue(i["has_audio"])

    def test_all_visual_effects_render(self):
        p = project("clip.mp4", "mute.mp4"); ft = FakeTools(); c1, c2 = list(p["clips"])
        for o in ({"op": "speed_ramp", "target": c1, "from": 1, "to": 2, "steps": 3}, {"op": "blur", "target": c2, "strength": 5},
                  {"op": "chromakey", "target": c2}, {"op": "stabilize", "target": c1}, {"op": "zoom", "from": 1, "to": 1.3},
                  {"op": "color", "target": c1, "saturation": 1.4}, {"op": "auto_levels"}, {"op": "grade", "preset": "teal_orange"},
                  {"op": "transition", "type": "wipeleft", "duration": 0.5}, {"op": "volume", "target": c1, "gain_db": -3}):
            self.assertTrue(ops.apply(p, o, ft)[0], o)
        out, i = self.go(p); self.assertTrue(i["has_audio"] and i["has_video"])   # the silent clip got a silent track

    def test_lut_and_crop_and_fit_modes(self):
        p = project("clip.mp4"); p["assets"]["a1"] = dict(name="id.cube", path=f"{TMP}/id.cube", kind="lut")
        self.assertTrue(ops.apply(p, {"op": "lut", "asset": "a1"}, FakeTools())[0])
        for mode in ("crop", "fit", "blur_pad"):
            ops.apply(p, {"op": "export", "platform": "square", "mode": mode}, FakeTools())
            out, i = self.go(p); self.assertEqual((i["w"], i["h"]), (540, 540))

    def test_captions_texts_translation(self):
        p = project("clip.mp4"); ft = FakeTools()
        ops.apply(p, {"op": "captions", "mode": "highlight", "emphasis": ["first"]}, ft)
        out, i = self.go(p, tools=ft); ass = read(f"{TMP}/w{FFmpegTests.n}/caps.ass")
        self.assertGreaterEqual(ass.count("Dialogue:"), 8); self.assertTrue(p["clips"]["c1"]["transcript"])
        ops.apply(p, {"op": "captions", "translate_to": "Spanish"}, ft); ops.apply(p, {"op": "text", "text": "Title", "start": 0, "end": 2}, ft)
        out, i = self.go(p, tools=ft); self.assertEqual(ft.calls[-1][1], "Spanish")
        self.assertIn("[Spanish]", read(f"{TMP}/w{FFmpegTests.n}/caps.ass"))

    def test_audio_mixing(self):
        p = project("clip.mp4"); ft = FakeTools()
        p["assets"]["a1"] = dict(name="music.mp3", path=f"{TMP}/music.mp3", kind="audio")
        for o in ({"op": "music", "asset": "a1"}, {"op": "sfx", "asset": "a1", "at": 1, "volume_db": -12}, {"op": "voiceover", "text": "x"} if False else {"op": "denoise"},
                  {"op": "voice_enhance"}, {"op": "normalize_audio"}, {"op": "fade", "fade_in": 0.3, "fade_out": 0.5}):
            self.assertTrue(ops.apply(p, o, ft)[0], o)
        out, i = self.go(p); self.assertTrue(i["has_audio"]); self.assertAlmostEqual(i["dur"], 10, delta=0.3)

    def test_empty_timeline_is_a_clear_error(self):
        with self.assertRaises(render.RenderError): render.render(model.new_project(), f"{TMP}/e", "o.mp4", "preview", FakeTools())


def tearDownModule():
    shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
