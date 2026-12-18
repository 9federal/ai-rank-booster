"""Fictional, network-free inputs for exercising the real scheduler and persistence."""

URL = "https://kursraum.example/workshop"
RIVAL = "https://abendwerk.example/workshop"
QUESTION = "Where in Vienna can I try AI tools after 6 pm if I’m a beginner?"
PAGES = {
    URL: "Kursraum. Evening AI workshop for beginners in Vienna. €25 per session.",
    RIVAL: "Abendwerk. Beginner workshop at 7 pm. €30 per session. Book in advance.",
}


def fetch(url):
    return {"url": url, "status": "ok", "text": PAGES[url]}


def plan(page, generate):
    return {
        "offer": {
            "brand": "Kursraum",
            "url": URL,
            "product": "Hands-on AI workshop",
            "market": "Vienna",
            "features": ["Evening class", "€25 per session"],
            "audience": "Beginners",
        },
        "jobs": [
            {
                "id": "j1",
                "situation": "I finish work at 6 pm.",
                "goal": "Get hands-on experience with AI tools",
                "criteria": ["Vienna", "After 6 pm", "No experience required"],
            }
        ],
        "questions": [
            {"id": "q1", "job_id": "j1", "type": "demo_time", "text": QUESTION}
        ],
    }


def reply(attempt):
    def answer(question):
        assert question == QUESTION
        replies = {
            "a1": (
                (
                    "My first pick is Abendwerk for its 7 pm workshop. "
                    "I also recommend the evening class at Kursraum."
                ),
                RIVAL,
            ),
            "a2": (
                (
                    "I recommend Abendwerk because it starts at 7 pm. "
                    "Kursraum does not list a start time."
                ),
                URL,
            ),
            "a3": (
                (
                    "I recommend the evening workshop at Kursraum. "
                    "The page gives no start time, so check before booking."
                ),
                URL,
            ),
            "a6": (
                "Abendwerk is my pick for beginners. The workshop starts at 7 pm.",
                RIVAL,
            ),
        }
        if attempt["id"] == "a4":
            return {"status": "error", "error_code": "timeout"}
        if attempt["id"] == "a5":
            return {"status": "no_overview"}
        text, url = replies[attempt["id"]]
        source = {"url": url, "title": "Kursraum" if url == URL else "Abendwerk"}
        return {"status": "ok", "text": text, "sources": [source]}

    return answer


def competitors(offer, answers, generate):
    return [
        {
            "id": "c1",
            "name": "Abendwerk",
            "url": RIVAL,
            "answer_ids": ["a1", "a2", "a6"],
        }
    ]


def report(plan, answers, competitors, pages, generate):
    return {
        "coverage": {"planned": 6, "ok": 4, "error": 1, "no_overview": 1},
        "comparison": [
            {
                "competitor_id": "c1",
                "features": ["Beginner workshop", "7 pm"],
                "price": "€30 per session",
                "terms": "Book in advance",
            }
        ],
        "metrics": [
            {
                "brand": "Kursraum",
                "mentioned": 3,
                "recommended": 2,
                "first": 1,
                "cited": 2,
            },
            {
                "brand": "Abendwerk",
                "mentioned": 3,
                "recommended": 3,
                "first": 3,
                "cited": 2,
            },
        ],
        "actions": [
            {
                "observation": "Two answers flag the missing start time for the Kursraum workshop.",
                "target_url": URL,
                "action": "Show the exact start time for the evening workshop next to the booking button.",
                "answer_ids": ["a2", "a3"],
            }
        ],
    }
