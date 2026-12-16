"""Sample data for the optional preview, without access to the host or a real cluster."""
import time


def snapshot():
    now = time.time()
    gib = 1024**3
    nodes = []
    for name, role, address, cores, cpu, memory, used, disk, occupied, online, slots in (
        ("node-atlas", "coordinator", "192.168.1.40", 4, 24, 8, 2.4, 240, 57, True, 2),
        ("node-cedar", "worker", "192.168.1.41", 4, 42, 8, 3.2, 120, 44, True, 2),
        ("node-flint", "worker", "192.168.1.42", 2, 12, 4, 0.9, 128, 26, True, 1),
        ("node-ember", "worker", "192.168.1.43", 2, 0, 4, 0, 120, 0, False, 1),
    ):
        nodes.append({"id": name, "name": name, "role": role, "address": address, "online": online,
                      "last_seen": now - (2 if online else 612), "slots": slots,
                      "metrics": {"cpu": cpu, "cores": cores, "memory": int(memory * gib),
                                  "memory_used": int(used * gib), "disk": disk * gib,
                                  "disk_used": occupied * gib, "uptime": 201780,
                                  "kernel": "6.1.0-40-amd64", "architecture": "x86_64"}})
    jobs = [
        {"id": "9d5e74b7", "kind": "benchmark", "label": "CPU benchmark #3", "status": "Running",
         "node": "node-cedar", "created": now - 24, "result": None},
        {"id": "39b6fa83", "kind": "sha256", "label": "snapshot.tar.gz", "status": "Completed",
         "node": "node-flint", "created": now - 182,
         "result": {"sha256": "f5b3aac9c45cd7a12cc273cb43d066207b46abd5f395afd93b813cde102e28dab"}},
        {"id": "fb995ab0", "kind": "diagnostics", "label": "System report · node-atlas",
         "status": "Completed", "node": "node-atlas", "created": now - 327,
         "result": {"architecture": "x86_64", "cores": 4, "kernel": "6.1.0-40-amd64"}},
        {"id": "9cb975db", "kind": "benchmark", "label": "CPU benchmark #2", "status": "Queued",
         "node": None, "created": now - 410, "result": None},
    ]
    return {"time": now, "mode": "demo", "nodes": nodes, "jobs": jobs}


def cloud_files():
    from .storage import FILE_LIMIT, QUOTA
    return {"files": [], "used": 0, "limit": QUOTA, "file_limit": FILE_LIMIT}
