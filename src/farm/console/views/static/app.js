// Seat focus view: JPEG frames over WebSocket, drawn on a canvas.
// The canvas stays the draw surface when the Phase-2 input overlay lands.
(() => {
  const canvas = document.getElementById("video");
  const ctx = canvas.getContext("2d");
  const hud = document.getElementById("hud");
  let frames = 0, lastT = performance.now(), fps = 0;
  let timer = null;

  function setStatus(text, cls) {
    hud.innerHTML = `<span class="${cls}">●</span> ${SEAT_ID} — ${text}`;
  }

  function connect() {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(`${proto}://${location.host}/ws/${SEAT_ID}`);
    ws.binaryType = "arraybuffer";
    ws.onopen = () => setStatus("connected", "dot-live");
    ws.onmessage = (event) => {
      const blob = new Blob([event.data], { type: "image/jpeg" });
      const url = URL.createObjectURL(blob);
      const img = new Image();
      img.onload = () => {
        if (canvas.width !== img.width || canvas.height !== img.height) {
          canvas.width = img.width;
          canvas.height = img.height;
        }
        ctx.drawImage(img, 0, 0);
        URL.revokeObjectURL(url);
        frames += 1;
      };
      img.src = url;
    };
    ws.onclose = () => {
      setStatus("disconnected — retrying…", "dot-nosignal");
      clearInterval(timer);
      setTimeout(connect, 1000);
    };
    clearInterval(timer);
    timer = setInterval(() => {
      const now = performance.now();
      fps = Math.round((frames * 1000) / (now - lastT));
      frames = 0; lastT = now;
      setStatus(`connected — ${fps} fps`, "dot-live");
    }, 1000);
  }

  canvas.addEventListener("mousemove", (event) => {
    const rect = canvas.getBoundingClientRect();
    const x = ((event.clientX - rect.left) / rect.width).toFixed(3);
    const y = ((event.clientY - rect.top) / rect.height).toFixed(3);
    hud.title = `normalized: ${x}, ${y}`;
  });

  connect();
})();
