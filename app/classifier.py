"""What is common to all the models: long texts, thresholds, cache, and several models together. Returns the categories of
an unsafe text."""
import hashlib, threading
from collections import OrderedDict

from categories import CATEGORIES

# An unsafe text gets the categories above this score, or else the most likely one
CATEGORY_THRESHOLD = 0.4
OVERLAP_CHARS = 200
CACHE_SIZE = 10000


def windows(text, size):
    """Overlapping pieces of a long text: the models have a maximum length, and their cost grows faster than it."""
    if len(text) <= size:
        yield text
        return
    start = 0
    while start < len(text):
        end = min(len(text), start + size)
        if end < len(text):
            cut = text.rfind(" ", start + size - OVERLAP_CHARS, end)
            end = cut if cut > start else end
        yield text[start:end]
        if end >= len(text):
            return
        start = max(end - OVERLAP_CHARS, start + 1)


class Classifier:
    def __init__(self, backend, threshold=0.5, window_chars=1500, categories=CATEGORIES):
        self.backend, self.threshold, self.window_chars = backend, threshold, window_chars
        # The other categories that the model finds are ignored: another model is in charge of them
        self.categories = set(categories)
        self.lock = threading.Lock()
        # Each request repeats the whole conversation. The keys are digests: no text is kept.
        self.cache = OrderedDict()

    def judge(self, text):
        unsafe, scores = self.backend.classify(text)
        if unsafe < self.threshold:
            return []
        likely = [c for c, s in scores.items() if s >= CATEGORY_THRESHOLD]
        likely = likely or [max(scores, key=scores.get) if scores else "other"]
        return [c for c in likely if c in self.categories]

    def classify(self, text):
        found = []
        for window in windows(text, self.window_chars):
            key = hashlib.sha256(window.encode("utf-8", "replace")).digest()
            with self.lock:
                if key not in self.cache:
                    self.cache[key] = self.judge(window)
                    if len(self.cache) > CACHE_SIZE:
                        self.cache.popitem(last=False)
                self.cache.move_to_end(key)
                found += [c for c in self.cache[key] if c not in found]
        return found


def share_categories(profiles):
    """Each category belongs to the first model that has it. "other" belongs to all: it is what a model answers when it
    has no better category."""
    taken, shares = set(), []
    for profile in profiles:
        own = (set(profile["categories"]) - taken) | {"other"}
        shares.append(own)
        taken |= own - {"other"}
    return shares


class Classifiers:
    """The models, asked in the order of MODELS."""
    def __init__(self, classifiers):
        self.classifiers = classifiers

    def classify(self, text, block, only=None):
        """The categories found, until one of them is in block. With `only`, the models in charge of none of these
        categories are not asked."""
        found = []
        for classifier in self.classifiers:
            if only and not classifier.categories & only:
                continue
            found += [c for c in classifier.classify(text) if c not in found and (not only or c in only)]
            if block.intersection(found):
                break
        return found
