#!/usr/bin/env python3
"""Build custom openpilot installer binaries for your own installer.yourdomain.tld.

comma's setup installer is an aarch64 program. Inside it, the clone URL and the branch are
fixed-size text fields: the value, a '?' marker, spaces, then a NUL byte. This tool downloads the
official installer binaries from installer.comma.ai (or takes local copies), rewrites those two
fields in place without changing the file size, and writes the result into site/ under the URL
path you choose. One DRM installer (AGNOS 14 and newer) and one Weston installer (AGNOS 13 and
older) are written for every path, so the web server can hand each comma device the right one.

usage:
  patch_installer.py build --owner OWNER --repo REPO [--branch BRANCH] [--path PATH] [--default]
  patch_installer.py build --config targets.txt
  patch_installer.py show [INSTALLER ...]
  patch_installer.py fetch [--base-dir DIR] [--force]

examples:
  python3 patch_installer.py build --owner YOUR_GITHUB_ORG --repo YOUR_REPO --branch main --default
  python3 patch_installer.py build --owner YOUR_GITHUB_ORG --repo YOUR_REPO --branch devel --path beta
  python3 patch_installer.py show site/main site/weston/main

Only the Python standard library is needed.
"""
import argparse
import hashlib
import os
import re
import struct
import sys
import tempfile
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_SITE = os.path.join(HERE, "site")
DEFAULT_BASE_DIR = os.path.join(HERE, ".installer-base")

# Official base installers. installer.comma.ai picks the build from the User-Agent, exactly like a
# comma device: "AGNOSSetup-<contents of /VERSION>". AGNOS 13 and older get the Weston build,
# AGNOS 14 and newer get the DRM build.
BASE_SOURCE = "https://installer.comma.ai/commaai/master"
BASES = {
  "drm": {"ua": "AGNOSSetup-19.9", "file": "drm-installer", "label": "DRM installer (AGNOS 14 and newer)"},
  "weston": {"ua": "AGNOSSetup-10.1", "file": "weston-installer", "label": "Weston installer (AGNOS 13 and older)"},
}

# Internal file names for the installer served at the bare root "/". The web-server configs map
# "/" to these files. They start with "_" so they can never collide with a user path.
ROOT_DRM = "_default"
ROOT_WESTON = os.path.join("weston", "_default")

RESERVED_PATHS = {
  "assets", "weston", "index.html", "index.htm", "robots.txt", "favicon.ico", "about",
  "default", "site",
}
PATH_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
OWNER_OK = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")
REPO_OK = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
URL_OK = re.compile(r"^https://github\.com/([^/]+)/([^/]+)\.git$")

URL_RE = re.compile(rb"https://[^\x00\s?]*\.git\?")

EM_AARCH64 = 183


class ToolError(Exception):
  pass


# ---------------------------------------------------------------- ELF checks

def check_elf(data, what):
  """Refuse anything that is not an aarch64 ELF executable (for example an HTML error page)."""
  if data[:4] != b"\x7fELF":
    hint = ""
    if data[:64].lstrip()[:1] == b"<":
      hint = " (it looks like an HTML page, not an installer)"
    raise ToolError(f"{what}: not an ELF file{hint}. comma setup only accepts installer files that start with the ELF magic bytes.")
  if len(data) < 64:
    raise ToolError(f"{what}: truncated ELF file")
  if data[4] != 2:
    raise ToolError(f"{what}: not a 64-bit ELF file")
  endian = "<" if data[5] == 1 else ">"
  e_type, e_machine = struct.unpack(endian + "HH", data[16:20])
  if e_machine != EM_AARCH64:
    raise ToolError(f"{what}: not an aarch64 ELF file (e_machine {e_machine}); comma devices need the aarch64 installer")
  if e_type not in (2, 3):
    raise ToolError(f"{what}: not an ELF executable (e_type {e_type})")


# ---------------------------------------------------------------- field handling

def field_end(data, start):
  end = data.find(b"\x00", start)
  if end < 0:
    raise ToolError("field is not NUL terminated")
  return end


def find_fields(data):
  urls = [m.start() for m in URL_RE.finditer(data)]
  if len(urls) != 1:
    raise ToolError(f"expected exactly one clone URL field, found {len(urls)}")
  u = urls[0]
  u_end = field_end(data, u)
  # the branch field is the next NUL-terminated string that contains the '?' marker
  b = u_end + 1
  for _ in range(8):
    b_end = field_end(data, b)
    cand = data[b:b_end]
    if b"?" in cand and re.fullmatch(rb"[\x21-\x7e]*\?[ ]*", cand):
      return (u, u_end), (b, b_end)
    b = b_end + 1
  raise ToolError("branch field not found after the clone URL")


def value_of(data, field):
  s = bytes(data[field[0]:field[1]])
  return s[:s.index(b"?")].decode("ascii")


def pad(value, size, name):
  raw = value.encode("ascii") + b"?"
  if len(raw) > size:
    raise ToolError(f"{name} '{value}' is too long: {len(value)} chars, this installer field holds at most {size - 1}")
  return raw + b" " * (size - len(raw))


def inspect(data, what):
  check_elf(data, what)
  try:
    uf, bf = find_fields(data)
  except ToolError as e:
    raise ToolError(f"{what}: {e}")
  return uf, bf


def patch_bytes(data, url, branch, what="installer"):
  """Return a patched copy of data. Same size, only the two fields change."""
  uf, bf = inspect(data, what)
  out = bytearray(data)
  out[uf[0]:uf[1]] = pad(url, uf[1] - uf[0], "URL")
  out[bf[0]:bf[1]] = pad(branch, bf[1] - bf[0], "branch")
  out = bytes(out)
  if len(out) != len(data):
    raise ToolError(f"{what}: patched file size changed")
  # everything outside the two fields must be byte-identical
  for lo, hi in ((0, uf[0]), (uf[1], bf[0]), (bf[1], len(data))):
    if out[lo:hi] != data[lo:hi]:
      raise ToolError(f"{what}: bytes outside the URL and branch fields changed")
  uf2, bf2 = inspect(out, what)
  if (uf2, bf2) != (uf, bf) or value_of(out, uf2) != url or value_of(out, bf2) != branch:
    raise ToolError(f"{what}: round-trip check failed")
  return out


# ---------------------------------------------------------------- validation

def check_owner(owner):
  if not OWNER_OK.match(owner or ""):
    raise ToolError(f"invalid GitHub owner '{owner}': use letters, digits and hyphens (not starting or ending with a hyphen), at most 39 chars")
  return owner


def check_repo(repo):
  if repo.endswith(".git"):
    repo = repo[:-4]
  if not REPO_OK.match(repo or "") or repo in (".", ".."):
    raise ToolError(f"invalid GitHub repository name '{repo}': use letters, digits, '.', '_' and '-'")
  return repo


def check_branch(branch):
  b = branch or ""
  why = None
  if not b:
    why = "it is empty"
  elif not re.fullmatch(r"[\x21-\x7e]+", b):
    why = "only printable ASCII without spaces is allowed"
  elif any(c in b for c in "~^:?*[\\\\'\"]"):
    why = "it contains a character git does not allow in branch names (~ ^ : ? * [ \\\\ or quotes)"
  elif ".." in b or "@{" in b or b == "@":
    why = "it contains '..' or '@{'"
  elif b.startswith("/") or b.endswith("/") or "//" in b:
    why = "it starts or ends with '/' or contains '//'"
  elif b.endswith("."):
    why = "it ends with '.'"
  elif any(part.startswith(".") or part.endswith(".lock") for part in b.split("/")):
    why = "a slash-separated part starts with '.' or ends with '.lock'"
  if why:
    raise ToolError(f"invalid branch '{branch}': {why}")
  return b


def check_path(path):
  p = path or ""
  if not PATH_OK.match(p):
    raise ToolError(f"invalid URL path '{path}': use one segment of letters, digits, '.', '_' or '-', starting with a letter or digit, at most 64 chars. If the branch name cannot be used as a URL path, pick a short alias with --path.")
  if p.lower() in RESERVED_PATHS or p.lower().startswith("_"):
    raise ToolError(f"URL path '{path}' is reserved by the site; choose another --path")
  if p.endswith(".") or ".." in p:
    raise ToolError(f"invalid URL path '{path}': must not end with '.' or contain '..'")
  return p


def make_url(owner, repo):
  return f"https://github.com/{check_owner(owner)}/{check_repo(repo)}.git"


def split_url(url):
  m = URL_OK.match(url or "")
  if not m:
    raise ToolError(f"invalid --url '{url}': expected https://github.com/<owner>/<repo>.git")
  return m.group(1), m.group(2)


# ---------------------------------------------------------------- base installers

def download(url, ua, timeout=60):
  req = urllib.request.Request(url, headers={"User-Agent": ua})
  try:
    with urllib.request.urlopen(req, timeout=timeout) as resp:
      if resp.status != 200:
        raise ToolError(f"download failed: HTTP {resp.status} from {url}")
      return resp.read()
  except urllib.error.HTTPError as e:
    raise ToolError(f"download failed: HTTP {e.code} from {url}")
  except (urllib.error.URLError, TimeoutError, OSError) as e:
    raise ToolError(f"download failed: {url}: {e}. Check the internet connection, or pass local base installers with --drm-base and --weston-base.")


def fetch_bases(base_dir, force=False, source=BASE_SOURCE, quiet=False):
  os.makedirs(base_dir, exist_ok=True)
  paths = {}
  for kind, info in BASES.items():
    dest = os.path.join(base_dir, info["file"])
    if force or not os.path.exists(dest):
      if not quiet:
        print(f"downloading {info['label']} from {source} ...")
      data = download(source, info["ua"])
      inspect(data, f"downloaded {info['label']}")
      fd, tmp = tempfile.mkstemp(dir=base_dir)
      with os.fdopen(fd, "wb") as f:
        f.write(data)
      os.replace(tmp, dest)
    else:
      with open(dest, "rb") as f:
        inspect(f.read(), dest)
    paths[kind] = dest
  return paths


def load_base(path, kind):
  try:
    with open(path, "rb") as f:
      data = f.read()
  except OSError as e:
    raise ToolError(f"cannot read {BASES[kind]['label']}: {e}")
  inspect(data, path)
  return data


# ---------------------------------------------------------------- targets

class Target:
  def __init__(self, path, owner, repo, branch, default=False):
    self.branch = check_branch(branch)
    self.url = make_url(owner, repo)
    self.default = default
    if path is None:
      path = self.branch
    self.path = check_path(path)

  def __repr__(self):
    return f"{self.path}: {self.url} @ {self.branch}" + (" (default at /)" if self.default else "")


def read_config(path):
  """targets file lines: PATH OWNER REPO BRANCH [default]   (# starts a comment)"""
  targets = []
  try:
    lines = open(path, encoding="utf-8").read().splitlines()
  except OSError as e:
    raise ToolError(f"cannot read config: {e}")
  for n, line in enumerate(lines, 1):
    line = line.split("#", 1)[0].strip()
    if not line:
      continue
    parts = line.split()
    if len(parts) not in (4, 5) or (len(parts) == 5 and parts[4].lower() != "default"):
      raise ToolError(f"{path}:{n}: expected 'PATH OWNER REPO BRANCH [default]', got: {line}")
    try:
      targets.append(Target(parts[0], parts[1], parts[2], parts[3], len(parts) == 5))
    except ToolError as e:
      raise ToolError(f"{path}:{n}: {e}")
  if not targets:
    raise ToolError(f"{path}: no targets")
  return targets


def check_targets(targets):
  seen = {}
  defaults = [t for t in targets if t.default]
  if len(defaults) > 1:
    raise ToolError("more than one target is marked default: " + ", ".join(t.path for t in defaults))
  for t in targets:
    key = t.path.lower()
    if key in seen:
      raise ToolError(f"URL path '{t.path}' is used twice (paths are matched case-insensitively on some hosts)")
    seen[key] = t
  return targets


# ---------------------------------------------------------------- writing

def write_file(path, data):
  os.makedirs(os.path.dirname(path), exist_ok=True)
  fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path))
  with os.fdopen(fd, "wb") as f:
    f.write(data)
  os.chmod(tmp, 0o644)
  os.replace(tmp, path)


def sha256(data):
  return hashlib.sha256(data).hexdigest()


def build(targets, site, bases, clean=False):
  check_targets(targets)
  drm = load_base(bases["drm"], "drm")
  weston = load_base(bases["weston"], "weston")
  if clean:
    clean_generated(site)
  results = []
  # patch everything first, so a validation error never leaves half-written output
  planned = []
  for t in targets:
    planned.append((os.path.join(site, t.path), patch_bytes(drm, t.url, t.branch, bases["drm"]), t))
    planned.append((os.path.join(site, "weston", t.path), patch_bytes(weston, t.url, t.branch, bases["weston"]), t))
    if t.default:
      planned.append((os.path.join(site, ROOT_DRM), patch_bytes(drm, t.url, t.branch, bases["drm"]), t))
      planned.append((os.path.join(site, ROOT_WESTON), patch_bytes(weston, t.url, t.branch, bases["weston"]), t))
  for dest, data, t in planned:
    write_file(dest, data)
    # verify what landed on disk
    with open(dest, "rb") as f:
      back = f.read()
    uf, bf = inspect(back, dest)
    if value_of(back, uf) != t.url or value_of(back, bf) != t.branch:
      raise ToolError(f"{dest}: verification failed")
    results.append((dest, t, len(back), sha256(back)))
  return results


def clean_generated(site):
  """Remove previously generated installer files (ELF files at site/ top level and site/weston/)."""
  for d in (site, os.path.join(site, "weston")):
    if not os.path.isdir(d):
      continue
    for name in os.listdir(d):
      p = os.path.join(d, name)
      if os.path.isfile(p):
        with open(p, "rb") as f:
          if f.read(4) == b"\x7fELF":
            os.remove(p)


def show(paths):
  rc = 0
  for p in paths:
    try:
      with open(p, "rb") as f:
        data = f.read()
      uf, bf = inspect(data, p)
      print(f"{p}")
      print(f"  url:    {value_of(data, uf)}  (max {uf[1] - uf[0] - 1} chars)")
      print(f"  branch: {value_of(data, bf)}  (max {bf[1] - bf[0] - 1} chars)")
      print(f"  size:   {len(data)} bytes, aarch64 ELF, sha256 {sha256(data)}")
    except (OSError, ToolError) as e:
      print(f"{p}: {e}", file=sys.stderr)
      rc = 1
  return rc


def site_installers(site):
  found = []
  for d in (site, os.path.join(site, "weston")):
    if os.path.isdir(d):
      for name in sorted(os.listdir(d)):
        p = os.path.join(d, name)
        if os.path.isfile(p):
          with open(p, "rb") as f:
            if f.read(4) == b"\x7fELF":
              found.append(p)
  return found


# ---------------------------------------------------------------- CLI

def main(argv=None):
  ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  sub = ap.add_subparsers(dest="cmd", required=True)

  b = sub.add_parser("build", help="build patched installers into site/")
  b.add_argument("--owner", help="GitHub owner (user or org)")
  b.add_argument("--repo", help="GitHub repository name (any name, not only openpilot)")
  b.add_argument("--url", help="clone URL instead of --owner/--repo: https://github.com/<owner>/<repo>.git")
  b.add_argument("--branch", default="main", help="branch to clone (default: main)")
  b.add_argument("--path", help="URL path that serves this installer (default: the branch name)")
  b.add_argument("--default", action="store_true", help="also serve this installer at the bare root /")
  b.add_argument("--config", help="targets file: lines of 'PATH OWNER REPO BRANCH [default]'")
  b.add_argument("--site", default=DEFAULT_SITE, help="site directory to write into (default: ./site)")
  b.add_argument("--base-dir", default=DEFAULT_BASE_DIR, help="cache directory for downloaded base installers")
  b.add_argument("--drm-base", help="local DRM base installer (AGNOS 14 and newer) instead of downloading")
  b.add_argument("--weston-base", help="local Weston base installer (AGNOS 13 and older) instead of downloading")
  b.add_argument("--refresh", action="store_true", help="download the base installers again")
  b.add_argument("--clean", action="store_true", help="remove previously generated installers from the site first")

  s = sub.add_parser("show", help="print the URL and branch inside installer files")
  s.add_argument("installers", nargs="*", help="installer files (default: every installer in ./site)")
  s.add_argument("--site", default=DEFAULT_SITE)

  f = sub.add_parser("fetch", help="download the official base installers into the cache")
  f.add_argument("--base-dir", default=DEFAULT_BASE_DIR)
  f.add_argument("--force", action="store_true")

  a = ap.parse_args(argv)
  try:
    if a.cmd == "show":
      paths = a.installers or site_installers(a.site)
      if not paths:
        raise ToolError(f"no installer files found in {a.site}; run 'build' first or name the files")
      return show(paths)

    if a.cmd == "fetch":
      paths = fetch_bases(a.base_dir, force=a.force)
      return show([paths["drm"], paths["weston"]])

    # build
    if a.config:
      if a.owner or a.repo or a.url or a.path or a.default or a.branch != "main":
        raise ToolError("--config cannot be combined with --owner/--repo/--url/--branch/--path/--default")
      targets = read_config(a.config)
    else:
      if a.url:
        if a.owner or a.repo:
          raise ToolError("use either --url or --owner/--repo, not both")
        owner, repo = split_url(a.url)
      else:
        if not a.owner or not a.repo:
          raise ToolError("give --owner and --repo (or --url, or --config)")
        owner, repo = a.owner, a.repo
      targets = [Target(a.path, owner, repo, a.branch, a.default)]
    check_targets(targets)

    if bool(a.drm_base) != bool(a.weston_base):
      raise ToolError("pass both --drm-base and --weston-base, or neither")
    if a.drm_base:
      bases = {"drm": a.drm_base, "weston": a.weston_base}
    else:
      bases = fetch_bases(a.base_dir, force=a.refresh)

    results = build(targets, a.site, bases, clean=a.clean)
    for dest, t, size, digest in results:
      kind = "Weston" if os.path.basename(os.path.dirname(dest)) == "weston" else "DRM   "
      print(f"wrote {os.path.relpath(dest)}  [{kind}]  {t.url} @ {t.branch}  sha256 {digest[:16]}")
    print()
    for t in targets:
      where = f"installer.yourdomain.tld/{t.path}"
      if t.default:
        where += "  (also at installer.yourdomain.tld)"
      print(f"  {where}  ->  {t.url} @ {t.branch}")
    if not any(t.default for t in targets) and not os.path.exists(os.path.join(a.site, ROOT_DRM)):
      print("\nnote: no default installer for the bare root / yet. Add --default to serve one there.")
    return 0
  except ToolError as e:
    print(f"error: {e}", file=sys.stderr)
    return 1


if __name__ == "__main__":
  sys.exit(main())
