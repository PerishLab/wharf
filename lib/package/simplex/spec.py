import re
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

from lib.content import declaration, resources
from lib.refusal import Refusal

TARGETS = {
    "x86_64-unknown-linux-gnu": {
        "simplex": "linux-x86_64",
        "key": "linux-x64",
        "format": "tar.gz",
        "executable": "simplex",
    },
    "aarch64-apple-darwin": {
        "simplex": "darwin-aarch64",
        "key": "darwin-arm64",
        "format": "tar.gz",
        "executable": "simplex",
    },
    "x86_64-pc-windows-msvc": {
        "simplex": "windows-x86_64",
        "key": "windows-x64",
        "format": "zip",
        "executable": "simplex.exe",
    },
}
REGISTRIES = resources.read_json("registries.json")["simplex"]
AUTHORITY = "https://releases.simplex.perish.uk"
CHANNEL = "stable"
LIMIT = 256 * 1024 * 1024
TIMEOUT = 60
SHA1 = re.compile(r"^[0-9a-f]{40}$")
SHA256 = re.compile(r"^[0-9a-f]{64}$")
SCOPE = re.compile(r"^[a-z][a-z0-9]*$")
LEMMA = re.compile(r"^[a-z][a-z0-9]*(?:\.[a-z][a-z0-9]*)?$")
SEMVER = re.compile(r"^(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)$")
CHANNEL_NAME = re.compile(r"^[a-z][a-z0-9]*$")
CONTROL = re.compile(r"[\s\x00-\x1f\x7f]")
MODULES = (
    [
        "lib.package.simplex.spec",
        "lib.package.simplex.basis",
        "lib.package.simplex.seed",
        "lib.package.simplex.lemma",
        "lib.package.simplex.build",
    ],
    ["build/config.json", "releases.json", "identity/format.json", "registries.json"],
)


def valid_url(value):
    if not isinstance(value, str) or not value or CONTROL.search(value):
        return False
    parsed = urlsplit(value)
    return parsed.scheme == "https" and bool(parsed.hostname) and parsed.username is None and parsed.password is None


def valid_digest(value):
    return isinstance(value, str) and SHA256.fullmatch(value) is not None


def valid_blob(value):
    return isinstance(value, str) and SHA1.fullmatch(value) is not None


def regular(source, relative):
    root = Path(source).resolve()
    current = root
    for part in PurePosixPath(relative).parts:
        current = current / part
        if current.is_symlink():
            raise Refusal(f"{relative} must not traverse a symlink")
    if not current.is_file() or not current.resolve().is_relative_to(root):
        raise Refusal(f"{relative} must be a regular file inside the product")
    return current


def parse_seed(seed, targets):
    if not isinstance(seed, dict):
        raise Refusal("[release.simplex.seed] must be a table")
    if not seed:
        return {}
    if set(seed) != set(targets):
        raise Refusal("[release.simplex.seed] must match declared [release].targets exactly")
    parsed = {}
    for target in targets:
        entry = seed[target]
        if not isinstance(entry, dict) or set(entry) != {"url", "digest"}:
            raise Refusal(f"[release.simplex.seed.{target}] requires exactly url and digest")
        if not valid_url(entry["url"]):
            raise Refusal(f"[release.simplex.seed.{target}].url must be an https URL with a host and no credentials")
        if not valid_digest(entry["digest"]):
            raise Refusal(f"[release.simplex.seed.{target}].digest must be 64 lowercase hex characters")
        parsed[target] = {"url": entry["url"], "digest": entry["digest"]}
    return parsed


def parse_lemmas(table, source):
    raw = table.get("lemmas")
    if raw is None:
        if "registry" in table:
            raise Refusal("[release.simplex].registry requires [release.simplex].lemmas")
        return None
    if not isinstance(raw, list) or any(not isinstance(seat, str) or not LEMMA.fullmatch(seat) for seat in raw):
        raise Refusal("[release.simplex].lemmas must list valid Lemma names")
    if len(set(raw)) != len(raw):
        raise Refusal("[release.simplex].lemmas must not repeat Lemma names")
    if not raw:
        if "registry" in table:
            raise Refusal("[release.simplex].registry requires non-empty [release.simplex].lemmas")
        return None
    registry = table.get("registry", "perish")
    if not isinstance(registry, str) or registry not in REGISTRIES:
        raise Refusal(f"Simplex registry {registry!r} is not configured")
    for seat in raw:
        regular(source, f"lemmas/{seat}/simplex.toml")
    return {"registry": registry, "lemmas": list(raw)}


def check_binaries(source, held, bootstrap, targets):
    names = held.get("binaries", [])
    if not targets:
        raise Refusal("[release.simplex] supports only Linux x64, macOS arm64, and Windows x64 targets")
    for name in names:
        regular(source, f"apps/{name}/main.sx")
    if not bootstrap:
        return
    overrides = held.get("binary", {})
    per = overrides.get("simplex", {}).get("targets", targets) if isinstance(overrides, dict) and isinstance(overrides.get("simplex"), dict) else targets
    if "simplex" not in names or not all(target in per for target in targets):
        raise Refusal("[release.simplex].bootstrap requires simplex in every declared target")
    regular(source, "lemmas/cli/process.sx")


def declared(source):
    held = declaration.release(source)
    if "simplex" not in held:
        return None
    table = held["simplex"]
    if not isinstance(table, dict) or set(table) - {"bootstrap", "seed", "registry", "lemmas"}:
        raise Refusal("[release.simplex] takes only bootstrap, seed, registry, and lemmas")
    if "cargo" in held or (Path(source) / "Cargo.toml").exists() or (Path(source) / "Cargo.toml").is_symlink():
        raise Refusal("Simplex release cannot be mixed with Cargo.toml or [release.cargo]")
    regular(source, "simplex.toml")
    targets = held.get("targets", [])
    if not isinstance(targets, list) or any(target not in TARGETS for target in targets):
        raise Refusal("[release.simplex] supports only Linux x64, macOS arm64, and Windows x64 targets")
    names = held.get("binaries", [])
    if not isinstance(names, list) or any(not isinstance(name, str) or not name for name in names):
        raise Refusal("[release.simplex] binaries must be non-empty strings")
    published = parse_lemmas(table, source)
    if not names and published is None:
        raise Refusal("[release.simplex] requires non-empty [release].binaries or [release.simplex].lemmas")
    bootstrap = table.get("bootstrap", False)
    if type(bootstrap) is not bool:
        raise Refusal("[release.simplex].bootstrap must be true or false")
    if names:
        check_binaries(source, held, bootstrap, targets)
        parsed_seed = parse_seed(table.get("seed", {}), targets)
    else:
        if bootstrap or table.get("seed"):
            raise Refusal("[release.simplex] bootstrap and seed require [release].binaries")
        parsed_seed = {}
    return {"bootstrap": bootstrap, "seed": parsed_seed, **(published or {})}
