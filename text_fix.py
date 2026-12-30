"""Sửa lỗi OCR vặt trên chữ tiếng Anh trước khi dịch (font viết tay, font pixel...).

Chỉ sửa khi có bằng chứng từ từ điển, để không đụng vào tên riêng và thuật ngữ game:
- từ bị chẻ đôi:         "dupli cation" -> "duplication"
- chữ đầu đọc sai:       "V-esearch"    -> "Research"
- từ IN HOA lạc lõng:    "Grappling HOOK" -> "Grappling Hook"
- số 1 đọc thành i/I/l:  "i more"       -> "1 more"
"""
from __future__ import annotations

import re
import string
from functools import lru_cache

COMMON = 1000  # tần suất tối thiểu để dám thay chữ đầu của một từ lạ
_BAD_INITIAL = re.compile(r"^([A-Za-z]|[A-Z]{2})?-?([a-z]{5,})$")
_LOOKALIKES = (("d", "cl"), ("cl", "d"), ("m", "rn"), ("rn", "m"))


@lru_cache(maxsize=1)
def _frequencies():
    try:
        from spellchecker import SpellChecker
    except ImportError:  # chưa cài pyspellchecker -> bỏ qua bước sửa, app vẫn chạy
        return None
    return SpellChecker(language="en").word_frequency


def _freq(word: str) -> int:
    return _frequencies()[word.lower()]


def is_english_word(text: str) -> bool:
    return _frequencies() is not None and _freq(text) > 0


def has_english_word(text: str) -> bool:
    """Có ít nhất một từ thật (≥ 3 chữ cái). Chưa cài từ điển thì coi như có."""
    return _frequencies() is None or any(_freq(w) for w in re.findall(r"[A-Za-z]{3,}", text))


def _core(text: str) -> str:
    return text.strip(string.punctuation + "“”‘’…")


def _is_split_word(left, right) -> bool:
    (a, ax, aw), (b, bx, bw) = left, right
    if not (a.isalpha() and _core(b).isalpha() and b[0].islower()):
        return False
    known_a, known_b = _freq(a) > 0, _freq(_core(b)) > 0
    if known_a and known_b:
        return False
    if _freq(a + _core(b)) > 0:
        return True
    # cả hai mảnh đều vô nghĩa và khe giữa hẹp hơn hẳn một khoảng trắng
    char_width = (aw + bw) / (len(a) + len(b))
    return not known_a and not known_b and bx - (ax + aw) < 0.5 * char_width


def _join_three(words: list[tuple[str, float, float]]) -> list[tuple[str, float, float]]:
    """"M ateri al" -> "Material": ba mảnh ghép lại thành từ có thật, mảnh giữa thì vô nghĩa."""
    out, i = [], 0
    while i < len(words):
        three = words[i:i + 3]
        text = "".join(w[0] for w in three)
        if (len(three) == 3 and text.isalpha() and three[1][0].islower() and three[2][0].islower()
                and not _freq(three[1][0]) and _freq(text)):
            out.append((text, three[0][1], three[2][1] + three[2][2] - three[0][1]))
            i += 3
        else:
            out.append(words[i])
            i += 1
    return out


def _fix_initial(text: str, starts_line: bool) -> str:
    m = _BAD_INITIAL.match(text)
    if not m or _freq(text) or _freq(m[2]):
        return text
    found = [c for c in string.ascii_lowercase if _freq(c + m[2]) >= COMMON]
    if len(found) != 1:
        return text
    capital = starts_line or text[0].isupper()
    return (found[0].upper() if capital else found[0]) + m[2]


def _fix_lookalike(text: str) -> str:
    """Cặp chữ dễ lẫn: "dimbed" -> "climbed"."""
    if len(text) < 5 or not text.isalpha() or _freq(text):
        return text
    found = {text[:m.start()] + good + text[m.end():]
             for bad, good in _LOOKALIKES for m in re.finditer(bad, text)}
    found = [w for w in found if _freq(w) >= COMMON]
    return found[0] if len(found) == 1 else text


def fix_words(words: list[tuple[str, float, float]]) -> str:
    """words: [(chữ, x, bề rộng)] của một dòng, từ trái sang phải. Trả về dòng chữ đã sửa."""
    if _frequencies() is None:
        return " ".join(w[0] for w in words)

    joined: list[tuple[str, float, float]] = []
    for w in _join_three(words):
        if joined and _is_split_word(joined[-1], w):
            a, ax, _ = joined[-1]
            joined[-1] = (a + w[0], ax, w[1] + w[2] - ax)
        else:
            joined.append(w)

    texts = [_fix_lookalike(_fix_initial(w[0], i == 0)) for i, w in enumerate(joined)]
    mixed_case = any(len(t) >= 3 and t.isalpha() and not t.isupper() for t in texts)
    for i, t in enumerate(texts):
        if mixed_case and len(t) >= 4 and t.isalpha() and t.isupper() and _freq(t):
            texts[i] = t.capitalize()
        elif t in ("i", "I", "l") and texts[i + 1: i + 2] == ["more"]:
            texts[i] = "1"
    return " ".join(texts)


_SMALL_WORDS = frozenset("a i an am as at be by do go he if in is it me my no of on or so to up us we".split())


def _split_glued(token: str) -> str:
    """"beforethe" -> "before the", "Ioversleptagain" -> "I overslept again". Chỉ tách khi từ gốc không có
    trong từ điển và mọi mảnh đều là từ thông dụng."""
    word = token.lower()
    if len(token) < (7 if token[0] == "I" else 8) or not token.isalpha() or not token[1:].islower() or _freq(word):
        return token
    best: list[tuple[int, list[int]] | None] = [(0, [])] + [None] * len(word)  # (số mảnh, chỗ cắt)
    for end in range(1, len(word) + 1):
        for start in range(max(0, end - 14), end):
            piece = word[start:end]
            ok = piece in _SMALL_WORDS if len(piece) <= 2 else _freq(piece) >= (1 if len(piece) >= 7 else 5 * COMMON)
            if best[start] is not None and ok:
                cand = (best[start][0] + 1, best[start][1] + [end])
                if best[end] is None or cand[0] < best[end][0]:
                    best[end] = cand
    found = best[-1]
    if found is None or found[0] > 6:
        return token
    cuts = found[1]
    # tên riêng ghép (Thunderlord, Spellbreaker) viết hoa đầu: chỉ tách khi mảnh đầu là "I"
    if token[0].isupper() and cuts[0] != 1:
        return token
    return " ".join(token[a:b] for a, b in zip([0] + cuts, cuts))


def fix_text(text: str) -> str:
    """Sửa lỗi vặt của một dòng khi không biết khe giữa các từ (bộ đọc GPU)."""
    # chữ O/l lẫn trong con số
    text = re.sub(r"(?<![A-Za-z0-9])[1lI][oO]{1,3}(?![A-Za-z0-9])",
                  lambda m: "1" + "0" * (len(m[0]) - 1), text)
    text = re.sub(r"(?<=\d)[oO](?=[\doO%]|\b)", "0", text)
    text = re.sub(r"(?<![\w'’])(?:Il|lI|ll|1l|l1|I1|1I)(?!\w)", "11", text)  # "Il summon" -> "11 summon"
    text = re.sub(r"\bUl\b", "UI", text)
    text = re.sub(r"(?<![\w'])l(?=\s+[a-z])", "I", text)
    if _frequencies() is None:
        return text
    words = []
    # "MaybeIshouldjust": chữ I viết hoa kẹt giữa một từ lạ
    text = " ".join(re.sub(r"(?<=[a-z]{2})I(?=[a-z]{2})", " I ", w) if not _freq(_core(w) or w) else w
                    for w in text.split(" "))
    for w in text.split(" "):
        core = _core(w)
        words.append(w.replace(core, _split_glued(core), 1) if core else w)
    return fix_words([(w, 0.0, 9.0 * len(w)) for w in " ".join(words).split(" ")])
