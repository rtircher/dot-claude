#!/usr/bin/env python3
"""Build installable Codex adapters from this dot-claude checkout."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import tempfile
from collections.abc import Callable, Iterable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CODEX_PLUGIN_NAMES = ("dev", "conventions", "quests")
CODEX_EXPLICIT_POLICY = "policy:\n  allow_implicit_invocation: false\n"

FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---(?:\r?\n|\Z)", re.DOTALL)
DISABLE_AUTO_RE = re.compile(r"^disable-model-invocation:\s*true\s*$", re.MULTILINE)

SHARED_SKILL_DESCRIPTIONS: dict[str, dict[str, str]] = {
    "quests": {
        "log": "Use the shared quest log to see what is next, check quest status, park a side quest, or set up quests.",
    },
    "conventions": {
        "testing": "Apply shared testing conventions when designing, writing or reviewing tests.",
        "toolchain": "Apply shared toolchain conventions for package and development tool choices.",
    },
    "dev": {
        "design-doc": "Draft an architecture design doc or RFC from settled requirements.",
        "adversarial-review": "Review a spec, plan or diff using independent review lenses and evidence.",
        "autonomous-feature": "Run the full feature pipeline only when explicitly requested; excludes ordinary build requests and single phases.",
        "post-review-comments": "Post explicitly approved review findings as anchored GitHub PR comments.",
        "pr-comments": "List and address unresolved review threads on open PRs in any repo.",
    },
}


def has_disable_model_invocation(text: str) -> bool:
    match = FRONTMATTER_RE.match(text)
    if match is None:
        return False
    return bool(DISABLE_AUTO_RE.search(match.group(1)))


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


def validate_claude_plugin(
    source: Path,
    skills: Iterable[str] = (),
    commands: Iterable[str] = (),
    agents: Iterable[str] = (),
) -> Path:
    if not (source / ".claude-plugin/plugin.json").is_file():
        raise ValueError(f"Not a Claude plugin: {source}")
    resolved = source.resolve()
    for skill in skills:
        upstream = resolved / "skills" / skill / "SKILL.md"
        if not upstream.is_file():
            raise ValueError(f"Missing upstream skill: {upstream}")
    for cmd in commands:
        upstream = resolved / "commands" / f"{cmd}.md"
        if not upstream.is_file():
            raise ValueError(f"Missing upstream command: {upstream}")
    for agent_name in agents:
        upstream = resolved / "agents" / f"{agent_name}.md"
        if not upstream.is_file():
            raise ValueError(f"Missing upstream agent: {upstream}")
    return resolved


def stage_plugin_output(
    destination: Path,
    pkg_name: str,
    source: Path,
    hex_digest: str,
    populate: Callable[[Path], None],
    source_relative: str | None = None,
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
                    "source": source_relative or str(source),
                    **({"upstream_source": str(source)} if source_relative else {}),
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


_CODEX_OVERRIDES: dict[str, dict[str, str]] = {
    "dev": {
        "adversarial-review": (
            "For full review read `full.md` and use its manual path; for a requested quick pass read `quick.md`. Use GPT-6.1 Sol at high effort for full review and Sol at medium effort for quick review when the host permits explicit routing. Escalate a full review to the strongest available reasoning model at high effort for security boundaries, data loss, migrations, distributed state, or a repeated pass after Sol found cross-cutting uncertainty. Report the actual runtime, model, effort, and reviewers, not a fictitious Claude panel."
        ),
        "autonomous-feature": (
            "Use Codex planning and collaboration for execution. Keep durable progress in a local plan. Claude session respawn and Workflow orchestration are unavailable; continue in this chat and report any required capability that is missing."
        ),
    },
    "conventions": {},
    "quests": {
        "log": "Use the bundled `bin/quest` and the Quests instructions in the Codex runtime adapter.",
    },
}

DEV_COMMANDS = {
    "done": "Check whether this chat's work is complete and archive it when explicitly requested. Use --keep to report without archiving.",
    "handover": "Write a handover for another Codex chat to resume this repository's work.",
    "takeover": "Read this repository's handover and orient before resuming work.",
    "respawn": "Open a fresh Codex chat with a handover and isolated checkout.",
    "babysit": "Check open pull requests and address review or CI issues within the requested scope.",
    "init-cloud-parity": "Inspect the upstream Claude cloud setup and report its applicability to Codex.",
}

SKILLS: dict[str, dict[str, tuple[str, str]]] = {
    plugin: {
        skill: (desc, _CODEX_OVERRIDES[plugin].get(skill, ""))
        for skill, desc in SHARED_SKILL_DESCRIPTIONS[plugin].items()
    }
    for plugin in CODEX_PLUGIN_NAMES
}


def expected_digest(source: Path, name: str) -> str:
    template = (ROOT / "codex/plugin-runtime.md").read_text()
    native = ROOT / "codex/plugin-templates" / f"personal-{name}"
    return source_digest(
        source,
        template.encode(),
        Path(__file__).read_bytes(),
        source_digest(native).encode(),
        json.dumps(SKILLS[name], sort_keys=True).encode(),
        json.dumps(DEV_COMMANDS if name == "dev" else {}, sort_keys=True).encode(),
    )


def build(source: Path, name: str, destination: Path) -> Path:
    if name not in SKILLS:
        raise ValueError(f"Unknown plugin spec: {name}")
    commands = DEV_COMMANDS if name == "dev" else {}
    source = validate_claude_plugin(source, skills=SKILLS[name], commands=commands)
    unknown = {p.stem for p in (source / "commands").glob("*.md")} - commands.keys()
    unknown |= {p.parent.name for p in source.glob("skills/*/SKILL.md")} - SKILLS[
        name
    ].keys()
    if unknown:
        raise ValueError(
            f"Missing Codex adapters for {name}: {', '.join(sorted(unknown))}"
        )
    pkg_name = f"personal-{name}"
    hex_digest = expected_digest(source, name)

    def populate(staged: Path) -> None:
        shutil.copytree(ROOT / "codex/plugin-templates" / pkg_name, staged)
        shutil.copytree(
            source,
            staged / "references/upstream",
            ignore=shutil.ignore_patterns(".git", "__pycache__", "node_modules"),
        )
        shutil.copy2(
            ROOT / "codex/plugin-runtime.md", staged / "references/codex-runtime.md"
        )
        for skill, (description, specific) in SKILLS[name].items():
            folder = staged / "skills" / skill
            folder.mkdir(parents=True, exist_ok=True)
            body = (
                "Read `../../references/codex-runtime.md` relative to this skill directory, then the shared workflow "
                "resolved through this plugin's `SOURCE.json`. The Codex runtime "
                "adapter takes precedence over upstream runtime instructions.\n"
            )
            if specific:
                body += "\n" + specific + "\n"
            (folder / "SKILL.md").write_text(
                f"---\nname: {skill}\ndescription: {description}\n---\n\n" + body
            )
            if has_disable_model_invocation(
                (source / "skills" / skill / "SKILL.md").read_text()
            ):
                (folder / "agents").mkdir()
                (folder / "agents/openai.yaml").write_text(CODEX_EXPLICIT_POLICY)
        for command, description in commands.items():
            folder = staged / "skills" / command
            entry = folder / "SKILL.md"
            if not entry.is_file():
                folder.mkdir(parents=True, exist_ok=True)
                entry.write_text(
                    f"---\nname: {command}\ndescription: {json.dumps(description)}\n---\n\n"
                    "Read `../../references/codex-runtime.md` relative to this skill directory. Then resolve the bundled "
                    f"`commands/{command}.md` through this plugin's `SOURCE.json` and apply "
                    "the command-specific Codex instructions in the runtime adapter. "
                    "Run this workflow only on explicit invocation.\n"
                )
            (folder / "agents").mkdir(exist_ok=True)
            (folder / "agents/openai.yaml").write_text(CODEX_EXPLICIT_POLICY)
        manifest_path = staged / ".codex-plugin/plugin.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["version"] = "0.1.0+" + hex_digest[:12]
        manifest["description"] = (
            f"Codex adapters for shared {name} workflows; Claude runtime stays separate."
        )
        manifest["author"]["name"] = "Renaud Tircher"
        manifest["interface"]["developerName"] = "Renaud Tircher"
        manifest["interface"]["longDescription"] = manifest["description"]
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")

    return stage_plugin_output(
        destination,
        pkg_name,
        source,
        hex_digest,
        populate,
        source_relative="references/upstream",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", required=True, type=Path, help="Directory for built plugins"
    )
    args = parser.parse_args()
    for name in SKILLS:
        print(build(ROOT / "plugins" / name, name, args.output))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
