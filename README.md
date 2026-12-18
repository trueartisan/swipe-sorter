<div align="center">

<img src="static/icon.png" alt="Swipe Sorter icon" width="128" height="128">

# Swipe Sorter

**Sort thousands of photos and videos by swiping.**
Keep right, delete left. Everything stays on your own computer.

[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Platform: Windows](https://img.shields.io/badge/platform-Windows%2010%2F11-0078D6.svg)](#install)
[![Offline](https://img.shields.io/badge/100%25-offline-success.svg)](#privacy)
[![Download](https://img.shields.io/badge/download-latest%20release-blue.svg)](https://github.com/trueartisan/swipe-sorter/releases/latest)

**No accounts. No cloud. No uploads.**

</div>

---

## Why Swipe Sorter?

Years of photos from several phones pile up into thousands of near-identical shots. Swipe Sorter turns the cleanup into something quick and almost fun: one photo at a time, one swipe per decision, with copies of the same shot shown side by side so you can keep the best one.

## Features

| | |
|---|---|
| **Swipe to sort** | `→` keep, `←` move to a trash folder inside your photo folder (nothing is permanently deleted), `Z` undo |
| **Chronological order** | Photos appear by date, and copies of the same shot are grouped next to each other |
| **Offline AI look-alike finder** | A small image model (DINOv2-small) runs on your PC to spot photos that look alike, even when a copy arrived days later, such as a compressed WhatsApp copy. The biggest, best-quality copy is marked **BEST** |
| **Compare mode** | Put two photos side by side, then keep one, keep both or delete both |
| **Sort into folders** | Name up to three folders (for example Family / Friends / Trips) and press `1`, `2` or `3`, or drag a photo onto one |
| **Photos and videos** | Includes HEIC (read-only decoding) |

## Privacy

Your photos are read from the folder you choose and **never leave your computer**.

- The app listens only on `127.0.0.1` (your own machine).
- The look-alike model runs locally; it is not downloaded or called at runtime.
- Nothing is deleted for good: "deleted" photos go to a trash folder you can restore from.

## Install

> Windows 10/11. Needs **Google Chrome** or **Microsoft Edge** installed (the app opens in an app-style window).

1. Download `SwipeSorter-Setup-v1.0.1.exe` from the [Releases page](https://github.com/trueartisan/swipe-sorter/releases/latest).
2. Run it. Windows SmartScreen may warn about an unknown publisher because the installer is not code-signed. Choose **More info → Run anyway**.
3. Open Swipe Sorter and pick your photo folder.

The first launch fingerprints your photos in the background (a few minutes per thousand photos on a typical laptop). Look-alikes are linked the next time you open the app.

## Run from source

Use **Python 3.12** (some dependencies, such as `onnxruntime`, may not support the newest Python versions yet).

```
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```

Put the DINOv2-small ONNX file at `models\model.onnx` (see `THIRD_PARTY_NOTICES.md`), then run `run_app.bat`. Without the model, the app still works and simply turns the look-alike finder off, saying so in the header.

## Build the installer

Install [Inno Setup 6](https://jrsoftware.org/isinfo.php), then run `run_build.bat`. The installer is written to `dist_installer\`.

## Known limitations

- Windows only. Tested on one machine so far.
- Unsigned installer (SmartScreen warning).
- Raw `.nef` files are not listed.
- Videos are listed but not transcoded or thumbnailed.

## License

MIT, see [`LICENSE`](LICENSE). Third-party components and their licences: [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).

<div align="center">

Made by [trueartisan](https://github.com/trueartisan)

</div>
