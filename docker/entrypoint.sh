#!/usr/bin/env bash
# First start: clone the factory into the work volume. Every start: gh as git credential helper (HTTPS clone URLs),
# and the babysitter when the factory is set up. Then run the command (default: stay up).
set -euo pipefail
dir=/work/agent-factory
if [ ! -d "$dir/.git" ]; then
  git clone --quiet /opt/agent-factory "$dir"
  echo "entrypoint: factory cloned into $dir"
fi
if gh auth status --hostname "${GH_HOST:-github.com}" >/dev/null 2>&1; then
  gh auth setup-git --hostname "${GH_HOST:-github.com}" >/dev/null 2>&1 || true
fi
if [ -f "$dir/factory.toml" ]; then
  (cd "$dir" && bin/factory babysitter ensure) || echo "entrypoint: babysitter did not start (see $dir/.factory/daemon.log)"
fi
exec "$@"
