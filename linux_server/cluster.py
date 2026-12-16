"""Persistent queue and private, authenticated LAN discovery."""
import hashlib
import hmac
import ipaddress
import json
import os
import re
import shutil
import socket
import sqlite3
import threading
import time
import uuid

DISCOVERY_PORT = 45833
LEASE_SECONDS = 30
ONLINE_SECONDS = 22
MAX_ACTIVE = 128
DNS = re.compile(r"(?=.{1,253}$)(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)*"
                 r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?")


def lan_address(value):
    try:
        return "IP", str(ipaddress.IPv4Address(value))
    except ValueError:
        if DNS.fullmatch(value) and not value.replace(".", "").isdigit():
            return "DNS", value.lower()
        raise ValueError("Use an IPv4 address or a DNS name.")


def sample(previous=None):
    with open("/proc/stat") as source:
        ticks = [int(value) for value in source.readline().split()[1:9]]
    idle = sum(ticks[3:5])
    current = (sum(ticks), idle)
    elapsed = current[0] - previous[0] if previous else current[0]
    idle_elapsed = idle - previous[1] if previous else idle
    cpu = round(100 * (1 - idle_elapsed / elapsed)) if elapsed > 0 else 0
    with open("/proc/meminfo") as source:
        memory = {line.split(":")[0]: int(line.split()[1]) * 1024 for line in source}
    with open("/proc/uptime") as source:
        uptime = int(float(source.read().split()[0]))
    with open("/proc/loadavg") as source:
        load = source.read().split()[:3]
    disk = shutil.disk_usage("/")
    return current, {
        "cpu": max(0, min(100, cpu)), "cores": os.cpu_count() or 1,
        "memory": memory["MemTotal"], "memory_used": memory["MemTotal"] - memory["MemAvailable"],
        "disk": disk.total, "disk_used": disk.used, "uptime": uptime,
        "kernel": os.uname().release, "architecture": os.uname().machine,
        "load": " / ".join(load), "swap": memory["SwapTotal"],
        "swap_used": memory["SwapTotal"] - memory["SwapFree"],
    }


class Queue:
    def __init__(self, path):
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA journal_mode = WAL;
            CREATE TABLE IF NOT EXISTS nodes (
                id TEXT PRIMARY KEY, name TEXT, last_seen REAL, address TEXT,
                metrics TEXT, role TEXT, slots INTEGER
            );
            CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, kind TEXT, label TEXT, created REAL, target TEXT,
                payload BLOB, owner TEXT, token TEXT, deadline REAL, finished REAL, result TEXT
            );
            CREATE INDEX IF NOT EXISTS job_order ON jobs (created);
            CREATE TABLE IF NOT EXISTS saved_repositories (
                name TEXT PRIMARY KEY COLLATE NOCASE, metadata TEXT, saved REAL
            );
        """)

    def _enqueue(self, kind, items):
        count = self.db.execute("SELECT count(*) FROM jobs WHERE finished IS NULL").fetchone()[0]
        if count + len(items) > MAX_ACTIVE:
            raise ValueError("The queue is full. Wait for running jobs to finish.")
        now = time.time()
        self.db.executemany(
            "INSERT INTO jobs (id, kind, label, created, target, payload) VALUES (?,?,?,?,?,?)",
            [(uuid.uuid4().hex, kind, label, now, target, payload) for label, target, payload in items],
        )

    def enqueue(self, kind, items):
        with self.lock, self.db:
            self._enqueue(kind, items)

    def diagnostics(self, node_id=None):
        with self.lock, self.db:
            nodes = self.db.execute("""
                SELECT id, name FROM nodes WHERE last_seen > ? AND (? IS NULL OR id = ?)
            """, (time.time() - ONLINE_SECONDS, node_id, node_id)).fetchall()
            if not nodes:
                raise ValueError("This node is offline." if node_id else "No online nodes are available.")
            self._enqueue("diagnostics", [(f"System report · {n['name']}", n["id"], b"") for n in nodes])

    def cancel_queued(self, job_id):
        now = time.time()
        with self.lock, self.db:
            updated = self.db.execute("""
                UPDATE jobs SET finished=?, result=?, payload=NULL, token=NULL, owner=NULL
                WHERE id=? AND finished IS NULL AND (deadline IS NULL OR deadline < ?)
            """, (now, json.dumps({"cancelled": True}), job_id, now)).rowcount
            if updated:
                self._prune_results()
            return updated == 1

    def saved_repositories(self):
        with self.lock:
            return [json.loads(row["metadata"]) for row in self.db.execute(
                "SELECT metadata FROM saved_repositories ORDER BY saved DESC")]

    def save_repository(self, entry):
        with self.lock, self.db:
            count = self.db.execute("SELECT count(*) FROM saved_repositories").fetchone()[0]
            if count >= 100 and not self.db.execute(
                    "SELECT 1 FROM saved_repositories WHERE name=?", (entry["full_name"],)).fetchone():
                raise ValueError("The saved library holds up to 100 repositories.")
            self.db.execute("""
                INSERT INTO saved_repositories VALUES (?,?,?)
                ON CONFLICT(name) DO UPDATE SET metadata=excluded.metadata
            """, (entry["full_name"], json.dumps(entry), time.time()))

    def remove_repository(self, name):
        with self.lock, self.db:
            self.db.execute("DELETE FROM saved_repositories WHERE name=?", (name,))

    def heartbeat(self, node, address):
        with self.lock, self.db:
            self.db.execute("""
                INSERT INTO nodes VALUES (?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET name=excluded.name, last_seen=excluded.last_seen,
                    address=excluded.address, metrics=excluded.metrics, slots=excluded.slots
            """, (node["id"], node["name"], time.time(), address, json.dumps(node["metrics"]),
                  node["role"], node["slots"]))

    def claim(self, node_id):
        now = time.time()
        with self.lock, self.db:
            # A diagnostic is tied to its original node. Expire it if that node goes away.
            self.db.execute("""
                UPDATE jobs SET finished=?, result=?, payload=NULL, token=NULL
                WHERE finished IS NULL AND target IS NOT NULL AND created < ?
                AND (deadline IS NULL OR deadline < ?)
            """, (now, json.dumps({"error": "Timed out waiting for the assigned node"}), now - 180, now))
            row = self.db.execute("""
                SELECT id, kind, label, payload FROM jobs
                WHERE finished IS NULL AND (deadline IS NULL OR deadline < ?)
                    AND (target IS NULL OR target = ?)
                ORDER BY created, rowid LIMIT 1
            """, (now, node_id)).fetchone()
            if row is None:
                return None
            token = uuid.uuid4().hex
            self.db.execute("UPDATE jobs SET owner=?, token=?, deadline=? WHERE id=?",
                            (node_id, token, now + LEASE_SECONDS, row["id"]))
            return dict(row, token=token)

    def complete(self, node_id, job, result):
        now = time.time()
        with self.lock, self.db:
            updated = self.db.execute("""
                UPDATE jobs SET finished=?, result=?, payload=NULL, token=NULL
                WHERE id=? AND owner=? AND token=? AND finished IS NULL AND deadline>=?
            """, (now, json.dumps(result), job["id"], node_id, job["token"], now)).rowcount
            self._prune_results()
            return updated == 1

    def _prune_results(self):
        self.db.execute("""
            DELETE FROM jobs WHERE finished IS NOT NULL AND id NOT IN (
                SELECT id FROM jobs WHERE finished IS NOT NULL ORDER BY finished DESC LIMIT 100
            )
        """)

    def snapshot(self):
        now = time.time()
        with self.lock:
            nodes = [dict(row, online=row["last_seen"] > now - ONLINE_SECONDS,
                          metrics=json.loads(row["metrics"])) for row in self.db.execute(
                              "SELECT * FROM nodes ORDER BY role, name, id")]
            jobs = []
            for row in self.db.execute("""
                SELECT j.id, j.kind, j.label, j.created, j.deadline, j.finished, j.result,
                    n.name AS node
                FROM jobs j LEFT JOIN nodes n ON n.id=j.owner ORDER BY j.created DESC, j.rowid DESC
            """):
                job = dict(row)
                job["result"] = json.loads(job["result"]) if job["result"] else None
                if job["finished"]:
                    if job["result"].get("cancelled"):
                        job["status"] = "Cancelled"
                    else:
                        job["status"] = "Failed" if "error" in job["result"] else "Completed"
                else:
                    job["status"] = "Running" if (job["deadline"] or 0) > now else "Queued"
                    if job["status"] == "Queued":
                        job["node"] = None
                jobs.append(job)
        return {"nodes": nodes, "jobs": jobs, "time": now}


def sign_announcement(key, address, port):
    body = json.dumps({"address": address, "port": port, "time": int(time.time())}).encode()
    signature = hmac.digest(bytes.fromhex(key), body, "sha256").hex().encode()
    return signature + b" " + body


def find_announcement(key, sock, stop):
    while not stop.is_set():
        try:
            packet, _ = sock.recvfrom(1024)
            signature, body = packet.split(b" ", 1)
            expected = hmac.digest(bytes.fromhex(key), body, "sha256").hex().encode()
            if not hmac.compare_digest(expected, signature):
                continue
            data = json.loads(body)
            _, host = lan_address(data["address"])
            port = data["port"]
            if type(port) is int and 1024 <= port <= 65535 and abs(time.time() - data["time"]) <= 20:
                yield host, port
        except (ValueError, KeyError, TypeError, OSError):
            continue


def execute(job):
    if job["kind"] == "sha256":
        return {"sha256": hashlib.sha256(job["payload"]).hexdigest()}
    if job["kind"] == "benchmark":
        start = time.monotonic()
        iterations = 1_000_000
        hashlib.pbkdf2_hmac("sha256", b"linux-server benchmark", b"cluster", iterations)
        seconds = time.monotonic() - start
        return {"seconds": round(seconds, 3), "iterations_per_second": round(iterations / seconds)}
    if job["kind"] == "diagnostics":
        return sample()[1]
    return {"error": "Unsupported job"}
