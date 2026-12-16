#!/bin/sh
set -eu

if [ "$(id -u)" -ne 0 ]; then
    printf '%s\n' 'Run this installer as root.' >&2
    exit 1
fi
cd "$(dirname "$0")/.."
if [ "${1:-}" != "--packages-installed" ]; then
    apt-get update
    apt-get install -y --no-install-recommends python3 openssl ca-certificates neofetch sudo qrencode
fi
if ! getent passwd linux-server >/dev/null; then
    adduser --system --group --no-create-home --home /var/lib/linux-server linux-server
fi
# Install the source as root-owned files with fixed permissions.
install -d -m 0755 /usr/lib/linux-server/linux_server/web /usr/local/sbin
install -d -m 0750 -o root -g linux-server /etc/linux-server
install -m 0644 linux_server/*.py /usr/lib/linux-server/linux_server/
install -m 0644 linux_server/web/* /usr/lib/linux-server/linux_server/web/
install -m 0755 packaging/entry.py /usr/local/sbin/linux-server
install -m 0755 packaging/help /help
install -m 0644 packaging/login.sh /etc/profile.d/linux-server.sh
install -m 0644 packaging/*.service packaging/*.timer /etc/systemd/system/
systemctl enable linux-server-qr.timer
if [ -d /run/systemd/system ]; then
    systemctl daemon-reload
    systemctl start linux-server-qr.timer
    if systemctl is-active --quiet linux-server.service; then
        systemctl restart linux-server.service
    fi
fi
