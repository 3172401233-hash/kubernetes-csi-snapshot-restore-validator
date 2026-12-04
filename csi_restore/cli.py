# -*- coding: utf-8 -*-
"""Command line entry point: ``python -m csi_restore``.

Examples
--------
``python -m csi_restore --demo incident-stale-link``
``python -m csi_restore examples/incident.json``
"""

from __future__ import annotations

import argparse
import sys
from typing import List, Optional

from .loader import load_input_file
from .reconciler import Reconciler
from .scenarios import SCENARIO_NAMES, build_scenario


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m csi_restore",
        description="Offline CSI snapshot-restore state machine and reconciler "
                    "(does not connect to Kubernetes).",
    )
    parser.add_argument(
        "input", nargs="?",
        help="path to a JSON RestoreInput fixture (omit when using --demo)",
    )
    parser.add_argument(
        "--demo", action="store_true",
        help="run a built-in scenario instead of reading a JSON file",
    )
    parser.add_argument(
        "--scenario", choices=list(SCENARIO_NAMES), default="incident-stale-link",
        help="built-in scenario name (default: incident-stale-link)",
    )
    parser.add_argument(
        "--output", "-o",
        help="write the JSON report to this file instead of stdout",
    )
    parser.add_argument(
        "--strict", action="store_true",
        help="exit with code 1 when the report is not fully healthy",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.demo:
        restore_input = build_scenario(args.scenario)
    elif args.input:
        restore_input = load_input_file(args.input)
    else:
        parser.error("provide an input JSON path or use --demo [--scenario NAME]")
        return 2

    report = Reconciler().reconcile(restore_input)
    payload = report.to_json()

    if args.output:
        with open(args.output, "w", encoding="utf-8") as handle:
            handle.write(payload)
        print("report written to %s (state=%s, findings=%d)"
              % (args.output, report.state, len(report.findings)))
    else:
        print(payload)

    if args.strict and not report.healthy:
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
