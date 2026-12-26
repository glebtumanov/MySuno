"""Словарь жанров, настроений и типов вокала: русская подпись → английские теги для ACE-Step."""
from __future__ import annotations

from . import lyric_guide

# (id, подпись в UI, английские теги)
GENRES: list[tuple[str, str, str]] = [
    ("pop", "Pop", "pop, catchy melody"),
    ("ruspop", "Русская эстрада", "russian pop, estrada"),
    ("sovpop", "Советская эстрада", "1970s-1980s soviet VIA pop-rock, melodic male vocals, rich vocal harmonies, analog synthesizers, "
     "clean electric guitars, live drums, folk influences, warm nostalgic sound, uplifting and slightly dramatic"),
    ("rock", "Rock", "rock, electric guitars, live drums"),
    ("hardrock", "Hard rock", "hard rock, distorted guitars, powerful drums"),
    ("metal", "Metal", "heavy metal, aggressive guitars, double bass drums"),
    ("punk", "Punk", "punk rock, fast, raw energy"),
    ("grunge", "Grunge", "grunge, 90s alternative rock, distorted guitars, raw vocals"),
    ("indie", "Indie", "indie rock, jangly guitars"),
    ("hiphop", "Hip-hop", "hip hop, boom bap beat"),
    ("rap", "Rap", "rap, rhythmic rap vocals"),
    ("trap", "Trap", "trap, 808 bass, rolling hi-hats"),
    ("rnb", "R&B", "r&b, smooth groove"),
    ("soul", "Soul", "soul, warm organ, groovy bass"),
    ("funk", "Funk", "funk, slap bass, groovy rhythm"),
    ("jazz", "Jazz", "jazz, piano, double bass, brushed drums"),
    ("blues", "Blues", "blues, electric guitar, slow shuffle"),
    ("classical", "Классика", "classical, orchestral, strings"),
    ("symphonic", "Симфонический оркестр", "symphony orchestra, full orchestral, strings, brass, woodwinds, timpani"),
    ("opera", "Опера", "opera, operatic soprano and tenor, dramatic aria, full orchestra"),
    ("operetta", "Оперетта", "operetta, light classical, theatrical vocals, waltz rhythm, orchestra"),
    ("disney", "Сказки Диснея", "animated fairytale musical, broadway show tune, soaring heartfelt soprano lead, "
     "lush symphonic orchestra, sweeping strings, harp glissandos, celesta and glockenspiel sparkle, gentle waltz lilt, "
     "magical and enchanting, big emotional crescendo"),
    ("neoclassical", "Неоклассика", "neoclassical, modern classical, piano and strings, minimalist"),
    ("impressionist", "Импрессионизм", "impressionistic piano, debussy style, lush harmonies, flowing arpeggios"),
    ("cinematic", "Кино-оркестр", "cinematic orchestral, epic, strings and brass"),
    ("oldfilm", "Старое кино", "vintage film score, 1950s movie soundtrack, old orchestra, nostalgic"),
    ("ghibli", "Музыка Гибли", "studio ghibli style, whimsical orchestral, piano, strings, nostalgic"),
    ("pastoral", "Пастораль", "pastoral, flute, gentle strings, idyllic countryside"),
    ("electronic", "Электроника", "electronic, synthesizers"),
    ("edm", "EDM", "edm, festival, big drop"),
    ("house", "House", "house, four on the floor, club"),
    ("techno", "Techno", "techno, driving, hypnotic"),
    ("trance", "Trance", "trance, uplifting, arpeggios"),
    ("dnb", "Drum and bass", "drum and bass, fast breakbeats, heavy bass"),
    ("dubstep", "Dubstep", "dubstep, wobble bass"),
    ("synthwave", "Synthwave", "synthwave, retro 80s synths"),
    ("newwave", "New wave", "new wave, 80s, post-punk, synth pop, chorus guitars"),
    ("lofi", "Lo-fi", "lo-fi hip hop, chill, vinyl crackle"),
    ("ambient", "Ambient", "ambient, atmospheric pads, slow"),
    ("country", "Country", "country, acoustic guitar, pedal steel"),
    ("folk", "Folk", "folk, acoustic guitar"),
    ("acoustic", "Акустика", "acoustic, unplugged, guitar"),
    ("reggae", "Reggae", "reggae, offbeat guitar, dub bass"),
    ("latin", "Latin", "latin, percussion, rhythmic"),
    ("bossa", "Bossa nova", "bossa nova, nylon guitar, soft"),
    ("disco", "Disco", "disco, funky bass, strings"),
    ("kpop", "K-pop", "k-pop, polished, dance"),
    ("citypop", "Japanese city pop", "japanese city pop, 80s, funky bass, electric piano, smooth groove, glossy synths"),
    ("chanson", "Русский шансон", "russian chanson, acoustic guitar, storytelling"),
    ("frchanson", "Французский шансон", "french chanson, accordion, parisian cafe"),
    ("romance", "Романс", "russian romance, classical guitar, piano, heartfelt vocals"),
    ("ballad", "Баллада", "ballad, emotional, slow tempo"),
    ("gospel", "Gospel", "gospel, choir, organ"),
    ("gregorian", "Григорианское пение", "gregorian chant, monastic male choir, latin plainchant, cathedral reverb"),
]

# Русские названия жанров с латинской подписью — для поиска («рок» находит Rock)
GENRE_ALIASES: dict[str, str] = {
    "pop": "поп", "rock": "рок", "hardrock": "хард-рок", "metal": "метал", "punk": "панк", "grunge": "гранж",
    "indie": "инди", "hiphop": "хип-хоп", "rap": "рэп", "trap": "трэп", "rnb": "ар-н-би", "soul": "соул",
    "funk": "фанк", "jazz": "джаз", "blues": "блюз", "edm": "электронная танцевальная", "house": "хаус",
    "techno": "техно", "trance": "транс", "dnb": "драм-н-бейс", "dubstep": "дабстеп", "synthwave": "синтвейв", "newwave": "нью-вейв новая волна",
    "lofi": "лоу-фай", "ambient": "эмбиент", "country": "кантри", "folk": "фолк", "reggae": "регги",
    "latin": "латино", "bossa": "босса-нова", "disco": "диско", "kpop": "кей-поп", "citypop": "японский сити-поп", "gospel": "госпел",
}

# Жанры с выверенным описанием: LM его не переписывает (иначе уводит «Советскую эстраду» в блюз, инди и т.п.)
LITERAL_GENRES: frozenset[str] = frozenset({"sovpop"})


def literal_caption(genres: list[str]) -> bool:
    return any(g in LITERAL_GENRES for g in genres)


# Жанры, которые без вокала теряют смысл: их сэмплы поются, сэмплы остальных жанров — инструментальные
VOCAL_GENRES: frozenset[str] = frozenset({
    "pop", "ruspop", "sovpop", "kpop", "hiphop", "rap", "rnb", "soul", "gospel",
    "chanson", "frchanson", "romance", "ballad", "gregorian", "opera", "operetta", "disney",
})

# Жанры, в которых «зашит» язык вокала (код языка ACE); остальные сэмплы жанров поются по-английски
GENRE_LANGUAGE: dict[str, str] = {
    "ruspop": "ru", "sovpop": "ru", "chanson": "ru", "romance": "ru",
    "frchanson": "fr", "latin": "es", "bossa": "pt", "kpop": "ko", "ghibli": "ja", "gregorian": "la", "opera": "it",
}

MOODS: list[tuple[str, str, str]] = [
    ("sad", "Грустное", "sad, melancholic"),
    ("melancholic", "Меланхоличное", "melancholic, wistful, bittersweet"),
    ("happy", "Весёлое", "happy, upbeat"),
    ("energetic", "Энергичное", "energetic, powerful"),
    ("calm", "Спокойное", "calm, relaxing"),
    ("romantic", "Романтичное", "romantic, tender"),
    ("epic", "Эпичное", "epic, grand"),
    ("dramatic", "Драматическое", "dramatic, intense, theatrical"),
    ("dark", "Мрачное", "dark, moody"),
    ("dreamy", "Мечтательное", "dreamy, ethereal"),
    ("nostalgic", "Ностальгическое", "nostalgic, warm"),
    ("atmospheric", "Атмосферное", "atmospheric, spacious"),
    ("mystical", "Мистическое", "mystical, mysterious"),
    ("sublime", "Возвышенное", "sublime, majestic, uplifting"),
    ("ethereal", "Неземное", "ethereal, airy, otherworldly"),
]

# id → (подпись, теги, инструментал)
VOCALS: list[tuple[str, str, str, bool]] = [
    ("auto", "Авто", "", False),
    ("male", "Мужской", "male vocals, male singer", False),
    ("female", "Женский", "female vocals, female singer", False),
    ("child", "Детский", "child vocals, children's voice, young kids singing", False),
    ("choir", "Хор", "choir, choral vocals, group vocals", False),
    ("duet", "Дуэт", "male and female duet vocals", False),
    ("none", "Без вокала", "", True),
]

# Характеристики голоса: группа → (подпись, можно ли выбрать несколько, [(id, подпись, теги, кому подходит)]).
# Слова взяты из описаний, на которых училась Flash (acemusic/data/examples.json): hoarse, raspy, breathy, belted…
# Регистр модель соблюдает слабо (scripts/flash_voice_lab.py, 3 seed): «бас» ~103 Гц, «тенор» ~141 Гц при разбросе между seed
# до ±40 Гц. Формулировки авторов («deep low male vocals») и теги разделов не точнее — слова ниже дали самый ровный результат.
# «Кому подходит» — m, f или пусто (любой голос): мужской бас женским вокалом не споёт.
VOICES: list[tuple[str, str, bool, list[tuple[str, str, str, str]]]] = [
    ("register", "Регистр", False, [
        ("bass", "Бас", "very deep bass voice", "m"),
        ("baritone", "Баритон", "rich low baritone voice", "m"),
        ("tenor", "Тенор", "high tenor voice", "m"),
        ("contralto", "Контральто", "deep low contralto voice", "f"),
        ("mezzo", "Меццо-сопрано", "mezzo-soprano voice", "f"),
        ("soprano", "Сопрано", "high soprano voice", "f"),
    ]),
    ("age", "Возраст", False, [
        ("young", "Молодой", "young youthful voice", ""),
        ("mature", "Зрелый", "mature voice", ""),
        ("old", "Пожилой", "old aged weathered voice", ""),
    ]),
    ("timbre", "Тембр", True, [
        ("hoarse", "Хриплый", "hoarse raspy", ""),
        ("gritty", "С надрывом", "gritty", ""),
        ("smoky", "Прокуренный", "smoky husky", ""),
        ("thin", "Тонкий", "thin light", ""),
        ("deep", "Глубокий", "deep resonant", ""),
        ("warm", "Тёплый", "warm", ""),
        ("clear", "Звонкий", "bright clear", ""),
        ("velvet", "Бархатный", "smooth velvety", ""),
        ("breathy", "С придыханием", "breathy airy", ""),
        ("nasal", "Гнусавый", "nasal", ""),
    ]),
    ("manner", "Манера", True, [
        ("whisper", "Шёпот", "whispered vocals", ""),
        ("soft", "Нежно", "soft gentle intimate singing", ""),
        ("power", "Мощно", "powerful belted vocals", ""),
        ("falsetto", "Фальцет", "falsetto", ""),
        ("soulful", "Душевно", "soulful emotional delivery", ""),
        ("opera", "Оперно", "operatic singing", ""),
        ("rap", "Речитатив", "rhythmic rap delivery", ""),
        ("spoken", "Говорит", "spoken word delivery", ""),
        ("scream", "Крик / гроул", "aggressive screamed and growled vocals", ""),
        ("robot", "Робот / автотюн", "robotic auto-tuned vocals", ""),
    ]),
]
_VOICE_SEX = {"male": "m", "female": "f"}          # у остальных типов вокала подходят любые характеристики
NO_VOICE_TRAITS = frozenset({"none"})              # инструментал: описывать голос незачем


def voice_tags(vocal: str, voice: list[str]) -> str:
    """Характеристики голоса одной фразой: «hoarse raspy, warm, very deep bass voice, whispered vocals».

    Чужое полу и лишнее в группе с одним выбором отбрасывается: противоречия модель решает по-своему.
    """
    if vocal in NO_VOICE_TRAITS:
        return ""
    sex, chosen = _VOICE_SEX.get(vocal, ""), {}
    for group, _, many, items in VOICES:
        fits = [tags for i, _, tags, only in items if i in voice and not (sex and only and only != sex)]
        chosen[group] = fits if many else fits[:1]
    return ", ".join(t for group in ("timbre", "age", "register", "manner") for t in chosen[group])


_GENRE_TAGS = {g[0]: g[2] for g in GENRES}
_MOOD_TAGS = {m[0]: m[2] for m in MOODS}
_VOCAL = {v[0]: v for v in VOCALS}

CAPTION_LIMIT = 500

# ACE-Step: «модель плохо разрешает конфликты» между стилями/настроениями — подсказываем пользователю заранее.
MOOD_CONFLICTS: list[tuple[str, str]] = [
    ("sad", "happy"), ("dark", "happy"), ("calm", "energetic"), ("calm", "epic"),
    ("dreamy", "energetic"), ("sad", "energetic"), ("ethereal", "energetic"),
    ("melancholic", "happy"), ("melancholic", "energetic"), ("dramatic", "calm"),
]
_HEAVY = ["metal", "hardrock", "punk", "grunge", "dnb", "dubstep", "trap", "edm"]
GENRE_CONFLICTS: list[tuple[str, str]] = (
    [("ambient", g) for g in _HEAVY] + [("classical", g) for g in _HEAVY] + [("lofi", g) for g in _HEAVY]
    + [("bossa", g) for g in _HEAVY]
    + [(a, g) for a in ("neoclassical", "impressionist", "ghibli", "pastoral", "romance", "symphonic", "oldfilm", "gregorian", "opera", "operetta", "disney") for g in _HEAVY] + [("acoustic", g) for g in ("dubstep", "edm", "techno", "dnb", "metal")]
    + [("folk", g) for g in ("dubstep", "edm", "dnb", "metal")]
)
MAX_GENRES = 3


def presets_payload() -> dict:
    """Данные для UI."""
    return {
        "genres": [{"id": i, "label": l, "alias": GENRE_ALIASES.get(i, "")} for i, l, _ in GENRES],
        "moods": [{"id": i, "label": l} for i, l, _ in MOODS],
        "vocals": [{"id": i, "label": l, "instrumental": inst} for i, l, _, inst in VOCALS],
        "voices": [{"id": g, "label": label, "many": many,
                    "items": [{"id": i, "label": l, "only": only} for i, l, _, only in items]}
                   for g, label, many, items in VOICES],
        "guide": lyric_guide.payload(),
        "conflicts": {"genres": GENRE_CONFLICTS, "moods": MOOD_CONFLICTS, "max_genres": MAX_GENRES},
    }


def check_conflicts(genres: list[str], moods: list[str]) -> list[str]:
    """Человекочитаемые предупреждения о противоречивых или избыточных тегах."""
    glabel = {i: l for i, l, _ in GENRES}
    mlabel = {i: l for i, l, _ in MOODS}
    out = []
    for a, b in GENRE_CONFLICTS:
        if a in genres and b in genres:
            out.append(f"Жанры «{glabel[a]}» и «{glabel[b]}» плохо сочетаются — модель смешает их в кашу")
    for a, b in MOOD_CONFLICTS:
        if a in moods and b in moods:
            out.append(f"Настроения «{mlabel[a]}» и «{mlabel[b]}» противоречат друг другу")
    if len(genres) > MAX_GENRES:
        out.append(f"Выбрано жанров: {len(genres)} — надёжнее не больше {MAX_GENRES}")
    return out


def is_instrumental(vocal: str) -> bool:
    return bool(_VOCAL.get(vocal, _VOCAL["auto"])[3])


def build_caption(
    genres: list[str],
    moods: list[str],
    vocal: str,
    description_en: str = "",
    negative_genres: list[str] | None = None,
    voice: list[str] | None = None,
    limit: int = CAPTION_LIMIT,
) -> tuple[str, str]:
    """Собирает английский caption и негативный промпт для LM.

    Возвращает (caption, negative_prompt). Жанры, попавшие в негативные, из позитивных
    убираются. negative_prompt = "NO USER INPUT", если негативных жанров нет.
    """
    negatives = [g for g in (negative_genres or []) if g in _GENRE_TAGS]
    positives = [g for g in genres if g in _GENRE_TAGS and g not in negatives]

    parts: list[str] = [_GENRE_TAGS[g] for g in positives]
    parts += [_MOOD_TAGS[m] for m in moods if m in _MOOD_TAGS]
    vocal_tags = _VOCAL.get(vocal, _VOCAL["auto"])[2]
    if vocal_tags:
        parts.append(vocal_tags)
    if traits := voice_tags(vocal, voice or []):
        parts.append(traits)
    if description_en.strip():
        parts.append(description_en.strip())

    caption = ", ".join(parts)
    if len(caption) > limit:
        caption = caption[:limit].rsplit(",", 1)[0]

    if negatives:
        negative = ", ".join(_GENRE_TAGS[g].split(",")[0].strip() for g in negatives)
    else:
        negative = "NO USER INPUT"
    return caption, negative
