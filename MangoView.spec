# -*- mode: python ; coding: utf-8 -*-
# cuBLAS(약 735MB)는 넣지 않는다: exe 옆의 cublas 폴더에서 찾고, 없으면 PC 진단에서 받거나 CPU로 음성 인식
# SFTP 라이브러리(paramiko 등)와 소스를 구할 수 있는 버전의 PyAV는 _libs 폴더에 둔다:
#   pip install --target _libs --no-deps --only-binary :all: -r requirements-libs.txt
import os
import sys

# 패키지를 찾기 전에: 시스템에 같은 패키지(av)가 있어도 _libs의 것을 쓴다
sys.path.insert(0, os.path.join(SPECPATH, '_libs'))
from PyInstaller.utils.hooks import collect_data_files
from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct, VSVersionInfo)

sys.path.insert(0, SPECPATH)
from mango import __version__

# 앱이 보여 줄 버전. build.py가 정해 준다 (배포판 1.0.0, 아니면 1.0.0+커밋)
full = os.environ.get('MANGO_VERSION', __version__ + '+unknown')
version_txt = os.path.join(workpath, 'version.txt')
with open(version_txt, 'w', encoding='utf-8') as f:
    f.write(full)
nums = tuple(map(int, __version__.split('.'))) + (0,)
info = VSVersionInfo(
    ffi=FixedFileInfo(filevers=nums, prodvers=nums),
    kids=[StringFileInfo([StringTable('041204B0', [      # 한국어, 유니코드
              StringStruct('FileDescription', '망고뷰'),
              StringStruct('FileVersion', __version__),
              StringStruct('OriginalFilename', 'MangoView.exe'),
              StringStruct('ProductName', '망고뷰 (MangoView)'),
              StringStruct('ProductVersion', full)])]),
          VarFileInfo([VarStruct('Translation', [0x0412, 1200])])])

a = Analysis(
    ['mangoview.py'],
    pathex=['_libs'],
    binaries=[],
    datas=collect_data_files('faster_whisper')     # 말소리 찾는 모델(silero)
        + [(version_txt, '.')],
    hiddenimports=['faster_whisper', 'numpy', 'certifi', 'paramiko'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['torch', 'torchvision', 'transformers', 'tensorflow', 'scipy', 'pandas',
              'matplotlib', 'cv2', 'sympy', 'onnx', 'IPython', 'pytest', '_pytest', 'pyarrow',
              'fastapi', 'starlette', 'uvicorn', 'pydantic', 'pydantic_core', 'rich',
              'pygments', 'markdown_it', 'setuptools', 'wheel', 'mypy', 'trio', 'aiohttp',
              'OpenSSL', 'wasmtime', 'jinja2', 'pyreadline3', 'chardet', 'tzdata'],
    noarchive=False,
    optimize=0,
)
a.binaries = [b for b in a.binaries if 'cublas' not in b[0].lower()]
# TinyASR의 wasmtime도 앱이 받는다 (mango/tinyasr.py).
# ctranslate2는 앱이 받는다 (mango/speech.py의 ENGINE). 분석에는 넣어 두어 그것이 쓰는 모듈은 챙긴다


def engine(name):
    return name.replace('\\', '/').replace('/', '.').split('.')[0].startswith('ctranslate2')


a.pure = [x for x in a.pure if not engine(x[0])]
a.binaries = [x for x in a.binaries if not engine(x[0])]
# _libs의 av는 DLL이 av.libs와 맨 위에 두 벌 들어간다: av.libs의 것만 쓴다
in_av = {os.path.basename(x[0]) for x in a.binaries if x[0].replace('\\', '/').startswith('av.libs/')}
a.binaries = [x for x in a.binaries if x[0] not in in_av]
a.datas = [x for x in a.datas if not engine(x[0])]
# 쓰지 않는 Tcl 시간대 표와, 망고뷰로 상위 폴더를 열 때 목록에 섞일 Tk 로고 그림은 뺀다
a.datas = [d for d in a.datas if not d[0].replace('\\', '/').startswith(
    ('_tcl_data/tzdata', '_tk_data/images'))]
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,     # 폴더형: 실행할 때 풀지 않아 빨리 켜진다
    name='MangoView',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['app.ico'],
    version=info,
)

# dist/MangoView의 MangoView.exe와 _internal을 함께 둔다
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name='MangoView')
