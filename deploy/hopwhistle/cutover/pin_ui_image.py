"""Safely pin only the production UI image in the existing Compose override."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from cutover_lib.compose import parse


def replace_ui_image(text: str, old: str, new: str) -> str:
    svc = parse(text).services.get("ui")
    if svc is None or svc.image_line is None or svc.image != old or svc.unsupported:
        raise ValueError("UI override image does not match expected configuration")
    lines = text.splitlines(keepends=True)
    lines[svc.image_line] = f"    image: {new}\n"
    return "".join(lines)


def atomic_write(path: Path, text: str) -> None:
    stat = path.stat()
    fd, tmp = tempfile.mkstemp(prefix=".ui-pin-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            os.fchmod(stream.fileno(), stat.st_mode & 0o777)
            os.fchown(stream.fileno(), stat.st_uid, stat.st_gid)
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def config(directory: Path) -> dict:
    # Never print the resolved configuration: it contains credentials.
    return json.loads(subprocess.check_output(
        ["docker", "compose", "config", "--format", "json"],
        cwd=directory, stderr=subprocess.DEVNULL,
    ))


def pin(directory: Path, old: str, new: str) -> None:
    path = directory / "docker-compose.override.yaml"
    if path.is_symlink() or not path.is_file():
        raise ValueError("Expected a regular production override file")
    before = config(directory)
    if before["services"]["ui"]["image"] != old:
        raise ValueError("Effective UI image does not match expected image")
    original = path.read_text()
    updated = replace_ui_image(original, old, new)
    before["services"]["ui"]["image"] = new
    atomic_write(path, updated)
    try:
        if config(directory) != before:
            raise ValueError("Compose changed beyond the UI image")
    except BaseException:
        atomic_write(path, original)
        raise


if __name__ == "__main__":
    try:
        pin(Path(sys.argv[1]), sys.argv[2], sys.argv[3])
    except Exception:
        print("UI pin failed; inspect Compose override before retrying.", file=sys.stderr)
        sys.exit(1)
