"""工程のあいだを流れるデータの型。

外から来たデータ (パーサの出力、YAML、API の応答) は、必ずここの型で検証してから使う。
どの型も、知らない項目を拒否し、作ったあとは書き換えられない。
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

LANG_PATTERN = r"^[a-z]{2,3}$"  # 言語コード (en、fr、de)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Line(_Strict):
    """PDF から取り出した 1 行、またはその断片。

    Attributes:
        x0: 左端 (pt)。原点はページの左下。
        x1: 右端。
        y0: 下端。
        y1: 上端。
        size: 文字サイズの中央値 (pt)。
        text: 文字列。行末のソフトハイフン (U+00AD) は残っている。
    """

    x0: float
    x1: float
    y0: float
    y1: float
    size: float = Field(ge=0, le=500)
    text: str = Field(max_length=4000)


class PageDump(_Strict):
    """ingest の出力。1 ページぶんの行の断片。"""

    page: int = Field(ge=1)
    width: float = Field(gt=0)
    height: float = Field(gt=0)
    lines: list[Line] = Field(max_length=5000)


class Row(_Strict):
    """同じ高さの断片を左から順につないだ 1 行。"""

    x0: float
    x1: float
    y1: float
    size: float
    text: str


class CleanPage(_Strict):
    """clean の出力。柱とノンブルを外したページ。

    Attributes:
        page: PDF の中での 1 始まりのページ番号。
        width: ページの幅 (pt)。
        height: ページの高さ (pt)。
        head: 柱の文字列 (ページ番号を除いたもの)。なければ None。
        rows: 上から順に並んだ行。
    """

    page: int
    width: float
    height: float
    head: str | None
    rows: list[Row]


class Term(_Strict):
    """用語集の 1 項目。ひとつの概念と、その訳語、各言語での呼び名。

    原語の書き方は 2 通りある。1 つの言語だけなら ``src`` (と ``variants``)、
    複数の言語なら ``terms`` に言語ごとの形を並べる。両方書いてもよい。

    Attributes:
        id: 概念の名前。層をまたいで上書きするときと、``distinguish`` で指すときに使う。
            省くと ``src`` を小文字にしたもの。``src`` がなければ必須。
        src: 原語。言語は、そのファイルの ``lang`` (既定は英語)。
        variants: ``src`` と同じ言語の別の形 (不規則な複数形、別表記)。
        terms: 言語コード (``fr``、``en``、``de``) ごとの原語の形。先頭が代表の形。
        tgt: 訳語。``ja`` とも書ける。
        status: ``locked`` (確定。プロンプトに入り、qa で確かめる) か ``candidate`` (未決)。
            ``approved`` は ``locked`` と同じ。
        note: 訳し分けの注意。プロンプトにも出る。
        case: 大文字小文字を区別して探すか (``the Real`` と ``real`` を分けたいとき)。
        avoid: 使わない訳語。プロンプトに「とは訳さない」と出し、qa でも確かめる。
        alternatives: 検討したほかの訳語。記録のためだけで、どこにも使わない。
        distinguish: 訳語を分けるべき相手の ``id``。同じ訳語だと読み込みで止まる。
        gloss: 書き出すときに原語を添えるか。``first`` (章の初出だけ)、``always``
            (出てくる段落ごと)、``never`` (添えない)。訳し方には影響しない。
        gloss_lang: 添える原語の言語。省くと、訳している本の言語。
    """

    id: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9_.-]{0,63}$")
    src: str | None = Field(default=None, min_length=1, max_length=200)
    variants: list[str] = Field(default_factory=list, max_length=20)
    terms: dict[str, list[str]] = Field(default_factory=dict, max_length=10)
    tgt: str = Field(min_length=1, max_length=200)
    status: str = Field(default="candidate", pattern="^(locked|candidate)$")
    note: str = ""
    case: bool = False
    avoid: list[str] = Field(default_factory=list, max_length=20)
    alternatives: list[str] = Field(default_factory=list, max_length=20)
    distinguish: list[str] = Field(default_factory=list, max_length=20)
    gloss: str = Field(default="never", pattern="^(first|always|never)$")
    gloss_lang: str | None = Field(default=None, pattern=LANG_PATTERN)

    @model_validator(mode="before")
    @classmethod
    def _aliases(cls, data: object) -> object:
        """別の書き方 (``ja``、``approved``、文字列 1 つの ``terms``) を、もとの形に直す。"""
        if not isinstance(data, dict):
            return data
        data = dict(data)
        terms = data.get("terms")
        if isinstance(terms, dict):
            terms = {k: [v] if isinstance(v, str) else v for k, v in terms.items()}
            if "ja" in terms and isinstance(terms["ja"], list) and len(terms["ja"]) == 1:
                data.setdefault("ja", terms.pop("ja")[0])
            data["terms"] = terms
        if "ja" in data:
            if "tgt" in data:
                raise ValueError("give the translation as either tgt or ja, not both")
            data["tgt"] = data.pop("ja")
        if data.get("status") == "approved":
            data["status"] = "locked"
        return data

    @model_validator(mode="after")
    def _has_source(self) -> Term:
        label = self.id or self.src or self.tgt
        if not self.src and not self.terms:
            raise ValueError(f"{label}: needs src or terms")
        if not self.src and (self.variants or not self.id):
            raise ValueError(f"{label}: an entry without src needs an id and cannot have variants")
        for lang, forms in self.terms.items():
            if not re.fullmatch(LANG_PATTERN, lang) or not forms or not all(forms):
                raise ValueError(f"{label}: terms.{lang} must be a language code with forms")
        return self


class GlossaryFile(_Strict):
    """用語集の YAML ファイル 1 つ。

    Attributes:
        layers: 先に重ねる層の名前 (広い層から順)。本のファイルにだけ書く。
        terms: このファイルの用語。
        providers: この本の原文を送ってよいプロバイダ。本のファイルにだけ書く。
            None ならすべて。``[local]`` と書けば、外部の API には送らない。
        lang: ``src`` と ``variants`` で書いた原語の言語。
    """

    layers: list[str] = Field(default_factory=list, max_length=10)
    terms: list[Term] = Field(default_factory=list)
    providers: list[str] | None = Field(default=None, max_length=10)
    lang: str = Field(default="en", pattern=LANG_PATTERN)


class TranslateRequest(_Strict):
    """プロバイダに渡す、1 段落ぶんのリクエスト。

    Attributes:
        custom_id: 結果と突き合わせるための ID (:func:`ir1s.ids.custom_id`)。
        model: モデルの ID。
        system: どのリクエストでも同じ部分 (訳し方の指示と共通の用語集)。
        user: 段落ごとに違う部分 (文脈と原文)。
        max_tokens: 出力の上限。
        cache_system: system にプロンプトキャッシュの印をつけるか。
    """

    custom_id: str
    model: str
    system: str
    user: str
    max_tokens: int = Field(gt=0)
    cache_system: bool = True


class TranslateResult(_Strict):
    """プロバイダから返る、1 段落ぶんの結果。

    Attributes:
        custom_id: リクエストと同じ ID。応答に書かれた値なので、信用しない。
        ok: モデルが最後まで応答を返したか。訳文の形が正しいかは別に確かめる。
        text: 応答の全文。
        error: ``ok`` が False のときの理由。
        in_tokens: キャッシュを通らなかった入力トークン数。
        out_tokens: 出力トークン数。
        cache_read_tokens: キャッシュから読んだ入力トークン数。
        cache_write_tokens: キャッシュに書いた入力トークン数。
        cost_usd: 応答に書かれた請求額 (USD)。書かれていなければ None。
    """

    custom_id: str
    ok: bool
    text: str = ""
    error: str = ""
    in_tokens: int = 0
    out_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float | None = None


class LocalSettings(_Strict):
    """手元 (または LAN 内) の推論サーバーの設定。

    Ollama、llama.cpp、LM Studio、vLLM など、OpenAI 互換の API を出すものなら使える。

    Attributes:
        base_url: API の根元 (``.../v1``)。http はループバックと私設ネットワークの
            アドレスにだけ使える。それ以外は https。
        model: 既定のモデル名。``--model`` で上書きできる。
        concurrency: 同時に投げるリクエストの数。GPU 1 枚なら 1〜2。
        timeout: 1 リクエストを待つ秒数。
        temperature: 生成の温度。訳文のぶれを抑えるため低めにする。
    """

    base_url: str = "http://127.0.0.1:11434/v1"
    model: str = ""
    concurrency: int = Field(default=1, ge=1, le=32)
    timeout: float = Field(default=600.0, gt=0, le=3600)
    temperature: float = Field(default=0.3, ge=0, le=2)


class OpenRouterSettings(_Strict):
    """OpenRouter の設定。

    Attributes:
        model: 既定のモデル (``vendor/model`` の形)。``--model`` で上書きできる。
        prices: モデルごとの単価 ``[入力, 出力]`` (USD / 100 万トークン)。見積もりに
            使い、``max_price`` としても送るので、これより高いプロバイダには流れない。
        data_collection: ``deny`` なら、入力を保存・学習に使うプロバイダを除く。
        zdr: True なら、Zero Data Retention のプロバイダだけに流す。
        concurrency: 同時に投げるリクエストの数。
        timeout: 1 リクエストを待つ秒数。
        temperature: 生成の温度。
    """

    model: str = ""
    prices: dict[str, tuple[float, float]] = Field(default_factory=dict)
    data_collection: Literal["deny", "allow"] = "deny"
    zdr: bool = True
    concurrency: int = Field(default=4, ge=1, le=32)
    timeout: float = Field(default=300.0, gt=0, le=3600)
    temperature: float = Field(default=0.3, ge=0, le=2)


class Settings(_Strict):
    """``providers.yaml`` の中身。ファイルがなければ既定値を使う。"""

    local: LocalSettings = Field(default_factory=LocalSettings)
    openrouter: OpenRouterSettings = Field(default_factory=OpenRouterSettings)
