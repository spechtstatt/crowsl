#!/usr/bin/env bash
set -euo pipefail

create_secret() (
  umask 077
  temporary=$(mktemp "${secret_file}.XXXXXX")
  trap 'rm -f -- "$temporary"' EXIT
  node -p 'require("node:crypto").randomBytes(32).toString("hex")' > "$temporary"
  # Publish the complete key once, even if two starts overlap.
  ln -T -- "$temporary" "$secret_file" 2>/dev/null || [[ -f "$secret_file" ]]
)

if [[ ! ${PAPERCLIP_AGENT_JWT_SECRET:-} =~ [^[:space:]] && ! ${BETTER_AUTH_SECRET:-} =~ [^[:space:]] ]]; then
  secret_file="${PAPERCLIP_HOME:?Missing Paperclip home}/.crowsl-agent-jwt-secret"
  if [[ ! -e "$secret_file" && ! -L "$secret_file" ]]; then
    create_secret
  fi
  if [[ ! -f "$secret_file" || -L "$secret_file" ]]; then
    echo 'ERROR: invalid Paperclip signing secret file' >&2
    exit 1
  fi
  PAPERCLIP_AGENT_JWT_SECRET=$(<"$secret_file")
  if [[ ! "$PAPERCLIP_AGENT_JWT_SECRET" =~ ^[a-f0-9]{64}$ ]]; then
    echo 'ERROR: invalid Paperclip signing secret file' >&2
    exit 1
  fi
  export PAPERCLIP_AGENT_JWT_SECRET
fi

exec "$@"
