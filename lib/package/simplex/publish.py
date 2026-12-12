import hashlib
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from lib.package.simplex import basis, lemma, seed
from lib.package.simplex.spec import REGISTRIES, declared, regular
from lib.process import stream
from lib.refusal import Conflict, Refusal
from lib.store import r2

LINUX_TARGET = "x86_64-unknown-linux-gnu"
IMMUTABLE = "public, max-age=31536000, immutable"
TAR_HEADERS = {"Content-Type": "application/x-tar", "Cache-Control": IMMUTABLE}
SEAL_HEADERS = {"Content-Type": "application/toml; charset=utf-8", "Cache-Control": IMMUTABLE}


@dataclass(frozen=True)
class Tools:
    stream: object = stream
    confirm: object = lambda: None
    acquire: object = None
    writer: object = None


def declared_lemmas(source):
    spec = declared(source)
    if spec is None or "lemmas" not in spec:
        return None
    basis.clean(source)
    indexed = basis.tracked(source)
    for required in ("plumb.toml", "simplex.toml"):
        if required not in indexed:
            raise Refusal(f"{required} must be tracked in git")
    for seat in spec["lemmas"]:
        if f"lemmas/{seat}/simplex.toml" not in indexed:
            raise Refusal(f"lemmas/{seat}/simplex.toml must be tracked in git")
        if not any(path.startswith(f"lemmas/{seat}/") and path.endswith(".sx") for path in indexed):
            raise Refusal(f"Lemma {seat} requires tracked .sx source files")
    items = lemma.ordered(source, spec["lemmas"])
    return spec["registry"], REGISTRIES[spec["registry"]], items


def proven(source, release_marker, reader=None):
    fetch = lemma.fetch_url if reader is None else reader
    found = declared_lemmas(source)
    if found is None:
        return []
    reg_name, registry, items = found
    version, channel = lemma.marker_coordinate(release_marker)
    origin = registry["origin"].rstrip("/") + "/"
    results = []
    for item in items:
        manifest_coord = item["manifest"]["coordinate"]
        if manifest_coord["version"] not in ("0.0.0", version) or manifest_coord["channel"] not in ("stable", channel):
            raise Refusal(f"Lemma {item['seat']} declares {manifest_coord['version']}/{manifest_coord['channel']}, incompatible with {release_marker}")
        coord = {"scope": item["scope"], "name": item["name"], "version": version, "channel": channel}
        key = lemma.prefix(coord)
        seal_bytes = fetch(f"{origin}{key}/seal.toml")
        if seal_bytes is None:
            results.append({"seat": item["seat"], "coordinate": key, "registry": reg_name, "published": False})
            continue
        seal = lemma.parse_seal(seal_bytes, coord)
        tar_bytes = fetch(f"{origin}{key}/source.tar")
        if tar_bytes is None:
            raise Refusal(f"published {key}/seal.toml has no matching source.tar at {origin}")
        if hashlib.sha256(tar_bytes).hexdigest() != seal["source"]:
            raise Refusal(f"published {key}/source.tar disagrees with its seal.toml digest")
        results.append({"seat": item["seat"], "coordinate": key, "registry": reg_name, "published": True, "source": seal["source"], "api": seal["api"], "abi": seal["abi"]})
    return results


def create_immutable(bucket, key, body, headers):
    try:
        bucket.create(key, body, headers=headers)
        return "created"
    except Conflict:
        if bucket.get(key) != body:
            raise Refusal(f"existing {key} in {bucket.name} differs from canonical Lemma bytes") from None
        return "already-present"


def verify_readback(origin, key, expected):
    tar_bytes, seal_bytes, reader = expected
    for attempt in range(6):
        got_seal = reader(f"{origin}{key}/seal.toml")
        got_tar = None if got_seal is None else reader(f"{origin}{key}/source.tar")
        if got_seal == seal_bytes and got_tar == tar_bytes:
            return
        if got_seal is not None and got_seal != seal_bytes:
            raise Refusal(f"public {origin}{key}/seal.toml disagrees with uploaded bytes")
        if got_tar is not None and got_tar != tar_bytes:
            raise Refusal(f"public {origin}{key}/source.tar disagrees with uploaded bytes")
        if attempt < 5:
            time.sleep(0.5)
    raise Refusal(f"public readback of {origin}{key} did not converge")


def read_parcel(home, key, coord):
    tar_bytes = regular(home, f"store/{key}/source.tar").read_bytes()
    seal_bytes = regular(home, f"store/{key}/seal.toml").read_bytes()
    seal = lemma.parse_seal(seal_bytes, coord)
    if hashlib.sha256(tar_bytes).hexdigest() != seal["source"]:
        raise Refusal("source.tar digest disagrees with emitted seal.toml")
    return tar_bytes, seal_bytes, seal


def build_parcels(workspace, home, items, build_ctx):
    driver, runner, bound = build_ctx
    version, channel = bound
    parcels = []
    env = {"HOME": str(home), "SIMPLEX_HOME": str(home)}
    for item in items:
        coord = {"scope": item["scope"], "name": item["name"], "version": version, "channel": channel}
        key = lemma.prefix(coord)
        print(f"Simplex local generation {key}", file=sys.stderr, flush=True)
        try:
            runner([str(driver), "publish", f"lemmas/{item['seat']}", "--home", str(home)], workspace, env)
        except subprocess.CalledProcessError as error:
            raise Refusal(f"Simplex local generation {key} exited with status {error.returncode}") from error
        except OSError as error:
            raise Refusal(f"Simplex local generation {key} could not start: {error.strerror}") from error
        try:
            tar_bytes, seal_bytes, seal = read_parcel(home, key, coord)
        except (Refusal, OSError) as error:
            raise Refusal(f"Simplex local preflight {key}: {error}") from error
        parcels.append((item, key, tar_bytes, seal_bytes, seal))
    return parcels


def publish(source, release_marker, tools=Tools(), reader=None):
    fetch = lemma.fetch_url if reader is None else reader
    found = declared_lemmas(source)
    if found is None:
        raise Refusal("the product declares no [release.simplex].lemmas")
    reg_name, registry, items = found
    origin = registry["origin"].rstrip("/") + "/"
    with tempfile.TemporaryDirectory(prefix="wharf-simplex-publish-") as scratch:
        root = Path(scratch)
        workspace = root / "source"
        home = root / "home"
        shutil.copytree(Path(source), workspace, symlinks=False, ignore=shutil.ignore_patterns(".git"))
        bound = lemma.bind(workspace, release_marker, [item["seat"] for item in items])
        lemma.hydrate(workspace, home, fetch)
        fetch_driver = seed.acquire if tools.acquire is None else tools.acquire
        driver, driver_facts = fetch_driver(basis.seed_for({"seed": {}}, LINUX_TARGET), LINUX_TARGET, root / "seed")
        parcels = build_parcels(workspace, home, items, (driver, tools.stream, bound))
    tools.confirm()
    open_writer = (lambda name: r2.writer(name, "SIMPLEX")) if tools.writer is None else tools.writer
    bucket = open_writer(registry["bucket"])
    store_ref = r2.reference(bucket)
    published = []
    for item, key, tar_bytes, seal_bytes, seal in parcels:
        print(f"Wharf public Simplex publication {key}", file=sys.stderr, flush=True)
        tar_state = create_immutable(bucket, f"{key}/source.tar", tar_bytes, TAR_HEADERS)
        seal_state = create_immutable(bucket, f"{key}/seal.toml", seal_bytes, SEAL_HEADERS)
        verify_readback(origin, key, (tar_bytes, seal_bytes, fetch))
        state = "published" if "created" in (tar_state, seal_state) else "already-published"
        published.append({
            "seat": item["seat"],
            "coordinate": key,
            "state": state,
            "source": seal["source"],
            "api": seal["api"],
            "abi": seal["abi"],
            "size": len(tar_bytes),
        })
    return {"registry": reg_name, "origin": origin, "store": store_ref, "driver": driver_facts, "lemmas": published}
