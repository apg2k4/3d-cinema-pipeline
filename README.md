# 🎬 3D Cinema Batch Pipeline (2D-to-3D + VAR-IMAX + 4K MV-HEVC + 4KMAX)

An automated, GPU-accelerated Windows watch-folder pipeline for generating reference-grade **10-bit Full-SBS 3D MKV** files — in either **`3840×H` (1080p per eye)** for 4K 3D projectors & media players (CoreELEC / Kodi) or **`7680×H` (`4kmax`, true 4K per eye)** for VR headsets and 8K displays.

The pipeline inspects every incoming file and routes it through one of two specialized engines automatically:

1. **2D-to-3D AI Conversion (`iw3`):** Combines Vulkan `libplacebo` HDR10 / Dolby Vision tonemapping + NVENC 10-bit pre-processing with [nunif / iw3](https://github.com/nagadomi/nunif) (`Any_V3_Mono_01` or `VDA_L`, symmetric `row_flow_v3`) and an in-memory PyTorch GPU hook for **Variable Aspect Ratio (VAR / IMAX)** movies.
2. **Native 4K MV-HEVC Direct Conversion:** Automatically detects stereoscopic Multiview HEVC streams (including **Dolby Vision Profile 20 / `IPT-PQ-C2`** and **48 fps HFR**), reads `source_max_pq` directly from the Dolby Vision RPU, applies a **32-bit linear-light Vulkan exposure shader** (scaling 48/108-nit cinema masters cleanly to 203-nit BT.709 reference with smooth highlight roll-off and `0.00°` hue shift), and renders both native eyes directly to Full-SBS without AI depth estimation.

---

## ✨ Key Features

- **Smart-Crop 3.0 & VAR-IMAX Radar:** Scans 24 timestamps across the movie to distinguish constant letterbox (`2.39:1`), classic `4:3` pillarbox (`1.33:1`), variable `16:9 ↔ 2.39:1` IMAX (e.g., *The Dark Knight*, *Interstellar*), and `1.43:1` IMAX-GT containers (automatically centering `16:9` extractions on the true `2.39:1` scope optical axis).
- **Dynamic Per-Frame VAR GPU Hook:** Neutralizes black-bar depth hallucinations in RAM before `iw3` EMA min-max normalization and stereo warping — preserving 100% 3D depth contrast in `2.39:1` scenes while keeping `16:9` IMAX scenes completely uncut.
- **Dual-4K `4kmax` Mode (`7680×2160`):** Optional per-file tag (`4kmax`) or global config switch (`default_4kmax`) that outputs full `3840×2160` resolution per eye (`7680` total width) with automatic VRAM batch protection and resolution-scaled 3D subtitles.
- **Automated 3D Pop-Out Softsubs:** Extracts forced subtitle tracks (`SRT`, `ASS`, MP4 `mov_text`, or Blu-ray `PGS`/`VobSub` via offline Subtitle Edit `nOCR` with timeout watchdog) and builds stereoscopically shifted Full-SBS `.ass` tracks (`ScaleX=50` aspect compensation + subtle 3D pop-out parallax).
- **2D-Passthrough Projector Headers:** Writes doubled `display-height` metadata, strips residual HEVC 3D/HDR SEI NALUs (`filter_units=remove_types=39|40`) & Matroska `stereo-mode` flags, and removes filename triggers (`3D`, `SBS`, `MVC`) so players like CoreELEC output crisp `3840×2160p` 2D while your projector handles SBS splitting (avoiding legacy 1080p Frame-Packing downshifts).
- **Interactive Setup Wizard & Crash-Safe Queue:** Includes `--setup` and `--check` CLI modes, JSON state tracking for instant resume after interruptions, next-movie prefetching, and atomic `.part` background transfers to NAS/storage.

---

## 🛠️ Prerequisites

### Hardware Requirements
- **OS:** Windows 10 / 11 (64-bit)
- **GPU:** NVIDIA GeForce RTX GPU (RTX 20 / 30 / 40 / 50 series) with up-to-date drivers (Vulkan + 10-bit `hevc_nvenc` support)
  - *12 GB+ VRAM* recommended for default `batch_size: 4` at depth resolution `518`
  - *8–10 GB VRAM* supported by setting `batch_size: 2` in `config.json`
- **Storage:** Fast local NVMe/SSD recommended for `work_dir` and `output_dir` (40–80 GB free scratch space)

---

## 🚀 Step-by-Step Installation Guide

### Step 1: Install External Tools

1. **nunif / iw3 (Windows Portable Package)**
   - Download and install the latest Windows package from **[nagadomi/nunif Releases](https://github.com/nagadomi/nunif/releases)** (e.g., extract to `C:\AI3D\nunif-windows`).
   - Run its included `update.bat` / `install.bat` once so the embedded Python + CUDA PyTorch environment is initialized.
   - *Note:* You do **not** need to install a separate system Python — this pipeline uses `nunif`'s embedded `python.exe`.

2. **FFmpeg (Full / GPL Build, v7.1+ or v8+)**
   - Download `ffmpeg-release-full.7z` (or `ffmpeg-git-full.7z`) from **[gyan.dev FFmpeg Builds](https://www.gyan.dev/ffmpeg/builds/)**.
   - *(Important: Use the **Full** build, not Essentials — `libplacebo` Vulkan tonemapping and native MV-HEVC `vpos:left`/`vpos:right` decoding require the full build!)*
   - Extract `ffmpeg.exe` and `ffprobe.exe` to e.g. `C:\AI3D\ffmpeg\`.

3. **MKVToolNix**
   - Download and install **[MKVToolNix (64-bit Windows installer)](https://mkvtoolnix.download/)** to its default folder (`C:\Program Files\MKVToolNix`).

4. **Subtitle Edit Portable *(Optional — Auto-Downloaded)***
   - Leave `auto_download_subtitle_edit: true` during setup and the pipeline will automatically download Subtitle Edit Portable (`nOCR` engine included) on first start.

---

### Step 2: Clone or Download This Repository

Open **PowerShell** and clone the repository (or download and extract the ZIP):

```powershell
git clone https://github.com/apg2k4/3d-cinema-pipeline.git
cd 3d-cinema-pipeline
```

> **PowerShell Tip for Unattended Batch Runs:** Right-click the PowerShell window title bar $\rightarrow$ **Properties** $\rightarrow$ **Options** $\rightarrow$ uncheck **QuickEdit Mode**. Otherwise, accidentally clicking inside the terminal window will pause running FFmpeg/PyTorch jobs until you press `ESC`.

---

### Step 3: Configure Paths (Interactive Wizard)

Run the interactive `--setup` wizard using `nunif`'s embedded `python.exe`:

```powershell
& "C:\AI3D\nunif-windows\python\python.exe" cinema3d_pipeline.py --setup
```

The wizard will:
- Auto-detect your GPU VRAM, FFmpeg, FFprobe, MKVToolNix, and `nunif` paths.
- Create your 4 pipeline folders (`watch_dir`, `final_dir`, `work_dir`, `output_dir`) — or let you map custom NAS shares (e.g., `\\192.168.1.210\3d\2render`) and local NVMe drives.
- Let you choose your CRF quality, batch size, default `4kmax` preference, and forced subtitle languages (`eng`, `ger`+`eng`, or custom ISO codes).
- Write a validated `config.json` file.

*(Alternatively, copy `config.example.json` to `config.json` and edit paths manually.)*

---

### Step 4: Run the Pre-Flight Check

Verify that FFmpeg (`libplacebo` + `hevc_nvenc`), Vulkan, MKVToolNix, and PyTorch CUDA (`iw3`) are all detected properly:

```powershell
& "C:\AI3D\nunif-windows\python\python.exe" cinema3d_pipeline.py --check
```

Every required check should report `[OK]`.

---

### Step 5: Start the Watch-Folder Pipeline

```powershell
& "C:\AI3D\nunif-windows\python\python.exe" cinema3d_pipeline.py
```

Drop any `.mkv`, `.mp4`, `.mov`, or `.m4v` movie into your **`watch_dir`**. The pipeline will wait until file copying finishes, move the source file to `work_dir`, process Steps `[1/4]` through `[4/4]`, and transfer the completed `3FX.mkv` to `final_dir` in the background while immediately starting the next movie. Press `CTRL+C` anytime to stop cleanly.

---

## 🏷️ Optional Filename Control Tags

You can customize how individual movies are processed simply by adding keywords (separated by spaces, dots, or hyphens) to the filename **before** dropping it into `watch_dir`. All control tags (plus `3D`/`SBS`/`MVC` player triggers) are automatically stripped from the final output filename and MKV title.

| Tag | Effect |
| :--- | :--- |
| *(none)* | **Default:** Smart-Crop 3.0 + VAR-IMAX Radar, `Any_V3_Mono_01` (`Res 518`, `Div 1.5`), 10-bit `CRF 14`, `3840×H` Full-SBS. Native MV-HEVC 3D streams (including 48 fps HFR) are auto-detected! |
| `4kmax` | **Dual-4K Full-SBS (`7680×H`, `3840×2160` per eye):** Preserves/outputs full 4K resolution per eye with automatic VRAM batch protection and 2× scaled 3D subtitles *(for VR headsets, PC, & 8K TVs)*. |
| `var` | **Variable Aspect Ratio (IMAX):** Forces full-frame `16:9` protection and enables the per-frame GPU bar-masking hook in `iw3` (ideal for *The Dark Knight*, *Interstellar*, *Oppenheimer*, *First Man*). |
| `imax` | **Constant 4:3 / Pillarbox:** Preserves narrow `4:3` / `1.43:1` framing (e.g., *Zack Snyder's Justice League*) — renders bar-free 3D first and applies clean `16:9` pillarbox padding afterward. |
| `nocrop` | **Disable Auto-Crop:** Keeps the original frame dimensions untouched without black-bar cropping. |
| `mvhevc` | **Force Native MV-HEVC Mode:** Explicitly forces direct stereoscopic MV-HEVC conversion (skipping `iw3`). Usually unnecessary because `Multiview` HEVC profiles are detected automatically. |
| `vda` | **Temporal Video Depth Model (`VDA_L`):** Switches from `Any_V3_Mono_01` to *Video-Depth-Anything-Large* (`Res 448`, `Batch 2`) for maximum temporal depth stability on handheld/shaky live-action footage *(auto-downloads ~1.35 GB checkpoint on first use)*. |
| `animation` | **Animation Boost:** Increases stereo divergence (default `1.6`) for CGI/animated films. |
| `grain` | **Heavy Film-Grain Denoise:** Applies gentle post-scale `hqdn3d` denoising for heavily grained 16mm/35mm sources. |

**Example filenames:**
- `Dune.Part.Two.2024.2160p.UHD.BluRay.Remux.mkv` $\rightarrow$ Auto-cropped `2.39:1` DoVi tonemap + `Any_V3_Mono_01` $\rightarrow$ `Dune.Part.Two.2024.2160p.UHD.BluRay.Remux 3FX.mkv`
- `The.Dark.Knight.2008.2160p.Remux var vda.mkv` $\rightarrow$ Uncut `16:9 ↔ 2.40:1` VAR masking + temporal `VDA_L` $\rightarrow$ `The.Dark.Knight.2008.2160p.Remux 3FX.mkv`
- `Avatar.2009.3D.2160p.DV.HFR.MV-HEVC 4kmax.mp4` $\rightarrow$ Direct 48 fps HFR DoVi P20 linear shader @ `7680×2024` Dual-4K $\rightarrow$ `Avatar.2009.2160p.DV.HFR 3FX.mkv`

---

## ⚙️ Configuration Reference (`config.json`)

```json
{
  "paths": {
    "watch_dir": "D:\\3D_Pipeline\\input",
    "final_dir": "D:\\3D_Pipeline\\finished",
    "work_dir": "C:\\3D_Pipeline\\work",
    "output_dir": "D:\\3D_Pipeline\\staging"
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
    "divergence": "1.5",
    "animation_divergence": "1.6",
    "depth_model": "Any_V3_Mono_01",
    "resolution": "518",
    "batch_size": "4",
    "max_workers": "4",
    "vda_resolution": "448",
    "vda_batch_size": "2",
    "default_4kmax": false
  },
  "subtitles": [
    {
      "iso_codes": ["de", "deu", "ger"],
      "mkv_lang": "ger",
      "title": "Deutsch Forced"
    },
    {
      "iso_codes": ["en", "eng"],
      "mkv_lang": "eng",
      "title": "English Forced"
    }
  ]
}
```

---

## 📽️ Playback Guide (Projectors, CoreELEC & VR)

### 1. CoreELEC / Kodi $\rightarrow$ 4K DLP 3D Projector (Standard `3840×H` Mode)
Standard output files (`3840×H` pixels, `3840×2H` MKV display aspect ratio) are engineered for **4K 2D-passthrough**:
- **CoreELEC Whitelist:** Enable `3840x2160p` refresh rates (`23.98`, `24`, `50`, `59.94`, `60 Hz`) in Kodi's Whitelist and leave `1920x1080p` unchecked so `3840×1080` SBS files always output as full `3840×2160p`.
- **Video Range:** Leave Kodi's *"Use limited colour range (16–235)"* **OFF** on Amlogic hardware (YCbCr is already output at hardware video levels). If using a Dolby VS10 build (e.g., `p3i`), set VS10 for SDR to **`SDR`** or **`Off`** (not DV/HDR).
- **Projector 3D Switch:** Keep Kodi in normal 2D playback mode and switch your projector directly to **3D Side-by-Side (SBS)**. Disable digital keystone/screen-fit on the projector if possible to preserve 1:1 pixel alignment across left and right eyes.
- *Note:* Hardware media boxes (Amlogic S922X-J, Shield TV, etc.) max out at `3840`/`4096` horizontal decoding width — do **not** use `4kmax` (`7680` width) for standalone TV boxes.

### 2. VR Headsets (Meta Quest 3, Apple Vision Pro, PCVR) & 8K TVs
- Both standard Full-SBS (`3840×H`) and **`4kmax` Dual-4K Full-SBS (`7680×H`, HEVC Main 10 Level 6.0/6.1)** play natively in VR players such as **4XVR**, **Skybox VR**, **Moon VR**, and **Virtual Desktop / DeoVR** — simply select **Full Side-by-Side (100% / 1:1)** aspect mode if not auto-detected.

---

## ☕ Support

If this pipeline saved you time or helped upgrade your 3D home theater or VR setup, you can support the project with a coffee:

[![ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/apg2k4)

---

## ⚖️ Disclaimer & License

This project is intended solely for processing personal, legally owned media backups. It does not include or distribute any copyrighted media, third-party binaries, or AI model weights. Licensed under the [MIT License](LICENSE).