#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
LOCAL_DIR="${REPO_ROOT}/infra/local"
CLUSTER_NAME="rustify-local"
REGISTRY="127.0.0.1:5111"
CLUSTER_REGISTRY="rustify-registry.localhost:5111"
PODMAN_MEM_MB="${PODMAN_MEM_MB:-6144}"
PODMAN_CPUS="${PODMAN_CPUS:-4}"

echo "==> Checking prerequisites (podman, k3d, kubectl, helm)"
for bin in podman k3d kubectl helm; do
  if ! command -v "$bin" >/dev/null 2>&1; then
    echo "ERROR: '$bin' is not installed."
    echo "Install missing tools on macOS with: brew install podman k3d kubectl helm"
    exit 1
  fi
done

echo "==> Ensuring Podman machine is initialized and running (${PODMAN_MEM_MB} MB RAM, ${PODMAN_CPUS} CPUs)"
if ! podman machine list --format '{{.Name}}' | grep -q 'podman-machine-default'; then
  podman machine init --cpus "${PODMAN_CPUS}" --memory "${PODMAN_MEM_MB}" --disk-size 40
fi
if ! podman machine list --format '{{.Name}} {{.Running}}' | grep -Eq 'podman-machine-default\*? true'; then
  podman machine start podman-machine-default
fi

# Ensure rootful mode inside the Podman VM (required for K3s cgroup v2 cpuset)
IS_ROOTFUL="$(podman machine inspect podman-machine-default --format '{{.Rootful}}' 2>/dev/null || echo false)"
if [[ "${IS_ROOTFUL}" != "true" ]]; then
  echo "==> Enabling rootful mode inside Podman VM (required by K3s cgroup v2)"
  podman machine stop podman-machine-default || true
  podman machine set --rootful podman-machine-default
  podman machine start podman-machine-default
fi

# Bump RAM if the existing machine is under the target memory
CUR_MEM="$(podman machine inspect podman-machine-default --format '{{.Resources.Memory}}' 2>/dev/null || echo 0)"
if [[ "${CUR_MEM}" -lt "${PODMAN_MEM_MB}" ]]; then
  echo "==> Increasing Podman VM RAM from ${CUR_MEM} MB to ${PODMAN_MEM_MB} MB"
  podman machine stop podman-machine-default
  podman machine set --memory "${PODMAN_MEM_MB}" podman-machine-default
  podman machine start podman-machine-default
fi

# Point k3d at the Podman Docker-compatible socket
PODMAN_SOCK="$(podman machine inspect podman-machine-default --format '{{.ConnectionInfo.PodmanSocket.Path}}')"
export DOCKER_HOST="unix://${PODMAN_SOCK}"
echo "==> Using DOCKER_HOST=${DOCKER_HOST}"

if ! k3d cluster list | grep -q "^${CLUSTER_NAME} "; then
  echo "==> Creating k3d cluster '${CLUSTER_NAME}' (single-node K3s + local registry)"
  k3d cluster create --config "${LOCAL_DIR}/k3d-config.yaml"
else
  echo "==> Cluster '${CLUSTER_NAME}' already exists"
fi

echo "==> Creating namespaces and ConfigMaps"
kubectl apply -f "${LOCAL_DIR}/manifests/00-namespaces.yaml"
kubectl -n platform create configmap migration-schema \
  --from-file=migration-schema.sql="${REPO_ROOT}/schemas/migration-schema.sql" \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl -n platform create configmap state-machine-asl \
  --from-file=state-machine.asl.json="${REPO_ROOT}/schemas/state-machine.asl.json" \
  --dry-run=client -o yaml | kubectl apply -f -

echo "==> Building & importing local service images into k3d (no managed registry needed)"
IMPORT_TARS=()
TMP_TAR_DIR="$(mktemp -d)"
trap 'rm -rf "${TMP_TAR_DIR}"' EXIT

build_and_import() {
  local name="$1"
  local ctx="$2"
  local df="${3:-Dockerfile}"
  local dockerfile_path="${df}"
  if [[ "${df}" != /* ]]; then
    dockerfile_path="${ctx}/${df}"
  fi
  local tag="${CLUSTER_REGISTRY}/${name}:local"
  local tarfile="${TMP_TAR_DIR}/${name}.tar"
  echo "  -> Building ${tag}"
  podman build -t "${tag}" -f "${dockerfile_path}" "${ctx}"
  podman save --format docker-archive -o "${tarfile}" "${tag}"
  IMPORT_TARS+=("${tarfile}")
}

build_and_import "intake-api" "${REPO_ROOT}" "${REPO_ROOT}/services/intake-api/Dockerfile"
build_and_import "event-relay" "${REPO_ROOT}/services/event-relay"
build_and_import "job-dispatcher" "${REPO_ROOT}/services/job-dispatcher"
build_and_import "rustify-cli" "${REPO_ROOT}/services/rustify-cli"
build_and_import "legacy-quote-app" "${REPO_ROOT}/samples/legacy-app"
build_and_import "rust-quote-app" "${REPO_ROOT}/samples/rust-fixture" "Dockerfile.static"

echo "==> Importing images into k3d cluster '${CLUSTER_NAME}'"
k3d image import -c "${CLUSTER_NAME}" "${IMPORT_TARS[@]}"

echo "==> Installing Argo Rollouts controller CRDs (lightweight ~50 MB)"
if [[ "${INSTALL_ARGO_ROLLOUTS:-true}" == "true" ]]; then
  kubectl create namespace argo-rollouts --dry-run=client -o yaml | kubectl apply -f -
  kubectl apply --server-side --force-conflicts -n argo-rollouts -f https://github.com/argoproj/argo-rollouts/releases/latest/download/install.yaml
fi

echo "==> Applying platform, rollout, staging, and prod-sim manifests"
kubectl apply -f "${LOCAL_DIR}/manifests/01-platform-postgres.yaml"
kubectl apply -f "${LOCAL_DIR}/manifests/02-platform-minio.yaml"
kubectl apply -f "${LOCAL_DIR}/manifests/03-platform-sfn-local.yaml"
kubectl apply -f "${LOCAL_DIR}/manifests/04-platform-services.yaml"
kubectl apply -f "${LOCAL_DIR}/manifests/05-rollout-observability.yaml"
kubectl apply -f "${LOCAL_DIR}/manifests/06-prod-sim.yaml"
kubectl apply -f "${LOCAL_DIR}/manifests/07-staging.yaml"

echo "==> Waiting for core platform deployments"
kubectl -n platform rollout status deploy/postgres --timeout=120s
kubectl -n platform rollout status deploy/minio --timeout=120s
kubectl -n platform rollout status deploy/sfn-local --timeout=120s
kubectl -n platform rollout status deploy/intake-api --timeout=120s

echo ""
echo "Cluster ready!"
echo "  Admin Panel : http://localhost:8088/admin"
echo "  Canary App  : http://localhost:8088/api/v1/quote?amount=100&tier=gold"
echo "  MinIO API   : port-forward svc/minio -n platform 9000:9000 9001:9001"
echo "  Registry    : ${CLUSTER_REGISTRY}"
