#!/usr/bin/env bash
set -euo pipefail
exec bash "$(dirname "$0")/../48/build-bundle.sh" "$@"
