"""YidStore Connector.

Home Assistant Core cannot write to the Supervisor's local add-ons folder on
HA OS. This add-on can (``/addons`` is mapped read-write), so the YidStore
integration hands it jobs:

* ``install``   - download the app archive from YidStore and unpack it into
                  ``/addons/<slug>``
* ``uninstall`` - remove ``/addons/<slug>``

Everything goes through the Supervisor's Core API proxy using the add-on's
own SUPERVISOR_TOKEN. The archive is fetched by YidStore itself with the
integration's settings (including its token, if one is set), so this add-on
never needs a token, a password or the address of the app server.
"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

CORE_API = "http://supervisor/core/api/yidstore/connector"
ADDONS_DIR = Path("/addons")
OPTIONS_FILE = Path("/data/options.json")
SLUG_RE = re.compile(r"^[a-z0-9_]+$")
CONFIG_NAMES = ("config.yaml", "config.yml", "config.json")
MAX_ARCHIVE_BYTES = 200 * 1024 * 1024
# Marks an /addons folder as installed by YidStore.
MARKER = ".yidstore"


def log(msg: str) -> None:
    print(f"[yidstore-connector] {msg}", flush=True)


def poll_seconds() -> int:
    try:
        return max(5, int(json.loads(OPTIONS_FILE.read_text()).get("poll_seconds", 15)))
    except Exception:
        return 15


def request(path: str, data: dict | None = None, timeout: int = 30) -> bytes:
    token = os.environ.get("SUPERVISOR_TOKEN", "")
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(
        f"{CORE_API}/{path}",
        data=body,
        method="POST" if body is not None else "GET",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read(MAX_ARCHIVE_BYTES + 1)


def _http_error_text(exc: urllib.error.HTTPError) -> str:
    """Prefer the message YidStore put in the response over the bare status."""
    try:
        body = json.loads(exc.read() or b"{}")
        if isinstance(body, dict) and body.get("error"):
            return str(body["error"])
    except Exception:
        pass
    return f"YidStore answered HTTP {exc.code}"


def _config_slug(addon_dir: Path) -> str | None:
    """The slug Home Assistant will use for the app (from its config file)."""
    for name in CONFIG_NAMES:
        path = addon_dir / name
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if name.endswith(".json"):
            try:
                return str(json.loads(text).get("slug") or "") or None
            except Exception:
                return None
        m = re.search(r"^slug:\s*[\"']?([A-Za-z0-9_\-]+)", text, re.M)
        return m.group(1) if m else None
    return None


def _safe_extract(zf: zipfile.ZipFile, dest: Path) -> None:
    root = dest.resolve()
    for member in zf.infolist():
        target = (dest / member.filename).resolve()
        if target != root and root not in target.parents:
            raise RuntimeError(f"Unsafe path in archive: {member.filename}")
    zf.extractall(dest)


def _addon_root(extracted: Path) -> Path:
    """The folder holding the add-on's config file.

    Archives usually wrap everything in one top-level folder; some repos
    keep the add-on one level deeper.
    """
    for candidate in [extracted, *sorted(p for p in extracted.iterdir() if p.is_dir())]:
        if any((candidate / n).is_file() for n in CONFIG_NAMES):
            return candidate
    entries = [p for p in extracted.iterdir() if not p.name.startswith(".")]
    if len(entries) == 1 and entries[0].is_dir():
        inner = entries[0]
        for candidate in [inner, *sorted(p for p in inner.iterdir() if p.is_dir())]:
            if any((candidate / n).is_file() for n in CONFIG_NAMES):
                return candidate
        return inner
    return extracted


def _folders_with_slug(slug: str | None) -> list[Path]:
    """Add-on folders in /addons whose config file declares this slug."""
    if not slug or not ADDONS_DIR.is_dir():
        return []
    found = []
    for child in sorted(ADDONS_DIR.iterdir()):
        if child.is_dir() and not child.name.startswith(".") and _config_slug(child) == slug:
            found.append(child)
    return found


def _norm(name: str) -> str:
    """Folder/repo name compared the way YidStore builds app slugs."""
    return re.sub(r"[^a-z0-9_]", "_", name.lower().replace("-", "_"))


def _ours(folder: Path, job_slug: str, addon_slug: str | None, repo: str = "") -> bool:
    """A folder YidStore may update or replace.

    Folders YidStore installed carry a marker file. Older installs, and
    copies put in by hand from the same repository, have no marker but sit
    in a folder named after the app or its repository (``pifleet-addon`` for
    the repository ``pifleet-addon``, slug ``pifleet_addon``), so those names
    are accepted too. Anything else in /addons belongs to the user (or
    another store) and is never overwritten or removed.
    """
    if (folder / MARKER).is_file():
        return True
    names = {n for n in (job_slug, addon_slug or "", repo) if n}
    return folder.name in names or _norm(folder.name) in {_norm(n) for n in names}


def _target_folder(default: Path, slug: str | None, repo: str = "") -> tuple[Path, list[Path]]:
    """Where the app goes, and copies to remove.

    An app that is already installed is updated in ITS folder, so Home
    Assistant offers the update ("No update available" otherwise). Only
    folders YidStore owns are reused or removed: if another folder declares
    the same slug and was not installed by YidStore, the install stops
    instead of replacing it.
    """
    existing = _folders_with_slug(slug)
    if not existing:
        return default, []
    mine = [f for f in existing if _ours(f, default.name, slug, repo)]
    foreign = [f for f in existing if f not in mine]
    if len(existing) == 1 and foreign:
        # The only copy of this exact app (its config declares the same
        # slug, so Home Assistant sees it as this app) was put there by
        # hand under another name. Update it where it is; it gets the
        # marker so it counts as YidStore's from now on.
        log(f"Updating {slug} in /addons/{foreign[0].name} (installed by hand)")
        return foreign[0], []
    if foreign:
        raise RuntimeError(
            f"The app '{slug}' is already installed in /addons/{foreign[0].name}, "
            "which YidStore did not install, and other copies of it exist. "
            "Remove the copies you do not use first to install it from YidStore."
        )
    others = [f for f in mine if f != default]
    if others:
        dupes = [default] if default in mine else []
        return others[0], dupes
    return default, []


def install(job: dict, require_existing: bool = False) -> dict:
    try:
        data = request(f"fetch/{job['id']}", timeout=300)
    except urllib.error.HTTPError as exc:
        raise RuntimeError(_http_error_text(exc)) from None
    if not data.startswith(b"PK"):
        raise RuntimeError("YidStore did not send a valid app archive")
    if len(data) > MAX_ARCHIVE_BYTES:
        raise RuntimeError("Archive is too large")

    with tempfile.TemporaryDirectory(prefix="yidstore_") as td:
        tmp = Path(td)
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            _safe_extract(zf, tmp)
        src = _addon_root(tmp)
        addon_slug = _config_slug(src)

        ADDONS_DIR.mkdir(parents=True, exist_ok=True)
        dest, dupes = _target_folder(ADDONS_DIR / job["slug"], addon_slug, str(job.get("repo") or ""))
        if require_existing and not dest.is_dir():
            raise RuntimeError("Not installed here; nothing staged")
        staging = ADDONS_DIR / f".{dest.name}.new"
        if staging.exists():
            shutil.rmtree(staging)
        shutil.copytree(src, staging)
        (staging / MARKER).write_text(json.dumps({"slug": job["slug"]}))
        if dest.exists():
            shutil.rmtree(dest)
        staging.rename(dest)
        for dupe in dupes:
            shutil.rmtree(dupe, ignore_errors=True)
            log(f"Removed duplicate copy {dupe.name} (same app as {dest.name})")

    config_found = any((dest / n).is_file() for n in CONFIG_NAMES)
    log(f"Installed {addon_slug or job['slug']} in {dest.name} (config found: {config_found})")
    return {"ok": True, "config_found": config_found, "addon_slug": addon_slug}


def stage(job: dict) -> dict:
    """Put a newer version in place for an app that is installed, so the
    Supervisor offers the update. Never creates a new folder."""
    return install(job, require_existing=True)


def uninstall(job: dict) -> dict:
    dest = ADDONS_DIR / job["slug"]
    if dest.is_symlink():
        raise RuntimeError("Refusing to remove a linked folder")
    if dest.exists():
        shutil.rmtree(dest)
    log(f"Removed {job['slug']}")
    return {"ok": True}


def handle(job: dict) -> None:
    result: dict = {"id": job.get("id")}
    try:
        if not SLUG_RE.match(str(job.get("slug", ""))):
            raise RuntimeError("Invalid app slug")
        action = job.get("action")
        if action == "install":
            result.update(install(job))
        elif action == "stage":
            result.update(stage(job))
        elif action == "uninstall":
            result.update(uninstall(job))
        else:
            raise RuntimeError(f"Unknown action: {action}")
    except Exception as exc:  # report every failure back to YidStore
        log(f"Job {job.get('id')} failed: {exc}")
        result.update({"ok": False, "error": str(exc)})
    try:
        request("result", result)
    except Exception as exc:
        log(f"Could not report result: {exc}")


def main() -> None:
    log("Started")
    waiting_logged = False
    while True:
        try:
            jobs = json.loads(request("jobs")).get("jobs", [])
            if waiting_logged:
                log("Connected to YidStore")
                waiting_logged = False
            for job in jobs:
                handle(job)
            # Stay responsive right after work, otherwise poll at the set pace.
            time.sleep(2 if jobs else poll_seconds())
        except urllib.error.HTTPError as exc:
            if not waiting_logged:
                log(f"YidStore not reachable yet (HTTP {exc.code}). Is the YidStore integration set up?")
                waiting_logged = True
            time.sleep(30)
        except Exception as exc:
            if not waiting_logged:
                log(f"Waiting for Home Assistant: {exc}")
                waiting_logged = True
            time.sleep(15)


if __name__ == "__main__":
    main()
