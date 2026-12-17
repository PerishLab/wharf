import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps

from lib.identity.bind.spec import entry, require
from lib.media import release
from lib.refusal import Refusal

AUTHORITY = "https://releases.plumb.perish.uk"
LIMIT = 4194304
SHAPES = (frozenset({"producer"}), frozenset({"producer", "depot"}))
DEPOT = re.compile(r"[0-9a-f]{64}")


def capture(arguments, budget=180):
    require(type(budget) is int and 0 < budget <= 900, "shared reader time budget is unsupported")
    return execute(arguments, budget)


def select(arguments):
    return execute(arguments, 2700, True)


def execute(arguments, budget, observe=False):
    environment = {name: os.environ[name] for name in ("PATH", "HOME", "LANG", "GH_TOKEN") if name in os.environ}
    with tempfile.TemporaryFile() as output:
        child = subprocess.Popen(["plumb", *arguments], stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.DEVNULL, env=environment, start_new_session=True)
        try:
            started = time.monotonic()
            deadline = started + budget
            report = started + 30
            while child.poll() is None:
                require(time.monotonic() < deadline and os.fstat(output.fileno()).st_size <= LIMIT, "qualification reader exceeded its time or output budget")
                if observe and time.monotonic() >= report:
                    print(f"shared selection reader active elapsed={int(time.monotonic() - started)}s bytes={os.fstat(output.fileno()).st_size}", file=sys.stderr, flush=True)
                    report = time.monotonic() + 30
                time.sleep(0.02)
            require(os.fstat(output.fileno()).st_size <= LIMIT, "qualification reader output exceeds bounds")
            output.seek(0)
            return child.returncode, json.load(output)
        finally:
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            child.wait()


def authority_checked(held, reason):
    require(isinstance(held, dict) and frozenset(held) in SHAPES and all(isinstance(value, str) for value in held.values()), reason)
    require("depot" not in held or DEPOT.fullmatch(held["depot"]) is not None, reason)
    return held


def identity():
    pointer = json.loads(release.fetch(AUTHORITY + "/v1/channels/stable.json"))
    require(pointer.get("product") == "plumb" and pointer.get("channel") == "stable", "qualification reader stable identity differs")
    ref = pointer["seal"]
    require(ref["url"] == f"{AUTHORITY}/v1/releases/stable/{pointer['releaseVersion']}/seal.json" and 0 < ref["size"] <= LIMIT, "qualification reader seal reference differs")
    body = release.fetch(ref["url"])
    require(entry(body) == {name: ref[name] for name in ("size", "sha256")}, "qualification reader seal bytes differ")
    seal = json.loads(body)
    require(all(seal[name] == pointer[name] for name in ("product", "channel", "releaseVersion", "commit")), "qualification reader pointer and seal disagree")
    guard = authority_checked(seal.get("guard"), "qualification reader seal guard differs")
    status, actual = capture(["release", "authority", "--json"])
    require(status == 0, "qualification reader is not current formal stable")
    authority_checked(actual, "qualification reader is not current formal stable")
    expected = f"{pointer['releaseVersion']}@{pointer['commit']}"
    require(actual["producer"] == guard["producer"] == expected, "qualification reader is not current formal stable")
    if "depot" in guard:
        require(actual.get("depot") == guard["depot"], "qualification reader is not current formal stable")
        return {"producer": actual["producer"], "depot": actual["depot"]}
    return {"producer": actual["producer"]}


CURRENT = ContextVar("promotion", default=None)
PURPOSE = r"channel pointer|release seal|distribution|content object|latest attempt|trial record|scene pointer|scene standing|scene manifest|scene object|request"
DIGEST = r" \[request sha256:([0-9a-f]{64})\]: "
PUBLIC = re.compile(
    rf"public material ({PURPOSE})" + DIGEST +
    r"(request failed \((?:HTTP [1-5][0-9]{2}|time budget exceeded|cause unknown)\)|"
    r"body read failed \((?:time budget exceeded|(?:UnexpectedEof|ConnectionReset|TimedOut|Other|BrokenPipe|InvalidData); cause unknown)\)|output budget exceeded)"
)
METADATA = re.compile(
    "GitHub metadata" + DIGEST +
    r"GitHub request (?:Unsent|Refused|Unknown|Observed|Accepted) \((Input|Custody|Network|Read|Output|Http|Limited|Graphql|Shape)\)"
    r'; HTTP status (?:None|Some\([1-5][0-9]{2}\)); request (?:None|Some\("[0-9A-F:]{1,80}"\)); retry-after (?:None|Some\([0-9]{1,20}\))'
)


def classify(event, reason):
    event["category"] = "unclassified"
    if type(reason) is not str or len(reason) > 512:
        return
    public = PUBLIC.fullmatch(reason)
    if public:
        purpose, digest, cause = public.groups()
        category = "timeout" if "time budget" in cause else "http" if "HTTP" in cause else cause.split()[0]
        event.update(category=category, resource=purpose, request_sha256=digest)
    metadata = METADATA.fullmatch(reason)
    if metadata:
        event.update(category=metadata[2].lower(), resource="github", request_sha256=metadata[1])


@contextmanager
def measure(phase, action):
    started = time.monotonic_ns()
    event = dict(schema="wharf.promotion.diagnostic/v1", phase=phase["name"], action=action, result="exception", category=None, resource=None, request_sha256=None)
    try:
        yield event
    except Refusal:
        event["result"] = "refused"
        raise
    except OSError:
        event["result"] = "unknown"
        raise
    finally:
        event.update(checks=phase["checks"], elapsed_ms=(time.monotonic_ns() - started) // 1000000)
        try:
            print(json.dumps(event, separators=(",", ":")), file=sys.stderr, flush=True)
        except (OSError, ValueError):
            pass


def stage(name):
    def decorate(function):
        @wraps(function)
        def observed(held):
            phase = dict(name=name, checks=0)
            token = CURRENT.set(phase)
            try:
                with measure(phase, "stage") as event:
                    answer = function(held)
                    event["result"] = answer["state"]
                    return answer
            finally:
                CURRENT.reset(token)
        return observed
    return decorate


def check(repository, reference):
    phase = CURRENT.get() or dict(name="standalone", checks=0)
    phase["checks"] += 1
    with measure(phase, "qualification") as event:
        return verify(repository, reference, event)


def verify(repository, reference, event):
    authority = identity()
    status, report = capture(["windtun", "check", "--repository", repository, "--marker", reference, "--json"])
    require(isinstance(report, dict) and set(report) == {"schema", "subject", "state", "qualified", "platform", "association", "promotion", "evidence", "reason"}, "qualification report fields differ")
    require(report["schema"] == "plumb.windtun.qualification/v1" and report["subject"] == {"repository": repository, "marker": reference}, "qualification report names another subject")
    require(report["promotion"] is False and report["association"] is None and report["platform"] == "linux-x86_64", "qualification report exceeds its role")
    if report["qualified"] is False and report["state"] in ("refused", "unknown"):
        classify(event, report["reason"])
    if status == 3 and report["state"] == "unknown" and report["qualified"] is False:
        raise OSError("current qualification is unknown")
    require(status == 0 and report["state"] == "qualified" and report["qualified"] is True and report["reason"] is None, "latest public qualification is not a complete current success")
    event["result"] = "qualified"
    return {"reader": authority, "report": report}


def pins(qualified):
    evidence = qualified["report"]["evidence"]
    return {"reader": qualified["reader"], "requirements": evidence["final_requirements"]["requirements"], **{name: evidence[name] for name in ("credential", "intent", "source", "tag", "observer", "world")}}
