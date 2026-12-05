import hashlib
import io
import json
import tarfile
import urllib.error
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

from lib.package.simplex.spec import LIMIT, TARGETS, TIMEOUT, valid_digest, valid_url
from lib.refusal import Refusal


class BlockedRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        code = args[2] if len(args) > 2 else 300
        raise Refusal(f"seed fetch refuses HTTP redirect ({code})")


def fetch(url):
    if not valid_url(url):
        raise Refusal(f"seed URL {url!r} must be a valid https URL")
    opener = urllib.request.build_opener(BlockedRedirect())
    request = urllib.request.Request(url, headers={"User-Agent": "wharf-simplex-seed"})
    try:
        with opener.open(request, timeout=TIMEOUT) as response:
            body = response.read(LIMIT + 1)
    except Refusal:
        raise
    except (urllib.error.URLError, OSError, TimeoutError, ValueError) as error:
        raise Refusal(f"seed fetch failed for {url}: {error}") from error
    if not body or len(body) > LIMIT:
        raise Refusal(f"seed download for {url} is empty or exceeds size bounds")
    return body


def safe_member(name):
    if not name or "\\" in name or name.startswith("/"):
        raise Refusal(f"seed archive member {name!r} has an unsafe path")
    parts = PurePosixPath(name).parts
    if not parts or any(part in ("..", "/") for part in parts):
        raise Refusal(f"seed archive member {name!r} traverses outside root")
    return parts[-1]


def tar_member(archive, member, executable):
    leaf = safe_member(member.name)
    if member.issym() or member.islnk() or member.isdev():
        raise Refusal(f"seed tarball contains unsupported link or device {member.name!r}")
    if not member.isfile() or leaf != executable:
        return None
    if not 0 < member.size <= LIMIT:
        raise Refusal(f"seed executable {member.name!r} exceeds size bounds")
    return archive.extractfile(member).read()


def from_tar(raw, executable):
    try:
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as archive:
            matched = [body for member in archive.getmembers() if (body := tar_member(archive, member, executable)) is not None]
    except (tarfile.TarError, OSError, EOFError) as error:
        raise Refusal(f"seed tarball is invalid: {error}") from error
    if len(matched) != 1:
        raise Refusal(f"seed tarball must contain exactly one {executable}, found {len(matched)}")
    return matched[0]


def zip_member(archive, entry, executable):
    leaf = safe_member(entry.filename)
    if ((entry.external_attr >> 16) & 0o170000) == 0o120000:
        raise Refusal(f"seed zip contains symlink {entry.filename!r}")
    if entry.is_dir() or leaf != executable:
        return None
    if not 0 < entry.file_size <= LIMIT:
        raise Refusal(f"seed executable {entry.filename!r} exceeds size bounds")
    return archive.read(entry)


def from_zip(raw, executable):
    try:
        with zipfile.ZipFile(io.BytesIO(raw), "r") as archive:
            matched = [body for entry in archive.infolist() if (body := zip_member(archive, entry, executable)) is not None]
    except (zipfile.BadZipFile, OSError, EOFError) as error:
        raise Refusal(f"seed zip is invalid: {error}") from error
    if len(matched) != 1:
        raise Refusal(f"seed zip must contain exactly one {executable}, found {len(matched)}")
    return matched[0]


def extract(raw, url, executable, destination):
    if url.endswith((".tar.gz", ".tgz")):
        body = from_tar(raw, executable)
    elif url.endswith(".zip"):
        body = from_zip(raw, executable)
    else:
        body = raw
    if not 0 < len(body) <= LIMIT:
        raise Refusal("seed executable is empty or exceeds size bounds")
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    target = destination / executable
    target.write_bytes(body)
    target.chmod(0o755)
    return target, hashlib.sha256(body).hexdigest()


def resolved_url(authority, entry, label):
    if not isinstance(entry, dict) or not valid_digest(entry.get("sha256")):
        raise Refusal(f"{label} lacks a valid sha256 digest")
    base = authority.rstrip("/")
    if isinstance(entry.get("path"), str):
        safe_member(entry["path"])
        url = f"{base}/{entry['path'].lstrip('/')}"
    elif isinstance(entry.get("url"), str):
        url = entry["url"]
    else:
        raise Refusal(f"{label} lacks a valid path or url")
    if not valid_url(url) or not url.startswith(base + "/"):
        raise Refusal(f"{label} URL {url!r} escapes authority {base!r}")
    return url, entry["sha256"]


def verified(url, expected, reader):
    raw = reader(url)
    actual = hashlib.sha256(raw).hexdigest()
    if actual != expected:
        raise Refusal(f"seed digest mismatch for {url}: expected {expected}, got {actual}")
    return raw, actual


def parse_json(raw, label):
    try:
        document = json.loads(raw)
    except (ValueError, UnicodeError) as error:
        raise Refusal(f"{label} is not valid JSON") from error
    if not isinstance(document, dict):
        raise Refusal(f"{label} must be a JSON object")
    return document


def channel_archive(spec, profile, reader):
    authority = spec["authority"].rstrip("/")
    channel_doc = parse_json(reader(f"{authority}/v1/channels/{spec['channel']}.json"), "seed channel pointer")
    seal_url, seal_sha = resolved_url(authority, channel_doc.get("seal"), "seed channel seal")
    seal_raw, _ = verified(seal_url, seal_sha, reader)
    seal_doc = parse_json(seal_raw, "seed seal")
    artifacts = seal_doc.get("artifacts")
    if not isinstance(artifacts, dict) or profile["key"] not in artifacts:
        raise Refusal(f"seed seal lacks artifact {profile['key']!r}")
    url, expected_sha = resolved_url(authority, artifacts[profile["key"]], f"seed artifact {profile['key']}")
    raw, archive_sha = verified(url, expected_sha, reader)
    return url, raw, archive_sha


def acquire(spec, target, destination, reader=fetch):
    if target not in TARGETS:
        raise Refusal(f"Simplex seed target {target!r} is unsupported")
    profile = TARGETS[target]
    mode = spec.get("mode")
    if mode == "pinned":
        url = spec["url"]
        raw, archive_sha = verified(url, spec["digest"], reader)
    elif mode == "channel":
        url, raw, archive_sha = channel_archive(spec, profile, reader)
    else:
        raise Refusal(f"unsupported Simplex seed mode {mode!r}")
    driver, driver_sha = extract(raw, url, profile["executable"], destination)
    return driver, {"mode": mode, "url": url, "archive_sha256": archive_sha, "driver_sha256": driver_sha}
