# 🎬 3D Cinema Batch Pipeline (2D-to-3D + VAR-IMAX + 4K MV-HEVC + 4KHSBS + 4KMAX)

An automated, GPU-accelerated Windows watch-folder pipeline for generating reference-grade **10-bit 3D SBS MKV** files — supporting three output formats:
- **`3840×H` Full-SBS (1080p per eye)** for 4K 3D projectors & media players (CoreELEC / Kodi)
- **`3840×2160` Half-SBS (`4khsbs`, `1920×2160` per eye)** for AR glasses (XREAL, VITURE, Rokid) & 4K 3D TVs
- **`7680×H` Dual-4K Full-SBS (`4kmax`, true 4K per eye)** for VR headsets and 8K displays

The pipeline inspects every incoming file and routes it through one of two specialized engines automatically:

1. **2D-to-3D AI Conversion (`iw3`):** Combines Vulkan `libplacebo` HDR10 / Dolby Vision tonemapping (`ewa_lanczos` anti-ringing downscaling) + NVENC 10-bit pre-processing with [nunif / iw3](https://github.com/nagadomi/nunif) (`Any_V3_Mono_01`, `VDA_L`, or `VDA_Metric_L`, symmetric `row_flow_v3`, auto-detected `--hwaccel cuda` & VRAM-aware `--disable-frame-offload`), an in-memory PyTorch GPU hook for **Variable Aspect Ratio (VAR / IMAX)** movies, and an automatic **AQ + B-Pyramid VBR encoder hook** (Target-Bitrate VBR when `max_size_gb > 0`, or Capped-CQ VBR across all 1080p / `4khsbs` / `4kmax` profiles).
2. **Native 4K MV-HEVC Direct Conversion:** Automatically detects stereoscopic Multiview HEVC streams (including **Dolby Vision Profile 20 / `IPT-PQ-C2`** and **48 fps HFR**), reads `source_max_pq` directly from the Dolby Vision RPU, applies a **32-bit linear-light Vulkan exposure shader** (scaling 48/108-nit cinema masters cleanly to 203-nit BT.709 reference with smooth highlight roll-off and `0.00°` hue shift), and renders both native eyes directly to Full-SBS or Half-SBS without AI depth estimation.

---

## ✨ Key Features

- **Smart-Crop 3.0 & VAR-IMAX Radar:** Ignores static container `clap` tags (`-apply_cropping codec`) and scans 24 timestamps across the actual coded frames to distinguish constant letterbox (`2.39:1`), classic `4:3` pillarbox (`1.33:1`), variable `16:9 ↔ 2.39:1` IMAX (e.g., *The Dark Knight*, *Interstellar*), and `1.43:1` IMAX-GT containers (automatically centering `16:9` extractions on the true `2.39:1` scope optical axis).
- **Dynamic Per-Frame VAR GPU Hook:** Neutralizes black-bar depth hallucinations in VRAM before `iw3` EMA min-max normalization and stereo warping — preserving 100% 3D depth contrast in `2.39:1` scenes while keeping `16:9` IMAX scenes completely uncut.
- **4K Half-SBS `4khsbs` Mode (`3840×2160`):** Optional per-file tag (`4khsbs`) or global config switch (`default_4khsbs`) tailored for **AR glasses & 4K 3D TVs**. Runs clean bar-free 3D depth inference on cropped Scope/pillarbox content first, then restores exact `16:9` framing (`1920×2160` per eye -> `3840×2160` Half-SBS) for crisp vertical supersampling, full vertical 4:2:0 chroma, and zero aspect-ratio stretching on 1080p-per-eye AR panels — while staying 100% compatible with standard `HEVC Main 10@L5.1@High` (`maxrate 60M`, `p5`/`qres`, `stereo-mode=1`).
- **Dual-4K `4kmax` Mode (`7680×2160`):** Optional per-file tag (`4kmax`) or global config switch (`default_4kmax`) that outputs full `3840×2160` resolution per eye (`7680` total width) with native `1:1` VR square-pixel geometry, `p5` 8K speed optimization, decoder-safe VBV limits (`maxrate 80M`), VRAM-aware batch scaling (12 GB / 16 GB / 24+ GB GPUs), and resolution-aware 3D subtitles.
- **Single-Pass File Size Target (Target-Bitrate VBR):** Optional `max_size_gb` and duration-tiered `max_size_gb_short` (e.g., `~40 GB` up to 2 hours, `~50 GB` over 2 hours). Measures audio/subtitle tracks *before* Step 2 and encodes in **Target-Bitrate VBR** (`-rc vbr -b:v TARGET -maxrate TARGET*1.35`, without `-cq`) — reliably filling to ~97–99% of your target size in a **single pass** with well-fed dark scenes (no shadow starvation/banding) and +35% burst headroom for complex action scenes. Leaving `max_size_gb: 0` uses AQ-assisted Capped-CQ VBR (`final_crf` / `final_crf_4khsbs` / `final_crf_4kmax`).
- **Automated 3D Pop-Out Softsubs (SE 4 & SE 5.5 `seconv`):** Single-pass `mkvextract` + automatic detection of both **Subtitle Edit 4** (`/convert`) and **Subtitle Edit 5 CLI** (`seconv`) for offline `nOCR` of Blu-ray `PGS`/`VobSub` tracks (with process timeout watchdog), generating stereoscopically shifted `.ass` tracks (`ScaleX=50` for projectors & `4khsbs`, `ScaleX=100` for `4kmax` VR).
- **Display-Matched MKV Headers:** Strips residual HEVC 3D/HDR SEI NALUs (`filter_units=remove_types=39|40`), writes `3840×2H` display geometry & strips `stereo-mode` for 2D-passthrough projectors (standard mode), writes native `w×h` & `stereo-mode=1` for `4khsbs` AR glasses/4K TVs, and removes filename triggers (`3D`, `SBS`, `HSBS`, `MVC`).
- **Interactive Setup Wizard & Crash-Safe Queue:** Includes `--setup` and `--check` CLI modes, JSON state tracking for instant resume after interruptions, next-movie prefetching, and atomic `.part` background transfers to NAS/storage.

---

## 🛠️ Prerequisites

### Hardware Requirements
- **OS:** Windows 10 / 11 (64-bit)
- **GPU:** NVIDIA GeForce RTX GPU (RTX 20 / 30 / 40 / 50 series) with up-to-date drivers (Vulkan + 10-bit `hevc_nvenc` support)
  - *12 GB+ VRAM* recommended for default `batch_size: 4` at depth resolution `518` (16 GB+ GPUs automatically unlock VRAM frame-buffer retention in 1080p mode; 24 GB+ GPUs unlock higher batch sizes & VRAM retention in `4khsbs` / `4kmax` modes)
  - *8–10 GB VRAM* supported by setting `batch_size: 2` in `config.json`
- **Storage:** Fast local NVMe/SSD recommended for `work_dir` and `output_dir` (40–100 GB free scratch space)

---

## 🚀 Step-by-Step Installation Guide

### Step 1: Install External Tools

1. **nunif / iw3 (Windows Portable Package)**
   - Download and install the latest Windows package from **[nagadomi/nunif Releases](https://github.com/nagadomi/nunif/releases)** (e.g., extract to `C:\AI3D\nunif-windows`).
   - Run its included `update.bat` / `install.bat` once so the embedded Python + CUDA PyTorch environment is initialized (and up to date for `iw3 --hwaccel cuda` and `--disable-frame-offload`).
   - *Note:* You do **not** need to install a separate system Python — this pipeline uses `nunif`'s embedded `python.exe`.

2. **FFmpeg (Full / GPL Build, v7.1+ / v8+)**
   - Download `ffmpeg-release-full.7z` (or `ffmpeg-git-full.7z`) from **[gyan.dev FFmpeg Builds](https://www.gyan.dev/ffmpeg/builds/)**.
   - *(Important: Use the **Full** build, not Essentials — `libplacebo` Vulkan tonemapping and native MV-HEVC `vpos:left`/`vpos:right` decoding require the full build!)*
   - Extract `ffmpeg.exe` and `ffprobe.exe` to e.g. `C:\AI3D\ffmpeg\`.

3. **MKVToolNix (v102+ recommended)**
   - Download and install **[MKVToolNix (64-bit Windows installer)](https://mkvtoolnix.download/)** to its default folder (`C:\Program Files\MKVToolNix`).

4. **Subtitle Edit 4 Portable or Subtitle Edit 5.5+ CLI (`seconv`) *(Optional — Auto-Downloaded)***
   - Leave `auto_download_subtitle_edit: true` during setup and the pipeline will automatically download **Subtitle Edit 4.0.7 Portable** (`nOCR` engine + `Latin.nocr` included) on first start.
   - *Want Subtitle Edit 5.5+ improved `nOCR`?* Download standalone **`SeConv-Windows-x64.zip`** from **[SubtitleEdit/subtitleedit Releases](https://github.com/SubtitleEdit/subtitleedit/releases)** and extract `seconv.exe` (plus `Latin.nocr`) into your configured `subtitle_edit_dir`. The pipeline detects and prefers `seconv.exe` automatically.

---

### Step 2: Clone or Download This Repository

Open **PowerShell** and clone the repository (or download and extract the ZIP):

```powershell
git clone https://github.com/apg2k4/3d-cinema-pipeline.git
cd 3d-cinema-pipeline