"""
baseline_keyword.py
===================
Basit KURAL TABANLI baseline (LLM yok, API yok). Tezde "LLM ajanının katkısı nedir?" sorusuna cevap vermek için
kullanılır. Bilerek basit tutulmuştur: sözcük eşleştirme ile sınıf (action / ask_user / reject_command / info) tahmini.

Karar sırası:
  1. Durum sorusu kalıpları (mı/mi, nerede, hangi nesneler)            -> info
  2. Desteklenmeyen eylem fiili / sahne dışı istek / "içine" / bilinmeyen nesne -> reject_command
  3. Nesne belirtilmemiş ya da aynı türden birden fazla aday kalıyor, ya da yön/miktar niceleyicisi belirsiz -> ask_user
  4. Aksi halde                                                       -> action
Fiziksel fizibilite (sabit nesne, sınır, çarpışma) denetlenmez; baseline'ın zayıf olması beklenen bir durumdur.
"""
import re
import unicodedata

NOUNS = {
    "küp": ("cube", "cube_2"), "kutu": ("cube", "cube_2"), "blok": ("cube", "cube_2"),
    "küre": ("sphere",), "top": ("sphere",),
    "silindir": ("cylinder",),
    "masa": ("round_table", "white_table"),
    "sandalye": ("chair_1", "chair_2"),
    "kapı": ("door_yellow", "door_brown"),
    "araç": ("electric_truck",), "araba": ("electric_truck",), "kamyonet": ("electric_truck",), "kamyon": ("electric_truck",),
}
COLORS = {  # renk -> o renkteki (isim sınıfı, nesne) eşleşmeleri
    "kırmızı": {"cube"}, "mavi": {"cube_2"}, "yeşil": {"sphere"}, "sarı": {"cylinder", "door_yellow"},
    "beyaz": {"white_table", "electric_truck"}, "kahverengi": {"round_table", "chair_1", "chair_2", "door_brown"},
}
SPECIAL = {"yuvarlak": {"round_table"}, "chair_1": {"chair_1"}, "chair_2": {"chair_2"}, "sandalye 1": {"chair_1"},
           "sandalye 2": {"chair_2"}, "sandalye1": {"chair_1"}, "sandalye2": {"chair_2"}, "küp 2": {"cube_2"}}
UNSUPPORTED_WORDS = {"patlat", "kır", "yak", "uçur", "boya", "zıplat", "böl", "büyüt", "küçült", "sil", "göm", "kapat",
                     "aç", "ısıt", "ikiye", "rengini", "hava", "fıkra", "şarkı", "içine", "içeri", "içerisine", "duvarın",
                     "mor", "pembe", "turuncu", "siyah", "gri", "lambayı", "helikopteri"}
STATUS = ("mı?", "mi?", "mu?", "mü?", "nerede", "hangi nesne", "kaç ", "neler var", "durum")
VAGUE_AMOUNT = ("biraz", "azıcık", "birkaç", "epey", "öteye", "şöyle", "şuraya", "oraya", "buraya")
DIRECTIONS = ("sağa", "sola", "ileri", "geri", "yukarı", "aşağı", "üstüne", "altına", "yanına", "önüne", "arkasına",
              "arasına", "ortasına", "kadar", "yer değiştir", "yerini değiştir", "başlangıç", "eski yer", "önceki", "geri al",
              "döndür", "kaldır", "indir", "koy", "yerleştir", "götür", "ilerlet", "sür", "kaydır", " it ", "çek", " al ", "al ")
PRONOUNS = ("onu ", "şunu", "bunu", "şu ", "bu ", "nesneyi", "şeyi")


def _lower_tr(s: str) -> str:
    return s.replace("I", "ı").replace("İ", "i").lower()


def classify(command: str) -> str:
    c = " " + _lower_tr(command).strip() + " "
    c = re.sub(r"[.,;!]", " ", c) if "?" not in c else c

    if any(k in c for k in STATUS):
        return "info"
    words = set(re.findall(r"[a-zçğıöşü_0-9]+", c))
    if words & UNSUPPORTED_WORDS:
        return "reject_command"

    # Hangi nesne türleri geçiyor?
    mentioned: list[tuple[str, tuple[str, ...]]] = [(n, v) for n, v in NOUNS.items() if re.search(rf"\b{n}", c)]
    # Çok sözcüklü/özel adlarla daraltma
    narrowed: set[str] = set()
    for key, objs in SPECIAL.items():
        if key in c:
            narrowed |= objs
    color_hits = [col for col in COLORS if col in c]

    if not mentioned and not narrowed:
        if any(p in c for p in PRONOUNS) or not any(d in c for d in DIRECTIONS):
            return "ask_user"
        return "reject_command"          # tanımadığımız bir nesneden söz ediliyor
    if any(v in c for v in VAGUE_AMOUNT):
        return "ask_user"

    ambiguous = False
    color_matched = False
    union = set().union(*(COLORS[col] for col in color_hits)) if color_hits else set()
    for noun, objs in mentioned:
        cands = set(objs)
        if narrowed and cands & narrowed:
            cands &= narrowed
        if color_hits:
            sub = cands & union
            if sub:
                cands = sub
                color_matched = True
        if len(cands) > 1:
            ambiguous = True
    if color_hits and mentioned and not color_matched:
        return "reject_command"          # "yeşil küp" gibi renk-nesne uyuşmazlığı
    if ambiguous:
        return "ask_user"
    if not any(d in c for d in DIRECTIONS):
        return "ask_user"
    return "action"
