"""Shipped Node editor + real app HTTP, only USDA urlopen is synthetic."""
import json
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from app import db
from test_personal_foods import lane  # synthetic DB/auth/provider HTTP seam fixture


def test_shipped_ui_real_http_first_use(lane):
    client, headers = lane

    class Bridge(BaseHTTPRequestHandler):
        def do_POST(self):
            result = client.post(self.path, content=self.rfile.read(int(self.headers['Content-Length'])), headers=headers | {'Content-Type': 'application/json'})
            self.send_response(result.status_code)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(result.content)

        def log_message(self, format, *args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Bridge)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        run = subprocess.run(['node', 'tests/assets/personal_food_http_check.mjs'], cwd=Path(__file__).parents[1], env=os.environ | {'SYNTHETIC_URL': f'http://127.0.0.1:{server.server_port}'}, capture_output=True, text=True, timeout=40)
        assert run.returncode == 0, run.stdout + run.stderr
        with db.connect() as conn:
            assert conn.execute('SELECT count(*) FROM nutrition_entries').fetchone()[0] == 1
            assert conn.execute('SELECT protein_g FROM nutrition_entries').fetchone()[0] == 20
            assert conn.execute('SELECT count(*) FROM personal_food_revisions').fetchone()[0] == 2
            assert conn.execute('SELECT count(*) FROM personal_food_save_operations').fetchone()[0] == 2
    finally:
        server.shutdown()
        server.server_close()
        worker.join()
