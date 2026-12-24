# Deployment and security notes

## Local demonstration

Run `bash setup-local.sh` from a new checkout. It creates private local directories, a random invitation code and session secret, a local-only demo delivery configuration and a Docker Compose service. Never copy production credentials into the source tree or commit local files.

## Real deployment (operator configuration)

1. Provision a dedicated non-root Linux user; Docker and Compose must already be configured.
2. Use `.env.example` as a template, generating unique secrets. Set `APP_UID`/`APP_GID` to the runtime user's IDs. Ensure data, models, secrets and rclone directories are accessible only to that user. Keep `.env` and delivery config mode 0600.
3. Run `python3 configure_auth.py` and select real SMTP email with TLS. The script asks for provider credentials interactively and does not require storing them in Git.
4. Configure `PUBLIC_URL` to your own HTTPS hostname, `AUTH_MODE=link` and `NOELTHAR_PUBLIC_MODE=1`. The public-mode startup refuses insecure or incomplete configurations. Generate a strong invitation code and session secret; never use example credentials.
5. Set up your own Cloudflare Tunnel or equivalent HTTPS reverse proxy. Do not forward router ports; keep origin access limited. Verify that the proxy sends the expected Host and the gallery is reachable only by intended routes.
6. Optionally configure a restricted rclone Drive remote in `rclone/rclone.conf`, using a separate application credential and least-privilege scope. Set `DRIVE_REMOTE` to your own destination. Verify backup behavior and test recovery.
7. Optionally configure compatible YuNet/SFace ONNX models from their official sources after checking license, provenance and checksum. Put them at `models/yunet.onnx` and `models/sface.onnx`, set `FACE_SEARCH=1` and choose an explicit expiry date in `FACE_UNTIL`. Obtain consent before indexing images of guests.
8. Start with `docker compose up -d --build`. Check health, unauthenticated routes, email delivery, upload, backup and remote access before sharing an invitation.

## Threat model and limitations

All authenticated invitees share the same event album; this is not a multi-tenant authorization system. Do not use it for sensitive or regulated images. A forwarded invitation can enable additional registration; rotate the invitation and session secret if needed. Use a rate-limiting edge proxy where appropriate. The optional face-search function is similarity matching, not identity authentication. There has been no independent penetration test. A photo backup is not a full disaster-recovery backup: back up the SQLite database and configuration securely and verify recovery separately. Never store real photos or biometric data in the repository.

## Verification checklist

- Unauthenticated `/api/list`, `/archive`, `/qr.png`, media and upload/search routes deny access.
- An invalid invite fails; one-time links expire and cannot be replayed.
- A registered guest can upload and retrieve an original from a mobile browser.
- Real SMTP and cloud backup are validated independently of automated tests.
