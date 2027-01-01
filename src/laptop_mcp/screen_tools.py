"""On-demand high-FPS multi-monitor Windows screen capture (DXcam DXGI up to 120 FPS + mss).

Supports switching between individual displays (monitor=0, 1, ...) via DXGI Desktop Duplication
and combined multi-display virtual desktop (monitor=-1) via mss.
Completely inactive at startup (0% CPU / 0 extra RAM) until explicitly started.
"""

from __future__ import annotations

import asyncio
import base64
import io
import logging
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator, Literal

import mss
from PIL import Image

from laptop_mcp.safety import resolve_user_path

logger = logging.getLogger(__name__)

BackendName = Literal["auto", "dxcam", "mss"]

# Common EDID PNP vendor IDs -> friendly labels for UI monitor switcher
_EDID_VENDORS: dict[str, str] = {
    "SNY": "Sony TV",
    "SAM": "Samsung",
    "GSM": "LG",
    "LGD": "LG",
    "PHL": "Philips",
    "DEL": "Dell",
    "ACR": "Acer",
    "AUS": "ASUS",
    "ACI": "ASUS",
    "BNQ": "BenQ",
    "HWP": "HP",
    "LEN": "Lenovo",
    "AUO": "Встроенный",
    "BOE": "Встроенный",
    "CMN": "Встроенный",
    "SHP": "Sharp",
    "HIS": "Hisense",
    "TCL": "TCL",
    "AOC": "AOC",
    "MSI": "MSI",
    "VSC": "ViewSonic",
}


def _open_mss() -> Any:
    """Instantiate mss cleanly without deprecation warnings on mss >= 10."""
    cls = getattr(mss, "MSS", None)
    return cls() if cls is not None else mss.mss()


def _guess_monitor_tag(raw_mon: dict[str, Any]) -> str:
    unique_id = str(raw_mon.get("unique_id", "") or "")
    m = re.search(r"DISPLAY#([A-Z]{3})[0-9A-F]{4}#", unique_id, re.IGNORECASE)
    if m:
        code = m.group(1).upper()
        if code in _EDID_VENDORS:
            return _EDID_VENDORS[code]
    return ""


def list_monitors() -> list[dict[str, Any]]:
    """Return all active displays (index 0, 1, ...) plus combined view (index -1) when multi-monitor."""
    with _open_mss() as sct:
        raw_list = list(sct.monitors)

    if not raw_list:
        return []

    physical = raw_list[1:] if len(raw_list) > 1 else raw_list
    monitors: list[dict[str, Any]] = []
    for idx, mon in enumerate(physical):
        w = int(mon["width"])
        h = int(mon["height"])
        left = int(mon["left"])
        top = int(mon["top"])
        is_primary = bool(mon.get("is_primary", idx == 0))
        tag = _guess_monitor_tag(mon)
        parts = [f"Экран {idx + 1}", f"{w}×{h}"]
        if tag:
            parts.append(tag)
        elif is_primary:
            parts.append("Основной")
        monitors.append(
            {
                "index": idx,
                "label": " · ".join(parts),
                "width": w,
                "height": h,
                "left": left,
                "top": top,
                "is_primary": is_primary,
                "is_all": False,
                "vendor_hint": tag,
            }
        )

    if len(physical) > 1:
        v = raw_list[0]
        monitors.append(
            {
                "index": -1,
                "label": f"Все экраны · {int(v['width'])}×{int(v['height'])}",
                "width": int(v["width"]),
                "height": int(v["height"]),
                "left": int(v["left"]),
                "top": int(v["top"]),
                "is_primary": False,
                "is_all": True,
                "vendor_hint": "Virtual Desktop",
            }
        )
    return monitors


def get_monitor_rect(monitor: int) -> tuple[int, int, int, int]:
    """Return `(left, top, width, height)` in Windows Virtual Desktop pixels for `monitor`."""
    with _open_mss() as sct:
        raw_list = list(sct.monitors)
    if not raw_list:
        return (0, 0, 1920, 1080)
    if monitor < 0:
        m = raw_list[0]
    else:
        idx = monitor + 1
        if idx < len(raw_list):
            m = raw_list[idx]
        else:
            m = raw_list[1] if len(raw_list) > 1 else raw_list[0]
    return (int(m["left"]), int(m["top"]), int(m["width"]), int(m["height"]))


def _encode_jpeg_from_bgra(
    raw_bytes: Any,
    width: int,
    height: int,
    *,
    max_width: int,
    quality: int,
) -> bytes:
    """Fast C-level BGRA/BGRX -> resized JPEG encoding via Pillow."""
    img = Image.frombuffer("RGB", (width, height), raw_bytes, "raw", "BGRX", 0, 1)
    if max_width > 0 and width > max_width:
        new_h = max(1, int(height * (max_width / width)))
        img = img.resize((max_width, new_h), Image.Resampling.BILINEAR)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality, optimize=False)
    return buf.getvalue()


@dataclass(slots=True)
class StreamState:
    running: bool = False
    backend: str = "none"
    monitor: int = 0
    target_fps: int = 60
    quality: int = 70
    max_width: int = 1280
    width: int = 0
    height: int = 0
    rect_left: int = 0
    rect_top: int = 0
    capture_fps: float = 0.0
    frame_seq: int = 0
    active_viewers: int = 0
    started_at: float = 0.0
    last_error: str | None = None


class ScreenStreamManager:
    """Manages on-demand screen snapshots and high-FPS DXGI/mss capture threads."""

    def __init__(self) -> None:
        self._lifecycle_lock = threading.Lock()
        self._lock = threading.RLock()
        self._state = StreamState()
        self._gen: int = 0
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._dxcam_camera: Any = None

        self._latest_bgra: Any = None
        self._latest_w: int = 0
        self._latest_h: int = 0
        self._latest_seq: int = 0
        self._encoded_seq: int = -1
        self._encoded_jpeg: bytes = b""
        self._frame_cond = threading.Condition()

    def get_active_monitor(self) -> int:
        with self._lock:
            return self._state.monitor

    def get_capture_rect(self) -> tuple[int, int, int, int]:
        """Return `(left, top, width, height)` of the currently streamed monitor."""
        with self._lock:
            if self._state.running and self._state.width > 0 and self._state.height > 0:
                return (
                    self._state.rect_left,
                    self._state.rect_top,
                    self._state.width,
                    self._state.height,
                )
            mon = self._state.monitor
        return get_monitor_rect(mon)

    def status(self) -> dict[str, Any]:
        with self._lock:
            uptime = (
                round(time.monotonic() - self._state.started_at, 1)
                if self._state.running and self._state.started_at
                else 0.0
            )
            return {
                "running": self._state.running,
                "backend": self._state.backend,
                "monitor": self._state.monitor,
                "target_fps": self._state.target_fps,
                "capture_fps": round(self._state.capture_fps, 1),
                "quality": self._state.quality,
                "max_width": self._state.max_width,
                "source_width": self._state.width,
                "source_height": self._state.height,
                "capture_rect": {
                    "left": self._state.rect_left,
                    "top": self._state.rect_top,
                    "width": self._state.width,
                    "height": self._state.height,
                },
                "frame_seq": self._state.frame_seq,
                "active_viewers": self._state.active_viewers,
                "uptime_sec": uptime,
                "last_error": self._state.last_error,
            }

    def _stop_unlocked(self) -> bool:
        """Stop any running capture thread cleanly without holding `self._lock` during join."""
        with self._lock:
            was_running = self._state.running
            self._gen += 1
            self._stop_event.set()
            thread = self._thread
            self._thread = None

        if thread is not None and thread.is_alive():
            thread.join(timeout=3.0)

        with self._lock:
            cam = self._dxcam_camera
            self._dxcam_camera = None
            self._latest_bgra = None
            self._encoded_jpeg = b""
            self._encoded_seq = -1
            self._state.running = False
            self._state.capture_fps = 0.0

        self._release_camera_obj(cam)
        with self._frame_cond:
            self._frame_cond.notify_all()
        return was_running

    def start(
        self,
        *,
        fps: int = 60,
        quality: int = 70,
        max_width: int = 1280,
        monitor: int = 0,
        backend: BackendName = "auto",
    ) -> dict[str, Any]:
        fps = max(1, min(int(fps), 120))
        quality = max(25, min(int(quality), 95))
        max_width = max(0, min(int(max_width), 3840))
        monitor = max(-1, int(monitor))

        rect_left, rect_top, rect_w, rect_h = get_monitor_rect(monitor)

        with self._lifecycle_lock:
            self._stop_unlocked()

            stop_event = threading.Event()
            effective_backend: BackendName = "mss" if monitor < 0 else backend
            chosen_backend, cam, err = self._init_backend(effective_backend, monitor, fps)

            # Seed the first frame immediately via mss so completely static secondary monitors
            # (where DXGI Desktop Duplication waits for a screen dirty rect) render on frame 1.
            seed_bgra: Any = None
            seed_w = rect_w
            seed_h = rect_h
            seed_seq = 0
            try:
                with _open_mss() as sct:
                    mon_idx = 0 if monitor < 0 else (monitor + 1 if (monitor + 1) < len(sct.monitors) else 0)
                    grab = sct.grab(sct.monitors[mon_idx])
                    seed_w, seed_h = int(grab.width), int(grab.height)
                    seed_bgra = grab.raw
                    seed_seq = 1
            except Exception as seed_exc:
                logger.debug("Initial mss frame seed skipped: %s", seed_exc)

            with self._lock:
                self._gen += 1
                gen = self._gen
                self._stop_event = stop_event
                self._dxcam_camera = cam
                self._latest_bgra = seed_bgra
                self._latest_w = seed_w
                self._latest_h = seed_h
                self._latest_seq = seed_seq
                self._encoded_seq = -1
                self._encoded_jpeg = b""
                self._state = StreamState(
                    running=True,
                    backend=chosen_backend,
                    monitor=monitor,
                    target_fps=fps,
                    quality=quality,
                    max_width=max_width,
                    width=seed_w,
                    height=seed_h,
                    rect_left=rect_left,
                    rect_top=rect_top,
                    frame_seq=seed_seq,
                    started_at=time.monotonic(),
                    last_error=err,
                )

                thread = threading.Thread(
                    target=self._capture_loop,
                    args=(gen, stop_event, chosen_backend, cam, monitor, fps),
                    name=f"laptop-mcp-screen-{gen}",
                    daemon=True,
                )
                self._thread = thread
                thread.start()

            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline:
                with self._lock:
                    if self._state.frame_seq > 0 or not self._state.running:
                        break
                time.sleep(0.02)

            return self.status()

    def stop(self) -> dict[str, Any]:
        with self._lifecycle_lock:
            was_running = self._stop_unlocked()
            info = self.status()
            info["was_running"] = was_running
            return info

    def _init_backend(
        self, backend: BackendName, monitor: int, fps: int
    ) -> tuple[str, Any, str | None]:
        if backend in ("auto", "dxcam") and monitor >= 0:
            try:
                import dxcam

                cam = dxcam.create(
                    output_idx=monitor,
                    output_color="BGRA",
                    processor_backend="numpy",
                )
                if cam is not None:
                    cam.start(target_fps=fps, video_mode=True)
                    return "dxcam", cam, None
            except Exception as exc:
                logger.warning("DXcam init failed for monitor %s (%s); falling back to mss.", monitor, exc)
                if backend == "dxcam":
                    raise RuntimeError(f"DXcam initialization failed for monitor {monitor}: {exc}") from exc
                return "mss", None, f"dxcam fallback: {exc}"
        return "mss", None, None

    @staticmethod
    def _release_camera_obj(cam: Any) -> None:
        if cam is None:
            return
        try:
            if getattr(cam, "is_capturing", False):
                cam.stop()
        except Exception:
            pass
        try:
            cam.release()
        except Exception:
            pass

    def _capture_loop(
        self,
        gen: int,
        stop_event: threading.Event,
        backend: str,
        cam: Any,
        monitor: int,
        target_fps: int,
    ) -> None:
        interval = 1.0 / max(1, target_fps)
        fps_window_start = time.monotonic()
        fps_frames = 0

        sct: Any = None
        if backend == "mss":
            sct = _open_mss()

        try:
            while not stop_event.is_set():
                loop_start = time.monotonic()
                frame_bytes: Any = None
                w = 0
                h = 0

                try:
                    if backend == "dxcam" and cam is not None:
                        frame = cam.get_latest_frame()
                        if frame is not None:
                            h, w = int(frame.shape[0]), int(frame.shape[1])
                            frame_bytes = frame
                    elif sct is not None:
                        if monitor < 0:
                            mon_idx = 0
                        else:
                            mon_idx = monitor + 1 if (monitor + 1) < len(sct.monitors) else 0
                        grab = sct.grab(sct.monitors[mon_idx])
                        w, h = int(grab.width), int(grab.height)
                        frame_bytes = grab.raw
                except Exception as exc:
                    with self._lock:
                        if self._gen == gen:
                            self._state.last_error = str(exc)
                    if backend == "dxcam":
                        logger.warning("DXcam frame error (%s); switching to mss.", exc)
                        self._release_camera_obj(cam)
                        cam = None
                        backend = "mss"
                        with self._lock:
                            if self._gen == gen:
                                self._dxcam_camera = None
                                self._state.backend = "mss"
                        sct = _open_mss()
                    time.sleep(0.05)
                    continue

                if frame_bytes is not None and w > 0 and h > 0:
                    fps_frames += 1
                    now = time.monotonic()
                    with self._lock:
                        if self._gen != gen:
                            break
                        self._latest_bgra = frame_bytes
                        self._latest_w = w
                        self._latest_h = h
                        self._latest_seq += 1
                        self._state.frame_seq = self._latest_seq
                        self._state.width = w
                        self._state.height = h
                        elapsed = now - fps_window_start
                        if elapsed >= 0.5:
                            self._state.capture_fps = fps_frames / elapsed
                            fps_frames = 0
                            fps_window_start = now
                    with self._frame_cond:
                        self._frame_cond.notify_all()

                sleep_for = interval - (time.monotonic() - loop_start)
                if sleep_for > 0.001:
                    stop_event.wait(sleep_for)
        finally:
            if sct is not None:
                try:
                    sct.close()
                except Exception:
                    pass
            self._release_camera_obj(cam)
            with self._lock:
                if self._gen == gen:
                    self._dxcam_camera = None
                    self._state.running = False
            with self._frame_cond:
                self._frame_cond.notify_all()

    def get_latest_jpeg(self, *, wait_timeout: float = 1.0) -> bytes | None:
        """Encode and cache the latest captured frame as JPEG on demand."""
        with self._frame_cond:
            if self._latest_seq == 0 and self._state.running:
                self._frame_cond.wait(timeout=wait_timeout)

        with self._lock:
            if not self._state.running or self._latest_bgra is None:
                return None
            if self._encoded_seq == self._latest_seq and self._encoded_jpeg:
                return self._encoded_jpeg
            raw = self._latest_bgra
            w = self._latest_w
            h = self._latest_h
            seq = self._latest_seq
            max_width = self._state.max_width
            quality = self._state.quality

        jpeg = _encode_jpeg_from_bgra(raw, w, h, max_width=max_width, quality=quality)
        with self._lock:
            if seq >= self._encoded_seq:
                self._encoded_seq = seq
                self._encoded_jpeg = jpeg
        return jpeg

    def snapshot(
        self,
        *,
        monitor: int = 0,
        max_width: int = 1280,
        quality: int = 75,
        save_path: str | None = None,
        include_base64: bool = True,
    ) -> dict[str, Any]:
        """Capture a single screenshot of `monitor` (0, 1, ... or -1 for all) without starting a stream."""
        quality = max(25, min(int(quality), 95))
        max_width = max(0, min(int(max_width), 3840))
        monitor = max(-1, int(monitor))

        jpeg: bytes | None = None
        used_backend = "none"
        w = 0
        h = 0

        with self._lock:
            if (
                self._state.running
                and self._state.monitor == monitor
                and self._latest_bgra is not None
            ):
                raw = self._latest_bgra
                w, h = self._latest_w, self._latest_h
                used_backend = self._state.backend
                jpeg = _encode_jpeg_from_bgra(raw, w, h, max_width=max_width, quality=quality)

        if jpeg is None and monitor >= 0:
            try:
                import dxcam

                cam = dxcam.create(
                    output_idx=monitor,
                    output_color="BGRA",
                    processor_backend="numpy",
                )
                if cam is not None:
                    try:
                        frame = cam.grab()
                        if frame is not None:
                            h, w = int(frame.shape[0]), int(frame.shape[1])
                            jpeg = _encode_jpeg_from_bgra(
                                frame, w, h, max_width=max_width, quality=quality
                            )
                            used_backend = "dxcam"
                    finally:
                        try:
                            cam.release()
                        except Exception:
                            pass
            except Exception:
                jpeg = None

        if jpeg is None:
            with _open_mss() as sct:
                mon_idx = 0 if monitor < 0 else (monitor + 1 if (monitor + 1) < len(sct.monitors) else 0)
                grab = sct.grab(sct.monitors[mon_idx])
                w, h = int(grab.width), int(grab.height)
                jpeg = _encode_jpeg_from_bgra(
                    grab.raw, w, h, max_width=max_width, quality=quality
                )
                used_backend = "mss"

        saved_to: str | None = None
        if save_path:
            dest: Path = resolve_user_path(save_path)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(jpeg)
            saved_to = str(dest)

        result: dict[str, Any] = {
            "monitor": monitor,
            "backend": used_backend,
            "source_width": w,
            "source_height": h,
            "size_kb": round(len(jpeg) / 1024, 1),
            "saved_path": saved_to,
        }
        if include_base64:
            result["jpeg_base64"] = base64.b64encode(jpeg).decode("ascii")
        return result

    async def mjpeg_generator(self) -> AsyncIterator[bytes]:
        """Yield multipart/x-mixed-replace JPEG frames while the stream is active."""
        with self._lock:
            self._state.active_viewers += 1
        last_sent_seq = -1
        try:
            while True:
                with self._lock:
                    if not self._state.running:
                        break
                    cur_seq = self._latest_seq
                    target_fps = self._state.target_fps

                if cur_seq == last_sent_seq:
                    await asyncio.sleep(min(0.015, 0.5 / max(1, target_fps)))
                    continue

                jpeg = await asyncio.to_thread(self.get_latest_jpeg, wait_timeout=0.5)
                if not jpeg:
                    await asyncio.sleep(0.02)
                    continue

                with self._lock:
                    last_sent_seq = self._latest_seq

                header = (
                    b"--frame\r\n"
                    b"Content-Type: image/jpeg\r\n"
                    b"Content-Length: " + str(len(jpeg)).encode("ascii") + b"\r\n\r\n"
                )
                yield header + jpeg + b"\r\n"
        finally:
            with self._lock:
                self._state.active_viewers = max(0, self._state.active_viewers - 1)


VIEWER_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>laptop-mcp Live Screen</title>
  <style>
    :root { color-scheme: dark; }
    body { margin: 0; background: #0d1117; color: #e6edf3; font-family: system-ui, sans-serif; display: flex; flex-direction: column; height: 100vh; }
    header { display: flex; align-items: center; justify-content: space-between; padding: 10px 16px; background: #161b22; border-bottom: 1px solid #30363d; font-size: 14px; }
    .badge { padding: 3px 8px; border-radius: 999px; font-weight: 600; font-size: 12px; }
    .on { background: #238636; color: #fff; }
    .off { background: #6e7681; color: #fff; }
    main { flex: 1; display: grid; place-items: center; overflow: hidden; padding: 8px; }
    img { max-width: 100%; max-height: 100%; object-fit: contain; border-radius: 6px; box-shadow: 0 8px 32px rgba(0,0,0,0.5); background: #000; }
    #notice { color: #8b949e; text-align: center; line-height: 1.6; }
  </style>
</head>
<body>
  <header>
    <div><strong>laptop-mcp</strong> Live Screen · <a href="app" style="color:#58a6ff">Open Full Admin App</a></div>
    <div id="meta"><span id="badge" class="badge off">Checking...</span></div>
  </header>
  <main>
    <img id="feed" alt="Live laptop screen" style="display:none" />
    <div id="notice">Screen stream is stopped to save laptop CPU/RAM.<br/>Call <code>screen_stream_start</code> via MCP or open <a href="app" style="color:#58a6ff">Full Admin App</a>.</div>
  </main>
  <script>
    const feed = document.getElementById('feed');
    const notice = document.getElementById('notice');
    const meta = document.getElementById('meta');
    let streaming = false;
    async function poll() {
      try {
        const r = await fetch('stream_status.json', { cache: 'no-store' });
        const s = await r.json();
        if (s.running) {
          meta.innerHTML = `<span class="badge on">LIVE · M${s.monitor} · ${s.backend.toUpperCase()} · ${s.capture_fps} / ${s.target_fps} FPS · ${s.source_width}x${s.source_height}</span>`;
          if (!streaming) {
            streaming = true;
            feed.src = 'stream.mjpeg?t=' + Date.now();
            feed.style.display = 'block';
            notice.style.display = 'none';
          }
        } else {
          meta.innerHTML = `<span class="badge off">STOPPED (0% CPU)</span>`;
          if (streaming) {
            streaming = false;
            feed.removeAttribute('src');
            feed.style.display = 'none';
            notice.style.display = 'block';
          }
        }
      } catch (e) {}
    }
    poll();
    setInterval(poll, 1500);
  </script>
</body>
</html>
"""

# Global singleton manager per server process
stream_manager = ScreenStreamManager()
