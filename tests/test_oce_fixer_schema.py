#!/usr/bin/env python3
import json
from pathlib import Path
import unittest
import jsonschema

SCHEMA = json.loads((Path(__file__).resolve().parents[1] / '.fullsend/schemas/oce-fixer-result.schema.json').read_text())


class FixerSchemaTests(unittest.TestCase):
    def test_script_can_propose_patch(self):
        jsonschema.validate({'cause': 'script', 'summary': 'why', 'fix': 'change', 'patch': 'diff'}, SCHEMA)

    def test_non_script_must_not_propose_patch_or_fix(self):
        for cause in ('environment', 'upstream', 'unknown'):
            with self.subTest(cause=cause):
                jsonschema.validate({'cause': cause, 'summary': 'why', 'fix': '', 'patch': ''}, SCHEMA)
                with self.assertRaises(jsonschema.ValidationError):
                    jsonschema.validate({'cause': cause, 'summary': 'why', 'fix': '', 'patch': 'diff'}, SCHEMA)


if __name__ == '__main__':
    unittest.main()
