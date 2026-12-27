#!/usr/bin/env python3
"""Unit tests for patch_installer.py. Run from the repository root:

  python3 -m unittest discover -s tests -v

The tests build small fake aarch64 ELF files with the same URL and branch field layout as the
official comma installers, so they run without network access. If real base installers are present
in .installer-base/ (created by 'patch_installer.py fetch'), the same checks also run on them.
"""
import contextlib
import hashlib
import importlib.util
import io
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("patch_installer", os.path.join(ROOT, "patch_installer.py"))
pi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pi)

URL_FIELD = 105     # bytes, including the '?' marker and padding; holds 104 chars
BRANCH_FIELD = 73   # bytes; holds 72 chars


def fake_elf(url="https://github.com/commaai/openpilot.git", branch="master", machine=183, elf_class=2,
             url_field=URL_FIELD, branch_field=BRANCH_FIELD, etype=3):
  hdr = bytearray(64)
  hdr[0:4] = b"\x7fELF"
  hdr[4] = elf_class
  hdr[5] = 1  # little endian
  hdr[6] = 1
  struct.pack_into("<HH", hdr, 16, etype, machine)
  body = bytes(hdr) + os.urandom(0) + bytes(range(256)) * 8
  u = url.encode() + b"?"
  b = branch.encode() + b"?"
  fields = u + b" " * (url_field - len(u)) + b"\x00" + b + b" " * (branch_field - len(b)) + b"\x00"
  tail = b"/data/openpilot\x00/data/.openpilot_cache\x00" + b"\x11\x22\x33" * 50
  return body + fields + tail


def fields(data):
  uf, bf = pi.find_fields(data)
  return pi.value_of(data, uf), pi.value_of(data, bf)


def outside_equal(a, b):
  uf, bf = pi.find_fields(a)
  return (a[:uf[0]] == b[:uf[0]] and a[uf[1]:bf[0]] == b[uf[1]:bf[0]] and a[bf[1]:] == b[bf[1]:])


class PatchTests(unittest.TestCase):
  def test_patch_sets_url_and_branch(self):
    base = fake_elf()
    out = pi.patch_bytes(base, "https://github.com/example-org/example-fork.git", "devel")
    self.assertEqual(fields(out), ("https://github.com/example-org/example-fork.git", "devel"))

  def test_size_and_elf_preserved(self):
    base = fake_elf()
    out = pi.patch_bytes(base, "https://github.com/example-org/example-fork.git", "devel")
    self.assertEqual(len(out), len(base))
    self.assertEqual(out[:64], base[:64])
    self.assertEqual(out[:4], b"\x7fELF")
    self.assertTrue(outside_equal(base, out))
    pi.check_elf(out, "patched")

  def test_field_layout_kept(self):
    base = fake_elf()
    out = pi.patch_bytes(base, "https://github.com/example-org/x.git", "b")
    uf, bf = pi.find_fields(out)
    u = out[uf[0]:uf[1]]
    self.assertTrue(u.startswith(b"https://github.com/example-org/x.git?"))
    self.assertEqual(u[len(b"https://github.com/example-org/x.git?"):].strip(b" "), b"")
    self.assertEqual(out[uf[1]], 0)
    self.assertEqual(out[bf[1]], 0)

  def test_round_trip_via_strings(self):
    out = pi.patch_bytes(fake_elf(), "https://github.com/example-org/example-fork.git", "feature/one")
    strings = subprocess.run(["strings", "-n", "6"], input=out, capture_output=True, check=True).stdout if shutil.which("strings") else out
    self.assertIn(b"https://github.com/example-org/example-fork.git?", strings)
    self.assertIn(b"feature/one?", strings)
    self.assertNotIn(b"commaai/openpilot", strings)

  def test_repatch_shorter_value_clears_old(self):
    first = pi.patch_bytes(fake_elf(), "https://github.com/example-org/a-very-long-repository-name.git", "long-branch-name")
    second = pi.patch_bytes(first, "https://github.com/o/r.git", "m")
    self.assertEqual(fields(second), ("https://github.com/o/r.git", "m"))
    self.assertNotIn(b"long-branch-name", second)
    self.assertNotIn(b"a-very-long-repository-name", second)

  def test_max_lengths_accepted(self):
    prefix = "https://github.com/example-org/"
    suffix = ".git"
    repo = "r" * (104 - len(prefix) - len(suffix))
    url = prefix + repo + suffix
    self.assertEqual(len(url), 104)
    branch = "b" * 72
    out = pi.patch_bytes(fake_elf(), url, branch)
    self.assertEqual(fields(out), (url, branch))

  def test_too_long_url_refused(self):
    prefix = "https://github.com/example-org/"
    url = prefix + "r" * (105 - len(prefix) - 4) + ".git"
    self.assertEqual(len(url), 105)
    with self.assertRaises(pi.ToolError) as cm:
      pi.patch_bytes(fake_elf(), url, "main")
    self.assertIn("too long", str(cm.exception))
    self.assertIn("104", str(cm.exception))

  def test_too_long_branch_refused(self):
    with self.assertRaises(pi.ToolError) as cm:
      pi.patch_bytes(fake_elf(), "https://github.com/example-org/example-fork.git", "b" * 73)
    self.assertIn("too long", str(cm.exception))
    self.assertIn("72", str(cm.exception))

  def test_rejects_non_elf(self):
    with self.assertRaises(pi.ToolError) as cm:
      pi.patch_bytes(b"Visit using a comma device to use the installer", "https://github.com/o/r.git", "main")
    self.assertIn("not an ELF", str(cm.exception))
    with self.assertRaises(pi.ToolError) as cm:
      pi.patch_bytes(b"<!DOCTYPE html><html></html>", "https://github.com/o/r.git", "main")
    self.assertIn("HTML", str(cm.exception))

  def test_rejects_wrong_architecture(self):
    with self.assertRaises(pi.ToolError) as cm:
      pi.patch_bytes(fake_elf(machine=62), "https://github.com/o/r.git", "main")
    self.assertIn("aarch64", str(cm.exception))

  def test_rejects_32_bit(self):
    with self.assertRaises(pi.ToolError):
      pi.patch_bytes(fake_elf(elf_class=1), "https://github.com/o/r.git", "main")

  def test_rejects_missing_fields(self):
    data = bytearray(fake_elf())
    i = data.find(b"https://github.com/commaai/openpilot.git?")
    data[i:i + 5] = b"xxxxx"
    with self.assertRaises(pi.ToolError) as cm:
      pi.patch_bytes(bytes(data), "https://github.com/o/r.git", "main")
    self.assertIn("clone URL field", str(cm.exception))


class ValidationTests(unittest.TestCase):
  def test_owner(self):
    for ok in ("commaai", "example-org", "a", "A1"):
      self.assertEqual(pi.check_owner(ok), ok)
    for bad in ("", "-abc", "abc-", "has space", "under_score", "a" * 40, "a/b"):
      with self.assertRaises(pi.ToolError, msg=bad):
        pi.check_owner(bad)

  def test_repo(self):
    self.assertEqual(pi.check_repo("openpilot.git"), "openpilot")
    self.assertEqual(pi.check_repo("my_fork.v2"), "my_fork.v2")
    for bad in ("", ".", "..", "a/b", "a b", "a?b"):
      with self.assertRaises(pi.ToolError, msg=bad):
        pi.check_repo(bad)

  def test_branch(self):
    for ok in ("main", "release/1.0", "feature-x_y.z", "v0.9.7"):
      self.assertEqual(pi.check_branch(ok), ok)
    for bad in ("", "a b", "a..b", "a~b", "a^b", "a:b", "a?b", "a*b", "a[b", "a\\b",
                "/a", "a/", "a//b", "a.", ".a", "a/.b", "a.lock", "a@{b", "@", "a'b", 'a"b'):
      with self.assertRaises(pi.ToolError, msg=bad):
        pi.check_branch(bad)

  def test_path(self):
    for ok in ("main", "beta", "v1.2", "my_alias"):
      self.assertEqual(pi.check_path(ok), ok)
    for bad in ("", "a/b", "weston", "assets", "index.html", "_default", ".hidden", "a b", "a..b"):
      with self.assertRaises(pi.ToolError, msg=bad):
        pi.check_path(bad)

  def test_url(self):
    self.assertEqual(pi.split_url("https://github.com/example-org/example-fork.git"), ("example-org", "example-fork"))
    for bad in ("http://github.com/a/b.git", "https://github.com/a/b", "https://example.com/a/b.git", "https://github.com/a/b/c.git"):
      with self.assertRaises(pi.ToolError, msg=bad):
        pi.split_url(bad)


class BuildTests(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.mkdtemp()
    self.drm = os.path.join(self.tmp, "drm-installer")
    self.weston = os.path.join(self.tmp, "weston-installer")
    with open(self.drm, "wb") as f:
      f.write(fake_elf(etype=3))
    with open(self.weston, "wb") as f:
      f.write(fake_elf(etype=2))
    self.site = os.path.join(self.tmp, "site")
    os.makedirs(os.path.join(self.site, "weston"))

  def tearDown(self):
    shutil.rmtree(self.tmp)

  def run_cli(self, *args):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
      rc = pi.main(list(args))
    return rc, out.getvalue(), err.getvalue()

  def base_args(self):
    return ["--site", self.site, "--drm-base", self.drm, "--weston-base", self.weston]

  def read(self, *parts):
    with open(os.path.join(self.site, *parts), "rb") as f:
      return f.read()

  def test_build_single_default(self):
    rc, out, err = self.run_cli("build", "--owner", "example-org", "--repo", "example-fork", "--branch", "main", "--default", *self.base_args())
    self.assertEqual(rc, 0, err)
    for parts in (("main",), ("weston", "main"), ("_default",), ("weston", "_default")):
      self.assertEqual(fields(self.read(*parts)), ("https://github.com/example-org/example-fork.git", "main"), parts)
    self.assertEqual(self.read("main"), self.read("_default"))
    self.assertEqual(self.read("weston", "main"), self.read("weston", "_default"))
    self.assertNotEqual(self.read("main"), self.read("weston", "main"))

  def test_build_without_default_has_no_root(self):
    rc, out, err = self.run_cli("build", "--owner", "example-org", "--repo", "example-fork", *self.base_args())
    self.assertEqual(rc, 0, err)
    self.assertTrue(os.path.exists(os.path.join(self.site, "main")))
    self.assertFalse(os.path.exists(os.path.join(self.site, "_default")))

  def test_multi_branch_and_aliases_from_config(self):
    cfg = os.path.join(self.tmp, "targets.txt")
    with open(cfg, "w") as f:
      f.write("# comment\n"
              "main    example-org  example-fork   main            default\n"
              "beta    example-org  example-fork   devel\n"
              "\n"
              "stable  example-org  another-fork   release/2.0\n")
    rc, out, err = self.run_cli("build", "--config", cfg, *self.base_args())
    self.assertEqual(rc, 0, err)
    expect = {
      "main": ("https://github.com/example-org/example-fork.git", "main"),
      "beta": ("https://github.com/example-org/example-fork.git", "devel"),
      "stable": ("https://github.com/example-org/another-fork.git", "release/2.0"),
      "_default": ("https://github.com/example-org/example-fork.git", "main"),
    }
    for name, want in expect.items():
      self.assertEqual(fields(self.read(name)), want, name)
      self.assertEqual(fields(self.read("weston", name)), want, "weston/" + name)
      for d in (self.read(name), self.read("weston", name)):
        self.assertEqual(d[:4], b"\x7fELF")

  def test_url_option(self):
    rc, out, err = self.run_cli("build", "--url", "https://github.com/example-org/example-fork.git", "--branch", "x", "--path", "alias", *self.base_args())
    self.assertEqual(rc, 0, err)
    self.assertEqual(fields(self.read("alias")), ("https://github.com/example-org/example-fork.git", "x"))

  def test_branch_with_slash_needs_alias(self):
    rc, out, err = self.run_cli("build", "--owner", "example-org", "--repo", "example-fork", "--branch", "feature/x", *self.base_args())
    self.assertEqual(rc, 1)
    self.assertIn("--path", err)
    rc, out, err = self.run_cli("build", "--owner", "example-org", "--repo", "example-fork", "--branch", "feature/x", "--path", "fx", *self.base_args())
    self.assertEqual(rc, 0, err)
    self.assertEqual(fields(self.read("fx")), ("https://github.com/example-org/example-fork.git", "feature/x"))

  def test_error_leaves_no_partial_output(self):
    cfg = os.path.join(self.tmp, "targets.txt")
    with open(cfg, "w") as f:
      f.write("good example-org example-fork main\n")
      f.write("bad example-org example-fork " + "b" * 90 + "\n")
    rc, out, err = self.run_cli("build", "--config", cfg, *self.base_args())
    self.assertEqual(rc, 1)
    self.assertIn("too long", err)
    self.assertFalse(os.path.exists(os.path.join(self.site, "good")))
    self.assertFalse(os.path.exists(os.path.join(self.site, "bad")))

  def test_duplicate_and_double_default_refused(self):
    cfg = os.path.join(self.tmp, "targets.txt")
    with open(cfg, "w") as f:
      f.write("main example-org example-fork main\nmain example-org example-fork devel\n")
    rc, out, err = self.run_cli("build", "--config", cfg, *self.base_args())
    self.assertEqual(rc, 1)
    self.assertIn("twice", err)
    with open(cfg, "w") as f:
      f.write("main example-org example-fork main default\nbeta example-org example-fork devel default\n")
    rc, out, err = self.run_cli("build", "--config", cfg, *self.base_args())
    self.assertEqual(rc, 1)
    self.assertIn("default", err)

  def test_clean_removes_old_installers_only(self):
    self.run_cli("build", "--owner", "example-org", "--repo", "example-fork", "--branch", "old", *self.base_args())
    with open(os.path.join(self.site, "index.html"), "w") as f:
      f.write("<html></html>")
    rc, out, err = self.run_cli("build", "--owner", "example-org", "--repo", "example-fork", "--branch", "new", "--clean", *self.base_args())
    self.assertEqual(rc, 0, err)
    self.assertFalse(os.path.exists(os.path.join(self.site, "old")))
    self.assertFalse(os.path.exists(os.path.join(self.site, "weston", "old")))
    self.assertTrue(os.path.exists(os.path.join(self.site, "new")))
    self.assertTrue(os.path.exists(os.path.join(self.site, "index.html")))

  def test_bad_base_refused(self):
    html = os.path.join(self.tmp, "page.html")
    with open(html, "wb") as f:
      f.write(b"<!DOCTYPE html><html>not found</html>")
    rc, out, err = self.run_cli("build", "--owner", "example-org", "--repo", "example-fork",
                                "--site", self.site, "--drm-base", html, "--weston-base", self.weston)
    self.assertEqual(rc, 1)
    self.assertIn("not an ELF", err)

  def test_show(self):
    self.run_cli("build", "--owner", "example-org", "--repo", "example-fork", "--branch", "main", *self.base_args())
    rc, out, err = self.run_cli("show", os.path.join(self.site, "main"), os.path.join(self.site, "weston", "main"))
    self.assertEqual(rc, 0, err)
    self.assertEqual(out.count("url:    https://github.com/example-org/example-fork.git  (max 104 chars)"), 2)
    self.assertEqual(out.count("branch: main  (max 72 chars)"), 2)
    rc, out, err = self.run_cli("show", "--site", self.site)
    self.assertEqual(rc, 0, err)
    self.assertIn("weston", out)

  def test_show_rejects_non_installer(self):
    p = os.path.join(self.tmp, "x")
    with open(p, "wb") as f:
      f.write(b"hello")
    rc, out, err = self.run_cli("show", p)
    self.assertEqual(rc, 1)


REAL = {k: os.path.join(ROOT, ".installer-base", v["file"]) for k, v in pi.BASES.items()}


@unittest.skipUnless(all(os.path.exists(p) for p in REAL.values()), "real base installers not downloaded")
class RealBaseTests(unittest.TestCase):
  def test_real_bases_patch_cleanly(self):
    for kind, path in REAL.items():
      with open(path, "rb") as f:
        base = f.read()
      pi.check_elf(base, path)
      out = pi.patch_bytes(base, "https://github.com/example-org/example-fork.git", "devel", path)
      self.assertEqual(len(out), len(base), kind)
      self.assertEqual(out[:64], base[:64], kind)
      self.assertTrue(outside_equal(base, out), kind)
      self.assertEqual(fields(out), ("https://github.com/example-org/example-fork.git", "devel"), kind)
      uf, bf = pi.find_fields(base)
      self.assertEqual(uf[1] - uf[0] - 1, 104, kind)
      self.assertEqual(bf[1] - bf[0] - 1, 72, kind)


if __name__ == "__main__":
  unittest.main()
