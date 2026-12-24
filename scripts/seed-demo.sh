#!/usr/bin/env bash
set -euo pipefail

API="${INTAKE_API_URL:-http://localhost:8080}"
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

echo "==> Onboarding sample Java service (payments-quote-svc)"
curl -sf -X POST "${API}/api/v1/apps" -H "Content-Type: application/json" -d "{
  \"app_id\": \"payments-quote-svc\",
  \"name\": \"Payments Quote Service\",
  \"repo_url\": \"file://${REPO_ROOT}/samples/legacy-app\",
  \"provider_type\": \"LOCAL_MOCK\",
  \"owner_team\": \"Payments Platform\",
  \"wave\": \"wave-1\",
  \"language\": \"JAVA\",
  \"framework\": \"JDK HttpServer\",
  \"runtime_version\": \"JDK 21\",
  \"loc\": 1840,
  \"dependency_count\": 14,
  \"is_read_only\": true,
  \"latest_remote_sha\": \"abc123def456\"
}" | python3 -m json.tool > /dev/null || true

echo "==> Running freeze check"
curl -sf -X POST "${API}/api/v1/apps/payments-quote-svc/freeze-check" -H "Content-Type: application/json" -d '{}' | python3 -m json.tool

echo "==> Starting Attempt #1 (v1.2.0-freeze)"
RUN_JSON="$(curl -sf -X POST "${API}/api/v1/apps/payments-quote-svc/runs" -H "Content-Type: application/json" -d '{
  "pre_freeze_tag": "v1.2.0",
  "source_tag": "v1.2.0-freeze",
  "target_tag": "v1.2.0-rs1",
  "trigger_reason": "INITIAL",
  "conversion_mode": "FIXTURE"
}')"
echo "${RUN_JSON}" | python3 -c "import sys,json; r=json.load(sys.stdin); print('Started run_id:', r['run_id'], 'attempt:', r['attempt_number'])"
echo "Open Admin Panel at ${API}/admin"
