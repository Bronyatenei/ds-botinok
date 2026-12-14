#!/usr/bin/env bash
set -euo pipefail
umask 077
work="${1:?private staging directory required}"
[[ "$work" =~ ^/tmp/ds-botinok\.[a-zA-Z0-9]+$ ]] || { echo 'Invalid staging directory' >&2; exit 1; }
trap 'rm -rf -- "$work"' EXIT
export KUBECONFIG="$HOME/.kube/config"
cd "$work"
tar xzf bundle.tgz

kubectl get ingressclass traefik >/dev/null || { echo 'ERROR: Traefik IngressClass traefik is missing.' >&2; exit 1; }
kubectl get clusterissuer letsencrypt-prod >/dev/null || { echo 'ERROR: cert-manager ClusterIssuer letsencrypt-prod is missing.' >&2; exit 1; }

if kubectl get clusterpolicy zero-trust-baseline -o json > policy.json; then
  python3 scripts/allow-bot-image.py < policy.json > patch.json
  if [[ "$(cat patch.json)" != '[]' ]]; then
    if [[ "$(kubectl auth can-i patch clusterpolicy/zero-trust-baseline)" != yes ]]; then
      echo 'ERROR: cluster policy must allow dashboard images in namespace ds-botinok.' >&2
      exit 1
    fi
    state="$HOME/.local/state/ds-botinok"
    mkdir -p "$state"
    cp policy.json "$state/zero-trust-baseline-dashboard-$(date -u +%Y%m%dT%H%M%SZ).json"
    kubectl patch clusterpolicy zero-trust-baseline --type=json --patch-file patch.json
  fi
else
  echo 'ERROR: cannot read zero-trust-baseline; refusing dashboard deployment.' >&2
  exit 1
fi

kubectl apply -f deploy/k8s/namespace.yaml
kubectl apply -f secrets.json
rm -f secrets.json
kubectl apply -f deploy/k8s/dashboard.yaml

report() {
  echo '=== Dashboard pods and PVC ==='
  kubectl -n ds-botinok get pods,pvc -l app=ds-botinok-dashboard -o wide || true
  kubectl -n ds-botinok get pods -l app=ds-botinok-dashboard-db -o wide || true
  echo '=== Dashboard events ==='
  kubectl -n ds-botinok get events --sort-by=.lastTimestamp | tail -80 || true
  echo '=== Dashboard logs ==='
  kubectl -n ds-botinok logs deployment/ds-botinok-dashboard --tail=100 || true
  echo '=== Database logs ==='
  kubectl -n ds-botinok logs deployment/ds-botinok-dashboard-db --tail=100 || true
}

if ! kubectl -n ds-botinok rollout status deployment/ds-botinok-dashboard-db --timeout=300s; then report; exit 1; fi
if ! kubectl -n ds-botinok rollout status deployment/ds-botinok-dashboard --timeout=300s; then report; exit 1; fi
kubectl -n ds-botinok get ingress ds-botinok-dashboard
kubectl -n ds-botinok get pods,pvc -l app=ds-botinok-dashboard -o wide
kubectl -n ds-botinok logs deployment/ds-botinok-dashboard --tail=50
kubectl -n ds-botinok exec deployment/ds-botinok-dashboard -- node -e "fetch('http://127.0.0.1:3000/healthz').then(async r=>{if(!r.ok)process.exit(1);console.log(await r.text())})"
