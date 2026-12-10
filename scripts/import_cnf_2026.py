#!/usr/bin/env python3
"""No-network CLI for the CNF 2026 additive reference importer (issue #22).

Usage:
    python -m scripts.import_cnf_2026 --archive PATH --database PATH

Deliberately minimal: there is no URL, checksum-override, force, or
credential option. The archive is validated and imported entirely offline;
see app/cnf_reference_import.py for the full contract.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from app.cnf_reference_import import import_archive


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Offline importer for the CNF 2026 additive reference dataset."
    )
    parser.add_argument("--archive", required=True, type=Path, help="Path to the official CNF 2026 ZIP archive")
    parser.add_argument("--database", required=True, type=Path, help="Path to the target SQLite database")
    args = parser.parse_args(argv)

    report = import_archive(args.archive, args.database)
    print(
        "cnf-import: "
        f"changed={report.changed} "
        f"source_version={report.source_version} "
        f"archive_sha256={report.archive_sha256} "
        f"foods={report.food_count} "
        f"aliases={report.alias_count} "
        f"portions={report.portion_count} "
        f"excluded_known_orphans={report.excluded_orphan_portion_count}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
