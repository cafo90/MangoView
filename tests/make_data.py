# -*- coding: utf-8 -*-
"""시험 자료(사진, 무음/말소리 동영상, zip)와 가장 작은 음성 모델을 작업 폴더에 만든다. ffmpeg가 필요하다."""
import os
import random
import shutil
import subprocess
import sys
import zipfile

from PIL import Image, ImageDraw

JA = ["おはようございます", "今日はとても天気がいいですね", "一緒に公園へ行きましょう", "昼ご飯を食べました", "また来週会いましょう"]
KO = "안녕하세요. 오늘은 날씨가 아주 좋습니다. 우리는 함께 공원에 가서 점심을 먹었습니다. 다음 주에 다시 만나요."


def photos(R):
    rnd = random.Random(5)
    for f, n in (("가 폴더", 14), ("b/깊은 곳", 9), (".", 6)):
        os.makedirs(os.path.join(R, f), exist_ok=True)
        for i in range(n):
            im = Image.new("RGB", rnd.choice([(900, 600), (600, 900), (1600, 1200), (400, 1800)]),
                           tuple(rnd.randrange(256) for _ in range(3)))
            d = ImageDraw.Draw(im)
            for _ in range(12):
                d.ellipse([rnd.randrange(900) for _ in "ab"] + [rnd.randrange(900, 1500) for _ in "ab"],
                          fill=tuple(rnd.randrange(256) for _ in range(3)))
            ex = Image.Exif()
            ex[0x010F], ex[0x0110], ex[0x0112] = "Nikon", "Z%d" % (i % 3), 1 + i % 8
            ex.get_ifd(0x8769)[0x9003] = "2024:0%d:11 10:20:3%d" % (1 + i % 9, i % 10)
            im.save(os.path.join(R, f, "사진 %02d.jpg" % i), exif=ex, quality=88)
    shutil.copy(R + "/가 폴더/사진 03.jpg", R + "/b/똑같은.jpg")
    Image.open(R + "/가 폴더/사진 04.jpg").resize((300, 300)).save(R + "/b/비슷.png")
    Image.open(R + "/가 폴더/사진 04.jpg").resize((320, 300)).save(R + "/b/비슷2.webp")
    fr = [Image.new("RGB", (200, 150), (k * 30, 90, 200 - k * 20)) for k in range(6)]
    fr[0].save(R + "/움직임.gif", save_all=True, append_images=fr[1:], duration=80, loop=0)


def videos(D):
    R = D + "/lib"
    with open(D + "/ja.srt", "w", encoding="utf-8") as f:
        for i, t in enumerate(JA):
            f.write("%d\n00:00:%02d,000 --> 00:00:%02d,000\n%s\n\n" % (i + 1, i * 3 + 1, i * 3 + 3, t))
    # 한국어 음성은 Windows에 든 목소리로 파일에 바로 쓴다 (스피커로 나오지 않는다)
    subprocess.run(["powershell", "-NoProfile", "-Command",
                    "Add-Type -A System.Speech; $s=New-Object System.Speech.Synthesis.SpeechSynthesizer;"
                    "$s.SetOutputToWaveFile('%s'); $s.SelectVoiceByHints('Female','Adult',0,"
                    "[Globalization.CultureInfo]'ko-KR'); $s.Rate=-1; $s.Speak('%s'); $s.Dispose()"
                    % (os.path.abspath(D + "/ko.wav"), KO)], check=True)
    v = ["-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=16"]
    mute = ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo"]
    enc = ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac"]
    for args in (v + mute + ["-t", "16"] + enc + [R + "/영상.mp4"],
                 v + ["-i", D + "/ko.wav", "-t", "14"] + enc + [R + "/말소리.mp4"],
                 v + mute + ["-i", D + "/ja.srt", "-t", "16"] + enc + ["-c:s", "srt", R + "/b/내장.mkv"]):
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y"] + args, check=True)
    shutil.copy(D + "/ja.srt", R + "/영상.srt")


def tiny(K):
    """TinyASR의 실행기와 모델(약 155MB)을 앱의 코드로 K/tiny에 받는다. 받아 둔 것은 그대로 쓴다."""
    code = ("from mango.speech import SPEECH; from mango.tinyasr import TINY; "
            "SPEECH.reset(TINY); SPEECH.fetch(lambda s: None)")
    subprocess.run([sys.executable, "-c", code], check=True, env=dict(os.environ, LOCALAPPDATA=K + "/tiny"),
                   cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def make(K):
    if not os.path.exists(K + "/data/ok"):
        shutil.rmtree(K + "/data", ignore_errors=True)
        photos(K + "/data/lib")
        videos(K + "/data")
        R = K + "/data/lib"
        for n, c in (("묶음.zip", 0), ("눌린.zip", 8)):
            with zipfile.ZipFile(K + "/data/" + n, "w", c) as z:
                for i in range(8):
                    z.write(R + "/가 폴더/사진 %02d.jpg" % i, "안/사진 %02d.jpg" % i)
                for x in ("영상.mp4", "영상.srt"):
                    z.write(R + "/" + x, "안/" + x)
        shutil.copy(K + "/data/묶음.zip", R + "/묶음.zip")
        open(K + "/data/ok", "w").close()
    if not os.path.exists(K + "/model/ok"):
        from faster_whisper import download_model
        download_model("tiny", output_dir=K + "/model")      # 처음 한 번 약 75MB
        open(K + "/model/ok", "w").close()
