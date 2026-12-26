#!/bin/sh
# Starts the opencode session that builds this project's factory tasks. Stop it by ending the session.
#   .factory/workers/start.sh PATH-OF-THE-MJENGO-PLUGIN     (/plugin in Claude Code shows the folder)
set -eu
plugin=$(cd "${1:?give the folder of the mjengo plugin}" && pwd)
cd "$(dirname "$0")/../.."
FACTORY_REPO=$PWD
FACTORY_TASK=$plugin/bin/factory-task
OPENCODE_DISABLE_CLAUDE_CODE=1
OPENCODE_CONFIG_CONTENT=$(cat .factory/workers/opencode.json)
export FACTORY_REPO FACTORY_TASK OPENCODE_DISABLE_CLAUDE_CODE OPENCODE_CONFIG_CONTENT
"$FACTORY_TASK" models >/dev/null   # stops here, and says why, when the queue is off
# `mini --model`: opencode's full window, started with --prompt, can run on another model than the config's (seen with 2.5.1),
# and so on another provider's terms.
model=$(python3 -c 'import json; print(json.load(open(".factory/workers/opencode.json"))["model"])')
exec opencode mini --standalone --model "$model" --prompt "$(cat "$plugin/workers/opencode-prompt.md")"
