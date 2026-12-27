# self-hosted-installer: your own openpilot installer site

Host your own comma custom-software installer at `installer.yourdomain.tld`, pointed at any GitHub
owner, any repository name and any branch. This repository only builds and serves those installer
files; it does not change anything inside your openpilot branches.

Branch: `openpilot-installer`.

## Why host your own installer

`installer.comma.ai` always clones from `<owner>/openpilot` and does not support custom repository
names. If you include a repo name in the URL (like `installer.comma.ai/<owner>/<repo>/<branch>`), the
site still serves an installer, but it treats `<repo>/<branch>` as a branch name inside
`<owner>/openpilot` and the install fails.

A self-hosted installer fixes this. Each installer file carries the clone URL and branch you choose,
so one domain can serve any GitHub owner, any repository name, and any branch, plus short alias
paths such as `installer.yourdomain.tld/beta`.

## Quick start

You need Python 3 (standard library only) and a web server.

### 1. Build the installer files for your owner, repository and branch

```bash
git clone -b openpilot-installer https://github.com/BogPilot/self-hosted-installer.git
cd self-hosted-installer

python3 patch_installer.py build --owner YOUR_GITHUB_ORG --repo YOUR_REPO --branch main --default
```

The first build downloads the official base installers from `installer.comma.ai` and caches them in
`.installer-base/`. It writes, for the path `main`:

| File | What it is |
|---|---|
| `site/main` | DRM installer (AGNOS 14 and newer), clones `https://github.com/YOUR_GITHUB_ORG/YOUR_REPO.git` at `main` |
| `site/weston/main` | Weston installer (AGNOS 13 and older), same repository and branch |
| `site/_default`, `site/weston/_default` | Copies served at the bare root `/`, because of `--default` |

If you already have base installer files, pass them with `--drm-base FILE --weston-base FILE`
instead of downloading.

### 2. Upload `site/` to your web server

Point DNS for `installer.yourdomain.tld` at your server and upload the **contents** of `site/`
(including the hidden `.htaccess`) to the site's document root. Then use the config for your server:

| Server | Config |
|---|---|
| Apache | `site/.htaccess` (needs `AllowOverride All`, or at least `FileInfo Options Indexes`, plus `mod_rewrite`, `mod_headers` and `mod_env`) |
| nginx | `examples/nginx.conf` |
| Caddy | `examples/Caddyfile` (gets HTTPS certificates automatically) |
| Your computer or LAN, for testing | `python3 examples/serve_local.py` |

None of these configs list branch names. Each installer file is served under its own file name, so
adding a branch or alias never means editing the server config.

### 3. Check it before you use it on a comma device

```bash
# AGNOS 14 and newer get the DRM installer, AGNOS 13 and older get the Weston installer
curl -s -A "AGNOSSetup-19.9" -o /tmp/drm    https://installer.yourdomain.tld/main
curl -s -A "AGNOSSetup-10.1" -o /tmp/weston https://installer.yourdomain.tld/main
file /tmp/drm /tmp/weston                      # both: ELF 64-bit ... ARM aarch64
strings /tmp/drm    | grep -E 'github.com/|\?'  # your clone URL and branch
strings /tmp/weston | grep -E 'github.com/|\?'

# or let the tool read the URL and branch back out of the downloaded files
python3 patch_installer.py show /tmp/drm /tmp/weston

# the bare root, and a browser
curl -sI -A "AGNOSSetup-19.9" https://installer.yourdomain.tld/   # default DRM installer
curl -s   https://installer.yourdomain.tld/ | head -5             # the HTML page
```

Both downloads must start with the ELF magic bytes. comma setup rejects anything else with
"No custom software found at this URL".

Then, on the comma device, open comma setup, choose **Custom Software**, and enter
`installer.yourdomain.tld/main` (or just `installer.yourdomain.tld` if you built with `--default`).

## More branches, forks and short aliases

Run `build` again for each path, or list them all in one targets file:

```bash
python3 patch_installer.py build --owner YOUR_GITHUB_ORG --repo YOUR_REPO --branch devel --path beta
python3 patch_installer.py build --owner YOUR_GITHUB_ORG --repo ANOTHER_REPO --branch release --path stable
```

`examples/targets.example.txt`:

```
main    YOUR_GITHUB_ORG  YOUR_REPO      main       default
beta    YOUR_GITHUB_ORG  YOUR_REPO      devel
stable  YOUR_GITHUB_ORG  ANOTHER_REPO   release
```

```bash
python3 patch_installer.py build --config examples/targets.example.txt --clean
```

| Enter on the device | Installs |
|---|---|
| `installer.yourdomain.tld` | `YOUR_GITHUB_ORG/YOUR_REPO` branch `main` |
| `installer.yourdomain.tld/main` | `YOUR_GITHUB_ORG/YOUR_REPO` branch `main` |
| `installer.yourdomain.tld/beta` | `YOUR_GITHUB_ORG/YOUR_REPO` branch `devel` |
| `installer.yourdomain.tld/stable` | `YOUR_GITHUB_ORG/ANOTHER_REPO` branch `release` |

- `--path` defaults to the branch name. Use `--path` for a short alias, or when the branch name
  contains `/`.
- `--clean` removes previously generated installer files from `site/` first.
- Paths are case-sensitive. A path is one segment of letters, digits, `.`, `_` and `-`.
- `show` with no arguments lists every installer in `site/` with its URL and branch.

## Limits and checks

The clone URL and branch sit in fixed-size fields inside the installer. In the official base
installers the URL field holds 104 characters and the branch field holds 72. `patch_installer.py`
refuses values that do not fit, invalid owner, repository, branch or path names, and base files that
are not aarch64 ELF executables. It never changes the file size, and it checks the patched file
before writing it.

```bash
python3 -m unittest discover -s tests -v
```

## How the site chooses an installer

A comma device on the custom software screen downloads the address you entered. Setup sends the
User-Agent `AGNOSSetup-<contents of /VERSION>`, for example `AGNOSSetup-19.9` or `AGNOSSetup-10.1`.
The server configs use that to choose the file:

- **AGNOS 13 and older** (`AGNOSSetup-` followed by nothing, a single digit 0-9, or 10-13): the
  Weston installer from `weston/<path>`. These releases use the Weston display and cannot run the
  DRM installer.
- **AGNOS 14 and newer**: the DRM installer, the file named like the path.
- **A web browser** opening `/`: `index.html`. Edit that page to describe your own forks.
- `/<path>/` redirects (301) to `/<path>`.

HTTPS and HTTP: when you type an address without a scheme, current comma setup downloads it over
`https://`. The configs also keep plain HTTP working, without redirecting it to HTTPS, for very old
AGNOS devices without synced clocks or CA certificates; enter those addresses with `http://`.
The local test server `examples/serve_local.py` serves plain HTTP only, so enter its address with
`http://`, for example `http://<your computer>:8000/main`.

## Files

| Path | What it is |
|---|---|
| `patch_installer.py` | Downloads the official base installers and writes patched installers into `site/`. |
| `site/.htaccess` | Apache rules. |
| `site/index.html` | The page browsers see at `/`, with placeholder names. |
| `site/assets/` | Favicons and the road logo. |
| `site/weston/` | Weston installers are written here. |
| `examples/nginx.conf` | nginx equivalent of `site/.htaccess`. |
| `examples/Caddyfile` | Caddy equivalent, with automatic HTTPS. |
| `examples/serve_local.py` | Tiny local HTTP server with the same routing, for testing. |
| `examples/targets.example.txt` | Example list of paths, repositories and branches. |
| `tests/test_patch_installer.py` | Unit tests. |

Placeholders used throughout: `YOUR_GITHUB_ORG`, `YOUR_REPO`, `ANOTHER_REPO`, `installer.yourdomain.tld`.

## License

MIT. See `LICENSE`.

---

Need AGNOS version rollback support too? See [BogPilot/AGNOS](https://github.com/BogPilot/AGNOS).
