import base64
from contextlib import ExitStack
import hashlib
from http.cookiejar import CookieJar
import json
from pathlib import Path
import secrets
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import build_opener, HTTPCookieProcessor, HTTPSHandler, ProxyHandler, Request

from linux_server import cli
from linux_server.catalog import Catalog
from linux_server.cluster import Queue
from linux_server.server import password_hash


def unused_port():
    with socket.socket() as listener:
        listener.bind(("", 0))
        return listener.getsockname()[1]


def wait_for(callback, timeout=25):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            result = callback()
            if result:
                return result
        except URLError:
            pass
        time.sleep(0.25)
    raise AssertionError("Timed out waiting for the cluster")


class ClusterTests(unittest.TestCase):
    def test_catalog_search_keeps_prepared_topics(self):
        catalog = Catalog()
        with patch("linux_server.catalog.search_github", return_value=([], 0)) as search:
            result = catalog.search("all", "", "relevance")
            self.assertEqual(result["topics"], ("self-hosted", "linux"))
            search.assert_called_once_with("topic:self-hosted topic:linux", "")
            catalog.search("all", "", "relevance")
            self.assertEqual(search.call_count, 1)
            catalog.search("storage", "sync", "stars")
            search.assert_called_with('topic:file-server "sync" in:name,description,topics', "stars")
            catalog.search("storage", "org/project", "updated")
            search.assert_called_with("topic:file-server repo:org/project", "updated")

    def test_cancel_only_queued_jobs(self):
        queue = Queue(":memory:")
        queue.enqueue("benchmark", [("first", None, b""), ("second", None, b"")])
        active = queue.claim("worker")
        queued = next(job for job in queue.snapshot()["jobs"] if job["status"] == "Queued")
        self.assertFalse(queue.cancel_queued(active["id"]))
        self.assertTrue(queue.cancel_queued(queued["id"]))
        self.assertIsNone(queue.claim("other"))
        self.assertEqual(queue.snapshot()["jobs"][0]["status"], "Cancelled")

    def test_expired_lease_reassigns_and_rejects_old_result(self):
        queue = Queue(":memory:")
        with patch("linux_server.cluster.time.time", return_value=100):
            queue.enqueue("sha256", [("one.txt", None, b"abc")])
            old = queue.claim("old")
            self.assertIsNone(queue.claim("new"))
        with patch("linux_server.cluster.time.time", return_value=140):
            new = queue.claim("new")
            self.assertEqual(old["id"], new["id"])
            self.assertFalse(queue.complete("old", old, {"sha256": "wrong"}))
            self.assertTrue(queue.complete("new", new, {"sha256": "correct"}))
            self.assertEqual(queue.snapshot()["jobs"][0]["node"], None)
            self.assertEqual(queue.snapshot()["jobs"][0]["result"]["sha256"], "correct")

    def test_discovery_https_and_job_distribution(self):
        with ExitStack() as stack:
            root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
            coordinator = root / "coordinator"
            coordinator.mkdir()
            with patch.object(cli, "CONFIG", coordinator), patch.object(cli, "store_config",
                    side_effect=lambda name, data, **_: (coordinator / name).write_bytes(data)):
                cli.issue_certificate("127.0.0.1", create_ca=True)
            key = secrets.token_hex(32)
            salt = secrets.token_hex(16)
            password = "test-coordinator-password"
            port = unused_port()
            base = f"https://127.0.0.1:{port}"
            context = ssl.create_default_context(cafile=str(coordinator / "ca.pem"))
            client = build_opener(ProxyHandler({}), HTTPSHandler(context=context),
                                  HTTPCookieProcessor(CookieJar()))

            def launch(role, folder, **settings):
                log = stack.enter_context((folder / "log").open("w+"))
                config = dict(role=role, key=key, slots=1, name=folder.name,
                              id=secrets.token_hex(16), **settings)
                program = "import json,sys; from pathlib import Path; from linux_server.server import serve; serve(json.loads(sys.argv[1]), Path(sys.argv[2]))"
                process = subprocess.Popen([sys.executable, "-c", program, json.dumps(config), str(folder)],
                                           stdout=log, stderr=subprocess.STDOUT)

                def cleanup():
                    process.terminate()
                    try:
                        process.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
                stack.callback(cleanup)
                return process

            def request(path, payload=None, token=None):
                headers = {"Content-Type": "application/json"}
                if token:
                    headers["X-CSRF-Token"] = token
                body = None if payload is None else json.dumps(payload).encode()
                with client.open(Request(base + path, data=body, headers=headers), timeout=5) as response:
                    return json.load(response)

            def ready():
                try:
                    request("/api/status")
                except HTTPError as error:
                    return error.code == 401
                return False

            launch("coordinator", coordinator, port=port, advertise="127.0.0.1", salt=salt,
                   password=password_hash(password, salt), session_key=secrets.token_hex(32))
            wait_for(ready)
            token = request("/api/login", {"password": password})["csrf"]
            for name, explicit in (("broadcast-worker", False), ("manual-worker", True)):
                folder = root / name
                folder.mkdir()
                (folder / "ca.pem").write_bytes((coordinator / "ca.pem").read_bytes())
                launch("worker", folder, port=unused_port(), **({"coordinator": base} if explicit else {}))

            def workers_ready():
                live = request("/api/status")["nodes"]
                return len(live) == 3 and all(node["online"] for node in live)
            wait_for(workers_ready)
            with self.assertRaises(HTTPError) as raised:
                request("/api/jobs", {"kind": "benchmark", "count": 1})
            self.assertEqual(raised.exception.code, 403)
            request("/api/jobs", {"kind": "benchmark", "count": 12}, token)
            payload = "сервер".encode()
            request("/api/jobs", {"kind": "sha256", "files": [
                {"name": "example.txt", "content": base64.b64encode(payload).decode()},
            ]}, token)
            request("/api/jobs", {"kind": "diagnostics"}, token)

            def finished():
                jobs = request("/api/status")["jobs"]
                return jobs if len(jobs) == 16 and all(job["status"] == "Completed" for job in jobs) else None

            jobs = wait_for(finished, timeout=40)
            workers = {job["node"] for job in jobs if job["kind"] == "benchmark"}
            self.assertGreaterEqual(len(workers), 2)
            hashes = [job["result"]["sha256"] for job in jobs if job["kind"] == "sha256"]
            self.assertEqual(hashes, [hashlib.sha256(payload).hexdigest()])
            self.assertEqual({job["node"] for job in jobs if job["kind"] == "diagnostics"},
                             {"coordinator", "manual-worker", "broadcast-worker"})
            saved_project = {"full_name": "example/demo", "stars": 5, "description": "Demo",
                             "updated": "2026-10-01", "license": "MIT", "language": "Python"}
            favorite = request("/api/catalog/saved", saved_project, token)["items"]
            self.assertEqual(favorite[0]["url"], "https://github.com/example/demo")
            self.assertEqual(request("/api/catalog/saved")["items"], favorite)
            self.assertEqual(request("/api/catalog/saved", {
                "remove": True, "full_name": saved_project["full_name"],
            }, token)["items"], [])
            file_request = Request(base + "/api/files", data=payload, headers={
                "Content-Type": "application/octet-stream", "X-CSRF-Token": token,
                "X-Filename": quote("файл.txt"),
            })
            with client.open(file_request, timeout=5) as response:
                file_id = json.load(response)["id"]
            self.assertEqual(request("/api/files")["files"][0]["name"], "файл.txt")
            with client.open(base + "/api/files/download/" + file_id, timeout=5) as response:
                self.assertEqual(response.read(), payload)
                self.assertIn("filename*=UTF-8''", response.headers["Content-Disposition"])
            self.assertTrue(request("/api/files/delete", {"id": file_id}, token)["deleted"])
            self.assertEqual(request("/api/files")["files"], [])
            self.assertIn("Download Android APK", client.open(base + "/mobile", timeout=5).read().decode())
            request("/api/logout", {}, token)
            self.assertTrue(ready())
