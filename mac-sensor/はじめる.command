#!/bin/bash
# そよぎ（仮）を、MacBook の振動につないではじめる。
# ダブルクリックするか、ターミナルで「bash 」のあとにこのファイルをドラッグして Return を押す。
# やること：Python を探す → mac-sensor/soyogi_mac.py を動かす → ブラウザで開く。何もインストールしない。

here="$(cd "$(dirname "$0")" && pwd)"
app="$here/soyogi_mac.py"                                  # リポジトリの中で使うとき
[ -f "$app" ] || app="$here/mac-sensor/soyogi_mac.py"      # 配布用の zip の中で使うとき
url="http://localhost:8766/"

say() { printf '%s\n' "$@"; }
stop() { say "" "$@" ""; [ -t 0 ] && read -r -p "Return を押すと終わります。" _; exit 1; }

say "" "そよぎ（仮） — 机の振動をつなぐ" ""

[ -f "$app" ] || stop "soyogi_mac.py が見つかりません。zip を展開したフォルダーの中身を、ばらばらにせずに使ってください。"
[ "$(sysctl -n hw.optional.arm64 2>/dev/null)" = "1" ] || stop "この Mac では使えません。M2 以降の MacBook か、M1 Pro / M1 Max の MacBook Pro が必要です。"

# すでに動いていれば、ページを開くだけにする
if curl -s -m 2 "$url" 2>/dev/null | grep -q 'name="soyogi-mac"'; then
  say "すでに動いています。ページを開きます：$url"
  open "$url"
  exit 0
fi

# /usr/bin/python3 は、デベロッパツールがないと動かないので、あるときだけ使う
py=""
for p in /opt/homebrew/bin/python3 /usr/local/bin/python3 /Library/Frameworks/Python.framework/Versions/Current/bin/python3; do
  if [ -x "$p" ] && "$p" -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null; then py="$p"; break; fi
done
if [ -z "$py" ] && xcode-select -p >/dev/null 2>&1 && /usr/bin/python3 -c '' 2>/dev/null; then py=/usr/bin/python3; fi
[ -n "$py" ] || stop "Python が見つかりません。次の 1 行をターミナルで実行すると、Apple の「コマンドライン・デベロッパツール」が入ります（無料）。" \
  "" "    xcode-select --install" "" "終わったら、もう一度このファイルを開いてください。"

say "ブラウザでページが開きます。開かないときは $url を開いてください。" \
    "この窓は、使っているあいだ開いたままにしてください。終わるときは Ctrl+C を押します。" ""
"$py" -B "$app" --open --watch "$@"
code=$?
[ $code -eq 0 ] || stop "うまく始まりませんでした。上の説明を見てください。"
