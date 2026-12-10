from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path


def main() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "playwright", "install", "--dry-run", "chromium"],
        check=True,
        capture_output=True,
        text=True,
    )
    match = re.search(r"^\s*Install location:\s*(.+)$", result.stdout, re.MULTILINE)
    if not match:
        raise SystemExit("Could not determine Playwright Chromium install location")

    install_dir = Path(match.group(1).strip())
    candidates = (
        install_dir / "chrome-linux64" / "chrome",
        install_dir / "chrome-linux" / "chrome",
    )
    for candidate in candidates:
        if candidate.is_file():
            print(candidate)
            return
    raise SystemExit(f"Playwright Chromium executable not found under {install_dir}")


if __name__ == "__main__":
    main()
