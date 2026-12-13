# Release Signing

The release workflow can sign Windows and macOS artifacts when the following
repository secrets are configured. Signing is optional; unsigned releases still
build but may show operating-system warnings.

## Windows Authenticode

| Secret | Meaning |
| --- | --- |
| `WINDOWS_CERTIFICATE_BASE64` | Base64-encoded `.pfx` code-signing certificate |
| `WINDOWS_CERTIFICATE_PASSWORD` | Password for the `.pfx` file |

The workflow signs `StanzaWeaver.exe`, `StanzaWeaver-Uninstaller.exe` and the Windows single-file downloader
before the release assets are compressed and uploaded.

## macOS codesign / notarization

| Secret | Meaning |
| --- | --- |
| `MACOS_CERTIFICATE_BASE64` | Base64-encoded `.p12` Developer ID certificate |
| `MACOS_CERTIFICATE_PASSWORD` | Password for the `.p12` file |
| `MACOS_KEYCHAIN_PASSWORD` | Temporary keychain password |
| `MACOS_SIGN_IDENTITY` | Signing identity, e.g. `Developer ID Application: ...` |
| `MACOS_NOTARY_APPLE_ID` | Apple ID for notarization (optional) |
| `MACOS_NOTARY_PASSWORD` | App-specific password for notarization |
| `MACOS_NOTARY_TEAM_ID` | Apple Developer team ID |

The workflow signs the application executable, the uninstaller and the
single-file macOS downloader. If the three notarization secrets are present, it submits a zip of
the application directory to `notarytool`.

## Important macOS packaging note

The current PyInstaller build is an onedir folder, not a `.app` bundle. Apple
notarization works best with a signed `.app` bundle; until the macOS packaging is
migrated to a bundle, notarization may not remove every Gatekeeper warning. The
signing steps are safe to enable in advance.

## Verifying locally

Windows:

```powershell
signtool verify /pa /all dist\StanzaWeaver\StanzaWeaver.exe
```

macOS:

```bash
codesign --verify --strict --verbose=2 dist/StanzaWeaver/StanzaWeaver
xcrun stapler validate dist/StanzaWeaver-notarize.zip
```


## Checksums and provenance

Each build publishes `SHA256SUMS-<OS>` alongside the release assets and
creates a GitHub build-provenance attestation for the archives and downloader.


## Native packages

Release builds now publish native packages in addition to the legacy split zip:

| Platform | Artifact | Tooling |
| --- | --- | --- |
| Windows | `StanzaWeaver-<version>.msi` | WiX Toolset 3.x (`heat`, `candle`, `light`) |
| macOS | `StanzaWeaver.app` inside `StanzaWeaver-macOS.zip` plus `StanzaWeaver.dmg` | PyInstaller `BUNDLE`, `hdiutil` |
| Linux | `StanzaWeaver-x86_64.AppImage` | `appimagetool` |

The native packages are signed/attested with the same rules as the legacy assets.
