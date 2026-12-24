# Third-party notices

WOT G.I.M's own code is under the [MIT licence](LICENSE). It also uses the work below, and each part keeps its own licence. The licence texts of the Python packages are in their `.dist-info` folders inside the installed app, under `python\Lib\site-packages`.

## Included in the installer

| Part | Made by | Licence |
|---|---|---|
| [Python 3.12](https://www.python.org/) (embeddable package) | Python Software Foundation and contributors | PSF License (`python\LICENSE.txt`) |
| [texconv (DirectXTex)](https://github.com/microsoft/DirectXTex) | Microsoft | MIT (`tools\licenses`) |
| [NumPy](https://numpy.org/) | NumPy developers | BSD 3-Clause |
| [Pillow](https://python-pillow.org/) | Jeffrey A. Clark and contributors | MIT-CMU |
| [pip](https://pip.pypa.io/) | The pip developers | MIT |
| WebView2 loader (`WebView2Loader.dll`) | Microsoft | WebView2 SDK licence |

### Rust libraries in `wot-gim.exe`

The app is built from the crates in `rust/Cargo.lock`. These are the ones it uses directly; the licences are the ones each crate declares.

| Crate | Used for | Licence |
|---|---|---|
| [wry](https://github.com/tauri-apps/wry), [tray-icon](https://github.com/tauri-apps/tray-icon) | App window, tray icon | Apache-2.0 or MIT |
| [tao](https://github.com/tauri-apps/tao) | Window events | Apache-2.0 |
| [webview2-com](https://github.com/wravery/webview2-rs) | WebView2 access | MIT |
| [rfd](https://github.com/PolyMeilex/rfd) | Folder picker | MIT |
| [windows-core, windows-sys](https://github.com/microsoft/windows-rs) | Windows calls | MIT or Apache-2.0 |
| [serde, serde_json](https://serde.rs/) | JSON | MIT or Apache-2.0 |
| [zip](https://github.com/zip-rs/zip2) | Reading game packages | MIT |
| [flate2](https://github.com/rust-lang/flate2-rs), [png](https://github.com/image-rs/image-png), [sha2](https://github.com/RustCrypto/hashes) | Compression, pictures, checksums | MIT or Apache-2.0 |

They bring in more crates under MIT, Apache-2.0, Zlib, 0BSD, Unlicense, CC0-1.0 or MIT-0, and the ICU4X crates under Unicode-3.0.

`shadows/proxy/renderdoc_app.h` is from [RenderDoc](https://renderdoc.org/), Copyright (c) Baldur Karlsson, MIT. Its licence is at the top of the file.

## Downloaded by the app, only when you ask for it

These come straight from their makers and aren't part of this project.

| Part | Source |
|---|---|
| ONNX Runtime DirectML | [Microsoft](https://github.com/microsoft/onnxruntime), MIT |
| ONNX | [ONNX](https://github.com/onnx/onnx), Apache 2.0 |
| Python packages ONNX needs | The other entries in `requirements-directml.txt`, from [PyPI](https://pypi.org/) |
| RenderDoc | [renderdoc.org](https://renderdoc.org/), MIT |
| AI model 4x-PBRify_UpscalerSPANV4 | [Kim2091 / PBRify_Remix](https://github.com/Kim2091/PBRify_Remix) |
| AI models 4x-Normal-RG0 and 4x-Normal-RG0-BC1 | [RunDevelopment / ESRGAN-models](https://github.com/RunDevelopment/ESRGAN-models) |
| AI model 4xLSDIRCompactC3 | [Upscayl custom models](https://github.com/upscayl/custom-models) |
| WebView2, Visual C++ runtime | Microsoft |

## World of Tanks

World of Tanks is a trademark of Wargaming.net. This fan project isn't made, approved or supported by Wargaming. Names, flags, icons and textures are read from your own installation of the game and aren't included here. The pictures in `docs/images` show the app running with them.
