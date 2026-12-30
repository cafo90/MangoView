# -*- coding: utf-8 -*-
"""앱 아이콘(app.ico) 생성: 창 아이콘/헤더 로고와 같은 망고 그림."""
from mango.window import mango_icon

mango_icon(256).save("app.ico",
                     sizes=[(256, 256), (64, 64), (48, 48), (32, 32), (16, 16)])
print("app.ico saved")
