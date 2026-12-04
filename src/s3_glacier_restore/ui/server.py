"""Local HTTP API for the admin/client interfaces. Binds to loopback only."""

from __future__ import annotations

import hmac
import http.client
import json
import os
import secrets
import shutil
import sys
import traceback
import webbrowser
from dataclasses import dataclass
from datetime import UTC, datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Protocol, cast
from urllib.parse import parse_qs, urlsplit

from ..credentials import CredentialBlockError
from . import auth, picker
from . import runner as default_runner
from .resources import resource_path


class RunnerLike(Protocol):
    def validate(self, block: str, dst: str, label: str) -> dict[str, object]: ...

    def list_prefixes(self, block: str, dst: str, label: str) -> dict[str, object]: ...

    def sample_heads(
        self,
        block: str,
        dst: str,
        label: str,
        prefixes: list[str],
        sample_size: int,
    ) -> dict[str, object]: ...

    def start_download(
        self,
        block: str,
        dst: str,
        label: str,
        region: str,
        prefixes: list[str],
        dest: str,
        max_list: int,
        appdata_dir: Path | None,
    ) -> str: ...

    def admin_run(self, command: str, args: list[str]) -> str: ...

    def progress(self, run_id: str) -> dict[str, object]: ...

    def cancel(self, run_id: str) -> bool: ...


@dataclass
class UIState:
    appdata: Path
    runner: RunnerLike
    admin_token: str = ""


_MAX_BODY_BYTES = 1_000_000
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost"})


class UIServer(ThreadingHTTPServer):
    def __init__(
        self,
        server_address: tuple[str, int],
        handler: type[BaseHTTPRequestHandler],
        *,
        ui: UIState,
    ) -> None:
        self.ui = ui
        super().__init__(server_address, handler)


def _default_appdata() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "s3-glacier-restore"


def build_server(
    appdata_dir: Path | None = None,
    port: int = 8765,
    runner: RunnerLike | None = None,
) -> UIServer:
    appdata = Path(appdata_dir) if appdata_dir else _default_appdata()
    appdata.mkdir(parents=True, exist_ok=True)
    state = UIState(appdata=appdata, runner=runner or default_runner)
    return UIServer(("127.0.0.1", port), UIRequestHandler, ui=state)


def existing_instance_url(appdata_dir: Path | None = None) -> str:
    """Return the URL of a healthy instance recorded in ``ui.port``."""
    appdata = Path(appdata_dir) if appdata_dir else _default_appdata()
    try:
        port = int((appdata / "ui.port").read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return ""
    if not 0 < port < 65536:
        return ""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=0.5)
    try:
        conn.request("GET", "/api/health")
        response = conn.getresponse()
        raw = response.read(4096)
        if response.status == 200 and json.loads(raw or b"{}") == {"ok": True}:
            return f"http://127.0.0.1:{port}/"
    except (OSError, ValueError, http.client.HTTPException):
        return ""
    finally:
        conn.close()
    return ""


def serve(appdata_dir: Path | None = None, port: int = 8765) -> int:
    """Bind a free loopback port, open the browser and block.

    The preferred range is only a convenience: Windows (Hyper-V/WSL) can reserve
    it entirely, making every bind fail with WSAEACCES (10013). In that case fall
    back to an OS-assigned ephemeral port instead of exiting silently.
    """
    appdata = Path(appdata_dir) if appdata_dir else _default_appdata()
    appdata.mkdir(parents=True, exist_ok=True)
    candidates = [*list(range(port, port + 11)), 0] if port > 0 else [0]
    httpd: UIServer | None = None
    last_error: OSError | None = None
    for candidate in candidates:
        try:
            httpd = build_server(appdata_dir=appdata, port=candidate)
            break
        except OSError as exc:
            last_error = exc
    if httpd is None:
        (appdata / "ui.port").unlink(missing_ok=True)
        code = getattr(last_error, "winerror", None) or getattr(last_error, "errno", "?")
        detail = f"{code}: {getattr(last_error, 'strerror', '') or last_error}"
        log_path = appdata / "ui-error.log"
        log_path.write_text(
            f"{datetime.now(UTC).isoformat()} {detail}\n",
            encoding="utf-8",
        )
        _notify_startup_error(
            "Nao foi possivel abrir a interface do S3 Glacier Restore. "
            "Feche outros programas que usam portas de rede e tente novamente. "
            f"Detalhes: {log_path}"
        )
        return 2
    (appdata / "ui-error.log").unlink(missing_ok=True)
    actual = int(httpd.server_address[1])
    (appdata / "ui.port").write_text(str(actual), encoding="ascii")
    url = f"http://127.0.0.1:{actual}/"
    if not webbrowser.open(url):
        _notify_startup_error(f"Abra a interface manualmente no navegador: {url}")
    print(f"UI: {url}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


def _notify_startup_error(message: str) -> None:
    """Surface startup failures in the windowed exe, which has no console."""
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, message, "S3 Glacier Restore", 0x10)
            return
        except Exception:
            pass
    print(f"ERRO: {message}", file=sys.stderr)


class UIRequestHandler(BaseHTTPRequestHandler):
    server_version = "s3-download-client/0.1"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: object) -> None:
        """Never log request bodies, headers, or pasted credentials."""

    @property
    def ui(self) -> UIState:
        return cast(UIServer, self.server).ui

    def _common_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'unsafe-inline' 'self'; "
            "script-src 'unsafe-inline' 'self'",
        )

    def _send_json(self, status: HTTPStatus, payload: dict[str, object]) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self._common_headers()
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _send_file(self, path: Path, content_type: str) -> None:
        if not path.is_file():
            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "arquivo ausente"})
            return
        raw = path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self._common_headers()
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _log_exception(self) -> None:
        """Persist unexpected 500s (stack only; never the request body)."""
        path = self.ui.appdata / "ui.log"
        try:
            if path.exists() and path.stat().st_size > 1_000_000:
                path.replace(path.with_name("ui.log.1"))
            with path.open("a", encoding="utf-8") as fh:
                fh.write(f"{datetime.now(UTC).isoformat()} {self.command} {self.path}\n")
                fh.write(traceback.format_exc())
                fh.write("\n")
        except OSError:
            pass

    def _host_ok(self) -> bool:
        host = self.headers.get("Host", "")
        parsed = urlsplit(f"//{host}")
        if parsed.hostname not in _LOOPBACK_HOSTS:
            return False
        if parsed.port is None:
            return True
        return parsed.port == cast(UIServer, self.server).server_address[1]

    def _origin_ok(self) -> bool:
        origin = self.headers.get("Origin", "")
        if not origin:
            return True
        parsed = urlsplit(origin)
        if parsed.scheme != "http" or parsed.hostname not in _LOOPBACK_HOSTS:
            return False
        if parsed.port is None:
            return True
        return parsed.port == cast(UIServer, self.server).server_address[1]

    def _admin_ok(self) -> bool:
        token = self.headers.get("X-Admin-Token", "")
        expected = self.ui.admin_token
        return bool(expected) and hmac.compare_digest(token, expected)

    def _content_length(self) -> int:
        try:
            return int(self.headers.get("Content-Length", "0") or "0")
        except ValueError:
            return -1

    def _content_type(self) -> str:
        return self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()

    def _read_json(self) -> dict[str, object]:
        length = self._content_length()
        raw = self.rfile.read(length) if length else b"{}"
        payload = json.loads(raw.decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("json invalido")
        return payload

    def _drain_body(self) -> None:
        length = self._content_length()
        if length > 0:
            self.rfile.read(min(length, _MAX_BODY_BYTES + 1))
        if length > _MAX_BODY_BYTES:
            self.close_connection = True

    def do_GET(self) -> None:
        if not self._host_ok():
            self._drain_body()
            self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "host invalido"})
            return
        parsed = urlsplit(self.path)
        path = parsed.path
        if path == "/api/health":
            self._send_json(HTTPStatus.OK, {"ok": True})
            return
        if path == "/api/progress":
            run_id = parse_qs(parsed.query).get("run_id", [""])[0]
            if not run_id:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "run_id ausente"})
                return
            self._send_json(HTTPStatus.OK, self.ui.runner.progress(run_id))
            return
        if path == "/":
            self._send_file(resource_path("index.html"), "text/html; charset=utf-8")
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "rota nao encontrada"})

    def do_POST(self) -> None:
        if not self._host_ok():
            self._drain_body()
            self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "host invalido"})
            return
        if not self._origin_ok():
            self._drain_body()
            self.close_connection = True
            self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "origem invalida"})
            return
        length = self._content_length()
        if length < 0 or length > _MAX_BODY_BYTES:
            self._drain_body()
            self._send_json(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                {"ok": False, "error": "corpo grande demais"},
            )
            return
        if self._content_type() != "application/json":
            self._drain_body()
            self.close_connection = True
            self._send_json(
                HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                {"ok": False, "error": "content-type deve ser application/json"},
            )
            return
        try:
            body = self._read_json()
        except (ValueError, UnicodeDecodeError):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "json invalido"})
            return
        path = urlsplit(self.path).path
        try:
            status, payload = self._dispatch(path, body)
        except CredentialBlockError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "errors": [str(exc)]})
            return
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            return
        except default_runner.SpawnError as exc:
            self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"ok": False, "error": str(exc)})
            return
        except Exception:
            self._log_exception()
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": "erro interno"}
            )
            return
        self._send_json(status, payload)

    def _dispatch(self, path: str, body: dict[str, object]) -> tuple[HTTPStatus, dict[str, object]]:
        api = self.ui.runner
        if path == "/api/admin/unlock":
            if not auth.verify_admin_password(str(body.get("password", "")), self.ui.appdata):
                return HTTPStatus.UNAUTHORIZED, {"ok": False, "error": "senha incorreta"}
            token = secrets.token_urlsafe(32)
            self.ui.admin_token = token
            return HTTPStatus.OK, {"ok": True, "token": token}
        if path in {"/api/admin/password", "/api/admin/run"} and not self._admin_ok():
            return HTTPStatus.UNAUTHORIZED, {
                "ok": False,
                "error": "sessao admin expirada; desbloqueie de novo",
            }
        if path == "/api/admin/password":
            password = str(body.get("password", ""))
            confirm = str(body.get("confirm", ""))
            if password != confirm:
                return HTTPStatus.BAD_REQUEST, {"ok": False, "error": "senhas nao conferem"}
            auth.set_admin_password(password, self.ui.appdata)
            return HTTPStatus.OK, {"ok": True}
        if path == "/api/admin/run":
            command = str(body.get("command", ""))
            args = [str(arg) for arg in cast(list[object], body.get("args", []))]
            return HTTPStatus.OK, {"ok": True, "run_id": api.admin_run(command, args)}
        if path == "/api/validate-credentials":
            result = api.validate(
                str(body.get("block", "")), str(body.get("dst", "")), str(body.get("label", ""))
            )
            if result.get("ok") is False:
                return HTTPStatus.BAD_REQUEST, result
            return HTTPStatus.OK, result
        if path == "/api/list-prefixes":
            result = api.list_prefixes(
                str(body.get("block", "")), str(body.get("dst", "")), str(body.get("label", ""))
            )
            if "errors" in result:
                return HTTPStatus.BAD_REQUEST, result
            return HTTPStatus.OK, result
        if path == "/api/sample-heads":
            result = api.sample_heads(
                str(body.get("block", "")),
                str(body.get("dst", "")),
                str(body.get("label", "")),
                [str(p) for p in cast(list[object], body.get("prefixes", []))],
                int(body.get("sample_size", 5)),
            )
            if "errors" in result:
                return HTTPStatus.BAD_REQUEST, result
            return HTTPStatus.OK, result
        if path == "/api/check-destination":
            return HTTPStatus.OK, self._disk_info(
                str(body.get("path", "")), int(body.get("required_bytes", 0))
            )
        if path == "/api/pick-folder":
            return HTTPStatus.OK, {"ok": True, "path": picker.pick_folder()}
        if path == "/api/download":
            dest = str(body.get("dest", ""))
            required = int(body.get("required_bytes", 0))
            disk = self._disk_info(dest, required)
            if not disk["ok"]:
                return HTTPStatus.CONFLICT, {"ok": False, "error": "espaco insuficiente no destino"}
            run_id = api.start_download(
                str(body.get("block", "")),
                str(body.get("dst", "")),
                str(body.get("label", "")),
                str(body.get("region", "")),
                [str(p) for p in cast(list[object], body.get("prefixes", []))],
                dest,
                int(body.get("max_list", 700000)),
                self.ui.appdata,
            )
            return HTTPStatus.OK, {"ok": True, "run_id": run_id}
        if path == "/api/cancel":
            return HTTPStatus.OK, {"ok": api.cancel(str(body.get("run_id", "")))}
        return HTTPStatus.NOT_FOUND, {"ok": False, "error": "rota nao encontrada"}

    def _disk_info(self, dest: str, required_bytes: int) -> dict[str, object]:
        target = Path(dest)
        probe = target if target.exists() else target.parent
        if not probe.exists():
            raise ValueError("destino invalido")
        free = shutil.disk_usage(str(probe)).free
        return {
            "exists": target.exists(),
            "free_bytes": free,
            "ok": free >= required_bytes * 1.10,
        }
