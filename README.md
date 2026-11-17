# PulseCrate

PulseCrate is a self-hosted DJ music and video library manager for portable USB drives and VirtualDJ-compatible music metadata.

## Source recovery status

The v1.2.35 installed Debian package has been recovered into a development source bundle, with Python application code, browser assets, SQL migrations, systemd/udev definitions and the Debian maintainer scripts. A new `scripts/build-deb.sh` workflow was tested locally: the resulting package reproduces all 44 files from the original package by SHA-256.

**The recovered source tree is not yet committed to this GitHub repository.** To import it, extract the `PulseCrate-1.2.35-development-source.zip` bundle supplied in the project conversation and upload its **contents**, preserving the top-level directories. Do not upload personal music, runtime databases or secrets.

## Build after importing source

On Debian or Ubuntu:

```bash
./scripts/check-source.sh
./scripts/build-deb.sh
```

Output: `dist/pulsecrate_<VERSION>_all.deb`.

Edit `VERSION` and test on a disposable machine before releasing. The package's post-install script migrates the database, restarts services, and attempts USB mounts.

## Project areas

Music management, BPM analysis, cue points, genre and year metadata, VirtualDJ integration, direct-drive media storage, web playback and Debian package upgrades.
