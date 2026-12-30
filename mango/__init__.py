# -*- coding: utf-8 -*-
"""망고뷰의 부품들. 실행은 위 폴더의 mangoview.py로 한다."""
import os

__version__ = "1.0.0"      # 버전은 여기에만 적는다. 배포할 때만 올린다 (tests/README.md의 "배포")

# numpy의 계산 스레드: 그냥 두면 코어 수만큼 만들어 놓고 거의 쓰지 않는다 (numpy를 읽기 전에)
os.environ.setdefault("OPENBLAS_NUM_THREADS", "4")
