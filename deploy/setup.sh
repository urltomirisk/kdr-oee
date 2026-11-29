#!/usr/bin/env bash
# Установка «Разбор смены» на Ubuntu 24.04 (Oracle Cloud Free): Python, служба systemd, Caddy с HTTPS.
# Запуск из папки проекта:  bash deploy/setup.sh kdr-oee.duckdns.org
set -euo pipefail

DOMAIN="${1:-}"
if [ -z "$DOMAIN" ]; then
  echo "Укажите адрес сайта, например: bash deploy/setup.sh kdr-oee.duckdns.org"; exit 1
fi
APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
RUN_USER="$(whoami)"

echo "== 1/6 Пакеты"
sudo apt-get update -y
sudo apt-get install -y python3-venv python3-pip curl gpg debian-keyring debian-archive-keyring apt-transport-https unzip
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y iptables-persistent

echo "== 2/6 Python-окружение"
cd "$APP_DIR"
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt

echo "== 3/6 Файл с секретами (.env)"
if [ ! -f .env ]; then
  ADMIN_PW="$(python3 -c 'import secrets;print(secrets.token_urlsafe(9))')"
  cat > .env <<ENV
AI_MODE=auto
# OPENAI_API_KEY=вставьте_ключ_если_есть
# OPENAI_MODEL=gpt-4o-mini
KDR_ADMIN_PASSWORD=$ADMIN_PW
ENV
  chmod 600 .env
  echo "Пароль администратора сохранён в $APP_DIR/.env (строка KDR_ADMIN_PASSWORD)"
fi

echo "== 4/6 Служба systemd"
sudo tee /etc/systemd/system/kdr-oee.service >/dev/null <<UNIT
[Unit]
Description=Razbor smeny (Streamlit)
After=network.target

[Service]
User=$RUN_USER
WorkingDirectory=$APP_DIR
EnvironmentFile=-$APP_DIR/.env
ExecStart=$APP_DIR/.venv/bin/streamlit run app.py --server.address 127.0.0.1 --server.port 8501 --server.headless true --browser.gatherUsageStats false
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
UNIT
sudo systemctl daemon-reload
sudo systemctl enable --now kdr-oee
sudo systemctl restart kdr-oee

echo "== 5/6 Брандмауэр Ubuntu (порты 80 и 443)"
for p in 80 443; do
  sudo iptables -C INPUT -p tcp --dport "$p" -j ACCEPT 2>/dev/null || sudo iptables -I INPUT 1 -p tcp --dport "$p" -j ACCEPT
done
sudo netfilter-persistent save

echo "== 6/6 Caddy (HTTPS)"
if ! command -v caddy >/dev/null; then
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | sudo gpg --dearmor --yes -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' | sudo tee /etc/apt/sources.list.d/caddy-stable.list >/dev/null
  sudo apt-get update -y
  sudo apt-get install -y caddy
fi
sudo tee /etc/caddy/Caddyfile >/dev/null <<CADDY
$DOMAIN {
    encode gzip
    reverse_proxy 127.0.0.1:8501
}
CADDY
sudo systemctl restart caddy

echo
echo "Готово. Откройте https://$DOMAIN (сертификат выпускается до минуты)."
echo "Логи приложения:  sudo journalctl -u kdr-oee -f"
echo "Логи Caddy:       sudo journalctl -u caddy -f"
