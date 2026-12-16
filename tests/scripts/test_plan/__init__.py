import contextlib
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from contextlib import contextmanager
from unittest import mock

from lib import parameters
from lib.process import git
from lib.refusal import Refusal
from scripts import plan
from tests.lib.store.memory import Memory
from tests.scripts import test_placements
from .world import workflow

STEPS = """
{
  "binary-linux": {"outputs": {"key": "aaa", "decision": "run"}},
  "npm": {"outputs": {"decision": "skip"}},
  "source": {"outputs": {"commit": "ccc"}}
}
"""
PLANNED = {"binary-linux": {"key": "aaa", "decision": "run"}, "npm": {"decision": "skip"}}


class Taken(unittest.TestCase):
    def test_every_parameter_this_script_takes_is_declared(self):
        self.assertEqual([name for name in plan.TAKEN if name not in parameters.TYPES], [])

    def test_the_action_word_is_taken_before_the_parameters(self):
        self.assertEqual(parameters.acted("plan", plan.ACTIONS, ["record", "--marker", "v1"]), ("record", ["--marker", "v1"]))

    def test_named_answers_the_owner_and_name_a_token_is_scoped_to(self):
        output = Path(tempfile.mkdtemp()) / "output"
        with mock.patch.dict(os.environ, {parameters.OUTPUT: str(output)}):
            plan.named({"repository": "PerishLab/hardrig"})
        self.assertEqual(output.read_text(), "name=hardrig\nowner=PerishLab\n")

    def test_an_unknown_action_refuses(self):
        with self.assertRaisesRegex(Refusal, "plan takes one action: check, named, record, source"):
            parameters.acted("plan", plan.ACTIONS, ["invent"])

    def test_every_build_target_states_its_name_target_and_runner(self):
        self.assertEqual(sorted(plan.BUILD["targets"][0]), ["name", "runner", "target"])
        self.assertEqual([target["name"] for target in plan.BUILD["targets"]], ["linux", "windows", "macos", "arm64"])


class Checked(unittest.TestCase):
    def test_a_well_formed_request_names_its_channel(self):
        self.assertEqual(plan.check({"repository": "PerishLab/plumb", "marker": "v0.38.3-rc.7"})["channel"], "rc")

    def test_a_malformed_marker_refuses(self):
        with self.assertRaisesRegex(Refusal, "not a release marker"):
            plan.check({"repository": "PerishLab/plumb", "marker": "v0.38.3-rc.0"})

    def test_the_repository_shape_is_enforced_by_the_parameter_layer(self):
        self.assertIn("repository", parameters.SHAPES_DECLARED)
        self.assertTrue(parameters.SHAPES_DECLARED["repository"].fullmatch("PerishLab/plumb"))


class Answered(unittest.TestCase):
    ENTRIES = {
        "binary-linux": {"key": "a" * 64, "decision": "run"},
        "binary-macos": {"key": "b" * 64, "decision": "skip"},
        "suite-linux": {"key": "c" * 64, "decision": "run"},
        "cfworker": {"key": "d" * 64, "decision": "skip"},
    }

    def answered(self, entries, pinned=None):
        path = Path(tempfile.mkdtemp()) / "output"
        path.write_text("")
        with mock.patch.dict(os.environ, {parameters.OUTPUT: str(path)}):
            named = plan.emit(entries, dict(attempt="3", configuration=pinned))
        return named, path.read_text()

    def test_the_layers_and_single_jobs_are_written_where_the_runner_reads_them(self):
        named, written = self.answered(self.ENTRIES)
        self.assertEqual([unit["name"] for unit in json.loads(named["layer-1"])], ["[build] binary linux", "[test] suite linux"])
        self.assertEqual(named["cfworker"], "skip")
        self.assertIn("planned=3", written)
        self.assertEqual(named["configuration"], "null")
        self.assertIn("configuration=null", written)
        self.assertEqual([line.split("=")[0] for line in written.splitlines() if line.startswith("layer-")], ["layer-1", "layer-2", "layer-3", "layer-4"])
        self.assertEqual(len(written.splitlines()), len(plan.SINGLE) + plan.UNITS["layers"] + 4)
        pinned = {"channel": "stable", "version": "v0.90.0", "generation": "a" * 64, "manifest": {"url": "https://depot.plumb.perish.uk/m", "sha256": "b" * 64, "size": 10}}
        decoupled, text = self.answered(self.ENTRIES, pinned)
        self.assertEqual(decoupled["configuration"], json.dumps(pinned, separators=(",", ":"), sort_keys=True))
        self.assertIn("configuration=" + decoupled["configuration"], text)

    def test_a_product_with_no_worker_plans_nothing_for_it(self):
        named, _ = self.answered({"suite-linux": {"key": "a" * 64, "decision": "run"}})
        self.assertEqual(named["cfworker"], "skip")
        self.assertEqual(json.loads(named["presence"])["cfworker"], "none")

    def test_what_is_already_there_is_told_apart_from_what_the_product_lacks(self):
        entries = {"npm": {"decision": "skip", "presence": "none"}, "release": {"decision": "skip", "presence": "present"}, "cfworker": {"key": "a" * 64, "decision": "skip"}}
        held = plan.present(entries)
        self.assertEqual((held["npm"], held["release"], held["cfworker"], held["oci"]), ("none", "present", "present", "none"))

    def test_nowhere_to_answer_the_caller_refuses(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(Refusal, "GITHUB_OUTPUT is not set"):
                parameters.answer({})


class Reported(unittest.TestCase):
    def test_only_the_fields_a_plan_states_are_read_back(self):
        held = plan.reported(STEPS)
        self.assertEqual(held["binary-linux"], {"key": "aaa", "decision": "run"})
        self.assertEqual(held["source"], {})

    def test_an_absent_steps_context_reads_as_nothing(self):
        self.assertEqual(plan.reported(""), {})


class Media(unittest.TestCase):
    def test_a_credentialed_check_is_recorded_as_its_step_reported_it(self):
        entries = {}
        observed = {name: {"decision": "skip", "presence": "none"} for name in plan.MEDIA}
        observed["channel"] = {"decision": "skip", "presence": "overtaken"}
        plan.media(observed, entries)
        self.assertEqual(sorted(entries), sorted(plan.MEDIA))
        self.assertEqual((entries["npm"], entries["channel"]["presence"]), ({"decision": "skip", "presence": "none"}, "overtaken"))

    def test_a_step_that_reported_nothing_refuses_the_record(self):
        observed = {name: {"decision": "run"} for name in plan.MEDIA if name != "oci"}
        with self.assertRaisesRegex(Refusal, "oci"):
            plan.media(observed, {})

    def test_an_attachment_only_image_plans_no_binary_work(self):
        source = product('[release.oci]\nregistry = "ghcr.io"\nimage = "perishlab/images"\naccount = "PerishLab"\n')
        observed = {name: {"outputs": {"decision": "run" if name == "oci" else "skip", "presence": "present" if name == "oci" else "none"}} for name in plan.MEDIA}
        held = {
            "repository": "PerishLab/images",
            "marker": "v0.2.0-rc.1",
            "commit": "a" * 40,
            "tree": "b" * 40,
            "wharf": "c" * 40,
            "run": "7",
            "attempt": "1",
            "source": source,
            "steps": json.dumps(observed),
        }
        bucket = Memory()
        recorded = recorded_with(held, source, bucket)
        self.assertEqual(recorded["entry"], {name: "run" if name == "oci" else "skip" for name in sorted(plan.MEDIA)})
        self.assertEqual((recorded["recalled"], recorded["pulled"], recorded["remembered"]), (None, None, True))
        stable = dict(held, marker="v0.2.0", run="8")
        reused = recorded_with(stable, source, bucket)
        self.assertEqual(reused["reuse"], dict(guard="recalled", run=1, skip=len(plan.MEDIA) - 1, reused=0))
        self.assertEqual((reused["recalled"], reused["remembered"]), ({"marker": "v0.2.0-rc.1", "run": "7", "attempt": "1"}, False))
        document = json.loads(bucket.get(reused["plan"]))
        self.assertEqual(document["context"]["recalled"]["marker"], "v0.2.0-rc.1")
        self.assertEqual(document["context"]["snapshot"]["guard"], {"proved": "v0.2.0-rc.1"})

    def test_a_pull_request_verdict_is_attributed_and_its_absence_explained(self):
        identity, found = {"repository": "PerishLab/example", "tree": "b" * 40}, [({"run": 1}, "1" * 64, "body")]
        for side, bodies, explained, offers in ((None, ["body"], [{"run": 1}, {"offered": 1}], {}), (Refusal("unreadable"), [], [{"refused": "unreadable"}] * 2, {})):
            with mock.patch.object(plan.pull, "offered", side_effect=side, return_value=found):
                self.assertEqual(plan.pulled(identity, offers), bodies)
            self.assertEqual([plan.attributed(offers, {"digest": digest}) for digest in ("1" * 64, "2" * 64)], explained)


def recorded_with(held, source, bucket):
    identity = {field: held[field] for field in plan.IDENTITY}
    @contextmanager
    def prepared(request):
        observed = {"schema": "wharf.release.snapshot/v1", "source": identity, "head": "d" * 40, "tree": "e" * 40, "packages": [], "controls": {}, "domain": {}}
        guard = request.recall(observed) or {"proved": held["marker"]}
        yield Path(source), dict(observed, guard=guard), lambda: None
    with mock.patch.object(plan.snapshot, "prepared", prepared), mock.patch.object(plan.toolchain, "versions", return_value={}), mock.patch.object(plan.r2, "configured", return_value=bucket), mock.patch.object(plan.basis, "carried", return_value=False), mock.patch.object(plan.trial, "capture", return_value=None), mock.patch.object(plan.material, "capture", return_value={"schema": "wharf.release.material/v1", "snapshot": "0" * 64, "files": []}), mock.patch.object(plan, "suites"), mock.patch.object(plan, "binaries") as binaries, mock.patch.object(plan.node, "carried", return_value=False), mock.patch.object(parameters, "answer") as answered:
        recorded = plan.record(held)
    binaries.assert_not_called()
    context = next(call.args[0] for call in answered.call_args_list if "publisher" in call.args[0])
    assert json.loads(context["publisher"]) == identity
    assert context["windtun"] == "false"
    return recorded


def product(body):
    root = Path(tempfile.mkdtemp())
    (root / "plumb.toml").write_text(body)
    return str(root)


PLUMB = '[release]\nproduct = "plumb"\nbinaries = ["plumb"]\ntargets = ["x86_64-unknown-linux-gnu", "aarch64-apple-darwin", "x86_64-pc-windows-msvc"]\n'


class Derived(unittest.TestCase):
    HELD = {"repository": "PerishLab/plumb", "marker": "v0.38.3-rc.7", "commit": "a" * 40, "tree": "b" * 40, "source": product(PLUMB)}

    def entries(self, rust=True, covered=(False, False)):
        entries = {}
        patches = (
            mock.patch.object(plan.basis, "carried", return_value=rust),
            mock.patch.object(plan.release, "targets", return_value=[target for target in plan.release.LAYOUT["targets"] if target != "aarch64-unknown-linux-musl"]),
            mock.patch.object(plan.basis, "resolve", side_effect=lambda source, names, target, runner: {"entry": "binary", "target": target}),
            mock.patch.object(plan.basis, "dependencies", side_effect=lambda source, names, target, runner: {"entry": "dependencies", "target": target}),
            mock.patch.object(plan.basis, "suite", return_value={"entry": "suite"}),
            mock.patch.object(plan.node, "carried", return_value=False),
            mock.patch.object(plan.cfworker, "workers", return_value=[]),
            mock.patch.object(plan.coverage, "tested", return_value=covered[0]),
            mock.patch.object(plan.manifest, "virtual", return_value=covered[1]),
        )
        with contextlib.ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            plan.binaries(self.HELD, Memory(), entries)
            plan.suites(self.HELD, Memory(), entries)
        entries["release"] = {"decision": "run"}
        plan.validation(Memory(), entries)
        return entries

    def test_an_entry_consumes_exactly_the_entries_whose_keys_its_basis_names(self):
        consumed = {name: entry.get("consumes", []) for name, entry in self.entries().items()}
        for target in ("linux", "windows", "macos"):
            self.assertEqual(consumed[f"bind-{target}"], [f"binary-{target}"])
            self.assertEqual(consumed[f"smoke-{target}"], [f"bind-{target}"])
            self.assertEqual(consumed[f"binary-{target}"], [])
            self.assertEqual(consumed[f"dependencies-{target}"], [])
        self.assertEqual(consumed["suite-linux"], [])
        self.assertEqual(consumed["validate"], ["bind-linux"])

    def test_validation_sits_beside_smoke_and_is_not_needed_when_nothing_is_released(self):
        self.assertIn("[validate] binary", [unit["name"] for unit in plan.units(self.entries())["layer-3"]])
        entries = self.entries()
        entries["release"]["decision"] = "skip"
        entries["validate"] = {"decision": "run"}
        plan.validation(Memory(), entries)
        self.assertEqual(entries["validate"]["decision"], "skip")

    def test_only_declared_targets_are_planned_and_the_primary_is_required(self):
        resolve = mock.patch.object(plan.basis, "resolve", return_value={"entry": "binary"})
        depend = mock.patch.object(plan.basis, "dependencies", return_value={"entry": "dependencies"})
        with resolve, depend, mock.patch.object(plan.release, "targets", return_value=["x86_64-unknown-linux-gnu"]):
            entries = {}
            plan.binaries(self.HELD, Memory(), entries)
        self.assertEqual(sorted(name for name in entries if name.startswith("binary-")), ["binary-linux"])
        with resolve, depend, mock.patch.object(plan.release, "targets", return_value=["aarch64-apple-darwin"]):
            with self.assertRaisesRegex(plan.Refusal, "validated on x86_64-unknown-linux-gnu"):
                plan.binaries(self.HELD, Memory(), {})

    def test_a_product_without_a_cargo_workspace_plans_no_cargo_suite(self):
        self.assertIn("suite-linux", self.entries())
        self.assertNotIn("suite-linux", self.entries(rust=False))

    def test_a_virtual_workspace_its_full_guard_tested_plans_no_cargo_suite(self):
        self.assertNotIn("suite-linux", self.entries(covered=(True, True)))
        for covered in ((True, False), (False, True)):
            self.assertIn("suite-linux", self.entries(covered=covered))

    def test_a_product_with_no_binaries_plans_no_validation(self):
        entries = {"release": {"decision": "skip"}}
        plan.validation(Memory(), entries)
        self.assertNotIn("validate", entries)

    def test_a_layer_runs_one_unit_per_job_and_names_what_each_must_prepare(self):
        held = plan.units(self.entries())
        self.assertEqual([unit["name"] for unit in held["layer-1"]], ["[build] binary linux", "[build] binary macos", "[build] binary windows", "[test] suite linux"])
        self.assertEqual(held["layer-1"][2]["prepare"], ["autocrlf", "snapshot", "rust", "node", "pnpm"])
        self.assertEqual(held["layer-2"], [{"name": "[bind] binaries", "action": "bind", "target": "", "runner": plan.RUNNER, "prepare": ["rcodesign"]}])
        self.assertEqual([unit["name"] for unit in held["layer-3"]], ["[smoke] binary linux", "[smoke] binary macos", "[smoke] binary windows", "[validate] binary"])
        windows = held["layer-3"][2]
        self.assertEqual((windows["target"], windows["runner"], windows["prepare"]), ("x86_64-pc-windows-msvc", "windows-2025", ["autocrlf"]))

    def test_a_node_workspace_runs_its_suite_in_the_first_layer_with_node_and_pnpm_prepared(self):
        entries = self.entries()
        entries["suite-node"] = {"key": "e" * 64, "decision": "run"}
        suite = [unit for unit in plan.units(entries)["layer-1"] if unit["action"] == "node-suite"]
        self.assertEqual(suite, [{"name": "[test] suite node", "action": "node-suite", "target": "", "runner": plan.RUNNER, "prepare": ["snapshot", "rust", "node", "pnpm"]}])

    def test_a_unit_the_plan_decided_to_skip_is_absent_from_its_layer(self):
        entries = self.entries()
        for name in ("smoke-linux", "smoke-macos", "bind-linux", "bind-macos", "bind-windows", "validate"):
            entries[name]["decision"] = "skip"
        held = plan.units(entries)
        self.assertEqual(held["layer-2"], [])
        self.assertEqual([unit["name"] for unit in held["layer-3"]], ["[smoke] binary windows"])

    def test_a_single_executable_product_plans_the_entries_it_always_did(self):
        self.assertEqual(sorted(self.entries()), sorted([
            *(f"{kind}-{target}" for kind in ("dependencies", "binary", "bind", "smoke") for target in ("linux", "windows", "macos")),
            "suite-linux", "release", "validate",
        ]))

    def test_a_plan_deeper_than_the_workflow_refuses(self):
        entries = {f"step-{number}": {"key": str(number) * 64, "decision": "run", **({"consumes": [f"step-{number - 1}"]} if number else {})} for number in range(5)}
        with self.assertRaisesRegex(Refusal, "derived 5 layers, the workflow runs 4"):
            plan.units(entries)

    def test_every_consumed_entry_is_already_a_need_of_the_job_that_consumes_it(self):
        needs = workflow()
        layered = {"binary": "layer-1", "dependencies": "layer-1", "suite": "layer-1", "bind": "layer-2", "smoke": "layer-3", "validate": "layer-3", "deb": "layer-3", "verify": "layer-4"}
        job = lambda name: layered.get(name.split("-")[0], name)
        for name, entry in {**self.entries(), **test_placements.Placed().entries(test_placements.Placed.SANTI)}.items():
            for consumed in entry.get("consumes", []):
                self.assertIn(job(consumed), needs[job(name)], f"{job(name)} consumes {job(consumed)}")
