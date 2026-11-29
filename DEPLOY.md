# Deployment Guide — Oracle Cloud Free Tier (ARM64)

## 1. Створення інстансу

1. Зайди в [Oracle Cloud Console](https://cloud.oracle.com/)
2. **Compute → Instances → Create Instance**
3. **Image:** Ubuntu 22.04 (ARM64, Ampere Altra)
4. **Shape:** VM.Standard.A1.Flex (4 OCPU, 24GB RAM) — безкоштовно
5. **SSH Key:** додай свій публічний ключ (або створи новий)
6. **Boot Volume:** 200GB (максимум безкоштовно)
7. Натисни **Create** — інстанс піднімається за 1-2 хвилини

## 2. Перше підключення

```bash
ssh ubuntu@<public-ip>
# або якщо окремий користувач:
ssh opc@<public-ip>
```

## 3. Налаштування системи

```bash
# Оновлення
sudo apt update && sudo apt upgrade -y

# Python + venv
sudo apt install -y python3.11 python3.11-venv python3-pip git

# Перевірка архітектури (має бути aarch64/ARM64)
uname -m
```

## 4. Клонування проєкту

```bash
git clone <твій-репозиторій>
cd crypto_alert

# Створення venv
python3.11 -m venv .venv
source .venv/bin/activate

# Встановлення залежностей
pip install -r requirements.txt
```

## 5. Конфігурація

```bash
# Копіюємо шаблон конфігу
cp config.yaml config.local.yaml

# Редагуємо з твоїми реальними даними
nano config.local.yaml
```

**Зміни в `config.local.yaml`:**
- `telegram.api_id` / `telegram.api_hash` — з my.telegram.org
- `ai.api_key` — Gemini API key
- `pushover.user_key` / `pushover.api_token` — з pushover.net
- `telegram.channels` — твої канали
- `pushover.enabled: true` — коли готовий до справжніх сповіщень

## 6. Перший запуск (авторизація Telegram)

```bash
source .venv/bin/activate
python main.py config.local.yaml
```

Перший запуск попросить:
- Номер телефону (з країнкою, напр. `+380xxxxxxxxx`)
- Код підтвердження (приходить у Telegram)
- Якщо є 2FA — пароль

**Важливо:** після авторизації створиться файл `session/crypto_alert.session`. Не видаляй його — на ньому зберігається сесія.

Натисни Ctrl+C для зупинки.

## 7. systemd Service (автозапуск)

Створи файл `/etc/systemd/system/crypto-alert.service`:

```ini
[Unit]
Description=Crypto Opportunity Alert Bot
After=network.target

[Service]
Type=simple
User=ubuntu
WorkingDirectory=/home/ubuntu/crypto_alert
Environment="PATH=/home/ubuntu/crypto_alert/.venv/bin"
ExecStart=/home/ubuntu/crypto_alert/.venv/bin/python main.py config.local.yaml
Restart=always
RestartSec=10
StandardOutput=journal
StandardError=journal

# Безпека
NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
```

Або створи через sudo tee:

```bash
sudo tee /etc/systemd/system/crypto-alert.service << 'EOF'
[Unit]
Description=Crypto Opportunity Alert Bot
After=network.target

[Service]
Type=simple
User=ubuntu
WorkingDirectory=/home/ubuntu/crypto_alert
Environment="PATH=/home/ubuntu/crypto_alert/.venv/bin"
ExecStart=/home/ubuntu/crypto_alert/.venv/bin/python main.py config.local.yaml
Restart=always
RestartSec=10
StandardOutput=journal
StandardError=journal

NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
EOF
```

Активуй та запусти:

```bash
sudo systemctl daemon-reload
sudo systemctl enable crypto-alert.service
sudo systemctl start crypto-alert.service
```

## 8. Перевірка роботи

```bash
# Статус
sudo systemctl status crypto-alert.service

# Логи в реальному часі
sudo journalctl -u crypto-alert.service -f

# Останні 100 рядків
sudo journalctl -u crypto-alert.service -n 100
```

## 9. Оновлення

```bash
cd ~/crypto_alert
git pull
source .venv/bin/active
pip install -r requirements.txt
sudo systemctl restart crypto-alert.service
```

## 10. Моніторинг

```bash
# Можна додати простенький health-check
# Перевірка що процес живий кожні 5 хвилин:
sudo systemctl is-active crypto-alert.service
```

**Що відбувається при рестарті VPS:**
- systemd автоматично запускає бот
- Telegram session файл зберігається на persistent диску — не треба авторизуватися заново
- SQLite база даних теж persistent — історія повідомлень зберігається

## 11. Безпека

- API-ключі зберігаються в `config.local.yaml` — не коміть його в git
- `.gitignore` вже має `*.yaml` локальні конфіги
- SSH ключ краще за пароль
- Фаєвол не потрібен (бот вихідний, не слухає порти)
