# Deployment Guide — Railway.app

## 1. Підготовка репозиторію

Переконайся, що всі файли закомічені в git:
```bash
git add .
git commit -m "Prepare for Railway deployment"
git push
```

## 2. Створення проєкту на Railway

### Варіант A: Через CLI (найшвидше)

```bash
# Встанови Railway CLI
npm i -g @railway/cli

# Логін
railway login

# Ініціалізація
railway init
# → Choose: "Empty Project"
# → Назва: crypto-alert

# Деплой
railway up
```

### Варіант B: Через веб-інтерфейс

1. Зайди на [railway.app](https://railway.app)
2. **New Project** → **Deploy from GitHub repo**
3. Обери свій репозиторій
4. Railway автоматично виявить Python проєкт і задеплоїть

## 3. Змінні середовища (Environment Variables)

В Railway Dashboard: **Settings → Variables → Add Variable**

Додай ці змінні:

| Змінна | Значення | Де взяти |
|---------|-----------|----------|
| `CRYPTOALERT_TELEGRAM_API_ID` | твій API ID | [my.telegram.org/apps](https://my.telegram.org/apps) |
| `CRYPTOALERT_TELEGRAM_API_HASH` | твій API Hash | [my.telegram.org/apps](https://my.telegram.org/apps) |
| `CRYPTOALERT_AI_API_KEY` | Gemini API key | [aistudio.google.com/apikey](https://aistudio.google.com/apikey) |
| `CRYPTOALERT_PUSHOVER_USER_KEY` | Pushover User Key | [pushover.net](https://pushover.net) |
| `CRYPTOALERT_PUSHOVER_API_TOKEN` | Pushover API Token | [pushover.net](https://pushover.net) |
| `CRYPTOALERT_TELEGRAM_CHANNELS` | `["@channel1","@channel2"]` | JSON-масив твоїх каналів |
| `CRYPTOALERT_PUSHOVER_ENABLED` | `true` | Коли готовий до справжніх сповіщень |

### Приклад:

```
CRYPTOALERT_TELEGRAM_API_ID=12345678
CRYPTOALERT_TELEGRAM_API_HASH=abcdef1234567890abcdef
CRYPTOALERT_AI_API_KEY=AIzaSy...
CRYPTOALERT_PUSHOVER_USER_KEY=u7wP...
CRYPTOALERT_PUSHOVER_API_TOKEN=azG3...
CRYPTOALERT_TELEGRAM_CHANNELS=["@crypto_signals","@defi_alerts"]
CRYPTOALERT_PUSHOVER_ENABLED=true
```

**Важливо:** Railway НЕ підтримує файлову систему для persistent storage. Це означає:

- SQLite база даних (`alerts.db`) буде епіhemeral — втрачається при кожному redeploy
- Telegram session (`session/crypto_alert.session`) теж епіhemeral — при redeploy доведеться авторизуватися заново

**Для тестування** — це ок. Для production — розглянь Oracle або Hetzner (див. DEPLOY_ORACLE.md).

## 4. Перший запуск та авторизація Telegram

1. Після деплою натисни **Deployments** → останній деплой → **View Logs**
2. Якщо це перший запуск — бот виведе запит на номер телефону

**Ти не зможеш ввести телефон через Railway logs.** Тому:

### Варіант A: Авторизація локально, потім завантаження session

```bash
# Локально
python main.py config.yaml
# → Введи телефон + код → створиться session/crypto_alert.session

# Завантаж session на Railway
railway run bash
# Усередині Railway Shell:
cp /tmp/session/crypto_alert.session ./session/
exit

# Перезапусти
railway restart
```

### Варіант B: Railway Run (тимчасовий запуск з інтерактивним вводом)

```bash
railway run python main.py config.yaml
# Це запустить процес локально, але з env vars з Railway
# Ти зможеш ввести телефон + код
# Потім session файл потрібно завантажити назад на Railway
```

## 5. Налаштування Telegram Session на Railway

Після авторизації локально:

```bash
# Завантаж session файл
railway run bash -c "mkdir -p session"
railway run cp /workspace/session/crypto_alert.session session/
```

Або через Railway Dashboard:
1. **Volumes** → **New Volume** → назви `session`
2. Потім завантаж файл через CLI

## 6. Моніторинг

```bash
# Логи в реальному часі
railway logs -f

# Статус деплою
railway status
```

## 7. Оновлення

```bash
git push
# Railway автоматично задеплоїть нову версію
```

## 8. Розміщення (Scaling)

Free tier Railway обмежений:
- **512MB RAM** — достатньо для цього бота
- **Shared CPU** — не швидко, але працює

Якщо потрібно більше — онови план до $5/міс (Hobby).

## 9. Якщо Railway не підходить

- **Fly.io** — $5/міс, persistent volumes, Docker-first
- **Render Starter** — $7/міс, persistent disk $0.5/ГБ
- **Oracle Cloud** — безкоштовно (якщо пройде верифікація)
