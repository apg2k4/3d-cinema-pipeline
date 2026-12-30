import argparse
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import zipfile

APP_BANNER = "3D CINEMA BATCH GENERATOR (2D-to-3D + VAR-IMAX + MV-HEVC + 4KHSBS + 4KMAX + HDR/DV8.1)"
VIDEO_EXTS = (".mkv", ".mp4", ".mov", ".m4v")
SE_URL = "https://github.com/SubtitleEdit/subtitleedit/releases/download/4.0.7/SE407.zip"
VDA_MODEL_URL = "https://huggingface.co/depth-anything/Video-Depth-Anything-Large/resolve/main/video_depth_anything_vitl.pth"
VDA_METRIC_MODEL_URL = "https://huggingface.co/depth-anything/Metric-Video-Depth-Anything-Large/resolve/main/metric_video_depth_anything_vitl.pth"

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG_PATH = os.path.join(SCRIPT_DIR, "config.json")


# =========================================================
# INTERACTIVE SETUP WIZARD (--setup)
# =========================================================
def _clean_user_path(raw):
    return raw.strip().strip('"').strip("'").strip()


def _same_path(p1, p2):
    return os.path.normcase(os.path.abspath(p1)) == os.path.normcase(os.path.abspath(p2))


def _parse_nonneg_float(val, default=0.0):
    if val is None or val == "":
        return float(default)
    try:
        num = float(str(val).strip().replace(",", "."))
        return num if num >= 0.0 else float(default)
    except Exception:
        return float(default)


def _find_binary(exe_name, extra_candidates=None):
    found = shutil.which(exe_name)
    if found and os.path.isfile(found):
        return os.path.abspath(found)
    for cand in (extra_candidates or []):
        if cand and os.path.isfile(cand):
            return os.path.abspath(cand)
    return ""


def _detect_gpu_vram_gb():
    try:
        import torch
        if torch.cuda.is_available():
            name = torch.cuda.get_device_name(0)
            vram = round(torch.cuda.get_device_properties(0).total_memory / (1024 ** 3), 1)
            return name, vram
    except Exception:
        pass
    return "", 0.0


def run_interactive_setup(config_path):
    print("\n" + "=" * 70)
    print(" INTERACTIVE SETUP WIZARD -> config.json")
    print("=" * 70)
    print("Tip: In Windows Explorer you can right-click any folder/file ->")
    print("     'Copy as path' and paste it directly here (quotes are stripped).\n")

    existing = {}
    if os.path.exists(config_path):
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                existing = json.load(f)
            print(f"[INFO] Loaded existing settings from {config_path} as defaults.\n")
        except Exception:
            pass

    ex_paths = existing.get("paths", {})
    ex_tools = existing.get("tools", {})
    ex_enc = existing.get("encoding", {})
    ex_subs = existing.get("subtitles", [])

    def ask_text(prompt_label, default_val=""):
        suffix = f" [{default_val}]" if default_val else ""
        ans = input(f"{prompt_label}{suffix}: ").strip()
        return ans if ans else default_val

    def ask_path(prompt_label, default_val="", must_exist_file=False, allow_empty=False):
        while True:
            suffix = f" [{default_val}]" if default_val else (" [optional - Enter to skip]" if allow_empty else "")
            raw = input(f"{prompt_label}{suffix}: ")
            val = _clean_user_path(raw) if raw.strip() else default_val
            if not val:
                if allow_empty:
                    return ""
                print("  -> Please enter a valid path.")
                continue
            val = os.path.normpath(val)
            if must_exist_file and not os.path.isfile(val):
                print(f"  -> [WARN] File not found: {val}")
                retry = input("     Keep this path anyway? [y/N]: ").strip().lower()
                if retry not in ("y", "yes"):
                    continue
            return val

    # --- STEP 1: MEDIA FOLDERS ---
    print("--- Step 1/4: Media Folders ---")
    default_base = os.path.dirname(ex_paths["watch_dir"]) if ex_paths.get("watch_dir") else os.path.join(os.path.expanduser("~"), "3D_Pipeline")
    base_dir = ask_path("Base folder for pipeline queues (creates input/finished/work/staging)", default_base)

    customize_dirs = input("Customize each of the 4 folders individually? [y/N]: ").strip().lower() in ("y", "yes")
    if customize_dirs:
        watch_dir = ask_path("  1) Watch folder (drop source movies here)", ex_paths.get("watch_dir") or os.path.join(base_dir, "input"))
        final_dir = ask_path("  2) Final output folder (completed 3D MKVs)", ex_paths.get("final_dir") or os.path.join(base_dir, "finished"))
        while _same_path(watch_dir, final_dir):
            print("  -> [ERROR] final_dir cannot be identical to watch_dir (would cause an infinite loop).")
            final_dir = ask_path("  2) Final output folder (must differ from watch folder)", os.path.join(base_dir, "finished"))
        work_dir = ask_path("  3) Local fast SSD/NVMe work folder", ex_paths.get("work_dir") or os.path.join(base_dir, "work"))
        while _same_path(work_dir, watch_dir) or _same_path(work_dir, final_dir):
            print("  -> [ERROR] work_dir must be a dedicated scratch folder.")
            work_dir = ask_path("  3) Local fast SSD/NVMe work folder", os.path.join(base_dir, "work"))
        output_dir = ask_path("  4) Local staging folder before moving to final_dir", ex_paths.get("output_dir") or os.path.join(base_dir, "staging"))
        while _same_path(output_dir, watch_dir) or _same_path(output_dir, work_dir):
            print("  -> [ERROR] output_dir cannot be identical to watch_dir or work_dir.")
            output_dir = ask_path("  4) Local staging folder", os.path.join(base_dir, "staging"))
    else:
        watch_dir = os.path.join(base_dir, "input")
        final_dir = os.path.join(base_dir, "finished")
        work_dir = os.path.join(base_dir, "work")
        output_dir = os.path.join(base_dir, "staging")
        print(f"  -> watch_dir : {watch_dir}")
        print(f"  -> final_dir : {final_dir}")
        print(f"  -> work_dir  : {work_dir}")
        print(f"  -> output_dir: {output_dir}")

    # --- STEP 2: TOOL BINARIES (AUTO-DETECT) ---
    print("\n--- Step 2/4: External Tools (Auto-Detection) ---")
    py_default = ex_tools.get("python_bin") or os.path.abspath(sys.executable)
    python_bin = ask_path("Python binary (inside nunif-windows)", py_default, must_exist_file=True)

    py_parent = os.path.dirname(os.path.dirname(python_bin))
    nunif_candidates = [
        ex_tools.get("nunif_dir", ""),
        os.path.join(py_parent, "nunif"),
        os.path.join(SCRIPT_DIR, "nunif"),
        r"C:\AI3D\nunif-windows\nunif",
    ]
    nunif_default = next((c for c in nunif_candidates if c and os.path.isdir(c)), os.path.join(py_parent, "nunif"))
    nunif_dir = ask_path("nunif repository directory", nunif_default)

    ffmpeg_default = _find_binary("ffmpeg.exe", [
        ex_tools.get("ffmpeg_bin", ""),
        os.path.join(py_parent, "ffmpeg", "ffmpeg.exe"),
        os.path.join(py_parent, "ffmpeg", "bin", "ffmpeg.exe"),
        r"C:\AI3D\ffmpeg\ffmpeg.exe",
        r"C:\ffmpeg\bin\ffmpeg.exe",
    ])
    ffmpeg_bin = ask_path("FFmpeg binary (ffmpeg.exe with libplacebo + NVENC)", ffmpeg_default, must_exist_file=True)
    ff_dir = os.path.dirname(ffmpeg_bin)

    ffprobe_sibling = os.path.join(ff_dir, "ffprobe.exe")
    ffprobe_default = _find_binary("ffprobe.exe", [ex_tools.get("ffprobe_bin", ""), ffprobe_sibling])
    ffprobe_bin = ask_path("FFprobe binary (ffprobe.exe)", ffprobe_default, must_exist_file=True)

    mkvmerge_default = _find_binary("mkvmerge.exe", [
        ex_tools.get("mkvmerge_bin", ""),
        r"C:\Program Files\MKVToolNix\mkvmerge.exe",
        r"C:\Program Files (x86)\MKVToolNix\mkvmerge.exe",
    ])
    mkvmerge_bin = ask_path("MKVToolNix mkvmerge.exe", mkvmerge_default, must_exist_file=True)

    mkv_dir = os.path.dirname(mkvmerge_bin)
    mkvextract_bin = os.path.join(mkv_dir, "mkvextract.exe")
    mkvpropedit_bin = os.path.join(mkv_dir, "mkvpropedit.exe")
    if not os.path.isfile(mkvextract_bin):
        mkvextract_bin = ask_path("MKVToolNix mkvextract.exe", ex_tools.get("mkvextract_bin", ""), must_exist_file=True)
    if not os.path.isfile(mkvpropedit_bin):
        mkvpropedit_bin = ask_path("MKVToolNix mkvpropedit.exe", ex_tools.get("mkvpropedit_bin", ""), must_exist_file=True)

    se_default = ex_tools.get("subtitle_edit_dir") or os.path.join(py_parent, "SubtitleEdit")
    se_dir = ask_path("Subtitle Edit folder (SE 4 or SE 5.5+ seconv; auto-downloaded if missing)", se_default)
    auto_dl_se = input("Auto-download Subtitle Edit 4 Portable if not present? [Y/n]: ").strip().lower() not in ("n", "no")

    dovi_default = _find_binary("dovi_tool.exe", [
        ex_tools.get("dovi_tool_bin", ""),
        os.path.join(SCRIPT_DIR, "dovi_tool.exe"),
        os.path.join(ff_dir, "dovi_tool.exe"),
        os.path.join(py_parent, "dovi_tool.exe"),
        r"C:\AI3D\dovi_tool.exe",
    ])
    dovi_tool_bin = ask_path("Optional dovi_tool.exe (for 'hdr3d' Dolby Vision Profile 8.1 retention)", dovi_default, allow_empty=True)

    hdr10p_default = _find_binary("hdr10plus_tool.exe", [
        ex_tools.get("hdr10plus_tool_bin", ""),
        os.path.join(SCRIPT_DIR, "hdr10plus_tool.exe"),
        os.path.join(ff_dir, "hdr10plus_tool.exe"),
        os.path.join(py_parent, "hdr10plus_tool.exe"),
        r"C:\AI3D\hdr10plus_tool.exe",
    ])
    hdr10plus_tool_bin = ask_path("Optional hdr10plus_tool.exe (for 'hdr3d' HDR10+ dynamic metadata retention)", hdr10p_default, allow_empty=True)

    # --- STEP 3: GPU & ENCODING DEFAULTS ---
    print("\n--- Step 3/4: GPU & Quality Settings ---")
    gpu_name, vram_gb = _detect_gpu_vram_gb()
    if gpu_name:
        rec_batch = "2" if vram_gb < 12.0 else "4"
        print(f"  [GPU] Detected {gpu_name} ({vram_gb} GB VRAM) -> recommended batch_size: {rec_batch}")
    else:
        rec_batch = ex_enc.get("batch_size", "4")

    final_crf = ask_text("Output quality CRF for 1080p Full-SBS (lower = higher quality, 12-16 recommended)", str(ex_enc.get("final_crf", "14")))
    final_crf_4khsbs = ask_text("Output quality CRF for 4khsbs (3840x2160 Half-SBS for AR glasses/4K TV, 15-17 recommended)", str(ex_enc.get("final_crf_4khsbs", "16")))
    final_crf_4kmax = ask_text("Output quality CRF for 4kmax (7680x2160 VR/8K, 16-18 recommended)", str(ex_enc.get("final_crf_4kmax", "17")))

    def_cap = str(ex_enc.get("max_size_gb", 0))
    max_size_gb = _parse_nonneg_float(
        ask_text("Optional target/max output file size in GB via Target-Bitrate VBR (0 = disabled, e.g. 50)", def_cap), 0.0
    )
    max_size_gb_short = 0.0
    max_size_short_minutes = int(_parse_nonneg_float(ex_enc.get("max_size_short_minutes", 120), 120.0))
    if max_size_gb > 0:
        def_cap_short = str(ex_enc.get("max_size_gb_short", 0))
        max_size_gb_short = _parse_nonneg_float(
            ask_text("Optional smaller target/cap in GB for shorter movies (0 = same cap, e.g. 40)", def_cap_short), 0.0
        )
        if max_size_gb_short > 0:
            max_size_short_minutes = int(_parse_nonneg_float(
                ask_text("Short-movie threshold in minutes (e.g. 120 = 2 hours)", str(max_size_short_minutes)), 120.0
            ))

    batch_size = ask_text("iw3 batch size (use 2 for 8-10 GB VRAM, 4-6 for 16+ GB VRAM)", str(ex_enc.get("batch_size", rec_batch)))
    divergence = ask_text("Default 3D stereo divergence", str(ex_enc.get("divergence", "1.5")))
    output_suffix = ask_text("Output filename suffix", str(ex_enc.get("output_suffix", "3FX")))

    print("\n  Default 3D output format (can always be overridden per file via '4khsbs' / '4kmax' tags):")
    print("    1) 1080p Full-SBS (3840x1080) — projectors / CoreELEC / 3FX")
    print("    2) 4K Half-SBS (3840x2160, 4khsbs) — AR glasses & 4K 3D TVs")
    print("    3) Dual-4K Full-SBS (7680x2160, 4kmax) — VR headsets & 8K displays")
    def_fmt_choice = "3" if ex_enc.get("default_4kmax", False) else ("2" if ex_enc.get("default_4khsbs", False) else "1")
    fmt_choice = ask_text("Select default 3D output format", def_fmt_choice)
    default_4khsbs = (fmt_choice == "2")
    default_4kmax = (fmt_choice == "3")

    def_hdr_prompt = "Y/n" if ex_enc.get("default_hdr", False) else "y/N"
    ans_hdr = input(f"Preserve HDR10 / Dolby Vision 8.1 by default on HDR movies (instead of BT.709 SDR; or use 'hdr3d' tag per file)? [{def_hdr_prompt}]: ").strip().lower()
    if ans_hdr in ("y", "yes"):
        default_hdr = True
    elif ans_hdr in ("n", "no"):
        default_hdr = False
    else:
        default_hdr = bool(ex_enc.get("default_hdr", False))

    # --- STEP 4: FORCED SUBTITLES ---
    print("\n--- Step 4/4: 3D Forced Subtitle Languages ---")
    if ex_subs:
        print("  0) Keep existing subtitle configuration from config.json")
    print("  1) English only (eng)")
    print("  2) German + English (ger, eng)")
    print("  3) Custom ISO 639-2 language code")
    sub_choice = ask_text("Select subtitle profile", "0" if ex_subs else "1")
    if sub_choice == "0" and ex_subs:
        subtitles = ex_subs
    elif sub_choice == "2":
        subtitles = [
            {"iso_codes": ["de", "deu", "ger"], "mkv_lang": "ger", "title": "Deutsch Forced"},
            {"iso_codes": ["en", "eng"], "mkv_lang": "eng", "title": "English Forced"},
        ]
    elif sub_choice == "3":
        iso3 = ask_text("Enter 3-letter ISO 639-2 language code (e.g. fra, spa, ita)", "eng").lower()
        iso2 = ask_text("Enter 2-letter ISO 639-1 code (e.g. fr, es, it)", iso3[:2]).lower()
        title = ask_text("Track title in MKV", f"{iso3.upper()} Forced")
        subtitles = [{"iso_codes": [iso2, iso3], "mkv_lang": iso3, "title": title}]
    else:
        subtitles = [{"iso_codes": ["en", "eng"], "mkv_lang": "eng", "title": "English Forced"}]

    cfg_data = {
        "paths": {
            "watch_dir": watch_dir,
            "final_dir": final_dir,
            "work_dir": work_dir,
            "output_dir": output_dir,
        },
        "tools": {
            "python_bin": python_bin,
            "nunif_dir": nunif_dir,
            "ffmpeg_bin": ffmpeg_bin,
            "ffprobe_bin": ffprobe_bin,
            "mkvmerge_bin": mkvmerge_bin,
            "mkvextract_bin": mkvextract_bin,
            "mkvpropedit_bin": mkvpropedit_bin,
            "subtitle_edit_dir": se_dir,
            "auto_download_subtitle_edit": auto_dl_se,
            "dovi_tool_bin": dovi_tool_bin,
            "hdr10plus_tool_bin": hdr10plus_tool_bin,
        },
        "encoding": {
            "output_suffix": output_suffix,
            "prep_crf": str(ex_enc.get("prep_crf", "12")),
            "final_crf": final_crf,
            "final_crf_4khsbs": final_crf_4khsbs,
            "final_crf_4kmax": final_crf_4kmax,
            "max_size_gb": int(max_size_gb) if max_size_gb.is_integer() else max_size_gb,
            "max_size_gb_short": int(max_size_gb_short) if max_size_gb_short.is_integer() else max_size_gb_short,
            "max_size_short_minutes": max_size_short_minutes,
            "divergence": divergence,
            "animation_divergence": str(ex_enc.get("animation_divergence", "1.6")),
            "depth_model": str(ex_enc.get("depth_model", "Any_V3_Mono_01")),
            "resolution": str(ex_enc.get("resolution", "518")),
            "batch_size": batch_size,
            "max_workers": str(ex_enc.get("max_workers", "4")),
            "vda_resolution": str(ex_enc.get("vda_resolution", "448")),
            "vda_batch_size": str(ex_enc.get("vda_batch_size", "2")),
            "default_4khsbs": default_4khsbs,
            "default_4kmax": default_4kmax,
            "default_hdr": default_hdr,
            "iw3_hwaccel": str(ex_enc.get("iw3_hwaccel", "")),
        },
        "subtitles": subtitles,
    }

    for d in (watch_dir, final_dir, work_dir, output_dir):
        try:
            os.makedirs(d, exist_ok=True)
        except Exception as e:
            print(f"[WARN] Could not create directory {d}: {e}")

    os.makedirs(os.path.dirname(os.path.abspath(config_path)), exist_ok=True)
    with open(config_path, "w", encoding="utf-8") as f:
        json.dump(cfg_data, f, indent=2)

    print(f"\n[SAVED] Configuration written to: {config_path}")
    return cfg_data


# =========================================================
# CONFIGURATION LOADER
# =========================================================
def load_config(config_path):
    if not os.path.exists(config_path):
        print(f"[INFO] Config file not found: {config_path}")
        if sys.stdin.isatty():
            ans = input("Launch interactive setup wizard now to create config.json? [Y/n]: ").strip().lower()
            if ans in ("", "y", "yes"):
                return run_interactive_setup(config_path)
        print("        Run 'python cinema3d_pipeline.py --setup' or copy 'config.example.json' to 'config.json'.")
        sys.exit(1)
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        print(f"[ERROR] Failed to parse {config_path}: {e}")
        print("        Tip: Run 'python cinema3d_pipeline.py --setup' to regenerate a valid config.json.")
        sys.exit(1)


# =========================================================
# IN-MEMORY GPU RUNNER FOR iw3:
#   1) Optional GPU PQ->sRGB Depth Pre-Filter (IW3_HDR_DEPTH_HOOK=1):
#      Gives SDR-trained AI depth models (Any_V3 / VDA_*) contrast-rich sRGB input
#      while apply_divergence warps the untouched 10-bit BT.2020 PQ HDR frames!
#   2) Optional Variable Aspect Ratio (VAR / IMAX) bar-neutralization hook
#   3) AQ + 3-Frame B-Pyramid + HQ Tune VBR encoder hook across all profiles
# =========================================================
IW3_RUNNER_CODE = r'''import os, sys, collections, threading, inspect
if os.getcwd() not in sys.path:
    sys.path.insert(0, os.getcwd())
import torch
import torch.nn.functional as F
import iw3.depth_model_factory as dmf
import iw3.utils as iw3_utils

def _pq_to_srgb_for_depth(x):
    if x is None or not torch.is_tensor(x):
        return x
    orig_dtype = x.dtype
    is_3d = (x.ndim == 3)
    xb = x.unsqueeze(0) if is_3d else x
    with torch.no_grad():
        if not xb.is_floating_point():
            scale = 65535.0 if orig_dtype == torch.uint16 else 255.0
            ef = (xb.float() / scale).clamp(0.0, 1.0)
        else:
            scale = 1.0
            ef = xb.float().clamp(0.0, 1.0)
        rgb = ef[:, :3, :, :]
        m1, m2 = 0.1593017578125, 78.84375
        c1, c2, c3 = 0.8359375, 18.8515625, 18.6875
        p = torch.pow(rgb.clamp_min(1e-6), 1.0 / m2)
        lin2020 = (10000.0 / 203.0) * torch.pow((p - c1).clamp_min(0.0) / (c2 - c3 * p).clamp_min(1e-6), 1.0 / m1)
        r2, g2, b2 = lin2020[:, 0:1], lin2020[:, 1:2], lin2020[:, 2:3]
        r7 = 1.6605 * r2 - 0.5876 * g2 - 0.0728 * b2
        g7 = -0.1246 * r2 + 1.1329 * g2 - 0.0083 * b2
        b7 = -0.0182 * r2 - 0.1006 * g2 + 1.1187 * b2
        lin709 = torch.cat([r7, g7, b7], dim=1).clamp_min(0.0)
        peak = lin709.amax(dim=1, keepdim=True).clamp_min(1e-6)
        tm_peak = (peak * (1.0 + peak / 16.0)) / (1.0 + peak)
        lin_tm = (lin709 * (tm_peak / peak)).clamp(0.0, 1.0)
        srgb = torch.where(
            lin_tm <= 0.0031308,
            lin_tm * 12.92,
            1.055 * torch.pow(lin_tm.clamp_min(0.0031308), 1.0 / 2.4) - 0.055
        ).clamp(0.0, 1.0)
        if xb.shape[1] > 3:
            srgb = torch.cat([srgb, ef[:, 3:, :, :]], dim=1)
        if not xb.is_floating_point():
            out = (srgb * scale + 0.5).clamp(0.0, scale).to(orig_dtype)
        else:
            out = srgb.to(orig_dtype)
        return out.squeeze(0) if is_3d else out

def _detect_batch_bar_ratios(x, thr=0.024, pooled=True):
    xb = x.unsqueeze(0) if x.ndim == 3 else x
    if not xb.is_floating_point():
        xb = xb.float() / (65535.0 if xb.dtype == torch.uint16 else 255.0)
    B, C, H, W = xb.shape
    if H < 64 or W < 64:
        return [(0.0, 0.0, 0.0, 0.0)] * B
    with torch.no_grad():
        peak = xb[:, :3, :, :].amax(dim=1, keepdim=True)
        w_m, h_m = max(1, W // 25), max(1, H // 25)
        if pooled and (W - 2 * w_m) >= 16 and (H - 2 * h_m) >= 16:
            row_p = F.avg_pool2d(peak[:, :, :, w_m:W - w_m], (1, 8), (1, 8)).amax(dim=-1).squeeze(1)
            col_p = F.avg_pool2d(peak[:, :, h_m:H - h_m, :], (8, 1), (8, 1)).amax(dim=-2).squeeze(1)
        else:
            row_p = peak[:, 0, :, w_m:W - w_m].amax(dim=-1)
            col_p = peak[:, 0, h_m:H - h_m, :].amax(dim=-2)
        bright_ok = (row_p.amax(dim=-1) > (0.06 if pooled else 0.04)).cpu().tolist()
        row_act = (row_p > thr).cpu().tolist()
        col_act = (col_p > thr).cpu().tolist()
    min_tb, max_tb = max(4, int(H * 0.015)), int(H * 0.22)
    min_lr, max_lr = max(4, int(W * 0.015)), int(W * 0.22)
    res = []
    for b in range(B):
        if not bright_ok[b]:
            res.append((0.0, 0.0, 0.0, 0.0))
            continue
        ra, ca = row_act[b], col_act[b]
        sym_tb = min(next((i for i, v in enumerate(ra) if v), H), next((i for i, v in enumerate(reversed(ra)) if v), H))
        if sym_tb < min_tb or sym_tb > max_tb:
            sym_tb = 0
        sym_lr = min(next((i for i, v in enumerate(ca) if v), W), next((i for i, v in enumerate(reversed(ca)) if v), W))
        if sym_lr < min_lr or sym_lr > max_lr:
            sym_lr = 0
        res.append((sym_tb / float(H), sym_tb / float(H), sym_lr / float(W), sym_lr / float(W)))
    return res

def _neutralize_depth_chw(depth_chw, ratios):
    if depth_chw is None or ratios is None or all(r <= 0.0 for r in ratios):
        return depth_chw
    top_r, bot_r, left_r, right_r = ratios
    H_d, W_d = depth_chw.shape[-2], depth_chw.shape[-1]
    dy1, dy2 = int(round(top_r * H_d)), H_d - int(round(bot_r * H_d))
    dx1, dx2 = int(round(left_r * W_d)), W_d - int(round(right_r * W_d))
    if dy2 - dy1 < 16 or dx2 - dx1 < 16:
        return depth_chw
    iy1, iy2 = min(dy1 + (2 if dy1 > 0 else 0), H_d // 2 - 2), max(dy2 - (2 if dy2 < H_d else 0), H_d // 2 + 2)
    ix1, ix2 = min(dx1 + (2 if dx1 > 0 else 0), W_d // 2 - 2), max(dx2 - (2 if dx2 < W_d else 0), W_d // 2 + 2)
    with torch.no_grad():
        out = depth_chw.clone()
        act = out[..., iy1:iy2, ix1:ix2]
        d_min, d_max = act.amin(), act.amax()
        d_mid = d_min + 0.5 * (d_max - d_min)
        out[..., dy1:dy2, dx1:dx2].clamp_(min=d_min, max=d_max)
        if dy1 > 0: out[..., :dy1, :] = d_mid
        if dy2 < H_d: out[..., dy2:, :] = d_mid
        if dx1 > 0: out[..., :, :dx1] = d_mid
        if dx2 < W_d: out[..., :, dx2:] = d_mid
    return out

def _to_tensor_chw_or_bchw(x, device):
    if torch.is_tensor(x):
        return x
    from torchvision.transforms import functional as TF
    return TF.to_tensor(x).to(device)

_var_on = (os.environ.get("IW3_VAR_HOOK", "0") == "1")
_hdr_depth_on = (os.environ.get("IW3_HDR_DEPTH_HOOK", "0") == "1")

if _var_on or _hdr_depth_on:
    _orig_cdm = dmf.create_depth_model
    def _hooked_cdm(model_type, *args, **kwargs):
        dm = _orig_cdm(model_type, *args, **kwargs)
        cls_name = dm.__class__.__name__
        vda_mod = sys.modules.get(dm.__class__.__module__)

        if "VideoDepthAnything" in cls_name and vda_mod is not None and hasattr(vda_mod, "batch_preprocess_da") and hasattr(dm, "minmax_normalize_chw"):
            if not getattr(vda_mod, "_var_hooked", False):
                bq, ql = collections.deque(), threading.RLock()
                orig_pre = vda_mod.batch_preprocess_da
                def hooked_pre(x, *pa, **pk):
                    x_in = _pq_to_srgb_for_depth(x) if (_hdr_depth_on and torch.is_tensor(x)) else x
                    if _var_on and torch.is_tensor(x_in):
                        rl = _detect_batch_bar_ratios(x_in, thr=0.024, pooled=True)
                        with ql:
                            bq.extend(rl)
                    return orig_pre(x_in, *pa, **pk)
                vda_mod.batch_preprocess_da = hooked_pre
                vda_mod._var_hooked = True
                vda_mod._var_queue_ref = (bq, ql)
            else:
                bq, ql = vda_mod._var_queue_ref

            if _var_on:
                orig_norm = dm.minmax_normalize_chw
                orig_rst = getattr(dm, "reset_state", None)
                orig_ema = getattr(dm, "enable_ema", None)

                def hooked_norm(depth, return_minmax=False):
                    r = None
                    with ql:
                        if bq:
                            r = bq.popleft()
                    if r is not None and depth is not None:
                        depth = _neutralize_depth_chw(depth, r)
                    return orig_norm(depth, return_minmax=return_minmax)

                dm.minmax_normalize_chw = hooked_norm
                if callable(orig_rst):
                    def hooked_rst(*a, **k):
                        with ql: bq.clear()
                        return orig_rst(*a, **k)
                    dm.reset_state = hooked_rst
                if callable(orig_ema):
                    def hooked_ema(*a, **k):
                        with ql: bq.clear()
                        return orig_ema(*a, **k)
                    dm.enable_ema = hooked_ema
        else:
            orig_infer = dm.infer
            def hooked_infer(x, *ia, **ik):
                if _hdr_depth_on:
                    xt_raw = _to_tensor_chw_or_bchw(x, getattr(dm, "device", "cpu"))
                    x_in = _pq_to_srgb_for_depth(xt_raw)
                else:
                    x_in = x
                rl = None
                if _var_on:
                    xt = _to_tensor_chw_or_bchw(x_in, getattr(dm, "device", "cpu"))
                    rl = _detect_batch_bar_ratios(xt, thr=0.024, pooled=True)
                out = orig_infer(x_in, *ia, **ik)
                if not _var_on or rl is None or out is None or not torch.is_tensor(out):
                    return out
                if out.ndim == 3:
                    return _neutralize_depth_chw(out, rl[0])
                if out.ndim == 4 and out.shape[0] == len(rl):
                    return torch.stack([_neutralize_depth_chw(out[i], rl[i]) for i in range(out.shape[0])], dim=0)
                return out
            dm.infer = hooked_infer
        if _hdr_depth_on:
            print(" -> [HDR-DEPTH-HOOK] GPU PQ->sRGB depth pre-filter active (untouched 10-bit PQ warping)", flush=True)
        return dm

    dmf.create_depth_model = _hooked_cdm
    if hasattr(iw3_utils, "create_depth_model"):
        iw3_utils.create_depth_model = _hooked_cdm

if _var_on and hasattr(iw3_utils, "apply_divergence"):
    _orig_ad = iw3_utils.apply_divergence
    def _hooked_ad(depths, x, args, side_model, *rest, **kwargs):
        sr = None
        if torch.is_tensor(x) and torch.is_tensor(depths):
            x_probe = _pq_to_srgb_for_depth(x) if _hdr_depth_on else x
            sr = _detect_batch_bar_ratios(x_probe, thr=0.012, pooled=False)
            conv = float(getattr(args, "convergence", 0.5))
            d3 = (depths.ndim == 3)
            db = depths.unsqueeze(0).clone() if d3 else depths.clone()
            Hd, Wd = db.shape[-2], db.shape[-1]
            mod = False
            with torch.no_grad():
                for b, (tr, br, lr, rr) in enumerate(sr):
                    if b >= db.shape[0]: break
                    if tr > 0.0 or br > 0.0 or lr > 0.0 or rr > 0.0:
                        mod = True
                        dy1, dy2 = int(round(tr * Hd)), Hd - int(round(br * Hd))
                        dx1, dx2 = int(round(lr * Wd)), Wd - int(round(rr * Wd))
                        if dy1 > 0: db[b, :, :dy1, :] = conv
                        if dy2 < Hd: db[b, :, dy2:, :] = conv
                        if dx1 > 0: db[b, :, :, :dx1] = conv
                        if dx2 < Wd: db[b, :, :, dx2:] = conv
            if mod:
                depths = db.squeeze(0) if d3 else db
        res = _orig_ad(depths, x, args, side_model, *rest, **kwargs)
        if not isinstance(res, tuple) or len(res) < 2:
            return res
        le, re_ = res[0], res[1]
        if sr is not None and le is not None and re_ is not None:
            e3 = (le.ndim == 3)
            leb, reb = (le.unsqueeze(0), re_.unsqueeze(0)) if e3 else (le, re_)
            He, We = leb.shape[-2], leb.shape[-1]
            with torch.no_grad():
                for b, (tr, br, lr, rr) in enumerate(sr):
                    if b >= leb.shape[0]: break
                    if tr > 0.0 or br > 0.0 or lr > 0.0 or rr > 0.0:
                        ey1, ey2 = int(round(tr * He)), He - int(round(br * He))
                        ex1, ex2 = int(round(lr * We)), We - int(round(rr * We))
                        if ey1 > 0: leb[b, :, :ey1, :] = 0.0; reb[b, :, :ey1, :] = 0.0
                        if ey2 < He: leb[b, :, ey2:, :] = 0.0; reb[b, :, ey2:, :] = 0.0
                        if ex1 > 0: leb[b, :, :, :ex1] = 0.0; reb[b, :, :, :ex1] = 0.0
                        if ex2 < We: leb[b, :, :, ex2:] = 0.0; reb[b, :, :, ex2:] = 0.0
        return (le, re_) + res[2:]
    iw3_utils.apply_divergence = _hooked_ad

_cap_target_kbps = int(os.environ.get("IW3_CAP_TARGET_KBPS", "0") or "0")
_cap_maxrate_kbps = int(os.environ.get("IW3_CAP_MAXRATE_KBPS", "0") or "0")
if _cap_target_kbps > 0 or _cap_maxrate_kbps > 0:
    _eff_maxrate_kbps = _cap_maxrate_kbps if _cap_maxrate_kbps > 0 else _cap_target_kbps
    _cap_bufsize_kbps = int(os.environ.get("IW3_CAP_BUFSIZE_KBPS", str(_eff_maxrate_kbps * 2)) or str(_eff_maxrate_kbps * 2))
    _nvenc_cq = os.environ.get("IW3_NVENC_CQ", "14").strip() or "14"
    _cap_level = os.environ.get("IW3_CAP_LEVEL", "").strip()
    _multipass_mode = os.environ.get("IW3_NVENC_MULTIPASS", "fullres").strip() or "fullres"
    _nvenc_lookahead = os.environ.get("IW3_NVENC_LOOKAHEAD", "32").strip() or "32"

    def _apply_cap_to_cfg(cfg):
        opts = None
        if isinstance(cfg, dict):
            opts = cfg.get("options") if isinstance(cfg.get("options"), dict) else cfg
        elif hasattr(cfg, "options"):
            if cfg.options is None:
                cfg.options = {}
            if isinstance(cfg.options, dict):
                opts = cfg.options
        if hasattr(cfg, "max_b_frames"):
            try:
                cfg.max_b_frames = 3
            except Exception:
                pass
        if isinstance(opts, dict):
            for k in ("crf", "qp", "cq", "cqp", "b:v", "b", "bitrate", "rc"):
                opts.pop(k, None)
            opts["rc"] = "vbr"
            if _cap_target_kbps > 0:
                opts["b"] = str(_cap_target_kbps * 1000)
                opts["maxrate"] = str(_eff_maxrate_kbps * 1000)
                opts["bufsize"] = str(_cap_bufsize_kbps * 1000)
                hook_msg = (
                    f" -> [VBR-HOOK] iw3 Target-Bitrate VBR + AQ + B-Pyramid active: b={_cap_target_kbps}k, "
                    f"maxrate={_eff_maxrate_kbps}k, bufsize={_cap_bufsize_kbps}k, bf=3, lookahead={_nvenc_lookahead}"
                )
            else:
                opts["cq"] = _nvenc_cq
                opts["b"] = "0"
                opts["maxrate"] = str(_eff_maxrate_kbps * 1000)
                opts["bufsize"] = str(_cap_bufsize_kbps * 1000)
                hook_msg = (
                    f" -> [VBR-HOOK] iw3 Capped-CQ VBR + AQ + B-Pyramid active: cq={_nvenc_cq}, b=0, "
                    f"maxrate={_eff_maxrate_kbps}k, bufsize={_cap_bufsize_kbps}k, bf=3, lookahead={_nvenc_lookahead}"
                )
            opts["tune"] = "hq"
            opts["bf"] = "3"
            opts["multipass"] = _multipass_mode
            opts["b_ref_mode"] = "middle"
            opts["rc-lookahead"] = _nvenc_lookahead
            opts["refs"] = "4"
            opts["spatial-aq"] = "1"
            opts["temporal-aq"] = "1"
            opts["aq-strength"] = "8"
            opts["tier"] = "high"
            if _cap_level:
                opts["level"] = _cap_level
            print(hook_msg, flush=True)
        return cfg

    def _wrap_process_video(orig_pv):
        if getattr(orig_pv, "_cap_wrapped", False):
            return orig_pv
        try:
            sig = inspect.signature(orig_pv)
        except Exception:
            sig = None

        def _hooked_pv(*pa, **pk):
            if "config_callback" in pk and callable(pk["config_callback"]):
                orig_cb = pk["config_callback"]
                pk["config_callback"] = lambda *ca, **ck: _apply_cap_to_cfg(orig_cb(*ca, **ck))
            elif sig is not None:
                try:
                    bound = sig.bind_partial(*pa, **pk)
                    if "config_callback" in bound.arguments and callable(bound.arguments["config_callback"]):
                        orig_cb = bound.arguments["config_callback"]
                        bound.arguments["config_callback"] = lambda *ca, **ck: _apply_cap_to_cfg(orig_cb(*ca, **ck))
                        return orig_pv(*bound.args, **bound.kwargs)
                except Exception:
                    pass
            return orig_pv(*pa, **pk)

        _hooked_pv._cap_wrapped = True
        return _hooked_pv

    try:
        import nunif.utils.video as _nuv
        if hasattr(_nuv, "process_video"):
            _nuv.process_video = _wrap_process_video(_nuv.process_video)
    except Exception as _e:
        print(f" -> [WARN] Could not hook nunif.utils.video.process_video: {_e}", flush=True)

    _vu = getattr(iw3_utils, "VU", None)
    if _vu is not None and hasattr(_vu, "process_video"):
        _vu.process_video = _wrap_process_video(_vu.process_video)

try:
    from iw3.cli import main
except ImportError:
    from iw3.__main__ import main
if __name__ == "__main__":
    main()
'''


class Cinema3DPipeline:
    def __init__(self, cfg):
        self.cfg = cfg
        p = cfg["paths"]
        t = cfg["tools"]
        e = cfg["encoding"]

        self.watch_dir = p["watch_dir"]
        self.final_dir = p["final_dir"]
        self.work_dir = p["work_dir"]
        self.failed_local_dir = os.path.join(self.work_dir, "_failed")
        self.output_dir = p["output_dir"]

        self.python_bin = t["python_bin"]
        self.nunif_dir = t["nunif_dir"]
        self.ffmpeg_bin = t["ffmpeg_bin"]
        self.ffprobe_bin = t["ffprobe_bin"]
        self.mkvmerge_bin = t["mkvmerge_bin"]
        self.mkvextract_bin = t["mkvextract_bin"]
        self.mkvpropedit_bin = t["mkvpropedit_bin"]
        self.se_dir = t["subtitle_edit_dir"]
        self.se_exe = os.path.join(self.se_dir, "SubtitleEdit.exe")
        self.seconv_exe = os.path.join(self.se_dir, "seconv.exe" if os.name == "nt" else "seconv")
        self.auto_dl_se = bool(t.get("auto_download_subtitle_edit", True))
        self.se_mode = None
        self.se_bin = ""
        self.se_nocr_db = ""

        ff_dir = os.path.dirname(self.ffmpeg_bin) if self.ffmpeg_bin else ""
        py_root = os.path.dirname(os.path.dirname(self.python_bin)) if self.python_bin else ""
        self.dovi_tool_bin = _find_binary("dovi_tool.exe", [
            t.get("dovi_tool_bin", ""),
            os.path.join(SCRIPT_DIR, "dovi_tool.exe"),
            os.path.join(ff_dir, "dovi_tool.exe") if ff_dir else "",
            os.path.join(py_root, "dovi_tool.exe") if py_root else "",
            os.path.join(self.nunif_dir, "dovi_tool.exe") if self.nunif_dir else "",
            r"C:\AI3D\dovi_tool.exe",
        ])
        self.hdr10plus_tool_bin = _find_binary("hdr10plus_tool.exe", [
            t.get("hdr10plus_tool_bin", ""),
            os.path.join(SCRIPT_DIR, "hdr10plus_tool.exe"),
            os.path.join(ff_dir, "hdr10plus_tool.exe") if ff_dir else "",
            os.path.join(py_root, "hdr10plus_tool.exe") if py_root else "",
            os.path.join(self.nunif_dir, "hdr10plus_tool.exe") if self.nunif_dir else "",
            r"C:\AI3D\hdr10plus_tool.exe",
        ])

        self.vda_checkpoint_dir = os.path.join(self.nunif_dir, "iw3", "pretrained_models", "hub", "checkpoints")
        self.vda_checkpoint_path = os.path.join(self.vda_checkpoint_dir, "video_depth_anything_vitl.pth")
        self.vda_metric_checkpoint_path = os.path.join(self.vda_checkpoint_dir, "metric_video_depth_anything_vitl.pth")

        self.output_suffix = e.get("output_suffix", "3FX")
        self.prep_crf = str(e.get("prep_crf", "12"))
        self.final_crf = str(e.get("final_crf", "14"))
        self.final_crf_4khsbs = str(e.get("final_crf_4khsbs", max(16, int(self.final_crf))))
        self.final_crf_4kmax = str(e.get("final_crf_4kmax", max(17, int(self.final_crf))))
        self.max_size_gb = _parse_nonneg_float(e.get("max_size_gb", 0), 0.0)
        self.max_size_gb_short = _parse_nonneg_float(e.get("max_size_gb_short", 0), 0.0)
        self.max_size_short_minutes = _parse_nonneg_float(e.get("max_size_short_minutes", 120), 120.0)
        self.divergence = str(e.get("divergence", "1.5"))
        self.anim_divergence = str(e.get("animation_divergence", "1.6"))
        self.depth_model = str(e.get("depth_model", "Any_V3_Mono_01"))
        self.resolution = str(e.get("resolution", "518"))
        self.batch_size = str(e.get("batch_size", "4"))
        self.max_workers = str(e.get("max_workers", "4"))
        self.vda_resolution = str(e.get("vda_resolution", "448"))
        self.vda_batch_size = str(e.get("vda_batch_size", "2"))
        self.default_4khsbs = bool(e.get("default_4khsbs", False))
        self.default_4kmax = bool(e.get("default_4kmax", False))
        self.default_hdr = bool(e.get("default_hdr", False))
        self.iw3_hwaccel = str(e.get("iw3_hwaccel", "") or "").strip()

        self.subtitle_profiles = cfg.get("subtitles", [
            {"iso_codes": ["en", "eng"], "mkv_lang": "eng", "title": "English Forced"}
        ])

        self.preprocessed_video = os.path.join(self.work_dir, "temp_preprocessed_sdr.mkv")
        self.temp_video_only = os.path.join(self.work_dir, "temp_video_only.mkv")
        self.temp_silent_3d = os.path.join(self.work_dir, "temp_silent_3d.mkv")
        self.temp_state_file = os.path.join(self.work_dir, "temp_active_movie.json")
        self.temp_iw3_runner = os.path.join(self.work_dir, "temp_iw3_runner.py")
        self.temp_mvhevc_shader = os.path.join(self.work_dir, "temp_mvhevc_p20.glsl")
        self.temp_dovi_rpu = os.path.join(self.work_dir, "temp_dovi_rpu.bin")
        self.temp_dovi_rpu_dedup = os.path.join(self.work_dir, "temp_dovi_rpu_dedup.bin")
        self.temp_rpu_edit_json = os.path.join(self.work_dir, "temp_rpu_edit.json")
        self.temp_hdr10plus_json = os.path.join(self.work_dir, "temp_hdr10plus.json")
        self.temp_raw_hevc = os.path.join(self.work_dir, "temp_raw_3d.hevc")
        self.temp_hdr10p_hevc = os.path.join(self.work_dir, "temp_hdr10p_3d.hevc")
        self.temp_dovi_hevc = os.path.join(self.work_dir, "temp_dovi_3d.hevc")
        self.temp_hdr_vui_mkv = os.path.join(self.work_dir, "temp_silent_3d_hdr_vui.mkv")
        self.temp_hdr_wrapped_mkv = os.path.join(self.work_dir, "temp_silent_3d_hdr_wrapped.mkv")
        self.pending_transfers_file = os.path.join(self.work_dir, "temp_pending_transfers.json")

        self.vulkan_gpu_idx = None
        self.detected_vram_gb = 16.0
        self.iw3_has_hwaccel = False
        self.iw3_has_disable_offload = False
        self.iw3_has_bt2020_pq = False
        self.iw3_has_auto_cs = False
        self._iw3_caps_probed = False
        self.failed_files = set()
        self.null_header_counts = {}
        self.active_transfer_thread = None
        self._transfer_lock = threading.Lock()
        self._sweep_failed_at = {}
        self._last_sub_tracks = []

    # =========================================================
    # SUBTITLE EDIT 4 / 5.5+ (seconv) & iw3 CAPABILITY DETECTION
    # =========================================================
    @staticmethod
    def _get_exe_major_version(exe_path):
        if os.name != "nt" or not os.path.isfile(exe_path):
            return None
        try:
            import ctypes
            from ctypes import wintypes

            ver = ctypes.WinDLL("version", use_last_error=True)
            ver.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
            ver.GetFileVersionInfoSizeW.restype = wintypes.DWORD
            ver.GetFileVersionInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
            ver.GetFileVersionInfoW.restype = wintypes.BOOL
            ver.VerQueryValueW.argtypes = [
                ctypes.c_void_p, wintypes.LPCWSTR,
                ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.UINT),
            ]
            ver.VerQueryValueW.restype = wintypes.BOOL

            dummy = wintypes.DWORD(0)
            size = ver.GetFileVersionInfoSizeW(exe_path, ctypes.byref(dummy))
            if not size:
                return None
            buf = ctypes.create_string_buffer(size)
            if not ver.GetFileVersionInfoW(exe_path, 0, size, buf):
                return None
            val_ptr = ctypes.c_void_p()
            val_len = wintypes.UINT(0)
            if not ver.VerQueryValueW(buf, "\\", ctypes.byref(val_ptr), ctypes.byref(val_len)):
                return None
            if val_len.value < 16 or not val_ptr.value:
                return None
            ms = ctypes.c_uint32.from_address(val_ptr.value + 8).value
            return (ms >> 16) & 0xFFFF
        except Exception:
            return None

    def _find_nocr_db(self, seconv_path=""):
        search_dirs = []
        for sub_name in ("Ocr", "nOCR", ""):
            if self.se_dir:
                search_dirs.append(os.path.join(self.se_dir, sub_name) if sub_name else self.se_dir)
            if seconv_path:
                base_seconv = os.path.dirname(seconv_path)
                search_dirs.append(os.path.join(base_seconv, sub_name) if sub_name else base_seconv)
        for env_key in ("APPDATA", "LOCALAPPDATA"):
            base = os.environ.get(env_key, "")
            if base:
                for app_dir in ("Subtitle Edit", "SubtitleEdit"):
                    for sub_name in ("Ocr", "nOCR"):
                        search_dirs.append(os.path.join(base, app_dir, sub_name))

        seen = set()
        for ocr_dir in search_dirs:
            norm_d = os.path.normcase(os.path.abspath(ocr_dir))
            if norm_d in seen or not os.path.isdir(ocr_dir):
                continue
            seen.add(norm_d)
            latin = os.path.join(ocr_dir, "Latin.nocr")
            if os.path.isfile(latin):
                return latin
            nocr_files = sorted(glob.glob(os.path.join(ocr_dir, "*.nocr")))
            if nocr_files:
                return nocr_files[0]
        return ""

    def detect_subtitle_tool(self):
        seconv_candidates = [
            self.seconv_exe,
            os.path.join(self.se_dir, "seconv.exe"),
            os.path.join(self.se_dir, "seconv"),
            shutil.which("seconv.exe") or "",
            shutil.which("seconv") or "",
        ]
        seconv_found = next((c for c in seconv_candidates if c and os.path.isfile(c)), "")

        if seconv_found:
            seconv_found = os.path.abspath(seconv_found)
            ver_str = ""
            try:
                res = subprocess.run(
                    [seconv_found, "--version"],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, timeout=8
                )
                out_lines = [l.strip() for l in ((res.stdout or "") + "\n" + (res.stderr or "")).splitlines() if l.strip()]
                if out_lines:
                    ver_str = out_lines[0]
            except Exception:
                pass
            self.se_mode = "seconv"
            self.se_bin = seconv_found
            self.se_nocr_db = self._find_nocr_db(seconv_found)
            return self.se_mode, self.se_bin, ver_str

        if os.path.isfile(self.se_exe):
            major_ver = self._get_exe_major_version(self.se_exe)
            se5_markers = ("Avalonia.Base.dll", "libSkiaSharp.dll", "SubtitleEdit.dll", "Settings.json")
            has_se5_marker = any(os.path.isfile(os.path.join(self.se_dir, m)) for m in se5_markers)
            if (major_ver is not None and major_ver >= 5) or has_se5_marker:
                self.se_mode = "se5_no_seconv"
                self.se_bin = os.path.abspath(self.se_exe)
                self.se_nocr_db = ""
                ver_label = f"v{major_ver}" if major_ver else "v5+"
                return self.se_mode, self.se_bin, ver_label
            self.se_mode = "se4"
            self.se_bin = os.path.abspath(self.se_exe)
            self.se_nocr_db = self._find_nocr_db()
            ver_label = f"v{major_ver}" if major_ver else "v4"
            return self.se_mode, self.se_bin, ver_label

        if self.auto_dl_se:
            self.se_mode = "auto_download"
            self.se_bin = ""
            self.se_nocr_db = ""
            return self.se_mode, "", ""

        self.se_mode = "missing"
        self.se_bin = ""
        self.se_nocr_db = ""
        return self.se_mode, "", ""

    def probe_iw3_capabilities(self):
        if self._iw3_caps_probed:
            return self.iw3_has_hwaccel, self.iw3_has_disable_offload
        self._iw3_caps_probed = True
        if not (os.path.isfile(self.python_bin) and os.path.isdir(self.nunif_dir)):
            return False, False
        try:
            res = subprocess.run(
                [self.python_bin, "-m", "iw3", "-h"], cwd=self.nunif_dir,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, timeout=25
            )
            help_txt = (res.stdout or "") + "\n" + (res.stderr or "")
            self.iw3_has_hwaccel = "--hwaccel" in help_txt
            self.iw3_has_disable_offload = "--disable-frame-offload" in help_txt
            self.iw3_has_bt2020_pq = "bt2020-pq-tv" in help_txt
            self.iw3_has_auto_cs = bool(re.search(r"--colorspace\b(?:(?!\n\s*--).)*?\bauto\b", help_txt, re.DOTALL))
        except Exception:
            pass
        return self.iw3_has_hwaccel, self.iw3_has_disable_offload
    # =========================================================
    # PRE-FLIGHT PREREQUISITE CHECK
    # =========================================================
    def check_prerequisites(self, verbose=True):
        print("\n[PRE-FLIGHT] Checking system & tool prerequisites...")
        ok = True

        def _report(status, label, detail=""):
            icons = {"ok": "[OK]  ", "info": "[INFO]", "warn": "[WARN]", "fail": "[FAIL]"}
            icon = icons.get(status, "[INFO]")
            if verbose or status in ("warn", "fail"):
                suffix = f" -> {detail}" if detail else ""
                print(f"  {icon} {label}{suffix}")

        binaries = [
            ("Python (nunif)", self.python_bin),
            ("FFmpeg", self.ffmpeg_bin),
            ("FFprobe", self.ffprobe_bin),
            ("mkvmerge", self.mkvmerge_bin),
            ("mkvextract", self.mkvextract_bin),
            ("mkvpropedit", self.mkvpropedit_bin),
        ]
        for label, path in binaries:
            if os.path.isfile(path):
                _report("ok", label, path)
            else:
                _report("fail", label, f"Not found at {path}")
                ok = False

        if os.path.isdir(self.nunif_dir):
            _report("ok", "nunif directory", self.nunif_dir)
        else:
            _report("fail", "nunif directory", f"Not found at {self.nunif_dir}")
            ok = False

        if (
            _same_path(self.watch_dir, self.final_dir)
            or _same_path(self.watch_dir, self.work_dir)
            or _same_path(self.watch_dir, self.output_dir)
        ):
            _report("fail", "Folder collision", "watch_dir must differ from work_dir, output_dir, and final_dir!")
            ok = False

        for label, dpath in [
            ("work_dir", self.work_dir),
            ("output_dir", self.output_dir),
            ("watch_dir", self.watch_dir),
            ("final_dir", self.final_dir),
        ]:
            try:
                if label in ("work_dir", "output_dir"):
                    os.makedirs(dpath, exist_ok=True)
                if os.path.isdir(dpath):
                    _report("ok", f"Directory ({label})", dpath)
                else:
                    _report("warn", f"Directory ({label})", f"Not accessible right now: {dpath}")
            except Exception as e:
                _report("fail", f"Directory ({label})", str(e))
                ok = False

        if os.path.isfile(self.ffmpeg_bin):
            try:
                ver_out = subprocess.check_output(
                    [self.ffmpeg_bin, "-version"], text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL
                )
                _report("ok", "FFmpeg version", ver_out.splitlines()[0] if ver_out else "unknown")
            except Exception as e:
                _report("fail", "FFmpeg execution", str(e))
                ok = False

            try:
                flt = subprocess.check_output(
                    [self.ffmpeg_bin, "-hide_banner", "-filters"], text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL
                )
                if "libplacebo" in flt:
                    _report("ok", "FFmpeg filter: libplacebo", "HDR/Dolby Vision GPU tonemapping available")
                else:
                    _report("fail", "FFmpeg filter: libplacebo", "Missing! Install a full/gpl FFmpeg build with libplacebo.")
                    ok = False
            except Exception as e:
                _report("fail", "FFmpeg filter probe", str(e))
                ok = False

            try:
                enc = subprocess.check_output(
                    [self.ffmpeg_bin, "-hide_banner", "-encoders"], text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL
                )
                if "hevc_nvenc" in enc:
                    _report("ok", "FFmpeg encoder: hevc_nvenc", "10-bit NVENC available")
                else:
                    _report("fail", "FFmpeg encoder: hevc_nvenc", "Missing NVIDIA NVENC support in FFmpeg.")
                    ok = False
            except Exception as e:
                _report("fail", "FFmpeg encoder probe", str(e))
                ok = False

            vk_idx, vk_desc = self.detect_nvidia_vulkan_index()
            self.vulkan_gpu_idx = vk_idx
            if vk_desc:
                _report("ok", "Vulkan GPU", f"vk:{vk_idx} ({vk_desc})")
            else:
                _report("warn", "Vulkan GPU", "No NVIDIA Vulkan device auto-detected; falling back to vk:0")

        if os.path.isfile(self.python_bin) and os.path.isdir(self.nunif_dir):
            probe_code = (
                "import torch, iw3; avail = torch.cuda.is_available(); "
                "name = torch.cuda.get_device_name(0) if avail else 'None'; "
                "vram = round(torch.cuda.get_device_properties(0).total_memory / (1024**3), 1) if avail else 0; "
                "print(f'{avail}|{name}|{vram}')"
            )
            try:
                res = subprocess.run(
                    [self.python_bin, "-c", probe_code], cwd=self.nunif_dir,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, timeout=30
                )
                if res.returncode == 0 and "|" in res.stdout:
                    avail, name, vram = res.stdout.strip().splitlines()[-1].split("|")
                    if avail == "True":
                        self.detected_vram_gb = float(vram)
                        _report("ok", "PyTorch CUDA + iw3", f"{name} ({vram} GB VRAM)")
                        if self.detected_vram_gb < 12.0 and int(self.batch_size) > 2:
                            _report("warn", "VRAM hint", f"{vram} GB VRAM detected; consider setting batch_size=2 in config.json")
                    else:
                        _report("fail", "PyTorch CUDA", "CUDA not available in nunif Python environment")
                        ok = False
                else:
                    _report("fail", "PyTorch / iw3 import", res.stderr.strip().splitlines()[-1] if res.stderr else "Unknown error")
                    ok = False
            except Exception as e:
                _report("fail", "PyTorch / iw3 probe", str(e))
                ok = False

            has_hw, has_no_offload = self.probe_iw3_capabilities()
            caps = []
            if self.iw3_hwaccel and has_hw:
                caps.append(f"--hwaccel {self.iw3_hwaccel} (opt-in)")
            if has_no_offload:
                caps.append("--disable-frame-offload")
            if self.iw3_has_bt2020_pq:
                caps.append("bt2020-pq-tv")
            elif self.iw3_has_auto_cs:
                caps.append("colorspace:auto")
            if caps:
                _report("ok", "iw3 GPU capabilities", ", ".join(caps))
            else:
                _report("warn", "iw3 GPU capabilities", "Run nunif update.bat to unlock --disable-frame-offload & bt2020-pq-tv")

        se_mode, se_bin, se_ver = self.detect_subtitle_tool()
        if se_mode == "seconv":
            ver_suffix = f" ({se_ver})" if se_ver else ""
            _report("ok", "Subtitle Edit 5 CLI (seconv)", f"{se_bin}{ver_suffix}")
            if self.se_nocr_db:
                _report("ok", "Subtitle Edit nOCR DB", self.se_nocr_db)
            else:
                _report("warn", "Subtitle Edit nOCR DB", "No .nocr DB found in subtitle_edit_dir / Ocr/; PGS/VobSub nOCR requires Latin.nocr")
        elif se_mode == "se4":
            ver_suffix = f" ({se_ver})" if se_ver else ""
            _report("ok", "Subtitle Edit 4 (nOCR)", f"{se_bin}{ver_suffix}")
        elif se_mode == "se5_no_seconv":
            _report(
                "warn",
                f"Subtitle Edit 5 detected ({se_ver}) without seconv.exe",
                f"{se_bin} | SE 5 GUI cannot run '/convert' headless (would hang). "
                "Extract SeConv-Windows-x64.zip (seconv.exe + Latin.nocr) into subtitle_edit_dir, or point subtitle_edit_dir to an empty folder for SE 4.0.7 auto-download."
            )
        elif se_mode == "auto_download":
            _report("warn", "Subtitle Edit (nOCR)", "Not installed yet (will auto-download SE 4.0.7 Portable on startup)")
        else:
            _report("warn", "Subtitle Edit (nOCR)", "Not found; PGS/VobSub OCR will be skipped")

        if self.dovi_tool_bin and os.path.isfile(self.dovi_tool_bin):
            dovi_ver = ""
            try:
                vres = subprocess.run(
                    [self.dovi_tool_bin, "--version"],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, timeout=5
                )
                vlines = [l.strip() for l in ((vres.stdout or "") + "\n" + (vres.stderr or "")).splitlines() if l.strip()]
                if vlines:
                    dovi_ver = f" ({vlines[0]})"
            except Exception:
                pass
            _report("ok", "dovi_tool (optional HDR DV 8.1)", f"{self.dovi_tool_bin}{dovi_ver}")
        else:
            _report("info", "dovi_tool (optional HDR DV 8.1)", "Not installed -> 'hdr3d' tag will output HDR10 static metadata")

        if self.hdr10plus_tool_bin and os.path.isfile(self.hdr10plus_tool_bin):
            _report("ok", "hdr10plus_tool (optional HDR10+)", self.hdr10plus_tool_bin)
        else:
            _report("info", "hdr10plus_tool (optional HDR10+)", "Not installed -> 'hdr3d' tag will output HDR10 static metadata")

        if self.default_4kmax and self.default_4khsbs:
            _report("warn", "Default 3D format", "Both default_4kmax and default_4khsbs are true -> using 4kmax (7680x2160 Full-SBS)")
        elif self.default_4kmax:
            _report("ok", "Default 3D format", "Dual-4K Full-SBS (7680x2160, 4kmax)")
        elif self.default_4khsbs:
            _report("ok", "Default 3D format", "4K Half-SBS (3840x2160 16:9 auto-padded, 4khsbs -> AR glasses / 4K TV)")
        else:
            _report("ok", "Default 3D format", "1080p Full-SBS (3840x1080, standard)")

        if self.default_hdr:
            _report("ok", "Default color pipeline", "Native 10-bit HDR10 / Dolby Vision 8.1 ('default_hdr': true; use 'sdr' tag to force BT.709)")
        else:
            _report("ok", "Default color pipeline", "10-bit BT.709 SDR (use 'hdr3d' tag per file for native HDR10 / Dolby Vision 8.1)")

        if self.max_size_gb > 0 and self.max_size_gb_short > 0:
            _report(
                "ok",
                "Output size cap (Target-Bitrate VBR)",
                f"<= {self.max_size_short_minutes:g} min: ~{self.max_size_gb_short:g} GB | "
                f"> {self.max_size_short_minutes:g} min: ~{self.max_size_gb:g} GB (single-pass)"
            )
        elif self.max_size_gb > 0:
            _report("ok", "Output size cap (Target-Bitrate VBR)", f"Target <= {self.max_size_gb:g} GB (single-pass)")
        elif self.max_size_gb_short > 0:
            _report(
                "warn",
                "Output size cap (Target-Bitrate VBR)",
                f"<= {self.max_size_short_minutes:g} min: ~{self.max_size_gb_short:g} GB | > {self.max_size_short_minutes:g} min: unlimited"
            )
        else:
            _report(
                "ok",
                "Output size cap",
                f"Disabled (AQ Capped-CQ VBR: CRF {self.final_crf} / 4khsbs CRF {self.final_crf_4khsbs} / 4kmax CRF {self.final_crf_4kmax})"
            )

        if ok:
            print("[PRE-FLIGHT] All required checks passed.\n")
        else:
            print("[PRE-FLIGHT] One or more required prerequisites are missing. Fix the [FAIL] items above.\n")
        return ok

    # =========================================================
    # SETUP & HARDWARE HELPERS
    # =========================================================
    def detect_nvidia_vulkan_index(self):
        cmd = [
            self.ffmpeg_bin, "-hide_banner", "-v", "verbose", "-init_hw_device", "vulkan=vk",
            "-f", "lavfi", "-i", "nullsrc=d=0.1", "-frames:v", "1", "-f", "null", "-"
        ]
        try:
            res = subprocess.run(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL
            )
            in_listing = False
            for line in res.stderr.splitlines():
                if "GPU listing:" in line:
                    in_listing = True
                    continue
                if in_listing:
                    m = re.search(r"\]\s+(\d+):\s+(.+)$", line)
                    if not m:
                        break
                    idx, desc = m.group(1), m.group(2).strip()
                    if any(k in desc.lower() for k in ("nvidia", "geforce", "rtx")):
                        return idx, desc
        except Exception:
            pass
        return "0", ""

    def ensure_iw3_runner_script(self):
        try:
            with open(self.temp_iw3_runner, "w", encoding="utf-8") as f:
                f.write(IW3_RUNNER_CODE)
            return True
        except Exception:
            return False

    def ensure_subtitle_tools(self):
        se_mode, _, _ = self.detect_subtitle_tool()
        if se_mode != "auto_download":
            return
        os.makedirs(self.se_dir, exist_ok=True)
        zip_path = os.path.join(self.se_dir, "SE.zip")
        print("[SETUP] Downloading Subtitle Edit 4.0.7 Portable (nOCR)...")
        try:
            urllib.request.urlretrieve(SE_URL, zip_path)
            with zipfile.ZipFile(zip_path, "r") as zf:
                zf.extractall(self.se_dir)
            os.remove(zip_path)
            self.detect_subtitle_tool()
            print(" -> Subtitle Edit 4.0.7 installed.")
        except Exception as e:
            print(f" -> [WARN] Failed to download Subtitle Edit: {e}")

    @staticmethod
    def run_se_safe(cmd, timeout_sec=180):
        try:
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL
            )
        except Exception as e:
            return False, False, str(e)
        try:
            out, err = proc.communicate(timeout=timeout_sec)
            if proc.returncode == 0:
                return True, False, ""
            lines = [l.strip() for l in ((err or "") + "\n" + (out or "")).splitlines() if l.strip()]
            return False, False, lines[-1] if lines else f"exit code {proc.returncode}"
        except subprocess.TimeoutExpired:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL
                )
            else:
                proc.kill()
            try:
                proc.communicate(timeout=5)
            except Exception:
                pass
            return False, True, f"timed out after {timeout_sec}s"

    @staticmethod
    def run_mkvmerge_with_watchdog(cmd, out_path, stall_timeout_sec=60):
        try:
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                stdin=subprocess.DEVNULL
            )
        except Exception as e:
            return -1, False, [str(e)]

        output_lines = []
        out_lock = threading.Lock()
        last_pct_printed = [-1]

        def _drain(stream):
            buf = bytearray()
            try:
                while True:
                    ch = stream.read(1)
                    if not ch:
                        break
                    if ch in (b"\r", b"\n"):
                        if buf:
                            line = buf.decode("utf-8", errors="replace").strip()
                            buf.clear()
                            if line:
                                m_pct = re.search(r"(?:Progress|Fortschritt)\s*:\s*(\d+)%", line, re.IGNORECASE)
                                if m_pct:
                                    pct = int(m_pct.group(1))
                                    if pct != last_pct_printed[0]:
                                        last_pct_printed[0] = pct
                                        sys.stdout.write(f"\r    -> mkvmerge progress: {pct:3d}%")
                                        sys.stdout.flush()
                                else:
                                    with out_lock:
                                        output_lines.append(line)
                    else:
                        buf.extend(ch)
                if buf:
                    line = buf.decode("utf-8", errors="replace").strip()
                    if line:
                        with out_lock:
                            output_lines.append(line)
            except Exception:
                pass
            finally:
                try:
                    stream.close()
                except Exception:
                    pass

        t_out = threading.Thread(target=_drain, args=(proc.stdout,), daemon=True)
        t_err = threading.Thread(target=_drain, args=(proc.stderr,), daemon=True)
        t_out.start()
        t_err.start()

        last_size = -1
        last_growth = time.monotonic()
        stalled = False

        try:
            while proc.poll() is None:
                time.sleep(2)
                try:
                    cur_size = os.path.getsize(out_path) if os.path.exists(out_path) else 0
                except OSError:
                    cur_size = 0
                if cur_size > last_size:
                    last_size = cur_size
                    last_growth = time.monotonic()
                elif (time.monotonic() - last_growth) >= stall_timeout_sec:
                    stalled = True
                    if last_pct_printed[0] >= 0:
                        print()
                    gb_done = max(0, last_size) / (1024 ** 3)
                    print(f"    [WARN] mkvmerge stalled (no file growth for {stall_timeout_sec}s at {gb_done:.2f} GB) -> switching directly to fallback...")
                    if os.name == "nt":
                        subprocess.run(
                            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL
                        )
                    else:
                        proc.kill()
                    break
        except KeyboardInterrupt:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL
                )
            else:
                proc.kill()
            t_out.join(timeout=3)
            t_err.join(timeout=3)
            raise

        try:
            proc.wait(timeout=10)
        except Exception:
            pass
        t_out.join(timeout=5)
        t_err.join(timeout=5)
        if not stalled and last_pct_printed[0] >= 0:
            print()

        if stalled:
            if os.path.exists(out_path):
                try:
                    os.remove(out_path)
                except Exception:
                    pass
            return -999, True, output_lines

        return proc.returncode, False, output_lines

    def wrap_hdr_video_to_mkv(self, hdr_vid_path, orig_fps, hdr_mkv_colour_args):
        print(" -> [HDR-WRAP] Wrapping 3D HDR video into Video-Only MKV via mkvmerge (preserves dvcC/dvvC & SMPTE ST 2086)...")
        if os.path.exists(self.temp_hdr_wrapped_mkv):
            try:
                os.remove(self.temp_hdr_wrapped_mkv)
            except Exception:
                pass
        wrap_cmd = [self.mkvmerge_bin, "-o", self.temp_hdr_wrapped_mkv]
        if orig_fps:
            wrap_cmd.extend(["--default-duration", f"0:{orig_fps}p"])
        if hdr_mkv_colour_args:
            wrap_cmd.extend(hdr_mkv_colour_args)
        wrap_cmd.append(hdr_vid_path)
        rc, stalled, _ = self.run_mkvmerge_with_watchdog(wrap_cmd, self.temp_hdr_wrapped_mkv, stall_timeout_sec=60)
        if rc in (0, 1) and not stalled and os.path.isfile(self.temp_hdr_wrapped_mkv) and os.path.getsize(self.temp_hdr_wrapped_mkv) > 0:
            print("    [OK] Video-Only Dolby Vision / HDR10 MKV container ready for lossless audio mux.")
            return self.temp_hdr_wrapped_mkv
        return None

    def mux_with_ffmpeg_fallback(
        self, abs_input_video, abs_output_file, clean_movie_title, sub_tracks, strip_orig_subs,
        video_input_path=None, orig_fps=None, is_hdr_output=False, hdr_mkv_colour_args=None
    ):
        print(" -> [MUX-FALLBACK] Remuxing via FFmpeg lossless stream copy...")
        vid_src = video_input_path or self.temp_silent_3d

        if is_hdr_output and (vid_src.lower().endswith(".hevc") or hdr_mkv_colour_args):
            wrapped_mkv = self.wrap_hdr_video_to_mkv(vid_src, orig_fps, hdr_mkv_colour_args)
            if wrapped_mkv:
                vid_src = wrapped_mkv

        def _run_ff_mux(drop_src_subs=False):
            if os.path.exists(abs_output_file):
                try:
                    os.remove(abs_output_file)
                except Exception:
                    pass
            ff_cmd = [self.ffmpeg_bin, "-y", "-nostdin", "-hide_banner", "-v", "warning", "-stats"]
            if vid_src.lower().endswith(".hevc") and orig_fps:
                ff_cmd.extend(["-r", str(orig_fps)])
            ff_cmd.extend(["-i", vid_src, "-i", abs_input_video])
            for st in sub_tracks:
                ff_cmd.extend(["-i", st["path"]])

            ff_cmd.extend(["-map", "0:v:0", "-map", "1:a?"])
            if sub_tracks:
                for i in range(len(sub_tracks)):
                    ff_cmd.extend(["-map", f"{2 + i}:s:0"])
            elif not strip_orig_subs and not drop_src_subs:
                ff_cmd.extend(["-map", "1:s?"])

            ff_cmd.extend(["-map_chapters", "1", "-c", "copy", "-max_muxing_queue_size", "4096"])
            if is_hdr_output:
                ff_cmd.extend([
                    "-color_primaries", "bt2020", "-color_trc", "smpte2084",
                    "-colorspace", "bt2020nc", "-color_range", "tv",
                ])
            ff_cmd.extend(["-metadata", f"title={clean_movie_title}"])
            for i, st in enumerate(sub_tracks):
                disp = "default+forced" if st.get("default", False) else "forced"
                ff_cmd.extend([
                    f"-metadata:s:s:{i}", f"language={st['lang']}",
                    f"-metadata:s:s:{i}", f"title={st['title']}",
                    f"-disposition:s:{i}", disp,
                ])
            ff_cmd.append(abs_output_file)
            res = subprocess.run(ff_cmd, stdin=subprocess.DEVNULL)
            return res.returncode == 0 and os.path.isfile(abs_output_file) and os.path.getsize(abs_output_file) > 0

        if _run_ff_mux(drop_src_subs=False):
            print("    [OK] FFmpeg fallback mux completed.")
            return True
        if not sub_tracks and not strip_orig_subs:
            print("    [WARN] FFmpeg mux failed with source subtitles -> retrying without original subtitles...")
            if _run_ff_mux(drop_src_subs=True):
                print("    [OK] FFmpeg fallback mux completed (without source subtitles).")
                return True
        return False

    def ensure_vda_model(self, metric=False):
        os.makedirs(self.vda_checkpoint_dir, exist_ok=True)
        target_path = self.vda_metric_checkpoint_path if metric else self.vda_checkpoint_path
        target_url = VDA_METRIC_MODEL_URL if metric else VDA_MODEL_URL
        ckpt_name = os.path.basename(target_path)
        if not os.path.exists(target_path):
            print(f"\n[VDA-SETUP] Downloading '{ckpt_name}' (~1.35 GB)...")
            tmp_download = target_path + ".part"
            try:
                def _progress(b_num, b_size, t_size):
                    if t_size > 0:
                        pct = min(100.0, b_num * b_size * 100.0 / t_size)
                        mb_done = (b_num * b_size) // (1024 * 1024)
                        mb_tot = t_size // (1024 * 1024)
                        sys.stdout.write(f"\r    -> Download: {pct:5.1f}% ({mb_done} / {mb_tot} MB)")
                        sys.stdout.flush()

                urllib.request.urlretrieve(target_url, tmp_download, reporthook=_progress)
                print()
                shutil.move(tmp_download, target_path)
                return True
            except Exception as e:
                print(f"\n -> [ERROR] VDA model download failed: {e}")
                if os.path.exists(tmp_download):
                    try:
                        os.remove(tmp_download)
                    except Exception:
                        pass
                return False
        return True

    # =========================================================
    # FILE, TRANSFER RETRY, PROBE, HDR METADATA & CLEANUP UTILS
    # =========================================================
    @staticmethod
    def list_video_files(folder, ignore_temp=False):
        if not os.path.exists(folder):
            return []
        out = []
        try:
            for entry in os.listdir(folder):
                low = entry.lower()
                if not low.endswith(VIDEO_EXTS):
                    continue
                if ignore_temp and (low.startswith("temp_") or low.startswith("_tmp_") or low.startswith("test_")):
                    continue
                full = os.path.join(folder, entry)
                if os.path.isfile(full):
                    out.append(full)
        except Exception:
            pass
        return sorted(out)

    def _load_pending_transfers(self):
        if not os.path.isfile(self.pending_transfers_file):
            return []
        try:
            with open(self.pending_transfers_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def _save_pending_transfers(self, items):
        try:
            if items:
                with open(self.pending_transfers_file, "w", encoding="utf-8") as f:
                    json.dump(items, f, indent=2)
            elif os.path.exists(self.pending_transfers_file):
                os.remove(self.pending_transfers_file)
        except Exception:
            pass

    def _record_pending_transfer(self, source, destination):
        with self._transfer_lock:
            items = [it for it in self._load_pending_transfers() if not _same_path(it.get("src", ""), source)]
            items.append({"src": source, "dst": destination})
            self._save_pending_transfers(items)

    def _remove_pending_transfer(self, source):
        with self._transfer_lock:
            items = [it for it in self._load_pending_transfers() if not _same_path(it.get("src", ""), source)]
            self._save_pending_transfers(items)

    def background_move_to_final(self, source, destination):
        base = os.path.basename(source)
        if not os.path.isfile(source):
            self._remove_pending_transfer(source)
            return
        if _same_path(source, destination):
            print(f"\n[TRANSFER] Output already in final_dir: {base}")
            self._remove_pending_transfer(source)
            return

        self._record_pending_transfer(source, destination)
        part_dest = destination + ".part"
        retry_delays = (0, 5, 15, 30)

        for attempt, delay in enumerate(retry_delays, start=1):
            if delay > 0:
                print(f"\n[TRANSFER] Retry {attempt}/{len(retry_delays)} for {base} in {delay}s (waiting for NAS/SMB share)...")
                time.sleep(delay)
            else:
                print(f"\n[TRANSFER] Moving {base} to final destination...")
            try:
                os.makedirs(os.path.dirname(destination), exist_ok=True)
                if os.path.exists(part_dest):
                    try:
                        os.remove(part_dest)
                    except Exception:
                        pass
                shutil.copy2(source, part_dest)
                os.replace(part_dest, destination)
                os.remove(source)
                self._remove_pending_transfer(source)
                with self._transfer_lock:
                    self._sweep_failed_at.pop(os.path.normcase(os.path.abspath(source)), None)
                print(f"\n[TRANSFER] Completed: {base}")
                return
            except Exception as e:
                print(f"\n[TRANSFER] Attempt {attempt}/{len(retry_delays)} failed for {base}: {e}")
                if os.path.exists(part_dest):
                    try:
                        os.remove(part_dest)
                    except Exception:
                        pass

        with self._transfer_lock:
            self._sweep_failed_at[os.path.normcase(os.path.abspath(source))] = time.monotonic()
        print(f"\n[TRANSFER] Keeping {base} staged in {self.output_dir} -> will auto-retry in 5 min when final_dir is writable.")

    def sweep_orphaned_staged_outputs(self):
        if _same_path(self.output_dir, self.final_dir):
            return
        if self.active_transfer_thread is not None and self.active_transfer_thread.is_alive():
            return
        if not os.path.isdir(self.final_dir):
            return

        candidates = []
        seen = set()

        now_mono = time.monotonic()
        with self._transfer_lock:
            pending = list(self._load_pending_transfers())
            failed_snapshot = dict(self._sweep_failed_at)

        for it in pending:
            src = it.get("src", "")
            dst = it.get("dst", "")
            if src and dst and os.path.isfile(src):
                norm_s = os.path.normcase(os.path.abspath(src))
                if (now_mono - failed_snapshot.get(norm_s, -9999.0)) < 300.0:
                    seen.add(norm_s)
                    continue
                if norm_s not in seen and self.is_file_ready(src, wait_sec=1):
                    seen.add(norm_s)
                    candidates.append((src, dst))
            elif src and not os.path.exists(src):
                self._remove_pending_transfer(src)

        if self.output_suffix and os.path.isdir(self.output_dir):
            expected_tail = f" {self.output_suffix.lower()}.mkv"
            try:
                for entry in sorted(os.listdir(self.output_dir)):
                    if not entry.lower().endswith(expected_tail):
                        continue
                    src = os.path.join(self.output_dir, entry)
                    norm_s = os.path.normcase(os.path.abspath(src))
                    if (now_mono - failed_snapshot.get(norm_s, -9999.0)) < 300.0:
                        seen.add(norm_s)
                        continue
                    if norm_s not in seen and os.path.isfile(src) and self.is_file_ready(src, wait_sec=1):
                        seen.add(norm_s)
                        candidates.append((src, os.path.join(self.final_dir, entry)))
            except Exception:
                pass

        if candidates:
            def _sweep_worker(items):
                for s, d in items:
                    self.background_move_to_final(s, d)

            print(f"\n[SWEEP] Found {len(candidates)} staged output(s) waiting for transfer -> moving to final_dir...")
            self.active_transfer_thread = threading.Thread(target=_sweep_worker, args=(candidates,))
            self.active_transfer_thread.start()

    @staticmethod
    def has_nonzero_header(filepath, probe_bytes=64):
        try:
            with open(filepath, "rb") as f:
                head = f.read(probe_bytes)
            return len(head) > 0 and any(b != 0 for b in head)
        except OSError:
            return False

    @staticmethod
    def is_file_ready(filepath, wait_sec=5):
        try:
            s1 = os.stat(filepath)
            if s1.st_size <= 0:
                return False
            time.sleep(wait_sec)
            s2 = os.stat(filepath)
            if s1.st_size != s2.st_size or s1.st_mtime != s2.st_mtime:
                return False
            with open(filepath, "rb+"):
                pass
            return True
        except OSError:
            return False

    def get_video_duration(self, file_path):
        cmd = [
            self.ffprobe_bin, "-v", "error", "-select_streams", "V:0",
            "-show_entries", "stream=duration:stream_tags=DURATION:format=duration",
            "-of", "json", file_path
        ]
        try:
            data = json.loads(subprocess.check_output(cmd, text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL))
            streams = data.get("streams", [])
            if streams:
                st = streams[0]
                dur_str = st.get("duration")
                if dur_str and dur_str != "N/A" and float(dur_str) > 0:
                    return float(dur_str)
                tags = st.get("tags", {}) or {}
                tag_dur = tags.get("DURATION") or tags.get("duration")
                if tag_dur and ":" in str(tag_dur):
                    p = str(tag_dur).strip().split(":")
                    if len(p) == 3:
                        return int(p[0]) * 3600 + int(p[1]) * 60 + float(p[2])
            fmt_dur = (data.get("format", {}) or {}).get("duration")
            if fmt_dur and fmt_dur != "N/A" and float(fmt_dur) > 0:
                return float(fmt_dur)
        except Exception:
            pass
        return 0.0

    def get_video_frame_count(self, file_path):
        cmd = [
            self.ffprobe_bin, "-v", "error", "-select_streams", "V:0",
            "-show_entries", "stream=nb_frames,r_frame_rate,avg_frame_rate,duration:stream_tags:format=duration",
            "-of", "json", file_path
        ]
        try:
            data = json.loads(subprocess.check_output(cmd, text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL))
            streams = data.get("streams", [])
            if streams:
                st = streams[0]
                nb = str(st.get("nb_frames", "") or "").strip()
                if nb.isdigit() and int(nb) > 0:
                    return int(nb)
                tags = st.get("tags", {}) or {}
                for k, v in tags.items():
                    if str(k).lower().startswith("number_of_frames") and str(v).strip().isdigit():
                        val = int(str(v).strip())
                        if val > 0:
                            return val
                dur = self.get_video_duration(file_path)
                fps_s = self.get_video_fps(file_path)
                if dur > 0 and fps_s:
                    if "/" in str(fps_s):
                        n, d = map(float, str(fps_s).split("/"))
                        fps_f = (n / d) if d > 0 else 0.0
                    else:
                        fps_f = float(fps_s)
                    if fps_f > 0:
                        return int(round(dur * fps_f))
        except Exception:
            pass
        return 0

    def estimate_non_video_size_bytes(self, file_path, orig_dur):
        cmd = [self.ffprobe_bin, "-v", "error", "-show_streams", "-of", "json", file_path]
        total_bytes = 0
        try:
            streams = json.loads(
                subprocess.check_output(cmd, text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL)
            ).get("streams", [])
            for st in streams:
                ctype = str(st.get("codec_type", "")).lower()
                if ctype not in ("audio", "subtitle"):
                    continue
                tags = st.get("tags", {}) or {}
                track_bytes = 0
                for k, v in tags.items():
                    if str(k).lower().startswith("number_of_bytes") and str(v).strip().isdigit():
                        track_bytes = int(str(v).strip())
                        break
                if track_bytes <= 0 and orig_dur > 0:
                    bps = 0
                    br_raw = st.get("bit_rate")
                    if br_raw and str(br_raw).strip().isdigit():
                        bps = int(str(br_raw).strip())
                    else:
                        for k, v in tags.items():
                            kl = str(k).lower()
                            if (kl == "bps" or kl.startswith("bps-")) and str(v).strip().isdigit():
                                bps = int(str(v).strip())
                                break
                    if bps <= 0:
                        codec = str(st.get("codec_name", "")).lower()
                        profile = str(st.get("profile", "")).lower()
                        if ctype == "subtitle":
                            bps = 50000
                        elif any(x in codec for x in ("truehd", "mlp", "flac", "pcm")) or any(x in profile for x in ("dts-hd", "dts:x", "hra")):
                            bps = 6000000
                        elif "dts" in codec:
                            bps = 1536000
                        elif "eac3" in codec:
                            bps = 768000
                        elif "ac3" in codec:
                            bps = 640000
                        else:
                            bps = 384000
                    track_bytes = int((bps * orig_dur) / 8.0)
                total_bytes += track_bytes
        except Exception:
            if orig_dur > 0:
                total_bytes = int((2500000 * orig_dur) / 8.0)
        return total_bytes

    def compute_size_cap_plan(self, file_path, orig_dur, use_4kmax):
        if orig_dur <= 0:
            return None
        dur_min = orig_dur / 60.0
        if self.max_size_gb_short > 0 and dur_min <= self.max_size_short_minutes:
            cap_gb = self.max_size_gb_short
        elif self.max_size_gb > 0:
            cap_gb = self.max_size_gb
        else:
            return None

        non_video_bytes = self.estimate_non_video_size_bytes(file_path, orig_dur)
        cap_bytes_safe = cap_gb * 1_000_000_000.0 * 0.975
        min_video_bytes = max(250_000_000.0, cap_gb * 1_000_000_000.0 * 0.35)
        video_budget_bytes = max(min_video_bytes, cap_bytes_safe - non_video_bytes)

        hard_max_kbps = 80000 if use_4kmax else 60000
        target_kbps = int((video_budget_bytes * 8.0) / (orig_dur * 1000.0))
        target_kbps = max(4000, min(hard_max_kbps, target_kbps))
        maxrate_kbps = max(target_kbps, min(hard_max_kbps, int(round(target_kbps * 1.35))))
        bufsize_kbps = min(hard_max_kbps * 2, max(maxrate_kbps * 2, target_kbps * 2))

        return {
            "cap_gb": cap_gb,
            "audio_gb": round(non_video_bytes / 1_000_000_000.0, 2),
            "target_kbps": target_kbps,
            "maxrate_kbps": maxrate_kbps,
            "bufsize_kbps": bufsize_kbps,
        }

    def get_video_fps(self, file_path):
        cmd = [
            self.ffprobe_bin, "-v", "error", "-select_streams", "V:0",
            "-show_entries", "stream=r_frame_rate,avg_frame_rate",
            "-of", "json", file_path
        ]
        try:
            streams = json.loads(
                subprocess.check_output(cmd, text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL)
            ).get("streams", [])
            if streams:
                st = streams[0]
                for field in ("r_frame_rate", "avg_frame_rate"):
                    out = str(st.get(field, "") or "").strip()
                    if "/" in out:
                        num, den = map(int, out.split("/"))
                        if num > 0 and den > 0 and (10.0 <= (num / den) <= 125.0):
                            return str(num) if den == 1 else f"{num}/{den}"
                    elif out and (10.0 <= float(out) <= 125.0):
                        return out
        except Exception:
            pass
        return None

    def get_video_dimensions(self, file_path):
        cmd = [self.ffprobe_bin, "-v", "error", "-select_streams", "V:0", "-show_streams", "-of", "json", file_path]
        try:
            streams = json.loads(
                subprocess.check_output(cmd, text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL)
            ).get("streams", [])
            if streams:
                st = streams[0]
                w, h = int(st.get("width", 0) or 0), int(st.get("height", 0) or 0)
                for sd in (st.get("side_data_list") or []):
                    if "crop" in str(sd.get("side_data_type", "")).lower():
                        cw = w - int(sd.get("crop_left", 0) or 0) - int(sd.get("crop_right", 0) or 0)
                        ch = h - int(sd.get("crop_top", 0) or 0) - int(sd.get("crop_bottom", 0) or 0)
                        if 0 < cw <= w and 0 < ch <= h and (cw < w or ch < h):
                            print(f"    Container Clean-Aperture (clap) ignored ({cw}x{ch}) -> using full coded {w}x{h} for Smart-Crop")
                        break
                if w > 0 and h > 0:
                    return w, h
        except Exception:
            pass
        return 1920, 1080

    def analyze_video(self, file_path):
        is_4k, is_hdr, needs_recode, is_mvhevc = False, False, False, False
        cmd = [self.ffprobe_bin, "-v", "error", "-select_streams", "V:0", "-show_streams", "-of", "json", file_path]
        try:
            streams = json.loads(
                subprocess.check_output(cmd, text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL)
            ).get("streams", [])
            if streams:
                st = streams[0]
                if int(st.get("width", 0) or 0) > 2560 or int(st.get("height", 0) or 0) > 1440:
                    is_4k = True
                codec = str(st.get("codec_name", "")).lower()
                if "vc1" in codec or "mpeg2" in codec:
                    needs_recode = True
                profile = str(st.get("profile", "")).lower()
                codec_tag = str(st.get("codec_tag_string", "")).lower()
                trc = str(st.get("color_transfer", "")).lower()
                primaries = str(st.get("color_primaries", "")).lower()
                space = str(st.get("color_space", "")).lower()
                side_data_str = json.dumps(st.get("side_data_list", [])).lower()
                if "multiview" in profile or ("stereo3d" in side_data_str and "multiview" in side_data_str):
                    is_mvhevc = True
                if (
                    trc in ("smpte2084", "arib-std-b67")
                    or primaries == "bt2020"
                    or codec_tag in ("dvh1", "dvhe", "dav1")
                    or "ipt" in space
                    or "dovi" in side_data_str
                    or "dolby vision" in side_data_str
                    or "hdr10" in side_data_str
                ):
                    is_hdr = True
        except Exception:
            pass
        return is_4k, is_hdr, needs_recode, is_mvhevc

    @staticmethod
    def _parse_rational(val):
        if val is None:
            return None
        s = str(val).strip()
        if not s:
            return None
        try:
            if "/" in s:
                n, d = s.split("/", 1)
                d_f = float(d)
                return (float(n) / d_f) if d_f != 0.0 else None
            return float(s)
        except Exception:
            return None

    def analyze_hdr_metadata(self, file_path):
        meta = {
            "codec_name": "",
            "codec_tag": "",
            "profile": "",
            "color_trc": "",
            "color_space": "",
            "color_primaries": "",
            "dv_profile": 0,
            "dv_compat_id": -1,
            "has_dovi_rpu": False,
            "has_hdr10plus": False,
            "mastering_display": None,
            "max_cll": 0,
            "max_fall": 0,
            "l6_max_mdl": 0.0,
            "l6_min_mdl": 0.0,
        }
        cmd = [
            self.ffprobe_bin, "-v", "error", "-select_streams", "V:0",
            "-read_intervals", "%+#10", "-show_streams", "-show_frames",
            "-of", "json", file_path
        ]
        try:
            data = json.loads(
                subprocess.check_output(cmd, text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL)
            )
            all_side_data = []
            streams = data.get("streams", [])
            if streams:
                st = streams[0]
                meta["codec_name"] = str(st.get("codec_name", "")).lower()
                meta["codec_tag"] = str(st.get("codec_tag_string", "")).lower()
                meta["profile"] = str(st.get("profile", "")).lower()
                meta["color_trc"] = str(st.get("color_transfer", "")).lower()
                meta["color_space"] = str(st.get("color_space", "")).lower()
                meta["color_primaries"] = str(st.get("color_primaries", "")).lower()
                if meta["codec_tag"] in ("dvh1", "dvhe", "dav1"):
                    meta["has_dovi_rpu"] = True
                all_side_data.extend(st.get("side_data_list") or [])
            for fr in (data.get("frames") or []):
                all_side_data.extend(fr.get("side_data_list") or [])

            for sd in all_side_data:
                sdt = str(sd.get("side_data_type", "")).lower()
                if "dovi configuration" in sdt:
                    p = int(sd.get("dv_profile", 0) or 0)
                    if p > 0:
                        meta["dv_profile"] = p
                        meta["has_dovi_rpu"] = True
                    c_id = sd.get("dv_bl_signal_compatibility_id")
                    if c_id is not None:
                        meta["dv_compat_id"] = int(c_id)
                elif "dolby vision" in sdt:
                    meta["has_dovi_rpu"] = True
                    if meta["dv_profile"] == 0:
                        p = int(sd.get("dv_profile", 0) or sd.get("dovi_profile", 0) or 0)
                        if p > 0:
                            meta["dv_profile"] = p
                elif "smpte2094-40" in sdt or "hdr10+" in sdt:
                    meta["has_hdr10plus"] = True
                elif "mastering display" in sdt and meta["mastering_display"] is None:
                    rx = self._parse_rational(sd.get("red_x"))
                    ry = self._parse_rational(sd.get("red_y"))
                    gx = self._parse_rational(sd.get("green_x"))
                    gy = self._parse_rational(sd.get("green_y"))
                    bx = self._parse_rational(sd.get("blue_x"))
                    by = self._parse_rational(sd.get("blue_y"))
                    wx = self._parse_rational(sd.get("white_point_x"))
                    wy = self._parse_rational(sd.get("white_point_y"))
                    min_l = self._parse_rational(sd.get("min_luminance"))
                    max_l = self._parse_rational(sd.get("max_luminance"))
                    md = {}
                    if all(v is not None and 0.0 <= v <= 1.0 for v in (rx, ry, gx, gy, bx, by)):
                        md["chroma"] = f"{rx:.5f},{ry:.5f},{gx:.5f},{gy:.5f},{bx:.5f},{by:.5f}"
                    if wx is not None and wy is not None and 0.0 < wx <= 1.0 and 0.0 < wy <= 1.0:
                        md["white"] = f"{wx:.5f},{wy:.5f}"
                    if max_l is not None and max_l > 0.0:
                        md["max_lum"] = f"{max_l:.4f}"
                    if min_l is not None and min_l >= 0.0:
                        md["min_lum"] = f"{min_l:.6f}"
                    if md:
                        meta["mastering_display"] = md
                elif "content light level" in sdt:
                    m_c = int(sd.get("max_content", 0) or 0)
                    m_a = int(sd.get("max_average", 0) or 0)
                    if m_c > 0:
                        meta["max_cll"] = m_c
                    if m_a > 0:
                        meta["max_fall"] = m_a

            # Infer Profile 20 on MP4/MOV Multiview dvh1 / IPTPQc2 streams when container omits dvcC/dvvC record
            if "multiview" in meta["profile"] and (meta["has_dovi_rpu"] or "ipt" in meta["color_space"]):
                meta["has_dovi_rpu"] = True
                if meta["dv_profile"] == 0:
                    meta["dv_profile"] = 20
        except Exception as e:
            print(f"    [WARN] HDR metadata probe warning: {e}")
        return meta

    @staticmethod
    def _should_zero_dovi_l5(use_4khsbs, use_4kmax, orig_w, orig_h, detected_crop, is_imax):
        # 1080p Full-SBS (height 1080 vs 2160) and 4kmax (width 7680 vs 3840) always change pixel canvas dimensions
        if not use_4khsbs or use_4kmax:
            return True
        # Only 3840x2160 -> 3840x2160 4khsbs without horizontal pillarbox can keep original 2D L5 top/bottom offsets
        if orig_w != 3840 or orig_h != 2160 or is_imax:
            return True
        if detected_crop:
            cw, ch, cx, cy = map(int, detected_crop.split(":"))
            if cw != 3840 or cx != 0:
                return True
            expected_cy = ((2160 - ch) // 2) & ~1
            if abs(cy - expected_cy) > 2:
                return True
        return False

    @staticmethod
    def build_mkvmerge_hdr_colour_args(hdr_meta):
        args = [
            "--colour-matrix-coefficients", "0:9",
            "--colour-range", "0:1",
            "--colour-transfer-characteristics", "0:16",
            "--colour-primaries", "0:9",
            "--colour-bits-per-channel", "0:10",
        ]
        meta = hdr_meta or {}
        md = dict(meta.get("mastering_display") or {})
        dv_prof = meta.get("dv_profile", 0)
        is_ipt_src = (dv_prof in (5, 20) or "ipt" in str(meta.get("color_space", "")).lower() or bool(meta.get("is_mvhevc")))
        if not md and is_ipt_src:
            # Profile 5 / Profile 20 IPTPQc2 streams lack static HDR10 SEI -> use RPU Level6 / source_max_pq + Display P3 / D65 ST 2086 fallback
            l6_max = float(meta.get("l6_max_mdl", 0.0) or 0.0)
            l6_min = float(meta.get("l6_min_mdl", 0.0) or 0.0)
            rpu_nits = float(meta.get("rpu_nits", 0.0) or 0.0)
            if 100.0 <= l6_max <= 10000.0:
                max_lum_val = f"{l6_max:.4f}"
            else:
                max_lum_val = "4000.0000" if rpu_nits > 1500.0 else "1000.0000"
            min_lum_val = f"{l6_min:.6f}" if (0.0 < l6_min <= 1.0) else "0.000100"
            md = {
                "chroma": "0.68000,0.32000,0.26500,0.69000,0.15000,0.06000",
                "white": "0.31270,0.32900",
                "max_lum": max_lum_val,
                "min_lum": min_lum_val,
            }
        if md.get("chroma"):
            args.extend(["--chromaticity-coordinates", f"0:{md['chroma']}"])
        if md.get("white"):
            args.extend(["--white-colour-coordinates", f"0:{md['white']}"])
        if md.get("max_lum"):
            args.extend(["--max-luminance", f"0:{md['max_lum']}"])
        if md.get("min_lum"):
            args.extend(["--min-luminance", f"0:{md['min_lum']}"])
        if meta.get("max_cll", 0) > 0:
            args.extend(["--max-content-light", f"0:{int(meta['max_cll'])}"])
        if meta.get("max_fall", 0) > 0:
            args.extend(["--max-frame-light", f"0:{int(meta['max_fall'])}"])
        return args

    def inspect_and_sync_dovi_rpu(self, hdr_meta, target_video_path=None):
        if not (self.dovi_tool_bin and os.path.isfile(self.dovi_tool_bin)):
            return
        if not (os.path.isfile(self.temp_dovi_rpu) and os.path.getsize(self.temp_dovi_rpu) > 64):
            return

        # 1) Enrich HDR10 metadata (Level6 MaxCLL/MaxFALL/MDL & source_max_pq) from RPU frame 0 when absent in container
        if hdr_meta is not None:
            try:
                f0_res = subprocess.run(
                    [self.dovi_tool_bin, "info", "-i", self.temp_dovi_rpu, "-f", "0"],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, timeout=15
                )
                f0_txt = f0_res.stdout or ""
                if f0_txt:
                    if float(hdr_meta.get("rpu_nits", 0.0) or 0.0) <= 0.0:
                        m_pq = re.search(r'"source_max_pq"\s*:\s*(\d+)', f0_txt)
                        if m_pq:
                            nits_val = self.pq_12bit_to_nits(int(m_pq.group(1)))
                            if 10.0 <= nits_val <= 10000.0:
                                hdr_meta["rpu_nits"] = nits_val
                    if int(hdr_meta.get("max_cll", 0) or 0) <= 0:
                        m_cll = re.search(r'"max_content_light_level"\s*:\s*(\d+)', f0_txt)
                        if m_cll and int(m_cll.group(1)) > 0:
                            hdr_meta["max_cll"] = int(m_cll.group(1))
                    if int(hdr_meta.get("max_fall", 0) or 0) <= 0:
                        m_fall = re.search(r'"max_frame_average_light_level"\s*:\s*(\d+)', f0_txt)
                        if m_fall and int(m_fall.group(1)) > 0:
                            hdr_meta["max_fall"] = int(m_fall.group(1))
                    if float(hdr_meta.get("l6_max_mdl", 0.0) or 0.0) <= 0.0:
                        m_max_m = re.search(r'"max_display_mastering_luminance"\s*:\s*(\d+)', f0_txt)
                        if m_max_m:
                            v_max = float(m_max_m.group(1))
                            if 100.0 <= v_max <= 10000.0:
                                hdr_meta["l6_max_mdl"] = v_max
                    if float(hdr_meta.get("l6_min_mdl", 0.0) or 0.0) <= 0.0:
                        m_min_m = re.search(r'"min_display_mastering_luminance"\s*:\s*(\d+)', f0_txt)
                        if m_min_m:
                            v_min = int(m_min_m.group(1))
                            if 1 <= v_min <= 10000:
                                hdr_meta["l6_min_mdl"] = v_min / 10000.0
            except Exception:
                pass

        # 2) Deduplicate dual-layer MV-HEVC RPUs (where both nuh_layer_id=0 and 1 carried UNSPEC62 -> 2x video frames)
        if target_video_path and os.path.isfile(target_video_path):
            try:
                sum_res = subprocess.run(
                    [self.dovi_tool_bin, "info", "-s", "-i", self.temp_dovi_rpu],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, timeout=20
                )
                sum_txt = (sum_res.stdout or "") + "\n" + (sum_res.stderr or "")
                m_fr = re.search(r"Frames\s*:\s*(\d+)", sum_txt, re.IGNORECASE)
                if m_fr:
                    rpu_frames = int(m_fr.group(1))
                    vid_frames = self.get_video_frame_count(target_video_path)
                    tol = max(16, int(vid_frames * 0.003)) if vid_frames > 0 else 0
                    if rpu_frames > 0 and vid_frames > 0 and abs(rpu_frames - 2 * vid_frames) <= tol:
                        print(f" -> [HDR-DOVI] Dual-layer MV-HEVC RPU detected ({rpu_frames} RPUs vs {vid_frames} video frames) -> deduplicating 2x -> 1x...")
                        with open(self.temp_rpu_edit_json, "w", encoding="utf-8") as jf:
                            json.dump({"remove": [str(i) for i in range(1, rpu_frames, 2)]}, jf)
                        if os.path.exists(self.temp_dovi_rpu_dedup):
                            try:
                                os.remove(self.temp_dovi_rpu_dedup)
                            except Exception:
                                pass
                        ed_res = subprocess.run(
                            [self.dovi_tool_bin, "editor", "-i", self.temp_dovi_rpu, "-j", self.temp_rpu_edit_json, "-o", self.temp_dovi_rpu_dedup],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL
                        )
                        if ed_res.returncode == 0 and os.path.isfile(self.temp_dovi_rpu_dedup) and os.path.getsize(self.temp_dovi_rpu_dedup) > 64:
                            os.replace(self.temp_dovi_rpu_dedup, self.temp_dovi_rpu)
                            print(f"    [OK] Deduplicated RPU to {rpu_frames // 2} frames (1:1 frame-synced).")
                        else:
                            print("    [WARN] RPU deduplication via dovi_tool editor failed -> keeping extracted RPU.")
                        if os.path.exists(self.temp_rpu_edit_json):
                            try:
                                os.remove(self.temp_rpu_edit_json)
                            except Exception:
                                pass
            except Exception as e:
                print(f"    [WARN] RPU frame-sync check warning: {e}")

    def _pipe_hevc_to_metadata_tool(self, abs_input_video, tool_cmd, out_path, label):
        if os.path.exists(out_path):
            try:
                os.remove(out_path)
            except Exception:
                pass
        try:
            ff_proc = subprocess.Popen(
                [
                    self.ffmpeg_bin, "-nostdin", "-hide_banner", "-v", "error",
                    "-i", abs_input_video, "-map", "0:V:0", "-c:v", "copy",
                    "-bsf:v", "hevc_mp4toannexb", "-f", "hevc", "-",
                ],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL
            )
            ff_err_chunks = []

            def _drain_ff_err(stream):
                try:
                    data = stream.read()
                    if data:
                        ff_err_chunks.append(data.decode("utf-8", errors="replace"))
                except Exception:
                    pass
                finally:
                    try:
                        stream.close()
                    except Exception:
                        pass

            t_ff_err = threading.Thread(target=_drain_ff_err, args=(ff_proc.stderr,), daemon=True)
            t_ff_err.start()

            tool_proc = subprocess.Popen(
                tool_cmd, stdin=ff_proc.stdout,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace"
            )
            if ff_proc.stdout:
                ff_proc.stdout.close()
            t_out, t_err = tool_proc.communicate()
            ff_proc.wait()
            t_ff_err.join(timeout=5)

            out_size = os.path.getsize(out_path) if os.path.isfile(out_path) else 0
            if tool_proc.returncode == 0 and out_size > 64:
                return True

            stderr_lines = [l.strip() for l in (t_err or "").splitlines() if l.strip()]
            stdout_lines = [l.strip() for l in (t_out or "").splitlines() if l.strip()]
            ff_err_lines = [l.strip() for l in "".join(ff_err_chunks).splitlines() if l.strip()]

            detail_parts = [f"rc={tool_proc.returncode}", f"size={out_size} B"]
            if stderr_lines:
                detail_parts.append(f"stderr: {' | '.join(stderr_lines[-2:])}")
            elif tool_proc.returncode == 0 and out_size <= 64:
                detail_parts.append("no valid metadata NALUs written from HEVC bitstream")
                if stdout_lines:
                    detail_parts.append(f"stdout: {stdout_lines[-1]}")
            elif stdout_lines:
                detail_parts.append(f"stdout: {stdout_lines[-1]}")
            if ff_err_lines:
                detail_parts.append(f"ffmpeg: {ff_err_lines[-1]}")

            print(f"    [WARN] {label} extraction failed ({'; '.join(detail_parts)})")
            if label == "dovi_tool" and any(k in " ".join(stderr_lines).lower() for k in ("level 253", "unknown metadata", "invalid rpu", "cmv4")):
                print("    [HINT] Update dovi_tool.exe to v2.3.4+ for 2026 CM v4.0 / Level 253 Dolby Vision WEB-DLs.")
        except Exception as e:
            print(f"    [WARN] {label} extraction error: {e}")
        if os.path.exists(out_path):
            try:
                os.remove(out_path)
            except Exception:
                pass
        return False

    def extract_hdr_dynamic_metadata(self, abs_input_video, hdr_meta, crop_active):
        if not hdr_meta or hdr_meta.get("codec_name") != "hevc":
            return

        if hdr_meta.get("has_dovi_rpu"):
            if self.dovi_tool_bin and os.path.isfile(self.dovi_tool_bin):
                if not (os.path.isfile(self.temp_dovi_rpu) and os.path.getsize(self.temp_dovi_rpu) > 64):
                    dv_prof = hdr_meta.get("dv_profile", 0)
                    dv_compat = hdr_meta.get("dv_compat_id", -1)
                    c_space = str(hdr_meta.get("color_space", "")).lower()
                    is_mvhevc = bool(hdr_meta.get("is_mvhevc", False))
                    is_native_p81 = (not is_mvhevc and dv_prof == 8 and dv_compat in (-1, 1))
                    is_dv_p5 = (not is_mvhevc and (dv_prof == 5 or (dv_prof == 0 and "ipt" in c_space)))
                    is_dv_p20 = (dv_prof == 20 or is_mvhevc)
                    plain_cmd = [self.dovi_tool_bin, "extract-rpu", "-", "-o", self.temp_dovi_rpu]

                    def _build_mode_cmd(mode_str, use_crop):
                        cmd = [self.dovi_tool_bin, "-m", str(mode_str)]
                        if use_crop:
                            cmd.append("-c")
                        cmd.extend(["extract-rpu", "-", "-o", self.temp_dovi_rpu])
                        return cmd

                    if is_native_p81 and not crop_active:
                        print(" -> [HDR-DOVI] Extracting native Dolby Vision Profile 8.1 RPU (bit-exact plain copy, no -m 2)...")
                        if self._pipe_hevc_to_metadata_tool(abs_input_video, plain_cmd, self.temp_dovi_rpu, "dovi_tool"):
                            print("    [OK] Dolby Vision Profile 8.1 RPU extracted.")
                    elif is_native_p81 and crop_active:
                        crop_cmd = [self.dovi_tool_bin, "-c", "extract-rpu", "-", "-o", self.temp_dovi_rpu]
                        print(" -> [HDR-DOVI] Extracting native Dolby Vision Profile 8.1 RPU (L5 active-area zeroed, no -m 2)...")
                        if self._pipe_hevc_to_metadata_tool(abs_input_video, crop_cmd, self.temp_dovi_rpu, "dovi_tool"):
                            print("    [OK] Dolby Vision Profile 8.1 RPU extracted.")
                        else:
                            print(" -> [HDR-DOVI] Retrying Profile 8.1 RPU via -m 2 -c fallback...")
                            if self._pipe_hevc_to_metadata_tool(abs_input_video, _build_mode_cmd("2", True), self.temp_dovi_rpu, "dovi_tool"):
                                print("    [OK] Dolby Vision Profile 8.1 RPU extracted (-m 2 -c fallback).")
                    elif is_dv_p5:
                        crop_str = " (L5 active-area zeroed)" if crop_active else ""
                        print(f" -> [HDR-DOVI] Converting Dolby Vision Profile 5 (IPTPQc2) -> Profile 8.1 (-m 3){crop_str}...")
                        if self._pipe_hevc_to_metadata_tool(abs_input_video, _build_mode_cmd("3", crop_active), self.temp_dovi_rpu, "dovi_tool"):
                            print("    [OK] Dolby Vision Profile 5 -> Profile 8.1 RPU extracted.")
                        elif crop_active:
                            print(" -> [HDR-DOVI] Retrying Profile 5 -> Profile 8.1 (-m 3) without -c...")
                            if self._pipe_hevc_to_metadata_tool(abs_input_video, _build_mode_cmd("3", False), self.temp_dovi_rpu, "dovi_tool"):
                                print("    [OK] Dolby Vision Profile 5 -> Profile 8.1 RPU extracted (without -c).")
                    elif is_dv_p20:
                        is_p20_ipt = (dv_compat in (-1, 0) or "ipt" in c_space)
                        primary_mode, secondary_mode = ("3", "2") if is_p20_ipt else ("2", "3")
                        crop_str = " (L5 active-area zeroed)" if crop_active else ""
                        p_label = f"Profile {dv_prof or 20}" + (f".{dv_compat}" if dv_compat >= 0 else "")
                        attempts = [(primary_mode, crop_active)]
                        if crop_active:
                            attempts.append((primary_mode, False))
                        attempts.append((secondary_mode, crop_active))
                        if crop_active:
                            attempts.append((secondary_mode, False))

                        extracted_p20 = False
                        for idx_att, (m_val, use_c) in enumerate(attempts):
                            c_note = " + -c" if use_c else ""
                            if idx_att == 0:
                                print(f" -> [HDR-DOVI] Converting MV-HEVC {p_label} -> Profile 8.1 (-m {m_val}){crop_str}...")
                            else:
                                print(f" -> [HDR-DOVI] Retrying MV-HEVC {p_label} -> Profile 8.1 (-m {m_val}{c_note})...")
                            if self._pipe_hevc_to_metadata_tool(abs_input_video, _build_mode_cmd(m_val, use_c), self.temp_dovi_rpu, "dovi_tool"):
                                print(f"    [OK] MV-HEVC {p_label} -> Profile 8.1 RPU extracted (-m {m_val}{c_note}).")
                                extracted_p20 = True
                                break
                        if not extracted_p20:
                            print(" -> [HDR-INFO] MV-HEVC Profile 20 RPU conversion unavailable -> preserving clean 10-bit HDR10 PQ output.")
                    else:
                        dovi_cmd = _build_mode_cmd("2", crop_active)
                        prof_str = f"Profile {dv_prof or '?'} -> Profile 8.1"
                        crop_str = " (L5 active-area zeroed)" if crop_active else ""
                        print(f" -> [HDR-DOVI] Extracting Dolby Vision RPU ({prof_str}){crop_str}...")
                        if self._pipe_hevc_to_metadata_tool(abs_input_video, dovi_cmd, self.temp_dovi_rpu, "dovi_tool"):
                            print("    [OK] Dolby Vision Profile 8.1 RPU extracted.")
                        elif dv_prof == 8 and not crop_active:
                            print(" -> [HDR-DOVI] Retrying Profile 8 RPU via plain bit-exact extract (fallback without -m 2)...")
                            if self._pipe_hevc_to_metadata_tool(abs_input_video, plain_cmd, self.temp_dovi_rpu, "dovi_tool"):
                                print("    [OK] Dolby Vision Profile 8.1 RPU extracted (plain fallback).")
            else:
                print(" -> [HDR-INFO] Dolby Vision detected, but dovi_tool.exe not installed -> preserving 10-bit HDR10 static metadata.")

        if hdr_meta.get("has_hdr10plus"):
            if self.hdr10plus_tool_bin and os.path.isfile(self.hdr10plus_tool_bin):
                if not (os.path.isfile(self.temp_hdr10plus_json) and os.path.getsize(self.temp_hdr10plus_json) > 64):
                    h10p_cmd = [self.hdr10plus_tool_bin, "extract", "-", "-o", self.temp_hdr10plus_json]
                    print(" -> [HDR10+] Extracting SMPTE 2094-40 dynamic HDR10+ metadata...")
                    if self._pipe_hevc_to_metadata_tool(abs_input_video, h10p_cmd, self.temp_hdr10plus_json, "hdr10plus_tool"):
                        print("    [OK] HDR10+ dynamic metadata JSON extracted.")
            else:
                print(" -> [HDR-INFO] HDR10+ detected, but hdr10plus_tool.exe not installed -> preserving 10-bit HDR10 static metadata.")

    def prepare_hdr_video_for_mux(self, hdr_meta, crop_active, abs_input_video):
        self.extract_hdr_dynamic_metadata(abs_input_video, hdr_meta, crop_active)
        self.inspect_and_sync_dovi_rpu(hdr_meta, target_video_path=self.temp_silent_3d)

        has_rpu = os.path.isfile(self.temp_dovi_rpu) and os.path.getsize(self.temp_dovi_rpu) > 64
        has_h10p = os.path.isfile(self.temp_hdr10plus_json) and os.path.getsize(self.temp_hdr10plus_json) > 64

        vui_bsf = "hevc_metadata=colour_primaries=9:transfer_characteristics=16:matrix_coefficients=9:video_full_range_flag=0"

        if has_rpu or has_h10p:
            print(" -> [HDR-INJECT] Extracting 3D HEVC bitstream & stamping BT.2020/PQ VUI...")
            if os.path.exists(self.temp_raw_hevc):
                try:
                    os.remove(self.temp_raw_hevc)
                except Exception:
                    pass
            ext_res = subprocess.run(
                [
                    self.ffmpeg_bin, "-y", "-nostdin", "-hide_banner", "-v", "error",
                    "-i", self.temp_silent_3d, "-map", "0:V:0", "-c:v", "copy",
                    "-bsf:v", f"hevc_mp4toannexb,{vui_bsf}", "-f", "hevc", self.temp_raw_hevc,
                ],
                stdin=subprocess.DEVNULL
            )
            if ext_res.returncode == 0 and os.path.isfile(self.temp_raw_hevc) and os.path.getsize(self.temp_raw_hevc) > 0:
                cur_hevc = self.temp_raw_hevc
                injected_labels = []

                if has_h10p and self.hdr10plus_tool_bin:
                    print(" -> [HDR10+] Re-injecting dynamic HDR10+ metadata into 3D HEVC stream...")
                    if os.path.exists(self.temp_hdr10p_hevc):
                        try:
                            os.remove(self.temp_hdr10p_hevc)
                        except Exception:
                            pass
                    h_res = subprocess.run(
                        [self.hdr10plus_tool_bin, "inject", "-i", cur_hevc, "-j", self.temp_hdr10plus_json, "-o", self.temp_hdr10p_hevc],
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL
                    )
                    if h_res.returncode == 0 and os.path.isfile(self.temp_hdr10p_hevc) and os.path.getsize(self.temp_hdr10p_hevc) > 0:
                        if cur_hevc != self.temp_hdr10p_hevc and os.path.exists(cur_hevc):
                            try:
                                os.remove(cur_hevc)
                            except Exception:
                                pass
                        cur_hevc = self.temp_hdr10p_hevc
                        injected_labels.append("HDR10+")
                    else:
                        h_err = [l.strip() for l in (h_res.stderr or "").splitlines() if l.strip()]
                        h_detail = f" (rc={h_res.returncode}; stderr: {h_err[-1]})" if h_err else f" (rc={h_res.returncode})"
                        print(f"    [WARN] HDR10+ injection failed{h_detail} -> continuing without dynamic HDR10+ SEI.")

                if has_rpu and self.dovi_tool_bin:
                    print(" -> [HDR-DOVI] Re-injecting Dolby Vision Profile 8.1 RPU into 3D HEVC stream...")
                    if os.path.exists(self.temp_dovi_hevc):
                        try:
                            os.remove(self.temp_dovi_hevc)
                        except Exception:
                            pass
                    d_res = subprocess.run(
                        [self.dovi_tool_bin, "inject-rpu", "-i", cur_hevc, "--rpu-in", self.temp_dovi_rpu, "-o", self.temp_dovi_hevc],
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL
                    )
                    if d_res.returncode == 0 and os.path.isfile(self.temp_dovi_hevc) and os.path.getsize(self.temp_dovi_hevc) > 0:
                        if cur_hevc != self.temp_dovi_hevc and os.path.exists(cur_hevc):
                            try:
                                os.remove(cur_hevc)
                            except Exception:
                                pass
                        cur_hevc = self.temp_dovi_hevc
                        injected_labels.insert(0, "Dolby Vision Profile 8.1")
                    else:
                        d_err = [l.strip() for l in (d_res.stderr or "").splitlines() if l.strip()]
                        d_detail = f" (rc={d_res.returncode}; stderr: {d_err[-1]})" if d_err else f" (rc={d_res.returncode})"
                        print(f"    [WARN] Dolby Vision RPU injection failed{d_detail} -> falling back to static HDR10.")

                if injected_labels:
                    injected_str = " + ".join(injected_labels) + " (HDR10 compatible)"
                    print(f"    [OK] Active 3D HDR bitstream: {injected_str}")
                    return cur_hevc, injected_str

                if os.path.exists(cur_hevc):
                    try:
                        os.remove(cur_hevc)
                    except Exception:
                        pass

        if os.path.exists(self.temp_hdr_vui_mkv):
            try:
                os.remove(self.temp_hdr_vui_mkv)
            except Exception:
                pass
        vui_res = subprocess.run(
            [
                self.ffmpeg_bin, "-y", "-nostdin", "-hide_banner", "-v", "error",
                "-i", self.temp_silent_3d, "-map", "0:V:0", "-c:v", "copy",
                "-bsf:v", vui_bsf, self.temp_hdr_vui_mkv,
            ],
            stdin=subprocess.DEVNULL
        )
        if vui_res.returncode == 0 and os.path.isfile(self.temp_hdr_vui_mkv) and os.path.getsize(self.temp_hdr_vui_mkv) > 0:
            return self.temp_hdr_vui_mkv, "HDR10"
        return self.temp_silent_3d, "HDR10"

    def probe_mvhevc_views(self, file_path):
        cmd = [
            self.ffmpeg_bin, "-hide_banner", "-v", "error", "-nostdin",
            "-apply_cropping", "codec", "-i", file_path,
            "-map", "0:V:0:vpos:left", "-map", "0:V:0:vpos:right", "-frames:v", "1", "-f", "null", "-"
        ]
        try:
            if subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL).returncode == 0:
                return "0:V:0:vpos:left", "0:V:0:vpos:right", "vexu (vpos:left / vpos:right)"
        except Exception:
            pass
        return "0:V:0:vidx:0", "0:V:0:vidx:1", "layer index (vidx:0 / vidx:1)"

    @staticmethod
    def pq_12bit_to_nits(pq_val):
        e = max(0.0, min(1.0, float(pq_val) / 4095.0))
        if e <= 0.0:
            return 0.0
        m1, m2 = 2610.0 / 16384.0, (2523.0 / 4096.0) * 128.0
        c1, c2, c3 = 3424.0 / 4096.0, (2413.0 / 4096.0) * 32.0, (2392.0 / 4096.0) * 32.0
        p = e ** (1.0 / m2)
        return 10000.0 * ((max(p - c1, 0.0) / max(c2 - c3 * p, 1e-9)) ** (1.0 / m1))

    def get_mvhevc_rpu_nits(self, file_path, orig_dur):
        seek_t = min(120.0, max(5.0, orig_dur * 0.10)) if orig_dur > 10 else 0.0
        cmd = [
            self.ffprobe_bin, "-hide_banner", "-v", "warning", "-select_streams", "V:0",
            "-read_intervals", f"{seek_t:.1f}%+#8", "-show_frames", file_path
        ]
        try:
            res = subprocess.run(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL
            )
            m = re.search(r"source_max_pq=(\d+)", res.stdout)
            if m:
                pq_code = int(m.group(1))
                nits = self.pq_12bit_to_nits(pq_code)
                if 10.0 <= nits <= 10000.0:
                    return nits, pq_code
        except Exception:
            pass
        return 48.0, 1787

    def write_mvhevc_linear_shader(self, linear_gain):
        glsl = (
            "//!HOOK LINEAR\n//!BIND HOOKED\n//!DESC Dolby Vision P20 Reference Linear Exposure\n"
            "vec4 hook() {\n    vec4 c = HOOKED_texOff(0);\n"
            f"    vec3 rgb = max(c.rgb, vec3(0.0)) * {linear_gain:.6f};\n"
            "    float m = max(max(rgb.r, rgb.g), rgb.b);\n"
            "    if (m > 0.92) { rgb *= (1.0 - 0.08 * exp(-(m - 0.92) / 0.08)) / m; }\n"
            "    c.rgb = rgb;\n    return c;\n}\n"
        )
        with open(self.temp_mvhevc_shader, "w", encoding="ascii") as f:
            f.write(glsl)
        return self.temp_mvhevc_shader.replace("\\", "/").replace(":", r"\:")

    def clean_temp_subtitles(self):
        for f in glob.glob(os.path.join(self.work_dir, "temp_sub_*")):
            try:
                os.remove(f)
            except Exception:
                pass

    def clean_temp_files(self, keep_preprocessed=False, keep_silent_3d=False, keep_state=False):
        files_to_remove = [
            self.temp_video_only,
            self.temp_iw3_runner,
            os.path.join(self.work_dir, "temp_iw3_var_runner.py"),
            self.temp_mvhevc_shader,
            self.temp_dovi_rpu_dedup,
            self.temp_rpu_edit_json,
            self.temp_raw_hevc,
            self.temp_hdr10p_hevc,
            self.temp_dovi_hevc,
            self.temp_hdr_vui_mkv,
            self.temp_hdr_wrapped_mkv,
        ]
        if not (keep_preprocessed or keep_silent_3d):
            files_to_remove.extend([self.temp_dovi_rpu, self.temp_hdr10plus_json])
        if not keep_preprocessed:
            files_to_remove.append(self.preprocessed_video)
            files_to_remove.append(os.path.join(self.work_dir, "temp_1080p_sdr.mkv"))
        if not keep_silent_3d:
            files_to_remove.append(self.temp_silent_3d)
        if not keep_state:
            files_to_remove.append(self.temp_state_file)
        for tmp_file in files_to_remove:
            if os.path.exists(tmp_file):
                try:
                    os.remove(tmp_file)
                except Exception:
                    pass
        if not keep_silent_3d:
            for f in glob.glob(os.path.join(self.work_dir, "_tmp_*")):
                try:
                    if os.path.isdir(f):
                        shutil.rmtree(f, ignore_errors=True)
                    else:
                        os.remove(f)
                except Exception:
                    pass
        self.clean_temp_subtitles()

    @staticmethod
    def remove_tag_cleanly(text, tag):
        text = re.sub(rf"(?i)(?<![A-Za-z0-9]){tag}(?![A-Za-z0-9])", " ", text)
        text = re.sub(r"\.\s*\.", ".", text)
        text = re.sub(r"\.{2,}", ".", text)
        text = re.sub(r"-\s*$", "", text)
        return re.sub(r"\s+", " ", text).strip(" .-")

    def strip_tags_from_title(self, name):
        cleaned = os.path.splitext(name)[0]
        for ext in VIDEO_EXTS:
            while cleaned.lower().endswith(ext):
                cleaned = cleaned[:-len(ext)].strip()
        for tag in (
            "nocrop", "imax", "var", "mvhevc", "4kmax", "4khsbs", "hdr3d", "keephdr", "sdr",
            "grain", "animation", "vdam", "vda", "3d", "sbs", "hsbs", "fsbs", "mvc"
        ):
            cleaned = self.remove_tag_cleanly(cleaned, tag)
        return cleaned

    # =========================================================
    # 3D SUBTITLE GENERATOR (RESOLUTION- & HDR-LUMINANCE-AWARE)
    # =========================================================
    @staticmethod
    def convert_srt_to_3d_ass(srt_path, ass_path, width, height, native_aspect=False, is_hdr_output=False):
        if not os.path.exists(srt_path):
            return False
        try:
            with open(srt_path, "r", encoding="utf-8-sig", errors="replace") as f:
                srt_data = f.read().replace("\r\n", "\n").replace("\r", "\n")
        except Exception:
            return False

        blocks = [b.strip() for b in re.split(r"\n\s*\n", srt_data.strip()) if b.strip()]
        scale_x = max(0.5, width / 3840.0)
        scale_ui = max(0.5, (width / 2.0) / 3840.0) if native_aspect else scale_x
        ass_scale_x = 100 if native_aspect else 50
        half_w = width // 2
        sub_depth_offset = max(2, int(round(6 * scale_x)))
        font_size = max(24, int(round(75 * scale_ui)))
        outline_w = max(1, int(round(3 * scale_ui)))
        shadow_w = max(1, int(round(1 * scale_ui)))
        margin_v = max(20, int(round(80 * scale_ui)))

        primary_col = "&H00B8B8B8" if is_hdr_output else "&H00FFFFFF"
        back_col = "&HA0000000" if is_hdr_output else "&H80000000"

        left_margin_l, left_margin_r = sub_depth_offset * 2, half_w
        right_margin_l, right_margin_r = half_w, sub_depth_offset * 2

        ass_header = "\n".join([
            "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {width}", f"PlayResY: {height}",
            "WrapStyle: 0", "ScaledBorderAndShadow: yes", "", "[V4+ Styles]",
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
            f"Style: DefaultLeft,Arial,{font_size},{primary_col},&H000000FF,&H00000000,{back_col},0,0,0,0,{ass_scale_x},100,0,0,1,{outline_w},{shadow_w},2,{left_margin_l},{left_margin_r},{margin_v},1",
            f"Style: DefaultRight,Arial,{font_size},{primary_col},&H000000FF,&H00000000,{back_col},0,0,0,0,{ass_scale_x},100,0,0,1,{outline_w},{shadow_w},2,{right_margin_l},{right_margin_r},{margin_v},1",
            "", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"
        ]) + "\n"

        def srt_time_to_ass(t):
            try:
                t = t.strip().split()[0].replace(".", ",")
                h, m, s_ms = t.split(":")
                s, ms = s_ms.split(",")
                total_cs = int(round((int(h) * 3600 + int(m) * 60 + int(s) + int(ms.ljust(3, "0")[:3]) / 1000.0) * 100))
                ah, rem = divmod(total_cs, 360000)
                am, rem = divmod(rem, 6000)
                asec, acs = divmod(rem, 100)
                return f"{ah}:{am:02d}:{asec:02d}.{acs:02d}"
            except Exception:
                return "0:00:00.00"

        def clean_srt_markup(raw_text):
            top_align = r"{\an8}" if re.search(r"\{\\an8\}", raw_text) else ""
            raw_text = re.sub(r"\{[^}]*\}", "", raw_text)
            for tag, rep in [
                (r"<\s*i\s*>", r"{\i1}"), (r"<\s*/\s*i\s*>", r"{\i0}"),
                (r"<\s*b\s*>", r"{\b1}"), (r"<\s*/\s*b\s*>", r"{\b0}"),
                (r"<\s*u\s*>", r"{\u1}"), (r"<\s*/\s*u\s*>", r"{\u0}"),
            ]:
                raw_text = re.sub(rf"(?i){tag}", lambda _, r=rep: r, raw_text)
            return (top_align + re.sub(r"<[^>]+>", "", raw_text)).strip()

        events = []
        for block in blocks:
            lines = [line.strip() for line in block.split("\n") if line.strip()]
            ts_idx = next((i for i, l in enumerate(lines) if "-->" in l), None)
            if ts_idx is not None and len(lines) > ts_idx + 1:
                times = lines[ts_idx].split("-->")
                if len(times) == 2:
                    start, end = srt_time_to_ass(times[0]), srt_time_to_ass(times[1])
                    text = clean_srt_markup(r"\N".join(lines[ts_idx + 1:]))
                    if text:
                        events.append(f"Dialogue: 0,{start},{end},DefaultLeft,,0,0,0,,{text}")
                        events.append(f"Dialogue: 0,{start},{end},DefaultRight,,0,0,0,,{text}")

        if not events:
            return False
        try:
            with open(ass_path, "w", encoding="utf-8-sig") as f:
                f.write(ass_header + "\n".join(events))
            return True
        except Exception:
            return False

    def prepare_3d_subtitles(self, abs_input_video, v_width, v_height, native_aspect=False, is_hdr_output=False):
        print(" -> [SUBTITLES] Checking for configured forced subtitle tracks...")
        self._last_sub_tracks = []
        self.clean_temp_subtitles()
        if not self.se_mode:
            self.detect_subtitle_tool()

        is_mkv_input = abs_input_video.lower().endswith(".mkv")
        matched_tracks = {}

        if is_mkv_input:
            try:
                res = subprocess.run(
                    [self.mkvmerge_bin, "-J", abs_input_video],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL
                )
                for track in json.loads(res.stdout).get("tracks", []):
                    if track.get("type") != "subtitles":
                        continue
                    props = track.get("properties", {})
                    lang = str(props.get("language", "")).strip().lower()
                    ietf_p = str(props.get("language_ietf", "")).strip().lower().split("-")[0]
                    t_name = str(props.get("track_name", "")).lower()
                    if not (bool(props.get("forced_track", False)) or ("forced" in t_name)):
                        continue
                    for idx, prof in enumerate(self.subtitle_profiles):
                        codes = [c.lower() for c in prof["iso_codes"]]
                        if idx not in matched_tracks and (lang in codes or ietf_p in codes):
                            matched_tracks[idx] = {
                                "id": track["id"],
                                "codec": str(track.get("codec", "")).lower(),
                                "via": "mkv",
                                "profile": prof,
                            }
            except Exception:
                return [], False
        else:
            try:
                cmd = [self.ffprobe_bin, "-v", "error", "-select_streams", "s", "-show_streams", "-of", "json", abs_input_video]
                res = subprocess.check_output(cmd, text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL)
                for st in json.loads(res).get("streams", []):
                    tags, disp = st.get("tags", {}) or {}, st.get("disposition", {}) or {}
                    lang = str(tags.get("language", "")).strip().lower()
                    lb = lang.split("-")[0]
                    title = str(tags.get("title", "") or tags.get("handler_name", "")).lower()
                    if not (bool(disp.get("forced", 0)) or ("forced" in title)):
                        continue
                    for idx, prof in enumerate(self.subtitle_profiles):
                        codes = [c.lower() for c in prof["iso_codes"]]
                        if idx not in matched_tracks and (lang in codes or lb in codes):
                            matched_tracks[idx] = {
                                "id": st["index"],
                                "codec": str(st.get("codec_name", "")).lower(),
                                "via": "ffmpeg",
                                "profile": prof,
                            }
            except Exception:
                return [], False

        if not matched_tracks:
            print("    No matching forced subtitles found. Keeping original subtitle tracks.")
            return [], False

        sorted_indices = sorted(matched_tracks.keys())
        mkv_specs, mkv_ext_map = [], {}
        for idx in sorted_indices:
            track = matched_tracks[idx]
            if track["via"] != "mkv":
                continue
            codec = track["codec"]
            ext = (
                "srt" if ("subrip" in codec or "srt" in codec)
                else ("ass" if ("ass" in codec or "ssa" in codec or "substation" in codec)
                      else ("sub" if "vobsub" in codec else "sup"))
            )
            raw_base = os.path.join(self.work_dir, f"temp_sub_{idx}_raw")
            ext_file = f"{raw_base}.{ext}"
            mkv_ext_map[idx] = (ext, raw_base, ext_file)
            mkv_specs.append(f"{track['id']}:{ext_file}")

        if mkv_specs:
            print(f"    -> Extracting {len(mkv_specs)} forced subtitle track(s) in a single pass via mkvextract...")
            try:
                ext_res = subprocess.run(
                    [self.mkvextract_bin, "tracks", abs_input_video] + mkv_specs,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL
                )
                if ext_res.returncode != 0:
                    err_lines = [l.strip() for l in ((ext_res.stderr or "") + "\n" + (ext_res.stdout or "")).splitlines() if l.strip()]
                    print(f"    -> [WARN] Single-pass mkvextract returned an error: {err_lines[-1] if err_lines else ext_res.returncode}")
            except Exception as e:
                print(f"    -> [WARN] Single-pass mkvextract failed: {e}")

        sub_mkv_args, default_assigned = [], False
        for idx in sorted_indices:
            track = matched_tracks[idx]
            prof = track["profile"]
            lang_code, track_title = prof["mkv_lang"], prof["title"]
            raw_base = os.path.join(self.work_dir, f"temp_sub_{idx}_raw")
            srt_file, ass_3d_file = f"{raw_base}.srt", os.path.join(self.work_dir, f"temp_sub_{idx}_3d.ass")

            if track["via"] == "ffmpeg":
                try:
                    subprocess.run(
                        [self.ffmpeg_bin, "-hide_banner", "-v", "error", "-y", "-nostdin",
                         "-i", abs_input_video, "-map", f"0:{track['id']}", "-c:s", "srt", srt_file],
                        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL
                    )
                except Exception:
                    continue
            else:
                ext, _, ext_file = mkv_ext_map[idx]
                if ext != "srt":
                    idx_file = f"{raw_base}.idx"
                    src_file = idx_file if (ext == "sub" and os.path.isfile(idx_file)) else ext_file
                    if not os.path.isfile(src_file):
                        continue

                    if self.se_mode == "seconv":
                        if ext == "ass":
                            se_cmd = [self.se_bin, src_file, "subrip", "--remove-formatting", "--overwrite", "--output-folder", self.work_dir]
                            timeout_sec = 60
                        else:
                            print(f"    -> Running seconv nOCR ({lang_code.upper()})...")
                            se_cmd = [self.se_bin, src_file, "subrip", "--ocr-engine:nocr", "--overwrite", "--output-folder", self.work_dir]
                            if self.se_nocr_db:
                                se_cmd.append(f"--ocr-db:{self.se_nocr_db}")
                            timeout_sec = 180
                        ok_se, timed_out, err_msg = self.run_se_safe(se_cmd, timeout_sec=timeout_sec)
                        if not ok_se:
                            print(f"    -> [WARN] seconv {'TIMEOUT' if timed_out else 'ERROR'} ({lang_code.upper()}): {err_msg}")
                    elif self.se_mode == "se4":
                        if ext == "ass":
                            se_cmd = [self.se_bin, "/convert", src_file, "srt", "/RemoveFormatting", "/overwrite"]
                            timeout_sec = 60
                        else:
                            print(f"    -> Running Subtitle Edit 4 nOCR ({lang_code.upper()})...")
                            se_cmd = [self.se_bin, "/convert", src_file, "srt", "/ocrengine:nocr", "/overwrite"]
                            timeout_sec = 180
                        ok_se, timed_out, err_msg = self.run_se_safe(se_cmd, timeout_sec=timeout_sec)
                        if not ok_se:
                            print(f"    -> [WARN] Subtitle Edit 4 {'TIMEOUT' if timed_out else 'ERROR'} ({lang_code.upper()}): {err_msg}")
                    elif self.se_mode == "se5_no_seconv":
                        print(f"    -> [WARN] Skipping OCR ({lang_code.upper()}): Subtitle Edit 5 detected without seconv.exe.")
                        continue
                    else:
                        print(f"    -> [WARN] Skipping OCR ({lang_code.upper()}): Subtitle Edit / seconv not available.")
                        continue

            if not os.path.exists(srt_file):
                alt_srts = sorted(glob.glob(f"{raw_base}*.srt"))
                if alt_srts:
                    srt_file = alt_srts[0]

            if os.path.exists(srt_file):
                if self.convert_srt_to_3d_ass(
                    srt_file, ass_3d_file, v_width, v_height,
                    native_aspect=native_aspect, is_hdr_output=is_hdr_output
                ) and os.path.exists(ass_3d_file):
                    is_def = not default_assigned
                    default_assigned = True
                    sub_mkv_args.extend([
                        "--language", f"0:{lang_code}",
                        "--track-name", f"0:{track_title}",
                        "--default-track", f"0:{'yes' if is_def else 'no'}",
                        "--forced-track", "0:yes",
                        ass_3d_file,
                    ])
                    self._last_sub_tracks.append({
                        "path": ass_3d_file,
                        "lang": lang_code,
                        "title": track_title,
                        "default": is_def,
                    })

        if sub_mkv_args:
            dim_note = " (HDR eye-friendly #B8B8B8 luminance)" if is_hdr_output else ""
            print(f"    3D SBS ASS softsubs generated{dim_note}.")
            return sub_mkv_args, True
        return [], False
    # =========================================================
    # SMART-CROP 3.0 + VAR / 1.43:1 IMAX-GT DETECTOR
    # =========================================================
    def detect_smart_crop(self, abs_input_video, orig_w, orig_h, orig_dur, is_4k, is_hdr, is_imax, force_var, probe_shader_escaped=None):
        force_narrow_imax = bool(is_imax)
        if force_var and not is_hdr:
            return None, is_imax, True, orig_w, orig_h

        print(" -> [SMART-CROP] Scanning 24 sample points (VAR + Scope centering)...")
        duration = orig_dur if orig_dur > 0 else self.get_video_duration(abs_input_video)
        test_points = [duration * (0.06 + i * (0.86 / 23.0)) for i in range(24)] if duration > 300 else [max(0.0, duration / 2.0)]

        point_crops = []
        if is_hdr:
            probe_w = 1920 if is_4k else orig_w
            probe_h = max(2, int(round(orig_h * (probe_w / float(max(1, orig_w))) / 2.0)) * 2)
            scale_back_x, scale_back_y = orig_w / float(max(1, probe_w)), orig_h / float(max(1, probe_h))
            probe_hw = ["-init_hw_device", f"vulkan=vk:{self.vulkan_gpu_idx or '0'}", "-filter_hw_device", "vk"]
            shader_opt = f"custom_shader_path='{probe_shader_escaped}':" if probe_shader_escaped else ""
            lim = 20 if probe_shader_escaped else 24
            probe_vf = (
                f"libplacebo=w={probe_w}:h={probe_h}:{shader_opt}format=yuv420p:colorspace=bt709:"
                "color_primaries=bt709:color_trc=bt709:range=pc:tonemapping=clip:apply_dolbyvision=1,"
                f"gblur=sigma=2,cropdetect=limit={lim}:round=2:reset=0"
            )
        else:
            scale_back_x, scale_back_y, probe_hw = 1.0, 1.0, []
            probe_vf = "format=yuv420p,gblur=sigma=2,cropdetect=limit=24:round=4:reset=0"

        for seek_time in test_points:
            crop_cmd = (
                [self.ffmpeg_bin, "-hide_banner", "-ss", f"{seek_time:.2f}"]
                + probe_hw
                + ["-apply_cropping", "codec", "-i", abs_input_video, "-map", "0:V:0", "-frames:v", "6", "-sn", "-an", "-vf", probe_vf, "-f", "null", "-"]
            )
            try:
                res = subprocess.run(crop_cmd, stderr=subprocess.PIPE, text=True, stdin=subprocess.DEVNULL)
                crops = re.findall(r"crop=(\d+:\d+:\d+:\d+)", res.stderr)
                if crops:
                    pw, ph, px, py = map(int, crops[-1].split(":"))
                    point_crops.append((
                        int(round(pw * scale_back_x / 4.0)) * 4,
                        int(round(ph * scale_back_y / 4.0)) * 4,
                        int(round(px * scale_back_x / 2.0)) * 2,
                        int(round(py * scale_back_y / 2.0)) * 2,
                    ))
            except Exception:
                pass

        if point_crops:
            orig_w = max(orig_w, max(c[0] + c[2] for c in point_crops))
            orig_h = max(orig_h, max(c[1] + c[3] for c in point_crops))

        min_safe_height = min(860 if is_4k else 430, int(orig_h * 0.40))
        min_safe_width = min(1800 if is_4k else 900, int(orig_w * 0.60))
        min_bar_thickness = 24 if is_4k else 12
        max_asym = 48 if is_4k else 24
        var_min_diff = 96 if is_4k else 48

        valid_crops = [c for c in point_crops if c[1] > min_safe_height and c[0] > min_safe_width]
        if not valid_crops:
            return None, is_imax, bool(force_var), orig_w, orig_h

        fullscreen_hits = sum(
            1 for cw, ch, cx, cy in valid_crops
            if (orig_h - ch) < min_bar_thickness and (orig_w - cw) < min_bar_thickness
        )
        sym_barred_hits = 0
        for cw, ch, cx, cy in valid_crops:
            tb_top, tb_bot = cy, orig_h - (cy + ch)
            lr_left, lr_right = cx, orig_w - (cx + cw)
            is_sym_lb = (orig_h - ch) >= var_min_diff and tb_top >= min_bar_thickness and tb_bot >= min_bar_thickness and abs(tb_top - tb_bot) <= max_asym
            is_sym_pb = (orig_w - cw) >= var_min_diff and lr_left >= min_bar_thickness and lr_right >= min_bar_thickness and abs(lr_left - lr_right) <= max_asym
            if is_sym_lb or is_sym_pb:
                sym_barred_hits += 1

        if fullscreen_hits >= 1 and sym_barred_hits >= 2:
            print(f"    Variable 16:9 IMAX (VAR) detected ({fullscreen_hits}x fullscreen / {sym_barred_hits}x barred). Preserving {orig_w}x{orig_h}.")
            return None, is_imax, True, orig_w, orig_h

        min_x = min(c[2] for c in valid_crops) & ~1
        max_x2 = min(orig_w, max(c[2] + c[0] for c in valid_crops))
        min_y = min(c[3] for c in valid_crops) & ~1
        max_y2 = min(orig_h, max(c[3] + c[1] for c in valid_crops))
        box_w, box_h = (max_x2 - min_x) & ~3, (max_y2 - min_y) & ~3

        left_bar, right_bar = min_x, orig_w - max_x2
        ar_box = box_w / float(max(1, box_h))
        is_sym_pillar = (
            box_h > 0 and ar_box < 1.75
            and left_bar >= min_bar_thickness and right_bar >= min_bar_thickness
            and abs(left_bar - right_bar) <= max_asym
        )

        if is_sym_pillar and not force_narrow_imax and 1.39 <= ar_box < 1.75:
            h169 = int(round(box_w * 9.0 / 16.0)) & ~3
            if 0 < h169 <= orig_h:
                min_sc_bar = 160 if is_4k else 80
                true_scope_pts = [
                    c for c in valid_crops
                    if 2.25 <= (box_w / float(max(1, c[1]))) <= 2.52
                    and c[3] >= min_sc_bar and (orig_h - (c[3] + c[1])) >= min_sc_bar
                ]
                if true_scope_pts:
                    centers = sorted(c[3] + c[1] // 2 for c in true_scope_pts)
                    opt_center_y = centers[len(centers) // 2]
                else:
                    opt_center_y = orig_h // 2

                x169 = ((orig_w - box_w) // 2) & ~1
                y169 = max(0, min(orig_h - h169, opt_center_y - h169 // 2)) & ~1
                detected_crop = f"{box_w}:{h169}:{x169}:{y169}"
                print(f"    1.43:1 IMAX-GT container ({box_w}x{orig_h}, scope center Y={opt_center_y}) -> 16:9 crop: {detected_crop}")
                return detected_crop, False, True, orig_w, orig_h

        if force_var:
            return None, is_imax, True, orig_w, orig_h
        if is_sym_pillar:
            is_imax = True

        if is_imax:
            if (orig_w - box_w) >= min_bar_thickness or (orig_h - box_h) >= min_bar_thickness:
                cx_sym = ((orig_w - box_w) // 2) & ~1
                cy_sym = ((orig_h - box_h) // 2) & ~1
                detected_crop = f"{box_w}:{box_h}:{cx_sym}:{cy_sym}"
                print(f"    Constant 4:3/pillarbox borders detected -> symmetric crop: {detected_crop}")
                return detected_crop, is_imax, False, orig_w, orig_h
            return None, is_imax, False, orig_w, orig_h
        else:
            if (orig_h - box_h) >= min_bar_thickness:
                cy_sym = ((orig_h - box_h) // 2) & ~1
                detected_crop = f"{orig_w}:{box_h}:0:{cy_sym}"
                print(f"    Constant horizontal letterbox detected -> symmetric crop: {detected_crop}")
                return detected_crop, is_imax, False, orig_w, orig_h
            return None, is_imax, False, orig_w, orig_h

    # =========================================================
    # NATIVE MV-HEVC -> SBS (1080p FULL-SBS, 4K HALF-SBS OR 4KMAX)
    # =========================================================
    def render_mvhevc_to_sbs(
        self, abs_input_video, orig_w, orig_h, is_hdr, detected_crop, is_imax, is_var_imax,
        apply_denoise, final_crf, use_4kmax=False, use_4khsbs=False, rpu_nits=48.0, rpu_pq=1787,
        shader_path_escaped=None, orig_fps=None, size_cap_plan=None, hdr_active=False
    ):
        left_spec, right_spec, view_label = self.probe_mvhevc_views(abs_input_video)
        print(f" -> [MV-HEVC] Stereoscopic views detected via {view_label}")

        if detected_crop:
            cw, ch, cx, cy = map(int, detected_crop.split(":"))
            act_w, act_h = cw, ch
            crop_opts_pl = f"crop_x={cx}:crop_y={cy}:crop_w={cw}:crop_h={ch}:"
            crop_prefix_sdr = f"crop={cw}:{ch}:{cx}:{cy},"
        else:
            act_w, act_h, crop_opts_pl, crop_prefix_sdr = orig_w, orig_h, "", ""

        is_4k_height = bool(use_4kmax or use_4khsbs)
        max_eye_w, max_eye_h = (3840, 2160) if is_4k_height else (1920, 1080)
        scale_factor = min(float(max_eye_w) / max(1, act_w), float(max_eye_h) / max(1, act_h))
        if act_w >= max_eye_w or act_h >= max_eye_h:
            scale_factor = min(1.0, scale_factor)
        full_eye_w = max(4, int(round((act_w * scale_factor) / 4.0)) * 4)
        target_h = max(2, int(round((act_h * scale_factor) / 2.0)) * 2)

        if use_4khsbs:
            target_w = max(4, int(round((full_eye_w / 2.0) / 4.0)) * 4)
            pad_eye_max_w = max_eye_w // 2
            pad_w = pad_eye_max_w if target_w < pad_eye_max_w else target_w
            pad_h = max_eye_h if target_h < max_eye_h else target_h
            pad_x = ((pad_w - target_w) // 2) & ~1 if pad_w > target_w else 0
            pad_y = ((pad_h - target_h) // 2) & ~1 if pad_h > target_h else 0
            if pad_x > 0 or pad_y > 0:
                eye_pad_post = f",pad={pad_w}:{pad_h}:{pad_x}:{pad_y}:color=black"
                sbs_out_w, sbs_out_h = pad_w * 2, pad_h
                pad_note = f" -> 16:9 padded {pad_w}x{pad_h}"
            else:
                eye_pad_post = ""
                sbs_out_w, sbs_out_h = target_w * 2, target_h
                pad_note = ""
        else:
            target_w = full_eye_w
            pad_eye_max_w = max_eye_w
            needs_pad = (not is_var_imax and target_h > 0 and (target_w / float(target_h)) < 1.75 and target_w < pad_eye_max_w)
            pad_x = ((pad_eye_max_w - target_w) // 2) & ~1 if needs_pad else 0
            eye_pad_post = f",pad={pad_eye_max_w}:{target_h}:{pad_x}:0:color=black" if pad_x > 0 else ""
            sbs_out_w = (pad_eye_max_w * 2) if pad_x > 0 else (target_w * 2)
            sbs_out_h = target_h
            pad_note = f" -> 16:9 padded {pad_eye_max_w}x{target_h}" if pad_x > 0 else ""

        denoise_post = ",hqdn3d=2:1.5:3:2.25" if apply_denoise else ""
        vk_idx = self.vulkan_gpu_idx or "0"
        sbs_label = "Half-SBS" if use_4khsbs else "Full-SBS"

        if is_hdr:
            if hdr_active:
                if rpu_nits <= 203.0:
                    print(f" -> [MV-HEVC HDR3D WARN] Cinema master detected (source_max_pq={rpu_pq}, {rpu_nits:.1f} nits <= 203 nits)!")
                    print("    Preserving exact PQ luminance to match Dolby Vision RPU (note: HDR10 fallback will look dim; SDR without 'hdr3d' is usually better for 48-nit masters).")
                else:
                    print(f" -> [MV-HEVC HDR3D] True HDR master ({rpu_nits:.0f} nits) -> libplacebo Profile 20 -> 10-bit BT.2020 PQ (HDR10/DV8.1)")
                eye_pl = (
                    f"libplacebo={crop_opts_pl}w={target_w}:h={target_h}:upscaler=spline36:downscaler=ewa_lanczos:"
                    "format=yuv420p10le:colorspace=bt2020nc:color_primaries=bt2020:color_trc=smpte2084:range=tv:"
                    "tonemapping=clip:gamut_mode=relative:deband=0:apply_dolbyvision=1"
                )
            elif rpu_nits <= 203.0 and shader_path_escaped:
                linear_gain = 203.0 / max(10.0, rpu_nits)
                print(f" -> [MV-HEVC RPU] source_max_pq={rpu_pq} ({rpu_nits:.1f} nits) -> 32-bit linear shader ({linear_gain:.3f}x -> 203 nits)")
                eye_pl = (
                    f"libplacebo={crop_opts_pl}w={target_w}:h={target_h}:upscaler=spline36:downscaler=ewa_lanczos:"
                    f"custom_shader_path='{shader_path_escaped}':format=yuv420p10le:colorspace=bt709:"
                    "color_primaries=bt709:color_trc=bt709:range=tv:tonemapping=clip:"
                    "gamut_mode=relative:deband=1:apply_dolbyvision=1"
                )
            else:
                print(f" -> [MV-HEVC HDR] {rpu_nits:.0f} nits detected -> BT.2390 tonemapping")
                eye_pl = (
                    f"libplacebo={crop_opts_pl}w={target_w}:h={target_h}:upscaler=spline36:downscaler=ewa_lanczos:"
                    "format=yuv420p10le:colorspace=bt709:color_primaries=bt709:color_trc=bt709:range=tv:"
                    "tonemapping=bt.2390:peak_detect=1:gamut_mode=relative:deband=1:apply_dolbyvision=1"
                )

            hdr_tag_str = " [HDR10/DV8.1]" if hdr_active else ""
            print(f" -> [VULKAN] Rendering dual-eye L/R ({target_w}x{target_h}/eye{pad_note}) + hstack -> {sbs_out_w}x{sbs_out_h} {sbs_label}{hdr_tag_str}...")
            fc_graph = f"[{left_spec}]{eye_pl}{eye_pad_post}[l];[{right_spec}]{eye_pl}{eye_pad_post}[r];[l][r]hstack=inputs=2{denoise_post},setsar=1[vout]"
            hw_args = ["-init_hw_device", f"vulkan=vk:{vk_idx}", "-filter_hw_device", "vk"]
        else:
            print(f" -> [MV-HEVC SDR] Rendering dual-eye L/R ({target_w}x{target_h}/eye{pad_note}) + hstack -> {sbs_out_w}x{sbs_out_h} {sbs_label}...")
            fc_graph = (
                f"[{left_spec}]{crop_prefix_sdr}format=yuv420p10le,scale={target_w}:{target_h}:flags=lanczos{eye_pad_post}[l];"
                f"[{right_spec}]{crop_prefix_sdr}format=yuv420p10le,scale={target_w}:{target_h}:flags=lanczos{eye_pad_post}[r];"
                f"[l][r]hstack=inputs=2{denoise_post},setsar=1[vout]"
            )
            hw_args = []

        nv_preset = "p5" if is_4k_height else "p7"
        nv_multipass = "qres" if is_4k_height else "fullres"
        lookahead = "16" if use_4kmax else "32"
        fps_val = 24.0
        if orig_fps:
            try:
                if "/" in str(orig_fps):
                    n, d = map(float, str(orig_fps).split("/"))
                    if d > 0:
                        fps_val = n / d
                else:
                    fps_val = float(orig_fps)
            except Exception:
                fps_val = 24.0
        gop_2s = str(max(24, int(round(fps_val * 2.0))))

        nvenc_tier_args = ["-tier", "high"] if use_4kmax else ["-tier", "high", "-level", "5.1"]
        mode_tag = "4KMAX" if use_4kmax else ("4KHSBS" if use_4khsbs else "MV-HEVC")

        if size_cap_plan:
            t_k = size_cap_plan["target_kbps"]
            m_k = size_cap_plan["maxrate_kbps"]
            b_k = size_cap_plan["bufsize_kbps"]
            lvl_str = "" if use_4kmax else "level=5.1, "
            print(
                f" -> [{mode_tag} CAP] Target-Bitrate VBR for ~{size_cap_plan['cap_gb']:g} GB "
                f"(tier=high, {lvl_str}b:v={t_k}k, maxrate={m_k}k, bufsize={b_k}k, preset={nv_preset}, refs=4, g={gop_2s})"
            )
            nvenc_rate_args = [
                "-rc", "vbr", "-b:v", f"{t_k}k",
                "-maxrate", f"{m_k}k", "-bufsize", f"{b_k}k", "-refs", "4", "-g", gop_2s
            ]
        elif use_4kmax:
            print(f" -> [4KMAX] Applying decoder-safe NVENC limits (tier=high, preset={nv_preset}, cq={final_crf}, maxrate=80M, bufsize=160M, refs=4, g={gop_2s})")
            nvenc_rate_args = [
                "-cq", final_crf, "-b:v", "0", "-rc", "vbr",
                "-maxrate", "80000k", "-bufsize", "160000k", "-refs", "4", "-g", gop_2s
            ]
        elif use_4khsbs:
            print(f" -> [4KHSBS] Applying decoder-safe 4K NVENC limits (tier=high, level=5.1, preset={nv_preset}, cq={final_crf}, maxrate=60M, bufsize=120M, refs=4, g={gop_2s})")
            nvenc_rate_args = [
                "-cq", final_crf, "-b:v", "0", "-rc", "vbr",
                "-maxrate", "60000k", "-bufsize", "120000k", "-refs", "4", "-g", gop_2s
            ]
        else:
            print(f" -> [MV-HEVC] Applying decoder-safe NVENC limits (tier=high, level=5.1, cq={final_crf}, maxrate=60M, bufsize=120M, refs=4, g={gop_2s})")
            nvenc_rate_args = [
                "-cq", final_crf, "-b:v", "0", "-rc", "vbr",
                "-maxrate", "60000k", "-bufsize", "120000k", "-refs", "4", "-g", gop_2s
            ]

        mv_bsf = "filter_units=remove_types=62|63" if hdr_active else "filter_units=remove_types=39|40"
        mv_color_args = (
            ["-color_primaries", "bt2020", "-color_trc", "smpte2084", "-colorspace", "bt2020nc", "-color_range", "tv"]
            if hdr_active
            else ["-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-color_range", "tv"]
        )
        mv_cmd = (
            [self.ffmpeg_bin, "-y", "-nostdin", "-hide_banner", "-v", "warning", "-stats"]
            + hw_args
            + [
                "-threads", "0", "-apply_cropping", "codec", "-i", abs_input_video,
                "-filter_complex", fc_graph, "-map", "[vout]",
                "-map_metadata", "-1", "-bsf:v", mv_bsf,
                "-c:v", "hevc_nvenc", "-profile:v", "main10",
            ]
            + nvenc_tier_args
            + [
                "-preset", nv_preset, "-tune", "hq", "-multipass", nv_multipass,
                "-rc-lookahead", lookahead, "-b_ref_mode", "middle", "-spatial-aq", "1", "-temporal-aq", "1", "-aq-strength", "8",
            ]
            + nvenc_rate_args
            + mv_color_args
            + ["-fps_mode", "passthrough", "-an", "-sn", self.temp_silent_3d]
        )
        try:
            subprocess.run(mv_cmd, check=True, stdin=subprocess.DEVNULL)
            print(f"[OK] Native MV-HEVC {sbs_label} render completed.")
            return True
        except subprocess.CalledProcessError:
            print("[ERROR] MV-HEVC rendering failed.")
            if os.path.exists(self.temp_silent_3d):
                try:
                    os.remove(self.temp_silent_3d)
                except Exception:
                    pass
            return False

    # =========================================================
    # MAIN PER-MOVIE PIPELINE
    # =========================================================
    def process_single_movie(
        self, abs_input_video, abs_output_file, apply_denoise, prep_crf, final_crf,
        divergence, depth_model, resolution, apply_crop, is_imax, force_var, force_mvhevc,
        use_4kmax, use_4khsbs, use_hdr, batch_size, explicit_hdr_tag=False
    ):
        if self.vulkan_gpu_idx is None:
            self.vulkan_gpu_idx, _ = self.detect_nvidia_vulkan_index()
        if not self._iw3_caps_probed:
            self.probe_iw3_capabilities()

        if use_4kmax and use_4khsbs:
            use_4khsbs = False

        orig_dur = self.get_video_duration(abs_input_video)
        orig_fps = self.get_video_fps(abs_input_video)
        is_4k, is_hdr, needs_recode, detected_mvhevc = self.analyze_video(abs_input_video)
        is_mvhevc_mode = bool(force_mvhevc or detected_mvhevc)

        rpu_nits, rpu_pq = 48.0, 1787
        if is_mvhevc_mode and is_hdr:
            rpu_nits, rpu_pq = self.get_mvhevc_rpu_nits(abs_input_video, orig_dur)

        hdr_meta = None
        hdr_active = False
        is_dv_p5 = False
        if use_hdr:
            if not is_hdr:
                print(" -> [HDR-INFO] 'hdr3d' ignored: source is already SDR -> using standard BT.709 SDR pipeline.")
            elif is_mvhevc_mode and rpu_nits <= 203.0 and not explicit_hdr_tag:
                print(
                    f" -> [MV-HEVC SAFEGUARD] {rpu_nits:.1f}-nit cinema master (<= 203 nits) detected under 'default_hdr': true.\n"
                    "    Routing automatically to reference 203-nit 32-bit linear SDR shader so playback isn't 4x too dim "
                    "(add explicit 'hdr3d' filename tag to force PQ/DV8.1)."
                )
            else:
                hdr_meta = self.analyze_hdr_metadata(abs_input_video)
                hdr_meta["is_mvhevc"] = is_mvhevc_mode
                if is_mvhevc_mode:
                    hdr_meta["rpu_nits"] = rpu_nits
                dv_prof = hdr_meta.get("dv_profile", 0)
                c_space = hdr_meta.get("color_space", "")
                is_dv_p5 = (not is_mvhevc_mode) and (dv_prof == 5 or "ipt" in c_space)
                hdr_active = True

                if is_mvhevc_mode:
                    hdr_desc_parts = ["MV-HEVC Dual-Eye -> 10-bit BT.2020 PQ (libplacebo)"]
                    if hdr_meta.get("has_dovi_rpu") or dv_prof == 20:
                        if self.dovi_tool_bin and os.path.isfile(self.dovi_tool_bin):
                            hdr_desc_parts.append(f"Dolby Vision P{dv_prof or 20} -> Profile 8.1")
                        else:
                            hdr_desc_parts.append("DoVi P20 RPU present (dovi_tool missing -> HDR10 fallback)")
                    print(f" -> [HDR3D] Native MV-HEVC HDR mode active: {' + '.join(hdr_desc_parts)}")
                elif is_dv_p5:
                    hdr_desc_parts = ["DV Profile 5 (IPTPQc2) -> 10-bit BT.2020 PQ (libplacebo)"]
                    if self.dovi_tool_bin and os.path.isfile(self.dovi_tool_bin):
                        hdr_desc_parts.append("Dolby Vision P5 -> Profile 8.1 (-m 3)")
                    else:
                        hdr_desc_parts.append("dovi_tool missing -> static HDR10 output")
                    print(f" -> [HDR3D] Dolby Vision Profile 5 conversion active: {' + '.join(hdr_desc_parts)}")
                else:
                    hdr_desc_parts = ["10-bit BT.2020 PQ (HDR10)"]
                    if hdr_meta.get("has_dovi_rpu"):
                        if self.dovi_tool_bin and os.path.isfile(self.dovi_tool_bin):
                            hdr_desc_parts.append(f"Dolby Vision P{dv_prof or '?'} -> Profile 8.1")
                        else:
                            hdr_desc_parts.append("DoVi RPU present (dovi_tool missing -> HDR10 fallback)")
                    if hdr_meta.get("has_hdr10plus"):
                        if self.hdr10plus_tool_bin and os.path.isfile(self.hdr10plus_tool_bin):
                            hdr_desc_parts.append("HDR10+ Dynamic")
                        else:
                            hdr_desc_parts.append("HDR10+ present (hdr10plus_tool missing -> HDR10 fallback)")
                    print(f" -> [HDR3D] Native HDR preservation active: {' + '.join(hdr_desc_parts)}")

        is_vda_family = depth_model.upper().startswith("VDA_")
        is_vda_metric = "METRIC" in depth_model.upper()
        if not is_mvhevc_mode and is_vda_family and depth_model.upper().endswith("_L") and not self.ensure_vda_model(metric=is_vda_metric):
            return False

        is_4k_eye_input = bool(use_4kmax or use_4khsbs)
        base_mode_label = (
            "Dual-4K Full-SBS (4kmax)" if use_4kmax
            else ("4K Half-SBS (4khsbs)" if use_4khsbs else "1080p Full-SBS")
        )
        out_mode_label = f"{base_mode_label} [HDR10/DV8.1]" if hdr_active else base_mode_label
        eff_crf = self.final_crf_4kmax if use_4kmax else (self.final_crf_4khsbs if use_4khsbs else final_crf)
        size_cap_plan = self.compute_size_cap_plan(abs_input_video, orig_dur, use_4kmax)
        if size_cap_plan:
            print(
                f" -> [SIZE-CAP] Target ~{size_cap_plan['cap_gb']:g} GB "
                f"(duration {orig_dur / 60.0:.1f} min, audio/subs ~{size_cap_plan['audio_gb']:.2f} GB) -> "
                f"Target-Bitrate VBR: b={size_cap_plan['target_kbps']}k, maxrate={size_cap_plan['maxrate_kbps']}k, bufsize={size_cap_plan['bufsize_kbps']}k"
            )

        resume_preprocessing, resume_3d_rendering = False, False
        clean_movie_title = self.strip_tags_from_title(os.path.basename(abs_input_video))

        current_prep_sig = {
            "crop": apply_crop, "imax": is_imax, "var": force_var,
            "mvhevc": is_mvhevc_mode, "4kmax": use_4kmax, "4khsbs": use_4khsbs,
            "hdr": hdr_active, "grain": apply_denoise, "ver": 31
        }
        current_render_sig = {
            "div": divergence, "model": depth_model, "res": resolution, "crf": eff_crf,
            "cap_target_kbps": size_cap_plan["target_kbps"] if size_cap_plan else 0,
            "cap_maxrate_kbps": size_cap_plan["maxrate_kbps"] if size_cap_plan else 0,
            "var": force_var, "mvhevc": is_mvhevc_mode, "4kmax": use_4kmax,
            "4khsbs": use_4khsbs, "hdr": hdr_active, "ver": 31
        }
        if use_4khsbs:
            current_render_sig["pad_169"] = True

        default_crop_l5 = bool(not use_4khsbs or use_4kmax or is_imax)
        same_prep, same_render, saved_detected_var, saved_crop_active = False, False, False, default_crop_l5
        if os.path.exists(self.temp_state_file):
            try:
                with open(self.temp_state_file, "r", encoding="utf-8") as f:
                    saved_state = json.load(f)
                if saved_state.get("title") == clean_movie_title:
                    saved_detected_var = bool(saved_state.get("detected_var", False))
                    saved_crop_active = bool(saved_state.get("crop_active", default_crop_l5))
                    if saved_state.get("prep_sig") == current_prep_sig:
                        same_prep = True
                        if saved_state.get("render_sig") == current_render_sig:
                            same_render = True
            except Exception:
                pass

        if os.path.exists(self.temp_silent_3d):
            silent_dur = self.get_video_duration(self.temp_silent_3d)
            if same_render and orig_dur > 0 and silent_dur > 0 and abs(orig_dur - silent_dur) < 5.0:
                print(" -> [RESUME] 3D render already complete. Jumping to step [3/4].")
                resume_3d_rendering = True
            else:
                try:
                    os.remove(self.temp_silent_3d)
                except Exception:
                    pass

        if not resume_3d_rendering and not is_mvhevc_mode and os.path.exists(self.preprocessed_video):
            temp_dur = self.get_video_duration(self.preprocessed_video)
            if same_prep and orig_dur > 0 and temp_dur > 0 and abs(orig_dur - temp_dur) < 5.0:
                print(" -> [RESUME] Pre-processing already complete. Skipping step [1/4].")
                resume_preprocessing = True
            else:
                try:
                    os.remove(self.preprocessed_video)
                except Exception:
                    pass

        self.clean_temp_files(keep_preprocessed=resume_preprocessing, keep_silent_3d=resume_3d_rendering, keep_state=True)

        def _save_state(detected_var_flag, crop_active_flag):
            try:
                with open(self.temp_state_file, "w", encoding="utf-8") as f:
                    json.dump({
                        "title": clean_movie_title,
                        "prep_sig": current_prep_sig,
                        "render_sig": current_render_sig,
                        "detected_var": bool(detected_var_flag),
                        "crop_active": bool(crop_active_flag),
                    }, f, indent=2)
            except Exception:
                pass

        is_var_imax = bool(force_var or ((resume_preprocessing or resume_3d_rendering) and saved_detected_var))
        crop_active_for_hdr = bool(saved_crop_active if (resume_preprocessing or resume_3d_rendering) else default_crop_l5)
        _save_state(is_var_imax, crop_active_for_hdr)
        source_for_rendering = abs_input_video

        if not resume_3d_rendering:
            print("\n[1/4] Analyzing video stream (resolution, HDR/DoVi, multiview, codec)...")
            max_eye_w, max_eye_h = (3840, 2160) if is_4k_eye_input else (1920, 1080)

            if is_mvhevc_mode:
                orig_w, orig_h = self.get_video_dimensions(abs_input_video)
                print(f" -> MV-HEVC 3D source detected: {orig_w}x{orig_h} | HDR/DoVi: {is_hdr} | Output: {out_mode_label}")
                mv_shader_esc = None
                if is_hdr and rpu_nits <= 203.0:
                    mv_shader_esc = self.write_mvhevc_linear_shader(203.0 / max(10.0, rpu_nits))

                detected_crop = None
                if apply_crop or force_var:
                    detected_crop, is_imax, is_var_imax, orig_w, orig_h = self.detect_smart_crop(
                        abs_input_video, orig_w, orig_h, orig_dur, is_4k, is_hdr, is_imax, force_var, probe_shader_escaped=mv_shader_esc
                    )
                crop_active_for_hdr = self._should_zero_dovi_l5(use_4khsbs, use_4kmax, orig_w, orig_h, detected_crop, is_imax)
                _save_state(is_var_imax, crop_active_for_hdr)

                if hdr_active:
                    self.extract_hdr_dynamic_metadata(abs_input_video, hdr_meta, crop_active_for_hdr)

                print(f"\n[2/4] Starting direct MV-HEVC -> {out_mode_label} GPU conversion (skipping AI depth)...")
                if not self.render_mvhevc_to_sbs(
                    abs_input_video, orig_w, orig_h, is_hdr, detected_crop, is_imax, is_var_imax,
                    apply_denoise, eff_crf, use_4kmax=use_4kmax, use_4khsbs=use_4khsbs, rpu_nits=rpu_nits,
                    rpu_pq=rpu_pq, shader_path_escaped=mv_shader_esc, orig_fps=orig_fps, size_cap_plan=size_cap_plan,
                    hdr_active=hdr_active
                ):
                    return False
            else:
                if resume_preprocessing:
                    needs_preprocessing, detected_crop, orig_w, orig_h = True, None, max_eye_w, max_eye_h
                else:
                    orig_w, orig_h = self.get_video_dimensions(abs_input_video)
                    print(f" -> Source resolution: {orig_w}x{orig_h} | 4K: {is_4k} | HDR/DoVi: {is_hdr} | Output: {out_mode_label}")
                    detected_crop = None
                    if apply_crop or force_var:
                        detected_crop, is_imax, is_var_imax, orig_w, orig_h = self.detect_smart_crop(
                            abs_input_video, orig_w, orig_h, orig_dur, is_4k, is_hdr, is_imax, force_var
                        )
                    crop_active_for_hdr = self._should_zero_dovi_l5(use_4khsbs, use_4kmax, orig_w, orig_h, detected_crop, is_imax)
                    _save_state(is_var_imax, crop_active_for_hdr)

                    needs_scale = (is_4k and not is_4k_eye_input) or (is_4k_eye_input and ((orig_w < 3840 and orig_h < 2160) or orig_w > 3840 or orig_h > 2160))
                    needs_hdr_xform = is_hdr and (not hdr_active or is_dv_p5 or (hdr_meta or {}).get("color_trc") == "arib-std-b67")
                    needs_preprocessing = needs_scale or needs_hdr_xform or needs_recode or apply_denoise or (is_imax and not is_var_imax) or bool(detected_crop)

                if hdr_active:
                    self.extract_hdr_dynamic_metadata(abs_input_video, hdr_meta, crop_active_for_hdr)

                if needs_preprocessing:
                    source_for_rendering = self.preprocessed_video
                    if not resume_preprocessing:
                        if detected_crop:
                            cw, ch, cx, cy = map(int, detected_crop.split(":"))
                            act_w, act_h, crop_opts = cw, ch, f"crop_w={cw}:crop_h={ch}:crop_x={cx}:crop_y={cy}:"
                        else:
                            act_w, act_h, crop_opts = orig_w, orig_h, ""

                        scale_factor = min(float(max_eye_w) / max(1, act_w), float(max_eye_h) / max(1, act_h))
                        if act_w >= max_eye_w or act_h >= max_eye_h:
                            scale_factor = min(1.0, scale_factor)
                        target_w = max(4, int(round((act_w * scale_factor) / 4.0)) * 4)
                        target_h = max(2, int(round((act_h * scale_factor) / 2.0)) * 2)

                        is_pure_hdr_crop = (
                            hdr_active
                            and not is_dv_p5
                            and act_w == target_w
                            and act_h == target_h
                            and (hdr_meta or {}).get("color_trc") != "arib-std-b67"
                        )

                        vf_filters = []
                        need_vulkan_prep = False
                        if is_pure_hdr_crop:
                            pure_fmt = "yuv420p10le" if apply_denoise else "p010le"
                            print(f"    Starting bit-exact 10-bit PQ YUV crop (NVDEC -> {target_w}x{target_h}, bypassing libplacebo roundtrip)...")
                            if detected_crop:
                                vf_filters.append(f"crop={detected_crop}")
                            vf_filters.extend([f"format={pure_fmt}", "setsar=1"])
                            prep_bsf = "filter_units=remove_types=62|63"
                            prep_color_args = [
                                "-color_primaries", "bt2020", "-color_trc", "smpte2084",
                                "-colorspace", "bt2020nc", "-color_range", "tv",
                            ]
                        elif hdr_active:
                            need_vulkan_prep = True
                            placebo_fmt = "yuv420p10le" if apply_denoise else "p010le"
                            apply_dv_flag = "1" if is_dv_p5 else "0"
                            if is_dv_p5:
                                print(f"    Starting GPU Dolby Vision Profile 5 (IPTPQc2) -> 10-bit BT.2020 PQ pipeline (vk:{self.vulkan_gpu_idx} + libplacebo linear ewa_lanczos -> {target_w}x{target_h})...")
                            else:
                                print(f"    Starting GPU 10-bit HDR10 PQ scaling pipeline (vk:{self.vulkan_gpu_idx} + NVDEC + libplacebo linear ewa_lanczos -> {target_w}x{target_h})...")
                            vf_filters.append(
                                f"libplacebo={crop_opts}w={target_w}:h={target_h}:upscaler=spline36:downscaler=ewa_lanczos:"
                                f"format={placebo_fmt}:colorspace=bt2020nc:color_primaries=bt2020:color_trc=smpte2084:"
                                f"range=tv:tonemapping=clip:gamut_mode=relative:deband=0:apply_dolbyvision={apply_dv_flag}"
                            )
                            vf_filters.append("setsar=1")
                            prep_bsf = "filter_units=remove_types=62|63"
                            prep_color_args = [
                                "-color_primaries", "bt2020", "-color_trc", "smpte2084",
                                "-colorspace", "bt2020nc", "-color_range", "tv",
                            ]
                        elif is_hdr:
                            need_vulkan_prep = True
                            placebo_fmt = "yuv420p10le" if apply_denoise else "p010le"
                            print(f"    Starting GPU tonemapping pipeline (vk:{self.vulkan_gpu_idx} + NVDEC + libplacebo ewa_lanczos -> {target_w}x{target_h})...")
                            vf_filters.append(
                                f"libplacebo={crop_opts}w={target_w}:h={target_h}:upscaler=spline36:downscaler=ewa_lanczos:"
                                f"format={placebo_fmt}:colorspace=bt709:color_primaries=bt709:color_trc=bt709:"
                                "range=tv:tonemapping=bt.2390:gamut_mode=perceptual:deband=1:peak_detect=1:apply_dolbyvision=1"
                            )
                            vf_filters.append("setsar=1")
                            prep_bsf = "filter_units=remove_types=39|40"
                            prep_color_args = [
                                "-color_primaries", "bt709", "-color_trc", "bt709",
                                "-colorspace", "bt709", "-color_range", "tv",
                            ]
                        else:
                            if detected_crop:
                                vf_filters.append(f"crop={detected_crop}")
                            vf_filters.extend(["format=yuv420p10le", f"scale={target_w}:{target_h}:flags=lanczos", "setsar=1"])
                            prep_bsf = "filter_units=remove_types=39|40"
                            prep_color_args = [
                                "-color_primaries", "bt709", "-color_trc", "bt709",
                                "-colorspace", "bt709", "-color_range", "tv",
                            ]

                        if apply_denoise:
                            vf_filters.append("hqdn3d=2:1.5:3:2.25")

                        use_cuda_decode = (not needs_recode) and (not is_dv_p5)
                        hw_args = (
                            (["-init_hw_device", f"vulkan=vk:{self.vulkan_gpu_idx}", "-filter_hw_device", "vk"] if need_vulkan_prep else [])
                            + (["-hwaccel", "cuda"] if use_cuda_decode else ["-threads", "0"])
                        )
                        prep_preset = "p5" if is_4k_eye_input else "p7"
                        prep_mp = "qres" if is_4k_eye_input else "fullres"
                        prep_maxrate = "80000k" if is_4k_eye_input else "60000k"
                        prep_bufsize = "160000k" if is_4k_eye_input else "120000k"
                        prep_level_args = ["-tier", "high"] if use_4kmax else ["-tier", "high", "-level", "5.1"]
                        prep_cmd = (
                            [self.ffmpeg_bin, "-y", "-nostdin", "-hide_banner", "-v", "warning", "-stats"]
                            + hw_args
                            + [
                                "-apply_cropping", "codec", "-i", abs_input_video, "-map", "0:V:0",
                                "-vf", ",".join(vf_filters), "-map_metadata", "-1",
                                "-bsf:v", prep_bsf,
                                "-c:v", "hevc_nvenc", "-profile:v", "main10",
                            ]
                            + prep_level_args
                            + [
                                "-rc", "vbr", "-preset", prep_preset, "-tune", "hq", "-multipass", prep_mp,
                                "-rc-lookahead", "32", "-b_ref_mode", "middle", "-spatial-aq", "1", "-temporal-aq", "1", "-aq-strength", "8",
                                "-cq", prep_crf, "-b:v", "0", "-maxrate", prep_maxrate, "-bufsize", prep_bufsize,
                            ]
                            + prep_color_args
                            + ["-fps_mode", "passthrough", "-an", "-sn", self.preprocessed_video]
                        )
                        try:
                            subprocess.run(prep_cmd, check=True, stdin=subprocess.DEVNULL)
                        except subprocess.CalledProcessError:
                            if use_cuda_decode and "-hwaccel" in prep_cmd:
                                print("    [WARN] FFmpeg Step 1 failed with -hwaccel cuda -> retrying cleanly with CPU decode + GPU libplacebo/NVENC...")
                                if os.path.exists(self.preprocessed_video):
                                    try:
                                        os.remove(self.preprocessed_video)
                                    except Exception:
                                        pass
                                idx_hw = prep_cmd.index("-hwaccel")
                                retry_prep = prep_cmd[:idx_hw] + ["-threads", "0"] + prep_cmd[idx_hw + 2:]
                                try:
                                    subprocess.run(retry_prep, check=True, stdin=subprocess.DEVNULL)
                                except subprocess.CalledProcessError:
                                    if os.path.exists(self.preprocessed_video):
                                        try:
                                            os.remove(self.preprocessed_video)
                                        except Exception:
                                            pass
                                    return False
                            else:
                                if os.path.exists(self.preprocessed_video):
                                    try:
                                        os.remove(self.preprocessed_video)
                                    except Exception:
                                        pass
                                return False
                else:
                    mode_str = "10-bit HDR10 PQ" if hdr_active else "SDR"
                    print(f" -> Native {mode_str} resolution matches target. Bypassing Step 1 re-encoding.")

                if source_for_rendering == abs_input_video:
                    try:
                        copy_cmd = [
                            self.ffmpeg_bin, "-hide_banner", "-v", "warning", "-y", "-nostdin",
                            "-i", abs_input_video, "-map", "0:V:0", "-c:v", "copy",
                        ]
                        if hdr_active and (hdr_meta or {}).get("codec_name") == "hevc":
                            copy_cmd.extend(["-bsf:v", "filter_units=remove_types=62|63"])
                        copy_cmd.append(self.temp_video_only)
                        subprocess.run(copy_cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
                        source_for_rendering = self.temp_video_only
                    except Exception:
                        return False

                src_w, src_h = self.get_video_dimensions(source_for_rendering)
                src_ar = (src_w / float(src_h)) if src_h > 0 else (16.0 / 9.0)
                use_pad_169 = (
                    (use_4khsbs and src_h > 0 and abs(src_ar - (16.0 / 9.0)) > 0.01)
                    or (not is_var_imax and src_h > 0 and src_ar < 1.75)
                )

                eff_workers = self.max_workers
                if is_4k_eye_input:
                    if is_vda_family:
                        eff_batch = "2" if self.detected_vram_gb >= 22.0 else "1"
                    elif self.detected_vram_gb >= 22.0:
                        eff_batch = str(min(int(batch_size), 4))
                    elif self.detected_vram_gb >= 14.0:
                        eff_batch = str(min(int(batch_size), 2))
                    else:
                        eff_batch = "1"
                else:
                    eff_batch = batch_size

                iw3_preset = "p5" if is_4k_eye_input else "p7"
                rate_desc = (
                    f"Target-Bitrate VBR ~{size_cap_plan['cap_gb']:g} GB ({size_cap_plan['target_kbps']}k, max {size_cap_plan['maxrate_kbps']}k)"
                    if size_cap_plan else f"AQ Capped-CQ VBR {eff_crf}"
                )
                print(
                    f"\n[2/4] Starting iw3 3D rendering ({out_mode_label}, {rate_desc}, Preset {iw3_preset}, "
                    f"Div {divergence}, Model {depth_model}, Res {resolution}, Batch {eff_batch}, Workers {eff_workers})..."
                )

                iw3_entry = [self.python_bin, self.temp_iw3_runner] if self.ensure_iw3_runner_script() else [self.python_bin, "-m", "iw3"]
                iw3_env = os.environ.copy()
                iw3_env["IW3_VAR_HOOK"] = "1" if is_var_imax else "0"
                iw3_env["IW3_HDR_DEPTH_HOOK"] = "1" if hdr_active else "0"
                iw3_env["IW3_NVENC_CQ"] = str(eff_crf)
                iw3_env["IW3_NVENC_MULTIPASS"] = "qres" if is_4k_eye_input else "fullres"
                iw3_env["IW3_NVENC_LOOKAHEAD"] = "16" if use_4kmax else "32"
                iw3_env["IW3_CAP_LEVEL"] = "" if use_4kmax else "5.1"

                if size_cap_plan:
                    iw3_env["IW3_CAP_TARGET_KBPS"] = str(size_cap_plan["target_kbps"])
                    iw3_env["IW3_CAP_MAXRATE_KBPS"] = str(size_cap_plan["maxrate_kbps"])
                    iw3_env["IW3_CAP_BUFSIZE_KBPS"] = str(size_cap_plan["bufsize_kbps"])
                elif use_4kmax:
                    iw3_env["IW3_CAP_TARGET_KBPS"] = "0"
                    iw3_env["IW3_CAP_MAXRATE_KBPS"] = "80000"
                    iw3_env["IW3_CAP_BUFSIZE_KBPS"] = "160000"
                else:
                    iw3_env["IW3_CAP_TARGET_KBPS"] = "0"
                    iw3_env["IW3_CAP_MAXRATE_KBPS"] = "60000"
                    iw3_env["IW3_CAP_BUFSIZE_KBPS"] = "120000"

                if hdr_active:
                    iw3_colorspace = "bt2020-pq-tv" if self.iw3_has_bt2020_pq else ("auto" if self.iw3_has_auto_cs else "unspecified")
                else:
                    iw3_colorspace = "bt709"

                iw3_command = iw3_entry + [
                    "-i", source_for_rendering, "-o", self.temp_silent_3d,
                    "--method", "row_flow_v3", "--divergence", divergence, "--depth-model", depth_model,
                    "--resolution", resolution, "--batch-size", eff_batch, "--max-workers", eff_workers,
                    "--max-fps", "128", "--colorspace", iw3_colorspace, "--depth-aa", "--edge-dilation", "2", "1",
                    "--ema-normalize", "--ema-decay", "0.85", "--ema-buffer", "45",
                    "--scene-detect", "--video-codec", "hevc_nvenc", "--pix-fmt", "yuv420p10le",
                    "--preset", iw3_preset, "--crf", eff_crf, "--yes"
                ]

                extra_gpu_flags = []
                used_iw3_hwaccel = False
                if self.iw3_hwaccel and self.iw3_has_hwaccel:
                    iw3_command.extend(["--hwaccel", self.iw3_hwaccel])
                    extra_gpu_flags.append(f"--hwaccel {self.iw3_hwaccel}")
                    used_iw3_hwaccel = True

                min_vram_no_offload = 23.0 if is_4k_eye_input else (22.0 if is_vda_family else 15.0)
                if self.iw3_has_disable_offload and self.detected_vram_gb >= min_vram_no_offload:
                    iw3_command.append("--disable-frame-offload")
                    extra_gpu_flags.append("--disable-frame-offload")

                if hdr_active:
                    extra_gpu_flags.append(f"--colorspace {iw3_colorspace} + PQ->sRGB Depth Hook")

                if extra_gpu_flags:
                    print(f" -> [IW3-GPU] Active hardware accelerations: {', '.join(extra_gpu_flags)}")

                if use_4khsbs:
                    iw3_command.append("--half-sbs")
                if use_pad_169:
                    if use_4khsbs:
                        print(f" -> [4KHSBS] Clean cropped {src_w}x{src_h} depth inference + post-3D --pad-mode 16:9 (exact 3840x2160 Half-SBS)")
                    iw3_command.extend(["--pad-mode", "16:9"])

                try:
                    subprocess.run(iw3_command, cwd=self.nunif_dir, env=iw3_env, check=True, stdin=subprocess.DEVNULL)
                    print("[OK] 3D rendering completed.")
                except subprocess.CalledProcessError:
                    if used_iw3_hwaccel:
                        print(f" -> [WARN] iw3 failed with --hwaccel {self.iw3_hwaccel} -> retrying cleanly with CPU decode...")
                        if os.path.exists(self.temp_silent_3d):
                            try:
                                os.remove(self.temp_silent_3d)
                            except Exception:
                                pass
                        idx_hw = iw3_command.index("--hwaccel")
                        retry_cmd = iw3_command[:idx_hw] + iw3_command[idx_hw + 2:]
                        try:
                            subprocess.run(retry_cmd, cwd=self.nunif_dir, env=iw3_env, check=True, stdin=subprocess.DEVNULL)
                            print("[OK] 3D rendering completed (CPU decode fallback).")
                        except subprocess.CalledProcessError:
                            return False
                    else:
                        return False

        print("\n[3/4] Preparing 3D subtitles, HDR metadata & muxing final MKV...")
        w, h = self.get_video_dimensions(self.temp_silent_3d)
        d_width, d_height = (w, h) if (use_4kmax or use_4khsbs) else (w, h * 2)
        sub_mkv_args, strip_orig_subs = self.prepare_3d_subtitles(
            abs_input_video, d_width, d_height, native_aspect=use_4kmax, is_hdr_output=hdr_active
        )

        if hdr_active:
            video_for_mux, hdr_mux_label = self.prepare_hdr_video_for_mux(hdr_meta, crop_active_for_hdr, abs_input_video)
            hdr_mkv_colour_args = self.build_mkvmerge_hdr_colour_args(hdr_meta)
            print(f" -> [MUX-HDR] Writing Matroska HDR10 / SMPTE ST 2086 headers ({hdr_mux_label})...")
        else:
            video_for_mux = self.temp_silent_3d
            hdr_mkv_colour_args = []

        def _build_mux_cmd(drop_input_subs=False, fix_bitstream=True):
            stereo_val = "0:1" if use_4khsbs else "0:0"
            cmd = [self.mkvmerge_bin, "-o", abs_output_file, "--title", clean_movie_title, "--video-tracks", "0", "--stereo-mode", stereo_val]
            if orig_fps:
                cmd.extend(["--default-duration", f"0:{orig_fps}p"])
                if fix_bitstream and not video_for_mux.lower().endswith(".hevc"):
                    cmd.extend(["--fix-bitstream-timing-information", "0:1"])
            if hdr_mkv_colour_args:
                cmd.extend(hdr_mkv_colour_args)
            cmd.append(video_for_mux)
            if strip_orig_subs or drop_input_subs:
                cmd.extend(["--no-subtitles", "--no-attachments"])
            elif not abs_input_video.lower().endswith(".mkv"):
                cmd.append("--no-attachments")
            cmd.extend(["--no-video", "--no-buttons", abs_input_video])
            if sub_mkv_args:
                cmd.extend(sub_mkv_args)
            return cmd

        mux_ok = False
        try:
            rc, stalled, out_lines = self.run_mkvmerge_with_watchdog(_build_mux_cmd(False, True), abs_output_file, stall_timeout_sec=60)
            if rc in (0, 1) and not stalled:
                mux_ok = True
            else:
                if os.path.exists(abs_output_file):
                    try:
                        os.remove(abs_output_file)
                    except Exception:
                        pass
                if not stalled and orig_fps:
                    drop_subs_retry = not strip_orig_subs
                    extra_note = " & dropping original subtitles" if drop_subs_retry else ""
                    print(f"    [WARN] mkvmerge exited with code {rc} -> retrying without --fix-bitstream-timing-information{extra_note}...")
                    rc, stalled, out_lines = self.run_mkvmerge_with_watchdog(
                        _build_mux_cmd(drop_subs_retry, False), abs_output_file, stall_timeout_sec=60
                    )
                    if rc in (0, 1) and not stalled:
                        mux_ok = True
                elif not stalled and not strip_orig_subs:
                    print("    [WARN] mkvmerge failed with source subtitles -> retrying without original subtitles...")
                    rc, stalled, out_lines = self.run_mkvmerge_with_watchdog(
                        _build_mux_cmd(True, False), abs_output_file, stall_timeout_sec=60
                    )
                    if rc in (0, 1) and not stalled:
                        mux_ok = True

            if not mux_ok:
                if out_lines and not stalled:
                    print("    [WARN] Last mkvmerge output:")
                    for line in out_lines[-4:]:
                        print(f"        {line}")
                mux_ok = self.mux_with_ffmpeg_fallback(
                    abs_input_video, abs_output_file, clean_movie_title, self._last_sub_tracks, strip_orig_subs,
                    video_input_path=video_for_mux, orig_fps=orig_fps,
                    is_hdr_output=hdr_active, hdr_mkv_colour_args=hdr_mkv_colour_args
                )
        except Exception as e:
            print(f"\n[WARN] mkvmerge execution error ({e}) -> attempting FFmpeg fallback...")
            mux_ok = self.mux_with_ffmpeg_fallback(
                abs_input_video, abs_output_file, clean_movie_title, self._last_sub_tracks, strip_orig_subs,
                video_input_path=video_for_mux, orig_fps=orig_fps,
                is_hdr_output=hdr_active, hdr_mkv_colour_args=hdr_mkv_colour_args
            )

        if not mux_ok:
            print("\n[ERROR] Both mkvmerge and FFmpeg fallback failed to mux audio/subtitles.")
            return False

        if use_4khsbs:
            print(f"\n[4/4] Setting 4K Half-SBS display geometry ({d_width}x{d_height}) & stereo-mode=1 (SBS left-first)...")
            mkv_set_cmd = [
                self.mkvpropedit_bin, abs_output_file, "--edit", "track:v1",
                "--set", "display-unit=0", "--set", f"display-width={d_width}",
                "--set", f"display-height={d_height}", "--set", "stereo-mode=1"
            ]
            mkv_del_stereo_cmd = None
        else:
            if use_4kmax:
                print(f"\n[4/4] Setting native 4kmax Full-SBS display geometry ({d_width}x{d_height}) & stripping stereo-mode flags...")
            else:
                print(f"\n[4/4] Setting Full-SBS display geometry ({d_width}x{d_height}) & stripping stereo-mode flags...")
            mkv_set_cmd = [
                self.mkvpropedit_bin, abs_output_file, "--edit", "track:v1",
                "--set", "display-unit=0", "--set", f"display-width={d_width}", "--set", f"display-height={d_height}"
            ]
            mkv_del_stereo_cmd = [self.mkvpropedit_bin, abs_output_file, "--edit", "track:v1", "--delete", "stereo-mode"]

        for attempt in range(3):
            try:
                subprocess.run(mkv_set_cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
                if mkv_del_stereo_cmd is not None:
                    subprocess.run(mkv_del_stereo_cmd, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
                self.clean_temp_files()
                print(f"[SUCCESS] Output generated: {abs_output_file}")
                return True
            except Exception as e:
                if attempt < 2:
                    time.sleep(2)
                else:
                    print(f"\n[ERROR] Failed to write MKV header metadata: {e}")
                    return False

    # =========================================================
    # WATCH-FOLDER LOOP
    # =========================================================
    def run_watch_loop(self):
        for d in (self.work_dir, self.failed_local_dir, self.output_dir):
            os.makedirs(d, exist_ok=True)
        if self.vulkan_gpu_idx is None:
            self.vulkan_gpu_idx, _ = self.detect_nvidia_vulkan_index()

        self.ensure_subtitle_tools()
        self.clean_temp_files(keep_preprocessed=True, keep_silent_3d=True, keep_state=True)
        print(f"\n[WATCH] Waiting for media files ({', '.join(VIDEO_EXTS)}) in: {self.watch_dir}  (CTRL+C to stop)")

        try:
            while True:
                self.sweep_orphaned_staged_outputs()

                c_videos = [f for f in self.list_video_files(self.work_dir, ignore_temp=True) if f not in self.failed_files]
                if c_videos:
                    input_video_c = c_videos[0]
                    filename = os.path.basename(input_video_c)
                    source_video_nas = os.path.join(self.watch_dir, filename)
                    if not self.is_file_ready(input_video_c, wait_sec=2):
                        time.sleep(5)
                        continue
                    if not self.has_nonzero_header(input_video_c):
                        print(f"\n[ERROR] Corrupt 0x00 null-byte header in work_dir (incomplete pre-allocated file): {filename}")
                        q_dest = os.path.join(self.failed_local_dir, filename)
                        try:
                            shutil.move(input_video_c, q_dest)
                            print(f" -> Quarantined to: {q_dest}")
                        except Exception:
                            self.failed_files.add(input_video_c)
                        continue
                    print(f"\n[QUEUE] Resuming local file in work_dir: {filename}")
                else:
                    e_videos = [f for f in self.list_video_files(self.watch_dir, ignore_temp=True) if f not in self.failed_files]
                    if not e_videos:
                        time.sleep(10)
                        continue
                    source_video_nas = e_videos[0]
                    filename = os.path.basename(source_video_nas)
                    if not self.is_file_ready(source_video_nas, wait_sec=5):
                        time.sleep(5)
                        continue
                    if not self.has_nonzero_header(source_video_nas):
                        tries = self.null_header_counts.get(source_video_nas, 0) + 1
                        self.null_header_counts[source_video_nas] = tries
                        if tries < 3:
                            print(f"\n[WAIT] {filename} has 0x00 pre-allocated header (check {tries}/3) -> waiting for writer...")
                            time.sleep(10)
                            continue
                        print(f"\n[ERROR] Corrupt 0x00 null-byte file header in watch_dir (skipping): {filename}")
                        self.failed_files.add(source_video_nas)
                        continue
                    self.null_header_counts.pop(source_video_nas, None)

                    print("\n" + "=" * 70)
                    print(f" NEW MOVIE DETECTED: {filename}")
                    print("=" * 70)
                    input_video_c = os.path.join(self.work_dir, filename)
                    try:
                        shutil.move(source_video_nas, input_video_c)
                    except Exception:
                        self.failed_files.add(source_video_nas)
                        continue

                base_name = os.path.splitext(filename)[0]
                for ext in VIDEO_EXTS:
                    while base_name.lower().endswith(ext):
                        base_name = base_name[:-len(ext)].strip()

                use_denoise, use_crop, use_imax, use_var, use_mvhevc = False, True, False, False, False
                use_4kmax = self.default_4kmax
                use_4khsbs = False if use_4kmax else self.default_4khsbs
                use_hdr = self.default_hdr
                explicit_hdr_tag = False
                prep_crf, use_crf, use_divergence = self.prep_crf, self.final_crf, self.divergence
                use_model, use_resolution, use_batch = self.depth_model, self.resolution, self.batch_size

                if re.search(r"(?i)(?<![A-Za-z0-9])mvhevc(?![A-Za-z0-9])", base_name):
                    use_mvhevc = True
                    print("[TAG] 'mvhevc' -> Direct 4K MV-HEVC (Dolby Vision P20) GPU mode")
                    base_name = self.remove_tag_cleanly(base_name, "mvhevc")
                if re.search(r"(?i)(?<![A-Za-z0-9])4khsbs(?![A-Za-z0-9])", base_name):
                    use_4khsbs = True
                    use_4kmax = False
                    print("[TAG] '4khsbs' -> 4K Half-SBS (3840x2160 / AR glasses & 4K TV) mode enabled")
                    base_name = self.remove_tag_cleanly(base_name, "4khsbs")
                if re.search(r"(?i)(?<![A-Za-z0-9])4kmax(?![A-Za-z0-9])", base_name):
                    use_4kmax = True
                    use_4khsbs = False
                    print("[TAG] '4kmax' -> Dual-4K Full-SBS (7680x2160 / VR & 8K) mode enabled")
                    base_name = self.remove_tag_cleanly(base_name, "4kmax")
                if re.search(r"(?i)(?<![A-Za-z0-9])(hdr3d|keephdr)(?![A-Za-z0-9])", base_name):
                    use_hdr = True
                    explicit_hdr_tag = True
                    print("[TAG] 'hdr3d' -> Native 10-bit HDR10 / Dolby Vision 8.1 / HDR10+ 3D output enabled")
                    base_name = self.remove_tag_cleanly(base_name, "hdr3d")
                    base_name = self.remove_tag_cleanly(base_name, "keephdr")
                if re.search(r"(?i)(?<![A-Za-z0-9])sdr(?![A-Za-z0-9])", base_name):
                    use_hdr = False
                    explicit_hdr_tag = False
                    print("[TAG] 'sdr' -> Forcing 10-bit BT.709 SDR tonemapping")
                    base_name = self.remove_tag_cleanly(base_name, "sdr")
                if re.search(r"(?i)(?<![A-Za-z0-9])nocrop(?![A-Za-z0-9])", base_name):
                    use_crop = False
                    print("[TAG] 'nocrop' -> Auto-crop disabled")
                    base_name = self.remove_tag_cleanly(base_name, "nocrop")
                if re.search(r"(?i)(?<![A-Za-z0-9])imax(?![A-Za-z0-9])", base_name):
                    use_imax = True
                    print("[TAG] 'imax' -> Constant 4:3 / pillarbox mode")
                    base_name = self.remove_tag_cleanly(base_name, "imax")
                if re.search(r"(?i)(?<![A-Za-z0-9])var(?![A-Za-z0-9])", base_name):
                    use_var = True
                    print("[TAG] 'var' -> Variable aspect ratio IMAX mode")
                    base_name = self.remove_tag_cleanly(base_name, "var")
                if re.search(r"(?i)(?<![A-Za-z0-9])grain(?![A-Za-z0-9])", base_name):
                    use_denoise = True
                    print("[TAG] 'grain' -> Post-scale hqdn3d denoiser enabled")
                    base_name = self.remove_tag_cleanly(base_name, "grain")
                if re.search(r"(?i)(?<![A-Za-z0-9])animation(?![A-Za-z0-9])", base_name):
                    use_divergence = self.anim_divergence
                    print(f"[TAG] 'animation' -> Divergence set to {use_divergence}")
                    base_name = self.remove_tag_cleanly(base_name, "animation")
                if re.search(r"(?i)(?<![A-Za-z0-9])vdam(?![A-Za-z0-9])", base_name):
                    use_model, use_resolution, use_batch = "VDA_Metric_L", self.vda_resolution, self.vda_batch_size
                    print(f"[TAG] 'vdam' -> Metric Video Depth Anything Large (Res {use_resolution}, Batch {use_batch})")
                    base_name = self.remove_tag_cleanly(base_name, "vdam")
                if re.search(r"(?i)(?<![A-Za-z0-9])vda(?![A-Za-z0-9])", base_name):
                    use_model, use_resolution, use_batch = "VDA_L", self.vda_resolution, self.vda_batch_size
                    print(f"[TAG] 'vda' -> Video Depth Anything Large (Res {use_resolution}, Batch {use_batch})")
                    base_name = self.remove_tag_cleanly(base_name, "vda")

                for kodi_tag in ("3d", "sbs", "hsbs", "fsbs", "mvc"):
                    base_name = self.remove_tag_cleanly(base_name, kodi_tag)

                suffix_str = f" {self.output_suffix}" if self.output_suffix else ""
                output_video_staged = os.path.join(self.output_dir, f"{base_name}{suffix_str}.mkv")

                success = self.process_single_movie(
                    input_video_c, output_video_staged, use_denoise, prep_crf, use_crf,
                    use_divergence, use_model, use_resolution, use_crop, use_imax, use_var,
                    use_mvhevc, use_4kmax, use_4khsbs, use_hdr, use_batch,
                    explicit_hdr_tag=explicit_hdr_tag
                )

                if success and os.path.exists(output_video_staged):
                    try:
                        os.remove(input_video_c)
                    except Exception:
                        pass

                    next_videos = [f for f in self.list_video_files(self.watch_dir, ignore_temp=True) if f not in self.failed_files]
                    if next_videos and self.is_file_ready(next_videos[0], wait_sec=3) and self.has_nonzero_header(next_videos[0]):
                        next_filename = os.path.basename(next_videos[0])
                        print(f"\n[PREFETCH] Staging next movie -> work_dir ({next_filename})...")
                        try:
                            shutil.move(next_videos[0], os.path.join(self.work_dir, next_filename))
                        except Exception:
                            pass

                    if self.active_transfer_thread is not None and self.active_transfer_thread.is_alive():
                        self.active_transfer_thread.join()

                    final_dest = os.path.join(self.final_dir, os.path.basename(output_video_staged))
                    self.active_transfer_thread = threading.Thread(
                        target=self.background_move_to_final, args=(output_video_staged, final_dest)
                    )
                    self.active_transfer_thread.start()
                else:
                    print(f"\n[ABORT] Processing failed for {filename}")
                    moved_away = False
                    try:
                        shutil.move(input_video_c, source_video_nas)
                        self.failed_files.add(source_video_nas)
                        moved_away = True
                    except Exception:
                        fallback_path = os.path.join(self.failed_local_dir, filename)
                        try:
                            shutil.move(input_video_c, fallback_path)
                            moved_away = True
                        except Exception:
                            pass
                    if not moved_away:
                        self.failed_files.add(input_video_c)
                    self.clean_temp_files(keep_preprocessed=True, keep_silent_3d=True, keep_state=True)

                print(f"\n[WATCH] Waiting for next file in {self.watch_dir} (CTRL+C to stop)")
                time.sleep(5)

        except KeyboardInterrupt:
            print("\n[EXIT] CTRL+C received. Shutting down cleanly...")
            if self.active_transfer_thread is not None and self.active_transfer_thread.is_alive():
                print("[EXIT] Waiting for background transfer to finish...")
                self.active_transfer_thread.join()
            print("[EXIT] Done.")


def main():
    parser = argparse.ArgumentParser(description=APP_BANNER)
    parser.add_argument("-c", "--config", default=DEFAULT_CONFIG_PATH, help="Path to config.json")
    parser.add_argument("--setup", action="store_true", help="Launch interactive wizard to create/update config.json")
    parser.add_argument("--check", action="store_true", help="Run prerequisite checks only and exit")
    args = parser.parse_args()

    print("=" * 70)
    print(f" {APP_BANNER}")
    print("=" * 70)

    if args.setup:
        cfg = run_interactive_setup(args.config)
    else:
        cfg = load_config(args.config)

    pipeline = Cinema3DPipeline(cfg)

    ok = pipeline.check_prerequisites(verbose=True)
    if args.check:
        sys.exit(0 if ok else 1)
    if not ok:
        print("[ABORT] Fix missing prerequisites before running the pipeline (or re-run with --setup).")
        sys.exit(1)

    if args.setup:
        start_now = input("Start watch-folder pipeline now? [Y/n]: ").strip().lower()
        if start_now not in ("", "y", "yes"):
            print("[EXIT] Setup complete. Run 'cinema3d_pipeline.py' anytime to start.")
            sys.exit(0)

    pipeline.run_watch_loop()


if __name__ == "__main__":
    main()
