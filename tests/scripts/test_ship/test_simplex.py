import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lib.content import canonical
from lib.package.simplex import build as simplex_build, operation as simplex_operation
from lib.process import git
from scripts import plan, ship
from tests.lib.package.test_simplex_basis import BASE_TOML, init_repo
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
