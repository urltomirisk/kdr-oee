#!/usr/bin/env bash
# После загрузки новой версии файлов: sudo bash deploy/update.sh
# Скрипт можно запускать сколько угодно раз: он обновляет пакеты, при необходимости добавляет службу приёма данных
# по сети (ingest_api.py) и маршрут /api/ в Caddy, затем перезапускает службы.
set -e
APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
APP_USER="${SUDO_USER:-ubuntu}"
# Права: папка и окружение должны принадлежать пользователю приложения (иначе pip не сможет обновить пакеты)
chown -R "$APP_USER":"$APP_USER" "$APP_DIR"
sudo -u "$APP_USER" "$APP_DIR/.venv/bin/pip" install -r "$APP_DIR/requirements.txt" -q

# Ключ доступа для приёма данных по сети (создаётся один раз, лежит в .env, в репозиторий не попадает)
touch "$APP_DIR/.env"
if ! grep -q '^KDR_INGEST_KEY=' "$APP_DIR/.env"; then
  echo "KDR_INGEST_KEY=$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')" >> "$APP_DIR/.env"
  echo "Создан ключ приёма данных (KDR_INGEST_KEY в $APP_DIR/.env)."
fi

# Служба приёма данных по сети
if [ ! -f /etc/systemd/system/kdr-ingest.service ]; then
cat > /etc/systemd/system/kdr-ingest.service <<UNIT
[Unit]
Description=Priem dannyh so stankov (KDR OEE)
After=network.target

[Service]
User=$APP_USER
WorkingDirectory=$APP_DIR
EnvironmentFile=-$APP_DIR/.env
ExecStart=$APP_DIR/.venv/bin/python ingest_api.py --host 127.0.0.1 --port 8502
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable kdr-ingest
fi

# Маршрут /api/ в Caddy (если ещё не добавлен): /api/* → приём данных, остальное → приложение
if [ -f /etc/caddy/Caddyfile ] && ! grep -q '/api/\*' /etc/caddy/Caddyfile; then
  DOMAIN="$(head -1 /etc/caddy/Caddyfile | awk '{print $1}')"
  cp /etc/caddy/Caddyfile /etc/caddy/Caddyfile.bak
  cat > /etc/caddy/Caddyfile <<CADDY
$DOMAIN {
    encode gzip
    handle /api/* {
        reverse_proxy 127.0.0.1:8502
    }
    handle {
        reverse_proxy 127.0.0.1:8501
    }
}
CADDY
  systemctl reload caddy && echo "Маршрут /api/ добавлен в Caddy."
fi

systemctl restart kdr-oee && echo "Приложение перезапущено."
systemctl restart kdr-ingest && echo "Приём данных по сети перезапущен."
