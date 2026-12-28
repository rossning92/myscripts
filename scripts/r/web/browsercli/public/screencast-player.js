export function setupScreencastAudio({ session, onPacket, onStatus }) {
  if (!globalThis.AudioContext) {
    onStatus("Audio playback is unavailable");
    return;
  }
  const url = new URL("/screencast/audio", location.href);
  url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
  if (session) url.searchParams.set("session", session);

  const context = new AudioContext({ latencyHint: "interactive" });

  let closed = false;
  let socket;
  let retry;
  let retryDelay = 500;
  let watchdog;
  let lastPacket;
  let nextTime = 0;
  let available = false;
  let decoder;

  function updateStatus() {
    if (closed || socket?.readyState !== WebSocket.OPEN) return;
    if (Date.now() - lastPacket >= 5000) {
      onStatus("No audio received from the host");
    } else if (available) {
      onStatus(context.state === "running" ? "" : "Click, tap or press a key for audio");
    }
  }

  function unlockAudio(event) {
    if (event.isTrusted && context.state !== "running") {
      context.resume().catch(updateStatus);
    }
  }

  function close(message = "") {
    if (closed) return;
    closed = true;
    clearTimeout(retry);
    clearInterval(watchdog);
    if (socket) {
      socket.onmessage = null;
      socket.onclose = null;
      socket.close();
    }
    decoder?.free();
    context.onstatechange = null;
    if (context.state !== "closed") context.close().catch(() => {});
    onStatus(message);
    document.removeEventListener("click", unlockAudio, true);
    document.removeEventListener("touchend", unlockAudio, true);
    document.removeEventListener("keydown", unlockAudio, true);
  }

  function playAudio({ channelData, samplesDecoded, sampleRate }) {
    if (!samplesDecoded) return;
    const now = context.currentTime;
    if (nextTime > now + 0.25) return;
    if (nextTime <= now) nextTime = now + 0.12;

    const buffer = context.createBuffer(channelData.length, samplesDecoded, sampleRate);
    for (let channel = 0; channel < channelData.length; channel++) {
      buffer.copyToChannel(channelData[channel], channel);
    }
    const source = context.createBufferSource();
    source.buffer = buffer;
    source.connect(context.destination);
    source.start(nextTime);
    nextTime += buffer.duration;
  }

  function connect() {
    onStatus("Connecting audio...");
    lastPacket = Date.now();
    socket = new WebSocket(url);
    socket.binaryType = "arraybuffer";
    socket.onmessage = ({ data }) => {
      const stalled = Date.now() - lastPacket >= 5000;
      lastPacket = Date.now();
      onPacket?.(data.byteLength);
      if (!available) {
        available = true;
        retryDelay = 500;
        updateStatus();
        context.resume().catch(updateStatus);
      } else if (stalled) {
        updateStatus();
      }
      if (context.state !== "running") return;
      try {
        playAudio(decoder.decodeFrame(new Uint8Array(data)));
      } catch {
        close("Could not decode the audio stream");
      }
    };
    socket.onclose = ({ code, reason }) => {
      // A daemon restart drops audio (1006) while the video stays connected to Chrome.
      const recoverCapture = code === 1011 && available;
      if (code !== 1006 && code !== 1013 && !recoverCapture) {
        close(reason || "Audio stream disconnected");
        return;
      }
      available = false;
      onStatus(code === 1013 ? "Audio fell behind. Reconnecting..." : "Reconnecting audio...");
      if (recoverCapture) retryDelay = 4000;
      retry = setTimeout(connect, retryDelay);
      retryDelay = Math.min(8000, retryDelay * 2);
    };
  }

  async function start() {
    onStatus("Loading Opus audio decoder...");
    const { OpusDecoder } = globalThis["opus-decoder"];
    const instance = new OpusDecoder({ channels: 2 });
    await instance.ready;
    if (closed) {
      instance.free();
      return;
    }
    decoder = instance;
    connect();
    watchdog = setInterval(() => {
      if (Date.now() - lastPacket >= 5000) {
        updateStatus();
      }
    }, 1000);
  }

  context.onstatechange = updateStatus;
  document.addEventListener("click", unlockAudio, true);
  document.addEventListener("keydown", unlockAudio, true);
  // Canvas taps suppress the synthetic click.
  document.addEventListener("touchend", unlockAudio, true);
  start().catch((error) => {
    if (!closed) console.error(error);
    close("Could not start audio playback");
  });
  return close;
}
