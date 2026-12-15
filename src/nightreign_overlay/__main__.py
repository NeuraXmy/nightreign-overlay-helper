"""``python -m nightreign_overlay`` entry point."""

from __future__ import annotations

import argparse
import contextlib
import io
import os
import sys
from collections.abc import Sequence

from nightreign_overlay.core.crash_diagnostics import record_fatal_tracebacks
from nightreign_overlay.core.log import get_logger, setup_logging
from nightreign_overlay.core.native_dumps import configure_windows_minidumps
from nightreign_overlay.core.paths import DATA_DIR_ENV, log_dir
from nightreign_overlay.meta import APP_ID, APP_NAME, APP_VERSION

# __name__ is "__main__" when started with -m; use the application logger in either case.
log = get_logger("nightreign_overlay.startup")


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog=APP_ID, description=APP_NAME)
    parser.add_argument("--minimized", action="store_true", help="start hidden in the system tray")
    parser.add_argument("--data-dir", help=f"directory for settings and logs (also via ${DATA_DIR_ENV})")
    parser.add_argument("--debug", action="store_true", help="force DEBUG logging")
    # Qt consumes its own options (e.g. -platform); ignore anything we do not know.
    args, _unknown = parser.parse_known_args(argv)
    return args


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

    args = parse_args(sys.argv[1:])
    if args.data_dir:
        os.environ[DATA_DIR_ENV] = os.path.abspath(args.data_dir)
    directory = log_dir()
    setup_logging(directory, "DEBUG" if args.debug else "INFO")
    log.info("=== Launching %s %s (PID %d) ===", APP_NAME, APP_VERSION, os.getpid())

    with record_fatal_tracebacks(directory.parent / "crashes"):
        if (
            sys.platform == "win32"
            and getattr(sys, "frozen", False)
            and os.path.basename(sys.executable).casefold() == f"{APP_ID}.exe"
            and not os.environ.get(DATA_DIR_ENV)
        ):
            status = configure_windows_minidumps(directory.parent / "crashes" / "native")
            log.info("Windows native crash dumps: %s", status)
        # qfluentwidgets prints a promotional banner when first imported; keep the console clean.
        with contextlib.redirect_stdout(io.StringIO()):
            import qfluentwidgets  # noqa: F401

        from nightreign_overlay.app import run

        return run(sys.argv, args)


if __name__ == "__main__":
    sys.exit(main())
