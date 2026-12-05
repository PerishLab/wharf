import tempfile
import unittest
from pathlib import Path

from lib.package.simplex import basis, spec
from lib.process import git
from lib.refusal import Refusal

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
    (root / "lemmas" / "compiler" / "cli").mkdir(parents=True, exist_ok=True)
    (root / "lemmas" / "compiler" / "cli" / "process.sx").write_text("fn compile() {}\n")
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
            self.assertIn("lemmas/compiler/cli/process.sx", resolved["sources"])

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
            (root / "lemmas" / "compiler" / "cli" / "process.sx").unlink()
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
