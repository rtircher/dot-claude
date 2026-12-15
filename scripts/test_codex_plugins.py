"""Test the packages built from the checked-out plugin sources."""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILDER = ROOT / "scripts/build-codex-plugins.py"
EXPLICIT_POLICY = "policy:\n  allow_implicit_invocation: false\n"


class CodexPackageTests(unittest.TestCase):
    def test_build_covers_upstream_and_bundles_runtime(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            subprocess.run(
                [sys.executable, str(BUILDER), "--output", str(out)], check=True
            )
            for name in ("dev", "conventions", "quests"):
                with self.subTest(plugin=name):
                    plugin = out / name
                    metadata = json.loads((plugin / "SOURCE.json").read_text())
                    self.assertEqual(metadata["source"], "references/upstream")
                    origin = ROOT / "plugins" / name
                    workflow_paths = list(origin.glob("skills/*/SKILL.md"))
                    workflow_paths.extend(origin.glob("commands/*.md"))
                    for path in workflow_paths:
                        is_command = path.parent.name == "commands"
                        skill = path.stem if is_command else path.parent.name
                        entrypoint = plugin / "skills" / skill / "SKILL.md"
                        runtime = (
                            entrypoint.parent / "../../references/codex-runtime.md"
                        )
                        self.assertIn(
                            "../../references/codex-runtime.md", entrypoint.read_text()
                        )
                        self.assertEqual(
                            runtime.read_bytes(),
                            (ROOT / "codex/plugin-runtime.md").read_bytes(),
                        )
                        self.assertEqual(
                            (
                                plugin / metadata["source"] / path.relative_to(origin)
                            ).read_bytes(),
                            path.read_bytes(),
                        )
                        if (
                            is_command
                            or "disable-model-invocation: true" in path.read_text()
                        ):
                            self.assertEqual(
                                (entrypoint.parent / "agents/openai.yaml").read_text(),
                                EXPLICIT_POLICY,
                            )

    def test_new_workflows_use_the_shared_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for folder in ("scripts", "codex", "plugins"):
                shutil.copytree(ROOT / folder, root / folder)
            (root / "plugins/dev/commands/new-command.md").write_text(
                "---\ndescription: New command: close it\n---\nShared workflow\n"
            )
            subprocess.run(
                [
                    sys.executable,
                    str(root / "scripts" / BUILDER.name),
                    "--output",
                    str(root / "build"),
                ],
                check=True,
            )
            entrypoint = root / "build/dev/skills/new-command/SKILL.md"
            self.assertIn(
                'description: "New command: close it"', entrypoint.read_text()
            )
            self.assertIn("commands/new-command.md", entrypoint.read_text())
            self.assertEqual(
                (entrypoint.parent / "agents/openai.yaml").read_text(), EXPLICIT_POLICY
            )


if __name__ == "__main__":
    unittest.main()
