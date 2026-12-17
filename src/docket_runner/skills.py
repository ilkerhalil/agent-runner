"""Beceri kütüphanesi — manifestte ilan edilen yeteneklerin *çalışma anındaki* karşılığı.

Kapı "bu beceri kataloğa kayıtlı ve kapsamları manifestte var mı" diye sorar; bu dosya başka bir
soruyu sorar: **paket gerçekten bu deployment'ta mı?** İkisi farklı sorudur. Kapıdan geçen bir
manifest, imajda olmayan bir beceriyi ilan edebilir ve ajan onu hiç görmeden koşar — sessiz
yetenek kaybı. Bu yüzden burada eksik beceri bir uyarı değil, reddedilmedir.

Beceri bir araç değildir: bir istem, bir araç zinciri ve bir kapsam kümesi. Bu yüzden kütüphane
`<root>/<name>/SKILL.md` düzenini okur ve içeriği ajana *veri* olarak verir; runner onu
yorumlamaz, yalnızca taşır ve varlığını garanti eder.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .errors import SkillUnavailable

INSTRUCTION_FILE = "SKILL.md"


@dataclass(frozen=True)
class Skill:
    """Diskte bulunan bir beceri: adı, talimat metni ve geldiği yol."""

    name: str
    instructions: str
    path: Path


class SkillLibrary:
    """Bir dizinden beceri yükler: `<root>/<name>/SKILL.md`.

    Ad doğrulaması bilinçli olarak dar: beceri adı bir dizin adıdır ve `..`, `/` ya da boşluk
    taşıyamaz. Aksi hâlde manifest, kütüphanenin dışındaki bir dosyayı "beceri" diye
    gösterebilirdi.
    """

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)
        self._skills: dict[str, Skill] = {}
        if self.root.is_dir():
            for entry in sorted(self.root.iterdir()):
                if not entry.is_dir():
                    continue
                path = entry / INSTRUCTION_FILE
                if path.is_file():
                    self._skills[entry.name] = Skill(
                        name=entry.name,
                        instructions=path.read_text(encoding="utf-8"),
                        path=path,
                    )

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._skills))

    def get(self, name: str) -> Skill:
        skill = self._skills.get(name)
        if skill is None:
            raise SkillUnavailable(f"skill {name!r} is not in the library at {self.root}")
        if not skill.instructions.strip():
            # Boş bir SKILL.md bir beceri değil, unutulmuş bir dosyadır; sessizce kabul etmek
            # ajana "yetenek yüklendi" dedirtir.
            raise SkillUnavailable(f"skill {name!r} has no instructions: {skill.path}")
        return skill

    def missing(self, declared: tuple[str, ...] | list[str]) -> tuple[str, ...]:
        declared_names = tuple(dict.fromkeys(declared))
        return tuple(name for name in declared_names if name not in self._skills)
