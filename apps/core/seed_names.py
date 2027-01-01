"""Generated member names for the Kaggle seed (docs/10).

The Kaggle users file has only 13 first names and 13 surnames, so 5000 members shared about
145 names. Each member gets a unique Turkish first name + surname instead: first names match
the source gender (male, female; unisex for Other or blank), surnames are shared. Pairs are
drawn from a fixed-seed shuffle in source-id order, so the result depends only on the input
file. The first-name pools do not overlap, so no full name repeats across gender groups."""

import random
import re
from collections import defaultdict
from collections.abc import Iterable

MALE = (
    "Ahmet", "Mehmet", "Mustafa", "Ali", "Hüseyin", "Hasan", "İbrahim", "İsmail", "Osman",
    "Yusuf", "Murat", "Ömer", "Ramazan", "Halil", "Süleyman", "Abdullah", "Mahmut", "Recep",
    "Fatih", "Kadir", "Emre", "Burak", "Serkan", "Volkan", "Onur", "Tolga", "Kemal", "Cem",
    "Can", "Selim", "Kerem", "Emir", "Berk", "Kaan", "Oğuz", "Erkan", "Hakan", "Levent",
    "Sinan", "Tamer", "Yasin", "Furkan", "Batuhan", "Enes", "Yiğit", "Taha", "Alper", "Gökhan",
    "Serdar", "Uğur",
)  # fmt: skip
FEMALE = (
    "Ayşe", "Fatma", "Emine", "Hatice", "Zeynep", "Elif", "Meryem", "Şerife", "Zehra", "Sultan",
    "Hanife", "Merve", "Büşra", "Esra", "Özlem", "Yasemin", "Hülya", "Gül", "Leyla", "Selin",
    "Ece", "Defne", "Asya", "Eylül", "Ela", "Nisa", "Melike", "Sena", "Kübra", "Tuğba", "Gizem",
    "Ebru", "Pınar", "Sevgi", "Aslı", "Burcu", "Dilek", "Canan", "Nazlı", "Ceren", "İrem",
    "Damla", "Gamze", "Seda", "Filiz", "Nur", "Şule", "Melis", "Buse", "Cansu",
)  # fmt: skip
UNISEX = (
    "Deniz", "Ege", "Umut", "Derya", "Evren", "Özgür", "Barış", "Bilge", "Doğa", "Ekin", "Eren",
    "Irmak", "Rüzgar", "Yağmur", "Tuna", "Ilgaz", "Aytaç", "Ufuk", "Toprak", "Mavi", "Çağrı",
    "Gökçe", "Aydan", "Ümit", "Şafak",
)  # fmt: skip
SURNAMES = (
    "Yılmaz", "Kaya", "Demir", "Şahin", "Çelik", "Yıldız", "Yıldırım", "Öztürk", "Aydın",
    "Özdemir", "Arslan", "Doğan", "Kılıç", "Aslan", "Çetin", "Kara", "Koç", "Kurt", "Özkan",
    "Şimşek", "Polat", "Özcan", "Korkmaz", "Çakır", "Erdoğan", "Yavuz", "Acar", "Şen", "Aktaş",
    "Güler", "Yalçın", "Güneş", "Bozkurt", "Bulut", "Keskin", "Ünal", "Turan", "Özer", "Işık",
    "Kaplan", "Avcı", "Sarı", "Tekin", "Taş", "Köse", "Yüksel", "Ateş", "Aksoy", "Demirci",
    "Karaca", "Coşkun", "Uçar", "Akın", "Tunç", "Erdem", "Durmaz", "Kalkan", "Bilgin", "Sönmez",
    "Uysal", "Çiftçi", "Altun", "Duman", "Gündoğdu", "Karakaya", "Özbek", "Kahraman", "Aydoğan",
    "Akbulut", "Sezer", "Baysal", "Ekinci", "Oral", "Akgül", "Tuncer", "Başaran", "Uzun",
    "Erol", "Gök", "Dinç", "Bayram", "Karataş", "Akyüz", "Çınar", "Ergün", "Önal", "Kartal",
    "Soylu", "Savaş", "Ertürk", "Karadağ", "Esen", "Güven", "Akdeniz", "Sevim", "Elmas",
    "Yazıcı", "Orhan", "Tosun", "Çolak", "Bozdağ", "Altıntaş", "Aydemir", "Sarıkaya", "Kocaman",
    "Akşit", "Ilıcak", "Gürsoy", "Tatlı", "Yücel",
)  # fmt: skip
POOLS = {"Male": MALE, "Female": FEMALE, "Other": UNISEX}
_FOLD = str.maketrans("çğıöşüÇĞİÖŞÜâîû", "cgiosuCGIOSUaiu")


def _group(gender: str | None) -> str:
    return gender if gender in ("Male", "Female") else "Other"


def assign_names(members: Iterable[tuple[int, str | None]]) -> dict[int, tuple[str, str]]:
    """(source id, gender) pairs → {source id: (first name, surname)}, every pair unique."""
    groups: dict[str, list[int]] = defaultdict(list)
    for num, gender in members:
        groups[_group(gender)].append(num)
    names: dict[int, tuple[str, str]] = {}
    for group, nums in groups.items():
        pairs = [(first, last) for first in POOLS[group] for last in SURNAMES]
        if len(nums) > len(pairs):
            raise ValueError(f"{len(nums)} {group} members, only {len(pairs)} unique names")
        random.Random(f"gymmng-names-{group}").shuffle(pairs)  # noqa: S311 - demo data
        names.update(zip(sorted(nums), pairs, strict=False))
    return names


def ascii_slug(name: str) -> str:
    """Turkish letters folded to ASCII for e-mail addresses (Şule Çınar → sule, cinar)."""
    return re.sub(r"[^a-z0-9]", "", name.translate(_FOLD).lower()) or "member"


def member_email(num: int, first: str, last: str) -> str:
    return f"{ascii_slug(first)}.{ascii_slug(last)}.{num}@example.test"
