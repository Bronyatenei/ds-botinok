FROM golang:1.24.13-bookworm AS gosu-builder
RUN git clone --depth 1 --branch 1.19 https://github.com/tianon/gosu.git /usr/src/gosu \
    && cd /usr/src/gosu \
    && GOTOOLCHAIN=local CGO_ENABLED=0 go build -trimpath -o /gosu .

FROM mysql:8.0.46-bookworm
RUN apt-get update \
    && apt-get upgrade -y \
    && rm -rf /var/lib/apt/lists/*
COPY --from=gosu-builder /go/bin/gosu /usr/local/bin/gosu
USER 999
