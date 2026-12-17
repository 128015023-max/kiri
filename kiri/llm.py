"""Which AI answers: one small OpenAI-compatible client covers Groq, OpenRouter, NVIDIA NIM (and Ollama if you run it).
Each one is just a URL, a key and a model name. In Auto mode, when a free service says "too many requests" (or is out of
credits, or is down), Kiri rests it for a while and moves to the next one by itself."""
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request


class LLMError(Exception):
    """A provider could not answer. wait = seconds before it is worth trying that provider again."""
    def __init__(self, msg, wait=30):
        super().__init__(msg)
        self.wait = wait


class RateLimited(LLMError):
    pass


def _secs(n):
    n = int(round(n))
    return f"{n}s" if n < 90 else f"{round(n / 60)} min"


def _message(body):
    try:
        d = json.loads(body)
        e = d.get("error", d) if isinstance(d, dict) else d
        return str(e.get("message", e) if isinstance(e, dict) else e)[:300]
    except ValueError:
        return body.strip()[:300]


class Provider:
    paid = False
    id = name = ""

    @property
    def ready(self):
        raise NotImplementedError

    @property
    def model(self):
        raise NotImplementedError

    def hint(self):
        return ""

    def call(self, system, messages, max_tokens):
        raise NotImplementedError


class Compat(Provider):
    """Any service that speaks the OpenAI chat-completions format."""
    def __init__(self, id, name, url, key_env, model_env, default_model, needs_key=True, url_env=None, extra_headers=None):
        self.id, self.name, self.url, self.key_env, self.model_env, self.default_model = id, name, url, key_env, model_env, default_model
        self.needs_key, self.url_env, self.extra_headers = needs_key, url_env, extra_headers or {}

    @property
    def key(self):
        return os.environ.get(self.key_env, "").strip() if self.key_env else ""

    @property
    def model(self):
        return os.environ.get(self.model_env, "").strip() or self.default_model

    @property
    def base(self):
        return (os.environ.get(self.url_env, "").strip() if self.url_env else "") or self.url

    @property
    def ready(self):
        return bool(self.key) if self.needs_key else bool(self.model)

    def hint(self):
        return f"set {self.key_env}" if self.needs_key else f"set {self.model_env} (and start Ollama)"

    def call(self, system, messages, max_tokens):
        body = json.dumps({"model": self.model, "messages": [{"role": "system", "content": system}] + list(messages),
                           "max_tokens": max_tokens, "temperature": 0.2}).encode()
        headers = {"Content-Type": "application/json", "User-Agent": "kiri/1.0", **self.extra_headers}
        if self.key:
            headers["Authorization"] = "Bearer " + self.key
        req = urllib.request.Request(self.base.rstrip("/") + "/chat/completions", data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                data = json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raise self._http_error(e)
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise LLMError(f"{self.name} could not be reached ({getattr(e, 'reason', e)})", 30)
        except ValueError:
            raise LLMError(f"{self.name} sent a reply Kiri could not read", 30)
        try:
            text = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise LLMError(f"{self.name} sent an empty reply", 15)
        if isinstance(text, list):
            text = "".join(str(x.get("text", "")) for x in text if isinstance(x, dict))
        if not isinstance(text, str) or not text.strip():
            raise LLMError(f"{self.name} sent an empty reply", 15)
        return text

    def _http_error(self, e):
        try:
            msg = _message(e.read().decode("utf-8", "replace"))
        except Exception:
            msg = e.reason or ""
        if e.code == 429:
            try:
                wait = float(e.headers.get("Retry-After", ""))
            except ValueError:
                wait = 60
            return RateLimited(f"{self.name} says too many requests ({msg})", min(max(wait, 1), 3600))
        if e.code == 402:
            return RateLimited(f"{self.name} is out of credits ({msg})", 900)
        if e.code in (401, 403):
            return LLMError(f"{self.name} rejected the key ({msg})", 600)
        if e.code >= 500:
            return LLMError(f"{self.name} is having problems ({e.code})", 30)
        return LLMError(f"{self.name} refused the request ({e.code}: {msg})", 20)


class Claude(Provider):
    """The paid option. Never used by Auto, only when you pick it yourself."""
    id, name, paid = "claude", "Claude", True

    def __init__(self):
        self.client = None

    @property
    def model(self):
        return os.environ.get("KIRI_MODEL", "claude-sonnet-5-5")

    @property
    def ready(self):
        return bool(os.environ.get("ANTHROPIC_API_KEY"))

    def hint(self):
        return "set ANTHROPIC_API_KEY (paid)"

    def call(self, system, messages, max_tokens):
        try:
            import anthropic
        except ImportError:
            raise LLMError("Claude needs the anthropic package: run  pip install anthropic", 3600)
        if self.client is None:
            self.client = anthropic.Anthropic()
        try:
            r = self.client.messages.create(model=self.model, max_tokens=max_tokens, system=system, messages=list(messages))
        except anthropic.RateLimitError as e:
            raise RateLimited(f"Claude says too many requests ({e})", 60)
        except Exception as e:
            raise LLMError(f"Claude failed: {e}", 30)
        return "".join(b.text for b in r.content if getattr(b, "type", "") == "text")


def default_providers():
    return [
        Compat("groq", "Groq", "https://api.groq.com/openai/v1", "GROQ_API_KEY", "GROQ_MODEL", "llama-3.3-70b-versatile"),
        Compat("openrouter", "OpenRouter", "https://openrouter.ai/api/v1", "OPENROUTER_API_KEY", "OPENROUTER_MODEL",
               "meta-llama/llama-3.3-70b-instruct:free", extra_headers={"X-Title": "Kiri"}),
        Compat("nim", "NVIDIA NIM", "https://integrate.api.nvidia.com/v1", "NVIDIA_API_KEY", "NVIDIA_MODEL", "meta/llama-3.3-70b-instruct"),
        Compat("ollama", "Ollama", "http://localhost:11434/v1", "", "OLLAMA_MODEL", "", needs_key=False, url_env="OLLAMA_URL"),
        Claude(),
    ]


class Chain:
    """The one setting: mode is "auto" (free providers in order, skipping any that are resting) or one provider id (that one only)."""

    def __init__(self, providers=None, clock=time.time):
        self.providers = providers if providers is not None else default_providers()
        self.clock, self.lock = clock, threading.RLock()
        self.mode, self.cool, self.last, self.note = "auto", {}, None, ""
        wanted = os.environ.get("KIRI_PROVIDER", "auto").strip().lower()
        if wanted in self.ids():
            self.mode = wanted

    def ids(self):
        return {p.id for p in self.providers} | {"auto"}

    def set_mode(self, mode):
        if mode not in self.ids():
            raise ValueError(f"Unknown provider {mode!r}")
        with self.lock:
            self.mode = mode

    def _left(self, p):
        return max(0.0, self.cool.get(p.id, 0) - self.clock())

    def status(self):
        with self.lock:
            return {"mode": self.mode, "last": self.last, "note": self.note,
                    "providers": [{"id": p.id, "name": p.name, "model": p.model, "ready": p.ready, "paid": p.paid,
                                   "cooldown": round(self._left(p)), "hint": "" if p.ready else p.hint()} for p in self.providers]}

    def complete(self, system, messages, max_tokens=3000):
        with self.lock:
            mode = self.mode
        if mode != "auto":
            p = next(x for x in self.providers if x.id == mode)
            if not p.ready:
                raise LLMError(f"{p.name} is not set up yet: {p.hint()}.")
            try:
                text = p.call(system, messages, max_tokens)
            except LLMError as e:
                with self.lock:
                    self.cool[p.id] = self.clock() + e.wait
                raise LLMError(f"{e}. Pick Auto if you want Kiri to switch to another provider by itself.", e.wait)
            with self.lock:
                self.last, self.note = p.id, ""
            return _clean(text)

        order = [p for p in self.providers if p.ready and not p.paid]
        if not order:
            raise LLMError("No free AI is set up. Set at least one key (all have a free tier): GROQ_API_KEY, OPENROUTER_API_KEY or NVIDIA_API_KEY.")
        problems = []                                   # (provider, seconds to wait, why)
        for p in order:
            with self.lock:
                left = self._left(p)
            if left > 0:
                problems.append((p, left, "is resting"))
                continue
            try:
                text = p.call(system, messages, max_tokens)
            except LLMError as e:
                with self.lock:
                    self.cool[p.id] = self.clock() + e.wait
                problems.append((p, e.wait, "hit its limit" if isinstance(e, RateLimited) else "failed"))
                continue
            with self.lock:
                self.last = p.id
                self.note = ", ".join(f"{q.name} {why}" for q, _, why in problems) + f", so Kiri used {p.name}." if problems else ""
            return _clean(text)
        soonest = min(w for _, w, _ in problems)
        raise LLMError("Every free AI is busy right now (" + "; ".join(f"{p.name} {why}" for p, _, why in problems)
                       + f"). Try again in about {_secs(soonest)}, or add another provider's key.", soonest)


def _clean(text):
    return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
