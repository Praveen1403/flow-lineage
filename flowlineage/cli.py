import argparse
import io
import os
import sys

from openlineage.client.serde import Serde

from flowlineage.impact import ImpactError, impact
from flowlineage.linker import find_links
from flowlineage.openlineage import build_events
from flowlineage.reader import ReaderError, read_solution


def _safe(text: str) -> str:
    """Names come from an untrusted file, so keep them from driving the terminal."""
    return "".join(c if c.isprintable() else "?" for c in text)


def inventory(solution: dict) -> None:
    print(f"Solution: {_safe(solution['name'])}")
    for kind in ("apps", "flows", "scripts", "tables"):
        print(f"\n{kind.title()}: {len(solution[kind])}")
        for item in solution[kind]:
            label = item.get("display_name", item["name"])
            extra = f" ({item['name']})" if label != item["name"] else ""
            print(f"  {_safe(label + extra)}")


def links(solution: dict) -> list[str]:
    """Print every link and return the linker's warnings."""
    found = find_links(solution)
    for link in found["links"]:
        target = link["target"] + (f" . {link['column']}" if link["column"] else "")
        print(_safe(f"{link['confidence']:<8} {link['kind']:<15} {link['source']} -> {target}"))
        print(_safe(f"{'':<25}in {link['file']}: {link['where']}"))
    certain = sum(link["confidence"] == "certain" for link in found["links"])
    print(f"\n{len(found['links'])} links: {certain} certain, {len(found['links']) - certain} possible")
    return found["warnings"]


def export(solution: dict, path: str, output: str) -> list[str]:
    """Write one event per line and return the warnings."""
    events, warnings = build_events(solution)
    if os.path.exists(output) and os.path.samefile(path, output):
        raise OSError("the output file is the solution file")
    with open(output, "w", encoding="utf-8") as file:
        file.writelines(Serde.to_json(event) + "\n" for event in events)
    print(f"{len(events)} OpenLineage events written to {_safe(output)}")
    return warnings


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):  # Windows saves output as cp1252, which cannot hold every name
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = argparse.ArgumentParser(prog="flowlineage")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("inventory", help="list apps, flows, scripts and tables").add_argument("solution")
    commands.add_parser("links", help="list what each app, flow and script uses").add_argument("solution")
    command = commands.add_parser("impact", help="show what a table or column change would break")
    command.add_argument("solution")
    command.add_argument("target", help="<table>[.<column>], logical or display names")
    command.add_argument("--logical", action="store_true", help="match logical names only, if a name is ambiguous")
    command = commands.add_parser("export", help="write OpenLineage events")
    command.add_argument("solution")
    command.add_argument("-o", "--output", default="openlineage.jsonl", help="default: %(default)s")
    args = parser.parse_args(argv)
    try:
        solution = read_solution(args.solution)
    except (ReaderError, OSError) as error:
        print(f"error: {_safe(str(error))}", file=sys.stderr)
        return 1
    warnings = solution["warnings"]
    if args.command == "impact":
        try:
            lines, found = impact(solution, args.target, args.logical)
        except ImpactError as error:
            for line in str(error).split("\n"):
                print(f"error: {_safe(line)}" if not line.startswith(" ") else _safe(line), file=sys.stderr)
            for warning in warnings + find_links(solution)["warnings"]:  # the name may be in a part not read
                print(f"warning: {_safe(warning)}", file=sys.stderr)
            return 1
        for line in lines:
            print(_safe(line))
        warnings = warnings + found
    elif args.command == "links":
        warnings = warnings + links(solution)
    elif args.command == "export":
        try:
            warnings = warnings + export(solution, args.solution, args.output)
        except OSError as error:
            print(f"error: {_safe(str(error))}", file=sys.stderr)
            return 1
    else:
        inventory(solution)
    for warning in warnings:
        print(f"warning: {_safe(warning)}", file=sys.stderr)
    return 0
