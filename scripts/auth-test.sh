#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
cargo build --locked
umask 077
tmp=$(mktemp -d)
trap 'if [ -n "${pid:-}" ]; then kill "$pid" 2>/dev/null || true; fi; rm -rf "$tmp"' EXIT
openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out "$tmp/test.p8"
openssl rand -hex 32 > "$tmp/runner"
AUTH_MODE=auth0 AUTH0_SUB=owner AUTH0_ISSUER=https://issuer.invalid/ MCP_URL=https://relay.invalid/mcp \
  KEY_FILE="$tmp/runner" APNS_ENV=sandbox APNS_TEAM_ID=AAAAAAAAAA APNS_KEY_ID=BBBBBBBBBB \
  APNS_TOPIC=org.example.test APNS_KEY_FILE="$tmp/test.p8" OUTBOUND_TUNNEL=1 \
  PORT=18768 BIND=127.0.0.1 target/debug/iphone-control &
pid=$!
sleep 1
kill -0 "$pid"
python3 scripts/check-remote.py
