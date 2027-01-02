#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# Runs the command that the page "Your computers" shows for installing the agent, in the shell people have, with an archive
# where a browser puts it. On a Mac that is zsh, which stops at a pattern that fits nothing, and for months nobody had seen it.
#
# Usage: try-install-command.sh <macos|linux> <path of a built agent>
set -euo pipefail

platform="$1"
agent="$(cd "$(dirname "$2")" && pwd)/$(basename "$2")"
root="$(cd "$(dirname "$0")/../.." && pwd)"
arch="$(uname -m | sed 's/x86_64/amd64/;s/aarch64/arm64/')"
goos=linux; shell=bash
if [ "$platform" = macos ]; then goos=darwin; shell=zsh; fi
command="$(cd "$root/frontend" && node --experimental-strip-types --no-warnings --input-type=module \
  -e "const m = await import('./features/agent/commands.ts'); console.log(m.installOnPathCommand('$platform', 'bash'))")"

export HOME; HOME="$(mktemp -d)/a user's home"
mkdir -p "$HOME/Downloads" "$HOME/somewhere else"
cd "$HOME/somewhere else"

echo "== nothing was downloaded"
"$shell" -c "$command" | tee ../said
grep -q "No agent for this computer ($arch)" ../said

# What Safari leaves: the .gz unpacked, the .tar not.
for kind in tar.gz tar; do
  echo "== a .$kind in Downloads"
  sudo rm -f /usr/local/bin/forgeops-agent
  rm -f "$HOME"/Downloads/*
  if [ "$kind" = tar.gz ]; then how=-czf; else how=-cf; fi
  tar "$how" "$HOME/Downloads/forgeops-agent_9.9.9_${goos}_${arch}.$kind" -C "$(dirname "$agent")" "$(basename "$agent")"
  "$shell" -c "$command"
  "$shell" -lc "forgeops-agent version"
done
