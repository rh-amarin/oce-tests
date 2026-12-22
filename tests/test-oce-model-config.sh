#!/usr/bin/env bash
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
json=$(jq -n --arg model 'test-model' --arg model_base 'https://oce-relay-0123456789abcdef.apps.example.test/v1' -f "$ROOT/scripts/oce-openclaw-config.jq")
printf '%s' "$json" | jq -e '.values.models.providers.openai.baseUrl == "https://oce-relay-0123456789abcdef.apps.example.test/v1" and .values.models.providers.openai.models[0].id == "test-model"' >/dev/null
echo 'OCE agent inference configuration passed.'
