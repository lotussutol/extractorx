# ExtractorX 🦸

**Pull TrackSense™ section cue points out of [djay Pro 6](https://www.algoriddim.com/) — read-only, no official API required.**

djay Pro 6's new TrackSense analysis automatically maps every track's structure —
Intro, Verse, Chorus, Bridge, Outro, Instrumental — and places *Magic Cue Points*
at those boundaries. That data is gold for radio automation, DJ tools, and music
research… but Algoriddim stores it inside an undocumented binary format inside an
SQLite database, with no official read API and no cue export.

**ExtractorX opens that vault.** It reads djay Pro's local library database
strictly read-only and exports every track's section cue points to JSON / CSV.

```json
{
  "artist": "Joy Division",
  "title": "Love Will Tear Us Apart",
  "section_cues": [
    { "time_s": 0.11,  "section": "Intro"  },
    { "time_s": 26.25, "section": "Verse"  },
    { "time_s": 45.9,  "section": "Chorus" },
    { "time_s": 170.0, "section": "Outro"  }
  ]
}
```

---

## Prerequisites

1. **djay Pro 6** with **TrackSense** analysis completed for your library.
2. **Magic Cue Points enabled** in djay Pro's settings.
3. **Run the Magic Cue generation in `Auto` mode.**

   ⚠️ **This matters.** The cue *mode* changes what gets persisted:
   - `Auto` mode writes **full song structure** (Intro / Verse / Chorus / Bridge /
     **Outro** / Instrumental) — in our 1,118-track test library (playlist-scoped)
     this yielded section cues for **1,116 tracks with 1,060 Outro cues** (~82%
     of tracks got an Outro).
   - `Vocal` mode writes only vocal-boundary posts — Outro coverage dropped to
     roughly **a quarter of tracks** in the same library.
   - Cues are written to the database **when generation runs**, not while browsing.
     If your JSON comes back empty, run the generation once, then re-run ExtractorX.

4. **Python 3.9+** (standard library only — no pip installs).

### Tested on

| Platform | djay Pro version | Status |
|---|---|---|
| macOS 15 (Apple Silicon) | djay Pro 6.0.x | ✅ tested |
| Windows 11 (Microsoft Store) | djay Pro 6 (Store pkg `59BEBC1A.djay_e3tqh12mt5rj6`) | ✅ tested (v0.2.1) |

**Windows note:** the Store edition keeps `MediaLibrary.db` in
`%USERPROFILE%\Music\djay\djay Media Library\` — the same convention as macOS —
while its analysis cache (`.djayMetadata` files, encrypted DJMD) lives under
`%LOCALAPPDATA%\Packages\59BEBC1A.djay_e3tqh12mt5rj6\LocalCache\...\djay\Metadata\`.
Windows TSAF blobs are **version 3** and add an extra tag (`0x14`, an 8-byte-aligned
IEEE double); the vendored parser handles both v2 (macOS) and v3 (Windows).

**Duplicates in your output?** djay's database accumulates leftover entries
(streamed/cloud items, prior-import residue) that are *not* in your visible
library. ExtractorX v0.2.1+ filters automatically to your largest playlist
(typically named "All"); pass `--dj-playlist "Name"` explicitly if needed.

*(screenshots coming here — djay settings → Magic Cue Points; the Generate dialog)*

## Usage

```bash
# auto-locates the database on macOS / Windows
python3 extractorx/extractorx.py

# or point it at the database explicitly
python3 extractorx/extractorx.py \
  --db "/path/to/djay Media Library.djayMediaLibrary/MediaLibrary.db" \
  --out ./my-cues --format both
```

Outputs (to `--out`, default `./extractorx-out/`):

| File | Contents |
|---|---|
| `section_cues.json` | one record per track: artist, title, duration, BPM, genre, section cues |
| `djay_library_full.json` | everything found, including tracks without cues and metadata summary |
| `section_cues.csv` | flat one-row-per-cue spreadsheet |
| `extractorx_rekordbox.xml` | **rekordbox-compatible library XML** (`--format rekordbox` or `all`) |

Everything is **strictly read-only**: the database is opened with SQLite's
immutable read-only URI, safe to run while djay Pro is open (WAL mode).

## Importing into other DJ software

`--format rekordbox` writes a **Pioneer rekordbox-compatible XML**: every
section cue becomes a named Memory Cue (`Intro`, `Verse`, `Chorus`, `Outro`, …)
with BPM, genre, duration, and file location. rekordbox imports it via
*File → Import → Library* (or the XML export/import bridge); Traktor, VirtualDJ,
Mixxx and others consume the same format through converters.

```bash
python3 extractorx/extractorx.py --format rekordbox \
    --media-root "/Volumes/YourMusicDisk/" \
    --playlist "TrackSense Sections"
```

`--media-root` rewrites the file paths inside the XML: the database stores
*where the audio lived on the machine running djay*, so point it at the root
of your music collection on the rekordbox machine and the imported tracks will
link to the right files. Without it, the XML keeps djay's original paths.

Notes:
- Section cues are exported as **Memory Cues** (not hot cues) so they never
  overwrite your 8 hot-cue slots; each carries the section name.
- `--playlist` files everything under one playlist node for one-click import.
- Import behavior varies by rekordbox version — verify one playlist first.


## Where the database lives

| Platform | Path |
|---|---|
| macOS | `~/Music/djay/djay Media Library.djayMediaLibrary/MediaLibrary.db` |
| Windows (Store) | `C:\Users\<you>\Music\djay\djay Media Library\MediaLibrary.db` (same Music-folder convention as macOS; see the Windows note above) |

## How it works (the interesting bit)

djay Pro stores its library in a **YapDatabase-over-SQLite** file. Each logical
record lives in a `database2(collection, key, data)` row where `data` is a
proprietary tagged binary archive (`TSAF` — not NSKeyedArchiver, not plist).
TrackSense section cues are `ADCCuePoint` objects inside the
`mediaItemUserData` collection, wrapped in Algoriddim's array container —
which is why a naive row scan finds nothing.

ExtractorX:

1. opens the database **read-only**,
2. TSAF-decodes `mediaItemTitleIDs` (title/artist), `mediaItemAnalyzedData`
   (BPM/key), `mediaItems` (genre), and `mediaItemUserData` (cue points),
3. walks the object trees — including the array containers — collecting every
   `ADCCuePoint` with its section name,
4. writes JSON/CSV.

The TSAF decoding is powered by a vendored copy of the MIT-licensed parser from
[djay-pro-autohotcue](https://github.com/dip-proto/djay-pro-autohotcue) — see
[NOTICE](NOTICE).

## Known limitations

- Section names come from djay's analysis; a minority of tracks get unnamed cues.
- `key_index` is exported raw — the mapping from index to musical key name is not
  officially documented (community mappings disagree).
- The encrypted per-track `DJMD` metadata cache (waveforms, beatgrids, deep
  analysis) is **not** decoded — only the plaintext database tier.
- **Windows/TSAF-v3 support is parse-only**: blobs containing the v3 `0x14`
  double tag decode correctly, but the experimental TSAF writer cannot yet
  re-serialize them (ExtractorX only ever reads; re-exported TSAF is not a
  supported output).
- The playlist auto-filter picks the **largest** playlist in the database
  (normally the user's full library, e.g. "All"). If you maintain multiple
  large playlists and want a specific one, pass `--dj-playlist "Name"`.
- If djay Pro changes its internal format in an update, this tool may need a
  matching update. Open an issue with your djay version.

## License

MIT — see [LICENSE](LICENSE). The vendored TSAF parser carries its own MIT
notice in [NOTICE](NOTICE).

## Credits

- Built on the shoulders of the djay-reverse-engineering community:
  [djay-pro-autohotcue](https://github.com/dip-proto/djay-pro-autohotcue),
  [djay-phrase-tool](https://github.com/yanchau/djay-phrase-tool),
  [openDJ's djay importer](https://github.com/openwave-studio/opendj),
  [djay-pro-mcp](https://github.com/ckryptickunal/djay-pro-mcp).
- ExtractorX was born out of [X-Factor Radio](https://x-factorradio.com)'s AI DJ
  project, where the section cues time AI DJ talk-overs against real song
  structure.
