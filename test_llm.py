import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

from kiri import llm


class Fake(llm.Provider):
    """A provider that plays back a script: a string is a reply, an exception is raised."""
    def __init__(self, id, *script, ready=True, paid=False):
        self.id, self.name, self.script, self._ready, self.paid, self.calls = id, id.title(), list(script), ready, paid, 0
    model = "m"
    ready = property(lambda s: s._ready)
    def hint(self): return "set " + self.id.upper()
    def call(self, system, messages, max_tokens):
        self.calls += 1
        r = self.script.pop(0) if self.script else "ok"
        if isinstance(r, Exception):
            raise r
        return r


class Clock:
    t = 1000.0
    def __call__(self): return self.t


def chain(*ps):
    return llm.Chain(list(ps), clock=Clock())


class ChainTests(unittest.TestCase):
    def test_falls_through_to_next_on_rate_limit_and_rests_the_first(self):
        a, b, c = Fake("groq", llm.RateLimited("429", 60)), Fake("openrouter", "from b", "again"), Fake("nim")
        ch = chain(a, b, c)
        self.assertEqual(ch.complete("s", []), "from b")
        self.assertEqual((a.calls, b.calls, c.calls), (1, 1, 0))
        self.assertIn("Groq hit its limit", ch.status()["note"]); self.assertEqual(ch.last, "openrouter")
        self.assertEqual(ch.complete("s", []), "again")             # groq is resting, so it is not even asked
        self.assertEqual(a.calls, 1)

    def test_resting_provider_comes_back_after_its_wait(self):
        clock = Clock(); a = Fake("groq", llm.RateLimited("429", 30), "back"); b = Fake("openrouter", "b1", "b2")
        ch = llm.Chain([a, b], clock=clock)
        ch.complete("s", []); self.assertEqual(ch.status()["providers"][0]["cooldown"], 30)
        clock.t += 31
        self.assertEqual(ch.complete("s", []), "back"); self.assertEqual(ch.last, "groq"); self.assertEqual(ch.note, "")

    def test_skips_providers_without_a_key_and_never_uses_paid_in_auto(self):
        no_key, paid, ok = Fake("groq", ready=False), Fake("claude", "paid", paid=True), Fake("nim", "free")
        self.assertEqual(chain(no_key, paid, ok).complete("s", []), "free"); self.assertEqual((no_key.calls, paid.calls), (0, 0))

    def test_other_failures_also_move_on(self):
        a, b = Fake("groq", llm.LLMError("key rejected", 600)), Fake("nim", "fine")
        self.assertEqual(chain(a, b).complete("s", []), "fine")

    def test_everyone_limited_gives_a_clear_message_with_the_wait(self):
        ch = chain(Fake("groq", llm.RateLimited("x", 45)), Fake("nim", llm.RateLimited("x", 120)))
        with self.assertRaises(llm.LLMError) as cm:
            ch.complete("s", [])
        self.assertIn("Groq hit its limit", str(cm.exception)); self.assertIn("45s", str(cm.exception))

    def test_no_keys_at_all_says_which_to_set(self):
        with self.assertRaises(llm.LLMError) as cm:
            chain(Fake("groq", ready=False)).complete("s", [])
        self.assertIn("GROQ_API_KEY", str(cm.exception))

    def test_pinned_provider_does_not_fall_back(self):
        a, b = Fake("groq", llm.RateLimited("429", 60)), Fake("nim", "b")
        ch = chain(a, b); ch.set_mode("groq")
        with self.assertRaises(llm.LLMError) as cm:
            ch.complete("s", [])
        self.assertIn("Auto", str(cm.exception)); self.assertEqual(b.calls, 0)

    def test_pinned_paid_provider_works_when_picked(self):
        ch = chain(Fake("groq", "free"), Fake("claude", "paid", paid=True)); ch.set_mode("claude")
        self.assertEqual(ch.complete("s", []), "paid")

    def test_unknown_mode_rejected_and_think_tags_removed(self):
        ch = chain(Fake("groq", "<think>{not json}</think>{\"reply\": \"hi\"}"))
        self.assertEqual(ch.complete("s", []), "{\"reply\": \"hi\"}")
        with self.assertRaises(ValueError):
            ch.set_mode("nope")


class _H(BaseHTTPRequestHandler):
    replies = []     # (status, headers, body)
    seen = []
    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0)); _H.seen.append((self.path, self.headers.get("Authorization"), json.loads(self.rfile.read(n))))
        status, headers, body = _H.replies.pop(0)
        self.send_response(status)
        for k, v in headers.items(): self.send_header(k, v)
        self.end_headers(); self.wfile.write(json.dumps(body).encode())
    def log_message(self, *a): pass


class HttpTests(unittest.TestCase):
    """The real urllib path against a local server that behaves like the free services."""
    @classmethod
    def setUpClass(cls):
        cls.srv = HTTPServer(("127.0.0.1", 0), _H); cls.url = f"http://127.0.0.1:{cls.srv.server_port}/v1"
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
    @classmethod
    def tearDownClass(cls): cls.srv.shutdown()
    def setUp(self): _H.replies, _H.seen = [], []

    def prov(self, id, key):
        return llm.Compat(id, id.title(), self.url, id.upper() + "_KEY", id.upper() + "_MODEL", "some-model")

    def test_sends_openai_format_and_reads_reply(self):
        _H.replies = [(200, {}, {"choices": [{"message": {"content": "hello"}}]})]
        with mock.patch.dict(os.environ, {"A_KEY": "sekret", "A_MODEL": "m1"}):
            out = self.prov("a", "").call("be nice", [{"role": "user", "content": "hi"}], 50)
        path, auth, body = _H.seen[0]
        self.assertEqual((out, path, auth), ("hello", "/v1/chat/completions", "Bearer sekret"))
        self.assertEqual((body["model"], body["messages"][0], body["messages"][1]["content"]), ("m1", {"role": "system", "content": "be nice"}, "hi"))

    def test_429_with_retry_after_switches_provider_and_honours_the_wait(self):
        _H.replies = [(429, {"Retry-After": "7"}, {"error": {"message": "slow down"}}), (200, {}, {"choices": [{"message": {"content": "second"}}]})]
        with mock.patch.dict(os.environ, {"A_KEY": "k1", "B_KEY": "k2"}):
            ch = llm.Chain([self.prov("a", ""), self.prov("b", "")], clock=Clock())
            self.assertEqual(ch.complete("s", []), "second")
            st = ch.status()
        self.assertEqual(st["providers"][0]["cooldown"], 7); self.assertEqual(st["last"], "b")
        self.assertEqual([x[1] for x in _H.seen], ["Bearer k1", "Bearer k2"])

    def test_error_codes_are_classified(self):
        p = self.prov("a", "")
        for code, cls, wait in [(402, llm.RateLimited, 900), (401, llm.LLMError, 600), (503, llm.LLMError, 30)]:
            _H.replies = [(code, {}, {"error": "x"})]
            with mock.patch.dict(os.environ, {"A_KEY": "k"}), self.assertRaises(cls) as cm:
                p.call("s", [], 10)
            self.assertEqual(cm.exception.wait, wait)

    def test_unreachable_server_is_a_clean_error(self):
        p = llm.Compat("o", "Ollama", "http://127.0.0.1:1/v1", "", "O_MODEL", "x", needs_key=False)
        with self.assertRaises(llm.LLMError):
            p.call("s", [], 10)


if __name__ == "__main__":
    unittest.main()
