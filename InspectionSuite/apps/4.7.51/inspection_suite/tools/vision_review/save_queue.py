"""Dedicated FIFO worker: detached samples only; GUI owns live state."""
from concurrent.futures import ThreadPoolExecutor
from PySide6.QtCore import QObject, Signal
from .core import move_sample_images

class SaveQueue(QObject):
    completed = Signal(int, object, str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="image-save")

    def submit(self, idx, sample, image_dir, result):
        def work():
            message = ""
            try:
                move_sample_images(sample, image_dir, result)
            except Exception as exc:
                message = str(exc)
            self.completed.emit(idx, sample, result, message)
        return self._executor.submit(work)

    def shutdown(self):
        self._executor.shutdown(wait=True)
