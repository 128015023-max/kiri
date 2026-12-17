import asyncio
import os
import shutil
import subprocess
import tempfile
import unittest

from aiohttp import FormData
from aiohttp.test_utils import TestClient, TestServer

from kiri import ffx, llm, planner
from kiri.server import State, make_app

HAVE_FF = ffx.available()
TMP = tempfile.mkdtemp(prefix="kiri_srv_")
TOKEN = "tok123"
UP2 = "/".join(["..", ".."])        # built at run time: a path that tries to climb out of the folder


class FakeTools:
    def silence(self, path, mn, db): return [[3.0, 5.0]]
    def scenes(self, path, th): return []
    def transcribe(self, path, language="auto"):
        return {"language": "en", "text": "hi there", "words": [{"w": "hi", "s": 0.2, "e": 0.5}, {"w": "there", "s": 0.6, "e": 1.0}], "segments": [{"s": 0.2, "e": 1.0, "text": "hi there"}]}


class ScriptedPlanner:
    def __init__(self, *plans): self.plans = list(plans); self.asked = []
    def plan(self, message, state, history=()):
        self.asked.append((message, state)); return self.plans.pop(0)


def tiny_clip(path):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25:duration=6", "-f", "lavfi", "-i", "sine=frequency=440:duration=6",
                    "-af", "volume=enable='between(t,3,5)':volume=0", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", path], check=True)


@unittest.skipUnless(HAVE_FF, "ffmpeg not installed")
class ServerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir = tempfile.mkdtemp(dir=TMP)
        self.planner = ScriptedPlanner()
        self.state = State(self.dir, self.planner); self.state.tools = FakeTools()
        self.client = TestClient(TestServer(make_app(self.state, TOKEN))); await self.client.start_server()
        self.clip = os.path.join(TMP, "c.mp4")
        if not os.path.exists(self.clip):
            tiny_clip(self.clip)

    async def asyncTearDown(self):
        await self.client.close()

    def q(self, path, extra=""):
        return f"{path}{'&' if '?' in path else '?'}t={TOKEN}{extra}"

    async def upload(self, name="c.mp4", data=None):
        f = FormData(); f.add_field("file", data if data is not None else open(self.clip, "rb"), filename=name)
        return await self.client.post(self.q("/api/upload"), data=f)

    async def test_everything_needs_the_token(self):
        for path in ("/", "/api/project", "/api/video", "/api/thumb?clip=c1"):
            self.assertEqual((await self.client.get(path)).status, 403, path)
            self.assertEqual((await self.client.get(path + ("&" if "?" in path else "?") + "t=wrong")).status, 403)
        self.assertEqual((await self.client.get(self.q("/"))).status, 200)
        self.assertEqual((await self.client.post("/api/chat", json={"message": "x"})).status, 403)

    async def test_upload_analyses_and_rejects_bad_files(self):
        r = await self.upload(); j = await r.json()
        self.assertEqual(r.status, 200); self.assertEqual(len(j["clips"]), 1); self.assertEqual(j["clips"][0]["silences"], 1); self.assertEqual(len(j["timeline"]), 1)
        self.assertEqual((await self.upload("evil.exe", b"MZ")).status, 400)
        self.assertEqual((await self.upload("fake.mp4", b"this is not a video")).status, 400)
        self.assertEqual(len(os.listdir(self.state.media)), 1)               # the bad file was cleaned up
        r = await self.upload(UP2 + "/x.cube", b"LUT_3D_SIZE 2\n"); self.assertEqual(r.status, 200)
        self.assertEqual((await r.json())["assets"][0]["kind"], "lut")

    async def test_chat_applies_ops_reports_failures_and_undo_works(self):
        await self.upload()
        self.planner.plans = [{"reply": "Tightening it.", "ops": [{"op": "remove_silence"}, {"op": "grade", "preset": "nonsense"}, {"op": "zoom", "from": 1, "to": 1.2}]}]
        j = await (await self.client.post(self.q("/api/chat"), json={"message": "tighten it"})).json()
        self.assertEqual([r["ok"] for r in j["results"]], [True, False, True]); self.assertTrue(j["can_undo"])
        self.assertLess(j["total"], 6)
        self.assertEqual(j["chat"][-1]["content"], "Tightening it.")
        j = await (await self.client.post(self.q("/api/undo"), json={})).json()
        self.assertEqual(j["total"], 6.0)
        self.assertEqual((await self.client.post(self.q("/api/chat"), json={"message": "  "})).status, 400)

    async def test_planner_errors_become_friendly_replies(self):
        await self.upload()
        class Broken:
            def plan(self, *a, **k): raise RuntimeError("Set the ANTHROPIC_API_KEY environment variable first")
        self.state.planner = Broken()
        j = await (await self.client.post(self.q("/api/chat"), json={"message": "hi"})).json()
        self.assertIn("ANTHROPIC_API_KEY", j["reply"])

    async def test_chat_without_clips_asks_for_one(self):
        j = await (await self.client.post(self.q("/api/chat"), json={"message": "edit"})).json()
        self.assertIn("Upload a video", j["reply"]); self.assertEqual(self.planner.asked, [])

    async def test_transcribe_then_continue_automatically(self):
        await self.upload()
        self.planner.plans = [{"reply": "Transcribing first.", "ops": [{"op": "transcribe"}]}, {"reply": "Captions on.", "ops": [{"op": "captions", "mode": "words"}]}]
        j = await (await self.client.post(self.q("/api/chat"), json={"message": "add captions"})).json()
        self.assertEqual(len(self.planner.asked), 2); self.assertTrue(j["clips"][0]["transcribed"]); self.assertEqual(j["settings"]["captions"]["mode"], "words")
        self.assertIsNotNone(self.planner.asked[1][1]["clips"]["c1"]["transcript"])     # the AI saw the transcript on the second round

    async def test_render_preview_thumb_and_download(self):
        await self.upload()
        self.planner.plans = [{"reply": "ok", "ops": [{"op": "export", "platform": "reels"}, {"op": "captions"}]}]
        await self.client.post(self.q("/api/chat"), json={"message": "reel with captions"})
        r = await self.client.post(self.q("/api/render"), json={"quality": "preview"}); self.assertEqual(r.status, 200)
        for _ in range(120):
            j = await (await self.client.get(self.q("/api/project"))).json()
            if j["job"]["status"] != "running":
                break
            await asyncio.sleep(0.5)
        self.assertEqual(j["job"]["status"], "done", j["job"])
        v = await self.client.get(self.q("/api/video", "&q=preview"))
        self.assertEqual((v.status, v.content_type), (200, "video/mp4"))
        info = ffx.probe(str(self.state.work / "preview" / "preview.mp4")); self.assertEqual((info["w"], info["h"]), (540, 960))
        self.assertEqual((await self.client.get(self.q("/api/video", "&q=final"))).status, 404)
        t = await self.client.get(self.q("/api/thumb?clip=c1", "&at=2")); self.assertEqual((t.status, t.content_type), (200, "image/jpeg"))
        self.assertEqual((await self.client.get(self.q("/api/thumb?clip=" + UP2 + "/other"))).status, 404)
        self.assertEqual((await self.client.post(self.q("/api/render"), json={"quality": UP2 + "/x"})).status, 400)

    async def test_render_empty_project_reports_error(self):
        await self.client.post(self.q("/api/render"), json={"quality": "preview"})
        j = await (await self.client.get(self.q("/api/project"))).json()
        self.assertEqual(j["job"]["status"], "error")

    async def test_provider_setting_and_automatic_switch_through_chat(self):
        class P(llm.Provider):
            paid = False
            model = "m"
            def __init__(s, id, reply): s.id, s.name, s.reply = id, id.title(), reply
            ready = property(lambda s: True)
            def call(s, system, messages, max_tokens):
                if isinstance(s.reply, Exception): raise s.reply
                return s.reply
        ch = llm.Chain([P("groq", llm.RateLimited("429", 30)), P("nim", '{"reply": "Warmed.", "ops": []}')])
        self.state.planner = planner.Planner(chain=ch)
        s = await (await self.client.get(self.q("/api/settings"))).json()
        self.assertEqual((s["mode"], [p["id"] for p in s["providers"]]), ("auto", ["groq", "nim"]))
        await self.upload()
        j = await (await self.client.post(self.q("/api/chat"), json={"message": "warm it"})).json()
        self.assertEqual(j["reply"], "Warmed.")                                       # Groq was limited, NIM answered
        s = await (await self.client.get(self.q("/api/settings"))).json()
        self.assertEqual((s["last"], s["providers"][0]["cooldown"] > 0, "Groq hit its limit" in s["note"]), ("nim", True, True))
        r = await self.client.post(self.q("/api/settings"), json={"mode": "groq"}); self.assertEqual((await r.json())["mode"], "groq")
        self.assertEqual((await self.client.post(self.q("/api/settings"), json={"mode": "bogus"})).status, 400)
        self.assertEqual((await self.client.get("/api/settings")).status, 403)


def tearDownModule():
    shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
