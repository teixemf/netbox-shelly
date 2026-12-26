"""Cria um repositório Git de demonstração sem substituir dados existentes."""
import json
from pathlib import Path
import subprocess


root = Path(__file__).parent / "demo-repo"


def git(*args):
    subprocess.run(["git", "-C", str(root), *args], check=True, stdout=subprocess.DEVNULL)


if not root.exists():
    # O worker do contentor usa um UID diferente do utilizador local.
    import os

    os.umask(0o022)
    root.mkdir()
    git("init", "-b", "prd")
    git("config", "user.name", "NetBox Shelly Demo")
    git("config", "user.email", "demo@example.invalid")
    for version in ("1.0.0", "1.1.0"):
        (root / "shelly.json").write_text(json.dumps({"scripts": [
            {"name": "ha_watchdog", "path": "fixture.js", "version": version},
            {"name": "diagnostico", "path": "diagnostico.js", "version": version},
        ]}, indent=2) + "\n")
        (root / "fixture.js").write_text(f'print("Simulação watchdog {version}");\n')
        (root / "diagnostico.js").write_text(f'print("Diagnóstico NetBox Shelly {version}");\n')
        git("add", "shelly.json", "fixture.js", "diagnostico.js")
        git("commit", "-m", version)
    git("branch", "dev")
    git("branch", "tst")
