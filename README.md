# 클로드 스킬

한국어 | [English](README.en.md)

[![test](https://github.com/s26064-crypto/claude-skills/actions/workflows/test.yml/badge.svg)](https://github.com/s26064-crypto/claude-skills/actions/workflows/test.yml)

Claude Code에서 쓰는 스킬 모음이에요.

| 스킬 | 하는 일 |
|---|---|
| [video-watcher](video-watcher/) | 영상 파일을 사람처럼 훑고 되감아 보며 화면 변화, 대사, 소리를 시각에 맞춰 이해해요 |

## video-watcher

Claude는 영상을 재생하지 못하고 사진과 글만 봐요. 1~2초마다 사진을 한 장씩 뽑아 보면 0.3초짜리 글자나 빠른 동작, 바뀐 자막을 놓치고, 멈춘 화면에 사진을 낭비해요. 이 스킬은 사람이 영상을 볼 때처럼 봐요.

- **훑기:** 모든 프레임을 비교해서 장면 전환, 움직임, 자막 같은 작은 변화, 사진 사이에 잠깐 나타난 변화를 찾고, 변화가 있는 곳에 사진을 몰아서 뽑아요.
- **되감기:** 애매한 구간만 촘촘히 다시 봐요.
- **듣기:** 대사를 받아 적고(faster-whisper), 효과음·음악 같은 소리 종류를 가려서(YAMNet) 시각에 맞춰 붙여요.

답에는 분석 과정 없이 영상에서 일어난 일만 사람 말로 써요. 분석은 모두 내 PC 안에서 돌고, 영상은 읽기만 하며 어디에도 올리지 않아요.

### 설치

`video-watcher` 폴더를 다음 중 한 곳에 복사해요.

- 모든 프로젝트에서 쓰기: `~/.claude/skills/video-watcher/`
- 한 프로젝트에서만 쓰기: `<프로젝트>/.claude/skills/video-watcher/`

필요한 것은 Python 3이에요(3.12와 3.14로 시험해요). ffmpeg는 필요 없어요(PyAV를 써요). 저장소에 올릴 때마다 Windows·Mac·Linux에서 처음 설치부터 시험 영상 분석까지 자동으로 시험해요.

처음 쓸 때 Claude가 `scripts/setup_env.py`를 돌려 `%LOCALAPPDATA%\video-watcher`(Mac·Linux는 `~/.cache/video-watcher`)에 전용 venv를 만들고 패키지(`requirements.txt`)를 설치해요. 모델은 처음 쓸 때 내려받아요(YAMNet 약 14MB, whisper 75~460MB).

### 쓰기

Claude Code에서 영상 파일과 함께 말하면 돼요. 영어로 물으면 영어로 답해요.

```
영상 분석해줘 C:\Videos\clip.mp4
이 영상 요약해줘
3초쯤에 화면에 뭐가 나와?
```

### 테스트

```
<venv의 python> -m pytest video-watcher/tests
```

`video-watcher/evals/`에는 skill-creator 형식의 평가 문제 2개가 들어 있어요. 0.3초짜리 글자와 삐 소리를 잡는 문제, 빠르게 움직이는 상자의 방향을 맞히는 문제예요.

## 라이선스

[MIT 라이선스](LICENSE)예요. 누구나 자유롭게 쓰고, 고치고, 다시 배포하고, 다른 스킬에 넣을 수 있어요. 상업적으로 써도 돼요. 복사본에 저작권 표시와 라이선스 문구만 남겨 주세요.

처음 쓸 때 내려받는 패키지와 모델(PyAV, faster-whisper, YAMNet 등)은 이 저장소에 들어 있지 않고, 각자의 라이선스를 따라요.
