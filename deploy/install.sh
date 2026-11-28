#!/usr/bin/env bash
# Установка бота и мини-приложения F1 Fantasy на VPS (Ubuntu/Debian).
# Запуск:  curl -fsSL https://raw.githubusercontent.com/gidrok365/fantasyF1/claude/festive-allen-85l8sz/deploy/install.sh | sudo bash
# Приватный репозиторий: добавьте GH_TOKEN=<токен GitHub с правом чтения> перед bash.
set -euo pipefail

REPO="gidrok365/fantasyF1"
BRANCH="${BRANCH:-claude/festive-allen-85l8sz}"
DIR="${DIR:-/opt/fantasyF1}"

say()  { printf '\n\033[1;32m▶ %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m! %s\033[0m\n' "$*"; }
die()  { printf '\033[1;31m✖ %s\033[0m\n' "$*" >&2; exit 1; }
ask()  { local v; read -r -p "$1" v </dev/tty; printf '%s' "$v"; }

[ "$(id -u)" -eq 0 ] || die "Запустите от root: ... | sudo bash"
command -v apt-get >/dev/null || die "Скрипт рассчитан на Ubuntu/Debian"

say "Устанавливаю git и curl"
apt-get update -qq
apt-get install -y -qq git curl ca-certificates >/dev/null

if ! command -v docker >/dev/null || ! docker compose version >/dev/null 2>&1; then
  say "Устанавливаю Docker"
  curl -fsSL https://get.docker.com | sh >/dev/null
fi
systemctl enable --now docker >/dev/null 2>&1 || true

say "Скачиваю приложение в $DIR"
if [ -n "${GH_TOKEN:-}" ]; then
  URL="https://x-access-token:${GH_TOKEN}@github.com/${REPO}.git"
else
  URL="https://github.com/${REPO}.git"
fi
if [ -d "$DIR/.git" ]; then
  git -C "$DIR" remote set-url origin "$URL"
  git -C "$DIR" fetch -q origin "$BRANCH"
  git -C "$DIR" checkout -q -B "$BRANCH" FETCH_HEAD
else
  GIT_TERMINAL_PROMPT=0 git clone -q -b "$BRANCH" "$URL" "$DIR" \
    || die "Не удалось скачать репозиторий. Он приватный: сделайте его публичным или запустите с GH_TOKEN=..."
fi
git -C "$DIR" remote set-url origin "https://github.com/${REPO}.git"  # не храним токен GitHub на диске
cd "$DIR"

# ---------------------------------------------------------------- токен бота
TOKEN="${BOT_TOKEN:-}"
if [ -f .env ] && [ -z "$TOKEN" ]; then
  TOKEN="$(grep -E '^BOT_TOKEN=' .env | cut -d= -f2- || true)"
  [ -n "$TOKEN" ] && say "Беру токен бота из существующего .env"
fi
while :; do
  if [ -z "$TOKEN" ]; then
    printf '\nВставьте токен бота от @BotFather (вид 123456789:AA...)\n'
    TOKEN="$(ask 'Токен: ')"
  fi
  TOKEN="$(printf '%s' "$TOKEN" | tr -d '[:space:]"')"
  ME="$(curl -fsS "https://api.telegram.org/bot${TOKEN}/getMe" 2>/dev/null || true)"
  BOT_USER="$(printf '%s' "$ME" | sed -n 's/.*"username":"\([^"]*\)".*/\1/p')"
  [ -n "$BOT_USER" ] && break
  warn "Telegram не принял токен — проверьте и вставьте ещё раз"
  TOKEN=""
done
say "Бот найден: @$BOT_USER"

# ---------------------------------------------------------------- домен
DOMAIN="${DOMAIN:-}"
if [ -z "$DOMAIN" ] && [ -f .env ]; then
  DOMAIN="$(grep -E '^DOMAIN=' .env | cut -d= -f2- || true)"
  case "$DOMAIN" in *example.com) DOMAIN="";; esac
fi
if [ -z "$DOMAIN" ]; then
  IP="$(curl -4 -fsS https://api.ipify.org 2>/dev/null || curl -4 -fsS https://ifconfig.me 2>/dev/null || true)"
  [ -n "$IP" ] || die "Не удалось узнать внешний IP сервера — задайте DOMAIN=... вручную"
  DEFAULT="${IP//./-}.sslip.io"
  printf '\nНужен домен для HTTPS. Если своего нет — нажмите Enter, возьму бесплатный %s\n' "$DEFAULT"
  DOMAIN="$(ask "Домен [$DEFAULT]: ")"
  DOMAIN="${DOMAIN:-$DEFAULT}"
fi
DOMAIN="${DOMAIN#https://}"; DOMAIN="${DOMAIN#http://}"; DOMAIN="${DOMAIN%%/*}"

umask 077
cat > .env <<EOF
BOT_TOKEN=${TOKEN}
DOMAIN=${DOMAIN}
REQUIRE_AUTH=1
EOF
say "Настройки сохранены в $DIR/.env"

# ---------------------------------------------------------------- порты
if command -v ufw >/dev/null && ufw status 2>/dev/null | grep -q "Status: active"; then
  say "Открываю порты 80 и 443 в ufw"
  ufw allow 80/tcp >/dev/null && ufw allow 443/tcp >/dev/null
fi
if ss -ltnp 2>/dev/null | grep -E ':(80|443)\s' | grep -vq docker-proxy; then
  warn "Порт 80 или 443 уже занят другой программой (nginx/apache?) — Caddy не сможет выпустить сертификат."
  warn "Остановите её (например: systemctl disable --now nginx) и перезапустите скрипт."
fi

# ---------------------------------------------------------------- запуск
say "Собираю и запускаю контейнеры (1–3 минуты)"
docker compose up -d --build

say "Жду HTTPS-сертификат и загрузку данных сезона"
for _ in $(seq 1 60); do
  if curl -fsS "https://${DOMAIN}/health" >/dev/null 2>&1; then
    OK=1; break
  fi
  sleep 5
done

if [ "${OK:-0}" = 1 ]; then
  say "Готово!"
  printf '  Приложение: https://%s\n  Бот:        https://t.me/%s — нажмите «Старт» или кнопку «Состав»\n\n' "$DOMAIN" "$BOT_USER"
else
  warn "Сайт https://$DOMAIN пока не отвечает. Частые причины:"
  warn "  • A-запись домена не указывает на этот сервер;"
  warn "  • у хостера закрыты порты 80/443 (проверьте фаервол в панели VPS)."
  warn "Логи: cd $DIR && docker compose logs caddy app"
fi
printf 'Обновить позже: curl -fsSL https://raw.githubusercontent.com/%s/%s/deploy/install.sh | sudo bash\n' "$REPO" "$BRANCH"
