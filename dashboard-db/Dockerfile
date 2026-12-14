# The upstream entrypoint needs root during first-time datadir initialization;
# Kubernetes enforces runAsNonRoot/runAsUser 999 in the production Deployment.
# trivy:ignore:DS-0002
FROM mysql:8.4.13
