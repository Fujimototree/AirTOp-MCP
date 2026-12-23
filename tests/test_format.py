from pathlib import Path
import json
import sys
import unittest
import tempfile

PACKAGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE))
from core import Bridge, Table, decode_atomic, split_fields


class FormatTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="airtop-format-")
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.config = self.directory / "test.json"
        self.config.write_text(json.dumps({"installations": {}}), encoding="utf-8")

    def fixture(self):
        path = self.directory / "Airport.csv"
        path.write_text("#Header:airport-version1.0\n#ICAOID Name List\n#LineCount=1\nAP1;Original;A\\;B\\,C\n", encoding="utf-8")
        return path

    def test_nested_separator_is_not_a_top_level_column(self):
        self.assertEqual(split_fields(r"A;B\;C;D"), ["A", r"B\;C", "D"])
        self.assertEqual(split_fields(r"A;B\\;C"), ["A", r"B\\", "C"])

    def test_edit_preserves_unrelated_compound_fields(self):
        path = self.fixture()
        table = Table(path)
        table.upsert("ICAOID", "AP1", {"Name": "测试;name,with\\slashes"})
        table.save()
        result = Table(path)
        self.assertEqual(len(result.rows), 1)
        self.assertEqual(decode_atomic(result.rows[0][1]), "测试;name,with\\slashes")
        self.assertEqual(result.rows[0][2], r"A\;B\,C")

    def test_unknown_field_is_rejected_without_saving(self):
        path = self.fixture()
        original = path.read_bytes()
        with self.assertRaises(ValueError):
            Table(path).upsert("ICAOID", "AP1", {"Unsupported": "x"})
        self.assertEqual(path.read_bytes(), original)

    def test_same_identifier_is_updated_not_duplicated(self):
        path = self.fixture()
        table = Table(path)
        table.upsert("ICAOID", "AP1", {"Name": "One"})
        table.upsert("ICAOID", "AP1", {"Name": "Two"})
        table.save()
        self.assertEqual(len(Table(path).rows), 1)
        self.assertEqual(Table(path).rows[0][1], "Two")

    def test_path_traversal_is_rejected(self):
        bridge = Bridge(self.config)
        with self.assertRaises(ValueError):
            bridge.project_dir("../outside")

    def test_minute_and_second_validation(self):
        bridge = Bridge(self.config)
        for step in ["00:00:00", "00:99:00", "00:00:61"]:
            with self.assertRaisesRegex(ValueError, "nonzero HH:MM:SS"):
                bridge.configure_airport_name_watch("invalid-project", step)


if __name__ == "__main__":
    unittest.main(verbosity=2)
