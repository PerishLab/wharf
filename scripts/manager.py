import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from lib import parameters
from lib.cargo import toolchain
from lib.identity.guard import exercise, library
from lib.content import executables, resources
from lib.media import release
from lib.process import run
from lib.refusal import Refusal
from lib.store import mirror
from lib.store.directory import Directory

WINDOWS = "x86_64-pc-windows-msvc"
REPOSITORY = "PerishLab/demo"
UNPINNED = "0" * 40
MARKERS = ("v1.0.0", "v1.1.0")
STEPS = (
    ("install", "v1.0.0", "v1.0.0", "v1.0.0"),
    ("install", "v1.0.0", "v1.0.0", "v1.0.0"),
    ("update", "v1.1.0", "v1.1.0", "v1.1.0"),
    ("uninstall", "v1.1.0", "", "root"),
    ("install", release.CANONICAL, "v1.1.0", "v1.1.0"),
    ("uninstall", release.CANONICAL, "", ""),
)
INVOKED = ("-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File")


def compiled(scratch, name, marker):
    held = scratch / "build" / f"{name}-{marker}.exe"
    held.parent.mkdir(exist_ok=True)
    run(["rustc", "--edition", "2021", "-o", str(held), str(scratch / "fixture.rs")], scratch, dict(os.environ, FIXTURE_NAME=name, FIXTURE_VERSION=marker))
    output = scratch / marker / f"{name}-{WINDOWS}.exe"
    shutil.copyfile(held, output)
    output.chmod(0o755)


def declared(scratch, scope="user"):
    (scratch / "fixture.rs").write_bytes(resources.read_bytes("manager/fixture.rs"))
    source = scratch / "source"
    source.mkdir()
    (source / "plumb.toml").write_text(resources.read_bytes("manager/fixture.toml").decode() + f'\n[release.windows]\nscope = "{scope}"\n')
    listed = executables.declared(source, release.targets(source))
    return executables.built(listed, WINDOWS), executables.installed(listed, WINDOWS)


def published(scratch, marker, listed):
    built, installed = listed
    bound = scratch / marker
    bound.mkdir()
    for name in built:
        compiled(scratch, name, marker)
    held = release.Release(REPOSITORY, marker, UNPINNED, UNPINNED)
    managers = scratch / "managers" / marker
    release.render(held, str(managers), {WINDOWS: installed}, scratch / "source")
    bucket = Directory(scratch / "authority")
    authority = release.place(held)[2]
    release.publish(held, release.Contents({WINDOWS: bound}, managers, {WINDOWS: installed}, {}), bucket, lambda url: bucket.get(url.removeprefix(f"{authority}/")))
    return managers / "manage.ps1"


def reported(path):
    return subprocess.run([str(path), "--version"], capture_output=True, text=True, check=True).stdout.strip()


def matching(seated, entry):
    return entry.is_file() and seated.read_bytes() == entry.read_bytes()


def observed(seat):
    files = sorted(path.relative_to(seat).as_posix() for path in seat.rglob("*") if path.is_file())
    versions = {name: reported(seat / name) for name in files if name.startswith("bin/")}
    copies = {name: matching(seat / name, seat / "bin" / Path(name).name) for name in files if name.endswith(".exe") and not name.startswith("bin/")}
    return {"files": files, "versions": versions, "copies": copies}


def expected(state, installed):
    if state in ("", "root"):
        return {"files": ["root/.demo-manager"] if state else [], "versions": {}, "copies": {}}
    seated = [f"root/{state}/{name}.exe" for name in installed]
    files = sorted([f"bin/{name}.exe" for name in installed] + ["root/.demo-manager", f"root/{state}/.demo-manager"] + seated)
    return {"files": files, "versions": {f"bin/{name}.exe": f"{name} {state}" for name in installed}, "copies": dict.fromkeys(seated, True)}


def invoked(shell, script, argv):
    environment = os.environ.copy()
    if shell == "powershell":
        environment.pop("PSMODULEPATH", None)
    done = subprocess.run([shell, *INVOKED, str(script), *argv], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=environment)
    print(done.stdout, file=sys.stderr, end="")
    if done.returncode != 0:
        raise Refusal(f"{shell} {script.name} {' '.join(argv)} exited {done.returncode}")
    return done.stdout


def repaired(shell, script, seat, url):
    binary = seat / "root/v1.0.0/demo.exe"
    entry = seat / "bin/demo.exe"
    selected = binary.read_bytes()
    drifted = selected + b"local installation drift"
    binary.write_bytes(drifted)
    entry.write_bytes(drifted)
    argv = ["install", "--public-url", url, "--install-root", str(seat / "root"), "--bin-dir", str(seat / "bin")]
    output = invoked(shell, script, argv)
    if binary.read_bytes() != selected or entry.read_bytes() != selected:
        raise Refusal("owned same-version repair did not restore selected bytes")
    for label, body in (("installed", drifted), ("selected", selected)):
        if f"{label} sha256={hashlib.sha256(body).hexdigest()}" not in output:
            raise Refusal(f"owned same-version repair did not report {label} digest")
    protected(shell, script, seat, url)


def protected(shell, script, seat, url):
    binary = seat / "root/v1.0.0/demo.exe"
    entry = seat / "bin/demo.exe"
    selected = binary.read_bytes()
    extra = binary.parent / ".valuable"
    argv = ["install", "--public-url", url, "--install-root", str(seat / "root"), "--bin-dir", str(seat / "bin")]
    extra.write_bytes(b"protected")
    binary.write_bytes(selected + b"local drift")
    entry.write_bytes(binary.read_bytes())
    refused(shell, script, argv)
    if binary.read_bytes() != selected + b"local drift" or extra.read_bytes() != b"protected":
        raise Refusal("unexpected version seat content was overwritten")
    extra.unlink()
    binary.write_bytes(selected)
    entry.write_bytes(b"unowned")
    refused(shell, script, argv)
    if entry.read_bytes() != b"unowned":
        raise Refusal("unowned entrypoint was overwritten")
    entry.write_bytes(selected)
    marker = binary.parent / ".demo-manager"
    owned = marker.read_bytes()
    marker.write_bytes(b"foreign")
    refused(shell, script, argv)
    if binary.read_bytes() != selected or marker.read_bytes() != b"foreign":
        raise Refusal("unowned version seat was overwritten")
    marker.write_bytes(owned)


def refused(shell, script, argv):
    try:
        invoked(shell, script, argv)
    except Refusal:
        return
    raise Refusal("manager accepted protected installation content")


def running(shell, managers, installed, url):
    with tempfile.TemporaryDirectory(prefix="wharf-manager-running-") as directory:
        seat = Path(directory)
        argv = ["--public-url", url, "--install-root", str(seat / "root"), "--bin-dir", str(seat / "bin")]
        invoked(shell, managers[MARKERS[0]], ["install", *argv])
        entry = seat / "bin/demo.exe"
        binary = seat / "root/v1.0.0/demo.exe"
        if reported(entry) != "demo v1.0.0":
            raise Refusal("unexpected initial entrypoint")
        with subprocess.Popen([str(entry), "--hold"]) as child, subprocess.Popen([str(binary), "--hold"]) as seated:
            try:
                output = invoked(shell, managers[MARKERS[0]], ["update", "--version", MARKERS[1], *argv])
                if reported(entry) != "demo v1.1.0" or child.poll() is not None or seated.poll() is not None:
                    raise Refusal("live upgrade failed to preserve both running processes")
                retired = list(entry.parent.glob(".demo-old-*.exe"))
                if len(retired) != 1 or not matching(binary, retired[0]):
                    raise Refusal("running executable was not retained under its retired name")
                if "deferred locked" not in output or not (binary.parent / ".demo-manager").is_file():
                    raise Refusal("locked version seat did not retain its ownership marker")
            finally:
                child.terminate()
                seated.terminate()
        invoked(shell, managers[MARKERS[1]], ["install", *argv])
        found, wanted = observed(seat), expected(MARKERS[1], installed)
        if found != wanted:
            raise Refusal(f"after retired executable cleanup: found {json.dumps(found)}, expected {json.dumps(wanted)}")
        redirected(shell, managers[MARKERS[1]], seat, argv)


def redirected(shell, script, seat, argv):
    entry = seat / "bin/demo.exe"
    selected = entry.read_bytes()
    outside = seat / "outside"
    outside.mkdir()
    entry.unlink()
    subprocess.run(["cmd", "/c", "mklink", "/J", str(entry), str(outside)], check=True, capture_output=True)
    try:
        refused(shell, script, ["install", *argv])
        if not outside.is_dir():
            raise Refusal("redirected entrypoint target was overwritten")
    finally:
        entry.rmdir()
        entry.write_bytes(selected)


def stepped(shell, managers, installed, url):
    with tempfile.TemporaryDirectory(prefix="wharf-manager-seat-") as directory:
        seat = Path(directory)
        held = []
        for command, manager, marker, state in STEPS:
            pinned = ["--version", marker] if marker else []
            invoked(shell, managers[manager], [command, "--public-url", url, *pinned, "--install-root", str(seat / "root"), "--bin-dir", str(seat / "bin")])
            found, wanted = observed(seat), expected(state, installed)
            if found != wanted:
                raise Refusal(f"after {command} through the {manager} manager: found {json.dumps(found)}, expected {json.dumps(wanted)}")
            held.append({"command": command, "manager": manager, "files": found["files"]})
            if len(held) == 1:
                repaired(shell, managers[manager], seat, url)
        return held


def defaults(shell, script, scope):
    query = "@{machine=[Environment]::GetFolderPath('ProgramFiles');local=[Environment]::GetFolderPath('LocalApplicationData');user=[Environment]::GetFolderPath('UserProfile')} | ConvertTo-Json -Compress"
    done = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command", query], capture_output=True, text=True, check=True)
    folders = json.loads(done.stdout)
    base = Path(folders["machine"]) / "Demo"
    root = base / "versions" if scope == "machine" else Path(folders["local"]) / "demo"
    binary = base / "bin" if scope == "machine" else Path(folders["user"]) / ".local" / "bin"
    output = invoked(shell, script, ["--help"])
    for line in (f"Scope: {scope}", f"Default install root: {root}", f"Default bin directory: {binary}"):
        if line not in output:
            raise Refusal(f"manager help does not report {line}")


def windows(held):
    if shutil.which(held["shell"]) is None:
        raise Refusal(f"{held['shell']} is not on this machine")
    cases = []
    for scope in ("user", "machine"):
        with tempfile.TemporaryDirectory(prefix="wharf-manager-") as directory:
            scratch = Path(directory)
            built, installed = declared(scratch, scope)
            managers = {marker: published(scratch, marker, (built, installed)) for marker in MARKERS}
            managers[release.CANONICAL] = managers[MARKERS[-1]].parent / release.CANONICAL / "manage.ps1"
            defaults(held["shell"], managers[release.CANONICAL], scope)
            authority = release.place(release.Release(REPOSITORY, "", "", ""))[2]
            with mirror.served(scratch / "authority", authority) as url:
                steps = stepped(held["shell"], managers, installed, url)
                running(held["shell"], managers, installed, url)
            cases.append({"scope": scope, "built": built, "installed": installed, "steps": steps})
    return {"action": "manager.windows", "shell": held["shell"], "cases": cases}


def domain(held):
    found = toolchain.resolve()
    return parameters.answer({"domain": toolchain.encoded(found), "rust": found["rust.version"]})


def staging(held):
    return exercise.case(held["source"], held["marker"], "staging", json.loads(held["domain"]))


def lease(held):
    return exercise.case(held["source"], held["marker"], "lease", json.loads(held["domain"]))


def libraries(held):
    return library.case(held)


def suite(held):
    selected = resources.read_json("manager/suite.json")
    cases = unittest.defaultTestLoader.loadTestsFromNames(selected)
    result = unittest.TextTestRunner(verbosity=2).run(cases)
    if not result.testsRun or not result.wasSuccessful():
        raise Refusal("the native Cargo suite rehearsal failed")
    return {"action": "manager.suite", "platform": sys.platform, "tests": result.testsRun, "skipped": len(result.skipped)}


ACTIONS = {"windows": (windows, ["shell"]), "domain": (domain, []), "staging": (staging, ["source", "marker", "domain"]), "lease": (lease, ["source", "marker", "domain"]), "suite": (suite, []), "library": (libraries, ["source", "marker", "repository", "domain"])}


def main(argv=None):
    given = sys.argv[1:] if argv is None else argv
    try:
        action, rest = parameters.acted("manager", ACTIONS, given)
        handler, names = ACTIONS[action]
        values, origins = parameters.resolve(action, names, rest)
        print("\n".join(parameters.report(values, origins)), file=sys.stderr)
        result = handler(values)
    except Refusal as refusal:
        print(f"manager: refused: {refusal}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
