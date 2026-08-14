from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Sequence

from odessus.microvm import FirecrackerConfig, doctor


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="odessus")
    commands = parser.add_subparsers(dest="command", required=True)

    microvm = commands.add_parser("microvm")
    microvm_commands = microvm.add_subparsers(
        dest="microvm_command",
        required=True,
    )

    doctor_parser = microvm_commands.add_parser("doctor")
    doctor_parser.add_argument("--binary", type=Path, required=True)
    doctor_parser.add_argument("--kernel", type=Path, required=True)
    doctor_parser.add_argument("--rootfs", type=Path, required=True)
    doctor_parser.add_argument(
        "--kvm-path",
        type=Path,
        default=Path("/dev/kvm"),
    )
    doctor_parser.add_argument("--json", action="store_true")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.command == "microvm" and args.microvm_command == "doctor":
        report = doctor(
            FirecrackerConfig(
                binary=args.binary,
                kernel=args.kernel,
                rootfs=args.rootfs,
            ),
            kvm_path=args.kvm_path,
        )

        if args.json:
            print(
                json.dumps(
                    {
                        "available": report.available,
                        "issues": report.issues,
                    },
                )
            )
        elif report.available:
            print("microVM host is ready")
        else:
            print("microVM host is unavailable")
            for issue in report.issues:
                print(f"- {issue}")

        return 0 if report.available else 2

    raise AssertionError("unreachable command state")
