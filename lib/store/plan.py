import json
import re

from lib.content import canonical, implementation, marker
from lib.refusal import Conflict, Refusal
from lib.store import workload

SCHEMA = 1
PUBLISHED = ("npm", "oci", "chart", "cargo", "simplex", "release", "channel", "cfworker")
NAMED = re.compile(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+")
COMMIT = re.compile(r"[0-9a-f]{40}")
REMEMBERED = {"snapshot", "run", "attempt"}
REFERENCE = {"repository", "marker", "commit", "tree", "wharf", "run", "attempt"}


def named(context):
    if not NAMED.fullmatch(context["repository"]):
        raise Refusal(f"repository {context['repository']!r} is not owner/name")
    if not marker.holds(context["marker"]):
        raise Refusal(f"marker {context['marker']!r} is malformed")
    return f"plan/{context['repository']}/{context['marker']}"


def product(context):
    named(context)
    return context["repository"].split("/", 1)[1]


def location(context):
    return f"{named(context)}/{context['run']}-{context['attempt']}.json"


def standing(context):
    return f"{named(context)}/latest.json"


def publication(context):
    return f"{named(context)}/publication.json"


def combination(verified):
    fields = {"schema", "source", "head", "tree", "packages", "controls", "domain", "guard"}
    if not isinstance(verified, dict) or set(verified) != fields or verified["schema"] != "wharf.release.snapshot/v1":
        raise Refusal("publication requires the verified release snapshot")
    return {field: verified[field] for field in sorted(fields - {"guard"})}


def lineage(verified):
    held = combination(verified)
    held["source"] = {field: value for field, value in held["source"].items() if field != "marker"}
    return held


def verification(verified):
    source = lineage(verified)["source"]
    if not NAMED.fullmatch(str(source.get("repository"))) or not COMMIT.fullmatch(str(source.get("commit"))):
        raise Refusal("a verified snapshot needs an exact repository and commit")
    return f"verified/{source['repository']}/{source['commit']}/{canonical.digest(lineage(verified))}.json"


def recall(bucket, observed, recalled):
    name = verification(dict(observed, guard={}))
    if not bucket.exists(name):
        return None
    held = json.loads(bucket.get(name))
    if not isinstance(held, dict) or set(held) != REMEMBERED or lineage(held["snapshot"]) != lineage(dict(observed, guard={})) or not isinstance(held["snapshot"]["guard"], dict):
        raise Refusal(f"{name} does not hold the verified combination it is filed under")
    recalled.update(marker=held["snapshot"]["source"]["marker"], run=held["run"], attempt=held["attempt"])
    return held["snapshot"]["guard"]


def reserved(bucket, context, recalled):
    key = publication(context)
    if not bucket.exists(key):
        return None
    held = json.loads(bucket.get(key))
    guard = recall(bucket, held, recalled)
    return None if guard is None else dict(held, guard=guard)


def remember(bucket, context):
    body = canonical.encode({"snapshot": context["snapshot"], "run": context["run"], "attempt": context["attempt"]})
    try:
        bucket.create(verification(context["snapshot"]), body)
    except Conflict:
        return False
    return True


def matching(bucket, context, verified):
    key = publication(context)
    if bucket.exists(key) and bucket.get(key) != canonical.encode(combination(verified)):
        raise Refusal("this immutable marker began publication with another verified combination")


def reserve(bucket, document):
    context = document["context"]
    verified = context.get("snapshot")
    if combination(verified)["source"] != {field: context[field] for field in ("repository", "marker", "commit", "tree")}:
        raise Refusal("publication snapshot differs from the release identity")
    matching(bucket, context, verified)
    workload.settle(bucket, publication(context), canonical.encode(combination(verified)))


def legacy(bucket, context, entries, observed):
    if bucket.exists(publication(context)):
        return
    published = any(item.get("existing") == "true" or (item.get("decision") == "skip" and item.get("presence") == "present") for name, item in observed.items() if name != "channel")
    pending = any(entries.get(name, {}).get("decision") == "run" for name in PUBLISHED if name != "channel")
    if published and pending:
        raise Refusal("existing media has no verified publication combination; this marker requires explicit recovery review")


def depth(entries, name, held):
    if name not in held:
        held[name] = 1 + max((depth(entries, consumed, held) for consumed in entries[name].get("consumes", [])), default=0)
    return held[name]


def layered(entries):
    held = {}
    levels = [depth(entries, name, held) for name in entries if name not in PUBLISHED]
    layers = [sorted(name for name in entries if name not in PUBLISHED and held[name] == level) for level in range(1, max(levels, default=0) + 1)]
    return {"layers": layers, "last": sorted(name for name in entries if name in PUBLISHED)}


def document(context, entries, engines):
    return {"schema": SCHEMA, "context": context, "engines": engines, "entries": {name: entries[name] for name in sorted(entries)}, "shape": layered(entries)}


def read(bucket, context):
    held = json.loads(bucket.get(location(context)))
    if held.get("schema") != SCHEMA:
        raise Refusal(f"{location(context)} is not a schema {SCHEMA} plan")
    return held


def reference(document):
    context = document["context"]
    return {"schema": "wharf.plan.reference/v1", **{name: context[name] for name in REFERENCE}, "sha256": canonical.digest(document)}


def provenance(context, held):
    if not isinstance(held, dict) or set(held) != REFERENCE | {"schema", "sha256"} or held["schema"] != "wharf.plan.reference/v1":
        raise Refusal("plan reference fields or schema differ")
    if not isinstance(held["repository"], str) or not NAMED.fullmatch(held["repository"]) or not isinstance(held["marker"], str) or not marker.holds(held["marker"]):
        raise Refusal("plan reference product identity is invalid")
    if any(not isinstance(held[name], str) or not COMMIT.fullmatch(held[name]) for name in ("commit", "tree", "wharf")):
        raise Refusal("plan reference source identity is invalid")
    if not isinstance(held["sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", held["sha256"]):
        raise Refusal("plan reference digest is invalid")
    for name in ("run", "attempt"):
        value = held[name]
        if not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", value):
            raise Refusal("plan reference native identity is invalid")
    if any(context.get(name) != held[name] for name in REFERENCE - {"attempt"} if name in context):
        raise Refusal("plan reference belongs to another source or run")
    attempt = context.get("attempt")
    if not isinstance(attempt, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", attempt) or int(held["attempt"]) > int(attempt):
        raise Refusal("plan reference attempt is in the future or invalid")
    return {name: held[name] for name in REFERENCE}


def referenced(bucket, context, held):
    query = provenance(context, held)
    raw = bucket.get(location(query))
    try:
        document = json.loads(raw)
        matches = canonical.encode(document) == raw and type(document.get("schema")) is int and document["schema"] == SCHEMA and reference(document) == held
    except (ValueError, TypeError, KeyError, AttributeError):
        matches = False
    if not matches:
        raise Refusal("referenced plan bytes or source differ")
    return document


def recorded(context, document):
    held = reference(document)
    provenance(context, held)
    return dict(context, plan=held)


def planned(document, name):
    entry = document["entries"].get(name)
    if entry is None:
        raise Refusal(f"the plan for this run holds no entry {name}")
    if entry.get("decision") != "run":
        raise Refusal(f"the plan decided {entry.get('decision')!r} for {name}, so nothing should have run it")
    return entry


def record(bucket, context, entries, engines):
    held = document(context, entries, engines)
    body = canonical.encode(held)
    name = location(context)
    bucket.create(name, body)
    bucket.put(standing(context), body)
    return {"plan": name, "standing": standing(context), "entries": len(held["entries"]), "shape": held["shape"]}


def consumed(held, keys):
    if isinstance(held, dict):
        return set().union(*(consumed(value, keys) for value in held.values()))
    if isinstance(held, list):
        return set().union(*(consumed(value, keys) for value in held))
    return {keys[held]} if isinstance(held, str) and held in keys else set()


def decided(bucket, held, modules, entries):
    key = workload.key(held, implementation.resourced(*modules))
    dependencies = sorted(consumed(held, {entry["key"]: name for name, entry in entries.items() if "key" in entry}))
    return {"key": key, "decision": "skip" if workload.reusable(bucket, key) else "run", **({"consumes": dependencies} if dependencies else {})}
