"""Dịch miễn phí, không cần API key.

- Chế độ "offline": chỉ dùng mô hình chạy trên máy (QuickMT/NLLB, xem offline_translator.py).

- Ưu tiên Google Translate (endpoint miễn phí, chất lượng tốt nhất).
- Google trả 429 (gọi quá nhiều) -> tạm nghỉ Google một lúc (tăng dần) và chuyển sang
  mô hình offline nếu đã tải, nếu chưa thì MyMemory.
- Giãn nhịp gọi + cache lưu ra đĩa để hạn chế số request.
"""
from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from offline_translator import OfflineRouter, clean_short_output

_DIGITS = re.compile(r"\d+")
CACHE_PATH = Path(__file__).resolve().with_name("translation_cache.json")


class RateLimited(Exception):
    pass


class GoogleProvider:
    name = "Google"
    URL = "https://translate.googleapis.com/translate_a/single"
    min_gap = 1.0  # giây tối thiểu giữa 2 request

    def translate(self, texts: list[str], sl: str, tl: str) -> list[str]:
        joined = self._request("\n".join(t.replace("\n", " ") for t in texts), tl)
        parts = [p.strip() for p in joined.split("\n")]
        if len(parts) != len(texts):  # Google gộp/tách dòng khác đi -> dịch lẻ từng đoạn
            parts = [self._request(t, tl).strip() for t in texts]
        return parts

    def _request(self, text: str, tl: str) -> str:
        query = urllib.parse.urlencode({"client": "gtx", "sl": "auto", "tl": tl, "dt": "t"})
        req = urllib.request.Request(
            f"{self.URL}?{query}",
            data=urllib.parse.urlencode({"q": text}).encode(),
            headers={"User-Agent": "Mozilla/5.0",
                     "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8"},
        )
        data = json.loads(_open(req))
        return "".join(seg[0] for seg in (data[0] or []) if seg and seg[0])


class MyMemoryProvider:
    """API công khai của MyMemory: ~5.000 ký tự/ngày (50.000 nếu điền email trong config)."""
    name = "MyMemory"
    URL = "https://api.mymemory.translated.net/get"
    min_gap = 0.3

    def __init__(self, email: str = ""):
        self.email = email

    def translate(self, texts: list[str], sl: str, tl: str) -> list[str]:
        return [" ".join(self._request(c, sl, tl) for c in _chunks(t)) for t in texts]

    def _request(self, text: str, sl: str, tl: str) -> str:
        params = {"q": text, "langpair": f"{sl}|{tl}"}
        if self.email:
            params["de"] = self.email
        req = urllib.request.Request(f"{self.URL}?{urllib.parse.urlencode(params)}",
                                     headers={"User-Agent": "LiveTranslateOCR/1.0"})
        data = json.loads(_open(req))
        if data.get("quotaFinished") or data.get("responseStatus") == 429:
            raise RateLimited("MyMemory đã hết lượt miễn phí hôm nay")
        if data.get("responseStatus") not in (200, "200"):
            raise RuntimeError(f"MyMemory: {data.get('responseDetails')}")
        return data["responseData"]["translatedText"]


def _open(req: urllib.request.Request) -> str:
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            return resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        if e.code == 429:
            raise RateLimited(f"HTTP 429 (gọi quá nhiều)") from None
        raise


def _chunks(text: str, limit: int = 450) -> list[str]:
    """MyMemory giới hạn ~500 byte/request -> cắt theo câu."""
    if len(text.encode()) <= limit:
        return [text]
    out, cur = [], ""
    for sent in re.split(r"(?<=[.!?。！？])\s+", text):
        if cur and len((cur + " " + sent).encode()) > limit:
            out.append(cur)
            cur = sent
        else:
            cur = f"{cur} {sent}".strip()
    if cur:
        out.append(cur)
    return out


# Mã ngôn ngữ OCR của Windows -> mã ngôn ngữ cho dịch vụ dịch
def source_code(ocr_tag: str) -> str:
    tag = ocr_tag.lower()
    if tag.startswith("zh"):
        return "zh-TW" if ("hant" in tag or tag.endswith(("tw", "hk"))) else "zh-CN"
    return tag.split("-")[0]


class Translator:
    def __init__(self, mymemory_email: str = "", engine: str = "online"):
        self.google = GoogleProvider()
        self.mymemory = MyMemoryProvider(mymemory_email)
        self.offline = OfflineRouter()
        self.engine = engine
        names = [self.google.name, self.mymemory.name, self.offline.name]
        self.cooldown_until = {n: 0.0 for n in names}
        self.strikes = {n: 0 for n in names}
        self.last_call = {n: 0.0 for n in names}
        self.last_provider = ""
        self.fallback_name = ""
        self.lock = threading.Lock()
        self.cache: dict[str, str] = {}
        self.templates: dict[str, tuple[list[str], str]] = {}
        self._drafts: dict[tuple, str] = {}  # bản dịch tạm của chữ có thể còn đang chạy ra
        self._dirty, self._saved_at = 0, time.monotonic()
        try:
            saved = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
            # làm sạch bản dịch lặp từ do bản cũ lưu lại ("gas gas gas ...")
            self.cache = {k: clean_short_output(v, k.split("\t", 1)[-1]) for k, v in saved.items()}
        except (OSError, ValueError):
            pass

    # Cache: bản dịch online dùng chung; bản dịch offline gắn tên mô hình, để đổi sang
    # mô hình tốt hơn thì không bị dùng lại bản dịch cũ của mô hình kia.
    @staticmethod
    def _key(text: str, tl: str, tag: str = "") -> str:
        return f"{tag}{tl}	{' '.join(text.split())}"

    def _keys(self, text: str, sl: str, tl: str) -> list[str]:
        keys = [self._key(text, tl)]
        m = self.offline.pick(sl, tl)
        if m:
            keys.append(self._key(text, tl, f"{m.name}:"))
        return keys

    def _lookup(self, text: str, sl: str, tl: str) -> str | None:
        for k in self._keys(text, sl, tl):
            if k in self.cache:
                return self.cache[k]
        return self._from_template(text, tl)

    # ---- Dịch theo khuôn số: câu chỉ khác nhau ở con số ("absorb 75 damage" / "absorb 100 damage",
    # "FPS 60 ping 46ms" / "FPS 61 ping 47ms") dùng lại bản dịch đã có rồi thay số mới vào,
    # không tốn thêm lượt dịch.
    @staticmethod
    def _template_key(text: str, tl: str) -> str:
        return f"{tl}	" + _DIGITS.sub("#", " ".join(text.lower().split()))

    def _remember_template(self, text: str, tl: str, translation: str) -> None:
        nums = _DIGITS.findall(text)
        if nums:
            self.templates[self._template_key(text, tl)] = (nums, translation)

    def _from_template(self, text: str, tl: str) -> str | None:
        nums = _DIGITS.findall(text)
        entry = self.templates.get(self._template_key(text, tl)) if nums else None
        if not entry:
            return None
        old_nums, translation = entry
        out, pos = [], 0
        for old, new in zip(old_nums, nums):
            m = re.compile(rf"(?<!\d){re.escape(old)}(?!\d)").search(translation, pos)
            if not m:
                return None  # bản dịch không giữ nguyên con số -> không thay được
            out += [translation[pos:m.start()], new]
            pos = m.end()
        return "".join(out) + translation[pos:]

    def providers(self, sl: str, tl: str) -> list:
        if self.engine == "offline":
            return [self.offline]
        fallback = self.offline if self.offline.available(sl, tl) else self.mymemory
        return [self.google, fallback]

    def is_cached(self, text: str, sl: str, tl: str) -> bool:
        return self._lookup(text, sl, tl) is not None

    def status(self) -> str:
        """Mô tả ngắn: đang dùng dịch vụ nào, Google còn nghỉ bao lâu."""
        wait = self.cooldown_until["Google"] - time.time()
        if wait > 0 and self.engine == "online":
            return f"Google tạm khoá, thử lại sau {int(wait)}s • đang dùng {self.fallback_name}"
        return self.last_provider

    def draft(self, texts: list[str], sl: str, tl: str) -> list[str]:
        """Dịch tạm bằng mô hình offline. Không lưu vào cache, nhưng nhớ lại để khỏi dịch câu đó lần nữa."""
        with self.lock:
            todo = [t for t in dict.fromkeys(texts) if (t, sl, tl) not in self._drafts]
            if todo:
                for t, r in zip(todo, self.offline.translate(todo, sl, tl)):
                    self._drafts[t, sl, tl] = r
            out = [self._drafts[t, sl, tl] for t in texts]
            self._drafts = dict(list(self._drafts.items())[-200:])
            return out

    def translate_many(self, texts: list[str], sl: str, tl: str) -> list[str]:
        with self.lock:
            todo = [t for t in dict.fromkeys(texts) if self._lookup(t, sl, tl) is None]
            if todo:
                result, provider = self._translate(todo, sl, tl)
                tag = f"{self.offline.last_model}:" if provider is self.offline else ""
                for t, r in zip(todo, result):
                    self.cache[self._key(t, tl, tag)] = r
                    self._remember_template(t, tl, r)
                self._dirty += len(todo)
                if self._dirty >= 10 and time.monotonic() - self._saved_at > 60:
                    self.save()
            else:
                self.last_provider = "cache"
            return [self._lookup(t, sl, tl) or t for t in texts]

    def _translate(self, texts: list[str], sl: str, tl: str):
        errors = []
        for p in self.providers(sl, tl):
            if time.time() < self.cooldown_until[p.name]:
                continue
            gap = p.min_gap - (time.time() - self.last_call[p.name])
            if gap > 0:
                time.sleep(gap)
            self.last_call[p.name] = time.time()
            try:
                if p is self.offline:  # câu vừa dịch tạm xong thì dùng luôn
                    new = [t for t in texts if (t, sl, tl) not in self._drafts]
                    done = dict(zip(new, p.translate(new, sl, tl))) if new else {}
                    out = [done[t] if t in done else self._drafts[t, sl, tl] for t in texts]
                else:
                    out = p.translate(texts, sl, tl)
                self.strikes[p.name] = 0
                self.last_provider = getattr(p, "display_name", p.name)
                if p is not self.google:
                    self.fallback_name = self.last_provider
                return out, p
            except RateLimited as e:
                # nghỉ tăng dần: 1, 2, 4, 8... phút (tối đa 30 phút)
                self.strikes[p.name] += 1
                self.cooldown_until[p.name] = time.time() + min(60 * 2 ** (self.strikes[p.name] - 1), 1800)
                errors.append(f"{p.name}: {e}")
            except Exception as e:  # mạng chập chờn... -> thử dịch vụ kế tiếp
                errors.append(f"{p.name}: {e}")
        if not errors:
            wait = int(min(self.cooldown_until.values()) - time.time())
            raise RateLimited(f"Tất cả dịch vụ đang bị giới hạn, thử lại sau {max(wait, 1)}s")
        raise RuntimeError(" | ".join(errors))

    def save(self) -> None:
        if len(self.cache) > 20000:  # giữ file cache gọn
            self.cache = dict(list(self.cache.items())[-10000:])
        try:
            CACHE_PATH.write_text(json.dumps(self.cache, ensure_ascii=False), encoding="utf-8")
            self._dirty, self._saved_at = 0, time.monotonic()
        except OSError:
            pass
