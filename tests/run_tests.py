"""Запуск всех тестов UniFlow одной командой:

    python tests/run_tests.py            # серверные + браузерные (E2E) тесты
    python tests/run_tests.py --server   # только серверные
    python tests/run_tests.py --e2e      # только браузерные
    python tests/run_tests.py --e2e --grep "1 курс"   # только тесты с этим текстом

E2E-тесты идут в headless Chrome или Edge с отдельным временным профилем: данные в вашем
браузере не трогаются. Сайт поднимается из временной копии без .env, OpenAI подменён —
ключ не используется и не тратится. Нужны только Python 3.8+ и установленный Chrome или Edge.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from helpers import SiteServer, free_port, make_site  # noqa: E402

BROWSERS = [
    os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe"),
    os.path.expandvars(r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"),
    os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe"),
    os.path.expandvars(r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"),
    os.path.expandvars(r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"),
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser",
]


def find_browser():
    for b in [os.environ.get("BROWSER_BIN", "")] + BROWSERS:
        if b and os.path.isfile(b):
            return b
    return None


def run_server_tests():
    print("\n=== Серверные тесты (server.py) ===")
    suite = unittest.defaultTestLoader.discover(HERE, pattern="test_*.py")
    return unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful()


def run_e2e(grep=None, timeout=600):
    print("\n=== Браузерные тесты (tests/e2e.html) ===")
    browser = find_browser()
    if not browser:
        print("Chrome/Edge не найден — E2E пропущены (укажите путь в BROWSER_BIN).")
        return False
    result, got, current = {}, threading.Event(), [""]

    class Collector(BaseHTTPRequestHandler):
        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            data = json.loads(self.rfile.read(n) or b"{}")
            self.send_response(204)
            self.end_headers()
            if self.path == "/start":
                current[0] = data.get("name", "")
            elif self.path == "/progress":
                print("  %s %s (%d мс)" % ("✓" if data["ok"] else "✗", data["name"], data["ms"]), flush=True)
                if not data["ok"]:
                    print("      " + data["error"].replace("\n", "\n      "), flush=True)
            elif self.path == "/done":
                result.update(data)
                got.set()

        def log_message(self, *a):
            pass

    cport = free_port()
    collector = ThreadingHTTPServer(("127.0.0.1", cport), Collector)
    threading.Thread(target=collector.serve_forever, daemon=True).start()
    site = make_site(with_tests=True)
    profile = tempfile.mkdtemp(prefix="uniflow-browser-")
    srv = SiteServer(site)
    q = {"report": "http://127.0.0.1:%d/" % cport}
    if grep:
        q["grep"] = grep
    url = srv.base + "/tests/e2e.html?" + urllib.parse.urlencode(q)
    proc = subprocess.Popen([browser, "--headless=new", "--disable-gpu", "--no-first-run",
                             "--no-default-browser-check", "--disable-extensions",
                             "--disable-background-timer-throttling", "--disable-renderer-backgrounding",
                             "--window-size=1400,1000", "--user-data-dir=" + profile, url],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    t0 = time.time()
    try:
        if not got.wait(timeout):
            print("Тесты не завершились за %d с, последний начатый тест: %s" % (timeout, current[0]))
            return False
    finally:
        proc.kill()
        proc.wait(10)
        srv.close()
        collector.shutdown()
        time.sleep(0.5)
        shutil.rmtree(profile, ignore_errors=True)
        shutil.rmtree(site, ignore_errors=True)
    if result.get("results") and result["results"][0]["name"] == "загрузка e2e.html":
        print("  ✗ " + result["results"][0]["error"])
    print("\nE2E: пройдено %d, упало %d из %d за %.0f с" % (result["pass"], result["fail"], result["total"], time.time() - t0))
    return result["fail"] == 0 and result["total"] > 0


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--server", action="store_true")
    ap.add_argument("--e2e", action="store_true")
    ap.add_argument("--grep")
    a = ap.parse_args()
    both = not a.server and not a.e2e
    ok = True
    if a.server or both:
        ok = run_server_tests() and ok
    if a.e2e or both:
        ok = run_e2e(a.grep) and ok
    print("\nИТОГ: " + ("ВСЕ ТЕСТЫ ПРОЙДЕНЫ" if ok else "ЕСТЬ ОШИБКИ"))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
