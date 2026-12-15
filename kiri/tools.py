"""Everything the operations need from the outside world: analysis, speech-to-text, translation, sounds, voice."""
import asyncio
import os
import re

from . import ffx, model, sources
from .ops import OpError


class ToolError(OpError):
    pass


class Tools:
    def __init__(self, workdir, llm=None, whisper_model=None):
        self.workdir, self.llm = workdir, llm
        self.whisper_model = whisper_model or os.environ.get("KIRI_WHISPER", "base")
        self._wh = None

    def silence(self, path, mn, db):
        return ffx.detect_silence(path, mn, db)

    def scenes(self, path, th):
        return ffx.detect_scenes(path, th)

    def transcribe(self, path, language="auto"):
        try:
            from faster_whisper import WhisperModel
        except ImportError:
            raise ToolError("Speech-to-text needs the faster-whisper package: run  pip install faster-whisper  and try again.")
        if self._wh is None:
            self._wh = WhisperModel(self.whisper_model, device="cpu", compute_type="int8")
        segs, info = self._wh.transcribe(path, word_timestamps=True, language=None if language in (None, "auto") else language, vad_filter=True)
        words, segments = [], []
        for s in segs:
            segments.append({"s": round(s.start, 2), "e": round(s.end, 2), "text": s.text.strip()})
            words += [{"w": w.word.strip(), "s": round(w.start, 2), "e": round(w.end, 2)} for w in (s.words or []) if w.word.strip()]
        return {"language": info.language, "text": " ".join(x["text"] for x in segments), "words": words, "segments": segments}

    def translate(self, lines, lang):
        if not self.llm:
            raise ToolError("Translation needs the AI (set ANTHROPIC_API_KEY).")
        return self.llm.translate(lines, lang)

    def _register(self, p, path, name, kind, credit=None):
        aid = model.nid(p, "a")
        p["assets"][aid] = {"name": name, "path": path, "kind": kind}
        if credit:
            p["credits"].append(credit)
        return aid

    def resolve_audio(self, p, kind, query):
        try:
            results = sources.search(kind, query)
        except (sources.SourceError, OSError, ValueError) as e:
            raise ToolError(str(e))
        if not results:
            raise ToolError(f"No free {kind} found for {query!r}. Try different words, or upload a file.")
        r = results[0]
        os.makedirs(os.path.join(self.workdir, "assets"), exist_ok=True)
        dest = os.path.join(self.workdir, "assets", re.sub(r"[^A-Za-z0-9]+", "_", r["title"])[:40] + f"_{p['n']}.mp3")
        try:
            sources.download(r["url"], dest)
        except (sources.SourceError, OSError) as e:
            raise ToolError(f"Could not download it: {e}")
        return self._register(p, dest, r["title"], "audio", {"title": r["title"], "author": r.get("author"), "license": r.get("license"), "page": r.get("page")})

    def tts(self, p, text, voice):
        try:
            import edge_tts
        except ImportError:
            raise ToolError("Voice-over needs the edge-tts package: run  pip install edge-tts  (it also needs internet).")
        os.makedirs(os.path.join(self.workdir, "assets"), exist_ok=True)
        dest = os.path.join(self.workdir, "assets", f"voiceover_{p['n']}.mp3")
        v = voice if re.fullmatch(r"[A-Za-z]{2,3}-[A-Za-z]{2,4}-[A-Za-z]+Neural", voice or "") else "en-US-AriaNeural"
        try:
            asyncio.run(edge_tts.Communicate(text, v).save(dest))
        except Exception as e:
            raise ToolError(f"The voice service failed: {e}")
        return self._register(p, dest, "Voice-over", "audio")
