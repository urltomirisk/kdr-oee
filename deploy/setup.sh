#!/usr/bin/env bash
# Установка «Разбор смены» на Ubuntu (Oracle Cloud Free). Запуск из папки deploy:
#   sudo bash setup.sh kdr-oee.duckdns.org
set -euo pipefail
DOMAIN="${1:?Укажите адрес сайта, например: sudo bash setup.sh kdr-oee.duckdns.org}"
APP_USER="${SUDO_USER:-ubuntu}"
APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"

echo "== Пакеты"
apt-get update -y
apt-get install -y python3-venv python3-pip unzip curl debian-keyring debian-archive-keyring apt-transport-https iptables-persistent
if ! command -v caddy >/dev/null; then
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' > /etc/apt/sources.list.d/caddy-stable.list
  apt-get update -y && apt-get install -y caddy
fi

echo "== Порты 80 и 443 в системном файрволе Ubuntu"
for p in 80 443; do
  iptables -C INPUT -p tcp --dport $p -j ACCEPT 2>/dev/null || iptables -I INPUT 5 -p tcp --dport $p -j ACCEPT
done
netfilter-persistent save

echo "== Python-окружение"
sudo -u "$APP_USER" python3 -m venv "$APP_DIR/.venv"
sudo -u "$APP_USER" "$APP_DIR/.venv/bin/pip" install --upgrade pip
sudo -u "$APP_USER" "$APP_DIR/.venv/bin/pip" install -r "$APP_DIR/requirements.txt"
sudo -u "$APP_USER" "$APP_DIR/.venv/bin/python" "$APP_DIR/oee_calc.py" | tail -3

echo "== Служба приложения"
cat > /etc/systemd/system/kdr-oee.service <<UNIT
[Unit]
Description=Razbor smeny (KDR OEE)
After=network.target

[Service]
User=$APP_USER
WorkingDirectory=$APP_DIR
EnvironmentFile=-$APP_DIR/.env
ExecStart=$APP_DIR/.venv/bin/streamlit run app.py --server.port 8501 --server.address 127.0.0.1 --server.headless true --browser.gatherUsageStats false
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now kdr-oee

echo "== Приём данных по сети (ключ в .env, служба kdr-ingest)"
touch "$APP_DIR/.env"
grep -q '^KDR_INGEST_KEY=' "$APP_DIR/.env" || echo "KDR_INGEST_KEY=$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')" >> "$APP_DIR/.env"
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
systemctl enable --now kdr-ingest

echo "== HTTPS (Caddy) для $DOMAIN"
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
systemctl restart caddy
echo
echo "Готово. Откройте https://$DOMAIN (сертификат появится за 10-60 секунд)."
echo "Логи приложения: sudo journalctl -u kdr-oee -f"
