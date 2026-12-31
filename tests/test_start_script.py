"""Tests for start-aow4mm.sh using fake python3/uv shims.

No real venv is created and nothing is installed: every interpreter the
script can reach is a shell shim in a tempdir that logs its invocation
and exits with a scripted status.
"""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests import linux_only

ROOT = Path(__file__).resolve().parent.parent


def write_executable(path, text):
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


@linux_only
class StartScriptTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.dir = Path(scratch.name)
        self.app_dir = self.dir / "app"
        self.bin_dir = self.dir / "bin"
        self.app_dir.mkdir()
        self.bin_dir.mkdir()
        for name in ("start-aow4mm.sh", "requirements.txt", "pyproject.toml", "aow4mm.desktop"):
            shutil.copy(ROOT / name, self.app_dir / name)
        (self.app_dir / "app.py").write_text("# dummy\n", encoding="utf-8")
        self.log = self.dir / "calls.log"
        self.env = {
            **os.environ,
            "PATH": f"{self.bin_dir}:/usr/bin:/bin",
            "CALL_LOG": str(self.log),
        }
        # The host may have a real uv on PATH (it would leak through the
        # /usr/bin fallback and run real uv sync against the checkout).
        # Shim uv by default with a failing sync so the fallback paths
        # under test are deterministic; tests that exercise the uv path
        # call fake_uv() and overwrite this shim.
        self.fake_uv(sync_status=1)

    def run_script(self, *args, cwd=None):
        return subprocess.run(
            ["sh", str(self.app_dir / "start-aow4mm.sh"), *args],
            capture_output=True, text=True, env=self.env,
            cwd=cwd or self.dir, timeout=30)

    def calls(self):
        return self.log.read_text(encoding="utf-8") if self.log.exists() else ""

    def fake_python3(self, probe_status=1, venv_status=0):
        """python3 shim: probe (stdin script), -m venv, or app launch."""
        write_executable(self.bin_dir / "python3", f"""#!/bin/sh
echo "python3 $* cwd=$PWD" >> "$CALL_LOG"
case "$1" in
  -) cat >/dev/null; exit {probe_status} ;;
  -m)
    if [ "$2" = "venv" ]; then
      [ {venv_status} -eq 0 ] || exit {venv_status}
      mkdir -p "$3/bin"
      cp "$FAKE_VENV_PYTHON" "$3/bin/python"
      chmod +x "$3/bin/python"
      exit 0
    fi
    exit 1 ;;
  *) echo "SYSTEM-APP $*"; exit 0 ;;
esac
""")

    def fake_uv(self, sync_status=0):
        write_executable(self.bin_dir / "uv", f"""#!/bin/sh
echo "uv $* cwd=$PWD" >> "$CALL_LOG"
case "$1" in
  sync) exit {sync_status} ;;
  run) echo "UV-APP $*"; exit 0 ;;
  *) exit 1 ;;
esac
""")

    def fake_venv_python(self, check_statuses=(0,)):
        """Venv interpreter shim; venv_check exits cycle through statuses."""
        template = self.dir / "fake-venv-python"
        statuses = " ".join(str(s) for s in check_statuses)
        write_executable(template, f"""#!/bin/sh
echo "venv-python $* cwd=$PWD" >> "$CALL_LOG"
case "$1" in
  *venv_check.py)
    count_file="$CALL_LOG.check-count"
    count=$(cat "$count_file" 2>/dev/null || echo 0)
    count=$((count + 1)); echo "$count" > "$count_file"
    set -- {statuses}
    eval "status=\\${{$count:-$#}}"
    exit "$status" ;;
  -m) echo "VENV-PIP $*"; exit 0 ;;
  *) echo "VENV-APP $*"; exit 0 ;;
esac
""")
        self.env["FAKE_VENV_PYTHON"] = str(template)
        return template

    def install_venv(self, check_statuses=(0,)):
        template = self.fake_venv_python(check_statuses)
        venv_bin = self.app_dir / ".venv" / "bin"
        venv_bin.mkdir(parents=True)
        shutil.copy(template, venv_bin / "python")
        (venv_bin / "python").chmod(0o755)

    def test_system_pyside6_wins_and_forwards_args(self):
        self.fake_python3(probe_status=0)
        self.fake_uv()
        result = self.run_script("--smoke-test", "two words")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("SYSTEM-APP", result.stdout)
        self.assertIn("--smoke-test", result.stdout)
        self.assertIn("two words", result.stdout)
        self.assertNotIn("uv ", self.calls())
        # Script cds to its own directory before launching.
        self.assertIn(f"cwd={self.app_dir}", self.calls())

    def test_uv_fallback_when_system_probe_fails(self):
        self.fake_python3(probe_status=1)
        self.fake_uv(sync_status=0)
        result = self.run_script("--flag")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("UV-APP", result.stdout)
        self.assertIn("--flag", result.stdout)
        self.assertIn("uv sync", self.calls())
        self.assertIn("uv run --no-sync", self.calls())

    def test_venv_fallback_when_uv_sync_fails(self):
        self.fake_python3(probe_status=1)
        self.fake_uv(sync_status=1)
        self.install_venv(check_statuses=(0,))
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("VENV-APP", result.stdout)
        self.assertNotIn("VENV-PIP", result.stdout)

    def test_venv_created_and_pinned_install_on_mismatch(self):
        self.fake_python3(probe_status=1)
        self.fake_venv_python(check_statuses=(1, 0))
        result = self.run_script("arg1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("VENV-APP", result.stdout)
        self.assertIn("arg1", result.stdout)
        pip_lines = [line for line in result.stdout.splitlines() if "VENV-PIP" in line]
        install = [line for line in pip_lines if "install" in line]
        self.assertEqual(len(install), 1)
        self.assertIn("--only-binary=:all:", install[0])
        self.assertIn("requirements.txt", install[0])
        self.assertNotIn("break-system-packages", result.stdout + result.stderr)

    def test_unreadable_requirements_is_fatal_not_fallback(self):
        self.fake_python3(probe_status=2)
        self.fake_uv()
        result = self.run_script()
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("uv ", self.calls())

    def test_clear_error_when_nothing_works(self):
        self.fake_python3(probe_status=1, venv_status=1)
        result = self.run_script()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("could not create .venv", result.stderr)
        self.assertNotIn("break-system-packages", result.stderr)


class PackagingFileTests(unittest.TestCase):
    def test_pyproject_pin_matches_requirements(self):
        requirements = (ROOT / "requirements.txt").read_text(encoding="utf-8")
        pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn("PySide6-Essentials==6.12.1", requirements)
        self.assertIn("PySide6-Essentials==6.12.1", pyproject)
        self.assertIn('requires-python = ">=3.10"', pyproject)

    def test_desktop_entry(self):
        desktop = (ROOT / "aow4mm.desktop").read_text(encoding="utf-8")
        self.assertIn("Exec=start-aow4mm.sh", desktop)
        self.assertIn("Icon=aow4mm", desktop)
        self.assertTrue((ROOT / "ui" / "crest.svg").is_file())

    def test_script_never_touches_system_pip(self):
        script = (ROOT / "start-aow4mm.sh").read_text(encoding="utf-8")
        # The phrase may appear in explanatory comments, never as a flag
        # passed to pip.
        for line in script.splitlines():
            if "pip" in line and not line.lstrip().startswith("#"):
                self.assertNotIn("break-system-packages", line)


if __name__ == "__main__":
    unittest.main()
