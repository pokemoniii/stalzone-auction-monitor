"""Pack stalzone-launcher.exe + Rust release + Python onefile + assets into one standalone EXE."""
from __future__ import annotations

import os
import shutil
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LAUNCHER_EXE = ROOT / "launcher" / "target" / "release" / "stalzone-launcher.exe"
RUST_RELEASE = ROOT / "rust-tauri" / "src-tauri" / "target" / "release"
RUST_EXE = RUST_RELEASE / "stalzone-auction-monitor.exe"
WEBVIEW2_DLL = RUST_RELEASE / "WebView2Loader.dll"
PYTHON_EXE = ROOT / "dist" / "STALZONE-Auction-Monitor.exe"
ASSETS_DIR = ROOT / "assets"
OUT_EXE = ROOT / "STALZONE-Auction-Monitor.exe"


def main() -> int:
    for p in (LAUNCHER_EXE, RUST_EXE, WEBVIEW2_DLL, PYTHON_EXE, ASSETS_DIR):
        if not p.exists():
            print(f"ERROR: Missing required input: {p}", file=sys.stderr)
            return 1

    # Guard against packing a Rust binary built without --features custom-protocol
    rust_dist_assets = ROOT / "rust-tauri" / "dist" / "assets"
    js_bundles = sorted(rust_dist_assets.glob("index-*.js")) if rust_dist_assets.exists() else []
    rust_bytes = RUST_EXE.read_bytes()
    if not js_bundles or not any(b.name.encode("ascii") in rust_bytes for b in js_bundles):
        print(
            "ERROR: stalzone-auction-monitor.exe does NOT contain embedded frontendDist assets! "
            "Rebuild with `npm run build` then `cargo build --release --features custom-protocol`.",
            file=sys.stderr,
        )
        return 1

    tmp_zip = ROOT / "launcher" / "payload.zip"
    print("Creating payload archive...")
    with zipfile.ZipFile(tmp_zip, "w", allowZip64=True) as zf:
        zf.write(RUST_EXE, "stalzone-rust.exe", compress_type=zipfile.ZIP_DEFLATED, compresslevel=6)
        zf.write(WEBVIEW2_DLL, "WebView2Loader.dll", compress_type=zipfile.ZIP_DEFLATED, compresslevel=6)
        # PyInstaller onefile is already compressed internally; store for instant extraction
        zf.write(PYTHON_EXE, "stalzone-python.exe", compress_type=zipfile.ZIP_STORED)

        asset_count = 0
        for f in sorted(ASSETS_DIR.rglob("*")):
            if f.is_file():
                arcname = f.relative_to(ROOT).as_posix()
                zf.write(f, arcname, compress_type=zipfile.ZIP_DEFLATED, compresslevel=6)
                asset_count += 1

    print(f"Payload archive created ({tmp_zip.stat().st_size / 1024 / 1024:.2f} MB, {asset_count} asset files).")

    tmp_out = OUT_EXE.with_suffix(".exe.tmp")
    with open(tmp_out, "wb") as out:
        with open(LAUNCHER_EXE, "rb") as stub:
            shutil.copyfileobj(stub, out, length=1024 * 1024)
        with open(tmp_zip, "rb") as payload:
            shutil.copyfileobj(payload, out, length=1024 * 1024)

    tmp_zip.unlink(missing_ok=True)
    os.replace(tmp_out, OUT_EXE)

    # Verify the resulting EXE is readable as a valid ZIP archive
    with zipfile.ZipFile(OUT_EXE, "r") as zf:
        names = set(zf.namelist())
        for req in ("stalzone-rust.exe", "WebView2Loader.dll", "stalzone-python.exe"):
            assert req in names, f"Missing {req} in final EXE!"

    print(f"SUCCESS: {OUT_EXE} ({OUT_EXE.stat().st_size / 1024 / 1024:.2f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
