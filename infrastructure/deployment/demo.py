"""Reproduce the English demo from a fresh synthetic audit, even without a server."""

import sys

from flask import Flask, render_template

from infrastructure.api import sample, sample_budget
from infrastructure.api.check_contract import example
from infrastructure.report_storage_and_delivery import (
    blueprint,
    build_snapshot,
    embedded_styles,
)


def _scenario(fixture):
    # Never accept an operator record or service configuration here. Only this
    # fictional run may show all evidence plus the original source excerpts.
    audit = example(fixture)
    return {
        "snapshot": build_snapshot(audit, [a["id"] for a in audit["answers"]]),
        "sources": {p["url"]: p["text"] for p in [audit["page"], *audit["pages"]]},
    }


def render_demo(*, offline=False):
    return render_template(
        "demo.html",
        scenarios={"time": _scenario(sample), "budget": _scenario(sample_budget)},
        **(embedded_styles() if offline else {}),
    )


def standalone():
    app = Flask(__name__)
    app.jinja_env.trim_blocks = True
    app.jinja_env.lstrip_blocks = True
    app.register_blueprint(blueprint)
    with app.app_context():
        return render_demo(offline=True) + "\n"


if __name__ == "__main__":
    sys.stdout.buffer.write(standalone().encode("utf-8"))
