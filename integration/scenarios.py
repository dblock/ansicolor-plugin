"""Scenarios for the integration suite.

Each scenario starts a Jenkins container with the plugin and some other plugins, runs one job, and checks what a browser shows
in the console. Add a scenario here and an entry for it in .github/workflows/integration.yml.
"""

ESC = r"\u001B"  # How a Pipeline script spells the escape character.

# xterm colors of the standard sequences, as a browser reports them.
GREEN = "rgb(0, 205, 0)"
RED = "rgb(205, 0, 0)"

TWO_LINES = f"""
    echo 'test_reader {ESC}[32mPASSED{ESC}[0m'
    echo 'test_writer {ESC}[31mFAILED{ESC}[0m'
"""


def declarative(body, options="ansiColor('xterm')"):
    return f"pipeline {{ agent any\n options {{ {options} }}\n stages {{ stage('Test') {{ steps {{ {body} }} }} }} }}"


def step(body, color_map="xterm"):
    return f"ansiColor('{color_map}') {{ {body} }}"


# Every scenario has:
#   plugins: plugin ids to install next to workflow-aggregator
#   setup: Groovy that runs when Jenkins starts, with `j` as the Jenkins instance
#   pipeline or freestyle: the job to run (job name is colors)
#   checks: names of checks from run.py, as (name, arguments) pairs
#   issue: the issue that the scenario covers, if any
#   xfail: the reason the scenario is expected to fail, until it is fixed
SCENARIOS = {
    "step": dict(
        plugins=[], pipeline=step(TWO_LINES),
        checks=[("colored", ("PASSED", GREEN)), ("colored", ("FAILED", RED)), ("no_raw_escapes", ()), ("no_empty_lines", ())],
    ),
    "options": dict(
        plugins=[], pipeline=declarative(TWO_LINES),
        checks=[("colored", ("PASSED", GREEN)), ("colored", ("FAILED", RED)), ("no_raw_escapes", ())],
    ),
    "wrap-block": dict(
        plugins=[], pipeline=f"node {{ wrap([$class: 'AnsiColorBuildWrapper', colorMapName: 'xterm']) {{ {TWO_LINES} }} }}",
        checks=[("colored", ("PASSED", GREEN)), ("colored", ("FAILED", RED)), ("no_raw_escapes", ())],
    ),
    "freestyle": dict(
        plugins=[], freestyle=r"set +x; printf 'test_reader \033[32mPASSED\033[0m\n'; printf 'test_writer \033[31mFAILED\033[0m\n'",
        issue="216", checks=[("colored", ("PASSED", GREEN)), ("colored", ("FAILED", RED)), ("no_raw_escapes", ())],
    ),
    "timestamper-installed-not-used": dict(
        plugins=["timestamper"], pipeline=step(TWO_LINES), issue="255",
        checks=[("colored", ("PASSED", GREEN)), ("no_raw_escapes", ()), ("no_empty_lines", ())],
    ),
    "timestamper-all-pipelines": dict(
        plugins=["timestamper"], setup="j.getExtensionList(hudson.plugins.timestamper.TimestamperConfig).get(0).with { setAllPipelines(true); save() }",
        pipeline=step(TWO_LINES), issue="193",
        checks=[("colored", ("PASSED", GREEN)), ("colored", ("FAILED", RED)), ("no_raw_escapes", ()), ("has_timestamps", ())],
    ),
    "timestamps-block": dict(
        plugins=["timestamper"],
        pipeline=f"timestamps {{ ansiColor('xterm') {{ {TWO_LINES} }} }}\nansiColor('xterm') {{ timestamps {{ {TWO_LINES} }} }}",
        issue="193", checks=[("colored", ("PASSED", GREEN)), ("no_raw_escapes", ()), ("has_timestamps", ())],
    ),
    "timestamper-default-colors": dict(
        plugins=["timestamper"], setup="j.getExtensionList(hudson.plugins.timestamper.TimestamperConfig).get(0).with { setAllPipelines(true); save() }",
        pipeline=step(f"echo 'plain {ESC}[32mgreen{ESC}[0m'", color_map="vga"), issue="275",
        checks=[("timestamp_on_text_line", ("plain green",)), ("no_raw_escapes", ())],
        xfail="The default colors hide the line after the Timestamper timestamp, fixed by pull request 431.",
    ),
    "timestamper-default-colors-declarative": dict(
        plugins=["timestamper"], setup="j.getExtensionList(hudson.plugins.timestamper.TimestamperConfig).get(0).with { setAllPipelines(true); save() }",
        pipeline=declarative(f"echo 'plain {ESC}[32mgreen{ESC}[0m'", options="ansiColor('vga')"), issue="275",
        checks=[("timestamp_on_text_line", ("plain green",)), ("no_raw_escapes", ())],
        xfail="The default colors hide the line after the Timestamper timestamp, fixed by pull request 431.",
    ),
    "timestamps-block-default-colors": dict(
        plugins=["timestamper"], pipeline=f"timestamps {{ ansiColor('vga') {{ echo 'plain {ESC}[32mgreen{ESC}[0m' }} }}", issue="275",
        checks=[("timestamp_on_text_line", ("plain green",)), ("no_raw_escapes", ())],
        xfail="The default colors hide the line after the Timestamper timestamp, fixed by pull request 431.",
    ),
    "line-numbers": dict(
        plugins=["linenumbers"], pipeline=step(TWO_LINES + TWO_LINES), issue="251",
        checks=[("colored", ("PASSED", GREEN)), ("one_marker_per_line", ("test_",)), ("no_raw_escapes", ())],
    ),
    "logstash-installed": dict(
        plugins=["logstash"], pipeline=step(TWO_LINES),
        checks=[("colored", ("PASSED", GREEN)), ("no_raw_escapes", ())],
    ),
    "pipeline-maven-installed": dict(
        plugins=["pipeline-maven"], pipeline=step(TWO_LINES), issue="223",
        checks=[("colored", ("PASSED", GREEN)), ("no_raw_escapes", ())],
    ),
    "kubernetes-installed": dict(
        plugins=["kubernetes"], pipeline=step(TWO_LINES),
        checks=[("colored", ("PASSED", GREEN)), ("no_raw_escapes", ())],
    ),
    "live-console": dict(
        plugins=[], live=True, issue="421",
        # A color that is opened on one line and reset on a later one has to survive the polls of the live console.
        pipeline=step(f"echo '{ESC}[32mgreen starts here'\n" + "\n".join(f"    echo 'line_{i} stays green'\n    sleep 2" for i in range(8)) + f"\n    echo 'green ends here{ESC}[0m'"),
        checks=[("colored", ("line_", GREEN)), ("no_raw_escapes", ())],
        xfail="The live console restarts the annotator on each poll until workflow-api sets the annotator state (workflow-api-plugin PR 538).",
    ),
}
