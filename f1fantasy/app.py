"""Веб-сервер мини-приложения + Telegram-бот в одном процессе.

Запуск: python -m f1fantasy.app
Переменные окружения:
  BOT_TOKEN      — токен бота от @BotFather (без него запускается только веб-сервер)
  WEBAPP_URL     — публичный HTTPS-адрес мини-приложения, напр. https://f1.example.com
  PORT           — порт веб-сервера (8080)
  REQUIRE_AUTH   — 1: API принимает только запросы из Telegram (проверка initData)
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import mimetypes
import os
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .service import Engine

log = logging.getLogger("f1fantasy")
WEBAPP_DIR = Path(__file__).resolve().parent.parent / "webapp"


# ------------------------------------------------------------------ проверка Telegram initData


def check_init_data(init_data: str, bot_token: str, max_age: int = 24 * 3600) -> dict | None:
    """Проверка подписи initData по алгоритму Telegram. Возвращает данные пользователя или None."""
    if not init_data or not bot_token:
        return None
    pairs = dict(urllib.parse.parse_qsl(init_data, keep_blank_values=True))
    received = pairs.pop("hash", "")
    check_string = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    calc = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calc, received):
        return None
    if max_age and time.time() - int(pairs.get("auth_date", "0")) > max_age:
        return None
    return json.loads(pairs.get("user", "{}"))


# ------------------------------------------------------------------ HTTP


class Handler(BaseHTTPRequestHandler):
    engine: Engine
    bot_token: str = ""
    require_auth: bool = False
    server_version = "f1fantasy"

    def log_message(self, fmt, *args):
        log.info("%s %s", self.address_string(), fmt % args)

    def _send(self, code: int, body: bytes, ctype: str, cache: str = "no-store"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def _authorized(self) -> bool:
        if not self.require_auth:
            return True
        return check_init_data(self.headers.get("X-Telegram-Init-Data", ""), self.bot_token) is not None

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        if path == "/health":
            return self._json(200, {"ok": True})
        if path == "/api/state":
            if not self._authorized():
                return self._json(401, {"error": "Откройте приложение из Telegram"})
            try:
                return self._json(200, self.engine.state())
            except Exception as e:
                log.exception("state")
                return self._json(503, {"error": f"Данные F1 Fantasy недоступны: {e}"})
        return self._static(path)

    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path
        if path != "/api/optimize":
            return self._json(404, {"error": "not found"})
        if not self._authorized():
            return self._json(401, {"error": "Откройте приложение из Telegram"})
        try:
            length = min(int(self.headers.get("Content-Length") or 0), 64 * 1024)
            req = json.loads(self.rfile.read(length) or b"{}")
            return self._json(200, self.engine.optimize(req))
        except ValueError as e:
            return self._json(400, {"error": str(e)})
        except Exception as e:
            log.exception("optimize")
            return self._json(500, {"error": f"Не удалось посчитать состав: {e}"})

    def _static(self, path: str):
        rel = path.lstrip("/") or "index.html"
        target = (WEBAPP_DIR / rel).resolve()
        inside = WEBAPP_DIR in target.parents  # защита от ../
        if not inside or not target.is_file():
            target = WEBAPP_DIR / "index.html"
        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype.endswith("javascript"):
            ctype += "; charset=utf-8"
        cache = "no-cache" if target.name == "index.html" else "public, max-age=300"
        self._send(200, target.read_bytes(), ctype, cache)


# ------------------------------------------------------------------ Telegram-бот (long polling)


class Bot:
    def __init__(self, token: str, webapp_url: str, engine: Engine):
        self.api = f"https://api.telegram.org/bot{token}"
        self.url = webapp_url.rstrip("/") + "/"
        self.engine = engine
        self.offset = 0

    def call(self, method: str, **params):
        data = json.dumps(params).encode()
        req = urllib.request.Request(f"{self.api}/{method}", data=data, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read())["result"]

    def setup(self):
        self.call(
            "setMyCommands",
            commands=[
                {"command": "start", "description": "Открыть помощника"},
                {"command": "lineup", "description": "Лучший состав на ближайший этап"},
            ],
        )
        self.call("setChatMenuButton", menu_button={"type": "web_app", "text": "Состав", "web_app": {"url": self.url}})

    def lineup_text(self) -> str:
        st = self.engine.state()
        res = self.engine.optimize({"profiles": True})
        by_id = {p["id"]: p for p in st["players"]}
        lu = res["lineups"][0]
        lines = [f"🏁 {st['gameday']['name']} — лучший состав (бюджет {res['budget']:.1f} $M)", ""]
        for d in lu["drivers"]:
            p = by_id[d["id"]]
            boost = f"  DRS ×{d['boost']}" if d["boost"] > 1 else ""
            lines.append(f"{p['code']}  {p['price']:.1f}  → {p['expected']:.1f}{boost}")
        for c in lu["constructors"]:
            p = by_id[c["id"]]
            lines.append(f"{p['name']}  {p['price']:.1f}  → {p['expected']:.1f}")
        lines += ["", f"Прогноз: {lu['expected']:.1f} ± {lu['std']:.0f} очк., стоимость {lu['cost']:.1f} $M"]
        # другие стратегии — коротко, одной строкой каждая
        for pr in res.get("profiles", []):
            if pr["key"] == "optimal":
                continue
            plu = pr["lineup"]
            codes = [by_id[d["id"]]["code"] + (f"×{d['boost']}" if d["boost"] > 1 else "") for d in plu["drivers"]]
            codes += [by_id[c["id"]]["name"] for c in plu["constructors"]]
            lines += ["", f"{pr['name']}: {plu['expected']:.1f} ± {plu['std']:.0f} очк., {plu['cost']:.1f} $M", ", ".join(codes)]
        lines += ["", "Свой состав и трансферы — в приложении."]
        return "\n".join(lines)

    def handle(self, upd: dict):
        msg = upd.get("message") or {}
        text = (msg.get("text") or "").strip()
        chat = (msg.get("chat") or {}).get("id")
        if not chat or not text.startswith("/"):
            return
        kb = {"inline_keyboard": [[{"text": "Открыть помощника", "web_app": {"url": self.url}}]]}
        cmd = text.split()[0].split("@")[0]
        if cmd == "/lineup":
            try:
                body = self.lineup_text()
            except Exception as e:
                body = f"Не удалось посчитать состав: {e}"
            self.call("sendMessage", chat_id=chat, text=body, reply_markup=kb)
        else:
            self.call(
                "sendMessage",
                chat_id=chat,
                text="Подберу оптимальный состав F1 Fantasy на ближайший этап: официальные цены и очки, темп в практиках, погода и новости.\n\nОткройте приложение кнопкой ниже или командой /lineup.",
                reply_markup=kb,
            )

    def run(self):
        while True:
            try:
                self.setup()
                break
            except Exception as e:
                log.warning("bot setup failed: %s", e)
                time.sleep(10)
        log.info("bot started")
        while True:
            try:
                updates = self.call("getUpdates", offset=self.offset, timeout=50, allowed_updates=["message"])
                for u in updates:
                    self.offset = u["update_id"] + 1
                    try:
                        self.handle(u)
                    except Exception:
                        log.exception("handle update")
            except Exception as e:
                log.warning("getUpdates: %s", e)
                time.sleep(5)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    token = os.environ.get("BOT_TOKEN", "")
    url = os.environ.get("WEBAPP_URL", "")
    port = int(os.environ.get("PORT", "8080"))
    engine = Engine()

    Handler.engine = engine
    Handler.bot_token = token
    Handler.require_auth = os.environ.get("REQUIRE_AUTH") == "1" and bool(token)

    # прогрев кэша в фоне, чтобы первый пользователь не ждал загрузки сезона
    threading.Thread(target=lambda: _warm(engine), daemon=True).start()
    if token and url:
        threading.Thread(target=Bot(token, url, engine).run, daemon=True).start()
    else:
        log.warning("BOT_TOKEN/WEBAPP_URL не заданы — запускаю только веб-сервер")
    srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    log.info("listening on :%d", port)
    srv.serve_forever()


def _warm(engine: Engine):
    try:
        engine.state()
    except Exception as e:
        log.warning("warmup: %s", e)


if __name__ == "__main__":
    main()
