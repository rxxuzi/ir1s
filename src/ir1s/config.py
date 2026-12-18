"""設定、ファイルの置き場所、API キーの読み込み。

API キーは OS のキーチェーンか環境変数から読む。設定ファイルにもログにも書かない。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import yaml
from pydantic import ValidationError

from .ids import check_slug
from .models import Settings

KEYRING_SERVICE = "ir1s"
ENV_KEYS = {
    "anthropic": "ANTHROPIC_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    "local": "IR1S_LOCAL_API_KEY",
}


@dataclass(frozen=True)
class Limits:
    """信頼できない入力ファイルを読むときの上限。

    Attributes:
        max_file_bytes: 入力ファイルの大きさ。
        max_pages: 読むページ数。
        cpu_seconds: 子プロセスが使える CPU 時間。
        wall_seconds: 子プロセスを待つ実時間。
        mem_bytes: 子プロセスのアドレス空間。
        max_output_bytes: 子プロセスが書けるファイルの大きさ。
    """

    max_file_bytes: int = 200 * 1024 * 1024
    max_pages: int = 3000
    cpu_seconds: int = 300
    wall_seconds: int = 600
    mem_bytes: int = 2 * 1024**3
    max_output_bytes: int = 200 * 1024 * 1024


@dataclass(frozen=True)
class Paths:
    """ファイルの置き場所。

    Attributes:
        data_dir: 本ごとの中間ファイルと DB を置くディレクトリ。git に入れない。
        glossary_dir: 用語集の YAML を置くディレクトリ。git で管理する。
        settings: プロバイダの設定ファイル。なければ既定値を使う。
    """

    data_dir: Path
    glossary_dir: Path
    settings: Path = Path("providers.yaml")

    @property
    def db(self) -> Path:
        """すべての本で共有する SQLite ファイル。"""
        return self.data_dir / "ir1s.db"

    def book_dir(self, book: str) -> Path:
        """その本の中間ファイルを置くディレクトリ。"""
        return self.data_dir / check_slug(book, "book")

    def pages(self, book: str) -> Path:
        """ingest の出力 (1 ページ 1 行の JSON)。"""
        return self.book_dir(book) / "raw" / "pages.jsonl"

    def clean(self, book: str) -> Path:
        """clean の出力。"""
        return self.book_dir(book) / "clean.jsonl"

    def out_dir(self, book: str) -> Path:
        """export の出力先。"""
        return self.book_dir(book) / "out"

    @property
    def spool(self) -> Path:
        """同期型のプロバイダ (ローカル、OpenRouter) が結果を一時的に置く場所。"""
        return self.data_dir / "spool"


class MissingKeyError(RuntimeError):
    """API キーが見つからない、またはプロバイダの名前を知らない。"""


def get_api_key(provider: str) -> str:
    """API キーを、OS のキーチェーン → 環境変数の順に探して返す。

    Raises:
        MissingKeyError: どちらにもないとき。
    """
    if provider not in ENV_KEYS:
        raise MissingKeyError(f"unknown provider: {provider}")
    key = _from_keyring(provider) or os.environ.get(ENV_KEYS[provider])
    if not key:
        raise MissingKeyError(
            f"no API key for {provider}: run `ir1s key set {provider}` or set {ENV_KEYS[provider]}"
        )
    return key


def _from_keyring(provider: str) -> str | None:
    try:
        import keyring

        return keyring.get_password(KEYRING_SERVICE, provider)
    except Exception:
        # キーチェーンのない環境 (CI、コンテナ) では、バックエンドごとに違う例外が出る
        return None


def optional_api_key(provider: str) -> str | None:
    """API キーがあれば返す。なくてもよいもの (ローカルの推論サーバー) に使う。"""
    try:
        return get_api_key(provider)
    except MissingKeyError:
        return None


class SettingsError(ValueError):
    """``providers.yaml`` の中身が正しくない。"""


def load_settings(path: Path) -> Settings:
    """プロバイダの設定を読む。ファイルがなければ既定値。

    Raises:
        SettingsError: YAML か中身が正しくないとき。
    """
    if not path.is_file():
        return Settings()
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return Settings.model_validate(data)
    except (yaml.YAMLError, ValidationError) as exc:
        raise SettingsError(f"{path.name}: {exc}") from None


def set_api_key(provider: str, key: str) -> None:
    """API キーを OS のキーチェーンにしまう。

    Raises:
        MissingKeyError: プロバイダの名前を知らないとき。
    """
    if provider not in ENV_KEYS:
        raise MissingKeyError(f"unknown provider: {provider}")
    import keyring

    keyring.set_password(KEYRING_SERVICE, provider, key)


def mask(secret: str) -> str:
    """画面に出してよい形にキーを伏せる (先頭 4 文字と末尾 2 文字だけ残す)。"""
    return f"{secret[:4]}…{secret[-2:]}" if len(secret) > 12 else "…"
