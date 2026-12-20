# Release Signing

The release workflow can sign Windows and macOS artifacts when the following
repository secrets are configured. Signing is optional; unsigned releases still
build but may show operating-system warnings.

## Windows Authenticode

| Secret | Meaning |
| --- | --- |
| `WINDOWS_CERTIFICATE_BASE64` | Base64-encoded `.pfx` code-signing certificate |
| `WINDOWS_CERTIFICATE_PASSWORD` | Password for the `.pfx` file |

The workflow signs `StanzaWeaver.exe` and the MSI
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

The workflow signs the `.app` bundle and the DMG. If the three notarization secrets are present, it submits both the zipped `.app` bundle and the DMG to `notarytool` and staples each ticket to the corresponding artifact.

## macOS bundle note

The macOS PyInstaller build produces a `.app` bundle (`BUNDLE` in
`StanzaWeaver.spec`) and `scripts/build_macos_dmg.py` wraps that signed/notarized
bundle into the versioned DMG. Configure the macOS signing/notarization secrets
so the in-app self-updater can verify codesign and Gatekeeper before replacing
the installed bundle. Unsigned releases trigger an explicit **Update anyway**
confirmation when no code signature or GitHub build provenance can be verified.

## Verifying locally

Windows:

```powershell
signtool verify /pa /all dist\StanzaWeaver\StanzaWeaver.exe
```

macOS:

```bash
codesign --verify --deep --strict --verbose=2 dist/StanzaWeaver.app
xcrun stapler validate dist/StanzaWeaver.app
codesign --verify --strict --verbose=2 dist/StanzaWeaver-macOS-<version>.dmg
xcrun stapler validate dist/StanzaWeaver-macOS-<version>.dmg
```


## Checksums and provenance

Lexicon snapshots in `bundled_data/` are pinned in `manifest.json` and can be
refreshed with `uv run python scripts/build_lexicon_snapshots.py`; retain the
matching `LICENSES/` files and upstream notices when updating them.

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
MSI/DMG/Linux split-zip assets, checks native Authenticode/codesign when
present, and requires GitHub build provenance bound to the release tag for
automatic updates. A damaged native signature is rejected; when authenticity
cannot be established (unsigned build, `gh` unavailable, or provenance
failure), the app warns and waits for an explicit **Update anyway**
confirmation instead of exiting automatically. It records helper results
in `~/.stanza_weaver/update-result.json` and relaunches the current app on
helper failure. Linux self-update requires `zip` (to merge split parts) and
`unzip` utilities and a writable application directory.


WiX v7 requires explicit EULA acceptance in non-interactive builds; the MSI build passes `-acceptEula wix7`.


The MSI uses `WixUI_InstallDir` for the install wizard and generates its license RTF from the project LICENSE. CI installs `WixToolset.UI.wixext/7.0.1` with the `wix7` EULA acceptance flag.
