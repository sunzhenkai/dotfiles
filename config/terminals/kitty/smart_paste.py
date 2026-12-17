#!/usr/bin/env python3
"""Kitty Smart Paste Kitten.

拦截粘贴快捷键与文件拖拽：
- 剪贴板为普通文本，或未配置对象存储信息时，静默回退到 Kitty 原生粘贴。
- 剪贴板为文件或截图/图片（或拖拽文件进入窗口）时，校验黑名单与体积上限后，
  上传到 OSS/S3（兼容 S3v4 / rclone / ossutil），并将公网直链或 Presigned URL 写入当前窗口。

配置优先级：KITTY_SMART_PASTE_* 环境变量 > ~/.config/kitty/smart_paste.toml > 默认值。
"""

from __future__ import annotations

import argparse
import ctypes
import datetime
import fnmatch
import hashlib
import hmac
import json
import mimetypes
import os
import re
import secrets
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

try:
    import tomllib  # Python 3.11+
except ImportError:  # pragma: no cover - Python < 3.11 fallback
    tomllib = None  # type: ignore[assignment]

try:
    from kittens.tui.handler import result_handler
except ImportError:  # 允许在非 Kitty Python 环境下执行 --worker 与单元测试
    def result_handler(**_kwargs: Any):  # type: ignore[misc]
        def _decorator(func: Any) -> Any:
            return func

        return _decorator


ENV_PREFIX = "KITTY_SMART_PASTE_"
SKIP_FILTER_ENV = "_KITTY_SMART_PASTE_SKIP_FILTER_UNTIL"
SENV_CACHE_ENV = "_KITTY_SMART_PASTE_SENV_CACHE"
DEFAULT_CONFIG_PATH = Path.home() / ".config" / "kitty" / "smart_paste.toml"
DEFAULT_LOG_PATH = Path.home() / ".cache" / "kitty-smart-paste.log"
_SENV_CACHE: dict[str, Any] = {"expires": 0.0, "data": {}}
EXTRA_BIN_DIRS = (
    "/opt/homebrew/bin",
    "/usr/local/bin",
    str(Path.home() / ".local" / "bin"),
    "/Applications/kitty.app/Contents/MacOS",
    str(Path.home() / "Applications" / "kitty.app" / "Contents" / "MacOS"),
)

IMAGE_MIME_EXTENSIONS = (
    ("image/png", ".png"),
    ("image/jpeg", ".jpg"),
    ("image/webp", ".webp"),
    ("image/gif", ".gif"),
)


class SmartPasteConfig:
    """不可变配置对象（避免 @dataclass 在 Kitty exec 加载、未注册 sys.modules 时触发 __dict__ 报错）。"""

    __slots__ = (
        "enabled",
        "backend",
        "endpoint",
        "bucket",
        "region",
        "access_key_id",
        "access_key_secret",
        "session_token",
        "public_base_url",
        "prefix",
        "path_style",
        "presign_expires",
        "max_file_size_mb",
        "blocked_patterns",
        "upload_on_drop",
        "prefer_herdr",
        "local_paste_path",
        "timeout",
        "rclone_remote",
        "ossutil_profile",
        "log_file",
    )

    def __init__(
        self,
        enabled: bool = True,
        backend: str = "s3",
        endpoint: str = "",
        bucket: str = "",
        region: str = "",
        access_key_id: str = "",
        access_key_secret: str = "",
        session_token: str = "",
        public_base_url: str = "",
        prefix: str = "paste",
        path_style: bool = False,
        presign_expires: int = 0,
        max_file_size_mb: float = 100.0,
        blocked_patterns: tuple[str, ...] = (),
        upload_on_drop: bool = True,
        prefer_herdr: bool = True,
        local_paste_path: bool = True,
        timeout: int = 60,
        rclone_remote: str = "",
        ossutil_profile: str = "",
        log_file: str = str(DEFAULT_LOG_PATH),
    ) -> None:
        object.__setattr__(self, "enabled", enabled)
        object.__setattr__(self, "backend", backend)
        object.__setattr__(self, "endpoint", endpoint)
        object.__setattr__(self, "bucket", bucket)
        object.__setattr__(self, "region", region)
        object.__setattr__(self, "access_key_id", access_key_id)
        object.__setattr__(self, "access_key_secret", access_key_secret)
        object.__setattr__(self, "session_token", session_token)
        object.__setattr__(self, "public_base_url", public_base_url)
        object.__setattr__(self, "prefix", prefix)
        object.__setattr__(self, "path_style", path_style)
        object.__setattr__(self, "presign_expires", presign_expires)
        object.__setattr__(self, "max_file_size_mb", max_file_size_mb)
        object.__setattr__(self, "blocked_patterns", blocked_patterns)
        object.__setattr__(self, "upload_on_drop", upload_on_drop)
        object.__setattr__(self, "prefer_herdr", prefer_herdr)
        object.__setattr__(self, "local_paste_path", local_paste_path)
        object.__setattr__(self, "timeout", timeout)
        object.__setattr__(self, "rclone_remote", rclone_remote)
        object.__setattr__(self, "ossutil_profile", ossutil_profile)
        object.__setattr__(self, "log_file", log_file)

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("SmartPasteConfig is immutable")

    def resolved_region(self) -> str:
        if self.region:
            return self.region
        inferred = infer_region_from_endpoint(self.endpoint)
        return inferred or "us-east-1"

    def is_configured(self) -> bool:
        if not self.enabled:
            return False
        backend = self.backend.lower()
        if backend == "s3":
            return bool(
                self.endpoint
                and self.bucket
                and self.access_key_id
                and self.access_key_secret
            )
        if backend == "rclone":
            return bool(self.rclone_remote and self.public_base_url)
        if backend == "ossutil":
            return bool(self.bucket and (self.public_base_url or self.endpoint))
        return False


class ClipboardItem:
    __slots__ = ("path", "is_temp")

    def __init__(self, path: str, is_temp: bool = False) -> None:
        object.__setattr__(self, "path", path)
        object.__setattr__(self, "is_temp", is_temp)

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("ClipboardItem is immutable")

    def to_dict(self) -> dict[str, Any]:
        return {"path": self.path, "is_temp": self.is_temp}


def infer_region_from_endpoint(endpoint: str) -> str:
    """从常见 OSS/S3 Endpoint 推断 region（未显式配置时兜底）。"""
    if not endpoint:
        return ""
    host = urllib.parse.urlparse(normalize_endpoint(endpoint)).hostname or ""
    # 阿里云 OSS: oss-cn-hangzhou.aliyuncs.com / oss-cn-hangzhou-internal.aliyuncs.com
    m = re.match(r"^(oss-[a-z0-9-]+?)(?:-internal)?\.aliyuncs\.com$", host)
    if m:
        return m.group(1)
    # AWS S3: s3.us-east-1.amazonaws.com / s3-us-west-2.amazonaws.com
    m = re.match(r"^s3[.-]([a-z0-9-]+)\.amazonaws\.com(?:\.cn)?$", host)
    if m:
        return m.group(1)
    # Cloudflare R2
    if host.endswith(".r2.cloudflarestorage.com"):
        return "auto"
    return ""


def normalize_endpoint(endpoint: str) -> str:
    ep = endpoint.strip().rstrip("/")
    if ep and "://" not in ep:
        ep = f"https://{ep}"
    return ep


def _parse_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    raw = str(value).strip().lower()
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    return default


def _parse_int(value: Any, default: int) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if value is None:
        return default
    try:
        return int(str(value).strip())
    except ValueError:
        return default


def _parse_float(value: Any, default: float) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if value is None:
        return default
    try:
        return float(str(value).strip())
    except ValueError:
        return default


def _parse_patterns(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, (list, tuple)):
        return tuple(str(item).strip() for item in value if str(item).strip())
    raw = str(value).strip()
    if not raw:
        return ()
    return tuple(part.strip() for part in raw.split(",") if part.strip())


def _parse_simple_toml(text: str) -> dict[str, Any]:
    """Python < 3.11 极简 TOML 解析器，支持字符串/布尔/数字/单行字符串数组。"""
    root: dict[str, Any] = {}
    current = root
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            sec = line[1:-1].strip().strip('"').strip("'")
            current = root.setdefault(sec, {})
            continue
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if not key:
            continue
        if val.startswith("[") and "]" in val:
            inner = val[1 : val.index("]")]
            items = [
                part.strip().strip('"').strip("'")
                for part in inner.split(",")
                if part.strip().strip('"').strip("'")
            ]
            parsed: Any = items
        elif val.startswith('"') or val.startswith("'"):
            quote = val[0]
            end = val.find(quote, 1)
            parsed = val[1:end] if end != -1 else val.strip(quote)
        else:
            val = val.split("#", 1)[0].strip()
            low = val.lower()
            if low == "true":
                parsed = True
            elif low == "false":
                parsed = False
            elif re.fullmatch(r"-?\d+", val):
                parsed = int(val)
            elif re.fullmatch(r"-?\d+\.\d+", val):
                parsed = float(val)
            else:
                parsed = val
        current[key] = parsed
    return root


def _read_toml_file(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    raw = path.read_text(encoding="utf-8")
    if tomllib is not None:
        data = tomllib.loads(raw)
    else:
        data = _parse_simple_toml(raw)
    if not isinstance(data, dict):
        return {}
    merged: dict[str, Any] = {}
    for section in ("smart_paste", "s3", "oss", "rclone", "ossutil"):
        sub = data.get(section)
        if isinstance(sub, dict):
            merged.update(sub)
    for k, v in data.items():
        if not isinstance(v, dict):
            merged[k] = v
    return merged


def _parse_senv_export(output: str) -> dict[str, str]:
    """解析 `senv env export` 输出，仅提取 KITTY_SMART_PASTE_* 键值。"""
    parsed: dict[str, str] = {}
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            tokens = shlex.split(line)
        except ValueError:
            continue
        if not tokens:
            continue
        if tokens[0] == "export":
            tokens = tokens[1:]
        for token in tokens:
            if "=" not in token:
                continue
            key, val = token.split("=", 1)
            if key.startswith(ENV_PREFIX):
                parsed[key] = val
    return parsed


def _senv_cache_file() -> Path:
    cache_home = os.environ.get("XDG_CACHE_HOME", "").strip()
    base = Path(cache_home).expanduser() if cache_home else Path.home() / ".cache"
    return base / "kitty" / f"smart-paste-senv-{os.getpid()}.json"


def _read_senv_disk_cache(now: float) -> tuple[bool, dict[str, str]]:
    path = _senv_cache_file()
    try:
        st = path.lstat()
        if not stat.S_ISREG(st.st_mode) or (stat.S_IMODE(st.st_mode) & 0o077):
            return False, {}
        cached = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(cached, dict) and now < float(cached.get("expires", 0.0)):
            cached_data = cached.get("data")
            if isinstance(cached_data, dict):
                clean = {str(k): str(v) for k, v in cached_data.items()}
                _SENV_CACHE["expires"] = float(cached["expires"])
                _SENV_CACHE["data"] = clean
                return True, dict(clean)
    except Exception:
        pass
    return False, {}


def _write_senv_disk_cache(expires: float, data: dict[str, str]) -> None:
    path = _senv_cache_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(path.parent, 0o700)
        fd, tmp = tempfile.mkstemp(prefix=".smart-paste-senv.", dir=str(path.parent))
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"expires": expires, "data": data}, fh)
            os.replace(tmp, path)
            os.chmod(path, 0o600)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
    except Exception:
        pass


def _load_senv_env(ttl_seconds: float = 60.0) -> dict[str, str]:
    """当 Kitty GUI 主进程未继承 shell 环境变量时，自动从本机 `senv env export` 读取配置（带 0600 私有缓存，不写入 os.environ）。"""
    now = time.time()
    if now < float(_SENV_CACHE.get("expires", 0.0)):
        return dict(_SENV_CACHE.get("data", {}))
    hit, cached = _read_senv_disk_cache(now)
    if hit:
        return cached
    senv_bin = find_executable("senv")
    if not senv_bin:
        expires = now + ttl_seconds
        _SENV_CACHE["expires"] = expires
        _SENV_CACHE["data"] = {}
        _write_senv_disk_cache(expires, {})
        return {}
    try:
        res = subprocess.run([senv_bin, "env", "export"], capture_output=True, text=True, timeout=3)
        data = _parse_senv_export(res.stdout) if res.returncode == 0 else {}
    except Exception:
        data = {}
    expires = now + ttl_seconds
    _SENV_CACHE["expires"] = expires
    _SENV_CACHE["data"] = data
    _write_senv_disk_cache(expires, data)
    return dict(data)


def load_config(
    env: dict[str, str] | None = None,
    config_path: Path | None = None,
    allow_senv: bool = True,
) -> SmartPasteConfig:
    """加载配置：进程环境变量 > 配置文件 > senv env export > 默认值。"""
    explicit_env = env is not None
    environ = dict(env) if env is not None else dict(os.environ)
    cfg_path_raw = environ.get(f"{ENV_PREFIX}CONFIG", "").strip()
    path = config_path or (Path(cfg_path_raw).expanduser() if cfg_path_raw else DEFAULT_CONFIG_PATH)

    file_data: dict[str, Any] = {}
    try:
        file_data = _read_toml_file(path)
    except Exception as exc:
        log_error(f"读取配置文件失败 ({path}): {exc}")

    def _build(proc_env: dict[str, str], senv_env: dict[str, str]) -> SmartPasteConfig:
        def pick_str(key: str, default: str = "") -> str:
            env_key = f"{ENV_PREFIX}{key.upper()}"
            if env_key in proc_env and proc_env[env_key].strip() != "":
                return proc_env[env_key].strip()
            val = file_data.get(key)
            if val is not None and str(val).strip() != "":
                return str(val).strip()
            if env_key in senv_env and senv_env[env_key].strip() != "":
                return senv_env[env_key].strip()
            return default

        def pick_bool(key: str, default: bool) -> bool:
            env_key = f"{ENV_PREFIX}{key.upper()}"
            if env_key in proc_env and proc_env[env_key].strip() != "":
                return _parse_bool(proc_env[env_key], default)
            if key in file_data:
                return _parse_bool(file_data[key], default)
            if env_key in senv_env and senv_env[env_key].strip() != "":
                return _parse_bool(senv_env[env_key], default)
            return default

        def pick_int(key: str, default: int) -> int:
            env_key = f"{ENV_PREFIX}{key.upper()}"
            if env_key in proc_env and proc_env[env_key].strip() != "":
                return _parse_int(proc_env[env_key], default)
            if key in file_data:
                return _parse_int(file_data[key], default)
            if env_key in senv_env and senv_env[env_key].strip() != "":
                return _parse_int(senv_env[env_key], default)
            return default

        def pick_float(key: str, default: float) -> float:
            env_key = f"{ENV_PREFIX}{key.upper()}"
            if env_key in proc_env and proc_env[env_key].strip() != "":
                return _parse_float(proc_env[env_key], default)
            if key in file_data:
                return _parse_float(file_data[key], default)
            if env_key in senv_env and senv_env[env_key].strip() != "":
                return _parse_float(senv_env[env_key], default)
            return default

        def pick_patterns(key: str) -> tuple[str, ...]:
            env_key = f"{ENV_PREFIX}{key.upper()}"
            if env_key in proc_env:
                return _parse_patterns(proc_env[env_key])
            if key in file_data:
                return _parse_patterns(file_data[key])
            if env_key in senv_env:
                return _parse_patterns(senv_env[env_key])
            return ()

        disabled = pick_bool("disable", False) or pick_bool("disabled", False)
        enabled = False if disabled else pick_bool("enabled", True)

        return SmartPasteConfig(
            enabled=enabled,
            backend=pick_str("backend", "s3").lower(),
            endpoint=normalize_endpoint(pick_str("endpoint", "")),
            bucket=pick_str("bucket", ""),
            region=pick_str("region", ""),
            access_key_id=pick_str("access_key_id", ""),
            access_key_secret=pick_str("access_key_secret", ""),
            session_token=pick_str("session_token", ""),
            public_base_url=pick_str("public_base_url", "").rstrip("/"),
            prefix=pick_str("prefix", "paste").strip("/"),
            path_style=pick_bool("path_style", False),
            presign_expires=max(0, pick_int("presign_expires", 0)),
            max_file_size_mb=max(0.0, pick_float("max_file_size_mb", 100.0)),
            blocked_patterns=pick_patterns("blocked_patterns"),
            upload_on_drop=pick_bool("upload_on_drop", True),
            prefer_herdr=pick_bool("prefer_herdr", True),
            local_paste_path=pick_bool("local_paste_path", True),
            timeout=max(5, pick_int("timeout", 60)),
            rclone_remote=pick_str("rclone_remote", "").rstrip("/"),
            ossutil_profile=pick_str("ossutil_profile", ""),
            log_file=str(Path(pick_str("log_file", str(DEFAULT_LOG_PATH))).expanduser()),
        )

    cfg = _build(environ, {})
    if allow_senv and not explicit_env and cfg.enabled and not cfg.is_configured():
        senv_env = _load_senv_env()
        if senv_env:
            cfg = _build(environ, senv_env)
    return cfg


def log_error(message: str, log_file: str | None = None) -> None:
    target = Path(log_file or DEFAULT_LOG_PATH).expanduser()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with target.open("a", encoding="utf-8") as fh:
            fh.write(f"[{ts}] {message}\n")
    except OSError:
        pass


def validate_upload_item(cfg: SmartPasteConfig, local_path: str) -> str | None:
    """校验单个待上传文件，合规返回 None，被拦截返回原因。"""
    if not os.path.isfile(local_path):
        return f"文件不存在或不是普通文件: {local_path}"

    if cfg.blocked_patterns:
        basename_low = os.path.basename(local_path).lower()
        full_low = local_path.lower()
        for pattern in cfg.blocked_patterns:
            pat_low = pattern.lower()
            if fnmatch.fnmatchcase(basename_low, pat_low) or fnmatch.fnmatchcase(full_low, pat_low):
                return f"命中黑名单规则 ({pattern}): {local_path}"

    if cfg.max_file_size_mb > 0:
        max_bytes = int(cfg.max_file_size_mb * 1024 * 1024)
        size = os.path.getsize(local_path)
        if size > max_bytes:
            size_mb = size / (1024 * 1024)
            return f"文件体积 {size_mb:.2f}MB 超过上限 {cfg.max_file_size_mb:g}MB: {local_path}"

    return None


def find_executable(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    for directory in EXTRA_BIN_DIRS:
        candidate = os.path.join(directory, name)
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def parse_uri_list(raw: str) -> list[str]:
    """解析 text/uri-list，返回存在的本地文件路径列表。"""
    paths: list[str] = []
    for line in raw.splitlines():
        entry = line.strip()
        if not entry or entry.startswith("#"):
            continue
        parsed = urllib.parse.urlparse(entry)
        if parsed.scheme != "file":
            continue
        local_path = urllib.parse.unquote(parsed.path)
        if local_path and os.path.isfile(local_path):
            paths.append(local_path)
    return paths


def parse_dropped_file_paths(text: str) -> list[str]:
    """解析拖拽进 Kitty 窗口的文本，仅当全部 token 均为存在的本地绝对文件路径时返回列表。"""
    stripped = text.strip()
    if not stripped or len(stripped) > 65536:
        return []
    # O(1) 快路径：普通文本不以绝对路径、引号、转义符或 file:// 开头时直接跳过
    if stripped[0] not in "/'\"\\" and not stripped.startswith("file://"):
        return []

    # 1. 若每行都是 file:// URI，直接按 URI 列表解析
    lines = [ln.strip() for ln in stripped.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    if lines and all(ln.startswith("file://") for ln in lines):
        paths = parse_uri_list(stripped)
        return paths if len(paths) == len(lines) else []

    # 2. 按 shell token 解析（兼容 Kitty 拖拽自动加引号/反斜杠转义与多文件空格/换行分隔）
    try:
        tokens = shlex.split(stripped)
    except ValueError:
        return []
    if not tokens:
        return []

    resolved: list[str] = []
    for token in tokens:
        candidate = token
        if candidate.startswith("file://"):
            parsed = urllib.parse.urlparse(candidate)
            candidate = urllib.parse.unquote(parsed.path)
        if not os.path.isabs(candidate) or not os.path.isfile(candidate):
            return []
        resolved.append(candidate)
    return resolved


_MACOS_FILE_OR_IMAGE_UTIS = frozenset(
    {
        "public.file-url",
        "NSFilenamesPboardType",
        "public.png",
        "public.tiff",
        "public.jpeg",
        "public.webp",
        "com.compuserve.gif",
        "com.apple.pict",
        "public.image",
    }
)


def _macos_pasteboard_types() -> set[str] | None:
    """macOS 零子进程快检：通过进程内 ObjC runtime 读取 NSPasteboard.generalPasteboard.types。"""
    try:
        ctypes.CDLL("/System/Library/Frameworks/AppKit.framework/AppKit")
        objc = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
    except OSError:
        return None
    try:
        objc_getClass = objc.objc_getClass
        objc_getClass.argtypes = [ctypes.c_char_p]
        objc_getClass.restype = ctypes.c_void_p

        sel_registerName = objc.sel_registerName
        sel_registerName.argtypes = [ctypes.c_char_p]
        sel_registerName.restype = ctypes.c_void_p

        msg_id = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", objc))
        msg_ulong = ctypes.CFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", objc))
        msg_id_ulong = ctypes.CFUNCTYPE(
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong
        )(("objc_msgSend", objc))
        msg_cstr = ctypes.CFUNCTYPE(ctypes.c_char_p, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", objc))

        pb_cls = objc_getClass(b"NSPasteboard")
        if not pb_cls:
            return None
        pb = msg_id(pb_cls, sel_registerName(b"generalPasteboard"))
        if not pb:
            return None
        types_arr = msg_id(pb, sel_registerName(b"types"))
        if not types_arr:
            return set()
        count = msg_ulong(types_arr, sel_registerName(b"count"))
        sel_at = sel_registerName(b"objectAtIndex:")
        sel_utf8 = sel_registerName(b"UTF8String")
        result: set[str] = set()
        for idx in range(count):
            nsstr = msg_id_ulong(types_arr, sel_at, idx)
            if not nsstr:
                continue
            raw = msg_cstr(nsstr, sel_utf8)
            if raw:
                result.add(raw.decode("utf-8", errors="ignore"))
        return result
    except Exception:
        return None


def _macos_types_may_have_file_or_image(types: set[str]) -> bool:
    for uti in types:
        if uti in _MACOS_FILE_OR_IMAGE_UTIS or uti.startswith("public.image") or uti.startswith("image/"):
            return True
    return False


def _detect_macos_jxa() -> tuple[bool, list[ClipboardItem]]:
    """macOS: 单次 JXA (AppKit.NSPasteboard) 同时检测剪贴板文件与图片（PNG/TIFF→PNG），零外部依赖。"""
    tmp_path = os.path.join(tempfile.gettempdir(), f"kitty_paste_{secrets.token_hex(8)}.png")
    jxa = (
        'ObjC.import("AppKit");'
        'const hasObj = (o) => !!(o && !(typeof o.isNil === "function" && o.isNil()));'
        "const pb = $.NSPasteboard.generalPasteboard;"
        'const out = {files: [], image: ""};'
        "const urls = pb.readObjectsForClassesOptions($([$.NSURL]), $({NSPasteboardURLReadingFileURLsOnlyKey: true}));"
        "if (hasObj(urls) && urls.count > 0) {"
        "  for (let i = 0; i < urls.count; i++) {"
        "    const p = ObjC.unwrap(urls.objectAtIndex(i).path);"
        "    if (p) out.files.push(p);"
        "  }"
        "}"
        "if (out.files.length === 0) {"
        '  const target = $.NSProcessInfo.processInfo.environment.objectForKey($("_KITTY_SMART_PASTE_TMP_IMG"));'
        "  if (hasObj(target)) {"
        '    let pngData = pb.dataForType($("public.png"));'
        "    if (!hasObj(pngData)) {"
        '      const tiffData = pb.dataForType($("public.tiff"));'
        "      if (hasObj(tiffData)) {"
        "        const rep = $.NSBitmapImageRep.imageRepWithData(tiffData);"
        "        if (hasObj(rep)) {"
        "          const pngType = $.NSBitmapImageFileTypePNG || $.NSPNGFileType || 4;"
        "          pngData = rep.representationUsingTypeProperties(pngType, $({}));"
        "        }"
        "      }"
        "    }"
        "    if (hasObj(pngData) && pngData.length > 0 && pngData.writeToFileAtomically(target, true)) {"
        "      out.image = ObjC.unwrap(target);"
        "    }"
        "  }"
        "}"
        "JSON.stringify(out);"
    )
    env = dict(os.environ)
    env["_KITTY_SMART_PASTE_TMP_IMG"] = tmp_path
    try:
        res = subprocess.run(
            ["osascript", "-l", "JavaScript", "-e", jxa],
            capture_output=True,
            text=True,
            timeout=5,
            env=env,
        )
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        return False, []

    if res.returncode == 0 and res.stdout.strip():
        try:
            data = json.loads(res.stdout.strip())
            if isinstance(data, dict):
                raw_files = data.get("files")
                if isinstance(raw_files, list):
                    files = [p for p in raw_files if isinstance(p, str) and os.path.isfile(p)]
                    if files:
                        if os.path.exists(tmp_path):
                            try:
                                os.remove(tmp_path)
                            except OSError:
                                pass
                        return True, [ClipboardItem(path=p, is_temp=False) for p in files]
                img_path = data.get("image")
                if isinstance(img_path, str) and img_path and os.path.isfile(img_path) and os.path.getsize(img_path) > 0:
                    return True, [ClipboardItem(path=img_path, is_temp=True)]
                if os.path.exists(tmp_path):
                    try:
                        os.remove(tmp_path)
                    except OSError:
                        pass
                return True, []
        except json.JSONDecodeError:
            pass

    if os.path.exists(tmp_path):
        try:
            os.remove(tmp_path)
        except OSError:
            pass
    return False, []


def _get_clipboard_image_pngpaste() -> str | None:
    """macOS 末级兜底：若已安装 pngpaste 则尝试导出剪贴板图片。"""
    pngpaste = find_executable("pngpaste")
    if not pngpaste:
        return None
    tmp_path = os.path.join(tempfile.gettempdir(), f"kitty_paste_{secrets.token_hex(8)}.png")
    res = subprocess.run([pngpaste, tmp_path], capture_output=True, timeout=5)
    if res.returncode == 0 and os.path.isfile(tmp_path) and os.path.getsize(tmp_path) > 0:
        return tmp_path
    if os.path.exists(tmp_path):
        try:
            os.remove(tmp_path)
        except OSError:
            pass
    return None


def _probe_kitty_clipboard() -> tuple[bool, list[ClipboardItem]]:
    """直接通过 Kitty 内置 GLFW 剪贴板 API 读取文件 URI 或图片（跨平台、零子进程）。"""
    try:
        from kitty.fast_data_types import get_clipboard_mime  # type: ignore[import-not-found]
    except Exception:
        return False, []

    ctype = 0
    try:
        from kitty.clipboard import ClipboardType  # type: ignore[import-not-found]

        ctype = int(ClipboardType.clipboard)
    except Exception:
        ctype = 0

    def read_mime(mime: str) -> bytes:
        chunks: list[bytes] = []

        def _on_data(data: bytes) -> None:
            if data:
                chunks.append(bytes(data))

        try:
            get_clipboard_mime(ctype, mime, _on_data)
        except Exception:
            return b""
        return b"".join(chunks)

    uri_bytes = read_mime("text/uri-list")
    if uri_bytes:
        files = parse_uri_list(uri_bytes.decode("utf-8", errors="ignore"))
        if files:
            return True, [ClipboardItem(path=p, is_temp=False) for p in files]

    for mime, ext in IMAGE_MIME_EXTENSIONS:
        img_bytes = read_mime(mime)
        if img_bytes:
            tmp_path = _write_private_temp_image(img_bytes, ext)
            return True, [ClipboardItem(path=tmp_path, is_temp=True)]
    return True, []


def _write_private_temp_image(data: bytes, ext: str) -> str:
    tmp_path = os.path.join(
        tempfile.gettempdir(), f"kitty_paste_{secrets.token_hex(8)}{ext}"
    )
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
    return tmp_path


def _detect_via_kitty_clipboard() -> list[ClipboardItem]:
    """兼容封装：通过 Kitty 内置 GLFW 剪贴板 API 读取文件 URI 或图片。"""
    _, items = _probe_kitty_clipboard()
    return items


def _detect_linux_wayland() -> tuple[bool, list[ClipboardItem]]:
    wl_paste = find_executable("wl-paste")
    if not wl_paste:
        return False, []
    res = subprocess.run([wl_paste, "--list-types"], capture_output=True, text=True, timeout=1.5)
    if res.returncode != 0:
        return False, []
    types = {line.strip() for line in res.stdout.splitlines() if line.strip()}
    if "text/uri-list" in types:
        uri_res = subprocess.run(
            [wl_paste, "--no-newline", "-t", "text/uri-list"],
            capture_output=True,
            text=True,
            timeout=2,
        )
        if uri_res.returncode == 0:
            files = parse_uri_list(uri_res.stdout)
            if files:
                return True, [ClipboardItem(path=p, is_temp=False) for p in files]
    for mime, ext in IMAGE_MIME_EXTENSIONS:
        if mime in types:
            img_res = subprocess.run([wl_paste, "-t", mime], capture_output=True, timeout=5)
            if img_res.returncode == 0 and img_res.stdout:
                tmp_path = _write_private_temp_image(img_res.stdout, ext)
                return True, [ClipboardItem(path=tmp_path, is_temp=True)]
    return True, []


def _detect_linux_x11() -> tuple[bool, list[ClipboardItem]]:
    xclip = find_executable("xclip")
    if not xclip:
        return False, []
    res = subprocess.run(
        [xclip, "-selection", "clipboard", "-t", "TARGETS", "-o"],
        capture_output=True,
        text=True,
        timeout=1.5,
    )
    if res.returncode != 0:
        return False, []
    types = {line.strip() for line in res.stdout.splitlines() if line.strip()}
    if "text/uri-list" in types:
        uri_res = subprocess.run(
            [xclip, "-selection", "clipboard", "-t", "text/uri-list", "-o"],
            capture_output=True,
            text=True,
            timeout=2,
        )
        if uri_res.returncode == 0:
            files = parse_uri_list(uri_res.stdout)
            if files:
                return True, [ClipboardItem(path=p, is_temp=False) for p in files]
    for mime, ext in IMAGE_MIME_EXTENSIONS:
        if mime in types:
            img_res = subprocess.run(
                [xclip, "-selection", "clipboard", "-t", mime, "-o"],
                capture_output=True,
                timeout=5,
            )
            if img_res.returncode == 0 and img_res.stdout:
                tmp_path = _write_private_temp_image(img_res.stdout, ext)
                return True, [ClipboardItem(path=tmp_path, is_temp=True)]
    return True, []


def detect_clipboard_items(
    platform: str | None = None,
    env: dict[str, str] | None = None,
) -> list[ClipboardItem]:
    """检测剪贴板中的文件或图片，返回待上传条目；纯文本返回空列表。"""
    plat = platform or sys.platform
    environ = env if env is not None else dict(os.environ)
    try:
        if plat == "darwin":
            # 1. 零子进程快检：普通文本时直接返回，不冷启动 osascript
            pb_types = _macos_pasteboard_types()
            if pb_types is not None and not _macos_types_may_have_file_or_image(pb_types):
                return []
            # 2. 优先走零子进程的 Kitty 内置剪贴板 API（命中 PNG/file-URI 立刻返回）
            _kitty_ok, kitty_items = _probe_kitty_clipboard()
            if kitty_items:
                return kitty_items
            # 3. 仅在确认含文件/图片 UTI（如 TIFF 或旧版 Kitty 未映射 file-URL）或快检不可用时调 JXA
            jxa_ok, items = _detect_macos_jxa()
            if items:
                return items
            if jxa_ok:
                return []
            img = _get_clipboard_image_pngpaste()
            if img:
                return [ClipboardItem(path=img, is_temp=True)]
            return []
        if plat.startswith("linux"):
            # 1. Kitty 进程内优先走零子进程的内置剪贴板 API，权威返回不再 fork wl-paste/xclip
            kitty_ok, kitty_items = _probe_kitty_clipboard()
            if kitty_ok:
                return kitty_items
            # 2. 非 Kitty 运行时按 Wayland -> X11 顺序探测，任一主通道成功即终止
            if environ.get("WAYLAND_DISPLAY"):
                wl_ok, items = _detect_linux_wayland()
                if wl_ok:
                    return items
            if environ.get("DISPLAY"):
                _x11_ok, items = _detect_linux_x11()
                return items
            return []
        # 其他系统（如 BSD 等）直接尝试 Kitty 内置剪贴板 API
        return _detect_via_kitty_clipboard()
    except Exception as exc:
        log_error(f"剪贴板检测失败: {exc}")
    return []


def build_object_key(
    local_path: str,
    prefix: str = "paste",
    now: datetime.datetime | None = None,
    token: str | None = None,
) -> str:
    """生成对象键：<prefix>/<YYYYMMDD>/<128-bit URL 安全随机串><ext>。"""
    ext = os.path.splitext(local_path)[1].lower()
    dt = now or datetime.datetime.now(datetime.timezone.utc)
    rand = token or secrets.token_urlsafe(16)
    rel = f"{dt.strftime('%Y%m%d')}/{rand}{ext}"
    clean_prefix = prefix.strip("/")
    return f"{clean_prefix}/{rel}" if clean_prefix else rel


def _hmac_sha256(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _signing_key(secret_key: str, date_stamp: str, region: str) -> bytes:
    k_date = _hmac_sha256(f"AWS4{secret_key}".encode("utf-8"), date_stamp)
    k_region = _hmac_sha256(k_date, region)
    k_service = _hmac_sha256(k_region, "s3")
    return _hmac_sha256(k_service, "aws4_request")


def build_s3_presigned_get_url(
    cfg: SmartPasteConfig,
    object_key: str,
    expires: int | None = None,
    now: datetime.datetime | None = None,
) -> str:
    """使用 S3 SigV4 本地离线签发带过期时间的 Presigned GET URL（适用于私有 Bucket）。"""
    ttl = cfg.presign_expires if expires is None else expires
    if ttl <= 0:
        raise ValueError("presign_expires 必须为正整数")

    clean_key = object_key.lstrip("/")
    quoted_key = urllib.parse.quote(clean_key, safe="/-_.~")

    if cfg.public_base_url:
        parsed_pub = urllib.parse.urlparse(normalize_endpoint(cfg.public_base_url))
        scheme = parsed_pub.scheme or "https"
        host = parsed_pub.netloc
        base_path = parsed_pub.path.rstrip("/")
        canonical_uri = f"{base_path}/{quoted_key}" if base_path else f"/{quoted_key}"
    else:
        parsed_ep = urllib.parse.urlparse(normalize_endpoint(cfg.endpoint))
        scheme = parsed_ep.scheme or "https"
        netloc = parsed_ep.netloc
        if not netloc:
            raise ValueError(f"无效 endpoint: {cfg.endpoint}")
        if cfg.path_style:
            host = netloc
            canonical_uri = f"/{urllib.parse.quote(cfg.bucket, safe='-_.~')}/{quoted_key}"
        else:
            host = f"{cfg.bucket}.{netloc}"
            canonical_uri = f"/{quoted_key}"

    dt = now or datetime.datetime.now(datetime.timezone.utc)
    amz_date = dt.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = dt.strftime("%Y%m%d")
    region = cfg.resolved_region()
    credential_scope = f"{date_stamp}/{region}/s3/aws4_request"

    query_params: list[tuple[str, str]] = [
        ("X-Amz-Algorithm", "AWS4-HMAC-SHA256"),
        ("X-Amz-Credential", f"{cfg.access_key_id}/{credential_scope}"),
        ("X-Amz-Date", amz_date),
        ("X-Amz-Expires", str(ttl)),
        ("X-Amz-SignedHeaders", "host"),
    ]
    if cfg.session_token:
        query_params.append(("X-Amz-Security-Token", cfg.session_token))
    query_params.sort(key=lambda kv: kv[0])

    canonical_query = "&".join(
        f"{urllib.parse.quote(k, safe='-_.~')}={urllib.parse.quote(v, safe='-_.~')}"
        for k, v in query_params
    )
    canonical_request = "\n".join(
        [
            "GET",
            canonical_uri,
            canonical_query,
            f"host:{host}\n",
            "host",
            "UNSIGNED-PAYLOAD",
        ]
    )
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            credential_scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )
    k_signing = _signing_key(cfg.access_key_secret, date_stamp, region)
    signature = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    return f"{scheme}://{host}{canonical_uri}?{canonical_query}&X-Amz-Signature={signature}"


def build_s3_put_request(
    cfg: SmartPasteConfig,
    object_key: str,
    payload: bytes,
    content_type: str = "application/octet-stream",
    now: datetime.datetime | None = None,
) -> tuple[str, dict[str, str], str]:
    """构造 S3 SigV4 PUT 请求，返回 (request_url, headers, result_url)。"""
    parsed = urllib.parse.urlparse(normalize_endpoint(cfg.endpoint))
    scheme = parsed.scheme or "https"
    netloc = parsed.netloc
    if not netloc:
        raise ValueError(f"无效 endpoint: {cfg.endpoint}")

    clean_key = object_key.lstrip("/")
    quoted_key = urllib.parse.quote(clean_key, safe="/-_.~")

    if cfg.path_style:
        host = netloc
        canonical_uri = f"/{urllib.parse.quote(cfg.bucket, safe='-_.~')}/{quoted_key}"
    else:
        host = f"{cfg.bucket}.{netloc}"
        canonical_uri = f"/{quoted_key}"

    request_url = f"{scheme}://{host}{canonical_uri}"
    dt = now or datetime.datetime.now(datetime.timezone.utc)
    if cfg.presign_expires > 0:
        result_url = build_s3_presigned_get_url(cfg, object_key, now=dt)
    elif cfg.public_base_url:
        result_url = f"{cfg.public_base_url.rstrip('/')}/{quoted_key}"
    else:
        result_url = request_url

    amz_date = dt.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = dt.strftime("%Y%m%d")
    region = cfg.resolved_region()
    payload_hash = hashlib.sha256(payload).hexdigest()

    sign_headers: dict[str, str] = {
        "content-type": content_type,
        "host": host,
        "x-amz-content-sha256": payload_hash,
        "x-amz-date": amz_date,
    }
    if cfg.session_token:
        sign_headers["x-amz-security-token"] = cfg.session_token

    sorted_keys = sorted(sign_headers.keys())
    canonical_headers = "".join(f"{k}:{sign_headers[k]}\n" for k in sorted_keys)
    signed_headers = ";".join(sorted_keys)

    canonical_request = "\n".join(
        [
            "PUT",
            canonical_uri,
            "",
            canonical_headers,
            signed_headers,
            payload_hash,
        ]
    )
    credential_scope = f"{date_stamp}/{region}/s3/aws4_request"
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            credential_scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )

    k_signing = _signing_key(cfg.access_key_secret, date_stamp, region)
    signature = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    headers = {
        "Content-Type": content_type,
        "Host": host,
        "X-Amz-Content-Sha256": payload_hash,
        "X-Amz-Date": amz_date,
        "Authorization": (
            f"AWS4-HMAC-SHA256 Credential={cfg.access_key_id}/{credential_scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        ),
    }
    if cfg.session_token:
        headers["X-Amz-Security-Token"] = cfg.session_token

    return request_url, headers, result_url


def _upload_via_s3(cfg: SmartPasteConfig, local_path: str, object_key: str) -> str:
    payload = Path(local_path).read_bytes()
    content_type = mimetypes.guess_type(local_path)[0] or "application/octet-stream"
    request_url, headers, result_url = build_s3_put_request(
        cfg=cfg,
        object_key=object_key,
        payload=payload,
        content_type=content_type,
    )
    req = urllib.request.Request(request_url, data=payload, headers=headers, method="PUT")
    with urllib.request.urlopen(req, timeout=cfg.timeout) as resp:
        if resp.status < 200 or resp.status >= 300:
            raise RuntimeError(f"S3 PUT 返回 HTTP {resp.status}")
    return result_url


def _upload_via_rclone(cfg: SmartPasteConfig, local_path: str, object_key: str) -> str:
    rclone = find_executable("rclone")
    if not rclone:
        raise RuntimeError("未找到 rclone 可执行文件")
    target = f"{cfg.rclone_remote}/{object_key}"
    res = subprocess.run([rclone, "copyto", local_path, target], capture_output=True, text=True, timeout=cfg.timeout)
    if res.returncode != 0:
        raise RuntimeError(f"rclone copyto 失败: {res.stderr.strip()}")
    quoted_key = urllib.parse.quote(object_key.lstrip("/"), safe="/-_.~")
    return f"{cfg.public_base_url.rstrip('/')}/{quoted_key}"


def _upload_via_ossutil(cfg: SmartPasteConfig, local_path: str, object_key: str) -> str:
    ossutil = find_executable("ossutil")
    if not ossutil:
        raise RuntimeError("未找到 ossutil 可执行文件")
    target = f"oss://{cfg.bucket}/{object_key}"
    cmd = [ossutil, "cp", local_path, target]
    if cfg.ossutil_profile:
        cmd.extend(["--profile", cfg.ossutil_profile])
    if cfg.endpoint:
        cmd.extend(["--endpoint", cfg.endpoint])
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=cfg.timeout)
    if res.returncode != 0:
        raise RuntimeError(f"ossutil cp 失败: {res.stderr.strip()}")
    quoted_key = urllib.parse.quote(object_key.lstrip("/"), safe="/-_.~")
    if cfg.public_base_url:
        return f"{cfg.public_base_url.rstrip('/')}/{quoted_key}"
    parsed = urllib.parse.urlparse(normalize_endpoint(cfg.endpoint))
    scheme = parsed.scheme or "https"
    return f"{scheme}://{cfg.bucket}.{parsed.netloc}/{quoted_key}"


def upload_file(cfg: SmartPasteConfig, local_path: str) -> str:
    reason = validate_upload_item(cfg, local_path)
    if reason:
        raise ValueError(reason)
    object_key = build_object_key(local_path, prefix=cfg.prefix)
    backend = cfg.backend.lower()
    if backend == "s3":
        return _upload_via_s3(cfg, local_path, object_key)
    if backend == "rclone":
        return _upload_via_rclone(cfg, local_path, object_key)
    if backend == "ossutil":
        return _upload_via_ossutil(cfg, local_path, object_key)
    raise ValueError(f"不支持的上传后端: {cfg.backend}")


def _cleanup_items(items: list[ClipboardItem]) -> None:
    for item in items:
        if item.is_temp and os.path.exists(item.path):
            try:
                os.remove(item.path)
            except OSError:
                pass


def mark_skip_paste_filter(duration_seconds: float = 2.0) -> None:
    """在 Kitty 主进程中短时标记跳过 paste-actions.py 的拖拽拦截，避免普通文本路径被误上传。"""
    os.environ[SKIP_FILTER_ENV] = str(time.monotonic() + duration_seconds)


def should_skip_paste_filter() -> bool:
    raw = os.environ.get(SKIP_FILTER_ENV, "")
    if not raw:
        return False
    try:
        until = float(raw)
    except ValueError:
        return False
    if time.monotonic() <= until:
        os.environ.pop(SKIP_FILTER_ENV, None)
        return True
    os.environ.pop(SKIP_FILTER_ENV, None)
    return False


def _get_active_kitty_window() -> Any:
    try:
        from kitty.fast_data_types import get_boss  # type: ignore[import-not-found]

        boss = get_boss()
        return getattr(boss, "active_window", None) if boss is not None else None
    except Exception:
        return None


def filter_dropped_paste(text: str) -> str:
    """供 paste-actions.py 调用：远端窗口拖拽本地文件时上传并替换为 URL，本机窗口直接保留原路径。"""
    if should_skip_paste_filter():
        return text

    # 先判断是否为存在的本地绝对路径，普通文本零配置读取、不触发 senv
    paths = parse_dropped_file_paths(text)
    if not paths:
        return text

    cfg = load_config(allow_senv=False)
    if not cfg.enabled or not cfg.upload_on_drop:
        return text

    if cfg.local_paste_path:
        active_win = _get_active_kitty_window()
        if active_win is not None and not _is_remote_session_window(active_win):
            return text

    if not cfg.is_configured():
        cfg = load_config(allow_senv=True)
        if not cfg.enabled or not cfg.upload_on_drop or not cfg.is_configured():
            return text

    for path in paths:
        reason = validate_upload_item(cfg, path)
        if reason:
            log_error(f"拖拽上传已拦截: {reason}", cfg.log_file)
            return text

    try:
        urls = [upload_file(cfg, path) for path in paths]
        return " ".join(urls) if urls else text
    except Exception as exc:
        log_error(f"拖拽上传失败，回退原路径: {exc}", cfg.log_file)
        return text


def _resolve_listen_on(boss: Any = None) -> str:
    if boss is not None:
        listening_on = getattr(boss, "listening_on", "") or ""
        if isinstance(listening_on, str) and listening_on.strip():
            return listening_on.strip()
    listen_on = os.environ.get("KITTY_LISTEN_ON", "").strip()
    if listen_on:
        return listen_on
    try:
        from kitty.fast_data_types import get_options  # type: ignore[import-not-found]

        opt = getattr(get_options(), "listen_on", "") or ""
        if opt and opt != "none":
            return opt.replace("{kitty_pid}", str(os.getpid()))
    except Exception:
        pass
    return ""


def _resolve_python_executable() -> str | None:
    """解析用于启动后台 worker 的 Python 解释器（Kitty 内嵌运行时 sys.executable 可能是 kitty 本体）。"""
    exe = sys.executable or ""
    base = os.path.basename(exe).lower()
    if exe and base.startswith("python") and os.path.isfile(exe):
        return exe
    return find_executable("python3") or find_executable("python")


def _fallback_paste_from_clipboard(boss: Any, window: Any) -> None:
    """触发 Kitty 原生粘贴（paste_from_clipboard 定义在 Boss 上而非 Window 上）。"""
    mark_skip_paste_filter()
    boss_paste = getattr(boss, "paste_from_clipboard", None)
    if callable(boss_paste):
        boss_paste()
        return
    win_paste = getattr(window, "paste_from_clipboard", None)
    if callable(win_paste):
        win_paste()


def _paste_text_to_window(window: Any, text: str) -> None:
    paste_text = getattr(window, "paste_text", None)
    if callable(paste_text):
        paste_text(text)
        return
    window.paste_bytes(text.encode("utf-8"))


_REMOTE_DIRECT_BINS = frozenset(
    {
        "ssh",
        "slogin",
        "autossh",
        "mosh",
        "mosh-client",
        "et",
        "telnet",
        "rlogin",
        "zssh",
        "sshp",
    }
)

_REMOTE_SUBCOMMAND_BINS: dict[str, frozenset[str]] = {
    "kubectl": frozenset({"exec", "attach", "debug"}),
    "oc": frozenset({"exec", "attach", "rsh", "debug"}),
    "docker": frozenset({"exec", "attach", "run"}),
    "podman": frozenset({"exec", "attach", "run"}),
    "nerdctl": frozenset({"exec", "attach", "run"}),
    "tsh": frozenset({"ssh"}),
    "tailscale": frozenset({"ssh"}),
    "vagrant": frozenset({"ssh"}),
    "multipass": frozenset({"shell", "exec"}),
    "orb": frozenset({"shell"}),
    "orbctl": frozenset({"shell"}),
    "lima": frozenset({"shell"}),
    "limactl": frozenset({"shell"}),
    "kitten": frozenset({"ssh"}),
    "kitty": frozenset({"ssh"}),
    "gcloud": frozenset({"ssh"}),
    "aws": frozenset({"start-session"}),
}


def _iter_window_cmdlines(window: Any) -> list[list[str]]:
    child = getattr(window, "child", None)
    fg_procs = getattr(child, "foreground_processes", None)
    if not fg_procs:
        return []
    result: list[list[str]] = []
    for proc in fg_procs:
        cmdline = proc.get("cmdline") if isinstance(proc, dict) else getattr(proc, "cmdline", None)
        if cmdline:
            result.append([str(part) for part in cmdline])
    return result


def _is_herdr_remote_window(window: Any) -> bool:
    """判断当前 Kitty 窗口前台进程是否为 `herdr --remote`。"""
    for cmdline in _iter_window_cmdlines(window):
        exe = os.path.basename(cmdline[0]).lower()
        if exe != "herdr":
            continue
        for arg in cmdline[1:]:
            if arg == "--remote" or arg.startswith("--remote="):
                return True
    return False


def _is_remote_session_window(window: Any) -> bool:
    """判断当前 Kitty 窗口前台是否处于远端会话（SSH / mosh / herdr --remote / 容器 exec 等）。"""
    if _is_herdr_remote_window(window):
        return True
    for cmdline in _iter_window_cmdlines(window):
        exe = os.path.basename(cmdline[0]).lower()
        if exe in _REMOTE_DIRECT_BINS:
            return True
        subcmds = _REMOTE_SUBCOMMAND_BINS.get(exe)
        if subcmds and any(arg in subcmds for arg in cmdline[1:]):
            return True
    return False


def _format_local_paths(paths: list[str]) -> str:
    """格式化本地文件路径用于直接粘贴：安全字符不加多余引号，含空格或特殊字符自动 shell 转义。"""
    return " ".join(shlex.quote(p) for p in paths)


def _prune_old_temp_images(max_age_seconds: float = 86400.0) -> None:
    """顺手清理超过 24 小时的本地粘贴临时图片，避免 /tmp 堆积。"""
    tmp_dir = Path(tempfile.gettempdir())
    cutoff = time.time() - max_age_seconds
    try:
        for entry in tmp_dir.glob("kitty_paste_*"):
            try:
                if entry.is_file() and entry.stat().st_mtime < cutoff:
                    entry.unlink()
            except OSError:
                pass
    except OSError:
        pass


def _send_ctrl_v_to_window(window: Any) -> None:
    """向子进程发送 Ctrl+V（适配普通 PTY 与 Kitty 增强键盘协议 CSI u），触发 herdr remote_image_paste。"""
    screen = getattr(window, "screen", None)
    ext_flags = getattr(screen, "extended_keyboard", 0) or 0
    seq = b"\x1b[118;5u" if (isinstance(ext_flags, int) and (ext_flags & 1)) else b"\x16"
    write_to_child = getattr(window, "write_to_child", None)
    if callable(write_to_child):
        write_to_child(seq)
        return
    window.paste_bytes(seq)


def _send_text_to_window(listen_on: str, window_id: int, text: str) -> bool:
    kitten = find_executable("kitten")
    if kitten:
        cmd = [
            kitten,
            "@",
            "--to",
            listen_on,
            "send-text",
            "--match",
            f"id:{window_id}",
            "--",
            text,
        ]
    else:
        kitty = find_executable("kitty")
        if not kitty:
            return False
        cmd = [
            kitty,
            "@",
            "--to",
            listen_on,
            "send-text",
            "--match",
            f"id:{window_id}",
            "--",
            text,
        ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
    return res.returncode == 0


def _run_worker(window_id: int, listen_on: str, payload_json: str) -> int:
    cfg = load_config()
    raw_items = json.loads(payload_json)
    items = [ClipboardItem(path=entry["path"], is_temp=bool(entry.get("is_temp"))) for entry in raw_items]
    try:
        urls: list[str] = []
        for item in items:
            urls.append(upload_file(cfg, item.path))
        if urls:
            ok = _send_text_to_window(listen_on, window_id, " ".join(urls))
            if not ok:
                log_error(f"回写终端窗口失败 (window={window_id}, to={listen_on})", cfg.log_file)
                return 1
        return 0
    except Exception as exc:
        log_error(f"后台上传失败: {exc}", cfg.log_file)
        return 1
    finally:
        _cleanup_items(items)


def main(args: list[str]) -> None:
    pass


@result_handler(no_ui=True)
def handle_result(args: list[str], answer: str, target_window_id: int, boss: Any) -> None:
    w = boss.window_id_map.get(target_window_id)
    if w is None:
        return

    # 强制原生粘贴模式（如 map cmd+shift+v kitten smart_paste.py --raw）
    if "--raw" in args:
        _fallback_paste_from_clipboard(boss, w)
        return

    cfg = load_config(allow_senv=False)
    if not cfg.enabled:
        _fallback_paste_from_clipboard(boss, w)
        return

    items = detect_clipboard_items()
    if not items:
        _fallback_paste_from_clipboard(boss, w)
        return

    herdr_remote = cfg.prefer_herdr and _is_herdr_remote_window(w)
    is_local_window = cfg.local_paste_path and not _is_remote_session_window(w)

    # 1. 前台为 herdr --remote：转发 Ctrl+V 走 herdr 内置远端通道
    if herdr_remote:
        _cleanup_items(items)
        _send_ctrl_v_to_window(w)
        return

    # 2. 本机窗口：直接粘贴本地文件路径（剪贴板图片保留在临时路径，不上传远端）
    if is_local_window:
        if any(item.is_temp for item in items):
            _prune_old_temp_images()
        _paste_text_to_window(w, _format_local_paths([item.path for item in items]))
        return

    # 3. 远端非 herdr 窗口：按需从 senv 补齐上传配置；未配置时静默回退原生粘贴
    if not cfg.is_configured():
        cfg = load_config(allow_senv=True)
        if not cfg.enabled or not cfg.is_configured():
            _cleanup_items(items)
            _fallback_paste_from_clipboard(boss, w)
            return

    # 启动上传前先过黑名单与体积上限校验，任一不合规直接回退原生粘贴
    for item in items:
        reason = validate_upload_item(cfg, item.path)
        if reason:
            log_error(f"粘贴上传已拦截: {reason}", cfg.log_file)
            _cleanup_items(items)
            _fallback_paste_from_clipboard(boss, w)
            return

    listen_on = _resolve_listen_on(boss)
    python_exe = _resolve_python_executable()
    if listen_on and python_exe and (find_executable("kitten") or find_executable("kitty")):
        payload = json.dumps([item.to_dict() for item in items])
        try:
            subprocess.Popen(
                [
                    python_exe,
                    os.path.abspath(__file__),
                    "--worker",
                    "--window-id",
                    str(target_window_id),
                    "--listen-on",
                    listen_on,
                    "--items",
                    payload,
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return
        except Exception as exc:
            log_error(f"启动后台上传进程失败，回退同步上传: {exc}", cfg.log_file)

    try:
        urls = [upload_file(cfg, item.path) for item in items]
        if urls:
            _paste_text_to_window(w, " ".join(urls))
            return
    except Exception as exc:
        log_error(f"同步上传失败，回退原生粘贴: {exc}", cfg.log_file)
    finally:
        _cleanup_items(items)

    _fallback_paste_from_clipboard(boss, w)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Kitty Smart Paste background worker")
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--window-id", type=int, required=False)
    parser.add_argument("--listen-on", type=str, default="")
    parser.add_argument("--items", type=str, default="[]")
    ns = parser.parse_args()
    if ns.worker and ns.window_id is not None:
        raise SystemExit(_run_worker(ns.window_id, ns.listen_on, ns.items))
