"""Which GCL produced a ledger entry: package version and source commit.

The commit comes from GCL_BUILD_COMMIT (set at image build time, see Containerfile) or, when running from
a git checkout, from the checkout's HEAD. It is empty when neither is available, and the forward
evaluation (governed-evidence G6) then cannot verify which GCL ran.
"""

from __future__ import annotations

from functools import lru_cache
from importlib import metadata
from pathlib import Path


def _git_head(start: Path) -> str:
    for d in (start, *start.parents):
        head = d / ".git" / "HEAD"
        if head.is_file():
            ref = head.read_text().strip()
            if not ref.startswith("ref: "):
                return ref
            ref_file = d / ".git" / ref[5:]
            if ref_file.is_file():
                return ref_file.read_text().strip()
            packed = d / ".git" / "packed-refs"
            if packed.is_file():
                for line in packed.read_text().splitlines():
                    if line.endswith(" " + ref[5:]):
                        return line.split()[0]
            return ""
    return ""


@lru_cache(maxsize=1)
def build_info() -> dict[str, str]:
    from gcl.config import get_settings

    try:
        version = metadata.version("governed-cognitive-loop")
    except metadata.PackageNotFoundError:
        version = ""
    commit = get_settings().build_commit or _git_head(Path(__file__).resolve().parent)
    return {"gcl_version": version, "gcl_commit": commit}
