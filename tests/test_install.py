"""The build helper in install/ must stay in step with build.ps1 and main.VERSION."""
import importlib.util
import re
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "install" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class BuildCommand(unittest.TestCase):
    def setUp(self):
        self.exe = load("install_exe")

    def windows(self, console=False):
        self.exe.has = lambda module: True
        self.exe.os = types.SimpleNamespace(name="nt", pathsep=";")
        return self.exe.build_command(console)

    def test_version_is_read_from_main(self):
        main = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertEqual(self.exe.version(), re.search(r'^VERSION = "([^"]+)"', main, re.M).group(1))

    def test_console_switch(self):
        self.assertIn("--windowed", self.windows())
        self.assertNotIn("--console", self.windows())
        self.assertIn("--console", self.windows(console=True))
        self.assertNotIn("--windowed", self.windows(console=True))

    @staticmethod
    def pairs(tokens):
        """(option, value) for every option, value "" for switches such as --onefile."""
        out, i = set(), 0
        while i < len(tokens):
            if tokens[i].startswith("--"):
                nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
                if nxt and not nxt.startswith("--") and not nxt.endswith(".py"):
                    out.add((tokens[i], nxt.replace(";", ":")))
                    i += 1
                else:
                    out.add((tokens[i], ""))
            i += 1
        return out

    def test_same_options_as_build_ps1(self):
        script = (ROOT / "build.ps1").read_text(encoding="utf-8")
        line = next(l for l in script.splitlines() if l.startswith("pyinstaller"))
        expected = self.pairs([t.strip('"') for t in re.findall(r'"[^"]*"|\S+', line)])
        command = self.windows()
        self.assertEqual(self.pairs(command), expected)
        self.assertEqual(command[-1], "main.py")

    def test_add_data_uses_the_platform_separator_and_python_runs_pyinstaller(self):
        command = self.windows()
        self.assertEqual(command[command.index("--add-data") + 1], "assets;assets")
        self.assertEqual(command[1:3], ["-m", "PyInstaller"])

    def test_ocr_packages_are_optional(self):
        self.windows()
        self.exe.has = lambda module: module != "winrt"
        self.assertNotIn("winrt", self.exe.build_command(False))


class Requirements(unittest.TestCase):
    def test_requirements_cover_everything_install_exe_needs(self):
        text = (ROOT / "requirements.txt").read_text(encoding="utf-8").lower()
        for package in ("customtkinter", "mss", "pynput", "pillow", "pyinstaller"):
            self.assertIn(package, text)

    def test_venv_python_path(self):
        module = load("install_requirement")
        self.assertTrue(str(module.venv_python(Path("env"))).replace("\\", "/").endswith(("Scripts/python.exe", "bin/python")))


if __name__ == "__main__":
    unittest.main()
