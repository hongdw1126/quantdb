"""공통 연구 흐름을 명령줄에서 실행한다."""

import argparse
from datetime import date
from pathlib import Path

from quantdb.core import load_settings
from quantdb.pipelines.demo import run_demo


def main() -> None:
    parser = argparse.ArgumentParser(description="Offline synthetic quant research")
    commands = parser.add_subparsers(dest="command", required=True)
    demo = commands.add_parser("demo", help="Run deterministic synthetic end-to-end example")
    demo.add_argument("--config", type=Path, required=True)
    demo.add_argument("--project-root", type=Path, default=None)
    backtest = commands.add_parser("backtest", help="Run a strategy config on prepared tables")
    backtest.add_argument("--config", type=Path, required=True)
    backtest.add_argument("--project-root", type=Path, default=Path.cwd())
    data = commands.add_parser("data", help="Turn collected files into backtest tables")
    data.add_argument("--project-root", type=Path, default=Path.cwd())
    prepare = data.add_subparsers(dest="action", required=True).add_parser("prepare")
    prepare.add_argument("spec", type=Path, help="Data spec YAML, e.g. configs/data/<name>.yaml")
    prepare.add_argument("--version", help="Folder name (default: last price date)")
    storage = commands.add_parser(
        "storage", help="Initialize PostgreSQL or verify a synthetic release"
    )
    storage.add_argument("action", choices=("migrate", "fixture"))
    storage.add_argument("--project-root", type=Path, default=Path.cwd())
    dataguide = commands.add_parser("dataguide", help="Stage or publish an exported file")
    dataguide.add_argument("--project-root", type=Path, default=Path.cwd())
    dataguide.add_argument("--object-root", type=Path, required=True)
    dg_actions = dataguide.add_subparsers(dest="action", required=True)
    stage = dg_actions.add_parser("stage")
    stage.add_argument("--file", type=Path, required=True)
    stage.add_argument("--profile", type=Path, required=True)
    stage.add_argument("--batch", type=Path, required=True)
    for action in ("inspect", "publish"):
        dg_actions.add_parser(action).add_argument("import_id")
    wrds_parser = commands.add_parser("wrds", help="Collect quarterly WRDS financials")
    wrds_parser.add_argument("--start", type=date.fromisoformat, required=True)
    wrds_parser.add_argument("--end", type=date.fromisoformat, required=True)
    wrds_parser.add_argument("--username")
    wrds_parser.add_argument("--dataset", default="fundamentals_quarterly")

    options_parser = commands.add_parser(
        "optionmetrics", help="OptionMetrics IvyDB US를 Parquet으로 수집한다."
    )
    reference_parser = commands.add_parser(
        "wrds-reference", help="CRSP, Compustat 또는 OptionMetrics 연결표를 수집한다."
    )
    reference_parser.add_argument("dataset", choices=("optionmetrics_crsp", "crsp", "compustat"))
    for command in (wrds_parser, options_parser, reference_parser):
        command.add_argument("--project-root", type=Path, default=Path.cwd())
        command.add_argument("--output", type=Path, help="Absolute or relative to project root")

    market = commands.add_parser("market", help="Collect and check public market observations")
    market.add_argument("provider", choices=("ojk", "ecb", "upbit"))
    market.add_argument("--start", type=date.fromisoformat, required=True)
    market.add_argument("--end", type=date.fromisoformat, required=True)
    market.add_argument("--project-root", type=Path, default=Path.cwd())
    market.add_argument("--replay", type=Path, help="Recheck saved raw data without network access")

    paper = commands.add_parser("paper", help="Prepare PDFs or validate a ResearchCard")
    paper.add_argument("--project-root", type=Path, default=Path.cwd())
    actions = paper.add_subparsers(dest="action", required=True)
    actions.add_parser("schema")
    actions.add_parser("prepare").add_argument("pdf", type=Path, nargs="+")
    feasibility = actions.add_parser("feasibility", help="Check local data for a published card")
    draft = actions.add_parser("draft", help="Turn a card strategy into a backtest config draft")
    draft.add_argument("--strategy", required=True, help="Strategy ID or role, e.g. best_reported")
    draft.add_argument("--output", type=Path, required=True, help="New YAML file to fill in")
    run = actions.add_parser("run", help="Select data, write configs and backtest every strategy")
    for action in (draft, run):
        action.add_argument(
            "--data", help="Substitute table set ID (default: only data matching the paper)"
        )
    for check in (feasibility, draft, run):
        check.add_argument("card", help="Unique paper ID or registry edition key")
        check.add_argument("--revision", help="Published revision, e.g. v001 (default: current)")
    for action in ("validate", "publish"):
        actions.add_parser(action).add_argument("run_id")

    args = parser.parse_args()
    if args.command == "backtest":
        from quantdb.pipelines.backtest import describe, run_backtest

        try:
            output, summary = run_backtest(args.config, args.project_root)
        except (OSError, ValueError) as exc:
            backtest.error(str(exc))
        print(describe(summary))
        print(output)
        return
    if args.command == "data":
        from quantdb.pipelines.prepare_data import describe as describe_data
        from quantdb.pipelines.prepare_data import prepare as prepare_tables

        try:
            folder, rows = prepare_tables(args.spec, args.project_root, args.version)
        except (OSError, ValueError) as exc:
            data.error(str(exc))
        print(describe_data(rows))
        print(folder)
        return
    if args.command == "market":
        from quantdb.pipelines.market_data import collect

        try:
            print(collect(args.project_root, args.provider, args.start, args.end, args.replay))
        except (OSError, ValueError, KeyError) as exc:
            market.error(str(exc))
        return
    if args.command == "paper":
        from quantdb.pipelines.paper_to_strategy.pipeline import (
            create_research_pipeline,
            export_schema,
        )

        try:
            if args.action == "schema":
                print(export_schema(args.project_root / "docs/research_card"))
                return
            if args.action == "feasibility":
                from quantdb.pipelines.paper_to_strategy.feasibility import (
                    create_feasibility_pipeline,
                )

                pipeline = create_feasibility_pipeline(args.project_root)
                print(pipeline.run(args.card, revision=args.revision))
                return
            if args.action == "draft":
                from quantdb.pipelines.paper_to_strategy.draft import write_draft

                path, left = write_draft(
                    args.project_root,
                    args.card,
                    args.strategy,
                    args.output,
                    revision=args.revision,
                    data=args.data,
                )
                for item in left:
                    print(f"정해야 함: {item}")
                print(path)
                return
            if args.action == "run":
                from quantdb.pipelines.paper_to_strategy.draft import describe_card, run_card

                folder, rows = run_card(
                    args.project_root, args.card, revision=args.revision, data=args.data
                )
                print(describe_card(rows))
                print(folder)
                return
            pipeline = create_research_pipeline(args.project_root)
            if args.action == "prepare":
                print(pipeline.prepare(args.pdf))
            else:
                print(pipeline.finish(args.run_id, issue=args.action == "publish"))
        except ModuleNotFoundError as exc:
            if exc.name != "pymupdf":
                raise
            paper.error("Install the papers extra to parse PDFs")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            paper.error(str(exc))
        return
    wrds_commands = {
        "wrds": wrds_parser,
        "optionmetrics": options_parser,
        "wrds-reference": reference_parser,
    }
    if args.command in wrds_commands:
        from quantdb.pipelines.wrds import run_wrds

        try:
            snapshot = run_wrds(
                args.command,
                args.output,
                args.project_root,
                dataset=getattr(args, "dataset", None),
                start=getattr(args, "start", None),
                end=getattr(args, "end", None),
                username=getattr(args, "username", None),
            )
        except ValueError as exc:
            wrds_commands[args.command].error(str(exc))
        if snapshot is not None:
            print(snapshot)
        return
    if args.command == "dataguide":
        from quantdb.cli.commands.dataguide import run_dataguide

        raise SystemExit(run_dataguide(args))
    if args.command == "storage":
        from quantdb.pipelines.storage import run_storage

        print(run_storage(args.action, args.project_root.resolve()))
        return
    config = args.config.resolve()
    root = args.project_root
    if root is None:
        # 기본 설정은 configs/backtest에 있고 이전 사용자 설정은 한 단계 위에 있다.
        root = (
            config.parents[2]
            if config.parent.parts[-2:] == ("configs", "backtest")
            else config.parent.parent
        )
    root = root.resolve()
    print(run_demo(load_settings(config), root))


if __name__ == "__main__":
    main()
