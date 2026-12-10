#!/usr/bin/env python3
"""Fail closed when an installed runtime drifts from the tested constraints."""

from __future__ import annotations

import argparse
import importlib.metadata
import re
import subprocess
import sys
from pathlib import Path
from typing import Mapping

_ALLOWED_UNPINNED = frozenset({"personal-health-os", "pip"})
_NAME_SEPARATOR = re.compile(r"[-_.]+")


def canonical_name(name: str) -> str:
    return _NAME_SEPARATOR.sub("-", name).lower()


def parse_constraints(path: Path) -> dict[str, str]:
    constraints: dict[str, str] = {}
    for line_number, raw_line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "==" not in line:
            raise ValueError(f"{path}:{line_number}: expected an exact == pin")
        name, version = line.split("==", 1)
        if not name.strip() or not version.strip() or any(char in version for char in " ;#"):
            raise ValueError(f"{path}:{line_number}: unsupported constraint: {raw_line}")
        constraints[canonical_name(name.strip())] = version.strip()
    return constraints


def installed_versions() -> dict[str, str]:
    return {
        canonical_name(name): distribution.version
        for distribution in importlib.metadata.distributions()
        if (name := distribution.metadata["Name"])
    }


def audit_versions(
    constraints: Mapping[str, str],
    installed: Mapping[str, str],
    *,
    allowed_unpinned: frozenset[str] = _ALLOWED_UNPINNED,
) -> list[str]:
    errors: list[str] = []
    normalized_constraints = {canonical_name(name): version for name, version in constraints.items()}
    for raw_name, installed_version in sorted(installed.items()):
        name = canonical_name(raw_name)
        if name in allowed_unpinned:
            continue
        expected = normalized_constraints.get(name)
        if expected is None:
            errors.append(f"{name}: installed {installed_version} but absent from constraints")
        elif installed_version != expected:
            errors.append(f"{name}: installed {installed_version}, expected {expected}")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--constraints",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "quality" / "constraints.txt",
    )
    args = parser.parse_args()

    check = subprocess.run(
        [sys.executable, "-m", "pip", "check"],
        check=False,
        capture_output=True,
        text=True,
    )
    if check.returncode:
        print(check.stdout or check.stderr, file=sys.stderr, end="")
        return 1

    try:
        constraints = parse_constraints(args.constraints)
    except (OSError, ValueError) as exc:
        print(f"runtime dependency verification failed: {exc}", file=sys.stderr)
        return 1

    installed = installed_versions()
    errors = audit_versions(constraints, installed)
    if errors:
        print("runtime dependency verification failed:", file=sys.stderr)
        for error in errors:
            print(f"- {error}", file=sys.stderr)
        return 1

    checked = sum(1 for name in installed if canonical_name(name) not in _ALLOWED_UNPINNED)
    print(f"runtime dependency contract ok: {checked} installed distributions match exact pins")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
