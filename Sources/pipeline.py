"""The rules of one Superpowers run by name: phases, plan tasks, what each event does to them, and how the app shows them.

They are in Rust, `core/crates/pipelines`, where `pipeline_tracker`'s calls use them. Each function here is one call, for
the tests and the probe that describe the rules. One that takes a run changes it in place and returns it. The event rules
may instead return a new run, or None when there is no run to report. Times are epoch seconds.
"""
import core_client

PHASES = ("brainstorm", "plan", "execute", "final-review", "verify", "pr", "ci", "merge")
MIN = 60.0


def _ask(name, *arguments):
    return core_client.call("/", "pipelines", "model", timeout=15, name=name, arguments=arguments)


def _change(name, run, *arguments):
    answer = _ask(name, run, *arguments)
    if run is None or answer is None or answer["launchedAt"] != run["launchedAt"]:
        return answer  # Another run.
    run.clear()
    run.update(answer)
    return run


def may_change_run(command):
    return _ask("may_change_run", command)


def new_run(now):
    return _ask("new_run", now)


def is_finished(run):
    return _ask("is_finished", run)


def advance_to(run, phase, now):
    return _change("advance_to", run, phase, now)


def complete_phase(run, phase, now):
    return _change("complete_phase", run, phase, now)


def parse_plan_tasks(text):
    return _ask("parse_plan_tasks", text)


def slug_name(path):
    return _ask("slug_name", path)


def with_plan(run, plan_path, parsed):
    return _change("with_plan", run, plan_path, parsed)


def start_task(run, n, now):
    return _change("start_task", run, n, now)


def review_task(run, now):
    return _change("review_task", run, now)


def apply_ledger(run, text, now):
    return _change("apply_ledger", run, text, now)


def skill_event(run, skill, now):
    return _change("skill_event", run, skill, now)


def document_event(run, kind, path, parsed, is_new, now):
    return _change("document_event", run, kind, path, parsed, is_new, now)


def workspace_path(command, output):
    return _ask("workspace_path", command, output)


def attach_workspace(run, workspace, plan_path, parsed, now):
    return _change("attach_workspace", run, workspace, plan_path, parsed, now)


def pull_request_created(run, url, now):
    return _change("pull_request_created", run, url, now)


def command_event(run, command, output, now):
    return _change("command_event", run, command, output, now)


def apply_pr_view(run, view, now):
    return _change("apply_pr_view", run, view, now)


def schedule(run, now):
    return _ask("schedule", run, now)


def render(run, now, waiting=False, active_agents=0, frozen=False):
    return _ask("render", run, now, waiting, active_agents, frozen)
