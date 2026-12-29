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
- **4K Half-SBS `4khsbs` Mode (`3840×2160`):** Optional per-file tag (`4khsbs`) or global config switch (`default_4khsbs`) tailored for **AR glasses & 4K 3D TVs**. Runs clean bar-free 3D depth inference on cropped Scope/pillarbox content first, then restores exact `16:9` framing (`1920×2160` per eye → `3840×2160` Half-SBS) for crisp vertical supersampling, full vertical 4:2:0 chroma, and zero aspect-ratio stretching on 1080p-per-eye AR panels — while staying 100% compatible with standard `HEVC Main 10@L5.1@High` (`maxrate 60M`, `p5`/`qres`, `stereo-mode=1`).
- **Dual-4K `4kmax` Mode (`7680×2160`):** Optional per-file tag (`4kmax`) or global config switch (`default_4kmax`) that outputs full `3840×2160` resolution per eye (`7680` total width) with native `1:1` VR square-pixel geometry, `p5` 8K speed optimization, decoder-safe VBV limits (`maxrate 80M`), VRAM-aware batch scaling (12 GB / 16 GB / 24+ GB GPUs), and resolution-aware 3D subtitles.
- **Single-Pass File Size Target (Target-Bitrate VBR):** Optional `max_size_gb` and duration-tiered `max_size_gb_short` (e.g., `~40 GB` up to 2 hours, `~50 GB` over 2 hours). Measures audio/subtitle tracks *before* Step 2 and encodes in **Target-Bitrate VBR** (`-rc vbr -b:v TARGET -maxrate TARGET*1.35`, without `-cq`) — reliably filling to ~97–99% of your target size in a **single pass** with well-fed dark scenes (no shadow starvation/banding) and +35% burst headroom for complex action scenes. Leaving `max_size_gb: 0` uses AQ-assisted Capped-CQ VBR (`final_crf` / `final_crf_4khsbs` / `final_crf_4kmax`).
- **Automated 3D Pop-Out Softsubs (SE 4 & SE 5.5+ `seconv`):** Single-pass `mkvextract` + automatic detection of both **Subtitle Edit 4** (`/convert`) and **Subtitle Edit 5 CLI** (`seconv`) for offline `nOCR` of Blu-ray `PGS`/`VobSub` tracks (with process timeout watchdog), generating stereoscopically shifted `.ass` tracks (`ScaleX=50` for projectors & `4khsbs`, `ScaleX=100` for `4kmax` VR).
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
```

> **PowerShell Tip for Unattended Batch Runs:** Right-click the PowerShell window title bar → **Properties** → **Options** → uncheck **QuickEdit Mode**. Otherwise, accidentally clicking inside the terminal window will pause running FFmpeg/PyTorch jobs until you press `ESC`.

---

### Step 3: Configure Paths (Interactive Wizard)

Run the interactive `--setup` wizard using `nunif`'s embedded `python.exe`:

```powershell
& "C:\AI3D\nunif-windows\python\python.exe" cinema3d_pipeline.py --setup
```

The wizard will:
- Auto-detect your GPU VRAM, FFmpeg, FFprobe, MKVToolNix, and `nunif` paths.
- Create your 4 pipeline folders (`watch_dir`, `final_dir`, `work_dir`, `output_dir`) — or let you map custom NAS shares and local NVMe drives.
- Let you configure CRF quality (`final_crf`, `final_crf_4khsbs`, `final_crf_4kmax`), optional file size targets (`max_size_gb` / `max_size_gb_short`), batch size, your default 3D output format (`1080p Full-SBS`, `4khsbs`, or `4kmax`), and forced subtitle languages (`eng`, `ger`+`eng`, or custom ISO codes).
- Write a validated `config.json` file.

*(Alternatively, copy `config.example.json` to `config.json` and edit paths manually.)*

---

### Step 4: Run the Pre-Flight Check

Verify that FFmpeg (`libplacebo` + `hevc_nvenc`), Vulkan, MKVToolNix, Subtitle Edit / `seconv`, and PyTorch CUDA (`iw3`) are all detected properly:

```powershell
& "C:\AI3D\nunif-windows\python\python.exe" cinema3d_pipeline.py --check
```

Every required check should report `[OK]`.

---

### Step 5: Start the Watch-Folder Pipeline

```powershell
& "C:\AI3D\nunif-windows\python\python.exe" cinema3d_pipeline.py
```

Drop any `.mkv`, `.mp4`, `.mov`, or `.m4v` movie into your **`watch_dir`**. The pipeline will wait until file copying finishes, move the source file to `work_dir`, process Steps `[1/4]` through `[4/4]`, and transfer the completed MKV to `final_dir` in the background while immediately starting the next movie. Press `CTRL+C` anytime to stop cleanly.

---

## 🏷️ Optional Filename Control Tags

You can customize how individual movies are processed simply by adding keywords (separated by spaces, dots, or hyphens) to the filename **before** dropping it into `watch_dir`. All control tags (plus `3D`/`SBS`/`HSBS`/`MVC` player triggers) are automatically stripped from the final output filename and MKV title.

| Tag | Effect |
| :--- | :--- |
| *(none)* | **Default:** Smart-Crop 3.0 + VAR-IMAX Radar, `Any_V3_Mono_01` (`Res 518`, `Div 1.5`), 10-bit `CRF 14` VBR+AQ, `3840×H` Full-SBS (or your configured default format). Native MV-HEVC 3D streams (including 48 fps HFR) are auto-detected! |
| `4khsbs` | **4K Half-SBS (`3840×2160`, `1920×2160` per eye):** Bar-free cropped 3D inference + automatic `16:9` padding (`HEVC Main 10@L5.1@High`, `CRF 16`, `p5`/`qres`, `60 Mbps` VBV cap, `stereo-mode=1`, `ScaleX=50` 3D subtitles) *(ideal for AR glasses & 4K 3D TVs)*. |
| `4kmax` | **Dual-4K Full-SBS (`7680×H`, `3840×2160` per eye):** Outputs full 4K resolution per eye (`1:1` square-pixel VR geometry, `CRF 17`, `p5` 8K preset, `80 Mbps` decoder-safe VBV cap, VRAM-aware batch scaling, and `ScaleX=100` 3D subtitles) *(for VR headsets, PC, & 8K TVs)*. |
| `var` | **Variable Aspect Ratio (IMAX):** Forces full-frame `16:9` protection and enables the per-frame GPU bar-masking hook in `iw3` (ideal for *The Dark Knight*, *Interstellar*, *Oppenheimer*, *First Man*). |
| `imax` | **Constant 4:3 / Pillarbox:** Preserves narrow `4:3` / `1.43:1` framing (e.g., *Zack Snyder's Justice League*) — renders bar-free 3D first and applies clean `16:9` pillarbox padding afterward. |
| `nocrop` | **Disable Auto-Crop:** Keeps the original frame dimensions untouched without black-bar cropping. |
| `mvhevc` | **Force Native MV-HEVC Mode:** Explicitly forces direct stereoscopic MV-HEVC conversion (skipping `iw3`). Usually unnecessary because `Multiview` HEVC profiles are detected automatically. |
| `vda` | **Temporal Video Depth Model (`VDA_L`):** Switches from `Any_V3_Mono_01` to *Video-Depth-Anything-Large* (`Res 448`, `Batch 2`) for maximum temporal depth stability on handheld/shaky live-action footage *(auto-downloads ~1.35 GB checkpoint on first use)*. |
| `vdam` | **Metric Temporal Video Depth Model (`VDA_Metric_L`):** Switches to *Metric-Video-Depth-Anything-Large* (`Res 448`, `Batch 2`) for natural metric 3D scene volume with temporal consistency *(auto-downloads ~1.35 GB checkpoint on first use)*. |
| `animation` | **Animation Boost:** Increases stereo divergence (default `1.6`) for CGI/animated films. |
| `grain` | **Heavy Film-Grain Denoise:** Applies gentle post-scale `hqdn3d` denoising for heavily grained 16mm/35mm sources. |

**Example filenames:**
- `Dune.Part.Two.2024.2160p.UHD.BluRay.Remux.mkv` → Auto-cropped `2.39:1` DoVi tonemap + `Any_V3_Mono_01` → `Dune.Part.Two.2024.2160p.UHD.BluRay.Remux 3FX.mkv`
- `Dune.Part.Two.2024.2160p.Remux 4khsbs.mkv` → Cropped Scope 3D inference + `16:9`-padded `3840×2160` 4K Half-SBS (`HEVC L5.1`, `stereo-mode=1`) for AR glasses → `Dune.Part.Two.2024.2160p.Remux 3FX.mkv`
- `The.Dark.Knight.2008.2160p.Remux var vda.mkv` → Uncut `16:9 ↔ 2.40:1` VAR masking + temporal `VDA_L` → `The.Dark.Knight.2008.2160p.Remux 3FX.mkv`
- `Avatar.2009.3D.2160p.DV.HFR.MV-HEVC 4kmax.mp4` → Direct 48 fps HFR DoVi P20 linear shader @ `7680×2160` Dual-4K → `Avatar.2009.2160p.DV.HFR 3FX.mkv`

---

## ⚙️ Configuration Reference (`config.json`)

```json
{
  "paths": {
    "watch_dir": "C:\\3D_Pipeline\\input",
    "final_dir": "C:\\3D_Pipeline\\output_final",
    "work_dir": "C:\\3D_Pipeline\\work",
    "output_dir": "C:\\3D_Pipeline\\staging"
  },
  "tools": {
    "python_bin": "C:\\AI3D\\nunif-windows\\python\\python.exe",
    "nunif_dir": "C:\\AI3D\\nunif-windows\\nunif",
    "ffmpeg_bin": "C:\\AI3D\\ffmpeg\\ffmpeg.exe",
    "ffprobe_bin": "C:\\AI3D\\ffmpeg\\ffprobe.exe",
    "mkvmerge_bin": "C:\\Program Files\\MKVToolNix\\mkvmerge.exe",
    "mkvextract_bin": "C:\\Program Files\\MKVToolNix\\mkvextract.exe",
    "mkvpropedit_bin": "C:\\Program Files\\MKVToolNix\\mkvpropedit.exe",
    "subtitle_edit_dir": "C:\\AI3D\\SubtitleEdit",
    "auto_download_subtitle_edit": true
  },
  "encoding": {
    "output_suffix": "3FX",
    "prep_crf": "12",
    "final_crf": "14",
    "final_crf_4khsbs": "16",
    "final_crf_4kmax": "17",
    "max_size_gb": 0,
    "max_size_gb_short": 0,
    "max_size_short_minutes": 120,
    "divergence": "1.5",
    "animation_divergence": "1.6",
    "depth_model": "Any_V3_Mono_01",
    "resolution": "518",
    "batch_size": "4",
    "max_workers": "4",
    "vda_resolution": "448",
    "vda_batch_size": "2",
    "default_4khsbs": false,
    "default_4kmax": false
  },
  "subtitles": [
    {
      "iso_codes": ["en", "eng"],
      "mkv_lang": "eng",
      "title": "English Forced"
    },
    {
      "iso_codes": ["de", "deu", "ger"],
      "mkv_lang": "ger",
      "title": "Deutsch Forced"
    }
  ]
}
```

### Optional Single-Pass File Size Target (`max_size_gb`)
- Set `"max_size_gb": 0` (default) to disable file size targets and encode purely by target quality (`final_crf` / `final_crf_4khsbs` / `final_crf_4kmax`).
- Set `"max_size_gb": 50` (and optionally `"max_size_gb_short": 40`, `"max_size_short_minutes": 120`) to target a specific output file size (e.g., `~40 GB` for movies up to 120 min, `~50 GB` for movies over 120 min).
- Audio and subtitle stream sizes are pre-calculated before rendering, and NVENC switches to **Target-Bitrate VBR (`-rc vbr -b:v TARGET -maxrate TARGET*1.35`, without `-cq`)** — reliably filling to ~97–99% of the target size in a single pass so dark scenes never starve of bitrate while still allowing +35% VBR peak headroom on complex scenes.

---

## 📽️ Playback Guide (Projectors, AR Glasses, CoreELEC & VR)

### 1. CoreELEC / Kodi → 4K DLP 3D Projector (Standard `3840×H` Full-SBS Mode)
Standard output files (`3840×H` pixels, `3840×2H` MKV display aspect ratio) are engineered for **4K 2D-passthrough**:
- **CoreELEC Whitelist:** Enable `3840x2160p` refresh rates (`23.98`, `24`, `50`, `59.94`, `60 Hz`) in Kodi's Whitelist and leave `1920x1080p` unchecked so `3840×1080` SBS files always output as full `3840×2160p`.
- **Video Range:** Leave Kodi's *"Use limited colour range (16–235)"* **OFF** on Amlogic hardware (YCbCr is already output at hardware video levels). If using a Dolby VS10 build (e.g., `p3i`), set VS10 for SDR to **`SDR`** or **`Off`** (not DV/HDR).
- **Projector 3D Switch:** Keep Kodi in normal 2D playback mode and switch your projector directly to **3D Side-by-Side (SBS)**. Disable digital keystone/screen-fit on the projector if possible to preserve 1:1 pixel alignment across left and right eyes.
- *Note:* Hardware media boxes (Amlogic S922X-J, Shield TV, etc.) max out at `3840`/`4096` horizontal decoding width — do **not** use `4kmax` (`7680` width) for standalone TV boxes.

### 2. AR Glasses (XREAL, VITURE, Rokid) & 4K 3D TVs (`4khsbs` `3840×2160` Mode)
- `4khsbs` files (`3840×2160` Half-SBS, `HEVC Main 10@L5.1@High`, `<= 60 Mbps` VBV, `stereo-mode=1`) decode in hardware on virtually any phone, tablet, handheld, or 4K TV box.
- Because the MKV header includes `stereo-mode=1` (Side-by-Side, left eye first) and exact `3840×2160` (`16:9` per eye) display geometry, players such as **SpaceWalker**, **Nebula / Beam**, **VLC**, **Nova**, and 4K 3D TVs automatically recognize Half-SBS and stretch each `1920×2160` eye cleanly to full `16:9` without vertical distortion.

### 3. VR Headsets (Meta Quest 3, Apple Vision Pro, PCVR) & 8K TVs
- Standard Full-SBS (`3840×H`), **`4khsbs` (`3840×2160` Half-SBS)**, and **`4kmax` Dual-4K Full-SBS (`7680×H`, `1:1` square pixels, HEVC Main 10 High Tier Level 6.0/6.1, `<= 80 Mbps` VBV)** all play natively in VR players such as **4XVR**, **Skybox VR**, **Moon VR**, and **Virtual Desktop / DeoVR** — for `4kmax`, select **Full Side-by-Side (100% / 32:9 / 1:1)** aspect mode if not auto-detected.

---

## ☕ Support

If this pipeline saved you time or helped upgrade your 3D home theater, AR glasses, or VR setup, you can support the project with a coffee:

[![ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/apg2k4)

---

## ⚖️ Disclaimer & License

This project is intended solely for processing personal, legally owned media backups. It does not include or distribute any copyrighted media, third-party binaries, or AI model weights. Licensed under the [MIT License](LICENSE).