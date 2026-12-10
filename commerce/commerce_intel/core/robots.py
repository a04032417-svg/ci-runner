"""robots.txt rules for User-agent: * (Google semantics: longest match wins,
Allow wins ties, * wildcard, $ end anchor). The tool never fetches a
disallowed path; it reports what it skipped instead."""
from __future__ import annotations

import re


class Robots:
    def __init__(self, text: str | None, fetched: bool = True):
        self.fetched = fetched
        self.rules: list[tuple[bool, str, re.Pattern]] = []
        self.sitemaps: list[str] = []
        if not text:
            return
        groups, cur_agents, cur_rules, in_rules = [], [], [], False
        for raw in text.splitlines():
            line = raw.split("#", 1)[0].strip()
            if not line or ":" not in line:
                continue
            key, val = (x.strip() for x in line.split(":", 1))
            key = key.lower()
            if key == "sitemap":
                self.sitemaps.append(val)
                continue
            if key == "user-agent":
                if in_rules:
                    groups.append((cur_agents, cur_rules))
                    cur_agents, cur_rules, in_rules = [], [], False
                cur_agents.append(val.lower())
            elif key in ("allow", "disallow"):
                in_rules = True
                cur_rules.append((key == "allow", val))
        if cur_agents:
            groups.append((cur_agents, cur_rules))
        star = [r for agents, rules in groups if "*" in agents for r in rules]
        for allow, path in star:
            if not path:
                continue  # "Disallow:" with no value allows everything
            self.rules.append((allow, path, self._compile(path)))

    @staticmethod
    def _compile(path: str) -> re.Pattern:
        anchored = path.endswith("$")
        p = path[:-1] if anchored else path
        rx = "".join(".*" if ch == "*" else re.escape(ch) for ch in p)
        return re.compile("^" + rx + ("$" if anchored else ""))

    def allowed(self, path_and_query: str) -> bool:
        best_len, best_allow = -1, True
        for allow, path, rx in self.rules:
            if rx.match(path_and_query):
                n = len(path)
                if n > best_len or (n == best_len and allow):
                    best_len, best_allow = n, allow
        return best_allow

    def blocking_rule(self, path_and_query: str) -> str | None:
        best = None
        for allow, path, rx in self.rules:
            if rx.match(path_and_query) and (best is None or len(path) > len(best[1])):
                best = (allow, path)
        return None if best is None or best[0] else f"Disallow: {best[1]}"
