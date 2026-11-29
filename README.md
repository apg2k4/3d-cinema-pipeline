# 3D Cinema Batch Pipeline (2D-to-3D + VAR-IMAX + 4K MV-HEVC)

An automated, GPU-accelerated Windows batch pipeline for generating high-bitrate **10-bit Full-SBS (`3840xH`) 3D MKV** files optimized for 4K 3D projectors (via 2D-passthrough players such as CoreELEC/Kodi) and standalone VR headsets (such as Meta Quest 3 via 4XVR).

It supports two distinct pipelines automatically:
1. **2D-to-3D AI Conversion:** Uses Vulkan `libplacebo` HDR/Dolby Vision tonemapping + [nunif / iw3](https://github.com/nagadomi/nunif) (`Any_V3_Mono_01` or `VDA_L`, `row_flow_v3`) with an in-memory PyTorch GPU hook for **Variable Aspect Ratio (VAR / IMAX)** movies.
2. **Native 4K MV-HEVC Direct Conversion:** Detects stereoscopic MV-HEVC streams (including Dolby Vision Profile 20 / `IPT-PQ-C2`), reads the RPU `source_max_pq` metadata, applies a 32-bit linear Vulkan exposure shader (scaling 48-nit cinema masters cleanly to 203-nit BT.709 reference with highlight roll-off), and renders both eyes directly to Full-SBS without AI depth estimation.

---

## Key Features

- **Smart-Crop 3.0 & VAR-IMAX Radar:** Scans 24 points across the movie to detect constant letterbox, 4:3 pillarbox, variable 16:9 IMAX (VAR), and 1.43:1 IMAX-GT containers (centering 16:9 crops around true 2.39:1 scope frames).
- **Per-Frame VAR Masking Hook:** Dynamically neutralizes black bars inside `iw3` depth maps before EMA normalization and stereo warping so aspect ratio shifts never distort 3D depth or bleed across bar edges.
- **Automated 3D Softsub Generation:** Extracts forced subtitle tracks (SRT, ASS, MP4 `mov_text`, or Blu-ray PGS/VobSub via Subtitle Edit `nOCR`) and converts them into properly scaled Full-SBS `.ass` subtitles with subtle 3D pop-out parallax.
- **CoreELEC / 4K Projector Passthrough Headers:** Sets doubled `display-height`, strips residual HEVC SEI/stereo metadata (`filter_units=remove_types=39|40` & `--delete stereo-mode`), and cleans filename triggers (`3D`, `SBS`, `MVC`) so players output full 4K 2D while the projector handles SBS splitting.
- **Crash-Safe Resume & Background Transfers:** Tracks job state in JSON, resumes after interruptions without re-rendering, and moves finished files to final storage in a background thread using atomic `.part` writes.

---

## Prerequisites

### Hardware
- **OS:** Windows 10 / 11 (64-bit)
- **GPU:** NVIDIA RTX GPU with Vulkan + NVENC 10-bit HEVC support (12 GB+ VRAM recommended for `batch_size: 4` at resolution `518`; use `batch_size: 2` on 8–10 GB GPUs)
- **Storage:** Fast local NVMe/SSD for `work_dir` and `output_dir`

### Required Software
1. **[nunif / iw3 (Windows Package)](https://github.com/nagadomi/nunif):** Includes the embedded Python + CUDA PyTorch environment used to run both `iw3` and this script.
2. **[FFmpeg (Full/GPL Build, 7.1+ / 8+)](https://www.gyan.dev/ffmpeg/builds/):** Must include `libplacebo` (Vulkan), `hevc_nvenc`, and native MV-HEVC (`vpos:left` / `vpos:right`) support.
3. **[MKVToolNix](https://mkvtoolnix.download/):** Provides `mkvmerge`, `mkvextract`, and `mkvpropedit`.
4. **Subtitle Edit Portable (Optional / Auto-Downloaded):** Used for offline `nOCR` on image-based PGS/VobSub forced subtitles. Downloaded automatically if `auto_download_subtitle_edit` is enabled.

---

## Setup & Installation

1. Clone this repository:
   ```powershell
   git clone [https://github.com/](https://github.com/)apg2k4/3d-cinema-pipeline.git
   cd 3d-cinema-pipeline
   ```
2. Copy `config.example.json` to `config.json`:
   ```powershell
   Copy-Item config.example.json config.json
   ```
3. Edit `config.json` and update all local paths (`watch_dir`, `final_dir`, `work_dir`, `output_dir`, and tool binaries) as well as your preferred subtitle languages.
4. Run the built-in prerequisite check using your `nunif` Python binary:
   ```powershell
   & "C:\AI3D\nunif-windows\python\python.exe" cinema3d_pipeline.py --check
   ```
   All required items should report `[OK]`.

---

## Usage

Start the watch-folder daemon:
```powershell
& "C:\AI3D\nunif-windows\python\python.exe" cinema3d_pipeline.py
```

Drop any `.mkv`, `.mp4`, `.mov`, or `.m4v` file into `watch_dir`. The pipeline automatically stages the file locally, processes it, muxes lossless audio/chapters/3D subtitles, sets display geometry headers, and moves the finished `3FX.mkv` to `final_dir`.

### Optional Filename Control Tags

Add any of these keywords (separated by spaces or dots) to an input filename before placing it in `watch_dir`. All tags are automatically stripped from the final filename and MKV title:

| Tag | Effect |
| :--- | :--- |
| *(none)* | Default: Auto-Crop + VAR-IMAX Radar, `Any_V3_Mono_01`, Res `518`, Div `1.5`, CRF `14` (MV-HEVC sources auto-detected) |
| `var` | Force Variable Aspect Ratio (IMAX) mode with full-frame protection and per-frame GPU bar masking |
| `nocrop` | Disable automatic cropping completely |
| `imax` | Force constant 4:3 / pillarbox preservation |
| `mvhevc` | Force native stereoscopic MV-HEVC direct conversion (skipping AI depth) |
| `vda` | Use `Video-Depth-Anything-Large` (`VDA_L`, auto-downloads ~1.35 GB checkpoint on first use) |
| `animation` | Increase stereo divergence (default `1.6`) for CGI/animated movies |
| `grain` | Apply light post-scale `hqdn3d` denoising for heavily grained 1080p/35mm sources |

---

## Playback Notes (CoreELEC & VR)

- **CoreELEC / Kodi -> 4K 3D Projector:** Output is designed as 2D-passthrough (`3840x2160p` signal containing two full-width eyes side-by-side). Keep Kodi's stereoscopic 3D mode disabled for these files and switch your projector directly to **3D Side-by-Side (SBS)**.
- **Meta Quest 3 (4XVR):** Plays the generated Full-SBS `.mkv` files natively via hardware decoding in full 3D.

## Support

If this pipeline saved you time or helped upgrade your 3D home theater setup, you can support the project with a coffee:

[![ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/apg2k4)
---

## Disclaimer & License

This project is intended solely for processing personal, legally owned media backups. It does not include or distribute any third-party binaries or AI model weights. Licensed under the [MIT License](LICENSE).
