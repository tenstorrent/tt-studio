# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC
#
# TT-Studio remote access: one unprivileged service (tt-studio-remote), always running with TT-Studio. See
# app/docker-compose.yml (tt_studio_remote) and dev-docs/remote-access.md.
FROM golang:1.27.3 AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY . .
RUN CGO_ENABLED=0 go build -trimpath -ldflags "-s -w -buildid=" -o /out/tt-studio-remote ./cmd/tt-studio-remote

FROM alpine:3.22
RUN apk add --no-cache su-exec && adduser -D -u 10003 -H -s /sbin/nologin ttremote
COPY --from=build /out/tt-studio-remote /usr/local/bin/tt-studio-remote
COPY cmd/tt-studio-remote/entrypoint.sh /usr/local/bin/entrypoint.sh
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
