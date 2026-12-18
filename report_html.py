"""Self-contained HTML renderer for LIC Testing Reports."""

import html
import os
import re
import tempfile
from pathlib import Path

from ado_report import TEAM_AREAS


STATE_ORDER = [
    "New",
    "Defining",
    "Ready",
    "Implementing",
    "Testing",
    "Validating",
    "Closed",
]
BUG_STATE_ORDER = ["New", "Active", "Closed"]
POST_DEV_STATE_ORDER = [
    "New",
    "Ready",
    "Implementing",
    "Testing",
    "Validating",
    "Closed",
]
INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
ADO_ITEM_URL = (
    "https://dev.azure.com/aspentechnology/"
    "AspenTech%20SAFe/_workitems/edit/{}"
)


def escape(value):
    return html.escape(str(value if value is not None else ""), quote=True)


def report_name(iteration_inputs):
    inputs = [str(value).strip() for value in iteration_inputs if str(value).strip()]
    if not inputs:
        raise ValueError("At least one iteration is required.")
    return "LIC Testing Report ({})".format(" + ".join(inputs))


def report_filename(name):
    safe = INVALID_FILENAME_CHARS.sub("_", name).rstrip(" .")
    if not safe:
        raise ValueError("The iteration names do not produce a valid report filename.")
    return safe + ".html"


def work_item_link(item_id, text=None, css_class="", aria_label=""):
    class_attr = ' class="{}"'.format(escape(css_class)) if css_class else ""
    aria_attr = ' aria-label="{}"'.format(escape(aria_label)) if aria_label else ""
    label = str(item_id) if text is None else str(text)
    return '<a{}{} href="{}">{}</a>'.format(
        class_attr,
        aria_attr,
        ADO_ITEM_URL.format(int(item_id)),
        escape(label),
    )


def _sort_state(item, order):
    state = item.get("state", "")
    try:
        rank = order.index(state)
        return (rank, "", int(item["id"]))
    except ValueError:
        return (len(order), state.casefold(), int(item["id"]))


def _render_task(task):
    task_id = int(task["id"])
    state = escape(task.get("state", ""))
    if task.get("state") in ("New", "Active"):
        state = (
            '<span class="state-open-highlight" aria-label="Task {} state {}; '
            'highlighted because it is currently New or Active">{}</span>'
        ).format(task_id, escape(task["state"]), state)
    elif task.get("latest_close_in_period"):
        state = (
            '<span class="state-closed-highlight" aria-label="Task {} state Closed; '
            'latest transition to Closed occurred during the reporting period">Closed</span>'
        ).format(task_id)
    return (
        '<div class="linked-item">{} - {} '
        '<span class="linked-meta">(State: {}; Assigned to: {})</span></div>'
    ).format(
        work_item_link(task_id),
        escape(task.get("title", "")),
        state,
        escape(task.get("assigned", "")),
    )


def _render_test_case(test_case):
    case_id = int(test_case["id"])
    return (
        '<div class="linked-item">{} - {} '
        '<span class="linked-meta">(State: {}; Assigned to: {})</span></div>'
    ).format(
        work_item_link(
            case_id,
            css_class="test-case-id",
            aria_label="Test Case {} highlighted in dark blue".format(case_id),
        ),
        escape(test_case.get("title", "")),
        escape(test_case.get("state", "")),
        escape(test_case.get("assigned", "")),
    )


def _render_linked_items(story):
    tasks = sorted(story.get("tasks", []), key=lambda task: int(task["id"]))
    test_cases = sorted(
        story.get("test_cases", []),
        key=lambda case: int(case["id"]),
    )
    return "".join(
        [_render_task(task) for task in tasks]
        + [_render_test_case(case) for case in test_cases]
    )


def _render_story_table(stories, category, opened):
    if not stories:
        return ""
    rows = sorted(stories, key=lambda story: _sort_state(story, STATE_ORDER))
    open_attr = " open" if opened else ""
    parts = [
        '<details class="story-category"{}><summary><h5>{} ({})</h5></summary>'.format(
            open_attr,
            escape(category),
            len(rows),
        ),
        '<div class="table-wrap"><table class="story-table">',
        "<caption>{} entries, sorted by current state and ID</caption>".format(
            len(rows)
        ),
        "<thead><tr><th scope=\"col\">ID</th><th scope=\"col\">Title</th>"
        "<th scope=\"col\">Current State</th>"
        "<th scope=\"col\">Linked Tasks and Tested by Test Case</th></tr></thead><tbody>",
    ]
    for story in rows:
        story_id = int(story["id"])
        has_close_highlight = any(
            task.get("latest_close_in_period")
            for task in story.get("tasks", [])
        )
        if has_close_highlight:
            id_html = (
                '<a aria-label="Story ID {}; a linked Task latest transitioned '
                'to Closed during the reporting period" href="{}">'
                '<span class="story-id-highlight">{}</span></a>'
            ).format(story_id, ADO_ITEM_URL.format(story_id), story_id)
        else:
            id_html = work_item_link(story_id)
        parts.append(
            "<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>".format(
                id_html,
                escape(story.get("title", "")),
                escape(story.get("state", "")),
                _render_linked_items(story),
            )
        )
    parts.append("</tbody></table></div></details>")
    return "".join(parts)


def _render_iteration(stories, selection):
    group = [
        story
        for story in stories
        if story.get("iteration_path", "").casefold()
        == selection["path"].casefold()
    ]
    if not group:
        return ""
    testing = [
        story
        for story in group
        if story.get("category") == "Testing User Story"
    ]
    tested_done = [
        story
        for story in group
        if story.get("category") == "Tested Done User Story"
    ]
    return (
        '<details class="iteration-section" open><summary><h4>{}</h4></summary>'
        '<p class="iteration-path">Resolved path: <code>{}</code></p>{}{}{}</details>'
    ).format(
        escape(selection["name"]),
        escape(selection["path"]),
        _render_story_table(testing, "Testing User Story", True),
        _render_story_table(tested_done, "Tested Done User Story", False),
        "",
    )


def _render_bug_table(bugs, work_item_type):
    if not bugs:
        return ""
    state_order = (
        BUG_STATE_ORDER
        if work_item_type == "Bug"
        else POST_DEV_STATE_ORDER
    )
    rows = sorted(bugs, key=lambda bug: _sort_state(bug, state_order))
    parts = [
        '<details class="bug-section"><summary><h3>{} ({})</h3></summary>'
        '<div class="table-wrap"><table class="bug-table">'
        "<caption>{} records, ordered by current state and ID</caption>"
        "<thead><tr><th scope=\"col\">ID</th><th scope=\"col\">Type</th>"
        "<th scope=\"col\">Title</th><th scope=\"col\">Current State</th>"
        "<th scope=\"col\">Assigned To</th><th scope=\"col\">Priority</th>"
        "<th scope=\"col\">Submitted By</th><th scope=\"col\">Changed By</th>"
        "<th scope=\"col\">Closed By</th></tr></thead><tbody>".format(
            escape(work_item_type),
            len(rows),
            len(rows),
        )
    ]
    for bug in rows:
        state = escape(bug.get("state", ""))
        if bug.get("state_changed_in_period"):
            state = (
                '<span class="bug-state-highlight" aria-label="{} {} state {}; '
                'work-item state changed during the reporting period">{}</span>'
            ).format(
                escape(work_item_type),
                int(bug["id"]),
                escape(bug.get("state", "")),
                state,
            )
        parts.append(
            "<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td>"
            "<td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>".format(
                work_item_link(bug["id"]),
                escape(bug.get("type", "")),
                escape(bug.get("title", "")),
                state,
                escape(bug.get("assigned", "")),
                escape(bug.get("priority", "Not set")),
                escape(bug.get("submitted", "")),
                escape(bug.get("changed", "")),
                escape(bug.get("closed_by", "")),
            )
        )
    parts.append("</tbody></table></div></details>")
    return "".join(parts)


CSS = """
:root { color-scheme: light; font-family: Arial, Helvetica, sans-serif; color: #202124; background: #fff; }
* { box-sizing: border-box; }
body { margin: 0; padding: 1.25rem; font-size: calc(1rem - 2pt); line-height: 1.45; }
h1 { font-size: calc(2rem - 2pt); line-height: 1.2; }
.report-heading { display: flex; align-items: center; gap: 1rem; flex-wrap: wrap; }
.report-heading h1 { margin: .67em 0; }
.refresh-form { margin: 0; }
h2 { font-size: calc(1.5rem - 2pt); line-height: 1.25; }
h3 { font-size: calc(1.17rem - 2pt); line-height: 1.3; }
h4 { font-size: calc(1.17rem - 2pt); line-height: 1.3; }
h5 { font-size: calc(1rem - 2pt); line-height: 1.35; }
header { max-width: 100%; margin-bottom: 1rem; }
.meta p { margin: .25rem 0; }
.report-explanations { padding-left: 1.3rem; }
.report-explanations li { margin: .25rem 0; }
.team-section, .user-stories-section, .iteration-section, .story-category, .bug-section { margin: .7rem 0; }
.team-section > summary { background: #f0f3f6; border: 1px solid #c7cdd4; border-radius: .25rem; padding: .2rem .65rem; }
.team-section > summary h2, .user-stories-section > summary h3, .iteration-section > summary h4, .story-category > summary h5, .bug-section > summary h3 { display: inline-block; margin: .35rem 0; }
.user-stories-section, .story-category, .bug-section { margin-left: .8rem; }
.user-stories-section > summary { padding: .15rem .5rem; background: #f4f8f4; }
.bug-section > summary { padding: .15rem .5rem; background: #f8f6f1; }
.iteration-section { margin-left: .8rem; }
.iteration-section > summary { padding: .2rem .55rem; background: #f8f9fa; border-left: 3px solid #7b8794; }
.iteration-path { margin: .35rem .6rem .5rem; color: #4a4f55; }
.story-category > summary { padding: .15rem .5rem; background: #f4f8f4; }
summary { cursor: pointer; }
summary:focus-visible, a:focus-visible { outline: 3px solid #1464a5; outline-offset: 3px; border-radius: 2px; }
a { color: #0645ad; text-decoration: none; }
a:hover { color: #00336f; text-decoration: none; }
.table-wrap { width: 100%; overflow-x: auto; margin: .4rem 0 1rem; }
table { border-collapse: collapse; width: 100%; font-size: calc(1rem - 2pt); }
.story-table { min-width: 980px; }
.bug-table { min-width: 1180px; }
th, td { border: 1px solid #c7cdd4; padding: .45rem .55rem; }
th { background: #e9edf1; text-align: left; vertical-align: middle; white-space: nowrap; }
td { vertical-align: top; }
caption { text-align: left; font-weight: 600; padding: .25rem 0; }
.linked-item { margin: 0 0 .35rem; }
.linked-item:last-child { margin-bottom: 0; }
.linked-meta { color: #4b5056; }
.state-open-highlight { background: #ffe28a; color: #382800; font-style: italic; padding: 0 .18rem; border-radius: .12rem; }
.state-closed-highlight, .story-id-highlight { background: #b7e4c7; color: #102b1c; font-weight: 700; padding: 0 .18rem; border-radius: .12rem; }
.bug-state-highlight { background: #0b5d1e; color: #fff; font-weight: 700; font-style: italic; padding: 0 .2rem; border-radius: .12rem; }
.test-case-id { background: #003f7d; color: #fff; font-weight: 700; font-style: italic; padding: 0 .2rem; border-radius: .12rem; }
.legend { width: auto; min-width: 700px; }
.legend .swatch { min-width: 155px; }
.swatch-open { background: #ffe28a; color: #382800; font-style: italic; }
.swatch-closed { background: #b7e4c7; color: #102b1c; font-weight: 700; }
.swatch-bug { background: #0b5d1e; color: #fff; font-weight: 700; font-style: italic; }
.swatch-test { background: #003f7d; color: #fff; font-weight: 700; font-style: italic; }
@media (max-width: 700px) { body { padding: .75rem; } table { font-size: calc(0.9rem - 2pt); } .team-section > summary h2 { max-width: 92%; } }
"""


def render_report(data, iteration_inputs):
    title = report_name(iteration_inputs)
    selected_paths = "".join(
        "<code>{}</code>{}".format(
            escape(selection["path"]),
            ";" if index < len(data["iterations"]) - 1 else ".",
        )
        for index, selection in enumerate(data["iterations"])
    )
    team_sections = []
    for team in data["teams"]:
        stories = team["stories"]
        bugs = team["bugs"]
        open_attr = " open" if stories else ""
        content = [
            '<details class="team-section"{}><summary><h2>{}</h2></summary>'.format(
                open_attr,
                escape(team["heading"]),
            )
        ]
        if stories:
            content.append(
                '<details class="user-stories-section"><summary><h3>User Stories ({})'
                "</h3></summary>".format(len(stories))
            )
            for selection in data["iterations"]:
                content.append(_render_iteration(stories, selection))
            content.append("</details>")
        for work_item_type in ("Bug", "Post Development Bug"):
            content.append(
                _render_bug_table(
                    [
                        bug
                        for bug in bugs
                        if bug.get("type") == work_item_type
                    ],
                    work_item_type,
                )
            )
        content.append("</details>")
        team_sections.append("".join(content))

    report_date = data["end_date"].isoformat()
    period = "{} to {} (inclusive, UTC+08:00); UTC interval [{}, {}).".format(
        data["start_date"].isoformat(),
        data["end_date"].isoformat(),
        data["start_utc"].strftime("%Y-%m-%d %H:%M"),
        data["end_utc"].strftime("%Y-%m-%d %H:%M"),
    )
    query_time = data["queried_at"].strftime("%Y-%m-%d %H:%M:%S UTC+08:00")
    refresh_iterations = "".join(
        '<input type="hidden" name="iteration" value="{}">'.format(
            escape(selection["input"])
        )
        for selection in data["iterations"]
    )
    return """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>{css}</style>
</head>
<body>
<header>
<div class="report-heading">
<h1>{title}</h1>
<form class="refresh-form" method="post" action="/refresh">
<input type="hidden" name="start_date" value="{start_date}">
<input type="hidden" name="end_date" value="{end_date}">
{refresh_iterations}
<button type="submit" aria-label="Refresh report using its current selections and date range">Refresh</button>
</form>
</div>
<div class="meta">
<p><strong>Report date: {report_date}</strong></p>
<p>Query period: {period}</p>
<p>Current Story, Task, Test Case, and Bug fields and links were queried at {query_time}; these are current values, not historical snapshots.</p>
</div>
<h2>Selection and data notes</h2>
<ul class="report-explanations">
<li><strong>User Stories:</strong> current items in the Nexus, Foundry, and Atlas team areas, filtered by the selected iterations and exact whole tags: <code>InstallQE</code>, <code>NewFeatureTC</code>, <code>SHQE</code>, or <code>MXQE</code>. Selected iteration paths: {paths}</li>
<li><strong>Linked Tasks:</strong> current linked work items of type Task assigned to Lulu Deng, Xiaoyang Zhang, Wenjun Xiang, or Diego Gomez; current title, state, and assignee are shown. Stories are classified as Testing unless they have at least one displayed Task, all displayed Tasks are currently Closed, and none had a state transition during the query period.</li>
<li><strong>Tested by Test Cases:</strong> current Tested By links to Test Cases assigned to one of the four named testers. These are listed in the same column as Tasks; a link does not imply execution or a test result.</li>
<li><strong>Bugs:</strong> current Bug and Post Development Bug items created or revised by one of the four testers during the query period. Currently Closed items are included only when their current Closed Date falls within the query period. Changed By is the latest editor and can differ from the qualifying weekly actor.</li>
</ul>
<h2>Highlight legend</h2>
<div class="table-wrap"><table class="legend"><caption>Accessible highlight colors and non-color cues</caption><thead><tr><th scope="col">Highlight</th><th scope="col">Meaning</th><th scope="col">Non-color cue</th></tr></thead><tbody>
<tr><td class="swatch swatch-open">Dark yellow</td><td>Current state of a linked Task that is New or Active</td><td>Italic text</td></tr>
<tr><td class="swatch swatch-closed">Light green</td><td>Closed Task whose latest transition to Closed occurred in the query period, and each Story showing that Task</td><td>Bold text</td></tr>
<tr><td class="swatch swatch-bug">Dark green</td><td>Bug or Post Development Bug with a state transition in the query period</td><td>Bold italic text</td></tr>
<tr><td class="swatch swatch-test">Dark blue</td><td>Linked Test Case ID</td><td>Bold italic text</td></tr>
</tbody></table></div>
</header>
<main>
{sections}
</main>
</body>
</html>
""".format(
        title=escape(title),
        css=CSS,
        start_date=escape(data["start_date"].isoformat()),
        end_date=escape(data["end_date"].isoformat()),
        refresh_iterations=refresh_iterations,
        report_date=escape(report_date),
        period=escape(period),
        query_time=escape(query_time),
        paths=selected_paths,
        sections="\n".join(team_sections),
    )


def write_report(data, iteration_inputs, output_dir):
    directory = Path(output_dir).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    title = report_name(iteration_inputs)
    destination = directory / report_filename(title)
    document = render_report(data, iteration_inputs)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="",
            prefix=destination.stem + ".",
            suffix=".tmp",
            dir=str(directory),
            delete=False,
        ) as stream:
            temporary = Path(stream.name)
            stream.write(document)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(str(temporary), str(destination))
    except OSError:
        if temporary is not None:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass
        raise
    return destination
