import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lib.content import implementation


class Implementation(unittest.TestCase):
    def test_digest_follows_lib_imports(self):
        held = implementation.digest("lib.cargo.build")
        self.assertIn("lib.cargo.build", held)
        self.assertIn("lib.cargo.toolchain", held)
        self.assertIn("lib.process", held)
        self.assertNotIn("lib.identity.smoke", held)

    def test_resourced_adds_resource_content(self):
        held = implementation.resourced(["lib.identity.bind"], ["identity/format.json"])
        self.assertIn("resource:identity/format.json", held)
        self.assertIn("lib.identity.region", held)


class Imports(unittest.TestCase):
    def setUp(self):
        implementation.parsed.cache_clear()
        self.addCleanup(implementation.parsed.cache_clear)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.entry = self.root / "entry.py"

    def test_identical_text_shares_one_parse_and_preserves_order(self):
        other = self.root / "other.py"
        text = "import first as f, second\nfrom lib import a, b\nimport first\n"
        expected = ["first", "second", "lib", "lib.a", "lib.b", "first"]
        with mock.patch.object(implementation.ast, "parse", wraps=implementation.ast.parse) as parse:
            for path in (self.entry, other):
                path.write_text(text)
                self.assertEqual(list(implementation.imported(path)), expected)
            parse.assert_called_once_with(text)

    def test_each_digest_resolves_current_files_and_hashes_their_bytes(self):
        child = self.root / "one.py"
        self.entry.write_text("import lib.one\n")
        with mock.patch.object(implementation, "package", return_value=self.root):
            self.assertEqual(set(implementation.digest("lib.entry")), {"lib.entry"})
            child.write_bytes(b"value = 1\n")
            first = implementation.digest("lib.entry")
            child.write_bytes(b"value = 1\r\n")
            second = implementation.digest("lib.entry")
            self.assertNotEqual(first["lib.one"], second["lib.one"])
            self.assertEqual(second["lib.one"], hashlib.sha256(child.read_bytes()).hexdigest())
            child.rename(self.root / "two.py")
            self.assertEqual(set(implementation.digest("lib.entry")), {"lib.entry"})
            self.entry.write_text("import lib.two\n")
            self.assertEqual(set(implementation.digest("lib.entry")), {"lib.entry", "lib.two"})

    def test_warm_imports_still_read_resources(self):
        self.entry.write_text("pass")
        with mock.patch.object(implementation, "package", return_value=self.root):
            with mock.patch.object(implementation.resources, "read_bytes", side_effect=[b"a", b"b"]):
                first = implementation.resourced(["lib.entry"], ["item"])
                second = implementation.resourced(["lib.entry"], ["item"])
        self.assertEqual(first["lib.entry"], second["lib.entry"])
        self.assertNotEqual(first["resource:item"], second["resource:item"])

    def test_failures_do_not_return_or_replace_a_success(self):
        self.entry.write_text("import before")
        self.assertEqual(list(implementation.imported(self.entry)), ["before"])
        self.entry.unlink()
        with self.assertRaises(FileNotFoundError):
            list(implementation.imported(self.entry))
        self.entry.write_text("import (")
        for _ in range(2):
            with self.assertRaises(SyntaxError):
                list(implementation.imported(self.entry))
        self.assertEqual(implementation.parsed.cache_info().currsize, 1)
        self.entry.write_text("import after")
        self.assertEqual(list(implementation.imported(self.entry)), ["after"])

    def test_limit_bypasses_large_text_and_evicts_old_entries(self):
        limit = implementation.SOURCE_LIMIT
        text = "import first".ljust(limit)
        self.entry.write_text(text)
        self.assertEqual(list(implementation.imported(self.entry)), ["first"])
        info = implementation.parsed.cache_info()
        self.assertEqual(info.currsize, 1)
        self.entry.write_text(text + " ")
        self.assertEqual(list(implementation.imported(self.entry)), ["first"])
        self.assertEqual(implementation.parsed.cache_info(), info)
        for index in range(info.maxsize):
            implementation.parsed(f"import name{index}")
        self.assertEqual(implementation.parsed.cache_info().currsize, info.maxsize)
        self.entry.write_text(text)
        self.assertEqual(list(implementation.imported(self.entry)), ["first"])
        self.assertEqual(implementation.parsed.cache_info().hits, 0)
