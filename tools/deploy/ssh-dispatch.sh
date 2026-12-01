#!/usr/bin/env bash
# Installed root-owned at /usr/local/bin/entryx-deploy-dispatch.
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
command=${SSH_ORIGINAL_COMMAND:-}
if [[ "$command" == health ]]; then
  exec /usr/bin/curl --fail --silent --show-error --max-time 10 http://127.0.0.1:8787/health
elif [[ "$command" =~ ^deploy\ ([0-9a-f]{40})$ ]]; then
  exec /usr/bin/sudo -n /usr/local/sbin/entryx-deploy "${BASH_REMATCH[1]}"
else
  echo 'Only health or deploy <main-commit-sha> is permitted.' >&2
  exit 64
fi
