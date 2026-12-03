"""Parse one untrusted file in its own process, under a memory and CPU cap.

:mod:`plural.files` starts this module for every PDF and Office parse, so a
parser that hangs, crashes, or exhausts memory takes down only this process.
It reads one JSON header line and then the file's bytes on stdin, and writes
one JSON result on stdout.
"""

from __future__ import annotations

import contextlib
import json
import sys
from typing import Any


def limit(memory: int, cpu_s: int) -> None:
    """Cap this process's address space and CPU time where the OS allows it.

    Args:
        memory: Most bytes of address space.
        cpu_s: Most seconds of CPU time.
    """
    try:
        import resource
    except ImportError:
        return
    for name, value in (("RLIMIT_AS", memory), ("RLIMIT_CPU", cpu_s)):
        which = getattr(resource, name, None)
        if which is None:
            continue
        with contextlib.suppress(ValueError, OSError):
            resource.setrlimit(which, (value, value))


def run(header: dict[str, Any], data: bytes) -> dict[str, Any]:
    """One parse, as the JSON result :func:`plural.files._isolated` reads.

    Returns:
        ``text``, ``pages``, and ``converter`` for a conversion, ``pages`` for
        a page count, ``status`` and ``message`` for a refusal, ``crash`` for
        an unexpected error in the converter, or ``configuration`` for a
        missing optional dependency.
    """
    from plural import files
    from plural.errors import ConfigurationError
    from plural.types import FileContent

    part = FileContent.model_construct(name=header.get("name"))
    limit(int(header["memory"]), int(header["cpu_s"]))
    try:
        if header["op"] == "pages":
            return {"pages": files.pdf_pages(data, part)}
        text, pages, converter = files.convert(str(header["kind"]), data, part)
        return {"text": text, "pages": pages, "converter": converter}
    except files.FileRefused as exc:
        return {"status": exc.status_code or 400, "message": exc.message}
    except ConfigurationError as exc:
        return {"configuration": exc.message}
    except MemoryError:
        mib = int(header["memory"]) // (1024 * 1024)
        refused = files._refuse(f"converting it needs more than {mib} MiB", 413, part)
    except RecursionError:
        refused = files._refuse("it is nested too deeply to convert", 413, part)
    except Exception as exc:
        return {"crash": type(exc).__name__}
    return {"status": refused.status_code, "message": refused.message}


def main() -> None:
    """Read the request on stdin and write the result on stdout."""
    stdin = sys.stdin.buffer
    header = json.loads(stdin.readline())
    result = run(header, stdin.read())
    sys.stdout.write(json.dumps(result))
    sys.stdout.flush()


if __name__ == "__main__":
    main()
