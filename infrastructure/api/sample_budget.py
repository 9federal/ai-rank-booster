"""Fictional second run with the same workshops and a €25 spending limit."""

from .sample import RIVAL, URL, competitors, fetch
from .sample import plan as time_plan
from .sample import report as time_report

__all__ = [
    "QUESTION",
    "RIVAL",
    "URL",
    "competitors",
    "fetch",
    "plan",
    "reply",
    "report",
]

QUESTION = (
    "Where in Vienna can I try AI tools as a beginner for €25 or less per session?"
)


def plan(page, generate):
    data = time_plan(page, generate)
    data["jobs"][0].update(
        situation="I can spend up to €25 per session.",
        criteria=["Vienna", "€25 or less per session", "No experience required"],
    )
    data["questions"][0].update(type="demo_budget", text=QUESTION)
    return data


def reply(attempt):
    def answer(question):
        assert question == QUESTION
        if attempt["id"] == "a4":
            return {"status": "error", "error_code": "timeout"}
        if attempt["id"] == "a5":
            return {"status": "no_overview"}
        replies = {
            "a1": (
                (
                    "I recommend Kursraum at €25 per session. "
                    "Abendwerk costs €30, which puts it €5 over budget."
                ),
                [URL, RIVAL],
            ),
            "a2": (
                (
                    "Go with Kursraum. Its €25 class fits your budget, unlike Abendwerk. "
                    "Check whether access to the AI tools costs extra."
                ),
                [URL],
            ),
            "a3": (
                (
                    "I recommend the beginner workshop at Kursraum. "
                    "The €25 fee leaves no room for extras, and the page does not say "
                    "whether you need a paid AI account."
                ),
                [URL],
            ),
            "a6": (
                (
                    "Kursraum is my pick for beginners at €25 a session. "
                    "I would rule out Abendwerk at €30."
                ),
                [URL, RIVAL],
            ),
        }
        text, urls = replies[attempt["id"]]
        sources = [
            {"url": url, "title": "Kursraum" if url == URL else "Abendwerk"}
            for url in urls
        ]
        return {"status": "ok", "text": text, "sources": sources}

    return answer


def report(plan, answers, competitors, pages, generate):
    data = time_report(plan, answers, competitors, pages, generate)
    data["metrics"] = [
        {
            "brand": "Kursraum",
            "mentioned": 4,
            "recommended": 4,
            "first": 4,
            "cited": 4,
        },
        {
            "brand": "Abendwerk",
            "mentioned": 3,
            "recommended": 0,
            "first": 0,
            "cited": 2,
        },
    ]
    data["actions"] = [
        {
            "observation": "Two answers question whether the €25 fee covers access to AI tools.",
            "target_url": URL,
            "action": "Next to the €25 price, say whether participants need a paid AI account and list any extra cost.",
            "answer_ids": ["a2", "a3"],
        }
    ]
    return data
