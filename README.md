# ir1s

手元にある本 (PDF) を段落ごとに日本語へ訳し、原文と並べて読むための個人用ツール。
和訳の出ていない哲学書を、LLM の下訳と原文の対訳で読むために作った。

- 訳文と本そのものは `data/` の下にだけ置き、リポジトリには入れない。
- ライセンスは未定。決まるまで、コードを再利用する許諾は出していない。
- 画面に出るメッセージと `--help` は英語。コメントと docstring は日本語。

## 必要なもの

- Python 3.12 以上と [uv](https://docs.astral.sh/uv/)
- 訳すときだけ: Anthropic か OpenRouter の API キー、またはローカルの推論サーバー
- Windows、macOS、Linux で動く。Windows の注意は「[Windows で使う](#windows-で使う)」を参照

## 入れ方

```sh
cd ir1s
uv sync
```

用語集 `glossary/` とプロバイダの設定 `providers.yaml` は自分のもので、リポジトリには
入っていない。ひな形を写して作る (`providers.yaml` は、ローカルか OpenRouter を使うとき
だけ要る)。

```sh
cp -r glossary.example glossary            # PowerShell: Copy-Item -Recurse glossary.example glossary
cp providers.example.yaml providers.yaml
```

API キーは `ir1s key set` で OS のキーチェーンに入れる (「[ひととおりの流れ](#ひととおりの流れ)」を参照)。

`uv sync` が `.venv` を作り、`ir1s` コマンドを入れる。呼び方は 3 通りある。

| 呼び方           | やること                                                             |
| ---------------- | -------------------------------------------------------------------- |
| その都度つける   | `uv run ir1s status ao`                                              |
| 仮想環境を有効に | `.venv\Scripts\Activate.ps1` (Windows) / `source .venv/bin/activate` |
| どこからでも呼ぶ | `uv tool install --editable .`                                       |

どの呼び方でも、**`ir1s` フォルダの中で実行する**。`data/` と `glossary/` をそこから探す。
以下の例は `ir1s` だけで書く。

## ひととおりの流れ

本には短い ID (英小文字・数字・`_`) をつけ、あとのコマンドはその ID で指定する。

```sh
# 1. 取り込む (API は使わない)
ir1s ingest docs/anti-oedipus.pdf --book ao --title "Anti-Oedipus" --author "Deleuze, Guattari"
ir1s clean ao
ir1s structure ao

# 2. 中身を確かめる
ir1s status ao
ir1s export ao --format txt

# 3. 訳す
ir1s key set anthropic                     # 最初の 1 回だけ
ir1s translate ao --chapter preface --dry-run
ir1s translate ao --chapter preface
ir1s collect ao --wait

# 4. 検査して、読む
ir1s qa ao
ir1s export ao --format epub
```

| 工程                | すること                                                        | LLM  |
| ------------------- | --------------------------------------------------------------- | ---- |
| ingest              | PDF からページごとの行を取り出す。制限つきの子プロセスで読む    | なし |
| clean               | 断片を行にまとめ、柱とページ番号を外す                          | なし |
| structure           | セクションと段落に分け、行末で切れた語をつなぎ、SQLite に入れる | なし |
| translate / collect | 段落ごとのリクエストを Batch で投げ、結果を取り込む             | あり |
| qa                  | 訳し漏れ、用語集違反、断り文の混入、長さの異常を検出する        | なし |
| export              | 対訳 EPUB 3、XLIFF 2.1、JSON、テキスト。原語の併記もここ        | なし |

どの工程も結果を `data/` に書いて終わるので、途中からやり直せる。訳文は上書きせず、
訳し直すたびに attempt を足す。原文が変わった段落だけが訳し直しの対象になり、
同じ原文の訳がすでにあれば使い回す。

### 見開きでスキャンした PDF

古い本のスキャンには、PDF の 1 ページに本の 2 ページが並んでいるものがある。そのまま
読むと、同じ高さにある左右の行が 1 行につながって、本文が混ざる。`ingest` は、こういう
PDF を見分けて、左右のページに分ける。

```text
$ ir1s ingest docs/anti-oedipus.pdf --book ao --title "Anti-Oedipus"
ao: extracted 426 pages from 213 two-page spreads (sha256 0123456789ab…)
```

| `--layout`    | すること                                                         |
| ------------- | ---------------------------------------------------------------- |
| `auto` (既定) | 文字のあるページの大半が横長で、中央に文字のない帯があれば分ける |
| `spread`      | どのページも左右に分ける。判定が外れたときや、2 段組みの PDF に  |
| `single`      | 分けない                                                         |

- 左右の境目 (のど) は、スキャンのずれでページごとに違うので、ページごとに探す。
- 分けたあとは、左、右の順に 1 ページずつ数える。`p.21` は PDF の 11 ページ目の左側になる。
- 紙のまわりの余白も写っているので、文字のある範囲に合わせてページの高さを取り直す。
  柱とページ番号を、ページの上下の端に近い行として見つけているため。
- スキャンでは、柱のページ番号が `Ill!` や `9ft` のように読み違えられる。読み違いを
  許して柱を見つけるが、柱の文字そのものが大きく崩れたものは本文に残る。

## 中身を確かめる

訳す前でも、取り込んだ結果は見られる。お金はかからない。

### 一覧を見る: `status`

```text
$ ir1s status ao
section                    on  paras   words  done  flag  wait  title
contents                    -     12     310     0     0     0  Contents
preface                     x     31    2890     0     0     0  Preface
the_desiring_machines       x    214   21400     0     0     0  The Desiring-Machines
index                       -    140    1100     0     0     0  Index
to translate: 6 sections, 1830 paragraphs, 171200 words
```

| 列        | 意味                                         |
| --------- | -------------------------------------------- |
| `section` | セクションの名前。`--chapter` に渡すのはこれ |
| `on`      | `x` なら訳す対象                             |
| `paras`   | 段落の数                                     |
| `done`    | 訳文が入った数                               |
| `flag`    | qa で要確認になった数                        |
| `wait`    | Batch の結果を待っている数                   |

失敗した段落があれば、表の下に理由が出る (`max_tokens` は出力の上限で切れた、`refusal` は
モデルが断った、`format: …` は `<translation>` の形になっていない応答で、その先頭を示す)。
もう一度 `translate` を打てば、失敗した段落だけを投げ直す。

### テキストで見る: `export --format txt`

```sh
ir1s export ao --format txt                      # data/ao/out/ao.txt
ir1s export ao --format txt --chapter preface   # data/ao/out/ao-preface.txt
```

メモ帳などで開ける UTF-8 のテキスト。段落ごとに `[番号 種類 p.ページ]` がつくので、
どこで切れたかが分かる。訳文があれば、その下に原文が `>` つきで並ぶ。

```text
========================================================================
The Desiring-Machines  [ao/the_desiring_machines]
========================================================================

[0005 para p.12]
(ここに訳文が入る)
> (ここに原文の段落が入る)
```

`--chapter` は訳す対象でないセクション (目次や索引) にも使える。

書き出し先は毎回同じファイルで、上書きされる (いつも最新の状態になる)。残しておきたい版は
`-o` で別の名前にする: `ir1s export ao --format txt -o ao-sonnet.txt`。

### 画面で数段落だけ見る: `show`

```sh
ir1s show ao preface -n 3 --from 10
```

### 本の形で見る: `export --format epub`

`data/ao/out/ao.epub` ができる。訳のない段落は原文だけが灰色で出るので、訳す前でも
読める。Apple Books、Kindle (Send to Kindle)、KOReader、Calibre などで開く。

### 訳文の見た目だけ試す: `--provider fake`

API を呼ばないダミーで、原文に「【仮訳】」をつけて返す。対訳の見た目や、qa が
訳し漏れを見つける様子を試せる。ダミーの訳は下書き扱いで、あとで本物のモデルで
訳すときの邪魔にはならない。

```sh
ir1s translate ao --provider fake --chapter preface
```

## セクションの見つけ方

`structure` は本を「セクション」(章や論文) に分け、本文らしいものだけを訳す対象にする。

| 名前                    | 何か                                            | 既定     |
| ----------------------- | ----------------------------------------------- | -------- |
| `ch01` など             | 「Chapter N」の見出しがある章                   | 訳す     |
| `preface`、`notes`      | 見出しだけで分かる前付け・後付け                | 訳す     |
| `contents`、`index`     | 目次、文献、索引など                            | 訳さない |
| `the_desiring_machines` | 題から作った名前。章、論文集の各論文、論文 1 本 | 訳す     |
| `s01` など              | 本文と見なさなかったもの (扉、奥付、図版)       | 訳さない |

論文集のように題が本文と同じ大きさの本では、「柱のないページの先頭にある短い題と、
そのあとの大きな空き」を論文の始まりと見なす。題は、目次か柱にきれいな形があれば
それを使う。判定が違っていたら、自分で切り替える。

```sh
ir1s chapters ao --off appendix --on s36
```

段落は、字下げ・行間・行の長さで分ける。献辞や扉のように中央揃えで組んだ行は、行ごとに
左端が違うので、本文の行間で並んでいれば 1 つの段落にまとめる。1 行だけの中央揃えの題
(`PROLOGUE` など) は、その下の段落とつなげない。

### 行末で切れた語

雑誌の論文のように行末で語を切る組版では、`inhu-` と `manity` のように語が 2 行に
分かれている。辞書は持たないので、同じ本のほかの場所での書かれ方から見分ける。

| 行末の形               | ほかの場所                                 | 結果                |
| ---------------------- | ------------------------------------------ | ------------------- |
| `self-` + `organizing` | `self-organizing` が行の途中にある         | 残す                |
| `con-` + `trol`        | `control` が行の途中にある                 | つなぐ              |
| `inhu-` + `manity`     | どちらの断片も、単独の語としては出てこない | つなぐ              |
| `data-` + `storms`     | 片方でも単独の語として出てくる             | 残す (複合語と見る) |

3 行目の規則は、2 行目の形が 5 つ以上確かめられた本にだけ使う。行末で語を切らない
組版の本で、複合語を誤ってつながないため。ある雑誌論文 (80 段落) で試したところ、
74 語中 72 語を正しくつなぎ、複合語 2 語を誤ってつないだ。`pre-cedent` のように片方が
たまたま語になる 4 語は、ハイフンが残った。どちらも、訳すときに LLM が読み替える。

つなぎ方が変わると原文が変わるので、その段落は次の `translate` で訳し直しの対象になる。

PDF によっては、ふつうのハイフンを「ソフトハイフン」(U+00AD) という別の文字で持っている。
ブラウザから印刷した PDF に多い。ソフトハイフンは、本来は行末で語を切った跡で、つなぐ
ときに消す文字なので、そのままだと `cracked-out` が `crackedout` になる。行の途中の語の
中にソフトハイフンが 5 つ以上ある本は、ソフトハイフンをふつうのハイフンとして読む。

行末のハイフンのあとが大文字で始まるときは、ハイフンを残して空白なしでつなぐ
(`Jean-` + `François`、`anti-` + `Freudianism`)。

## 訳す

```sh
ir1s translate ao --chapter preface --dry-run
```

```text
ao: 82 paragraphs / model claude-sonnet-5-5 / glossary 4f53cda18c2b (0 locked terms)
  input ~92,301 tokens (62,074 shared), output ~13,169 tokens
  estimated cost: $0.10 if the cache hits, $0.22 if it never does
```

番号つきの断章でできた本の「63」のように、数字や記号だけの段落は投げず、原文をそのまま
訳文にする (`copied 77 paragraph(s) without words` と出る)。前後の段落を文脈として毎回
送るので、投げると何も訳さないのに費用がかかるため。

`--dry-run` を外すと Batch に投げる。Batch はふつう数分〜1 時間で終わるが、最大で 24 時間
かかる。`ir1s collect ao --wait` で待つと、30 秒おきに進み具合を表示する。

```text
ao: 0 translated, 0 failed, cost $0.00
  batch 3: 37/82 done (45%), 4m elapsed, ~5m left
  still running: wait with `ir1s collect ao --wait`
```

残り時間は「ここまでの速さで進めば」という目安。Ctrl-C で抜けても Batch は止まらないので、
あとで `ir1s collect ao` を打てばよい。ローカルと OpenRouter は、その場で `translating 12/82`
と 1 件ずつ数える。

| オプション   | 意味                                                                    |
| ------------ | ----------------------------------------------------------------------- |
| `--chapter`  | このセクションだけ                                                      |
| `--limit`    | 最大でこの数の段落だけ                                                  |
| `--model`    | モデル。既定は `claude-sonnet-5-5`。安く済ませるなら `claude-haiku-5-5` |
| `--max-cost` | 見積もりの上限がこの額 (既定 $5) を超えたら投げない                     |
| `--retry`    | qa で要確認になった段落も訳し直す                                       |
| `--refresh`  | 古いプロンプト・文脈・用語集で訳した段落も訳し直す (人が直した訳は除く) |
| `--no-cache` | プロンプトキャッシュを使わない                                          |
| `--context`  | 文脈として見せる前後の段落の数。既定は `2:2` (前 2 段落、後 2 段落)     |

### 文脈

段落は 1 つずつ訳す。モデルに渡すのは、訳す段落と、その前後の段落の**原文**だけで、
ほかの段落の訳文は渡さない。段落どうしが互いを待たないので、全段落をまとめて Batch に
投げられる。そのかわり、モデルはほかの段落でどう訳したかを知らない。訳語を揃えるのは
用語集の役目になる。

前後の段落は、代名詞が指すものや、段落をまたぐ文を読み取るために見せる。幅は
`--context 前:後` で変える。幅を変えたあとは、`--refresh` で訳し直すと揃う。

```sh
ir1s translate ao --context 4:2 --refresh --dry-run
```

段落の切れ目がない実験的なテクストは、数千語が 1 段落になることがある。1 回の
リクエストで訳しきれない長さの段落は、`translate` が飛ばして ID を表示する。

## プロバイダ

訳すモデルは `--provider` で選ぶ。

| 名前         | 何か                                      | 原文の行き先      | 費用の記録   |
| ------------ | ----------------------------------------- | ----------------- | ------------ |
| `anthropic`  | Claude の Batch API (既定)                | Anthropic         | 単価から計算 |
| `openrouter` | OpenRouter 経由の各社のモデル             | OpenRouter と各社 | 応答の請求額 |
| `local`      | 手元か LAN 内の推論サーバー (Ollama など) | 外に出ない        | 0 円         |
| `fake`       | 原文に【仮訳】をつけて返すダミー          | 外に出ない        | 0 円         |

`local` と `openrouter` の設定は、`providers.yaml` に書く (API キーは書かない)。ひな形は
`providers.example.yaml`。
`--model` を省くと、そこに書いた `model` を使う。

### ローカル (Ollama の例)

```sh
ollama pull <モデル名>                  # 推論サーバーの側で
```

```yaml
# providers.yaml
local:
  base_url: http://127.0.0.1:11434/v1
  model: <モデル名>
  concurrency: 1
```

```sh
ir1s translate novel --provider local --chapter ch01 --dry-run
ir1s translate novel --provider local --chapter ch01
```

ゲーミング PC など別のマシンで動かすときは、`base_url` をそのマシンの IP アドレスにする
(`http://192.168.1.20:11434/v1`、Tailscale なら `http://100.x.y.z:11434/v1`)。平文の http は
ループバックと私設ネットワークのアドレスにだけ使える。それ以外は https にする。サーバーが
API キーを求めるなら `ir1s key set local` でしまう。

ローカルは Batch ではなく、その場で 1 件ずつ (`concurrency` 件ずつ同時に) 訳す。遅いので、
まず `--chapter` か `--limit` で少しだけ試す。結果は 1 件ずつ `data/spool/` に書くので、
途中で止めても `ir1s collect <book> --provider local` で、訳せたぶんは取り込める。

### OpenRouter

```sh
ir1s key set openrouter
```

```yaml
# providers.yaml
openrouter:
  model: vendor/model-name
  prices:
    vendor/model-name: [0.20, 0.60] # USD / 100 万トークン [入力, 出力]
```

単価を書いていないモデルには投げない (見積もりも `--max-cost` の確認もできないため)。
書いた単価は `max_price` としても送るので、それより高いプロバイダには流れない。既定で
`data_collection: deny` と `zdr: true` を送り、入力を保存・学習に使うプロバイダを除く。
条件に合うプロバイダがないモデルは、エラー (`http_404` など) になる。

### 外部に送らない本

内容によっては、クラウドの利用規約に触れる本がある (性的な描写の多い小説など)。本のファイルに
送ってよいプロバイダを書くと、それ以外では `translate` が止まる。

```yaml
# glossary/books/<book>.yaml
providers: [local]
```

```text
$ ir1s translate novel --provider anthropic
Error: refused: novel may only be sent to local (providers in glossary/books/novel.yaml)
```

どのプロバイダを使うにしても、未成年を性的に描いた箇所は訳さない。

### プロンプトを変えたら

プロンプトは `src/ir1s/prompts/translate_system.md`。書き換えたら `src/ir1s/prompts/__init__.py`
の `PROMPT_VER` を上げる。訳文ごとに、プロンプトの版と文脈の幅 (`t4+2:2`)、用語集の版を
記録しているので、古い設定の訳だけを訳し直せる。

いまのプロンプト (t4) が決めている表記:

| 表記         | 使いどころ                                                                       |
| ------------ | -------------------------------------------------------------------------------- |
| 〔 〕        | 訳者が補った語句                                                                 |
| [ ]          | 著者が補った語句。原文の [ ] をそのまま残す                                      |
| 〈 〉        | 原文が文中で大文字にしている概念語だけ (the Outside →〈外〉)。小文字にはつけない |
| ――           | ダッシュは全角 2 つにそろえる                                                    |
| 『 』と「 」 | 書名と、論文名・引用                                                             |
| 【訳注：…】  | 訳注 (どうしても必要なときだけ)                                                  |
| 算用数字     | 数は半角 (70キロ、1993年)                                                        |
| 原文のまま   | 文献情報 (著者、書名、出版社、頁) と、(p. 283) のような参照                      |

読みやすさより、著者が使い分けている語 (machinic と mechanical) の区別を優先させる。
訳語のあとの原語は、モデルには書かせない。書き出すときに添える (次の節)。用語集の訳語は、その語そのものに
だけ使わせる (synthesis が「綜合」でも、電子的に synthesized は「合成された」)。

```sh
ir1s translate ao --refresh --dry-run
ir1s translate ao --refresh
```

## 用語集

`glossary/` の YAML が正本。全体 (`global.yaml`) → 著者 (`authors/*.yaml`) → 本
(`books/<book>.yaml`) の順に重ね、狭い層が勝つ。

```yaml
# glossary/books/ao.yaml
layers: [global, authors/deleuze_guattari]
terms:
  - src: the Outside
    tgt: 〈外〉
    status: locked
    note: 大文字の Outside だけ
```

`status: locked` の語だけがプロンプトに入り、qa で使用を確かめる。`candidate` はまだ
決めていない案で、どこにも使われない。

1 項目は「ひとつの概念」で、訳語と、各言語での呼び名を持つ。

| 欄             | 意味                                                                    |
| -------------- | ----------------------------------------------------------------------- |
| `src`          | 原語。規則的な複数形 (-s、-es) にも当たる                               |
| `variants`     | `src` と同じ言語の別の形 (不規則な複数形、別表記)                       |
| `tgt` / `ja`   | 訳語。訳文の中にこの文字列があるかを qa が確かめる                      |
| `status`       | `locked` (確定) か `candidate` (案)。`approved` は `locked` と同じ      |
| `note`         | 訳し分けの注意。プロンプトにも出る                                      |
| `avoid`        | 使わない訳語。プロンプトに「とは訳さない」と出し、qa でも確かめる       |
| `distinguish`  | 訳語を分ける相手の `id`。同じ訳語にすると、読み込みで止まる             |
| `case`         | `true` なら大文字小文字を区別する (`the Outside` と `outside` を分ける) |
| `gloss`        | 書き出すときに原語を添えるか。`first`、`always`、`never` (既定)         |
| `id`           | 概念の名前。省くと `src` の小文字。`src` がない項目では必須             |
| `terms`        | 言語コードごとの原語の形。先頭が代表の形                                |
| `gloss_lang`   | 添える原語の言語。省くと、訳している本の言語                            |
| `alternatives` | 検討したほかの訳語。記録のためだけで、どこにも使わない                  |

プロンプトには、こう出る。

```text
- machinic → 機械状（mechanism「機械論」と区別する） ※「機械状の〜」の形で使う
- deterritorialization → 脱領土化（「脱土地化」とは訳さない）
```

`avoid` に入れた語は、その用語が原文にある段落でだけ探す。同じ段落のほかの用語に
あてた訳語は数えない。

### 複数の言語

原書と英訳のどちらからも訳す著者は、`terms` に言語ごとの形を並べる。読み込むときに、
訳している本の言語 (`ingest --lang`) の形だけを取り出す。その言語の形がない項目は、
その本では使わない。

```yaml
# glossary/authors/deleuze_guattari.yaml
terms:
  - id: desiring_machine
    ja: 欲望機械
    status: locked
    terms:
      fr: [machine désirante, machines désirantes]
      en: [desiring-machine, desiring machine]
    gloss: first
    gloss_lang: fr # 英訳から訳していても「欲望機械（machine désirante）」と添える
  - id: oedipus
    ja: オイディプス
    status: locked
    terms: { fr: [Œdipe], en: [Oedipus, Oedipal] }
    case: true
    avoid: [エディプス]
```

同じ `id` が複数の層にあれば、狭い層が勝つ。`src` だけで書いた項目は、これまでどおり
使える。`avoid` などを足していない項目は用語集の版が変わらないので、訳し直しにはならない。

### 原語を添える

`gloss: first` をつけた語は、`export` が章の初出に原語を添える。テキストでは
「欲望機械（machine désirante）」、EPUB ではルビになる。`always` は、出てくる段落ごとに添える。

```yaml
- src: machinic
  tgt: 機械状
  status: locked
  gloss: first
```

添えるのは、原文にその語があり、訳文に指定の訳語がある段落だけで、見出しには添えない。
訳文ではなく書き出しで添えるので、`gloss` を変えても訳し直しはいらない。XLIFF と JSON には
添えない。訳語は、原語を添えたい場所で切れる形にしておく (`機械状の` より `機械状`)。

著者の層は、本のファイルの `layers` に書いたときだけ読まれる。本のファイルがなければ
`global` だけを使う。`translate` の最初の行に、読んだ層と確定項目の数が出る。

```text
glossary: 8 locked terms (global 2, authors/deleuze_guattari 5, books/ao 1)
```

用語集を書き換えたら、`--refresh` で古い用語集の訳だけを訳し直せる。

## Windows で使う

- PowerShell で `.venv\Scripts\Activate.ps1` が拒否されたら、先に
  `Set-ExecutionPolicy -Scope Process RemoteSigned` を打つ。
- PDF を読む子プロセスの CPU 時間とメモリの上限は、POSIX でしか効かない。Windows では
  「10 分で打ち切る」だけになる。上限まで効かせたいなら WSL で動かす。
- ファイル名に `;` や空白があるときは、引用符で囲む。
- Windows PowerShell 5 の `cat` (`Get-Content`) は、BOM のない UTF-8 を Shift_JIS として
  読むので、日本語が化ける。ファイルは壊れていない。`cat -Encoding utf8 <file>` で読むか、
  PowerShell 7 (`pwsh`) を使う。

## 何をリポジトリに入れるか

このリポジトリに入っているのはコードだけで、何を訳しているかは入れない。

| もの                       | リポジトリ | 理由                                         |
| -------------------------- | ---------- | -------------------------------------------- |
| コード、テスト、README     | 入れる     |                                              |
| `glossary.example/`        | 入れる     | 書き方の例                                   |
| `glossary/`                | 入れない   | 自分の訳語と、訳している本の名前が入っている |
| `data/` (本、DB、訳文)     | 入れない   | 本と訳文は、自分のマシンの外に出さない       |
| 書き出した EPUB やテキスト | 入れない   | 原文と訳文がまるごと入っている               |
| `providers.yaml`、API キー | 入れない   | マシンごとに違う。キーはキーチェーンに置く   |

- `.gitignore` は許可リスト方式にしてある。まずすべてを無視し、入れてよいものだけを
  名指ししている (ルートの設定ファイル、`src/` と `tests/` の Python・SQL・Markdown、
  `glossary.example/` の YAML)。本や訳文をどこに置いても、名指ししないかぎり git には
  入らない。新しい種類のファイルを入れるときは、`.gitignore` に 1 行足す。
- それでもコミットの前には `git status` を見て、入るファイルを確かめる。
- 用語集を何人かで共有するなら、`glossary/` を別の非公開リポジトリにする。このフォルダは
  無視されているので、中で `git init` しても、外のリポジトリには入らない。相手の変更を
  取り込んだら、`ir1s translate <book> --refresh --dry-run` で訳し直しになる段落の数と費用を
  確かめる。
- DB は各自のマシンにあるので、同じ本を 2 人が訳すと、費用は 2 人ぶんかかる。訳した本を
  渡すときは、`export` した EPUB か XLIFF を git の外で渡す。

## 安全のための決まり

- 入力ファイルは信頼しない。PDF は `python -I` の子プロセスで、CPU 時間・メモリ・
  出力サイズに上限をかけて読む。親の環境変数 (API キーなど) は子に渡さない。
- LLM にはツールを渡さない。原文はタグで囲んだデータとして渡し、応答は
  `<translation>` の中身だけを使う。
- 応答に書かれた ID は信用しない。その Batch が投げた pending の行だけを更新する。
- XML は外部エンティティ・DTD・ネットワークを切ったパーサでだけ読む。書くときは
  必ずテキストノードにする。
- SQL はプレースホルダだけで書く。YAML は `safe_load` だけを使う。
- API キーはキーチェーンか環境変数から読み、ファイルにもログにも書かない。
  画面に本文は出さない (`show` を除く)。
- `translate` は見積もりの上限が `--max-cost` を超えると投げない。
- Batch の入出力は相手側に最大 29 日残るので、`collect` が受け取った直後に削除する。

## コードの読み方

どのモジュール、クラス、公開している関数にも docstring がある。`pydoc` で読める。

```sh
uv run python -m pydoc ir1s             # 全体の地図
uv run python -m pydoc ir1s.translate   # 翻訳の流れと、訳文の状態
uv run python -m pydoc ir1s.structure   # セクションと段落の切り方
uv run python -m pydoc ir1s.glossary    # 用語集の書き方
```

| モジュール            | 役割                                     |
| --------------------- | ---------------------------------------- |
| `ir1s.cli`            | コマンドライン                           |
| `ir1s.ingest`         | PDF を子プロセスで読む                   |
| `ir1s.ingest.layout`  | 見開きのスキャンを左右のページに分ける   |
| `ir1s.clean`          | 行をまとめ、柱を外し、行末の語をつなぐ   |
| `ir1s.structure`      | セクションと段落に分ける                 |
| `ir1s.outline`        | セクションの名前、題、訳すかどうかの既定 |
| `ir1s.glossary`       | 3 層の用語集                             |
| `ir1s.prompts`        | プロンプトの組み立てと、訳文の取り出し   |
| `ir1s.translate`      | リクエストを組み、投げ、結果を取り込む   |
| `ir1s.report`         | `translate` の下ごしらえと画面への報告   |
| `ir1s.providers`      | Anthropic、OpenRouter、ローカル、ダミー  |
| `ir1s.pricing`        | 費用の見積もり                           |
| `ir1s.qa`             | 訳文の検査                               |
| `ir1s.export`         | 対訳 EPUB、XLIFF、JSON、テキスト         |
| `ir1s.export.gloss`   | 書き出すときに原語を添える               |
| `ir1s.db`, `ir1s.ids` | SQLite の接続と、ID の決まり             |
| `ir1s.xmlsafe`        | XML を安全に読み書きするための入口       |
| `ir1s.models`         | 工程のあいだを流れるデータの型           |

## 開発

```sh
uv run ruff format .                  # 整形
uv run ruff check .                   # lint (docstring の有無、引数の数、複雑さも見る)
uv run mypy                           # 型
uv run pytest                         # テスト
uv run sqlfluff lint src/ir1s/schema.sql
uv run pip-audit                      # 依存の既知の脆弱性
```

コードの形には上限があり、`tests/test_style.py` が守らせる。

| 項目       | 上限                            |
| ---------- | ------------------------------- |
| 1 行       | 100 桁 (全角は 2 桁)            |
| 関数の本体 | 40 行 (空行と docstring は除く) |
| 引数       | 5 個                            |
| 入れ子     | 3 段                            |
| 1 ファイル | 500 行 (テストは除く)           |

コメントは「なぜ」だけを書く。SQL は小文字で、1 列 1 行。

## 分かっている弱点

- OCR 由来の語中の空白 (`u tter`) は直していない。訳すときに LLM に読み替えさせる。
- 本文中の注番号は数字のまま残る。注との対応づけはしていない。
- 注や索引のように行間が不ぞろいなページでは、段落が割れることがある。
- 図版のページは、OCR が拾った記号がそのまま段落になる。
- 行末で切れた語のつなぎ方は、同じ本の書かれ方からの推測なので、数語は外れる
  (「[行末で切れた語](#行末で切れた語)」を参照)。
- 用語集にない語は、段落ごとにモデルが訳語を決めるので、揃わないことがある。揃えたい語は
  用語集に入れる。
- 文脈で訳語が分かれる語 (mechanism の「機械論」と「機構」) は、1 つの訳語に固定できない。
  `candidate` のまま `note` に書いておく。
- 原文のイタリック (強調) は取り込んでいないので、傍点にはならない。
- スキャンした本は、OCR の質で結果が決まる。扉や部の題は崩れた文字のまま題になることが
  あり (`chapters` で訳す対象から外す)、崩れた柱が数ページぶん本文に残ることがある。
- 意図的に崩した表記のテクスト (ハイフンだらけの文など) は、まともに訳せない。

## まだないもの

EPUB の取り込み、analyze (章の要約と用語候補の抽出)、XLIFF の取り込み、
CI の設定、リーダーアプリ。
