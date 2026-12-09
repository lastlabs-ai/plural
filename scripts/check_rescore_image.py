"""Fail when the re-score image can't run a Plural release, naming what's missing.

pluralintel.com re-scores a Trial with no network: it unpacks the release's wheel
onto PYTHONPATH in the sandbox image and runs ``plural.execution.rescore``. So every
runtime dependency the wheel declares must already be installed in the image.

    uv build --wheel
    python scripts/check_rescore_image.py dist/plural-*.whl
    python scripts/check_rescore_image.py dist/plural-*.whl --image plural-sandbox:py3.12

The default image is the published one the re-score uses. Needs Docker.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

IMAGE = "ghcr.io/lastlabs-ai/plural-sandbox:py3.12"

CHECK = r"""
import os, sys, zipfile
from importlib import metadata
from pathlib import Path
from pip._vendor.packaging.requirements import Requirement

site = Path("/tmp/release")
zipfile.ZipFile("/release.whl").extractall(site)
info = next(site.glob("*.dist-info"))
missing = []
for line in metadata.Distribution.at(info).requires or []:
    requirement = Requirement(line)
    if requirement.marker and not requirement.marker.evaluate({"extra": ""}):
        continue
    try:
        have = metadata.version(requirement.name)
    except metadata.PackageNotFoundError:
        missing.append(f"{requirement} (not installed)")
        continue
    if not requirement.specifier.contains(have, prereleases=True):
        missing.append(f"{requirement} (the image has {have})")
if missing:
    print("The re-score image lacks:\n  " + "\n  ".join(missing))
    sys.exit(1)
sys.path.insert(0, str(site))
import plural.execution.rescore
print(f"The re-score image runs {info.name.removesuffix('.dist-info')}.")
"""


def main() -> int:
    """Run the check in the image.

    Returns:
        0 when the image runs the release, 1 naming what it lacks, 2 with no wheel.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("wheel", type=Path, help="The release's built wheel.")
    parser.add_argument("--image", default=IMAGE, help=f"The image to check (default {IMAGE}).")
    args = parser.parse_args()
    wheel = args.wheel.resolve()
    if not wheel.is_file():
        print(f"No wheel at {wheel}.", file=sys.stderr)
        return 2
    command = [
        "docker",
        "run",
        "--rm",
        "--network",
        "none",
        "--platform",
        "linux/amd64",
        "--volume",
        f"{wheel}:/release.whl:ro",
        args.image,
        "python",
        "-c",
        CHECK,
    ]
    return subprocess.run(command, check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main())
