# Деплой на Oracle Cloud Free + адрес DuckDNS

Время: около 30–40 минут. Нужны: аккаунт Oracle Cloud (с банковской картой для проверки, деньги не списываются на Always Free), аккаунт duckdns.org.

## 1. Виртуальная машина в Oracle
1. cloud.oracle.com → Compute → Instances → Create instance.
2. Image: **Ubuntu 24.04** (нужен Python 3.12, как у нас на компьютере).
3. Shape: Ampere `VM.Standard.A1.Flex`, 2 OCPU и 12 GB (Always Free). Если пишет «Out of capacity», попробуйте позже или другую Availability domain; запасной вариант — `VM.Standard.E2.1.Micro` (1 GB, медленнее, но работает).
4. Networking: оставьте «Assign a public IPv4 address».
5. SSH keys: **Save private key** (файл `.key`), без него зайти нельзя. Сохраните в безопасное место.
6. Create. Через 1–3 минуты появится **Public IP address**, запишите его.

## 2. Открыть порты 80 и 443 в сети Oracle
Instance → Primary VNIC → Subnet → Security Lists → Default Security List → Add Ingress Rules: Source CIDR `0.0.0.0/0`, Protocol TCP, Destination port `80`; и ещё одно правило для `443`.
(В самой Ubuntu порты откроет скрипт.)

## 3. Адрес DuckDNS
1. duckdns.org → войти → в поле sub domain ввести имя, например `kdr-oee` → add domain.
2. В поле current ip вставить Public IP машины → update ip.
Адрес будет `kdr-oee.duckdns.org`.
(Без DuckDNS подойдёт адрес вида `1-2-3-4.sslip.io` для IP 1.2.3.4 — он работает сразу.)

## 4. Подключиться и загрузить проект (PowerShell на вашем компьютере)
```powershell
ssh -i C:\путь\к\ключу.key ubuntu@PUBLIC_IP
```
(Если пишет про права на ключ: ПКМ по файлу → Свойства → Безопасность, оставить доступ только себе.)
В другом окне PowerShell загрузить архив проекта:
```powershell
scp -i C:\путь\к\ключу.key C:\путь\к\kdr-oee.zip ubuntu@PUBLIC_IP:~
```

## 5. Установка (в окне ssh)
```bash
sudo apt-get install -y unzip
unzip -o kdr-oee.zip -d kdr-oee
cd kdr-oee
bash deploy/setup.sh kdr-oee.duckdns.org
```
Скрипт сам: поставит Python-пакеты, создаст службу (она переживёт перезагрузку), откроет порты, поставит Caddy и выпустит HTTPS-сертификат.
Пароль администратора скрипт сгенерирует и запишет в `~/kdr-oee/.env` (`cat .env`).

## 6. Проверка
Откройте https://kdr-oee.duckdns.org, войдите под `master` / `master123`.
Если не открывается: `sudo journalctl -u kdr-oee -n 50` и `sudo journalctl -u caddy -n 50`; чаще всего дело в правилах порта 80/443 в Security List или в DuckDNS (IP не тот).

## Обновление после правок
Загрузить новый zip, на сервере: `unzip -o kdr-oee.zip; cd kdr-oee; sudo bash deploy/update.sh`. Скрипт обновит пакеты, при первом запуске добавит службу приёма данных по сети (порт 8502, маршрут `/api/` в Caddy, ключ `KDR_INGEST_KEY` в `.env`) и перезапустит службы.
Причины остановок (`decisions/`), пользователи и журнал (`app_data/`) и `.env` в архив не попадают и не затираются.

## Для безопасности
- Демо-пароли `master123`, `operator123`, `manager123` оставляйте только на время показа жюри; в «Пользователи» (вход под admin) смените пароли или создайте новые учётные записи.
- Ключ языковой модели вписывается в `.env` на сервере, в репозиторий и архив не попадает.

- Демо-режим (вход без пароля) включён по умолчанию, чтобы жюри открывало сайт без учётных данных. Для рабочего пилота добавьте в `.env` строку `KDR_DEMO_MODE=0` и перезапустите службу: включится вход по паролю.
- Приём данных по сети защищён ключом `X-API-Key` (`KDR_INGEST_KEY` в `.env`, сервер без ключа не запускается).
