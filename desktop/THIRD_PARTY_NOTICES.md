# Third-party sources and licenses

This collection reuses the existing VideoActionAgent desktop companion host and renderer dated 2026-10-29, with its subsequent local interaction updates. The executed collection and byte hashes are recorded in `build/source-inventory.json` and `build/desktop-manifest.json`. No runtime profiles, private skins, developer history, API keys or original node_modules were copied.

## Claude Pet 0.3.1 — MIT

Source: https://github.com/IMMINJU/claude-pet, retained upstream commit `4d94f2db9d9c999ed9f01a1a9b7d15b35dac6b7c` as recorded by the original companion notice.

Copyright (c) 2026 IMMINJU.

The exact full license is retained at `build/claude-pet/LICENSE`. The collected upstream files comprise themes.js, states.js, i18n.js, styles.css, locale files, the default cat emoji configuration and application icons. These upstream originals are unchanged. Host and renderer adapters are maintained separately in electron/ and renderer/. The upstream Tauri application, hooks and installer are not executed.

## NeoDungGeunMo — SIL Open Font License 1.1

Source: https://github.com/neodgm/neodgm. The original font and full license are retained in `build/claude-pet/src/fonts/`. Copyright (c) 2017-2021, Eunbin Jeong (Dalgona.) <project-neodgm@dalgona.dev>, with Reserved Font Names "Neo둥근모", "Neo둥근모 Code", "NeoDunggeunmo", "NeoDunggeunmo Code". The font retains its own license.

## Electron 45.1.0 and Chromium components

Electron is pinned to the original host version, 45.1.0. Its original full license and component notices are retained in `build/licenses/ELECTRON-LICENSE` and `build/licenses/LICENSES.chromium.html`. Copyright (c) Electron contributors; Copyright (c) 2013-2020 GitHub Inc. A packaged distribution must retain Electron's shipped LICENSE and LICENSES.chromium.html as well.

## Distribution tooling

Electron Forge CLI and Squirrel maker are fixed at 8.0.1. Source: https://github.com/electron/forge (MIT). `electron-squirrel-startup` 1.0.1 handles installer lifecycle events; source: https://github.com/mongodb-js/electron-squirrel-startup (Apache-2.0). Installed dependencies retain their own license files. package-lock.json records the resolved dependency tree. Forge and maker are build dependencies; they are pruned from the packaged runtime. The Squirrel startup helper and its production dependencies must remain with their licenses.

The sections above describe the collected host. Backend, reader, Python, FFmpeg and recognition components retain their own notices under the installed resources directory; the host notice does not replace those terms. The current distribution selection is recorded in build/DISTRIBUTION.md.

## Project source and component materials

VideoActionAgent-authored application and adapter code is distributed under GPL-3.0-or-later; the complete project license is included as LICENSE inside app.asar and with the accompanying source. Original third-party code and model weights retain their own licenses and attributions.

The installed `resources/ffmpeg/third-party/SOURCE-INDEX.md` identifies the same-release source attachments for the fixed BtbN LGPL media executable and its dependency-source materials, the exact bilibili-api-python source release, and the separate recognition-model terms. `resources/reader/notices-supplement/` retains additional fixed-release reader notices. For two published MIT packages that omitted a separate historical full-text file, the original package metadata/README is preserved and a clearly labelled distributor supplement supplies the standard MIT permission text; it does not claim a recovered historical file. SenseVoice weights are subject to their retained FunASR model agreement and are not relabelled MIT or GPL.

## Full Claude Pet license for the reused companion sources

The companion source retains this complete original license. The 片笺 application icon is provided separately at `build/icon.png` and `build/icon.ico`. Electron runtime license files are at the distribution root; reader, Python, recognition models and FFmpeg carry their notices with their respective resources.

MIT License

Copyright (c) 2026 IMMINJU

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.

