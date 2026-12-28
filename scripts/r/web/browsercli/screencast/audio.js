import { execFile } from "child_process";
import { promisify } from "util";
import { debugPort } from "../config.js";

const exec = promisify(execFile);
export const sinkName = () => `browsercli_${debugPort()}`;

async function hasAudioSink() {
  if (process.platform !== "linux") return false;
  try {
    const { stdout } = await exec("pactl", ["list", "short", "sinks"], {
      timeout: 2000,
    });
    return stdout.split("\n").some((line) => line.split("\t")[1] === sinkName());
  } catch {
    return false;
  }
}

export async function releaseAudioSink(sink) {
  if (process.platform !== "linux") return;
  try {
    // Look up the module again because its ID can change when PulseAudio restarts.
    const { stdout } = await exec("pactl", ["list", "short", "modules"], { timeout: 2000 });
    for (const line of stdout.split("\n")) {
      const [id, type, args] = line.split("\t");
      if (type === "module-null-sink" && args === `sink_name=${sink}`) {
        await exec("pactl", ["unload-module", id], { timeout: 2000 });
      }
    }
  } catch (error) {
    console.warn(`Could not release ${sink}:`, error.message);
  }
}

export async function ensureAudioSink() {
  if (process.platform !== "linux") return false;
  if (await hasAudioSink()) return true;
  try {
    const [devices, encoders] = await Promise.all([
      exec("ffmpeg", ["-hide_banner", "-devices"], { timeout: 2000 }),
      exec("ffmpeg", ["-hide_banner", "-encoders"], { timeout: 2000 }),
    ]);
    if (!/^\s*D[E ]\s+pulse\s/m.test(devices.stdout) || !/\blibopus\b/.test(encoders.stdout)) {
      return false;
    }
    await exec("pactl", [
      "load-module", "module-null-sink", `sink_name=${sinkName()}`,
    ], { timeout: 2000 });
    return true;
  } catch {
    return false;
  }
}

export async function prepareBrowserAudioEnv() {
  if (!(await ensureAudioSink())) return process.env;

  // Keep PulseAudio's saved routing separate from desktop Chrome.
  const applicationId = `application.id=org.browsercli.capture.${debugPort()}`;
  return {
    ...process.env,
    PULSE_SINK: sinkName(),
    PULSE_PROP: [process.env.PULSE_PROP, applicationId].filter(Boolean).join("\n"),
  };
}

