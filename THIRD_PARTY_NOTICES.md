# Third-party notices

Swipe Sorter is MIT-licensed (see `LICENSE`). It uses the following third-party software and model. Each keeps its own licence.

## DINOv2-small (look-alike finder)
- Model: `facebook/dinov2-small`, by Meta Platforms, Inc. (paper: *DINOv2: Learning Robust Visual Features without Supervision*, Oquab et al., 2023).
- Licence: Apache License 2.0 (as shown on the model's Hugging Face page). Licence text: https://www.apache.org/licenses/LICENSE-2.0
- The file `models/model.onnx` is an ONNX conversion of that model (published by the Hugging Face / Transformers.js community, e.g. `onnx-community/dinov2-small`). It is run locally with ONNX Runtime; no image is ever sent anywhere.
- Changes: weights converted to ONNX format only; not retrained or modified by this project.

## HEIC decoding: pi-heif, libheif, libde265 (LGPL-3.0)
- The installer bundles `pi-heif` (BSD-3-Clause, a decoder-only build of Pillow-Heif: it reads HEIC photos and never writes them). Its Windows build includes the shared libraries **libheif 1.18.1** and **libde265 1.0.15**, both licensed under the **GNU Lesser General Public License v3 (LGPL-3.0)**.
- They are used unmodified, as dynamically loaded DLLs. The full source of Swipe Sorter is public, so you can rebuild the program (see README, "Run from source") against your own build of these libraries.
- Source code: https://github.com/strukturag/libheif and https://github.com/strukturag/libde265. Licence text: https://www.gnu.org/licenses/lgpl-3.0.html
- This project does NOT bundle the x265 encoder or any GPL code from Pillow-Heif.

## Other Python packages (installed via `requirements.txt`)
- Flask (BSD-3-Clause), Pillow (HPND), ONNX Runtime (MIT), NumPy (BSD-3-Clause).
- When you build or redistribute the installer, check each package's own licence file inside your Python environment's `site-packages`.
