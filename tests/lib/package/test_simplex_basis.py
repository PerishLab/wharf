import hashlib
import tempfile
import unittest
from pathlib import Path

from lib.package.simplex import basis, lemma, publish, spec
from lib.process import git
from lib.refusal import Conflict, Refusal

TARGETS = [
    "x86_64-unknown-linux-gnu",
    "aarch64-apple-darwin",
    "x86_64-pc-windows-msvc",
]
DIGEST_A = "a" * 64
DIGEST_B = "b" * 64
DIGEST_C = "c" * 64


def git_run(root, *args):
    git(root, *args)


def init_repo(root, plumb_toml, extra=None):
    (root / "plumb.toml").write_text(plumb_toml)
    (root / "simplex.toml").write_text("[package]\nname = \"simplex\"\n")
    (root / "apps" / "simplex").mkdir(parents=True, exist_ok=True)
    (root / "apps" / "simplex" / "main.sx").write_text("fn main() {}\n")
    (root / "lemmas" / "cli").mkdir(parents=True, exist_ok=True)
    (root / "lemmas" / "cli" / "process.sx").write_text("fn compile() {}\n")
    for rel, body in (extra or {}).items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
    git_run(root, "init")
    git_run(root, "config", "user.email", "test@perish.uk")
    git_run(root, "config", "user.name", "Test")
    git_run(root, "add", "-A")
    git_run(root, "commit", "-m", "initial")


BASE_TOML = """
[identity]
ns = "simplex"

[release]
authority = "https://releases.simplex.perish.uk"
binaries = ["simplex"]
targets = [
  "x86_64-unknown-linux-gnu",
  "aarch64-apple-darwin",
  "x86_64-pc-windows-msvc",
]

[release.simplex]
bootstrap = true
"""

PINNED_TOML = BASE_TOML + f"""
[release.simplex.seed.x86_64-unknown-linux-gnu]
url = "https://releases.simplex.perish.uk/v1/seed-linux.tar.gz"
digest = "{DIGEST_A}"

[release.simplex.seed.aarch64-apple-darwin]
url = "https://releases.simplex.perish.uk/v1/seed-macos.tar.gz"
digest = "{DIGEST_B}"

[release.simplex.seed.x86_64-pc-windows-msvc]
url = "https://releases.simplex.perish.uk/v1/seed-windows.zip"
digest = "{DIGEST_C}"
"""


class SimplexBasisTests(unittest.TestCase):
    def test_valid_channel_and_pinned_basis(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            init_repo(root, BASE_TOML)
            parsed = spec.declared(root)
            self.assertEqual(parsed, {"bootstrap": True, "seed": {}})
            resolved = basis.resolve(root, ["simplex"], TARGETS[0], "ubuntu-24.04")
            self.assertEqual(resolved["entry"], {"kind": "simplex-binary", "binaries": ["simplex"], "target": TARGETS[0], "runner": "ubuntu-24.04", "bootstrap": True})
            self.assertEqual(resolved["seed"], {"mode": "channel", "authority": spec.AUTHORITY, "channel": "stable"})
            self.assertEqual(set(resolved["manifest"]), {"plumb.toml", "simplex.toml"})
            self.assertIn("apps/simplex/main.sx", resolved["sources"])
            self.assertIn("lemmas/cli/process.sx", resolved["sources"])

        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            init_repo(root, PINNED_TOML)
            resolved = basis.resolve(root, ["simplex"], TARGETS[2], "windows-2025")
            self.assertEqual(resolved["seed"], {"mode": "pinned", "url": "https://releases.simplex.perish.uk/v1/seed-windows.zip", "digest": DIGEST_C})

    def test_valid_non_bootstrap_without_compiler_process(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            toml = BASE_TOML.replace("bootstrap = true", "bootstrap = false")
            init_repo(root, toml)
            (root / "lemmas" / "cli" / "process.sx").unlink()
            git_run(root, "add", "-A")
            git_run(root, "commit", "-m", "drop process")
            parsed = spec.declared(root)
            self.assertEqual(parsed, {"bootstrap": False, "seed": {}})

    def test_refuses_mixed_cargo(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            init_repo(root, BASE_TOML, {"Cargo.toml": "[workspace]\nmembers = []\n"})
            with self.assertRaisesRegex(Refusal, "Cargo.toml"):
                spec.declared(root)

        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            init_repo(root, BASE_TOML + '\n[release.cargo]\ncrates = ["foo"]\n')
            with self.assertRaisesRegex(Refusal, "release.cargo"):
                spec.declared(root)

    def test_refuses_missing_manifest_or_entry(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            init_repo(root, BASE_TOML)
            (root / "simplex.toml").unlink()
            with self.assertRaisesRegex(Refusal, "simplex.toml"):
                spec.declared(root)

        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            init_repo(root, BASE_TOML)
            (root / "apps" / "simplex" / "main.sx").unlink()
            with self.assertRaisesRegex(Refusal, "apps/simplex/main.sx"):
                spec.declared(root)

    def test_refuses_unsupported_target_and_bad_seed(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            bad = BASE_TOML.replace("aarch64-apple-darwin", "aarch64-unknown-linux-musl")
            init_repo(root, bad)
            with self.assertRaisesRegex(Refusal, "supports only"):
                spec.declared(root)

        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            partial = BASE_TOML + f'\n[release.simplex.seed.x86_64-unknown-linux-gnu]\nurl = "https://example.com/a.tar.gz"\ndigest = "{DIGEST_A}"\n'
            init_repo(root, partial)
            with self.assertRaisesRegex(Refusal, "match declared"):
                spec.declared(root)

        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            http_seed = PINNED_TOML.replace("https://releases.simplex.perish.uk/v1/seed-linux.tar.gz", "http://releases.simplex.perish.uk/v1/seed-linux.tar.gz")
            init_repo(root, http_seed)
            with self.assertRaisesRegex(Refusal, "https URL"):
                spec.declared(root)

        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            bad_digest = PINNED_TOML.replace(DIGEST_A, "not-hex")
            init_repo(root, bad_digest)
            with self.assertRaisesRegex(Refusal, "64 lowercase hex"):
                spec.declared(root)

    def test_refuses_dirty_or_untracked_sx(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            init_repo(root, BASE_TOML)
            (root / "apps" / "simplex" / "extra.sx").write_text("fn extra() {}\n")
            with self.assertRaisesRegex(Refusal, "dirty or untracked"):
                basis.resolve(root, ["simplex"], TARGETS[0], "ubuntu-24.04")

    def test_semantic_seal(self):
        surface = bytes.fromhex(DIGEST_A + DIGEST_B)
        api = hashlib.sha256(b"simplex.semantic/v1\n" + surface).hexdigest()
        abi = hashlib.sha256(b"simplex.layout/v1\n").hexdigest()
        old = f'''schema = "simplex.seal/v1"
scope = "perish"
name = "base"
version = "0.1.0"
channel = "stable"
source = "{DIGEST_C}"
api = "{api}"
abi = "{abi}"
'''
        contract = f'[contract]\nsurface = "{surface.hex()}"\nlayout = ""\n'
        self.assertEqual(lemma.parse_seal(old), lemma.parse_seal(old + contract))
        for invalid in (contract.replace(DIGEST_A, DIGEST_C), contract.replace('""', f'"{DIGEST_B}"'),
                        contract.replace(DIGEST_A, "01"), contract.replace(DIGEST_A, "x" * 64),
                        contract + "extra = 1", "[contract]", "contract = 1", "extra = 1"):
            with self.subTest(invalid=invalid), self.assertRaises(Refusal):
                lemma.parse_seal(old + invalid)

    def test_pure_lemma_and_hybrid_declarations(self):
        pure_toml = '[identity]\nns = "wenzi"\n[release]\nauthority = "https://releases.wenzi.perish.uk"\n[release.simplex]\nregistry = "perish"\nlemmas = ["wenzi"]\n'
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            (root / "plumb.toml").write_text(pure_toml)
            (root / "simplex.toml").write_text('schema = "simplex.workspace/v1"\nlemmas = ["wenzi"]\n')
            (root / "lemmas" / "wenzi").mkdir(parents=True)
            (root / "lemmas" / "wenzi" / "simplex.toml").write_text('schema = "simplex.lemma/v1"\n[lemma]\nscope = "perish"\nname = "wenzi"\nversion = "0.0.0"\nchannel = "stable"\n')
            (root / "lemmas" / "wenzi" / "glyph.sx").write_text("pub fn width() -> i64 { 1 }\n")
            git_run(root, "init")
            git_run(root, "config", "user.email", "test@perish.uk")
            git_run(root, "config", "user.name", "Test")
            git_run(root, "add", "-A")
            git_run(root, "commit", "-m", "pure lemma")
            self.assertEqual(spec.declared(root), {"bootstrap": False, "seed": {}, "registry": "perish", "lemmas": ["wenzi"]})
            with self.assertRaisesRegex(Refusal, "require \\[release\\]\\.binaries"):
                (root / "plumb.toml").write_text(pure_toml + "bootstrap = true\n")
                spec.declared(root)
            (root / "plumb.toml").write_text(pure_toml.replace('"perish"', '"unknown"'))
            with self.assertRaisesRegex(Refusal, "not configured"):
                spec.declared(root)
            (root / "plumb.toml").write_text(pure_toml.replace('["wenzi"]', '["wenzi", "wenzi"]'))
            with self.assertRaisesRegex(Refusal, "not repeat"):
                spec.declared(root)

    def test_lemma_ordering_binding_and_hydration(self):
        self.assertEqual(lemma.marker_coordinate("v0.1.0"), ("0.1.0", "stable"))
        self.assertEqual(lemma.marker_coordinate("v0.1.0-alpha.1"), ("0.1.0", "alpha1"))
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            (root / "simplex.toml").write_text('schema = "simplex.workspace/v1"\nlemmas = ["upper", "lower"]\n')
            for seat, deps in (("lower", ""), ("upper", '[dependencies]\nlower = { workspace = "*" }\next = { scope = "perish", name = "ext", version = "0.2.0", channel = "stable" }\n')):
                (root / "lemmas" / seat).mkdir(parents=True)
                (root / "lemmas" / seat / "simplex.toml").write_text(f'schema = "simplex.lemma/v1"\n[lemma]\nscope = "perish"\nname = "{seat}"\nversion = "0.0.0"\nchannel = "stable"\n{deps}')
            order = lemma.ordered(root, ["upper", "lower"])
            self.assertEqual([item["seat"] for item in order], ["lower", "upper"])
            with self.assertRaisesRegex(Refusal, "unpublished workspace Lemma"):
                lemma.ordered(root, ["upper"])
            self.assertEqual(lemma.bind(root, "v0.1.0-alpha.1", ["upper", "lower"]), ("0.1.0", "alpha1"))
            self.assertIn("members = [", (root / "simplex.toml").read_text())
            tar_bytes = b"tarball-bytes"
            tar_sha = hashlib.sha256(tar_bytes).hexdigest()
            seal_text = f'schema = "simplex.seal/v1"\nscope = "perish"\nname = "ext"\nversion = "0.2.0"\nchannel = "stable"\nsource = "{tar_sha}"\napi = "{DIGEST_A}"\nabi = "{DIGEST_B}"\n'
            urls = {
                "https://simplex.perish.uk/perish/ext/0.2.0/stable/seal.toml": seal_text.encode(),
                "https://simplex.perish.uk/perish/ext/0.2.0/stable/source.tar": tar_bytes,
            }
            home = root / "home"
            hydrated = lemma.hydrate(root, home, urls.get)
            self.assertIn("perish/ext/0.2.0/stable", hydrated)
            self.assertEqual((home / "store/perish/ext/0.2.0/stable/source.tar").read_bytes(), tar_bytes)
            bad_urls = dict(urls, **{"https://simplex.perish.uk/perish/ext/0.2.0/stable/source.tar": b"tampered"})
            with self.assertRaisesRegex(Refusal, "digest disagrees"):
                lemma.hydrate(root, root / "bad-home", bad_urls.get)

    def test_publish_create_only_order_conflict_and_readback(self):
        class Bucket:
            name = "perish-simplex"
            endpoint = "https://example.r2.cloudflarestorage.com"

            def __init__(self):
                self.objects = {}
                self.order = []

            def create(self, key, body, headers=None):
                self.order.append(key)
                if key in self.objects:
                    raise Conflict(key)
                self.objects[key] = bytes(body)

            def get(self, key):
                return self.objects.get(key)

        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            (root / "plumb.toml").write_text('[identity]\nns = "wenzi"\n[release]\nauthority = "https://releases.wenzi.perish.uk"\n[release.simplex]\nlemmas = ["wenzi"]\n')
            (root / "simplex.toml").write_text('schema = "simplex.workspace/v1"\nlemmas = ["wenzi"]\n')
            (root / "lemmas" / "wenzi").mkdir(parents=True)
            (root / "lemmas" / "wenzi" / "simplex.toml").write_text('schema = "simplex.lemma/v1"\n[lemma]\nscope = "perish"\nname = "wenzi"\nversion = "0.0.0"\nchannel = "stable"\n')
            (root / "lemmas" / "wenzi" / "glyph.sx").write_text("pub fn width() -> i64 { 1 }\n")
            git_run(root, "init")
            git_run(root, "config", "user.email", "test@perish.uk")
            git_run(root, "config", "user.name", "Test")
            git_run(root, "add", "-A")
            git_run(root, "commit", "-m", "wenzi")
            bucket = Bucket()
            tar_bytes = b"wenzi-source-tar"
            tar_sha = hashlib.sha256(tar_bytes).hexdigest()
            seal_bytes = f'schema = "simplex.seal/v1"\nscope = "perish"\nname = "wenzi"\nversion = "0.1.0"\nchannel = "alpha1"\nsource = "{tar_sha}"\napi = "{DIGEST_A}"\nabi = "{DIGEST_B}"\n'.encode()

            def fake_stream(command, cwd, env):
                out = Path(command[-1]) / "store/perish/wenzi/0.1.0/alpha1"
                out.mkdir(parents=True, exist_ok=True)
                (out / "source.tar").write_bytes(tar_bytes)
                (out / "seal.toml").write_bytes(seal_bytes)

            def reader(url):
                key = url.removeprefix("https://simplex.perish.uk/")
                return bucket.objects.get(key)

            tools = publish.Tools(stream=fake_stream, acquire=lambda s, t, d: (Path("/bin/simplex"), {"mode": "channel"}), writer=lambda name: bucket)
            self.assertEqual(publish.proven(root, "v0.1.0-alpha.1", reader)[0]["published"], False)
            first = publish.publish(root, "v0.1.0-alpha.1", tools, reader)
            self.assertEqual(bucket.order, ["perish/wenzi/0.1.0/alpha1/source.tar", "perish/wenzi/0.1.0/alpha1/seal.toml"])
            self.assertEqual(first["lemmas"][0]["state"], "published")
            second = publish.publish(root, "v0.1.0-alpha.1", tools, reader)
            self.assertEqual(second["lemmas"][0]["state"], "already-published")
            bucket.objects["perish/wenzi/0.1.0/alpha1/source.tar"] = b"diverged"
            with self.assertRaisesRegex(Refusal, "differs from canonical"):
                publish.publish(root, "v0.1.0-alpha.1", tools, reader)
