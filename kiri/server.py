"""The local web app: upload clips, chat with the AI, preview, export. It only listens on your own computer and
every request needs the secret token from the link printed in the terminal."""
import asyncio
import copy
import hmac
import json
import os
import re
import threading
from pathlib import Path

from aiohttp import web

from . import ffx, model, ops, render
from .tools import Tools

VIDEO = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
AUDIO = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"}
LUT = {".cube", ".3dl"}
WEB = Path(__file__).resolve().parent.parent / "web"


class State:
    def __init__(self, root, planner):
        self.root = Path(root); self.media = self.root / "media"; self.work = self.root / "work"; self.thumbs = self.root / "thumbs"
        for d in (self.media, self.work, self.thumbs):
            d.mkdir(parents=True, exist_ok=True)
        self.p = model.new_project(); self.undo = []; self.chat = []; self.planner = planner
        self.job = {"status": "idle"}; self.lock = threading.RLock(); self.tools = Tools(str(self.work), llm=planner)

    # ----- media -----
    def add_media(self, path, name):
        ext = Path(name).suffix.lower()
        with self.lock:
            if ext in LUT:
                aid = model.nid(self.p, "a"); self.p["assets"][aid] = {"name": name, "path": str(path), "kind": "lut"}; return f"Added LUT {name} (asset {aid})"
        info = ffx.probe(str(path))
        if ext in AUDIO or not info["has_video"]:
            with self.lock:
                aid = model.nid(self.p, "a"); self.p["assets"][aid] = {"name": name, "path": str(path), "kind": "audio"}
            return f"Added audio {name} (asset {aid})"
        sil = ffx.detect_silence(str(path), 0.5, -35) if info["has_audio"] else []
        sc = ffx.detect_scenes(str(path), 0.35)
        with self.lock:
            self.undo.append(copy.deepcopy(self.p))
            cid = model.nid(self.p, "c"); self.p["clips"][cid] = {"path": str(path), "name": name, "silences": sil, "scenes": sc, **info}
            model.add_segment(self.p, cid)
        return f"Added clip {name} ({info['dur']:.1f}s)"

    # ----- chat -----
    def chat_turn(self, msg):
        with self.lock:
            self.chat.append({"role": "user", "content": msg})
            if not self.p["clips"]:
                return self._say("Upload a video clip first (use the Media box), then tell me what you want.", [])
            snap = copy.deepcopy(self.p)
        results, reply, changed = [], "", False
        try:
            for rnd in range(3):
                with self.lock:                                  # the lock is NOT held while the AI thinks, so the page stays responsive
                    state, history = model.summary(self.p), list(self.chat[:-1])
                plan = self.planner.plan(msg if rnd == 0 else "The transcript is ready. Now carry out the user's original request.", state, history)
                reply = plan["reply"] or reply; only_transcribe = len(plan["ops"]) == 1 and plan["ops"][0].get("op") == "transcribe"; ok_any = False
                for o in plan["ops"]:
                    with self.lock:
                        ok, text = ops.apply(self.p, o, self.tools)
                    results.append({"ok": ok, "text": text}); changed |= ok; ok_any |= ok
                if not (only_transcribe and ok_any):
                    break
        except Exception as e:  # network, missing key, bad AI reply ...
            with self.lock:
                if changed:
                    self.undo.append(snap)
            return self._say(f"I couldn't finish: {e}", results)
        with self.lock:
            if changed:
                self.undo.append(snap); del self.undo[:-30]
            return self._say(reply or ("Done." if changed else "Okay."), results)

    def _say(self, text, results):
        self.chat.append({"role": "assistant", "content": text, "results": results})
        return {"reply": text, "results": results}

    # ----- render -----
    def start_render(self, quality):
        with self.lock:
            if self.job.get("status") == "running":
                return False
            if not self.p["timeline"]:
                self.job = {"status": "error", "error": "The timeline is empty. Upload a clip first."}; return True
            p = copy.deepcopy(self.p); self.job = {"status": "running", "progress": 0, "label": "Starting", "quality": quality}
        name = f"{quality}.mp4"; wd = str(self.work / quality)

        def cb(frac, label):
            self.job.update(progress=round(frac, 3), label=label)

        def work():
            try:
                out = render.render(p, wd, name, quality, self.tools, cb)
                with self.lock:
                    for cid, c in p["clips"].items():       # keep transcripts found while rendering
                        if c.get("transcript") and not self.p["clips"][cid].get("transcript"):
                            self.p["clips"][cid]["transcript"] = c["transcript"]
                    self.job = {"status": "done", "file": name, "quality": quality, "progress": 1.0, "credits": bool(p["credits"])}
                if p["credits"]:
                    Path(wd, "credits.txt").write_text("\n".join(f"{c['title']} by {c.get('author') or 'unknown'} ({c.get('license') or 'see page'}) {c.get('page') or ''}" for c in p["credits"]), encoding="utf-8")
            except Exception as e:
                self.job = {"status": "error", "error": str(e)[-900:]}
        threading.Thread(target=work, daemon=True).start()
        return True

    def view(self):
        with self.lock:
            p = self.p
            return {"clips": [{"id": k, "name": c["name"], "dur": round(c["dur"], 1), "w": c["w"], "h": c["h"], "audio": c["has_audio"],
                               "silences": len(c.get("silences", [])), "transcribed": bool(c.get("transcript"))} for k, c in p["clips"].items()],
                    "assets": [{"id": k, "name": a["name"], "kind": a["kind"]} for k, a in p["assets"].items()],
                    "timeline": [{"id": s["id"], "clip": s["clip"], "start": round(s["start"], 2), "end": round(s["end"], 2), "speed": s["speed"],
                                  "dur": round(model.seg_dur(s), 2), "fx": list(s["fx"])} for s in p["timeline"]],
                    "total": round(model.total(p), 1), "settings": p["g"], "chat": self.chat[-60:], "job": self.job, "can_undo": bool(self.undo)}


def make_app(state, token):
    @web.middleware
    async def auth(request, handler):
        if request.path == "/" or request.path.startswith("/api/"):
            given = request.query.get("t") or request.headers.get("X-Kiri-Token", "")
            if not hmac.compare_digest(given.encode(), token.encode()):
                raise web.HTTPForbidden(text="Open Kiri from the link printed in the terminal.")
        return await handler(request)

    loop_run = lambda fn, *a: asyncio.get_running_loop().run_in_executor(None, fn, *a)
    async def ok():
        return web.json_response(await loop_run(state.view))     # never blocks the web server while a long job holds the lock

    async def index(request):
        return web.FileResponse(WEB / "index.html", headers={"Cache-Control": "no-store"})

    async def project(request):
        return await ok()

    async def upload(request):
        reader = await request.multipart(); field = await reader.next()
        if field is None or not field.filename:
            raise web.HTTPBadRequest(text="No file received.")
        name = re.sub(r"[^\w.\- ]", "_", os.path.basename(field.filename))[:120] or "file"
        ext = Path(name).suffix.lower()
        if ext not in VIDEO | AUDIO | LUT:
            raise web.HTTPBadRequest(text=f"Unsupported file type {ext or '(none)'}. Use mp4, mov, mkv, webm, mp3, wav, or a .cube LUT.")
        dest = state.media / f"{len(list(state.media.iterdir())) + 1}_{name}"
        with open(dest, "wb") as f:
            while True:
                chunk = await field.read_chunk(1 << 20)
                if not chunk:
                    break
                f.write(chunk)
        try:
            msg = await loop_run(state.add_media, dest, name)
        except ffx.FFError as e:
            dest.unlink(missing_ok=True); raise web.HTTPBadRequest(text=str(e))
        return web.json_response({**await loop_run(state.view), "message": msg})

    async def chat(request):
        msg = str((await request.json()).get("message", "")).strip()[:2000]
        if not msg:
            raise web.HTTPBadRequest(text="Say what you want to do.")
        out = await loop_run(state.chat_turn, msg)
        return web.json_response({**await loop_run(state.view), **out})

    async def undo(request):
        def do():
            with state.lock:
                if state.undo:
                    state.p = state.undo.pop()
        await loop_run(do)
        return await ok()

    async def settings_get(request):
        chain = getattr(state.planner, "chain", None)
        return web.json_response(chain.status() if chain else {"mode": "auto", "last": None, "note": "", "providers": []})

    async def settings_set(request):
        chain = getattr(state.planner, "chain", None)
        if chain is None:
            raise web.HTTPBadRequest(text="This planner has no provider setting.")
        try:
            chain.set_mode(str((await request.json()).get("mode", "")))
        except ValueError as e:
            raise web.HTTPBadRequest(text=str(e))
        return web.json_response(chain.status())

    async def start_render(request):
        q = (await request.json()).get("quality", "preview")
        if q not in ("preview", "final"):
            raise web.HTTPBadRequest(text="quality must be preview or final")
        if not await loop_run(state.start_render, q):
            raise web.HTTPConflict(text="A render is already running.")
        return await ok()

    async def video(request):
        q = request.query.get("q", "preview")
        path = state.work / q / f"{q}.mp4" if q in ("preview", "final") else None
        if not path or not path.exists():
            raise web.HTTPNotFound(text="Nothing rendered yet.")
        headers = {"Cache-Control": "no-store"}
        if request.query.get("download"):
            headers["Content-Disposition"] = 'attachment; filename="kiri_export.mp4"'
        return web.FileResponse(path, headers=headers)

    async def credits(request):
        path = state.work / "final" / "credits.txt"
        return web.Response(text=path.read_text(encoding="utf-8") if path.exists() else "No third-party audio was used.", content_type="text/plain")

    async def thumb(request):
        cid = request.query.get("clip", ""); c = state.p["clips"].get(cid)
        if not c:
            raise web.HTTPNotFound()
        try:
            t = max(0.0, min(float(request.query.get("at", 0)), c["dur"] - 0.1))
        except ValueError:
            t = 0.0
        out = state.thumbs / f"{cid}_{int(t * 10)}.jpg"
        if not out.exists():
            await loop_run(ffx.thumb, c["path"], t, str(out))
        return web.FileResponse(out, headers={"Cache-Control": "max-age=3600"})

    app = web.Application(middlewares=[auth])
    app.add_routes([web.get("/", index), web.get("/api/project", project), web.post("/api/upload", upload), web.post("/api/chat", chat),
                    web.post("/api/undo", undo), web.get("/api/settings", settings_get), web.post("/api/settings", settings_set), web.post("/api/render", start_render), web.get("/api/video", video),
                    web.get("/api/credits", credits), web.get("/api/thumb", thumb)])
    return app
