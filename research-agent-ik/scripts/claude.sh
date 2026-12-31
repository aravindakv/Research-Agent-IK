#!/usr/bin/env bash
# Claude subscription bridge (LLM_PROVIDER=claude-plan). Runs on your computer, not in Docker.
#   scripts/claude.sh --check | --new-key | (no argument: keep running)
cd "$(dirname "$0")/.." && exec python3 bridge/claude_bridge.py "$@"
