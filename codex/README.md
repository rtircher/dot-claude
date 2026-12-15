# Codex adapters

This checkout owns the Codex packaging for dev, conventions and quests. The
build bundles the workflows from `plugins/` and the Codex runtime instructions
from this directory. Changes to upstream skills or commands need a matching
adapter. Run the package tests before distributing a build.

```bash
python3 scripts/test_codex_plugins.py
python3 scripts/build-codex-plugins.py --output /path/to/output
```

For workstation installation, run
`python3 scripts/install-agent-config.py --codex-plugins --plugin-source /path/to/dot-claude`
from dot-files. Open a new chat after reinstalling. Use
`$personal-dev:done --keep` to check completion without archiving the chat.
