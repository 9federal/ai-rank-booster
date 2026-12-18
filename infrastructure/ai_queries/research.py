"""Private operator CLI for six-service research. See research.md for inputs."""

import argparse
import json
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from pydantic import ValidationError

from infrastructure.ai_queries import ProviderPaused
from infrastructure.ai_queries import research_dispatch as dispatch
from infrastructure.ai_queries import research_store as store
from infrastructure.ai_queries.research_plan import fixture
from infrastructure.api.contracts import require


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--db", type=Path, default=Path("runs/research.sqlite"))
    commands = cli.add_subparsers(dest="action", required=True)

    def command(name, help_text):
        sub = commands.add_parser(name, help=help_text)
        sub.add_argument("survey", help="Unique operator-selected survey ID")
        return sub

    plan = command("plan", "Validate and freeze a reviewed plan offline")
    plan.add_argument("--mode", type=int, required=True)
    plan.add_argument("--input", type=Path, required=True)
    sim = command("simulate", "Create or resume a permanently offline rehearsal")
    sim.add_argument("--mode", type=int)
    sim.add_argument("--input", type=Path, help="Defaults to a fictional scale test")
    sim.add_argument("--limit", type=int, help="Maximum additional batches")
    command("status", "Show local progress").add_argument(
        "--details", action="store_true"
    )
    command("pause", "Suspend future submissions")
    command("resume", "Lift a pause without sending anything")
    command("export", "Write a new private JSON handoff").add_argument(
        "output", type=Path
    )
    command("forecast", "Estimate remaining time offline").add_argument(
        "approval", type=Path
    )
    live = command("run", "Submit and collect an inclusive range in one review window")
    live.add_argument("first", type=int)
    live.add_argument("last", type=int)
    live.add_argument("approval", type=Path)
    for name, description in (
        ("submit", "Submit exactly one specified Olostep batch"),
        ("collect", "Read a submitted batch once"),
        ("recover", "Check a lost receipt and collect its results"),
        ("reconcile", "Check a debit against the promotional balance"),
    ):
        sub = command(name, description)
        sub.add_argument("seq", type=int, help="Local batch number")
        if name == "submit":
            sub.add_argument("approval", type=Path)
        elif name == "recover":
            sub.add_argument("receipt")
        elif name == "reconcile":
            sub.add_argument(
                "--actual", type=int, help="Verified charge for this batch"
            )
            sub.add_argument(
                "--unrelated", type=int, default=0, help="Verified unrelated charges"
            )
    return cli


def run(db, args):
    action, survey = args.action, args.survey
    if action == "plan":
        store.create(
            db, survey, json.loads(args.input.read_text(encoding="utf-8")), args.mode
        )
    elif action == "simulate":
        require(args.limit is None or args.limit > 0, "invalid_limit")
        if args.mode is not None:
            data = (
                json.loads(args.input.read_text(encoding="utf-8"))
                if args.input
                else fixture(args.mode)
            )
            store.create(db, survey, data, args.mode, simulate=True)
        else:
            require(args.input is None, "mode_required_for_new_survey")
        store.simulate(db, survey, args.limit)
    elif action in ("pause", "resume"):
        with db:
            db.execute(
                "UPDATE surveys SET paused=? WHERE survey=?",
                (action == "pause", survey),
            )
    elif action == "export":
        store.export(db, survey, args.output)
    elif action in ("forecast", "submit", "run"):
        approval = dispatch.Approval.model_validate_json(args.approval.read_bytes())
        if action == "forecast":
            store.read_survey(db, survey)
            return dispatch.forecast(db, survey, approval)
        if action == "run":
            dispatch.run_range(
                db,
                survey,
                args.first,
                args.last,
                os.getenv("OLOSTEP_API_KEY"),
                approval,
            )
        else:
            dispatch.submit(
                db, survey, args.seq, os.getenv("OLOSTEP_API_KEY"), approval
            )
    elif action in ("collect", "recover"):
        dispatch.collect(
            db,
            survey,
            args.seq,
            os.getenv("OLOSTEP_API_KEY"),
            recover=getattr(args, "receipt", None),
        )
    elif action == "reconcile":
        dispatch.reconcile(
            db,
            survey,
            args.seq,
            os.getenv("OLOSTEP_API_KEY"),
            actual=args.actual,
            unrelated=args.unrelated,
        )
    result = store.status(db, survey)
    if not getattr(args, "details", False):
        result.pop("groups")
        result.pop("coverage")
    return result


def main(argv=None):
    cli = parser()
    args = cli.parse_args(argv)
    try:
        with closing(store.connect(args.db)) as db:
            print(json.dumps(run(db, args), ensure_ascii=False, indent=2))
    except ValidationError as exc:
        # Never echo the prompt bank, operator input or credentials on failure.
        field = ".".join(map(str, exc.errors(include_input=False)[0]["loc"]))
        cli.error(f"Invalid research input at {field}")
    except (ValueError, ProviderPaused, sqlite3.Error, OSError) as exc:
        cli.error(str(exc))


if __name__ == "__main__":
    sys.exit(main())
