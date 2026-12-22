"""rekordbox XML exporter for ExtractorX.

Emits a Pioneer rekordbox-compatible library XML so TrackSense section
cues can be imported into rekordbox (and other DJ apps that read the
rekordbox exchange format: Traktor converters, VirtualDJ, Mixxx, ...).

Design notes:
  - Section cues become Memory Cues (Type="4") named after the section
    ("Intro", "Verse", "Chorus", "Outro", ...). rekordbox displays the
    name on the cue; memory cues are non-destructive and don't occupy
    the 8 hot-cue slots.
  - Times are milliseconds, as rekordbox expects.
  - Location is a file:// URL, as rekordbox requires. Because djay's
    database stores djay-side paths (the Mac/Windows copy of the track),
    callers can pass --media-root to rewrite the path prefix to where
    the audio actually lives for rekordbox.
"""
from __future__ import annotations

import json
import urllib.parse
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr


def _file_url(path: str) -> str:
    """file:// URL in the form rekordbox writes (file://localhost/...)."""
    if not path:
        return ""
    p = path.replace("\\", "/")
    if not p.startswith("/"):
        p = "/" + p
    quoted = urllib.parse.quote(p)
    return f"file://localhost{quoted}"


def _rewrite(path: str, media_root: str | None, old_root: str | None) -> str:
    """Optionally rewrite a leading path prefix to the local media root."""
    if not path:
        return path
    p = path.replace("\\", "/")
    if old_root:
        norm_old = old_root.replace("\\", "/").rstrip("/")
        if p.lower().startswith(norm_old.lower()):
            p = p[len(norm_old):]
    if media_root:
        root = media_root.replace("\\", "/").rstrip("/")
        p = root + (p if p.startswith("/") else "/" + p)
    return p


def write_rekordbox(data: dict, out_path: Path,
                    media_root: str | None = None,
                    old_root: str | None = None,
                    playlist_name: str = "ExtractorX Section Cues") -> Path:
    """Write a rekordbox-compatible XML from an ExtractorX extraction dict."""
    stamp = data.get("extracted_at", "")
    lines = []
    lines.append('<?xml version="1.0" encoding="UTF-8"?>')
    lines.append('<DJ_PLAYLISTS Version="1.0.0">')
    lines.append('  <PRODUCT Name="ExtractorX" Version="0.2.0" Company="ExtractorX project"/>')
    lines.append(f'  <!-- generated {escape(stamp)} from djay Pro 6 section cues (read-only extraction) -->')
    lines.append('  <COLLECTION Count="0">')  # Count fixed up below

    track_entries = []
    cue_count = 0
    for t in data.get("tracks", []):
        cues = t.get("section_cues") or []
        if not cues:
            continue
        title = t.get("title") or ""
        artist = t.get("artist") or ""
        location_src = t.get("file_path") or t.get("file_uri") or ""
        # djay file_uri was already resolved by the extractor when present
        loc = _file_url(_rewrite(location_src, media_root, old_root))
        total_len = int(round((t.get("duration_s") or 0) * 1000))
        bpm = t.get("bpm")
        genre = t.get("genre")

        attrs = [f'TrackID="{len(track_entries) + 1}"',
                 f'Name={quoteattr(title)}',
                 f'Artist={quoteattr(artist)}']
        if loc:
            attrs.append(f'Location={quoteattr(loc)}')
        if total_len > 0:
            attrs.append(f'Duration="{max(1, total_len // 1000)}"')
        if isinstance(bpm, (int, float)) and bpm:
            attrs.append(f'Bpm="{round(float(bpm), 2):.2f}"')
        if genre:
            attrs.append(f'Genre={quoteattr(genre)}')

        track_id = len(track_entries) + 1
        entry = [f'    <TRACK {" ".join(attrs)}>']
        for i, c in enumerate(cues, start=1):
            ms = int(round(c["time_s"] * 1000))
            name = c.get("section") or f"Section {i}"
            end = c.get("end_s")
            end_ms = int(round(end * 1000)) if isinstance(end, (int, float)) and end and end > 0 else ms
            entry.append(f'      <CUE Name={quoteattr(name)} Type="4" '
                         f'Start="{ms}" End="{end_ms}" Num="0"/>')
            cue_count += 1
        entry.append('    </TRACK>')
        track_entries.append((track_id, "\n".join(entry)))

    # rewrite the COLLECTION count and append entries
    lines[lines.index('  <COLLECTION Count="0">')] = \
        f'  <COLLECTION Count="{len(track_entries)}">'
    for _, entry in track_entries:
        lines.append(entry)
    lines.append('  </COLLECTION>')

    lines.append('  <PLAYLISTS>')
    lines.append('    <NODE Name="ROOT" Type="0">')
    lines.append(f'      <NODE Name={quoteattr(playlist_name)} Type="1" KeyType="0" Entries="{len(track_entries)}">')
    for track_id, _ in track_entries:
        lines.append(f'        <TRACK Key="{track_id}"/>')
    lines.append('      </NODE>')
    lines.append('    </NODE>')
    lines.append('  </PLAYLISTS>')
    lines.append('</DJ_PLAYLISTS>')

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines), encoding="utf-8")
    return out_path


def build_from_json(json_path: Path) -> dict:
    return json.loads(Path(json_path).read_text())
