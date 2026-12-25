#!/usr/bin/env python3
"""MacBook の内蔵モーションセンサーで机の振動を拾い、そよぎ（仮）へ渡す。

    python3 mac-sensor/soyogi_mac.py          # 起動して http://localhost:8766/ を開く
    python3 mac-sensor/soyogi_mac.py --watch  # 揺れと、叩いた強さを端末に表示する

しくみは tap-piano（https://github.com/kamemamo/tap-piano）と同じ：
加速度とジャイロ（約 800 Hz）からゆっくりした動き（傾き・重力）を引き、ふだんの揺れの何倍かで「叩いた」を見つける。
標準ライブラリだけで動く。このパソコンの中（127.0.0.1）だけで待ち受け、記録も外への送信もしない。

送るもの（Server-Sent Events、/events）：
    {"vib": 1.24}   振動の大きさ（mg。1 秒に 20 回）
    {"hit": 64}     叩いた瞬間の強さ（1〜100）
"""

from __future__ import annotations

import argparse
import json
import math
import os
import queue
import re
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import spu  # noqa: E402

PORT = 8766
PAGE = os.path.join(HERE, "..", "index.html")
# つないでよいページ。ほかのサイトが勝手に読めないようにする
ORIGIN_OK = re.compile(r"^(https://kamemamo\.github\.io|http://(localhost|127\.0\.0\.1)(:\d+)?)$")

DT = 1.0 / 800.0
A_FLOOR = 0.00015      # g。これより小さい揺れは雑音とみなす
G_FLOOR = 0.08         # deg/s
K_ON, K_OFF = 8.0, 3.0  # ふだんの揺れの何倍で「叩いた」とみなすか、何倍まで下がったら次を待つか
REFRACTORY = 0.09      # 秒。一度叩いた揺れを二度数えない
MAX_HOLD = 0.4
WARMUP = 1.0           # 秒。はじめに、ふだんの揺れを覚える
PEAK_S = 0.025         # 秒。叩いてからこの間のいちばん大きい揺れを、強さにする
HIT_MIN_MG, HIT_MAX_MG = 5.0, 100.0


class Channel:
    """ゆっくりした動きを引き、ふだんの揺れの何倍かを返す（3 軸）。"""

    def __init__(self, floor: float, hp_tau: float = 0.008) -> None:
        self.a = 1.0 - math.exp(-DT / hp_tau)
        self.floor2 = floor * floor
        self.base = None
        self.n2 = self.floor2 * 4
        self.mag2 = 0.0

    def update(self, x: float, y: float, z: float, warm: bool) -> float:
        if self.base is None:
            self.base = [x, y, z]
            return 0.0
        b, a = self.base, self.a
        hx, hy, hz = x - b[0], y - b[1], z - b[2]
        b[0] += a * hx
        b[1] += a * hy
        b[2] += a * hz
        m2 = self.mag2 = hx * hx + hy * hy + hz * hz
        n2 = max(self.n2, self.floor2)
        # 叩いた揺れは切り詰めて、ふだんの揺れの見積もりを動かさないようにする
        lim = m2 if warm else min(m2, K_OFF * K_OFF * n2)
        self.n2 += DT / (0.25 if warm else 2.0) * (lim - self.n2)
        return math.sqrt(m2 / n2)


def hit_strength(peak_mg: float) -> int:
    """5 mg → 30、100 mg → 100（対数）。5 mg より弱いものは 0（叩いたとみなさない）。"""
    if peak_mg < HIT_MIN_MG:
        return 0
    k = math.log(peak_mg / HIT_MIN_MG) / math.log(HIT_MAX_MG / HIT_MIN_MG)
    return round(30 + 70 * min(1.0, k))


class Detector:
    def __init__(self, sensitivity: float = 1.0) -> None:
        self.k_on = K_ON / sensitivity
        self.ch = [Channel(A_FLOOR), Channel(G_FLOOR)]
        self.scores = [0.0, 0.0]
        self.t_start = None
        self.t_trig = -1e9
        self.armed = True
        self.peak2 = None      # 叩いた直後の、いちばん大きい揺れ（測っている間だけ）
        self.sum2, self.n = 0.0, 0
        self.vib = 0.0

    def feed(self, arows, grows) -> list:
        """届いた値を順に見て、[(時刻, 強さ)] を返す。"""
        hits = []
        rows = [(r[0], 0, r) for r in arows] + [(r[0], 1, r) for r in grows]
        rows.sort(key=lambda e: (e[0], e[1]))
        for t, s, r in rows:
            if self.t_start is None:
                self.t_start = t
            warm = t - self.t_start < WARMUP
            sc = self.scores[s] = self.ch[s].update(r[1], r[2], r[3], warm)
            if s == 0 and not warm:
                self.sum2 += self.ch[0].mag2
                self.n += 1
            if warm:
                continue
            if self.armed:
                if sc > self.k_on:
                    self.armed, self.t_trig, self.peak2 = False, t, 0.0
            elif self.peak2 is None:
                dt = t - self.t_trig
                if (dt > REFRACTORY and max(self.scores) < K_OFF) or dt > MAX_HOLD:
                    self.armed = True
            if self.peak2 is not None:
                if s == 0:
                    self.peak2 = max(self.peak2, self.ch[0].mag2)
                if t - self.t_trig >= PEAK_S:
                    v = hit_strength(math.sqrt(self.peak2) * 1000)
                    if v:
                        hits.append((self.t_trig, v))
                    self.peak2 = None
        return hits

    def take_vib(self, dt: float) -> float:
        """前に呼んでからの揺れ（mg）。すぐ上がり、0.5 秒ほどで下がる。"""
        rms = math.sqrt(self.sum2 / self.n) * 1000 if self.n else 0.0
        self.sum2, self.n = 0.0, 0
        self.vib = max(rms, self.vib + (rms - self.vib) * (1 - math.exp(-dt / 0.5)))
        return self.vib


class Hub:
    """つないでいるページすべてに、同じ値を配る。"""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.clients: set = set()

    def add(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=60)
        with self.lock:
            self.clients.add(q)
        return q

    def remove(self, q) -> None:
        with self.lock:
            self.clients.discard(q)

    def send(self, obj: dict) -> None:
        with self.lock:
            for q in self.clients:
                try:
                    q.put_nowait(obj)
                except queue.Full:   # 受け取りが止まっているページの分は捨てる
                    pass


def make_handler(hub: Hub, port: int):
    hosts = {"localhost:%d" % port, "127.0.0.1:%d" % port}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a) -> None:
            pass

        def allowed(self) -> bool:
            origin = self.headers.get("Origin")
            return self.headers.get("Host") in hosts and (origin is None or bool(ORIGIN_OK.match(origin)))

        def cors(self) -> None:
            origin = self.headers.get("Origin")
            if origin:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")

        def do_OPTIONS(self) -> None:
            if not self.allowed():
                self.send_error(403)
                return
            self.send_response(204)
            self.cors()
            self.send_header("Access-Control-Allow-Methods", "GET")
            self.send_header("Access-Control-Allow-Private-Network", "true")
            self.end_headers()

        def do_GET(self) -> None:
            path = self.path.split("?")[0]
            if not self.allowed():
                self.send_error(403)
            elif path in ("/", "/index.html"):
                self.page()
            elif path == "/events":
                self.events()
            else:
                self.send_error(404)

        def page(self) -> None:
            with open(PAGE, "rb") as f:
                body = f.read()
            # このプログラムから開いたことをページに知らせる（ボタンを押さなくてもつながる）
            body = body.replace(b"<head>", b'<head><meta name="soyogi-mac" content="1">', 1)
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(body)

        def events(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.cors()
            self.end_headers()
            q = hub.add()
            try:
                self.wfile.write(b"retry: 2000\n\n")
                while True:
                    try:
                        msg = "data: %s\n\n" % json.dumps(q.get(timeout=2))
                    except queue.Empty:
                        msg = ": \n\n"      # 値がなくても、切れたページに気づけるように
                    self.wfile.write(msg.encode())
                    self.wfile.flush()
            except OSError:
                pass
            finally:
                hub.remove(q)

    return Handler


def open_sensor():
    s = spu.MotionSensor(gyro=True)
    s.start()
    return s


def run(hub: Hub, sensitivity: float, watch: bool, url: str = "") -> None:
    sensor, det = open_sensor(), Detector(sensitivity)
    if url:              # センサーを開けてから、ページを開く
        webbrowser.open(url)
    last_send = last_data = time.monotonic()
    hits_n, last_hit = 0, 0
    try:
        while True:
            time.sleep(0.005)
            now = time.monotonic()
            a, g = sensor.drain()
            if a:
                last_data = now
            elif now - last_data > 3:   # スリープから戻ったときなど、値が止まったら開き直す
                sensor.stop()
                try:
                    sensor = open_sensor()
                except RuntimeError:
                    pass
                det, last_data = Detector(sensitivity), now
                continue
            for t0, v in det.feed(a, g):
                # キーを打った・クリックした揺れは、叩いたことにしない
                if spu.seconds_since_input() < (spu.now() - t0) + 0.25:
                    continue
                hub.send({"hit": v})
                hits_n, last_hit = hits_n + 1, v
            if now - last_send >= 0.05 and det.n:
                vib = det.take_vib(now - last_send)
                last_send = now
                hub.send({"vib": round(vib, 2)})
                if watch:
                    k = int(30 * min(1.0, max(0.0, math.log10(max(vib, 1.0)) / 2)))
                    sys.stdout.write("\r  振動 %s %6.1f mg   叩いた %3d 回（最後の強さ %3d） " % ("█" * k + "·" * (30 - k), vib, hits_n, last_hit))
                    sys.stdout.flush()
    finally:
        sensor.stop()


def main() -> int:
    ap = argparse.ArgumentParser(description="MacBook の内蔵センサーの振動を、そよぎ（仮）へ渡す")
    ap.add_argument("--port", type=int, default=PORT, help="待ち受ける番号（既定 %d）。変えたときは http://localhost:番号/ を開く" % PORT)
    ap.add_argument("--sensitivity", type=float, default=1.0, help="感度。大きいほど弱く叩いても拾う（既定 1.0）")
    ap.add_argument("--watch", action="store_true", help="揺れと叩いた強さを端末に表示する")
    ap.add_argument("--open", action="store_true", help="はじまったら、ブラウザでページを開く")
    args = ap.parse_args()
    if args.sensitivity <= 0:
        ap.error("--sensitivity は 0 より大きい数にしてください")
    hub = Hub()
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(hub, args.port))
    except OSError as e:
        print("ポート %d を使えません（%s）。すでに起動していないか確かめてください。" % (args.port, e))
        return 1
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print("そよぎ（仮）に振動を渡しています。ブラウザで http://localhost:%d/ を開いてください（終わるときは Ctrl+C）。" % args.port, flush=True)
    try:
        run(hub, args.sensitivity, args.watch, "http://localhost:%d/" % args.port if args.open else "")
    except RuntimeError as e:
        print("センサーを開けませんでした：%s\nM2 以降の MacBook か、M1 Pro / M1 Max の MacBook Pro で使えます。" % e)
        return 1
    except KeyboardInterrupt:
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
