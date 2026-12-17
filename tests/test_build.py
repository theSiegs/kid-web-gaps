"""Tests for scripts/build.py (standard library only): python -m unittest discover -s tests"""
from __future__ import annotations

import datetime as dt
import io
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import build  # noqa: E402

build.warn = lambda msg: None  # the warnings tests trigger on purpose shouldn't show as annotations in CI

TODAY = dt.date(2026, 12, 17)


def decide(candidates=None, previous=(), prev_meta=None, pending=None, always=None, never=None, review=None,
           missing=None, rank=None, today=TODAY, curated=None):
    return build.decide(candidates or {}, set(previous), prev_meta or {}, pending or {}, always or {},
                        never or {}, review or {}, missing or {}, rank or {}, today, curated)


class Decide(unittest.TestCase):
    def test_new_domain_verdicts(self):
        cands = {d: {"category": "social", "rank": 5} for d in ("k.com", "d.com", "r.com", "n.com")}
        review = {"k.com": {"decision": "keep", "reason": "x"}, "d.com": {"decision": "drop", "reason": "y"},
                  "r.com": {"decision": "review", "reason": "z"}}
        pub, pend, never, _ = decide(cands, review=review)
        self.assertEqual(set(pub), {"k.com"})
        self.assertEqual(pub["k.com"]["reason"], "AI: x")
        self.assertEqual(never["d.com"], "AI: y")
        self.assertEqual(pend["r.com"], "AI unsure: z")
        self.assertTrue(pend["n.com"].endswith(build.NOT_REVIEWED))

    def test_previous_stays_published_without_review(self):
        pub, *_ = decide({"a.com": {"category": "social", "rank": 1}}, previous={"a.com"},
                         prev_meta={"a.com": {"category": "social", "rank": 2, "reason": "old"}})
        self.assertEqual(pub["a.com"], {"category": "social", "rank": 1, "reason": "old"})

    def test_unreviewed_pending_gets_an_answer_later(self):
        cands = {"p.com": {"category": "gambling.mini", "rank": 9}}
        pending = {"p.com": "new in gambling.mini, not reviewed yet"}
        pub, pend, *_ = decide(cands, pending=pending, review={"p.com": {"decision": "keep", "reason": "bet"}})
        self.assertIn("p.com", pub)
        self.assertNotIn("p.com", pend)

    def test_unsure_pending_waits_for_a_human(self):
        cands = {"p.com": {"category": "gambling.mini", "rank": 9}}
        pub, pend, *_ = decide(cands, pending={"p.com": "AI unsure: hm"},
                               review={"p.com": {"decision": "keep", "reason": "bet"}})
        self.assertNotIn("p.com", pub)
        self.assertEqual(pend["p.com"], "AI unsure: hm")

    def test_always_wins_and_leaves_pending(self):
        cands = {"a.com": {"category": "social", "rank": 3}}
        pub, pend, *_ = decide(cands, pending={"a.com": "AI unsure: hm"}, always={"a.com": "note"}, rank={"a.com": 3})
        self.assertEqual(pub["a.com"], {"category": "always-block", "rank": 3, "reason": "note"})
        self.assertEqual(pend, {})

    def test_curated_published_with_its_category(self):
        cands = {"s.com": {"category": "social", "rank": 5}, "new.com": {"category": "social", "rank": 6}}
        curated = {"s.com": {"category": "stranger-chat", "reason": "r"}, "b.com": {"category": "search-engines", "reason": ""}}
        pub, pend, *_ = decide(cands, curated=curated, never={"b.com": "old AI drop"}, rank={"s.com": 5})
        self.assertEqual(pub["s.com"], {"category": "stranger-chat", "rank": 5, "reason": "r"})
        self.assertEqual(pub["b.com"]["category"], "search-engines")  # a human list wins over never-block
        self.assertEqual(pend, {"new.com": "new in social, not reviewed yet"})  # curated ones skip the review

    def test_always_beats_curated(self):
        pub, *_ = decide(always={"x.com": "n"}, curated={"x.com": {"category": "dating", "reason": ""}})
        self.assertEqual(pub["x.com"]["category"], "always-block")

    def test_pending_gone_from_sources_is_dropped(self):
        _, pend, *_ = decide({}, pending={"gone.com": "AI unsure: hm"})
        self.assertEqual(pend, {})

    def test_missing_domain_kept_during_grace(self):
        prev_meta = {"g.com": {"category": "gambling.mini", "rank": 9999, "reason": "r"}}
        pub, _, _, missing = decide({}, previous={"g.com"}, prev_meta=prev_meta, rank={"g.com": 10050})
        self.assertEqual(pub["g.com"]["rank"], 10050)
        self.assertEqual(missing, {"g.com": TODAY.isoformat()})
        since = (TODAY - dt.timedelta(days=build.GRACE_DAYS - 1)).isoformat()
        pub, _, _, missing = decide({}, previous={"g.com"}, prev_meta=prev_meta, missing={"g.com": since})
        self.assertIn("g.com", pub)
        self.assertEqual(missing["g.com"], since)

    def test_missing_domain_removed_after_grace(self):
        prev_meta = {"g.com": {"category": "gambling.mini", "rank": 9999, "reason": "r"}}
        since = (TODAY - dt.timedelta(days=build.GRACE_DAYS)).isoformat()
        pub, _, _, missing = decide({}, previous={"g.com"}, prev_meta=prev_meta, missing={"g.com": since})
        self.assertNotIn("g.com", pub)
        self.assertEqual(missing, {})

    def test_returning_domain_clears_missing(self):
        cands = {"g.com": {"category": "gambling.mini", "rank": 9000}}
        prev_meta = {"g.com": {"category": "gambling.mini", "rank": 9999, "reason": "r"}}
        pub, _, _, missing = decide(cands, previous={"g.com"}, prev_meta=prev_meta, missing={"g.com": "2026-12-10"})
        self.assertIn("g.com", pub)
        self.assertEqual(missing, {})

    def test_human_decisions_skip_grace(self):
        prev_meta = {"n.com": {"category": "social", "rank": 1, "reason": ""},
                     "a.com": {"category": "always-block", "rank": None, "reason": ""},
                     "d.com": {"category": "dating", "rank": None, "reason": ""}}
        pub, _, _, missing = decide({}, previous={"n.com", "a.com", "d.com"}, prev_meta=prev_meta, never={"n.com": "no"})
        self.assertEqual(pub, {})
        self.assertEqual(missing, {})

    def test_cap_keeps_always_then_best_rank(self):
        old = build.MAX_DOMAINS
        build.MAX_DOMAINS = 2
        try:
            cands = {"low.com": {"category": "social", "rank": 900}, "top.com": {"category": "social", "rank": 1}}
            pub, *_ = decide(cands, previous={"low.com", "top.com"}, always={"x.com": ""})
        finally:
            build.MAX_DOMAINS = old
        self.assertEqual(set(pub), {"x.com", "top.com"})


class Sources(unittest.TestCase):
    def test_hagezi_ok(self):
        text = "# Title: x\n# Number of entries: 2\n#\na.com\nB.com\n"
        self.assertEqual(build.parse_hagezi(text, "x"), ["a.com", "b.com"])

    def test_hagezi_truncated(self):
        with self.assertRaises(ValueError):
            build.parse_hagezi("# Number of entries: 200\na.com\n", "x")

    def test_hagezi_not_a_list(self):
        with self.assertRaises(ValueError):
            build.parse_hagezi("<html>rate limited</html>", "x")

    def _zip(self, rows: int) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("top-1m.csv", "".join(f"{i},d{i}.com\r\n" for i in range(1, rows + 1)))
        return buf.getvalue()

    def test_tranco_short_file_fails(self):
        with self.assertRaises(ValueError):
            build.parse_tranco(self._zip(1000))

    def test_tranco_ok(self):
        old = build.TRANCO_MIN_ROWS
        build.TRANCO_MIN_ROWS = 3
        try:
            self.assertEqual(build.parse_tranco(self._zip(3)), {"d1.com": 1, "d2.com": 2, "d3.com": 3})
        finally:
            build.TRANCO_MIN_ROWS = old


class Patterns(unittest.TestCase):
    def test_companion_names(self):
        rank = {d: 100 for d in ("gptgirlfriend.online", "crushon.ai", "roleplay.chat", "mywaifu.net",
                                  "thaifriendly.com", "chatgpt.com", "sub.claude.ai", "weather.ai", "chat.ai")}
        rank["far-waifu.com"] = build.AI_COMPANION_CUT + 1
        got = build.ai_companion_candidates(rank)
        for d in ("gptgirlfriend.online", "crushon.ai", "roleplay.chat", "mywaifu.net", "chat.ai"):
            self.assertIn(d, got)
        for d in ("thaifriendly.com", "chatgpt.com", "sub.claude.ai", "weather.ai", "far-waifu.com"):
            self.assertNotIn(d, got)

    def test_nsfw_source(self):
        rank = {"brand.ai": 5000, "porn.fm": 5000, "site.com": 5000, "far.ai": build.AI_COMPANION_CUT + 1}
        got = build.ai_companion_candidates(rank, ["brand.ai", "porn.fm", "site.com", "far.ai", "unranked.ai"])
        self.assertEqual(set(got) - {"poe.com"}, {"brand.ai"})

    def test_is_assistant(self):
        self.assertTrue(build.is_assistant("x.ai"))
        self.assertTrue(build.is_assistant("api.x.ai"))
        self.assertFalse(build.is_assistant("notx.ai"))

    def test_infra_and_domain(self):
        for d in ("fbcdn.net", "dns.google", "cdn77.com", "api.example.com"):
            self.assertTrue(build.INFRA.search(d), d)
        for d in ("imgur.com", "mediafire.com", "discord.com"):
            self.assertFalse(build.INFRA.search(d), d)
        self.assertTrue(build.DOMAIN.match("example.co.uk"))
        for d in ("https://x.com/", "www x.com", "localhost"):
            self.assertFalse(build.DOMAIN.match(d), d)


class Files(unittest.TestCase):
    def test_list_round_trip_and_override_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "l.txt"
            p.write_text("# head\nB.com  # note # with hash\nhttps://x.com/\nc.org\n", encoding="utf-8")
            self.assertEqual(build.read_list(p)["b.com"], "note # with hash")
            self.assertEqual(build.read_overrides(p), {"b.com": "note # with hash", "c.org": ""})
            build.write_list(p, build.header_of(p), {"c.org": "", "a.net": "n"})
            self.assertEqual(p.read_text(encoding="utf-8"), "# head\na.net  # n\nc.org\n")

    def test_curated_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "dating.txt").write_text("# head\nA.com  # n\nnot a domain\n", encoding="utf-8")
            (Path(tmp) / "search-engines.txt").write_text("a.com\nb.com\n", encoding="utf-8")
            self.assertEqual(build.read_curated(Path(tmp)), {"a.com": {"category": "dating", "reason": "n"},
                                                             "b.com": {"category": "search-engines", "reason": ""}})
        self.assertEqual(build.read_curated(Path(tmp) / "gone"), {})

    def test_repo_curated_lists_are_clean(self):
        cur = build.read_curated(build.CURATED_DIR)
        self.assertEqual({c["category"] for c in cur.values()}, {"search-engines", "dating", "anon-qa", "stranger-chat"})
        never = build.read_list(build.ROOT / "overrides" / "never-block.txt")
        always = build.read_list(build.ROOT / "overrides" / "always-block.txt")
        self.assertEqual(set(cur) & set(never), set())
        self.assertEqual(set(cur) & set(always), set())

    def test_parse_review(self):
        text = json.dumps([{"domain": "A.com", "decision": "keep", "reason": "r"},
                           {"domain": "b.com", "decision": "maybe", "reason": "r"}, "junk", {"decision": "drop"}])
        self.assertEqual(build.parse_review(text), {"a.com": {"decision": "keep", "reason": "r"}})


if __name__ == "__main__":
    unittest.main()
