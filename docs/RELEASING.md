# Releasing Gabe

People install Gabe from the download page, https://kilo27.github.io/gabe/ (`site/index.html`).
The page links to the newest stable release. Installed copies update themselves from the channel
picked in Settings → Advanced.

| Channel | What it gets | Published by |
|---|---|---|
| **Stable** (default) | the newest `vX.Y.Z` tag, GitHub's "Latest" release | `.github/workflows/release.yml` on a tag |
| **Beta** | every push to `main`, on the rolling `beta` prerelease | `.github/workflows/release.yml` on `main` |

Each release holds `Gabe.dmg`, `Gabe-mac.zip` (what Macs update from), `GabeSetup.exe` and
`build.json`. `build.json` records the commit, the version and the sha256 of each file.
`gabe/updater.py` reads it and refuses a download that doesn't match.

## Cut a release

1. Check that `main` is green and that the Beta build of it works.
2. Push a tag:

   ```bash
   git tag v0.2.0
   ```

   ```bash
   git push origin v0.2.0
   ```

3. **Release** builds both apps and publishes `v0.2.0` as Latest, with generated notes. It
   notarises the Mac app when the Apple secrets are set. The download page and every Stable copy pick it up within the hour.

To try a release first, push `v0.2.0-rc.1`. It's published as a prerelease, so it isn't Latest
and Stable copies don't take it.

**Versions** come from tags (`packaging/version.py`):

- A tag build is `X.Y.Z`.
- A `main` build is `X.Y.Z.N`, where N is the number of commits after `vX.Y.Z`.

Settings → Advanced shows the version.

## Signing

**Mac, now.** Builds aren't notarised, so macOS blocks Gabe the first time it's opened. Each
person goes to System Settings → Privacy & Security and chooses **Open Anyway**, once. Updates
don't ask again.

Sign CI builds with this Mac's "Gabe Local Signing" certificate (`make_signing_cert.sh`), so
every build has the same identity and macOS keeps Gabe's Keychain and notification permissions
across updates:

```bash
packaging/macos/upload_signing_cert.sh
```

Without it, builds are ad-hoc signed and macOS asks for Keychain access again after every update.

**Mac, later.** With a Developer ID and notarisation (Apple, below), the `.dmg` opens with no
warning. Installed copies signed this way only take updates from the same Apple team, and only
notarised ones.

**Windows** isn't code signed yet, so SmartScreen asks once: **More info** → **Run anyway**.
`packaging/windows/build.ps1` signs `Gabe.exe` and the installer when `SIGN_CERT` and
`SIGN_PASSWORD` are set. To sign in CI, pass those in the **Windows app** workflow (for example
from Azure Trusted Signing or an EV certificate).

## Secrets (one-time setup)

Set these in the repository's Settings → Secrets and variables → Actions:

| Secret | What it is |
|---|---|
| `MACOS_CERT_P12`, `MACOS_CERT_PASSWORD` | the Mac signing certificate, as a base64 .p12: "Gabe Local Signing" now, a Developer ID later |
| `GOOGLE_OAUTH_CLIENT_JSON` | the Google OAuth client for Sign in with Google |
| `APPLE_ID` (later) | the Apple ID used to notarise |
| `APPLE_TEAM_ID` (later) | the team's 10-character ID (developer.apple.com → Membership) |
| `APPLE_APP_PASSWORD` (later) | an app-specific password for that Apple ID (account.apple.com → Sign-In and Security) |

**Apple (later).**

1. Enrol Dogpatch Labs in the Apple Developer Program.
2. In Xcode → Settings → Accounts (or on developer.apple.com), create a **Developer ID
   Application** certificate.
3. In Keychain Access, export it with its key as a `.p12`.
4. Run:

   ```bash
   packaging/macos/upload_signing_cert.sh ~/Downloads/DeveloperID.p12
   ```

   That replaces the "Gabe Local Signing" certificate in `MACOS_CERT_P12` and
   `MACOS_CERT_PASSWORD`.
5. Set the other three secrets:

   ```bash
   gh secret set APPLE_ID
   ```

   ```bash
   gh secret set APPLE_TEAM_ID
   ```

   ```bash
   gh secret set APPLE_APP_PASSWORD
   ```

**Google.**

1. In Google Cloud, on the project's OAuth consent screen, set the user type to **Internal**.
   Only Dogpatch accounts can sign in, so the app needs no Google verification and its tokens
   don't expire after 7 days.
2. Create an OAuth client of type **Desktop app**.
3. Paste its JSON:

   ```bash
   gh secret set GOOGLE_OAUTH_CLIENT_JSON < client_secret.json
   ```

**GitHub Pages.** Set Settings → Pages → Source to **GitHub Actions**. **Download page**
(`.github/workflows/pages.yml`) deploys `site/` when it changes.

## Moving older copies over

- **Macs installed before release channels existed** update from the `mac-latest` release.
  **Release** keeps refreshing it from `main`, so they move to a build that follows Stable.
  Once every copy shows a version number in Settings → Advanced, delete that step ("Move older
  Macs over") and the `mac-latest` release.
- **A new signing identity** (the first build signed with "Gabe Local Signing", and later the
  first Developer ID build): macOS asks each person once more to let Gabe read its key from the
  Keychain ("Always Allow") and to allow notifications.
- **Windows copies installed before this** updated from workflow artifacts. Reinstall them once
  from the download page.
