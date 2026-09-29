from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from cli.compose_gen import write_compose
from cli.harness import read_manifest
from cli.home import Home
from cli.run_store import resolve_run_ref

IMAGES = {
    "pi": os.environ.get("VULNHARNESS_PI_TAG", "vulnharness-pi:0.85.1"),
    "codex": os.environ.get("VULNHARNESS_CODEX_TAG", "vulnharness-codex:0.144.1"),
    "opencode": os.environ.get("VULNHARNESS_OPENCODE_TAG", "vulnharness-opencode:1.18.32"),
}
ENABLED = os.environ.get("VULNHARNESS_DOCKER_INTEGRATION") == "1"


@unittest.skipUnless(ENABLED, "set VULNHARNESS_DOCKER_INTEGRATION=1 to use local Docker images")
class DockerIntegrationTest(unittest.TestCase):
    def test_shipped_images_contract_and_compose_are_valid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for harness, image in IMAGES.items():
                with self.subTest(harness=harness):
                    inspect = subprocess.run(
                        ["docker", "image", "inspect", image], capture_output=True, text=True
                    )
                    if inspect.returncode != 0:
                        self.skipTest(f"local image is not available: {image}")
                    manifest = read_manifest(image)
                    self.assertEqual(manifest.id, harness)
                    home = Home(root / f"home-{harness}")
                    target = root / f"target-{harness}"
                    target.mkdir()
                    profile = home.profile_dir(manifest.id)
                    profile.mkdir(parents=True)
                    for name in manifest.requires:
                        (profile / name).write_text("{}\n", encoding="utf-8")
                    ref = resolve_run_ref(
                        home,
                        target=target,
                        run_id="integration",
                        fresh=True,
                        condition_id="integration",
                    )
                    write_compose(
                        home,
                        ref,
                        image=image,
                        profile=profile,
                        files=manifest.files,
                        config={"runtime": "sysbox-runc", "extra_hosts": [], "mounts": []},
                        model="integration/model",
                    )
                    config = subprocess.run(
                        ["docker", "compose", "-f", str(ref.compose_file), "config", "--services"],
                        cwd=ref.engine_dir,
                        capture_output=True,
                        text=True,
                    )
                    self.assertEqual(config.returncode, 0, config.stderr)
                    self.assertEqual(config.stdout.strip(), "vulnharness")

    def test_codex_image_adapts_only_the_matching_provider_model(self) -> None:
        image = IMAGES["codex"]
        inspect = subprocess.run(["docker", "image", "inspect", image], capture_output=True, text=True)
        if inspect.returncode != 0:
            self.skipTest(f"local image is not available: {image}")
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "config.toml"
            config.write_text('model_provider = "grok-oauth"\n', encoding="utf-8")
            command = [
                "docker", "run", "--rm", "-v", f"{config}:/tmp/codex-config.toml:ro",
                "--entrypoint", "python3", image, "/opt/vulnharness/codex_model.py",
            ]
            translated = subprocess.run(
                [*command, "grok-oauth/grok-4.6", "/tmp/codex-config.toml"],
                capture_output=True,
                text=True,
            )
            self.assertEqual(translated.returncode, 0, translated.stderr)
            self.assertEqual(translated.stdout.strip(), "grok-4.6")
            mismatch = subprocess.run(
                [*command, "other/grok-4.6", "/tmp/codex-config.toml"],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(mismatch.returncode, 0)
            self.assertIn("does not match", mismatch.stderr)

    def test_all_adapters_resume_saved_session_without_initial_prompt_replay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shims = root / "bin"
            shims.mkdir()
            tmux = shims / "tmux"
            tmux.write_text(
                "#!/bin/sh\n"
                "case \"$1\" in\n"
                "  has-session) test -e \"$TMUX_STATE\" ;;\n"
                "  new-session) touch \"$TMUX_STATE\"; printf '%s\\n' \"$@\" >> \"$TMUX_LOG\" ;;\n"
                "  kill-session) rm -f \"$TMUX_STATE\" ;;\n"
                "  *) exit 2 ;;\n"
                "esac\n",
                encoding="utf-8",
            )
            tmux.chmod(0o755)
            codex_config = root / "codex-config.toml"
            codex_config.write_text('model_provider = "grok-oauth"\n', encoding="utf-8")

            for harness, image in IMAGES.items():
                with self.subTest(harness=harness):
                    runtime = root / harness
                    trajectory = runtime / "trajectory"
                    command_dir = runtime / "launch"
                    trajectory.mkdir(parents=True)
                    command_dir.mkdir()
                    (trajectory / ".vulnharness-initial-prompt-started").write_text("\n")
                    (command_dir / "first-prompt.md").write_text("DO NOT REPLAY THIS INITIAL PROMPT\n")
                    command_name = {"pi": "leader-command.sh", "codex": "command.sh", "opencode": "command.sh"}[harness]
                    docker_args = [
                            "docker", "run", "--rm", "--runtime", "sysbox-runc",
                            "-v", f"{trajectory}:/var/lib/vulnharness/trajectory",
                            "-v", f"{command_dir}:/tmp/vulnharness-launch",
                            "-v", f"{shims}:/tmp/test-bin:ro",
                            "-e", "PATH=/tmp/test-bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
                            "-e", "WORKSPACE_ROOT=/workspace",
                            "-e", "VULNHARNESS_RUNTIME_DIR=/tmp/vulnharness-launch",
                            "-e", "VULNHARNESS_PROMPT_FILE=/tmp/vulnharness-launch/first-prompt.md",
                            "-e", "VULNHARNESS_MODEL=grok-oauth/grok-4.6",
                            "-e", "VULNHARNESS_EFFORT=xhigh",
                            "-e", "VULNHARNESS_RUN_META_DIR=",
                            "-e", f"TMUX_STATE=/tmp/vulnharness-launch/tmux-state",
                            "-e", f"TMUX_LOG=/tmp/vulnharness-launch/tmux.log",
                    ]
                    if harness == "codex":
                        docker_args.extend(["-v", f"{codex_config}:/root/.codex/config.toml:ro"])
                    docker_args.extend([
                            "--entrypoint", "/bin/bash", image,
                            "-c",
                            "mkdir -p /root/.agents/skills /root/.codex/state "
                            "/root/.local/share/opencode /root/.local/state/opencode "
                            "/root/.config/opencode /var/lib/vulnharness/trajectory; "
                            "timeout --signal=TERM --kill-after=1 0.5 /opt/vulnharness/launch.sh",
                        ])
                    run = subprocess.run(
                        docker_args,
                        capture_output=True,
                        text=True,
                        timeout=30,
                    )
                    self.assertIn(run.returncode, (0, 124), run.stderr + run.stdout)
                    command = command_dir / command_name
                    self.assertTrue(command.is_file(), run.stderr + run.stdout)
                    contents = command.read_text(encoding="utf-8")
                    self.assertNotIn("DO NOT REPLAY THIS INITIAL PROMPT", contents)
                    if harness == "pi":
                        self.assertIn("pi --approve --name vulnharness", contents)
                        self.assertIn("--continue", contents)
                        self.assertIn("--model grok-oauth/grok-4.6", contents)
                    elif harness == "codex":
                        self.assertIn("resume --last", contents)
                        self.assertNotIn("exec --skip-git-repo-check", contents)
                        self.assertIn("-m grok-4.6", contents)
                        self.assertNotIn("grok-oauth/grok-4.6", contents)
                    else:
                        self.assertIn("opencode --continue --pure --auto", contents)
                        self.assertNotIn("opencode run", contents)
                        self.assertIn("grok-oauth/grok-4.6", contents)


if __name__ == "__main__":
    unittest.main()
