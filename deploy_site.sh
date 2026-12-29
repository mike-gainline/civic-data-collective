#!/bin/bash
# Publish site/ to Firebase Hosting (civicdatacollective.org).
#
# One-time login:  npx firebase-tools@16 login
# Usage:           ./deploy_site.sh             # publish
#                  ./deploy_site.sh --preview   # temporary preview URL only
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
fb() { npx --yes firebase-tools@16 "$@" --project civicapplab-web; }
case "${1:-}" in
  --preview) fb hosting:channel:deploy preview --expires 1d ;;
  "")        fb deploy --only hosting ;;
  *)         echo "Unknown option: $1" >&2; exit 1 ;;
esac
