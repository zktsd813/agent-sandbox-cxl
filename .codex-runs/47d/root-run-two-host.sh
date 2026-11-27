#!/usr/bin/env bash
set -euo pipefail
exec bash "$(dirname "$0")/root-lab.sh" two-host "$@"
