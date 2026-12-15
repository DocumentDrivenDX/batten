"""The guide's agent alias example runs as written, given the host objects it names."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GUIDE = ROOT / "docs/helix/guide/developer/ai-model.md"
HOST = """
from tether.models.testing import ScriptedModel

class Observations:
    async def capture(self, *frame): pass

async def guard(operation): return True

port, observations = ScriptedModel([]), Observations()
"""


def test_the_agent_alias_example_runs(tmp_path: Path) -> None:
    blocks = re.findall(r"```python\n(.*?)```", GUIDE.read_text(), re.S)
    (example,) = [b for b in blocks if "AliasModel(" in b]
    script = tmp_path / "example.py"
    script.write_text(HOST + example + "\nassert model.provider == 'batten'\n")
    ran = subprocess.run(
        [sys.executable, str(script)], capture_output=True, text=True, check=False
    )
    assert ran.returncode == 0, ran.stderr
