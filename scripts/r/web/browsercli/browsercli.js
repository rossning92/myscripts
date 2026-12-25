import { program } from "commander";
import { spawn } from "child_process";
import { fileURLToPath } from "url";
import path from "path";
import { setTimeout as delay } from "timers/promises";
import fs from "fs";
import { DAEMON_PORT, sessionQuery, validateSessionName } from "./config.js";

const DAEMON_URL = `http://127.0.0.1:${DAEMON_PORT}`;
const SESSION = validateSessionName(process.env.BROWSERCLI_SESSION);
const manualControlUrl = `${DAEMON_URL}/screencast${sessionQuery(SESSION)}`;
const __dirname = path.dirname(fileURLToPath(import.meta.url));

function getLatestMtime(dir) {
  let latest = 0;
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    if (entry.isDirectory() && entry.name === "node_modules") continue;
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      latest = Math.max(latest, getLatestMtime(full));
    } else if (entry.name.endsWith(".js") || entry.name.endsWith(".html")) {
      latest = Math.max(latest, fs.statSync(full).mtimeMs);
    }
  }
  return latest;
}

async function healthCheck() {
  let res;
  try {
    res = await fetch(`${DAEMON_URL}/health`, { signal: AbortSignal.timeout(500) });
  } catch (err) {
    if (err.cause?.code === "ECONNREFUSED") return null;
    throw err;
  }
  if (!res.ok) throw new Error(`Daemon health check failed: ${res.status}`);
  const health = await res.json();
  if (health.status !== "ok" || !Number.isFinite(health.startTime)) {
    throw new Error("Invalid daemon health response");
  }
  return health;
}

async function waitForDaemon({ previousStartTime, retries = 30, interval = 200 } = {}) {
  for (let attempt = 0; attempt <= retries; attempt++) {
    if (attempt || previousStartTime !== undefined) await delay(interval);
    const health = await healthCheck();
    if (health && health.startTime !== previousStartTime) {
      return health;
    }
  }
  return null;
}

async function postCommand(command, args = {}) {
  const res = await fetch(`${DAEMON_URL}/command${sessionQuery(SESSION)}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ command, args }),
  });
  const data = await res.json();
  if (!res.ok || data.error) {
    throw new Error(data.error || "Command failed");
  }
  return data.result;
}

async function ensureDaemon() {
  // Allow a daemon that is replacing itself to bind the port again.
  const health = await waitForDaemon({ retries: 5, interval: 100 });
  if (!health) {
    const child = spawn(process.execPath, [path.join(__dirname, "daemon.js")], {
      detached: true,
      stdio: "ignore",
    });
    child.unref();
    if (!await waitForDaemon()) throw new Error("Failed to start daemon");
    return;
  }

  if (!health.restarting) {
    const sourceMtime = getLatestMtime(__dirname);
    if (sourceMtime <= health.startTime) return;
    if (!health.canRestart) {
      console.warn("Restart the existing browsercli daemon once to enable automatic reloads");
      return;
    }
    console.warn("browsercli source changed; requesting daemon restart");
    await postCommand("restart-daemon", { sourceMtime });
  }
  if (!await waitForDaemon({ previousStartTime: health.startTime })) {
    throw new Error("Daemon did not finish restarting");
  }
}

async function sendCommand(command, args = {}) {
  await ensureDaemon();
  return postCommand(command, args);
}

function addTargetOptions(command) {
  return command
    .option(
      "--ref <ref>",
      "Snapshot ref, e.g. @e0 (preferred for agents)",
    )
    .option(
      "--role <role>",
      "Accessible role for automation (requires --name)",
    )
    .option(
      "--name <name>",
      "Accessible name for automation (requires --role)",
    );
}

function targetArgs(options, { optional = false } = {}) {
  const { ref, role, name, text } = options;
  const modes = [Boolean(ref), Boolean(role || name), Boolean(text)].filter(
    Boolean,
  );
  if (modes.length > 1) {
    throw new Error("Use only one of --ref, --text, or --role with --name");
  }
  if ((role && !name) || (!role && name)) {
    throw new Error("--role and --name must be used together");
  }
  if (!optional && !ref && !role && !text) {
    throw new Error("Specify --ref, --text, or both --role and --name");
  }
  if (ref) return { ref };
  if (role) return { role, name };
  if (text) return { text };
  return {};
}

function describeTarget({ ref, role, name, text }) {
  if (ref) return ref;
  if (role) return `${role} ${JSON.stringify(name)}`;
  if (text) {
    return `text ${JSON.stringify(text)}`;
  }
  return "focused element";
}

function printSuccess(message) {
  console.error(`[browsercli] ${message}`);
}

function parsePixels(value) {
  const pixels = Number(value);
  if (!Number.isFinite(pixels) || pixels <= 0) {
    throw new Error("Pixels must be a positive number");
  }
  return pixels;
}

program
  .name("browsercli")
  .description("Control a browser from the command line")
  .version("1.0.0")
  .addHelpText(
    "after",
    `
open starts a new navigation using the saved backend (default: headless).
Use back and forward for history.
BROWSERCLI_SESSION=<name> selects a separate managed browser.
The daemon reloads in its own session when source files change.
Use browsercli help COMMAND for options.

After open, users can control the managed browser here.
${manualControlUrl}
Agents should share the link with the user.`,
  );

program
  .command("open")
  .description("Open a URL")
  .argument("<url>", "URL to open")
  .action(async (url) => {
    const status = await sendCommand("open", {
      url,
    });
    if (status) {
      if (status.mode === "extension") {
        printSuccess(
          `opened ${JSON.stringify(url)} in a new tab using the Chrome extension`,
        );
      } else {
        printSuccess(
          `opened ${JSON.stringify(url)} in the browser on :${status.port} (profile=${status.profile})`,
        );
        printSuccess(`Manual control: ${manualControlUrl}`);
      }
    }
  });

program
  .command("connect")
  .description("Select a browser backend")
  .argument("<backend>", "browser or extension")
  .option("--headed", "Show the managed browser window")
  .addHelpText("after", `
connect saves the default backend for open across restarts.
Named sessions support only the managed browser.`)
  .action(async (backend, options) => {
    const status = await sendCommand("connect", {
      backend,
      headed: options.headed,
    });
    console.error(`[browsercli] connected to ${status.backend}`);
  });

program
  .command("viewport")
  .description("Set the active page viewport resolution")
  .argument("<WIDTHxHEIGHT>", "Viewport size in pixels, e.g. 390x844")
  .action(async (viewport) => {
    const result = await sendCommand("set-viewport", { viewport });
    console.log(`${result.width}x${result.height}`);
  });

program
  .command("close")
  .description("Close the current page")
  .action(async () => {
    await sendCommand("close");
    printSuccess("page closed");
  });

program
  .command("close-browser")
  .description("Quit Chrome and close all tabs")
  .action(async () => {
    await sendCommand("close-browser");
    printSuccess("browser closed");
  });

program
  .command("get-clipboard")
  .description("Print the managed browser's clipboard text")
  .action(async () => {
    process.stdout.write(await sendCommand("get-clipboard"));
  });

program
  .command("get-text")
  .description("Print active page text")
  .action(async () => {
    const text = await sendCommand("get-text");
    console.log(text);
  });

program
  .command("get-html")
  .description("Print raw HTML from the active page")
  .action(async () => {
    const html = await sendCommand("get-html");
    console.log(html);
  });

program
  .command("get-markdown")
  .description("Print the active page as Markdown")
  .action(async () => {
    const markdown = await sendCommand("get-markdown");
    console.log(markdown);
  });

program
  .command("snapshot")
  .description("Show the page with refs for interactive elements")
  .action(async () => {
    const text = await sendCommand("snapshot");
    console.log(text);
  });

program
  .command("scroll")
  .description("Scroll up or down")
  .argument("[direction]", "Direction: up or down", "down")
  .argument("[pixels]", "Distance in pixels", parsePixels, 500)
  .action(async (direction, pixels) => {
    if (direction !== "up" && direction !== "down") {
      throw new Error('Direction must be "up" or "down"');
    }
    await sendCommand("scroll", { direction, pixels });
    printSuccess(`scrolled ${direction} ${pixels}px`);
  });

program
  .command("back")
  .description("Go back in page history")
  .action(async () => {
    await sendCommand("back");
    printSuccess("navigated back");
  });

program
  .command("forward")
  .description("Go forward in page history")
  .action(async () => {
    await sendCommand("forward");
    printSuccess("navigated forward");
  });

program
  .command("reload")
  .description("Reload the active page")
  .action(async () => {
    await sendCommand("reload");
    printSuccess("page reloaded");
  });

addTargetOptions(program.command("click"))
  .option("--text <text>", "Exact visible text")
  .description("Click by ref, visible text, or role and name")
  .action(async (options) => {
    const target = targetArgs(options);
    await sendCommand("click", target);
    printSuccess(`clicked ${describeTarget(target)}`);
  });

addTargetOptions(program.command("type"))
  .description("Type into the focused or specified element")
  .argument("<text>", "Text to type")
  .action(async (text, options) => {
    const target = targetArgs(options, { optional: true });
    await sendCommand("type", { ...target, text });
    printSuccess(
      `typed ${text.length} characters into ${describeTarget(target)}`,
    );
  });

addTargetOptions(program.command("fill"))
  .description("Clear an element and type text")
  .argument("<text>", "Text to fill")
  .action(async (text, options) => {
    const target = targetArgs(options);
    await sendCommand("fill", { ...target, text });
    printSuccess(
      `filled ${describeTarget(target)} with ${text.length} characters`,
    );
  });

program
  .command("press")
  .description("Press a key")
  .argument("<key>", "Key to press")
  .action(async (key) => {
    await sendCommand("press", { key });
    printSuccess(`pressed ${JSON.stringify(key)}`);
  });

addTargetOptions(program.command("select"))
  .description("Select a dropdown option")
  .argument("<val>", "Value to select")
  .action(async (val, options) => {
    const target = targetArgs(options);
    await sendCommand("select", { value: val, ...target });
    printSuccess(`selected ${JSON.stringify(val)} in ${describeTarget(target)}`);
  });

addTargetOptions(program.command("upload"))
  .description("Upload a file to a file input")
  .argument("<filePath>", "Path to the file to upload")
  .action(async (filePath, options) => {
    const target = targetArgs(options);
    await sendCommand("upload", { filePath, ...target });
    printSuccess(
      `uploaded ${JSON.stringify(filePath)} to ${describeTarget(target)}`,
    );
  });

addTargetOptions(program.command("screenshot"))
  .description("Take a page or element screenshot")
  .option("-o, --output <path>", "Output path (default: temporary file)")
  .action(async (options) => {
    const { output, ...targetOptions } = options;
    const savedPath = await sendCommand(
      "screenshot",
      {
        ...targetArgs(targetOptions, { optional: true }),
        output: output ? path.resolve(output) : undefined,
      },
    );
    console.log(savedPath);
  });

program
  .command("pdf")
  .description("Save the current page as a PDF")
  .option("-o, --output <path>", "Output path (default: temporary file)")
  .action(async (options) => {
    const savedPath = await sendCommand("pdf", {
      output: options.output ? path.resolve(options.output) : undefined,
    });
    console.log(savedPath);
  });

await program.parseAsync(process.argv);
