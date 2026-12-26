from __future__ import annotations

from typing import Literal

import msgspec

from homodgcat.core import codec

RubyKind = Literal["S", "D"]


class RubyAnnotation(msgspec.Struct, frozen=True, kw_only=True, gc=False):
    offset: int
    text: str
    kind: RubyKind | None = None


encode_ruby_annotations = codec.encode_json_nonempty
decode_ruby_annotations = codec.make_json_decoder(list[RubyAnnotation], list)
