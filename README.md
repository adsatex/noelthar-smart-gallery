# NOËLTHAR — Smart Gallery

**A self-hosted, invitation-only event gallery.** Built for a real family Christmas gathering in December 2026 and deployed on a Debian home server using Docker Compose.

This portfolio edition contains the application source, configuration examples, and automated tests. Production credentials, personal photographs, live hostnames, invitation codes, biometric data, and private server configuration are deliberately excluded.

## Overview

NOËLTHAR solves a practical problem: sharing event memories without requiring relatives to install an app or create a separate account. Guests receive a personal email link after entering an invitation code. Once authenticated, they can upload and download photos and videos, browse the shared album, and optionally search for photos containing their own face.

### Features

- Responsive, Spanish-language Christmas-themed web interface using vanilla JavaScript and CSS.
- Invite-gated registration with expiring, single-use email links; local demo and optional SMS modes.
- SQLite metadata, local originals and previews, duplicate detection, and ZIP export.
- Background backup to Google Drive through rclone when configured.
- Optional on-device-server face similarity search using OpenCV YuNet and SFace; selfie is not retained, and embeddings are held in volatile memory. Matching is imperfect and disabled by default.
- HTTPS-aware session cookies, origin checks, request limits, authenticated media endpoints, and no-store responses on protected content.
- Docker Compose deployment with least-privilege container settings, persistent mounts, and health checks.

## Architecture

```mermaid
flowchart LR
    Guest["Guest browser"] -->|HTTPS| Tunnel["Cloudflare Tunnel (optional)"]
    Tunnel --> App["Python HTTP application"]
    App --> SQL["SQLite metadata"]
    App --> Disk["Local media / previews"]
    App --> Mail["SMTP provider"]
    App --> Face["Optional OpenCV search"]
    Disk -->|rclone backup| Drive["Google Drive"]
```

## Quick start — local demonstration

Prerequisites: Linux, Python 3, Docker Engine and Docker Compose v2. The demo does not require cloud credentials or facial recognition models.

```bash
git clone https://github.com/adsatex/noelthar-smart-gallery.git
cd noelthar-smart-gallery
bash setup-local.sh
```

Open `http://127.0.0.1:8787`, use the generated invitation code, register a fictional email, and click the simulated link. Use non-personal test images. The demo binds to loopback only; **do not expose demo mode to the Internet.**

See [deployment and security notes](docs/deployment.md) for real-provider configuration and limitations.

## Automated tests

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
node --check web/app.js
```

Tests use temporary directories, synthetic images, mocked email delivery, and a fake rclone executable. They cover authentication, replay prevention, upload/download, duplicate detection, ZIP export, backup behavior, and unauthorized requests. They do not validate live cloud providers or the accuracy of face matching.

## Engineering case study

The project evolved from a LAN-only prototype into a remotely accessible gallery. Deployment troubleshooting included Docker file permissions, Google OAuth authorization, a failed tunnel token, and double authentication friction. The final deployment retained application-side invitation and email verification while removing the extra identity-provider PIN. It was verified by a family member outside the home network. The final visual update preserved production data and included a rollback copy and privacy endpoint checks.

**Project owner and deployment operator:** GitHub user [adsatex](https://github.com/adsatex). Development was AI-assisted, with hands-on configuration, testing, troubleshooting, and validation by the project owner. This repository is a consolidated portfolio snapshot, not a reconstruction of the original development commit history.

## Español

Galería privada creada para Nochebuena 2026. Permite compartir fotografías y videos mediante invitación y enlace personal por correo, con copias en Google Drive y búsqueda facial voluntaria. El proyecto muestra experiencia práctica en Python, SQLite, frontend web, Docker, Linux, integración de servicios y despliegue seguro. No se incluye información familiar ni acceso a la instalación real.

No license is granted by this repository. Third-party dependencies and optional models retain their respective licenses.
