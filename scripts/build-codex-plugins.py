#!/usr/bin/env python3
"""Build installable Codex adapters from this dot-claude checkout."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CODEX_PLUGIN_NAMES = ("dev", "conventions", "quests")
CODEX_EXPLICIT_POLICY = "policy:\n  allow_implicit_invocation: false\n"

FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---(?:\r?\n|\Z)", re.DOTALL)
DISABLE_AUTO_RE = re.compile(r"^disable-model-invocation:\s*true\s*$", re.MULTILINE)

DESCRIPTION_RE = re.compile(
    r"^description:[ \t]*(\S[^\n]*)(\n(?:[ \t]+[^\n]*\n?)*)?", re.MULTILINE
)


def entry_metadata(path: Path) -> tuple[str, bool]:
    header = FRONTMATTER_RE.match(path.read_text())
    description = DESCRIPTION_RE.search(header.group(1)) if header else None
    if header is None or description is None:
        raise ValueError(f"Missing frontmatter description: {path}")
    value = description.group(1).rstrip()
    if value[0] in (">", "|", "'", '"'):
        rendered = description.group(0).rstrip()
    else:
        # Claude's command metadata accepts plain text with YAML punctuation.
        continuation = (description.group(2) or "").split()
        rendered = "description: " + json.dumps(" ".join([value, *continuation]))
    return rendered, bool(DISABLE_AUTO_RE.search(header.group(1)))


def source_digest(source: Path, *extra_blobs: bytes) -> str:
    digest = hashlib.sha256()
    for path in sorted(source.rglob("*")):
        if path.is_file() and not {".git", "__pycache__", "node_modules"}.intersection(
            path.relative_to(source).parts
        ):
            digest.update(
                str(path.relative_to(source)).encode() + b"\0" + path.read_bytes()
            )
    for blob in extra_blobs:
        digest.update(blob)
    return digest.hexdigest()


def stage_plugin_output(
    destination: Path,
    pkg_name: str,
    source: Path,
    hex_digest: str,
    populate: Callable[[Path], None],
) -> Path:
    output = destination / pkg_name
    if output.is_symlink() or (
        output.exists() and not (output / "SOURCE.json").is_file()
    ):
        raise ValueError(f"Refusing to replace unmanaged directory: {output}")
    destination.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        dir=destination, prefix=f".tmp-{pkg_name}-"
    ) as tmp:
        staged = Path(tmp) / pkg_name
        populate(staged)
        (staged / "SOURCE.json").write_text(
            json.dumps(
                {
                    "source": "references/upstream",
                    "upstream_source": str(source),
                    "build_sha256": hex_digest,
                },
                indent=2,
            )
            + "\n"
        )
        if output.exists():
            shutil.rmtree(output)
        staged.rename(output)
    return output


def expected_digest(source: Path, name: str) -> str:
    return source_digest(
        source,
        Path(__file__).read_bytes(),
        (ROOT / "codex/plugin-runtime.md").read_bytes(),
        source_digest(ROOT / "codex/adapters" / name).encode(),
    )


def build(source: Path, name: str, destination: Path) -> Path:
    source = source.resolve()
    manifest = json.loads((source / ".claude-plugin/plugin.json").read_text())
    if name not in CODEX_PLUGIN_NAMES or manifest["name"] != name:
        raise ValueError(f"Unexpected plugin name: {manifest['name']} at {source}")
    hex_digest = expected_digest(source, name)

    def populate(staged: Path) -> None:
        shutil.copytree(
            source,
            staged / "references/upstream",
            ignore=shutil.ignore_patterns(".git", "__pycache__", "node_modules"),
        )
        shutil.copy2(
            ROOT / "codex/plugin-runtime.md", staged / "references/codex-runtime.md"
        )
        adapters = ROOT / "codex/adapters" / name
        adapter_paths = set(adapters.glob("*.md"))
        workflows = sorted(source.glob("skills/*/SKILL.md")) + sorted(
            source.glob("commands/*.md")
        )
        for workflow in workflows:
            relative = workflow.relative_to(source)
            is_command = relative.parts[0] == "commands"
            skill = workflow.stem if is_command else workflow.parent.name
            description, explicit = entry_metadata(workflow)
            folder = staged / "skills" / skill
            if folder.exists():
                raise ValueError(
                    f"Multiple workflows use the skill name {skill}: {source}"
                )
            folder.mkdir(parents=True)
            body = (
                "Read `../../references/codex-runtime.md` relative to this skill "
                f"directory. Resolve `{relative.as_posix()}` through the plugin "
                "root's `SOURCE.json` and follow that workflow with the Codex runtime adapter.\n"
            )
            adapter = adapters / f"{skill}.md"
            if adapter in adapter_paths:
                body += "\n" + adapter.read_text()
                adapter_paths.remove(adapter)
            (folder / "SKILL.md").write_text(
                f"---\nname: {skill}\n{description}\n---\n\n{body}"
            )
            if is_command or explicit:
                (folder / "agents").mkdir()
                (folder / "agents/openai.yaml").write_text(CODEX_EXPLICIT_POLICY)
        if adapter_paths:
            raise ValueError(
                f"Codex adapter has no shared workflow: {min(adapter_paths)}"
            )
        manifest_path = staged / ".codex-plugin/plugin.json"
        manifest_path.parent.mkdir()
        manifest_path.write_text(
            json.dumps(
                {
                    "name": name,
                    "version": "0.1.0+" + hex_digest[:12],
                    "description": manifest["description"],
                    "author": manifest["author"],
                    "skills": "./skills/",
                    "interface": {
                        "displayName": name.title(),
                        "category": "Productivity",
                    },
                },
                indent=2,
            )
            + "\n"
        )

    return stage_plugin_output(destination, name, source, hex_digest, populate)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", required=True, type=Path, help="Directory for built plugins"
    )
    args = parser.parse_args()
    for name in CODEX_PLUGIN_NAMES:
        print(build(ROOT / "plugins" / name, name, args.output))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
