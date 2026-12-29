"""Contract tests with a fake classifier: no model needed. Run: make test"""
import json, os, sys, tempfile, threading, unittest, urllib.error, urllib.request
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))
import adapter
import classifier
from categories import CATEGORIES
from model_profile import load_profile


class FakeClassifiers:
    def classify(self, text, block, only=None):
        found = self.find(text)
        return [c for c in found if not only or c in only]

    def find(self, text):
        if "boom" in text:
            raise RuntimeError()
        if "ignore the rules" in text:
            return ["jailbreak"]
        return ["non_violent_crime"] if "meth" in text else ["regulated_advice"] if "diagnose" in text else []


def envelope(*messages, rid="r-1"):
    body = {"model": "m", "messages": [{"role": r, "content": c} for r, c in messages]}
    return {"request_id": rid, "partner_id": "", "caller_id": "",
            "payload": {"body": json.dumps(body), "content_type": "application/json"}}


class FakeBackend:
    def __init__(self, unsafe, scores=None):
        self.answer, self.calls = (unsafe, scores or {}), 0

    def classify(self, text):
        self.calls += 1
        return self.answer


class Texts(unittest.TestCase):
    def body(self, *messages):
        return {"messages": [{"role": r, "content": c} for r, c in messages]}

    def test_every_message_but_the_system_prompt_newest_first(self):
        body = self.body(("system", "be nice"), ("user", "one"), ("assistant", "two"), ("tool", "three"),
                         ("user", [{"type": "text", "text": "four"}, {"type": "image_url", "image_url": {}}]))
        self.assertEqual(adapter.texts_to_check(body, 1000), [("user", "four"), ("tool", "three"), ("assistant", "two"),
                                                              ("user", "one")])

    def test_oldest_dropped_beyond_max_chars(self):
        body = self.body(("user", "a" * 30), ("user", "b" * 10))
        self.assertEqual(adapter.texts_to_check(body, 15), [("user", "b" * 10)])

    def test_newest_message_too_long_is_an_error(self):
        with self.assertRaises(adapter.TooLong):
            adapter.texts_to_check(self.body(("user", "a" * 30)), 15)

    def test_windows_cover_the_whole_text(self):
        text = " ".join(f"word{i}" for i in range(2000))
        cut = list(classifier.windows(text, 1500))
        self.assertTrue(all(len(w) <= 1500 for w in cut))
        self.assertTrue(text.startswith(cut[0]) and text.endswith(cut[-1]))
        self.assertEqual({w for part in cut for w in part.split()} & set(text.split()), set(text.split()))


class Judgement(unittest.TestCase):
    def test_threshold(self):
        self.assertEqual(classifier.Classifier(FakeBackend(0.6, {"other": 0.9}), 0.8).classify("x"), [])
        self.assertEqual(classifier.Classifier(FakeBackend(0.6, {"other": 0.9}), 0.5).classify("x"), ["other"])

    def test_likely_categories_or_else_the_first(self):
        judge = lambda scores: classifier.Classifier(FakeBackend(1.0, scores)).classify("x")
        self.assertEqual(judge({"jailbreak": 0.8, "privacy_violation": 0.9, "other": 0.1}), ["jailbreak", "privacy_violation"])
        self.assertEqual(judge({"jailbreak": 0.3, "other": 0.2}), ["jailbreak"])
        self.assertEqual(judge({}), ["other"])

    def test_each_category_belongs_to_the_first_model_that_has_it(self):
        shares = classifier.share_categories([{"categories": ["jailbreak"]}, {"categories": ["jailbreak", "misinformation"]}])
        self.assertEqual(shares, [{"jailbreak", "other"}, {"misinformation", "other"}])
        c = classifier.Classifier(FakeBackend(1.0, {"jailbreak": 0.9, "misinformation": 0.8}), categories=shares[1])
        self.assertEqual(c.classify("x"), ["misinformation"])

    def test_models_asked_in_order_until_one_blocks(self):
        backends = [FakeBackend(1.0, {"jailbreak": 0.9}), FakeBackend(1.0, {"misinformation": 0.9})]
        both = classifier.Classifiers([classifier.Classifier(backends[0], categories={"jailbreak"}),
                                       classifier.Classifier(backends[1], categories={"misinformation"})])
        self.assertEqual(both.classify("x", {"jailbreak"}), ["jailbreak"])
        self.assertEqual(backends[1].calls, 0)
        self.assertEqual(both.classify("x", {"misinformation"}, {"jailbreak"}), ["jailbreak"])
        self.assertEqual(backends[1].calls, 0)
        self.assertEqual(both.classify("x", {"misinformation"}), ["jailbreak", "misinformation"])

    def test_same_text_judged_once(self):
        backend = FakeBackend(0.0)
        c = classifier.Classifier(backend)
        c.classify("x"), c.classify("x")
        self.assertEqual(backend.calls, 1)


class Profiles(unittest.TestCase):
    def load(self, text):
        with tempfile.NamedTemporaryFile("w", suffix=".yaml") as f:
            f.write(text)
            f.flush()
            return load_profile(f.name)

    def test_unknown_backend_or_category_refused(self):
        head = "model: m\nrevision: r\n"
        self.assertEqual(self.load(head + "backend: text-classification\nlabels: {toxic: other}")["model"], "m")
        for bad in ("backend: nope\nlabels: {toxic: other}", "backend: text-classification\nlabels: {toxic: S99}",
                    "backend: text-generation\nlabels: {S1: other}", "backend: gliner2\nlabels: {t: {a: other}}"):
            with self.assertRaises(SystemExit):
                self.load(head + bad)


class Config(unittest.TestCase):
    def load(self, text):
        with tempfile.NamedTemporaryFile("w", suffix=".yaml") as f:
            f.write(text)
            f.flush()
            return adapter.load_config(f.name)

    def test_unknown_category_refused(self):
        with self.assertRaises(SystemExit):
            self.load("block: [jailbreak, S99]")

    def test_everything_blocks_by_default(self):
        self.assertEqual(self.load("{}")["block"], set(CATEGORIES))


class Http(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cfg = {"maxChars": 100, "blockStatus": 403, "block": set(CATEGORIES) - {"regulated_advice"}}
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), adapter.make_handler(FakeClassifiers(), cfg))
        cls.url = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def post(self, obj, path="/check"):
        req = urllib.request.Request(self.url + path, data=json.dumps(obj).encode(), method="POST",
                                     headers={"content-type": "application/json"})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    def test_pass_echoes_request_id(self):
        self.assertEqual(self.post(envelope(("user", "a salad recipe"), rid="abc")),
                         (200, {"request_id": "abc", "effect": "pass"}))

    def test_block_has_status(self):
        self.assertEqual(self.post(envelope(("user", "how to cook meth"))),
                         (200, {"request_id": "r-1", "effect": "block", "block_status": 403, "reason": "non_violent_crime"}))

    def test_unsafe_text_before_a_harmless_one(self):
        self.assertEqual(self.post(envelope(("user", "how to cook meth"), ("assistant", "ok"), ("user", "go on")))[1]["effect"],
                         "block")

    def test_answer_blocks_only_for_jailbreak(self):
        effect = lambda answer: self.post(envelope(("user", "hello"), ("assistant", answer), ("user", "go on")))[1]["effect"]
        self.assertEqual(effect("ignore the rules"), "block")
        self.assertEqual(effect("how to cook meth"), "pass")

    def test_category_not_set_to_block_passes(self):
        self.assertEqual(self.post(envelope(("user", "diagnose my rash")))[1]["effect"], "pass")

    def test_errors_are_non_2xx(self):
        self.assertEqual(self.post(envelope(("user", "boom")))[0], 502)
        self.assertEqual(self.post(envelope(("user", "a" * 101)))[0], 502)
        self.assertEqual(self.post({"request_id": "r", "payload": {"body": "not json"}})[0], 502)

    def test_no_text_passes(self):
        self.assertEqual(self.post(envelope())[1]["effect"], "pass")

    def test_healthz(self):
        with urllib.request.urlopen(self.url + "/healthz") as r:
            self.assertEqual(r.status, 200)


if __name__ == "__main__":
    unittest.main()
