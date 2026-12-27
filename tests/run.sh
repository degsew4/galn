#!/usr/bin/env bash
# Runs all tests against real GALN servers with throwaway databases and local stand-ins for AI and Stripe.
# Two servers: the free site (the default), and the site with payments switched on.
# "bash tests/run.sh serve" only starts the free site, to look around without an API key.
set -euo pipefail
cd "$(dirname "$0")/.."
TMP=$(mktemp -d)
export APP_ENV=development JWT_SECRET=test-only-secret-test-only-secret-1234 ADMIN_EMAIL=admin@galn.app ADMIN_PASSWORD=admin123
export ANTHROPIC_API_KEY=test ANTHROPIC_BASE_URL=http://localhost:8099 STRIPE_SECRET_KEY=sk_test_x STRIPE_API_BASE=http://localhost:8099
export STRIPE_WEBHOOK_SECRET=whsec_test REGISTER_LIMIT_PER_HOUR=1000 SITE_DAILY_LIMIT=100000 RESEARCH=on SMTP_HOST= UPDATES=off
export CONTENT_DIR="$PWD/tests/fixture_content"   # a fixed catalog: the real one grows, and must not break the tests
export REACT_APP_BACKEND_URL=http://localhost:8098 FREE_URL=http://localhost:8097
trap 'kill $(jobs -p) 2>/dev/null; rm -rf "$TMP"' EXIT
python3 -m uvicorn --app-dir tests fake_services:app --port 8099 --log-level warning &
PAYMENTS_ENABLED=true PUBLIC_URL=$REACT_APP_BACKEND_URL DB_PATH="$TMP/paid.db" python3 -m uvicorn --app-dir backend galn.main:app --port 8098 --log-level warning &
PAYMENTS_ENABLED=false USER_DAILY_LIMIT=15 PUBLIC_URL=$FREE_URL DB_PATH="$TMP/free.db" python3 -m uvicorn --app-dir backend galn.main:app --port 8097 --log-level warning &
for p in 8097 8098; do for _ in $(seq 75); do curl -fs http://localhost:$p/api/health >/dev/null 2>&1 && break; sleep 0.2; done; done
if [ "${1:-}" = serve ]; then echo "GALN test server: $FREE_URL"; wait; else python3 -m pytest -q tests "$@"; fi
