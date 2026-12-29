"""The emulator lab reinstalls an app, so it must never touch a phone."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

LAB = Path(__file__).parents[1] / "examples" / "android-message487" / "emulator_lab.py"


@pytest.mark.parametrize("serial", ["R58M12ABCDE", "192.168.1.20:5555", "emulator-5554 -d"])
def test_lab_refuses_anything_that_is_not_an_emulator(serial: str) -> None:
    done = subprocess.run(
        [sys.executable, str(LAB), "--apk", "unused.apk", "--serial", serial],
        capture_output=True,
        encoding="utf-8",
        env={"PATH": "", "SYSTEMROOT": "C:\\Windows"},  # no adb: refusing must come first
    )

    assert done.returncode == 1
    assert done.stderr == "Only an emulator serial such as emulator-5584 is accepted.\n"
