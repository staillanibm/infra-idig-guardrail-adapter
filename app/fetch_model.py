"""Build step: check the profiles of the models, and download each model at its pinned revision, so that the image loads
with no network access."""
import os, shutil, sys
from huggingface_hub import snapshot_download
from model_profile import load_profile

names, source, root = sys.argv[1].split(","), *sys.argv[2:4]
for name in names:
    path, dest = os.path.join(source, f"{name}.yaml"), os.path.join(root, name)
    profile = load_profile(path)
    snapshot_download(profile["model"], revision=profile["revision"], local_dir=dest,
                      ignore_patterns=["*.png", "*.md", ".gitattributes", "*.onnx", "*.onnx_data", "onnx/*", "*.gguf",
                                       "optimizer.pt"])
    shutil.rmtree(os.path.join(dest, ".cache"), ignore_errors=True)
    shutil.copy(path, os.path.join(dest, "profile.yaml"))
