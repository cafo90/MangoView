# 시험

앱을 고친 뒤 예전 커밋과 **똑같이 조작해 결과가 같은지** 비교한다. 창은 별도 데스크톱에서 떠서
화면에 보이지 않고, 음소거하며, 설정과 캐시는 임시 폴더를 쓴다(실제 최근 목록과 캐시는 그대로).

    python tests/run.py                  # 지금 코드를 마지막 커밋과 비교
    python tests/run.py AC               # 일부만
    python tests/run.py --base 2dce9b7   # 다른 커밋과 비교 (2dce9b7: 파일을 나누기 전)
    python tests/check.py                # 돌리지 않고 이름만 검사 (몇 초)
    python tests/check_build.py          # build.py의 교체와 배포 전 확인 (몇 초)

처음 한 번은 시험 자료를 만들고 음성 모델(tiny 약 75MB, TinyASR 약 155MB)을 받는다. `ffmpeg`와 `_libs`,
Windows의 한국어 음성이 필요하다. 작업 폴더는 `%TEMP%\mangoview_tests`이고 지워도 된다.

| 부분 | 내용 |
|---|---|
| A | 사진과 목록: 정렬, 필터, 검색, 크게 보기, 슬라이드쇼, 중복 찾기, 내보내기, 폴더 감시 |
| B | 동영상과 자막: 재생, 대사 목록, 번역, 음성 인식(CPU), 대사 검색, 진단 창 |
| C | zip과 창: 재생, 삭제, 풀기, 캐시 옮기기, 이름 겹침, 원격/주소 창 |
| D | 마우스, SMI/ASS, 비디오카드 재생, 끌어 놓기, WebDAV |
| E | 창 없는 명령: `--smoke`, `--doctor`, `--bench` |

## 결과 읽기

- 기능을 일부러 바꿨으면 "다름"이 나오는 것이 맞다. 바꾸지 않은 곳이 다르면 살펴본다.
- "새 FAIL 기록"은 앱이 스스로 삼킨 오류다. 화면에는 티가 안 나니 꼭 본다.
- "전에만 실행"은 이제 불리지 않는 함수다. 타이밍 때문일 수도 있어 문제로 세지는 않는다.
- 자세한 기록은 작업 폴더의 `out\now*\out.txt`와 `debug.log`.
- 새 기능은 `steps_*.py`에 조작을 더하고 `note("이름", 값)`으로 남긴다.

## exe

`python build.py`가 exe를 빌드하고, 켜서 시험하고, 통과하면 교체한다(`--no-install`: 교체하지 않음).
exe 시험은 빠진 파일이 없는지 보는 짧은 것이다. 기능 비교는 `run.py`가 소스로 한다.

## 배포

버전은 `mango/__init__.py`의 `__version__` 한 곳에만 적고, 배포할 때만 올린다.
셋째 자리는 버그 수정, 둘째는 기능 추가, 첫째는 쓰던 사람이 알아야 할 큰 변화
(예전 설정을 못 읽는 등). 평소 빌드는 PC 진단에 `1.0.0+커밋`으로 나와 배포판과 구별된다
(`.dirty`: 커밋하지 않은 변경이 있던 빌드).

1. `__version__`을 올리고 `CHANGELOG.md`에 `## 1.0.1` 항목을 적어 커밋한다.
2. `python build.py --release`: 빌드해 시험하고 `dist`에 배포 zip과 SHA-256을 만든다. 부품들의
   소스 묶음(`parts-src.zip`, 약 430MB)은 `parts.json`의 소스가 예전 배포판과 똑같고 그 묶음이
   GitHub에서 받아지면 만들지 않고 그 주소를 쓴다. 이 폴더의 exe는 바꾸지 않는다. 커밋하지 않은 변경, 이미
   있는 태그, 빠진 변경 기록이나 라이선스 원문, 배포할 수 없는 부품이 있으면 멈춘다.
3. zip을 직접 풀어 확인한다. Python과 CUDA가 없는 PC면 더 좋다.
4. 공개용 커밋을 만들어 태그를 달고 올린다. GitHub의 `main`은 로컬의 `public` 브랜치이고, 배포한
   버전마다 커밋이 하나씩이다. 로컬 `main`의 이력에는 개인 이메일이 있으므로 `main`과 그 커밋에
   단 태그는 올리지 않는다. Git Bash에서(커밋은 3번까지 확인한 배포 커밋):

       export GIT_AUTHOR_NAME=sky GIT_COMMITTER_NAME=sky
       export GIT_AUTHOR_EMAIL=196007553+cafo90@users.noreply.github.com
       export GIT_COMMITTER_EMAIL=$GIT_AUTHOR_EMAIL
       new=$(git commit-tree '커밋^{tree}' -p public -m "망고뷰 1.0.1")
       git branch -f public $new
       git tag -a v1.0.1 -m v1.0.1 $new
       git push origin public:main
       git push origin v1.0.1

5. GitHub Releases에 초안을 만들어 `dist`에 만들어진 이 버전의 파일을 모두 올리고, 해시를
   확인한 뒤 공개한다. 릴리스 설명의 "라이선스"에 `--release`가 끝에 보여 준 부품 소스 주소를 적는다.
   GPL이 요구하므로 소스와 부품 소스는 그것을 쓰는 배포 zip을 하나라도 두는 동안 지우지 않는다.
   **예전 버전의 `parts-src.zip`을 뒤의 버전이 쓰고 있을 수 있다.**

패키지 버전을 바꾸면 `requirements*.txt`와 `parts.json`(DLL로 들어가는 부품의 버전, 라이선스,
소스 주소, SHA-256)도 고친다. 어긋나면 `--release`가 멈춘다. `parts.json`의 `conflict`는 그 부품을
배포할 수 없는 까닭이다. 해결하면 지운다.

태그를 단 버전의 zip은 바꾸지 않는다. 문제가 있으면 다음 번호를 낸다.

## 시험하지 않는 것

실제 NAS와 amperite(가짜 서버로 대신), 큰 음성 모델,
휴지통으로 삭제, 탐색기로 끌어 내기.
