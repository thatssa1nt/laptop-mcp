/* Laptop Remote Admin Console client logic */
(() => {
  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));

  // Derive base prefix (works for both /s/<TOKEN>/app and /app)
  const basePrefix = window.location.pathname.replace(/\/app\/?$/, "");
  const apiUrl = (path) => `${basePrefix}/${path.replace(/^\//, "")}`;
  const wsUrl = (path) => {
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    return `${proto}//${window.location.host}${basePrefix}/${path.replace(/^\//, "")}`;
  };

  let streamRunning = false;
  let selectedMonitor = 0;
  let activeStreamMonitor = 0;
  let availableMonitors = [];
  let inputWs = null;
  let currentDir = "C:\\";
  let lastProcesses = [];
  const cmdHistory = [];
  let historyIdx = -1;
  let currentEditorPath = "";
  let toastTimer = null;

  // --- Notifications (popover="manual" + ariaNotify/live region fallback) ---
  function notify(message, isError = false) {
    const box = $("#toast-box");
    const live = $("#sr-live");
    box.textContent = message;
    box.classList.toggle("error", isError);
    if (typeof box.showPopover === "function") {
      try { box.showPopover(); } catch {}
    } else {
      box.style.display = "block";
    }
    if (typeof document.ariaNotify === "function") {
      try { document.ariaNotify(message); } catch {}
    } else if (live) {
      live.textContent = message;
    }
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      if (typeof box.hidePopover === "function") {
        try { box.hidePopover(); } catch {}
      } else {
        box.style.display = "none";
      }
    }, 3200);
  }

  // --- Native <dialog> confirmation helper ---
  function confirmAction(message, title = "Подтверждение действия") {
    return new Promise((resolve) => {
      const dlg = $("#confirm-dialog");
      $("#confirm-title").textContent = title;
      $("#confirm-message").textContent = message;
      const onClose = () => {
        const confirmed = dlg.returnValue === "confirm";
        dlg.returnValue = "";
        dlg.removeEventListener("close", onClose);
        resolve(confirmed);
      };
      dlg.addEventListener("close", onClose);
      dlg.showModal();
    });
  }

  async function apiJson(path, options = {}) {
    const res = await fetch(apiUrl(path), {
      cache: "no-store",
      ...options,
      headers: {
        ...(options.body && !(options.body instanceof FormData)
          ? { "Content-Type": "application/json" }
          : {}),
        ...(options.headers || {}),
      },
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.error || `HTTP ${res.status}`);
    }
    return data;
  }

  // --- Navigation ---
  function switchView(name) {
    $$(".rail-item").forEach((btn) => {
      if (btn.dataset.view === name) {
        btn.setAttribute("aria-current", "page");
      } else {
        btn.removeAttribute("aria-current");
      }
    });
    $$(".view").forEach((v) => {
      v.hidden = v.id !== `view-${name}`;
    });
    if (name === "files") loadFiles(currentDir);
    if (name === "system") {
      loadProcesses();
      loadStartup();
    }
    if (name === "terminal") $("#term-cmd").focus();
  }

  $$(".rail-item").forEach((btn) => {
    btn.addEventListener("click", () => switchView(btn.dataset.view));
  });

  // --- Telemetry & Overview ---
  function setMeter(barSel, valSel, pct, label) {
    const bar = $(barSel);
    const clamped = Math.max(0, Math.min(100, Number(pct) || 0));
    bar.style.width = `${clamped}%`;
    bar.classList.toggle("warn", clamped >= 75 && clamped < 90);
    bar.classList.toggle("danger", clamped >= 90);
    $(valSel).textContent = label;
  }

  async function loadOverview() {
    try {
      const ov = await apiJson("api/overview");
      $("#conn-dot").className = "status-dot online";
      $("#host-title").textContent = ov.hostname || "Ноутбук";
      $("#admin-badge").hidden = !ov.is_admin;
      const cpuName = ov.windows_details?.cpu_model?.Name || "";
      $("#os-meta").textContent = `${cpuName.replace(/\(R\)|\(TM\)|CPU /g, "").trim()} · аптайм ${ov.uptime_hours}ч`;

      setMeter("#m-cpu-bar", "#m-cpu-val", ov.cpu.usage_percent, `${ov.cpu.usage_percent}%`);
      setMeter("#m-ram-bar", "#m-ram-val", ov.ram.used_percent, `${ov.ram.used_gb}/${ov.ram.total_gb} ГБ`);
      const diskC = (ov.disks || []).find((d) => d.mountpoint.toUpperCase().startsWith("C:"));
      if (diskC) {
        setMeter("#m-disk-bar", "#m-disk-val", diskC.used_percent, `${diskC.free_gb} ГБ своб.`);
      }

      // Sync monitors and stream status badge
      if (Array.isArray(ov.monitors)) renderMonitorSwitcher(ov.monitors);
      if (ov.stream) syncStreamUi(ov.stream);

      // Hardware sidebar
      const hw = $("#hw-details");
      if (hw) {
        const pf = ov.windows_details?.pagefiles?.[0];
        const pd = ov.windows_details?.physical_disks?.[0];
        const rows = [
          ["Хост", ov.hostname],
          ["Права", ov.is_admin ? "Administrator" : "User"],
          ["ОЗУ", `${ov.ram.available_gb} ГБ своб. / ${ov.ram.total_gb} ГБ`],
          ["Подкачка", pf ? `${pf.Name} (${pf.AllocatedBaseSize} МБ)` : `${ov.swap_pagefile.total_gb} ГБ`],
          ["Диск", pd ? `${pd.MediaType} ${pd.SizeGB} ГБ (${pd.HealthStatus})` : "—"],
          ...((ov.disks || []).map((d) => [d.device, `${d.free_gb} / ${d.total_gb} ГБ своб.`])),
        ];
        hw.innerHTML = rows
          .map(([k, v]) => `<dt>${escapeHtml(String(k))}</dt><dd>${escapeHtml(String(v))}</dd>`)
          .join("");
      }
    } catch {
      $("#conn-dot").className = "status-dot offline";
    }
  }

  function escapeHtml(s) {
    return s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }

  function renderMonitorSwitcher(monitors) {
    if (!monitors || !monitors.length) return;
    availableMonitors = monitors;
    const container = $("#monitor-switcher");
    if (!container) return;

    if (!monitors.some((m) => m.index === selectedMonitor)) {
      selectedMonitor = monitors[0].index;
    }

    container.innerHTML = "";
    for (const m of monitors) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "seg-btn";
      btn.dataset.monitor = String(m.index);
      btn.setAttribute("aria-pressed", String(m.index === selectedMonitor));
      btn.textContent = m.label;
      btn.title = `${m.label} (${m.left}, ${m.top})`;
      btn.addEventListener("click", () => selectMonitor(m.index));
      container.appendChild(btn);
    }
  }

  async function selectMonitor(index) {
    selectedMonitor = index;
    $$("#monitor-switcher .seg-btn").forEach((b) => {
      b.setAttribute("aria-pressed", String(Number(b.dataset.monitor) === selectedMonitor));
    });
    const monInfo = availableMonitors.find((m) => m.index === selectedMonitor);
    if (!streamRunning) {
      notify(`Выбран: ${monInfo ? monInfo.label : `Экран ${index + 1}`}`);
      return;
    }
    try {
      const st = await apiJson("api/stream/start", {
        method: "POST",
        body: JSON.stringify({
          monitor: selectedMonitor,
          fps: Number($("#sel-fps").value),
          quality: Number($("#sel-quality").value),
          max_width: Number($("#sel-width").value),
        }),
      });
      syncStreamUi(st, true);
      $("#screen-stage").focus();
      notify(`Переключено на: ${monInfo ? monInfo.label : `Экран ${index + 1}`} (${st.backend})`);
    } catch (err) {
      notify(`Не удалось переключить экран: ${err.message}`, true);
    }
  }

  // --- Remote Screen Stream + Low-Latency WebSocket Control ---
  function syncStreamUi(st, forceReloadFeed = false) {
    const btn = $("#btn-stream-toggle");
    const meta = $("#stream-meta");
    const img = $("#screen-img");
    const empty = $("#screen-empty");
    const wasRunning = streamRunning;
    const prevMon = activeStreamMonitor;
    streamRunning = Boolean(st.running);

    if (streamRunning) {
      activeStreamMonitor = typeof st.monitor === "number" ? st.monitor : selectedMonitor;
      selectedMonitor = activeStreamMonitor;
      $$("#monitor-switcher .seg-btn").forEach((b) => {
        b.setAttribute("aria-pressed", String(Number(b.dataset.monitor) === selectedMonitor));
      });
      const monLabel = activeStreamMonitor < 0 ? "ВСЕ" : `ЭКРАН ${activeStreamMonitor + 1}`;
      btn.textContent = "Остановить экран";
      btn.classList.remove("btn-primary");
      btn.classList.add("btn-danger");
      meta.textContent = `LIVE · ${monLabel} · ${(st.backend || "").toUpperCase()} · ${st.capture_fps}/${st.target_fps} FPS · ${st.source_width}×${st.source_height}`;
      meta.classList.add("pill-live");
      if (forceReloadFeed || !wasRunning || prevMon !== activeStreamMonitor || !img.getAttribute("src")) {
        img.src = apiUrl(`stream.mjpeg?m=${activeStreamMonitor}&t=${Date.now()}`);
      }
      img.hidden = false;
      empty.hidden = true;
      ensureInputWs();
    } else {
      btn.textContent = "Включить экран";
      btn.classList.remove("btn-danger");
      btn.classList.add("btn-primary");
      meta.textContent = "ВЫКЛ · 0% CPU";
      meta.classList.remove("pill-live");
      img.removeAttribute("src");
      img.hidden = true;
      empty.hidden = false;
      closeInputWs();
    }
  }

  function ensureInputWs() {
    if (inputWs && (inputWs.readyState === WebSocket.OPEN || inputWs.readyState === WebSocket.CONNECTING)) {
      return;
    }
    inputWs = new WebSocket(wsUrl("ws/input"));
    inputWs.onclose = () => { inputWs = null; };
  }

  function closeInputWs() {
    if (inputWs) {
      try { inputWs.close(); } catch {}
      inputWs = null;
    }
  }

  function sendWs(payload) {
    if (!$("#chk-control").checked || !streamRunning) return;
    if (!inputWs || inputWs.readyState !== WebSocket.OPEN) {
      ensureInputWs();
      return;
    }
    inputWs.send(JSON.stringify(payload));
  }

  $("#btn-stream-toggle").addEventListener("click", async () => {
    const btn = $("#btn-stream-toggle");
    btn.disabled = true;
    try {
      if (streamRunning) {
        const st = await apiJson("api/stream/stop", { method: "POST" });
        syncStreamUi(st);
        notify("Стрим экрана остановлен (0% CPU)");
      } else {
        const st = await apiJson("api/stream/start", {
          method: "POST",
          body: JSON.stringify({
            monitor: selectedMonitor,
            fps: Number($("#sel-fps").value),
            quality: Number($("#sel-quality").value),
            max_width: Number($("#sel-width").value),
          }),
        });
        syncStreamUi(st, true);
        $("#screen-stage").focus();
        notify(`Экран запущен (${st.backend}, ${st.target_fps} FPS)`);
      }
    } catch (err) {
      notify(`Ошибка стрима: ${err.message}`, true);
    } finally {
      btn.disabled = false;
    }
  });

  // Restart stream automatically if FPS/quality/width changed while live
  ["#sel-fps", "#sel-quality", "#sel-width"].forEach((sel) => {
    $(sel).addEventListener("change", async () => {
      if (!streamRunning) return;
      try {
        const st = await apiJson("api/stream/start", {
          method: "POST",
          body: JSON.stringify({
            monitor: selectedMonitor,
            fps: Number($("#sel-fps").value),
            quality: Number($("#sel-quality").value),
            max_width: Number($("#sel-width").value),
          }),
        });
        syncStreamUi(st, true);
      } catch (err) {
        notify(err.message, true);
      }
    });
  });

  $("#btn-fullscreen").addEventListener("click", () => {
    const stage = $("#screen-stage");
    if (document.fullscreenElement) {
      document.exitFullscreen().catch(() => {});
    } else {
      stage.requestFullscreen?.().catch(() => {});
    }
  });

  // Compute accurate normalized (0..1) coordinates inside object-fit: contain <img>
  function getNormCoords(event) {
    const img = $("#screen-img");
    const rect = img.getBoundingClientRect();
    const natW = img.naturalWidth || 1366;
    const natH = img.naturalHeight || 768;
    const scale = Math.min(rect.width / natW, rect.height / natH);
    const drawnW = natW * scale;
    const drawnH = natH * scale;
    const offsetX = rect.left + (rect.width - drawnW) / 2;
    const offsetY = rect.top + (rect.height - drawnH) / 2;
    const x = (event.clientX - offsetX) / drawnW;
    const y = (event.clientY - offsetY) / drawnH;
    if (x < 0 || x > 1 || y < 0 || y > 1) return null;
    return { x, y };
  }

  const mouseBtnName = (btn) => (btn === 2 ? "right" : btn === 1 ? "middle" : "left");
  let lastMoveSent = 0;
  const screenImg = $("#screen-img");
  const screenStage = $("#screen-stage");

  screenImg.addEventListener("contextmenu", (e) => e.preventDefault());

  screenImg.addEventListener("pointermove", (e) => {
    if (!streamRunning || !$("#chk-control").checked) return;
    const now = performance.now();
    if (now - lastMoveSent < 16) return; // ~60 Hz mouse move throttling
    lastMoveSent = now;
    const pos = getNormCoords(e);
    if (pos) sendWs({ type: "mouse", action: "move", x: pos.x, y: pos.y, monitor: selectedMonitor });
  });

  screenImg.addEventListener("pointerdown", (e) => {
    if (!streamRunning || !$("#chk-control").checked) return;
    e.preventDefault();
    screenStage.focus();
    const pos = getNormCoords(e);
    if (pos) {
      sendWs({ type: "mouse", action: "down", button: mouseBtnName(e.button), x: pos.x, y: pos.y, monitor: selectedMonitor });
    }
  });

  screenImg.addEventListener("pointerup", (e) => {
    if (!streamRunning || !$("#chk-control").checked) return;
    e.preventDefault();
    const pos = getNormCoords(e);
    if (pos) {
      sendWs({ type: "mouse", action: "up", button: mouseBtnName(e.button), x: pos.x, y: pos.y, monitor: selectedMonitor });
    }
  });

  screenImg.addEventListener("wheel", (e) => {
    if (!streamRunning || !$("#chk-control").checked) return;
    e.preventDefault();
    const pos = getNormCoords(e);
    const delta = e.deltaY < 0 ? 120 : -120;
    sendWs({ type: "scroll", delta, x: pos?.x, y: pos?.y, monitor: selectedMonitor });
  }, { passive: false });

  // Windows DisplaySwitch (Win+P) mode selector
  $("#sel-display-mode").addEventListener("change", async (e) => {
    const mode = e.target.value;
    e.target.value = "";
    if (!mode) return;
    try {
      const res = await apiJson("api/display_mode", {
        method: "POST",
        body: JSON.stringify({ mode }),
      });
      if (Array.isArray(res.monitors)) renderMonitorSwitcher(res.monitors);
      if (streamRunning) {
        await selectMonitor(selectedMonitor);
      }
      notify(`Режим дисплеев переключён (${mode})`);
    } catch (err) {
      notify(`Ошибка переключения дисплеев: ${err.message}`, true);
    }
  });

  // Direct keyboard control when screen stage has focus
  screenStage.addEventListener("keydown", (e) => {
    if (!streamRunning || !$("#chk-control").checked) return;
    if (e.isComposing || e.keyCode === 229) return;
    // Ignore pure modifier presses so combos work cleanly
    if (["Shift", "Control", "Alt", "Meta"].includes(e.key)) return;
    e.preventDefault();
    sendWs({
      type: "key",
      action: "press",
      key: e.key,
      ctrl: e.ctrlKey,
      alt: e.altKey,
      shift: e.shiftKey,
      meta: e.metaKey,
    });
  });

  // Hotkey chips
  $$("[data-hotkey]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const keys = btn.dataset.hotkey.split(",");
      try {
        await apiJson("api/hotkey", { method: "POST", body: JSON.stringify({ keys }) });
      } catch (err) {
        notify(err.message, true);
      }
    });
  });

  $("#btn-quick-paste").addEventListener("click", async () => {
    try {
      const text = await navigator.clipboard.readText();
      if (!text) {
        notify("Буфер обмена ПК пуст");
        return;
      }
      await apiJson("api/clipboard", { method: "POST", body: JSON.stringify({ text, paste: true }) });
      notify("Вставлено на ноутбуке");
    } catch (err) {
      notify(`Не удалось прочитать буфер ПК: ${err.message}`, true);
    }
  });

  $("#quick-type-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const inp = $("#quick-type-input");
    const text = inp.value;
    if (!text) return;
    try {
      if (inputWs && inputWs.readyState === WebSocket.OPEN) {
        inputWs.send(JSON.stringify({ type: "text", text }));
        inputWs.send(JSON.stringify({ type: "key", action: "press", key: "Enter" }));
      } else {
        await apiJson("api/clipboard", { method: "POST", body: JSON.stringify({ text, paste: true }) });
      }
      inp.value = "";
      notify("Текст отправлен");
    } catch (err) {
      notify(err.message, true);
    }
  });

  // Auto-stop DXcam stream when user closes window so laptop uses 0% CPU when idle
  window.addEventListener("pagehide", () => {
    if (streamRunning && navigator.sendBeacon) {
      navigator.sendBeacon(apiUrl("api/stream/stop"), "{}");
    }
  });

  // --- Admin Terminal ---
  $("#sel-shell").addEventListener("change", () => {
    $("#term-prompt").textContent = $("#sel-shell").value === "cmd" ? "CMD Admin>" : "PS Admin>";
  });

  function appendTerm(text) {
    const out = $("#term-out");
    out.textContent += text;
    out.scrollTop = out.scrollHeight;
  }

  async function runTermCommand(cmd) {
    const shell = $("#sel-shell").value;
    const runBtn = $("#btn-term-run");
    runBtn.disabled = true;
    appendTerm(`\n${shell === "cmd" ? "CMD>" : "PS>"} ${cmd}\n`);
    try {
      const res = await apiJson("api/cmd", {
        method: "POST",
        body: JSON.stringify({ command: cmd, shell, timeout_seconds: 120 }),
      });
      if (res.stdout) appendTerm(res.stdout + (res.stdout.endsWith("\n") ? "" : "\n"));
      if (res.stderr) appendTerm(`[stderr]\n${res.stderr}\n`);
      if (res.timed_out) appendTerm("[timeout]\n");
      appendTerm(`(exit=${res.exit_code}, ${res.duration_sec}s)\n`);
    } catch (err) {
      appendTerm(`[error] ${err.message}\n`);
    } finally {
      runBtn.disabled = false;
    }
  }

  $("#term-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const inp = $("#term-cmd");
    const cmd = inp.value.trim();
    if (!cmd) return;
    cmdHistory.unshift(cmd);
    historyIdx = -1;
    inp.value = "";
    runTermCommand(cmd);
  });

  // IME-safe Enter & history navigation
  $("#term-cmd").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (e.isComposing || e.keyCode === 229)) {
      e.preventDefault();
      return;
    }
    if (e.key === "ArrowUp" && cmdHistory.length) {
      e.preventDefault();
      historyIdx = Math.min(cmdHistory.length - 1, historyIdx + 1);
      e.target.value = cmdHistory[historyIdx];
    } else if (e.key === "ArrowDown") {
      e.preventDefault();
      historyIdx = Math.max(-1, historyIdx - 1);
      e.target.value = historyIdx === -1 ? "" : cmdHistory[historyIdx];
    }
  });

  $$("[data-preset]").forEach((btn) => {
    btn.addEventListener("click", () => runTermCommand(btn.dataset.preset));
  });
  $("#btn-term-clear").addEventListener("click", () => { $("#term-out").textContent = ""; });

  // --- File Manager ---
  async function loadFiles(path) {
    currentDir = path;
    $("#path-input").value = path;
    const sort = $("#sel-file-sort").value;
    const tbody = $("#files-tbody");
    tbody.innerHTML = '<tr><td colspan="4" class="muted">Загрузка...</td></tr>';
    try {
      const data = await apiJson(`api/files?path=${encodeURIComponent(path)}&sort=${encodeURIComponent(sort)}`);
      currentDir = data.path;
      $("#path-input").value = data.path;

      if (!data.entries.length) {
        tbody.innerHTML = '<tr><td colspan="4" class="muted">Папка пуста</td></tr>';
        return;
      }

      tbody.innerHTML = "";
      for (const item of data.entries) {
        const tr = document.createElement("tr");
        const isDir = item.type === "dir";
        const sizeLabel = isDir ? "Папка" : item.size_mb >= 1 ? `${item.size_mb.toFixed(1)} МБ` : `${(item.size_bytes / 1024).toFixed(1)} КБ`;
        const mod = (item.modified || "").replace("T", " ").slice(0, 16);

        tr.innerHTML = `
          <td>${isDir ? `<button type="button" class="dir-link" data-open-dir="${escapeHtml(item.path)}">${escapeHtml(item.name)}/</button>` : `<span class="mono">${escapeHtml(item.name)}</span>`}</td>
          <td class="num mono">${sizeLabel}</td>
          <td class="mono muted">${escapeHtml(mod)}</td>
          <td class="actions-col"></td>
        `;

        const actionsTd = tr.querySelector(".actions-col");
        if (!isDir) {
          const editBtn = document.createElement("button");
          editBtn.type = "button";
          editBtn.className = "btn btn-ghost btn-sm";
          editBtn.textContent = "Правка";
          editBtn.addEventListener("click", () => openEditor(item.path));

          const dlLink = document.createElement("a");
          dlLink.className = "btn btn-ghost btn-sm";
          dlLink.textContent = "Скачать";
          dlLink.href = apiUrl(`api/files/download?path=${encodeURIComponent(item.path)}`);
          dlLink.style.textDecoration = "none";
          actionsTd.append(editBtn, " ", dlLink, " ");
        }

        const delBtn = document.createElement("button");
        delBtn.type = "button";
        delBtn.className = "btn btn-danger btn-sm";
        delBtn.textContent = "Удалить";
        delBtn.addEventListener("click", async () => {
          const ok = await confirmAction(`Удалить ${isDir ? "папку целиком" : "файл"}:\n${item.path}?`, "Удаление");
          if (!ok) return;
          try {
            await apiJson("api/files/delete", {
              method: "POST",
              body: JSON.stringify({ path: item.path, recursive: isDir }),
            });
            notify(`Удалено: ${item.name}`);
            loadFiles(currentDir);
          } catch (err) {
            notify(err.message, true);
          }
        });
        actionsTd.append(delBtn);

        const dirLink = tr.querySelector("[data-open-dir]");
        if (dirLink) {
          dirLink.addEventListener("click", () => loadFiles(dirLink.dataset.openDir));
        }
        tbody.appendChild(tr);
      }
    } catch (err) {
      tbody.innerHTML = `<tr><td colspan="4" class="muted">${escapeHtml(err.message)}</td></tr>`;
    }
  }

  $$("[data-path]").forEach((btn) => {
    btn.addEventListener("click", () => loadFiles(btn.dataset.path));
  });

  $("#path-form").addEventListener("submit", (e) => {
    e.preventDefault();
    loadFiles($("#path-input").value.trim() || "C:\\");
  });
  $("#sel-file-sort").addEventListener("change", () => loadFiles(currentDir));

  $("#btn-path-up").addEventListener("click", () => {
    const cleaned = currentDir.replace(/[\\/]+$/, "");
    const idx = cleaned.lastIndexOf("\\");
    if (idx <= 2) {
      loadFiles(cleaned.slice(0, 2) + "\\");
    } else {
      loadFiles(cleaned.slice(0, idx));
    }
  });

  $("#file-upload-input").addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    const form = new FormData();
    form.append("file", file);
    try {
      const res = await apiJson(`api/files/upload?dir=${encodeURIComponent(currentDir)}`, {
        method: "POST",
        body: form,
      });
      notify(`Загружено на ноут: ${res.path}`);
      loadFiles(currentDir);
    } catch (err) {
      notify(`Ошибка загрузки: ${err.message}`, true);
    } finally {
      e.target.value = "";
    }
  });

  // Inline File Editor Modal
  async function openEditor(filePath) {
    try {
      const data = await apiJson(`api/files/read?path=${encodeURIComponent(filePath)}`);
      currentEditorPath = data.path;
      $("#editor-title").textContent = data.path;
      $("#editor-textarea").value = data.content || "";
      $("#editor-meta").textContent = `${data.encoding} · ${data.total_lines} строк${data.truncated ? " (обрезано)" : ""}`;
      $("#editor-dialog").showModal();
    } catch (err) {
      notify(`Не удалось открыть: ${err.message}`, true);
    }
  }

  $("#btn-editor-close").addEventListener("click", () => $("#editor-dialog").close());
  $("#btn-editor-save").addEventListener("click", async () => {
    if (!currentEditorPath) return;
    try {
      const res = await apiJson("api/files/write", {
        method: "POST",
        body: JSON.stringify({ path: currentEditorPath, content: $("#editor-textarea").value, backup: true }),
      });
      notify(`Сохранено (${res.bytes_written} Б)`);
      $("#editor-dialog").close();
    } catch (err) {
      notify(err.message, true);
    }
  });

  // --- Processes & Startup ---
  function renderProcesses() {
    const q = ($("#proc-search").value || "").trim().toLowerCase();
    const tbody = $("#proc-tbody");
    const filtered = lastProcesses.filter(
      (p) => !q || p.name.toLowerCase().includes(q) || String(p.pid).includes(q)
    );
    tbody.innerHTML = "";
    for (const p of filtered) {
      const tr = document.createElement("tr");
      const io = (p.io_read_mb + p.io_write_mb).toFixed(1);
      tr.innerHTML = `
        <td class="mono" title="${escapeHtml(p.cmdline || p.exe || "")}">${escapeHtml(p.name)}</td>
        <td class="num mono muted">${p.pid}</td>
        <td class="num mono">${p.memory_mb.toFixed(1)} МБ</td>
        <td class="num mono">${p.cpu_percent.toFixed(1)}%</td>
        <td class="num mono muted">${io} МБ</td>
        <td class="actions-col"></td>
      `;
      const killBtn = document.createElement("button");
      killBtn.type = "button";
      killBtn.className = "btn btn-danger btn-sm";
      killBtn.textContent = "Завершить";
      killBtn.addEventListener("click", async () => {
        const ok = await confirmAction(`Завершить процесс ${p.name} (PID ${p.pid})?`, "Завершение процесса");
        if (!ok) return;
        try {
          await apiJson("api/processes/kill", { method: "POST", body: JSON.stringify({ pid: p.pid, force: true }) });
          notify(`Процесс ${p.name} завершён`);
          loadProcesses();
        } catch (err) {
          notify(err.message, true);
        }
      });
      tr.querySelector(".actions-col").append(killBtn);
      tbody.appendChild(tr);
    }
  }

  async function loadProcesses() {
    const sort = $("#sel-proc-sort").value;
    try {
      const data = await apiJson(`api/processes?sort=${encodeURIComponent(sort)}&limit=60`);
      lastProcesses = data.processes || [];
      $("#proc-summary").textContent = `Всего процессов: ${data.total_processes}`;
      renderProcesses();
    } catch (err) {
      notify(err.message, true);
    }
  }

  async function loadStartup() {
    try {
      const data = await apiJson("api/startup");
      const ul = $("#startup-list");
      const items = [
        ...(data.registry_run || []).map((r) => `<strong>${escapeHtml(r.Name)}</strong><br/><span class="muted mono">${escapeHtml(r.Command)}</span>`),
        ...(data.scheduled_tasks || []).map((t) => `<strong>[Задача] ${escapeHtml(t.TaskName)}</strong><br/><span class="muted mono">${escapeHtml(t.Actions)}</span>`),
      ];
      ul.innerHTML = items.length ? items.map((h) => `<li>${h}</li>`).join("") : '<li class="muted">Нет записей</li>';
    } catch {}
  }

  $("#proc-search").addEventListener("input", renderProcesses);
  $("#sel-proc-sort").addEventListener("change", loadProcesses);
  $("#btn-proc-refresh").addEventListener("click", () => { loadProcesses(); loadOverview(); });

  // --- Clipboard & Power ---
  $("#btn-clip-read").addEventListener("click", async () => {
    try {
      const data = await apiJson("api/clipboard");
      $("#clip-text").value = data.text || "";
      notify(`Прочитано ${data.length} симв.`);
    } catch (err) {
      notify(err.message, true);
    }
  });

  $("#btn-clip-send").addEventListener("click", async () => {
    try {
      await apiJson("api/clipboard", { method: "POST", body: JSON.stringify({ text: $("#clip-text").value }) });
      notify("Скопировано в буфер обмена ноутбука");
    } catch (err) {
      notify(err.message, true);
    }
  });

  $("#btn-clip-paste").addEventListener("click", async () => {
    try {
      await apiJson("api/clipboard", { method: "POST", body: JSON.stringify({ text: $("#clip-text").value, paste: true }) });
      notify("Отправлено и вставлено (Ctrl+V)");
    } catch (err) {
      notify(err.message, true);
    }
  });

  $$("[data-power]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const ok = await confirmAction(btn.dataset.label, "Системное действие (Admin)");
      if (!ok) return;
      try {
        const res = await apiJson("api/power", { method: "POST", body: JSON.stringify({ action: btn.dataset.power }) });
        notify(res.free_c_gb ? `Temp очищен, свободно C: ${res.free_c_gb} ГБ` : `Выполнено: ${btn.textContent}`);
        setTimeout(loadOverview, 1500);
      } catch (err) {
        notify(err.message, true);
      }
    });
  });

  $("#btn-refresh-all").addEventListener("click", () => {
    loadOverview();
    if (!$("#view-system").hidden) loadProcesses();
    if (!$("#view-files").hidden) loadFiles(currentDir);
  });

  // Initial load & periodic telemetry refresh (lightweight every 5s)
  loadOverview();
  setInterval(loadOverview, 5000);
})();
