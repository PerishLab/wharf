import contextlib
import io
import json
import unittest
from unittest import mock

from lib.process.promotion import operation, reader
from lib.refusal import Refusal
from tests.promotion.world import World


DIGEST = "ab" * 32
PREFIX = f"public material scene object [request sha256:{DIGEST}]: "
SECRET = "ghp_private https://private.invalid/\n::warning::private"


def report(state, reason):
    return {"schema": "plumb.windtun.qualification/v1", "subject": {"repository": "PerishLab/demo", "marker": "v1.2.3-rc.1"}, "state": state, "qualified": state == "qualified", "platform": "linux-x86_64", "association": None, "promotion": False, "evidence": None, "reason": reason}


class Diagnostics(unittest.TestCase):
    def setUp(self):
        self.stream = io.StringIO()
        self.enterContext(contextlib.redirect_stderr(self.stream))

    def events(self):
        output = self.stream.getvalue()
        for value in ("ghp_private", "private.invalid", "::warning::", "PerishLab/demo", "v1.2.3-rc.1"):
            self.assertNotIn(value, output)
        return [json.loads(line) for line in output.splitlines()]

    def world(self):
        world = World()
        self.addCleanup(world.close)
        check = reader.check
        self.enterContext(world.wired())
        self.enterContext(mock.patch.object(reader, "check", check))
        self.enterContext(mock.patch.object(reader, "identity", return_value=world.qualified["reader"]))
        return world

    def test_complete(self):
        world = self.world()
        success = dict(report("qualified", None), evidence=world.qualified["report"]["evidence"])
        with mock.patch.object(reader, "capture", return_value=(0, success)), mock.patch.object(reader.time, "monotonic_ns", side_effect=[i * 2000000 for i in range(12)]):
            answer = operation.prepare(world.held)
            restored = operation.read(dict(world.held, digest=answer["evidence"]["key"]))
        self.assertEqual(restored["state"], "prepared")
        events = self.events()
        self.assertEqual([e["phase"] for e in events], ["prepare"] * 3 + ["read"] * 3)
        self.assertEqual([e["checks"] for e in events], [1, 2, 2] * 2)
        self.assertEqual([e["action"] for e in events], ["qualification", "qualification", "stage"] * 2)
        self.assertEqual([e["result"] for e in events], ["qualified", "qualified", "prepared"] * 2)
        self.assertEqual([e["elapsed_ms"] for e in events], [2, 2, 10] * 2)

    def test_refused(self):
        world = self.world()
        with mock.patch.object(reader, "capture", return_value=(2, report("refused", SECRET))):
            answer = operation.prepare(world.held)
            restored = operation.read(dict(world.held, digest=answer["evidence"]["key"]))
        self.assertEqual(restored["state"], "refused")
        self.assertEqual([(e["result"], e["checks"]) for e in self.events()], [("refused", 1), ("refused", 1), ("refused", 0)])

    def test_unknown_read(self):
        world = self.world()
        success = dict(report("qualified", None), evidence=world.qualified["report"]["evidence"])
        failure = report("unknown", PREFIX + "request failed (HTTP 503)")
        with mock.patch.object(reader, "capture", side_effect=[(0, success)] * 3 + [(3, failure)]):
            answer = operation.prepare(world.held)
            with self.assertRaisesRegex(OSError, "current qualification is unknown"):
                operation.read(dict(world.held, digest=answer["evidence"]["key"]))
        check, stage = self.events()[-2:]
        self.assertEqual((check["category"], check["request_sha256"], check["checks"]), ("http", DIGEST, 2))
        self.assertEqual((check["result"], stage["result"]), ("unknown", "unknown"))

    def test_exception(self):
        world = self.world()
        failure = RuntimeError(SECRET)
        with mock.patch.object(reader, "identity", side_effect=failure), self.assertRaises(RuntimeError) as caught:
            operation.prepare(world.held)
        self.assertIs(caught.exception, failure)
        self.assertEqual([e["result"] for e in self.events()], ["exception", "exception"])
        self.assertIsNone(reader.CURRENT.get())

    def test_reasons(self):
        metadata = f"GitHub metadata [request sha256:{DIGEST}]: GitHub request Unknown (Network); HTTP status None; request None; retry-after None"
        valid = PREFIX + "body read failed (time budget exceeded)"
        invalid = [valid + SECRET, valid + "\n", PREFIX + SECRET, valid.replace(DIGEST, DIGEST.upper()), metadata + SECRET, {"token": SECRET}, [SECRET], None]
        with mock.patch.object(reader, "identity", return_value={}):
            for reason in [metadata, valid, *invalid]:
                with mock.patch.object(reader, "capture", return_value=(3, report("unknown", reason))), self.assertRaises(OSError):
                    reader.check("PerishLab/demo", "v1.2.3-rc.1")
            with mock.patch.object(reader, "capture", return_value=(3, {SECRET: valid})), self.assertRaises(Refusal):
                reader.check("PerishLab/demo", "v1.2.3-rc.1")
        events = self.events()
        self.assertEqual([e["category"] for e in events], ["network", "timeout"] + ["unclassified"] * len(invalid) + [None])
        self.assertEqual([e["request_sha256"] for e in events], [DIGEST] * 2 + [None] * (len(invalid) + 1))
