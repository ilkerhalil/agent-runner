"""Araç kaydı ve araç tanımı.

Manifest bir aracın *adını* listeler; çalıştırma için gereken üç şey daha var:
kayıtlı bir uygulama (handler), o aracın istediği kapsamlar ve modele gösterilecek
şema. Bunlar manifestte değil burada durur — manifest sözleşmedir, handler koddur.

`required_scopes` bugün runner tarafında tanımlanıyor çünkü registry'nin
`tool_catalog` tablosu sahibi ve açıklamayı tutuyor, kapsam eşlemesini tutmuyor.
Bu eşleme oraya taşındığında burası onu okur; o zamana kadar tek doğruluk
kaynağı bu dosyadır ve testle sabitlenmiştir.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ToolSpec:
    name: str
    handler: Callable[[dict[str, Any]], Any]
    required_scopes: tuple[str, ...] = ()
    description: str = ""
    parameters: dict[str, Any] = field(default_factory=dict)

    def model_definition(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "parameters": self.parameters or {"type": "object", "properties": {}},
        }


class ToolRegistry:
    def __init__(self, specs: Iterable[ToolSpec] = ()) -> None:
        self._specs: dict[str, ToolSpec] = {}
        for spec in specs:
            self.register(spec)

    def register(self, spec: ToolSpec) -> None:
        if spec.name in self._specs:
            raise ValueError(f"tool already registered: {spec.name}")
        self._specs[spec.name] = spec

    def get(self, name: str) -> ToolSpec | None:
        return self._specs.get(name)

    def names(self) -> list[str]:
        return sorted(self._specs)

    def model_tools(self, allowed: Sequence[str]) -> list[dict[str, Any]]:
        """Modele yalnız manifestin izin verdiği araçlar gösterilir."""
        return [self._specs[name].model_definition() for name in allowed if name in self._specs]
