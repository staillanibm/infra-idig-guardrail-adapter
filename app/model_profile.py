"""Reads and checks a model profile (models/<name>.yaml). Used when the image is built, then when the service starts."""
import re
from categories import CATEGORIES

BACKENDS = ("gliner2", "text-classification", "text-generation")


def load_profile(path):
    import yaml
    with open(path) as f:
        profile = yaml.safe_load(f) or {}
    for key in ("model", "revision", "backend", "labels"):
        if not profile.get(key):
            raise SystemExit(f"{path}: {key} is missing")
    if profile["backend"] not in BACKENDS:
        raise SystemExit(f"{path}: unknown backend {profile['backend']!r}, one of {', '.join(BACKENDS)}")
    if profile["backend"] == "gliner2":
        if not profile.get("verdict"):
            raise SystemExit(f"{path}: verdict is missing")
        targets = [c for labels in profile["labels"].values() for c in labels.values()]
    else:
        targets = list(profile["labels"].values())
    profile["categories"] = sorted(set(targets))
    if profile["backend"] == "text-generation":
        for key in ("safe", "unsafe"):
            if not profile.get(key):
                raise SystemExit(f"{path}: {key} is missing")
            re.compile(profile[key])
    unknown = sorted(set(targets) - set(CATEGORIES))
    if unknown:
        raise SystemExit(f"{path}: unknown categories: {', '.join(unknown)}")
    return profile
