import argparse
import getpass
import grp
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import uuid
from urllib.parse import urlsplit

from .cluster import lan_address
from .server import password_hash, serve
from .mobile import active_text_console, qr_output

CONFIG = Path("/etc/linux-server")
STATE = Path("/var/lib/linux-server")
RUNTIME = Path("/run/linux-server")
SETTINGS = CONFIG / "settings.json"
DEFAULT_PORT = 8443


def port_number(text):
    port = int(text)
    if not 1024 <= port <= 65535:
        raise argparse.ArgumentTypeError("Use a port between 1024 and 65535.")
    return port


def slot_count(text):
    count = int(text)
    if not 1 <= count <= 32:
        raise argparse.ArgumentTypeError("Choose between 1 and 32 simultaneous jobs.")
    return count


def read_settings():
    return json.loads(SETTINGS.read_text())


def store_config(name, data, private=False):
    # Create the replacement inside the root-owned configuration directory.
    with tempfile.NamedTemporaryFile(dir=CONFIG, delete=False) as temp:
        path = Path(temp.name)
        try:
            temp.write(data)
            temp.flush()
            if not private:
                os.chown(path, 0, grp.getgrnam("linux-server").gr_gid)
                path.chmod(0o640)
            os.replace(path, CONFIG / name)
        finally:
            path.unlink(missing_ok=True)


def openssl(*args):
    subprocess.run(["openssl", *args], check=True, stdout=subprocess.DEVNULL,
                   stderr=subprocess.PIPE, text=True)


def issue_certificate(host, create_ca=False):
    host_type, _ = lan_address(host)
    with tempfile.TemporaryDirectory(dir=CONFIG) as temp:
        root = Path(temp)
        ca_path, ca_key = CONFIG / "ca.pem", CONFIG / "ca.key"
        if create_ca:
            ca_path, ca_key = root / "ca.pem", root / "ca.key"
            openssl("req", "-x509", "-newkey", "rsa:3072", "-nodes", "-days", "3650",
                    "-subj", "/CN=Linux Server Cluster CA", "-keyout", str(ca_key), "-out", str(ca_path),
                    "-addext", "basicConstraints=critical,CA:TRUE,pathlen:0",
                    "-addext", "keyUsage=critical,keyCertSign,cRLSign")
        request, key, cert = (root / name for name in ("server.csr", "server.key", "server.pem"))
        openssl("req", "-new", "-newkey", "rsa:2048", "-nodes", "-subj", f"/CN={host[:64]}",
                "-keyout", str(key), "-out", str(request))
        extensions = root / "extensions"
        extensions.write_text("basicConstraints=critical,CA:FALSE\n"
                              "keyUsage=critical,digitalSignature,keyEncipherment\n"
                              f"extendedKeyUsage=serverAuth\nsubjectAltName={host_type}:{host}\n")
        openssl("x509", "-req", "-in", str(request), "-CA", str(ca_path), "-CAkey", str(ca_key),
                "-set_serial", "0x" + secrets.token_hex(16), "-days", "365", "-sha256",
                "-extfile", str(extensions), "-out", str(cert))
        if create_ca:
            store_config("ca.key", ca_key.read_bytes(), private=True)
            store_config("ca.pem", ca_path.read_bytes())
        store_config("server.key", key.read_bytes())
        store_config("server.pem", cert.read_bytes())


def new_password():
    password = getpass.getpass("Panel password (12–128 characters): ")
    if not 12 <= len(password) <= 128:
        raise ValueError("Use a password between 12 and 128 characters.")
    if password != getpass.getpass("Confirm password: "):
        raise ValueError("The passwords differ.")
    salt = secrets.token_hex(16)
    return {"salt": salt, "password": password_hash(password, salt),
            "session_key": secrets.token_hex(32)}


def save_settings(config):
    store_config(SETTINGS.name, json.dumps(config, indent=2).encode() + b"\n")


def start_service():
    subprocess.run(["systemctl", "enable", "linux-server.service"], check=True)
    subprocess.run(["systemctl", "restart", "linux-server.service"], check=True)


def configure(args):
    if SETTINGS.exists():
        raise ValueError(f"This node already has a role in {SETTINGS}.")
    name = args.name or socket.gethostname()
    if not 1 <= len(name) <= 64 or not name.isprintable():
        raise ValueError("Choose a printable node name up to 64 characters.")
    config = {"role": "coordinator" if args.command == "init" else "worker",
              "id": uuid.uuid4().hex, "name": name, "slots": args.slots, "port": args.port}
    if config["role"] == "coordinator":
        _, host = lan_address(args.address)
        config.update(advertise=host, key=secrets.token_hex(32), **new_password())
        issue_certificate(host, create_ca=True)
        save_settings(config)
        start_service()
        print(f"Panel: https://{host}:{args.port}/")
        print("Trust the CA on your phone first. Run linux-server export-ca and linux-server invite as needed.")
    else:
        invite = json.loads(Path(args.invite).read_text())
        if invite["version"] != 1 or not re.fullmatch(r"[0-9a-f]{64}", invite["key"]):
            raise ValueError("Invalid cluster invitation.")
        ca = invite["ca"]
        if not isinstance(ca, str) or len(ca) > 4096 or ca.count("-----BEGIN CERTIFICATE-----") != 1:
            raise ValueError("Invalid cluster CA.")
        if args.coordinator:
            url = urlsplit(args.coordinator)
            if url.scheme != "https" or url.path not in ("", "/") or url.query or url.fragment or url.username is not None:
                raise ValueError("Use the coordinator HTTPS URL without a path.")
            _, host = lan_address(url.hostname or "")
            port = url.port if url.port is not None else 443
            if port == 0:
                raise ValueError("Use a coordinator HTTPS URL with a valid port.")
            config["coordinator"] = f"https://{host}:{port}"
        config["key"] = invite["key"]
        store_config("ca.pem", ca.encode())
        from ssl import create_default_context
        create_default_context(cafile=str(CONFIG / "ca.pem"))
        save_settings(config)
        start_service()
        print("Worker started. Check the Nodes page after a few seconds.")


def write_exclusive(destination, data, mode):
    fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(fd, "w") as stream:
        stream.write(data)


def main():
    parser = argparse.ArgumentParser(prog="linux-server")
    sub = parser.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init", help="configure the coordinator and create its HTTPS certificate")
    init.add_argument("--address", required=True, help="stable LAN IPv4 address or DNS name on this node")
    join = sub.add_parser("join", help="pair a worker using a cluster invitation")
    join.add_argument("invite")
    join.add_argument("--coordinator", help="fixed HTTPS URL if LAN broadcast cannot reach the coordinator")
    for command in (init, join):
        command.add_argument("--slots", type=slot_count, default=1)
        command.add_argument("--port", type=port_number, default=DEFAULT_PORT)
        command.add_argument("--name")
    sub.add_parser("invite", help="export the cluster key and CA to a private invitation file").add_argument("file")
    sub.add_parser("export-ca", help="export the public CA certificate for your phone").add_argument("file")
    sub.add_parser("renew-cert", help="renew the coordinator certificate and restart the service")
    sub.add_parser("password", help="change the panel password and invalidate current sessions")
    sub.add_parser("serve", help="run the installed system service")
    qr = sub.add_parser("qr", help="show the phone setup QR code")
    qr.add_argument("--console", action="store_true", help="show only on the active text console")
    demo = sub.add_parser("demo", help="serve a read-only preview with example data")
    demo.add_argument("--port", type=int, default=3000)
    demo.add_argument("--bind", default="127.0.0.1")
    args = parser.parse_args()
    try:
        if args.command == "demo":
            return serve({"role": "demo", "port": args.port, "bind": args.bind}, CONFIG)
        if args.command == "serve":
            return serve(dict(read_settings(), runtime=RUNTIME), CONFIG, STATE)
        if os.geteuid() != 0:
            raise ValueError("Run this command as root or with sudo.")
        if args.command in ("init", "join"):
            return configure(args)
        config = read_settings()
        if args.command == "qr":
            if not args.console:
                print(qr_output(config, CONFIG / "ca.pem", RUNTIME), end="")
            elif console := active_text_console():
                try:
                    output = qr_output(config, CONFIG / "ca.pem", RUNTIME)
                except ValueError:
                    return 0  # A worker may still be waiting for its coordinator.
                with console.open("w") as stream:
                    stream.write(output)
            return 0
        if args.command == "export-ca":
            return write_exclusive(args.file, (CONFIG / "ca.pem").read_text(), 0o644)
        if config["role"] != "coordinator":
            raise ValueError("Run this command on the coordinator.")
        if args.command == "invite":
            return write_exclusive(args.file, json.dumps({
                "version": 1, "key": config["key"], "ca": (CONFIG / "ca.pem").read_text(),
            }) + "\n", 0o600)
        if args.command == "renew-cert":
            issue_certificate(config["advertise"])
        if args.command == "password":
            config.update(new_password())
            save_settings(config)
        subprocess.run(["systemctl", "restart", "linux-server.service"], check=True)
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        detail = error.stderr.strip() if isinstance(error, subprocess.CalledProcessError) and error.stderr else str(error)
        print(f"linux-server: {detail}", file=sys.stderr)
        return 1
    return 0
