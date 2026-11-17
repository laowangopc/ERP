"""New synthetic corpus must retain exact bytes after Windows Git checkout."""
from hashlib import sha256
from pathlib import Path
import subprocess

from support import PROJECT


def test_v2_source_bundle_survives_windows_git_checkout(tmp_path):
    repository = Path(subprocess.check_output(
        ["git", "rev-parse", "--show-toplevel"], cwd=PROJECT,
        text=True, encoding="utf-8").strip())
    corpus = PROJECT / "fixtures/representative-v2"
    sources = sorted(path for path in corpus.rglob("*")
                     if path.is_file() and "__pycache__" not in path.parts)
    assert len(sources) >= 29
    sources += [PROJECT / "output/pdf/.gitattributes",
                PROJECT / "output/pdf/representative-v2-sample-book.pdf"]
    paths = [path.relative_to(repository).as_posix() for path in sources]
    destination = tmp_path / "fresh-checkout"
    destination.mkdir()
    completed = subprocess.run(
        ["git", "-c", "core.autocrlf=true", "checkout-index",
         "--prefix=" + destination.as_posix() + "/", "--", *paths],
        cwd=repository, capture_output=True, text=True, encoding="utf-8")
    assert completed.returncode == 0, completed.stderr
    for source, path in zip(sources, paths, strict=True):
        expected = sha256(source.read_bytes()).hexdigest()
        staged = subprocess.check_output(["git", "show", ":" + path], cwd=repository)
        assert sha256(staged).hexdigest() == expected, path + " index bytes changed"
        assert sha256((destination / path).read_bytes()).hexdigest() == expected, path + " checkout bytes changed"
