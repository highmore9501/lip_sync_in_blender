#!/usr/bin/env python3
from __future__ import annotations

import argparse
from pathlib import Path


def transform_lines(lines: list[str], viseme_col: int, start_with: str) -> list[str]:
    if start_with not in {"H", "C"}:
        raise ValueError("start_with must be 'H' or 'C'")

    next_viseme = start_with
    out: list[str] = []

    for raw in lines:
        line = raw.rstrip("\r\n")

        if not line.strip():
            out.append(line)
            continue

        parts = line.split("\t")
        if viseme_col >= len(parts):
            out.append(line)
            continue

        current = parts[viseme_col].strip()
        if current != "X":
            parts[viseme_col] = next_viseme
            next_viseme = "C" if next_viseme == "H" else "H"

        out.append("\t".join(parts))

    return out


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Replace visemes in a TSV file: keep X unchanged, "
            "replace all other visemes with alternating H/C."
        )
    )
    parser.add_argument("input", type=Path, help="Input TSV file path")
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        help="Output TSV file path (default: <input_stem>_HC.tsv)",
    )
    parser.add_argument(
        "--in-place",
        action="store_true",
        help="Overwrite the input file directly",
    )
    parser.add_argument(
        "--viseme-col",
        type=int,
        default=1,
        help="0-based viseme column index, default is 1",
    )
    parser.add_argument(
        "--start-with",
        choices=["H", "C"],
        default="H",
        help="First replacement viseme for the first non-X entry",
    )

    args = parser.parse_args()

    if args.viseme_col < 0:
        raise SystemExit("--viseme-col must be >= 0")

    input_path: Path = args.input
    if not input_path.exists():
        raise SystemExit(f"Input file not found: {input_path}")

    if args.in_place and args.output is not None:
        raise SystemExit("Use either --in-place or --output, not both")

    if args.in_place:
        output_path = input_path
    elif args.output is not None:
        output_path = args.output
    else:
        output_path = input_path.with_name(
            f"{input_path.stem}_HC{input_path.suffix}")

    lines = input_path.read_text(encoding="utf-8-sig").splitlines()
    out_lines = transform_lines(lines, args.viseme_col, args.start_with)

    output_path.write_text("\n".join(out_lines) + "\n", encoding="utf-8")

    print(f"Done: {output_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
