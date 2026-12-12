#!/usr/bin/env bash
# Print a JSON receipt:      ./print.sh alert.json
# Preview it (no paper):     ./print.sh alert.json --preview > alert.png
# Server address: PRINTGUI=http://192.168.1.50:8077 ./print.sh ...
set -euo pipefail
URL="${PRINTGUI:-http://localhost:8077}"
case "${2:-}" in
  --preview) exec curl -sf -H 'Content-Type: application/json' --data @"$1" "$URL/api/v1/preview" ;;
  *)         exec curl -s  -H 'Content-Type: application/json' --data @"$1" "$URL/api/v1/print" ;;
esac
