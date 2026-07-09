"""
Servidor HTTP mínimo — recebe o CSV do browser via POST e salva em disco.
Uso: python recv_csv.py <caminho_destino>
"""
import sys
import threading
from http.server import HTTPServer, BaseHTTPRequestHandler

class Handler(BaseHTTPRequestHandler):
    def do_OPTIONS(self):
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        data = self.rfile.read(length).decode("utf-8")
        destino = sys.argv[1]
        with open(destino, "w", encoding="utf-8", newline="") as f:
            f.write(data)
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(b"OK")
        print(f"[recv_csv] Arquivo salvo: {destino} ({length} bytes)", flush=True)
        t = threading.Thread(target=server.shutdown)
        t.daemon = True
        t.start()

    def log_message(self, fmt, *args):
        pass  # silencioso

dest = sys.argv[1] if len(sys.argv) > 1 else "output.csv"
server = HTTPServer(("127.0.0.1", 8765), Handler)
print(f"[recv_csv] Aguardando POST em http://127.0.0.1:8765 -> {dest}", flush=True)
server.serve_forever()
