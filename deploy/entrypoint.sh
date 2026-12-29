#!/bin/sh
# Start as an unprivileged user, even on data volumes created by older root images.
set -e
if [ "$(id -u)" = "0" ]; then
    chown -R limitbreak:limitbreak /data
    exec setpriv --reuid=limitbreak --regid=limitbreak --init-groups "$@"
fi
exec "$@"
