#!/usr/bin/env bash
set -euo pipefail

repo_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_dir"

python3 -m unittest discover -s tests -v
node --test tests/*.test.mjs
python3 -m py_compile bridge.py native_host.py panel.py cdp_filter.py browsr-chrome-mcp.py install.py switchr.py agents_patch.py rc_names.py
python3 -m py_compile scripts/install-remote-switchr.py switchr_profile.py switchr_proxy.py switchr_gemini.py gemini-extension/gemini_hook.py powr_session.py powr_session_providers.py powr_session_switch.py
python3 -m py_compile menu_install.py tab_move.py switchr_subagents.py scripts/herdr-safe.py scripts/herdr-watch.py scripts/herdr-status.py
node --check mods/switchr-new-menu/persistent.js
node --check mods/switchr-sheet-addon/move-menu.js
node --check mods/switchr-sheet-addon/session-close.js
node --check mods/switchr-new-menu/main.js
for script in extension/service-worker.js mods/powr/main.js mods/powr/mobile-relay.js mods/powr/layout-swap.js mods/powr/switchr-accounts.js mods/spacr/main.js mods/switchr-agents-addon/switchr.js; do node --check "$script"; done
python3 -c 'import json, pathlib, tomllib; json.loads(pathlib.Path("extension/manifest.json").read_text()); tomllib.loads(pathlib.Path("herdr-plugin.toml").read_text())'
