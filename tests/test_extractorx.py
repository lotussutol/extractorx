"""Regression tests for ExtractorX (run: python3 -m pytest tests/ -q).

Committed per Demerzel review of v0.2.1 (zero discoverable tests) and hardened
per her v0.2.2 pre-ship + delta verdicts. COVERAGE HONESTLY SCOPED:

- CLI validation paths ARE tested against production (real subprocess
  invocations: empty/whitespace --dj-playlist, mutual exclusion, fail-closed
  discovery on a synthetic empty db, --no-dj-playlist opt-out).
- TSAF v3 0x14 parsing IS tested against production (synthetic wire-format
  blob run through the real tsaf.parse()).
- _norm_key/keep tests are HELPER-SEMANTICS tests only: they verify the
  normalization primitive's contract, NOT the full extract() membership
  pipeline. The full filter path is covered by the real-database regression
  run (snap6: 1,118/1,116/8,797, zero dups), not by this suite.
- KNOWN GAP (recorded per Demerzel's ruling): no committed real
  Windows-derived v3 blob fixture; the synthetic blob stands in.
"""
import struct
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "extractorx"))
sys.path.insert(0, str(ROOT / "vendor"))

import tsaf  # noqa: E402
import extractorx as ex  # noqa: E402

CLI = ROOT / "extractorx" / "extractorx.py"


def _run_cli(*argv, expect_rc=None):
    """Invoke the real CLI as a subprocess; return (rc, stdout+stderr)."""
    r = subprocess.run(
        [sys.executable, str(CLI), *argv],
        capture_output=True, text=True, timeout=120)
    out = r.stdout + r.stderr
    if expect_rc is not None:
        assert r.returncode == expect_rc, f"rc={r.returncode}\n{out[-800:]}"
    return r.returncode, out


# ------------------------------------------------------------ uuid normalization

def test_norm_key_strips_and_lowercases():
    assert ex._norm_key("98561BC2-AC6F-4684-A442-B6140EA474C5") == \
        "98561bc2ac6f4684a442b6140ea474c5"
    assert ex._norm_key("") == ""
    assert ex._norm_key("{ABC-123}") == "abc123"


def test_keep_normalizes_both_sides():
    # HELPER-SEMANTICS TEST ONLY (per suite docstring): verifies the _norm_key
    # primitive is case/format-insensitive, NOT the full extract() membership
    # pipeline (that is covered by the real-database regression run).
    member = {"abc123"}  # already normalized 32-hex
    assert ex._norm_key("{ABC-123}") == "abc123"
    key = "ABC-123"      # collection key arrived hyphenated/uppercase
    assert ex._norm_key(key) in member


# ------------------------------------------------------------ TSAF v3 tag 0x14

def test_tag14_synthetic_blob_parses_to_plain_float():
    """Production-path assertion: a hand-built wire-format TSAF blob containing
    the v3-only 0x14 double parses via the REAL tsaf.parse(), and the double
    surfaces as a plain Python float (Demerzel delta)."""
    blob = _build_tag14_blob()
    doc = tsaf.parse(blob)
    assert isinstance(doc.root, tsaf.Obj)
    vals = {k: ex._unwrap(v) for k, v in doc.root.fields}
    assert vals.get("ratio") == 1.5
    floats = [v for v in vals.values() if isinstance(v, float)]
    assert 26.25 in floats


def _build_tag14_blob() -> bytes:
    """Minimal TSAF header blob containing a 0x14 8-byte-aligned double (v3 tag),
    encoded in the documented wire format. Alignment is against ABSOLUTE buffer
    positions (the reader's self.pos includes the 20-byte header); header counts
    are patched in at the end."""
    hdr_len = 4 + 2 + 2 + 8 + 4           # magic + v1 + v2 + ncontainers(u64) + nstrings(u32)
    buf = bytearray(hdr_len)              # header placeholder, patched below
    buf[:4] = tsaf.MAGIC                  # real magic first — placeholder bytes after
    struct.pack_into("<HH", buf, 4, 2, 0)  # v1=2, v2=0
    strings: list[bytes] = []

    def s(txt: str) -> None:
        strings.append(txt.encode() + b"\x00")
        buf.extend(bytes([tsaf.TAG_STR]))          # 0x08 inline-string token
        buf.extend(strings[-1])

    def align(n: int) -> None:
        while len(buf) % n:
            buf.append(0)

    buf.append(tsaf.TAG_OBJ)              # root tag first...
    s("Test")                             # ...THEN the class-name string token
    buf.append(tsaf.TAG_F32)              # VALUE first, then aligned payload
    align(4)
    buf += struct.pack("<f", 1.5)
    s("ratio")                            # ...then field-name token
    buf.append(tsaf.TAG_F64_V3)           # 0x14, v3-only tag
    align(8)
    buf += struct.pack("<d", 26.25)
    s("double_field")                     # named, lands in the fields map
    buf.append(tsaf.TAG_END)
    struct.pack_into("<Q", buf, 8, 1)     # ncontainers (offset 8): the root Obj itself
    struct.pack_into("<I", buf, 16, len(strings))  # nstrings (offset 16)
    return bytes(buf)


# ------------------------------------------------------------ CLI validation paths
# Demerzel v0.2.2 verdict: placeholder checks must become CLI-path assertions.

def _needs_db_argv():
    # a fake db path lets argparse validation run without touching a library
    return ["--db", str(ROOT / "does-not-exist.db")]


def test_cli_rejects_empty_playlist_name():
    # Demerzel: '--dj-playlist ""' must not silently bypass the filter
    rc, out = _run_cli("--dj-playlist", "", *_needs_db_argv(), expect_rc=2)
    assert "non-empty playlist name" in out


def test_cli_rejects_whitespace_playlist_name():
    rc, out = _run_cli("--dj-playlist", "   ", *_needs_db_argv(), expect_rc=2)
    assert "non-empty playlist name" in out


def test_cli_rejects_mutually_exclusive_flags():
    rc, out = _run_cli("--dj-playlist", "All", "--no-dj-playlist",
                       *_needs_db_argv(), expect_rc=2)
    assert "mutually exclusive" in out


def test_fail_closed_without_playlists(tmp_path):
    # a valid empty sqlite db: discovery finds no playlists -> must refuse
    # rather than silently extracting unfiltered (Demerzel finding 2)
    import sqlite3
    db = tmp_path / "empty.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE database2 (collection TEXT, key TEXT, data BLOB)")
    con.commit(); con.close()
    rc, out = _run_cli("--db", str(db), expect_rc=1)
    assert "no djay playlists found" in out and "--no-dj-playlist" in out


def test_explicit_opt_out_runs_unfiltered(tmp_path):
    # --no-dj-playlist on the same empty db proceeds (raw enumeration, zero rows)
    import sqlite3
    db = tmp_path / "empty.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE database2 (collection TEXT, key TEXT, data BLOB)")
    con.commit(); con.close()
    rc, out = _run_cli("--db", str(db), "--no-dj-playlist",
                       "--out", str(tmp_path / "out"), expect_rc=0)
    assert "playlist filter DISABLED" in out


# ------------------------------------------------------------ TSAF v3 tag 0x14

