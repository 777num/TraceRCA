"""TraceRCA: collect evidence, diagnose, review expectations, prevent regressions."""

import hashlib
from pathlib import Path

__version__ = "0.1.0"


def runtime_source_fingerprint() -> str:
    """Hash the package bytes, independently of its absolute installation path."""
    root = Path(__file__).resolve().parent
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*.py")):
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


# Python caches imported modules. A long-running service must not label old
# in-memory code with a newly edited file's hash and call it a fresh version.
LOADED_SOURCE_SHA256 = runtime_source_fingerprint()
