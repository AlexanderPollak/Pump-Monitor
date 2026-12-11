#!/bin/sh
# Run from any working directory; production is managed by systemd/Ansible.
set -eu
cd "$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
exec /usr/bin/python3 ./lib/main.py "$@"
