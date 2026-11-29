#!/usr/bin/env bash
# После загрузки новой версии файлов: sudo bash deploy/update.sh
set -e
APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
sudo -u "${SUDO_USER:-ubuntu}" "$APP_DIR/.venv/bin/pip" install -r "$APP_DIR/requirements.txt" -q
systemctl restart kdr-oee && echo "Приложение перезапущено."
