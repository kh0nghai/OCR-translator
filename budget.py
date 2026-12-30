"""Trần sử dụng máy: app chạy cùng game nên trung bình không được dùng quá một phần nhỏ CPU và GPU."""
from __future__ import annotations

import os
import time

# mức -> (phần CPU của cả máy, phần thời gian GPU); None = không giới hạn
LEVELS = {"light": (0.04, 0.10), "balanced": (0.08, 0.20), "fast": (None, None)}


class Budget:
    """Sau mỗi lần làm việc thì nghỉ bù cho phần đã dùng.

    Lúc yên tĩnh thì tích được một ít "vốn", nên khung chữ vừa hiện ra vẫn được đọc ngay; chỉ khi cảnh động
    liên tục mới phải giãn nhịp."""
    SAVINGS = 2.0   # giây: vốn tối đa tích được
    MAX_WAIT = 1.5  # giây: nghỉ tối đa mỗi lần, để bản dịch không bị cũ quá

    def __init__(self, clock=time.monotonic, cpu=time.process_time, cores: int | None = None):
        self.clock, self.cpu, self.cores = clock, cpu, cores or os.cpu_count() or 1
        self.last: tuple[float, float, float] | None = None
        self.debt = [0.0, 0.0]  # số giây còn phải nghỉ vì CPU, vì GPU
        self.share: tuple[float, float] | None = None  # (phần CPU cả máy, phần GPU) vài giây vừa rồi
        self._mark: tuple[float, float, float] | None = None

    def pause(self, level: str, gpu_used: float) -> float:
        """Số giây cần nghỉ. `gpu_used`: tổng thời gian GPU đã dùng từ đầu."""
        now, cpu = self.clock(), self.cpu()
        last, self.last = self.last, (now, cpu, gpu_used)
        if last is None or gpu_used < last[2]:  # lần đầu, hoặc vừa đổi bộ đọc
            self._mark = self.last
            return 0.0
        since = now - self._mark[0]
        if since >= 3:
            self.share = (cpu - self._mark[1]) / self.cores / since, (gpu_used - self._mark[2]) / since
            self._mark = self.last
        elapsed, used = now - last[0], ((cpu - last[1]) / self.cores, gpu_used - last[2])
        for i, limit in enumerate(LEVELS[level]):
            debt = self.debt[i] + used[i] / limit - elapsed if limit else 0.0
            self.debt[i] = min(max(debt, -self.SAVINGS), self.MAX_WAIT)
        return max(0.0, *self.debt)
