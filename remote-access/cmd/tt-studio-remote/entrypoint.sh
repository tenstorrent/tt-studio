#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC
#
# Hand the state folder (a bind mount from the persistent volume; it also holds the admin socket) to the service
# user, then run the service as that user. Nothing runs as root after this.
set -eu
state="${TT_REMOTE_STATE:-/state}"
socket_dir="$(dirname "${TT_REMOTE_SOCKET:-$state/admin.sock}")"
mkdir -p "$state" "$socket_dir"
chown -R ttremote:ttremote "$state" "$socket_dir"
chmod 0700 "$state"
exec su-exec ttremote:ttremote /usr/local/bin/tt-studio-remote "$@"
