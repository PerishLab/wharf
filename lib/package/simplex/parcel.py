import hashlib
from pathlib import Path

from lib.content import canonical, implementation
from lib.package.simplex import lemma
from lib.package.simplex.spec import regular
from lib.refusal import Refusal


def identity():
    modules = ["lib.package.simplex.parcel", "lib.parameters"]
    return canonical.digest(implementation.resourced(modules, ["registries.json", "parameters.json"]))


def coordinate(reference):
    parts = reference.split("/")
    if len(parts) != len(lemma.COORDINATE_KEYS):
        raise Refusal("expected scope/name/version/channel")
    return lemma.valid_coordinate(dict(zip(lemma.COORDINATE_KEYS, parts)))


def read(root, prefix, expected, record=None):
    evidence = {} if record is None else record
    evidence["stage"] = "source.tar"
    archive = regular(root, prefix + "source.tar").read_bytes()
    evidence["source"] = hashlib.sha256(archive).hexdigest()
    evidence["stage"] = "seal.toml"
    raw = regular(root, prefix + "seal.toml").read_bytes()
    evidence["seal"] = hashlib.sha256(raw).hexdigest()
    evidence["stage"] = "seal"
    seal = lemma.parse_seal(raw, expected)
    evidence["stage"] = "source"
    if evidence["source"] != seal["source"]:
        raise Refusal("source.tar digest disagrees with emitted seal.toml")
    evidence.update(stage="passed", ok=True, api=seal["api"], abi=seal["abi"])
    return archive, raw, seal


def inspect(values, evidence):
    expected = coordinate(values["reference"])
    evidence["coordinate"] = lemma.prefix(expected)
    root = Path(values["source"])
    if root.is_symlink() or not root.is_dir():
        raise Refusal("source must be a local parcel directory")
    read(root, "", expected, evidence)
