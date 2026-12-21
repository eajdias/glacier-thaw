"""Config validation and CLI parsing (no AWS)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pytest

from s3_glacier_restore.audit import AuditLogger
from s3_glacier_restore.aws_factory import build_session
from s3_glacier_restore.cli import (
    EXIT_BLOCKED,
    EXIT_ERROR,
    EXIT_OK,
    _setup,
    build_parser,
    cmd_copy,
    cmd_download,
    cmd_restore,
    cmd_status,
    local_path_for,
    main,
    resolve_locations,
)
from s3_glacier_restore.config import RestoreConfig


def test_local_path_for() -> None:
    from pathlib import Path

    assert local_path_for("1/a/b.png", "1/", Path("out")) == Path("out/a/b.png")
    assert local_path_for("other.png", "1/", Path("out")) == Path("out/other.png")


def test_local_path_for_rejects_traversal(tmp_path: Path) -> None:
    for key in ("1/../../evil", "/abs", "C:evil", "a\\..\\b", "1/dir/"):
        with pytest.raises(ValueError):
            local_path_for(key, "1/", tmp_path / "out")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-specific names")
def test_local_path_for_rejects_windows_invalid_names(tmp_path: Path) -> None:
    for key in ("1/CON.txt", "1/aux", "1/trailing.", "1/trailing ", "1/a:b"):
        with pytest.raises(ValueError):
            local_path_for(key, "1/", tmp_path / "out")


def test_config_explicit_empty_prefix_means_whole_bucket() -> None:
    cfg = RestoreConfig(
        serial="1234-5678-90",
        src_bucket="src-test",
        dst_bucket="dst-test",
        src_prefix="",
        dst_prefix="",
    )
    assert cfg.src_prefix == ""
    assert cfg.dst_prefix == ""
    assert cfg.src_uri() == "s3://src-test/"
    assert cfg.dst_uri() == "s3://dst-test/"


def test_resolve_locations_honors_explicit_prefixes() -> None:
    args = argparse.Namespace(
        cmd="download",
        serial="cliente",
        src_bucket="bucket-test",
        dst_bucket="bucket-test",
        src_prefix="backups/2024/",
        dst_prefix="backups/2024/",
    )
    assert resolve_locations(args) == (
        "cliente",
        "bucket-test",
        "backups/2024/",
        "bucket-test",
        "backups/2024/",
    )


def test_resolve_locations_legacy_keeps_default_prefix() -> None:
    args = argparse.Namespace(
        cmd="download",
        serial="cliente",
        src_bucket="bucket-test",
        dst_bucket="bucket-test",
    )
    assert resolve_locations(args) == ("cliente", "bucket-test", None, "bucket-test", None)


def test_config_prefixes() -> None:
    cfg = RestoreConfig(serial="1234-5678-90", src_bucket="src-test", dst_bucket="dst-test")
    assert cfg.src_prefix == "1234-5678-90/"
    assert cfg.src_uri() == "s3://src-test/1234-5678-90/"
    assert cfg.run_id.startswith("1234-5678-90-")


def test_config_accepts_generic_label() -> None:
    for label in ("1234-5678-90", "cliente-a", "2024", "job_01.final"):
        cfg = RestoreConfig(serial=label, src_bucket="src-test", dst_bucket="dst-test")
        assert cfg.src_prefix == f"{label}/"
        assert cfg.dst_prefix == f"{label}/"


def test_config_rejects_invalid_label() -> None:
    for bad in ("", "   ", "a/b", "s3://bucket/prefixo/", "etiqueta invalida!"):
        with pytest.raises(ValueError):
            RestoreConfig(serial=bad, src_bucket="src-test", dst_bucket="dst-test")


def test_config_explicit_prefixes_win_over_label() -> None:
    cfg = RestoreConfig(
        serial="job",
        src_bucket="src-test",
        dst_bucket="dst-test",
        src_prefix="backups/2024",
        dst_prefix="/entrega/cliente-a/",
    )
    assert cfg.src_prefix == "backups/2024/"
    assert cfg.dst_prefix == "entrega/cliente-a/"
    assert cfg.src_uri() == "s3://src-test/backups/2024/"
    assert cfg.dst_uri() == "s3://dst-test/entrega/cliente-a/"


def test_config_rejects_bad_tier() -> None:
    with pytest.raises(ValueError):
        RestoreConfig(
            serial="1234-5678-90",
            src_bucket="src-test",
            dst_bucket="dst-test",
            restore_tier="Fast",
        )


def test_config_requires_buckets() -> None:
    with pytest.raises(ValueError, match="origem"):
        RestoreConfig(serial="1234-5678-90", src_bucket="", dst_bucket="dst-test")
    with pytest.raises(ValueError, match="destino"):
        RestoreConfig(serial="1234-5678-90", src_bucket="src-test", dst_bucket="")


def _clear_bucket_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("S3_RESTORE_SRC_BUCKET", raising=False)
    monkeypatch.delenv("S3_RESTORE_DST_BUCKET", raising=False)


def test_parser_resolves_buckets_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_bucket_env(monkeypatch)
    args = build_parser().parse_args(["plan", "--serial", "1234-5678-90"])
    assert args.src_bucket == ""
    assert args.dst_bucket == ""

    monkeypatch.setenv("S3_RESTORE_SRC_BUCKET", "src-from-env")
    monkeypatch.setenv("S3_RESTORE_DST_BUCKET", "dst-from-env")
    args = build_parser().parse_args(["plan", "--serial", "1234-5678-90"])
    assert args.src_bucket == "src-from-env"
    assert args.dst_bucket == "dst-from-env"


def test_setup_blocks_when_buckets_missing(
    monkeypatch: pytest.MonkeyPatch, tmp_path, capsys: pytest.CaptureFixture[str]
) -> None:
    _clear_bucket_env(monkeypatch)
    args = build_parser().parse_args(
        [
            "plan",
            "--serial",
            "1234-5678-90",
            "--log-dir",
            str(tmp_path / "logs"),
            "--report-dir",
            str(tmp_path / "reports"),
        ]
    )

    class FakeSTS:
        def get_caller_identity(self) -> dict[str, str]:
            return {"Account": "123", "Arn": "arn:aws:iam::123:user/x"}

    # Old code proceeds to AWS; the test must fail without touching the network.
    monkeypatch.setattr("s3_glacier_restore.cli.build_session", lambda *a, **k: object())
    monkeypatch.setattr("s3_glacier_restore.cli.sts_client", lambda *a, **k: FakeSTS())
    monkeypatch.setattr("s3_glacier_restore.cli.s3_client", lambda *a, **k: object())

    with pytest.raises(SystemExit) as exc:
        _setup(args)
    assert exc.value.code == EXIT_BLOCKED
    assert "S3_RESTORE_SRC_BUCKET" in capsys.readouterr().err


def test_setup_blocks_unknown_profile_without_traceback(
    monkeypatch: pytest.MonkeyPatch, tmp_path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("S3_RESTORE_SRC_BUCKET", "src-test")
    monkeypatch.setenv("S3_RESTORE_DST_BUCKET", "dst-test")
    args = build_parser().parse_args(
        [
            "plan",
            "--serial",
            "1234-5678-90",
            "--profile",
            "perfil-inexistente",
            "--log-dir",
            str(tmp_path / "logs"),
            "--report-dir",
            str(tmp_path / "reports"),
        ]
    )

    from botocore.exceptions import ProfileNotFound

    def fake_build_session(profile: str, region: str) -> object:
        raise ProfileNotFound(profile=profile)

    monkeypatch.setattr("s3_glacier_restore.cli.build_session", fake_build_session)

    with pytest.raises(SystemExit) as exc:
        _setup(args)

    captured = capsys.readouterr()
    assert exc.value.code == EXIT_ERROR
    assert "ProfileNotFound" in captured.err
    assert "Traceback" not in captured.err


def test_setup_honors_explicit_run_id(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setenv("S3_RESTORE_SRC_BUCKET", "src-test")
    monkeypatch.setenv("S3_RESTORE_DST_BUCKET", "dst-test")
    args = build_parser().parse_args(
        [
            "download",
            "--serial",
            "1234-5678-90",
            "--log-dir",
            str(tmp_path / "logs"),
            "--report-dir",
            str(tmp_path / "reports"),
        ]
    )
    args.run_id = "explicit-run"

    class FakeSTS:
        def get_caller_identity(self) -> dict[str, str]:
            return {"Account": "123", "Arn": "arn:aws:iam::123:user/x"}

    monkeypatch.setattr("s3_glacier_restore.cli.build_session", lambda *a, **k: object())
    monkeypatch.setattr("s3_glacier_restore.cli.sts_client", lambda *a, **k: FakeSTS())
    monkeypatch.setattr("s3_glacier_restore.cli.s3_client", lambda *a, **k: object())

    cfg, _, _ = _setup(args)

    assert cfg.run_id == "explicit-run"


def test_parser_prog_is_generic() -> None:
    assert build_parser().prog == "s3-glacier-restore"


def test_main_routes_child_internal_command(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def fake_child(argv: list[str] | None) -> int:
        calls.append(list(argv or []))
        return 7

    monkeypatch.setattr("s3_glacier_restore.ui.child.main", fake_child)

    assert main(["__child", "validate", "--bucket", "b"]) == 7
    assert calls == [["validate", "--bucket", "b"]]


def test_cli_parses_plan() -> None:
    args = build_parser().parse_args(["plan", "--serial", "1234-5678-90", "--profile", "verificar"])
    assert args.cmd == "plan"
    assert args.serial == "1234-5678-90"
    assert args.profile == "verificar"


def test_cli_parses_download() -> None:
    args = build_parser().parse_args(
        [
            "download",
            "--serial",
            "1234-5678-90",
            "--profile",
            "verificar",
            "--dest",
            "./out",
            "--key",
            "1/a.png",
            "--key",
            "1/b.png",
        ]
    )
    assert args.cmd == "download"
    assert args.key == ["1/a.png", "1/b.png"]
    assert args.dest == "./out"


def test_cli_parses_batch_targets_from_admin_panel() -> None:
    args = build_parser().parse_args(
        [
            "batch",
            "1234-5678-90",
            "s3://origem/a/=s3://destino/a/",
            "--src",
            "s3://origem/",
            "--dst",
            "s3://destino/",
            "--profile",
            "verificar",
            "--max-list",
            "700000",
        ]
    )
    assert args.cmd == "batch"
    assert args.serials == ["1234-5678-90", "s3://origem/a/=s3://destino/a/"]
    assert args.profile == "verificar"


def test_cli_requires_serial_or_uris() -> None:
    args = build_parser().parse_args(["plan", "--profile", "verificar"])
    assert args.serial is None
    with pytest.raises(ValueError, match="--serial"):
        resolve_locations(args)


def test_cli_parses_src_dst_uris_and_label() -> None:
    args = build_parser().parse_args(
        [
            "plan",
            "--src",
            "s3://src-bucket/backups/2024/",
            "--dst",
            "s3://dst-bucket/entrega/cliente-a",
            "--label",
            "cliente-a",
        ]
    )
    assert args.serial == "cliente-a"
    label, src_bucket, src_prefix, dst_bucket, dst_prefix = resolve_locations(args)
    assert (label, src_bucket, src_prefix, dst_bucket, dst_prefix) == (
        "cliente-a",
        "src-bucket",
        "backups/2024/",
        "dst-bucket",
        "entrega/cliente-a/",
    )


def test_resolve_infers_label_from_serial_prefix() -> None:
    args = build_parser().parse_args(
        [
            "plan",
            "--src",
            "s3://src-bucket/1234-5678-90/",
            "--dst",
            "dst-bucket/1234-5678-90",
        ]
    )
    label, src_bucket, src_prefix, dst_bucket, dst_prefix = resolve_locations(args)
    assert label == "1234-5678-90"
    assert (src_bucket, src_prefix) == ("src-bucket", "1234-5678-90/")
    assert (dst_bucket, dst_prefix) == ("dst-bucket", "1234-5678-90/")


def test_resolve_rejects_half_uri_pair() -> None:
    args = build_parser().parse_args(["plan", "--src", "s3://src-bucket/a/"])
    with pytest.raises(ValueError, match="--src e --dst"):
        resolve_locations(args)


def test_build_session_env_sentinel(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, object]] = []

    class FakeSession:
        def __init__(self, **kwargs: object) -> None:
            calls.append(kwargs)

    monkeypatch.setattr("s3_glacier_restore.aws_factory.boto3.Session", FakeSession)
    build_session("env", "sa-east-1")
    build_session("", "sa-east-1")
    assert calls == [
        {"profile_name": None, "region_name": "sa-east-1"},
        {"profile_name": None, "region_name": "sa-east-1"},
    ]
    build_session("verificar", "sa-east-1")
    assert calls[-1]["profile_name"] == "verificar"


def test_parser_accepts_repeatable_prefix_and_skip_head() -> None:
    args = build_parser().parse_args(
        [
            "download",
            "--serial",
            "1234-5678-90",
            "--src-bucket",
            "src-test",
            "--dst-bucket",
            "dst-test",
            "--prefix",
            "Images/",
            "--prefix",
            "Database/",
            "--skip-head",
        ]
    )
    assert args.prefix == ["Images/", "Database/"]
    assert args.skip_head is True


class _DownloadS3:
    def __init__(self) -> None:
        self.downloaded: list[str] = []

    def list_objects_v2(self, **kwargs: object) -> dict[str, object]:
        return {
            "Contents": [
                {"Key": "1234-5678-90/root.txt", "Size": 3, "StorageClass": "STANDARD"},
                {"Key": "1234-5678-90/Images/a.png", "Size": 3, "StorageClass": "STANDARD"},
                {"Key": "1234-5678-90/Images/sub/b.png", "Size": 3, "StorageClass": "STANDARD"},
                {"Key": "1234-5678-90/Images2/evil.png", "Size": 3, "StorageClass": "STANDARD"},
                {"Key": "1234-5678-90/Database/dump.sql", "Size": 3, "StorageClass": "STANDARD"},
                {"Key": "1234-5678-90/", "Size": 0},
            ]
        }

    def download_file(self, bucket: str, key: str, path: str) -> None:
        Path(path).write_bytes(b"abc")
        self.downloaded.append(key)


def _download_args(tmp_path, **overrides: object) -> argparse.Namespace:
    values: dict[str, object] = {
        "cmd": "download",
        "serial": "1234-5678-90",
        "profile": "env",
        "region": "sa-east-1",
        "src_bucket": "src-test",
        "dst_bucket": "dst-test",
        "max_list": 100,
        "log_dir": str(tmp_path / "logs"),
        "report_dir": str(tmp_path / "reports"),
        "dest": str(tmp_path / "out"),
        "key": [],
        "dry_run": False,
        "prefix": [],
        "skip_head": False,
    }
    values.update(overrides)
    return argparse.Namespace(**values)


def _stub_download_setup(
    monkeypatch: pytest.MonkeyPatch, tmp_path, s3: _DownloadS3, args: argparse.Namespace
) -> None:
    cfg = RestoreConfig(
        serial=args.serial,
        profile=args.profile,
        region=args.region,
        src_bucket=args.src_bucket,
        dst_bucket=args.dst_bucket,
        src_prefix=getattr(args, "src_prefix", None),
        dst_prefix=getattr(args, "dst_prefix", None),
        max_list=args.max_list,
        dry_run=args.dry_run,
        log_dir=Path(args.log_dir),
        report_dir=Path(args.report_dir),
    )
    logger = AuditLogger(
        tmp_path / "logs", cfg.run_id, cfg.serial, cfg.profile, account="123", actor="arn:test"
    )
    monkeypatch.setattr("s3_glacier_restore.cli._setup", lambda _args: (cfg, logger, s3))


def _head_spy(monkeypatch: pytest.MonkeyPatch, calls: list[str]) -> None:
    def spy(s3: object, bucket: str, key: str) -> tuple[str, dict[str, str], None]:
        calls.append(key)
        return "none", {"StorageClass": "STANDARD"}, None

    monkeypatch.setattr("s3_glacier_restore.cli.head_restore_state", spy)


def test_download_prefix_filters_keys(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    s3 = _DownloadS3()
    args = _download_args(tmp_path, prefix=["Images/"])
    _stub_download_setup(monkeypatch, tmp_path, s3, args)
    heads: list[str] = []
    _head_spy(monkeypatch, heads)

    rc = cmd_download(args)

    assert rc == EXIT_OK
    assert s3.downloaded == [
        "1234-5678-90/Images/a.png",
        "1234-5678-90/Images/sub/b.png",
    ]
    assert all("Images2" not in key for key in s3.downloaded)
    assert (tmp_path / "out" / "Images" / "sub" / "b.png").exists()
    out = capsys.readouterr().out
    assert "DOWNLOAD: baixados=1 pulados=0 falhas=0" in out
    assert "DOWNLOAD: baixados=2 pulados=0 falhas=0" in out


def test_download_prefix_accepts_serial_prefixed_value(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    s3 = _DownloadS3()
    args = _download_args(tmp_path, prefix=["1234-5678-90/Images/"])
    _stub_download_setup(monkeypatch, tmp_path, s3, args)
    _head_spy(monkeypatch, [])

    rc = cmd_download(args)

    assert rc == EXIT_OK
    assert s3.downloaded == [
        "1234-5678-90/Images/a.png",
        "1234-5678-90/Images/sub/b.png",
    ]


def test_download_root_selection_only_direct_objects(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    s3 = _DownloadS3()
    args = _download_args(tmp_path, prefix=[""])
    _stub_download_setup(monkeypatch, tmp_path, s3, args)
    _head_spy(monkeypatch, [])

    rc = cmd_download(args)

    assert rc == EXIT_OK
    assert s3.downloaded == ["1234-5678-90/root.txt"]


def test_download_label_collision_does_not_widen_scope(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    s3 = _DownloadS3()
    args = _download_args(
        tmp_path,
        serial="Images",
        dst_prefix="1234-5678-90/",
        prefix=["Images/"],
    )
    _stub_download_setup(monkeypatch, tmp_path, s3, args)
    _head_spy(monkeypatch, [])

    rc = cmd_download(args)

    assert rc == EXIT_OK
    assert s3.downloaded == [
        "1234-5678-90/Images/a.png",
        "1234-5678-90/Images/sub/b.png",
    ]


def test_download_without_prefix_downloads_everything(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    s3 = _DownloadS3()
    args = _download_args(tmp_path)
    _stub_download_setup(monkeypatch, tmp_path, s3, args)
    _head_spy(monkeypatch, [])

    rc = cmd_download(args)

    assert rc == EXIT_OK
    assert sorted(s3.downloaded) == [
        "1234-5678-90/Database/dump.sql",
        "1234-5678-90/Images/a.png",
        "1234-5678-90/Images/sub/b.png",
        "1234-5678-90/Images2/evil.png",
        "1234-5678-90/root.txt",
    ]


def test_download_blocks_when_listing_is_truncated(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    s3 = _DownloadS3()
    args = _download_args(tmp_path, max_list=2)
    _stub_download_setup(monkeypatch, tmp_path, s3, args)

    rc = cmd_download(args)

    assert rc == EXIT_BLOCKED
    assert s3.downloaded == []
    assert "BLOQUEADO" in capsys.readouterr().out


def test_download_exact_max_list_is_not_truncated(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    s3 = _DownloadS3()
    args = _download_args(tmp_path, max_list=5)
    _stub_download_setup(monkeypatch, tmp_path, s3, args)
    _head_spy(monkeypatch, [])

    rc = cmd_download(args)

    assert rc == EXIT_OK
    assert len(s3.downloaded) == 5


def test_download_skip_head_skips_head_and_logs_flag(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    s3 = _DownloadS3()
    args = _download_args(tmp_path, prefix=["Images/"], dry_run=True, skip_head=True)
    _stub_download_setup(monkeypatch, tmp_path, s3, args)
    heads: list[str] = []
    _head_spy(monkeypatch, heads)

    rc = cmd_download(args)

    assert rc == EXIT_OK
    assert heads == []
    logs = list((tmp_path / "logs").glob("*.jsonl"))
    events = [
        json.loads(line) for path in logs for line in path.read_text(encoding="utf-8").splitlines()
    ]
    downloads = [e for e in events if e.get("action") == "s3:GetObject"]
    assert len(downloads) == 2
    assert all(e["extra"].get("head_skipped") is True for e in downloads)


def test_download_dry_run_without_skip_still_heads(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    s3 = _DownloadS3()
    args = _download_args(tmp_path, prefix=["Images/"], dry_run=True)
    _stub_download_setup(monkeypatch, tmp_path, s3, args)
    heads: list[str] = []
    _head_spy(monkeypatch, heads)

    rc = cmd_download(args)

    assert rc == EXIT_OK
    assert heads == ["1234-5678-90/Images/a.png", "1234-5678-90/Images/sub/b.png"]


class _TruncatedS3:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def list_objects_v2(self, **kwargs: object) -> dict[str, object]:
        return {
            "Contents": [
                {"Key": "s/a", "Size": 1, "StorageClass": "DEEP_ARCHIVE"},
                {"Key": "s/b", "Size": 1, "StorageClass": "DEEP_ARCHIVE"},
                {"Key": "s/c", "Size": 1, "StorageClass": "DEEP_ARCHIVE"},
            ]
        }

    def restore_object(self, **kwargs: object) -> dict[str, object]:
        self.calls.append("restore")
        return {}

    def copy_object(self, **kwargs: object) -> dict[str, object]:
        self.calls.append("copy")
        return {}


def _stub_census_setup(monkeypatch: pytest.MonkeyPatch, tmp_path, s3: _TruncatedS3) -> None:
    cfg = RestoreConfig(
        serial="job",
        profile="env",
        src_bucket="src-test",
        dst_bucket="dst-test",
        max_list=2,
        log_dir=tmp_path / "logs",
        report_dir=tmp_path / "reports",
    )
    logger = AuditLogger(
        tmp_path / "logs", cfg.run_id, cfg.serial, cfg.profile, account="1", actor="arn:test"
    )
    monkeypatch.setattr("s3_glacier_restore.cli._setup", lambda _args: (cfg, logger, s3))


def test_restore_blocks_truncated_census(
    monkeypatch: pytest.MonkeyPatch, tmp_path, capsys: pytest.CaptureFixture[str]
) -> None:
    s3 = _TruncatedS3()
    _stub_census_setup(monkeypatch, tmp_path, s3)
    args = argparse.Namespace(cmd="restore", workers=1, dry_run=False)

    rc = cmd_restore(args)

    assert rc == EXIT_BLOCKED
    assert s3.calls == []
    assert "BLOQUEADO" in capsys.readouterr().out


def test_copy_blocks_truncated_census(
    monkeypatch: pytest.MonkeyPatch, tmp_path, capsys: pytest.CaptureFixture[str]
) -> None:
    s3 = _TruncatedS3()
    _stub_census_setup(monkeypatch, tmp_path, s3)
    args = argparse.Namespace(cmd="copy", workers=1, storage_class="STANDARD", dry_run=False)

    rc = cmd_copy(args)

    assert rc == EXIT_BLOCKED
    assert s3.calls == []
    assert "BLOQUEADO" in capsys.readouterr().out


def test_download_child_keeps_root_prefix(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    from s3_glacier_restore.ui import child

    captured: dict[str, argparse.Namespace] = {}

    def fake_download(args: argparse.Namespace) -> int:
        captured["args"] = args
        return 0

    monkeypatch.setattr(child, "cmd_download", fake_download)
    args = child.build_parser().parse_args(
        [
            "download",
            "--bucket",
            "bucket-test",
            "--root",
            "backups/2024/",
            "--label",
            "cliente",
            "--dest",
            str(tmp_path),
        ]
    )

    assert child.cmd_download_child(args) == 0
    assert captured["args"].serial == "cliente"
    assert captured["args"].src_prefix == "backups/2024/"
    assert captured["args"].dst_prefix == "backups/2024/"


class _TraversalS3(_DownloadS3):
    def list_objects_v2(self, **kwargs: object) -> dict[str, object]:
        return {
            "Contents": [
                {
                    "Key": "1234-5678-90/../../evil.txt",
                    "Size": 3,
                    "StorageClass": "STANDARD",
                }
            ]
        }


def test_download_rejects_path_traversal(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    s3 = _TraversalS3()
    args = _download_args(tmp_path)
    _stub_download_setup(monkeypatch, tmp_path, s3, args)
    _head_spy(monkeypatch, [])

    rc = cmd_download(args)

    assert rc == EXIT_ERROR
    assert not (tmp_path / "evil.txt").exists()
    assert not (tmp_path / "out" / "evil.txt").exists()
    logs = list((tmp_path / "logs").glob("*.jsonl"))
    events = [
        json.loads(line) for path in logs for line in path.read_text(encoding="utf-8").splitlines()
    ]
    assert any(event.get("error_code") == "LocalPathError" for event in events)


class _StreamingS3:
    def __init__(self, pages: list[list[dict]]) -> None:
        self.pages = pages
        self.events: list[tuple[str, str | None]] = []

    def list_objects_v2(self, **kwargs: object) -> dict:
        token = kwargs.get("ContinuationToken")
        index = int(token) if token is not None else 0
        self.events.append(("list", None if token is None else str(token)))
        page: dict[str, object] = {"Contents": self.pages[index]}
        if index + 1 < len(self.pages):
            page["NextContinuationToken"] = str(index + 1)
        return page

    def restore_object(self, **kwargs: object) -> dict:
        self.events.append(("restore", str(kwargs["Key"])))
        return {}


def _stub_stream_setup(
    monkeypatch: pytest.MonkeyPatch, tmp_path, s3: object, max_list: int = 10
) -> None:
    cfg = RestoreConfig(
        serial="job",
        profile="env",
        src_bucket="src-test",
        dst_bucket="dst-test",
        max_list=max_list,
        log_dir=tmp_path / "logs",
        report_dir=tmp_path / "reports",
    )
    logger = AuditLogger(
        tmp_path / "logs", cfg.run_id, cfg.serial, cfg.profile, account="1", actor="arn:test"
    )
    monkeypatch.setattr("s3_glacier_restore.cli._setup", lambda _args: (cfg, logger, s3))


def test_restore_processes_each_page_before_listing_the_next(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    s3 = _StreamingS3(
        [
            [{"Key": "s/a", "Size": 1, "StorageClass": "DEEP_ARCHIVE"}],
            [{"Key": "s/b", "Size": 1, "StorageClass": "DEEP_ARCHIVE"}],
            [{"Key": "s/c", "Size": 1, "StorageClass": "DEEP_ARCHIVE"}],
        ]
    )
    _stub_stream_setup(monkeypatch, tmp_path, s3)
    args = argparse.Namespace(cmd="restore", workers=1, dry_run=False)

    assert cmd_restore(args) == EXIT_OK
    # Three probe listings, then the mutation interleaved page by page.
    assert s3.events[3:] == [
        ("list", None),
        ("restore", "s/a"),
        ("list", "1"),
        ("restore", "s/b"),
        ("list", "2"),
        ("restore", "s/c"),
    ]


class _StatusS3:
    def list_objects_v2(self, **kwargs: object) -> dict:
        return {
            "Contents": [
                {"Key": f"s/{i}", "Size": 1, "StorageClass": "DEEP_ARCHIVE"} for i in range(3)
            ]
        }

    def head_object(self, **kwargs: object) -> dict:
        return {"Restore": 'ongoing-request="false"'}


def test_status_blocks_truncated_census(
    monkeypatch: pytest.MonkeyPatch, tmp_path, capsys: pytest.CaptureFixture[str]
) -> None:
    _stub_stream_setup(monkeypatch, tmp_path, _StatusS3(), max_list=2)
    args = argparse.Namespace(cmd="status", workers=1)

    assert cmd_status(args) == EXIT_BLOCKED
    assert "INCONCLUSIVO" in capsys.readouterr().out


class _PaginatedDownloadS3:
    def __init__(self, pages: list[list[dict]]) -> None:
        self.pages = pages
        self.events: list[tuple[str, str]] = []

    def list_objects_v2(self, **kwargs: object) -> dict:
        token = kwargs.get("ContinuationToken")
        index = int(token) if token is not None else 0
        self.events.append(("list", str(index)))
        page: dict[str, object] = {"Contents": self.pages[index]}
        if index + 1 < len(self.pages):
            page["NextContinuationToken"] = str(index + 1)
        return page

    def head_object(self, **kwargs: object) -> dict:
        return {"StorageClass": "STANDARD"}

    def download_file(self, bucket: str, key: str, path: str) -> None:
        self.events.append(("download", key))
        Path(path).write_bytes(b"x")


def _object_page(*keys: str) -> list[dict]:
    return [{"Key": key, "Size": 1, "StorageClass": "STANDARD"} for key in keys]


def test_download_processes_each_page_before_listing_the_next(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    s3 = _PaginatedDownloadS3(
        [
            _object_page("1234-5678-90/a"),
            _object_page("1234-5678-90/b"),
            _object_page("1234-5678-90/c"),
        ]
    )
    args = _download_args(tmp_path, max_list=10)
    _stub_download_setup(monkeypatch, tmp_path, s3, args)  # type: ignore[arg-type]

    assert cmd_download(args) == EXIT_OK
    # Probe lists all pages first, then the download interleaves page by page.
    assert s3.events[3:] == [
        ("list", "0"),
        ("download", "1234-5678-90/a"),
        ("list", "1"),
        ("download", "1234-5678-90/b"),
        ("list", "2"),
        ("download", "1234-5678-90/c"),
    ]


def test_download_zero_max_list_streams_without_probe(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    s3 = _PaginatedDownloadS3([_object_page("1234-5678-90/a"), _object_page("1234-5678-90/b")])
    args = _download_args(tmp_path, max_list=0)
    _stub_download_setup(monkeypatch, tmp_path, s3, args)  # type: ignore[arg-type]

    assert cmd_download(args) == EXIT_OK
    assert s3.events == [
        ("list", "0"),
        ("download", "1234-5678-90/a"),
        ("list", "1"),
        ("download", "1234-5678-90/b"),
    ]


def test_download_nested_prefix_filters_do_not_duplicate(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    s3 = _DownloadS3()
    args = _download_args(tmp_path, prefix=["Images/", "Images/sub/"])
    _stub_download_setup(monkeypatch, tmp_path, s3, args)
    _head_spy(monkeypatch, [])

    assert cmd_download(args) == EXIT_OK
    assert s3.downloaded == [
        "1234-5678-90/Images/a.png",
        "1234-5678-90/Images/sub/b.png",
    ]
