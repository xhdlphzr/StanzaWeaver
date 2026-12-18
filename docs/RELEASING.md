# Release Signing

The release workflow can sign Windows and macOS artifacts when the following
repository secrets are configured. Signing is optional; unsigned releases still
build but may show operating-system warnings.

## Windows Authenticode

| Secret | Meaning |
| --- | --- |
| `WINDOWS_CERTIFICATE_BASE64` | Base64-encoded `.pfx` code-signing certificate |
| `WINDOWS_CERTIFICATE_PASSWORD` | Password for the `.pfx` file |

The workflow signs `StanzaWeaver.exe`, `StanzaWeaver-Uninstaller.exe` and the MSI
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

The workflow signs the `.app` bundle, the uninstaller inside it, and the DMG. If the three notarization secrets are present, it submits a zip of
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
creates a GitHub build-provenance attestation for the MSI, DMG, and Linux split zip.


## Release assets

Release builds publish:

| Platform | Artifact |
| --- | --- |
| Windows | `StanzaWeaver-Windows-<version>.msi` |
| macOS | `StanzaWeaver-macOS-<version>.dmg` |
| Linux | `StanzaWeaver-Linux-<version>.zip` and `.z01`… split volumes |
| All | `SHA256SUMS-<OS>` |

The standalone downloader, AppImage and Windows/macOS split zips are no longer
published. The in-app self-updater uses `SHA256SUMS-<OS>` to verify the selected
MSI/DMG/Linux split-zip assets before launching a detached install helper.
Linux self-update requires the system `unzip` utility and a writable application
directory.


WiX v7 requires explicit EULA acceptance in non-interactive builds; the MSI build passes `-acceptEula wix7`.


The MSI uses `WixUI_InstallDir` for the install wizard and generates its license RTF from the project LICENSE. CI installs `WixToolset.UI.wixext/7.0.1` with the `wix7` EULA acceptance flag.
