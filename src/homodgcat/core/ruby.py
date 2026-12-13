from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

import msgspec

RubyKind = Literal["S", "D"]


class RubyAnnotation(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    offset: int
    text: str
    kind: RubyKind | None = None


_RUBY_ENCODER = msgspec.json.Encoder()
_RUBY_DECODER = msgspec.json.Decoder(list[RubyAnnotation])


def encode_ruby_annotations(rubies: Sequence[RubyAnnotation]) -> str:
    return _RUBY_ENCODER.encode(rubies).decode("utf-8") if rubies else ""


def decode_ruby_annotations(ruby_json: str) -> list[RubyAnnotation]:
    return _RUBY_DECODER.decode(ruby_json) if ruby_json else []
