"""The Unraid template and compose.yaml only have what Docker itself needs. Every other setting is on the web page: one there too would do nothing after the first start."""

import re
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

import yaml

from companion.options import BY_KEY

ROOT = Path(__file__).resolve().parents[1]


class DockerFilesTest(unittest.TestCase):
    def test_the_unraid_template(self):
        fields = {c.get("Target") for c in ET.parse(ROOT / "unraid" / "mealie-companion.xml").getroot().iter("Config")}
        self.assertEqual(fields, {"9926", "/data", "PUID", "PGID"})

    def test_compose_needs_no_other_file(self):
        service = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))["services"]["mealie-companion"]
        self.assertEqual(set(service["environment"]), {"TZ", "PUID", "PGID"})
        self.assertFalse({"env_file", "build"} & set(service))
        self.assertEqual(service["volumes"], ["./data:/data"])

    def test_the_names_in_the_env_file_exist(self):
        names = re.findall(r"^# ([A-Z_]+)=", (ROOT / "env.example").read_text(encoding="utf-8"), re.M)
        self.assertTrue(names)
        self.assertLessEqual(set(names), {*BY_KEY, "MEALIE_TOKEN_FILE"})


if __name__ == "__main__":
    unittest.main()
