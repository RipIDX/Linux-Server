import base64
import binascii
from concurrent.futures import ThreadPoolExecutor
from functools import partial
import hashlib
import hmac
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import secrets
import socket
import ssl
import threading
import time
from urllib.error import URLError
from urllib.request import build_opener, HTTPSHandler, HTTPRedirectHandler, ProxyHandler, Request

from .cluster import Queue, DISCOVERY_PORT, execute, find_announcement, sample, sign_announcement

WEB = Path(__file__).with_name("web")
MAX_BODY = 3 * 1024 * 1024
ID = re.compile(r"[0-9a-f]{32}")
STATIC = {"/": ("index.html", "text/html"), "/style.css": ("style.css", "text/css"),
          "/app.js": ("app.js", "text/javascript")}


def password_hash(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 350_000).hex()


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Node:
    def __init__(self, config, root, state):
        self.config = config
        self.root = root
        self.role = config["role"]
        self.stop = threading.Event()
        self.login_slots = threading.BoundedSemaphore(2)
        self.login_lock = threading.Lock()
        self.failures = {}
        self.endpoint = config.get("coordinator")
        self.queue = Queue((state or root) / "queue.sqlite3") if self.role == "coordinator" else None
        if self.role == "worker":
            context = ssl.create_default_context(cafile=str(root / "ca.pem"))
            self.client = build_opener(ProxyHandler({}), NoRedirect(), HTTPSHandler(context=context))

    def api(self, route, body):
        request = Request(self.endpoint + "/api/worker/" + route, data=json.dumps(body).encode(),
                          headers={"Authorization": "Bearer " + self.config["key"],
                                   "Content-Type": "application/json"})
        with self.client.open(request, timeout=4) as response:
            return json.load(response)

    def discover(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            if self.role == "coordinator":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                while not self.stop.is_set():
                    message = sign_announcement(self.config["key"], self.config["advertise"],
                                                self.config["port"])
                    try:
                        sock.sendto(message, ("255.255.255.255", DISCOVERY_PORT))
                    except OSError:
                        pass
                    self.stop.wait(4)
            else:
                try:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    sock.bind(("", DISCOVERY_PORT))
                except OSError as error:
                    print(f"LAN discovery unavailable: {error}", flush=True)
                    return
                sock.settimeout(2)
                for address, port in find_announcement(self.config["key"], sock, self.stop):
                    if not self.config.get("coordinator"):
                        self.endpoint = f"https://{address}:{port}"

    def run_jobs(self):
        node_id = self.config["id"]
        slots = self.config["slots"]
        heartbeat_at = 0
        pending = {}
        previous = None
        with ThreadPoolExecutor(max_workers=slots) as executor:
            while not self.stop.is_set():
                try:
                    if self.role == "worker" and not self.endpoint:
                        self.stop.wait(1)
                        continue
                    now = time.monotonic()
                    if now >= heartbeat_at:
                        previous, metrics = sample(previous)
                        node = {"id": node_id, "name": self.config["name"], "metrics": metrics,
                                "slots": slots, "role": self.role}
                        if self.queue:
                            self.queue.heartbeat(node, self.config["advertise"])
                        else:
                            self.api("heartbeat", node)
                        heartbeat_at = now + 5
                    for future, (job, expiry) in list(pending.items()):
                        if not future.done():
                            continue
                        result = future.result()
                        if self.queue:
                            self.queue.complete(node_id, job, result)
                        elif now < expiry:
                            self.api("complete", {"id": node_id, "job": {
                                "id": job["id"], "token": job["token"]}, "result": result})
                        del pending[future]
                    for _ in range(slots - len(pending)):
                        job = self.queue.claim(node_id) if self.queue else self.api("claim", {"id": node_id})
                        if job is None:
                            break
                        if not self.queue:
                            job["payload"] = base64.b64decode(job["payload"])
                        pending[executor.submit(execute, job)] = (job, time.monotonic() + 28)
                except (URLError, TimeoutError, ConnectionError, ssl.SSLError) as error:
                    print(f"Coordinator connection: {error}", flush=True)
                    self.stop.wait(3)
                self.stop.wait(0.65)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_slots = threading.BoundedSemaphore(24)

    def __init__(self, address, node, context=None):
        self.context = context
        super().__init__(address, partial(Handler, node=node))

    def process_request(self, request, client_address):
        if not self.request_slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            request.settimeout(8)
            if self.context:
                request = self.context.wrap_socket(request, server_side=True)
            super().process_request_thread(request, client_address)
        except OSError:
            self.shutdown_request(request)
        finally:
            self.request_slots.release()


class Handler(BaseHTTPRequestHandler):
    server_version = "Linux-Server"
    sys_version = ""

    def __init__(self, *args, node, **kwargs):
        self.node = node
        super().__init__(*args, **kwargs)

    def reply(self, status, body=b"", kind="text/plain", headers=()):
        self.send_response(status)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; style-src 'self'; img-src 'self'; frame-ancestors 'none'; base-uri 'none'")
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def respond(self, data, status=200, headers=()):
        self.reply(status, json.dumps(data).encode(), "application/json", headers)

    def error(self, status, message=None):
        self.respond({"error": message or HTTPStatus(status).phrase}, status)

    def read_json(self):
        if self.headers.get_content_type() != "application/json":
            raise ValueError("Expected a JSON request.")
        length = int(self.headers.get("Content-Length", "0"))
        if not 0 < length <= MAX_BODY:
            raise ValueError("Request exceeds size limit or is empty.")
        data = json.loads(self.rfile.read(length))
        if not isinstance(data, dict):
            raise ValueError("Expected a JSON object.")
        return data

    def signature(self, data):
        key = bytes.fromhex(self.node.config["session_key"])
        return hmac.digest(key, data.encode(), "sha256").hex()

    def session(self):
        try:
            cookie = SimpleCookie(self.headers.get("Cookie", ""))
            value = cookie["server_session"].value
            expiry, nonce, signature = value.split(".")
            if int(expiry) > time.time() and hmac.compare_digest(
                    signature, self.signature(f"{expiry}.{nonce}")):
                return nonce
        except (KeyError, ValueError, TypeError):
            pass
        return None

    def login(self):
        ip = self.client_address[0]
        now = time.monotonic()
        with self.node.login_lock:
            failures = self.node.failures
            for address, (expires, _) in list(failures.items()):
                if expires <= now:
                    del failures[address]
            expires, count = failures.get(ip, (now + 60, 0))
            if len(failures) >= 256 or count >= 8:
                return self.error(429, "Too many sign-in attempts. Try again in a minute.")
            failures[ip] = (expires, count + 1)
        password = self.read_json().get("password")
        if not isinstance(password, str) or len(password) > 512:
            return self.error(400, "Enter the administrator password.")
        if not self.node.login_slots.acquire(blocking=False):
            return self.error(429, "Try again shortly.")
        try:
            digest = password_hash(password, self.node.config["salt"])
        finally:
            self.node.login_slots.release()
        if not hmac.compare_digest(digest, self.node.config["password"]):
            return self.error(401, "Incorrect password.")
        with self.node.login_lock:
            self.node.failures.pop(ip, None)
        nonce = secrets.token_hex(16)
        value = f"{int(time.time()) + 28800}.{nonce}"
        cookie = f"server_session={value}.{self.signature(value)}; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age=28800"
        self.respond({"csrf": nonce}, headers=(("Set-Cookie", cookie),))

    def do_GET(self):
        if self.node.role == "worker":
            if self.path != "/":
                return self.error(404)
            if not self.node.endpoint:
                return self.reply(503, b"Waiting for the cluster coordinator. Run /help on this node.")
            return self.reply(307, headers=(("Location", self.node.endpoint + "/"),))
        if self.path in STATIC:
            name, kind = STATIC[self.path]
            return self.reply(200, (WEB / name).read_bytes(), kind)
        if self.path != "/api/status":
            return self.error(404)
        if self.node.role == "demo":
            from .demo import snapshot
            return self.respond(snapshot())
        csrf = self.session()
        if not csrf:
            return self.error(401)
        self.respond(dict(self.node.queue.snapshot(), mode="live", csrf=csrf))

    def do_POST(self):
        try:
            if self.node.role != "coordinator":
                return self.error(405)
            if self.path == "/api/login":
                return self.login()
            if self.path.startswith("/api/worker/"):
                expected = b"Bearer " + self.node.config["key"].encode()
                if not hmac.compare_digest(self.headers.get("Authorization", "").encode(), expected):
                    return self.error(401)
                return self.worker(self.path.rsplit("/", 1)[1], self.read_json())
            csrf = self.session()
            if not csrf:
                return self.error(401)
            if not hmac.compare_digest(self.headers.get("X-CSRF-Token", "").encode(), csrf.encode()):
                return self.error(403)
            if self.path == "/api/logout":
                return self.respond({}, headers=(("Set-Cookie",
                    "server_session=; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age=0"),))
            if self.path == "/api/jobs":
                return self.submit(self.read_json())
            self.error(404)
        except (ValueError, KeyError, TypeError, binascii.Error):
            self.error(400, "The request contains invalid data.")

    def submit(self, data):
        kind = data.get("kind")
        try:
            if kind == "benchmark":
                count = data.get("count")
                if type(count) is not int or not 1 <= count <= 32:
                    raise ValueError("Choose 1 to 32 benchmark tasks.")
                self.node.queue.enqueue(kind, [(f"CPU benchmark #{index + 1}", None, b"")
                                                for index in range(count)])
            elif kind == "diagnostics":
                self.node.queue.diagnostics()
            elif kind == "sha256":
                files = data.get("files")
                if not isinstance(files, list) or not 1 <= len(files) <= 16:
                    raise ValueError("Select 1 to 16 files.")
                items = []
                for file in files:
                    name = file["name"]
                    if not isinstance(name, str) or not 1 <= len(name) <= 255:
                        raise ValueError("A filename exceeds 255 characters.")
                    items.append((name, None, base64.b64decode(file["content"], validate=True)))
                if sum(len(value) for _, _, value in items) > 2 * 1024 * 1024:
                    raise ValueError("Files must total 2 MiB or less.")
                self.node.queue.enqueue(kind, items)
            else:
                raise ValueError("Choose a supported job type.")
        except ValueError as error:
            return self.error(400, str(error))
        self.respond({"queued": True}, 202)

    def worker(self, action, data):
        node_id = data["id"]
        if not isinstance(node_id, str) or not ID.fullmatch(node_id):
            raise ValueError
        if action == "heartbeat":
            name, metrics, slots = data["name"], data["metrics"], data["slots"]
            if not isinstance(name, str) or not 1 <= len(name) <= 64 or type(slots) is not int or not 1 <= slots <= 32:
                raise ValueError
            if node_id == self.node.config["id"]:
                raise ValueError
            numbers = ("cpu", "cores", "memory", "memory_used", "disk", "disk_used", "uptime")
            strings = ("kernel", "architecture")
            if any(type(metrics[key]) is not int or not 0 <= metrics[key] < 2**53 for key in numbers):
                raise ValueError
            if any(not isinstance(metrics[key], str) or len(metrics[key]) > 128 for key in strings):
                raise ValueError
            self.node.queue.heartbeat({"id": node_id, "name": name, "slots": slots, "role": "worker",
                                       "metrics": {key: metrics[key] for key in (*numbers, *strings)}},
                                      self.client_address[0])
            return self.respond({})
        if action == "claim":
            job = self.node.queue.claim(node_id)
            if job is not None:
                job["payload"] = base64.b64encode(job["payload"]).decode()
            return self.respond(job)
        if action == "complete":
            result, job = data["result"], data["job"]
            if not isinstance(result, dict) or len(json.dumps(result)) > 4096:
                raise ValueError
            if any(not isinstance(job[key], str) or not ID.fullmatch(job[key]) for key in ("id", "token")):
                raise ValueError
            return self.respond({"accepted": self.node.queue.complete(node_id, job, result)})
        self.error(404)


def serve(config, root, state=None):
    node = Node(config, root, state)
    context = None
    if node.role == "coordinator":
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(root / "server.pem", root / "server.key")
    with Server((config.get("bind", "0.0.0.0"), config["port"]), node, context) as server:
        if node.role != "demo":
            for work in (node.discover, node.run_jobs):
                threading.Thread(target=work, daemon=True).start()
        print(f"Linux Server {node.role} listening on port {server.server_port}", flush=True)
        try:
            server.serve_forever()
        finally:
            node.stop.set()
