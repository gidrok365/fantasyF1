# Деплой бота и мини-приложения на VPS

## Быстро: одна команда

Зайдите на сервер по SSH и выполните:

```bash
curl -fsSL https://raw.githubusercontent.com/gidrok365/fantasyF1/claude/festive-allen-85l8sz/deploy/install.sh | sudo bash
```

Скрипт поставит Docker, скачает приложение в `/opt/fantasyF1`, спросит токен бота (и проверит его),
предложит бесплатный домен `<IP>.sslip.io`, откроет порты, запустит всё и выдаст ссылку на бота.
Если репозиторий приватный — добавьте токен GitHub с правом чтения:
`curl -fsSL -H "Authorization: token ghp_..." https://raw.githubusercontent.com/.../install.sh | sudo GH_TOKEN=ghp_... bash`.

## Вручную

Нужно: VPS с Ubuntu/Debian, открытые порты 80 и 443, Docker.

## 1. Бот

1. В Telegram откройте @BotFather → `/newbot` → получите токен.
2. Мини-приложение откроется кнопкой «Состав» у поля ввода — бот настроит её сам при запуске.
   (По желанию: @BotFather → `/newapp`, чтобы приложение открывалось по ссылке `t.me/<бот>/<имя>`.)

## 2. Домен

Telegram открывает мини-приложения только по HTTPS, поэтому нужен домен с A-записью на IP сервера.
Если домена нет — используйте `<ваш-IP-через-дефисы>.sslip.io`, например `203-0-113-10.sslip.io`:
он сразу указывает на ваш IP, а Caddy выпустит для него сертификат Let's Encrypt.

## 3. Запуск

```bash
curl -fsSL https://get.docker.com | sh          # если Docker ещё не установлен
git clone -b claude/festive-allen-85l8sz https://github.com/gidrok365/fantasyF1
cd fantasyF1
cp .env.example .env && nano .env              # BOT_TOKEN и DOMAIN
docker compose up -d --build
docker compose logs -f app                     # ждём «bot started» и «listening on :8080»
```

Проверка: откройте `https://ВАШ_ДОМЕН/health` → `{"ok": true}`, затем напишите боту `/start`.

## Обновление

```bash
cd fantasyF1 && git pull && docker compose up -d --build
```

## Если что-то не так

- `docker compose logs caddy` — ошибки сертификата: проверьте A-запись и что порты 80/443 открыты (`ufw allow 80,443/tcp`).
- В приложении «Откройте приложение из Telegram» — вы открыли его в браузере при `REQUIRE_AUTH=1`; это нормально.
- Первый запуск после старта контейнера загружает данные сезона ~30 секунд, дальше всё из кэша.
