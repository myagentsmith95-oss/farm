// Live seat views: JPEG video plus input-overlay markers.
// Markers arrive as JSON on the same socket and fade by arrival time;
// coordinates are normalized 0..1, matching the video frame.
function watchSeat(seatId, video, overlay, hud) {
  const vctx = video.getContext("2d");
  const octx = overlay.getContext("2d");
  let frames = 0, lastT = performance.now(), fps = 0;
  let markers = []; // {cmd, at}
  const FADE_MS = 1200;
  let timer = null;
  let open = false;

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
