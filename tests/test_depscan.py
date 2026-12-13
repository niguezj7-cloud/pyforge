import tempfile
import unittest
from pathlib import Path

from pyforge import depscan


class DepScanTest(unittest.TestCase):
    def test_finds_requirements_without_false_ones(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "tools").mkdir()
            (root / "tools" / "requests.py").write_text("")
            (root / "tools" / "run.py").write_text("import requests, helper\n")
            (root / "tools" / "helper.py").write_text("")
            (root / "main.py").write_text(
                "import requests, java\nimport importlib\nimportlib.import_module('docx')\n"
                "from google import genai\n")
            files = [(p.relative_to(root).as_posix(), p) for p in root.rglob("*.py")]
            self.assertEqual(depscan.third_party(files), ["google-genai", "python-docx", "requests"])
            (root / "extra.txt").write_text("Pillow==10.0\n")
            lines = depscan.requirements_lines("-r extra.txt\n", root)
            self.assertEqual(depscan.merge(["pillow"], lines), ["Pillow==10.0"])


if __name__ == "__main__":
    unittest.main()
