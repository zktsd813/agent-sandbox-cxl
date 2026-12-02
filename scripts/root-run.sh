#!/usr/bin/env bash
set -euo pipefail
exec bash "$(dirname "$0")/root-lab.sh" "${1:-guest}" "${@:2}"
