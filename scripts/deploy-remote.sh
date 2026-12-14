#!/usr/bin/env bash
set -euo pipefail
umask 077
work="${1:?private staging directory required}"
[[ "$work" =~ ^/tmp/ds-botinok\.[a-zA-Z0-9]+$ ]] || { echo 'Invalid staging directory' >&2; exit 1; }
trap 'rm -rf -- "$work"' EXIT
export KUBECONFIG="$HOME/.kube/config"
cd "$work"
tar xzf bundle.tgz

# Preserve a backup and only change the expected trusted-registry condition.
# The new exception is restricted to this namespace and exact image repository.
if kubectl get clusterpolicy zero-trust-baseline -o json > policy.json; then
  python3 scripts/allow-bot-image.py < policy.json > patch.json
  if [[ "$(cat patch.json)" != '[]' ]]; then
    if [[ "$(kubectl auth can-i patch clusterpolicy/zero-trust-baseline)" != yes ]]; then
      echo 'ERROR: an administrator must allow ghcr.io/bronyatenei/ds-botinok in namespace ds-botinok; deploy account cannot patch the policy.' >&2
      exit 1
    fi
    state="$HOME/.local/state/ds-botinok"
    mkdir -p "$state"
    cp policy.json "$state/zero-trust-baseline-$(date -u +%Y%m%dT%H%M%SZ).json"
    kubectl patch clusterpolicy zero-trust-baseline --type=json --patch-file patch.json
  else
    echo 'Bot image is already allowed in namespace ds-botinok.'
  fi
else
  echo 'ERROR: cannot read zero-trust-baseline; ask a cluster administrator to check admission.' >&2
  exit 1
fi

kubectl apply -f deploy/k8s/namespace.yaml
kubectl apply -f secrets.json
rm -f secrets.json
kubectl apply -k deploy/k8s

diagnose() {
  echo '=== Pods and PVC ==='
  kubectl -n ds-botinok get pods,pvc -o wide || true
  echo '=== ReplicaSet admission ==='
  kubectl -n ds-botinok describe rs -l app=ds-botinok || true
  echo '=== Events ==='
  kubectl -n ds-botinok get events --sort-by=.lastTimestamp | tail -60 || true
  echo '=== Bot logs ==='
  kubectl -n ds-botinok logs -l app=ds-botinok --tail=100 --prefix || true
}
if ! kubectl -n ds-botinok rollout status deployment/ds-botinok --timeout=300s; then
  diagnose
  exit 1
fi
kubectl -n ds-botinok get pods,pvc -o wide
kubectl -n ds-botinok logs deployment/ds-botinok --tail=50
kubectl -n ds-botinok exec -i deployment/ds-botinok -- python - < scripts/smoke-test.py
# A brief stability check, not a substitute for a live-stream end-to-end test.
sleep 30
kubectl -n ds-botinok wait --for=condition=Ready pod -l app=ds-botinok --timeout=60s
kubectl -n ds-botinok get pods -o wide
