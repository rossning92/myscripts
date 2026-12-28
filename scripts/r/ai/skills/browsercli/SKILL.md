---
name: browsercli
description: Use browsercli to open or read pages, click elements, fill forms, or take screenshots.
---

# browsercli

Start with `browsercli open <url>`. Skip `connect` and session setup by default. Use `open` again only when there's no link to click.

- Use snapshot refs for actions. Refresh the snapshot after page changes.
- Use `connect extension` or `connect browser --headed` only on explicit request.
- Set `BROWSERCLI_SESSION` only for separate browser instances.
- Use `browsercli close` to close the selected managed session and all its tabs.
- After a page copies text, run `browsercli get-clipboard` to print the managed browser's clipboard.
- For manual control, share the link from `browsercli open` or `browsercli --help`. Only the user should open it.
- Check `browsercli --help` or `browsercli help <command>` only for syntax or options.

```bash
browsercli open https://example.com
browsercli snapshot
browsercli click --ref @e0
browsercli fill --ref @e1 "search terms"
browsercli press Enter
browsercli snapshot
```

For a separate browser instance:

```bash
export BROWSERCLI_SESSION=session-1
browsercli open https://example.com
browsercli snapshot
```
