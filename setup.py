"""
ClipForge Pro — Setup Script
Run once before starting the server:  python setup.py
"""
import sys, os, subprocess, shutil

def run(cmd, **kw):
    return subprocess.run(cmd, **kw)

def banner(msg):
    print(f"\n{'─'*54}\n  {msg}\n{'─'*54}")

# ── 1. Python version ─────────────────────────────────────
banner("Checking Python version")
if sys.version_info < (3, 9):
    print(f"  ✗  Python {sys.version} — need 3.9+")
    sys.exit(1)
print(f"  ✓  Python {sys.version.split()[0]}")

# ── 2. Fix pip if broken (Anaconda permission bug) ────────
banner("Checking pip")
r = run([sys.executable, "-m", "pip", "--version"],
        capture_output=True, text=True)
if r.returncode != 0:
    print("  ⚠  pip appears broken — attempting self-repair…")
    # Re-install pip using ensurepip
    run([sys.executable, "-m", "ensurepip", "--upgrade"],
        capture_output=True)
    # Upgrade pip from a safe directory
    run([sys.executable, "-m", "pip", "install", "--upgrade", "pip"],
        capture_output=True, cwd=os.path.expanduser("~"))
    r2 = run([sys.executable, "-m", "pip", "--version"],
             capture_output=True, text=True)
    if r2.returncode != 0:
        print("  ✗  pip still broken. Try:\n")
        print("     cd ~")
        print("     conda install pip")
        print("     (or)  python -m ensurepip --upgrade")
        sys.exit(1)
print(f"  ✓  {r.stdout.strip() or 'pip ok'}")

# ── 3. Install packages (always run from home dir) ────────
banner("Installing packages")
packages = [
    "flask>=3.0",
    "anthropic>=0.40",
    "python-dotenv>=1.0",
    "imageio-ffmpeg>=0.5",   # bundles ffmpeg — no system install needed
    "faster-whisper>=1.0",   # optional: transcription
]
home = os.path.expanduser("~")
for pkg in packages:
    print(f"  Installing {pkg} …", end=" ", flush=True)
    r = run(
        [sys.executable, "-m", "pip", "install", pkg, "-q"],
        capture_output=True, text=True,
        cwd=home          # ← key fix: valid working directory
    )
    if r.returncode == 0:
        print("✓")
    else:
        # Try with --user as fallback
        r2 = run(
            [sys.executable, "-m", "pip", "install", pkg, "-q", "--user"],
            capture_output=True, text=True, cwd=home
        )
        if r2.returncode == 0:
            print("✓ (--user)")
        else:
            print(f"⚠  {r.stderr.strip()[:120]}")

# ── 4. Locate ffmpeg ──────────────────────────────────────
banner("Locating ffmpeg")
ffmpeg_exe = None

try:
    import imageio_ffmpeg
    exe = imageio_ffmpeg.get_ffmpeg_exe()
    if exe and os.path.isfile(exe):
        ffmpeg_exe = exe
        print(f"  ✓  imageio-ffmpeg bundled binary:\n     {exe}")
except Exception as e:
    print(f"  ⚠  imageio-ffmpeg not usable: {e}")

if not ffmpeg_exe:
    found = shutil.which("ffmpeg")
    if found:
        ffmpeg_exe = found
        print(f"  ✓  System ffmpeg: {found}")

if not ffmpeg_exe:
    print("  ✗  ffmpeg not found.\n")
    print("  Install with one of:")
    print("    pip install imageio-ffmpeg     ← easiest, no system install")
    print("    brew install ffmpeg            ← macOS")
    print("    sudo apt install ffmpeg        ← Ubuntu/Debian/WSL")
    sys.exit(1)

r = run([ffmpeg_exe, "-version"], capture_output=True, text=True, timeout=10)
ver = (r.stdout or r.stderr).splitlines()[0] if r.returncode == 0 else "unknown"
print(f"  ✓  {ver}")

# Write to .env
env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
lines = []
if os.path.exists(env_path):
    with open(env_path) as f:
        lines = [l for l in f.readlines() if not l.startswith("FFMPEG_PATH=")]
lines.append(f"FFMPEG_PATH={ffmpeg_exe}\n")
with open(env_path, "w") as f:
    f.writelines(lines)
print(f"  ✓  Saved to .env")

# ── 5. API key check ──────────────────────────────────────
banner("Anthropic API key")
try:
    from dotenv import load_dotenv
    load_dotenv(dotenv_path=env_path, override=True)
except ImportError:
    pass

key = os.getenv("ANTHROPIC_API_KEY", "").strip()
if key:
    print(f"  ✓  Key found (…{key[-6:]})")
else:
    print("  ⚠  Not set — AI features won't work until you add it.\n")
    print("  Option A — add to .env file:")
    print("    echo 'ANTHROPIC_API_KEY=sk-ant-...' >> .env\n")
    print("  Option B — set in shell:")
    print("    export ANTHROPIC_API_KEY=sk-ant-...\n")
    print("  Option C — paste it in the app Settings (⚙ key icon, top-right)")

# ── 6. Done ───────────────────────────────────────────────
print("\n" + "═"*54)
print("  ✓  Setup complete!")
print("═"*54)
print()
print("  Start the server:")
print("    python app.py")
print()
print("  Then open in your browser:")
print("    http://localhost:5000")
print()
