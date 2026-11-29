#!/usr/bin/env bash
# Deploys the chart to one environment. The GitLab deploy jobs call this script,
# so the same steps run by hand and in the pipeline.
#
#   scripts/deploy.sh <environment> <image:tag>
#
# The cluster comes from the current kubectl context. In GitLab that context is
# set by the job from the GitLab agent for Kubernetes.
set -euo pipefail
cd "$(dirname "$0")/.."

environment="${1:?usage: scripts/deploy.sh <dev|staging|production> <image:tag>}"
image="${2:?usage: scripts/deploy.sh <dev|staging|production> <image:tag>}"
values="charts/app/values-${environment}.yaml"
[ -f "$values" ] || { echo "no values file for '$environment'" >&2; exit 1; }
case "$image" in
  *:*) ;;
  *) echo "the image needs a tag: $image" >&2; exit 1 ;;
esac

helm upgrade --install app charts/app \
  --namespace "app-${environment}" --create-namespace \
  --values "$values" \
  --set image.repository="${image%:*}" \
  --set image.tag="${image##*:}" \
  --wait --timeout 5m
