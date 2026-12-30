# 망고뷰 (MangoView)

큰 zip과 폴더의 사진과 동영상을 풀지 않고 바로 보는 Windows용 뷰어입니다. 자막, 음성 인식 자막,
WebDAV·FTP·SFTP(시험 중)도 지원합니다. 기능은 [CHANGELOG.md](CHANGELOG.md), 쓰는 법은
[사용법.txt](사용법.txt)에 있습니다.

## 소스로 실행하고 빌드하기

Windows 64비트와 Python 3.13이 필요합니다.

    pip install -r requirements.txt
    pip install --target _libs --no-deps --only-binary :all: -r requirements-libs.txt
    set PYTHONPATH=_libs
    python mangoview.py

`python build.py --no-install`은 exe를 빌드하고 시험합니다. 시험에는 ffmpeg와 Windows의 한국어
음성이 필요합니다. 자세한 것은 [tests/README.md](tests/README.md)에 있습니다.

## 라이선스

Copyright (C) 2026 sky

GNU General Public License 버전 3으로 배포합니다. 원문은 [LICENSE](LICENSE)에 있습니다. 어떤 보증도
없습니다. exe에 들어가는 부품들은 [parts.json](parts.json)과 [requirements.txt](requirements.txt)에
있고, 부품들의 소스는 Releases의 `parts-src.zip`에 있습니다. 부품이 바뀐 버전에만 새로 올리므로,
버전마다 맞는 묶음의 주소는 릴리스 설명과 배포 zip의 `licenses/목록.txt`에 적습니다.
