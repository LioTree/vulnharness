import json
import tempfile
import unittest
from pathlib import Path

from cli.condition import condition_id, read_condition
from cli.experiment import condition_id_v2, read_condition_v2


class ConditionBytesTest(unittest.TestCase):
    def test_golden_bytes_preserve_crlf_empty_and_missing_final_newline(self):
        cases = json.loads((Path(__file__).parent / 'fixtures' / 'condition-bytes.json').read_text())
        for case in cases:
            with self.subTest(schema=case['schema']), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                for name, value in case['files'].items(): (root / name).write_bytes(value.encode())
                reader, digest = (read_condition, condition_id) if case['schema'] == 'v1' else (read_condition_v2, condition_id_v2)
                self.assertEqual(reader(root), case['files'])
                self.assertEqual(digest(reader(root)), case['id'])
