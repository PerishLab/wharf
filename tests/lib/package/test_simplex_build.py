import hashlib
import io
import json
import struct
import subprocess
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from lib.package.simplex import build, publish, seed
from lib.refusal import Refusal
from tests.lib.identity.test_pe import image
from tests.lib.package.test_simplex_basis import init_repo

LINUX = "x86_64-unknown-linux-gnu"
WINDOWS = "x86_64-pc-windows-msvc"


def lemma_sources():
    files = {"simplex.toml": 'schema = "simplex.workspace/v1"\nlemmas = ["small", "large"]\n'}
    for name in ("small", "large"):
        files[f"lemmas/{name}/simplex.toml"] = (
            f'schema = "simplex.lemma/v1"\n[lemma]\nscope = "perish"\nname = "{name}"\nversion = "0.0.0"\nchannel = "stable"\n'
        )
        files[f"lemmas/{name}/main.sx"] = "pub fn value() -> i64 { 1 }\n"
    return files


class SimplexParcelTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.root = Path(self.scratch.name)
        init_repo(self.root, '[identity]\nns = "sample"\n[release.simplex]\nlemmas = ["small", "large"]\n', lemma_sources())
        self.payload = b"source archive"
        self.contract = b'[contract]\nsurface = "' + b"ab" * 32 + b'"\nlayout = ""\n'
        self.confirm = mock.Mock()
        self.writer = mock.Mock()
        self.reader = mock.Mock()

    def produce(self, command, cwd, env):
        name = Path(command[2]).name
        key = f"perish/{name}/0.1.0/rc1"
        data = Path(command[-1])
        self.assertEqual(data.name, ".simplex")
        self.assertNotEqual(data, data.parent)
        self.assertTrue((data / "store").is_dir())
        self.assertEqual(env, {"HOME": str(data.parent), "SIMPLEX_HOME": str(data)})
        api = sha256(b"simplex.semantic/v1\n" + b"\xab" * 32)
        abi = sha256(b"simplex.layout/v1\n")
        seal = (f'schema = "simplex.seal/v1"\nscope = "perish"\nname = "{name}"\nversion = "0.1.0"\nchannel = "rc1"\n'
                f'source = "{sha256(self.payload)}"\napi = "{api}"\nabi = "{abi}"\n').encode()
        if name == "large":
            seal, body = self.change(seal, self.payload, command)
        else:
            body = self.payload
        out = data / "store" / key
        out.mkdir(parents=True)
        for suffix, content in (("source.tar", body), ("seal.toml", seal)):
            (out / suffix).write_bytes(content)
            self.emitted[f"{key}/{suffix}"] = content

    def transfer(self, change):
        self.change = change
        self.emitted = {}
        tools = publish.Tools(self.produce, self.confirm, lambda *_: (Path("/bin/simplex"), {}), self.writer)
        return publish.publish(self.root, "v0.1.0-rc.1", tools, self.reader)

    def test_late_parcel_refusal_precedes_confirmation_and_writer(self):
        cases = (
            (lambda seal, body, _: (seal + b"unknown = 1\n", body), "local preflight.*large.*top-level keys"),
            (lambda seal, body, _: (seal + self.contract.replace(b"ab", b"cd"), body), "local preflight.*large.*surface digest mismatch"),
            (lambda seal, body, _: (seal + self.contract, body + b"!"), "local preflight.*large.*source.tar digest"),
            (mock.Mock(side_effect=subprocess.CalledProcessError(6, ["simplex"])), "local generation.*large.*status 6"),
        )
        for change, expected in cases:
            with self.subTest(expected=expected), mock.patch("sys.stderr") as log, self.assertRaisesRegex(Refusal, expected):
                self.transfer(change)
            self.assertIn("perish/small/0.1.0/rc1/seal.toml", self.emitted)
            self.assertNotIn("Wharf public Simplex publication", str(log.write.call_args_list))
            self.confirm.assert_not_called()
            self.writer.assert_not_called()
            self.reader.assert_not_called()

    def test_legacy_and_contract_bytes_are_used_for_publication_and_readback(self):
        objects = {}
        bucket = mock.Mock(name="bucket", endpoint="https://example.r2.cloudflarestorage.com")
        bucket.name = "perish-simplex"
        bucket.create.side_effect = lambda key, body, headers: objects.update({key: body})
        self.writer.return_value = bucket
        self.reader.side_effect = lambda url: objects[url.removeprefix("https://simplex.perish.uk/")]
        with mock.patch("sys.stderr") as log:
            self.transfer(lambda seal, body, _: (seal + self.contract, body))
        self.assertEqual(objects, self.emitted)
        self.assertEqual(list(objects), list(self.emitted))
        self.assertEqual(self.reader.call_count, len(objects))
        self.assertIn("Wharf public Simplex publication", str(log.write.call_args_list))
        self.assertTrue(all(item["published"] for item in publish.proven(self.root, "v0.1.0-rc.1", self.reader)))


def pe_repro(kinds=(2, 16)):
    entries = b"".join(struct.pack("<IIHHIIII", 0, 0, 0, 0, kind, 0, 0, 0) for kind in kinds)
    held = bytearray(image(entries, sections=(".rdata",)))
    struct.pack_into("<II", held, 88 + 112 + 6 * 8, 0x1000, len(entries))
    return bytes(held)


def sha256(body):
    return hashlib.sha256(body).hexdigest()


def make_tar(name, body):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as archive:
        entry = tarfile.TarInfo(name)
        entry.size = len(body)
        archive.addfile(entry, io.BytesIO(body))
    return buf.getvalue()


def make_zip(name, body):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr(name, body)
    return buf.getvalue()


class SimplexSeedTests(unittest.TestCase):
    def test_pinned_tar_zip_and_raw(self):
        driver_bytes = b"#!/bin/sh\necho simplex\n"
        tar_bytes = make_tar("bin/simplex", driver_bytes)
        zip_bytes = make_zip("simplex.exe", driver_bytes)
        urls = {
            "https://releases.simplex.perish.uk/s.tar.gz": tar_bytes,
            "https://releases.simplex.perish.uk/s.zip": zip_bytes,
            "https://releases.simplex.perish.uk/simplex-raw": driver_bytes,
        }
        with tempfile.TemporaryDirectory() as scratch:
            dest = Path(scratch)
            path, facts = seed.acquire({"mode": "pinned", "url": "https://releases.simplex.perish.uk/s.tar.gz", "digest": sha256(tar_bytes)}, LINUX, dest / "a", reader=urls.__getitem__)
            self.assertEqual(path.read_bytes(), driver_bytes)
            self.assertEqual(facts["driver_sha256"], sha256(driver_bytes))
            path_w, facts_w = seed.acquire({"mode": "pinned", "url": "https://releases.simplex.perish.uk/s.zip", "digest": sha256(zip_bytes)}, WINDOWS, dest / "b", reader=urls.__getitem__)
            self.assertEqual(path_w.name, "simplex.exe")
            self.assertEqual(facts_w["archive_sha256"], sha256(zip_bytes))
            path_r, _ = seed.acquire({"mode": "pinned", "url": "https://releases.simplex.perish.uk/simplex-raw", "digest": sha256(driver_bytes)}, LINUX, dest / "c", reader=urls.__getitem__)
            self.assertEqual(path_r.read_bytes(), driver_bytes)

    def test_refuses_mismatch_non_https_and_redirect(self):
        tar_bytes = make_tar("simplex", b"bin")
        with tempfile.TemporaryDirectory() as scratch:
            with self.assertRaisesRegex(Refusal, "digest mismatch"):
                seed.acquire({"mode": "pinned", "url": "https://releases.simplex.perish.uk/s.tar.gz", "digest": "0" * 64}, LINUX, Path(scratch), reader=lambda _: tar_bytes)
        with self.assertRaisesRegex(Refusal, "valid https URL"):
            seed.fetch("http://releases.simplex.perish.uk/s.tar.gz")
        with self.assertRaisesRegex(Refusal, "HTTP redirect"):
            seed.BlockedRedirect().redirect_request(None, None, 302, "Found", {}, "https://other.example")

    def test_channel_chain_verification(self):
        driver_bytes = b"simplex-driver-bytes"
        tar_bytes = make_tar("simplex", driver_bytes)
        seal_doc = json.dumps({"artifacts": {"linux-x64": {"path": "v1/objects/simplex-linux-x64.tar.gz", "sha256": sha256(tar_bytes)}}}).encode()
        chan_doc = json.dumps({"seal": {"path": "v1/releases/stable/v0.1.0/seal.json", "sha256": sha256(seal_doc)}}).encode()
        remote = {
            "https://releases.simplex.perish.uk/v1/channels/stable.json": chan_doc,
            "https://releases.simplex.perish.uk/v1/releases/stable/v0.1.0/seal.json": seal_doc,
            "https://releases.simplex.perish.uk/v1/objects/simplex-linux-x64.tar.gz": tar_bytes,
        }
        with tempfile.TemporaryDirectory() as scratch:
            path, facts = seed.acquire({"mode": "channel", "authority": "https://releases.simplex.perish.uk", "channel": "stable"}, LINUX, Path(scratch), reader=remote.__getitem__)
            self.assertEqual(path.read_bytes(), driver_bytes)
            self.assertEqual(facts["mode"], "channel")
            self.assertEqual(facts["archive_sha256"], sha256(tar_bytes))


class SimplexBuildTests(unittest.TestCase):
    def _fake_acquire(self, spec_held, target, destination):
        destination.mkdir(parents=True, exist_ok=True)
        driver = destination / "simplex"
        driver.write_bytes(b"driver")
        return driver, {"mode": "pinned", "url": "https://releases.simplex.perish.uk/s.tar.gz", "archive_sha256": "1" * 64, "driver_sha256": sha256(b"driver")}

    def test_bootstrap_fixed_point_and_source_immutability(self):
        calls = []

        def fake_stream(argv, cwd, env):
            calls.append((argv, cwd, env))
            out = Path(argv[argv.index("-o") + 1])
            (Path(cwd) / "mutated.txt").write_text("dirty")
            payload = b"sxc-bin" if argv[2] == "lemmas/cli/process.sx" else f"built:{argv[2]}:{env['SIMPLEX_BUILD_TARGET']}:{env['SIMPLEX_BUILD_CHANNEL']}:{env['SIMPLEX_BUILD_COMMIT']}".encode()
            out.write_bytes(payload)

        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            src = root / "src"
            src.mkdir()
            (src / "simplex.toml").write_text("[package]\nname = \"simplex\"\n")
            out = root / "out"
            request = build.Build(src, "simplex", ("simplex",), LINUX, out)
            receipt = build.build(request, {"bootstrap": True, "seed": {"mode": "pinned"}}, build.Tools(stream=fake_stream, acquire=self._fake_acquire))
            self.assertFalse((src / "mutated.txt").exists())
            self.assertEqual(len(calls), 3)
            self.assertEqual(receipt["action"], "ship.simplex")
            self.assertTrue(receipt["bootstrap"])
            self.assertIn(f"simplex-{LINUX}", receipt["files"])
            self.assertEqual(json.loads((out / "receipt.json").read_text()), receipt)

    def test_bootstrap_mismatch_refuses(self):
        counter = {"n": 0}

        def diverging(argv, cwd, env):
            counter["n"] += 1
            out = Path(argv[argv.index("-o") + 1])
            out.write_bytes(f"stage-{counter['n']}".encode())

        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            src = root / "src"
            src.mkdir()
            request = build.Build(src, "simplex", ("simplex",), LINUX, root / "out")
            with self.assertRaisesRegex(Refusal, "fixed-point mismatch"):
                build.build(request, {"bootstrap": True, "seed": {"mode": "pinned"}}, build.Tools(stream=diverging, acquire=self._fake_acquire))

    def test_non_bootstrap_single_stage(self):
        calls = []

        def single(argv, cwd, env):
            calls.append(argv)
            Path(argv[argv.index("-o") + 1]).write_bytes(b"app-bin")

        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            src = root / "src"
            src.mkdir()
            request = build.Build(src, "demo", ("demo",), LINUX, root / "out")
            receipt = build.build(request, {"bootstrap": False, "seed": {"mode": "pinned"}}, build.Tools(stream=single, acquire=self._fake_acquire))
            self.assertEqual(len(calls), 1)
            self.assertFalse(receipt["bootstrap"])
            self.assertEqual((root / "out" / f"demo-{LINUX}").read_bytes(), b"app-bin")

    def test_windows_keeps_body_after_reproducible_check(self):
        payload = pe_repro()

        def windows_stream(argv, cwd, env):
            Path(argv[argv.index("-o") + 1]).write_bytes(payload)

        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            src = root / "src"
            src.mkdir()
            out = root / "out"
            request = build.Build(src, "demo", ("demo",), WINDOWS, out)
            receipt = build.build(request, {"bootstrap": False, "seed": {"mode": "pinned"}}, build.Tools(stream=windows_stream, acquire=self._fake_acquire))
            artifact = out / f"demo-{WINDOWS}.exe"
            self.assertEqual(artifact.read_bytes(), payload)
            self.assertEqual(receipt["files"][artifact.name]["sha256"], sha256(payload))
            self.assertEqual(receipt["files"][artifact.name]["size"], len(payload))

    def test_windows_refuses_missing_reproducible_marker(self):
        bad = image(bytes(64), sections=(".rdata",))

        def windows_stream(argv, cwd, env):
            Path(argv[argv.index("-o") + 1]).write_bytes(bad)

        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            src = root / "src"
            src.mkdir()
            out = root / "out"
            request = build.Build(src, "demo", ("demo",), WINDOWS, out)
            with self.assertRaisesRegex(Refusal, "debug"):
                build.build(request, {"bootstrap": False, "seed": {"mode": "pinned"}}, build.Tools(stream=windows_stream, acquire=self._fake_acquire))
            self.assertFalse((out / f"demo-{WINDOWS}.exe").exists())
            self.assertFalse((out / "receipt.json").exists())
