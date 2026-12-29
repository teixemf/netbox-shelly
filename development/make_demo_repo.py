"""Create a local Git fixture with a single- and a multi-component application."""
import os
from pathlib import Path
import shutil
import subprocess

root = Path(__file__).parent / "applications-demo-repo"
example = Path(__file__).parent.parent / "examples"


def git(*args):
    subprocess.run(["git", "-C", str(root), *args], check=True, stdout=subprocess.DEVNULL)


if not root.exists():
    os.umask(0o022)
    shutil.copytree(example, root)
    git("init", "-b", "trunk")
    git("config", "user.name", "NetBox Shelly Demo")
    git("config", "user.email", "demo@example.invalid")
    git("add", ".")
    git("commit", "-m", "Application fixture")
