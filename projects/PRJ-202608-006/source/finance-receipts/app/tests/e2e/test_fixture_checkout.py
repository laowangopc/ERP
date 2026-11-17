"""The committed fixture bytes must survive Windows text conversion settings."""
from hashlib import sha256
import json
from pathlib import Path
import subprocess

from support import PROJECT


def test_generated_fixture_bytes_survive_fresh_git_checkout(tmp_path):
    repository = Path(subprocess.check_output(["git", "rev-parse", "--show-toplevel"], cwd=PROJECT, text=True, encoding="utf-8").strip())
    manifest = json.loads((PROJECT / "fixtures/manifest.json").read_text(encoding="utf-8"))
    prefix = (PROJECT / "fixtures").relative_to(repository)
    paths = [(prefix / item["path"]).as_posix() for item in manifest["samples"]]
    destination = tmp_path / "fresh-checkout"
    destination.mkdir()
    completed = subprocess.run(["git", "-c", "core.autocrlf=true", "checkout-index", "--prefix=" + destination.as_posix() + "/", "--", *paths], cwd=repository, capture_output=True, text=True, encoding="utf-8")
    assert completed.returncode == 0, completed.stderr
    for item, path in zip(manifest["samples"], paths, strict=True):
        staged = subprocess.check_output(["git", "show", ":" + path], cwd=repository)
        assert sha256(staged).hexdigest() == item["sha256"], item["id"] + " index bytes changed"
        copied = destination / path
        assert sha256(copied.read_bytes()).hexdigest() == item["sha256"], item["id"] + " checkout bytes changed"
