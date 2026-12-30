"""Dịch offline chạy trên CPU qua CTranslate2 (int8). Có 2 mô hình, tự chọn theo cặp ngôn ngữ:

- QuickMT en→vi (~200 MB, RAM ~250 MB, ~70 ms/câu). Giấy phép CC-BY-4.0.
  Chuyên Anh→Việt: nhanh hơn NLLB ~10 lần và dịch tốt hơn với câu kiểu game/giao diện.
- Meta NLLB-200 600M (~650 MB, RAM ~700 MB, ~700 ms/câu). Giấy phép CC-BY-NC-4.0 (phi thương mại).
  Dùng cho các cặp còn lại (Nhật/Trung/Hàn/... → Việt).

Mô hình tải 1 lần từ Hugging Face vào thư mục models/, sau đó không cần mạng.
"""
from __future__ import annotations

import gc
import os
import re
import threading
import time
from pathlib import Path

# Không dùng Intel MKL: bản dịch giống hệt, tốc độ như nhau nhưng commit RAM giảm
# ~3 lần, và gỡ mô hình thì trả lại RAM sạch sẽ. Phải đặt trước khi import ctranslate2.
os.environ.setdefault("CT2_USE_MKL", "0")
# Dịch xong thì luồng phụ ngủ ngay. Mặc định chúng quay không thêm 0,2 s sau mỗi câu, đốt trọn mấy nhân CPU.
os.environ.setdefault("KMP_BLOCKTIME", "0")

MODELS_DIR = Path(__file__).resolve().parent / "models"
_SENT_SPLIT = re.compile(r"(?<=[.!?。！？])\s+|(?<=[。！？])")


class OfflineModel:
    """Phần chung: tải, nạp, gỡ khỏi RAM, tách câu và dịch theo batch."""
    name = ""
    repo = ""
    dirname = ""
    files: list[str] = []
    size_mb = 0
    threads = 1  # thêm luồng nhanh hơn chút ít nhưng tốn CPU gấp mấy lần, giành với game

    def __init__(self):
        self._translator = None
        self._lock = threading.RLock()  # load() được gọi lồng trong translate()
        self.last_used = 0.0

    # ---- quản lý mô hình
    @property
    def dir(self) -> Path:
        return MODELS_DIR / self.dirname

    def ready(self) -> bool:
        return all((self.dir / f).exists() for f in self.files)

    def download(self) -> None:
        from huggingface_hub import hf_hub_download

        self.dir.mkdir(parents=True, exist_ok=True)
        for f in self.files:
            hf_hub_download(self.repo, f, local_dir=self.dir)

    @property
    def loaded(self) -> bool:
        return self._translator is not None

    def load(self) -> None:
        with self._lock:
            if self._translator is not None:
                return
            if not self.ready():
                raise RuntimeError(f"Chưa tải mô hình {self.name} (bấm 'Tải mô hình' trong app)")
            import ctranslate2

            self._load_tokenizers()
            self._translator = ctranslate2.Translator(
                str(self.dir), device="cpu", compute_type="int8",
                intra_threads=self.threads,
            )
            self.last_used = time.time()

    def unload(self) -> None:
        """Gỡ mô hình khỏi RAM. Lần dịch sau sẽ tự nạp lại."""
        with self._lock:
            if self._translator is None:
                return
            self._translator.unload_model()
            self._translator = None
            self._unload_tokenizers()
        gc.collect()

    def idle_seconds(self) -> float:
        return time.time() - self.last_used

    # ---- phần riêng từng mô hình
    def supports(self, sl: str, tl: str) -> bool:
        raise NotImplementedError

    def _load_tokenizers(self) -> None:
        raise NotImplementedError

    def _unload_tokenizers(self) -> None:
        raise NotImplementedError

    def _encode(self, sentence: str, sl: str) -> list[str]:
        raise NotImplementedError

    def _target_prefix(self, tl: str) -> list[str] | None:
        return None

    def _decode(self, tokens: list[str], tl: str) -> str:
        raise NotImplementedError

    def _postprocess(self, out: str, src: str) -> str:
        return out

    # ---- dịch
    def translate(self, texts: list[str], sl: str, tl: str) -> list[str]:
        # Dịch từng câu tốt hơn cả đoạn dài -> tách câu, dịch chung 1 batch rồi ghép lại
        sentences, owner = [], []
        for i, t in enumerate(texts):
            for s in (p.strip() for p in _SENT_SPLIT.split(t)):
                if s:
                    sentences.append(s)
                    owner.append(i)
        out = [""] * len(texts)
        if not sentences:
            return out

        # Giữ khoá suốt lần dịch để luồng gỡ mô hình không gỡ giữa chừng.
        with self._lock:
            self.last_used = time.time()
            self.load()
            batch = [self._encode(s, sl) for s in sentences]
            prefix = self._target_prefix(tl)
            results = self._translator.translate_batch(
                batch, target_prefix=[prefix] * len(batch) if prefix else None,
                beam_size=2, max_decoding_length=256, max_batch_size=16,
            )
            for i, s, r in zip(owner, sentences, results):
                piece = self._postprocess(self._decode(r.hypotheses[0], tl).strip(), s)
                out[i] = f"{out[i]} {piece}".strip()
            self.last_used = time.time()
        return out


class QuickMtEnVi(OfflineModel):
    name = "QuickMT"
    repo = "value-productions/quickmt-en-vi-int8"
    dirname = "quickmt-en-vi-int8"
    files = ["config.json", "source_vocabulary.json", "target_vocabulary.json",
             "src.spm.model", "tgt.spm.model", "model.bin"]
    size_mb = 200

    def supports(self, sl: str, tl: str) -> bool:
        return sl == "en" and tl == "vi"

    def _load_tokenizers(self) -> None:
        import sentencepiece as spm

        self._sp_src = spm.SentencePieceProcessor(model_file=str(self.dir / "src.spm.model"))
        self._sp_tgt = spm.SentencePieceProcessor(model_file=str(self.dir / "tgt.spm.model"))

    def _unload_tokenizers(self) -> None:
        self._sp_src = self._sp_tgt = None

    def _encode(self, sentence: str, sl: str) -> list[str]:
        return self._sp_src.encode(sentence, out_type=str)

    def _decode(self, tokens: list[str], tl: str) -> str:
        return self._sp_tgt.decode(tokens)

    def _postprocess(self, out: str, src: str) -> str:
        return clean_short_output(out, src)


class Nllb600M(OfflineModel):
    name = "NLLB"
    repo = "JustFrederik/nllb-200-distilled-600M-ct2-int8"
    dirname = "nllb-200-600M-int8"
    files = ["config.json", "shared_vocabulary.txt", "sentencepiece.bpe.model", "model.bin"]
    size_mb = 650
    threads = 2  # mô hình lớn, một luồng thì chờ lâu quá

    CODES = {
        "en": "eng_Latn", "vi": "vie_Latn", "ja": "jpn_Jpan", "ko": "kor_Hang",
        "zh-CN": "zho_Hans", "zh-TW": "zho_Hant", "fr": "fra_Latn", "de": "deu_Latn",
        "es": "spa_Latn", "ru": "rus_Cyrl", "th": "tha_Thai", "it": "ita_Latn",
        "pt": "por_Latn", "id": "ind_Latn", "ar": "arb_Arab", "hi": "hin_Deva",
    }

    def supports(self, sl: str, tl: str) -> bool:
        return sl in self.CODES and tl in self.CODES

    def _load_tokenizers(self) -> None:
        import sentencepiece as spm

        self._sp = spm.SentencePieceProcessor(model_file=str(self.dir / "sentencepiece.bpe.model"))

    def _unload_tokenizers(self) -> None:
        self._sp = None

    def _encode(self, sentence: str, sl: str) -> list[str]:
        return [self.CODES[sl]] + self._sp.encode(sentence, out_type=str) + ["</s>"]

    def _target_prefix(self, tl: str) -> list[str]:
        return [self.CODES[tl]]

    def _decode(self, tokens: list[str], tl: str) -> str:
        return self._sp.decode([t for t in tokens if t != self.CODES[tl]])


def clean_short_output(out: str, src: str) -> str:
    """Sửa lỗi hay gặp của mô hình nhỏ với từ/cụm từ ngắn (vd nút bấm trong game):
    "Settings" -> "Cài đặt Cài đặt"  => "Cài đặt"
    "Options"  -> "Tùy chọn Options" => "Tùy chọn"
    """
    s = src.strip()
    if not s or len(s.split()) > 3:
        return out
    rest = " ".join(re.sub(rf"(?<!\w){re.escape(s)}(?!\w)", " ", out, flags=re.IGNORECASE).split())
    if rest:  # còn bản dịch thật -> bỏ phần tiếng Anh chép lại; không thì cả câu là tên riêng
        out = rest
    words = out.split()
    low = [w.lower() for w in words]
    for size in range(1, len(words) // 2 + 1):
        if len(words) % size == 0 and low == low[:size] * (len(words) // size):
            return " ".join(words[:size])
    return out


class OfflineRouter:
    """Chọn mô hình offline phù hợp với cặp ngôn ngữ (ưu tiên QuickMT cho Anh→Việt)."""
    name = "Offline"
    min_gap = 0.0

    def __init__(self):
        self.models: list[OfflineModel] = [QuickMtEnVi(), Nllb600M()]
        self.last_model = ""

    def best(self, sl: str, tl: str) -> OfflineModel | None:
        """Mô hình tốt nhất cho cặp này (có thể chưa tải)."""
        return next((m for m in self.models if m.supports(sl, tl)), None)

    def pick(self, sl: str, tl: str) -> OfflineModel | None:
        """Mô hình đã tải sẵn dùng được cho cặp này."""
        return next((m for m in self.models if m.supports(sl, tl) and m.ready()), None)

    def available(self, sl: str, tl: str) -> bool:
        return self.pick(sl, tl) is not None

    @property
    def display_name(self) -> str:
        return f"Offline ({self.last_model})" if self.last_model else "Offline"

    def translate(self, texts: list[str], sl: str, tl: str) -> list[str]:
        m = self.pick(sl, tl)
        if m is None:
            best = self.best(sl, tl)
            if best is None:
                raise RuntimeError(f"Chưa có mô hình offline cho {sl}→{tl}")
            raise RuntimeError(f"Chưa tải mô hình {best.name} (bấm 'Tải mô hình' trong app)")
        self.last_model = m.name
        return m.translate(texts, sl, tl)

    def loaded_models(self) -> list[OfflineModel]:
        return [m for m in self.models if m.loaded]
