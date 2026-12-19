"""ir1s: 手元の本を段落ごとに日本語へ訳し、対訳で読むための個人用ツール。

工程は一方向に流れ、どれも結果を ``data/`` に書いて終わる::

    ingest → clean → structure → translate / collect → qa → export

モジュールの対応:

- :mod:`ir1s.ingest` PDF を制限つきの子プロセスで読む。
- :mod:`ir1s.clean` 行をまとめ、柱とページ番号を外す。
- :mod:`ir1s.structure` 章と段落に分けて DB に入れる。
- :mod:`ir1s.outline` セクションの名前、題、訳すかどうかの既定。
- :mod:`ir1s.glossary` 3 層の用語集。
- :mod:`ir1s.translate` リクエストを組み、投げ、結果を取り込む。
- :mod:`ir1s.qa` 訳文の検査。
- :mod:`ir1s.export` 対訳 EPUB、XLIFF、JSON、テキスト。
- :mod:`ir1s.cli` コマンドライン。
"""

__version__ = "0.3.0"
