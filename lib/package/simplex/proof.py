from lib.package.simplex.spec import CHANNEL, TARGETS, valid_blob, valid_digest, valid_url
from lib.refusal import Refusal


def require(condition, reason):
    if not condition:
        raise Refusal(reason)


def select(entries, unit):
    bind_name = f"bind-{unit}"
    require(bind_name in entries and isinstance(entries[bind_name].get("key"), str), f"plan has no complete {unit} bind entry")
    cargo_name = f"binary-{unit}"
    simplex_name = f"simplex-{unit}"
    has_cargo = cargo_name in entries
    has_simplex = simplex_name in entries
    require(has_cargo != has_simplex, f"plan must carry exactly one of {cargo_name} or {simplex_name}")
    name = cargo_name if has_cargo else simplex_name
    require(isinstance(entries[name].get("key"), str), f"plan entry {name} lacks a workload key")
    return name, "cargo" if has_cargo else "simplex"


def configuration(basis, selected, runner):
    require(isinstance(basis, dict) and set(basis) == {"entry", "seed", "manifest", "sources"}, "Simplex build basis is incomplete")
    held = basis["entry"]
    require(isinstance(held, dict) and set(held) == {"kind", "binaries", "target", "runner", "bootstrap"}, "Simplex build entry fields differ")
    require(held["kind"] == "simplex-binary" and held["target"] == selected and selected in TARGETS and held["runner"] == runner, "Simplex build target or runner is unsupported")
    require(type(held["bootstrap"]) is bool, "Simplex build bootstrap flag is invalid")
    require(isinstance(held["binaries"], list) and held["binaries"] and all(isinstance(name, str) and name for name in held["binaries"]) and len(set(held["binaries"])) == len(held["binaries"]), "Simplex build binaries are incomplete")
    seed = basis["seed"]
    require(isinstance(seed, dict) and seed.get("mode") in ("pinned", "channel"), "Simplex seed configuration is unsupported")
    if seed["mode"] == "pinned":
        require(set(seed) == {"mode", "url", "digest"} and valid_url(seed["url"]) and valid_digest(seed["digest"]), "Simplex pinned seed configuration is invalid")
    else:
        require(set(seed) == {"mode", "authority", "channel"} and valid_url(seed["authority"]) and seed["channel"] == CHANNEL, "Simplex channel seed configuration is invalid")
    manifest = basis["manifest"]
    require(isinstance(manifest, dict) and set(manifest) == {"plumb.toml", "simplex.toml"} and all(valid_blob(value) for value in manifest.values()), "Simplex build manifest coverage is incomplete")
    sources = basis["sources"]
    require(isinstance(sources, dict) and sources and all(isinstance(path, str) and path and valid_blob(value) for path, value in sources.items()) and any(path.endswith(".sx") for path in sources), "Simplex build source object coverage is incomplete")


def receipt(held, basis, expected):
    product, selected, names, expected_files = expected
    require(isinstance(held, dict) and held.get("action") == "ship.simplex" and held.get("product") == product and held.get("target") == selected and held.get("binaries") == names, "Simplex build receipt identity differs")
    require(type(held.get("bootstrap")) is bool and held["bootstrap"] == basis["entry"]["bootstrap"], "Simplex build receipt bootstrap differs")
    driver = held.get("driver")
    require(isinstance(driver, dict) and set(driver) == {"mode", "url", "archive_sha256", "driver_sha256"}, "Simplex build receipt driver facts are incomplete")
    require(driver["mode"] == basis["seed"]["mode"] and valid_url(driver["url"]) and valid_digest(driver["archive_sha256"]) and valid_digest(driver["driver_sha256"]), "Simplex build receipt driver identity is invalid")
    if basis["seed"]["mode"] == "pinned":
        require(driver["url"] == basis["seed"]["url"] and driver["archive_sha256"] == basis["seed"]["digest"], "Simplex build receipt driver differs from pinned seed")
    require(held.get("files") == expected_files, "Simplex build receipt bytes differ from recorded files")
