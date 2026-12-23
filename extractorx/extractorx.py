#!/usr/bin/env python3
"""ExtractorX — pull TrackSense section cue points out of djay Pro 6.

Read-only. Reads djay Pro 6's local library database (MediaLibrary.db),
decodes the undocumented binary blobs, and exports every track's
section cue points (Intro / Verse / Chorus / Bridge / Outro / ...) to
JSON or CSV.

Tested on:
  - macOS 15 (Apple Silicon), djay Pro 6.0.x

Windows (Microsoft Store) path is supported but currently untested.

Requires: Python 3.9+ (stdlib only).
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import platform
import re
import sqlite3
import sys
import urllib.parse
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

# Vendored MIT-licensed TSAF parser (see vendor/ and NOTICE).
_VENDOR = Path(__file__).resolve().parent.parent / "vendor"
if str(_VENDOR) not in sys.path:
    sys.path.insert(0, str(_VENDOR))
import tsaf  # noqa: E402  (vendor/tsaf.py, MIT, (c) 2026 payne0420)


# ---------------------------------------------------------------- paths

def default_db_path() -> Path | None:
    """Best-guess location of djay Pro 6's MediaLibrary.db."""
    home = Path.home()
    if platform.system() == "Darwin":
        p = home / "Music/djay/djay Media Library.djayMediaLibrary/MediaLibrary.db"
        return p if p.exists() else None
    if platform.system() == "Windows":
        p = home / "Music/djay/djay Media Library/MediaLibrary.db"
        if p.exists():
            return p
        # non-store/unusual layouts may differ; let the user pass --db
        return None
    # Linux: no known install; user must pass --db
    return None


# ------------------------------------------------------- TSAF decoding

class Arr:
    """Wrapper so callers can distinguish arrays from dicts."""

    def __init__(self, items):
        self.items = items

    def __repr__(self):
        return f"Arr({self.items!r})"


def _unwrap(v):
    """Flatten tsaf wrapper objects into plain python values."""
    if isinstance(v, (int, float, str, bytes, bool)) or v is None:
        return v
    if isinstance(v, tsaf.Arr):
        return [_unwrap(x) for x in v.items]
    if isinstance(v, (list, tuple)):
        return [_unwrap(x) for x in v]
    if isinstance(v, dict):
        return {k: _unwrap(x) for k, x in v.items()}
    if hasattr(v, "items") and not isinstance(v, dict):
        return [_unwrap(x) for x in v.items]
    if hasattr(v, "value"):
        return _unwrap(v.value)
    raw = getattr(v, "raw", None)
    if isinstance(raw, bytes):
        import struct
        if len(raw) == 4:
            return round(struct.unpack("<f", raw)[0], 5)
        if len(raw) == 8:
            return round(struct.unpack("<d", raw)[0], 5)
        return raw.hex()
    return str(v)


def walk_objects(obj):
    """Yield every tsaf.Obj in the parsed tree, recursing through arrays."""
    stack = [obj]
    while stack:
        o = stack.pop()
        if isinstance(o, tsaf.Obj):
            yield o
            for _, v in o.fields:
                stack.append(v)
        elif isinstance(o, Arr):
            stack.extend(o.items)
        elif isinstance(o, dict):
            stack.extend(o.values())
        elif isinstance(o, (list, tuple)):
            stack.extend(o)
        elif hasattr(o, "items") and not isinstance(o, (str, bytes, dict)):
            stack.extend(o.items)
        else:
            inner = getattr(o, "value", None)
            if inner is not None and inner is not o:
                stack.append(inner)


def parse_blob(blob: bytes):
    return tsaf.parse(blob).root


# ------------------------------------------------------------- extraction

def open_db_readonly(db_path: Path) -> sqlite3.Connection:
    """Open djay's database strictly read-only (WAL-safe while djay runs)."""
    return sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)


def _norm_key(u: str) -> str:
    """Normalize any uuid casing/format to the 32-hex key form used by
    collection keys (compare normalized on BOTH sides)."""
    return re.sub(r"[^0-9a-fA-F]", "", u).lower() if u else ""


def extract(db_path: Path, playlist: str | None = None) -> dict:
    con = open_db_readonly(db_path)

    tracks: dict[str, dict] = {}

    # ---- playlist membership filter -------------------------------------
    # djay's database accumulates leftover entries (streamed/cloud items,
    # prior-import residue) that are NOT in the user's visible library.
    # The authoritative membership list lives in mediaItemPlaylists as
    # ADCMediaItemPlaylist objects with an itemUUIDs list. Restricting to a
    # playlist's membership keeps the extraction honest.
    member_uuids: set[str] | None = None
    playlist_seen: list[tuple[str, int]] = []
    media_item_keys: set[str] = set()  # mediaItemUUIDs from playlist-item rows
    discovery_failed: str | None = None

    try:
        # Resolve playlist membership: mediaItemPlaylists holds named playlists whose
        # itemUUIDs reference ADCMediaItemPlaylistItem rows; each item row maps to a
        # mediaItemUUID — the 32-hex key used across all track collections.
        pl_item_maps: dict[str, set[str]] = {}  # playlistUUID -> mediaItemUUIDs
        for key, blob in con.execute(
                "SELECT key, data FROM database2 WHERE collection='mediaItemPlaylistItems'"):
            try:
                root = parse_blob(blob)
            except Exception:
                continue
            for o in walk_objects(root):
                if isinstance(o, tsaf.Obj) and o.classname == "ADCMediaItemPlaylistItem":
                    d = {k: _unwrap(v) for k, v in o.fields}
                    pu, mi = d.get("playlistUUID"), d.get("mediaItemUUID")
                    if isinstance(pu, str) and isinstance(mi, str):
                        pl_item_maps.setdefault(pu, set()).add(_norm_key(mi))

        for (blob,) in con.execute(
                "SELECT data FROM database2 WHERE collection='mediaItemPlaylists'"):
            try:
                root = parse_blob(blob)
            except Exception:
                continue
            for o in walk_objects(root):
                if isinstance(o, tsaf.Obj) and o.classname == "ADCMediaItemPlaylist":
                    d = {k: _unwrap(v) for k, v in o.fields}
                    name = d.get("name")
                    puuid = d.get("uuid")
                    item_uuids = d.get("itemUUIDs")
                    if not isinstance(item_uuids, list):
                        continue  # container/root node
                    members = pl_item_maps.get(puuid, set())
                    playlist_seen.append((str(name), len(members)))
                    if playlist and name == playlist:
                        media_item_keys = set(members)
        if playlist and not media_item_keys:
            # fallback: playlist rows store itemUUIDs directly as media keys on
            # some versions — normalize them the same way
            for (blob,) in con.execute(
                    "SELECT data FROM database2 WHERE collection='mediaItemPlaylists'"):
                try:
                    root = parse_blob(blob)
                except Exception:
                    continue
                for o in walk_objects(root):
                    if isinstance(o, tsaf.Obj) and o.classname == "ADCMediaItemPlaylist":
                        d = {k: _unwrap(v) for k, v in o.fields}
                        if d.get("name") != playlist:
                            continue
                        for u in d.get("itemUUIDs") or []:
                            if isinstance(u, str):
                                media_item_keys.add(_norm_key(u))
    except Exception as exc:
        # Fail CLOSED (Demerzel finding 2): a broken membership lookup must not
        # silently degrade to unfiltered extraction. Named playlists hard-fail;
        # auto mode surfaces the failure to the caller (handled in main()).
        discovery_failed = str(exc)[:200]

    if playlist and playlist != "!" and not media_item_keys and discovery_failed is None:
        avail = ", ".join(f"{n} ({m})" for n, m in playlist_seen) or "(none found)"
        raise SystemExit(f"playlist {playlist!r} not found in this database. "
                         f"Playlists present: {avail}")
    if playlist and playlist != "!" and discovery_failed is not None:
        raise SystemExit(
            f"ERROR: playlist discovery failed ({discovery_failed}). "
            "Refusing to extract unfiltered — use --no-dj-playlist to override.")

    member_uuids = media_item_keys or None

    def keep(key: str) -> bool:
        # collection keys are already 32-hex lowercase; normalize defensively
        # so membership comparison is format-proof (Demerzel finding 3)
        return member_uuids is None or _norm_key(key) in member_uuids

    # titles / artists / duration / isrc
    for key, blob in con.execute(
            "SELECT key, data FROM database2 WHERE collection='mediaItemTitleIDs'"):
        if not keep(key):
            continue
        try:
            d = {k: _unwrap(v) for k, v in parse_blob(blob).fields}
        except Exception:
            continue
        t = tracks.setdefault(key, {"uuid": key})
        t["title"] = d.get("title")
        t["artist"] = d.get("artist")
        dur = d.get("duration")
        t["duration_s"] = round(dur, 3) if isinstance(dur, (int, float)) else None
        t["isrc"] = d.get("isrc")

    # BPM + key
    for key, blob in con.execute(
            "SELECT key, data FROM database2 WHERE collection='mediaItemAnalyzedData'"):
        if not keep(key):
            continue
        try:
            d = {k: _unwrap(v) for k, v in parse_blob(blob).fields}
        except Exception:
            continue
        t = tracks.setdefault(key, {"uuid": key})
        bpm = d.get("bpm")
        t["bpm"] = round(bpm, 2) if isinstance(bpm, (int, float)) else None
        t["key_index"] = d.get("keySignatureIndex")

    # genres
    genres = {}
    for key, blob in con.execute(
            "SELECT key, data FROM database2 WHERE collection='mediaGenres'"):
        try:
            d = {k: _unwrap(v) for k, v in parse_blob(blob).fields}
            if d.get("name"):
                genres[key] = d["name"]
        except Exception:
            continue

    # items: year + genre uuids
    for key, blob in con.execute(
            "SELECT key, data FROM database2 WHERE collection='mediaItems'"):
        if not keep(key):
            continue
        try:
            d = {k: _unwrap(v) for k, v in parse_blob(blob).fields}
        except Exception:
            continue
        t = tracks.setdefault(key, {"uuid": key})
        t["year"] = d.get("year")
        g = d.get("genreUUIDs")
        if isinstance(g, list) and g:
            names = [genres[x] for x in g if x in genres]
            if names:
                t["genre"] = names[0]

    # local file locations (for rekordbox Location URLs)
    for key, blob in con.execute(
            "SELECT key, data FROM database2 WHERE collection='localMediaItemLocations'"):
        if not keep(key):
            continue
        try:
            root = parse_blob(blob)
        except Exception:
            continue
        for o in walk_objects(root):
            if isinstance(o, tsaf.Obj):
                d = {k: _unwrap(v) for k, v in o.fields}
                uris = d.get("sourceURIs")
                if isinstance(uris, list) and uris:
                    u = uris[0]
                    if isinstance(u, str) and u.startswith("file://"):
                        t = tracks.setdefault(key, {"uuid": key})
                        t["file_path"] = urllib.parse.unquote(u[len("file://"):])
                        break

    # section cue points (the TrackSense / Magic Cue payload)
    cue_tracks = 0
    cue_total = 0
    for key, blob in con.execute(
            "SELECT key, data FROM database2 WHERE collection='mediaItemUserData'"):
        if not keep(key):
            continue
        if b"ADCCuePoint" not in blob:
            continue
        try:
            root = parse_blob(blob)
        except Exception:
            continue
        cues = []
        for o in walk_objects(root):
            if isinstance(o, tsaf.Obj) and o.classname == "ADCCuePoint":
                d = {k: _unwrap(v) for k, v in o.fields}
                t = d.get("time")
                c = d.get("comment")
                if isinstance(t, (int, float)):
                    cues.append({
                        "time_s": round(t, 3),
                        "section": c if isinstance(c, str) and c else None,
                        "end_s": d.get("endTime") if isinstance(d.get("endTime"), (int, float)) else None,
                    })
        if cues:
            cues.sort(key=lambda c: c["time_s"])
            tracks.setdefault(key, {"uuid": key})["section_cues"] = cues
            cue_tracks += 1
            cue_total += len(cues)

    con.close()

    # drop tracks with no useful identity at all
    result = [t for t in tracks.values() if t.get("title") or t.get("section_cues")]
    result.sort(key=lambda t: ((t.get("artist") or "").lower(), (t.get("title") or "").lower()))

    sections = Counter()
    for t in result:
        for c in t.get("section_cues", []):
            sections[c["section"] or "(unnamed)"] += 1

    return {
        "extracted_at": datetime.now(timezone.utc).isoformat(),
        "source_db": str(db_path),
        "tool": "ExtractorX",
        "djay_tracks": len(result),
        "tracks_with_section_cues": cue_tracks,
        "section_cue_total": cue_total,
        "section_distribution": dict(sections.most_common()),
        "tracks": result,
    }


# ------------------------------------------------------------------ CLI

def main() -> int:
    ap = argparse.ArgumentParser(
        prog="extractorx",
        description="Extract TrackSense section cue points from djay Pro 6 (read-only).")
    ap.add_argument("--db", type=Path, default=None,
                    help="path to MediaLibrary.db (default: auto-locate)")
    ap.add_argument("--out", type=Path, default=Path("extractorx-out"),
                    help="output directory (default: ./extractorx-out)")
    ap.add_argument("--format", choices=["json", "csv", "rekordbox", "all"],
                    default="json",
                    help="output format(s): json, csv, rekordbox XML, or all")
    ap.add_argument("--media-root", type=str, default=None,
                    help="[rekordbox] rewrite cue file paths to this root, so "
                         "rekordbox finds the audio where IT lives (e.g. where "
                         "your rekordbox library points)")
    ap.add_argument("--playlist", type=str, default="ExtractorX Section Cues",
                    help="[rekordbox] playlist name to file the tracks under")
    ap.add_argument("--min-cues", type=int, default=1,
                    help="only include tracks with at least N section cues in cues.json")
    ap.add_argument("--dj-playlist", type=str, default=None,
                    help="[enumeration] restrict extraction to the members of this djay "
                         "playlist (e.g. \"All\"). Recommended: djay's database keeps "
                         "leftover streamed/cloud entries not in your library; without "
                         "a filter they appear as phantom/duplicate tracks. If omitted, "
                         "the largest playlist is chosen automatically. Use "
                         "--no-dj-playlist to extract every database row (raw mode).")
    ap.add_argument("--no-dj-playlist", action="store_true",
                    help="[enumeration] disable the playlist filter and enumerate all "
                         "database rows, including leftover/streamed entries")
    args = ap.parse_args()
    if args.no_dj_playlist and args.dj_playlist:
        ap.error("--dj-playlist and --no-dj-playlist are mutually exclusive")
    if args.dj_playlist is not None and not args.dj_playlist.strip():
        ap.error("--dj-playlist requires a non-empty playlist name "
                 "(an empty name would silently disable the filter)")

    db = args.db or default_db_path()
    if not db or not db.exists():
        ap.error("MediaLibrary.db not found. Pass --db /path/to/MediaLibrary.db "
                 "(macOS: ~/Music/djay/djay Media Library.djayMediaLibrary/MediaLibrary.db; "
                 "Windows (Store): C:\\Users\\<you>\\Music\\djay\\djay Media Library\\MediaLibrary.db)")
    print(f"reading {db} (read-only) ...")
    playlist = "!" if args.no_dj_playlist else args.dj_playlist
    if playlist is None:
        # auto-pick: largest playlist (djay's user library, typically "All").
        # djay's root playlist container has no itemUUIDs list, so it never
        # competes here. This is the LARGEST playlist, not "non-root".
        best, best_n = None, -1
        discovery_failed = None
        try:
            con_ro = open_db_readonly(db)
            for (blob,) in con_ro.execute(
                    "SELECT data FROM database2 WHERE collection='mediaItemPlaylists'"):
                try:
                    root = parse_blob(blob)
                except Exception:
                    continue
                for o in walk_objects(root):
                    if isinstance(o, tsaf.Obj) and o.classname == "ADCMediaItemPlaylist":
                        d = {k: _unwrap(v) for k, v in o.fields}
                        uuids = d.get("itemUUIDs")
                        if isinstance(uuids, list) and len(uuids) > best_n:
                            best, best_n = d.get("name"), len(uuids)
            con_ro.close()
        except Exception as exc:
            discovery_failed = str(exc)[:200]
        if discovery_failed is not None:
            # Fail CLOSED (Demerzel finding 2): without a filter, djay's leftover
            # streamed/cloud rows reappear as phantom/duplicate tracks. Require
            # an explicit opt-out instead of silently going unfiltered.
            raise SystemExit(
                f"ERROR: could not auto-discover the djay playlist filter ({discovery_failed}).\n"
                "Unfiltered extraction would include phantom/duplicate entries. Retry, or "
                "pass an explicit --dj-playlist \"NAME\", or opt out knowingly with "
                "--no-dj-playlist.")
        playlist = best
        if playlist:
            print(f"  using djay playlist {playlist!r} ({best_n} tracks) as the library filter")
        else:
            raise SystemExit(
                "ERROR: no djay playlists found in this database.\n"
                "Unfiltered extraction would include phantom/duplicate entries. Pass an "
                "explicit --dj-playlist \"NAME\", or opt out knowingly with --no-dj-playlist.")
    if args.no_dj_playlist:
        data = extract(db, playlist=None)
        print("  playlist filter DISABLED (--no-dj-playlist): raw enumeration, "
              "phantom/duplicate entries possible")
    else:
        data = extract(db, playlist=playlist)
    print(f"  djay tracks:            {data['djay_tracks']}")
    print(f"  with section cues:      {data['tracks_with_section_cues']}")
    print(f"  section cue points:     {data['section_cue_total']}")
    for name, n in data["section_distribution"].items():
        print(f"    {name:<14} {n}")

    args.out.mkdir(parents=True, exist_ok=True)

    if args.format in ("json", "all"):
        full = args.out / "djay_library_full.json"
        full.write_text(json.dumps(data, indent=1, ensure_ascii=False))
        cueonly = {
            "extracted_at": data["extracted_at"],
            "source_db": data["source_db"],
            "tracks": [
                {"uuid": t["uuid"], "artist": t.get("artist"), "title": t.get("title"),
                 "duration_s": t.get("duration_s"), "bpm": t.get("bpm"),
                 "genre": t.get("genre"), "section_cues": t.get("section_cues", [])}
                for t in data["tracks"]
                if len(t.get("section_cues", [])) >= args.min_cues
            ],
        }
        (args.out / "section_cues.json").write_text(
            json.dumps(cueonly, indent=1, ensure_ascii=False))
        print(f"wrote {full}")
        print(f"wrote {args.out / 'section_cues.json'}")

    if args.format in ("csv", "all"):
        csv_path = args.out / "section_cues.csv"
        with csv_path.open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["artist", "title", "duration_s", "bpm", "section", "time_s", "end_s"])
            for t in data["tracks"]:
                for c in t.get("section_cues", []):
                    w.writerow([t.get("artist"), t.get("title"), t.get("duration_s"),
                                t.get("bpm"), c["section"], c["time_s"], c["end_s"]])
        print(f"wrote {csv_path}")

    if args.format in ("rekordbox", "all"):
        # import the exporter lazily so the json/csv path has zero extra deps
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from rekordbox import write_rekordbox
        rb = write_rekordbox(data, args.out / "extractorx_rekordbox.xml",
                             media_root=args.media_root,
                             playlist_name=args.playlist)
        n_tracks = data.get("tracks_with_section_cues", 0)
        print(f"wrote {rb} ({n_tracks} tracks with section cues; "
              f"use --media-root if rekordbox can't find the audio)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
