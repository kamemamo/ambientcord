# MacBook の振動を、そよぎ（仮）につなぐ

MacBook の内蔵モーションセンサーで、机の揺れと、机を叩いた瞬間を拾います。外付けの機材は要りません。
しくみは [tap-piano](https://github.com/kamemamo/tap-piano) と同じです。ブラウザは内蔵センサーを直接読めないので、同じ Mac で小さなプログラムを動かして、値をページに渡します。

## すぐに試す

[soyogi-mac.zip をダウンロード](https://github.com/kamemamo/ambientcord/releases/latest/download/soyogi-mac.zip) → [マニュアル](https://kamemamo.github.io/ambientcord/mac-sensor/manual.html)

zip には、そよぎ（仮）のページ、受け渡しのプログラム、起動用の `はじめる.command`、マニュアルが入っています。

## 使いかた（リポジトリから動かす）

1. プログラムを動かします。sudo は要りません。使うのは Python 3.9 以降だけです。Python がない Mac では、先に `xcode-select --install` で Apple のコマンドライン・デベロッパツールを入れてください。

   ```bash
   python3 mac-sensor/soyogi_mac.py
   ```

2. ブラウザで **http://localhost:8766/** を開きます。自動でつながり、環境の欄の 振動・叩く が「Mac」になります。
3. MacBook を置いた机を、指で叩いてみます。
4. 終わるときは Ctrl+C を押します。

公開ページ（https://kamemamo.github.io/ambientcord/ ）の「振動をつなぐ」は、ブラウザが Mac の中のプログラムへの接続を止めることがあります。そのときは http://localhost:8766/ を使ってください。

## 書ける言葉

| 言葉 | 中身 |
|---|---|
| `振動` | 机や床の揺れの大きさ（1〜100 mg を対数で 0〜1）。すぐ上がり、ゆっくり下がる |
| `叩く`（`たたく`） | 叩いた瞬間に跳ね上がり、1〜2 秒で消える。強く叩くほど大きい |

`水琴窟`・`風鈴`・`ししおどし` を `叩く` とつなぐと、叩いた瞬間に 1 つ鳴ります。

```
水琴窟 ← 叩く              # 叩くと、水滴が落ちる
渦     ← 叩く ゆっくり 1 × 3  # 叩くと、渦が巻いてほどける
乱れ   ← 振動 ゆっくり 2    # 机が揺れると、流れが細かく乱れる
```

`叩く` は一瞬で消えるので、`ゆっくり` をかけると山が低くなります（`ゆっくり 1` で約 4 分の 1）。`× 3` のように倍率を足すと、見た目にはっきり出ます。見本「机を叩く」で試せます。

## 使える Mac

M2 以降の MacBook Air / Pro と、M1 Pro / M1 Max の MacBook Pro。M1 の MacBook Air とデスクトップの Mac では使えません。

## オプション

| オプション | 内容 |
|---|---|
| `--watch` | 揺れと叩いた強さを端末に表示する。置き場所を決めるときに便利 |
| `--sensitivity 1.5` | 感度。大きいほど、弱い揺れも叩いたとみなす（既定 1.0） |
| `--open` | はじまったら、ブラウザでページを開く（`はじめる.command` はこれを付けて動かす） |
| `--port 8770` | 待ち受ける番号。変えたときは http://localhost:8770/ を開く |

## 気をつけること

- 叩いた場所は聞き分けません。tap-piano のような覚え込みが要り、机や置き方が変わると当たらなくなるためです。
- キーを打った・クリックした直後の揺れは、`叩く` に入れません（`振動` には入ります）。
- 物を置く、机にぶつかるなどの揺れも `叩く` になります。
- 内蔵スピーカーで大きな音を出すと、その揺れを拾うかもしれません。気になるときは外のスピーカーかヘッドホンを使ってください。
- 待ち受けるのはこの Mac の中だけで、値の記録も外への送信もしません。読めるページも、このプログラムが出すページと公開ページ、手元（localhost）のページに限っています。
- センサーは Apple が公開していない方法で読んでいます。macOS の更新で動かなくなるかもしれません。

## 配布用の zip を作る

```bash
python3 mac-sensor/make_pack.py   # dist/soyogi-mac.zip ができる
```

できた zip は、GitHub の Releases に `soyogi-mac.zip` の名前で置きます。

`spu.py`（センサーを読む部分）は tap-piano のものをそのまま使っています。読み方は [olvvier/apple-silicon-accelerometer](https://github.com/olvvier/apple-silicon-accelerometer)（MIT）と [ds-kimi/keytremor](https://github.com/ds-kimi/keytremor)（MIT）を参考にしています。
