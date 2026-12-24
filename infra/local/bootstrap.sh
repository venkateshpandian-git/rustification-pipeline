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
if ! podman machine list --format '{{.Name}} {{.Running}}' | grep -q 'podman-machine-default true'; then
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

echo "==> Building & pushing local service images to ${REGISTRY}"
build_and_push() {
  local name="$1"
  local ctx="$2"
  local df="${3:-Dockerfile}"
  podman build -t "${REGISTRY}/${name}:local" -f "${ctx}/${df}" "${ctx}"
  podman push --tls-verify=false "${REGISTRY}/${name}:local"
}

build_and_push "intake-api" "${REPO_ROOT}/services/intake-api"
build_and_push "event-relay" "${REPO_ROOT}/services/event-relay"
build_and_push "job-dispatcher" "${REPO_ROOT}/services/job-dispatcher"
build_and_push "rustify-cli" "${REPO_ROOT}/services/rustify-cli"
build_and_push "legacy-quote-app" "${REPO_ROOT}/samples/legacy-app"
build_and_push "rust-quote-app" "${REPO_ROOT}/samples/rust-fixture" "Dockerfile.static"

echo "==> Applying platform, rollout, staging, and prod-sim manifests"
kubectl apply -f "${LOCAL_DIR}/manifests/01-platform-postgres.yaml"
kubectl apply -f "${LOCAL_DIR}/manifests/02-platform-minio.yaml"
kubectl apply -f "${LOCAL_DIR}/manifests/03-platform-sfn-local.yaml"
kubectl apply -f "${LOCAL_DIR}/manifests/04-platform-services.yaml"
kubectl apply -f "${LOCAL_DIR}/manifests/05-rollout-observability.yaml"
kubectl apply -f "${LOCAL_DIR}/manifests/06-prod-sim.yaml"
kubectl apply -f "${LOCAL_DIR}/manifests/07-staging.yaml"

echo "==> Optional: Install Argo Rollouts controller (lightweight ~50 MB)"
if [[ "${INSTALL_ARGO_ROLLOUTS:-true}" == "true" ]]; then
  kubectl create namespace argo-rollouts --dry-run=client -o yaml | kubectl apply -f -
  kubectl apply -n argo-rollouts -f https://github.com/argoproj/argo-rollouts/releases/latest/download/install.yaml
fi

echo "==> Waiting for core platform deployments"
kubectl -n platform rollout status deploy/postgres --timeout=120s
kubectl -n platform rollout status deploy/minio --timeout=120s
kubectl -n platform rollout status deploy/sfn-local --timeout=120s
kubectl -n platform rollout status deploy/intake-api --timeout=120s

echo ""
echo "Cluster ready!"
echo "  Admin Panel : http://localhost:8080/admin"
echo "  Canary App  : http://localhost:8080/api/v1/quote?amount=100&tier=gold"
echo "  MinIO API   : port-forward svc/minio -n platform 9000:9000 9001:9001"
echo "  Registry    : ${CLUSTER_REGISTRY}"
