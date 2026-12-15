from contextlib import contextmanager, ExitStack
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts import plan
from tests.lib.store.memory import Memory


class Preparation(unittest.TestCase):
    def test_real_preparation_plan_contains_only_declared_build_chain_and_validation(self):
        for repository in ("PerishLab/demo", "PerishLab/plumb", "PerishLab/concord"):
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                (root / "plumb.toml").write_text('[release]\nbinaries=["demo"]\ntargets=["x86_64-unknown-linux-gnu","aarch64-apple-darwin","x86_64-pc-windows-msvc"]\n')
                held = {"repository": repository, "marker": "v1.2.3", "commit": "a" * 40, "tree": "b" * 40, "wharf": "c" * 40, "run": "7", "attempt": "1", "source": directory, "steps": "{}", "preparing": True, "preparation": "{}"}
                identity = {name: held[name] for name in plan.IDENTITY}
                bucket = Memory()

                @contextmanager
                def prepared(request):
                    yield root, {"schema": "wharf.release.snapshot/v1", "source": identity, "head": "d" * 40, "tree": held["tree"], "packages": [], "controls": {}, "domain": {}, "guard": {}}, lambda: None

                def binary_basis(source, names, target, runner):
                    return {"entry": {"kind": "cargo-binary", "target": target, "binaries": names, "runner": runner}}

                with ExitStack() as stack:
                    for target, name, value in [(plan.snapshot, "prepared", prepared), (plan.toolchain, "versions", lambda: {}), (plan.r2, "configured", lambda: bucket), (plan.basis, "carried", lambda source: False), (plan.trial, "capture", lambda source, identity: None), (plan.node, "carried", lambda source: False), (plan.basis, "resolve", binary_basis), (plan.basis, "dependencies", binary_basis)]:
                        stack.enter_context(mock.patch.object(target, name, value))
                    captured = stack.enter_context(mock.patch.object(plan.material, "capture", return_value={"fixture": "actual dependency material"}))
                    admitted = stack.enter_context(mock.patch.object(plan.preflight, "planning"))
                    answered = stack.enter_context(mock.patch.object(plan.parameters, "answer"))
                    forbidden = [stack.enter_context(mock.patch.object(plan, name, side_effect=AssertionError("preparation reached " + name))) for name in ("media", "placements", "suites")]
                    stack.enter_context(mock.patch.object(plan.plan, "legacy", side_effect=AssertionError("preparation reached legacy publisher admission")))
                    result = plan.record(held)
                document = json.loads(bucket.get(result["plan"]))
                expected = {prefix + target["name"] for target in plan.BUILD["targets"] if target["target"] != "aarch64-unknown-linux-musl" for prefix in ("dependencies-", "binary-", "bind-", "smoke-")} | {"validate"}
                self.assertEqual(set(document["entries"]), expected)
                self.assertEqual(document["entries"]["validate"]["decision"], "run")
                self.assertEqual(admitted.call_count, 2)
                self.assertFalse(bucket.exists(plan.plan.publication(held)))
                self.assertEqual(document["context"]["binary_declaration"]["installed"], ["demo"])
                layers = plan.units(document["entries"])
                self.assertTrue(all(unit["action"] in ("dependencies", "binary", "bind", "smoke", "validate") for layer in layers.values() for unit in layer))
                self.assertEqual(captured.call_count, 1)
                self.assertEqual(document["context"].get("material"), {"fixture": "actual dependency material"})

    def test_standing_material_uses_only_matching_marker_combination_not_recalled_rc_lineage(self):
        from lib.content import canonical
        from lib.store import plan as store

        bucket = Memory()
        identity = {"repository": "PerishLab/demo", "marker": "v1.0.0", "commit": "a" * 40, "tree": "b" * 40}
        expected = {"schema": "wharf.release.snapshot/v1", "source": identity, "head": "d" * 40, "tree": "e" * 40, "packages": [], "controls": {}, "domain": {}, "guard": {"proved": "v1.0.0-rc.1"}}
        rc_expected = dict(expected, source=dict(identity, marker="v1.0.0-rc.1"))
        rc_material = {"schema": "wharf.release.material/v1", "snapshot": canonical.digest(store.combination(rc_expected)), "files": []}
        stable_material = {"schema": "wharf.release.material/v1", "snapshot": canonical.digest(store.combination(expected)), "files": []}
        held = dict(identity, wharf="c" * 40, run="8", attempt="1")
        bucket.put(store.standing(dict(held, marker="v1.0.0-rc.1")), canonical.encode({"context": {"material": rc_material}}))
        self.assertIsNone(plan.standing_material(bucket, held, expected))
        bucket.put(store.standing(held), canonical.encode({"context": {"material": rc_material}}))
        self.assertIsNone(plan.standing_material(bucket, held, expected))
        bucket.put(store.standing(held), canonical.encode({"context": {"material": stable_material}}))
        self.assertEqual(plan.standing_material(bucket, held, expected), stable_material)
        self.assertIsNone(plan.standing_material(bucket, held, None))

    def test_workflow_tool_declarations_admit_managed_tools_without_package_json(self):
        from lib.identity.guard import replay
        from lib.refusal import Refusal

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertEqual(replay.extra_tools(root, ["Cargo.toml"]), ())
            (root / "plumb.toml").write_text(
                '[[workflow.tool.guard.test]]\nprogram = "pnpm"\n[[workflow.tool.guard.test]]\nprogram = "node"\n'
                '[[workflow.tool.guard.test]]\nprogram = "git"\n[[workflow.tool.guard.test]]\nprogram = "ssh-keygen"\n',
                encoding="utf-8",
            )
            self.assertEqual(replay.extra_tools(root, ["Cargo.toml", "plumb.toml"]), ("node", "pnpm"))
            (root / "plumb.toml").write_text('[[workflow.tool.ship.smoke]]\nprogram = "simplex"\n', encoding="utf-8")
            self.assertEqual(replay.extra_tools(root, ["plumb.toml"]), ("simplex",))
            (root / "plumb.toml").write_text("workflow = [\n", encoding="utf-8")
            with self.assertRaisesRegex(Refusal, "plumb.toml is unreadable"):
                replay.extra_tools(root, ["plumb.toml"])
            (root / "plumb.toml").write_text("workflow = 1\n", encoding="utf-8")
            with self.assertRaisesRegex(Refusal, "workflow declaration must be a table"):
                replay.extra_tools(root, ["plumb.toml"])
            (root / "plumb.toml").unlink()
            (root / "other.toml").write_text("", encoding="utf-8")
            (root / "plumb.toml").symlink_to(root / "other.toml")
            with self.assertRaisesRegex(Refusal, "regular file"):
                replay.extra_tools(root, ["plumb.toml"])

    def test_snapshot_fallback_guard_retains_node_and_pnpm_declared_in_plumb_toml(self):
        import os
        import shutil
        from lib.content.static import evidence
        from lib.identity.guard import snapshot
        from lib.process import git
        from tests.lib.media.repository import Repository

        repository = Repository({
            "plumb.toml": '[[workflow.tool.guard.test]]\nprogram = "node"\n[[workflow.tool.guard.test]]\nprogram = "pnpm"\n',
        })
        commit = git(repository.root, "rev-parse", "HEAD")
        tree = git(repository.root, "rev-parse", "HEAD^{tree}")
        domain = {"node.version": "24.0.0", "pnpm.version": "10.0.0", "rust.version": "1.96.1"}
        identity = {"repository": "PerishLab/plumb", "marker": "v0.184.0", "commit": commit, "tree": tree}
        git_path = shutil.which("git")
        with tempfile.TemporaryDirectory() as directory:
            bins = Path(directory)
            for folder, name in (("controls", "plumb"), ("controls", "ectropy"), ("nodebin", "node"), ("pnpmbin", "pnpm"), ("gitbin", "git")):
                target = bins / folder
                target.mkdir(exist_ok=True)
                program = target / name
                if name == "git":
                    shutil.copy2(git_path, program)
                else:
                    program.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
                    program.chmod(0o755)
            observed_paths = []

            def inspect(argv, cwd, env):
                executable = Path(argv[0]).name
                if executable == "git":
                    return evidence.inspect(argv, cwd, env)
                if argv[1:] == ["--version"]:
                    versions = {"plumb": "plumb v0.183.0\n", "ectropy": "ectropy v0.23.0\n", "node": "v24.0.0\n", "pnpm": "10.0.0\n"}
                    return versions[executable]
                if executable == "plumb" and argv[1:3] == ["metadata", "--json"]:
                    return json.dumps(domain)
                if executable == "plumb" and argv[1:4] == ["release", "authority", "--json"]:
                    return json.dumps({"producer": "v0.183.0@" + "e" * 40})
                if executable == "plumb" and argv[1:3] == ["configuration", "install"]:
                    return ""
                if executable == "plumb" and argv[1] == "lift":
                    return json.dumps({"context": "lift", "tree": tree, "packages": []})
                if executable == "plumb" and argv[1:3] == ["guard", "--json"]:
                    observed_paths.append((shutil.which("node", path=env["PATH"]), shutil.which("pnpm", path=env["PATH"])))
                    head = git(cwd, "rev-parse", "HEAD")
                    return json.dumps({
                        "schema": "plumb.guard-runtime/v1", "root": str(cwd), "ok": True, "strength": "full",
                        "boundary": "head", "commit": head, "digest": "1" * 64,
                        "guard": {
                            "schema": "plumb.guard-proof/v1", "repository": "PerishLab/plumb", "tree": tree,
                            "plumb": "v0.183.0@" + "e" * 40, "depot": "2" * 64, "digest": "3" * 64,
                            "actions": [{"name": "guard/test", "input": "4" * 64, "world": "5" * 64}],
                            "resolution": {"context": "ci-latest", "tree": tree, "packages": []},
                        },
                    })
                raise AssertionError(f"unexpected command {argv}")

            prepared_path = os.pathsep.join(str(bins / name) for name in ("controls", "nodebin", "pnpmbin", "gitbin"))
            seal = json.dumps({"product": "plumb", "releaseVersion": "v0.183.0", "commit": "e" * 40, "guard": {"producer": "v0.183.0@" + "e" * 40}}).encode()
            ectropy_seal = json.dumps({"product": "ectropy", "releaseVersion": "v0.23.0", "commit": "f" * 40}).encode()
            import hashlib
            pointers = {
                "https://releases.plumb.perish.uk/v1/channels/stable.json": json.dumps({"schema": 1, "product": "plumb", "channel": "stable", "releaseVersion": "v0.183.0", "commit": "e" * 40, "seal": {"url": "https://releases.plumb.perish.uk/v1/releases/stable/v0.183.0/seal.json", "size": len(seal), "sha256": hashlib.sha256(seal).hexdigest()}}).encode(),
                "https://releases.plumb.perish.uk/v1/releases/stable/v0.183.0/seal.json": seal,
                "https://releases.ectropy.perish.uk/v1/channels/stable.json": json.dumps({"schema": 1, "product": "ectropy", "channel": "stable", "releaseVersion": "v0.23.0", "commit": "f" * 40, "seal": {"url": "https://releases.ectropy.perish.uk/v1/releases/stable/v0.23.0/seal.json", "size": len(ectropy_seal), "sha256": hashlib.sha256(ectropy_seal).hexdigest()}}).encode(),
                "https://releases.ectropy.perish.uk/v1/releases/stable/v0.23.0/seal.json": ectropy_seal,
            }
            pinned = {"schema": "wharf.depot.configuration/v1", "generation": "2" * 64, "files": []}
            with mock.patch.dict(os.environ, {"PATH": prepared_path}, clear=True), mock.patch.object(snapshot.release, "fetch", pointers.__getitem__), mock.patch.object(snapshot.configuration, "discover", return_value=pinned), mock.patch.object(snapshot.configuration, "checked", return_value=pinned), mock.patch.object(snapshot.configuration, "verify", return_value=pinned):
                with snapshot.prepared(snapshot.Request(repository.root, identity, domain), inspect=inspect) as (_, record, _):
                    self.assertTrue(record["guard"]["ok"])
            self.assertEqual(observed_paths, [(str((bins / "nodebin" / "node").resolve()), str((bins / "pnpmbin" / "pnpm").resolve()))])
