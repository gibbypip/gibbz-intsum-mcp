# gibbz-intsum-mcp

An MCP server for [gib.bz INTSUM](https://gib.bz/intsum), a daily open-source cyber intelligence summary. It reads the public JSON API and nothing else, so it can only tell you what the published issue says.

## Tools

| Tool | What it returns |
|---|---|
| `latest(audience?)` | Today's bottom line and items, with severity and first action. Give `smb`, `msp`, `enterprise` or `executive` for that audience's lede and actions. |
| `get_issue(date, include_hunts?, item?)` | One issue in full: every block, audience views, tear line, the headlines the desks noted but didn't write up, sources and judgments. Hunts keep their hypothesis and what to look for; the rule bodies come from `get_hunts`, or pass `include_hunts=true`. Give `item` (`20261210-01`, or just `1`) for one item with only the sources it cites and its judgments. |
| `get_hunts(date?, item?, format?)` | Detection content: each hunt's hypothesis, what to look for, data sources and ATT&CK techniques, with its Sigma rule, Splunk SPL and Microsoft KQL, plus the indicator tables. `format` is `all`, `sigma`, `splunk` or `kql`. |
| `changes_since(since)` | What's new after the date you last read: issues, corrections to earlier issues, and judgments issued, resolved or revisited. |
| `weekly_brief(week?)` | One week, Monday to Sunday: each issue's bottom line with the executive lede and actions, the high and critical items, counts by severity, and judgments. `week` is `latest`, `2026-W50` or any date in the week. |
| `search(query, desk?, since?, limit?, country?)` | Items and noted headlines in recent issues that contain every word of the query. `country` keeps items filed under one state (items only). |
| `list_judgments(status?, tracker?, kind?)` | Forecasts and assessments from the scorecard log, with their current status. |
| `get_scorecard()` | Resolution counts, calibration bands and Brier score. |
| `get_tracker(slug)` | Every item and judgment about one tracked topic, such as `nemesiis`, or one of the 14 states the geopolitics desk follows (`russia`, `china`, `iran`, `north-korea`, `israel`, `india`, `belarus`, `turkey`, `saudi-arabia`, `uae`, `qatar`, `egypt`, `iraq`, `syria`). |
| `country_brief(country, part?)` | The baseline for one of those 14 states: how it describes its own priorities and cyber activity in its official documents, the organs that conduct or direct cyber operations with their public names and the basis for each link (1 government action, 2 single-agency statement, 3 vendor report), a watch list, and the archived documents it's written from, with issuer, date and SHA-256. `part` is `all`, `sections`, `organs` or `documents`; `all` also lists the state's items and judgments. The baseline is updated by hand, not daily. |
| `affected_by(products, since?)` | Which recent items affect the vendors and products you run, with affected and fixed versions, CVEs, exploitation and the CISA KEV due date. |
| `patch_queue(since?, products?, limit?)` | One row per affected product and CVE set: reported exploited first, then earliest KEV due date, then severity. |
| `check_cve(cve)` | Every recent item and noted headline that names one CVE, with its first action. |

`affected_by` and `patch_queue` match your product list inside the server on your machine. The list is never sent to gib.bz: the server downloads the published issues and compares them locally. Items carry structured `affects` data from the 2026-12-11 issue on, and each answer says how many of the issues it read have it, so an empty answer over older issues doesn't mean you're clear. `check_cve` also reads item text, so it covers older issues too.

## Install

Claude Code:

```
claude mcp add gibbz-intsum -- uvx gibbz-intsum-mcp@latest
```

`@latest` makes uv check for a new release each time the server starts. Without it, uv keeps running whichever version it installed first.

Claude Desktop: download `gibbz-intsum-<version>.mcpb` from the [latest release](https://github.com/gibbypip/gibbz-intsum-mcp/releases/latest), then in Claude Desktop go to Settings, Extensions, Advanced settings, Install Extension, and pick the file. No config file to edit. The extension is pinned to its version, so to update, install the newer `.mcpb` from the release page the same way.

Any client that takes a JSON config:

```json
{ "mcpServers": { "gibbz-intsum": { "command": "uvx", "args": ["gibbz-intsum-mcp@latest"] } } }
```

On Windows a desktop app may not have uv's folder on its PATH. If the server doesn't start, use the full path to `uvx.exe` as the command (`where uvx` in a terminal shows it).

## Settings

| Variable | Default | |
|---|---|---|
| `GIBBZ_INTSUM_URL` | `https://gib.bz/intsum` | API base |
| `GIBBZ_INTSUM_TTL` | `300` | seconds each response is cached |
| `GIBBZ_INTSUM_SCAN` | `30` | how many recent issues the tools that look across issues read |

Responses are cached for five minutes and downloaded compressed. After that the server asks gib.bz whether a file changed, and downloads it only if it did. Tools that read across issues fetch them six at a time, so a search that finds its answer early reads at most one batch more than it needed.

## Security

Report vulnerabilities privately through GitHub's "Report a vulnerability" on the Security tab. What the server can and can't reach is in [SECURITY.md](https://github.com/gibbypip/gibbz-intsum-mcp/blob/main/SECURITY.md).

## License

The code is MIT. INTSUM content is [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) and TLP:CLEAR. If you pass it on, credit "gib.bz INTSUM" and link the issue. Every tool result includes that attribution.
