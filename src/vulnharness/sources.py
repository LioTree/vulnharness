"""Acquire pinned Skill sources without requiring Node on the host."""
import base64
import hashlib
import io
import shutil
import tarfile
import urllib.parse
import urllib.request
from pathlib import Path

from .util import Error, execute


def acquire(source, destination):
    destination = Path(destination)
    if source["type"] == "git":
        execute(["git", "clone", "--no-checkout", source["url"], destination])
        execute(["git", "-C", destination, "checkout", "--detach", source["commit"]])
        commit = execute(["git", "-C", destination, "rev-parse", "HEAD"]).strip()
        if commit.lower() != source["commit"].lower():
            raise Error("Git checkout did not match the requested commit")
        shutil.rmtree(destination / ".git")
        return {**source, "resolved_commit": commit}
    registry = source.get("registry", "https://registry.npmjs.org").rstrip("/")
    url = registry + "/" + urllib.parse.quote(source["package"], safe="@") + "/" + source["version"]
    import json
    with urllib.request.urlopen(url, timeout=60) as response:
        metadata = json.load(response)
    if metadata["version"] != source["version"]:
        raise Error("Registry returned an unexpected package version")
    with urllib.request.urlopen(metadata["dist"]["tarball"], timeout=120) as response:
        archive = response.read()
    integrity = metadata["dist"].get("integrity")
    if integrity:
        algorithm, digest = integrity.split(" ")[0].split("-", 1)
        if base64.b64encode(hashlib.new(algorithm, archive).digest()).decode() != digest:
            raise Error("npm archive integrity mismatch")
    destination.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        # npm tarballs use a package/ prefix. data_filter also protects extraction links.
        for member in tar.getmembers():
            parts = Path(member.name).parts
            if len(parts) < 2:
                continue
            member.name = str(Path(*parts[1:]))
            tar.extract(member, destination, filter="data")
    return {**source, "resolved_version": metadata["version"], "integrity": integrity}


def skills(config, input_dir):
    resolved = []
    for index, skill in enumerate(config.get("skills", [])):
        dest = input_dir / "skills" / str(index)
        version = acquire(skill["source"], dest)
        path = dest / skill.get("path", ".")
        if not path.exists() or not list(path.glob("**/SKILL.md")):
            raise Error(f"Skill contains no SKILL.md: {skill.get('path', '.')}")
        resolved.append({"source": version, "path": skill.get("path", "."),
                         "load_path": f"/vh/input/skills/{index}/{skill.get('path', '.')}"})
    return resolved
