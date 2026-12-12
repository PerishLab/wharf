import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

from lib.package.simplex import publish


REFERENCE = "perish/keel/0.34.913/stable"
SURFACE = b"\xab" * 32
API = hashlib.sha256(b"simplex.semantic/v1\n" + SURFACE).hexdigest()
ABI = hashlib.sha256(b"simplex.layout/v1\n").hexdigest()
CONTRACT = f'[contract]\nsurface = "{SURFACE.hex()}"\nlayout = ""\n'.encode()


def archive():
    content = b"pub fn value() -> i64 { 1 }\n"
    buffer = io.BytesIO()
    member = tarfile.TarInfo("main.sx")
    member.size = len(content)
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        tar.addfile(member, io.BytesIO(content))
    return buffer.getvalue()


def snapshot(root):
    entries = {}
    for path in (root, *root.rglob("*")):
        meta = path.lstat()
        content = None
        if path.is_symlink():
            content = path.readlink()
        elif path.is_file():
            content = path.read_bytes()
        entries[path.relative_to(root)] = (meta.st_mode, meta.st_mtime_ns, content)
    return entries


class SimplexParcelCommandTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.home = self.root / "home"
        self.directory = self.home / "store" / REFERENCE
        self.directory.mkdir(parents=True)
        self.source = self.directory / "source.tar"
        self.seal = self.directory / "seal.toml"
        payload = archive()
        self.source.write_bytes(payload)
        self.seal.write_text(
            'schema = "simplex.seal/v1"\nscope = "perish"\nname = "keel"\n'
            'version = "0.34.913"\nchannel = "stable"\n'
            f'source = "{hashlib.sha256(payload).hexdigest()}"\napi = "{API}"\nabi = "{ABI}"\n',
            encoding="utf-8",
        )

    def verify(self, stage, reference=REFERENCE):
        before = snapshot(self.root)
        result = subprocess.run(
            [sys.executable, "-B", "-m", "scripts.selfcheck", "simplex-parcel",
             "--reference", reference, "--source", str(self.directory)],
            env={"PATH": os.defpath, "HOME": str(self.home), "SIMPLEX_HOME": str(self.home),
                 "TMPDIR": str(self.root), "TEMP": str(self.root), "TMP": str(self.root)},
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(snapshot(self.root), before)
        passed = stage == "passed"
        self.assertEqual(result.returncode, 0 if passed else 2, result.stderr or result.stdout)
        try:
            report = json.loads(result.stdout)
        except ValueError:
            self.fail(f"Expected one JSON report, received {result.stdout!r} with stderr {result.stderr!r}")
        self.assertEqual(report["schema"], "wharf.simplex-parcel/v1")
        self.assertRegex(report["tool"], r"\A[0-9a-f]{64}\Z")
        self.assertEqual(report["coordinate"], reference)
        self.assertIs(report["ok"], passed)
        self.assertEqual(report["stage"], stage)
        if passed:
            self.assertEqual((report["api"], report["abi"]), (API, ABI))
        else:
            self.assertIsInstance(report["detail"], str)
            self.assertTrue(report["detail"].strip())
        return report

    def assert_digests(self, report, source=True, seal=True):
        for field, path, read in (("source", self.source, source), ("seal", self.seal, seal)):
            with self.subTest(field=field):
                expected = hashlib.sha256(path.read_bytes()).hexdigest() if read else None
                self.assertEqual(report.get(field), expected)

    def test_historical_seal(self):
        self.assert_digests(self.verify("passed"))

    def test_seal_with_contract(self):
        self.seal.write_bytes(self.seal.read_bytes() + CONTRACT)
        report = self.verify("passed")
        coordinate = {"scope": "perish", "name": "keel", "version": "0.34.913", "channel": "stable"}
        source, seal, parsed = publish.read_parcel(self.home, REFERENCE, coordinate)
        self.assertEqual(report["source"], hashlib.sha256(source).hexdigest())
        self.assertEqual(report["seal"], hashlib.sha256(seal).hexdigest())
        self.assertEqual((report["api"], report["abi"]), (parsed["api"], parsed["abi"]))

    def test_coordinate_mismatch(self):
        self.assert_digests(self.verify("seal", "perish/keel/0.34.914/stable"))

    def test_source_digest_mismatch(self):
        self.source.write_bytes(self.source.read_bytes() + b"tampered")
        self.assert_digests(self.verify("source"))

    def test_unknown_seal_field(self):
        self.seal.write_bytes(self.seal.read_bytes() + b"unknown = 1\n")
        self.assert_digests(self.verify("seal"))

    def test_contract_digest_mismatch(self):
        self.seal.write_bytes(self.seal.read_bytes() + CONTRACT.replace(b"ab", b"cd"))
        self.assert_digests(self.verify("seal"))

    def test_missing_source(self):
        self.source.unlink()
        self.assert_digests(self.verify("source.tar"), source=False, seal=False)

    def test_missing_seal(self):
        self.seal.unlink()
        self.assert_digests(self.verify("seal.toml"), seal=False)

    def test_source_symlink(self):
        self.assert_symlink_refused(self.source)

    def test_seal_symlink(self):
        self.assert_symlink_refused(self.seal)

    def assert_symlink_refused(self, path):
        target = path.rename(self.root / path.name)
        try:
            path.symlink_to(target)
        except (NotImplementedError, OSError) as error:
            self.skipTest(f"Symlinks unavailable: {error}")
        self.assert_digests(self.verify(path.name), source=path == self.seal, seal=False)
