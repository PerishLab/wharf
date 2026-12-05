import hashlib
import json
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lib.content import canonical, implementation
from lib.identity import bind, format as identity_format
from lib.identity.bind import control, spec as bind_spec, verification
from lib.process.association import chain as association_chain
from lib.refusal import Refusal
from lib.store import workload
from tests.lib.identity.test_pe import image as portable

TARGET = "x86_64-unknown-linux-gnu"
WINDOWS = "x86_64-pc-windows-msvc"
REPO = "PerishLab/simplex"
MARKER = "v0.1.0"
COMMIT = "a" * 40
TREE = "b" * 40
WHARF = "c" * 40
SOURCE = {"repository": REPO, "marker": MARKER, "commit": COMMIT, "tree": TREE}


def sha256(body):
    return hashlib.sha256(body).hexdigest()


def relid_region(prefix="SIMPLEX", target=TARGET):
    reg = bytearray(identity_format.SIZE)
    reg[:16] = identity_format.MAGIC
    reg[16:16 + len(prefix)] = prefix.encode()
    reg[120:120 + len(target)] = target.encode()
    return bytes(reg)


def pe_with_relid(prefix="SIMPLEX"):
    body = bytearray(portable(relid_region(prefix, WINDOWS), sections=(".relid", ".rdata")))
    struct.pack_into("<II", body, 88 + 112 + 6 * 8, 0x2000, 28)
    start = 64 + 24 + 240 + 80 + 4096
    body[start:start + 28] = struct.pack("<IIHHIIII", 0, 0, 0, 0, 16, 0, 0, 0)
    return bytes(body)


def elf_with_relid(prefix="SIMPLEX"):
    content = relid_region(prefix, TARGET)
    names = b"\0.relid\0.shstrtab\0"
    body = bytearray(64)
    offset = len(body)
    body += content
    strings = len(body)
    body += names
    shoff = len(body)
    headers = [
        struct.pack("<IIQQQQIIQQ", 0, 0, 0, 0, 0, 0, 0, 0, 0, 0),
        struct.pack("<IIQQQQIIQQ", 1, 1, 0, 0, offset, len(content), 0, 0, 1, 0),
        struct.pack("<IIQQQQIIQQ", 8, 3, 0, 0, strings, len(names), 0, 0, 1, 0),
    ]
    body += b"".join(headers)
    header = bytearray(64)
    header[:6] = b"\x7fELF\x02\x01"
    struct.pack_into("<HH", header, 16, 2, 62)
    struct.pack_into("<Q", header, 40, shoff)
    struct.pack_into("<HHH", header, 58, 64, len(headers), 2)
    body[:64] = header
    return bytes(body)


class MemoryBucket:
    def __init__(self):
        self.objects = {}

    def exists(self, key):
        return key in self.objects

    def get(self, key):
        return self.objects[key]

    def put(self, key, body):
        self.objects[key] = body

    def create(self, key, body):
        self.objects[key] = body


def store_workload(bucket, spec_pair, files, context):
    basis_held, modules = spec_pair
    key = workload.key(basis_held, implementation.resourced(*modules))
    prefix = workload.prefix(key)
    bucket.put(prefix + "basis.json", canonical.encode(basis_held))
    recorded = {}
    for name, body in sorted(files.items()):
        bucket.put(prefix + f"blobs/{name}", body)
        recorded[name] = {"size": len(body), "sha256": sha256(body)}
    record = {"hash_version": workload.HASH_VERSION, "key": key, "context": context, "files": recorded}
    bucket.put(prefix + "record.json", canonical.encode(record))
    return key


def fixture_world(target=TARGET, unit="linux", runner="ubuntu-24.04", raw=None):
    bucket = MemoryBucket()
    raw_bin = elf_with_relid("SIMPLEX") if raw is None else raw
    suffix = ".exe" if "windows" in target else ""
    artifact = f"simplex-{target}{suffix}"
    context = {"repository": REPO, "marker": MARKER, "wharf": WHARF, "run": "100", "attempt": "1"}
    build_basis = {
        "entry": {"kind": "simplex-binary", "binaries": ["simplex"], "target": target, "runner": runner, "bootstrap": True},
        "seed": {"mode": "pinned", "url": "https://releases.simplex.perish.uk/v1/seed.tar.gz", "digest": "d" * 64},
        "manifest": {"plumb.toml": "1" * 40, "simplex.toml": "2" * 40},
        "sources": {"apps/simplex/main.sx": "3" * 40, "simplex.toml": "2" * 40},
    }
    build_receipt = {
        "action": "ship.simplex",
        "binaries": ["simplex"],
        "bootstrap": True,
        "driver": {"mode": "pinned", "url": "https://releases.simplex.perish.uk/v1/seed.tar.gz", "archive_sha256": "d" * 64, "driver_sha256": "e" * 64},
        "files": {artifact: {"size": len(raw_bin), "sha256": sha256(raw_bin)}},
        "product": "simplex",
        "target": target,
    }
    build_key = store_workload(bucket, (build_basis, bind_spec.SIMPLEX), {artifact: raw_bin, "receipt.json": (json.dumps(build_receipt, indent=2, sort_keys=True) + "\n").encode()}, context)
    with tempfile.TemporaryDirectory() as scratch:
        root = Path(scratch)
        built_dir = root / "built"
        built_dir.mkdir()
        (built_dir / artifact).write_bytes(raw_bin)
        bound_dir = root / "bound"
        bind.perform(bind.Artifact(built_dir, "simplex", target), bind.Release(**SOURCE), build_key, str(bound_dir))
        bound_files = {path.name: path.read_bytes() for path in bound_dir.iterdir() if path.is_file()}
    bind_basis = {"entry": {"kind": "binary-identity", "binary": build_key}, "identity": SOURCE}
    bind_key = store_workload(bucket, (bind_basis, bind_spec.BIND), bound_files, context)
    snapshot = {"schema": "wharf.release.snapshot/v1", "source": SOURCE, "head": COMMIT, "tree": TREE, "packages": [], "controls": {}, "domain": {"rust.version": "1.99.0"}, "guard": {}}
    entries = {
        f"simplex-{unit}": {"key": build_key, "decision": "run"},
        f"bind-{unit}": {"key": bind_key, "decision": "run"},
    }
    plan_doc = {"schema": 1, "context": {**SOURCE, "wharf": WHARF, "run": "100", "attempt": "1", "snapshot": snapshot}, "entries": entries}
    bucket.put(f"plan/{REPO}/{MARKER}/100-1.json", canonical.encode(plan_doc))
    declaration = {"manifest": "f" * 64, "target": target, "built": ["simplex"], "installed": ["simplex"]}
    model = {"manifest": "f" * 64, "targets": {target: {"built": ["simplex"], "installed": ["simplex"]}}, "windows": "user"}
    return bucket, plan_doc, declaration, model


class SimplexProofTests(unittest.TestCase):
    def test_build_proof_and_native_proof_verify_simplex_chain(self):
        bucket, plan_doc, declaration, _ = fixture_world()
        with mock.patch.object(control, "trusted", return_value=None):
            verified = verification.chain(bucket, SOURCE, plan_doc, declaration)
            self.assertIn("simplex", verified["binaries"])
        pe_bin = pe_with_relid("SIMPLEX")
        win_bucket, win_plan, _, win_model = fixture_world(WINDOWS, "windows", "windows-2025", pe_bin)
        with mock.patch.object(control, "trusted", return_value=None):
            native = association_chain.verify(win_bucket, SOURCE, win_plan, (win_model, WINDOWS))
            self.assertEqual(native["target"], WINDOWS)
            self.assertIn("simplex", native["binaries"])

    def test_refuses_both_or_neither_build_entries(self):
        bucket, plan_doc, declaration, _ = fixture_world()
        plan_doc["entries"]["binary-linux"] = {"key": "0" * 64, "decision": "run"}
        with self.assertRaisesRegex(Refusal, "exactly one"):
            verification.chain(bucket, SOURCE, plan_doc, declaration)
        del plan_doc["entries"]["binary-linux"]
        del plan_doc["entries"]["simplex-linux"]
        with self.assertRaisesRegex(Refusal, "exactly one"):
            verification.chain(bucket, SOURCE, plan_doc, declaration)
