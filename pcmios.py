"""Entry point to launch the PCMIOS desktop tool."""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path


def resolve_workspace_dir() -> Path:
    """Return persistent directory for profiles (next to .exe when frozen, else repo root)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _setup_logging(workspace: Path) -> None:
    log_path = workspace / "pcmios.log"
    if sys.stdout is None or sys.stderr is None:
        log_file = open(log_path, "w", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = log_file  # type: ignore[assignment]
        if sys.stderr is None:
            sys.stderr = log_file  # type: ignore[assignment]
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[logging.FileHandler(log_path, mode="w", encoding="utf-8")],
        force=True,
    )
    logging.getLogger("pcmios").info("Launcher starting workspace=%s frozen=%s", workspace, getattr(sys, "frozen", False))


def main() -> None:
    workspace = resolve_workspace_dir()
    if str(workspace) not in sys.path:
        sys.path.insert(0, str(workspace))
    os.chdir(workspace)
    _setup_logging(workspace)

    from pcmios.ui.app import PCMIOSApp

    app = PCMIOSApp(workspace_dir=workspace)
    app.mainloop()


if __name__ == "__main__":
    main()
