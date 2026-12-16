import hashlib
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lib.identity.guard import snapshot
from lib.package.simplex import build as simplex_build, operation as simplex_operation, publish as simplex_publish
from lib.process import git
from lib.process.promotion import prepared
from scripts import media, plan, ship
from tests.lib.package.test_simplex_basis import BASE_TOML, DIGEST_A, DIGEST_B, git_run, init_repo
from tests.lib.package.test_simplex_proof import MemoryBucket, elf_with_relid


def git_rev(root, ref):
    return git(root, "rev-parse", ref).strip()


class SimplexPlanShipTests(unittest.TestCase):
    def test_plan_schedules_simplex_tri_os_and_binaryproof(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            init_repo(root, BASE_TOML)
            commit = git_rev(root, "HEAD")
            tree = git_rev(root, "HEAD^{tree}")
            bucket = MemoryBucket()
            answers = {}
            steps = json.dumps({name: {"outputs": {"decision": "skip", "presence": "none"}} for name in plan.MEDIA})
            held = {
                "repository": "PerishLab/simplex",
                "marker": "v0.1.0",
                "commit": commit,
                "tree": tree,
                "wharf": "c" * 40,
                "run": "42",
                "attempt": "1",
                "source": str(root),
                "steps": steps,
                "preparing": False,
                "preparation": "",
            }
            snapshot = {
                "schema": "wharf.release.snapshot/v1",
                "source": {"repository": held["repository"], "marker": held["marker"], "commit": commit, "tree": tree},
                "head": commit,
                "tree": tree,
                "packages": [],
                "controls": {},
                "domain": {"rust.version": "1.99.0"},
                "guard": {},
            }

            class FakePrepared:
                def __enter__(self):
                    return root, snapshot, lambda: None

                def __exit__(self, *args):
                    return False

            with mock.patch.object(plan.r2, "configured", return_value=bucket), \
                mock.patch.object(plan.toolchain, "versions", return_value={"rust.version": "1.99.0"}), \
                mock.patch.object(plan.snapshot, "prepared", return_value=FakePrepared()), \
                mock.patch.object(plan.snapshot, "destination", return_value=None), \
                mock.patch.object(plan.trial, "capture", return_value=None), \
                mock.patch.object(plan.material, "capture", return_value={}), \
                mock.patch.object(plan.parameters, "answer", side_effect=lambda values: answers.update(values) or values):
                result = plan.record(held)

            entries = result["entry"]
            self.assertEqual(entries["validate"], "skip")
            self.assertEqual(result["reuse"], dict(guard="verified", run=9, skip=len(plan.MEDIA) + 1, reused=0))
            for suffix in ("linux", "macos", "windows"):
                self.assertIn(f"simplex-{suffix}", entries)
                self.assertIn(f"bind-{suffix}", entries)
                self.assertIn(f"smoke-{suffix}", entries)
                self.assertNotIn(f"binary-{suffix}", entries)
                self.assertNotIn(f"dependencies-{suffix}", entries)
                self.assertNotIn(f"suite-{suffix}", entries)
                self.assertNotIn(f"cargo-check-{suffix}", entries)
            self.assertIn("validate", entries)
            self.assertEqual(answers["binaryproof"], "true")
            layer1 = json.loads(answers["layer-1"])
            self.assertEqual({item["action"] for item in layer1}, {"simplex"})
            self.assertEqual({item["name"] for item in layer1}, {"[build] simplex linux", "[build] simplex macos", "[build] simplex windows"})

            doc = json.loads(bucket.get("plan/PerishLab/simplex/v0.1.0/42-1.json"))
            self.assertEqual(simplex_operation.built_key(doc["entries"], "linux"), doc["entries"]["simplex-linux"]["key"])

            def fake_build(request, spec):
                request.output.mkdir(parents=True)
                (request.output / request.artifact("simplex")).write_bytes(elf_with_relid("SIMPLEX"))
                (request.output / "receipt.json").write_text("{}\n")

            ship_held = {
                "source": str(root),
                "target": "x86_64-unknown-linux-gnu",
                "repository": held["repository"],
                "marker": held["marker"],
                "wharf": held["wharf"],
                "run": held["run"],
                "attempt": held["attempt"],
                "planned": held["attempt"],
            }
            published = {}
            with mock.patch.object(simplex_operation.r2, "configured", return_value=bucket), \
                mock.patch.object(simplex_build, "build", side_effect=fake_build), \
                mock.patch.object(simplex_operation.execution, "publish", side_effect=lambda h, b, k, p: published.update(key=k) or {"key": k}):
                handler, _ = ship.ACTIONS["simplex"]
                out = handler(ship_held)
            self.assertEqual(out["key"], doc["entries"]["simplex-linux"]["key"])
            self.assertEqual(published["key"], doc["entries"]["simplex-linux"]["key"])
            self.assertIn("[publish] simplex", prepared.FORBIDDEN)

    def test_pure_lemma_plan_and_media_publish(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            (root / "plumb.toml").write_text('[identity]\nns = "wenzi"\n[release]\nauthority = "https://releases.wenzi.perish.uk"\n[release.simplex]\nregistry = "perish"\nlemmas = ["wenzi"]\n')
            (root / "simplex.toml").write_text('schema = "simplex.workspace/v1"\nlemmas = ["wenzi"]\n')
            (root / "lemmas" / "wenzi").mkdir(parents=True)
            (root / "lemmas" / "wenzi" / "simplex.toml").write_text('schema = "simplex.lemma/v1"\n[lemma]\nscope = "perish"\nname = "wenzi"\nversion = "0.0.0"\nchannel = "stable"\n')
            (root / "lemmas" / "wenzi" / "glyph.sx").write_text("pub fn width() -> i64 { 1 }\n")
            git_run(root, "init")
            git_run(root, "config", "user.email", "test@perish.uk")
            git_run(root, "config", "user.name", "Test")
            git_run(root, "add", "-A")
            git_run(root, "commit", "-m", "pure lemma")
            commit = git_rev(root, "HEAD")
            tree = git_rev(root, "HEAD^{tree}")
            plan_answers = {}
            with mock.patch.object(simplex_publish.lemma, "fetch_url", return_value=None), \
                mock.patch.object(media.parameters, "answer", side_effect=lambda v: plan_answers.update(v) or v):
                media.simplex_plan({"source": str(root), "repository": "PerishLab/wenzi", "marker": "v0.1.0-alpha.1", "commit": commit, "tree": tree})
            self.assertEqual(plan_answers["decision"], "run")
            self.assertEqual(plan_answers["presence"], "present")
            self.assertEqual(plan_answers["existing"], "false")

            bucket = MemoryBucket()
            answers = {}
            steps_map = {name: {"outputs": {"decision": "skip", "presence": "none"}} for name in plan.MEDIA}
            steps_map["simplex"] = {"outputs": {"decision": "run", "presence": "present"}}
            held = {
                "repository": "PerishLab/wenzi",
                "marker": "v0.1.0-alpha.1",
                "commit": commit,
                "tree": tree,
                "wharf": "c" * 40,
                "run": "43",
                "attempt": "1",
                "source": str(root),
                "steps": json.dumps(steps_map),
                "preparing": False,
                "preparation": "",
            }
            snapshot = {
                "schema": "wharf.release.snapshot/v1",
                "source": {"repository": held["repository"], "marker": held["marker"], "commit": commit, "tree": tree},
                "head": commit,
                "tree": tree,
                "packages": [],
                "controls": {},
                "domain": {"rust.version": "1.99.0"},
                "guard": {},
            }

            class FakePrepared:
                def __enter__(self):
                    return root, snapshot, lambda: None

                def __exit__(self, *args):
                    return False

            with mock.patch.object(plan.r2, "configured", return_value=bucket), \
                mock.patch.object(plan.toolchain, "versions", return_value={"rust.version": "1.99.0"}), \
                mock.patch.object(plan.snapshot, "prepared", return_value=FakePrepared()), \
                mock.patch.object(plan.snapshot, "destination", return_value=None), \
                mock.patch.object(plan.trial, "capture", return_value=None), \
                mock.patch.object(plan.material, "capture", return_value={}), \
                mock.patch.object(plan.parameters, "answer", side_effect=lambda v: answers.update(v) or v):
                result = plan.record(held)
            self.assertEqual(result["entry"], {**{name: "skip" for name in plan.MEDIA if name != "simplex"}, "simplex": "run"})
            self.assertEqual(result["reuse"], dict(guard="verified", run=1, skip=len(plan.MEDIA) - 1, reused=0))
            self.assertTrue(all(type(value) is int and value >= 0 for value in result["timings"].values()))
            self.assertEqual(answers["binaryproof"], "false")
            self.assertEqual(answers["cfworker"], "skip")
            self.assertEqual(json.loads(answers["presence"])["simplex"], "present")

            tar_bytes = b"wenzi-tar"
            tar_sha = hashlib.sha256(tar_bytes).hexdigest()
            seal_bytes = f'schema = "simplex.seal/v1"\nscope = "perish"\nname = "wenzi"\nversion = "0.1.0"\nchannel = "alpha1"\nsource = "{tar_sha}"\napi = "{DIGEST_A}"\nabi = "{DIGEST_B}"\n'.encode()
            objects = {}

            class SimplexBucket:
                name = "perish-simplex"
                endpoint = "https://example.r2.cloudflarestorage.com"

                def create(self, key, body, headers=None):
                    objects[key] = bytes(body)

                def get(self, key):
                    return objects.get(key)

            def fake_stream(command, cwd, env):
                out = Path(command[-1]) / "store/perish/wenzi/0.1.0/alpha1"
                out.mkdir(parents=True, exist_ok=True)
                (out / "source.tar").write_bytes(tar_bytes)
                (out / "seal.toml").write_bytes(seal_bytes)

            with mock.patch.object(media.execution, "ready", return_value=None), \
                mock.patch.object(media, "stream", side_effect=fake_stream), \
                mock.patch.object(simplex_publish.seed, "acquire", return_value=(Path("/bin/simplex"), {"mode": "channel"})), \
                mock.patch.object(simplex_publish.r2, "writer", return_value=SimplexBucket()), \
                mock.patch.object(simplex_publish.lemma, "fetch_url", side_effect=lambda u: objects.get(u.removeprefix("https://simplex.perish.uk/"))):
                pub_out = media.simplex_publish({"source": str(root), "repository": "PerishLab/wenzi", "marker": "v0.1.0-alpha.1", "commit": commit, "tree": tree, "wharf": "c" * 40, "run": "43", "attempt": "1", "planned": "1"})
            self.assertEqual(pub_out["lemmas"][0]["coordinate"], "perish/wenzi/0.1.0/alpha1")
            self.assertEqual(objects["perish/wenzi/0.1.0/alpha1/seal.toml"], seal_bytes)

    def test_snapshot_prepared_keeps_resolved_simplex_on_path_for_guard(self):
        with tempfile.TemporaryDirectory() as scratch:
            base = Path(scratch)
            repo = base / "repo"
            repo.mkdir()
            (repo / "plumb.toml").write_text('[identity]\nns = "wenzi"\n[release.simplex]\nlemmas = ["wenzi"]\n')
            (repo / "simplex.toml").write_text('schema = "simplex.workspace/v1"\nlemmas = ["wenzi"]\n')
            (repo / "lemmas" / "wenzi").mkdir(parents=True)
            (repo / "lemmas" / "wenzi" / "simplex.toml").write_text('schema = "simplex.lemma/v1"\n[lemma]\nscope = "perish"\nname = "wenzi"\nversion = "0.0.0"\nchannel = "stable"\n')
            (repo / "lemmas" / "wenzi" / "glyph.sx").write_text("pub fn width() -> i64 { 1 }\n")
            git_run(repo, "init")
            git_run(repo, "config", "user.email", "test@perish.uk")
            git_run(repo, "config", "user.name", "Test")
            git_run(repo, "add", "-A")
            git_run(repo, "commit", "-m", "wenzi")
            commit = git_rev(repo, "HEAD")
            tree = git_rev(repo, "HEAD^{tree}")

            bin_dir = base / "local-bin"
            bin_dir.mkdir()
            share = base / "share"
            for tool in ("plumb", "ectropy", "simplex"):
                target_dir = share / tool / "v1"
                target_dir.mkdir(parents=True)
                exe = target_dir / tool
                exe.write_text(f"binary-{tool}\n")
                exe.chmod(0o755)
                (bin_dir / tool).symlink_to(exe)
            untrusted = bin_dir / "runseal"
            untrusted.write_text("untrusted\n")
            untrusted.chmod(0o755)
            real_git = Path(shutil.which("git")).resolve()
            ambient_path = os.pathsep.join([str(bin_dir), str(real_git.parent), "/usr/bin", "/bin"])
            observed_guard_paths = []

            def fake_inspect(argv, cwd, env):
                prog = Path(argv[0]).name
                if prog == "git":
                    return snapshot.evidence.inspect(argv, cwd, env)
                if argv[1:] == ["--version"]:
                    return f"{prog} v1.0.0\n"
                if prog == "plumb" and argv[1:3] == ["configuration", "install"]:
                    return ""
                if prog == "plumb" and argv[1] == "lift":
                    return json.dumps({"context": "lift", "tree": tree, "packages": []})
                if prog == "plumb" and argv[1] == "guard":
                    observed_guard_paths.append(env["PATH"])
                    return json.dumps({"ok": True})
                raise AssertionError(f"unexpected tool call: {argv}")

            identity = {"repository": "PerishLab/wenzi", "marker": "v0.1.0-beta.1", "commit": commit, "tree": tree}
            request = snapshot.Request(repo, identity, {"rust.version": "1.96.1", "node.version": "24.0.0", "pnpm.version": "10.0.0"})
            with mock.patch.dict(os.environ, {"PATH": ambient_path}, clear=False), \
                mock.patch.object(snapshot, "controls", return_value={"plumb": "plumb v1.0.0", "ectropy": "ectropy v1.0.0"}), \
                mock.patch.object(snapshot, "verified", side_effect=lambda held, head, res: fake_inspect([held["tools"]["plumb"]["path"], "guard", "--json", str(held["root"])], held["root"], held["env"]) and {"digest": "a" * 64}):
                with snapshot.prepared(request, inspect=fake_inspect) as (checkout_root, record, confirm):
                    self.assertTrue((checkout_root / "simplex.toml").is_file())
                    confirm()
            self.assertEqual(len(observed_guard_paths), 1)
            guard_path = observed_guard_paths[0]
            self.assertEqual(Path(shutil.which("simplex", path=guard_path)).resolve(), (share / "simplex" / "v1" / "simplex").resolve())
            self.assertIsNone(shutil.which("runseal", path=guard_path))
