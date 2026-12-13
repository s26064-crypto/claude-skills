# 클로드 스킬

한국어 | [English](README.en.md)

[![test](https://github.com/s26064-crypto/claude-skills/actions/workflows/test.yml/badge.svg)](https://github.com/s26064-crypto/claude-skills/actions/workflows/test.yml)

Claude Code에서 쓰는 스킬 모음이에요.

| 스킬 | 하는 일 |
|---|---|
| [test-teeth](test-teeth/) | 방금 바꾼 코드에 작은 버그를 일부러 심어 시험이 잡는지 확인하고, 빈틈을 메워요 |
| [video-watcher](video-watcher/) | 영상 파일을 사람처럼 훑고 되감아 보며 화면 변화, 대사, 소리를 시각에 맞춰 이해해요 |

## test-teeth

**시험이 통과했어요. 그런데 코드가 틀렸어도 실패했을까요?**

Claude가 코드와 시험을 함께 쓰면, 시험은 이미 생각해 둔 경우만 확인하기 쉬워요. 경계값(`>= 18`인지 `> 18`인지), 기본값, 0, 아무도 부르지 않은 분기는 시험하지 않은 채로 남아요. 그래서 그 줄이 망가져도 시험은 계속 통과해요.

test-teeth는 이걸 직접 확인해요. 방금 바꾼 줄에 작은 버그를 하나씩 심고(`>=`를 `>`로, `&&`를 `||`로, `return x`를 `return null`로, `12`를 `13`으로, `cart.add(item);` 같은 줄을 통째로 빼고) 시험을 돌린 뒤 그 줄을 원래대로 돌려놔요. 시험이 알아채지 못한 버그는 **살아남은** 버그예요. 살아남은 버그는 시험이 제대로 확인하지 않는 줄을 정확히 가리켜요. 그러면 Claude는 그 버그를 잡는 시험을 쓰거나, 결과가 절대 달라지지 않는 변화라면 이유를 한 줄로 적고 다시 돌려요.

```
$ python test-teeth/scripts/teeth.py run --cmd "node --test"
test-teeth: 15 mutants on 7 lines in 1 files · tests: node --test (baseline 0.1s)
caught 5 · survived 10 · score 33%

SURVIVED - the tests still pass with these bugs planted:
  price.js:6  [boundary <=]
      - if (age <= 6) {
      + if (age < 6) {
  price.js:10  [&&->||]
      - if (isStudent && age < 26) {
      + if (isStudent || age < 26) {
  price.js:11  [-= -> +=]
      - price -= 4;
      + price += 4;
  ...
```

- **바꾼 줄만:** `git diff`에 나온 줄(또는 `--base main`, `--files`로 고른 곳)에만 버그를 심어요. 그래서 몇 시간이 아니라 몇 초에서 몇 분이면 끝나요.
- **시험 명령이 있는 언어면 다 돼요:** `pytest`, `npm test`, `vitest`, `go test ./...`, `cargo test`, `mvn test`, `dotnet test`, 그냥 `javac && java`도 돼요. 버그를 심는 규칙이 글자 단위라서 Python, JavaScript/TypeScript, Java, Kotlin, Go, Rust, C#, C/C++, Ruby, PHP, Swift, Dart에 쓸 수 있어요. 이 저장소에서 시험한 언어는 Python, JavaScript, Java예요.
- **설치할 것이 없어요:** 파이썬 파일 하나에 표준 라이브러리만 써요.
- **시험이 잡을 수 있는 버그만 세요:** 컴파일이 안 되는 버그(Java에서 `"Fee: " + x`를 `"Fee: " - x`로 바꾼 것 등)는 시험이 그 줄을 보든 안 보든 빌드가 실패해요. 그래서 `didn't compile`로 따로 적고 점수에 넣지 않아요. 파이썬은 돌리기 전에 미리 확인하고, javac·Maven·Gradle·Kotlin·TypeScript·Go·Rust·C#·C/C++·Swift·Dart는 출력에 나온 빌드 오류를 읽어서 알아봐요.
- **안전해요:**
  - 버그를 하나 심고 시험이 끝나면 바로 파일을 돌려놔요. Ctrl+C를 눌러도 돌려놔요.
  - 프로그램이 강제로 꺼졌으면 `teeth.py restore`로 원래 파일을 되살려요. 그 사이에 누가 고친 파일은 덮어쓰지 않아요.
  - 버그 때문에 시험이 멈추면 잡은 것으로 치고, 시험 프로그램과 그 자식 프로그램까지 모두 꺼요.

### 효과가 있나요?

Claude Sonnet에게 똑같이 대충 시켰어요. 스킬 없이 2번, 스킬과 함께 2번이에요. 시킨 말은 *"`retry` 데코레이터를 만들어 줘. 지수 백오프(최대값 있음), 시도 횟수와 예외 종류 설정, on_retry 콜백. 시험도 쓰고, 시험이 실제로 잠들면 안 돼."* 였어요. 결과는 모두 같은 방식으로 채점했어요. 한 줄에 버그 3개씩, 하나도 빼지 않고 심었어요.

| | 스킬 없이 | 스킬과 함께 |
|---|---|---|
| 잡은 버그 | 20/23 (87%), 18/20 (90%) | 18/18 (100%), 18/18 (100%) |
| 쓴 시험 수 | 12개, 11개 | 17개, 19개 |
| 놓친 것 | 기본 시도 횟수 3; `attempts < 1` → `<= 1`(1번만 시도하기가 막힘); `base_delay < 0` → `<= 0`(대기 0초가 막힘) | 없음 |

스킬과 함께 한 2번은 모두 설명만 보고 스스로 스킬을 꺼냈어요. 그러고는 경계값과 기본값을 시험하고, test-teeth를 돌려 점수를 보고했어요.

거꾸로도 시험했어요. test-teeth 자신의 시험은 Claude Opus가 썼어요. 그 시험에 처음 돌렸더니 버그 40개 중 13개가 살아남았고, 그중 8개는 진짜 빈틈이었어요. 예를 들어, Windows에서 멈춘 시험의 자식 프로그램까지 꺼지는지 확인하는 시험이 없었어요. 그 시험들은 이제 들어가 있어요. 두 번째로 돌렸더니 40개 중 34개를 잡았어요. 남은 6개 중 4개는 프로그램이 하는 일을 바꾸지 못하는 변화였고, 나머지 2개는 작은 빈틈이라 이것도 시험을 넣었어요. 새 Java 프로젝트에 써 보다가 진짜 버그도 하나 찾았어요. 커밋이 하나도 없는 저장소에서 git 오류로 멈추는 버그였어요. 이것도 고치고 시험을 넣었어요. 호출 지우기와 컴파일 오류 구분을 넣은 다음 버전도 같은 방법으로 검사했어요. 40개 중 32개를 잡았고, 남은 8개 중 3개는 결과가 바뀌지 않는 변화였고 5개는 작은 빈틈이라 시험을 더 넣었어요.

공정하게 말하면, 규칙을 하나하나 다 알려 준 문제(기준값을 모두 적어 준 연체료 계산)에서는 스킬이 없어도 Sonnet이 진짜 버그를 모두 잡는 시험을 썼어요. 이 스킬은 대충 시킨 일, 그리고 코드가 스스로 정한 것이 많은 일에서 효과가 커요.

### 설치

`test-teeth` 폴더를 다음 중 한 곳에 복사해요.

- 모든 프로젝트에서 쓰기: `~/.claude/skills/test-teeth/`
- 한 프로젝트에서만 쓰기: `<프로젝트>/.claude/skills/test-teeth/`

Python 3.10 이상과 git만 있으면 돼요. 저장소에 올릴 때마다 Windows·Mac·Linux에서 Python 3.10과 3.14로 자동으로 시험해요.

### 쓰기

Claude가 코드와 시험을 쓰고 나서 "다 됐어요"라고 하기 전에 알아서 돌려요. 직접 부탁해도 돼요.

```
이 시험들이 정말 버그를 잡는지 확인해줘
방금 바꾼 코드에 mutation testing 해줘
```

직접 돌릴 수도 있어요.

```
python test-teeth/scripts/teeth.py run --cmd "pytest -q"             # 커밋 안 한 변경
python test-teeth/scripts/teeth.py run --cmd "npm test" --base main  # 브랜치 전체
python test-teeth/scripts/teeth.py list --files src/cart.py          # 심을 버그만 보기
```

끝날 때 돌려주는 값은 다섯 가지예요. `0`은 버그를 모두 잡았다는 뜻이고, `1`은 살아남은 버그가 있다는 뜻이에요. `2`는 버그를 심기 전부터 시험이 실패했다는 뜻이에요. `3`은 바뀐 코드가 없거나 심은 버그가 모두 컴파일되지 않아서 시험해 본 버그가 하나도 없다는 뜻이고, `130`은 Ctrl+C 등으로 중간에 멈췄다는 뜻이에요.

### mutmut, Stryker, PIT와 다른 점

이 도구들은 언어마다 따로 있는 본격적인 변이 시험(mutation testing) 도구예요. 코드를 문법 트리로 읽어 프로젝트 전체에 버그를 심고, 설정이 조금 필요해요. 정밀함은 이쪽이 더 높아요. test-teeth는 줄 단위 글자 규칙으로 방금 바꾼 줄에만, 설정 없이 버그를 심어요. Claude가 일하는 중에 몇 분 안에 끝나도록 만든 거예요. 이미 CI에서 그런 도구를 쓰고 있다면 그대로 쓰세요.

### 테스트

```
python -m pip install pytest
python -m pytest test-teeth/tests
```

`test-teeth/evals/`에는 위의 재시도 데코레이터 요청이 skill-creator 형식의 평가 문제로 들어 있어요. 그래서 이 비교를 누구나 다시 돌려 볼 수 있어요.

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

video-watcher가 처음 쓸 때 내려받는 패키지와 모델(PyAV, faster-whisper, YAMNet 등)은 이 저장소에 들어 있지 않고, 각자의 라이선스를 따라요.
