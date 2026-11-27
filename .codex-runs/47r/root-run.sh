#!/usr/bin/env bash
set -euo pipefail
exec bash "$(dirname "$0")/../47d/root-lab.sh" "${1:-guest}" "${@:2}"
