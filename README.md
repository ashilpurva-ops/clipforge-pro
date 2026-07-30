# ClipForge Pro

AI-powered video editor for social media clips. One-click auto-produce, smart chop, split-screen, captions, and more.

---

## Quick Start

### 1. Fix pip first (if you see a PermissionError)

This is a known Anaconda bug — pip crashes if launched from a deleted or restricted directory.

**Fix (run this first):**
```bash
cd ~
python -m pip install --upgrade pip
```

Or using conda:
```bash
conda install pip
```

---

### 2. Run setup

```bash
cd ~/path/to/clipforge
python setup.py
```

This installs all dependencies and finds ffmpeg automatically.

---

### 3. Start the server

```bash
python app.py
```

Open **http://localhost:5000** in your browser.

---

## Manual install (if setup.py fails)

Always `cd ~` first to avoid the Anaconda permission bug:

```bash
cd ~
pip install flask anthropic faster-whisper imageio-ffmpeg python-dotenv
```

Or with conda:
```bash
conda install flask
pip install anthropic faster-whisper imageio-ffmpeg python-dotenv
```

---

## Dependencies

| Package | Purpose |
|---|---|
| `flask` | Web server |
| `anthropic` | Claude AI (analysis, captions, chop) |
| `imageio-ffmpeg` | Bundled ffmpeg — no system install needed |
| `faster-whisper` | Transcription (optional) |
| `python-dotenv` | `.env` file support |

---

## API Key

You need an [Anthropic API key](https://console.anthropic.com) for AI features.

**Three ways to add it:**
1. Paste it in the app — click the ● dot (top-right corner) → Settings
2. Add to `.env` file: `ANTHROPIC_API_KEY=sk-ant-...`
3. Export in shell: `export ANTHROPIC_API_KEY=sk-ant-...`

Video upload, playback, and export work without a key.

---

## Troubleshooting

**`PermissionError: [Errno 1] Operation not permitted` from pip**
```bash
cd ~
python -m pip install --upgrade pip
# then re-run setup
```

**`command not found: ffmpeg`**  
Not needed — `imageio-ffmpeg` bundles its own ffmpeg binary automatically.

**Port 5000 already in use**
```bash
python app.py --port 5001
# then open http://localhost:5001
```

**AI features return errors**  
Check your API key is set — click the ● dot top-right in the app.
