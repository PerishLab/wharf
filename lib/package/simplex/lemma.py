import hashlib
import re
import tomllib
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from lib.content import marker
from lib.package.simplex.spec import CHANNEL_NAME, LEMMA, LIMIT, REGISTRIES, SCOPE, SEMVER, TIMEOUT, regular, valid_digest
from lib.refusal import Refusal

SEAL_SCHEMA = "simplex.seal/v1"
LEMMA_SCHEMA = "simplex.lemma/v1"
WORKSPACE_SCHEMA = "simplex.workspace/v1"
COORDINATE_KEYS = ("scope", "name", "version", "channel")
SEAL_KEYS = frozenset({"schema", *COORDINATE_KEYS, "source", "api", "abi", "dependencies", "contract"})
LOCKED_KEYS = frozenset({"alias", *COORDINATE_KEYS, "source", "api", "abi"})
VERSION_LINE = re.compile(r'^(\s*version\s*=\s*)"[^"]*"(\s*)$')
CHANNEL_LINE = re.compile(r'^(\s*channel\s*=\s*)"[^"]*"(\s*)$')


def marker_coordinate(release_marker):
    major, minor, patch, stage, ordinal = marker.parts(release_marker).groups()
    version = f"{major}.{minor}.{patch}"
    channel = "stable" if stage is None else f"{stage}{ordinal}"
    if not SEMVER.fullmatch(version) or not CHANNEL_NAME.fullmatch(channel):
        raise Refusal(f"marker {release_marker!r} has no valid Simplex coordinate")
    return version, channel


def valid_coordinate(table, label="Lemma coordinate"):
    if not isinstance(table, dict) or any(not isinstance(table.get(key), str) for key in COORDINATE_KEYS):
        raise Refusal(f"{label} requires string scope, name, version, and channel")
    coord = {key: table[key] for key in COORDINATE_KEYS}
    checks = (SCOPE.fullmatch(coord["scope"]), LEMMA.fullmatch(coord["name"]), SEMVER.fullmatch(coord["version"]), CHANNEL_NAME.fullmatch(coord["channel"]))
    if not all(checks):
        raise Refusal(f"{label} {prefix(coord)!r} violates Simplex coordinate grammar")
    return coord


def prefix(coord):
    return f"{coord['scope']}/{coord['name']}/{coord['version']}/{coord['channel']}"


def parse_locked(rows):
    if not isinstance(rows, list):
        raise Refusal("simplex.seal/v1 dependencies must be an array of tables")
    locked = []
    for row in rows:
        if not isinstance(row, dict) or set(row) != LOCKED_KEYS:
            raise Refusal("simplex.seal/v1 dependency entry has invalid fields")
        if not isinstance(row["alias"], str) or not LEMMA.fullmatch(row["alias"]):
            raise Refusal("simplex.seal/v1 dependency alias is invalid")
        coord = valid_coordinate(row, "simplex.seal/v1 dependency")
        if not all(valid_digest(row[key]) for key in ("source", "api", "abi")):
            raise Refusal("simplex.seal/v1 dependency digests must be 64 lowercase hex characters")
        locked.append({"alias": row["alias"], "coordinate": coord, "source": row["source"], "api": row["api"], "abi": row["abi"]})
    return locked


def verify_contract(doc):
    contract = doc["contract"]
    if not isinstance(contract, dict) or set(contract) != {"surface", "layout"}:
        raise Refusal("invalid simplex.seal/v1 contract fields")
    for field, target, domain in (("surface", "api", b"simplex.semantic/v1\n"), ("layout", "abi", b"simplex.layout/v1\n")):
        text = contract[field]
        if not isinstance(text, str) or len(text) % 64 or not re.fullmatch("[0-9a-f]*", text):
            raise Refusal(f"invalid simplex.seal/v1 contract {field}")
        if hashlib.sha256(domain + bytes.fromhex(text)).hexdigest() != doc[target]:
            raise Refusal(f"simplex.seal/v1 contract {field} digest mismatch")


def parse_seal(raw, expected=None):
    body = raw.encode("utf-8") if isinstance(raw, str) else raw
    if not isinstance(body, (bytes, bytearray)) or len(body) > 1048576:
        raise Refusal("simplex.seal/v1 exceeds size bounds")
    try:
        doc = tomllib.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise Refusal("simplex.seal/v1 is not valid UTF-8 TOML") from error
    if doc.get("schema") != SEAL_SCHEMA or not set(doc) <= SEAL_KEYS:
        raise Refusal("simplex.seal/v1 schema or top-level keys are invalid")
    coord = valid_coordinate(doc, "simplex.seal/v1")
    if not all(valid_digest(doc.get(key)) for key in ("source", "api", "abi")):
        raise Refusal("simplex.seal/v1 digests must be 64 lowercase hex characters")
    if "contract" in doc:
        verify_contract(doc)
    if expected is not None and coord != expected:
        raise Refusal(f"simplex.seal/v1 coordinate {prefix(coord)} differs from expected {prefix(expected)}")
    return {"coordinate": coord, "source": doc["source"], "api": doc["api"], "abi": doc["abi"], "dependencies": parse_locked(doc.get("dependencies", []))}


def parse_edges(table, label):
    if not isinstance(table, dict):
        raise Refusal(f"{label} [dependencies] must be a table")
    local, external = [], []
    for alias, spec in sorted(table.items()):
        if not isinstance(alias, str) or not LEMMA.fullmatch(alias) or not isinstance(spec, dict):
            raise Refusal(f"{label} dependency {alias!r} is malformed")
        if set(spec) == {"workspace"} and isinstance(spec["workspace"], str) and spec["workspace"]:
            local.append(alias if spec["workspace"] == "*" else spec["workspace"])
        elif set(spec) == set(COORDINATE_KEYS):
            external.append(valid_coordinate(spec, f"{label} dependency {alias}"))
        else:
            raise Refusal(f"{label} dependency {alias!r} must be workspace or 4-tuple coordinate")
    return local, external


def read_manifest(path):
    try:
        doc = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise Refusal(f"{path} is not valid UTF-8 TOML") from error
    if doc.get("schema") != LEMMA_SCHEMA or not isinstance(doc.get("lemma"), dict):
        raise Refusal(f"{path} must declare schema = {LEMMA_SCHEMA!r} and [lemma]")
    coord = valid_coordinate(doc["lemma"], str(path))
    local, external = parse_edges(doc.get("dependencies", {}), str(path))
    return {"coordinate": coord, "workspace": local, "external": external}


def discover(source):
    root = Path(source)
    regular(root, "simplex.toml")
    lemmas_dir = root / "lemmas"
    found = {}
    if not lemmas_dir.is_dir():
        return found
    for child in sorted(lemmas_dir.iterdir()):
        manifest = child / "simplex.toml"
        if child.is_dir() and not child.is_symlink() and manifest.is_file() and not manifest.is_symlink():
            seat = child.name
            found[seat] = read_manifest(regular(root, f"lemmas/{seat}/simplex.toml"))
    return found


def visit_seat(seat, graph, result):
    known, by_name, selected, state = graph
    order, seen_coords = result
    if state.get(seat) == "done":
        return
    if state.get(seat) == "open":
        raise Refusal(f"workspace Lemma dependency cycle at {seat}")
    state[seat] = "open"
    for target in known[seat]["workspace"]:
        resolved = target if target in known else by_name.get(target)
        if resolved is None:
            raise Refusal(f"Lemma {seat} references unknown workspace dependency {target!r}")
        if resolved not in selected:
            raise Refusal(f"published Lemma {seat} depends on unpublished workspace Lemma {resolved}")
        visit_seat(resolved, graph, result)
    state[seat] = "done"
    coord = known[seat]["coordinate"]
    pair = (coord["scope"], coord["name"])
    if pair in seen_coords:
        raise Refusal(f"duplicate Lemma coordinate {pair[0]}/{pair[1]}")
    seen_coords.add(pair)
    order.append({"seat": seat, "scope": pair[0], "name": pair[1], "manifest": known[seat]})


def ordered(source, seats):
    known = discover(source)
    by_name = {info["coordinate"]["name"]: seat for seat, info in known.items()}
    for seat in seats:
        if seat not in known:
            known[seat] = read_manifest(regular(source, f"lemmas/{seat}/simplex.toml"))
            by_name[known[seat]["coordinate"]["name"]] = seat
    order, seen_coords, state = [], set(), {}
    for seat in seats:
        visit_seat(seat, (known, by_name, set(seats), state), (order, seen_coords))
    return order


def rewrite_lemma(path, version, channel):
    lines, section = [], ""
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped
        elif section == "[lemma]":
            line = VERSION_LINE.sub(rf'\1"{version}"\2', CHANNEL_LINE.sub(rf'\1"{channel}"\2', line))
        lines.append(line)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def bind(workspace, release_marker, seats):
    version, channel = marker_coordinate(release_marker)
    known = discover(workspace)
    for seat in seats:
        coord = (known.get(seat) or read_manifest(regular(workspace, f"lemmas/{seat}/simplex.toml")))["coordinate"]
        if coord["version"] not in ("0.0.0", version) or coord["channel"] not in ("stable", channel):
            raise Refusal(f"Lemma {seat} declares {coord['version']}/{coord['channel']}, incompatible with {release_marker}")
    for seat in sorted(set(known) | set(seats)):
        rewrite_lemma(Path(workspace) / "lemmas" / seat / "simplex.toml", version, channel)
    ws_path = Path(workspace) / "simplex.toml"
    ws_text = ws_path.read_text(encoding="utf-8")
    ws_doc = tomllib.loads(ws_text)
    if ws_doc.get("schema") != WORKSPACE_SCHEMA:
        raise Refusal(f"simplex.toml must declare schema = {WORKSPACE_SCHEMA!r}")
    all_seats = sorted(set(known) | set(seats))
    if "members" not in ws_doc and all_seats:
        members = ", ".join(f'"lemmas/{seat}"' for seat in all_seats)
        ws_path.write_text(ws_text.rstrip("\n") + f"\nmembers = [{members}]\n", encoding="utf-8")
    return version, channel


def fetch_url(url):
    try:
        with urlopen(Request(url, headers={"User-Agent": "wharf-simplex/1"}), timeout=TIMEOUT) as response:
            body = response.read(LIMIT + 1)
    except HTTPError as error:
        if error.code == 404:
            return None
        raise Refusal(f"Simplex registry GET {url} failed with HTTP {error.code}") from error
    except (URLError, OSError) as error:
        raise Refusal(f"Simplex registry GET {url} failed: {error}") from error
    if len(body) > LIMIT:
        raise Refusal(f"Simplex registry object {url} exceeds {LIMIT} bytes")
    return body


def external_coordinates(source):
    root = Path(source)
    coords = []
    for base in (root / "lemmas", root / "apps"):
        if not base.is_dir():
            continue
        for child in sorted(base.iterdir()):
            manifest = child / "simplex.toml"
            if child.is_dir() and not child.is_symlink() and manifest.is_file() and not manifest.is_symlink():
                doc = tomllib.loads(manifest.read_text(encoding="utf-8"))
                _, ext = parse_edges(doc.get("dependencies", {}), str(manifest))
                coords.extend(ext)
    return coords


def pull_one(home, origin, coord, state):
    reader, seen, active = state
    key = prefix(coord)
    if key in seen:
        return seen[key]
    if key in active:
        raise Refusal(f"cyclic external Simplex dependency {key}")
    active.add(key)
    seal_bytes = reader(f"{origin}{key}/seal.toml")
    tar_bytes = None if seal_bytes is None else reader(f"{origin}{key}/source.tar")
    if seal_bytes is None or tar_bytes is None:
        raise Refusal(f"missing external Simplex dependency {key} at {origin}")
    seal = parse_seal(seal_bytes, coord)
    if hashlib.sha256(tar_bytes).hexdigest() != seal["source"]:
        raise Refusal(f"external Simplex dependency {key} source.tar digest disagrees with seal.toml")
    for nested in seal["dependencies"]:
        child = pull_one(home, origin, nested["coordinate"], state)
        if (child["source"], child["api"], child["abi"]) != (nested["source"], nested["api"], nested["abi"]):
            raise Refusal(f"transitive Simplex dependency {prefix(nested['coordinate'])} disagrees with {key} seal")
    target_dir = Path(home) / "store" / key
    target_dir.mkdir(parents=True, exist_ok=True)
    (target_dir / "source.tar").write_bytes(tar_bytes)
    (target_dir / "seal.toml").write_bytes(seal_bytes if isinstance(seal_bytes, bytes) else seal_bytes.encode("utf-8"))
    active.remove(key)
    seen[key] = seal
    return seal


def hydrate(source, home, reader=None):
    target_home = Path(home)
    (target_home / "store").mkdir(parents=True, exist_ok=True)
    ws = Path(source) / "simplex.toml"
    if not ws.is_file() or ws.is_symlink():
        return {}
    coords = external_coordinates(source)
    if not coords:
        return {}
    origin = REGISTRIES["perish"]["origin"].rstrip("/") + "/"
    seen = {}
    fetch = fetch_url if reader is None else reader
    for coord in coords:
        pull_one(target_home, origin, coord, (fetch, seen, set()))
    return seen
