#!/usr/bin/env bash

# Shared local defaults for the Growth Temporal runtime. Production deployments
# must provide their own credentials and endpoints.
runtime_env_repo_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
runtime_env_file="${GROWTH_ENV_FILE:-$runtime_env_repo_dir/.env}"
runtime_env_names=(
  GROWTH_TEMPORAL_ADDRESS
  GROWTH_TEMPORAL_BACKEND
  GROWTH_TEMPORAL_LOCAL_IMAGE
  GROWTH_TEMPORAL_SERVER_VERSION
  GROWTH_TEMPORAL_NAMESPACE
  GROWTH_TEMPORAL_TASK_QUEUE
  GROWTH_TEMPORAL_NAMESPACE_RETENTION
  GROWTH_TEMPORAL_DB_USER
  GROWTH_TEMPORAL_DB_PASSWORD
  GROWTH_TEMPORAL_DB_NAME
  GROWTH_TEMPORAL_VISIBILITY_DB_NAME
  GROWTH_AGENT_DATABASE_URL
)

if [ -f "$runtime_env_file" ]; then
  for runtime_env_name in "${runtime_env_names[@]}"; do
    if printenv "$runtime_env_name" >/dev/null 2>&1; then
      continue
    fi
    runtime_env_line="$(
      sed -n "s/^${runtime_env_name}=//p" "$runtime_env_file" \
        | tail -n 1 \
        | tr -d '\r'
    )"
    if [ -z "$runtime_env_line" ]; then
      continue
    fi
    if [[ "$runtime_env_line" == \"*\" && "$runtime_env_line" == *\" ]]; then
      runtime_env_line="${runtime_env_line:1:${#runtime_env_line}-2}"
    elif [[ "$runtime_env_line" == \'*\' && "$runtime_env_line" == *\' ]]; then
      runtime_env_line="${runtime_env_line:1:${#runtime_env_line}-2}"
    fi
    printf -v "$runtime_env_name" '%s' "$runtime_env_line"
    export "$runtime_env_name"
  done
fi

: "${GROWTH_TEMPORAL_ADDRESS:=127.0.0.1:7233}"
: "${GROWTH_TEMPORAL_BACKEND:=local-dev}"
: "${GROWTH_TEMPORAL_LOCAL_IMAGE:=docker.m.daocloud.io/temporalio/temporal:1.31.2}"
: "${GROWTH_TEMPORAL_SERVER_VERSION:=1.31.2}"
: "${GROWTH_TEMPORAL_NAMESPACE:=showra-growth-dry-run-v1}"
: "${GROWTH_TEMPORAL_TASK_QUEUE:=showra-growth-agent-dry-run-v1}"
: "${GROWTH_TEMPORAL_NAMESPACE_RETENTION:=168h}"
: "${GROWTH_TEMPORAL_DB_USER:=showra_temporal}"
: "${GROWTH_TEMPORAL_DB_PASSWORD:=showra_temporal}"
: "${GROWTH_TEMPORAL_DB_NAME:=showra_temporal}"
: "${GROWTH_TEMPORAL_VISIBILITY_DB_NAME:=showra_temporal_visibility}"
: "${GROWTH_AGENT_DATABASE_URL:=postgresql://showra_growth_dry_run:showra_growth_dry_run@127.0.0.1:5432/showra_growth}"

export GROWTH_TEMPORAL_ADDRESS
export GROWTH_TEMPORAL_BACKEND
export GROWTH_TEMPORAL_LOCAL_IMAGE
export GROWTH_TEMPORAL_SERVER_VERSION
export GROWTH_TEMPORAL_NAMESPACE
export GROWTH_TEMPORAL_TASK_QUEUE
export GROWTH_TEMPORAL_NAMESPACE_RETENTION
export GROWTH_TEMPORAL_DB_USER
export GROWTH_TEMPORAL_DB_PASSWORD
export GROWTH_TEMPORAL_DB_NAME
export GROWTH_TEMPORAL_VISIBILITY_DB_NAME
export GROWTH_AGENT_DATABASE_URL
