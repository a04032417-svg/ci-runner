"""Build the pulse from the work board and log.

A full UTC timestamp in a LOG entry takes precedence. Date-only legacy entries
and board rows fall back to the blamed commit's author time. An ordinary rebase
preserves author time, though rewrites that change authorship can change the
fallback. Use timestamped LOG entries for authoritative activity times.
"""
import re
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

ACTIVE = re.compile(r"\b(active|review|in progress|blocked)\b", re.IGNORECASE)


def line_times(path):
    blame = subprocess.check_output(
        ["git", "blame", "--line-porcelain", "--", path], text=True
    )
    for line in blame.splitlines():
        if line.startswith("author-time "):
            timestamp = datetime.fromtimestamp(int(line.split()[1]), UTC)
        elif line.startswith("\t"):
            yield line[1:], timestamp


def build(now):
    last_steps = {}
    for line, timestamp in line_times("LOG.md"):
        match = re.match(r"- (?P<date>\d{4}-\d\d-\d\d)(?P<time>T\d\d:\d\d:\d\dZ)? \| (?P<task>[^|]+) \|", line)
        if match:
            task_id = match["task"].strip()
            if match["time"]:
                timestamp = datetime.fromisoformat(match["date"] + match["time"])
            last_steps[task_id] = max(timestamp, last_steps.get(task_id, timestamp))

    handoff = Path("HANDOFF.md").read_text().split("\nOpen work\n", maxsplit=1)[0]
    ordered = re.findall(r"^\d+\. ([A-Z][A-Z0-9-]*)[: (]", handoff, re.MULTILINE)
    order = {task_id: i for i, task_id in enumerate(ordered)}
    rows = []
    for line, board_date in line_times("BOARD.md"):
        if not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if len(cells) < 6:
            continue
        task_id, title, lead, status, _, next_step = cells[:6]
        if not ACTIVE.search(status):
            continue
        last = last_steps.get(task_id)
        if now - (last or board_date) > timedelta(hours=2):
            activity = last.strftime("%Y-%m-%d %H:%M UTC") if last else "no LOG entry"
            rows.append((order.get(task_id, len(order)), task_id,
                         f"- **{task_id} · {title}** ({lead}, {status}) — {activity}. {next_step}"))

    lines = [
        "Active tasks with more than two hours since their last logged step.",
        "",
        "Start with [HANDOFF.md](./HANDOFF.md) and confirm status in [BOARD.md](./BOARD.md).",
        "",
    ]
    lines.extend(row for _, _, row in sorted(rows))
    if not rows:
        lines.append("No active tasks crossed the two-hour threshold.")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    print(build(datetime.now(UTC)), end="")
