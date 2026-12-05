from pathlib import Path

from lib.package.simplex.spec import AUTHORITY, CHANNEL, TARGETS, declared, valid_blob
from lib.process import git
from lib.refusal import Refusal


def carried(source):
    return declared(source) is not None


def relevant(path):
    return path in ("plumb.toml", "simplex.toml") or path.endswith(".sx") or path.startswith("apps/") or path.startswith("lemmas/")


def tracked(source):
    raw = git(source, "ls-files", "-s")
    found = {}
    for line in raw.splitlines():
        if not line:
            continue
        meta, path = line.split("\t", 1)
        mode, digest, stage = meta.split()
        if stage != "0" or not valid_blob(digest):
            raise Refusal(f"tracked Simplex entry {path!r} is not a clean staged blob")
        if mode == "120000" and relevant(path):
            raise Refusal(f"tracked Simplex entry {path!r} must not be a symlink")
        found[path] = digest
    return found


def clean(source):
    status = git(source, "status", "--porcelain", "--untracked-files=all")
    for line in status.splitlines():
        if len(line) < 4:
            continue
        path = line[3:].split(" -> ")[-1].strip('"')
        if relevant(path):
            raise Refusal(f"Simplex build source {path!r} is dirty or untracked")


def seed_for(spec, target):
    if spec["seed"]:
        pinned = spec["seed"][target]
        return {"mode": "pinned", "url": pinned["url"], "digest": pinned["digest"]}
    return {"mode": "channel", "authority": AUTHORITY, "channel": CHANNEL}


def resolve(source, names, target, runner):
    source = Path(source)
    spec = declared(source)
    if spec is None:
        raise Refusal("Simplex basis requires a [release.simplex] declaration")
    if target not in TARGETS:
        raise Refusal(f"Simplex target {target!r} is unsupported")
    if not names:
        raise Refusal("a Simplex build names at least one executable")
    clean(source)
    indexed = tracked(source)
    for required in ("plumb.toml", "simplex.toml"):
        if required not in indexed:
            raise Refusal(f"{required} must be tracked in git")
    sources = {path: indexed[path] for path in sorted(indexed) if path.endswith(".sx") or path == "simplex.toml" or path.startswith("apps/") or path.startswith("lemmas/")}
    if not any(path.endswith(".sx") for path in sources):
        raise Refusal("Simplex build requires tracked .sx source files")
    return {
        "entry": {
            "kind": "simplex-binary",
            "binaries": list(names),
            "target": target,
            "runner": runner,
            "bootstrap": spec["bootstrap"],
        },
        "seed": seed_for(spec, target),
        "manifest": {"plumb.toml": indexed["plumb.toml"], "simplex.toml": indexed["simplex.toml"]},
        "sources": sources,
    }
