"""``python -m nightreign_overlay`` entry point."""

from __future__ import annotations

import contextlib
import io
import os
import sys


def main() -> int:
    from nightreign_overlay.platforms.elevation import ensure_administrator

    exit_code = ensure_administrator()
    if exit_code is not None:
        return exit_code

    # NumPy may be imported by qfluentwidgets. Set this before importing either library.
    # The Windows OpenBLAS wheel commits large per-thread buffers; the runtime only uses small BLAS calls.
    if sys.platform == "win32" and not any(
        key in os.environ
        for key in (
            "OPENBLAS_NUM_THREADS",
            "OPENBLAS_DEFAULT_NUM_THREADS",
            "GOTO_NUM_THREADS",
            "OMP_NUM_THREADS",
        )
    ):
        os.environ["OPENBLAS_NUM_THREADS"] = "1"

    # qfluentwidgets prints a promotional banner when first imported; keep the console clean.
    with contextlib.redirect_stdout(io.StringIO()):
        import qfluentwidgets  # noqa: F401

    from nightreign_overlay.app import run

    return run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
