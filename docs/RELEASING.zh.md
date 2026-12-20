# 发版签名

配置以下仓库 secrets 后，发布工作流可以签名 Windows 和 macOS 产物。签名是可选的；未签名版本仍会构建，但可能显示操作系统警告。

## Windows Authenticode

| Secret | 含义 |
| --- | --- |
| `WINDOWS_CERTIFICATE_BASE64` | Base64 编码的 `.pfx` 代码签名证书 |
| `WINDOWS_CERTIFICATE_PASSWORD` | `.pfx` 文件的密码 |

工作流会在压缩并上传发布资源之前签名 `StanzaWeaver.exe` 和 MSI。

## macOS codesign / 公证

| Secret | 含义 |
| --- | --- |
| `MACOS_CERTIFICATE_BASE64` | Base64 编码的 `.p12` Developer ID 证书 |
| `MACOS_CERTIFICATE_PASSWORD` | `.p12` 文件的密码 |
| `MACOS_KEYCHAIN_PASSWORD` | 临时 keychain 密码 |
| `MACOS_SIGN_IDENTITY` | 签名身份，例如 `Developer ID Application: ...` |
| `MACOS_NOTARY_APPLE_ID` | 用于公证的 Apple ID（可选） |
| `MACOS_NOTARY_PASSWORD` | 用于公证的 App 专用密码 |
| `MACOS_NOTARY_TEAM_ID` | Apple Developer Team ID |

工作流会签名 `.app` bundle 以及 DMG。如果三个公证 secrets 都已配置，工作流会将压缩后的 `.app` bundle 和 DMG 都提交给 `notarytool`，并分别将公证票据 stapler 到对应产物。

## macOS bundle 说明

macOS 的 PyInstaller 构建会生成 `.app` bundle（`StanzaWeaver.spec` 中的 `BUNDLE`），`scripts/build_macos_dmg.py` 会把已签名/公证的 bundle 打包成带版本号的 DMG。请配置 macOS 签名/公证 secrets，以便应用内自更新器在替换已安装 bundle 前验证 codesign 和 Gatekeeper。未签名版本无法验证代码签名或 GitHub 构建来源时，会触发一次明确的 **仍要继续更新** 确认。

## 本地验证

Windows：

```powershell
signtool verify /pa /all dist\StanzaWeaver\StanzaWeaver.exe
```

macOS：

```bash
codesign --verify --deep --strict --verbose=2 dist/StanzaWeaver.app
xcrun stapler validate dist/StanzaWeaver.app
codesign --verify --strict --verbose=2 dist/StanzaWeaver-macOS-<version>.dmg
xcrun stapler validate dist/StanzaWeaver-macOS-<version>.dmg
```


## 校验和与构建来源

`bundled_data/` 中的词库快照在 `manifest.json` 中固定哈希，可用
`uv run python scripts/build_lexicon_snapshots.py` 刷新；更新时请同步保留
`LICENSES/` 与上游许可证说明。

每次构建都会在发布资源旁发布 `SHA256SUMS-<OS>`，并为 MSI、DMG 和 Linux 分卷 zip 创建 GitHub 构建来源（build provenance）证明。


## 发布资源

发布构建会发布：

| 平台 | 产物 |
| --- | --- |
| Windows | `StanzaWeaver-Windows-<version>.msi` |
| macOS | `StanzaWeaver-macOS-<version>.dmg` |
| Linux | `StanzaWeaver-Linux-<version>.zip` 以及 `.z01`… 分卷 |
| 全部 | `SHA256SUMS-<OS>` |

独立下载器、AppImage 以及 Windows/macOS 分卷 zip 已不再发布。应用内自更新器使用 `SHA256SUMS-<OS>` 校验所选的 MSI/DMG/Linux 分卷 zip 资源，检查原生 Authenticode/codesign（若存在），并要求 GitHub 构建来源证明绑定发布标签后才自动更新。损坏的原生签名会被拒绝；无法建立真实性时（未签名构建、`gh` 不可用或来源证明失败），应用会给出警告并等待用户明确点击 **仍要继续更新** 确认，而不是自动退出。更新助手会将结果记录在 `~/.stanza_weaver/update-result.json`，并在助手失败时重新启动当前应用。Linux 自更新需要系统提供 `zip`（用于合并分卷）和 `unzip` 工具，并且应用目录可写。


WiX v7 在非交互式构建中要求显式接受 EULA；MSI 构建流程会传递 `-acceptEula wix7`。


MSI 使用 `WixUI_InstallDir` 作为安装向导，并根据项目 LICENSE 生成许可证 RTF。CI 使用 `wix7` EULA 接受标志安装 `WixToolset.UI.wixext/7.0.1`。
