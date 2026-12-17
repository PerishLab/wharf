import json

from lib.content import canonical, marker
from lib.refusal import Refusal
from lib.store import plan

MEDIA = {"binaries": "release", "npm": "npm", "oci": "oci", "chart": "chart", "cargo": "cargo", "cfworker": "cfworker", "channel": "channel"}
DONE = {"binaries": "published", "npm": "published", "oci": "published", "chart": "published", "cargo": "published", "simplex": "published", "cfworker": "deployed", "channel": "pointed"}
FAILED = {"failure": "failed", "cancelled": "cancelled", "skipped": "unreached"}
KNOWN = {"present", "none", "overtaken"}
SETTLED = {"success", "skipped"}
IDENTITY = ("repository", "marker", "commit", "tree")


def location(held):
    return f"v1/releases/{marker.channel(held)}/{held}/distribution.json"


def status(name, decided, result):
    decision, presence = decided
    if result == "success":
        return DONE[name]
    if result == "skipped" and decision == "skip":
        return presence
    return FAILED.get(result, "absent")


def active_media(decided, presence, needs):
    items = dict(MEDIA)
    simplex_result = needs.get("simplex", {}).get("result")
    if presence.get("simplex") == "present" or decided.get("simplex") == "run" or simplex_result not in (None, "skipped"):
        items["simplex"] = "simplex"
    return items


def observed(context, needs):
    decided = needs.get("plan", {}).get("outputs", {})
    presence = json.loads(decided.get("presence") or "{}")
    selected = active_media(decided, presence, needs)
    media = {name: status(name, (decided.get(job, "skip"), presence.get(job, "skipped")), needs.get(job, {}).get("result")) for name, job in selected.items()}
    settled = needs and all(need.get("result") in SETTLED for need in needs.values())
    required = (job for job in selected.values() if decided.get(job) == "run")
    state = "complete" if settled and all(needs.get(job, {}).get("result") == "success" for job in required) else "incomplete"
    attempt = {"run": context["run"], "attempt": context["attempt"], "wharf": context["wharf"]}
    resolution = {}
    for name, job in selected.items():
        if name == "channel" or needs.get(job, {}).get("result") != "success":
            continue
        reported = needs.get(job, {}).get("outputs", {}).get("snapshot")
        if not reported:
            raise Refusal(f"successful {name} publication has no verified snapshot")
        try:
            verified = json.loads(reported)
        except (TypeError, ValueError) as error:
            raise Refusal("published snapshot is not valid JSON") from error
        if not isinstance(verified, dict) or verified.get("source") != {field: context[field] for field in IDENTITY}:
            raise Refusal("published package context differs from the release identity")
        plan.combination(dict(verified, guard={}))
        resolution[name] = verified
    held = {"schema": 1, **{field: context[field] for field in IDENTITY}, "media": media, "state": state, "attempt": attempt, "completed": attempt if state == "complete" else None}
    reference = decided.get("plan-reference")
    if reference:
        try:
            reference = json.loads(reference)
        except (TypeError, ValueError):
            raise Refusal("distribution plan reference is not valid JSON") from None
        plan.provenance(context, reference)
        if reference["attempt"] != decided.get("planned"):
            raise Refusal("distribution reference differs from the actual planner attempt")
        if state == "complete":
            held["plan"] = reference
    if "trial" in context:
        held["trial"] = context["trial"]
    return dict(held, resolution=resolution) if resolution else held


def final(held):
    return held in DONE.values() or held in KNOWN


def merged(standing, fresh):
    if standing is None:
        return fresh
    if (standing["commit"], standing["tree"]) != (fresh["commit"], fresh["tree"]):
        raise Refusal(f"{location(fresh['marker'])} records {standing['commit']}, this run distributes {fresh['commit']}; a marker never moves")
    if standing.get("trial") != fresh.get("trial"):
        raise Refusal("one immutable marker carries different Seatrial declarations")
    keys = list(dict.fromkeys(list(fresh["media"]) + ([key for key in ("simplex",) if key in standing["media"]])))
    media = {name: standing["media"].get(name) if final(standing["media"].get(name)) else fresh["media"].get(name, standing["media"].get(name)) for name in keys}
    completed = standing["completed"] or fresh["completed"]
    resolution = dict(fresh.get("resolution", {}))
    for name, record in standing.get("resolution", {}).items():
        if name in resolution and resolution[name] != record:
            raise Refusal("published combination disagrees with its recorded evidence")
        if final(standing["media"].get(name)) or name not in resolution:
            resolution[name] = record
    if resolution and any(record != next(iter(resolution.values())) for record in resolution.values()):
        raise Refusal("one immutable marker carries different published combinations")
    held = dict(fresh, media=media, state="complete" if completed else "incomplete", completed=completed)
    if standing["completed"]:
        held.pop("plan", None)
        if "plan" in standing:
            held["plan"] = standing["plan"]
    if "trial" in fresh:
        held["trial"] = fresh["trial"]
    return dict(held, resolution=resolution) if resolution else held


def record(bucket, context, needs, reader):
    fresh = observed(context, needs)
    key = location(context["marker"])
    etag = bucket.head(key)
    held = merged(json.loads(bucket.get(key)) if etag else None, fresh)
    body = canonical.encode(held)
    bucket.swap(key, body, etag)
    if reader(key) != body:
        raise Refusal(f"{key} is not served as written")
    return {"distribution": key, "state": held["state"], "media": held["media"]}
