"""The groups that GitHub runs at the same time: together they are all tests, each once."""

import re
import unittest
from pathlib import Path

from tests import group

ROOT = Path(__file__).parent.parent


class GroupTest(unittest.TestCase):
    def test_every_file_once(self):
        for of in (1, 2, 8, 500):
            parts = group.groups(of)
            self.assertEqual((len(parts), sorted(n for part in parts for n in part)), (of, group.files()))

    def test_the_same_files_as_discover(self):
        found = sorted(str(p.relative_to(ROOT / "tests")) for p in (ROOT / "tests").rglob("test*.py"))
        self.assertEqual(found, [f"{n}.py" for n in group.files()])  # one in a folder would be left out

    def test_the_workflow_runs_every_group(self):
        text = (ROOT / ".github/workflows/image.yml").read_text()
        numbers = [int(n) for n in re.search(r"group: \[([\d, ]+)\]", text)[1].split(",")]
        of = int(re.search(r"python -m tests\.group \$\{\{ matrix\.group \}\} (\d+)", text)[1])
        self.assertEqual(numbers, list(range(1, of + 1)))
        self.assertIn("needs: test", text)  # no image unless every group passed


if __name__ == "__main__":
    unittest.main()
