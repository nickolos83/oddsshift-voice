<p align="center">
  <h1 align="center">OddsShift Voice</h1>
  <p align="center"><strong>Hold. Speak. Sent.</strong></p>
  <p align="center">The fastest way to turn your voice into text on macOS.<br>No apps to switch. No buttons to click. Just hold a key, speak, and release.</p>
</p>

<!-- Replace with actual GIF recording -->
<!-- ![Demo](assets/demo.gif) -->

## What is this?

A tiny tool that lives in your terminal. Hold a key — your voice becomes text, pasted right where your cursor is. Like a walkie-talkie, but for text.

**Two modes:**

| Mode | Key | What happens |
|------|-----|-------------|
| **Dictate** | Hold `Left Option ⌥` | Speech → text pasted at cursor |
| **Dictate + Send** | Hold `Left Control ⌃` | Speech → text pasted + Enter pressed |

**Dictate + Send** is the killer feature. Hold the key in Slack, Discord, Telegram, or any chat — speak — release — message sent. One action, zero clicks.

## Quick Start

```bash
# 1. Clone
git clone https://github.com/nickolos83/oddsshift-voice.git
cd oddsshift-voice

# 2. Create virtual environment
python3 -m venv .venv
source .venv/bin/activate

# 3. Install dependencies
pip install -r requirements.txt

# 4. Add your API key
cp .env.example .env
# Edit .env and paste your OpenAI API key

# 5. Run
python voice.py
```

Done. Hold Left Option and start talking.

## Requirements

- **macOS** 12+
- **Python** 3.10+
- **OpenAI API key** — get one at [platform.openai.com](https://platform.openai.com)

On first run, macOS will ask for **Microphone** and **Accessibility** permissions for Terminal — grant both.

## Speech-to-Text Models

OddsShift Voice uses OpenAI's Whisper API by default. Here's how it compares:

| Provider | Model | Speed | Accuracy | Cost |
|----------|-------|-------|----------|------|
| **OpenAI** | `whisper-1` | ~2-3s | Excellent | ~$0.006/min |
| OpenAI | `gpt-4o-transcribe` | ~2-4s | Excellent | ~$0.006/min |
| Groq | Whisper Large v3 | <1s | Great | Free tier |
| Deepgram | Nova-2 | ~1-2s | Great | ~$0.0043/min |
| AssemblyAI | Universal | ~2-3s | Excellent | ~$0.01/min |

> **v1.0** ships with OpenAI Whisper. More providers coming based on demand.

### How much does it cost?

Almost nothing. A typical 10-second dictation costs **$0.001**. Even heavy use (100 dictations/day) is under **$3/month**.

## Configuration

All settings live in `.env`:

```bash
# Required
OPENAI_API_KEY=sk-...

# Optional: language hint (default: auto-detect)
# Supported: en, ru, es, de, fr, ja, zh, ko, pt, and 50+ more
# VOICE_LANGUAGE=en
```

## How It Works

1. You hold a key → microphone starts recording
2. You release → audio is sent to Whisper API
3. Transcribed text is copied to clipboard and pasted at your cursor
4. *(Dictate + Send mode)* Enter key is pressed automatically

A tiny floating overlay shows the current state:
- 🔴 **Waveform** — recording in progress
- ⏳ **Spinner** — transcribing

## Features

- **Two input modes** — dictate only, or dictate and send
- **Floating overlay** — minimal waveform indicator, stays out of your way
- **Auto language detection** — speak in any language, Whisper figures it out
- **History** — all transcriptions saved to `~/.voicetext/history.json`
- **Sound feedback** — subtle audio cues for start/stop
- **PortAudio recovery** — automatic retry if microphone glitches

## Troubleshooting

**"Mic error" or PortAudio crash**
- Check System Settings → Privacy & Security → Microphone → Terminal is enabled
- Try restarting the script

**Text not pasting**
- Check System Settings → Privacy & Security → Accessibility → Terminal is enabled

**Slow transcription**
- Normal Whisper latency is 2-3 seconds
- Longer recordings take proportionally longer

## Roadmap

- [ ] Windows support
- [ ] Groq provider (free, <1s transcription)
- [ ] Configurable hotkeys
- [ ] Menu bar app (no terminal needed)
- [ ] Text formatting via LLM (optional post-processing)

## License

MIT — do whatever you want.

---

<p align="center">
  Built by <a href="https://oddsshift.com">OddsShift</a> — Prediction Market Intelligence
</p>
