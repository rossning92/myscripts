import { spawn } from "child_process";
import { WebSocketServer } from "ws";
import { sessionContext, validateSessionName } from "../config.js";
import { ensureSessionAudio } from "../browser/browser-core.js";
import { sinkName } from "./audio.js";

async function streamAudio(socket) {
  if (!(await ensureSessionAudio())) {
    socket.close(1008, "Audio capture is unavailable");
    return;
  }
  if (socket.readyState !== socket.OPEN) return;

  const encoder = spawn("ffmpeg", [
    "-nostdin", "-loglevel", "error", "-f", "pulse",
    "-fragment_size", "3840", "-analyzeduration", "1", "-probesize", "32", "-i", `${sinkName()}.monitor`,
    "-c:a", "libopus", "-b:a", "96k", "-vbr", "constrained", "-frame_duration", "20",
    "-f", "ogg", "-page_duration", "20000", "-flush_packets", "1", "pipe:1",
  ], { stdio: ["ignore", "pipe", "ignore"] });

  let pending = Buffer.alloc(0);
  let packetParts = [];
  let headers = 2;
  encoder.stdout.on("data", (chunk) => {
    if (socket.readyState !== socket.OPEN) return;
    pending = pending.length ? Buffer.concat([pending, chunk]) : chunk;
    while (pending.length >= 27) {
      const headerSize = 27 + pending[26];
      if (pending.length < headerSize) break;
      const segments = pending.subarray(27, headerSize);
      const pageSize = headerSize + segments.reduce((sum, size) => sum + size, 0);
      if (pending.length < pageSize) break;

      let offset = headerSize;
      for (const size of segments) {
        packetParts.push(pending.subarray(offset, offset + size));
        offset += size;
        // A 255-byte segment continues the packet, possibly on the next page.
        if (size === 255) continue;

        if (headers > 0) {
          headers--;
        } else {
          // 200 ms of queued audio at the target bitrate.
          if (socket.bufferedAmount >= 2400) {
            socket.close(1013, "Audio stream fell behind");
            encoder.kill();
            return;
          }
          socket.send(packetParts.length === 1 ? packetParts[0] : Buffer.concat(packetParts));
        }
        packetParts = [];
      }
      pending = pending.subarray(pageSize);
    }
  });
  const unavailable = () => socket.close(1011, "Audio capture stopped");
  encoder.once("error", unavailable);
  encoder.stdout.on("error", unavailable);
  encoder.once("close", unavailable);
  socket.once("close", () => encoder.kill());
}

export function serveScreencastAudio(server) {
  const audio = new WebSocketServer({ noServer: true, maxPayload: 1024 });
  server.on("upgrade", (req, connection, head) => {
    try {
      const url = new URL(req.url, "http://localhost");
      const host = req.headers["x-forwarded-host"] || req.headers.host;
      if (url.pathname !== "/screencast/audio" || new URL(req.headers.origin).host !== host) {
        connection.destroy();
        return;
      }
      const session = validateSessionName(url.searchParams.get("session"));
      audio.handleUpgrade(req, connection, head, (socket) => {
        socket.on("error", () => socket.terminate());
        sessionContext.run(session, () => streamAudio(socket)).catch(() => {
          socket.close(1011, "Audio capture failed");
        });
      });
    } catch {
      connection.destroy();
    }
  });
}
