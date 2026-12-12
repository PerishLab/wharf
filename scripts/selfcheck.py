import json
import sys

from lib import parameters as options
from lib.check import actions, commands, files, imports, parameters, source, structure, vocabulary
from lib.package.simplex import parcel
from lib.process import git
from lib.refusal import Refusal

CHECKS = (structure, source, imports, vocabulary, actions, commands, parameters)


def local(argv):
    evidence = dict(schema="wharf.simplex-parcel/v1", ok=False, stage="input", tool=parcel.identity())
    try:
        values, _ = options.resolve("simplex-parcel", ["reference", "source"], argv)
        parcel.inspect(values, evidence)
    except (Refusal, OSError, UnicodeError) as error:
        evidence["detail"] = str(error)
    print(json.dumps(evidence, sort_keys=True))
    return 0 if evidence["ok"] else 2


def usage():
    print("python3 -B -m scripts.selfcheck")
    print("python3 -B -m scripts.selfcheck simplex-parcel --reference scope/name/version/channel --source DIR")
    print("Read DIR/source.tar and DIR/seal.toml locally. Return JSON on stdout. No registry or publication.")
    return 0


def main(argv=()):
    if list(argv) in (["--help"], ["simplex-parcel", "--help"]):
        return usage()
    if argv and argv[0] == "simplex-parcel":
        return local(argv[1:])
    if argv:
        print("usage: python3 -B -m scripts.selfcheck [simplex-parcel --reference scope/name/version/channel --source DIR]", file=sys.stderr)
        return 2
    root = git(".", "rev-parse", "--show-toplevel")
    paths = files.listed(root)
    findings = [finding for check in CHECKS for finding in check.check(root, paths)]
    for finding in findings:
        print(finding)
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
