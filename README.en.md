# Claude Skills

[한국어](README.md) | English

[![test](https://github.com/s26064-crypto/claude-skills/actions/workflows/test.yml/badge.svg)](https://github.com/s26064-crypto/claude-skills/actions/workflows/test.yml)

A collection of skills for Claude Code.

| Skill | What it does |
|---|---|
| [video-watcher](video-watcher/) | Skims a video file and rewinds where needed, the way a person watches it, and lines up screen changes, speech and sounds on one timeline |

## video-watcher

Claude can't play videos. It only sees pictures and text. If you pull one frame every 1–2 seconds, Claude misses text that shows for 0.3 seconds, fast movements and caption changes, and wastes pictures on screens that don't change. This skill watches a video the way a person does.

- **Skim:** compares every frame to find scene cuts, movement, small changes such as captions, and changes that flash up between pictures, then takes more pictures where things change.
- **Rewind:** looks again closely, only at the parts that are unclear.
- **Listen:** writes down the speech (faster-whisper), tells kinds of sound apart, such as sound effects and music (YAMNet), and puts them on the same timeline.

Answers describe only what happens in the video, in plain words, without the analysis steps. All analysis runs on your own PC. The video is only read and is never uploaded anywhere.

The skill's own files (its instructions and the tool's output) are written in Korean. Requests in English turn it on too, and the answer comes back in English.

### Install

Copy the `video-watcher` folder to one of these places:

- For all projects: `~/.claude/skills/video-watcher/`
- For one project: `<project>/.claude/skills/video-watcher/`

All you need is Python 3 (tested with 3.12 and 3.14). You don't need ffmpeg (it uses PyAV). Every push is tested automatically on Windows, Mac and Linux, from first-time setup to analyzing test videos.

On first use, Claude runs `scripts/setup_env.py` to create a dedicated venv in `%LOCALAPPDATA%\video-watcher` (`~/.cache/video-watcher` on Mac and Linux) and install the packages (`requirements.txt`). Models are downloaded the first time they are needed (YAMNet about 14 MB, whisper 75–460 MB).

### Use

In Claude Code, ask about a video file:

```
Analyze this video: C:\Videos\clip.mp4
Summarize this video
What's on screen around 3 seconds?
```

### Tests

```
<python in the venv> -m pytest video-watcher/tests
```

`video-watcher/evals/` has two evals in skill-creator format: catching text that shows for 0.3 seconds along with a beep, and telling which way a fast-moving box goes.

## License

[MIT License](LICENSE). Anyone may use, change and redistribute it, and put it in other skills, including for commercial use. Just keep the copyright notice and the license text in copies.

The packages and models downloaded on first use (PyAV, faster-whisper, YAMNet and others) are not part of this repository and follow their own licenses.
