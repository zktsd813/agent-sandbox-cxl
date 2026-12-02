# Shared paths for the build and lab entry points.
E2_STORE=${E2_STORE:-/Serverless/agent-sandbox-cxl}
E2_INPUTS=${E2_INPUTS:-$E2_STORE/inputs}
E2_BUILD_ROOT=${E2_BUILD_ROOT:-$E2_STORE/clean-build}
E2_PEER_RUNS_ROOT=${E2_PEER_RUNS_ROOT:-$E2_BUILD_ROOT/runs}
E2_LOCK_DIR=${E2_LOCK_DIR:-$E2_STORE/lab-locks}
E2_V8E=$E2_INPUTS/manifests/v8e
E2_V8H=$E2_INPUTS/manifests/v8h
