#!/usr/bin/env python3
"""Runs integration scenarios against a real Jenkins in a container.

Usage: run.py --hpi target/ansicolor.hpi [--scenario NAME|all] [--jenkins lts-jdk21] [--out results] [--port 18100] [--jobs 4]

Needs docker, python3 and playwright (`pip install playwright && playwright install chromium`). Each scenario writes
<out>/<name>/ with screenshot.png, console.txt, console.html and result.json. The exit status is 1 if a scenario fails
unexpectedly. A scenario with `xfail` is expected to fail; it is reported as xfail, or as xpass if it passes.
"""
import argparse, concurrent.futures, http.cookiejar, json, os, re, shutil, subprocess, sys, tempfile, time, traceback, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from scenarios import SCENARIOS  # noqa: E402

TIMESTAMP = re.compile(r"^\d{2}:\d{2}:\d{2}\s?")
LINE_NUMBER = re.compile(r"^\d+\s")
RAW_ESCAPE = re.compile(r"\[\d+(;\d+)*m")

DOCKERFILE = """FROM jenkins/jenkins:{jenkins}
ENV JAVA_OPTS="-Djenkins.install.runSetupWizard=false"
RUN jenkins-plugin-cli --plugins workflow-aggregator {plugins}
COPY ansicolor.hpi /usr/share/jenkins/ref/plugins/ansicolor.jpi
COPY job.groovy /usr/share/jenkins/ref/init.groovy.d/job.groovy
"""


def job_groovy(spec):
    head = "import jenkins.model.Jenkins\nimport org.jenkinsci.plugins.workflow.cps.CpsFlowDefinition\nimport org.jenkinsci.plugins.workflow.job.WorkflowJob\ndef j = Jenkins.get()\n"
    if spec.get("freestyle"):
        shell = spec["freestyle"].replace("\\", "\\\\").replace("'", "\\'")
        job = ("def p = j.createProject(hudson.model.FreeStyleProject, 'colors')\n"
               f"p.buildersList.add(new hudson.tasks.Shell('{shell}'))\n"
               "p.buildWrappersList.add(new hudson.plugins.ansicolor.AnsiColorBuildWrapper('xterm'))\n")
    else:
        script = spec["pipeline"].replace("\\", "\\\\")
        job = f"def p = j.createProject(WorkflowJob, 'colors')\np.definition = new CpsFlowDefinition('''{script}''', true)\n"
    return head + spec.get("setup", "") + "\n" + job


class Page:
    """What the browser shows in the console."""

    def __init__(self, pg):
        self.pg = pg
        self.pre = "pre.console-output, pre"

    def lines(self):
        text = self.pg.inner_text(self.pre)
        return [line.rstrip() for line in text.split("\n")]

    def plain_lines(self):
        out = []
        for line in self.lines():
            line = TIMESTAMP.sub("", line)
            out.append(LINE_NUMBER.sub("", line).strip())
        return out

    def colors_of(self, token):
        return self.pg.evaluate(
            "(t) => [...document.querySelectorAll('pre *')].filter(e => [...e.childNodes].some(n => n.nodeType === 3 && n.textContent.includes(t))).map(e => getComputedStyle(e).color)",
            token)


def check_colored(page, token, color):
    colors = page.colors_of(token)
    assert colors, f"{token!r} was not found in the console."
    wrong = sorted({c for c in colors if c != color})
    assert not wrong, f"{token!r} should be {color} but is {wrong} in {len(colors)} places."


def check_no_raw_escapes(page):
    found = [line for line in page.lines() if RAW_ESCAPE.search(line)]
    assert not found, f"Raw escape sequences are shown: {found[:3]}"


def check_no_empty_lines(page):
    lines = page.plain_lines()
    end = next((i for i, line in enumerate(lines) if line.startswith("Finished:")), len(lines))
    empty = [i + 1 for i, line in enumerate(lines[:end]) if not line]
    assert not empty, f"Empty lines at {empty}."


def check_has_timestamps(page):
    assert any(TIMESTAMP.match(line) for line in page.lines()), "No timestamps are shown."


def check_timestamp_on_text_line(page, text):
    matching = [line for line in page.lines() if text in line]
    assert matching, f"{text!r} was not found."
    assert all(TIMESTAMP.match(line) for line in matching), f"The text is not on the line of its timestamp: {matching[:3]}"


def check_one_marker_per_line(page, token):
    merged = [line for line in page.lines() if line.count(token) > 1]
    assert not merged, f"Lines run together: {merged[:3]}"


CHECKS = {
    "colored": check_colored, "no_raw_escapes": check_no_raw_escapes, "no_empty_lines": check_no_empty_lines,
    "has_timestamps": check_has_timestamps, "timestamp_on_text_line": check_timestamp_on_text_line,
    "one_marker_per_line": check_one_marker_per_line,
}


class Jenkins:
    def __init__(self, port):
        self.base = f"http://localhost:{port}"
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def wait_until_up(self, timeout=240):
        end = time.time() + timeout
        while time.time() < end:
            try:
                self.opener.open(self.base + "/login")
                return
            except Exception:
                time.sleep(3)
        raise TimeoutError("Jenkins did not start.")

    def build(self):
        crumb = json.load(self.opener.open(self.base + "/crumbIssuer/api/json"))
        self.opener.open(urllib.request.Request(self.base + "/job/colors/build", method="POST", headers={crumb["crumbRequestField"]: crumb["crumb"]}))

    def wait_for_start(self, timeout=120):
        end = time.time() + timeout
        while time.time() < end:
            try:
                json.load(self.opener.open(self.base + "/job/colors/1/api/json"))
                return
            except Exception:
                time.sleep(1)
        raise TimeoutError("The build did not start.")

    def wait_for_result(self, timeout=240):
        end = time.time() + timeout
        while time.time() < end:
            try:
                result = json.load(self.opener.open(self.base + "/job/colors/1/api/json")).get("result")
                if result:
                    return result
            except Exception:
                pass
            time.sleep(2)
        raise TimeoutError("The build did not finish.")


def run_scenario(name, args, port):
    from playwright.sync_api import sync_playwright
    spec = SCENARIOS[name]
    out = os.path.join(args.out, name)
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out)
    result = {"scenario": name, "issue": spec.get("issue"), "jenkins": args.jenkins, "checks": [], "status": "pass"}
    container = re.sub(r"[^a-zA-Z0-9_.-]", "-", f"ansicolor-it-{name}-{args.jenkins}")
    work = tempfile.mkdtemp(prefix="ansicolor-it-")
    try:
        shutil.copy(args.hpi, os.path.join(work, "ansicolor.hpi"))
        open(os.path.join(work, "job.groovy"), "w").write(job_groovy(spec))
        open(os.path.join(work, "Dockerfile"), "w").write(DOCKERFILE.format(jenkins=args.jenkins, plugins=" ".join(spec["plugins"])))
        subprocess.run(["docker", "build", "-q", "-t", container, work], check=True, stdout=subprocess.DEVNULL)
        subprocess.run(["docker", "rm", "-f", "-v", container], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run(["docker", "run", "-d", "--name", container, "-p", f"{port}:8080", container], check=True, stdout=subprocess.DEVNULL)
        jenkins = Jenkins(port)
        jenkins.wait_until_up()
        jenkins.build()
        with sync_playwright() as p:
            browser = p.chromium.launch()
            pg = browser.new_page(viewport={"width": 1000, "height": 700}, device_scale_factor=2)
            if spec.get("live"):
                jenkins.wait_for_start()
                pg.goto(jenkins.base + "/job/colors/1/consoleFull")
            build_result = jenkins.wait_for_result()
            if spec.get("live"):
                time.sleep(5)
            else:
                pg.goto(jenkins.base + "/job/colors/1/consoleFull")
                time.sleep(2)
            assert build_result == "SUCCESS", f"The build result is {build_result}."
            page = Page(pg)
            open(os.path.join(out, "console.txt"), "w").write("\n".join(page.lines()))
            open(os.path.join(out, "console.html"), "w").write(pg.evaluate("document.querySelector('pre').innerHTML"))
            pg.query_selector(page.pre).screenshot(path=os.path.join(out, "screenshot.png"))
            failures = []
            for check, check_args in spec["checks"]:
                try:
                    CHECKS[check](page, *check_args)
                    result["checks"].append({"check": check, "ok": True})
                except AssertionError as e:
                    failures.append(f"{check}: {e}")
                    result["checks"].append({"check": check, "ok": False, "message": str(e)})
            browser.close()
        if failures:
            raise AssertionError("\n".join(failures))
    except Exception as e:
        result["status"] = "fail"
        # Only a failed check can be expected to fail: an error, such as a page that does not load, is never an xfail.
        result["error"] = not isinstance(e, AssertionError)
        result["message"] = str(e) if isinstance(e, AssertionError) else traceback.format_exc()
        logs = subprocess.run(["docker", "logs", "--tail", "60", container], capture_output=True, text=True)
        open(os.path.join(out, "jenkins.log"), "w").write(logs.stdout + logs.stderr)
    finally:
        if not args.keep:
            subprocess.run(["docker", "rm", "-f", "-v", container], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        shutil.rmtree(work, ignore_errors=True)
    if spec.get("xfail") and not result.get("error"):
        result["status"] = "xfail" if result["status"] == "fail" else "xpass"
        result["xfail"] = spec["xfail"]
    json.dump(result, open(os.path.join(out, "result.json"), "w"), indent=2)
    return result


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hpi", help="The plugin build to test, such as target/ansicolor.hpi.")
    ap.add_argument("--scenario", default="all", help="A scenario name, or all.")
    ap.add_argument("--jenkins", default="lts-jdk21", help="The jenkins/jenkins image tag.")
    ap.add_argument("--out", default="results")
    ap.add_argument("--port", type=int, default=18100, help="The first port; with --jobs each scenario takes the next one.")
    ap.add_argument("--jobs", type=int, default=1, help="Scenarios to run in parallel.")
    ap.add_argument("--keep", action="store_true", help="Leave the containers running.")
    ap.add_argument("--list", action="store_true", help="List the scenarios and exit.")
    ap.add_argument("--verify-workflow", metavar="FILE", help="Check that a workflow file has every scenario, and no unknown ones, and exit.")
    args = ap.parse_args()
    if args.verify_workflow:
        listed = set(re.findall(r"scenario:\s*([\w-]+)", open(args.verify_workflow).read()))
        missing, unknown = sorted(set(SCENARIOS) - listed), sorted(listed - set(SCENARIOS))
        if missing or unknown:
            print(f"Scenarios missing from the workflow: {missing}. Unknown scenarios in the workflow: {unknown}.")
            return 1
        return 0
    if args.list:
        print("\n".join(SCENARIOS))
        return 0
    if not args.hpi:
        ap.error("--hpi is required.")
    names = list(SCENARIOS) if args.scenario == "all" else [args.scenario]
    for n in names:
        if n not in SCENARIOS:
            ap.error(f"Unknown scenario {n}.")
    args.hpi = os.path.abspath(args.hpi)
    args.out = os.path.abspath(args.out)
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.jobs) as pool:
        results = list(pool.map(lambda i: run_scenario(names[i], args, args.port + i), range(len(names))))
    for r in results:
        print(f"{r['status'].upper():6} {r['scenario']}" + (f" (issue {r['issue']})" if r.get("issue") else ""))
        if r["status"] == "fail":
            print("       " + r["message"].replace("\n", "\n       "))
    return 1 if any(r["status"] in ("fail", "xpass") and r["status"] == "fail" for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
