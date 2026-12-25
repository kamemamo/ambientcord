#!/usr/bin/env python3
"""配布用の soyogi-mac.zip を作る。

    python3 mac-sensor/make_pack.py [出力先のフォルダー]   # 既定は dist/

中身：はじめる.command、マニュアル.html（画像を埋め込んだもの）、index.html、mac-sensor/（プログラム）
"""

import base64
import os
import re
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TOP = "soyogi-mac/"


def read(*path) -> bytes:
    with open(os.path.join(*path), "rb") as f:
        return f.read()


def manual() -> bytes:
    """画像を埋め込んで、1 つのファイルで開けるようにする。"""
    def embed(m) -> str:
        return 'src="data:image/png;base64,%s"' % base64.b64encode(read(HERE, m.group(1))).decode()
    return re.sub(r'src="(img/[^"]+\.png)"', embed, read(HERE, "manual.html").decode()).encode()


def main() -> int:
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "dist")
    os.makedirs(out, exist_ok=True)
    path = os.path.join(out, "soyogi-mac.zip")
    files = [
        ("はじめる.command", read(HERE, "はじめる.command"), 0o755),
        ("マニュアル.html", manual(), 0o644),
        ("index.html", read(ROOT, "index.html"), 0o644),
        ("mac-sensor/soyogi_mac.py", read(HERE, "soyogi_mac.py"), 0o644),
        ("mac-sensor/spu.py", read(HERE, "spu.py"), 0o644),
    ]
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data, mode in files:
            # 日時を固定して、中身が同じなら同じ zip になるようにする
            info = zipfile.ZipInfo(TOP + name, (2026, 1, 1, 0, 0, 0))
            info.create_system = 3               # Unix。実行できる印を残す
            info.external_attr = (0o100000 | mode) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, data)
    print("%s（%.0f KB）" % (path, os.path.getsize(path) / 1024))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
