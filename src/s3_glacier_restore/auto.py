"""Unattended pipeline: restore -> wait/status -> copy -> verify -> handoff.

Each phase is checkpointed so a multi-day run can resume after interruption.
`batch` runs independent serials concurrently; every one keeps its own state,
audit trail and handoff file.
"""

from __future__ import annotations

import hashlib
import json
import sys
import time
from argparse import Namespace
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import suppress
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path

from .audit import AuditLogger
from .aws_factory import build_session, s3_client, split_aws_error
from .cli import (
    EXIT_BLOCKED,
    EXIT_ERROR,
    EXIT_OK,
    build_parser,
    cmd_copy,
    cmd_restore,
    cmd_verify,
)
from .config import DEFAULT_REGION, DEFAULT_STORAGE_CLASS, RestoreConfig, make_run_id
from .locations import LABEL_RE, infer_label, parse_s3_location, sanitize_label
from .s3ops import S3ListError, StatusCounts, iter_object_pages, scan_status

PHASES = ("restore", "wait", "copy", "verify", "handoff")
_HEARTBEAT_SECONDS = 300
_LABEL_MAX = 128
_MAX_CHILDREN = 10000


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass
class AutoOptions:
    serial: str
    profile: str = "default"
    region: str = DEFAULT_REGION
    src_bucket: str = ""
    src_prefix: str = ""
    dst_bucket: str = ""
    dst_prefix: str = ""
    storage_class: str = DEFAULT_STORAGE_CLASS
    tier: str = "Standard"
    days: int = 7
    max_list: int = 700000
    workers: int = 20
    wait_seconds: int = 1800
    poll_seconds: int = 3600
    max_polls: int = 60
    state_dir: Path = field(default_factory=lambda: Path("state"))
    handoff_dir: Path = field(default_factory=lambda: Path("handoff"))
    log_dir: Path = field(default_factory=lambda: Path("logs"))
    report_dir: Path = field(default_factory=lambda: Path("reports"))
    force: bool = False
    force_copy: bool = False
    dry_run: bool = False
    split: bool = True
    split_max_objects: int = 250000
    split_depth: int = 4
    max_parallel: int = 2
    exclude_prefixes: tuple[str, ...] = ()


@dataclass
class AutoState:
    serial: str
    profile: str = ""
    phase: str = "restore"
    status: str = "running"  # running | done | failed
    started_at: str = field(default_factory=_now)
    updated_at: str = field(default_factory=_now)
    attempts: dict[str, int] = field(default_factory=dict)
    run_ids: dict[str, str] = field(default_factory=dict)
    last_status: str = ""
    error: str = ""
    handoff_file: str = ""

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.updated_at = _now()
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")
        tmp.replace(path)

    @classmethod
    def load(cls, path: Path, serial: str, profile: str) -> AutoState:
        if not path.exists():
            return cls(serial=serial, profile=profile)
        data = json.loads(path.read_text(encoding="utf-8"))
        data["serial"] = serial
        data["profile"] = profile
        return cls(**data)


def _cfg(opts: AutoOptions, serial: str) -> RestoreConfig:
    return RestoreConfig(
        serial=serial,
        profile=opts.profile,
        region=opts.region,
        src_bucket=opts.src_bucket,
        src_prefix=opts.src_prefix or f"{serial}/",
        dst_bucket=opts.dst_bucket,
        dst_prefix=opts.dst_prefix or f"{serial}/",
        dest_storage_class=opts.storage_class,
        restore_days=opts.days,
        restore_tier=opts.tier,
        max_list=opts.max_list,
        exclude_prefixes=opts.exclude_prefixes,
        dry_run=opts.dry_run,
        log_dir=opts.log_dir,
        report_dir=opts.report_dir,
    )


def _uri(bucket: str, prefix: str) -> str:
    return f"s3://{bucket}/{prefix}" if prefix else f"s3://{bucket}"


def _sub_args(command: str, opts: AutoOptions, serial: str) -> Namespace:
    argv: list[str] = [
        command,
        "--src",
        _uri(opts.src_bucket, opts.src_prefix or f"{serial}/"),
        "--dst",
        _uri(opts.dst_bucket, opts.dst_prefix or f"{serial}/"),
        "--serial",
        serial,
        "--profile",
        opts.profile,
        "--region",
        opts.region,
        "--max-list",
        str(opts.max_list),
        "--log-dir",
        str(opts.log_dir),
        "--report-dir",
        str(opts.report_dir),
    ]
    if command == "restore":
        argv += ["--workers", str(opts.workers), "--tier", opts.tier, "--days", str(opts.days)]
        if opts.dry_run:
            argv.append("--dry-run")
    elif command == "copy":
        argv += ["--workers", str(opts.workers), "--storage-class", opts.storage_class]
        if opts.dry_run:
            argv.append("--dry-run")
    if command in ("restore", "copy"):
        for excluded in opts.exclude_prefixes:
            argv += ["--exclude-prefix", excluded]
    return build_parser().parse_args(argv)


def _default_status(opts: AutoOptions, _s3: object | None) -> StatusCounts:
    session = build_session(opts.profile, opts.region)
    s3 = s3_client(session, opts.region)
    cfg = _cfg(opts, opts.serial)
    scan = scan_status(s3, cfg.src_bucket, cfg.src_prefix, cfg.max_list, opts.workers)
    counts = scan.counts
    if scan.error is not None or scan.truncated:
        # A partial listing must never look "complete".
        counts.failed += 1
    return counts


@dataclass
class AutoCommands:
    """Injectable step functions (keeps orchestration testable without AWS)."""

    restore: Callable[[Namespace], int] = cmd_restore
    status_fn: Callable[[AutoOptions, object | None], StatusCounts] = _default_status
    copy: Callable[[Namespace], int] = cmd_copy
    verify: Callable[[Namespace], int] = cmd_verify


def _run_step(
    fn: Callable[[Namespace], int], command: str, opts: AutoOptions, serial: str
) -> tuple[int, str]:
    """Run one CLI step; return (exit_code, new_run_id)."""
    before = set(opts.log_dir.glob("*.jsonl"))
    code = fn(_sub_args(command, opts, serial))
    added = set(opts.log_dir.glob("*.jsonl")) - before
    run_id = sorted(added)[0].stem if added else ""
    return code, run_id


def write_handoff(opts: AutoOptions, state: AutoState) -> Path:
    """Leave the download command ready for the operator."""
    opts.handoff_dir.mkdir(parents=True, exist_ok=True)
    opts.state_dir.mkdir(parents=True, exist_ok=True)
    src_prefix = opts.src_prefix or f"{opts.serial}/"
    dst_prefix = opts.dst_prefix or f"{opts.serial}/"
    # A leaf may run uncapped, but download still materializes its listing:
    # keep the handoff at the safe UI default instead of propagating 0.
    handoff_max_list = opts.max_list or 700000
    command = (
        f"uv run python -m s3_glacier_restore download --dst {_uri(opts.dst_bucket, dst_prefix)} "
        f"--serial {opts.serial} "
        f"--profile {opts.profile} --dest ./restored-{opts.serial} "
        f"--max-list {handoff_max_list}"
    )
    path = opts.handoff_dir / f"{opts.serial}-download.txt"
    path.write_text(
        "\n".join(
            [
                "RESTORE + COPY CONCLUIDOS",
                "",
                f"Alvo:    {opts.serial}",
                f"Origem:  {_uri(opts.src_bucket, src_prefix)}",
                f"Destino: {_uri(opts.dst_bucket, dst_prefix)} ({opts.storage_class})",
                f"Status:  {state.last_status or 'concluido'}",
                "",
                "Download manual (NAO executado automaticamente):",
                "",
                f"  cd {Path.cwd()}",
                f"  {command}",
                "",
                "LEMBRETE: bucket destino apaga objetos em 30 dias.",
                "",
            ]
        ),
        encoding="utf-8",
    )
    (opts.state_dir / f"{opts.serial}.done").write_text(
        f"OK {_now()} | {state.last_status}\n", encoding="utf-8"
    )
    state.handoff_file = str(path)
    return path


def _minutes(seconds: int) -> str:
    return f"{max(1, round(seconds / 60))} min"


def _sleep_with_status(
    seconds: int,
    sleep_fn: Callable[[float], None],
    serial: str,
    reason: str,
    heartbeat: int = _HEARTBEAT_SECONDS,
) -> None:
    """Sleep in chunks, printing a heartbeat so the UI never looks frozen."""
    remaining = max(0, int(seconds))
    if remaining:
        print(f"[{serial}] {reason} (~{_minutes(remaining)}).", flush=True)
    while remaining > 0:
        chunk = min(heartbeat, remaining)
        sleep_fn(chunk)
        remaining -= chunk
        if remaining > 0:
            print(f"[{serial}] {reason} - faltam ~{_minutes(remaining)}.", flush=True)


def _probe_count(s3: object, bucket: str, prefix: str, cap: int) -> tuple[int, bool]:
    """Count objects up to ``cap+1``; ``over`` means the prefix exceeds the cap."""
    limit = cap + 1 if cap > 0 else 0
    count = 0
    for page in iter_object_pages(s3, bucket, prefix, limit):  # type: ignore[arg-type]
        count += len(page.objects)
        if page.truncated:
            return count, True
    return count, False


def _discover_children(
    s3: object, bucket: str, prefix: str, max_children: int = _MAX_CHILDREN
) -> tuple[list[str], bool]:
    """Immediate subprefixes of ``prefix`` plus whether direct objects exist."""
    children: list[str] = []
    seen: set[str] = set()
    has_direct = False
    token: str | None = None
    while True:
        params: dict[str, object] = {
            "Bucket": bucket,
            "Prefix": prefix,
            "Delimiter": "/",
            "MaxKeys": 1000,
        }
        if token:
            params["ContinuationToken"] = token
        try:
            page = s3.list_objects_v2(**params)  # type: ignore[attr-defined]
        except Exception as exc:
            code, msg = split_aws_error(exc)
            raise S3ListError(code, msg) from exc
        for obj in page.get("Contents") or []:
            key = str((obj or {}).get("Key", ""))
            if key and key != prefix and not key.endswith("/"):
                has_direct = True
        for item in page.get("CommonPrefixes") or []:
            child = str((item or {}).get("Prefix", ""))
            if child and child != prefix and child not in seen:
                seen.add(child)
                children.append(child)
                if len(children) >= max_children:
                    return children, has_direct
        token = page.get("NextContinuationToken")
        if not token:
            return children, has_direct


def _child_label(base: str, rel: str, taken: dict[str, str]) -> str:
    """Deterministic, unique label for a subprefix (<=128 chars)."""
    slug = sanitize_label(rel.strip("/").replace("/", "-")) or "prefix"
    label = sanitize_label(f"{base}-{slug}") or base
    if len(label) > _LABEL_MAX:
        digest = hashlib.sha1(rel.encode("utf-8")).hexdigest()[:8]
        label = f"{label[: _LABEL_MAX - 9].rstrip('-')}-{digest}"
    if label in taken and taken[label] != rel:
        digest = hashlib.sha1(rel.encode("utf-8")).hexdigest()[:8]
        label = f"{label[: _LABEL_MAX - 9].rstrip('-')}-{digest}"
    taken[label] = rel
    return label


def _state_done(opts: AutoOptions, label: str) -> bool:
    if opts.force:
        return False
    path = opts.state_dir / f"{label}-{opts.profile}.json"
    return AutoState.load(path, label, opts.profile).status == "done"


def _plan_split(
    opts: AutoOptions,
    s3: object,
    prefix: str,
    dst_prefix: str,
    label: str,
    depth: int,
    taken: dict[str, str],
    out: list[AutoOptions],
) -> None:
    """Decide whether a prefix fits the cap, recursing into subprefixes.

    Root-level objects (outside every subprefix) get their own target with
    the child prefixes excluded, so a split never drops keys.
    """
    if _state_done(opts, label):
        out.append(
            replace(
                opts,
                serial=label,
                src_prefix=prefix,
                dst_prefix=dst_prefix,
                split=False,
                exclude_prefixes=(),
            )
        )
        return
    print(
        f"[{label}] sondando s3://{opts.src_bucket}/{prefix} "
        f"(ate {opts.split_max_objects or 'sem teto'})",
        flush=True,
    )
    _, over = _probe_count(s3, opts.src_bucket, prefix, opts.split_max_objects)
    if not over:
        out.append(
            replace(
                opts,
                serial=label,
                src_prefix=prefix,
                dst_prefix=dst_prefix,
                split=False,
                exclude_prefixes=(),
            )
        )
        return
    if depth <= 0:
        # Cannot split further: stream without a cap instead of blocking.
        print(f"[{label}] profundidade maxima: processando em streaming sem teto.", flush=True)
        out.append(
            replace(
                opts,
                serial=label,
                src_prefix=prefix,
                dst_prefix=dst_prefix,
                split=False,
                max_list=0,
                exclude_prefixes=(),
            )
        )
        return
    children, has_direct = _discover_children(s3, opts.src_bucket, prefix)
    if not children:
        print(f"[{label}] sem subpastas: processando em streaming sem teto.", flush=True)
        out.append(
            replace(
                opts,
                serial=label,
                src_prefix=prefix,
                dst_prefix=dst_prefix,
                split=False,
                max_list=0,
                exclude_prefixes=(),
            )
        )
        return
    if has_direct:
        root_label = _child_label(label, "root", taken)
        out.append(
            replace(
                opts,
                serial=root_label,
                src_prefix=prefix,
                dst_prefix=dst_prefix,
                split=False,
                max_list=0,
                exclude_prefixes=tuple(children),
            )
        )
    for child in children:
        rel = child[len(prefix) :] if child.startswith(prefix) else child
        child_label = _child_label(label, rel, taken)
        _plan_split(opts, s3, child, dst_prefix + rel, child_label, depth - 1, taken, out)


def _write_split_index(
    opts: AutoOptions, targets: list[AutoOptions], results: dict[str, int]
) -> Path:
    opts.handoff_dir.mkdir(parents=True, exist_ok=True)
    lines = [
        f"RESTORE POR SUBPREFIXO - {opts.serial}",
        f"Origem:  {_uri(opts.src_bucket, opts.src_prefix or f'{opts.serial}/')}",
        f"Destino: {_uri(opts.dst_bucket, opts.dst_prefix or f'{opts.serial}/')}",
        "",
    ]
    for target in targets:
        code = results.get(target.serial)
        status = "pendente" if code is None else ("ok" if code == EXIT_OK else f"exit={code}")
        mark = "[ok]" if status == "ok" else "[--]"
        lines.append(f"{mark} {target.serial}  ({target.src_prefix})  {status}")
        handoff = opts.handoff_dir / f"{target.serial}-download.txt"
        if handoff.exists():
            lines.append(f"     download: {handoff}")
    path = opts.handoff_dir / f"{opts.serial}-index.txt"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _safe_run(
    runner: Callable[..., int], target: AutoOptions, sleep_fn: Callable[[float], None]
) -> int:
    try:
        return runner(target, sleep_fn=sleep_fn)
    except Exception as exc:
        code, msg = split_aws_error(exc)
        print(f"[{target.serial}] ERRO inesperado: {code}: {msg}", flush=True)
        return EXIT_ERROR


def run_split(
    opts: AutoOptions,
    s3: object | None = None,
    runner: Callable[..., int] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> int:
    """Discover subprefixes and run each as an independent, resumable target."""
    if s3 is None:
        try:
            s3 = s3_client(build_session(opts.profile, opts.region), opts.region)
        except Exception as exc:
            code, _ = split_aws_error(exc)
            print(f"[{opts.serial}] ERRO: credenciais AWS indisponiveis ({code}).", flush=True)
            return EXIT_ERROR
    runner = runner or _run_auto
    src_prefix = opts.src_prefix or f"{opts.serial}/"
    dst_prefix = opts.dst_prefix or f"{opts.serial}/"
    targets: list[AutoOptions] = []
    taken: dict[str, str] = {}
    try:
        _plan_split(opts, s3, src_prefix, dst_prefix, opts.serial, opts.split_depth, taken, targets)
    except S3ListError as exc:
        print(f"[{opts.serial}] ERRO: listagem falhou ({exc.code}) - nada executado.", flush=True)
        return EXIT_BLOCKED
    if len(targets) == 1 and targets[0].serial == opts.serial:
        return _safe_run(runner, targets[0], sleep_fn)
    pending = [target for target in targets if not _state_done(target, target.serial)]
    pending_labels = {target.serial for target in pending}
    skipped = len(targets) - len(pending)
    print(
        f"[{opts.serial}] alvos={len(targets)} concluidos={skipped} pendentes={len(pending)}",
        flush=True,
    )
    results: dict[str, int] = {
        target.serial: EXIT_OK for target in targets if target.serial not in pending_labels
    }
    if pending:
        with ThreadPoolExecutor(
            max_workers=max(1, opts.max_parallel), thread_name_prefix="split"
        ) as ex:
            futures = {ex.submit(_safe_run, runner, target, sleep_fn): target for target in pending}
            for fut in as_completed(futures):
                target = futures[fut]
                results[target.serial] = fut.result()
                print(f"[{opts.serial}] {target.serial}: exit={results[target.serial]}", flush=True)
    path = _write_split_index(opts, targets, results)
    failed = sum(1 for code in results.values() if code != EXIT_OK)
    marker = opts.state_dir / f"{opts.serial}.done"
    if failed:
        with suppress(OSError):
            marker.unlink()
    else:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(f"OK {_now()} | split {len(results)} alvo(s)\n", encoding="utf-8")
    print(
        f"[{opts.serial}] SPLIT: {len(results) - failed} ok, {failed} pendente(s)/falha(s). "
        f"Indice: {path}",
        flush=True,
    )
    return EXIT_ERROR if failed else EXIT_OK


def run_auto(
    opts: AutoOptions,
    commands: AutoCommands | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> int:
    """Run the pipeline for one target, splitting by subprefix when enabled."""
    if opts.split:
        return run_split(opts, sleep_fn=sleep_fn)
    return _run_auto(opts, commands, sleep_fn)


def _run_auto(
    opts: AutoOptions,
    commands: AutoCommands | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> int:
    """Run the whole pipeline for one serial, resuming from its checkpoint."""
    commands = commands or AutoCommands()
    if not LABEL_RE.match(opts.serial or ""):
        raise ValueError(f"invalid label: {opts.serial}")
    for label, bucket, env_name in (
        ("origem", opts.src_bucket, "S3_RESTORE_SRC_BUCKET"),
        ("destino", opts.dst_bucket, "S3_RESTORE_DST_BUCKET"),
    ):
        if not bucket.strip():
            print(
                f"ERRO: bucket de {label} ausente: informe a flag ou {env_name}.",
                file=sys.stderr,
            )
            return EXIT_BLOCKED
    state_path = opts.state_dir / f"{opts.serial}-{opts.profile}.json"
    state = AutoState.load(state_path, opts.serial, opts.profile)
    if state.status == "done" and not opts.force:
        print(f"[{opts.serial}] ja concluido - nada a fazer.")
        return EXIT_OK
    if opts.force:
        state = AutoState(serial=opts.serial, profile=opts.profile)
    elif state.status == "failed":
        print(
            f"[{opts.serial}] retomando da fase {state.phase} "
            "(use --force para reiniciar do zero).",
            flush=True,
        )
    state.status = "running"
    state.error = ""

    logger = AuditLogger(
        opts.log_dir,
        make_run_id(opts.serial),
        opts.serial,
        opts.profile,
    )
    logger.log(
        "INFO",
        "auto",
        "auto:run",
        f"serial:{opts.serial}",
        "ok",
        extra={"phase": state.phase, "resume": state.attempts},
    )

    phases = PHASES[PHASES.index(state.phase) :] if state.phase in PHASES else PHASES
    for phase in phases:
        state.phase = phase
        state.attempts[phase] = state.attempts.get(phase, 0) + 1
        state.save(state_path)
        logger.log(
            "INFO",
            "auto",
            "auto:phase:start",
            f"serial:{opts.serial}",
            "ok",
            extra={"phase": phase, "attempt": state.attempts[phase]},
        )

        if phase == "restore":
            code, run_id = _run_step(commands.restore, "restore", opts, opts.serial)
            state.run_ids["restore"] = run_id
            if code != EXIT_OK:
                state.status = "failed"
                state.error = f"restore exit={code}"
                state.save(state_path)
                return EXIT_ERROR

        elif phase == "wait":
            max_polls = max(1, opts.max_polls)
            first_wait = state.attempts.get("wait", 0) == 1
            if first_wait and opts.wait_seconds > 0:
                _sleep_with_status(
                    opts.wait_seconds,
                    sleep_fn,
                    opts.serial,
                    "restore solicitado; aguardando a primeira checagem",
                )
            elif not first_wait:
                print(
                    f"[{opts.serial}] retomando a espera do restore; checando agora.",
                    flush=True,
                )
            counts = StatusCounts()
            for attempt in range(1, max_polls + 1):
                counts = commands.status_fn(opts, None)
                state.last_status = counts.summary()
                state.save(state_path)
                print(
                    f"[{opts.serial}] status {attempt}/{max_polls}: {counts.summary()}",
                    flush=True,
                )
                if counts.complete:
                    break
                if attempt < max_polls:
                    _sleep_with_status(
                        opts.poll_seconds,
                        sleep_fn,
                        opts.serial,
                        "restore em andamento; proxima checagem",
                    )
            if not counts.complete and not opts.force_copy:
                # Keep the checkpoint resumable: the next `auto` starts at wait
                # and skips the initial grace period.
                state.status = "running"
                state.phase = "wait"
                state.error = (
                    f"restore ainda em andamento apos {max_polls} checagens: {counts.summary()}"
                )
                state.save(state_path)
                logger.log(
                    "ERROR",
                    "auto",
                    "auto:phase:wait",
                    f"serial:{opts.serial}",
                    "blocked",
                    extra={"phase": "wait", "status": counts.summary()},
                )
                print(
                    f"[{opts.serial}] restore ainda em andamento apos {max_polls} checagens "
                    f"({counts.summary()}).",
                    flush=True,
                )
                print(
                    f"[{opts.serial}] checkpoint mantido: rode `auto` de novo para continuar "
                    "(nao precisa de --force).",
                    flush=True,
                )
                return EXIT_BLOCKED
            state.last_status = counts.summary() + (" [FORCE]" if opts.force_copy else "")

        elif phase == "copy":
            code, run_id = _run_step(commands.copy, "copy", opts, opts.serial)
            state.run_ids["copy"] = run_id
            if code != EXIT_OK:
                state.status = "failed"
                state.error = f"copy exit={code}"
                state.save(state_path)
                return EXIT_ERROR

        elif phase == "verify":
            code, run_id = _run_step(commands.verify, "verify", opts, opts.serial)
            state.run_ids["verify"] = run_id
            if code != EXIT_OK:
                state.status = "failed"
                state.error = f"verify exit={code} (destino nao liberado)"
                state.save(state_path)
                return EXIT_ERROR

        elif phase == "handoff":
            write_handoff(opts, state)

        state.save(state_path)
        logger.log(
            "INFO", "auto", "auto:phase:done", f"serial:{opts.serial}", "ok", extra={"phase": phase}
        )

    state.status = "done"
    state.phase = "done"
    state.save(state_path)
    logger.log(
        "INFO",
        "auto",
        "auto:run",
        f"serial:{opts.serial}",
        "ok",
        extra={"result": "done", "handoff": state.handoff_file},
    )
    print(f"[{opts.serial}] CONCLUIDO - download em: {state.handoff_file}")
    return EXIT_OK


def _resolve_target(item: str, base: AutoOptions) -> AutoOptions:
    """Resolve one batch item: plain label or ``SRC=DST`` URI pair.

    Plain labels scope to ``<base prefix><label>/`` under the base buckets
    (legacy: ``<label>/``). URI pairs carry their own buckets, prefixes and
    inferred label.
    """
    if "=" in item:
        src_raw, _, dst_raw = item.partition("=")
        src = parse_s3_location(src_raw)
        dst = parse_s3_location(dst_raw)
        return replace(
            base,
            serial=infer_label("", src.prefix, dst.prefix),
            src_bucket=src.bucket,
            src_prefix=src.prefix,
            dst_bucket=dst.bucket,
            dst_prefix=dst.prefix,
        )
    label = infer_label(item)
    return replace(
        base,
        serial=label,
        src_prefix=f"{base.src_prefix}{label}/",
        dst_prefix=f"{base.dst_prefix}{label}/",
    )


def _options_from_args(
    args: Namespace, serial: str | None = None, require_label: bool = True
) -> AutoOptions:
    src_raw = (getattr(args, "src", "") or "").strip()
    dst_raw = (getattr(args, "dst", "") or "").strip()
    if src_raw or dst_raw:
        if not src_raw or not dst_raw:
            raise ValueError("informe --src e --dst com URIs S3")
        src = parse_s3_location(src_raw)
        dst = parse_s3_location(dst_raw)
        explicit = serial or args.serial or ""
        # batch targets carry their own labels; a bare bucket (empty prefix) is
        # a valid base and must not force a label on the batch itself.
        label = infer_label(explicit, src.prefix, dst.prefix) if explicit or require_label else ""
        return AutoOptions(
            serial=label,
            profile=args.profile,
            region=args.region,
            src_bucket=src.bucket,
            src_prefix=src.prefix,
            dst_bucket=dst.bucket,
            dst_prefix=dst.prefix,
            storage_class=args.storage_class,
            tier=args.tier,
            days=args.days,
            max_list=args.max_list,
            workers=args.workers,
            wait_seconds=args.wait_seconds,
            poll_seconds=args.poll_seconds,
            max_polls=args.max_polls,
            state_dir=Path(args.state_dir),
            handoff_dir=Path(args.handoff_dir),
            log_dir=Path(args.log_dir),
            report_dir=Path(args.report_dir),
            force=args.force,
            force_copy=args.force_copy,
            dry_run=args.dry_run,
            split=args.split,
            split_max_objects=args.split_max_objects,
            split_depth=args.split_depth,
            max_parallel=args.max_parallel,
        )
    return AutoOptions(
        serial=serial or args.serial or "",
        profile=args.profile,
        region=args.region,
        src_bucket=args.src_bucket,
        dst_bucket=args.dst_bucket,
        storage_class=args.storage_class,
        tier=args.tier,
        days=args.days,
        max_list=args.max_list,
        workers=args.workers,
        wait_seconds=args.wait_seconds,
        poll_seconds=args.poll_seconds,
        max_polls=args.max_polls,
        state_dir=Path(args.state_dir),
        handoff_dir=Path(args.handoff_dir),
        log_dir=Path(args.log_dir),
        report_dir=Path(args.report_dir),
        force=args.force,
        force_copy=args.force_copy,
        dry_run=args.dry_run,
        split=args.split,
        split_max_objects=args.split_max_objects,
        split_depth=args.split_depth,
        max_parallel=args.max_parallel,
    )


def cmd_auto(args: Namespace) -> int:
    try:
        return run_auto(_options_from_args(args))
    except ValueError as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        return EXIT_BLOCKED


def cmd_batch(args: Namespace) -> int:
    try:
        base = _options_from_args(args, require_label=False)
        targets = [_resolve_target(item, base) for item in list(args.serials)]
    except ValueError as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        return EXIT_BLOCKED
    return run_batch(targets, base, max_parallel=args.max_parallel)


def run_batch(
    serials: list[str] | list[AutoOptions],
    base_opts: AutoOptions,
    max_parallel: int = 2,
    runner: Callable[[AutoOptions], int] | None = None,
) -> int:
    """Run independent targets concurrently, each with its own checkpoint.

    ``serials`` accepts plain labels or ``SRC=DST`` URI pairs (resolved
    against ``base_opts``). Pre-resolved ``AutoOptions`` lists pass through.
    """
    if serials and isinstance(serials[0], AutoOptions):
        targets = list(serials)
    else:
        targets = [_resolve_target(str(item), base_opts) for item in serials]
    runner = runner or run_auto
    results: dict[str, int] = {}
    with ThreadPoolExecutor(max_workers=max(1, max_parallel), thread_name_prefix="batch") as ex:
        futures = {ex.submit(runner, target): target.serial for target in targets}
        for fut in as_completed(futures):
            serial = futures[fut]
            results[serial] = fut.result()
            print(f"[batch] {serial}: exit={results[serial]}")
    return EXIT_ERROR if any(code != EXIT_OK for code in results.values()) else EXIT_OK
