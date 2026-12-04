"""UniFlow — локальный сервер.

Запуск:  python server.py
Открыть: http://localhost:8000/uniflow.html

Что делает:
  * раздаёт файлы сайта из этой папки;
  * читает OPENAI_API_KEY из .env.local (или .env) и проксирует запросы AI chat
    в OpenAI API, поэтому ключ остаётся на сервере и не попадает в браузер;
    модель — OPENAI_MODEL (по умолчанию gpt-4o-mini);
  * добавляет системный промпт из system_prompt.md (правится без перезапуска);
  * никогда не отдаёт .env*, server.py и другие скрытые файлы.

Нужен только Python 3.8+, без сторонних библиотек.
"""
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.abspath(__file__))


def load_env(path):
    """Простой парсер .env: KEY=VALUE, комментарии с #, кавычки снимаются."""
    env = {}
    try:
        with open(path, encoding="utf-8-sig") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    except FileNotFoundError:
        pass
    return env


def merged_env(root):
    """.env.local важнее .env; пустые значения (например, «OPENAI_API_KEY=») не перекрывают заполненные."""
    env = {}
    for name in (".env", ".env.local"):
        env.update({k: v for k, v in load_env(os.path.join(root, name)).items() if v})
    return env


# переменные окружения важнее обоих файлов
ENV = merged_env(ROOT)
cfg = lambda k, d="": os.environ.get(k) or ENV.get(k) or d

PROVIDER = "openai"
API_KEY = cfg("OPENAI_API_KEY")
if API_KEY in ("sk-...", "sk-your-key-here"):  # заглушка из примера — не ключ
    API_KEY = ""
MODEL = cfg("OPENAI_MODEL", "gpt-4o-mini")
UPSTREAM = cfg("OPENAI_URL", "https://api.openai.com/v1/chat/completions")
PORT = int(cfg("PORT", "8000"))
# Локально — только этот компьютер; на хостинге (Render задаёт RENDER=true) — все интерфейсы
CLOUD = bool(os.environ.get("RENDER"))
HOST = cfg("HOST", "0.0.0.0" if CLOUD else "127.0.0.1")
PROMPT_FILE = os.path.join(ROOT, "system_prompt.md")
# Отдаются только файлы сайта. .env*, *.py, *.md и прочее закрыты даже при обходе
# через %2E, другой регистр или точку в конце имени (Windows их игнорирует).
SERVED_EXT = {".html", ".css", ".js", ".json", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico", ".webp", ".woff", ".woff2"}


def system_prompt():
    try:
        with open(PROMPT_FILE, encoding="utf-8") as f:
            return f.read().strip()
    except FileNotFoundError:
        return "Ты — AI-советник UniFlow. Помогай студенту с расписанием, используй только данные ниже."


def reasoning_model(model):
    """o1/o3/o4-mini/gpt-5 не принимают temperature."""
    m = model.lower()
    return m.startswith(("o1", "o3", "o4", "gpt-5"))


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=ROOT, **kw)

    def _json(self, code, obj):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _hidden(self):
        path = urllib.parse.unquote(self.path.split("?", 1)[0].split("#", 1)[0])
        parts = [p for p in path.replace("\\", "/").split("/") if p]
        if any(p.startswith(".") or p.endswith((".", " ")) or ":" in p for p in parts):
            return True
        if parts and not os.path.isdir(self.translate_path(self.path)):
            return os.path.splitext(parts[-1].lower())[1] not in SERVED_EXT
        return False

    def do_GET(self):
        if self.path.startswith("/api/status"):
            return self._json(200, {"ai": bool(API_KEY), "model": MODEL, "provider": PROVIDER})
        if self._hidden():
            return self.send_error(404)
        if self.path in ("/", "/index.html"):
            self.send_response(302)
            self.send_header("Location", "/uniflow.html")
            self.end_headers()
            return
        return super().do_GET()

    def do_HEAD(self):
        if self._hidden():
            return self.send_error(404)
        return super().do_HEAD()

    def do_POST(self):
        if not self.path.startswith("/api/chat"):
            return self.send_error(404)
        if not API_KEY:
            return self._json(503, {"error": {"message": "ключ не задан: впишите OPENAI_API_KEY в .env или .env.local"}})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 200_000:
                return self._json(413, {"error": {"message": "слишком большой запрос"}})
            req = json.loads(self.rfile.read(n) or b"{}")
        except (ValueError, json.JSONDecodeError):
            return self._json(400, {"error": {"message": "некорректный JSON"}})

        # Системный промпт задаёт сервер; от браузера принимаем только реплики и данные студента
        context = str(req.get("context") or "")[:20000]
        msgs = [
            {"role": m.get("role"), "content": str(m.get("content", ""))[:4000]}
            for m in (req.get("messages") or [])[-12:]
            if isinstance(m, dict) and m.get("role") in ("user", "assistant")
        ]
        system = system_prompt() + ("\n\n# ДАННЫЕ СТУДЕНТА\n" + context if context else "")
        limit = min(int(req.get("max_tokens", 700)), 1500)
        body = {
            "model": MODEL,
            "messages": [{"role": "system", "content": system}] + msgs,
            "max_completion_tokens": limit,
        }
        if not reasoning_model(MODEL):
            body["temperature"] = 0.3

        up = urllib.request.Request(
            UPSTREAM,
            data=json.dumps(body).encode("utf-8"),
            method="POST",
            headers={
                "Authorization": "Bearer " + API_KEY,
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(up, timeout=60) as r:
                return self._json(r.status, json.loads(r.read() or b"{}"))
        except urllib.error.HTTPError as e:
            try:
                payload = json.loads(e.read() or b"{}")
            except json.JSONDecodeError:
                payload = {"error": {"message": "HTTP %d" % e.code}}
            return self._json(e.code, payload)
        except Exception as e:  # сеть, таймаут
            return self._json(502, {"error": {"message": "OpenAI недоступен: %s" % e}})

    def log_message(self, fmt, *args):
        sys.stderr.write("  %s\n" % (fmt % args))


def main():
    url = "http://localhost:%d/uniflow.html" % PORT
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    print("UniFlow запущен: %s" % url)
    print("AI: %s" % ("OpenAI, модель %s (ключ из .env)" % MODEL if API_KEY else "ключа нет — чат в демо-режиме (впишите OPENAI_API_KEY в .env.local)"))
    print("Остановить: Ctrl+C")
    if "--no-browser" not in sys.argv and not CLOUD:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nОстановлено.")


if __name__ == "__main__":
    main()
