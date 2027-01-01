#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
cargo build --locked
AUTH_MODE=auth0 AUTH0_SUB=owner AUTH0_ISSUER=https://issuer.invalid/ MCP_URL=https://relay.invalid/mcp \
  BACKEND=mock PORT=18768 BIND=127.0.0.1 target/debug/iphone-control &
pid=$!
trap 'kill "$pid" 2>/dev/null || true' EXIT
sleep 1
kill -0 "$pid"
python3 scripts/check-remote.py
