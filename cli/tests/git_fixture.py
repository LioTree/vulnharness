from pathlib import Path
import subprocess


def commit_skill(root: Path):
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "."], check=True)
    subprocess.run(["git", "-C", str(root), "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "skills"], check=True)
    subprocess.run(["git", "-C", str(root), "remote", "add", "origin", root.as_uri()], check=True)
