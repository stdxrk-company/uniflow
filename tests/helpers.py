"""Общие помощники тестов: копия проекта во временной папке, запуск server.py,
поддельный OpenAI API. Настоящий ключ и настоящий OpenAI в тестах не используются."""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP_FILES = ("server.py", "uniflow.html", "system_prompt.md")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def make_site(with_tests=False):
    """Копия сайта во временной папке — без .env, чтобы настоящий ключ не попал в тесты."""
    d = tempfile.mkdtemp(prefix="uniflow-test-")
    for f in APP_FILES:
        shutil.copy(os.path.join(ROOT, f), d)
    if with_tests:
        shutil.copytree(os.path.join(ROOT, "tests"), os.path.join(d, "tests"),
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    return d


class FakeOpenAI:
    """Мини-сервер вместо api.openai.com: запоминает запросы, отвечает заданным ответом."""

    def __init__(self):
        self.requests = []
        self.status = 200
        self.reply = {"id": "chatcmpl-test", "model": "gpt-4o-mini-2024-07-18",
                      "choices": [{"index": 0, "message": {"role": "assistant", "content": "Тестовый ответ"}}]}
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                outer.requests.append({"path": self.path, "headers": dict(self.headers), "body": body})
                data = json.dumps(outer.reply if outer.status == 200 else
                                  {"error": {"message": "fake error %d" % outer.status}}).encode()
                self.send_response(outer.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass

        self.port = free_port()
        self.srv = ThreadingHTTPServer(("127.0.0.1", self.port), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = "http://127.0.0.1:%d/v1/chat/completions" % self.port

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class SiteServer:
    """Запускает server.py из папки site_dir с заданными переменными окружения."""

    def __init__(self, site_dir, **env):
        self.port = free_port()
        e = {k: v for k, v in os.environ.items() if not k.startswith("OPENAI_")}
        e.update(PORT=str(self.port), PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
        e.update(env)
        self.proc = subprocess.Popen([sys.executable, "server.py", "--no-browser"], cwd=site_dir, env=e,
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.base = "http://127.0.0.1:%d" % self.port
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                urllib.request.urlopen(self.base + "/api/status", timeout=1).read()
                return
            except Exception:
                if self.proc.poll() is not None:
                    raise RuntimeError("server.py завершился: " + self.proc.stdout.read().decode("utf-8", "replace"))
                time.sleep(0.1)
        self.close()
        raise RuntimeError("server.py не запустился за 15 секунд")

    def close(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        if self.proc.stdout:
            self.proc.stdout.close()
