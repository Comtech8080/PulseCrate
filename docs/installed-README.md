# PulseCrate

PulseCrate is a no-login, self-hosted music and music-video manager for Ubuntu
Server. It imports media into a review queue, stores multiple genres, organizes
approved files into decade folders and previews media in the browser. PulseCrate
works directly from the selected USB library, so there is no separate sync or
export step.

## Install

```bash
sudo apt install ./pulsecrate_1.1.0_all.deb
```

Open `http://SERVER-IP`.

Fresh installations listen on HTTP port 80. Existing installations preserve
their current port during upgrade. Change the port under **Settings → HTTP
port**; PulseCrate validates the port, saves it persistently, restarts the
service, and reconnects the browser automatically.

Supported USB drives are mounted automatically under
`/mnt/pulsecrate-drives/<UUID>` when connected. PulseCrate recognizes NTFS,
exFAT, FAT and ext4 partitions, identifies them by stable filesystem UUID, and
applies `nodev`, `nosuid` and `noexec` mount restrictions.

Choose the active drive under **Settings → Active USB library**. PulseCrate
restarts and then stores its database in `PulseCrate/.pulsecrate/pulsecrate.db`,
unapproved media in `PulseCrate/Incoming`, and approved media in the `Music` or
`Music Videos` decade folders on that drive. Moving the drive to another
PulseCrate system preserves its complete library database.

The Debian package:

- creates the `pulsecrate` service account;
- stores application state in `/var/lib/pulsecrate`;
- stores configuration in `/etc/pulsecrate`;
- installs a systemd service;
- runs every unapplied database migration during installation and upgrade;
- preserves the database, configuration, and media during package upgrades.

## Package Manager

Open **Package manager** in the sidebar to drag and drop a newer PulseCrate
`.deb` package. PulseCrate validates that the archive is a newer package named
`pulsecrate`, shows its version and SHA-256 digest, and reports installation
progress and logs. Uploaded packages remain available in version history for
download or restore. Restores create a database and configuration backup before
installing the selected version.

Uploads now show separate transfer and server-processing progress. After the
browser reaches 100%, PulseCrate continues to show that it is hashing, reading
metadata, checking for duplicates, and indexing the files, including elapsed
processing time.

## Supported media

Audio: MP3, FLAC, WAV, M4A, AAC, OGG, OPUS and AIFF.

Video: MP4, MKV, MOV, WebM, AVI, M4V, MPEG and MPG.

FFmpeg and ffprobe provide media inspection and browser-compatible previews.
Mutagen is used when available for native audio tag reading and writing.

## Build

```bash
./packaging/build-deb.sh
```

## Test

```bash
python3 -m unittest discover -s tests -v
```
## Version 0.4.0

- Adds online genre suggestions from MusicBrainz community tags.
- Keeps embedded tags, suggestions, and approved genres as separate data.
- Rejects decade/category values such as `90's`, `1990s`, and `Top 40` as musical genres.
- Supports multiple suggestions with confidence values and source details.
- Applies qualifying suggestions only when the track is approved in Apply after approval mode.
- Adds manual genre re-detection after correcting artist or title metadata.
- Preserves the database, media, settings, update key, port, and all earlier migrations when upgrading.

## Version 0.5.0

- Looks up the original release year alongside genre suggestions.
- Cleans version markers such as Clean, Single, HD and 1080 before catalogue searches.
- Falls back to the Apple music catalogue when MusicBrainz has no exact recording match.
- Combines available catalogue evidence and reports partial provider failures clearly.
- Keeps the embedded year, online suggestion, and final confirmed year separate.
- Displays year source, confidence, and a clear warning when sources disagree.
- Requires explicit year confirmation before a new track can be approved or organized.
- Recalculates the decade folder from the final confirmed year.
- Preserves existing approved tracks as confirmed during migration.

## Version 0.7.0

- Scores catalogue candidates using normalized artist, title, featured artist, album,
  recording version, and release evidence.
- Rejects weak partial matches instead of accepting the first search result.
- Withholds an automatic year when equally strong catalogue results disagree.
- Marks conflicting lookups for manual review and caps their confidence.
- Stores the candidate evidence and matched album for later inspection.
- Keeps a primary genre separate from additional genre influences.
- Prevents conflict-marked genre suggestions from being applied automatically.

## Version 1.1.0

- Uses the selected USB drive as the live library and database.
- Keeps each drive independent and recognizable on another PulseCrate system.
- Stores unapproved audio and video in separate Incoming folders.
- Shows artist, BPM, year and all genres in the library list.
- Removes release-year verification, VirtualDJ export, Windows Sync and popularity Comment-tag writing.

## Version 1.2.0

- Analyzes every imported track for BPM and compares detected BPM with embedded tags.
- Adds configurable, reorderable and hideable library columns.
- Continues multi-file imports when duplicates or individual file errors are encountered.
- Adds guarded GPT and exFAT formatting for removable USB drives used with Windows and macOS.
- Adds automatic popularity lookup with validated artist/title matching, confidence and source details.
