from pathlib import Path

from lib.content import executables, implementation, resources
from lib.identity.guard import execution
from lib.media import release
from lib.package.simplex import basis, build, proof
from lib.package.simplex.spec import MODULES
from lib.refusal import Refusal
from lib.store import plan, r2, workload

BUILD = resources.read_json("build/config.json")
IDENTITY = ("repository", "marker", "commit", "tree")
CONTEXT = ("repository", "marker", "wharf", "run", "attempt")


def carried(source):
    return basis.carried(source) and release.carried(source)


def validate(source):
    return basis.carried(source)


def targeted(target):
    for known in BUILD["targets"]:
        if target in (known["target"], known["name"]):
            return known
    raise Refusal(f"target {target} is not one this repository builds")


def plan_binaries(held, bucket, entries, listed):
    identity = {field: held[field] for field in IDENTITY}
    selected = release.targets(held["source"])
    for target in (item for item in BUILD["targets"] if item["target"] in selected):
        known, names = target["name"], executables.built(listed, target["target"])
        if not names:
            raise Refusal(f"plumb.toml declares {target['target']} and no executable built for it")
        held_basis = basis.resolve(held["source"], names, target["target"], target["runner"])
        entries[f"simplex-{known}"] = plan.decided(bucket, held_basis, MODULES, entries)
        bound = {"entry": {"kind": "binary-identity", "binary": entries[f"simplex-{known}"]["key"]}, "identity": identity}
        entries[f"bind-{known}"] = plan.decided(bucket, bound, (["lib.identity.bind"], ["identity/format.json"]), entries)
        smoked = {"entry": {"kind": "binary-smoke", "binary": entries[f"bind-{known}"]["key"]}}
        entries[f"smoke-{known}"] = plan.decided(bucket, smoked, (["lib.identity.smoke"], []), entries)


def built_key(entries, unit):
    name, _ = proof.select(entries, unit)
    return entries[name]["key"]


def run_simplex(held):
    target = targeted(held["target"])
    context = dict({field: held[field] for field in CONTEXT}, attempt=held["planned"])
    bucket = r2.configured()
    document = plan.read(bucket, context)
    entry = plan.planned(document, f"simplex-{target['name']}")
    listed = executables.declared(held["source"], release.targets(held["source"]))
    names = executables.built(listed, target["target"])
    held_basis = basis.resolve(held["source"], names, target["target"], target["runner"])
    key = workload.key(held_basis, implementation.resourced(*MODULES))
    if key != entry["key"]:
        raise Refusal(f"this job resolved {key}, the plan for this run recorded {entry['key']}")
    output = workload.place()
    request = build.Build(Path(held["source"]), plan.product(document["context"]), tuple(names), target["target"], output)
    spec = {"bootstrap": held_basis["entry"]["bootstrap"], "seed": held_basis["seed"]}
    build.build(request, spec)
    return execution.publish(held, bucket, entry["key"], workload.Produced(output, held_basis, {field: held[field] for field in CONTEXT}))
