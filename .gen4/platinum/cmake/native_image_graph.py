#!/usr/bin/env -S uv run --managed-python --script
"""Inventory Platinum's pinned link inputs and unresolved naming patterns."""

import argparse
import configparser
import json
from pathlib import Path
import re
import subprocess


IMAGE = re.compile(r"^(Static|Autoload|Overlay)\s+(\w+)$")
MEMBER = re.compile(r"^\s+(Object|Library)\s+(\S+)(.*)$")
PLACEHOLDERS = {
    "address_style_symbols": re.compile(r"\b(?:sub_|ov\d{1,3}_)[0-9A-Fa-f]{8}\b"),
    "unknown_type_names": re.compile(r"\bUnk(?:Struct|Union|Enum)_[A-Za-z0-9_]+\b"),
    "unknown_data_names": re.compile(r"\bUnk_[A-Za-z0-9_]+\b"),
    "unknown_member_spellings": re.compile(r"\bunk_[0-9A-Fa-f]{2,}\b"),
}
CODE_SUFFIXES = {".c", ".cpp", ".h", ".hpp"}
ASSEMBLY_SUFFIXES = {".s", ".asm"}


def read_images(path, tracked):
    images = []
    for line in path.read_text().splitlines():
        declaration = IMAGE.fullmatch(line.rstrip())
        if declaration:
            kind, name = declaration.groups()
            images.append({"kind": kind, "name": name, "objects": [], "libraries": []})
            continue
        member = MEMBER.fullmatch(line)
        if member:
            kind, name, attributes = member.groups()
            if kind == "Object":
                if Path(name).suffix != ".o" and name not in tracked:
                    raise ValueError(f"Untracked source input in {path.name}: {name}")
                images[-1]["objects"].append(name)
            else:
                images[-1]["libraries"].append(name + attributes.rstrip())
    if not images or images[0]["kind"] != "Static":
        raise ValueError(f"Missing static image in {path}")
    return images


def census(root):
    def git(*args):
        return subprocess.check_output(["git", "--no-optional-locks", "-C", str(root), *args], text=True)

    if git("status", "--porcelain", "--untracked-files=all"):
        raise ValueError(f"Use a clean source checkout for the baseline: {root}")
    tracked = set(git("ls-tree", "-r", "-z", "--name-only", "HEAD").rstrip("\0").split("\0"))
    images = read_images(root / "platinum.us/main.lsf.in", tracked)
    tokens = {name: set() for name in PLACEHOLDERS}
    occurrences = dict.fromkeys(PLACEHOLDERS, 0)
    assembly = []
    resource_assembly_count = 0
    for name in sorted(tracked):
        path = Path(name)
        suffix = path.suffix.lower()
        if suffix in ASSEMBLY_SUFFIXES:
            if path.parts[0] == "res":
                resource_assembly_count += 1
            else:
                assembly.append(name)
        if suffix in CODE_SUFFIXES and path.parts[0] in {"src", "include", "lib"}:
            source = (root / name).read_text(encoding="utf-8", errors="replace")
            for category, pattern in PLACEHOLDERS.items():
                found = pattern.findall(source)
                tokens[category].update(found)
                occurrences[category] += len(found)

    wraps = {}
    for name in sorted(tracked):
        if not (name.startswith("subprojects/") and name.endswith(".wrap")):
            continue
        wrap = configparser.ConfigParser(interpolation=None)
        wrap.read(root / name)
        for kind in ("wrap-git", "wrap-file"):
            if kind in wrap:
                wraps[Path(name).stem] = {"kind": kind, **dict(wrap[kind])}
                break

    return {
        "revision": git("rev-parse", "HEAD").strip(),
        "images": images,
        "library_names": sorted({item.split()[0] for image in images for item in image["libraries"]}),
        "source_inventory": {
            "c_members_in_link_spec": sum(
                Path(name).suffix == ".c" for image in images for name in image["objects"]
            ),
            "assembly_outside_res": assembly,
            "assembly_under_res": resource_assembly_count,
            "generated_object_members": [
                name for image in images for name in image["objects"] if Path(name).suffix == ".o"
            ],
        },
        "placeholder_spellings": {
            category: {"unique_spellings": len(spellings), "text_occurrences": occurrences[category]}
            for category, spellings in tokens.items()
        },
        "wraps": wraps,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = census(args.source)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
