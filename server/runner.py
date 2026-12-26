"""Run the vendored upstream service from inside the webapp.

The upstream code is unmodified. This launcher only adjusts process-local
settings before handing control to ``vendor/watermarks-remover/service/scripts/server.py``:

* All temporary files live in ``storage/tmp`` (inside the app, outside the
  web-served ``public/`` folder) instead of the machine's shared TEMP folder.
* Directories are created with the parent's inherited permissions. Python's
  default ``tempfile.mkdtemp`` stamps an explicit owner-only ACL on Windows,
  which the restricted token this project is developed under cannot write to.
  Creating the directory ourselves is enough to make the temp round-trip work
  in both a normal shell and that restricted environment.
* No ``__pycache__`` files are written into the vendored tree.
"""

from __future__ import annotations

import os
import runpy
import secrets
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP_ROOT = ROOT / "storage" / "tmp"
SCRIPTS = ROOT / "vendor" / "watermarks-remover" / "service" / "scripts"


def _private_mkdtemp(suffix: str | None = None, prefix: str | None = None, dir: str | None = None) -> str:
    """Like tempfile.mkdtemp, but the new folder inherits its parent's ACL."""
    base = os.fspath(dir) if dir else str(TMP_ROOT)
    prefix = prefix or "tmp"
    suffix = suffix or ""
    for _ in range(100):
        candidate = os.path.join(base, prefix + secrets.token_hex(8) + suffix)
        try:
            os.mkdir(candidate)  # no explicit mode: keep inherited permissions
        except FileExistsError:
            continue
        return candidate
    raise FileExistsError("could not create a unique temporary directory")


def prepare() -> None:
    sys.dont_write_bytecode = True
    os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    TMP_ROOT.mkdir(parents=True, exist_ok=True)
    tmp = str(TMP_ROOT)
    tempfile.tempdir = tmp
    os.environ["TEMP"] = tmp
    os.environ["TMP"] = tmp
    os.environ["TMPDIR"] = tmp
    tempfile.mkdtemp = _private_mkdtemp


def main() -> None:
    prepare()
    sys.path.insert(0, str(SCRIPTS))
    server_py = SCRIPTS / "server.py"
    sys.argv = [str(server_py)] + sys.argv[1:]
    runpy.run_path(str(server_py), run_name="__main__")


if __name__ == "__main__":
    main()
