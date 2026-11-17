# PulseCrate

PulseCrate is a self-hosted DJ music and video library manager for local-network use and directly attached USB drives, with VirtualDJ-compatible metadata.

## Source tree

This repository contains the **recovered PulseCrate v1.2.35 application source**, reconstructed from the installed Debian package rather than an original development checkout. The recovery includes:

- `src/pulsecrate/`: Python backend, library management, tag and cue analysis, integrations
- `web/`: browser UI, styles and JavaScript
- `migrations/`: SQLite database migration files
- `config/`: default configuration
- `packaging/debian/`: package metadata and maintainer scripts
- `packaging/systemd/` and `packaging/udev/`: service and device rules
- `packaging/helpers/`: USB, update and formatting utilities
- `scripts/`: validation and Debian build scripts
- `VERSION`: version used for new packages

## Build

On Ubuntu or Debian with `python3`, `dpkg-deb`, and optionally Node.js for syntax validation:

```bash
bash scripts/check-source.sh
bash scripts/build-deb.sh
```

The output is `dist/pulsecrate_1.2.35_all.deb`. To create future packages, update `VERSION` and repeat validation and build.

A GitHub Actions workflow at `.github/workflows/build-deb.yml` checks source and creates a downloadable Debian build artifact on supported changes or manual dispatch. This workflow still needs to complete a run in GitHub before it can be considered CI-verified.

## Deploy carefully

**Do not install an untested rebuilt package directly on a production music server.** Maintainer scripts can restart services, mount external disks and perform database migrations. First back up the SQLite database and configuration, verify disk mappings and test on a disposable Ubuntu system.

## Provenance

The source was recovered from `pulsecrate_1.2.35_all.deb`. The local reconstructed package was checked to contain the same 44 installed files by SHA-256. Live end-to-end application function and GitHub-runner build verification have not been completed.

Do not commit music, videos, runtime data, databases, tokens or secrets.
