import json
import os
import tempfile
from dataclasses import replace
from pathlib import Path

from lib import parameters
from lib.cargo import basis, toolchain
from lib.cargo.suite import check as cargo_checking
from lib.cargo.version import marker
from lib.content import implementation
from lib.identity.guard import configuration, material, snapshot
from lib.media import npm
from lib.refusal import Refusal
from lib.store import plan, r2, workload

BUILDING = {"apk", "apk-verify", "binary", "cargo-check", "suite", "node-suite", "cfworker-deploy", "npm-pack"}
PUBLISHING = {"npm-publish", "oci-publish", "cargo-publish", "simplex-publish", "chart-publish", "release", "cfworker-deploy"}
CONTEXT = ("repository", "marker", "wharf", "run")
IDENTITY = ("repository", "marker", "commit", "tree")


def pinned_configuration(document, expected):
    pinned = document["context"].get("configuration")
    if pinned is not None:
        pinned = configuration.checked(pinned)
        authority = expected.get("controls", {}).get("authority") if isinstance(expected, dict) else None
        if not isinstance(authority, dict) or pinned["generation"] != authority.get("depot"):
            raise Refusal("plan pinned configuration differs from the verified snapshot authority")
    ambient = configuration.from_env()
    if configuration.VARIABLE in os.environ and ambient != pinned:
        raise Refusal("environment pinned configuration differs from the verified plan")
    return pinned


def perform(action, handler, held):
    if action not in BUILDING | PUBLISHING:
        return handler(held)
    context = dict({field: held[field] for field in CONTEXT}, attempt=held["planned"])
    bucket = r2.configured()
    document = plan.read(bucket, context)
    expected = document["context"].get("snapshot")
    if expected is None:
        raise Refusal("this build needs a verified release snapshot in its plan")
    pinned = pinned_configuration(document, expected)
    identity = {field: document["context"][field] for field in IDENTITY}
    request = snapshot.Request(Path(held["source"]), identity, toolchain.versions(), expected, snapshot.destination(held["source"]), configuration=pinned, material=material.restorer(document["context"].get("material")))
    native = action == "apk-verify" or action in ("binary", "cargo-check") and held.get("target") == "aarch64-unknown-linux-musl"
    prepared = material.prepared(request, document["context"].get("material"), action in ("binary", "cargo-check")) if native else snapshot.prepared(request)
    with prepared as (root, record, confirm):
        scoped = dict(held, source=root, snapshot=record, confirm=confirm)
        if action in PUBLISHING:
            scoped["publication"] = lambda: admit(bucket, document, request, confirm)
        result = handler(scoped)
    if action in PUBLISHING:
        reported(bucket, document)
    return result


def admit(bucket, document, request, confirm):
    confirm()
    pinned = pinned_configuration(document, document["context"].get("snapshot"))
    with snapshot.prepared(replace(request, destination=None, configuration=pinned)) as (_, _, current):
        current()
        confirm()
        plan.reserve(bucket, document)


def reported(bucket, document):
    context = document["context"]
    if not bucket.exists(plan.publication(context)):
        raise Refusal("successful publication has no verified reserved combination")
    plan.matching(bucket, context, context["snapshot"])
    parameters.answer({"snapshot": json.dumps(plan.combination(context["snapshot"]), separators=(",", ":"), sort_keys=True)})


def ready(held):
    if "publication" in held:
        held["publication"]()


def writer(held, runner):
    def invoke(argv, cwd, env=None):
        ready(held)
        return runner(argv, cwd, env)
    return invoke


def publish(held, bucket, key, produced):
    if "confirm" in held:
        held["confirm"]()
    context = {name: held[name] for name in (*CONTEXT, "attempt")}
    document = plan.read(bucket, dict(context, attempt=held["planned"]))
    if document["context"].get("attempt") != held["planned"]:
        raise Refusal("workload plan attempt differs from the consumed planner")
    context = plan.recorded(context, document)
    return workload.publish(bucket, key, replace(produced, context=context))


def pack(held):
    bucket = r2.configured()
    context = dict({field: held[field] for field in CONTEXT}, attempt=held["planned"])
    document = plan.read(bucket, context)
    entry = plan.planned(document, "pack-npm")
    source = held["source"]
    basis = npm.basis(source, held["marker"])
    key = workload.key(basis, implementation.resourced(["lib.media.npm"], []))
    if key != entry["key"]:
        raise Refusal("npm archive content differs from the planned workload")
    with tempfile.TemporaryDirectory(prefix="wharf-npm-") as directory:
        output = Path(directory) / "archives"
        npm.prepare(source, marker(held["marker"]), output)
        return publish(held, bucket, key, workload.Produced(output, basis, context))


def cargo_check(held):
    target = cargo_checking.targeted(held["target"])
    bucket = r2.configured()
    context = dict({field: held[field] for field in CONTEXT}, attempt=held["planned"])
    document = plan.read(bucket, context)
    entry = plan.planned(document, f"cargo-check-{target['name']}")
    names = cargo_checking.packages(held["source"])
    held_basis = basis.cargo_check(held["source"], names, target["target"], target["runner"])
    key = workload.key(held_basis, implementation.resourced(*cargo_checking.MODULES))
    if key != entry["key"]:
        raise Refusal(f"this job resolved {key}, the plan for this run recorded {entry['key']}")
    output = workload.place()
    cargo_checking.check(cargo_checking.Check(Path(held["source"]), output, target["target"], names))
    return publish(held, bucket, entry["key"], workload.Produced(output, held_basis, context))
