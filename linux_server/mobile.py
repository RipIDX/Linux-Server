"""Phone onboarding and hourly QR output for the Linux text console."""
from functools import partial
import hashlib
from html import escape
from http.server import BaseHTTPRequestHandler
from pathlib import Path
import re
import ssl
import subprocess
from urllib.parse import quote, urlsplit

WEB = Path(__file__).with_name("web")
APK = WEB / "linux-server.apk"
PUBLIC_APK = "https://raw.githubusercontent.com/RipIDX/Linux-Server/main/linux_server/web/linux-server.apk"


def bootstrap_port(port):
    return port + 1 if port < 65535 else port - 1


def fingerprint(pem):
    digest = hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest().upper()
    return ":".join(digest[i:i + 2] for i in range(0, len(digest), 2))


def pairing_html(panel, certificate, bootstrap=False):
    ca_help = ""
    if panel and certificate:
        url = escape(panel, quote=True)
        app = "linuxserver://connect?url=" + quote(panel, safe="")
        ca_url = "/linux-server-ca.crt" if bootstrap else escape(
            f"http://{urlsplit(panel).hostname}:{bootstrap_port(urlsplit(panel).port or 443)}/linux-server-ca.crt",
            quote=True)
        ca_help = f"""
          <p>On your phone, compare the certificate fingerprint with the one shown on the laptop.
             Install the CA certificate in Android or iOS before opening the panel.</p>
          <code>{fingerprint(certificate)}</code>
          <div class="pair-actions">
            <a class="button secondary" href="{ca_url}" download>Download CA certificate</a>
            <a class="button primary" href="{url}">Open panel</a>
            <a class="button secondary" href="{app}">Open in Android app</a>
          </div>
          <p class="pair-address">Server address <code>{url}</code></p>"""
    else:
        ca_help = '<p>Open this page on your installed server to connect the Android application.</p>'
    download = PUBLIC_APK if bootstrap else "/linux-server.apk"
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer"><title>Connect your phone · Linux Server</title>
<link rel="stylesheet" href="/style.css"></head>
<body><main class="content"><section class="panel login pairing">
<h1>Connect your phone</h1>{ca_help}
<a class="button secondary" href="{download}" download>Download Android APK</a>
</section></main></body></html>""".encode()


class MobileHandler(BaseHTTPRequestHandler):
    def __init__(self, *args, host, port, certificate, **kwargs):
        self.panel = f"https://{host}:{port}/"
        self.certificate = certificate
        super().__init__(*args, **kwargs)

    def setup(self):
        self.request.settimeout(4)
        super().setup()

    def do_GET(self):
        if self.path in ("/", "/mobile"):
            data = pairing_html(self.panel, self.certificate.read_text(), bootstrap=True)
            kind = "text/html; charset=utf-8"
        elif self.path == "/linux-server-ca.crt":
            pem = self.certificate.read_text()
            data = ssl.PEM_cert_to_DER_cert(pem)
            kind = "application/pkix-cert"
        elif self.path == "/style.css":
            data = (WEB / "style.css").read_bytes()
            kind = "text/css; charset=utf-8"
        else:
            return self.send_error(404)
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; form-action 'none'")
        if kind == "application/pkix-cert":
            self.send_header("Content-Disposition", 'attachment; filename="linux-server-ca.crt"')
        self.end_headers()
        self.wfile.write(data)


def mobile_handler(host, port, certificate):
    return partial(MobileHandler, host=host, port=port, certificate=certificate)


def qr_output(config, certificate, runtime):
    if config["role"] == "coordinator":
        host, port = config["advertise"], config["port"]
    else:
        endpoint = config.get("coordinator")
        if not endpoint:
            record = runtime / "coordinator"
            if not record.is_file():
                raise ValueError("The worker has not discovered its coordinator yet.")
            endpoint = record.read_text()
        parsed = urlsplit(endpoint)
        if not parsed.hostname or parsed.scheme != "https":
            raise ValueError("The coordinator address is invalid.")
        host, port = parsed.hostname, parsed.port or 443
    landing = f"http://{host}:{bootstrap_port(port)}/mobile"
    code = subprocess.run(["qrencode", "-t", "ANSIUTF8", "-m", "4", "-o", "-", landing],
                          check=True, stdout=subprocess.PIPE).stdout.decode()
    return (f"\r\nLinux Server · scan to connect a phone\r\n{code}"
            f"Phone setup: {landing}\r\nPanel: https://{host}:{port}/\r\n"
            f"CA SHA-256: {fingerprint(certificate.read_text())}\r\n")


def active_text_console():
    path = Path("/sys/class/tty/tty0/active")
    if not path.exists():
        return None
    tty = path.read_text().strip()
    if not re.fullmatch(r"tty[1-9][0-9]*", tty):
        return None
    processes = subprocess.run(["ps", "-t", tty, "-o", "pgid=,tpgid=,comm="],
                               text=True, stdout=subprocess.PIPE, check=False)
    shells = {"agetty", "login", "bash", "sh", "dash", "zsh", "fish"}
    for line in processes.stdout.splitlines():
        group, foreground, command = line.split(maxsplit=2)
        if group == foreground and command in shells:
            return Path("/dev") / tty
    return None
