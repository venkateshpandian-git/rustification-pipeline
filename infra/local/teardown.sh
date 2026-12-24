#!/usr/bin/env bash
set -euo pipefail

CLUSTER_NAME="rustify-local"

if command -v podman >/dev/null 2>&1; then
  PODMAN_SOCK="$(podman machine inspect podman-machine-default --format '{{.ConnectionInfo.PodmanSocket.Path}}' 2>/dev/null || true)"
  if [[ -n "${PODMAN_SOCK}" ]]; then
    export DOCKER_HOST="unix://${PODMAN_SOCK}"
  fi
fi

if command -v k3d >/dev/null 2>&1 && k3d cluster list | grep -q "^${CLUSTER_NAME} "; then
  echo "==> Deleting k3d cluster '${CLUSTER_NAME}'"
  k3d cluster delete "${CLUSTER_NAME}"
else
  echo "==> Cluster '${CLUSTER_NAME}' not found"
fi
