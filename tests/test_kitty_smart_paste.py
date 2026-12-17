"""Unit tests for Kitty smart_paste kitten, paste-actions hook, and dotfiles integration."""

from __future__ import annotations

import datetime
import hashlib
import importlib.util
import json
import sys
import urllib.parse
from pathlib import Path
from unittest import mock

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
KITTY_DIR = REPO_ROOT / "config" / "terminals" / "kitty"
SMART_PASTE_PATH = KITTY_DIR / "smart_paste.py"
PASTE_ACTIONS_PATH = KITTY_DIR / "paste-actions.py"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


sp = _load_module("kitty_smart_paste", SMART_PASTE_PATH)


class _FakeWindow:
    def __init__(
        self,
        foreground_processes: list[dict[str, object]] | None = None,
        extended_keyboard: int = 0,
    ) -> None:
        self.pasted_text: list[str] = []
        self.pasted_bytes: list[bytes] = []
        self.written_to_child: list[bytes] = []
        self.child = mock.Mock(foreground_processes=foreground_processes or [])
        self.screen = mock.Mock(extended_keyboard=extended_keyboard)

    def paste_text(self, text: str) -> None:
        self.pasted_text.append(text)

    def paste_bytes(self, data: bytes) -> None:
        self.pasted_bytes.append(data)

    def write_to_child(self, data: bytes) -> None:
        self.written_to_child.append(data)


class _FakeBoss:
    def __init__(self, windows: dict[int, _FakeWindow], listening_on: str = "") -> None:
        self.window_id_map = windows
        self.listening_on = listening_on
        self.pasted_clipboard = 0

    def paste_from_clipboard(self) -> None:
        self.pasted_clipboard += 1


def test_load_config_defaults_and_precedence(tmp_path: Path) -> None:
    cfg_file = tmp_path / "smart_paste.toml"
    cfg_file.write_text(
        "\n".join(
            [
                "enabled = true",
                'backend = "s3"',
                'endpoint = "https://oss-cn-hangzhou.aliyuncs.com"',
                'bucket = "file-bucket"',
                'access_key_id = "file-ak"',
                'access_key_secret = "file-sk"',
                'prefix = "from-file"',
                "path_style = false",
                "presign_expires = 3600",
                "max_file_size_mb = 50",
                'blocked_patterns = [".env*", "*.pem"]',
                "upload_on_drop = true",
                "timeout = 30",
            ]
        ),
        encoding="utf-8",
    )

    cfg_from_file = sp.load_config(env={"KITTY_SMART_PASTE_CONFIG": str(cfg_file)})
    assert cfg_from_file.presign_expires == 3600
    assert cfg_from_file.max_file_size_mb == 50.0
    assert cfg_from_file.blocked_patterns == (".env*", "*.pem")
    assert cfg_from_file.upload_on_drop is True

    env = {
        "KITTY_SMART_PASTE_CONFIG": str(cfg_file),
        "KITTY_SMART_PASTE_BUCKET": "env-bucket",
        "KITTY_SMART_PASTE_PATH_STYLE": "true",
        "KITTY_SMART_PASTE_PRESIGN_EXPIRES": "86400",
        "KITTY_SMART_PASTE_MAX_FILE_SIZE_MB": "200",
        "KITTY_SMART_PASTE_BLOCKED_PATTERNS": "*.key, id_rsa*",
        "KITTY_SMART_PASTE_UPLOAD_ON_DROP": "false",
        "KITTY_SMART_PASTE_TIMEOUT": "90",
        "KITTY_SMART_PASTE_PUBLIC_BASE_URL": "https://cdn.example.com/",
    }
    cfg = sp.load_config(env=env)
    assert cfg.bucket == "env-bucket"
    assert cfg.path_style is True
    assert cfg.presign_expires == 86400
    assert cfg.max_file_size_mb == 200.0
    assert cfg.blocked_patterns == ("*.key", "id_rsa*")
    assert cfg.upload_on_drop is False
    assert cfg.timeout == 90
    assert cfg.public_base_url == "https://cdn.example.com"
    assert cfg.resolved_region() == "oss-cn-hangzhou"
    assert cfg.is_configured() is True


def test_defaults_have_no_blacklist_and_100mb_limit(tmp_path: Path) -> None:
    cfg = sp.load_config(env={"KITTY_SMART_PASTE_CONFIG": str(tmp_path / "missing.toml")})
    assert cfg.blocked_patterns == ()
    assert cfg.max_file_size_mb == 100.0
    assert cfg.presign_expires == 0
    assert cfg.upload_on_drop is True
    assert cfg.is_configured() is False


def test_simple_toml_fallback_parser() -> None:
    parsed = sp._parse_simple_toml(
        """
        # comment
        enabled = true
        timeout = 45
        max_file_size_mb = 128.5
        blocked_patterns = [".env*", "*.pem"]
        [s3]
        bucket = "demo-bucket"
        path_style = false # inline comment
        """
    )
    assert parsed["enabled"] is True
    assert parsed["timeout"] == 45
    assert parsed["max_file_size_mb"] == 128.5
    assert parsed["blocked_patterns"] == [".env*", "*.pem"]
    assert parsed["s3"]["bucket"] == "demo-bucket"
    assert parsed["s3"]["path_style"] is False


@pytest.mark.parametrize(
    ("endpoint", "expected"),
    [
        ("https://oss-cn-shanghai.aliyuncs.com", "oss-cn-shanghai"),
        ("https://oss-cn-beijing-internal.aliyuncs.com", "oss-cn-beijing"),
        ("https://s3.ap-southeast-1.amazonaws.com", "ap-southeast-1"),
        ("https://abc123.r2.cloudflarestorage.com", "auto"),
        ("https://minio.local:9000", ""),
    ],
)
def test_infer_region_from_endpoint(endpoint: str, expected: str) -> None:
    assert sp.infer_region_from_endpoint(endpoint) == expected


def test_build_object_key_uses_128bit_random_token() -> None:
    now = datetime.datetime(2026, 11, 30, tzinfo=datetime.timezone.utc)
    k1 = sp.build_object_key("/tmp/a.PNG", prefix="paste", now=now)
    k2 = sp.build_object_key("/tmp/a.PNG", prefix="paste", now=now)
    assert k1 != k2
    assert k1.startswith("paste/20261130/")
    assert k1.endswith(".png")
    token_part = k1.split("/")[-1].removesuffix(".png")
    # secrets.token_urlsafe(16) -> 22 chars (128 bits)
    assert len(token_part) >= 22


def test_build_s3_put_and_presigned_get_url() -> None:
    now = datetime.datetime(2026, 11, 30, 12, 0, 0, tzinfo=datetime.timezone.utc)
    payload = b"hello kitty"
    payload_hash = hashlib.sha256(payload).hexdigest()

    cfg_presign = sp.SmartPasteConfig(
        endpoint="https://oss-cn-hangzhou.aliyuncs.com",
        bucket="my-bucket",
        access_key_id="AKIDEXAMPLE",
        access_key_secret="SECRETKEYEXAMPLE",
        session_token="TOKEN123",
        presign_expires=86400,
    )
    req_url, headers, result_url = sp.build_s3_put_request(
        cfg_presign, "paste/20261130/abc.png", payload, "image/png", now=now
    )
    assert req_url == "https://my-bucket.oss-cn-hangzhou.aliyuncs.com/paste/20261130/abc.png"
    assert headers["X-Amz-Content-Sha256"] == payload_hash
    assert headers["X-Amz-Security-Token"] == "TOKEN123"

    parsed = urllib.parse.urlparse(result_url)
    qs = urllib.parse.parse_qs(parsed.query)
    assert parsed.scheme == "https"
    assert parsed.netloc == "my-bucket.oss-cn-hangzhou.aliyuncs.com"
    assert parsed.path == "/paste/20261130/abc.png"
    assert qs["X-Amz-Algorithm"] == ["AWS4-HMAC-SHA256"]
    assert qs["X-Amz-Credential"] == ["AKIDEXAMPLE/20261130/oss-cn-hangzhou/s3/aws4_request"]
    assert qs["X-Amz-Date"] == ["20261130T120000Z"]
    assert qs["X-Amz-Expires"] == ["86400"]
    assert qs["X-Amz-SignedHeaders"] == ["host"]
    assert qs["X-Amz-Security-Token"] == ["TOKEN123"]
    assert len(qs["X-Amz-Signature"][0]) == 64

    # 自定义 public_base_url 下的 Presigned URL
    cfg_pub_presign = sp.SmartPasteConfig(
        endpoint="https://oss-cn-hangzhou.aliyuncs.com",
        bucket="my-bucket",
        access_key_id="AKIDEXAMPLE",
        access_key_secret="SECRETKEYEXAMPLE",
        public_base_url="https://files.example.com",
        presign_expires=3600,
    )
    pub_signed = sp.build_s3_presigned_get_url(cfg_pub_presign, "paste/20261130/a.png", now=now)
    assert pub_signed.startswith("https://files.example.com/paste/20261130/a.png?")


def test_validate_upload_item_blacklist_and_size_limit(tmp_path: Path) -> None:
    env_file = tmp_path / ".env.local"
    env_file.write_bytes(b"SECRET=1")
    big_file = tmp_path / "big.bin"
    big_file.write_bytes(b"x" * 2048)

    # 默认无黑名单，.env.local 放行
    cfg_default = sp.SmartPasteConfig()
    assert sp.validate_upload_item(cfg_default, str(env_file)) is None

    # 配置黑名单后拦截
    cfg_blocked = sp.SmartPasteConfig(blocked_patterns=(".env*", "*.pem"))
    reason = sp.validate_upload_item(cfg_blocked, str(env_file))
    assert reason is not None and "黑名单" in reason

    # 体积上限拦截（设为 0.001 MB ≈ 1048 bytes）
    cfg_size = sp.SmartPasteConfig(max_file_size_mb=0.001)
    size_reason = sp.validate_upload_item(cfg_size, str(big_file))
    assert size_reason is not None and "超过上限" in size_reason

    # max_file_size_mb=0 表示不限制
    cfg_unlimited = sp.SmartPasteConfig(max_file_size_mb=0)
    assert sp.validate_upload_item(cfg_unlimited, str(big_file)) is None


def test_parse_dropped_file_paths(tmp_path: Path) -> None:
    f1 = tmp_path / "hello world.png"
    f2 = tmp_path / "report.pdf"
    f1.write_bytes(b"png")
    f2.write_bytes(b"pdf")

    assert sp.parse_dropped_file_paths(f"'{f1}' '{f2}'") == [str(f1), str(f2)]
    assert sp.parse_dropped_file_paths(f"file://{str(f1).replace(' ', '%20')}\nfile://{f2}") == [
        str(f1),
        str(f2),
    ]
    # 混合普通命令文本不应被误判为拖拽文件
    assert sp.parse_dropped_file_paths(f"cat '{f1}'") == []
    assert sp.parse_dropped_file_paths("relative/path.txt") == []


def test_filter_dropped_paste_uploads_and_respects_skip_and_guards(tmp_path: Path) -> None:
    f1 = tmp_path / "shot.png"
    f1.write_bytes(b"png")
    secret = tmp_path / ".env"
    secret.write_bytes(b"a=1")
    cfg = sp.SmartPasteConfig(
        endpoint="https://oss-cn-hangzhou.aliyuncs.com",
        bucket="b",
        access_key_id="ak",
        access_key_secret="sk",
        blocked_patterns=(".env*",),
        log_file=str(tmp_path / "smart_paste.log"),
    )

    with (
        mock.patch.object(sp, "load_config", return_value=cfg),
        mock.patch.object(sp, "upload_file", return_value="https://cdn.example.com/paste/shot.png"),
    ):
        assert sp.filter_dropped_paste(f"'{f1}'") == "https://cdn.example.com/paste/shot.png"
        # 命中黑名单原样返回路径
        assert sp.filter_dropped_paste(f"'{secret}'") == f"'{secret}'"
        # 标记跳过后（如普通文本粘贴路径或 --raw），原样返回不上传
        sp.mark_skip_paste_filter(2.0)
        assert sp.filter_dropped_paste(f"'{f1}'") == f"'{f1}'"


def test_handle_result_raw_and_blacklist_fallback(tmp_path: Path) -> None:
    win = _FakeWindow()
    boss = _FakeBoss({7: win})
    sp.handle_result(["smart_paste.py", "--raw"], "", 7, boss)
    assert boss.pasted_clipboard == 1
    assert sp.should_skip_paste_filter() is True

    secret = tmp_path / "id_rsa"
    secret.write_bytes(b"key")
    cfg = sp.SmartPasteConfig(
        endpoint="https://oss-cn-hangzhou.aliyuncs.com",
        bucket="b",
        access_key_id="ak",
        access_key_secret="sk",
        blocked_patterns=("id_rsa*",),
        log_file=str(tmp_path / "smart_paste.log"),
    )
    win2 = _FakeWindow(foreground_processes=[{"pid": 1, "cmdline": ["ssh", "dev"]}])
    boss2 = _FakeBoss({8: win2})
    with (
        mock.patch.object(sp, "load_config", return_value=cfg),
        mock.patch.object(sp, "detect_clipboard_items", return_value=[sp.ClipboardItem(str(secret), False)]),
    ):
        sp.handle_result([], "", 8, boss2)
    assert boss2.pasted_clipboard == 1
    assert win2.pasted_text == []
    assert win2.pasted_bytes == []
    assert sp.should_skip_paste_filter() is True


def test_exec_without_sys_modules_registration() -> None:
    """模拟 Kitty 加载自定义 kitten（exec 未注册到 sys.modules），回归 NoneType.__dict__ 报错。"""
    source = SMART_PASTE_PATH.read_text(encoding="utf-8")
    ns: dict[str, object] = {
        "__name__": "__kitty_unregistered_smart_paste__",
        "__file__": str(SMART_PASTE_PATH),
    }
    assert ns["__name__"] not in sys.modules
    exec(compile(source, str(SMART_PASTE_PATH), "exec"), ns)

    cfg_cls = ns["SmartPasteConfig"]
    item_cls = ns["ClipboardItem"]
    cfg = cfg_cls()  # type: ignore[operator]
    item = item_cls("/tmp/demo.png", True)  # type: ignore[operator]
    assert cfg.backend == "s3"
    assert item.to_dict() == {"path": "/tmp/demo.png", "is_temp": True}

    win = _FakeWindow()
    boss = _FakeBoss({1: win})
    ns["handle_result"](["smart_paste.py", "--raw"], "", 1, boss)  # type: ignore[operator]
    assert boss.pasted_clipboard == 1
    assert ns["should_skip_paste_filter"]() is True  # type: ignore[operator]


def test_resolve_python_and_listen_on_and_sync_paste_text(tmp_path: Path) -> None:
    with (
        mock.patch.object(sp.sys, "executable", "/Applications/kitty.app/Contents/MacOS/kitty"),
        mock.patch.object(sp, "find_executable", side_effect=lambda name: "/usr/bin/python3" if name == "python3" else None),
    ):
        assert sp._resolve_python_executable() == "/usr/bin/python3"

    boss = _FakeBoss({}, listening_on="unix:/tmp/kitty-999")
    assert sp._resolve_listen_on(boss) == "unix:/tmp/kitty-999"

    img = tmp_path / "pic.png"
    img.write_bytes(b"png")
    cfg = sp.SmartPasteConfig(
        endpoint="https://oss-cn-hangzhou.aliyuncs.com",
        bucket="b",
        access_key_id="ak",
        access_key_secret="sk",
        log_file=str(tmp_path / "smart_paste.log"),
    )
    win = _FakeWindow(foreground_processes=[{"pid": 1, "cmdline": ["ssh", "dev"]}])
    boss2 = _FakeBoss({9: win})
    with (
        mock.patch.object(sp, "load_config", return_value=cfg),
        mock.patch.object(sp, "detect_clipboard_items", return_value=[sp.ClipboardItem(str(img), False)]),
        mock.patch.object(sp, "_resolve_listen_on", return_value=""),
        mock.patch.object(sp, "upload_file", return_value="https://cdn.example.com/pic.png"),
    ):
        sp.handle_result([], "", 9, boss2)
    assert win.pasted_text == ["https://cdn.example.com/pic.png"]
    assert boss2.pasted_clipboard == 0


def test_detect_macos_jxa_and_fallbacks(tmp_path: Path) -> None:
    # 1. JXA 返回截图临时文件
    def _fake_run_image(cmd, **kwargs):
        target = kwargs["env"]["_KITTY_SMART_PASTE_TMP_IMG"]
        Path(target).write_bytes(b"\x89PNG\r\n\x1a\nfake")
        return mock.Mock(returncode=0, stdout=json.dumps({"files": [], "image": target}))

    with mock.patch.object(sp.subprocess, "run", side_effect=_fake_run_image):
        ok, items = sp._detect_macos_jxa()
    assert ok is True
    assert len(items) == 1 and items[0].is_temp is True and Path(items[0].path).is_file()
    Path(items[0].path).unlink()

    # 2. macOS 纯文本快检：不触发 Kitty MIME 查询、JXA 或 pngpaste
    with (
        mock.patch.object(sp, "_macos_pasteboard_types", return_value={"public.utf8-plain-text"}),
        mock.patch.object(sp, "_probe_kitty_clipboard") as kitty_mock,
        mock.patch.object(sp, "_detect_macos_jxa") as jxa_mock,
        mock.patch.object(sp, "_get_clipboard_image_pngpaste") as pngpaste_mock,
    ):
        assert sp.detect_clipboard_items(platform="darwin") == []
    kitty_mock.assert_not_called()
    jxa_mock.assert_not_called()
    pngpaste_mock.assert_not_called()

    # 3. macOS 含图片 UTI 且 Kitty 内置 API 命中时，直接返回不触发 JXA
    fallback_item = sp.ClipboardItem(str(tmp_path / "kitty.png"), True)
    with (
        mock.patch.object(sp, "_macos_pasteboard_types", return_value={"public.png"}),
        mock.patch.object(sp, "_probe_kitty_clipboard", return_value=(True, [fallback_item])),
        mock.patch.object(sp, "_detect_macos_jxa") as jxa_mock2,
    ):
        assert sp.detect_clipboard_items(platform="darwin") == [fallback_item]
    jxa_mock2.assert_not_called()

    # 4. macOS 含 TIFF（Kitty API 未命中）时回退 JXA；JXA 成功返回空时不触发 pngpaste
    with (
        mock.patch.object(sp, "_macos_pasteboard_types", return_value={"public.tiff"}),
        mock.patch.object(sp, "_probe_kitty_clipboard", return_value=(True, [])),
        mock.patch.object(sp, "_detect_macos_jxa", return_value=(True, [])),
        mock.patch.object(sp, "_get_clipboard_image_pngpaste") as pngpaste_mock2,
    ):
        assert sp.detect_clipboard_items(platform="darwin") == []
    pngpaste_mock2.assert_not_called()

    # 5. Linux：Kitty 内置 API 可用时直接权威返回（不 fork wl-paste / xclip）
    with (
        mock.patch.object(sp, "_probe_kitty_clipboard", return_value=(True, [])),
        mock.patch.object(sp, "_detect_linux_wayland") as wl_mock,
        mock.patch.object(sp, "_detect_linux_x11") as x11_mock,
    ):
        assert sp.detect_clipboard_items(platform="linux", env={"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0"}) == []
    wl_mock.assert_not_called()
    x11_mock.assert_not_called()

    # 6. Linux：非 Kitty 环境下 Wayland 权威返回纯文本时，不再回退 xclip
    with (
        mock.patch.object(sp, "_probe_kitty_clipboard", return_value=(False, [])),
        mock.patch.object(sp, "_detect_linux_wayland", return_value=(True, [])),
        mock.patch.object(sp, "_detect_linux_x11") as x11_mock2,
    ):
        assert sp.detect_clipboard_items(platform="linux", env={"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0"}) == []
    x11_mock2.assert_not_called()

    # 7. 其他系统（如 BSD）直接走 Kitty 内置剪贴板 API
    with mock.patch.object(sp, "_detect_via_kitty_clipboard", return_value=[fallback_item]):
        assert sp.detect_clipboard_items(platform="freebsd14", env={}) == [fallback_item]


def test_detect_via_kitty_clipboard_reads_png_and_uri_list(tmp_path: Path) -> None:
    import types

    real_file = tmp_path / "doc.pdf"
    real_file.write_bytes(b"%PDF")

    def _make_fake_kitty_modules(payloads: dict[str, bytes]):
        kitty_pkg = types.ModuleType("kitty")
        fdt = types.ModuleType("kitty.fast_data_types")

        def get_clipboard_mime(ctype, mime, cb):
            data = payloads.get(mime)
            if data:
                cb(data)

        fdt.get_clipboard_mime = get_clipboard_mime  # type: ignore[attr-defined]
        cb_mod = types.ModuleType("kitty.clipboard")
        cb_mod.ClipboardType = mock.Mock(clipboard=0)  # type: ignore[attr-defined]
        return {"kitty": kitty_pkg, "kitty.fast_data_types": fdt, "kitty.clipboard": cb_mod}

    with mock.patch.dict(sys.modules, _make_fake_kitty_modules({"image/png": b"\x89PNGdata"})):
        items = sp._detect_via_kitty_clipboard()
    assert len(items) == 1 and items[0].is_temp is True and items[0].path.endswith(".png")
    assert Path(items[0].path).read_bytes() == b"\x89PNGdata"
    Path(items[0].path).unlink()

    uri_payload = f"file://{real_file}\n".encode("utf-8")
    with mock.patch.dict(sys.modules, _make_fake_kitty_modules({"text/uri-list": uri_payload})):
        items2 = sp._detect_via_kitty_clipboard()
    assert len(items2) == 1 and items2[0].is_temp is False and items2[0].path == str(real_file)


def test_parse_senv_export_and_load_config_fallback(tmp_path: Path) -> None:
    sample = "\n".join(
        [
            "export OTHER_VAR='ignore'",
            "export KITTY_SMART_PASTE_BACKEND='s3'",
            "export KITTY_SMART_PASTE_ENDPOINT='https://oss-cn-beijing.aliyuncs.com'",
            "export KITTY_SMART_PASTE_BUCKET='demo-bucket'",
            "export KITTY_SMART_PASTE_ACCESS_KEY_ID='ak123'",
            "export KITTY_SMART_PASTE_ACCESS_KEY_SECRET='sk456'",
            "export KITTY_SMART_PASTE_PRESIGN_EXPIRES='86400'",
        ]
    )
    parsed = sp._parse_senv_export(sample)
    assert "OTHER_VAR" not in parsed
    assert parsed["KITTY_SMART_PASTE_BUCKET"] == "demo-bucket"
    assert parsed["KITTY_SMART_PASTE_PRESIGN_EXPIRES"] == "86400"

    with (
        mock.patch.dict(sp.os.environ, {}, clear=True),
        mock.patch.object(sp, "_load_senv_env", return_value=parsed),
    ):
        cfg = sp.load_config(config_path=tmp_path / "missing.toml")
    assert cfg.is_configured() is True
    assert cfg.bucket == "demo-bucket"
    assert cfg.presign_expires == 86400


def test_plain_text_paste_skips_senv_and_filter_fast_path(tmp_path: Path) -> None:
    # 1. 普通文本粘贴（即便远端窗口且未配置 smart_paste.toml）不触发 senv 查询
    win = _FakeWindow(foreground_processes=[{"pid": 1, "cmdline": ["ssh", "dev"]}])
    boss = _FakeBoss({40: win})
    with (
        mock.patch.dict(sp.os.environ, {"KITTY_SMART_PASTE_CONFIG": str(tmp_path / "missing.toml")}, clear=True),
        mock.patch.object(sp, "_load_senv_env") as senv_mock,
        mock.patch.object(sp, "detect_clipboard_items", return_value=[]),
    ):
        sp.handle_result([], "", 40, boss)
    assert boss.pasted_clipboard == 1
    senv_mock.assert_not_called()

    # 2. filter_dropped_paste 收到普通文本时直接短路，不触发 load_config / senv
    sp.os.environ.pop(sp.SKIP_FILTER_ENV, None)
    with mock.patch.object(sp, "load_config") as cfg_mock:
        assert sp.filter_dropped_paste("hello world\nline 2") == "hello world\nline 2"
    cfg_mock.assert_not_called()

    # 3. _load_senv_env 跨模块 exec 复用 0600 私有缓存文件，不向 os.environ 泄漏凭据
    sp._SENV_CACHE["expires"] = 0.0
    sp._SENV_CACHE["data"] = {}
    with (
        mock.patch.dict(sp.os.environ, {"XDG_CACHE_HOME": str(tmp_path / "cache")}, clear=True),
        mock.patch.object(sp, "find_executable", return_value="/usr/local/bin/senv"),
        mock.patch.object(
            sp.subprocess,
            "run",
            return_value=mock.Mock(returncode=0, stdout="export KITTY_SMART_PASTE_BUCKET='cached-b'\n"),
        ) as run_mock,
    ):
        first = sp._load_senv_env(ttl_seconds=60.0)
        assert first == {"KITTY_SMART_PASTE_BUCKET": "cached-b"}
        assert sp.SENV_CACHE_ENV not in sp.os.environ
        assert run_mock.call_count == 1
        # 模拟 Kitty 重新 exec 清空模块全局缓存，但 0600 缓存文件仍在
        sp._SENV_CACHE["expires"] = 0.0
        sp._SENV_CACHE["data"] = {}
        second = sp._load_senv_env(ttl_seconds=60.0)
        assert second == {"KITTY_SMART_PASTE_BUCKET": "cached-b"}
        assert sp.SENV_CACHE_ENV not in sp.os.environ
        assert run_mock.call_count == 1


def test_herdr_remote_window_forwards_ctrl_v_and_cleans_temp(tmp_path: Path) -> None:
    tmp_img = tmp_path / "shot.png"
    tmp_img.write_bytes(b"png")

    # 1. 普通 PTY 模式：前台为 herdr --remote，未配置 OSS 也应转发 \x16 并清理临时图
    win = _FakeWindow(foreground_processes=[{"pid": 1, "cmdline": ["/Users/user/.local/bin/herdr", "--remote", "dev"]}])
    boss = _FakeBoss({10: win})
    with (
        mock.patch.object(sp, "load_config", return_value=sp.SmartPasteConfig(prefer_herdr=True)),
        mock.patch.object(sp, "detect_clipboard_items", return_value=[sp.ClipboardItem(str(tmp_img), True)]),
    ):
        sp.handle_result([], "", 10, boss)
    assert win.written_to_child == [b"\x16"]
    assert boss.pasted_clipboard == 0
    assert not tmp_img.exists()

    # 2. Kitty 增强键盘协议（CSI u）下发送 \x1b[118;5u
    tmp_img2 = tmp_path / "shot2.png"
    tmp_img2.write_bytes(b"png")
    win_ext = _FakeWindow(
        foreground_processes=[{"pid": 2, "cmdline": ["herdr", "--remote=dev"]}],
        extended_keyboard=1,
    )
    boss_ext = _FakeBoss({11: win_ext})
    with (
        mock.patch.object(sp, "load_config", return_value=sp.SmartPasteConfig(prefer_herdr=True)),
        mock.patch.object(sp, "detect_clipboard_items", return_value=[sp.ClipboardItem(str(tmp_img2), True)]),
    ):
        sp.handle_result([], "", 11, boss_ext)
    assert win_ext.written_to_child == [b"\x1b[118;5u"]
    assert not tmp_img2.exists()

    # 3. 剪贴板为普通文本时，herdr --remote 窗口照常走原生粘贴，不发 Ctrl+V
    win_txt = _FakeWindow(foreground_processes=[{"pid": 3, "cmdline": ["herdr", "--remote", "dev"]}])
    boss_txt = _FakeBoss({12: win_txt})
    with (
        mock.patch.object(sp, "load_config", return_value=sp.SmartPasteConfig(prefer_herdr=True)),
        mock.patch.object(sp, "detect_clipboard_items", return_value=[]),
    ):
        sp.handle_result([], "", 12, boss_txt)
    assert win_txt.written_to_child == []
    assert boss_txt.pasted_clipboard == 1
    assert sp.should_skip_paste_filter() is True

    # 4. 非 --remote 的本地 herdr 窗口不触发转发
    win_local = _FakeWindow(foreground_processes=[{"pid": 4, "cmdline": ["herdr"]}])
    assert sp._is_herdr_remote_window(win_local) is False


def test_local_window_pastes_path_and_keeps_temp_image(tmp_path: Path) -> None:
    local_file = tmp_path / "my report.pdf"
    local_file.write_bytes(b"%PDF")
    tmp_img = tmp_path / "kitty_paste_abc123.png"
    tmp_img.write_bytes(b"png")

    # 1. 本机窗口粘贴本地文件：直接粘贴路径（含空格自动转义），不触发 OSS 上传
    win = _FakeWindow(foreground_processes=[{"pid": 1, "cmdline": ["zsh"]}])
    boss = _FakeBoss({20: win})
    with (
        mock.patch.object(sp, "load_config", return_value=sp.SmartPasteConfig()),
        mock.patch.object(sp, "detect_clipboard_items", return_value=[sp.ClipboardItem(str(local_file), False)]),
        mock.patch.object(sp, "upload_file") as upload_mock,
    ):
        sp.handle_result([], "", 20, boss)
    assert win.pasted_text == [f"'{local_file}'"]
    upload_mock.assert_not_called()

    # 2. 本机窗口粘贴剪贴板截图：保留临时文件不删，直接粘贴临时路径
    win_img = _FakeWindow(foreground_processes=[{"pid": 2, "cmdline": ["claude"]}])
    boss_img = _FakeBoss({21: win_img})
    with (
        mock.patch.object(sp, "load_config", return_value=sp.SmartPasteConfig()),
        mock.patch.object(sp, "detect_clipboard_items", return_value=[sp.ClipboardItem(str(tmp_img), True)]),
        mock.patch.object(sp, "upload_file") as upload_mock2,
    ):
        sp.handle_result([], "", 21, boss_img)
    assert win_img.pasted_text == [str(tmp_img)]
    assert tmp_img.exists()
    upload_mock2.assert_not_called()

    # 3. 远端窗口识别覆盖常见命令
    for cmd in (
        ["ssh", "dev"],
        ["kitten", "ssh", "prod"],
        ["mosh-client", "1.2.3.4"],
        ["kubectl", "exec", "-it", "pod", "--", "sh"],
        ["docker", "exec", "-it", "c1", "bash"],
        ["herdr", "--remote", "dev"],
    ):
        assert sp._is_remote_session_window(_FakeWindow(foreground_processes=[{"pid": 9, "cmdline": cmd}])) is True
    for cmd in (["zsh"], ["nvim", "a.py"], ["herdr"], ["docker", "ps"]):
        assert sp._is_remote_session_window(_FakeWindow(foreground_processes=[{"pid": 9, "cmdline": cmd}])) is False

    # 4. 拖拽文件在本机窗口保持原路径，在远端窗口上传替换 URL
    cfg = sp.SmartPasteConfig(
        endpoint="https://oss-cn-beijing.aliyuncs.com",
        bucket="b",
        access_key_id="ak",
        access_key_secret="sk",
        log_file=str(tmp_path / "smart_paste.log"),
    )
    with (
        mock.patch.object(sp, "load_config", return_value=cfg),
        mock.patch.object(sp, "upload_file", return_value="https://cdn.example.com/a.pdf") as drop_upload,
        mock.patch.object(sp, "_get_active_kitty_window", return_value=win),
    ):
        assert sp.filter_dropped_paste(f"'{local_file}'") == f"'{local_file}'"
        drop_upload.assert_not_called()

    remote_win = _FakeWindow(foreground_processes=[{"pid": 1, "cmdline": ["ssh", "dev"]}])
    with (
        mock.patch.object(sp, "load_config", return_value=cfg),
        mock.patch.object(sp, "upload_file", return_value="https://cdn.example.com/a.pdf") as drop_upload2,
        mock.patch.object(sp, "_get_active_kitty_window", return_value=remote_win),
    ):
        assert sp.filter_dropped_paste(f"'{local_file}'") == "https://cdn.example.com/a.pdf"
        drop_upload2.assert_called_once()


def test_disable_env_switch_short_circuits_senv_and_paste(tmp_path: Path) -> None:
    cfg = sp.load_config(
        env={
            "KITTY_SMART_PASTE_CONFIG": str(tmp_path / "missing.toml"),
            "KITTY_SMART_PASTE_DISABLE": "1",
            "KITTY_SMART_PASTE_ENDPOINT": "https://oss-cn-beijing.aliyuncs.com",
            "KITTY_SMART_PASTE_BUCKET": "b",
            "KITTY_SMART_PASTE_ACCESS_KEY_ID": "ak",
            "KITTY_SMART_PASTE_ACCESS_KEY_SECRET": "sk",
        }
    )
    assert cfg.enabled is False
    assert cfg.is_configured() is False

    # 进程环境设 KITTY_SMART_PASTE_DISABLE=true 时不触发 senv 查询
    with (
        mock.patch.dict(sp.os.environ, {"KITTY_SMART_PASTE_DISABLE": "true"}, clear=True),
        mock.patch.object(sp, "_load_senv_env") as senv_mock,
    ):
        cfg2 = sp.load_config(config_path=tmp_path / "missing.toml")
    assert cfg2.enabled is False
    senv_mock.assert_not_called()

    # handle_result 直接回退原生粘贴，不检测剪贴板
    win = _FakeWindow(foreground_processes=[{"pid": 1, "cmdline": ["zsh"]}])
    boss = _FakeBoss({30: win})
    with (
        mock.patch.object(sp, "load_config", return_value=cfg2),
        mock.patch.object(sp, "detect_clipboard_items") as detect_mock,
    ):
        sp.handle_result([], "", 30, boss)
    assert boss.pasted_clipboard == 1
    assert sp.should_skip_paste_filter() is True
    detect_mock.assert_not_called()


def test_run_worker_uploads_multiple_and_cleans_temp(tmp_path: Path) -> None:
    f1 = tmp_path / "a.png"
    f2 = tmp_path / "b.txt"
    f1.write_bytes(b"a")
    f2.write_bytes(b"b")
    payload = json.dumps(
        [
            {"path": str(f1), "is_temp": True},
            {"path": str(f2), "is_temp": False},
        ]
    )

    with (
        mock.patch.object(sp, "load_config", return_value=sp.SmartPasteConfig()),
        mock.patch.object(
            sp,
            "upload_file",
            side_effect=["https://cdn.example.com/a.png", "https://cdn.example.com/b.txt"],
        ),
        mock.patch.object(sp, "_send_text_to_window", return_value=True) as send_mock,
    ):
        rc = sp._run_worker(11, "unix:/tmp/kitty-1", payload)

    assert rc == 0
    send_mock.assert_called_once_with(
        "unix:/tmp/kitty-1", 11, "https://cdn.example.com/a.png https://cdn.example.com/b.txt"
    )
    assert not f1.exists()
    assert f2.exists()


def test_kitty_conf_paste_actions_and_modules_yaml_integration() -> None:
    kitty_conf = (KITTY_DIR / "kitty.conf").read_text(encoding="utf-8")
    assert "listen_on unix:/tmp/kitty-{kitty_pid}" in kitty_conf
    assert "paste_actions quote-urls-at-prompt,confirm,filter" in kitty_conf
    assert "map cmd+v kitten smart_paste.py" in kitty_conf
    assert "map ctrl+shift+v kitten smart_paste.py" in kitty_conf
    assert "map cmd+shift+v kitten smart_paste.py --raw" in kitty_conf

    pa = _load_module("kitty_paste_actions", PASTE_ACTIONS_PATH)
    assert callable(pa.filter_paste)
    assert pa.filter_paste("plain text") == "plain text"

    import yaml

    registry = yaml.safe_load((REPO_ROOT / "modules.yaml").read_text(encoding="utf-8"))
    kitty_mod = next(m for m in registry["modules"] if m["name"] == "kitty")
    assert "smart_paste.toml" in kitty_mod["config"]["preserve"]
