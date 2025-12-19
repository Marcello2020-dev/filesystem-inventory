#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

import argparse
import csv
import fnmatch
import mimetypes
import os
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple


@dataclass
class Node:
    id: int
    parent_id: int
    depth: int
    kind: str                 # file | dir | symlink | other
    name: str
    rel_path: str
    abs_path: str
    size_bytes: int           # for dirs: 0 here; folder aggregation is separate
    ext: str
    mime: str
    mtime_iso: str
    ctime_iso: str
    is_hidden: int            # 0/1
    error: str                # empty if ok


def iso_ts(ts: Optional[float]) -> str:
    if ts is None:
        return ""
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds")


def human_size(num: int) -> str:
    # binary units
    for unit in ["B", "KiB", "MiB", "GiB", "TiB", "PiB"]:
        if num < 1024 or unit == "PiB":
            return f"{num:.1f} {unit}" if unit != "B" else f"{num} {unit}"
        num /= 1024
    return f"{num:.1f} PiB"


def looks_like_package_dir(path: Path) -> bool:
    # macOS "packages" behave like folders but are usually treated as single items in Finder
    return path.is_dir() and path.suffix.lower() in {".app", ".pkg", ".bundle", ".framework"}


def should_exclude(rel_posix: str, patterns: List[str]) -> bool:
    # match both "node_modules/*" and "*/node_modules/*" styles via fnmatch
    for pat in patterns:
        if fnmatch.fnmatch(rel_posix, pat) or fnmatch.fnmatch("/" + rel_posix, pat) or fnmatch.fnmatch(rel_posix + "/", pat):
            return True
    return False


def redact_path(p: str, home: Path, do_redact: bool) -> str:
    if not do_redact:
        return p
    try:
        hp = str(home)
        return p.replace(hp, "~")
    except Exception:
        return p


def iter_fs(root: Path, follow_symlinks: bool, include_hidden: bool,
            exclude_patterns: List[str], redact_home: bool) -> Tuple[List[Node], Dict[str, Dict[str, int]]]:
    """
    Returns:
      - list of Nodes (files/dirs/symlinks)
      - folder_agg: map rel_folder -> {"files": int, "dirs": int, "bytes": int}
    """
    home = Path.home()
    nodes: List[Node] = []
    folder_agg: Dict[str, Dict[str, int]] = {}

    # Node ids
    next_id = 1

    # map abs_path -> node_id for parent resolution
    id_by_abs: Dict[str, int] = {}

    root = root.resolve()
    root_abs = str(root)

    # seed root node
    try:
        st = root.stat()
        root_node = Node(
            id=next_id, parent_id=0, depth=0,
            kind="dir",
            name=root.name if root.name else str(root),
            rel_path=".",
            abs_path=redact_path(root_abs, home, redact_home),
            size_bytes=0,
            ext=root.suffix.lower(),
            mime="inode/directory",
            mtime_iso=iso_ts(st.st_mtime),
            ctime_iso=iso_ts(st.st_ctime),
            is_hidden=1 if root.name.startswith(".") else 0,
            error=""
        )
    except Exception as e:
        root_node = Node(
            id=next_id, parent_id=0, depth=0,
            kind="dir",
            name=root.name if root.name else str(root),
            rel_path=".",
            abs_path=redact_path(root_abs, home, redact_home),
            size_bytes=0,
            ext=root.suffix.lower(),
            mime="inode/directory",
            mtime_iso="",
            ctime_iso="",
            is_hidden=1 if root.name.startswith(".") else 0,
            error=f"{type(e).__name__}: {e}"
        )
    nodes.append(root_node)
    id_by_abs[root_abs] = next_id
    next_id += 1
    folder_agg["."] = {"files": 0, "dirs": 0, "bytes": 0}

    # Walk
    for dirpath, dirnames, filenames in os.walk(root_abs, followlinks=follow_symlinks):
        dirpath_p = Path(dirpath)

        # compute rel path (posix-style for stable matching)
        rel_dir = "." if dirpath_p == root else str(dirpath_p.relative_to(root))
        rel_dir_posix = Path(rel_dir).as_posix()

        # Exclusion: if current folder excluded, skip entire subtree
        if rel_dir_posix != "." and should_exclude(rel_dir_posix + "/", exclude_patterns):
            dirnames[:] = []
            continue

        # Hidden folder handling: optionally prune hidden directories
        if not include_hidden:
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]

        # Parent id
        parent_abs = str(dirpath_p.resolve())
        parent_id = id_by_abs.get(parent_abs, 0)
        parent_depth = 0
        if parent_id != 0:
            # find parent depth quickly by lookup in nodes (small overhead acceptable)
            # alternatively store depth in a dict
            pass

        # ensure folder_agg exists for this folder
        folder_agg.setdefault(rel_dir_posix, {"files": 0, "dirs": 0, "bytes": 0})

        # register subdirectories as nodes (so they appear even if empty)
        # BUT: treat macOS package dirs as "file-like" by default (inventory sees them as dir nodes, but you can exclude them if desired)
        for d in list(dirnames):
            if not include_hidden and d.startswith("."):
                continue

            child = dirpath_p / d
            rel_child = "." if child == root else str(child.relative_to(root))
            rel_child_posix = Path(rel_child).as_posix()

            # Exclude
            if should_exclude(rel_child_posix + "/", exclude_patterns):
                # prune subtree
                if d in dirnames:
                    dirnames.remove(d)
                continue

            # hidden
            if not include_hidden and child.name.startswith("."):
                if d in dirnames:
                    dirnames.remove(d)
                continue

            abs_child = str(child.resolve())
            try:
                st = child.stat() if follow_symlinks else child.lstat()
                kind = "dir"
                mime = "inode/directory"
                err = ""
                mtime = iso_ts(st.st_mtime)
                ctime = iso_ts(st.st_ctime)
            except Exception as e:
                kind = "dir"
                mime = "inode/directory"
                err = f"{type(e).__name__}: {e}"
                mtime = ""
                ctime = ""

            node = Node(
                id=next_id,
                parent_id=parent_id,
                depth=rel_child_posix.count("/"),
                kind=kind,
                name=child.name,
                rel_path=rel_child_posix,
                abs_path=redact_path(abs_child, home, redact_home),
                size_bytes=0,
                ext=child.suffix.lower(),
                mime=mime,
                mtime_iso=mtime,
                ctime_iso=ctime,
                is_hidden=1 if child.name.startswith(".") else 0,
                error=err
            )
            nodes.append(node)
            id_by_abs[abs_child] = next_id
            next_id += 1

            folder_agg[rel_dir_posix]["dirs"] += 1

        # files
        for f in filenames:
            if not include_hidden and f.startswith("."):
                continue

            fp = dirpath_p / f
            rel_fp = "." if fp == root else str(fp.relative_to(root))
            rel_fp_posix = Path(rel_fp).as_posix()

            if should_exclude(rel_fp_posix, exclude_patterns):
                continue

            abs_fp = str(fp.resolve())
            ext = fp.suffix.lower()

            try:
                st = fp.stat() if follow_symlinks else fp.lstat()
                size = int(st.st_size)
                mtime = iso_ts(st.st_mtime)
                ctime = iso_ts(st.st_ctime)

                if fp.is_symlink():
                    kind = "symlink"
                elif fp.is_file():
                    kind = "file"
                elif fp.is_dir():
                    kind = "dir"
                else:
                    kind = "other"

                mime, _enc = mimetypes.guess_type(fp.name)
                mime = mime or ("inode/symlink" if kind == "symlink" else "application/octet-stream")
                err = ""
            except Exception as e:
                size = 0
                mtime = ""
                ctime = ""
                kind = "file"
                mime = "application/octet-stream"
                err = f"{type(e).__name__}: {e}"

            node = Node(
                id=next_id,
                parent_id=parent_id,
                depth=rel_fp_posix.count("/"),
                kind=kind,
                name=fp.name,
                rel_path=rel_fp_posix,
                abs_path=redact_path(abs_fp, home, redact_home),
                size_bytes=size,
                ext=ext,
                mime=mime,
                mtime_iso=mtime,
                ctime_iso=ctime,
                is_hidden=1 if fp.name.startswith(".") else 0,
                error=err
            )
            nodes.append(node)
            next_id += 1

            folder_agg[rel_dir_posix]["files"] += 1
            folder_agg[rel_dir_posix]["bytes"] += size

    return nodes, folder_agg


def write_items_csv(nodes: List[Node], out_path: Path) -> None:
    fields = [
        "id", "parent_id", "depth", "kind", "name",
        "rel_path", "abs_path",
        "size_bytes", "ext", "mime",
        "mtime_utc", "ctime_utc",
        "is_hidden", "error"
    ]
    with out_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for n in nodes:
            w.writerow({
                "id": n.id,
                "parent_id": n.parent_id,
                "depth": n.depth,
                "kind": n.kind,
                "name": n.name,
                "rel_path": n.rel_path,
                "abs_path": n.abs_path,
                "size_bytes": n.size_bytes,
                "ext": n.ext,
                "mime": n.mime,
                "mtime_utc": n.mtime_iso,
                "ctime_utc": n.ctime_iso,
                "is_hidden": n.is_hidden,
                "error": n.error
            })


def write_folders_csv(folder_agg: Dict[str, Dict[str, int]], out_path: Path) -> None:
    fields = ["rel_folder", "files", "dirs", "bytes"]
    with out_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for rel_folder, d in sorted(folder_agg.items(), key=lambda kv: kv[0]):
            w.writerow({
                "rel_folder": rel_folder,
                "files": d.get("files", 0),
                "dirs": d.get("dirs", 0),
                "bytes": d.get("bytes", 0)
            })


def build_report(nodes: List[Node], folder_agg: Dict[str, Dict[str, int]], top_n: int) -> str:
    # Largest files
    files = [n for n in nodes if n.kind == "file" and n.size_bytes > 0 and not n.error]
    files_sorted = sorted(files, key=lambda n: n.size_bytes, reverse=True)[:top_n]

    # Largest folders (by aggregated bytes)
    folders_sorted = sorted(folder_agg.items(), key=lambda kv: kv[1].get("bytes", 0), reverse=True)[:top_n]

    # By extension / mime
    by_ext: Dict[str, Dict[str, int]] = {}
    for n in files:
        k = n.ext or "(no_ext)"
        by_ext.setdefault(k, {"count": 0, "bytes": 0})
        by_ext[k]["count"] += 1
        by_ext[k]["bytes"] += n.size_bytes
    top_ext = sorted(by_ext.items(), key=lambda kv: kv[1]["bytes"], reverse=True)[:top_n]

    lines: List[str] = []
    lines.append("# Dateisystem-Inventar – Report\n")
    lines.append(f"Erfasst: {datetime.now(timezone.utc).isoformat(timespec='seconds')} (UTC)\n")

    lines.append("## Größte Dateien\n")
    if not files_sorted:
        lines.append("- (keine Dateien oder keine Größen ermittelbar)\n")
    else:
        for n in files_sorted:
            lines.append(f"- {human_size(n.size_bytes)}  `{n.rel_path}`  ({n.mime})")
        lines.append("")

    lines.append("## Größte Ordner nach Summe Dateigrößen\n")
    if not folders_sorted:
        lines.append("- (keine Ordnerdaten)\n")
    else:
        for rel_folder, d in folders_sorted:
            lines.append(f"- {human_size(d.get('bytes', 0))}  `{rel_folder}`  (files={d.get('files', 0)}, dirs={d.get('dirs', 0)})")
        lines.append("")

    lines.append("## Dateitypen nach Gesamtgröße (Extension)\n")
    if not top_ext:
        lines.append("- (keine Dateitypen)\n")
    else:
        for ext, d in top_ext:
            lines.append(f"- {human_size(d['bytes'])}  {ext}  (count={d['count']})")
        lines.append("")

    lines.append("## Hinweise für Aufräum-Kandidaten (nur als Heuristik)\n")
    lines.append("- Große, wiederherstellbare Artefakte: `node_modules/`, `dist/`, `build/`, `target/`, `__pycache__/` (oft regenerierbar).")
    lines.append("- Temporär-/Cache-Bereiche: z. B. Browser-Caches, App-Caches (nur löschen, wenn du weißt, was es ist).")
    lines.append("- Duplikatverdacht: sehr große Dateien gleichen Namens in mehreren Ordnern – prüfe mit Hashing, bevor du löschst.")
    lines.append("")

    return "\n".join(lines)


def main() -> int:
    p = argparse.ArgumentParser(
        description="Rekursiver Dateisystem-Inventory-Scanner (CSV + Markdown Report)."
    )
    p.add_argument("root", help="Wurzelordner, der gescannt werden soll (z. B. ~/Documents/Projekt)")
    p.add_argument("--out", default="./inventory_out", help="Ausgabeordner für Reports (Default: ./inventory_out)")
    p.add_argument("--follow-symlinks", action="store_true", help="Symlinks beim Walk folgen (Default: nein)")
    p.add_argument("--include-hidden", action="store_true", help="Hidden Files/Dirs (.) einschließen (Default: nein)")
    p.add_argument("--exclude", action="append", default=[], help="Exclude-Pattern (fnmatch), mehrfach möglich")
    p.add_argument("--redact-home", action="store_true", help="Home-Pfad in Ausgaben als ~ maskieren")
    p.add_argument("--top", type=int, default=50, help="Top-N Einträge im Report (Default: 50)")
    args = p.parse_args()

    root = Path(os.path.expanduser(args.root)).resolve()
    out_dir = Path(os.path.expanduser(args.out)).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    # Sinnvolle Default-Excludes (konservativ)
    exclude_patterns = list(args.exclude)
    # Beispiele: exclude_patterns += ["**/.git/**", "**/node_modules/**"]
    # (Ich setze es NICHT hart, weil du ggf. genau diese Ordner analysieren willst.)

    nodes, folder_agg = iter_fs(
        root=root,
        follow_symlinks=args.follow_symlinks,
        include_hidden=args.include_hidden,
        exclude_patterns=exclude_patterns,
        redact_home=args.redact_home
    )

    items_csv = out_dir / "items.csv"
    folders_csv = out_dir / "folders.csv"
    report_md = out_dir / "report.md"

    write_items_csv(nodes, items_csv)
    write_folders_csv(folder_agg, folders_csv)

    report = build_report(nodes, folder_agg, top_n=args.top)
    report_md.write_text(report, encoding="utf-8")

    print("OK.")
    print(f"- Items:   {items_csv}")
    print(f"- Folders: {folders_csv}")
    print(f"- Report:  {report_md}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())