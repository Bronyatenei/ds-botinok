FROM golang:1.24.13-bookworm AS gosu-builder
RUN GOTOOLCHAIN=local CGO_ENABLED=0 go install github.com/tianon/gosu@v1.19

FROM mysql:8.0.46-bookworm
RUN apt-get update \
    && apt-get upgrade -y \
    && rm -rf /var/lib/apt/lists/*
COPY --from=gosu-builder /go/bin/gosu /usr/local/bin/gosu
USER 999
