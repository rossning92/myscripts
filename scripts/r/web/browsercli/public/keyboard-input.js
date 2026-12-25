// Evaluated in the remote page. Only return field bounds or a focus flag.
function remoteEditable(checkFocus) {
  function editable(field) {
    if (!field || field.matches(":disabled, [readonly], [inputmode=none]")) return false;
    return field.isContentEditable || field.localName === "textarea" ||
      field.localName === "input" && /^(text|search|email|tel|url|password|number)$/.test(field.type);
  }

  if (checkFocus) {
    let field = document.activeElement;
    while (field) {
      const inner = field.shadowRoot?.activeElement || field.contentDocument?.activeElement;
      if (!inner) break;
      field = inner;
    }
    return editable(field);
  }

  const bounds = [];
  function collect(root, x, y) {
    for (const element of root.querySelectorAll("*")) {
      if (element.shadowRoot) collect(element.shadowRoot, x, y);
      if (element.localName === "iframe" && element.contentDocument) {
        const rect = element.getBoundingClientRect();
        collect(element.contentDocument, x + rect.left + element.clientLeft,
          y + rect.top + element.clientTop);
      }
      const field = element.localName === "label" ? element.control : element;
      if (!editable(field) || element.parentElement?.isContentEditable) continue;
      if (getComputedStyle(element).visibility !== "visible") continue;
      for (const rect of element.getClientRects()) {
        if (rect.width && rect.height) {
          bounds.push([x + rect.left, y + rect.top, x + rect.right, y + rect.bottom]);
        }
      }
    }
  }
  collect(document, 0, 0);
  return bounds;
}

export function setupTouchKeyboard(input, send) {
  let bounds = [];
  let revision = 0;
  let lastRefresh = 0;
  let refreshTimer;

  async function evaluate(checkFocus) {
    const response = await send("Runtime.evaluate", {
      expression: `(${remoteEditable})(${checkFocus})`,
      returnByValue: true,
    }).catch(() => null);
    return response?.result?.result?.value;
  }

  function reset() {
    revision++;
    bounds = [];
    clearTimeout(refreshTimer);
    refreshTimer = undefined;
    lastRefresh = 0;
  }

  function show() {
    input.focus({ preventScroll: true });
    navigator.virtualKeyboard?.show();
  }

  async function refresh() {
    refreshTimer = undefined;
    lastRefresh = performance.now();
    const current = revision;
    const fields = await evaluate(false);
    if (current === revision && Array.isArray(fields)) bounds = fields;
  }

  document.addEventListener("pointerdown", () => { revision++; }, true);
  return {
    reset,
    frame() {
      // Keep the last frame's bounds without querying the page on every frame.
      if (refreshTimer) return;
      const delay = 250 - (performance.now() - lastRefresh);
      if (!lastRefresh || delay <= 0) refresh();
      else refreshTimer = setTimeout(refresh, delay);
    },
    async tap({ x, y }, release) {
      const current = revision;
      // A network round trip can outlast the gesture required to open the IME.
      const hit = bounds.some(([left, top, right, bottom]) =>
        x >= left && x < right && y >= top && y < bottom);
      if (hit) {
        if (document.activeElement === input) input.blur();
        show();
      }
      if (!await release || current !== revision) return;
      const focused = await evaluate(true);
      if (current !== revision) return;
      if (focused === false) input.blur();
      if (focused === true && !hit) show();
    },
  };
}

export function isCopyShortcut(event) {
  return (event.ctrlKey || event.metaKey) &&
    !event.altKey &&
    !event.shiftKey &&
    event.key.toLowerCase() === "c";
}

export function isPasteShortcut(event) {
  return (event.ctrlKey || event.metaKey) &&
    !event.altKey &&
    event.key.toLowerCase() === "v";
}

export function forwardPaste(event, send) {
  const text = event.clipboardData?.getData("text/plain");
  if (text === undefined) return false;
  event.preventDefault();
  if (text) send("Input.insertText", { text });
  return true;
}
