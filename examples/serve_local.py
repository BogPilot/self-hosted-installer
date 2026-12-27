#!/usr/bin/env python3
"""Tiny local web server for testing site/ on your own computer or LAN.

It behaves like site/.htaccess: comma setup (User-Agent "AGNOSSetup-<AGNOS version>") gets the
installer for its AGNOS version, and browsers get index.html at /. It serves plain HTTP only.

usage:
  python3 examples/serve_local.py [--port 8000] [--site site]

On the comma device, enter the address with the scheme, for example:
  http://<this computer's LAN address>:8000/main
Current comma setup uses https:// when you type an address without a scheme, so a plain HTTP
test address must start with http://. Only the Python standard library is needed.
"""
import argparse
import os
import re
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_SITE = os.path.join(os.path.dirname(HERE), "site")

# AGNOS 13 and older (Weston display): "AGNOSSetup-" followed by version 0-13 or nothing.
OLD_AGNOS = re.compile(r"^AGNOSSetup-($|[0-9]($|[^0-9])|1[0-3]($|[^0-9]))", re.I)
ANY_SETUP = re.compile(r"^AGNOSSetup-", re.I)
PATH_RE = re.compile(r"^/([A-Za-z0-9][A-Za-z0-9._-]*)$")
WESTON_RE = re.compile(r"^/weston/([A-Za-z0-9][A-Za-z0-9._-]*)$")


def make_handler(site):
  class Handler(SimpleHTTPRequestHandler):
    server_version = "self-hosted-installer"

    def __init__(self, *args, **kwargs):
      super().__init__(*args, directory=site, **kwargs)

    def log_message(self, fmt, *args):
      print("%s - %s" % (self.address_string(), fmt % args))

    def end_headers(self):
      self.send_header("X-Content-Type-Options", "nosniff")
      super().end_headers()

    def send_installer(self, rel):
      full = os.path.join(site, rel)
      try:
        f = open(full, "rb")
      except OSError:
        self.send_error(404, "Not Found")
        return
      with f:
        size = os.fstat(f.fileno()).st_size
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(size))
        self.send_header("Content-Disposition", 'attachment; filename="installer"')
        self.send_header("Cache-Control", "no-transform, max-age=300")
        self.send_header("Vary", "User-Agent")
        self.end_headers()
        if self.command != "HEAD":
          self.copyfile(f, self.wfile)

    def route(self):
      path = unquote(urlsplit(self.path).path)
      ua = self.headers.get("User-Agent", "") or ""
      old = bool(OLD_AGNOS.match(ua))
      device = bool(ANY_SETUP.match(ua))

      if path in ("/favicon.ico",):
        self.path = "/assets/favicon.ico"
        return super().do_GET() if self.command == "GET" else super().do_HEAD()
      if path in ("/about", "/about/"):
        self.path = "/index.html"
        return super().do_GET() if self.command == "GET" else super().do_HEAD()
      if path == "/":
        if old:
          return self.send_installer(os.path.join("weston", "_default"))
        if device:
          return self.send_installer("_default")
        self.path = "/index.html"
        return super().do_GET() if self.command == "GET" else super().do_HEAD()
      if len(path) > 1 and path.endswith("/") and not os.path.isdir(os.path.join(site, path.strip("/"))):
        self.send_response(301)
        self.send_header("Location", path.rstrip("/"))
        self.send_header("Content-Length", "0")
        self.end_headers()
        return
      if re.match(r"^/(weston/)?_", path):
        return self.send_error(404, "Not Found")
      m = WESTON_RE.match(path)
      if m and not m.group(1).startswith("_"):
        return self.send_installer(os.path.join("weston", m.group(1)))
      m = PATH_RE.match(path)
      if m and m.group(1) not in ("index.html", "robots.txt"):
        name = m.group(1)
        if old and os.path.isfile(os.path.join(site, "weston", name)):
          return self.send_installer(os.path.join("weston", name))
        return self.send_installer(name)
      if path.startswith("/assets/") or path in ("/index.html", "/robots.txt"):
        return super().do_GET() if self.command == "GET" else super().do_HEAD()
      return self.send_error(404, "Not Found")

    def do_GET(self):
      self.route()

    def do_HEAD(self):
      self.route()

  return Handler


def main():
  ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  ap.add_argument("--port", type=int, default=8000)
  ap.add_argument("--bind", default="0.0.0.0")
  ap.add_argument("--site", default=DEFAULT_SITE)
  a = ap.parse_args()
  httpd = ThreadingHTTPServer((a.bind, a.port), make_handler(os.path.abspath(a.site)))
  print(f"serving {a.site} on http://{a.bind}:{a.port}/ (plain HTTP; enter http://<address>:{a.port}/<path> on the device)")
  try:
    httpd.serve_forever()
  except KeyboardInterrupt:
    pass


if __name__ == "__main__":
  main()
