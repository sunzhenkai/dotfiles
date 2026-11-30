"""Kitty paste_actions filter hook: 拖拽文件入窗时自动上传 OSS/S3 并替换为 URL。

由 kitty.conf 中的 `paste_actions ...,filter` 自动加载。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_SMART_PASTE_FILE = Path(__file__).resolve().with_name("smart_paste.py")
_MOD_NAME = "_kitty_smart_paste_hook"


def _load_smart_paste():
    existing = sys.modules.get(_MOD_NAME)
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location(_MOD_NAME, _SMART_PASTE_FILE)
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[_MOD_NAME] = mod
    spec.loader.exec_module(mod)
    return mod


def filter_paste(text: str) -> str:
    mod = _load_smart_paste()
    if mod is None:
        return text
    return mod.filter_dropped_paste(text)
