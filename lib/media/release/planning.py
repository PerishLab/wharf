import time

from lib.cargo import basis
from lib.content import resources
from lib.identity.guard import replay
from lib.media import node
from lib.process import git

BUILD = resources.read_json("build/config.json")
UNITS = resources.read_json("units.json")
LANGUAGES = ("rust", "node", "pnpm")


def tools(rust, javascript, extra):
    selected = ["rust"] if rust else []
    if javascript or "node" in extra or "pnpm" in extra:
        selected.extend(("node", "pnpm"))
    return selected


def workspace(source):
    javascript = node.carried(source)
    extra = ()
    if not javascript:
        paths = git(source, "ls-tree", "-r", "--name-only", "HEAD").splitlines()
        extra = replay.extra_tools(source, paths)
    return tools(basis.carried(source), javascript, extra)


def unit(name, signing=True, tools=LANGUAGES):
    kind, _, target = name.rpartition("-") if "-" in name else (name, "", "")
    spec = UNITS["units"].get(name) or UNITS["units"].get(kind)
    if spec is None:
        return None
    excluded = set(LANGUAGES).difference(tools)
    if spec["action"] == "bind" and not signing:
        excluded.add("rcodesign")
    prepared = [tool for tool in spec.get("prepare", []) if tool not in excluded]
    named = f"[{spec['verb']}] {spec['object']}"
    if spec.get("per") != "target":
        return {"name": named, "action": spec["action"], "target": "", "runner": spec.get("runner", BUILD["runner"]), "prepare": prepared}
    known = next(item for item in BUILD["targets"] if item["name"] == target)
    prepared = UNITS["prepare"].get(target, []) + prepared
    return {"name": f"{named} {target}", "action": spec["action"], "target": known["target"], "runner": known["runner"], "prepare": prepared}


def acquisition(recalled, offers, guard):
    if recalled:
        return "recalled"
    if guard.get("digest") in offers.get("sources", {}):
        return "pulled"
    return "verified"


class Diagnostics:
    def __init__(self):
        self.start = self.last = time.monotonic_ns()
        self.timings = {"snapshot": 0, "planning": 0, "recording": 0}
        self.suppressed = set()

    def mark(self, phase):
        now = time.monotonic_ns()
        self.timings[phase] = (now - self.last) // 1_000_000
        self.last = now

    def summary(self, guard, entries, observed):
        self.mark("recording")
        self.timings["total"] = (self.last - self.start) // 1_000_000
        decisions = {name: entry["decision"] for name, entry in sorted(entries.items())}
        reused = {name for name, entry in entries.items() if "key" in entry and entry["decision"] == "skip"} - self.suppressed
        for name, entry in entries.items():
            if entry.get("existing", observed.get(name, {}).get("existing")) in (True, "true"):
                reused.add(name)
        reuse = {"guard": guard, "run": sum(value == "run" for value in decisions.values()), "skip": sum(value == "skip" for value in decisions.values()), "reused": len(reused)}
        return {"entry": decisions, "reuse": reuse, "timings": self.timings}
