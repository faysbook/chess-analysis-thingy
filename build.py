#!/usr/bin/env python3
"""
ONE-CLICK BUILDER for Chess Coach.
Keep build.py, app.py and chess_coach.py in the same folder, then double-click
build.py (or run `python build.py`). It installs what it needs, downloads
Stockfish, and produces a single self-contained app next to this file:
    Windows -> ChessCoach.exe     macOS -> ChessCoach.app     Linux -> ChessCoach
The finished app has Stockfish built in. Nothing else is needed to run it.
"""
import json, os, platform, shutil, subprocess, sys, tarfile, tempfile, zipfile
from urllib.request import Request, urlopen

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
WIN, MAC = sys.platform.startswith("win"), sys.platform == "darwin"
ARM = platform.machine().lower() in ("arm64", "aarch64")
UA = {"User-Agent": "ChessCoachBuild"}


def run(*cmd):
    subprocess.check_call(list(cmd))


def get_stockfish():
    out = "stockfish.exe" if WIN else "stockfish"
    if os.path.exists(out):
        return out
    key = ("windows-arm64" if ARM else "windows-x86-64") if WIN else "macos-universal" if MAC \
        else ("linux-arm64" if ARM else "linux-x86-64")
    print("Downloading Stockfish (about 80 MB)...")
    rel = json.load(urlopen(Request("https://api.github.com/repos/official-stockfish/Stockfish/releases/latest", headers=UA)))
    asset = next(a for a in rel["assets"] if key in a["name"] and a["name"].endswith((".zip", ".tar.gz", ".tar")))
    tmp = tempfile.mkdtemp()
    path, dest = os.path.join(tmp, asset["name"]), os.path.join(tmp, "x")
    with urlopen(Request(asset["browser_download_url"], headers=UA)) as r, open(path, "wb") as f:
        shutil.copyfileobj(r, f)
    if path.endswith(".zip"):
        zipfile.ZipFile(path).extractall(dest)
    else:
        tarfile.open(path).extractall(dest)
    files = [os.path.join(d, f) for d, _, fs in os.walk(dest) for f in fs]
    shutil.copy(max(files, key=os.path.getsize), out)   # the engine is by far the biggest file
    os.chmod(out, 0o755)
    return out


def main():
    for need in ("app.py", "chess_coach.py"):
        if not os.path.exists(need):
            sys.exit(f"Missing {need}. Put build.py, app.py and chess_coach.py in the same folder.")
    pkgs = ["python-chess", "mss", "numpy", "pillow", "pyinstaller"]
    try:
        run(sys.executable, "-m", "pip", "install", "--upgrade", *pkgs)
    except subprocess.CalledProcessError:
        run(sys.executable, "-m", "pip", "install", "--upgrade", "--break-system-packages", *pkgs)
    sf = get_stockfish()
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--name", "ChessCoach",
           "--add-data", f"{sf}{';' if WIN else ':'}."]
    cmd += ["--windowed"] if MAC else ["--onefile", "--noconsole"]   # mac: .app bundle, others: single file
    run(*cmd, "app.py")

    built = "ChessCoach.app" if MAC else "ChessCoach.exe" if WIN else "ChessCoach"
    src = os.path.join("dist", built)
    if os.path.isdir(built): shutil.rmtree(built)
    elif os.path.exists(built): os.remove(built)
    shutil.move(src, built)
    for junk in ("build", "dist", "ChessCoach.spec"):
        shutil.rmtree(junk, ignore_errors=True) if os.path.isdir(junk) else (os.path.exists(junk) and os.remove(junk))
    print(f"\nDONE! Your app is here: {os.path.join(HERE, built)}\nDouble-click it to open.")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print("\nBuild failed:", e)
    if sys.stdin and sys.stdin.isatty():
        input("\nPress Enter to close...")
