// Live seat views: JPEG video plus input-overlay markers.
// Markers arrive as JSON on the same socket and fade by arrival time;
// coordinates are normalized 0..1, matching the video frame.
// Press "g" (or the GRID button) for a coordinate grid: lines every 0.05,
// labels every 0.2, so a human can read positions off the mirror.
let gridOn = true;

function toggleGrid() {
  gridOn = !gridOn;
  for (const button of document.querySelectorAll(".grid-toggle")) {
    button.textContent = gridOn ? "GRID: on" : "GRID: off";
  }
}

function ensureGridButton() {
  if (document.querySelector(".grid-toggle")) return;
  const button = document.createElement("button");
  button.className = "grid-toggle";
  button.textContent = "GRID: on";
  button.style.cssText = "position:fixed;top:8px;right:8px;z-index:10;";
  button.addEventListener("click", toggleGrid);
  document.body.appendChild(button);
}

document.addEventListener("keydown", (event) => {
  if (event.key === "g" || event.key === "G") toggleGrid();
});

function drawGrid(octx, width, height, area, fullW, fullH) {
  // Phone-rect grid: crop-pixel lines with crop-pixel labels, so a human
  // reads TAP-ready coordinates straight off the mirror. Pillarboxes dim.
  // Falls back to a full-frame normalized grid when the area is unknown.
  octx.save();
  if (area && fullW && fullH) {
    const [x0, y0, x1, y1] = area;
    const phoneW = x1 - x0 + 1, phoneH = y1 - y0 + 1;
    const sx = (v) => ((x0 + v) / fullW) * width;
    const sy = (v) => ((y0 + v) / fullH) * height;
    octx.fillStyle = "rgba(0,0,0,0.5)";
    octx.fillRect(0, 0, sx(0), height);
    octx.fillRect(sx(phoneW), 0, width - sx(phoneW), height);
    octx.fillRect(sx(0), 0, sx(phoneW), sy(0));
    octx.fillRect(sx(0), sy(phoneH), sx(phoneW), height - sy(phoneH));
    octx.strokeStyle = "#ffd60a"; octx.lineWidth = 2;
    octx.strokeRect(sx(0), sy(0), sx(phoneW) - sx(0), sy(phoneH) - sy(0));
    octx.font = "12px sans-serif";
    for (let gx = 0; gx <= phoneW; gx += 50) {
      for (let gy = 0; gy <= phoneH; gy += 50) {
        if (gx % 100 === 0 || gy % 100 === 0) {
          octx.fillStyle = "rgba(255,214,10,0.9)";
          octx.fillRect(sx(gx) - 1, sy(gy) - 1, 3, 3);
        }
      }
    }
    octx.strokeStyle = "rgba(255,255,255,0.30)";
    octx.lineWidth = 1;
    for (let gx = 0; gx <= phoneW; gx += 10) {
      const major = gx % 100 === 0;
      octx.globalAlpha = major ? 0.6 : 0.22;
      octx.beginPath();
      octx.moveTo(sx(gx), sy(0)); octx.lineTo(sx(gx), sy(phoneH));
      octx.stroke();
    }
    for (let gy = 0; gy <= phoneH; gy += 10) {
      const major = gy % 100 === 0;
      octx.globalAlpha = major ? 0.6 : 0.22;
      octx.beginPath();
      octx.moveTo(sx(0), sy(gy)); octx.lineTo(sx(phoneW), sy(gy));
      octx.stroke();
    }
    // Sparse, high-contrast labels: dark pill + bold yellow, every 200 px.
    octx.globalAlpha = 1;
    octx.font = "bold 30px sans-serif";
    const tag = (text, x, y) => {
      const w = octx.measureText(text).width + 16;
      octx.fillStyle = "rgba(0,0,0,0.78)";
      octx.fillRect(x, y - 26, w, 34);
      octx.fillStyle = "#ffd60a";
      octx.fillText(text, x + 8, y);
    };
    for (let gx = 0; gx <= phoneW; gx += 200) {
      tag(String(gx), sx(gx) + 4, sy(0) + 34);
    }
    for (let gy = 200; gy <= phoneH; gy += 200) {
      tag(String(gy), sx(0) + 4, sy(gy) + 6);
    }
  } else {
    octx.strokeStyle = "rgba(255,255,255,0.28)";
    octx.fillStyle = "rgba(255,214,10,0.9)";
    octx.lineWidth = 1;
    octx.font = "12px sans-serif";
    for (let i = 1; i < 20; i++) {
      const n = i / 20;
      const major = i % 4 === 0;
      octx.globalAlpha = major ? 0.55 : 0.25;
      const x = Math.round(n * width) + 0.5;
      const y = Math.round(n * height) + 0.5;
      octx.beginPath(); octx.moveTo(x, 0); octx.lineTo(x, height); octx.stroke();
      octx.beginPath(); octx.moveTo(0, y); octx.lineTo(width, y); octx.stroke();
      if (major) {
        octx.globalAlpha = 1;
        octx.fillText(n.toFixed(1), x + 3, 12);
        octx.fillText(n.toFixed(1), 3, y - 3);
      }
    }
  }
  octx.restore();
  octx.globalAlpha = 1;
}
function watchSeat(seatId, video, overlay, hud) {
  const vctx = video.getContext("2d");
  const octx = overlay.getContext("2d");
  let frames = 0, lastT = performance.now(), fps = 0;
  let markers = []; // {cmd, at}
  const FADE_MS = 1200;
  let timer = null;
  let open = false;
  let area = null, fullW = 0, fullH = 0;

  // Phone rect for the grid: crop-pixel coordinates, refreshed in case the
  // crop relatches. HEAD keeps it to headers; any failure keeps the fallback.
  function refreshArea() {
    fetch(`/frame/${seatId}`, { method: "GET" }).then((resp) => {
      const w = parseInt(resp.headers.get("x-frame-width") || "", 10);
      const h = parseInt(resp.headers.get("x-frame-height") || "", 10);
      const raw = resp.headers.get("x-frame-area") || "";
      const parts = raw.split(",").map((v) => parseInt(v, 10));
      if (w > 0 && h > 0 && parts.length === 4 && parts.every((v) => Number.isFinite(v))) {
        fullW = w; fullH = h; area = parts;
      }
    }).catch(() => {});
  }

  function setStatus(text, cls) {
    // Text nodes, never innerHTML: seat ids are operator-controlled.
    hud.textContent = "";
    const dot = document.createElement("span");
    dot.className = cls;
    dot.textContent = "●";
    hud.append(dot, ` ${seatId} — ${text}`);
  }

  function connect() {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(`${proto}://${location.host}/ws/${seatId}`);
    ws.binaryType = "arraybuffer";
    ws.onopen = () => { open = true; setStatus("connected", "dot-live"); };
    ws.onmessage = (event) => {
      if (typeof event.data === "string") {
        try {
          const cmd = JSON.parse(event.data);
          if (cmd && cmd.kind) markers.push({ cmd, at: performance.now() });
        } catch (e) { /* ignore malformed marker */ }
        return;
      }
      const blob = new Blob([event.data], { type: "image/jpeg" });
      const url = URL.createObjectURL(blob);
      const img = new Image();
      img.onload = () => {
        if (video.width !== img.width || video.height !== img.height) {
          video.width = img.width; video.height = img.height;
          overlay.width = img.width; overlay.height = img.height;
        }
        vctx.drawImage(img, 0, 0);
        URL.revokeObjectURL(url);
        frames += 1;
      };
      img.src = url;
    };
    ws.onclose = () => {
      open = false;
      setStatus("disconnected — retrying…", "dot-nosignal");
      setTimeout(connect, 1000);
    };
  }

  function px(x, y) {
    return [x * overlay.width, y * overlay.height];
  }

  function drawMarkers(now) {
    octx.clearRect(0, 0, overlay.width, overlay.height);
    if (gridOn) drawGrid(octx, overlay.width, overlay.height, area, fullW, fullH);
    markers = markers.filter((m) => now - m.at < FADE_MS);
    for (const { cmd, at } of markers) {
      const age = now - at;
      const alpha = Math.max(0, 1 - age / FADE_MS);
      octx.globalAlpha = alpha;
      if (cmd.kind === "tap") {
        const [x, y] = px(cmd.x, cmd.y);
        const r = 18 + age * 0.05;
        octx.strokeStyle = "#ff3b30"; octx.lineWidth = 3;
        octx.beginPath(); octx.arc(x, y, r, 0, 2 * Math.PI); octx.stroke();
        octx.beginPath();
        octx.moveTo(x - r - 6, y); octx.lineTo(x - r + 6, y);
        octx.moveTo(x + r - 6, y); octx.lineTo(x + r + 6, y);
        octx.moveTo(x, y - r - 6); octx.lineTo(x, y - r + 6);
        octx.moveTo(x, y + r - 6); octx.lineTo(x, y + r + 6);
        octx.stroke();
      } else if (cmd.kind === "swipe") {
        const [x1, y1] = px(cmd.x1, cmd.y1);
        const [x2, y2] = px(cmd.x2, cmd.y2);
        octx.strokeStyle = "#ff3b30"; octx.lineWidth = 3;
        octx.beginPath(); octx.moveTo(x1, y1); octx.lineTo(x2, y2); octx.stroke();
        const t = Math.min(1, age / Math.max(1, cmd.duration_ms));
        const dx = x1 + (x2 - x1) * t, dy = y1 + (y2 - y1) * t;
        octx.fillStyle = "#ff3b30";
        octx.beginPath(); octx.arc(dx, dy, 8, 0, 2 * Math.PI); octx.fill();
      } else if (cmd.kind === "key" || cmd.kind === "text") {
        const label = cmd.kind === "key"
          ? `KEY ${cmd.code}${cmd.count > 1 ? " x" + cmd.count : ""}`
          : `TEXT ${cmd.value}`;
        octx.font = "20px sans-serif";
        const w = octx.measureText(label).width + 20;
        octx.fillStyle = "rgba(0,0,0,0.65)";
        octx.fillRect(10, overlay.height - 44, w, 32);
        octx.fillStyle = "#ffd60a";
        octx.fillText(label, 20, overlay.height - 21);
      }
    }
    octx.globalAlpha = 1;
  }

  video.addEventListener("mousemove", (event) => {
    const rect = video.getBoundingClientRect();
    const x = ((event.clientX - rect.left) / rect.width).toFixed(3);
    const y = ((event.clientY - rect.top) / rect.height).toFixed(3);
    hud.title = `normalized: ${x}, ${y}`;
  });

  setInterval(() => {
    const now = performance.now();
    fps = Math.round((frames * 1000) / Math.max(1, now - lastT));
    frames = 0; lastT = now;
    if (open) setStatus(`connected — ${fps} fps`, "dot-live");
  }, 1000);

  setInterval(() => drawMarkers(performance.now()), 100);
  refreshArea();
  setInterval(refreshArea, 5000);
  ensureGridButton();
  connect();
}

// Focus page defines SEAT_ID; grid page defines SEATS.
if (typeof SEATS !== "undefined") {
  for (const seatId of SEATS) {
    watchSeat(
      seatId,
      document.getElementById(`video-${seatId}`),
      document.getElementById(`overlay-${seatId}`),
      document.getElementById(`hud-${seatId}`),
    );
  }
} else if (typeof SEAT_ID !== "undefined") {
  watchSeat(
    SEAT_ID,
    document.getElementById("video"),
    document.getElementById("overlay"),
    document.getElementById("hud"),
  );
}
