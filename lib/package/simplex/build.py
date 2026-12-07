import hashlib
import json
import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from lib.identity import pe
from lib.package.simplex import lemma, seed
from lib.package.simplex.spec import TARGETS
from lib.process import stream
from lib.refusal import Refusal


@dataclass(frozen=True)
class Build:
    source: Path
    product: str
    names: tuple
    target: str
    output: Path

    @property
    def suffix(self):
        return ".exe" if "windows" in self.target else ""

    def artifact(self, name):
        return f"{name}-{self.target}{self.suffix}"


@dataclass(frozen=True)
class Tools:
    stream: object = stream
    acquire: object = seed.acquire


def environment(request):
    prefix = request.product.upper().replace("-", "_")
    env = dict(os.environ)
    env[f"{prefix}_BUILD_TARGET"] = request.target
    env[f"{prefix}_BUILD_CHANNEL"] = "unbound"
    env[f"{prefix}_BUILD_COMMIT"] = ""
    return env


def compile_one(runner, compiler, entry, target_args):
    sx_target, out_path, workspace, env = target_args
    runner([str(compiler), "build", entry, "--target", sx_target, "-o", str(out_path)], workspace, env)
    if not out_path.is_file():
        raise Refusal(f"Simplex compiler did not produce expected output {out_path.name}")
    return out_path


def compile_stage(runner, compiler, request, stage_args):
    sx_target, stage_dir, workspace, env = stage_args
    stage_dir.mkdir(parents=True, exist_ok=True)
    for name in request.names:
        out_path = stage_dir / f"{name}{request.suffix}"
        compile_one(runner, compiler, name, (sx_target, out_path, workspace, env))


def build(request, spec, tools=Tools()):
    output = Path(request.output)
    if output.exists():
        raise Refusal(f"output {output} already exists")
    if request.target not in TARGETS:
        raise Refusal(f"Simplex target {request.target!r} is unsupported")
    if not request.names:
        raise Refusal("a Simplex build names at least one executable")
    sx_target = TARGETS[request.target]["simplex"]
    env = environment(request)
    with tempfile.TemporaryDirectory(prefix="wharf-simplex-") as scratch:
        root = Path(scratch)
        workspace = root / "source"
        shutil.copytree(Path(request.source), workspace, symlinks=False, ignore=shutil.ignore_patterns(".git"))
        lemma.hydrate(workspace, root / "home")
        env = dict(env, SIMPLEX_HOME=str(root / "home"))
        driver, driver_facts = tools.acquire(spec["seed"], request.target, root / "seed")
        stage1 = root / "stage1"
        if spec["bootstrap"]:
            sxc = compile_one(tools.stream, driver, "lemmas/cli/process.sx", (sx_target, root / f"sxc{request.suffix}", workspace, env))
            compile_stage(tools.stream, sxc, request, (sx_target, stage1, workspace, env))
            compiler = stage1 / f"simplex{request.suffix}"
            if not compiler.is_file():
                raise Refusal("Simplex bootstrap stage 1 did not produce simplex")
            stage2 = root / "stage2"
            compile_stage(tools.stream, compiler, request, (sx_target, stage2, workspace, env))
            for name in request.names:
                left = (stage1 / f"{name}{request.suffix}").read_bytes()
                right = (stage2 / f"{name}{request.suffix}").read_bytes()
                if left != right:
                    raise Refusal(f"Simplex bootstrap fixed-point mismatch for {name}")
            produced = stage2
        else:
            compile_stage(tools.stream, driver, request, (sx_target, stage1, workspace, env))
            produced = stage1
        output.mkdir(parents=True)
        files = {}
        for name in request.names:
            body = (produced / f"{name}{request.suffix}").read_bytes()
            named = request.artifact(name)
            target_file = output / named
            if "windows" in request.target:
                pe.reproducible(body)
            target_file.write_bytes(body)
            target_file.chmod(0o755)
            files[named] = {"size": len(body), "sha256": hashlib.sha256(body).hexdigest()}
    receipt = {
        "action": "ship.simplex",
        "binaries": list(request.names),
        "bootstrap": spec["bootstrap"],
        "driver": driver_facts,
        "files": files,
        "product": request.product,
        "target": request.target,
    }
    (output / "receipt.json").write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n")
    return receipt
